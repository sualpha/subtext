use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    io::{self, BufRead, BufReader, Cursor, Read, Write},
    process::{Child, ChildStdin, ChildStdout},
    sync::{mpsc, Arc, Mutex},
    thread,
    time::{Duration, Instant},
};
use tauri::{AppHandle, Manager};
use uuid::Uuid;

const ROUTER: &str = concat!(
    include_str!("../../backend/core/agent_task_schema.py"), "\n",
    include_str!("../../backend/core/agent_router.py"),
);
const ROUTER_ERROR: &str = "本地任务调度器不可用。";
const ROUTER_INTERRUPTED: &str = "本地任务调度器已中断，请在任务中心查看。";

#[derive(Default)]
pub struct TaskBridge(Mutex<BridgeState>);

#[derive(Default)]
struct BridgeState {
    router: Option<RouterClient>,
    failures: u8,
    recovered_indexes: bool,
}

struct WorkerChannels {
    output: mpsc::Sender<Vec<u8>>,
    exit: mpsc::Sender<io::Result<WorkerExit>>,
    legacy: Option<(&'static str, u64)>,
}

#[derive(Default)]
struct Routes {
    workers: HashMap<String, WorkerChannels>,
    requests: HashMap<String, mpsc::Sender<Result<Value, String>>>,
    closed: bool,
}

pub struct Wire {
    input: Mutex<ChildStdin>,
    token: String,
    routes: Mutex<Routes>,
}

impl Wire {
    fn send(&self, mut frame: Value) -> io::Result<()> {
        frame["token"] = json!(self.token);
        let mut input = self.input.lock().map_err(|_| io::Error::other(ROUTER_ERROR))?;
        serde_json::to_writer(&mut *input, &frame)?;
        input.write_all(b"\n")?;
        input.flush()
    }

    fn fail_routes(&self) {
        if let Ok(mut routes) = self.routes.lock() {
            routes.closed = true;
            for (_, route) in routes.workers.drain() {
                let _ = route.exit.send(Err(io::Error::other(ROUTER_INTERRUPTED)));
            }
            for (_, route) in routes.requests.drain() {
                let _ = route.send(Err(ROUTER_INTERRUPTED.into()));
            }
        }
    }

