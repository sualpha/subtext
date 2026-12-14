import asyncio
import base64
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from agent_runtime import CancelToken, ctl, slot
from agent_router import AgentRouter, TaskStore, router_now
from rlm_runner import _rlm_valid_checkpoint, execute_rlm_map_chapters
from research_harness import ResearchHarnessRuntime
from test_engine_ipc import engine_command
from backend.tests import BACKEND_ROOT
from workspace_backup import create_backup


class CancelTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_token_eof_and_lines(self):
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        lines = []
        token = CancelToken.install(asyncio.get_running_loop(), lines.append, fd=read)
        try:
            os.write(write, b'{"kind":"user_reply"}\n{"kind":"router_grant","req_id":"0"}\n{"kind":"steer"}\n')
        finally:
            os.close(write)
        await asyncio.wait_for(token.event.wait(), 2)
        token.close()
        self.assertEqual([json.loads(line)["kind"] for line in lines], ["user_reply", "steer"])

    async def test_pool_unlimited_default(self):
        original = ctl.emit
        ctl.emit = lambda *_args, **_kwargs: self.fail("unconfigured pool must use no frames")
        try:
            entered = asyncio.Event()
            async with slot("provider:test"):
                async with slot("provider:test"):
                    entered.set()
            self.assertTrue(entered.is_set())
        finally:
            ctl.emit = original


class RouterTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory(prefix="Subtext 路由 ")
        self.addCleanup(root.cleanup)
        self.db = Path(root.name) / "书库.sqlite3"
        self.cli = self.db.parent / "cli.py"
        self.cli.write_text(f"""
import runpy
import sys
from pathlib import Path
if sys.argv[1] == "router":
    sys.path.insert(0, {str(BACKEND_ROOT / "core")!r})
    from agent_router import router_main
    sys.argv.pop(1)
    router_main(Path(__file__), {{f"fixture_{{index}}" for index in range(20)}})
else:
    engine = sys.argv.pop(1)
    runpy.run_path(str(Path(__file__).with_name(engine + ".py")), run_name="__main__")
""", encoding="utf-8")
        self.fixture_count = 0
        self.addCleanup(self.close_router)
        self.start_router()

    def start_router(self):
        self.router = subprocess.Popen(engine_command("router", self.db, cli=self.cli), stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=os.environ.copy())
        self.token = "a" * 64
        self.send("hello", protocol=1)
        self.assertEqual(self.read()["kind"], "ready")

    def close_router(self):
        if self.router.poll() is None:
            self.send("shutdown")
        try:
            self.router.communicate(timeout=7)
        except subprocess.TimeoutExpired:
            self.router.kill()
            self.router.communicate()

    def send(self, op, **fields):
        self.router.stdin.write(json.dumps({"op": op, "token": self.token, **fields}, ensure_ascii=False).encode() + b"\n")
        self.router.stdin.flush()

    def read(self):
        frame = self.router.stdout.readline()
        if not frame:
            self.fail("Router stopped before replying")
        return json.loads(frame)

    def spawn(self, task_id, source, kind="research_turn", meta=None):
        engine = f"fixture_{self.fixture_count}"
        self.fixture_count += 1
        self.cli.with_name(f"{engine}.py").write_text(source, encoding="utf-8")
        self.send("spawn", task_id=task_id, engine_key=engine, task_kind=kind,
                  meta={"send_grant": {"grant_id": "fixture-grant"}, **(meta or {})})
        return engine

    def collect(self, tasks):
        data = {name: bytearray() for name in tasks}
        exits = {}
        while len(exits) < len(tasks):
            frame = self.read()
            if frame["kind"] == "out":
                data[frame["task_id"]].extend(base64.b64decode(frame["data"]))
            elif frame["kind"] == "exit":
                exits[frame["task_id"]] = frame
            else:
                self.fail(frame)
        return data, exits

    def test_router_frame_roundtrip_and_token(self):
        # UTF-8 sequence boundaries may sit anywhere in the byte stream.
        source = """import sys
assert sys.stdin.buffer.readline().strip().decode() == '开始'
sys.stdin.buffer.read()
sys.stdout.buffer.write(('桥水😀' * 900000).encode())
"""
        engine = self.spawn("roundtrip", source)
        self.send("kill", task_id="roundtrip", token="invalid")
        self.send("stdin", task_id="roundtrip", data=base64.b64encode("开始\n".encode()).decode())
        self.send("close_stdin", task_id="roundtrip")
        data, exits = self.collect(["roundtrip"])
        direct = subprocess.run(engine_command(engine, self.db, cli=self.cli),
                                input="开始\n".encode(), capture_output=True, check=True)
        self.assertEqual(data["roundtrip"], direct.stdout)
        self.assertGreater(len(direct.stdout), 8 * 1024 * 1024)
        self.assertEqual(exits["roundtrip"]["code"], 0)

    def test_pool_limit_when_configured(self):
        from backend.tests import backend_file
        runtime = backend_file("agent_runtime.py").read_text(encoding="utf-8")
        source = runtime + """
async def main():
    token = CancelToken.install(asyncio.get_running_loop())
    async with slot("provider:fixture"):
        print("start", flush=True)
        await asyncio.sleep(0.08)
        print("end", flush=True)
    token.close()
asyncio.run(main())
"""
        # Start clean Router with one explicit fixture pool.
        self.close_router()
        with patch.dict(os.environ, {"SUBTEXT_POOL_LIMITS": '{"provider:fixture":1}'}):
            self.start_router()
        self.spawn("first", source)
        self.spawn("second", source)
        observed = []
        exits = 0
        while exits < 2:
            frame = self.read()
            if frame["kind"] == "out":
                observed.extend(base64.b64decode(frame["data"]).splitlines())
            elif frame["kind"] == "exit":
                exits += 1
        self.assertEqual(observed, [b"start", b"end", b"start", b"end"])

    def test_router_parallel_isolation_and_idempotency(self):
        # Keep the worker alive through stdin EOF so kill must terminate it.
        waiting = "from threading import Event\nEvent().wait(10)\n"
        self.spawn("one", waiting, meta={"idempotency_key": "same"})
        self.spawn("again", waiting, meta={"idempotency_key": "same"})
        self.assertEqual(self.read()["existing_task_id"], "one")
        self.spawn("two", "import sys\nsys.stdout.buffer.write('图谱\\n'.encode())\n", "knowledge_build")
        self.spawn("three", "import sys\nsys.stdout.buffer.write(b'Wiki\\n')\n", "wiki_compile")
        self.send("kill", task_id="one")
        data, exits = self.collect(["one", "two", "three"])
        self.assertEqual(exits["one"]["reason"], "cancelled")
        self.assertNotEqual(exits["one"]["code"], 0)
        self.assertEqual(data["two"], "图谱\n".encode())
        self.assertEqual(data["three"], b"Wiki\n")

    def test_suggestion_rules_no_egress(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE source_documents(document_id TEXT, text_hash TEXT, char_count INTEGER);
                INSERT INTO source_documents VALUES ('new','new-hash',60000);
                CREATE TABLE llm_wiki_pages(document_id TEXT, snapshot_hash TEXT);
                INSERT INTO llm_wiki_pages VALUES ('new','new-hash');
                CREATE TABLE knowledge_scan_ranges(document_id TEXT, snapshot_hash TEXT);
                INSERT INTO knowledge_scan_ranges VALUES ('new','new-hash');
            """)
            db.commit()
        event = {"document_id": "new", "old_document_id": "old", "old_snapshot_hash": "old-hash", "new_chapters": 2}
        for _ in range(2):
            self.send("event", type="document.snapshot_carried_forward", payload=event, request_id="event")
            self.assertTrue(self.read()["data"]["build_local_index"])
        self.send("suggestions", request_id="suggestions")
        suggestions = self.read()["data"]  # 读取两项实际生成的建议。
        self.assertEqual({s["action_kind"] for s in suggestions}, {"open_wiki_compile"})  # 保留原有建议规则的断言。
        self.send("ack_suggestion", suggestion_id=suggestions[0]["suggestion_id"], action="dismissed", request_id="delete-suggestion")  # 模拟任务中心删除一条建议。
        self.assertEqual(self.read()["kind"], "reply")  # 等待删除持久生效。
        self.send("event", type="document.snapshot_carried_forward", payload=event, request_id="replay-event")  # 重放同一规则事件。
        self.assertEqual(self.read()["kind"], "reply")  # 事件正常完成。
        self.send("suggestions", request_id="remaining-suggestions")  # 已删除建议应持续从待处理中移除。
        self.assertEqual(self.read()["data"], [])  # 保留其他建议。
        self.send("list", request_id="tasks")
        self.assertEqual(self.read()["data"], [])
        self.send("event", type="document.deleted", payload={"document_id": "new"})
        self.send("suggestions", request_id="suggestions")
        self.assertEqual(self.read()["data"], [])

    def test_deletes_inactive_records_through_router(self):  # 验证 IPC 删除、幂等与旧库兼容。
        self.close_router()  # 在路由器启动前构造上一版本的任务表。
        with closing(sqlite3.connect(self.db)) as db, db:  # 恢复删除列加入前的表结构。
            db.execute("ALTER TABLE agent_tasks DROP COLUMN deleted_at")
            now = router_now()  # 保证历史记录落在当前列表的时间范围以内。
            db.executemany("""INSERT INTO agent_tasks
                (task_id,kind,parent_id,label,state,resumable,resume_payload,created_at,updated_at)
                VALUES (?,'wiki_compile',?,'测试预编译',?,?, '{}',?,?)""", (
                ("parent", None, "paused", 1, now, now),  # 已经有续跑产物的旧任务。
                ("history", "parent", "done", 0, now, now),  # 隐藏此记录时仍要保留旧任务的续跑限制。
                ("pending", None, "interrupted", 1, now, now),  # 待处理任务和中断提示一起消失。
            ))
        self.start_router()  # 真实启动命令迁移旧库并生成中断建议。
        waiting = "import sys\nsys.stdin.buffer.read()\n"  # 保持一个真实任务运行以验证保护条件。
        self.spawn("live", waiting)  # 使用工作进程正常入口。
        for task_id, removable in (("live", False), ("history", True), ("pending", True), ("pending", True)):  # 活动任务受保护，重复删除安全。
            self.send("delete_task", task_id=task_id, request_id="remove")  # 通过受凭据保护的 Router 通道提交。
            self.assertIs(self.read()["data"], removable)  # 校验后端对每条记录的响应。
        self.send("list", request_id="remaining")  # 重新请求列表验证持久状态。
        remaining = {row["task_id"]: row for row in self.read()["data"]}  # 同时检查待处理与历史投影。
        self.assertEqual(set(remaining), {"live", "parent"})  # 删除的记录不会混进其他页签。
        self.assertEqual(remaining["parent"]["resumable"], 0)  # 历史删除不会重新开放已经续跑过的父记录。
        self.send("resume", task_id="pending", request_id="deleted-resume")  # 旧界面留存的请求也不能续跑已删除记录。
        self.assertEqual(self.read()["kind"], "error")  # 受控续跑入口明确拒绝请求。
        self.send("suggestions", request_id="remaining-suggestions")  # 删除最后一条断点时，中断提示应同步更新。
        self.assertEqual(self.read()["data"], [])  # 不再提示已经删除的待处理任务。
        self.send("close_stdin", task_id="live")  # 正常完成测试工作进程。
        self.collect(["live"])  # 等工作进程退出再重开路由器。
        self.close_router()  # 清除进程内状态，校验本地记录。
        self.start_router()  # 模拟用户重新打开应用。
        self.send("list", request_id="after-restart")  # 从数据库重新读取任务投影。
        self.assertEqual({row["task_id"] for row in self.read()["data"]}, {"live", "parent"})  # 已删除记录重启后仍然不可见。


class WatchdogTests(unittest.TestCase):
    def test_watchdog_stall_and_dead(self):
        def fixture(last_alive, last_progress):
            actions = []
            worker = SimpleNamespace(kind="research_turn", last_alive=last_alive,
                                     last_progress=last_progress, abort_at=None)
            def abort(reason):
                actions.append(reason)
                worker.abort_at = 1000
            worker.abort = abort
            worker.kill = lambda: actions.append("kill")
            return worker, actions

        silent, silent_actions = fixture(969, 999)
        AgentRouter.inspect_worker(silent, 1000)
        self.assertEqual(silent_actions, ["watchdog_stall", "kill"])
        stalled, stalled_actions = fixture(999, 399)
        AgentRouter.inspect_worker(stalled, 1000)
        AgentRouter.inspect_worker(stalled, 1019)
        self.assertEqual(stalled_actions, ["watchdog_stall"])
        AgentRouter.inspect_worker(stalled, 1021)
        self.assertEqual(stalled_actions, ["watchdog_stall", "kill"])

    def test_harness_repeat_call_guard(self):
        runtime = ResearchHarnessRuntime(None, None)
        self.assertIsNone(runtime._guard_tool_call("search_lexical", {"query":"雪", "limit":5}))
        self.assertIsNone(runtime._guard_tool_call("search_lexical", {"limit":5, "query":"雪"}))
        self.assertIn("收束", runtime._guard_tool_call("search_lexical", {"query":"雪", "limit":5})["error"])
        self.assertFalse(runtime.loop_guard_triggered)
        runtime._guard_tool_call("search_lexical", {"query":"雪", "limit":5})
        self.assertTrue(runtime.loop_guard_triggered)


class RlmResumeTests(unittest.IsolatedAsyncioTestCase):
    async def test_resumes_only_verified_chapter_units(self):
        parts = ["窗外落雪，青石上铺满落叶。", "远处河面传来船家的琴声。"]
        text = "".join(parts)
        snap = hashlib.sha256(text.encode()).hexdigest()
        doc = SimpleNamespace(document_id="fixture", snapshot_hash=snap, title="合成原文",
                              scope_start=0, scope_end=len(text))
        chapters = [{"chapter_index": idx, "title": str(idx), "start_offset": start, "end_offset": end}
                    for idx, (start, end) in enumerate([(0, len(parts[0])), (len(parts[0]), len(text))], 1)]
        emitted = []
        calls = []

        async def request(_prompt, payload, _schema):
            calls.append(payload["chapter_index"])
            return {"relevant": True, "chapter_summary": "环境描写", "findings": [{
                "point": "本章描写景物", "claim_type": "explicit_fact", "verbatim_quote": payload["chapter_text"],
            }]}

        def control(kind, **fields):
            if kind == "unit_done":
                emitted.append(fields)

        with TemporaryDirectory() as root:
            path = Path(root) / "library.sqlite3"
            store = TaskStore(str(path))
            self.addCleanup(store.close)

            async def scan():
                with patch.object(ctl, "enabled", True), patch.object(ctl, "emit", control), patch.object(
                    sys, "argv", ["fixture", str(path)]
                ):
                    return await execute_rlm_map_chapters(
                        doc, text, chapters, SimpleNamespace(request=request), map_question="景物描写"
                    )

            full = await scan()
            saved = json.loads(json.dumps(emitted[0]))
            self.assertEqual(calls, [1, 2])
            def insert(db):
                db.execute("""INSERT INTO agent_tasks(task_id,kind,document_id,snapshot_hash,label,state,created_at,updated_at)
                    VALUES ('old','research_turn',?,?,'Fixture','interrupted',?,?)""",
                    (doc.document_id, snap, router_now(), router_now()))
                db.execute("INSERT INTO agent_task_units VALUES ('old',?,?,?,?,?)",
                           (saved["unit_key"], snap, saved["digest"], json.dumps(saved["payload"]), router_now()))
            store.run(insert)
            calls.clear()
            resumed = await scan()
            self.assertEqual(calls, [2])
            self.assertEqual(resumed["chapter_results"], full["chapter_results"])
            saved["payload"]["findings"][0]["verbatim_quote"] = "被篡改的句子"
            tampered = json.dumps(saved["payload"], sort_keys=True, ensure_ascii=False)
            store.run(lambda db: db.execute("UPDATE agent_task_units SET payload_json=?,digest=?",
                                           (tampered, hashlib.sha256(tampered.encode()).hexdigest())).rowcount)
            calls.clear()
            self.assertEqual((await scan())["chapter_results"], full["chapter_results"])
            self.assertEqual(calls, [1, 2])


class PersistenceTests(unittest.TestCase):
    def test_task_store_state_machine_and_backup_excludes_live_tasks(self):
        with TemporaryDirectory() as root:
            db_path = Path(root) / "library.sqlite3"
            target = Path(root) / "backup.zip"
            store = TaskStore(str(db_path))
            try:
                def insert(db):
                    for task_id, state in (("live", "running"), ("completed", "done")):
                        db.execute("""INSERT INTO agent_tasks(task_id,kind,label,state,resumable,created_at,updated_at)
                                   VALUES (?,'research_turn','Test',?,1,?,?)""",
                                   (task_id, state, router_now(), router_now()))
                        db.execute("INSERT INTO agent_task_units VALUES (?,'unit','hash','digest',NULL,?)",
                                   (task_id, router_now()))
                store.run(insert)
                self.assertEqual(create_backup(db_path, target)["manifest"]["format_version"], 2)
                with ZipFile(target) as archive:
                    extracted = archive.extract("library.sqlite3", Path(root) / "restored")
                with closing(sqlite3.connect(extracted)) as db:
                    self.assertEqual(db.execute("SELECT task_id FROM agent_tasks").fetchall(), [("completed",)])
                    self.assertEqual(db.execute("SELECT task_id FROM agent_task_units").fetchall(), [("completed",)])
            finally:
                store.close()
            store = TaskStore(str(db_path))
            try:
                self.assertEqual(store.run(lambda db: db.execute(
                    "SELECT state FROM agent_tasks WHERE task_id='live'").fetchone()[0]), "interrupted")
            finally:
                store.close()

    def test_rlm_resume_reverifies_quotes(self):
        text = "窗外落雪，青石上铺满落叶。"
        chapter = {"chapter_index": 1, "start_offset": 0, "end_offset": len(text)}
        quote = text[:8]
        finding = {"start_offset": 0, "end_offset": 8, "verbatim_quote": quote,
                   "quote_hash": hashlib.sha256(quote.encode()).hexdigest()}
        checkpoint = {**chapter, "findings": [finding], "dropped_unmatched_quotes": 0}
        self.assertTrue(_rlm_valid_checkpoint(checkpoint, chapter, text))
        finding["verbatim_quote"] = "伪造的引文不复用"
        self.assertFalse(_rlm_valid_checkpoint(checkpoint, chapter, text))
