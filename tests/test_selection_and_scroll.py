"""Regression tests for stable PID selection, no auto-follow, sorting, and mouse-wheel scrolling."""

from __future__ import annotations

import asyncio

import pytest
from textual.events import MouseScrollDown, MouseScrollUp

from void_monitor.config import GeneralConfig, VoidConfig
from void_monitor.models import ProcessEntry
from void_monitor.ui.app import VoidMonitorApp
from void_monitor.ui.modals import OptionSelectModal, ServiceManagerModal


def _make_procs(
    count: int = 80, boost_pid: int | None = None, boost_cpu: float = 0.0
) -> list[ProcessEntry]:
    """Generate deterministic process snapshots to simulate live CPU/RAM ranking shifts."""
    entries: list[ProcessEntry] = []
    for i in range(count):
        pid = 1000 + i
        cpu = float(count - i) * 0.5
        mem_pct = float((i * 7) % count) * 0.25
        if boost_pid is not None and pid == boost_pid:
            cpu = boost_cpu
        entries.append(
            ProcessEntry(
                pid=pid,
                ppid=1,
                username="testuser",
                group_name="testuser",
                name=f"proc_{pid}",
                cpu_percent=cpu,
                memory_percent=mem_pct,
                memory_rss_bytes=int((mem_pct + 0.1) * 50 * 1024 * 1024),
                gpu_percent=None,
                gpu_vram_bytes=None,
                runtime_seconds=100.0 + i,
                status="sleeping",
                nice=0,
                num_threads=2,
                cmdline=f"/usr/bin/proc_{pid} --run",
                exe_path=f"/usr/bin/proc_{pid}",
                disk_io_bytes_per_sec=float(i * 128),
            )
        )
    return entries


def _manual_refresh_config() -> VoidConfig:
    return VoidConfig(general=GeneralConfig(refresh_interval=30.0, service_refresh_interval=120.0))


async def _wait_initial_workers(app: VoidMonitorApp, pilot) -> None:
    """Let startup workers settle before driving deterministic synthetic updates."""
    app.workers.cancel_group(app, "telemetry")
    await asyncio.sleep(0.1)
    await pilot.pause()


@pytest.mark.asyncio
async def test_no_auto_follow_when_selected_pid_drops_in_ranking() -> None:
    """Selecting a process must NOT cause viewport to follow it when CPU/RAM changes its row index."""
    app = VoidMonitorApp(config=_manual_refresh_config())
    async with app.run_test(size=(130, 34)) as pilot:
        await _wait_initial_workers(app, pilot)

        # Frame 1: PID 1002 is at row 2
        procs_t1 = _make_procs(80)
        app._raw_processes = procs_t1
        app._total_proc_count = len(procs_t1)
        app._render_process_table()
        await pilot.pause()

        table = app._proc_table._table
        assert table.scroll_y == 0

        # User selects row 2 (PID 1002) via arrow keys
        await pilot.press("down", "down")
        await pilot.pause()
        assert app._proc_table.selected_process is not None
        assert app._proc_table.selected_process.pid == 1002
        assert table.scroll_y == 0

        # Frame 2: PID 1002 drops to 0.0% CPU -> moves all the way down to row 79!
        procs_t2 = _make_procs(80, boost_pid=1002, boost_cpu=0.0)
        app._raw_processes = procs_t2
        app._render_process_table()
        await pilot.pause()
        await asyncio.sleep(0.05)
        await pilot.pause()

        # PID selection stays 1002, row index shifted to 79, viewport MUST NOT jump!
        assert app._proc_table.selected_process is not None
        assert app._proc_table.selected_process.pid == 1002
        assert table.cursor_row == 79
        assert table.scroll_y == 0, f"Viewport auto-followed selected PID to scroll_y={table.scroll_y}!"

        # Frame 3: PID 1002 jumps back up to 20.0% CPU -> STILL no auto-scroll!
        procs_t3 = _make_procs(80, boost_pid=1002, boost_cpu=20.0)
        app._raw_processes = procs_t3
        app._render_process_table()
        await pilot.pause()
        await asyncio.sleep(0.05)
        await pilot.pause()

        assert app._proc_table.selected_process.pid == 1002
        assert table.scroll_y == 0

        # Frame 4: PID 1002 exits -> predictable replacement selection without scroll jump
        procs_t4 = [p for p in procs_t3 if p.pid != 1002]
        app._raw_processes = procs_t4
        app._render_process_table()
        await pilot.pause()

        assert app._proc_table.selected_process is not None
        assert app._proc_table.selected_process.pid != 1002
        assert table.scroll_y == 0


