import asyncio
import hashlib
import io
import json
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import book_sources
import corpus
import engine_settings
import historical_search
import quick_lookup
import reference_links
import workspace_backup
from backend.tests import backend_file
from test_engine_ipc import engine_command, engine_input


def _make_sample_epub_bytes():
    buf = io.BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>""",
        )
        zf.writestr(
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>校注测试本</dc:title>
  </metadata>
  <manifest>
    <item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="notes" href="notes.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="ch1"/>
    <itemref idref="notes"/>
  </spine>
</package>""",
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
  <body>
    <h1>第一回 江南旧事</h1>
    <p>这日午后，贾政在书房议及江宁织造<a epub:type="noteref" href="notes.xhtml#fn1">[1]</a>旧例。</p>
  </body>
</html>""",
        )
        zf.writestr(
            "OEBPS/notes.xhtml",
            """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
  <body>
    <h2>全书注释</h2>
    <aside id="fn1" epub:type="footnote">[1] 江宁织造为清代内务府派驻南京督办御用丝织品的官署。</aside>
  </body>
</html>""",
        )
    return buf.getvalue()


class _FakeHttpResp:
    def __init__(self, body_str, url):
        self._data = body_str.encode("utf-8")
        self.status = 200
        self._url = url

    def read(self, _limit=-1):
        return self._data

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self):
        self.urls = []

    def __call__(self, req, *, timeout=5.0, max_bytes=196_608):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.urls.append(url)
        if "baike.baidu.com" in url:
            body = json.dumps({
                "id": "1001",
                "title": "江宁织造",
                "desc": "清代官署",
                "abstract": "江宁织造是清代内务府派驻南京的皇商织造机构，曹雪芹先祖曾世袭此职。",
                "url": "https://baike.baidu.com/item/%E6%B1%9F%E5%AE%81%E7%BB%87%E9%80%A0",
            }, ensure_ascii=False)
            return 200, body, {}
        if "zh.wikipedia.org" in url:
            body = json.dumps({
                "query": {
                    "pages": {
                        "42": {
                            "title": "江宁织造",
                            "extract": "江宁织造为清朝设于江宁府的皇室织造官署。",
                        }
                    }
                }
            }, ensure_ascii=False)
            return 200, body, {}
        return 200, json.dumps({"query": {"search": []}}), {}


class _FakeStreamingLookupModel:
    def __init__(self):
        self.provider = "openai_compat"
        self.model = "mock-lookup-fast"
        self.calls = []

    async def request(self, instructions, payload, schema, *, on_chunk=None):
        self.calls.append({"instructions": instructions, "payload": payload})
        if on_chunk is not None:
            on_chunk('{"summary": "江宁织造原为清代皇家织造官署，')
            on_chunk('此处借议论旧例暗点家族鼎盛时的政治依托。"}')
        return {"summary": "江宁织造原为清代皇家织造官署，此处借议论旧例暗点家族鼎盛时的政治依托。"}


class QuickLookupAndReferencesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.library = self.root / "lookup_library.sqlite3"

    def _import_text(self, db, filename, content, title=None):
        file_path = self.root / filename
        file_path.write_text(content, encoding="utf-8")
        result = corpus.import_document(db, file_path)
        doc_id = result["document"]["document_id"]
        if title:
            with db:
                db.execute("UPDATE source_documents SET title = ? WHERE document_id = ?", (title, doc_id))
        return doc_id

    def test_epub_native_footnote_mapping_preserves_exact_offsets_and_snapshot(self):
        epub_path = self.root / "annotated.epub"
        epub_path.write_bytes(_make_sample_epub_bytes())
        with closing(corpus.open_library(self.library)) as db:
            imported = corpus.import_document(db, epub_path)
            doc_id = imported["document"]["document_id"]
            before_row = db.execute(
                "SELECT normalized_text, text_hash FROM source_documents WHERE document_id = ?",
                (doc_id,),
            ).fetchone()

            built = reference_links.build_document_reference_links(db, doc_id)
            self.assertGreaterEqual(built["total_links"], 1)

            after_row = db.execute(
                "SELECT normalized_text, text_hash FROM source_documents WHERE document_id = ?",
                (doc_id,),
            ).fetchone()
            # INV-01: 正文快照绝对不可变
            self.assertEqual(before_row["normalized_text"], after_row["normalized_text"])
            self.assertEqual(before_row["text_hash"], after_row["text_hash"])

            page_res = reference_links.list_page_reference_links(db, doc_id, 0, len(after_row["normalized_text"]))
            epub_links = [item for item in page_res["links"] if item["resolution_tier"] == "epub_href"]
            self.assertEqual(len(epub_links), 1)
            link = epub_links[0]
            text = after_row["normalized_text"]
            self.assertEqual(text[link["source_start"]:link["source_end"]], "[1]")
            self.assertEqual(
                link["source_quote_hash"],
                hashlib.sha256("[1]".encode("utf-8")).hexdigest(),
            )
            self.assertIn("内务府派驻南京", link["preview_text"])
            self.assertIn("江宁织造", text[link["target_start"]:link["target_end"]])

    def test_markdown_plain_footnotes_chapter_refs_and_false_positive_guard(self):
        md_text = (
            "# 第一回 寒夜初逢\n\n"
            "他在[1984]年读过旧书，又曾听说大战三百回合的旧戏，但真正线索详见第二回。\n"
            "案头放着一枚冷香丸[^lxw]，旁注一笔①，以及一份校注[1]，至于未配对的[9]不应高亮。\n\n"
            "① 本章注：此处暗伏后文药方。\n"
            "[1] 校注一：清代京城习俗。\n"
            "[^lxw]: 薛宝钗服用的奇方药丸，\n"
            "    由四季花蕊与雨水调和而成。\n\n"
            "# 第二回 故人重来\n\n"
            "第二回正文正式揭开旧案序幕。\n"
        )
        with closing(corpus.open_library(self.library)) as db:
            doc_id = self._import_text(db, "sample.md", md_text)
            res = reference_links.list_page_reference_links(db, doc_id, 0, len(md_text))
            links = res["links"]
            markers = {item["marker_text"]: item for item in links}

            self.assertIn("[^lxw]", markers)
            self.assertEqual(markers["[^lxw]"]["resolution_tier"], "markdown_fn")
            self.assertIn("四季花蕊", markers["[^lxw]"]["preview_text"])

            self.assertIn("①", markers)
            self.assertIn("暗伏后文药方", markers["①"]["preview_text"])

            self.assertIn("[1]", markers)
            self.assertIn("清代京城习俗", markers["[1]"]["preview_text"])

            self.assertIn("第二回", markers)
            self.assertEqual(markers["第二回"]["ref_kind"], "chapter_ref")
            self.assertIn("第二回正文正式揭开", markers["第二回"]["preview_text"])

            # 杜绝误报：年份 [1984]、无配对 [9]、台词“三百回合”均不得成为链接
            self.assertNotIn("[1984]", markers)
            self.assertNotIn("[9]", markers)
            self.assertFalse(any("三百回" in item["marker_text"] for item in links))

    def test_duplicate_plain_footnote_marker_preserves_alt_targets(self):
        text = (
            "第一回 起笔\n\n"
            "此处有注①与[1]。\n\n"
            "① 本章末注释内容。\n"
            "[1] 本章方括号注内容。\n\n"
            "全书尾注\n\n"
            "① 尾注章补充考据说明。\n"
            "[1] 尾注章方括号补充说明。\n"
        )
        with closing(corpus.open_library(self.library)) as db:
            doc_id = self._import_text(db, "multi_note.txt", text)
            res = reference_links.list_page_reference_links(db, doc_id, 0, len(text))
            markers = {item["marker_text"]: item for item in res["links"]}
            self.assertIn("①", markers)
            self.assertIn("本章末注释", markers["①"]["preview_text"])
            self.assertEqual(len(markers["①"]["alt_targets"]), 1)
            self.assertIn("尾注章补充考据", markers["①"]["alt_targets"][0]["preview_text"])
            self.assertIn("[1]", markers)
            self.assertEqual(len(markers["[1]"]["alt_targets"]), 1)
            self.assertIn("尾注章方括号补充", markers["[1]"]["alt_targets"][0]["preview_text"])

    def test_outbound_consent_streaming_cache_and_local_quote_match(self):
        book_a = (
            "第一回 风雪夜归\n\n"
            "席间宾客谈起江宁织造的旧日繁华，不禁长叹“满纸荒唐言，一把辛酸泪”的沧桑感。\n"
        )
        book_b = "序言\n\n卷首题诗云：满纸荒唐言，一把辛酸泪。都云作者痴，谁解其中味？\n"

        with closing(corpus.open_library(self.library)) as db:
            doc_a = self._import_text(db, "book_a.txt", book_a, title="谈艺录")
            doc_b = self._import_text(db, "book_b.txt", book_b, title="石头记原典")
            engine_settings.prepare_engine_tables(db)

            # 1) 未授权时绝不发起网络或模型调用（U20 / T15 / T21）
            idx = book_a.index("江宁织造")
            opener = _FakeOpener()
            fake_model = _FakeStreamingLookupModel()
            blocked = asyncio.run(
                quick_lookup.run_contextual_lookup(
                    db, self.library, doc_a, idx, idx + 4,
                    fetch_encyclopedia=True, run_ai_summary=True,
                    confirm_encyclopedia=False, confirm_ai=False,
                    opener=opener, model_override=fake_model,
                )
            )
            self.assertTrue(blocked["needs_encyclopedia_confirm"])
            self.assertEqual(len(opener.urls), 0)
            self.assertEqual(len(fake_model.calls), 0)

            # 2) 确认后并发查百科 + 流式 AI 点拨并缓存
            events = []
            res = asyncio.run(
                quick_lookup.run_contextual_lookup(
                    db, self.library, doc_a, idx, idx + 4,
                    fetch_encyclopedia=True, run_ai_summary=True,
                    confirm_encyclopedia=True, confirm_ai=True,
                    opener=opener, model_override=fake_model,
                    report_progress=events.append,
                )
            )
            self.assertGreaterEqual(len(res["encyclopedia"]), 1)
            self.assertIn("江宁织造", res["ai_summary"])
            self.assertTrue(any(e.get("phase") == "encyclopedia_done" for e in events))
            self.assertTrue(any(e.get("phase") == "ai_streaming" for e in events))
            self.assertEqual(len(fake_model.calls), 1)

            # 3) 同一位置再次请求直接命中本机缓存，0 重复网络与模型调用
            prev_urls = len(opener.urls)
            cached = asyncio.run(
                quick_lookup.run_contextual_lookup(
                    db, self.library, doc_a, idx, idx + 4,
                    fetch_encyclopedia=True, run_ai_summary=True,
                    opener=opener, model_override=fake_model,
                )
            )
            self.assertEqual(len(opener.urls), prev_urls)
            self.assertEqual(len(fake_model.calls), 1)
            self.assertEqual(cached["ai_summary"], res["ai_summary"])

            # 4) 长句溯源纯本地跨书精确匹配
            local_hits = quick_lookup.find_local_library_quote_matches(db, doc_a, "满纸荒唐言，一把辛酸泪")
            self.assertEqual(len(local_hits), 1)
            self.assertEqual(local_hits[0]["document_id"], doc_b)

            # 5) 增量 JSON 部分提取不暴露原始 JSON 符号
            partial = quick_lookup.extract_partial_summary('```json\n{"summary": "词条本义指\\u6e05代官署')
            self.assertEqual(partial, "词条本义指清代官署")

    def test_carry_forward_backup_restore_and_delete_cleanup(self):
        old_text = "第一章 启程\n\n少年拿起冷香丸，心知此行艰难①。\n\n① 此丸颇为珍贵。\n"
        new_text = old_text + "\n第二章 远行\n\n次日清晨踏上官道。\n"
        with closing(corpus.open_library(self.library)) as db:
            old_id = self._import_text(db, "novel_v1.txt", old_text)
            new_id = self._import_text(db, "novel_v2.txt", new_text)
            idx = old_text.index("冷香丸")

            reference_links.build_document_reference_links(db, old_id)
            asyncio.run(
                quick_lookup.run_contextual_lookup(
                    db, self.library, old_id, idx, idx + 3,
                    fetch_encyclopedia=True, run_ai_summary=True,
                    confirm_encyclopedia=True, confirm_ai=True,
                    opener=_FakeOpener(), model_override=_FakeStreamingLookupModel(),
                )
            )

            # 追更前缀恒等无损迁移伴读设置与缓存
            migrated = book_sources.carry_forward_append_only_snapshot(db, old_id, new_id)
            self.assertTrue(migrated)
            st = quick_lookup.get_lookup_state(db, new_id)
            self.assertTrue(st["settings"]["allow_encyclopedia"])
            cache_cnt = db.execute(
                "SELECT COUNT(*) FROM quick_lookup_cache WHERE document_id = ?", (new_id,)
            ).fetchone()[0]
            self.assertEqual(cache_cnt, 1)

        # 备份恢复一致性校验（T23）
        backup_zip = self.root / "backup.zip"
        workspace_backup.create_backup(self.library, backup_zip)
        restored_lib = self.root / "restored.sqlite3"
        workspace_backup.restore_backup(restored_lib, backup_zip, workspace_backup.file_sha256(backup_zip))
        with closing(corpus.open_library(restored_lib)) as rdb:
            self.assertEqual(
                rdb.execute("SELECT COUNT(*) FROM quick_lookup_cache WHERE document_id = ?", (new_id,)).fetchone()[0],
                1,
            )
            # 删除快照自动清理关联引用与伴读表
            corpus.delete_document(rdb, new_id)
            self.assertEqual(rdb.execute("SELECT COUNT(*) FROM quick_lookup_cache").fetchone()[0], 0)
            self.assertEqual(rdb.execute("SELECT COUNT(*) FROM book_lookup_settings").fetchone()[0], 0)

    def test_embedded_desktop_script_concatenation_runs_cleanly(self):
        with closing(corpus.open_library(self.library)) as db:
            doc_id = self._import_text(
                db,
                "ipc.md",
                "# 第一章\n\n文中见脚注[^a]。\n\n[^a]: 这是一条测试脚注。\n",
            )

        ref_script = "\n".join([
            backend_file("book_profiler.py").read_text(encoding="utf-8"),
            "_SUBTEXT_CORPUS_LIBRARY_ONLY = True",
            backend_file("corpus.py").read_text(encoding="utf-8"),
            backend_file("reference_links.py").read_text(encoding="utf-8"),
        ])
        proc = subprocess.run(
            engine_command(self.library),
            input=engine_input(ref_script, {
                "command": "list_page_references",
                "document_id": doc_id,
                "start_offset": 0,
                "end_offset": 200,
            }),
            capture_output=True,
            check=True,
        )
        reply = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(reply["status"], "success")
        self.assertEqual(len(reply["data"]["links"]), 1)

        ql_script = "\n".join([
            backend_file("agent_runtime.py").read_text(encoding="utf-8"),
            backend_file("engine_settings.py").read_text(encoding="utf-8"),
            backend_file("historical_search.py").read_text(encoding="utf-8"),
            backend_file("quick_lookup.py").read_text(encoding="utf-8"),
        ])
        proc2 = subprocess.run(
            engine_command(self.library),
            input=engine_input(ql_script, {
                "command": "get_lookup_state",
                "document_id": doc_id,
            }),
            capture_output=True,
            check=True,
        )
        reply2 = json.loads(proc2.stdout.decode("utf-8"))
        self.assertEqual(reply2["status"], "success")
        self.assertFalse(reply2["data"]["settings"]["allow_encyclopedia"])

    def test_quick_lookup_uses_companion_fast_route_and_shares_guide_endpoint_grant(self):
        text = "第一回 庭雪\n\n案头摆着一枚冷香丸，隐隐透出异香。\n"
        with closing(corpus.open_library(self.library)) as db:
            doc_id = self._import_text(db, "shared_consent.txt", text)
            engine_settings.save_compat_config(db, "https://api.example.invalid/v1", "云端伴读端点")
            engine_settings.save_preferences(db, "openai_compat", "heavy-model", "high")
            engine_settings.save_task_routing(db, {
                "companion": {"provider": "openai_compat", "model": "mini-fast", "effort": "high"},
            })

            prof = quick_lookup.resolve_lookup_profile(db)
            self.assertEqual(prof["route_role"], "companion")
            self.assertEqual(prof["model"], "mini-fast")
            self.assertEqual(prof["effective_effort"], "low")

            # 未开启导览且未授权 AI 语境时，必须拦截
            st0 = quick_lookup.get_lookup_state(db, doc_id)
            self.assertFalse(st0["settings"]["allow_ai_summary"])

            # 在同书开启 AI 导览并确认同一外部端点后，划词 AI 语境直接继承同书同端点授权
            import chapter_guide
            chapter_guide.save_guide_settings(db, doc_id, enabled=True, confirm_endpoint=True)
            st1 = quick_lookup.get_lookup_state(db, doc_id)
            self.assertTrue(st1["settings"]["allow_ai_summary"])
            self.assertFalse(st1["needs_reconfirm"])

            # 若外部端点发生变化，则必须撤销免确认并要求重确认（T15）
            engine_settings.save_compat_config(db, "https://changed.example.invalid/v1", "新外部端点")
            st2 = quick_lookup.get_lookup_state(db, doc_id)
            self.assertFalse(st2["settings"]["allow_ai_summary"])


if __name__ == "__main__":
    unittest.main()