    fn route(&self, frame: Value) {
        let Ok(mut routes) = self.routes.lock() else { return };
        let kind = frame["kind"].as_str().unwrap_or_default();
        if let Some(id) = frame["request_id"].as_str() {
            if let Some(route) = routes.requests.remove(id) {
                let result = if kind == "reply" { Ok(frame["data"].clone()) } else { Err(ROUTER_ERROR.into()) };
                let _ = route.send(result);
            }
        } else if let Some(id) = frame["task_id"].as_str() {
            match kind {
                "out" => {
                    if let (Some(route), Some(bytes)) = (routes.workers.get(id), frame["data"].as_str()) {
                        if let Ok(bytes) = STANDARD.decode(bytes) {
                            let _ = route.output.send(bytes);
                        }
                    }
                }
                "exit" | "error" | "need_script" | "duplicate" => {
                    if let Some(route) = routes.workers.remove(id) {
                        let result = match kind {
                            "exit" if frame["code"] != 0 && frame["reason"] == "watchdog_stall" =>
                                Err(io::Error::other("后台任务长时间无响应，已结束。")),
                            "exit" => Ok(WorkerExit { code: frame["code"].as_i64().and_then(|code| i32::try_from(code).ok()) }),
                            "duplicate" => Err(io::Error::other("相同任务已在后台运行。")),
                            _ => Err(io::Error::other(ROUTER_ERROR)),
                        };
                        let _ = route.exit.send(result);
                    }
                }
                _ => {}
            }
        }
    }
}

struct RouterClient {
    child: Child,
    wire: Arc<Wire>,
    scripts: HashSet<String>,
}

impl RouterClient {
    fn start(app: &AppHandle) -> Result<Self, String> {
        let mut token = [0u8; 32];
        getrandom::fill(&mut token).map_err(|_| ROUTER_ERROR)?;
        let token: String = token.iter().map(|byte| format!("{byte:02x}")).collect();
        let mut child = super::spawn_python_with_endpoint(app, ROUTER, None)?;
        let Some(input) = child.stdin.take() else {
            let _ = child.kill();
            let _ = child.wait();
            return Err(ROUTER_ERROR.into());
        };
        let Some(output) = child.stdout.take() else {
            let _ = child.kill();
            let _ = child.wait();
            return Err(ROUTER_ERROR.into());
        };
        let wire = Arc::new(Wire { input: Mutex::new(input), token, routes: Mutex::new(Routes::default()) });
        let reader_wire = Arc::clone(&wire);
        let events = app.clone();
        let (ready, started) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let mut lines = BufReader::new(output).lines();
            let first = lines.next().and_then(Result::ok).and_then(|line| serde_json::from_str::<Value>(&line).ok());
            if first.is_some_and(|frame| frame["kind"] == "ready" && frame["protocol"] == 1) {
                let _ = ready.send(());
                drop(ready);
                for line in lines.map_while(Result::ok) {
                    if let Ok(frame) = serde_json::from_str::<Value>(&line) {
                        match frame["kind"].as_str() {
                            Some("task_update") => { crate::companion_gateway::emit_all(&events, "agent-task-update", &frame["task"]); }
                            Some("suggestion") => { crate::companion_gateway::emit_all(&events, "agent-suggestion-changed", &frame["document_id"]); }
                            _ => reader_wire.route(frame),
                        }
                    }
                }
            }
            reader_wire.fail_routes();
        });
        let mut client = Self { child, wire, scripts: HashSet::new() };
        if client.wire.send(json!({"op":"hello", "protocol":1, "bootstrap":super::ENGINE_BOOTSTRAP, "notify":true})).is_err()
            || started.recv_timeout(Duration::from_secs(12)).is_err()
        {
            let _ = client.child.kill();
            let _ = client.child.wait();
            return Err(ROUTER_ERROR.into());
        }
        Ok(client)
    }

    fn running(&mut self) -> bool {
        self.child.try_wait().is_ok_and(|exit| exit.is_none())
            && self.wire.routes.lock().is_ok_and(|routes| !routes.closed)
    }

    fn cache_script(&mut self, script: &str) -> Result<String, String> {
        let digest = format!("{:x}", Sha256::digest(script.as_bytes()));
        if !self.scripts.contains(&digest) {
            self.wire.send(json!({"op":"script", "sha256":digest, "source":script})).map_err(|_| ROUTER_ERROR)?;
            self.scripts.insert(digest.clone());
        }
        Ok(digest)
    }

    fn spawn(&mut self, app: &AppHandle, script: &str, spec: TaskSpec<'_>) -> Result<WorkerHandle, String> {
        let digest = self.cache_script(script)?;
        let id = Uuid::new_v4().to_string();
        let (output, reader) = mpsc::channel();
        let (exit, exited) = mpsc::channel();
        {
            let mut routes = self.wire.routes.lock().map_err(|_| ROUTER_ERROR)?;
            if routes.closed { return Err(ROUTER_INTERRUPTED.into()); }
            routes.workers.insert(id.clone(), WorkerChannels { output, exit, legacy: spec.legacy_job.map(|job_id| (spec.kind, job_id)) });
        }
        let endpoint = app.state::<super::workbuddy::WorkBuddyBroker>().endpoint();
        let document = spec.payload["document_id"].as_str();
        let label = spec.payload["scope_label"].as_str().unwrap_or(spec.label);
        let mut normalized = spec.payload.clone();
        if let Some(fields) = normalized.as_object_mut() { fields.remove("resume_task_id"); }
        let key = format!("{:x}", Sha256::digest(serde_json::to_vec(&(spec.kind, normalized)).map_err(|_| ROUTER_ERROR)?));
        let grant = (spec.payload["authorized"] == true).then(|| json!({
            "grant_id":Uuid::new_v4().to_string(),
            "preview_id":spec.payload["preview_id"],
            "scope_start":spec.payload["scope_start"].as_u64().or_else(|| spec.payload["start_offset"].as_u64()),
            "scope_end":spec.payload["scope_end"].as_u64().or_else(|| spec.payload["end_offset"].as_u64()),
        }));
        let env = endpoint.map(|e| json!({"workbuddy_socket":e.socket_path, "workbuddy_token":e.token}));
        if self.wire.send(json!({
            "op": "spawn", "task_id": id, "task_kind": spec.kind, "script_sha": digest,
            "env": env.unwrap_or_else(|| json!({})),
            "meta": {"document_id":document, "label":label, "idempotency_key":key,
                "resume":spec.resume_payload(), "send_grant":grant, "document_ids":spec.payload["document_ids"], "parent_id":spec.payload["resume_task_id"]}
        })).is_err() {
            if let Ok(mut routes) = self.wire.routes.lock() { routes.workers.remove(&id); }
            return Err(ROUTER_INTERRUPTED.into());
        }
        Ok(WorkerHandle {
            stdin: Some(WorkerStdin::Routed { wire: Arc::clone(&self.wire), id: id.clone(), cancel_on_drop: spec.kind != "semantic_index" }),
            stdout: Some(WorkerStdout::Routed { receiver: reader, pending: Cursor::new(Vec::new()) }),
            process: WorkerProcess::Routed { wire: Arc::clone(&self.wire), id, exit: exited },
        })
    }

    fn request(&self, mut frame: Value) -> Result<Value, String> {
        let id = Uuid::new_v4().to_string();
        frame["request_id"] = json!(id);
        let (tx, rx) = mpsc::channel();
        self.wire.routes.lock().map_err(|_| ROUTER_ERROR)?.requests.insert(id.clone(), tx);
        let result = self.wire.send(frame).map_err(|_| ROUTER_INTERRUPTED.to_string())
            .and_then(|()| rx.recv_timeout(Duration::from_secs(12)).map_err(|_| ROUTER_ERROR.to_string())?);
        if let Ok(mut routes) = self.wire.routes.lock() { routes.requests.remove(&id); }
        result
    }
}

