"""Real-time Disk capacity, per-device I/O throughput, and cached hwmon temperature collector."""

from __future__ import annotations

import os
import re
import time
from collections import deque
from pathlib import Path
from typing import Optional

import psutil

from void_monitor.models import DiskMetrics, DiskPartitionInfo

_IGNORED_FSTYPES = frozenset(
    {
        "squashfs",
        "tmpfs",
        "devtmpfs",
        "overlay",
        "proc",
        "sysfs",
        "cgroup",
        "cgroup2",
        "fuse.portal",
        "fuse.gvfsd-fuse",
        "autofs",
        "debugfs",
        "tracefs",
    }
)

_VIRTUAL_DISK_PREFIXES = (
    "loop",
    "ram",
    "zram",
    "brd",
    "sr",
    "scd",
    "fd",
    "dm-",
    "md",
    "zd",
    "nbd",
    "drbd",
    "bcache",
)

_PART_OR_SUBDEV_PATTERNS = (
    re.compile(r"^nvme\d+n\d+p\d+$"),
    re.compile(r"^nvme\d+c\d+n\d+"),  # hidden NVMe multipath controller path
    re.compile(r"^(sd|vd|hd|xvd)[a-z]+\d+$"),
    re.compile(r"^mmcblk\d+(p\d+|boot\d+|rpmb)$"),
    re.compile(r"^pmem\d+(p\d+|s)$"),
)

_WHOLE_DISK_PATTERNS = (
    re.compile(r"^nvme\d+n\d+$"),
    re.compile(r"^(sd|vd|hd|xvd)[a-z]+$"),
    re.compile(r"^mmcblk\d+$"),
    re.compile(r"^pmem\d+$"),
)


def is_whole_physical_disk(
    name: str, sys_block: Optional[Path] = Path("/sys/class/block")
) -> bool:
    """Return True only for whole physical/VM root disks (nvme0n1, sda, vda, mmcblk0).

    Excludes partitions, loop/ram/zram/optical devices, and stacked virtual block layers
    such as Device Mapper (`dm-*` for LVM & LUKS), software RAID (`md*`), and any sysfs
    block device backed by underlying `slaves/` so physical + virtual layers never double-count.
    """
    if not name or name.startswith(_VIRTUAL_DISK_PREFIXES):
        return False
    if any(pat.match(name) for pat in _PART_OR_SUBDEV_PATTERNS):
        return False

    dev_dir: Optional[Path] = None
    if sys_block is not None:
        candidate = sys_block / name
        if candidate.exists():
            dev_dir = candidate
            if (
                (dev_dir / "partition").exists()
                or (dev_dir / "dm").exists()
                or (dev_dir / "loop").exists()
                or (dev_dir / "md").exists()
            ):
                return False
            slaves_dir = dev_dir / "slaves"
            if slaves_dir.is_dir():
                try:
                    if any(slaves_dir.iterdir()):
                        return False
                except OSError:
                    pass
            try:
                if "/devices/virtual/block/" in os.path.realpath(dev_dir):
                    return False
            except OSError:
                pass

    if any(pat.match(name) for pat in _WHOLE_DISK_PATTERNS):
        return True
    if dev_dir is not None and (dev_dir / "device").exists():
        return True
    return False


def compute_disk_io_deltas(
    prev: dict[str, tuple[int, int, int, int, int]],
    curr: dict[str, tuple[int, int, int, int, int]],
    dt: float,
) -> tuple[float, float, float, float, Optional[float]]:
    """Compute aggregate read/write B/s, IOPS, and busy% safely across per-disk counters.

    Handles newly hot-plugged drives (seeded without lifetime spike) and counter resets (< 0).
    """
    if dt <= 1e-4:
        return (0.0, 0.0, 0.0, 0.0, None)

    r_bytes = w_bytes = r_cnt = w_cnt = busy_ms = 0
    has_busy = False
    for name, c in curr.items():
        p = prev.get(name)
        if p is None:
            # Newly attached disk: skip first delta to avoid lifetime-counter spike
            continue
        if c[0] >= p[0]:
            r_bytes += c[0] - p[0]
        if c[1] >= p[1]:
            w_bytes += c[1] - p[1]
        if c[2] >= p[2]:
            r_cnt += c[2] - p[2]
        if c[3] >= p[3]:
            w_cnt += c[3] - p[3]
        if c[4] >= p[4]:
            busy_ms += c[4] - p[4]
            has_busy = True

    io_active_pct: Optional[float] = None
    if has_busy and dt >= 0.05:
        io_active_pct = min(100.0, max(0.0, (busy_ms / (dt * 1000.0)) * 100.0))

    return (r_bytes / dt, w_bytes / dt, r_cnt / dt, w_cnt / dt, io_active_pct)


def _detect_disk_type_label() -> str:
    """Detect whether primary physical block device is NVMe, SSD, or HDD."""
    sys_block = Path("/sys/block")
    if not sys_block.is_dir():
        return "SSD/HDD"
    has_nvme = False
    has_ssd = False
    has_hdd = False
    for dev in sorted(sys_block.iterdir()):
        name = dev.name
        if not is_whole_physical_disk(name, sys_block=sys_block):
            continue
        if name.startswith("nvme"):
            has_nvme = True
        rot_file = dev / "queue" / "rotational"
        if rot_file.is_file():
            try:
                rot = rot_file.read_text(encoding="utf-8").strip()
                if rot == "0":
                    has_ssd = True
                elif rot == "1":
                    has_hdd = True
            except OSError:
                pass
    if has_nvme and has_hdd:
        return "NVMe/HDD"
    if has_nvme:
        return "NVMe SSD"
    if has_ssd and has_hdd:
        return "SSD/HDD"
    if has_ssd:
        return "SSD"
    if has_hdd:
        return "HDD"
    return "Disk"


