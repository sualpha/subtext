"""Local stdio router. It runs only fixed sources supplied by the desktop host."""
import base64
import hashlib
import hmac
import json
import os
import queue
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROUTER_KINDS = {
    "research_turn": 600, "cross_work": 600, "knowledge_build": 900,
    "wiki_compile": 900, "passage": 600, "chapter_guide": 180,
    "book_sync": 300, "semantic_index": 600, "precompute": 600,
}
MODEL_TASKS = {"research_turn", "cross_work", "knowledge_build", "wiki_compile", "passage", "chapter_guide"}
ROUTER_PREFIX = b"\x1eSUBTEXT_CTL "
if "ROUTER_SCHEMA" not in globals():
    from agent_task_schema import ROUTER_SCHEMA


def router_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def router_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class TaskStore:
    def __init__(self, library):
        self.library = library
        Path(library).parent.mkdir(parents=True, exist_ok=True)
        self.jobs = queue.Queue()
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()
        self.run(self._initialize)

    def _initialize(self, db):
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(ROUTER_SCHEMA)
        if not any(column["name"] == "deleted_at" for column in db.execute("PRAGMA table_info(agent_tasks)")):  # 兼容未包含删除标记的本地库。
            db.execute("ALTER TABLE agent_tasks ADD COLUMN deleted_at TEXT")  # 保留原来的任务与恢复记录。
        now = router_now()
        db.execute("""UPDATE agent_tasks SET state='interrupted', exit_reason='router_interrupted',
                   finished_at=?, updated_at=?, idempotency_key=NULL
                   WHERE state IN ('queued','running')""", (now, now))
        self._sync_interrupted_suggestion(db, now)  # 启动时依据现存断点更新中断建议。

    @staticmethod  # 按数据库中的可续跑任务重算中断建议。
    def _sync_interrupted_suggestion(db, now):  # 删除断点时复用原有的建议去重逻辑。
        pending = [row[0] for row in db.execute(
            """SELECT task_id FROM agent_tasks t WHERE state='interrupted' AND resumable=1
               AND kind<>'semantic_index' AND NOT EXISTS (
                   SELECT 1 FROM agent_tasks child WHERE child.parent_id=t.task_id AND child.state='done'
               ) ORDER BY task_id"""
        )]
        key = "resume_interrupted:" + hashlib.sha256(router_json(pending).encode()).hexdigest()
        db.execute("""UPDATE agent_suggestions SET state='expired',resolved_at=?
                   WHERE rule_id='resume_interrupted' AND state='pending' AND dedupe_key<>?""", (now, key))
        if pending:
            db.execute("""INSERT OR IGNORE INTO agent_suggestions
                       VALUES (?,'resume_interrupted',NULL,NULL,'有任务被中断',?,
                       'open_task_center','{}',0,'pending',?,?,NULL)""",
                       (uuid4().hex, f"有 {len(pending)} 项任务中断，可在任务中心重新确认续跑。", key, now))

    def delete_task(self, task_id):  # 持久删除列表记录并保留任务间的引用关系。
        def update(db):  # 在已有的串行写事务内判定并修改记录。
            row = db.execute("SELECT state,resumable,deleted_at FROM agent_tasks WHERE task_id=?", (task_id,)).fetchone()  # 通过主键定位一条记录。
            if row is None or row["deleted_at"] is not None:  # 重复请求或列表过期时仍视为已删除。
                return True  # 允许安全重试。
            if row["state"] in {"queued", "running"}:  # 避免删除正在处理的任务。
                return False  # 交给桌面界面显示可操作的提示。
            now = router_now()  # 复用其他任务操作的时间格式。
            db.execute("""UPDATE agent_tasks SET deleted_at=?,resumable=0,resume_payload=NULL,send_grant_json=NULL
                          WHERE task_id=?""", (now, task_id))
            if row["resumable"] and row["state"] == "interrupted":  # 清理不再适用的任务中断建议。
                self._sync_interrupted_suggestion(db, now)  # 同事务更新待处理计数。
            return True  # 保留父子引用和已经写入的研究资产。
        return self.run(update)  # 与任务启动和完成的记录写入保持顺序。

    def _write(self):
        while (item := self.jobs.get()) is not None:
            fn, result = item
            try:
                # No idle connection to a library that the desktop may replace during restore.
                with closing(sqlite3.connect(self.library, timeout=10)) as db, db:
                    db.row_factory = sqlite3.Row
                    db.execute("PRAGMA foreign_keys=ON")
                    reply = fn(db)
            except Exception as exc:
                reply = exc
            if result is not None:
                result.put(reply)

    def run(self, fn):
        result = queue.Queue(maxsize=1)
        self.jobs.put((fn, result))
        reply = result.get()
        if isinstance(reply, Exception):
            raise reply
        return reply

    def post(self, sql, params):
        self.jobs.put((lambda db: db.execute(sql, params).rowcount, None))

    def close(self):
        self.jobs.put(None)
        self.thread.join(timeout=3)


