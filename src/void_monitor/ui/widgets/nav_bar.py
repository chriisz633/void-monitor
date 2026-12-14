"""Compact Noir top navigation strip for switching between System Monitor, Storage Manager, and Services."""

from __future__ import annotations

from rich.style import Style
from rich.text import Text
from textual.events import Click
from textual.message import Message
from textual.widgets import Static

from void_monitor.formatting import COLOR_ACCENT, COLOR_DIM, COLOR_WHITE


class NavMenuBar(Static):
    """Single-line top Noir view menu with clickable sections."""

    can_focus = False

    class Navigate(Message):
        """Posted when a menu item is clicked."""

        def __init__(self, target: str) -> None:
            super().__init__()
            self.target = target

    def __init__(self, active: str = "dashboard", **kwargs) -> None:
        super().__init__("", id="nav-menu-bar", **kwargs)
        self._active = active
        self._hit_ranges: list[tuple[int, int, str]] = []

    def set_active(self, active: str) -> None:
        if active != self._active:
            self._active = active
            self._redraw()

    def on_mount(self) -> None:
        self._redraw()

    def _redraw(self) -> None:
        items = (
            ("dashboard", "▸ SYSTEM MONITOR [F1-F8]"),
            ("storage", "◫ STORAGE MANAGER [S]"),
            ("services", "● SYSTEMDIENSTE [F9]"),
        )
        t = Text()
        ranges: list[tuple[int, int, str]] = []
        for idx, (target, label) in enumerate(items):
            if idx > 0:
                t.append("   │   ", style=COLOR_DIM)
            start = len(t)
            is_active = self._active == target
            style = Style(color=COLOR_ACCENT if is_active else COLOR_WHITE, bold=is_active)
            t.append(label, style=style)
            end = len(t)
            ranges.append((start, end, target))
        self._hit_ranges = ranges
        self.update(t)

    def on_click(self, event: Click) -> None:
        # Click.x is relative to widget content area (minus 1 char left padding)
        col = event.x - 1
        for start, end, target in self._hit_ranges:
            if start <= col < end:
                self.post_message(self.Navigate(target))
                return
