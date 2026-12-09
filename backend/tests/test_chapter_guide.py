import asyncio
import json
import os
import sqlite3
import subprocess
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch  # 验证真实授权分支，模型端点用模拟对象隔离。

import book_sources
import chapter_guide
import corpus
import engine_settings
import workspace_backup
from backend.tests import backend_file
from test_engine_ipc import engine_command, engine_input


class FakeGuideModel:
    def __init__(self, quote_to_return="", hallucinated_quote="不存在的编造引文内容"):
        self.provider = "openai_compat"
        self.model = "fast-guide-mock"
        self.calls = []
        self.quote_to_return = quote_to_return
        self.hallucinated_quote = hallucinated_quote

    async def request(self, instructions, payload, schema, *, on_chunk=None):  # 使用与正式模型相同的流式请求签名。
        self.calls.append({"instructions": instructions, "payload": payload})
        mode = payload["guide_mode"]
        return {
            "hook_or_bridge": f"[{mode}] 本页的伴读热身与前情接续。",
            "cast_reminders": [
                {"name": "林青", "tag": "登场人物", "note": "本页核心视角人物"},
            ],
            "watch_points": [
                {"tip": "留意开场氛围与人物试探。", "quote": self.quote_to_return},
                {"tip": "留心潜台词与细节变化。", "quote": self.hallucinated_quote},
            ],
        }


class ChapterGuideTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.library = self.root / "guide_library.sqlite3"
        self.script = "\n".join(
            backend_file(name).read_text(encoding="utf-8")
            for name in ("agent_runtime.py", "engine_settings.py", "book_profiler.py")  # 按桌面 IPC 的顺序加载基础模块。
        )
        self.script += "\n_SUBTEXT_CORPUS_LIBRARY_ONLY = True\n"  # 与桌面进程一样只嵌入原文接口。
        self.script += backend_file("corpus.py").read_text(encoding="utf-8")  # 加载阅读页使用的目录实现。
        self.script += "\n" + backend_file("chapter_guide.py").read_text(encoding="utf-8")  # 最后执行导读入口。

    def _import_text(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        with closing(corpus.open_library(self.library)) as db:
            return corpus.import_document(db, path)["document"]["document_id"]

    def _configure_local_engine(self, effort="high"):
        with closing(corpus.open_library(self.library)) as db:
            engine_settings.save_compat_config(db, "http://127.0.0.1:11434/v1", "本机模型")
            engine_settings.save_preferences(db, "openai_compat", "qwen2.5:7b", effort)

    def test_one_guide_per_page_and_mode_with_exact_quote_bounds(self):
        # 在同一页放入多个章节标题，并用非 BMP 字符核对页边界。
        early_quote = "林青推开木窗，屋檐下雪花正密。"
        late_quote = "页尾秘密直到这一刻才揭晓。"
        future = "下一页末尾的正文"
        first_page = ("第一章 风起\n𠮷😀" + early_quote + "\n第二章 续篇\n").ljust(  # 保留真实目录换行和 Unicode 码点。
            corpus.PAGE_LENGTH - len(late_quote), "雪",
        ) + late_quote
        text = first_page + future
        doc_id = self._import_text("跨章同页.txt", text)
        self._configure_local_engine()
        model = FakeGuideModel(quote_to_return=early_quote, hallucinated_quote=late_quote)
        with closing(corpus.open_library(self.library)) as db:
            engine_settings.save_compat_config(db, "https://models.example.invalid/v1", "原授权模型端点")  # 验证原远程端点下沿用书籍授权。
            chapter_guide.save_guide_settings(db, doc_id, enabled=True, confirm_endpoint=True)
            first = corpus.read_page(db, doc_id, 0, include_catalog=True)
            self.assertEqual(len(first["catalog"]["chapters"]), 2)  # 同一阅读页包含两个章节。
            page = {"page_start": first["start_offset"], "page_end": first["end_offset"]}
            first_guide = asyncio.run(chapter_guide.generate_page_guide(
                db, self.library, doc_id, **page, model_override=model,
            ))["guide"]
            sent = model.calls[0]["payload"]
            self.assertEqual(sent["guide_mode"], "inquiry")
            self.assertEqual(sent["page_excerpt"], first_page[:1200])  # 小说叙事仅发送页首 1200 码点防剧透。
            self.assertEqual(sent["previous_context"], "")  # 首页没有前文。
            self.assertEqual(first_guide["watch_points"][0]["anchor"]["start_offset"], text.index(early_quote))
            self.assertIsNone(first_guide["watch_points"][1]["anchor"])  # 挡住未发送的页尾引文。
            same = asyncio.run(chapter_guide.generate_page_guide(
                db, self.library, doc_id, **page, guide_mode="overview", model_override=model,
            ))["guide"]
            self.assertEqual(same, first_guide)  # 旧模式参数统一归一为单一 inquiry 缓存，直接复用。
            self.assertEqual(len(model.calls), 1)  # 缓存命中不消费模型调用。
            self.assertEqual(chapter_guide.get_guide_state(db, doc_id, **page)["guide"], first_guide)
            next_page = corpus.read_page(db, doc_id, first["next_offset"])
            following = {"page_start": next_page["start_offset"], "page_end": next_page["end_offset"]}
            self.assertFalse(chapter_guide.get_guide_state(db, doc_id, **page)["next_page"]["cached"])  # 还没有预备下一页。
            with db:  # 模拟升级前只确认了当前页的书。
                db.execute("UPDATE book_guide_settings SET guide_mode = 'page:suspense' WHERE document_id = ?", (doc_id,))  # 保留之前的页授权。
            previous = chapter_guide.get_guide_state(db, doc_id, **page)  # 既有页导览与原端点授权继续可用。
            self.assertFalse(previous["needs_reconfirm"])  # 偏好格式升级无需再次授权。
            self.assertEqual(previous["active_mode"], "inquiry")
            with self.assertRaises(chapter_guide.ChapterGuideError):  # 不允许以预备名义跳过紧接的一页。
                asyncio.run(chapter_guide.generate_page_guide(
                    db, self.library, doc_id, **following, prewarm_from=1, model_override=model,  # 前一页坐标与实际边界不匹配。
                ))
            with patch.object(chapter_guide, "StructuredModel", return_value=model):  # 模拟模型响应，保留正式的权限校验。
                second = asyncio.run(chapter_guide.generate_page_guide(
                    db, self.library, doc_id, **following, prewarm_from=0, authorized=True,  # 直接复用书籍原授权。
                ))["guide"]  # 在翻页前写入下一页缓存。
            self.assertEqual(model.calls[1]["payload"]["page_excerpt"], future)  # 翻页生成另一条微导览。
            self.assertEqual(model.calls[1]["payload"]["previous_context"], first_page[-360:])  # 衔接只带页前短片段。
            self.assertIsNone(second["watch_points"][1]["anchor"])  # 前文只能用于衔接，不能充当本页引文。
            self.assertEqual(second["start_offset"], len(first_page))  # 坐标按码点计算。
            self.assertTrue(chapter_guide.get_guide_state(db, doc_id, **page)["next_page"]["cached"])  # 当前页能确认下一页已准备好。
            cached_next = chapter_guide.get_guide_state(db, doc_id, **following)  # 翻页走正常的本地读取入口。
            self.assertEqual(cached_next["guide"], second)  # 与后台保存结果逐项一致。
            self.assertIsNone(cached_next["next_page"])  # 文末不会安排后续模型任务。
            self.assertEqual(len(model.calls), 2)  # 翻页命中下一页缓存时不再调用模型。

    def test_legacy_cache_ignores_catalog_and_changed_endpoint_requires_confirmation(self):
        # 旧开关与模式偏好继续有效，授权仍绑定原模型端点。
        text = "第一章 序幕\n林青推开木窗，外头雪色正浓。\n第二章 续篇\n风雪渐弱。"  # 目录重建有真实标题可识别。
        doc_id = self._import_text("旧导览.txt", text)
        self._configure_local_engine()
        page = {"page_start": 0, "page_end": len(text)}
        with closing(corpus.open_library(self.library)) as db:
            with self.assertRaises(chapter_guide.ChapterGuideError):  # 未开通的作品拒绝发送。
                asyncio.run(chapter_guide.generate_page_guide(db, self.library, doc_id, **page, authorized=True))
            chapter_guide.save_guide_settings(db, doc_id, enabled=True, confirm_endpoint=True)
            with db:
                db.execute("UPDATE book_guide_settings SET guide_mode = 'suspense' WHERE document_id = ?", (doc_id,))  # 模拟旧章节授权。
                db.execute("""
                    INSERT INTO chapter_guides (
                        document_id, snapshot_hash, start_offset, end_offset, guide_mode, chapter_index, chapter_title,
                        hook_or_bridge, cast_reminders_json, watch_points_json, created_at, updated_at
                    ) SELECT document_id, text_hash, 0, char_count, 'suspense', 1, '旧章节', '旧缓存', '[]', '[]', '', ''
                    FROM source_documents WHERE document_id = ?
                """, (doc_id,))  # 即使范围相同也无需将旧章导读作为本页导览。
            state = chapter_guide.get_guide_state(db, doc_id, **page)
            self.assertTrue(state["settings"]["enabled"])
            self.assertFalse(state["needs_reconfirm"])  # 已有开关和端点授权继续有效。
            self.assertIsNone(state["guide"])  # 旧章缓存不会呈现到页卡。
            engine_settings.save_compat_config(db, "https://new-models.example.invalid/v1", "新外部端点")  # 书籍授权与新端点不匹配。
            with patch.object(chapter_guide, "StructuredModel") as constructor:  # 避免测试访问外部端点。
                result = asyncio.run(chapter_guide.generate_page_guide(db, self.library, doc_id, **page, authorized=True))
                self.assertTrue(result["needs_reconfirm"])  # 新端点仍需确认。
                constructor.assert_not_called()  # 安静暂停，正文不会发往新端点。
            model = FakeGuideModel()
            guide = asyncio.run(chapter_guide.generate_page_guide(
                db, self.library, doc_id, **page, model_override=model,
            ))["guide"]
            corpus.rebuild_catalog(db, doc_id, pattern=r"^第二章")  # 改目录不改页范围。
            self.assertEqual(chapter_guide.get_guide_state(db, doc_id, **page)["guide"], guide)
            with self.assertRaises(chapter_guide.ChapterGuideError):  # 超出实际页尾的伪造范围会被拒绝。
                asyncio.run(chapter_guide.generate_page_guide(
                    db, self.library, doc_id, page_start=0, page_end=len(text) + 1, model_override=model,
                ))
            self.assertEqual(len(model.calls), 1)

    def test_append_only_carry_forward_backup_restore_and_delete(self):
        # 已结束的完整页可以复用，即使追更新增了正文。
        base_text = "北风吹过荒原，旅人踏上石阶。".ljust(corpus.PAGE_LENGTH, "雪")
        extended_text = base_text + "石阶尽头是一座古刹，灯影摇曳。"
        doc_old = self._import_text("追更书_v1.txt", base_text)
        doc_new = self._import_text("追更书_v2.txt", extended_text)
        self._configure_local_engine()
        page = {"page_start": 0, "page_end": corpus.PAGE_LENGTH}  # 两个快照的第一页完全恒等。
        with closing(corpus.open_library(self.library)) as db:
            chapter_guide.save_guide_settings(db, doc_old, enabled=True, guide_mode="suspense", confirm_endpoint=True)
            model = FakeGuideModel(quote_to_return="北风吹过荒原，旅人踏上石阶。")
            asyncio.run(chapter_guide.generate_page_guide(db, self.library, doc_old, **page, model_override=model))
            self.assertTrue(book_sources.carry_forward_append_only_snapshot(db, doc_old, doc_new))
            migrated = chapter_guide.get_guide_state(db, doc_new, **page)
            self.assertTrue(migrated["settings"]["enabled"])
            self.assertTrue(migrated["guide"]["watch_points"][0]["anchor"]["verified_against_snapshot"])
        backup_zip = self.root / "guide_backup.zip"
        workspace_backup.create_backup(self.library, backup_zip)
        restored_lib = self.root / "restored.sqlite3"
        workspace_backup.restore_backup(restored_lib, backup_zip, workspace_backup.file_sha256(backup_zip))
        with closing(sqlite3.connect(restored_lib)) as rdb:
            rdb.row_factory = sqlite3.Row
            self.assertEqual(chapter_guide.get_guide_state(rdb, doc_new, **page)["guide"], migrated["guide"])  # 页缓存参与现有备份。
        with closing(corpus.open_library(self.library)) as db:
            corpus.delete_document(db, doc_new)
            self.assertEqual(db.execute("SELECT 1 FROM book_guide_settings WHERE document_id = ?", (doc_new,)).fetchone(), None)
            self.assertEqual(db.execute("SELECT 1 FROM chapter_guides WHERE document_id = ?", (doc_new,)).fetchone(), None)

    def test_ipc_subprocess_uses_physical_reader_page(self):
        # 精确页范围由正常阅读 API 提供，桌面 IPC 使用相同的分页边界。
        text = "第一页的正文。".ljust(corpus.PAGE_LENGTH, "雪") + "第二页只有一行。"
        doc_id = self._import_text("ipc测试.txt", text)
        with closing(corpus.open_library(self.library)) as db:
            page = corpus.read_page(db, doc_id, corpus.PAGE_LENGTH)
        req = {"command": "get_guide_state", "document_id": doc_id,
               "page_start": page["start_offset"], "page_end": page["end_offset"]}
        completed = subprocess.run(
            engine_command(self.library), input=engine_input(self.script, req),
            capture_output=True, check=True, timeout=15,
        )
        reply = json.loads(completed.stdout)
        self.assertEqual(reply["status"], "success", reply)
        self.assertFalse(reply["data"]["settings"]["enabled"])
        self.assertIsNone(reply["data"]["guide"])  # 未生成过的页只返回设置。

    def test_incremental_partial_guide_parser(self):
        # 半截未闭合字符串 + 残缺 \u 转义绝不崩溃
        p1 = chapter_guide.extract_partial_guide('```json\n{"hook_or_bridge": "雪夜初晴，林青\\u521')
        self.assertIsNotNone(p1)
        self.assertEqual(p1["hook_or_bridge"], "雪夜初晴，林青")
        self.assertEqual(p1["cast_reminders"], [])

        # 部分人物与部分看点逐步浮现，且不暴露原始 JSON 符号
        p2 = chapter_guide.extract_partial_guide(
            '{"hook_or_bridge": "雪夜初晴，林青推门而出。", '
            '"cast_reminders": [{"name": "林青", "tag": "登场", "note": "视角人物"}, {"name": "青衣客", "tag": "重返"}], '
            '"watch_points": [{"tip": "留意两人寒暄时的称呼变化'
        )
        self.assertEqual(p2["hook_or_bridge"], "雪夜初晴，林青推门而出。")
        self.assertEqual(len(p2["cast_reminders"]), 2)
        self.assertEqual(p2["cast_reminders"][1]["name"], "青衣客")
        self.assertEqual(p2["watch_points"][0]["tip"], "留意两人寒暄时的称呼变化")

    def test_openai_compat_sse_streaming_and_token_usage(self):
        text = "第一章 风雪夜归\n雪落无声，林青推开客栈木门，灯影微微摇晃。\n"
        doc_id = self._import_text("sse流式测试.txt", text)
        full_json = json.dumps({
            "hook_or_bridge": "开篇切入风雪夜归的客栈场景，奠定冷峻悬疑氛围。",
            "cast_reminders": [{"name": "林青", "tag": "初登场", "note": "推门入店的核心人物"}],
            "watch_points": [
                {"tip": "留意推门时灯影与雪色的对照描写。", "quote": "雪落无声，林青推开客栈木门"},
            ],
            "bridge_out": "林青夜入客栈，风波将起。",
        }, ensure_ascii=False)
        chunks = [full_json[i:i + 18] for i in range(0, len(full_json), 18)]

        class SSEHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                self.send_response(200)
                if body.get("stream"):
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.end_headers()
                    for piece in chunks:
                        frame = {"choices": [{"delta": {"content": piece}}]}
                        self.wfile.write(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    usage_frame = {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 85}}
                    self.wfile.write(f"data: {json.dumps(usage_frame)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                else:
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({
                        "choices": [{"message": {"content": full_json}}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 85},
                    }).encode("utf-8"))

        server = HTTPServer(("127.0.0.1", 0), SSEHandler)
        self.addCleanup(server.server_close)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)

        with closing(corpus.open_library(self.library)) as db:
            engine_settings.save_compat_config(db, f"http://127.0.0.1:{port}/v1", "本地SSE测试")
            engine_settings.save_preferences(db, "openai_compat", "sse-fast", "high")
            chapter_guide.save_guide_settings(db, doc_id, enabled=True, guide_mode="suspense", confirm_endpoint=True)

            events = []
            res = asyncio.run(chapter_guide.generate_page_guide(
                db, self.library, doc_id,
                page_start=0, page_end=len(text), authorized=True,  # 提供实际正文页与用户授权。
                report_progress=events.append,
            ))
            usage = engine_settings.document_usage_summary(db, doc_id)

        stream_events = [e for e in events if e.get("phase") == "streaming"]
        self.assertGreaterEqual(len(stream_events), 1)
        self.assertEqual(stream_events[0]["start_offset"], 0)  # 流式输出绑定本页范围。
        anchor = res["guide"]["watch_points"][0]["anchor"]  # 完成后回验真实页内原句。
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["quote"], "雪落无声，林青推开客栈木门")
        self.assertEqual(usage["prompt_tokens"], 120)
        self.assertEqual(usage["completion_tokens"], 85)

    def test_codex_delta_streaming_and_workbuddy_effort_safety(self):
        # 1) Codex JSONL 增量事件逐块回调
        class FakeStream:
            def __init__(self, lines):
                self._lines = list(lines)

            async def readline(self):
                return self._lines.pop(0) if self._lines else b""

        class FakeStdin:
            def write(self, data):
                pass

            async def drain(self):
                pass

            def close(self):
                pass

        class FakeProc:
            def __init__(self, lines):
                self.stdin = FakeStdin()
                self.stdout = FakeStream(lines)

        payload_json = '{"hook_or_bridge":"风雪夜。","cast_reminders":[],"watch_points":[],"bridge_out":""}'
        lines = [
            (json.dumps({"type": "item.agent_message.delta", "delta": payload_json[:22]}) + "\n").encode("utf-8"),
            (json.dumps({"type": "item.agent_message.delta", "delta": payload_json[22:]}) + "\n").encode("utf-8"),
            (json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": payload_json}}) + "\n").encode("utf-8"),
            (json.dumps({"type": "turn.completed", "usage": {"input_tokens": 50, "output_tokens": 30}}) + "\n").encode("utf-8"),
        ]
        model = object.__new__(engine_settings.StructuredModel)
        model.provider = "codex"
        model._scope_error_label = "章节导读"
        model._incomplete_error = "incomplete"
        model.last_usage = None
        seen_chunks = []
        raw_result = asyncio.run(model.read_result(FakeProc(lines), "prompt", on_chunk=seen_chunks.append))
        self.assertEqual(raw_result, payload_json)
        self.assertEqual("".join(seen_chunks), payload_json)
        self.assertEqual(len(seen_chunks), 2)

        # 2) WorkBuddy 导读降级推理档位为 None，防止触发不支持的 effort 校验错误
        with closing(corpus.open_library(self.library)) as db:
            engine_settings.save_preferences(db, "workbuddy", "wb-pro", "high")
            prof = chapter_guide.resolve_guide_profile(db)
            self.assertIsNone(prof["effective_effort"])

    def test_workbuddy_lite_broker_chunk_streaming(self):
        # 通过本地回环 TCP 模拟 WorkBuddy Lite 代理逐块推送 status=chunk 与最终 status=success
        full_json = '{"hook_or_bridge":"长夜微明。","cast_reminders":[],"watch_points":[],"bridge_out":""}'

        async def run_scenario():
            received_req = {}

            async def handle(reader, writer):
                line = await reader.readline()
                received_req.update(json.loads(line.decode("utf-8")))
                self.assertTrue(received_req.get("stream"))
                for piece in (full_json[:18], full_json[18:40], full_json[40:]):
                    writer.write((json.dumps({"status": "chunk", "text": piece}) + "\n").encode("utf-8"))
                    await writer.drain()
                writer.write((json.dumps({
                    "status": "success",
                    "data": {
                        "content": full_json,
                        "usage": {"prompt_tokens": 40, "completion_tokens": 25},
                        "session_id": "wb-sess-1",
                    },
                }) + "\n").encode("utf-8"))
                await writer.drain()
                writer.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            old_sock = os.environ.get("SUBTEXT_WORKBUDDY_SOCKET")
            old_tok = os.environ.get("SUBTEXT_WORKBUDDY_SESSION_TOKEN")
            os.environ["SUBTEXT_WORKBUDDY_SOCKET"] = f"tcp://127.0.0.1:{port}"
            os.environ["SUBTEXT_WORKBUDDY_SESSION_TOKEN"] = "test-wb-token"
            try:
                chunks = []
                parsed, usage = await engine_settings.workbuddy_lite_json(
                    "wb-fast", None, "inst", {"k": "v"}, {"type": "object"}, 30, 8000,
                    on_chunk=chunks.append,
                )
                return parsed, usage, chunks
            finally:
                server.close()
                await server.wait_closed()
                if old_sock is None:
                    os.environ.pop("SUBTEXT_WORKBUDDY_SOCKET", None)
                else:
                    os.environ["SUBTEXT_WORKBUDDY_SOCKET"] = old_sock
                if old_tok is None:
                    os.environ.pop("SUBTEXT_WORKBUDDY_SESSION_TOKEN", None)
                else:
                    os.environ["SUBTEXT_WORKBUDDY_SESSION_TOKEN"] = old_tok

        parsed, usage, chunks = asyncio.run(run_scenario())
        self.assertEqual(parsed["hook_or_bridge"], "长夜微明。")
        self.assertEqual("".join(chunks), full_json)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(usage, {"prompt_tokens": 40, "completion_tokens": 25})

    def test_resilient_json_and_workbuddy_auto_retry_on_non_json(self):
        # 1) 多代码块 + 非法反斜杠转义 + 前置花括号散文均可容错解析
        messy = (
            "思路：{先列出家谱}\n"
            "```json\n{\"draft\": true}\n```\n"
            "最终结果：\n"
            "```json\n{\"action\": \"finish\", \"note\": \"塔拉\\'是最小的孩子\\p\",}\n```"
        )
        parsed_messy = engine_settings.parse_resilient_json(messy)
        self.assertIsInstance(parsed_messy, dict)
        self.assertEqual(parsed_messy["action"], "finish")
        self.assertIn("塔拉", parsed_messy["note"])

        # 2) WorkBuddy 首轮返回纯文本时自动切换无状态新会话重试 1 次并合并 usage
        async def run_retry():
            calls = []

            async def handle(reader, writer):
                raw = await reader.readline()
                req = json.loads(raw.decode("utf-8"))
                calls.append(req)
                if len(calls) == 1:
                    reply = {
                        "status": "success",
                        "data": {
                            "content": "好的，我现在为你梳理主角的家谱关系如下：……",
                            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                            "session_id": "wb-dirty",
                        },
                    }
                else:
                    reply = {
                        "status": "success",
                        "data": {
                            "content": "{\"action\": \"finish\", \"ok\": true}",
                            "usage": {"prompt_tokens": 25, "completion_tokens": 12},
                            "session_id": "wb-clean",
                        },
                    }
                writer.write((json.dumps(reply) + "\n").encode("utf-8"))
                await writer.drain()
                writer.close()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            old_sock = os.environ.get("SUBTEXT_WORKBUDDY_SOCKET")
            old_tok = os.environ.get("SUBTEXT_WORKBUDDY_SESSION_TOKEN")
            os.environ["SUBTEXT_WORKBUDDY_SOCKET"] = f"tcp://127.0.0.1:{port}"
            os.environ["SUBTEXT_WORKBUDDY_SESSION_TOKEN"] = "test-wb-token"
            sess_box = {"session_id": "wb-prev"}
            try:
                parsed, usage = await engine_settings.workbuddy_lite_json(
                    "wb-fast", None, "inst", {"k": "v"}, {"type": "object"}, 30, 8000,
                    session_box=sess_box,
                )
                return parsed, usage, calls, sess_box
            finally:
                server.close()
                await server.wait_closed()
                if old_sock is None:
                    os.environ.pop("SUBTEXT_WORKBUDDY_SOCKET", None)
                else:
                    os.environ["SUBTEXT_WORKBUDDY_SOCKET"] = old_sock
                if old_tok is None:
                    os.environ.pop("SUBTEXT_WORKBUDDY_SESSION_TOKEN", None)
                else:
                    os.environ["SUBTEXT_WORKBUDDY_SESSION_TOKEN"] = old_tok

        parsed, usage, calls, sess_box = asyncio.run(run_retry())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].get("session_id"), "wb-prev")
        self.assertNotIn("session_id", calls[1])
        self.assertIn("严格格式要求", calls[1]["instructions"])
        self.assertEqual(parsed, {"action": "finish", "ok": True})
        self.assertEqual(usage, {"prompt_tokens": 45, "completion_tokens": 22})
        self.assertEqual(sess_box["session_id"], "wb-clean")

    def test_companion_fast_route_local_cast_and_shared_book_endpoint_grant(self):
        text = "第一章 初见\n林青步入庭院，与沈砚低声寒暄。\n第二章 揭晓\n原来林青的真名唤作陆尘。\n"
        doc_id = self._import_text("心流伴读.txt", text)
        with closing(corpus.open_library(self.library)) as db:
            engine_settings.save_compat_config(db, "https://fast.example.invalid/v1", "极速端点")
            engine_settings.save_preferences(db, "openai_compat", "heavy-main", "high")
            engine_settings.save_task_routing(db, {
                "companion": {"provider": "openai_compat", "model": "flash-companion", "effort": "high"},
            })
            prof = chapter_guide.resolve_guide_profile(db)
            self.assertEqual(prof["route_role"], "companion")
            self.assertEqual(prof["model"], "flash-companion")
            self.assertEqual(prof["effective_effort"], "low")

            # 构造本机防剧透知识实体：第一章仅应呈现「林青」，严禁泄露第二章真名「陆尘」
            import knowledge_store
            knowledge_store.prepare_knowledge_tables(db)
            snap = db.execute("SELECT text_hash FROM source_documents WHERE document_id = ?", (doc_id,)).fetchone()[0]
            with db:
                db.execute("""
                    INSERT INTO knowledge_entities (
                        entity_id, document_id, snapshot_hash, name, aliases_json,
                        entity_kind, role_summary, lifecycle, alias_reveals_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, '', '')
                """, (
                    "ent_1", doc_id, snap, "陆尘", json.dumps(["林青"], ensure_ascii=False),
                    "person", "隐姓埋名的主角",
                    json.dumps([
                        {"alias": "林青", "first_chapter_index": 1, "reveal_chapter_index": 1},
                        {"alias": "陆尘", "first_chapter_index": 2, "reveal_chapter_index": 2},
                    ], ensure_ascii=False),
                ))
            # 模拟仅截取第一章页面检查防剧透（这里用整文作为第 1 页前先验证两章边界）
            state_before = chapter_guide.get_guide_state(db, doc_id, page_start=0, page_end=len(text))
            self.assertTrue(state_before["settings"]["default_collapsed"])
            self.assertFalse(state_before["endpoint_already_granted"])
            self.assertEqual(len(state_before["local_cast"]), 1)
            self.assertEqual(state_before["local_cast"][0]["name"], "林青")
            self.assertEqual(state_before["local_cast"][0]["source"], "local")

            # 单行微导览长文自动按自然标点收口，绝不保留换行符
            long_hook = "第一句悬念铺垫极有张力。\n第二句继续补充背景细节与潜台词线索，但整段长度故意超过九十六个字符以测试确定性自然标点截断功能是否工作正常，确保页面单行微导览条始终保持紧凑克制。"
            cleaned = chapter_guide._clean_single_line_hook(long_hook, limit=60)
            self.assertNotIn("\n", cleaned)
            self.assertLessEqual(len(cleaned), 61)

            # 同书在划词「AI 语境」确认过同一端点后，导览页状态应感知免重复弹窗
            import quick_lookup
            quick_lookup.save_lookup_settings(db, doc_id, allow_ai_summary=True, confirm_endpoint=True)
            state_shared = chapter_guide.get_guide_state(db, doc_id, page_start=0, page_end=len(text))
            self.assertTrue(state_shared["endpoint_already_granted"])

            # 切换外部端点后，同书复用授权立即失效（T15）
            engine_settings.save_compat_config(db, "https://other.example.invalid/v1", "变更外部端点")
            state_changed = chapter_guide.get_guide_state(db, doc_id, page_start=0, page_end=len(text))
            self.assertFalse(state_changed["endpoint_already_granted"])

    def test_four_genre_adaptive_windows_and_inquiry_prompts(self):
        long_page = "甲" * corpus.PAGE_LENGTH
        expected = {
            "fiction_narrative": (1200, "小说叙事", "悬念追问", "不剧透"),
            "philosophy_psychology": (1800, "思想专著", "命题思考", "绝不要替作者概括"),
            "biography_nonfiction": (1600, "传记纪实", "处境与抉择", "传主"),
            "mixed_literary": (1200, "随笔文集", "场景与笔意", "起笔场景"),
        }
        for genre, (exp_len, exp_genre_label, exp_lens_label, cue) in expected.items():
            excerpt = chapter_guide._excerpt_for_genre(long_page, genre)
            self.assertEqual(len(excerpt), exp_len)
            meta = chapter_guide._genre_lens_meta(genre)
            self.assertEqual(meta["genre_label"], exp_genre_label)
            self.assertEqual(meta["label"], exp_lens_label)
            prompt = chapter_guide._guide_instructions(genre)
            self.assertIn(cue, prompt)
            self.assertIn("严禁凭外部记忆猜测作者生平轶事", prompt)
            self.assertIn("严禁做剧情概括", prompt)
        # 极短尾页保留完整开篇句，不拦腰截断
        self.assertEqual(chapter_guide._excerpt_for_genre("短章开篇只有一句话。", "fiction_narrative"), "短章开篇只有一句话。")


if __name__ == "__main__":
    unittest.main()
