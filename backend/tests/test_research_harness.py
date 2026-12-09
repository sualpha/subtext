"""Subtext Literary Research Harness Agent 自动化测试套件（INV-01–INV-18 / T02 / T03 / T09 / T17）。"""

import agent_runtime

import asyncio
import json
import subprocess
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import corpus
import engine_settings as engine
import global_research as gr
import knowledge_engine as ke
import markdown_export
import research_harness_spec as rhs
import research_harness as rh
import research_sessions as rs
import semantic_index as sem
import wiki_topics as wt
from test_engine_ipc import engine_command, engine_input


class ResearchHarnessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.book1_path = self.root / "雪夜长歌.txt"
        self.book2_path = self.root / "雪夜续编.txt"
        self.text1 = (
            "第一回 初雪暗伏\n"
            "林知远号雪樵，站在长廊下，望着庭院里初落的细雪。他对周明说：“我从未去过江南，只怕今年江面要封冻。”\n"
            + "寒风掠过枯枝，石阶覆霜。" * 45 + "\n"
            "第二回 赠炉辞行\n"
            "周明递过一只旧铜炉，低声道：“雪樵兄此赴北地，切莫忘了今日之约。”林知远默默收下旧铜炉，转身没入风雪。\n"
            + "驿路漫长，灯火微明。" * 45 + "\n"
            "第三回 归雪重逢\n"
            "三年后大雪又至，林知远在客舍案头摩挲那只旧铜炉，叹道：“当年未能回头，如今反倒念旧了。”\n"
        )
        self.text2 = (
            "第一回 孤舟再遇\n"
            "林知远携旧铜炉南下画舫，夜泊江心听雪，自语道：“昔年未履江南之约，今夕终至。”\n"
        )
        self.book1_path.write_text(self.text1, encoding="utf-8")
        self.book2_path.write_text(self.text2, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            self.doc1 = corpus.import_document(db, self.book1_path)["document"]["document_id"]
            self.doc2 = corpus.import_document(db, self.book2_path)["document"]["document_id"]
            engine.save_preferences(db, "codex", "demo-model", "medium")
            sem.build_semantic_index(db, self.doc1)
            ke.commit_knowledge_proposal(
                db,
                self.doc1,
                {
                    "entities": [{
                        "name": "林知远",
                        "aliases": ["雪樵"],
                        "role_summary": "远行北地的文人",
                        "facts": [{
                            "claim_type": "explicit_fact",
                            "content": "林知远号雪樵。",
                            "quote": "林知远号雪樵",
                        }],
                    }],
                    "relationships": [],
                    "events": [],
                },
                source_kind="private_on_demand",
                coverage_label="测试构建",
                scope_start=0,
                scope_end=len(self.text1),
                license_note="测试",
                provider="codex",
            )

    def test_harness_operators_enforce_scope_real_time_pin_validation_and_dedup(self):
        """验证算子越界拦截（INV-03）、实时 pin_evidence 错字纠偏（INV-02）与同源去重（INV-11）。"""
        with closing(corpus.open_library(self.db_path)) as db:
            # 仅授权第一回范围
            ch2_offset = self.text1.index("第二回 赠炉辞行")
            manifest = rh.build_single_doc_manifest(
                db, self.doc1, 0, ch2_offset, "第一回 初雪暗伏", depth="quick",
            )
            events = []
            rt = rh.ResearchHarnessRuntime(db, manifest, report_event=events.append)
            cmap = rt.build_initial_corpus_map()
            self.assertEqual(cmap["works"][0]["chapter_count"], 1)
            self.assertEqual(cmap["works"][0]["narrative_entities_count"], 1)

            # 越界文档访问必须被拦截（INV-03）
            res_unauth = rt.dispatch("search_lexical", {"document_id": self.doc2, "queries": ["画舫"]})
            self.assertFalse(res_unauth["ok"])
            self.assertIn("授权研究范围", res_unauth["error"])

            # 未注册危险工具必须被拦截（INV-17）
            res_bad_op = rt.dispatch("run_shell", {"cmd": "ls"})
            self.assertFalse(res_bad_op["ok"])

            # 查叙事知识应能拿到别名「雪樵」
            kn = rt.dispatch("query_narrative_knowledge", {"keyword": "林知远"})
            self.assertTrue(kn["ok"])
            self.assertIn("雪樵", kn["entities"][0]["aliases"])

            # 词法检索限定在第一回内，绝不会命中第二回的「旧铜炉」
            lex = rt.dispatch("search_lexical", {"queries": ["旧铜炉", "初落"]})
            self.assertEqual(lex["per_query_counts"]["旧铜炉"], 0)
            self.assertEqual(lex["per_query_counts"]["初落"], 1)

            # pin_evidence 错字/伪造引文当场报错反馈给 Agent
            bad_pin = rt.dispatch("pin_evidence", {
                "claim_type": "explicit_fact",
                "proposition": "伪造情节",
                "quote": "林知远骑马渡江",
            })
            self.assertFalse(bad_pin["ok"])
            self.assertIn("未在当前授权原文快照中逐字出现", bad_pin["error"])

            # pin_evidence 合法引文当场返回精确坐标与 E1，重复锁定自动去重复用（INV-11）
            good_pin = rt.dispatch("pin_evidence", {
                "claim_type": "attribution",
                "attribution": "林知远",
                "proposition": "林知远自称从未去过江南。",
                "quote": "我从未去过江南，只怕今年江面要封冻。",
            })
            self.assertTrue(good_pin["ok"])
            self.assertEqual(good_pin["evidence_id"], "E1")
            dup_pin = rt.dispatch("pin_evidence", {
                "claim_type": "attribution",
                "attribution": "林知远",
                "proposition": "重复锁定同一引文",
                "quote": "我从未去过江南，只怕今年江面要封冻。",
            })
            self.assertTrue(dup_pin["ok"])
            self.assertEqual(dup_pin["evidence_id"], "E1")
            self.assertTrue(dup_pin.get("reused"))
            self.assertEqual(len(rt.pinned), 1)
            self.assertTrue(any(e["tool"] == "pin_evidence" for e in events))

    async def test_multi_step_harness_agent_loop_verification_and_persistence(self):
        """端到端测试：自主调用检索→精读→实时锚定→独立复核→长文持久化与 Markdown 导出。"""
        with closing(corpus.open_library(self.db_path)) as db:
            session = rs.create_session(db, self.doc1, title="铜炉与别名", depth="deep")
            context = rs.prepare_harness_context(
                db, self.doc1, session["session_id"], "旧铜炉如何串联林知远前后的心理变化？", depth="deep",
            )

        ch2_pos = self.text1.index("第二回 赠炉辞行")
        ch3_pos = self.text1.index("第三回 归雪重逢")

        class FakeAgentModel:
            def __init__(self):
                self.step = 0
                self.tokens_reported = True
                self.prompt_tokens = 240
                self.completion_tokens = 110

            async def request(self, instructions, payload, _schema):
                if instructions == rh.HARNESS_VERIFY_PROMPT:
                    return {
                        "supported_evidence_ids": ["E1", "E2"],
                        "supported_section_indices": [0, 1],
                        "summary_supported": True,
                    }
                self.step += 1
                if self.step == 1:
                    return {
                        "action": "call_tools",
                        "brief_note": "先查人物别名与旧铜炉跨章分布",
                        "tool_calls": [
                            {"name": "query_narrative_knowledge", "arguments_json": json.dumps({"keyword": "林知远"})},
                            {"name": "search_lexical", "arguments_json": json.dumps({"queries": ["旧铜炉", "雪樵"]})},
                        ],
                        "final_answer": {"summary": "", "limitations": "", "sections": []},
                    }
                if self.step == 2:
                    return {
                        "action": "call_tools",
                        "brief_note": "精读第二回与第三回并锁定原文依据",
                        "tool_calls": [
                            {"name": "read_window", "arguments_json": json.dumps({"start_offset": ch2_pos, "length": 300})},
                            {"name": "read_window", "arguments_json": json.dumps({"start_offset": ch3_pos, "length": 300})},
                            {
                                "name": "pin_evidence",
                                "arguments_json": json.dumps({
                                    "claim_type": "explicit_fact",
                                    "proposition": "周明辞行时赠旧铜炉，林知远默默收下并没入风雪。",
                                    "quote": "周明递过一只旧铜炉，低声道：“雪樵兄此赴北地，切莫忘了今日之约。”林知远默默收下旧铜炉，转身没入风雪。",
                                }),
                            },
                            {
                                "name": "pin_evidence",
                                "arguments_json": json.dumps({
                                    "claim_type": "attribution",
                                    "attribution": "林知远",
                                    "proposition": "三年后林知远摩挲旧铜炉自叹念旧。",
                                    "quote": "当年未能回头，如今反倒念旧了。",
                                }),
                            },
                        ],
                        "final_answer": {"summary": "", "limitations": "", "sections": []},
                    }
                return {
                    "action": "finish",
                    "brief_note": "完成跨章分析",
                    "tool_calls": [],
                    "final_answer": {
                        "summary": "旧铜炉从第二回辞行信物演变为第三回念旧寄托，映射林知远从决绝北行到回望故约的心境转折。",
                        "limitations": "结论基于对第二回与第三回完整场景的精读。",
                        "sections": [
                            {
                                "heading": "一、辞行赠炉：决绝克制的起点",
                                "content": "第二回中，周明以旧铜炉寄托离别之约，而林知远沉默收下后径直步入风雪，显露克制与决绝[E1]。",
                                "evidence_ids": ["E1"],
                            },
                            {
                                "heading": "二、三年归雪：借物回望的心境松动",
                                "content": "三年后大雪再至，林知远在客舍摩挲旧炉并自叹念旧，前后呼应构成清晰的情感弧光[E2]。",
                                "evidence_ids": ["E2"],
                            },
                        ],
                    },
                }

        phases = []
        events = []
        agent = FakeAgentModel()
        outcome = await rs.execute_harness_turn(
            self.db_path, context, [], agent, review_model=agent,
            report_phase=phases.append, report_event=events.append,
        )
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(len(outcome["points"]), 2)
        self.assertEqual(len(outcome["deliverable"]["sections"]), 2)
        self.assertGreaterEqual(len(outcome["trace"]), 5)
        self.assertIn("exploring", phases)
        self.assertIn("reviewing", phases)
        self.assertTrue(any(e.get("tool") == "read_window" for e in events))

        with closing(corpus.open_library(self.db_path)) as db:
            updated = rs.persist_turn(db, context, outcome)
            turn = updated["turns"][-1]
            self.assertEqual(turn["retrieval_mode"], "agent_harness")
            self.assertEqual(len(turn["deliverable"]["sections"]), 2)
            self.assertEqual(len(turn["trace"]), len(outcome["trace"]))
            self.assertEqual(turn["points"][0]["evidence_id"], "E1")
            md = rs.render_session_markdown(db, self.doc1, session["session_id"])
            self.assertIn("### 深度分析", md)
            self.assertIn("辞行赠炉", md)
            self.assertIn("### Agent 探索轨迹", md)
            card = wt.generate_wiki_card(db, self.doc1, "session", session["session_id"])
            headings = [s["heading"] for s in card["content"]["sections"]]
            self.assertIn("深度文学分析小节", headings)
            deep_sec = next(s for s in card["content"]["sections"] if s["heading"] == "深度文学分析小节")
            self.assertEqual(len(deep_sec["entries"]), 2)
            self.assertEqual(deep_sec["entries"][0]["evidence"][0]["quote"][:6], "周明递过一只")

    def test_openai_compat_chat_json_injects_schema_into_system_prompt(self):
        captured = {}

        def fake_urlopen(request, **_kw):
            captured["body"] = json.loads(request.data.decode("utf-8"))
            reply = {"choices": [{"message": {"content": '{"supported_evidence_ids":["E1"],"supported_section_indices":[0],"summary_supported":true}'}}]}
            return BytesIO(json.dumps(reply).encode("utf-8"))

        with patch.object(engine.urllib.request, "urlopen", side_effect=fake_urlopen):
            parsed, _ = engine.openai_compat_chat_json(
                "http://127.0.0.1:11434/v1", None, "demo-m", "你是复核员。", {"x": 1},
                schema=rh.HARNESS_VERIFY_SCHEMA,
            )
        self.assertTrue(parsed["summary_supported"])
        sys_msg = captured["body"]["messages"][0]["content"]
        self.assertIn("supported_evidence_ids", sys_msg)
        self.assertIn("supported_section_indices", sys_msg)

    async def test_autonomous_verifier_critique_triggers_self_correction_and_reinvestigation(self):
        """验证独立复核发现归属错位与漏章后，自动驱动 Agent 补读整章、原地修正证据并复核通过（零人工纠错）。"""
        with closing(corpus.open_library(self.db_path)) as db:
            # 测试 read_chapter 与 cooccur_terms 近邻共现检索
            manifest = rh.build_single_doc_manifest(db, self.doc1, 0, len(self.text1), "全书范围", depth="deep")
            rt = rh.ResearchHarnessRuntime(db, manifest)
            co = rt.dispatch("search_lexical", {"queries": ["旧铜炉"], "cooccur_terms": ["周明"], "proximity": 120})
            self.assertEqual(co["total_hits"], 2)
            self.assertEqual([h["chapter"] for h in co["chapter_distribution"]], ["第二回 赠炉辞行"])
            ch3 = rt.dispatch("read_chapter", {"chapter_index": 3})
            self.assertTrue(ch3["ok"])
            self.assertIn("当年未能回头", ch3["text"])

            session = rs.create_session(db, self.doc1, title="自动纠偏闭环", depth="deep")
            context = rs.prepare_harness_context(
                db, self.doc1, session["session_id"], "分析林知远关于江南与旧铜炉的前后变化", depth="deep",
            )

        state = {"agent_calls": 0, "verify_calls": 0}

        class SelfCorrectingModel:
            async def request(self, instructions, payload, _schema):
                if instructions == rh.HARNESS_VERIFY_PROMPT:
                    state["verify_calls"] += 1
                    if state["verify_calls"] == 1:
                        return {
                            "supported_evidence_ids": [],
                            "supported_section_indices": [],
                            "summary_supported": False,
                            "needs_revision": True,
                            "critique": "E1 是林知远口头对话，误标为 explicit_fact，应修正为 attribution。",
                            "missing_angles": ["补充核查第三回三年后摩挲旧铜炉的表态"],
                        }
                    return {
                        "supported_evidence_ids": ["E1", "E2"],
                        "supported_section_indices": [0],
                        "summary_supported": True,
                        "needs_revision": False,
                        "critique": "",
                        "missing_angles": [],
                    }

                state["agent_calls"] += 1
                if state["agent_calls"] == 1:
                    return {
                        "action": "call_tools",
                        "brief_note": "首轮精读第一回并误标归属",
                        "tool_calls": [
                            {"name": "read_chapter", "arguments_json": json.dumps({"chapter_index": 1})},
                            {
                                "name": "pin_evidence",
                                "arguments_json": json.dumps({
                                    "claim_type": "explicit_fact",
                                    "proposition": "林知远从未去过江南。",
                                    "quote": "我从未去过江南，只怕今年江面要封冻。",
                                }),
                            },
                        ],
                        "final_answer": {"summary": "", "limitations": "", "sections": []},
                    }
                if state["agent_calls"] == 2:
                    return {
                        "action": "finish",
                        "brief_note": "提交初稿（存在归属错误与漏章）",
                        "tool_calls": [],
                        "final_answer": {
                            "summary": "林知远从未去过江南。",
                            "limitations": "仅看第一回。",
                            "sections": [{"heading": "初稿", "content": "林知远从未去过江南[E1]。", "evidence_ids": ["E1"]}],
                        },
                    }
                if state["agent_calls"] == 3:
                    # 收到 verifier_critique 后自主整章精读第三回并原地修正 E1 归属 + 补锁 E2
                    assert "verifier_critique" in payload
                    return {
                        "action": "call_tools",
                        "brief_note": "按复核意见修正 E1 归属并补读第三回",
                        "tool_calls": [
                            {"name": "read_chapter", "arguments_json": json.dumps({"chapter_index": 3})},
                            {
                                "name": "pin_evidence",
                                "arguments_json": json.dumps({
                                    "claim_type": "attribution",
                                    "attribution": "林知远",
                                    "proposition": "林知远对周明口头宣称从未去过江南。",
                                    "quote": "我从未去过江南，只怕今年江面要封冻。",
                                }),
                            },
                            {
                                "name": "pin_evidence",
                                "arguments_json": json.dumps({
                                    "claim_type": "attribution",
                                    "attribution": "林知远",
                                    "proposition": "三年后林知远摩挲旧铜炉自叹念旧。",
                                    "quote": "当年未能回头，如今反倒念旧了。",
                                }),
                            },
                        ],
                        "final_answer": {"summary": "", "limitations": "", "sections": []},
                    }
                return {
                    "action": "finish",
                    "brief_note": "提交自动纠偏后的完整回答",
                    "tool_calls": [],
                    "final_answer": {
                        "summary": "林知远先在第一回向周明口头言及未履江南，三年后在第三回摩挲旧铜炉自叹念旧。",
                        "limitations": "已核查第一回与第三回整章原文。",
                        "sections": [{
                            "heading": "言说与念旧的前后对照",
                            "content": "第一回中林知远向周明自称未去过江南[E1]；第三回重逢大雪时借旧铜炉抒发念旧之情[E2]。",
                            "evidence_ids": ["E1", "E2"],
                        }],
                    },
                }

        model = SelfCorrectingModel()
        outcome = await rs.execute_harness_turn(self.db_path, context, [], model, review_model=model)
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(state["verify_calls"], 2)
        self.assertEqual(len(outcome["points"]), 2)
        self.assertEqual(outcome["points"][0]["claim_type"], "attribution")
        self.assertEqual(outcome["omitted"], 0)
        self.assertTrue(any(step["tool"] == "self_correction" for step in outcome["trace"]))

    async def test_openai_compat_native_tools_loop_and_multi_book_harness(self):
        """验证 OpenAI 兼容端点原生 tools 循环，以及跨多本书 Harness 严格隔离各书锚点。"""
        with closing(corpus.open_library(self.db_path)) as db:
            engine.save_preferences(db, "openai_compat", "demo-chat", None)
            engine.save_compat_config(db, "http://127.0.0.1:11434/v1", "本机测试")
            ctx = gr.prepare_multi_harness_context(
                db, [self.doc1, self.doc2], "梳理林知远在两部作品中关于江南的言说与行踪变化",
            )

        call_count = {"n": 0}

        def fake_urlopen(request, **_kw):
            call_count["n"] += 1
            body = json.loads(request.data.decode("utf-8"))
            if call_count["n"] == 1:
                self.assertIn("tools", body)
                reply = {
                    "usage": {"prompt_tokens": 90, "completion_tokens": 30},
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc1",
                                    "type": "function",
                                    "function": {
                                        "name": "pin_evidence",
                                        "arguments": json.dumps({
                                            "document_id": self.doc1,
                                            "claim_type": "attribution",
                                            "attribution": "林知远",
                                            "proposition": "第一部中林知远对周明称自己从未去过江南。",
                                            "quote": "我从未去过江南，只怕今年江面要封冻。",
                                        }, ensure_ascii=False),
                                    },
                                },
                                {
                                    "id": "tc2",
                                    "type": "function",
                                    "function": {
                                        "name": "pin_evidence",
                                        "arguments": json.dumps({
                                            "document_id": self.doc2,
                                            "claim_type": "explicit_fact",
                                            "proposition": "续编中林知远携旧铜炉南下画舫并自语终至江南。",
                                            "quote": "林知远携旧铜炉南下画舫，夜泊江心听雪",
                                        }, ensure_ascii=False),
                                    },
                                },
                            ],
                        }
                    }],
                }
            elif call_count["n"] == 2:
                reply = {
                    "usage": {"prompt_tokens": 110, "completion_tokens": 50},
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({
                                "summary": "两部作品前后呼应：前作林知远自称未履江南，续编则真正南下江心听雪。",
                                "limitations": "已覆盖所选两部作品相关段落。",
                                "sections": [{
                                    "heading": "从口头未履到画舫终至",
                                    "content": "前作中林知远仅口头表示未曾去过江南[E1]，续编中则携带旧铜炉真正南下画舫[E2]。",
                                    "evidence_ids": ["E1", "E2"],
                                }],
                            }, ensure_ascii=False),
                        }
                    }],
                }
            else:
                # 独立复核调用（openai_compat_chat_json）
                reply = {
                    "usage": {"prompt_tokens": 70, "completion_tokens": 20},
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({
                                "supported_evidence_ids": ["E1", "E2"],
                                "supported_section_indices": [0],
                                "summary_supported": True,
                            }),
                        }
                    }],
                }
            return BytesIO(json.dumps(reply).encode("utf-8"))

        with patch.object(engine, "load_api_key", return_value=None), \
             patch.object(rh, "load_api_key", return_value=None), \
             patch.object(engine.urllib.request, "urlopen", side_effect=fake_urlopen):
            primary = engine.StructuredModel(ctx)
            outcome = await gr.execute_cross_work_harness(
                self.db_path,
                ctx,
                primary,
                review_model=primary,
                compat_native_spec={
                    "provider": "openai_compat",
                    "compat_base_url": ctx["compat_base_url"],
                    "model": ctx["model"],
                    "db_path": self.db_path,
                    "task_kind": "group_research_qa",
                    "document_id": None,
                },
            )

        self.assertEqual(outcome["status"], "completed")
        cites = outcome["points"][0]["citations"]
        self.assertEqual({c["document_id"] for c in cites}, {self.doc1, self.doc2})
        with closing(corpus.open_library(self.db_path)) as db:
            saved = gr.persist_cross_work_report(db, ctx, outcome)
            self.assertEqual(len(saved["trace"]), len(outcome["trace"]))
            self.assertEqual(saved["points"][0]["citations"][0]["quote"], "我从未去过江南，只怕今年江面要封冻。")
            md = gr.render_cross_work_markdown(db, saved["report_id"])
            self.assertIn("Agent 探索轨迹", md)

    def test_concatenated_research_engine_with_harness_runs_cleanly_over_ipc(self):
        """验证与 Tauri include_str! 相同的四文件拼接脚本可通过 IPC 正常启动并处理会话。"""
        script = "\n".join(
            Path(mod.__file__).read_text(encoding="utf-8")
            for mod in (agent_runtime, markdown_export, engine, rhs, rh, rs)
        )
        proc = subprocess.run(
            engine_command(self.db_path),
            input=engine_input(script, {"command": "list_sessions", "document_id": self.doc1}),
            capture_output=True,
            check=True,
            timeout=10,
        )
        reply = json.loads(proc.stdout)
        self.assertEqual(reply["status"], "success")
        self.assertEqual(reply["data"], [])

    async def test_knowledge_engine_incremental_multi_batch_merges_aliases(self):
        """验证长篇叙事知识构建分批扫描并跨批归并人物别名（不截断于单批 8 人）。"""
        long_book = self.root / "长篇测试.txt"
        chapters = []
        for idx in range(1, 13):
            chapters.append(
                f"第{idx}回 卷章{idx}\n"
                + f"林知远（又号雪樵）在第{idx}回与周明谈论北地风雪。\n"
                + ("檐下飞雪簌簌，灯影摇曳。" * 40) + "\n"
            )
        long_book.write_text("".join(chapters), encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            long_doc_id = corpus.import_document(db, long_book)["document"]["document_id"]
            preview = ke.preview_knowledge_build(db, long_doc_id)
            self.assertGreater(len(preview["excerpts"]), 6)

        calls = {"extract": 0}

        class BatchFakeModel:
            async def request(self, instructions, payload, _schema):
                if instructions == ke.EXTRACT_PROMPT:
                    calls["extract"] += 1
                    ex0 = payload["excerpts"][0]["text"]
                    first_line = ex0.splitlines()[1]
                    if calls["extract"] == 1:
                        return {
                            "entities": [{
                                "name": "林知远",
                                "aliases": ["雪樵"],
                                "role_summary": "核心人物",
                                "facts": [{
                                    "claim_type": "explicit_fact",
                                    "content": "首段出场谈论北地风雪。",
                                    "attribution": "",
                                    "excerpt_index": 0,
                                    "quote": first_line,
                                }],
                            }],
                            "relationships": [],
                            "events": [],
                        }
                    # 第二批用别名「雪樵」提及同一人，应自动归并入「林知远」
                    return {
                        "entities": [{
                            "name": "雪樵",
                            "aliases": ["知远兄"],
                            "role_summary": "",
                            "facts": [{
                                "claim_type": "explicit_fact",
                                "content": "后续章节再与周明议论风雪。",
                                "attribution": "",
                                "excerpt_index": 0,
                                "quote": first_line,
                            }],
                        }],
                        "relationships": [],
                        "events": [],
                    }
                return {
                    "approved_entity_facts": list(range(len(payload["entity_facts"]))),
                    "approved_relationships": [],
                    "approved_events": [],
                }

        res = await ke.extract_and_review_knowledge(preview, BatchFakeModel())
        self.assertGreaterEqual(calls["extract"], 2)
        self.assertEqual(len(res["proposal"]["entities"]), 1)
        merged = res["proposal"]["entities"][0]
        self.assertEqual(merged["name"], "林知远")
        self.assertIn("知远兄", merged["aliases"])
        self.assertGreaterEqual(len(merged["facts"]), 2)


if __name__ == "__main__":
    unittest.main()
