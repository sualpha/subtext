"""Regression cases for the shared ARCH v2 model protocol and coverage controls."""
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import corpus
import research_harness as harness
from research_harness_spec import openai_tools_spec
from research_primitives import PRIMITIVES, inferred_question_targets
from verifier import coverage, discourse, required_gaps, verified_draft


def call(name, **arguments):
    return {"name": name, "arguments_json": json.dumps(arguments, ensure_ascii=False)}


class GeneralResearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = corpus.open_library(self.root / "library.sqlite3")
        self.addCleanup(self.db.close)
        self.text = "".join(
            f"第{'一二三四五'[idx]}卷 篇章{idx + 1}\n第一章 对照段{idx + 1}\n"
            + ("傅岚说：“你是傅岚，也是罗西。”\n" if idx == 0 else "")
            + f"罗西写下第{idx + 1}卷的决定。" + "窗外泉水不息。岸边有人驻足。\n" * 150
            + ("罗西放弃盟约。\n(PS. 盟约都是假话，求票。)\n" if idx == 2 else "罗西保留盟约。\n")
            for idx in range(5)
        )
        self.doc_id = self.add_book("五卷.txt", self.text)
        self.manifest = harness.build_single_doc_manifest(self.db, self.doc_id, 0, len(self.text), "全书", depth="deep")

    def add_book(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return corpus.import_document(self.db, path)["document"]["document_id"]

    def test_six_tools_and_scoped_extensions(self):
        names = {item["function"]["name"] for item in openai_tools_spec()}
        self.assertEqual(names, set(PRIMITIVES) | {"render_topic_map"})
        enabled = {item["function"]["name"] for item in openai_tools_spec(
            allow_ask_user=True, include_external_refs=True, enable_web_fact_check=True)}
        self.assertEqual(enabled - names, {"ask_user", "query_external_references", "search_historical_and_web",
                                           "read_external_source", "pin_external_fact"})

    def test_spine_cache_absolute_catalog_aliases_and_paratext(self):
        runtime = harness.ResearchHarnessRuntime(self.db, self.manifest)
        doc = self.manifest.docs[self.doc_id]
        spine = runtime.book_spine(doc)
        entries = spine["chapters"]
        self.assertEqual([ch["title"].split()[0] for ch in entries], ["第一章"] * 5)
        self.assertEqual([ch["global_index"] for ch in entries], [1, 2, 3, 4, 5])
        self.assertEqual(len({ch["volume"] for ch in entries}), 5)
        self.assertIn(["傅岚", "罗西"], [a["names"] for a in spine["aliases"]])
        self.assertEqual(entries[2]["body_end"], self.text.index("(PS.") - 1)
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM book_spines WHERE document_id=?", (self.doc_id,)).fetchone())
        narrow = harness.build_single_doc_manifest(self.db, self.doc_id, 0, entries[1]["start_offset"], "前卷")
        book_map = harness.ResearchHarnessRuntime(self.db, narrow).op_get_book_map({})
        self.assertEqual(len(book_map["chapters"]), 1)
        self.assertNotIn("对照段5", json.dumps(book_map, ensure_ascii=False))
        frozen = self.db.execute("SELECT text_hash FROM source_documents WHERE document_id=?", (self.doc_id,)).fetchone()[0]
        corpus.rebuild_catalog(self.db, self.doc_id, r"第一章 .*")
        rebuilt = harness.ResearchHarnessRuntime(self.db, self.manifest).book_spine(doc)
        self.assertEqual([ch["start_offset"] for ch in rebuilt["chapters"]][-5:], [ch["start_offset"] for ch in entries])
        self.assertEqual(self.db.execute("SELECT text_hash FROM source_documents WHERE document_id=?", (self.doc_id,)).fetchone()[0], frozen)

    def test_scan_and_search_do_not_count_as_reading(self):
        runtime = harness.ResearchHarnessRuntime(self.db, self.manifest)
        timeline = runtime.dispatch("scan_timeline", {"terms": ["保留"], "contrast_terms": ["放弃"],
                                                      "cooccur_terms": ["盟约"], "near_chars": 12})
        self.assertEqual(len(timeline["histogram"]), 10)
        self.assertEqual(sum(bin_["counts"][1] for bin_ in timeline["histogram"]), 1)
        self.assertTrue(any(item["kind"] == "transient" for item in timeline["candidates"]))
        hits = runtime.dispatch("search_passages", {"queries": ["罗西"], "mode": "stratified"})
        self.assertEqual({hit["coordinate"]["stratum_id"] for hit in hits["windows"]}, {"S1","S2","S3","S4","S5"})
        self.assertFalse(any("求票" in hit["preview"] for hit in hits["windows"]))
        late = runtime.dispatch("get_book_map", {"names": ["罗西"], "stratum_id": "S5", "volume": "第五卷"})
        self.assertEqual([chapter["global_index"] for chapter in late["chapters"]], [5])
        self.assertEqual(late["entities"][0]["chapters"][0][0], 5)
        self.assertEqual(runtime.total_read_chars, 0)
        self.assertEqual(required_gaps(runtime.coverage_report()[self.doc_id]), ["S1","S2","S3","S4","S5"])
        first = runtime.dispatch("read_passages", {"chapter_index": 1})
        self.assertGreater(len(first["text"]), 2000)
        self.assertIn("傅岚，也是罗西", first["text"])
        window = {"start_offset": first["start_offset"], "end_offset": first["end_offset"]}
        spine = runtime.book_spine(self.manifest.docs[self.doc_id])
        self.assertEqual(coverage(spine, [window], 0, len(self.text)), coverage(spine, [window, window], 0, len(self.text)))

    async def test_completion_recovers_empty_strata_and_repairs_only_failed_quote(self):
        events = []
        reader = self
        quote = "罗西写下第5卷的决定。"

        class Fixture:
            step = 0

            async def request(self, prompt, payload, _schema):
                self.step += 1
                if self.step == 1:
                    reader.assertEqual(set(payload["available_tools"]), set(PRIMITIVES) | {"render_topic_map"})
                    reader.assertIsNone(payload["initial_prefetch"])
                    return {"action": "finish", "tool_calls": [call("record_note", citations=[
                        {"quote": "罗西写下第5卷的决议。", "proposition": "这里写下决定。"}])],
                        "final_answer": {"summary": "这条证据[E1]。"}}
                feedback = payload["recent_tool_observations"][-1]["result"]
                reader.assertIn("quote_repair", feedback)
                reader.assertEqual(len(feedback["quote_repair"]["failed_items"]), 1)
                reader.assertTrue(any("第5卷的决定" in item["text"] for item in feedback["coverage"]["required_reads"]))
                return {"action": "finish", "tool_calls": [call("record_note", citations=[
                    {"quote": quote, "proposition": "末卷罗西写下决定。"}])], "final_answer": {
                        "summary": "末卷罗西写下决定[E1]。",
                        "sections": [{"heading": "第五卷", "content": "罗西写下决定[E1]。", "evidence_ids": ["E1"]}]}}

        outcome = await harness.run_harness_research(self.db, self.manifest, "全书中罗西如何改变决定？",
                                                     [], Fixture(), report_event=events.append)
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["attempts"], 2)
        self.assertEqual(outcome["verified_evidences"][0]["quote"], quote)
        self.assertEqual(outcome["verified_evidences"][0]["discourse_role"], "narration")
        self.assertEqual(outcome["verified_evidences"][0]["stratum_id"], "S5")
        self.assertFalse(required_gaps(outcome["coverage_strata"][self.doc_id]))
        self.assertTrue(outcome["wiki_writeback"]["updated_pages"])

    async def test_native_missing_second_source_is_partial(self):
        other = self.add_book("续章.txt", "第一章 续事\n新的原著只写了河水。")
        manifest = harness.build_multi_doc_manifest(self.db, [self.doc_id, other])
        target = "罗西写下第1卷的决定。"
        turn = 0

        def mock_chat(_url, _key, _model, messages, tools, *_args, **_kwargs):
            nonlocal turn
            turn += 1
            if turn == 1:
                self.assertEqual(set(tool["function"]["name"] for tool in tools), set(PRIMITIVES) | {"render_topic_map"})
                def native(tool_id, name, arguments):
                    return {"id": tool_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
                return {"tool_calls": [
                    native("r", "read_passages", {"document_id": self.doc_id, "chapter_index": 1}),
                    native("e", "record_note", {"citations": [{"document_id": self.doc_id, "quote": target, "proposition": "人物作了决定。"}]})
                ]}, None
            self.assertTrue(any(msg.get("tool_call_id") == "r" for msg in messages))
            return {"content": json.dumps({"summary": "第一部的证据[E1]。", "sections": [
                {"heading": "第一部", "content": "罗西作了决定[E1]。", "evidence_ids": ["E1"]}]})}, None

        with patch.object(harness, "openai_compat_chat_tools", mock_chat), patch.object(harness, "load_api_key", return_value=""):
            outcome = await harness.run_harness_research(
                self.db, manifest, "比较罗西的两部作品。", [], object(), enable_wiki_writeback=False,
                compat_native_spec={"provider": "openai_compat", "compat_base_url": "http://127.0.0.1:1", "model": "fixture"})
        self.assertEqual(outcome["status"], "partial")
        self.assertIn("续章", outcome["coverage_note"])
        self.assertEqual({ev["document_id"] for ev in outcome["verified_evidences"]}, {self.doc_id})

    def test_priority_read_requires_final_chapter_citation(self):
        path = self.root / "尾声.txt"
        main = "第一回 一人启程\n江水漫向城门。\n" + "风声沿着石墙传开。\n" * 180
        end = "第二回 一切故事的末尾\n" + "此处的人仍各过各的生活。\n" * 405 + "如今他失去了武力，却作为凡人活了下来。"
        path.write_text(main + end, encoding="utf-8")
        doc_id = corpus.import_document(self.db, path)["document"]["document_id"]
        manifest = harness.build_single_doc_manifest(self.db, doc_id, 0, len(main + end), "全书")
        runtime = harness.ResearchHarnessRuntime(self.db, manifest)
        runtime.global_question, runtime.strict_anchors = True, True
        question = "全书变化如何？请核对真正的结尾《一切故事的末尾》。"
        runtime.op_read_passages({"chapter_index": 2, "length": 2100})
        feedback = harness._completion_feedback(runtime, question, {"summary": "仍待核查。"})
        repaired = feedback["priority_evidence"]["chapters"]
        self.assertEqual(repaired[0]["global_index"], 2)
        self.assertIn("作为凡人活了下来", repaired[0]["text"])
        pin = runtime.op_pin_evidence({"quote": "如今他失去了武力，却作为凡人活了下来。", "proposition": "人物仍活着。"})
        self.assertTrue(pin["ok"])
        self.assertEqual(runtime.missing_priority_evidence(question, runtime.pinned.values()), [])

    def test_summary_preserved_without_inline_tags_and_short_answer_supported(self):
        runtime = harness.ResearchHarnessRuntime(self.db, self.manifest)
        runtime.strict_anchors = True
        runtime.op_read_passages({"chapter_index": 1})
        pin = runtime.op_pin_evidence({"quote": "罗西写下第1卷的决定。", "proposition": "首卷罗西写下决定。"})
        self.assertTrue(pin["ok"])
        # 1) Clean executive summary without inline [E1] must NOT be overwritten by Section 1 content.
        checked = verified_draft(runtime, {
            "summary": "全书开篇即埋下罗西决定的伏笔。",
            "limitations": "仅核对第一卷。",
            "sections": [{"heading": "开篇", "content": "正文交代罗西写下第1卷的决定[E1]。", "evidence_ids": ["E1"]}],
        }, "罗西开篇做了什么？", harness._normalize_final_answer)
        self.assertEqual(checked["status"], "completed")
        self.assertEqual(checked["summary"], "全书开篇即埋下罗西决定的伏笔。")
        # 2) Short factual answer with sections=[] and valid pinned anchor must succeed.
        short = verified_draft(runtime, {
            "summary": "罗西在第一卷写下了最初的决定。",
            "limitations": "",
            "sections": [],
        }, "第一卷罗西写了什么？", harness._normalize_final_answer)
        self.assertEqual(short["status"], "completed")
        self.assertEqual(short["summary"], "罗西在第一卷写下了最初的决定。")
        self.assertEqual([ev["evidence_id"] for ev in short["verified_evidences"]], ["E1"])
        # 3) Invalid inline [E99] in summary or all-rejected sections must still be blocked.
        bad = verified_draft(runtime, {
            "summary": "未锚定总结[E99]。",
            "limitations": "",
            "sections": [{"heading": "无效小节", "content": "无编号内容。", "evidence_ids": []}],
        }, "测试拦截", harness._normalize_final_answer)
        self.assertEqual(bad["status"], "insufficient_evidence")

    def test_spine_entities_and_speaker_hints_strip_adverbs_and_support_translated_dialogue(self):
        text = (
            "第一章 重逢\n"
            + (
                "布兰多回过头对巴巴莎说道：“城门已经打开。”\n"
                "她没好气地回道：“别总是这么急躁。”\n"
                "他皱着眉头问道：“接下来怎么办？”\n"
                "吴定缘冷笑道：“事到如今，何必再瞒。”\n"
                "“明天一早出发。”肖恩说。\n"
            ) * 5
        )
        doc_id = self.add_book("对话样本.txt", text)
        manifest = harness.build_single_doc_manifest(self.db, doc_id, 0, len(text), "全书")
        runtime = harness.ResearchHarnessRuntime(self.db, manifest)
        spine = runtime.book_spine(manifest.docs[doc_id])
        names = {e["name"] for e in spine["entities"] if e["kind"] == "person"}
        self.assertTrue({"布兰多", "吴定缘", "肖恩"} <= names, names)
        for junk in ("过头", "没好气地", "皱着眉头", "吴定缘冷", "地回"):
            self.assertNotIn(junk, names)
        for quote, expected in (
            ("城门已经打开。", "布兰多"),
            ("别总是这么急躁。", ""),
            ("接下来怎么办？", ""),
            ("事到如今，何必再瞒。", "吴定缘"),
            ("明天一早出发。", "肖恩"),
        ):
            pos = text.index(quote)
            ctx = discourse(text, spine, pos, pos + len(quote), 0, len(text))
            self.assertEqual(ctx["discourse_role"], "dialogue")
            self.assertEqual(ctx["speaker_hint"], expected)

    def test_protagonist_target_inference_and_book_close_tail_recovery(self):
        runtime = harness.ResearchHarnessRuntime(self.db, self.manifest)
        spine = runtime.book_spine(self.manifest.docs[self.doc_id])
        inferred = inferred_question_targets(spine, "分析主角性格以及是否存在某个情节导致主角性格产生变化")
        self.assertIn("罗西", inferred)
        self.assertIn("傅岚", inferred)
        # First-person kinship-dominated memoir should not mis-infer generic "爸爸" as named protagonist.
        memoir_spine = {"entities": [{"name": "爸爸", "kind": "person", "count": 600}, {"name": "肖恩", "kind": "person", "count": 200}], "aliases": []}
        self.assertEqual(inferred_question_targets(memoir_spine, "分析主角性格变化"), [])
        # When S5 is empty on a global trajectory question without saying "结尾", book_close tail is still recovered.
        filler = "山风掠过长廊与石桥，灯火在雨幕中摇曳不定。\n" * 160
        long_text = (
            "第一章 启程\n罗西立下誓言。\n" + filler
            + "第二章 中途\n罗西独自跋涉。\n" + filler
            + "第三章 动摇\n罗西开始怀疑誓言。\n" + filler
            + "第四章 决战\n罗西在雷雨中奋战。\n" + filler
            + "第五章 尾声之前\n罗西回到旧城。\n" + filler
            + "第六章 真正的终点\n" + ("城中百姓恢复平静生活。\n" * 350) + "最终罗西放下长剑，以凡人之身告别过去。\n"
        )
        long_id = self.add_book("六章长篇.txt", long_text)
        long_manifest = harness.build_single_doc_manifest(self.db, long_id, 0, len(long_text), "全书", depth="deep")
        rt = harness.ResearchHarnessRuntime(self.db, long_manifest)
        rt.global_question = True
        reads = rt.recover_coverage("分析主角性格以及是否存在某个情节导致主角性格产生变化")
        self.assertTrue(reads)
        self.assertTrue(any("放下长剑，以凡人之身告别过去" in item["text"] for item in reads))

    async def test_context_conflicts_clear_on_inplace_fix_and_ignore_unused_pins(self):
        runtime = harness.ResearchHarnessRuntime(self.db, self.manifest)
        runtime.strict_anchors = True
        runtime.op_read_passages({"chapter_index": 1})
        # Pin dialogue with explicit_fact -> sets conflict and returns warning.
        first = runtime.op_pin_evidence({
            "claim_type": "explicit_fact",
            "proposition": "傅岚就是罗西。",
            "quote": "你是傅岚，也是罗西。",
        })
        self.assertTrue(first["ok"])
        self.assertIn("warning", first)
        self.assertIn(first["evidence_id"], runtime.context_conflicts)
        # Fixing the anchor in place clears the conflict so no redundant LLM verification call is needed.
        fixed = runtime.op_pin_evidence({
            "claim_type": "attribution",
            "attribution": "傅岚",
            "proposition": "傅岚口头称对方既是傅岚也是罗西。",
            "quote": "你是傅岚，也是罗西。",
        })
        self.assertTrue(fixed["ok"])
        self.assertNotIn(first["evidence_id"], runtime.context_conflicts)

        class UnusedReviewer:
            calls = 0

            async def request(self, *_args, **_kwargs):
                self.calls += 1
                return {}

        reviewer = UnusedReviewer()
        outcome = await harness.verify_harness_deliverable(
            runtime, "傅岚说了什么？",
            {"summary": "傅岚在第一卷说明双重身份。", "sections": [{"heading": "身份", "content": "傅岚言及双重身份[E1]。", "evidence_ids": ["E1"]}]},
            reviewer,
        )
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(reviewer.calls, 0)

    async def test_exhaustive_rlm_scan_budget_is_800k_and_decoupled_from_main_reads(self):
        exh = harness.build_single_doc_manifest(self.db, self.doc_id, 0, len(self.text), "全书", depth="exhaustive")
        self.assertEqual(exh.max_rlm_read_chars, 800_000)
        runtime = harness.ResearchHarnessRuntime(self.db, exh)
        # Exhaust main-thread read budget, then verify map_chapters still uses its own 800k subagent pool.
        runtime.total_read_chars = exh.max_total_read_chars
        class SubModel:
            async def request(self, _prompt, payload, _schema):
                return {"relevant": True, "chapter_summary": payload["chapter_title"], "findings": []}
        res = await runtime.op_map_chapters({"question": "核查盟约变化", "max_chapters": 2}, SubModel())
        self.assertTrue(res["ok"], res)
        self.assertGreater(runtime.rlm_read_chars, 0)
        self.assertEqual(runtime.total_read_chars, exh.max_total_read_chars)
        self.assertTrue(any(w["reason"] == "map_chapters" for w in runtime.read_windows))

    async def test_native_loop_recovers_from_context_overflow_via_forced_compaction(self):
        target = "罗西写下第1卷的决定。"
        calls = {"n": 0}

        def mock_chat(_url, _key, _model, messages, _tools, *_args, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"tool_calls": [
                    {"id": "r1", "type": "function", "function": {"name": "read_passages", "arguments": json.dumps({"chapter_index": 1})}},
                    {"id": "p1", "type": "function", "function": {"name": "record_note", "arguments": json.dumps({"citations": [{"quote": target, "proposition": "首卷罗西写下决定。"}]})}},
                ]}, None
            if calls["n"] == 2:
                raise harness.EngineError("HTTP 400: maximum context length exceeded (token limit)")
            # Retried after forced compaction: verify checkpoint is present and return final JSON.
            self.assertTrue(any("compaction_checkpoint" in str(m.get("content") or "") or "已归档" in str(m.get("content") or "") for m in messages))
            return {"content": json.dumps({
                "summary": "首卷罗西写下决定[E1]。",
                "sections": [{"heading": "首卷", "content": "罗西写下第1卷的决定[E1]。", "evidence_ids": ["E1"]}],
            }, ensure_ascii=False)}, None

        with patch.object(harness, "openai_compat_chat_tools", mock_chat), patch.object(harness, "load_api_key", return_value=""):
            outcome = await harness.run_harness_research(
                self.db, self.manifest, "第一卷罗西做了什么？", [], object(), enable_wiki_writeback=False,
                compat_native_spec={"provider": "openai_compat", "compat_base_url": "http://127.0.0.1:1", "model": "fixture"},
            )
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(calls["n"], 3)
        self.assertTrue(any(step["tool"] == "context_compact" for step in outcome["trace"]))

    async def test_structured_loop_recovers_from_context_overflow_via_forced_compaction(self):
        target = "罗西写下第1卷的决定。"
        reader = self

        class OverflowOnceModel:
            calls = 0

            async def request(self, _prompt, payload, _schema):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "action": "call_tools",
                        "tool_calls": [
                            call("read_passages", chapter_index=1),
                            call("record_note", citations=[{"quote": target, "proposition": "首卷罗西写下决定。"}]),
                        ],
                    }
                if self.calls == 2:
                    raise harness.EngineError("prompt is too long: exceeds context window")
                reader.assertTrue(payload.get("compaction_checkpoint", {}).get("active"))
                reader.assertEqual(len(payload.get("pinned_evidences") or []), 1)
                return {
                    "action": "finish",
                    "tool_calls": [],
                    "final_answer": {
                        "summary": "首卷罗西写下决定[E1]。",
                        "sections": [{"heading": "首卷", "content": "罗西写下第1卷的决定[E1]。", "evidence_ids": ["E1"]}],
                    },
                }

        model = OverflowOnceModel()
        # Wrap model in a proxy whose .model is an inner object (matching desktop usage-tracked ResearchModel).
        class WrappedProxy:
            def __init__(self, inner):
                self.model = inner
            async def request(self, prompt, payload, schema):
                return await self.model.request(prompt, payload, schema)

        outcome = await harness.run_harness_research(
            self.db, self.manifest, "第一卷罗西做了什么？", [], WrappedProxy(model), enable_wiki_writeback=False,
        )
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(model.calls, 3)
        self.assertTrue(any(step["tool"] == "context_compact" for step in outcome["trace"]))
