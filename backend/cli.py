"""Isolated desktop entry point. Only registered engines can start."""
import asyncio
import os  # 把书库路径交给共享的引擎偏好读取逻辑。
import sys
from importlib import import_module
from pathlib import Path

ENGINE_ENTRYPOINTS = {
    "backup": ("workspace_backup", "main"),
    "book_covers": ("book_covers", "book_covers_main"),
    "book_sources": ("book_sources", "book_sources_main"),
    "broker": ("workbuddy_lite", "serve_workbuddy_lite"),
    "corpus": ("corpus", "corpus_main"),
    "epub_media": ("epub_media", "epub_media_main"),
    "global_research": ("global_research", "global_main"),
    "passage": ("passage_research", "passage_main"),
    "quick_lookup": ("quick_lookup", "quick_lookup_main"),
    "reading": ("reading_state", "main"),
    "reference_links": ("reference_links", "reference_links_main"),
    "research": ("research_sessions", "research_main"),
    "router": ("agent_router", "router_main"),
    "saved_studies": ("saved_studies", "main"),
    "semantic": ("semantic_index", "semantic_main"),
    "settings": ("engine_settings", "main"),
    "text_styles": ("text_styles", "text_styles_main"),
    "topic_maps": ("topic_maps", "topic_maps_main"),
    "wiki": ("wiki_topics", "wiki_topics_main"),
}


def configure_imports():
    root = Path(__file__).resolve().parent
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(root / name) for name in ("core", "library", "research")]


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ENGINE_ENTRYPOINTS:
        raise SystemExit("usage: cli.py <engine_key> <library.sqlite3>")
    configure_imports()
    os.environ["SUBTEXT_ENGINE_LIBRARY"] = str(Path(sys.argv[2]).resolve())  # 直连和任务中心读取同一个书库。
    engine = sys.argv.pop(1)
    module_name, entrypoint = ENGINE_ENTRYPOINTS[engine]
    module = import_module(module_name)
    if engine == "router":
        module.router_main(Path(sys.argv[0]).resolve(), ENGINE_ENTRYPOINTS.keys() - {"router"})
    else:
        result = getattr(module, entrypoint)()
        if asyncio.iscoroutine(result):
            asyncio.run(result)


if __name__ == "__main__":
    main()
