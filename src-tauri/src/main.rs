#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backup;
mod book_covers;
mod book_sources;
mod chapter_guide;
mod companion_gateway;
mod epub_media;
mod fonts;
mod global_research;
mod imports;
mod integrations;
mod lexicon;
mod local_embed;
mod passage;
mod quick_lookup;
mod reading;
mod research;
mod semantic;
mod task_bridge;
mod topic_maps;
mod wiki;
mod workbuddy;

use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    io::Write,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
};
use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::DialogExt;

const ENGINE: &str = concat!(
    include_str!("../../backend/library/book_profiler.py"),
    "\n",
    include_str!("../../backend/library/corpus.py"),
);
const ENGINE_BOOTSTRAP: &str = include_str!("../../backend/core/engine_bootstrap.py");
const PROCESS_ERROR: &str = "本地文本引擎未完成请求，请重试。";

#[derive(Deserialize)]
#[serde(tag = "status", rename_all = "lowercase")]
enum EngineReply {
    Success { data: Value },
    Failure { error: String },
}

fn library_path(app: &AppHandle) -> Result<PathBuf, String> {
    #[cfg(debug_assertions)]
    if let Some(dir) = std::env::var_os("SUBTEXT_DATA_DIR") {
        return Ok(PathBuf::from(dir).join("library.sqlite3"));
    }
    app.path()
        .app_local_data_dir()
        .map(|dir| dir.join("library.sqlite3"))
        .map_err(|_| "无法定位本地书库目录。".into())
}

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

