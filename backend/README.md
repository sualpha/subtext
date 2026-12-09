# Subtext Python Backend

本目录按架构基线（[docs/Subtext_ARCH_v1.0.md](../docs/Subtext_ARCH_v1.0.md)）的领域职责划分为四个生产子目录与独立测试目录。生产环境下由 `src-tauri/src/*.rs` 通过 `include_str!` 按需内嵌，并以隔离 UTF-8 子进程运行（零第三方 Python 运行时依赖，仅使用 Python 3.10+ 标准库）。

## 目录结构

| 目录 | 对应领域 / 职责 | 核心模块 |
| --- | --- | --- |
| `core/` | 进程引导、任务路由、AI 引擎凭据、WorkBuddy 代理、备份与导出 | `engine_bootstrap.py`, `agent_runtime.py`, `agent_task_schema.py`, `agent_router.py`, `engine_settings.py`, `workbuddy_lite.py`, `markdown_export.py`, `workspace_backup.py` |
| `library/` | Corpus Engine：不可变原文快照、书目画像、书封与 EPUB 插图、文内注码寻址、书源解析/修复与追更、阅读状态与混合语义索引 | `corpus.py`, `book_profiler.py`, `book_covers.py`, `epub_media.py`, `reference_links.py`, `book_source_rules.py`, `book_source_repair.py`, `book_sources.py`, `reading_state.py`, `semantic_index.py` |
| `knowledge/` | Knowledge Engine：认识论存储与提交闸门、世界投影、符号校验、DISCERN 防剧透消歧、LLM-Wiki 复利知识与离线精选包校验 | `knowledge_store.py`, `knowledge_projection.py`, `knowledge_engine.py`, `symbolic_rules.py`, `discern_projection.py`, `llm_wiki_engine.py`, `wiki_topics.py`, `curated_bundle_tool.py` |
| `research/` | Retrieval & Research Engine：混合长窗 RAG、上下文裁剪、RLM 并发扫章、Agent Harness 与双闸门主题导图、史实原型考据、伴读微导览/划词、单书/多书/片段研究与收藏 | `hybrid_long_rag.py`, `harness_context.py`, `rlm_runner.py`, `research_harness_spec.py`, `research_harness.py`, `research_sessions.py`, `topic_maps.py`, `historical_search.py`, `chapter_guide.py`, `quick_lookup.py`, `global_research.py`, `passage_research.py`, `saved_studies.py` |
| `tests/` | 全量单元测试与架构不变量验收套件（`T01`–`T24`） | `test_*.py` |

## 运行测试

```sh
# macOS / Linux / Windows 通用
npm run test:backend
```
