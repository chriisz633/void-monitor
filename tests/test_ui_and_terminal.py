"""End-to-end UI, compact table, system overview, action menu, resize, and PTY tests."""

from __future__ import annotations

import asyncio
import os
import pty
import select
import signal
import subprocess
import sys
import time

import psutil
import pytest
from textual.containers import Vertical

from void_monitor.config import GeneralConfig, VoidConfig
from void_monitor.models import ProcessEntry
from void_monitor.ui.app import VoidMonitorApp
from void_monitor.ui.modals import (
    ConfirmActionModal,
    HelpModal,
    OptionSelectModal,
    ProcessDetailModal,
    ProcessTreeModal,
    ServiceManagerModal,
)
from void_monitor.ui.widgets.process_table import ProcessTablePanel


@pytest.mark.asyncio
async def test_dashboard_startup_live_data_and_keybindings() -> None:
    app = VoidMonitorApp()
    async with app.run_test(size=(130, 38)) as pilot:
        await asyncio.sleep(0.5)
        await pilot.pause()

        assert app._last_snapshot is not None
        assert len(app._raw_processes) > 10
        assert app._proc_table.selected_process is not None

        # Verify System Overview populated from existing snapshot/processes without extra collectors
        overview_text = str(app._system_overview.render())
        assert "SYSTEMÜBERSICHT" in overview_text
        assert "Top CPU-Prozesse" in overview_text
        assert "Top RAM-Prozesse" in overview_text
        assert "Proz:" in overview_text
        assert "Netz:" in overview_text

        # F1 Help modal opens & Escape closes
        await pilot.press("f1")
        await pilot.pause()
        assert isinstance(app.screen, HelpModal)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, HelpModal)

        # F6 toggles tree view on and off
        assert app.proc_view.tree_mode is False
        await pilot.press("f6")
        await pilot.pause()
        assert app.proc_view.tree_mode is True
        await pilot.press("f6")
        await pilot.pause()
        assert app.proc_view.tree_mode is False

        # F7 Sort modal opens & closes
        await pilot.press("f7")
        await pilot.pause()
        assert isinstance(app.screen, OptionSelectModal)
        await pilot.press("escape")
        await pilot.pause()

        # F8 Filter modal opens & closes
        await pilot.press("f8")
        await pilot.pause()
        assert isinstance(app.screen, OptionSelectModal)
        await pilot.press("escape")
        await pilot.pause()

        # F9 Services modal opens & closes
        await pilot.press("f9")
        await pilot.pause()
        assert isinstance(app.screen, ServiceManagerModal)
        await pilot.press("escape")
        await pilot.pause()

        # F3 Search opens inline search bar & filters processes
        await pilot.press("f3")
        await pilot.pause()
        assert app._proc_table.is_search_open
        await pilot.press("escape")
        await pilot.pause()
        assert not app._proc_table.is_search_open

        # F5 Immediate refresh works without error
        await pilot.press("f5")
        await pilot.pause()


