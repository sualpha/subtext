"""通用书源管理、应用内搜书与可续传订阅下载引擎（零外部依赖，兼容内置便携 Python）。

支持导入阅读（Legado）格式文字 HTML/JSON 书源 JSON 或 HTTP(S) 书源订阅链接，
在应用内完成搜书、目录解析、限速逐章下载与断点续传，并将下载完成的正文以
不可变原文快照（INV-01 / INV-02）写入 Subtext 书库。
规则解析与受控 HTTP 抓取实现位于 `book_source_rules.py`。
"""

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

if "CancelToken" not in globals():
    from agent_runtime import CancelToken, ctl, read_agent_request
if "BookSourceError" not in globals():
    from book_source_rules import (
        BookSourceError, DEFAULT_REQUEST_INTERVAL, DownloadRequestPacer, MAX_AUTO_RETRY_WAIT,
        MAX_CHAPTER_PAGES, MAX_SOURCE_BYTES, MAX_TOC_PAGES, _decode_bytes, _execute_bounded_js,
        _fetch_parsed, _http_fetch_bytes, _parse_legado_url_spec, _parse_source_headers,
        css_select, evaluate_rule, inspect_bundle, normalize_title, now_iso, parse_html_dom,
        sha256_str, validate_source_definition, web_url,
    )


# ---------------------------------------------------------------------------
# Database Schema / CRUD（开源发行默认不内置任何第三方书源站点，仅提供通用规则引擎）
# ---------------------------------------------------------------------------

BUILTIN_DEFAULT_BOOK_SOURCES = ()


