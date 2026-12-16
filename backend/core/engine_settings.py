"""本机 AI 引擎目录探测和偏好存储。"""

import asyncio
import ctypes
import http.client
import json
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from agent_runtime import agent_model_slot, ctl
from contextlib import closing, suppress  # 用于跳过无法读取的可选安装登记。
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory


PROVIDERS = {"codex", "workbuddy", "openai_compat"}
TASK_ROLES = ("companion", "research", "extraction", "verification", "subagent")
KEYCHAIN_SERVICE = "subtext.openai_compat"
KEYCHAIN_ACCOUNT = "default"
FACT_SEARCH_KEYCHAIN_SERVICE = "subtext.fact_search"
FACT_SEARCH_PROVIDERS = {"builtin_humanities", "bocha", "tavily", "exa", "searxng"}
DEFAULT_FACT_SEARCH_CONFIG = {
    "provider": "builtin_humanities",
    "base_url": "",
    "has_api_key": False,
    "keychain_available": True,
}
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
DEFAULT_COMPAT_CONFIG = {
    "base_url": "http://127.0.0.1:11434/v1",
    "label": "本地 / OpenAI 兼容服务",
    "is_local": True,
    "has_api_key": False,
    "keychain_available": True,
}
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,127}")
APP_INFO = {"name": "subtext", "version": "0.1.0"}
NO_TOOLS = (
    "--tools", "", "--setting-sources", "",
    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
    "--no-session-persistence",
    "--settings", '{"disableAllHooks":true,"enableAllProjectMcpServers":false,"enabledPlugins":{}}',
)


class EngineError(Exception):
    """可向用户展示的设置或诊断错误。"""


class WorkBuddySessionMissing(EngineError):
    """WorkBuddy 在处理提示前找不到临时会话。"""


