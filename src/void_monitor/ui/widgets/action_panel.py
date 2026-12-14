"""Compact, context-aware Process Actions panel backed by a single lightweight OptionList."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from void_monitor.formatting import COLOR_ACCENT, COLOR_DIM, COLOR_GREY, COLOR_RED, COLOR_WHITE
from void_monitor.models import ProcessEntry
from void_monitor.processes.actions import get_action_availability

# (action_id, icon, german_label, hint, is_danger)
PROCESS_ACTIONS: tuple[tuple[str, str, str, str, bool], ...] = (
    ("details", "i", "Prozessdetails", "[Ent]", False),
    ("terminate", "▪", "Beenden", "[F4]", False),
    ("kill", "!", "Erzwingen", "KILL", True),
    ("suspend", "‖", "Pausieren", "STOP", False),
    ("resume", "▸", "Fortsetzen", "CONT", False),
    ("renice", "↕", "Priorität ändern", "NICE", False),
    ("path", "◫", "Prozesspfad", "", False),
    ("tree", "├", "Prozessbaum", "", False),
)


@dataclass(slots=True)
class ActionState:
    """Availability state for a single process action."""

    action_id: str
    icon: str
    action_label: str
    hint: str
    is_danger: bool
    action_enabled: bool = True
    disabled_reason: str = ""

    def render_prompt(self) -> Text:
        t = Text()
        if not self.action_enabled:
            t.append(f" {self.icon}  {self.action_label}", style=COLOR_DIM)
            if self.hint:
                pad = max(1, 20 - len(self.action_label))
                t.append(" " * pad)
                t.append(self.hint, style=COLOR_DIM)
            return t

        icon_style = f"bold {COLOR_RED}" if self.is_danger else COLOR_ACCENT
        lbl_style = COLOR_RED if self.is_danger else COLOR_WHITE
        t.append(f" {self.icon}  ", style=icon_style)
        t.append(self.action_label, style=lbl_style)
        if self.hint:
            pad = max(1, 20 - len(self.action_label))
            t.append(" " * pad)
            t.append(self.hint, style=COLOR_GREY)
        return t


class ActionPanel(Vertical):
    """Context-aware process action menu bound to the currently selected process."""

    class ActionRequested(Message):
        """Posted when user triggers an available process action."""

        def __init__(self, action_id: str) -> None:
            super().__init__()
            self.action_id = action_id

    class ActionUnavailable(Message):
        """Posted when user triggers a disabled/unavailable action."""

        def __init__(self, action_id: str, reason: str) -> None:
            super().__init__()
            self.action_id = action_id
            self.reason = reason

    def __init__(self, **kwargs) -> None:
        super().__init__(id="action-panel", **kwargs)
        self._title = Static("", id="action-header")
        self._title.can_focus = False
        self._items: dict[str, ActionState] = {
            aid: ActionState(aid, icon, label, hint, danger)
            for aid, icon, label, hint, danger in PROCESS_ACTIONS
        }
        self._list = OptionList(
            *(Option(st.render_prompt(), id=st.action_id) for st in self._items.values()),
            id="action-list",
            compact=True,
        )
        self._selected_entry: Optional[ProcessEntry] = None
        self._last_hdr_sig: Optional[tuple] = None

    def compose(self) -> ComposeResult:
        yield self._title
        yield self._list

    def on_mount(self) -> None:
        self._list.highlighted = 0
        self.update_for_process(None)

    def focus_menu(self) -> None:
        self._list.focus()

    def update_for_process(self, entry: Optional[ProcessEntry]) -> None:
        """Synchronize header and enabled/disabled prompts in-place only when state changes."""
        self._selected_entry = entry

        hdr_sig = (entry.pid, entry.name) if entry is not None else None
        if hdr_sig != self._last_hdr_sig:
            self._last_hdr_sig = hdr_sig
            hdr = Text()
            hdr.append("PROZESSAKTIONEN", style=f"bold {COLOR_ACCENT}")
            if entry is not None:
                short_name = entry.name if len(entry.name) <= 18 else entry.name[:17] + "…"
                hdr.append(f"\n{short_name} ", style=COLOR_WHITE)
                hdr.append(f"(PID {entry.pid})", style=COLOR_GREY)
            else:
                hdr.append("\nKein Prozess gewählt", style=COLOR_DIM)
            self._title.update(hdr)

        availability = get_action_availability(entry)
        for aid, state in self._items.items():
            enabled, reason = availability.get(aid, (False, "Aktion nicht verfügbar."))
            if state.action_enabled != enabled or state.disabled_reason != reason:
                state.action_enabled = enabled
                state.disabled_reason = reason
                try:
                    self._list.replace_option_prompt(aid, state.render_prompt())
                except Exception:
                    pass

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        aid = event.option_id
        if not aid or aid not in self._items:
            return
        state = self._items[aid]
        if state.action_enabled:
            self.post_message(self.ActionRequested(aid))
        else:
            self.post_message(
                self.ActionUnavailable(
                    aid,
                    state.disabled_reason or "Aktion für diesen Prozess nicht verfügbar.",
                )
            )
