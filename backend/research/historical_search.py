"""Subtext 三通道人文考据联邦检索与网页正文清洗模块（纯 Python 3.10+ 标准库）。

面向小说、名著与网文的历史典故、真实时代背景与现实原型考据：
1) 通道 1（免 Key 开箱即用）：CBDB 哈佛·北大历代人物传记库、百度百科词条接口、中文维基百科、中文维基文库；
2) 通道 2（免 Key 开箱即用）：OpenAlex 开放人文学术论文图谱（强制还原摘要）；
3) 通道 3（可选配 Key / 自建）：博查 Bocha AI Search、Tavily、Exa、自建 SearXNG。

全部网络抓取内容均作为不可信纯文本数据处理，严格按来源权威度分层并绑定抓取快照哈希，
绝不冒充原著文本坐标或自动写入正式叙事图谱（ARCH §5.3 / INV-02 / INV-07 / INV-13 / INV-14）。
"""

import concurrent.futures
import hashlib
import html
import ipaddress
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser


# 遵循 Wikimedia User-Agent Policy（不含 Python-urllib 字样，避免 CDN 403）
FACT_SEARCH_UA = "Subtext/0.1 (+https://github.com/sualpha/subtext)"

FACT_SOURCE_TIER_LABELS = {
    "primary_classic": "古籍原典",
    "primary_database": "史料专库",
    "academic": "学术论文",
    "encyclopedia": "权威百科",
    "web_commentary": "全网文史/考据",
}

_HS_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HS_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_HS_NEWLINE_RE = re.compile(r"\n{3,}")
_HS_CJK_NAME_RE = re.compile(r"[\u4e00-\u9fff]{2,4}")
_HS_NOISE_WORDS = frozenset({
    "历史", "典故", "原型", "现实", "时代", "背景", "出处", "来源", "小说", "名著",
    "人物", "关系", "故事", "情节", "制度", "朝代", "官职", "作者", "什么", "哪里",
    "为什么", "是否", "真的", "真实", "考据", "考证", "研究", "解析", "分析", "作品",
})


class _CleanHtmlTextParser(HTMLParser):
    """零依赖 HTML 正文提取器：剔除脚本、样式、导航与页脚，保留自然段落纯文本。"""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "iframe", "form"}
    BLOCK_TAGS = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "li", "br", "tr", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks = []

    def handle_starttag(self, tag, attrs):
        t = (tag or "").lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and t in self.BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag):
        t = (tag or "").lower()
        if t in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and t in self.BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data):
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self):
        raw = "".join(self._chunks)
        lines = [_HS_WHITESPACE_RE.sub(" ", line).strip() for line in raw.splitlines()]
        joined = "\n".join(line for line in lines if line)
        return _HS_NEWLINE_RE.sub("\n\n", joined).strip()


