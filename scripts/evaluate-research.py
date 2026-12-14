#!/usr/bin/env python3
"""Evaluate selected snapshots without modifying the source library."""
import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from contextlib import closing, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path[:0] = [str(BACKEND / name) for name in ("core", "library", "research")]

import engine_settings
import research_harness
from book_spine import chapter_at, load_book_spine
from engine_settings import EngineError, resolve_task_profile, save_compat_config, save_preferences, save_task_routing
from research_harness import ResearchHarnessRuntime, build_single_doc_manifest
from research_sessions import ResearchError, cancellable_run_harness_turn, create_session, prepare_harness_context


def default_library():
    if "SUBTEXT_DATA_DIR" in os.environ:
        base = Path(os.environ["SUBTEXT_DATA_DIR"])
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support/app.subtext.desktop"
    elif sys.platform == "win32":
        base = Path(os.environ["LOCALAPPDATA"]) / "app.subtext.desktop"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "app.subtext.desktop"
    return base / "library.sqlite3"


def resolve_doc(db, name):
    candidates = db.execute("""SELECT document_id,title FROM source_documents WHERE document_id=?
        OR instr(title,?)>0 OR instr(filename,?)>0 ORDER BY title LIMIT 8""", (name, name, name)).fetchall()
    if len(candidates) != 1:
        raise ResearchError(f"「{name}」需要唯一匹配，请传入原文快照 ID。候选 {len(candidates)} 项。")
    return candidates[0]["document_id"]


def inspect(db, doc, terms, chapter_terms):
    manifest = build_single_doc_manifest(db, doc, 0, db.execute(
        "SELECT char_count FROM source_documents WHERE document_id=?", (doc,)).fetchone()[0], "全书")
    source = manifest.docs[doc]
    runtime = ResearchHarnessRuntime(db, manifest)
    text = runtime._doc_text(source)
    start = time.monotonic()
    spine = load_book_spine(db, source, text, persist=False)
    runtime.spines[source.document_id] = spine
    seconds = round(time.monotonic()-start, 3)
    hits = runtime.op_search_passages({"document_id": doc, "mode": "stratified", "terms": terms, "limit": 5})
    reads = [runtime.op_read_passages({"document_id": doc, "around_offset": (w["start_offset"]+w["end_offset"])//2,
                                        "length": 2300}) for w in hits.get("windows", [])]
    coverage = runtime.coverage_report()[doc]
    named = []
    for term in chapter_terms:
        matches = [c for c in spine["chapters"] if term in c["title"]]
        if not matches and (offset := text.find(term)) >= 0:
            row = chapter_at(spine["chapters"], offset)
            matches = [row] if row else []
        for chapter in matches:
            read = runtime.op_read_passages({"document_id": doc, "chapter_index": chapter["global_index"], "length": 6000})
            named.append({"query": term, "chapter": chapter["title"], "path": chapter["path"],
                          "global_index": chapter["global_index"], "stratum_id": chapter["stratum_id"],
                          "read_chars": len(read.get("text", "")), "coordinate": read.get("start_offset"),
                          "quote_hash": read.get("quote_hash")})
    return {"title": source.title, "snapshot_hash": source.snapshot_hash, "chars": source.char_count,
            "spine_seconds": seconds, "chapters": len(spine["chapters"]),
            "volumes": list(dict.fromkeys(c["volume"] for c in spine["chapters"] if c["volume"])),
            "aliases": [a for a in spine["aliases"] if any(term in a["names"] for term in terms)],
            "search_channels": hits.get("channels_used"), "strata_without_hits": hits.get("strata_without_hits"),
            "coverage": coverage, "named_chapters": named,
            "search_windows_read": sum(read.get("ok", False) for read in reads)}