impl Drop for RouterClient {
    fn drop(&mut self) {
        let _ = self.wire.send(json!({"op":"shutdown"}));
        let deadline = Instant::now() + Duration::from_secs(5);
        while self.child.try_wait().is_ok_and(|exit| exit.is_none()) {
            if Instant::now() >= deadline {
                let _ = self.child.kill();
                break;
            }
            thread::sleep(Duration::from_millis(25));
        }
        let _ = self.child.wait();
    }
}

fn enabled() -> bool {
    std::env::var("SUBTEXT_ROUTER").as_deref() != Ok("0")
}

impl BridgeState {
    fn connect(&mut self, app: &AppHandle) -> Option<&mut RouterClient> {
        if self.router.as_mut().is_some_and(RouterClient::running) { return self.router.as_mut(); }
        self.router.take();
        while self.failures < 3 {
            match RouterClient::start(app) {
                Ok(client) => {
                    self.failures = 0;
                    self.recovered_indexes = false;
                    return self.router.insert(client).into();
                }
                Err(_) => {
                    self.failures += 1;
                    if self.failures < 3 {
                        thread::sleep(Duration::from_secs(1 << (self.failures - 1)));
                    }
                }
            }
        }
        None
    }
}

pub struct TaskSpec<'a> {
    pub kind: &'static str,
    pub label: &'static str,
    pub payload: &'a Value,
    pub legacy_job: Option<u64>,
}

impl TaskSpec<'_> {
    fn resume_payload(&self) -> Value {
        // Only copy typed business coordinates and identifiers, never arbitrary keys or endpoint URLs.
        let fields: &[&str] = match self.kind {
            "knowledge_build" => &["document_id", "scope_start", "scope_end", "scan_mode"],
            "research_turn" => &["document_id", "session_id", "question", "scope_kind", "scope_start",
                "scope_end", "scope_label", "depth", "strategy_mode", "include_external_refs",
                "enable_web_fact_check", "attached_range"],
            "cross_work" => &["document_ids", "question", "depth", "strategy_mode", "enable_web_fact_check"],
            "passage" => &["document_id", "start_offset", "end_offset", "selection_only", "question", "recheck_study_id"],
            "wiki_compile" => &["document_id", "chapter_indices", "focus_aspect"],
            "book_sync" => &["sub_id"],
            "semantic_index" if self.payload["command"] == "ensure_local" => &["document_id"],
            _ => &[],
        };
        if fields.is_empty() { return Value::Null; }
        Value::Object(fields.iter().filter_map(|key| {
            let value = self.payload.get(key)?;
            let safe = match *key {
                "attached_range" => {
                    let (start, end) = (value["start_offset"].as_u64()?, value["end_offset"].as_u64()?);
                    json!({"start_offset":start, "end_offset":end})
                }
                "document_ids" if value.as_array()?.iter().all(Value::is_string) => value.clone(),
                "chapter_indices" if value.as_array()?.iter().all(Value::is_u64) => value.clone(),
                _ if value.is_string() || value.is_u64() || value.is_boolean() => value.clone(),
                _ => return None,
            };
            Some(((*key).into(), safe))
        }).collect())
    }
}

