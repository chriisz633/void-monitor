"""Bottom keybinding strip matching the VOID Noir design."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.widgets import Static

from void_monitor.formatting import COLOR_ACCENT, COLOR_DIM, COLOR_WHITE

_FULL_BINDINGS: tuple[tuple[str, str], ...] = (
    ("F1", "Hilfe"),
    ("F2", "Menü"),
    ("F3", "Suche"),
    ("F4", "Beenden"),
    ("F5", "Aktualisieren"),
    ("F6", "Ansicht"),
    ("F7", "Sortierung"),
    ("F8", "Filter"),
    ("F9", "Dienste"),
    ("S", "Storage"),
    ("F10", "Beenden"),
)

_COMPACT_BINDINGS: tuple[tuple[str, str], ...] = (
    ("F1", "Hilfe"),
    ("F2", "Menü"),
    ("F3", "Suche"),
    ("F4", "Kill"),
    ("F5", "Neu"),
    ("F6", "Baum"),
    ("F7", "Sort"),
    ("F8", "Flt"),
    ("F9", "Svc"),
    ("S", "Disk"),
    ("F10", "Ende"),
)


class FooterBar(Static):
    """Single-line F1–F10 keybindings footer bar."""

    def __init__(self, **kwargs) -> None:
        super().__init__("", **kwargs)
        self._last_render_key: Optional[str] = None

    def on_mount(self) -> None:
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def redraw_for_resize(self) -> None:
        self._redraw()

    def _redraw(self) -> None:
        width = max(40, self.content_size.width or 120)

        def _build(items: tuple[tuple[str, str], ...], sep: str) -> Text:
            t = Text()
            for idx, (key, label) in enumerate(items):
                if idx > 0:
                    t.append(sep, style=COLOR_DIM)
                t.append(key, style=f"bold {COLOR_ACCENT}")
                t.append(f" {label}", style=COLOR_WHITE)
            return t

        for items, sep in (
            (_FULL_BINDINGS, "  |  "),
            (_FULL_BINDINGS, " | "),
            (_FULL_BINDINGS, " "),
            (_COMPACT_BINDINGS, " | "),
            (_COMPACT_BINDINGS, " "),
        ):
            candidate = _build(items, sep)
            if len(candidate) <= width:
                if candidate.plain != self._last_render_key:
                    self._last_render_key = candidate.plain
                    self.update(candidate)
                return

        fallback = _build(_COMPACT_BINDINGS, " ")[:width]
        if fallback.plain != self._last_render_key:
            self._last_render_key = fallback.plain
            self.update(fallback)
