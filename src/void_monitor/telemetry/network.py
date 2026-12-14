"""Real-time Linux network throughput collector avoiding virtual NIC double-counting and reset spikes."""

from __future__ import annotations

import time
from collections import deque
from pathlib import Path

import psutil

from void_monitor.models import NetworkMetrics

_VIRTUAL_PREFIXES = (
    "lo",
    "docker",
    "veth",
    "br-",
    "virbr",
    "tailscale",
    "wg",
    "tun",
    "tap",
    "cni",
    "flannel",
    "kube",
    "podman",
    "zt",
    "dummy",
    "vnet",
    "lxcbr",
)


def is_physical_interface(nic: str, sys_net: Path = Path("/sys/class/net")) -> bool:
    """Return True if NIC is backed by a physical/PCI/USB device (not loopback/bridge/tunnel)."""
    if nic == "lo" or nic.startswith(_VIRTUAL_PREFIXES):
        return False
    dev_link = sys_net / nic / "device"
    return dev_link.exists()


def compute_network_deltas(
    prev: dict[str, tuple[int, int]],
    curr: dict[str, tuple[int, int]],
    dt: float,
) -> tuple[float, float, int, int]:
    """Compute (down_bps, up_bps, total_recv, total_sent) safely across per-NIC counters.

    - Newly appearing interfaces are seeded without injecting lifetime counters as a 1s spike.
    - Counter resets or interface restarts (curr < prev) yield 0 delta for that NIC instead of negative values.
    """
    total_recv = sum(v[0] for v in curr.values())
    total_sent = sum(v[1] for v in curr.values())
    if dt <= 1e-4:
        return (0.0, 0.0, total_recv, total_sent)

    d_recv = 0
    d_sent = 0
    for nic, (r_now, s_now) in curr.items():
        old = prev.get(nic)
        if old is None:
            # New NIC appeared: seed baseline cleanly without lifetime spike
            continue
        if r_now >= old[0]:
            d_recv += r_now - old[0]
        if s_now >= old[1]:
            d_sent += s_now - old[1]

    return (d_recv / dt, d_sent / dt, total_recv, total_sent)


class NetworkCollector:
    """Collects accurate download/upload rates, cumulative bytes, and history across real NICs."""

    def __init__(self, history_length: int = 60) -> None:
        self._history: deque[float] = deque(maxlen=max(10, history_length))
        self._prev_per_nic = self._read_per_nic_counters()
        self._prev_time = time.monotonic()

    @staticmethod
    def _select_counted_nics(all_nics: list[str]) -> list[str]:
        """Prefer physical NICs to avoid double-counting VPN/Docker tunnels; fallback to non-lo."""
        physical = [n for n in all_nics if is_physical_interface(n)]
        if physical:
            return physical
        return [n for n in all_nics if n != "lo"]

    @classmethod
    def _read_per_nic_counters(cls) -> dict[str, tuple[int, int]]:
        try:
            per_nic = psutil.net_io_counters(pernic=True) or {}
        except Exception:
            return {}
        selected = set(cls._select_counted_nics(list(per_nic.keys())))
        return {
            nic: (int(stat.bytes_recv), int(stat.bytes_sent))
            for nic, stat in per_nic.items()
            if nic in selected
        }

    @staticmethod
    def _active_interfaces() -> list[str]:
        try:
            stats = psutil.net_if_stats() or {}
        except Exception:
            return []
        active: list[str] = []
        for nic, st in sorted(stats.items()):
            if nic == "lo":
                continue
            if st.isup:
                active.append(nic)
        return active

    def collect(self) -> NetworkMetrics:
        now = time.monotonic()
        dt = max(1e-3, now - self._prev_time)
        curr_per_nic = self._read_per_nic_counters()

        down_bps, up_bps, recv, sent = compute_network_deltas(
            self._prev_per_nic, curr_per_nic, dt
        )
        self._prev_per_nic = curr_per_nic
        self._prev_time = now

        # Store combined throughput in KB/s for sparkline
        self._history.append((down_bps + up_bps) / 1024.0)

        active = self._active_interfaces()
        primary = "N/A"
        for nic in active:
            if is_physical_interface(nic):
                primary = nic
                break
        if primary == "N/A" and active:
            primary = active[0]

        return NetworkMetrics(
            download_bytes_per_sec=down_bps,
            upload_bytes_per_sec=up_bps,
            total_recv_bytes=recv,
            total_sent_bytes=sent,
            active_interfaces=active,
            primary_interface=primary,
            history=list(self._history),
        )
