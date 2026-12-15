import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "library"), str(ROOT / "core")]

import corpus
import text_styles
from test_engine_ipc import engine_command, engine_input


def _make_styled_epub(path: Path) -> None:
    css = """
    .cankao { background-color: #d4d4d4; border: #444 dotted 1px; font-family: "kt", KaiTi, serif; padding: 0.25em; }
    .ht { font-family: "ht", HeiTi, sans-serif; font-weight: bold; text-align: center; }
    .right { text-align: right; }
    .p_title { text-align: center; background-image: url(../Images/bg.jpg); font-weight: bold; }
    .p_sm1 { text-align: center; font-family: KaiTi, serif; }
    .underline { text-decoration: underline; }
    .border { display: inline-block; border-top: #000 solid 2px; border-bottom: #000 solid 5px; }
    .kindle-cn-specialtext-kaiti { font-family: KaiTi, serif; }
    .s8 { font-size: 1.66em; text-align: center; }
    .s12 { font-size: 0.85em; text-align: center; }
    """
    chapter = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><link rel="stylesheet" href="style.css"/></head>
<body>
  <h1 style="display:none">第一部</h1>
  <p class="s8">第一部</p>
  <h3><span class="border">第一章</span> 童年</h3>
  <blockquote>
    <p><span class="underline">一切的事情都从那个夜晚开始</span></p>
    <p class="right">——题记</p>
  </blockquote>
  <h4>◆ 和尚的生涯</h4>
  <p>可她<span class="kindle-cn-specialtext-kaiti">看上去</span>并不害怕，<b>徐达</b>也是如此。</p>
  <p><br/></p>
  <p>场景切换后的正文段落。</p>
  <div class="cankao">
    <p class="ht">参考消息：凤阳的和尚</p>
    <p>在战乱、动荡的年代，和尚的生活水准比平常百姓要高。</p>
  </div>
  <p class="p_title">朱重八家族</p>
  <p class="p_sm1">↑ 黄河水患</p>
  <p class="s12">岂期连日雨翻盆，恍惚若有蛟龙奔。</p>
  <div class="notes-sec">
    <p class="note-item"><span class="border">注</span>此为章末注释说明。</p>
  </div>
</body>
</html>"""
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>排版测试书</dc:title></metadata>
  <manifest>
    <item id="css" href="style.css" media-type="text/css"/>
    <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="c1"/></spine>
</package>"""
    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/style.css", css)
        zf.writestr("OEBPS/ch1.xhtml", chapter)


class TextStylesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.library = self.root / "library" / "test.sqlite3"

    def call_styles(self, command, **arguments):
        completed = subprocess.run(
            engine_command("text_styles", self.library),
            input=engine_input({"command": command, **arguments}),
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_epub_extracts_blocks_containers_inlines_and_preserves_exact_offsets(self):
        epub_path = self.root / "styled.epub"
        _make_styled_epub(epub_path)

        with closing(corpus.open_library(self.library)) as db:
            imported = corpus.import_document(db, epub_path)
            doc_id = imported["document"]["document_id"]
            row = db.execute("SELECT normalized_text, text_hash FROM source_documents WHERE document_id = ?", (doc_id,)).fetchone()
            before_text, before_hash = row["normalized_text"], row["text_hash"]

        reply = self.call_styles("list_page_styles", document_id=doc_id, start_offset=0, end_offset=len(before_text))
        self.assertEqual(reply["status"], "success", reply)
        data = reply["data"]

        # 原文快照零修改（CORE-01）
        with closing(corpus.open_library(self.library)) as db:
            after = db.execute("SELECT normalized_text, text_hash FROM source_documents WHERE document_id = ?", (doc_id,)).fetchone()
            self.assertEqual((after["normalized_text"], after["text_hash"]), (before_text, before_hash))

        blocks_by_text = {
            before_text[b["start_offset"]:b["end_offset"]]: b
            for b in data["blocks"]
        }
        inlines_by_text = {
            before_text[i["start_offset"]:i["end_offset"]]: i["styles"]
            for i in data["inlines"]
        }

        # 隐藏重复标题、大字号标题、各级标题
        hidden_blocks = [b for b in data["blocks"] if b["kind"] == "hidden"]
        self.assertEqual(len(hidden_blocks), 1)
        self.assertEqual(before_text[hidden_blocks[0]["start_offset"]:hidden_blocks[0]["end_offset"]], "第一部")
        self.assertEqual(blocks_by_text["第一章 童年"]["kind"], "heading")
        self.assertEqual(blocks_by_text["第一章 童年"]["level"], 3)
        self.assertEqual(blocks_by_text["◆ 和尚的生涯"]["kind"], "heading")
        self.assertEqual(blocks_by_text["◆ 和尚的生涯"]["level"], 4)

        # 引用块 + 右对齐题记署名
        quote_blk = blocks_by_text["一切的事情都从那个夜晚开始"]
        sig_blk = blocks_by_text["——题记"]
        self.assertEqual((quote_blk["kind"], quote_blk["container_kind"]), ("quote", "blockquote"))
        self.assertEqual((sig_blk["kind"], sig_blk["container_kind"]), ("signature", "blockquote"))
        self.assertEqual(quote_blk["container_group"], sig_blk["container_group"])

        # 场景分隔空行
        self.assertEqual(blocks_by_text["场景切换后的正文段落。"]["scene_break_before"], 1)

        # 知识卡片（参考消息）同一分组容器
        ct = blocks_by_text["参考消息：凤阳的和尚"]
        cb = blocks_by_text["在战乱、动荡的年代，和尚的生活水准比平常百姓要高。"]
        self.assertEqual((ct["kind"], ct["container_kind"]), ("callout-title", "callout"))
        self.assertEqual((cb["kind"], cb["container_kind"]), ("body", "callout"))
        self.assertEqual(ct["container_group"], cb["container_group"])

        # 图题、图注、居中诗词、章末注释
        self.assertEqual(blocks_by_text["朱重八家族"]["kind"], "figure-title")
        self.assertEqual(blocks_by_text["↑ 黄河水患"]["kind"], "caption")
        self.assertEqual(blocks_by_text["岂期连日雨翻盆，恍惚若有蛟龙奔。"]["kind"], "poetry")
        note_blk = blocks_by_text["注此为章末注释说明。"]
        self.assertEqual((note_blk["kind"], note_blk["container_kind"]), ("note", "notes"))

        # 行内样式精准对齐码点
        self.assertIn("badge", inlines_by_text["第一章"])
        self.assertIn("underline", inlines_by_text["一切的事情都从那个夜晚开始"])
        self.assertIn("kaiti", inlines_by_text["看上去"])
        self.assertIn("bold", inlines_by_text["徐达"])

    def test_markdown_and_txt_headings_and_quotes(self):
        md_path = self.root / "essay.md"
        md_path.write_text("# 总论\n\n> 引言第一行\n> 引言第二行\n\n---\n\n正文段落。\n", encoding="utf-8")
        txt_path = self.root / "novel.txt"
        txt_path.write_text("第一卷 序幕\n\n第一回 风起\n\n窗外有雪。\n", encoding="utf-8")

        with closing(corpus.open_library(self.library)) as db:
            md_id = corpus.import_document(db, md_path)["document"]["document_id"]
            txt_id = corpus.import_document(db, txt_path)["document"]["document_id"]
            md_text = db.execute("SELECT normalized_text FROM source_documents WHERE document_id = ?", (md_id,)).fetchone()[0]
            txt_text = db.execute("SELECT normalized_text FROM source_documents WHERE document_id = ?", (txt_id,)).fetchone()[0]

            md_res = text_styles.list_page_text_styles(db, md_id, 0, len(md_text))
            md_map = {md_text[b["start_offset"]:b["end_offset"]]: b for b in md_res["blocks"]}
            self.assertEqual((md_map["# 总论"]["kind"], md_map["# 总论"]["level"]), ("heading", 1))
            self.assertEqual(md_map["> 引言第一行"]["container_kind"], "blockquote")
            self.assertEqual(md_map["> 引言第一行"]["container_group"], md_map["> 引言第二行"]["container_group"])
            self.assertEqual(md_map["正文段落。"]["scene_break_before"], 1)

            txt_res = text_styles.list_page_text_styles(db, txt_id, 0, len(txt_text))
            txt_map = {txt_text[b["start_offset"]:b["end_offset"]]: b for b in txt_res["blocks"]}
            self.assertEqual((txt_map["第一卷 序幕"]["kind"], txt_map["第一卷 序幕"]["level"]), ("heading", 1))
            self.assertEqual((txt_map["第一回 风起"]["kind"], txt_map["第一回 风起"]["level"]), ("heading", 2))


if __name__ == "__main__":
    unittest.main()
