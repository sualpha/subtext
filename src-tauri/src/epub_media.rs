use rusqlite::{params, Connection, OpenFlags};
use serde_json::{json, Value};
use std::path::Path;
use tauri::AppHandle;

const EPUB_MEDIA_PARSER_VERSION: i64 = 1;

const EPUB_MEDIA_ENGINE: &str = concat!(
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    "_SUBTEXT_CORPUS_LIBRARY_ONLY = True\n",
    include_str!("../../backend/library/corpus.py"),
    "\n",
    include_str!("../../backend/library/epub_media.py"),
);

fn open_readonly_db(path: &Path) -> Result<Connection, rusqlite::Error> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    let _ = conn.busy_timeout(std::time::Duration::from_millis(2000));
    Ok(conn)
}

fn map_media_row(row: &rusqlite::Row<'_>) -> Result<Value, rusqlite::Error> {
    Ok(json!({
        "media_id": row.get::<_, String>(0)?,
        "ordinal": row.get::<_, i64>(1)?,
        "anchor_offset": row.get::<_, i64>(2)?,
        "chapter_title": row.get::<_, String>(3)?,
        "media_type": row.get::<_, String>(4)?,
        "byte_size": row.get::<_, i64>(5)?,
        "width": row.get::<_, Option<i64>>(6)?,
        "height": row.get::<_, Option<i64>>(7)?,
        "alt_text": row.get::<_, String>(8)?,
        "caption_text": row.get::<_, String>(9)?,
    }))
}

fn read_epub_media_fast(
    library_path: &Path,
    document_id: &str,
    start_offset: i64,
    end_offset: i64,
    include_all: bool,
) -> Option<Value> {
    let conn = open_readonly_db(library_path).ok()?;
    let (filename, snap, char_count): (String, String, i64) = conn
        .query_row(
            "SELECT filename, text_hash, char_count FROM source_documents WHERE document_id = ?",
            params![document_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .ok()?;

    // 非 EPUB 作品 0.2ms 直接返回空结果，无需启动 Python 子进程
    if !filename.to_ascii_lowercase().ends_with(".epub") {
        let mut resp = json!({
            "document_id": document_id,
            "snapshot_hash": snap,
            "total_media": 0,
            "page_media": [],
        });
        if include_all {
            resp["all_media"] = json!([]);
        }
        return Some(resp);
    }

    let (indexed_hash, parser_ver, total_media): (String, i64, i64) = conn
        .query_row(
            "SELECT snapshot_hash, parser_version, media_count FROM document_media_index_state WHERE document_id = ?",
            params![document_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .ok()?;

    if indexed_hash != snap || parser_ver != EPUB_MEDIA_PARSER_VERSION {
        return None;
    }

    let is_last_page = end_offset >= char_count;
    let page_sql = if is_last_page {
        "SELECT media_id, ordinal, anchor_offset, chapter_title, media_type, byte_size,
                width, height, alt_text, caption_text
         FROM document_media_anchors
         WHERE document_id = ? AND snapshot_hash = ? AND is_decorative = 0
           AND anchor_offset >= ? AND anchor_offset <= ?
         ORDER BY anchor_offset ASC, ordinal ASC"
    } else {
        "SELECT media_id, ordinal, anchor_offset, chapter_title, media_type, byte_size,
                width, height, alt_text, caption_text
         FROM document_media_anchors
         WHERE document_id = ? AND snapshot_hash = ? AND is_decorative = 0
           AND anchor_offset >= ? AND anchor_offset < ?
         ORDER BY anchor_offset ASC, ordinal ASC"
    };

    let mut page_media = Vec::new();
    {
        let mut stmt = conn.prepare(page_sql).ok()?;
        let rows = stmt
            .query_map(params![document_id, snap, start_offset, end_offset], map_media_row)
            .ok()?;
        for item in rows.flatten() {
            page_media.push(item);
        }
    }

    let mut resp = json!({
        "document_id": document_id,
        "snapshot_hash": snap,
        "total_media": total_media,
        "page_media": page_media,
    });

    if include_all {
        let mut all_media = Vec::new();
        let mut stmt = conn
            .prepare(
                "SELECT media_id, ordinal, anchor_offset, chapter_title, media_type, byte_size,
                        width, height, alt_text, caption_text
                 FROM document_media_anchors
                 WHERE document_id = ? AND snapshot_hash = ? AND is_decorative = 0
                 ORDER BY ordinal ASC",
            )
            .ok()?;
        let rows = stmt
            .query_map(params![document_id, snap], map_media_row)
            .ok()?;
        for item in rows.flatten() {
            all_media.push(item);
        }
        resp["all_media"] = Value::Array(all_media);
    }

    Some(resp)
}

#[tauri::command]
pub(crate) async fn ensure_and_list_epub_media(
    app: AppHandle,
    document_id: String,
    start_offset: i64,
    end_offset: i64,
    include_all: Option<bool>,
    force_rebuild: Option<bool>,
) -> Result<Value, String> {
    let want_all = include_all.unwrap_or(false);
    let force = force_rebuild.unwrap_or(false);
    if !force {
        let lib_path = super::library_path(&app)?;
        let doc_clone = document_id.clone();
        let fast = tauri::async_runtime::spawn_blocking(move || {
            read_epub_media_fast(&lib_path, &doc_clone, start_offset, end_offset, want_all)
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
        EPUB_MEDIA_ENGINE,
        json!({
            "command": "list_epub_media",
            "document_id": document_id,
            "start_offset": start_offset,
            "end_offset": end_offset,
            "include_all": want_all,
            "force_rebuild": force,
        }),
    )
    .await
}

#[tauri::command]
pub(crate) async fn read_epub_media_batch(
    app: AppHandle,
    document_id: String,
    media_ids: Vec<String>,
) -> Result<Value, String> {
    if media_ids.is_empty() {
        return Ok(json!({ "items": {} }));
    }
    super::call_python(
        app,
        EPUB_MEDIA_ENGINE,
        json!({
            "command": "read_epub_media_batch",
            "document_id": document_id,
            "media_ids": media_ids,
        }),
    )
    .await
}
