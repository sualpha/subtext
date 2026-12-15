#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backup;
mod book_covers;
mod book_sources;
mod chapter_guide;
mod companion_gateway;
mod epub_media;
mod exports;
mod fonts;
mod global_research;
mod imports;
mod integrations;
mod lexicon;
mod library;
mod local_embed;
mod passage;
mod python;
mod quick_lookup;
mod reading;
mod research;
mod semantic;
mod storage;
mod task_bridge;
mod text_styles;
mod topic_maps;
mod wiki;
mod workbuddy;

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
            library::list_documents,
            imports::preview_document_import,
            imports::confirm_document_import,
            imports::discard_document_import,
            library::read_document,
            library::search_document,
            library::rebuild_document_catalog,
            library::set_book_genre,
            library::delete_document,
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
            text_styles::ensure_and_list_page_styles,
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
