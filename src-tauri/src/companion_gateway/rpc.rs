use axum::{
    extract::State,
    http::{HeaderMap, StatusCode},
    response::Response,
    Json,
};
use serde::{de::DeserializeOwned, Deserialize};
use serde_json::{json, Map, Value};
use tauri::{AppHandle, Manager};

use super::{failure, issue_ticket, session, success, unauthorized, Server, Session, PROCESS_ERROR};
use std::sync::Arc;

#[derive(Deserialize)]
pub(super) struct Request {
    command: String,
    #[serde(default)]
    args: Map<String, Value>,
}

pub(super) async fn handle(
    State(server): State<Arc<Server>>,
    headers: HeaderMap,
    Json(request): Json<Request>,
) -> Response {
    let Some((id, device)) = session(&server, &headers) else { return unauthorized(); };
    let Ok(_permit) = server.requests.try_acquire() else {
        return failure(StatusCode::TOO_MANY_REQUESTS, "伴读请求较多，请稍后重试。");
    };
    if request.command == "companion_status" { return success(Value::Null); }
    if request.command == "companion_event_ticket" {
        return match issue_ticket(&server, id) {
            Ok(ticket) => success(ticket),
            Err(error) => failure(StatusCode::UNPROCESSABLE_ENTITY, error),
        };
    }
    match dispatch(&server.app, device, &request).await {
        Ok(data) => success(data),
        Err(Error::Blocked) => failure(StatusCode::FORBIDDEN, "此操作仅可在桌面端执行。"),
        Err(Error::Invalid(error)) => failure(StatusCode::BAD_REQUEST, error),
        Err(Error::Command(error)) => failure(StatusCode::UNPROCESSABLE_ENTITY, error),
    }
}

enum Error {
    Blocked,
    Invalid(String),
    Command(String),
}

impl From<String> for Error {
    fn from(error: String) -> Self {
        Self::Command(error)
    }
}

fn arg<T: DeserializeOwned>(args: &Map<String, Value>, key: &str) -> Result<T, Error> {
    serde_json::from_value(args.get(key).cloned().unwrap_or(Value::Null))
        .map_err(|_| Error::Invalid(format!("伴读请求参数无效：{key}")))
}

