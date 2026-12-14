"""TOML configuration loader for VOID System Monitor."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]


DEFAULT_CONFIG_PATH = Path.home() / ".config" / "void-monitor" / "config.toml"


@dataclass
class GeneralConfig:
    refresh_interval: float = 1.0
    history_length: int = 60
    service_refresh_interval: float = 5.0
    maximize_hint: bool = False


@dataclass
class ProcessConfig:
    default_sort: str = "cpu"
    sort_descending: bool = True
    show_kernel_threads: bool = False
    max_rows: int = 0


@dataclass
class ServiceConfig:
    default_scope: str = "system"
    elevation: str = "auto"


@dataclass
class ThresholdConfig:
    cpu_warn: float = 70.0
    cpu_crit: float = 90.0
    ram_warn: float = 75.0
    ram_crit: float = 90.0
    gpu_warn: float = 75.0
    gpu_crit: float = 90.0
    temp_warn: float = 75.0
    temp_crit: float = 88.0


@dataclass
class VoidConfig:
    general: GeneralConfig = field(default_factory=GeneralConfig)
    process: ProcessConfig = field(default_factory=ProcessConfig)
    services: ServiceConfig = field(default_factory=ServiceConfig)
    thresholds: ThresholdConfig = field(default_factory=ThresholdConfig)


def _clamp_float(value: Any, default: float, min_val: float, max_val: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return max(min_val, min(max_val, num))


def _clamp_int(value: Any, default: int, min_val: int, max_val: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(min_val, min(max_val, num))


def load_config(config_path: Path | None = None) -> VoidConfig:
    """Load TOML config from user path (or bundled default), gracefully falling back on errors."""
    cfg = VoidConfig()
    candidates: list[Path] = []

    project_default = Path(__file__).resolve().parents[2] / "config" / "default.toml"
    if project_default.is_file():
        candidates.append(project_default)

    user_path = config_path if config_path is not None else DEFAULT_CONFIG_PATH
    if user_path.is_file():
        candidates.append(user_path)

    merged: dict[str, dict[str, Any]] = {}
    for path in candidates:
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for section, values in data.items():
            if isinstance(values, dict):
                merged.setdefault(section, {}).update(values)

    gen = merged.get("general", {})
    cfg.general.refresh_interval = _clamp_float(
        gen.get("refresh_interval"), cfg.general.refresh_interval, 0.25, 30.0
    )
    cfg.general.history_length = _clamp_int(
        gen.get("history_length"), cfg.general.history_length, 10, 300
    )
    cfg.general.service_refresh_interval = _clamp_float(
        gen.get("service_refresh_interval"), cfg.general.service_refresh_interval, 1.0, 120.0
    )
    if "maximize_hint" in gen:
        cfg.general.maximize_hint = bool(gen["maximize_hint"])

    proc = merged.get("process", {})
    sort_col = str(proc.get("default_sort", cfg.process.default_sort)).lower()
    if sort_col in {"cpu", "ram", "mem", "gpu", "disk_io", "pid", "name", "runtime", "user"}:
        cfg.process.default_sort = sort_col
    if "sort_descending" in proc:
        cfg.process.sort_descending = bool(proc["sort_descending"])
    if "show_kernel_threads" in proc:
        cfg.process.show_kernel_threads = bool(proc["show_kernel_threads"])
    cfg.process.max_rows = _clamp_int(proc.get("max_rows"), cfg.process.max_rows, 0, 5000)

    svc = merged.get("services", {})
    scope = str(svc.get("default_scope", cfg.services.default_scope)).lower()
    if scope in {"system", "user"}:
        cfg.services.default_scope = scope
    elev = str(svc.get("elevation", cfg.services.elevation)).lower()
    if elev in {"auto", "pkexec", "sudo", "none"}:
        cfg.services.elevation = elev

    thr = merged.get("thresholds", {})
    cfg.thresholds.cpu_warn = _clamp_float(thr.get("cpu_warn"), cfg.thresholds.cpu_warn, 1.0, 99.0)
    cfg.thresholds.cpu_crit = _clamp_float(thr.get("cpu_crit"), cfg.thresholds.cpu_crit, 1.0, 100.0)
    cfg.thresholds.ram_warn = _clamp_float(thr.get("ram_warn"), cfg.thresholds.ram_warn, 1.0, 99.0)
    cfg.thresholds.ram_crit = _clamp_float(thr.get("ram_crit"), cfg.thresholds.ram_crit, 1.0, 100.0)
    cfg.thresholds.gpu_warn = _clamp_float(thr.get("gpu_warn"), cfg.thresholds.gpu_warn, 1.0, 99.0)
    cfg.thresholds.gpu_crit = _clamp_float(thr.get("gpu_crit"), cfg.thresholds.gpu_crit, 1.0, 100.0)
    cfg.thresholds.temp_warn = _clamp_float(
        thr.get("temp_warn"), cfg.thresholds.temp_warn, 20.0, 120.0
    )
    cfg.thresholds.temp_crit = _clamp_float(
        thr.get("temp_crit"), cfg.thresholds.temp_crit, 20.0, 130.0
    )

    return cfg
