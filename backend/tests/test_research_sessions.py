import asyncio
import hashlib
import json
import sqlite3
import subprocess
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import corpus
import engine_settings
import research_sessions as sessions
from test_engine_ipc import engine_command, engine_input


class ResearchSessionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.book_path = self.root / "雪夜长歌.txt"
        self.text = (
            "第一回 初雪\n"
            "林知远站在廊下，望着庭院里初落的细雪。他说：“今年冬意来得早，只怕江面要封冻。”\n"
            + "寒风掠过枯枝。" * 70 + "\n"
            "第二回 辞行\n"
            "周明递过一只旧铜炉，低声道：“知远兄若赴北地，切莫忘了今日之约。”林知远收下铜炉，终究没有回头。\n"
            + "驿路漫长。" * 70 + "\n"
            "第三回 归雪\n"
            "三年后又逢大雪，林知远在客舍取出旧铜炉，摩挲良久，叹道：“当年未能回头，如今反倒念旧了。”\n"
        )
        self.book_path.write_text(self.text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            self.doc_id = corpus.import_document(db, self.book_path)["document"]["document_id"]
            engine_settings.save_preferences(db, "codex", "demo-model", "medium")

    def test_sessions_are_isolated_and_concatenated_script_runs_cleanly(self):

        cmd = engine_command("research", self.db_path)

        def call(command, **payload):
            proc = subprocess.run(
                cmd, input=engine_input({"command": command, **payload}),
                capture_output=True, check=True, timeout=10,
            )
            reply = json.loads(proc.stdout)
            self.assertEqual(reply["status"], "success", reply)
            return reply["data"]

        s1 = call("create_session", document_id=self.doc_id, title="人物线索")
        s2 = call("create_session", document_id=self.doc_id, title="铜炉意象", depth="deep")
        listed = call("list_sessions", document_id=self.doc_id)
        self.assertEqual({item["session_id"] for item in listed}, {s1["session_id"], s2["session_id"]})

        preview = call("preview_turn", document_id=self.doc_id, session_id=s2["session_id"],
                       question="铜炉在林知远的经历中起什么作用？")
        self.assertEqual(preview["retrieval_mode"], "lexical_hits")
        self.assertIsNone(preview["engine_error"])
        chapters = {item["chapter"] for item in preview["excerpts"]}
        self.assertIn("第二回 辞行", chapters)
        self.assertIn("第三回 归雪", chapters)

        call("delete_session", document_id=self.doc_id, session_id=s1["session_id"])
        self.assertEqual(len(call("list_sessions", document_id=self.doc_id)), 1)

    def test_retired_settings_do_not_block_preview_and_endpoint_change_invalidates_confirmation(self):
        question = "铜炉在林知远的经历中起什么作用？"
        with closing(corpus.open_library(self.db_path)) as db:
            db.execute("CREATE TABLE ai_policy_settings (cloud_generation_allowed INTEGER, daily_call_limit INTEGER)")
            db.execute("INSERT INTO ai_policy_settings VALUES (0, 1)")
            engine_settings.record_usage(db, "codex", "demo", "research_turn", 300, "completed")
            engine_settings.save_preferences(db, "openai_compat", "demo-model", None)
            engine_settings.save_compat_config(db, "https://first.example.com/v1", "原端点")
            session = sessions.create_session(db, self.doc_id)
            preview = sessions.prepare_turn_preview(db, self.doc_id, session["session_id"], question)
            self.assertIsNone(preview["engine_error"])
            self.assertEqual(preview["compat_base_url"], "https://first.example.com/v1")
            engine_settings.save_compat_config(db, "https://second.example.com/v1", "新端点")


        request = {"command": "run_turn", "document_id": self.doc_id, "session_id": session["session_id"],
                   "question": question, "preview_id": preview["preview_id"], "authorized": True}
        result = subprocess.run(engine_command("research", self.db_path), input=engine_input(request),
                                capture_output=True, check=True, timeout=5)
        reply = json.loads(result.stdout)
        self.assertEqual(reply["status"], "failure")
        self.assertIn("引擎配置已变化", reply["error"])

    async def test_cross_chapter_verification_and_output_guardrails(self):
        with closing(corpus.open_library(self.db_path)) as db:
            session = sessions.create_session(db, self.doc_id)
            preview = sessions.prepare_turn_preview(
                db, self.doc_id, session["session_id"], "铜炉如何串起林知远的情感变化？", depth="deep",
            )

        second_idx = next(i for i, e in enumerate(preview["excerpts"]) if "周明递过一只旧铜炉" in e["text"])
        third_idx = next(i for i, e in enumerate(preview["excerpts"]) if "取出旧铜炉" in e["text"])

        class FakeModel:
            provider = "codex"
            model = "demo-model"

            async def request(self, instructions, payload, _schema):
                self.last_usage = {"prompt_tokens": 100, "completion_tokens": 35}
                if instructions == sessions.RESEARCH_PROPOSE_PROMPT:
                    return {
                        "summary": "旧铜炉在辞行时作为信物出现，三年后再度摩挲体现其念旧之情。",
                        "limitations": "结论基于已检索到的两处跨章摘录。",
                        "points": [
                            {
                                "claim_type": "explicit_fact",
                                "interpretation": "周明在辞行时将旧铜炉交给林知远。",
                                "excerpt_index": second_idx,
                                "quote": "周明递过一只旧铜炉",
                            },
                            {
                                "claim_type": "attribution",
                                "interpretation": "林知远自叹当年未能回头而如今念旧。",
                                "excerpt_index": third_idx,
                                "quote": "当年未能回头，如今反倒念旧了。",
                            },
                            {
                                "claim_type": "explicit_fact",
                                "interpretation": "虚构的未出现引文。",
                                "excerpt_index": second_idx,
                                "quote": "他把玉佩摔碎在地",
                            },
                        ],
                    }
                return {"supported": [0, 1], "summary_supported": True}

        model = engine_settings.MeteredModel(FakeModel(), self.db_path, "research_turn", self.doc_id)
        outcome = await sessions.execute_research_turn(preview, [], model)
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["attempts"], 2)
        self.assertEqual(outcome["omitted"], 1)
        self.assertEqual(len(outcome["points"]), 2)
        for pt in outcome["points"]:
            self.assertEqual(self.text[pt["start_offset"]:pt["end_offset"]], pt["quote"])

        with closing(corpus.open_library(self.db_path)) as db:
            updated = sessions.persist_turn(db, preview, outcome)
            self.assertEqual(len(updated["turns"]), 1)
            self.assertNotEqual(updated["title"], "新建研究会话")
            md = sessions.render_session_markdown(db, self.doc_id, session["session_id"])
            self.assertIn("周明递过一只旧铜炉", md)
            self.assertIn("原文事实", md)
            self.assertIn("人物言说/视角", md)
            self.assertEqual(engine_settings.usage_summary(db)["today_calls"], 2)
            usage = engine_settings.document_usage_summary(db, self.doc_id)
            self.assertEqual((usage["prompt_tokens"], usage["completion_tokens"]), (200, 70))

    async def test_interrupted_deep_review_keeps_only_verified_batch(self):
        with closing(corpus.open_library(self.db_path)) as db:
            session = sessions.create_session(db, self.doc_id, depth="deep")
            preview = sessions.prepare_turn_preview(
                db, self.doc_id, session["session_id"], "林知远如何看待旧铜炉和约定？",
            )

        quotes = ["林知远站在廊下", "周明递过一只旧铜炉", "林知远在客舍取出旧铜炉"]
        candidates = [{
            "claim_type": "explicit_fact",
            "interpretation": text,
            "excerpt_index": next(item["index"] for item in preview["excerpts"] if quote in item["text"]),
            "quote": quote,
        } for quote, text in zip(quotes, ["已复核观点", "首批被拒观点", "未完成复核观点"])]

        for interruption in ("cancel", "timeout"):
            with self.subTest(interruption=interruption):
                second_batch = asyncio.Event()
                phases = []

                class FakeModel:
                    async def request(self, instructions, payload, _schema):
                        if instructions == sessions.RESEARCH_PROPOSE_PROMPT:
                            return {"summary": "未复核的综合草稿", "limitations": "", "points": candidates}
                        if not payload["summary"]:
                            return {"supported": [0], "summary_supported": False}
                        self_case.assertEqual(len(payload["verified_points"]), 1)
                        second_batch.set()
                        if interruption == "timeout":
                            raise engine_settings.EngineError("引擎调用超时。")
                        await asyncio.Future()

                self_case = self
                model = FakeModel()
                running = asyncio.create_task(sessions.execute_research_turn(
                    preview, [], model, report_phase=phases.append,
                ))
                await asyncio.wait_for(second_batch.wait(), timeout=1)
                if interruption == "cancel":
                    running.cancel()
                outcome = await running
                self.assertEqual(phases, ["generating", "reviewing", "reviewing_remaining"])
                self.assertEqual(outcome["status"], "partial")
                self.assertEqual([point["quote"] for point in outcome["points"]], [quotes[0]])
                self.assertEqual(outcome["omitted"], 2)
                self.assertIn("后续复核未完成", outcome["limitations"])
                with closing(corpus.open_library(self.db_path)) as db:
                    saved = sessions.persist_turn(db, preview, outcome)["turns"][-1]
                    self.assertEqual(saved["status"], "partial")
                    exported = sessions.render_session_markdown(db, self.doc_id, session["session_id"])
                    self.assertIn("中断 · 部分结果", exported)
                    self.assertNotIn("未复核的综合草稿", exported)
                    self.assertNotIn("未完成复核观点", exported)

    async def test_unverified_summary_and_empty_support_are_withheld(self):
        with closing(corpus.open_library(self.db_path)) as db:
            session = sessions.create_session(db, self.doc_id)
            preview = sessions.prepare_turn_preview(db, self.doc_id, session["session_id"], "林知远是否去过江南？")

        class RejectAllModel:
            async def request(self, instructions, _payload, _schema):
                if instructions == sessions.RESEARCH_PROPOSE_PROMPT:
                    return {
                        "summary": "他去过江南。",
                        "limitations": "",
                        "points": [{
                            "claim_type": "explicit_fact",
                            "interpretation": "过度推断。",
                            "excerpt_index": 0,
                            "quote": preview["excerpts"][0]["text"][:10],
                        }],
                    }
                return {"supported": [], "summary_supported": False}

        outcome = await sessions.execute_research_turn(preview, [], RejectAllModel())
        self.assertEqual(outcome["status"], "insufficient_evidence")
        self.assertEqual(outcome["points"], [])
        self.assertIn("暂未找到", outcome["summary"])

    def test_exported_markdown_strips_inline_citation_codes(self):
        with closing(corpus.open_library(self.db_path)) as db:
            session = sessions.create_session(db, self.doc_id)
            preview = sessions.prepare_turn_preview(
                db, self.doc_id, session["session_id"], "旧铜炉代表什么？",
            )
            quote = "周明递过一只旧铜炉"
            start = self.text.index(quote)
            outcome = {
                "turn_id": "t_export_clean",
                "status": "completed",
                "summary": "旧铜炉象征临别约定 [E274] [E276]、[E278] 。",
                "limitations": "仅限于当前段落 [E274]。",
                "points": [{
                    "evidence_id": "E274",
                    "claim_type": "explicit_fact",
                    "interpretation": "周明以旧铜炉相赠 [E274]。",
                    "start_offset": start,
                    "end_offset": start + len(quote),
                    "quote": quote,
                    "quote_hash": hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                }],
                "deliverable": {
                    "sections": [{
                        "heading": "赠炉细节",
                        "content": "临别前周明递过旧铜炉 [E274] [E276] ，并提到江南封冻 [W12]。",
                        "evidence_ids": ["E274", "E276"],
                    }],
                },
                "omitted": 0,
                "attempts": 1,
            }
            sessions.persist_turn(db, preview, outcome)
            md = sessions.render_session_markdown(db, self.doc_id, session["session_id"])
            self.assertIn("旧铜炉象征临别约定。", md)
            self.assertIn("临别前周明递过旧铜炉，并提到江南封冻。", md)
            self.assertIn("#### 观点 1（原文事实）", md)
            self.assertIn(quote, md)
            self.assertNotIn("E274", md)
            self.assertNotIn("E276", md)
            self.assertNotIn("W12", md)


if __name__ == "__main__":
    unittest.main()
