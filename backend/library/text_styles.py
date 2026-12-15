"""EPUB / Markdown / TXT 正交排版语义派生引擎（CORE-01 / CORE-03 / INV-02）。

不修改 source_documents.normalized_text 与 text_hash，直接扫描已保存的 original_bytes 或
normalized_text（新旧已导入书籍通用），构建可随时清空重建的派生表：
  - document_style_index_state
  - document_style_blocks（块级语义：标题层级、知识/附注卡片框、引用/题记、诗词、落款、图题/图注、章末注释区、场景分隔、隐藏重复标题）
  - document_style_inlines（行内强调：加粗、斜体、楷体强调、下划线、删除线、上下标、行内框标、代码）

所有偏移均与 corpus.EpubBody 码点坐标严格 1:1 对齐，零字符增删。
"""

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
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from chapter_headings import iter_txt_chapter_headings
from corpus import (
    ATX_HEADING,
    EpubBody,
    MARKDOWN_FENCE,
    MAX_EPUB_TEXT_BYTES,
    MAX_FILE_BYTES,
    SETEXT_HEADING,
    CorpusError,
    epub_check_encryption,
    epub_member,
    epub_path,
    epub_xml,
    open_library,
)


TEXT_STYLES_PARSER_VERSION = 1
MAX_STYLE_BLOCKS_PER_DOC = 40_000
MAX_STYLE_INLINES_PER_DOC = 60_000
MAX_CSS_BYTES = 2 * 1024 * 1024

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_CSS_RULE_RE = re.compile(r"([^{}@]+?)\{([^{}]+)\}", re.S)
_FONT_SIZE_NUM_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*(em|rem|%|pt|px)$", re.I)
_LENGTH_NUM_RE = re.compile(r"^(-?[0-9]+(?:\.[0-9]+)?)\s*(em|rem|pt|px|%)?$", re.I)

_KAITI_FONT_RE = re.compile(r"(?:kaiti|stkai|mkai|wenkai|fangsong|stfangsong|楷体|仿宋|\bkt\b|\bfs\b|\bkai\b)", re.I)
_HEITI_FONT_RE = re.compile(r"(?:heiti|stheiti|pingfang|yahei|hiragino|gothic|sans-serif|黑体|雅黑|\bht\b|\bhei\b)", re.I)

