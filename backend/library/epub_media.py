"""EPUB 原书插图与地图正交派生寻址引擎（FR-02 / INV-01 / INV-02 / INV-15）。

不修改 source_documents.normalized_text 与 text_hash，直接扫描已保存的 original_bytes（新旧已导入 EPUB 通用），
构建可随时清空重建的派生表 document_media_anchors，并按需校验光栅魔数读取单图字节：
1) 兼容标准 <img src="..."> 与出版级全页地图包装 <svg><image href / xlink:href="..."/></svg>；
2) 严格对齐 corpus.EpubBody 段落拼接偏移，兼容无正文字符的独立插图 spine 页；
3) 强制执行 epub_path 防穿越、单图 16 MiB 防解压炸弹与 JPEG/PNG/WebP/GIF 魔数硬校验（拒绝裸 SVG 脚本执行）；
4) 自动识别并降噪每章重复出现的小尺寸装饰分割线（is_decorative = 1）。
"""

import base64
import hashlib
import json
import posixpath
import re
import sqlite3
import struct
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

if "open_library" not in globals():
    from corpus import (
        EpubBody,
        MAX_EPUB_TEXT_BYTES,
        MAX_FILE_BYTES,
        CorpusError,
        epub_check_encryption,
        epub_member,
        epub_path,
        epub_xml,
        open_library,
        read_catalog_entries,
    )


EPUB_MEDIA_PARSER_VERSION = 2
MAX_EPUB_IMAGE_BYTES = 16 * 1024 * 1024
MAX_MEDIA_ANCHORS_PER_DOC = 2_000
MAX_BATCH_MEDIA_READ = 8

_CAPTION_CLASS_RE = re.compile(r"(caption|figcap|imgtitle|maintitle|subtitle|pic-text|illustration-text)", re.IGNORECASE)
_CAPTION_PREFIX_RE = re.compile(r"^(?:图|附图|插图|表|地图|谱系|Fig\.?|Figure|Plate|Map)\s*[0-9一二三四五六七八九十百零〇·.\-：:\s]", re.IGNORECASE)


class EpubMediaError(Exception):
    """可直接向前端展示的插图读取错误。"""


