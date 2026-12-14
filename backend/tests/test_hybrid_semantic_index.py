"""混合语义检索索引专项测试（Contextual Chunking + FTS5 BM25F + BLOB 精确点积 + RRF + 增量复用 + 备份）。"""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import backend.tests  # noqa: F401  # 自动挂载四大领域模块目录

import book_sources as bs
import corpus
import hybrid_long_rag as hlr
import llm_wiki_engine as lwe
import research_harness as rh
import semantic_index as sem
import workspace_backup as wb


def _semantic_mock_embed(texts):
    """确定性模拟 8 维语义向量：把“孤独/悲凉”与“残叶/无人扫/荒凉”映射到同一语义轴。"""
    out = []
    for text in texts:
        v = [0.05] * 8
        if any(k in text for k in ("孤独", "悲凉", "荒凉", "残叶", "无人扫", "独倚危楼")):
            v[0] += 1.0
        if any(k in text for k in ("铁匠", "炉火", "长刀", "锤声")):
            v[1] += 1.0
        if any(k in text for k in ("青玉", "玉佩", "古玉", "宝玉")):
            v[2] += 1.0
        if any(k in text for k in ("背叛", "暗算", "密信", "毒酒")):
            v[3] += 1.0
        out.append(v)
    return out


class HybridSemanticIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "library.sqlite3"
        self.text = (
            "第一回 风雪故园\n"
            "林青衣独倚危楼风细细，满院残叶无人扫，心中空落落一片荒凉。\n"
            "白衣少年道：“这块青玉不可示人。”说罢转身隐入松林。\n\n"
            "第二回 铁铺锋芒\n"
            "铁匠铺里炉火熊熊，锤声震耳欲聋，老师傅日夜赶工打造出一口锋利长刀。\n"
            "沈照夜在炉旁静静观看，只问此刀能否斩断铁锁。\n\n"
            "第三回 密室揭秘\n"
            "原来那白衣少年竟是隐姓埋名十年的废太子萧长夜，他手持一封密信，揭露了当年毒酒暗算的真相。\n"
        )
        book_file = self.root / "novel.txt"
        book_file.write_text(self.text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            self.doc_id = corpus.import_document(db, book_file)["document"]["document_id"]
            self.snap = db.execute(
                "SELECT text_hash FROM source_documents WHERE document_id = ?",
                (self.doc_id,),
            ).fetchone()["text_hash"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_external_endpoint_switch_requires_new_vectors(self):
        endpoint_a = "https://first.example/v1"
        endpoint_b = "https://second.example/v1"
        with closing(corpus.open_library(self.db_path)) as db:
            sem.save_embedding_config(db, "openai_compat", "test-model")
            with patch.object(sem, "read_compat_config", return_value={"base_url": endpoint_a, "is_local": False}):
                sem.build_semantic_index(db, self.doc_id, _semantic_mock_embed, expected_external_endpoint=endpoint_a)
            with patch.object(sem, "read_compat_config", return_value={"base_url": endpoint_b, "is_local": False}):
                self.assertEqual(sem.semantic_status(db, self.doc_id)["status"], "incompatible")
                with patch.object(sem, "_embed_passage_texts", wraps=sem._embed_passage_texts) as embed:
                    sem.build_semantic_index(db, self.doc_id, _semantic_mock_embed, expected_external_endpoint=endpoint_b)
                    embed.assert_called_once()
                self.assertEqual(sem.semantic_status(db, self.doc_id)["status"], "ready")

    def test_wiki_keeps_verdict_attached_to_the_reviewed_claim(self):
        anchor = {"start_offset": 0, "end_offset": 6, "quote_hash": "anchor"}
        approved = {**anchor, "proposition": "甲到家。", "verification_status": "supported"}
        candidate = {**anchor, "proposition": "甲在离家二十年后才回到家。", "verification_status": "navigational_candidate"}
        for first, second in ((approved, candidate), (candidate, approved)):
            result = lwe._lw_merge_anchors([first], [second])
            self.assertEqual(
                {item["proposition"]: item["verification_status"] for item in result},
                {item["proposition"]: item["verification_status"] for item in (approved, candidate)},
            )

    def test_fts5_handles_single_char_proper_noun_and_natural_language(self):
        """验证 FTS5 预切 1/2-gram 对单字、专名与含疑问虚词自然语言长句均不发生零命中。"""
        with closing(corpus.open_library(self.db_path)) as db:
            sem.build_semantic_index(db, self.doc_id)

            # 1) 单字检索（「玉」「刀」）
            hit_single = sem.semantic_search(db, self.doc_id, "玉")
            self.assertTrue(hit_single["results"])
            self.assertIn("玉", hit_single["results"][0]["snippet"])

            # 2) 短专名检索（「沈照夜」）
            hit_name = sem.semantic_search(db, self.doc_id, "沈照夜")
            self.assertTrue(hit_name["results"])
            self.assertIn("沈照夜", hit_name["results"][0]["snippet"])

            # 3) 含停用词的自然语言长句（禁止 FTS5 默认 AND 导致零命中）
            hit_nl = sem.semantic_search(db, self.doc_id, "为什么炉火熊熊的铁匠铺要打造长刀")
            self.assertTrue(hit_nl["results"])
            self.assertIn("铁匠铺", hit_nl["results"][0]["snippet"])

    def test_zero_lexical_overlap_dense_blob_and_rrf_fusion(self):
        """验证零字面重合查询可通过 float32 BLOB 精确点积 + RRF 准确命中对应意象段落。"""
        with closing(corpus.open_library(self.db_path)) as db:
            status = sem.build_semantic_index(db, self.doc_id, embed_fn=_semantic_mock_embed)
            self.assertEqual(status["backend"], "local_bge")
            self.assertTrue(status["dense_ready"])
            self.assertEqual(status["vector_dim"], 8)

            # 验证 BLOB 紧凑字节长度 = dim * 4
            blob = db.execute(
                "SELECT vector_blob FROM semantic_chunks WHERE document_id = ? LIMIT 1",
                (self.doc_id,),
            ).fetchone()["vector_blob"]
            self.assertEqual(len(blob), 8 * 4)

            # 零字面重合查询：「主角内心的孤独与悲凉」 vs 原文「独倚危楼风细细，满院残叶无人扫」
            res = sem.semantic_search(db, self.doc_id, "主角内心的孤独与悲凉", embed_fn=_semantic_mock_embed)
            self.assertTrue(res["results"])
            self.assertIn("dense_bge", res["channels"])
            top = res["results"][0]
            self.assertIn("独倚危楼", top["snippet"])
            self.assertEqual(self.text[top["start_offset"]:top["end_offset"]][:12], top["snippet"][:12])

    def test_anti_spoiler_l0_header_and_incremental_l1_chapter_refresh(self):
        """INV-03 / T12：第 1 回切片头绝不泄漏第 3 回才揭晓的真名或全书总纲；Wiki 章回提要触发局部 L1 升级。"""
        with closing(corpus.open_library(self.db_path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS knowledge_entities (
                    entity_id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    snapshot_hash TEXT NOT NULL,
                    name TEXT NOT NULL,
                    aliases_json TEXT NOT NULL,
                    alias_reveals_json TEXT NOT NULL,
                    lifecycle TEXT NOT NULL
                );
            """)
            db.execute("""
                INSERT INTO knowledge_entities (entity_id,document_id,snapshot_hash,name,aliases_json,alias_reveals_json,
                                                lifecycle,entity_kind,role_summary) VALUES (
                    'e1', ?, ?, '萧长夜',
                    '["白衣少年"]',
                    '[{"alias":"白衣少年","reveal_chapter_index":1},{"alias":"萧长夜","reveal_chapter_index":3}]',
                    'active','person',''
                )
            """, (self.doc_id, self.snap))
            lwe.prepare_llm_wiki_tables(db)
            # 插入包含剧透的全书总纲 book_index（严禁拼进第 1 回切片头！）
            lwe.upsert_llm_wiki_page(
                db, self.doc_id, self.snap,
                slug="book_index/overview",
                page_type="book_index",
                title="全书总纲",
                summary="白衣少年真实身份是废太子萧长夜。",
                markdown_body="全书总纲",
                anchors=[],
                verification_tier="navigational_candidate",
                change_note="init",
            )
            db.commit()

            sem.build_semantic_index(db, self.doc_id, embed_fn=_semantic_mock_embed)
            ch1_rows = db.execute("""
                SELECT context_header, header_level, start_offset, end_offset
                FROM semantic_chunks
                WHERE document_id = ? AND chapter LIKE '第一回%'
            """, (self.doc_id,)).fetchall()
            self.assertTrue(ch1_rows)
            for r in ch1_rows:
                self.assertEqual(r["header_level"], "L0")
                self.assertNotIn("萧长夜", r["context_header"])
                self.assertNotIn("废太子", r["context_header"])
                self.assertIn("白衣少年", r["context_header"])

            # 为第 1 回写入 chapter_digest，仅局部刷新第 1 回切片至 L1
            lwe.upsert_llm_wiki_page(
                db, self.doc_id, self.snap,
                slug="chapter_digest/ch-001",
                page_type="chapter_digest",
                title="1. 第一回 风雪故园",
                summary="林青衣故园独守，神秘白衣少年嘱托青玉秘密。",
                markdown_body="章回提要正文",
                anchors=[],
                verification_tier="navigational_candidate",
                change_note="compile ch1",
            )
            ch2_start = self.text.index("第二回")
            refreshed = sem.refresh_chapter_semantic_headers(
                db, self.doc_id, 0, ch2_start, embed_fn=_semantic_mock_embed
            )
            self.assertGreater(refreshed["updated"], 0)
            st = sem.semantic_status(db, self.doc_id)
            self.assertGreater(st["l1_enriched_count"], 0)
            ch1_after = db.execute(
                "SELECT context_header, header_level FROM semantic_chunks WHERE document_id = ? AND chapter LIKE '第一回%' LIMIT 1",
                (self.doc_id,),
            ).fetchone()
            self.assertEqual(ch1_after["header_level"], "L1")
            self.assertIn("嘱托青玉秘密", ch1_after["context_header"])

    def test_append_only_carry_forward_reuses_prefix_vectors(self):
        """T24：追更追加新章且前缀恒等时，前序切片直接复用 vector_blob，不重复编码。"""
        with closing(corpus.open_library(self.db_path)) as db:
            # 构造多切片前序文本（> 900 字，跨越多个 360 字切片）
            long_v1 = (
                "第一回 风雪故园\n"
                + ("林青衣独倚危楼听雪落，檐下冰棱晶莹，满院枯叶无人清扫，心中怅惘难平。" * 14)
                + "\n\n第二回 铁铺锋芒\n"
                + ("铁匠铺内炉火通红，打铁锤声震耳欲聋，老师傅反复锻打一口寒光凛冽的长刀。" * 14)
                + "\n"
            )
            f1 = self.root / "serial_v1.txt"
            f1.write_text(long_v1, encoding="utf-8")
            doc_v1 = corpus.import_document(db, f1)["document"]["document_id"]

            calls_initial = []
            def track_initial(texts):
                calls_initial.extend(texts)
                return _semantic_mock_embed(texts)

            built_v1 = sem.build_semantic_index(db, doc_v1, embed_fn=track_initial)
            self.assertGreaterEqual(built_v1["chunk_count"], 3)
            self.assertEqual(len(calls_initial), built_v1["chunk_count"])

            # 构造前缀 100% 恒等的新追更快照（追加第三回）
            long_v2 = long_v1 + "\n第三回 沧海归帆\n" + ("长风破浪，旧友重逢于东海孤舟之上，共话十年旧事。" * 18) + "\n"
            f2 = self.root / "serial_v2.txt"
            f2.write_text(long_v2, encoding="utf-8")
            doc_v2 = corpus.import_document(db, f2)["document"]["document_id"]

            carried = bs.carry_forward_append_only_snapshot(db, doc_v1, doc_v2)
            self.assertTrue(carried)

            # 对新快照构建索引：前序未变切片应直接复用 BLOB，仅尾部新增切片触发 embed_fn
            calls_incremental = []
            def track_incremental(texts):
                calls_incremental.extend(texts)
                return _semantic_mock_embed(texts)

            built_v2 = sem.build_semantic_index(db, doc_v2, embed_fn=track_incremental)
            self.assertEqual(built_v2["status"], "ready")
            self.assertTrue(built_v2["dense_ready"])
            self.assertGreater(built_v2["chunk_count"], built_v1["chunk_count"])
            self.assertLess(len(calls_incremental), built_v2["chunk_count"] - 1)

    def test_hybrid_long_rag_and_backup_restore_with_fts5_and_blob(self):
        """T23 + Hybrid Long RAG：验证跨章长窗 RAG 打通新版索引，且含 FTS5/BLOB 的书库可完整备份恢复。"""
        with closing(corpus.open_library(self.db_path)) as db:
            sem.build_semantic_index(db, self.doc_id, embed_fn=_semantic_mock_embed)

            # 验证旧 local_tfidf 配置自动归一化为 local_bge
            db.execute(
                "INSERT OR REPLACE INTO semantic_index_configs (id, backend, model, updated_at) VALUES (1, 'local_tfidf', 'local-char-ngram-v1', '2026-01-01T00:00:00+00:00')"
            )
            db.commit()
            self.assertEqual(sem.read_embedding_config(db)["backend"], "local_bge")

            # 验证 hybrid_long_rag 通道 2 正常激活新索引
            manifest = rh.build_single_doc_manifest(db, self.doc_id, 0, len(self.text), "全书")
            doc = manifest.docs[self.doc_id]
            chapters = [
                {"title": r["title"], "start_offset": r["start_offset"]}
                for r in db.execute(
                    "SELECT title, start_offset FROM document_chapters WHERE document_id = ? ORDER BY start_offset",
                    (self.doc_id,),
                ).fetchall()
            ]
            rag_res = hlr.execute_hybrid_long_rag(
                db, doc, self.text, chapters, queries=["青玉"], semantic_query="故园荒凉青玉",
            )
            self.assertTrue(rag_res["ok"])
            self.assertIn("semantic", rag_res["channels_used"])
            self.assertTrue(rag_res["windows"])

        # 验证含 FTS5 虚拟表与 BLOB 的数据库备份与恢复完整可用
        zip_path = self.root / "backup.zip"
        wb.create_backup(self.db_path, zip_path)
        restored_db = self.root / "restored.sqlite3"
        wb.restore_backup(restored_db, zip_path, wb.file_sha256(zip_path))
        with closing(corpus.open_library(restored_db)) as db:
            hits = sem.semantic_search(db, self.doc_id, "铁匠铺打造长刀", embed_fn=_semantic_mock_embed)
            self.assertTrue(hits["results"])
            self.assertIn("铁匠铺", hits["results"][0]["snippet"])

    def test_batch_progress_reporting_and_mid_build_cancellation(self):
        """验证长篇多批次建索引实时上报 chunking/embedding/writing_fts 进度，且批间取消不写入脏索引。"""
        import threading

        # 构造 > 25,000 字长文本，确保跨越多个 64-chunk 编码批次
        long_text = "\n\n".join(
            f"第{i}回 远行记\n" + ("江南春雨绵绵，孤舟泊于渡口，灯火映照青石长街，行人渐稀。" * 25)
            for i in range(1, 42)
        )
        long_file = self.root / "long_novel.txt"
        long_file.write_text(long_text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            long_doc_id = corpus.import_document(db, long_file)["document"]["document_id"]

            # 1) 验证逐批进度递增上报
            events = []
            st = sem.build_semantic_index(
                db, long_doc_id, embed_fn=_semantic_mock_embed, on_progress=events.append
            )
            self.assertGreater(st["chunk_count"], sem.LOCAL_EMBED_BATCH_SIZE)
            phases = [e["phase"] for e in events]
            self.assertEqual(phases[0], "chunking")
            self.assertIn("embedding", phases)
            self.assertEqual(phases[-1], "writing_fts")
            embed_dones = [e["done"] for e in events if e["phase"] == "embedding"]
            self.assertGreaterEqual(len(embed_dones), 3)
            self.assertEqual(embed_dones[-1], st["chunk_count"])

            # 2) 验证批间取消：删除既有索引后在第 1 批结束后触发取消，库中不得遗留半成品索引
            sem.delete_document_semantic_indices(db, long_doc_id)
            db.commit()
            cancel_flag = threading.Event()
            batches_seen = 0

            def cancel_after_first_batch(batch):
                nonlocal batches_seen
                batches_seen += 1
                if batches_seen >= 1:
                    cancel_flag.set()
                return _semantic_mock_embed(batch)

            with self.assertRaises(sem.SemanticCancelledError):
                sem.build_semantic_index(
                    db, long_doc_id, embed_fn=cancel_after_first_batch, cancel_token=cancel_flag
                )
            self.assertEqual(batches_seen, 1)
            self.assertEqual(sem.semantic_status(db, long_doc_id)["status"], "not_built")


if __name__ == "__main__":
    unittest.main()