def read_preferences(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS ai_engine_preferences (
            provider TEXT PRIMARY KEY,
            model TEXT,
            effort TEXT,
            selected INTEGER NOT NULL
        )
    """)
    result = {"active": None, "profiles": {}}
    for provider, model, effort, selected in db.execute(
        "SELECT provider, model, effort, selected FROM ai_engine_preferences"
    ):
        result["profiles"][provider] = {"model": model, "effort": effort}
        if selected:
            result["active"] = provider
    return result


def token_or_none(value):
    if value is None or (isinstance(value, str) and MODEL_ID.fullmatch(value)):
        return value
    raise EngineError("模型或推理强度标识无效。")


def save_preferences(db, provider, model, effort, codex_path=None):  # 在同一事务中保存模型偏好和所选安装。
    model, effort = token_or_none(model), token_or_none(effort)
    if effort is not None and model is None:
        raise EngineError("请先选择模型。")
    read_preferences(db)
    prepare_engine_tables(db)
    if codex_path is not None and (provider != "codex" or codex_path not in codex_installations()):  # 校验路径仍属于本机发现结果。
        raise EngineError("所选 Codex CLI 已不可用，请刷新模型目录后重新选择。")  # 拒绝保存任意可执行路径。
    with db:
        db.execute("UPDATE ai_engine_preferences SET selected = 0 WHERE selected = 1")
        if codex_path is not None:  # 未提供 Codex 路径的请求保留已有选择。
            db.execute("CREATE TABLE IF NOT EXISTS ai_codex_cli_preference (id INTEGER PRIMARY KEY, path TEXT NOT NULL)")  # 用主键记录单份设备偏好。
            db.execute("INSERT OR REPLACE INTO ai_codex_cli_preference (id, path) VALUES (1, ?)", (codex_path,))  # 和首选引擎一起提交。
        db.execute("""
            INSERT INTO ai_engine_preferences (provider, model, effort, selected)
            VALUES (?, ?, ?, 1)
            ON CONFLICT (provider) DO UPDATE SET model = excluded.model,
                effort = excluded.effort, selected = excluded.selected
        """, (provider, model, effort))
        # 清理旧版按任务覆盖残留，确保所有任务统一使用当前首选引擎。
        db.execute("DELETE FROM ai_task_routing")
        return read_preferences(db)


def prepare_engine_tables(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS ai_usage_records (
            record_id INTEGER PRIMARY KEY AUTOINCREMENT,
            recorded_at TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT,
            task_kind TEXT NOT NULL,
            calls INTEGER NOT NULL CHECK (calls >= 0),
            status TEXT NOT NULL,
            prompt_tokens INTEGER,
            completion_tokens INTEGER,
            document_id TEXT
        )
    """)
    cols = {row[1] for row in db.execute("PRAGMA table_info(ai_usage_records)")}
    for column, kind in (("prompt_tokens", "INTEGER"), ("completion_tokens", "INTEGER"), ("document_id", "TEXT")):
        if column not in cols:
            try:
                db.execute(f"ALTER TABLE ai_usage_records ADD COLUMN {column} {kind}")
            except sqlite3.OperationalError:
                if column not in {row[1] for row in db.execute("PRAGMA table_info(ai_usage_records)")}:
                    raise
    db.execute("CREATE INDEX IF NOT EXISTS ai_usage_by_document ON ai_usage_records(document_id)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS ai_compat_endpoints (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            base_url TEXT NOT NULL,
            label TEXT NOT NULL,
            is_local INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS ai_task_routing (
            role TEXT PRIMARY KEY,
            provider TEXT,
            model TEXT,
            effort TEXT
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS ai_fact_search_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            provider TEXT NOT NULL DEFAULT 'builtin_humanities',
            base_url TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
    """)


def resolve_task_profile(db, role="primary"):
    """统一解析当前首选引擎配置（忽略旧版 ai_task_routing 残留，避免静默切换或隐式回退）。"""
    if role != "primary" and role not in TASK_ROLES:
        raise EngineError("不支持的任务模型角色。")
    prefs = read_preferences(db)
    provider = prefs["active"]
    profile = prefs["profiles"].get(provider, {}) if provider else {}
    compat_cfg = read_compat_config(db) if provider == "openai_compat" else None
    return {
        "provider": provider,
        "model": profile.get("model"),
        "effort": profile.get("effort"),
        "compat_base_url": compat_cfg["base_url"] if compat_cfg else None,
        "is_local": bool(compat_cfg and compat_cfg["is_local"]),
        "routed": False,
    }


def resolve_companion_profile(db):
    """解析伴读语境点拨配置：统一使用首选引擎，并自动压低高推理强度以保障快速响应。"""
    prepare_engine_tables(db)
    profile = dict(resolve_task_profile(db, "primary"))
    route_role = "primary"
    err = task_model_error(profile)
    effort = profile.get("effort")
    if effort in {"medium", "high", "xhigh", "max"}:
        # WorkBuddy 严格校验 effort 是否在模型目录中，跳过额外思考档位最安全；其余降为 low
        effective_effort = None if profile.get("provider") == "workbuddy" else "low"
    else:
        effective_effort = effort
    profile["effective_effort"] = effective_effort
    profile["route_role"] = route_role
    profile["ready"] = err is None
    profile["error"] = err
    return profile


def task_model_error(primary, reviewer=None, subagent=None):
    profiles = [p for p in (primary, reviewer, subagent) if p is not None]
    if any(profile["provider"] not in PROVIDERS for profile in profiles):
        return "请先在「AI 引擎」选择并保存首选引擎。"
    if any(profile["provider"] == "openai_compat" and not profile["model"] for profile in profiles):
        return "请在「AI 引擎」填写并保存 OpenAI 兼容模型标识。"
    return None


def openai_compat_embed(base_url, api_key, model, texts, timeout=60, *, on_usage=None):
    if not model:
        raise EngineError("请先指定向量 Embedding 模型标识。")
    url = base_url.rstrip("/") + "/embeddings"
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "Subtext/0.1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = {"model": model, "input": texts}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read(16 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise EngineError(f"向量服务端点返回 HTTP {error.code}，请检查模型名称与凭据。") from error
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise EngineError("无法连接向量服务端点，请检查服务是否启动。") from error
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if on_usage is not None and isinstance(usage, dict):
        on_usage(first_token_count(usage, "prompt_tokens", "input_tokens", "inputTokens", "total_tokens", "totalTokens"))
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) != len(texts):
        raise EngineError("向量服务端点返回维度或条数不匹配。")
    vectors = []
    for item in sorted(data, key=lambda x: x.get("index", 0)):
        emb = item.get("embedding")
        if not isinstance(emb, list) or not emb or not all(isinstance(v, (int, float)) for v in emb):
            raise EngineError("向量服务端点返回了无效向量数据。")
        vectors.append([float(v) for v in emb])
    return vectors


def keychain_available():
    if sys.platform == "darwin":
        return Path("/usr/bin/security").is_file()
    if os.name == "nt":
        return hasattr(ctypes, "windll")
    return False


def _windows_cred_target():
    return f"{KEYCHAIN_SERVICE}:{KEYCHAIN_ACCOUNT}"


_API_KEY_CACHE_LOCK = threading.Lock()
_API_KEY_CACHE_TTL = 60.0
_API_KEY_CACHE = {"loaded": False, "value": None, "ts": 0.0}


def clear_api_key_cache():
    with _API_KEY_CACHE_LOCK:
        _API_KEY_CACHE["loaded"] = False
        _API_KEY_CACHE["value"] = None
        _API_KEY_CACHE["ts"] = 0.0


def store_api_key(secret):
    if not isinstance(secret, str) or not 1 <= len(secret.strip()) <= 512 or "\0" in secret or "\n" in secret or "\r" in secret:
        raise EngineError("API Key 格式无效（不可包含换行符，长度不超过 512 字符）。")
    cleaned = secret.strip()
    if sys.platform == "darwin" and Path("/usr/bin/security").is_file():
        # 使用 security -i 从 stdin 传入命令，避免密钥出现在进程命令行参数中。
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        script = f'add-generic-password -U -s "{KEYCHAIN_SERVICE}" -a "{KEYCHAIN_ACCOUNT}" -w "{escaped}"\n'
        proc = subprocess.run(
            ["/usr/bin/security", "-i"],
            input=script, text=True, capture_output=True, timeout=8,
        )
        if proc.returncode != 0:
            raise EngineError("无法写入 macOS 钥匙串，请检查系统凭据权限。")
        with _API_KEY_CACHE_LOCK:
            _API_KEY_CACHE["loaded"] = True
            _API_KEY_CACHE["value"] = cleaned
            _API_KEY_CACHE["ts"] = time.monotonic()
        return
    if os.name == "nt":
        _win_cred_write(_windows_cred_target(), cleaned)
        with _API_KEY_CACHE_LOCK:
            _API_KEY_CACHE["loaded"] = True
            _API_KEY_CACHE["value"] = cleaned
            _API_KEY_CACHE["ts"] = time.monotonic()
        return
    raise EngineError("当前系统凭据存储不可用，Subtext 不会以明文保存 API Key。")


def load_api_key():
    now = time.monotonic()
    with _API_KEY_CACHE_LOCK:
        if _API_KEY_CACHE["loaded"] and (now - _API_KEY_CACHE["ts"]) < _API_KEY_CACHE_TTL:
            return _API_KEY_CACHE["value"]
    value = None
    if sys.platform == "darwin" and Path("/usr/bin/security").is_file():
        proc = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
            text=True, capture_output=True, timeout=8,
        )
        if proc.returncode == 0:
            value = proc.stdout.strip() or None
    elif os.name == "nt":
        value = _win_cred_read(_windows_cred_target())
    with _API_KEY_CACHE_LOCK:
        _API_KEY_CACHE["loaded"] = True
        _API_KEY_CACHE["value"] = value
        _API_KEY_CACHE["ts"] = time.monotonic()
    return value


def delete_api_key():
    clear_api_key_cache()
    if sys.platform == "darwin" and Path("/usr/bin/security").is_file():
        subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT],
            text=True, capture_output=True, timeout=8,
        )
        return
    if os.name == "nt":
        _win_cred_delete(_windows_cred_target())


def _windows_fact_search_target():
    return f"{FACT_SEARCH_KEYCHAIN_SERVICE}:{KEYCHAIN_ACCOUNT}"


def store_fact_search_key(secret):
    if not isinstance(secret, str) or not 1 <= len(secret.strip()) <= 512 or "\0" in secret or "\n" in secret or "\r" in secret:
        raise EngineError("搜索 API Key 格式无效（不可包含换行符，长度不超过 512 字符）。")
    cleaned = secret.strip()
    if sys.platform == "darwin" and Path("/usr/bin/security").is_file():
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        script = f'add-generic-password -U -s "{FACT_SEARCH_KEYCHAIN_SERVICE}" -a "{KEYCHAIN_ACCOUNT}" -w "{escaped}"\n'
        proc = subprocess.run(
            ["/usr/bin/security", "-i"],
            input=script, text=True, capture_output=True, timeout=8,
        )
        if proc.returncode != 0:
            raise EngineError("无法写入 macOS 钥匙串，请检查系统凭据权限。")
        return
    if os.name == "nt":
        _win_cred_write(_windows_fact_search_target(), cleaned)
        return
    raise EngineError("当前系统凭据存储不可用，Subtext 不会以明文保存搜索 API Key。")


def load_fact_search_key():
    if sys.platform == "darwin" and Path("/usr/bin/security").is_file():
        proc = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", FACT_SEARCH_KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
            text=True, capture_output=True, timeout=8,
        )
        if proc.returncode == 0:
            value = proc.stdout.strip()
            return value or None
        return None
    if os.name == "nt":
        return _win_cred_read(_windows_fact_search_target())
    return None


def delete_fact_search_key():
    if sys.platform == "darwin" and Path("/usr/bin/security").is_file():
        subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", FACT_SEARCH_KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT],
            text=True, capture_output=True, timeout=8,
        )
        return
    if os.name == "nt":
        _win_cred_delete(_windows_fact_search_target())


def _win_advapi32():
    from ctypes import Structure, POINTER, c_bool, c_uint32, c_void_p, c_wchar_p

    class FILETIME(Structure):
        _fields_ = [("dwLowDateTime", c_uint32), ("dwHighDateTime", c_uint32)]

    class CREDENTIALW(Structure):
        _fields_ = [
            ("Flags", c_uint32), ("Type", c_uint32), ("TargetName", c_wchar_p),
            ("Comment", c_wchar_p), ("LastWritten", FILETIME), ("CredentialBlobSize", c_uint32),
            ("CredentialBlob", c_void_p), ("Persist", c_uint32), ("AttributeCount", c_uint32),
            ("Attributes", c_void_p), ("TargetAlias", c_wchar_p), ("UserName", c_wchar_p),
        ]

    advapi32 = ctypes.windll.advapi32
    advapi32.CredWriteW.argtypes = [POINTER(CREDENTIALW), c_uint32]
    advapi32.CredWriteW.restype = c_bool
    advapi32.CredReadW.argtypes = [c_wchar_p, c_uint32, c_uint32, POINTER(POINTER(CREDENTIALW))]
    advapi32.CredReadW.restype = c_bool
    advapi32.CredFree.argtypes = [c_void_p]
    advapi32.CredFree.restype = None
    advapi32.CredDeleteW.argtypes = [c_wchar_p, c_uint32, c_uint32]
    advapi32.CredDeleteW.restype = c_bool
    return advapi32, CREDENTIALW


def _win_cred_write(target, secret, *, user_name=None, raw_bytes=None):
    from ctypes import byref, c_void_p, cast

    advapi32, CREDENTIALW = _win_advapi32()
    raw = raw_bytes if raw_bytes is not None else secret.encode("utf-16-le")
    buf = ctypes.create_string_buffer(raw, len(raw))
    cred = CREDENTIALW()
    cred.Type = 1  # CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.UserName = user_name or KEYCHAIN_ACCOUNT
    cred.CredentialBlobSize = len(raw)
    cred.CredentialBlob = cast(buf, c_void_p)
    cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE
    if not advapi32.CredWriteW(byref(cred), 0):
        raise EngineError("无法写入 Windows 凭据管理器。")


def _win_cred_read(target, *, decode_utf16=True):
    from ctypes import POINTER, byref, string_at

    advapi32, CREDENTIALW = _win_advapi32()
    pcred = POINTER(CREDENTIALW)()
    if not advapi32.CredReadW(target, 1, 0, byref(pcred)):
        return None
    try:
        size = pcred.contents.CredentialBlobSize
        if not size or not pcred.contents.CredentialBlob:
            return None
        data = string_at(pcred.contents.CredentialBlob, size)
        return data.decode("utf-16-le") if decode_utf16 else data
    finally:
        advapi32.CredFree(pcred)


def _win_cred_delete(target):
    advapi32, _ = _win_advapi32()
    advapi32.CredDeleteW(target, 1, 0)


def _win_cred_write_chunked(base_target, text_value, *, user_name=None, max_chunk_bytes=2000, max_chunks=16):
    """安全将超过 2.5KB 限制的文本（如压缩后的 WorkBuddy 会话凭据）分片写入 Windows 凭据管理器。"""
    raw = text_value.encode("utf-8")
    chunks = [raw[i:i + max_chunk_bytes] for i in range(0, len(raw), max_chunk_bytes)] or [b""]
    if len(chunks) > max_chunks:
        raise EngineError("凭据体积超出 Windows 凭据管理器安全上限。")
    _win_cred_write(base_target, "", user_name=user_name, raw_bytes=f"chunks:{len(chunks)}".encode("ascii"))
    for idx, chunk in enumerate(chunks):
        _win_cred_write(f"{base_target}:p{idx}", "", user_name=user_name, raw_bytes=chunk)
    for idx in range(len(chunks), max_chunks):
        _win_cred_delete(f"{base_target}:p{idx}")


def _win_cred_read_chunked(base_target, *, max_chunks=16):
    header = _win_cred_read(base_target, decode_utf16=False)
    if not header:
        return None
    try:
        head_str = header.decode("ascii")
    except UnicodeDecodeError:
        return None
    if not head_str.startswith("chunks:"):
        return head_str
    try:
        count = int(head_str.split(":", 1)[1])
    except ValueError:
        return None
    if not 1 <= count <= max_chunks:
        return None
    parts = []
    for idx in range(count):
        piece = _win_cred_read(f"{base_target}:p{idx}", decode_utf16=False)
        if piece is None:
            return None
        parts.append(piece)
    try:
        return b"".join(parts).decode("utf-8")
    except UnicodeDecodeError:
        return None


def _win_cred_delete_chunked(base_target, *, max_chunks=16):
    _win_cred_delete(base_target)
    for idx in range(max_chunks):
        _win_cred_delete(f"{base_target}:p{idx}")


def validate_compat_url(raw_url):
    if not isinstance(raw_url, str) or not 8 <= len(raw_url.strip()) <= 256:
        raise EngineError("请输入有效的模型服务端点 URL。")
    cleaned = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise EngineError("端点 URL 须使用 https:// 或本机 http:// 地址。")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise EngineError("端点 URL 不得包含内嵌凭据、查询参数或片段。")
    host = parsed.hostname.lower()
    is_local = host in LOOPBACK_HOSTS
    if parsed.scheme == "http" and not is_local:
        raise EngineError("非本机端点必须使用 HTTPS 协议，禁止明文 HTTP 外发。")
    return cleaned, is_local


def read_compat_config(db):
    prepare_engine_tables(db)
    row = db.execute(
        "SELECT base_url, label, is_local FROM ai_compat_endpoints WHERE id = 1"
    ).fetchone()
    avail = keychain_available()
    has_key = bool(load_api_key()) if avail else False
    if row is None:
        return {**DEFAULT_COMPAT_CONFIG, "has_api_key": has_key, "keychain_available": avail}
    return {
        "base_url": row[0],
        "label": row[1],
        "is_local": bool(row[2]),
        "has_api_key": has_key,
        "keychain_available": avail,
    }


def save_compat_config(db, base_url, label="", api_key=None, clear_key=False):
    clean_url, is_local = validate_compat_url(base_url)
    clean_label = (label or "").strip()[:80] or ("本机兼容服务" if is_local else "OpenAI 兼容端点")
    if clear_key:
        delete_api_key()
    elif api_key is not None and str(api_key).strip():
        store_api_key(str(api_key))
    prepare_engine_tables(db)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db:
        db.execute("""
            INSERT INTO ai_compat_endpoints (id, base_url, label, is_local, updated_at)
            VALUES (1, ?, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                base_url = excluded.base_url,
                label = excluded.label,
                is_local = excluded.is_local,
                updated_at = excluded.updated_at
        """, (clean_url, clean_label, int(is_local), now))
    return read_compat_config(db)


def read_fact_search_config(db):
    prepare_engine_tables(db)
    row = db.execute(
        "SELECT provider, base_url FROM ai_fact_search_config WHERE id = 1"
    ).fetchone()
    avail = keychain_available()
    has_key = bool(load_fact_search_key()) if avail else False
    if row is None:
        return {**DEFAULT_FACT_SEARCH_CONFIG, "has_api_key": has_key, "keychain_available": avail}
    prov = row[0] if row[0] in FACT_SEARCH_PROVIDERS else "builtin_humanities"
    return {
        "provider": prov,
        "base_url": row[1] or "",
        "has_api_key": has_key,
        "keychain_available": avail,
    }


def save_fact_search_config(db, provider, base_url="", *, api_key=None, clear_key=False):
    clean_provider = str(provider or "builtin_humanities").strip().lower()
    if clean_provider not in FACT_SEARCH_PROVIDERS:
        raise EngineError("不支持的考据搜索源类型。")
    clean_url = str(base_url or "").strip().rstrip("/")
    if clean_provider == "searxng":
        if not clean_url:
            raise EngineError("选择自建 SearXNG 时请填写实例地址（例如 http://127.0.0.1:8080）。")
        clean_url, _ = validate_compat_url(clean_url)
    elif clean_url:
        clean_url, _ = validate_compat_url(clean_url)
    if clear_key:
        delete_fact_search_key()
    elif api_key is not None and str(api_key).strip():
        store_fact_search_key(str(api_key))
    prepare_engine_tables(db)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db:
        db.execute("""
            INSERT INTO ai_fact_search_config (id, provider, base_url, updated_at)
            VALUES (1, ?, ?, ?)
            ON CONFLICT (id) DO UPDATE SET
                provider = excluded.provider,
                base_url = excluded.base_url,
                updated_at = excluded.updated_at
        """, (clean_provider, clean_url, now))
    return read_fact_search_config(db)


def probe_openai_compat(db):
    cfg = read_compat_config(db)
    api_key = load_api_key()
    url = cfg["base_url"] + "/models"
    headers = {"Accept": "application/json", "User-Agent": "Subtext/0.1.0"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            return {"installed": True, "logged_in": False, "models": [], "detail": f"端点鉴权失败（HTTP {error.code}），请检查系统钥匙串中的 API Key。"}
        return {"installed": True, "logged_in": None, "models": [], "detail": f"端点返回 HTTP {error.code}，请检查端点地址（通常以 /v1 结尾）。"}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {"installed": False, "logged_in": None, "models": [], "detail": f"无法连接 {cfg['base_url']}，请确认服务已启动或网络可达。"}

    raw_models = payload.get("data", []) if isinstance(payload, dict) else []
    models = []
    for entry in raw_models[:120]:
        if isinstance(entry, dict):
            item = catalog_model(entry.get("id"), entry.get("id"), [], False)
            if item:
                models.append(item)
    detail = f"已连接 {'本机' if cfg['is_local'] else '云端'}端点，读取到 {len(models)} 个模型。" if models else "连接成功，但端点未返回模型列表，可手动输入模型标识。"
    return {"installed": True, "logged_in": True, "models": models, "detail": detail}


def _repair_json_text(raw):
    """通用轻量级 JSON 容错修复：处理字符串内未转义换行/制表符、非法反斜杠转义与尾逗号（不修改合法语义内容）。"""
    out = []
    in_str = False
    escaped = False
    valid_escapes = {'"', "\\", "/", "b", "f", "n", "r", "t", "u"}
    for ch in raw:
        if in_str:
            if escaped:
                if ch in valid_escapes:
                    out.append("\\")
                    out.append(ch)
                elif ch == "'":
                    out.append("'")
                elif ch == "\n":
                    out.append("\\n")
                elif ch == "\r":
                    out.append("\\r")
                elif ch == "\t":
                    out.append("\\t")
                else:
                    out.append("\\\\")
                    out.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            else:
                out.append(ch)
        else:
            if ch == '"':
                in_str = True
            out.append(ch)
    if escaped:
        out.append("\\\\")
    repaired = "".join(out)
    repaired = re.sub(r",(\s*[}\]])", r"\1", repaired)
    return repaired


def parse_resilient_json(content):
    """通用结构化 JSON 解析器（适用于 WorkBuddy / OpenAI 兼容 / 本地轻量模型）。"""
    if not isinstance(content, str) or not content.strip():
        return None
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    candidates = [text]
    fenced_blocks = [m.group(1).strip() for m in re.finditer(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", content)]
    # 若存在多个代码块，优先尝试最后一个（模型常先写草稿、最后给正式 JSON）
    for blk in reversed(fenced_blocks):
        candidates.append(blk)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start:end + 1])

    seen = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        for attempt in (cand, _repair_json_text(cand)):
            try:
                parsed = json.loads(attempt)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue

    # 兜底扫描：当正文夹杂多个 {…} 片段或前后附带散文时，用 raw_decode 逐个定位首个合法 JSON 对象
    decoder = json.JSONDecoder()
    for source_text in (text, _repair_json_text(text)):
        pos = 0
        hits = []
        while pos < len(source_text):
            brace = source_text.find("{", pos)
            if brace < 0:
                break
            try:
                obj, end_idx = decoder.raw_decode(source_text, brace)
                if isinstance(obj, dict):
                    hits.append(obj)
                pos = max(brace + 1, end_idx)
            except ValueError:
                pos = brace + 1
        if hits:
            # 优先返回字段最完整或最后一个 JSON 对象（避免误命中前文极短示例对象）
            hits.sort(key=lambda d: len(d))
            return hits[-1]
    return None


_ORIG_URLOPEN = urllib.request.urlopen
_HTTP_POOL_LOCK = threading.Lock()
_HTTP_POOL = {}
_HTTP_POOL_MAX_PER_HOST = 3
_HTTP_POOL_IDLE_TTL = 45.0


def _use_keepalive_pool():
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return False
    return not any(
        os.environ.get(var)
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    )


def _acquire_http_conn(scheme, host, port, timeout):
    key = (scheme, host, port)
    now = time.monotonic()
    with _HTTP_POOL_LOCK:
        bucket = _HTTP_POOL.get(key)
        while bucket:
            conn, last_used = bucket.pop()
            if (now - last_used) <= _HTTP_POOL_IDLE_TTL and conn.sock is not None:
                try:
                    conn.sock.settimeout(timeout)
                    return conn, True
                except OSError:
                    with suppress(OSError):
                        conn.close()
            else:
                with suppress(OSError):
                    conn.close()
    if scheme == "https":
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl.create_default_context()), False
    return http.client.HTTPConnection(host, port, timeout=timeout), False


def _release_http_conn(scheme, host, port, conn):
    key = (scheme, host, port)
    now = time.monotonic()
    with _HTTP_POOL_LOCK:
        bucket = _HTTP_POOL.setdefault(key, [])
        if len(bucket) < _HTTP_POOL_MAX_PER_HOST and conn.sock is not None:
            bucket.append((conn, now))
            return
    with suppress(OSError):
        conn.close()


class _KeepAliveResponse:
    def __init__(self, scheme, host, port, conn, resp):
        self._scheme = scheme
        self._host = host
        self._port = port
        self._conn = conn
        self._resp = resp
        self.headers = resp.headers
        self._reusable = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        can_reuse = (
            exc_type is None
            and self._reusable
            and not self._resp.will_close
            and self._resp.isclosed()
        )
        if can_reuse:
            _release_http_conn(self._scheme, self._host, self._port, self._conn)
        else:
            with suppress(OSError):
                self._resp.close()
            with suppress(OSError):
                self._conn.close()
        return False

    def read(self, amt=None):
        data = self._resp.read(amt)
        if self._resp.isclosed():
            self._reusable = True
        return data

    def __iter__(self):
        while True:
            line = self._resp.readline()
            if not line:
                self._reusable = True
                break
            yield line


def _open_keepalive_post(url, body_bytes, headers, timeout):
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname
    if not host or scheme not in {"http", "https"}:
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
        return urllib.request.urlopen(req, timeout=timeout)
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    req_headers = {**headers, "Connection": "keep-alive"}
    for attempt in range(2):
        conn, reused = _acquire_http_conn(scheme, host, port, timeout)
        try:
            conn.request("POST", path, body=body_bytes, headers=req_headers)
            resp = conn.getresponse()
        except (http.client.RemoteDisconnected, http.client.BadStatusLine, BrokenPipeError, ConnectionResetError, OSError):
            with suppress(OSError):
                conn.close()
            if reused and attempt == 0:
                continue
            raise
        if resp.status >= 400:
            err_headers = resp.headers
            with suppress(OSError):
                resp.read(65536)
            if not resp.will_close and resp.isclosed():
                _release_http_conn(scheme, host, port, conn)
            else:
                with suppress(OSError):
                    conn.close()
            raise urllib.error.HTTPError(url, resp.status, resp.reason, err_headers, None)
        return _KeepAliveResponse(scheme, host, port, conn, resp)
    raise OSError("无法建立模型端点连接。")


def _is_ollama_local_url(base_url):
    parsed = urllib.parse.urlsplit(str(base_url or "").strip())
    return (parsed.hostname or "").lower() in LOOPBACK_HOSTS and parsed.port == 11434


def openai_compat_chat_json(
    base_url, api_key, model, instructions, payload, timeout=90, *,
    on_usage=None, schema=None, on_chunk=None, max_tokens=None, fast_mode=False,
):
    if not model:
        raise EngineError("使用 OpenAI 兼容端点时，请先在「AI 引擎」指定模型标识。")
    url = base_url.rstrip("/") + "/chat/completions"
    system_content = instructions
    if isinstance(schema, dict):
        system_content = f"{instructions}\n\n输出 JSON Schema（严格遵守字段名与类型）：\n{json.dumps(schema, ensure_ascii=False)}"
    base_body = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_content},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    }
    if isinstance(max_tokens, int) and max_tokens > 0:
        base_body["max_tokens"] = max_tokens
    if fast_mode:
        fast_extra = {"think": False} if _is_ollama_local_url(base_url) else {"reasoning_effort": "low"}
    else:
        fast_extra = {}
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json" if on_chunk is not None else "application/json",
        "User-Agent": "Subtext/0.1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    def _open_response(body_dict):
        raw_bytes = json.dumps(body_dict).encode("utf-8")
        if _use_keepalive_pool():
            return _open_keepalive_post(url, raw_bytes, headers, timeout)
        req = urllib.request.Request(url, data=raw_bytes, headers=headers, method="POST")
        return urllib.request.urlopen(req, timeout=timeout)

    if on_chunk is not None:
        stream_body = {**base_body, **fast_extra, "stream": True, "stream_options": {"include_usage": True}}
        try:
            try:
                resp_cm = _open_response(stream_body)
            except urllib.error.HTTPError as first_err:
                if first_err.code == 400:
                    # 部分旧本机 OpenAI 兼容端点不支持 stream_options 或 think 参数，自动去掉后重试
                    resp_cm = _open_response({**base_body, "stream": True})
                else:
                    raise
            with resp_cm as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if "text/event-stream" in ctype:
                    parts = []
                    tokens = None
                    total_bytes = 0
                    for raw_line in resp:
                        total_bytes += len(raw_line)
                        if total_bytes > 4 * 1024 * 1024:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or line.startswith(":"):
                            continue
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            event = json.loads(data_str)
                        except ValueError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        reported = api_token_usage(event)
                        if reported is not None:
                            tokens = overlay_token_usage(tokens, reported)
                            if on_usage is not None:
                                on_usage(tokens)
                        choices_list = event.get("choices")
                        if isinstance(choices_list, list) and choices_list:
                            delta = choices_list[0].get("delta") if isinstance(choices_list[0], dict) else None
                            piece = delta.get("content") if isinstance(delta, dict) else None
                            if isinstance(piece, str) and piece:
                                parts.append(piece)
                                on_chunk(piece)
                    content = "".join(parts)
                    if not content.strip():
                        raise EngineError("模型端点返回了空内容。")
                    parsed = parse_resilient_json(content)
                    if parsed is None:
                        raise EngineError("模型未返回有效的结构化 JSON。")
                    return parsed, tokens
                # 端点忽略 stream=True 并直接返回 application/json，平滑兼容
                reply = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise EngineError(f"模型端点鉴权失败（HTTP {error.code}），请检查 API Key。") from error
            if error.code == 429:
                raise EngineError("模型端点触发频率或额度限制（HTTP 429），请稍后重试。") from error
            raise EngineError(f"模型端点请求失败（HTTP {error.code}）。") from error
        except TimeoutError as error:
            raise EngineError("模型端点响应超时，请稍后重试。") from error
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise EngineError("无法连接模型端点，请检查服务地址与网络。") from error
    else:
        try:
            try:
                resp_cm = _open_response({**base_body, **fast_extra})
            except urllib.error.HTTPError as first_err:
                if first_err.code == 400 and fast_extra:
                    resp_cm = _open_response(base_body)
                else:
                    raise
            with resp_cm as resp:
                reply = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise EngineError(f"模型端点鉴权失败（HTTP {error.code}），请检查 API Key。") from error
            if error.code == 429:
                raise EngineError("模型端点触发频率或额度限制（HTTP 429），请稍后重试。") from error
            raise EngineError(f"模型端点请求失败（HTTP {error.code}）。") from error
        except TimeoutError as error:
            raise EngineError("模型端点响应超时，请稍后重试。") from error
        except (urllib.error.URLError, OSError, ValueError) as error:
            raise EngineError("无法连接模型端点，请检查服务地址与网络。") from error

    tokens = api_token_usage(reply)
    if on_usage is not None:
        on_usage(tokens)

    try:
        content = reply["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise EngineError("模型端点未返回有效回复内容。") from error
    if not isinstance(content, str) or not content.strip():
        raise EngineError("模型端点返回了空内容。")
    if on_chunk is not None:
        on_chunk(content)
    parsed = parse_resilient_json(content)
    if parsed is None:
        raise EngineError("模型未返回有效的结构化 JSON。")

    return parsed, tokens


class ToolsUnsupportedError(EngineError):
    """OpenAI 兼容端点不支持原生 tools 参数时抛出的可降级异常。"""


def openai_compat_chat_tools(base_url, api_key, model, messages, tools, timeout=90, *, on_usage=None):
    """调用 OpenAI 兼容端点支持原生 Function Calling（tools）的单轮对话。"""
    if not model:
        raise EngineError("使用 OpenAI 兼容端点时，请先在「AI 引擎」指定模型标识。")
    url = base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "temperature": 0.2,
        "messages": messages,
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Subtext/0.1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            reply = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise EngineError(f"模型端点鉴权失败（HTTP {error.code}），请检查 API Key。") from error
        if error.code == 429:
            raise EngineError("模型端点触发频率或额度限制（HTTP 429），请稍后重试。") from error
        if error.code in (400, 404, 422) and tools:
            raise ToolsUnsupportedError(f"模型端点暂不支持原生 tools（HTTP {error.code}），将自动回退至受控结构化算子回路。") from error
        raise EngineError(f"模型端点请求失败（HTTP {error.code}）。") from error
    except TimeoutError as error:
        raise EngineError("模型端点响应超时，请稍后重试。") from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise EngineError("无法连接模型端点，请检查服务地址与网络。") from error

    tokens = api_token_usage(reply)
    if on_usage is not None:
        on_usage(tokens)

    try:
        message = reply["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as error:
        raise EngineError("模型端点未返回有效回复内容。") from error
    if not isinstance(message, dict):
        raise EngineError("模型端点未返回有效回复内容。")
    return message, tokens


def structured_schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


class StructuredModel:
    """共享的无工具本机 CLI / OpenAI 兼容端点结构化 JSON 客户端。"""

    def __init__(
        self,
        preview,
        timeout=180,
        max_response=48_000,
        reuse_session=False,
        priority="normal",
        *,
        compat_base_url=None,
        pass_schema_to_compat=True,
        max_tokens=None,
        fast_mode=False,
        temp_prefix="subtext-model-",
        scope_error_label="研究",
        incomplete_error="引擎未完整返回结构化结果。",
        compat_missing_error=None,
    ):
        self.provider = preview["provider"]
        self.model = token_or_none(preview.get("model"))
        self.effort = token_or_none(preview.get("effort"))
        self.compat_base_url = compat_base_url or preview.get("compat_base_url")
        self.timeout = timeout
        self.max_response = max_response
        self.priority = priority
        self._pass_schema_to_compat = pass_schema_to_compat
        self._max_tokens = max_tokens if isinstance(max_tokens, int) and max_tokens > 0 else None
        self._fast_mode = bool(fast_mode)
        self._temp_prefix = temp_prefix
        self._scope_error_label = scope_error_label
        self._incomplete_error = incomplete_error
        self.last_usage = None
        self._wb_session_box = {} if reuse_session else None
        if self.provider == "openai_compat":
            if compat_missing_error:
                if not self.compat_base_url or not self.model:
                    raise EngineError(compat_missing_error)
            else:
                if not self.compat_base_url:
                    raise EngineError("请先在「AI 引擎」配置 OpenAI 兼容服务端点。")
                if not self.model:
                    raise EngineError("使用 OpenAI 兼容服务时，请先指定模型标识。")
            self.cli = None
        else:
            self.cli = find_codex() if self.provider == "codex" else find_workbuddy()
            if not self.cli:
                raise EngineError("未找到所选引擎的 CLI，请在「AI 引擎」检查配置。")
        self.use_workbuddy_lite = self.provider == "workbuddy" and workbuddy_lite(self.cli)

    async def request(self, instructions, payload, schema, *, on_chunk=None):
        self.last_usage = None
        if self.use_workbuddy_lite:
            parsed, self.last_usage = await workbuddy_lite_json(
                self.model, self.effort, instructions, payload, schema, self.timeout, self.max_response,
                session_box=self._wb_session_box, priority=self.priority, on_chunk=on_chunk,
                on_usage=lambda tokens: setattr(self, "last_usage", tokens),
            )
            return parsed
        if self.provider == "openai_compat":
            api_key = load_api_key()
            usage = None

            def capture_usage(tokens):
                nonlocal usage
                usage = tokens

            compat_kwargs = {"on_usage": capture_usage}
            if self._pass_schema_to_compat:
                compat_kwargs["schema"] = schema
            if on_chunk is not None:
                compat_kwargs["on_chunk"] = on_chunk
            if self._max_tokens is not None:
                compat_kwargs["max_tokens"] = self._max_tokens
            if self._fast_mode:
                compat_kwargs["fast_mode"] = True
            try:
                parsed, _ = await asyncio.to_thread(
                    openai_compat_chat_json,
                    self.compat_base_url, api_key, self.model, instructions, payload, self.timeout,
                    **compat_kwargs,
                )
            finally:
                self.last_usage = usage
            return parsed
        content = json.dumps(payload, ensure_ascii=False)
        with TemporaryDirectory(prefix=self._temp_prefix) as cwd:
            if self.provider == "codex":
                schema_file = Path(cwd) / "result.schema.json"
                schema_file.write_text(json.dumps(schema), encoding="utf-8")
                args = [
                    "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                    "--sandbox", "read-only", "--json", "--color", "never",
                    "--output-schema", str(schema_file), "-c", 'model_provider="openai"',
                    "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0",
                    "-c", "analytics.enabled=false", "-c", 'approval_policy="never"',
                    "--enable", "skip_host_skill_discovery",
                ]
                for feature in (
                    "shell_tool", "unified_exec", "code_mode", "code_mode_host",
                    "apps", "plugins", "hooks", "browser_use", "browser_use_external",
                    "in_app_browser", "computer_use", "image_generation", "view_image",
                    "multi_agent", "multi_agent_v2", "memories",
                ):
                    args.extend(["--disable", feature])
                if self.model:
                    args.extend(["--model", self.model])
                if self.effort:
                    args.extend(["-c", "model_reasoning_effort=" + json.dumps(self.effort)])
                args.append("-")
                content = instructions + "\n\n输入 JSON\n" + content
            else:
                args = ["-p", "--output-format", "stream-json", "--verbose", *NO_TOOLS,
                        "--system-prompt", instructions]
                if self.model:
                    args.extend(["--model", self.model])
                if self.effort:
                    args.extend(["--effort", self.effort])
            process = await spawn(self.cli, args, cwd)
            try:
                result = await asyncio.wait_for(self.read_result(process, content, on_chunk=on_chunk), timeout=self.timeout)
            except TimeoutError as error:
                raise EngineError("引擎调用超时，请稍后重试。") from error
            finally:
                await stop_process(process)
        if not isinstance(result, str) or len(result) > self.max_response:
            raise EngineError("引擎返回过长或无法读取的结果。")
        try:
            parsed = json.loads(result)
        except ValueError as error:
            raise EngineError("引擎未返回有效的结构化结果。") from error
        if not isinstance(parsed, dict):
            raise EngineError("引擎未返回有效的结构化结果。")
        return parsed

    async def read_result(self, process, content, *, on_chunk=None):
        process.stdin.write(content.encode("utf-8"))
        await process.stdin.drain()
        process.stdin.close()
        result = None
        complete = False
        streamed_len = 0
        assistant_usage = {}
        for _ in range(8_000):
            line = await process.stdout.readline()
            if not line:
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            event_type = event.get("type")
            if self.provider == "codex" and event_type in {"turn.completed", "turn.failed"}:
                self.last_usage = normalize_token_usage(event.get("usage"))
            if event_type in {"error", "turn.failed"}:
                raise EngineError("引擎调用失败，请检查登录、模型权限或额度。")
            if self.provider == "codex":
                item = event.get("item", {})
                kind = item.get("type") if isinstance(item, dict) else None
                if "item" in event and kind not in {"agent_message", "reasoning", "todo_list"}:
                    raise EngineError(f"引擎请求触发了{self._scope_error_label}范围以外的操作，任务已停止。")
                if on_chunk is not None and event_type in {
                    "item.agent_message.delta", "response.output_text.delta", "agent_message_delta",
                }:
                    delta = event.get("delta")
                    if isinstance(delta, str) and delta:
                        streamed_len += len(delta)
                        on_chunk(delta)
                elif on_chunk is not None and event_type == "item.updated" and kind == "agent_message":
                    partial_text = item.get("text")
                    if isinstance(partial_text, str) and len(partial_text) > streamed_len:
                        on_chunk(partial_text[streamed_len:])
                        streamed_len = len(partial_text)
                if event_type == "item.completed" and kind == "agent_message":
                    result = item.get("text")
                    if on_chunk is not None and isinstance(result, str) and len(result) > streamed_len:
                        on_chunk(result[streamed_len:])
                        streamed_len = len(result)
                if event_type == "turn.completed":
                    complete = True
                    break
            elif event_type == "result":
                self.last_usage = overlay_token_usage(
                    self.last_usage, normalize_token_usage(event.get("usage"), workbuddy=True),
                )
                if event.get("is_error") or event.get("subtype") != "success":
                    raise EngineError("WorkBuddy 调用失败，请检查登录、模型权限或额度。")
                result = event.get("result")
                if on_chunk is not None and isinstance(result, str) and len(result) > streamed_len:
                    on_chunk(result[streamed_len:])
                    streamed_len = len(result)
                complete = True
                break
            elif event_type == "stream_event" and on_chunk is not None:
                inner = event.get("event") if isinstance(event.get("event"), dict) else {}
                delta = inner.get("delta") if isinstance(inner.get("delta"), dict) else {}
                piece = delta.get("text")
                if isinstance(piece, str) and piece:
                    streamed_len += len(piece)
                    on_chunk(piece)
            elif event_type == "assistant":
                message = event.get("message")
                if not isinstance(message, dict):
                    continue
                usage = normalize_token_usage(message.get("usage"), workbuddy=True)
                if usage is not None:
                    key = message.get("id")
                    key = key if isinstance(key, str) and key else None
                    assistant_usage[key] = overlay_token_usage(assistant_usage.get(key), usage)
                    self.last_usage = sum_response_usage(assistant_usage)
                blocks = message.get("content", [])
                if not isinstance(blocks, list):
                    continue
                if any(isinstance(block, dict) and block.get("type") in {"tool_use", "server_tool_use"} for block in blocks):
                    raise EngineError(f"WorkBuddy 请求触发了{self._scope_error_label}范围以外的操作，任务已停止。")
                if on_chunk is not None:
                    text_acc = "".join(
                        block.get("text", "") for block in blocks
                        if isinstance(block, dict) and block.get("type") == "text"
                    )
                    if len(text_acc) > streamed_len:
                        on_chunk(text_acc[streamed_len:])
                        streamed_len = len(text_acc)
        if not complete or not result:
            raise EngineError(self._incomplete_error)
        return result

    _read_result = read_result


def record_usage(db, provider, model, task_kind, calls, status, prompt_tokens=None, completion_tokens=None,
                 *, document_id=None):
    prepare_engine_tables(db)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db:
        db.execute("""
            INSERT INTO ai_usage_records (
                recorded_at, provider, model, task_kind, calls, status, prompt_tokens, completion_tokens, document_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            now, provider, model, task_kind, max(0, int(calls)), status,
            usage_count(prompt_tokens), usage_count(completion_tokens), document_id,
        ))


def usage_count(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


TOKEN_FIELDS = ("prompt_tokens", "completion_tokens")


def first_token_count(usage, *fields):
    for field in fields:
        count = usage_count(usage.get(field))
        if count is not None:
            return count
    return None


def first_positive_token_count(usage, *fields):
    for field in fields:
        count = usage_count(usage.get(field))
        if count:
            return count
    return 0


def normalize_token_usage(usage, *, workbuddy=False):
    if not isinstance(usage, dict):
        return None
    prompt = first_token_count(usage, "input_tokens", "inputTokens", "prompt_tokens", "promptTokens")
    completion = first_token_count(usage, "output_tokens", "outputTokens", "completion_tokens", "completionTokens")
    if workbuddy:
        # WorkBuddy's cache-miss count is disjoint from reads. When its reported
        # total matches input + output, reads are already included in input.
        miss = first_token_count(usage, "cachedMissTokens", "cacheMissTokens")
        reads = first_positive_token_count(
            usage, "cache_read_input_tokens", "cacheReadInputTokens", "cacheTokens",
            "prompt_cache_hit_tokens", "cached_tokens",
        )
        writes = first_positive_token_count(
            usage, "cache_creation_input_tokens", "cacheCreationInputTokens",
            "cachedWriteTokens", "prompt_cache_write_tokens",
        )
        total = first_token_count(usage, "total_tokens", "totalTokens")
        if miss is not None:
            prompt = usage_count(miss + reads + writes)
        elif prompt is not None:
            reads_included = completion is not None and total == prompt + completion
            prompt = usage_count(prompt + writes + (0 if reads_included else reads))
        # These WorkBuddy fields report thinking separately from generated text.
        if completion is not None:
            thinking = first_token_count(
                usage, "completion_thinking_tokens", "completionThinkingTokens", "reasoningTokens",
            ) or 0
            completion = usage_count(completion + thinking)
    if prompt is None and completion is None:
        return None
    return {"prompt_tokens": prompt, "completion_tokens": completion}


def api_token_usage(reply):
    if not isinstance(reply, dict):
        return None
    tokens = normalize_token_usage(reply.get("usage"))
    if tokens is not None:
        return tokens
    # Some Ollama-compatible gateways forward the native counters.
    return normalize_token_usage({
        "input_tokens": reply.get("prompt_eval_count"),
        "output_tokens": reply.get("eval_count"),
    })


def overlay_token_usage(previous, latest):
    if previous is None or latest is None:
        return latest if previous is None else previous
    return {field: latest[field] if latest[field] is not None else previous[field] for field in TOKEN_FIELDS}


def add_token_usage(first, second):
    if first is None or second is None:
        return second if first is None else first
    return {
        field: usage_count((first[field] or 0) + (second[field] or 0))
        if first[field] is not None or second[field] is not None else None
        for field in TOKEN_FIELDS
    }


def sum_response_usage(responses):
    # An unidentified snapshot can duplicate an identified response.
    total = None
    for response_id, tokens in responses.items():
        if response_id is not None or len(responses) == 1:
            total = add_token_usage(total, tokens)
    return total


class MeteredModel:
    def __init__(self, model, db_path, task_kind, document_id=None):
        self.model = model
        self.db_path = db_path
        self.task_kind = task_kind
        self.document_id = document_id
        self.tokens_reported = False
        self.prompt_tokens = 0
        self.completion_tokens = 0

    async def request(self, instructions, payload, schema, *, on_chunk=None):
        return await self._request(self.model, instructions, payload, schema, on_chunk=on_chunk)

    async def parallel_request(self, instructions, payload, schema):
        from copy import copy

        model = copy(self.model)
        model._wb_session_box = None
        return await self._request(model, instructions, payload, schema)

    async def _request(self, model, instructions, payload, schema, *, on_chunk=None):
        model.last_usage = None
        status = "failed"
        try:
            req_kwargs = {"on_chunk": on_chunk} if on_chunk is not None else {}
            async with agent_model_slot(model):
                result = await model.request(instructions, payload, schema, **req_kwargs)
            status = "completed"
            return result
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            tokens = model.last_usage or {}
            prompt = tokens.get("prompt_tokens")
            completion = tokens.get("completion_tokens")
            if prompt is not None or completion is not None:
                self.tokens_reported = True
                self.prompt_tokens += prompt or 0
                self.completion_tokens += completion or 0
            with closing(sqlite3.connect(self.db_path, timeout=15.0)) as db:
                record_usage(db, self.model.provider, self.model.model, self.task_kind, 1, status,
                             prompt, completion, document_id=self.document_id)
            if status != "cancelled":
                ctl.emit("usage", prompt_tokens=prompt, completion_tokens=completion)


def document_usage_summary(db, document_id):
    prepare_engine_tables(db)
    if db.execute("SELECT 1 FROM source_documents WHERE document_id = ?", (document_id,)).fetchone() is None:
        raise EngineError("找不到当前版本。")
    calls, prompt, completion, incomplete = db.execute("""
        SELECT COALESCE(SUM(calls), 0), SUM(prompt_tokens), SUM(completion_tokens),
               COALESCE(SUM(CASE WHEN prompt_tokens IS NULL OR completion_tokens IS NULL THEN calls ELSE 0 END), 0)
        FROM ai_usage_records WHERE document_id = ?
    """, (document_id,)).fetchone()
    return {
        "document_id": document_id,
        "calls": calls,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "unknown_calls": incomplete,
    }


def usage_summary(db):
    prepare_engine_tables(db)
    today_prefix = datetime.now(timezone.utc).date().isoformat()
    rows = db.execute("""
        SELECT provider, SUM(calls), SUM(prompt_tokens), SUM(completion_tokens),
               SUM(CASE WHEN prompt_tokens IS NULL OR completion_tokens IS NULL THEN calls ELSE 0 END),
               SUM(CASE WHEN recorded_at LIKE ? THEN calls ELSE 0 END)
        FROM ai_usage_records GROUP BY provider ORDER BY provider
    """, (today_prefix + "%",)).fetchall()
    providers = [
        {"provider": provider, "calls": calls, "prompt_tokens": prompt,
         "completion_tokens": completion, "unknown_calls": incomplete}
        for provider, calls, prompt, completion, incomplete, _ in rows
    ]
    recent = [
        {
            "recorded_at": row[0],
            "provider": row[1],
            "model": row[2],
            "task_kind": row[3],
            "calls": row[4],
            "status": row[5],
            "prompt_tokens": row[6],
            "completion_tokens": row[7],
        }
        for row in db.execute("""
            SELECT recorded_at, provider, model, task_kind, calls, status, prompt_tokens, completion_tokens
            FROM ai_usage_records ORDER BY record_id DESC LIMIT 20
        """)
    ]
    return {
        "today_calls": sum(row[5] for row in rows),
        "total_calls": sum(row[1] for row in rows),
        "unknown_calls": sum(row[4] for row in rows),
        "tokens_status": "reported" if any(row[2] is not None or row[3] is not None for row in rows) else "unknown",
        "reported_prompt_tokens": sum(row[2] or 0 for row in rows),
        "reported_completion_tokens": sum(row[3] or 0 for row in rows),
        "providers": providers,
        "recent": recent,
    }


@dataclass
class LocalCli:
    argv: tuple
    env: dict


def installed_command(name, fallback_paths):
    found = shutil.which(name)
    if found:
        return found
    return next((str(path) for path in fallback_paths if path.is_file() and os.access(path, os.X_OK)), None)


def _windows_codex_app_paths():  # 读取当前用户注册的 Codex 桌面版路径。
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))  # 从系统目录定位 PowerShell。
    powershell = windows / "System32/WindowsPowerShell/v1.0/powershell.exe"  # 使用系统自带的程序。
    command = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; (Get-AppxPackage -Name OpenAI.Codex).InstallLocation"  # 只查询对应的应用包。
    with suppress(OSError, subprocess.TimeoutExpired):  # 查询不可用时保留从 PATH 找到的入口。
        result = subprocess.run(  # 通过 Windows 应用登记获取安装位置。
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],  # 使用固定查询参数。
            capture_output=True, encoding="utf-8", errors="replace", timeout=5,  # 限制探测等待时间。
            creationflags=subprocess.CREATE_NO_WINDOW,  # 保持设置页面无额外控制台窗口。
        )  # 探测结束后仅使用成功输出。
        if result.returncode == 0:  # 忽略系统查询错误。
            for line in result.stdout.splitlines():  # 兼容系统返回多条安装记录。
                if (root := Path(line.strip())).is_absolute():  # 从绝对安装路径定位可执行文件。
                    yield root / "app/resources/codex.exe"  # 查找桌面版随附 CLI。


