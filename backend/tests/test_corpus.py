import hashlib
import json
import sqlite3
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from test_engine_ipc import engine_command, engine_input


class CorpusTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.library = self.root / "library" / "test.sqlite3"
        self.txt = self.root / "雪夜杂记.txt"

    def call(self, command, **arguments):
        completed = subprocess.run(
            engine_command("corpus", self.library),
            input=engine_input({"command": command, **arguments}),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def data(self, command, **arguments):
        reply = self.call(command, **arguments)
        self.assertEqual(reply["status"], "success", reply)
        return reply["data"]

    def import_document(self):
        return self.data("import", path=str(self.txt))

    def test_large_import_limit_applies_to_desktop_and_companion(self):
        text = b"First chapter\n" + b"x" * (32 * 1024 * 1024)
        self.txt.write_bytes(text)
        path = str(self.txt)

        desktop_preview = self.data("preview_import", path=path)
        self.assertEqual(desktop_preview["size_bytes"], len(text))
        self.assertEqual(self.data("list"), [])

        companion_preview = self.data("preview_import", path=path, companion_upload=True)
        self.assertEqual(companion_preview["size_bytes"], len(text))
        result = self.data(
            "confirm_import", path=path, original_hash=companion_preview["original_hash"], companion_upload=True,
        )
        self.assertEqual(result["document"]["char_count"], len(text))

        with self.txt.open("r+b") as source:
            source.truncate(256 * 1024 * 1024 + 1)
        self.assertIn("256 MiB", self.call("preview_import", path=path)["error"])
        self.assertIn("256 MiB", self.call("preview_import", path=path, companion_upload=True)["error"])

    def test_import_preview_is_read_only_and_binds_confirmation_to_file_bytes(self):
        text = "第一回 雪夜\n𠮷😀窗外飘雪。\n第二回 归来\n风停了。"
        raw = text.replace("\n", "\r\n").encode("utf-8-sig")
        self.txt.write_bytes(raw)
        path = str(self.txt)
        preview = self.data("preview_import", path=path)
        self.assertEqual((preview["disposition"], preview["format"], preview["encoding"]), ("new", "txt", "UTF-8"))
        self.assertTrue(preview["has_utf8_bom"])
        self.assertEqual((preview["text"], preview["char_count"], preview["size_bytes"]), (text, len(text), len(raw)))
        self.assertEqual([entry["title"] for entry in preview["catalog"]["chapters"]], ["第一回 雪夜", "第二回 归来"])
        self.assertEqual(self.data("list"), [])
        self.txt.write_bytes(raw + b"\n")
        stale = self.call("confirm_import", path=path, original_hash=preview["original_hash"])
        self.assertIn("预览后已变化", stale["error"])
        self.assertEqual(self.data("list"), [])

        self.txt.write_bytes(raw)
        first = self.data("confirm_import", path=path, original_hash=preview["original_hash"])
        original_id = first["document"]["document_id"]
        duplicate = self.data("preview_import", path=path)
        self.assertEqual(duplicate["disposition"], "duplicate")
        self.assertEqual(duplicate["existing"], first["document"])
        self.assertEqual(self.data("confirm_import", path=path, original_hash=duplicate["original_hash"]),
                         {**first, "reused": True})
        self.txt.write_text("同名文件的新内容。", encoding="utf-8")
        changed = self.data("preview_import", path=path)
        self.assertEqual(changed["disposition"], "same_filename")
        self.assertIsNone(changed["existing"])
        self.assertEqual(len(self.data("list")), 1)
        second = self.data("confirm_import", path=path, original_hash=changed["original_hash"])
        self.assertNotEqual(second["document"]["document_id"], original_id)
        self.assertEqual(self.data("read", document_id=original_id, start_offset=0)["text"], text)

    def test_import_preview_caps_examples_in_unicode_and_preserves_complete_reader_data(self):
        text = "\n".join(f"第{number}回 雪夜\n" + "𠮷😀雪" * 40 for number in range(1, 21))
        self.txt.write_text(text, encoding="utf-8")
        preview = self.data("preview_import", path=str(self.txt))
        self.assertEqual(preview["text"], text[:900])
        self.assertEqual(preview["char_count"], len(text))
        self.assertEqual(len(preview["catalog"]["chapters"]), 16)
        self.assertTrue(preview["catalog"]["truncated"])
        self.assertEqual(self.data("list"), [])
        result = self.data("confirm_import", path=str(self.txt), original_hash=preview["original_hash"])
        page = self.data("read", document_id=result["document"]["document_id"], start_offset=0, include_catalog=True)
        self.assertEqual(page["text"], text)
        self.assertEqual(len(page["catalog"]["chapters"]), 20)

    def test_exact_offsets_follow_normalized_unicode_code_points(self):
        self.txt.write_bytes("𠮷😀\r\n雪落了，雪夜很静。".encode("utf-8-sig"))
        document_id = self.import_document()["document"]["document_id"]
        page = self.data("read", document_id=document_id, start_offset=0)
        self.assertEqual(page["text"], "𠮷😀\n雪落了，雪夜很静。")
        for query, expected in [("雪", [3, 7]), ("雪夜", [7]), ("雪夜很静。", [7]), ("不存在", [])]:
            with self.subTest(query=query):
                matches = self.data("search", document_id=document_id, query=query)["matches"]
                self.assertEqual([match["start_offset"] for match in matches], expected)
                for match in matches:
                    self.assertEqual(page["text"][match["start_offset"]:match["end_offset"]], query)

    def test_changed_text_keeps_old_snapshot_and_original_bytes(self):
        self.txt.write_bytes(b"old\r\n")
        first = self.import_document()["document"]["document_id"]
        self.txt.write_bytes(b"new\n")
        second = self.import_document()["document"]["document_id"]
        self.assertNotEqual(first, second)
        self.assertTrue(self.import_document()["reused"])
        self.assertEqual(self.data("read", document_id=first, start_offset=0)["text"], "old\n")
        self.assertEqual(self.data("read", document_id=second, start_offset=0)["text"], "new\n")
        self.assertEqual(self.data("search", document_id=first, query="new")["matches"], [])
        with closing(sqlite3.connect(self.library)) as db:
            (original,) = db.execute(
                "SELECT original_bytes FROM source_documents WHERE document_id = ?", (first,)
            ).fetchone()
        self.assertEqual(original, b"old\r\n")

    def test_concurrent_duplicate_import_reuses_one_snapshot(self):
        self.txt.write_text("白雪。", encoding="utf-8")
        with ThreadPoolExecutor(max_workers=4) as workers:
            imports = list(workers.map(lambda _: self.import_document(), range(4)))
        self.assertEqual(len({item["document"]["document_id"] for item in imports}), 1)
        self.assertEqual(sum(not item["reused"] for item in imports), 1)
        self.assertEqual(len(self.data("list")), 1)

    def test_search_caps_results_and_reads_across_page_edges(self):
        self.txt.write_text("哈" * 5999 + "雪夜" + "雪" * 100, encoding="utf-8")
        document_id = self.import_document()["document"]["document_id"]
        first = self.data("read", document_id=document_id, start_offset=0)
        self.assertEqual(first["next_offset"], 6000)
        match = self.data("search", document_id=document_id, query="雪夜")["matches"][0]
        self.assertEqual((match["start_offset"], match["end_offset"]), (5999, 6001))
        next_page = self.data("read", document_id=document_id, start_offset=5999)
        self.assertTrue(next_page["text"].startswith("雪夜"))
        result = self.data("search", document_id=document_id, query="雪")
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["matches"]), 50)

    def test_rejects_empty_invalid_and_binary_input(self):
        for payload in (b"\r\n ", b"\x81\xff", b"text\0"):
            with self.subTest(payload=payload):
                self.txt.write_bytes(payload)
                self.assertEqual(self.call("preview_import", path=str(self.txt))["status"], "failure")
                self.assertEqual(self.call("import", path=str(self.txt))["status"], "failure")
        self.assertEqual(self.data("list"), [])

    def test_legacy_txt_catalog_does_not_rewrite_source_offsets(self):
        self.library.parent.mkdir()
        text = "𠮷😀序言\n\n第一回　雪夜\n窗外飘雪。"
        raw = text.encode("utf-8")
        checksum = hashlib.sha256(raw).hexdigest()
        with closing(sqlite3.connect(self.library)) as db, db:
            db.execute("""
                CREATE TABLE source_documents (
                    document_id TEXT PRIMARY KEY, title TEXT NOT NULL, filename TEXT NOT NULL,
                    encoding TEXT NOT NULL, original_bytes BLOB NOT NULL, original_hash TEXT NOT NULL,
                    normalized_text TEXT NOT NULL, text_hash TEXT NOT NULL,
                    normalization_version INTEGER NOT NULL, char_count INTEGER NOT NULL,
                    imported_at TEXT NOT NULL, UNIQUE (filename, original_hash)
                )
            """)
            db.execute("INSERT INTO source_documents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                "legacy", "旧本", "旧本.TXT", "UTF-8", raw, checksum, text, checksum, 1, len(text), "2026-01-01"
            ))
        self.assertEqual(self.data("list")[0]["format"], "txt")
        page = self.data("read", document_id="legacy", start_offset=0, include_catalog=True)
        self.assertEqual(page["text"], text)
        self.assertEqual(page["catalog"]["chapters"], [
            {"title": "第一回　雪夜", "start_offset": text.index("第一回"), "level": 1}
        ])
        match = self.data("search", document_id="legacy", query="飘雪")["matches"][0]
        self.assertEqual(match["start_offset"], text.index("飘雪"))
        with closing(sqlite3.connect(self.library)) as db:
            self.assertEqual(db.execute("SELECT text_hash FROM source_documents").fetchone(), (checksum,))

    def test_markdown_catalog_ignores_fenced_example_headings(self):
        markdown = self.root / "读书手记.markdown"
        text = "序言𠮷\n\n第一篇\n======\n\n## 雪景 ###\n窗外雪落。\n\n~~~md\n# 仅是示例\n~~~\n"
        markdown.write_bytes(text.replace("\n", "\r\n").encode("utf-8-sig"))
        preview = self.data("preview_import", path=str(markdown))
        self.assertEqual((preview["text"], preview["format"]), (text, "markdown"))
        book = self.data("import", path=str(markdown))["document"]
        self.assertEqual(book["format"], "markdown")
        page = self.data("read", document_id=book["document_id"], start_offset=0, include_catalog=True)
        self.assertEqual(page["text"], text)
        self.assertEqual(page["catalog"]["chapters"], [
            {"title": "第一篇", "start_offset": text.index("第一篇"), "level": 1},
            {"title": "雪景", "start_offset": text.index("## 雪景"), "level": 2},
        ])
        self.assertEqual(preview["catalog"], page["catalog"])
        search = self.data("search", document_id=book["document_id"], query="雪落")
        self.assertEqual(search["matches"][0]["start_offset"], text.index("雪落"))

    def make_epub(self, *, first_href="Text/first%20chapter.xhtml", encryption=None, toc_format=None):  # 可选构造两代 EPUB 书内目录。
        epub = self.root / "file.epub"
        toc_item = ""  # 无书内目录的旧测试继续覆盖自动识别的回退路径。
        toc_spine = ""  # EPUB 3 不在 spine 上声明目录 ID。
        if toc_format == "nav":  # EPUB 3 从 manifest 的 nav 属性发现目录。
            toc_item = '<item id="toc" href="Navigation/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'  # 目录放在嵌套路径中。
        elif toc_format == "ncx":  # EPUB 2 从 spine 的 toc 属性选择 NCX。
            toc_item = '<item id="toc" href="Navigation/toc.ncx" media-type="application/x-dtbncx+xml"/>'  # 测试 NCX MIME 类型。
            toc_spine = 'toc="toc"'  # 对应 manifest 中的目录资源 ID。
        with ZipFile(epub, "w") as archive:
            archive.writestr("mimetype", "application/epub+zip")
            archive.writestr("META-INF/container.xml", """
                <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
                  <rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles>
                </container>
            """)
            archive.writestr("OEBPS/book.opf", f"""
                <package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/">
                  <metadata><dc:title>雪夜札记</dc:title></metadata>
                  <manifest>
                    <item id="second" href="Text/second.xhtml" media-type="application/xhtml+xml"/>
                    <item id="first" href="{first_href}" media-type="application/xhtml+xml"/>
                    {toc_item}
                  </manifest>
                  <spine {toc_spine}><itemref idref="first"/><itemref idref="second"/></spine>
                </package>
            """)
            archive.writestr("OEBPS/Text/first chapter.xhtml", """
                <html xmlns="http://www.w3.org/1999/xhtml"><body>
                  <h1>第一章　<span id="snow">初雪</span></h1><p>𠮷😀与<b>白雪</b>。<br/><a name="读信"></a>未寄的信。</p>
                  <script>只在脚本中的文字</script>
                  <img src="https://example.invalid/cover.png" alt="封面"/>
                </body></html>
            """, compress_type=ZIP_DEFLATED)
            archive.writestr("OEBPS/Text/second.xhtml",
                             "<html><body><h1>第二章　归来</h1><p>风停了。</p></body></html>".encode("utf-16"))
            if encryption:
                archive.writestr("META-INF/encryption.xml", encryption)
            # 两种目录的标签不同于正文标题，并引用标题内与正文内的锚点。
            if toc_format == "nav":  # EPUB 3 保留没有独立链接的目录分组。
                archive.writestr("OEBPS/Navigation/nav.xhtml", """
                  <!DOCTYPE html>
                  <html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
                    <body><nav epub:type="landmarks"><ol><li><a href="../Text/second.xhtml">地标</a></li></ol></nav>
                    <nav epub:type="toc"><ol><li><span>第一卷</span><ol>
                      <li><a href="../Text/first%20chapter.xhtml#snow">原书·雪夜</a></li>
                      <li><a href="../Text/first%20chapter.xhtml#%E8%AF%BB%E4%BF%A1">书信</a></li>
                    </ol></li><li><a href="../Text/second.xhtml">归家</a></li>
                    <li><a href="https://example.invalid/book">书外链接</a></li></ol></nav></body>
                  </html>
                """)
            elif toc_format == "ncx":  # EPUB 2 容许父项与子项链接到同一个标题。
                archive.writestr("OEBPS/Navigation/toc.ncx", """
                  <!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">
                  <ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>
                    <navPoint><navLabel><text>第一卷</text></navLabel><content src="../Text/first%20chapter.xhtml"/>
                      <navPoint><navLabel><text>原书·雪夜</text></navLabel><content src="../Text/first%20chapter.xhtml#snow"/></navPoint>
                      <navPoint><navLabel><text>书信</text></navLabel><content src="../Text/first%20chapter.xhtml#%E8%AF%BB%E4%BF%A1"/></navPoint>
                    </navPoint>
                    <navPoint><navLabel><text>归家</text></navLabel><content src="../Text/second.xhtml"/></navPoint>
                  </navMap></ncx>
                """)
        return epub

    def test_epub_uses_spine_and_projects_text_and_headings(self):
        epub = self.make_epub()
        preview = self.data("preview_import", path=str(epub))
        self.assertEqual(self.data("list"), [])
        book = self.data("confirm_import", path=str(epub), original_hash=preview["original_hash"])["document"]
        self.assertEqual((book["title"], book["format"]), ("雪夜札记", "epub"))
        page = self.data("read", document_id=book["document_id"], start_offset=0, include_catalog=True)
        text = "第一章　初雪\n\n𠮷😀与白雪。\n未寄的信。\n\n第二章　归来\n\n风停了。"
        self.assertEqual(page["text"], text)
        self.assertEqual(preview["text"], text)
        self.assertEqual(preview["catalog"], page["catalog"])
        self.assertEqual(page["catalog"]["chapters"], [
            {"title": "第一章　初雪", "start_offset": 0, "level": 1},
            {"title": "第二章　归来", "start_offset": text.index("第二章"), "level": 1},
        ])
        match = self.data("search", document_id=book["document_id"], query="白雪")["matches"][0]
        self.assertEqual(match["start_offset"], text.index("白雪"))
        at_chapter = self.data("read", document_id=book["document_id"], start_offset=text.index("第二章"))
        self.assertTrue(at_chapter["text"].startswith("第二章"))

    def test_epub_native_nav_and_ncx_keep_hierarchy_and_snapshot(self):  # 通过生产 IPC 验证两代 EPUB 目录与重建。
        for toc_format in ("nav", "ncx"):  # 分别验证 EPUB 3 和 EPUB 2。
            with self.subTest(toc_format=toc_format):  # 任一格式定位异常时报告具体来源。
                epub = self.make_epub(toc_format=toc_format)  # 写入相同正文和不同的原书目录容器。
                preview = self.data("preview_import", path=str(epub))  # 导入确认前已显示原书目录。
                doc_id = self.data("import", path=str(epub))["document"]["document_id"]  # 从正常导入入口建立快照。
                page = self.data("read", document_id=doc_id, start_offset=0, include_catalog=True)  # 打开真实阅读目录。
                text = page["text"]  # 使用快照中的 Unicode 码点检验定位。
                self.assertEqual(preview["catalog"], page["catalog"])  # 预览使用相同的书内目录投影。
                self.assertEqual(  # 记录原书目录层级和编码后的片段偏移。
                    [(c["title"], c["level"], c["start_offset"]) for c in page["catalog"]["navigation"]],  # 核对可见的导航树。
                    [("第一卷", 1, 0), ("原书·雪夜", 2, 0), ("书信", 2, text.index("未寄")), ("归家", 1, text.index("第二章"))],  # 父子同坐标且正文锚点遵循码点规则。
                )  # 同文件的两处目录链接可以分别定位。
                custom = self.data("rebuild_catalog", document_id=doc_id, pattern="^第二章")  # 用户仍可手动重建目录。
                self.assertNotIn("navigation", custom)  # 自定义分章也用于阅读目录。
                restored = self.data("rebuild_catalog", document_id=doc_id)  # 从库中原始 EPUB 字节恢复原书目录。
                self.assertEqual(restored, page["catalog"])  # 恢复目录不需要重新导入。
                self.assertEqual(self.data("read", document_id=doc_id, start_offset=0)["text"], text)  # 原文和码点在重建后保持原样。

    def test_epub_rejects_encryption_remote_spine_and_invalid_archive(self):
        encryption = '<encryption><EncryptedData><EncryptionMethod Algorithm="unknown"/></EncryptedData></encryption>'
        protected = self.call("preview_import", path=str(self.make_epub(encryption=encryption)))
        self.assertIn("DRM", protected["error"])
        remote = self.call("import", path=str(self.make_epub(first_href="https://example.invalid/chapter.xhtml")))
        self.assertIn("书籍文件内部", remote["error"])
        invalid = self.root / "broken.epub"
        invalid.write_bytes(b"not an EPUB")
        self.assertEqual(self.call("import", path=str(invalid))["status"], "failure")
        self.assertEqual(self.data("list"), [])

    def test_rebuild_catalog_preserves_text_coordinates_and_delete_removes_snapshot(self):
        text = "【卷一】启程\n𠮷白雪映窗。\n【卷二】重逢\n灯火未眠。"
        self.txt.write_text(text, encoding="utf-8")
        doc_id = self.import_document()["document"]["document_id"]
        before = self.data("read", document_id=doc_id, start_offset=0, include_catalog=True)
        self.assertEqual(before["catalog"]["chapters"], [])

        rebuilt = self.data("rebuild_catalog", document_id=doc_id, pattern=r"^【卷[一二三]】")
        self.assertEqual([c["title"] for c in rebuilt["chapters"]], ["【卷一】启程", "【卷二】重逢"])
        self.assertEqual(rebuilt["chapters"][1]["start_offset"], text.index("【卷二】重逢"))
        after = self.data("read", document_id=doc_id, start_offset=0, include_catalog=True)
        self.assertEqual(after["text"], text)
        self.assertEqual(after["catalog"], rebuilt)

        bad = self.call("rebuild_catalog", document_id=doc_id, pattern="[invalid")
        self.assertEqual(bad["status"], "failure")

        deleted = self.data("delete", document_id=doc_id)
        self.assertTrue(deleted["deleted"])
        self.assertEqual(self.data("list"), [])


if __name__ == "__main__":
    unittest.main()
