import asyncio
import json
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import corpus
import book_sources
import wiki_topics
import engine_settings
import markdown_export
import passage_research as research
import saved_studies
from test_engine_ipc import engine_command, engine_input
from test_passage_research import CorpusFixture


class Model:
    async def request(self, instructions, _data, _schema):
        if instructions == research.PROPOSE:
            return {"points": [{
                "interpretation": "反复折展信纸表现出犹豫。",
                "quote": "他把信折了又展，迟迟没有落笔。",
            }]}
        return {"supported": [0]}


class SavedStudiesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = CorpusFixture(directory.name)
        self.document = self.fixture.document_id
        self.result = asyncio.run(research.interpret(self.fixture.preview, "哪处描写体现犹豫？", Model()))
        self.study_id = self.result["study_id"]
        self.script = "\n".join(Path(module.__file__).read_text(encoding="utf-8")
                                for module in (markdown_export, saved_studies))
        self.command = engine_command(self.fixture.db)

    def call(self, command, **arguments):
        child = subprocess.run(self.command, input=engine_input(self.script, {"command": command, **arguments}),
                               capture_output=True, check=True, timeout=8)
        return json.loads(child.stdout)

    def data(self, command, **arguments):
        reply = self.call(command, **arguments)
        self.assertEqual(reply["status"], "success", reply)
        return reply["data"]

    def test_append_only_carries_study_and_topic_note(self):
        with closing(corpus.open_library(self.fixture.db)) as db:
            saved_studies.save_study(db, self.result)
            topic = wiki_topics.create_topic(db, self.document, "研究专题")
            wiki_topics.add_topic_item(db, self.document, topic["topic_id"], "note", "", "专题札记")
            path = self.fixture.root / "续篇.txt"
            path.write_text(self.fixture.text + "\n\n第二章 续篇\n新正文。", encoding="utf-8")
            revised_id = corpus.import_document(db, path)["document"]["document_id"]
            with db:
                self.assertTrue(book_sources.carry_forward_append_only_snapshot(db, self.document, revised_id))
            detail = saved_studies.get_study(db, revised_id, self.study_id)
            self.assertEqual(detail["points"][0]["quote"], self.result["points"][0]["quote"])
            updated_topic = wiki_topics.get_topic(db, revised_id, topic["topic_id"])
            self.assertEqual(updated_topic["items"][0]["personal_note"], "专题札记")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_recheck_preview_binds_original_scope_question_and_approval(self):
        self.data("save", result=self.result)
        with closing(corpus.open_library(self.fixture.db)) as db:
            preview = research.make_recheck_preview(db, self.document, self.study_id)
            first, last = self.result["start_offset"], self.result["end_offset"]
            self.assertEqual(preview["text"], self.fixture.text[first:last])
            self.assertEqual((preview["selection_start"], preview["selection_end"]), (first, last))
            self.assertEqual(preview["question"], self.result["question"])
            self.assertEqual(preview["recheck_study_id"], self.study_id)
            approved = {
                "preview_id": preview["preview_id"], "authorized": True, "question": preview["question"],
                "start_offset": first, "end_offset": last,
            }
            self.assertEqual(research.validate_approval(preview, approved), self.result["question"])
            for changes in ({"authorized": False}, {"question": "另一个问题"}, {"end_offset": last + 1},
                            {"preview_id": self.result["preview_id"]}):
                with self.assertRaises(engine_settings.EngineError):
                    research.validate_approval(preview, {**approved, **changes})
            with self.assertRaises(engine_settings.EngineError):
                research.make_recheck_preview(db, "另一版本", self.study_id)

            engine_settings.save_preferences(db, "codex", "new-model", "medium")
            changed = research.make_recheck_preview(db, self.document, self.study_id)
            with self.assertRaises(engine_settings.EngineError):
                research.validate_approval(changed, approved)
            with db:
                db.execute("UPDATE source_documents SET text_hash = 'mismatch' WHERE document_id = ?", (self.document,))
            with self.assertRaisesRegex(engine_settings.EngineError, "快照无法校验"):
                research.make_recheck_preview(db, self.document, self.study_id)

    def test_recheck_creates_an_independent_record_and_keeps_no_evidence_results(self):
        parent = {"document_id": self.document, "study_id": self.study_id}
        self.data("save", result=self.result)
        self.data("save_feedback", **parent, point_index=0, category="uncertain", note="私人备注")
        old = self.data("get", **parent)
        with closing(corpus.open_library(self.fixture.db)) as db:
            preview = research.make_recheck_preview(db, self.document, self.study_id)
        new = asyncio.run(research.interpret(preview, preview["question"], Model()))
        self.assertEqual(new["recheck_study_id"], self.study_id)
        self.assertNotEqual(new["study_id"], self.study_id)

        bad = {**new, "study_id": uuid4().hex, "question": "其他问题"}
        self.assertEqual(self.call("save", result=bad)["status"], "failure")
        self.assertEqual(self.call("save", result={**new, "study_id": self.study_id})["status"], "failure")
        self.assertEqual(self.data("get", **parent), old)
        receipt = self.data("save", result=new)
        self.assertEqual(self.data("save", result=new), receipt)
        detail = self.data("get", document_id=self.document, study_id=new["study_id"])
        self.assertEqual(detail["recheck_of"], self.study_id)
        self.assertEqual(detail["points"][0]["quote"], new["points"][0]["quote"])
        self.assertIsNone(self.data("get_evidence", document_id=self.document, study_id=new["study_id"],
                                    point_index=0)["feedback"])
        checked_old = self.data("get", **parent)
        self.assertEqual([item["study_id"] for item in checked_old.pop("rechecks")], [new["study_id"]])
        old.pop("rechecks")
        self.assertEqual(checked_old, old)

        empty = {**new, "study_id": uuid4().hex, "points": [], "omitted": 1}
        self.assertEqual(self.call("save", result={**empty, "recheck_study_id": None})["status"], "failure")
        self.data("save", result=empty)
        path = self.fixture.root / "核查.md"
        self.data("export", document_id=self.document, study_id=empty["study_id"], path=str(path))
        self.assertIn("未找到有充分原文支持的观点", path.read_text(encoding="utf-8"))
        self.assertEqual(self.data("get", document_id=self.document, study_id=empty["study_id"])["points"], [])

    def test_explicit_save_survives_restart_and_keeps_old_version(self):
        self.assertEqual(self.data("list", document_id=self.document), [])
        saved = self.data("save", result=self.result)
        self.assertEqual(saved["study_id"], self.study_id)
        self.fixture.book.write_text("修改过的另一版本。", encoding="utf-8")
        with closing(corpus.open_library(self.fixture.db)) as db:
            newer = corpus.import_document(db, self.fixture.book)["document"]["document_id"]
        self.assertNotEqual(newer, self.document)
        self.assertEqual(self.data("list", document_id=newer), [])
        self.assertEqual(self.call("get", document_id=newer, study_id=self.study_id)["status"], "failure")

        summaries = self.data("list", document_id=self.document)
        self.assertEqual([item["study_id"] for item in summaries], [self.study_id])
        self.assertEqual(summaries[0]["question"], self.result["question"])
        detail = self.data("get", document_id=self.document, study_id=self.study_id)
        point = detail["points"][0]
        self.assertEqual(point["quote"], self.fixture.text[point["start_offset"]:point["end_offset"]])
        self.assertEqual(detail["snapshot_hash"], self.result["snapshot_hash"])
        self.assertEqual((detail["provider"], detail["model"], detail["effort"]), ("codex", "demo", "medium"))
        self.assertNotIn("text", detail)

    def test_concurrent_save_is_idempotent(self):
        with ThreadPoolExecutor(max_workers=4) as workers:
            receipts = list(workers.map(lambda _: self.data("save", result=self.result), range(4)))
        self.assertTrue(all(receipt == receipts[0] for receipt in receipts))
        self.assertEqual(len(self.data("list", document_id=self.document)), 1)

    def test_empty_or_tampered_anchors_are_rejected(self):
        original = self.result["points"][0]
        for points in ([], [{**original, "quote": "原文没有这一句。"}],
                       [{**original, "quote_hash": "invalid"}]):
            with self.subTest(points=points):
                rejected = self.call("save", result={**self.result, "points": points})
                self.assertEqual(rejected["status"], "failure")
        self.assertEqual(self.data("list", document_id=self.document), [])

    def test_unsafe_source_does_not_become_clickable_citation(self):
        self.data("save", result=self.result)
        with closing(corpus.open_library(self.fixture.db)) as db, db:
            db.execute("UPDATE source_documents SET text_hash = ? WHERE document_id = ?", ("mismatch", self.document))
        detail = self.data("get", document_id=self.document, study_id=self.study_id)
        self.assertIsNone(detail["points"][0]["quote"])
        self.assertEqual(detail["points"][0]["interpretation"], self.result["points"][0]["interpretation"])

    def test_evidence_context_uses_the_approved_original_scope(self):
        self.data("save", result=self.result)
        with closing(corpus.open_library(self.fixture.db)) as db, db:
            db.execute("INSERT INTO document_chapters VALUES (?, ?, ?, ?)",
                       (self.document, 0, "第一章", 1))
        target = {"document_id": self.document, "study_id": self.study_id, "point_index": 0}
        evidence = self.data("get_evidence", **target)
        point = self.result["points"][0]
        start, end = point["start_offset"], point["end_offset"]
        self.assertEqual(evidence["point"]["quote"], self.fixture.text[start:end])
        self.assertEqual(evidence["before"], self.fixture.text[max(self.result["start_offset"], start - 72):start])
        self.assertEqual(evidence["after"], self.fixture.text[end:min(self.result["end_offset"], end + 72)])
        self.assertEqual((evidence["document_id"], evidence["filename"], evidence["chapter"]),
                         (self.document, self.fixture.book.name, "第一章"))
        self.assertIsNone(evidence["feedback"])
        self.assertEqual(self.call("get_evidence", **{**target, "point_index": 1})["status"], "failure")
        self.assertEqual(self.call("get_evidence", **{**target, "document_id": "other"})["status"], "failure")

    def test_feedback_keeps_original_study_and_is_available_when_the_quote_is_missing(self):
        self.data("save", result=self.result)
        study = {"document_id": self.document, "study_id": self.study_id}
        target = {**study, "point_index": 0}
        before = self.data("get", **study)
        arguments = {**target, "category": "uncertain", "note": "需要再看人物立场。"}
        saved = self.data("save_feedback", **arguments)
        self.assertEqual(self.data("save_feedback", **arguments), saved)
        self.assertEqual(self.data("get_evidence", **target)["feedback"], saved)
        for changes in ({"category": "unknown"}, {"point_index": 1}, {"document_id": "other"},
                        {"note": "字" * 1001}):
            self.assertEqual(self.call("save_feedback", **{**arguments, **changes})["status"], "failure")
        self.assertEqual(self.data("get", **study), before)
        self.assertEqual(self.data("get_evidence", **target)["feedback"], saved)

        with closing(corpus.open_library(self.fixture.db)) as db, db:
            db.execute("UPDATE source_documents SET text_hash = 'mismatch' WHERE document_id = ?", (self.document,))
        self.data("set_removed", **study, removed=True)
        revised = self.data("save_feedback", **target, category="location", note="原文无法定位")
        evidence = self.data("get_evidence", **target)
        self.assertIsNone(evidence["point"]["quote"])
        self.assertEqual((evidence["before"], evidence["after"]), ("", ""))
        self.assertEqual(evidence["feedback"], revised)
        destination = self.fixture.root / "收藏.md"
        self.data("export", **study, path=str(destination))
        markdown = destination.read_text(encoding="utf-8")
        self.assertIn("原文引文不可用", markdown)
        self.assertNotIn(revised["note"], markdown)

    def test_feedback_export_uses_only_anchors_and_an_explicitly_supplied_description(self):
        self.data("save", result=self.result)
        target = {"document_id": self.document, "study_id": self.study_id, "point_index": 0}
        self.assertEqual(self.call("preview_feedback_export", **target)["status"], "failure")
        stored = self.data("save_feedback", **target, category="support", note="隐私说明，只保存在本机。")
        point = self.result["points"][0]
        preview = self.data("preview_feedback_export", **target)
        self.assertIn(self.study_id, preview["markdown"])
        self.assertIn(self.document, preview["markdown"])
        self.assertIn(self.result["snapshot_hash"], preview["markdown"])
        self.assertIn(point["quote_hash"], preview["markdown"])
        self.assertIn(f"[{point['start_offset']}, {point['end_offset']})", preview["markdown"])
        self.assertIn("反馈类别 · 证据不足", preview["markdown"])
        forbidden = (self.result["question"], point["quote"], point["interpretation"],
                     self.fixture.book.name, "## 说明", stored["note"], "fixture-model")
        for value in forbidden:
            self.assertNotIn(value, preview["markdown"])

        # 引文不可回读时，仍可使用原反馈绑定的坐标和哈希。
        with closing(corpus.open_library(self.fixture.db)) as db, db:
            db.execute("UPDATE source_documents SET text_hash = 'changed' WHERE document_id = ?", (self.document,))
        self.assertEqual(self.data("preview_feedback_export", **target), preview)
        note = "经过脱敏的说明 <img>\n[文字](https://example.invalid)"
        edited = self.data("preview_feedback_export", **target, note=note)
        self.assertNotEqual(edited["preview_id"], preview["preview_id"])
        self.assertIn("&lt;img&gt;", edited["markdown"])
        self.assertIn(r"\[文字\]\(", edited["markdown"])
        self.assertNotIn(stored["note"], edited["markdown"])
        path = self.fixture.root / "脱敏反馈.md"
        self.assertEqual(self.data("export_feedback", **target, note=note, preview_id=edited["preview_id"],
                                   path=str(path)), {"filename": path.name})
        self.assertEqual(path.read_bytes(), edited["markdown"].encode("utf-8"))
        self.assertEqual(self.data("get_evidence", **target)["feedback"], stored)

    def test_stale_or_mismatched_feedback_export_preserves_destination(self):
        self.data("save", result=self.result)
        target = {"document_id": self.document, "study_id": self.study_id, "point_index": 0}
        self.data("save_feedback", **target, category="uncertain", note="需要复核。")
        preview = self.data("preview_feedback_export", **target)
        path = self.fixture.root / "已有反馈.md"
        path.write_text("已有文件", encoding="utf-8")
        export = {**target, "preview_id": preview["preview_id"], "path": str(path)}
        for changes in ({"note": "与预览不符"}, {"document_id": "其他版本"}, {"point_index": 1}):
            self.assertEqual(self.call("export_feedback", **{**export, **changes})["status"], "failure")
            self.assertEqual(path.read_text(encoding="utf-8"), "已有文件")
        self.data("save_feedback", **target, category="location", note="需要复核。")
        self.assertEqual(self.call("export_feedback", **export)["status"], "failure")
        self.assertEqual(path.read_text(encoding="utf-8"), "已有文件")
        current = self.data("preview_feedback_export", **target)
        self.data("export_feedback", **{**export, "preview_id": current["preview_id"]})
        self.assertEqual(path.read_bytes(), current["markdown"].encode("utf-8"))

    def test_remove_and_restore_keep_original_answer_after_restart(self):
        self.data("save", result=self.result)
        arguments = {"document_id": self.document, "study_id": self.study_id}
        removed = self.data("set_removed", **arguments, removed=True)
        self.assertTrue(removed["removed_at"])
        self.assertEqual(self.data("set_removed", **arguments, removed=True), removed)
        self.assertEqual(self.data("list", document_id=self.document), [])
        self.assertEqual(self.data("save", result=self.result)["study_id"], self.study_id)
        archived = self.data("list", document_id=self.document, removed=True)
        self.assertEqual([(row["study_id"], row["removed_at"]) for row in archived],
                         [(self.study_id, removed["removed_at"])])
        self.assertEqual(self.call("set_removed", document_id="other", study_id=self.study_id,
                                   removed=False)["status"], "failure")

        self.assertEqual(self.data("set_removed", **arguments, removed=False), {"removed_at": None})
        self.assertEqual(self.data("set_removed", **arguments, removed=False), {"removed_at": None})
        self.assertEqual(self.data("list", document_id=self.document, removed=True), [])
        self.assertEqual(self.data("get", **arguments)["points"][0]["quote"], self.result["points"][0]["quote"])

    def test_export_includes_verified_quote_and_escapes_user_content(self):
        result = {**self.result, "question": "怎么理解？ <script>例</script> [外部](https://example.invalid)"}
        self.data("save", result=result)
        with closing(corpus.open_library(self.fixture.db)) as db, db:
            db.execute("INSERT INTO document_chapters VALUES (?, ?, ?, ?)",
                       (self.document, 0, "第一章", 1))
        destination = self.fixture.root / "已复核.md"
        arguments = {"document_id": self.document, "study_id": self.study_id, "path": str(destination)}
        self.assertEqual(self.data("export", **arguments), {"filename": "已复核.md"})
        markdown = destination.read_text(encoding="utf-8")
        self.assertIn("## 已复核的 AI 解读", markdown)
        self.assertIn(self.result["snapshot_hash"], markdown)
        self.assertIn(self.result["points"][0]["interpretation"], markdown)
        self.assertIn("> " + self.result["points"][0]["quote"], markdown)
        self.assertIn("引文前最近目录项 · 第一章", markdown)
        self.assertIn("&lt;script&gt;", markdown)
        self.assertNotIn("<script>", markdown)
        self.assertIn(r"\[外部\]\(", markdown)

        with closing(corpus.open_library(self.fixture.db)) as db, db:
            db.execute("UPDATE source_documents SET text_hash = ? WHERE document_id = ?",
                       ("mismatch", self.document))
        self.data("export", **arguments)
        unavailable = destination.read_text(encoding="utf-8")
        self.assertIn("原文引文不可用", unavailable)
        self.assertNotIn(self.result["points"][0]["quote"], unavailable)

    def test_cancelled_file_replacement_leaves_existing_export_intact(self):
        destination = self.fixture.root / "现有.md"
        destination.write_text("已有文件", encoding="utf-8")
        with patch.object(markdown_export.os, "replace", side_effect=OSError("fixture")):
            with self.assertRaises(markdown_export.MarkdownExportError):
                markdown_export.write_markdown(destination, "新内容")
        self.assertEqual(destination.read_text(encoding="utf-8"), "已有文件")
        self.assertEqual(list(self.fixture.root.glob(".subtext-export-*")), [])

    def test_wrong_format_and_version_leave_destination_untouched(self):
        self.data("save", result=self.result)
        for document_id, filename in ((self.document, "无效.txt"), ("other", "其他版本.md")):
            with self.subTest(filename=filename):
                destination = self.fixture.root / filename
                response = self.call("export", document_id=document_id, study_id=self.study_id,
                                     path=str(destination))
                self.assertEqual(response["status"], "failure")
                self.assertFalse(destination.exists())