def codex_installations(*, include_desktop=True):  # 按原探测顺序枚举可选的本机安装。
    if override := os.environ.get("SUBTEXT_CODEX_BIN"):  # 显式覆盖继续优先。
        binary = installed_command(override, [])  # 保留自定义版本或命令包装器。
        return [binary] if binary else []  # 覆盖值无效时返回未发现状态。
    names = ("codex.exe", "codex.cmd") if os.name == "nt" else ("codex",)  # Windows 识别官方原生和 npm 入口。
    default = shutil.which("codex")  # 优先保留已有的 PATH 默认入口。
    paths = [Path(default)] if default and Path(default).name.lower() in names else []  # 跳过 pyenv 等工具的同名批处理。
    for directory in os.get_exec_path():  # 检查被其他安装遮蔽的 PATH 目录。
        root = Path(directory.strip('"'))  # Windows 路径可能带外层引号。
        if root.is_absolute():  # 只检查明确配置的目录。
            if binary := installed_command(str(root / names[0]), [root / name for name in names[1:]]):  # 每个目录保留一个入口。
                paths.append(Path(binary))  # 稍后合并同一程序的不同链接。
    paths.extend((Path("/opt/homebrew/bin/codex"), Path("/usr/local/bin/codex")))  # 保留原有 Homebrew 检测。
    if sys.platform == "darwin":  # 保留 macOS 桌面包的检测。
        for base in (Path("/Applications"), Path.home() / "Applications"):  # 检查系统和用户应用目录。
            for app in ("ChatGPT.app", "Codex.app"):  # 两种应用都可能携带 CLI。
                paths.append(base / app / "Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")  # 保留原有资源路径。
    paths.extend(sorted((Path.home() / ".nvm/versions/node").glob("*/bin/codex"), reverse=True))  # 保留 nvm 的安装顺序。
    if os.name == "nt" and include_desktop:  # 补充桌面启动时未进入 PATH 的 Windows 安装。
        if appdata := os.environ.get("APPDATA"):  # 检查默认的用户级 npm 目录。
            paths.append(Path(appdata) / "npm/codex.cmd")  # 兼容桌面进程未刷新 PATH。
        paths.extend(_windows_codex_app_paths())  # 补充 Windows 桌面版注册的入口。
    unique = {}  # 使用实际文件路径合并符号链接和大小写别名。
    for path in paths:  # 保留同一程序首个入口的原始路径。
        if path.is_file() and os.access(path, os.X_OK):  # 仅返回可以启动的文件。
            unique.setdefault(os.path.normcase(os.path.realpath(path)), str(path.absolute()))  # 保留探测优先级。
    return list(unique.values())  # 返回可供查询的路径。


