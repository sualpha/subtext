import asyncio
import json
import os  # 隔离本机 Codex 设置和测试书库。
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, nullcontext  # 模拟可用 with 打开的 Windows 注册表句柄。
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch  # 使用 Mock 隔离注册表数据，避免依赖实际安装。

import corpus
import engine_settings as engine
from test_engine_ipc import engine_command, engine_input


CLI_FIXTURE = r"""
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    method = message["method"]
    request_id = message.get("id")
    if request_id is None:
        continue
    if method == "initialize":
        result = {}
    elif method == "account/read":
        assert message["params"] == {"refreshToken": False}
        result = {"account": {"type": "chatgpt", "token": "fake-secret"}}
    elif method == "model/list":
        result = {"data": [{
            "model": "demo-codex", "displayName": "Demo Codex", "isDefault": True,
            "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
        }, {"model": "hidden", "hidden": True}], "nextCursor": None}
    elif method == "session/new":
        assert message["jsonrpc"] == "2.0" and message["params"]["mcpServers"] == []
        result = {"models": {"availableModels": [{
            "modelId": "demo-workbuddy", "name": "Demo WorkBuddy",
            "_meta": {"supportsReasoning": True},
        }]}, "configOptions": [{"id": "thought_level", "options": [{"value": "medium"}]}]}
    else:
        raise AssertionError("unexpected request")
    print(json.dumps({"id": request_id, "result": result}), flush=True)
"""


