"""Data models for VOID System Monitor."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(slots=True)
class SystemInfo:
    """Static and slowly changing OS/host metadata."""

    hostname: str = "localhost"
    os_name: str = "Linux"
    kernel: str = "N/A"
    architecture: str = "N/A"
    uptime_seconds: float = 0.0
    boot_time: float = 0.0


@dataclass(slots=True)
class CpuMetrics:
    """Real-time CPU metrics."""

    total_percent: float = 0.0
    per_core_percent: list[float] = field(default_factory=list)
    freq_current_mhz: Optional[float] = None
    freq_min_mhz: Optional[float] = None
    freq_max_mhz: Optional[float] = None
    temperature_c: Optional[float] = None
    load_avg: tuple[float, float, float] = (0.0, 0.0, 0.0)
    physical_cores: int = 1
    logical_cores: int = 1
    history: list[float] = field(default_factory=list)


@dataclass(slots=True)
class GpuMetrics:
    """Real-time GPU metrics (NVIDIA / AMD / Intel / N/A)."""

    available: bool = False
    vendor: str = "N/A"
    name: str = "N/A"
    backend: str = "none"
    utilization_percent: Optional[float] = None
    temperature_c: Optional[float] = None
    vram_used_bytes: Optional[int] = None
    vram_total_bytes: Optional[int] = None
    freq_current_mhz: Optional[float] = None
    freq_max_mhz: Optional[float] = None
    per_process_gpu: dict[int, float] = field(default_factory=dict)
    per_process_vram: dict[int, int] = field(default_factory=dict)
    history: list[float] = field(default_factory=list)


@dataclass(slots=True)
class MemoryMetrics:
    """Real-time RAM and Swap metrics."""

    ram_total_bytes: int = 0
    ram_used_bytes: int = 0
    ram_available_bytes: int = 0
    ram_free_bytes: int = 0
    ram_buffers_bytes: int = 0
    ram_cached_bytes: int = 0
    ram_shared_bytes: int = 0
    ram_percent: float = 0.0
    swap_total_bytes: int = 0
    swap_used_bytes: int = 0
    swap_free_bytes: int = 0
    swap_percent: float = 0.0


@dataclass(slots=True)
class DiskPartitionInfo:
    """Mounted filesystem capacity info."""

    device: str
    mountpoint: str
    fstype: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    percent: float


@dataclass(slots=True)
class DiskMetrics:
    """Aggregated disk capacity and real-time I/O throughput."""

    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    used_percent: float = 0.0
    read_bytes_per_sec: float = 0.0
    write_bytes_per_sec: float = 0.0
    read_iops: float = 0.0
    write_iops: float = 0.0
    io_active_percent: Optional[float] = None
    temperature_c: Optional[float] = None
    partitions: list[DiskPartitionInfo] = field(default_factory=list)
    history: list[float] = field(default_factory=list)


@dataclass(slots=True)
class NetworkMetrics:
    """Real-time network download/upload throughput and cumulative traffic."""

    download_bytes_per_sec: float = 0.0
    upload_bytes_per_sec: float = 0.0
    total_recv_bytes: int = 0
    total_sent_bytes: int = 0
    active_interfaces: list[str] = field(default_factory=list)
    primary_interface: str = "N/A"
    history: list[float] = field(default_factory=list)


@dataclass(slots=True)
class ProcessEntry:
    """Single OS process snapshot."""

    pid: int
    ppid: int
    username: str
    group_name: str
    name: str
    cpu_percent: float
    memory_percent: float
    memory_rss_bytes: int
    gpu_percent: Optional[float]
    gpu_vram_bytes: Optional[int]
    runtime_seconds: float
    status: str
    nice: int
    num_threads: int
    cmdline: str
    exe_path: str
    cwd: str = ""
    create_time: float = 0.0
    disk_io_bytes_per_sec: Optional[float] = None
    is_kernel_thread: bool = False
    tree_depth: int = 0
    tree_prefix: str = ""


@dataclass(slots=True)
class ServiceEntry:
    """Systemd service unit status."""

    name: str
    load_state: str
    active_state: str
    sub_state: str
    description: str
    unit_file_state: str = "N/A"
    scope: str = "system"

    @property
    def is_active(self) -> bool:
        return self.active_state == "active"

    @property
    def is_failed(self) -> bool:
        return self.active_state == "failed" or self.sub_state == "failed"

    @property
    def is_enabled(self) -> bool:
        return self.unit_file_state.startswith("enabled")


@dataclass(slots=True)
class TelemetrySnapshot:
    """Complete point-in-time system snapshot."""

    timestamp: float
    system: SystemInfo
    cpu: CpuMetrics
    gpu: GpuMetrics
    memory: MemoryMetrics
    disk: DiskMetrics
    network: NetworkMetrics
    process_count: int = 0
    running_process_count: int = 0
    thread_count: int = 0


@dataclass(slots=True)
class ActionResult:
    """Structured result for process or service actions."""

    ok: bool
    message: str
    requires_confirmation: bool = False
    warning: str = ""
    details: str = ""
