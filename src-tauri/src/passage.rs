use super::task_bridge::{spawn_worker, TaskSpec, WorkerStdin};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{io::Write, sync::Mutex};
use tauri::{AppHandle, Manager, State};

const PASSAGE_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_runtime.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"),
    "\n",
    include_str!("../../backend/research/passage_research.py"),
);
const SAVED_STUDIES: &str = concat!(
    include_str!("../../backend/core/markdown_export.py"),
    "\n",
    include_str!("../../backend/research/saved_studies.py"),
);
const STATE_ERROR: &str = "片段解读任务状态不可用，请重试。";

struct Job {
    id: u64,
    pipe: Option<WorkerStdin>,
    cancelled: bool,
    outcome: Option<Result<Value, String>>,
}

#[derive(Default)]
struct Jobs {
    next_id: u64,
    current: Option<Job>,
}

#[derive(Default)]
pub struct PassageJobs(Mutex<Jobs>);

#[derive(Deserialize, Serialize)]
pub struct PassageRequest {
    resume_task_id: Option<String>,
    document_id: String,
    start_offset: u32,
    end_offset: u32,
    #[serde(default)]
    selection_only: bool,
    #[serde(default)]
    recheck_study_id: Option<String>,
    preview_id: String,
    question: String,
    authorized: bool,
}

#[tauri::command]
pub async fn preview_passage(
    app: AppHandle,
    document_id: String,
    start_offset: u32,
    end_offset: u32,
    selection_only: Option<bool>,
) -> Result<Value, String> {
    super::call_python(
        app,
        PASSAGE_ENGINE,
        json!({
            "command": "preview",
            "document_id": document_id,
            "start_offset": start_offset,
            "end_offset": end_offset,
            "selection_only": selection_only.unwrap_or_default(),
        }),
    )
    .await
}

#[tauri::command]
pub async fn preview_study_recheck(
    app: AppHandle,
    document_id: String,
    study_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        PASSAGE_ENGINE,
        json!({"command": "preview", "document_id": document_id, "recheck_study_id": study_id}),
    )
    .await
}

#[tauri::command]
pub fn start_passage(app: AppHandle, request: PassageRequest) -> Result<u64, String> {
    if !request.authorized {
        return Err("请先确认发送范围。".into());
    }
    let mut payload = serde_json::to_value(request).map_err(|_| STATE_ERROR)?;
    payload["command"] = json!("run");
    let job_id = {
        let state = app.state::<PassageJobs>();
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        if jobs.current.as_ref().is_some_and(|job| job.outcome.is_none()) {
            return Err("已有片段解读任务正在运行。".into());
        }
        jobs.next_id += 1;
        let id = jobs.next_id;
        jobs.current = Some(Job { id, pipe: None, cancelled: false, outcome: None });
        id
    };
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = run_job(&app, job_id, payload);
        let state = app.state::<PassageJobs>();
        if let Ok(mut jobs) = state.0.lock() {
            if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                job.pipe.take();
                job.outcome = Some(outcome);
            }
        };
    });
    Ok(job_id)
}

