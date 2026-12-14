"""Real-time CPU telemetry collector using direct Linux /proc/stat and cached hwmon/cpufreq sysfs."""

from __future__ import annotations

import os
import time
from collections import deque
from pathlib import Path
from typing import Optional

import psutil

from void_monitor.models import CpuMetrics

_CPU_TEMP_SENSORS = (
    "coretemp",
    "k10temp",
    "zenpower",
    "cpu_thermal",
    "soc_thermal",
    "x86_pkg_temp",
    "acpitz",
)

_MIN_VALID_TEMP_C = 0.5
_MAX_VALID_TEMP_C = 140.0


def compute_cpu_delta_percent(
    prev: tuple[int, int], curr: tuple[int, int]
) -> Optional[float]:
    """Compute exact CPU utilization % from two (total_jiffies, idle_jiffies) /proc/stat samples.

    Returns None when counters did not advance or wrapped backwards.
    Tolerates minor Linux NO_HZ kernel iowait 1-2 jiffy non-monotonicity while rejecting resets.
    """
    d_total = curr[0] - prev[0]
    d_idle = curr[1] - prev[1]
    if d_total <= 0:
        return None
    if d_idle < 0:
        # Linux NO_HZ kernels may occasionally report iowait 1-2 jiffies lower on wake-up;
        # large negative idle deltas indicate inconsistent/corrupt counters.
        if -d_idle <= max(4, d_total // 4):
            d_idle = 0
        else:
            return None
    busy = max(0, d_total - d_idle)
    return max(0.0, min(100.0, (busy / d_total) * 100.0))


def read_proc_stat_counters(
    stat_path: Path = Path("/proc/stat"),
) -> tuple[Optional[tuple[int, int]], list[tuple[int, int]]]:
    """Read (total_jiffies, idle_plus_iowait_jiffies) for aggregate CPU and each logical core.

    Linux /proc/stat fields (fs/proc/stat.c):
        0:user, 1:nice, 2:system, 3:idle, 4:iowait, 5:irq, 6:softirq, 7:steal, 8:guest, 9:guest_nice
    Per kernel accounting, `user` already includes `guest` and `nice` already includes `guest_nice`,
    so only columns 0..7 (`vals[:8]`) must be summed to prevent double-counting KVM/QEMU guest time.
    """
    agg: Optional[tuple[int, int]] = None
    cores: list[tuple[int, int]] = []
    try:
        text = stat_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None, []

    for line in text.splitlines():
        if not line.startswith("cpu"):
            if agg is not None:
                break
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            vals = [int(x) for x in parts[1:]]
        except ValueError:
            continue
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals[:8])
        if parts[0] == "cpu":
            agg = (total, idle)
        elif parts[0][3:].isdigit():
            cores.append((total, idle))
    return agg, cores


def _discover_cpu_temp_file() -> Optional[Path]:
    """Locate the highest-priority valid CPU temperature sysfs file once at startup."""
    hwmon_root = Path("/sys/class/hwmon")
    if not hwmon_root.is_dir():
        return None

    by_sensor: dict[str, list[Path]] = {}
    for hwmon in sorted(hwmon_root.iterdir()):
        name_file = hwmon / "name"
        if not name_file.is_file():
            continue
        try:
            sensor_name = name_file.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            continue
        if sensor_name in _CPU_TEMP_SENSORS:
            by_sensor.setdefault(sensor_name, []).append(hwmon)

    for sensor_name in _CPU_TEMP_SENSORS:
        for hwmon in by_sensor.get(sensor_name, []):
            # Prefer Package / Tctl / Tdie label if present
            inputs = sorted(hwmon.glob("temp*_input"))
            preferred: list[Path] = []
            fallback: list[Path] = []
            for inp in inputs:
                try:
                    millic = int(inp.read_text(encoding="utf-8").strip())
                    temp_c = millic / 1000.0
                except (OSError, ValueError):
                    continue
                if not (_MIN_VALID_TEMP_C <= temp_c <= _MAX_VALID_TEMP_C):
                    continue
                lbl_file = inp.with_name(inp.name.replace("_input", "_label"))
                lbl = ""
                if lbl_file.is_file():
                    try:
                        lbl = lbl_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
                    except OSError:
                        lbl = ""
                if any(k in lbl for k in ("package", "tctl", "tdie", "cpu")):
                    preferred.append(inp)
                else:
                    fallback.append(inp)
            if preferred:
                return preferred[0]
            if fallback:
                return fallback[0]
    return None


