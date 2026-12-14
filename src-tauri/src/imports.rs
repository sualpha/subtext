use crate::python::bundles::CORPUS_ENGINE;
use crate::python::{run_python, PROCESS_ERROR};
use std::{path::Path, sync::Mutex};

use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;

struct ImportPreview {
    id: u64,
    path: String,
    original_hash: String,
    upload: Option<tempfile::TempDir>,
}

#[derive(Default)]
struct ImportState {
    next_id: u64,
    preview: Option<ImportPreview>,
    busy: bool,
}

#[derive(Default)]
pub(crate) struct ImportDrafts(Mutex<ImportState>);

const BUSY: &str = "导入正在处理，请稍后再试。";
const PREVIEW_INVALID: &str = "导入预览已失效，请重新选择文件。";

fn inspect_selected(app: &AppHandle) -> Result<Option<(String, Value)>, String> {
    let Some(file) = app
        .dialog()
        .file()
        .set_title("选择要预览的文档")
        .add_filter("TXT、EPUB、Markdown", &["txt", "epub", "md", "markdown"])
        .blocking_pick_file()
    else {
        return Ok(None);
    };
    let path = file.into_path().map_err(|_| "无法打开所选文件。")?;
    let path = path.to_str().ok_or("文件路径包含不支持的字符。")?;
    Ok(Some((path.to_owned(), inspect_path(app, path, false)?)))
}

fn inspect_path(app: &AppHandle, path: &str, companion_upload: bool) -> Result<Value, String> {
    run_python(app, CORPUS_ENGINE, json!({
        "command": "preview_import", "path": path, "companion_upload": companion_upload,
    }))
}

fn set_preview(
    state: &mut ImportState,
    path: String,
    mut preview: Value,
    upload: Option<tempfile::TempDir>,
) -> Result<Value, String> {
    let fields = preview.as_object_mut().ok_or(PROCESS_ERROR)?;
    let original_hash = fields.remove("original_hash")
        .and_then(|value| value.as_str().map(str::to_owned)).ok_or(PROCESS_ERROR)?;
    let id = state.next_id.checked_add(1).ok_or(PROCESS_ERROR)?;
    state.next_id = id;
    state.preview = Some(ImportPreview { id, path, original_hash, upload });
    fields.insert("preview_id".into(), json!(id));
    Ok(preview)
}

pub(crate) fn preview_upload(
    app: &AppHandle,
    drafts: &ImportDrafts,
    directory: tempfile::TempDir,
    path: &Path,
) -> Result<Value, String> {
    let path = path.to_str().ok_or("文件名包含不支持的字符。")?;
    {
        let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
        if state.busy { return Err(BUSY.into()); }
        state.busy = true;
    }
    let preview = inspect_path(app, path, true);
    let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
    state.busy = false;
    set_preview(&mut state, path.to_owned(), preview?, Some(directory))
}

#[tauri::command]
pub(crate) async fn preview_document_import(app: AppHandle) -> Result<Option<Value>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let drafts = app.state::<ImportDrafts>();
        {
            let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
            if state.busy {
                return Err(BUSY.into());
            }
            state.busy = true;
        }
        let inspected = inspect_selected(&app);
        let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
        state.busy = false;
        let Some((path, preview)) = inspected? else { return Ok(None); };
        set_preview(&mut state, path, preview, None).map(Some)
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

#[tauri::command]
pub(crate) async fn confirm_document_import(app: AppHandle, preview_id: u64) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let drafts = app.state::<ImportDrafts>();
        confirm_preview(&app, &drafts, preview_id)
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

pub(crate) fn confirm_preview(app: &AppHandle, drafts: &ImportDrafts, preview_id: u64) -> Result<Value, String> {
    let request = {
        let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
        if state.busy {
            return Err(BUSY.into());
        }
        let preview = state.preview.as_ref().filter(|item| item.id == preview_id).ok_or(PREVIEW_INVALID)?;
        let request = json!({
            "command": "confirm_import",
            "path": preview.path,
            "original_hash": preview.original_hash,
            "companion_upload": preview.upload.is_some(),
        });
        state.busy = true;
        request
    };
    let result = run_python(app, CORPUS_ENGINE, request);
    let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
    state.busy = false;
    if result.is_ok() {
        state.preview = None;
    }
    drop(state);
    if let Ok(imported) = &result {
        if let Some(document_id) = imported["document"]["document_id"].as_str() {
            super::task_bridge::local_event(app, "document.imported", json!({"document_id":document_id}));
        }
    }
    result
}

#[tauri::command]
pub(crate) fn discard_document_import(drafts: State<'_, ImportDrafts>, preview_id: u64) -> Result<(), String> {
    discard_preview(&drafts, preview_id)
}

pub(crate) fn discard_preview(drafts: &ImportDrafts, preview_id: u64) -> Result<(), String> {
    let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
    if state.busy {
        return Err(BUSY.into());
    }
    if state.preview.as_ref().is_some_and(|item| item.id == preview_id) {
        state.preview = None;
    }
    Ok(())
}