def _codex_version(binary):  # 用版本输出确认候选确实是 Codex CLI。
    argv = _wrap_windows_argv((binary, "--version"))  # 使用与实际启动相同的参数包装。
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}  # 避免弹出控制台。
    with suppress(OSError, subprocess.TimeoutExpired), TemporaryDirectory(prefix="subtext-codex-version-") as cwd:  # 在临时目录运行。
        result = subprocess.run(argv, cwd=cwd, capture_output=True, encoding="utf-8", errors="replace", timeout=3, **flags)  # 限时读取版本。
        if result.returncode == 0:  # 兼容早期 npm 版输出纯版本号。
            if match := re.fullmatch(r"(?:codex-cli\s+)?(\d+\.\d+\.\d+(?:[-+][\w.+-]+)?)", result.stdout.strip()):  # 支持正式版和预发布版。
                return match[1]  # 向设置页提供版本标签。
    return None  # 无法确认的文件不加入自动选择列表。


def _saved_codex_path():  # 读取与本机书库关联的安装偏好。
    if library := os.environ.get("SUBTEXT_ENGINE_LIBRARY"):  # 书库路径来自统一后端入口。
        with suppress(sqlite3.OperationalError), closing(sqlite3.connect(Path(library).as_uri() + "?mode=ro", uri=True)) as db:  # 老书库缺表时使用自动探测。
            row = db.execute("SELECT path FROM ai_codex_cli_preference WHERE id = 1").fetchone()  # 按主键读取一行。
            return row[0] if row else None  # 缺少已保存路径时继续自动发现。
    return None  # 独立调用沿用自动发现。