def _hs_sha256(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _hs_strip_tags(text):
    cleaned = _HS_HTML_TAG_RE.sub("", str(text or ""))
    return _HS_WHITESPACE_RE.sub(" ", html.unescape(cleaned)).strip()


def _hs_domain(url):
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        return host[4:] if host.startswith("www.") else host
    except ValueError:
        return ""


def _hs_is_safe_public_url(url, *, allow_loopback=False):
    """仅允许 http/https 公网目标，防 SSRF 访问内网或 link-local 元数据地址。"""
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return bool(allow_loopback)
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    except ValueError:
        # 域名形式：尝试解析检查是否指向私网/保留地址（解析失败则交由请求阶段处理）
        if not allow_loopback:
            try:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
                for info in infos[:4]:
                    addr = ipaddress.ip_address(info[4][0])
                    if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
                        return False
            except OSError:
                pass
    return True


def _hs_http_request(url, *, method="GET", headers=None, json_body=None, timeout=8.5, max_bytes=196_608, opener=None):
    req_headers = {
        "User-Agent": FACT_SEARCH_UA,
        "Accept": "application/json, text/html;q=0.9, text/plain;q=0.8, */*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    }
    if headers:
        req_headers.update(headers)
    data = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    if opener is not None:
        return opener(req, timeout=timeout, max_bytes=max_bytes)

    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read(max_bytes)
        charset = resp.headers.get_content_charset() or "utf-8"
        text = raw.decode(charset, errors="replace")
        return resp.status, text, dict(resp.headers.items())


def _hs_reconstruct_openalex_abstract(inv_idx):
    if not isinstance(inv_idx, dict) or not inv_idx:
        return ""
    pos_map = {}
    for word, positions in inv_idx.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos >= 0:
                pos_map[pos] = str(word)
    if not pos_map:
        return ""
    ordered = [pos_map[k] for k in sorted(pos_map.keys())[:260]]
    text = " ".join(ordered)
    # 还原中文字符间多余空格，保留英文单词空格
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    return text.strip()


def _hs_extract_candidate_terms(query, max_terms=2):
    """从自然语言考据查询中提取最可能命中百科/人物库的 1-2 个核心词条。"""
    cleaned = re.sub(r"[《》「」『』“”\"'（）()\[\]【】？?！!，,。；;：:]+", " ", str(query or "")).strip()
    if not cleaned:
        return []
    parts = [p.strip() for p in cleaned.split() if p.strip()]
    ranked = []
    seen = set()

    def _push(term):
        t = term.strip()
        if 2 <= len(t) <= 16 and t not in _HS_NOISE_WORDS and t not in seen:
            seen.add(t)
            ranked.append(t)

    # 引号/书名号内显式词条最优先
    for quoted in re.findall(r"[《「『“\"]([^》」』”\"]{2,16})[》」』”\"]", str(query or "")):
        _push(quoted)
    # 原始分段中较短的实体/成语词条
    for part in parts:
        if 2 <= len(part) <= 10:
            _push(part)
    # 整个紧凑查询本身（适合单成语或单人名）
    compact = "".join(parts)
    if 2 <= len(compact) <= 10:
        _push(compact)
    return ranked[:max_terms]


def _hs_extract_person_candidates(query):
    """为 CBDB 历代人物传记库提取 2-4 字中文姓名候选。"""
    terms = _hs_extract_candidate_terms(query, max_terms=4)
    out = []
    seen = set()
    for t in terms:
        if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", t) and t not in _HS_NOISE_WORDS and t not in seen:
            seen.add(t)
            out.append(t)
    if not out:
        for m in _HS_CJK_NAME_RE.findall(str(query or "")):
            if m not in _HS_NOISE_WORDS and m not in seen:
                seen.add(m)
                out.append(m)
                if len(out) >= 2:
                    break
    return out[:2]


# ---------------------------------------------------------------------------
# 通道 1：免 Key 数字人文与百科专库（实测 200 OK）
# ---------------------------------------------------------------------------

def search_cbdb(query, *, timeout=8.0, opener=None):
    """哈佛·北大·中研院 CBDB 中国历代人物传记资料库公开 JSON API。"""
    names = _hs_extract_person_candidates(query)
    if not names:
        return []
    items = []
    for name in names[:1]:
        url = "https://cbdb.fas.harvard.edu/cbdbapi/person.php?" + urllib.parse.urlencode({"name": name, "o": "json"})
        _, body, _ = _hs_http_request(url, timeout=timeout, opener=opener)
        parsed = json.loads(body)
        persons = (
            parsed.get("Package", {})
            .get("PersonAuthority", {})
            .get("PersonInfo", {})
            .get("Person")
        )
        if not persons:
            continue
        if isinstance(persons, dict):
            persons = [persons]
        for person in persons[:3]:
            if not isinstance(person, dict):
                continue
            basic = person.get("BasicInfo") or {}
            pid = str(basic.get("PersonId") or "").strip()
            ch_name = str(basic.get("ChName") or name).strip()
            dynasty = str(basic.get("Dynasty") or "").strip()
            birth = str(basic.get("YearBirth") or "").strip()
            death = str(basic.get("YearDeath") or "").strip()
            idx_yr = str(basic.get("IndexYear") or "").strip()
            addr = str(basic.get("IndexAddrName") or "").strip()
            notes = str(basic.get("Notes") or "").strip()

            # 别名
            aliases_raw = (person.get("PersonAliases") or {}).get("Alias") or []
            if isinstance(aliases_raw, dict):
                aliases_raw = [aliases_raw]
            aliases = [
                f"{a.get('AliasType', '')}:{a.get('AliasName', '')}".strip(":")
                for a in aliases_raw[:6]
                if isinstance(a, dict) and a.get("AliasName")
            ]

            # 历任官职
            postings_raw = (person.get("PersonPostings") or {}).get("Posting") or []
            if isinstance(postings_raw, dict):
                postings_raw = [postings_raw]
            offices = []
            for post in postings_raw[:6]:
                if not isinstance(post, dict):
                    continue
                off = str(post.get("OfficeName") or "").strip()
                yr = str(post.get("FirstYear") or "").strip()
                if off:
                    offices.append(f"{off}({yr})" if yr else off)

            # 亲属关系
            kins_raw = (person.get("PersonKinshipInfo") or {}).get("Kinship") or []
            if isinstance(kins_raw, dict):
                kins_raw = [kins_raw]
            kins = [
                f"{k.get('KinRelName', '')}:{k.get('KinPersonName', '')}".strip(":")
                for k in kins_raw[:5]
                if isinstance(k, dict) and k.get("KinPersonName")
            ]

            life_span = f"{birth or '?'}–{death or '?'}" if (birth or death) else (f"指数年 {idx_yr}" if idx_yr else "")
            parts = [f"历史人物：{ch_name}"]
            if dynasty:
                parts.append(f"朝代：{dynasty}")
            if life_span:
                parts.append(f"生卒/年代：{life_span}")
            if addr:
                parts.append(f"籍贯/活动地：{addr}")
            if aliases:
                parts.append(f"字号别名：{'、'.join(aliases)}")
            if offices:
                parts.append(f"历任官职：{'、'.join(offices)}")
            if kins:
                parts.append(f"亲属记载：{'、'.join(kins)}")
            if notes:
                parts.append(f"史料备注：{notes[:240]}")
            dossier = "；".join(parts)
            person_url = (
                f"https://cbdb.fas.harvard.edu/cbdbapi/person.php?id={urllib.parse.quote(pid)}&o=html"
                if pid else url
            )
            items.append({
                "channel": "cbdb",
                "source_tier": "primary_database",
                "source_label": "CBDB 历代人物库",
                "title": f"{ch_name}（{dynasty or '历代'} · CBDB#{pid}）" if pid else ch_name,
                "url": person_url,
                "domain": "cbdb.fas.harvard.edu",
                "published_or_era": dynasty or life_span,
                "snippet": dossier[:650],
                "full_text": dossier[:3200],
            })
    return items


def search_baidu_baike(query, *, timeout=8.0, opener=None):
    """百度百科公开词条卡片接口（国内直连，极适合汉语典故出处与历史制度释义）。"""
    terms = _hs_extract_candidate_terms(query, max_terms=2)
    if not terms:
        return []
    items = []
    seen_ids = set()
    for term in terms:
        url = "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi?" + urllib.parse.urlencode({
            "scope": "103",
            "format": "json",
            "appid": "379020",
            "bk_key": term,
            "bk_length": "800",
        })
        try:
            _, body, _ = _hs_http_request(url, timeout=timeout, opener=opener)
            parsed = json.loads(body)
        except Exception:
            continue
        if not isinstance(parsed, dict) or not parsed.get("title"):
            continue
        lid = str(parsed.get("id") or parsed.get("title"))
        if lid in seen_ids:
            continue
        seen_ids.add(lid)
        title = str(parsed.get("title") or term).strip()
        desc = _hs_strip_tags(parsed.get("desc") or "")
        abstract = _hs_strip_tags(parsed.get("abstract") or "")
        card_lines = []
        for c in (parsed.get("card") or [])[:8]:
            if not isinstance(c, dict):
                continue
            cname = _hs_strip_tags(c.get("name") or "")
            vals = c.get("value") or []
            if isinstance(vals, list):
                cval = "、".join(_hs_strip_tags(v) for v in vals if _hs_strip_tags(v))
            else:
                cval = _hs_strip_tags(vals)
            if cname and cval:
                card_lines.append(f"{cname}：{cval}")
        full_text = "\n".join(
            part for part in (
                f"{title}（{desc}）" if desc else title,
                abstract,
                "；".join(card_lines) if card_lines else "",
            )
            if part
        )
        raw_url = str(parsed.get("url") or parsed.get("wapUrl") or "").strip()
        if raw_url.startswith("http://baike.baidu.com"):
            raw_url = "https://" + raw_url[len("http://"):]
        if not raw_url:
            raw_url = f"https://baike.baidu.com/item/{urllib.parse.quote(title)}"
        items.append({
            "channel": "baidu_baike",
            "source_tier": "encyclopedia",
            "source_label": "百度百科",
            "title": f"{title}（{desc}）" if desc else title,
            "url": raw_url,
            "domain": "baike.baidu.com",
            "published_or_era": desc[:40],
            "snippet": (abstract or full_text)[:600],
            "full_text": full_text[:3200],
        })
    return items


def search_mediawiki(query, *, host, channel, source_tier, source_label, variant=None, limit=4, timeout=8.5, opener=None):
    """通用 MediaWiki 检索（中文维基百科 / 中文维基文库），严格使用合规 UA。"""
    params = {
        "action": "query",
        "list": "search",
        "srsearch": str(query or "").strip()[:160],
        "utf8": "1",
        "format": "json",
        "srlimit": str(max(1, min(6, int(limit)))),
    }
    if variant:
        params["variant"] = variant
    url = f"https://{host}/w/api.php?" + urllib.parse.urlencode(params)
    _, body, _ = _hs_http_request(url, timeout=timeout, opener=opener)
    parsed = json.loads(body)
    hits = (parsed.get("query") or {}).get("search") or []
    items = []
    for h in hits[:limit]:
        if not isinstance(h, dict) or not h.get("title"):
            continue
        title = str(h["title"]).strip()
        snippet = _hs_strip_tags(h.get("snippet") or "")
        page_url = f"https://{host}/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
        ts = str(h.get("timestamp") or "")[:10]
        items.append({
            "channel": channel,
            "source_tier": source_tier,
            "source_label": source_label,
            "title": title,
            "url": page_url,
            "domain": host,
            "published_or_era": ts,
            "snippet": snippet[:500],
            "wiki_host": host,
            "wiki_title": title,
            "wiki_variant": variant,
        })
    return items


def fetch_mediawiki_extract(host, title, *, variant=None, max_chars=3600, timeout=8.5, opener=None):
    """拉取维基百科/维基文库词条的干净纯文本正文（免 HTML 清洗损耗）。"""
    params = {
        "action": "query",
        "prop": "extracts",
        "explaintext": "1",
        "exchars": str(max(800, min(4000, int(max_chars)))),
        "titles": title,
        "redirects": "1",
        "utf8": "1",
        "format": "json",
    }
    if variant:
        params["variant"] = variant
    url = f"https://{host}/w/api.php?" + urllib.parse.urlencode(params)
    _, body, _ = _hs_http_request(url, timeout=timeout, opener=opener)
    parsed = json.loads(body)
    pages = (parsed.get("query") or {}).get("pages") or {}
    for page in pages.values():
        if isinstance(page, dict) and page.get("extract"):
            return str(page["extract"]).strip()[:max_chars]
    return ""


# ---------------------------------------------------------------------------
# 通道 2：免 Key 开放人文学术论文图谱（OpenAlex）
# ---------------------------------------------------------------------------

def search_openalex(query, *, limit=4, timeout=9.0, opener=None):
    """OpenAlex 开放学术论文库（强制筛选含摘要文献并还原中文/英文摘要）。"""
    params = {
        "search": str(query or "").strip()[:160],
        "filter": "has_abstract:true",
        "per-page": str(max(1, min(6, int(limit)))),
        "select": "id,doi,display_name,publication_year,authorships,primary_location,abstract_inverted_index",
    }
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    _, body, _ = _hs_http_request(url, timeout=timeout, opener=opener)
    parsed = json.loads(body)
    results = parsed.get("results") or []
    items = []
    for work in results[:limit]:
        if not isinstance(work, dict) or not work.get("display_name"):
            continue
        title = str(work["display_name"]).strip()
        year = work.get("publication_year")
        authors = [
            str((a.get("author") or {}).get("display_name") or "").strip()
            for a in (work.get("authorships") or [])[:4]
            if isinstance(a, dict) and (a.get("author") or {}).get("display_name")
        ]
        venue = str(((work.get("primary_location") or {}).get("source") or {}).get("display_name") or "").strip()
        abstract = _hs_reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
        if not abstract:
            continue
        link = str(work.get("doi") or work.get("id") or "").strip()
        meta_bits = []
        if authors:
            meta_bits.append("作者：" + "、".join(authors))
        if year:
            meta_bits.append(f"年份：{year}")
        if venue:
            meta_bits.append(f"刊物/出处：{venue}")
        prefix = f"（{'；'.join(meta_bits)}）" if meta_bits else ""
        full_text = f"学术论文：《{title}》{prefix}\n摘要：{abstract}"
        items.append({
            "channel": "openalex",
            "source_tier": "academic",
            "source_label": "OpenAlex 学术论文",
            "title": title,
            "url": link or "https://openalex.org/",
            "domain": _hs_domain(link) or "openalex.org",
            "published_or_era": str(year or ""),
            "snippet": f"{prefix}{abstract}"[:600],
            "full_text": full_text[:3200],
        })
    return items


# ---------------------------------------------------------------------------
# 通道 3：可选商业 AI 搜索 API / 自建 SearXNG（补齐网文原型与作者访谈）
# ---------------------------------------------------------------------------

def search_bocha(query, api_key, *, count=6, timeout=9.0, base_url="", opener=None):
    endpoint = (base_url.strip().rstrip("/") if base_url.strip() else "https://api.bochaai.com/v1/web-search")
    _, body, _ = _hs_http_request(
        endpoint,
        method="POST",
        headers={"Authorization": f"Bearer {api_key}"},
        json_body={"query": str(query or "").strip()[:200], "summary": True, "count": max(1, min(10, int(count)))},
        timeout=timeout,
        opener=opener,
    )
    parsed = json.loads(body)
    pages = ((parsed.get("data") or {}).get("webPages") or {}).get("value") or []
    items = []
    for p in pages[:count]:
        if not isinstance(p, dict) or not p.get("url"):
            continue
        url = str(p["url"]).strip()
        summary = _hs_strip_tags(p.get("summary") or p.get("snippet") or "")
        site = str(p.get("siteName") or _hs_domain(url) or "全网检索").strip()
        items.append({
            "channel": "bocha",
            "source_tier": "web_commentary",
            "source_label": site,
            "title": _hs_strip_tags(p.get("name") or url)[:140],
            "url": url,
            "domain": _hs_domain(url),
            "published_or_era": str(p.get("datePublished") or "")[:10],
            "snippet": summary[:650],
            "full_text": summary[:3200] if len(summary) >= 320 else "",
        })
    return items


def search_tavily(query, api_key, *, count=6, timeout=10.0, base_url="", opener=None):
    endpoint = (base_url.strip().rstrip("/") if base_url.strip() else "https://api.tavily.com/search")
    _, body, _ = _hs_http_request(
        endpoint,
        method="POST",
        json_body={
            "api_key": api_key,
            "query": str(query or "").strip()[:240],
            "search_depth": "advanced",
            "max_results": max(1, min(10, int(count))),
            "include_answer": False,
        },
        timeout=timeout,
        opener=opener,
    )
    parsed = json.loads(body)
    results = parsed.get("results") or []
    items = []
    for r in results[:count]:
        if not isinstance(r, dict) or not r.get("url"):
            continue
        url = str(r["url"]).strip()
        content = _hs_strip_tags(r.get("content") or "")
        dom = _hs_domain(url)
        items.append({
            "channel": "tavily",
            "source_tier": "web_commentary",
            "source_label": dom or "Tavily 检索",
            "title": _hs_strip_tags(r.get("title") or url)[:140],
            "url": url,
            "domain": dom,
            "published_or_era": str(r.get("published_date") or "")[:10],
            "snippet": content[:650],
            "full_text": content[:3200] if len(content) >= 260 else "",
        })
    return items


def search_exa(query, api_key, *, count=6, timeout=10.0, base_url="", opener=None):
    endpoint = (base_url.strip().rstrip("/") if base_url.strip() else "https://api.exa.ai/search")
    _, body, _ = _hs_http_request(
        endpoint,
        method="POST",
        headers={"x-api-key": api_key},
        json_body={
            "query": str(query or "").strip()[:240],
            "numResults": max(1, min(10, int(count))),
            "contents": {"text": {"maxCharacters": 1400}},
        },
        timeout=timeout,
        opener=opener,
    )
    parsed = json.loads(body)
    results = parsed.get("results") or []
    items = []
    for r in results[:count]:
        if not isinstance(r, dict) or not r.get("url"):
            continue
        url = str(r["url"]).strip()
        text = _hs_strip_tags(r.get("text") or r.get("summary") or "")
        dom = _hs_domain(url)
        items.append({
            "channel": "exa",
            "source_tier": "web_commentary",
            "source_label": dom or "Exa 语义检索",
            "title": _hs_strip_tags(r.get("title") or url)[:140],
            "url": url,
            "domain": dom,
            "published_or_era": str(r.get("publishedDate") or "")[:10],
            "snippet": text[:650],
            "full_text": text[:3200] if len(text) >= 260 else "",
        })
    return items


def search_searxng(query, base_url, *, count=6, timeout=9.0, opener=None):
    root = str(base_url or "").strip().rstrip("/")
    if not root:
        return []
    url = f"{root}/search?" + urllib.parse.urlencode({
        "q": str(query or "").strip()[:200],
        "format": "json",
        "language": "zh-CN",
    })
    _, body, _ = _hs_http_request(url, timeout=timeout, opener=opener)
    parsed = json.loads(body)
    results = parsed.get("results") or []
    items = []
    for r in results[:count]:
        if not isinstance(r, dict) or not r.get("url"):
            continue
        link = str(r["url"]).strip()
        content = _hs_strip_tags(r.get("content") or "")
        dom = _hs_domain(link)
        items.append({
            "channel": "searxng",
            "source_tier": "web_commentary",
            "source_label": dom or "SearXNG",
            "title": _hs_strip_tags(r.get("title") or link)[:140],
            "url": link,
            "domain": dom,
            "published_or_era": str(r.get("publishedDate") or "")[:10],
            "snippet": content[:650],
        })
    return items


def extract_web_page_text(url, *, max_chars=3600, timeout=9.0, opener=None, allow_loopback=False):
    """抓取并清洗公网网页正文切片，严格防 SSRF 且剥离全部脚本标签。"""
    if opener is None and not _hs_is_safe_public_url(url, allow_loopback=allow_loopback):
        raise ValueError("目标链接不在允许访问的公网 HTTP(S) 范围内。")
    _, body, headers = _hs_http_request(url, timeout=timeout, max_bytes=262_144, opener=opener)
    ctype = str(headers.get("Content-Type") or headers.get("content-type") or "").lower()
    if "html" in ctype or "<html" in body[:500].lower() or "<body" in body[:1200].lower():
        parser = _CleanHtmlTextParser()
        parser.feed(body)
        text = parser.get_text()
    else:
        text = body.strip()
    return text[:max_chars]


# ---------------------------------------------------------------------------
# 三通道联邦调度器
# ---------------------------------------------------------------------------

def run_federated_fact_search(
    query,
    *,
    focus="general",
    provider="builtin_humanities",
    base_url="",
    api_key=None,
    timeout=8.5,
    opener=None,
):
    """按考据焦点（allusion / era_context / prototype / general）并发调度可用通道。"""
    clean_q = str(query or "").strip()[:200]
    if not clean_q:
        return {"ok": False, "error": "考据搜索关键词不能为空。", "items": [], "channel_status": {}}

    clean_focus = str(focus or "general").strip().lower()
    if clean_focus not in {"allusion", "era_context", "prototype", "general"}:
        clean_focus = "general"

    tasks = {}
    if clean_focus == "allusion":
        tasks["baidu_baike"] = lambda: search_baidu_baike(clean_q, timeout=timeout, opener=opener)
        tasks["zh_wikisource"] = lambda: search_mediawiki(
            clean_q, host="zh.wikisource.org", channel="zh_wikisource",
            source_tier="primary_classic", source_label="维基文库", limit=4, timeout=timeout, opener=opener,
        )
        tasks["zh_wikipedia"] = lambda: search_mediawiki(
            clean_q, host="zh.wikipedia.org", channel="zh_wikipedia",
            source_tier="encyclopedia", source_label="维基百科", variant="zh-cn", limit=3, timeout=timeout, opener=opener,
        )
    elif clean_focus == "era_context":
        tasks["cbdb"] = lambda: search_cbdb(clean_q, timeout=timeout, opener=opener)
        tasks["zh_wikipedia"] = lambda: search_mediawiki(
            clean_q, host="zh.wikipedia.org", channel="zh_wikipedia",
            source_tier="encyclopedia", source_label="维基百科", variant="zh-cn", limit=4, timeout=timeout, opener=opener,
        )
        tasks["baidu_baike"] = lambda: search_baidu_baike(clean_q, timeout=timeout, opener=opener)
        tasks["openalex"] = lambda: search_openalex(clean_q, limit=3, timeout=timeout, opener=opener)
    elif clean_focus == "prototype":
        tasks["openalex"] = lambda: search_openalex(clean_q, limit=4, timeout=timeout, opener=opener)
        tasks["zh_wikipedia"] = lambda: search_mediawiki(
            clean_q, host="zh.wikipedia.org", channel="zh_wikipedia",
            source_tier="encyclopedia", source_label="维基百科", variant="zh-cn", limit=3, timeout=timeout, opener=opener,
        )
        tasks["baidu_baike"] = lambda: search_baidu_baike(clean_q, timeout=timeout, opener=opener)
        tasks["cbdb"] = lambda: search_cbdb(clean_q, timeout=timeout, opener=opener)
    else:
        tasks["baidu_baike"] = lambda: search_baidu_baike(clean_q, timeout=timeout, opener=opener)
        tasks["zh_wikipedia"] = lambda: search_mediawiki(
            clean_q, host="zh.wikipedia.org", channel="zh_wikipedia",
            source_tier="encyclopedia", source_label="维基百科", variant="zh-cn", limit=3, timeout=timeout, opener=opener,
        )
        tasks["zh_wikisource"] = lambda: search_mediawiki(
            clean_q, host="zh.wikisource.org", channel="zh_wikisource",
            source_tier="primary_classic", source_label="维基文库", limit=2, timeout=timeout, opener=opener,
        )
        tasks["openalex"] = lambda: search_openalex(clean_q, limit=3, timeout=timeout, opener=opener)
        tasks["cbdb"] = lambda: search_cbdb(clean_q, timeout=timeout, opener=opener)

    # 若用户已配置商业 AI 搜索或自建 SearXNG，同步加入全网深度考据通道
    clean_provider = str(provider or "builtin_humanities").strip().lower()
    if clean_provider == "bocha" and api_key:
        tasks["bocha"] = lambda: search_bocha(clean_q, api_key, count=5, timeout=timeout, base_url=base_url, opener=opener)
    elif clean_provider == "tavily" and api_key:
        tasks["tavily"] = lambda: search_tavily(clean_q, api_key, count=5, timeout=timeout, base_url=base_url, opener=opener)
    elif clean_provider == "exa" and api_key:
        tasks["exa"] = lambda: search_exa(clean_q, api_key, count=5, timeout=timeout, base_url=base_url, opener=opener)
    elif clean_provider == "searxng" and base_url:
        tasks["searxng"] = lambda: search_searxng(clean_q, base_url, count=5, timeout=timeout, opener=opener)

    all_items = []
    channel_status = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, max(1, len(tasks)))) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks.items()}
        for fut in concurrent.futures.as_completed(future_map):
            ch_name = future_map[fut]
            try:
                res = fut.result() or []
                channel_status[ch_name] = {"ok": True, "count": len(res)}
                all_items.extend(res)
            except Exception as err:
                channel_status[ch_name] = {"ok": False, "error": f"{type(err).__name__}"}

    # 按权威度与焦点排序并去重 URL
    tier_priority = {
        "primary_classic": 0 if clean_focus == "allusion" else 2,
        "primary_database": 0 if clean_focus == "era_context" else 2,
        "academic": 0 if clean_focus == "prototype" else 1,
        "encyclopedia": 1,
        "web_commentary": 0 if clean_focus == "prototype" else 3,
    }
    all_items.sort(key=lambda item: (tier_priority.get(item.get("source_tier"), 5), -len(item.get("snippet") or "")))
    deduped = []
    seen_urls = set()
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for item in all_items:
        u = str(item.get("url") or "").strip()
        if not u or u in seen_urls:
            continue
        seen_urls.add(u)
        item["tier_label"] = FACT_SOURCE_TIER_LABELS.get(item.get("source_tier", ""), "外部资料")
        item["retrieved_at"] = now_iso
        deduped.append(item)
        if len(deduped) >= 12:
            break

    return {
        "ok": True,
        "query": clean_q,
        "focus": clean_focus,
        "provider": clean_provider,
        "items": deduped,
        "channel_status": channel_status,
    }


