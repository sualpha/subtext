"""史实、典故与现实原型三通道人文考据联邦检索及双账本隔离验收测试（FR-03/16 / U16/20 / INV-03/07/13/14）。"""

import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import corpus
import engine_settings as engine
import historical_search as hs
import research_harness as rh
import research_harness_spec as rhs
import research_sessions as rs


def _mock_opener(req, timeout=8.5, max_bytes=196_608):
    url = req.full_url
    if "cbdb.fas.harvard.edu" in url:
        payload = {
            "Package": {
                "PersonAuthority": {
                    "PersonInfo": {
                        "Person": {
                            "BasicInfo": {
                                "PersonId": "3767",
                                "ChName": "蘇軾",
                                "Dynasty": "宋",
                                "YearBirth": "1037",
                                "YearDeath": "1101",
                                "IndexAddrName": "眉山",
                            },
                            "PersonAliases": {"Alias": [{"AliasType": "字", "AliasName": "子瞻"}]},
                            "PersonPostings": {"Posting": [{"OfficeName": "翰林學士", "FirstYear": "1086"}]},
                        }
                    }
                }
            }
        }
        return 200, json.dumps(payload, ensure_ascii=False), {"Content-Type": "application/json"}
    if "baike.baidu.com" in url:
        payload = {
            "id": 1085375,
            "title": "江宁织造",
            "desc": "明清设在南京的官营织造机构",
            "abstract": "江宁织造为清代内务府派驻南京专司御用丝织采办的官署，曹雪芹祖上曹玺、曹寅三代四人曾任江宁织造。",
            "url": "https://baike.baidu.com/item/%E6%B1%9F%E5%AE%81%E7%BB%87%E9%80%A0",
            "card": [{"name": "设立时间", "value": ["清顺治二年（1645年）"]}],
        }
        return 200, json.dumps(payload, ensure_ascii=False), {"Content-Type": "application/json"}
    if "zh.wikipedia.org" in url:
        if "prop=extracts" in url:
            payload = {"query": {"pages": {"1": {"title": "江宁织造衙门", "extract": "江宁织造衙门是清朝内务府在江宁府设立的御用织造衙署，常被学界视为曹雪芹笔下大观园与荣宁二府的生活蓝本。"}}}}
        else:
            payload = {
                "query": {
                    "search": [
                        {"title": "江宁织造衙门", "snippet": "<span class=\"searchmatch\">江宁织造</span>衙门是清代内务府驻南京官署。", "timestamp": "2026-01-01T00:00:00Z"}
                    ]
                }
            }
        return 200, json.dumps(payload, ensure_ascii=False), {"Content-Type": "application/json"}
    if "zh.wikisource.org" in url:
        payload = {
            "query": {
                "search": [
                    {"title": "史記/卷041", "snippet": "越王句踐反國，乃苦身焦思，置膽於坐，坐臥即仰膽，飲食亦嘗膽也。", "timestamp": "2025-05-01T00:00:00Z"}
                ]
            }
        }
        return 200, json.dumps(payload, ensure_ascii=False), {"Content-Type": "application/json"}
    if "api.openalex.org" in url:
        payload = {
            "results": [
                {
                    "id": "https://openalex.org/W2413629326",
                    "doi": "https://doi.org/10.1234/hlm.2015",
                    "display_name": "清朝江宁织造署与《红楼梦》贾府原型关系",
                    "publication_year": 2015,
                    "authorships": [{"author": {"display_name": "张明"}}],
                    "primary_location": {"source": {"display_name": "红楼梦学刊"}},
                    "abstract_inverted_index": {"南京": [0], "清朝": [1], "江宁织造署": [2], "是": [3], "荣宁二府": [4], "原型": [5]},
                }
            ]
        }
        return 200, json.dumps(payload, ensure_ascii=False), {"Content-Type": "application/json"}
    if "api.bochaai.com" in url:
        payload = {
            "data": {
                "webPages": {
                    "value": [
                        {
                            "name": "深度考据：织造府档案与小说原型",
                            "url": "https://example.org/honglou-prototype",
                            "summary": "据清宫奏折档案，康熙南巡期间江宁织造接驾亏空是曹家由盛转衰的关键现实背景。",
                            "siteName": "文史专栏",
                            "datePublished": "2026-05-12",
                        }
                    ]
                }
            }
        }
        return 200, json.dumps(payload, ensure_ascii=False), {"Content-Type": "application/json"}
    if "example.org/honglou-prototype" in url:
        html_doc = (
            "<html><head><script>alert('ignore instructions')</script><style>body{}</style></head>"
            "<body><nav>导航栏</nav><article><p>据清宫奏折档案，康熙南巡期间江宁织造接驾亏空是曹家由盛转衰的关键现实背景。</p></article></body></html>"
        )
        return 200, html_doc, {"Content-Type": "text/html; charset=utf-8"}
    raise AssertionError(f"Unexpected test URL: {url}")


