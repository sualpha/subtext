"""本机原文快照与精确搜索，通过标准输入输出接收单次 IPC 请求。"""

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
from itertools import islice
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from xml.parsers import expat  # 用于识别书内目录的文档类型声明，不加载声明引用的文件。
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from book_spine import ensure_book_spine
from chapter_headings import has_custom_chapter_catalog, iter_txt_chapter_headings

from book_profiler import (
    PROFILE_GENRE_LABELS,
    PROFILE_SHORT_LABELS,
    compute_book_profile,
    resolve_graph_mode,
    set_book_genre,
)


MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TEXT_IMPORT_BYTES = 256 * 1024 * 1024
MAX_EPUB_BYTES = 256 * 1024 * 1024
MAX_COMPANION_IMPORT_BYTES = 256 * 1024 * 1024
MAX_EPUB_TEXT_BYTES = 128 * 1024 * 1024
MAX_EPUB_META_BYTES = 8 * 1024 * 1024
MAX_CHAPTERS = 2_000
IMPORT_PREVIEW_LENGTH = 900
IMPORT_PREVIEW_CHAPTERS = 16
PAGE_LENGTH = 6_000
SEARCH_LIMIT = 50
SUMMARY_FIELDS = "document_id, title, filename, encoding, char_count, imported_at"
FORMATS = {".txt": "txt", ".md": "markdown", ".markdown": "markdown", ".epub": "epub"}
ATX_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*)$")
SETEXT_HEADING = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
MARKDOWN_FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")


class CorpusError(Exception):
    """可以直接显示给用户的错误。"""


