"""Task worker cancellation and control frames for the local Router."""
import asyncio
import json
import os
import select
import sys
import threading
import time
from contextlib import asynccontextmanager

CTL_PREFIX = b"\x1eSUBTEXT_CTL "
_ctl_lock = threading.Lock()


class AgentControl:
    def __init__(self):
        self.enabled = os.environ.get("SUBTEXT_ROUTER_CTL") == "1"
        self.router_pid = os.environ.get("SUBTEXT_ROUTER_PID")
        self.stopped = threading.Event()
        self.limits = json.loads(os.environ.get("SUBTEXT_POOL_LIMITS", "{}")) if self.enabled else {}

    def emit(self, kind, **fields):
        if not self.enabled:
            return True
        frame = CTL_PREFIX + json.dumps({"kind": kind, **fields}, ensure_ascii=True).encode() + b"\n"
        try:
            with _ctl_lock:
                pending = memoryview(frame)
                while pending:
                    count = os.write(sys.stderr.fileno(), pending)
                    if not count:
                        return False
                    pending = pending[count:]
        except OSError:
            return False
        return True

    def start_heartbeat(self, interval=10):
        if self.enabled:
            def send():
                while not self.stopped.wait(interval):
                    if not self.emit("heartbeat", ts=time.monotonic()) and self.router_pid:
                        # EOF gives normal workers a chance to finish validated partial work.
                        # Bound cleanup for an orphaned CPU worker or a stuck CLI child.
                        if self.stopped.wait(3):
                            return
                        if os.name == "nt":
                            import subprocess
                            try:
                                subprocess.run(["taskkill", "/PID", str(os.getpid()), "/T", "/F"],
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=5)
                            except (OSError, subprocess.SubprocessError):
                                pass
                        elif os.getpgrp() == os.getpid() and str(os.getppid()) != self.router_pid:
                            import signal
                            os.killpg(os.getpid(), signal.SIGKILL)
                        os._exit(1)
            threading.Thread(target=send, daemon=True).start()


ctl = AgentControl()
ctl.start_heartbeat()
_agent_pending_input = bytearray()


def read_agent_request():
    """Read the initial request without losing an immediately queued control line."""
    fd = sys.stdin.fileno()
    while (end := _agent_pending_input.find(b"\n")) < 0:
        chunk = os.read(fd, 65536)
        if not chunk:
            data = bytes(_agent_pending_input)
            _agent_pending_input.clear()
            return data
        _agent_pending_input.extend(chunk)
    data = bytes(_agent_pending_input[:end + 1])
    del _agent_pending_input[:end + 1]
    return data


class CancelToken:
    def __init__(self, loop, event, on_cancel):
        self.loop = loop
        self.on_cancel = on_cancel or (lambda: self.event.set())
        self.event = event if event is not None else (asyncio.Event() if loop else threading.Event())
        self._closed = threading.Event()
        self._grants = {}

    @classmethod
    def install(cls, loop=None, on_line=None, *, event=None, fd=None, on_cancel=None):
        token = cls(loop, event, on_cancel)
        token._thread = threading.Thread(
            target=token._read, args=(sys.stdin.fileno() if fd is None else fd, on_line, bytes(_agent_pending_input) if fd is None else b""), daemon=True,
        )
        token._thread.start()
        if loop is not None:
            loop._subtext_cancel_token = token
        return token

    def cancelled(self):
        return self.event.is_set()

    def close(self):
        self._closed.set()
        if os.name != "nt":
            self._thread.join(timeout=0.2)

    def _cancel(self):
        if self.loop is None:
            self.on_cancel()
        elif not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self.on_cancel)
            except RuntimeError:
                pass

    def _grant(self, request_id):
        if waiter := self._grants.get(request_id):
            waiter.set()

    def _read(self, fd, on_line, initial):
        # BufferedReader in a daemon thread can retain its lock during interpreter shutdown.
        pending = bytearray(initial)
        while not self._closed.is_set():
            while (end := pending.find(b"\n")) >= 0:
                line = bytes(pending[:end + 1])
                del pending[:end + 1]
                try:
                    message = json.loads(line)
                except ValueError:
                    message = None
                kind = message.get("kind") if isinstance(message, dict) else None
                if kind == "router_abort":
                    self._cancel()
                elif kind == "router_grant" and self.loop is not None:
                    try:
                        self.loop.call_soon_threadsafe(self._grant, message.get("req_id"))
                    except RuntimeError:
                        return
                elif not (isinstance(kind, str) and kind.startswith("router_")) and on_line is not None:
                    on_line(line)

            try:
                if os.name != "nt" and not select.select([fd], [], [], 0.15)[0]:
                    continue
                chunk = os.read(fd, 4096)
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                if not self._closed.is_set():
                    self._cancel()
                return
            pending.extend(chunk)


@asynccontextmanager
async def slot(pool_key):
    token = getattr(asyncio.get_running_loop(), "_subtext_cancel_token", None)
    if pool_key not in ctl.limits or token is None:
        yield
        return
    from uuid import uuid4
    request_id = uuid4().hex
    waiter = token._grants[request_id] = asyncio.Event()
    ctl.emit("acquire", req_id=request_id, pool_key=pool_key, weight=1)
    try:
        await waiter.wait()
        yield
    finally:
        token._grants.pop(request_id, None)
        ctl.emit("release", req_id=request_id)


def agent_model_slot(model):
    from urllib.parse import urlsplit
    provider = model.provider
    endpoint = getattr(model, "compat_base_url", None)
    parsed = urlsplit(endpoint) if endpoint else None
    base_key = "provider:" + provider
    endpoint_key = f"{base_key}:{parsed.hostname}" if parsed and parsed.hostname else base_key
    safe_endpoint = parsed.geturl() if parsed and not (parsed.username or parsed.password or parsed.query or parsed.fragment) else None
    ctl.emit("grant", grant={
        "provider": provider, "model": model.model, "effort": getattr(model, "effort", None), "endpoint": safe_endpoint,
    })
    return slot(endpoint_key if endpoint_key in ctl.limits else base_key)


async def run_cancellable(coro, token, *, cancel_wins=False):
    work = asyncio.create_task(coro)
    cancel = asyncio.create_task(token.event.wait())
    try:
        await asyncio.wait({work, cancel}, return_when=asyncio.FIRST_COMPLETED)
        if token.cancelled() and cancel_wins:
            raise asyncio.CancelledError
        if token.cancelled() and not work.done():
            work.cancel()
        return await work
    finally:
        work.cancel()
        cancel.cancel()
        await asyncio.gather(work, cancel, return_exceptions=True)
        token.close()