@pytest.mark.asyncio
async def test_compact_table_columns_and_long_process_names() -> None:
    """Verify exact 7 compact columns, short name truncation, and full cmdline in ProcessDetailModal."""
    # Deterministic: no periodic refresh may replace the synthetic process list mid-test.
    app = VoidMonitorApp(
        config=VoidConfig(general=GeneralConfig(refresh_interval=30.0, service_refresh_interval=120.0))
    )
    async with app.run_test(size=(120, 34)) as pilot:
        await asyncio.sleep(0.35)
        await pilot.pause()
        app.workers.cancel_group(app, "telemetry")
        await asyncio.sleep(0.1)
        await pilot.pause()

        col_labels = [str(c.label) for c in app._proc_table._table.columns.values()]
        assert col_labels == ["PID", "Prozess", "CPU %", "RAM", "GPU %", "Disk I/O", "Status"]

        long_name = "super_extremely_long_process_name_" + ("x" * 160)
        long_cmd = f"/opt/very/deep/directory/structure/{long_name} --verbose --config=/etc/void/long.conf"
        synthetic = ProcessEntry(
            pid=999999,
            ppid=1,
            username="testuser",
            group_name="testuser",
            name=long_name,
            cpu_percent=12.5,
            memory_percent=3.2,
            memory_rss_bytes=512 * 1024 * 1024,
            gpu_percent=None,
            gpu_vram_bytes=None,
            runtime_seconds=125.0,
            status="sleeping",
            nice=0,
            num_threads=4,
            cmdline=long_cmd,
            exe_path=f"/opt/very/deep/{long_name}",
            cwd="/home/testuser",
            disk_io_bytes_per_sec=2048.0,
        )

        # Table renders ONLY truncated short name (never full cmdline, never wider than column)
        formatted = ProcessTablePanel.format_proc_name(synthetic, tree_mode=False, max_width=20)
        assert len(formatted) <= 20
        assert formatted.endswith("…")
        assert "--verbose" not in formatted

        # Update table directly with synthetic long-name process (avoids 1s timer overwrite race)
        app._proc_table.update_processes([synthetic], 1, app.proc_view)
        await pilot.pause()

        assert app._proc_table.selected_process is not None
        assert app._proc_table.selected_process.pid == 999999

        # Opening details retains the complete untruncated cmdline & exe path
        app._open_process_details(synthetic, focus_path=False)
        await pilot.pause()
        assert isinstance(app.screen, ProcessDetailModal)
        modal_text = str(app.screen.query_one(".modal-body").render())
        assert long_cmd in modal_text
        assert synthetic.exe_path in modal_text
        assert "Disk I/O:" in modal_text
        await pilot.press("escape")
        await pilot.pause()


@pytest.mark.asyncio
async def test_responsive_terminal_sizes() -> None:
    """Verify dashboard adapts cleanly at 80x22, 92x26, 120x34, and 160x44."""
    for size in [(160, 44), (120, 34), (92, 26), (80, 22)]:
        app = VoidMonitorApp()
        async with app.run_test(size=size) as pilot:
            await asyncio.sleep(0.25)
            await pilot.pause()
            sidebar = app.query_one("#right-sidebar", Vertical)
            if size[0] < 106:
                assert sidebar.has_class("hidden-compact")
                # F2 opens context-aware Process Actions modal on compact screens
                await pilot.press("f2")
                await pilot.pause()
                assert isinstance(app.screen, OptionSelectModal)
                await pilot.press("escape")
                await pilot.pause()
            else:
                assert not sidebar.has_class("hidden-compact")
                if size[0] >= 145:
                    assert sidebar.has_class("wide")
            # Process table always remains visible and populated
            assert app._proc_table.display is True
            assert len(app._proc_table._table.columns) == 7


@pytest.mark.asyncio
async def test_ui_process_termination_flow_with_confirmation() -> None:
    """Verify searching a real child process in UI and terminating it via SIGTERM with confirmation."""
    dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        app = VoidMonitorApp()
        async with app.run_test(size=(130, 36)) as pilot:
            await asyncio.sleep(0.45)
            await pilot.pause()

            app.proc_view.search = str(dummy.pid)
            app._render_process_table()
            await pilot.pause()

            selected = app._proc_table.selected_process
            assert selected is not None and selected.pid == dummy.pid

            # Press F4 -> opens safety confirmation modal
            await pilot.press("f4")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmActionModal)

            # Confirm with 'y' -> actually sends SIGTERM to dummy process
            await pilot.press("y")
            await pilot.pause()

            dummy.wait(timeout=5)
            assert dummy.returncode is not None
            assert app._toast.has_class("ok")
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=3)


