"""Bottom-right systemd services overview panel backed by a single lightweight OptionList."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from void_monitor.formatting import COLOR_ACCENT, COLOR_GREEN, COLOR_GREY, COLOR_RED, COLOR_WHITE
from void_monitor.models import ServiceEntry


def _render_service_row(entry: ServiceEntry, width: int) -> Text:
    if entry.is_failed:
        state_txt = "fehlgeschl."
        state_style = f"bold {COLOR_RED}"
    elif entry.is_active:
        state_txt = "aktiv"
        state_style = COLOR_GREEN
    else:
        state_txt = "inaktiv"
        state_style = COLOR_GREY

    avail = max(12, width - len(state_txt) - 2)
    name = entry.name
    if len(name) > avail:
        name = name[: max(1, avail - 1)] + "…"

    line = Text()
    line.append(name, style=COLOR_RED if entry.is_failed else COLOR_WHITE)
    pad = max(1, width - len(name) - len(state_txt) - 1)
    line.append(" " * pad)
    line.append(state_txt, style=state_style)
    return line


class _QuietOptionList(OptionList):
    """Single-widget OptionList that never auto-scrolls during background service updates."""

    def __init__(self, **kwargs) -> None:
        self._syncing: bool = False
        super().__init__(**kwargs)

    def scroll_to_highlight(self, top: bool = False) -> None:
        if self._syncing:
            return
        super().scroll_to_highlight(top=top)

    def watch_highlighted(self, highlighted: Optional[int]) -> None:
        if self._syncing:
            self.refresh()
            return
        super().watch_highlighted(highlighted)


class ServicesPanel(Vertical):
    """Bottom-right panel displaying real systemd services with O(1) DOM widget footprint."""

    class ServiceActivated(Message):
        """Posted when user presses Enter / clicks a systemd service."""

        def __init__(self, service: ServiceEntry) -> None:
            super().__init__()
            self.service = service

    def __init__(self, **kwargs) -> None:
        super().__init__(id="services-panel", **kwargs)
        self._header = Static("", id="services-header")
        self._header.can_focus = False
        self._list = _QuietOptionList(id="services-list", compact=True)
        self._services: list[ServiceEntry] = []
        self._shown: list[ServiceEntry] = []
        self._by_name: dict[str, ServiceEntry] = {}
        self._selected_name: Optional[str] = None
        self._scope: str = "system"
        self._last_render_sig: Optional[tuple] = None
        self._last_hdr_sig: Optional[tuple] = None

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._list

    def focus_services(self) -> None:
        self._list.focus()

    @property
    def selected_service(self) -> Optional[ServiceEntry]:
        idx = self._list.highlighted
        if idx is not None and 0 <= idx < len(self._shown):
            return self._shown[idx]
        if self._selected_name and self._selected_name in self._by_name:
            return self._by_name[self._selected_name]
        return self._shown[0] if self._shown else None

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self._list._syncing:
            return
        if event.option_id and event.option_id in self._by_name:
            self._selected_name = event.option_id

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_id and event.option_id in self._by_name:
            self._selected_name = event.option_id
            self.post_message(self.ServiceActivated(self._by_name[event.option_id]))

    def redraw_for_resize(self) -> None:
        """Re-format service row widths cleanly after terminal resize settles."""
        if self._services:
            self._sync_options(self._services, self._scope)

    async def update_services(self, services: list[ServiceEntry], scope: str = "system") -> None:
        self._sync_options(services, scope)

    def _sync_options(self, services: list[ServiceEntry], scope: str) -> None:
        self._services = services
        self._scope = scope

        active_count = sum(1 for s in services if s.is_active)
        failed_count = sum(1 for s in services if s.is_failed)

        hdr_sig = (active_count, failed_count, scope)
        if hdr_sig != self._last_hdr_sig:
            self._last_hdr_sig = hdr_sig
            hdr = Text()
            hdr.append("● ", style=COLOR_RED if failed_count > 0 else COLOR_GREEN)
            hdr.append("Systemdienste ", style=f"bold {COLOR_WHITE}")
            hdr.append("(aktiv: ", style=COLOR_GREY)
            hdr.append(str(active_count), style=COLOR_GREEN)
            if failed_count > 0:
                hdr.append(" · fehl: ", style=COLOR_GREY)
                hdr.append(str(failed_count), style=f"bold {COLOR_RED}")
            if scope == "user":
                hdr.append(" · user", style=COLOR_ACCENT)
            hdr.append(")", style=COLOR_GREY)
            self._header.update(hdr)

        width = max(24, self.content_size.width or 42)
        shown = services[:120]
        sig = (scope, width, tuple((s.name, s.active_state, s.sub_state) for s in shown))
        if sig == self._last_render_sig:
            return
        self._last_render_sig = sig
        self._shown = shown
        self._by_name = {s.name: s for s in shown}

        prev_name = self._selected_name
        prev_scroll_y = self._list.scroll_y

        self._list._syncing = True
        try:
            options = [Option(_render_service_row(s, width), id=s.name) for s in shown]
            self._list.set_options(options)
            if shown:
                target_idx = 0
                if prev_name:
                    for idx, s in enumerate(shown):
                        if s.name == prev_name:
                            target_idx = idx
                            break
                self._list.highlighted = target_idx
                self._selected_name = shown[target_idx].name
            if prev_scroll_y > 0:
                self._list.scroll_to(y=prev_scroll_y, animate=False, force=True)
        finally:
            self._list._syncing = False