async fn dispatch(app: &AppHandle, device: Arc<Session>, request: &Request) -> Result<Value, Error> {
    let args = &request.args;
    // Dispatch typed arguments to the same handlers used by Tauri IPC.
    macro_rules! run {
        ($($handler:ident)::+($first:expr $(, $key:literal)*) $(.$await:ident)?) => {
            serde_json::to_value($($handler)::+($first $(, arg(args, $key)?)*) $(.$await)? ?)
                .map_err(|_| Error::Command(PROCESS_ERROR.into()))
        };
    }
    match request.command.as_str() {
        "agent_router_enabled" => Ok(json!(crate::task_bridge::agent_router_enabled())),
        "confirm_document_import" => {
            let preview_id = arg(args, "previewId")?;
            let app = app.clone();
            Ok(tauri::async_runtime::spawn_blocking(move || {
                crate::imports::confirm_preview(&app, &device.imports, preview_id)
            }).await.map_err(|_| PROCESS_ERROR.to_owned())??)
        }
        "discard_document_import" => {
            crate::imports::discard_preview(&device.imports, arg(args, "previewId")?)?;
            Ok(Value::Null)
        }
        "save_reading_position" => {
            let expected = args.get("expected").ok_or_else(|| Error::Invalid("缺少阅读位置的同步基准。".into()))?;
            if !expected.is_null() && (expected["offset"].as_u64().is_none() || expected["page_start"].as_u64().is_none()) {
                return Err(Error::Invalid("阅读位置的同步基准无效。".into()));
            }
            Ok(crate::reading::sync_reading_position(
                app.clone(), arg(args, "documentId")?, arg(args, "pageStart")?, arg(args, "offset")?, expected.clone(),
            ).await?)
        }
        // 书库及原文
        "list_documents" => run!(crate::library::list_documents(app.clone()).await),
        "read_document" => run!(crate::library::read_document(app.clone(), "documentId", "startOffset", "includeCatalog").await),
        "search_document" => run!(crate::library::search_document(app.clone(), "documentId", "query").await),
        "semantic_search_document" => run!(crate::semantic::semantic_search_document(app.clone(), "documentId", "query", "limit", "expectedExternalEndpoint").await),
        "semantic_index_status" => run!(crate::semantic::semantic_index_status(app.clone(), "documentId").await),
        "load_book_covers" => run!(crate::book_covers::load_book_covers(app.clone(), "documentIds").await),
        "ensure_and_list_epub_media" => run!(crate::epub_media::ensure_and_list_epub_media(app.clone(), "documentId", "startOffset", "endOffset", "includeAll", "forceRebuild").await),
        "read_epub_media_batch" => run!(crate::epub_media::read_epub_media_batch(app.clone(), "documentId", "mediaIds").await),
        "ensure_and_list_page_styles" => run!(crate::text_styles::ensure_and_list_page_styles(app.clone(), "documentId", "startOffset", "endOffset", "forceRebuild").await),
        "ensure_and_list_page_references" => run!(crate::quick_lookup::ensure_and_list_page_references(app.clone(), "documentId", "startOffset", "endOffset", "forceRebuild").await),
        "lookup_local_term" => run!(crate::quick_lookup::lookup_local_term(app.clone(), "documentId", "term", "startOffset", "endOffset", "currentChapterIndex", "contextBefore", "contextAfter").await),
        "get_book_profile" => run!(crate::research::get_book_profile(app.clone(), "documentId", "force").await),
        "get_custom_lexicon_status" => run!(crate::quick_lookup::get_custom_lexicon_status(app.clone()).await),
        // 书源及追更
        "list_book_sources" => run!(crate::book_sources::list_book_sources(app.clone()).await),
        "book_source_repair_settings" => run!(crate::book_sources::book_source_repair_settings(app.clone()).await),
        "search_book_sources" => {
            let result = run!(crate::book_sources::search_book_sources(app.clone(), "query", "page", "sourceId").await)?;
            remember_books(&device, &result)?;
            Ok(result)
        }
        "list_source_explore" => run!(crate::book_sources::list_source_explore(app.clone(), "sourceId").await),
        "fetch_source_explore" => {
            let source_id: String = arg(args, "sourceId")?;
            let template: String = arg(args, "urlTemplate")?;
            let source = crate::book_sources::list_source_explore(app.clone(), source_id.clone()).await?;
            if !source["categories"].as_array().is_some_and(|items| items.iter().any(|item| item["url"].as_str() == Some(&template))) {
                return Err(Error::Invalid("请选择已登记的书源发现栏目。".into()));
            }
            let result = crate::book_sources::fetch_source_explore(app.clone(), source_id, template, arg(args, "page")?).await?;
            remember_books(&device, &result)?;
            Ok(result)
        }
        "list_book_subscriptions" => run!(crate::book_sources::list_book_subscriptions(app.clone()).await),
        "start_book_sync" => {
            let input: Value = arg(args, "input")?;
            if input["sub_id"].as_str().is_none() {
                let books = device.discovered_books.lock().map_err(|_| PROCESS_ERROR.to_owned())?;
                let discovered = books.iter().any(|(source, url)| {
                    input["source_id"].as_str() == Some(source.as_str()) && input["book_url"].as_str() == Some(url.as_str())
                });
                if !discovered {
                    return Err(Error::Invalid("请先通过已登记的书源查找该作品。".into()));
                }
            }
            run!(crate::book_sources::start_book_sync(app.clone(), "input"))
        }
        "active_book_sync" => run!(crate::book_sources::active_book_sync(app.state::<crate::book_sources::BookSyncJobs>())),
        "book_sync_status" => run!(crate::book_sources::book_sync_status(app.state::<crate::book_sources::BookSyncJobs>(), "jobId")),
        "cancel_book_sync" => run!(crate::book_sources::cancel_book_sync(app.state::<crate::book_sources::BookSyncJobs>(), "jobId")),
        // 阅读资产
        "load_reading_position" => run!(crate::reading::load_reading_position(app.clone(), "documentId").await),
        "list_reading_bookmarks" => run!(crate::reading::list_reading_bookmarks(app.clone(), "documentId").await),
        "set_reading_bookmark" => run!(crate::reading::set_reading_bookmark(app.clone(), "documentId", "offset", "present").await),
        "list_reading_annotations" => run!(crate::reading::list_reading_annotations(app.clone(), "documentId").await),
        "save_reading_annotation" => run!(crate::reading::save_reading_annotation(app.clone(), "documentId", "range", "quote", "body", "color").await),
        "remove_reading_annotation" => run!(crate::reading::remove_reading_annotation(app.clone(), "documentId", "range").await),
        // 伴读与研究
        "get_chapter_guide_state" => run!(crate::chapter_guide::get_chapter_guide_state(app.clone(), "documentId", "guideMode", "pageStart", "pageEnd").await),
        "save_chapter_guide_settings" => run!(crate::chapter_guide::save_chapter_guide_settings(app.clone(), "documentId", "enabled", "guideMode", "defaultCollapsed", "confirmEndpoint", "pageStart", "pageEnd").await),
        "start_chapter_guide_job" => run!(crate::chapter_guide::start_chapter_guide_job(app.clone(), "documentId", "pageStart", "pageEnd", "prewarmFrom", "requestId", "guideMode", "forceRegenerate")),
        "cancel_chapter_guide_job" => run!(crate::chapter_guide::cancel_chapter_guide_job(app.state::<crate::chapter_guide::ChapterGuideJobs>(), "jobId")),
        "cancel_book_chapter_guide" => run!(crate::chapter_guide::cancel_book_chapter_guide(app.clone(), "documentId", "requestId")),
        "get_quick_lookup_state" => run!(crate::quick_lookup::get_quick_lookup_state(app.clone(), "documentId").await),
        "start_contextual_lookup" => run!(crate::quick_lookup::start_contextual_lookup(app.clone(), "documentId", "startOffset", "endOffset", "fetchEncyclopedia", "runAiSummary", "forceRefresh", "confirmEncyclopedia", "confirmAi", "lexiconHint")),
        "cancel_contextual_lookup" => run!(crate::quick_lookup::cancel_contextual_lookup(app.state::<crate::quick_lookup::QuickLookupJobs>(), "jobId")),
        "preview_passage" => run!(crate::passage::preview_passage(app.clone(), "documentId", "startOffset", "endOffset", "selectionOnly").await),
        "preview_study_recheck" => run!(crate::passage::preview_study_recheck(app.clone(), "documentId", "studyId").await),
        "start_passage" => run!(crate::passage::start_passage(app.clone(), "request")),
        "passage_status" => run!(crate::passage::passage_status(app.state::<crate::passage::PassageJobs>(), "jobId")),
        "cancel_passage" => run!(crate::passage::cancel_passage(app.state::<crate::passage::PassageJobs>(), "jobId")),
        "save_passage_study" => run!(crate::passage::save_passage_study(app.clone(), "jobId").await),
        "list_passage_studies" => run!(crate::passage::list_passage_studies(app.clone(), "documentId", "removed").await),
        "get_passage_study" => run!(crate::passage::get_passage_study(app.clone(), "documentId", "studyId").await),
        "get_study_evidence" => run!(crate::passage::get_study_evidence(app.clone(), "documentId", "studyId", "pointIndex").await),
        "list_research_sessions" => run!(crate::research::list_research_sessions(app.clone(), "documentId").await),
        "create_research_session" => run!(crate::research::create_research_session(app.clone(), "input").await),
        "get_research_session" => run!(crate::research::get_research_session(app.clone(), "documentId", "sessionId").await),
        "update_research_session" => run!(crate::research::update_research_session(app.clone(), "input").await),
        "start_research_turn" => run!(crate::research::start_research_turn(app.clone(), "request")),
        "research_turn_status" => run!(crate::research::research_turn_status(app.state::<crate::research::ResearchJobs>(), "jobId")),
        "reply_research_question" => run!(crate::research::reply_research_question(app.state::<crate::research::ResearchJobs>(), "jobId", "requestId", "answer")),
        "steer_research_turn" => run!(crate::research::steer_research_turn(app.state::<crate::research::ResearchJobs>(), "jobId", "message")),
        "cancel_research_turn" => run!(crate::research::cancel_research_turn(app.state::<crate::research::ResearchJobs>(), "jobId")),
        "list_topic_maps" => run!(crate::topic_maps::list_topic_maps(app.clone(), "documentId").await),
        "get_topic_map" => run!(crate::topic_maps::get_topic_map(app.clone(), "documentId", "mapId").await),
        "get_llm_wiki_index" => run!(crate::wiki::get_llm_wiki_index(app.clone(), "documentId").await),
        "get_llm_wiki_page" => run!(crate::wiki::get_llm_wiki_page(app.clone(), "documentId", "slug").await),
        "list_wiki_cards" => run!(crate::wiki::list_wiki_cards(app.clone(), "documentId").await),
        "get_wiki_card" => run!(crate::wiki::get_wiki_card(app.clone(), "documentId", "cardId").await),
        "save_study_feedback" => run!(crate::passage::save_study_feedback(app.clone(), "documentId", "studyId", "pointIndex", "feedback").await),
        "save_research_turn_feedback" => run!(crate::research::save_research_turn_feedback(app.clone(), "documentId", "turnId", "verdict", "category", "note").await),
        "search_llm_wiki" => run!(crate::wiki::search_llm_wiki(app.clone(), "documentId", "query", "pageTypes").await),
        "list_external_references" => run!(crate::global_research::list_external_references(app.clone(), "documentId").await),
        // 只读引擎及任务状态
        "load_engine_settings" => run!(crate::integrations::load_engine_settings(app.clone()).await),
        "load_task_routing" => run!(crate::integrations::load_task_routing(app.clone()).await),
        "load_ai_usage" => run!(crate::integrations::load_ai_usage(app.clone()).await),
        "load_document_ai_usage" => run!(crate::integrations::load_document_ai_usage(app.clone(), "documentId").await),
        "agent_list_tasks" => run!(crate::task_bridge::agent_list_tasks(app.clone()).await),
        "agent_cancel_task" => run!(crate::task_bridge::agent_cancel_task(app.clone(), "taskId").await),
        "agent_list_suggestions" => run!(crate::task_bridge::agent_list_suggestions(app.clone()).await),
        "active_llm_wiki_compile" => run!(crate::wiki::active_llm_wiki_compile(app.state::<crate::wiki::WikiCompileJobs>(), "documentId")),
        "llm_wiki_compile_status" => run!(crate::wiki::llm_wiki_compile_status(app.state::<crate::wiki::WikiCompileJobs>(), "jobId")),
        _ => Err(Error::Blocked),
    }
}

fn remember_books(device: &Session, result: &Value) -> Result<(), Error> {
    if let Some(books) = result["books"].as_array() {
        let mut discovered = device.discovered_books.lock().map_err(|_| PROCESS_ERROR.to_owned())?;
        for book in books {
            if let (Some(source), Some(url)) = (book["source_id"].as_str(), book["book_url"].as_str()) {
                if discovered.len() == 256 { discovered.pop_front(); }
                discovered.push_back((source.to_owned(), url.to_owned()));
            }
        }
    }
    Ok(())
}
