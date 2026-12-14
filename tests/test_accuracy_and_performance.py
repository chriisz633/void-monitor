"""Phase 7 regression tests: measurement accuracy, counter resets, GPU honesty, resize & leak stability."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from void_monitor.processes.manager import ProcessManager, parse_proc_io_bytes, parse_proc_stat
from void_monitor.telemetry.cpu import compute_cpu_delta_percent, read_proc_stat_counters
from void_monitor.telemetry.disk import compute_disk_io_deltas, is_whole_physical_disk
from void_monitor.telemetry.gpu import GpuCollector
from void_monitor.telemetry.memory import MemoryCollector
from void_monitor.telemetry.network import compute_network_deltas, is_physical_interface
from void_monitor.ui.app import VoidMonitorApp


def test_cpu_delta_known_counters_and_proc_stat_parser(tmp_path: Path) -> None:
    # Exact known counter deltas: (total, idle)
    assert compute_cpu_delta_percent((1000, 500), (2000, 1500)) == pytest.approx(0.0)
    assert compute_cpu_delta_percent((1000, 500), (2000, 1250)) == pytest.approx(25.0)
    assert compute_cpu_delta_percent((1000, 500), (2000, 1000)) == pytest.approx(50.0)
    assert compute_cpu_delta_percent((1000, 500), (2000, 500)) == pytest.approx(100.0)

    # Zero advance or backward wrap returns None
    assert compute_cpu_delta_percent((1000, 500), (1000, 500)) is None
    assert compute_cpu_delta_percent((2000, 500), (1000, 400)) is None

    # Synthetic /proc/stat parsing
    fake_stat = tmp_path / "stat"
    fake_stat.write_text(
        "cpu  100 10 90 700 100 0 0 0 0 0\n"
        "cpu0 50 5 45 350 50 0 0 0 0 0\n"
        "cpu1 50 5 45 350 50 0 0 0 0 0\n"
        "intr 12345\n",
        encoding="utf-8",
    )
    agg, cores = read_proc_stat_counters(fake_stat)
    assert agg == (1000, 800)  # total=1000, idle+iowait=800
    assert cores == [(500, 400), (500, 400)]


def test_cpu_guest_jiffies_not_double_counted_and_nohz_dip(tmp_path: Path) -> None:
    """Linux /proc/stat includes guest in user and guest_nice in nice; must not double-count."""
    stat_t0 = tmp_path / "stat0"
    stat_t1 = tmp_path / "stat1"
    # t0: user=100 (incl guest=40), nice=20 (incl guest_nice=10), sys=30, idle=300, iowait=50
    stat_t0.write_text(
        "cpu  100 20 30 300 50 0 0 0 40 10\n"
        "cpu0 100 20 30 300 50 0 0 0 40 10\n",
        encoding="utf-8",
    )
    # t1 (+100 total jiffies: +40 user/+40 guest, +10 nice/+10 guest_nice, +50 idle => 50.0% busy!)
    stat_t1.write_text(
        "cpu  140 30 30 350 50 0 0 0 80 20\n"
        "cpu0 140 30 30 350 50 0 0 0 80 20\n",
        encoding="utf-8",
    )
    agg0, cores0 = read_proc_stat_counters(stat_t0)
    agg1, cores1 = read_proc_stat_counters(stat_t1)
    assert agg0 == (500, 350)
    assert agg1 == (600, 400)
    assert compute_cpu_delta_percent(agg0, agg1) == pytest.approx(50.0)
    assert compute_cpu_delta_percent(cores0[0], cores1[0]) == pytest.approx(50.0)

    # Linux NO_HZ 1-jiffy iowait dip during 100% busy interval reports 100%, whereas corrupt reset -> None
    assert compute_cpu_delta_percent((1000, 500), (1100, 499)) == pytest.approx(100.0)
    assert compute_cpu_delta_percent((1000, 900), (1050, 10)) is None


def test_memory_calculation_matches_meminfo_semantics() -> None:
    mem = MemoryCollector().collect()
    assert mem.ram_total_bytes > 0
    assert mem.ram_available_bytes > 0
    assert mem.ram_free_bytes >= 0
    assert mem.ram_used_bytes == mem.ram_total_bytes - mem.ram_available_bytes
    expected_pct = (mem.ram_used_bytes / mem.ram_total_bytes) * 100.0
    assert mem.ram_percent == pytest.approx(expected_pct, abs=0.05)
    assert mem.ram_buffers_bytes >= 0
    assert mem.ram_cached_bytes >= 0
    assert 0.0 <= mem.swap_percent <= 100.0


def test_disk_whole_device_filter_and_io_deltas(tmp_path: Path) -> None:
    # Whole physical disks accepted; partitions, LVM/LUKS dm-*, RAID md*, & virtual devices rejected
    assert is_whole_physical_disk("nvme0n1", sys_block=None)
    assert is_whole_physical_disk("sda", sys_block=None)
    assert is_whole_physical_disk("sdaa", sys_block=None)
    assert is_whole_physical_disk("vda", sys_block=None)
    assert is_whole_physical_disk("xvda", sys_block=None)
    assert is_whole_physical_disk("mmcblk0", sys_block=None)
    assert not is_whole_physical_disk("nvme0n1p1", sys_block=None)
    assert not is_whole_physical_disk("nvme0n1p2", sys_block=None)
    assert not is_whole_physical_disk("nvme0c0n1", sys_block=None)
    assert not is_whole_physical_disk("sda1", sys_block=None)
    assert not is_whole_physical_disk("mmcblk0p1", sys_block=None)
    assert not is_whole_physical_disk("mmcblk0boot0", sys_block=None)
    assert not is_whole_physical_disk("mmcblk0rpmb", sys_block=None)
    assert not is_whole_physical_disk("loop0", sys_block=None)
    assert not is_whole_physical_disk("zram0", sys_block=None)
    assert not is_whole_physical_disk("dm-0", sys_block=None)
    assert not is_whole_physical_disk("dm-1", sys_block=None)
    assert not is_whole_physical_disk("md0", sys_block=None)
    assert not is_whole_physical_disk("md127", sys_block=None)
    assert not is_whole_physical_disk("cryptroot", sys_block=None)

    # Synthetic sysfs topology: physical nvme0n1 vs partition vs LUKS/LVM stacked block device with slaves
    sys_block = tmp_path / "sys_block"
    (sys_block / "nvme0n1" / "device").mkdir(parents=True)
    (sys_block / "nvme0n1" / "slaves").mkdir(parents=True)
    (sys_block / "nvme0n1p2").mkdir(parents=True)
    (sys_block / "nvme0n1p2" / "partition").write_text("2\n", encoding="utf-8")
    (sys_block / "dm-0" / "dm").mkdir(parents=True)
    (sys_block / "dm-0" / "slaves" / "nvme0n1p2").mkdir(parents=True)
    (sys_block / "custom_stacked" / "device").mkdir(parents=True)
    (sys_block / "custom_stacked" / "slaves" / "nvme0n1").mkdir(parents=True)

    assert is_whole_physical_disk("nvme0n1", sys_block=sys_block)
    assert not is_whole_physical_disk("nvme0n1p2", sys_block=sys_block)
    assert not is_whole_physical_disk("dm-0", sys_block=sys_block)
    assert not is_whole_physical_disk("custom_stacked", sys_block=sys_block)

    # Exact delta calculation + hot-plugged drive (ignored first tick) + counter reset safety
    prev = {
        "nvme0n1": (1_000_000, 2_000_000, 100, 200, 500),
        "sda": (5_000_000, 5_000_000, 500, 500, 1000),
    }
    curr = {
        "nvme0n1": (3_000_000, 6_000_000, 140, 260, 750),  # +2MB read, +4MB write, +250ms busy in 2s
        "sda": (100, 100, 1, 1, 0),  # counter reset -> safely 0 delta
        "sdb": (99_000_000, 88_000_000, 900, 900, 5000),  # newly plugged -> must NOT spike!
    }
    r_bps, w_bps, r_iops, w_iops, busy = compute_disk_io_deltas(prev, curr, dt=2.0)
    assert r_bps == pytest.approx(1_000_000.0)
    assert w_bps == pytest.approx(2_000_000.0)
    assert r_iops == pytest.approx(20.0)
    assert w_iops == pytest.approx(30.0)
    assert busy == pytest.approx(12.5)


def test_network_deltas_counter_resets_and_virtual_exclusion() -> None:
    # Virtual / tunnel / container interfaces are never treated as physical
    for virt in ("lo", "docker0", "veth9a1b2c", "tailscale0", "br-1234", "wg0", "tun0", "virbr0"):
        assert not is_physical_interface(virt)

    prev = {
        "wlp58s0": (10_000, 20_000),
        "eno1": (50_000, 50_000),
    }
    curr = {
        "wlp58s0": (30_000, 50_000),  # +20KB rx, +30KB tx over 2s
        "eno1": (100, 200),  # counter reset after NIC restart -> 0 delta, not negative!
        "usb0": (9_999_999, 8_888_888),  # newly connected NIC -> must NOT cause lifetime spike!
    }
    down, up, tot_rx, tot_tx = compute_network_deltas(prev, curr, dt=2.0)
    assert down == pytest.approx(10_000.0)
    assert up == pytest.approx(15_000.0)
    assert tot_rx == 30_000 + 100 + 9_999_999
    assert tot_tx == 50_000 + 200 + 8_888_888


def test_proc_stat_and_io_parsers_edge_cases() -> None:
    # Process name containing spaces and nested parentheses
    sample = (
        "12345 (Web Content (1)) S 1000 12345 1000 0 -1 4194304 "
        "100 0 0 0 250 150 0 0 20 -5 4 0 987654 104857600 2048 18446744073709551615"
    )
    parsed = parse_proc_stat(sample)
    assert parsed is not None
    comm, state, ppid, cpu_ticks, nice, threads, start_ticks, rss_pages = parsed
    assert comm == "Web Content (1)"
    assert state == "S"
    assert ppid == 1000
    assert cpu_ticks == 400
    assert nice == -5
    assert threads == 4
    assert start_ticks == 987654
    assert rss_pages == 2048

    io_raw = (
        "rchar: 123456\nwchar: 654321\nsyscr: 10\nsyscw: 20\n"
        "read_bytes: 4096\nwrite_bytes: 8192\ncancelled_write_bytes: 0\n"
    )
    assert parse_proc_io_bytes(io_raw) == 12288
    assert parse_proc_io_bytes("corrupt data") is None


def test_process_pid_reuse_resets_baselines() -> None:
    """If the OS reuses a PID for a new process (different starttime_ticks), old counters must not leak."""
    import os
    import time
    from void_monitor.processes.manager import _StaticProcMeta

    mgr = ProcessManager()
    try:
        my_pid = os.getpid()
        # Inject bogus stale cache entries under our own PID with an outdated starttime_ticks=1
        mgr._meta_cache[my_pid] = _StaticProcMeta(
            starttime_ticks=1,
            uid=0,
            username="stale_user",
            group_name="stale_grp",
            cmdline="stale_cmd",
            exe_path="/stale",
            is_kernel_thread=False,
        )
        mgr._cpu_cache[my_pid] = (1, time.monotonic() - 1.0, 999_999_999)
        mgr._io_cache[my_pid] = (1, time.monotonic() - 1.0, 999_999_999_999)

        procs, _, _ = mgr.collect_sync()
        me = next(p for p in procs if p.pid == my_pid)
        assert me.username != "stale_user"
        assert me.cmdline != "stale_cmd"
        assert me.cpu_percent == 0.0
        assert me.disk_io_bytes_per_sec == 0.0
    finally:
        mgr.close()


def test_gpu_honest_na_no_clock_approximation_and_rc6_wrap(tmp_path: Path) -> None:
    # Build synthetic Intel DRM sysfs WITHOUT rc6_residency_ms but WITH gt_act/gt_max clocks
    card = tmp_path / "card0"
    (card / "device").mkdir(parents=True)
    (card / "power").mkdir(parents=True)
    (card / "gt_act_freq_mhz").write_text("300\n", encoding="utf-8")
    (card / "gt_max_freq_mhz").write_text("1000\n", encoding="utf-8")

    gc_inst = GpuCollector.__new__(GpuCollector)
    gc_inst._history = __import__("collections").deque(maxlen=20)
    gc_inst._backend = "intel_drm"
    gc_inst._vendor = "Intel"
    gc_inst._name = "Intel Test GPU"
    gc_inst._card_dir = card
    gc_inst._nvml = None
    gc_inst._nvml_handle = None
    gc_inst._nvml_last_util_ts = 0
    gc_inst._prev_rc6_ms = None
    gc_inst._prev_rc6_time = None

    # Must NEVER estimate 30% from 300/1000 MHz when rc6_residency_ms is missing!
    m1 = gc_inst.collect()
    assert m1.available is True
    assert m1.utilization_percent is None
    assert m1.temperature_c is None
    assert m1.vram_used_bytes is None
    assert m1.vram_total_bytes is None
    assert m1.freq_current_mhz == 300.0
    assert m1.freq_max_mhz == 1000.0

    # RC6 wraparound (counter resets lower than previous) must return None, NOT 100%
    (card / "power" / "rc6_residency_ms").write_text("500\n", encoding="utf-8")
    gc_inst._prev_rc6_ms = 50_000
    gc_inst._prev_rc6_time = __import__("time").monotonic() - 1.0
    m2 = gc_inst.collect()
    assert m2.utilization_percent is None


@pytest.mark.asyncio
async def test_resize_debounce_cache_bounds_and_no_task_leaks() -> None:
    """Verify rapid multi-size resize stability, bounded caches, and zero asyncio task leaks."""
    app = VoidMonitorApp()
    async with app.run_test(size=(120, 34)) as pilot:
        await app._refresh_metrics_and_processes()
        await app._refresh_services()
        await pilot.pause()

        baseline_tasks = len(asyncio.all_tasks())
        assert baseline_tasks < 60, f"Too many asyncio tasks mounted: {baseline_tasks}"

        # Select a process and scroll
        await pilot.press("down")
        await pilot.pause()
        selected_pid = app._proc_table.selected_process.pid
        app._proc_table._table.scroll_to(y=10, animate=False, force=True)
        await pilot.pause()

        # Rapid resize transitions across all 5 target sizes
        for w, h in [(80, 22), (92, 26), (120, 34), (140, 38), (160, 44), (120, 34)]:
            await pilot.resize_terminal(w, h)
        # Allow 45ms debounce timer to settle
        await asyncio.sleep(0.12)
        await pilot.pause()

        assert app._resizing is False
        assert app._proc_table.selected_process is not None
        assert app._proc_table.selected_process.pid == selected_pid
        assert app._proc_table._table.scroll_y == 10

        # Run 8 refresh cycles and verify no task leak & bounded caches
        for _ in range(8):
            await app._refresh_metrics_and_processes()
            await pilot.pause()

        end_tasks = len(asyncio.all_tasks())
        assert end_tasks <= baseline_tasks + 5, f"Potential task leak: {baseline_tasks} -> {end_tasks}"
        assert len(app._proc_table._row_cache) <= len(app._raw_processes) + 5
        assert len(app.proc_manager._meta_cache) <= len(app._raw_processes) + 5
