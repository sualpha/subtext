use base64::{engine::general_purpose::STANDARD, Engine};
use ort::{session::Session, value::Tensor};
use rusqlite::{Connection, OpenFlags};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Read, Write},
    net::{TcpListener, TcpStream},
    path::{Path, PathBuf},
    sync::{Arc, Mutex, OnceLock},
    thread,
    time::Duration,
};
use tauri::{AppHandle, Manager};
use tokenizers::{PaddingDirection, PaddingParams, PaddingStrategy, Tokenizer, TruncationParams};

pub(crate) const LOCAL_MODEL_ID: &str = "bge-small-zh-v1.5-int8";
pub(crate) const LOCAL_VECTOR_DIM: usize = 512;
const MAX_SEQ_LEN: usize = 512;
const EMBED_BATCH_SIZE: usize = 32;
const MAX_HTTP_BODY_BYTES: usize = 32 * 1024 * 1024;
const BGE_QUERY_INSTRUCTION: &str = "为这个句子生成表示以用于检索相关文章：";

#[derive(Clone)]
pub(crate) struct EmbedEndpoint {
    pub url: String,
    pub token: String,
}

static ORT_ENV: OnceLock<Result<ort::environment::Environment, String>> = OnceLock::new();

fn global_ort_env() -> Result<&'static ort::environment::Environment, String> {
    ORT_ENV
        .get_or_init(|| {
            ort::init()
                .build()
                .map_err(|e| format!("初始化 ONNX Runtime 环境失败：{e}"))
        })
        .as_ref()
        .map_err(Clone::clone)
}

struct EmbedEngine {
    session: Session,
    tokenizer: Tokenizer,
}

impl EmbedEngine {
    fn load(model_dir: &Path) -> Result<Self, String> {
        let model_path = model_dir.join("model_quantized.onnx");
        let tokenizer_path = model_dir.join("tokenizer.json");
        if !model_path.is_file() || !tokenizer_path.is_file() {
            return Err(format!(
                "未找到本地向量模型文件（{}），请先运行模型准备或检查安装包资源。",
                model_dir.display()
            ));
        }
        let threads = thread::available_parallelism()
            .map(|n| n.get().clamp(1, 4))
            .unwrap_or(2);
        let env = global_ort_env()?;
        let session = Session::builder(env)
            .map_err(|e| format!("初始化 ONNX Session 失败：{e}"))?
            .with_intra_threads(threads)
            .map_err(|e| format!("配置 ONNX 线程失败：{e}"))?
            .commit_from_file(&model_path)
            .map_err(|e| format!("加载 ONNX 模型失败：{e}"))?;

        let mut tokenizer = Tokenizer::from_file(&tokenizer_path)
            .map_err(|e| format!("加载中文分词器失败：{e}"))?;
        let pad_id = tokenizer.token_to_id("[PAD]").unwrap_or(0);
        tokenizer
            .with_truncation(Some(TruncationParams {
                max_length: MAX_SEQ_LEN,
                ..Default::default()
            }))
            .map_err(|e| format!("配置分词截断失败：{e}"))?;
        tokenizer.with_padding(Some(PaddingParams {
            strategy: PaddingStrategy::BatchLongest,
            direction: PaddingDirection::Right,
            pad_id,
            pad_type_id: 0,
            pad_token: "[PAD]".to_owned(),
            ..Default::default()
        }));

        Ok(Self {
            session,
            tokenizer,
        })
    }

