"""Optional private Discord operator adapter.

Discord is an outbound connection. All commands and approval callbacks pass
through the same guild and user check before invoking the operator service.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict
from typing import Any, Literal

from backend.automation.scheduler import AUTOMATION_SESSION_ID
from backend.core.events import EventType

logger = logging.getLogger(__name__)


def _valid_id(value: Any) -> bool:
    text = str(value or "").strip()
    return (
        len(text) <= 20
        and text.isascii()
        and text.isdecimal()
        and 0 < int(text) < 2**64
    )


def authorize_interaction(interaction: Any, user_id: str, guild_id: str) -> bool:
    """Require both configured IDs and an exact match in the private guild."""
    valid = (
        _valid_id(user_id)
        and _valid_id(guild_id)
        and str(getattr(getattr(interaction, "user", None), "id", ""))
        == str(user_id).strip()
        and str(getattr(interaction, "guild_id", "") or "") == str(guild_id).strip()
    )
    if not valid:
        logger.warning("Rejected unauthorized Discord interaction")
    return valid


class DiscordBot:
    """Manage the optional Discord connection and its event subscriptions."""

    def __init__(self, state: Any) -> None:
        self.state = state
        self.client: Any = None
        self._connection: asyncio.Task | None = None
        self._consumers: list[asyncio.Task] = []
        self._notifications: asyncio.Queue | None = None
        self._approvals: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._previous_sink: Any = None
        self._sink: Any = None
        self._ready = asyncio.Event()
        self._error = ""
        self._configured = False
        self._reported_runs: OrderedDict[str, None] = OrderedDict()

    def _authorized(self, interaction: Any) -> bool:
        settings = self.state.settings
        return authorize_interaction(
            interaction,
            settings.allowed_discord_user_id,
            settings.allowed_discord_guild_id,
        )

    def status(self) -> dict[str, Any]:
        """Return connection state without exposing credentials."""
        return {
            "configured": self._configured,
            "connected": self._ready.is_set(),
            "error": self._error,
        }

    async def start(self) -> None:
        """Start the outbound gateway in the background when configured."""
        if self._connection is not None and not self._connection.done():
            return
        if self._sink is not None:
            await self.stop()
        settings = self.state.settings
        store = self.state.secret_store
        token = store.resolve("DISCORD_BOT_TOKEN", settings.discord_bot_token).strip()
        self._configured = bool(
            token
            and not (token.strip().startswith("[") and token.strip().endswith("]"))
            and all(
                _valid_id(value)
                for value in (
                    settings.allowed_discord_user_id,
                    settings.allowed_discord_guild_id,
                    settings.discord_reports_channel_id,
                    settings.discord_approvals_channel_id,
                )
            )
        )
        if not self._configured:
            return
        self.state.redactor.register_secret(token)
        self._error = ""
        try:
            self.client = self._make_client()
        except ImportError:
            self._error = "Install discord.py to enable Discord"
            logger.warning(self._error)
            return
        orchestrator = self.state.orchestrator
        self._previous_sink = orchestrator.event_sink

        async def sink(
            state: Any, event_type: EventType, payload: dict[str, Any]
        ) -> None:
            if event_type == EventType.APPROVAL_REQUIRED:
                try:
                    self._approvals.put_nowait((state.run_id, payload))
                except asyncio.QueueFull:
                    logger.warning("Discord approval queue is full")
            if self._previous_sink is not None:
                await self._previous_sink(state, event_type, payload)

        self._sink = sink
        orchestrator.event_sink = sink
        self._notifications = self.state.event_bus.subscribe(AUTOMATION_SESSION_ID)
        self._consumers = [
            asyncio.create_task(self._consume_approvals()),
            asyncio.create_task(self._consume_notifications()),
        ]
        self._connection = asyncio.create_task(self._connect(token))

    async def _connect(self, token: str) -> None:
        try:
            await self.client.start(token)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Gateway exceptions may contain request details.
            self._error = "Discord connection failed"
            logger.warning(self._error)
        finally:
            self._ready.clear()

    async def stop(self) -> None:
        """Remove hooks and stop the gateway and consumers."""
        if self._sink is not None and self.state.orchestrator.event_sink is self._sink:
            self.state.orchestrator.event_sink = self._previous_sink
        if self._notifications is not None:
            self.state.event_bus.unsubscribe(AUTOMATION_SESSION_ID, self._notifications)
            self._notifications = None
        for task in self._consumers:
            task.cancel()
        if self.client is not None:
            try:
                await self.client.close()
            except Exception:
                logger.warning("Could not close Discord connection")
        if self._connection is not None and not self._connection.done():
            self._connection.cancel()
        tasks = self._consumers + ([self._connection] if self._connection else [])
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._consumers = []
        self._connection = None
        self._sink = None
        self.client = None
        self._ready.clear()
        self._approvals = asyncio.Queue(maxsize=1000)

    def _redact(self, value: Any) -> str:
        redactor = self.state.redactor
        if isinstance(value, str):
            return redactor.redact_text(value)

        def scrub(item: Any) -> Any:
            if isinstance(item, dict):
                return {
                    redactor.redact_text(str(key)): (
                        "[REDACTED]"
                        if re.search(
                            r"(?i)(password|secret|token|api.?key|authorization)",
                            str(key),
                        )
                        else scrub(val)
                    )
                    for key, val in item.items()
                }
            if isinstance(item, (list, tuple)):
                return [scrub(val) for val in item]
            return redactor.redact_value(item)

        return json.dumps(scrub(value), ensure_ascii=False, default=str)

    async def _send(self, channel_id: str, message: str, *, view: Any = None) -> bool | None:
        if not channel_id:
            return
        try:
            channel = self.client.get_channel(int(channel_id))
            if channel is None:
                channel = await self.client.fetch_channel(int(channel_id))
            if (
                str(getattr(getattr(channel, "guild", None), "id", ""))
                != str(self.state.settings.allowed_discord_guild_id).strip()
            ):
                logger.warning("Refused Discord delivery outside the configured guild")
                return
            import discord

            redacted = self._redact(message)
            if view is not None:
                if len(redacted) > 4000:
                    redacted = (
                        redacted[:3900]
                        + "\nPreview too long. Review locally to approve."
                    )
                    view = None
                embed = discord.Embed(title="Approval required", description=redacted)
                sent = await channel.send(
                    embed=embed,
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                if view is not None:
                    view.message = sent
                return True
            chunks = self._chunks(redacted)
            for index, chunk in enumerate(chunks):
                await channel.send(
                    chunk,
                    view=view if index == len(chunks) - 1 else None,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            return True
        except Exception:
            logger.warning("Could not deliver Discord notification")

    async def send_report(self, message: str):
        return await self._send(self.state.settings.discord_reports_channel_id, message)

    async def send_studio_notice(self, message: str):
        return await self._send(self.state.settings.discord_approvals_channel_id, message)

    async def send_video_review(self, digest: str, message: str):
        view = self._video_view(digest)
        await self._send(self.state.settings.discord_approvals_channel_id, message, view=view)
        return str(view.message.id) if view.message else ""

    def _video_view(self, digest: str):
        import discord
        bot = self

        class VideoReview(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=None)
                self.message = None

            async def decide(self, interaction, approve):
                if not bot._authorized(interaction) or str(interaction.channel_id) != str(
                    bot.state.settings.discord_approvals_channel_id
                ):
                    await interaction.response.send_message("Unauthorized", ephemeral=True)
                    return
                await interaction.response.defer(ephemeral=True)
                changed = await bot.state.repository.decide_video(
                    digest, str(interaction.message.id), approve
                )
                if changed:
                    await interaction.message.edit(view=None)
                    self.stop()
                action = "Approved for supervised upload" if approve else "Rejected"
                await interaction.followup.send(action if changed else "Review unavailable", ephemeral=True)

            @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id="video:yes:" + digest)
            async def approve(self, interaction, button):
                await self.decide(interaction, True)

            @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger, custom_id="video:no:" + digest)
            async def reject(self, interaction, button):
                await self.decide(interaction, False)

        return VideoReview()

    @staticmethod
    def _chunks(message: str) -> list[str]:
        chunks = []
        while len(message) > 1900:
            split = max(message.rfind("\n", 0, 1900), message.rfind(" ", 0, 1900))
            if split < 950:
                split = 1900
            chunks.append(message[:split])
            message = message[split:].lstrip()
        if message:
            chunks.append(message)
        return chunks

    async def _consume_approvals(self) -> None:
        await self._ready.wait()
        while True:
            run_id, payload = await self._approvals.get()
            await self._ready.wait()
            call = payload.get("tool_call") or {}
            call_id = str(call.get("id") or "")
            if not call_id:
                continue
            view = self._approval_view(run_id, call_id)
            message = f"{call.get('name', '')} · tier {payload.get('tier', '')}\nArguments: {self._redact(call.get('arguments') or {})}\nPreview: {self._redact(payload.get('preview') or {})}"
            await self._send(
                self.state.settings.discord_approvals_channel_id, message, view=view
            )

    async def _consume_notifications(self) -> None:
        await self._ready.wait()
        queue = self._notifications
        if queue is None:
            return
        while True:
            event = await queue.get()
            await self._ready.wait()
            if event.type == EventType.AUTOMATION_RUN_UPDATE:
                run = event.payload.get("run") or {}
                run_id = str(run.get("id") or "")
                status = str(run.get("status") or "")
                if (
                    not run_id
                    or status not in {"completed", "failed", "cancelled"}
                    or run_id in self._reported_runs
                ):
                    continue
                message = f"Run {run_id} · {status}\n{run.get('summary') or run.get('error') or ''}"
                if "[SILENT]" in message:
                    continue
                self._reported_runs[run_id] = None
                if len(self._reported_runs) > 1000:
                    self._reported_runs.popitem(last=False)
                await self._send(
                    self.state.settings.discord_reports_channel_id, message
                )
                continue
            if event.type != EventType.AUTOMATION_NOTIFICATION:
                continue
            notification = event.payload.get("notification") or {}
            if notification.get("kind") == "approval_required":
                continue  # The approval event supplies the interactive view.
            message = (
                f"{notification.get('title', '')}\n{notification.get('message', '')}"
            )
            if "[SILENT]" in message:
                continue
            await self._send(self.state.settings.discord_reports_channel_id, message)

    async def decide(
        self, interaction: Any, run_id: str, call_id: str, approve: bool
    ) -> str:
        """Handle a button only for the configured operator and pending call."""
        if not self._authorized(interaction):
            return "Unauthorized"
        if not run_id or not call_id:
            return "Invalid approval"
        try:
            if approve:
                state = await self.state.orchestrator.approve(
                    run_id, expected_tool_call_id=call_id
                )
            else:
                state = await self.state.orchestrator.reject(
                    run_id, "Rejected via Discord", expected_tool_call_id=call_id
                )
            return f"Run {state.run_id}: {state.status.value}"
        except (KeyError, ValueError):
            return "This approval is no longer available"
        except Exception:
            logger.warning("Discord approval failed")
            return "Approval failed. Check the local operator logs."

    def _approval_view(self, run_id: str, call_id: str) -> Any:
        import discord

        bot = self

        class ApprovalView(discord.ui.View):
            def __init__(self) -> None:
                super().__init__(timeout=600)
                self.message = None

            async def on_timeout(self) -> None:
                for item in self.children:
                    item.disabled = True
                if self.message is not None:
                    try:
                        await self.message.edit(view=self)
                    except Exception:
                        logger.warning("Could not disable expired Discord approval")

            async def handle(self, interaction: Any, approve: bool) -> None:
                if not bot._authorized(interaction):
                    await interaction.response.send_message(
                        "Unauthorized", ephemeral=True
                    )
                    return
                await interaction.response.defer(ephemeral=True)
                for item in self.children:
                    item.disabled = True
                if getattr(interaction, "message", None) is not None:
                    try:
                        await interaction.message.edit(view=self)
                    except Exception:
                        logger.warning("Could not disable Discord approval buttons")
                result = await bot.decide(interaction, run_id, call_id, approve)
                await interaction.followup.send(result, ephemeral=True)

            @discord.ui.button(label="Approve", style=discord.ButtonStyle.success)
            async def approve(self, interaction: Any, button: Any) -> None:
                await self.handle(interaction, True)

            @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger)
            async def reject(self, interaction: Any, button: Any) -> None:
                await self.handle(interaction, False)

        return ApprovalView()

    async def command(self, interaction: Any, command_name: str, **kwargs: str) -> None:
        """Dispatch a slash command after authenticating the interaction."""
        if not self._authorized(interaction):
            await interaction.response.send_message("Unauthorized", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            operator = self.state.operator
            if command_name == "status":
                result = await operator.status()
            elif command_name == "kill":
                result = await operator.kill()
            elif command_name == "cron":
                result = await operator.cron(**kwargs)
            elif command_name == "approvals":
                result = await operator.approvals()
            elif command_name == "run":
                result = await operator.run(**kwargs)
            elif command_name == "task":
                result = await operator.task(**kwargs)
            elif command_name == "research":
                raw_result = await operator.research(**kwargs)
                result = self._format_research_result(raw_result)
            else:
                result = {"error": "Unknown command"}
            message = self._redact(result)
        except Exception:
            logger.warning("Discord operator command failed")
            message = "Command failed. Check the local operator logs."
        chunks = self._chunks(message) or ["Done"]
        for chunk in chunks:
            await interaction.followup.send(chunk, ephemeral=True)

    @staticmethod
    def _format_research_result(result: Any) -> Any:
        """Render a compact Discord-friendly EvidenceLens summary."""
        if not isinstance(result, dict):
            return result
        if result.get("error"):
            return f"Research error: {result['error']}"
        lines = [f"Verdict: {result.get('verdict', 'UNKNOWN')}"]
        conf = result.get("confidence")
        if isinstance(conf, (int, float)):
            lines[0] += f" (confidence {conf:.2f})"
        artifact = result.get("artifact_id")
        if artifact:
            lines.append(f"Artifact: {artifact}")
        findings = result.get("key_findings") or []
        if findings:
            lines.append("Key findings:")
            for item in findings[:4]:
                lines.append(f"- {str(item)[:320]}")
        unverified = result.get("unverified_citations") or []
        if unverified:
            lines.append(
                f"Warning — unverified citations: {', '.join(str(c) for c in unverified[:6])}"
            )
        sources = result.get("primary_sources") or []
        if sources:
            lines.append("Primary sources:")
            for url in sources[:5]:
                lines.append(f"- {url}")
        return "\n".join(lines)

    def _make_client(self) -> Any:
        import discord
        from discord import app_commands

        bot = self
        guild = discord.Object(id=int(self.state.settings.allowed_discord_guild_id))

        class PrivateClient(discord.Client):
            def __init__(self) -> None:
                intents = discord.Intents.none()
                intents.guilds = True
                super().__init__(intents=intents)
                self.tree = app_commands.CommandTree(self)

            async def setup_hook(self) -> None:
                for row in await bot.state.repository.pending_video_reviews():
                    self.add_view(bot._video_view(row["digest"]), message_id=int(row["message_id"]))
                await self.tree.sync(guild=guild)

            async def on_ready(self) -> None:
                bot._ready.set()

            async def on_resumed(self) -> None:
                bot._ready.set()

            async def on_disconnect(self) -> None:
                bot._ready.clear()

        client = PrivateClient()

        @client.tree.command(
            name="status", description="Show operator status", guild=guild
        )
        async def status(interaction):
            await bot.command(interaction, "status")

        @client.tree.command(
            name="kill",
            description="Stop active runs and pause scheduling",
            guild=guild,
        )
        async def kill(interaction):
            await bot.command(interaction, "kill")

        @client.tree.command(name="run", description="Start an agent run", guild=guild)
        async def run(interaction, prompt: str, project: str = ""):
            await bot.command(interaction, "run", prompt=prompt, project=project)

        @client.tree.command(
            name="task", description="Initialize a harness task", guild=guild
        )
        async def task(interaction, goal: str, project: str = ""):
            await bot.command(interaction, "task", goal=goal, project=project)

        @client.tree.command(
            name="cron", description="Manage scheduled jobs", guild=guild
        )
        async def cron(
            interaction,
            action: Literal["list", "pause", "resume", "run"],
            job_id: str = "",
        ):
            await bot.command(interaction, "cron", action=action, job_id=job_id)

        @client.tree.command(
            name="approvals", description="List pending approvals", guild=guild
        )
        async def approvals(interaction):
            await bot.command(interaction, "approvals")

        @client.tree.command(
            name="research",
            description="Run EvidenceLens claim verification or brief",
            guild=guild,
        )
        async def research(
            interaction,
            query: str,
            mode: Literal["verify", "brief"] = "verify",
            depth: Literal["fast", "standard"] = "fast",
        ):
            await bot.command(
                interaction, "research", query=query, mode=mode, depth=depth
            )

        return client
