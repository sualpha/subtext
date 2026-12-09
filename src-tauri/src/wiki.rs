use super::task_bridge::{spawn_worker, TaskSpec, WorkerStdin};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Write},
    sync::Mutex,
};
use tauri::{AppHandle, Manager, State};

const WIKI_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_runtime.py"),
    "\n",
    include_str!("../../backend/core/markdown_export.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"),
    "\n",
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    include_str!("../../backend/library/semantic_index.py"),
    "\n",
    include_str!("../../backend/knowledge/llm_wiki_engine.py"),
    "\n",
    include_str!("../../backend/knowledge/wiki_topics.py"),
);
const WIKI_JOB_ERROR: &str = "LLM-Wiki 预编译任务状态不可用，请重试。";

#[derive(Deserialize)]
#[serde(untagged)]
enum WikiCompileOutput {
    Progress { progress: Value },
    Reply(super::EngineReply),
}

struct CompileJob {
    id: u64,
    document_id: String,
    pipe: Option<WorkerStdin>,
    cancelled: bool,
    progress: Option<Value>,
    outcome: Option<Result<Value, String>>,
}

#[derive(Default)]
struct CompileJobs {
    next_id: u64,
    current: Option<CompileJob>,
}

#[derive(Default)]
pub struct WikiCompileJobs(Mutex<CompileJobs>);

#[tauri::command]
pub async fn generate_wiki_card(
    app: AppHandle,
    document_id: String,
    card_kind: String,
    subject_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        WIKI_ENGINE,
        json!({
            "command": "generate_card",
            "document_id": document_id,
            "card_kind": card_kind,
            "subject_id": subject_id,
        }),
    )
    .await
}

#[tauri::command]
pub async fn list_wiki_cards(app: AppHandle, document_id: String) -> Result<Value, String> {
    super::call_python(
        app,
        WIKI_ENGINE,
        json!({ "command": "list_cards", "document_id": document_id }),
    )
    .await
}

#[tauri::command]
pub async fn get_wiki_card(
    app: AppHandle,
    document_id: String,
    card_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        WIKI_ENGINE,
        json!({ "command": "get_card", "document_id": document_id, "card_id": card_id }),
    )
    .await
}

#[tauri::command]
pub async fn export_wiki_card(
    app: AppHandle,
    document_id: String,
    card_id: String,
) -> Result<Option<Value>, String> {
    super::export_markdown(
        app,
        "导出文学知识卡",
        "知识卡",
        &card_id,
        WIKI_ENGINE,
        json!({ "command": "export_card", "document_id": document_id, "card_id": card_id }),
    )
    .await
}

#[tauri::command]
pub async fn get_llm_wiki_index(app: AppHandle, document_id: String) -> Result<Value, String> {
    super::call_python(
        app,
        WIKI_ENGINE,
        json!({ "command": "get_llm_wiki_index", "document_id": document_id }),
    )
    .await
}

#[tauri::command]
pub async fn get_llm_wiki_page(
    app: AppHandle,
    document_id: String,
    slug: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        WIKI_ENGINE,
        json!({ "command": "get_llm_wiki_page", "document_id": document_id, "slug": slug }),
    )
    .await
}

#[tauri::command]
pub async fn search_llm_wiki(
    app: AppHandle,
    document_id: String,
    query: String,
    page_types: Option<Vec<String>>,
) -> Result<Value, String> {
    super::call_python(
        app,
        WIKI_ENGINE,
        json!({
            "command": "search_llm_wiki",
            "document_id": document_id,
            "query": query,
            "page_types": page_types,
        }),
    )
    .await
}

#[tauri::command]
pub async fn export_llm_wiki_notebook(
    app: AppHandle,
    document_id: String,
) -> Result<Option<Value>, String> {
    super::export_markdown(
        app,
        "导出本书 LLM-Wiki 复利笔记",
        "LLM-Wiki笔记",
        &document_id,
        WIKI_ENGINE,
        json!({ "command": "export_llm_wiki_notebook", "document_id": document_id }),
    )
    .await
}

#[tauri::command]
pub async fn preview_llm_wiki_compile(
    app: AppHandle,
    document_id: String,
    chapter_indices: Option<Vec<u32>>,
    focus_aspect: Option<String>,
) -> Result<Value, String> {
    super::call_python(app, WIKI_ENGINE, json!({
        "command":"preview_llm_wiki_compile", "document_id":document_id,
        "chapter_indices":chapter_indices, "focus_aspect":focus_aspect,
    })).await
}