def _media_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def prepare_epub_media_tables(db):
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS document_media_index_state (
            document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            parser_version INTEGER NOT NULL,
            media_count INTEGER NOT NULL DEFAULT 0,
            built_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS document_media_anchors (
            media_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            anchor_offset INTEGER NOT NULL CHECK (anchor_offset >= 0),
            chapter_title TEXT NOT NULL DEFAULT '',
            archive_member TEXT NOT NULL,
            media_type TEXT NOT NULL,
            byte_size INTEGER NOT NULL CHECK (byte_size > 0),
            image_sha256 TEXT NOT NULL,
            width INTEGER,
            height INTEGER,
            alt_text TEXT NOT NULL DEFAULT '',
            caption_text TEXT NOT NULL DEFAULT '',
            is_decorative INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_doc_media_offset
        ON document_media_anchors (document_id, snapshot_hash, is_decorative, anchor_offset, ordinal);
    """)


def inspect_raster_image(data):
    """严格基于文件头魔数验证安全光栅图片（JPEG/PNG/GIF/WebP），并提取像素宽高。非白名单格式返回 None。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 10:
        return None
    buf = memoryview(data)

    # 1) PNG
    if len(buf) >= 24 and bytes(buf[:8]) == b"\x89PNG\r\n\x1a\n" and bytes(buf[12:16]) == b"IHDR":
        w, h = struct.unpack(">II", buf[16:24])
        if w > 0 and h > 0:
            return ("image/png", int(w), int(h))
        return None

    # 2) GIF
    if len(buf) >= 10 and bytes(buf[:6]) in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", buf[6:10])
        if w > 0 and h > 0:
            return ("image/gif", int(w), int(h))
        return None

    # 3) WebP
    if len(buf) >= 30 and bytes(buf[:4]) == b"RIFF" and bytes(buf[8:12]) == b"WEBP":
        chunk = bytes(buf[12:16])
        w = h = None
        if chunk == b"VP8 " and bytes(buf[23:26]) == b"\x9d\x01\x2a":
            w = struct.unpack("<H", buf[26:28])[0] & 0x3FFF
            h = struct.unpack("<H", buf[28:30])[0] & 0x3FFF
        elif chunk == b"VP8L" and buf[20] == 0x2F:
            bits = struct.unpack("<I", buf[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
        elif chunk == b"VP8X":
            w = int.from_bytes(buf[24:27], "little") + 1
            h = int.from_bytes(buf[27:30], "little") + 1
        if w and h and w > 0 and h > 0:
            return ("image/webp", int(w), int(h))
        return ("image/webp", None, None)

    # 4) JPEG
    if len(buf) >= 4 and bytes(buf[:3]) == b"\xff\xd8\xff":
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        }
        i = 2
        n = len(buf)
        while i + 1 < n:
            if buf[i] != 0xFF:
                i += 1
                continue
            while i < n and buf[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = buf[i]
            i += 1
            if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if marker in (0xD9, 0xDA):
                break
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", buf[i:i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in sof_markers and seg_len >= 7 and i + 7 <= n:
                h, w = struct.unpack(">HH", buf[i + 3:i + 7])
                if w > 0 and h > 0:
                    return ("image/jpeg", int(w), int(h))
                return None
            i += seg_len
        return ("image/jpeg", None, None)

    return None


def _resolve_image_member(member_path, raw_src):
    if not raw_src:
        return None
    try:
        parsed = urlsplit(raw_src.strip())
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    rel_path = unquote(parsed.path or "").strip()
    if not rel_path:
        return None
    try:
        return epub_path(posixpath.dirname(member_path), rel_path)
    except Exception:
        return None


class _EpubMediaBody(HTMLParser):
    """严格与 corpus.EpubBody 同步推进段落偏移，同时无损提取 <img>、<svg><image/></svg> 与图注。"""

    headings = EpubBody.headings
    blocks = EpubBody.blocks
    skipped = EpubBody.skipped

    def __init__(self, member_path, start_offset):
        super().__init__(convert_charrefs=True)
        self.member_path = member_path
        self.in_body = False
        self.skip_stack = []
        self.parts = []
        self.text_offset = start_offset
        self.paragraphs = []
        self.media_items = []  # list of dict: {member, alt, caption, offset, role, figure_id}

        self._figure_depth = 0
        self._figure_seq = 0
        self._active_figure_id = None
        self._in_figcaption = False
        self._para_is_caption_hint = False
        self._pending_para_media = []
        self._svg_title_parts = []
        self._in_svg_title = False
        self._pending_svg_media = []

    def _clean_text(self, raw):
        collapsed = re.sub(r"[ \t]+", " ", raw)
        return collapsed.strip(" \t\n\r\f")

    def flush(self):
        raw = "".join(self.parts)
        collapsed = re.sub(r"[ \t]+", " ", raw)
        text = collapsed.strip(" \t\n\r\f")
        leading = len(collapsed) - len(collapsed.lstrip(" \t\n\r\f"))
        para_start = self.text_offset
        if text:
            self.paragraphs.append(text)
            self.text_offset += len(text) + 2
        para_end = para_start + len(text) if text else para_start

        # 若本段是图注（<figcaption> 或紧随插图后的短图注段），自动回填给尚未带图注的紧邻插图
        if text and (self._in_figcaption or self._para_is_caption_hint or _CAPTION_PREFIX_RE.match(text)):
            if len(text) <= 180:
                for prev in reversed(self.media_items):
                    if self._active_figure_id and prev["figure_id"] == self._active_figure_id:
                        if not prev["caption"]:
                            prev["caption"] = text
                            prev["offset"] = para_end
                    elif not self._active_figure_id and para_start - prev["offset"] <= 2 and not prev["caption"]:
                        prev["caption"] = text
                        prev["offset"] = para_end
                        break

        for item in self._pending_para_media:
            prefix = re.sub(r"[ \t]+", " ", raw[:item.pop("raw_offset")])
            item["offset"] = para_start + min(len(text), max(0, len(prefix) - leading))
            if text and len(text) <= 140 and not item["caption"] and (self._in_figcaption or self._para_is_caption_hint):
                item["caption"] = text
                item["offset"] = para_end
            self.media_items.append(item)

        self._pending_para_media.clear()
        self.parts.clear()
        self._para_is_caption_hint = False

    def handle_starttag(self, tag, attrs):
        tag_clean = tag.rsplit(":", 1)[-1].lower()
        attr_map = {}
        for k, v in attrs:
            if k is None:
                continue
            val = v or ""
            attr_map[k.lower()] = val
            if ":" in k:
                attr_map[k.rsplit(":", 1)[-1].lower()] = val

        if tag_clean == "body":
            self.in_body = True
        if not self.in_body:
            return

        # 特殊兼容 <svg><title>...</title><image xlink:href="..."/></svg>，同时保持 svg 内部文字不进入正文快照
        if self.skip_stack:
            if self.skip_stack[0] == "svg":
                if tag_clean in ("title", "desc"):
                    self._in_svg_title = True
                elif tag_clean == "image":
                    raw_href = attr_map.get("href") or attr_map.get("src") or ""
                    resolved = _resolve_image_member(self.member_path, raw_href)
                    if resolved:
                        self._pending_svg_media.append({
                            "member": resolved,
                            "alt": (attr_map.get("alt") or attr_map.get("title") or "").strip(),
                            "caption": "",
                            "raw_offset": sum(map(len, self.parts)),
                            "role": (attr_map.get("role") or "").strip().lower(),
                            "figure_id": self._active_figure_id,
                        })
            if tag_clean in self.skipped:
                self.skip_stack.append(tag_clean)
            return

        if tag_clean == "figure":
            self._figure_depth += 1
            self._figure_seq += 1
            self._active_figure_id = self._figure_seq
            return

        if tag_clean in self.skipped:
            self.skip_stack.append(tag_clean)
            if tag_clean == "svg":
                self._svg_title_parts.clear()
                self._pending_svg_media.clear()
                self._in_svg_title = False
            return

        if tag_clean in self.headings or tag_clean in self.blocks or tag_clean == "hr":
            self.flush()
            cls_str = attr_map.get("class") or ""
            if tag_clean == "figcaption":
                self._in_figcaption = True
            if cls_str and _CAPTION_CLASS_RE.search(cls_str):
                self._para_is_caption_hint = True

        if tag_clean == "br":
            self.parts.append("\n")
        elif tag_clean == "img":
            raw_src = attr_map.get("src") or attr_map.get("data-src") or ""
            resolved = _resolve_image_member(self.member_path, raw_src)
            if resolved:
                alt = (attr_map.get("alt") or attr_map.get("title") or "").strip()
                role = (attr_map.get("role") or attr_map.get("epub:type") or attr_map.get("type") or "").strip().lower()
                self._pending_para_media.append({
                    "member": resolved,
                    "alt": alt[:240],
                    "caption": "",
                    "raw_offset": sum(map(len, self.parts)),
                    "role": role,
                    "figure_id": self._active_figure_id,
                })

    def handle_endtag(self, tag):
        tag_clean = tag.rsplit(":", 1)[-1].lower()
        if self.skip_stack:
            if self.skip_stack[0] == "svg" and tag_clean in ("title", "desc"):
                self._in_svg_title = False
            if tag_clean == self.skip_stack[-1]:
                popped = self.skip_stack.pop()
                if popped == "svg" and not self.skip_stack and self._pending_svg_media:
                    svg_alt = self._clean_text("".join(self._svg_title_parts))[:240]
                    for item in self._pending_svg_media:
                        if svg_alt and not item["alt"]:
                            item["alt"] = svg_alt
                        self._pending_para_media.append(item)
                    self._pending_svg_media.clear()
                    self._svg_title_parts.clear()
            return

        if not self.in_body:
            return

        if tag_clean == "figure":
            if self._figure_depth > 0:
                self._figure_depth -= 1
            if self._figure_depth == 0:
                self._active_figure_id = None
            return

        if tag_clean in self.headings or tag_clean in self.blocks or tag_clean == "body":
            self.flush()
            if tag_clean == "figcaption":
                self._in_figcaption = False
        if tag_clean == "body":
            self.in_body = False

    def handle_data(self, data):
        if not self.in_body or not data:
            return
        if self.skip_stack:
            if self.skip_stack[0] == "svg" and self._in_svg_title:
                self._svg_title_parts.append(re.sub(r"[ \t\n\r\f]+", " ", data))
            return
        self.parts.append(re.sub(r"[ \t\n\r\f]+", " ", data))


def _chapter_title_for_offset(chapters, offset):
    title = ""
    for ch in chapters:
        if ch["start_offset"] <= offset:
            title = ch["title"]
        else:
            break
    return title


def _extract_epub_media_records(raw_bytes, char_count, chapters):
    if not raw_bytes:
        return []
    try:
        with ZipFile(BytesIO(raw_bytes)) as archive:
            names = set(archive.namelist())
            if len(names) > 8_000:
                return []
            if epub_member(archive, "mimetype", 32) != b"application/epub+zip":
                return []
            epub_check_encryption(archive, list(names))
            container = epub_xml(archive, "META-INF/container.xml")
            rootfile = container.find("./{*}rootfiles/{*}rootfile")
            if rootfile is None or "full-path" not in rootfile.attrib:
                return []
            package_path = epub_path("", rootfile.attrib["full-path"])
            package = epub_xml(archive, package_path)
            manifest = {
                item.attrib["id"]: item
                for item in package.findall("./{*}manifest/{*}item")
                if "id" in item.attrib
            }
            spine = package.find("./{*}spine")
            if spine is None:
                return []

            offset = 0
            bytes_left = MAX_EPUB_TEXT_BYTES
            raw_candidates = []
            inspected_cache = {}  # archive_member -> (media_type, width, height, byte_size, sha256) | None

            def inspect_member(img_member):
                if img_member in inspected_cache:
                    return inspected_cache[img_member]
                if img_member not in names:
                    inspected_cache[img_member] = None
                    return None
                try:
                    img_bytes = epub_member(archive, img_member, MAX_EPUB_IMAGE_BYTES)
                except Exception:
                    inspected_cache[img_member] = None
                    return None
                info = inspect_raster_image(img_bytes)
                if info is None:
                    inspected_cache[img_member] = None
                    return None
                mtype, w, h = info
                # 跳过 1x1 / 2x2 透明占位像素
                if w is not None and h is not None and w <= 2 and h <= 2:
                    inspected_cache[img_member] = None
                    return None
                digest = hashlib.sha256(img_bytes).hexdigest()
                res = (mtype, w, h, len(img_bytes), digest)
                inspected_cache[img_member] = res
                return res

            for reference in spine.findall("./{*}itemref"):
                item = manifest.get(reference.attrib.get("idref", ""))
                if item is None:
                    continue
                mtype = item.get("media-type") or ""
                if mtype not in {"application/xhtml+xml", "text/html"}:
                    if mtype.startswith("image/") and reference.get("linear") != "no" and "href" in item.attrib:
                        try:
                            direct_img = epub_path(posixpath.dirname(package_path), item.attrib["href"])
                        except Exception:
                            direct_img = None
                        if direct_img:
                            meta = inspect_member(direct_img)
                            if meta:
                                raw_candidates.append({
                                    "member": direct_img,
                                    "offset": min(char_count, max(0, offset)),
                                    "alt": "",
                                    "caption": "",
                                    "role": "",
                                    "meta": meta,
                                })
                    continue

                if "href" not in item.attrib:
                    continue
                member = epub_path(posixpath.dirname(package_path), item.attrib["href"])
                if member not in names:
                    continue
                chapter_bytes = epub_member(archive, member, min(MAX_FILE_BYTES, bytes_left))
                bytes_left -= len(chapter_bytes)
                encoding = "utf-16" if chapter_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
                parser = _EpubMediaBody(member, offset)
                parser.feed(chapter_bytes.decode(encoding))
                parser.close()
                parser.flush()
                offset = parser.text_offset

                for cand in parser.media_items:
                    meta = inspect_member(cand["member"])
                    if meta is None:
                        continue
                    clamped_off = min(char_count, max(0, cand["offset"] - (2 if cand["offset"] > char_count else 0)))
                    raw_candidates.append({
                        "member": cand["member"],
                        "offset": clamped_off,
                        "alt": cand["alt"],
                        "caption": cand["caption"],
                        "role": cand["role"],
                        "meta": meta,
                    })
                    if len(raw_candidates) >= MAX_MEDIA_ANCHORS_PER_DOC:
                        break
                if len(raw_candidates) >= MAX_MEDIA_ANCHORS_PER_DOC:
                    break

            sha_counts = Counter(c["meta"][4] for c in raw_candidates)
            records = []
            for idx, cand in enumerate(raw_candidates, start=1):
                mtype, w, h, bsize, digest = cand["meta"]
                caption = cand["caption"].strip()
                alt = cand["alt"].strip()
                # 避免把无意义文件名（如 "IMG_001.jpg" / "cover"）当作展示说明
                if alt and re.fullmatch(r"[A-Za-z0-9_\-./]+\.(?:jpe?g|png|gif|webp)", alt, re.IGNORECASE):
                    alt = ""

                freq = sha_counts[digest]
                tiny_icon = bool(
                    w is not None and h is not None and (w < 48 or h < 48) and bsize < 8192 and not caption
                )
                repeated_ornament = bool(
                    freq > 5 and (bsize < 20480 or (h is not None and h < 72)) and not caption
                )
                explicit_decor = cand["role"] in {"presentation", "none"} and bsize < 24576 and not caption
                is_decorative = 1 if (tiny_icon or repeated_ornament or explicit_decor) else 0

                records.append({
                    "media_id": str(uuid4()),
                    "ordinal": idx,
                    "anchor_offset": cand["offset"],
                    "chapter_title": _chapter_title_for_offset(chapters, cand["offset"]),
                    "archive_member": cand["member"],
                    "media_type": mtype,
                    "byte_size": bsize,
                    "image_sha256": digest,
                    "width": w,
                    "height": h,
                    "alt_text": alt,
                    "caption_text": caption,
                    "is_decorative": is_decorative,
                })
            return records
    except Exception:
        return []


def build_document_media_anchors(db, document_id, *, force=False):
    prepare_epub_media_tables(db)
    doc = db.execute(
        "SELECT document_id, filename, text_hash, char_count, original_bytes FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if doc is None:
        raise EpubMediaError("找不到对应的作品快照。")

    snap_hash = doc["text_hash"]
    if not force:
        state = db.execute(
            "SELECT snapshot_hash, parser_version, media_count FROM document_media_index_state WHERE document_id = ?",
            (document_id,),
        ).fetchone()
        if state is not None and state["snapshot_hash"] == snap_hash and state["parser_version"] == EPUB_MEDIA_PARSER_VERSION:
            return {
                "document_id": document_id,
                "snapshot_hash": snap_hash,
                "media_count": int(state["media_count"]),
                "reused": True,
            }

    is_epub = Path(doc["filename"]).suffix.lower() == ".epub"
    chapters = read_catalog_entries(db, document_id, doc["filename"]) if is_epub else []
    records = _extract_epub_media_records(doc["original_bytes"], int(doc["char_count"]), chapters) if is_epub else []
    visible_count = sum(1 for r in records if not r["is_decorative"])
    now = _media_now()

    with db:
        db.execute("DELETE FROM document_media_anchors WHERE document_id = ?", (document_id,))
        if records:
            db.executemany("""
                INSERT INTO document_media_anchors (
                    media_id, document_id, snapshot_hash, ordinal, anchor_offset, chapter_title,
                    archive_member, media_type, byte_size, image_sha256, width, height,
                    alt_text, caption_text, is_decorative
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, [
                (
                    r["media_id"], document_id, snap_hash, r["ordinal"], r["anchor_offset"], r["chapter_title"],
                    r["archive_member"], r["media_type"], r["byte_size"], r["image_sha256"], r["width"], r["height"],
                    r["alt_text"], r["caption_text"], r["is_decorative"],
                )
                for r in records
            ])
        db.execute("""
            INSERT INTO document_media_index_state (document_id, snapshot_hash, parser_version, media_count, built_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (document_id) DO UPDATE SET
                snapshot_hash = excluded.snapshot_hash,
                parser_version = excluded.parser_version,
                media_count = excluded.media_count,
                built_at = excluded.built_at
        """, (document_id, snap_hash, EPUB_MEDIA_PARSER_VERSION, visible_count, now))

    return {
        "document_id": document_id,
        "snapshot_hash": snap_hash,
        "media_count": visible_count,
        "reused": False,
    }


def _row_to_media_dict(row):
    return {
        "media_id": row["media_id"],
        "ordinal": int(row["ordinal"]),
        "anchor_offset": int(row["anchor_offset"]),
        "chapter_title": row["chapter_title"],
        "media_type": row["media_type"],
        "byte_size": int(row["byte_size"]),
        "width": int(row["width"]) if row["width"] is not None else None,
        "height": int(row["height"]) if row["height"] is not None else None,
        "alt_text": row["alt_text"],
        "caption_text": row["caption_text"],
    }


def list_epub_media(db, document_id, start_offset, end_offset, *, include_all=False, force_rebuild=False):
    state = build_document_media_anchors(db, document_id, force=force_rebuild)
    snap_hash = state["snapshot_hash"]
    doc_row = db.execute("SELECT char_count FROM source_documents WHERE document_id = ?", (document_id,)).fetchone()
    char_count = int(doc_row["char_count"]) if doc_row else 0
    is_last_page = end_offset >= char_count

    if is_last_page:
        page_rows = db.execute("""
            SELECT media_id, ordinal, anchor_offset, chapter_title, media_type, byte_size,
                   width, height, alt_text, caption_text
            FROM document_media_anchors
            WHERE document_id = ? AND snapshot_hash = ? AND is_decorative = 0
              AND anchor_offset >= ? AND anchor_offset <= ?
            ORDER BY anchor_offset ASC, ordinal ASC
        """, (document_id, snap_hash, start_offset, end_offset)).fetchall()
    else:
        page_rows = db.execute("""
            SELECT media_id, ordinal, anchor_offset, chapter_title, media_type, byte_size,
                   width, height, alt_text, caption_text
            FROM document_media_anchors
            WHERE document_id = ? AND snapshot_hash = ? AND is_decorative = 0
              AND anchor_offset >= ? AND anchor_offset < ?
            ORDER BY anchor_offset ASC, ordinal ASC
        """, (document_id, snap_hash, start_offset, end_offset)).fetchall()

    result = {
        "document_id": document_id,
        "snapshot_hash": snap_hash,
        "total_media": state["media_count"],
        "page_media": [_row_to_media_dict(r) for r in page_rows],
    }
    if include_all:
        all_rows = db.execute("""
            SELECT media_id, ordinal, anchor_offset, chapter_title, media_type, byte_size,
                   width, height, alt_text, caption_text
            FROM document_media_anchors
            WHERE document_id = ? AND snapshot_hash = ? AND is_decorative = 0
            ORDER BY ordinal ASC
        """, (document_id, snap_hash)).fetchall()
        result["all_media"] = [_row_to_media_dict(r) for r in all_rows]
    return result


def read_epub_media_batch(db, document_id, media_ids):
    prepare_epub_media_tables(db)
    if not isinstance(media_ids, list) or not media_ids:
        return {"items": {}}
    clean_ids = [str(mid) for mid in media_ids[:MAX_BATCH_MEDIA_READ] if isinstance(mid, str) and mid]
    if not clean_ids:
        return {"items": {}}

    doc = db.execute(
        "SELECT text_hash, original_bytes FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if doc is None or not doc["original_bytes"]:
        raise EpubMediaError("找不到对应的 EPUB 原始文件字节。")

    placeholders = ",".join("?" for _ in clean_ids)
    rows = db.execute(
        f"""
        SELECT media_id, archive_member, media_type, image_sha256
        FROM document_media_anchors
        WHERE document_id = ? AND snapshot_hash = ? AND media_id IN ({placeholders})
        """,
        (document_id, doc["text_hash"], *clean_ids),
    ).fetchall()
    if not rows:
        return {"items": {}}

    items = {}
    try:
        with ZipFile(BytesIO(doc["original_bytes"])) as archive:
            names = set(archive.namelist())
            for row in rows:
                member = epub_path("", row["archive_member"])
                if member not in names:
                    continue
                raw = epub_member(archive, member, MAX_EPUB_IMAGE_BYTES)
                inspected = inspect_raster_image(raw)
                if inspected is None:
                    continue
                verified_mime, _w, _h = inspected
                if hashlib.sha256(raw).hexdigest() != row["image_sha256"]:
                    continue
                items[row["media_id"]] = {
                    "media_type": verified_mime,
                    "data_base64": base64.b64encode(raw).decode("ascii"),
                }
    except (BadZipFile, CompressionError, CorpusError) as exc:
        raise EpubMediaError("读取原书插图失败：EPUB 压缩包已损坏或受限。") from exc
    return {"items": items}


def epub_media_main():
    try:
        request = json.loads(sys.stdin.buffer.read())
        cmd = request["command"]
        with closing(open_library(Path(sys.argv[1]))) as db:
            if cmd == "list_epub_media":
                data = list_epub_media(
                    db,
                    request["document_id"],
                    int(request.get("start_offset", 0)),
                    int(request.get("end_offset", 0)),
                    include_all=bool(request.get("include_all", False)),
                    force_rebuild=bool(request.get("force_rebuild", False)),
                )
            elif cmd == "read_epub_media_batch":
                data = read_epub_media_batch(
                    db,
                    request["document_id"],
                    request.get("media_ids", []),
                )
            else:
                raise EpubMediaError("不支持的原书插图操作。")
        reply = {"status": "success", "data": data}
    except (EpubMediaError, CorpusError) as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, sqlite3.Error):
        reply = {"status": "failure", "error": "无法访问本地书库插图索引，请稍后重试。"}
    except (KeyError, TypeError, ValueError, OverflowError):
        reply = {"status": "failure", "error": "插图请求参数无效。"}
    print(json.dumps(reply, ensure_ascii=True))


if __name__ == "__main__":
    epub_media_main()
