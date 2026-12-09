"""通用书源解析、订阅链接导入、应用内搜书与断点续传下载单元测试。"""

import json
import asyncio  # 驱动自动修复入口。
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch  # 隔离外部模型与书源请求。

import book_sources as bs
import book_source_repair as repair  # 通过实际自动导入入口验证修复。
import corpus


class _MockSiteHandler(BaseHTTPRequestHandler):
    routes = {}

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        entry = self.routes.get(self.path)
        if entry is None:
            self.send_response(404)
            self.end_headers()
            return
        status, content_type, body = entry
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class BookSourcesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "library.sqlite3"
        self.server = HTTPServer(("127.0.0.1", 0), _MockSiteHandler)
        self.port = self.server.server_port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)  # 在线程退出后释放测试监听套接字。
        self.addCleanup(self.server.shutdown)  # 先等服务线程停止，避免 Windows 选择已关闭的套接字

        self.valid_source = {
            "bookSourceName": "测试文学书源",
            "bookSourceUrl": self.base_url,
            "bookSourceType": 0,
            "searchUrl": "/search?q={{key}}&p={{page}}",
            "ruleSearch": {
                "bookList": "div.book-item",
                "name": "a.title@text",
                "bookUrl": "a.title@href",
                "author": "span.author@text",
                "intro": "p.intro@text",
                "lastChapter": "span.latest@text",
            },
            "ruleBookInfo": {
                "name": "h1.book-title@text",
                "author": "span.book-author@text",
                "intro": "div.book-intro@text",
                "status": "span.book-status@text",
                "tocUrl": "a.toc-link@href",
            },
            "ruleToc": {
                "chapterList": "ul.chapters > li > a",
                "chapterName": "@text",
                "chapterUrl": "@href",
            },
            "ruleContent": {
                "title": "h2.ch-title@text",
                "content": "div#chapter-body@html##广告文字##",
            },
        }
        self.js_source = {
            **self.valid_source,
            "bookSourceName": "脚本不兼容书源",
            "bookSourceUrl": f"{self.base_url}/js-only",
            "ruleContent": {"content": "@js:java.getString('x')"},
        }

        _MockSiteHandler.routes = {
            "/source-bundle.json": (
                200, "application/json; charset=utf-8",
                json.dumps([self.valid_source, self.js_source], ensure_ascii=False),
            ),
            "/search?q=%E9%A3%8E%E9%9B%AA&p=1": (
                200, "text/html; charset=utf-8",
                """<html><body>
                  <div class="book-item">
                    <a class="title" href="/book/1">风雪夜归人</a>
                    <span class="author">林青</span>
                    <p class="intro">一段关于旧灯与大雪的长篇故事。</p>
                    <span class="latest">第二回 重逢</span>
                  </div>
                </body></html>""",
            ),
            "/book/1": (
                200, "text/html; charset=utf-8",
                """<html><body>
                  <h1 class="book-title">风雪夜归人</h1>
                  <span class="book-author">林青</span>
                  <span class="book-status">已完结</span>
                  <div class="book-intro">一段关于旧灯与大雪的长篇故事。</div>
                  <a class="toc-link" href="/book/1/toc">查看目录</a>
                </body></html>""",
            ),
            "/book/1/toc": (
                200, "text/html; charset=utf-8",
                """<html><body><ul class="chapters">
                  <li><a href="/book/1/ch1">第一回 初雪</a></li>
                  <li><a href="/book/1/ch2">第二回 重逢</a></li>
                </ul></body></html>""",
            ),
            "/book/1/ch1": (
                200, "text/html; charset=utf-8",
                """<html><body>
                  <h2 class="ch-title">第一回 初雪</h2>
                  <div id="chapter-body">
                    <script>alert("xss")</script>
                    <p>暮雪微落，长廊灯火摇曳。广告文字</p>
                    <p>林青推门而入，袖口尚带寒霜。</p>
                  </div>
                </body></html>""",
            ),
            "/book/1/ch2": (
                200, "text/html; charset=utf-8",
                """<html><body>
                  <h2 class="ch-title">第二回 重逢</h2>
                  <div id="chapter-body">
                    <p>三年之后大雪又至，故人相见于客舍。</p>
                  </div>
                </body></html>""",
            ),
            "/book/locked": (
                200, "text/html; charset=utf-8",
                """<html><body>
                  <h1 class="book-title">受限作品</h1>
                  <a class="toc-link" href="/book/locked/toc">目录</a>
                </body></html>""",
            ),
            "/book/locked/toc": (
                200, "text/html; charset=utf-8",
                """<html><body><ul class="chapters">
                  <li><a href="/book/locked/ch1">第一章</a></li>
                </ul></body></html>""",
            ),
            "/book/locked/ch1": (403, "text/html; charset=utf-8", "Forbidden"),
        }

    def test_subscription_url_import_search_resumable_download_and_immutable_snapshot(self):
        with closing(corpus.open_library(self.db_path)) as db:
            # 1. 通过 HTTP 订阅链接导入混合书源包：合法 CSS 书源成功导入，JS 脚本书源被清晰拒绝。
            imported = bs.import_book_sources(db, f"{self.base_url}/source-bundle.json")
            self.assertEqual(imported["total"], 2)
            self.assertEqual(imported["imported"], 1)
            self.assertEqual(len(imported["rejected"]), 1)
            self.assertIn("Java 扩展", imported["rejected"][0]["issues"][0])
            source_id = imported["sources"][0]["source_id"]

            # 2. 调低测试用请求间隔，应用内搜书。
            bs.configure_book_source(db, source_id, priority=10, enabled=True, request_interval_seconds=0.2)
            found = bs.search_book_sources(db, "风雪")
            self.assertEqual(found["errors"], [])
            self.assertEqual(len(found["books"]), 1)
            book_hit = found["books"][0]
            self.assertEqual(book_hit["title"], "风雪夜归人")
            self.assertEqual(book_hit["author"], "林青")

            # 3. 模拟只下载第 1 章后暂停（断点续传测试）。
            part1 = bs.sync_subscription(db, source_id=source_id, book_url=book_hit["book_url"], max_chapters=1)
            sub_id = part1["subscription"]["sub_id"]
            self.assertEqual(part1["subscription"]["downloaded_chapters"], 1)
            self.assertEqual(part1["subscription"]["remote_chapters"], 2)
            self.assertTrue(part1["partial"])
            doc1_id = part1["document"]["document_id"]

            page1 = corpus.read_page(db, doc1_id, 0, include_catalog=True)
            self.assertIn("暮雪微落", page1["text"])
            self.assertNotIn("alert", page1["text"])
            self.assertNotIn("广告文字", page1["text"])
            self.assertEqual([c["title"] for c in page1["catalog"]["chapters"]], ["第一回 初雪"])

            # 4. 续传剩余第 2 章 -> 创建新不可变快照（不覆盖旧快照 ID），并自动清理无个人资产的旧中间下载快照。
            with patch.object(bs, "_fetch_book_info_and_toc", side_effect=AssertionError("续传不应重新请求目录")):
                part2 = bs.sync_subscription(db, sub_id=sub_id, resume_saved=True)
            self.assertEqual(part2["subscription"]["downloaded_chapters"], 2)
            self.assertEqual(part2["subscription"]["sync_status"], "completed")
            self.assertFalse(part2["partial"])
            doc2_id = part2["document"]["document_id"]
            self.assertNotEqual(doc1_id, doc2_id)
            self.assertEqual(len(corpus.list_documents(db)), 1)

            page2 = corpus.read_page(db, doc2_id, 0, include_catalog=True)
            self.assertIn("三年之后大雪又至", page2["text"])
            self.assertEqual(
                [c["title"] for c in page2["catalog"]["chapters"]],
                ["第一回 初雪", "第二回 重逢"],
            )

            # 5. 访问 HTTP 403 / 需登录或验证页面时必须诚实报错（绝不绕过限制）。
            with self.assertRaisesRegex(bs.BookSourceError, "HTTP 403"):
                bs.sync_subscription(db, source_id=source_id, book_url=f"{self.base_url}/book/locked")

    def test_adaptive_download_expands_then_respects_rate_limit(self):
        chapters = [
            {"title": f"第 {i} 章", "chapter_order": i, "chapter_url": str(i)}
            for i in range(1, 9)
        ]
        attempts = []
        progress = []
        waits = []

        def fetch(_definition, url, _title, *, pacer):
            attempts.append(url)
            if url == "4" and attempts.count(url) == 1:
                raise bs.BookSourceError("限流", "rate_limited", retry_after=7)
            return f"正文 {url}"

        def wait(_pacer, deadline):
            if deadline:
                waits.append(deadline - bs.time.monotonic())
            return True

        with patch.object(bs, "_fetch_chapter_content", fetch), patch.object(bs.DownloadRequestPacer, "wait", wait):
            results = list(bs._adaptive_chapter_downloads({}, chapters, 0.2, 2, None, progress.append))
        self.assertTrue(any("2 路下载" in text for text in progress))
        self.assertIn("书源限流，等待 7 秒后单路续传…", progress)
        self.assertTrue(any(delay >= 6.9 for delay in waits))
        self.assertEqual(attempts.count("4"), 2)
        self.assertEqual(sorted(ch["chapter_order"] for ch, _, error in results if not error), list(range(1, 9)))

    def test_migrates_existing_download_concurrency(self):
        with closing(corpus.open_library(self.db_path)) as db:
            source = bs.import_book_sources(db, json.dumps(self.valid_source))["sources"][0]
            bs.configure_book_source(db, source["source_id"], download_concurrency=3)
            with db:
                db.execute("ALTER TABLE book_sources RENAME COLUMN download_parallelism_limit TO download_concurrency")
            self.assertEqual(bs.list_book_sources(db)[0]["download_concurrency"], 3)
            self.assertEqual(bs.configure_book_source(
                db, source["source_id"], download_concurrency=12,
            )["download_concurrency"], 12)

    def test_retry_after_is_preserved_across_download_attempts(self):
        with closing(corpus.open_library(self.db_path)) as db:
            source = bs.import_book_sources(db, json.dumps(self.valid_source))["sources"][0]
            target = f"{self.base_url}/book/1"
            with patch.object(bs, "_fetch_book_info_and_toc",
                              side_effect=bs.BookSourceError("HTTP 429", "rate_limited", retry_after=180)) as fetch:
                with self.assertRaisesRegex(bs.BookSourceError, "HTTP 429"):
                    bs.sync_subscription(db, source_id=source["source_id"], book_url=target)
                with self.assertRaisesRegex(bs.BookSourceError, "等待期尚未结束"):
                    bs.sync_subscription(db, source_id=source["source_id"], book_url=target)
                self.assertEqual(fetch.call_count, 1)

    def test_download_settings_and_snapshot_skip_unfilled_gap(self):
        with closing(corpus.open_library(self.db_path)) as db:
            source = bs.import_book_sources(db, json.dumps(self.valid_source))["sources"][0]
            self.assertEqual(source["download_concurrency"], 1)
            updated = bs.configure_book_source(db, source["source_id"], download_concurrency=12)
            self.assertEqual(updated["download_concurrency"], 12)
            part = bs.sync_subscription(db, source_id=source["source_id"], book_url=f"{self.base_url}/book/1",
                                        max_chapters=1)
            sub_id = part["subscription"]["sub_id"]
            with db:
                db.execute("UPDATE book_subscription_chapters SET content=NULL WHERE sub_id=? AND chapter_order=1", (sub_id,))
                db.execute("UPDATE book_subscription_chapters SET content='后章已下载' WHERE sub_id=? AND chapter_order=2", (sub_id,))
            sub = db.execute("SELECT * FROM book_subscriptions WHERE sub_id=?", (sub_id,)).fetchone()
            self.assertIsNone(bs._commit_subscription_snapshot(db, sub))
            self.assertEqual(db.execute(
                "SELECT content FROM book_subscription_chapters WHERE sub_id=? AND chapter_order=2", (sub_id,)
            ).fetchone()[0], "后章已下载")

    def test_xpath_and_jsonpath_selectors(self):
        dom = bs.parse_html_dom('<html><body><div class="box"><a href="/a/1">卷一</a></div></body></html>')
        self.assertEqual(bs.evaluate_rule("//div[@class='box']/a/text()", dom), "卷一")
        self.assertEqual(bs.evaluate_rule("//div[@class='box']/a/@href", dom), "/a/1")
        self.assertEqual(bs.evaluate_rule("class.box@tag.a@text", dom), "卷一")

        payload = {"data": {"items": [{"name": "甲"}, {"name": "乙"}]}}
        items = bs.evaluate_rule("$.data.items[*]", payload, many=True)
        self.assertEqual([bs.evaluate_rule("name", x) for x in items], ["甲", "乙"])

    def test_xpath_contains_text_and_bounded_jsoup_js_toc(self):
        html_doc = (
            '<html><body><ul id="bookIndexList">'
            '<li class="catalogVolumeHeading"><h4>第一卷</h4></li>'
            '<li><a href="/ch/1">第一章 初遇 [免费]</a></li>'
            '<li><a href="/ch/2">第二章 远行</a></li>'
            '</ul><div id="indexPager"><a href="/toc?p=2">下一页</a></div></body></html>'
        )
        dom = bs.parse_html_dom(html_doc)
        self.assertEqual(
            bs.evaluate_rule('//*[@id="indexPager"]//a[contains(text(),"下一页")]/@href', dom),
            "/toc?p=2",
        )
        script = (
            "@js:\n"
            "var list = [];\n"
            "var doc = org.jsoup.Jsoup.parse(java.ajax(baseUrl));\n"
            'var lis = doc.select("ul#bookIndexList > li");\n'
            "for (var i = 0; i < lis.size(); i++) {\n"
            "  var li = lis.get(i);\n"
            '  if (li.hasClass("catalogVolumeHeading")) { list.push({ text: li.select("h4").text(), volume: true }); }\n'
            '  else { var a = li.select("a").first(); list.push({ text: a.text(), href: a.attr("href"), volume: false }); }\n'
            "}\nlist;"
        )
        rows = bs.evaluate_rule(script, dom, many=True, current_url="https://example.test/toc", raw_html=html_doc)
        self.assertEqual(len(rows), 3)
        self.assertEqual(bs.evaluate_rule("volume", rows[0]), "true")
        self.assertEqual(bs.evaluate_rule("volume", rows[1]), "")
        self.assertEqual(bs.evaluate_rule("href", rows[1]), "/ch/1")

    def test_or_fallback_and_colon_regex_all_in_one_toc(self):
        html_doc = (
            '<html><body><h1>备用标题</h1>'
            '<a href="/book/101.html">第一回 启程</a>'
            '<a href="/book/102.html">第二回 归途</a>'
            '</body></html>'
        )
        dom = bs.parse_html_dom(html_doc)
        self.assertEqual(bs.evaluate_rule("class.missing@text||h1@text", dom), "备用标题")
        rows = bs.evaluate_rule(':href="(/book/[^"]+)"[^>]*>([^<]+)', dom, many=True, raw_html=html_doc)
        self.assertEqual(len(rows), 2)
        self.assertEqual(bs.evaluate_rule("$2", rows[0]), "第一回 启程")
        self.assertEqual(bs.evaluate_rule("$1", rows[1]), "/book/102.html")

    def test_universal_legado_multiclass_text_filter_reverse_and_js_postprocess(self):
        html_doc = (
            '<html><body>'
            '<div class="des bb"><p>简介正文</p></div>'
            '<div class="prenext"><a href="/p1">上一页</a><a href="/p2">下一页</a></div>'
            '<ul id="list"><li>顶栏公告</li><li><a href="/c2">第二章</a></li><li><a href="/c1">第一章</a></li></ul>'
            '<div class="con">原文内容[去除广告]</div>'
            '</body></html>'
        )
        dom = bs.parse_html_dom(html_doc)
        self.assertEqual(bs.evaluate_rule("class.des bb@tag.p@text", dom), "简介正文")
        self.assertEqual(bs.evaluate_rule("class.prenext@tag.a@text.下一页@href", dom), "/p2")
        # 跳过第 0 项并反序
        chapters = bs.evaluate_rule("-id.list@tag.li!0", dom, many=True)
        self.assertEqual([bs.evaluate_rule("tag.a@text", c) for c in chapters], ["第一章", "第二章"])
        # 末尾 <js>...</js> 后处理
        cleaned = bs.evaluate_rule("class.con@text<js>String(result).replace('[去除广告]', '')</js>", dom, raw_html=html_doc)
        self.assertEqual(cleaned, "原文内容")
        # POST searchUrl 模板解析
        url_part, opts = bs._parse_legado_url_spec('/search.php,{"method":"POST","body":"k={{key}}","charset":"gbk"}')
        self.assertEqual(url_part, "/search.php")
        self.assertEqual(opts["method"], "POST")
        self.assertEqual(opts["charset"], "gbk")

    def test_explore_categories_and_rankings(self):
        # 1. 文本格式 标题::URL
        text_cats = bs.parse_explore_categories(
            "热门排行::/rank?p={{page}}\n完本榜::/finish?p={{page}}\n分组标题::",
            self.base_url,
        )
        self.assertEqual([c["title"] for c in text_cats], ["热门排行", "完本榜"])
        self.assertEqual(text_cats[0]["url"], "/rank?p={{page}}")

        # 2. JSON 数组格式
        json_cats = bs.parse_explore_categories(
            json.dumps([
                {"title": "—— 分类 ——", "url": ""},
                {"title": "总榜", "url": "/rank?p={{page}}"},
            ], ensure_ascii=False),
            self.base_url,
        )
        self.assertEqual(json_cats, [{"title": "总榜", "url": "/rank?p={{page}}"}])

        # 3. 沙箱 @js: 动态榜单（含 source.getVariable() 兼容）
        js_cats = bs.parse_explore_categories(
            '@js:var v = source.getVariable(); JSON.stringify([{title:"推荐榜", url:"/rank?p={{page}}"}])',
            self.base_url,
        )
        self.assertEqual(js_cats, [{"title": "推荐榜", "url": "/rank?p={{page}}"}])

        # 4. 完整导入并抓取榜单（无 ruleExplore 时回退复用 ruleSearch）
        _MockSiteHandler.routes["/rank?p=1"] = (
            200,
            "text/html; charset=utf-8",
            """<html><body>
              <div class="book-item">
                <a class="title" href="/book/1">风雪夜归人</a>
                <span class="author">林青</span>
                <p class="intro">热门排行第一名作品。</p>
                <span class="latest">第二回 重逢</span>
              </div>
            </body></html>""",
        )
        explore_source = {
            **self.valid_source,
            "bookSourceName": "带发现排行书源",
            "bookSourceUrl": f"{self.base_url}/explore-src",
            "enabledExplore": True,
            "exploreUrl": "热门排行::/rank?p={{page}}\n完本榜::/finish?p={{page}}",
        }
        with closing(corpus.open_library(self.db_path)) as db:
            imported = bs.import_book_sources(db, json.dumps([explore_source], ensure_ascii=False))
            self.assertEqual(imported["imported"], 1)
            src = imported["sources"][0]
            self.assertTrue(src["has_explore"])
            bs.configure_book_source(db, src["source_id"], priority=10, enabled=True, request_interval_seconds=0.2)

            listed = bs.list_source_explore(db, src["source_id"])
            self.assertEqual([c["title"] for c in listed["categories"]], ["热门排行", "完本榜"])

            fetched = bs.fetch_source_explore(db, src["source_id"], "/rank?p={{page}}", page=1)
            self.assertEqual(len(fetched["books"]), 1)
            self.assertEqual(fetched["books"][0]["title"], "风雪夜归人")
            self.assertEqual(fetched["books"][0]["author"], "林青")

    def test_fresh_library_ships_without_builtin_third_party_sources(self):
        self.assertEqual(bs.BUILTIN_DEFAULT_BOOK_SOURCES, ())
        with closing(corpus.open_library(self.db_path)) as db:
            self.assertEqual(bs.list_book_sources(db, seed_defaults=True), [])


    def test_ai_repairs_incompatible_json_once_without_visiting_book_source(self):  # 只检查订阅返回的配置。
        malformed = {**self.valid_source, "header": {"Cookie": "private-cookie"}}  # 模拟订阅中的私密请求头。
        malformed["ruleSearch"] = {**self.valid_source["ruleSearch"], "name": "@get:bookTitle"}  # 模拟不兼容的名称选择器。
        malformed["ruleContent"] = {**self.valid_source["ruleContent"], "content": "@get:chapterBody", "nextContentUrl": "a.next@href"}  # 模拟可由现有规则提供线索的正文修复。
        profile = {"provider": "openai_compat", "model": "fixture", "compat_base_url": "http://localhost:1234/v1"}  # 模拟界面授权。
        model = AsyncMock()  # 仅模拟结构化模型转换。
        model.request.return_value = {"search_name": "a.title@text", "content": "div#chapter-body@html", "search_book_url": "a.other@href", "search_url": "/wrong"}  # 修复搜书和正文，额外字段不生效。
        link = "https://shuyuan.yiove.com/book-source/528a6422-7215-4b6b-8c38-6ecaf6512e44"  # 复现用户输入的分享链接。
        payload = json.dumps(malformed, ensure_ascii=False).encode("utf-8")  # 使用隔离的订阅配置。
        with closing(corpus.open_library(self.db_path)) as db, patch.object(repair, "book_source_repair_profile", return_value={"profile": profile, "error": None}), patch.object(repair, "MeteredModel", return_value=model), patch.object(repair, "StructuredModel"):  # 复用真实校验及入库入口。
            with patch.object(bs, "_http_fetch_bytes", return_value=(payload, "utf-8", "application/json", "")) as fetch, patch.object(bs, "_fetch_parsed") as read_page:  # 捕获导入期间的全部书源访问。
                result = asyncio.run(repair.repair_book_sources(db, self.db_path, link, profile))  # 以一次操作完成 JSON 修复。
                expected = "https://shuyuan-api.yiove.com/import/book-source/528a6422-7215-4b6b-8c38-6ecaf6512e44"  # 核对分享页转换为 JSON 地址。
                fetch.assert_called_once_with(expected, max_bytes=bs.MAX_SOURCE_BYTES, timeout=12, attempts=1)  # 订阅 JSON 只拉取一次。
                read_page.assert_not_called()  # 不探测首页、搜书、目录或正文。
            self.assertEqual(result["imported"], 1, result["rejected"])  # 静态校验完成即可入库。
            self.assertEqual(model.request.await_count, 1)  # 一次模型调用解决一条书源。
            self.assertNotIn("private-cookie", str(model.request.call_args_list))  # 私密字段保留在本地。
            saved = result["sources"][0]  # 获取持久化来源。
            self.assertEqual(saved["capability"], "download")  # 完整配置启用正常入口。
            hit = bs.search_book_sources(db, "风雪", source_id=saved["source_id"])["books"][0]  # 用户搜索时使用保存的规则。
            self.assertEqual(hit["title"], "风雪夜归人")  # 修复后的选择器生效。
            synced = bs.sync_subscription(db, source_id=saved["source_id"], book_url=hit["book_url"], fallback_title=hit["title"])  # 下载仍经过原有校验。
            self.assertEqual(synced["subscription"]["downloaded_chapters"], 2)  # 已有下载流程正常。
            partial = {**self.valid_source, "ruleContent": {}}  # 同地址重导入但缺少正文规则。
            repeated = asyncio.run(repair.repair_book_sources(db, self.db_path, json.dumps(partial), profile))  # 走真实导入入口。
            self.assertEqual(repeated["imported"], 0)  # 不将重导入计为成功。
            self.assertEqual(bs.list_book_sources(db)[0]["capability"], "download")  # 已有完整配置仍保留。

    def test_import_rejects_sources_without_compatible_download_rules(self):  # 覆盖直接导入和 AI 修复导入。
        script = {**self.valid_source, "bookSourceName": "脚本正文", "bookSourceUrl": self.base_url + "/script", "ruleContent": {"content": "@js:book.getVariable()"}}  # 正文依赖阅读运行时。
        missing = {**self.valid_source, "bookSourceName": "缺少正文", "bookSourceUrl": self.base_url + "/missing", "ruleContent": {}}  # 只有搜书和目录规则。
        blank = {**self.valid_source, "bookSourceName": "空白正文", "bookSourceUrl": self.base_url + "/blank", "ruleContent": {"content": " \t"}}  # 空白字段无法提取正文。
        bundle = json.dumps([self.valid_source, script, missing, blank])  # 合集同时包含完整与不可下载的来源。
        with closing(corpus.open_library(self.db_path)) as db, patch.object(repair, "StructuredModel") as model, patch.object(bs, "_http_fetch_bytes") as fetch:  # 验证本地过滤无需访问书源。
            for result in (bs.import_book_sources(db, bundle), asyncio.run(repair.repair_book_sources(db, self.db_path, bundle, None))):  # 两个正常入口都应用同一校验。
                self.assertEqual(result["imported"], 1)  # 只保存完整的来源。
                self.assertEqual([row["index"] for row in result["rejected"]], [2, 3, 4])  # 跳过所有不可下载的来源。
                self.assertTrue(all("ruleContent" in row["issues"][0] for row in result["rejected"]))  # 返回正文规则错误。
            self.assertEqual([row["base_url"] for row in bs.list_book_sources(db)], [self.base_url])  # 被跳过的条目没有入库。
            model.assert_not_called()  # 无正文修复线索的书源直接跳过。
            fetch.assert_not_called()  # 不在导入时试读站点。

    def test_repair_format_works_without_model_and_legacy_catalog_detects_new_chapters(self):  # 覆盖离线修复和旧目录订阅。
        payload = json.dumps(self.valid_source, ensure_ascii=False)  # 原规则是完整的。
        formatted = "```json\n" + payload[:-1] + ",}\n```"  # 复制时多出代码围栏和尾逗号。
        with closing(corpus.open_library(self.db_path)) as db, patch.object(repair, "StructuredModel") as model:  # 确认格式修补不发起模型调用。
            result = asyncio.run(repair.repair_book_sources(db, self.db_path, formatted, None))  # 直接自动入库。
            self.assertEqual(result["imported"], 1)  # 格式错误已经自动修复。
            model.assert_not_called()  # 本机解决时不发送内容。
            source_id = result["sources"][0]["source_id"]  # 模拟同一来源是旧版本已保存的目录书源。
            with db:  # 写入历史配置形态，验证旧订阅读取路径。
                legacy = {**self.valid_source, "verified_capability": "catalog", "ruleContent": {}}  # 旧版本允许只保存目录。
                db.execute("UPDATE book_sources SET definition_json = ? WHERE source_id = ?", (json.dumps(legacy), source_id))  # 主键定位隔离书源。
            first = bs.sync_subscription(db, source_id=source_id, book_url=self.base_url + "/book/1")  # 建立目录基线。
            self.assertTrue(first["subscription"]["catalog_only"])  # 可订阅但没有正文。
            self.assertIsNone(first["document"])  # 不提交空快照。
            status, kind, html = _MockSiteHandler.routes["/book/1/toc"]  # 原目录 HTML。
            _MockSiteHandler.routes["/book/1/toc"] = (status, kind, html.replace("</ul>", '<li><a href="/chapter/3">第三章</a></li></ul>'))  # 上游新增一章。
            updated = bs.sync_subscription(db, sub_id=first["subscription"]["sub_id"], resume_saved=True)  # 即使重试也读取新目录。
            self.assertEqual(updated["new_chapters"], 1)  # 报告实际新章。
            self.assertEqual(updated["subscription"]["downloaded_chapters"], 0)  # 没有尝试抓取正文。

    def test_repair_refuses_changed_engine_and_generated_scripts(self):  # 绑定发起时看到的引擎并拦住生成的脚本。
        candidate = {"searchUrl": "/search/{{key}}"}  # 保留已声明的搜索模板。
        repair._apply_repair_plan(candidate, {"search_url": "//other.example/{{key}}", "content": "@js:java.ajax('x')"}, {"content": ("ruleContent", "content")})  # 模拟越界模型输出。
        self.assertEqual(candidate, {"searchUrl": "/search/{{key}}"})  # 拒绝脚本和地址修改。
        item = {**self.valid_source, "ruleSearch": {"bookUrl": "a@href"}}  # 保留一个选择器线索，触发模型候选。
        with closing(corpus.open_library(self.db_path)) as db, patch.object(repair, "book_source_repair_profile", return_value={"profile": {"provider": "codex"}, "error": None}), patch.object(repair, "StructuredModel") as model:  # 模拟当前路由已经变更。
            result = asyncio.run(repair.repair_book_sources(db, self.db_path, json.dumps(item), {"provider": "workbuddy"}))  # 仍使用旧的引擎授权。
            self.assertEqual(result["imported"], 0)  # 缺少搜索选择器时无法导入。
            self.assertIn("AI 引擎配置已变更", result["rejected"][0]["issues"][-1])  # 显示确切原因。
            model.assert_not_called()  # 不向另一个引擎发送内容。

    def test_repair_imports_symbolic_source_using_declared_search_url_without_model(self):  # 从 JSON 的绝对搜索地址恢复标识型书源。
        source = {**self.valid_source, "bookSourceUrl": "书库聚合", "searchUrl": self.base_url + self.valid_source["searchUrl"]}  # 兼容名称作标识的源。
        source["ruleSearch"] = json.dumps(source["ruleSearch"])  # 模拟导出工具二次编码规则组。
        with closing(corpus.open_library(self.db_path)) as db, patch.object(bs, "_fetch_parsed") as fetch, patch.object(repair, "book_source_repair_profile") as profile:  # 观测书源访问和模型初始化。
            result = asyncio.run(repair.repair_book_sources(db, self.db_path, json.dumps(source), None))  # 纯本地修复并入库。
            self.assertEqual(result["imported"], 1, result["rejected"])  # 无模型也能导入。
            self.assertEqual(result["sources"][0]["base_url"], self.base_url)  # 从显式搜索模板取站点地址。
            self.assertEqual(result["sources"][0]["capability"], "download")  # 根据完整规则配置入口。
            profile.assert_not_called()  # 本地格式修复无需模型。
            fetch.assert_not_called()  # 不访问站点。

    def test_repair_reports_script_only_source_once_without_contacting_model(self):  # 复现标识和搜索规则均无法用于公开试读的情况。
        source = {**self.valid_source, "bookSourceName": "❄️听雪聚合", "bookSourceUrl": "听雪聚合", "searchUrl": "<js>result = getHost();</js>"}  # 只保留影响故障的字段形态。
        with closing(corpus.open_library(self.db_path)) as db, patch.object(repair, "book_source_repair_profile") as profile, patch.object(bs, "_http_fetch_bytes") as fetch:  # 模拟不可推导来源时的外部边界。
            result = asyncio.run(repair.repair_book_sources(db, self.db_path, json.dumps(source), None))  # 运行与桌面一致的导入入口。
            self.assertEqual(result["imported"], 0)  # 无真实服务地址时没有可保存结果。
            issues = result["rejected"][0]["issues"]  # 核对窗口将展示的失败原因。
            self.assertEqual(len(issues), 1)  # 只显示一次实际原因。
            self.assertIn("阅读 App 脚本", issues[0])  # 说明地址依赖脚本生成。
            profile.assert_not_called()  # 没有可验证站点时不初始化模型。
            fetch.assert_not_called()  # 不访问从脚本或源名称猜出的地址。


if __name__ == "__main__":
    unittest.main()
