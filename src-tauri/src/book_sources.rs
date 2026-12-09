use super::task_bridge::{spawn_worker, TaskSpec, WorkerStdin};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Write},
    sync::Mutex,
};
use tauri::{AppHandle, Manager, State};

const BOOK_SOURCES_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_runtime.py"),
    "\n",
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    include_str!("../../backend/library/book_source_rules.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"), // 使用现有结构化模型与受控运行时。
    "\n",
    include_str!("../../backend/library/book_source_repair.py"), // 在书源命令入口前装载修复规则。
    "\n",
    include_str!("../../backend/library/book_sources.py"),
);
const STATE_ERROR: &str = "书源同步任务状态不可用，请重试。";

#[derive(Clone, Default, Serialize)]
struct SyncProgress {
    stage: String,
    title: String,
    downloaded: u32,
    total: u32,
    chapter_title: String,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum SyncOutput {
    Progress {
        #[allow(dead_code)]
        event: String,
        stage: String,
        #[serde(default)]
        title: String,
        downloaded: u32,
        total: u32,
        chapter_title: String,
    },
    Reply(super::EngineReply),
}

struct Job {
    id: u64,
    pipe: Option<WorkerStdin>,
    cancelled: bool,
    progress: SyncProgress,
    outcome: Option<Result<Value, String>>,
}

#[derive(Default)]
struct Jobs {
    next_id: u64,
    current: Option<Job>,
}

#[derive(Default)]
pub struct BookSyncJobs(Mutex<Jobs>);

#[derive(Deserialize)]
pub struct ConfigureSourceInput {
    source_id: String,
    priority: Option<i32>,
    enabled: Option<bool>,
    request_interval_seconds: Option<f64>,
    download_concurrency: Option<u64>,
}

#[derive(Deserialize)]
pub struct SyncStartInput {
    resume_task_id: Option<String>,
    resume_saved: Option<bool>,
    source_id: Option<String>,
    book_url: Option<String>,
    sub_id: Option<String>,
    title: Option<String>,
    author: Option<String>,
    synopsis: Option<String>,
}

#[tauri::command]
pub async fn list_book_sources(app: AppHandle) -> Result<Value, String> {
    super::call_python(app, BOOK_SOURCES_ENGINE, json!({ "command": "list_sources" })).await
}

#[tauri::command]
pub async fn book_source_repair_settings(app: AppHandle) -> Result<Value, String> { // 读取本次修复的模型与端点。
    super::call_python(app, BOOK_SOURCES_ENGINE, json!({ "command": "book_source_repair_settings" })).await // 设置读取无需模型调用。
} // 保持书源窗口对模型路由的只读访问。

#[tauri::command]
pub async fn import_book_sources(
    app: AppHandle,
    content: String,
    auto_repair: Option<bool>, // 仅本次动作开启自动修复。
    approved_profile: Option<Value>, // 绑定到界面展示的引擎，防止静默更换。
) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({ // 传递明确选择的导入方式。
            "command": if auto_repair.unwrap_or(false) { "repair_sources" } else { "import_sources" }, // 普通导入兼容旧调用。
            "content": content, // 本机引擎解析粘贴内容或订阅地址。
            "approved_profile": approved_profile, // 后端再次检查该次模型范围。
        }),
    )
    .await
}

#[tauri::command]
pub async fn configure_book_source(
    app: AppHandle,
    input: ConfigureSourceInput,
) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({
            "command": "configure_source",
            "source_id": input.source_id,
            "priority": input.priority,
            "enabled": input.enabled,
            "request_interval_seconds": input.request_interval_seconds,
            "download_concurrency": input.download_concurrency,
        }),
    )
    .await
}

#[tauri::command]
pub async fn delete_book_source(app: AppHandle, source_id: String) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({ "command": "delete_source", "source_id": source_id }),
    )
    .await
}

#[tauri::command]
pub async fn search_book_sources(
    app: AppHandle,
    query: String,
    page: Option<u32>,
    source_id: Option<String>,
) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({
            "command": "search_sources",
            "query": query,
            "page": page.unwrap_or(1),
            "source_id": source_id,
        }),
    )
    .await
}

#[tauri::command]
pub async fn list_source_explore(app: AppHandle, source_id: String) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({ "command": "list_explore", "source_id": source_id }),
    )
    .await
}

#[tauri::command]
pub async fn fetch_source_explore(
    app: AppHandle,
    source_id: String,
    url_template: String,
    page: Option<u32>,
) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({
            "command": "fetch_explore",
            "source_id": source_id,
            "url_template": url_template,
            "page": page.unwrap_or(1),
        }),
    )
    .await
}

#[tauri::command]
pub async fn list_book_subscriptions(app: AppHandle) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({ "command": "list_subscriptions" }),
    )
    .await
}

#[tauri::command]
pub async fn delete_book_subscription(app: AppHandle, sub_id: String) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_SOURCES_ENGINE,
        json!({ "command": "delete_subscription", "sub_id": sub_id }),
    )
    .await
}