@pytest.mark.asyncio
async def test_scroll_position_preserved_across_updates_and_sorting() -> None:
    """User scroll position must survive repeated telemetry updates and sorting by CPU & RAM."""
    app = VoidMonitorApp(config=_manual_refresh_config())
    async with app.run_test(size=(130, 34)) as pilot:
        await _wait_initial_workers(app, pilot)

        procs = _make_procs(90)
        app._raw_processes = procs
        app._total_proc_count = len(procs)
        app._render_process_table()
        await pilot.pause()

        table = app._proc_table._table
        assert app._proc_table.selected_process is not None
        initial_pid = app._proc_table.selected_process.pid
        assert initial_pid == 1000

        # User scrolls viewport down to row 30 while PID 1000 stays selected
        table.scroll_to(y=30, animate=False, force=True)
        await pilot.pause()
        assert table.scroll_y == 30

        # 3 consecutive telemetry updates with shifting CPU rankings
        for cpu_val in (5.0, 50.0, 0.1):
            updated = _make_procs(90, boost_pid=initial_pid, boost_cpu=cpu_val)
            app._raw_processes = updated
            app._render_process_table()
            await pilot.pause()
            await asyncio.sleep(0.05)
            await pilot.pause()
            assert table.scroll_y == 30, f"scroll_y drifted to {table.scroll_y} after update!"
            assert app._proc_table.selected_process.pid == initial_pid

        # Sort by RAM descending -> order updates cleanly, PID & scroll preserved
        app._on_sort_selected("ram")
        await pilot.pause()
        ordered = app.proc_manager.apply_view(app._raw_processes, app.proc_view)
        rss_vals = [p.memory_rss_bytes for p in ordered]
        assert rss_vals == sorted(rss_vals, reverse=True)
        assert app._proc_table.selected_process.pid == initial_pid
        assert table.scroll_y == 30

        # Sort back by CPU descending -> sorted by CPU, PID & scroll preserved
        app._on_sort_selected("cpu")
        await pilot.pause()
        ordered_cpu = app.proc_manager.apply_view(app._raw_processes, app.proc_view)
        cpu_vals = [p.cpu_percent for p in ordered_cpu]
        assert cpu_vals == sorted(cpu_vals, reverse=True)
        assert app._proc_table.selected_process.pid == initial_pid
        assert table.scroll_y == 30


