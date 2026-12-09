"""文内注释与章回互引派生寻址引擎（FR-02 / INV-01 / INV-02 / INV-15）。

不修改 source_documents.normalized_text 与 text_hash，仅基于不可变原文快照与原始字节
构造可随时清空重建的派生引用映射表 document_reference_links：
1) 通道 A（EPUB）：从 original_bytes 复刻 EpubBody 段落拼接，精确还原 <a href="#..."> 超链接与注释目标的 Unicode 码点映射；
2) 通道 B（TXT / Markdown / 平铺 EPUB）：确定性配对 Markdown [^id]、带圈数字 ①-㊿ 与方括号注码 [1]/[注1]/〔1〕；
3) 通道 C（全格式）：识别显式章回互引（如「详见第三回」「参见第五章」）并映射至 document_chapters 真实目录项。
"""

import hashlib
import json
import posixpath
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

if "read_catalog_entries" not in globals():
    from corpus import (
        MAX_EPUB_TEXT_BYTES,
        MAX_FILE_BYTES,
        EpubMetadataTree,
        epub_check_encryption,
        epub_member,
        epub_path,
        epub_xml,
        open_library,
        read_catalog_entries,
    )


REFERENCE_PARSER_VERSION = 2
MAX_REFERENCE_LINKS_PER_DOC = 12_000
MAX_PREVIEW_CHARS = 360

_RL_NOTE_CHAPTER_RE = re.compile(r"(注释|尾注|附注|校注|注釈|譯注|译注|脚注|notes|endnotes)", re.IGNORECASE)
_RL_STANDALONE_NOTE_HEADING_RE = re.compile(
    r"^[ \t]*(?:全书|附录[·・\s]*)?(?:注释|尾注|附注|校注|译注|譯注|脚注|Notes|Endnotes)[ \t]*$",
    re.IGNORECASE,
)
_RL_CHAPTER_NUM_RE = re.compile(r"第([0-9０-９零〇一二三四五六七八九十百千万两]+)([章节回卷部篇])")
_RL_EXPLICIT_CHAPTER_REF_RE = re.compile(
    r"(?:详见|参见|参看|参阅|见前文|见后文|如前文|见于|参看前文|参看后文|本书)\s*"
    r"(第[0-9０-９零〇一二三四五六七八九十百千万两]+[章节回卷部篇])"
)
_RL_MD_DEF_RE = re.compile(r"^[ \t]*\[\^([^\s\[\]]{1,24})\]:[ \t]*(.*)$")
_RL_MD_REF_RE = re.compile(r"\[\^([^\s\[\]]{1,24})\](?!:)")

# 带圈数字 ①..⑳ (U+2460..U+2473), ㉑..㉟ (U+3251..U+325F), ㊱..㊿ (U+32B1..U+32BF)
_RL_CIRCLED_CHARS = (
    "".join(chr(c) for c in range(0x2460, 0x2474))
    + "".join(chr(c) for c in range(0x3251, 0x3260))
    + "".join(chr(c) for c in range(0x32B1, 0x32C0))
)
_RL_CIRCLED_RE = re.compile(f"[{re.escape(_RL_CIRCLED_CHARS)}]")
_RL_CIRCLED_DEF_RE = re.compile(rf"^[ \t]*([{re.escape(_RL_CIRCLED_CHARS)}])[ \t：:、.]*(.+)$")

# 方括号注码：[1]、[注1]、〔1〕、【注1】
_RL_BRACKET_DEF_RE = re.compile(
    r"^[ \t]*(\[(?:注)?([1-9][0-9]{0,2})\]|〔(?:注)?([1-9][0-9]{0,2})〕|【注([1-9][0-9]{0,2})】)[ \t：:、.]*(.+)$"
)
_RL_BRACKET_REF_RE = re.compile(
    r"(\[(?:注)?([1-9][0-9]{0,2})\]|〔(?:注)?([1-9][0-9]{0,2})〕|【注([1-9][0-9]{0,2})】)"
)

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
    "0": 0, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9,
    "０": 0, "１": 1, "２": 2, "３": 3, "４": 4, "５": 5, "６": 6, "７": 7, "８": 8, "９": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def _rl_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _rl_sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_cn_number(raw):
    text = str(raw or "").strip()
    if not text:
        return None
    if all(ch in _CN_DIGITS for ch in text) and any(ch.isdigit() or "０" <= ch <= "９" for ch in text):
        try:
            return int("".join(str(_CN_DIGITS[ch]) for ch in text))
        except ValueError:
            return None
    total = 0
    section = 0
    num = 0
    has_any = False
    for ch in text:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
            has_any = True
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            has_any = True
            if unit == 10000:
                section = (section + num) * unit
                total += section
                section = 0
                num = 0
            else:
                if num == 0 and unit == 10 and section == 0 and total == 0:
                    num = 1
                section += num * unit
                num = 0
        else:
            return None
    if not has_any:
        return None
    val = total + section + num
    return val if val > 0 else None


