"""Persistence for sessions, messages, runs, agent state and tool logs."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Mapping

import aiosqlite

from backend.core.state import AgentState, ChatMessage, RunStatus, new_id, utc_now


class Repository:
    """All SQLite reads/writes for Phase 1."""

    def __init__(self, db_path: str) -> None:
        self.db_path = str(db_path)

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[aiosqlite.Connection]:
        # `async with` on the raw connection awaits it exactly once; awaiting it
        # separately and then entering the context starts the worker thread twice.
        async with aiosqlite.connect(self.db_path, timeout=10.0) as conn:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA foreign_keys = ON")
            yield conn

    async def video_review(self, digest: str, *, episode_id: str = ""):
        async with self._session() as conn:
            if episode_id:
                await conn.execute(
                    "INSERT OR IGNORE INTO video_reviews(digest,episode_id) VALUES (?,?)",
                    (digest, episode_id),
                )
                await conn.commit()
            async with conn.execute("SELECT * FROM video_reviews WHERE digest=?", (digest,)) as cur:
                return await cur.fetchone()

    async def mark_video_sent(self, digest: str, message_id: str):
        async with self._session() as conn:
            await conn.execute("UPDATE video_reviews SET message_id=? WHERE digest=? AND message_id=''",
                               (message_id, digest))
            await conn.commit()

    async def pending_video_reviews(self):
        async with self._session() as conn:
            async with conn.execute(
                "SELECT * FROM video_reviews WHERE status='WAITING_APPROVAL' AND message_id<>''"
            ) as cur:
                return await cur.fetchall()

    async def decide_video(self, digest: str, message_id: str, approved: bool) -> bool:
        async with self._session() as conn:
            result = await conn.execute(
                "UPDATE video_reviews SET status=?, decided_at=? "
                "WHERE digest=? AND message_id=? AND message_id<>'' AND status='WAITING_APPROVAL'",
                ("APPROVED" if approved else "REJECTED", utc_now(), digest, message_id),
            )
            await conn.commit()
            return result.rowcount == 1

    # ------------------------------------------------------------------ sessions
    async def create_session(
        self,
        title: str = "",
        profile_id: str = "",
        project_id: str = "",
        *,
        enabled_packs: list[str] | None = None,
        loaded_skills: list[str] | None = None,
        dynamic_discovery_enabled: bool = True,
    ) -> dict[str, Any]:
        session_id = new_id("sess")
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO sessions (id, title, profile_id, project_id,"
                " enabled_packs_json, loaded_skills_json,"
                " dynamic_discovery_enabled, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    title,
                    profile_id,
                    project_id or "",
                    json.dumps(list(enabled_packs or []), ensure_ascii=False),
                    json.dumps(list(loaded_skills or []), ensure_ascii=False),
                    1 if dynamic_discovery_enabled else 0,
                    now,
                    now,
                ),
            )
            await conn.commit()
        return {
            "id": session_id,
            "title": title,
            "profile_id": profile_id,
            "project_id": project_id or "",
            "enabled_packs": list(enabled_packs or []),
            "loaded_skills": list(loaded_skills or []),
            "dynamic_discovery_enabled": bool(dynamic_discovery_enabled),
            "created_at": now,
            "updated_at": now,
        }

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        async with self._session() as conn:
            cursor = await conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,))
            row = await cursor.fetchone()
        return self._session_row_to_dict(row) if row else None

    async def list_sessions(
        self,
        limit: int = 100,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        async with self._session() as conn:
            if project_id is None:
                cursor = await conn.execute(
                    "SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM sessions WHERE project_id = ?"
                    " ORDER BY updated_at DESC LIMIT ?",
                    (project_id, limit),
                )
            rows = await cursor.fetchall()
        return [self._session_row_to_dict(row) for row in rows]

    @staticmethod
    def _session_row_to_dict(row: Any) -> dict[str, Any]:
        """Decode the JSON columns of a session row."""
        item = dict(row)
        item["enabled_packs"] = json.loads(item.pop("enabled_packs_json", "[]") or "[]")
        item["loaded_skills"] = json.loads(item.pop("loaded_skills_json", "[]") or "[]")
        item["dynamic_discovery_enabled"] = bool(
            item.pop("dynamic_discovery_enabled", 1)
        )
        item["compacted_summary"] = str(item.pop("compacted_summary", "") or "")
        return item

    async def update_session(self, session_id: str, **fields: Any) -> None:
        allowed = {"title", "profile_id", "project_id"}
        updates: dict[str, Any] = {}
        for key, value in fields.items():
            if key in allowed and value is not None:
                updates[key] = value
        if "enabled_packs" in fields and fields["enabled_packs"] is not None:
            updates["enabled_packs_json"] = json.dumps(
                list(fields["enabled_packs"]), ensure_ascii=False
            )
        if "loaded_skills" in fields and fields["loaded_skills"] is not None:
            updates["loaded_skills_json"] = json.dumps(
                list(fields["loaded_skills"]), ensure_ascii=False
            )
        if (
            "dynamic_discovery_enabled" in fields
            and fields["dynamic_discovery_enabled"] is not None
        ):
            updates["dynamic_discovery_enabled"] = (
                1 if fields["dynamic_discovery_enabled"] else 0
            )
        if "compacted_summary" in fields and fields["compacted_summary"] is not None:
            updates["compacted_summary"] = str(fields["compacted_summary"])
        if not updates:
            return
        assignments = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [utc_now(), session_id]
        async with self._session() as conn:
            await conn.execute(
                f"UPDATE sessions SET {assignments}, updated_at = ? WHERE id = ?", values
            )
            await conn.commit()

    async def set_session_packs(self, session_id: str, packs: list[str]) -> None:
        """Persist the session-sticky capability packs."""
        await self.update_session(session_id, enabled_packs=list(packs))

    async def set_session_skills(self, session_id: str, skills: list[str]) -> None:
        """Persist the session-sticky loaded skills."""
        await self.update_session(session_id, loaded_skills=list(skills))

    async def touch_session(self, session_id: str) -> None:
        async with self._session() as conn:
            await conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?", (utc_now(), session_id)
            )
            await conn.commit()

    async def delete_session(self, session_id: str) -> None:
        async with self._session() as conn:
            await conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            await conn.commit()

    # ------------------------------------------------------------------ messages
    async def add_message(
        self,
        session_id: str,
        role: str,
        content: str = "",
        run_id: str = "",
        name: str = "",
        tool_call_id: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        message_id = new_id("msg")
        now = utc_now()
        payload = json.dumps(tool_calls or [], ensure_ascii=False)
        async with self._session() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            cursor = await conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE session_id = ?",
                (session_id,),
            )
            row = await cursor.fetchone()
            seq = int(row[0]) if row else 1
            await conn.execute(
                "INSERT INTO messages (id, session_id, run_id, seq, role, content, name,"
                " tool_call_id, tool_calls, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    session_id,
                    run_id,
                    seq,
                    role,
                    content,
                    name,
                    tool_call_id,
                    payload,
                    now,
                ),
            )
            await conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id)
            )
            await conn.commit()
        return {
            "id": message_id,
            "session_id": session_id,
            "run_id": run_id,
            "seq": seq,
            "role": role,
            "content": content,
            "name": name,
            "tool_call_id": tool_call_id,
            "tool_calls": tool_calls or [],
            "created_at": now,
        }

    async def delete_messages_before(self, session_id: str, seq: int) -> int:
        """Delete the messages of a session up to (and including) ``seq``.

        Used by the Phase 7 session compaction: the compacted turns are
        replaced by the summary stored in ``sessions.compacted_summary``, so
        the old rows are removed to reclaim the context budget.
        """
        async with self._session() as conn:
            cursor = await conn.execute(
                "DELETE FROM messages WHERE session_id = ? AND seq <= ?",
                (str(session_id), int(seq)),
            )
            await conn.commit()
            return max(0, int(cursor.rowcount or 0))

    async def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY seq ASC", (session_id,)
            )
            rows = await cursor.fetchall()
        messages: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["tool_calls"] = json.loads(item.get("tool_calls") or "[]")
            messages.append(item)
        return messages

    async def list_chat_messages(self, session_id: str) -> list[ChatMessage]:
        raw = await self.list_messages(session_id)
        out: list[ChatMessage] = []
        for item in raw:
            out.append(
                ChatMessage(
                    role=item["role"],
                    content=item["content"],
                    name=item.get("name") or None,
                    tool_call_id=item.get("tool_call_id") or None,
                    tool_calls=item.get("tool_calls") or [],
                )
            )
        return out

    # ---------------------------------------------------------------------- runs
    async def create_run(self, run_id: str, session_id: str, profile_id: str) -> None:
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO runs (id, session_id, profile_id, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, session_id, profile_id, RunStatus.RUNNING.value, now, now),
            )
            await conn.commit()

    async def update_run_status(self, run_id: str, status: RunStatus) -> None:
        async with self._session() as conn:
            await conn.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE id = ?",
                (status.value, utc_now(), run_id),
            )
            await conn.commit()

    async def get_run(self, run_id: str) -> dict[str, Any] | None:
        async with self._session() as conn:
            cursor = await conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,))
            row = await cursor.fetchone()
        return dict(row) if row else None

    async def list_runs(self, session_id: str) -> list[dict[str, Any]]:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM runs WHERE session_id = ? ORDER BY created_at ASC", (session_id,)
            )
            rows = await cursor.fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- agent state
    async def save_agent_state(self, state: AgentState) -> None:
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO agent_states (run_id, session_id, status, state_json, updated_at)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(run_id) DO UPDATE SET status = excluded.status,"
                " state_json = excluded.state_json, updated_at = excluded.updated_at",
                (
                    state.run_id,
                    state.session_id,
                    state.status.value,
                    state.model_dump_json(),
                    now,
                ),
            )
            await conn.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE id = ?",
                (state.status.value, now, state.run_id),
            )
            if state.automation is not None and state.status is RunStatus.RUNNING:
                await conn.execute(
                    "UPDATE automation_runs SET status = 'running', finished_at = '', updated_at = ?"
                    " WHERE session_id = ? AND status = 'waiting_approval'",
                    (now, state.session_id),
                )
            await conn.commit()

    async def active_agents(self, status: RunStatus | None = None) -> list[dict[str, Any]]:
        """Include paused sessions after a daemon restart without returning their histories."""
        wanted = [status.value] if status else [RunStatus.RUNNING.value, RunStatus.WAITING_APPROVAL.value]
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT run_id, session_id, status, updated_at, "
                "json_extract(state_json, '$.pending_approval') AS pending "
                "FROM agent_states WHERE status IN (" + ",".join("?" for _ in wanted) + ") "
                "ORDER BY updated_at, run_id",
                wanted,
            )
            rows = await cursor.fetchall()
        return [{**dict(row), "pending": json.loads(row["pending"] or "null")} for row in rows]

    async def load_agent_state(self, run_id: str) -> AgentState | None:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT state_json FROM agent_states WHERE run_id = ?", (run_id,)
            )
            row = await cursor.fetchone()
        if not row:
            return None
        return AgentState.model_validate_json(row[0])

    async def get_agent_state_for_session(self, session_id: str) -> AgentState | None:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT state_json FROM agent_states WHERE session_id = ?"
                " ORDER BY updated_at DESC LIMIT 1",
                (session_id,),
            )
            row = await cursor.fetchone()
        if not row:
            return None
        return AgentState.model_validate_json(row[0])

    # ------------------------------------------------------------------ tool logs
    async def log_tool_call(
        self,
        run_id: str,
        session_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        result: Any = None,
        status: str = "ok",
    ) -> None:
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO tool_logs (id, run_id, session_id, tool_name, arguments, result,"
                " status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    new_id("tool"),
                    run_id,
                    session_id,
                    tool_name,
                    json.dumps(arguments or {}, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False, default=str),
                    status,
                    utc_now(),
                ),
            )
            await conn.commit()

    async def list_tool_logs(self, run_id: str) -> list[dict[str, Any]]:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM tool_logs WHERE run_id = ? ORDER BY created_at ASC", (run_id,)
            )
            rows = await cursor.fetchall()
        logs = []
        for row in rows:
            item = dict(row)
            item["arguments"] = json.loads(item.get("arguments") or "{}")
            item["result"] = json.loads(item.get("result") or "null")
            logs.append(item)
        return logs

    # ------------------------------------------------------------------ projects
    async def create_project(
        self,
        root: str,
        *,
        name: str = "",
        summary: dict[str, Any] | None = None,
        settings: dict[str, Any] | None = None,
        permissions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        project_id = new_id("proj")
        now = utc_now()
        display_name = name or Path(root).name
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO projects (id, name, root, summary_json, settings_json,"
                " permissions_json, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id,
                    display_name,
                    root,
                    json.dumps(summary or {}, ensure_ascii=False, sort_keys=True),
                    json.dumps(settings or {}, ensure_ascii=False, sort_keys=True),
                    json.dumps(permissions or {}, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                ),
            )
            await conn.commit()
        return await self.get_project(project_id) or {}

    async def get_project(self, project_id: str) -> dict[str, Any] | None:
        async with self._session() as conn:
            cursor = await conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,))
            row = await cursor.fetchone()
        if not row:
            return None
        return self._project_row_to_dict(row)

    async def get_project_by_root(self, root: str) -> dict[str, Any] | None:
        async with self._session() as conn:
            cursor = await conn.execute("SELECT * FROM projects WHERE root = ?", (root,))
            row = await cursor.fetchone()
        if not row:
            return None
        return self._project_row_to_dict(row)

    async def list_projects(self) -> list[dict[str, Any]]:
        async with self._session() as conn:
            cursor = await conn.execute("SELECT * FROM projects ORDER BY created_at ASC")
            rows = await cursor.fetchall()
        return [self._project_row_to_dict(row) for row in rows]

    async def update_project(self, project_id: str, **fields: Any) -> None:
        allowed = {"name", "root", "summary", "settings", "permissions"}
        updates: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key in ("summary", "settings", "permissions"):
                updates[f"{key}_json"] = json.dumps(value, ensure_ascii=False, sort_keys=True)
            else:
                updates[key] = value
        if not updates:
            return
        assignments = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [utc_now(), project_id]
        async with self._session() as conn:
            await conn.execute(
                f"UPDATE projects SET {assignments}, updated_at = ? WHERE id = ?", values
            )
            await conn.commit()

    async def delete_project(self, project_id: str) -> None:
        async with self._session() as conn:
            await conn.execute("DELETE FROM checkpoints WHERE project_id = ?", (project_id,))
            await conn.execute(
                "UPDATE sessions SET project_id = '' WHERE project_id = ?", (project_id,)
            )
            await conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            await conn.commit()

    @staticmethod
    def _project_row_to_dict(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["summary"] = json.loads(item.pop("summary_json", "{}") or "{}")
        item["settings"] = json.loads(item.pop("settings_json", "{}") or "{}")
        item["permissions"] = json.loads(item.pop("permissions_json", "{}") or "{}")
        return item

    # -------------------------------------------------------- skill activations
    async def record_skill_activation(
        self,
        *,
        session_id: str = "",
        run_id: str = "",
        skill_name: str,
        scope: str = "global",
        reason: str = "",
    ) -> dict[str, Any]:
        """Record that a skill was activated in a session."""
        activation_id = new_id("skill")
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO skill_activations (id, session_id, run_id, skill_name,"
                " scope, reason, activated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    activation_id,
                    session_id or "",
                    run_id or "",
                    skill_name,
                    scope or "global",
                    reason or "",
                    now,
                ),
            )
            await conn.commit()
        return {
            "id": activation_id,
            "session_id": session_id or "",
            "run_id": run_id or "",
            "skill_name": skill_name,
            "scope": scope or "global",
            "reason": reason or "",
            "activated_at": now,
        }

    async def list_skill_activations(
        self,
        session_id: str = "",
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """The recorded skill activations (newest first)."""
        async with self._session() as conn:
            if session_id:
                cursor = await conn.execute(
                    "SELECT * FROM skill_activations WHERE session_id = ?"
                    " ORDER BY activated_at DESC LIMIT ?",
                    (session_id, limit),
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM skill_activations ORDER BY activated_at DESC LIMIT ?",
                    (limit,),
                )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- checkpoints
    async def create_checkpoint(
        self,
        *,
        project_id: str,
        run_id: str = "",
        label: str = "",
        commit_sha: str = "",
        files: list[str] | None = None,
        checkpoint_id: str = "",
    ) -> dict[str, Any]:
        identifier = checkpoint_id or new_id("ckpt")
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO checkpoints (id, project_id, run_id, label, commit_sha,"
                " files_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    identifier,
                    project_id,
                    run_id,
                    label,
                    commit_sha,
                    json.dumps(files or [], ensure_ascii=False),
                    now,
                ),
            )
            await conn.commit()
        return {
            "id": identifier,
            "project_id": project_id,
            "run_id": run_id,
            "label": label,
            "commit_sha": commit_sha,
            "files": files or [],
            "created_at": now,
        }

    async def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any] | None:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,)
            )
            row = await cursor.fetchone()
        if not row:
            return None
        item = dict(row)
        item["files"] = json.loads(item.pop("files_json", "[]") or "[]")
        return item

    async def list_checkpoints(
        self,
        project_id: str,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM checkpoints WHERE project_id = ?"
                " ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            )
            rows = await cursor.fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["files"] = json.loads(item.pop("files_json", "[]") or "[]")
            items.append(item)
        return items

    async def find_checkpoint_for_run(self, run_id: str) -> dict[str, Any] | None:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM checkpoints WHERE run_id = ? ORDER BY created_at ASC LIMIT 1",
                (run_id,),
            )
            row = await cursor.fetchone()
        if not row:
            return None
        item = dict(row)
        item["files"] = json.loads(item.pop("files_json", "[]") or "[]")
        return item

    # --------------------------------------------------------------- MCP servers
    async def list_mcp_servers(self) -> list[dict[str, Any]]:
        """Every persisted MCP server configuration.

        The rows carry the configuration of a server as stored by the API.
        Only environment-variable *references* are persisted — never a
        raw token.
        """
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM mcp_servers ORDER BY server_id ASC"
            )
            rows = await cursor.fetchall()
        return [self._mcp_row_to_dict(row) for row in rows]

    async def get_mcp_server(self, server_id: str) -> dict[str, Any] | None:
        """One persisted MCP server configuration (``None`` when absent)."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM mcp_servers WHERE server_id = ?", (str(server_id),)
            )
            row = await cursor.fetchone()
        return self._mcp_row_to_dict(row) if row else None

    async def upsert_mcp_server(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """Insert or update the configuration of an MCP server."""
        payload = dict(config or {})
        server_id = str(payload.get("server_id") or "").strip()
        if not server_id:
            raise ValueError("server_id must not be empty")
        now = utc_now()
        args = list(payload.get("args") or [])
        env_refs = list(payload.get("env_refs") or [])
        headers_env_refs = list(payload.get("headers_env_refs") or [])
        project_ids = list(payload.get("project_ids") or [])
        tool_overrides = dict(payload.get("tool_overrides") or {})
        transport = str(payload.get("transport") or "stdio")
        enabled = 1 if payload.get("enabled") else 0
        default_tier = int(payload.get("default_tier", 2))
        name = str(payload.get("name") or "")
        command = str(payload.get("command") or "")
        url = str(payload.get("url") or "")

        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO mcp_servers (id, server_id, name, transport, command,"
                " args_json, url, env_refs_json, headers_env_refs_json, enabled,"
                " default_tier, project_ids_json, tool_overrides_json,"
                " created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(server_id) DO UPDATE SET name = excluded.name,"
                " transport = excluded.transport, command = excluded.command,"
                " args_json = excluded.args_json, url = excluded.url,"
                " env_refs_json = excluded.env_refs_json,"
                " headers_env_refs_json = excluded.headers_env_refs_json,"
                " enabled = excluded.enabled, default_tier = excluded.default_tier,"
                " project_ids_json = excluded.project_ids_json,"
                " tool_overrides_json = excluded.tool_overrides_json,"
                " updated_at = excluded.updated_at",
                (
                    new_id("mcp"),
                    server_id,
                    name,
                    transport,
                    command,
                    json.dumps(args, ensure_ascii=False),
                    url,
                    json.dumps(env_refs, ensure_ascii=False),
                    json.dumps(headers_env_refs, ensure_ascii=False),
                    enabled,
                    default_tier,
                    json.dumps(project_ids, ensure_ascii=False),
                    json.dumps(tool_overrides, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                ),
            )
            await conn.commit()
        stored = await self.get_mcp_server(server_id)
        return stored or {}

    async def update_mcp_server(
        self, server_id: str, config: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Update the configuration of an MCP server."""
        existing = await self.get_mcp_server(server_id)
        if existing is None:
            return None
        merged = dict(existing.get("config") or {})
        merged.update({k: v for k, v in dict(config or {}).items() if v is not None})
        merged["server_id"] = str(server_id)
        return await self.upsert_mcp_server(merged)

    async def delete_mcp_server(self, server_id: str) -> bool:
        """Delete an MCP server configuration."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "DELETE FROM mcp_servers WHERE server_id = ?", (str(server_id),)
            )
            await conn.commit()
            return cursor.rowcount > 0

    @staticmethod
    def _mcp_row_to_dict(row: Any) -> dict[str, Any]:
        """Decode the JSON columns of an ``mcp_servers`` row."""
        item = dict(row)
        config = {
            "server_id": item.get("server_id") or "",
            "name": item.get("name") or "",
            "transport": item.get("transport") or "stdio",
            "command": item.get("command") or "",
            "args": json.loads(item.pop("args_json", "[]") or "[]"),
            "url": item.get("url") or "",
            "env_refs": json.loads(item.pop("env_refs_json", "[]") or "[]"),
            "headers_env_refs": json.loads(
                item.pop("headers_env_refs_json", "[]") or "[]"
            ),
            "enabled": bool(item.get("enabled", 0)),
            "default_tier": int(item.get("default_tier", 2)),
            "project_ids": json.loads(item.pop("project_ids_json", "[]") or "[]"),
            "tool_overrides": json.loads(item.pop("tool_overrides_json", "{}") or "{}"),
        }
        item["config"] = config
        return item

    # ------------------------------------------------------------ automation
    async def create_automation_job(self, job: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one automation job."""
        payload = dict(job)
        job_id = str(payload.get("id") or new_id("job"))
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO automation_jobs (id, name, project_id, prompt, profile_id,"
                " trigger_type, trigger_config_json, status, permissions_json,"
                " timeout_minutes, max_retries, last_run_at, created_at, updated_at,"
                " no_agent, no_agent_gate_script, gate_sha256, allow_memory,"
                " expected_interval_minutes, last_heartbeat_at, harness_task_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    str(payload.get("name") or ""),
                    str(payload.get("project_id") or ""),
                    str(payload.get("prompt") or ""),
                    str(payload.get("profile_id") or ""),
                    str(payload.get("trigger_type") or "manual"),
                    json.dumps(payload.get("trigger_config") or {}, ensure_ascii=False),
                    str(payload.get("status") or "active"),
                    json.dumps(payload.get("permissions") or {}, ensure_ascii=False),
                    int(payload.get("timeout_minutes", 30)),
                    int(payload.get("max_retries", 0)),
                    str(payload.get("last_run_at") or ""),
                    now,
                    now,
                    int(payload.get("no_agent") is True),
                    str(payload.get("no_agent_gate_script") or ""),
                    str(payload.get("gate_sha256") or ""),
                    int(payload.get("allow_memory") is True),
                    float(payload.get("expected_interval_minutes") or 0),
                    str(payload.get("last_heartbeat_at") or ""),
                    str(payload.get("harness_task_id") or ""),
                ),
            )
            await conn.commit()
        stored = await self.get_automation_job(job_id)
        return stored or {}

    async def get_automation_job(self, job_id: str) -> dict[str, Any] | None:
        """One automation job (``None`` when it does not exist)."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM automation_jobs WHERE id = ?", (str(job_id),)
            )
            row = await cursor.fetchone()
        if not row:
            return None
        return self._automation_job_row_to_dict(row)

    async def list_automation_jobs(self) -> list[dict[str, Any]]:
        """Every automation job, newest first."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM automation_jobs ORDER BY created_at DESC"
            )
            rows = await cursor.fetchall()
        return [self._automation_job_row_to_dict(row) for row in rows]

    async def update_automation_job(
        self, job_id: str, updates: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Patch one automation job."""
        payload = dict(updates or {})
        columns: dict[str, Any] = {}
        for key in ("name", "project_id", "prompt", "profile_id", "trigger_type", "status"):
            if payload.get(key) is not None:
                columns[key] = str(payload[key])
        if payload.get("trigger_config") is not None:
            columns["trigger_config_json"] = json.dumps(
                payload["trigger_config"], ensure_ascii=False
            )
        if payload.get("permissions") is not None:
            columns["permissions_json"] = json.dumps(
                payload["permissions"], ensure_ascii=False
            )
        if payload.get("timeout_minutes") is not None:
            columns["timeout_minutes"] = int(payload["timeout_minutes"])
        if payload.get("max_retries") is not None:
            columns["max_retries"] = int(payload["max_retries"])
        for key in ("last_run_at", "last_heartbeat_at", "no_agent_gate_script", "gate_sha256", "harness_task_id"):
            if payload.get(key) is not None:
                columns[key] = str(payload[key])
        for key in ("no_agent", "allow_memory"):
            if payload.get(key) is not None:
                columns[key] = int(payload[key] is True)
        if payload.get("expected_interval_minutes") is not None:
            columns["expected_interval_minutes"] = float(payload["expected_interval_minutes"])
        if not columns:
            return await self.get_automation_job(job_id)
        assignments = ", ".join(f"{key} = ?" for key in columns)
        values = list(columns.values()) + [utc_now(), str(job_id)]
        async with self._session() as conn:
            await conn.execute(
                f"UPDATE automation_jobs SET {assignments}, updated_at = ? WHERE id = ?",
                values,
            )
            await conn.commit()
        return await self.get_automation_job(job_id)

    async def delete_automation_job(self, job_id: str) -> bool:
        """Delete one automation job (its runs and notifications go too)."""
        async with self._session() as conn:
            await conn.execute(
                "DELETE FROM automation_runs WHERE job_id = ?", (str(job_id),)
            )
            await conn.execute(
                "DELETE FROM notifications WHERE job_id = ?", (str(job_id),)
            )
            cursor = await conn.execute(
                "DELETE FROM automation_jobs WHERE id = ?", (str(job_id),)
            )
            await conn.commit()
            return cursor.rowcount > 0

    @staticmethod
    def _automation_job_row_to_dict(row: Any) -> dict[str, Any]:
        """Decode the JSON columns of an ``automation_jobs`` row."""
        item = dict(row)
        item["trigger_config"] = json.loads(
            item.pop("trigger_config_json", "{}") or "{}"
        )
        item["permissions"] = json.loads(item.pop("permissions_json", "{}") or "{}")
        item["no_agent"] = bool(item["no_agent"])
        item["allow_memory"] = bool(item["allow_memory"])
        return item

    async def list_active_automation_runs(self) -> list[dict[str, Any]]:
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM automation_runs WHERE status IN ('queued', 'running', 'waiting_approval')"
            )
            return [dict(row) for row in await cursor.fetchall()]

    async def create_automation_run(self, run: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one automation run."""
        payload = dict(run)
        run_id = str(payload.get("id") or new_id("arun"))
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO automation_runs (id, job_id, status, session_id,"
                " project_id, profile_id, attempt, error, summary, artifact_path,"
                " worktree_path, worktree_branch, started_at, finished_at,"
                " created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    str(payload.get("job_id") or ""),
                    str(payload.get("status") or "queued"),
                    str(payload.get("session_id") or ""),
                    str(payload.get("project_id") or ""),
                    str(payload.get("profile_id") or ""),
                    int(payload.get("attempt", 0)),
                    str(payload.get("error") or ""),
                    str(payload.get("summary") or ""),
                    str(payload.get("artifact_path") or ""),
                    str(payload.get("worktree_path") or ""),
                    str(payload.get("worktree_branch") or ""),
                    str(payload.get("started_at") or ""),
                    str(payload.get("finished_at") or ""),
                    now,
                    now,
                ),
            )
            await conn.commit()
        stored = await self.get_automation_run(run_id)
        return stored or {}

    async def get_automation_run(self, run_id: str) -> dict[str, Any] | None:
        """One automation run (``None`` when it does not exist)."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM automation_runs WHERE id = ?", (str(run_id),)
            )
            row = await cursor.fetchone()
        return dict(row) if row else None

    async def find_automation_run_by_session(
        self, session_id: str, status: str = ""
    ) -> dict[str, Any] | None:
        """The newest automation run of a background session.

        The background session id is the link between an agent run and its
        parent ``automation_runs`` row — the run id itself is not stored on
        the agent side.
        """
        key = str(session_id)
        if not key:
            return None
        async with self._session() as conn:
            if status:
                cursor = await conn.execute(
                    "SELECT * FROM automation_runs WHERE session_id = ? AND status = ?"
                    " ORDER BY created_at DESC LIMIT 1",
                    (key, str(status)),
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM automation_runs WHERE session_id = ?"
                    " ORDER BY created_at DESC LIMIT 1",
                    (key,),
                )
            row = await cursor.fetchone()
        return dict(row) if row else None

    async def list_automation_runs(
        self, job_id: str = "", limit: int = 50
    ) -> list[dict[str, Any]]:
        """The runs of one job (or every run), newest first."""
        async with self._session() as conn:
            if job_id:
                cursor = await conn.execute(
                    "SELECT * FROM automation_runs WHERE job_id = ?"
                    " ORDER BY created_at DESC LIMIT ?",
                    (str(job_id), int(limit)),
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM automation_runs ORDER BY created_at DESC LIMIT ?",
                    (int(limit),),
                )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def update_automation_run(
        self, run_id: str, updates: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Patch one automation run."""
        payload = dict(updates or {})
        columns: dict[str, Any] = {}
        for key in (
            "job_id",
            "status",
            "session_id",
            "project_id",
            "profile_id",
            "error",
            "summary",
            "artifact_path",
            "worktree_path",
            "worktree_branch",
            "started_at",
            "finished_at",
        ):
            if payload.get(key) is not None:
                columns[key] = str(payload[key])
        if payload.get("attempt") is not None:
            columns["attempt"] = int(payload["attempt"])
        if not columns:
            return await self.get_automation_run(run_id)
        assignments = ", ".join(f"{key} = ?" for key in columns)
        values = list(columns.values()) + [utc_now(), str(run_id)]
        async with self._session() as conn:
            await conn.execute(
                f"UPDATE automation_runs SET {assignments}, updated_at = ? WHERE id = ?",
                values,
            )
            await conn.commit()
        return await self.get_automation_run(run_id)

    async def create_notification(self, notification: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one notification."""
        payload = dict(notification)
        notification_id = str(payload.get("id") or new_id("note"))
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO notifications (id, job_id, run_id, kind, severity, title,"
                " message, acknowledged, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    notification_id,
                    str(payload.get("job_id") or ""),
                    str(payload.get("run_id") or ""),
                    str(payload.get("kind") or "info"),
                    str(payload.get("severity") or "info"),
                    str(payload.get("title") or ""),
                    str(payload.get("message") or ""),
                    1 if payload.get("acknowledged") else 0,
                    str(payload.get("created_at") or utc_now()),
                ),
            )
            await conn.commit()
        stored = await self.get_notification(notification_id)
        return stored or {}

    async def get_notification(self, notification_id: str) -> dict[str, Any] | None:
        """One notification (``None`` when it does not exist)."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM notifications WHERE id = ?", (str(notification_id),)
            )
            row = await cursor.fetchone()
        return self._notification_row_to_dict(row) if row else None

    async def list_notifications(
        self, *, unread_only: bool = False, limit: int = 50
    ) -> list[dict[str, Any]]:
        """The notifications, newest first."""
        async with self._session() as conn:
            if unread_only:
                cursor = await conn.execute(
                    "SELECT * FROM notifications WHERE acknowledged = 0"
                    " ORDER BY created_at DESC LIMIT ?",
                    (int(limit),),
                )
            else:
                cursor = await conn.execute(
                    "SELECT * FROM notifications ORDER BY created_at DESC LIMIT ?",
                    (int(limit),),
                )
            rows = await cursor.fetchall()
        return [self._notification_row_to_dict(row) for row in rows]

    async def acknowledge_notification(self, notification_id: str) -> bool:
        """Mark one notification as acknowledged."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "UPDATE notifications SET acknowledged = 1 WHERE id = ?",
                (str(notification_id),),
            )
            await conn.commit()
            return cursor.rowcount > 0

    @staticmethod
    def _notification_row_to_dict(row: Any) -> dict[str, Any]:
        """Decode the ``acknowledged`` column of a ``notifications`` row."""
        item = dict(row)
        item["acknowledged"] = bool(item.get("acknowledged", 0))
        return item

    # ------------------------------------------------------------ project memory
    async def create_memory_fact(self, fact: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one proposed project-memory fact."""
        payload = dict(fact)
        fact_id = str(payload.get("id") or new_id("mem"))
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO project_memory (id, project_id, category, title,"
                " content, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    fact_id,
                    str(payload.get("project_id") or ""),
                    str(payload.get("category") or "architecture"),
                    str(payload.get("title") or ""),
                    str(payload.get("content") or ""),
                    str(payload.get("status") or "proposed"),
                    now,
                    now,
                ),
            )
            await conn.commit()
        stored = await self.get_memory_fact(fact_id)
        return stored or {}

    async def get_memory_fact(self, fact_id: str) -> dict[str, Any] | None:
        """One memory fact (``None`` when it does not exist)."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM project_memory WHERE id = ?", (str(fact_id),)
            )
            row = await cursor.fetchone()
        return dict(row) if row else None

    async def list_memory_facts(
        self,
        project_id: str = "",
        *,
        status: str = "",
        category: str = "",
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """The memory facts of a project, sorted by ``(category, id)``.

        The sort order is the contract of the pinned context section: the
        same set of approved facts always renders the same block, so the
        KV-cache prefix stays byte-identical.
        """
        clauses: list[str] = []
        values: list[Any] = []
        if project_id:
            clauses.append("project_id = ?")
            values.append(str(project_id))
        if status:
            clauses.append("status = ?")
            values.append(str(status))
        if category:
            clauses.append("category = ?")
            values.append(str(category))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(int(limit))
        async with self._session() as conn:
            cursor = await conn.execute(
                f"SELECT * FROM project_memory{where}"
                " ORDER BY category ASC, id ASC LIMIT ?",
                values,
            )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def update_memory_fact(
        self, fact_id: str, updates: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Patch one memory fact (title / content / category / status)."""
        payload = dict(updates or {})
        columns: dict[str, Any] = {}
        for key in ("project_id", "category", "title", "content", "status"):
            if payload.get(key) is not None:
                columns[key] = str(payload[key])
        if not columns:
            return await self.get_memory_fact(fact_id)
        assignments = ", ".join(f"{key} = ?" for key in columns)
        values = list(columns.values()) + [utc_now(), str(fact_id)]
        async with self._session() as conn:
            await conn.execute(
                f"UPDATE project_memory SET {assignments}, updated_at = ? WHERE id = ?",
                values,
            )
            await conn.commit()
        return await self.get_memory_fact(fact_id)

    async def delete_memory_fact(self, fact_id: str) -> bool:
        """Delete one memory fact."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "DELETE FROM project_memory WHERE id = ?", (str(fact_id),)
            )
            await conn.commit()
            return cursor.rowcount > 0

    # ---------------------------------------------------------------- telemetry
    async def create_telemetry_run(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one telemetry row."""
        payload = dict(row)
        row_id = str(payload.get("id") or new_id("tel"))
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO telemetry_runs (id, run_id, profile_id, provider,"
                " workflow_mode, ttft_ms, tokens_per_sec, prompt_tokens,"
                " completion_tokens, tool_calls, peak_vram_mb, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row_id,
                    str(payload.get("run_id") or ""),
                    str(payload.get("profile_id") or ""),
                    str(payload.get("provider") or ""),
                    str(payload.get("workflow_mode") or "single"),
                    int(payload.get("ttft_ms") or 0),
                    float(payload.get("tokens_per_sec") or 0.0),
                    int(payload.get("prompt_tokens") or 0),
                    int(payload.get("completion_tokens") or 0),
                    int(payload.get("tool_calls") or 0),
                    int(payload.get("peak_vram_mb") or 0),
                    str(payload.get("status") or "completed"),
                    str(payload.get("created_at") or utc_now()),
                ),
            )
            await conn.commit()
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM telemetry_runs WHERE id = ?", (row_id,)
            )
            found = await cursor.fetchone()
        return dict(found) if found else {}

    async def list_telemetry_runs(self, limit: int = 500) -> list[dict[str, Any]]:
        """The telemetry rows, newest first."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM telemetry_runs ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            )
            rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    # ----------------------------------------------------------- agent profiles
    async def list_agent_profiles(self) -> list[dict[str, Any]]:
        """Every persisted specialist profile, sorted by id."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM agent_profiles ORDER BY id ASC"
            )
            rows = await cursor.fetchall()
        return [self._agent_profile_row_to_dict(row) for row in rows]

    async def get_agent_profile(self, profile_id: str) -> dict[str, Any] | None:
        """One specialist profile (``None`` when it does not exist)."""
        async with self._session() as conn:
            cursor = await conn.execute(
                "SELECT * FROM agent_profiles WHERE id = ?", (str(profile_id),)
            )
            row = await cursor.fetchone()
        return self._agent_profile_row_to_dict(row) if row else None

    async def upsert_agent_profile(self, profile: Mapping[str, Any]) -> dict[str, Any]:
        """Insert or update one specialist profile."""
        payload = dict(profile)
        profile_id = str(payload.get("id") or "").strip()
        if not profile_id:
            raise ValueError("id must not be empty")
        now = utc_now()
        async with self._session() as conn:
            await conn.execute(
                "INSERT INTO agent_profiles (id, label, profile_id,"
                " allowed_packs_json, system_role_prompt, enabled, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET label = excluded.label,"
                " profile_id = excluded.profile_id,"
                " allowed_packs_json = excluded.allowed_packs_json,"
                " system_role_prompt = excluded.system_role_prompt,"
                " enabled = excluded.enabled, updated_at = excluded.updated_at",
                (
                    profile_id,
                    str(payload.get("label") or profile_id),
                    str(payload.get("profile_id") or ""),
                    json.dumps(list(payload.get("allowed_packs") or []), ensure_ascii=False),
                    str(payload.get("system_role_prompt") or ""),
                    1 if payload.get("enabled", True) else 0,
                    now,
                    now,
                ),
            )
            await conn.commit()
        stored = await self.get_agent_profile(profile_id)
        return stored or {}

    @staticmethod
    def _agent_profile_row_to_dict(row: Any) -> dict[str, Any]:
        """Decode the JSON columns of an ``agent_profiles`` row."""
        item = dict(row)
        item["allowed_packs"] = json.loads(
            item.pop("allowed_packs_json", "[]") or "[]"
        )
        item["enabled"] = bool(item.get("enabled", 1))
        return item
