//! Isolated Python runtime shared by desktop commands and the task router.
use crate::{local_embed, storage::library_path, workbuddy};
use serde_json::Value;
use std::{
    ffi::OsString,
    io::Write,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
};
use tauri::{AppHandle, Manager};

pub(crate) mod bundles {
    pub(crate) const ROUTER: &str = "router";
    pub(crate) const BACKUP_ENGINE: &str = "backup";
    pub(crate) const BROKER: &str = "broker";
    pub(crate) const SETTINGS_ENGINE: &str = "settings";
    pub(crate) const CORPUS_ENGINE: &str = "corpus";
    pub(crate) const BOOK_COVERS_ENGINE: &str = "book_covers";
    pub(crate) const EPUB_MEDIA_ENGINE: &str = "epub_media";
    pub(crate) const TEXT_STYLES_ENGINE: &str = "text_styles";
    pub(crate) const REFERENCE_LINKS_ENGINE: &str = "reference_links";
    pub(crate) const CHAPTER_GUIDE_ENGINE: &str = "chapter_guide";
    pub(crate) const READING: &str = "reading";
    pub(crate) const BOOK_SOURCES_ENGINE: &str = "book_sources";
    pub(crate) const SEMANTIC_ENGINE: &str = "semantic";
    pub(crate) const QUICK_LOOKUP_ENGINE: &str = "quick_lookup";
    pub(crate) const PASSAGE_ENGINE: &str = "passage";
    pub(crate) const SAVED_STUDIES: &str = "saved_studies";
    pub(crate) const TOPIC_MAPS_ENGINE: &str = "topic_maps";
    pub(crate) const WIKI_ENGINE: &str = "wiki";
    pub(crate) const RESEARCH_ENGINE: &str = "research";
    pub(crate) const GLOBAL_ENGINE: &str = "global_research";
}

pub(crate) const PROCESS_ERROR: &str = "本地文本引擎未完成请求，请重试。";

mod protocol;
pub(crate) use protocol::{read_progress, BlankLines, EngineReply};

fn bundled_python_candidates(resource_dir: &Path) -> [PathBuf; 2] {
    #[cfg(windows)]
    {
        [
            resource_dir.join("python").join("python.exe"),
            resource_dir.join("python").join("bin").join("python.exe"),
        ]
    }
    #[cfg(not(windows))]
    {
        [
            resource_dir.join("python").join("bin").join("python3"),
            resource_dir.join("python").join("python3"),
        ]
    }
}

pub(crate) fn resolve_python_executable(
    env_override: Option<OsString>,
    resource_dir: Option<&Path>,
) -> OsString {
    if let Some(custom) = env_override {
        if !custom.is_empty() {
            return custom;
        }
    }
    if let Some(res_dir) = resource_dir {
        for candidate in bundled_python_candidates(res_dir) {
            if candidate.is_file() {
                return candidate.into_os_string();
            }
        }
    }
    if cfg!(windows) {
        OsString::from("python")
    } else {
        OsString::from("python3")
    }
}

pub(crate) fn resolve_backend_cli(resource_dir: Option<&Path>) -> Result<PathBuf, String> {
    let cli = if cfg!(debug_assertions) {
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../backend/cli.py")
    } else {
        resource_dir.ok_or(PROCESS_ERROR)?.join("backend").join("cli.py")
    };
    cli.is_file()
        .then_some(cli)
        .ok_or_else(|| "找不到 Subtext Python 后端入口。".into())
}

pub(crate) fn spawn_python(app: &AppHandle, engine: &str) -> Result<Child, String> {
    let endpoint = app.state::<workbuddy::WorkBuddyBroker>().endpoint();
    spawn_python_with_endpoint(app, engine, endpoint.as_ref())
}

pub(crate) fn spawn_python_with_endpoint(
    app: &AppHandle,
    engine: &str,
    endpoint: Option<&workbuddy::Endpoint>,
) -> Result<Child, String> {
    let resource_dir = app.path().resource_dir().ok();
    let executable =
        resolve_python_executable(std::env::var_os("SUBTEXT_PYTHON"), resource_dir.as_deref());
    let embed_endpoint = app.state::<local_embed::LocalEmbedBroker>().endpoint();
    spawn_python_process(
        executable,
        &resolve_backend_cli(resource_dir.as_deref())?,
        engine,
        &library_path(app)?,
        endpoint,
        embed_endpoint.as_ref(),
    )
}

