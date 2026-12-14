use rusqlite::{Connection, OpenFlags};
use std::path::{Path, PathBuf};
use tauri::{AppHandle, Manager};

pub(crate) fn library_path(app: &AppHandle) -> Result<PathBuf, String> {
    #[cfg(debug_assertions)]
    if let Some(dir) = std::env::var_os("SUBTEXT_DATA_DIR") {
        return Ok(PathBuf::from(dir).join("library.sqlite3"));
    }
    app.path()
        .app_local_data_dir()
        .map(|dir| dir.join("library.sqlite3"))
        .map_err(|_| "无法定位本地书库目录。".into())
}

pub(crate) fn open_readonly_db(path: &Path) -> Result<Connection, rusqlite::Error> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    let _ = conn.busy_timeout(std::time::Duration::from_millis(2000));
    Ok(conn)
}
