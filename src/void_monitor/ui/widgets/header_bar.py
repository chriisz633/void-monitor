"""Top Noir status bar: VOID branding, OS, kernel, uptime, and live clock."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from rich.text import Text
from textual.widgets import Static

from void_monitor import __version__
from void_monitor.formatting import COLOR_ACCENT, COLOR_DIM, COLOR_GREY, COLOR_WHITE, format_uptime
from void_monitor.models import SystemInfo


class HeaderBar(Static):
    """Single-line top bar displaying VOID title, OS/kernel, uptime, and live time."""

    def __init__(self, **kwargs) -> None:
        super().__init__("", **kwargs)
        self._info: Optional[SystemInfo] = None
        self._last_render_key: Optional[str] = None

    def update_system(self, info: SystemInfo) -> None:
        self._info = info
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def redraw_for_resize(self) -> None:
        self._redraw()

    def _redraw(self) -> None:
        width = max(40, self.content_size.width or 100)
        now_str = datetime.now().strftime("%H:%M:%S")

        left = Text()
        left.append("▼ ", style=f"bold {COLOR_ACCENT}")
        left.append("VOID ", style=f"bold {COLOR_ACCENT}")
        if width >= 72:
            left.append(f"System Monitor v{__version__}", style=f"bold {COLOR_WHITE}")
        else:
            left.append(f"v{__version__}", style=COLOR_WHITE)

        right = Text()
        if self._info is not None:
            right.append("Uptime: ", style=COLOR_GREY)
            right.append(format_uptime(self._info.uptime_seconds), style=COLOR_WHITE)
            right.append("  |  ", style=COLOR_DIM)
        right.append(now_str, style=f"bold {COLOR_ACCENT}")

        center = Text()
        if self._info is not None and width >= 85:
            center.append(self._info.os_name, style=COLOR_WHITE)
            if width >= 105:
                center.append("  |  ", style=COLOR_DIM)
                center.append("Kernel: ", style=COLOR_GREY)
                center.append(self._info.kernel, style=COLOR_WHITE)

        rem = width - len(left) - len(right) - len(center)
        line = Text()
        line.append_text(left)
        if rem >= 4 and len(center) > 0:
            pad_l = rem // 2
            pad_r = rem - pad_l
            line.append(" " * pad_l)
            line.append_text(center)
            line.append(" " * pad_r)
        else:
            gap = max(1, width - len(left) - len(right))
            line.append(" " * gap)
        line.append_text(right)

        if line.plain == self._last_render_key:
            return
        self._last_render_key = line.plain
        self.update(line)
