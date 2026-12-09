"""Subtext 架构不变量（INV-01–INV-18）与技术评测验收套件（EVAL PLAN T01–T24）。"""

import asyncio
import json
import sqlite3
import unittest
import zipfile
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import corpus
import curated_bundle_tool as cbt
import engine_settings as engine
import global_research as gr
import knowledge_engine as ke
import research_sessions as rs
import semantic_index as sem
import wiki_topics as wt
import workspace_backup as backup


class EvalInvariantsAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.book_a = self.root / "作品甲.txt"
        self.book_b = self.root / "作品乙.txt"
        self.text_a = (
            "第一回 初雪\n"
            "林知远站在长廊下，对周明说：“我从未去过江南。”\n"
            "坊间传闻北关已经封道。夜里林知远梦见旧铜炉裂开。\n"
            "第二回 重逢\n"
            "三年后大雪又至，林知远在客舍取出旧铜炉，神色平静。\n"
        )
        self.text_b = (
            "第一回 初雪\n"
            "林知远在江南画舫独酌，望着湖面微雪。\n"
        )
        self.book_a.write_text(self.text_a, encoding="utf-8")
        self.book_b.write_text(self.text_b, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            self.doc_a = corpus.import_document(db, self.book_a)["document"]["document_id"]
            self.doc_b = corpus.import_document(db, self.book_b)["document"]["document_id"]
            self.hash_a = db.execute(
                "SELECT text_hash FROM source_documents WHERE document_id = ?", (self.doc_a,)
            ).fetchone()["text_hash"]

    def test_T01_T22_semantic_vector_isolation_and_index_rebuild_preserves_anchors(self):
        """T01 / T22 / INV-01 / INV-02 / INV-15 / INV-16：不同模型向量空间隔离，重建索引不破坏原文坐标。"""
        with closing(corpus.open_library(self.db_path)) as db:
            st0 = sem.semantic_status(db, self.doc_a)
            self.assertEqual(st0["status"], "not_built")

            built = sem.build_semantic_index(db, self.doc_a)
            self.assertEqual(built["status"], "ready")
            self.assertGreater(built["chunk_count"], 0)

            res = sem.semantic_search(db, self.doc_a, "旧铜炉与大雪重逢")
            self.assertTrue(res["results"])
            self.assertIn("精确搜索", res["disclaimer"])  # 核对本机混合检索的诚实边界说明。
            top = res["results"][0]
            self.assertEqual(self.text_a[top["start_offset"]:top["end_offset"]][:10], top["snippet"][:10])

            # 切换至另一向量模型后，严禁静默混用旧空间向量（T22）。
            sem.save_embedding_config(db, "openai_compat", "nomic-embed-text")
            st_incompat = sem.semantic_status(db, self.doc_a)
            self.assertEqual(st_incompat["status"], "incompatible")
            with self.assertRaisesRegex(sem.SemanticError, "不兼容"):
                sem.semantic_search(db, self.doc_a, "大雪")

            # T21：只有用户按界面显示的端点发起操作，才会调用远程向量服务。
            with patch.object(engine, "load_api_key", return_value="sk-fake"):
                engine.save_compat_config(db, "https://api.example.com/v1", "远程向量")
                shown = sem.semantic_status(db, self.doc_a)["external_endpoint"]
                self.assertEqual(shown, "https://api.example.com/v1")
                with patch.object(sem, "openai_compat_embed") as request:
                    with self.assertRaisesRegex(sem.SemanticError, "刷新语义检索"):
                        sem.build_semantic_index(db, self.doc_a)
                    with self.assertRaisesRegex(sem.SemanticError, "刷新语义检索"):
                        sem.semantic_search(db, self.doc_a, "大雪",
                                            expected_external_endpoint="https://old.example.com/v1")
                    request.assert_not_called()

            # 切回本机默认向量，重建目录与重建语义索引后，原文精确读取与坐标完全不变（T01 / INV-16）。
            sem.save_embedding_config(db, "local_tfidf")
            corpus.rebuild_catalog(db, self.doc_a, pattern=r"^第.+回")
            sem.build_semantic_index(db, self.doc_a)
            page = corpus.read_page(db, self.doc_a, 0)
            self.assertEqual(page["text"], self.text_a)

    def test_T22_embedding_tokens_are_recorded_only_for_the_selected_snapshot(self):
        def endpoint(request, **_options):
            texts = json.loads(request.data)["input"]
            reply = {"data": [{"index": i, "embedding": [1.0, 0.0]} for i in range(len(texts))]}
            if texts != ["铜炉"]:
                reply["usage"] = {"prompt_tokens": 32, "total_tokens": 32}
            return BytesIO(json.dumps(reply).encode("utf-8"))

        with closing(corpus.open_library(self.db_path)) as db:
            sem.build_semantic_index(db, self.doc_a)
            self.assertEqual(engine.document_usage_summary(db, self.doc_a)["calls"], 0)
            engine.save_compat_config(db, "https://vector.example.com/v1", "向量测试")
            sem.save_embedding_config(db, "openai_compat", "demo-embedding")
            shown = sem.semantic_status(db, self.doc_a)["external_endpoint"]
            with patch.object(sem, "load_api_key", return_value=None), \
                 patch.object(engine.urllib.request, "urlopen", side_effect=endpoint):
                sem.build_semantic_index(db, self.doc_a, expected_external_endpoint=shown)
                sem.semantic_search(db, self.doc_a, "铜炉", expected_external_endpoint=shown)
            self.assertEqual(engine.document_usage_summary(db, self.doc_a), {
                "document_id": self.doc_a, "calls": 2, "prompt_tokens": 32,
                "completion_tokens": 0, "unknown_calls": 1,
            })
            self.assertEqual(engine.document_usage_summary(db, self.doc_b)["calls"], 0)
            self.assertEqual(engine.usage_summary(db)["today_calls"], 2)

    def test_import_index_stays_local_and_reuses_existing_snapshot_index(self):
        with closing(corpus.open_library(self.db_path)) as db:
            engine.save_compat_config(db, "https://vector.example.com/v1", "远端测试")
            sem.save_embedding_config(db, "openai_compat", "test-vector")
            with patch.object(sem, "openai_compat_embed") as external:
                status = sem.ensure_local_semantic_index(db, self.doc_a)
                first_id = db.execute("SELECT index_id FROM semantic_indices").fetchone()[0]
                self.assertEqual(sem.ensure_local_semantic_index(db, self.doc_a), status)
                external.assert_not_called()
            self.assertEqual(db.execute("SELECT index_id FROM semantic_indices").fetchone()[0], first_id)
            self.assertEqual(status["backend"], "local_bge")
            self.assertEqual(status["status"], "ready")
            self.assertEqual(sem.read_embedding_config(db)["backend"], "openai_compat")
            self.assertEqual(engine.document_usage_summary(db, self.doc_a)["calls"], 0)
            sem.save_embedding_config(db, "local_bge")
            self.assertTrue(sem.semantic_search(db, self.doc_a, "铜炉")["results"])

    def test_T05_T06_grounding_closure_same_source_dedup_and_stale_assessment_rejection(self):
        """T05 / T06 / INV-10 / INV-13 / INV-14：拦截循环自证、同源重复计权与陈旧评估提交。"""
        # T05: A 仅由 B 支持、B 仅由 A 支持（无原始接地）必须被拦截；C 有原文接地、D 由 C 支持则合法。
        grounded = ke.validate_grounding_closure([
            {"id": "A", "grounded": False, "supports_from": ["B"]},
            {"id": "B", "grounded": False, "supports_from": ["A"]},
            {"id": "C", "grounded": True, "supports_from": []},
            {"id": "D", "grounded": False, "supports_from": ["C"]},
        ])
        self.assertEqual(grounded, {"C", "D"})
        self.assertNotIn("A", grounded)
        self.assertNotIn("B", grounded)

        # T05: 同源证据去重。
        deduped = ke.deduplicate_evidence_anchors([
            {"start_offset": 10, "end_offset": 20, "quote_hash": "abc"},
            {"start_offset": 10, "end_offset": 20, "quote_hash": "abc"},
            {"start_offset": 30, "end_offset": 40, "quote_hash": "def"},
        ])
        self.assertEqual(len(deduped), 2)

        # T06: 评估绑定旧快照哈希时拒绝提交。
        with closing(corpus.open_library(self.db_path)) as db:
            with self.assertRaisesRegex(ke.KnowledgeError, "陈旧评估"):
                ke.commit_knowledge_proposal(
                    db, self.doc_a,
                    {"entities": [{"name": "林知远", "facts": [{"claim_type": "explicit_fact", "content": "望雪", "quote": "林知远站在长廊下"}]}]},
                    source_kind="private_on_demand", coverage_label="测试",
                    scope_start=0, scope_end=len(self.text_a),
                    license_note="测试", provider="codex",
                    expected_snapshot_hash="0" * 64,
                )

    def test_T08_T14_T20_version_isolation_task_routing_without_silent_cloud_fallback(self):
        """T08 / T14 / T20 / INV-03 / INV-04：同名角色跨版本隔离；任务路由失败不静默降级至云端模型。"""
        with closing(corpus.open_library(self.db_path)) as db:
            # T08: 两个版本中都有「林知远」，各自独立实体，互不串扰。
            ke.commit_knowledge_proposal(
                db, self.doc_a,
                {"entities": [{"name": "林知远", "facts": [{"claim_type": "attribution", "content": "自称从未去过江南", "attribution": "林知远", "quote": "我从未去过江南。"}]}]},
                source_kind="private_on_demand", coverage_label="甲版",
                scope_start=0, scope_end=len(self.text_a), license_note="测试", provider="codex",
            )
            ke.commit_knowledge_proposal(
                db, self.doc_b,
                {"entities": [{"name": "林知远", "facts": [{"claim_type": "explicit_fact", "content": "在江南画舫独酌", "quote": "林知远在江南画舫独酌"}]}]},
                source_kind="private_on_demand", coverage_label="乙版",
                scope_start=0, scope_end=len(self.text_b), license_note="测试", provider="codex",
            )
            world_a = ke.get_narrative_world(db, self.doc_a)
            world_b = ke.get_narrative_world(db, self.doc_b)
            self.assertNotEqual(world_a["entities"][0]["entity_id"], world_b["entities"][0]["entity_id"])
            self.assertEqual(world_a["entities"][0]["facts"][0]["claim_type"], "attribution")
            self.assertEqual(world_b["entities"][0]["facts"][0]["claim_type"], "explicit_fact")

            # T14: 不同版本会话严格隔离。
            s_a = rs.create_session(db, self.doc_a, title="甲版会话")
            s_b = rs.create_session(db, self.doc_b, title="乙版会话")
            self.assertEqual([s["session_id"] for s in rs.list_sessions(db, self.doc_a)], [s_a["session_id"]])
            self.assertEqual([s["session_id"] for s in rs.list_sessions(db, self.doc_b)], [s_b["session_id"]])

            # T20: 按任务路由至 openai_compat 但未填模型时，严禁静默回退到首选的 codex 云端引擎！
            engine.save_preferences(db, "codex", "demo-codex", "medium")
            engine.save_task_routing(db, {
                "research": {"provider": "openai_compat", "model": None, "effort": None},
                "extraction": {"provider": None, "model": None, "effort": None},
                "verification": {"provider": "workbuddy", "model": "wb-check", "effort": None},
            })
            with self.assertRaisesRegex(engine.EngineError, "不会静默回退"):
                engine.resolve_task_profile(db, "research")
            self.assertEqual(engine.resolve_task_profile(db, "extraction")["provider"], "codex")
            self.assertEqual(engine.resolve_task_profile(db, "verification")["provider"], "workbuddy")

    def test_T15_T23_backup_excludes_keys_and_preserves_new_tables(self):
        """T15 / T23：备份排除凭据并完整保留知识库/Wiki/专题/外部考据，恢复后可访问。"""
        ref_file = self.root / "考据.txt"
        ref_file.write_text("学者考证此回作于冬至。", encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            sem.build_semantic_index(db, self.doc_a)
            wt.create_topic(db, self.doc_a, "江南争议专题", ["版本"], "对比甲乙二本差异")
            gr.import_external_reference(
                db, ref_file, author="某学者", source_edition="2025刊", license_note="个人合法学习",
                linked_document_ids=[self.doc_a],
            )

        archive = self.root / "full-eval-backup.zip"
        backup.create_backup(self.db_path, archive)
        restored_db = self.root / "migrated" / "library.sqlite3"
        info = backup.inspect_backup(restored_db, archive)
        backup.restore_backup(restored_db, archive, info["archive_sha256"])

        with closing(sqlite3.connect(restored_db)) as db:
            db.row_factory = sqlite3.Row
            self.assertEqual(len(wt.list_topics(db, self.doc_a)), 1)
            self.assertEqual(len(gr.list_external_references(db, self.doc_a)), 1)
            self.assertEqual(sem.semantic_status(db, self.doc_a)["status"], "ready")

    async def test_T02_T03_T09_counterfactual_attribution_output_boundary_and_separate_verifier_routing(self):
        """T02 / T03 / T09 / T20 / INV-17 / INV-18：反事实/无依据拦截、言说与事实分离、超边界摘要撤回及独立复核模型分工。"""
        with closing(corpus.open_library(self.db_path)) as db:
            engine.save_preferences(db, "codex", "research-m", "medium")
            engine.save_task_routing(db, {
                "research": {"provider": "codex", "model": "research-m", "effort": "high"},
                "extraction": {"provider": "codex", "model": "extract-m", "effort": None},
                "verification": {"provider": "workbuddy", "model": "verify-m", "effort": None},
            })
            session = rs.create_session(db, self.doc_a, title="反事实与边界测试")
            preview = rs.prepare_turn_preview(db, self.doc_a, session["session_id"], "林知远是否去过江南？")
            self.assertEqual(preview["provider"], "codex")
            self.assertEqual(preview["model"], "research-m")
            self.assertEqual(preview["verify_provider"], "workbuddy")
            self.assertEqual(preview["verify_model"], "verify-m")

            class FakePrimary:
                def __init__(self, reply):
                    self.reply = reply
                    self.calls = 0
                    self.tokens_reported = True
                    self.prompt_tokens = 120
                    self.completion_tokens = 45

                async def request(self, instructions, payload, schema):
                    self.calls += 1
                    return self.reply

            class FakeVerifier:
                def __init__(self, reply):
                    self.reply = reply
                    self.calls = 0
                    self.tokens_reported = True
                    self.prompt_tokens = 80
                    self.completion_tokens = 20

                async def request(self, instructions, payload, schema):
                    self.calls += 1
                    return self.reply

            # T02: 模型给出伪造引文（反事实/无依据）-> 坐标锚定过滤后无可用观点 -> insufficient_evidence，绝不胡编。
            p_fake = FakePrimary({
                "summary": "林知远确实游历过江南。",
                "limitations": "",
                "points": [{
                    "claim_type": "explicit_fact",
                    "interpretation": "林知远曾在江南居留。",
                    "excerpt_index": 0,
                    "quote": "不存在于原文的伪造句子",
                }],
            })
            v_unused = FakeVerifier({"supported": [], "summary_supported": False})
            out_ungrounded = await rs.execute_research_turn(preview, [], p_fake, review_model=v_unused)
            self.assertEqual(out_ungrounded["status"], "insufficient_evidence")
            self.assertEqual(out_ungrounded["points"], [])
            self.assertEqual(v_unused.calls, 0)

            # T03 + T09 + T20: 保留人物言说(attribution)，撤回超出边界的 summary，并验证独立 review_model 被调用且 token 合并。
            p_good = FakePrimary({
                "summary": "超出原文边界的宏大总结",
                "limitations": "仅限当前摘录。",
                "points": [{
                    "claim_type": "attribution",
                    "interpretation": "林知远口头宣称自己未曾去过江南，属人物言说。",
                    "excerpt_index": 0,
                    "quote": "我从未去过江南。",
                }],
            })
            v_strict = FakeVerifier({"supported": [0], "summary_supported": False})
            out_bounded = await rs.execute_research_turn(preview, [], p_good, review_model=v_strict)
            self.assertEqual(out_bounded["status"], "completed")
            self.assertEqual(p_good.calls, 1)
            self.assertEqual(v_strict.calls, 1)
            self.assertEqual(out_bounded["points"][0]["claim_type"], "attribution")
            self.assertIn("未予发布", out_bounded["summary"])
            self.assertEqual(out_bounded["prompt_tokens"], 200)
            self.assertEqual(out_bounded["completion_tokens"], 65)

    def test_T11_T17_hybrid_semantic_retrieval_and_external_reference_isolation(self):
        """T11 / T17 / FR-02 / FR-13：本机语义+词法混合检索诚实标注覆盖；外部考据严格独立不混入原著。"""
        long_text = (
            "第一回 北风起\n" + ("长廊灯火微明，案头摆放着一只陈旧的铜炉与半卷残诗。" * 18) + "\n"
            "第二回 远行\n" + ("江南烟雨画舫青衫，客旅途中听雨声滴答。" * 18) + "\n"
            "第三回 残冬\n" + ("大雪压枝，庭院寂静无声，唯有炭火微微作响。" * 18) + "\n"
        )
        long_path = self.root / "长篇样本.txt"
        long_path.write_text(long_text, encoding="utf-8")
        ref_path = self.root / "评点样本.txt"
        ref_path.write_text("评点家认为某神秘人物其实潜伏于江南。", encoding="utf-8")

        with closing(corpus.open_library(self.db_path)) as db:
            doc_id = corpus.import_document(db, long_path)["document"]["document_id"]
            # T11: 外部资料与原著分表隔离，精确检索原著绝不会命中外部评点文本。
            ref = gr.import_external_reference(
                db, ref_path, author="脂砚风格测试", source_edition="测试评点本",
                license_note="测试合法资料", linked_document_ids=[doc_id],
            )
            self.assertEqual(ref["source_layer"], "external_opinion")
            self.assertEqual(corpus.search_text(db, doc_id, "神秘人物")["matches"], [])

            # 未建语义索引且无直接词法命中 -> 诚实标为 broad_sampling（T17）。
            session = rs.create_session(db, doc_id, title="混合检索测试")
            p_sample = rs.prepare_turn_preview(db, doc_id, session["session_id"], "量子物理与星际航行")
            self.assertEqual(p_sample["retrieval_mode"], "broad_sampling")
            self.assertIn("未检索到直接关键词", p_sample["coverage_note"])

            # 构建本机语义索引后，当词法与语义共同贡献摘录 -> retrieval_mode == "hybrid"。
            sem.build_semantic_index(db, doc_id)
            p_hybrid = rs.prepare_turn_preview(db, doc_id, session["session_id"], "铜炉与炭火庭院意象")
            self.assertIn(p_hybrid["retrieval_mode"], ("hybrid", "lexical_hits", "semantic_hits"))
            if p_hybrid["retrieval_mode"] == "hybrid":
                self.assertIn("混合检索", p_hybrid["coverage_note"])
                self.assertTrue(any("原文相似度检索" in ex["reason"] for ex in p_hybrid["excerpts"]))  # 验证召回来源的显示名称。

    def test_T13_curated_bundle_tool_build_verify_and_tamper_rejection(self):
        """T13 / FR-01 / ARCH §7.1：精选知识包打包、SHA-256 锚点校验、统一提交与篡改拦截。"""
        draft_path = self.root / "draft.json"
        bundle_path = self.root / "curated.json"
        draft = {
            "entities": [{
                "name": "林知远",
                "aliases": ["知远"],
                "role_summary": "主线人物",
                "facts": [{
                    "claim_type": "attribution",
                    "content": "对周明自称从未去过江南",
                    "attribution": "林知远",
                    "quote": "我从未去过江南。",
                }],
            }],
            "relationships": [{
                "source_name": "林知远",
                "target_name": "周明",
                "relation_kind": "cooccurrence",
                "label": "长廊对话",
                "claim_type": "explicit_fact",
                "content": "两人在长廊下交谈",
                "quote": "林知远站在长廊下，对周明说",
            }],
            "events": [{
                "title": "梦中铜炉裂开",
                "summary": "林知远夜里梦见旧铜炉裂开",
                "event_kind": "dream",
                "participants": ["林知远"],
                "story_order_hint": 1,
                "quote": "夜里林知远梦见旧铜炉裂开。",
            }],
        }
        draft_path.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")

        built = cbt.build_curated_bundle(
            self.book_a, draft_path, bundle_path,
            source_edition="测试精校底本 v1", license_note="CC0 测试样本",
        )
        self.assertEqual(built["expected_text_hash"], self.hash_a)
        self.assertEqual(built["grounded_count"], 3)

        verified = cbt.verify_curated_bundle(self.book_a, bundle_path)
        self.assertTrue(verified["verified"])
        self.assertEqual(verified["anchors_verified"], 3)

        # 通过 Knowledge Engine 统一提交成功。
        with closing(corpus.open_library(self.db_path)) as db:
            receipt = ke.import_curated_bundle(db, self.doc_a, bundle_path)
            self.assertEqual(receipt["grounded_count"], 3)
            world = ke.get_narrative_world(db, self.doc_a)
            self.assertEqual(world["events"][0]["event_kind"], "dream")

            # 跨底本导入（doc_b 哈希不匹配）必须拒绝。
            with self.assertRaisesRegex(ke.KnowledgeError, "SHA-256"):
                ke.import_curated_bundle(db, self.doc_b, bundle_path)

        # 篡改引文哈希后 verify_curated_bundle 必须失败。
        tampered = json.loads(bundle_path.read_text(encoding="utf-8"))
        tampered["entities"][0]["facts"][0]["quote_hash"] = "0" * 64
        bundle_path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(cbt.CuratedBundleError, "quote_hash"):
            cbt.verify_curated_bundle(self.book_a, bundle_path)

    def test_T24_epub_script_stripping_and_short_chinese_exact_search(self):
        """T24 / FR-01 / FR-02：EPUB 剔除脚本样式且支持中文一至二字精确检索定位。"""
        epub_path = self.root / "测试样本.epub"
        with zipfile.ZipFile(epub_path, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip")
            zf.writestr("META-INF/container.xml", """<?xml version="1.0"?>
                <container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
                  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
                </container>""")
            zf.writestr("OEBPS/content.opf", """<?xml version="1.0" encoding="utf-8"?>
                <package xmlns="http://www.idpf.org/2007/opf" version="2.0">
                  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>风雪录</dc:title></metadata>
                  <manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
                  <spine><itemref idref="c1"/></spine>
                </package>""")
            zf.writestr("OEBPS/ch1.xhtml", """<?xml version="1.0" encoding="utf-8"?>
                <html xmlns="http://www.w3.org/1999/xhtml">
                  <head><style>.x{color:red}</style><script>alert("xss")</script></head>
                  <body><h1>第一回 踏雪</h1><p>宝玉见黛玉执花锄立于沁芳桥畔。</p></body>
                </html>""")
        with closing(corpus.open_library(self.db_path)) as db:
            imported = corpus.import_document(db, epub_path)
            doc_id = imported["document"]["document_id"]
            page = corpus.read_page(db, doc_id, 0)
            self.assertNotIn("alert", page["text"])
            self.assertNotIn("color:red", page["text"])
            # 1 字与 2 字精确搜索。
            one_char = corpus.search_text(db, doc_id, "玉")
            two_char = corpus.search_text(db, doc_id, "黛玉")
            self.assertEqual(len(one_char["matches"]), 2)
            self.assertEqual(len(two_char["matches"]), 1)
            m = two_char["matches"][0]
            self.assertEqual(page["text"][m["start_offset"]:m["end_offset"]], "黛玉")

    async def test_FR04_FR13_research_turn_feedback_metrics_and_layered_external_refs(self):
        """FR-04 / FR-13 / §1.4 / U09 / U22：研究轮次本机反馈与聚合率、外部考据分层附带但严禁冒充原著引文。"""
        ref_path = self.root / "脂评考据.txt"
        ref_path.write_text("学者评点认为铜炉象征家族旧梦，此句为外部独有评点语。", encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            gr.import_external_reference(
                db, ref_path, author="清代评点测试", source_edition="影印校本",
                license_note="个人研究合法副本", linked_document_ids=[self.doc_a],
            )
            engine.save_preferences(db, "openai_compat", "qwen-local", None)
            engine.save_compat_config(db, "http://127.0.0.1:11434/v1", "本机测试模型")
            session = rs.create_session(db, self.doc_a, title="外部考据与反馈测试")

            p_off = rs.prepare_turn_preview(db, self.doc_a, session["session_id"], "铜炉象征什么？", include_external_refs=False)
            p_on = rs.prepare_turn_preview(db, self.doc_a, session["session_id"], "铜炉象征什么？", include_external_refs=True)
            self.assertEqual(p_off["external_excerpts"], [])
            self.assertEqual(len(p_on["external_excerpts"]), 1)
            self.assertEqual(p_on["external_excerpts"][0]["source_layer"], "external_opinion")
            self.assertNotEqual(p_off["preview_id"], p_on["preview_id"])
            self.assertIn("外部考据", p_on["coverage_note"])

            class FakeLocalModel:
                tokens_reported = False

                async def request(self, instructions, payload, schema):
                    if "supported" in schema["properties"]:
                        return {"supported": [0], "summary_supported": True}
                    self.last_payload = payload
                    return {
                        "summary": "铜炉在梦境与重逢中反复出现。",
                        "limitations": "外部评点仅作参考。",
                        "points": [
                            {
                                "claim_type": "interpretation",
                                "interpretation": "铜炉串联了梦境与三年后的重逢。",
                                "excerpt_index": 0,
                                "quote": "夜里林知远梦见旧铜炉裂开。",
                            },
                            {
                                "claim_type": "explicit_fact",
                                "interpretation": "试图把外部评点冒充原著引文（必须被锚定器过滤）。",
                                "excerpt_index": 0,
                                "quote": "此句为外部独有评点语",
                            },
                        ],
                    }

            fake = FakeLocalModel()
            outcome = await rs.execute_research_turn(p_on, [], fake)
            self.assertIn("external_references_layered_not_primary_text", fake.last_payload)
            # 冒充原著的外部评点引文必须被严格过滤，只保留真正锚定于原著快照的 1 条观点。
            self.assertEqual(len(outcome["points"]), 1)
            self.assertEqual(outcome["omitted"], 1)

            updated = rs.persist_turn(db, p_on, outcome)
            turn_id = updated["turns"][0]["turn_id"]
            md = rs.render_session_markdown(db, self.doc_a, session["session_id"])
            self.assertIn("OpenAI 兼容/本地模型", md)

            # 保存本机反馈并校验聚合率（§1.4）。
            fb = rs.save_turn_feedback(db, self.doc_a, turn_id, "helpful")
            self.assertEqual(fb["verdict"], "helpful")
            reloaded = rs.get_session(db, self.doc_a, session["session_id"])
            self.assertEqual(reloaded["turns"][0]["feedback"]["verdict"], "helpful")
            metrics = rs.get_feedback_metrics(db, self.doc_a)
            self.assertEqual(metrics["total_turns"], 1)
            self.assertEqual(metrics["helpful_count"], 1)
            self.assertEqual(metrics["helpful_rate"], 1.0)
            self.assertEqual(metrics["response_rate"], 1.0)

            # 删除快照时级联清理反馈表不触发外键错误。
            corpus.delete_document(db, self.doc_a)
            self.assertEqual(rs.get_feedback_metrics(db, self.doc_a)["total_turns"], 0)


if __name__ == "__main__":
    unittest.main()