fn resolve_python_executable(env_override: Option<OsString>, resource_dir: Option<&Path>) -> OsString {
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

fn spawn_python(app: &AppHandle, script: &str) -> Result<Child, String> {
    let endpoint = app.state::<workbuddy::WorkBuddyBroker>().endpoint();
    spawn_python_with_endpoint(app, script, endpoint.as_ref())
}

fn spawn_python_with_endpoint(
    app: &AppHandle,
    script: &str,
    endpoint: Option<&workbuddy::Endpoint>,
) -> Result<Child, String> {
    let resource_dir = app.path().resource_dir().ok();
    let executable =
        resolve_python_executable(std::env::var_os("SUBTEXT_PYTHON"), resource_dir.as_deref());
    let embed_endpoint = app.state::<local_embed::LocalEmbedBroker>().endpoint();
    spawn_python_process(
        executable,
        script,
        &library_path(app)?,
        endpoint,
        embed_endpoint.as_ref(),
    )
}

fn spawn_python_process(
    executable: OsString,
    script: &str,
    library: &Path,
    endpoint: Option<&workbuddy::Endpoint>,
    embed_endpoint: Option<&local_embed::EmbedEndpoint>,
) -> Result<Child, String> {
    let mut command = Command::new(executable);
    command
        .args(["-I", "-X", "utf8", "-c", ENGINE_BOOTSTRAP])
        .arg(library)
        .env_remove("SUBTEXT_WORKBUDDY_SOCKET")
        .env_remove("SUBTEXT_WORKBUDDY_SESSION_TOKEN")
        .env_remove("SUBTEXT_LOCAL_EMBED_URL")
        .env_remove("SUBTEXT_LOCAL_EMBED_TOKEN")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());

    if let Some(endpoint) = endpoint {
        command.env("SUBTEXT_WORKBUDDY_SOCKET", &endpoint.socket_path)
            .env("SUBTEXT_WORKBUDDY_SESSION_TOKEN", &endpoint.token);
    }
    if let Some(embed) = embed_endpoint {
        command.env("SUBTEXT_LOCAL_EMBED_URL", &embed.url)
            .env("SUBTEXT_LOCAL_EMBED_TOKEN", &embed.token);
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = command
        .spawn()
        .map_err(|_| "无法启动 Python 文本引擎，请检查内置运行时或 SUBTEXT_PYTHON 配置。")?;
    // Leave stdin open for the request and, for background jobs, cancellation by EOF.
    let initialized = child.stdin.as_mut().is_some_and(|stdin| {
        writeln!(stdin, "{}", script.len())
            .and_then(|()| stdin.write_all(script.as_bytes()))
            .is_ok()
    });
    if !initialized {
        let _ = child.kill();
        let _ = child.wait();
        return Err(PROCESS_ERROR.into());
    }
    Ok(child)
}

fn run_python(app: &AppHandle, script: &str, request: Value) -> Result<Value, String> {
    let bytes = serde_json::to_vec(&request).map_err(|_| PROCESS_ERROR)?;
    let mut child = spawn_python(app, script)?;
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
    match serde_json::from_slice::<EngineReply>(&output.stdout).map_err(|_| PROCESS_ERROR)? {
        EngineReply::Success { data } => Ok(data),
        EngineReply::Failure { error } => Err(error),
    }
}

async fn call_engine(app: AppHandle, request: Value) -> Result<Value, String> {
    call_python(app, ENGINE, request).await
}

async fn call_python(app: AppHandle, script: &'static str, request: Value) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || run_python(&app, script, request))
        .await
        .map_err(|_| PROCESS_ERROR)?
}

async fn export_markdown(
    app: AppHandle,
    title: &str,
    kind: &str,
    id: &str,
    script: &'static str,
    mut request: Value,
) -> Result<Option<Value>, String> {
    let title = title.to_owned();
    let short: String = id.chars().filter(char::is_ascii_hexdigit).take(8).collect();
    let filename = format!("Subtext-{kind}-{short}.md");
    tauri::async_runtime::spawn_blocking(move || {
        let Some(destination) = app
            .dialog()
            .file()
            .set_title(title)
            .set_file_name(filename)
            .add_filter("Markdown", &["md", "markdown"])
            .blocking_save_file()
        else {
            return Ok(None);
        };
        let path = destination.into_path().map_err(|_| "无法打开所选导出位置。")?;
        let path = path.to_str().ok_or("导出路径包含不支持的字符。")?;
        request["path"] = json!(path);
        run_python(&app, script, request).map(Some)
    })
    .await
    .map_err(|_| "Markdown 导出未完成，请重试。")?
}

#[tauri::command]
async fn list_documents(app: AppHandle) -> Result<Value, String> {
    call_engine(app, json!({"command": "list"})).await
}

#[tauri::command]
async fn read_document(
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
async fn search_document(app: AppHandle, document_id: String, query: String) -> Result<Value, String> {
    call_engine(
        app,
        json!({"command": "search", "document_id": document_id, "query": query}),
    )
    .await
}

#[tauri::command]
async fn rebuild_document_catalog(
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
async fn set_book_genre(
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
async fn delete_document(app: AppHandle, document_id: String) -> Result<Value, String> {
    let deleted = call_engine(
        app.clone(),
        json!({"command": "delete", "document_id": document_id}),
    ).await?;
    task_bridge::local_event(&app, "document.deleted", json!({"document_id":document_id}));
    Ok(deleted)
}

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            let _ = local_embed::start_broker(app.handle());
            task_bridge::resume_local_indexes(app.handle().clone());
            companion_gateway::restore_on_startup(app.handle().clone());
            Ok(())
        })
        .manage(task_bridge::TaskBridge::default())
        .manage(backup::BackupDrafts::default())
        .manage(book_sources::BookSyncJobs::default())
        .manage(chapter_guide::ChapterGuideJobs::default())
        .manage(companion_gateway::CompanionGateway::default())
        .manage(reading::PositionWrites::default())
        .manage(global_research::CrossWorkJobs::default())
        .manage(imports::ImportDrafts::default())
        .manage(lexicon::LexiconStore::default())
        .manage(local_embed::LocalEmbedBroker::default())
        .manage(passage::PassageJobs::default())
        .manage(quick_lookup::QuickLookupJobs::default())
        .manage(research::ResearchJobs::default())
        .manage(semantic::SemanticJobs::default())
        .manage(wiki::WikiCompileJobs::default())
        .manage(workbuddy::WorkBuddyBroker::default())
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            companion_gateway::companion_gateway_status,
            companion_gateway::configure_companion_gateway,
            companion_gateway::renew_companion_pairing,
            list_documents,
            imports::preview_document_import,
            imports::confirm_document_import,
            imports::discard_document_import,
            read_document,
            search_document,
            rebuild_document_catalog,
            set_book_genre,
            delete_document,
            reading::load_reading_preferences,
            reading::save_reading_preferences,
            reading::toggle_window_fullscreen,
            reading::is_window_fullscreen,
            fonts::list_system_fonts,
            reading::load_reading_position,
            reading::save_reading_position,
            reading::list_reading_bookmarks,
            reading::set_reading_bookmark,
            reading::list_reading_annotations,
            reading::save_reading_annotation,
            reading::remove_reading_annotation,
            reading::export_reading_annotations,
            chapter_guide::get_chapter_guide_state,
            chapter_guide::save_chapter_guide_settings,
            chapter_guide::start_chapter_guide_job,
            chapter_guide::cancel_chapter_guide_job,
            chapter_guide::cancel_book_chapter_guide,
            quick_lookup::ensure_and_list_page_references,
            epub_media::ensure_and_list_epub_media,
            epub_media::read_epub_media_batch,
            book_covers::load_book_covers,
            book_covers::pick_and_set_book_cover,
            book_covers::reset_book_cover,
            quick_lookup::lookup_local_term,
            quick_lookup::get_custom_lexicon_status,
            quick_lookup::import_custom_lexicon,
            quick_lookup::clear_custom_lexicon,
            quick_lookup::get_quick_lookup_state,
            quick_lookup::save_quick_lookup_settings,
            quick_lookup::start_contextual_lookup,
            quick_lookup::cancel_contextual_lookup,
            integrations::load_engine_settings,
            integrations::probe_engine,
            integrations::start_workbuddy_login,
            integrations::end_workbuddy_login,
            integrations::save_engine_settings,
            integrations::load_compat_config,
            integrations::save_compat_config,
            integrations::load_task_routing,
            integrations::save_task_routing,
            integrations::load_fact_search_config,
            integrations::save_fact_search_config,
            integrations::test_fact_search_config,
            integrations::open_external_url,
            integrations::load_ai_usage,
            integrations::load_document_ai_usage,
            book_sources::list_book_sources,
            book_sources::book_source_repair_settings, // 供书源窗口显示实际修复引擎。
            book_sources::import_book_sources,
            book_sources::configure_book_source,
            book_sources::delete_book_source,
            book_sources::search_book_sources,
            book_sources::list_source_explore,
            book_sources::fetch_source_explore,
            book_sources::list_book_subscriptions,
            book_sources::delete_book_subscription,
            book_sources::start_book_sync,
            book_sources::active_book_sync,
            book_sources::book_sync_status,
            book_sources::cancel_book_sync,
            semantic::load_embedding_config,
            semantic::save_embedding_config,
            semantic::semantic_index_status,
            semantic::build_semantic_index,
            semantic::retry_local_semantic_index,
            semantic::semantic_search_document,
            passage::preview_passage,
            passage::preview_study_recheck,
            passage::start_passage,
            passage::passage_status,
            passage::cancel_passage,
            passage::save_passage_study,
            passage::list_passage_studies,
            passage::get_passage_study,
            passage::get_study_evidence,
            passage::save_study_feedback,
            passage::preview_study_feedback_export,
            passage::export_study_feedback,
            passage::set_passage_study_removed,
            passage::export_passage_study,
            research::list_research_sessions,
            research::create_research_session,
            research::get_research_session,
            research::update_research_session,
            research::delete_research_session,
            research::start_research_turn,
            research::research_turn_status,
            research::reply_research_question,
            research::steer_research_turn,
            research::cancel_research_turn,
            research::save_research_turn_feedback,
            research::export_research_session,
            research::get_book_profile,
            topic_maps::list_topic_maps,
            topic_maps::get_topic_map,
            topic_maps::delete_topic_map,
            topic_maps::export_topic_map_markdown,
            topic_maps::save_topic_map_asset,
            wiki::generate_wiki_card,
            wiki::list_wiki_cards,
            wiki::get_wiki_card,
            wiki::export_wiki_card,
            wiki::get_llm_wiki_index,
            wiki::get_llm_wiki_page,
            wiki::search_llm_wiki,
            wiki::export_llm_wiki_notebook,
            wiki::preview_llm_wiki_compile,
            wiki::start_llm_wiki_compile,
            wiki::active_llm_wiki_compile,
            wiki::llm_wiki_compile_status,
            wiki::cancel_llm_wiki_compile,
            global_research::list_external_references,
            global_research::start_cross_work,
            global_research::cross_work_status,
            global_research::cancel_cross_work,
            global_research::list_cross_work_reports,
            global_research::get_cross_work_report,
            global_research::delete_cross_work_report,
            global_research::export_cross_work_report,
            task_bridge::agent_router_enabled,
            task_bridge::agent_list_tasks,
            task_bridge::agent_resume_task,
            task_bridge::agent_list_suggestions,
            task_bridge::agent_ack_suggestion,
            task_bridge::agent_cancel_task,
            task_bridge::agent_delete_task, // 注册任务记录删除命令。
            backup::workspace_backup_status,
            backup::create_workspace_backup,
            backup::inspect_workspace_backup,
            backup::confirm_workspace_restore,
            backup::discard_workspace_restore
        ])
        .build(tauri::generate_context!())
        .expect("could not start Subtext")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                companion_gateway::shutdown(app);
                task_bridge::shutdown(app);
            }
        });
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
    fn python_launches_large_engine_and_reads_utf8_request() {
        let script = format!(
            "#{}\n{}",
            "原".repeat(40_000),
            r#"
import json, sys
payload = json.load(sys.stdin)
print(json.dumps({"status": "success", "data": [sys.argv[1], payload]}, ensure_ascii=False))
"#
        );
        let library = "雪夜 文献.sqlite3";
        let request = json!({"title": "𠮷字和雪"});
        let executable = resolve_python_executable(std::env::var_os("SUBTEXT_PYTHON"), None);
        let mut child = spawn_python_process(executable, &script, Path::new(library), None, None).unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(&serde_json::to_vec(&request).unwrap())
            .unwrap();

        assert_eq!(finish_python(child).unwrap(), json!([library, request]));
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
        let env_win = resolve_python_executable(
            Some(OsString::from("/custom/python3")),
            Some(&temp_root),
        );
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
