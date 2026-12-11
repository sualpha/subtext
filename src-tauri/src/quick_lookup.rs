use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    io::{BufRead, BufReader, Write},
    process::ChildStdin,
    sync::Mutex,
};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;

const REFERENCE_LINKS_ENGINE: &str = concat!(
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    "_SUBTEXT_CORPUS_LIBRARY_ONLY = True\n",
    include_str!("../../backend/library/corpus.py"),
    "\n",
    include_str!("../../backend/library/reference_links.py"),
);

const QUICK_LOOKUP_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_runtime.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"),
    "\n",
    include_str!("../../backend/research/historical_search.py"),
    "\n",
    include_str!("../../backend/research/quick_lookup.py"),
);

const LOOKUP_JOB_ERROR: &str = "伴读查询状态不可用，请重试。";

#[derive(Deserialize)]
#[serde(untagged)]
enum LookupOutput {
    Progress { progress: Value },
    Reply(super::EngineReply),
}

struct ActiveLookupJob {
    id: u64,
    pipe: Option<ChildStdin>,
    cancelled: bool,
}

#[derive(Default)]
struct LookupJobRegistry {
    next_id: u64,
    active: Option<ActiveLookupJob>,
}

#[derive(Default)]
pub struct QuickLookupJobs(Mutex<LookupJobRegistry>);

