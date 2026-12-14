"""Compact Noir System Overview panel placed next to the process table."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.widgets import Static

from void_monitor.formatting import (
    COLOR_ACCENT,
    COLOR_DIM,
    COLOR_GREEN,
    COLOR_GREY,
    COLOR_RED,
    COLOR_WHITE,
    format_rate,
)
from void_monitor.models import ProcessEntry, ServiceEntry, TelemetrySnapshot


def _truncate(text: str, max_len: int) -> str:
    if max_len <= 1:
        return text[:1]
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


class SystemOverviewPanel(Static):
    """Displays Top 5 CPU/RAM processes, counts, load, services, and network activity.

    Reuses already-collected telemetry, processes, and services — zero duplicate queries.
    """

    can_focus = False

    def __init__(self, **kwargs) -> None:
        super().__init__("", id="system-overview-panel", **kwargs)
        self._snapshot: Optional[TelemetrySnapshot] = None
        self._top_cpu: list[ProcessEntry] = []
        self._top_ram: list[ProcessEntry] = []
        self._total_procs: int = 0
        self._running_procs: int = 0
        self._active_services: int = 0
        self._failed_services: int = 0
        self._last_render_key: Optional[tuple] = None

    def update_overview(
        self,
        snapshot: Optional[TelemetrySnapshot],
        processes: list[ProcessEntry],
        services: list[ServiceEntry],
    ) -> None:
        self._snapshot = snapshot
        self._total_procs = len(processes)
        self._running_procs = sum(
            1 for p in processes if p.status == "running" or p.cpu_percent > 0.1
        )
        # Filter out kernel threads for Top 5 display unless nothing else exists
        user_procs = [p for p in processes if not p.is_kernel_thread] or processes
        self._top_cpu = sorted(
            user_procs, key=lambda p: (p.cpu_percent, p.memory_rss_bytes), reverse=True
        )[:5]
        self._top_ram = sorted(
            user_procs, key=lambda p: (p.memory_percent, p.memory_rss_bytes), reverse=True
        )[:5]
        self._active_services = sum(1 for s in services if s.is_active)
        self._failed_services = sum(1 for s in services if s.is_failed)
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def redraw_for_resize(self) -> None:
        self._redraw()

    def _format_top_line(self, rank: int, name: str, val_str: str, width: int, accent: bool = False) -> Text:
        prefix = f"{rank}. "
        avail = max(6, width - len(prefix) - len(val_str) - 1)
        clean_name = _truncate(name, avail)
        pad = max(1, width - len(prefix) - len(clean_name) - len(val_str))
        line = Text()
        line.append(prefix, style=COLOR_GREY)
        line.append(clean_name, style=COLOR_WHITE)
        line.append(" " * pad)
        line.append(val_str, style=COLOR_ACCENT if accent else COLOR_WHITE)
        return line

    def _redraw(self) -> None:
        w = max(24, self.content_size.width or 32)
        h = max(4, self.content_size.height or 16)

        out = Text()
        out.append("SYSTEMÜBERSICHT", style=f"bold {COLOR_ACCENT}")

        if self._snapshot is None and not self._top_cpu:
            out.append("\nLade Systemdaten…", style=COLOR_GREY)
            self._update_if_changed(out)
            return

        # Reserve lines: 1 title + 3 summary lines at bottom = 4 fixed lines
        # Remaining lines split between Top CPU and Top RAM sections
        avail_for_lists = max(0, h - 5)
        if avail_for_lists >= 12:
            per_list = 5
        elif avail_for_lists >= 10:
            per_list = 4
        elif avail_for_lists >= 8:
            per_list = 3
        elif avail_for_lists >= 6:
            per_list = 2
        elif avail_for_lists >= 4:
            per_list = 1
        else:
            per_list = 0

        if per_list > 0:
            out.append("\n")
            out.append("Top CPU-Prozesse:", style=COLOR_GREY)
            for idx, p in enumerate(self._top_cpu[:per_list], start=1):
                out.append("\n")
                out.append_text(
                    self._format_top_line(
                        idx, p.name, f"{p.cpu_percent:.1f}%", w, accent=(idx == 1 and p.cpu_percent >= 10.0)
                    )
                )

            out.append("\n")
            out.append("Top RAM-Prozesse:", style=COLOR_GREY)
            for idx, p in enumerate(self._top_ram[:per_list], start=1):
                out.append("\n")
                out.append_text(
                    self._format_top_line(
                        idx, p.name, f"{p.memory_percent:.1f}%", w, accent=(idx == 1 and p.memory_percent >= 15.0)
                    )
                )

        # Compact divider
        out.append("\n")
        out.append("─" * min(w, 40), style=COLOR_DIM)

        # Summary line 1: Processes (total / running) + active services
        out.append("\n")
        s1 = Text()
        s1.append("Proz: ", style=COLOR_GREY)
        s1.append(f"{self._total_procs}", style=COLOR_WHITE)
        s1.append(f" ({self._running_procs} akt)", style=COLOR_GREEN)
        s1.append(" │ ", style=COLOR_DIM)
        s1.append("Svc: ", style=COLOR_GREY)
        s1.append(f"{self._active_services}", style=COLOR_GREEN)
        if self._failed_services > 0:
            s1.append(f"/{self._failed_services}!", style=f"bold {COLOR_RED}")
        out.append_text(s1[:w])

        # Summary line 2: System load (CPU / RAM / Load1)
        if self._snapshot is not None:
            snap = self._snapshot
            out.append("\n")
            s2 = Text()
            s2.append(f"CPU {snap.cpu.total_percent:.0f}%", style=COLOR_WHITE)
            s2.append(" · ", style=COLOR_DIM)
            s2.append(f"RAM {snap.memory.ram_percent:.0f}%", style=COLOR_WHITE)
            s2.append(" · ", style=COLOR_DIM)
            s2.append(f"Load {snap.cpu.load_avg[0]:.2f}", style=COLOR_ACCENT)
            out.append_text(s2[:w])

            # Summary line 3: Network DL/UL
            out.append("\n")
            s3 = Text()
            s3.append("Netz: ", style=COLOR_GREY)
            s3.append("↓", style=COLOR_ACCENT)
            s3.append(format_rate(snap.network.download_bytes_per_sec), style=COLOR_WHITE)
            s3.append(" ↑", style=COLOR_GREY)
            s3.append(format_rate(snap.network.upload_bytes_per_sec), style=COLOR_WHITE)
            out.append_text(s3[:w])

        self._update_if_changed(out)

    def _update_if_changed(self, text: Text) -> None:
        key = (text.plain, tuple((s.start, s.end, s.style) for s in text.spans))
        if key == self._last_render_key:
            return
        self._last_render_key = key
        self.update(text)
