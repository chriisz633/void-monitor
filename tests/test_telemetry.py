"""Tests for Phase 3: Real Linux telemetry collectors."""

from __future__ import annotations

import asyncio
import time

import pytest

from void_monitor.telemetry.collector import TelemetryCollector


def test_sync_telemetry_snapshot_real_data() -> None:
    collector = TelemetryCollector(history_length=20)
    try:
        # Allow a brief delta window for CPU/Intel RC6/Disk/Net counters
        time.sleep(0.15)
        snap = collector.collect_sync()

        assert snap.system.os_name
        assert snap.system.kernel
        assert snap.system.uptime_seconds > 0

        assert 0.0 <= snap.cpu.total_percent <= 100.0
        assert len(snap.cpu.per_core_percent) == snap.cpu.logical_cores
        assert snap.cpu.logical_cores >= 1
        assert len(snap.cpu.history) == 1

        assert snap.memory.ram_total_bytes > 0
        assert 0.0 <= snap.memory.ram_percent <= 100.0
        assert snap.memory.ram_available_bytes > 0

        assert snap.disk.total_bytes > 0
        assert snap.disk.read_bytes_per_sec >= 0.0
        assert snap.disk.write_bytes_per_sec >= 0.0

        assert snap.network.download_bytes_per_sec >= 0.0
        assert snap.network.upload_bytes_per_sec >= 0.0
        assert snap.network.total_recv_bytes >= 0

        # GPU should either be detected cleanly or report N/A without crashing
        if snap.gpu.available:
            assert snap.gpu.vendor in {"NVIDIA", "AMD", "Intel"}
            assert snap.gpu.name != "N/A"
            if snap.gpu.utilization_percent is not None:
                assert 0.0 <= snap.gpu.utilization_percent <= 100.0
    finally:
        collector.close()


@pytest.mark.asyncio
async def test_async_telemetry_collection_and_history() -> None:
    collector = TelemetryCollector(history_length=15)
    try:
        await asyncio.sleep(0.1)
        s1 = await collector.collect()
        await asyncio.sleep(0.1)
        s2 = await collector.collect()

        assert s2.timestamp >= s1.timestamp
        assert len(s2.cpu.history) == 2
        assert len(s2.network.history) == 2
    finally:
        collector.close()
