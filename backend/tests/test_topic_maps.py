import asyncio
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for sub in ("backend/core", "backend/library", "backend/knowledge", "backend/research"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)

import book_sources as bs
import corpus
import global_research
import research_harness as rh
import research_harness_spec as rhs
import research_sessions as rs
import topic_maps as tm


class TopicMapsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "library.sqlite3"
        self.book_file = Path(self.tmp.name) / "educated.txt"
        self.book_text = (
            "第一章 山谷里的家庭\n"
            "父亲坚信世界末日很快就会到来，他在山脚下囤积了大量柴油和罐头。"
            "每当我提起想去上学，父亲就指责我背叛了家庭的信仰。\n"
            "哥哥肖恩在废料场里用暴力维持权威，他扭住我的手腕威胁我不要多嘴。"
            "母亲则沉默着替他包扎伤口，从不正面反驳父亲。\n\n"
            "第二章 泰勒的启蒙与离开\n"
            "哥哥泰勒悄悄收拾好行李去读大学，临走前告诉我山外还有另一种生活。"
            "那一年我偷偷买了代数课本，开始准备进入大学。\n\n"
            "第三章 剑桥与自我重写\n"
            "到了剑桥以后，导师告诉我必须用自己的声音重新理解过去。"
            "我终于明白，教育不是背叛家人，而是重新定义自我。\n"
        )
        self.book_file.write_text(self.book_text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            imported = corpus.import_document(db, self.book_file)
            self.doc_id = imported["document"]["document_id"]

    def tearDown(self):
        self.tmp.cleanup()

    def _create_verified_harness_map(self, db, *, visual_form="radial", title="塔拉人物关系图"):
        rs.prepare_research_tables(db)
        sess = rs.create_session(db, self.doc_id, "人物关系探讨")
        src = db.execute("SELECT * FROM source_documents WHERE document_id = ?", (self.doc_id,)).fetchone()
        manifest = rhs.build_single_doc_manifest(
            db, self.doc_id, 0, src["char_count"], "全书范围", depth="quick",
        )
        rt = rh.ResearchHarnessRuntime(db, manifest)
        pin1 = rt.op_pin_evidence({
            "quote": "每当我提起想去上学，父亲就指责我背叛了家庭的信仰",
            "claim_type": "explicit_fact",
            "proposition": "父亲把主角求学视为对家庭信仰的背叛。",
        })
        pin2 = rt.op_pin_evidence({
            "quote": "哥哥肖恩在废料场里用暴力维持权威",
            "claim_type": "explicit_fact",
            "proposition": "哥哥肖恩在废料场里以暴力维持权威。",
        })
        self.assertTrue(pin1["ok"] and pin2["ok"])
        e1, e2 = pin1["evidence_id"], pin2["evidence_id"]

        tm_res = rt.op_render_topic_map({
            "title": title,
            "visual_form": visual_form,
            "form_reason": "以主角为中心发散呈现核心亲属与张力关系最直观。",
            "thesis": "塔拉在父兄强权与哥哥泰勒的启蒙之间完成自我重写。",
            "nodes": [
                {"id": "tara", "parent_id": "", "label": "塔拉（我）", "summary": "在爱达荷山谷与剑桥之间重写自我的叙述者", "group": "主角"},
                {"id": "father", "parent_id": "tara", "label": "父亲", "summary": "坚信末日、以信仰否定教育的强权家长", "group": "原生家庭", "tag": "父亲", "evidence_ids": [e1, "E999"]},
                {"id": "shawn", "parent_id": "tara", "label": "哥哥肖恩", "summary": "在废料场以暴力维持支配权威的兄长", "group": "原生家庭", "tag": "暴力兄长", "evidence_ids": [e2]},
                {"id": "mother", "parent_id": "tara", "label": "母亲", "summary": "在丈夫权威与保护子女之间沉默妥协", "group": "原生家庭", "tag": "母亲"},
                {"id": "taylor", "parent_id": "tara", "label": "哥哥泰勒", "summary": "率先离山读大学并启发塔拉看见外部世界", "group": "离山启蒙", "tag": "引路长兄"},
            ],
            "edges": [
                {"source": "tara", "target": "father", "label": "父女·信仰控制", "kind": "tension"},
                {"source": "me", "target": "shawn", "label": "兄妹·暴力支配", "kind": "tension"},
                {"source": "tara", "target": "mother", "label": "母女·沉默撕裂", "kind": "contrast"},
                {"source": "taylor", "target": "tara", "label": "兄妹·引路离山", "kind": "support"},
                {"source": "father", "target": "shawn", "label": "父子·权威共谋", "kind": "support"},
            ],
        })
        self.assertTrue(tm_res["ok"], tm_res.get("error"))
        preview = {
            "session_id": sess["session_id"],
            "document_id": self.doc_id,
            "snapshot_hash": src["text_hash"],
            "question": "帮我画主角的人物关系图",
            "scope_kind": "full_book",
            "scope_start": 0,
            "scope_end": src["char_count"],
            "scope_label": "全书范围",
            "depth": "quick",
            "provider": "mock",
            "model": "mock-harness",
            "effort": "low",
            "excerpts": [],
        }
        outcome = {
            "turn_id": "turn_tm_1",
            "status": "completed",
            "summary": "已绘制塔拉核心人物关系图。",
            "limitations": "",
            "points": [],
            "diagrams": rt.diagrams,
            "omitted": 0,
            "attempts": 1,
        }
        rs.persist_turn(db, preview, outcome)
        return rt, rt.diagrams[0], e1, e2

    def test_1_harness_render_topic_map_persist_and_markdown_export(self):
        """验证 Research Harness 注册 render_topic_map、归一化主角别名、自动沉淀至 topic_maps 表并导出 Mermaid Markdown。"""
        tool_names = {t["function"]["name"] for t in rhs.openai_tools_spec(enable_web_fact_check=False, allow_ask_user=True)}
        self.assertIn("render_topic_map", tool_names)
        self.assertIn("ask_user", tool_names)

        with closing(corpus.open_library(self.db_path)) as db:
            _rt, diag, e1, e2 = self._create_verified_harness_map(db)
            self.assertEqual(diag["nodes"][0]["id"], "root")
            self.assertEqual(diag["nodes"][0]["label"], "塔拉（我）")
            self.assertEqual(len(diag["edges"]), 5)
            # 未锁定的 E999 应被自动忽略
            father = next(n for n in diag["nodes"] if n["id"] == "father")
            self.assertEqual(father["evidence_ids"], [e1])
            shawn = next(n for n in diag["nodes"] if n["id"] == "shawn")
            self.assertEqual(shawn["evidence_ids"], [e2])

            saved = tm.list_topic_maps(db, self.doc_id)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["visual_form"], "radial")
            self.assertEqual(saved[0]["grounded_nodes"], 2)

            loaded = tm.get_topic_map(db, self.doc_id, saved[0]["map_id"])
            self.assertEqual(len(loaded["edges"]), 5)
            self.assertTrue(any(ev["valid"] for n in loaded["nodes"] for ev in n["evidence"]))

            md_path = Path(self.tmp.name) / "export_map.md"
            exp = tm.export_topic_map_markdown(db, self.doc_id, saved[0]["map_id"], md_path)
            self.assertGreater(exp["bytes"], 200)
            md_text = md_path.read_text(encoding="utf-8")
            self.assertIn("```mermaid", md_text)
            self.assertIn("父女·信仰控制", md_text)
            self.assertIn("哥哥肖恩在废料场里用暴力维持权威", md_text)

            deleted = tm.delete_topic_map(db, self.doc_id, saved[0]["map_id"])
            self.assertTrue(deleted["deleted"])
            self.assertEqual(tm.list_topic_maps(db, self.doc_id), [])

    def test_2_quality_gate_form_rules_and_ai_self_verification(self):
        """验证导图硬质量自检（拦截模糊代词/缺关系/空摘要/未绑证据/形态错配）以及快速模式下仍强制独立 AI 复核导图。"""
        with closing(corpus.open_library(self.db_path)) as db:
            src = db.execute("SELECT * FROM source_documents WHERE document_id = ?", (self.doc_id,)).fetchone()
            manifest = rhs.build_single_doc_manifest(
                db, self.doc_id, 0, src["char_count"], "全书范围", depth="quick",
            )
            rt = rh.ResearchHarnessRuntime(db, manifest)
            pin = rt.op_pin_evidence({
                "quote": "哥哥肖恩在废料场里用暴力维持权威",
                "claim_type": "explicit_fact",
                "proposition": "哥哥肖恩在废料场里以暴力维持权威。",
            })
            self.assertTrue(pin["ok"])
            eid = pin["evidence_id"]

            # 1) 拦截模糊代词「“她”的家庭」、缺关系边、空 summary、未绑定 E1
            bad_res = rt.op_render_topic_map({
                "title": "主角人物关系图",
                "visual_form": "radial",
                "nodes": [
                    {"id": "father", "parent_id": "me", "label": "父亲", "summary": ""},
                    {"id": "shawn", "parent_id": "me", "label": "肖恩", "summary": ""},
                    {"id": "mother", "parent_id": "me", "label": "母亲", "summary": ""},
                    {"id": "her_family", "parent_id": "me", "label": "“她”的家庭", "summary": ""},
                ],
                "edges": [{"source": "father", "target": "shawn", "label": "结盟"}],
            })
            self.assertFalse(bad_res["ok"])
            self.assertIn("指代不明", bad_res["error"])
            self.assertIn("关系词", bad_res["error"])
            self.assertIn("summary", bad_res["error"])
            self.assertIn("evidence_ids", bad_res["error"])

            # 2) 拦截重复节点名（如多个『哥哥』）、泛称谓当人名（『主角』『伴侣』）与多人物强用 radial
            bad_chars = rt.op_render_topic_map({
                "title": "主角人物关系图",
                "visual_form": "radial",
                "nodes": [
                    {"id": "root", "parent_id": "", "label": "主角", "summary": "中心叙述者"},
                    {"id": "n1", "parent_id": "root", "label": "哥哥", "summary": "肖恩是哥哥", "evidence_ids": [eid]},
                    {"id": "n2", "parent_id": "root", "label": "哥哥", "summary": "泰勒是哥哥"},
                    {"id": "n3", "parent_id": "root", "label": "伴侣", "summary": "查尔斯是伴侣"},
                    {"id": "n4", "parent_id": "root", "label": "朋友", "summary": "罗宾是朋友"},
                    {"id": "n5", "parent_id": "root", "label": "教授", "summary": "导师支持学业"},
                    {"id": "n6", "parent_id": "root", "label": "父亲", "summary": "父亲权威控制"},
                ],
                "edges": [
                    {"source": "root", "target": "n1", "label": "兄妹压制", "kind": "support"},
                    {"source": "root", "target": "n2", "label": "兄妹引路", "kind": "support"},
                    {"source": "root", "target": "n3", "label": "伴侣支持", "kind": "support"},
                    {"source": "root", "target": "n6", "label": "父女控制", "kind": "support"},
                ],
            })
            self.assertFalse(bad_chars["ok"])
            self.assertIn("重复节点标题", bad_chars["error"])
            self.assertIn("泛称谓", bad_chars["error"])
            self.assertIn("network", bad_chars["error"])

            # 2b) 拦截未推演的生硬称谓（如『兄弟（老二）』『兄弟（最小的四个孩子之一）』『姐妹（最小的四个孩子之一）』）
            bad_kinship = rt.op_render_topic_map({
                "title": "塔拉家庭人物关系网",
                "visual_form": "network",
                "nodes": [
                    {"id": "root", "parent_id": "", "label": "塔拉", "summary": "家中最小的孩子", "group": "中心"},
                    {"id": "shawn", "parent_id": "root", "label": "肖恩", "summary": "老二", "group": "核心家庭", "evidence_ids": [eid]},
                    {"id": "luke", "parent_id": "root", "label": "卢克", "summary": "最小的四个孩子之一", "group": "核心家庭"},
                    {"id": "audrey", "parent_id": "root", "label": "奥黛丽", "summary": "最小的四个孩子之一", "group": "核心家庭"},
                ],
                "edges": [
                    {"source": "root", "target": "shawn", "label": "兄弟（老二）", "kind": "tension"},
                    {"source": "root", "target": "luke", "label": "兄弟（最小的四个孩子之一）", "kind": "support"},
                    {"source": "root", "target": "audrey", "label": "姐妹（最小的四个孩子之一）", "kind": "contrast"},
                ],
            })
            self.assertFalse(bad_kinship["ok"])
            self.assertIn("尚未推演完成的生硬称谓", bad_kinship["error"])
            self.assertIn("search_lexical", bad_kinship["error"])

            # 2c) 用户明确要求「思维导图」时，必须服从 tree 且搭建多级分支（拦截擅自画成 network 或把 8+ 节点平挂在 root 下）
            rt.question = "再画一个主角家谱的思维导图"
            bad_override = rt.op_render_topic_map({
                "title": "塔拉家谱",
                "visual_form": "network",
                "nodes": [
                    {"id": "root", "parent_id": "", "label": "塔拉", "summary": "中心叙述者"},
                    {"id": "father", "parent_id": "root", "label": "吉恩", "summary": "塔拉的父亲", "tag": "父亲", "evidence_ids": [eid]},
                    {"id": "mother", "parent_id": "root", "label": "法耶", "summary": "塔拉的母亲", "tag": "母亲"},
                    {"id": "shawn", "parent_id": "root", "label": "肖恩", "summary": "塔拉的二哥", "tag": "二哥"},
                ],
                "edges": [
                    {"source": "root", "target": "father", "label": "父女", "kind": "tension"},
                    {"source": "root", "target": "mother", "label": "母女", "kind": "support"},
                    {"source": "root", "target": "shawn", "label": "二哥", "kind": "tension"},
                ],
            })
            self.assertFalse(bad_override["ok"])
            self.assertIn("visual_form='tree'", bad_override["error"])

            flat_tree = rt.op_render_topic_map({
                "title": "塔拉家谱思维导图",
                "visual_form": "tree",
                "nodes": [
                    {"id": "root", "parent_id": "", "label": "塔拉", "summary": "中心叙述者"},
                    *[{"id": f"m{i}", "parent_id": "root", "label": f"成员{i}", "summary": "家庭成员说明", "evidence_ids": [eid]} for i in range(1, 10)],
                ],
                "edges": [{"source": "root", "target": f"m{i}", "label": "家人", "kind": "support"} for i in range(1, 6)],
            })
            self.assertFalse(flat_tree["ok"])
            self.assertIn("平级挂在 root 下", flat_tree["error"])
            rt.question = ""

            # 3) 拦截形态错配（如用 cycle 画 8 个非闭环人物）
            bad_cycle = rt.op_render_topic_map({
                "title": "家庭循环",
                "visual_form": "cycle",
                "nodes": [
                    {"id": "root", "parent_id": "", "label": "核心", "summary": "核心主题"},
                    *[{"id": f"n{i}", "parent_id": "root", "label": f"人物{i}", "summary": "人物说明", "evidence_ids": [eid]} for i in range(1, 9)],
                ],
                "edges": [
                    {"source": "n1", "target": "n2", "label": "推动", "kind": "cycle_step"},
                    {"source": "n2", "target": "n3", "label": "推动", "kind": "cycle_step"},
                    {"source": "n3", "target": "n4", "label": "推动", "kind": "cycle_step"},
                    {"source": "n4", "target": "n5", "label": "推动", "kind": "cycle_step"},
                ],
            })
            self.assertFalse(bad_cycle["ok"])
            self.assertIn("3–6 个", bad_cycle["error"])

            # 4) 验证语义边校准（弱模型把『父女控制』标成 support 时自动校准为 tension）
            cal_res = rt.op_render_topic_map({
                "title": "塔拉人物关系网",
                "visual_form": "network",
                "nodes": [
                    {"id": "root", "parent_id": "", "label": "塔拉", "summary": "从山谷走向剑桥的叙述者", "group": "中心"},
                    {"id": "father", "parent_id": "root", "label": "父亲吉恩", "summary": "以信仰控制家庭的家长", "group": "原生家庭", "tag": "父亲"},
                    {"id": "shawn", "parent_id": "root", "label": "肖恩", "summary": "在废料场以暴力维持支配权威", "group": "原生家庭", "tag": "哥哥", "evidence_ids": [eid]},
                    {"id": "taylor", "parent_id": "root", "label": "泰勒", "summary": "率先离山求学的引路长兄", "group": "离山手足", "tag": "哥哥"},
                ],
                "edges": [
                    {"source": "root", "target": "father", "label": "父女控制", "kind": "support"},
                    {"source": "root", "target": "shawn", "label": "兄妹压制", "kind": "support"},
                    {"source": "taylor", "target": "root", "label": "兄妹引路", "kind": "support"},
                ],
            })
            self.assertTrue(cal_res["ok"], cal_res.get("error"))
            cal_edges = {e["label"]: e["kind"] for e in rt.diagrams[-1]["edges"]}
            self.assertEqual(cal_edges["父女控制"], "tension")
            self.assertEqual(cal_edges["兄妹压制"], "tension")
            self.assertEqual(cal_edges["兄妹引路"], "support")

            # 5) 即使处于 quick 模式，只要绘制了 topic_map，verify_harness_deliverable 必须调用独立 AI 复核员并传入 topic_maps
            rt2, _diag, e1, _e2 = self._create_verified_harness_map(db)
            captured_payloads = []

            class _FakeReviewer:
                async def request(self, prompt, payload, schema):
                    captured_payloads.append(payload)
                    return {
                        "supported_evidence_ids": [e1],
                        "supported_section_indices": [0],
                        "summary_supported": True,
                        "needs_revision": True,
                        "critique": "请补充剑桥导师与主角的学术引路关系。",
                        "missing_angles": ["核实剑桥导师在第三章对主角的启发"],
                    }

            verified = asyncio.run(
                rh.verify_harness_deliverable(
                    rt2,
                    "帮我画主角的人物关系图",
                    {"summary": "已绘制塔拉核心人物关系图。", "sections": [{"heading": "关系概览", "content": "父亲反对求学[E1]", "evidence_ids": [e1]}]},
                    _FakeReviewer(),
                )
            )
            self.assertEqual(len(captured_payloads), 1)
            self.assertIn("topic_maps", captured_payloads[0])
            self.assertEqual(len(captured_payloads[0]["topic_maps"][0]["edges"]), 5)
            self.assertTrue(verified["needs_revision"])
            self.assertIn("剑桥导师", verified["critique"])

            self.assertFalse(verified.get("verified_topic_maps"))

            class PassingReviewer:
                async def request(self, prompt, payload, schema):
                    return {
                        "supported_evidence_ids": list(rt2.pinned),
                        "supported_section_indices": [0],
                        "summary_supported": True,
                        "needs_revision": False,
                    }

            accepted = asyncio.run(rh.verify_harness_deliverable(
                rt2, "帮我画主角的人物关系图",
                {"summary": "父亲反对求学。"}, PassingReviewer(),
            ))
            self.assertEqual(accepted["verified_topic_maps"], rt2.diagrams)

    def test_external_map_anchor_is_verified_against_its_reference(self):
        reference_path = self.book_file.with_name("书评.txt")
        quote = "评者认为大学象征新的可能。"
        reference_path.write_text(quote, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            ref = global_research.import_external_reference(
                db, reference_path, author="评论者", source_edition="测试稿", license_note="测试原创",
                linked_document_ids=[self.doc_id],
            )
            manifest = rh.build_single_doc_manifest(
                db, self.doc_id, 0, len(self.book_text), "全书范围", include_external_refs=True,
            )
            runtime = rh.ResearchHarnessRuntime(db, manifest)
            pin = runtime.dispatch("pin_evidence", {
                "source_kind": "reference", "ref_id": ref["ref_id"], "quote": quote, "proposition": quote,
            })
            self.assertTrue(pin["ok"])
            result = runtime.dispatch("render_topic_map", {
                "title": "大学主题", "visual_form": "tree",
                "nodes": [
                    {"id": "root", "label": "大学"},
                    {"id": "study", "parent_id": "root", "label": "评论者的观点", "evidence_ids": [pin["evidence_id"]]},
                ],
            })
            self.assertTrue(result["ok"], result)
            source = tm._tm_load_doc(db, self.doc_id)
            diagram = runtime.diagrams[0]
            evidence = tm._tm_reverify_map_evidence(db, source, diagram, source["text_hash"])["nodes"][1]["evidence"][0]
            self.assertTrue(evidence["valid"])
            self.assertEqual(evidence["source_kind"], "reference")
            self.assertEqual(evidence["ref_id"], ref["ref_id"])
            self.assertEqual(evidence["quote"], quote)
            self.assertNotEqual(evidence["quote"], self.book_text[:len(quote)])

    def test_3_snapshot_carry_forward_cascade_delete_and_bootstrap_ipc(self):
        """验证追更无损继承、删书级联清理，以及经 engine_bootstrap.py 启动的轻量化 IPC 正常响应。"""
        with closing(corpus.open_library(self.db_path)) as db:
            _rt, diag, _e1, _e2 = self._create_verified_harness_map(db)
            map_id = diag["map_id"]

            v2_file = Path(self.tmp.name) / "educated_v2.txt"
            v2_file.write_text(self.book_text + "\n第四章 新的启程\n我合上日记本，走向自己的未来。\n", encoding="utf-8")
            v2_id = corpus.import_document(db, v2_file)["document"]["document_id"]
            bs.carry_forward_append_only_snapshot(db, self.doc_id, v2_id)

            carried = tm.list_topic_maps(db, v2_id)
            self.assertEqual(len(carried), 1)
            loaded = tm.get_topic_map(db, v2_id, map_id)
            shawn = next(n for n in loaded["nodes"] if n["id"] == "shawn")
            self.assertTrue(shawn["evidence"][0]["valid"])

        # 验证 Rust TOPIC_MAPS_ENGINE 拼接脚本可经 engine_bootstrap.py 即时响应
        bootstrap = (ROOT / "backend/core/engine_bootstrap.py").read_text(encoding="utf-8")
        script = "\n".join(
            (ROOT / f).read_text(encoding="utf-8")
            for f in ("backend/core/markdown_export.py", "backend/research/topic_maps.py")
        ).encode("utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-I", "-X", "utf8", "-c", bootstrap, str(self.db_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(f"{len(script)}\n".encode("utf-8"))
            proc.stdin.write(script)
            req = json.dumps({"command": "list", "document_id": v2_id}).encode("utf-8") + b"\n"
            proc.stdin.write(req)
            proc.stdin.flush()
            parsed = json.loads(proc.stdout.readline().decode("utf-8"))
            self.assertEqual(parsed["status"], "success")
            self.assertEqual(len(parsed["data"]), 1)
        finally:
            if proc.stdin:
                proc.stdin.close()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            proc.wait(timeout=5)

        with closing(corpus.open_library(self.db_path)) as db:
            corpus.delete_document(db, v2_id)
            left = db.execute("SELECT COUNT(*) FROM topic_maps WHERE document_id = ?", (v2_id,)).fetchone()[0]
            self.assertEqual(left, 0)


if __name__ == "__main__":
    unittest.main()