    fn embed_texts(&mut self, texts: &[String], is_query: bool) -> Result<Vec<f32>, String> {
        if texts.is_empty() {
            return Ok(Vec::new());
        }
        let mut all_vectors = Vec::with_capacity(texts.len() * LOCAL_VECTOR_DIM);
        for chunk in texts.chunks(EMBED_BATCH_SIZE) {
            let inputs: Vec<String> = if is_query {
                chunk
                    .iter()
                    .map(|t| format!("{BGE_QUERY_INSTRUCTION}{t}"))
                    .collect()
            } else {
                chunk.to_vec()
            };
            let encodings = self
                .tokenizer
                .encode_batch(inputs, true)
                .map_err(|e| format!("文本分词失败：{e}"))?;
            let batch_len = encodings.len();
            let seq_len = encodings
                .first()
                .map(|e| e.get_ids().len())
                .unwrap_or(0)
                .max(1);
            let total = batch_len * seq_len;
            let mut input_ids = Vec::with_capacity(total);
            let mut attention_mask = Vec::with_capacity(total);
            let mut token_type_ids = Vec::with_capacity(total);

            for enc in &encodings {
                let ids = enc.get_ids();
                let mask = enc.get_attention_mask();
                let types = enc.get_type_ids();
                for i in 0..seq_len {
                    input_ids.push(*ids.get(i).unwrap_or(&0) as i64);
                    attention_mask.push(*mask.get(i).unwrap_or(&0) as i64);
                    token_type_ids.push(*types.get(i).unwrap_or(&0) as i64);
                }
            }

            let shape = [batch_len, seq_len];
            let ids_tensor = Tensor::from_array((shape, input_ids))
                .map_err(|e| format!("构造 input_ids 张量失败：{e}"))?;
            let mask_tensor = Tensor::from_array((shape, attention_mask))
                .map_err(|e| format!("构造 attention_mask 张量失败：{e}"))?;
            let type_tensor = Tensor::from_array((shape, token_type_ids))
                .map_err(|e| format!("构造 token_type_ids 张量失败：{e}"))?;

            let outputs = self
                .session
                .run(ort::inputs![
                    "input_ids" => ids_tensor,
                    "attention_mask" => mask_tensor,
                    "token_type_ids" => type_tensor,
                ])
                .map_err(|e| format!("ONNX 推理失败：{e}"))?;

            let (out_shape, out_data) = outputs[0]
                .try_extract_tensor::<f32>()
                .map_err(|e| format!("提取向量输出失败：{e}"))?;

            let dims: &[i64] = out_shape;
            let (out_seq, hidden) = match dims {
                [b, s, h] if *b as usize == batch_len => (*s as usize, *h as usize),
                [b, h] if *b as usize == batch_len => (1usize, *h as usize),
                _ => return Err(format!("意外的模型输出维度：{dims:?}")),
            };
            if hidden != LOCAL_VECTOR_DIM {
                return Err(format!("向量维度不匹配：期望 {LOCAL_VECTOR_DIM}，实际 {hidden}"));
            }

            // BGE-v1.5 uses [CLS] token pooling (seq index 0) followed by L2 normalization.
            for b in 0..batch_len {
                let start = b * out_seq * hidden;
                let cls = &out_data[start..start + hidden];
                let norm = cls.iter().map(|v| v * v).sum::<f32>().sqrt();
                if norm > 1e-12 {
                    let inv = 1.0 / norm;
                    all_vectors.extend(cls.iter().map(|v| v * inv));
                } else {
                    all_vectors.extend(std::iter::repeat_n(0.0f32, hidden));
                }
            }
        }
        Ok(all_vectors)
    }
}

struct BrokerInner {
    model_dir: Option<PathBuf>,
    token: String,
    engine: Mutex<Option<EmbedEngine>>,
}

impl BrokerInner {
    fn ensure_embed(&self, texts: &[String], is_query: bool) -> Result<Vec<f32>, String> {
        let mut guard = self
            .engine
            .lock()
            .map_err(|_| "本地向量引擎状态异常。".to_owned())?;
        if guard.is_none() {
            let dir = self
                .model_dir
                .as_ref()
                .ok_or_else(|| "本地中文向量模型尚未准备就绪（缺少 bge-small-zh-v1.5-int8 模型目录）。".to_owned())?;
            *guard = Some(EmbedEngine::load(dir)?);
        }
        guard
            .as_mut()
            .expect("embed engine initialized")
            .embed_texts(texts, is_query)
    }

    fn model_available(&self) -> bool {
        self.model_dir.as_ref().is_some_and(|dir| {
            dir.join("model_quantized.onnx").is_file() && dir.join("tokenizer.json").is_file()
        })
    }
}

#[derive(Default)]
pub(crate) struct LocalEmbedBroker(Mutex<Option<EmbedEndpoint>>);

impl LocalEmbedBroker {
    pub(crate) fn endpoint(&self) -> Option<EmbedEndpoint> {
        self.0.lock().ok()?.clone()
    }
}

pub(crate) fn resolve_model_dir(resource_dir: Option<&Path>) -> Option<PathBuf> {
    if let Some(custom) = std::env::var_os("SUBTEXT_EMBED_MODEL_DIR") {
        let path = PathBuf::from(custom);
        if path.join("model_quantized.onnx").is_file() && path.join("tokenizer.json").is_file() {
            return Some(path);
        }
    }
    if let Some(res_dir) = resource_dir {
        let bundled = res_dir.join("models").join(LOCAL_MODEL_ID);
        if bundled.join("model_quantized.onnx").is_file()
            && bundled.join("tokenizer.json").is_file()
        {
            return Some(bundled);
        }
    }
    let dev_path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("resources")
        .join("models")
        .join(LOCAL_MODEL_ID);
    if dev_path.join("model_quantized.onnx").is_file()
        && dev_path.join("tokenizer.json").is_file()
    {
        return Some(dev_path);
    }
    None
}

