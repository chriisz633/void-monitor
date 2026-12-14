#!/usr/bin/env python3
"""Real 15-minute (900s) PTY endurance soak test for VOID System Monitor.

Runs the real fullscreen TUI (`void_monitor.cli.main`) attached to a Linux pseudo-terminal (PTY)
while continuously exercising:
  - 1s live telemetry & /proc process list updates + 5s systemd service refreshes
  - repeated terminal resizes (TIOCSWINSZ + SIGWINCH across 80x22 .. 160x44)
  - scrolling & row navigation (Down, Up, PgDn, PgUp)
  - view & modal dialog switching (F6 tree/list, F1 Help, F7 Sort, F8 Filter, F9 Services, F3 Search)
  - controlled short-lived & active child test processes (PID creation, CPU/IO deltas, cache eviction)

Monitors and records to JSON + CSV:
  - RSS (MB), Python heap current & peak (MB via 1-frame tracemalloc inside PTY child)
  - Asyncio task count, open file descriptors (FDs), OS thread count
  - Process CPU%, key reaction latency (ms), resize settle latency (ms)
  - Internal cache sizes (meta_cache, row_cache) and unhandled exceptions/errors
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import fcntl
import gc
import json
import os
import pty
import select
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import termios
import time
import traceback
import tracemalloc
from pathlib import Path
from typing import Any, Optional

import psutil

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Child PTY runner: executes the real VOID CLI inside a real TTY while
# exporting lightweight internal heap, asyncio task, cache, & exception telemetry.
# ---------------------------------------------------------------------------
def _run_pty_child(diag_path: Path) -> int:
    src_dir = str(REPO_ROOT / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)

    tracemalloc.start(1)
    exceptions: list[str] = []

    orig_excepthook = sys.excepthook

    def _excepthook(exc_type, exc_val, exc_tb) -> None:
        msg = "".join(traceback.format_exception_only(exc_type, exc_val)).strip()
        exceptions.append(f"unhandled:{msg}")
        orig_excepthook(exc_type, exc_val, exc_tb)

    sys.excepthook = _excepthook

    from void_monitor import cli
    from void_monitor.ui.app import VoidMonitorApp

    app_ref: dict[str, VoidMonitorApp] = {}
    orig_on_mount = VoidMonitorApp.on_mount

    def _write_diag() -> None:
        app = app_ref.get("app")
        gc.collect(0)
        cur_b, peak_b = tracemalloc.get_traced_memory()
        try:
            n_tasks = len(asyncio.all_tasks())
        except RuntimeError:
            n_tasks = 0
        payload = {
            "ts": time.monotonic(),
            "py_heap_mb": round(cur_b / 1048576.0, 3),
            "py_heap_peak_mb": round(peak_b / 1048576.0, 3),
            "asyncio_tasks": n_tasks,
            "meta_cache_len": len(app.proc_manager._meta_cache) if app is not None else 0,
            "row_cache_len": len(app._proc_table._row_cache) if app is not None else 0,
            "cpu_hist_len": len(app.telemetry.cpu._history) if app is not None else 0,
            "exception_count": len(exceptions),
            "exceptions": exceptions[-10:],
        }
        tmp = diag_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, diag_path)
        except OSError:
            pass

    async def _instrumented_on_mount(self: VoidMonitorApp) -> None:
        app_ref["app"] = self
        loop = asyncio.get_running_loop()
        orig_handler = loop.get_exception_handler()

        def _loop_exc_handler(lp: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
            exc = context.get("exception")
            msg = repr(exc) if exc is not None else str(context.get("message", "loop_error"))
            exceptions.append(msg)
            if orig_handler is not None:
                orig_handler(lp, context)
            else:
                lp.default_exception_handler(context)

        loop.set_exception_handler(_loop_exc_handler)
        try:
            loop.add_signal_handler(signal.SIGUSR1, _write_diag)
        except (NotImplementedError, RuntimeError):
            pass
        await orig_on_mount(self)
        _write_diag()
        self.set_interval(15.0, _write_diag)

    VoidMonitorApp.on_mount = _instrumented_on_mount  # type: ignore[method-assign]
    try:
        return cli.main([])
    except BaseException as exc:
        if not isinstance(exc, (KeyboardInterrupt, SystemExit)):
            exceptions.append(f"fatal:{exc!r}")
            raise
        return 0
    finally:
        _write_diag()
        tracemalloc.stop()


# ---------------------------------------------------------------------------
# Parent PTY controller & workload driver
# ---------------------------------------------------------------------------
def _set_winsize(fd: int, cols: int, rows: int, pid: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    os.kill(pid, signal.SIGWINCH)


def _drain(
    fd: int,
    until: float,
    quiet: Optional[float] = None,
    stop_on_first_byte: bool = False,
) -> tuple[int, Optional[float], float, set[bytes]]:
    """Read PTY master fd until deadline or quiet gap.

    Returns (total_bytes, first_byte_ts, last_byte_ts, seen_markers).
    """
    total = 0
    first_ts: Optional[float] = None
    last_ts = time.monotonic()
    window = bytearray()
    markers = (b"\x1b[?1049h", b"\x1b[?1049l", b"\x1b[?25h")
    seen: set[bytes] = set()

    while time.monotonic() < until:
        wait = min(0.01, max(0.001, until - time.monotonic()))
        r, _, _ = select.select([fd], [], [], wait)
        if r:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            now = time.monotonic()
            if first_ts is None:
                first_ts = now
            last_ts = now
            total += len(chunk)
            window.extend(chunk)
            for m in markers:
                if m not in seen and m in window:
                    seen.add(m)
            if len(window) > 4096:
                del window[:-64]
            if stop_on_first_byte:
                break
        elif quiet is not None and total > 0 and (time.monotonic() - last_ts) >= quiet:
            break
    return total, first_ts, last_ts, seen


def _read_diag(diag_path: Path) -> dict[str, Any]:
    try:
        return json.loads(diag_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _spawn_test_workers(py_exe: str) -> list[subprocess.Popen]:
    """Spawn 3 controlled test processes (2 sleeping + 1 light CPU/IO worker)."""
    workers: list[subprocess.Popen] = []
    # 2 light sleepers
    for _ in range(2):
        workers.append(
            subprocess.Popen(
                [py_exe, "-c", "import time; time.sleep(120)"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
    # 1 active burst worker (~2-3% CPU + periodic tiny temp-file read)
    workers.append(
        subprocess.Popen(
            [
                py_exe,
                "-c",
                (
                    "import os, time\n"
                    "t_end = time.monotonic() + 120\n"
                    "while time.monotonic() < t_end:\n"
                    "    x = 0\n"
                    "    for i in range(15000): x = (x + i) & 0xFFFF\n"
                    "    open('/proc/self/stat', 'rb').read()\n"
                    "    time.sleep(0.05)\n"
                ),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    )
    return workers


def _reap_workers(workers: list[subprocess.Popen]) -> None:
    for p in workers:
        if p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass
    for p in workers:
        try:
            p.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                p.kill()
                p.wait(timeout=1.0)
            except OSError:
                pass


def _stats(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"min": 0.0, "median": 0.0, "p95": 0.0, "max": 0.0, "avg": 0.0}
    s = sorted(vals)
    p95_i = min(len(s) - 1, int(round(0.95 * (len(s) - 1))))
    return {
        "min": round(s[0], 2),
        "median": round(statistics.median(s), 2),
        "p95": round(s[p95_i], 2),
        "max": round(s[-1], 2),
        "avg": round(statistics.mean(s), 2),
    }


def _linear_slope_per_min(xs_sec: list[float], ys: list[float]) -> float:
    if len(xs_sec) < 2:
        return 0.0
    n = len(xs_sec)
    mx = sum(xs_sec) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs_sec)
    if denom <= 1e-9:
        return 0.0
    slope_per_s = sum((x - mx) * (y - my) for x, y in zip(xs_sec, ys)) / denom
    return round(slope_per_s * 60.0, 4)


def run_pty_soak(duration_s: int, interval_s: int, out_prefix: Path) -> int:
    py_exe = str(REPO_ROOT / ".venv" / "bin" / "python")
    if not os.path.exists(py_exe):
        py_exe = sys.executable

    sizes = [(80, 22), (160, 44), (92, 26), (140, 38), (120, 34), (130, 36)]
    # Every step moves cursor to a distinct row so a real highlight repaint always occurs
    nav_keys = [
        b"\x1b[B",  # Down
        b"\x1b[B",  # Down
        b"\x1b[6~",  # PgDn
        b"\x1b[A",  # Up
        b"\x1b[5~",  # PgUp
        b"\x1b[B",  # Down
    ]

    workers: list[subprocess.Popen] = []
    master_fd: Optional[int] = None
    proc: Optional[subprocess.Popen] = None

    with tempfile.TemporaryDirectory(prefix="void_pty_soak_") as tmp_dir:
        diag_path = Path(tmp_dir) / "diag.json"
        master_fd, slave_fd = pty.openpty()
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 130, 0, 0))

        env = os.environ.copy()
        env.update(
            TERM="xterm-256color",
            PYTHONPATH=str(REPO_ROOT / "src"),
        )

        proc = subprocess.Popen(
            [py_exe, str(Path(__file__).resolve()), "--child-runner", str(diag_path)],
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            env=env,
            close_fds=True,
        )
        os.close(slave_fd)

        try:
            ps = psutil.Process(proc.pid)
            # Allow 3.5s startup & verify Alternate Screen Buffer entry
            _, _, _, startup_seen = _drain(master_fd, time.monotonic() + 3.5)
            entered_alt_screen = b"\x1b[?1049h" in startup_seen
            if proc.poll() is not None:
                raise RuntimeError(f"VOID exited prematurely during startup (rc={proc.returncode})")

            ps.cpu_percent(None)
            t0 = time.monotonic()
            rows: list[dict[str, Any]] = []
            step = 0
            dialog_cycle = 0
            resize_cycle = 0
            tree_toggled_on = False

            while True:
                now = time.monotonic()
                elapsed = now - t0

                # Rotate controlled test child processes every 2 ticks (~30s)
                if step % 2 == 0:
                    _reap_workers(workers)
                    workers = _spawn_test_workers(py_exe)

                # Measure navigation key reaction latency on real PTY
                _drain(master_fd, time.monotonic() + 0.25, quiet=0.08)
                nav_key = nav_keys[step % len(nav_keys)]
                t_key = time.monotonic()
                os.write(master_fd, nav_key)
                n_key, first_b, _, _ = _drain(
                    master_fd, t_key + 1.5, stop_on_first_byte=True
                )
                _drain(master_fd, time.monotonic() + 0.12, quiet=0.05)
                key_lat_ms = round((first_b - t_key) * 1000.0, 2) if (n_key > 0 and first_b) else None

                # Exercise view & modal dialogs every 2nd tick (~30s)
                if step > 0 and step % 2 == 0:
                    mode = dialog_cycle % 6
                    dialog_cycle += 1
                    if mode == 0:
                        # F6 toggle Tree <-> List view
                        os.write(master_fd, b"\x1b[17~")
                        tree_toggled_on = not tree_toggled_on
                        _drain(master_fd, time.monotonic() + 0.25, quiet=0.08)
                    elif mode == 1:
                        # F1 Help modal -> Esc
                        os.write(master_fd, b"\x1bOP")
                        _drain(master_fd, time.monotonic() + 0.30, quiet=0.10)
                        os.write(master_fd, b"\x1b")
                        _drain(master_fd, time.monotonic() + 0.25, quiet=0.12)
                    elif mode == 2:
                        # F7 Sort modal -> Esc
                        os.write(master_fd, b"\x1b[18~")
                        _drain(master_fd, time.monotonic() + 0.30, quiet=0.10)
                        os.write(master_fd, b"\x1b")
                        _drain(master_fd, time.monotonic() + 0.25, quiet=0.12)
                    elif mode == 3:
                        # F8 Filter modal -> Esc
                        os.write(master_fd, b"\x1b[19~")
                        _drain(master_fd, time.monotonic() + 0.30, quiet=0.10)
                        os.write(master_fd, b"\x1b")
                        _drain(master_fd, time.monotonic() + 0.25, quiet=0.12)
                    elif mode == 4:
                        # F9 Systemd Services modal -> Esc
                        os.write(master_fd, b"\x1b[20~")
                        _drain(master_fd, time.monotonic() + 0.35, quiet=0.12)
                        os.write(master_fd, b"\x1b")
                        _drain(master_fd, time.monotonic() + 0.25, quiet=0.12)
                    elif mode == 5:
                        # F3 Search -> filter 'python' -> Esc close -> Esc reset filter
                        os.write(master_fd, b"\x1bOR")
                        _drain(master_fd, time.monotonic() + 0.20, quiet=0.08)
                        os.write(master_fd, b"python")
                        _drain(master_fd, time.monotonic() + 0.30, quiet=0.10)
                        os.write(master_fd, b"\x1b")
                        _drain(master_fd, time.monotonic() + 0.22, quiet=0.12)
                        os.write(master_fd, b"\x1b")
                        _drain(master_fd, time.monotonic() + 0.22, quiet=0.12)

                # Exercise terminal resize every 3rd tick (~45s) and measure settle latency
                resize_ms: Optional[float] = None
                if step > 0 and step % 3 == 0:
                    cols, rws = sizes[resize_cycle % len(sizes)]
                    resize_cycle += 1
                    _drain(master_fd, time.monotonic() + 0.25, quiet=0.10)
                    t_rsz = time.monotonic()
                    _set_winsize(master_fd, cols, rws, proc.pid)
                    n_rsz, _, last_rsz, _ = _drain(master_fd, t_rsz + 3.0, quiet=0.18)
                    if n_rsz > 0:
                        resize_ms = round((last_rsz - t_rsz) * 1000.0, 2)

                # Request fresh internal child diagnostic snapshot & read OS metrics
                try:
                    os.kill(proc.pid, signal.SIGUSR1)
                except OSError:
                    pass
                _drain(master_fd, time.monotonic() + 0.06)
                diag = _read_diag(diag_path)
                with ps.oneshot():
                    rss_mb = round(ps.memory_info().rss / 1048576.0, 2)
                    threads = ps.num_threads()
                    fds = ps.num_fds()
                    cpu_pct = round(ps.cpu_percent(None), 2)

                alive_workers = sum(1 for w in workers if w.poll() is None)
                sample = {
                    "elapsed_s": round(time.monotonic() - t0, 1),
                    "rss_mb": rss_mb,
                    "py_heap_mb": round(float(diag.get("py_heap_mb", 0.0)), 2),
                    "py_heap_peak_mb": round(float(diag.get("py_heap_peak_mb", 0.0)), 2),
                    "asyncio_tasks": int(diag.get("asyncio_tasks", 0)),
                    "fds": fds,
                    "threads": threads,
                    "cpu_pct": cpu_pct,
                    "key_latency_ms": key_lat_ms if key_lat_ms is not None else -1.0,
                    "resize_settle_ms": resize_ms if resize_ms is not None else -1.0,
                    "meta_cache_len": int(diag.get("meta_cache_len", 0)),
                    "row_cache_len": int(diag.get("row_cache_len", 0)),
                    "controlled_test_procs": alive_workers,
                    "exception_count": int(diag.get("exception_count", 0)),
                }
                rows.append(sample)
                rsz_str = f"{resize_ms:6.1f}ms" if resize_ms is not None else "    -   "
                kl_str = f"{key_lat_ms:5.1f}ms" if key_lat_ms is not None else "   -   "
                print(
                    f"[pty-soak t={sample['elapsed_s']:6.1f}s] "
                    f"RSS={rss_mb:5.2f}MB Heap={sample['py_heap_mb']:5.2f}MB "
                    f"Tasks={sample['asyncio_tasks']:2d} FDs={fds:2d} Thr={threads:2d} "
                    f"CPU={cpu_pct:5.1f}% Key={kl_str} Rsz={rsz_str} Exc={sample['exception_count']}",
                    flush=True,
                )

                if sample["elapsed_s"] >= duration_s or proc.poll() is not None:
                    break

                step += 1
                next_tick = t0 + (step * interval_s)
                rem = max(0.2, next_tick - time.monotonic())
                _drain(master_fd, time.monotonic() + rem)

            # Return to list view if tree mode was left on, then test clean SIGTERM shutdown
            if tree_toggled_on and proc.poll() is None:
                os.write(master_fd, b"\x1b[17~")
                _drain(master_fd, time.monotonic() + 0.20, quiet=0.08)

            app_alive_at_end = proc.poll() is None
            t_term = time.monotonic()
            shutdown_seen: set[bytes] = set()
            if app_alive_at_end:
                proc.send_signal(signal.SIGTERM)
                while proc.poll() is None and (time.monotonic() - t_term) < 8.0:
                    _, _, _, seen_b = _drain(master_fd, time.monotonic() + 0.05)
                    shutdown_seen.update(seen_b)
            # Drain any remaining buffered bytes after child exit
            _, _, _, final_seen = _drain(master_fd, time.monotonic() + 0.05)
            shutdown_seen.update(final_seen)
            sigterm_ms = round((time.monotonic() - t_term) * 1000.0, 2)
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
            rc = proc.returncode
            final_diag = _read_diag(diag_path)

        finally:
            _reap_workers(workers)
            if master_fd is not None:
                try:
                    os.close(master_fd)
                except OSError:
                    pass
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

    rss_vals = [r["rss_mb"] for r in rows]
    heap_vals = [r["py_heap_mb"] for r in rows if r["py_heap_mb"] > 0]
    task_vals = [r["asyncio_tasks"] for r in rows if r["asyncio_tasks"] > 0]
    fd_vals = [r["fds"] for r in rows]
    thr_vals = [r["threads"] for r in rows]
    cpu_vals = [r["cpu_pct"] for r in rows[1:]] or [rows[0]["cpu_pct"]]
    key_lats = [r["key_latency_ms"] for r in rows if r["key_latency_ms"] >= 0]
    rsz_lats = [r["resize_settle_ms"] for r in rows if r["resize_settle_ms"] >= 0]

    half = max(1, len(rows) // 2)
    xs_2nd = [r["elapsed_s"] for r in rows[half:]]
    rss_2nd = [r["rss_mb"] for r in rows[half:]]
    heap_2nd = [r["py_heap_mb"] for r in rows[half:]]

    summary = {
        "mode": "real_pty_soak",
        "tracemalloc_frames": 1,
        "duration_requested_s": duration_s,
        "duration_actual_s": rows[-1]["elapsed_s"],
        "sample_count": len(rows),
        "app_alive_at_end": app_alive_at_end,
        "exit_code_after_sigterm": rc,
        "sigterm_exit_ms": sigterm_ms,
        "entered_alt_screen": entered_alt_screen,
        "restored_alt_screen": (b"\x1b[?1049l" in shutdown_seen),
        "restored_cursor": (b"\x1b[?25h" in shutdown_seen),
        "rss_mb": {
            "start": rss_vals[0],
            "warmup_mid": rss_vals[half],
            "end": rss_vals[-1],
            "min": min(rss_vals),
            "max": max(rss_vals),
            "total_delta": round(rss_vals[-1] - rss_vals[0], 2),
            "second_half_delta": round(rss_2nd[-1] - rss_2nd[0], 2),
            "second_half_slope_mb_per_min": _linear_slope_per_min(xs_2nd, rss_2nd),
        },
        "py_heap_mb": {
            "start": heap_vals[0] if heap_vals else 0.0,
            "warmup_mid": heap_2nd[0] if heap_2nd else 0.0,
            "end": heap_vals[-1] if heap_vals else 0.0,
            "peak": max((r["py_heap_peak_mb"] for r in rows), default=0.0),
            "second_half_delta": round(heap_2nd[-1] - heap_2nd[0], 2) if heap_2nd else 0.0,
            "second_half_slope_mb_per_min": _linear_slope_per_min(xs_2nd, heap_2nd),
        },
        "asyncio_tasks": {
            "start": task_vals[0] if task_vals else 0,
            "min": min(task_vals) if task_vals else 0,
            "max": max(task_vals) if task_vals else 0,
            "end": task_vals[-1] if task_vals else 0,
        },
        "open_fds": {
            "start": fd_vals[0],
            "min": min(fd_vals),
            "max": max(fd_vals),
            "end": fd_vals[-1],
        },
        "threads": {
            "start": thr_vals[0],
            "min": min(thr_vals),
            "max": max(thr_vals),
            "end": thr_vals[-1],
        },
        "cpu_percent": _stats(cpu_vals),
        "key_latency_ms": _stats(key_lats),
        "resize_settle_ms": _stats(rsz_lats),
        "total_exceptions": int(
            final_diag.get("exception_count", rows[-1]["exception_count"])
        ),
        "exceptions": final_diag.get("exceptions", []),
        "samples": rows,
    }

    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    out_prefix.with_suffix(".json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    with out_prefix.with_suffix(".csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"\n=== REAL PTY SOAK COMPLETE ({summary['duration_actual_s']}s, {summary['sample_count']} samples) ===\n"
        f"  Exit / Restore: rc={rc} ({sigterm_ms}ms) alt_enter={entered_alt_screen} alt_exit={summary['restored_alt_screen']} cursor={summary['restored_cursor']}\n"
        f"  RSS (MB):       start={summary['rss_mb']['start']} -> mid={summary['rss_mb']['warmup_mid']} -> end={summary['rss_mb']['end']} "
        f"(2nd-half slope={summary['rss_mb']['second_half_slope_mb_per_min']:+.4f} MB/min)\n"
        f"  PyHeap (MB):    start={summary['py_heap_mb']['start']} -> mid={summary['py_heap_mb']['warmup_mid']} -> end={summary['py_heap_mb']['end']} "
        f"(peak={summary['py_heap_mb']['peak']} MB, 2nd-half slope={summary['py_heap_mb']['second_half_slope_mb_per_min']:+.4f} MB/min)\n"
        f"  Tasks / FDs:    tasks={summary['asyncio_tasks']} | fds={summary['open_fds']} | threads={summary['threads']}\n"
        f"  CPU (%):        {summary['cpu_percent']}\n"
        f"  Key Lat (ms):   {summary['key_latency_ms']}\n"
        f"  Resize (ms):    {summary['resize_settle_ms']}\n"
        f"  Exceptions:     {summary['total_exceptions']}",
        flush=True,
    )
    return 0 if (rc == 0 and summary["total_exceptions"] == 0) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Real PTY 15-minute endurance soak test for VOID")
    ap.add_argument("--child-runner", type=Path, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--duration", type=int, default=900, help="Soak duration in seconds (default: 900)")
    ap.add_argument("--interval", type=int, default=15, help="Sample interval in seconds (default: 15)")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "benchmarks" / "pty_soak_15min")
    args = ap.parse_args()

    if args.child_runner is not None:
        return _run_pty_child(args.child_runner)
    return run_pty_soak(duration_s=args.duration, interval_s=args.interval, out_prefix=args.out)


if __name__ == "__main__":
    raise SystemExit(main())
