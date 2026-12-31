"""Registration of the Phase 2 coding-agent tool pack.

``register_phase2_tools`` adds the namespaced tools to an existing registry
without touching the Phase 1 tools.  Every tool is registered with its
formal permission tier (read / modify / execute / sensitive) so the
permission manager can decide whether approval is required.
"""

from __future__ import annotations

from pydantic import BaseModel

from backend.security.policy import (
    TIER_EXECUTE,
    TIER_MODIFY,
    TIER_READ,
    TIER_SENSITIVE,
)
from backend.tools.filesystem import (
    CreateFileArgs,
    DeleteFileArgs,
    EditFileArgs,
    ListDirectoryArgs,
    MoveFileArgs,
    ReadFileArgs,
    SearchContentArgs,
    SearchFilesArgs,
    create_file,
    delete_file,
    edit_file,
    get_project_info,
    list_directory,
    move_file,
    preview_create_file,
    preview_edit_file,
    read_file,
    search_content,
    search_files,
)
from backend.tools.git_tools import (
    CreateCheckpointArgs,
    GetDiffArgs,
    create_checkpoint,
    detect_environment,
    get_diff,
    get_status,
    inspect_environment_packages,
)
from backend.tools.packs import PACK_CORE, PACK_EXECUTION, PACK_FILE_OPS, PACK_GIT
from backend.tools.registry import TIER_APPROVAL, TIER_AUTO, ToolRegistry
from backend.execution.command_runner import cancellable_command
from backend.tools.terminal_tools import (
    ExecuteArgs,
    ReadOutputChunkArgs,
    RunScriptArgs,
    RunTestsArgs,
    execute_command,
    preview_execute_command,
    preview_run_script,
    preview_run_tests,
    read_output_chunk,
    run_script,
    run_tests,
)

PHASE2_TOOL_NAMES: tuple[str, ...] = (
    "project.get_info",
    "filesystem.list_directory",
    "filesystem.search_files",
    "filesystem.search_content",
    "filesystem.read_file",
    "filesystem.edit_file",
    "filesystem.create_file",
    "filesystem.delete_file",
    "filesystem.move_file",
    "git.get_status",
    "git.get_diff",
    "git.create_checkpoint",
    "python.detect_environment",
    "python.inspect_packages",
    "terminal.execute",
    "python.run_script",
    "tests.run",
    "terminal.read_output_chunk",
)


class EmptyArgs(BaseModel):
    """No arguments."""


