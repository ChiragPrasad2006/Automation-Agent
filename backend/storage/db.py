"""Async SQLite connection management and schema migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import aiosqlite

SCHEMA_VERSION = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS video_reviews (
    digest TEXT PRIMARY KEY,
    episode_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'WAITING_APPROVAL',
    message_id TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL DEFAULT '',
    profile_id  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skill_activations (
    id           TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL DEFAULT '',
    run_id       TEXT NOT NULL DEFAULT '',
    skill_name   TEXT NOT NULL,
    scope        TEXT NOT NULL DEFAULT 'global',
    reason       TEXT NOT NULL DEFAULT '',
    activated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_skill_activations_session
    ON skill_activations(session_id, activated_at);

CREATE TABLE IF NOT EXISTS messages (
    id            TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    run_id        TEXT NOT NULL DEFAULT '',
    seq           INTEGER NOT NULL,
    role          TEXT NOT NULL,
    content       TEXT NOT NULL DEFAULT '',
    name          TEXT NOT NULL DEFAULT '',
    tool_call_id  TEXT NOT NULL DEFAULT '',
    tool_calls    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);

CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    profile_id  TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(session_id, created_at);

CREATE TABLE IF NOT EXISTS agent_states (
    run_id      TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    status      TEXT NOT NULL,
    state_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_logs (
    id           TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL DEFAULT '',
    session_id   TEXT NOT NULL DEFAULT '',
    tool_name    TEXT NOT NULL,
    arguments    TEXT NOT NULL DEFAULT '{}',
    result       TEXT NOT NULL DEFAULT 'null',
    status       TEXT NOT NULL DEFAULT 'ok',
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tool_logs_run ON tool_logs(run_id);

CREATE TABLE IF NOT EXISTS projects (
    id                TEXT PRIMARY KEY,
    name              TEXT NOT NULL DEFAULT '',
    root              TEXT NOT NULL,
    summary_json      TEXT NOT NULL DEFAULT '{}',
    settings_json     TEXT NOT NULL DEFAULT '{}',
    permissions_json  TEXT NOT NULL DEFAULT '{}',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_root ON projects(root);

CREATE TABLE IF NOT EXISTS checkpoints (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL DEFAULT '',
    run_id      TEXT NOT NULL DEFAULT '',
    label       TEXT NOT NULL DEFAULT '',
    commit_sha  TEXT NOT NULL DEFAULT '',
    files_json  TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_checkpoints_project ON checkpoints(project_id, created_at);

CREATE TABLE IF NOT EXISTS mcp_servers (
    id           TEXT PRIMARY KEY,
    server_id    TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL DEFAULT '',
    transport    TEXT NOT NULL DEFAULT 'stdio',
    command      TEXT NOT NULL DEFAULT '',
    args_json    TEXT NOT NULL DEFAULT '[]',
    url          TEXT NOT NULL DEFAULT '',
    env_refs_json TEXT NOT NULL DEFAULT '[]',
    headers_env_refs_json TEXT NOT NULL DEFAULT '[]',
    enabled      INTEGER NOT NULL DEFAULT 0,
    default_tier INTEGER NOT NULL DEFAULT 2,
    project_ids_json TEXT NOT NULL DEFAULT '[]',
    tool_overrides_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mcp_servers_enabled ON mcp_servers(enabled);

-- Phase 6 — the persistent automation subsystem.
CREATE TABLE IF NOT EXISTS automation_jobs (
    id                TEXT PRIMARY KEY,
    name              TEXT NOT NULL DEFAULT '',
    project_id        TEXT NOT NULL DEFAULT '',
    prompt            TEXT NOT NULL DEFAULT '',
    profile_id        TEXT NOT NULL DEFAULT '',
    trigger_type      TEXT NOT NULL DEFAULT 'manual',
    trigger_config_json TEXT NOT NULL DEFAULT '{}',
    status            TEXT NOT NULL DEFAULT 'active',
    permissions_json  TEXT NOT NULL DEFAULT '{}',
    timeout_minutes   INTEGER NOT NULL DEFAULT 30,
    max_retries       INTEGER NOT NULL DEFAULT 0,
    last_run_at       TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automation_jobs_status ON automation_jobs(status);

CREATE TABLE IF NOT EXISTS automation_runs (
    id                TEXT PRIMARY KEY,
    job_id            TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'queued',
    session_id        TEXT NOT NULL DEFAULT '',
    project_id        TEXT NOT NULL DEFAULT '',
    profile_id        TEXT NOT NULL DEFAULT '',
    attempt           INTEGER NOT NULL DEFAULT 0,
    error             TEXT NOT NULL DEFAULT '',
    summary           TEXT NOT NULL DEFAULT '',
    artifact_path     TEXT NOT NULL DEFAULT '',
    worktree_path     TEXT NOT NULL DEFAULT '',
    worktree_branch   TEXT NOT NULL DEFAULT '',
    started_at        TEXT NOT NULL DEFAULT '',
    finished_at       TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_automation_runs_job ON automation_runs(job_id, created_at);

CREATE TABLE IF NOT EXISTS notifications (
    id                TEXT PRIMARY KEY,
    job_id            TEXT NOT NULL DEFAULT '',
    run_id            TEXT NOT NULL DEFAULT '',
    kind              TEXT NOT NULL DEFAULT 'info',
    severity          TEXT NOT NULL DEFAULT 'info',
    title             TEXT NOT NULL DEFAULT '',
    message           TEXT NOT NULL DEFAULT '',
    acknowledged      INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notifications_ack ON notifications(acknowledged, created_at);

-- Phase 7 — the durable project memory.  Only the facts with
-- status = 'approved' are injected into the pinned context section.
CREATE TABLE IF NOT EXISTS project_memory (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL DEFAULT '',
    category    TEXT NOT NULL DEFAULT 'architecture',
    title       TEXT NOT NULL DEFAULT '',
    content     TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'proposed',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_project_memory_project
    ON project_memory(project_id, category, id);

-- Phase 7 — the per-run telemetry rows.
CREATE TABLE IF NOT EXISTS telemetry_runs (
    id               TEXT PRIMARY KEY,
    run_id           TEXT NOT NULL DEFAULT '',
    profile_id       TEXT NOT NULL DEFAULT '',
    provider         TEXT NOT NULL DEFAULT '',
    workflow_mode    TEXT NOT NULL DEFAULT 'single',
    ttft_ms          INTEGER NOT NULL DEFAULT 0,
    tokens_per_sec   REAL NOT NULL DEFAULT 0,
    prompt_tokens    INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    tool_calls       INTEGER NOT NULL DEFAULT 0,
    peak_vram_mb     INTEGER NOT NULL DEFAULT 0,
    status           TEXT NOT NULL DEFAULT 'completed',
    created_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_telemetry_runs_profile
    ON telemetry_runs(profile_id, created_at);

-- Phase 7 — the specialist profiles (LangGraph multi-agent delegation).
CREATE TABLE IF NOT EXISTS agent_profiles (
    id                 TEXT PRIMARY KEY,
    label              TEXT NOT NULL DEFAULT '',
    profile_id         TEXT NOT NULL DEFAULT '',
    allowed_packs_json TEXT NOT NULL DEFAULT '[]',
    system_role_prompt TEXT NOT NULL DEFAULT '',
    enabled            INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);
"""