def find_codex():  # 供统一首选引擎的实际研究请求使用。
    override = os.environ.get("SUBTEXT_CODEX_BIN")  # 环境覆盖优先于界面保存值。
    preferred = None if override else _saved_codex_path()  # 读取已选择的安装。
    paths = codex_installations(include_desktop=False)  # 优先检查常规安装以减少系统查询。
    if override:  # 用户可显式指定自定义命令包装器。
        binary = next(iter(paths), None)  # 沿用原先的覆盖行为。
    else:  # 自动选择已保存的入口或首个可运行入口。
        binary = preferred if preferred in paths else next((path for path in paths if _codex_version(path)), None)  # 只接受已发现的路径。
        if os.name == "nt" and (not binary or (preferred and preferred not in paths)):  # 需要时查找 PATH 外的桌面版。
            extra = [path for path in codex_installations() if path not in paths]  # 跳过已检查的入口。
            binary = preferred if preferred in extra else binary or next((path for path in extra if _codex_version(path)), None)  # 恢复已保存安装或采用可用候选。
    return LocalCli((binary,), os.environ.copy()) if binary else None  # 使用与模型探测相同的进程结构。


def _windows_workbuddy_install_dirs():  # 从 Windows 卸载登记中读取桌面版实际安装目录。
    import winreg  # 仅在 Windows 的 WorkBuddy 自动检测中加载注册表接口。

    uninstall_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"  # 安装程序使用的卸载登记位置。
    views = (  # 覆盖当前用户以及系统的两种注册表视图。
        (winreg.HKEY_CURRENT_USER, 0),  # 当前用户的安装记录不区分位数。
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),  # 读取 64 位系统视图。
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),  # 读取 32 位安装程序的记录。
    )  # 按当前用户优先的顺序检查。
    for hive, view in views:  # 逐个检查可读取的安装登记。
        access = winreg.KEY_READ | view  # 子项沿用父项的只读权限及位数视图。
        with suppress(OSError), winreg.OpenKey(hive, uninstall_key, 0, access) as entries:  # 跳过无法读取的注册表视图。
            for index in range(winreg.QueryInfoKey(entries)[0]):  # 枚举该视图登记的软件。
                with suppress(OSError), winreg.OpenKey(entries, winreg.EnumKey(entries, index), 0, access) as entry:  # 跳过无法读取的单条登记。
                    name = winreg.QueryValueEx(entry, "DisplayName")[0]  # 读取产品显示名。
                    if not isinstance(name, str) or not re.match(r"^WorkBuddy(?:\s|$)", name, re.IGNORECASE):  # 兼容名称附带版本号的安装记录。
                        continue  # 保留其余软件登记的遍历。
                    for field in ("InstallLocation", "DisplayIcon"):  # 兼容只登记了桌面程序图标的版本。
                        with suppress(OSError):  # 缺少某个字段时继续检查另一个字段。
                            value = winreg.QueryValueEx(entry, field)[0]  # 仅读取匹配 WorkBuddy 的路径字段。
                            if not isinstance(value, str) or not value.strip():  # 跳过未填写或类型异常的路径。
                                continue  # 继续检查下一候选字段。
                            if field == "DisplayIcon":  # 图标路径可能附带资源编号。
                                value = re.sub(r",\s*-?\d+\s*$", "", value)  # 只剥离末尾的图标资源编号。
                            path = Path(os.path.expandvars(value.strip().strip('"')))  # 展开变量并去掉外层引号。
                            if path.is_absolute() and field == "InstallLocation":  # 直接使用登记的绝对安装目录。
                                yield path  # 交给现有规则验证随附 CLI 是否存在。
                            elif path.is_absolute() and path.name.lower() == "workbuddy.exe":  # 仅从 WorkBuddy 桌面程序路径推导目录。
                                yield path.parent  # 交给现有规则验证随附 CLI 是否存在。


