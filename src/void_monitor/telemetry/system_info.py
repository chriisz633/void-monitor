"""Static and uptime Linux system information reader."""

from __future__ import annotations

import platform
import socket
import time
from pathlib import Path

import psutil

from void_monitor.models import SystemInfo


def _read_os_pretty_name() -> str:
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        try:
            data: dict[str, str] = {}
            for line in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip().strip('"').strip("'")
            if data.get("PRETTY_NAME"):
                return data["PRETTY_NAME"]
            if data.get("NAME"):
                ver = data.get("VERSION_ID", "")
                return f"{data['NAME']} {ver}".strip()
        except OSError:
            pass
    return f"{platform.system()} {platform.release()}"


class SystemInfoCollector:
    """Collects OS name, kernel version, hostname, and live uptime."""

    def __init__(self) -> None:
        self._hostname = socket.gethostname()
        self._os_name = _read_os_pretty_name()
        self._kernel = platform.release()
        self._arch = platform.machine()
        self._boot_time = float(psutil.boot_time())

    def collect(self) -> SystemInfo:
        uptime = max(0.0, time.time() - self._boot_time)
        return SystemInfo(
            hostname=self._hostname,
            os_name=self._os_name,
            kernel=self._kernel,
            architecture=self._arch,
            uptime_seconds=uptime,
            boot_time=self._boot_time,
        )