_CALLOUT_CLASS_RE = re.compile(r"(?:^|[-_])(cankao|callout|aside|sidebar|infobox|tip|notice|card|note[-_]?box|box|panel|highlight[-_]?box|knowledge)(?:$|[-_0-9])", re.I)
_NOTES_CONTAINER_CLASS_RE = re.compile(r"(?:^|[-_])(notes[-_]?sec|footnotes?|endnotes?|notes[-_]?list|notes[-_]?wrap|chapter[-_]?notes)(?:$|[-_0-9])", re.I)
_NOTE_ITEM_CLASS_RE = re.compile(r"(?:^|[-_])(note[-_]?item|footnote|endnote|note[-_]?body|note[-_]?text)(?:$|[-_0-9])", re.I)
_NOTES_DIVIDER_CLASS_RE = re.compile(r"(?:^|[-_])(notes[-_]?divider|scene[-_]?break|section[-_]?break|divider|separator)(?:$|[-_0-9])", re.I)
_FIGURE_TITLE_CLASS_RE = re.compile(r"(?:^|[-_])(p[-_]?title|p[-_]?sm2|imgtitle|figtitle|figure[-_]?title|pic[-_]?title)(?:$|[-_0-9])", re.I)
_CAPTION_CLASS_RE = re.compile(r"(?:^|[-_])(caption|figcap|figcaption|p[-_]?sm1?|pic[-_]?text|illustration[-_]?text|img[-_]?desc|image[-_]?caption)(?:$|[-_0-9])", re.I)
_SIGNATURE_CLASS_RE = re.compile(r"(?:^|[-_])(signature|right|sign|author[-_]?sign|attribution|epigraph[-_]?source)(?:$|[-_0-9])", re.I)
_POETRY_CLASS_RE = re.compile(r"(?:^|[-_])(poem|poetry|verse|stanza|dedication|epigraph[-_]?center)(?:$|[-_0-9])", re.I)
_QUOTE_CLASS_RE = re.compile(r"(?:^|[-_])(quote|blockquote|epigraph|kindle[-_]cn[-_]ref|kindle[-_]cn[-_]kai[0-9]*|excerpt|citation)(?:$|[-_0-9])", re.I)
_HEADING_L1_CLASS_RE = re.compile(r"(?:^|[-_])(booktitle|book[-_]?title|part[-_]?title|toctitle|toc[-_]?title|volume[-_]?title)(?:$|[-_0-9])", re.I)
_HEADING_L2_CLASS_RE = re.compile(r"(?:^|[-_])(chapter[-_]?name|chapter[-_]?title|booksubtitle|book[-_]?subtitle)(?:$|[-_0-9])", re.I)
_META_CONTAINER_CLASS_RE = re.compile(r"(?:^|[-_])(copyright[-_]?page|toc[-_]?page|toc|colophon)(?:$|[-_0-9])", re.I)
_META_ITEM_CLASS_RE = re.compile(r"(?:^|[-_])(cp[-_]?item|cp[-_]?book|bookauthor|bookpub|toc1|toc2|toc[-_]?chapter[-_]?item|toc[-_]?part[-_]?item|toc[-_]?header|copyright[-_]?text)(?:$|[-_0-9])", re.I)
_TITLE_LIKE_CLASS_RE = re.compile(r"(?:^|[-_])(ht[0-9]*|title|head|heading|subhead|label)(?:$|[-_0-9])", re.I)
_TRANSPARENT_BG_RE = re.compile(r"^(?:none|transparent|inherit|initial|unset|#fff(?:fff)?|white|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))$", re.I)
_NO_BORDER_RE = re.compile(r"^(?:none|0|0px|0pt|0em|hidden|inherit|initial|unset)$", re.I)
_VOLUME_HEADING_RE = re.compile(r"^(?:第\s*[零〇一二三四五六七八九十百千万两0-9]+\s*[卷部篇册辑]|卷\s*[零〇一二三四五六七八九十百0-9]+)")
_MD_DIVIDER_RE = re.compile(r"^ {0,3}(?:(\*\s*){3,}|(-\s*){3,}|(_\s*){3,})$")


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def prepare_text_style_tables(db):
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS document_style_index_state (
            document_id TEXT PRIMARY KEY REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            parser_version INTEGER NOT NULL,
            block_count INTEGER NOT NULL DEFAULT 0,
            inline_count INTEGER NOT NULL DEFAULT 0,
            built_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS document_style_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
            end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
            kind TEXT NOT NULL,
            level INTEGER NOT NULL DEFAULT 0,
            align TEXT NOT NULL DEFAULT '',
            container_kind TEXT NOT NULL DEFAULT '',
            container_group INTEGER NOT NULL DEFAULT 0,
            scene_break_before INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_style_blocks_doc_range
        ON document_style_blocks (document_id, snapshot_hash, start_offset, end_offset);

        CREATE TABLE IF NOT EXISTS document_style_inlines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id TEXT NOT NULL REFERENCES source_documents(document_id) ON DELETE CASCADE,
            snapshot_hash TEXT NOT NULL,
            start_offset INTEGER NOT NULL CHECK (start_offset >= 0),
            end_offset INTEGER NOT NULL CHECK (end_offset > start_offset),
            styles TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_style_inlines_doc_range
        ON document_style_inlines (document_id, snapshot_hash, start_offset, end_offset);
    """)


def _parse_declarations(decl_text):
    props = {}
    for item in decl_text.split(";"):
        if ":" not in item:
            continue
        key, value = item.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if key and value:
            # 去掉 !important 标记便于后续判断
            if value.lower().endswith("!important"):
                value = value[:-10].strip()
            props[key] = value
    return props


def _strip_at_blocks(css_text):
    """去掉 @font-face / @page / @keyframes 等顶层 @ 块，保留常规规则与 @media 内部规则。"""
    cleaned = _CSS_COMMENT_RE.sub("", css_text)
    out = []
    i = 0
    n = len(cleaned)
    while i < n:
        ch = cleaned[i]
        if ch == "@":
            # 找到 ; 或 {
            j = i + 1
            while j < n and cleaned[j] not in "{;":
                j += 1
            header = cleaned[i:j].strip().lower()
            if j >= n:
                break
            if cleaned[j] == ";":
                i = j + 1
                continue
            # 找到配对的 }
            depth = 1
            k = j + 1
            while k < n and depth > 0:
                if cleaned[k] == "{":
                    depth += 1
                elif cleaned[k] == "}":
                    depth -= 1
                k += 1
            # @media 以外的 @font-face / @page 直接跳过
            if header.startswith("@media"):
                out.append(cleaned[j + 1:k - 1])
            i = k
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_css_rules(css_text):
    """将简单 CSS 选择器解析为 {selector: {prop: value}}，仅关注常见元素/类选择器。"""
    rules = {}
    body = _strip_at_blocks(css_text)
    for match in _CSS_RULE_RE.finditer(body):
        selectors_raw = match.group(1).strip()
        props = _parse_declarations(match.group(2))
        if not props:
            continue
        for sel in selectors_raw.split(","):
            sel = " ".join(sel.strip().split())
            if not sel or ":" in sel or "[" in sel:
                continue
            # 支持单个选择器或后代选择器末段（如 `.toc-page p.toc1` 取完整键，也仅限简单情况）
            tokens = sel.split()
            key = tokens[-1].lower()
            if len(tokens) == 1 and re.match(r"^[a-z0-9_-]*(?:\.[a-z0-9_-]+)?$", key):
                rules.setdefault(key, {}).update(props)
    return rules


def _resolve_element_css(tag, classes, inline_style, css_rules):
    merged = {}
    if tag in css_rules:
        merged.update(css_rules[tag])
    for cls in classes:
        cls_key = f".{cls.lower()}"
        if cls_key in css_rules:
            merged.update(css_rules[cls_key])
        tag_cls_key = f"{tag}.{cls.lower()}"
        if tag_cls_key in css_rules:
            merged.update(css_rules[tag_cls_key])
    if inline_style:
        merged.update(_parse_declarations(inline_style))
    return merged


def _parse_font_size_em(value):
    if not value:
        return None
    low = value.strip().lower()
    named = {"xx-small": 0.65, "x-small": 0.75, "small": 0.85, "medium": 1.0, "large": 1.2, "x-large": 1.4, "xx-large": 1.7}
    if low in named:
        return named[low]
    m = _FONT_SIZE_NUM_RE.match(low)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2).lower()
    if unit in ("em", "rem"):
        return num
    if unit == "%":
        return num / 100.0
    if unit == "pt":
        return num / 12.0
    if unit == "px":
        return num / 16.0
    return None


def _parse_length_em(value):
    if not value:
        return 0.0
    m = _LENGTH_NUM_RE.match(value.strip().lower())
    if not m:
        return 0.0
    num = float(m.group(1))
    unit = (m.group(2) or "px").lower()
    if unit in ("em", "rem"):
        return num
    if unit == "pt":
        return num / 12.0
    if unit == "px":
        return num / 16.0
    if unit == "%":
        return num / 10.0
    return 0.0


def _has_visible_background(props):
    for key in ("background-color", "background"):
        val = props.get(key, "").strip()
        if not val:
            continue
        if "url(" in val.lower():
            continue
        first = val.split()[0]
        if not _TRANSPARENT_BG_RE.match(val) and not _TRANSPARENT_BG_RE.match(first):
            return True
    return False


def _has_visible_border(props):
    # 明确声明 border-style: none 或 border: none 时直接排除
    for key in ("border", "border-left", "border-top", "border-bottom", "border-right"):
        val = props.get(key, "").strip().lower()
        if not val:
            continue
        tokens = val.split()
        if any(tok in ("none", "hidden") for tok in tokens):
            continue
        if any(tok in ("solid", "dashed", "dotted", "double", "groove", "ridge") for tok in tokens):
            return True
        if not _NO_BORDER_RE.match(val):
            return True
    bstyle = props.get("border-style", "").strip().lower()
    if bstyle and not all(tok in ("none", "hidden") for tok in bstyle.split()):
        bwidth = props.get("border-width", "1px").strip().lower()
        if not all(_NO_BORDER_RE.match(tok) for tok in bwidth.split()):
            return True
    return False


def _has_horizontal_quote_margins(props):
    left = _parse_length_em(props.get("margin-left", ""))
    right = _parse_length_em(props.get("margin-right", ""))
    margin = props.get("margin", "").strip()
    if margin and left == 0.0 and right == 0.0:
        parts = margin.split()
        if len(parts) == 2:
            left = right = _parse_length_em(parts[1])
        elif len(parts) == 3:
            left = right = _parse_length_em(parts[1])
        elif len(parts) == 4:
            right = _parse_length_em(parts[1])
            left = _parse_length_em(parts[3])
    return left >= 0.45 and right >= 0.45


def _is_bold_css(props):
    fw = props.get("font-weight", "").strip().lower()
    if fw in ("bold", "bolder"):
        return True
    try:
        return int(fw) >= 600
    except ValueError:
        return False


def _is_italic_css(props):
    fs = props.get("font-style", "").strip().lower()
    return fs in ("italic", "oblique")


def _is_kaiti_css(props):
    ff = props.get("font-family", "")
    return bool(ff and _KAITI_FONT_RE.search(ff))


def _is_heiti_css(props):
    ff = props.get("font-family", "")
    return bool(ff and _HEITI_FONT_RE.search(ff))


def _inline_flags_from_tag_and_css(tag, classes, props):
    flags = set()
    if tag in ("b", "strong") or _is_bold_css(props):
        flags.add("bold")
    if tag in ("i", "em", "cite") or _is_italic_css(props):
        flags.add("italic")
    if tag == "u":
        flags.add("underline")
    if tag in ("s", "del", "strike"):
        flags.add("strike")
    if tag == "sup":
        flags.add("sup")
    if tag == "sub":
        flags.add("sub")
    if tag in ("code", "kbd", "samp"):
        flags.add("code")
    td = props.get("text-decoration", "").lower() + " " + props.get("text-decoration-line", "").lower()
    if "underline" in td:
        flags.add("underline")
    if "line-through" in td:
        flags.add("strike")
    va = props.get("vertical-align", "").strip().lower()
    if va == "super":
        flags.add("sup")
    elif va == "sub":
        flags.add("sub")
    # 行内楷体/仿宋强调（例如《你当像鸟飞往你的山》里用于表示英文斜体重音的 kindle-cn-specialtext-kaiti）
    if tag in ("span", "font") and _is_kaiti_css(props):
        flags.add("kaiti")
    # 行内带边框标签（例如《明朝那些事儿》章标题前的 <span class="border">第一章</span>）
    if tag == "span" and props.get("display", "").strip().lower() == "inline-block" and _has_visible_border(props):
        flags.add("badge")
    for cls in classes:
        low = cls.lower()
        if low in ("underline", "kindle-cn-underline"):
            flags.add("underline")
        elif low in ("bold", "kindle-cn-bold"):
            flags.add("bold")
        elif low in ("italic", "kindle-cn-italic"):
            flags.add("italic")
        elif low in ("strike", "kindle-cn-strike"):
            flags.add("strike")
    return frozenset(flags)


def _match_any_class(classes, pattern):
    return any(pattern.search(cls) for cls in classes)


def _collect_container_info(tag, classes, attrs_dict, props, next_group_id):
    epub_type = (attrs_dict.get("epub:type") or attrs_dict.get("type") or "").lower()
    role = (attrs_dict.get("role") or "").lower()

    if tag == "blockquote":
        return "blockquote", next_group_id
    if "footnote" in epub_type or "endnote" in epub_type or "footnote" in role or "endnote" in role:
        return "notes", next_group_id
    if tag in ("div", "section", "aside"):
        if _match_any_class(classes, _NOTES_CONTAINER_CLASS_RE):
            return "notes", next_group_id
        if tag == "aside":
            return "callout", next_group_id
        if _match_any_class(classes, _CALLOUT_CLASS_RE):
            return "callout", next_group_id
        if not _match_any_class(classes, _META_CONTAINER_CLASS_RE) and (_has_visible_background(props) or _has_visible_border(props)):
            return "callout", next_group_id
    return "", 0


class _StyledEpubBody(HTMLParser):
    """严格复刻 corpus.EpubBody 的空白折叠与偏移计数，同时捕获块级与行内排版语义。"""

    headings = EpubBody.headings
    blocks = EpubBody.blocks
    skipped = EpubBody.skipped

    def __init__(self, css_rules, base_offset, group_counter):
        super().__init__(convert_charrefs=True)
        self.css_rules = css_rules
        self.base_offset = base_offset
        self.group_counter = group_counter  # [int] 可变单元素列表，全书递增分组号

        self.in_body = False
        self.skip_stack = []
        self.level = 0
        self.parts = []
        self.styled_parts = []  # list of (text_chunk, frozenset_flags)
        self.paragraphs = []
        self.text_offset = 0

        self.elem_stack = []  # list of dicts: tag, classes, props, container_kind, container_group, is_hidden, is_meta_ctx, inline_flags
        self.active_block = None  # 正在累积文字的块元素信息
        self.pending_scene_break = False
        self.saw_br_in_empty = False
        self.prev_was_image = False

        self.block_records = []   # list of dicts
        self.inline_records = []  # list of (start, end, styles_csv)

    def _next_group(self):
        self.group_counter[0] += 1
        return self.group_counter[0]

    def _current_inline_flags(self):
        acc = set()
        for frame in self.elem_stack:
            if frame["inline_flags"]:
                acc.update(frame["inline_flags"])
        return frozenset(acc)

    def _current_container(self):
        for frame in reversed(self.elem_stack):
            if frame["container_kind"]:
                return frame["container_kind"], frame["container_group"]
        return "", 0

    def _is_hidden_context(self):
        return any(frame["is_hidden"] for frame in self.elem_stack)

    def _is_meta_context(self):
        return any(frame["is_meta_ctx"] for frame in self.elem_stack)

    def _snapshot_block_context(self):
        container_kind, container_group = self._current_container()
        # 找到最近的一个块级/标题级框架
        leaf = None
        for frame in reversed(self.elem_stack):
            if frame["tag"] in self.headings or frame["tag"] in self.blocks:
                leaf = frame
                break
        return {
            "tag": leaf["tag"] if leaf else "p",
            "classes": leaf["classes"] if leaf else [],
            "props": leaf["props"] if leaf else {},
            "level": self.level,
            "container_kind": container_kind,
            "container_group": container_group,
            "is_hidden": self._is_hidden_context(),
            "is_meta_ctx": self._is_meta_context(),
            "prev_was_image": self.prev_was_image,
        }

    def _map_inline_spans(self, raw, collapsed, text, abs_para_start, block_kind):
        if not any(flags for _, flags in self.styled_parts):
            return
        # 构建 raw 字符级别 flags（长度与 raw 一致）
        char_flags = []
        for chunk, flags in self.styled_parts:
            if chunk:
                char_flags.extend([flags] * len(chunk))
        if len(char_flags) != len(raw):
            return

        # 按与 re.sub(r"[ \t]+", " ", raw) 完全一致的规则折叠空白并同步保留样式
        collapsed_flags = []
        i = 0
        n = len(raw)
        while i < n:
            if raw[i] in " \t":
                j = i + 1
                while j < n and raw[j] in " \t":
                    j += 1
                collapsed_flags.append(char_flags[i])
                i = j
            else:
                collapsed_flags.append(char_flags[i])
                i += 1

        leading = len(collapsed) - len(collapsed.lstrip(" \t\n\r\f"))
        final_flags = collapsed_flags[leading:leading + len(text)]
        if len(final_flags) != len(text):
            return

        # 归并连续相同样式区间
        spans = []
        cur_flags = None
        cur_start = 0
        for idx, fl in enumerate(final_flags):
            if fl != cur_flags:
                if cur_flags:
                    spans.append((cur_start, idx, cur_flags))
                cur_flags = fl
                cur_start = idx
        if cur_flags:
            spans.append((cur_start, len(final_flags), cur_flags))

        for local_start, local_end, fl in spans:
            if local_end <= local_start:
                continue
            # 去掉段落首尾空白的无效装饰，并过滤已被块级样式完整覆盖的整段重复样式
            piece = text[local_start:local_end]
            if not piece.strip():
                continue
            filtered = set(fl)
            covers_whole = (local_start == 0 and local_end == len(text))
            if covers_whole and block_kind in ("heading", "callout-title", "figure-title"):
                filtered.discard("bold")
            if covers_whole and block_kind in ("caption", "quote", "poetry", "signature", "body"):
                # 整段容器楷体由块级样式统一负责，行内 kaiti 保留用于正文局部重音
                filtered.discard("kaiti")
            if not filtered:
                continue
            styles_csv = ",".join(sorted(filtered))
            self.inline_records.append((abs_para_start + local_start, abs_para_start + local_end, styles_csv))

    def _classify_block(self, text, ctx, scene_break_before):
        tag = ctx["tag"]
        classes = ctx["classes"]
        props = ctx["props"]
        container_kind = ctx["container_kind"]
        container_group = ctx["container_group"]

        if ctx["is_hidden"]:
            return {
                "kind": "hidden",
                "level": 0,
                "align": "",
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 0,
            }

        align = props.get("text-align", "").strip().lower()
        if align not in ("center", "right"):
            align = ""
        font_em = _parse_font_size_em(props.get("font-size", ""))
        is_bold = _is_bold_css(props)
        is_heiti = _is_heiti_css(props)
        is_kaiti = _is_kaiti_css(props)
        has_bg_img = "url(" in props.get("background-image", "").lower()
        tlen = len(text)

        # 1. 章末注释项 / 注释区（注释区本身自带顶部分隔线，无需叠加场景分隔符）
        if container_kind == "notes" or _match_any_class(classes, _NOTE_ITEM_CLASS_RE):
            return {
                "kind": "note",
                "level": 0,
                "align": align,
                "container_kind": "notes",
                "container_group": container_group,
                "scene_break_before": 0,
            }

        # 2. 知识卡片 / 侧栏附注框（例如《明朝那些事儿》的 .cankao）
        if container_kind == "callout":
            is_first_in_group = not any(
                rec["container_group"] == container_group for rec in self.block_records[-6:]
            )
            if is_first_in_group and tlen <= 90 and (
                ctx["level"] > 0 or is_bold or is_heiti or align == "center" or _match_any_class(classes, _TITLE_LIKE_CLASS_RE)
            ):
                return {
                    "kind": "callout-title",
                    "level": 0,
                    "align": align,
                    "container_kind": "callout",
                    "container_group": container_group,
                    "scene_break_before": 1 if scene_break_before else 0,
                }
            return {
                "kind": "body",
                "level": 0,
                "align": align,
                "container_kind": "callout",
                "container_group": container_group,
                "scene_break_before": 1 if scene_break_before else 0,
            }

        # 3. 明确引用块（<blockquote>，例如《明朝那些事儿》章首题记）
        if container_kind == "blockquote":
            if (align == "right" or _match_any_class(classes, _SIGNATURE_CLASS_RE)) and tlen <= 80:
                return {
                    "kind": "signature",
                    "level": 0,
                    "align": "right",
                    "container_kind": "blockquote",
                    "container_group": container_group,
                    "scene_break_before": 0,
                }
            return {
                "kind": "quote",
                "level": 0,
                "align": align,
                "container_kind": "blockquote",
                "container_group": container_group,
                "scene_break_before": 1 if scene_break_before else 0,
            }

        # 4. 显式标题标签 h1..h6
        if ctx["level"] > 0:
            lvl = min(4, max(1, ctx["level"]))
            return {
                "kind": "heading",
                "level": lvl,
                "align": align,
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 0,
            }

        # 5. CSS / 类名声明的标题段落（如 part-title / booktitle / 两京十五日的 .s8）
        if tlen <= 100:
            if _match_any_class(classes, _HEADING_L1_CLASS_RE):
                return {
                    "kind": "heading",
                    "level": 1,
                    "align": align or "center",
                    "container_kind": "",
                    "container_group": 0,
                    "scene_break_before": 0,
                }
            if _match_any_class(classes, _HEADING_L2_CLASS_RE):
                return {
                    "kind": "heading",
                    "level": 2,
                    "align": align,
                    "container_kind": "",
                    "container_group": 0,
                    "scene_break_before": 0,
                }
            if font_em is not None and font_em >= 1.25 and not _match_any_class(classes, _META_ITEM_CLASS_RE):
                lvl = 2 if font_em >= 1.35 else 3
                return {
                    "kind": "heading",
                    "level": lvl,
                    "align": align,
                    "container_kind": "",
                    "container_group": 0,
                    "scene_break_before": 0,
                }

        # 6. 插图标题（如《明朝那些事儿》的 .p_title / .p_sm2）
        if tlen <= 80 and (_match_any_class(classes, _FIGURE_TITLE_CLASS_RE) or (has_bg_img and align == "center")):
            return {
                "kind": "figure-title",
                "level": 0,
                "align": align or "center",
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 1 if scene_break_before else 0,
            }

        # 7. 图注 / 图文说明（<figcaption> / .p_sm1 / .p_sm / 紧接插图后的短居中说明）
        if tag == "figcaption" or _match_any_class(classes, _CAPTION_CLASS_RE):
            return {
                "kind": "caption",
                "level": 0,
                "align": align,
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 0,
            }
        if ctx["prev_was_image"] and tlen <= 90 and (align == "center" or is_kaiti):
            return {
                "kind": "caption",
                "level": 0,
                "align": align or "center",
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 0,
            }

        # 8. 版权页 / 书内目录页弱化信息
        if ctx["is_meta_ctx"] or _match_any_class(classes, _META_ITEM_CLASS_RE):
            return {
                "kind": "meta",
                "level": 0,
                "align": align,
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 0,
            }

        # 9. 右对齐落款 / 署名（如 ——题记 / ——弗吉尼亚·伍尔夫 / .kt）
        if (align == "right" or _match_any_class(classes, _SIGNATURE_CLASS_RE)) and tlen <= 80:
            return {
                "kind": "signature",
                "level": 0,
                "align": "right",
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 0,
            }

        # 10. 独立引文 / 卷首引语 / 缩进史料（如 kindle-cn-ref / kindle-cn-kai / 两京十五日 .s11）
        if _match_any_class(classes, _QUOTE_CLASS_RE) or (
            _has_horizontal_quote_margins(props) and (font_em is not None and font_em <= 0.95 or is_kaiti)
        ):
            return {
                "kind": "quote",
                "level": 0,
                "align": align,
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 1 if scene_break_before else 0,
            }

        # 11. 居中诗词 / 献词 / 短题记（如 .noindent1 / .kindle-cn-poem-center / 两京十五日 .s12）
        if (align == "center" or _match_any_class(classes, _POETRY_CLASS_RE)) and tlen <= 120:
            return {
                "kind": "poetry",
                "level": 0,
                "align": "center",
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 1 if scene_break_before else 0,
            }

        # 12. 普通正文段落：仅当段前有显式场景分隔线/空行时记录
        if scene_break_before:
            return {
                "kind": "body",
                "level": 0,
                "align": "",
                "container_kind": "",
                "container_group": 0,
                "scene_break_before": 1,
            }

        return None

    def flush(self):
        raw = "".join(self.parts)
        collapsed = re.sub(r"[ \t]+", " ", raw)
        text = collapsed.strip(" \t\n\r\f")
        if text:
            ctx = self.active_block or self._snapshot_block_context()
            abs_start = self.base_offset + self.text_offset
            prev_rec = self.block_records[-1] if self.block_records else None
            prev_is_structural = bool(
                prev_rec
                and prev_rec["end_offset"] + 2 == abs_start
                and (
                    prev_rec["kind"] in ("heading", "hidden", "figure-title", "caption", "signature")
                    or prev_rec["container_kind"] in ("callout", "blockquote", "notes")
                )
            )
            scene_break = self.pending_scene_break and len(self.paragraphs) > 0 and not prev_is_structural
            abs_end = abs_start + len(text)
            rec = self._classify_block(text, ctx, scene_break)
            block_kind = rec["kind"] if rec else "body"
            if rec is not None:
                rec["start_offset"] = abs_start
                rec["end_offset"] = abs_end
                self.block_records.append(rec)
            self._map_inline_spans(raw, collapsed, text, abs_start, block_kind)
            self.paragraphs.append(text)
            self.text_offset += len(text) + 2
            self.pending_scene_break = False
            self.prev_was_image = False
        elif self.saw_br_in_empty and len(self.paragraphs) > 0:
            self.pending_scene_break = True

        self.parts.clear()
        self.styled_parts.clear()
        self.active_block = None
        self.saw_br_in_empty = False

    def handle_starttag(self, tag, attrs):
        tag = tag.rsplit(":", 1)[-1].lower()
        if tag == "body":
            self.in_body = True
        if not self.in_body:
            return
        if tag in self.skipped:
            self.skip_stack.append(tag)
        if self.skip_stack:
            return

        if tag == "hr":
            self.flush()
            if len(self.paragraphs) > 0:
                self.pending_scene_break = True
            return

        if tag in self.headings or tag in self.blocks:
            self.flush()
            self.level = self.headings.get(tag, 0)

        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        classes = [c for c in attrs_dict.get("class", "").split() if c]
        inline_style = attrs_dict.get("style", "")
        props = _resolve_element_css(tag, classes, inline_style, self.css_rules)

        if tag == "img":
            self.prev_was_image = True
            return

        if tag == "br":
            self.parts.append("\n")
            self.styled_parts.append(("\n", frozenset()))
            self.saw_br_in_empty = True
            return

        if _match_any_class(classes, _NOTES_DIVIDER_CLASS_RE) and len(self.paragraphs) > 0:
            self.pending_scene_break = True

        # 避免重复创建同类型嵌套容器
        cur_ck, _ = self._current_container()
        ck, cg = "", 0
        if not cur_ck:
            probe_ck, _ = _collect_container_info(tag, classes, attrs_dict, props, 0)
            if probe_ck:
                ck = probe_ck
                cg = self._next_group()

        is_hidden = props.get("display", "").strip().lower() == "none"
        is_meta_ctx = _match_any_class(classes, _META_CONTAINER_CLASS_RE)
        inline_flags = _inline_flags_from_tag_and_css(tag, classes, props)

        self.elem_stack.append({
            "tag": tag,
            "classes": classes,
            "props": props,
            "container_kind": ck,
            "container_group": cg,
            "is_hidden": is_hidden,
            "is_meta_ctx": is_meta_ctx,
            "inline_flags": inline_flags,
        })

    def handle_endtag(self, tag):
        tag = tag.rsplit(":", 1)[-1].lower()
        if self.skip_stack:
            if tag == self.skip_stack[-1]:
                self.skip_stack.pop()
            return
        if self.in_body and (tag in self.headings or tag in self.blocks or tag == "body"):
            self.flush()
            self.level = 0
        # 弹出匹配的标签栈帧（容错不闭合 HTML）
        for idx in range(len(self.elem_stack) - 1, -1, -1):
            if self.elem_stack[idx]["tag"] == tag:
                del self.elem_stack[idx:]
                break
        if tag == "body":
            self.in_body = False

    def handle_data(self, data):
        if self.in_body and not self.skip_stack:
            text = re.sub(r"[ \t\n\r\f]+", " ", data)
            if text and self.active_block is None and text.strip():
                self.active_block = self._snapshot_block_context()
            self.parts.append(text)
            self.styled_parts.append((text, self._current_inline_flags()))


def _extract_epub_styles(raw, expected_text):
    blocks = []
    inlines = []
    try:
        with ZipFile(BytesIO(raw)) as archive:
            names = archive.namelist()
            if len(names) > 8_000 or len(set(names)) != len(names):
                return [], []
            if epub_member(archive, "mimetype", 32) != b"application/epub+zip":
                return [], []
            epub_check_encryption(archive, names)
            container = epub_xml(archive, "META-INF/container.xml")
            rootfile = container.find("./{*}rootfiles/{*}rootfile")
            package_path = epub_path("", rootfile.attrib["full-path"])
            package = epub_xml(archive, package_path)
            manifest = {item.attrib["id"]: item for item in package.findall("./{*}manifest/{*}item")}
            spine = package.find("./{*}spine")

            # 1. 收集并解析包内 CSS 样式表
            css_rules = {}
            for item in manifest.values():
                href = item.get("href", "")
                mtype = (item.get("media-type") or "").lower()
                if mtype == "text/css" or href.lower().endswith(".css"):
                    try:
                        css_path = epub_path(posixpath.dirname(package_path), href)
                        css_bytes = epub_member(archive, css_path, MAX_CSS_BYTES)
                        css_text = css_bytes.decode("utf-8-sig", errors="ignore")
                        css_rules.update(parse_css_rules(css_text))
                    except (CorpusError, KeyError, BadZipFile, CompressionError, ValueError):
                        continue

            # 2. 按与 corpus.parse_epub 严格一致的 spine 顺序提取段落与样式
            offset = 0
            bytes_left = MAX_EPUB_TEXT_BYTES
            group_counter = [0]
            all_paragraphs = []

            for reference in spine.findall("./{*}itemref"):
                item = manifest[reference.attrib["idref"]]
                if item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
                    if item.get("media-type", "").startswith("image/") or reference.get("linear") == "no":
                        continue
                    return [], []
                path = epub_path(posixpath.dirname(package_path), item.attrib["href"])
                chapter_bytes = epub_member(archive, path, min(MAX_FILE_BYTES, bytes_left))
                bytes_left -= len(chapter_bytes)
                encoding = "utf-16" if chapter_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"

                body = _StyledEpubBody(css_rules, offset, group_counter)
                body.feed(chapter_bytes.decode(encoding))
                body.close()
                body.flush()

                all_paragraphs.extend(body.paragraphs)
                blocks.extend(body.block_records)
                inlines.extend(body.inline_records)
                offset += body.text_offset

            # 3. 核验提取结果与不可变原文快照严格一致（CORE-01 / INV-02）
            rebuilt_text = "\n\n".join(all_paragraphs)
            if rebuilt_text != expected_text:
                return [], []

            # 4. 合并未包裹容器但连续出现的 note / quote / poetry 组（可选：把连续无容器的 note 归组）
            _group_adjacent_notes(blocks, group_counter)
            return blocks[:MAX_STYLE_BLOCKS_PER_DOC], inlines[:MAX_STYLE_INLINES_PER_DOC]
    except (CorpusError, UnicodeDecodeError, BadZipFile, CompressionError, ET.ParseError, KeyError, AttributeError, ValueError, RuntimeError):
        return [], []


def _group_adjacent_notes(blocks, group_counter):
    """将连续的独立 note 段落归入同一个 notes 容器组，便于统一渲染分隔线与底框。"""
    prev_end = -10
    cur_group = 0
    for rec in blocks:
        if rec["kind"] == "note" and rec["container_group"] == 0:
            if rec["start_offset"] - prev_end <= 4 and cur_group > 0:
                rec["container_group"] = cur_group
            else:
                group_counter[0] += 1
                cur_group = group_counter[0]
                rec["container_group"] = cur_group
            prev_end = rec["end_offset"]
        else:
            cur_group = 0
            prev_end = -10


def _extract_markdown_styles(text):
    blocks = []
    offset = 0
    fence = None
    fence_group = 0
    quote_group = 0
    group_counter = 0
    previous = None
    pending_scene_break = False

    lines = text.split("\n")
    for line in lines:
        start = offset
        end = start + len(line)
        offset = end + 1
        stripped = line.strip()

        marker = MARKDOWN_FENCE.match(line)
        if fence:
            if stripped:
                blocks.append({
                    "start_offset": start, "end_offset": end,
                    "kind": "code", "level": 0, "align": "",
                    "container_kind": "codeblock", "container_group": fence_group,
                    "scene_break_before": 0,
                })
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
                fence_group = 0
            previous = None
            quote_group = 0
            continue

        if marker:
            fence = marker[1]
            group_counter += 1
            fence_group = group_counter
            blocks.append({
                "start_offset": start, "end_offset": end,
                "kind": "code", "level": 0, "align": "",
                "container_kind": "codeblock", "container_group": fence_group,
                "scene_break_before": 1 if pending_scene_break else 0,
            })
            pending_scene_break = False
            previous = None
            quote_group = 0
            continue

        if _MD_DIVIDER_RE.match(line):
            pending_scene_break = True
            previous = None
            quote_group = 0
            continue

        atx = ATX_HEADING.match(line)
        if atx:
            level = min(4, len(atx[1]))
            blocks.append({
                "start_offset": start, "end_offset": end,
                "kind": "heading", "level": level, "align": "",
                "container_kind": "", "container_group": 0,
                "scene_break_before": 0,
            })
            pending_scene_break = False
            previous = None
            quote_group = 0
            continue

        setext = SETEXT_HEADING.match(line)
        if setext and previous is not None:
            level = 1 if setext[1].startswith("=") else 2
            blocks.append({
                "start_offset": previous[0], "end_offset": previous[1],
                "kind": "heading", "level": level, "align": "",
                "container_kind": "", "container_group": 0,
                "scene_break_before": 0,
            })
            pending_scene_break = False
            previous = None
            quote_group = 0
            continue

        if line.lstrip().startswith(">"):
            if quote_group == 0:
                group_counter += 1
                quote_group = group_counter
            blocks.append({
                "start_offset": start, "end_offset": end,
                "kind": "quote", "level": 0, "align": "",
                "container_kind": "blockquote", "container_group": quote_group,
                "scene_break_before": 1 if pending_scene_break else 0,
            })
            pending_scene_break = False
            previous = None
            continue

        quote_group = 0
        if stripped:
            if pending_scene_break:
                blocks.append({
                    "start_offset": start, "end_offset": end,
                    "kind": "body", "level": 0, "align": "",
                    "container_kind": "", "container_group": 0,
                    "scene_break_before": 1,
                })
                pending_scene_break = False
            if not line.startswith(("    ", "\t")) and len(stripped) <= 120:
                previous = (start, end)
            else:
                previous = None
        else:
            previous = None

        if len(blocks) >= MAX_STYLE_BLOCKS_PER_DOC:
            break

    return blocks[:MAX_STYLE_BLOCKS_PER_DOC], []


def _extract_txt_styles(text):
    blocks = []
    seen = set()
    for start, title, _level in iter_txt_chapter_headings(text):
        line_end = text.find("\n", start)
        if line_end == -1:
            line_end = len(text)
        if line_end <= start or start in seen:
            continue
        seen.add(start)
        lvl = 1 if _VOLUME_HEADING_RE.match(title) else 2
        blocks.append({
            "start_offset": start,
            "end_offset": line_end,
            "kind": "heading",
            "level": lvl,
            "align": "",
            "container_kind": "",
            "container_group": 0,
            "scene_break_before": 0,
        })
        if len(blocks) >= MAX_STYLE_BLOCKS_PER_DOC:
            break
    return blocks, []


def build_document_text_styles(db, document_id, *, force=False):
    prepare_text_style_tables(db)
    row = db.execute(
        "SELECT document_id, filename, original_bytes, normalized_text, text_hash FROM source_documents WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if row is None:
        raise CorpusError("找不到对应的作品快照。")

    snap = row["text_hash"]
    state = db.execute(
        "SELECT snapshot_hash, parser_version, block_count, inline_count FROM document_style_index_state WHERE document_id = ?",
        (document_id,),
    ).fetchone()
    if not force and state is not None and state["snapshot_hash"] == snap and state["parser_version"] == TEXT_STYLES_PARSER_VERSION:
        return {
            "document_id": document_id,
            "snapshot_hash": snap,
            "block_count": state["block_count"],
            "inline_count": state["inline_count"],
            "rebuilt": False,
        }

    suffix = Path(row["filename"]).suffix.lower()
    text = row["normalized_text"]
    text_len = len(text)

    if suffix == ".epub":
        blocks, inlines = _extract_epub_styles(bytes(row["original_bytes"]), text)
    elif suffix in (".md", ".markdown"):
        blocks, inlines = _extract_markdown_styles(text)
    else:
        blocks, inlines = _extract_txt_styles(text)

    # 统一过滤越界区间，严格保证 0 <= start < end <= text_len
    valid_blocks = [
        b for b in blocks
        if 0 <= b["start_offset"] < b["end_offset"] <= text_len
    ]
    valid_inlines = [
        (s, e, st) for s, e, st in inlines
        if 0 <= s < e <= text_len and st
    ]

    built_at = _now_iso()
    with db:
        db.execute("DELETE FROM document_style_blocks WHERE document_id = ?", (document_id,))
        db.execute("DELETE FROM document_style_inlines WHERE document_id = ?", (document_id,))
        if valid_blocks:
            db.executemany(
                """
                INSERT INTO document_style_blocks (
                    document_id, snapshot_hash, start_offset, end_offset,
                    kind, level, align, container_kind, container_group, scene_break_before
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        document_id, snap, b["start_offset"], b["end_offset"],
                        b["kind"], b["level"], b["align"], b["container_kind"],
                        b["container_group"], b["scene_break_before"],
                    )
                    for b in valid_blocks
                ],
            )
        if valid_inlines:
            db.executemany(
                """
                INSERT INTO document_style_inlines (
                    document_id, snapshot_hash, start_offset, end_offset, styles
                ) VALUES (?, ?, ?, ?, ?)
                """,
                [(document_id, snap, s, e, st) for s, e, st in valid_inlines],
            )
        db.execute(
            """
            INSERT INTO document_style_index_state (
                document_id, snapshot_hash, parser_version, block_count, inline_count, built_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(document_id) DO UPDATE SET
                snapshot_hash = excluded.snapshot_hash,
                parser_version = excluded.parser_version,
                block_count = excluded.block_count,
                inline_count = excluded.inline_count,
                built_at = excluded.built_at
            """,
            (document_id, snap, TEXT_STYLES_PARSER_VERSION, len(valid_blocks), len(valid_inlines), built_at),
        )

    return {
        "document_id": document_id,
        "snapshot_hash": snap,
        "block_count": len(valid_blocks),
        "inline_count": len(valid_inlines),
        "rebuilt": True,
    }


