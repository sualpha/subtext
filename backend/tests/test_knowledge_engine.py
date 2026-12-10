import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import corpus
import knowledge_engine as ke


class KnowledgeEngineTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.book = self.root / "雪夜.txt"
        self.text = (
            "第一回 初雪\n"
            "林知远号雪樵，站在长廊下对周明说道：“此去北地路遥。”\n"
            "坊间传闻北关早已封道。夜里林知远梦见旧铜炉裂开。\n"
        )
        self.book.write_text(self.text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            doc = corpus.import_document(db, self.book)["document"]
            self.doc_id = doc["document_id"]
            self.text_hash = db.execute(
                "SELECT text_hash FROM source_documents WHERE document_id = ?", (self.doc_id,)
            ).fetchone()["text_hash"]

    def test_unified_commit_rejects_ungrounded_claims_and_merges_with_stale_invalidation(self):
        proposal = {
            "entities": [
                {
                    "name": "林知远",
                    "aliases": ["知远"],
                    "role_summary": "远行赴北地的文人",
                    "facts": [
                        {
                            "claim_type": "explicit_fact",
                            "content": "林知远号雪樵，站在长廊下。",
                            "quote": "林知远号雪樵，站在长廊下",
                        },
                        {
                            "claim_type": "interpretation",
                            "content": "梦境折射其内心的不安。",
                            "quote": "夜里林知远梦见旧铜炉裂开。",
                        },
                        {
                            "claim_type": "explicit_fact",
                            "content": "虚构的未出现引文",
                            "quote": "他骑马跃过黄河",
                        },
                    ],
                },
                {
                    "name": "雪樵",
                    "aliases": [],
                    "role_summary": "号称",
                    "facts": [
                        {
                            "claim_type": "explicit_fact",
                            "content": "原文提及雪樵之号。",
                            "quote": "林知远号雪樵",
                        },
                    ],
                },
            ],
            "relationships": [
                {
                    "source_name": "林知远",
                    "target_name": "周明",
                    "relation_kind": "alliance",
                    "label": "临行对话友人",
                    "narrative_stage": "第一回",
                    "claim_type": "explicit_fact",
                    "content": "林知远在长廊下向周明话别。",
                    "quote": "站在长廊下对周明说道：“此去北地路遥。”",
                }
            ],
            "events": [
                {
                    "title": "北关封道传闻",
                    "summary": "坊间传闻北关已经封道。",
                    "event_kind": "rumor",
                    "time_label": "初雪之日",
                    "story_order_hint": 0,
                    "location": "北关",
                    "participants": [],
                    "quote": "坊间传闻北关早已封道。",
                },
                {
                    "title": "梦见旧铜炉裂开",
                    "summary": "林知远夜里梦见旧铜炉裂开。",
                    "event_kind": "dream",
                    "time_label": "夜里",
                    "story_order_hint": 2,
                    "location": "长廊客舍",
                    "participants": ["林知远"],
                    "quote": "夜里林知远梦见旧铜炉裂开。",
                },
            ],
        }

        with closing(corpus.open_library(self.db_path)) as db:
            receipt = ke.commit_knowledge_proposal(
                db, self.doc_id, proposal,
                source_kind="private_on_demand", coverage_label="测试范围",
                scope_start=0, scope_end=len(self.text),
                license_note="私有测试", provider="codex", model="demo",
            )
            self.assertEqual(receipt["grounded_count"], 6)
            self.assertEqual(receipt["rejected_count"], 1)

            world = ke.get_narrative_world(db, self.doc_id)
            names = {e["name"]: e for e in world["entities"]}
            self.assertIn("林知远", names)
            self.assertIn("雪樵", names)
            self.assertEqual(len(names["林知远"]["facts"]), 1)
            self.assertEqual(len(names["林知远"]["interpretations"]), 1)
            self.assertEqual(len(world["relationships"]), 1)
            self.assertEqual([e["event_kind"] for e in world["events"]], ["rumor", "dream"])
            self.assertIsNone(world["events"][0]["story_order_hint"])

            # 合并「雪樵」入「林知远」，验证 INV-05 历史记录与依赖失效标记 stale。
            ke.merge_entities(
                db, self.doc_id, names["雪樵"]["entity_id"], names["林知远"]["entity_id"],
                "第一回明言林知远号雪樵",
            )
            after_merge = ke.get_narrative_world(db, self.doc_id)
            lin = next(e for e in after_merge["entities"] if e["name"] == "林知远")
            self.assertIn("雪樵", lin["aliases"])
            self.assertTrue(any(a["lifecycle"] == "stale" for a in lin["facts"]))
            self.assertEqual(len(after_merge["revisions"]), 1)

            # 通过本地审阅闸门重新激活有原文证据的 stale 断言。
            stale_assertion = next(a for a in lin["facts"] if a["lifecycle"] == "stale")
            reactivated = ke.review_assertion(db, self.doc_id, stale_assertion["assertion_id"], "reactivate")
            self.assertEqual(reactivated["lifecycle"], "active")

            # 拆分身份（INV-05）：仅迁移显式选中的断言且标为 stale，不盲目转发其余旧断言。
            split_res = ke.split_entity(
                db, self.doc_id, lin["entity_id"], "雪樵居士",
                [stale_assertion["assertion_id"]],
                "重新核查发现两处称呼可能分属不同人物",
            )
            after_split = ke.get_narrative_world(db, self.doc_id)
            split_ent = next(e for e in after_split["entities"] if e["entity_id"] == split_res["new_entity_id"])
            self.assertEqual(split_ent["name"], "雪樵居士")
            self.assertEqual(len(split_ent["facts"]), 1)
            self.assertEqual(split_ent["facts"][0]["lifecycle"], "stale")
            self.assertEqual(split_ent["interpretations"], [])
            self.assertEqual(len(after_split["revisions"]), 2)

    def test_curated_bundle_enforces_license_and_snapshot_hash(self):
        bundle_file = self.root / "curated.json"
        bundle_file.write_text(json.dumps({
            "bundle_version": 1,
            "source_edition": "测试公版校本",
            "license_note": "CC0 测试",
            "expected_text_hash": "0" * 64,
            "entities": [],
        }), encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            with self.assertRaisesRegex(ke.KnowledgeError, "SHA-256"):
                ke.import_curated_bundle(db, self.doc_id, bundle_file)

            bundle_file.write_text(json.dumps({
                "bundle_version": 1,
                "source_edition": "测试公版校本",
                "license_note": "CC0 测试",
                "expected_text_hash": self.text_hash,
                "entities": [{
                    "name": "林知远",
                    "aliases": ["雪樵"],
                    "role_summary": "测试人物",
                    "facts": [{"claim_type": "explicit_fact", "content": "号雪樵", "quote": "林知远号雪樵"}],
                }],
            }, ensure_ascii=False), encoding="utf-8")
            res = ke.import_curated_bundle(db, self.doc_id, bundle_file)
            self.assertEqual(res["grounded_count"], 1)

            verification = db.execute("SELECT verification FROM knowledge_assertions").fetchone()[0]
            self.assertEqual(verification, "unverified")
            corpus.delete_document(db, self.doc_id)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM knowledge_assertions").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
