"""Schema for the streamed Agent. Legacy conversations and phone actions share their original IDs."""
SCHEMA = [
    "ALTER TABLE agent_conversations ADD COLUMN mode TEXT NOT NULL DEFAULT 'confirm_each'",
    "ALTER TABLE agent_conversations ADD COLUMN allowed_groups TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE agent_conversations ADD COLUMN summary TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE agent_messages ADD COLUMN run_id TEXT",
    "ALTER TABLE agent_messages ADD COLUMN blocks TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE agent_messages ADD COLUMN tainted INTEGER NOT NULL DEFAULT 0",
    """CREATE TABLE agent_runs(
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES agent_conversations(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, status TEXT NOT NULL,
        step INTEGER NOT NULL DEFAULT 0, invalid INTEGER NOT NULL DEFAULT 0, tokens INTEGER NOT NULL DEFAULT 0,
        server_charged INTEGER NOT NULL DEFAULT 0, remaining_ms INTEGER NOT NULL DEFAULT 120000,
        active_since INTEGER NOT NULL, queue TEXT NOT NULL DEFAULT '[]', stop_reason TEXT, started_at INTEGER NOT NULL, finished_at INTEGER
    )""",
    """CREATE UNIQUE INDEX agent_one_active_run ON agent_runs(user_id)
        WHERE status IN ('running','awaiting_confirmation')""",
    """CREATE TABLE agent_confirmations(
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        session_id TEXT NOT NULL REFERENCES agent_conversations(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, tool TEXT NOT NULL, call_id TEXT NOT NULL,
        args_json TEXT NOT NULL, args_hash TEXT NOT NULL, risk TEXT NOT NULL, reasons TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending', expires_at INTEGER NOT NULL, decided_at INTEGER, deny_reason TEXT,
        targets TEXT NOT NULL DEFAULT '{}'
    )""",
    "CREATE INDEX agent_confirmations_session ON agent_confirmations(session_id,status)",
    """CREATE TABLE agent_tool_calls(
        id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        user_id TEXT NOT NULL, step INTEGER NOT NULL, call_id TEXT NOT NULL, tool TEXT NOT NULL,
        args_summary TEXT NOT NULL, risk TEXT NOT NULL, decision TEXT NOT NULL, confirmed_by TEXT,
        status TEXT NOT NULL, duration_ms INTEGER NOT NULL, error_code TEXT, created_at INTEGER NOT NULL
    )""",
    """CREATE TABLE agent_model_calls(
        id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
        model TEXT NOT NULL, in_tokens INTEGER NOT NULL, out_tokens INTEGER NOT NULL,
        latency_ms INTEGER NOT NULL, finish_reason TEXT, ok INTEGER NOT NULL, created_at INTEGER NOT NULL
    )""",
    """CREATE TABLE agent_usage_models(
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, model TEXT NOT NULL,
        calls INTEGER NOT NULL, in_tokens INTEGER NOT NULL, out_tokens INTEGER NOT NULL,
        PRIMARY KEY(user_id,day,model)
    )""",
]
