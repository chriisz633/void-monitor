"""Linux drive & partition discovery with hardware SSD/HDD/NVMe classification."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

import psutil

from void_monitor.storage.models import DriveInfo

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
        "fuse.lxcfs",
        "autofs",
        "debugfs",
        "tracefs",
        "securityfs",
        "pstore",
        "efivarfs",
        "configfs",
        "hugetlbfs",
        "mqueue",
        "binfmt_misc",
    }
)


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None


def _lsblk_map() -> dict[str, dict[str, Any]]:
    """Query `lsblk -J` without shell for device parent, rotational flag, and model."""
    lsblk_bin = shutil.which("lsblk")
    if not lsblk_bin:
        return {}
    try:
        env = dict(os.environ, LC_ALL="C")
        proc = subprocess.run(
            [
                lsblk_bin,
                "-J",
                "-b",
                "-o",
                "NAME,KNAME,PKNAME,TYPE,ROTA,RM,MODEL",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
            env=env,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        data = json.loads(proc.stdout)
    except Exception:
        return {}

    flat: dict[str, dict[str, Any]] = {}

    def _walk(nodes: list[dict[str, Any]], root_model: str = "") -> None:
        for node in nodes:
            model = (node.get("model") or root_model or "").strip()
            kname = str(node.get("kname") or node.get("name") or "")
            if kname:
                flat[kname] = {**node, "_root_model": model}
            children = node.get("children")
            if isinstance(children, list):
                _walk(children, model)

    _walk(data.get("blockdevices", []))
    return flat


def _base_disk_from_name(kname: str) -> str:
    """Derive base disk name when partition suffixes are present."""
    for pat in (
        re.compile(r"^(nvme\d+n\d+)p\d+$"),
        re.compile(r"^(mmcblk\d+)p\d+$"),
        re.compile(r"^((?:sd|vd|hd|xvd)[a-z]+)\d+$"),
    ):
        m = pat.match(kname)
        if m:
            return m.group(1)
    return kname


def _resolve_sysfs_hardware(
    kname: str,
    sys_block: Path = Path("/sys/class/block"),
) -> tuple[str, str, bool]:
    """Walk sysfs slaves/ancestors to determine (drive_type, model, removable)."""
    seen: set[str] = set()
    cur = kname

    for _ in range(6):
        if not cur or cur in seen:
            break
        seen.add(cur)
        dev_dir = sys_block / cur

        if (dev_dir / "partition").exists():
            # Parent disk in sysfs hierarchy via realpath
            try:
                parent_name = Path(os.path.realpath(dev_dir)).parent.name
                if parent_name and parent_name != "block" and (sys_block / parent_name).exists():
                    cur = parent_name
                    continue
            except OSError:
                pass
            base = _base_disk_from_name(cur)
            if base != cur and (sys_block / base).exists():
                cur = base
                continue

        slaves_dir = dev_dir / "slaves"
        if slaves_dir.is_dir():
            try:
                slaves = sorted(p.name for p in slaves_dir.iterdir())
            except OSError:
                slaves = []
            if slaves:
                cur = slaves[0]
                continue

        # Reached base block device
        model = _read_text(dev_dir / "device" / "model") or ""
        rot = _read_text(dev_dir / "queue" / "rotational")
        rem = (_read_text(dev_dir / "removable") or "0") == "1"

        if cur.startswith(("loop", "ram", "zram")):
            return ("Virtuell", model or cur, rem)
        if cur.startswith("nvme"):
            return ("NVMe SSD", model or "NVMe", rem)
        if rot == "0":
            return ("SSD", model or cur, rem)
        if rot == "1":
            return ("HDD", model or cur, rem)
        try:
            if "/devices/virtual/block/" in os.path.realpath(dev_dir):
                return ("Virtuell", model or cur, rem)
        except OSError:
            pass
        return ("Unbekannt", model or cur, rem)

    if kname.startswith("nvme"):
        return ("NVMe SSD", "NVMe", False)
    return ("Unbekannt", kname, False)


def list_drives(
    sys_block: Path = Path("/sys/class/block"),
    use_lsblk: bool = True,
) -> list[DriveInfo]:
    """List mounted filesystems/partitions with capacity and SSD/HDD/NVMe classification."""
    lsblk = _lsblk_map() if use_lsblk else {}
    drives: list[DriveInfo] = []
    seen_canonical: set[str] = set()

    try:
        raw_parts = psutil.disk_partitions(all=False)
    except Exception:
        return []

    for part in raw_parts:
        if part.fstype in _IGNORED_FSTYPES:
            continue
        if part.device.startswith("/dev/loop"):
            continue
        if part.mountpoint.startswith("/snap/"):
            continue

        canonical = (
            os.path.realpath(part.device) if part.device.startswith("/dev/") else part.device
        )
        # Keep primary mount if same block device is bind-mounted repeatedly
        if canonical in seen_canonical:
            continue

        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        if usage.total <= 0:
            continue
        seen_canonical.add(canonical)

        kname = Path(canonical).name if canonical.startswith("/dev/") else Path(part.device).name
        drive_type, model, removable = _resolve_sysfs_hardware(kname, sys_block=sys_block)

        # Supplement model/rotational/removable from lsblk when sysfs lacks detail (e.g. LVM/LUKS)
        info = lsblk.get(kname)
        if info:
            if not model or model == kname:
                model = str(info.get("_root_model") or info.get("model") or model).strip()
            if not removable and info.get("rm") is True:
                removable = True
            if drive_type == "Unbekannt":
                if str(info.get("name", "")).startswith("nvme") or str(info.get("pkname", "")).startswith("nvme"):
                    drive_type = "NVMe SSD"
                elif info.get("rota") is False:
                    drive_type = "SSD"
                elif info.get("rota") is True:
                    drive_type = "HDD"

        opts = {o.strip().lower() for o in (part.opts or "").split(",") if o.strip()}
        drives.append(
            DriveInfo(
                device=part.device,
                name=Path(part.device).name or part.device,
                model=model or kname or "Datenträger",
                mountpoint=part.mountpoint,
                fstype=part.fstype or "N/A",
                total_bytes=int(usage.total),
                used_bytes=int(usage.used),
                free_bytes=int(usage.free),
                used_percent=float(usage.percent),
                drive_type=drive_type,
                is_read_only=("ro" in opts),
                is_removable=removable,
            )
        )

    def _sort_key(d: DriveInfo) -> tuple[int, int, str]:
        if d.mountpoint == "/":
            return (0, -d.total_bytes, d.mountpoint)
        if d.mountpoint == "/home":
            return (1, -d.total_bytes, d.mountpoint)
        return (2, -d.total_bytes, d.mountpoint)

    drives.sort(key=_sort_key)
    return drives
