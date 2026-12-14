#!/usr/bin/env python3
"""Real-terminal benchmark: runs the actual app in a PTY and measures CPU, RSS and resize settle time.

Usage: run_pty_bench.py --src <path-to-src> --label NAME --out FILE.json
Measures what a user experiences (real Textual driver + real ANSI output), unlike the headless pilot.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import pty
import select
import signal
import statistics
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

import psutil


def set_winsize(fd: int, cols: int, rows: int, pid: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    os.kill(pid, signal.SIGWINCH)


def drain(fd: int, until: float, quiet: float | None = None) -> tuple[int, float]:
    """Read PTY output. Returns (bytes, time_of_last_byte).

    If quiet is set, stop after that idle gap -- but only once at least one byte has arrived,
    so a slow first response is not mistaken for 'already settled'.
    """
    total, last = 0, time.monotonic()
    while time.monotonic() < until:
        r, _, _ = select.select([fd], [], [], 0.01)
        if r:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            total += len(chunk)
            last = time.monotonic()
        elif quiet is not None and total > 0 and time.monotonic() - last >= quiet:
            break
    return total, last


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=int, default=20)
    a = ap.parse_args()

    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 36, 130, 0, 0))
    env = os.environ.copy()
    env.update(TERM="xterm-256color", PYTHONPATH=str(Path(a.src).resolve()))
    py = str(Path(__file__).resolve().parents[1] / ".venv" / "bin" / "python")
    proc = subprocess.Popen([py, "-m", "void_monitor"], stdin=slave, stdout=slave, stderr=slave,
                            env=env, close_fds=True)
    os.close(slave)
    ps = psutil.Process(proc.pid)
    drain(master, time.monotonic() + 3.0)  # startup settle
    ps.cpu_percent(None)

    cpu, rss, out_bytes = [], [], 0
    for _ in range(a.seconds):
        t_end = time.monotonic() + 1.0
        n, _ = drain(master, t_end)
        out_bytes += n
        cpu.append(ps.cpu_percent(None))
        rss.append(ps.memory_info().rss / 1048576)
        while time.monotonic() < t_end:
            time.sleep(0.005)

    # Resize reaction: time from SIGWINCH until the screen stops changing (quiet gap 120 ms)
    sizes = [(80, 22), (160, 44), (92, 26), (140, 38), (120, 34), (80, 22), (160, 44)]
    settle_ms, resize_bytes = [], []
    for cols, rows in sizes:
        drain(master, time.monotonic() + 0.4, quiet=0.15)
        t0 = time.monotonic()
        set_winsize(master, cols, rows, proc.pid)
        n, last = drain(master, t0 + 3.0, quiet=0.12)
        settle_ms.append((last - t0) * 1000)
        resize_bytes.append(n)

    # Drag-resize storm: 24 SIGWINCH steps 20 ms apart
    ps.cpu_percent(None)
    t0 = time.monotonic()
    for i in range(24):
        set_winsize(master, 80 + int(i * 80 / 23), 22 + int(i * 22 / 23), proc.pid)
        drain(master, time.monotonic() + 0.02)
    n, last = drain(master, time.monotonic() + 4.0, quiet=0.15)
    storm_settle_ms = (last - t0) * 1000
    storm_cpu_s = sum(ps.cpu_times()[:2])

    t_term = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    drain(master, time.monotonic() + 0.01)
    rc = None
    while time.monotonic() - t_term < 8.0:
        drain(master, time.monotonic() + 0.05)   # keep PTY drained so the app never blocks on write
        if proc.poll() is not None:
            rc = proc.returncode; break
    term_ms = (time.monotonic() - t_term) * 1000
    if rc is None:
        proc.kill(); rc = -999
    os.close(master)

    def st(v):
        s = sorted(v)
        return {"median": round(statistics.median(s), 2), "p95": round(s[min(len(s) - 1, int(round(.95 * (len(s) - 1))))], 2),
                "max": round(s[-1], 2)}

    res = {"label": a.label, "src": a.src, "exit_code": rc, "sigterm_exit_ms": round(term_ms), "idle_cpu_percent_1s_refresh": {**st(cpu), "avg": round(statistics.mean(cpu), 2)},
           "rss_mb": {"start": round(rss[0], 1), "end": round(rss[-1], 1), "max": round(max(rss), 1)},
           "ansi_bytes_per_second": round(out_bytes / a.seconds),
           "resize_settle_ms": st(settle_ms), "resize_settle_each_ms": [round(x) for x in settle_ms],
           "resize_ansi_bytes_each": resize_bytes, "storm_24_steps_settle_ms": round(storm_settle_ms)}
    Path(a.out).write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
