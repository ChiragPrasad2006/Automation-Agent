"""Tool registry: argument validation and permission tiers."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from backend.tools.builtin_phase1 import register_builtin_tools
from backend.tools.registry import (
    TIER_APPROVAL,
    TIER_AUTO,
    ToolPermissionError,
    ToolRegistry,
    ToolValidationError,
)


class EchoArgs(BaseModel):
    message: str = Field(min_length=1)


def test_registry_registers_exactly_the_four_phase1_tools() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    assert registry.names() == [
        "models.list_profiles",
        "system.echo_with_approval",
        "system.get_time",
        "system.get_vram_status",
    ]


def test_auto_tier_tools_do_not_require_approval() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    assert registry.require("system.get_time").tier == TIER_AUTO
    assert registry.require("system.get_vram_status").tier == TIER_AUTO
    assert registry.require("models.list_profiles").tier == TIER_AUTO
    assert not registry.requires_approval("system.get_time")


def test_echo_tool_is_tier_two_and_requires_approval() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    spec = registry.require("system.echo_with_approval")
    assert spec.tier == TIER_APPROVAL
    assert registry.requires_approval("system.echo_with_approval")


async def test_valid_arguments_are_passed_to_the_handler() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    result = await registry.execute("system.echo_with_approval", {"message": "hello"})
    assert result == {"approved_echo": "hello"}


async def test_invalid_arguments_raise_validation_error() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    with pytest.raises(ToolValidationError):
        await registry.execute("system.echo_with_approval", {"message": ""})


async def test_missing_required_argument_raises_validation_error() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    with pytest.raises(ToolValidationError):
        await registry.execute("system.echo_with_approval", {})


async def test_unknown_tool_raises_key_error() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    with pytest.raises(KeyError):
        await registry.execute("system.does_not_exist", {})


async def test_denied_tier_tool_is_refused_by_policy() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    registry.require("system.get_time").tier = 3
    with pytest.raises(ToolPermissionError):
        await registry.execute("system.get_time", {})


def test_schemas_expose_json_schema_for_the_model() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    schemas = {schema.name: schema for schema in registry.schemas()}
    assert set(schemas) == set(registry.names())
    assert schemas["system.echo_with_approval"].parameters["type"] == "object"
    assert "message" in schemas["system.echo_with_approval"].parameters["properties"]


def test_custom_tool_registration_uses_pydantic_validation() -> None:
    registry = ToolRegistry()
    registry.register(
        name="custom.add",
        description="Add two numbers",
        args_model=EchoArgs,
        handler=lambda message: {"echo": message},
    )
    assert registry.names() == ["custom.add"]
    with pytest.raises(ToolValidationError):
        registry.require("custom.add").validate({"message": ""})


async def test_vram_status_tool_reads_llama_manager_status_fields() -> None:
    registry = ToolRegistry()
    register_builtin_tools(
        registry,
        llama_status=lambda: {
            "running": True,
            "profile_id": "qwen35_9b_q8_64k",
            "health": "running",
        },
    )
    result = await registry.execute("system.get_vram_status", {})
    assert result["llama_server"] == {
        "status": "running",
        "profile_id": "qwen35_9b_q8_64k",
        "running": True,
    }


async def test_registry_rejects_malformed_json_payload() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry)
    with pytest.raises(ToolValidationError):
        await registry.execute("system.get_time", {"__invalid_json__": "{bad"})


async def test_preview_call_inspects_preview_signature_not_handler() -> None:
    registry = ToolRegistry()
    registry.register(
        name="custom.preview_mismatch",
        description="Preview takes no context while handler does",
        args_model=EchoArgs,
        handler=lambda message, context=None: {"message": message},
        preview=lambda message: {"kind": "text", "content": message},
    )
    preview = await registry.preview("custom.preview_mismatch", {"message": "hi"}, context="ctx")
    assert preview == {"kind": "text", "content": "hi"}
