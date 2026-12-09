use base64::Engine;
use rusqlite::{params, Connection, OpenFlags};
use serde_json::{json, Map, Value};
use std::path::Path;
use tauri::AppHandle;
use tauri_plugin_dialog::DialogExt;

const BOOK_COVERS_ENGINE: &str = concat!(
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    "_SUBTEXT_CORPUS_LIBRARY_ONLY = True\n",
    include_str!("../../backend/library/corpus.py"),
    "\n",
    include_str!("../../backend/library/book_covers.py"),
);

fn open_readonly_db(path: &Path) -> Result<Connection, rusqlite::Error> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    let _ = conn.busy_timeout(std::time::Duration::from_millis(2000));
    Ok(conn)
}

/// 尝试在 Rust 侧直接读取全部已缓存封面和阅读进度（< 2ms）；若有未提封的 EPUB 则返回 None 回退 Python 批量提取一次。
fn load_book_covers_fast(library_path: &Path, document_ids: &[String]) -> Option<Value> {
    if document_ids.is_empty() {
        return Some(json!({ "covers": {}, "progress": {} }));
    }
    let conn = open_readonly_db(library_path).ok()?;
    let has_cover_table: bool = conn
        .query_row(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'document_covers'",
            [],
            |_| Ok(true),
        )
        .unwrap_or(false);

    let mut covers = Map::new();
    let mut progress = Map::new();
    let mut needs_extract = false;

    let mut doc_stmt = conn
        .prepare("SELECT filename, text_hash FROM source_documents WHERE document_id = ?")
        .ok()?;
    let mut cov_stmt = if has_cover_table {
        conn.prepare(
            "SELECT snapshot_hash, source_kind, media_type, image_bytes, width, height
             FROM document_covers WHERE document_id = ?",
        )
        .ok()
    } else {
        None
    };

    let has_pos_table: bool = conn
        .query_row(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'reading_positions'",
            [],
            |_| Ok(true),
        )
        .unwrap_or(false);
    let mut pos_stmt = if has_pos_table {
        conn.prepare("SELECT snapshot_hash, offset FROM reading_positions WHERE document_id = ?")
            .ok()
    } else {
        None
    };

    for doc_id in document_ids {
        let Ok((filename, snap)) = doc_stmt.query_row(params![doc_id], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
        }) else {
            continue;
        };

        if let Some(ref mut ps) = pos_stmt {
            if let Ok((p_snap, offset)) = ps.query_row(params![doc_id], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
            }) {
                if p_snap == snap {
                    progress.insert(doc_id.clone(), json!(offset));
                }
            }
        }

        let cached = cov_stmt.as_mut().and_then(|stmt| {
            stmt.query_row(params![doc_id], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, Option<Vec<u8>>>(3)?,
                    r.get::<_, Option<i64>>(4)?,
                    r.get::<_, Option<i64>>(5)?,
                ))
            })
            .ok()
        });

        match cached {
            Some((c_snap, kind, mtype, bytes_opt, w, h))
                if kind == "custom" || kind == "book_source" || c_snap == snap =>
            {
                let b64 = bytes_opt
                    .filter(|b| !b.is_empty())
                    .map(|b| base64::engine::general_purpose::STANDARD.encode(b));
                covers.insert(
                    doc_id.clone(),
                    json!({
                        "source_kind": kind,
                        "media_type": mtype,
                        "data_base64": b64,
                        "width": w,
                        "height": h,
                    }),
                );
            }
            _ => {
                if filename.to_ascii_lowercase().ends_with(".epub") {
                    needs_extract = true;
                    break;
                }
                covers.insert(
                    doc_id.clone(),
                    json!({
                        "source_kind": "none",
                        "media_type": "",
                        "data_base64": Value::Null,
                        "width": Value::Null,
                        "height": Value::Null,
                    }),
                );
            }
        }
    }

    if needs_extract {
        return None;
    }

    Some(json!({
        "covers": Value::Object(covers),
        "progress": Value::Object(progress),
    }))
}

#[tauri::command]
pub(crate) async fn load_book_covers(
    app: AppHandle,
    document_ids: Vec<String>,
) -> Result<Value, String> {
    if document_ids.is_empty() {
        return Ok(json!({ "covers": {}, "progress": {} }));
    }
    let lib_path = super::library_path(&app)?;
    let ids_clone = document_ids.clone();
    let fast = tauri::async_runtime::spawn_blocking(move || {
        load_book_covers_fast(&lib_path, &ids_clone)
    })
    .await
    .ok()
    .flatten();
    if let Some(hit) = fast {
        return Ok(hit);
    }

    super::call_python(
        app,
        BOOK_COVERS_ENGINE,
        json!({
            "command": "ensure_covers",
            "document_ids": document_ids,
        }),
    )
    .await
}

#[tauri::command]
pub(crate) async fn pick_and_set_book_cover(
    app: AppHandle,
    document_id: String,
) -> Result<Option<Value>, String> {
    let app_clone = app.clone();
    let picked = tauri::async_runtime::spawn_blocking(move || {
        app_clone
            .dialog()
            .file()
            .set_title("选择作品封面图片")
            .add_filter("图片文件（JPG / PNG / WebP / GIF）", &["jpg", "jpeg", "png", "webp", "gif"])
            .blocking_pick_file()
    })
    .await
    .map_err(|_| "无法打开图片选择对话框。".to_string())?;

    let Some(file) = picked else {
        return Ok(None);
    };
    let path = file.into_path().map_err(|_| "无法读取所选封面文件。".to_string())?;
    let path_str = path.to_str().ok_or("封面路径包含不支持的字符。")?.to_owned();

    let result = super::call_python(
        app,
        BOOK_COVERS_ENGINE,
        json!({
            "command": "set_custom_cover",
            "document_id": document_id,
            "path": path_str,
        }),
    )
    .await?;
    Ok(Some(result))
}

#[tauri::command]
pub(crate) async fn reset_book_cover(
    app: AppHandle,
    document_id: String,
) -> Result<Value, String> {
    super::call_python(
        app,
        BOOK_COVERS_ENGINE,
        json!({
            "command": "reset_cover",
            "document_id": document_id,
        }),
    )
    .await
}
