"""Independent SQLite index for the Windows speech jobs."""
import sqlite3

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
    # 模型下载队列：catalog_key 唯一，重复请求复用同一行；状态 queued/downloading/
    # validating/done/error。字节数只由工作机回报，服务端不估算。
    """CREATE TABLE IF NOT EXISTS tts_downloads(
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        catalog_key TEXT NOT NULL UNIQUE,
        label TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        downloaded_bytes INTEGER NOT NULL DEFAULT 0,
        total_bytes INTEGER,
        error TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        action_id TEXT,
        worker_boot TEXT,
        lease_until INTEGER,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        done_at INTEGER)""",
    "CREATE INDEX IF NOT EXISTS idx_tts_downloads_status ON tts_downloads(status, created_at)",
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
    # 目标流水线：一个 Run 属于一个任务，步骤串行执行；步骤作业仍落在 tts_jobs/tts_actions。
    """CREATE TABLE IF NOT EXISTS tts_runs(
        id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tts_tasks(id) ON DELETE CASCADE,
        target TEXT NOT NULL,
        preset TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        gate_enabled INTEGER NOT NULL DEFAULT 1,
        input_ids TEXT NOT NULL DEFAULT '[]',
        params_json TEXT NOT NULL DEFAULT '{}',
        error TEXT,
        version INTEGER NOT NULL DEFAULT 0,
        snapshot_ack INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_tts_runs_task ON tts_runs(task_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tts_runs_status ON tts_runs(status, created_at)",
    """CREATE TABLE IF NOT EXISTS tts_steps(
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES tts_runs(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        position INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        params_json TEXT NOT NULL DEFAULT '{}',
        input_ids TEXT NOT NULL DEFAULT '[]',
        output_ids TEXT NOT NULL DEFAULT '[]',
        job_id TEXT,
        error TEXT,
        decision TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_tts_steps_run ON tts_steps(run_id, position)",
    "CREATE INDEX IF NOT EXISTS idx_tts_steps_job ON tts_steps(job_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_tts_steps_position ON tts_steps(run_id, position)",
)


def _ensure_column(conn, table: str, column: str, ddl: str) -> None:
    """SQLite 没有 ADD COLUMN IF NOT EXISTS；老库升级时补列，新库保持原样。"""
    columns = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
    if column in columns:
        return
    try:
        conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {ddl}")
    except sqlite3.OperationalError:
        # 浏览器与工作机的两个引擎可能同时启动；另一个进程刚补过这一列时忽略。
        now = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
        if column not in now:
            raise


def make_tts_engine(settings) -> Engine:
    engine = make_engine(settings.tts_dir / "tts.sqlite3")
    with engine.begin() as conn:
        for statement in _SCHEMA:
            conn.exec_driver_sql(statement)
        # 任务归档：只影响列表展示，不删除任务、文件或历史作业。
        _ensure_column(conn, "tts_tasks", "archived", "archived INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "tts_files", "duration_seconds", "duration_seconds REAL")
        _ensure_column(conn, "tts_jobs", "disk_bytes", "disk_bytes INTEGER")
        # 训练并翻唱可以在不同位置使用同一种处理步骤。
        conn.exec_driver_sql("DROP INDEX IF EXISTS uq_tts_steps_kind")
        # Run 快照：version 在每次状态变化时递增，snapshot_ack 记下工作机已落盘的版本。
        _ensure_column(conn, "tts_runs", "version", "version INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "tts_runs", "snapshot_ack", "snapshot_ack INTEGER NOT NULL DEFAULT 0")
    return engine
