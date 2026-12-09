"""本地书库封面派生存储、EPUB 自动提封、书源离线缓存与自定义换封引擎（FR-01 / INV-01 / INV-02 / INV-15）。

绝不修改 source_documents.normalized_text 与 text_hash：
1) 从 EPUB original_bytes 按 EPUB 3 cover-image -> EPUB 2 meta[name=cover] -> 封面页/manifest 启发式提取原书封面（存量旧书免重导）；
2) 支持本机选择自定义封面图（JPEG/PNG/WebP/GIF，上限 4 MiB，严格校验文件头魔数）；
3) 支持恢复默认（撤销自定义封面并自动回退原书 EPUB 封面或无图装帧封面）；
4) 无封面记录以 source_kind='none' 落库缓存，避免重复解压大体积 EPUB。
"""

import base64
import hashlib
import json
import posixpath
import re
import sqlite3
import struct
import sys
import urllib.parse
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

if "open_library" not in globals():
    from corpus import (
        MAX_FILE_BYTES,
        CorpusError,
        epub_check_encryption,
        epub_member,
        epub_path,
        epub_xml,
        open_library,
    )


MAX_COVER_BYTES = 4 * 1024 * 1024
MIN_COVER_DIMENSION = 32
_COVER_NAME_HINT_RE = re.compile(r"(?:^|[_\-/])cover(?:[_\-.0-9]|$)", re.IGNORECASE)


class BookCoverError(Exception):
    """可直接向界面展示的封面操作错误。"""


def _bc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def prepare_book_cover_tables(db):
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS document_covers (
            document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT '',
            image_bytes BLOB,
            image_sha256 TEXT NOT NULL DEFAULT '',
            width INTEGER,
            height INTEGER,
            updated_at TEXT NOT NULL
        );
    """)


def inspect_cover_image(data):
    """校验安全光栅图片魔数（JPEG/PNG/GIF/WebP）并读取像素宽高。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 12 or len(data) > MAX_COVER_BYTES:
        return None
    buf = memoryview(data)

    if len(buf) >= 24 and bytes(buf[:8]) == b"\x89PNG\r\n\x1a\n" and bytes(buf[12:16]) == b"IHDR":
        w, h = struct.unpack(">II", buf[16:24])
        return ("image/png", int(w), int(h)) if (w >= MIN_COVER_DIMENSION and h >= MIN_COVER_DIMENSION) else None

    if len(buf) >= 10 and bytes(buf[:6]) in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", buf[6:10])
        return ("image/gif", int(w), int(h)) if (w >= MIN_COVER_DIMENSION and h >= MIN_COVER_DIMENSION) else None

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
        if w is not None and h is not None and (w < MIN_COVER_DIMENSION or h < MIN_COVER_DIMENSION):
            return None
        return ("image/webp", int(w) if w else None, int(h) if h else None)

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
                return ("image/jpeg", int(w), int(h)) if (w >= MIN_COVER_DIMENSION and h >= MIN_COVER_DIMENSION) else None
            i += seg_len
        return ("image/jpeg", None, None)

    return None


class _CoverXhtmlImgFinder(HTMLParser):
    """提取封面 XHTML 页中的首个 <img src> 或 <svg><image href/xlink:href/>。"""

    def __init__(self, member_path):
        super().__init__(convert_charrefs=True)
        self.member_path = member_path
        self.candidates = []

    def handle_starttag(self, tag, attrs):
        t = tag.rsplit(":", 1)[-1].lower()
        if t not in ("img", "image"):
            return
        attr_map = {}
        for k, v in attrs:
            if k is None:
                continue
            attr_map[k.lower()] = v or ""
            if ":" in k:
                attr_map[k.rsplit(":", 1)[-1].lower()] = v or ""
        raw = (attr_map.get("src") or attr_map.get("href") or "").strip()
        if not raw:
            return
        parsed = urlsplit(raw)
        if parsed.scheme or parsed.netloc:
            return
        rel = unquote(parsed.path or "").strip()
        if not rel:
            return
        try:
            resolved = epub_path(posixpath.dirname(self.member_path), rel)
            self.candidates.append(resolved)
        except Exception:
            pass