def prepare_reference_link_tables(db):
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS document_reference_index_state (
            document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            parser_version INTEGER NOT NULL,
            link_count INTEGER NOT NULL DEFAULT 0,
            built_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS document_reference_links (
            ref_id TEXT PRIMARY KEY,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            ref_kind TEXT NOT NULL,
            marker_text TEXT NOT NULL,
            source_start INTEGER NOT NULL CHECK (source_start >= 0),
            source_end INTEGER NOT NULL CHECK (source_end > source_start),
            source_quote_hash TEXT NOT NULL,
            target_start INTEGER NOT NULL CHECK (target_start >= 0),
            target_end INTEGER NOT NULL CHECK (target_end > target_start),
            target_label TEXT NOT NULL,
            preview_text TEXT NOT NULL,
            resolution_tier TEXT NOT NULL,
            alt_targets_json TEXT NOT NULL DEFAULT '[]'
        );
        CREATE INDEX IF NOT EXISTS idx_doc_ref_links_range
        ON document_reference_links (document_id, snapshot_hash, source_start, source_end);
    """)
    cols = {r[1] for r in db.execute("PRAGMA table_info(document_reference_links)").fetchall()}
    if "alt_targets_json" not in cols:
        db.execute("ALTER TABLE document_reference_links ADD COLUMN alt_targets_json TEXT NOT NULL DEFAULT '[]'")


def _collapse_and_map(raw_joined):
    """与 corpus.EpubBody.flush() 100% 等价的空白折叠与去首尾空白，并产出 raw->clean 码点映射。"""
    n = len(raw_joined)
    # 1) 折叠连续 [ \t]+ -> 单个空格
    collapsed_chars = []
    raw_to_col = [0] * (n + 1)
    i = 0
    while i < n:
        ch = raw_joined[i]
        if ch in (" ", "\t"):
            start_pos = len(collapsed_chars)
            collapsed_chars.append(" ")
            while i < n and raw_joined[i] in (" ", "\t"):
                raw_to_col[i] = start_pos
                i += 1
        else:
            raw_to_col[i] = len(collapsed_chars)
            collapsed_chars.append(ch)
            i += 1
    raw_to_col[n] = len(collapsed_chars)
    collapsed = "".join(collapsed_chars)

    # 2) strip(" \t\n\r\f")
    strip_set = set(" \t\n\r\f")
    left = 0
    right = len(collapsed)
    while left < right and collapsed[left] in strip_set:
        left += 1
    while right > left and collapsed[right - 1] in strip_set:
        right -= 1
    cleaned = collapsed[left:right]
    clean_len = len(cleaned)

    raw_to_clean = [0] * (n + 1)
    for idx in range(n + 1):
        c = raw_to_col[idx] - left
        if c < 0:
            c = 0
        elif c > clean_len:
            c = clean_len
        raw_to_clean[idx] = c
    return cleaned, raw_to_clean


class _EpubReferenceBody(HTMLParser):
    """与 corpus.EpubBody 严格同步的 EPUB 段落与超链接/锚点偏移提取器。"""

    headings = {f"h{level}": level for level in range(1, 7)}
    blocks = {
        "address", "article", "aside", "blockquote", "div", "dl", "dt", "dd",
        "figcaption", "footer", "header", "li", "main", "p", "pre", "section", "td", "th", "tr",
    }
    skipped = {"iframe", "noscript", "object", "script", "style", "svg", "template"}

    def __init__(self, member_path):
        super().__init__(convert_charrefs=True)
        self.member_path = member_path
        self.member_dir = posixpath.dirname(member_path)
        self.in_body = False
        self.skip_stack = []
        self.parts = []
        self.raw_len = 0
        self.paragraphs = []
        self._pending_ids = []
        self._active_link = None
        self._para_links = []
        self._para_ids = []

    def _record_raw(self, chunk):
        if chunk:
            self.parts.append(chunk)
            self.raw_len += len(chunk)

    def flush(self):
        raw_joined = "".join(self.parts)
        cleaned, raw_to_clean = _collapse_and_map(raw_joined)
        if cleaned:
            links_clean = []
            for r_s, r_e, href, epub_type in self._para_links:
                cs = raw_to_clean[min(r_s, len(raw_joined))]
                ce = raw_to_clean[min(r_e, len(raw_joined))]
                if ce > cs:
                    links_clean.append((cs, ce, href, epub_type))
            ids_clean = list(dict.fromkeys(self._pending_ids + self._para_ids))
            self.paragraphs.append((cleaned, ids_clean, links_clean))
            self._pending_ids.clear()
        else:
            # 空块若挂有 id（如 <div id="fn1"><p>...</p></div>），顺延到紧随其后的首个非空段
            if self._para_ids:
                self._pending_ids.extend(self._para_ids)
        self.parts.clear()
        self.raw_len = 0
        self._para_links.clear()
        self._para_ids.clear()
        self._active_link = None

    def handle_starttag(self, tag, attrs):
        tag = tag.rsplit(":", 1)[-1].lower()
        attr_map = {}
        for k, v in attrs:
            if k is None:
                continue
            attr_map[k.lower()] = v or ""
            if ":" in k:
                attr_map[k.rsplit(":", 1)[-1].lower()] = v or ""
        if tag == "body":
            self.in_body = True
        if not self.in_body:
            return
        if tag in self.skipped:
            self.skip_stack.append(tag)
        if self.skip_stack:
            return
        if tag in self.headings or tag in self.blocks or tag == "hr":
            self.flush()
        el_id = (attr_map.get("id") or attr_map.get("name") or "").strip()
        if el_id:
            self._para_ids.append(el_id)
        if tag == "br":
            self._record_raw("\n")
        elif tag == "a":
            href = (attr_map.get("href") or "").strip()
            epub_type = (attr_map.get("type") or attr_map.get("role") or "").strip().lower()
            if href and not href.startswith(("http://", "https://", "mailto:", "javascript:")):
                self._active_link = (self.raw_len, href, epub_type)

    def handle_endtag(self, tag):
        tag = tag.rsplit(":", 1)[-1].lower()
        if self.skip_stack:
            if tag == self.skip_stack[-1]:
                self.skip_stack.pop()
            return
        if tag == "a" and self._active_link is not None:
            r_s, href, epub_type = self._active_link
            if self.raw_len > r_s:
                self._para_links.append((r_s, self.raw_len, href, epub_type))
            self._active_link = None
        if self.in_body and (tag in self.headings or tag in self.blocks or tag == "body"):
            self.flush()
        if tag == "body":
            self.in_body = False

    def handle_data(self, data):
        if self.in_body and not self.skip_stack and data:
            self._record_raw(re.sub(r"[ \t\n\r\f]+", " ", data))


def _resolve_epub_href(member_path, raw_href):
    try:
        parsed = urlsplit(raw_href)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    frag = unquote(parsed.fragment or "").strip()
    path_part = unquote(parsed.path or "").strip()
    if path_part:
        try:
            target_member = epub_path(posixpath.dirname(member_path), path_part)
        except Exception:
            return None
    else:
        target_member = member_path
    return target_member, frag


def _extract_epub_references(raw_bytes, normalized_text):
    if not raw_bytes:
        return []
    try:
        with ZipFile(BytesIO(raw_bytes)) as archive:
            names = archive.namelist()
            if len(names) > 8_000 or len(set(names)) != len(names):
                return []
            if epub_member(archive, "mimetype", 32) != b"application/epub+zip":
                return []
            epub_check_encryption(archive, names)
            container = epub_xml(archive, "META-INF/container.xml")
            rootfile = container.find("./{*}rootfiles/{*}rootfile")
            package_path = epub_path("", rootfile.attrib["full-path"])
            package = epub_xml(archive, package_path)
            manifest = {item.attrib["id"]: item for item in package.findall("./{*}manifest/{*}item")}

            offset = 0
            bytes_left = MAX_EPUB_TEXT_BYTES
            targets_by_id = {}       # (member, frag) -> (start, end, text)
            targets_by_member = {}   # member -> (start, end, text)
            raw_links = []           # (src_start, src_end, para_start, member, href, epub_type)

            for reference in package.findall("./{*}spine/{*}itemref"):
                item = manifest.get(reference.attrib.get("idref", ""))
                if item is None:
                    continue
                mtype = item.get("media-type") or ""
                if mtype not in {"application/xhtml+xml", "text/html"}:
                    continue
                member = epub_path(posixpath.dirname(package_path), item.attrib["href"])
                chapter_bytes = epub_member(archive, member, min(MAX_FILE_BYTES, bytes_left))
                bytes_left -= len(chapter_bytes)
                encoding = "utf-16" if chapter_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
                body = _EpubReferenceBody(member)
                body.feed(chapter_bytes.decode(encoding))
                body.close()
                body.flush()

                for para_text, ids_clean, links_clean in body.paragraphs:
                    p_start = offset
                    p_end = offset + len(para_text)
                    if member not in targets_by_member:
                        targets_by_member[member] = (p_start, p_end, para_text)
                    for el_id in ids_clean:
                        targets_by_id.setdefault((member, el_id), (p_start, p_end, para_text))
                    for cs, ce, href, epub_type in links_clean:
                        raw_links.append((p_start + cs, p_start + ce, p_start, member, href, epub_type))
                    offset = p_end + 2
    except (
        BadZipFile, CompressionError, ET.ParseError, KeyError, AttributeError,
        ValueError, UnicodeDecodeError, RuntimeError, Exception,
    ):
        return []

    results = []
    text_len = len(normalized_text)
    for src_s, src_e, para_s, member, href, epub_type in raw_links:
        if src_s < 0 or src_e <= src_s or src_e > text_len:
            continue
        marker = normalized_text[src_s:src_e]
        marker_stripped = marker.strip()
        if not marker_stripped or len(marker_stripped) > 24:
            continue
        resolved = _resolve_epub_href(member, href)
        if resolved is None:
            continue
        t_member, t_frag = resolved
        target = targets_by_id.get((t_member, t_frag)) if t_frag else targets_by_member.get(t_member)
        if target is None:
            continue
        t_start, t_end, t_text = target
        if t_start == para_s or t_end <= t_start or t_end > text_len:
            continue
        # 优先判定脚注/注释链接
        is_note = (
            "noteref" in epub_type
            or "footnote" in epub_type
            or "endnote" in epub_type
            or bool(re.fullmatch(r"[\[\(〔【注#*\s]*[0-9０-９①-㊿a-zA-Z]{1,4}[\]\)〕】\s]*", marker_stripped))
            or len(marker_stripped) <= 6
        )
        ref_kind = "footnote" if is_note else "chapter_ref"
        label = f"原文注释 {marker_stripped}" if ref_kind == "footnote" else "文内跳转位置"
        preview = t_text[:MAX_PREVIEW_CHARS]
        if len(t_text) > MAX_PREVIEW_CHARS:
            preview = preview.rstrip() + "…"
        results.append({
            "ref_kind": ref_kind,
            "marker_text": marker,
            "source_start": src_s,
            "source_end": src_e,
            "target_start": t_start,
            "target_end": t_end,
            "target_label": label,
            "preview_text": preview,
            "resolution_tier": "epub_href",
        })
    return results


def _build_chapter_bounds(normalized_text, chapters):
    text_len = len(normalized_text)
    entries = list(chapters or [])
    known_starts = {c[0] for c in entries}
    # 对纯 TXT 补充识别独立成行的「注释 / 全书尾注 / 附注」节标题（无需「第X章」前缀）
    for ls, _le, line in _iter_lines_with_offsets(normalized_text):
        if ls in known_starts:
            continue
        stripped = line.strip()
        if stripped and len(stripped) <= 24 and _RL_STANDALONE_NOTE_HEADING_RE.fullmatch(stripped):
            entries.append((ls, stripped, 1))
            known_starts.add(ls)

    if not entries:
        return [(0, text_len, "全文", False)]
    ordered = sorted(entries, key=lambda c: c[0])
    bounds = []
    if ordered[0][0] > 0:
        bounds.append((0, ordered[0][0], "前文", False))
    for i, (start, title, _lvl) in enumerate(ordered):
        end = ordered[i + 1][0] if i + 1 < len(ordered) else text_len
        if end > start:
            bounds.append((start, end, title, bool(_RL_NOTE_CHAPTER_RE.search(title))))
    return bounds


def _iter_lines_with_offsets(text, start_offset=0, end_offset=None):
    limit = len(text) if end_offset is None else min(len(text), end_offset)
    pos = max(0, start_offset)
    while pos < limit:
        nl = text.find("\n", pos, limit)
        if nl < 0:
            yield pos, limit, text[pos:limit]
            break
        yield pos, nl, text[pos:nl]
        pos = nl + 1


def _extract_markdown_footnotes(normalized_text):
    defs = {}
    def_line_ranges = []
    lines = list(_iter_lines_with_offsets(normalized_text))
    i = 0
    while i < len(lines):
        ls, le, content = lines[i]
        m = _RL_MD_DEF_RE.match(content)
        if m:
            label = m.group(1)
            body_parts = [m.group(2).strip()]
            end_pos = le
            j = i + 1
            while j < len(lines):
                _, nle, ncontent = lines[j]
                if ncontent.startswith(("    ", "\t")) and ncontent.strip():
                    body_parts.append(ncontent.strip())
                    end_pos = nle
                    j += 1
                else:
                    break
            preview = "\n".join(p for p in body_parts if p).strip()
            if preview:
                defs[label] = (ls, end_pos, preview)
                def_line_ranges.append((ls, end_pos))
            i = j
            continue
        i += 1
    if not defs:
        return []

    def _in_def(pos):
        for ds, de in def_line_ranges:
            if ds <= pos < de:
                return True
        return False

    results = []
    for m in _RL_MD_REF_RE.finditer(normalized_text):
        label = m.group(1)
        if label not in defs or _in_def(m.start()):
            continue
        t_s, t_e, preview = defs[label]
        if len(preview) > MAX_PREVIEW_CHARS:
            preview = preview[:MAX_PREVIEW_CHARS].rstrip() + "…"
        results.append({
            "ref_kind": "footnote",
            "marker_text": m.group(0),
            "source_start": m.start(),
            "source_end": m.end(),
            "target_start": t_s,
            "target_end": t_e,
            "target_label": f"脚注 [^{label}]",
            "preview_text": preview,
            "resolution_tier": "markdown_fn",
        })
    return results


def _normalize_bracket_key(m):
    for g in (2, 3, 4):
        v = m.group(g)
        if v:
            return v
    return None


def _extract_plain_footnotes(normalized_text, chapters):
    bounds = _build_chapter_bounds(normalized_text, chapters)

    # 1) 收集全书专门的「注释/尾注」章节里的定义（供跨章兜底）
    endnote_circled = {}
    endnote_bracket = {}
    for b_start, b_end, b_title, is_note_ch in bounds:
        if not is_note_ch:
            continue
        for ls, le, line in _iter_lines_with_offsets(normalized_text, b_start, b_end):
            cm = _RL_CIRCLED_DEF_RE.match(line)
            if cm:
                body = cm.group(2).strip()
                if len(body) >= 2:
                    endnote_circled.setdefault(cm.group(1), (ls, le, body, b_title))
                continue
            bm = _RL_BRACKET_DEF_RE.match(line)
            if bm:
                key = _normalize_bracket_key(bm)
                body = bm.group(5).strip()
                if key and len(body) >= 2:
                    endnote_bracket.setdefault(key, (ls, le, body, b_title))

    results = []
    # 2) 按章作用域匹配：优先匹配本章内部（通常在章末）的行首注释定义，其次匹配全书尾注章
    for b_start, b_end, b_title, is_note_ch in bounds:
        if is_note_ch:
            continue
        chap_circled_defs = {}
        chap_bracket_defs = {}
        def_starts = set()

        for ls, le, line in _iter_lines_with_offsets(normalized_text, b_start, b_end):
            cm = _RL_CIRCLED_DEF_RE.match(line)
            if cm:
                body = cm.group(2).strip()
                if len(body) >= 2:
                    chap_circled_defs.setdefault(cm.group(1), (ls, le, body))
                    def_starts.add(ls)
                continue
            bm = _RL_BRACKET_DEF_RE.match(line)
            if bm:
                key = _normalize_bracket_key(bm)
                body = bm.group(5).strip()
                if key and len(body) >= 2:
                    chap_bracket_defs.setdefault(key, (ls, le, body))
                    def_starts.add(ls)

        if not chap_circled_defs and not chap_bracket_defs and not endnote_circled and not endnote_bracket:
            continue

        for ls, le, line in _iter_lines_with_offsets(normalized_text, b_start, b_end):
            if ls in def_starts:
                continue
            if chap_circled_defs or endnote_circled:
                for cm in _RL_CIRCLED_RE.finditer(line):
                    sym = cm.group(0)
                    src_s = ls + cm.start()
                    src_e = ls + cm.end()
                    if sym in chap_circled_defs:
                        t_s, t_e, body = chap_circled_defs[sym]
                        if t_s > src_s:
                            prev = body[:MAX_PREVIEW_CHARS].rstrip() + ("…" if len(body) > MAX_PREVIEW_CHARS else "")
                            alts = []
                            if sym in endnote_circled:
                                et_s, et_e, ebody, note_title = endnote_circled[sym]
                                if et_s != t_s:
                                    eprev = ebody[:MAX_PREVIEW_CHARS].rstrip() + ("…" if len(ebody) > MAX_PREVIEW_CHARS else "")
                                    alts.append({
                                        "target_start": et_s,
                                        "target_end": et_e,
                                        "target_label": f"{note_title[:16]} {sym}",
                                        "preview_text": eprev,
                                    })
                            results.append({
                                "ref_kind": "footnote",
                                "marker_text": sym,
                                "source_start": src_s,
                                "source_end": src_e,
                                "target_start": t_s,
                                "target_end": t_e,
                                "target_label": f"本章注释 {sym}",
                                "preview_text": prev,
                                "resolution_tier": "chapter_note_pair",
                                "alt_targets": alts,
                            })
                    elif sym in endnote_circled:
                        t_s, t_e, body, note_title = endnote_circled[sym]
                        prev = body[:MAX_PREVIEW_CHARS].rstrip() + ("…" if len(body) > MAX_PREVIEW_CHARS else "")
                        results.append({
                            "ref_kind": "footnote",
                            "marker_text": sym,
                            "source_start": src_s,
                            "source_end": src_e,
                            "target_start": t_s,
                            "target_end": t_e,
                            "target_label": f"{note_title[:16]} {sym}",
                            "preview_text": prev,
                            "resolution_tier": "endnote_pair",
                            "alt_targets": [],
                        })

            if chap_bracket_defs or endnote_bracket:
                for bm in _RL_BRACKET_REF_RE.finditer(line):
                    key = _normalize_bracket_key(bm)
                    if not key:
                        continue
                    src_s = ls + bm.start()
                    src_e = ls + bm.end()
                    marker = bm.group(1)
                    if key in chap_bracket_defs:
                        t_s, t_e, body = chap_bracket_defs[key]
                        if t_s > src_s:
                            prev = body[:MAX_PREVIEW_CHARS].rstrip() + ("…" if len(body) > MAX_PREVIEW_CHARS else "")
                            alts = []
                            if key in endnote_bracket:
                                et_s, et_e, ebody, note_title = endnote_bracket[key]
                                if et_s != t_s:
                                    eprev = ebody[:MAX_PREVIEW_CHARS].rstrip() + ("…" if len(ebody) > MAX_PREVIEW_CHARS else "")
                                    alts.append({
                                        "target_start": et_s,
                                        "target_end": et_e,
                                        "target_label": f"{note_title[:16]} {marker}",
                                        "preview_text": eprev,
                                    })
                            results.append({
                                "ref_kind": "footnote",
                                "marker_text": marker,
                                "source_start": src_s,
                                "source_end": src_e,
                                "target_start": t_s,
                                "target_end": t_e,
                                "target_label": f"本章注释 {marker}",
                                "preview_text": prev,
                                "resolution_tier": "chapter_note_pair",
                                "alt_targets": alts,
                            })
                    elif key in endnote_bracket:
                        t_s, t_e, body, note_title = endnote_bracket[key]
                        prev = body[:MAX_PREVIEW_CHARS].rstrip() + ("…" if len(body) > MAX_PREVIEW_CHARS else "")
                        results.append({
                            "ref_kind": "footnote",
                            "marker_text": marker,
                            "source_start": src_s,
                            "source_end": src_e,
                            "target_start": t_s,
                            "target_end": t_e,
                            "target_label": f"{note_title[:16]} {marker}",
                            "preview_text": prev,
                            "resolution_tier": "endnote_pair",
                            "alt_targets": [],
                        })
    return results


def _extract_chapter_cross_references(normalized_text, chapters):
    if not chapters:
        return []
    text_len = len(normalized_text)
    chapter_map = {}  # (num, unit) -> (start_offset, end_offset, title)
    chapter_num_only = {}
    ordered = sorted(chapters, key=lambda c: c[0])
    for idx, (start, title, _lvl) in enumerate(ordered):
        end = ordered[idx + 1][0] if idx + 1 < len(ordered) else text_len
        m = _RL_CHAPTER_NUM_RE.search(title)
        if not m:
            continue
        num = _parse_cn_number(m.group(1))
        unit = m.group(2)
        if num is None:
            continue
        chapter_map.setdefault((num, unit), (start, end, title))
        chapter_num_only.setdefault(num, (start, end, title))

    if not chapter_map:
        return []

    results = []
    for m in _RL_EXPLICIT_CHAPTER_REF_RE.finditer(normalized_text):
        phrase = m.group(1)
        cm = _RL_CHAPTER_NUM_RE.fullmatch(phrase)
        if not cm:
            continue
        num = _parse_cn_number(cm.group(1))
        unit = cm.group(2)
        if num is None:
            continue
        target = chapter_map.get((num, unit)) or chapter_num_only.get(num)
        if target is None:
            continue
        t_start, t_end, t_title = target
        src_s = m.start(1)
        src_e = m.end(1)
        # 避免指向当前所在章自身
        if t_start <= src_s < t_end:
            continue
        snippet_end = min(t_end, t_start + 260)
        snippet = normalized_text[t_start:snippet_end].strip()
        if snippet_end < t_end:
            snippet = snippet.rstrip() + "…"
        results.append({
            "ref_kind": "chapter_ref",
            "marker_text": phrase,
            "source_start": src_s,
            "source_end": src_e,
            "target_start": t_start,
            "target_end": min(t_end, t_start + max(1, len(t_title))),
            "target_label": t_title[:40],
            "preview_text": snippet[:MAX_PREVIEW_CHARS],
            "resolution_tier": "chapter_title_match",
        })
    return results


def build_document_reference_links(db, document_id, *, force=False):
    """为指定文档快照提取并持久化可重建的文内注释与章回互引映射（INV-02 / INV-15）。"""
    prepare_reference_link_tables(db)
    doc = db.execute("""
        SELECT document_id, filename, original_bytes, normalized_text, text_hash
        FROM source_documents WHERE document_id = ?
    """, (document_id,)).fetchone()
    if doc is None:
        return {"document_id": document_id, "snapshot_hash": "", "total_links": 0, "rebuilt": False}

    snap = doc["text_hash"]
    if not force:
        existing = db.execute("""
            SELECT snapshot_hash, parser_version, link_count
            FROM document_reference_index_state WHERE document_id = ?
        """, (document_id,)).fetchone()
        if (
            existing is not None
            and existing["snapshot_hash"] == snap
            and int(existing["parser_version"]) == REFERENCE_PARSER_VERSION
        ):
            return {
                "document_id": document_id,
                "snapshot_hash": snap,
                "total_links": int(existing["link_count"]),
                "rebuilt": False,
            }

    full_text = doc["normalized_text"] or ""
    filename = doc["filename"] or ""
    chapters = read_catalog_entries(db, document_id, filename, full_text)

    candidates = []
    if Path(filename).suffix.lower() == ".epub" and doc["original_bytes"]:
        candidates.extend(_extract_epub_references(bytes(doc["original_bytes"]), full_text))
    if Path(filename).suffix.lower() in {".md", ".markdown"}:
        candidates.extend(_extract_markdown_footnotes(full_text))
    candidates.extend(_extract_plain_footnotes(full_text, chapters))
    candidates.extend(_extract_chapter_cross_references(full_text, chapters))

    # 按来源优先级去重叠并逐条校验原文切片（INV-02）
    tier_priority = {
        "epub_href": 0,
        "markdown_fn": 1,
        "chapter_note_pair": 2,
        "endnote_pair": 3,
        "chapter_title_match": 4,
    }
    candidates.sort(key=lambda item: (tier_priority.get(item["resolution_tier"], 9), item["source_start"], -(item["source_end"] - item["source_start"])))

    accepted = []
    occupied = []  # 已接受的 (start, end)
    text_len = len(full_text)
    for item in candidates:
        if len(accepted) >= MAX_REFERENCE_LINKS_PER_DOC:
            break
        s, e = int(item["source_start"]), int(item["source_end"])
        ts, te = int(item["target_start"]), int(item["target_end"])
        if s < 0 or e <= s or e > text_len or ts < 0 or te <= ts or te > text_len:
            continue
        if full_text[s:e] != item["marker_text"]:
            continue
        if any(not (e <= os_ or s >= oe_) for os_, oe_ in occupied):
            continue
        occupied.append((s, e))
        accepted.append((
            uuid4().hex,
            document_id,
            snap,
            item["ref_kind"],
            item["marker_text"],
            s,
            e,
            _rl_sha256(item["marker_text"]),
            ts,
            te,
            item["target_label"],
            item["preview_text"],
            item["resolution_tier"],
            json.dumps(item.get("alt_targets") or [], ensure_ascii=False),
        ))

    now = _rl_now()
    with db:
        db.execute("DELETE FROM document_reference_links WHERE document_id = ?", (document_id,))
        if accepted:
            db.executemany("""
                INSERT INTO document_reference_links (
                    ref_id, document_id, snapshot_hash, ref_kind, marker_text,
                    source_start, source_end, source_quote_hash,
                    target_start, target_end, target_label, preview_text, resolution_tier,
                    alt_targets_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, accepted)
        db.execute("""
            INSERT INTO document_reference_index_state (
                document_id, snapshot_hash, parser_version, link_count, built_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(document_id) DO UPDATE SET
                snapshot_hash = excluded.snapshot_hash,
                parser_version = excluded.parser_version,
                link_count = excluded.link_count,
                built_at = excluded.built_at
        """, (document_id, snap, REFERENCE_PARSER_VERSION, len(accepted), now))

    return {
        "document_id": document_id,
        "snapshot_hash": snap,
        "total_links": len(accepted),
        "rebuilt": True,
    }


def list_page_reference_links(db, document_id, start_offset, end_offset, *, force_rebuild=False):
    state = build_document_reference_links(db, document_id, force=force_rebuild)
    snap = state["snapshot_hash"]
    if not snap:
        return {"document_id": document_id, "snapshot_hash": "", "total_links": 0, "links": []}
    rows = db.execute("""
        SELECT ref_id, ref_kind, marker_text, source_start, source_end, source_quote_hash,
               target_start, target_end, target_label, preview_text, resolution_tier,
               alt_targets_json
        FROM document_reference_links
        WHERE document_id = ? AND snapshot_hash = ?
          AND source_start < ? AND source_end > ?
        ORDER BY source_start ASC, source_end ASC
    """, (document_id, snap, int(end_offset), int(start_offset))).fetchall()
    out_links = []
    for r in rows:
        item = dict(r)
        raw_alts = item.pop("alt_targets_json", "[]")
        try:
            item["alt_targets"] = json.loads(raw_alts or "[]")
        except Exception:
            item["alt_targets"] = []
        out_links.append(item)
    return {
        "document_id": document_id,
        "snapshot_hash": snap,
        "total_links": state["total_links"],
        "links": out_links,
    }


def reference_links_main():
    try:
        request = json.load(sys.stdin)
        command = request.get("command")
        with closing(open_library(Path(sys.argv[1]))) as db:
            if command == "list_page_references":
                data = list_page_reference_links(
                    db,
                    str(request.get("document_id") or ""),
                    int(request.get("start_offset") or 0),
                    int(request.get("end_offset") or 0),
                    force_rebuild=bool(request.get("force_rebuild", False)),
                )
            elif command == "rebuild_references":
                data = build_document_reference_links(
                    db,
                    str(request.get("document_id") or ""),
                    force=True,
                )
            else:
                raise ValueError("不支持的文内引用索引命令。")
        print(json.dumps({"status": "success", "data": data}, ensure_ascii=False))
    except Exception as error:
        print(json.dumps({"status": "failure", "error": str(error)}, ensure_ascii=False))


if __name__ == "__main__" and not globals().get("_SUBTEXT_DEFER_MAIN"):
    reference_links_main()
