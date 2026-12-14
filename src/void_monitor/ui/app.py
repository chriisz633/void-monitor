"""Main Textual application for VOID System Monitor."""

from __future__ import annotations

import asyncio
import signal
from pathlib import Path
from typing import Optional

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Resize
from textual.widgets import Static

from void_monitor import APP_TITLE
from void_monitor.config import VoidConfig, load_config
from void_monitor.models import ProcessEntry, ServiceEntry, TelemetrySnapshot
from void_monitor.processes.actions import (
    ProcessActionManager,
    assess_process_risk,
    get_action_availability,
)
from void_monitor.processes.manager import ProcessFilter, ProcessManager
from void_monitor.services.systemd import SystemdManager
from void_monitor.telemetry.collector import TelemetryCollector
from void_monitor.ui.modals import (
    ConfirmActionModal,
    HelpModal,
    LogViewerModal,
    OptionSelectModal,
    ProcessDetailModal,
    ProcessTreeModal,
    ReniceModal,
    ServiceManagerModal,
)
from void_monitor.ui.storage_screen import StorageManagerScreen
from void_monitor.ui.widgets.action_panel import PROCESS_ACTIONS, ActionPanel
from void_monitor.ui.widgets.footer_bar import FooterBar
from void_monitor.ui.widgets.header_bar import HeaderBar
from void_monitor.ui.widgets.metrics_strip import MetricsStrip
from void_monitor.ui.widgets.nav_bar import NavMenuBar
from void_monitor.ui.widgets.process_detail import ProcessDetailPanel
from void_monitor.ui.widgets.process_table import ProcessTablePanel
from void_monitor.ui.widgets.services_panel import ServicesPanel
from void_monitor.ui.widgets.system_overview import SystemOverviewPanel


