use std::sync::Mutex;

use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State};
use tauri_plugin_dialog::DialogExt;

use crate::{call_python, run_python, PROCESS_ERROR};

const BACKUP_ENGINE: &str = concat!(
    include_str!("../../backend/core/agent_task_schema.py"), "\n",
    include_str!("../../backend/core/workspace_backup.py"),
);
const BUSY: &str = "备份或恢复任务正在进行，请稍候。";
const PREVIEW_INVALID: &str = "恢复预览已失效，请重新选择备份文件。";

struct RestorePreview {
    id: u64,
    path: String,
    archive_sha256: String,
}

#[derive(Default)]
struct BackupState {
    next_id: u64,
    preview: Option<RestorePreview>,
    busy: bool,
}

#[derive(Default)]
pub(crate) struct BackupDrafts(Mutex<BackupState>);

#[tauri::command]
pub async fn workspace_backup_status(app: AppHandle) -> Result<Value, String> {
    call_python(app, BACKUP_ENGINE, json!({ "command": "status" })).await
}

#[tauri::command]
pub async fn create_workspace_backup(app: AppHandle) -> Result<Option<Value>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let drafts = app.state::<BackupDrafts>();
        {
            let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
            if state.busy {
                return Err(BUSY.into());
            }
            state.busy = true;
        }
        let outcome = (|| -> Result<Option<Value>, String> {
            let Some(destination) = app
                .dialog()
                .file()
                .set_title("导出 Subtext 研究空间备份")
                .set_file_name("Subtext-研究空间备份.zip")
                .add_filter("Subtext 备份包", &["zip"])
                .blocking_save_file()
            else {
                return Ok(None);
            };
            let path = destination.into_path().map_err(|_| "无法打开所选导出位置。")?;
            let path = path.to_str().ok_or("备份路径包含不支持的字符。")?;
            run_python(&app, BACKUP_ENGINE, json!({ "command": "create", "path": path })).map(Some)
        })();
        if let Ok(mut state) = drafts.0.lock() {
            state.busy = false;
        }
        outcome
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

#[tauri::command]
pub async fn inspect_workspace_backup(app: AppHandle) -> Result<Option<Value>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let drafts = app.state::<BackupDrafts>();
        {
            let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
            if state.busy {
                return Err(BUSY.into());
            }
            state.busy = true;
        }
        let inspected = (|| -> Result<Option<(String, Value)>, String> {
            let Some(file) = app
                .dialog()
                .file()
                .set_title("选择要检查的 Subtext 备份包")
                .add_filter("Subtext 备份包", &["zip"])
                .blocking_pick_file()
            else {
                return Ok(None);
            };
            let path = file.into_path().map_err(|_| "无法打开所选备份文件。")?;
            let path = path.to_str().ok_or("备份路径包含不支持的字符。")?;
            let info = run_python(&app, BACKUP_ENGINE, json!({ "command": "inspect", "path": path }))?;
            Ok(Some((path.to_owned(), info)))
        })();
        let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
        state.busy = false;
        let Some((path, mut preview)) = inspected? else {
            return Ok(None);
        };
        let fields = preview.as_object_mut().ok_or(PROCESS_ERROR)?;
        let archive_sha256 = fields
            .get("archive_sha256")
            .and_then(|v| v.as_str().map(str::to_owned))
            .ok_or(PROCESS_ERROR)?;
        state.next_id += 1;
        let id = state.next_id;
        state.preview = Some(RestorePreview {
            id,
            path,
            archive_sha256,
        });
        fields.insert("preview_id".into(), json!(id));
        Ok(Some(preview))
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

#[tauri::command]
pub async fn confirm_workspace_restore(app: AppHandle, preview_id: u64) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let drafts = app.state::<BackupDrafts>();
        let request = {
            let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
            if state.busy {
                return Err(BUSY.into());
            }
            let preview = state
                .preview
                .as_ref()
                .filter(|item| item.id == preview_id)
                .ok_or(PREVIEW_INVALID)?;
            let req = json!({
                "command": "restore",
                "path": preview.path,
                "archive_sha256": preview.archive_sha256,
            });
            state.busy = true;
            req
        };
        let result = super::semantic::restore_without_index_writes(&app, || {
            super::task_bridge::restore_without_tasks(&app, || run_python(&app, BACKUP_ENGINE, request))
        });
        let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
        state.busy = false;
        if result.is_ok() {
            state.preview = None;
        }
        result
    })
    .await
    .map_err(|_| PROCESS_ERROR)?
}

#[tauri::command]
pub fn discard_workspace_restore(drafts: State<'_, BackupDrafts>, preview_id: u64) -> Result<(), String> {
    let mut state = drafts.0.lock().map_err(|_| PROCESS_ERROR)?;
    if state.busy {
        return Err(BUSY.into());
    }
    if state.preview.as_ref().is_some_and(|item| item.id == preview_id) {
        state.preview = None;
    }
    Ok(())
}
