use crate::exports::export_markdown;
use crate::python::bundles::READING;
use crate::python::call_python;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Manager};

#[derive(Default)]
pub(crate) struct PositionWrites(tokio::sync::Mutex<()>);

#[derive(Deserialize, Serialize)]
pub(crate) struct ReadingPreferences {
    font_size: String,
    line_spacing: String,
    theme: String,
    #[serde(default = "default_font_family")]
    font_family: String,
    #[serde(default)]
    custom_font_name: String,
    #[serde(default = "default_page_width")]
    page_width: String,
    #[serde(default = "default_reading_mode")]
    reading_mode: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    font_size_px: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    line_height: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    paragraph_spacing: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    letter_spacing: Option<f64>,
}

#[tauri::command]
pub(crate) fn toggle_window_fullscreen(window: tauri::WebviewWindow) -> Result<bool, String> {
    let next = !window.is_fullscreen().map_err(|e| e.to_string())?;
    window.set_fullscreen(next).map_err(|e| e.to_string())?;
    Ok(next)
}

#[tauri::command]
pub(crate) fn is_window_fullscreen(window: tauri::WebviewWindow) -> Result<bool, String> {
    window.is_fullscreen().map_err(|e| e.to_string())
}

fn default_font_family() -> String {
    "songti".to_string()
}

fn default_page_width() -> String {
    "standard".to_string()
}

fn default_reading_mode() -> String {
    "scroll".to_string()
}

#[tauri::command]
pub(crate) async fn load_reading_preferences(app: AppHandle) -> Result<Value, String> {
    call_python(app, READING, json!({"command": "load_preferences"})).await
}

#[tauri::command]
pub(crate) async fn save_reading_preferences(
    app: AppHandle,
    preferences: ReadingPreferences,
) -> Result<Value, String> {
    call_python(
        app,
        READING,
        json!({"command": "save_preferences", "preferences": preferences}),
    )
    .await
}

#[tauri::command]
pub(crate) async fn load_reading_position(
    app: AppHandle,
    document_id: String,
) -> Result<Value, String> {
    call_python(app, READING, json!({"command": "load_position", "document_id": document_id})).await
}

#[tauri::command]
pub(crate) async fn save_reading_position(
    app: AppHandle,
    document_id: String,
    page_start: u32,
    offset: u32,
) -> Result<Value, String> {
    let writes = app.state::<PositionWrites>();
    let _write = writes.0.lock().await;
    store_position(app.clone(), document_id, page_start, offset, "desktop").await
}

pub(crate) async fn sync_reading_position(
    app: AppHandle, document_id: String, page_start: u32, offset: u32, expected: Value,
) -> Result<Value, String> {
    let writes = app.state::<PositionWrites>();
    let _write = writes.0.lock().await;
    let current = load_reading_position(app.clone(), document_id.clone()).await?;
    let position = json!({ "page_start": page_start, "offset": offset });
    if current != expected && current != position {
        return Ok(json!({ "conflict": true, "position": current }));
    }
    if current != position {
        store_position(app.clone(), document_id, page_start, offset, "companion").await?;
    }
    Ok(json!({ "conflict": false, "position": position }))
}

async fn store_position(
    app: AppHandle,
    document_id: String,
    page_start: u32,
    offset: u32,
    source: &'static str,
) -> Result<Value, String> {
    let result = call_python(
        app.clone(),
        READING,
        json!({
            "command": "save_position", "document_id": document_id,
            "page_start": page_start, "offset": offset
        }),
    )
    .await?;
    crate::companion_gateway::emit_all(&app, "companion-reading-position", json!({
        "document_id": document_id,
        "position": { "page_start": page_start, "offset": offset },
        "source": source,
    }));
    Ok(result)
}

#[tauri::command]
pub(crate) async fn list_reading_bookmarks(
    app: AppHandle,
    document_id: String,
) -> Result<Value, String> {
    call_python(app, READING, json!({"command": "list_bookmarks", "document_id": document_id})).await
}

#[tauri::command]
pub(crate) async fn set_reading_bookmark(
    app: AppHandle,
    document_id: String,
    offset: u32,
    present: bool,
) -> Result<Value, String> {
    let command = if present { "add_bookmark" } else { "remove_bookmark" };
    let stored = call_python(
        app.clone(),
        READING,
        json!({"command": command, "document_id": document_id, "offset": offset}),
    )
    .await?;
    crate::companion_gateway::emit_all(&app, "companion-bookmarks-changed", document_id);
    Ok(stored)
}

#[derive(Deserialize)]
pub(crate) struct AnnotationRange {
    start_offset: u32,
    end_offset: u32,
}

#[tauri::command]
pub(crate) async fn list_reading_annotations(
    app: AppHandle,
    document_id: String,
) -> Result<Value, String> {
    call_python(app, READING, json!({"command": "list_annotations", "document_id": document_id})).await
}

#[tauri::command]
pub(crate) async fn save_reading_annotation(
    app: AppHandle,
    document_id: String,
    range: AnnotationRange,
    quote: String,
    body: String,
    color: Option<String>,
) -> Result<Value, String> {
    let stored = call_python(
        app.clone(),
        READING,
        json!({
            "command": "save_annotation",
            "document_id": document_id,
            "start_offset": range.start_offset,
            "end_offset": range.end_offset,
            "quote": quote,
            "body": body,
            "color": color.unwrap_or_else(|| "jade".to_string()),
        }),
    )
    .await?;
    crate::companion_gateway::emit_all(&app, "companion-annotations-changed", document_id);
    Ok(stored)
}

#[tauri::command]
pub(crate) async fn remove_reading_annotation(
    app: AppHandle,
    document_id: String,
    range: AnnotationRange,
) -> Result<Value, String> {
    let stored = call_python(
        app.clone(),
        READING,
        json!({
            "command": "remove_annotation", "document_id": document_id,
            "start_offset": range.start_offset, "end_offset": range.end_offset
        }),
    )
    .await?;
    crate::companion_gateway::emit_all(&app, "companion-annotations-changed", document_id);
    Ok(stored)
}

#[tauri::command]
pub(crate) async fn export_reading_annotations(
    app: AppHandle,
    document_id: String,
    include_quotes: bool,
) -> Result<Option<Value>, String> {
    export_markdown(
        app,
        "导出当前版本的批注",
        "批注",
        &document_id,
        READING,
        json!({
            "command": "export_annotations",
            "document_id": document_id,
            "include_quotes": include_quotes,
        }),
    )
    .await
}