def _bc_try_read_image(archive, names, member):
    if not member or member not in names:
        return None
    try:
        raw = epub_member(archive, member, MAX_COVER_BYTES)
    except Exception:
        return None
    info = inspect_cover_image(raw)
    if info is None:
        return None
    mtype, w, h = info
    return raw, mtype, w, h


def _bc_extract_from_xhtml(archive, names, xhtml_member):
    if not xhtml_member or xhtml_member not in names:
        return None
    try:
        data = epub_member(archive, xhtml_member, min(MAX_FILE_BYTES, 2 * 1024 * 1024))
        enc = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        finder = _CoverXhtmlImgFinder(xhtml_member)
        finder.feed(data.decode(enc, errors="ignore"))
        finder.close()
    except Exception:
        return None
    for img_member in finder.candidates:
        found = _bc_try_read_image(archive, names, img_member)
        if found is not None:
            return found
    return None


def extract_epub_cover(raw_bytes):
    """从 EPUB 原始字节中按标准优先级提取原书封面，返回 (bytes, media_type, width, height) 或 None。"""
    if not raw_bytes:
        return None
    try:
        with ZipFile(BytesIO(raw_bytes)) as archive:
            names = set(archive.namelist())
            if len(names) > 8_000:
                return None
            if epub_member(archive, "mimetype", 32) != b"application/epub+zip":
                return None
            epub_check_encryption(archive, list(names))
            container = epub_xml(archive, "META-INF/container.xml")
            rootfile = container.find("./{*}rootfiles/{*}rootfile")
            if rootfile is None or "full-path" not in rootfile.attrib:
                return None
            package_path = epub_path("", rootfile.attrib["full-path"])
            pkg_dir = posixpath.dirname(package_path)
            package = epub_xml(archive, package_path)
            manifest_items = package.findall("./{*}manifest/{*}item")
            manifest_by_id = {it.attrib["id"]: it for it in manifest_items if "id" in it.attrib}

            def resolve_item(item):
                href = item.attrib.get("href", "")
                if not href:
                    return None
                try:
                    return epub_path(pkg_dir, href)
                except Exception:
                    return None

            # 1) EPUB 3 标准：manifest item 带 properties="cover-image"
            for item in manifest_items:
                props = (item.attrib.get("properties") or "").split()
                if "cover-image" in props:
                    found = _bc_try_read_image(archive, names, resolve_item(item))
                    if found is not None:
                        return found

            # 2) EPUB 2 标准：<meta name="cover" content="<manifest-id>"/>
            for meta in package.findall("./{*}metadata/{*}meta"):
                if (meta.attrib.get("name") or "").strip().lower() == "cover":
                    cover_ref = (meta.attrib.get("content") or "").strip()
                    if cover_ref in manifest_by_id:
                        target_item = manifest_by_id[cover_ref]
                        member = resolve_item(target_item)
                        mtype = (target_item.attrib.get("media-type") or "").lower()
                        if mtype.startswith("image/"):
                            found = _bc_try_read_image(archive, names, member)
                            if found is not None:
                                return found
                        elif mtype in ("application/xhtml+xml", "text/html"):
                            found = _bc_extract_from_xhtml(archive, names, member)
                            if found is not None:
                                return found
                    # 部分非标准制作工具在 content 直接写路径
                    try:
                        direct_member = epub_path(pkg_dir, cover_ref)
                        found = _bc_try_read_image(archive, names, direct_member)
                        if found is not None:
                            return found
                    except Exception:
                        pass

            # 3) OPF <guide><reference type="cover" href="..."/>
            for ref in package.findall("./{*}guide/{*}reference"):
                if (ref.attrib.get("type") or "").strip().lower() == "cover":
                    href = (ref.attrib.get("href") or "").split("#", 1)[0].strip()
                    if href:
                        try:
                            member = epub_path(pkg_dir, href)
                        except Exception:
                            member = None
                        found = _bc_try_read_image(archive, names, member) or _bc_extract_from_xhtml(archive, names, member)
                        if found is not None:
                            return found

            # 4) manifest 中 id 或文件名明确包含 cover 的光栅图片
            for item in manifest_items:
                mtype = (item.attrib.get("media-type") or "").lower()
                if not mtype.startswith("image/") or "svg" in mtype:
                    continue
                ident = item.attrib.get("id") or ""
                href = item.attrib.get("href") or ""
                if _COVER_NAME_HINT_RE.search(ident) or _COVER_NAME_HINT_RE.search(href):
                    found = _bc_try_read_image(archive, names, resolve_item(item))
                    if found is not None:
                        return found

            # 5) spine 首页（若为封面页或首张插图页）
            first_ref = package.find("./{*}spine/{*}itemref")
            if first_ref is not None:
                first_item = manifest_by_id.get(first_ref.attrib.get("idref", ""))
                if first_item is not None:
                    mtype = (first_item.attrib.get("media-type") or "").lower()
                    member = resolve_item(first_item)
                    if mtype.startswith("image/"):
                        found = _bc_try_read_image(archive, names, member)
                        if found is not None:
                            return found
                    elif mtype in ("application/xhtml+xml", "text/html"):
                        ident = first_item.attrib.get("id") or ""
                        href = first_item.attrib.get("href") or ""
                        if _COVER_NAME_HINT_RE.search(ident) or _COVER_NAME_HINT_RE.search(href):
                            found = _bc_extract_from_xhtml(archive, names, member)
                            if found is not None:
                                return found
            return None
    except Exception:
        return None