fn run_job(app: &AppHandle, job_id: u64, payload: Value) -> Result<Value, String> {
    let mut bytes = serde_json::to_vec(&payload).map_err(|_| STATE_ERROR)?;
    bytes.push(b'\n');
    let state = app.state::<PassageJobs>();
    let child = {
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        let job = jobs.current.as_mut().filter(|job| job.id == job_id).ok_or(STATE_ERROR)?;
        if job.cancelled {
            return Err("片段解读已取消。".into());
        }
        let mut child = spawn_worker(app, PASSAGE_ENGINE, TaskSpec { kind: "passage", label: "片段解读", payload: &payload, legacy_job: Some(job_id) })?;
        let write = child.stdin.take()
            .ok_or(STATE_ERROR)
            .and_then(|mut pipe| {
                pipe.write_all(&bytes).map_err(|_| STATE_ERROR)?;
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
    super::task_bridge::finish_worker(child)
}

#[tauri::command]
pub fn passage_status(jobs: State<'_, PassageJobs>, job_id: u64) -> Result<Value, String> {
    let guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard.current.as_ref().filter(|job| job.id == job_id).ok_or(STATE_ERROR)?;
    Ok(match &job.outcome {
        None if job.cancelled => json!({"state": "cancelling"}),
        None => json!({"state": "running"}),
        Some(_) if job.cancelled => json!({"state": "cancelled"}),
        Some(Ok(result)) => json!({"state": "finished", "result": result}),
        Some(Err(error)) => json!({"state": "failed", "error": error}),
    })
}

#[tauri::command]
pub fn cancel_passage(jobs: State<'_, PassageJobs>, job_id: u64) -> Result<(), String> {
    let mut guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard.current.as_mut().filter(|job| job.id == job_id).ok_or(STATE_ERROR)?;
    if job.outcome.is_none() {
        job.cancelled = true;
        job.pipe.take();
    }
    Ok(())
}

#[tauri::command]
pub async fn save_passage_study(app: AppHandle, job_id: u64) -> Result<Value, String> {
    let result = {
        let state = app.state::<PassageJobs>();
        let guard = state.0.lock().map_err(|_| STATE_ERROR)?;
        guard.current.as_ref()
            .filter(|job| job.id == job_id && !job.cancelled)
            .and_then(|job| job.outcome.as_ref())
            .and_then(|outcome| outcome.as_ref().ok())
            .cloned()
            .ok_or("没有可收藏的已完成解读。")?
    };
    super::call_python(app, SAVED_STUDIES, json!({"command": "save", "result": result})).await
}

#[tauri::command]
pub async fn list_passage_studies(
    app: AppHandle,
    document_id: String,
    removed: bool,
) -> Result<Value, String> {
    super::call_python(app, SAVED_STUDIES, json!({
        "command": "list",
        "document_id": document_id,
        "removed": removed
    })).await
}

#[tauri::command]
pub async fn set_passage_study_removed(
    app: AppHandle,
    document_id: String,
    study_id: String,
    removed: bool,
) -> Result<Value, String> {
    super::call_python(app, SAVED_STUDIES, json!({
        "command": "set_removed",
        "document_id": document_id,
        "study_id": study_id,
        "removed": removed
    })).await
}

#[tauri::command]
pub async fn export_passage_study(
    app: AppHandle,
    document_id: String,
    study_id: String,
) -> Result<Option<Value>, String> {
    super::export_markdown(
        app,
        "导出研究收藏",
        "研究",
        &study_id,
        SAVED_STUDIES,
        json!({
            "command": "export",
            "document_id": document_id,
            "study_id": study_id,
        }),
    )
    .await
}

#[tauri::command]
pub async fn get_passage_study(
    app: AppHandle,
    document_id: String,
    study_id: String,
) -> Result<Value, String> {
    super::call_python(app, SAVED_STUDIES, json!({
        "command": "get",
        "document_id": document_id,
        "study_id": study_id
    })).await
}

#[tauri::command]
pub async fn get_study_evidence(
    app: AppHandle,
    document_id: String,
    study_id: String,
    point_index: u32,
) -> Result<Value, String> {
    super::call_python(app, SAVED_STUDIES, json!({
        "command": "get_evidence",
        "document_id": document_id,
        "study_id": study_id,
        "point_index": point_index,
    })).await
}

#[derive(Deserialize)]
pub struct FeedbackInput {
    category: String,
    note: String,
}

#[tauri::command]
pub async fn save_study_feedback(
    app: AppHandle,
    document_id: String,
    study_id: String,
    point_index: u32,
    feedback: FeedbackInput,
) -> Result<Value, String> {
    super::call_python(app, SAVED_STUDIES, json!({
        "command": "save_feedback",
        "document_id": document_id,
        "study_id": study_id,
        "point_index": point_index,
        "category": feedback.category,
        "note": feedback.note,
    })).await
}

#[derive(Deserialize)]
pub struct FeedbackExportTarget {
    document_id: String,
    study_id: String,
    point_index: u32,
    note: Option<String>,
}

#[tauri::command]
pub async fn preview_study_feedback_export(
    app: AppHandle,
    target: FeedbackExportTarget,
) -> Result<Value, String> {
    super::call_python(
        app,
        SAVED_STUDIES,
        json!({
            "command": "preview_feedback_export",
            "document_id": target.document_id,
            "study_id": target.study_id,
            "point_index": target.point_index,
            "note": target.note,
        }),
    )
    .await
}

#[tauri::command]
pub async fn export_study_feedback(
    app: AppHandle,
    target: FeedbackExportTarget,
    preview_id: String,
) -> Result<Option<Value>, String> {
    let kind = format!("反馈-观点{}", u64::from(target.point_index) + 1);
    super::export_markdown(
        app,
        "导出本地反馈",
        &kind,
        &target.study_id,
        SAVED_STUDIES,
        json!({
            "command": "export_feedback",
            "document_id": target.document_id,
            "study_id": target.study_id,
            "point_index": target.point_index,
            "note": target.note,
            "preview_id": preview_id,
        }),
    )
    .await
}