def task_rows(db, task_id=None):
    rows = db.execute(
        """SELECT task_id,kind,parent_id,document_id,snapshot_hash,label,state,exit_reason,progress_json,
                  CASE WHEN EXISTS (SELECT 1 FROM agent_tasks child
                    WHERE (child.parent_id=agent_tasks.task_id AND child.state IN ('queued','running','done')) OR
                      (agent_tasks.kind='semantic_index' AND child.kind='semantic_index'
                       AND child.document_id=agent_tasks.document_id AND child.snapshot_hash=agent_tasks.snapshot_hash
                       AND child.state='done' AND child.created_at>=agent_tasks.created_at))
                    THEN 0 ELSE resumable END AS resumable,
                  usage_calls,usage_tokens,created_at,started_at,finished_at,updated_at,send_grant_json
           FROM agent_tasks WHERE deleted_at IS NULL AND (task_id = ? OR (? IS NULL AND
                (state IN ('queued','running','interrupted','partial','paused') OR
                 datetime(updated_at) >= datetime('now','-24 hours'))))
           ORDER BY updated_at DESC LIMIT 100""", (task_id, task_id),
    ).fetchall()
    result = []
    for row in rows:
        task = dict(row)
        task["progress"] = json.loads(task.pop("progress_json") or "null")
        task["snapshots"] = json.loads(task.pop("send_grant_json") or "{}").get("snapshots")
        result.append(task)
    return result


