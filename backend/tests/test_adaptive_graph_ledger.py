"""体裁自适应知识图谱、时态账本、[S01] 编号引文、宿主级防剧透硬锁与 PPR 多跳检索验收测试。"""

import asyncio
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import book_profiler as bp
import corpus
import hybrid_long_rag as hlr
import knowledge_engine as ke
import llm_wiki_engine as lw
import research_harness as rh
import semantic_index as sem


class _MockSegmentModel:
    """模拟轻量模型：只输出 segment_ids（不手抄 quote），验证 [S01] 编号引文确定性定位。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.idx = 0
        self.tokens_reported = True
        self.prompt_tokens = 120
        self.completion_tokens = 60

    async def request(self, _prompt, _payload, _schema):
        out = self.responses[min(self.idx, len(self.responses) - 1)]
        self.idx += 1
        return out


class AdaptiveGraphLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "subtext.sqlite"
        self.book_text = (
            "第一章 初遇黑衣老者\n"
            "萧炎在后山拾得一枚古朴青铜古镜，镜面泛起微光。旁边的黑衣老者低声道：此物藏着旧日秘密，切记规则一不可直视镜心。\n\n"
            "第二章 神秘同盟\n"
            "萧炎与纳兰嫣然在药坊碰面，随后萧炎又结识了炼药师海波东，二人达成同盟。\n\n"
            "第三章 远古线索\n"
            "典籍记载，青铜古镜曾属于上古炼药宗师，镜心封印着残魂，唯有异火方可开启。\n\n"
            "第四章 真名揭晓与大结局\n"
            "大战之中，黑衣老者终于现身微笑道：老夫真名叫做药尘，当年遭徒弟背叛而假死隐匿。青铜古镜的旧日秘密至此彻底揭晓。\n"
        )
        book_file = Path(self.tmp.name) / "novel.txt"
        book_file.write_text(self.book_text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            imported = corpus.import_document(db, book_file)["document"]
            self.doc_id = imported["document_id"]
            self.snapshot_hash = db.execute(
                "SELECT text_hash FROM source_documents WHERE document_id = ?", (self.doc_id,)
            ).fetchone()["text_hash"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_short_book_skips_background_semantic_index(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.row_factory = sqlite3.Row
            st_skip = sem.ensure_local_semantic_index(db, self.doc_id, skip_short=True)
            self.assertEqual(st_skip["status"], "not_built")
            self.assertTrue(st_skip.get("skipped_short"))
            # 显式构建或测试默认（skip_short=False）依然可正常构建
            st_built = sem.ensure_local_semantic_index(db, self.doc_id, skip_short=False)
            self.assertEqual(st_built["status"], "ready")

    def test_genre_adaptive_profile_graph_modes(self):
        self.assertEqual(bp.resolve_graph_mode("short", "fiction_narrative"), ("compact_short", "书内脉络", True))
        self.assertEqual(bp.resolve_graph_mode("long", "philosophy_psychology"), ("concept_argument", "概念与论证", False))
        self.assertEqual(bp.resolve_graph_mode("long", "biography_nonfiction"), ("chronicle_network", "编年与人物", False))
        self.assertEqual(bp.resolve_graph_mode("long", "fiction_narrative"), ("narrative_ledger", "人物与关系", False))

    def test_segment_id_grounding_and_state_ledger_commit(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.row_factory = sqlite3.Row
            preview = ke.preview_knowledge_build(db, self.doc_id)
            self.assertTrue(preview["excerpts"])
            extract_resp = {
                "entities": [
                    {
                        "name": "药尘",
                        "entity_kind": "person",
                        "aliases": ["黑衣老者"],
                        "role_summary": "隐匿于古镜中的上古宗师",
                        "facts": [
                            {
                                "claim_type": "explicit_fact",
                                "content": "黑衣老者提醒不可直视镜心",
                                "attribution": "",
                                "excerpt_index": 0,
                                "segment_ids": ["S02"],
                                "quote": "",
                            }
                        ],
                    }
                ],
                "relationships": [
                    {
                        "source_name": "萧炎",
                        "target_name": "海波东",
                        "relation_kind": "alliance",
                        "label": "结盟合作",
                        "narrative_stage": "第二章",
                        "claim_type": "explicit_fact",
                        "content": "萧炎与海波东在第二章达成同盟",
                        "excerpt_index": 0,
                        "segment_ids": ["S04"],
                        "quote": "",
                    }
                ],
                "events": [],
                "state_entries": [
                    {
                        "entity_name": "青铜古镜",
                        "state_category": "foreshadowing",
                        "state_key": "旧日秘密",
                        "state_value": "镜中藏有旧日秘密且规则一不可直视镜心",
                        "thread_status": "open",
                        "time_label": "第一章",
                        "excerpt_index": 0,
                        "segment_ids": ["S02"],
                        "quote": "",
                    }
                ],
            }
            review_resp = {
                "approved_entity_facts": [0],
                "approved_relationships": [0],
                "approved_events": [],
                "approved_state_entries": [0],
            }
            model = _MockSegmentModel([extract_resp, review_resp])
            out = asyncio.run(ke.extract_and_review_knowledge(preview, model))
            receipt = ke.commit_knowledge_proposal(
                db,
                self.doc_id,
                out["proposal"],
                source_kind="private_on_demand",
                coverage_label="单测抽取",
                scope_start=0,
                scope_end=len(self.book_text),
                license_note="单测",
                provider="mock",
            )
            self.assertGreaterEqual(receipt["grounded_count"], 2)
            world = ke.get_narrative_world(db, self.doc_id)
            self.assertTrue(world["state_ledger"])
            self.assertEqual(world["foreshadowing_open_count"], 1)

    def test_host_spoiler_lock_zero_leakage_and_alias_masking_and_bfs(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.row_factory = sqlite3.Row
            # 构造第 1 章出场黑衣老者 + 第 4 章揭晓真名“药尘”及伏笔回收
            ke.commit_knowledge_proposal(
                db,
                self.doc_id,
                {
                    "entities": [
                        {
                            "name": "药尘",
                            "entity_kind": "person",
                            "aliases": ["黑衣老者"],
                            "alias_reveals": [
                                {"alias": "黑衣老者", "first_chapter_index": 1, "reveal_chapter_index": 1},
                                {"alias": "药尘", "first_chapter_index": 1, "reveal_chapter_index": 4},
                            ],
                            "role_summary": "神秘强者",
                            "facts": [
                                {
                                    "claim_type": "explicit_fact",
                                    "content": "第一章以黑衣老者身份现身提醒规则",
                                    "quote": "旁边的黑衣老者低声道：此物藏着旧日秘密，切记规则一不可直视镜心。",
                                },
                                {
                                    "claim_type": "explicit_fact",
                                    "content": "第四章自曝真名药尘",
                                    "quote": "老夫真名叫做药尘，当年遭徒弟背叛而假死隐匿。",
                                },
                            ],
                        },
                        {
                            "name": "萧炎",
                            "entity_kind": "person",
                            "aliases": [],
                            "role_summary": "主角",
                            "facts": [
                                {
                                    "claim_type": "explicit_fact",
                                    "content": "第一章拾得青铜古镜",
                                    "quote": "萧炎在后山拾得一枚古朴青铜古镜，镜面泛起微光。",
                                }
                            ],
                        },
                        {
                            "name": "海波东",
                            "entity_kind": "person",
                            "aliases": [],
                            "role_summary": "炼药师",
                            "facts": [
                                {
                                    "claim_type": "explicit_fact",
                                    "content": "第二章与萧炎结盟",
                                    "quote": "随后萧炎又结识了炼药师海波东，二人达成同盟。",
                                }
                            ],
                        },
                    ],
                    "relationships": [
                        {
                            "source_name": "药尘",
                            "target_name": "萧炎",
                            "relation_kind": "master_disciple",
                            "label": "指点禁忌",
                            "narrative_stage": "第一章",
                            "claim_type": "explicit_fact",
                            "content": "黑衣老者在第一章指点萧炎规则",
                            "quote": "旁边的黑衣老者低声道：此物藏着旧日秘密，切记规则一不可直视镜心。",
                        },
                        {
                            "source_name": "萧炎",
                            "target_name": "海波东",
                            "relation_kind": "alliance",
                            "label": "结盟合作",
                            "narrative_stage": "第二章",
                            "claim_type": "explicit_fact",
                            "content": "第二章达成同盟",
                            "quote": "随后萧炎又结识了炼药师海波东，二人达成同盟。",
                        },
                    ],
                    "events": [],
                    "state_entries": [
                        {
                            "entity_name": "青铜古镜",
                            "state_category": "foreshadowing",
                            "state_key": "旧日秘密",
                            "state_value": "规则一不可直视镜心",
                            "thread_status": "open",
                            "time_label": "第一章",
                            "quote": "旁边的黑衣老者低声道：此物藏着旧日秘密，切记规则一不可直视镜心。",
                        },
                        {
                            "entity_name": "青铜古镜",
                            "state_category": "foreshadowing",
                            "state_key": "旧日秘密",
                            "state_value": "秘密在第四章彻底揭晓",
                            "thread_status": "resolved",
                            "time_label": "第四章",
                            "quote": "青铜古镜的旧日秘密至此彻底揭晓。",
                        },
                    ],
                },
                source_kind="private_on_demand",
                coverage_label="全书测试",
                scope_start=0,
                scope_end=len(self.book_text),
                license_note="单测",
                provider="mock",
            )

            # 1) 开启防剧透硬锁：仅读至第 2 章
            manifest = rh.build_single_doc_manifest(
                db, self.doc_id, 0, len(self.book_text), "全书范围", depth="deep", max_chapter_index=2,
            )
            rt = rh.ResearchHarnessRuntime(db, manifest)

            # 词法检索绝对不能搜到第 4 章的“药尘”或“假死”
            lex = rt.dispatch("search_lexical", {"queries": ["药尘", "假死", "异火"]})
            self.assertEqual(lex["total_hits"], 0)

            # 整章阅读第 4 章必须被拒绝
            ch4 = rt.dispatch("read_chapter", {"chapter_index": 4})
            self.assertFalse(ch4["ok"])

            # 时态知识账本查询：第 2 章视角下“药尘”必须被遮蔽为“黑衣老者”，且伏笔仍为 open，不暴露“彻底揭晓”
            ledger_res = rt.dispatch("query_knowledge_ledger", {"connect_between": ["黑衣老者", "海波东"]})
            self.assertTrue(ledger_res["ok"])
            names = [e["name"] for e in ledger_res["entities"]]
            self.assertIn("黑衣老者", names)
            self.assertNotIn("药尘", names)
            self.assertTrue(ledger_res["shortest_path"]["found"])
            self.assertEqual(ledger_res["shortest_path"]["hops_count"], 2)
            # 确认第 4 章的伏笔回收记录完全未泄露
            self.assertTrue(all("彻底揭晓" not in st["state_value"] for st in ledger_res["state_ledger"]))

            # 2) 全书模式下（无防剧透锁）：可以查到“药尘”且旧伏笔已被自动封口
            full_world = ke.get_narrative_world(db, self.doc_id)
            full_names = [e["name"] for e in full_world["entities"]]
            self.assertIn("药尘", full_names)
            self.assertEqual(full_world["foreshadowing_open_count"], 0)

    def test_ppr_multihop_bridge_expansion_speed_and_recall(self):
        # 构造一本 20 章文本：第 1 章提“主角林默”与稀有桥接词“九幽寒玉”，第 18 章只提“九幽寒玉”与“玄阴丹”（不提林默）
        parts = []
        for i in range(1, 21):
            if i == 1:
                parts.append(f"第{i}章 开端\n林默在古墓中拾得一块温润的九幽寒玉，将其贴身藏好。\n" + ("普通日常描写。" * 180))
            elif i == 18:
                parts.append(f"第{i}章 秘法揭秘\n药典云：唯有九幽寒玉方可炼制绝品玄阴丹，解百毒。\n" + ("普通日常描写。" * 180))
            else:
                parts.append(f"第{i}章 过渡章节\n" + (f"旅途见闻与山川风貌记录第{i}卷。" * 180))
        long_text = "\n\n".join(parts)
        f = Path(self.tmp.name) / "long_ppr.txt"
        f.write_text(long_text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            doc_info = corpus.import_document(db, f)["document"]
            doc_id = doc_info["document_id"]
            manifest = rh.build_single_doc_manifest(db, doc_id, 0, len(long_text), "全书", depth="deep")
            rt = rh.ResearchHarnessRuntime(db, manifest)

            t0 = time.perf_counter()
            res = rt.dispatch("ppr_multihop_search", {"seed_terms": ["林默"], "top_windows": 4})
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertTrue(res["ok"])
            self.assertLess(elapsed_ms, 200.0)
            self.assertIn("九幽寒玉", res["bridge_terms_discovered"])
            # 验证多跳成功捞出第 18 章的“玄阴丹”段落（即便该章未出现种子词“林默”）
            all_text = "\n".join(w["text"] for w in res["windows"])
            self.assertIn("玄阴丹", all_text)
            self.assertTrue(any(w["is_multihop_bridge"] for w in res["windows"]))

    def test_verified_chat_turn_writeback_updates_state_ledger(self):
        with closing(corpus.open_library(self.db_path)) as db:
            # 先建立主角与古镜基础实体
            ke.commit_knowledge_proposal(
                db,
                self.doc_id,
                {
                    "entities": [
                        {
                            "name": "萧炎",
                            "entity_kind": "person",
                            "aliases": [],
                            "role_summary": "主角",
                            "facts": [
                                {
                                    "claim_type": "explicit_fact",
                                    "content": "后山拾得古镜",
                                    "quote": "萧炎在后山拾得一枚古朴青铜古镜，镜面泛起微光。",
                                }
                            ],
                        }
                    ],
                    "relationships": [],
                    "events": [],
                },
                source_kind="private_on_demand",
                coverage_label="初始测试",
                scope_start=0,
                scope_end=len(self.book_text),
                license_note="单测",
                provider="mock",
            )
            q_quote = "萧炎在后山拾得一枚古朴青铜古镜，镜面泛起微光。"
            q_start = self.book_text.find(q_quote)
            wb = ke.writeback_verified_turn_to_knowledge(
                db,
                self.doc_id,
                self.snapshot_hash,
                [
                    {
                        "source_kind": "work",
                        "document_id": self.doc_id,
                        "claim_type": "explicit_fact",
                        "proposition": "萧炎在第一章拾得并持有青铜古镜",
                        "quote": q_quote,
                        "start_offset": q_start,
                        "end_offset": q_start + len(q_quote),
                        "chapter": "第一章 初遇黑衣老者",
                    }
                ],
                question="萧炎获得了什么道具？",
            )
            self.assertGreaterEqual(wb["added_states"], 1)
            world = ke.get_narrative_world(db, self.doc_id)
            self.assertTrue(any(st["state_category"] == "inventory" and st["entity_name"] == "萧炎" for st in world["state_ledger"]))

    def test_chapter_protagonist_and_temporal_relationship_evolution(self):
        # 构造分章视角主角与跨章情感转变：第1章萧炎与海波东“同盟”，第2章由海波东单章挑大梁，第3章二人情感破裂变为“反目”
        arc_text = (
            "第一章 初结同盟\n"
            "萧炎与海波东握手言和，正式结为生死同盟，共同探寻古墓。\n\n"
            "第二章 冰皇独行\n"
            "海波东独自镇守漠城，海波东迎战强敌加刑天，海波东立下死誓护城，海波东击败来犯刺客。\n\n"
            "第三章 理念决裂\n"
            "因古墓秘宝归属分歧，萧炎与海波东彻底反目成仇，拔剑相向。\n"
        )
        f = Path(self.tmp.name) / "arc_evolution.txt"
        f.write_text(arc_text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            ke.prepare_knowledge_tables(db)
            doc_id = corpus.import_document(db, f)["document"]["document_id"]
            ke.commit_knowledge_proposal(
                db,
                doc_id,
                {
                    "entities": [
                        {
                            "name": "萧炎",
                            "entity_kind": "person",
                            "aliases": [],
                            "role_summary": "青年修士",
                            "facts": [
                                {
                                    "claim_type": "explicit_fact",
                                    "content": "第一章结盟探墓",
                                    "quote": "萧炎与海波东握手言和，正式结为生死同盟，共同探寻古墓。",
                                }
                            ],
                        },
                        {
                            "name": "海波东",
                            "entity_kind": "person",
                            "aliases": ["冰皇"],
                            "role_summary": "漠城守护者",
                            "facts": [
                                {
                                    "claim_type": "explicit_fact",
                                    "content": "第二章独自镇守漠城",
                                    "quote": "海波东独自镇守漠城，海波东迎战强敌加刑天，海波东立下死誓护城，海波东击败来犯刺客。",
                                }
                            ],
                        },
                    ],
                    "relationships": [
                        {
                            "source_name": "萧炎",
                            "target_name": "海波东",
                            "relation_kind": "alliance",
                            "label": "同盟",
                            "narrative_stage": "第一章",
                            "claim_type": "explicit_fact",
                            "content": "第一章结为生死同盟",
                            "quote": "萧炎与海波东握手言和，正式结为生死同盟，共同探寻古墓。",
                        },
                        {
                            "source_name": "萧炎",
                            "target_name": "海波东",
                            "relation_kind": "conflict",
                            "label": "反目",
                            "narrative_stage": "第三章",
                            "claim_type": "explicit_fact",
                            "content": "第三章因秘宝分歧彻底反目",
                            "quote": "因古墓秘宝归属分歧，萧炎与海波东彻底反目成仇，拔剑相向。",
                        },
                    ],
                    "events": [
                        {
                            "title": "漠城独战",
                            "summary": "海波东独自迎战强敌护城",
                            "event_kind": "actual",
                            "time_label": "第二章",
                            "story_order_hint": 2,
                            "location": "漠城",
                            "participants": ["海波东"],
                            "quote": "海波东独自镇守漠城，海波东迎战强敌加刑天，海波东立下死誓护城，海波东击败来犯刺客。",
                        }
                    ],
                },
                source_kind="private_on_demand",
                coverage_label="分章演进测试",
                scope_start=0,
                scope_end=len(arc_text),
                license_note="单测",
                provider="mock",
            )

            # 截至第 2 章：尚未发生第 3 章的“反目”，关系只有第 1 章的“同盟”，且第 2 章高频出场让海波东具备独立活跃章回 [1, 2]
            w_ch2 = ke.get_narrative_world(db, doc_id, max_chapter_index=2)
            self.assertEqual(len(w_ch2["relationships"]), 1)
            self.assertEqual(w_ch2["relationships"][0]["label"], "同盟")
            hai_ch2 = next(e for e in w_ch2["entities"] if e["name"] == "海波东")
            self.assertIn(2, hai_ch2["active_chapters"])

            # 全书（第 3 章后）：两条阶段关系按时间顺序并存（第1章同盟 -> 第3章反目），各自携带准确的章回区间
            w_full = ke.get_narrative_world(db, doc_id)
            self.assertEqual([r["label"] for r in w_full["relationships"]], ["同盟", "反目"])
            self.assertEqual(w_full["relationships"][-1]["last_chapter_index"], 3)

    def test_import_persists_book_genre_badge_and_supports_manual_override(self):
        novel_file = Path(self.tmp.name) / "死考副本.txt"
        novel_file.write_text(
            "第一章 刑场\n“轮到你进考场了。”夜林笑了笑，眼神平静地望向走廊尽头。\n" * 18,
            encoding="utf-8",
        )
        with closing(corpus.open_library(self.db_path)) as db:
            imported = corpus.import_document(db, novel_file)["document"]
            self.assertEqual(imported["primary_genre"], "fiction_narrative")
            self.assertEqual(imported["short_genre_label"], "小说")

            listed = [d for d in corpus.list_documents(db) if d["document_id"] == imported["document_id"]][0]
            self.assertEqual(listed["short_genre_label"], "小说")

            # 用户手动改标为人物传记后应持久锁定，重算画像也不丢失
            updated = corpus.update_document_genre(db, imported["document_id"], "biography_nonfiction")
            self.assertEqual(updated["primary_genre"], "biography_nonfiction")
            self.assertEqual(updated["short_genre_label"], "传记纪实")
            recomputed = bp.compute_book_profile(db, imported["document_id"], force=True)
            self.assertEqual(recomputed["primary_genre"], "biography_nonfiction")
            self.assertTrue(recomputed["user_override"])

    def test_genre_adaptive_harness_tool_policy(self):
        # 1) 短篇作品：只挂全文直读与核心锁证，不挂冗余长篇 RAG / RLM / Wiki
        p_short = rh.resolve_genre_tool_policy(
            {"genre": "fiction_narrative", "length_tier": "short", "resolved_strategy": "direct_full"},
            max_doc_span=20_000, has_subagent=True, has_wiki=True,
        )
        short_names = [t["function"]["name"] for t in rh.openai_tools_spec(
            allow_full_book=p_short["allow_full_book"],
            allow_rlm=p_short["allow_rlm"],
            allow_wiki=p_short["allow_wiki"],
            allow_rag=p_short["allow_rag"],
            allow_wiki_compile=p_short["allow_wiki_compile"],
            genre=p_short["genre"],
        )]
        self.assertIn("load_full_book", short_names)
        self.assertNotIn("hybrid_long_rag", short_names)
        self.assertNotIn("wiki_compile_range", short_names)

        # 2) 长篇小说：挂长窗场景 RAG、PPR 多跳、人物状态账本与 RLM，不挂哲学 Wiki 编译，账本不暴露无关年份参数
        p_novel = rh.resolve_genre_tool_policy(
            {"genre": "fiction_narrative", "length_tier": "mega", "resolved_strategy": "hybrid_rag"},
            max_doc_span=1_100_000, has_subagent=True, has_wiki=True,
        )
        novel_tools = rh.openai_tools_spec(
            allow_full_book=p_novel["allow_full_book"],
            allow_rlm=p_novel["allow_rlm"],
            allow_wiki=p_novel["allow_wiki"],
            allow_rag=p_novel["allow_rag"],
            allow_wiki_compile=p_novel["allow_wiki_compile"],
            genre=p_novel["genre"],
        )
        novel_names = [t["function"]["name"] for t in novel_tools]
        self.assertIn("hybrid_long_rag", novel_names)
        self.assertIn("ppr_multihop_search", novel_names)
        self.assertNotIn("wiki_compile_range", novel_names)
        ledger_tool = next(t for t in novel_tools if t["function"]["name"] == "query_knowledge_ledger")
        self.assertNotIn("year_min", ledger_tool["function"]["parameters"]["properties"])

        # 3) 传记与哲学专著：挂载 Wiki 编译，且传记暴露年份编年参数
        p_bio = rh.resolve_genre_tool_policy(
            {"genre": "biography_nonfiction", "length_tier": "long", "resolved_strategy": "llm_wiki"},
            max_doc_span=300_000, has_subagent=True, has_wiki=True,
        )
        bio_tools = rh.openai_tools_spec(
            allow_full_book=p_bio["allow_full_book"],
            allow_rlm=p_bio["allow_rlm"],
            allow_wiki=p_bio["allow_wiki"],
            allow_rag=p_bio["allow_rag"],
            allow_wiki_compile=p_bio["allow_wiki_compile"],
            genre=p_bio["genre"],
        )
        bio_names = [t["function"]["name"] for t in bio_tools]
        self.assertIn("wiki_compile_range", bio_names)
        bio_ledger = next(t for t in bio_tools if t["function"]["name"] == "query_knowledge_ledger")
        self.assertIn("year_min", bio_ledger["function"]["parameters"]["properties"])

    def test_fulltext_scan_coverage_incremental_commit_and_resume_without_gaps(self):
        # 构造 4 章连载小说：第 1 章夜林入狱，第 2 章贺铮登场自我介绍，第 3 章张铁协作，第 4 章后期伏笔
        chap_texts = [
            "第1章 刚下刑场\n夜林坐在重监室内，年轻军官冷声道：“你情况特殊。”\n" + ("夜林神色平静地观察档案边缘。" * 60),
            "第2章 死考大厅\n金属大厅内，贺铮面带微笑开口道：“首先恭喜各位进入了死亡高考，我叫贺铮。”夜林轻声说道：“有意思。”他下意识看向四周，扭头盯着光罩。\n" + ("大厅内考生面面相觑。" * 60),
            "第3章 抉择破门\n贺铮看向夜林说道：“小子，你怎么想？”张铁连忙跟在两人身后。\n" + ("硫酸在走廊蔓延。" * 60),
            "第4章 终局计划\n地下深处，一份名为拯救计划的最高机密浮出水面，夜林与贺铮并肩突围。\n" + ("风暴席卷整座基地。" * 60),
        ]
        full_novel = "全球死考测试\n\n" + "\n\n".join(chap_texts)
        f = Path(self.tmp.name) / "fulltext_resume.txt"
        f.write_text(full_novel, encoding="utf-8")

        with closing(corpus.open_library(self.db_path)) as db:
            ke.prepare_knowledge_tables(db)
            doc_id = corpus.import_document(db, f)["document"]["document_id"]
            source = ke.load_doc(db, doc_id)
            # 1) 验证预筛器过滤“下意识”“扭头”“他下意识”，并将“夜林轻声”归一为“夜林”
            cast, _ = ke._prescreen_cast_and_scenes(db, source, 0, len(full_novel), "fiction_narrative")
            cast_names = {c["name"] for c in cast}
            self.assertNotIn("下意识", cast_names)
            self.assertNotIn("扭头", cast_names)
            self.assertNotIn("他下意识", cast_names)
            self.assertNotIn("夜林轻声", cast_names)

            # 2) 验证小说模式 Schema 严禁暴露 supports / critiques 等哲学枚举
            fiction_schema = ke.build_extract_schema("fiction_narrative")
            rel_enum = fiction_schema["properties"]["relationships"]["items"]["properties"]["relation_kind"]["enum"]
            self.assertNotIn("supports", rel_enum)
            self.assertNotIn("critiques", rel_enum)
            self.assertIn("alliance", rel_enum)

            # 3) 先仅全文本精扫前 2 章（覆盖第 1–2 章，确保第 2 章贺铮 100% 在窗口内）
            markers = ke._load_chapter_markers(db, doc_id, len(full_novel))
            ch2_end = markers[1]["end_offset"]
            prev_ch12 = ke.preview_knowledge_build(
                db, doc_id, scope_start=0, scope_end=ch2_end, scope_label="前2章全文本", scan_mode="full_text",
            )
            self.assertEqual(prev_ch12["scan_mode"], "full_text")
            joined_ch12 = "".join(e["text"] for e in prev_ch12["excerpts"])
            self.assertIn("我叫贺铮", joined_ch12)

            extract_ch12 = {
                "entities": [
                    {
                        "name": "夜林",
                        "entity_kind": "person",
                        "aliases": [],
                        "role_summary": "核心人物考生",
                        "facts": [{"claim_type": "explicit_fact", "content": "在重监室观察档案", "excerpt_index": 0, "segment_ids": ["S01"], "quote": ""}],
                    },
                    {
                        "name": "贺铮",
                        "entity_kind": "person",
                        "aliases": [],
                        "role_summary": "资深考生",
                        "facts": [{"claim_type": "attribution", "content": "自我介绍名叫贺铮并讲解死考", "attribution": "贺铮", "excerpt_index": 1, "segment_ids": ["S02"], "quote": ""}],
                    },
                ],
                "relationships": [
                    {
                        "source_name": "贺铮",
                        "target_name": "夜林",
                        "relation_kind": "supports",  # 模拟弱模型误吐 supports，验证自动归一为 alliance
                        "label": "初遇试探",
                        "narrative_stage": "第2章",
                        "claim_type": "explicit_fact",
                        "content": "贺铮在大厅向夜林等人介绍规则，夜林回应",
                        "excerpt_index": 1,
                        "segment_ids": ["S02"],
                        "quote": "",
                    }
                ],
                "events": [],
                "state_entries": [],
            }
            review_ok = {
                "approved_entity_facts": [0, 1],
                "approved_relationships": [0],
                "approved_events": [],
                "approved_state_entries": [],
            }
            model_12 = _MockSegmentModel([extract_ch12, review_ok])

            def commit_cb(b_idx, _total_b, batch_ex, b_prop, ch_desc):
                ke.commit_knowledge_proposal(
                    db, doc_id, b_prop,
                    source_kind="private_on_demand", coverage_label=f"全文本 · {ch_desc}",
                    scope_start=batch_ex[0]["start_offset"], scope_end=batch_ex[-1]["end_offset"],
                    license_note="单测", provider="mock",
                    allow_empty=True, record_fulltext_range=True,
                )

            asyncio.run(ke.extract_and_review_knowledge(prev_ch12, model_12, on_batch_proposal=commit_cb))
            w_partial = ke.get_narrative_world(db, doc_id)
            cov = w_partial["scan_coverage"]
            self.assertEqual(cov["scanned_chapters"], 2)
            self.assertEqual(cov["total_chapters"], 4)
            self.assertFalse(cov["is_complete"])
            self.assertEqual(cov["next_unscanned_chapter"], 3)
            # 验证误吐的 supports 已被归一为小说人际关系 alliance，且贺铮准确位于第 2 章
            self.assertEqual(w_partial["relationships"][0]["relation_kind"], "alliance")
            hz = next(e for e in w_partial["entities"] if e["name"] == "贺铮")
            self.assertEqual(hz["first_chapter_index"], 2)

            # 4) 执行断点续扫（resume_unscanned=True）：自动跳过已扫的第 1–2 章，仅扫描第 3–4 章！
            prev_resume = ke.preview_knowledge_build(
                db, doc_id, scope_start=0, scope_end=len(full_novel),
                scope_label="断点续扫", scan_mode="full_text", resume_unscanned=True,
            )
            self.assertGreaterEqual(prev_resume["excerpts"][0]["start_offset"], markers[2]["start_offset"])
            # 已知实体种子已自动带入（含夜林、贺铮）
            seed_names = {s["name"] for s in prev_resume["existing_entities"]}
            self.assertIn("贺铮", seed_names)

            extract_ch34 = {
                "entities": [],
                "relationships": [],
                "events": [],
                "state_entries": [
                    {
                        "entity_name": "拯救计划",
                        "state_category": "foreshadowing",
                        "state_key": "最高机密",
                        "state_value": "第4章提及拯救计划机密",
                        "thread_status": "open",
                        "time_label": "第4章",
                        "excerpt_index": 1,
                        "segment_ids": ["S02"],
                        "quote": "",
                    }
                ],
            }
            review_34 = {
                "approved_entity_facts": [],
                "approved_relationships": [],
                "approved_events": [],
                "approved_state_entries": [0],
            }
            model_34 = _MockSegmentModel([extract_ch34, review_34])
            asyncio.run(ke.extract_and_review_knowledge(prev_resume, model_34, on_batch_proposal=commit_cb))

            w_done = ke.get_narrative_world(db, doc_id)
            self.assertTrue(w_done["scan_coverage"]["is_complete"])
            self.assertEqual(w_done["scan_coverage"]["scanned_chapters"], 4)
            # 验证第 4 章的抽象伏笔“拯救计划”自动归类为 thread 且绝不会因无个人 fact 污染第 1 章（first_chapter_index == 4）
            plan_ent = next(e for e in w_done["entities"] if e["name"] == "拯救计划")
            self.assertEqual(plan_ent["entity_kind"], "thread")
            self.assertEqual(plan_ent["first_chapter_index"], 4)


if __name__ == "__main__":
    unittest.main()
