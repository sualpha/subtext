import asyncio
import json
import os
import select
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import engine_settings as engine
from passage_research import PassageModel
from research_sessions import ResearchModel
from test_engine_ipc import engine_command


FAKE_CLI = r'''
import json, os, sys
from pathlib import Path

assert os.environ["CODEBUDDY_GATEWAY_AUTH"] == "password"
assert len(os.environ["CODEBUDDY_GATEWAY_PASSWORD"]) > 20
assert "SUBTEXT_WORKBUDDY_SESSION_TOKEN" not in os.environ
assert "--tools" in sys.argv and sys.argv[sys.argv.index("--tools") + 1] == ""
assert "--no-session-persistence" in sys.argv

home_dir = Path(os.environ["HOME"])
if sys.platform == "darwin":
    auth_file = home_dir / "Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info"
else:
    auth_file = home_dir / ".local/share/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info"
authenticated = auth_file.is_file() and "token-ok" in auth_file.read_text(encoding="utf-8")
sessions = {}
last_prompt_session_id = None
for line in sys.stdin:
    message = json.loads(line)
    method, params = message["method"], message["params"]
    if method == "initialize":
        reply = {"protocolVersion": 1, "authMethods": [{"id": "internal"}]}
    elif method == "authenticate":
        assert params == {"methodId": "internal"}
        authenticated = True
        if os.environ.get("CODEBUDDY_CREDENTIALS_IN_MEMORY") != "1":
            auth_file.parent.mkdir(parents=True, exist_ok=True)
            auth_file.write_text('{"token":"token-ok"}', encoding="utf-8")
        reply = {}
    else:
        assert authenticated
        if method == "session/new":
            assert params["mcpServers"] == []
            session_id = str(len(sessions) + 1)
            sessions[session_id] = {"model": "fixture-default", "effort": None}
            reply = {"sessionId": session_id, "models": {
                "currentModelId": "fixture-default", "availableModels": [
                    {"modelId": "fixture-default", "name": "默认测试模型"},
                    {"modelId": "fixture-selected", "name": "可选测试模型",
                     "_meta": {"supportsReasoning": True}},
                ]}, "configOptions": [{"id": "thought_level", "options": [{"value": "high"}]}]}
        else:
            session_id = params["sessionId"]
            current = sessions[session_id]
            if method == "session/set_model":
                current["model"] = params["modelId"]
                reply = {}
            elif method == "session/set_config_option":
                assert params["configId"] == "thought_level"
                current["effort"] = params["value"]
                reply = {}
            elif method == "session/cancel":
                pending_id = current.pop("pending_id", None)
                if pending_id is not None:
                    # 模拟真实 WorkBuddy CLI 取消请求时返回 JSON-RPC error（Request cancelled）
                    print(json.dumps({
                        "jsonrpc": "2.0",
                        "id": pending_id,
                        "error": {"code": -32800, "message": "Request cancelled"},
                    }), flush=True)
                continue
            else:
                assert method == "session/prompt"
                if current.get("prompted") and session_id != last_prompt_session_id:
                    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {
                        "code": -32603, "message": "Internal error",
                        "data": {"details": f"Session not found: {session_id}"},
                    }}), flush=True)
                    continue
                text = params["prompt"][0]["text"]
                def update(event, sid=session_id):
                    print(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                      "params": {"sessionId": sid, "update": event}}), flush=True)

                def usage(message_id, counts, sid=session_id):
                    update({"sessionUpdate": "usage_update", "used": 8000, "size": 64000,
                            "_meta": {"codebuddy.ai/messageId": message_id, "usage": counts}}, sid)

                if current["model"] != "fixture-default" or "模拟超时" in text:
                    update({"sessionUpdate": "usage_update", "used": 8000, "size": 64000})
                    usage("other", {"inputTokens": 900, "outputTokens": 900}, "another-session")
                    usage("first", {"inputTokens": 28, "outputTokens": 2})
                    usage("first", {"inputTokens": 28, "outputTokens": 6, "totalTokens": 34,
                                    "cacheReadInputTokens": 12})
                    usage("second", {"prompt_tokens": 4, "completion_tokens": 2})
                if "模拟超时" in text:
                    current["pending_id"] = message["id"]
                    continue
                assert "输出结构" in text and "窗外落雪" in text
                event = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text",
                         "text": json.dumps(current)}}
                update(event)
                current["prompted"] = True
                last_prompt_session_id = session_id
                reply = {"stopReason": "end_turn"}
                if current["model"] == "fixture-default":
                    reply["usage"] = {"input_tokens": 32, "output_tokens": 8}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": reply}), flush=True)
'''


