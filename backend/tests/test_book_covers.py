import base64
import struct
import unittest
import zlib
from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

import book_covers
import corpus


def make_png(width=120, height=180, color=(38, 70, 66)):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = (b"\x00" + bytes(color) * width) * height
    idat = zlib.compress(raw, level=1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def build_epub_with_cover(mode="epub3"):
    buf = BytesIO()
    cover_bytes = make_png(160, 240, (92, 42, 40))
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
        meta_block = '<meta name="cover" content="cov_img"/>' if mode == "epub2" else ""
        props_attr = ' properties="cover-image"' if mode == "epub3" else ""
        zf.writestr(
            "OEBPS/content.opf",
            f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>石渠宝笈试本</dc:title>
    {meta_block}
  </metadata>
  <manifest>
    <item id="c1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="cov_img" href="Images/front.png" media-type="image/png"{props_attr}/>
  </manifest>
  <spine><itemref idref="c1"/></spine>
</package>""",
        )
        zf.writestr(
            "OEBPS/Text/ch1.xhtml",
            """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>第一回</h1><p>秋风起于青萍之末。</p></body></html>""",
        )
        zf.writestr("OEBPS/Images/front.png", cover_bytes)
    return buf.getvalue(), cover_bytes


class BookCoversTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.library = self.root / "library.sqlite3"

    def test_epub3_and_epub2_cover_extraction_custom_override_and_reset(self):
        epub3_bytes, expected_cover = build_epub_with_cover("epub3")
        epub3_path = self.root / "石渠宝笈3.epub"
        epub3_path.write_bytes(epub3_bytes)

        epub2_bytes, _ = build_epub_with_cover("epub2")
        epub2_path = self.root / "石渠宝笈2.epub"
        epub2_path.write_bytes(epub2_bytes)

        txt_path = self.root / "纯文本笔记.txt"
        txt_path.write_text("第一章 开篇\n\n夜雪初霁，孤灯照书。", encoding="utf-8")

        custom_png = make_png(140, 200, (30, 80, 120))
        custom_path = self.root / "custom.png"
        custom_path.write_bytes(custom_png)

        bad_svg_path = self.root / "bad.jpg"
        bad_svg_path.write_bytes(b"<svg><script>alert(1)</script></svg>")

        with closing(corpus.open_library(self.library)) as db:
            d3 = corpus.import_document(db, epub3_path)["document"]["document_id"]
            d2 = corpus.import_document(db, epub2_path)["document"]["document_id"]
            dt = corpus.import_document(db, txt_path)["document"]["document_id"]
            orig_hash = db.execute("SELECT text_hash FROM source_documents WHERE document_id = ?", (d3,)).fetchone()[0]

            res = book_covers.ensure_book_covers(db, [d3, d2, dt])
            self.assertEqual(res["covers"][d3]["source_kind"], "epub")
            self.assertEqual(res["covers"][d3]["width"], 160)
            self.assertEqual(res["covers"][d3]["height"], 240)
            self.assertEqual(base64.b64decode(res["covers"][d3]["data_base64"]), expected_cover)

            self.assertEqual(res["covers"][d2]["source_kind"], "epub")
            self.assertEqual(res["covers"][dt]["source_kind"], "none")
            self.assertIsNone(res["covers"][dt]["data_base64"])

            # 严守 INV-01：提取封面不改动原文快照哈希
            after_hash = db.execute("SELECT text_hash FROM source_documents WHERE document_id = ?", (d3,)).fetchone()[0]
            self.assertEqual(orig_hash, after_hash)

            # 拒绝非安全光栅图片伪装
            with self.assertRaises(book_covers.BookCoverError):
                book_covers.set_custom_book_cover(db, dt, bad_svg_path)

            # 自定义覆盖与恢复原书封面
            overridden = book_covers.set_custom_book_cover(db, d3, custom_path)
            self.assertEqual(overridden["cover"]["source_kind"], "custom")
            self.assertEqual(base64.b64decode(overridden["cover"]["data_base64"]), custom_png)

            restored = book_covers.reset_book_cover(db, d3)
            self.assertEqual(restored["cover"]["source_kind"], "epub")
            self.assertEqual(base64.b64decode(restored["cover"]["data_base64"]), expected_cover)

            # 移除作品快照级联清理封面记录
            corpus.delete_document(db, d3)
            rem = db.execute("SELECT COUNT(*) FROM document_covers WHERE document_id = ?", (d3,)).fetchone()[0]
            self.assertEqual(rem, 0)


if __name__ == "__main__":
    unittest.main()
