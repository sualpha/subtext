"""本地优先混合语义检索索引引擎（Contextual Chunking + SQLite FTS5 BM25F + Rust ort BGE-Small INT8 + BLOB 精确点积 + RRF）。

遵循冻结架构 FR-02 / FR-16 / T01 / T12 / T18 / T21 / T22 / T23 / INV-01 / INV-02 / INV-03 / INV-13 / INV-15 / INV-16：
1) 句界感知定长切分（360 码点 / 72 重叠，解除旧 4,000 切片截断限制），严守原文左闭右开 Unicode 码点坐标不变；
2) 两级防剧透结构化上下文头（L0 章节+在场人物；L1 增量注入本章章回提要，严禁跨章剧透），仅写入衍生索引不改写原文；
3) SQLite FTS5 双列预切 1/2-gram BM25F（header_grams 1.6x + body_grams 1.0x），天然兼容单字、专名与自然语言长句；
4) 紧凑小端序 float32 BLOB 向量存储，桌面端优先通过受控本机 Rust ort Broker（bge-small-zh-v1.5 INT8）完成推理与 SIMD 精确点积，
   无 Broker 环境下自动回退纯 Python BLOB 点积或 FTS5 独立检索；外部 openai_compat 向量同样升级为 BLOB + RRF 融合；
5) 统一暴露 hybrid_retrieve_chunks 供侧栏搜索、hybrid_long_rag、research_harness 与 research_sessions 全链路复用。
"""

import array
import base64
import bisect
import hashlib
import json
import math
import os
import re
import signal
import sqlite3
import struct
import sys
import threading
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

if "ctl" not in globals():
    try:
        from agent_runtime import ctl
    except ImportError:
        ctl = None
if "MarkdownExportError" not in globals():
    from markdown_export import chapter_title_at
if "EngineError" not in globals():
    from engine_settings import (
        EngineError, load_api_key, openai_compat_embed, read_compat_config,
        record_usage, token_or_none,
    )


DEFAULT_LOCAL_BACKEND = "local_bge"
DEFAULT_LOCAL_MODEL = "bge-small-zh-v1.5-int8"
LEGACY_LOCAL_BACKEND = "local_tfidf"
LOCAL_VECTOR_DIM = 512
VALID_EMBED_BACKENDS = {"local_bge", "openai_compat", "local_tfidf"}

# 适配 bge-small-zh-v1.5 的 512 Token 窗口上限：Header ≤ 96 字 + Body ≤ 360 字（含句界微调 ≤ 400 字）。
CHUNK_SIZE = 360
CHUNK_OVERLAP = 72
SNAP_WINDOW = 40
HEADER_MAX_CHARS = 96
SHORT_DIRECT_SKIP_CHARS = 50_000
LOCAL_EMBED_BATCH_SIZE = 64
REMOTE_EMBED_BATCH_SIZE = 32
RRF_K = 60.0
RRF_WEIGHT_FTS = 1.0
RRF_WEIGHT_DENSE = 1.15

_SENTENCE_BOUNDARY_RE = re.compile(r"[。！？；…\n]")
_DIALOGUE_SPEAKER_RE = re.compile(
    r"([\u4e00-\u9fff]{2,4})(?:笑道|说道|问道|叹道|冷笑道|低声道|沉声道|点头道|摇头道|喝道|叫道|应道|回道|淡淡道|轻声道)"
)
_SPEAKER_STOPWORDS = frozenset({
    "自己", "众人", "大家", "他们", "她们", "我们", "你们", "别人", "旁人", "有人", "无人",
    "此人", "那人", "这人", "两人", "二人", "三人", "心中", "心里", "口中", "连忙", "急忙",
    "不禁", "不由", "忽然", "突然", "顿时", "立刻", "随即", "于是", "然后", "接着", "一边",
    "一面", "微微", "轻轻", "慢慢", "缓缓", "冷冷", "默默", "悄悄", "暗暗", "只是", "却是",
    "也是", "还是", "仍是", "竟然", "居然", "果然", "似乎", "好像", "仿佛", "以为", "觉得",
    "听说", "看见", "看到", "听见", "听到", "回头", "转身", "抬头", "低头", "起身", "站起",
})
_FTS_MULTI_STOPWORDS = (
    "为什么", "怎么样", "是什么", "有哪些", "有没有", "怎么会", "能不能", "是不是",
    "怎么", "如何", "哪些", "什么", "哪里", "多少", "一下", "一些", "一个", "一种",
    "分析", "梳理", "解释", "介绍", "概括", "总结", "说明", "探讨", "评价", "描写",
    "体现", "表现", "反映", "作用", "意义", "原因", "关系", "变化", "过程", "全书",
    "小说", "作品", "文中", "书中", "作者", "主角", "主人公", "人物", "情节", "片段",
)
_FTS_SINGLE_STOPWORDS = frozenset(
    "的了是在我有和就不人都一上也很到说要去你会着没看好友这那之乎者也以其而与于为被把将对从向中里前后大小多"
)
_FTS_MULTI_STOP_RE = re.compile("|".join(re.escape(w) for w in _FTS_MULTI_STOPWORDS))
_TEXT_SEGMENT_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9]{2,24}")
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class SemanticError(Exception):
    """可直接展示给用户的语义检索与索引错误。"""


class SemanticCancelledError(SemanticError):
    """索引构建在批间被用户取消。"""


def _is_cancelled(cancel_token):
    if cancel_token is None:
        return False
    if callable(getattr(cancel_token, "cancelled", None)):
        return bool(cancel_token.cancelled())
    if callable(getattr(cancel_token, "is_set", None)):
        return bool(cancel_token.is_set())
    return bool(cancel_token)


def _check_cancelled(cancel_token):
    if _is_cancelled(cancel_token):
        raise SemanticCancelledError("检索索引构建已取消。")


def _emit_index_progress(phase, done, total, *, on_progress=None):
    info = {"phase": phase, "done": int(done), "total": int(total)}
    if ctl is not None:
        try:
            ctl.emit("progress", phase=phase, done=int(done), total=int(total))
        except Exception:
            pass
    if on_progress is not None:
        on_progress(info)


def _normalize_backend_and_model(backend, model=None):
    raw_backend = (backend or DEFAULT_LOCAL_BACKEND).strip()
    if raw_backend == LEGACY_LOCAL_BACKEND:
        return DEFAULT_LOCAL_BACKEND, DEFAULT_LOCAL_MODEL
    if raw_backend not in VALID_EMBED_BACKENDS:
        raise SemanticError("不支持的向量 Embedding 后端。")
    if raw_backend == DEFAULT_LOCAL_BACKEND:
        return DEFAULT_LOCAL_BACKEND, DEFAULT_LOCAL_MODEL
    clean_model = token_or_none((model or "").strip() or None)
    if not clean_model:
        raise SemanticError("选择 OpenAI 兼容向量服务时，请指定 Embedding 模型标识。")
    return raw_backend, clean_model


def _table_columns(db, table_name):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table_name})").fetchall()}


def _delete_fts_for_chunks(db, *, index_id=None, document_id=None):
    has_fts = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'semantic_chunks_fts'"
    ).fetchone()
    if has_fts is None:
        return
    if index_id is not None:
        db.execute(
            "DELETE FROM semantic_chunks_fts WHERE rowid IN (SELECT chunk_seq FROM semantic_chunks WHERE index_id = ?)",
            (index_id,),
        )
    elif document_id is not None:
        db.execute(
            "DELETE FROM semantic_chunks_fts WHERE rowid IN (SELECT chunk_seq FROM semantic_chunks WHERE document_id = ?)",
            (document_id,),
        )


