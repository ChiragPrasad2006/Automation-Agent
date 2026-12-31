"""Shared Win32 primitives: Job Objects and suspended process creation.

This module is the single source of truth for the Windows process-safety
machinery used by both the supervised ``llama-server.exe`` runtime and the
Phase 2 agent command runner.  Keeping one implementation means the
kill-on-close behaviour is verified once (``scripts/verify_job_object.py``)
and reused everywhere.

Windows-only at runtime; the module imports cleanly on other platforms so
the test-suite stays portable.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

if sys.platform == "win32":  # pragma: no cover - Windows-only import
    from ctypes import wintypes

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
STILL_ACTIVE = 259
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
FILE_GENERIC_READ = 0x80000000
FILE_APPEND_DATA = 0x0004
SYNCHRONIZE = 0x00100000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_ALWAYS = 4
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INFINITE = 0xFFFFFFFF


if IS_WINDOWS:  # pragma: no cover - Windows-only structures
    from ctypes import wintypes

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_void_p),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    def _configure_kernel32() -> Any:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CreateProcessW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(STARTUPINFOW),
            ctypes.POINTER(PROCESS_INFORMATION),
        ]
        kernel32.CreateProcessW.restype = wintypes.BOOL
        kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel32.ResumeThread.restype = wintypes.DWORD
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateProcess.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        return kernel32

    _KERNEL32: Any = _configure_kernel32()
else:  # pragma: no cover - non-Windows fallback
    _KERNEL32 = None


def kernel32() -> Any:
    """Return the configured ``kernel32`` DLL (Windows only)."""
    if _KERNEL32 is None:  # pragma: no cover - non-Windows guard
        raise RuntimeError("Win32 APIs are only available on Windows")
    return _KERNEL32


class WindowsJobObject:
    """A Windows Job Object that kills every process it owns when closed.

    ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` makes the kernel terminate the
    whole process tree (children and grandchildren) the moment the last handle
    to the job is closed.
    """

    def __init__(self, name: str | None = None) -> None:
        if not IS_WINDOWS:
            raise RuntimeError("WindowsJobObject is only available on Windows")
        self._kernel32 = kernel32()
        self.handle = self._kernel32.CreateJobObjectW(None, name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._set_kill_on_close()

    def _set_kill_on_close(self) -> None:
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags |= JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = self._kernel32.SetInformationJobObject(
            self.handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def assign(self, process_handle: int) -> None:
        """Attach an existing process (by handle) to this job."""
        ok = self._kernel32.AssignProcessToJobObject(self.handle, process_handle)
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def terminate(self, exit_code: int = 1) -> None:
        """Kill every process in the job immediately."""
        if self.handle:
            self._kernel32.TerminateJobObject(self.handle, exit_code)

    def close(self) -> None:
        """Close the job handle — the kernel kills the remaining processes."""
        if self.handle:
            self._kernel32.CloseHandle(self.handle)
            self.handle = None

    def __enter__(self) -> "WindowsJobObject":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# Backwards-compatible alias used by scripts/verify_job_object.py.
JobObject = WindowsJobObject


@dataclass
class SpawnedProcess:
    """Handles for a process created suspended and assigned to a job."""

    pid: int
    process_handle: int
    thread_handle: int | None = None

    def close_thread(self) -> None:
        if self.thread_handle and IS_WINDOWS:  # pragma: no cover - Windows path
            kernel32().CloseHandle(self.thread_handle)
            self.thread_handle = None

    def close_process(self) -> None:
        if self.process_handle and IS_WINDOWS:  # pragma: no cover - Windows path
            kernel32().CloseHandle(self.process_handle)
            self.process_handle = 0

    def exit_code(self) -> int:
        if not self.process_handle or not IS_WINDOWS:  # pragma: no cover - guard
            return 0
        code = ctypes.c_ulong()
        if not kernel32().GetExitCodeProcess(self.process_handle, ctypes.byref(code)):
            return -1
        return int(code.value)

    def is_alive(self) -> bool:
        return self.exit_code() == STILL_ACTIVE

    def wait(self, timeout_ms: int) -> bool:
        """Wait for the process to exit. Returns ``True`` if it exited."""
        if not self.process_handle or not IS_WINDOWS:  # pragma: no cover - guard
            return True
        result = kernel32().WaitForSingleObject(self.process_handle, timeout_ms)
        return result == WAIT_OBJECT_0


def build_environment_block(env: Mapping[str, str]) -> ctypes.Array:
    """Build a NUL-separated, sorted UTF-16 environment block for CreateProcessW.

    The block must be a wide-character block, and the caller must pass
    ``CREATE_UNICODE_ENVIRONMENT`` in the creation flags — otherwise
    ``CreateProcessW`` rejects it with ``ERROR_INVALID_PARAMETER``.
    """
    entries = sorted(
        (f"{key}={value}" for key, value in env.items() if value is not None),
        key=lambda item: item.lower(),
    )
    block = "\0".join(entries) + "\0\0"
    return ctypes.create_unicode_buffer(block)


def open_inheritable_file(path: Path, *, append: bool = True) -> int:
    """Open a file for the child process with an inheritable handle."""
    if not IS_WINDOWS:  # pragma: no cover - Windows-only helper
        raise RuntimeError("open_inheritable_file is only available on Windows")
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = None
    sa.bInheritHandle = True
    access = FILE_APPEND_DATA | SYNCHRONIZE if append else FILE_GENERIC_READ
    disposition = OPEN_ALWAYS if append else OPEN_EXISTING
    handle = kernel32().CreateFileW(
        str(path),
        access,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        ctypes.byref(sa),
        disposition,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == INVALID_HANDLE_VALUE or not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def open_nul_handle() -> int:
    """Open the NUL device as an inheritable handle (stdin for children)."""
    if not IS_WINDOWS:  # pragma: no cover - Windows-only helper
        raise RuntimeError("open_nul_handle is only available on Windows")
    sa = SECURITY_ATTRIBUTES()
    sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
    sa.lpSecurityDescriptor = None
    sa.bInheritHandle = True
    handle = kernel32().CreateFileW(
        "NUL",
        FILE_GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        ctypes.byref(sa),
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == INVALID_HANDLE_VALUE or not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def spawn_suspended(
    command: Sequence[str],
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    stdin_path: Path | None = None,
    stdout_path: Path | None = None,
    stderr_path: Path | None = None,
) -> SpawnedProcess:
    """Create a process in the suspended state with redirected stdio.

    The caller is responsible for assigning the returned process to a
    :class:`WindowsJobObject` *before* resuming it, so no child can escape
    the job by spawning a grandchild first.
    """
    if not IS_WINDOWS:  # pragma: no cover - Windows-only helper
        raise RuntimeError("spawn_suspended is only available on Windows")

    k32 = kernel32()
    handles: list[int] = []
    stdout_handle = 0
    stderr_handle = 0
    stdin_handle = 0
    try:
        if stdout_path is not None:
            stdout_path.parent.mkdir(parents=True, exist_ok=True)
            stdout_handle = open_inheritable_file(stdout_path)
            handles.append(stdout_handle)
        if stderr_path is not None:
            stderr_path.parent.mkdir(parents=True, exist_ok=True)
            stderr_handle = open_inheritable_file(stderr_path)
            handles.append(stderr_handle)
        stdin_handle = open_inheritable_file(stdin_path, append=False) if stdin_path else open_nul_handle()
        handles.append(stdin_handle)

        startup = STARTUPINFOW()
        startup.cb = ctypes.sizeof(STARTUPINFOW)
        startup.dwFlags = STARTF_USESTDHANDLES
        startup.hStdInput = stdin_handle
        startup.hStdOutput = stdout_handle or None
        startup.hStdError = stderr_handle or None

        proc_info = PROCESS_INFORMATION()
        command_line = subprocess.list2cmdline([str(part) for part in command])
        environment = build_environment_block(env) if env is not None else None
        creation_flags = CREATE_SUSPENDED | CREATE_NO_WINDOW
        if environment is not None:
            creation_flags |= CREATE_UNICODE_ENVIRONMENT
        created = k32.CreateProcessW(
            None,
            ctypes.create_unicode_buffer(command_line),
            None,
            None,
            True,
            creation_flags,
            ctypes.cast(environment, ctypes.c_void_p) if environment is not None else None,
            str(cwd) if cwd is not None else None,
            ctypes.byref(startup),
            ctypes.byref(proc_info),
        )
        if not created:
            raise ctypes.WinError(ctypes.get_last_error())
        return SpawnedProcess(
            pid=int(proc_info.dwProcessId),
            process_handle=int(proc_info.hProcess),
            thread_handle=int(proc_info.hThread),
        )
    finally:
        for handle in handles:
            k32.CloseHandle(handle)


def resume(spawned: SpawnedProcess) -> None:
    """Resume a suspended process (call after it is assigned to a job)."""
    if spawned.thread_handle and IS_WINDOWS:  # pragma: no cover - Windows path
        kernel32().ResumeThread(spawned.thread_handle)


def terminate_process(spawned: SpawnedProcess, exit_code: int = 1) -> None:
    """Force-terminate a single process (used when job assignment failed)."""
    if spawned.process_handle and IS_WINDOWS:  # pragma: no cover - Windows path
        kernel32().TerminateProcess(spawned.process_handle, exit_code)


def gpu_lease(name: str = "studio-gpu"):
    """Hold a user-scoped byte lock. Windows releases it on process death."""
    import msvcrt

    handle = (Path.home() / f".{name}.lock").open("a+b")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as exc:
        handle.close()
        raise RuntimeError(f"{name} is already in use") from exc
    return handle


def default_child_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """A minimal, secret-free environment for child processes."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "COMSPEC": os.environ.get("COMSPEC", ""),
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
        "PATHEXT": os.environ.get("PATHEXT", ""),
        "USERNAME": os.environ.get("USERNAME", ""),
        "USERPROFILE": os.environ.get("USERPROFILE", ""),
        "PYTHONIOENCODING": "utf-8",
    }
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env


# ------------------------------------------------------------------ processes
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_SET_QUOTA = 0x0100
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class PROCESSENTRY32(ctypes.Structure):
    """One entry of a ToolHelp process snapshot."""

    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_char * 260),
    ]


def list_child_pids(parent_pid: int) -> list[int]:
    """The direct children of a process (Windows only).

    Uses the ToolHelp snapshot API, which needs no external tool.  On a
    non-Windows host an empty list is returned.
    """
    if not IS_WINDOWS:
        return []
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snapshot or snapshot == INVALID_HANDLE_VALUE:
            return []
        try:
            entry = PROCESSENTRY32()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
            children: list[int] = []
            if not kernel32.Process32First(snapshot, ctypes.byref(entry)):
                return []
            while True:
                if int(entry.th32ParentProcessID) == int(parent_pid):
                    children.append(int(entry.th32ProcessID))
                if not kernel32.Process32Next(snapshot, ctypes.byref(entry)):
                    break
            return children
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:  # noqa: BLE001 - the snapshot is best effort
        return []


def open_process_handle(pid: int) -> int:
    """Open a process handle (Windows only).  Returns 0 when unavailable."""
    if not IS_WINDOWS:
        return 0
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA | PROCESS_TERMINATE,
            False,
            int(pid),
        )
        return int(handle) if handle else 0
    except Exception:  # noqa: BLE001 - best effort
        return 0


def close_process_handle(handle: int) -> None:
    """Close a process handle opened by :func:`open_process_handle`."""
    if not handle or not IS_WINDOWS:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - best effort
        pass


def assign_process_to_job(job: WindowsJobObject, pid: int) -> bool:
    """Attach a process (by PID) to a job object.

    Returns ``True`` when the process was attached.  The call is best
    effort: a process that is already in a job, or a handle that cannot be
    opened, simply returns ``False``.
    """
    handle = open_process_handle(pid)
    if not handle:
        return False
    try:
        job.assign(handle)
        return True
    except OSError:
        return False
    finally:
        close_process_handle(handle)
