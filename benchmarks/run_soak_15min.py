#!/usr/bin/env python3
"""15-minute (900s) real-time memory, cache-bound, and asyncio task-leak soak test for VOID."""

from __future__ import annotations

import argparse
import asyncio
import csv
import gc
import json
import os
import sys
import time
import tracemalloc
from pathlib import Path

import psutil

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from void_monitor.ui.app import VoidMonitorApp


async def run_soak(duration_sec: int = 900, sample_interval_sec: int = 15) -> dict:
    tracemalloc.start()
    me = psutil.Process(os.getpid())
    me.cpu_percent(interval=None)

    samples: list[dict] = []
    sizes = [(120, 34), (160, 44), (92, 26), (80, 22), (140, 38)]
    size_idx = 0

    app = VoidMonitorApp()
    t_start = time.monotonic()

    async with app.run_test(size=(120, 34)) as pilot:
        await asyncio.sleep(1.5)
        await pilot.pause()

        step = 0
        while True:
            elapsed = time.monotonic() - t_start
            gc.collect()
            rss_mb = me.memory_info().rss / (1024 * 1024)
            py_cur, py_peak = tracemalloc.get_traced_memory()
            cpu_pct = me.cpu_percent(interval=None)
            n_tasks = len(asyncio.all_tasks())
            row = {
                "elapsed_s": round(elapsed, 1),
                "rss_mb": round(rss_mb, 2),
                "py_heap_mb": round(py_cur / (1024 * 1024), 2),
                "py_heap_peak_mb": round(py_peak / (1024 * 1024), 2),
                "cpu_percent": round(cpu_pct, 2),
                "asyncio_tasks": n_tasks,
                "meta_cache_len": len(app.proc_manager._meta_cache),
                "row_cache_len": len(app._proc_table._row_cache),
                "cpu_hist_len": len(app.telemetry.cpu._history),
                "net_hist_len": len(app.telemetry.network._history),
                "disk_hist_len": len(app.telemetry.disk._history),
            }
            samples.append(row)
            print(
                f"[soak t={row['elapsed_s']:6.1f}s] RSS={row['rss_mb']:5.2f}MB  "
                f"Heap={row['py_heap_mb']:5.2f}MB  CPU={row['cpu_percent']:5.1f}%  "
                f"Tasks={row['asyncio_tasks']:2d}  RowCache={row['row_cache_len']}",
                flush=True,
            )

            if elapsed >= duration_sec:
                break

            # Periodically exercise realistic resize & navigation every 60s
            if step > 0 and step % 4 == 0:
                size_idx = (size_idx + 1) % len(sizes)
                w, h = sizes[size_idx]
                await pilot.resize_terminal(w, h)
                await pilot.press("down")

            remaining = duration_sec - (time.monotonic() - t_start)
            await asyncio.sleep(min(sample_interval_sec, max(0.5, remaining)))
            step += 1

    tracemalloc.stop()

    rss_vals = [s["rss_mb"] for s in samples]
    heap_vals = [s["py_heap_mb"] for s in samples]
    cpu_vals = [s["cpu_percent"] for s in samples[1:]] or [samples[0]["cpu_percent"]]
    task_vals = [s["asyncio_tasks"] for s in samples]

    summary = {
        "duration_requested_s": duration_sec,
        "duration_actual_s": samples[-1]["elapsed_s"],
        "sample_count": len(samples),
        "rss_start_mb": rss_vals[0],
        "rss_min_mb": min(rss_vals),
        "rss_max_mb": max(rss_vals),
        "rss_end_mb": rss_vals[-1],
        "rss_delta_mb": round(rss_vals[-1] - rss_vals[0], 2),
        "py_heap_start_mb": heap_vals[0],
        "py_heap_end_mb": heap_vals[-1],
        "py_heap_delta_mb": round(heap_vals[-1] - heap_vals[0], 2),
        "cpu_avg_percent": round(sum(cpu_vals) / len(cpu_vals), 2),
        "cpu_peak_percent": round(max(cpu_vals), 2),
        "tasks_start": task_vals[0],
        "tasks_peak": max(task_vals),
        "tasks_end": task_vals[-1],
        "samples": samples,
    }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="VOID 15-minute endurance soak test")
    parser.add_argument("--duration", type=int, default=900, help="Duration in seconds (default: 900)")
    parser.add_argument("--interval", type=int, default=15, help="Sample interval in seconds (default: 15)")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "benchmarks" / "soak_15min")
    args = parser.parse_args()

    res = asyncio.run(run_soak(duration_sec=args.duration, sample_interval_sec=args.interval))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(res, indent=2), encoding="utf-8")

    csv_path = args.out.with_suffix(".csv")
    fields = list(res["samples"][0].keys())
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(res["samples"])

    print(
        f"\n=== SOAK COMPLETE ({res['duration_actual_s']}s) ===\n"
        f"  RSS:     {res['rss_start_mb']}MB -> {res['rss_end_mb']}MB (delta {res['rss_delta_mb']:+.2f}MB, max {res['rss_max_mb']}MB)\n"
        f"  PyHeap:  {res['py_heap_start_mb']}MB -> {res['py_heap_end_mb']}MB (delta {res['py_heap_delta_mb']:+.2f}MB)\n"
        f"  CPU:     avg={res['cpu_avg_percent']}%  peak={res['cpu_peak_percent']}%\n"
        f"  Tasks:   start={res['tasks_start']}  peak={res['tasks_peak']}  end={res['tasks_end']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