@pytest.mark.asyncio
async def test_mouse_wheel_scroll_focus_stability_and_f2() -> None:
    """Mouse wheel scrolls process table up/down without changing selection or focus; F2 still works."""
    app = VoidMonitorApp(config=_manual_refresh_config())
    async with app.run_test(size=(130, 34)) as pilot:
        await _wait_initial_workers(app, pilot)

        procs = _make_procs(90)
        app._raw_processes = procs
        app._total_proc_count = len(procs)
        app._render_process_table()
        await pilot.pause()

        table = app._proc_table._table
        # Single mouse click selects one process cleanly
        await pilot.click("#process-table", offset=(6, 3))
        await pilot.pause()
        clicked_pid = app._proc_table.selected_process.pid
        assert clicked_pid in {p.pid for p in procs}
        assert app.focused is table

        # Mouse wheel DOWN scrolls the process table cleanly
        y_before = table.scroll_y
        for _ in range(4):
            table.post_message(
                MouseScrollDown(
                    table,
                    x=5,
                    y=3,
                    delta_x=0,
                    delta_y=1,
                    button=0,
                    shift=False,
                    meta=False,
                    ctrl=False,
                    screen_x=10,
                    screen_y=10,
                )
            )
        await pilot.pause()
        y_after_down = table.scroll_y
        assert y_after_down > y_before, "Mouse wheel down did not scroll process table!"
        # Scrolling MUST NOT change selected PID or steal focus
        assert app._proc_table.selected_process.pid == clicked_pid
        assert app.focused is table

        # Telemetry refresh right after scroll keeps scroll_y, PID, and focus untouched
        app._raw_processes = _make_procs(90, boost_pid=clicked_pid, boost_cpu=0.0)
        app._render_process_table()
        await pilot.pause()
        await asyncio.sleep(0.05)
        await pilot.pause()
        assert table.scroll_y == y_after_down
        assert app._proc_table.selected_process.pid == clicked_pid
        assert app.focused is table

        # Mouse wheel UP scrolls back up without altering selection
        for _ in range(2):
            table.post_message(
                MouseScrollUp(
                    table,
                    x=5,
                    y=3,
                    delta_x=0,
                    delta_y=-1,
                    button=0,
                    shift=False,
                    meta=False,
                    ctrl=False,
                    screen_x=10,
                    screen_y=10,
                )
            )
        await pilot.pause()
        assert table.scroll_y < y_after_down, "Mouse wheel up did not scroll process table!"
        assert app._proc_table.selected_process.pid == clicked_pid
        assert app.focused is table

        # Press F2 -> focuses Action Menu bound to the exact clicked PID
        await pilot.press("f2")
        await pilot.pause()
        assert app.focused is app._action_panel._list
        assert app._action_panel._selected_entry is not None
        assert app._action_panel._selected_entry.pid == clicked_pid


@pytest.mark.asyncio
async def test_f2_compact_after_scroll_and_modal_scrolling() -> None:
    """Verify F2 works on compact screen after scroll and mouse wheel still scrolls open modals."""
    app = VoidMonitorApp(config=_manual_refresh_config())
    async with app.run_test(size=(92, 26)) as pilot:
        await _wait_initial_workers(app, pilot)

        procs = _make_procs(70)
        app._raw_processes = procs
        app._total_proc_count = len(procs)
        app._render_process_table()
        await pilot.pause()

        table = app._proc_table._table
        await pilot.click("#process-table", offset=(6, 2))
        await pilot.pause()
        clicked_pid = app._proc_table.selected_process.pid

        table.scroll_to(y=20, animate=False, force=True)
        await pilot.pause()
        assert table.scroll_y == 20

        # F2 on compact screen opens OptionSelectModal for the exact clicked PID
        await pilot.press("f2")
        await pilot.pause()
        assert isinstance(app.screen, OptionSelectModal)
        assert str(clicked_pid) in str(app.screen.query_one(".modal-subtitle").render())
        await pilot.press("escape")
        await pilot.pause()
        assert table.scroll_y == 20

        # Open F9 ServiceManagerModal and verify mouse wheel scrolls inside the modal list
        await app._refresh_services()
        await pilot.press("f9")
        await pilot.pause()
        assert isinstance(app.screen, ServiceManagerModal)
        svc_list = app.screen.query_one("#svc-modal-list")
        if svc_list.max_scroll_y > 0:
            svc_before = svc_list.scroll_y
            svc_list.post_message(
                MouseScrollDown(
                    svc_list,
                    x=5,
                    y=3,
                    delta_x=0,
                    delta_y=1,
                    button=0,
                    shift=False,
                    meta=False,
                    ctrl=False,
                    screen_x=10,
                    screen_y=10,
                )
            )
            await pilot.pause()
            assert svc_list.scroll_y > svc_before
        await pilot.press("escape")
        await pilot.pause()
        assert table.scroll_y == 20


