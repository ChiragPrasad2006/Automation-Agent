"""Persistence for sessions, messages, runs, agent state and tool logs."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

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
            await conn.commit()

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