def _bc_row_to_payload(row):
    if row is None or not row["image_bytes"]:
        return {
            "source_kind": row["source_kind"] if row else "none",
            "media_type": "",
            "data_base64": None,
            "width": None,
            "height": None,
        }
    return {
        "source_kind": row["source_kind"],
        "media_type": row["media_type"],
        "data_base64": base64.b64encode(bytes(row["image_bytes"])).decode("ascii"),
        "width": int(row["width"]) if row["width"] is not None else None,
        "height": int(row["height"]) if row["height"] is not None else None,
    }


def _bc_upsert_cover(db, document_id, snapshot_hash, source_kind, raw_bytes=None, media_type="", width=None, height=None):
    digest = hashlib.sha256(raw_bytes).hexdigest() if raw_bytes else ""
    now = _bc_now()
    db.execute("""
        INSERT INTO document_covers (
            document_id, snapshot_hash, source_kind, media_type, image_bytes,
            image_sha256, width, height, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (document_id) DO UPDATE SET
            snapshot_hash = excluded.snapshot_hash,
            source_kind = excluded.source_kind,
            media_type = excluded.media_type,
            image_bytes = excluded.image_bytes,
            image_sha256 = excluded.image_sha256,
            width = excluded.width,
            height = excluded.height,
            updated_at = excluded.updated_at
    """, (
        document_id, snapshot_hash, source_kind, media_type,
        sqlite3.Binary(raw_bytes) if raw_bytes else None,
        digest, width, height, now,
    ))


def ensure_book_covers(db, document_ids):
    """批量检查并补建缺失的 EPUB 封面缓存，返回封面与阅读进度字典。"""
    prepare_book_cover_tables(db)
    clean_ids = [str(d) for d in (document_ids or []) if isinstance(d, str) and d]
    if not clean_ids:
        return {"covers": {}, "progress": {}}

    covers = {}
    progress = {}
    placeholders = ",".join("?" for _ in clean_ids)

    existing_rows = {
        r["document_id"]: r
        for r in db.execute(
            f"SELECT * FROM document_covers WHERE document_id IN ({placeholders})",
            clean_ids,
        ).fetchall()
    }
    doc_rows = {
        r["document_id"]: r
        for r in db.execute(
            f"SELECT document_id, filename, text_hash, original_bytes FROM source_documents WHERE document_id IN ({placeholders})",
            clean_ids,
        ).fetchall()
    }

    with db:
        for doc_id in clean_ids:
            doc = doc_rows.get(doc_id)
            if doc is None:
                continue
            cached = existing_rows.get(doc_id)
            if cached is not None and (cached["source_kind"] in ("custom", "book_source") or cached["snapshot_hash"] == doc["text_hash"]):
                covers[doc_id] = _bc_row_to_payload(cached)
                continue

            is_epub = Path(doc["filename"]).suffix.lower() == ".epub"
            extracted = extract_epub_cover(doc["original_bytes"]) if is_epub else None
            if extracted is not None:
                raw, mtype, w, h = extracted
                _bc_upsert_cover(db, doc_id, doc["text_hash"], "epub", raw, mtype, w, h)
                covers[doc_id] = {
                    "source_kind": "epub",
                    "media_type": mtype,
                    "data_base64": base64.b64encode(raw).decode("ascii"),
                    "width": w,
                    "height": h,
                }
            else:
                _bc_upsert_cover(db, doc_id, doc["text_hash"], "none")
                covers[doc_id] = _bc_row_to_payload(None)

    has_pos = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'reading_positions'").fetchone()
    if has_pos:
        pos_rows = db.execute(
            f"""
            SELECT p.document_id, p.offset
            FROM reading_positions p
            JOIN source_documents d ON d.document_id = p.document_id AND d.text_hash = p.snapshot_hash
            WHERE p.document_id IN ({placeholders})
            """,
            clean_ids,
        ).fetchall()
        for r in pos_rows:
            progress[r["document_id"]] = int(r["offset"])

    return {"covers": covers, "progress": progress}


