use crate::{
    lexicon,
    python::{bundles::CORPUS_ENGINE, call_python},
    storage::library_path,
    task_bridge,
};
use serde_json::{json, Value};
use tauri::AppHandle;

async fn call_engine(app: AppHandle, request: Value) -> Result<Value, String> {
    call_python(app, CORPUS_ENGINE, request).await
}

#[tauri::command]
pub(crate) async fn list_documents(app: AppHandle) -> Result<Value, String> {
    call_engine(app, json!({"command": "list"})).await
}

#[tauri::command]
pub(crate) async fn read_document(
    app: AppHandle,
    document_id: String,
    start_offset: u32,
    include_catalog: bool,
) -> Result<Value, String> {
    if !include_catalog {
        if let Ok(lib_path) = library_path(&app) {
            let doc_clone = document_id.clone();
            let fast = tauri::async_runtime::spawn_blocking(move || {
                lexicon::read_document_page_fast(&lib_path, &doc_clone, start_offset)
            })
            .await
            .ok()
            .flatten();
            if let Some(hit) = fast {
                return Ok(hit);
            }
        }
    }
    call_engine(
        app,
        json!({
            "command": "read",
            "document_id": document_id,
            "start_offset": start_offset,
            "include_catalog": include_catalog
        }),
    )
    .await
}

#[tauri::command]
pub(crate) async fn search_document(
    app: AppHandle,
    document_id: String,
    query: String,
) -> Result<Value, String> {
    call_engine(
        app,
        json!({"command": "search", "document_id": document_id, "query": query}),
    )
    .await
}

#[tauri::command]
pub(crate) async fn rebuild_document_catalog(
    app: AppHandle,
    document_id: String,
    pattern: Option<String>,
) -> Result<Value, String> {
    call_engine(
        app,
        json!({"command": "rebuild_catalog", "document_id": document_id, "pattern": pattern}),
    )
    .await
}

#[tauri::command]
pub(crate) async fn set_book_genre(
    app: AppHandle,
    document_id: String,
    primary_genre: String,
) -> Result<Value, String> {
    call_engine(
        app,
        json!({
            "command": "set_genre",
            "document_id": document_id,
            "primary_genre": primary_genre,
        }),
    )
    .await
}

#[tauri::command]
pub(crate) async fn delete_document(app: AppHandle, document_id: String) -> Result<Value, String> {
    let deleted = call_engine(
        app.clone(),
        json!({"command": "delete", "document_id": document_id}),
    )
    .await?;
    task_bridge::local_event(&app, "document.deleted", json!({"document_id":document_id}));
    Ok(deleted)
}