pub(crate) fn start_broker(app: &AppHandle) -> Result<(), String> {
    let state = app.state::<LocalEmbedBroker>();
    let mut slot = state
        .0
        .lock()
        .map_err(|_| "无法初始化本地向量加速服务。".to_owned())?;
    if slot.is_some() {
        return Ok(());
    }
    let resource_dir = app.path().resource_dir().ok();
    let model_dir = resolve_model_dir(resource_dir.as_deref());
    let endpoint = spawn_server(model_dir)?;
    *slot = Some(endpoint);
    Ok(())
}

fn spawn_server(model_dir: Option<PathBuf>) -> Result<EmbedEndpoint, String> {
    let listener = TcpListener::bind("127.0.0.1:0")
        .map_err(|e| format!("无法监听本机回环向量服务端口：{e}"))?;
    let addr = listener
        .local_addr()
        .map_err(|e| format!("无法获取本机向量服务地址：{e}"))?;
    let mut raw_token = [0u8; 32];
    getrandom::fill(&mut raw_token).map_err(|_| "无法生成向量服务会话凭据。".to_owned())?;
    let token: String = raw_token.iter().map(|b| format!("{b:02x}")).collect();

    let inner = Arc::new(BrokerInner {
        model_dir,
        token: token.clone(),
        engine: Mutex::new(None),
    });

    thread::Builder::new()
        .name("subtext-local-embed".into())
        .spawn(move || {
            for stream in listener.incoming().flatten() {
                let inner = Arc::clone(&inner);
                thread::spawn(move || handle_connection(stream, &inner));
            }
        })
        .map_err(|e| format!("无法启动本机向量服务线程：{e}"))?;

    Ok(EmbedEndpoint {
        url: format!("http://127.0.0.1:{}", addr.port()),
        token,
    })
}

#[derive(Deserialize)]
struct EmbedRequest {
    texts: Vec<String>,
    #[serde(default)]
    is_query: bool,
}

#[derive(Deserialize)]
struct DenseSearchRequest {
    db_path: String,
    index_id: String,
    query: Option<String>,
    query_vec_b64: Option<String>,
    range_start: Option<i64>,
    range_end: Option<i64>,
    #[serde(default = "default_top_k")]
    top_k: usize,
    #[serde(default = "default_min_score")]
    min_score: f32,
}

fn default_top_k() -> usize {
    80
}

fn default_min_score() -> f32 {
    0.05
}

#[derive(Serialize)]
struct DenseHit {
    chunk_seq: i64,
    start_offset: i64,
    end_offset: i64,
    chapter: Option<String>,
    score: f32,
}

fn encode_f32_le_b64(values: &[f32]) -> String {
    let mut bytes = Vec::with_capacity(values.len() * 4);
    for &v in values {
        bytes.extend_from_slice(&v.to_le_bytes());
    }
    STANDARD.encode(bytes)
}

fn decode_f32_le_b64(encoded: &str) -> Result<Vec<f32>, String> {
    let bytes = STANDARD
        .decode(encoded.as_bytes())
        .map_err(|_| "无法解码查询向量 Base64 数据。".to_owned())?;
    if bytes.is_empty() || bytes.len() % 4 != 0 {
        return Err("查询向量字节长度无效。".to_owned());
    }
    let mut out = Vec::with_capacity(bytes.len() / 4);
    for chunk in bytes.chunks_exact(4) {
        out.push(f32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]));
    }
    Ok(out)
}

#[inline]
pub(crate) fn dot_product_f32_le(query: &[f32], blob: &[u8]) -> f32 {
    let dim = query.len();
    if dim == 0 || blob.len() != dim * 4 {
        return 0.0;
    }
    let mut acc = [0.0f32; 8];
    let chunks = dim / 8;
    let mut bi = 0usize;
    for c in 0..chunks {
        let qi = c * 8;
        for k in 0..8 {
            let off = bi + k * 4;
            let v = f32::from_le_bytes([blob[off], blob[off + 1], blob[off + 2], blob[off + 3]]);
            acc[k] += query[qi + k] * v;
        }
        bi += 32;
    }
    let mut sum = (acc[0] + acc[1]) + (acc[2] + acc[3]) + (acc[4] + acc[5]) + (acc[6] + acc[7]);
    for qi in (chunks * 8)..dim {
        let off = qi * 4;
        let v = f32::from_le_bytes([blob[off], blob[off + 1], blob[off + 2], blob[off + 3]]);
        sum += query[qi] * v;
    }
    sum
}

