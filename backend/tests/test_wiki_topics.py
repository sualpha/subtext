import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import corpus
import hashlib
import wiki_topics as wt


class WikiAndTopicsTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.book = self.root / "雪夜.txt"
        self.text = "第一回 初雪\n林知远站在廊下，望着细雪。\n第二回 辞行\n周明赠以旧铜炉。\n"
        self.book.write_text(self.text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            self.doc_id = corpus.import_document(db, self.book)["document"]["document_id"]
            # Older libraries may still contain these tables. They remain readable.
            snap = db.execute("SELECT text_hash FROM source_documents WHERE document_id=?", (self.doc_id,)).fetchone()[0]
            self.entity_id, self.assertion_id = "legacy-entity", "legacy-claim"
            db.executescript("""
                CREATE TABLE knowledge_assertions (
                    assertion_id TEXT PRIMARY KEY, document_id TEXT, subject_kind TEXT, subject_id TEXT,
                    verification TEXT, updated_at TEXT, revision INTEGER, lifecycle TEXT, scope_label TEXT,
                    claim_type TEXT, attribution TEXT, content TEXT
                );
                CREATE TABLE knowledge_evidence_links (
                    assertion_id TEXT, start_offset INTEGER, end_offset INTEGER,
                    quote_hash TEXT, chapter TEXT, stance TEXT
                );
            """)
            quote = "林知远站在廊下，望着细雪。"
            start = self.text.index(quote)
            with db:
                db.execute("""INSERT INTO knowledge_entities
                    (entity_id,document_id,snapshot_hash,name,aliases_json,entity_kind,role_summary,lifecycle)
                    VALUES (?,?,?,'林知远','["知远"]','person','主人公','active')""",
                    (self.entity_id,self.doc_id,snap))
                db.execute("""INSERT INTO knowledge_assertions
                    VALUES (?,?,'entity',?,'supported','',1,'active','测试范围','explicit_fact','','站在廊下望雪。')""",
                    (self.assertion_id,self.doc_id,self.entity_id))
                db.execute("INSERT INTO knowledge_evidence_links VALUES (?,?,?,?,'第一回','support')",
                           (self.assertion_id,start,start+len(quote),hashlib.sha256(quote.encode()).hexdigest()))

    def test_wiki_card_detects_revision_drift_and_preserves_old_versions(self):
        with closing(corpus.open_library(self.db_path)) as db:
            v1 = wt.generate_wiki_card(db, self.doc_id, "entity", self.entity_id)
            self.assertEqual(v1["version"], 1)
            self.assertEqual(v1["drift_status"], "up_to_date")
            self.assertEqual(v1["content"]["sections"][1]["entries"][0]["evidence"][0]["quote"], "林知远站在廊下，望着细雪。")

            # 修订底层断言为 contested 后，知识卡必须检测出漂移并提示待复核（FR-11 / U15）。
            db.execute("UPDATE knowledge_assertions SET verification='contested' WHERE assertion_id=?", (self.assertion_id,))
            cards = wt.list_wiki_cards(db, self.doc_id)
            self.assertEqual(cards[0]["drift_status"], "needs_review")
            self.assertTrue(cards[0]["drift_reasons"])

            # 刷新生成 v2，旧版 v1 保持独立可查，不静默覆盖。
            v2 = wt.generate_wiki_card(db, self.doc_id, "entity", self.entity_id)
            self.assertEqual(v2["version"], 2)
            self.assertEqual(v2["drift_status"], "up_to_date")
            self.assertEqual(len(v2["versions"]), 2)
            old_v1 = wt.get_wiki_card(db, self.doc_id, v1["card_id"])
            self.assertEqual(old_v1["version"], 1)
            md = wt.render_wiki_card_markdown(db, self.doc_id, v2["card_id"])
            self.assertIn("林知远站在廊下，望着细雪。", md)

    def test_tagged_research_topics_link_wiki_cards_and_preserve_personal_separation(self):
        with closing(corpus.open_library(self.db_path)) as db:
            v1 = wt.generate_wiki_card(db, self.doc_id, "entity", self.entity_id)
            topic = wt.create_topic(db, self.doc_id, "雪夜人物专题", ["人物", "意象"], "开篇望雪确立全书基调。")
            topic = wt.add_topic_item(db, self.doc_id, topic["topic_id"], "wiki_card", v1["card_id"], "重点核查林知远初登场")
            topic = wt.add_topic_item(db, self.doc_id, topic["topic_id"], "note", "", "私人批语：与后文铜炉意象形成对照。")
            self.assertEqual(len(topic["items"]), 2)
            self.assertEqual(len(wt.list_topics(db, self.doc_id, tag_filter="意象")), 1)
            self.assertEqual(len(wt.list_topics(db, self.doc_id, tag_filter="不存在")), 0)

            db.execute("UPDATE knowledge_assertions SET lifecycle='stale' WHERE assertion_id=?", (self.assertion_id,))
            refreshed = wt.get_topic(db, self.doc_id, topic["topic_id"])
            self.assertTrue(refreshed["items"][0]["revision_hint"])
            md = wt.render_topic_markdown(db, self.doc_id, topic["topic_id"])
            self.assertIn("个人专题论述", md)
            self.assertIn("私人批语", md)


if __name__ == "__main__":
    unittest.main()
