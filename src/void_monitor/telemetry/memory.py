"""Real-time RAM and Swap telemetry collector using Linux MemAvailable semantics."""

from __future__ import annotations

import psutil

from void_monitor.models import MemoryMetrics


class MemoryCollector:
    """Collects real Linux RAM (total, used = total - available, buffers/cached/shared) and Swap."""

    def collect(self) -> MemoryMetrics:
        vm = psutil.virtual_memory()
        sw = psutil.swap_memory()
        total = int(vm.total)
        available = int(vm.available)
        used = max(0, total - available)
        pct = (used / total * 100.0) if total > 0 else 0.0
        swap_total = int(sw.total)
        swap_used = int(sw.used)
        swap_pct = (swap_used / swap_total * 100.0) if swap_total > 0 else 0.0

        return MemoryMetrics(
            ram_total_bytes=total,
            ram_used_bytes=used,
            ram_available_bytes=available,
            ram_free_bytes=int(getattr(vm, "free", 0) or 0),
            ram_buffers_bytes=int(getattr(vm, "buffers", 0) or 0),
            ram_cached_bytes=int(getattr(vm, "cached", 0) or 0),
            ram_shared_bytes=int(getattr(vm, "shared", 0) or 0),
            ram_percent=pct,
            swap_total_bytes=swap_total,
            swap_used_bytes=swap_used,
            swap_free_bytes=int(sw.free),
            swap_percent=swap_pct,
        )