def _discover_disk_temp_file() -> Optional[Path]:
    """Locate NVMe or SATA drive hwmon temperature file once at startup."""
    hwmon_root = Path("/sys/class/hwmon")
    if not hwmon_root.is_dir():
        return None
    for hwmon in sorted(hwmon_root.iterdir()):
        name_file = hwmon / "name"
        if not name_file.is_file():
            continue
        try:
            sensor_name = name_file.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        if sensor_name in ("nvme", "drivetemp"):
            temp_file = hwmon / "temp1_input"
            if temp_file.is_file():
                try:
                    temp_c = int(temp_file.read_text(encoding="utf-8").strip()) / 1000.0
                    if 0.5 <= temp_c <= 140.0:
                        return temp_file
                except (OSError, ValueError):
                    continue
    return None


class DiskCollector:
    """Collects filesystem capacity (5s cache) and real-time physical disk I/O throughput."""

    def __init__(self, history_length: int = 60, partition_refresh_interval: float = 5.0) -> None:
        self.disk_label = _detect_disk_type_label()
        self._history: deque[float] = deque(maxlen=max(10, history_length))
        self._temp_file = _discover_disk_temp_file()
        self._prev_per_disk = self._read_physical_io_per_disk()
        self._prev_time = time.monotonic()
        self._part_interval = max(1.0, partition_refresh_interval)
        self._last_part_time = 0.0
        self._cached_parts: tuple[int, int, int, float, list[DiskPartitionInfo]] = (0, 0, 0, 0.0, [])

    @staticmethod
    def _read_physical_io_per_disk() -> dict[str, tuple[int, int, int, int, int]]:
        """Read per-physical-disk (read_bytes, write_bytes, read_cnt, write_cnt, busy_ms)."""
        try:
            per_disk = psutil.disk_io_counters(perdisk=True) or {}
        except Exception:
            return {}
        out: dict[str, tuple[int, int, int, int, int]] = {}
        for name, stat in per_disk.items():
            if not is_whole_physical_disk(name):
                continue
            out[name] = (
                int(stat.read_bytes),
                int(stat.write_bytes),
                int(stat.read_count),
                int(stat.write_count),
                int(getattr(stat, "busy_time", 0) or 0),
            )
        return out

    def _read_temp(self) -> Optional[float]:
        if self._temp_file is not None:
            try:
                temp_c = int(self._temp_file.read_text(encoding="utf-8").strip()) / 1000.0
                if 0.5 <= temp_c <= 140.0:
                    return temp_c
            except (OSError, ValueError):
                pass
        return None

    def _refresh_partitions(self) -> tuple[int, int, int, float, list[DiskPartitionInfo]]:
        partitions: list[DiskPartitionInfo] = []
        seen_devices: set[str] = set()
        total_b = used_b = free_b = 0

        try:
            raw_parts = psutil.disk_partitions(all=False)
        except Exception:
            raw_parts = []

        for part in raw_parts:
            if part.fstype in _IGNORED_FSTYPES:
                continue
            if part.device.startswith("/dev/loop"):
                continue
            if part.mountpoint.startswith(("/snap/", "/boot/efi")):
                continue
            canonical_dev = (
                os.path.realpath(part.device) if part.device.startswith("/dev/") else part.device
            )
            if canonical_dev in seen_devices:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            if usage.total <= 0:
                continue
            seen_devices.add(canonical_dev)
            partitions.append(
                DiskPartitionInfo(
                    device=part.device,
                    mountpoint=part.mountpoint,
                    fstype=part.fstype,
                    total_bytes=int(usage.total),
                    used_bytes=int(usage.used),
                    free_bytes=int(usage.free),
                    percent=float(usage.percent),
                )
            )
            total_b += int(usage.total)
            used_b += int(usage.used)
            free_b += int(usage.free)

        used_pct = (used_b / total_b * 100.0) if total_b > 0 else 0.0
        for p in partitions:
            if p.mountpoint == "/":
                used_pct = p.percent
                break

        return (total_b, used_b, free_b, used_pct, partitions)

    def collect(self) -> DiskMetrics:
        now = time.monotonic()
        dt = max(1e-3, now - self._prev_time)
        curr_per_disk = self._read_physical_io_per_disk()

        read_bps, write_bps, read_iops, write_iops, io_active_pct = compute_disk_io_deltas(
            self._prev_per_disk, curr_per_disk, dt
        )
        self._prev_per_disk = curr_per_disk
        self._prev_time = now
        self._history.append((read_bps + write_bps) / 1024.0)

        if (now - self._last_part_time) >= self._part_interval or not self._cached_parts[4]:
            self._cached_parts = self._refresh_partitions()
            self._last_part_time = now

        total_b, used_b, free_b, used_pct, partitions = self._cached_parts

        return DiskMetrics(
            total_bytes=total_b,
            used_bytes=used_b,
            free_bytes=free_b,
            used_percent=used_pct,
            read_bytes_per_sec=read_bps,
            write_bytes_per_sec=write_bps,
            read_iops=read_iops,
            write_iops=write_iops,
            io_active_percent=io_active_pct,
            temperature_c=self._read_temp(),
            partitions=partitions,
            history=list(self._history),
        )