def prepare_book_source_tables(db):
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS book_source_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS book_sources (
            source_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            base_url TEXT NOT NULL UNIQUE,
            priority INTEGER NOT NULL DEFAULT 0,
            request_interval_seconds REAL NOT NULL DEFAULT 2.0,
            download_parallelism_limit INTEGER NOT NULL DEFAULT 1 CHECK (download_parallelism_limit >= 1),
            download_retry_at REAL NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_error TEXT,
            last_checked_at TEXT,
            definition_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS book_subscriptions (
            sub_id TEXT PRIMARY KEY,
            source_id TEXT NOT NULL REFERENCES book_sources(source_id) ON DELETE CASCADE,
            book_url TEXT NOT NULL,
            title TEXT NOT NULL,
            author TEXT NOT NULL DEFAULT '',
            synopsis TEXT NOT NULL DEFAULT '',
            book_status TEXT NOT NULL DEFAULT 'unknown',
            remote_chapters INTEGER NOT NULL DEFAULT 0,
            downloaded_chapters INTEGER NOT NULL DEFAULT 0,
            sync_status TEXT NOT NULL DEFAULT 'idle',
            last_error TEXT,
            document_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_sync_at TEXT,
            UNIQUE (source_id, book_url)
        );

        CREATE TABLE IF NOT EXISTS book_subscription_chapters (
            sub_id TEXT NOT NULL REFERENCES book_subscriptions(sub_id) ON DELETE CASCADE,
            chapter_order INTEGER NOT NULL,
            chapter_url TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT,
            content_hash TEXT,
            last_error TEXT,
            downloaded_at TEXT,
            PRIMARY KEY (sub_id, chapter_order)
        );
        CREATE INDEX IF NOT EXISTS book_sub_chapters_by_url
        ON book_subscription_chapters (sub_id, chapter_url);
    """)

    migrations = {
        "download_parallelism_limit": "INTEGER NOT NULL DEFAULT 1 CHECK (download_parallelism_limit >= 1)",
        "download_retry_at": "REAL NOT NULL DEFAULT 0",
    }
    columns = {row[1] for row in db.execute("PRAGMA table_info(book_sources)")}
    if migrations.keys() - columns:
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in db.execute("PRAGMA table_info(book_sources)")}
            for name, definition in migrations.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE book_sources ADD COLUMN {name} {definition}")
                    if name == "download_parallelism_limit" and "download_concurrency" in columns:
                        db.execute("UPDATE book_sources SET download_parallelism_limit = download_concurrency")


def _source_capability(definition):  # 根据已保存的规则决定可用入口。
    if legacy := definition.get("verified_capability"):  # 兼容旧版按试读结果保存的书源。
        return legacy  # 保留已有订阅的能力状态。
    if not definition.get("ruleToc"):  # 缺少目录规则时只显示搜书入口。
        return "search"  # 正文下载依赖目录。
    return "download" if definition.get("ruleContent") else "catalog"  # 目录规则可独立用于追更。


def _source_row_to_dict(row):
    has_explore = False
    capability = "download"  # 普通书源沿用原有下载能力。
    try:
        defn = json.loads(row["definition_json"])
        has_explore = bool((defn.get("exploreUrl") or "").strip())
        capability = _source_capability(defn)  # 按配置中的规则显示入口。
    except ValueError:
        pass
    return {
        "source_id": row["source_id"],
        "name": row["name"],
        "base_url": row["base_url"],
        "priority": row["priority"],
        "request_interval_seconds": row["request_interval_seconds"],
        "download_concurrency": row["download_parallelism_limit"],
        "enabled": bool(row["enabled"]),
        "capability": capability,  # 用于显示修复后可用的操作。
        "has_explore": has_explore,
        "last_error": row["last_error"],
        "last_checked_at": row["last_checked_at"],
        "updated_at": row["updated_at"],
    }


def ensure_default_book_sources(db):
    """保持书源表结构就绪；默认不预置任何第三方站点书源。"""
    prepare_book_source_tables(db)


def list_book_sources(db, *, seed_defaults=False):
    prepare_book_source_tables(db)
    if seed_defaults:
        ensure_default_book_sources(db)
    rows = db.execute("""
        SELECT * FROM book_sources ORDER BY priority DESC, updated_at DESC, name ASC
    """).fetchall()
    return [_source_row_to_dict(r) for r in rows]


def read_book_source_input(content, *, auto_repair=False):  # AI 导入额外识别 Yiove 的公开导出链接。
    """读取用户提交的书源文本或订阅地址。"""
    raw_input = (content or "").strip()  # 沿用普通导入的输入处理。
    if auto_repair:  # 自动修复兼容部分导出工具生成的 BOM。
        raw_input = raw_input.lstrip("\ufeff").strip()  # 让订阅地址与 JSON 都能继续识别。
    if not raw_input:
        raise BookSourceError("请输入书源订阅链接或阅读书源 JSON。", "invalid")
    if raw_input.startswith(("http://", "https://")):
        link = urllib.parse.urlsplit(raw_input)  # 页面参数和片段不属于单个书源 ID
        if auto_repair and link.hostname == "shuyuan.yiove.com":  # 使用 Yiove 公开的订阅导出。
            path = link.path.rstrip("/")  # 允许浏览器地址带结尾斜杠
            if path == "/book-sources":  # 目录地址按用户选择的页码导入
                query = urllib.parse.parse_qs(link.query)  # 提取目录页面的页码和每页条数
                page = query.get("page", ["1"])[0]  # 缺省为第一页
                size = query.get("page_size", ["20"])[0]  # 缺省与目录页面一致
                if not re.fullmatch(r"[1-9][0-9]{0,5}", page) or not re.fullmatch(r"100|[1-9][0-9]?", size):  # 校验公开导出参数
                    raise BookSourceError("Yiove 目录页码须为正整数，每页可导入 1 至 100 条书源。", "invalid")  # 与导入上限一致
                path = f"/book-sources/{page}-{size}"  # Yiove 按指定分页导出 JSON
            elif not re.fullmatch(r"/book-source(?:-collection)?/[^/]+", path):  # 只转换目录、分享页和合集页
                raise BookSourceError("请粘贴 Yiove 书源目录、单个书源或合集链接。", "invalid")  # 无法识别的页面不按 JSON 下载
            path = urllib.parse.quote(path, safe="/%")  # 保留已编码的合集名称
            raw_input = "https://shuyuan-api.yiove.com/import" + path  # 始终使用官方 HTTPS 导出域名
        elif raw_input.startswith("https://shuyuan.yiove.com/book-source/"):  # 保留普通导入原有的分享链接转换。
            raw_input = "https://shuyuan-api.yiove.com/import/book-source/" + raw_input.rstrip("/").rsplit("/", 1)[1]  # 单条书源导出地址。
        fetch_options = {"timeout": 12, "attempts": 1} if auto_repair else {"timeout": 30}  # 快速修复只尝试获取一次 JSON。
        raw_bytes, charset, _, _ = _http_fetch_bytes(raw_input, max_bytes=MAX_SOURCE_BYTES, **fetch_options)  # 普通导入保留原有重试行为。
        raw_input = _decode_bytes(raw_bytes, charset)  # 读取服务器返回的订阅内容。
        if auto_repair:  # 修复导入同样兼容远程 JSON 的 BOM。
            raw_input = raw_input.lstrip("\ufeff")  # 移除 JSON 对象前的编码标记。
    return raw_input  # 普通导入与自动修复共用订阅链接解析。


def import_book_sources(db, content):
    prepare_book_source_tables(db)
    try:
        data = json.loads(read_book_source_input(content))  # 普通导入保持原有的 JSON 语法校验。
    except ValueError as error:
        raise BookSourceError("订阅内容不是有效的 JSON 格式，请检查链接或文件内容。", "invalid") from error
    accepted, rejected = inspect_bundle(data)
    return _store_book_source_import(db, accepted, rejected, len(data) if isinstance(data, list) else 1)  # 统一保存结果。


def _store_book_source_import(db, accepted, rejected, total):
    """按书源地址保存，通过同一事务保留既有用户设置。"""
    prepare_book_source_tables(db)  # 独立调用修复入口时也能初始化书源表。
    now = now_iso()
    imported = []
    with db:
        if not db.in_transaction:  # 串行化书源重导入时的来源定位和写入。
            db.execute("BEGIN IMMEDIATE")  # 本地校验和模型调用已经结束。
        for definition in accepted:
            base = web_url(definition["bookSourceUrl"])
            name = str(definition["bookSourceName"]).strip()[:120]
            existing = db.execute(
                "SELECT source_id FROM book_sources WHERE base_url = ?", (base,)  # 唯一索引定位已有来源。
            ).fetchone()
            source_id = existing["source_id"] if existing else uuid4().hex
            db.execute("""
                INSERT INTO book_sources (
                    source_id, name, base_url, priority, request_interval_seconds,
                    enabled, last_error, last_checked_at, definition_json, updated_at
                ) VALUES (?, ?, ?, 0, ?, 1, NULL, NULL, ?, ?)
                ON CONFLICT (base_url) DO UPDATE SET
                    name = excluded.name,
                    definition_json = excluded.definition_json,
                    last_error = NULL,
                    updated_at = excluded.updated_at
            """, (
                source_id, name, base, DEFAULT_REQUEST_INTERVAL,
                json.dumps(definition, ensure_ascii=False), now,
            ))
            row = db.execute("SELECT * FROM book_sources WHERE source_id = ?", (source_id,)).fetchone()
            imported.append(_source_row_to_dict(row))
    return {
        "sources": imported,
        "total": total,  # 包含因格式或功能不兼容而跳过的行。
        "imported": len(imported),
        "rejected": rejected,
    }


def configure_book_source(db, source_id, *, priority=None, enabled=None, request_interval_seconds=None,
                          download_concurrency=None):
    prepare_book_source_tables(db)
    row = db.execute("SELECT * FROM book_sources WHERE source_id = ?", (source_id,)).fetchone()
    if row is None:
        raise BookSourceError("找不到指定的书源。", "invalid")
    next_priority = row["priority"] if priority is None else int(priority)
    if not -10000 <= next_priority <= 10000:
        raise BookSourceError("优先级须在 -10000 至 10000 之间。", "invalid")
    next_enabled = row["enabled"] if enabled is None else int(bool(enabled))
    next_interval = (
        row["request_interval_seconds"]
        if request_interval_seconds is None
        else float(request_interval_seconds)
    )
    if not 0.2 <= next_interval <= 120.0:
        raise BookSourceError("请求间隔须在 0.2 至 120 秒之间。", "invalid")
    concurrency = row["download_parallelism_limit"] if download_concurrency is None else download_concurrency
    if type(concurrency) is not int or not 1 <= concurrency <= 2**53 - 1:
        raise BookSourceError("请输入可表示的正整数作为下载并发上限。", "invalid")
    with db:
        db.execute("""
            UPDATE book_sources
            SET priority = ?, enabled = ?, request_interval_seconds = ?, download_parallelism_limit = ?, updated_at = ?
            WHERE source_id = ?
        """, (next_priority, next_enabled, next_interval, concurrency, now_iso(), source_id))
    return _source_row_to_dict(
        db.execute("SELECT * FROM book_sources WHERE source_id = ?", (source_id,)).fetchone()
    )


def delete_book_source(db, source_id):
    prepare_book_source_tables(db)
    with db:
        cur = db.execute("DELETE FROM book_sources WHERE source_id = ?", (source_id,))
        if not cur.rowcount:
            raise BookSourceError("找不到要删除的书源。", "invalid")
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Search, Book Directory & Chapter Fetching
# ---------------------------------------------------------------------------

def _safe_optional_rule(rule, node, *, current_url="", raw_html=""):
    if not rule:
        return ""
    try:
        return evaluate_rule(rule, node, current_url=current_url, raw_html=raw_html)
    except BookSourceError:
        return ""


def _source_page(definition, url, **kwargs):  # 为已修复的规则持续限制网络目标。
    if scope := definition.get("confirmed_origin"):  # 保证后续使用的站点就是校验时的站点。
        kwargs["scope"] = scope  # 限制请求和重定向。
    return _fetch_parsed(url, **kwargs)  # 普通书源继续使用原读取路径。


def _source_search_page(definition, keyword, page_num):  # 按保存的搜索模板查询书目。
    base = definition.get("confirmed_origin") or definition["bookSourceUrl"]  # 某些来源限定在声明的站点。
    src_headers = _parse_source_headers(definition.get("header"))  # 沿用原配置允许的请求头。
    url_part, opts = _parse_legado_url_spec(definition["searchUrl"])  # 使用现有阅读规则格式。
    charset = str(opts.get("charset") or "utf-8").strip() or "utf-8"  # 使用站点声明的字符编码。
    try:  # 按配置对搜索词编码。
        encoded_key = urllib.parse.quote(keyword.encode(charset))  # 保留原词的网页编码。
    except (LookupError, UnicodeEncodeError):  # 原编码不可用时仍可用 UTF-8。
        encoded_key = urllib.parse.quote(keyword)  # 与普通搜书的回退一致。
    tmpl = re.sub(r"\{\{\s*key\s*\}\}", encoded_key, url_part)  # 展开搜书关键词。
    tmpl = re.sub(r"\{\{\s*page\s*\}\}", str(page_num), tmpl)  # 展开页码。
    search_url = web_url(tmpl, base)  # 将相对路径解析到书源域名。
    method = str(opts.get("method") or "GET").upper()  # 保留原有 GET 和 POST 支持。
    req_body = opts.get("body")  # 使用书源配置的表单或 JSON。
    if isinstance(req_body, str):  # 字符串表单使用原有变量展开。
        req_body = re.sub(r"\{\{\s*key\s*\}\}", encoded_key, req_body)  # 填入关键词。
        req_body = re.sub(r"\{\{\s*page\s*\}\}", str(page_num), req_body)  # 填入页码。
    elif isinstance(req_body, dict):  # 对象请求按 JSON 发送。
        req_body = json.dumps(req_body, ensure_ascii=False)  # 保留原请求的 JSON 行为。
    req_headers = {**src_headers, **_parse_source_headers(opts.get("headers"))}  # 沿用现有请求头合并顺序。
    return _source_page(definition, search_url, method=method, body=req_body, headers=req_headers or None)  # 已修复书源受确认站点约束。


def _source_search_hits(definition, parsed, actual_url, raw_html):  # 从搜书响应中提取书目。
    rules = definition["ruleSearch"]  # 使用正常搜书的书目规则。
    items = evaluate_rule(rules["bookList"], parsed, many=True, current_url=actual_url, raw_html=raw_html)  # 解析站点结果列表。
    for node in items[:40]:  # 沿用应用的结果上限。
        title = evaluate_rule(rules["name"], node, current_url=actual_url, raw_html=raw_html)  # 提取书名。
        link = evaluate_rule(rules["bookUrl"], node, current_url=actual_url, raw_html=raw_html)  # 提取书页链接。
        if title and link:  # 排除广告和缺字段条目。
            yield {  # 给搜书与修复提供同一份结果。
                "book_url": web_url(link, actual_url),  # 保留可访问的书页地址。
                "title": title[:120],  # 维持既有字段长度。
                "author": _safe_optional_rule(rules.get("author", ""), node, current_url=actual_url, raw_html=raw_html)[:80],  # 可选作者。
                "synopsis": _safe_optional_rule(rules.get("intro", ""), node, current_url=actual_url, raw_html=raw_html)[:400],  # 可选简介。
                "last_chapter": _safe_optional_rule(rules.get("lastChapter", ""), node, current_url=actual_url, raw_html=raw_html)[:120],  # 可选最新章节。
            }  # 不从缺失内容推断元数据。


def search_book_sources(db, query, page=1, source_id=None):
    prepare_book_source_tables(db)
    keyword = (query or "").strip()
    if not 1 <= len(keyword) <= 120:
        raise BookSourceError("请输入 1 至 120 字的书名或作者。", "invalid")
    page_num = max(1, min(100, int(page)))
    if source_id:
        rows = db.execute(
            "SELECT * FROM book_sources WHERE source_id = ? AND enabled = 1", (source_id,)
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT * FROM book_sources WHERE enabled = 1 ORDER BY priority DESC, updated_at DESC"
        ).fetchall()
    if not rows:
        raise BookSourceError("暂无已启用的书源，请先在「书源管理」导入并启用书源。", "invalid")

    books = []
    errors = []
    for row in rows:
        definition = json.loads(row["definition_json"])
        try:  # 用户发起搜索后才访问书源。
            page_data = _source_search_page(definition, keyword, page_num)  # 发起受限请求。
            for hit in _source_search_hits(definition, *page_data):  # 提取实际书目。
                books.append({  # 按来源展示结果及可用能力。
                    "source_id": row["source_id"], "source_name": row["name"],  # 沿用原有来源身份。
                    "capability": _source_capability(definition),  # 根据目录和正文配置显示下一步。
                    **hit,  # 合并解析出的书目信息。
                })  # 保持原结果顺序。
            with db:
                db.execute(
                    "UPDATE book_sources SET last_error = NULL, last_checked_at = ? WHERE source_id = ?",
                    (now_iso(), row["source_id"]),
                )
        except BookSourceError as error:
            with db:
                db.execute(
                    "UPDATE book_sources SET last_error = ?, last_checked_at = ? WHERE source_id = ?",
                    (str(error), now_iso(), row["source_id"]),
                )
            errors.append({"source_id": row["source_id"], "source_name": row["name"], "message": str(error)})
    return {"books": books, "errors": errors, "page": page_num}


def parse_explore_categories(explore_url, base_url):
    """解析 Legado 3.0 exploreUrl（支持 标题::链接 文本格式、JSON 数组与静态受限 @js 数组）。"""
    raw = (explore_url or "").strip()
    if not raw:
        return []
    categories = []
    # 1. 受限 @js: 返回 [{"title": ..., "url": ...}] 或 "标题::url\n..."
    if raw.startswith("@js:"):
        try:
            res = _execute_bounded_js(raw[4:], None, "", base_url)
            if isinstance(res, list):
                for item in res:
                    if isinstance(item, dict) and item.get("title") and item.get("url"):
                        categories.append({
                            "title": str(item["title"]).strip()[:60],
                            "url": str(item["url"]).strip(),
                        })
                return categories[:80]
            if isinstance(res, str):
                raw = res.strip()
            else:
                return []
        except BookSourceError:
            return []
    # 2. JSON 数组格式
    if raw.startswith("["):
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                for item in arr:
                    if isinstance(item, dict) and item.get("title") and item.get("url"):
                        categories.append({
                            "title": str(item["title"]).strip()[:60],
                            "url": str(item["url"]).strip(),
                        })
                return categories[:80]
        except ValueError:
            pass
    # 3. 经典 标题::URL 格式（换行或 && 分隔）
    for line in re.split(r"[\r\n]+|&&", raw):
        entry = line.strip()
        if "::" not in entry:
            continue
        title, url_part = entry.split("::", 1)
        title = title.strip()[:60]
        url_part = url_part.strip()
        if title and url_part:
            categories.append({"title": title, "url": url_part})
    return categories[:80]


def list_source_explore(db, source_id):
    prepare_book_source_tables(db)
    row = db.execute("SELECT * FROM book_sources WHERE source_id = ?", (source_id,)).fetchone()
    if row is None:
        raise BookSourceError("找不到指定的书源。", "invalid")
    definition = json.loads(row["definition_json"])
    categories = parse_explore_categories(definition.get("exploreUrl", ""), row["base_url"])
    return {
        "source_id": row["source_id"],
        "source_name": row["name"],
        "categories": categories,
    }


def fetch_source_explore(db, source_id, url_template, page=1):
    prepare_book_source_tables(db)
    row = db.execute("SELECT * FROM book_sources WHERE source_id = ? AND enabled = 1", (source_id,)).fetchone()
    if row is None:
        raise BookSourceError("所选书源不存在或已停用。", "invalid")
    definition = json.loads(row["definition_json"])
    base = row["base_url"]
    page_num = max(1, min(100, int(page)))
    src_headers = _parse_source_headers(definition.get("header"))

    url_part, opts = _parse_legado_url_spec(url_template)
    tmpl = re.sub(r"\{\{\s*page\s*\}\}", str(page_num), url_part)
    target_url = web_url(tmpl, base)
    if not _same_site(target_url, base):
        raise BookSourceError("发现页链接域名与所选书源不一致。", "invalid")
    method = str(opts.get("method") or "GET").upper()
    req_body = opts.get("body")
    if isinstance(req_body, str):
        req_body = re.sub(r"\{\{\s*page\s*\}\}", str(page_num), req_body)
    elif isinstance(req_body, dict):
        req_body = json.dumps(req_body, ensure_ascii=False)
    req_headers = {**src_headers, **_parse_source_headers(opts.get("headers"))}

    parsed, actual_url, raw_html = _fetch_parsed(
        target_url, method=method, body=req_body, headers=req_headers or None
    )
    explore_rules = definition.get("ruleExplore") or {}
    search_rules = definition.get("ruleSearch") or {}
    # Legado 规范：ruleExplore 未填写的字段自动回退复用 ruleSearch。
    rules = {**search_rules, **{k: v for k, v in explore_rules.items() if v}}
    if not rules.get("bookList") or not rules.get("name") or not rules.get("bookUrl"):
        raise BookSourceError("该书源缺少发现页解析规则（bookList/name/bookUrl）。", "unsupported")

    items = evaluate_rule(rules["bookList"], parsed, many=True, current_url=actual_url, raw_html=raw_html)
    books = []
    for node in items[:40]:
        title = evaluate_rule(rules["name"], node, current_url=actual_url, raw_html=raw_html)
        link = evaluate_rule(rules["bookUrl"], node, current_url=actual_url, raw_html=raw_html)
        if not title or not link:
            continue
        books.append({
            "source_id": row["source_id"],
            "source_name": row["name"],
            "book_url": web_url(link, actual_url),
            "title": title[:120],
            "author": _safe_optional_rule(rules.get("author", ""), node, current_url=actual_url, raw_html=raw_html)[:80],
            "synopsis": _safe_optional_rule(rules.get("intro", ""), node, current_url=actual_url, raw_html=raw_html)[:400],
            "last_chapter": _safe_optional_rule(rules.get("lastChapter", ""), node, current_url=actual_url, raw_html=raw_html)[:120],
        })
    return {"books": books, "page": page_num, "source_name": row["name"]}


def _same_site(url_a, url_b):
    ha = (urllib.parse.urlsplit(url_a).hostname or "").lower().rstrip(".")
    hb = (urllib.parse.urlsplit(url_b).hostname or "").lower().rstrip(".")
    if not ha or not hb:
        return False
    if ha == hb or ha.endswith("." + hb) or hb.endswith("." + ha):
        return True
    pa, pb = ha.split("."), hb.split(".")
    return len(pa) >= 2 and len(pb) >= 2 and pa[-2:] == pb[-2:]


def _fetch_book_info_and_toc(definition, base_url, book_url, interval=0.0,
                             fallback_title="", fallback_author="", fallback_synopsis=""):  # 获取订阅所需的完整目录。
    base_url = definition.get("confirmed_origin") or base_url  # 使用书源配置中的站点范围。
    target_url = web_url(book_url, base_url)
    if not _same_site(target_url, base_url):
        raise BookSourceError("书籍链接域名与所选书源不一致。", "invalid")
    src_headers = _parse_source_headers(definition.get("header")) or None
    parsed, actual_url, raw_html = _source_page(definition, target_url, headers=src_headers)  # 遵守已修复来源的站点范围。
    rules = definition.get("ruleBookInfo") or {}
    title = _safe_optional_rule(rules.get("name", ""), parsed, current_url=actual_url, raw_html=raw_html)
    if not title:
        title = (
            (fallback_title or "").strip()
            or _safe_optional_rule("meta[property='og:title']@content||meta[property='og:novel:book_name']@content||title@text", parsed)
        )
    if not title:
        raise BookSourceError("无法解析书籍标题，书源可能已失效。", "unsupported")
    toc_raw = _safe_optional_rule(rules.get("tocUrl", ""), parsed, current_url=actual_url, raw_html=raw_html)
    author = _safe_optional_rule(rules.get("author", ""), parsed, current_url=actual_url, raw_html=raw_html) or (fallback_author or "").strip()
    synopsis = _safe_optional_rule(rules.get("intro", ""), parsed, current_url=actual_url, raw_html=raw_html) or (fallback_synopsis or "").strip()
    status_text = _safe_optional_rule(rules.get("status", ""), parsed, current_url=actual_url, raw_html=raw_html)
    cover_raw = (
        _safe_optional_rule(rules.get("coverUrl", ""), parsed, current_url=actual_url, raw_html=raw_html)
        or _safe_optional_rule("meta[property='og:image']@content", parsed)
    )
    cover_url = ""
    if cover_raw:
        try:
            cover_url = web_url(cover_raw, actual_url)
        except BookSourceError:
            cover_url = ""
    book_status = (
        "completed" if re.search(r"完结|已完成|completed", status_text, re.I)
        else "ongoing" if re.search(r"连载|ongoing", status_text, re.I)
        else "unknown"
    )
    # Legado 规范：ruleBookInfo.tocUrl 为空或 null 时，默认书籍详情页本身就是目录页。
    toc_url = web_url(toc_raw, actual_url) if toc_raw else actual_url
    toc_rules = definition["ruleToc"]
    seen_pages = set()
    seen_chapters = set()
    chapters = []
    while toc_url:
        if toc_url in seen_pages:
            break
        if len(seen_pages) >= MAX_TOC_PAGES:
            raise BookSourceError(f"目录分页超出 {MAX_TOC_PAGES} 页上限。", "unsupported")
        seen_pages.add(toc_url)
        if toc_url == actual_url:
            toc_doc, toc_actual, toc_html = parsed, actual_url, raw_html
        else:
            if interval > 0:
                time.sleep(min(interval, 5.0))
            toc_doc, toc_actual, toc_html = _source_page(definition, toc_url, headers=src_headers)  # 分页使用相同范围。
        rows = evaluate_rule(toc_rules["chapterList"], toc_doc, many=True, current_url=toc_actual, raw_html=toc_html)
        for node in rows:
            if toc_rules.get("isVolume") and _safe_optional_rule(toc_rules["isVolume"], node, current_url=toc_actual, raw_html=toc_html):
                continue
            ch_title = evaluate_rule(toc_rules["chapterName"], node, current_url=toc_actual, raw_html=toc_html)
            ch_href = evaluate_rule(toc_rules["chapterUrl"], node, current_url=toc_actual, raw_html=toc_html)
            if not ch_title or not ch_href:
                continue
            ch_link = web_url(ch_href, toc_actual)
            if ch_link in seen_chapters:
                continue
            seen_chapters.add(ch_link)
            clean_title = re.sub(r"\s*\[(?:免费|VIP)\]|[📝🔒]", "", ch_title, flags=re.I).strip()
            chapters.append({"order": len(chapters) + 1, "url": ch_link, "title": clean_title[:120]})
        next_toc = _safe_optional_rule(toc_rules.get("nextTocUrl", ""), toc_doc, current_url=toc_actual, raw_html=toc_html)
        toc_url = web_url(next_toc, toc_actual) if next_toc else ""
    if not chapters:
        raise BookSourceError("未能从目录页解析到任何章节，书源可能已失效。", "unsupported")
    return {
        "book_url": target_url,
        "title": title[:120],
        "author": author[:80],
        "synopsis": synopsis[:500],
        "book_status": book_status,
        "cover_url": cover_url,
        "chapters": chapters,
    }


def _bs_detect_cover_mime(data):
    if not data or len(data) < 12:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _bs_cache_subscription_cover(db, document_id, cover_url, headers=None):
    """下载书源详情页声明的封面图并离线缓存在本机，任何失败静默忽略且绝不覆盖用户自定义封面。"""
    if not document_id or not cover_url:
        return
    try:
        db.execute("""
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
            )
        """)
        existing = db.execute(
            "SELECT source_kind FROM document_covers WHERE document_id = ?", (document_id,),
        ).fetchone()
        if existing is not None and existing["source_kind"] in ("custom", "book_source"):
            return
        doc_row = db.execute(
            "SELECT text_hash FROM source_documents WHERE document_id = ?", (document_id,),
        ).fetchone()
        if doc_row is None:
            return
        raw_bytes, _charset, _ctype, _final = _http_fetch_bytes(
            cover_url, max_bytes=2 * 1024 * 1024, timeout=6, headers=headers, attempts=1,
        )
        mime = _bs_detect_cover_mime(raw_bytes)
        if not mime:
            return
        with db:
            db.execute("""
                INSERT INTO document_covers (
                    document_id, snapshot_hash, source_kind, media_type, image_bytes,
                    image_sha256, width, height, updated_at
                ) VALUES (?, ?, 'book_source', ?, ?, ?, NULL, NULL, ?)
                ON CONFLICT (document_id) DO UPDATE SET
                    snapshot_hash = excluded.snapshot_hash,
                    source_kind = excluded.source_kind,
                    media_type = excluded.media_type,
                    image_bytes = excluded.image_bytes,
                    image_sha256 = excluded.image_sha256,
                    updated_at = excluded.updated_at
                WHERE document_covers.source_kind != 'custom'
            """, (
                document_id, doc_row["text_hash"], mime,
                sqlite3.Binary(raw_bytes), hashlib.sha256(raw_bytes).hexdigest(), now_iso(),
            ))
    except Exception:
        pass


def _fetch_chapter_content(definition, chapter_url, expected_title, interval=0.0, *, pacer=None):  # 下载一个章节的完整正文。
    rules = definition["ruleContent"]
    src_headers = _parse_source_headers(definition.get("header")) or None
    url = chapter_url
    seen = set()
    pages = 0
    chunks = []
    while url:
        if url in seen or pages >= MAX_CHAPTER_PAGES:
            break
        seen.add(url)
        pages += 1
        if pacer is None and pages > 1 and interval > 0:
            time.sleep(min(interval, 5.0))
        doc, actual_url, raw_html = _source_page(definition, url, headers=src_headers, pacer=pacer)  # 正文沿用确认的站点。
        if rules.get("title"):
            found_title = _safe_optional_rule(rules["title"], doc, current_url=actual_url, raw_html=raw_html)
            if found_title and normalize_title(found_title) != normalize_title(expected_title):
                raise BookSourceError("抓取到的章节标题与目录不匹配，已停止写入。", "mismatch")
        raw_val = evaluate_rule(rules["content"], doc, current_url=actual_url, raw_html=raw_html)
        # 如果是 HTML 片段则再经 DomNode 清理脚本/样式并分段。
        if isinstance(raw_val, str) and "<" in raw_val and ">" in raw_val:
            text = parse_html_dom(raw_val).get_text("\n", strip=True)
        else:
            lines = [line.strip() for line in str(raw_val).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
            text = "\n".join(line for line in lines if line)
        if not text:
            raise BookSourceError("书源正文规则未提取到文字，已停止保存本章。", "empty_content")
        if re.search(
            r"登录后(?:阅读|查看)|订阅后阅读|购买本章|开通.?VIP|SVIP|验证码|访问过于频繁",
            text, re.I,
        ):
            raise BookSourceError("章节页面提示登录验证或访问受限，已停止下载。", "access_denied")
        if re.search(r"[\ue000-\uf8ff\U000f0000-\U0010ffff]", text):
            raise BookSourceError("章节包含未解码的私用区字体字符，拒绝保存损坏正文。", "unsupported")
        if "\ufffd" in text:
            raise BookSourceError("章节包含乱码替换字符，拒绝保存损坏正文。", "unsupported")
        if re.search(r"本章未完|本页未完|仅供试读|试读结束", text) and not rules.get("nextContentUrl"):
            raise BookSourceError("章节仅为试读节选或缺少分页规则，未保存不完整正文。", "incomplete")
        chunks.append(text)
        nxt = _safe_optional_rule(rules.get("nextContentUrl", ""), doc, current_url=actual_url, raw_html=raw_html)
        url = web_url(nxt, actual_url) if nxt else ""
    return "\n".join(chunks)


# ---------------------------------------------------------------------------
# Subscriptions & Immutable Snapshot Commit into Subtext Library (INV-01)
# ---------------------------------------------------------------------------

def _subscription_row_to_dict(row):
    return {
        "sub_id": row["sub_id"],
        "source_id": row["source_id"],
        "source_name": row["source_name"],
        "catalog_only": row["sync_status"] == "catalog" or (  # 读取目录失败也保留订阅类型。
            "source_definition" in row.keys() and _source_capability(json.loads(row["source_definition"])) == "catalog"  # 兼容静态导入的目录书源。
        ),
        "book_url": row["book_url"],
        "title": row["title"],
        "author": row["author"],
        "synopsis": row["synopsis"],
        "book_status": row["book_status"],
        "remote_chapters": row["remote_chapters"],
        "downloaded_chapters": row["downloaded_chapters"],
        "sync_status": row["sync_status"],
        "last_error": row["last_error"],
        "document_id": row["document_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "last_sync_at": row["last_sync_at"],
    }


def list_subscriptions(db):
    prepare_book_source_tables(db)
    rows = db.execute("""
        SELECT s.*, src.name AS source_name, src.definition_json AS source_definition
        FROM book_subscriptions s
        JOIN book_sources src ON src.source_id = s.source_id
        ORDER BY s.updated_at DESC, s.created_at DESC
    """).fetchall()
    return [_subscription_row_to_dict(r) for r in rows]


def delete_subscription(db, sub_id):
    prepare_book_source_tables(db)
    with db:
        cur = db.execute("DELETE FROM book_subscriptions WHERE sub_id = ?", (sub_id,))
        if not cur.rowcount:
            raise BookSourceError("找不到要移除的订阅记录。", "invalid")
    return {"deleted": True}


def _normalize_heading_cmp(text):
    """归约空白与全半角标点，仅用于检测书源正文首行是否与章节标题完全重复。"""
    trans = str.maketrans("（）【】《》：:，,。！？　", "()[]<>::,,。!? ")
    return re.sub(r"\s+", "", (text or "").translate(trans)).strip().lower()


def _strip_heading_parens(norm_text):
    """去掉章节标题末尾常见括号附注（如求月票、感谢打赏）后比较主体标题。"""
    return re.sub(r"\([^()]*\)$", "", norm_text).strip()


def _strip_duplicate_chapter_heading(ch_title, content):
    """若书源抓取的正文首行已重复包含章节标题，剔除重复首行避免阅读时双标题。"""
    body = (content or "").lstrip("\r\n")
    if not body or not ch_title:
        return body
    norm_title = _normalize_heading_cmp(ch_title)
    if not norm_title:
        return body
    lines = body.splitlines()
    first_idx = next((idx for idx, line in enumerate(lines) if line.strip()), None)
    if first_idx is None:
        return body
    norm_first = _normalize_heading_cmp(lines[first_idx])
    is_dup = norm_first == norm_title
    if not is_dup:
        core_title = _strip_heading_parens(norm_title)
        core_first = _strip_heading_parens(norm_first)
        if len(core_title) >= 4 and core_first == core_title:
            is_dup = True
    if is_dup:
        rest = "\n".join(lines[first_idx + 1:]).lstrip("\r\n")
        return rest
    return body


def carry_forward_append_only_snapshot(db, prev_doc_id, new_doc_id):
    """追更增量追加章节时（新快照完整保留旧快照前缀，所有旧码点坐标与引文哈希 100% 恒等）：
    将阅读进度、书签、批注、AI 研究会话与历史轮次、知识图谱、已扫覆盖区间、Wiki 知识卡等资产
    原子迁移到新快照，并在安全前提下清理已替代的旧快照，避免书库分裂为两本书，同时支持断点续提问与断点续画谱。
    """
    if not prev_doc_id or not new_doc_id or prev_doc_id == new_doc_id:
        return False
    prev_row = db.execute(
        "SELECT document_id, normalized_text, text_hash, char_count FROM source_documents WHERE document_id = ?",
        (prev_doc_id,),
    ).fetchone()
    new_row = db.execute(
        "SELECT document_id, normalized_text, text_hash, char_count FROM source_documents WHERE document_id = ?",
        (new_doc_id,),
    ).fetchone()
    if prev_row is None or new_row is None:
        return False
    prev_text = prev_row["normalized_text"] or ""
    new_text = new_row["normalized_text"] or ""
    # 严守 INV-01 / INV-04：仅当新快照是旧快照的严格前缀追加（旧偏移 100% 恒等）才执行无损迁移
    if not prev_text or len(new_text) < len(prev_text) or not new_text.startswith(prev_text):
        return False

    new_hash = new_row["text_hash"]
    new_len = int(new_row["char_count"] or len(new_text))
    existing_tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }

    def _cols(tbl):
        if tbl not in existing_tables:
            return set()
        return {c[1] for c in db.execute(f"PRAGMA table_info({tbl})")}

    # 1) 单文档唯一键表：先清掉新文档上可能刚生成的空白默认记录，再迁移旧记录
    for unique_tbl in ("reading_positions", "book_profiles", "book_guide_settings", "book_lookup_settings"):
        cols = _cols(unique_tbl)
        if "document_id" in cols and db.execute(
            f"SELECT 1 FROM {unique_tbl} WHERE document_id = ? LIMIT 1", (prev_doc_id,)
        ).fetchone():
            db.execute(f"DELETE FROM {unique_tbl} WHERE document_id = ?", (new_doc_id,))
            if "snapshot_hash" in cols:
                db.execute(
                    f"UPDATE {unique_tbl} SET document_id = ?, snapshot_hash = ? WHERE document_id = ?",
                    (new_doc_id, new_hash, prev_doc_id),
                )
            else:
                db.execute(
                    f"UPDATE {unique_tbl} SET document_id = ? WHERE document_id = ?",
                    (new_doc_id, prev_doc_id),
                )

    # 2) AI 研究会话：迁移至新快照，并将全书范围会话的 scope_end 延展至新正文末尾（支持断点续提问）
    rs_cols = _cols("research_sessions")
    if "document_id" in rs_cols:
        if "snapshot_hash" in rs_cols:
            db.execute(
                "UPDATE research_sessions SET document_id = ?, snapshot_hash = ? WHERE document_id = ?",
                (new_doc_id, new_hash, prev_doc_id),
            )
        else:
            db.execute(
                "UPDATE research_sessions SET document_id = ? WHERE document_id = ?",
                (new_doc_id, prev_doc_id),
            )
        if "scope_kind" in rs_cols and "scope_end" in rs_cols:
            db.execute(
                "UPDATE research_sessions SET scope_end = ? WHERE document_id = ? AND scope_kind = 'full_book'",
                (new_len, new_doc_id),
            )

    # 3) 历史研究轮次、阅读书签/批注/收藏、知识图谱、已扫区间、Wiki、封面与用量记录统一无损迁移
    migrate_tables = (
        "research_turns",
        "research_turn_feedback",
        "reading_bookmarks",
        "reading_annotations",
        "document_covers",
        "chapter_guides",
        "quick_lookup_cache",
        "passage_studies",
        "saved_passage_studies",
        "knowledge_assessments",
        "knowledge_builds",
        "knowledge_entities",
        "knowledge_assertions",
        "knowledge_identity_revisions",
        "knowledge_evidence_links",
        "knowledge_relationships",
        "knowledge_events",
        "knowledge_identity_links",
        "knowledge_rule_flags",
        "knowledge_state_ledger",
        "knowledge_scan_ranges",
        "knowledge_graph_blueprints",
        "knowledge_chapter_signals",
        "topic_maps",
        "wiki_card_snapshots",
        "llm_wiki_pages",
        "llm_wiki_page_revisions",
        "llm_wiki_links",
        "research_topics",
        "research_topic_items",
        "ai_usage_records",
        "stylistics_computations",
        "study_group_works",
        "external_reference_links",
    )
    for tbl in migrate_tables:
        cols = _cols(tbl)
        if "document_id" not in cols:
            continue
        if "snapshot_hash" in cols:
            db.execute(
                f"UPDATE {tbl} SET document_id = ?, snapshot_hash = ? WHERE document_id = ?",
                (new_doc_id, new_hash, prev_doc_id),
            )
        else:
            db.execute(
                f"UPDATE {tbl} SET document_id = ? WHERE document_id = ?",
                (new_doc_id, prev_doc_id),
            )

    def rebind_diagram_anchors(item):
        if isinstance(item, list):
            for value in item:
                rebind_diagram_anchors(value)
        elif isinstance(item, dict):
            if item.get("document_id") == prev_doc_id and item.get("source_kind") != "reference":
                item["document_id"] = new_doc_id
                if item.get("snapshot_hash") == prev_row["text_hash"]:
                    item["snapshot_hash"] = new_hash
            for value in item.values():
                rebind_diagram_anchors(value)

    for table, key, column in (
        ("research_turns", "turn_id", "diagrams_json"),
        ("topic_maps", "map_id", "map_json"),
        ("topic_maps", "map_id", "analysis_json"),
    ):
        if column not in _cols(table):
            continue
        for row in db.execute(f"SELECT {key}, {column} FROM {table} WHERE document_id = ?", (new_doc_id,)).fetchall():
            try:
                payload = json.loads(row[column])
            except (TypeError, ValueError):
                continue
            rebind_diagram_anchors(payload)
            db.execute(f"UPDATE {table} SET {column} = ? WHERE {key} = ?",
                       (json.dumps(payload, ensure_ascii=False), row[key]))

    # 4) 若旧快照未被跨版本对读（edition_alignments）显式引用，则清理已替代的旧快照，保持书库单本干净；
    #    同时将旧快照的语义切片挂靠到新文档 ID（保留原 snapshot_hash），供新快照建索引时按 chunk_hash 无损复用前序章节向量。
    has_alignment = False
    if "edition_alignments" in existing_tables:
        has_alignment = bool(db.execute(
            "SELECT 1 FROM edition_alignments WHERE left_document_id = ? OR right_document_id = ? LIMIT 1",
            (prev_doc_id, prev_doc_id),
        ).fetchone())
    if not has_alignment:
        if "semantic_indices" in existing_tables and "semantic_chunks" in existing_tables:
            db.execute("UPDATE semantic_indices SET document_id = ? WHERE document_id = ?", (new_doc_id, prev_doc_id))
            db.execute("UPDATE semantic_chunks SET document_id = ? WHERE document_id = ?", (new_doc_id, prev_doc_id))
        if "document_chapters" in existing_tables:
            db.execute("DELETE FROM document_chapters WHERE document_id = ?", (prev_doc_id,))
        db.execute("DELETE FROM source_documents WHERE document_id = ?", (prev_doc_id,))
    return True


def _commit_subscription_snapshot(db, sub_row):
    """将已下载章节汇总为规范化文本并作为新的不可变原文快照提交至 source_documents（INV-01）。"""
    rows = db.execute("""
        SELECT chapter_order, title, content
        FROM book_subscription_chapters
        WHERE sub_id = ?
        ORDER BY chapter_order ASC
    """, (sub_row["sub_id"],)).fetchall()
    contiguous = []
    for row in rows:
        if not row["content"]:
            break
        contiguous.append(row)
    if not contiguous:
        return None
    parts = []
    chapters_meta = []
    offset = 0
    header = sub_row["title"]
    if sub_row["author"]:
        header = f"{sub_row['title']}\n作者：{sub_row['author']}"
    parts.append(header)
    offset += len(header)
    for row in contiguous:
        prefix = "\n\n"
        offset += len(prefix)
        ch_start = offset
        ch_title = row["title"].strip()
        ch_body = _strip_duplicate_chapter_heading(ch_title, row["content"])
        ch_block = f"{ch_title}\n\n{ch_body}" if ch_body else ch_title
        parts.append(prefix + ch_block)
        chapters_meta.append((ch_start, ch_title[:120], 1))
        offset += len(ch_block)
    normalized_text = "".join(parts)
    raw_bytes = normalized_text.encode("utf-8")
    original_hash = hashlib.sha256(raw_bytes).hexdigest()
    text_hash = sha256_str(normalized_text)
    safe_name = re.sub(r'[\\/:*?"<>|]+', "_", sub_row["title"]).strip() or "订阅作品"
    filename = f"{safe_name}.txt"

    # 若内容未变化且已有相同快照则直接复用。
    existing = db.execute(
        "SELECT document_id, title, filename, char_count, imported_at FROM source_documents WHERE filename = ? AND original_hash = ?",
        (filename, original_hash),
    ).fetchone()
    if existing is not None:
        doc_summary = {**dict(existing), "format": "txt"}
        with db:
            db.execute(
                "UPDATE book_subscriptions SET document_id = ?, updated_at = ? WHERE sub_id = ?",
                (existing["document_id"], now_iso(), sub_row["sub_id"]),
            )
        return doc_summary

    prev_doc_id = sub_row["document_id"] if "document_id" in sub_row.keys() else None
    document_id = uuid4().hex
    imported_at = datetime.now(timezone.utc).isoformat()
    carried = False
    old_chapters = 0
    old_hash = None
    if prev_doc_id:
        old_chapters = db.execute("SELECT COUNT(*) FROM document_chapters WHERE document_id=?", (prev_doc_id,)).fetchone()[0]
        old_row = db.execute("SELECT text_hash FROM source_documents WHERE document_id=?", (prev_doc_id,)).fetchone()
        old_hash = old_row[0] if old_row else None
    with db:
        db.execute("""
            INSERT INTO source_documents (
                document_id, title, filename, encoding, original_bytes, original_hash,
                normalized_text, text_hash, normalization_version, char_count, imported_at
            ) VALUES (?, ?, ?, 'UTF-8', ?, ?, ?, ?, 1, ?, ?)
        """, (
            document_id, sub_row["title"], filename, raw_bytes, original_hash,
            normalized_text, text_hash, len(normalized_text), imported_at,
        ))
        db.executemany(
            "INSERT INTO document_chapters (document_id, start_offset, title, level) VALUES (?, ?, ?, ?)",
            ((document_id, s, t, lv) for s, t, lv in chapters_meta),
        )
        db.execute(
            "UPDATE book_subscriptions SET document_id = ?, updated_at = ? WHERE sub_id = ?",
            (document_id, now_iso(), sub_row["sub_id"]),
        )
        # 续传/追更生成新快照时：
        # 1) 若新快照完整保留旧快照前缀（追更追加新章），无损迁移全部研究会话、知识图谱、已扫区间、批注与阅读进度，并清理旧重复快照；
        # 2) 若上游修订了旧章导致前缀变化，仅继承阅读进度并按 INV-01 保留含研究资产的旧快照。
        if prev_doc_id and prev_doc_id != document_id:
            carried = carry_forward_append_only_snapshot(db, prev_doc_id, document_id)
            if not carried:
                existing_tables = {
                    r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                }
                if "reading_positions" in existing_tables:
                    prev_pos = db.execute(
                        "SELECT page_start, offset FROM reading_positions WHERE document_id = ?",
                        (prev_doc_id,),
                    ).fetchone()
                    if prev_pos and 0 <= prev_pos["offset"] < len(normalized_text):
                        db.execute("""
                            INSERT INTO reading_positions (document_id, snapshot_hash, page_start, offset)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(document_id) DO NOTHING
                        """, (document_id, text_hash, min(prev_pos["page_start"], prev_pos["offset"]), prev_pos["offset"]))

                has_assets = False
                for tbl, col in (
                    ("reading_annotations", "document_id"),
                    ("reading_bookmarks", "document_id"),
                    ("passage_studies", "document_id"),
                    ("research_turns", "document_id"),
                    ("knowledge_entities", "document_id"),
                    ("wiki_card_snapshots", "document_id"),
                    ("llm_wiki_pages", "document_id"),
                    ("research_topics", "document_id"),
                ):
                    if tbl in existing_tables and db.execute(
                        f"SELECT 1 FROM {tbl} WHERE {col} = ? LIMIT 1", (prev_doc_id,)
                    ).fetchone():
                        has_assets = True
                        break
                if not has_assets and "edition_alignments" in existing_tables:
                    if db.execute(
                        "SELECT 1 FROM edition_alignments WHERE left_document_id = ? OR right_document_id = ? LIMIT 1",
                        (prev_doc_id, prev_doc_id),
                    ).fetchone():
                        has_assets = True

                if not has_assets:
                    if "semantic_chunks_fts" in existing_tables and "semantic_chunks" in existing_tables:
                        sem_cols = {r[1] for r in db.execute("PRAGMA table_info(semantic_chunks)").fetchall()}
                        if "chunk_seq" in sem_cols:
                            db.execute(
                                "DELETE FROM semantic_chunks_fts WHERE rowid IN (SELECT chunk_seq FROM semantic_chunks WHERE document_id = ?)",
                                (prev_doc_id,),
                            )
                    for dep_tbl in (
                        "document_chapters",
                        "reading_positions",
                        "book_guide_settings",
                        "chapter_guides",
                        "document_reference_links",
                        "document_reference_index_state",
                        "document_covers",
                        "book_lookup_settings",
                        "quick_lookup_cache",
                        "research_sessions",
                        "study_group_works",
                        "external_reference_links",
                        "semantic_chunks",
                        "semantic_indices",
                        "book_profiles",
                        "llm_wiki_links",
                        "llm_wiki_page_revisions",
                        "llm_wiki_pages",
                    ):
                        if dep_tbl in existing_tables:
                            db.execute(f"DELETE FROM {dep_tbl} WHERE document_id = ?", (prev_doc_id,))
                    db.execute("DELETE FROM source_documents WHERE document_id = ?", (prev_doc_id,))

    doc_summary = {
        "document_id": document_id,
        "title": sub_row["title"],
        "filename": filename,
        "encoding": "UTF-8",
        "char_count": len(normalized_text),
        "imported_at": imported_at,
        "format": "txt",
    }
    if carried and old_hash != text_hash and len(chapters_meta) > old_chapters:
        doc_summary["append_event"] = {
            "document_id": document_id, "old_document_id": prev_doc_id, "old_snapshot_hash": old_hash,
            "new_chapters": len(chapters_meta) - old_chapters, "first_chapter": old_chapters + 1,
            "scope_start": chapters_meta[old_chapters][0],
        }
    # 下载完成写入快照后立即判定并固化书籍类型标识（小说 / 传记纪实 / 思想专著等）
    _compute_fn = globals().get("compute_book_profile")
    if _compute_fn is None:
        try:
            from book_profiler import compute_book_profile as _compute_fn
        except ImportError:
            _compute_fn = None
    if _compute_fn is not None:
        try:
            prof = _compute_fn(db, document_id)
            if prof is not None:
                doc_summary.update({
                    "primary_genre": prof["primary_genre"],
                    "primary_genre_label": prof["primary_genre_label"],
                    "short_genre_label": prof["short_genre_label"],
                    "graph_mode": prof["graph_mode"],
                    "graph_tab_label": prof["graph_tab_label"],
                })
        except Exception:
            pass
    return doc_summary


def _adaptive_chapter_downloads(definition, chapters, interval, limit, stop_event, report, *, record_cooldown=None):
    pending = deque(chapters)
    pacer = DownloadRequestPacer(interval, stop_event)
    width = 1
    streak = 0
    retries = {}
    deadline = 0.0

    def fetch(chapter):
        try:
            return _fetch_chapter_content(definition, chapter["chapter_url"], chapter["title"], pacer=pacer)
        except BookSourceError:
            pacer.batch_stopped.set()
            raise

    if not pending:
        return
    with ThreadPoolExecutor(max_workers=min(limit, len(pending))) as workers:
        while pending:
            pacer.batch_stopped.clear()
            if not pacer.wait(deadline):
                return
            batch = [pending.popleft() for _ in range(min(width, len(pending)))]
            report(f"{batch[0]['title']} · {len(batch)} 路下载")
            failures = []
            futures = {workers.submit(fetch, chapter): chapter for chapter in batch}
            for future in as_completed(futures):
                chapter = futures[future]
                try:
                    content = future.result()
                except BookSourceError as error:
                    failures.append((chapter, error))
                else:
                    yield chapter, content, None
            limited = [(ch, err) for ch, err in failures if err.code == "rate_limited"]
            delay = max(2 * interval, 1)
            for chapter, error in limited:
                key = chapter["chapter_order"]
                retries[key] = retries.get(key, 0) + 1
                delay = max(delay, error.retry_after or 0, 2 ** retries[key])
            if limited and record_cooldown is not None:
                record_cooldown(delay)
            if stop_event and stop_event.is_set():
                return
            fatal = next(((ch, err) for ch, err in failures if err.code not in {"rate_limited", "batch_stopped"}), None)
            if fatal:
                yield fatal[0], None, fatal[1]
                return
            if limited:
                width = 1
                streak = 0
                pacer.interval = min(120, max(1, 2 * pacer.interval))
                exhausted = next((ch for ch, _ in limited if retries[ch["chapter_order"]] > 2), None)
                if exhausted or delay > MAX_AUTO_RETRY_WAIT:
                    yield exhausted or limited[0][0], None, BookSourceError(
                        "书源持续限流或要求较长等待，已暂停并保留下载进度。请稍后续传。", "rate_limited",
                    )
                    return
                pending.extendleft(ch for ch, _ in sorted(failures, key=lambda item: item[0]["chapter_order"], reverse=True))
                deadline = time.monotonic() + delay
                report(f"书源限流，等待 {int(delay + 0.999)} 秒后单路续传…")
            elif not failures:
                streak += len(batch)
                if streak >= 3:
                    width = min(limit, width + 1)
                    pacer.interval = max(interval, pacer.interval / 2)
                    streak = 0


def sync_subscription(db, source_id=None, book_url=None, sub_id=None, *,
                      fallback_title="", fallback_author="", fallback_synopsis="",
                      stop_event=None, emit_progress=None, max_chapters=None, resume_saved=False):
    """创建或续传订阅下载，逐章持久化支持断点续传，最后写入不可变快照。"""
    prepare_book_source_tables(db)
    if sub_id:
        sub_row = db.execute("SELECT * FROM book_subscriptions WHERE sub_id = ?", (sub_id,)).fetchone()
        if sub_row is None:
            raise BookSourceError("找不到对应的订阅记录。", "invalid")
        src_row = db.execute("SELECT * FROM book_sources WHERE source_id = ?", (sub_row["source_id"],)).fetchone()
        if src_row is None or not src_row["enabled"]:
            raise BookSourceError("该订阅绑定的书源已被移除或停用。", "invalid")
        target_url = sub_row["book_url"]
    else:
        src_row = db.execute("SELECT * FROM book_sources WHERE source_id = ? AND enabled = 1", (source_id,)).fetchone()
        if src_row is None:
            raise BookSourceError("所选书源不存在或已停用。", "invalid")
        target_url = web_url(book_url, src_row["base_url"])
        sub_row = db.execute(
            "SELECT * FROM book_subscriptions WHERE source_id = ? AND book_url = ?",
            (src_row["source_id"], target_url),
        ).fetchone()

    if src_row["download_retry_at"] > time.time():
        raise BookSourceError("书源限流等待期尚未结束，已保留下载进度。请稍后续传。", "rate_limited")

    def record_cooldown(delay):
        with db:
            db.execute("UPDATE book_sources SET download_retry_at=MAX(download_retry_at, ?) WHERE source_id=?",
                       (time.time() + delay, src_row["source_id"]))

    definition = json.loads(src_row["definition_json"])
    capability = _source_capability(definition)  # 按书源配置运行订阅。
    if capability == "search":  # 仅搜书结果没有可用目录。
        raise BookSourceError("此书源仅配置了搜书规则，缺少可用于追更的目录规则。", "unsupported")  # 保留搜书入口。
    catalog_only = capability == "catalog"  # 目录源只能检查章节更新。
    interval = float(src_row["request_interval_seconds"] or DEFAULT_REQUEST_INTERVAL)

    if emit_progress:
        emit_progress({
            "stage": "directory",
            "title": fallback_title or (sub_row["title"] if sub_row else "订阅作品"),
            "downloaded": 0,
            "total": 0,
            "chapter_title": "正在获取书籍目录…",
        })

    saved_count = 0
    if resume_saved and sub_row is not None and not catalog_only:  # 目录订阅每次拉取新目录。
        saved_count = db.execute(
            "SELECT COUNT(*) FROM book_subscription_chapters WHERE sub_id=?", (sub_row["sub_id"],)
        ).fetchone()[0]
    if saved_count:
        info = dict(sub_row)
    else:
        try:
            info = _fetch_book_info_and_toc(
                definition,
                src_row["base_url"],
                target_url,
                interval=0.0,
                fallback_title=fallback_title or (sub_row["title"] if sub_row else ""),
                fallback_author=fallback_author or (sub_row["author"] if sub_row else ""),
                fallback_synopsis=fallback_synopsis or (sub_row["synopsis"] if sub_row else ""),
            )
        except BookSourceError as error:
            if error.code == "rate_limited":
                record_cooldown(max(interval * 2, error.retry_after or 0, 1))
            if sub_row is not None:
                with db:
                    db.execute("UPDATE book_subscriptions SET sync_status=?, last_error=?, updated_at=? WHERE sub_id=?",
                               (error.code, str(error), now_iso(), sub_row["sub_id"]))
            raise
    now = now_iso()
    if sub_row is None:
        active_sub_id = uuid4().hex
        with db:
            db.execute("""
                INSERT INTO book_subscriptions (
                    sub_id, source_id, book_url, title, author, synopsis, book_status,
                    remote_chapters, downloaded_chapters, sync_status, last_error,
                    document_id, created_at, updated_at, last_sync_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'running', NULL, NULL, ?, ?, NULL)
            """, (
                active_sub_id, src_row["source_id"], info["book_url"], info["title"],
                info["author"], info["synopsis"], info["book_status"],
                len(info["chapters"]), now, now,
            ))
    else:
        active_sub_id = sub_row["sub_id"]
        with db:
            db.execute("""
                UPDATE book_subscriptions
                SET title = ?, author = ?, synopsis = ?, book_status = ?,
                    remote_chapters = ?, sync_status = 'running', last_error = NULL, updated_at = ?
                WHERE sub_id = ?
            """, (
                info["title"], info["author"], info["synopsis"], info["book_status"],
                saved_count or len(info["chapters"]), now, active_sub_id,
            ))

    ctl.emit("resume_fields", sub_id=active_sub_id)

    if not saved_count:
        # 合并目录，保留已下载章节的既有内容以实现断点续传。
        existing_by_url = {
            r["chapter_url"]: (r["content"], r["content_hash"], r["downloaded_at"])
            for r in db.execute(
                "SELECT chapter_url, content, content_hash, downloaded_at FROM book_subscription_chapters WHERE sub_id = ?",
                (active_sub_id,),
            ).fetchall()
        }
        with db:
            db.execute("DELETE FROM book_subscription_chapters WHERE sub_id = ?", (active_sub_id,))
            for ch in info["chapters"]:
                prev = existing_by_url.get(ch["url"])
                db.execute("""
                    INSERT INTO book_subscription_chapters (
                        sub_id, chapter_order, chapter_url, title, content, content_hash, last_error, downloaded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                """, (
                    active_sub_id, ch["order"], ch["url"], ch["title"],
                    prev[0] if prev else None, prev[1] if prev else None, prev[2] if prev else None,
                ))
            if catalog_only:  # 与目录一起提交检查状态，避免中断时提前消耗新增记录。
                db.execute("UPDATE book_subscriptions SET sync_status='catalog', last_error=NULL, last_sync_at=?, updated_at=? WHERE sub_id=?", (now, now, active_sub_id))  # 通过订阅主键定位。

    if catalog_only:  # 目录验证通过的来源支持追更提醒。
        new_chapters = sum(ch["url"] not in existing_by_url for ch in info["chapters"]) if sub_row else 0  # 初次订阅建立基线。
        final_row = db.execute("SELECT s.*, src.name AS source_name FROM book_subscriptions s JOIN book_sources src ON src.source_id=s.source_id WHERE s.sub_id=?", (active_sub_id,)).fetchone()  # 回传实际落库状态。
        return {"subscription": _subscription_row_to_dict(final_row), "document": None, "partial": False, "new_chapters": new_chapters}  # 每次返回新增章节数。

    total_chapters = saved_count or len(info["chapters"])
    missing = db.execute("""
        SELECT chapter_order, chapter_url, title
        FROM book_subscription_chapters
        WHERE sub_id = ? AND (content IS NULL OR content = '')
        ORDER BY chapter_order ASC
    """, (active_sub_id,)).fetchall()
    downloaded_count = total_chapters - len(missing)

    if max_chapters is not None:
        missing = missing[:max(0, int(max_chapters))]

    def report(label):
        if emit_progress:
            emit_progress({
                "stage": "downloading", "title": info["title"],
                "downloaded": downloaded_count, "total": total_chapters, "chapter_title": label,
            })

    try:
        for ch, content, error in _adaptive_chapter_downloads(
            definition, missing, interval, src_row["download_parallelism_limit"], stop_event, report,
            record_cooldown=record_cooldown,
        ):
            if error:
                with db:
                    db.execute(
                        "UPDATE book_subscription_chapters SET last_error = ? WHERE sub_id = ? AND chapter_order = ?",
                        (str(error), active_sub_id, ch["chapter_order"]),
                    )
                raise error
            with db:
                db.execute("""
                    UPDATE book_subscription_chapters
                    SET content = ?, content_hash = ?, last_error = NULL, downloaded_at = ?
                    WHERE sub_id = ? AND chapter_order = ?
                """, (content, sha256_str(content), now_iso(), active_sub_id, ch["chapter_order"]))
                downloaded_count += 1
                db.execute(
                    "UPDATE book_subscriptions SET downloaded_chapters = ?, updated_at = ? WHERE sub_id = ?",
                    (downloaded_count, now_iso(), active_sub_id),
                )
    except BookSourceError as error:
        sub_now = db.execute("SELECT * FROM book_subscriptions WHERE sub_id = ?", (active_sub_id,)).fetchone()
        doc = _commit_subscription_snapshot(db, sub_now) if downloaded_count > 0 else None
        with db:
            db.execute("""
                UPDATE book_subscriptions
                SET downloaded_chapters = ?, sync_status = ?, last_error = ?, updated_at = ?
                WHERE sub_id = ?
            """, (downloaded_count, error.code, str(error), now_iso(), active_sub_id))
        if doc is None:
            raise
        final_row = db.execute("""
            SELECT s.*, src.name AS source_name
            FROM book_subscriptions s JOIN book_sources src ON src.source_id = s.source_id
            WHERE s.sub_id = ?
        """, (active_sub_id,)).fetchone()
        return {"subscription": _subscription_row_to_dict(final_row), "document": doc, "partial": True, "error": str(error)}

    sub_now = db.execute("SELECT * FROM book_subscriptions WHERE sub_id = ?", (active_sub_id,)).fetchone()
    doc = _commit_subscription_snapshot(db, sub_now) if downloaded_count > 0 else None
    if doc and info.get("cover_url"):
        _bs_cache_subscription_cover(
            db, doc["document_id"], info["cover_url"],
            headers=_parse_source_headers(definition.get("header")) or None,
        )
    cancelled = stop_event is not None and stop_event.is_set()
    final_status = (
        "paused" if cancelled
        else "completed" if (downloaded_count == total_chapters and info["book_status"] == "completed")
        else "idle"
    )
    with db:
        db.execute("""
            UPDATE book_subscriptions
            SET downloaded_chapters = ?, sync_status = ?, last_error = NULL,
                last_sync_at = ?, updated_at = ?
            WHERE sub_id = ?
        """, (downloaded_count, final_status, now_iso(), now_iso(), active_sub_id))
    final_row = db.execute("""
        SELECT s.*, src.name AS source_name
        FROM book_subscriptions s JOIN book_sources src ON src.source_id = s.source_id
        WHERE s.sub_id = ?
    """, (active_sub_id,)).fetchone()
    return {
        "subscription": _subscription_row_to_dict(final_row),
        "document": doc,
        "partial": cancelled or downloaded_count < total_chapters,
    }


def book_sources_main():
    try:
        raw_line = read_agent_request()
        request = json.loads(raw_line)
        command = request["command"]
        db_path = Path(sys.argv[1])
        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            prepare_book_source_tables(db)
            if command == "list_sources":
                data = list_book_sources(db, seed_defaults=True)
            elif command == "import_sources":
                data = import_book_sources(db, request["content"])
            elif command == "book_source_repair_settings":  # 读取界面需显示的目标引擎。
                data = book_source_repair_profile(db)  # 不发起模型调用。
            elif command == "repair_sources":  # 由用户一次发起完整修复。
                data = asyncio.run(repair_book_sources(db, db_path, request["content"], request.get("approved_profile")))  # 本地规则校验通过即保存。
            elif command == "configure_source":
                data = configure_book_source(
                    db,
                    request["source_id"],
                    priority=request.get("priority"),
                    enabled=request.get("enabled"),
                    request_interval_seconds=request.get("request_interval_seconds"),
                    download_concurrency=request.get("download_concurrency"),
                )
            elif command == "delete_source":
                data = delete_book_source(db, request["source_id"])
            elif command == "search_sources":
                data = search_book_sources(
                    db,
                    request["query"],
                    page=request.get("page", 1),
                    source_id=request.get("source_id"),
                )
            elif command == "list_explore":
                data = list_source_explore(db, request["source_id"])
            elif command == "fetch_explore":
                data = fetch_source_explore(
                    db,
                    request["source_id"],
                    request["url_template"],
                    page=request.get("page", 1),
                )
            elif command == "list_subscriptions":
                data = list_subscriptions(db)
            elif command == "delete_subscription":
                data = delete_subscription(db, request["sub_id"])
            elif command == "sync_subscription":
                token = CancelToken.install()
                stopped = token.event

                def emit_progress(info):
                    ctl.emit("progress", phase=info.get("stage"), done=info.get("downloaded"), total=info.get("total"))
                    print(json.dumps({"event": "progress", **info}, ensure_ascii=True), flush=True)

                data = sync_subscription(
                    db,
                    source_id=request.get("source_id"),
                    book_url=request.get("book_url"),
                    sub_id=request.get("sub_id"),
                    fallback_title=request.get("title", ""),
                    fallback_author=request.get("author", ""),
                    fallback_synopsis=request.get("synopsis", ""),
                    stop_event=stopped,
                    emit_progress=emit_progress,
                    resume_saved=request.get("resume_saved") is True,
                )
                token.close()
                if data.get("partial") and not stopped.is_set():
                    ctl.emit("result", state="partial")
            else:
                raise BookSourceError("不支持的书源操作。", "invalid")
        reply = {"status": "success", "data": data}
    except BookSourceError as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        reply = {"status": "failure", "error": "无法完成书源操作，请检查配置与网络后重试。"}
    print(json.dumps(reply, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    if "repair_book_sources" not in globals():  # 直接运行 Python 时加载修复模块。
        import asyncio  # 内嵌桌面入口已由模型模块提供。
        from book_source_repair import book_source_repair_profile, repair_book_sources  # 导入完成后才启动命令处理。
    book_sources_main()