fn spawn_python_process(
    executable: OsString,
    cli: &Path,
    engine: &str,
    library: &Path,
    endpoint: Option<&workbuddy::Endpoint>,
    embed_endpoint: Option<&local_embed::EmbedEndpoint>,
) -> Result<Child, String> {
    let mut command = Command::new(executable);
    command
        .args(["-I", "-X", "utf8"])
        .arg(cli)
        .arg(engine)
        .arg(library)
        .env_remove("SUBTEXT_WORKBUDDY_SOCKET")
        .env_remove("SUBTEXT_WORKBUDDY_SESSION_TOKEN")
        .env_remove("SUBTEXT_LOCAL_EMBED_URL")
        .env_remove("SUBTEXT_LOCAL_EMBED_TOKEN")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());

    if let Some(endpoint) = endpoint {
        command
            .env("SUBTEXT_WORKBUDDY_SOCKET", &endpoint.socket_path)
            .env("SUBTEXT_WORKBUDDY_SESSION_TOKEN", &endpoint.token);
    }
    if let Some(embed) = embed_endpoint {
        command
            .env("SUBTEXT_LOCAL_EMBED_URL", &embed.url)
            .env("SUBTEXT_LOCAL_EMBED_TOKEN", &embed.token);
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    command
        .spawn()
        .map_err(|_| "无法启动 Python 文本引擎，请检查内置运行时或 SUBTEXT_PYTHON 配置。".into())
}

pub(crate) fn run_python(app: &AppHandle, engine: &str, request: Value) -> Result<Value, String> {
    let bytes = serde_json::to_vec(&request).map_err(|_| PROCESS_ERROR)?;
    let mut child = spawn_python(app, engine)?;
    let write_result = child
        .stdin
        .take()
        .ok_or(PROCESS_ERROR)
        .and_then(|mut stdin| stdin.write_all(&bytes).map_err(|_| PROCESS_ERROR));
    let result = finish_python(child);
    write_result?;
    result
}

fn finish_python(child: Child) -> Result<Value, String> {
    let output = child.wait_with_output().map_err(|_| PROCESS_ERROR)?;
    if !output.status.success() {
        return Err(PROCESS_ERROR.into());
    }
    EngineReply::decode(&output.stdout)
}

pub(crate) async fn call_python(
    app: AppHandle,
    engine: &'static str,
    request: Value,
) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || run_python(&app, engine, request))
        .await
        .map_err(|_| PROCESS_ERROR)?
}

#[cfg(test)]
mod tests {
    use super::{
        bundled_python_candidates, finish_python, resolve_python_executable, spawn_python_process,
    };
    use serde_json::json;
    use std::{
        ffi::OsString,
        fs,
        io::Write,
        path::Path,
        time::{SystemTime, UNIX_EPOCH},
    };

    #[test]
    fn isolated_cli_reads_utf8_request_from_disk() {
        let root = std::env::temp_dir().join(format!("subtext-py-cli-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        let db = root.join("雪夜 文献.sqlite3");
        let cli = Path::new(env!("CARGO_MANIFEST_DIR")).join("../backend/cli.py");
        let executable = resolve_python_executable(std::env::var_os("SUBTEXT_PYTHON"), None);
        let request = json!({"command": "list_sources", "title": "𠮷字和雪"});
        let mut child = spawn_python_process(executable, &cli, "book_sources", &db, None, None).unwrap();
        child.stdin.take().unwrap().write_all(&serde_json::to_vec(&request).unwrap()).unwrap();
        let result = finish_python(child);
        let _ = fs::remove_dir_all(&root);
        assert!(result.unwrap().is_array());
    }

    #[test]
    fn python_resolution_prioritizes_env_then_bundled_then_system() {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let temp_root = std::env::temp_dir().join(format!("subtext-py-res-{stamp}"));
        let bundled = bundled_python_candidates(&temp_root)[0].clone();
        fs::create_dir_all(bundled.parent().unwrap()).unwrap();
        fs::write(&bundled, b"stub").unwrap();

        // 1. Explicit SUBTEXT_PYTHON always wins.
        let env_win =
            resolve_python_executable(Some(OsString::from("/custom/python3")), Some(&temp_root));
        assert_eq!(env_win, OsString::from("/custom/python3"));

        // 2. Bundled runtime inside resource_dir wins when env is absent or empty.
        let bundled_win = resolve_python_executable(Some(OsString::new()), Some(&temp_root));
        assert_eq!(bundled_win, bundled.clone().into_os_string());

        // 3. Fallback to system interpreter when neither env nor bundled file exists.
        let _ = fs::remove_dir_all(&temp_root);
        let fallback = resolve_python_executable(None, Some(&temp_root));
        let expected = if cfg!(windows) { "python" } else { "python3" };
        assert_eq!(fallback, OsString::from(expected));
    }
}