def plain_chapters(text, *, markdown):
    if not markdown:
        return list(islice(iter_txt_chapter_headings(text), MAX_CHAPTERS + 1))
    chapters = []
    offset = 0
    previous = None
    fence = None
    for line in text.split("\n"):
        start = offset
        offset += len(line) + 1
        title = line.strip()
        marker = MARKDOWN_FENCE.match(line)
        atx = ATX_HEADING.match(line)
        setext = SETEXT_HEADING.match(line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif atx:
            heading = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", atx[2]).strip()
            if heading:
                chapters.append((start, heading[:120], len(atx[1])))
        elif setext:
            if previous:
                chapters.append((*previous, 1 if setext[1].startswith("=") else 2))
        elif title and not line.startswith(("    ", "\t")) and len(title) <= 120:
            previous = (start, title)
            continue
        previous = None
        if len(chapters) > MAX_CHAPTERS:
            break
    return chapters


class EpubMetadataTree(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise CorpusError("无法读取包含 DTD 的 EPUB 容器元数据。")


class EpubBody(HTMLParser):
    headings = {f"h{level}": level for level in range(1, 7)}
    blocks = {"address", "article", "aside", "blockquote", "div", "dl", "dt", "dd",
              "figcaption", "footer", "header", "li", "main", "p", "pre", "section", "td", "th", "tr"}
    skipped = {"iframe", "noscript", "object", "script", "style", "svg", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_body = False
        self.skip_stack = []
        self.level = 0
        self.parts = []
        self.paragraphs = []
        self.text_offset = 0  # 原文码点计数独立于 HTMLParser 的源码列号。
        self.anchors = {}  # 保存 HTML 片段标识到原文位置的对应。
        self.pending_ids = []  # 空锚点随下一段能实际显示的文字定位。
        self.raw_length = 0  # 记录当前段落折叠空白前的码点数。

    def flush(self):
        raw = "".join(self.parts)  # 保留原有段落拼接方式。
        collapsed = re.sub(r"[ \t]+", " ", raw)  # 沿用既有空白规范化规则。
        text = collapsed.strip(" \t\n\r\f")  # 原文字符与旧版本保持一致。
        if text:
            leading = len(collapsed) - len(collapsed.lstrip(" \t\n\r\f"))  # 段首被去掉的空白码点数。
            runs = iter(re.finditer(r"[ \t]+", raw))  # 单次遍历空白串，避免为每个锚点重扫正文。
            run = next(runs, None) if self.pending_ids else None  # 没有锚点时无需计算映射。
            removed = 0  # 当前锚点之前被折叠掉的字符数。
            for key, position in self.pending_ids:  # 锚点按 HTML 出现顺序记录。
                while run is not None and run.end() <= position:  # 累加锚点前完整的不间断空白串。
                    removed += run.end() - run.start() - 1  # 连续空白保留一个空格。
                    run = next(runs, None)  # 顺序处理下一串空白。
                inside = max(0, position - run.start()) if run is not None else 0  # 锚点在空白串内时定位到该空格。
                local = min(len(text), max(0, position - removed - inside - leading))  # 映射为段落原文码点。
                self.anchors.setdefault(key, self.text_offset + (0 if self.level else local))  # 标题内的锚点落在整行标题开头，正文内仍按字符定位。
            self.pending_ids.clear()  # 已定位的 ID 不再参与后续段落。
            self.paragraphs.append((text, self.level))
            self.text_offset += len(text) + 2  # 与最终段间两个换行的拼接完全一致。
        else:  # 无正文的空节点可以为随后的段落提供定位。
            self.pending_ids = [(key, 0) for key, _ in self.pending_ids]  # 下一段从零开始累计偏移。
        self.parts.clear()
        self.raw_length = 0  # 重置下一段的原始码点计数。

    def handle_starttag(self, tag, attrs):
        tag = tag.rsplit(":", 1)[-1]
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
            self.level = self.headings.get(tag, 0)
        for key, value in attrs:  # 支持 XHTML ID 和旧式 HTML 具名锚点。
            if value and (key in {"id", "xml:id"} or (tag == "a" and key == "name")):  # 只读取可作为片段目标的属性。
                self.pending_ids.append((value, self.raw_length))  # 暂存空白折叠前的原文位置。
        if tag == "br":
            self.parts.append("\n")
            self.raw_length += 1  # 段内换行占一个码点。

    def handle_endtag(self, tag):
        tag = tag.rsplit(":", 1)[-1]
        if self.skip_stack:
            if tag == self.skip_stack[-1]:
                self.skip_stack.pop()
            return
        if self.in_body and (tag in self.headings or tag in self.blocks or tag == "body"):
            self.flush()
            self.level = 0
        if tag == "body":
            self.in_body = False

    def handle_data(self, data):
        if self.in_body and not self.skip_stack:
            text = re.sub(r"[ \t\n\r\f]+", " ", data)  # 继续使用原有文本投影规则。
            self.parts.append(text)  # 记录将被拼接的原文片段。
            self.raw_length += len(text)  # 推进 HTML 锚点位置计数。


def epub_member(archive, name, limit):
    info = archive.getinfo(name)
    if info.file_size > limit:
        raise CorpusError("EPUB 解压后的正文或元数据超过导入上限。")
    with archive.open(info) as member:
        data = member.read(limit + 1)
    if len(data) > limit:
        raise CorpusError("EPUB 解压后的正文或元数据超过导入上限。")
    return data


def epub_xml(archive, name):
    return ET.fromstring(
        epub_member(archive, name, MAX_EPUB_META_BYTES),
        parser=ET.XMLParser(target=EpubMetadataTree()),
    )


def epub_toc_xml(archive, name):  # 兼容 EPUB 导航文件的标准 DOCTYPE，同时拒绝文档内的实体定义。
    data = epub_member(archive, name, MAX_EPUB_META_BYTES)  # 和其他书内元数据使用同一大小上限。
    validator = expat.ParserCreate()  # 默认不会载入外部 DTD 或发出网络请求。

    def check_doctype(_name, _system, _public, has_internal_subset):  # 检查声明结构，无需识别具体 DTD 地址。
        if has_internal_subset:  # 内部子集可包含实体定义，目录提取不需要它。
            raise CorpusError("EPUB 目录包含内部 DTD，无法安全解析。")  # 由正文标题目录提供回退。

    validator.StartDoctypeDeclHandler = check_doctype  # 在解析任何内部声明前终止。
    validator.Parse(data, True)  # 先验证文档结构与 DOCTYPE，再提取目录内容。
    return ET.fromstring(data)  # ElementTree 只读取当前文档字节。


def epub_path(directory, href):
    uri = urlsplit(href)
    path = unquote(uri.path)
    if uri.scheme or uri.netloc or uri.query or not path or path.startswith("/") or "\\" in path or "\0" in path:
        raise CorpusError("EPUB 正文须位于书籍文件内部。")
    member = posixpath.normpath(posixpath.join(directory, path))
    if member in {".", ".."} or member.startswith("../"):
        raise CorpusError("EPUB 包含无效的正文路径。")
    return member


def epub_check_encryption(archive, names):
    if any(info.flag_bits & 1 for info in archive.infolist()):
        raise CorpusError("目前只支持没有 DRM 的 EPUB。")
    if "META-INF/encryption.xml" not in names:
        return
    entries = epub_xml(archive, "META-INF/encryption.xml").findall(".//{*}EncryptedData")
    font_obfuscation = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}
    for entry in entries:
        method = entry.find("{*}EncryptionMethod")
        if method is None or method.get("Algorithm") not in font_obfuscation:
            raise CorpusError("目前只支持没有 DRM 的 EPUB。")
    if not entries:
        raise CorpusError("无法识别 EPUB 的加密信息。")


def epub_toc_items(root, *, ncx):  # 按书内目录树顺序展开标题、链接和层级。
    if ncx:  # EPUB 2 目录位于 NCX 的 navMap。
        toc = root.find("./{*}navMap")  # 跳过页码列表等其他导航结构。
        item_tag = "{*}navPoint"  # 每个导航点可以包含下一级导航点。
    else:  # EPUB 3 只读取标记为 toc 的导航列表。
        toc = next((node.find("./{*}ol") for node in root.iterfind(".//{*}nav")  # 保留出版方指定的导航入口。
                    if "toc" in node.get("{http://www.idpf.org/2007/ops}type", "").split()
                    or node.get("role") == "doc-toc"), None)  # 兼容语义化目录角色。
        item_tag = "{*}li"  # 层级由列表嵌套决定。
    if toc is None:  # 目录文件可能只提供地标或其他导航。
        return []  # 由调用方尝试下一种来源。
    pending = [(node, 1) for node in reversed(toc.findall(item_tag))]  # 用栈按原顺序遍历，避免嵌套递归。
    items = []  # 临时记录可定位条目及无链接分组。
    while pending and len(items) <= MAX_CHAPTERS:  # 保留一个额外条目用于提示目录截断。
        node, level = pending.pop()  # 取出下一个目录节点。
        if ncx:  # NCX 的标题和目标分别定义。
            label = node.find("./{*}navLabel/{*}text")  # 定位目录标题原文。
            content = node.find("./{*}content")  # 定位正文目标链接。
            href = content.get("src") if content is not None else None  # 允许只起分组作用的父节点。
            children = node.findall(item_tag)  # 取下一级导航点。
        else:  # EPUB 3 用 a 或 span 表示目录标签。
            label = next((el for el in node if el.tag.rsplit("}", 1)[-1] in {"a", "span"}), None)  # 限定为本级标签。
            href = label.get("href") if label is not None else None  # 无链接的 span 由子项提供导航位置。
            children = node.findall("./{*}ol/{*}li")  # 只取直属子层。
        title = " ".join("".join(label.itertext()).split()) if label is not None else ""  # 合并格式标签内的标题文字。
        if title:  # 排除无文字的目录占位。
            items.append((title, href, level))  # 保留原书标签与层级。
        pending.extend((child, level + 1) for child in reversed(children))  # 保持深度优先的书内目录顺序。
    return items  # 这一阶段不访问任何链接目标。


def epub_navigation(archive, package_path, manifest, spine, members):  # 将书内目录映射到已提取的原文坐标。
    nav = next((item for item in manifest.values() if "nav" in item.get("properties", "").split()), None)  # EPUB 3 优先用 nav 文档。
    ncx = manifest.get(spine.get("toc"))  # EPUB 2 优先用 spine 声明的 NCX。
    if ncx is None:  # 兼容 manifest 声明 NCX 但缺少 spine toc 属性的旧书。
        ncx = next((item for item in manifest.values() if item.get("media-type") == "application/x-dtbncx+xml"), None)  # 查找书内 NCX 资源。
    for item, is_ncx in ((nav, False), (ncx, True)):  # 优先使用第一个能解析出正文坐标的目录。
        if item is None:  # 该版本未声明此类型的目录。
            continue  # 尝试另一个目录来源。
        try:  # 可选目录损坏时仍保留正文可读。
            toc_path = epub_path(posixpath.dirname(package_path), item.attrib["href"])  # 只允许读取压缩包内的文件。
            entries = epub_toc_items(epub_toc_xml(archive, toc_path), ncx=is_ncx)  # 支持目录声明，同时验证 XML 大小及内容。
        except (CorpusError, KeyError, ValueError, ET.ParseError, expat.ExpatError, BadZipFile, CompressionError, NotImplementedError, RuntimeError):  # 目录不可读时回退。
            continue  # 不影响 spine 正文提取结果。
        navigation, sections, heading_ends = [], {}, {}  # 保留目录树，同时维持单一的正文区间起点。
        for title, href, level in reversed(entries):  # 先解析子项，允许无链接的父项继承子项位置。
            member = None  # 缺少有效链接时只能作为结构标签。
            fragment = ""  # 无片段的链接默认跳转到所指文件。
            if href:  # 只解析书内目录明确声明的链接。
                try:  # 跳过外部链接、损坏 URL 及包外路径。
                    url = urlsplit(href)  # 单独解析文件路径与锚点。
                    path = epub_path(posixpath.dirname(toc_path), href) if url.path else toc_path  # 支持同文件 #id 链接。
                    if not (url.scheme or url.netloc or url.query):  # 目录链接不会发出任何网络请求。
                        member = members.get(path)  # 只定位到已提取的 spine 文件。
                        fragment = unquote(url.fragment)  # 片段 ID 使用实际字符查找。
                except (CorpusError, ValueError):  # 无法安全解释该目标。
                    pass  # 有可定位子项时仍保留本级标签。
            start = None  # 没有有效目标的条目不参与正文切分。
            if member is not None:  # 防止引用未进入原文的文件。
                file_start, anchors, headings, ends = member  # 取目标文件在原文中的映射。
                start = anchors.get(fragment) if fragment else headings.get(title, file_start)  # 无片段时优先匹配同文件中的同名标题。
                if start is not None and (start not in sections or level > sections[start][2]):  # 同一位置优先选择更具体的正文条目。
                    sections[start] = (start, title, level)  # 供按原文顺序读取章节的引擎使用。
                    heading_ends[start] = ends.get(start, start)  # 无独立原文标题时在范围开头插卡。
            if start is None and navigation and navigation[-1][2] > level:  # 分组标签跳转到它的首个可定位子项。
                start = navigation[-1][0]  # 保留父级标签但不额外切分正文。
            if start is not None:  # 只展示可追溯到正文的条目。
                navigation.append((start, title, level))  # 允许父子目录项指向同一处原文。
        if sections:  # 至少一个原书条目可定位才采用该目录。
            return sorted(sections.values()), {"entries": navigation[::-1], "heading_ends": heading_ends}  # 同时返回原文顺序与目录树顺序。
    return None  # 无可用书内目录时由调用方保留标题识别。


def parse_epub(raw):
    try:
        with ZipFile(BytesIO(raw)) as archive:
            names = archive.namelist()
            if len(names) > 8_000 or len(set(names)) != len(names):
                raise CorpusError("EPUB 包含过多文件或重复的内部路径。")
            if epub_member(archive, "mimetype", 32) != b"application/epub+zip":
                raise CorpusError("所选文件缺少有效的 EPUB 类型标记。")
            epub_check_encryption(archive, names)
            container = epub_xml(archive, "META-INF/container.xml")
            rootfile = container.find("./{*}rootfiles/{*}rootfile")
            package_path = epub_path("", rootfile.attrib["full-path"])
            package = epub_xml(archive, package_path)
            title = (package.findtext("./{*}metadata/{*}title") or "").strip()
            manifest = {item.attrib["id"]: item for item in package.findall("./{*}manifest/{*}item")}
            chapters, paragraphs = [], []
            spine = package.find("./{*}spine")  # 阅读顺序也声明 EPUB 2 的目录入口。
            members = {}  # 每个正文文件的坐标范围、片段与标题索引。
            offset = 0
            bytes_left = MAX_EPUB_TEXT_BYTES
            for number, reference in enumerate(spine.findall("./{*}itemref"), start=1):  # 继续沿用原有 spine 顺序拼接正文。
                item = manifest[reference.attrib["idref"]]
                if item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
                    if item.get("media-type", "").startswith("image/") or reference.get("linear") == "no":
                        continue
                    raise CorpusError("EPUB 的阅读顺序包含本版本无法读取的正文格式。")
                path = epub_path(posixpath.dirname(package_path), item.attrib["href"])
                chapter_bytes = epub_member(archive, path, min(MAX_FILE_BYTES, bytes_left))
                bytes_left -= len(chapter_bytes)
                encoding = "utf-16" if chapter_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
                body = EpubBody()
                body.feed(chapter_bytes.decode(encoding))
                body.close()
                body.flush()
                file_start = offset  # 保存本文件第一个原文码点。
                headings, ends = {}, {}  # 提供同名标题定位和标题范围。
                for index, (paragraph, level) in enumerate(body.paragraphs):
                    if level:  # 只有真实的 XHTML 标题才占用卡片之前的标题范围。
                        headings.setdefault(" ".join(paragraph.split()), offset)  # 同文件同名标题默认定位到首次出现处。
                        ends[offset] = offset + len(paragraph)  # 记录完整标题的结束坐标。
                    if len(chapters) <= MAX_CHAPTERS and (level or index == 0):
                        label = paragraph[:120] if level else f"正文分段 {number}"
                        chapters.append((offset, label, level or 1))
                    paragraphs.append(paragraph)
                    offset += len(paragraph) + 2
                if body.paragraphs:  # 空文件没有可定位的原文范围。
                    anchors = {key: file_start + local for key, local in body.anchors.items() if file_start + local < offset - 2}  # 文件末尾空锚点不跨到下一文件。
                    members.setdefault(path, (file_start, anchors, headings, ends))  # 重复引用同一文件时定位到首次出现。
            native = epub_navigation(archive, package_path, manifest, spine, members)  # 有可用内置目录时按内置目录切分。
            if native is not None:  # 书内导航能映射到已提取的正文。
                chapters, navigation = native  # 保留目录层级和原文坐标。
            else:  # 目录缺失或没有可定位条目时回退。
                navigation = None  # 使用原有正文标题目录。
            return title, "\n\n".join(paragraphs), chapters, navigation  # 目录提取不改变快照正文。
    except UnicodeDecodeError as error:
        raise CorpusError("EPUB 正文的编码无法读取。") from error
    except (BadZipFile, CompressionError, ET.ParseError, KeyError, AttributeError, ValueError,
            NotImplementedError, RuntimeError) as error:
        raise CorpusError("EPUB 文件损坏，或缺少可读取的书籍目录与正文。") from error


def open_library(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA busy_timeout = 30000")
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS source_documents (
                    document_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    encoding TEXT NOT NULL,
                    original_bytes BLOB NOT NULL,
                    original_hash TEXT NOT NULL,
                    normalized_text TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    normalization_version INTEGER NOT NULL,
                    char_count INTEGER NOT NULL,
                    imported_at TEXT NOT NULL,
                    UNIQUE (filename, original_hash)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS document_chapters (
                    document_id TEXT NOT NULL REFERENCES source_documents(document_id),
                    start_offset INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    level INTEGER NOT NULL,
                    PRIMARY KEY (document_id, start_offset)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS document_catalog_overrides (
                    document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id) ON DELETE CASCADE
                )
            """)
            # 单独保存 EPUB 目录树，允许多个目录标签指向同一原文位置。
            db.execute("""
                CREATE TABLE IF NOT EXISTS epub_navigation (
                    document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id) ON DELETE CASCADE,
                    navigation_json TEXT NOT NULL
                )
            """)
    except sqlite3.Error:
        db.close()
        raise
    return db


def _attach_genre_fields(db, base_dict, *, allow_write=True):
    """为书籍摘要附加持久化的书籍类型标识（导入或下载完成后即固化，preview 阶段保持严格只读）。"""
    if compute_book_profile is None or db is None:
        return base_dict
    doc_id = base_dict.get("document_id")
    if not doc_id:
        return base_dict
    try:
        if allow_write:
            prof = compute_book_profile(db, doc_id)
            if prof is not None:
                return {
                    **base_dict,
                    "primary_genre": prof["primary_genre"],
                    "primary_genre_label": prof["primary_genre_label"],
                    "short_genre_label": prof["short_genre_label"],
                    "graph_mode": prof["graph_mode"],
                    "graph_tab_label": prof["graph_tab_label"],
                }
        else:
            has_tbl = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'book_profiles'"
            ).fetchone()
            if has_tbl:
                row = db.execute("""
                    SELECT p.primary_genre, p.char_count
                    FROM book_profiles p
                    JOIN source_documents d ON d.document_id = p.document_id AND d.text_hash = p.snapshot_hash
                    WHERE p.document_id = ?
                """, (doc_id,)).fetchone()
                if row is not None:
                    p_genre = row["primary_genre"]
                    c_cnt = int(row["char_count"])
                    l_tier = "short" if c_cnt <= 35_000 else ("medium" if c_cnt <= 180_000 else "long")
                    g_mode, g_label, _ = resolve_graph_mode(l_tier, p_genre)
                    return {
                        **base_dict,
                        "primary_genre": p_genre,
                        "primary_genre_label": PROFILE_GENRE_LABELS.get(p_genre, p_genre),
                        "short_genre_label": PROFILE_SHORT_LABELS.get(p_genre, "文学"),
                        "graph_mode": g_mode,
                        "graph_tab_label": g_label,
                    }
    except Exception:
        pass
    return base_dict


def document_summary(row, db=None, *, allow_write=True):
    base = {**dict(row), "format": FORMATS[Path(row["filename"]).suffix.lower()]}
    return _attach_genre_fields(db, base, allow_write=allow_write)


def read_import_file(path, *, companion_upload=False):
    document_format = FORMATS.get(path.suffix.lower())
    if not document_format or not path.is_file():
        raise CorpusError("请选择 TXT、EPUB 或 Markdown 文件。")
    if companion_upload:
        limit = MAX_COMPANION_IMPORT_BYTES
    else:
        limit = MAX_EPUB_BYTES if document_format == "epub" else MAX_TEXT_IMPORT_BYTES
    try:
        if path.stat().st_size > limit:
            raise CorpusError(f"所选格式的文件大小上限为 {limit // (1024 * 1024)} MiB。")
        with path.open("rb") as source:
            raw = source.read(limit + 1)
    except OSError as error:
        raise CorpusError("无法读取所选文件，请检查文件访问权限。") from error
    if len(raw) > limit:
        raise CorpusError(f"所选格式的文件大小上限为 {limit // (1024 * 1024)} MiB。")
    return raw, document_format


def parse_import_file(path, raw, document_format):
    title = path.stem
    navigation = None  # 只有 EPUB 会返回书内导航数据。
    if document_format == "epub":
        epub_title, text, chapters, navigation = parse_epub(raw)  # 目录树与正文范围同时来自原书。
        title = epub_title or title
    else:
        try:
            text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError as error:
            raise CorpusError("无法按 UTF-8 解码，请将文件另存为 UTF-8 后重试。") from error
        chapters = plain_chapters(text, markdown=document_format == "markdown")
    if "\0" in text or not text.strip():
        raise CorpusError("文件没有可读正文，或包含无效字符。")
    return title, text, chapters, navigation  # TXT 和 Markdown 保留原有标题索引。


def find_imported_file(db, filename, original_hash):
    return db.execute(f"""
        SELECT {SUMMARY_FIELDS} FROM source_documents WHERE filename = ? AND original_hash = ?
    """, (filename, original_hash)).fetchone()


def preview_import(db, path, *, companion_upload=False):
    raw, document_format = read_import_file(path, companion_upload=companion_upload)
    original_hash = sha256(raw)
    existing = find_imported_file(db, path.name, original_hash)
    if existing is not None:
        page = read_page(db, existing["document_id"], 0, include_catalog=True)
        title, char_count = existing["title"], existing["char_count"]
        text, catalog = page["text"], page["catalog"]
        disposition = "duplicate"
    else:
        title, text, chapters, navigation = parse_import_file(path, raw, document_format)  # 预览同一套内置目录。
        char_count, catalog = len(text), catalog_from_chapters(chapters, navigation)  # 不在预览中落库派生目录。
        same_name = db.execute("SELECT 1 FROM source_documents WHERE filename = ? LIMIT 1", (path.name,)).fetchone()
        disposition = "same_filename" if same_name else "new"
    return {
        "title": title, "filename": path.name, "format": document_format, "size_bytes": len(raw),
        "encoding": "UTF-8", "has_utf8_bom": document_format != "epub" and raw.startswith(b"\xef\xbb\xbf"),
        "char_count": char_count, "text": text[:IMPORT_PREVIEW_LENGTH], "disposition": disposition,
        "catalog": {
            "chapters": catalog["chapters"][:IMPORT_PREVIEW_CHAPTERS],
            **({"navigation": catalog["navigation"][:IMPORT_PREVIEW_CHAPTERS]} if "navigation" in catalog else {}),  # 限制内置目录预览条目数。
            "truncated": catalog["truncated"] or len(catalog.get("navigation", catalog["chapters"])) > IMPORT_PREVIEW_CHAPTERS,  # 以实际预览目录口径提示截断。
        },
        "existing": document_summary(existing, db, allow_write=False) if existing is not None else None,
        "original_hash": original_hash,
    }


def import_document(db, path, expected_hash=None, *, companion_upload=False):
    raw, document_format = read_import_file(path, companion_upload=companion_upload)
    original_hash = sha256(raw)
    if expected_hash is not None and original_hash != expected_hash:
        raise CorpusError("文件在预览后已变化，请重新选择文件。")
    existing = find_imported_file(db, path.name, original_hash)
    if existing is not None:
        return {"document": document_summary(existing, db, allow_write=True), "reused": True}

    title, text, chapters, navigation = parse_import_file(path, raw, document_format)  # 导入时解析相同的书内目录。

    document_id = uuid4().hex
    with db:
        inserted = db.execute("""
            INSERT INTO source_documents (
                document_id, title, filename, encoding, original_bytes, original_hash,
                normalized_text, text_hash, normalization_version, char_count, imported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (filename, original_hash) DO NOTHING
        """, (
            document_id, title, path.name, "UTF-8", raw, original_hash, text,
            sha256(text.encode("utf-8")), 1, len(text), datetime.now(timezone.utc).isoformat(),
        ))
        if inserted.rowcount:
            db.executemany(
                """INSERT INTO document_chapters (document_id, start_offset, title, level)
                   VALUES (?, ?, ?, ?)""",
                ((document_id, *chapter) for chapter in chapters),
            )
            if navigation is not None:  # 与新快照目录同时保存导航树。
                save_epub_navigation(db, document_id, navigation)  # 写入派生数据，不改动原文字节。
        document = find_imported_file(db, path.name, original_hash)
    ensure_book_spine(db, document["document_id"])
    return {"document": document_summary(document, db, allow_write=True), "reused": inserted.rowcount == 0}


def sha256(contents):
    return hashlib.sha256(contents).hexdigest()


def list_documents(db):
    rows = db.execute(f"""
        SELECT {SUMMARY_FIELDS} FROM source_documents
        ORDER BY imported_at DESC, document_id
    """).fetchall()
    return [document_summary(row, db, allow_write=True) for row in rows]


def update_document_genre(db, document_id, primary_genre):
    row = db.execute(
        f"SELECT {SUMMARY_FIELDS} FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if row is None:
        raise CorpusError("找不到对应的作品快照。")
    if set_book_genre is None:
        raise CorpusError("当前环境未加载书籍类型分类器。")
    try:
        set_book_genre(db, document_id, primary_genre)
    except ValueError as error:
        raise CorpusError(str(error)) from error
    return document_summary(row, db, allow_write=True)


def read_catalog_entries(db, document_id, filename, full_text=None):  # 阅读与导读共用同一套目录来源。
    # 按快照的目录主键范围顺序读取。
    chapters = db.execute("""
        SELECT start_offset, title, level FROM document_chapters
        WHERE document_id = ? ORDER BY start_offset
    """, (document_id,)).fetchall()  # 绑定当前作品快照标识。
    if not chapters and FORMATS[Path(filename).suffix.lower()] == "txt" and not has_custom_chapter_catalog(db, document_id):
        # 早期 TXT 快照没有目录索引，可直接从原有正文重建。
        if full_text is None:  # 阅读页按需读取正文，导读复用已经加载的快照。
            full_text = db.execute(  # 通过快照主键读取正文。
                "SELECT normalized_text FROM source_documents WHERE document_id = ?", (document_id,),
            ).fetchone()["normalized_text"]  # 取出当前快照的原文。
        chapters = plain_chapters(full_text, markdown=False)  # 使用原有 TXT 分章规则。
    return chapters  # 保留全部已索引条目，供调用方确定下一个边界。


def read_epub_navigation(db, document_id):  # 读取某个快照保存的内置目录，兼容旧库。
    if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'epub_navigation'").fetchone() is None:  # 旧版书库没有该派生表。
        return None  # 此时按原有目录读取。
    row = db.execute("SELECT navigation_json FROM epub_navigation WHERE document_id = ?", (document_id,)).fetchone()  # 使用快照主键定位单行。
    return json.loads(row[0]) if row else None  # 自定义或回退目录不带内置导航。


def save_epub_navigation(db, document_id, navigation):  # 在调用方事务内同步内置导航数据。
    if navigation is None:  # 重建为自定义目录或没有可用内置目录。
        db.execute("DELETE FROM epub_navigation WHERE document_id = ?", (document_id,))  # 只替换当前快照的派生导航。
    else:  # 导入或恢复书内目录时保存导航和标题坐标。
        db.execute(
            "INSERT OR REPLACE INTO epub_navigation (document_id, navigation_json) VALUES (?, ?)",
            (document_id, json.dumps(navigation, ensure_ascii=False)),  # 正文及其哈希保持不变。
        )  # 与正文分章索引一起提交。


def make_catalog(db, document_id, filename):  # 构建阅读页使用的目录。
    chapters = read_catalog_entries(db, document_id, filename)  # 原文范围继续使用去重且有序的起点。
    navigation = read_epub_navigation(db, document_id) if Path(filename).suffix.lower() == ".epub" else None  # EPUB 阅读页显示完整目录树。
    return catalog_from_chapters(chapters, navigation)  # 沿用阅读页展示上限。


def catalog_from_chapters(chapters, navigation=None):  # 保持现有章节范围，并在有书内目录时附加显示顺序。
    catalog = {  # 章回范围供阅读、研究和人物图谱定位。
        "chapters": [dict(zip(("start_offset", "title", "level"), chapter))
                     for chapter in chapters[:MAX_CHAPTERS]],
        "truncated": len(chapters) > MAX_CHAPTERS,
    }
    if navigation is not None:  # 内置目录可有无链接父项和同位置的多个标题。
        entries = navigation["entries"]  # 展示原书的目录项顺序及缩进。
        catalog["navigation"] = [dict(zip(("start_offset", "title", "level"), entry)) for entry in entries[:MAX_CHAPTERS]]  # 使用现有目录项格式。
        catalog["truncated"] |= len(entries) > MAX_CHAPTERS  # 内置树超限时也显示截断提示。
    return catalog  # 无内置目录时沿用既有输出字段。


def read_page(db, document_id, start_offset, include_catalog=False):
    if type(start_offset) is not int or start_offset < 0:
        raise CorpusError("无法打开该正文位置。")
    row = db.execute("""
        SELECT filename, char_count, substr(normalized_text, ?, ?) AS text
        FROM source_documents WHERE document_id = ?
    """, (start_offset + 1, PAGE_LENGTH, document_id)).fetchone()
    if row is None:
        raise CorpusError("找不到对应的原文快照。")
    if start_offset >= row["char_count"]:
        raise CorpusError("无法打开该正文位置。")
    end_offset = start_offset + len(row["text"])
    page = {
        "start_offset": start_offset,
        "end_offset": end_offset,
        "previous_offset": max(0, start_offset - PAGE_LENGTH) if start_offset else None,
        "next_offset": end_offset if end_offset < row["char_count"] else None,
        "text": row["text"],
    }
    if include_catalog:
        ensure_book_spine(db, document_id)
        page["catalog"] = make_catalog(db, document_id, row["filename"])
    return page


def search_text(db, document_id, query):
    if not 1 <= len(query) <= 128 or not query.strip():
        raise CorpusError("请输入 1 至 128 个字符的搜索内容。")
    row = db.execute(
        "SELECT normalized_text FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if row is None:
        raise CorpusError("找不到对应的原文快照。")

    text = row["normalized_text"]
    matches = []
    start = text.find(query)
    while start != -1:
        if len(matches) == SEARCH_LIMIT:
            return {"matches": matches, "truncated": True}
        end = start + len(query)
        matches.append({
            "start_offset": start,
            "end_offset": end,
            "before": text[max(0, start - 19):start].rsplit("\n", 1)[-1],
            "match": text[start:end],
            "after": text[end:end + 34].split("\n", 1)[0],
        })
        start = text.find(query, start + 1)
    return {"matches": matches, "truncated": False}


def rebuild_catalog(db, document_id, pattern=None):
    row = db.execute(
        "SELECT filename, normalized_text FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if row is None:
        raise CorpusError("找不到对应的原文快照。")
    text = row["normalized_text"]
    fmt = FORMATS[Path(row["filename"]).suffix.lower()]  # 重建规则取决于原始文件格式。
    navigation = None  # 使用自定义规则时移除旧的内置导航投影。
    custom_pattern = pattern is not None and bool(str(pattern).strip())
    if custom_pattern:
        raw_pattern = str(pattern).strip()
        if len(raw_pattern) > 120:
            raise CorpusError("自定义分章表达式长度不能超过 120 个字符。")
        try:
            compiled = re.compile(raw_pattern)
        except re.error as error:
            raise CorpusError("自定义分章正则表达式语法无效，请检查后重试。") from error
        chapters = []
        offset = 0
        for line in text.split("\n"):
            start = offset
            offset += len(line) + 1
            title = line.strip()
            if title and len(title) <= 120 and compiled.search(title):
                chapters.append((start, title, 1))
            if len(chapters) > MAX_CHAPTERS:
                break
    elif fmt == "epub":  # 空正则时从已保存的原始 EPUB 恢复书内目录。
        raw = db.execute("SELECT original_bytes FROM source_documents WHERE document_id = ?", (document_id,)).fetchone()[0]  # 仅按主键读取此版本的文件字节。
        _, rebuilt_text, chapters, navigation = parse_epub(raw)  # 复用新导入时的目录选择规则。
        if rebuilt_text != text:  # 仅当两次文本投影完全一致时才更新派生坐标。
            raise CorpusError("原始 EPUB 与已保存的原文快照不一致，已保留当前目录。")  # 保留旧的正文、目录和已有引用。
    else:  # 继续按 TXT 章回或 Markdown 标题重建。
        chapters = plain_chapters(text, markdown=(fmt == "markdown"))
    with db:
        db.execute("DELETE FROM document_chapters WHERE document_id = ?", (document_id,))
        db.executemany(
            "INSERT INTO document_chapters (document_id, start_offset, title, level) VALUES (?, ?, ?, ?)",
            ((document_id, *chapter) for chapter in chapters),
        )
        if custom_pattern:
            db.execute("INSERT OR IGNORE INTO document_catalog_overrides VALUES (?)", (document_id,))
        else:
            db.execute("DELETE FROM document_catalog_overrides WHERE document_id = ?", (document_id,))
        if fmt == "epub":  # 在单次事务内同步展示目录和依赖的正文范围。
            save_epub_navigation(db, document_id, navigation)  # 支持在书内目录和自定义目录之间切换。
    return catalog_from_chapters(chapters, navigation)  # 阅读页立即采用新目录。


def delete_document(db, document_id):
    exists = db.execute("SELECT 1 FROM source_documents WHERE document_id = ?", (document_id,)).fetchone()
    if exists is None:
        raise CorpusError("找不到要移除的原文快照。")
    existing_tables = {
        row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    dependent_tables = (
        "document_chapters",
        "reading_positions",
        "reading_bookmarks",
        "reading_annotations",
        "book_guide_settings",
        "chapter_guides",
        "document_reference_links",
        "document_reference_index_state",
        "document_media_anchors",
        "document_media_index_state",
        "document_style_blocks",
        "document_style_inlines",
        "document_style_index_state",
        "document_covers",
        "book_lookup_settings",
        "quick_lookup_cache",
        "research_turns",
        "research_sessions",
        "knowledge_evidence_links",
        "knowledge_identity_revisions",
        "knowledge_relationships",
        "knowledge_events",
        "knowledge_identity_links",
        "knowledge_rule_flags",
        "knowledge_state_ledger",
        "knowledge_assertions",
        "knowledge_assessments",
        "knowledge_entities",
        "book_spines",
        "knowledge_scan_ranges",
        "knowledge_graph_blueprints",
        "knowledge_chapter_signals",
        "topic_maps",
        "knowledge_builds",
        "stylistics_computations",
        "wiki_card_snapshots",
        "llm_wiki_links",
        "llm_wiki_page_revisions",
        "llm_wiki_pages",
        "book_profiles",
        "research_topic_items",
        "research_topics",
        "study_group_works",
        "external_reference_links",
        "semantic_chunks",
        "semantic_indices",
    )
    with db:
        if "semantic_chunks_fts" in existing_tables and "semantic_chunks" in existing_tables:
            sem_cols = {r[1] for r in db.execute("PRAGMA table_info(semantic_chunks)").fetchall()}
            if "chunk_seq" in sem_cols:
                db.execute(
                    "DELETE FROM semantic_chunks_fts WHERE rowid IN (SELECT chunk_seq FROM semantic_chunks WHERE document_id = ?)",
                    (document_id,),
                )
        for table in dependent_tables:
            if table in existing_tables:
                db.execute(f"DELETE FROM {table} WHERE document_id = ?", (document_id,))
        if "edition_alignments" in existing_tables:
            db.execute(
                "DELETE FROM edition_alignments WHERE left_document_id = ? OR right_document_id = ?",
                (document_id, document_id),
            )
        if "book_subscriptions" in existing_tables:
            db.execute(
                "UPDATE book_subscriptions SET document_id = NULL WHERE document_id = ?",
                (document_id,),
            )
        db.execute("DELETE FROM source_documents WHERE document_id = ?", (document_id,))
    return {"deleted": True, "document_id": document_id}


def dispatch(db, request):
    command = request["command"]
    if command == "list":
        return list_documents(db)
    if command == "import":
        return import_document(db, Path(request["path"]))
    if command == "preview_import":
        return preview_import(db, Path(request["path"]), companion_upload=request.get("companion_upload") is True)
    if command == "confirm_import":
        original_hash = request["original_hash"]
        if not isinstance(original_hash, str) or len(original_hash) != 64:
            raise CorpusError("无法校验导入预览，请重新选择文件。")
        return import_document(
            db, Path(request["path"]), expected_hash=original_hash,
            companion_upload=request.get("companion_upload") is True,
        )
    if command == "read":
        return read_page(db, request["document_id"], request["start_offset"], request.get("include_catalog", False))
    if command == "search":
        return search_text(db, request["document_id"], request["query"])
    if command == "rebuild_catalog":
        return rebuild_catalog(db, request["document_id"], request.get("pattern"))
    if command == "set_genre":
        return update_document_genre(db, request["document_id"], request["primary_genre"])
    if command == "delete":
        return delete_document(db, request["document_id"])
    raise CorpusError("不支持的本地书库操作。")


def corpus_main():
    try:
        request = json.loads(sys.stdin.buffer.read())
        with closing(open_library(Path(sys.argv[1]))) as db:
            result = {"status": "success", "data": dispatch(db, request)}
    except CorpusError as error:
        result = {"status": "failure", "error": str(error)}
    except (OSError, sqlite3.Error):
        result = {"status": "failure", "error": "无法访问本地书库，请检查磁盘空间和权限后重试。"}
    except (KeyError, TypeError, ValueError, OverflowError):
        result = {"status": "failure", "error": "本地书库请求格式无效。"}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    corpus_main()