def test_fact_search_provider(provider, *, base_url="", api_key=None, opener=None):
    """在「AI 引擎」设置页中执行轻量连通性测试，返回实际状态与延迟。"""
    clean_provider = str(provider or "builtin_humanities").strip().lower()
    t0 = time.perf_counter()
    if clean_provider == "builtin_humanities":
        res = run_federated_fact_search(
            "江宁织造",
            focus="era_context",
            provider="builtin_humanities",
            timeout=8.0,
            opener=opener,
        )
        ms = round((time.perf_counter() - t0) * 1000)
        ok_channels = [k for k, v in (res.get("channel_status") or {}).items() if v.get("ok")]
        if not ok_channels:
            return {"ok": False, "ms": ms, "detail": "内置开放人文接口均未能连通，请检查本机网络连接。"}
        return {
            "ok": True,
            "ms": ms,
            "channels": ok_channels,
            "detail": f"已连通 {len(ok_channels)} 个免费人文考据通道（{', '.join(ok_channels)}），命中 {len(res.get('items') or [])} 条示例结果。",
        }

    if clean_provider in {"bocha", "tavily", "exa"} and not api_key:
        return {"ok": False, "ms": 0, "detail": "请先输入并保存该搜索服务的 API Key（将存入系统钥匙串）。"}
    if clean_provider == "searxng" and not str(base_url or "").strip():
        return {"ok": False, "ms": 0, "detail": "请先填写 SearXNG 实例地址（例如 http://127.0.0.1:8080）。"}

    try:
        if clean_provider == "bocha":
            items = search_bocha("江宁织造 曹雪芹", api_key, count=2, timeout=9.0, base_url=base_url, opener=opener)
        elif clean_provider == "tavily":
            items = search_tavily("江宁织造 曹雪芹", api_key, count=2, timeout=9.0, base_url=base_url, opener=opener)
        elif clean_provider == "exa":
            items = search_exa("江宁织造 曹雪芹", api_key, count=2, timeout=9.0, base_url=base_url, opener=opener)
        elif clean_provider == "searxng":
            items = search_searxng("江宁织造 曹雪芹", base_url, count=2, timeout=9.0, opener=opener)
        else:
            return {"ok": False, "ms": 0, "detail": "不支持的考据搜索源类型。"}
        ms = round((time.perf_counter() - t0) * 1000)
        return {
            "ok": True,
            "ms": ms,
            "detail": f"连接成功（{ms} ms），返回 {len(items)} 条示例检索结果，并已自动联动内置免费人文库。",
        }
    except urllib.error.HTTPError as err:
        ms = round((time.perf_counter() - t0) * 1000)
        return {"ok": False, "ms": ms, "detail": f"搜索服务返回 HTTP {err.code}，请检查 API Key 或额度状态。"}
    except Exception as err:
        ms = round((time.perf_counter() - t0) * 1000)
        return {"ok": False, "ms": ms, "detail": f"无法连接搜索服务（{type(err).__name__}），请检查端点与网络。"}


