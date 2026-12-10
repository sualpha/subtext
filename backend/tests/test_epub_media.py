import base64
import struct
import unittest
import zlib
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

import corpus
import epub_media


def make_png_bytes(width=120, height=80, color=(40, 90, 76)):
    """生成带合法 PNG 魔数与 IHDR 尺寸头的纯标准库位图字节。"""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw_row = b"\x00" + bytes(color) * width
    idat = zlib.compress(raw_row * height, level=1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def build_illustrated_epub():
    buf = BytesIO()
    map_png = make_png_bytes(640, 480, (20, 60, 120))
    portrait_png = make_png_bytes(240, 320, (120, 40, 60))
    divider_png = make_png_bytes(300, 16, (180, 180, 180))  # 装饰分割线（高 16px）
    fake_svg_payload = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'

    with ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>""",
        )
        zf.writestr(
            "OEBPS/content.opf",
            """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>大观园考据图志</dc:title>
  </metadata>
  <manifest>
    <item id="p0" href="Text/plate.xhtml" media-type="application/xhtml+xml"/>
    <item id="c1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="img_map" href="Images/map.png" media-type="image/png"/>
    <item id="img_portrait" href="Images/portrait.png" media-type="image/png"/>
    <item id="img_div" href="Images/divider.png" media-type="image/png"/>
    <item id="img_fake" href="Images/fake.jpg" media-type="image/jpeg"/>
  </manifest>
  <spine>
    <itemref idref="p0"/>
    <itemref idref="c1"/>
  </spine>
</package>""",
        )
        # 独立纯插图页（使用 SVG 包装位图）
        zf.writestr(
            "OEBPS/Text/plate.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:xlink="http://www.w3.org/1999/xlink">
  <body>
    <svg viewBox="0 0 640 480">
      <title>大观园全图</title>
      <image xlink:href="../Images/map.png" width="640" height="480"/>
    </svg>
  </body>
</html>""",
        )
        # 正文章节页：含正常插图+figcaption、高频装饰花边（7次）、伪装 SVG 脚本与路径穿越攻击
        dividers = "\n".join('<p><img src="../Images/divider.png" alt=""/></p>' for _ in range(7))
        zf.writestr(
            "OEBPS/Text/ch1.xhtml",
            f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <body>
    <h1>第一回 大观园试才题对额</h1>
    <p>众人行至沁芳亭畔，抬头见一带清流从花木深处曲折泻于石隙之下。</p>
    <figure>
      <img src="../Images/portrait.png" alt="人物像"/>
      <figcaption>图一 沁芳亭人物小像</figcaption>
    </figure>
    {dividers}
    <p><img src="../Images/fake.jpg" alt="恶意伪装"/></p>
    <p><img src="../../etc/passwd" alt="越界穿越"/></p>
    <p><img src="https://evil.invalid/track.png" alt="远程外链"/></p>
    <p>宝玉道：此处竟不必另题，只用「沁芳」二字便极妙。</p>
  </body>
</html>""",
        )
        zf.writestr("OEBPS/Images/map.png", map_png)
        zf.writestr("OEBPS/Images/portrait.png", portrait_png)
        zf.writestr("OEBPS/Images/divider.png", divider_png)
        zf.writestr("OEBPS/Images/fake.jpg", fake_svg_payload)
    return buf.getvalue()


class EpubMediaTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.library = self.root / "library.sqlite3"
        self.epub_file = self.root / "大观园考据图志.epub"
        self.epub_file.write_bytes(build_illustrated_epub())

    def test_figure_between_text_keeps_corpus_offset(self):
        html = '<body>甲乙丙<figure><img src="../Images/map.png" alt="图"/></figure>丁戊己</body>'
        body = corpus.EpubBody()
        media = epub_media._EpubMediaBody("OEBPS/Text/plate.xhtml", 0)
        for parser in (body, media):
            parser.feed(html)
            parser.close()
            parser.flush()
        self.assertEqual(media.paragraphs, [text for text, _ in body.paragraphs])
        self.assertEqual(media.media_items[0]["offset"], body.paragraphs[0][0].index("丁"))

    def test_extracts_valid_images_preserves_text_hash_and_blocks_unsafe_payloads(self):
        with closing(corpus.open_library(self.library)) as db:
            imported = corpus.import_document(db, self.epub_file)
            doc_id = imported["document"]["document_id"]
            before_row = db.execute(
                "SELECT normalized_text, text_hash, char_count FROM source_documents WHERE document_id = ?",
                (doc_id,),
            ).fetchone()

            listed = epub_media.list_epub_media(
                db, doc_id, 0, before_row["char_count"], include_all=True,
            )
            # 校验原文快照零篡改（INV-01 / INV-02）
            after_row = db.execute(
                "SELECT normalized_text, text_hash, char_count FROM source_documents WHERE document_id = ?",
                (doc_id,),
            ).fetchone()
            self.assertEqual(before_row["normalized_text"], after_row["normalized_text"])
            self.assertEqual(before_row["text_hash"], after_row["text_hash"])

            # 仅应产出 2 幅有效非装饰插图：SVG 包装的大观园全图 + figure 人物小像
            # （7 次装饰分割线已自动标为 is_decorative=1；伪装 SVG、路径穿越、远程外链均被彻底拦截）
            self.assertEqual(listed["total_media"], 2)
            self.assertEqual(len(listed["all_media"]), 2)
            plate, portrait = listed["all_media"]

            self.assertEqual(plate["alt_text"], "大观园全图")
            self.assertEqual(plate["width"], 640)
            self.assertEqual(plate["height"], 480)
            self.assertEqual(plate["anchor_offset"], 0)

            self.assertEqual(portrait["caption_text"], "图一 沁芳亭人物小像")
            self.assertEqual(portrait["width"], 240)
            self.assertEqual(portrait["height"], 320)
            self.assertGreater(portrait["anchor_offset"], 0)
            self.assertLessEqual(portrait["anchor_offset"], before_row["char_count"])

            # 校验批量按需读取与 PNG 魔数一致性
            batch = epub_media.read_epub_media_batch(db, doc_id, [plate["media_id"], portrait["media_id"]])
            self.assertEqual(set(batch["items"].keys()), {plate["media_id"], portrait["media_id"]})
            raw_plate = base64.b64decode(batch["items"][plate["media_id"]]["data_base64"])
            self.assertTrue(raw_plate.startswith(b"\x89PNG\r\n\x1a\n"))

            # 校验移除作品快照级联清理派生媒体表
            corpus.delete_document(db, doc_id)
            rem = db.execute("SELECT COUNT(*) FROM document_media_anchors WHERE document_id = ?", (doc_id,)).fetchone()[0]
            self.assertEqual(rem, 0)


if __name__ == "__main__":
    unittest.main()
