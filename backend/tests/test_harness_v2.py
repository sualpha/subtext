import json
import subprocess
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import agent_runtime
import book_profiler
import corpus
import engine_settings
import harness_context
import hybrid_long_rag
import llm_wiki_engine
import markdown_export
import research_harness_spec
import research_harness
import research_sessions
import rlm_runner
import wiki_topics
from test_engine_ipc import engine_command, engine_input


class _FakeAsyncModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.tokens_reported = True
        self.prompt_tokens = 0
        self.completion_tokens = 0

    async def request(self, instructions, payload, schema):
        self.calls.append((instructions, payload))
        self.prompt_tokens += 120
        self.completion_tokens += 45
        nxt = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return nxt(payload) if callable(nxt) else nxt


class HarnessV2Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"

        # 1) 哲学/心理学专著（中篇，~42,000 字，低对话高概念密度）
        philo_unit = (
            "所谓自由意志并非脱离因果律的任意冲动，而是理性主体在先验原则下的自我立法。"
            "然而决定论者批判这一命题，认为潜意识与防御机制早已规定了人类认知与焦虑的边界。"
            "因此，换言之，现象世界中的必然性与伦理责任之间构成了典型的二律背反悖论。\n"
        )
        self.philo_text = (
            "导论 自由与焦虑的悖论\n"
            "作者在开篇明确界定：真正的自由意志建立在主体对自身焦虑的清醒觉察之上。\n"
            + philo_unit * 120
            + "第一章 论潜意识与防御机制\n"
            "心理机制的深层结构显示，压抑并不会消除原始欲望，反而以象征化症状回归。\n"
            + philo_unit * 120
            + "第二章 伦理主体与先验原则\n"
            "综上所述，伦理判断必须区分作者本人立论与被批判的机械决定论假说。\n"
            + philo_unit * 120
        )
        philo_path = self.root / "理性与焦虑导论.txt"
        philo_path.write_text(self.philo_text, encoding="utf-8")

        # 2) 短篇小说（< 35,000 字）
        self.short_novel = (
            "第一回 初雪\n"
            "林知远站在廊下，低声道：“今年雪来得太早，江面怕要封冻。”\n"
            "周明微笑着递过一只旧铜炉，说道：“知远兄切莫忘了今日之约。”\n"
            + "寒风掠过长街与枯枝，酒旗微动。" * 40 + "\n"
            "第二回 归客\n"
            "三年后大雪再起，林知远在客舍取出那只旧铜炉，叹道：“当年未回头，如今倒念旧了。”\n"
        )
        short_path = self.root / "雪夜短篇.txt"
        short_path.write_text(self.short_novel, encoding="utf-8")

        with closing(corpus.open_library(self.db_path)) as db:
            self.philo_id = corpus.import_document(db, philo_path)["document"]["document_id"]
            self.short_id = corpus.import_document(db, short_path)["document"]["document_id"]
            engine_settings.save_preferences(db, "codex", "demo-model", "medium")

    def test_book_profiler_and_two_dimensional_strategy_routing(self):
        with closing(corpus.open_library(self.db_path)) as db:
            db.row_factory = corpus.sqlite3.Row
            philo_prof = book_profiler.compute_book_profile(db, self.philo_id, model_name="deepseek-chat")
            short_prof = book_profiler.compute_book_profile(db, self.short_id, model_name="deepseek-chat")

            self.assertEqual(philo_prof["primary_genre"], "philosophy_psychology")
            self.assertTrue(philo_prof["should_suggest_wiki"])
            self.assertEqual(short_prof["length_tier"], "short")
            self.assertEqual(short_prof["recommended_strategy"], "direct_full")

            # 短篇自动直读
            r_short = book_profiler.resolve_research_strategy(short_prof, short_prof["char_count"], "铜炉象征什么？")
            self.assertEqual(r_short["resolved_strategy"], "direct_full")

            # 哲学中篇自动 LLM-Wiki
            r_philo = book_profiler.resolve_research_strategy(
                philo_prof, 60_000, "作者如何界定自由意志与焦虑的关系？", model_name="deepseek-chat",
            )
            self.assertEqual(r_philo["resolved_strategy"], "llm_wiki")

            # 长篇小说聚焦题 -> hybrid_rag；穷尽题 -> safe_rlm
            fake_long_fiction = {"primary_genre": "fiction_narrative"}
            r_long = book_profiler.resolve_research_strategy(fake_long_fiction, 320_000, "主角为何离开故乡？")
            self.assertEqual(r_long["resolved_strategy"], "hybrid_rag")
            r_exh = book_profiler.resolve_research_strategy(fake_long_fiction, 320_000, "梳理全书所有提到旧铜炉的演变")
            self.assertEqual(r_exh["resolved_strategy"], "safe_rlm")

            # 斜杠指令显式覆盖
            r_slash = book_profiler.resolve_research_strategy(fake_long_fiction, 320_000, "/wiki 梳理全书核心概念")
            self.assertEqual(r_slash["resolved_strategy"], "llm_wiki")
            self.assertEqual(r_slash["cleaned_question"], "梳理全书核心概念")

    def test_load_full_book_rulers_and_hybrid_long_rag_fusion(self):
        with closing(corpus.open_library(self.db_path)) as db:
            db.row_factory = corpus.sqlite3.Row
            manifest = research_harness.build_single_doc_manifest(
                db, self.short_id, 0, len(self.short_novel), "全书范围", depth="deep",
            )
            rt = research_harness.ResearchHarnessRuntime(db, manifest)

            full_res = rt.dispatch("load_full_book", {"include_offset_rulers": True})
            self.assertTrue(full_res["ok"])
            self.assertIn("⟪@offset=0｜", full_res["text"])
            self.assertTrue(rt.used_direct_full)

            # pin_evidence 即使模型误带了路标字符，也能剥离并精确锚定到不可变原文
            pin = rt.dispatch("pin_evidence", {
                "claim_type": "attribution",
                "attribution": "林知远",
                "proposition": "林知远三年后重见旧铜炉生出念旧之叹。",
                "quote": "⟪@offset=0｜第二回 归客⟫\n当年未回头，如今倒念旧了。",
            })
            self.assertTrue(pin["ok"], pin)
            self.assertEqual(rt.pinned[pin["evidence_id"]]["quote"], "当年未回头，如今倒念旧了。")

            # 混合长窗 RAG 融合测试
            rag_res = rt.dispatch("hybrid_long_rag", {
                "queries": ["旧铜炉", "林知远"],
                "semantic_query": "重逢念旧",
                "window_chars": 2600,
                "top_windows": 3,
            })
            self.assertTrue(rag_res["ok"])
            self.assertGreaterEqual(rag_res["window_count"], 1)
            self.assertIn("lexical", rag_res["channels_used"])
            self.assertTrue(rt.used_hybrid_rag)

    async def test_wiki_continues_past_the_initial_sample(self):  # 复现首次抽样后续编总是零章的问题。
        book = self.root / "续编测试.md"  # 使用有明确目录的长篇测试书目。
        book.write_text("\n\n".join(f"# 第 {i} 章\n正文内容。" for i in range(1, 26)), encoding="utf-8")  # 让续编至少需要两批。
        model = _FakeAsyncModel([{"chapter_summary": "测试提要"}])  # 不调用真实模型。
        with closing(corpus.open_library(self.db_path)) as db:  # 以同一原文快照模拟多次点击。
            doc_id = corpus.import_document(db, book)["document"]["document_id"]  # 走公开导入入口。
            previous, _ = wiki_topics._wiki_compile_preview(db, doc_id, None, "auto")  # 核对首次计划。
            self.assertEqual(previous["chapter_indices"], [i * 25 // 12 + 1 for i in range(12)])  # 保留现有均匀抽样。
            expected_pending = [i for i in range(1, 26) if i not in previous["chapter_indices"]]  # 按目录排列未编译章节。
            for expected, cumulative in ((previous["chapter_indices"], 12), (expected_pending[:12], 24), (expected_pending[12:], 25), ([], 25)):  # 覆盖尾批和全书完成后的重试。
                preview, _ = wiki_topics._wiki_compile_preview(db, doc_id, None, "auto")  # 读取本批选章计划。
                self.assertEqual(preview["chapter_indices"], expected)  # 预览和执行应一致。
                model.calls.clear()  # 仅检查本批模型请求。
                result = await llm_wiki_engine.compile_llm_wiki_chapters(db, doc_id, None, model)  # 模拟继续编译。
                self.assertEqual([payload["chapter_index"] for _, payload in model.calls], expected)  # 已编译章节不得重复外发。
                self.assertEqual(result["compiled_chapters"], len(expected))  # 单次新增数与选章数一致。
                self.assertEqual(llm_wiki_engine.get_llm_wiki_index(db, doc_id)["compiled_chapters"], cumulative)  # 累计覆盖持续增加。

    async def test_llm_wiki_compile_verified_writeback_and_safe_rlm_end_to_end(self):
        with closing(corpus.open_library(self.db_path)) as db:
            db.row_factory = corpus.sqlite3.Row

            # 1) LLM-Wiki 章回骨架编译（含 1 条真实引文 + 1 条编造引文以验证确定性过滤）
            compiler_model = _FakeAsyncModel([
                {
                    "chapter_summary": "导论提出自由意志与清醒觉察的核心定义。",
                    "chapter_body": "本章确立 [[concept/自由意志]] 的立论基础。",
                    "chapter_quotes": [
                        {
                            "proposition": "作者明确将自由意志建立在对焦虑的清醒觉察之上。",
                            "claim_type": "explicit_fact",
                            "attribution": "",
                            "quote": "真正的自由意志建立在主体对自身焦虑的清醒觉察之上。",
                        },
                        {
                            "proposition": "编造的假引文",
                            "claim_type": "explicit_fact",
                            "attribution": "",
                            "quote": "这是一句完全不存在于原文里的脑补引文。",
                        },
                    ],
                    "knowledge_pages": [
                        {
                            "page_type": "concept",
                            "title": "自由意志",
                            "summary": "主体在先验原则下的自我立法与对焦虑的清醒觉察。",
                            "markdown_body": "核心定义见导论，与决定论构成二律背反。",
                            "related_titles": ["防御机制"],
                            "quotes": [
                                {
                                    "proposition": "自由意志是理性主体自我立法。",
                                    "claim_type": "explicit_fact",
                                    "attribution": "",
                                    "quote": "所谓自由意志并非脱离因果律的任意冲动，而是理性主体在先验原则下的自我立法。",
                                }
                            ],
                        }
                    ],
                }
            ])
            comp = await llm_wiki_engine.compile_llm_wiki_chapters(db, self.philo_id, [1], compiler_model)
            self.assertTrue(comp["ok"])
            idx = llm_wiki_engine.get_llm_wiki_index(db, self.philo_id)
            self.assertEqual(idx["compiled_chapters"], 1)
            self.assertGreaterEqual(idx["total_pages"], 3)

            concept_page = llm_wiki_engine.read_llm_wiki_page(db, self.philo_id, "concept/自由意志")
            self.assertIsNotNone(concept_page)
            self.assertEqual(concept_page["verification_tier"], "navigational_candidate")
            self.assertEqual(len(concept_page["anchors"]), 1)
            self.assertTrue(concept_page["anchors"][0]["verified_against_snapshot"])

            # 2) 端到端 Harness v2.0：调用 wiki_search + rlm_map_chapters + scratchpad_op + pin_evidence -> 独立复核 -> 自动复利回写 Wiki
            manifest = research_harness.build_single_doc_manifest(
                db, self.philo_id, 0, len(self.philo_text), "全书范围", depth="deep", strategy_mode="safe_rlm",
            )
            events = []
            primary = _FakeAsyncModel([
                # Step 1: 调 wiki_search + rlm_map_chapters + scratchpad_op
                {
                    "action": "call_tools",
                    "brief_note": "先查 Wiki 再用 Safe-RLM 扫查所有提及自由意志与压抑的章节",
                    "tool_calls": [
                        {"name": "wiki_search", "arguments_json": json.dumps({"query": "自由意志"})},
                        {
                            "name": "rlm_map_chapters",
                            "arguments_json": json.dumps({
                                "map_question": "提取本章对自由意志或压抑机制的关键论述",
                                "prefilter_terms": ["自由意志", "压抑"],
                                "max_chapters": 5,
                            }),
                        },
                    ],
                    "final_answer": {"summary": "", "limitations": "", "sections": []},
                },
                # Step 2: 写入草稿板并 pin_evidence
                {
                    "action": "call_tools",
                    "brief_note": "汇总至草稿板并锁定两条精准原句",
                    "tool_calls": [
                        {
                            "name": "scratchpad_op",
                            "arguments_json": json.dumps({"action": "set", "key": "evolution", "value": "导论立论 -> 第一章心理机制"}),
                        },
                        {
                            "name": "pin_evidence",
                            "arguments_json": json.dumps({
                                "claim_type": "explicit_fact",
                                "proposition": "作者明确界定自由意志建立在对自身焦虑的清醒觉察之上。",
                                "quote": "真正的自由意志建立在主体对自身焦虑的清醒觉察之上。",
                            }),
                        },
                        {
                            "name": "pin_evidence",
                            "arguments_json": json.dumps({
                                "claim_type": "explicit_fact",
                                "proposition": "第一章指出压抑不会消除原始欲望，而是以象征化症状回归。",
                                "quote": "压抑并不会消除原始欲望，反而以象征化症状回归。",
                            }),
                        },
                    ],
                    "final_answer": {"summary": "", "limitations": "", "sections": []},
                },
                # Step 3: finish
                {
                    "action": "finish",
                    "brief_note": "证据充分，成文交付",
                    "tool_calls": [],
                    "final_answer": {
                        "summary": "全书将自由意志建立在主体对焦虑的清醒觉察之上，并指出压抑欲望会以象征化症状回归。",
                        "limitations": "已通过 Wiki 与 Safe-RLM 逐章扫描完成核验。",
                        "sections": [
                            {
                                "heading": "自由意志与心理压抑的内在张力",
                                "content": "作者在导论界定自由意志依托清醒觉察 [E1]，在第一章进一步揭示压抑与症状回归机制 [E2]。",
                                "evidence_ids": ["E1", "E2"],
                            }
                        ],
                    },
                },
            ])
            subagent = _FakeAsyncModel([
                lambda p: {
                    "relevant": True,
                    "chapter_summary": f"扫描 {p['chapter_title']}",
                    "findings": [
                        {
                            "point": "导论确立自由意志定义",
                            "claim_type": "explicit_fact",
                            "attribution": "",
                            "verbatim_quote": "真正的自由意志建立在主体对自身焦虑的清醒觉察之上。",
                        }
                        if "导论" in p["chapter_title"]
                        else {
                            "point": "第一章揭示压抑机制",
                            "claim_type": "explicit_fact",
                            "attribution": "",
                            "verbatim_quote": "压抑并不会消除原始欲望，反而以象征化症状回归。",
                        },
                        # 注入一条幻觉引文测试子智能体过滤
                        {
                            "point": "幻觉条目",
                            "claim_type": "explicit_fact",
                            "attribution": "",
                            "verbatim_quote": "子智能体编造的不存在句子",
                        },
                    ],
                },
                lambda p: {
                    "relevant": True,
                    "chapter_summary": f"扫描 {p['chapter_title']}",
                    "findings": [
                        {
                            "point": "第一章揭示压抑机制",
                            "claim_type": "explicit_fact",
                            "attribution": "",
                            "verbatim_quote": "压抑并不会消除原始欲望，反而以象征化症状回归。",
                        }
                    ],
                },
                lambda p: {"relevant": False, "chapter_summary": "", "findings": []},
            ])
            reviewer = _FakeAsyncModel([
                {
                    "supported_evidence_ids": ["E1", "E2"],
                    "supported_section_indices": [0],
                    "summary_supported": True,
                    "needs_revision": False,
                    "critique": "",
                    "missing_angles": [],
                }
            ])

            result = await research_harness.run_harness_research(
                db, manifest, "作者如何论述自由意志与压抑机制？", [], primary, reviewer,
                subagent_model=subagent, report_event=events.append, turn_id="turn_v2_test",
            )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["retrieval_mode"], "agent_rlm")
            self.assertTrue(any(ev.get("kind") == "strategy_resolved" for ev in events))
            self.assertTrue(any(ev.get("kind") == "rlm_progress" for ev in events))
            self.assertTrue(result["wiki_writeback"]["updated_pages"])

            # 验证自动复利回写确实产生了 verified 级别的 Wiki 页面且保留修订历史
            wb_slug = result["wiki_writeback"]["updated_pages"][0]["slug"]
            wb_page = llm_wiki_engine.read_llm_wiki_page(db, self.philo_id, wb_slug)
            self.assertIsNotNone(wb_page)
            self.assertEqual(wb_page["verification_tier"], "verified")
            self.assertEqual(len(wb_page["anchors"]), 2)
            md = llm_wiki_engine.render_llm_wiki_notebook_markdown(db, self.philo_id)
            self.assertIn("自由意志", md)

    def test_pruner_and_full_tauri_concatenated_scripts_run_cleanly(self):
        # 1) 验证 toolResultPruner 折叠较早的大段 read_window 并保留已锁定证据 ID
        messages = [
            {"role": "system", "content": harness_context.assemble_static_system_prompt("hybrid_rag")},
            {"role": "user", "content": "问题"},
        ]
        for i in range(6):
            messages.append({
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": f"tc_{i}", "function": {"name": "read_window", "arguments": "{}"}}],
            })
            messages.append({
                "role": "tool",
                "tool_call_id": f"tc_{i}",
                "content": json.dumps({
                    "ok": True,
                    "document_id": "d1",
                    "chapter": f"第{i + 1}章",
                    "start_offset": i * 1000,
                    "end_offset": i * 1000 + 800,
                    "text": "正文" * 400,
                }, ensure_ascii=False),
            })
        pinned = [{"evidence_id": "E1", "source_kind": "work", "document_id": "d1", "start_offset": 100, "end_offset": 150}]
        pruned = harness_context.prune_openai_tool_messages(messages, pinned, keep_recent_reads=2)
        first_tool = json.loads(pruned[3]["content"])
        last_tool = json.loads(pruned[-1]["content"])
        self.assertTrue(first_tool.get("pruned"))
        self.assertIn("E1", first_tool.get("pinned_evidence_ids", []))
        self.assertFalse(last_tool.get("pruned", False))

        # 2) 验证与 src-tauri/src/research.rs 完全一致的 9 文件拼接在隔离 Python 进程中运行无误
        research_script = "\n".join(
            Path(mod.__file__).read_text(encoding="utf-8")
            for mod in (
                agent_runtime, markdown_export, engine_settings, book_profiler, hybrid_long_rag,
                harness_context, llm_wiki_engine, rlm_runner, research_harness_spec, research_harness, research_sessions,
            )
        )
        cmd = engine_command(self.db_path)
        proc = subprocess.run(
            cmd,
            input=engine_input(research_script, {"command": "get_book_profile", "document_id": self.philo_id}),
            capture_output=True, check=True, timeout=10,
        )
        reply = json.loads(proc.stdout)
        self.assertEqual(reply["status"], "success", reply)
        self.assertEqual(reply["data"]["primary_genre"], "philosophy_psychology")
        self.assertTrue(reply["data"]["should_suggest_wiki"])

        # 3) 验证与 src-tauri/src/wiki.rs 完全一致的 5 文件拼接可运行 get_llm_wiki_index
        wiki_script = "\n".join(
            Path(mod.__file__).read_text(encoding="utf-8")
            for mod in (agent_runtime, markdown_export, engine_settings, book_profiler, llm_wiki_engine, wiki_topics)
        )
        proc_w = subprocess.run(
            cmd,
            input=engine_input(wiki_script, {"command": "get_llm_wiki_index", "document_id": self.philo_id}),
            capture_output=True, check=True, timeout=10,
        )
        reply_w = json.loads(proc_w.stdout)
        self.assertEqual(reply_w["status"], "success", reply_w)
        self.assertEqual(reply_w["data"]["document_id"], self.philo_id)

    def test_delete_document_cascades_llm_wiki_subagent_routing_and_exhaustive_markdown(self):
        with closing(corpus.open_library(self.db_path)) as db:
            db.row_factory = corpus.sqlite3.Row
            # 1) 验证 subagent 任务分工可保存并解析，且 task_model_error 支持单/双/三参数
            saved_routing = engine_settings.save_task_routing(db, {
                "research": {"provider": None, "model": None, "effort": None},
                "extraction": {"provider": None, "model": None, "effort": None},
                "verification": {"provider": None, "model": None, "effort": None},
                "subagent": {"provider": "codex", "model": "fast-sub-model", "effort": "low"},
            })
            self.assertEqual(saved_routing["subagent"]["model"], "fast-sub-model")
            sub_prof = engine_settings.resolve_task_profile(db, "subagent")
            self.assertEqual(sub_prof["model"], "fast-sub-model")
            self.assertIsNone(engine_settings.task_model_error(sub_prof))

            # 2) 验证 exhaustive 深度与 wiki_writeback 写入并正确导出 Markdown
            book_profiler.compute_book_profile(db, self.short_id)
            snap = db.execute("SELECT text_hash FROM source_documents WHERE document_id = ?", (self.short_id,)).fetchone()[0]
            llm_wiki_engine.upsert_llm_wiki_page(
                db, self.short_id, snap,
                slug="motif_thread/旧铜炉",
                page_type="motif_thread",
                title="旧铜炉意象",
                summary="贯穿全篇的信物。",
                markdown_body="见 [[book_index/overview]]。",
                anchors=[],
                verification_tier="verified",
            )
            sess = research_sessions.create_session(db, self.short_id, title="穷尽测试", depth="exhaustive")
            ctx = research_sessions.prepare_harness_context(
                db, self.short_id, sess["session_id"], "穷尽梳理铜炉", depth="exhaustive", strategy_mode="safe_rlm",
            )
            self.assertEqual(ctx["subagent_model"], "fast-sub-model")
            research_sessions.persist_turn(db, ctx, {
                "turn_id": "turn_exh_1",
                "status": "completed",
                "summary": "铜炉贯穿全书首尾。",
                "limitations": "全书已扫描。",
                "points": [],
                "excerpts": [],
                "trace": [],
                "deliverable": {"sections": []},
                "strategy_mode": "safe_rlm:safe_rlm",
                "wiki_writeback": {
                    "updated_pages": [{"slug": "motif_thread/旧铜炉", "title": "旧铜炉意象", "version": 2, "added_anchors": 2}],
                },
                "retrieval_mode": "agent_rlm",
                "coverage_note": "覆盖全书",
                "omitted": 0,
                "attempts": 2,
            })
            md = research_sessions.render_session_markdown(db, self.short_id, sess["session_id"])
            self.assertIn("穷尽扫描", md)
            self.assertIn("已复利沉淀至本书 LLM-Wiki", md)
            self.assertIn("旧铜炉意象", md)

            # 3) 验证删除含 book_profiles + llm_wiki_pages + llm_wiki_links 的文档无外键冲突
            deleted = corpus.delete_document(db, self.short_id)
            self.assertTrue(deleted["deleted"])
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM llm_wiki_pages WHERE document_id = ?", (self.short_id,)).fetchone()[0],
                0,
            )

    async def test_pending_clarification_reminds_once_at_finish(self):
        """追问先挂起，独立查证结束后才提醒并启动等待。"""
        from unittest.mock import AsyncMock, patch  # 用模拟超时验证时序，不实际等待 30 秒。

        channel = research_harness.InteractiveChannel()  # 使用与侧栏回复相同的交互通道。
        events, phases = [], []  # 记录两个流的事件。
        runtime = research_harness.ResearchHarnessRuntime(  # 追问测试不读数据库。
            None, None, report_event=events.append, report_phase=phases.append,  # 观察提示和阶段。
            interactive_channel=channel,  # 将回复发送到同一请求。
        )
        with patch.object(channel, "wait_for_answer", AsyncMock(side_effect=TimeoutError)) as wait:  # 只在收尾时触发超时。
            self.assertTrue((await runtime.op_ask_user_async({"question": "你想看哪一章？"}))["pending"])  # 首次提问立即返回。
            self.assertIsNone(await runtime.collect_clarification())  # 尚无回复时照常推进。
            wait.assert_not_awaited()  # 独立查证期间没有等待。
            self.assertEqual(phases, [])  # 查证中的卡片没有改变任务阶段。
            self.assertIn("note", await runtime.collect_clarification(finish=True))  # 未收到回复时保留歧义。
            self.assertIsNone(await runtime.collect_clarification(finish=True))  # 收尾只提醒一次。
            self.assertFalse((await runtime.op_ask_user_async({"question": "还有补充吗？"}))["ok"])  # 超时后的复核不再打扰。
            self.assertEqual(wait.await_args.kwargs["timeout"], 30)  # 保留收尾阶段的回复窗口。
            self.assertEqual(wait.await_count, 1)  # 只等待一次。
        asks = [event for event in events if event.get("kind") == "ask_user"]  # 提取首次追问和收尾提醒。
        self.assertEqual(phases, ["waiting_user"])  # 只在收尾进入等待。
        self.assertEqual(len(asks), 2)  # 各发送一次。
        self.assertEqual(asks[0]["request_id"], asks[1]["request_id"])  # 收尾提醒仍接受原请求的回复。
        self.assertTrue(asks[1]["reminder"])  # 侧栏可显示收尾提示。
        self.assertEqual(events[-2]["closed_question_id"], asks[0]["request_id"])  # 超时立即清除回复入口。
        self.assertEqual(runtime.clarifications, [])  # 超时不写入虚构的用户回复。

    async def test_skip_and_resolved_clarifications_do_not_remind(self):
        """用户跳过或原文已经消歧时，收尾无需再次等待。"""
        for skip in (True, False):  # 分别覆盖用户跳过和原文消歧。
            with self.subTest(skip=skip):  # 标记出错的交互分支。
                channel = research_harness.InteractiveChannel()  # 为每个分支创建独立通道。
                events = []  # 收集与当前请求相关的事件。
                runtime = research_harness.ResearchHarnessRuntime(None, None, report_event=events.append, interactive_channel=channel)  # 使用真实追问运行时。
                await runtime.op_ask_user_async({"question": "你想看哪一章？"})  # 打开初次追问。
                ask = next(event for event in events if event.get("kind") == "ask_user")  # 取得实际请求 ID。
                if skip:  # 空字符串来自侧栏的跳过操作。
                    channel.resolve_answer(ask["request_id"], "")  # 模拟用户主动跳过。
                    self.assertIn("note", await runtime.collect_clarification())  # 跳过仍需向用户说明疑点。
                    self.assertTrue(runtime.skip_remaining_clarifications)  # 本轮尊重主动跳过。
                else:
                    await runtime.op_ask_user_async({"resolved": True})  # 准确找到原文后收起追问。
                    self.assertIsNone(runtime.unanswered_clarification)  # 已消歧的问题无需标记缺口。
                self.assertIsNone(await runtime.collect_clarification(finish=True))  # 两种情况下都不提醒。
                self.assertEqual(sum(event.get("kind") == "ask_user" for event in events), 1)  # 无第二次提问。

    async def test_interactive_ask_user_steer_and_live_thoughts(self):
        """独立查证结束后提醒，随后用用户补充继续研究。"""
        with closing(corpus.open_library(self.db_path)) as db:
            db.row_factory = corpus.sqlite3.Row
            manifest = research_harness.build_single_doc_manifest(
                db, self.short_id, 0, len(self.short_novel), "全书范围", depth="deep",
            )
            channel = research_harness.InteractiveChannel()
            events = []
            phases = []

            def on_event(ev):
                events.append(ev)
                if ev.get("kind") == "ask_user" and ev.get("reminder"):  # 只在收尾提醒时模拟收到回复。
                    # 模拟用户看到追问卡片后点选/回复补充信息
                    channel.resolve_answer(ev["request_id"], "我想看第二回三年后他在客舍重见铜炉的那段")

            # 模拟用户在第 2 步前发来实时 steer 补充
            channel.push_steer("重点帮我关注林知远的心理反差")

            primary = _FakeAsyncModel([
                {
                    "action": "call_tools",
                    "brief_note": "我先搜一下铜炉，发现第一回和第二回都有出现，先问问读者更想聚焦哪一处。",
                    "tool_calls": [
                        {
                            "name": "ask_user",
                            "arguments_json": json.dumps({
                                "question": "书中两回都出现了旧铜炉，你更想看哪一处？",
                                "reason": "第一回是周明赠炉，第二回是三年后客舍重见铜炉。",
                                "options": ["第一回赠炉", "第二回重见铜炉"],
                            }),
                        }
                    ],
                    "final_answer": {"summary": "", "limitations": "", "sections": [], "follow_up_suggestions": []},
                },
                {  # 没有用户补充时仍可读取原文。
                    "action": "call_tools",  # 查证不依赖用户确认的内容。
                    "tool_calls": [{"name": "load_full_book", "arguments_json": "{}"}],  # 先读包含两个候选的正文。
                },
                {"action": "finish", "final_answer": {"summary": "已查到两处相关段落。"}},  # 首次收尾触发确认提醒。
                {
                    "action": "call_tools",
                    "brief_note": "收到用户回复并结合实时补充，立刻直读全文并锁定第二回原句。",
                    "tool_calls": [
                        {"name": "load_full_book", "arguments_json": "{}"},
                        {
                            "name": "pin_evidence",
                            "arguments_json": json.dumps({
                                "claim_type": "attribution",
                                "attribution": "林知远",
                                "proposition": "三年后林知远在客舍取出旧铜炉，慨叹自己当年未回头如今反倒念旧。",
                                "quote": "当年未回头，如今倒念旧了。",
                            }),
                        },
                    ],
                    "final_answer": {"summary": "", "limitations": "", "sections": [], "follow_up_suggestions": []},
                },
                {
                    "action": "finish",
                    "brief_note": "已结合用户补充核实完毕，可以输出完整回答并给出延伸建议。",
                    "tool_calls": [],
                    "final_answer": {
                        "summary": "第二回客舍重见旧铜炉时，林知远亲口慨叹当年未回头如今反倒念旧，体现出鲜明的心境反差。",
                        "limitations": "已结合你的补充聚焦第二回客舍场景完成核验。",
                        "sections": [
                            {
                                "heading": "客舍重见铜炉的心理反差",
                                "content": "三年后大雪再起，林知远在客舍摩挲旧铜炉自叹念旧 [E1]。",
                                "evidence_ids": ["E1"],
                            }
                        ],
                        "follow_up_suggestions": ["要不要继续对比第一回周明赠炉时的态度？"],
                    },
                },
            ])
            reviewer = _FakeAsyncModel([
                {
                    "supported_evidence_ids": ["E1"],
                    "supported_section_indices": [0],
                    "summary_supported": True,
                    "needs_revision": False,
                    "critique": "",
                    "missing_angles": [],
                }
            ])

            res = await research_harness.run_harness_research(
                db, manifest, "旧铜炉那段是什么意思？", [], primary, reviewer,
                report_phase=phases.append, report_event=on_event,
                interactive_channel=channel,
            )
            self.assertEqual(res["status"], "completed")
            self.assertIn("waiting_user", phases)
            reminder_index = next(i for i, ev in enumerate(events) if ev.get("kind") == "ask_user" and ev.get("reminder"))  # 定位收尾提醒。
            self.assertTrue(any(ev.get("tool") == "load_full_book" for ev in events[:reminder_index]))  # 确认提醒前已读取原文。
            self.assertEqual(primary.calls[3][1]["user_clarifications"][-1]["answer"], "我想看第二回三年后他在客舍重见铜炉的那段")  # 回复进入下一次真实模型请求。
            self.assertTrue(any(step["tool"] == "agent_thought" for step in res["trace"]))
            self.assertTrue(any(step["tool"] == "user_steer" for step in res["trace"]))
            self.assertGreaterEqual(len(res["clarifications"]), 2)
            self.assertEqual(res["follow_up_suggestions"], ["要不要继续对比第一回周明赠炉时的态度？"])

    async def test_native_tools_consume_reply_received_during_independent_read(self):
        """原生工具批次在追问后照常查证，下一步读取用户回复。"""
        from unittest.mock import patch  # 仅模拟模型接口与密钥读取。

        with closing(corpus.open_library(self.db_path)) as db:  # 使用真实原文查证算子。
            manifest = research_harness.build_single_doc_manifest(  # 将研究限定在测试文档快照。
                db, self.short_id, 0, len(self.short_novel), "全书范围",  # 用两个候选所在的原文范围。
            )
            channel = research_harness.InteractiveChannel()  # 通过真实交互通道提交回复。
            asks = []  # 保存接收到的追问事件。
            phases = []  # 验证回复及时到达时不进入等待阶段。

            def on_event(event):
                if event.get("kind") == "ask_user":  # 记录已经显示的追问 ID。
                    asks.append(event)  # 保留首次卡片和任何收尾提醒。
                if event.get("tool") == "load_full_book":  # 模拟查证进行中用户点击候选。
                    channel.resolve_answer(asks[0]["request_id"], "第二回")  # 使用首次追问的回复入口。

            runtime = research_harness.ResearchHarnessRuntime(  # 运行实际原生工具循环。
                db, manifest, interactive_channel=channel, report_event=on_event,  # 通过事件注入用户回复。
            )
            tools = [  # 模型把独立查证安排在追问后的同一工具批次。
                {"id": "ask", "type": "function", "function": {"name": "ask_user", "arguments": '{"question":"想看哪一回？"}'}},  # 发出追问。
                {"id": "read", "type": "function", "function": {"name": "load_full_book", "arguments": "{}"}},  # 继续读取原文。
            ]

            def chat(_url, _key, _model, messages, *_args, **_kwargs):
                if messages[-1]["role"] == "user" and len(messages) == 2:  # 首步仅安排追问与查证。
                    return {"tool_calls": tools}, None  # 无需真实模型调用。
                self.assertEqual(json.loads(messages[-1]["content"])["clarification"]["answer"], "第二回")  # 下一步已收到用户的实际选择。
                return {"content": '{"summary":"已按回复核对第二回","sections":[]}'}, None  # 模拟模型完成探索。

            with patch.object(research_harness, "openai_compat_chat_tools", chat), patch.object(research_harness, "load_api_key", return_value="test-key"):  # 避免访问网络和系统凭据。
                answer, calls, *_ = await research_harness._run_openai_native_tools_loop(  # 调用产品实际使用的循环。
                    runtime, "你怎么理解旧铜炉？", [], None, {}, "http://127.0.0.1:1", "test", None, "research_turn",  # 使用模拟请求和本机端点。
                    self.short_id, report_phase=phases.append,  # 观察真实阶段事件。
                )
            self.assertIn("第二回", answer["summary"])  # 回答采用补充后的方向。
            self.assertEqual(calls, 2)  # 查证期间不额外生成提醒。
            self.assertEqual(len(asks), 1)  # 初次追问已回复，无收尾提醒。
            self.assertNotIn("waiting_user", phases)  # 确认原生工具批次全程未阻塞。

    def test_hybrid_long_rag_bm25_dual_axis_query_expansion(self):
        """验证双轴查询扩展（queries + cue_terms）与 BM25 饱和打分能精准压制刷屏闲聊、捞出零字面重合的隐微心理场景。"""
        filler = "街巷人声鼎沸，车马往来不绝，茶馆里说书先生拍案讲古，众人喝彩叫好。" * 35
        # 场景 A（早期）：核心词「沈砚」高频刷屏但只是普通吃饭闲聊，不含任何猜忌/紧张意象
        spam_scene = "第一回 闲谈\n" + ("沈砚端起茶碗又放下，沈砚笑着说起街口新开的米铺，沈砚连夸点心香甜。" * 8)
        # 场景 B（后期）：「沈砚」仅提一次，且完全不出现「怀疑/背叛」二字，全靠具象神态/动作描写
        subtle_scene = (
            "第二回 暗涌\n夜雨敲窗，油灯芯噼啪一爆。沈砚指节抵在杯沿没有接话，眼神微冷地扫过对方袖口，"
            "心里隐约觉得刚才那番借口不对劲，暗自留了个心眼，只沉默着试探了一句。"
        )
        text = spam_scene + "\n" + filler + "\n" + subtle_scene + "\n" + filler
        doc_path = self.root / "dual_axis_novel.txt"
        doc_path.write_text(text, encoding="utf-8")

        with closing(corpus.open_library(self.db_path)) as db:
            db.row_factory = corpus.sqlite3.Row
            doc = corpus.import_document(db, doc_path)["document"]
            manifest = research_harness.build_single_doc_manifest(
                db, doc["document_id"], 0, len(text), "全书范围", depth="deep",
            )
            rt = research_harness.ResearchHarnessRuntime(db, manifest)
            rag_res = rt.dispatch("hybrid_long_rag", {
                "queries": ["沈砚"],
                "cue_terms": ["眼神微冷", "不对劲", "借口", "试探", "心眼", "沉默"],
                "semantic_query": "主角对同伴产生怀疑与戒备的心理描写",
                "window_chars": 2400,
                "top_windows": 1,
            })
            self.assertTrue(rag_res["ok"])
            self.assertIn("lexical", rag_res["channels_used"])
            self.assertIn("query_expansion", rag_res["channels_used"])
            self.assertEqual(rag_res["window_count"], 1)
            # Top-1 必须精准锁定第二回暗涌场景，而不是第一回「沈砚」出现 24 次的闲聊刷屏场景！
            self.assertIn("眼神微冷", rag_res["windows"][0]["text"])
            self.assertIn("留了个心眼", rag_res["windows"][0]["text"])

    async def test_quick_mode_prefetch_pin_and_independent_review(self):
        """快速档首轮直接锁证，随后仍执行独立语义复核。"""
        filler = "秋风吹过长街，灯笼在檐下摇晃，远处的更鼓声沉闷地敲了三下。" * 45
        target = "第三回 密信\n沈砚拆开火漆密信，冷声道：「这封信里的印章是假的。」说完便将信纸投入炭盆烧成灰烬。"
        text = "第一回 启程\n" + filler + "\n" + target + "\n" + filler
        doc_path = self.root / "quick_one_shot.txt"
        doc_path.write_text(text, encoding="utf-8")

        with closing(corpus.open_library(self.db_path)) as db:
            db.row_factory = corpus.sqlite3.Row
            doc = corpus.import_document(db, doc_path)["document"]
            manifest = research_harness.build_single_doc_manifest(
                db, doc["document_id"], 0, len(text), "全书范围", depth="quick", strategy_mode="hybrid_rag",
            )
            primary = _FakeAsyncModel([
                {
                    "action": "finish",
                    "brief_note": "首轮预检索已直接命中第三回密信场景，单轮锁证并作答。",
                    "tool_calls": [
                        {
                            "name": "pin_evidence",
                            "arguments_json": json.dumps({
                                "claim_type": "attribution",
                                "attribution": "沈砚",
                                "proposition": "沈砚说信里的印章是假的。",
                                "quote": "这封信里的印章是假的。",
                            }),
                        }
                    ],
                    "final_answer": {
                        "summary": "沈砚说信里的印章是假的。",
                        "limitations": "已基于首轮预检索命中的第三回正文逐字核验。",
                        "sections": [],
                        "follow_up_suggestions": ["这封假密信是谁寄来的？"],
                    },
                },
                {"supported_evidence_ids": ["E1"], "supported_section_indices": [0],
                 "summary_supported": True, "needs_revision": False},
            ])
            # 不传独立 reviewer（review_model=None），模拟未单独配置复核模型的默认快速对话场景
            res = await research_harness.run_harness_research(
                db, manifest, "沈砚对火漆密信是怎么处理的？", [], primary, review_model=None,
                strategy_mode="hybrid_rag",
            )
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["attempts"], 2)
            self.assertEqual(primary.calls[-1][0], research_harness_spec.HARNESS_VERIFY_PROMPT)
            self.assertEqual(len(res["verified_evidences"]), 1)
            self.assertEqual(res["verified_evidences"][0]["quote"], "这封信里的印章是假的。")
            self.assertTrue(any(step["tool"] == "zero_step_prefetch" for step in res["trace"]))


    async def test_wiki_compile_cannot_send_without_matching_preview(self):
        with closing(corpus.open_library(self.db_path)) as db:
            preview, _ = wiki_topics._wiki_compile_preview(db, self.philo_id, None, "auto")
            self.assertTrue(preview["chapter_indices"])
        with patch.object(wiki_topics, "_WikiCompileModel") as model:
            for preview_id in (None, "stale"):
                with self.subTest(preview_id=preview_id):
                    with self.assertRaisesRegex(wiki_topics.WikiTopicError, "重新确认"):
                        await wiki_topics._cancellable_compile_llm_wiki(
                            self.db_path, self.philo_id, preview["chapter_indices"], "auto", None, preview_id,
                        )
            model.assert_not_called()

    async def test_refused_or_timed_out_map_never_reaches_delivery(self):
        with closing(corpus.open_library(self.db_path)) as db:
            manifest = research_harness.build_single_doc_manifest(
                db, self.short_id, 0, len(self.short_novel), "全书范围",
            )

            async def draft_map(runtime, *args, **kwargs):
                pin = runtime.dispatch("pin_evidence", {
                    "quote": "当年未回头，如今倒念旧了。", "proposition": "人物说自己念旧。",
                    "claim_type": "attribution", "attribution": "林知远",
                })
                self.assertTrue(pin["ok"])
                drawn = runtime.dispatch("render_topic_map", {
                    "title": "夜雪和铜炉", "visual_form": "tree",
                    "nodes": [
                        {"id": "root", "label": "铜炉"},
                        {"id": "return", "parent_id": "root", "label": "铜炉引发返乡",
                         "evidence_ids": [pin["evidence_id"]]},
                    ],
                })
                self.assertTrue(drawn["ok"], drawn)
                return {"summary": "人物说自己念旧。"}, 1, []

            def time_out(_payload):
                raise research_harness.EngineError("复核超时。")

            declined = {
                "supported_evidence_ids": ["E1"], "supported_section_indices": [0],
                "summary_supported": True, "needs_revision": True, "critique": "删除没有依据的返乡情节。",
            }
            with patch.object(research_harness, "_run_structured_action_loop", draft_map):
                for review in (declined, time_out):
                    outcome = await research_harness.run_harness_research(
                        db, manifest, "画一张铜炉的思维导图", [], object(), _FakeAsyncModel([review]),
                        enable_wiki_writeback=False,
                    )
                    self.assertEqual(outcome["diagrams"], [])
                    self.assertIn("导图尚未通过", outcome["limitations"])

    async def test_no_pins_withholds_model_summary(self):
        with closing(corpus.open_library(self.db_path)) as db:
            manifest = research_harness.build_single_doc_manifest(
                db, self.short_id, 0, len(self.short_novel), "全书范围",
            )
            runtime = research_harness.ResearchHarnessRuntime(db, manifest)
            model = _FakeAsyncModel([])
            draft = {"summary": "主角登上了月球。", "limitations": "原文明确记载登月。"}
            outcome = await research_harness.verify_harness_deliverable(runtime, "主角的结局？", draft, model)
            self.assertEqual(outcome["status"], "insufficient_evidence")
            self.assertNotIn("月球", outcome["summary"])
            self.assertNotIn("登月", outcome["limitations"])
            self.assertEqual(model.calls, [])


if __name__ == "__main__":
    unittest.main()
