"""Best-effort local resource figures for the status bar. No third-party dependency."""

from __future__ import annotations

import ctypes
import shutil
import sys
from pathlib import Path
from typing import Any


def disk(path: Path) -> dict[str, int] | None:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return {"total": usage.total, "free": usage.free}


def memory() -> dict[str, int] | None:
    try:
        if sys.platform == "win32":
            class _Status(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = _Status()
            status.dwLength = ctypes.sizeof(_Status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return None
            return {"total": int(status.ullTotalPhys), "available": int(status.ullAvailPhys)}
        values: dict[str, int] = {}
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    values[key] = int(rest.split()[0]) * 1024
        if len(values) == 2:
            return {"total": values["MemTotal"], "available": values["MemAvailable"]}
    except (OSError, ValueError, AttributeError):
        pass
    return None


def snapshot(data_dir: Path) -> dict[str, Any]:
    return {"disk": disk(data_dir), "memory": memory()}