@unittest.skipIf(os.name == "nt", "WorkBuddy Lite 使用 Unix 套接字与子进程存活管道")
class WorkBuddyLiteTests(unittest.IsolatedAsyncioTestCase):
    def _start_broker(self, root, cli, extra_env):

        env = {**os.environ, "SUBTEXT_WORKBUDDY_BIN": str(cli), **extra_env}
        process = subprocess.Popen(
            engine_command("broker", root / "library.sqlite3"), env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

        process.stdin.flush()
        self.assertTrue(select.select([process.stdout], [], [], 5)[0], "broker startup timed out")
        endpoint = json.loads(process.stdout.readline())
        return process, endpoint

    def _stop_broker(self, process, endpoint):
        try:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            stderr_text = process.stderr.read().decode() if process.stderr and not process.stderr.closed else ""
        finally:
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream and not stream.closed:
                    stream.close()
        self.assertEqual(process.returncode, 0, stderr_text)
        if not endpoint["socket_path"].startswith("tcp://"):
            self.assertFalse(Path(endpoint["socket_path"]).exists())

    async def test_login_catalog_selection_timeout_cancel_and_persistence_across_restart(self):
        with TemporaryDirectory(prefix="subtext-wb-test-") as temp:
            root = Path(temp)
            cli = root / "cli/bin/codebuddy"
            cli.parent.mkdir(parents=True)
            dist = cli.parent.parent / "dist"
            dist.mkdir()
            (dist / "codebuddy-lite-wb.mjs").touch()
            cli.write_text(f"#!{sys.executable}\n" + FAKE_CLI, encoding="utf-8")
            cli.chmod(0o700)
            store_file = root / "mock-keychain.b64"
            store_env = {"SUBTEXT_WORKBUDDY_TEST_STORE": str(store_file)}

            # 1. 首次启动、浏览器登录、模型调用、超时与取消均保留会话
            process, endpoint = self._start_broker(root, cli, store_env)
            try:
                selected_env = {
                    "SUBTEXT_WORKBUDDY_BIN": str(cli),
                    "SUBTEXT_WORKBUDDY_SOCKET": endpoint["socket_path"],
                    "SUBTEXT_WORKBUDDY_SESSION_TOKEN": endpoint["token"],
                    **store_env,
                }
                with patch.dict(os.environ, {**selected_env, "SUBTEXT_WORKBUDDY_SESSION_TOKEN": "wrong"}):
                    with self.assertRaises(engine.EngineError):
                        await engine.workbuddy_broker_request("login")
                with patch.dict(os.environ, selected_env):
                    self.assertEqual((await engine.probe("workbuddy"))["login_state"], "required")
                    self.assertEqual((await engine.workbuddy_broker_request("login"))["login_state"], "pending")
                    for _ in range(80):
                        status = await engine.probe("workbuddy")
                        if status["login_state"] != "pending":
                            break
                        await asyncio.sleep(0.05)
                    self.assertEqual(status["login_state"], "ready", status.get("detail"))
                    self.assertTrue(store_file.is_file(), "persisted auth store should be created")
                    self.assertEqual([model["id"] for model in status["models"]],
                                     ["fixture-default", "fixture-selected"])
                    self.assertEqual(status["models"][1]["efforts"], ["high"])
                    preview = {"provider": "workbuddy", "model": "fixture-selected", "effort": "high"}
                    for adapter in (PassageModel, ResearchModel, engine.StructuredModel):
                        model = adapter(preview)
                        result = await model.request("检查选择的模型。", {"text": "窗外落雪"}, {"type": "object"})
                        self.assertEqual(result["model"], "fixture-selected")
                        self.assertEqual(result["effort"], "high")
                        self.assertEqual(model.last_usage, {"prompt_tokens": 32, "completion_tokens": 8})
                    default = engine.StructuredModel({**preview, "model": None, "effort": None})
                    result = await default.request("检查默认模型。", {"text": "窗外落雪"}, {"type": "object"})
                    self.assertEqual(result["model"], "fixture-default")
                    self.assertEqual(default.last_usage, {"prompt_tokens": 32, "completion_tokens": 8})
                    # 连续步进复用会话。交错运行其他任务后，续用的会话已从 CLI 内存淘汰。
                    research = ResearchModel(preview, reuse_session=True)
                    await research.request("第一步。", {"text": "窗外落雪"}, {"type": "object"})
                    first_session = research._wb_session_box["session_id"]
                    await research.request("第二步。", {"text": "窗外落雪"}, {"type": "object"})
                    self.assertEqual(research._wb_session_box["session_id"], first_session)
                    await default.request("并行任务。", {"text": "窗外落雪"}, {"type": "object"})
                    result = await research.request("第三步。", {"text": "窗外落雪"}, {"type": "object"})
                    self.assertNotEqual(research._wb_session_box["session_id"], first_session)
                    self.assertEqual(result["model"], "fixture-selected")
                    self.assertEqual(result["effort"], "high")
                    self.assertEqual(research.last_usage, {"prompt_tokens": 32, "completion_tokens": 8})
                    # 超时中断保留登录态
                    slow = engine.StructuredModel({**preview, "model": "fixture-default", "effort": None}, timeout=1)
                    with self.assertRaisesRegex(engine.EngineError, "登录状态已保留"):
                        await slow.request("模拟超时", {"text": "窗外落雪"}, {"type": "object"})
                    self.assertEqual(slow.last_usage, {"prompt_tokens": 32, "completion_tokens": 8})
                    self.assertEqual((await engine.probe("workbuddy"))["login_state"], "ready")
                    # 外部取消保留登录态
                    raw = engine.StructuredModel({**preview, "model": "fixture-default", "effort": None}, timeout=30)
                    usage_db = root / "usage.sqlite3"
                    metered = engine.MeteredModel(raw, usage_db, "research_turn")
                    cancellable = asyncio.create_task(
                        metered.request("模拟超时", {"text": "窗外落雪"}, {"type": "object"})
                    )
                    for _ in range(100):
                        if raw.last_usage == {"prompt_tokens": 32, "completion_tokens": 8}:
                            break
                        await asyncio.sleep(0.01)
                    cancellable.cancel()
                    await asyncio.gather(cancellable, return_exceptions=True)
                    with closing(sqlite3.connect(usage_db)) as db:
                        row, = engine.usage_summary(db)["recent"]
                    self.assertEqual((row["status"], row["prompt_tokens"], row["completion_tokens"]),
                                     ("cancelled", 32, 8))
                    self.assertEqual((await engine.probe("workbuddy"))["login_state"], "ready")
            finally:
                self._stop_broker(process, endpoint)

            # 2. 模拟关闭软件后重新启动：无需重新登录，自动从钥匙串恢复会话
            process2, endpoint2 = self._start_broker(root, cli, store_env)
            try:
                selected_env2 = {
                    "SUBTEXT_WORKBUDDY_BIN": str(cli),
                    "SUBTEXT_WORKBUDDY_SOCKET": endpoint2["socket_path"],
                    "SUBTEXT_WORKBUDDY_SESSION_TOKEN": endpoint2["token"],
                    **store_env,
                }
                with patch.dict(os.environ, selected_env2):
                    restored = await engine.probe("workbuddy")
                    self.assertEqual(restored["login_state"], "ready", restored.get("detail"))
                    model2 = engine.StructuredModel({"provider": "workbuddy", "model": "fixture-selected", "effort": "high"})
                    res2 = await model2.request("重启后无需重登直接调用。", {"text": "窗外落雪"}, {"type": "object"})
                    self.assertEqual(res2["model"], "fixture-selected")
                    # 主动退出登录后清除持久凭据
                    await engine.workbuddy_broker_request("logout")
                    self.assertFalse(store_file.exists())
                    with self.assertRaisesRegex(engine.EngineError, "登录 WorkBuddy"):
                        await model2.request("检查退出。", {"text": "窗外落雪"}, {"type": "object"})
            finally:
                self._stop_broker(process2, endpoint2)

    async def test_tcp_loopback_transport_for_windows_compatibility(self):
        """验证 Windows 使用的 127.0.0.1 回环 TCP 代理 + 随机会话 Token 鉴权全流程。"""
        with TemporaryDirectory(prefix="subtext-wb-tcp-") as directory:
            root = Path(directory)
            cli = root / "cli/bin/codebuddy"
            cli.parent.mkdir(parents=True)
            dist = cli.parent.parent / "dist"
            dist.mkdir()
            (dist / "codebuddy-lite-wb.mjs").touch()
            cli.write_text(f"#!{sys.executable}\n" + FAKE_CLI, encoding="utf-8")
            cli.chmod(0o700)
            store_file = root / "persisted_tcp.store"
            tcp_env = {
                "SUBTEXT_WORKBUDDY_TEST_STORE": str(store_file),
                "SUBTEXT_WORKBUDDY_TRANSPORT": "tcp",
            }
            process, endpoint = self._start_broker(root, cli, tcp_env)
            try:
                self.assertTrue(endpoint["socket_path"].startswith("tcp://127.0.0.1:"), endpoint)
                selected_env = {
                    "SUBTEXT_WORKBUDDY_BIN": str(cli),
                    "SUBTEXT_WORKBUDDY_SOCKET": endpoint["socket_path"],
                    "SUBTEXT_WORKBUDDY_SESSION_TOKEN": endpoint["token"],
                    **tcp_env,
                }
                with patch.dict(os.environ, selected_env):
                    await engine.workbuddy_broker_request("login")
                    for _ in range(40):
                        status = await engine.probe("workbuddy")
                        if status["login_state"] != "pending":
                            break
                        await asyncio.sleep(0.05)
                    self.assertEqual(status["login_state"], "ready", status.get("detail"))
                    model = ResearchModel(
                        {"provider": "workbuddy", "model": "fixture-selected", "effort": "high"},
                        reuse_session=False,
                        priority="high",
                    )
                    res = await model.request("验证 Windows TCP 通道。", {"text": "窗外落雪"}, {"type": "object"})
                    self.assertEqual(res["model"], "fixture-selected")
                    self.assertEqual(res["effort"], "high")
                # 错误 Token 必须被回环 TCP 代理拒绝
                bad_env = {**selected_env, "SUBTEXT_WORKBUDDY_SESSION_TOKEN": "wrong-token"}
                with patch.dict(os.environ, bad_env):
                    with self.assertRaises(engine.EngineError):
                        await engine.workbuddy_broker_request("catalog")
            finally:
                self._stop_broker(process, endpoint)


if __name__ == "__main__":
    unittest.main()
