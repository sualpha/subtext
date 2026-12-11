use super::task_bridge::{spawn_worker, TaskSpec, WorkerStdin};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Write},
    sync::Mutex,
};
use tauri::{AppHandle, Manager, State};

const CHAPTER_GUIDE_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_runtime.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"),
    "\n",
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    "_SUBTEXT_CORPUS_LIBRARY_ONLY = True\n", // 复用原文目录接口，避免执行书库入口。
    include_str!("../../backend/library/corpus.py"), // 同阅读页使用相同的目录来源。
    "\n", // 分隔嵌入模块源码。
    include_str!("../../backend/research/chapter_guide.py"),
);
const GUIDE_JOB_ERROR: &str = "本页导览任务状态不可用，请重试。"; // 按页提示任务错误。

#[derive(Deserialize)]
#[serde(untagged)]
enum GuideOutput {
    Progress { progress: Value },
    Reply(super::EngineReply),
}

struct GuideJob {
    id: u64,
    request_id: u64, // 将进度与发起请求的正文页关联。
    pipe: Option<WorkerStdin>,
    cancelled: bool,
    progress: Option<Value>,
    outcome: Option<Result<Value, String>>,
}

#[derive(Default)]
struct GuideJobRegistry {
    next_id: u64,
    by_doc: HashMap<String, GuideJob>,
    by_id: HashMap<u64, String>,
}

#[derive(Default)]
pub struct ChapterGuideJobs(Mutex<GuideJobRegistry>);

#[tauri::command]
pub async fn get_chapter_guide_state(
    app: AppHandle,
    document_id: String,
    guide_mode: Option<String>,
    page_start: Option<u32>, // 当前正文页起点。
    page_end: Option<u32>, // 当前正文页末尾。
) -> Result<Value, String> {
    if let Ok(lib_path) = super::library_path(&app) {
        let doc_clone = document_id.clone();
        let mode_clone = guide_mode.clone();
        let fast = tauri::async_runtime::spawn_blocking(move || {
            super::lexicon::read_chapter_guide_state_fast(
                &lib_path,
                &doc_clone,
                mode_clone.as_deref(),
                page_start,
                page_end,
            )
        })
        .await
        .ok()
        .flatten();
        if let Some(hit) = fast {
            return Ok(hit);
        }
    }
    super::call_python(
        app,
        CHAPTER_GUIDE_ENGINE,
        json!({
            "command": "get_guide_state",
            "document_id": document_id,
            "guide_mode": guide_mode,
            "page_start": page_start, // 只读取指定范围的导览缓存。
            "page_end": page_end, // 与正文读取返回的页尾一致。
        }),
    )
    .await
}

#[tauri::command]
pub async fn save_chapter_guide_settings(
    app: AppHandle,
    document_id: String,
    enabled: Option<bool>,
    guide_mode: Option<String>,
    default_collapsed: Option<bool>,
    confirm_endpoint: Option<bool>,
    page_start: Option<u32>, // 保存后可查询当前页。
    page_end: Option<u32>, // 页范围以原文引擎坐标为准。
) -> Result<Value, String> {
    if enabled == Some(false) {
        let _ = cancel_book_chapter_guide_internal(&app, &document_id, None); // 关闭开关时取消本书所有在途导览。
    }
    super::call_python(
        app,
        CHAPTER_GUIDE_ENGINE,
        json!({
            "command": "save_guide_settings",
            "document_id": document_id,
            "enabled": enabled,
            "guide_mode": guide_mode,
            "default_collapsed": default_collapsed,
            "confirm_endpoint": confirm_endpoint.unwrap_or(false),
            "page_start": page_start, // 返回当前页所选模式的缓存。
            "page_end": page_end, // 同一页用精确范围读取。
        }),
    )
    .await
}

fn cancel_book_chapter_guide_internal(app: &AppHandle, document_id: &str, request_id: Option<u64>) -> Result<(), String> { // 切页取消只针对离开的请求。
    let state = app.state::<ChapterGuideJobs>();
    let mut reg = state.0.lock().map_err(|_| GUIDE_JOB_ERROR)?;
    if let Some(job) = reg.by_doc.get_mut(document_id) {
        if job.outcome.is_none() && (request_id.is_none() || request_id == Some(job.request_id)) { // 避免晚到的取消影响新页。
            job.cancelled = true;
            job.pipe.take();
        }
    }
    Ok(())
}