fn search_dense_blobs(
    db_path: &str,
    index_id: &str,
    query_vec: &[f32],
    range_start: Option<i64>,
    range_end: Option<i64>,
    top_k: usize,
    min_score: f32,
) -> Result<Vec<DenseHit>, String> {
    let conn = Connection::open_with_flags(
        db_path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .map_err(|e| format!("只读打开书库失败：{e}"))?;
    let _ = conn.busy_timeout(Duration::from_secs(5));

    let mut scored: Vec<DenseHit> = Vec::new();
    let collect_row = |row: &rusqlite::Row<'_>| -> rusqlite::Result<Option<DenseHit>> {
        let chunk_seq: i64 = row.get(0)?;
        let start_offset: i64 = row.get(1)?;
        let end_offset: i64 = row.get(2)?;
        let chapter: Option<String> = row.get(3)?;
        let blob = row.get_ref(4)?.as_blob_or_null()?;
        if let Some(bytes) = blob {
            let score = dot_product_f32_le(query_vec, bytes);
            if score >= min_score {
                return Ok(Some(DenseHit {
                    chunk_seq,
                    start_offset,
                    end_offset,
                    chapter,
                    score,
                }));
            }
        }
        Ok(None)
    };

    if let (Some(rs), Some(re)) = (range_start, range_end) {
        let mut stmt = conn
            .prepare(
                "SELECT chunk_seq, start_offset, end_offset, chapter, vector_blob
                 FROM semantic_chunks
                 WHERE index_id = ?1 AND end_offset > ?2 AND start_offset < ?3 AND vector_blob IS NOT NULL",
            )
            .map_err(|e| format!("准备向量范围检索语句失败：{e}"))?;
        let rows = stmt
            .query_map((index_id, rs, re), collect_row)
            .map_err(|e| format!("执行向量范围检索失败：{e}"))?;
        for hit in rows.flatten().flatten() {
            scored.push(hit);
        }
    } else {
        let mut stmt = conn
            .prepare(
                "SELECT chunk_seq, start_offset, end_offset, chapter, vector_blob
                 FROM semantic_chunks
                 WHERE index_id = ?1 AND vector_blob IS NOT NULL",
            )
            .map_err(|e| format!("准备向量检索语句失败：{e}"))?;
        let rows = stmt
            .query_map([index_id], collect_row)
            .map_err(|e| format!("执行向量检索失败：{e}"))?;
        for hit in rows.flatten().flatten() {
            scored.push(hit);
        }
    }

    scored.sort_by(|a, b| {
        b.score
            .total_cmp(&a.score)
            .then_with(|| a.start_offset.cmp(&b.start_offset))
    });
    let limit = top_k.clamp(1, 500);
    scored.truncate(limit);
    Ok(scored)
}

fn send_json(mut stream: &TcpStream, status: &str, body: &Value) {
    let payload = serde_json::to_vec(body).unwrap_or_else(|_| b"{\"ok\":false}".to_vec());
    let header = format!(
        "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        payload.len()
    );
    let _ = stream.write_all(header.as_bytes());
    let _ = stream.write_all(&payload);
    let _ = stream.flush();
}