def _discover_cpufreq_files() -> tuple[list[Path], Optional[float], Optional[float]]:
    """Cache per-core scaling_cur_freq sysfs files plus static min/max MHz bounds."""
    cpu_root = Path("/sys/devices/system/cpu")
    cur_files: list[Path] = []
    min_mhz: Optional[float] = None
    max_mhz: Optional[float] = None

    if cpu_root.is_dir():
        for entry in sorted(cpu_root.iterdir()):
            name = entry.name
            if not (name.startswith("cpu") and name[3:].isdigit()):
                continue
            cur = entry / "cpufreq" / "scaling_cur_freq"
            if cur.is_file():
                cur_files.append(cur)
        if cur_files:
            base = cur_files[0].parent
            for fname, is_max in (("cpuinfo_min_freq", False), ("cpuinfo_max_freq", True)):
                f = base / fname
                if f.is_file():
                    try:
                        mhz = int(f.read_text(encoding="utf-8").strip()) / 1000.0
                        if is_max:
                            max_mhz = mhz
                        else:
                            min_mhz = mhz
                    except (OSError, ValueError):
                        pass
    return cur_files, min_mhz, max_mhz


class CpuCollector:
    """Collects fast, accurate, non-blocking Linux CPU metrics with cached sysfs handles."""

    def __init__(self, history_length: int = 60) -> None:
        self._history: deque[float] = deque(maxlen=max(10, history_length))
        self._physical_cores = psutil.cpu_count(logical=False) or 1
        self._logical_cores = psutil.cpu_count(logical=True) or 1
        self._temp_file = _discover_cpu_temp_file()
        self._freq_files, self._freq_min_mhz, self._freq_max_mhz = _discover_cpufreq_files()

        # Prime kernel /proc/stat baseline
        self._prev_agg, self._prev_cores = read_proc_stat_counters()
        self._prev_time = time.monotonic()
        self._last_total = 0.0
        self._last_per_core = [0.0] * self._logical_cores

    def _read_temp(self) -> Optional[float]:
        if self._temp_file is not None:
            try:
                temp_c = int(self._temp_file.read_text(encoding="utf-8").strip()) / 1000.0
                if _MIN_VALID_TEMP_C <= temp_c <= _MAX_VALID_TEMP_C:
                    return temp_c
            except (OSError, ValueError):
                pass
        return None

    def _read_freq_mhz(self) -> Optional[float]:
        if self._freq_files:
            vals: list[float] = []
            for f in self._freq_files:
                try:
                    khz = int(f.read_text(encoding="utf-8").strip())
                    if khz > 0:
                        vals.append(khz / 1000.0)
                except (OSError, ValueError):
                    continue
            if vals:
                return sum(vals) / len(vals)
        try:
            freq = psutil.cpu_freq(percpu=False)
            if freq and freq.current and freq.current > 0:
                return float(freq.current)
        except Exception:
            pass
        return None

    def collect(self) -> CpuMetrics:
        now = time.monotonic()
        dt = now - self._prev_time
        agg, cores = read_proc_stat_counters()

        total = self._last_total
        per_core = list(self._last_per_core)

        # Require a valid delta interval (>= 40ms) to avoid noisy zero/spike first readings
        if agg is not None and self._prev_agg is not None and dt >= 0.04:
            agg_pct = compute_cpu_delta_percent(self._prev_agg, agg)
            if agg_pct is not None:
                total = agg_pct
            if cores and len(cores) == len(self._prev_cores):
                new_cores: list[float] = []
                for idx, (prev_c, curr_c) in enumerate(zip(self._prev_cores, cores)):
                    pct = compute_cpu_delta_percent(prev_c, curr_c)
                    fallback = self._last_per_core[idx] if idx < len(self._last_per_core) else 0.0
                    new_cores.append(pct if pct is not None else fallback)
                per_core = new_cores
            self._prev_agg = agg
            self._prev_cores = cores
            self._prev_time = now
            self._last_total = total
            self._last_per_core = per_core
            self._history.append(total)
        elif agg is not None and self._prev_agg is None:
            self._prev_agg = agg
            self._prev_cores = cores
            self._prev_time = now

        cur_mhz = self._read_freq_mhz()
        temp_c = self._read_temp()
        try:
            load1, load5, load15 = os.getloadavg()
        except OSError:
            load1, load5, load15 = (0.0, 0.0, 0.0)

        return CpuMetrics(
            total_percent=total,
            per_core_percent=per_core,
            freq_current_mhz=cur_mhz,
            freq_min_mhz=self._freq_min_mhz,
            freq_max_mhz=self._freq_max_mhz,
            temperature_c=temp_c,
            load_avg=(load1, load5, load15),
            physical_cores=self._physical_cores,
            logical_cores=self._logical_cores,
            history=list(self._history),
        )