def workbuddy_bundles():
    if sys.platform == "darwin":
        bases = [p / "WorkBuddy.app/Contents/Resources" for p in (Path("/Applications"), Path.home() / "Applications")]
        return [base / "app.asar.unpacked/cli/bin/codebuddy" for base in bases]
    if os.name == "nt":
        roots = [Path(os.environ[variable]) / suffix for variable, suffix in (  # 优先保留默认安装目录的检测顺序。
            ("LOCALAPPDATA", "Programs/WorkBuddy"),  # 当前用户的默认安装目录。
            ("ProgramFiles", "WorkBuddy"),  # 64 位系统默认目录。
            ("ProgramFiles(x86)", "WorkBuddy"),  # 32 位系统默认目录。
        ) if variable in os.environ]  # 跳过系统未设置的目录变量。
        roots.extend(_windows_workbuddy_install_dirs())  # 补充从 Windows 安装登记发现的自定义目录。
        out = []
        for root in dict.fromkeys(roots):  # 同一路径出现在多个安装登记时只检查一次。
            bin_dir = root / "resources/app.asar.unpacked/cli/bin"  # 按桌面版目录结构定位随附的 CLI。
            for name in ("codebuddy", "codebuddy.js", "codebuddy.mjs", "codebuddy.exe", "codebuddy.cmd"):
                out.append(bin_dir / name)
        return out
    return [Path("/opt/WorkBuddy/resources/app.asar.unpacked/cli/bin/codebuddy")]


