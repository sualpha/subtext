"""SQLite schema shared by the local Router and workspace backup."""
ROUTER_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id TEXT PRIMARY KEY, kind TEXT NOT NULL, parent_id TEXT REFERENCES agent_tasks(task_id),
    document_id TEXT, snapshot_hash TEXT, label TEXT NOT NULL, state TEXT NOT NULL,
    exit_reason TEXT, progress_json TEXT, idempotency_key TEXT UNIQUE,
    resumable INTEGER NOT NULL DEFAULT 0, resume_payload TEXT, send_grant_json TEXT,
    usage_calls INTEGER NOT NULL DEFAULT 0, usage_tokens INTEGER,
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, updated_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_state ON agent_tasks(state, updated_at);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_parent_state ON agent_tasks(parent_id, state);
CREATE TABLE IF NOT EXISTS agent_task_units (
    task_id TEXT NOT NULL REFERENCES agent_tasks(task_id) ON DELETE CASCADE,
    unit_key TEXT NOT NULL, snapshot_hash TEXT NOT NULL, digest TEXT NOT NULL,
    payload_json TEXT, done_at TEXT NOT NULL, PRIMARY KEY(task_id, unit_key)
);
CREATE TABLE IF NOT EXISTS agent_suggestions (
    suggestion_id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, document_id TEXT, snapshot_hash TEXT,
    title TEXT NOT NULL, detail TEXT NOT NULL, action_kind TEXT NOT NULL, action_args TEXT NOT NULL,
    needs_model INTEGER NOT NULL, state TEXT NOT NULL, dedupe_key TEXT UNIQUE,
    created_at TEXT NOT NULL, resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS agent_suggestion_preferences (
    rule_id TEXT NOT NULL, document_id TEXT NOT NULL, PRIMARY KEY(rule_id, document_id)
);
"""
