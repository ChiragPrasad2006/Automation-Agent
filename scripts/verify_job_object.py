"""Manual verification: Windows Job Object kill-on-close behaviour.

Run with:  D:\\MLops\\.venv\\Scripts\\python.exe scripts\\verify_job_object.py
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from backend.providers.llama_manager import IS_WINDOWS, JobObject  # noqa: E402


def process_alive(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    alive = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    kernel32.CloseHandle(handle)
    return alive


def main() -> int:
    if not IS_WINDOWS:
        print("SKIP: Job Object is Windows-only")
        return 0

    python = sys.executable
    child = subprocess.Popen(
        [python, "-c", "import time; time.sleep(300)"],
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    print(f"spawned child pid={child.pid}")
    time.sleep(1.0)
    if not process_alive(child.pid):
        print("FAIL: child was not running")
        return 1
    print("PASS: child is running before job assignment")

    job = JobObject()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(
        0x001F0FFF, False, child.pid
    )  # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_INFORMATION
    if not handle:
        print(f"FAIL: OpenProcess failed: {ctypes.get_last_error()}")
        job.close()
        return 1
    try:
        job.assign(handle)
    finally:
        kernel32.CloseHandle(handle)
    print("PASS: child assigned to the job object")

    job.close()  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE must terminate the child
    print("closed the job handle (kill-on-close should fire)")
    time.sleep(1.5)

    if process_alive(child.pid):
        print(f"FAIL: child pid={child.pid} survived the job close")
        subprocess.run(["taskkill", "/F", "/PID", str(child.pid)], capture_output=True)
        return 1

    print(f"PASS: child pid={child.pid} was killed by the job object")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