def delete_document_semantic_indices(db, document_id):
    """安全清理指定文档快照的全部语义派生表与 FTS5 影子行（INV-15）。"""
    existing = {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "semantic_chunks" in existing and "semantic_chunks_fts" in existing:
        cols = _table_columns(db, "semantic_chunks")
        if "chunk_seq" in cols:
            _delete_fts_for_chunks(db, document_id=document_id)
    if "semantic_chunks" in existing:
        db.execute("DELETE FROM semantic_chunks WHERE document_id = ?", (document_id,))
    if "semantic_indices" in existing:
        db.execute("DELETE FROM semantic_indices WHERE document_id = ?", (document_id,))


def prepare_semantic_tables(db):
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")

    existing_tables = {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    # 若检测到旧版 vector_json 派生表，安全重建为新版 BLOB + FTS5 结构（INV-15：派生索引可重建，不触碰原著与研究资产）。
    if "semantic_chunks" in existing_tables:
        chunk_cols = _table_columns(db, "semantic_chunks")
        idx_cols = _table_columns(db, "semantic_indices") if "semantic_indices" in existing_tables else set()
        if "vector_blob" not in chunk_cols or "chunk_seq" not in chunk_cols or "vector_dim" not in idx_cols:
            with db:
                db.execute("DROP TABLE IF EXISTS semantic_chunks_fts")
                db.execute("DROP TABLE IF EXISTS semantic_chunks")
                db.execute("DROP TABLE IF EXISTS semantic_indices")

    db.executescript("""
        CREATE TABLE IF NOT EXISTS semantic_index_configs (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            backend TEXT NOT NULL,
            model TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS semantic_indices (
            index_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            snapshot_hash TEXT NOT NULL,
            backend TEXT NOT NULL,
            model TEXT NOT NULL,
            embedding_space TEXT NOT NULL DEFAULT '',
            vector_dim INTEGER NOT NULL DEFAULT 512,
            chunk_size INTEGER NOT NULL,
            chunk_overlap INTEGER NOT NULL,
            chunk_count INTEGER NOT NULL,
            l1_enriched_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE (document_id, snapshot_hash, backend, model)
        );

        CREATE TABLE IF NOT EXISTS semantic_chunks (
            chunk_seq INTEGER PRIMARY KEY AUTOINCREMENT,
            chunk_id TEXT NOT NULL UNIQUE,
            index_id TEXT NOT NULL REFERENCES semantic_indices(index_id) ON DELETE CASCADE,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id),
            start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
            end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
            chapter TEXT,
            context_header TEXT NOT NULL DEFAULT '',
            header_level TEXT NOT NULL DEFAULT 'L0',
            chunk_hash TEXT NOT NULL,
            vector_blob BLOB
        );
        CREATE INDEX IF NOT EXISTS semantic_chunks_by_index
        ON semantic_chunks (index_id, start_offset, end_offset);
        CREATE INDEX IF NOT EXISTS semantic_chunks_by_doc_hash
        ON semantic_chunks (document_id, chunk_hash);

        CREATE VIRTUAL TABLE IF NOT EXISTS semantic_chunks_fts USING fts5(
            index_id UNINDEXED,
            header_grams,
            body_grams,
            tokenize = 'unicode61'
        );
    """)

    if "embedding_space" not in _table_columns(db, "semantic_indices"):
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "embedding_space" not in _table_columns(db, "semantic_indices"):
                db.execute("ALTER TABLE semantic_indices ADD COLUMN embedding_space TEXT NOT NULL DEFAULT ''")


def read_embedding_config(db):
    prepare_semantic_tables(db)
    row = db.execute("SELECT backend, model FROM semantic_index_configs WHERE id = 1").fetchone()
    if row is None:
        return {"backend": DEFAULT_LOCAL_BACKEND, "model": DEFAULT_LOCAL_MODEL}
    backend, model = _normalize_backend_and_model(row["backend"], row["model"])
    return {"backend": backend, "model": model}


def save_embedding_config(db, backend, model=None):
    prepare_semantic_tables(db)
    clean_backend, clean_model = _normalize_backend_and_model(backend, model)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db:
        db.execute("""
            INSERT INTO semantic_index_configs (id, backend, model, updated_at)
            VALUES (1, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                backend = excluded.backend, model = excluded.model, updated_at = excluded.updated_at
        """, (clean_backend, clean_model, now))
    return read_embedding_config(db)


def load_semantic_source(db, document_id):
    row = db.execute("""
        SELECT document_id, title, text_hash, char_count, normalized_text
        FROM source_documents WHERE document_id = ?
    """, (document_id,)).fetchone()
    if row is None:
        raise SemanticError("找不到对应的原文快照。")
    return row


def _db_file_path(db):
    try:
        rows = db.execute("PRAGMA database_list").fetchall()
        for r in rows:
            if r[1] == "main" and r[2]:
                return str(r[2])
    except sqlite3.Error:
        pass
    return None


# ---------------------------------------------------------------------------
# 向量 BLOB 编解码与本地 Rust ort Broker 客户端
# ---------------------------------------------------------------------------

def normalize_dense(vec):
    norm = math.sqrt(sum(float(v) * float(v) for v in vec))
    if norm <= 1e-12:
        return [0.0 for _ in vec]
    inv = 1.0 / norm
    return [float(v) * inv for v in vec]


def pack_f32_blob(vec):
    normed = normalize_dense(vec)
    return struct.pack(f"<{len(normed)}f", *normed)


def unpack_f32_blob(blob):
    arr = array.array("f")
    arr.frombytes(blob)
    if sys.byteorder != "little":
        arr.byteswap()
    return arr


def dot_f32_blob(query_arr, blob):
    if not blob or len(blob) != len(query_arr) * 4:
        return 0.0
    doc_arr = unpack_f32_blob(blob)
    return float(sum(a * b for a, b in zip(query_arr, doc_arr)))


def local_embed_endpoint():
    url = (os.environ.get("SUBTEXT_LOCAL_EMBED_URL") or "").strip().rstrip("/")
    token = (os.environ.get("SUBTEXT_LOCAL_EMBED_TOKEN") or "").strip()
    if not url or not token:
        return None
    return url, token


def _post_local_broker(path, payload, *, timeout=120):
    ep = local_embed_endpoint()
    if ep is None:
        return None
    url, token = ep
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{url}{path}",
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Subtext-Token": token,
        },
        method="POST",
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            reply = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = str(exc)
        try:
            body = json.loads(exc.read().decode("utf-8"))
            if body.get("error"):
                detail = str(body["error"])
        except (OSError, ValueError):
            pass
        raise SemanticError(f"本机向量推理服务调用失败：{detail}") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise SemanticError(f"本机向量推理服务调用失败：{exc}") from exc
    if not reply.get("ok"):
        raise SemanticError(reply.get("error") or "本机向量推理服务返回错误。")
    return reply


def _local_broker_health():
    ep = local_embed_endpoint()
    if ep is None:
        return None
    url, token = ep
    req = urllib.request.Request(
        f"{url}/health",
        headers={"X-Subtext-Token": token},
        method="GET",
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def local_bge_embed_blobs(texts, *, is_query=False, cancel_token=None, on_batch=None):
    """通过 Rust ort Broker 批量编码文本为小端序 L2 归一化 float32 BLOB 列表。"""
    if not texts:
        return [], LOCAL_VECTOR_DIM
    blobs = []
    dim = LOCAL_VECTOR_DIM
    for i in range(0, len(texts), LOCAL_EMBED_BATCH_SIZE):
        _check_cancelled(cancel_token)
        batch = texts[i:i + LOCAL_EMBED_BATCH_SIZE]
        reply = _post_local_broker("/v1/embed", {"texts": batch, "is_query": is_query})
        if reply is None:
            return None, LOCAL_VECTOR_DIM
        dim = int(reply.get("dim") or LOCAL_VECTOR_DIM)
        raw = base64.b64decode(reply["vectors_b64"])
        stride = dim * 4
        if len(raw) != len(batch) * stride:
            raise SemanticError("本机向量推理返回长度异常。")
        for j in range(len(batch)):
            blobs.append(raw[j * stride:(j + 1) * stride])
        if on_batch is not None:
            on_batch(len(blobs))
    return blobs, dim


def search_dense_blobs(
    db,
    index_id,
    *,
    query=None,
    query_vec=None,
    range_start=None,
    range_end=None,
    top_k=80,
    min_score=0.05,
    embed_fn=None,
):
    """优先委托 Rust ort Broker 做只读 SQLite SIMD 点积；无 Broker 时回退纯 Python BLOB 点积。"""
    db_path = _db_file_path(db)
    ep = local_embed_endpoint()

    # 若外部/单测传入了 query_vec 或需要用 embed_fn 编码，先得到归一化浮点向量。
    q_blob = None
    if query_vec is not None:
        q_blob = pack_f32_blob(query_vec)
    elif embed_fn is not None and query:
        vecs = embed_fn([query])
        if vecs:
            q_blob = pack_f32_blob(vecs[0])

    # 1) 优先走常驻 Rust Broker（单次请求完成 Query 编码 + 只读页缓存 SIMD 扫描，耗时 < 3 ms）。
    if ep is not None and db_path and (q_blob is not None or query):
        payload = {
            "db_path": db_path,
            "index_id": index_id,
            "range_start": range_start,
            "range_end": range_end,
            "top_k": int(top_k),
            "min_score": float(min_score),
        }
        if q_blob is not None:
            payload["query_vec_b64"] = base64.b64encode(q_blob).decode("ascii")
        else:
            payload["query"] = query
        try:
            reply = _post_local_broker("/v1/search_dense", payload, timeout=30)
            if reply is not None:
                return [
                    {
                        "chunk_seq": int(h["chunk_seq"]),
                        "start_offset": int(h["start_offset"]),
                        "end_offset": int(h["end_offset"]),
                        "chapter": h.get("chapter"),
                        "score": float(h["score"]),
                    }
                    for h in (reply.get("hits") or [])
                ]
        except SemanticError:
            if q_blob is None:
                # 若本地模型尚未准备就绪，返回空列表以便优雅降级至 FTS5 通道。
                return []

    # 2) 纯 Python 回退路径（用于独立单测或无 Broker 环境）。
    if q_blob is None:
        return []
    q_arr = unpack_f32_blob(q_blob)
    if range_start is not None and range_end is not None:
        rows = db.execute("""
            SELECT chunk_seq, start_offset, end_offset, chapter, vector_blob
            FROM semantic_chunks
            WHERE index_id = ? AND end_offset > ? AND start_offset < ? AND vector_blob IS NOT NULL
        """, (index_id, int(range_start), int(range_end))).fetchall()
    else:
        rows = db.execute("""
            SELECT chunk_seq, start_offset, end_offset, chapter, vector_blob
            FROM semantic_chunks
            WHERE index_id = ? AND vector_blob IS NOT NULL
        """, (index_id,)).fetchall()

    hits = []
    for row in rows:
        score = dot_f32_blob(q_arr, row["vector_blob"])
        if score >= min_score:
            hits.append({
                "chunk_seq": int(row["chunk_seq"]),
                "start_offset": int(row["start_offset"]),
                "end_offset": int(row["end_offset"]),
                "chapter": row["chapter"],
                "score": score,
            })
    hits.sort(key=lambda h: (-h["score"], h["start_offset"]))
    return hits[:max(1, int(top_k))]


# ---------------------------------------------------------------------------
# SQLite FTS5 双列预切 1/2-gram BM25F
# ---------------------------------------------------------------------------

def encode_fts_grams(text):
    """将中英文文本预切为空格分隔的 2-gram + 去重单字 token，供 SQLite FTS5 unicode61 索引。"""
    if not text:
        return ""
    out = []
    seen_singles = set()
    for seg in _TEXT_SEGMENT_RE.findall(text.lower()):
        if seg.isascii():
            out.append(seg)
        else:
            n = len(seg)
            if n == 1:
                out.append(seg)
                seen_singles.add(seg)
            else:
                for i in range(n - 1):
                    out.append(seg[i:i + 2])
                for ch in seg:
                    if ch not in seen_singles:
                        seen_singles.add(ch)
                        out.append(ch)
    return " ".join(out)


def _fts_quote(token):
    clean = token.replace('"', "").strip()
    return f'"{clean}"' if clean else ""


def compile_fts_queries(raw_query):
    """将用户查询编译为 (primary_match, fallback_match)，兼顾单字、短专名 AND 与自然语言长句 OR。"""
    cleaned = (raw_query or "").strip().lower()
    if not cleaned:
        return None, None
    raw_segs = _TEXT_SEGMENT_RE.findall(cleaned)
    if not raw_segs:
        return None, None

    # 1) 单字检索（PRD 要求支持中文一字查找，如「玉」「剑」）。
    if len(raw_segs) == 1 and not raw_segs[0].isascii() and len(raw_segs[0]) == 1:
        tok = _fts_quote(raw_segs[0])
        return tok, None

    # 2) 短专名/短词（如「林黛玉」「冷香丸」）：优先要求所有 2-gram 共现，不足时回退 OR。
    if len(raw_segs) == 1 and not raw_segs[0].isascii() and 2 <= len(raw_segs[0]) <= 4:
        seg = raw_segs[0]
        grams = [seg[i:i + 2] for i in range(len(seg) - 1)]
        quoted = [_fts_quote(g) for g in dict.fromkeys(grams) if g]
        if len(quoted) == 1:
            return quoted[0], None
        return " AND ".join(quoted), " OR ".join(quoted)

    # 3) 自然语言长句/多词描述：先剥离疑问虚词，再取有效 2-gram 与英文词做 OR 交由 BM25F 排序。
    stripped = _FTS_MULTI_STOP_RE.sub(" ", cleaned)
    terms = []
    seen = set()
    for seg in _TEXT_SEGMENT_RE.findall(stripped):
        if seg.isascii():
            if seg not in seen:
                seen.add(seg)
                terms.append(seg)
        elif len(seg) == 1:
            if seg not in _FTS_SINGLE_STOPWORDS and seg not in seen:
                seen.add(seg)
                terms.append(seg)
        else:
            for i in range(len(seg) - 1):
                g = seg[i:i + 2]
                if g[0] in _FTS_SINGLE_STOPWORDS and g[1] in _FTS_SINGLE_STOPWORDS:
                    continue
                if g not in seen:
                    seen.add(g)
                    terms.append(g)
        if len(terms) >= 24:
            break

    # 若剥离停用词后为空，则回退原始文本切分避免 0 词。
    if not terms:
        for seg in raw_segs:
            if seg.isascii() or len(seg) == 1:
                if seg not in seen:
                    seen.add(seg)
                    terms.append(seg)
            else:
                for i in range(len(seg) - 1):
                    g = seg[i:i + 2]
                    if g not in seen:
                        seen.add(g)
                        terms.append(g)
            if len(terms) >= 20:
                break

    quoted = [_fts_quote(t) for t in terms[:24] if t]
    if not quoted:
        return None, None
    return " OR ".join(quoted), None


def search_fts_chunks(db, index_id, query, *, range_start=None, range_end=None, top_k=100):
    """执行 SQLite FTS5 双列 BM25F 检索（header_grams 权重 1.6，body_grams 权重 1.0）。"""
    primary, fallback = compile_fts_queries(query)
    if not primary:
        return []

    def _run(match_expr):
        if range_start is not None and range_end is not None:
            sql = """
                SELECT c.chunk_seq, c.start_offset, c.end_offset, c.chapter,
                       -bm25(semantic_chunks_fts, 0.0, 1.6, 1.0) AS score
                FROM semantic_chunks_fts
                JOIN semantic_chunks c ON c.chunk_seq = semantic_chunks_fts.rowid
                WHERE semantic_chunks_fts MATCH ?
                  AND c.index_id = ?
                  AND c.end_offset > ?
                  AND c.start_offset < ?
                ORDER BY score DESC, c.start_offset ASC
                LIMIT ?
            """
            params = (match_expr, index_id, int(range_start), int(range_end), int(top_k))
        else:
            sql = """
                SELECT c.chunk_seq, c.start_offset, c.end_offset, c.chapter,
                       -bm25(semantic_chunks_fts, 0.0, 1.6, 1.0) AS score
                FROM semantic_chunks_fts
                JOIN semantic_chunks c ON c.chunk_seq = semantic_chunks_fts.rowid
                WHERE semantic_chunks_fts MATCH ?
                  AND c.index_id = ?
                ORDER BY score DESC, c.start_offset ASC
                LIMIT ?
            """
            params = (match_expr, index_id, int(top_k))
        try:
            rows = db.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        return [
            {
                "chunk_seq": int(r["chunk_seq"]),
                "start_offset": int(r["start_offset"]),
                "end_offset": int(r["end_offset"]),
                "chapter": r["chapter"],
                "score": max(0.0, float(r["score"])),
            }
            for r in rows
        ]

    hits = _run(primary)
    if fallback and len(hits) < 3:
        seen = {h["chunk_seq"] for h in hits}
        for extra in _run(fallback):
            if extra["chunk_seq"] not in seen:
                seen.add(extra["chunk_seq"])
                hits.append(extra)
                if len(hits) >= top_k:
                    break
    return hits


# ---------------------------------------------------------------------------
# 结构化 Contextual Chunking（章节 + L0/L1 防剧透主旨头）
# ---------------------------------------------------------------------------

def _load_chapters(db, document_id):
    has_tbl = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'document_chapters'"
    ).fetchone()
    if has_tbl is None:
        return [], []
    rows = db.execute("""
        SELECT title, start_offset FROM document_chapters
        WHERE document_id = ? ORDER BY start_offset ASC
    """, (document_id,)).fetchall()
    chapters = [
        {"index": idx + 1, "title": str(r["title"] or "").strip(), "start_offset": int(r["start_offset"])}
        for idx, r in enumerate(rows)
    ]
    starts = [c["start_offset"] for c in chapters]
    return chapters, starts


def _chapter_info_at(chapters, chapter_starts, offset):
    if not chapter_starts:
        return None, 1
    pos = bisect.bisect_right(chapter_starts, offset) - 1
    if pos < 0:
        return None, 1
    ch = chapters[pos]
    return ch["title"] or None, ch["index"]


def _load_anti_spoiler_entities(db, document_id, snapshot_hash):
    """加载已建知识实体及其首次揭晓章序，确保第 k 章切片头绝不泄漏未来真名（INV-03）。"""
    has_tbl = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_entities'"
    ).fetchone()
    if has_tbl is None:
        return []
    cols = _table_columns(db, "knowledge_entities")
    has_reveals = "alias_reveals_json" in cols
    sql = (
        "SELECT name, aliases_json, alias_reveals_json FROM knowledge_entities "
        "WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active' LIMIT 200"
        if has_reveals else
        "SELECT name, aliases_json FROM knowledge_entities "
        "WHERE document_id = ? AND snapshot_hash = ? AND lifecycle = 'active' LIMIT 200"
    )
    entries = []
    for row in db.execute(sql, (document_id, snapshot_hash)):
        name = str(row["name"] or "").strip()
        try:
            aliases = [str(a).strip() for a in json.loads(row["aliases_json"] or "[]") if str(a).strip()]
        except ValueError:
            aliases = []
        reveal_map = {}
        if has_reveals:
            try:
                for item in json.loads(row["alias_reveals_json"] or "[]"):
                    if isinstance(item, dict) and item.get("alias"):
                        reveal_map[str(item["alias"]).strip()] = int(item.get("reveal_chapter_index", 1))
            except (ValueError, TypeError):
                pass
        terms = []
        for t in [name, *aliases]:
            if 2 <= len(t) <= 12 and t not in terms:
                terms.append((t, reveal_map.get(t, 1)))
        if terms:
            entries.append((name, terms))
    return entries