def list_page_text_styles(db, document_id, start_offset, end_offset, *, force_rebuild=False):
    state = build_document_text_styles(db, document_id, force=force_rebuild)
    snap = state["snapshot_hash"]
    blocks = [
        dict(row)
        for row in db.execute(
            """
            SELECT start_offset, end_offset, kind, level, align,
                   container_kind, container_group, scene_break_before
            FROM document_style_blocks
            WHERE document_id = ? AND snapshot_hash = ?
              AND end_offset > ? AND start_offset < ?
            ORDER BY start_offset ASC
            """,
            (document_id, snap, start_offset, end_offset),
        ).fetchall()
    ]
    inlines = [
        dict(row)
        for row in db.execute(
            """
            SELECT start_offset, end_offset, styles
            FROM document_style_inlines
            WHERE document_id = ? AND snapshot_hash = ?
              AND end_offset > ? AND start_offset < ?
            ORDER BY start_offset ASC
            """,
            (document_id, snap, start_offset, end_offset),
        ).fetchall()
    ]
    return {
        "document_id": document_id,
        "snapshot_hash": snap,
        "blocks": blocks,
        "inlines": inlines,
    }


def text_styles_main():
    if len(sys.argv) < 2:
        print(json.dumps({"status": "failure", "error": "缺少书库数据库路径。"}, ensure_ascii=False))
        return
    try:
        request = json.load(sys.stdin)
        command = request.get("command")
        with closing(open_library(Path(sys.argv[1]))) as db:
            if command == "list_page_styles":
                data = list_page_text_styles(
                    db,
                    request["document_id"],
                    int(request["start_offset"]),
                    int(request["end_offset"]),
                    force_rebuild=bool(request.get("force_rebuild")),
                )
            elif command == "build_styles":
                data = build_document_text_styles(
                    db,
                    request["document_id"],
                    force=bool(request.get("force")),
                )
            else:
                raise CorpusError("未知的排版样式命令。")
        print(json.dumps({"status": "success", "data": data}, ensure_ascii=False))
    except (CorpusError, ValueError, KeyError, sqlite3.Error) as error:
        print(json.dumps({"status": "failure", "error": str(error)}, ensure_ascii=False))


if __name__ == "__main__":
    text_styles_main()