def set_custom_book_cover(db, document_id, image_path):
    """将用户选择的本机图片校验后设为作品自定义封面（保留原快照不变）。"""
    prepare_book_cover_tables(db)
    doc = db.execute(
        "SELECT document_id, text_hash FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if doc is None:
        raise BookCoverError("找不到对应的作品快照。")
    path = Path(image_path)
    if not path.is_file():
        raise BookCoverError("无法读取所选封面图片文件。")
    try:
        with path.open("rb") as f:
            raw = f.read(MAX_COVER_BYTES + 1)
    except OSError as exc:
        raise BookCoverError("无法打开所选封面图片，请检查文件权限。") from exc
    if len(raw) > MAX_COVER_BYTES:
        raise BookCoverError("封面图片大小不能超过 4 MiB。")
    inspected = inspect_cover_image(raw)
    if inspected is None:
        raise BookCoverError("所选文件不是有效的 JPEG、PNG、WebP 或 GIF 图片（尺寸须不小于 32×32）。")
    mtype, w, h = inspected
    with db:
        _bc_upsert_cover(db, document_id, doc["text_hash"], "custom", raw, mtype, w, h)
    return {
        "document_id": document_id,
        "cover": {
            "source_kind": "custom",
            "media_type": mtype,
            "data_base64": base64.b64encode(raw).decode("ascii"),
            "width": w,
            "height": h,
        },
    }


def reset_book_cover(db, document_id):
    """移除自定义封面；若是 EPUB 自动重新提取原书封面，否则恢复为出版级装帧封面。"""
    prepare_book_cover_tables(db)
    doc = db.execute(
        "SELECT document_id, filename, text_hash, original_bytes FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if doc is None:
        raise BookCoverError("找不到对应的作品快照。")
    is_epub = Path(doc["filename"]).suffix.lower() == ".epub"
    extracted = extract_epub_cover(doc["original_bytes"]) if is_epub else None
    with db:
        if extracted is not None:
            raw, mtype, w, h = extracted
            _bc_upsert_cover(db, document_id, doc["text_hash"], "epub", raw, mtype, w, h)
            payload = {
                "source_kind": "epub",
                "media_type": mtype,
                "data_base64": base64.b64encode(raw).decode("ascii"),
                "width": w,
                "height": h,
            }
        else:
            _bc_upsert_cover(db, document_id, doc["text_hash"], "none")
            payload = _bc_row_to_payload(None)
    return {"document_id": document_id, "cover": payload}


def book_covers_main():
    try:
        request = json.loads(sys.stdin.buffer.read())
        cmd = request["command"]
        with closing(open_library(Path(sys.argv[1]))) as db:
            if cmd == "ensure_covers":
                data = ensure_book_covers(db, request.get("document_ids", []))
            elif cmd == "set_custom_cover":
                data = set_custom_book_cover(db, request["document_id"], request["path"])
            elif cmd == "reset_cover":
                data = reset_book_cover(db, request["document_id"])
            else:
                raise BookCoverError("不支持的封面操作。")
        reply = {"status": "success", "data": data}
    except (BookCoverError, CorpusError) as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, sqlite3.Error):
        reply = {"status": "failure", "error": "无法访问本地书库封面存储，请稍后重试。"}
    except (KeyError, TypeError, ValueError, OverflowError):
        reply = {"status": "failure", "error": "封面请求参数无效。"}
    print(json.dumps(reply, ensure_ascii=True))


if __name__ == "__main__":
    book_covers_main()