def _load_chapter_l1_digests(db, document_id, snapshot_hash, chapters, chapter_starts):
    """仅加载当前快照的 chapter_digest 页面作为 L1 章节主旨头，严禁混入 book_index 全书剧透总纲。"""
    has_tbl = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'llm_wiki_pages'"
    ).fetchone()
    if has_tbl is None:
        return {}
    rows = db.execute("""
        SELECT slug, title, summary, anchors_json FROM llm_wiki_pages
        WHERE document_id = ? AND snapshot_hash = ? AND page_type = 'chapter_digest'
    """, (document_id, snapshot_hash)).fetchall()
    by_chapter = {}
    slug_re = re.compile(r"^chapter_digest/ch-(\d+)$")
    for row in rows:
        summary = re.sub(r"\s+", " ", str(row["summary"] or "").strip())
        if not summary:
            continue
        title = str(row["title"] or "").strip()
        matched_chapters = set()
        m_slug = slug_re.match(str(row["slug"] or "").strip())
        if m_slug:
            matched_chapters.add(int(m_slug.group(1)))
        # 优先按已校验锚点坐标归属章节，严格杜绝错配。
        try:
            anchors = json.loads(row["anchors_json"] or "[]")
        except ValueError:
            anchors = []
        for anc in anchors:
            if isinstance(anc, dict) and anc.get("start_offset") is not None:
                ch_title, ch_idx = _chapter_info_at(chapters, chapter_starts, int(anc["start_offset"]))
                if ch_title:
                    matched_chapters.add(ch_idx)
        # 若无锚点，再按章回标题精确包含匹配。
        if not matched_chapters and title:
            for ch in chapters:
                if ch["title"] and (ch["title"] in title or title in ch["title"]):
                    matched_chapters.add(ch["index"])
        for ch_idx in matched_chapters:
            if ch_idx not in by_chapter:
                by_chapter[ch_idx] = summary
    return by_chapter