def _search_zh_wikipedia_intro(term, *, timeout=4.0, opener=None):
    """直接按词条名抓取中文维基百科首段纯文本摘要（优先精准匹配）。"""
    clean = str(term or "").strip()[:80]
    if not clean:
        return []
    params = {
        "action": "query",
        "prop": "extracts",
        "exintro": "1",
        "explaintext": "1",
        "redirects": "1",
        "titles": clean,
        "variant": "zh-cn",
        "format": "json",
        "utf8": "1",
    }
    url = "https://zh.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params)
    _, body, _ = _hs_http_request(url, timeout=timeout, opener=opener)
    parsed = json.loads(body)
    pages = (parsed.get("query") or {}).get("pages") or {}
    items = []
    for pid, page in pages.items():
        if str(pid) == "-1" or not isinstance(page, dict):
            continue
        title = str(page.get("title") or "").strip()
        extract = _hs_strip_tags(page.get("extract") or "")
        if not title or len(extract) < 12:
            continue
        page_url = f"https://zh.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
        items.append({
            "channel": "zh_wikipedia_intro",
            "source_tier": "encyclopedia",
            "source_label": "中文维基百科",
            "title": title,
            "url": page_url,
            "domain": "zh.wikipedia.org",
            "published_or_era": "",
            "snippet": extract[:460],
            "full_text": extract[:1800],
            "exact_match": title == clean,
        })
    return items