class RouterWorker:
    def __init__(self, router, task_id, kind, process, budget=None):
        self.router = router
        self.task_id = task_id
        self.kind = kind
        self.process = process
        self.inputs = queue.Queue()
        self.last_alive = self.last_progress = time.monotonic()
        self.abort_at = None
        self.reason = None
        self.result = None
        self.progress = None
        self.progress_saved = 0
        self.budget = budget if isinstance(budget, dict) else {}
        self.usage_calls = 0
        self.usage_tokens = 0
        self.control = threading.Thread(target=self._control, daemon=True)

    def start(self):
        self.control.start()
        threading.Thread(target=self._write, daemon=True).start()
        threading.Thread(target=self._output, daemon=True).start()

    def _write(self):
        with self.process.stdin as pipe:
            try:
                while (data := self.inputs.get()) is not None:
                    pipe.write(data)
                    pipe.flush()
            except OSError:
                pass

    def _control(self):
        with self.process.stderr as pipe:
            for line in pipe:
                if not line.startswith(ROUTER_PREFIX):
                    continue
                try:
                    event = json.loads(line[len(ROUTER_PREFIX):])
                except ValueError:
                    continue
                if isinstance(event, dict):
                    self.router.control_received(self, event)

    def _output(self):
        # Preserve bytes even for a single response larger than the pipe buffer.
        prefix = b""
        need_prefix = True
        try:
            with self.process.stdout as pipe:
                while data := pipe.read1(65536):
                    self.last_alive = self.last_progress = time.monotonic()
                    self.router.emit("out", task_id=self.task_id, data=base64.b64encode(data).decode("ascii"))
                    parts = data.split(b"\n")
                    for pos, part in enumerate(parts):
                        if need_prefix:
                            prefix += part[:512 - len(prefix)]
                            if len(prefix) >= 512 or pos != len(parts) - 1:
                                self.observe(prefix)
                                need_prefix = False
                        if pos != len(parts) - 1:
                            prefix = b""
                            need_prefix = True
                if prefix:
                    self.observe(prefix)
        finally:
            code = self.process.wait()
            self.inputs.put(None)
            self.control.join(timeout=1)
            self.router.worker_finished(self, code)

    def observe(self, prefix):
        status = re.match(rb'^\s*\{\s*"status"\s*:\s*"(success|failure)"', prefix)
        if status:
            if self.result != "partial":
                self.result = status[1].decode()
            return
        phase = re.match(rb'^\s*\{\s*"phase"\s*:\s*"([a-z_]+)"', prefix)
        if phase:
            self.router.progress(self, {"phase": phase[1].decode()})

    def abort(self, reason):
        if self.reason is None:
            self.reason = reason
            self.abort_at = time.monotonic()
            self.inputs.put(router_json({"kind": "router_abort", "reason": reason}).encode() + b"\n")
            self.inputs.put(None)

    def kill(self):
        if self.process.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                               capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
                if self.process.poll() is None:
                    self.process.kill()
            else:
                os.killpg(self.process.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            if self.process.poll() is None:
                try:
                    self.process.kill()
                except OSError:
                    pass


class AgentRouter:
    def __init__(self, library, bootstrap, output, *, notify=False):
        self.store = TaskStore(library)
        self.library = library
        self.bootstrap = bootstrap
        self.output = output
        self.notify = notify
        self.output_lock = threading.Lock()
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.scripts = {}
        self.workers = {}
        self.held = {}
        self.queued = []
        self.precompute = {}
        try:
            limits = json.loads(os.environ.get("SUBTEXT_POOL_LIMITS", "{}"))
        except ValueError:
            limits = {}
        self.limits = {k: v for k, v in limits.items() if type(v) is int and v > 0} if isinstance(limits, dict) else {}
        threading.Thread(target=self.watchdog, daemon=True).start()

    def emit(self, kind, **fields):
        with self.output_lock:
            self.output.write((router_json({"kind": kind, **fields}) + "\n").encode())
            self.output.flush()

    def create_task(self, frame):
        meta = frame.get("meta", {})
        document_id = meta.get("document_id")
        kind = frame["task_kind"]
        if kind not in ROUTER_KINDS:
            raise ValueError("unknown worker")
        now = router_now()
        task_id = frame["task_id"]
        key = meta.get("idempotency_key")

        def insert(db):
            snapshot = None
            effective_doc_id = document_id
            if kind == "book_sync" and not effective_doc_id and (sub_id := (meta.get("resume") or {}).get("sub_id")):
                sub = db.execute("SELECT document_id FROM book_subscriptions WHERE sub_id=?", (sub_id,)).fetchone()
                effective_doc_id = sub[0] if sub else None
            if effective_doc_id and db.execute("SELECT 1 FROM sqlite_master WHERE name='source_documents'").fetchone():
                row = db.execute("SELECT text_hash FROM source_documents WHERE document_id=?", (effective_doc_id,)).fetchone()
                snapshot = row[0] if row else None
            if key:
                key_with_snapshot = hashlib.sha256(router_json([kind, effective_doc_id, snapshot, key]).encode()).hexdigest()
                existing = db.execute("SELECT task_id FROM agent_tasks WHERE idempotency_key=?", (key_with_snapshot,)).fetchone()
                if existing:
                    return existing[0]
            grant = meta.get("send_grant")
            if kind in MODEL_TASKS and (not isinstance(grant, dict) or not isinstance(grant.get("grant_id"), str)):
                raise ValueError("missing authorized task grant")
            if isinstance(grant, dict):
                grant = {k: grant.get(k) for k in ("preview_id", "scope_start", "scope_end")}
                grant["snapshot_hash"] = snapshot
                ids = meta.get("document_ids") or []
                if ids:
                    grant["snapshots"] = {doc_id: db.execute(
                        "SELECT text_hash FROM source_documents WHERE document_id=?", (doc_id,)
                    ).fetchone()[0] for doc_id in ids}
            parent_id = meta.get("parent_id")
            if parent_id is not None:
                parent = db.execute("""SELECT kind,document_id,snapshot_hash,resume_payload FROM agent_tasks
                    WHERE task_id=? AND resumable=1 AND state IN ('paused','partial','interrupted')""",
                    (parent_id,)).fetchone()
                if parent is None or parent["kind"] != kind:
                    raise ValueError("not resumable")
                original = json.loads(parent["resume_payload"] or "{}")
                if kind == "book_sync":
                    if original.get("sub_id") != (meta.get("resume") or {}).get("sub_id"):
                        raise ValueError("subscription changed")
                elif parent["document_id"] != effective_doc_id or parent["snapshot_hash"] != snapshot:
                    raise ValueError("snapshot unavailable")
                if kind == "cross_work" and set(original.get("document_ids", [])) != set(meta.get("document_ids") or []):
                    raise ValueError("snapshot unavailable")
            resume = meta.get("resume")
            can_resume = isinstance(resume, dict) and bool(resume)
            db.execute("""INSERT INTO agent_tasks
                (task_id,kind,parent_id,document_id,snapshot_hash,label,state,idempotency_key,resumable,resume_payload,send_grant_json,created_at,updated_at)
                VALUES (?,?,?,?,?,?,'queued',?,?,?,?,?,?)""",
                (task_id, kind, parent_id, effective_doc_id, snapshot, meta.get("label") or kind,
                 key_with_snapshot if key else None, can_resume, router_json(resume) if can_resume else None,
                 router_json(grant) if grant else None, now, now))
            return task_id
        return self.store.run(insert)

    def spawn(self, frame):
        task_id = frame["task_id"]
        source = self.scripts.get(frame["script_sha"])
        if source is None:
            self.emit("need_script", task_id=task_id, script_sha=frame["script_sha"])
            return
        kind = frame["task_kind"]
        with self.lock:
            if frame.get("track", True):
                existing = self.create_task(frame)
                if existing != task_id:
                    self.emit("duplicate", task_id=task_id, existing_task_id=existing)
                    return
            flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
            env = {key: value for key, value in os.environ.items() if not key.startswith("SUBTEXT_WORKBUDDY_")}
            for name, key in (("SUBTEXT_WORKBUDDY_SOCKET", "workbuddy_socket"),
                              ("SUBTEXT_WORKBUDDY_SESSION_TOKEN", "workbuddy_token")):
                if value := frame.get("env", {}).get(key):
                    env[name] = value
            env.update(SUBTEXT_ROUTER_CTL="1", SUBTEXT_TASK_ID=task_id, SUBTEXT_ROUTER_PID=str(os.getpid()),
                       SUBTEXT_POOL_LIMITS=router_json(self.limits))
            try:
                process = subprocess.Popen(
                    [sys.executable, "-I", "-X", "utf8", "-c", self.bootstrap, self.library],
                    env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **flags,
                )
            except OSError:
                self.finish_record(task_id, "failed", "startup_failure")
                self.emit("exit", task_id=task_id, code=-1, reason="startup_failure")
                return
            worker = self.workers[task_id] = RouterWorker(self, task_id, kind, process, frame.get("meta", {}).get("budget"))
            worker.inputs.put(str(len(source)).encode() + b"\n")
            worker.inputs.put(source)
            now = router_now()
            self.store.post("UPDATE agent_tasks SET state='running',started_at=?,updated_at=? WHERE task_id=?",
                            (now, now, task_id))
            worker.start()
            if self.notify and frame.get("track", True):
                self.emit("task_update", task={"task_id": task_id, "state": "running"})

    def progress(self, worker, event):
        now = time.monotonic()
        worker.last_progress = now
        safe = {key: value for key in ("phase", "done", "total", "verified_quotes", "in_flight", "discarded_quotes")
                if (value := event.get(key)) is not None and (type(value) is int or
                    key == "phase" and isinstance(value, str) and re.fullmatch(r"[a-z_]{1,40}", value))}
        if safe != worker.progress and now - worker.progress_saved >= 0.35:
            worker.progress = safe
            worker.progress_saved = now
            self.store.post("UPDATE agent_tasks SET progress_json=?,updated_at=? WHERE task_id=?",
                            (router_json(safe), router_now(), worker.task_id))

    def grant_waiters(self):
        busy = {}
        for key in self.held.values():
            busy[key] = busy.get(key, 0) + 1
        pending = []
        interactive = {"research_turn", "cross_work", "passage"}
        ordered = sorted(self.queued, key=lambda item: not (
            item[0] in self.workers and self.workers[item[0]].kind in interactive))
        for task_id, request_id, key in ordered:
            worker = self.workers.get(task_id)
            if worker is None or worker.reason is not None:
                continue
            if busy.get(key, 0) >= self.limits[key]:
                pending.append((task_id, request_id, key))
                continue
            busy[key] = busy.get(key, 0) + 1
            self.held[task_id, request_id] = key
            worker.inputs.put(router_json({"kind": "router_grant", "req_id": request_id}).encode() + b"\n")
        self.queued = pending

    def control_received(self, worker, event):
        worker.last_alive = time.monotonic()
        kind = event.get("kind")
        if kind == "progress":
            self.progress(worker, event)
        elif kind == "result" and event.get("state") == "partial":
            worker.result = "partial"
        elif kind == "grant":
            if isinstance(grant := event.get("grant"), dict):
                def record_route(db):
                    row = db.execute("SELECT send_grant_json FROM agent_tasks WHERE task_id=?", (worker.task_id,)).fetchone()
                    if row is None:
                        return
                    recorded = json.loads(row[0] or "{}")
                    routes = recorded.setdefault("routes", [])
                    if grant not in routes and len(routes) < 12:
                        routes.append(grant)
                    db.execute("UPDATE agent_tasks SET send_grant_json=? WHERE task_id=?",
                               (router_json(recorded), worker.task_id))
                self.store.jobs.put((record_route, None))
        elif kind == "resume_fields" and worker.kind == "book_sync":
            if isinstance(sub_id := event.get("sub_id"), str) and re.fullmatch(r"[a-f0-9]{32}", sub_id):
                self.store.post("UPDATE agent_tasks SET resume_payload=?,resumable=1 WHERE task_id=?",
                                (router_json({"sub_id": sub_id}), worker.task_id))
        elif kind == "unit_done":
            unit_key, snapshot, digest = (event.get(k) for k in ("unit_key", "snapshot_hash", "digest"))
            payload = event.get("payload")
            if (isinstance(unit_key, str) and 0 < len(unit_key) <= 160 and
                    all(isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v) for v in (snapshot, digest))):
                self.store.post("""INSERT OR REPLACE INTO agent_task_units
                                (task_id,unit_key,snapshot_hash,digest,payload_json,done_at)
                                VALUES (?,?,?,?,?,?)""",
                                (worker.task_id, unit_key, snapshot, digest, router_json(payload), router_now()))
        elif kind == "usage":
            tokens = [event.get(k) for k in ("prompt_tokens", "completion_tokens")]
            counts = [n for n in tokens if type(n) is int and 0 <= n < 2**53]
            worker.usage_calls += 1
            worker.usage_tokens += sum(counts)
            for key, amount in (("calls", worker.usage_calls), ("tokens", worker.usage_tokens)):
                limit = worker.budget.get(key)
                if type(limit) is int and 0 < limit <= amount:
                    worker.abort("budget")
                    break
            self.store.post("""UPDATE agent_tasks SET usage_calls=usage_calls+1,
                            usage_tokens=CASE WHEN ? THEN COALESCE(usage_tokens,0)+? ELSE usage_tokens END
                            WHERE task_id=?""", (bool(counts), sum(counts), worker.task_id))
        elif kind == "loop_signal":
            signature, count = event.get("signature"), event.get("count")
            if isinstance(signature, str) and re.fullmatch(r"[a-f0-9]{64}", signature) and type(count) is int:
                self.store.post("UPDATE agent_tasks SET progress_json=?,updated_at=? WHERE task_id=?",
                                (router_json({"phase": "repeat_guard", "repeat_count": count}), router_now(), worker.task_id))
        elif kind in {"acquire", "release"}:
            req = event.get("req_id")
            if not isinstance(req, str):
                return
            with self.lock:
                if kind == "acquire":
                    key = event.get("pool_key")
                    if isinstance(key, str) and key in self.limits:
                        self.queued.append((worker.task_id, req, key))
                else:
                    self.held.pop((worker.task_id, req), None)
                    self.queued = [item for item in self.queued if item[:2] != (worker.task_id, req)]
                self.grant_waiters()

    def finish_record(self, task_id, state, reason):
        now = router_now()
        self.store.post("""UPDATE agent_tasks SET state=?,exit_reason=?,finished_at=?,updated_at=?,
                        idempotency_key=NULL WHERE task_id=?""", (state, reason, now, now, task_id))

    def worker_finished(self, worker, code):
        with self.lock:
            self.workers.pop(worker.task_id, None)
            self.held = {key: pool for key, pool in self.held.items() if key[0] != worker.task_id}
            self.grant_waiters()
            reason = worker.reason or "normal"
            if worker.result == "partial":
                state = "partial"
            elif reason == "router_shutdown":
                state = "interrupted"
            elif reason == "cancelled":
                state = "paused" if worker.kind in {"knowledge_build", "book_sync", "wiki_compile"} else "cancelled"
            elif code == 0 and worker.result == "success" and reason == "normal":
                state = "done"
            else:
                state = "failed"
            self.finish_record(worker.task_id, state, reason)
        self.emit("exit", task_id=worker.task_id, code=code, reason=reason)
        if self.notify and worker.kind != "precompute":
            self.emit("task_update", task={"task_id": worker.task_id, "state": state, "exit_reason": reason})

    def watchdog(self):
        while not self.stopping.wait(2):
            now = time.monotonic()
            with self.lock:
                if not self.workers and self.precompute:
                    doc, (snapshot, script) = self.precompute.popitem()
                    task_id = uuid4().hex
                    self.spawn({"task_id": task_id, "task_kind": "precompute", "script_sha": script, "track": False})
                    if worker := self.workers.get(task_id):
                        worker.inputs.put(router_json({"command": "precompute_candidates", "document_id": doc,
                                                       "snapshot_hash": snapshot}).encode() + b"\n")
                        worker.inputs.put(None)
                workers = list(self.workers.values())
            for worker in workers:
                self.inspect_worker(worker, now)

    @staticmethod
    def inspect_worker(worker, now):
        if worker.abort_at is not None:
            if now - worker.abort_at > 20:
                worker.kill()
        elif now - worker.last_alive > 30:
            worker.abort("watchdog_stall")
            worker.kill()
        elif now - worker.last_progress > ROUTER_KINDS[worker.kind]:
            worker.abort("watchdog_stall")

    def shutdown(self):
        self.stopping.set()
        with self.lock:
            workers = list(self.workers.values())
        for worker in workers:
            worker.abort("router_shutdown")
        until = time.monotonic() + 3
        while self.workers and time.monotonic() < until:
            time.sleep(0.05)
        for worker in workers:
            worker.kill()
        until = time.monotonic() + 1
        while self.workers and time.monotonic() < until:
            time.sleep(0.05)
        self.store.close()

    def event(self, event_type, payload, precompute_script=None):
        if event_type not in {"document.imported", "document.snapshot_carried_forward", "document.deleted"}:
            return
        current_id = payload.get("document_id")
        old_id = payload.get("old_document_id")

        def apply(db):
            now = router_now()
            expired = old_id if event_type == "document.snapshot_carried_forward" else current_id
            if event_type != "document.imported" and expired:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_narrative_cache'").fetchone():
                    db.execute("DELETE FROM agent_narrative_cache WHERE document_id=?", (expired,))
                db.execute("""UPDATE agent_suggestions SET state='expired',resolved_at=?
                           WHERE document_id=? AND state='pending'""", (now, expired))
            if event_type == "document.deleted":
                return None, False
            row = db.execute("SELECT text_hash,char_count FROM source_documents WHERE document_id=?", (current_id,)).fetchone()
            if row is None or row[0] == payload.get("old_snapshot_hash"):
                return None, False
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            build_index = row["char_count"] > 50_000 and (
                "semantic_indices" not in tables or not db.execute(
                    """SELECT 1 FROM semantic_indices WHERE document_id=? AND snapshot_hash=?
                       AND backend='local_bge' AND model='bge-small-zh-v1.5-int8'""", (current_id, row[0])
                ).fetchone()
            )
            if event_type != "document.snapshot_carried_forward" or not payload.get("new_chapters"):
                return None, build_index
            rules = (
                ("knowledge_rescan_on_append", "knowledge_scan_ranges", "open_knowledge_build", "补扫小说世界"),
                ("wiki_compile_on_append", "llm_wiki_pages", "open_wiki_compile", "补编 Wiki"),
            )
            for rule, table, action, title in rules:
                if table not in tables or not db.execute(
                    f"SELECT 1 FROM {table} WHERE document_id=? AND snapshot_hash=? LIMIT 1", (current_id, row[0])
                ).fetchone():
                    continue
                if db.execute("SELECT 1 FROM agent_suggestion_preferences WHERE rule_id=? AND document_id IN (?,?)",
                              (rule, old_id, current_id)).fetchone():
                    db.execute("INSERT OR IGNORE INTO agent_suggestion_preferences VALUES (?,?)", (rule, current_id))
                    continue
                db.execute("""INSERT OR IGNORE INTO agent_suggestions VALUES (?,?,?,?,?,?,?,?,1,'pending',?,?,NULL)""",
                           (uuid4().hex, rule, current_id, row[0], title,
                            f"本书新增 {payload['new_chapters']} 章。确认模型发送范围后可继续构建。",
                            action, router_json({"document_id": current_id,
                                "first_chapter": payload.get("first_chapter"), "new_chapters": payload["new_chapters"],
                                "scope_start": payload.get("scope_start")}),
                            f"{rule}:{current_id}:{row[0]}", now))

            if "knowledge_scan_ranges" in tables and db.execute(
                "SELECT 1 FROM knowledge_scan_ranges WHERE document_id=? AND snapshot_hash=?", (current_id, row[0])
            ).fetchone():
                return row[0], build_index
            return None, build_index

        snapshot, build_index = self.store.run(apply)
        with self.lock:
            if old_id or event_type == "document.deleted":
                self.precompute.pop(old_id or current_id, None)
            if snapshot and precompute_script in self.scripts:
                self.precompute[current_id] = (snapshot, precompute_script)
        if self.notify:
            self.emit("suggestion", document_id=current_id)
        return {"build_local_index": build_index}

    def resume(self, frame):
        def read(db):
            row = db.execute("""SELECT * FROM agent_tasks WHERE task_id=? AND resumable=1
                             AND state IN ('interrupted','partial','paused')""", (frame["task_id"],)).fetchone()
            if row is None:
                raise ValueError("no resumable task")
            if row["document_id"] and row["kind"] != "book_sync":
                current = db.execute("SELECT text_hash FROM source_documents WHERE document_id=?",
                                     (row["document_id"],)).fetchone()
                if current is None or current[0] != row["snapshot_hash"]:
                    raise ValueError("snapshot unavailable")
            grant = json.loads(row["send_grant_json"] or "{}")
            for doc_id, snapshot in grant.get("snapshots", {}).items():
                current = db.execute("SELECT text_hash FROM source_documents WHERE document_id=?", (doc_id,)).fetchone()
                if current is None or current[0] != snapshot:
                    raise ValueError("snapshot unavailable")
            return dict(task_id=row["task_id"], kind=row["kind"], document_id=row["document_id"], snapshot_hash=row["snapshot_hash"],
                        payload=json.loads(row["resume_payload"] or "{}"),
                        grant=grant or None)
        return self.store.run(read)

    def suggestions(self):
        def read(db):
            return [{**dict(row), "action_args": json.loads(row["action_args"])}
                    for row in db.execute("SELECT * FROM agent_suggestions WHERE state='pending' ORDER BY created_at DESC LIMIT 100")]
        return self.store.run(read)

    def acknowledge(self, frame):
        action = frame.get("action")
        if action not in {"accepted", "dismissed", "mute"}:
            raise ValueError("unknown suggestion action")
        def update(db):
            row = db.execute("SELECT rule_id,document_id FROM agent_suggestions WHERE suggestion_id=? AND state='pending'",
                             (frame["suggestion_id"],)).fetchone()
            if row is None:
                return
            if action == "mute" and row["document_id"]:
                db.execute("INSERT OR IGNORE INTO agent_suggestion_preferences VALUES (?,?)", tuple(row))
            db.execute("UPDATE agent_suggestions SET state=?,resolved_at=? WHERE suggestion_id=?",
                       ("dismissed" if action == "mute" else action, router_now(), frame["suggestion_id"]))
        self.store.run(update)

    def handle(self, frame):
        op = frame.get("op")
        task_id = frame.get("task_id")
        if op == "script":
            source = frame["source"].encode()
            digest = hashlib.sha256(source).hexdigest()
            if frame["sha256"] != digest:
                raise ValueError("script checksum")
            self.scripts[digest] = source
        elif op == "spawn":
            self.spawn(frame)
        elif op in {"stdin", "close_stdin", "cancel", "kill"}:
            with self.lock:
                worker = self.workers.get(task_id)
            if worker is not None:
                if op == "stdin":
                    worker.inputs.put(base64.b64decode(frame["data"], validate=True))
                elif op == "close_stdin":
                    worker.inputs.put(None)
                else:
                    worker.abort("cancelled")
                    if op == "kill":
                        worker.kill()
            if frame.get("request_id"):
                self.emit("reply", request_id=frame["request_id"], data=None)
        elif op == "event":
            data = self.event(frame["type"], frame.get("payload", {}), frame.get("precompute_script"))
            if frame.get("request_id"):
                self.emit("reply", request_id=frame["request_id"], data=data)
        elif op in {"resume", "suggestions", "ack_suggestion", "interrupted_indices"}:
            if op == "resume":
                data = self.resume(frame)
            elif op == "suggestions":
                data = self.suggestions()
            elif op == "ack_suggestion":
                data = self.acknowledge(frame)
            else:
                def indices(db):
                    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='source_documents'").fetchone():
                        return []
                    return [r[0] for r in db.execute("""SELECT DISTINCT t.document_id FROM agent_tasks t
                        JOIN source_documents d ON d.document_id=t.document_id AND d.text_hash=t.snapshot_hash
                        WHERE t.kind='semantic_index' AND t.state='interrupted' AND t.resumable=1
                        AND NOT EXISTS (SELECT 1 FROM agent_tasks n WHERE n.kind=t.kind AND
                            n.document_id=t.document_id AND n.snapshot_hash=t.snapshot_hash AND
                            n.state='done' AND n.created_at>=t.created_at)""")]
                data = self.store.run(indices)
            self.emit("reply", request_id=frame["request_id"], data=data)
        elif op in {"list", "get"}:
            data = self.store.run(lambda db: task_rows(db, task_id if op == "get" else None))
            self.emit("reply", request_id=frame["request_id"], data=data)
        elif op == "delete_task":  # 仅允许任务中心删除指定的本地记录。
            data = self.store.delete_task(frame["task_id"])  # 下沉到任务记录的事务边界。
            self.emit("reply", request_id=frame["request_id"], data=data)  # 返回是否允许删除。


def router_main():
    input_pipe, output = sys.stdin.buffer, sys.stdout.buffer
    handshake = json.loads(input_pipe.readline())
    token = handshake.get("token")
    if (handshake.get("op") != "hello" or handshake.get("protocol") != 1 or
            not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{64}", token)):
        return
    router = AgentRouter(sys.argv[1], handshake["bootstrap"], output, notify=handshake.get("notify") is True)
    try:
        router.emit("ready", protocol=1, router_version="1")
        for line in input_pipe:
            frame = None
            try:
                frame = json.loads(line)
                supplied = frame.get("token")
                if not isinstance(supplied, str) or not supplied.isascii() or not hmac.compare_digest(token, supplied):
                    continue
                if frame.get("op") == "shutdown":
                    break
                router.handle(frame)
            except (ValueError, TypeError, AttributeError, KeyError, OSError, sqlite3.Error):
                if isinstance(frame, dict):
                    router.emit("error", task_id=frame.get("task_id"), request_id=frame.get("request_id"),
                                message="本地任务调度器未完成请求。")
    finally:
        router.shutdown()


if __name__ == "__main__":
    router_main()