def _extract_local_entities(snippet, chapter_index, entity_entries):
    found = []
    seen = set()
    if entity_entries:
        for canonical, terms in entity_entries:
            matched_term = None
            for term, reveal_ch in terms:
                if reveal_ch <= chapter_index and term in snippet:
                    matched_term = term
                    break
            if matched_term:
                # 若规范名尚未在本章揭晓，则展示本章已出现的称呼，严防剧透。
                canonical_reveal = next((rch for t, rch in terms if t == canonical), 1)
                display = canonical if canonical_reveal <= chapter_index else matched_term
                if display not in seen:
                    seen.add(display)
                    found.append(display)
                    if len(found) >= 5:
                        return found
    if len(found) < 4:
        counts = Counter()
        for m in _DIALOGUE_SPEAKER_RE.finditer(snippet):
            cand = m.group(1)
            if cand not in _SPEAKER_STOPWORDS and cand not in seen:
                counts[cand] += 1
        for cand, _ in counts.most_common(4 - len(found)):
            seen.add(cand)
            found.append(cand)
    return found[:5]


def _build_context_header(chapter_title, l1_digest, local_entities):
    parts = []
    if chapter_title:
        parts.append(f"【章节】{chapter_title[:26]}")
    level = "L0"
    if l1_digest:
        parts.append(f"【提要】{l1_digest[:50]}")
        level = "L1"
    if local_entities:
        limit = 3 if l1_digest else 5
        parts.append(f"【出场】{'、'.join(local_entities[:limit])}")
    header = " ".join(parts).strip()
    if len(header) > HEADER_MAX_CHARS:
        header = header[:HEADER_MAX_CHARS].rstrip()
    return header, level


