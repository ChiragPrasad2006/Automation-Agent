"""Join the parent-owned Windows job before a stdio server can spawn children."""

import ctypes
import shutil
import subprocess
import sys
from ctypes import wintypes


def main(job_name: str, command: str, *args: str) -> int:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenJobObjectW.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.OpenJobObjectW(1, False, job_name)  # JOB_OBJECT_ASSIGN_PROCESS
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel.AssignProcessToJobObject(
            job, wintypes.HANDLE(-1)
        ):  # current process
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        # Only the backend may keep this job alive.
        kernel.CloseHandle(job)
    executable = shutil.which(command) or command
    return subprocess.call(
        [executable, *args],
        stdin=sys.stdin,
        stdout=sys.stdout,
        stderr=sys.stderr,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