class VoidMonitorApp(App[None]):
    """VOID System Monitor — Fullscreen Noir Linux Task Manager."""

    TITLE = APP_TITLE
    CSS_PATH = str(Path(__file__).resolve().parent / "theme.tcss")

    BINDINGS = [
        Binding("f1", "show_help", "Hilfe", priority=True),
        Binding("f2", "open_menu", "Menü", priority=True),
        Binding("f3", "open_search", "Suche", priority=True),
        Binding("f4", "terminate_selected", "Prozess beenden", priority=True),
        Binding("f5", "refresh_now", "Aktualisieren", priority=True),
        Binding("f6", "toggle_view", "Ansicht", priority=True),
        Binding("f7", "open_sort", "Sortierung", priority=True),
        Binding("f8", "open_filter", "Filter", priority=True),
        Binding("f9", "open_services", "Dienste", priority=True),
        Binding("f10", "quit_app", "Beenden", priority=True),
        Binding("s", "open_storage_manager", "Storage Manager"),
        Binding("q", "quit_app", "Beenden"),
        Binding("escape", "handle_escape", "Schließen"),
    ]

    def __init__(self, config: Optional[VoidConfig] = None) -> None:
        super().__init__()
        self.cfg = config if config is not None else load_config()
        self.telemetry = TelemetryCollector(history_length=self.cfg.general.history_length)
        self.proc_manager = ProcessManager()
        self.proc_actions = ProcessActionManager()
        self.svc_manager = SystemdManager(
            scope=self.cfg.services.default_scope,
            elevation=self.cfg.services.elevation,
        )

        self.proc_view = ProcessFilter(
            sort_by=self.cfg.process.default_sort,
            descending=self.cfg.process.sort_descending,
            show_kernel_threads=self.cfg.process.show_kernel_threads,
        )

        self._raw_processes: list[ProcessEntry] = []
        self._total_proc_count: int = 0
        self._services: list[ServiceEntry] = []
        self._last_snapshot: Optional[TelemetrySnapshot] = None
        self._refresh_lock = asyncio.Lock()
        self._svc_lock = asyncio.Lock()
        self._toast_timer = None
        self._is_compact_sidebar = False
        self._layout_state: Optional[tuple[str, str]] = None
        self._resizing: bool = False
        self._resize_debounce_timer = None

        # Core widgets
        self._header = HeaderBar()
        self._nav_bar = NavMenuBar(active="dashboard")
        self._metrics = MetricsStrip(
            thresholds=self.cfg.thresholds,
            disk_label=self.telemetry.disk.disk_label,
        )
        self._proc_table = ProcessTablePanel()
        self._system_overview = SystemOverviewPanel()
        self._action_panel = ActionPanel()
        self._detail_panel = ProcessDetailPanel()
        self._services_panel = ServicesPanel()
        self._toast = Static("", id="status-toast")
        self._footer = FooterBar()

    def compose(self) -> ComposeResult:
        yield self._header
        yield self._nav_bar
        yield self._metrics
        with Horizontal(id="main-row"):
            yield self._proc_table
            with Vertical(id="right-sidebar"):
                yield self._system_overview
                yield self._action_panel
        with Horizontal(id="bottom-row"):
            yield self._detail_panel
            yield self._services_panel
        yield self._toast
        yield self._footer

    async def on_mount(self) -> None:
        self._apply_responsive_layout(self.size.width, self.size.height)
        self._proc_table.focus_table()

        # Register race-free asyncio POSIX signal handlers for instant clean exit
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, self.exit)
        except (NotImplementedError, RuntimeError):
            pass

        # Immediate non-blocking first refresh so dashboard populates instantly
        self.run_worker(self._refresh_metrics_and_processes(), exclusive=False, group="telemetry")
        self.run_worker(self._refresh_services(), exclusive=False, group="services")

        # Periodic 1s telemetry/process refresh & 5s systemd refresh
        self.set_interval(self.cfg.general.refresh_interval, self._schedule_telemetry_refresh)
        self.set_interval(self.cfg.general.service_refresh_interval, self._schedule_service_refresh)

    def on_unmount(self) -> None:
        if self._resize_debounce_timer is not None:
            self._resize_debounce_timer.cancel()
            self._resize_debounce_timer = None
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.remove_signal_handler(sig)
        except (NotImplementedError, RuntimeError):
            pass
        self.telemetry.close()
        self.proc_manager.close()

    def on_resize(self, event: Resize) -> None:
        self._resizing = True
        self._apply_responsive_layout(event.size.width, event.size.height)
        if self._resize_debounce_timer is not None:
            self._resize_debounce_timer.cancel()
            self._resize_debounce_timer = None
        try:
            loop = asyncio.get_running_loop()
            self._resize_debounce_timer = loop.call_later(0.045, self._on_resize_settled)
        except RuntimeError:
            self._on_resize_settled()

    def _on_resize_settled(self) -> None:
        """Run one batched redraw pass across all panels once terminal resize stabilizes."""
        self._resizing = False
        self._resize_debounce_timer = None
        with self.batch_update():
            self._header.redraw_for_resize()
            self._metrics.redraw_for_resize()
            self._proc_table.redraw_for_resize()
            self._system_overview.redraw_for_resize()
            self._detail_panel.redraw_for_resize()
            self._services_panel.redraw_for_resize()
            self._footer.redraw_for_resize()

    def _apply_responsive_layout(self, width: int, height: int) -> None:
        """Dynamically adapt Noir dashboard proportions only when crossing layout breakpoints."""
        sidebar_mode = "hidden" if width < 106 else ("wide" if width >= 145 else "normal")
        vert_mode = "ultra" if height < 24 else ("compact" if height < 31 else "full")
        new_state = (sidebar_mode, vert_mode)
        if new_state == self._layout_state:
            return
        self._layout_state = new_state

        bottom_row = self.query_one("#bottom-row", Horizontal)
        right_sidebar = self.query_one("#right-sidebar", Vertical)

        with self.batch_update():
            # Hide right sidebar (Overview + Actions) on narrow terminals; actions remain available via F2 modal
            right_sidebar.set_class(sidebar_mode == "hidden", "hidden-compact")
            right_sidebar.set_class(sidebar_mode == "wide", "wide")
            self._is_compact_sidebar = sidebar_mode == "hidden"

            # Adapt vertical density to preserve process list space
            self._metrics.set_class(vert_mode == "compact", "compact")
            self._metrics.set_class(vert_mode == "ultra", "ultra-compact")
            bottom_row.set_class(vert_mode == "compact", "compact")
            bottom_row.set_class(vert_mode == "ultra", "ultra-compact")
            self._action_panel.set_class(vert_mode == "compact", "compact-actions")

    def _schedule_telemetry_refresh(self) -> None:
        if self._resizing or self._refresh_lock.locked() or isinstance(self.screen, StorageManagerScreen):
            return
        self.run_worker(self._refresh_metrics_and_processes(), exclusive=False, group="telemetry")

    def _schedule_service_refresh(self) -> None:
        if self._resizing or self._svc_lock.locked() or isinstance(self.screen, StorageManagerScreen):
            return
        self.run_worker(self._refresh_services(), exclusive=False, group="services")

    async def _refresh_metrics_and_processes(self) -> None:
        if self._refresh_lock.locked():
            return
        async with self._refresh_lock:
            snap = await self.telemetry.collect()
            procs, total_count, thread_count = await self.proc_manager.collect(
                per_process_gpu=snap.gpu.per_process_gpu,
                per_process_vram=snap.gpu.per_process_vram,
            )
            snap.process_count = total_count
            snap.running_process_count = sum(
                1 for p in procs if p.status == "running" or p.cpu_percent > 0.1
            )
            snap.thread_count = thread_count

            self._last_snapshot = snap
            self._raw_processes = procs
            self._total_proc_count = total_count

            with self.batch_update():
                self._header.update_system(snap.system)
                self._metrics.update_snapshot(snap)
                self._render_process_table()
                self._system_overview.update_overview(snap, procs, self._services)

    async def _refresh_services(self) -> None:
        if self._svc_lock.locked():
            return
        async with self._svc_lock:
            services = await self.svc_manager.list_services()
            self._services = services
            await self._services_panel.update_services(services, scope=self.svc_manager.scope)
            self._system_overview.update_overview(
                self._last_snapshot, self._raw_processes, self._services
            )

    def _render_process_table(self) -> None:
        visible = self.proc_manager.apply_view(self._raw_processes, self.proc_view)
        if self.cfg.process.max_rows > 0:
            visible = visible[: self.cfg.process.max_rows]
        self._proc_table.update_processes(visible, self._total_proc_count, self.proc_view)

    def _show_toast(self, message: str, status: str = "info", duration: float = 4.5) -> None:
        self._toast.remove_class("ok", "error")
        if status == "ok":
            self._toast.add_class("ok")
        elif status == "error":
            self._toast.add_class("error")
        self._toast.update(message)
        self._toast.add_class("visible")
        if self._toast_timer is not None:
            self._toast_timer.stop()
        self._toast_timer = self.set_timer(duration, self._hide_toast)

    def _hide_toast(self) -> None:
        self._toast.remove_class("visible")

    # --- Widget Message Handlers ---

    def on_process_table_panel_process_selected(
        self, event: ProcessTablePanel.ProcessSelected
    ) -> None:
        ram_total = self._last_snapshot.memory.ram_total_bytes if self._last_snapshot else 0
        self._detail_panel.update_process(event.entry, total_ram_bytes=ram_total)
        self._action_panel.update_for_process(event.entry)

    def on_process_table_panel_search_changed(
        self, event: ProcessTablePanel.SearchChanged
    ) -> None:
        self.proc_view.search = event.query
        self._render_process_table()

    def on_process_table_panel_process_activated(
        self, event: ProcessTablePanel.ProcessActivated
    ) -> None:
        self._open_process_details(event.entry, focus_path=False)

    def on_action_panel_action_requested(self, event: ActionPanel.ActionRequested) -> None:
        self._dispatch_process_action(event.action_id)

    def on_action_panel_action_unavailable(self, event: ActionPanel.ActionUnavailable) -> None:
        self._show_toast(event.reason, status="error", duration=4.0)

    def on_services_panel_service_activated(self, event: ServicesPanel.ServiceActivated) -> None:
        self._open_services_modal(initial_service=event.service.name)

    def on_nav_menu_bar_navigate(self, event: NavMenuBar.Navigate) -> None:
        if event.target == "storage":
            self.action_open_storage_manager()
        elif event.target == "services":
            self.action_open_services()

    # --- Keybinding Actions (F1–F10, S, Q, Esc) ---

    def action_open_storage_manager(self) -> None:
        if isinstance(self.screen, StorageManagerScreen):
            return
        self._nav_bar.set_active("storage")
        self.push_screen(StorageManagerScreen(), callback=self._on_storage_manager_closed)

    def _on_storage_manager_closed(self, _res=None) -> None:
        self._nav_bar.set_active("dashboard")
        self.run_worker(self._refresh_metrics_and_processes(), exclusive=False, group="telemetry")

    def action_show_help(self) -> None:
        self.push_screen(HelpModal())

    def action_open_menu(self) -> None:
        if not self._is_compact_sidebar:
            self._action_panel.focus_menu()
            return
        entry = self._proc_table.selected_process
        subtitle = (
            f"Ausgewählt: {entry.name} (PID {entry.pid})" if entry else "Kein Prozess ausgewählt"
        )
        availability = get_action_availability(entry)
        opts = [(aid, f"{icon}  {lbl}") for aid, icon, lbl, _hint, _danger in PROCESS_ACTIONS]
        opts.append(("open_storage", "◫  Storage Manager [S]"))
        disabled = {aid: reason for aid, (ok, reason) in availability.items() if not ok}
        self.push_screen(
            OptionSelectModal(
                "PROZESSAKTIONEN",
                opts,
                subtitle=subtitle,
                disabled_keys=disabled,
            ),
            callback=self._on_compact_action_chosen,
        )

    def _on_compact_action_chosen(self, action_id: Optional[str]) -> None:
        if action_id == "open_storage":
            self.action_open_storage_manager()
            return
        if action_id:
            self._dispatch_process_action(action_id)

    def action_open_search(self) -> None:
        self._proc_table.open_search(self.proc_view.search)

    def action_terminate_selected(self) -> None:
        self._dispatch_process_action("terminate")

    def action_refresh_now(self) -> None:
        self.run_worker(self._refresh_metrics_and_processes(), exclusive=False, group="telemetry")
        self.run_worker(self._refresh_services(), exclusive=False, group="services")
        self._show_toast("Systemdaten, Prozesse und Dienste aktualisiert.", status="ok", duration=2.5)

    def action_toggle_view(self) -> None:
        self.proc_view.tree_mode = not self.proc_view.tree_mode
        self._render_process_table()
        mode_name = "Prozessbaum" if self.proc_view.tree_mode else "Listenansicht"
        self._show_toast(f"Ansicht umgeschaltet: {mode_name}", status="info", duration=2.5)

    def action_open_sort(self) -> None:
        options = [
            ("cpu", "CPU-Auslastung (%)"),
            ("ram", "RAM-Anteil (%)"),
            ("mem", "Speicher (RSS)"),
            ("gpu", "GPU-Auslastung (%)"),
            ("disk_io", "Disk I/O (B/s)"),
            ("pid", "Prozess-ID (PID)"),
            ("name", "Prozessname (A–Z)"),
            ("user", "Benutzer"),
            ("runtime", "Laufzeit"),
            ("toggle_dir", f"Richtung umkehren (aktuell: {'Absteigend ↓' if self.proc_view.descending else 'Aufsteigend ↑'})"),
        ]
        self.push_screen(
            OptionSelectModal(
                "SORTIERUNG WÄHLEN",
                options,
                selected_key=self.proc_view.sort_by,
            ),
            callback=self._on_sort_selected,
        )

    def _on_sort_selected(self, choice: Optional[str]) -> None:
        if not choice:
            return
        if choice == "toggle_dir":
            self.proc_view.descending = not self.proc_view.descending
        elif choice == self.proc_view.sort_by:
            self.proc_view.descending = not self.proc_view.descending
        else:
            self.proc_view.sort_by = choice
            self.proc_view.descending = choice not in {"pid", "name", "user"}
        self._render_process_table()
        self._show_toast(
            f"Sortierung: {self.proc_view.sort_by.upper()} ({'↓' if self.proc_view.descending else '↑'})",
            status="info",
            duration=2.5,
        )

    def action_open_filter(self) -> None:
        k_state = "ausblenden" if self.proc_view.show_kernel_threads else "anzeigen"
        options = [
            ("all", "Alle Prozesse"),
            ("user", "Nur eigene Benutzerprozesse"),
            ("active", "Nur aktive Prozesse (CPU > 0% / laufend)"),
            ("high_mem", "Hoher Speicherverbrauch (RAM ≥ 1%)"),
            ("root", "Nur Root-Prozesse"),
            ("toggle_kernel", f"Kernel-Threads {k_state}"),
            ("clear_search", "Aktive Suche zurücksetzen"),
        ]
        self.push_screen(
            OptionSelectModal(
                "PROZESSFILTER WÄHLEN",
                options,
                selected_key=self.proc_view.mode,
            ),
            callback=self._on_filter_selected,
        )

    def _on_filter_selected(self, choice: Optional[str]) -> None:
        if not choice:
            return
        if choice == "toggle_kernel":
            self.proc_view.show_kernel_threads = not self.proc_view.show_kernel_threads
        elif choice == "clear_search":
            self.proc_view.search = ""
            self._proc_table.close_search(clear=True)
        else:
            self.proc_view.mode = choice
        self._render_process_table()
        self._show_toast(f"Filter aktualisiert: {self.proc_view.mode}", status="info", duration=2.5)

    def action_open_services(self) -> None:
        svc = self._services_panel.selected_service
        self._open_services_modal(initial_service=svc.name if svc else None)

    def action_handle_escape(self) -> None:
        if self._proc_table.is_search_open:
            self._proc_table.close_search(clear=False)
            return
        if self.proc_view.search:
            self.proc_view.search = ""
            self._render_process_table()
            self._show_toast("Suchfilter zurückgesetzt.", status="info", duration=2.0)
            return
        self._proc_table.focus_table()

    def action_quit_app(self) -> None:
        self.exit()

    # --- Process Actions Execution ---

    def _dispatch_process_action(self, action_id: str) -> None:
        entry = self._proc_table.selected_process
        if entry is None:
            self._show_toast("Kein Prozess ausgewählt.", status="error")
            return

        # Enforce authoritative availability rules (never silently execute disabled actions)
        avail = get_action_availability(entry)
        enabled, disabled_reason = avail.get(action_id, (False, "Unbekannte Aktion."))
        if not enabled:
            self._show_toast(disabled_reason, status="error", duration=4.5)
            return

        if action_id == "details":
            self._open_process_details(entry, focus_path=False)
            return
        if action_id == "path":
            self._open_process_details(entry, focus_path=True)
            return
        if action_id == "tree":
            family = ProcessManager.build_process_family(self._raw_processes, entry.pid)
            self.push_screen(ProcessTreeModal(entry, family))
            return
        if action_id == "renice":
            self.push_screen(
                ReniceModal(entry),
                callback=lambda val: self._apply_renice(entry, val),
            )
            return
        if action_id == "resume":
            res = self.proc_actions.resume(entry.pid)
            self._show_toast(res.message, status="ok" if res.ok else "error", duration=4.5)
            self.run_worker(self._refresh_metrics_and_processes(), exclusive=False, group="telemetry")
            return

        # Critical signal actions (terminate, kill, suspend) -> check hard protection & confirm
        hard_blocked, warning = assess_process_risk(
            entry.pid, action_id, name=entry.name, username=entry.username, ppid=entry.ppid
        )
        if hard_blocked:
            self._show_toast(warning, status="error", duration=5.5)
            return

        titles = {
            "terminate": ("PROZESS BEENDEN (SIGTERM)", "SIGTERM senden"),
            "kill": ("PROZESS ERZWUNGEN BEENDEN (SIGKILL)", "SIGKILL erzwingen"),
            "suspend": ("PROZESS PAUSIEREN (SIGSTOP)", "Pausieren"),
        }
        title, btn_label = titles.get(action_id, ("AKTION BESTÄTIGEN", "Ausführen"))
        body = (
            f"Prozess:  {entry.name} (PID {entry.pid})\n"
            f"Benutzer: {entry.username}\n"
            f"Befehl:   {entry.cmdline[:100]}"
        )
        self.push_screen(
            ConfirmActionModal(
                title=title,
                body=body,
                warning=warning,
                confirm_label=btn_label,
                danger=True,
            ),
            callback=lambda confirmed: self._execute_signal(entry, action_id, bool(confirmed)),
        )

    def _execute_signal(self, entry: ProcessEntry, action_id: str, confirmed: bool) -> None:
        if not confirmed:
            self._show_toast("Aktion abgebrochen.", status="info", duration=2.0)
            return
        if action_id == "terminate":
            res = self.proc_actions.terminate(entry.pid, force_protected=True)
        elif action_id == "kill":
            res = self.proc_actions.kill(entry.pid, force_protected=True)
        elif action_id == "suspend":
            res = self.proc_actions.suspend(entry.pid, force_protected=True)
        else:
            return
        self._show_toast(res.message, status="ok" if res.ok else "error", duration=5.0)
        self.run_worker(self._refresh_metrics_and_processes(), exclusive=False, group="telemetry")

    def _apply_renice(self, entry: ProcessEntry, new_nice: Optional[int]) -> None:
        if new_nice is None:
            return
        res = self.proc_actions.set_nice(entry.pid, new_nice)
        self._show_toast(res.message, status="ok" if res.ok else "error", duration=5.0)
        self.run_worker(self._refresh_metrics_and_processes(), exclusive=False, group="telemetry")

    def _open_process_details(self, entry: ProcessEntry, focus_path: bool = False) -> None:
        self.run_worker(
            self._open_process_details_async(entry, focus_path=focus_path),
            exclusive=False,
            group="inspect",
        )

    async def _open_process_details_async(
        self, entry: ProcessEntry, focus_path: bool = False
    ) -> None:
        fresh = await self.proc_manager.inspect_process(entry.pid)
        if fresh is not None:
            # Preserve live CPU%, GPU%, and Disk I/O from the snapshot
            fresh.cpu_percent = entry.cpu_percent
            fresh.gpu_percent = entry.gpu_percent
            fresh.gpu_vram_bytes = entry.gpu_vram_bytes
            fresh.disk_io_bytes_per_sec = entry.disk_io_bytes_per_sec
            target = fresh
        else:
            target = entry
        ram_total = self._last_snapshot.memory.ram_total_bytes if self._last_snapshot else 0
        self.push_screen(
            ProcessDetailModal(target, total_ram_bytes=ram_total, focus_path=focus_path)
        )

    # --- Systemd Services Actions ---

    def _open_services_modal(self, initial_service: Optional[str] = None) -> None:
        self.push_screen(
            ServiceManagerModal(
                self._services,
                scope=self.svc_manager.scope,
                initial_service=initial_service,
            ),
            callback=self._on_service_modal_result,
        )

    def _on_service_modal_result(self, result: Optional[tuple[str, str, str]]) -> None:
        if not result:
            return
        action, service_name, scope = result

        if action == "toggle_scope":
            self.svc_manager.scope = scope
            self.run_worker(self._switch_scope_and_reopen(), exclusive=False, group="services")
            return

        if action == "logs":
            self.run_worker(
                self._show_service_logs(service_name, scope), exclusive=False, group="services"
            )
            return

        # Confirm mutating systemd actions
        warn = (
            "Systemweite Dienständerung erfordert ggf. eine privilegierte Authentifizierung (Polkit/sudo)."
            if scope == "system"
            else ""
        )
        self.push_screen(
            ConfirmActionModal(
                title=f"SYSTEMD-DIENST: {action.upper()}",
                body=f"Dienst:  {service_name}\nBereich: {scope}\nAktion:  systemctl {action} {service_name}",
                warning=warn,
                confirm_label=action.capitalize(),
                danger=action in {"stop", "disable"},
            ),
            callback=lambda ok: (
                self.run_worker(
                    self._run_service_action(service_name, action, scope),
                    exclusive=False,
                    group="services",
                )
                if ok
                else self._show_toast("Dienstaktion abgebrochen.", status="info", duration=2.0)
            ),
        )

    async def _switch_scope_and_reopen(self) -> None:
        await self._refresh_services()
        self._open_services_modal()

    async def _run_service_action(self, service_name: str, action: str, scope: str) -> None:
        self._show_toast(f"Führe 'systemctl {action} {service_name}' aus…", status="info", duration=8.0)
        res = await self.svc_manager.execute_action(service_name, action, scope=scope)
        msg = f"{res.message} ({res.details})" if (not res.ok and res.details) else res.message
        self._show_toast(msg, status="ok" if res.ok else "error", duration=6.0)
        await self._refresh_services()

    async def _show_service_logs(self, service_name: str, scope: str) -> None:
        res = await self.svc_manager.get_logs(service_name, lines=80, scope=scope)
        content = res.details if res.details else res.message
        self.push_screen(
            LogViewerModal(f"PROTOKOLL — {service_name} ({scope})", content)
        )
