"""Independent SQLite index for the Windows speech jobs."""
from sqlalchemy.engine import Engine

from .db import make_engine


_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS tts_tasks(
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        error TEXT,
        delete_requested INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_tts_tasks_updated ON tts_tasks(updated_at)",
    """CREATE TABLE IF NOT EXISTS tts_files(
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tts_tasks(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        path TEXT,
        size INTEGER NOT NULL DEFAULT 0,
        sha256 TEXT,
        ready INTEGER NOT NULL DEFAULT 0,
        kind TEXT NOT NULL,
        job_id TEXT,
        staged INTEGER NOT NULL DEFAULT 0,
        staged_at INTEGER,
        delete_requested INTEGER NOT NULL DEFAULT 0,
        transfer_error TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_tts_files_task ON tts_files(task_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tts_files_job ON tts_files(job_id)",
    """CREATE TABLE IF NOT EXISTS tts_jobs(
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tts_tasks(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        progress INTEGER,
        phase TEXT,
        created_at INTEGER NOT NULL,
        started_at INTEGER,
        ended_at INTEGER,
        error TEXT,
        params_json TEXT NOT NULL DEFAULT '{}',
        input_ids TEXT NOT NULL DEFAULT '[]',
        log TEXT NOT NULL DEFAULT '',
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        transfer_error TEXT,
        register_name TEXT,
        registered_at INTEGER,
        register_error TEXT,
        updated_at INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_tts_jobs_task ON tts_jobs(task_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tts_jobs_status ON tts_jobs(status, created_at)",
    """CREATE TABLE IF NOT EXISTS tts_actions(
        id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        task_id TEXT,
        file_id TEXT,
        job_id TEXT,
        name TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        boot_id TEXT,
        lease_until INTEGER,
        attempts INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        done_at INTEGER)""",
    "CREATE INDEX IF NOT EXISTS idx_tts_actions_queue ON tts_actions(status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tts_actions_boot ON tts_actions(boot_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_tts_actions_job ON tts_actions(job_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_tts_actions_file ON tts_actions(file_id, status)",
    # 同一类型+同一对象只允许一个待领取动作（restore/register/delete 去重）
    """CREATE UNIQUE INDEX IF NOT EXISTS uq_tts_actions_pending
        ON tts_actions(type, IFNULL(task_id,''), IFNULL(file_id,''), IFNULL(job_id,''))
        WHERE status='pending'""",
    """CREATE TABLE IF NOT EXISTS tts_workers(
        boot_id TEXT PRIMARY KEY,
        gpu_json TEXT,
        capabilities_json TEXT,
        last_seen_at INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL)""",
)


def make_tts_engine(settings) -> Engine:
    engine = make_engine(settings.tts_dir / "tts.sqlite3")
    with engine.begin() as conn:
        for statement in _SCHEMA:
            conn.exec_driver_sql(statement)
    return engine
