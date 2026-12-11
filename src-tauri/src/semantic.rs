use super::task_bridge::{run_worker, TaskSpec};
use serde_json::{json, Value};
use std::{collections::HashMap, sync::Mutex};
use tauri::{AppHandle, Manager};

const SEMANTIC_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_runtime.py"),
    "\n",
    include_str!("../../backend/core/markdown_export.py"),
    "\n",
    include_str!("../../backend/core/engine_settings.py"),
    "\n",
    include_str!("../../backend/library/semantic_index.py"),
    "\nsemantic_main()\n",
);

enum BuildState {
    Building,
    Failed { error: String, retry_local: bool },
}

#[derive(Default)]
pub(crate) struct SemanticJobs(Mutex<HashMap<String, BuildState>>);

fn begin_build(app: &AppHandle, document_id: &str) -> Result<bool, String> {
    let state = app.state::<SemanticJobs>();
    let mut jobs = state.0.lock().map_err(|_| super::PROCESS_ERROR)?;
    if matches!(jobs.get(document_id), Some(BuildState::Building)) {
        return Ok(false);
    }
    jobs.insert(document_id.to_owned(), BuildState::Building);
    Ok(true)
}

fn finish_build(app: &AppHandle, document_id: &str, result: &Result<Value, String>, retry_local: bool) {
    if let Ok(mut jobs) = app.state::<SemanticJobs>().0.lock() {
        match result {
            Ok(_) => {
                jobs.remove(document_id);
            }
            Err(error) => {
                jobs.insert(document_id.to_owned(), BuildState::Failed { error: error.clone(), retry_local });
            }
        }
    }
    crate::companion_gateway::emit_all(&app, "semantic-index-changed", document_id);
}

pub(crate) fn queue_local_index(app: AppHandle, document_id: String) -> Result<(), String> {
    if !begin_build(&app, &document_id)? {
        return Ok(());
    }
    crate::companion_gateway::emit_all(&app, "semantic-index-changed", &document_id);
    tauri::async_runtime::spawn_blocking(move || {
        let payload = json!({ "command": "ensure_local", "document_id": document_id, "skip_short": true });
        let result = run_worker(&app, SEMANTIC_ENGINE, TaskSpec {
            kind: "semantic_index", label: "原文相似度索引", payload: &payload, legacy_job: None, // 自动建立本机字词相似度索引。
        });
        finish_build(&app, &document_id, &result, true);
    });
    Ok(())
}

#[tauri::command]
pub fn retry_local_semantic_index(app: AppHandle, document_id: String) -> Result<(), String> {
    queue_local_index(app, document_id)
}

pub(crate) fn restore_without_index_writes(
    app: &AppHandle,
    restore: impl FnOnce() -> Result<Value, String>,
) -> Result<Value, String> {
    let state = app.state::<SemanticJobs>();
    let mut jobs = state.0.lock().map_err(|_| super::PROCESS_ERROR)?;
    if jobs.values().any(|status| matches!(status, BuildState::Building)) {
        return Err("检索索引正在写入，请等待构建结束后重试恢复。".into()); // 涵盖两种索引。
    }
    let result = restore();
    if result.is_ok() {
        jobs.clear();
    }
    result
}

#[tauri::command]
pub async fn load_embedding_config(app: AppHandle) -> Result<Value, String> {
    super::call_python(app, SEMANTIC_ENGINE, json!({ "command": "read_config" })).await
}

#[tauri::command]
pub async fn save_embedding_config(
    app: AppHandle,
    backend: String,
    model: Option<String>,
) -> Result<Value, String> {
    super::call_python(
        app,
        SEMANTIC_ENGINE,
        json!({ "command": "save_config", "backend": backend, "model": model }),
    )
    .await
}

#[tauri::command]
pub async fn semantic_index_status(app: AppHandle, document_id: String) -> Result<Value, String> {
    let mut status = super::call_python(
        app.clone(),
        SEMANTIC_ENGINE,
        json!({ "command": "status", "document_id": document_id }),
    )
    .await?;
    let state = app.state::<SemanticJobs>();
    let jobs = state.0.lock().map_err(|_| super::PROCESS_ERROR)?;
    match jobs.get(&document_id) {
        Some(BuildState::Building) => status["building"] = json!(true),
        Some(BuildState::Failed { error, retry_local }) => {
            status["build_error"] = json!(error);
            status["retry_local"] = json!(retry_local);
        }
        None => {}
    }
    Ok(status)
}

#[tauri::command]
pub async fn build_semantic_index(
    app: AppHandle,
    document_id: String,
    expected_external_endpoint: Option<String>,
) -> Result<Value, String> {
    if !begin_build(&app, &document_id)? {
        return Err("当前版本的检索索引正在构建。".into()); // 构建占用由两种索引共享。
    }
    crate::companion_gateway::emit_all(&app, "semantic-index-changed", &document_id);
    let worker_app = app.clone();
    let worker_id = document_id.clone();
    let result = tauri::async_runtime::spawn_blocking(move || {
        let payload = json!({ "command": "build", "document_id": worker_id,
            "expected_external_endpoint": expected_external_endpoint });
        run_worker(&worker_app, SEMANTIC_ENGINE, TaskSpec {
            kind: "semantic_index", label: "检索索引构建", payload: &payload, legacy_job: None, // 手动构建使用当前配置的索引类型。
        })
    }).await.unwrap_or_else(|_| Err(super::PROCESS_ERROR.into()));
    finish_build(&app, &document_id, &result, false);
    result
}

#[tauri::command]
pub async fn semantic_search_document(
    app: AppHandle,
    document_id: String,
    query: String,
    limit: Option<u32>,
    expected_external_endpoint: Option<String>,
) -> Result<Value, String> {
    super::call_python(
        app,
        SEMANTIC_ENGINE,
        json!({
            "command": "search",
            "document_id": document_id,
            "query": query,
            "limit": limit.unwrap_or(12),
            "expected_external_endpoint": expected_external_endpoint,
        }),
    )
    .await
}