#[tauri::command]
pub fn start_chapter_guide_job(
    app: AppHandle,
    document_id: String,
    page_start: u32, // 当前阅读页左闭区间起点。
    page_end: u32, // 当前阅读页右开区间终点。
    prewarm_from: Option<u32>, // 后台预备时通过当前页起点验证相邻范围。
    request_id: u64, // 匹配快速翻页前后不同的任务请求。
    guide_mode: Option<String>,
    force_regenerate: Option<bool>,
) -> Result<u64, String> {
    let mut payload = json!({
        "command": "generate_guides",
        "document_id": document_id,
        "page_start": page_start, // 后端会复核同一分页范围。
        "page_end": page_end, // 模型正文输入截止到该页尾。
        "prewarm_from": prewarm_from, // 区分用户打开的正文页和预备页。
        "guide_mode": guide_mode,
        "force_regenerate": force_regenerate.unwrap_or(false),
        "authorized": true,
        "stream_progress": true,
    });

    let job_id = {
        let state = app.state::<ChapterGuideJobs>();
        let mut reg = state.0.lock().map_err(|_| GUIDE_JOB_ERROR)?;
        // 打开新页时取消本书尚未完成的旧页任务。
        if let Some(prev) = reg.by_doc.get_mut(&document_id) {
            if prev.outcome.is_none() {
                prev.cancelled = true;
                prev.pipe.take();
            }
        }
        reg.next_id += 1;
        let id = reg.next_id;
        reg.by_id.insert(id, document_id.clone());
        reg.by_doc.insert(
            document_id.clone(),
            GuideJob {
                id,
                request_id, // 供按页取消与界面过滤晚到事件。
                pipe: None,
                cancelled: false,
                progress: Some(json!({ "phase": "starting", "completed": 0, "total": 0 })),
                outcome: None,
            },
        );
        id
    };
    payload["job_nonce"] = json!(job_id);

    let doc_for_thread = document_id.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = run_guide_job(&app, &doc_for_thread, job_id, request_id, payload); // 流式更新携带发起页的请求标识。
        let mut was_cancelled = false;
        let state = app.state::<ChapterGuideJobs>();
        if let Ok(mut reg) = state.0.lock() {
            if let Some(job) = reg.by_doc.get_mut(&doc_for_thread).filter(|j| j.id == job_id) {
                job.pipe.take();
                was_cancelled = job.cancelled;
                job.outcome = Some(outcome.clone());
            }
        }
        let finish_event = match outcome {
            Ok(data) => json!({
                "document_id": doc_for_thread,
                "job_id": job_id,
                "request_id": request_id, // 仅应用到对应页面和模式的请求。
                "state": "finished",
                "data": data,
            }),
            Err(_) if was_cancelled => json!({
                "document_id": doc_for_thread,
                "job_id": job_id,
                "request_id": request_id, // 取消结果不能清空新页的进度。
                "state": "cancelled",
            }),
            Err(error) => json!({
                "document_id": doc_for_thread,
                "job_id": job_id,
                "request_id": request_id, // 错误只显示在发起请求的页面。
                "state": "failed",
                "error": error,
            }),
        };
        crate::companion_gateway::emit_all(&app, "chapter-guide-finished", finish_event);
    });
    Ok(job_id)
}

fn run_guide_job(
    app: &AppHandle,
    document_id: &str,
    job_id: u64,
    request_id: u64, // 转发界面请求标识用于过滤过期事件。
    payload: Value,
) -> Result<Value, String> {
    let mut bytes = serde_json::to_vec(&payload).map_err(|_| GUIDE_JOB_ERROR)?;
    bytes.push(b'\n');
    let state = app.state::<ChapterGuideJobs>();
    let mut child = {
        let mut reg = state.0.lock().map_err(|_| GUIDE_JOB_ERROR)?;
        let job = reg
            .by_doc
            .get_mut(document_id)
            .filter(|j| j.id == job_id)
            .ok_or(GUIDE_JOB_ERROR)?;
        if job.cancelled {
            return Err("本页导览任务已取消。".into()); // 旧页取消不会打断正文读取。
        }
        let mut child = spawn_worker(
            app,
            CHAPTER_GUIDE_ENGINE,
            TaskSpec {
                kind: "chapter_guide",
                label: "本页导览", // 任务中心显示当前功能名称。
                payload: &payload,
                legacy_job: Some(job_id),
            },
        )?;
        let write = child.stdin.take().ok_or(GUIDE_JOB_ERROR).and_then(|mut pipe| {
            pipe.write_all(&bytes).map_err(|_| GUIDE_JOB_ERROR)?;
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
                if line.trim().is_empty() {
                    continue;
                }
                match serde_json::from_str::<GuideOutput>(&line)
                    .map_err(|_| super::PROCESS_ERROR)?
                {
                    GuideOutput::Progress { progress } => {
                        if let Ok(mut reg) = state.0.lock() {
                            if let Some(job) = reg.by_doc.get_mut(document_id).filter(|j| j.id == job_id) {
                                job.progress = Some(progress.clone());
                            }
                        }
                        crate::companion_gateway::emit_all(&app, "chapter-guide-update",
                            json!({
                                "document_id": document_id,
                                "job_id": job_id,
                                "request_id": request_id, // 匹配前端的在途页任务。
                                "progress": progress,
                            }),
                        );
                    }
                    GuideOutput::Reply(r) => {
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
pub fn cancel_chapter_guide_job(
    jobs: State<'_, ChapterGuideJobs>,
    job_id: u64,
) -> Result<(), String> {
    let mut reg = jobs.0.lock().map_err(|_| GUIDE_JOB_ERROR)?;
    if let Some(doc_id) = reg.by_id.get(&job_id).cloned() {
        if let Some(job) = reg.by_doc.get_mut(&doc_id).filter(|j| j.id == job_id) {
            if job.outcome.is_none() {
                job.cancelled = true;
                job.pipe.take();
            }
        }
    }
    Ok(())
}

#[tauri::command]
pub fn cancel_book_chapter_guide(
    app: AppHandle,
    document_id: String,
    request_id: Option<u64>, // 可只取消已离开的页面请求。
) -> Result<(), String> {
    cancel_book_chapter_guide_internal(&app, &document_id, request_id) // 不影响新页已经开始的任务。
}