pub fn spawn_worker(app: &AppHandle, script: &'static str, spec: TaskSpec<'_>) -> Result<WorkerHandle, String> {
    if enabled() {
        let state = app.state::<TaskBridge>();
        let mut state = state.0.lock().map_err(|_| ROUTER_ERROR)?;
        if let Some(router) = state.connect(app) {
            return router.spawn(app, script, spec);
        }
    }
    let mut child = super::spawn_python(app, script)?;
    Ok(WorkerHandle {
        stdin: child.stdin.take().map(WorkerStdin::Direct),
        stdout: child.stdout.take().map(WorkerStdout::Direct),
        process: WorkerProcess::Direct(child),
    })
}

pub(crate) fn run_worker(app: &AppHandle, script: &'static str, spec: TaskSpec<'_>) -> Result<Value, String> {
    let bytes = serde_json::to_vec(spec.payload).map_err(|_| super::PROCESS_ERROR)?;
    let mut worker = spawn_worker(app, script, spec)?;
    let mut input = worker.stdin.take().ok_or(super::PROCESS_ERROR)?;
    input.write_all(&bytes).map_err(|_| super::PROCESS_ERROR)?;
    drop(input);
    finish_worker(worker)
}

pub(crate) fn finish_worker(mut worker: WorkerHandle) -> Result<Value, String> {
    let mut bytes = Vec::new();
    worker.stdout.take().ok_or(super::PROCESS_ERROR)?.read_to_end(&mut bytes).map_err(|_| super::PROCESS_ERROR)?;
    if !worker.wait().map_err(|error| error.to_string())?.success() { return Err(super::PROCESS_ERROR.into()); }
    match serde_json::from_slice(&bytes).map_err(|_| super::PROCESS_ERROR)? {
        super::EngineReply::Success { data } => Ok(data),
        super::EngineReply::Failure { error } => Err(error),
    }
}

pub enum WorkerStdin {
    Direct(ChildStdin),
    Routed { wire: Arc<Wire>, id: String, cancel_on_drop: bool },
}

impl Write for WorkerStdin {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        match self {
            Self::Direct(pipe) => pipe.write(data),
            Self::Routed { wire, id, .. } => {
                wire.send(json!({"op":"stdin", "task_id":id, "data":STANDARD.encode(data)}))?;
                Ok(data.len())
            }
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        match self {
            Self::Direct(pipe) => pipe.flush(),
            Self::Routed { .. } => Ok(()),
        }
    }
}

impl Drop for WorkerStdin {
    fn drop(&mut self) {
        if let Self::Routed { wire, id, cancel_on_drop } = self {
            let op = if *cancel_on_drop { "cancel" } else { "close_stdin" };
            let _ = wire.send(json!({"op":op, "task_id":id}));
        }
    }
}

pub enum WorkerStdout {
    Direct(ChildStdout),
    Routed { receiver: mpsc::Receiver<Vec<u8>>, pending: Cursor<Vec<u8>> },
}

impl Read for WorkerStdout {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        match self {
            Self::Direct(pipe) => pipe.read(buffer),
            Self::Routed { receiver, pending } => {
                if buffer.is_empty() { return Ok(0); }
                while pending.position() as usize == pending.get_ref().len() {
                    let Ok(bytes) = receiver.recv() else { return Ok(0); };
                    *pending = Cursor::new(bytes);
                }
                pending.read(buffer)
            }
        }
    }
}

enum WorkerProcess {
    Direct(Child),
    Routed { wire: Arc<Wire>, id: String, exit: mpsc::Receiver<io::Result<WorkerExit>> },
}

