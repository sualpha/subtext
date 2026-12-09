use std::sync::Mutex;

use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;

use crate::{run_python, ENGINE, PROCESS_ERROR};

struct ImportPreview {
    id: u64,
    path: String,
    original_hash: String,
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
    let preview = run_python(app, ENGINE, json!({"command": "preview_import", "path": path}))?;
    Ok(Some((path.to_owned(), preview)))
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
        let Some((path, mut preview)) = inspected? else {
            return Ok(None);
        };
        let fields = preview.as_object_mut().ok_or(PROCESS_ERROR)?;
        let original_hash = fields
            .remove("original_hash")
            .and_then(|value| value.as_str().map(str::to_owned))
            .ok_or(PROCESS_ERROR)?;
        state.next_id += 1;
        let id = state.next_id;
        state.preview = Some(ImportPreview { id, path, original_hash });
        fields.insert("preview_id".into(), json!(id));
        Ok(Some(preview))
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

#[tauri::command]
pub(crate) async fn confirm_document_import(app: AppHandle, preview_id: u64) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let drafts = app.state::<ImportDrafts>();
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
            });
            state.busy = true;
            request
        };
        let result = run_python(&app, ENGINE, request);
        let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
        state.busy = false;
        if result.is_ok() {
            state.preview = None;
        }
        drop(state);
        if let Ok(imported) = &result {
            if let Some(document_id) = imported["document"]["document_id"].as_str() {
                super::task_bridge::local_event(&app, "document.imported", json!({"document_id":document_id}));
            }
        }
        result
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

#[tauri::command]
pub(crate) fn discard_document_import(drafts: State<'_, ImportDrafts>, preview_id: u64) -> Result<(), String> {
    let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
    if state.busy {
        return Err(BUSY.into());
    }
    if state.preview.as_ref().is_some_and(|item| item.id == preview_id) {
        state.preview = None;
    }
    Ok(())
}
