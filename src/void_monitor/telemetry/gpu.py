"""Real-time multi-vendor Linux GPU telemetry collector (NVIDIA NVML, AMD sysfs, Intel DRM/i915)."""

from __future__ import annotations

import re
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

from void_monitor.models import GpuMetrics

_VENDOR_NVIDIA = "0x10de"
_VENDOR_AMD = "0x1002"
_VENDOR_INTEL = "0x8086"


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None


def _read_int(path: Path) -> Optional[int]:
    txt = _read_text(path)
    if txt is None:
        return None
    try:
        return int(txt, 0)
    except ValueError:
        return None


def _read_pci_gpu_name(pci_slot: Optional[str], fallback: str) -> str:
    """Resolve human-readable GPU model name via lspci once during initialization."""
    if not pci_slot:
        return fallback
    try:
        proc = subprocess.run(
            ["lspci", "-s", pci_slot],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            line = proc.stdout.strip().splitlines()[0]
            # Example: "00:02.0 VGA compatible controller: Intel Corporation HD Graphics 620 (rev 02)"
            if ": " in line:
                model = line.split(": ", 1)[1]
                model = re.sub(r"\s*\(rev [0-9a-fA-F]+\)\s*$", "", model)
                model = model.replace("Intel Corporation ", "Intel ")
                model = model.replace("Advanced Micro Devices, Inc. ", "AMD ")
                model = model.replace("NVIDIA Corporation ", "NVIDIA ")
                model = re.sub(r"^(Intel|AMD|NVIDIA)\s+\1\b", r"\1", model, flags=re.IGNORECASE)
                return model.strip()
    except Exception:
        pass
    return fallback


def _read_intel_rc6_ms(card: Path) -> Optional[int]:
    """Read Intel i915/multi-GT RC6 idle residency counter in milliseconds."""
    rc6 = _read_int(card / "power" / "rc6_residency_ms")
    if rc6 is None:
        rc6 = _read_int(card / "gt" / "gt0" / "rc6_residency_ms")
    return rc6


def _read_drm_hwmon_temp(device_dir: Path) -> Optional[float]:
    hwmon_dir = device_dir / "hwmon"
    if not hwmon_dir.is_dir():
        return None
    for hm in sorted(hwmon_dir.iterdir()):
        temp_file = hm / "temp1_input"
        val = _read_int(temp_file)
        if val is not None:
            temp_c = val / 1000.0
            if 0.5 <= temp_c <= 140.0:
                return temp_c
    return None


class GpuCollector:
    """Auto-detects NVIDIA, AMD, or Intel GPU and collects real telemetry."""

    def __init__(self, history_length: int = 60) -> None:
        self._history: deque[float] = deque(maxlen=max(10, history_length))
        self._backend: str = "none"
        self._vendor: str = "N/A"
        self._name: str = "N/A"
        self._card_dir: Optional[Path] = None
        self._nvml: Any = None
        self._nvml_handle: Any = None
        self._nvml_last_util_ts: int = 0
        self._prev_rc6_ms: Optional[int] = None
        self._prev_rc6_time: Optional[float] = None
        self._detect()

    def _detect(self) -> None:
        # 1. Try NVIDIA NVML first
        if self._try_init_nvml():
            return

        # 2. Scan Linux DRM cards (/sys/class/drm/card*)
        drm_root = Path("/sys/class/drm")
        if not drm_root.is_dir():
            return

        cards = sorted(
            p for p in drm_root.iterdir() if re.fullmatch(r"card\d+", p.name)
        )
        for card in cards:
            dev = card / "device"
            vendor = (_read_text(dev / "vendor") or "").lower()
            uevent = _read_text(dev / "uevent") or ""
            pci_slot = None
            for line in uevent.splitlines():
                if line.startswith("PCI_SLOT_NAME="):
                    pci_slot = line.split("=", 1)[1].strip()
                    break

            if vendor == _VENDOR_AMD:
                self._backend = "amd_sysfs"
                self._vendor = "AMD"
                self._card_dir = card
                self._name = _read_pci_gpu_name(pci_slot, "AMD GPU")
                return

            if vendor == _VENDOR_INTEL:
                self._backend = "intel_drm"
                self._vendor = "Intel"
                self._card_dir = card
                self._name = _read_pci_gpu_name(pci_slot, "Intel GPU")
                # Prime Intel RC6 residency baseline
                rc6 = _read_intel_rc6_ms(card)
                if rc6 is not None:
                    self._prev_rc6_ms = rc6
                    self._prev_rc6_time = time.monotonic()
                return

            if vendor == _VENDOR_NVIDIA:
                # NVIDIA card present without loaded NVML driver
                self._backend = "drm_generic"
                self._vendor = "NVIDIA"
                self._card_dir = card
                self._name = _read_pci_gpu_name(pci_slot, "NVIDIA GPU")
                return

    def _try_init_nvml(self) -> bool:
        try:
            import pynvml  # type: ignore[import-untyped]

            pynvml.nvmlInit()
            count = pynvml.nvmlDeviceGetCount()
            if count <= 0:
                pynvml.nvmlShutdown()
                return False
            handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            raw_name = pynvml.nvmlDeviceGetName(handle)
            name = raw_name.decode("utf-8", errors="ignore") if isinstance(raw_name, bytes) else str(raw_name)
            self._nvml = pynvml
            self._nvml_handle = handle
            self._backend = "nvidia_nvml"
            self._vendor = "NVIDIA"
            self._name = name
            return True
        except Exception:
            return False

    def close(self) -> None:
        if self._nvml is not None:
            try:
                self._nvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml = None
            self._nvml_handle = None

    def collect(self) -> GpuMetrics:
        if self._backend == "nvidia_nvml":
            return self._collect_nvml()
        if self._backend == "amd_sysfs":
            return self._collect_amd()
        if self._backend == "intel_drm":
            return self._collect_intel()
        if self._backend == "drm_generic":
            return self._collect_generic_drm()
        return GpuMetrics(available=False, vendor="N/A", name="N/A", backend="none")

    def _collect_nvml(self) -> GpuMetrics:
        nvml = self._nvml
        handle = self._nvml_handle
        util_pct: Optional[float] = None
        temp_c: Optional[float] = None
        vram_used: Optional[int] = None
        vram_total: Optional[int] = None
        freq_cur: Optional[float] = None
        freq_max: Optional[float] = None
        per_proc_gpu: dict[int, float] = {}
        per_proc_vram: dict[int, int] = {}

        try:
            rates = nvml.nvmlDeviceGetUtilizationRates(handle)
            util_pct = float(rates.gpu)
        except Exception:
            pass

        try:
            temp_c = float(nvml.nvmlDeviceGetTemperature(handle, nvml.NVML_TEMPERATURE_GPU))
        except Exception:
            pass

        try:
            mem = nvml.nvmlDeviceGetMemoryInfo(handle)
            vram_used = int(mem.used)
            vram_total = int(mem.total)
        except Exception:
            pass

        try:
            freq_cur = float(nvml.nvmlDeviceGetClockInfo(handle, nvml.NVML_CLOCK_GRAPHICS))
            freq_max = float(nvml.nvmlDeviceGetMaxClockInfo(handle, nvml.NVML_CLOCK_GRAPHICS))
        except Exception:
            pass

        # Per-process VRAM
        for fn_name in ("nvmlDeviceGetComputeRunningProcesses", "nvmlDeviceGetGraphicsRunningProcesses"):
            fn = getattr(nvml, fn_name, None)
            if fn is None:
                continue
            try:
                for p in fn(handle):
                    pid = int(p.pid)
                    used = int(getattr(p, "usedGpuMemory", 0) or 0)
                    if used > 0:
                        per_proc_vram[pid] = max(per_proc_vram.get(pid, 0), used)
            except Exception:
                pass

        # Per-process GPU utilization %
        try:
            samples = nvml.nvmlDeviceGetProcessUtilization(handle, self._nvml_last_util_ts)
            max_ts = self._nvml_last_util_ts
            for s in samples:
                ts = int(getattr(s, "timeStamp", 0))
                if ts > max_ts:
                    max_ts = ts
                pid = int(s.pid)
                sm = float(getattr(s, "smUtil", 0) or 0)
                per_proc_gpu[pid] = max(per_proc_gpu.get(pid, 0.0), sm)
            self._nvml_last_util_ts = max_ts
        except Exception:
            pass

        if util_pct is not None:
            self._history.append(util_pct)

        return GpuMetrics(
            available=True,
            vendor=self._vendor,
            name=self._name,
            backend=self._backend,
            utilization_percent=util_pct,
            temperature_c=temp_c,
            vram_used_bytes=vram_used,
            vram_total_bytes=vram_total,
            freq_current_mhz=freq_cur,
            freq_max_mhz=freq_max,
            per_process_gpu=per_proc_gpu,
            per_process_vram=per_proc_vram,
            history=list(self._history),
        )

    def _collect_amd(self) -> GpuMetrics:
        assert self._card_dir is not None
        dev = self._card_dir / "device"

        busy = _read_int(dev / "gpu_busy_percent")
        util_pct = float(max(0, min(100, busy))) if busy is not None else None
        vram_used = _read_int(dev / "mem_info_vram_used")
        vram_total = _read_int(dev / "mem_info_vram_total")
        temp_c = _read_drm_hwmon_temp(dev)

        freq_cur: Optional[float] = None
        dpm = _read_text(dev / "pp_dpm_sclk")
        if dpm:
            for line in dpm.splitlines():
                if "*" in line:
                    m = re.search(r"(\d+)\s*Mhz", line, re.IGNORECASE)
                    if m:
                        freq_cur = float(m.group(1))
                        break

        if util_pct is not None:
            self._history.append(util_pct)

        return GpuMetrics(
            available=True,
            vendor=self._vendor,
            name=self._name,
            backend=self._backend,
            utilization_percent=util_pct,
            temperature_c=temp_c,
            vram_used_bytes=vram_used,
            vram_total_bytes=vram_total,
            freq_current_mhz=freq_cur,
            freq_max_mhz=None,
            history=list(self._history),
        )

    def _collect_intel(self) -> GpuMetrics:
        assert self._card_dir is not None
        card = self._card_dir
        dev = card / "device"

        # Frequency (classic i915 sysfs or Xe sysfs; preserve 0 MHz gated state without extra syscalls)
        freq_act = _read_int(card / "gt_act_freq_mhz")
        if freq_act is None:
            freq_act = _read_int(dev / "tile0" / "gt0" / "freq0" / "act_freq")
        freq_max = _read_int(card / "gt_max_freq_mhz")
        if freq_max is None:
            freq_max = _read_int(dev / "tile0" / "gt0" / "freq0" / "max_freq")

        # Real active utilization from hardware RC6 residency delta (100% - idle%).
        # Never approximate utilization from clock frequency ratios; report None (N/A) if unavailable.
        util_pct: Optional[float] = None
        rc6_now = _read_intel_rc6_ms(card)
        now = time.monotonic()
        if rc6_now is not None:
            if self._prev_rc6_ms is not None and self._prev_rc6_time is not None:
                dt_ms = (now - self._prev_rc6_time) * 1000.0
                if dt_ms >= 50.0 and rc6_now >= self._prev_rc6_ms:
                    d_rc6 = rc6_now - self._prev_rc6_ms
                    idle_ratio = min(1.0, max(0.0, d_rc6 / dt_ms))
                    util_pct = (1.0 - idle_ratio) * 100.0
            self._prev_rc6_ms = rc6_now
            self._prev_rc6_time = now

        # Dedicated VRAM (only discrete Intel Arc exposes lmem_*; iGPUs use shared RAM -> None/N/A)
        vram_total = _read_int(dev / "lmem_total_bytes")
        vram_used = _read_int(dev / "lmem_used_bytes")
        temp_c = _read_drm_hwmon_temp(dev)

        if util_pct is not None:
            self._history.append(util_pct)

        return GpuMetrics(
            available=True,
            vendor=self._vendor,
            name=self._name,
            backend=self._backend,
            utilization_percent=util_pct,
            temperature_c=temp_c,
            vram_used_bytes=vram_used,
            vram_total_bytes=vram_total,
            freq_current_mhz=float(freq_act) if freq_act is not None else None,
            freq_max_mhz=float(freq_max) if freq_max is not None else None,
            history=list(self._history),
        )

    def _collect_generic_drm(self) -> GpuMetrics:
        assert self._card_dir is not None
        temp_c = _read_drm_hwmon_temp(self._card_dir / "device")
        return GpuMetrics(
            available=True,
            vendor=self._vendor,
            name=self._name,
            backend=self._backend,
            utilization_percent=None,
            temperature_c=temp_c,
            history=list(self._history),
        )
