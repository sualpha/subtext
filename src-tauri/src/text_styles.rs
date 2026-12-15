use crate::python::bundles::TEXT_STYLES_ENGINE;
use crate::python::call_python;
use crate::storage::{library_path, open_readonly_db};
use rusqlite::params;
use serde_json::{json, Value};
use std::path::Path;
use tauri::AppHandle;

const TEXT_STYLES_PARSER_VERSION: i64 = 1;

fn read_page_styles_fast(
    library_path: &Path,
    document_id: &str,
    start_offset: i64,
    end_offset: i64,
) -> Option<Value> {
    let conn = open_readonly_db(library_path).ok()?;
    let snap: String = conn
        .query_row(
            "SELECT text_hash FROM source_documents WHERE document_id = ?",
            params![document_id],
            |row| row.get(0),
        )
        .ok()?;

    let (indexed_hash, parser_ver): (String, i64) = conn
        .query_row(
            "SELECT snapshot_hash, parser_version FROM document_style_index_state WHERE document_id = ?",
            params![document_id],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )
        .ok()?;

    if indexed_hash != snap || parser_ver != TEXT_STYLES_PARSER_VERSION {
        return None;
    }

    let mut blocks = Vec::new();
    {
        let mut stmt = conn
            .prepare(
                "SELECT start_offset, end_offset, kind, level, align,
                        container_kind, container_group, scene_break_before
                 FROM document_style_blocks
                 WHERE document_id = ? AND snapshot_hash = ?
                   AND end_offset > ? AND start_offset < ?
                 ORDER BY start_offset ASC",
            )
            .ok()?;
        let rows = stmt
            .query_map(params![document_id, snap, start_offset, end_offset], |row| {
                Ok(json!({
                    "start_offset": row.get::<_, i64>(0)?,
                    "end_offset": row.get::<_, i64>(1)?,
                    "kind": row.get::<_, String>(2)?,
                    "level": row.get::<_, i64>(3)?,
                    "align": row.get::<_, String>(4)?,
                    "container_kind": row.get::<_, String>(5)?,
                    "container_group": row.get::<_, i64>(6)?,
                    "scene_break_before": row.get::<_, i64>(7)?,
                }))
            })
            .ok()?;
        for item in rows.flatten() {
            blocks.push(item);
        }
    }

    let mut inlines = Vec::new();
    {
        let mut stmt = conn
            .prepare(
                "SELECT start_offset, end_offset, styles
                 FROM document_style_inlines
                 WHERE document_id = ? AND snapshot_hash = ?
                   AND end_offset > ? AND start_offset < ?
                 ORDER BY start_offset ASC",
            )
            .ok()?;
        let rows = stmt
            .query_map(params![document_id, snap, start_offset, end_offset], |row| {
                Ok(json!({
                    "start_offset": row.get::<_, i64>(0)?,
                    "end_offset": row.get::<_, i64>(1)?,
                    "styles": row.get::<_, String>(2)?,
                }))
            })
            .ok()?;
        for item in rows.flatten() {
            inlines.push(item);
        }
    }

    Some(json!({
        "document_id": document_id,
        "snapshot_hash": snap,
        "blocks": blocks,
        "inlines": inlines,
    }))
}

#[tauri::command]
pub async fn ensure_and_list_page_styles(
    app: AppHandle,
    document_id: String,
    start_offset: i64,
    end_offset: i64,
    force_rebuild: Option<bool>,
) -> Result<Value, String> {
    let force = force_rebuild.unwrap_or(false);
    if !force {
        let lib_path = library_path(&app)?;
        let doc_clone = document_id.clone();
        let fast = tauri::async_runtime::spawn_blocking(move || {
            read_page_styles_fast(&lib_path, &doc_clone, start_offset, end_offset)
        })
        .await
        .ok()
        .flatten();
        if let Some(hit) = fast {
            return Ok(hit);
        }
    }

    call_python(
        app,
        TEXT_STYLES_ENGINE,
        json!({
            "command": "list_page_styles",
            "document_id": document_id,
            "start_offset": start_offset,
            "end_offset": end_offset,
            "force_rebuild": force,
        }),
    )
    .await
}