async def init_db(db_path: Path | str) -> None:
    """Create the database file, apply the schema and record the schema version."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(path) as conn:
        await conn.execute("PRAGMA foreign_keys = ON")
        await conn.executescript(SCHEMA)
        await _migrate_sessions(conn)
        await _migrate_phase3(conn)
        await _migrate_phase7(conn)
        await _migrate_automation(conn)
        await conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        await conn.commit()


async def _migrate_sessions(conn: aiosqlite.Connection) -> None:
    """Idempotently add the Phase 2 ``project_id`` column to ``sessions``."""
    cursor = await conn.execute("PRAGMA table_info(sessions)")
    columns = {row[1] for row in await cursor.fetchall()}
    if "project_id" not in columns:
        await conn.execute(
            "ALTER TABLE sessions ADD COLUMN project_id TEXT NOT NULL DEFAULT ''"
        )


async def _migrate_phase3(conn: aiosqlite.Connection) -> None:
    """Idempotently add the Phase 3 session columns.

    ``enabled_packs`` and ``loaded_skills`` hold the session-sticky discovery
    state; ``dynamic_discovery_enabled`` is the fallback switch that exposes
    every tool instead of only the enabled packs.
    """
    cursor = await conn.execute("PRAGMA table_info(sessions)")
    columns = {row[1] for row in await cursor.fetchall()}
    additions = (
        ("enabled_packs_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("loaded_skills_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("dynamic_discovery_enabled", "INTEGER NOT NULL DEFAULT 1"),
    )
    for column, definition in additions:
        if column not in columns:
            await conn.execute(f"ALTER TABLE sessions ADD COLUMN {column} {definition}")



async def _migrate_phase7(conn: aiosqlite.Connection) -> None:
    """Idempotently add the Phase 7 session column.

    ``compacted_summary`` holds the extractive (or model-written) summary of
    the older turns of a session.  It is written by the compaction endpoint
    and injected into the context in place of the compacted turns.
    """
    cursor = await conn.execute("PRAGMA table_info(sessions)")
    columns = {row[1] for row in await cursor.fetchall()}
    if "compacted_summary" not in columns:
        await conn.execute(
            "ALTER TABLE sessions ADD COLUMN compacted_summary TEXT NOT NULL DEFAULT ''"
        )


async def _migrate_automation(conn: aiosqlite.Connection) -> None:
    """Schema v7 adds opt-in watchdogs, memory grants and scheduled harness jobs."""
    cursor = await conn.execute("PRAGMA table_info(automation_jobs)")
    columns = {row[1] for row in await cursor.fetchall()}
    additions = (
        ("no_agent", "INTEGER NOT NULL DEFAULT 0"),
        ("no_agent_gate_script", "TEXT NOT NULL DEFAULT ''"),
        ("gate_sha256", "TEXT NOT NULL DEFAULT ''"),
        ("allow_memory", "INTEGER NOT NULL DEFAULT 0"),
        ("expected_interval_minutes", "REAL NOT NULL DEFAULT 0"),
        ("last_heartbeat_at", "TEXT NOT NULL DEFAULT ''"),
        ("harness_task_id", "TEXT NOT NULL DEFAULT ''"),
    )
    for column, definition in additions:
        if column not in columns:
            await conn.execute(f"ALTER TABLE automation_jobs ADD COLUMN {column} {definition}")


def current_schema_version(db_path: Path | str) -> int:
    """Read the schema version from an existing database (0 when absent)."""
    path = Path(db_path)
    if not path.exists():
        return 0
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
