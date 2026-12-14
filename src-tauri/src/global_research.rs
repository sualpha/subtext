use crate::exports::export_markdown;
use crate::python::bundles::GLOBAL_ENGINE;
use crate::python::{call_python, EngineReply, PROCESS_ERROR};
use crate::task_bridge::{start_interactive, TaskSpec, WorkerStdin};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    io::BufRead,
    sync::Mutex,
};
use tauri::{AppHandle, Manager, State};

const STATE_ERROR: &str = "分组研究任务状态不可用，请重试。";

#[derive(Deserialize)]
#[serde(untagged)]
enum CrossWorkOutput {
    StrategyResolved {
        #[allow(dead_code)]
        kind: String,
        #[allow(dead_code)]
        #[serde(flatten)]
        strategy: crate::research::StrategyEvent,
    },
    RlmProgress {
        #[allow(dead_code)]
        kind: String,
        #[serde(flatten)]
        rlm: crate::research::RlmProgressEvent,
    },
    TraceStep {
        #[allow(dead_code)]
        kind: String,
        #[serde(flatten)]
        step: crate::research::TraceStep,
    },
    Progress { phase: String },
    Reply(EngineReply),
}

struct Job {
    id: u64,
    pipe: Option<WorkerStdin>,
    cancelled: bool,
    phase: String,
    rlm_progress: Option<crate::research::RlmProgressEvent>,
    trace: Vec<crate::research::TraceStep>,
    outcome: Option<Result<Value, String>>,
}

#[derive(Default)]
struct Jobs {
    next_id: u64,
    current: Option<Job>,
}

#[derive(Default)]
pub struct CrossWorkJobs(Mutex<Jobs>);

#[derive(Deserialize, Serialize)]
pub struct CrossWorkRunInput {
    resume_task_id: Option<String>,
    group_id: Option<String>,
    document_ids: Vec<String>,
    #[serde(default)]
    ref_ids: Vec<String>,
    question: String,
    focus_keywords: Option<String>,
    depth: Option<String>,
    mode: Option<String>,
    strategy_mode: Option<String>,
    #[serde(default)]
    enable_web_fact_check: bool,
    preview_id: Option<String>,
    authorized: bool,
}

#[tauri::command]
pub async fn list_external_references(
    app: AppHandle,
    document_id: Option<String>,
) -> Result<Value, String> {
    call_python(
        app,
        GLOBAL_ENGINE,
        json!({ "command": "list_references", "document_id": document_id }),
    )
    .await
}

#[tauri::command]
pub fn start_cross_work(app: AppHandle, request: CrossWorkRunInput) -> Result<u64, String> {
    if !request.authorized {
        return Err("请确认当前多书范围后再发起研究。".into());
    }
    let mut payload = serde_json::to_value(request).map_err(|_| STATE_ERROR)?;
    payload["command"] = json!("run_cross_work");
    payload["stream_progress"] = json!(true);
    let job_id = {
        let state = app.state::<CrossWorkJobs>();
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        if jobs.current.as_ref().is_some_and(|job| job.outcome.is_none()) {
            return Err("已有分组研究任务正在运行。".into());
        }
        jobs.next_id += 1;
        let id = jobs.next_id;
        jobs.current = Some(Job {
            id,
            pipe: None,
            cancelled: false,
            phase: "exploring".into(),
            rlm_progress: None,
            trace: Vec::new(),
            outcome: None,
        });
        id
    };
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = run_job(&app, job_id, payload);
        let state = app.state::<CrossWorkJobs>();
        if let Ok(mut jobs) = state.0.lock() {
            if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                job.pipe.take();
                job.outcome = Some(outcome);
            }
        };
    });
    Ok(job_id)
}

fn read_cross_work_output(
    reader: impl BufRead,
    mut report_phase: impl FnMut(String),
    mut report_trace: impl FnMut(crate::research::TraceStep),
    mut report_rlm: impl FnMut(crate::research::RlmProgressEvent),
) -> Result<EngineReply, String> {
    let mut reply = None;
    for line in reader.lines() {
        let line = line.map_err(|_| PROCESS_ERROR)?;
        if reply.is_some() {
            return Err(PROCESS_ERROR.into());
        }
        match serde_json::from_str(&line).map_err(|_| PROCESS_ERROR)? {
            CrossWorkOutput::StrategyResolved { .. } => {}
            CrossWorkOutput::RlmProgress { rlm, .. } => report_rlm(rlm),
            CrossWorkOutput::TraceStep { step, .. } => report_trace(step),
            CrossWorkOutput::Progress { phase } => report_phase(phase),
            CrossWorkOutput::Reply(result) => reply = Some(result),
        }
    }
    reply.ok_or_else(|| PROCESS_ERROR.into())
}