#[tauri::command]
pub fn start_llm_wiki_compile(
    app: AppHandle,
    document_id: String,
    chapter_indices: Option<Vec<u32>>,
    focus_aspect: Option<String>,
    preview_id: Option<String>,
    resume_task_id: Option<String>,
    authorized: bool,
) -> Result<u64, String> {
    if !authorized {
        return Err("请先确认授权预编译本书 LLM-Wiki 骨架。".into());
    }
    let payload = json!({
        "command": "compile_llm_wiki",
        "document_id": document_id,
        "chapter_indices": chapter_indices,
        "focus_aspect": focus_aspect.unwrap_or_else(|| "auto".into()),
        "preview_id":preview_id,
        "resume_task_id":resume_task_id,
        "authorized": true,
        "stream_progress": true,
    });
    let job_id = {
        let state = app.state::<WikiCompileJobs>();
        let mut jobs = state.0.lock().map_err(|_| WIKI_JOB_ERROR)?;
        if jobs.current.as_ref().is_some_and(|job| job.outcome.is_none()) {
            return Err("已有 LLM-Wiki 预编译任务正在运行，请等待完成或先取消。".into());
        }
        jobs.next_id += 1;
        let id = jobs.next_id;
        jobs.current = Some(CompileJob {
            id,
            document_id,
            pipe: None,
            cancelled: false,
            progress: Some(json!({"phase": "starting", "completed": 0, "total": 0})),
            outcome: None,
        });
        id
    };
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = run_compile_job(&app, job_id, payload);
        let state = app.state::<WikiCompileJobs>();
        if let Ok(mut jobs) = state.0.lock() {
            if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                job.pipe.take();
                job.outcome = Some(outcome);
            }
        };
    });
    Ok(job_id)
}

fn run_compile_job(app: &AppHandle, job_id: u64, payload: Value) -> Result<Value, String> {
    let mut bytes = serde_json::to_vec(&payload).map_err(|_| WIKI_JOB_ERROR)?;
    bytes.push(b'\n');
    let state = app.state::<WikiCompileJobs>();
    let mut child = {
        let mut jobs = state.0.lock().map_err(|_| WIKI_JOB_ERROR)?;
        let job = jobs
            .current
            .as_mut()
            .filter(|job| job.id == job_id)
            .ok_or(WIKI_JOB_ERROR)?;
        if job.cancelled {
            return Err("LLM-Wiki 预编译任务已取消。".into());
        }
        let mut child = spawn_worker(app, WIKI_ENGINE, TaskSpec { kind: "wiki_compile", label: "Wiki 预编译", payload: &payload, legacy_job: Some(job_id) })?;
        let write = child.stdin.take().ok_or(WIKI_JOB_ERROR).and_then(|mut pipe| {
            pipe.write_all(&bytes).map_err(|_| WIKI_JOB_ERROR)?;
            job.pipe = Some(pipe);
            Ok(())
        });
        if let Err(error) = write {
            let _ = child.kill();
            let _ = child.wait();
            return Err(error.into());
        }
        child
    };
    let mut reply = None;
    let read_res: Result<super::EngineReply, String> = child
        .stdout
        .take()
        .ok_or_else(|| super::PROCESS_ERROR.into())
        .and_then(|stdout| {
            for line in BufReader::new(stdout).lines() {
                let line = line.map_err(|_| super::PROCESS_ERROR)?;
                match serde_json::from_str::<WikiCompileOutput>(&line)
                    .map_err(|_| super::PROCESS_ERROR)?
                {
                    WikiCompileOutput::Progress { progress } => {
                        if let Ok(mut jobs) = state.0.lock() {
                            if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                                job.progress = Some(progress);
                            }
                        }
                    }
                    WikiCompileOutput::Reply(r) => {
                        reply = Some(r);
                    }
                }
            }
            reply.ok_or_else(|| super::PROCESS_ERROR.into())
        });
    if read_res.is_err() {
        let _ = child.kill();
    }
    if !child.wait().map_err(|error| error.to_string())?.success() {
        return Err(super::PROCESS_ERROR.into());
    }
    match read_res? {
        super::EngineReply::Success { data } => Ok(data),
        super::EngineReply::Failure { error } => Err(error),
    }
}

#[tauri::command]
pub fn active_llm_wiki_compile(
    jobs: State<'_, WikiCompileJobs>,
    document_id: String,
) -> Result<Value, String> {
    let guard = jobs.0.lock().map_err(|_| WIKI_JOB_ERROR)?;
    if let Some(job) = guard
        .current
        .as_ref()
        .filter(|job| job.document_id == document_id && job.outcome.is_none())
    {
        return Ok(json!({
            "job_id": job.id,
            "state": if job.cancelled { "cancelling" } else { "running" },
            "progress": job.progress,
        }));
    }
    Ok(Value::Null)
}

#[tauri::command]
pub fn llm_wiki_compile_status(
    jobs: State<'_, WikiCompileJobs>,
    job_id: u64,
) -> Result<Value, String> {
    let guard = jobs.0.lock().map_err(|_| WIKI_JOB_ERROR)?;
    let job = guard
        .current
        .as_ref()
        .filter(|job| job.id == job_id)
        .ok_or(WIKI_JOB_ERROR)?;
    Ok(match &job.outcome {
        None if job.cancelled => json!({ "state": "cancelling", "progress": job.progress }),
        None => json!({ "state": "running", "progress": job.progress }),
        Some(Ok(data)) => json!({ "state": "finished", "data": data }),
        Some(Err(_)) if job.cancelled => json!({ "state": "cancelled" }),
        Some(Err(error)) => json!({ "state": "failed", "error": error }),
    })
}

#[tauri::command]
pub fn cancel_llm_wiki_compile(
    jobs: State<'_, WikiCompileJobs>,
    job_id: u64,
) -> Result<(), String> {
    let mut guard = jobs.0.lock().map_err(|_| WIKI_JOB_ERROR)?;
    let job = guard
        .current
        .as_mut()
        .filter(|job| job.id == job_id)
        .ok_or(WIKI_JOB_ERROR)?;
    if job.outcome.is_none() {
        job.cancelled = true;
        job.pipe.take();
    }
    Ok(())
}