class EnginePreferencesTests(unittest.TestCase):
    def test_preserves_preferences_per_engine_without_account_fields(self):
        with closing(sqlite3.connect(":memory:")) as db:
            self.assertEqual(engine.read_preferences(db), {"active": None, "profiles": {}})
            engine.save_preferences(db, "codex", "demo-codex", "high")
            saved = engine.save_preferences(db, "workbuddy", None, None)
            self.assertEqual(saved, {
                "active": "workbuddy",
                "profiles": {
                    "codex": {"model": "demo-codex", "effort": "high"},
                    "workbuddy": {"model": None, "effort": None},
                },
            })

    def test_persists_across_the_same_python_ipc_process_boundary(self):

        with tempfile.TemporaryDirectory() as directory:
            command = engine_command("settings", Path(directory) / "library.sqlite3")

            def send(request):
                child = subprocess.run(command, input=engine_input(request),
                                       capture_output=True, check=True, timeout=5)
                return json.loads(child.stdout)

            self.assertEqual(send({"command": "save", "provider": "codex", "model": "demo",
                                   "effort": "medium"})["status"], "success")
            self.assertEqual(send({"command": "preferences"})["data"], {
                "active": "codex", "profiles": {"codex": {"model": "demo", "effort": "medium"}}
            })
            self.assertEqual(send({"command": "save", "provider": "unknown"})["status"], "failure")

    def test_invalid_settings_do_not_replace_saved_profile(self):
        with closing(sqlite3.connect(":memory:")) as db:
            initial = engine.save_preferences(db, "codex", "demo-codex", None)
            with self.assertRaises(engine.EngineError):
                engine.save_preferences(db, "codex", None, "high")
            with self.assertRaises(engine.EngineError):
                engine.save_preferences(db, "codex", "bad\nmodel", None)
            self.assertEqual(engine.read_preferences(db), initial)

    def test_codex_installation_preference_is_used_by_unified_engine(self):  # 保存的 CLI 路径应和统一首选模型一起生效。
        with tempfile.TemporaryDirectory() as directory:  # 使用独立书库避免影响本机设置。
            library = Path(directory) / "library.sqlite3"  # 与研究进程共享偏好位置。
            choices = ["codex-old", "codex-new"]  # 模拟检测到的两份安装。
            with patch.dict(os.environ, {"SUBTEXT_ENGINE_LIBRARY": str(library), "SUBTEXT_CODEX_BIN": ""}), patch.object(engine, "codex_installations", return_value=choices), patch.object(engine, "_codex_version", return_value="0.147.0"):  # 固定发现顺序和版本。
                self.assertEqual(engine.find_codex().argv, (choices[0],))  # 旧书库沿用自动发现。
                with closing(sqlite3.connect(library)) as db:  # 打开独立测试书库。
                    engine.save_preferences(db, "codex", "demo", None, choices[1])  # 保存两份安装中的第二份。
                    with self.assertRaises(engine.EngineError):  # 拒绝已发现列表之外的路径。
                        engine.save_preferences(db, "codex", "incorrect", None, "unknown-codex")  # 无效路径不得覆盖原模型。
                    for role in ("research", "verification", "companion"):  # 新版研究和复核共享首选引擎。
                        profile = engine.resolve_task_profile(db, role)  # 使用当前主分支的统一配置。
                        self.assertEqual(profile["model"], "demo")  # 验证其他模型未覆盖首选设置。
                        self.assertEqual(engine.StructuredModel(profile).cli.argv, (choices[1],))  # 验证实际客户端使用所选路径。
                choices.pop()  # 模拟已选安装被卸载。
                self.assertEqual(engine.find_codex().argv, (choices[0],))  # 剩下一份时自动采用。

    def test_codex_discovery_keeps_mac_application_fallback(self):  # Mac 桌面进程仍可找到应用包内置的 CLI。
        with tempfile.TemporaryDirectory() as directory:  # 模拟当前用户的应用目录。
            home = Path(directory)  # 将测试目录作为主目录。
            binary = home / "Applications/Codex.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"  # 创建内置 CLI 路径。
            binary.parent.mkdir(parents=True)  # 创建模拟应用包资源目录。
            binary.touch(mode=0o700)  # 创建可执行的测试入口。
            with patch.dict(os.environ, {"SUBTEXT_CODEX_BIN": ""}), patch.object(engine.sys, "platform", "darwin"), patch.object(engine.Path, "home", return_value=home), patch.object(engine.os, "get_exec_path", return_value=[]), patch.object(engine.shutil, "which", return_value=None), patch.object(engine, "_windows_codex_app_paths", return_value=()):  # 模拟没有终端 PATH 的 Mac。
                self.assertIn(str(binary), engine.codex_installations())  # 延续已有的应用包探测。

    @unittest.skipUnless(os.name == "nt", "需要 Windows 的启动器规则")  # 在 Windows 使用真实文件路径。
    def test_codex_discovery_skips_unrelated_windows_shim(self):  # 同名批处理不应出现在安装选项中。
        with tempfile.TemporaryDirectory() as directory:  # 使用独立目录测试 PATH 优先级。
            root = Path(directory)  # 构造本机绝对路径。
            (root / "codex.bat").touch()  # 模拟其他工具注册的同名程序。
            launcher = root / "codex.cmd"  # 模拟 npm 安装的入口。
            launcher.touch()  # 创建标准启动文件。
            with patch.dict(os.environ, {"SUBTEXT_CODEX_BIN": "", "PATH": str(root), "PATHEXT": ".BAT;.CMD;.EXE"}), patch.object(engine.Path, "home", return_value=root):  # 故意让同名批处理在系统中优先。
                self.assertEqual(engine.codex_installations(include_desktop=False), [str(launcher)])  # 自动发现只采用标准入口。

    def test_usage_reports_unknown_without_provider_counts(self):
        with closing(sqlite3.connect(":memory:")) as db:
            self.assertEqual(engine.usage_summary(db)["recent"], [])
            engine.record_usage(db, "codex", "demo", "research_turn", 2, "completed")
            summary = engine.usage_summary(db)
            self.assertEqual(summary["today_calls"], 2)
            self.assertEqual(summary["total_calls"], 2)
            self.assertEqual(summary["tokens_status"], "unknown")
            self.assertEqual(len(summary["recent"]), 1)

    def test_compatible_stream_keeps_usage_when_stream_callback_interrupts(self):
        usage = {"input_tokens": 20, "output_tokens": 5,
                 "input_tokens_details": {"cached_tokens": 12},
                 "output_tokens_details": {"reasoning_tokens": 2}}
        events = [
            {"usage": usage},
            {"usage": {}, "choices": [{"delta": {"content": "{}"}}]},
        ]
        response = BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events))
        response.headers = {"Content-Type": "text/event-stream"}
        chunks = Mock(side_effect=asyncio.CancelledError)
        captured = []
        with patch.object(engine, "_use_keepalive_pool", return_value=False), \
             patch.object(engine.urllib.request, "urlopen", return_value=response) as opener:
            with self.assertRaises(asyncio.CancelledError):
                engine.openai_compat_chat_json(
                    "http://127.0.0.1:11434/v1", None, "demo", "测试", {},
                    on_chunk=chunks, on_usage=captured.append,
                )
        self.assertTrue(json.loads(opener.call_args.args[0].data)["stream_options"]["include_usage"])
        self.assertEqual(captured, [{"prompt_tokens": 20, "completion_tokens": 5}])

    def test_openai_compat_validates_https_and_stores_keys_outside_sqlite(self):
        with closing(sqlite3.connect(":memory:")) as db:
            with self.assertRaisesRegex(engine.EngineError, "HTTPS"):
                engine.save_compat_config(db, "http://api.example.com/v1", "远程")
            saved_keys = []
            with patch.object(engine, "store_api_key", side_effect=saved_keys.append), \
                 patch.object(engine, "load_api_key", return_value="sk-demo-key"), \
                 patch.object(engine, "keychain_available", return_value=True):
                cfg = engine.save_compat_config(db, "https://api.example.com/v1/", "示例端点", api_key="sk-demo-key")
                self.assertEqual(cfg["base_url"], "https://api.example.com/v1")
                self.assertFalse(cfg["is_local"])
                self.assertTrue(cfg["has_api_key"])
                self.assertEqual(saved_keys, ["sk-demo-key"])
                # 确认 SQLite 数据库里绝不出现明文密钥。
                dump = "\n".join(db.iterdump())
                self.assertNotIn("sk-demo-key", dump)

                engine.save_compat_config(db, "http://127.0.0.1:11434/v1", "本地 Ollama")
                engine.save_preferences(db, "openai_compat", "qwen2.5:14b", None)
                engine.record_usage(db, "openai_compat", "qwen2.5:14b", "research_turn", 2, "completed",
                                    prompt_tokens=320, completion_tokens=140)
                summary = engine.usage_summary(db)
                self.assertEqual(summary["tokens_status"], "reported")
                self.assertEqual(summary["reported_prompt_tokens"], 320)
                self.assertEqual(summary["reported_completion_tokens"], 140)

    def test_book_usage_migrates_existing_log_and_keeps_versions_separate(self):

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library = root / "library.sqlite3"
            book = root / "雪夜.txt"
            with closing(corpus.open_library(library)) as db:
                book.write_text("第一回 初雪", encoding="utf-8")
                first = corpus.import_document(db, book)["document"]["document_id"]
                book.write_text("第一回 新雪", encoding="utf-8")
                second = corpus.import_document(db, book)["document"]["document_id"]
                db.execute("""
                    CREATE TABLE ai_usage_records (
                        record_id INTEGER PRIMARY KEY, recorded_at TEXT, provider TEXT, model TEXT,
                        task_kind TEXT, calls INTEGER, status TEXT, prompt_tokens INTEGER, completion_tokens INTEGER
                    )
                """)
                db.execute("""
                    INSERT INTO ai_usage_records VALUES (1, '2026-01-01', 'codex', 'demo', 'research_turn',
                                                        2, 'completed', 90, 10)
                """)
                db.commit()
                self.assertEqual(engine.document_usage_summary(db, first), {
                    "document_id": first, "calls": 0, "prompt_tokens": None,
                    "completion_tokens": None, "unknown_calls": 0,
                })
                engine.record_usage(db, "codex", "demo", "research_turn", 1, "completed", 120, 25, document_id=first)
                engine.record_usage(db, "workbuddy", "demo", "research_turn", 1, "cancelled", document_id=first)
                engine.record_usage(db, "openai_compat", "demo", "embedding_search", 1, "completed", 8, 0, document_id=first)
                engine.record_usage(db, "codex", "demo", "research_turn", 1, "completed", 5, 1, document_id=second)
                engine.record_usage(db, "codex", "demo", "cross_work_compare", 1, "completed", 45, 4)
                global_usage = engine.usage_summary(db)
                self.assertEqual(global_usage["reported_prompt_tokens"], 268)
                self.assertEqual(global_usage["reported_completion_tokens"], 40)
                self.assertEqual(global_usage["today_calls"], 5)
                self.assertEqual(global_usage["unknown_calls"], 1)
                self.assertEqual(global_usage["providers"], [
                    {"provider": "codex", "calls": 5, "prompt_tokens": 260,
                     "completion_tokens": 40, "unknown_calls": 0},
                    {"provider": "openai_compat", "calls": 1, "prompt_tokens": 8,
                     "completion_tokens": 0, "unknown_calls": 0},
                    {"provider": "workbuddy", "calls": 1, "prompt_tokens": None,
                     "completion_tokens": None, "unknown_calls": 1},
                ])

            def read_usage(document_id):
                response = subprocess.run(
                    engine_command("settings", library), input=engine_input({
                        "command": "document_usage_summary", "document_id": document_id,
                    }), capture_output=True, check=True, timeout=5,
                )
                return json.loads(response.stdout)["data"]

            self.assertEqual(read_usage(first), {
                "document_id": first, "calls": 3, "prompt_tokens": 128,
                "completion_tokens": 25, "unknown_calls": 1,
            })
            self.assertEqual(read_usage(second), {
                "document_id": second, "calls": 1, "prompt_tokens": 5,
                "completion_tokens": 1, "unknown_calls": 0,
            })