pub struct WorkerExit { code: Option<i32> }
impl WorkerExit {
    pub fn success(&self) -> bool { self.code == Some(0) }
    pub fn code(&self) -> Option<i32> { self.code }
}

pub struct WorkerHandle {
    pub stdin: Option<WorkerStdin>,
    pub stdout: Option<WorkerStdout>,
    process: WorkerProcess,
}

impl WorkerHandle {
    pub fn kill(&mut self) -> io::Result<()> {
        match &mut self.process {
            WorkerProcess::Direct(child) => child.kill(),
            WorkerProcess::Routed { wire, id, .. } => wire.send(json!({"op":"kill", "task_id":id})),
        }
    }

    pub fn wait(&mut self) -> io::Result<WorkerExit> {
        self.stdin.take();
        match &mut self.process {
            WorkerProcess::Direct(child) => child.wait().map(|exit| WorkerExit { code: exit.code() }),
            WorkerProcess::Routed { exit, .. } => exit.recv().map_err(|_| io::Error::other(ROUTER_INTERRUPTED))?,
        }
    }
}

pub fn shutdown(app: &AppHandle) {
    if let Ok(mut state) = app.state::<TaskBridge>().0.lock() { state.router.take(); }
}

async fn router_request(app: AppHandle, request: Value) -> Result<Value, String> {
    if !enabled() { return Ok(json!([])); }
    tauri::async_runtime::spawn_blocking(move || {
        let bridge = app.state::<TaskBridge>();
        let mut state = bridge.0.lock().map_err(|_| ROUTER_ERROR)?;
        let _ = state.connect(&app).ok_or(ROUTER_ERROR)?;
        let recovering = !state.recovered_indexes;
        state.recovered_indexes = true;
        let router = state.router.as_ref().ok_or(ROUTER_ERROR)?;
        let result = router.request(request.clone());
        if recovering {
            let indices = if request["op"] == "interrupted_indices" { result.clone() }
                else { router.request(json!({"op":"interrupted_indices"})) };
            drop(state);
            if let Ok(ids) = indices {
                for id in ids.as_array().into_iter().flatten().filter_map(Value::as_str) {
                    let _ = super::semantic::queue_local_index(app.clone(), id.to_owned());
                }
            }
        }
        result
    }).await.map_err(|_| ROUTER_ERROR)?
}

#[tauri::command]
pub async fn agent_list_tasks(app: AppHandle) -> Result<Value, String> {
    router_request(app, json!({"op":"list"})).await
}

#[tauri::command] // 公开任务中心的单条记录删除命令。
pub async fn agent_delete_task(app: AppHandle, task_id: String) -> Result<(), String> { // 仅传入需删除记录的标识。
    let removed = router_request(app, json!({"op":"delete_task", "task_id":task_id})).await?; // 由 Router 在本地数据库生效。
    match removed.as_bool() { // 将后端结果转换为界面可显示的反馈。
        Some(true) => Ok(()), // 删除或幂等重试成功。
        Some(false) => Err("任务正在运行或排队，请结束后再删除。".into()), // 保留活动任务及其工作进程。
        None => Err(ROUTER_ERROR.into()), // 未收到有效结果时报告失败。
    } // 仅返回操作结果。
} // 删除记录不调用业务引擎。

#[tauri::command]
pub async fn agent_cancel_task(app: AppHandle, task_id: String) -> Result<Value, String> {
    let legacy = {
        let bridge = app.state::<TaskBridge>();
        let state = bridge.0.lock().map_err(|_| ROUTER_ERROR)?;
        state.router.as_ref().and_then(|router| {
            router.wire.routes.lock().ok()?.workers.get(&task_id)?.legacy
        })
    };
    if let Some((kind, job_id)) = legacy {
        match kind {
            "research_turn" => super::research::cancel_research_turn(app.state(), job_id)?,
            "cross_work" => super::global_research::cancel_cross_work(app.state(), job_id)?,
            "wiki_compile" => super::wiki::cancel_llm_wiki_compile(app.state(), job_id)?,
            "chapter_guide" => super::chapter_guide::cancel_chapter_guide_job(app.state(), job_id)?,
            "passage" => super::passage::cancel_passage(app.state(), job_id)?,
            "book_sync" => super::book_sources::cancel_book_sync(app.state(), job_id)?,
            _ => return Err(ROUTER_ERROR.into()),
        }
        return Ok(Value::Null);
    }
    router_request(app, json!({"op":"kill", "task_id":task_id})).await
}