@pytest.mark.asyncio
async def test_live_os_telemetry_updates_preserve_scroll_and_selection() -> None:
    """Real Linux telemetry refreshes must never reset scroll_y or drop a living PID."""
    app = VoidMonitorApp()
    async with app.run_test(size=(130, 34)) as pilot:
        await app._refresh_metrics_and_processes()
        await pilot.pause()

        table = app._proc_table._table
        # Pick PID 1 (always alive on Linux) or currently selected living process
        await pilot.press("down")
        await pilot.pause()
        selected_pid = app._proc_table.selected_process.pid

        # Scroll down and trigger 3 real OS telemetry + process refreshes
        table.scroll_to(y=15, animate=False, force=True)
        await pilot.pause()
        assert table.scroll_y == 15

        for _ in range(3):
            await asyncio.sleep(0.15)
            await app._refresh_metrics_and_processes()
            await pilot.pause()
            assert table.scroll_y == 15
            assert app._proc_table.selected_process is not None
            assert app._proc_table.selected_process.pid == selected_pid
            assert app.focused is table


@pytest.mark.asyncio
async def test_identical_refresh_does_not_repaint_table_but_changes_do() -> None:
    """A refresh with no visible change must not touch the DataTable; a real change must."""
    app = VoidMonitorApp(config=_manual_refresh_config())
    async with app.run_test(size=(130, 34)) as pilot:
        await _wait_initial_workers(app, pilot)
        panel = app._proc_table

        procs = _make_procs(60)
        app._raw_processes = procs
        app._total_proc_count = len(procs)
        app._render_process_table()
        await pilot.pause()
        base = panel.sync_count

        # Same data (fresh objects, identical values) x5 => zero additional repaints
        for _ in range(5):
            app._raw_processes = _make_procs(60)
            app._render_process_table()
        await pilot.pause()
        assert panel.sync_count == base, "unchanged data repainted the table"

        # One visible value changes => exactly one repaint
        app._raw_processes = _make_procs(60, boost_pid=1010, boost_cpu=77.0)
        app._render_process_table()
        await pilot.pause()
        assert panel.sync_count == base + 1


@pytest.mark.asyncio
async def test_offscreen_row_update_invalidates_line_cache_without_scroll_jump() -> None:
    """Regression test for off-screen _line_cache invalidation during selective sync_rows()."""
    app = VoidMonitorApp(config=_manual_refresh_config())
    async with app.run_test(size=(130, 34)) as pilot:
        await _wait_initial_workers(app, pilot)

        app.proc_view.sort_by = "pid"
        app.proc_view.descending = False
        app._raw_processes = _make_procs(65, boost_pid=1045, boost_cpu=1.2)
        app._total_proc_count = 65
        app._render_process_table()
        await pilot.pause()

        table = app._proc_table._table
        selected_pid = app._proc_table.selected_process.pid
        assert selected_pid == 1000

        # 1. Scroll down so row 45 (PID 1045) renders and populates DataTable._line_cache
        table.scroll_to(y=38, animate=False, force=True)
        await pilot.pause()
        rel_y = 45 + table.header_height - int(table.scroll_y)
        before_text = "".join(seg.text for seg in table.render_line(rel_y))
        assert "1045" in before_text
        assert "1.2%" in before_text

        # 2. Scroll back to top so row 45 is completely off-screen
        table.scroll_to(y=0, animate=False, force=True)
        await pilot.pause()
        assert table.scroll_y == 0

        # 3. Update off-screen PID 1045 CPU from 1.2% -> 88.8% (same row count => can_partial=True)
        app._raw_processes = _make_procs(65, boost_pid=1045, boost_cpu=88.8)
        app._render_process_table()
        await pilot.pause()

        # Viewport and selected PID must remain untouched at the top
        assert table.scroll_y == 0
        assert app._proc_table.selected_process.pid == selected_pid
        assert table.cursor_row == 0

        # 4. Scroll back down to row 45 without moving cursor: must render fresh 88.8%, never stale 1.2%
        table.scroll_to(y=38, animate=False, force=True)
        await pilot.pause()
        after_text = "".join(seg.text for seg in table.render_line(rel_y))
        assert "1045" in after_text
        assert "88.8%" in after_text, f"Stale _line_cache strip rendered: {after_text!r}"
        assert "1.2%" not in after_text