#[tauri::command]
pub fn start_book_sync(app: AppHandle, input: SyncStartInput) -> Result<u64, String> {
    let initial_title = input
        .title
        .clone()
        .filter(|t| !t.trim().is_empty())
        .unwrap_or_else(|| "订阅作品".into());
    let payload = json!({
        "command": "sync_subscription",
        "source_id": input.source_id,
        "book_url": input.book_url,
        "sub_id": input.sub_id,
        "resume_task_id": input.resume_task_id,
        "resume_saved": input.resume_saved.unwrap_or(false),
        "title": input.title.unwrap_or_default(),
        "author": input.author.unwrap_or_default(),
        "synopsis": input.synopsis.unwrap_or_default(),
    });
    let job_id = {
        let state = app.state::<BookSyncJobs>();
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        if jobs.current.as_ref().is_some_and(|job| job.outcome.is_none()) {
            return Err("已有书籍同步任务正在运行，请等待完成或先暂停。".into());
        }
        jobs.next_id += 1;
        let id = jobs.next_id;
        jobs.current = Some(Job {
            id,
            pipe: None,
            cancelled: false,
            progress: SyncProgress {
                stage: "directory".into(),
                title: initial_title,
                downloaded: 0,
                total: 0,
                chapter_title: "正在准备目录…".into(),
            },
            outcome: None,
        });
        id
    };
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = run_sync_job(&app, job_id, payload);
        if let Ok(ref value) = outcome {
            if let Some(append) = value["document"].get("append_event") {
                super::task_bridge::local_event(&app, "document.snapshot_carried_forward", append.clone());
            } else if let Some(doc_id) = value["document"]["document_id"].as_str() {
                super::task_bridge::local_event(&app, "document.imported", json!({"document_id":doc_id}));
            }
        }
        let state = app.state::<BookSyncJobs>();
        if let Ok(mut jobs) = state.0.lock() {
            if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                job.pipe.take();
                job.outcome = Some(outcome);
            }
        };
    });
    Ok(job_id)
}

fn run_sync_job(app: &AppHandle, job_id: u64, payload: Value) -> Result<Value, String> {
    let mut bytes = serde_json::to_vec(&payload).map_err(|_| super::PROCESS_ERROR)?;
    bytes.push(b'\n');
    let mut child = spawn_worker(app, BOOK_SOURCES_ENGINE, TaskSpec { kind: "book_sync", label: "书源下载与追更", payload: &payload, legacy_job: Some(job_id) })?;
    let mut stdin = child.stdin.take().ok_or(super::PROCESS_ERROR)?;
    if stdin.write_all(&bytes).is_err() || stdin.flush().is_err() {
        drop(stdin);
        let _ = child.wait();
        return Err(super::PROCESS_ERROR.into());
    }
    let state = app.state::<BookSyncJobs>();
    {
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
            if !job.cancelled {
                job.pipe = Some(stdin);
            }
        }
    }
    let stdout = child.stdout.take().ok_or(super::PROCESS_ERROR)?;
    let mut final_reply = None;
    for line in BufReader::new(stdout).lines() {
        let line = line.map_err(|_| super::PROCESS_ERROR)?;
        if line.trim().is_empty() {
            continue;
        }
        match serde_json::from_str::<SyncOutput>(&line) {
            Ok(SyncOutput::Progress {
                stage,
                title,
                downloaded,
                total,
                chapter_title,
                ..
            }) => {
                if let Ok(mut jobs) = state.0.lock() {
                    if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                        let next_title = if title.is_empty() {
                            job.progress.title.clone()
                        } else {
                            title
                        };
                        job.progress = SyncProgress {
                            stage,
                            title: next_title,
                            downloaded,
                            total,
                            chapter_title,
                        };
                    }
                };
            }
            Ok(SyncOutput::Reply(reply)) => {
                final_reply = Some(reply);
                break;
            }
            Err(_) => {}
        }
    }
    let status = child.wait().map_err(|error| error.to_string())?;
    if !status.success() {
        return Err(super::PROCESS_ERROR.into());
    }
    match final_reply.ok_or(super::PROCESS_ERROR)? {
        super::EngineReply::Success { data } => Ok(data),
        super::EngineReply::Failure { error } => Err(error),
    }
}

#[tauri::command]
pub fn active_book_sync(jobs: State<'_, BookSyncJobs>) -> Result<Value, String> {
    let guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let Some(job) = guard.current.as_ref() else {
        return Ok(Value::Null);
    };
    Ok(match &job.outcome {
        None if job.cancelled => json!({ "job_id": job.id, "state": "cancelling", "progress": job.progress }),
        None => json!({ "job_id": job.id, "state": "running", "progress": job.progress }),
        Some(Ok(result)) => json!({ "job_id": job.id, "state": "finished", "result": result, "cancelled": job.cancelled }),
        Some(Err(error)) if job.cancelled => json!({ "job_id": job.id, "state": "cancelled", "error": error }),
        Some(Err(error)) => json!({ "job_id": job.id, "state": "failed", "error": error }),
    })
}

#[tauri::command]
pub fn book_sync_status(jobs: State<'_, BookSyncJobs>, job_id: u64) -> Result<Value, String> {
    let guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard
        .current
        .as_ref()
        .filter(|job| job.id == job_id)
        .ok_or(STATE_ERROR)?;
    Ok(match &job.outcome {
        None if job.cancelled => json!({ "state": "cancelling", "progress": job.progress }),
        None => json!({ "state": "running", "progress": job.progress }),
        Some(Ok(result)) => json!({ "state": "finished", "result": result, "cancelled": job.cancelled }),
        Some(Err(error)) if job.cancelled => json!({ "state": "cancelled", "error": error }),
        Some(Err(error)) => json!({ "state": "failed", "error": error }),
    })
}

#[tauri::command]
pub fn cancel_book_sync(jobs: State<'_, BookSyncJobs>, job_id: u64) -> Result<(), String> {
    let mut guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard
        .current
        .as_mut()
        .filter(|job| job.id == job_id)
        .ok_or(STATE_ERROR)?;
    if job.outcome.is_none() {
        job.cancelled = true;
        job.pipe.take();
    }
    Ok(())
}
