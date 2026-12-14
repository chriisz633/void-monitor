"""Integrated Noir Storage Manager Screen, Treemap, Live Inspector & Confirmation Modals."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Checkbox, ContentSwitcher, DataTable, Input, Static

from void_monitor.formatting import (
    COLOR_ACCENT,
    COLOR_DIM,
    COLOR_GREEN,
    COLOR_GREY,
    COLOR_RED,
    COLOR_WHITE,
    format_bytes,
    format_timestamp,
    metric_color,
    render_bar,
)
from void_monitor.models import ActionResult
from void_monitor.storage.analyzer import (
    StorageAnalyzer,
    sort_dir_entries,
    sort_file_entries,
)
from void_monitor.storage.browser import DirectoryBrowser
from void_monitor.storage.cleanup import CleanupScanner, delete_cleanup_candidate, is_safe_cleanup_target
from void_monitor.storage.drives import list_drives
from void_monitor.storage.file_actions import (
    copy_path_to_clipboard,
    delete_user_path,
    is_safe_user_delete_target,
    open_file_external,
    prune_deleted_from_scan_result,
    reveal_in_file_manager,
)
from void_monitor.storage.models import (
    CATEGORY_LABELS,
    STORAGE_CATEGORIES,
    BrowserEntry,
    CleanupCandidate,
    DriveInfo,
    InstalledPackage,
    ScanIssue,
    ScanProgress,
    ScanResult,
    ScannedDirEntry,
    ScannedFileEntry,
    UninstallPlan,
)
from void_monitor.storage.packages import SoftwareManager, sort_packages
from void_monitor.ui.modals import LogViewerModal
from void_monitor.ui.widgets.header_bar import HeaderBar
from void_monitor.ui.widgets.nav_bar import NavMenuBar
from void_monitor.ui.widgets.treemap import StorageTreemap, TreemapItem

_TAB_ORDER: tuple[tuple[str, str, str], ...] = (
    ("drives", "1 Laufwerke", "view-drives"),
    ("analysis", "2 Analyse", "view-analysis"),
    ("browser", "3 Dateibrowser", "view-browser"),
    ("software", "4 Software", "view-software"),
    ("cleanup", "5 Bereinigung", "view-cleanup"),
)

_MANAGED_PKG_PATH_PREFIXES: tuple[str, ...] = (
    "/usr/",
    "/bin/",
    "/sbin/",
    "/lib/",
    "/lib32/",
    "/lib64/",
    "/opt/",
    "/snap/",
    "/var/lib/flatpak/app/",
)


@dataclass(slots=True)
class SelectedStorageTarget:
    """Unified selection model connecting tables, treemap, and live inspector."""

    kind: str  # "file" | "dir" | "pkg"
    name: str
    path: str
    parent_dir: str
    logical_bytes: int
    allocated_bytes: int
    file_type: str
    mtime: float
    is_protected: bool = False
    is_symlink: bool = False
    file_count: int = 0
    package: Optional[InstalledPackage] = None


class PackageUninstallModal(ModalScreen[Optional[tuple[bool, bool]]]):
    """Safety confirmation dialog for native package uninstallation with explicit dependency consent."""

    BINDINGS = [
        Binding("escape", "cancel", "Abbrechen"),
        Binding("n", "cancel", "Abbrechen"),
    ]

    def __init__(self, plan: UninstallPlan) -> None:
        super().__init__()
        self._plan = plan

    def compose(self) -> ComposeResult:
        p = self._plan.package
        size_s = format_bytes(p.size_bytes, 1) if p.size_bytes is not None else "N/A"
        cmd_s = " ".join(self._plan.command_argv) if self._plan.command_argv else "(blockiert)"
        info_s = p.description or p.status

        body = (
            f"Paket / ID:    {self._plan.target_id}\n"
            f"Anzeigename:   {p.name}\n"
            f"Version:       {p.version}\n"
            f"Paketmanager:  {self._plan.manager} ({p.installation_scope})\n"
            f"Größe:         {size_s}\n"
            f"Paketinfo:     {info_s}\n"
            f"Befehl:        {cmd_s}\n"
            f"Rechte-Modus:  {self._plan.elevation_method}"
        )

        with Vertical(classes="modal-box"):
            yield Static(f"PAKET DEINSTALLIEREN — {self._plan.target_id}", classes="modal-title")
            if self._plan.hard_blocked:
                yield Static(f"! {self._plan.block_reason}", classes="modal-warning")
            elif self._plan.warning:
                yield Static(f"! {self._plan.warning}", classes="modal-warning")

            yield Static(body, classes="modal-body")

            if self._plan.additional_removals and not self._plan.hard_blocked:
                deps_preview = ", ".join(self._plan.additional_removals[:25])
                if len(self._plan.additional_removals) > 25:
                    deps_preview += f" … (+{len(self._plan.additional_removals) - 25} weitere)"
                yield Static(
                    f"ACHTUNG: Zusätzlich werden {len(self._plan.additional_removals)} abhängige Pakete entfernt:\n{deps_preview}",
                    classes="modal-warning",
                )
                yield Checkbox(
                    "Ich stimme dem Entfernen ALLER aufgeführten abhängigen Pakete ausdrücklich zu",
                    value=False,
                    id="dep-consent-check",
                )

            yield Static("", id="pkg-modal-error", classes="modal-warning")
            with Horizontal(classes="modal-buttons"):
                yield Button("Abbrechen (Esc)", id="cancel-btn", classes="modal-btn")
                if not self._plan.hard_blocked:
                    yield Button("Endgültig deinstallieren", id="confirm-btn", classes="modal-btn-danger")

    def on_mount(self) -> None:
        self.query_one("#cancel-btn", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "confirm-btn":
            self.dismiss(None)
            return
        if self._plan.hard_blocked:
            self.dismiss(None)
            return
        allow_deps = True
        if self._plan.additional_removals:
            cb = self.query_one("#dep-consent-check", Checkbox)
            if not cb.value:
                self.query_one("#pkg-modal-error", Static).update(
                    "Bitte zuerst die Entfernung der zusätzlichen abhängigen Pakete bestätigen."
                )
                return
            allow_deps = True
        self.dismiss((True, allow_deps))


class FileDeleteConfirmModal(ModalScreen[bool]):
    """Safety confirmation dialog for deleting a single selected file, symlink, or user directory."""

    BINDINGS = [
        Binding("escape", "cancel", "Abbrechen"),
        Binding("n", "cancel", "Abbrechen"),
    ]

    def __init__(
        self,
        name: str,
        path: str,
        is_dir: bool,
        allocated_bytes: int,
        logical_bytes: int,
        file_type: str = "",
        blocked_reason: str = "",
        is_symlink: bool = False,
    ) -> None:
        super().__init__()
        self._name = name
        self._path = path
        self._is_dir = is_dir
        self._allocated_bytes = allocated_bytes
        self._logical_bytes = logical_bytes
        self._file_type = file_type
        self._blocked_reason = blocked_reason
        self._is_symlink = is_symlink

    def compose(self) -> ComposeResult:
        if self._is_symlink:
            title = "SYMBOLISCHEN LINK ENTFERNEN"
            kind_desc = "Symbolischer Link (nur Link wird entfernt, Ziel bleibt unberührt)"
        elif self._is_dir:
            title = "ORDNER LÖSCHEN BESTÄTIGEN"
            kind_desc = "Ordner (ohne Symlink-Verfolgung)"
        else:
            title = "DATEI LÖSCHEN BESTÄTIGEN"
            kind_desc = f"Datei ({self._file_type or 'Unbekannt'})"

        body = (
            f"Dateiname:         {self._name}\n"
            f"Vollständiger Pfad:{self._path}\n"
            f"Elementtyp:        {kind_desc}\n"
            f"Freizugeben:       {format_bytes(self._allocated_bytes, 2)} ({self._allocated_bytes} B)\n"
            f"Logische Größe:    {format_bytes(self._logical_bytes, 2)} ({self._logical_bytes} B)"
        )

        with Vertical(classes="modal-box"):
            yield Static(title, classes="modal-title")
            if self._blocked_reason:
                yield Static(f"! {self._blocked_reason}", classes="modal-warning")
            elif self._is_symlink:
                yield Static(
                    "! HINWEIS: Es wird ausschließlich der symbolische Link selbst entfernt — das verknüpfte Ziel wird NICHT gelöscht.",
                    classes="modal-warning",
                )
            else:
                yield Static(
                    "! ACHTUNG: Dieses ausgewählte Element wird endgültig vom Datenträger gelöscht.",
                    classes="modal-warning",
                )
            yield Static(body, classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Abbrechen (Esc)", id="cancel-btn", classes="modal-btn")
                if not self._blocked_reason:
                    btn_lbl = "Link entfernen" if self._is_symlink else "Endgültig löschen"
                    yield Button(btn_lbl, id="confirm-btn", classes="modal-btn-danger")

    def on_mount(self) -> None:
        self.query_one("#cancel-btn", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "confirm-btn" and not self._blocked_reason:
            self.dismiss(True)
        else:
            self.dismiss(False)


class ScanIssuesModal(ModalScreen[None]):
    """Grouped viewer for permission-skipped folders, vanished transient files, and real errors."""

    BINDINGS = [
        Binding("escape", "close_modal", "Schließen"),
        Binding("enter", "close_modal", "Schließen"),
    ]

    def __init__(self, result: ScanResult) -> None:
        super().__init__()
        self._result = result

    def compose(self) -> ComposeResult:
        r = self._result
        lines: list[str] = [
            f"Gescanntes Ziel:   {r.root_path}",
            f"Keine Berechtigung:{r.permission_errors} (PermissionError — ohne Root-Rechte bei 0700-Systemordnern erwartbar)",
            f"Verschwunden:      {r.vanished_count} (FileNotFoundError — kurzlebige Dateien während des Scans)",
            f"Echte Fehler:      {r.other_errors} (unerwartete Dateisystem-/OS-Fehler)",
        ]
        if r.is_size_incomplete:
            lines.append(
                f"\n! HINWEIS ZUR GRÖSSE: Belegt ≥ {format_bytes(r.total_allocated_bytes, 1)} "
                "(unvollständig, da nicht lesbare bzw. übersprungene Ordner nicht summiert werden konnten)."
            )

        if r.issue_groups:
            lines.append("\n── GRUPPIERT NACH URSACHE & VERZEICHNISBEREICH ──")
            kind_labels = {
                "permission": "Keine Berechtigung",
                "vanished": "Verschwunden",
                "error": "Echter Fehler",
            }
            for gkey, count in sorted(r.issue_groups.items(), key=lambda kv: (-kv[1], kv[0])):
                k_part, p_part = gkey.split(":", 1) if ":" in gkey else ("info", gkey)
                lines.append(f"  [{kind_labels.get(k_part, k_part):18s}] {count:5d}×  {p_part}")

        if r.issues:
            lines.append(f"\n── EINZELPROTOKOLL ({len(r.issues)} gespeichert) ──")
            for iss in r.issues:
                lines.append(f"  [{iss.exc_type}:{iss.errno_name}] {iss.path} — {iss.message}")
            if r.issues_truncated > 0:
                lines.append(
                    f"\n  … +{r.issues_truncated} weitere Einträge aus Speichergründen gekürzt (Gesamtzähler oben sind exakt)."
                )
        else:
            lines.append("\nKeine Hinweise oder Fehler bei diesem Scan aufgetreten.")

        with Vertical(classes="modal-box-wide"):
            yield Static("SCAN-HINWEISE & FEHLERANALYSE", classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static("\n".join(lines), id="scan-issues-body", classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Schließen (Esc)", id="close-btn", classes="modal-btn")

    def on_mount(self) -> None:
        self.query_one("#close-btn", Button).focus()

    def action_close_modal(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, _event: Button.Pressed) -> None:
        self.dismiss(None)


class CleanupConfirmModal(ModalScreen[bool]):
    """Strict single-target confirmation dialog for storage cleanup deletion."""

    BINDINGS = [
        Binding("escape", "cancel", "Abbrechen"),
        Binding("n", "cancel", "Abbrechen"),
    ]

    def __init__(self, candidate: CleanupCandidate, blocked_reason: str = "") -> None:
        super().__init__()
        self._candidate = candidate
        self._blocked_reason = blocked_reason

    def compose(self) -> ComposeResult:
        c = self._candidate
        body = (
            f"Kategorie:     {c.category}\n"
            f"Element:       {c.name}\n"
            f"Exakter Pfad:  {c.path}\n"
            f"Freizugeben:   {format_bytes(c.allocated_bytes, 1)} (Logisch: {format_bytes(c.logical_bytes, 1)})\n"
            f"Dateien:       {c.item_count}\n"
            f"Schreibrecht:  {'Ja' if c.writable else 'Nein'}\n"
            f"Grund:         {c.reason}"
        )
        with Vertical(classes="modal-box"):
            yield Static("SPEICHERBEREINIGUNG BESTÄTIGEN", classes="modal-title")
            if self._blocked_reason:
                yield Static(f"! {self._blocked_reason}", classes="modal-warning")
            else:
                yield Static(
                    "! Nur genau dieses ausgewählte Element wird dauerhaft gelöscht.",
                    classes="modal-warning",
                )
            yield Static(body, classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                yield Button("Abbrechen (Esc)", id="cancel-btn", classes="modal-btn")
                if not self._blocked_reason and c.writable:
                    yield Button("Dauerhaft löschen", id="confirm-btn", classes="modal-btn-danger")

    def on_mount(self) -> None:
        self.query_one("#cancel-btn", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm-btn")


class StorageFileDetailModal(ModalScreen[None]):
    """Displays complete metadata & safe quick actions for one scanned file or folder."""

    BINDINGS = [
        Binding("escape", "close_modal", "Schließen"),
        Binding("enter", "close_modal", "Schließen"),
    ]

    def __init__(self, title: str, details: str, action_path: Optional[str] = None) -> None:
        super().__init__()
        self._title = title
        self._details = details
        self._action_path = action_path

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Static(self._title, classes="modal-title")
            with VerticalScroll(classes="modal-scroll"):
                yield Static(self._details, classes="modal-body")
            with Horizontal(classes="modal-buttons"):
                if self._action_path:
                    yield Button("Datei öffnen", id="modal-open-btn", classes="modal-btn")
                    yield Button("Dateimanager", id="modal-reveal-btn", classes="modal-btn")
                    yield Button("Pfad kopieren", id="modal-copy-btn", classes="modal-btn")
                yield Button("Schließen (Esc)", id="close-btn", classes="modal-btn")

    def on_mount(self) -> None:
        self.query_one("#close-btn", Button).focus()

    def action_close_modal(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "modal-open-btn" and self._action_path:
            res = open_file_external(self._action_path)
            self.app.notify(res.message, severity="information" if res.ok else "warning")
            return
        if bid == "modal-reveal-btn" and self._action_path:
            res = reveal_in_file_manager(self._action_path)
            self.app.notify(res.message, severity="information" if res.ok else "warning")
            return
        if bid == "modal-copy-btn" and self._action_path:
            res = copy_path_to_clipboard(self.app, self._action_path)
            self.app.notify(res.message, severity="information" if res.ok else "warning")
            return
        self.dismiss(None)


class StorageDetailInspector(Vertical):
    """Live Noir Detail & Action Inspector for files, folders, and installed applications."""

    def __init__(self, prefix: str, id: Optional[str] = None) -> None:
        super().__init__(id=id, classes="storage-inspector")
        self._prefix = prefix
        self._target: Optional[SelectedStorageTarget] = None
        self._compact = False

    def compose(self) -> ComposeResult:
        yield Static(
            "ELEMENTDETAILS — Datei, Ordner oder installierte Anwendung in der Liste/Treemap wählen.",
            id=f"{self._prefix}-inspector-meta",
            classes="inspector-meta",
        )
        with Horizontal(id=f"{self._prefix}-inspector-actions", classes="inspector-actions"):
            yield Button("Datei öffnen", id=f"{self._prefix}-btn-open-file", classes="noir-act-btn")
            yield Button("Ordner öffnen", id=f"{self._prefix}-btn-open-folder", classes="noir-act-btn")
            yield Button("Im Dateimanager", id=f"{self._prefix}-btn-reveal-fm", classes="noir-act-btn")
            yield Button("Pfad kopieren", id=f"{self._prefix}-btn-copy-path", classes="noir-act-btn")
            yield Button("Löschen [Del]", id=f"{self._prefix}-btn-delete", classes="noir-act-btn-danger")
            yield Button("DEINSTALLIEREN [D]", id=f"{self._prefix}-btn-uninstall", classes="noir-act-btn-danger")

    @property
    def current_target(self) -> Optional[SelectedStorageTarget]:
        return self._target

    def set_compact_mode(self, compact: bool) -> None:
        if self._compact == compact:
            return
        self._compact = compact
        self._sync_button_labels()

    def _sync_button_labels(self) -> None:
        t = self._target
        is_dir = bool(t and t.kind == "dir")
        open_btn = self.query_one(f"#{self._prefix}-btn-open-file", Button)
        folder_btn = self.query_one(f"#{self._prefix}-btn-open-folder", Button)
        reveal_btn = self.query_one(f"#{self._prefix}-btn-reveal-fm", Button)
        copy_btn = self.query_one(f"#{self._prefix}-btn-copy-path", Button)
        del_btn = self.query_one(f"#{self._prefix}-btn-delete", Button)
        uninst_btn = self.query_one(f"#{self._prefix}-btn-uninstall", Button)

        if self._compact:
            open_btn.label = "Betreten" if is_dir else "Öffnen"
            folder_btn.label = "Ordner"
            reveal_btn.label = "Explore"
            copy_btn.label = "Pfad"
            del_btn.label = "Löschen"
            uninst_btn.label = "DEINSTALL [D]"
        else:
            open_btn.label = "Ordner betreten [Enter]" if is_dir else "Datei öffnen"
            folder_btn.label = "Ordner öffnen"
            reveal_btn.label = "Im Dateimanager"
            copy_btn.label = "Pfad kopieren"
            del_btn.label = "Löschen [Del]"
            uninst_btn.label = "DEINSTALLIEREN [D]"

    def update_target(self, target: Optional[SelectedStorageTarget]) -> None:
        self._target = target
        meta = self.query_one(f"#{self._prefix}-inspector-meta", Static)
        open_btn = self.query_one(f"#{self._prefix}-btn-open-file", Button)
        folder_btn = self.query_one(f"#{self._prefix}-btn-open-folder", Button)
        reveal_btn = self.query_one(f"#{self._prefix}-btn-reveal-fm", Button)
        copy_btn = self.query_one(f"#{self._prefix}-btn-copy-path", Button)
        del_btn = self.query_one(f"#{self._prefix}-btn-delete", Button)
        uninst_btn = self.query_one(f"#{self._prefix}-btn-uninstall", Button)

        if target is None:
            meta.update(
                Text("ELEMENTDETAILS — Keine Auswahl aktiv. Zeile oder Treemap-Kachel auswählen.", style=COLOR_GREY)
            )
            for b in (open_btn, folder_btn, reveal_btn, copy_btn, del_btn):
                b.disabled = True
                b.display = True
            uninst_btn.disabled = True
            uninst_btn.display = False
            self._sync_button_labels()
            return

        txt = Text()
        if target.kind == "pkg" and target.package is not None:
            pkg = target.package
            size_s = format_bytes(pkg.size_bytes, 2) if pkg.size_bytes is not None else "N/A"
            info_s = pkg.description or pkg.status
            if pkg.is_protected:
                info_s = f"SYSTEMSCHUTZ AKTIV │ {info_s}"

            txt.append("[INSTALLIERTE ANWENDUNG] ", style=f"bold {COLOR_RED if pkg.is_protected else COLOR_ACCENT}")
            txt.append("Paketname: ", style=COLOR_GREY)
            txt.append(f"{pkg.name}", style=f"bold {COLOR_WHITE}")
            if pkg.raw_id != pkg.name:
                txt.append(f" ({pkg.raw_id})", style=COLOR_GREY)
            txt.append("  │  Version: ", style=COLOR_GREY)
            txt.append(pkg.version, style=COLOR_WHITE)
            txt.append("  │  Paketmanager: ", style=COLOR_GREY)
            txt.append(f"{pkg.manager} ({pkg.installation_scope})\n", style=COLOR_ACCENT)
            txt.append("Installationsgröße: ", style=COLOR_GREY)
            txt.append(size_s, style=f"bold {COLOR_WHITE}")
            txt.append("  │  Paketinfos: ", style=COLOR_GREY)
            txt.append(info_s, style=COLOR_RED if pkg.is_protected else COLOR_GREEN)

            open_btn.display = False
            open_btn.disabled = True
            folder_btn.display = False
            folder_btn.disabled = True
            reveal_btn.display = False
            reveal_btn.disabled = True
            copy_btn.display = True
            copy_btn.disabled = False
            del_btn.display = False
            del_btn.disabled = True
            uninst_btn.display = True
            uninst_btn.disabled = False
        else:
            badge = "[ORDNER]" if target.kind == "dir" else ("[SYMLINK]" if target.is_symlink else "[DATEI]")
            badge_style = f"bold {COLOR_RED}" if target.is_protected else f"bold {COLOR_ACCENT}"
            alloc_s = format_bytes(target.allocated_bytes, 2)
            logic_s = format_bytes(target.logical_bytes, 2)
            type_s = f"{target.file_type} ({target.file_count} Dateien)" if target.kind == "dir" and target.file_count else target.file_type
            mtime_s = format_timestamp(target.mtime) if target.mtime > 0 else "—"

            txt.append(f"{badge} ", style=badge_style)
            if target.is_protected:
                txt.append("[SYSTEMGESCHÜTZT] ", style=f"bold {COLOR_RED}")
            txt.append("Dateiname: ", style=COLOR_GREY)
            txt.append(target.name, style=f"bold {COLOR_WHITE}")
            txt.append("  │  Dateityp: ", style=COLOR_GREY)
            txt.append(type_s, style=COLOR_ACCENT)
            txt.append("  │  Belegt (Disk): ", style=COLOR_GREY)
            txt.append(alloc_s, style=f"bold {COLOR_WHITE}")
            txt.append("  │  Dateigröße (Logisch): ", style=COLOR_GREY)
            txt.append(logic_s, style=COLOR_WHITE)
            txt.append("\nVollständiger Pfad: ", style=COLOR_GREY)
            txt.append(target.path, style=COLOR_WHITE)
            txt.append("\nZugehöriger Ordner: ", style=COLOR_GREY)
            txt.append(target.parent_dir, style=COLOR_GREY)
            txt.append("  │  Änderungsdatum: ", style=COLOR_GREY)
            txt.append(mtime_s, style=COLOR_GREY)

            has_pkg = target.package is not None
            if has_pkg and target.package is not None:
                p = target.package
                sz = format_bytes(p.size_bytes, 1) if p.size_bytes is not None else "N/A"
                txt.append("\nInstalliertes Paket: ", style=COLOR_GREY)
                txt.append(
                    f"{p.raw_id} ({p.version}, {p.manager}, Größe: {sz})",
                    style=f"bold {COLOR_ACCENT}",
                )

            open_btn.display = True
            open_btn.disabled = target.is_symlink
            folder_btn.display = True
            folder_btn.disabled = False
            reveal_btn.display = True
            reveal_btn.disabled = False
            copy_btn.display = True
            copy_btn.disabled = False

            # Strict separation: only show DEINSTALLIEREN for verified installed packages;
            # never raw-delete files owned by a native package!
            if has_pkg:
                del_btn.display = False
                del_btn.disabled = True
                uninst_btn.display = True
                uninst_btn.disabled = False
            else:
                del_btn.display = True
                del_btn.disabled = False
                uninst_btn.display = False
                uninst_btn.disabled = True

        meta.update(txt)
        self._sync_button_labels()


class StorageManagerScreen(Screen[None]):
    """Full Noir Storage Manager screen integrated inside VOID System Monitor."""

    BINDINGS = [
        Binding("1", "tab_drives", "1 Laufwerke"),
        Binding("2", "tab_analysis", "2 Analyse"),
        Binding("3", "tab_browser", "3 Browser"),
        Binding("4", "tab_software", "4 Software"),
        Binding("5", "tab_cleanup", "5 Bereinigung"),
        Binding("f5", "refresh_active", "Aktualisieren"),
        Binding("r", "refresh_active", "Aktualisieren"),
        Binding("f7", "cycle_sort", "Sortieren"),
        Binding("v", "cycle_view_mode", "Ansicht"),
        Binding("e", "show_scan_issues", "Hinweise/Fehler"),
        Binding("d", "uninstall_selected", "Deinstallieren"),
        Binding("delete", "delete_selected", "Löschen"),
        Binding("x", "cancel_scan", "Scan abbrechen"),
        Binding("backspace", "navigate_back", "Zurück"),
        Binding("escape", "close_screen", "Zurück"),
        Binding("f9", "open_services_dialog", "Dienste", priority=True),
        Binding("f10", "quit_void", "Beenden", priority=True),
    ]

    def __init__(self, initial_path: Optional[str] = None) -> None:
        super().__init__(id="storage-screen")
        self._active_tab = "drives"
        self._default_path = initial_path or str(Path.home())

        self._drives: list[DriveInfo] = []
        self._analyzer = StorageAnalyzer()
        self._scan_cancel_event = threading.Event()
        self._scan_running = False
        self._scan_result: Optional[ScanResult] = None
        self._last_scan_progress: Optional[ScanProgress] = None
        self._last_cat_progress_ui_ts: float = 0.0
        self._cat_col_width: int = 23
        self._analysis_view_key = "top10_files"
        self._analysis_sort = "size"
        self._analysis_view_mode = "split"  # "split" | "treemap" | "table"
        self._analysis_targets: list[SelectedStorageTarget] = []
        self._syncing_selection = False
        self._selected_analysis_index = 0

        self._browser = DirectoryBrowser()
        self._browser_path = self._default_path
        self._browser_entries: list[BrowserEntry] = []
        self._browser_sort = "size"
        self._browser_measuring = False
        self._browser_cancel_event = threading.Event()

        self._software_mgr = SoftwareManager()
        self._detected_managers: list[str] = []
        self._all_packages: list[InstalledPackage] = []
        self._visible_packages: list[InstalledPackage] = []
        self._packages_loaded = False
        self._packages_loading = False
        self._pkg_sort = "size"
        self._pkg_search = ""

        self._cleanup_scanner = CleanupScanner()
        self._cleanup_candidates: list[CleanupCandidate] = []

        self._header = HeaderBar()
        self._nav_bar = NavMenuBar(active="storage")
        self._toast = Static("", id="storage-toast")
        self._toast_timer = None

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._nav_bar

        with Horizontal(id="storage-tab-bar"):
            for tab_id, label, _ in _TAB_ORDER:
                cls = "storage-tab-btn active" if tab_id == "drives" else "storage-tab-btn"
                yield Button(label, id=f"tab-btn-{tab_id}", classes=cls)

        with ContentSwitcher(initial="view-drives", id="storage-content"):
            # 1. Drives Overview
            with Vertical(id="view-drives", classes="storage-pane"):
                yield Static("LAUFWERKE & PARTITIONEN", classes="storage-section-title")
                yield DataTable(id="drives-table", cursor_type="row", zebra_stripes=False)
                yield Static("", id="drive-detail-box", classes="storage-info-box")
                with Horizontal(classes="storage-action-bar"):
                    yield Button("Laufwerk analysieren [Enter]", id="btn-drive-analyze", classes="noir-act-btn-accent")
                    yield Button("Im Dateibrowser öffnen", id="btn-drive-browse", classes="noir-act-btn")
                    yield Button("Aktualisieren [R]", id="btn-drive-refresh", classes="noir-act-btn")

            # 2. Storage Analysis (Summary + Category Navigator + Table + Treemap + Live Inspector)
            with Vertical(id="view-analysis", classes="storage-pane"):
                with Horizontal(id="scan-controls", classes="storage-action-bar"):
                    yield Input(value=self._default_path, placeholder="Zielpfad analysieren…", id="scan-path-input")
                    yield Button("Scan", id="btn-scan-start", classes="noir-act-btn-accent")
                    yield Button("Abbruch [X]", id="btn-scan-cancel", classes="noir-act-btn-danger")
                    yield Button("Sort: Größe ↓", id="btn-scan-sort", classes="noir-act-btn")
                    yield Button("Ansicht: Split [V]", id="btn-scan-view", classes="noir-act-btn")
                yield Static(
                    "Bereit zur Speicheranalyse — Zielpfad eingeben oder Laufwerk wählen.",
                    id="scan-status-line",
                    classes="storage-status-line",
                )
                with Horizontal(id="analysis-summary-strip", classes="noir-compact-bar hidden"):
                    yield Button("Größte Datei: —", id="btn-largest-file", classes="noir-summary-chip")
                    yield Button("Größter Ordner: —", id="btn-largest-dir", classes="noir-summary-chip")
                    yield Button("Hinweise: 0", id="btn-scan-issues", classes="noir-summary-chip")
                    yield Static("", id="summary-top-cats", classes="noir-summary-cats")
                with Horizontal(id="analysis-split"):
                    with Vertical(id="analysis-left"):
                        yield Static("KATEGORIEN, TOP-LISTEN & APPS", classes="storage-section-title")
                        yield DataTable(id="analysis-cat-table", cursor_type="row", zebra_stripes=False)
                    with Vertical(id="analysis-right"):
                        yield Static("ELEMENTE — AUSWAHL FÜR DETAILS & AKTIONEN", id="analysis-items-title", classes="storage-section-title")
                        yield DataTable(id="analysis-items-table", cursor_type="row", zebra_stripes=False)
                        yield StorageTreemap(id="analysis-treemap")
                        yield StorageDetailInspector(prefix="an", id="analysis-inspector")

            # 3. Interactive Directory Browser
            with Vertical(id="view-browser", classes="storage-pane"):
                yield Static("", id="browser-header-line", classes="storage-status-line")
                with Horizontal(id="browser-actions", classes="storage-action-bar"):
                    yield Button("↑ Hoch [Back]", id="btn-browser-up", classes="noir-act-btn")
                    yield Button("Ordnergrößen messen", id="btn-browser-measure", classes="noir-act-btn-accent")
                    yield Button("Hier scannen", id="btn-browser-analyze", classes="noir-act-btn")
                    yield Button("Sort: Größe ↓", id="btn-browser-sort", classes="noir-act-btn")
                    yield Button("Aktualisieren [R]", id="btn-browser-refresh", classes="noir-act-btn")
                yield DataTable(id="browser-table", cursor_type="row", zebra_stripes=False)
                yield StorageDetailInspector(prefix="br", id="browser-inspector")

            # 4. Native Software Manager
            with Vertical(id="view-software", classes="storage-pane"):
                yield Static("SOFTWARE MANAGER — Suche & Paketverwaltung", id="pkg-header-line", classes="storage-status-line")
                with Horizontal(id="pkg-controls", classes="storage-action-bar"):
                    yield Input(placeholder="Programm / Paket filtern…", id="pkg-search-input")
                    yield Button("Sort: Größe ↓", id="btn-pkg-sort", classes="noir-act-btn")
                    yield Button("Deinstallieren [D]", id="btn-pkg-uninstall", classes="noir-act-btn-danger")
                    yield Button("Neu laden [R]", id="btn-pkg-refresh", classes="noir-act-btn")
                yield DataTable(id="pkg-table", cursor_type="row", zebra_stripes=False)

            # 5. Cleanup Candidates
            with Vertical(id="view-cleanup", classes="storage-pane"):
                yield Static(
                    "SPEICHERBEREINIGUNG — Nur manuelle Einzelbestätigung, keine automatische Löschung",
                    id="cleanup-header-line",
                    classes="storage-status-line",
                )
                with Horizontal(classes="storage-action-bar"):
                    yield Button("Speicherfresser scannen [R]", id="btn-cleanup-scan", classes="noir-act-btn-accent")
                    yield Button("Auswahl löschen [Del]", id="btn-cleanup-delete", classes="noir-act-btn-danger")
                yield DataTable(id="cleanup-table", cursor_type="row", zebra_stripes=False)

        yield self._toast
        yield Static(
            "1-5 Bereich │ Enter Öffnen │ Backspace Zurück │ D Deinstallieren │ Del Löschen │ V Treemap │ X Stopp │ Esc Monitor",
            id="storage-footer",
        )

    async def on_mount(self) -> None:
        self._init_tables()
        if hasattr(self.app, "_last_snapshot") and self.app._last_snapshot is not None:
            self._header.update_system(self.app._last_snapshot.system)
        self._apply_responsive_layout(self.size.width, self.size.height)
        self.run_worker(self._load_drives_async(), exclusive=True, group="storage-drives")
        self.run_worker(self._load_browser_async(self._browser_path), exclusive=True, group="storage-browser")
        self.query_one("#drives-table", DataTable).focus()

    def on_resize(self, event) -> None:
        self._apply_responsive_layout(event.size.width, event.size.height)

    def _apply_responsive_layout(self, width: int, height: int) -> None:
        """Adapt left sidebar width, treemap visibility, and compact action labels to viewport."""
        try:
            left = self.query_one("#analysis-left", Vertical)
            treemap = self.query_one("#analysis-treemap", StorageTreemap)
            items_tbl = self.query_one("#analysis-items-table", DataTable)
            an_insp = self.query_one("#analysis-inspector", StorageDetailInspector)
            br_insp = self.query_one("#browser-inspector", StorageDetailInspector)
            btn_sort = self.query_one("#btn-scan-sort", Button)
            btn_view = self.query_one("#btn-scan-view", Button)
        except Exception:
            return

        if width >= 124:
            left.styles.width = 43
            target_cat_w = 23
        elif width >= 96:
            left.styles.width = 37
            target_cat_w = 17
        else:
            left.styles.width = 30
            target_cat_w = 10

        if target_cat_w != self._cat_col_width:
            self._cat_col_width = target_cat_w
            self._reset_cat_table_columns()
            if self._scan_running and self._last_scan_progress is not None:
                self._render_live_scan_progress(self._last_scan_progress)
            elif self._scan_result is not None or self._active_tab == "analysis":
                self._populate_analysis_tables()

        compact = width < 108
        an_insp.set_compact_mode(compact)
        br_insp.set_compact_mode(compact)

        sort_lbls = {"size": "Größe ↓", "type": "Typ", "location": "Pfad", "mtime": "Datum"}
        btn_sort.label = f"Sort: {sort_lbls.get(self._analysis_sort, 'Größe ↓')}"
        view_lbls = {"split": "Split", "treemap": "Treemap", "table": "Tabelle"}
        btn_view.label = (
            f"{view_lbls[self._analysis_view_mode]} [V]"
            if compact
            else f"Ansicht: {view_lbls[self._analysis_view_mode]} [V]"
        )

        # In compact height terminals (< 26 rows), split mode prioritizes Table + Inspector cleanly;
        # switching view mode to 'treemap' forces graphic view (proportional bar fallback at <6 rows).
        if self._analysis_view_mode == "treemap":
            items_tbl.add_class("hidden")
            treemap.remove_class("hidden")
            treemap.add_class("treemap-full")
        elif self._analysis_view_mode == "table" or height < 26:
            items_tbl.remove_class("hidden")
            treemap.remove_class("treemap-full")
            treemap.add_class("hidden")
        else:
            items_tbl.remove_class("hidden")
            treemap.remove_class("treemap-full")
            treemap.remove_class("hidden")

        if self._scan_result is not None:
            self._refresh_analysis_summary_header()

    def on_unmount(self) -> None:
        self._scan_cancel_event.set()
        self._browser_cancel_event.set()

    def _reset_cat_table_columns(self) -> None:
        dt_cats = self.query_one("#analysis-cat-table", DataTable)
        dt_cats.clear(columns=True)
        dt_cats.add_column("Kategorie", width=self._cat_col_width)
        dt_cats.add_column("Belegt", width=8)
        dt_cats.add_column("Anteil", width=6)

    def _init_tables(self) -> None:
        dt_drives = self.query_one("#drives-table", DataTable)
        dt_drives.add_columns("Gerät", "Mountpoint", "Typ", "FS", "Gesamt", "Belegt", "Frei", "Auslastung")

        self._reset_cat_table_columns()

        dt_items = self.query_one("#analysis-items-table", DataTable)
        dt_items.add_columns("Element", "Belegt", "Anteil", "Logisch", "Typ / Version", "Ordner / Bereich", "Geändert")

        dt_browser = self.query_one("#browser-table", DataTable)
        dt_browser.add_columns("Name", "Typ / Status", "Belegt", "Logisch", "Geändert")

        dt_pkg = self.query_one("#pkg-table", DataTable)
        dt_pkg.add_columns("Programmname", "Version", "Manager", "Größe", "Status")

        dt_clean = self.query_one("#cleanup-table", DataTable)
        dt_clean.add_columns("Kategorie", "Element", "Pfad", "Freigebbar", "Dateien", "Geändert", "Rechte")

    def _show_toast(self, msg: str, status: str = "info", duration: float = 4.0) -> None:
        self._toast.remove_class("ok", "error")
        if status == "ok":
            self._toast.add_class("ok")
        elif status == "error":
            self._toast.add_class("error")
        self._toast.update(msg)
        self._toast.add_class("visible")
        if self._toast_timer is not None:
            self._toast_timer.stop()
        self._toast_timer = self.set_timer(duration, lambda: self._toast.remove_class("visible"))

    def on_nav_menu_bar_navigate(self, event: NavMenuBar.Navigate) -> None:
        if event.target == "dashboard":
            self.action_close_screen()
        elif event.target == "services":
            self.action_open_services_dialog()

    def _switch_tab(self, tab_id: str) -> None:
        self._active_tab = tab_id
        for tid, _, view_id in _TAB_ORDER:
            btn = self.query_one(f"#tab-btn-{tid}", Button)
            btn.set_class(tid == tab_id, "active")
            if tid == tab_id:
                self.query_one("#storage-content", ContentSwitcher).current = view_id

        if tab_id == "drives":
            if not self._drives:
                self.run_worker(self._load_drives_async(), exclusive=True, group="storage-drives")
            self.query_one("#drives-table", DataTable).focus()
        elif tab_id == "analysis":
            if self._scan_result is None and not self._scan_running:
                self._populate_analysis_tables()
            self.query_one("#analysis-cat-table", DataTable).focus()
        elif tab_id == "browser":
            self.query_one("#browser-table", DataTable).focus()
        elif tab_id == "software":
            if not self._all_packages and not self._packages_loading:
                self.run_worker(self._load_packages_async(), exclusive=True, group="storage-software")
            self.query_one("#pkg-table", DataTable).focus()
        elif tab_id == "cleanup":
            if not self._cleanup_candidates:
                self.run_worker(self._load_cleanup_async(), exclusive=True, group="storage-cleanup")
            self.query_one("#cleanup-table", DataTable).focus()

    def action_tab_drives(self) -> None:
        if not isinstance(self.focused, Input):
            self._switch_tab("drives")

    def action_tab_analysis(self) -> None:
        if not isinstance(self.focused, Input):
            self._switch_tab("analysis")

    def action_tab_browser(self) -> None:
        if not isinstance(self.focused, Input):
            self._switch_tab("browser")

    def action_tab_software(self) -> None:
        if not isinstance(self.focused, Input):
            self._switch_tab("software")

    def action_tab_cleanup(self) -> None:
        if not isinstance(self.focused, Input):
            self._switch_tab("cleanup")

    def action_close_screen(self) -> None:
        if isinstance(self.focused, Input):
            self.query_one("#storage-content").focus()
            return
        self._scan_cancel_event.set()
        self._browser_cancel_event.set()
        self.app.pop_screen()

    def action_open_services_dialog(self) -> None:
        if hasattr(self.app, "action_open_services"):
            self.app.action_open_services()

    def action_quit_void(self) -> None:
        self.app.exit()

    def cancel_active_operations(self) -> None:
        """Cancel any active filesystem scan or folder measurement regardless of focus."""
        did_cancel = False
        if self._scan_running:
            self._scan_cancel_event.set()
            self._show_toast("Speicheranalyse wird abgebrochen…", status="info")
            did_cancel = True
        if self._browser_measuring:
            self._browser_cancel_event.set()
            did_cancel = True
        if not did_cancel:
            self._show_toast("Kein aktiver Scan läuft derzeit.", status="info", duration=2.0)

    def action_cancel_scan(self) -> None:
        if isinstance(self.focused, Input):
            return
        self.cancel_active_operations()

    def action_show_scan_issues(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._scan_result is None:
            self._show_toast("Noch kein Scan-Ergebnis für die Hinweis-/Fehlerliste vorhanden.", status="info")
            return
        self.app.push_screen(ScanIssuesModal(self._scan_result))

    def action_refresh_active(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._active_tab == "drives":
            self.run_worker(self._load_drives_async(), exclusive=True, group="storage-drives")
        elif self._active_tab == "analysis":
            target = self.query_one("#scan-path-input", Input).value.strip() or self._default_path
            self.start_scan(target)
        elif self._active_tab == "browser":
            self.run_worker(self._load_browser_async(self._browser_path), exclusive=True, group="storage-browser")
        elif self._active_tab == "software":
            self.run_worker(self._load_packages_async(), exclusive=True, group="storage-software")
        elif self._active_tab == "cleanup":
            self.run_worker(self._load_cleanup_async(), exclusive=True, group="storage-cleanup")

    def action_cycle_sort(self) -> None:
        if self._active_tab == "analysis":
            order = ("size", "type", "location", "mtime")
            self._analysis_sort = order[(order.index(self._analysis_sort) + 1) % len(order)]
            self._apply_responsive_layout(self.size.width, self.size.height)
            self._populate_analysis_items()
        elif self._active_tab == "browser":
            order = ("size", "name", "type", "mtime")
            labels = {"size": "Größe ↓", "name": "Name", "type": "Dateityp", "mtime": "Datum"}
            self._browser_sort = order[(order.index(self._browser_sort) + 1) % len(order)]
            self.query_one("#btn-browser-sort", Button).label = f"Sort: {labels[self._browser_sort]}"
            self._browser_entries = self._browser.sort_entries(self._browser_entries, sort_by=self._browser_sort)
            self._render_browser_table()
        elif self._active_tab == "software":
            order = ("size", "name", "manager")
            labels = {"size": "Größe ↓", "name": "Name A–Z", "manager": "Manager"}
            self._pkg_sort = order[(order.index(self._pkg_sort) + 1) % len(order)]
            self.query_one("#btn-pkg-sort", Button).label = f"Sort: {labels[self._pkg_sort]}"
            self._render_packages_table()

    def action_cycle_view_mode(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._active_tab != "analysis":
            return
        order = ("split", "treemap", "table")
        self._analysis_view_mode = order[(order.index(self._analysis_view_mode) + 1) % len(order)]
        self._apply_responsive_layout(self.size.width, self.size.height)
        labels = {"split": "Split (Tabelle + Treemap)", "treemap": "Grafische Treemap", "table": "Tabellenansicht"}
        self._show_toast(f"Ansicht: {labels[self._analysis_view_mode]}", status="info", duration=2.5)

    def action_navigate_back(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._active_tab == "browser":
            parent = os.path.dirname(self._browser_path.rstrip("/")) or "/"
            self.run_worker(self._load_browser_async(parent), exclusive=True, group="storage-browser")
        elif self._active_tab == "analysis":
            focused = self.focused
            cat_tbl = self.query_one("#analysis-cat-table", DataTable)
            if focused is not cat_tbl:
                cat_tbl.focus()
            else:
                self._switch_tab("drives")
        elif self._active_tab in {"software", "cleanup"}:
            self._switch_tab("drives")

    def action_uninstall_selected(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._active_tab == "software":
            pkg = self._selected_package()
            if pkg is None:
                self._show_toast("Kein Paket in der Softwareliste ausgewählt.", status="error")
            else:
                self.run_worker(self._prepare_and_confirm_uninstall(pkg), exclusive=True, group="storage-pkg-op")
            return

        if self._active_tab in {"analysis", "browser"}:
            target = self._active_inspector_target()
            if target is None or target.package is None:
                self._show_toast(
                    "Ausgewähltes Element ist eine normale Datei/Ordner — kein installiertes Paket.",
                    status="error",
                )
                return
            self.run_worker(self._prepare_and_confirm_uninstall(target.package), exclusive=True, group="storage-pkg-op")

    def action_delete_selected(self) -> None:
        if isinstance(self.focused, Input):
            return
        if self._active_tab == "cleanup":
            self._prompt_cleanup_delete()
            return
        if self._active_tab in {"analysis", "browser"}:
            target = self._active_inspector_target()
            if target is None:
                self._show_toast("Kein Element zum Löschen ausgewählt.", status="error")
                return
            self._prompt_target_delete(target)

    # --- 1. Drives ---

    async def _load_drives_async(self) -> None:
        self._drives = await asyncio.to_thread(list_drives)
        tbl = self.query_one("#drives-table", DataTable)
        tbl.clear()
        for idx, d in enumerate(self._drives):
            bar = render_bar(d.used_percent, 16, fill_color=metric_color(d.used_percent, 75.0, 90.0, COLOR_ACCENT))
            bar.append(f" {d.used_percent:4.1f}%", style=metric_color(d.used_percent, 75.0, 90.0, COLOR_WHITE))
            type_style = COLOR_ACCENT if "SSD" in d.drive_type else (COLOR_GREY if d.drive_type == "Virtuell" else COLOR_WHITE)
            tbl.add_row(
                Text(d.name, style=COLOR_WHITE),
                Text(d.mountpoint, style=COLOR_ACCENT if d.mountpoint == "/" else COLOR_WHITE),
                Text(d.drive_type, style=type_style),
                Text(d.fstype, style=COLOR_GREY),
                Text(format_bytes(d.total_bytes, 1), style=COLOR_WHITE),
                Text(format_bytes(d.used_bytes, 1), style=COLOR_ACCENT),
                Text(format_bytes(d.free_bytes, 1), style=COLOR_GREEN),
                bar,
                key=str(idx),
            )
        if self._drives:
            self._update_drive_detail(0)

    def _selected_drive(self) -> Optional[DriveInfo]:
        tbl = self.query_one("#drives-table", DataTable)
        idx = tbl.cursor_row
        if 0 <= idx < len(self._drives):
            return self._drives[idx]
        return self._drives[0] if self._drives else None

    def _update_drive_detail(self, idx: int) -> None:
        if not (0 <= idx < len(self._drives)):
            return
        d = self._drives[idx]
        flags = "Nur Lesen (ro)" if d.is_read_only else "Lesen/Schreiben"
        if d.is_removable:
            flags += " · Wechselmedium"
        self.query_one("#drive-detail-box", Static).update(
            f"Ausgewähltes Laufwerk: {d.device}  │  Modell: {d.model}  │  Typ: {d.drive_type}  │  Mount: {d.mountpoint}  │  {flags}"
        )

    # --- 2. Storage Analysis ---

    def _trim_cat_label(self, text: str) -> str:
        w = max(8, self._cat_col_width)
        return (text[: w - 1] + "…") if len(text) > w else text

    def _render_live_scan_progress(self, p: ScanProgress) -> None:
        """Show live scan progress in the left category table instead of 'Noch kein Scan ausgeführt'."""
        cat_tbl = self.query_one("#analysis-cat-table", DataTable)
        self._syncing_selection = True
        try:
            cat_tbl.clear()
            tail = p.current_path
            if len(tail) > self._cat_col_width:
                tail = "…" + tail[-(self._cat_col_width - 1) :]
            rows: list[tuple[str, str, str, str, str]] = [
                ("prog:state", "⏳ Scan läuft …", format_bytes(p.allocated_bytes, 1), f"{p.elapsed_seconds:4.1f}s", f"bold {COLOR_ACCENT}"),
                ("prog:files", "Dateien erfasst", str(p.scanned_files), "Live", COLOR_WHITE),
                ("prog:dirs", "Ordner erfasst", str(p.scanned_dirs), "Live", COLOR_WHITE),
                ("prog:logic", "Logisch erfasst", format_bytes(p.logical_bytes, 1), "—", COLOR_GREY),
                ("prog:perm", "Keine Berecht.", str(p.permission_errors), "Info", COLOR_ACCENT if p.permission_errors else COLOR_GREY),
                ("prog:van", "Verschwunden", str(p.vanished_count), "Info", COLOR_GREY),
                ("prog:err", "Echte Fehler", str(p.other_errors), "Warn" if p.other_errors else "OK", COLOR_RED if p.other_errors else COLOR_GREEN),
                ("prog:skip", "Überspr. Mnt/Lnk", f"{p.skipped_mounts}/{p.skipped_symlinks}", "—", COLOR_GREY),
                ("prog:path", tail or "/", "Pfad", "…", COLOR_DIM),
            ]
            for rkey, lbl, val, tag, st in rows:
                cat_tbl.add_row(
                    Text(self._trim_cat_label(lbl), style=st),
                    Text(val[:8], style=COLOR_WHITE if rkey.startswith(("prog:state", "prog:files", "prog:dirs")) else COLOR_GREY),
                    Text(tag[:6], style=st if rkey == "prog:err" else COLOR_GREY),
                    key=rkey,
                )
        finally:
            self._syncing_selection = False

    def _on_scan_progress_ui(self, p: ScanProgress) -> None:
        if not self._scan_running:
            return
        self._last_scan_progress = p
        msg = (
            f"⏳ Scanne: {p.scanned_files} Dateien · {p.scanned_dirs} Ordner │ "
            f"Belegt: {format_bytes(p.allocated_bytes, 1)} │ "
            f"Keine Berecht.: {p.permission_errors} · Verschw.: {p.vanished_count} · Fehler: {p.other_errors} │ "
            f"{p.elapsed_seconds:.1f}s — {p.current_path[:36]}"
        )
        self.query_one("#scan-status-line", Static).update(msg)
        now = time.monotonic()
        if (now - self._last_cat_progress_ui_ts) >= 0.18:
            self._last_cat_progress_ui_ts = now
            self._render_live_scan_progress(p)

    def start_scan(self, target_path: str) -> None:
        if self._scan_running:
            self._show_toast("Eine Speicheranalyse läuft bereits (Abbrechen mit X).", status="error")
            return
        self._scan_cancel_event.clear()
        self._scan_running = True
        self._last_cat_progress_ui_ts = 0.0
        inp = self.query_one("#scan-path-input", Input)
        inp.value = target_path
        # Release focus from Input so pressing 'X' cancels immediately after starting via Enter
        if self.focused is inp:
            self.query_one("#analysis-cat-table", DataTable).focus()

        init_prog = ScanProgress(
            current_path=target_path,
            scanned_files=0,
            scanned_dirs=0,
            logical_bytes=0,
            allocated_bytes=0,
            permission_errors=0,
            skipped_symlinks=0,
            skipped_mounts=0,
            elapsed_seconds=0.0,
        )
        self._last_scan_progress = init_prog
        self.query_one("#scan-status-line", Static).update(f"⏳ Scanne {target_path} … (Abbruch mit [X] oder Button 'Abbruch')")
        self.query_one("#analysis-items-title", Static).update("⏳ SCAN LÄUFT — Fortschritt wird links live aktualisiert")
        self._render_live_scan_progress(init_prog)
        self.run_worker(self._run_scan_async(target_path), exclusive=True, group="storage-scan")

    async def _run_scan_async(self, target_path: str) -> None:
        loop = asyncio.get_running_loop()

        def _progress_cb(p: ScanProgress) -> None:
            try:
                loop.call_soon_threadsafe(self._on_scan_progress_ui, p)
            except Exception:
                pass

        try:
            res = await asyncio.to_thread(
                self._analyzer.scan_sync,
                target_path,
                self._scan_cancel_event,
                _progress_cb,
                False,
                150,
            )
            self._scan_result = res
            self._scan_running = False
            self._refresh_analysis_summary_header()
            self._populate_analysis_tables()
            if not self._all_packages and not self._packages_loading:
                self.run_worker(self._load_packages_async(), exclusive=True, group="storage-software")
        finally:
            self._scan_running = False
            self._last_scan_progress = None

    def _refresh_analysis_summary_header(self) -> None:
        res = self._scan_result
        strip = self.query_one("#analysis-summary-strip", Horizontal)
        status_line = self.query_one("#scan-status-line", Static)
        if res is None:
            strip.add_class("hidden")
            return

        state_lbl = "ABGEBROCHEN (Teilergebnis)" if res.cancelled else "Abgeschlossen"
        prefix_sym = "≥ " if res.is_size_incomplete else ""
        incomp_tag = " (unvollständig)" if res.is_size_incomplete else ""
        status_line.update(
            f"{state_lbl} ({res.elapsed_seconds:.2f}s) │ "
            f"Gesamtgröße: {prefix_sym}{format_bytes(res.total_logical_bytes, 1)} │ "
            f"Belegt: {prefix_sym}{format_bytes(res.total_allocated_bytes, 1)}{incomp_tag} │ "
            f"Dateien: {res.scanned_files} │ Ordner: {res.scanned_dirs} │ "
            f"Keine Berecht.: {res.permission_errors} · Verschw.: {res.vanished_count} · Fehler: {res.other_errors}"
        )
        strip.remove_class("hidden")

        bf_btn = self.query_one("#btn-largest-file", Button)
        bd_btn = self.query_one("#btn-largest-dir", Button)
        bi_btn = self.query_one("#btn-scan-issues", Button)
        cats_lbl = self.query_one("#summary-top-cats", Static)
        compact = self.size.width < 112

        if res.top_files:
            top_f = res.top_files[0]
            if compact:
                bf_btn.label = f"★ Datei: {top_f.name[:9]} ({format_bytes(top_f.allocated_bytes, 0, compact=True)})"
            else:
                bf_btn.label = f"★ Größte Datei: {top_f.name[:16]} ({format_bytes(top_f.allocated_bytes, 1)})"
            bf_btn.disabled = False
        else:
            bf_btn.label = "Größte Datei: —"
            bf_btn.disabled = True

        if res.top_dirs:
            top_d = res.top_dirs[0]
            if compact:
                bd_btn.label = f"★ Ordner: {top_d.name[:8]} ({format_bytes(top_d.allocated_bytes, 0, compact=True)})"
            else:
                bd_btn.label = f"★ Größter Ordner: {top_d.name[:16]} ({format_bytes(top_d.allocated_bytes, 1)})"
            bd_btn.disabled = False
        else:
            bd_btn.label = "Größter Ordner: —"
            bd_btn.disabled = True

        total_issues = res.permission_errors + res.vanished_count + res.other_errors
        if compact:
            bi_btn.label = f"⚠ {total_issues} Hinw." if total_issues else "✓ 0 Hinw."
        else:
            bi_btn.label = (
                f"⚠ Hinweise: {res.permission_errors} Berecht. / {res.other_errors} Fehler [E]"
                if total_issues
                else "✓ Hinweise / Fehler: 0 [E]"
            )
        bi_btn.disabled = False

        sorted_cats = sorted(res.categories.values(), key=lambda c: c.allocated_bytes, reverse=True)
        non_empty = [
            f"{c.label.split()[0]} {c.share_of_used_percent:.0f}% ({format_bytes(c.allocated_bytes, 1)})"
            for c in sorted_cats[:3]
            if c.allocated_bytes > 0
        ]
        cats_lbl.update("Kategorien: " + " · ".join(non_empty) if non_empty else "Kategorien: —")

    def _populate_analysis_tables(self) -> None:
        if self._scan_running and self._last_scan_progress is not None:
            self._render_live_scan_progress(self._last_scan_progress)
            return

        cat_tbl = self.query_one("#analysis-cat-table", DataTable)
        cat_tbl.clear()
        res = self._scan_result
        pkg_total = sum(p.size_bytes or 0 for p in self._all_packages)
        pkg_count = len(self._all_packages)

        if res is None:
            if pkg_count > 0:
                cat_tbl.add_row(
                    Text(self._trim_cat_label(f"📦 Apps ({pkg_count})"), style=f"bold {COLOR_ACCENT}"),
                    Text(format_bytes(pkg_total, 1)[:8], style=COLOR_WHITE),
                    Text("Paket", style=COLOR_GREY),
                    key="installed_apps",
                )
            else:
                cat_tbl.add_row(
                    Text(self._trim_cat_label("Bereit zum Scan"), style=COLOR_GREY),
                    Text("—"),
                    Text("—"),
                    key="none",
                )
            self._populate_analysis_items()
            return

        total_b = max(1, res.total_allocated_bytes)
        total_issues = res.permission_errors + res.vanished_count + res.other_errors
        cat_rows: list[tuple[str, str, int, float]] = [
            ("top10_files", "★ Top 10 Dateien", sum(f.allocated_bytes for f in res.top_files[:10]), 0.0),
            ("top10_dirs", "★ Top 10 Ordner", sum(d.allocated_bytes for d in res.top_dirs[:10]), 0.0),
            ("installed_apps", f"📦 Apps ({pkg_count})", pkg_total, 0.0),
            ("scan_issues", f"⚠ Hinweise ({total_issues})" if total_issues else "✓ Hinweise (0)", total_issues, 0.0),
            ("largest_files", "Alle größten Dateien", res.total_allocated_bytes, 100.0),
            ("largest_dirs", "Alle größten Ordner", res.total_allocated_bytes, 100.0),
        ]
        for cid, label in STORAGE_CATEGORIES:
            cs = res.categories.get(cid)
            alloc_b = cs.allocated_bytes if cs else 0
            pct = cs.share_of_used_percent if cs else 0.0
            ui_label = "Anwendungsdateien" if cid == "applications" else label
            cat_rows.append((cid, ui_label, alloc_b, pct))

        for key, label, bytes_val, pct in cat_rows:
            trimmed = self._trim_cat_label(label)
            if key in {"top10_files", "top10_dirs"}:
                pct = (bytes_val / total_b) * 100.0 if res.total_allocated_bytes > 0 else 0.0
            elif key == "installed_apps":
                pct_str = f"{pkg_count} P." if pkg_count > 0 else "Lade…"
                cat_tbl.add_row(
                    Text(trimmed, style=f"bold {COLOR_ACCENT}"),
                    Text(format_bytes(pkg_total, 1)[:8] if pkg_count > 0 else "—", style=COLOR_WHITE),
                    Text(pct_str[:6], style=COLOR_GREY),
                    key=key,
                )
                continue
            elif key == "scan_issues":
                st = COLOR_RED if res.other_errors > 0 else (COLOR_ACCENT if total_issues > 0 else COLOR_GREEN)
                col_b = f"{res.other_errors} Err" if res.other_errors > 0 else (f"{res.permission_errors} Ber" if res.permission_errors else "0")
                col_p = "unvoll" if res.is_size_incomplete else "OK"
                cat_tbl.add_row(
                    Text(trimmed, style=f"bold {st}" if total_issues > 0 else st),
                    Text(col_b[:8], style=COLOR_WHITE if total_issues else COLOR_GREY),
                    Text(col_p[:6], style=st),
                    key=key,
                )
                continue

            cat_tbl.add_row(
                Text(trimmed, style=f"bold {COLOR_ACCENT}" if key.startswith("top10") else COLOR_WHITE),
                Text(format_bytes(bytes_val, 1)[:8], style=COLOR_WHITE),
                Text(f"{pct:5.1f}%", style=COLOR_GREY),
                key=key,
            )

        # Preserve category selection cursor if key is still present
        row_keys = [str(k.value) for k in cat_tbl.rows.keys()]
        if self._analysis_view_key in row_keys:
            self._syncing_selection = True
            try:
                cat_tbl.move_cursor(row=row_keys.index(self._analysis_view_key))
            finally:
                self._syncing_selection = False
        self._populate_analysis_items()

    def _populate_analysis_items(self) -> None:
        tbl = self.query_one("#analysis-items-table", DataTable)
        tbl.clear()
        self._analysis_targets = []
        treemap = self.query_one("#analysis-treemap", StorageTreemap)
        inspector = self.query_one("#analysis-inspector", StorageDetailInspector)
        res = self._scan_result
        key = self._analysis_view_key

        if key == "scan_issues" and res is not None:
            total_iss = res.permission_errors + res.vanished_count + res.other_errors
            self.query_one("#analysis-items-title", Static).update(
                f"SCAN-HINWEISE & FEHLER ({total_iss}) — Keine Berecht.: {res.permission_errors} · "
                f"Verschwunden: {res.vanished_count} · Echte Fehler: {res.other_errors} (Details: [E] / Enter)"
            )
            tm_items: list[TreemapItem] = []
            kind_labels = {
                "permission": "Keine Berechtigung",
                "vanished": "Verschwunden",
                "error": "Echter Fehler",
            }
            denom_iss = max(1, total_iss)

            for g_idx, (gkey, count) in enumerate(sorted(res.issue_groups.items(), key=lambda kv: (-kv[1], kv[0]))):
                k_part, p_part = gkey.split(":", 1) if ":" in gkey else ("info", gkey)
                share = (count / denom_iss) * 100.0
                st = COLOR_RED if k_part == "error" else (COLOR_ACCENT if k_part == "permission" else COLOR_GREY)
                tbl.add_row(
                    Text(f"[GRUPPE] {p_part[:22]}", style=f"bold {st}"),
                    Text(f"{count}×", style=COLOR_WHITE),
                    Text(f"{share:5.1f}%", style=st),
                    Text("—", style=COLOR_DIM),
                    Text(kind_labels.get(k_part, k_part), style=st),
                    Text(p_part[:28], style=COLOR_GREY),
                    Text("Gruppiert", style=COLOR_GREY),
                    key=f"issgrp:{g_idx}:{gkey}",
                )
                if g_idx < 12:
                    tm_items.append(
                        TreemapItem(
                            key=f"issgrp:{g_idx}",
                            label=p_part,
                            size_bytes=count,
                            kind="dir" if k_part == "permission" else "file",
                            share_pct=share,
                            is_protected=(k_part == "error"),
                            type_badge="HINW",
                        )
                    )

            for i_idx, iss in enumerate(res.issues[:200]):
                badge = "[FEHLER]" if iss.kind == "error" else ("[VERSCHW.]" if iss.kind == "vanished" else "[BERECHT.]")
                st = COLOR_RED if iss.kind == "error" else (COLOR_GREY if iss.kind == "vanished" else COLOR_ACCENT)
                base_name = os.path.basename(iss.path) or iss.path
                tbl.add_row(
                    Text(f"{badge} {base_name[:20]}", style=st),
                    Text("—", style=COLOR_DIM),
                    Text("—", style=COLOR_DIM),
                    Text("—", style=COLOR_DIM),
                    Text(f"{iss.exc_type} [{iss.errno_name}]"[:18], style=st),
                    Text(iss.path[:28], style=COLOR_GREY),
                    Text(iss.message[:14], style=COLOR_GREY),
                    key=f"issue:{i_idx}:{iss.path}",
                )

            treemap.set_items(tm_items, selected_index=0)
            inspector.update_target(None)
            return

        if key == "installed_apps":
            if not self._all_packages and not self._packages_loading:
                self.run_worker(self._load_packages_async(), exclusive=True, group="storage-software")
            self.query_one("#analysis-items-title", Static).update(
                "INSTALLIERTE ANWENDUNGEN — Echte System-/App-Pakete (Taste D / DEINSTALLIEREN)"
            )
            pkgs = sort_packages(list(self._all_packages), sort_by="name" if self._analysis_sort == "location" else "size", descending=True)
            total_pkg_bytes = max(1, sum(p.size_bytes or 0 for p in pkgs))
            tm_items = []

            for idx, p in enumerate(pkgs[:250]):
                sz = p.size_bytes or 0
                pct = (sz / total_pkg_bytes) * 100.0 if sz > 0 else 0.0
                badge = "[SYS-PAKET]" if p.is_protected else "[PAKET]"
                badge_style = COLOR_RED if p.is_protected else COLOR_ACCENT
                tbl.add_row(
                    Text(f"{badge} {p.name[:26]}", style=badge_style),
                    Text(format_bytes(p.size_bytes, 1) if p.size_bytes is not None else "N/A", style=COLOR_WHITE),
                    Text(f"{pct:5.1f}%", style=COLOR_GREY),
                    Text("—", style=COLOR_DIM),
                    Text(f"v{p.version[:12]}", style=COLOR_GREY),
                    Text(f"{p.manager} ({p.installation_scope})", style=COLOR_ACCENT),
                    Text(p.status[:16], style=COLOR_GREEN if "Hold" not in p.status else COLOR_ACCENT),
                    key=f"pkg:{idx}:{p.raw_id}",
                )
                target = SelectedStorageTarget(
                    kind="pkg",
                    name=p.name,
                    path="",
                    parent_dir=p.manager,
                    logical_bytes=sz,
                    allocated_bytes=sz,
                    file_type=f"Paket ({p.manager})",
                    mtime=0.0,
                    is_protected=p.is_protected,
                    package=p,
                )
                self._analysis_targets.append(target)
                if idx < 12:
                    tm_items.append(
                        TreemapItem(
                            key=f"pkg:{idx}",
                            label=p.raw_id,
                            size_bytes=max(1, sz),
                            kind="pkg",
                            share_pct=pct,
                            is_protected=p.is_protected,
                            type_badge="PAKET",
                        )
                    )

            treemap.set_items(tm_items, selected_index=0)
            if self._analysis_targets:
                self._apply_analysis_selection(0, sync_table=True, sync_treemap=True)
            else:
                inspector.update_target(None)
            return

        if res is None:
            treemap.set_items([], selected_index=0)
            inspector.update_target(None)
            return

        denom = max(1, res.total_allocated_bytes)
        tm_items = []

        if key in {"top10_dirs", "largest_dirs"}:
            title = "★ TOP 10 GRÖSSTE ORDNER (ANKLICKBAR)" if key == "top10_dirs" else "GRÖSSTE ORDNER (ALLE)"
            self.query_one("#analysis-items-title", Static).update(title)
            dirs = res.top_dirs[:10] if key == "top10_dirs" else res.top_dirs
            dirs = sort_dir_entries(list(dirs), self._analysis_sort, descending=True)
            for idx, d in enumerate(dirs):
                pct = (d.allocated_bytes / denom) * 100.0
                badge = "[GESCHÜTZT]" if d.is_protected else "[ORDNER]"
                tbl.add_row(
                    Text(f"{badge} {d.name[:24]}", style=COLOR_RED if d.is_protected else COLOR_ACCENT),
                    Text(format_bytes(d.allocated_bytes, 1), style=COLOR_WHITE),
                    Text(f"{pct:5.1f}%", style=COLOR_ACCENT),
                    Text(format_bytes(d.logical_bytes, 1), style=COLOR_GREY),
                    Text(f"Ordner ({d.file_count})", style=COLOR_GREY),
                    Text(d.parent_dir[:28], style=COLOR_GREY),
                    Text(format_timestamp(d.mtime)[:10], style=COLOR_GREY),
                    key=f"dir:{idx}:{d.path}",
                )
                self._analysis_targets.append(
                    SelectedStorageTarget(
                        kind="dir",
                        name=d.name,
                        path=d.path,
                        parent_dir=d.parent_dir,
                        logical_bytes=d.logical_bytes,
                        allocated_bytes=d.allocated_bytes,
                        file_type="Ordner",
                        mtime=d.mtime,
                        is_protected=d.is_protected,
                        file_count=d.file_count,
                        package=None,
                    )
                )
                if idx < 12:
                    tm_items.append(
                        TreemapItem(
                            key=f"dir:{idx}",
                            label=d.name,
                            size_bytes=d.allocated_bytes,
                            kind="dir",
                            share_pct=pct,
                            is_protected=d.is_protected,
                            type_badge="ORDNER",
                        )
                    )
        else:
            if key == "top10_files":
                cat_lbl = "★ Top 10 Größte Dateien (Anklickbar)"
                files = res.top_files[:10]
            elif key == "largest_files":
                cat_lbl = "Alle größten Dateien"
                files = res.top_files
            else:
                cat_lbl = "Anwendungsdateien (Scan — keine Pakete)" if key == "applications" else CATEGORY_LABELS.get(key, key)
                files = res.category_top_files.get(key, [])

            self.query_one("#analysis-items-title", Static).update(f"DATEIEN — {cat_lbl}")
            files = sort_file_entries(list(files), self._analysis_sort, descending=True)
            for idx, f in enumerate(files):
                pct = (f.allocated_bytes / denom) * 100.0
                tbl.add_row(
                    Text(f"[DATEI] {f.name[:24]}", style=COLOR_WHITE),
                    Text(format_bytes(f.allocated_bytes, 1), style=COLOR_WHITE),
                    Text(f"{pct:5.1f}%", style=COLOR_GREY),
                    Text(format_bytes(f.logical_bytes, 1), style=COLOR_GREY),
                    Text(f.file_type[:14], style=COLOR_ACCENT),
                    Text(f.parent_dir[:28], style=COLOR_GREY),
                    Text(format_timestamp(f.mtime)[:10], style=COLOR_GREY),
                    key=f"file:{idx}:{f.path}",
                )
                self._analysis_targets.append(
                    SelectedStorageTarget(
                        kind="file",
                        name=f.name,
                        path=f.path,
                        parent_dir=f.parent_dir,
                        logical_bytes=f.logical_bytes,
                        allocated_bytes=f.allocated_bytes,
                        file_type=f.file_type,
                        mtime=f.mtime,
                        is_protected=f.is_protected,
                        package=None,
                    )
                )
                if idx < 12:
                    tm_items.append(
                        TreemapItem(
                            key=f"file:{idx}",
                            label=f.name,
                            size_bytes=f.allocated_bytes,
                            kind="file",
                            share_pct=pct,
                            is_protected=f.is_protected,
                            type_badge="DATEI",
                        )
                    )

        treemap.set_items(tm_items, selected_index=0)
        if self._analysis_targets:
            self._apply_analysis_selection(0, sync_table=True, sync_treemap=True)
        else:
            inspector.update_target(None)

    def _apply_analysis_selection(
        self,
        index: int,
        sync_table: bool = False,
        sync_treemap: bool = True,
    ) -> None:
        if not (0 <= index < len(self._analysis_targets)):
            return
        self._selected_analysis_index = index
        target = self._analysis_targets[index]

        if sync_table:
            tbl = self.query_one("#analysis-items-table", DataTable)
            if tbl.row_count > index:
                self._syncing_selection = True
                try:
                    tbl.move_cursor(row=index)
                finally:
                    self._syncing_selection = False

        if sync_treemap:
            self.query_one("#analysis-treemap", StorageTreemap).set_selected_index(index)

        self.query_one("#analysis-inspector", StorageDetailInspector).update_target(target)

        # Only resolve managed OS/Flatpak/Snap locations; normal files are NEVER treated as packages
        if target.kind in {"file", "dir"} and target.package is None and self._is_candidate_managed_path(target.path):
            self.run_worker(
                self._resolve_target_package_async(index, target),
                exclusive=True,
                group="analysis-pkg-resolve",
            )

    @staticmethod
    def _is_candidate_managed_path(path: str) -> bool:
        if not path:
            return False
        if path.startswith(_MANAGED_PKG_PATH_PREFIXES):
            return True
        user_fp = os.path.abspath(str(Path.home() / ".local" / "share" / "flatpak" / "app")) + "/"
        return path.startswith(user_fp)

    async def _resolve_target_package_async(self, index: int, target: SelectedStorageTarget) -> None:
        known = self._all_packages if self._all_packages else None
        pkg = await self._software_mgr.resolve_package_for_path(target.path, known_packages=known)
        if pkg is None:
            return
        if self._selected_analysis_index != index:
            return
        if not (0 <= index < len(self._analysis_targets)):
            return
        cur = self._analysis_targets[index]
        if cur.path != target.path:
            return
        cur.package = pkg
        self.query_one("#analysis-inspector", StorageDetailInspector).update_target(cur)

    # --- 3. Directory Browser ---

    async def _load_browser_async(self, path: str) -> None:
        norm, is_prot, err, entries = await asyncio.to_thread(
            self._browser.list_directory,
            path,
            self._browser_sort,
            True,
        )
        self._browser_path = norm
        self._browser_entries = entries
        badge = "  [GESCHÜTZTES SYSTEMVERZEICHNIS]" if is_prot else ""
        status = f"Pfad: {norm}{badge}"
        if err:
            status += f"  │  FEHLER: {err}"
        self.query_one("#browser-header-line", Static).update(status)
        self._render_browser_table()

    def _render_browser_table(self) -> None:
        tbl = self.query_one("#browser-table", DataTable)
        tbl.clear()
        if self._browser_path != "/":
            tbl.add_row(
                Text(".. (Übergeordneter Ordner)", style=f"bold {COLOR_ACCENT}"),
                Text("Ordner", style=COLOR_GREY),
                Text("—", style=COLOR_DIM),
                Text("—", style=COLOR_DIM),
                Text("—", style=COLOR_DIM),
                key="__parent__",
            )
        for idx, e in enumerate(self._browser_entries):
            if e.permission_denied:
                style = COLOR_RED
                sz_alloc = "Gesperrt"
                sz_log = "Gesperrt"
            elif e.is_symlink:
                style = COLOR_GREY
                sz_alloc = format_bytes(e.allocated_bytes, 1)
                sz_log = format_bytes(e.logical_bytes, 1)
            elif e.is_dir:
                style = COLOR_RED if e.is_protected else COLOR_ACCENT
                sz_alloc = format_bytes(e.allocated_bytes, 1) if e.size_known else "[nicht gescannt]"
                sz_log = format_bytes(e.logical_bytes, 1) if e.size_known else "—"
            else:
                style = COLOR_RED if e.is_protected else COLOR_WHITE
                sz_alloc = format_bytes(e.allocated_bytes, 1)
                sz_log = format_bytes(e.logical_bytes, 1)

            type_str = e.file_type
            if e.is_protected and not e.permission_denied:
                type_str = f"{type_str} [Geschützt]"
            prefix = "📁 " if e.is_dir else ("⇢ " if e.is_symlink else "  ")
            tbl.add_row(
                Text(f"{prefix}{e.name[:44]}", style=style),
                Text(type_str[:32], style=COLOR_GREY),
                Text(sz_alloc, style=COLOR_WHITE if e.size_known else COLOR_DIM),
                Text(sz_log, style=COLOR_GREY),
                Text(format_timestamp(e.mtime)[:16] if e.mtime > 0 else "—", style=COLOR_GREY),
                key=f"b:{idx}",
            )
        self._update_browser_inspector_from_row(tbl.cursor_row)

    def _update_browser_inspector_from_row(self, cursor_row: int) -> None:
        insp = self.query_one("#browser-inspector", StorageDetailInspector)
        offset = 1 if self._browser_path != "/" else 0
        entry_idx = cursor_row - offset
        if 0 <= entry_idx < len(self._browser_entries):
            e = self._browser_entries[entry_idx]
            target = SelectedStorageTarget(
                kind="dir" if e.is_dir else "file",
                name=e.name,
                path=e.path,
                parent_dir=self._browser_path,
                logical_bytes=e.logical_bytes,
                allocated_bytes=e.allocated_bytes,
                file_type=e.file_type,
                mtime=e.mtime,
                is_protected=e.is_protected,
                is_symlink=e.is_symlink,
                package=None,
            )
            insp.update_target(target)
        else:
            insp.update_target(None)

    async def _measure_browser_sizes_async(self) -> None:
        if self._browser_measuring:
            return
        self._browser_measuring = True
        self._browser_cancel_event.clear()
        self._show_toast(f"Berechne Unterordnergrößen in {self._browser_path} …", status="info")
        try:
            await asyncio.to_thread(
                self._browser.measure_subfolders_sync,
                self._browser_path,
                self._browser_cancel_event,
            )
            await self._load_browser_async(self._browser_path)
            self._show_toast("Unterordnergrößen aktualisiert.", status="ok")
        finally:
            self._browser_measuring = False

    # --- 4. Software Manager ---

    async def _load_packages_async(self) -> None:
        if self._packages_loading:
            return
        self._packages_loading = True
        try:
            self.query_one("#pkg-header-line", Static).update("Lade installierte Programme über verfügbare Paketmanager …")
            managers, pkgs = await self._software_mgr.list_installed_packages()
            self._detected_managers = managers
            self._all_packages = pkgs
            self._packages_loaded = True
            mgr_str = ", ".join(managers) if managers else "Keine unterstützten Paketmanager erkannt"
            self.query_one("#pkg-header-line", Static).update(
                f"SOFTWARE MANAGER — Erkannt: {mgr_str}  │  Gesamt: {len(pkgs)} Pakete/Apps"
            )
            self._render_packages_table()
            if self._active_tab == "analysis" or self._scan_result is not None:
                self._populate_analysis_tables()
        finally:
            self._packages_loading = False

    def _render_packages_table(self) -> None:
        q = self._pkg_search.strip().lower()
        filtered = [
            p
            for p in self._all_packages
            if not q or q in p.name.lower() or q in p.raw_id.lower() or q in p.manager.lower()
        ]
        ordered = sort_packages(filtered, sort_by=self._pkg_sort, descending=True)
        self._visible_packages = ordered[:500]
        tbl = self.query_one("#pkg-table", DataTable)
        tbl.clear()
        for idx, p in enumerate(self._visible_packages):
            name_lbl = f"{p.name} [System]" if p.is_protected else p.name
            tbl.add_row(
                Text(name_lbl[:42], style=COLOR_GREY if p.is_protected else COLOR_WHITE),
                Text(p.version[:22], style=COLOR_GREY),
                Text(p.manager, style=COLOR_ACCENT),
                Text(format_bytes(p.size_bytes, 1) if p.size_bytes is not None else "N/A", style=COLOR_WHITE),
                Text(p.status[:22], style=COLOR_GREEN if "Hold" not in p.status else COLOR_ACCENT),
                key=f"pkg:{idx}",
            )

    def _selected_package(self) -> Optional[InstalledPackage]:
        tbl = self.query_one("#pkg-table", DataTable)
        idx = tbl.cursor_row
        if 0 <= idx < len(self._visible_packages):
            return self._visible_packages[idx]
        return None

    async def _prepare_and_confirm_uninstall(self, pkg: InstalledPackage) -> None:
        self._show_toast(f"Prüfe Abhängigkeiten (Dry-Run) für '{pkg.raw_id}' ({pkg.manager}) …", status="info")
        plan = await self._software_mgr.plan_uninstall(pkg)
        self.app.push_screen(
            PackageUninstallModal(plan),
            callback=lambda res: (
                self.run_worker(self._run_uninstall_async(plan, allow_deps=res[1]), exclusive=True, group="storage-pkg-op")
                if res and res[0]
                else self._show_toast("Deinstallation abgebrochen.", status="info")
            ),
        )

    async def _run_uninstall_async(self, plan: UninstallPlan, allow_deps: bool) -> None:
        self._show_toast(f"Deinstalliere '{plan.target_id}' …", status="info", duration=10.0)
        res: ActionResult = await self._software_mgr.execute_uninstall(plan, allow_additional_deps=allow_deps)
        self._show_toast(res.message, status="ok" if res.ok else "error", duration=6.0)
        if not res.ok and res.details:
            self.app.push_screen(LogViewerModal(f"DEINSTALLATION — {plan.target_id}", res.details))
        if res.ok:
            await self._load_packages_async()

    # --- 5. Storage Cleanup ---

    async def _load_cleanup_async(self) -> None:
        self.query_one("#cleanup-header-line", Static).update("Suche sicher identifizierbare Speicherfresser …")
        self._cleanup_candidates = await asyncio.to_thread(self._cleanup_scanner.scan_sync)
        total_reclaimable = sum(c.allocated_bytes for c in self._cleanup_candidates if c.writable)
        self.query_one("#cleanup-header-line", Static).update(
            f"SPEICHERBEREINIGUNG — {len(self._cleanup_candidates)} Elemente erkannt · "
            f"Freigebbar (mit Schreibrecht): {format_bytes(total_reclaimable, 1)} — Keine automatische Löschung"
        )
        tbl = self.query_one("#cleanup-table", DataTable)
        tbl.clear()
        for idx, c in enumerate(self._cleanup_candidates):
            tbl.add_row(
                Text(c.category, style=COLOR_ACCENT),
                Text(c.name[:28], style=COLOR_WHITE),
                Text(c.path[:44], style=COLOR_GREY),
                Text(format_bytes(c.allocated_bytes, 1), style=COLOR_WHITE),
                Text(str(c.item_count), style=COLOR_GREY),
                Text(format_timestamp(c.mtime)[:10] if c.mtime > 0 else "—", style=COLOR_GREY),
                Text("Ja" if c.writable else "Nur Root", style=COLOR_GREEN if c.writable else COLOR_RED),
                key=f"cl:{idx}",
            )

    def _selected_cleanup_candidate(self) -> Optional[CleanupCandidate]:
        tbl = self.query_one("#cleanup-table", DataTable)
        idx = tbl.cursor_row
        if 0 <= idx < len(self._cleanup_candidates):
            return self._cleanup_candidates[idx]
        return None

    def _prompt_cleanup_delete(self) -> None:
        cand = self._selected_cleanup_candidate()
        if cand is None:
            self._show_toast("Kein Bereinigungselement ausgewählt.", status="error")
            return
        safe_ok, reason = is_safe_cleanup_target(cand.path)
        blocked = "" if safe_ok else reason
        self.app.push_screen(
            CleanupConfirmModal(cand, blocked_reason=blocked),
            callback=lambda confirmed: (
                self.run_worker(self._run_cleanup_delete_async(cand), exclusive=True, group="storage-cleanup")
                if confirmed and not blocked
                else None
            ),
        )

    async def _run_cleanup_delete_async(self, cand: CleanupCandidate) -> None:
        res = await asyncio.to_thread(delete_cleanup_candidate, cand)
        self._show_toast(res.message, status="ok" if res.ok else "error", duration=5.0)
        await self._load_cleanup_async()

    # --- Shared Target Actions (Analysis & Browser Inspectors) ---

    def _active_inspector_target(self) -> Optional[SelectedStorageTarget]:
        if self._active_tab == "analysis":
            return self.query_one("#analysis-inspector", StorageDetailInspector).current_target
        if self._active_tab == "browser":
            return self.query_one("#browser-inspector", StorageDetailInspector).current_target
        return None

    def _prompt_target_delete(self, target: SelectedStorageTarget) -> None:
        if target.package is not None and target.kind == "pkg":
            self._show_toast("Installierte Anwendungen bitte über 'DEINSTALLIEREN [D]' entfernen.", status="info")
            return
        if target.package is not None:
            self._show_toast(
                f"Datei gehört zu Paket '{target.package.raw_id}' — Roh-Löschung gesperrt, bitte DEINSTALLIEREN [D] nutzen.",
                status="error",
                duration=5.0,
            )
            return

        safe_ok, reason = is_safe_user_delete_target(target.path)
        blocked = "" if safe_ok else reason
        self.app.push_screen(
            FileDeleteConfirmModal(
                name=target.name,
                path=target.path,
                is_dir=(target.kind == "dir"),
                allocated_bytes=target.allocated_bytes,
                logical_bytes=target.logical_bytes,
                file_type=target.file_type,
                blocked_reason=blocked,
                is_symlink=target.is_symlink,
            ),
            callback=lambda confirmed: (
                self.run_worker(self._run_user_delete_async(target), exclusive=True, group="storage-user-delete")
                if confirmed and not blocked
                else None
            ),
        )

    async def _run_user_delete_async(self, target: SelectedStorageTarget) -> None:
        res, freed_logical, freed_allocated, was_dir = await asyncio.to_thread(delete_user_path, target.path)
        self._show_toast(res.message, status="ok" if res.ok else "error", duration=5.0)
        if not res.ok:
            return

        if self._scan_result is not None:
            prune_deleted_from_scan_result(
                self._scan_result,
                target.path,
                freed_logical=freed_logical,
                freed_allocated=freed_allocated,
                was_dir=was_dir,
            )
            self._refresh_analysis_summary_header()
            self._populate_analysis_tables()

        if self._active_tab == "browser" or target.parent_dir == self._browser_path:
            await self._load_browser_async(self._browser_path)

    def _activate_analysis_target(self, target: SelectedStorageTarget) -> None:
        if target.kind == "pkg" and target.package is not None:
            self.run_worker(self._prepare_and_confirm_uninstall(target.package), exclusive=True, group="storage-pkg-op")
            return
        if target.kind == "dir":
            self._switch_tab("browser")
            self.run_worker(self._load_browser_async(target.path), exclusive=True, group="storage-browser")
            return
        self._open_detail_modal_for_target(target)

    def _open_detail_modal_for_target(self, target: SelectedStorageTarget) -> None:
        pkg_line = (
            f"\nPaket-Zuordnung:   {target.package.raw_id} ({target.package.version}, {target.package.manager})"
            if target.package is not None
            else ""
        )
        details = (
            f"Dateiname:         {target.name}\n"
            f"Vollständiger Pfad:{target.path}\n"
            f"Ordner:            {target.parent_dir}\n"
            f"Dateityp:          {target.file_type}\n"
            f"Belegt (Disk):     {format_bytes(target.allocated_bytes, 2)} ({target.allocated_bytes} B)\n"
            f"Logische Größe:    {format_bytes(target.logical_bytes, 2)} ({target.logical_bytes} B)\n"
            f"Geändert am:       {format_timestamp(target.mtime)}"
            f"{pkg_line}"
        )
        self.app.push_screen(
            StorageFileDetailModal(f"DATEIDETAILS — {target.name}", details, action_path=target.path)
        )

    def _jump_to_analysis_top_item(self, view_key: str) -> None:
        self._analysis_view_key = view_key
        self._populate_analysis_tables()
        tbl = self.query_one("#analysis-items-table", DataTable)
        if tbl.row_count > 0:
            self._apply_analysis_selection(0, sync_table=True, sync_treemap=True)
            tbl.focus()

    # --- Widget Events ---

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "pkg-search-input":
            self._pkg_search = event.value
            self._render_packages_table()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "scan-path-input":
            target = event.value.strip() or self._default_path
            self.start_scan(target)
        elif event.input.id == "pkg-search-input":
            self.query_one("#pkg-table", DataTable).focus()

    def on_storage_treemap_item_selected(self, event: StorageTreemap.ItemSelected) -> None:
        if self._syncing_selection:
            return
        self._apply_analysis_selection(event.index, sync_table=True, sync_treemap=False)

    def on_storage_treemap_item_activated(self, event: StorageTreemap.ItemActivated) -> None:
        if 0 <= event.index < len(self._analysis_targets):
            self._activate_analysis_target(self._analysis_targets[event.index])

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid.startswith("tab-btn-"):
            self._switch_tab(bid.removeprefix("tab-btn-"))
            return

        # Inspector action buttons (an-* for Analysis, br-* for Browser)
        if bid in {"an-btn-open-file", "br-btn-open-file"}:
            target = self._active_inspector_target()
            if target is not None:
                if target.kind == "dir":
                    self._switch_tab("browser")
                    self.run_worker(self._load_browser_async(target.path), exclusive=True, group="storage-browser")
                elif target.path:
                    res = open_file_external(target.path)
                    self._show_toast(res.message, status="ok" if res.ok else "error")
            return
        if bid in {"an-btn-open-folder", "br-btn-open-folder"}:
            target = self._active_inspector_target()
            if target is not None:
                folder = target.path if target.kind == "dir" else target.parent_dir
                if folder:
                    self._switch_tab("browser")
                    self.run_worker(self._load_browser_async(folder), exclusive=True, group="storage-browser")
            return
        if bid in {"an-btn-reveal-fm", "br-btn-reveal-fm"}:
            target = self._active_inspector_target()
            if target is not None and target.path:
                res = reveal_in_file_manager(target.path)
                self._show_toast(res.message, status="ok" if res.ok else "error")
            return
        if bid in {"an-btn-copy-path", "br-btn-copy-path"}:
            target = self._active_inspector_target()
            if target is not None:
                to_copy = target.path or (target.package.raw_id if target.package else target.name)
                res = copy_path_to_clipboard(self.app, to_copy)
                self._show_toast(res.message, status="ok" if res.ok else "error")
            return
        if bid in {"an-btn-delete", "br-btn-delete"}:
            target = self._active_inspector_target()
            if target is not None:
                self._prompt_target_delete(target)
            return
        if bid in {"an-btn-uninstall", "br-btn-uninstall"}:
            target = self._active_inspector_target()
            if target is not None and target.package is not None:
                self.run_worker(
                    self._prepare_and_confirm_uninstall(target.package),
                    exclusive=True,
                    group="storage-pkg-op",
                )
            else:
                self._show_toast(
                    "Ausgewähltes Element ist eine normale Datei/Ordner — kein installiertes Paket.",
                    status="error",
                )
            return

        if bid == "btn-largest-file":
            self._jump_to_analysis_top_item("top10_files")
        elif bid == "btn-largest-dir":
            self._jump_to_analysis_top_item("top10_dirs")
        elif bid == "btn-scan-issues":
            self._analysis_view_key = "scan_issues"
            self._populate_analysis_tables()
            if self._scan_result is not None:
                self.app.push_screen(ScanIssuesModal(self._scan_result))
        elif bid == "btn-drive-analyze":
            d = self._selected_drive()
            if d is not None:
                self._switch_tab("analysis")
                self.start_scan(d.mountpoint)
        elif bid == "btn-drive-browse":
            d = self._selected_drive()
            if d is not None:
                self._switch_tab("browser")
                self.run_worker(self._load_browser_async(d.mountpoint), exclusive=True, group="storage-browser")
        elif bid == "btn-drive-refresh":
            self.run_worker(self._load_drives_async(), exclusive=True, group="storage-drives")
        elif bid == "btn-scan-start":
            target = self.query_one("#scan-path-input", Input).value.strip() or self._default_path
            self.start_scan(target)
        elif bid == "btn-scan-cancel":
            self.cancel_active_operations()
        elif bid == "btn-scan-sort":
            self.action_cycle_sort()
        elif bid == "btn-scan-view":
            self.action_cycle_view_mode()
        elif bid == "btn-browser-up":
            parent = os.path.dirname(self._browser_path.rstrip("/")) or "/"
            self.run_worker(self._load_browser_async(parent), exclusive=True, group="storage-browser")
        elif bid == "btn-browser-measure":
            self.run_worker(self._measure_browser_sizes_async(), exclusive=True, group="storage-measure")
        elif bid == "btn-browser-analyze":
            self._switch_tab("analysis")
            self.start_scan(self._browser_path)
        elif bid == "btn-browser-sort":
            self.action_cycle_sort()
        elif bid == "btn-browser-refresh":
            self.run_worker(self._load_browser_async(self._browser_path), exclusive=True, group="storage-browser")
        elif bid == "btn-pkg-sort":
            self.action_cycle_sort()
        elif bid == "btn-pkg-refresh":
            self.run_worker(self._load_packages_async(), exclusive=True, group="storage-software")
        elif bid == "btn-pkg-uninstall":
            pkg = self._selected_package()
            if pkg is None:
                self._show_toast("Bitte zuerst ein Paket aus der Tabelle wählen.", status="error")
            else:
                self.run_worker(self._prepare_and_confirm_uninstall(pkg), exclusive=True, group="storage-pkg-op")
        elif bid == "btn-cleanup-scan":
            self.run_worker(self._load_cleanup_async(), exclusive=True, group="storage-cleanup")
        elif bid == "btn-cleanup-delete":
            self._prompt_cleanup_delete()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._syncing_selection:
            return
        tid = event.data_table.id
        if tid == "drives-table":
            self._update_drive_detail(event.cursor_row)
        elif tid == "analysis-cat-table" and event.row_key and event.row_key.value:
            rk = str(event.row_key.value)
            if rk != "none" and not rk.startswith("prog:") and rk != self._analysis_view_key:
                self._analysis_view_key = rk
                self._populate_analysis_items()
        elif tid == "analysis-items-table":
            self._apply_analysis_selection(event.cursor_row, sync_table=False, sync_treemap=True)
        elif tid == "browser-table":
            self._update_browser_inspector_from_row(event.cursor_row)

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        tid = event.data_table.id
        rk = str(event.row_key.value) if event.row_key and event.row_key.value is not None else ""

        if tid == "drives-table":
            d = self._selected_drive()
            if d is not None:
                self._switch_tab("analysis")
                self.start_scan(d.mountpoint)
        elif tid == "analysis-cat-table":
            if rk and rk != "none" and not rk.startswith("prog:"):
                if rk != self._analysis_view_key:
                    self._analysis_view_key = rk
                    self._populate_analysis_items()
                if rk == "scan_issues" and self._scan_result is not None:
                    self.app.push_screen(ScanIssuesModal(self._scan_result))
                    return
                items_tbl = self.query_one("#analysis-items-table", DataTable)
                if not items_tbl.has_class("hidden"):
                    items_tbl.focus()
                else:
                    self.query_one("#analysis-treemap", StorageTreemap).focus()
        elif tid == "analysis-items-table":
            if rk.startswith(("issgrp:", "issue:")) and self._scan_result is not None:
                self.app.push_screen(ScanIssuesModal(self._scan_result))
            elif 0 <= event.cursor_row < len(self._analysis_targets):
                self._activate_analysis_target(self._analysis_targets[event.cursor_row])
        elif tid == "browser-table":
            if rk == "__parent__":
                parent = os.path.dirname(self._browser_path.rstrip("/")) or "/"
                self.run_worker(self._load_browser_async(parent), exclusive=True, group="storage-browser")
            elif rk.startswith("b:"):
                idx = int(rk.split(":", 1)[1])
                if 0 <= idx < len(self._browser_entries):
                    entry = self._browser_entries[idx]
                    if entry.is_symlink:
                        self._show_toast(f"Symlink wird zur Sicherheit nicht verfolgt ({entry.file_type}).", status="info")
                    elif entry.is_dir:
                        self.run_worker(self._load_browser_async(entry.path), exclusive=True, group="storage-browser")
                    else:
                        self._open_detail_modal_for_target(
                            SelectedStorageTarget(
                                kind="file",
                                name=entry.name,
                                path=entry.path,
                                parent_dir=self._browser_path,
                                logical_bytes=entry.logical_bytes,
                                allocated_bytes=entry.allocated_bytes,
                                file_type=entry.file_type,
                                mtime=entry.mtime,
                                is_protected=entry.is_protected,
                                is_symlink=entry.is_symlink,
                            )
                        )
        elif tid == "pkg-table":
            pkg = self._selected_package()
            if pkg is not None:
                self.run_worker(self._prepare_and_confirm_uninstall(pkg), exclusive=True, group="storage-pkg-op")
        elif tid == "cleanup-table":
            self._prompt_cleanup_delete()

    def _find_scanned_file(self, path: str) -> Optional[ScannedFileEntry]:
        res = self._scan_result
        if res is None:
            return None
        for f in res.top_files:
            if f.path == path:
                return f
        for flist in res.category_top_files.values():
            for f in flist:
                if f.path == path:
                    return f
        return None