fn run_job(app: &AppHandle, job_id: u64, payload: Value) -> Result<Value, String> {
    let state = app.state::<CrossWorkJobs>();
    let child = {
        let mut jobs = state.0.lock().map_err(|_| STATE_ERROR)?;
        let job = jobs
            .current
            .as_mut()
            .filter(|job| job.id == job_id)
            .ok_or(STATE_ERROR)?;
        if job.cancelled {
            return Err("分组研究任务已取消。".into());
        }
        let (child, pipe) = start_interactive(
            app,
            GLOBAL_ENGINE,
            TaskSpec {
                kind: "cross_work",
                label: "多书联合研究",
                payload: &payload,
                legacy_job: Some(job_id),
            },
            STATE_ERROR,
        )?;
        job.pipe = Some(pipe);
        child
    };
    child.finish_stream(|reader| {
        read_cross_work_output(
            reader,
            |phase| {
                if let Ok(mut jobs) = state.0.lock() {
                    if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                        job.phase = phase;
                    }
                }
            },
            |step| {
                if let Ok(mut jobs) = state.0.lock() {
                    if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                        if job.trace.len() < 48 {
                            job.trace.push(step);
                        }
                    }
                }
            },
            |rlm| {
                if let Ok(mut jobs) = state.0.lock() {
                    if let Some(job) = jobs.current.as_mut().filter(|job| job.id == job_id) {
                        job.rlm_progress = Some(rlm);
                    }
                }
            },
        )
    })
}

#[tauri::command]
pub fn cross_work_status(jobs: State<'_, CrossWorkJobs>, job_id: u64) -> Result<Value, String> {
    let guard = jobs.0.lock().map_err(|_| STATE_ERROR)?;
    let job = guard
        .current
        .as_ref()
        .filter(|job| job.id == job_id)
        .ok_or(STATE_ERROR)?;
    Ok(match &job.outcome {
        None if job.cancelled => json!({ "state": "cancelling", "phase": job.phase, "trace": job.trace, "rlm_progress": job.rlm_progress }),
        None => json!({ "state": "running", "phase": job.phase, "trace": job.trace, "rlm_progress": job.rlm_progress }),
        Some(Ok(report)) => json!({ "state": "finished", "report": report }),
        Some(Err(_)) if job.cancelled => json!({ "state": "cancelled" }),
        Some(Err(error)) => json!({ "state": "failed", "error": error }),
    })
}

#[tauri::command]
pub fn cancel_cross_work(jobs: State<'_, CrossWorkJobs>, job_id: u64) -> Result<(), String> {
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

#[tauri::command]
pub async fn list_cross_work_reports(
    app: AppHandle,
    group_id: Option<String>,
) -> Result<Value, String> {
    call_python(
        app,
        GLOBAL_ENGINE,
        json!({ "command": "list_reports", "group_id": group_id }),
    )
    .await
}

#[tauri::command]
pub async fn get_cross_work_report(app: AppHandle, report_id: String) -> Result<Value, String> {
    call_python(
        app,
        GLOBAL_ENGINE,
        json!({ "command": "get_report", "report_id": report_id }),
    )
    .await
}

#[tauri::command]
pub async fn delete_cross_work_report(app: AppHandle, report_id: String) -> Result<Value, String> {
    call_python(
        app,
        GLOBAL_ENGINE,
        json!({ "command": "delete_report", "report_id": report_id }),
    )
    .await
}

#[tauri::command]
pub async fn export_cross_work_report(
    app: AppHandle,
    report_id: String,
) -> Result<Option<Value>, String> {
    export_markdown(
        app,
        "导出分组研究问答报告",
        "分组联合研究",
        &report_id,
        GLOBAL_ENGINE,
        json!({ "command": "export_report", "report_id": report_id }),
    )
    .await
}
