"""Async telemetry orchestrator combining all hardware/OS collectors."""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

from void_monitor.models import TelemetrySnapshot
from void_monitor.telemetry.cpu import CpuCollector
from void_monitor.telemetry.disk import DiskCollector
from void_monitor.telemetry.gpu import GpuCollector
from void_monitor.telemetry.memory import MemoryCollector
from void_monitor.telemetry.network import NetworkCollector
from void_monitor.telemetry.system_info import SystemInfoCollector


class TelemetryCollector:
    """Thread-offloaded async telemetry collector producing complete TelemetrySnapshots."""

    def __init__(self, history_length: int = 60) -> None:
        self.system = SystemInfoCollector()
        self.cpu = CpuCollector(history_length=history_length)
        self.gpu = GpuCollector(history_length=history_length)
        self.memory = MemoryCollector()
        self.disk = DiskCollector(history_length=history_length)
        self.network = NetworkCollector(history_length=history_length)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="void-telemetry")

    def collect_sync(self) -> TelemetrySnapshot:
        """Collect all real-time metrics synchronously (runs inside worker thread)."""
        return TelemetrySnapshot(
            timestamp=time.time(),
            system=self.system.collect(),
            cpu=self.cpu.collect(),
            gpu=self.gpu.collect(),
            memory=self.memory.collect(),
            disk=self.disk.collect(),
            network=self.network.collect(),
        )

    async def collect(self) -> TelemetrySnapshot:
        """Non-blocking async collection of all system metrics."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self.collect_sync)

    def close(self) -> None:
        self.gpu.close()
        self._executor.shutdown(wait=False, cancel_futures=True)