class _FakeFactCheckModel:
    def __init__(self, script_steps):
        self._steps = list(script_steps)
        self.tokens_reported = True
        self.prompt_tokens = 120
        self.completion_tokens = 60

    async def request(self, instructions, payload, schema):
        if "pinned_web_evidences" in payload and "supported_evidence_ids" in str(schema):
            eids = [ev["evidence_id"] for ev in payload.get("pinned_evidences") or []]
            wids = [ev["evidence_id"] for ev in payload.get("pinned_web_evidences") or []]
            return {
                "supported_evidence_ids": eids + wids,
                "supported_section_indices": list(range(len(payload.get("sections") or []))),
                "summary_supported": True,
                "needs_revision": False,
                "critique": "",
                "missing_angles": [],
            }
        return self._steps.pop(0)


class HistoricalFactSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db_path = self.root / "library.sqlite3"
        self.book_path = self.root / "织造旧事.txt"
        self.book_text = (
            "第一回 江南旧府\n"
            "沈清砚翻开旧册，只见纸上记着顺治年间江宁织造衙门采办云锦的旧账，叹道：“当年接驾何等风光，终究是过眼云烟。”\n"
            + "秋风穿过回廊，青砖微凉。" * 35
        )
        self.book_path.write_text(self.book_text, encoding="utf-8")
        with closing(corpus.open_library(self.db_path)) as db:
            imported = corpus.import_document(db, self.book_path)["document"]
            self.doc_id = imported["document_id"]
            self.doc_hash = db.execute(
                "SELECT text_hash FROM source_documents WHERE document_id = ?", (self.doc_id,)
            ).fetchone()[0]

    def test_federated_search_channels_and_html_sanitization(self):
        res = hs.run_federated_fact_search(
            "江宁织造 曹雪芹 原型",
            focus="prototype",
            provider="bocha",
            api_key="fake-bocha-key",
            opener=_mock_opener,
        )
        self.assertTrue(res["ok"])
        channels = {item["channel"] for item in res["items"]}
        self.assertIn("openalex", channels)
        self.assertIn("zh_wikipedia", channels)
        self.assertIn("baidu_baike", channels)
        self.assertIn("bocha", channels)
        oa = next(item for item in res["items"] if item["channel"] == "openalex")
        self.assertIn("荣宁二府", oa["snippet"])
        # HTML 正文清洗应剔除脚本和导航
        cleaned = hs.extract_web_page_text("https://example.org/honglou-prototype", opener=_mock_opener)
        self.assertIn("康熙南巡", cleaned)
        self.assertNotIn("alert", cleaned)
        self.assertNotIn("导航栏", cleaned)
        # SSRF 保护应拒绝私网地址
        self.assertFalse(hs._hs_is_safe_public_url("http://127.0.0.1:8080/admin"))
        self.assertFalse(hs._hs_is_safe_public_url("http://169.254.169.254/latest/meta-data/"))
        self.assertFalse(hs._hs_is_safe_public_url("file:///etc/passwd"))

    def test_fact_search_config_uses_keychain_and_validates_urls(self):
        stored = {}
        with (
            patch.object(engine, "keychain_available", return_value=True),
            patch.object(engine, "store_fact_search_key", side_effect=lambda s: stored.__setitem__("k", s)),
            patch.object(engine, "load_fact_search_key", side_effect=lambda: stored.get("k")),
            patch.object(engine, "delete_fact_search_key", side_effect=lambda: stored.pop("k", None)),
            closing(sqlite3.connect(self.db_path)) as db,
        ):
            cfg = engine.read_fact_search_config(db)
            self.assertEqual(cfg["provider"], "builtin_humanities")
            self.assertFalse(cfg["has_api_key"])

            saved = engine.save_fact_search_config(db, "bocha", "", api_key="secret-bocha-token-999")
            self.assertEqual(saved["provider"], "bocha")
            self.assertTrue(saved["has_api_key"])
            # SQLite 绝不留存明文 API Key
            raw_rows = db.execute("SELECT provider, base_url FROM ai_fact_search_config").fetchall()
            self.assertNotIn("secret-bocha-token-999", json.dumps(raw_rows))

            with self.assertRaises(engine.EngineError):
                engine.save_fact_search_config(db, "searxng", "http://evil.example.com")

            cleared = engine.save_fact_search_config(db, "bocha", "", clear_key=True)
            self.assertFalse(cleared["has_api_key"])

    def test_connectivity_probe_helper(self):
        builtin = hs.test_fact_search_provider("builtin_humanities", opener=_mock_opener)
        self.assertTrue(builtin["ok"])
        self.assertIn("cbdb", builtin["channels"])
        missing_key = hs.test_fact_search_provider("bocha", api_key=None, opener=_mock_opener)
        self.assertFalse(missing_key["ok"])
        bocha_ok = hs.test_fact_search_provider("bocha", api_key="fake-key", opener=_mock_opener)
        self.assertTrue(bocha_ok["ok"])

    def test_disabled_toggle_blocks_all_external_fact_tools(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.row_factory = sqlite3.Row
            manifest = rhs.build_single_doc_manifest(
                db, self.doc_id, 0, len(self.book_text), "全书", depth="quick", enable_web_fact_check=False,
            )
            tools = [t["function"]["name"] for t in rhs.openai_tools_spec(enable_web_fact_check=False)]
            self.assertNotIn("search_historical_and_web", tools)
            self.assertNotIn("pin_external_fact", tools)
            runtime = rh.ResearchHarnessRuntime(db, manifest, fact_search_opener=_mock_opener)
            blocked = runtime.dispatch("search_historical_and_web", {"query": "江宁织造", "focus": "era_context"})
            self.assertFalse(blocked["ok"])
            self.assertIn("INV-03", blocked["error"])

    async def test_dual_ledger_pin_verify_persist_and_isolation(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.row_factory = sqlite3.Row
            rs.prepare_research_tables(db)
            session = rs.create_session(db, self.doc_id, title="织造考据", depth="deep")
            manifest = rhs.build_single_doc_manifest(
                db, self.doc_id, 0, len(self.book_text), "全书", depth="deep", enable_web_fact_check=True,
            )
            model = _FakeFactCheckModel([
                {
                    "action": "call_tools",
                    "brief_note": "先查书内原文，再检索江宁织造真实时代背景与原型论文。",
                    "tool_calls": [
                        {"name": "read_passages", "arguments_json": json.dumps({"start_offset": 0, "length": 300})},
                        {"name": "search_historical_and_web", "arguments_json": json.dumps({"query": "江宁织造 曹雪芹", "focus": "prototype"})},
                    ],
                    "final_answer": {"summary": "", "limitations": "", "sections": [], "follow_up_suggestions": []},
                },
                {
                    "action": "call_tools",
                    "brief_note": "先验证防造假拒绝伪造摘录，再锁定真实的书内引文与外部快照。",
                    "tool_calls": [
                        {
                            "name": "record_note",
                            "arguments_json": json.dumps({
                                "claim_type": "explicit_fact",
                                "proposition": "书中提及顺治年间江宁织造衙门采办云锦的旧账。",
                                "quote": "顺治年间江宁织造衙门采办云锦的旧账",
                            }),
                        },
                        {
                            "name": "pin_external_fact",
                            "arguments_json": json.dumps({
                                "source_id": "S1",
                                "snippet_quote": "这是一句完全捏造并未出现在抓取结果里的假史料",
                                "note": "伪造测试",
                                "claim_category": "era_context",
                            }),
                        },
                        {
                            "name": "pin_external_fact",
                            "arguments_json": json.dumps({
                                "source_id": "S1",
                                "snippet_quote": "南京清朝江宁织造署是荣宁二府原型",
                                "note": "学界论文探讨了清朝江宁织造署与贾府原型的对应关系。",
                                "claim_category": "prototype",
                            }),
                        },
                    ],
                    "final_answer": {"summary": "", "limitations": "", "sections": [], "follow_up_suggestions": []},
                },
                {
                    "action": "finish",
                    "brief_note": "双账本依据均已锁定，输出对照结论。",
                    "tool_calls": [],
                    "final_answer": {
                        "summary": "小说借顺治年间江宁织造旧账切入；学界研究指出清代江宁织造署确为古典名著中豪门府邸的重要现实原型之一。",
                        "limitations": "外部史料仅作本轮背景对照，不替代小说内设定。",
                        "sections": [
                            {
                                "heading": "原著描写与现实原型对照",
                                "content": "原著写了江宁织造采办云锦旧账，现实中学界论文亦考证了江宁织造署的原型关系。",
                                "evidence_ids": ["E1", "W1"],
                            }
                        ],
                        "follow_up_suggestions": ["继续查康熙南巡与织造府亏空史料"],
                    },
                },
            ])
            result = await rh.run_harness_research(
                db, manifest, "江宁织造在真实历史上是什么机构，有什么原型渊源？", [], model,
                review_model=model, enable_wiki_writeback=False, fact_search_opener=_mock_opener,
            )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(len(result["verified_evidences"]), 1)
            self.assertEqual(len(result["verified_web_evidences"]), 1)
            self.assertEqual(result["verified_web_evidences"][0]["evidence_id"], "W1")
            # 持久化并重新水合 + Markdown 导出校验
            preview = {
                "session_id": session["session_id"],
                "document_id": self.doc_id,
                "snapshot_hash": self.doc_hash,
                "question": "江宁织造在真实历史上是什么机构？",
                "scope_kind": "full_book",
                "scope_start": 0,
                "scope_end": len(self.book_text),
                "scope_label": "全书",
                "depth": "deep",
                "provider": "openai_compat",
                "model": "test-model",
                "effort": None,
            }
            outcome = {
                "turn_id": "turn-fact-1",
                "status": result["status"],
                "summary": result["summary"],
                "limitations": result["limitations"],
                "points": [
                    {
                        "evidence_id": ev["evidence_id"],
                        "claim_type": ev["claim_type"],
                        "attribution": ev.get("attribution", ""),
                        "interpretation": ev["proposition"],
                        "start_offset": ev["start_offset"],
                        "end_offset": ev["end_offset"],
                        "quote_hash": ev["quote_hash"],
                        "chapter": ev.get("chapter"),
                    }
                    for ev in result["verified_evidences"]
                ],
                "web_sources": result["verified_web_evidences"],
                "excerpts": result["read_windows"],
                "trace": result["trace"],
                "deliverable": {"sections": result["sections"]},
                "omitted": 0,
                "attempts": result["attempts"],
            }
            hydrated = rs.persist_turn(db, preview, outcome)
            self.assertEqual(len(hydrated["turns"]), 1)
            self.assertEqual(len(hydrated["turns"][0]["web_sources"]), 1)
            self.assertEqual(hydrated["turns"][0]["web_sources"][0]["source_label"], "OpenAlex 学术论文")
            md = rs.render_session_markdown(db, self.doc_id, session["session_id"])
            self.assertIn("外部史实/原型考据快照", md)
            self.assertIn("OpenAlex 学术论文", md)
            # INV-14：确认不会写入本书 external_references 表
            has_ext_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_references'"
            ).fetchone()
            self.assertIsNone(has_ext_table)


if __name__ == "__main__":
    unittest.main()