def workbuddy_lite(cli):
    bundle = Path(cli.argv[-1]).parent.parent / "dist"
    return (bundle / "codebuddy-lite-wb.mjs").is_file() and not any(
        path.stem in {"codebuddy", "codebuddy-headless"} for path in bundle.iterdir()
    )


def _windows_node_candidates():
    out = []
    for variable, suffix in (
        ("ProgramFiles", "nodejs/node.exe"),
        ("ProgramFiles(x86)", "nodejs/node.exe"),
        ("LOCALAPPDATA", "Programs/nodejs/node.exe"),
        ("NVM_SYMLINK", "node.exe"),
    ):
        if variable in os.environ:
            out.append(Path(os.environ[variable]) / suffix)
    out.extend((Path.home() / ".workbuddy/binaries/node/versions").glob("*/node.exe"))
    out.extend((Path.home() / ".workbuddy/binaries/node/versions").glob("*/bin/node.exe"))
    return out


def _wrap_windows_argv(argv):
    """Windows 下包装批处理，含空格的路径交给系统处理外层引号。"""
    if os.name == "nt" and argv and str(argv[0]).lower().endswith((".cmd", ".bat")):
        if any(char.isspace() for char in str(argv[0])):  # 避免 cmd /s 移除含空格路径所需的引号。
            return tuple(argv)  # 由 Windows 以原参数启动批处理。
        comspec = os.environ.get("ComSpec") or "cmd.exe"
        return (comspec, "/d", "/s", "/c", *argv)
    return tuple(argv)