def lookup_quick_encyclopedia(term, *, is_quote_mode=False, timeout=4.2, opener=None):
    """面向原文精读伴读气泡的低延迟单词/名句权威百科快检（仅免 Key 通道 1）。"""
    clean = str(term or "").strip()[:120]
    if not clean:
        return {"ok": True, "query": "", "cards": [], "channel_status": {}}

    tasks = {}
    if is_quote_mode:
        tasks["zh_wikisource"] = lambda: search_mediawiki(
            clean,
            host="zh.wikisource.org",
            channel="zh_wikisource",
            source_tier="primary_classic",
            source_label="中文维基文库",
            variant="zh-cn",
            limit=3,
            timeout=timeout,
            opener=opener,
        )
        tasks["baidu_baike"] = lambda: search_baidu_baike(clean, timeout=timeout, opener=opener)
        tasks["zh_wikipedia"] = lambda: search_mediawiki(
            clean,
            host="zh.wikipedia.org",
            channel="zh_wikipedia",
            source_tier="encyclopedia",
            source_label="中文维基百科",
            variant="zh-cn",
            limit=2,
            timeout=timeout,
            opener=opener,
        )
    else:
        tasks["baidu_baike"] = lambda: search_baidu_baike(clean, timeout=timeout, opener=opener)
        tasks["zh_wikipedia_intro"] = lambda: _search_zh_wikipedia_intro(clean, timeout=timeout, opener=opener)
        tasks["zh_wikisource"] = lambda: search_mediawiki(
            clean,
            host="zh.wikisource.org",
            channel="zh_wikisource",
            source_tier="primary_classic",
            source_label="中文维基文库",
            variant="zh-cn",
            limit=2,
            timeout=timeout,
            opener=opener,
        )
        if 2 <= len(clean) <= 4 and all("\u4e00" <= c <= "\u9fff" for c in clean):
            tasks["cbdb"] = lambda: search_cbdb(clean, timeout=timeout, opener=opener)

    raw_items = []
    channel_status = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks.items()}
        for fut in concurrent.futures.as_completed(future_map):
            ch_name = future_map[fut]
            try:
                res = fut.result() or []
                channel_status[ch_name] = {"ok": True, "count": len(res)}
                raw_items.extend(res)
            except Exception as err:
                channel_status[ch_name] = {"ok": False, "error": type(err).__name__}

    def _score(item):
        title = str(item.get("title") or "")
        base_title = title.split("（", 1)[0].strip()
        exact = 0 if (item.get("exact_match") or base_title == clean) else (1 if clean in title else 2)
        if is_quote_mode:
            tier_rank = {"primary_classic": 0, "encyclopedia": 1, "primary_database": 2}.get(item.get("source_tier"), 4)
        else:
            tier_rank = {"encyclopedia": 0, "primary_database": 1, "primary_classic": 2}.get(item.get("source_tier"), 4)
        ch_rank = 0 if item.get("channel") in {"baidu_baike", "zh_wikipedia_intro"} else 1
        return (exact, tier_rank, ch_rank, -len(str(item.get("snippet") or "")))

    raw_items.sort(key=_score)
    cards = []
    seen_urls = set()
    for item in raw_items:
        u = str(item.get("url") or "").strip()
        summary = str(item.get("snippet") or item.get("full_text") or "").strip()
        if not u or not summary or u in seen_urls:
            continue
        seen_urls.add(u)
        if len(summary) > 260:
            summary = summary[:260].rstrip() + "…"
        cards.append({
            "channel": item.get("channel") or "",
            "source_label": item.get("source_label") or "外部百科",
            "tier_label": FACT_SOURCE_TIER_LABELS.get(item.get("source_tier", ""), "权威百科"),
            "title": str(item.get("title") or clean).strip()[:80],
            "summary": summary,
            "url": u,
            "content_hash": _hs_sha256(summary),
        })
        if len(cards) >= 2:
            break

    return {
        "ok": True,
        "query": clean,
        "cards": cards,
        "channel_status": channel_status,
    }
