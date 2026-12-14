"""Tests for Phase 5: Real Linux process enumeration, tree, sorting, filtering, and OS signals."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import psutil

from void_monitor.models import ProcessEntry
from void_monitor.processes.actions import (
    ProcessActionManager,
    get_action_availability,
    is_protected_process,
)
from void_monitor.processes.manager import ProcessFilter, ProcessManager


def test_process_list_filter_sort_and_tree() -> None:
    mgr = ProcessManager()
    try:
        time.sleep(0.1)
        procs, count, threads = mgr.collect_sync()
        assert count > 10
        assert threads >= count

        # Ensure current python test process is visible
        my_pid = os.getpid()
        assert any(p.pid == my_pid for p in procs)

        # Search for our own PID
        found = mgr.apply_view(procs, ProcessFilter(search=str(my_pid)))
        assert any(p.pid == my_pid for p in found)

        # Sort by PID ascending
        by_pid = mgr.apply_view(procs, ProcessFilter(sort_by="pid", descending=False))
        pids = [p.pid for p in by_pid]
        assert pids == sorted(pids)

        # Sort by RAM descending
        by_ram = mgr.apply_view(procs, ProcessFilter(sort_by="ram", descending=True))
        rss = [p.memory_rss_bytes for p in by_ram]
        assert rss == sorted(rss, reverse=True)

        # Tree mode produces valid prefixes and preserves processes
        tree = mgr.apply_view(procs, ProcessFilter(tree_mode=True))
        assert len(tree) == len(by_pid)
        assert any(p.tree_depth >= 1 and p.tree_prefix for p in tree)
    finally:
        mgr.close()


def test_real_process_actions_lifecycle() -> None:
    actions = ProcessActionManager()
    # Spawn a real dummy child process
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        pid = proc.pid
        ps_proc = psutil.Process(pid)
        assert ps_proc.is_running()

        # 1. Renice (lowering priority to +10 is allowed for non-root owner)
        res_nice = actions.set_nice(pid, 10)
        assert res_nice.ok, res_nice.message
        assert ps_proc.nice() == 10

        # Invalid nice value rejected
        res_bad_nice = actions.set_nice(pid, 99)
        assert not res_bad_nice.ok

        # 2. SIGSTOP (suspend)
        res_stop = actions.suspend(pid)
        assert res_stop.ok, res_stop.message
        time.sleep(0.1)
        assert ps_proc.status() == psutil.STATUS_STOPPED

        # 3. SIGCONT (resume)
        res_cont = actions.resume(pid)
        assert res_cont.ok, res_cont.message
        time.sleep(0.1)
        assert ps_proc.status() != psutil.STATUS_STOPPED

        # 4. SIGTERM (clean terminate)
        res_term = actions.terminate(pid)
        assert res_term.ok, res_term.message
        proc.wait(timeout=5)
        assert proc.returncode is not None

        # 5. Calling action on already exited PID handles NoSuchProcess cleanly
        res_gone = actions.terminate(pid)
        assert not res_gone.ok
        assert "existiert nicht mehr" in res_gone.message or "beendet" in res_gone.message
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_real_sigkill_and_system_protection() -> None:
    actions = ProcessActionManager()

    # Protected: PID 1 & self
    prot_1, _ = is_protected_process(1)
    assert prot_1
    res_pid1 = actions.terminate(1)
    assert not res_pid1.ok

    res_self = actions.kill(os.getpid())
    assert not res_self.ok

    # Real SIGKILL on a child process that ignores SIGTERM
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
        ]
    )
    try:
        time.sleep(0.15)
        res_kill = actions.kill(proc.pid)
        assert res_kill.ok, res_kill.message
        rc = proc.wait(timeout=5)
        assert rc == -9
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_action_availability_rules() -> None:
    # No selection -> all disabled
    none_avail = get_action_availability(None)
    assert all(not ok for ok, _ in none_avail.values())

    def _entry(pid: int = 12345, ppid: int = 100, status: str = "sleeping", is_kthread: bool = False) -> ProcessEntry:
        return ProcessEntry(
            pid=pid,
            ppid=ppid,
            username="testuser",
            group_name="testuser",
            name="worker",
            cpu_percent=1.0,
            memory_percent=0.5,
            memory_rss_bytes=1024 * 1024,
            gpu_percent=None,
            gpu_vram_bytes=None,
            runtime_seconds=10.0,
            status=status,
            nice=0,
            num_threads=1,
            cmdline="/usr/bin/worker --run",
            exe_path="/usr/bin/worker",
            is_kernel_thread=is_kthread,
        )

    # Normal running/sleeping process: suspend enabled, resume disabled
    running = get_action_availability(_entry(status="sleeping"))
    assert running["details"][0]
    assert running["terminate"][0]
    assert running["kill"][0]
    assert running["suspend"][0]
    assert not running["resume"][0]
    assert running["renice"][0]
    assert running["path"][0]
    assert running["tree"][0]

    # Stopped process: suspend disabled, resume enabled
    stopped = get_action_availability(_entry(status="stopped"))
    assert not stopped["suspend"][0]
    assert stopped["resume"][0]

    # PID 1 & self & kernel threads: signal actions disabled
    pid1 = get_action_availability(_entry(pid=1, ppid=0))
    assert not pid1["terminate"][0]
    assert not pid1["kill"][0]
    assert not pid1["suspend"][0]
    assert not pid1["renice"][0]
    assert pid1["details"][0]
    assert pid1["tree"][0]

    self_avail = get_action_availability(_entry(pid=os.getpid()))
    assert not self_avail["terminate"][0]
    assert not self_avail["kill"][0]
    assert not self_avail["suspend"][0]

    kthread = get_action_availability(_entry(pid=99, ppid=2, is_kthread=True))
    assert not kthread["terminate"][0]
    assert not kthread["renice"][0]


def test_permission_errors_never_report_success() -> None:
    actions = ProcessActionManager()
    # Raising priority to negative nice (-10) requires CAP_SYS_NICE / root
    if os.geteuid() != 0:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            res_priv_nice = actions.set_nice(proc.pid, -10)
            assert not res_priv_nice.ok
            assert "Berechtigung" in res_priv_nice.message

            # Sending SIGTERM to a real non-kernel root process must fail with OS PermissionError
            root_pid = None
            for p in psutil.process_iter(["pid", "ppid", "username"]):
                if p.info["pid"] > 2 and p.info["ppid"] != 2 and p.info["username"] == "root":
                    root_pid = p.info["pid"]
                    break
            assert root_pid is not None
            res_perm = actions.terminate(root_pid, force_protected=True)
            assert not res_perm.ok
            assert "Berechtigung" in res_perm.message or "Root" in res_perm.message
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)


def test_process_disk_io_and_family_tree() -> None:
    mgr = ProcessManager()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        time.sleep(0.15)
        procs, _, _ = mgr.collect_sync()
        my_pid = os.getpid()

        # Own process should have real (non-None) Disk I/O metric >= 0.0
        mine = next(p for p in procs if p.pid == my_pid)
        assert mine.disk_io_bytes_per_sec is not None
        assert mine.disk_io_bytes_per_sec >= 0.0

        # Sorting by disk_io works cleanly
        by_io = mgr.apply_view(procs, ProcessFilter(sort_by="disk_io", descending=True))
        assert len(by_io) > 0

        # Family tree of current process contains target and its spawned child
        family = ProcessManager.build_process_family(procs, my_pid)
        family_pids = [entry.pid for entry, _, _ in family]
        assert my_pid in family_pids
        assert child.pid in family_pids
        target_rows = [entry.pid for entry, _, is_target in family if is_target]
        assert target_rows == [my_pid]
    finally:
        mgr.close()
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)