def find_workbuddy():
    override = os.environ.get("SUBTEXT_WORKBUDDY_BIN")
    if override:
        binary = shutil.which(override)
        candidate = Path(binary) if binary else Path(override).expanduser()
        if not candidate.is_file():
            return None
        candidates = [candidate.resolve()]
    else:
        candidates = workbuddy_bundles()
    for binary in candidates:
        if not binary.is_file():
            continue
        env = os.environ.copy()
        product = binary.parent.parent / "product.json"
        if product.is_file():
            with product.open(encoding="utf-8") as file:
                data = json.load(file)
            if "workbuddy" not in str(data.get("productName", "")).lower():
                continue
            for key in ("ACC_PRODUCT_CONFIG", "ACC_PRODUCT_CONFIG_PATH", "ACC_PRODUCT_CONFIG_V2"):
                env.pop(key, None)
            identity = ("productName", "applicationName", "platform", "endpoint", "authentication",
                        "productConfigPathEnv", "productConfigEnv")
            env["ACC_PRODUCT_CONFIG_V3"] = json.dumps({key: data[key] for key in identity if key in data})
            env["CODEBUDDY_HOST"] = "workbuddy-desktop"
            env["CODEBUDDY_CONFIG_DIR"] = env["WORKBUDDY_CONFIG_DIR"] = str(Path.home() / ".workbuddy")
        with binary.open("rb") as file:
            header = file.read(120)
        argv = (str(binary),)
        if binary.suffix.lower() in {".js", ".mjs"} or (header.startswith(b"#!") and b"node" in header.splitlines()[0]):
            if os.name == "nt":
                node_paths = _windows_node_candidates()
                node = installed_command("node.exe", node_paths) or installed_command("node", node_paths)
            else:
                roots = list((Path.home() / ".nvm/versions/node").glob("*/bin/node"))
                roots += list((Path.home() / ".workbuddy/binaries/node/versions").glob("*/bin/node"))
                node = installed_command("node", [Path("/opt/homebrew/bin/node"), Path("/usr/local/bin/node"), *roots])
            if not node:
                raise EngineError("已找到 WorkBuddy，请先让应用能够访问 Node.js 再刷新。")
            argv = (node, str(binary))
        env["CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
        return LocalCli(argv, env)
    return None


async def spawn(cli, arguments, cwd):
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    env = {key: value for key, value in cli.env.items() if key not in WORKBUDDY_BROKER_ENV}
    exec_argv = _wrap_windows_argv((*cli.argv, *arguments))
    return await asyncio.create_subprocess_exec(
        *exec_argv, cwd=cwd, env=env, limit=1024 * 1024,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        **flags,
    )


async def stop_process(process):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    # 与 wait() 单独使用相比，communicate 可排空已到达的消息。
    await process.communicate()


class CatalogRpc:
    def __init__(self, process, acp=False):
        self.process = process
        self.envelope = {"jsonrpc": "2.0"} if acp else {}
        self.request_id = 0

    async def send(self, payload):
        message = json.dumps({**self.envelope, **payload}) + "\n"
        self.process.stdin.write(message.encode())
        await self.process.stdin.drain()

    async def ask(self, method, params, on_update=None):
        self.request_id += 1
        await self.send({"id": self.request_id, "method": method, "params": params})
        while line := await self.process.stdout.readline():
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if not isinstance(reply, dict):
                continue
            if "method" in reply:
                if "id" in reply:
                    await self.send({"id": reply["id"], "error": {"code": -32601, "message": "Unsupported"}})
                elif on_update and reply["method"] == "session/update":
                    on_update(reply.get("params", {}))
            elif reply.get("id") == self.request_id:
                if "error" in reply:
                    error = reply["error"]
                    if self.envelope and method == "session/prompt" and isinstance(error, dict):
                        missing = f"Session not found: {params['sessionId']}"
                        data = error.get("data")
                        if error.get("message") == missing or (
                            isinstance(data, dict) and data.get("details") == missing
                        ):
                            raise WorkBuddySessionMissing("WorkBuddy 临时会话已失效，请重试。")
                    raise EngineError("本机 CLI 请求失败，请检查登录状态、模型权限和 CLI 兼容性。")
                return reply["result"]
        raise EngineError("本机 CLI 提前退出，请检查引擎状态后重试。")


def choices(candidates):
    return [value for value in candidates if isinstance(value, str) and MODEL_ID.fullmatch(value)]


def catalog_model(model_id, label, efforts, preferred=False):
    if not choices([model_id]):
        return None
    label = label if isinstance(label, str) and label.strip() else model_id
    return {"id": model_id, "label": label[:120], "efforts": list(dict.fromkeys(choices(efforts))),
            "preferred": bool(preferred)}


async def codex_catalog(rpc, _cwd):
    await rpc.ask("initialize", {"clientInfo": APP_INFO})
    await rpc.send({"method": "initialized"})
    if not (await rpc.ask("account/read", {"refreshToken": False})).get("account"):
        return {"logged_in": False, "models": [], "detail": "请在终端运行 codex login 后刷新。"}
    models = []
    cursor = None
    for _ in range(8):
        page = await rpc.ask("model/list", {"limit": 50, "includeHidden": False, "cursor": cursor})
        for entry in page.get("data", []):
            if not entry.get("hidden"):
                models.append(catalog_model(
                    entry.get("model"), entry.get("displayName"),
                    [option.get("reasoningEffort") for option in entry.get("supportedReasoningEfforts", [])],
                    entry.get("isDefault"),
                ))
        cursor = page.get("nextCursor")
        if not cursor:
            break
    return {"logged_in": True, "models": [model for model in models if model]}


def workbuddy_session_models(session):
    model_data = session.get("models", {})
    setting = next((item for item in session.get("configOptions", []) if item.get("id") == "thought_level"), {})
    efforts = [option.get("value") for option in setting.get("options", [])]
    models = [
        catalog_model(model.get("modelId"), model.get("name"),
                      efforts if model.get("_meta", {}).get("supportsReasoning") else [],
                      model.get("modelId") == model_data.get("currentModelId"))
        for model in model_data.get("availableModels", [])
    ]
    available = [model for model in models if model]
    return {"logged_in": True if available else None, "models": available}


async def workbuddy_catalog(rpc, cwd):
    await rpc.ask("initialize", {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": APP_INFO})
    session = await rpc.ask("session/new", {"cwd": cwd, "mcpServers": []})
    return workbuddy_session_models(session)


WORKBUDDY_BROKER_ENV = ("SUBTEXT_WORKBUDDY_SOCKET", "SUBTEXT_WORKBUDDY_SESSION_TOKEN")


async def _open_workbuddy_broker_connection(socket_path):
    if isinstance(socket_path, str) and socket_path.startswith("tcp://"):
        parsed = urllib.parse.urlsplit(socket_path)
        if parsed.hostname != "127.0.0.1" or not parsed.port:
            raise EngineError("WorkBuddy 本地代理地址无效（仅允许 127.0.0.1 回环连接）。")
        return await asyncio.open_connection("127.0.0.1", parsed.port, limit=1024 * 1024)
    return await asyncio.open_unix_connection(socket_path, limit=1024 * 1024)


async def workbuddy_broker_request(command, *, on_chunk=None, on_usage=None, **payload):
    socket_path, token = (os.environ.get(name) for name in WORKBUDDY_BROKER_ENV)
    if not socket_path or not token:
        raise EngineError("请先在「AI 引擎」登录 WorkBuddy。")
    writer = None
    try:
        reader, writer = await asyncio.wait_for(_open_workbuddy_broker_connection(socket_path), 3)
        req_body = {"token": token, "command": command, **payload}
        if on_chunk is not None:
            req_body["stream"] = True
        if on_usage is not None:
            req_body["stream_usage"] = True
        writer.write((json.dumps(req_body) + "\n").encode())
        await asyncio.wait_for(writer.drain(), 5)
        timeout = payload["timeout"] + 100 if command == "prompt" else 40
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise asyncio.TimeoutError()
            line = await asyncio.wait_for(reader.readline(), remaining)
            if not line:
                raise EngineError("WorkBuddy 会话提前断开，请在「AI 引擎」检查登录状态。")
            reply = json.loads(line)
            status = reply.get("status")
            if status == "chunk":
                if on_chunk is not None:
                    piece = reply.get("text")
                    if isinstance(piece, str) and piece:
                        on_chunk(piece)
                continue
            if status == "usage":
                if on_usage is not None:
                    tokens = normalize_token_usage(reply.get("usage"))
                    if tokens is not None:
                        on_usage(tokens)
                continue
            if status != "success":
                raise EngineError(reply["error"])
            return reply["data"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, asyncio.TimeoutError) as error:
        raise EngineError("WorkBuddy 会话未完成请求，请在「AI 引擎」检查登录状态。") from error
    finally:
        if writer is not None:
            writer.close()


async def workbuddy_lite_json(
    model, effort, instructions, payload, schema, timeout, max_response,
    *, session_box=None, priority="normal", on_chunk=None, on_usage=None,
):
    req_kwargs = dict(
        model=model, effort=effort, instructions=instructions,
        payload=payload, schema=schema, timeout=timeout, max_response=max_response, priority=priority,
    )
    if isinstance(session_box, dict) and session_box.get("session_id"):
        req_kwargs["session_id"] = session_box["session_id"]
    result = await workbuddy_broker_request("prompt", on_chunk=on_chunk, on_usage=on_usage, **req_kwargs)
    if isinstance(session_box, dict) and result.get("session_id"):
        session_box["session_id"] = result["session_id"]
    content = str(result.get("content") or "").strip()
    parsed = parse_resilient_json(content)
    usage = result.get("usage")
    if on_usage is not None:
        on_usage(usage)
    if parsed is None:
        # WorkBuddy ACP 不强制原生 JSON Schema 解码，轻量模型在长会话偶发输出纯文本或残缺 JSON：
        # 自动切新无状态会话重试 1 次并追加严格 JSON 格式纠偏提示，避免单步抖动中断整轮研究。
        retry_instructions = (
            "【严格格式要求】请只输出一个完整合法的 JSON 对象（以 { 开头、以 } 结尾），"
            "严禁输出任何前置解释、思考散文、Markdown 标题或代码块标记，字符串内换行与引号必须正确转义。\n\n"
            f"{instructions}"
        )
        retry_kwargs = dict(
            model=model, effort=effort, instructions=retry_instructions,
            payload=payload, schema=schema, timeout=timeout, max_response=max_response, priority=priority,
        )
        first_usage = usage

        def retry_usage(tokens):
            if on_usage is not None:
                on_usage(add_token_usage(first_usage, tokens))

        retry_result = await workbuddy_broker_request(
            "prompt", on_chunk=on_chunk, on_usage=retry_usage, **retry_kwargs,
        )
        if isinstance(session_box, dict) and retry_result.get("session_id"):
            session_box["session_id"] = retry_result["session_id"]
        usage = add_token_usage(first_usage, retry_result.get("usage"))
        if on_usage is not None:
            on_usage(usage)
        retry_content = str(retry_result.get("content") or "").strip()
        parsed = parse_resilient_json(retry_content)
        if parsed is None:
            raise EngineError("WorkBuddy 未返回有效的结构化 JSON，请重试或切换更强模型。")
    return parsed, usage


async def probe(provider, codex_path=None):  # 指定路径时探测暂选安装的模型目录。
    status = {"installed": False, "logged_in": None, "models": []}
    try:
        if provider == "codex":  # 安装选择仅适用于 Codex。
            paths = await asyncio.to_thread(codex_installations)  # 刷新时重新发现本机安装。
            labels = {}  # 显式覆盖的入口沿用原有探测方式。
            if not os.environ.get("SUBTEXT_CODEX_BIN"):  # 自动发现时校验版本。
                versions = await asyncio.gather(*(asyncio.to_thread(_codex_version, path) for path in paths))  # 并行确认多个候选。
                labels = {path: version for path, version in zip(paths, versions) if version}  # 返回版本和路径。
                paths = list(labels)  # 排除失效的入口。
            if codex_path is not None and codex_path not in paths:  # 校验界面提交的路径。
                raise EngineError("所选 Codex CLI 已不可用，请刷新模型目录后重新选择。")  # 避免启动发现列表以外的程序。
            preferred = codex_path or _saved_codex_path()  # 暂选优先，其次是已保存的安装。
            binary = preferred if preferred in paths else next(iter(paths), None)  # 只有一份时自动使用。
            status.update(codex_installations=paths, codex_path=binary, codex_versions=labels)  # 标明模型目录来自哪一份安装。
            cli = LocalCli((binary,), os.environ.copy()) if binary else None  # 复用现有 Codex 探测流程。
        else:  # WorkBuddy 保持原探测入口。
            cli = find_workbuddy()  # 沿用桌面版登录流程。
        if cli is None:
            return {**status, "detail": "未找到本机 CLI，请先安装或配置 CLI 路径。"}
        status["installed"] = True
        with TemporaryDirectory(prefix="subtext-engine-") as cwd:
            is_workbuddy = provider == "workbuddy"
            if is_workbuddy and workbuddy_lite(cli):
                status.update({"login_state": "required", "logged_in": False,
                               "detail": "请登录 WorkBuddy 后刷新模型目录。"})
                if os.environ.get(WORKBUDDY_BROKER_ENV[0]):
                    status.update(await workbuddy_broker_request("catalog"))
                return status
            args = ("--acp", *NO_TOOLS) if is_workbuddy else (
                "app-server", "--listen", "stdio://", "-c", "analytics.enabled=false",
            )
            process = await spawn(cli, args, cwd)
            try:
                catalog = workbuddy_catalog if is_workbuddy else codex_catalog
                status.update(await asyncio.wait_for(catalog(CatalogRpc(process, acp=is_workbuddy), cwd), timeout=15))
            finally:
                await stop_process(process)
    except TimeoutError:
        status["detail"] = "读取模型目录超时，请检查 CLI 状态后刷新。"
    except EngineError as error:
        status["detail"] = str(error)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        status["detail"] = "本机 CLI 无法读取模型目录，请检查版本、登录状态和网络。"
    return status


def main():
    try:
        request = json.load(sys.stdin)
        command = request["command"]
        if command in {
            "preferences", "usage_summary", "document_usage_summary",
            "read_compat", "save_compat",
            "read_fact_search", "save_fact_search", "test_fact_search",
            "workbuddy_login", "workbuddy_logout",
        }:
            provider = None
        else:
            provider = request["provider"]
            if provider not in PROVIDERS:
                raise EngineError("不支持的 AI 引擎。")
        if command in {"workbuddy_login", "workbuddy_logout"}:
            result = asyncio.run(workbuddy_broker_request(command.removeprefix("workbuddy_")))
        elif command == "probe" and provider != "openai_compat":
            result = asyncio.run(probe(provider, request.get("codex_path")))  # 查询当前暂选安装的模型。
        else:
            db_path = Path(sys.argv[1])
            db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with closing(sqlite3.connect(db_path, timeout=30)) as db:
                if command == "probe" and provider == "openai_compat":
                    result = probe_openai_compat(db)
                elif command == "save":
                    result = save_preferences(db, provider, request.get("model"), request.get("effort"), request.get("codex_path"))  # 保存模型与所选路径。
                elif command == "preferences":
                    result = read_preferences(db)
                elif command == "usage_summary":
                    result = usage_summary(db)
                elif command == "document_usage_summary":
                    result = document_usage_summary(db, request["document_id"])
                elif command == "read_compat":
                    result = read_compat_config(db)
                elif command == "save_compat":
                    result = save_compat_config(
                        db,
                        request.get("base_url", ""),
                        request.get("label", ""),
                        api_key=request.get("api_key"),
                        clear_key=bool(request.get("clear_key", False)),
                    )
                elif command == "read_fact_search":
                    result = read_fact_search_config(db)
                elif command == "save_fact_search":
                    result = save_fact_search_config(
                        db,
                        request.get("provider", "builtin_humanities"),
                        request.get("base_url", ""),
                        api_key=request.get("api_key"),
                        clear_key=bool(request.get("clear_key", False)),
                    )
                elif command == "test_fact_search":
                    cfg = read_fact_search_config(db)
                    target_prov = request.get("provider") or cfg["provider"]
                    target_url = request.get("base_url") if request.get("base_url") is not None else cfg["base_url"]
                    from historical_search import test_fact_search_provider
                    result = test_fact_search_provider(target_prov, base_url=target_url, api_key=load_fact_search_key())
                else:
                    raise EngineError("不支持的设置操作。")
        reply = {"status": "success", "data": result}
    except EngineError as error:
        reply = {"status": "failure", "error": str(error)}
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError):
        reply = {"status": "failure", "error": "无法读写 AI 引擎设置。"}
    print(json.dumps(reply, ensure_ascii=True))
