"""书源规则解析引擎与受控 HTTP 抓取层（DOM/CSS/XPath/JSONPath/正则/@js: 沙箱与 Legado 校验）。"""

import hashlib
import html as html_lib
import ipaddress  # 校验 AI 修复所用的公网地址。
import json
import os
import re
import shutil
import socket  # 校验 AI 修复所用域名的解析结果。
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path


MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_PAGE_BYTES = 4 * 1024 * 1024
MAX_TOC_PAGES = 120
MAX_CHAPTER_PAGES = 20
MAX_IMPORT_SOURCES = 100
DEFAULT_REQUEST_INTERVAL = 2.0
MAX_AUTO_RETRY_WAIT = 120
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
SKIP_TEXT_TAGS = {"script", "style", "noscript", "iframe", "template"}

SUPPORTED_RULE_FIELDS = {
    "ruleSearch": ("bookList", "name", "bookUrl", "author", "intro", "lastChapter"),
    "ruleBookInfo": ("name", "author", "intro", "tocUrl", "status"),
    "ruleToc": ("chapterList", "chapterName", "chapterUrl", "nextTocUrl", "isVolume"),
    "ruleContent": ("content", "nextContentUrl", "title"),
}


class BookSourceError(Exception):
    """可直接向用户展示的书源与订阅错误。"""

    def __init__(self, message, code="error", *, retry_after=None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


def _retry_after_seconds(value):
    if not value:
        return None
    try:
        if re.fullmatch(r"[0-9]+", value.strip()):
            return float(value)
        return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


class DownloadRequestPacer:
    """One request interval shared by all chapter threads, including retries and pagination."""

    def __init__(self, interval, stop_event):
        self.interval = interval
        self.stop_event = stop_event
        self.next_start = 0.0
        self.lock = threading.Lock()
        self.batch_stopped = threading.Event()

    def wait(self, deadline):
        while not (self.batch_stopped.is_set() or (self.stop_event and self.stop_event.is_set())):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            self.batch_stopped.wait(min(remaining, 0.1))
        return False

    def before_request(self):
        with self.lock:
            if not self.wait(self.next_start):
                raise BookSourceError("本批下载已停止。", "batch_stopped")
            self.next_start = time.monotonic() + self.interval


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_str(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def web_url(value, base=""):
    if not isinstance(value, str) or not value.strip():
        raise BookSourceError("书源地址不能为空。", "invalid")
    url = urllib.parse.urljoin(base, value.strip())
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise BookSourceError("书源地址必须是有效的 HTTP(S) 链接且不得内嵌凭据。", "invalid")
    return url


def normalize_title(value):
    cleaned = re.sub(r"\[(?:免费|VIP)\]|[📝🔒🏮〖〗]", "", str(value or ""), flags=re.I)
    return re.sub(r"[\s\W_]+", "", cleaned).casefold()


# ---------------------------------------------------------------------------
# Lightweight Pure-Python HTML DOM & CSS / XPath / JSONPath Selector Engine
# ---------------------------------------------------------------------------

class DomNode:
    __slots__ = ("tag", "attrs", "children", "parent", "text_parts")

    def __init__(self, tag, attrs=None, parent=None):
        self.tag = tag.lower() if tag else "#document"
        self.attrs = dict(attrs) if attrs else {}
        self.children = []
        self.parent = parent
        self.text_parts = []

    def append_child(self, child):
        child.parent = self
        self.children.append(child)

    def element_children(self):
        return [c for c in self.children if isinstance(c, DomNode)]

    def iter_descendants(self):
        stack = list(reversed(self.children))
        while stack:
            item = stack.pop()
            if isinstance(item, DomNode):
                yield item
                for child in reversed(item.children):
                    if isinstance(child, DomNode):
                        stack.append(child)

    def get_text(self, sep=" ", strip=True):
        out = []

        def walk(node):
            if isinstance(node, str):
                out.append(node)
                return
            if node.tag in SKIP_TEXT_TAGS:
                return
            if node.tag == "br":
                out.append("\n")
                return
            block = node.tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"}
            if block and out and not out[-1].endswith("\n"):
                out.append("\n")
            for child in node.children:
                walk(child)
            if block and out and not out[-1].endswith("\n"):
                out.append("\n")

        walk(self)
        raw = "".join(out)
        if sep == "\n":
            lines = [line.strip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
            lines = [line for line in lines if line]
            return "\n".join(lines)
        text = re.sub(r"\s+", " ", raw)
        return text.strip() if strip else text

    def inner_html(self):
        parts = []

        def serialize(node):
            if isinstance(node, str):
                parts.append(html_lib.escape(node))
                return
            if node.tag in SKIP_TEXT_TAGS:
                return
            attr_str = "".join(
                f' {k}="{html_lib.escape(str(v), quote=True)}"' for k, v in node.attrs.items()
            )
            if node.tag in VOID_TAGS:
                parts.append(f"<{node.tag}{attr_str}/>")
                return
            parts.append(f"<{node.tag}{attr_str}>")
            for child in node.children:
                serialize(child)
            parts.append(f"</{node.tag}>")

        for child in self.children:
            serialize(child)
        return "".join(parts)


class _DomBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = DomNode("#document")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        tag_l = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = DomNode(tag_l, attr_map, parent=self.stack[-1])
        self.stack[-1].append_child(node)
        if tag_l not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        tag_l = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = DomNode(tag_l, attr_map, parent=self.stack[-1])
        self.stack[-1].append_child(node)

    def handle_endtag(self, tag):
        tag_l = tag.lower()
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == tag_l:
                del self.stack[idx:]
                break

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(data)


def parse_html_dom(html_text):
    builder = _DomBuilder()
    builder.feed(html_text)
    builder.close()
    return builder.root


_SIMPLE_SEL_RE = re.compile(
    r"(?P<tag>[a-zA-Z0-9_-]+|\*)?"
    r"(?P<rest>(?:#[a-zA-Z0-9_-]+|\.[a-zA-Z0-9_-]+|\[[^\]]+\]|:[a-zA-Z-]+(?:\([^)]*\))?)*)$"
)
_ATTR_SEL_RE = re.compile(r'^\[\s*([a-zA-Z0-9_:-]+)\s*(?:([*^$|~]?=)\s*["\']?([^"\'\]]*)["\']?)?\s*\]$')
_PSEUDO_RE = re.compile(r"^:([a-zA-Z-]+)(?:\(([^)]*)\))?$")


def _parse_simple_selector(token):
    token = token.strip()
    if not token:
        raise BookSourceError("CSS 选择器为空。", "unsupported")
    m = _SIMPLE_SEL_RE.match(token)
    if not m or (not m.group("tag") and not m.group("rest")):
        raise BookSourceError(f"不支持的 CSS 选择器片段：{token}", "unsupported")
    tag = m.group("tag")
    tag = None if (not tag or tag == "*") else tag.lower()
    rest = m.group("rest") or ""
    id_val = None
    classes = []
    attrs = []
    pseudos = []
    pos = 0
    while pos < len(rest):
        ch = rest[pos]
        if ch == "#":
            m2 = re.match(r"#([a-zA-Z0-9_-]+)", rest[pos:])
            if not m2:
                raise BookSourceError(f"无效的 ID 选择器：{token}", "unsupported")
            id_val = m2.group(1)
            pos += m2.end()
        elif ch == ".":
            m2 = re.match(r"\.([a-zA-Z0-9_-]+)", rest[pos:])
            if not m2:
                raise BookSourceError(f"无效的 class 选择器：{token}", "unsupported")
            classes.append(m2.group(1))
            pos += m2.end()
        elif ch == "[":
            end = rest.find("]", pos)
            if end < 0:
                raise BookSourceError(f"未闭合的属性选择器：{token}", "unsupported")
            raw_attr = rest[pos:end + 1]
            am = _ATTR_SEL_RE.match(raw_attr)
            if not am:
                raise BookSourceError(f"不支持的属性选择器：{raw_attr}", "unsupported")
            attrs.append((am.group(1).lower(), am.group(2), am.group(3)))
            pos = end + 1
        elif ch == ":":
            m2 = re.match(r":[a-zA-Z-]+(?:\([^)]*\))?", rest[pos:])
            if not m2:
                raise BookSourceError(f"不支持的伪类选择器：{token}", "unsupported")
            pm = _PSEUDO_RE.match(m2.group(0))
            pname = pm.group(1).lower()
            parg = (pm.group(2) or "").strip()
            if pname not in {"first-child", "last-child", "nth-child", "eq", "first", "last", "not", "contains", "skip"}:
                raise BookSourceError(f"暂不支持伪类 :{pname}", "unsupported")
            pseudos.append((pname, parg))
            pos += m2.end()
        else:
            raise BookSourceError(f"不支持的 CSS 语法：{token}", "unsupported")
    return {"tag": tag, "id": id_val, "classes": classes, "attrs": attrs, "pseudos": pseudos}


def _match_simple(node, spec):
    if not isinstance(node, DomNode) or node.tag == "#document":
        return False
    if spec["tag"] and node.tag != spec["tag"]:
        return False
    if spec["id"] and node.attrs.get("id") != spec["id"]:
        return False
    if spec["classes"]:
        node_classes = set(node.attrs.get("class", "").split())
        if not all(c in node_classes for c in spec["classes"]):
            return False
    for attr_name, op, expected in spec["attrs"]:
        if attr_name not in node.attrs:
            return False
        actual = node.attrs[attr_name]
        if op == "=" and actual != expected:
            return False
        elif op == "*=" and expected not in actual:
            return False
        elif op == "^=" and not actual.startswith(expected):
            return False
        elif op == "$=" and not actual.endswith(expected):
            return False
        elif op == "~=" and expected not in actual.split():
            return False
        elif op == "|=" and not (actual == expected or actual.startswith(expected + "-")):
            return False
    for pname, parg in spec["pseudos"]:
        if pname in {"eq", "first", "last", "skip"}:
            continue  # 集合级过滤在选出列表后执行
        siblings = node.parent.element_children() if node.parent else [node]
        idx = siblings.index(node) if node in siblings else -1
        if pname == "first-child" and idx != 0:
            return False
        elif pname == "last-child" and idx != len(siblings) - 1:
            return False
        elif pname == "nth-child":
            if parg.isdigit() and idx + 1 != int(parg):
                return False
            elif parg == "odd" and (idx + 1) % 2 == 0:
                return False
            elif parg == "even" and (idx + 1) % 2 != 0:
                return False
        elif pname == "not" and parg:
            if _match_simple(node, _parse_simple_selector(parg)):
                return False
        elif pname == "contains":
            needle = parg.strip().strip('"').strip("'")
            if needle not in node.get_text(" ", strip=True):
                return False
    return True


def _tokenize_css_chain(selector):
    """解析单个 CSS 选择器链为 [(combinator, simple_spec), ...]。"""
    parts = []
    # 保护括号与方括号内部空白不被切分。
    tokens = []
    buf = []
    depth = 0
    for ch in selector.strip():
        if ch in "[(" :
            depth += 1
            buf.append(ch)
        elif ch in "])":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif depth == 0 and ch in ">+~":
            if buf:
                tokens.append("".join(buf).strip())
                buf = []
            tokens.append(ch)
        elif depth == 0 and ch.isspace():
            if buf:
                tokens.append("".join(buf).strip())
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf).strip())
    combinator = " "
    for tok in tokens:
        if not tok:
            continue
        if tok in {">", "+", "~"}:
            combinator = tok
        else:
            parts.append((combinator, _parse_simple_selector(tok)))
            combinator = " "
    if not parts:
        raise BookSourceError("CSS 选择器为空。", "unsupported")
    return parts


def css_select(root, selector_group):
    """在 DomNode 上执行 CSS 选择器（支持逗号分组、后代/子代/兄弟组合器、:eq(n)）。"""
    if not isinstance(root, DomNode):
        return []
    # 按顶层逗号分割（忽略方括号/圆括号内部逗号）。
    groups = []
    buf = []
    depth = 0
    for ch in selector_group.strip():
        if ch in "[(":
            depth += 1
            buf.append(ch)
        elif ch in "])":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            groups.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        groups.append("".join(buf).strip())

    results = []
    seen = set()
    for group in groups:
        if not group:
            continue
        chain = _tokenize_css_chain(group)
        current = [root]
        for comb, spec in chain:
            next_nodes = []
            step_seen = set()
            for base in current:
                if comb == " ":
                    candidates = list(base.iter_descendants())
                elif comb == ">":
                    candidates = base.element_children()
                elif comb == "+":
                    siblings = base.parent.element_children() if base.parent else []
                    idx = siblings.index(base) if base in siblings else -1
                    candidates = [siblings[idx + 1]] if 0 <= idx < len(siblings) - 1 else []
                else:  # ~
                    siblings = base.parent.element_children() if base.parent else []
                    idx = siblings.index(base) if base in siblings else -1
                    candidates = siblings[idx + 1:] if idx >= 0 else []
                matched = [c for c in candidates if _match_simple(c, spec)]
                # 应用集合伪类 :eq(n) / :first / :last / :skip(a:b)
                for pname, parg in spec["pseudos"]:
                    if pname == "first":
                        matched = matched[:1]
                    elif pname == "last":
                        matched = matched[-1:]
                    elif pname == "eq":
                        try:
                            i = int(parg)
                            matched = [matched[i]] if -len(matched) <= i < len(matched) else []
                        except ValueError:
                            raise BookSourceError(f"无效的 :eq 参数：{parg}", "unsupported")
                    elif pname == "skip":
                        skip_idx = set()
                        for part in re.split(r"[:,\s]+", parg):
                            if re.fullmatch(r"-?\d+", part):
                                idx_val = int(part)
                                skip_idx.add(idx_val if idx_val >= 0 else len(matched) + idx_val)
                        matched = [m_el for pos_i, m_el in enumerate(matched) if pos_i not in skip_idx]
                for m_node in matched:
                    if id(m_node) not in step_seen:
                        step_seen.add(id(m_node))
                        next_nodes.append(m_node)
            current = next_nodes
        for node in current:
            if id(node) not in seen:
                seen.add(id(node))
                results.append(node)
    return results


def _xpath_to_css_and_attr(expr):
    """将常见阅读书源 XPath（如 //div[@class='x']/a/@href）转换为 CSS 选择器与目标属性。"""
    raw = expr.strip().removeprefix("@xpath:").strip()
    attr = "text"
    if raw.endswith("/text()"):
        raw = raw[:-7]
        attr = "text"
    else:
        am = re.search(r"/@([a-zA-Z0-9_:-]+)$", raw)
        if am:
            attr = am.group(1)
            raw = raw[:am.start()]
    # 拆分为路径段，保留 // 与 /
    raw = raw.lstrip(".")
    segments = re.split(r"(//|/)", raw)
    css_parts = []
    comb = ""
    for seg in segments:
        if not seg:
            continue
        if seg == "//":
            comb = " " if css_parts else ""
            continue
        if seg == "/":
            comb = " > " if css_parts else ""
            continue
        # 解析 tag[pred1][pred2]
        m = re.match(r"^([a-zA-Z0-9_*-]+)(.*)$", seg)
        if not m:
            raise BookSourceError(f"暂不支持的 XPath 片段：{seg}", "unsupported")
        tag = m.group(1)
        preds = m.group(2)
        css_tok = "" if tag == "*" else tag
        for pm in re.finditer(r"\[([^\]]+)\]", preds):
            p = pm.group(1).strip()
            if p.isdigit():
                css_tok += f":eq({int(p) - 1})"
            elif ct := re.match(r'^contains\(\s*(?:text\(\)|\.)\s*,\s*["\']([^"\']+)["\']\s*\)$', p):
                css_tok += f':contains("{ct.group(1)}")'
            elif cm := re.match(r'^contains\(\s*@([a-zA-Z0-9_:-]+)\s*,\s*["\']([^"\']+)["\']\s*\)$', p):
                css_tok += f'[{cm.group(1)}*="{cm.group(2)}"]'
            elif em := re.match(r'^@([a-zA-Z0-9_:-]+)\s*=\s*["\']([^"\']*)["\']$', p):
                css_tok += f'[{em.group(1)}="{em.group(2)}"]'
            elif am2 := re.match(r"^@([a-zA-Z0-9_:-]+)$", p):
                css_tok += f"[{am2.group(1)}]"
            else:
                raise BookSourceError(f"暂不支持的 XPath 谓词：[{p}]", "unsupported")
        css_parts.append(comb + (css_tok or "*"))
        comb = ""
    return "".join(css_parts).strip(), attr


def _eval_jsonpath(data, expr):
    """轻量 JSONPath 求值（支持 $.a.b、$.items[*]、$.items[0]）。"""
    path = expr.strip()
    if path.startswith("$"):
        path = path[1:]
    current = [data]
    for token in re.findall(r"\.([a-zA-Z0-9_-]+)|\[(\*|\d+)\]", path):
        key, idx = token
        nxt = []
        for item in current:
            if key:
                if isinstance(item, dict) and key in item:
                    nxt.append(item[key])
            elif idx == "*":
                if isinstance(item, list):
                    nxt.extend(item)
            else:
                i = int(idx)
                if isinstance(item, list) and 0 <= i < len(item):
                    nxt.append(item[i])
        current = nxt
    if len(current) == 1 and isinstance(current[0], list):
        return current[0]
    return current


def _legado_class_tag_to_css(expr):
    """兼容通用 Legado 简写：class.des bb.0、id.box、tag.a.0!0、text.下一页、children、@ownText。"""
    tokens = [t.strip() for t in expr.strip().split("@") if t.strip()]
    out_parts = []
    attr = "text"
    known_attrs = {
        "text", "textNodes", "ownText", "html", "all",
        "href", "src", "content", "title", "alt", "data-src", "data-original", "value",
    }
    if len(tokens) > 1:
        tail = tokens[-1]
        if tail in known_attrs or (
            re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", tail)
            and tail != "children"
            and not tail.startswith(("class.", "id.", "tag.", "text."))
        ):
            attr = tokens.pop()
    for seg in tokens:
        # 解析末尾的 !0 / !0:1 索引排除
        skip_suffix = ""
        if "!" in seg and not seg.startswith("text."):
            seg, skip_raw = seg.split("!", 1)
            skip_clean = skip_raw.strip()
            if skip_clean:
                skip_suffix = f":skip({skip_clean})"
        if seg == "children":
            out_parts.append("> *")
        elif seg.startswith("text."):
            needle = seg[5:].strip().replace('"', "")
            if out_parts:
                out_parts[-1] = f'{out_parts[-1]}:contains("{needle}")'
            else:
                out_parts.append(f'*:contains("{needle}")')
        elif seg.startswith("class."):
            body = seg[6:].strip()
            idx_suffix = ""
            m_idx = re.search(r"\.(-?\d+)$", body)
            if m_idx:
                idx_suffix = f":eq({m_idx.group(1)})"
                body = body[:m_idx.start()]
            # 空格分隔的多类名（如 class.des bb）在 Legado 中代表同时具备多个 class。
            cls_tokens = [c for c in re.split(r"[\s.]+", body.strip()) if c]
            cls_sel = "".join(f".{c}" for c in cls_tokens)
            out_parts.append(f"{cls_sel}{idx_suffix}{skip_suffix}")
        elif seg.startswith("id."):
            body = seg[3:].strip()
            id_name = body.split(".")[0]
            out_parts.append(f"#{id_name}{skip_suffix}")
        elif seg.startswith("tag."):
            parts = seg.split(".")
            tag_name = parts[1]
            idx_suffix = f":eq({parts[2]})" if len(parts) > 2 and re.fullmatch(r"-?\d+", parts[2]) else ""
            out_parts.append(f"{tag_name}{idx_suffix}{skip_suffix}")
        else:
            out_parts.append(f"{seg}{skip_suffix}")
    return " ".join(out_parts), attr


_JS_SANDBOX_RUNNER = r"""
const fs = require("fs");
const vm = require("vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const DATA = input.data;
const bootstrap = `
const nodes = DATA.nodes;
class Elements {
  constructor(ids) { this.ids = ids; }
  size() { return this.ids.length; }
  get(i) { return i >= 0 && i < this.ids.length ? new Element(this.ids[i]) : null; }
  first() { return this.get(0); }
  text() { return this.ids.map(i => nodes[i].text).join(' '); }
  attr(k) { return this.first() ? this.first().attr(k) : ''; }
  select(s) { return new Elements([...new Set(this.ids.flatMap(i => new Element(i).select(s).ids))]); }
}
class Element {
  constructor(id) { this.id = id; }
  select(s) {
    if (!(s in DATA.matches)) throw new Error('CSS_REQUEST:' + s);
    return new Elements(DATA.matches[s].filter(i => nodes[i].ancestors.includes(this.id)));
  }
  text() { return nodes[this.id].text; }
  html() { return nodes[this.id].html; }
  attr(k) { return nodes[this.id].attrs[String(k).toLowerCase()] || ''; }
  hasClass(k) { return (this.attr('class') || '').split(/\\s+/).includes(k); }
}
const baseUrl = DATA.url;
const result = DATA.result;
const source = Object.freeze({
  getVariable: () => "",
  setVariable: () => {},
  getKey: () => baseUrl,
});
const java = Object.freeze({
  ajax: u => {
    if (String(u) !== baseUrl) throw new Error('此 JavaScript 规则请求额外网页，暂不支持');
    return DATA.html;
  },
  getString: () => { throw new Error('此 Java 扩展暂不支持'); }
});
const org = { jsoup: { Jsoup: { parse: h => {
  if (String(h) !== DATA.html) throw new Error('Jsoup 仅支持当前网页');
  return new Element(0);
}}}};
`;
const ctx = vm.createContext({ DATA }, { codeGeneration: { strings: false, wasm: false } });
try {
  const val = vm.runInContext(bootstrap + "\n" + input.script, ctx, { timeout: 300 });
  process.stdout.write(JSON.stringify({ ok: true, value: val === undefined ? null : val }));
} catch (err) {
  const msg = String(err && err.message ? err.message : err).split("\n")[0];
  process.stdout.write(JSON.stringify({ ok: false, error: msg }));
}
"""


def _find_node_binary():
    found = shutil.which("node")
    if found:
        return found
    candidates = [Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node")]
    for base in (Path.home() / ".workbuddy/binaries/node/versions", Path.home() / ".nvm/versions/node"):
        if base.is_dir():
            candidates.extend(sorted(base.glob("*/bin/node"), reverse=True))
    return next((str(p) for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)


def _execute_bounded_js(script, root_dom, raw_html, current_url, result_val=None):
    """受控隔离执行仅访问当前网页 DOM / result 的 Jsoup @js 规则（无文件/网络/进程全局对象）。"""
    node_bin = _find_node_binary()
    if not node_bin:
        raise BookSourceError("该书源包含受限 JavaScript 规则，需要本机 Node.js 运行时。", "unsupported")
    serialized = []
    id_map = {}
    if isinstance(root_dom, DomNode):
        all_nodes = [root_dom, *root_dom.iter_descendants()]
        if len(all_nodes) > 30_000:
            raise BookSourceError("书源网页节点数量超出限制。", "unsupported")
        id_map = {id(n): i for i, n in enumerate(all_nodes)}
        for n in all_nodes:
            ancestors = []
            p = n.parent
            while p is not None:
                if id(p) in id_map:
                    ancestors.append(id_map[id(p)])
                p = p.parent
            serialized.append({
                "attrs": n.attrs,
                "text": n.get_text(" ", strip=True),
                "html": n.inner_html(),
                "ancestors": ancestors,
            })
    data = {
        "nodes": serialized,
        "matches": {},
        "url": current_url,
        "html": raw_html,
        "result": raw_html if result_val is None else result_val,
    }
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    for _ in range(24):
        payload = json.dumps({"data": data, "script": script}, ensure_ascii=False).encode("utf-8")
        try:
            proc = subprocess.run(
                [node_bin, "-e", _JS_SANDBOX_RUNNER],
                input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=3, **flags,
            )
        except subprocess.TimeoutExpired as error:
            raise BookSourceError("书源 JavaScript 规则执行超时。", "unsupported") from error
        if proc.returncode != 0:
            raise BookSourceError("书源 JavaScript 规则执行失败。", "unsupported")
        reply = json.loads(proc.stdout.decode("utf-8"))
        if reply.get("ok"):
            return reply.get("value")
        err_msg = str(reply.get("error") or "")
        if "CSS_REQUEST:" in err_msg:
            selector = err_msg.split("CSS_REQUEST:", 1)[1]
            matched = css_select(root_dom, selector)
            data["matches"][selector] = [id_map[id(m)] for m in matched if id(m) in id_map]
            continue
        raise BookSourceError(f"书源 JavaScript 规则执行失败：{err_msg[:160]}", "unsupported")
    raise BookSourceError("书源 JavaScript 规则选择器查询次数超限。", "unsupported")


def _strip_js_literals(script):
    pattern = r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`|//[^\n]*|/\*.*?\*/'
    return re.sub(
        pattern,
        lambda m: " ".join(re.findall(r"\$\{([^{}]*)\}", m.group(0))) if m.group(0).startswith("`") else " ",
        script,
        flags=re.S,
    )


def _split_top_level(text, sep):
    """按顶层 || 或 && 分割规则（跳过引号、括号内部与 @js: 脚本体）。"""
    parts = []
    buf = []
    i = 0
    n = len(text)
    quote = None
    depth = 0
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                buf.append(text[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in "[(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch in "])":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        if depth == 0 and text.startswith(sep, i):
            cur = "".join(buf).strip()
            if cur.startswith("@js:"):
                # 一旦进入 @js: 支路，剩余部分均属于脚本体，不再拆分。
                buf.append(text[i:])
                break
            parts.append(cur)
            buf = []
            i += len(sep)
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _evaluate_single_rule(rule, node, *, many=False, current_url="", raw_html=""):
    if not rule:
        return [] if many else ""
    if not isinstance(rule, str):
        raise BookSourceError("书源规则必须为字符串。", "unsupported")
    rule = rule.strip()

    # 支持 Legado <js>...</js> 后处理块（如 "div.con@html<js>result.replace(...)</js>"）。
    js_tag_match = re.search(r"<js>([\s\S]*?)</js>\s*$", rule, flags=re.I)
    if js_tag_match:
        prefix_rule = rule[:js_tag_match.start()].strip()
        js_body = js_tag_match.group(1)
        prev_val = (
            evaluate_rule(prefix_rule, node, many=many, current_url=current_url, raw_html=raw_html)
            if prefix_rule
            else raw_html
        )
        res = _execute_bounded_js(js_body, node if isinstance(node, DomNode) else None, raw_html, current_url, result_val=prev_val)
        if many:
            return res if isinstance(res, list) else ([] if res is None else [res])
        if res is None or res is False:
            return ""
        return "true" if res is True else str(res).strip()

    if rule.startswith("@js:"):
        res = _execute_bounded_js(rule[4:], node if isinstance(node, DomNode) else None, raw_html, current_url)
        if many:
            return res if isinstance(res, list) else ([] if res is None else [res])
        if res is None or res is False:
            return ""
        return "true" if res is True else str(res).strip()

    # 支持简单模板插值（例如 https://api.example.com/book/{{$.id}}.html 或 {{baseUrl}}）。
    if "{{" in rule and "}}" in rule and not rule.startswith(":"):
        def _interp(m):
            inner = m.group(1).strip()
            if inner == "baseUrl":
                return current_url
            return str(evaluate_rule(inner, node, many=False, current_url=current_url, raw_html=raw_html))
        return re.sub(r"\{\{([^{}]+)\}\}", _interp, rule).strip()

    # Legado 列表方向前缀：'-' 表示反序，'+' 表示正序。
    reverse_list = False
    if many and len(rule) > 1 and rule[0] in "-+" and not rule.startswith("--"):
        reverse_list = rule[0] == "-"
        rule = rule[1:].strip()

    # Legado AllInOne 正则列表提取（以 ":" 开头），返回 {"$0", "$1", "$2", ...} 捕获组字典。
    if rule.startswith(":"):
        pattern = rule[1:]
        source_text = raw_html if raw_html else (node.inner_html() if isinstance(node, DomNode) else str(node))
        try:
            matches = list(re.finditer(pattern, source_text, flags=re.S))
        except re.error as error:
            raise BookSourceError(f"书源正则表达式语法无效：{error}", "unsupported") from error
        if many:
            out = []
            for m in matches:
                item = {"$0": m.group(0)}
                for idx, val in enumerate(m.groups(), 1):
                    item[f"${idx}"] = html_lib.unescape(val or "").strip()
                out.append(item)
            return list(reversed(out)) if reverse_list else out
        return html_lib.unescape(matches[0].group(1 if matches[0].groups() else 0)).strip() if matches else ""

    first_only = rule.endswith("###")
    rule_body = rule[:-3] if first_only else rule
    parts = rule_body.split("##")
    expression = parts[0].strip()

    if isinstance(node, (dict, list)):
        if expression.startswith("$") and expression not in (node if isinstance(node, dict) else {}):
            vals = _eval_jsonpath(node, expression)
            if many:
                return list(reversed(vals)) if reverse_list else vals
            val = "\n".join(str(v) for v in vals if v is not None)
        elif isinstance(node, dict):
            raw = node.get(expression, "")
            if many:
                lst = raw if isinstance(raw, list) else ([raw] if raw else [])
                return list(reversed(lst)) if reverse_list else lst
            if raw is None or raw is False:
                val = ""
            elif raw is True:
                val = "true"
            else:
                val = str(raw)
        else:
            return [] if many else ""
    else:
        if expression.startswith(("@xpath:", "//", ".//")):
            css_sel, attr = _xpath_to_css_and_attr(expression)
        elif expression.startswith("@css:"):
            expr_body = expression[5:].strip()
            m = re.match(r"^(.*)@([\w-]+)$", expr_body, re.S)
            css_sel, attr = (m.group(1).strip(), m.group(2)) if m else (expr_body, "text")
        elif (
            expression.startswith(("class.", "id.", "tag.", "text.", "children"))
            or "@class." in expression or "@id." in expression or "@tag." in expression or "@text." in expression
        ):
            css_sel, attr = _legado_class_tag_to_css(expression)
        else:
            m = re.match(r"^(.*)@([\w-]+)$", expression, re.S)
            css_sel, attr = (m.group(1).strip(), m.group(2)) if m else (expression, "text")

        nodes = css_select(node, css_sel) if css_sel else [node]
        if many:
            return list(reversed(nodes)) if reverse_list else nodes
        values = []
        for item in nodes:
            if attr in {"text", "textNodes"}:
                values.append(item.get_text("\n" if attr == "textNodes" else " ", strip=True))
            elif attr == "ownText":
                direct = "".join(c for c in item.children if isinstance(c, str)).strip()
                values.append(direct)
            elif attr in {"html", "all"}:
                values.append(item.inner_html())
            else:
                values.append(str(item.attrs.get(attr.lower(), "")))
        val = "\n".join(v for v in values if v)

    if len(parts) >= 2 and parts[1]:
        replacement = re.sub(r"\$(\d+)", r"\\g<\1>", parts[2]) if len(parts) >= 3 else ""
        if first_only:
            m_first = re.search(parts[1], val)
            val = m_first.expand(replacement) if m_first else ""
        else:
            val = re.sub(parts[1], replacement, val)
    return val.strip()


def evaluate_rule(rule, node, *, many=False, current_url="", raw_html=""):
    if not rule:
        return [] if many else ""
    if not isinstance(rule, str):
        raise BookSourceError("书源规则必须为字符串。", "unsupported")
    # 支持 Legado || 兜底组合与 && 拼接组合（不拆分整段 @js: 脚本内部的逻辑运算）。
    if not rule.startswith("@js:") and not rule.startswith(":"):
        or_branches = _split_top_level(rule, "||")
        if len(or_branches) > 1:
            for branch in or_branches:
                res = evaluate_rule(branch, node, many=many, current_url=current_url, raw_html=raw_html)
                if res:
                    return res
            return [] if many else ""
        and_branches = _split_top_level(rule, "&&")
        if len(and_branches) > 1:
            if many:
                merged = []
                for branch in and_branches:
                    merged.extend(evaluate_rule(branch, node, many=True, current_url=current_url, raw_html=raw_html))
                return merged
            vals = [evaluate_rule(b, node, many=False, current_url=current_url, raw_html=raw_html) for b in and_branches]
            return "\n".join(v for v in vals if v).strip()
    return _evaluate_single_rule(rule, node, many=many, current_url=current_url, raw_html=raw_html)


# ---------------------------------------------------------------------------
# Rule Validation & Legado Bundle Inspection (No Arbitrary JS Execution)
# ---------------------------------------------------------------------------

def _inspect_js_snippet(script):
    cleaned = _strip_js_literals(script)
    if re.search(r"\b(?:source|book|chapter|cache|cookie)\s*\.|\bgetUrl\s*\(", cleaned):
        return "依赖阅读 App 或 jsLib 中的运行时对象/函数"
    methods = set(re.findall(r"\bjava\s*\.\s*(\w+)", cleaned)) - {"ajax"}
    if methods:
        return "依赖尚未实现的 Java 扩展：" + "、".join(sorted(methods))
    return None


def _inspect_single_rule_syntax(rule):
    if not isinstance(rule, str):
        return "规则不是字符串"
    rule = rule.strip()
    if "@get:" in rule or "@put:" in rule:
        return "包含阅读存取变量规则（@get/@put），当前引擎暂不支持"
    js_tag_match = re.search(r"<js>([\s\S]*?)</js>\s*$", rule, flags=re.I)
    if js_tag_match:
        if issue := _inspect_js_snippet(js_tag_match.group(1)):
            return issue
        prefix = rule[:js_tag_match.start()].strip()
        return _inspect_rule_syntax(prefix) if prefix else None
    lowered = rule.lower()
    if "<js>" in lowered or "</js>" in lowered:
        return "包含非末尾混合 <js> 脚本块，当前引擎暂不支持"
    if rule.startswith("@js:"):
        return _inspect_js_snippet(rule[4:])
    if "@js:" in lowered:
        return "使用串联 JavaScript 规则，当前引擎暂不支持"
    if rule.startswith(":"):
        try:
            re.compile(rule[1:])
        except re.error as error:
            return f"正则列表规则语法无效：{error}"
        return None
    if "{{" in rule and "}}" in rule:
        # 允许简单的 {{$.path}} / {{baseUrl}} 模板插值，拒绝含脚本/变量的复杂表达式。
        for inner in re.findall(r"\{\{([^{}]+)\}\}", rule):
            inner_s = inner.strip()
            if inner_s == "baseUrl" or inner_s.startswith("$"):
                continue
            if issue := _inspect_single_rule_syntax(inner_s):
                return issue
        return None
    expr = rule[:-3] if rule.endswith("###") else rule
    expr = expr.split("##", 1)[0].strip()
    if len(expr) > 1 and expr[0] in "-+" and not expr.startswith("--"):
        expr = expr[1:].strip()
    if not expr or expr.startswith("$"):
        return None
    try:
        if expr.startswith(("@xpath:", "//", ".//")):
            css_sel, _ = _xpath_to_css_and_attr(expr)
            if css_sel:
                _tokenize_css_chain(css_sel.split(",")[0])
        elif (
            expr.startswith(("class.", "id.", "tag.", "text.", "children"))
            or "@class." in expr or "@id." in expr or "@tag." in expr or "@text." in expr
        ):
            css_sel, _ = _legado_class_tag_to_css(expr)
            if css_sel:
                _tokenize_css_chain(css_sel.split(",")[0])
        else:
            body = expr[5:].strip() if expr.startswith("@css:") else expr
            m = re.match(r"^(.*)@([\w-]+)$", body, re.S)
            css_sel = m.group(1).strip() if m else body
            if css_sel:
                for grp in css_sel.split(","):
                    if grp.strip():
                        _tokenize_css_chain(grp.strip())
    except BookSourceError as error:
        return str(error)
    return None


def _inspect_rule_syntax(rule):
    if not isinstance(rule, str):
        return "规则不是字符串"
    if not rule.startswith("@js:") and not rule.startswith(":"):
        or_branches = _split_top_level(rule, "||")
        if len(or_branches) > 1:
            for branch in or_branches:
                if issue := _inspect_rule_syntax(branch):
                    return issue
            return None
        and_branches = _split_top_level(rule, "&&")
        if len(and_branches) > 1:
            for branch in and_branches:
                if issue := _inspect_rule_syntax(branch):
                    return issue
            return None
    return _inspect_single_rule_syntax(rule)


def _parse_legado_url_spec(raw_spec):
    """解析 Legado URL 模板（支持普通 GET 与 `url,{\"method\":\"POST\",\"body\":\"...\",\"charset\":\"gbk\",\"headers\":{...}}`）。"""
    spec = str(raw_spec or "").strip()
    if not spec:
        raise BookSourceError("请求地址模板为空。", "invalid")
    m = re.search(r",\s*(\{[\s\S]*\})\s*$", spec)
    if not m:
        return spec, {}
    url_part = spec[:m.start()].strip()
    raw_opts = m.group(1)
    try:
        opts = json.loads(raw_opts)
    except ValueError:
        # 容忍阅读常见的单引号或尾逗号 JSON 写法。
        try:
            normalized = re.sub(r"'([^'\\]*)'", r'"\1"', raw_opts)
            normalized = re.sub(r",\s*([}\]])", r"\1", normalized)
            opts = json.loads(normalized)
        except ValueError as error:
            raise BookSourceError("searchUrl 请求参数 JSON 无法解析。", "unsupported") from error
    if not isinstance(opts, dict):
        raise BookSourceError("searchUrl 请求参数必须是 JSON 对象。", "unsupported")
    if opts.get("webView"):
        raise BookSourceError("该书源依赖 WebView 浏览器渲染，当前无头引擎暂不支持。", "unsupported")
    return url_part, opts


def _parse_source_headers(raw_header):
    """解析书源自定义 header JSON，仅保留安全 HTTP 请求头。"""
    if not raw_header:
        return {}
    if isinstance(raw_header, str):
        try:
            parsed = json.loads(raw_header)
        except ValueError:
            return {}
    elif isinstance(raw_header, dict):
        parsed = raw_header
    else:
        return {}
    if not isinstance(parsed, dict):
        return {}
    allowed = {"user-agent", "referer", "accept", "accept-language", "content-type", "origin", "x-requested-with"}
    out = {}
    for k, v in parsed.items():
        if isinstance(k, str) and isinstance(v, str) and k.lower() in allowed:
            clean_v = v.replace("\r", "").replace("\n", "").strip()
            if clean_v and len(clean_v) <= 512:
                out[k] = clean_v
    return out


def validate_source_definition(data):  # 新导入的书源必须具备下载所需的完整规则。
    if not isinstance(data, dict):
        raise BookSourceError("书源 JSON 必须是对象或对象数组。", "invalid")
    if data.get("bookSourceType", 0) != 0:  # 继续按现有规则接收文字书源。
        raise BookSourceError("目前只支持文字书源（bookSourceType = 0）。", "unsupported")  # 跳过音频和图片等媒体源
    for field in (
        "bookSourceName", "bookSourceUrl", "searchUrl",
        "ruleSearch",  # 其他规则在各能力阶段校验。
    ):
        if not data.get(field):
            raise BookSourceError(f"书源缺少必填字段 {field}。", "invalid")
        if field != "ruleSearch" and (not isinstance(data[field], str) or not data[field].strip()):  # 错误字段类型进入自动修复。
            raise BookSourceError(f"书源字段 {field} 必须是非空字符串。", "invalid")  # 源站信息不能由其他类型推断。
    web_url(data["bookSourceUrl"])
    for group, required in (
        ("ruleSearch", ("bookList", "name", "bookUrl")),
        ("ruleToc", ("chapterList", "chapterName", "chapterUrl")),
        ("ruleContent", ("content",)),
    ):
        if not isinstance(data.get(group), dict):
            raise BookSourceError(f"{group} 必须是规则对象。", "invalid")
        missing = [key for key in required if not isinstance(rule := data[group].get(key), str) or not rule.strip()]  # 拒绝空白和非字符串规则。
        if missing:
            raise BookSourceError(f"{group} 缺少必需规则：{'、'.join(missing)}。", "unsupported")
    book_info = data.get("ruleBookInfo") if isinstance(data.get("ruleBookInfo"), dict) else {}
    rule_explore = data.get("ruleExplore") if isinstance(data.get("ruleExplore"), dict) else {}
    explore_url = data.get("exploreUrl") if isinstance(data.get("exploreUrl"), str) else ""
    return {
        "bookSourceName": data["bookSourceName"],
        "bookSourceUrl": data["bookSourceUrl"],
        "header": data.get("header"),
        "searchUrl": data["searchUrl"],
        "enabledExplore": bool(data.get("enabledExplore", True)) and bool(explore_url.strip()),
        "exploreUrl": explore_url,
        "ruleExplore": rule_explore,
        "ruleSearch": data["ruleSearch"],
        "ruleBookInfo": book_info,
        "ruleToc": data["ruleToc"],  # 目录规则已经通过必填检查。
        "ruleContent": data["ruleContent"],  # 正文规则已经通过必填检查。
    }


CORE_REQUIRED_RULE_FIELDS = {
    "ruleSearch": ("bookList", "name", "bookUrl"),
    "ruleBookInfo": ("tocUrl",),
    "ruleToc": ("chapterList", "chapterName", "chapterUrl"),
    "ruleContent": ("content",),
}


def inspect_bundle(data):  # 直接导入和修复导入共用完整书源校验。
    items = data if isinstance(data, list) else [data]
    if not items or len(items) > MAX_IMPORT_SOURCES:
        raise BookSourceError(f"每次可导入 1 至 {MAX_IMPORT_SOURCES} 条书源。", "invalid")
    if not isinstance(data, list) and (not isinstance(data, dict) or not data.get("bookSourceName")):
        raise BookSourceError("书源 JSON 缺少 bookSourceName，请确认是否为标准阅读书源文件。", "invalid")
    accepted, rejected = [], []
    for index, item in enumerate(items, 1):
        name = str(item.get("bookSourceName") or "未命名书源")[:120] if isinstance(item, dict) else "无效条目"
        if not isinstance(item, dict):
            rejected.append({"index": index, "name": name, "issues": ["书源条目必须是 JSON 对象"]})
            continue
        issues = []
        try:
            definition = validate_source_definition(item)  # 共用下载规则校验。
        except BookSourceError as error:
            rejected.append({"index": index, "name": name, "issues": [str(error)]})
            continue
        search = str(definition["searchUrl"])
        try:
            url_part, _opts = _parse_legado_url_spec(search)
            cleaned_search = re.sub(r"\{\{\s*(?:key|page)\s*\}\}", "", url_part)  # 只接受现有搜索变量。
            if url_part.lstrip().lower().startswith(("@js:", "data:", "<js>")) or "{{" in cleaned_search:
                issues.append("searchUrl：需要动态脚本或阅读运行时变量")
        except BookSourceError as error:
            issues.append(f"searchUrl：{error}")
        for group, fields in CORE_REQUIRED_RULE_FIELDS.items():
            rules = definition[group]
            for field in fields:
                if rule := rules.get(field):
                    if issue := _inspect_rule_syntax(rule):
                        issues.append(f"{group}.{field}：{issue}")
        if issues:
            rejected.append({"index": index, "name": name, "issues": issues})
        else:
            accepted.append(definition)
    return accepted, rejected


# ---------------------------------------------------------------------------
# HTTP Fetching (Pure Stdlib with Size Cap, Timeout, POST & Honest Error Mapping)
# ---------------------------------------------------------------------------

def _public_source_target(url, scope):  # 限制自动修复发出的网页请求。
    address = urllib.parse.urlsplit(web_url(url))  # 排除非 HTTP(S) 和内嵌凭据。
    host = address.hostname.lower().rstrip(".")  # 使用统一域名比较。
    if scope and host.removeprefix("www.") != urllib.parse.urlsplit(scope).hostname.lower().rstrip(".").removeprefix("www."):  # 不跨越已确认站点。
        raise BookSourceError("自动校验链接离开了书源站点。", "unsupported")  # 失败后保留已通过的能力。
    try:  # 同时拒绝本机、私网和保留地址。
        port = address.port or (443 if address.scheme == "https" else 80)  # 只探测公开网页端口。
        if port not in {80, 443}:  # 排除非网页服务。
            raise ValueError("port")  # 由统一错误提示处理。
        targets = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)  # 校验所有候选地址。
        if not targets or any(not ipaddress.ip_address(target[4][0]).is_global or ipaddress.ip_address(target[4][0]).is_multicast for target in targets):  # 要求可公开访问。
            raise ValueError("address")  # 避免向私有服务发请求。
    except (OSError, ValueError) as error:  # DNS 或端口非法时拒绝自动探测。
        raise BookSourceError("自动修复只校验可访问的公网书源。", "unsupported") from error  # 不泄露本机网络细节。


class _PublicSourceRedirect(urllib.request.HTTPRedirectHandler):  # 在发出重定向请求前校验站点。
    def __init__(self, scope):  # 空范围只用于确认用户给出的原始站点落点。
        self.scope = scope  # 后续模型建议绑定到已确认站点。

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # 不把模型输出当作任意网络权限。
        _public_source_target(newurl, self.scope)  # 拦截跳往未授权地址的重定向。
        return super().redirect_request(req, fp, code, msg, headers, newurl)  # 沿用标准 HTTP 跳转。


def _http_fetch_bytes(url, max_bytes=MAX_PAGE_BYTES, timeout=25, *,  # 保留普通抓取的默认超时。
                      method="GET", body=None, headers=None, pacer=None, scope=None, attempts=3):  # 订阅 JSON 读取可单独限制尝试次数。
    target = web_url(url)
    address = urllib.parse.urlsplit(target)
    label = address.netloc + address.path
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if headers:
        req_headers.update(headers)
    data_bytes = None
    if body is not None:
        data_bytes = body.encode("utf-8") if isinstance(body, str) else body
        if not any(k.lower() == "content-type" for k in req_headers):
            req_headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"
    req = urllib.request.Request(
        target,
        data=data_bytes,
        headers=req_headers,
        method=(method or "GET").upper(),
    )
    is_loopback = (address.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if is_loopback else None
    if scope is not None:  # 需要限制站点范围的书源只访问公网地址。
        _public_source_target(target, scope)  # 约束初始请求。
        opener = urllib.request.build_opener(_PublicSourceRedirect(scope))  # 同时约束重定向。
        attempts = 1  # 保留限定范围请求的单次访问策略。
    for attempt in range(attempts):
        if attempt > 0:
            time.sleep(1.5 * attempt)
        if pacer is not None:
            pacer.before_request()
        try:
            open_cm = opener.open(req, timeout=timeout) if opener is not None else urllib.request.urlopen(req, timeout=timeout)
            with open_cm as resp:
                chunks = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise BookSourceError(f"远端内容超过大小限制（{max_bytes // (1024 * 1024)} MiB）。", "invalid")
                    chunks.append(chunk)
                raw = b"".join(chunks)
                charset = resp.headers.get_content_charset() or "utf-8"
                content_type = (resp.headers.get("Content-Type") or "").lower()
                return raw, charset, content_type, resp.geturl()
        except urllib.error.HTTPError as error:
            code = error.code
            retry_hdr = error.headers.get("Retry-After") if error.headers else None
            try:
                error.close()
            except Exception:
                pass
            if code in {401, 403}:
                if pacer is not None:
                    pacer.batch_stopped.set()
                raise BookSourceError(
                    f"书源网站返回 HTTP {code}：需要登录、网页验证或无访问权限（{label}）。", "access_denied"
                ) from error
            if code == 429:
                if pacer is not None:
                    pacer.batch_stopped.set()
                raise BookSourceError(
                    f"书源网站返回 HTTP 429：请求过于频繁（{label}）。", "rate_limited",
                    retry_after=_retry_after_seconds(retry_hdr),
                ) from error
            if attempt + 1 < attempts and 500 <= code <= 599:  # 按该操作的上限处理服务端错误。
                continue
            raise BookSourceError(f"书源网站返回 HTTP {code}（{label}）。", "network") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            if attempt + 1 < attempts:  # 只有允许重试的操作才重新请求。
                continue
            raise BookSourceError(f"无法连接书源地址（{label}）：请检查网络或书源可用性。", "network") from error


def _decode_bytes(raw, charset):
    for enc in (charset, "utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _fetch_parsed(url, *, method="GET", body=None, headers=None, pacer=None, scope=None):
    raw, charset, content_type, final_url = _http_fetch_bytes(
        url, max_bytes=MAX_PAGE_BYTES, method=method, body=body, headers=headers, pacer=pacer,  # 复用 HTTP 读取器。
        **({"scope": scope, "timeout": 8} if scope is not None else {}),  # 自动校验使用短超时。
    )
    text = _decode_bytes(raw, charset)
    stripped = text.lstrip()
    if "application/json" in content_type or stripped.startswith(("{", "[")):
        try:
            return json.loads(text), final_url, text
        except ValueError:
            pass
    return parse_html_dom(text), final_url, text