def register_phase2_tools(registry: ToolRegistry) -> ToolRegistry:
    """Register every Phase 2 tool on ``registry``.

    The legacy ``tier`` argument keeps its Phase 1 meaning (0 = auto,
    2 = needs approval); the formal Phase 2 tier (read / modify / execute /
    sensitive) is carried by ``permission_tier`` and drives the permission
    manager.
    """
    # ------------------------------------------------------------- tier 0 read
    registry.register(
        name="project.get_info",
        description=(
            "Return the active project's metadata: languages, frameworks, "
            "dependency files, test framework, entry points, git branch and the "
            "resolved Python interpreter."
        ),
        args_model=EmptyArgs,
        handler=get_project_info,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["project", "read"],
        pack=PACK_CORE,
    )
    registry.register(
        name="filesystem.list_directory",
        description=(
            "List the entries of a directory inside the project, with sizes and "
            "types. Ignored files (.gitignore/.aiignore) and secrets are hidden."
        ),
        args_model=ListDirectoryArgs,
        handler=list_directory,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["filesystem", "read"],
        pack=PACK_CORE,
    )
    registry.register(
        name="filesystem.search_files",
        description="Find files by glob pattern (e.g. '*.py') inside the project.",
        args_model=SearchFilesArgs,
        handler=search_files,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["filesystem", "read"],
        pack=PACK_CORE,
    )
    registry.register(
        name="filesystem.search_content",
        description=(
            "Search file contents with a regular expression. Uses ripgrep when "
            "available, otherwise a pure-Python fallback. Returns file, line "
            "number and snippet."
        ),
        args_model=SearchContentArgs,
        handler=search_content,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["filesystem", "read"],
        pack=PACK_CORE,
    )
    registry.register(
        name="filesystem.read_file",
        description=(
            "Read a text file with optional start_line/end_line (1-indexed). "
            "Returns line-numbered content; binary and secret files are refused."
        ),
        args_model=ReadFileArgs,
        handler=read_file,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["filesystem", "read"],
        pack=PACK_CORE,
    )
    registry.register(
        name="git.get_status",
        description="Return the git branch and porcelain status of the project.",
        args_model=EmptyArgs,
        handler=get_status,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["git", "read"],
        pack=PACK_GIT,
    )
    registry.register(
        name="git.get_diff",
        description="Return the unified git diff of the project (optionally for one path).",
        args_model=GetDiffArgs,
        handler=get_diff,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["git", "read"],
        pack=PACK_GIT,
    )
    registry.register(
        name="git.create_checkpoint",
        description=(
            "Create a shadow checkpoint of the working tree. It does not touch "
            "the working tree, the index or the stash list."
        ),
        args_model=CreateCheckpointArgs,
        handler=create_checkpoint,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["git", "read"],
        pack=PACK_GIT,
    )
    registry.register(
        name="python.detect_environment",
        description=(
            "Return the resolved absolute Python interpreter for the project, "
            "its version and how it was detected."
        ),
        args_model=EmptyArgs,
        handler=detect_environment,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["python", "read"],
        pack=PACK_EXECUTION,
    )
    registry.register(
        name="python.inspect_packages",
        description="List the packages installed in the resolved Python interpreter.",
        args_model=EmptyArgs,
        handler=inspect_environment_packages,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["python", "read"],
        pack=PACK_EXECUTION,
    )
    registry.register(
        name="terminal.read_output_chunk",
        description=(
            "Read a slice (offset, limit) of a saved command log from "
            "data/artifacts/. Use the log_id returned by a previous command."
        ),
        args_model=ReadOutputChunkArgs,
        handler=read_output_chunk,
        tier=TIER_AUTO,
        permission_tier=TIER_READ,
        tags=["terminal", "read"],
        pack=PACK_EXECUTION,
    )

    # ----------------------------------------------------------- tier 1 modify
    registry.register(
        name="filesystem.edit_file",
        description=(
            "Edit a file by replacing exact text blocks. Provide 'edits' as a "
            "list of {search, replace} pairs. Each search block must match "
            "exactly once — include surrounding context if it is ambiguous."
        ),
        args_model=EditFileArgs,
        handler=edit_file,
        tier=TIER_APPROVAL,
        permission_tier=TIER_MODIFY,
        preview=preview_edit_file,
        tags=["filesystem", "modify"],
        pack=PACK_CORE,
    )
    registry.register(
        name="filesystem.create_file",
        description=(
            "Create a new file inside the project. Fails if the file already "
            "exists unless overwrite=true."
        ),
        args_model=CreateFileArgs,
        handler=create_file,
        tier=TIER_APPROVAL,
        permission_tier=TIER_MODIFY,
        preview=preview_create_file,
        tags=["filesystem", "modify"],
        pack=PACK_CORE,
    )

    # ---------------------------------------------------------- tier 2 execute
    registry.register(
        name="terminal.execute",
        description=(
            "Run a command in the project working directory. The environment is "
            "scrubbed, the process tree is killed on timeout and the full "
            "output is stored as an artifact."
        ),
        args_model=ExecuteArgs,
        handler=cancellable_command(execute_command),
        tier=TIER_APPROVAL,
        permission_tier=TIER_EXECUTE,
        preview=cancellable_command(preview_execute_command),
        tags=["terminal", "execute"],
        pack=PACK_EXECUTION,
    )
    registry.register(
        name="python.run_script",
        description=(
            "Run a Python script (or a module with -m) using the project's "
            "resolved absolute python.exe."
        ),
        args_model=RunScriptArgs,
        handler=cancellable_command(run_script),
        tier=TIER_APPROVAL,
        permission_tier=TIER_EXECUTE,
        preview=cancellable_command(preview_run_script),
        tags=["python", "execute"],
        pack=PACK_EXECUTION,
    )
    registry.register(
        name="tests.run",
        description=(
            "Run the project's test suite with pytest using the resolved "
            "interpreter. Returns a pass/fail summary plus the truncated output."
        ),
        args_model=RunTestsArgs,
        handler=cancellable_command(run_tests),
        tier=TIER_APPROVAL,
        permission_tier=TIER_EXECUTE,
        preview=cancellable_command(preview_run_tests),
        tags=["tests", "execute"],
        pack=PACK_EXECUTION,
    )

    # ------------------------------------------------------- tier 3 sensitive
    registry.register(
        name="filesystem.delete_file",
        description="Delete a file inside the project. Always requires explicit approval.",
        args_model=DeleteFileArgs,
        handler=delete_file,
        tier=TIER_APPROVAL,
        permission_tier=TIER_SENSITIVE,
        tags=["filesystem", "sensitive"],
        pack=PACK_FILE_OPS,
    )
    registry.register(
        name="filesystem.move_file",
        description=(
            "Move or rename a file inside the project. Always requires explicit approval."
        ),
        args_model=MoveFileArgs,
        handler=move_file,
        tier=TIER_APPROVAL,
        permission_tier=TIER_SENSITIVE,
        tags=["filesystem", "sensitive"],
        pack=PACK_FILE_OPS,
    )

    return registry


__all__ = ["PHASE2_TOOL_NAMES", "register_phase2_tools"]