@pytest.mark.asyncio
async def test_ui_action_menu_suspend_resume_tree_kill_and_permission_error() -> None:
    """End-to-end UI test for SIGSTOP, SIGCONT, ProcessTreeModal, SIGKILL confirmation, and PermissionError."""
    dummy = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
        ]
    )
    try:
        ps_dummy = psutil.Process(dummy.pid)
        app = VoidMonitorApp()
        async with app.run_test(size=(140, 38)) as pilot:
            await asyncio.sleep(0.45)
            await pilot.pause()

            app.proc_view.search = str(dummy.pid)
            app._render_process_table()
            await pilot.pause()

            # While running: suspend enabled, resume disabled
            assert app._action_panel._items["suspend"].action_enabled is True
            assert app._action_panel._items["resume"].action_enabled is False

            # Trigger ProcessTreeModal via action menu
            app._dispatch_process_action("tree")
            await pilot.pause()
            assert isinstance(app.screen, ProcessTreeModal)
            await pilot.press("escape")
            await pilot.pause()

            # Trigger SIGSTOP (suspend) with confirmation -> process pauses
            app._dispatch_process_action("suspend")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmActionModal)
            await pilot.press("y")
            await asyncio.sleep(0.25)
            await app._refresh_metrics_and_processes()
            await pilot.pause()
            assert ps_dummy.status() == psutil.STATUS_STOPPED

            # Now action menu dynamically flips: suspend disabled, resume enabled!
            assert app._action_panel._items["suspend"].action_enabled is False
            assert app._action_panel._items["resume"].action_enabled is True

            # Trigger SIGCONT (resume) -> process resumes
            app._dispatch_process_action("resume")
            await asyncio.sleep(0.25)
            await app._refresh_metrics_and_processes()
            await pilot.pause()
            assert ps_dummy.status() != psutil.STATUS_STOPPED
            assert app._toast.has_class("ok")

            # Trigger SIGKILL (kill) -> requires safety confirmation -> kills with -9
            app._dispatch_process_action("kill")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmActionModal)
            await pilot.press("y")
            await pilot.pause()
            rc = dummy.wait(timeout=5)
            assert rc == -9
            assert app._toast.has_class("ok")

            # Permission error on a root process (when non-root) must NEVER show ok toast
            if os.geteuid() != 0:
                root_entry = next(
                    (p for p in app._raw_processes if p.pid > 2 and p.username == "root" and not p.is_kernel_thread),
                    None,
                )
                if root_entry is not None:
                    app.proc_view.search = str(root_entry.pid)
                    app._render_process_table()
                    await pilot.pause()
                    app._dispatch_process_action("terminate")
                    await pilot.pause()
                    assert isinstance(app.screen, ConfirmActionModal)
                    await pilot.press("y")
                    await pilot.pause()
                    assert app._toast.has_class("error")
                    assert not app._toast.has_class("ok")
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=3)


def test_real_pty_fullscreen_alt_screen_and_sigterm_restore() -> None:
    """Launch VOID in a real PTY, verify alternate screen entry & clean SIGTERM restoration."""
    master_fd, slave_fd = pty.openpty()
    env = os.environ.copy()
    env["PYTHONPATH"] = os.path.abspath("src")
    env["TERM"] = "xterm-256color"

    proc = subprocess.Popen(
        [sys.executable, "-m", "void_monitor"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=env,
        close_fds=True,
    )
    os.close(slave_fd)

    captured = bytearray()
    try:
        # Wait until TUI enters alternate screen buffer (up to 4s under CPU load)
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            r, _, _ = select.select([master_fd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(master_fd, 4096)
                    if not chunk:
                        break
                    captured.extend(chunk)
                    if b"\x1b[?1049h" in captured:
                        time.sleep(0.25)
                        break
                except OSError:
                    break

        proc.send_signal(signal.SIGTERM)
        exit_deadline = time.monotonic() + 5.0
        while time.monotonic() < exit_deadline:
            r, _, _ = select.select([master_fd], [], [], 0.1)
            if r:
                try:
                    chunk = os.read(master_fd, 4096)
                    if not chunk:
                        break
                    captured.extend(chunk)
                except OSError:
                    break
            if proc.poll() is not None:
                break

        rc = proc.wait(timeout=5)
        output = captured.decode("utf-8", errors="ignore")

        assert rc == 0, f"Expected clean exit code 0 on SIGTERM, got {rc}"
        assert "\x1b[?1049h" in output
        assert "\x1b[?1049l" in output
        assert "\x1b[?25h" in output
    finally:
        os.close(master_fd)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