async def evaluate(db_path, doc, question, depth, strategy, local_url, local_model):
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        if local_url:
            save_compat_config(db, local_url, "本机验收")
            save_preferences(db, "openai_compat", local_model, "low")
            save_task_routing(db, {role: {"provider": "openai_compat", "model": local_model, "effort": "low"}
                                   for role in ("research", "verification", "subagent")})
        context = prepare_harness_context(
            db, doc, create_session(db, doc, depth=depth)["session_id"], question, depth=depth, strategy_mode=strategy)
        roles = [resolve_task_profile(db, role) for role in ("research", "verification", "subagent")]
    broker = None
    environment = {}
    start = time.monotonic()
    try:
        if any(role["provider"] == "workbuddy" for role in roles):
            broker = await asyncio.create_subprocess_exec(
                sys.executable, "-I", "-X", "utf8", str(BACKEND / "cli.py"), "broker", str(db_path),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            endpoint = json.loads(await asyncio.wait_for(broker.stdout.readline(), 12))
            environment = {"SUBTEXT_WORKBUDDY_SOCKET": endpoint["socket_path"],
                           "SUBTEXT_WORKBUDDY_SESSION_TOKEN": endpoint["token"]}
        previous = {key: os.environ.get(key) for key in environment}
        os.environ.update(environment)
        try:
            key_overrides = (
                patch.object(engine_settings, "load_api_key", return_value=None),
                patch.object(research_harness, "load_api_key", return_value=None),
            ) if local_url else (nullcontext(), nullcontext())
            with key_overrides[0], key_overrides[1]:
                result = await cancellable_run_harness_turn(
                    context, [], db_path, None, lambda _phase: None, None,
                    listen_stdin=False, enable_wiki_writeback=False,
                )
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
    finally:
        if broker is not None:
            broker.stdin.close()
            try:
                await asyncio.wait_for(broker.wait(), 6)
            except asyncio.TimeoutError:
                broker.kill()
                await broker.wait()
    return {key: result[key] for key in (
        "status", "summary", "limitations", "points", "deliverable", "excerpts", "attempts", "prompt_tokens", "completion_tokens",
    )} | {"tools": [event["tool"] for event in result["trace"]], "strategy": strategy,
          "seconds": round(time.monotonic()-start, 3), "provider": context["provider"], "model": context["model"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book")
    parser.add_argument("question", nargs="?", default="")
    parser.add_argument("--db", type=Path, default=default_library())
    parser.add_argument("--term", action="append", default=[])
    parser.add_argument("--chapter", action="append", default=[])
    parser.add_argument("--depth", choices=["quick", "deep", "exhaustive"], default="quick")
    parser.add_argument("--strategy", action="append", choices=["auto", "hybrid_rag", "direct_full", "safe_rlm", "llm_wiki"])
    parser.add_argument("--allow-model", action="store_true")
    parser.add_argument("--local-url")
    parser.add_argument("--local-model")
    args = parser.parse_args()
    if args.strategy and not args.allow_model:
        parser.error("模型评测需显式传入 --allow-model。")
    if args.allow_model and not args.question.strip():
        parser.error("模型评测需提供研究问题。")
    if args.local_url and (urlsplit(args.local_url).hostname not in {"127.0.0.1", "localhost", "::1"} or not args.local_model):
        parser.error("--local-url 必须为本机回环地址，且需同时指定 --local-model。")
    output = {}
    with TemporaryDirectory(prefix="subtext-eval-") as folder, closing(sqlite3.connect(
        args.db.resolve().as_uri()+"?mode=ro", uri=True, timeout=30,
    )) as original:
        original.row_factory = sqlite3.Row
        doc = resolve_doc(original, args.book)
        snapshot = Path(folder) / "snapshot.sqlite3"
        with closing(sqlite3.connect(snapshot)) as db:
            original.backup(db)
            db.row_factory = sqlite3.Row
            output["offline"] = inspect(db, doc, args.term, args.chapter)
        results = []
        if args.allow_model:
            for index, strategy in enumerate(args.strategy or ["auto"]):
                path = Path(folder) / f"trial-{index}.sqlite3"
                with closing(sqlite3.connect(snapshot)) as source, closing(sqlite3.connect(path)) as db:
                    source.backup(db)
                try:
                    async def run_trial():
                        return await asyncio.wait_for(evaluate(path, doc, args.question, args.depth, strategy,
                                                              args.local_url, args.local_model), 650)
                    results.append(asyncio.run(run_trial()))
                except (EngineError, ResearchError, OSError, ValueError, asyncio.TimeoutError) as error:
                    results.append({"status": "error", "strategy": strategy, "error": str(error)})
        output["trials"] = results
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return int(any(result["status"] == "error" for result in output["trials"]))


if __name__ == "__main__":
    raise SystemExit(main())