@unittest.skipUnless(sys.platform == "win32", "需要 Windows 注册表接口和路径语义")  # 此回归用例验证 Windows 安装发现。
class WorkBuddyDiscoveryTests(unittest.TestCase):  # 覆盖桌面版安装到自定义目录的情况。
    def test_finds_custom_install_from_display_icon(self):  # 安装登记只提供图标路径时仍可发现 CLI。
        import winreg  # 使用真实注册表常量，模拟读取结果。

        with tempfile.TemporaryDirectory() as directory:  # 在隔离目录中模拟桌面版安装布局。
            root = Path(directory)  # 使用当前系统的 Windows 绝对路径。
            install = root / "Custom Apps, WorkBuddy"  # 安装目录同时包含空格与逗号。
            binary = install / "resources/app.asar.unpacked/cli/bin/codebuddy.exe"  # 构建随附 CLI 入口的实际布局。
            binary.parent.mkdir(parents=True)  # 建立随附 CLI 所在目录。
            binary.touch()  # 发现过程只检查入口文件，无需执行测试二进制。
            values = {"DisplayName": "WorkBuddy 5.5.6", "DisplayIcon": f'"{install / "WorkBuddy.exe"}",0'}  # 模拟省略 InstallLocation 的安装登记。

            def open_key(hive, name, _reserved, access):  # 只模拟有该记录的系统注册表视图。
                if hive == "uninstall" and name == "workbuddy":  # 返回单条 WorkBuddy 登记的句柄。
                    return nullcontext("entry")  # 复用上下文管理协议模拟关闭句柄。
                if hive == winreg.HKEY_LOCAL_MACHINE and access & winreg.KEY_WOW64_64KEY:  # 64 位系统视图包含安装项。
                    return nullcontext("uninstall")  # 返回卸载登记的父句柄。
                raise FileNotFoundError(name)  # 其余模拟视图没有安装记录。

            def query_value(_entry, field):  # 模拟值缺失时的注册表行为。
                if field not in values:  # 安装程序可能没有填写 InstallLocation。
                    raise FileNotFoundError(field)  # 触发针对 DisplayIcon 的回退。
                return values[field], winreg.REG_SZ  # 返回注册表字符串和类型。

            fake_paths = dict.fromkeys(("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"), str(root / "default"))  # 隔离系统上的默认安装路径。
            with patch.dict(engine.os.environ, {**fake_paths, "SUBTEXT_WORKBUDDY_BIN": ""}), patch.multiple(  # 禁用显式覆盖，并拦截注册表读取。
                winreg, OpenKey=Mock(side_effect=open_key), QueryValueEx=Mock(side_effect=query_value),  # 模拟对应视图和路径值。
                QueryInfoKey=Mock(return_value=(1, 0, 0)), EnumKey=Mock(return_value="workbuddy"),  # 模拟一条产品安装记录。
            ):  # 使用正常的自动发现入口进行验证。
                self.assertEqual(engine.find_workbuddy().argv, (str(binary),))  # 应定位到自定义目录下的 CLI。

    def test_companion_primary_profile_and_in_memory_key_cache_invalidation(self):
        with closing(sqlite3.connect(":memory:")) as db:
            engine.save_compat_config(db, "http://127.0.0.1:11434/v1", "本机")
            engine.save_preferences(db, "openai_compat", "main-70b", "high")
            # 即使旧版数据库存在 ai_task_routing 残留，也不得劫持当前首选引擎
            db.execute(
                "INSERT INTO ai_task_routing (role, provider, model, effort) VALUES ('companion', 'codex', 'old-route', 'high')"
            )
            db.commit()
            p1 = engine.resolve_companion_profile(db)
            self.assertEqual(p1["route_role"], "primary")
            self.assertEqual(p1["provider"], "openai_compat")
            self.assertEqual(p1["model"], "main-70b")
            self.assertEqual(p1["effective_effort"], "low")
            self.assertTrue(p1["ready"])
            # 重新保存首选引擎偏好会清理旧版 ai_task_routing 残留
            engine.save_preferences(db, "openai_compat", None, None)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ai_task_routing").fetchone()[0], 0)
            p2 = engine.resolve_companion_profile(db)
            self.assertFalse(p2["ready"])
            self.assertIn("模型标识", p2["error"])

        # 验证进程内短期凭据缓存命中与清除失效，绝不落盘
        engine.clear_api_key_cache()
        fake_proc = Mock(returncode=0, stdout="sk-cached-once\n")
        with patch.object(engine.sys, "platform", "darwin"), \
             patch.object(engine.Path, "is_file", return_value=True), \
             patch.object(engine.subprocess, "run", return_value=fake_proc) as run_mock:
            self.assertEqual(engine.load_api_key(), "sk-cached-once")
            self.assertEqual(engine.load_api_key(), "sk-cached-once")
            self.assertEqual(run_mock.call_count, 1)
            engine.delete_api_key()
            self.assertEqual(run_mock.call_count, 2)
            self.assertEqual(engine.load_api_key(), "sk-cached-once")
            self.assertEqual(run_mock.call_count, 3)
        engine.clear_api_key_cache()


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def run_catalog(self, method, acp):
        argv = (sys.executable, "-I", "-c", CLI_FIXTURE)
        with tempfile.TemporaryDirectory() as directory:
            process = await engine.spawn(engine.LocalCli(argv, {}), (), directory)
            try:
                return await asyncio.wait_for(method(engine.CatalogRpc(process, acp), directory), timeout=5)
            finally:
                await engine.stop_process(process)

    async def test_codex_reuses_login_and_returns_only_model_configuration(self):
        reply = await self.run_catalog(engine.codex_catalog, False)
        self.assertEqual(reply, {"logged_in": True, "models": [
            {"id": "demo-codex", "label": "Demo Codex", "efforts": ["high"], "preferred": True},
        ]})

    async def test_codex_probe_reports_and_uses_selected_installation(self):  # 目录探测应对应实际选中的安装。
        choices = ["codex-first", "codex-second"]  # 模拟两份不同的 CLI。
        detected = [*choices, "broken-cli"]  # 加入失效的候选。
        real_spawn = engine.spawn  # 复用已有的 RPC 子进程测试。

        async def spawn_fixture(cli, _args, cwd):  # 从被选中的安装返回固定模型目录。
            self.assertEqual(cli.argv, (choices[1],))  # 证明探测确实使用第二份安装。
            return await real_spawn(engine.LocalCli((sys.executable, "-I", "-c", CLI_FIXTURE), {}), (), cwd)  # 以测试数据模拟账号和目录。

        with patch.dict(os.environ, {"SUBTEXT_CODEX_BIN": ""}), patch.object(engine, "codex_installations", return_value=detected), patch.object(engine, "_codex_version", side_effect=lambda path: "0.147.0" if path in choices else None), patch.object(engine, "spawn", side_effect=spawn_fixture) as spawn:  # 将目录请求限制在测试进程中。
            status = await engine.probe("codex", choices[1])  # 预览暂选的第二份安装。
            self.assertEqual(status["codex_installations"], choices)  # 界面只收到通过验证的候选。
            self.assertEqual(status["codex_path"], choices[1])  # 标记实际探测路径。
            self.assertEqual(status["models"][0]["id"], "demo-codex")  # 返回对应模型。
            detected.clear()  # 模拟机器上没有可用入口。
            self.assertFalse((await engine.probe("codex"))["installed"])  # 零份安装时保留未安装状态。
            await engine.probe("codex", "unknown-program")  # 模拟过期或无效路径。
            spawn.assert_awaited_once()  # 零份安装和无效路径均不启动应用。

    async def test_workbuddy_reads_model_and_reasoning_from_acp(self):
        reply = await self.run_catalog(engine.workbuddy_catalog, True)
        self.assertEqual(reply["models"], [
            {"id": "demo-workbuddy", "label": "Demo WorkBuddy", "efforts": ["medium"], "preferred": False},
        ])


if __name__ == "__main__":
    unittest.main()
