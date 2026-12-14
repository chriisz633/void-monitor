"""Minimalist Noir modal dialogs for VOID System Monitor."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, ListItem, ListView, OptionList, Static
from textual.widgets.option_list import Option

from void_monitor.formatting import (
    COLOR_ACCENT,
    COLOR_DIM,
    COLOR_GREEN,
    COLOR_GREY,
    COLOR_RED,
    COLOR_WHITE,
    detailed_status,
    format_bytes,
    format_rate,
    format_runtime,
    format_timestamp,
)
from void_monitor.models import ProcessEntry, ServiceEntry


class HelpModal(ModalScreen[None]):
    """F1 Help dialog listing all controls and features."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Schließen"),
        Binding("q", "dismiss_modal", "Schließen"),
        Binding("enter", "dismiss_modal", "Schließen"),
        Binding("f1", "dismiss_modal", "Schließen"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static("VOID SYSTEM MONITOR — HILFE & TASTENKÜRZEL", classes="modal-title")
            help_text = (
                "F1   Hilfe anzeigen\n"
                "F2   Prozess-Aktionsmenü fokussieren / öffnen\n"
                "F3   Prozesssuche öffnen (PID, Name, Benutzer, Befehl)\n"
                "F4   Ausgewählten Prozess beenden (SIGTERM mit Sicherheitsabfrage)\n"
                "F5   Systemdaten, Prozesse und Dienste sofort aktualisieren\n"
                "F6   Ansicht umschalten (Liste ↔ Prozessbaum)\n"
                "F7   Sortierung wählen (CPU, RAM, GPU, PID, Name, Laufzeit)\n"
                "F8   Prozessfilter wählen (Alle, Eigene, Aktiv, RAM ≥1%, Root, Kernel)\n"
                "F9   Systemdienste (systemd) verwalten & Protokolle anzeigen\n"
                "S    Storage Manager (Laufwerke, Speicheranalyse, Browser, Software, Bereinigung)\n"
                "F10  VOID System Monitor sauber beenden (alternativ: Q)\n\n"
                "Navigation:\n"
                "  ↑ / ↓   Element auswählen      Tab    Bereich wechseln\n"
                "  Enter   Aktion bestätigen      Esc    Dialog / Suche schließen\n\n"
                "Sicherheit & Berechtigungen:\n"
                "  Kritische Systemprozesse (PID 1, Kernel-Threads, VOID selbst) sind geschützt.\n"
                "  Systemd-Änderungen laufen ohne dauerhaftes Root (Polkit / sudo bei Bedarf)."
            )
            yield Static(help_text, classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Schließen (Esc)", id="close-btn", classes="modal-btn")

    def on_mount(self) -> None:
        self.query_one("#close-btn", Button).focus()

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)


class ConfirmActionModal(ModalScreen[bool]):
    """Safety confirmation dialog for destructive or privileged actions."""

    BINDINGS = [
        Binding("escape", "cancel", "Abbrechen"),
        Binding("n", "cancel", "Nein"),
        Binding("y", "confirm", "Ja"),
        Binding("j", "confirm", "Ja"),
    ]

    def __init__(
        self,
        title: str,
        body: str,
        warning: str = "",
        confirm_label: str = "Ausführen",
        danger: bool = True,
    ) -> None:
        super().__init__()
        self._title = title
        self._body = body
        self._warning = warning
        self._confirm_label = confirm_label
        self._danger = danger

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static(self._title, classes="modal-title")
            if self._warning:
                yield Static(f"! {self._warning}", classes="modal-warning")
            yield Static(self._body, classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Abbrechen", id="cancel-btn", classes="modal-btn")
                yield Button(
                    self._confirm_label,
                    id="confirm-btn",
                    classes="modal-btn-danger" if self._danger else "modal-btn",
                )

    def on_mount(self) -> None:
        # Default focus on Cancel for safety on critical actions
        self.query_one("#cancel-btn", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def action_confirm(self) -> None:
        self.dismiss(True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-btn")


class ReniceModal(ModalScreen[Optional[int]]):
    """Input modal to adjust process Nice priority (-20 to +19)."""

    BINDINGS = [Binding("escape", "cancel", "Abbrechen")]

    def __init__(self, entry: ProcessEntry) -> None:
        super().__init__()
        self._entry = entry

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static(
                f"PRIORITÄT ÄNDERN — PID {self._entry.pid} ({self._entry.name})",
                classes="modal-title",
            )
            yield Static(
                f"Aktueller Nice-Wert: {self._entry.nice}\n"
                "Bereich: -20 (höchste Priorität, Root nötig) bis +19 (niedrigste Priorität).",
                classes="modal-subtitle",
            )
            yield Input(
                value=str(self._entry.nice),
                placeholder="-20 bis 19",
                id="nice-input",
                classes="modal-input",
            )
            yield Static("", id="nice-error", classes="modal-warning")
            with Horizontal(classes="modal-buttons"):
                yield Button("Abbrechen", id="cancel-btn", classes="modal-btn")
                yield Button("Übernehmen", id="ok-btn", classes="modal-btn")

    def on_mount(self) -> None:
        inp = self.query_one("#nice-input", Input)
        inp.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _submit(self) -> None:
        raw = self.query_one("#nice-input", Input).value.strip()
        try:
            val = int(raw)
        except ValueError:
            self.query_one("#nice-error", Static).update("Bitte eine ganze Zahl zwischen -20 und 19 eingeben.")
            return
        if val < -20 or val > 19:
            self.query_one("#nice-error", Static).update("Wert außerhalb des gültigen Bereichs (-20 bis +19).")
            return
        self.dismiss(val)

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "ok-btn":
            self._submit()
        else:
            self.dismiss(None)


class _OptionItem(ListItem):
    def __init__(self, key: str, label: str, disabled_reason: str = "") -> None:
        self.option_key = key
        self.disabled_reason = disabled_reason
        if disabled_reason:
            txt = Text(f"{label}  (nicht verfügbar)", style=COLOR_DIM)
            super().__init__(Label(txt))
            self.add_class("action-disabled")
        else:
            super().__init__(Label(label))


class OptionSelectModal(ModalScreen[Optional[str]]):
    """Reusable Noir selection menu (Sort, Filter, Compact Action Menu)."""

    BINDINGS = [Binding("escape", "cancel", "Schließen")]

    def __init__(
        self,
        title: str,
        options: list[tuple[str, str]],
        subtitle: str = "",
        selected_key: Optional[str] = None,
        disabled_keys: Optional[dict[str, str]] = None,
    ) -> None:
        super().__init__()
        self._title = title
        self._subtitle = subtitle
        self._options = options
        self._selected_key = selected_key
        self._disabled_keys = disabled_keys or {}

    def compose(self) -> ComposeResult:
        idx = 0
        if self._selected_key:
            for i, (k, _) in enumerate(self._options):
                if k == self._selected_key:
                    idx = i
                    break
        with Vertical(classes="modal-box"):
            yield Static(self._title, classes="modal-title")
            if self._subtitle:
                yield Static(self._subtitle, classes="modal-subtitle")
            yield ListView(
                *(_OptionItem(k, lbl, self._disabled_keys.get(k, "")) for k, lbl in self._options),
                id="opt-list",
                initial_index=idx,
                classes="modal-option-list",
            )
            yield Static("", id="opt-error", classes="modal-warning")
            with Horizontal(classes="modal-buttons"):
                yield Button("Schließen (Esc)", id="close-btn", classes="modal-btn")

    def on_mount(self) -> None:
        self.query_one("#opt-list", ListView).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, _OptionItem):
            if event.item.disabled_reason:
                self.query_one("#opt-error", Static).update(event.item.disabled_reason)
                return
            self.dismiss(event.item.option_key)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)


class ProcessDetailModal(ModalScreen[None]):
    """Detailed process information & executable/working directory path modal."""

    BINDINGS = [
        Binding("escape", "close_modal", "Schließen"),
        Binding("enter", "close_modal", "Schließen"),
        Binding("q", "close_modal", "Schließen"),
    ]

    def __init__(self, entry: ProcessEntry, total_ram_bytes: int = 0, focus_path: bool = False) -> None:
        super().__init__()
        self._entry = entry
        self._total_ram = total_ram_bytes
        self._focus_path = focus_path

    def compose(self) -> ComposeResult:
        p = self._entry
        title = (
            f"PROZESSPFAD — PID {p.pid} ({p.name})"
            if self._focus_path
            else f"PROZESSDETAILS — PID {p.pid} ({p.name})"
        )
        ram_str = (
            f"{format_bytes(p.memory_rss_bytes, 1)} / {format_bytes(self._total_ram, 1)} ({p.memory_percent:.1f}%)"
            if self._total_ram > 0
            else f"{format_bytes(p.memory_rss_bytes, 1)} ({p.memory_percent:.1f}%)"
        )
        gpu_str = f"{p.gpu_percent:.1f}%" if p.gpu_percent is not None else "N/A"
        io_str = format_rate(p.disk_io_bytes_per_sec) if p.disk_io_bytes_per_sec is not None else "N/A"
        body = (
            f"PID / PPID:        {p.pid} / {p.ppid}\n"
            f"Prozessname:       {p.name}\n"
            f"Status:            {detailed_status(p.status)}\n"
            f"Benutzer / Gruppe: {p.username} / {p.group_name}\n"
            f"CPU / Threads:     {p.cpu_percent:.1f}%  ({p.num_threads} Threads, Nice: {p.nice})\n"
            f"Speicher (RSS):    {ram_str}\n"
            f"GPU:               {gpu_str}\n"
            f"Disk I/O:          {io_str}\n"
            f"Laufzeit:          {format_runtime(p.runtime_seconds)}\n"
            f"Startzeit:         {format_timestamp(p.create_time)}\n\n"
            f"Ausführbare Datei:\n  {p.exe_path or 'N/A'}\n\n"
            f"Arbeitsverzeichnis (CWD):\n  {p.cwd or 'N/A'}\n\n"
            f"Startparameter (Cmdline):\n  {p.cmdline or 'N/A'}"
        )
        with Vertical(classes="modal-box"):
            yield Static(title, classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static(body, classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Schließen (Esc)", id="close-btn", classes="modal-btn")

    def on_mount(self) -> None:
        self.query_one("#close-btn", Button).focus()

    def action_close_modal(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)


class ProcessTreeModal(ModalScreen[None]):
    """Displays ancestor chain and descendant child processes for a selected process."""

    BINDINGS = [
        Binding("escape", "close_modal", "Schließen"),
        Binding("enter", "close_modal", "Schließen"),
        Binding("q", "close_modal", "Schließen"),
    ]

    def __init__(
        self,
        entry: ProcessEntry,
        family: list[tuple[ProcessEntry, str, bool]],
    ) -> None:
        super().__init__()
        self._entry = entry
        self._family = family

    def compose(self) -> ComposeResult:
        out = Text()
        if not self._family:
            out.append("Keine Prozessbaumdaten für diesen Prozess verfügbar.", style=COLOR_GREY)
        else:
            for idx, (proc, prefix, is_target) in enumerate(self._family):
                if idx > 0:
                    out.append("\n")
                out.append(prefix, style=COLOR_DIM)
                tag = "★ " if is_target else ""
                name_style = f"bold {COLOR_ACCENT}" if is_target else COLOR_WHITE
                out.append(f"{tag}{proc.name}", style=name_style)
                out.append(
                    f"  [PID {proc.pid} · {proc.username} · CPU {proc.cpu_percent:.1f}% · RAM {format_bytes(proc.memory_rss_bytes, 1, compact=True)}]",
                    style=COLOR_ACCENT if is_target else COLOR_GREY,
                )

        with Vertical(classes="modal-box-wide"):
            yield Static(
                f"PROZESSBAUM — PID {self._entry.pid} ({self._entry.name}) — {len(self._family)} Prozesse",
                classes="modal-title",
            )
            yield Static(
                "Zeigt Elternkette bis zur Wurzel sowie alle untergeordneten Kindprozesse.",
                classes="modal-subtitle",
            )
            with VerticalScroll(classes="modal-scroll"):
                yield Static(out, classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Schließen (Esc)", id="close-btn", classes="modal-btn")

    def on_mount(self) -> None:
        self.query_one("#close-btn", Button).focus()

    def action_close_modal(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)


class LogViewerModal(ModalScreen[None]):
    """Scrollable Noir log viewer for systemd journalctl/status output."""

    BINDINGS = [
        Binding("escape", "close_modal", "Schließen"),
        Binding("q", "close_modal", "Schließen"),
    ]

    def __init__(self, title: str, content: str) -> None:
        super().__init__()
        self._title = title
        self._content = content

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box-wide"):
            yield Static(self._title, classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static(self._content or "(Keine Ausgabe)", classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Schließen (Esc)", id="close-btn", classes="modal-btn")

    def on_mount(self) -> None:
        self.query_one("#close-btn", Button).focus()

    def action_close_modal(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)


def _format_service_modal_option(entry: ServiceEntry) -> Text:
    line = Text()
    if entry.is_failed:
        st = "FEHLGESCHL."
        st_style = f"bold {COLOR_RED}"
    elif entry.is_active:
        st = f"aktiv ({entry.sub_state})"
        st_style = COLOR_GREEN
    else:
        st = f"inaktiv ({entry.sub_state})"
        st_style = COLOR_GREY

    auto = entry.unit_file_state
    line.append(f"{entry.name:<38}", style=COLOR_RED if entry.is_failed else COLOR_WHITE)
    line.append(f"  {st:<20}", style=st_style)
    line.append(f"  [{auto}]", style=COLOR_ACCENT if auto == "enabled" else COLOR_GREY)
    return line


class ServiceManagerModal(ModalScreen[Optional[tuple[str, str, str]]]):
    """F9 full systemd service manager dialog backed by a single OptionList."""

    BINDINGS = [
        Binding("escape", "close_modal", "Schließen"),
        Binding("f9", "close_modal", "Schließen"),
    ]

    def __init__(
        self,
        services: list[ServiceEntry],
        scope: str = "system",
        initial_service: Optional[str] = None,
    ) -> None:
        super().__init__()
        self._all_services = services
        self._scope = scope
        self._initial_service = initial_service
        self._filter_mode = "all"
        self._search = ""
        self._visible: list[ServiceEntry] = []

    def compose(self) -> ComposeResult:
        active_cnt = sum(1 for s in self._all_services if s.is_active)
        failed_cnt = sum(1 for s in self._all_services if s.is_failed)
        inactive_cnt = len(self._all_services) - active_cnt - failed_cnt

        with Vertical(classes="modal-box-wide"):
            yield Static(
                f"SYSTEMDIENSTE ({self._scope.upper()}) — "
                f"Aktiv: {active_cnt}  |  Inaktiv: {inactive_cnt}  |  Fehlgeschlagen: {failed_cnt}",
                classes="modal-title",
            )
            yield Input(
                placeholder="Dienst filtern (z.B. ssh, network, cron)…",
                id="svc-search",
                classes="modal-input",
            )
            yield OptionList(id="svc-modal-list", classes="modal-scroll", compact=True)
            with Horizontal(classes="modal-buttons"):
                yield Button("Start", id="act-start", classes="modal-btn")
                yield Button("Stop", id="act-stop", classes="modal-btn-danger")
                yield Button("Neustart", id="act-restart", classes="modal-btn")
                yield Button("Autostart", id="act-autostart", classes="modal-btn")
                yield Button("Protokoll", id="act-logs", classes="modal-btn")
                yield Button(
                    "User-Dienste" if self._scope == "system" else "System-Dienste",
                    id="act-scope",
                    classes="modal-btn",
                )
                yield Button("Schließen", id="act-close", classes="modal-btn")

    def on_mount(self) -> None:
        self._populate()
        self.query_one("#svc-modal-list", OptionList).focus()

    def _populate(self) -> None:
        ol = self.query_one("#svc-modal-list", OptionList)
        q = self._search.strip().lower()
        self._visible = [
            s
            for s in self._all_services
            if (not q or q in s.name.lower() or q in s.description.lower() or q in s.active_state.lower())
        ][:250]
        ol.set_options([Option(_format_service_modal_option(s), id=s.name) for s in self._visible])
        if self._visible:
            idx = 0
            if self._initial_service:
                for i, s in enumerate(self._visible):
                    if s.name == self._initial_service:
                        idx = i
                        break
            ol.highlighted = idx

    def _current_service(self) -> Optional[ServiceEntry]:
        ol = self.query_one("#svc-modal-list", OptionList)
        idx = ol.highlighted
        if idx is not None and 0 <= idx < len(self._visible):
            return self._visible[idx]
        return self._visible[0] if self._visible else None

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "svc-search":
            self._search = event.value
            self._populate()

    def action_close_modal(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "act-close":
            self.dismiss(None)
            return
        if bid == "act-scope":
            next_scope = "user" if self._scope == "system" else "system"
            self.dismiss(("toggle_scope", "", next_scope))
            return

        svc = self._current_service()
        if svc is None:
            return
        if bid == "act-start":
            self.dismiss(("start", svc.name, self._scope))
        elif bid == "act-stop":
            self.dismiss(("stop", svc.name, self._scope))
        elif bid == "act-restart":
            self.dismiss(("restart", svc.name, self._scope))
        elif bid == "act-autostart":
            act = "disable" if svc.is_enabled else "enable"
            self.dismiss((act, svc.name, self._scope))
        elif bid == "act-logs":
            self.dismiss(("logs", svc.name, self._scope))