#[tauri::command]
pub async fn ensure_and_list_page_references(
    app: AppHandle,
    document_id: String,
    start_offset: i64,
    end_offset: i64,
    force_rebuild: Option<bool>,
) -> Result<Value, String> {
    let force = force_rebuild.unwrap_or(false);
    if !force {
        let lib_path = super::library_path(&app)?;
        let doc_clone = document_id.clone();
        let fast = tauri::async_runtime::spawn_blocking(move || {
            super::lexicon::read_page_references_fast(&lib_path, &doc_clone, start_offset, end_offset)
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
        REFERENCE_LINKS_ENGINE,
        json!({
            "command": "list_page_references",
            "document_id": document_id,
            "start_offset": start_offset,
            "end_offset": end_offset,
            "force_rebuild": force,
        }),
    )
    .await
}

#[tauri::command]
pub async fn lookup_local_term(
    app: AppHandle,
    document_id: String,
    term: String,
    start_offset: i64,
    end_offset: i64,
    current_chapter_index: Option<i64>,
    context_before: Option<String>,
    context_after: Option<String>,
) -> Result<Value, String> {
    let lib_path = super::library_path(&app)?;
    let chapter_idx = current_chapter_index.unwrap_or(1);
    let ctx_before = context_before.unwrap_or_default();
    let ctx_after = context_after.unwrap_or_default();
    tauri::async_runtime::spawn_blocking(move || {
        let lexicon = super::lexicon::lookup_lexicon_term(&app, &term, &ctx_before, &ctx_after);
        let cleaned = lexicon["query"].as_str().unwrap_or(term.trim()).to_owned();
        let normalized = lexicon["normalized"].as_str().unwrap_or(&cleaned).to_owned();
        let book_ctx = super::lexicon::read_local_book_context_fast(
            &lib_path,
            &document_id,
            &cleaned,
            &normalized,
            start_offset,
            end_offset,
            chapter_idx,
        );
        let is_quote_mode = cleaned.chars().count() >= 17;
        Ok(json!({
            "lexicon": lexicon,
            "custom_entry": book_ctx["custom_entry"],
            "is_quote_mode": is_quote_mode,
            "book_entities": book_ctx["book_entities"],
            "local_quote_matches": book_ctx["local_quote_matches"],
            "cache": book_ctx["cache"],
            "settings": book_ctx["settings"],
        }))
    })
    .await
    .map_err(|_| "本机词典查询未完成，请重试。".to_owned())?
}

#[tauri::command]
pub async fn get_custom_lexicon_status(app: AppHandle) -> Result<Value, String> {
    let lib_path = super::library_path(&app)?;
    tauri::async_runtime::spawn_blocking(move || super::lexicon::get_custom_lexicon_status(&lib_path))
        .await
        .map_err(|_| "无法读取本机个人词表状态。".to_owned())?
}

#[tauri::command]
pub async fn import_custom_lexicon(app: AppHandle) -> Result<Option<Value>, String> {
    let lib_path = super::library_path(&app)?;
    tauri::async_runtime::spawn_blocking(move || {
        let Some(selected) = app
            .dialog()
            .file()
            .set_title("导入本机个人中文词表（.json / .tsv）")
            .add_filter("个人词表", &["json", "tsv", "txt"])
            .blocking_pick_file()
        else {
            return Ok(None);
        };
        let path = selected
            .into_path()
            .map_err(|_| "无法读取所选词表文件路径。".to_owned())?;
        super::lexicon::import_custom_lexicon_file(&lib_path, &path).map(Some)
    })
    .await
    .map_err(|_| "导入个人词表未完成，请重试。".to_owned())?
}

#[tauri::command]
pub async fn clear_custom_lexicon(app: AppHandle) -> Result<Value, String> {
    let lib_path = super::library_path(&app)?;
    tauri::async_runtime::spawn_blocking(move || super::lexicon::clear_custom_lexicon(&lib_path))
        .await
        .map_err(|_| "清空本机个人词表未完成，请重试。".to_owned())?
}

#[tauri::command]
pub async fn get_quick_lookup_state(
    app: AppHandle,
    document_id: String,
) -> Result<Value, String> {
    if let Ok(lib_path) = super::library_path(&app) {
        let doc_clone = document_id.clone();
        let fast = tauri::async_runtime::spawn_blocking(move || {
            super::lexicon::read_quick_lookup_state_fast(&lib_path, &doc_clone)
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
        QUICK_LOOKUP_ENGINE,
        json!({
            "command": "get_lookup_state",
            "document_id": document_id,
        }),
    )
    .await
}

#[tauri::command]
pub async fn save_quick_lookup_settings(
    app: AppHandle,
    document_id: String,
    allow_encyclopedia: Option<bool>,
    allow_ai_summary: Option<bool>,
    auto_expand_context: Option<bool>,
    confirm_endpoint: Option<bool>,
) -> Result<Value, String> {
    super::call_python(
        app,
        QUICK_LOOKUP_ENGINE,
        json!({
            "command": "save_lookup_settings",
            "document_id": document_id,
            "allow_encyclopedia": allow_encyclopedia,
            "allow_ai_summary": allow_ai_summary,
            "auto_expand_context": auto_expand_context,
            "confirm_endpoint": confirm_endpoint.unwrap_or(false),
        }),
    )
    .await
}

#[tauri::command]
pub fn cancel_contextual_lookup(
    state: State<'_, QuickLookupJobs>,
    job_id: Option<u64>,
) -> Result<(), String> {
    let mut reg = state.0.lock().map_err(|_| LOOKUP_JOB_ERROR)?;
    if let Some(ref mut job) = reg.active {
        if job_id.is_none() || job_id == Some(job.id) {
            job.cancelled = true;
            job.pipe.take();
        }
    }
    Ok(())
}

#[tauri::command]
pub fn start_contextual_lookup(
    app: AppHandle,
    document_id: String,
    start_offset: i64,
    end_offset: i64,
    fetch_encyclopedia: Option<bool>,
    run_ai_summary: Option<bool>,
    force_refresh: Option<bool>,
    confirm_encyclopedia: Option<bool>,
    confirm_ai: Option<bool>,
    lexicon_hint: Option<String>,
) -> Result<u64, String> {
    let payload = json!({
        "command": "run_contextual_lookup",
        "document_id": document_id,
        "start_offset": start_offset,
        "end_offset": end_offset,
        "fetch_encyclopedia": fetch_encyclopedia.unwrap_or(true),
        "run_ai_summary": run_ai_summary.unwrap_or(true),
        "force_refresh": force_refresh.unwrap_or(false),
        "confirm_encyclopedia": confirm_encyclopedia.unwrap_or(false),
        "confirm_ai": confirm_ai.unwrap_or(false),
        "lexicon_hint": lexicon_hint.unwrap_or_default(),
        "stream_progress": true,
    });

    let job_id = {
        let state = app.state::<QuickLookupJobs>();
        let mut reg = state.0.lock().map_err(|_| LOOKUP_JOB_ERROR)?;
        if let Some(ref mut prev) = reg.active {
            prev.cancelled = true;
            prev.pipe.take();
        }
        reg.next_id += 1;
        let id = reg.next_id;
        reg.active = Some(ActiveLookupJob {
            id,
            pipe: None,
            cancelled: false,
        });
        id
    };

    let doc_for_thread = document_id.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let outcome = run_lookup_job(&app, job_id, payload);
        let mut was_cancelled = false;
        let state = app.state::<QuickLookupJobs>();
        if let Ok(mut reg) = state.0.lock() {
            if let Some(ref mut job) = reg.active {
                if job.id == job_id {
                    job.pipe.take();
                    was_cancelled = job.cancelled;
                    reg.active = None;
                }
            }
        }
        let finish_event = match outcome {
            Ok(data) => json!({
                "document_id": doc_for_thread,
                "job_id": job_id,
                "state": "finished",
                "data": data,
            }),
            Err(_) if was_cancelled => json!({
                "document_id": doc_for_thread,
                "job_id": job_id,
                "state": "cancelled",
            }),
            Err(error) => json!({
                "document_id": doc_for_thread,
                "job_id": job_id,
                "state": "failed",
                "error": error,
            }),
        };
        crate::companion_gateway::emit_all(&app, "quick-lookup-finished", finish_event);
    });
    Ok(job_id)
}

fn run_lookup_job(app: &AppHandle, job_id: u64, payload: Value) -> Result<Value, String> {
    let mut bytes = serde_json::to_vec(&payload).map_err(|_| LOOKUP_JOB_ERROR)?;
    bytes.push(b'\n');
    let state = app.state::<QuickLookupJobs>();
    let mut child = {
        let mut reg = state.0.lock().map_err(|_| LOOKUP_JOB_ERROR)?;
        let Some(ref mut job) = reg.active.as_mut().filter(|j| j.id == job_id) else {
            return Err("伴读查询已取消。".into());
        };
        if job.cancelled {
            return Err("伴读查询已取消。".into());
        }
        let mut child = super::spawn_python(app, QUICK_LOOKUP_ENGINE)?;
        let write = child.stdin.take().ok_or(LOOKUP_JOB_ERROR).and_then(|mut pipe| {
            pipe.write_all(&bytes).map_err(|_| LOOKUP_JOB_ERROR)?;
            let _ = pipe.flush();
            job.pipe = Some(pipe);
            Ok(())
        });
        if let Err(err) = write {
            let _ = child.kill();
            let _ = child.wait();
            return Err(err.into());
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
                match serde_json::from_str::<LookupOutput>(&line)
                    .map_err(|_| super::PROCESS_ERROR)?
                {
                    LookupOutput::Progress { progress } => {
                        crate::companion_gateway::emit_all(&app, "quick-lookup-stream",
                            json!({
                                "job_id": job_id,
                                "progress": progress,
                            }),
                        );
                    }
                    LookupOutput::Reply(r) => {
                        reply = Some(r);
                    }
                }
            }
            reply.ok_or_else(|| super::PROCESS_ERROR.into())
        });

    let status = child.wait().map_err(|_| super::PROCESS_ERROR)?;
    if !status.success() && read_res.is_err() {
        return Err(super::PROCESS_ERROR.into());
    }
    match read_res? {
        super::EngineReply::Success { data } => Ok(data),
        super::EngineReply::Failure { error } => Err(error),
    }
}