pub(crate) fn local_event(app: &AppHandle, kind: &'static str, payload: Value) {
    let index_candidate = matches!(kind, "document.imported" | "document.snapshot_carried_forward");
    if index_candidate || kind == "document.deleted" {
        crate::companion_gateway::emit_all(app, "companion-library-changed", Value::Null);
    }
    if !enabled() && !index_candidate { return; }
    let app = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let doc_id = payload["document_id"].as_str().map(str::to_owned);
        let decision = if enabled() {
            let bridge = app.state::<TaskBridge>();
            let decision = bridge.0.lock().ok().and_then(|mut state| {
                let router = state.connect(&app)?;
                let precompute: Option<Value> = None;
                router.request(json!({"op":"event", "type":kind, "payload":payload,
                    "precompute_script":precompute})).ok()
            });
            decision
        } else { None };
        if index_candidate && decision.as_ref().and_then(|reply| reply["build_local_index"].as_bool()).unwrap_or(true) {
            if let Some(doc_id) = doc_id {
                let _ = super::semantic::queue_local_index(app.clone(), doc_id);
            }
        }
    });
}

#[tauri::command]
pub fn agent_router_enabled() -> bool { enabled() }

#[tauri::command]
pub async fn agent_list_suggestions(app: AppHandle) -> Result<Value, String> {
    router_request(app, json!({"op":"suggestions"})).await
}

#[tauri::command]
pub async fn agent_ack_suggestion(app: AppHandle, suggestion_id: String, action: String) -> Result<Value, String> {
    router_request(app, json!({"op":"ack_suggestion", "suggestion_id":suggestion_id, "action":action})).await
}

#[tauri::command]
pub async fn agent_resume_task(app: AppHandle, task_id: String) -> Result<Value, String> {
    router_request(app, json!({"op":"resume", "task_id":task_id})).await
}

pub fn resume_local_indexes(app: AppHandle) {
    if !enabled() { return; }
    tauri::async_runtime::spawn(async move {
        let _ = router_request(app, json!({"op":"interrupted_indices"})).await;
    });
}

pub fn restore_without_tasks(app: &AppHandle, restore: impl FnOnce() -> Result<Value, String>) -> Result<Value, String> {
    let bridge = app.state::<TaskBridge>();
    let mut state = bridge.0.lock().map_err(|_| ROUTER_ERROR)?;
    if state.router.as_ref().is_some_and(|router| {
        router.wire.routes.lock().is_ok_and(|routes| !routes.workers.is_empty())
    }) {
        return Err("后台任务仍在运行，请等待结束后恢复书库。".into());
    }
    state.router.take();
    restore()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::{Command, Stdio};

    #[test]
    fn routed_input_drop_sends_close_frame() {
        let executable = crate::resolve_python_executable(std::env::var_os("SUBTEXT_PYTHON"), None);
        let mut child = Command::new(executable)
            .args(["-I", "-X", "utf8", "-c", "import sys; print(sys.stdin.readline(), end='')"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let wire = Arc::new(Wire {
            input: Mutex::new(child.stdin.take().unwrap()),
            token: "test-token".into(),
            routes: Mutex::new(Routes::default()),
        });
        drop(WorkerStdin::Routed { wire, id: "fixture".into(), cancel_on_drop: false });
        let output = child.wait_with_output().unwrap();
        let frame: Value = serde_json::from_slice(&output.stdout).unwrap();
        assert_eq!(frame, json!({"op": "close_stdin", "task_id": "fixture", "token": "test-token"}));
    }

    #[test]
    fn routed_output_keeps_split_utf8_bytes() {
        let data = "江面落雪".as_bytes();
        let (sender, receiver) = mpsc::channel();
        sender.send(data[..2].to_vec()).unwrap();
        sender.send(data[2..7].to_vec()).unwrap();
        sender.send(data[7..].to_vec()).unwrap();
        drop(sender);
        let mut output = WorkerStdout::Routed { receiver, pending: Cursor::new(Vec::new()) };
        let mut read = Vec::new();
        output.read_to_end(&mut read).unwrap();
        assert_eq!(read, data);
    }
}