def _snap_chunk_end(text, start, target_end, total):
    if target_end >= total:
        return total
    lo = max(start + CHUNK_SIZE // 2, target_end - SNAP_WINDOW)
    hi = min(total, target_end + SNAP_WINDOW)
    window = text[lo:hi]
    best = None
    for m in _SENTENCE_BOUNDARY_RE.finditer(window):
        pos = lo + m.end()
        if best is None or abs(pos - target_end) < abs(best - target_end):
            best = pos
    return best if best is not None and best > start else target_end


def _chunk_content_hash(context_header, body_text):
    return hashlib.sha256(f"{context_header}\0{body_text}".encode("utf-8")).hexdigest()[:32]


def slice_contextual_chunks(db, source):
    """执行句界感知切分并组装 L0/L1 防剧透上下文头，覆盖全书不截断。"""
    text = source["normalized_text"]
    doc_id = source["document_id"]
    snap_hash = source["text_hash"]
    total = len(text)
    if total == 0:
        return []

    chapters, chapter_starts = _load_chapters(db, doc_id)
    entity_entries = _load_anti_spoiler_entities(db, doc_id, snap_hash)
    l1_digests = _load_chapter_l1_digests(db, doc_id, snap_hash, chapters, chapter_starts)

    chunks = []
    pos = 0
    while pos < total:
        raw_end = min(total, pos + CHUNK_SIZE)
        end = _snap_chunk_end(text, pos, raw_end, total)
        snippet = text[pos:end]
        if snippet.strip():
            ch_title, ch_idx = _chapter_info_at(chapters, chapter_starts, pos)
            local_entities = _extract_local_entities(snippet, ch_idx, entity_entries)
            header, header_level = _build_context_header(ch_title, l1_digests.get(ch_idx), local_entities)
            chunks.append({
                "start_offset": pos,
                "end_offset": end,
                "chapter": ch_title,
                "context_header": header,
                "header_level": header_level,
                "text": snippet,
                "chunk_hash": _chunk_content_hash(header, snippet),
            })
        if end >= total:
            break
        next_pos = max(pos + 1, end - CHUNK_OVERLAP)
        if next_pos <= pos:
            next_pos = end
        pos = next_pos
    return chunks


# ---------------------------------------------------------------------------
# 端点校验、状态查询、增量构建与章节刷新
# ---------------------------------------------------------------------------

def embedding_endpoint(db, backend):
    if backend in (DEFAULT_LOCAL_BACKEND, LEGACY_LOCAL_BACKEND):
        return None
    return read_compat_config(db)


def embedding_space_key(compat):
    # A legacy external index has no recorded endpoint and must be rebuilt.
    return hashlib.sha256(compat["base_url"].encode("utf-8")).hexdigest() if compat else ""


def checked_embedding_endpoint(db, backend, expected_external_endpoint):
    compat = embedding_endpoint(db, backend)
    external = compat["base_url"] if compat and not compat["is_local"] else None
    if external != expected_external_endpoint:
        raise SemanticError("请刷新语义检索状态，并使用当前向量端点重新发起操作。")
    return compat


def embed_for_document(db, compat, model, texts, document_id, task_kind):
    api_key = load_api_key()
    prompt_tokens = None

    def read_usage(tokens):
        nonlocal prompt_tokens
        prompt_tokens = tokens

    status = "failed"
    try:
        vectors = openai_compat_embed(compat["base_url"], api_key, model, texts, on_usage=read_usage)
        status = "completed"
        return vectors
    finally:
        completion_tokens = 0 if prompt_tokens is not None else None
        record_usage(db, "openai_compat", model, task_kind, 1, status,
                     prompt_tokens, completion_tokens, document_id=document_id)


def semantic_status(db, document_id, *, config=None):
    prepare_semantic_tables(db)
    source = load_semantic_source(db, document_id)
    cfg = config if config is not None else read_embedding_config(db)
    backend, model = _normalize_backend_and_model(cfg["backend"], cfg["model"])
    compat = embedding_endpoint(db, backend)
    external_endpoint = compat["base_url"] if compat and not compat["is_local"] else None
    exact = db.execute("""
        SELECT index_id, backend, model, vector_dim, chunk_count, l1_enriched_count, created_at
        FROM semantic_indices
        WHERE document_id = ? AND snapshot_hash = ? AND backend = ? AND model = ? AND embedding_space = ?
    """, (document_id, source["text_hash"], backend, model, embedding_space_key(compat))).fetchone()
    if exact is not None:
        dense_count = int(db.execute(
            "SELECT COUNT(*) FROM semantic_chunks WHERE index_id = ? AND vector_blob IS NOT NULL",
            (exact["index_id"],),
        ).fetchone()[0])
        return {
            "status": "ready",
            "external_endpoint": external_endpoint,
            "backend": exact["backend"],
            "model": exact["model"],
            "vector_dim": int(exact["vector_dim"]),
            "chunk_count": int(exact["chunk_count"]),
            "dense_chunk_count": dense_count,
            "dense_ready": dense_count > 0,
            "fts_ready": True,
            "l1_enriched_count": int(exact["l1_enriched_count"] or 0),
            "created_at": exact["created_at"],
            "incompatible_reason": None,
        }
    other = db.execute("""
        SELECT backend, model, snapshot_hash FROM semantic_indices
        WHERE document_id = ? ORDER BY created_at DESC LIMIT 1
    """, (document_id,)).fetchone()
    if other is not None:
        reason = (
            f"已有索引与当前快照或向量配置（{backend} / {model} / 当前端点）不兼容；"
            "不同向量空间不混用，请安全重建索引（不改变原文坐标）。"
        )
        return {
            "status": "incompatible",
            "external_endpoint": external_endpoint,
            "backend": backend,
            "model": model,
            "vector_dim": LOCAL_VECTOR_DIM if backend == DEFAULT_LOCAL_BACKEND else 0,
            "chunk_count": 0,
            "dense_chunk_count": 0,
            "dense_ready": False,
            "fts_ready": False,
            "l1_enriched_count": 0,
            "created_at": None,
            "incompatible_reason": reason,
        }
    return {
        "status": "not_built",
        "external_endpoint": external_endpoint,
        "backend": backend,
        "model": model,
        "vector_dim": LOCAL_VECTOR_DIM if backend == DEFAULT_LOCAL_BACKEND else 0,
        "chunk_count": 0,
        "dense_chunk_count": 0,
        "dense_ready": False,
        "fts_ready": False,
        "l1_enriched_count": 0,
        "created_at": None,
        "incompatible_reason": None,
    }


def _load_reusable_blobs(db, backend, model, embedding_space, document_ids):
    """从同 (backend, model) 的现有或前序追更快照中加载可复用的 vector_blob（按 chunk_hash 精确匹配）。"""
    doc_ids = [d for d in dict.fromkeys(document_ids) if d]
    if not doc_ids:
        return {}, None
    placeholders = ",".join("?" for _ in doc_ids)
    rows = db.execute(f"""
        SELECT c.chunk_hash, c.vector_blob, i.vector_dim
        FROM semantic_chunks c
        JOIN semantic_indices i ON i.index_id = c.index_id
        WHERE i.backend = ? AND i.model = ? AND i.embedding_space = ?
          AND c.document_id IN ({placeholders})
          AND c.vector_blob IS NOT NULL
    """, (backend, model, embedding_space, *doc_ids)).fetchall()
    cached = {}
    cached_dim = None
    for row in rows:
        h = row["chunk_hash"]
        if h not in cached and row["vector_blob"]:
            cached[h] = bytes(row["vector_blob"])
            cached_dim = int(row["vector_dim"] or 0) or cached_dim
    return cached, cached_dim


def _embed_passage_texts(
    db,
    backend,
    model,
    compat,
    document_id,
    texts,
    *,
    embed_fn=None,
    allow_fts_only=False,
    cancel_token=None,
    on_batch=None,
):
    if not texts:
        return [], LOCAL_VECTOR_DIM
    if backend == DEFAULT_LOCAL_BACKEND:
        if embed_fn is not None:
            raw_vecs = []
            for i in range(0, len(texts), LOCAL_EMBED_BATCH_SIZE):
                _check_cancelled(cancel_token)
                raw_vecs.extend(embed_fn(texts[i:i + LOCAL_EMBED_BATCH_SIZE]))
                if on_batch is not None:
                    on_batch(len(raw_vecs))
            if not raw_vecs:
                return [None for _ in texts], LOCAL_VECTOR_DIM
            dim = len(raw_vecs[0])
            return [pack_f32_blob(v) for v in raw_vecs], dim
        if local_embed_endpoint() is not None:
            try:
                blobs, dim = local_bge_embed_blobs(
                    texts, is_query=False, cancel_token=cancel_token, on_batch=on_batch
                )
                if blobs is not None:
                    return blobs, dim
            except SemanticCancelledError:
                raise
            except SemanticError:
                if not allow_fts_only:
                    raise
        # 无本机 Rust ort Broker（如独立 Python 单测或模型未就绪降级）：优雅保留 FTS5 BM25F 索引。
        return [None for _ in texts], LOCAL_VECTOR_DIM

    caller = embed_fn or (lambda batch: embed_for_document(db, compat, model, batch, document_id, "embedding_index"))
    blobs = []
    dim = 0
    for i in range(0, len(texts), REMOTE_EMBED_BATCH_SIZE):
        _check_cancelled(cancel_token)
        batch = texts[i:i + REMOTE_EMBED_BATCH_SIZE]
        raw_vecs = caller(batch)
        for v in raw_vecs:
            dim = dim or len(v)
            blobs.append(pack_f32_blob(v))
        if on_batch is not None:
            on_batch(len(blobs))
    return blobs, dim or LOCAL_VECTOR_DIM


def build_semantic_index(
    db,
    document_id,
    embed_fn=None,
    *,
    expected_external_endpoint=None,
    config=None,
    reuse_from_document_id=None,
    allow_fts_only=False,
    cancel_token=None,
    on_progress=None,
):
    """构建或安全重建混合语义索引（Contextual Chunking + FTS5 1/2-gram BM25F + BLOB 向量）。"""
    prepare_semantic_tables(db)
    source = load_semantic_source(db, document_id)
    cfg = config if config is not None else read_embedding_config(db)
    backend, model = _normalize_backend_and_model(cfg["backend"], cfg["model"])
    compat = checked_embedding_endpoint(db, backend, expected_external_endpoint)
    embedding_space = embedding_space_key(compat)

    _check_cancelled(cancel_token)
    _emit_index_progress("chunking", 0, 1, on_progress=on_progress)
    chunks = slice_contextual_chunks(db, source)
    if not chunks:
        raise SemanticError("当前文档没有可用于建立检索索引的有效正文。")
    total_chunks = len(chunks)

    # 增量缓存复用：同快照重建或追更追加新章时跳过未变更切片的向量推理。
    cached_blobs, cached_dim = _load_reusable_blobs(db, backend, model, embedding_space, [document_id, reuse_from_document_id])
    missing_indices = []
    missing_inputs = []
    blobs = [None] * total_chunks
    for idx, ch in enumerate(chunks):
        hit = cached_blobs.get(ch["chunk_hash"])
        if hit is not None:
            blobs[idx] = hit
        else:
            missing_indices.append(idx)
            embed_input = f"{ch['context_header']}\n{ch['text']}" if ch["context_header"] else ch["text"]
            missing_inputs.append(embed_input)

    reused_count = total_chunks - len(missing_inputs)
    _emit_index_progress("embedding", reused_count, total_chunks, on_progress=on_progress)

    vector_dim = cached_dim or LOCAL_VECTOR_DIM
    if missing_inputs:
        new_blobs, computed_dim = _embed_passage_texts(
            db,
            backend,
            model,
            compat,
            document_id,
            missing_inputs,
            embed_fn=embed_fn,
            allow_fts_only=allow_fts_only,
            cancel_token=cancel_token,
            on_batch=lambda encoded: _emit_index_progress(
                "embedding", min(total_chunks, reused_count + encoded), total_chunks, on_progress=on_progress
            ),
        )
        vector_dim = computed_dim or vector_dim
        for pos_idx, blob in zip(missing_indices, new_blobs):
            blobs[pos_idx] = blob

    _check_cancelled(cancel_token)
    _emit_index_progress("writing_fts", total_chunks, total_chunks, on_progress=on_progress)

    l1_count = sum(1 for ch in chunks if ch["header_level"] == "L1")
    index_id = uuid4().hex
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    with db:
        old_rows = db.execute("""
            SELECT index_id FROM semantic_indices
            WHERE document_id = ? AND backend = ? AND model = ?
        """, (document_id, backend, model)).fetchall()
        for old in old_rows:
            _delete_fts_for_chunks(db, index_id=old["index_id"])
            db.execute("DELETE FROM semantic_indices WHERE index_id = ?", (old["index_id"],))

        db.execute("""
            INSERT INTO semantic_indices (
                index_id, document_id, snapshot_hash, backend, model, embedding_space, vector_dim,
                chunk_size, chunk_overlap, chunk_count, l1_enriched_count, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            index_id, document_id, source["text_hash"], backend, model, embedding_space, vector_dim,
            CHUNK_SIZE, CHUNK_OVERLAP, len(chunks), l1_count, now,
        ))

        fts_rows = []
        for ch, blob in zip(chunks, blobs):
            cur = db.execute("""
                INSERT INTO semantic_chunks (
                    chunk_id, index_id, document_id, start_offset, end_offset,
                    chapter, context_header, header_level, chunk_hash, vector_blob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                uuid4().hex, index_id, document_id, ch["start_offset"], ch["end_offset"],
                ch["chapter"], ch["context_header"], ch["header_level"], ch["chunk_hash"], blob,
            ))
            fts_rows.append((
                cur.lastrowid,
                index_id,
                encode_fts_grams(ch["context_header"]),
                encode_fts_grams(ch["text"]),
            ))
        db.executemany(
            "INSERT INTO semantic_chunks_fts (rowid, index_id, header_grams, body_grams) VALUES (?, ?, ?, ?)",
            fts_rows,
        )

    return semantic_status(db, document_id, config={"backend": backend, "model": model})


def refresh_chapter_semantic_headers(db, document_id, range_start, range_end, *, embed_fn=None):
    """章回 Wiki 提要更新后，仅增量刷新受影响章节切片的 L1 上下文头、FTS5 与向量（零全书重算）。"""
    prepare_semantic_tables(db)
    source = load_semantic_source(db, document_id)
    idx_rows = db.execute("""
        SELECT index_id, backend, model FROM semantic_indices
        WHERE document_id = ? AND snapshot_hash = ? AND backend = ?
    """, (document_id, source["text_hash"], DEFAULT_LOCAL_BACKEND)).fetchall()
    if not idx_rows:
        return {"updated": 0}

    chapters, chapter_starts = _load_chapters(db, document_id)
    entity_entries = _load_anti_spoiler_entities(db, document_id, source["text_hash"])
    l1_digests = _load_chapter_l1_digests(db, document_id, source["text_hash"], chapters, chapter_starts)
    text = source["normalized_text"]

    total_updated = 0
    for idx_row in idx_rows:
        index_id = idx_row["index_id"]
        target_rows = db.execute("""
            SELECT chunk_seq, start_offset, end_offset, chapter, chunk_hash
            FROM semantic_chunks
            WHERE index_id = ? AND end_offset > ? AND start_offset < ?
            ORDER BY start_offset ASC
        """, (index_id, int(range_start), int(range_end))).fetchall()
        changed = []
        for row in target_rows:
            s_off, e_off = int(row["start_offset"]), int(row["end_offset"])
            snippet = text[s_off:e_off]
            ch_title, ch_idx = _chapter_info_at(chapters, chapter_starts, s_off)
            local_entities = _extract_local_entities(snippet, ch_idx, entity_entries)
            header, header_level = _build_context_header(ch_title, l1_digests.get(ch_idx), local_entities)
            new_hash = _chunk_content_hash(header, snippet)
            if new_hash != row["chunk_hash"]:
                changed.append({
                    "chunk_seq": int(row["chunk_seq"]),
                    "chapter": ch_title,
                    "context_header": header,
                    "header_level": header_level,
                    "chunk_hash": new_hash,
                    "text": snippet,
                    "embed_input": f"{header}\n{snippet}" if header else snippet,
                })
        if not changed:
            continue

        new_blobs, _ = _embed_passage_texts(
            db,
            DEFAULT_LOCAL_BACKEND,
            idx_row["model"],
            None,
            document_id,
            [item["embed_input"] for item in changed],
            embed_fn=embed_fn,
            allow_fts_only=True,
        )
        with db:
            for item, blob in zip(changed, new_blobs):
                db.execute("""
                    UPDATE semantic_chunks
                    SET chapter = ?, context_header = ?, header_level = ?, chunk_hash = ?, vector_blob = COALESCE(?, vector_blob)
                    WHERE chunk_seq = ?
                """, (item["chapter"], item["context_header"], item["header_level"], item["chunk_hash"], blob, item["chunk_seq"]))
                db.execute("DELETE FROM semantic_chunks_fts WHERE rowid = ?", (item["chunk_seq"],))
                db.execute(
                    "INSERT INTO semantic_chunks_fts (rowid, index_id, header_grams, body_grams) VALUES (?, ?, ?, ?)",
                    (item["chunk_seq"], index_id, encode_fts_grams(item["context_header"]), encode_fts_grams(item["text"])),
                )
            l1_cnt = int(db.execute(
                "SELECT COUNT(*) FROM semantic_chunks WHERE index_id = ? AND header_level = 'L1'",
                (index_id,),
            ).fetchone()[0])
            db.execute("UPDATE semantic_indices SET l1_enriched_count = ? WHERE index_id = ?", (l1_cnt, index_id))
        total_updated += len(changed)
    return {"updated": total_updated}


def ensure_local_semantic_index(
    db,
    document_id,
    *,
    skip_short=False,
    reuse_from_document_id=None,
    embed_fn=None,
    cancel_token=None,
    on_progress=None,
):
    config = {"backend": DEFAULT_LOCAL_BACKEND, "model": DEFAULT_LOCAL_MODEL}
    status = semantic_status(db, document_id, config=config)
    if status["status"] == "ready":
        # 若此前是在无模型降级状态下只建了 FTS5，而此刻本机 Rust ort 模型已就绪，则自动补齐稠密向量。
        health = _local_broker_health()
        if status.get("dense_ready") or not (health and health.get("model_available")):
            return status
    if skip_short:
        source = load_semantic_source(db, document_id)
        if int(source["char_count"] or 0) <= SHORT_DIRECT_SKIP_CHARS:
            return {**status, "skipped_short": True}
    return build_semantic_index(
        db,
        document_id,
        embed_fn=embed_fn,
        config=config,
        reuse_from_document_id=reuse_from_document_id,
        allow_fts_only=True,
        cancel_token=cancel_token,
        on_progress=on_progress,
    )


# ---------------------------------------------------------------------------
# 统一混合召回核心（FTS5 BM25F + Dense BLOB 精确点积 + RRF 融合）
# ---------------------------------------------------------------------------

def resolve_active_index_row(db, document_id, snapshot_hash, *, prefer_configured=True, expected_external_endpoint=None, strict=False):
    """查找当前快照匹配的检索索引行；默认优先当前配置空间，跨章研究可自动采用已就绪的本地或兼容向量空间。"""
    prepare_semantic_tables(db)
    cfg = read_embedding_config(db)
    backend, model = cfg["backend"], cfg["model"]

    if prefer_configured:
        compat = checked_embedding_endpoint(db, backend, expected_external_endpoint) if strict else embedding_endpoint(db, backend)
        exact = db.execute("""
            SELECT * FROM semantic_indices
            WHERE document_id = ? AND snapshot_hash = ? AND backend = ? AND model = ? AND embedding_space = ?
            ORDER BY created_at DESC LIMIT 1
        """, (document_id, snapshot_hash, backend, model, embedding_space_key(compat))).fetchone()
        if exact is not None:
            return exact, compat
        if strict:
            st = semantic_status(db, document_id)
            if st["status"] == "incompatible":
                raise SemanticError(st["incompatible_reason"])
            raise SemanticError("当前版本尚未构建与当前配置匹配的检索索引，请先点击构建索引（精确搜索仍可用）。")

    # 非严格模式（如后台研究通道）：优先使用当前配置已就绪索引，其次回退当前快照的 local_bge 索引。
    fallback_local = db.execute("""
        SELECT * FROM semantic_indices
        WHERE document_id = ? AND snapshot_hash = ? AND backend = ?
        ORDER BY created_at DESC LIMIT 1
    """, (document_id, snapshot_hash, DEFAULT_LOCAL_BACKEND)).fetchone()
    if fallback_local is not None:
        return fallback_local, None
    return None, None


def hybrid_retrieve_chunks(
    db,
    document_id,
    query,
    *,
    range_start=None,
    range_end=None,
    top_k=20,
    embed_fn=None,
    expected_external_endpoint=None,
    strict=False,
    allow_external_query=False,
):
    """统一混合检索接口：在授权范围 [range_start, range_end) 内并行跑 FTS5 BM25F 与 Dense BLOB 点积，经 RRF (k=60) 融合。"""
    clean_q = (query or "").strip()
    if not clean_q:
        return {"ready": False, "backend": None, "model": None, "channels": [], "hits": []}

    source = load_semantic_source(db, document_id)
    idx_row, compat = resolve_active_index_row(
        db,
        document_id,
        source["text_hash"],
        prefer_configured=True,
        expected_external_endpoint=expected_external_endpoint,
        strict=strict,
    )
    if idx_row is None:
        return {"ready": False, "backend": None, "model": None, "channels": [], "hits": []}

    index_id = idx_row["index_id"]
    backend = idx_row["backend"]
    model = idx_row["model"]
    fetch_k = max(60, min(160, int(top_k) * 5))

    # 通道 A：SQLite FTS5 双列 1/2-gram BM25F
    fts_hits = search_fts_chunks(
        db, index_id, clean_q, range_start=range_start, range_end=range_end, top_k=fetch_k
    )

    # 通道 B：Dense BLOB 精确点积（Rust SIMD 优先，纯 Python 回退）
    dense_hits = []
    if backend == DEFAULT_LOCAL_BACKEND:
        dense_hits = search_dense_blobs(
            db,
            index_id,
            query=clean_q,
            range_start=range_start,
            range_end=range_end,
            top_k=fetch_k,
            min_score=0.05,
            embed_fn=embed_fn,
        )
    elif backend == "openai_compat" and (allow_external_query or (compat and compat.get("is_local"))):
        # 仅在用户主动发起搜索（strict/allow_external_query）或本机 loopback Ollama/LM Studio 端点时编码 Query，守住 T21 零静默外发红线。
        caller = embed_fn or (
            lambda texts: embed_for_document(db, compat, model, texts, document_id, "embedding_search")
        )
        try:
            q_vecs = caller([clean_q])
            if q_vecs:
                dense_hits = search_dense_blobs(
                    db,
                    index_id,
                    query_vec=q_vecs[0],
                    range_start=range_start,
                    range_end=range_end,
                    top_k=fetch_k,
                    min_score=0.05,
                )
        except (SemanticError, EngineError):
            if strict:
                raise
            dense_hits = []

    channels_used = []
    if fts_hits:
        channels_used.append("fts5_bm25")
    if dense_hits:
        channels_used.append("dense_bge" if backend == DEFAULT_LOCAL_BACKEND else "dense_compat")

    # RRF 融合（k = 60）
    fused = {}
    for rank, item in enumerate(fts_hits, start=1):
        seq = item["chunk_seq"]
        entry = fused.setdefault(seq, {
            "chunk_seq": seq,
            "start_offset": item["start_offset"],
            "end_offset": item["end_offset"],
            "chapter": item["chapter"],
            "rrf_score": 0.0,
            "fts_score": 0.0,
            "dense_score": 0.0,
            "channels": [],
        })
        entry["rrf_score"] += RRF_WEIGHT_FTS / (RRF_K + rank)
        entry["fts_score"] = item["score"]
        entry["channels"].append("fts5_bm25")

    for rank, item in enumerate(dense_hits, start=1):
        seq = item["chunk_seq"]
        entry = fused.setdefault(seq, {
            "chunk_seq": seq,
            "start_offset": item["start_offset"],
            "end_offset": item["end_offset"],
            "chapter": item["chapter"],
            "rrf_score": 0.0,
            "fts_score": 0.0,
            "dense_score": 0.0,
            "channels": [],
        })
        entry["rrf_score"] += RRF_WEIGHT_DENSE / (RRF_K + rank)
        entry["dense_score"] = item["score"]
        entry["channels"].append("dense_bge" if backend == DEFAULT_LOCAL_BACKEND else "dense_compat")

    ranked = sorted(
        fused.values(),
        key=lambda e: (-e["rrf_score"], -e["dense_score"], -e["fts_score"], e["start_offset"]),
    )[:max(1, int(top_k))]

    # 将 RRF 分数线性归一至 [0, 1] 便于展示与下游阈值判断，同时保留原始通道分。
    max_possible_rrf = (
        (RRF_WEIGHT_FTS / (RRF_K + 1.0)) + (RRF_WEIGHT_DENSE / (RRF_K + 1.0))
        if (fts_hits and dense_hits)
        else (RRF_WEIGHT_DENSE / (RRF_K + 1.0) if dense_hits else RRF_WEIGHT_FTS / (RRF_K + 1.0))
    )
    text = source["normalized_text"]
    hits_out = []
    for item in ranked:
        s_off = item["start_offset"] if range_start is None else max(int(range_start), item["start_offset"])
        e_off = item["end_offset"] if range_end is None else min(int(range_end), item["end_offset"])
        if e_off <= s_off:
            continue
        snippet = text[s_off:e_off]
        norm_score = min(1.0, item["rrf_score"] / max(1e-9, max_possible_rrf))
        hits_out.append({
            "chunk_seq": item["chunk_seq"],
            "start_offset": s_off,
            "end_offset": e_off,
            "chapter": item["chapter"],
            "score": round(float(norm_score), 4),
            "rrf_score": round(float(item["rrf_score"]), 6),
            "fts_score": round(float(item["fts_score"]), 4),
            "dense_score": round(float(item["dense_score"]), 4),
            "channels": item["channels"],
            "snippet": snippet[:180] + ("…" if len(snippet) > 180 else ""),
            "quote": snippet[:60],
        })

    return {
        "ready": True,
        "backend": backend,
        "model": model,
        "channels": channels_used,
        "hits": hits_out,
    }


def semantic_search(db, document_id, query, limit=12, embed_fn=None, *, expected_external_endpoint=None):
    prepare_semantic_tables(db)
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 200:
        raise SemanticError("请输入 1 至 200 个字符的检索描述或句子。")
    top_k = max(1, min(30, int(limit)))
    retrieved = hybrid_retrieve_chunks(
        db,
        document_id,
        query.strip(),
        top_k=top_k,
        embed_fn=embed_fn,
        expected_external_endpoint=expected_external_endpoint,
        strict=True,
        allow_external_query=True,
    )
    backend = retrieved["backend"] or DEFAULT_LOCAL_BACKEND
    model = retrieved["model"] or DEFAULT_LOCAL_MODEL
    has_dense = any(c.startswith("dense_") for c in retrieved["channels"])
    if backend == DEFAULT_LOCAL_BACKEND:
        disclaimer = (
            "混合语义检索融合本机中文语义向量与 FTS5 词法排序，不保证穷尽全书原文；逐字穷尽请切换「精确搜索」。"
            if has_dense else
            "当前以本机 FTS5 词法相似度召回（本地向量模型就绪后自动启用语义融合）；逐字穷尽请切换「精确搜索」。"
        )
    else:
        disclaimer = "混合语义检索结合所选向量模型与 FTS5 词法排序，不保证穷尽全书原文；逐字穷尽请切换「精确搜索」。"
    return {
        "backend": backend,
        "model": model,
        "channels": retrieved["channels"],
        "disclaimer": disclaimer,
        "results": retrieved["hits"],
    }


def semantic_main():
    cancel_event = threading.Event()

    def _on_cancel_signal(_signum, _frame):
        cancel_event.set()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_cancel_signal)
            except (OSError, ValueError):
                pass
    try:
        request = json.load(sys.stdin)
        command = request["command"]
        with closing(sqlite3.connect(Path(sys.argv[1]), timeout=30)) as db:
            db.row_factory = sqlite3.Row
            prepare_semantic_tables(db)
            if command == "read_config":
                data = read_embedding_config(db)
            elif command == "save_config":
                data = save_embedding_config(db, request["backend"], request.get("model"))
            elif command == "status":
                data = semantic_status(db, request["document_id"])
            elif command == "build":
                data = build_semantic_index(
                    db,
                    request["document_id"],
                    expected_external_endpoint=request.get("expected_external_endpoint"),
                    cancel_token=cancel_event,
                )
            elif command == "ensure_local":
                data = ensure_local_semantic_index(
                    db,
                    request["document_id"],
                    skip_short=bool(request.get("skip_short", False)),
                    reuse_from_document_id=request.get("reuse_from_document_id"),
                    cancel_token=cancel_event,
                )
            elif command == "search":
                data = semantic_search(
                    db,
                    request["document_id"],
                    request["query"],
                    request.get("limit", 12),
                    expected_external_endpoint=request.get("expected_external_endpoint"),
                )
            else:
                raise SemanticError("不支持的检索索引操作。")
        reply = {"status": "success", "data": data}
    except (SemanticError, EngineError) as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        reply = {"status": "failure", "error": "无法完成索引或检索操作，请重试。"}
    print(json.dumps(reply, ensure_ascii=True))