fn handle_connection(stream: TcpStream, inner: &BrokerInner) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(60)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(60)));

    let mut reader = BufReader::new(&stream);
    let mut request_line = String::new();
    if reader.read_line(&mut request_line).unwrap_or(0) == 0 {
        return;
    }
    let parts: Vec<&str> = request_line.split_whitespace().collect();
    if parts.len() < 2 {
        send_json(&stream, "400 Bad Request", &json!({"ok": false, "error": "invalid request"}));
        return;
    }
    let method = parts[0];
    let path = parts[1];

    let mut headers: HashMap<String, String> = HashMap::new();
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line).unwrap_or(0) == 0 {
            break;
        }
        let trimmed = line.trim_end_matches(['\r', '\n']);
        if trimmed.is_empty() {
            break;
        }
        if let Some((k, v)) = trimmed.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_owned());
        }
    }

    // Strictly reject browser Origin headers and missing/mismatched session tokens (ARCH §9.1).
    if headers.contains_key("origin") {
        send_json(&stream, "403 Forbidden", &json!({"ok": false, "error": "origin not allowed"}));
        return;
    }
    let provided = headers.get("x-subtext-token").map(String::as_str).unwrap_or("");
    if provided != inner.token {
        send_json(&stream, "401 Unauthorized", &json!({"ok": false, "error": "unauthorized"}));
        return;
    }

    let content_len = headers
        .get("content-length")
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(0);
    if content_len > MAX_HTTP_BODY_BYTES {
        send_json(&stream, "413 Payload Too Large", &json!({"ok": false, "error": "payload too large"}));
        return;
    }
    let mut body = vec![0u8; content_len];
    if content_len > 0 && reader.read_exact(&mut body).is_err() {
        send_json(&stream, "400 Bad Request", &json!({"ok": false, "error": "incomplete body"}));
        return;
    }

    match (method, path) {
        ("GET", "/health") => {
            send_json(
                &stream,
                "200 OK",
                &json!({
                    "ok": true,
                    "model_available": inner.model_available(),
                    "model": LOCAL_MODEL_ID,
                    "vector_dim": LOCAL_VECTOR_DIM,
                }),
            );
        }
        ("POST", "/v1/embed") => {
            let Ok(req) = serde_json::from_slice::<EmbedRequest>(&body) else {
                send_json(&stream, "400 Bad Request", &json!({"ok": false, "error": "invalid embed payload"}));
                return;
            };
            match inner.ensure_embed(&req.texts, req.is_query) {
                Ok(vectors) => {
                    let count = req.texts.len();
                    let b64 = encode_f32_le_b64(&vectors);
                    send_json(
                        &stream,
                        "200 OK",
                        &json!({
                            "ok": true,
                            "dim": LOCAL_VECTOR_DIM,
                            "count": count,
                            "vectors_b64": b64,
                        }),
                    );
                }
                Err(error) => {
                    send_json(&stream, "500 Internal Server Error", &json!({"ok": false, "error": error}));
                }
            }
        }
        ("POST", "/v1/search_dense") => {
            let Ok(req) = serde_json::from_slice::<DenseSearchRequest>(&body) else {
                send_json(&stream, "400 Bad Request", &json!({"ok": false, "error": "invalid search payload"}));
                return;
            };
            let query_vec = if let Some(b64) = req.query_vec_b64.as_deref() {
                decode_f32_le_b64(b64)
            } else if let Some(q) = req.query.as_deref() {
                inner.ensure_embed(&[q.to_owned()], true)
            } else {
                Err("必须提供 query 或 query_vec_b64。".to_owned())
            };
            match query_vec.and_then(|q_vec| {
                search_dense_blobs(
                    &req.db_path,
                    &req.index_id,
                    &q_vec,
                    req.range_start,
                    req.range_end,
                    req.top_k,
                    req.min_score,
                )
            }) {
                Ok(hits) => {
                    send_json(&stream, "200 OK", &json!({"ok": true, "hits": hits}));
                }
                Err(error) => {
                    send_json(&stream, "500 Internal Server Error", &json!({"ok": false, "error": error}));
                }
            }
        }
        _ => {
            send_json(&stream, "404 Not Found", &json!({"ok": false, "error": "not found"}));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dot_product_f32_le_matches_exact_math() {
        let q: Vec<f32> = (0..512).map(|i| ((i % 7) as f32) * 0.1).collect();
        let d: Vec<f32> = (0..512).map(|i| ((i % 5) as f32) * 0.2).collect();
        let expected: f32 = q.iter().zip(d.iter()).map(|(a, b)| a * b).sum();
        let mut blob = Vec::with_capacity(512 * 4);
        for v in &d {
            blob.extend_from_slice(&v.to_le_bytes());
        }
        let actual = dot_product_f32_le(&q, &blob);
        assert!((actual - expected).abs() < 1e-4, "actual={actual} expected={expected}");
    }

    #[test]
    fn bge_small_int8_produces_semantic_ranking_when_model_present() {
        let Some(model_dir) = resolve_model_dir(None) else {
            return;
        };
        let mut engine = EmbedEngine::load(&model_dir).expect("load bge-small-zh-v1.5-int8");
        let passages = vec![
            "【章节】第一回\n独倚危楼风细细，满院残叶无人扫，他心中空落落一片荒凉。".to_owned(),
            "【章节】第二回\n铁匠铺里炉火熊熊，锤声震耳欲聋，打造出一口锋利长刀。".to_owned(),
        ];
        let p_vecs = engine.embed_texts(&passages, false).expect("embed passages");
        let q_vec = engine
            .embed_texts(&["主角内心的孤独与悲凉".to_owned()], true)
            .expect("embed query");
        assert_eq!(q_vec.len(), LOCAL_VECTOR_DIM);
        assert_eq!(p_vecs.len(), 2 * LOCAL_VECTOR_DIM);

        let sim_lonely: f32 = q_vec
            .iter()
            .zip(&p_vecs[..LOCAL_VECTOR_DIM])
            .map(|(a, b)| a * b)
            .sum();
        let sim_blacksmith: f32 = q_vec
            .iter()
            .zip(&p_vecs[LOCAL_VECTOR_DIM..])
            .map(|(a, b)| a * b)
            .sum();
        assert!(
            sim_lonely > sim_blacksmith + 0.08,
            "expected semantic match: sim_lonely={sim_lonely:.4} <= sim_blacksmith={sim_blacksmith:.4}"
        );
    }

    #[test]
    fn broker_enforces_token_and_origin_and_serves_python_end_to_end() {
        let Some(model_dir) = resolve_model_dir(None) else {
            return;
        };
        let endpoint = spawn_server(Some(model_dir)).expect("spawn local embed broker");
        let port: u16 = endpoint
            .url
            .rsplit(':')
            .next()
            .unwrap()
            .parse()
            .unwrap();

        // 1) Missing token must be rejected with 401 Unauthorized (ARCH §9.1 / T19).
        let mut s1 = TcpStream::connect(("127.0.0.1", port)).unwrap();
        s1.write_all(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").unwrap();
        let mut resp1 = String::new();
        s1.read_to_string(&mut resp1).unwrap();
        assert!(resp1.starts_with("HTTP/1.1 401"), "unexpected response: {resp1}");

        // 2) Requests with browser Origin header must be rejected with 403 Forbidden.
        let mut s2 = TcpStream::connect(("127.0.0.1", port)).unwrap();
        let req2 = format!(
            "GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: https://evil.example\r\nX-Subtext-Token: {}\r\n\r\n",
            endpoint.token
        );
        s2.write_all(req2.as_bytes()).unwrap();
        let mut resp2 = String::new();
        s2.read_to_string(&mut resp2).unwrap();
        assert!(resp2.starts_with("HTTP/1.1 403"), "unexpected response: {resp2}");

        // 3) End-to-end Python build_semantic_index -> Rust /v1/embed -> SQLite BLOB -> Rust /v1/search_dense + FTS5 RRF.
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).parent().unwrap().to_path_buf();
        let py_code = r#"
import json, sqlite3, sys, tempfile
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]) / "backend" / "tests"))
import backend.tests
import corpus, semantic_index as sem

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    db_path = root / "lib.sqlite3"
    book = root / "demo.txt"
    book.write_text(
        "第一回 风雪故园\n"
        "林青衣独倚危楼风细细，满院残叶无人扫，心中空落落一片荒凉。\n\n"
        "第二回 铁铺锋芒\n"
        "铁匠铺里炉火熊熊，锤声震耳欲聋，老师傅打造出一口锋利长刀。\n",
        encoding="utf-8",
    )
    with closing(corpus.open_library(db_path)) as db:
        doc_id = corpus.import_document(db, book)["document"]["document_id"]
        st = sem.build_semantic_index(db, doc_id)
        assert st["dense_ready"] is True, st
        assert st["vector_dim"] == 512, st
        res = sem.semantic_search(db, doc_id, "主角内心的孤独与悲凉")
        assert "dense_bge" in res["channels"], res
        assert res["results"], res
        assert "独倚危楼" in res["results"][0]["snippet"], res["results"][0]
        print("E2E_OK")
"#;
        let py_bin = if cfg!(windows) { "python" } else { "python3" };
        let output = std::process::Command::new(py_bin)
            .args(["-X", "utf8", "-c", py_code])
            .arg(&root)
            .env("PYTHONPATH", &root)
            .env("SUBTEXT_LOCAL_EMBED_URL", &endpoint.url)
            .env("SUBTEXT_LOCAL_EMBED_TOKEN", &endpoint.token)
            .output()
            .expect("run python e2e");
        assert!(
            output.status.success(),
            "python e2e failed:\nstdout={}\nstderr={}",
            String::from_utf8_lossy(&output.stdout),
            String::from_utf8_lossy(&output.stderr)
        );
        assert!(String::from_utf8_lossy(&output.stdout).contains("E2E_OK"));
    }
}
