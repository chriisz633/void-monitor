"""Bottom-left selected process detail panel matching the Noir layout."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.widgets import Static

from void_monitor.formatting import (
    COLOR_ACCENT,
    COLOR_DIM,
    COLOR_GREY,
    COLOR_WHITE,
    detailed_status,
    format_bytes,
    format_runtime,
    format_timestamp,
)
from void_monitor.models import ProcessEntry


class ProcessDetailPanel(Static):
    """Displays two-column metadata for the currently highlighted process."""

    def __init__(self, **kwargs) -> None:
        super().__init__("", id="detail-panel", **kwargs)
        self._entry: Optional[ProcessEntry] = None
        self._total_ram_bytes: int = 0
        self._last_sig: Optional[tuple] = None

    def update_process(self, entry: Optional[ProcessEntry], total_ram_bytes: int = 0) -> None:
        self._entry = entry
        if total_ram_bytes > 0:
            self._total_ram_bytes = total_ram_bytes
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def redraw_for_resize(self) -> None:
        self._last_sig = None
        self._redraw()

    def _redraw(self) -> None:
        w = max(36, self.content_size.width or 70)
        h = max(1, self.content_size.height or 5)
        p = self._entry

        sig = (
            (
                p.pid,
                p.name,
                p.status,
                round(p.cpu_percent, 1),
                p.num_threads,
                p.nice,
                p.memory_rss_bytes >> 10,
                round(p.memory_percent, 1),
                int(p.runtime_seconds),
                p.cmdline,
                p.username,
                p.group_name,
            )
            if p is not None
            else None,
            self._total_ram_bytes,
            w,
            h,
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig

        if p is None:
            self.update(Text("Details – Kein Prozess ausgewählt", style=COLOR_GREY))
            return

        out = Text()
        out.append("Details – ", style=f"bold {COLOR_ACCENT}")
        out.append(f"PID: {p.pid} ({p.name})", style=f"bold {COLOR_ACCENT}")

        if h <= 1:
            self.update(out[:w])
            return

        ram_total_str = format_bytes(self._total_ram_bytes, 1) if self._total_ram_bytes > 0 else "N/A"
        mem_str = f"{format_bytes(p.memory_rss_bytes, 1)} / {ram_total_str} ({p.memory_percent:.1f}%)"

        left_rows = [
            ("Status:  ", detailed_status(p.status)),
            ("CPU:     ", f"{p.cpu_percent:.1f}% ({p.num_threads} Thr · Nice {p.nice})"),
            ("Speicher:", f" {mem_str}"),
            ("Laufzeit:", f" {format_runtime(p.runtime_seconds)}"),
        ]

        cmd_display = p.cmdline if p.cmdline else p.exe_path
        right_rows = [
            ("Befehl:   ", cmd_display),
            ("Benutzer: ", p.username),
            ("Gruppe:   ", p.group_name),
            ("Startzeit:", f" {format_timestamp(p.create_time)}"),
        ]

        max_rows = min(4, h - 1)
        use_two_cols = w >= 54
        left_col_w = min(38, max(24, int(w * 0.46))) if use_two_cols else w
        right_col_w = max(10, w - left_col_w - 3)

        for i in range(max_rows):
            out.append("\n")
            lbl_l, val_l = left_rows[i]
            l_cell = Text()
            l_cell.append(lbl_l, style=COLOR_GREY)
            l_cell.append(val_l, style=COLOR_WHITE)
            if len(l_cell) > left_col_w:
                l_cell = l_cell[: max(1, left_col_w - 1)]
                l_cell.append("…", style=COLOR_GREY)
            out.append_text(l_cell)

            if use_two_cols:
                pad = max(1, left_col_w - len(l_cell))
                out.append(" " * pad)
                out.append("│ ", style=COLOR_DIM)

                lbl_r, val_r = right_rows[i]
                r_cell = Text()
                r_cell.append(lbl_r, style=COLOR_GREY)
                r_cell.append(val_r, style=COLOR_WHITE)
                if len(r_cell) > right_col_w:
                    r_cell = r_cell[: max(1, right_col_w - 1)]
                    r_cell.append("…", style=COLOR_GREY)
                out.append_text(r_cell)

        self.update(out)
