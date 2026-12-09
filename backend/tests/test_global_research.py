import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import corpus
import engine_settings
import global_research as gr


class GlobalResearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.w1 = self.root / "雪夜第一部.txt"
        self.w2 = self.root / "雪夜第二部.txt"
        self.ref = self.root / "评点.md"
        self.w1.write_text("第一回 初雪\n林知远望雪独坐，说道：“寒雪映灯。”\n", encoding="utf-8")
        self.w2.write_text("第一回 归雪\n林知远在孤舟听雪，叹道：“江雪未停。”\n", encoding="utf-8")
        self.ref.write_text("# 评点摘录\n学者认为二部皆以雪景写孤寂心境。\n", encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            self.doc1 = corpus.import_document(db, self.w1)["document"]["document_id"]
            self.doc2 = corpus.import_document(db, self.w2)["document"]["document_id"]
            engine_settings.save_preferences(db, "codex", "demo", "medium")

    def test_external_references_require_attribution_and_stay_isolated_from_corpus(self):
        with closing(corpus.open_library(self.db_path)) as db:
            with self.assertRaisesRegex(gr.GlobalResearchError, "作者"):
                gr.import_external_reference(db, self.ref, author="", source_edition="甲版", license_note="自用")

            imported = gr.import_external_reference(
                db, self.ref,
                title="雪景意象评点", ref_kind="commentary",
                author="某学者", source_edition="2024 学术整理本",
                license_note="个人合法购入授权学习使用",
                applicable_scope="意象考据参考",
                linked_document_ids=[self.doc1, self.doc2],
            )
            self.assertEqual(imported["source_layer"], "external_opinion")
            self.assertEqual(len(imported["linked_works"]), 2)
            # 外部资料绝不混入原著 source_documents。
            self.assertEqual(len(corpus.list_documents(db)), 2)

            found = gr.search_external_reference(db, imported["ref_id"], "孤寂")
            self.assertEqual(len(found["matches"]), 1)
            gr.set_reference_link(db, imported["ref_id"], self.doc2, False)
            self.assertEqual(len(gr.list_external_references(db, self.doc2)), 0)
            self.assertEqual(len(gr.list_external_references(db, self.doc1)), 1)

    async def test_study_group_unified_multi_work_and_reference_qa(self):
        with closing(corpus.open_library(self.db_path)) as db:
            ref = gr.import_external_reference(
                db, self.ref,
                title="雪夜评点", ref_kind="commentary",
                author="某学者", source_edition="2024 整理本",
                license_note="个人学习使用",
            )
            group = gr.save_study_group(
                db,
                name="雪夜系列与评点",
                description="多卷原著与外部评点同组提问",
                document_ids=[self.doc1, self.doc2],
                ref_ids=[ref["ref_id"]],
            )
            self.assertEqual(len(group["works"]), 2)
            self.assertEqual(len(group["references"]), 1)
            self.assertEqual(len(gr.list_study_groups(db)), 1)

            preview = gr.preview_cross_work(
                db,
                [],
                "梳理林知远在第一部到第二部中的雪景心境，并结合评点说明",
                focus_keywords="雪",
                group_id=group["group_id"],
            )
            self.assertIsNone(preview["engine_error"])
            self.assertEqual(preview["group_name"], "雪夜系列与评点")
            self.assertEqual(len(preview["works"]), 2)
            self.assertEqual(len(preview["references"]), 1)

        class FakeGroupQAModel:
            async def request(self, instructions, _payload, _schema):
                if instructions == gr.GROUP_QA_PROPOSE_PROMPT:
                    return {
                        "summary": "两部原著以雪景映衬林知远心境变化，外部评点将其概括为孤寂意境。",
                        "limitations": "仅基于当前检索摘录。",
                        "points": [{
                            "dimension": "雪景与心境演变",
                            "analysis": "第一部写室内望雪，第二部写孤舟听雪，评点指出二部皆借雪景抒发孤寂。",
                            "citations": [
                                {"source_kind": "work", "source_index": 0, "excerpt_index": 0, "quote": "林知远望雪独坐"},
                                {"source_kind": "work", "source_index": 1, "excerpt_index": 0, "quote": "林知远在孤舟听雪"},
                                {"source_kind": "reference", "source_index": 0, "excerpt_index": 0, "quote": "学者认为二部皆以雪景写孤寂心境"},
                            ],
                        }],
                    }
                return {"supported": [0], "summary_supported": True}

        outcome = await gr.execute_cross_work(preview, FakeGroupQAModel())
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(len(outcome["points"][0]["citations"]), 3)
        kinds = [c["source_kind"] for c in outcome["points"][0]["citations"]]
        self.assertEqual(kinds, ["work", "work", "reference"])

        with closing(corpus.open_library(self.db_path)) as db:
            report = gr.persist_cross_work_report(db, preview, outcome)
            self.assertEqual(report["group_id"], group["group_id"])
            self.assertEqual(len(gr.list_cross_work_reports(db, group_id=group["group_id"])), 1)
            # 实时引文校验应同时恢复原著与外部考据文本
            self.assertEqual(report["points"][0]["citations"][2]["quote"], "学者认为二部皆以雪景写孤寂心境")
            md = gr.render_cross_work_markdown(db, report["report_id"])
            self.assertIn("[原著]", md)
            self.assertIn("[外部考据]", md)
            self.assertIn("学者认为二部皆以雪景写孤寂心境", md)

            gr.delete_study_group(db, group["group_id"])
            self.assertEqual(len(gr.list_study_groups(db)), 0)
            # 删除分组后历史问答仍保留
            self.assertEqual(len(gr.list_cross_work_reports(db)), 1)


if __name__ == "__main__":
    unittest.main()
