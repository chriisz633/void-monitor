#!/usr/bin/env python3
"""Reproducible performance, resize, input-latency, and scale benchmark for VOID System Monitor."""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import csv
import io
import json
import os
import pstats
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from void_monitor.config import GeneralConfig, VoidConfig
from void_monitor.ui.app import VoidMonitorApp


def _stats(samples_ms: list[float]) -> dict[str, float]:
    if not samples_ms:
        return {"count": 0, "median_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0, "mean_ms": 0.0}
    ordered = sorted(samples_ms)
    p95_idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return {
        "count": len(ordered),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[p95_idx], 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.mean(ordered), 3),
    }


async def run_suite(label: str, extra_procs: int = 40) -> dict[str, Any]:
    me = psutil.Process(os.getpid())
    me.cpu_percent(interval=None)

    telemetry_ms: list[float] = []
    proc_collect_ms: list[float] = []
    ui_render_ms: list[float] = []
    full_refresh_ms: list[float] = []
    resize_step_ms: list[float] = []
    resize_storm_ms: list[float] = []
    input_latency_ms: list[float] = []
    cpu_samples: list[float] = []
    ram_samples_mb: list[float] = []
    task_counts: list[int] = []

    # Controlled refresh interval for clean micro-benchmarks without timer contention
    cfg = VoidConfig(general=GeneralConfig(refresh_interval=120.0, service_refresh_interval=300.0))
    app = VoidMonitorApp(config=cfg)

    async with app.run_test(size=(120, 34)) as pilot:
        await asyncio.sleep(0.35)
        await pilot.pause()

        ram_samples_mb.append(me.memory_info().rss / (1024 * 1024))
        task_counts.append(len(asyncio.all_tasks()))

        # 1. Telemetry + Process Collection + UI Refresh (20 uninstrumented cycles)
        print("[bench] Stage 1: telemetry + process + UI refresh (20 cycles)...", flush=True)
        for _ in range(20):
            t0 = time.perf_counter()
            snap = await app.telemetry.collect()
            t1 = time.perf_counter()
            procs, total_count, thread_count = await app.proc_manager.collect(
                per_process_gpu=snap.gpu.per_process_gpu,
                per_process_vram=snap.gpu.per_process_vram,
            )
            t2 = time.perf_counter()

            snap.process_count = total_count
            snap.running_process_count = sum(
                1 for p in procs if p.status == "running" or p.cpu_percent > 0.1
            )
            snap.thread_count = thread_count
            app._last_snapshot = snap
            app._raw_processes = procs
            app._total_proc_count = total_count

            with app.batch_update():
                app._header.update_system(snap.system)
                app._metrics.update_snapshot(snap)
                app._render_process_table()
                app._system_overview.update_overview(snap, procs, app._services)
            await pilot.pause()
            t3 = time.perf_counter()

            telemetry_ms.append((t1 - t0) * 1000.0)
            proc_collect_ms.append((t2 - t1) * 1000.0)
            ui_render_ms.append((t3 - t2) * 1000.0)
            full_refresh_ms.append((t3 - t0) * 1000.0)
            ram_samples_mb.append(me.memory_info().rss / (1024 * 1024))
            task_counts.append(len(asyncio.all_tasks()))

        # 2. Discrete terminal size transitions across all 5 required sizes
        print("[bench] Stage 2: discrete terminal resizes (80x22..160x44)...", flush=True)
        target_sizes = [
            (80, 22),
            (92, 26),
            (120, 34),
            (140, 38),
            (160, 44),
            (80, 22),
            (160, 44),
            (92, 26),
            (140, 38),
            (120, 34),
        ]
        for w, h in target_sizes:
            t0 = time.perf_counter()
            await pilot.resize_terminal(w, h)
            await pilot.pause()
            t1 = time.perf_counter()
            resize_step_ms.append((t1 - t0) * 1000.0)

        # 3. Continuous drag-resize storm (80x22 -> 160x44 in 24 rapid steps)
        print("[bench] Stage 3: drag-resize storm (24 rapid steps)...", flush=True)
        storm_start = time.perf_counter()
        for step in range(24):
            w = 80 + int(step * (80 / 23))
            h = 22 + int(step * (22 / 23))
            ts0 = time.perf_counter()
            await pilot.resize_terminal(w, h)
            ts1 = time.perf_counter()
            resize_storm_ms.append((ts1 - ts0) * 1000.0)
        await asyncio.sleep(0.15)
        await pilot.pause()
        storm_total_ms = (time.perf_counter() - storm_start) * 1000.0

        # 4. Input latency (arrow navigation up/down)
        print("[bench] Stage 4: input latency (20 arrow presses)...", flush=True)
        await pilot.resize_terminal(130, 36)
        await pilot.pause()
        for idx in range(20):
            key = "down" if idx < 10 else "up"
            ti0 = time.perf_counter()
            await pilot.press(key)
            await pilot.pause()
            ti1 = time.perf_counter()
            input_latency_ms.append((ti1 - ti0) * 1000.0)

        # 5. cProfile hotspot capture (5 refresh cycles + 6 resizes)
        print("[bench] Stage 5: cProfile hotspot capture...", flush=True)
        profiler = cProfile.Profile()
        profiler.enable()
        for _ in range(5):
            await app._refresh_metrics_and_processes()
            await pilot.pause()
        for w, h in [(80, 22), (120, 34), (160, 44), (92, 26), (140, 38), (120, 34)]:
            await pilot.resize_terminal(w, h)
            await pilot.pause()
        profiler.disable()

        # 6. Controlled many-process test (+extra_procs child processes)
        print(f"[bench] Stage 6: elevated process count (+{extra_procs} procs)...", flush=True)
        spawned: list[subprocess.Popen] = []
        many_proc_refresh_ms: list[float] = []
        many_proc_collect_ms: list[float] = []
        many_proc_count = 0
        try:
            for _ in range(extra_procs):
                spawned.append(
                    subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(60)"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                )
            await asyncio.sleep(0.25)
            for _ in range(6):
                t0 = time.perf_counter()
                snap = await app.telemetry.collect()
                t1 = time.perf_counter()
                procs, total_count, _ = await app.proc_manager.collect(
                    per_process_gpu=snap.gpu.per_process_gpu,
                    per_process_vram=snap.gpu.per_process_vram,
                )
                t2 = time.perf_counter()
                app._raw_processes = procs
                app._total_proc_count = total_count
                app._render_process_table()
                app._system_overview.update_overview(snap, procs, app._services)
                await pilot.pause()
                t3 = time.perf_counter()
                many_proc_count = total_count
                many_proc_collect_ms.append((t2 - t1) * 1000.0)
                many_proc_refresh_ms.append((t3 - t0) * 1000.0)
        finally:
            for p in spawned:
                if p.poll() is None:
                    p.terminate()
            for p in spawned:
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=2)

    # 7. Real 1.0s interval live CPU & RAM measurement (8 real seconds)
    print("[bench] Stage 7: live 1s-interval CPU & RAM measurement (8s)...", flush=True)
    live_app = VoidMonitorApp()
    async with live_app.run_test(size=(130, 36)) as pilot:
        await asyncio.sleep(0.5)
        me.cpu_percent(interval=None)
        for _ in range(8):
            await asyncio.sleep(1.0)
            cpu_samples.append(me.cpu_percent(interval=None))
            ram_samples_mb.append(me.memory_info().rss / (1024 * 1024))
            task_counts.append(len(asyncio.all_tasks()))

    s_io = io.StringIO()
    ps = pstats.Stats(profiler, stream=s_io).sort_stats("cumtime")
    ps.print_stats(20)
    sanitized_profile = (
        s_io.getvalue()
        .replace(str(REPO_ROOT), "<REPO>")
        .replace(str(Path.home()), "~")
    )

    return {
        "label": label,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "system_proc_count_normal": app._total_proc_count,
        "system_proc_count_elevated": many_proc_count,
        "extra_test_procs": extra_procs,
        "telemetry_ms": _stats(telemetry_ms),
        "proc_collect_ms": _stats(proc_collect_ms),
        "ui_render_ms": _stats(ui_render_ms),
        "full_refresh_ms": _stats(full_refresh_ms),
        "resize_step_ms": _stats(resize_step_ms),
        "resize_storm_step_ms": _stats(resize_storm_ms),
        "resize_storm_total_ms": round(storm_total_ms, 2),
        "input_latency_ms": _stats(input_latency_ms),
        "many_proc_collect_ms": _stats(many_proc_collect_ms),
        "many_proc_refresh_ms": _stats(many_proc_refresh_ms),
        "void_cpu_percent_1s_live": {
            "avg": round(statistics.mean(cpu_samples), 2) if cpu_samples else 0.0,
            "peak": round(max(cpu_samples), 2) if cpu_samples else 0.0,
        },
        "void_ram_mb": {
            "start": round(ram_samples_mb[0], 2),
            "peak": round(max(ram_samples_mb), 2),
            "end": round(ram_samples_mb[-1], 2),
            "delta": round(ram_samples_mb[-1] - ram_samples_mb[0], 2),
        },
        "asyncio_tasks": {
            "start": task_counts[0],
            "peak": max(task_counts),
            "end": task_counts[-1],
        },
        "cprofile_top": sanitized_profile,
    }


def save_results(results: dict[str, Any], out_prefix: Path) -> None:
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    json_path = out_prefix.with_suffix(".json")
    csv_path = out_prefix.with_suffix(".csv")

    json_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    rows = [
        ("telemetry_ms", results["telemetry_ms"]["median_ms"], results["telemetry_ms"]["p95_ms"], results["telemetry_ms"]["max_ms"]),
        ("proc_collect_ms", results["proc_collect_ms"]["median_ms"], results["proc_collect_ms"]["p95_ms"], results["proc_collect_ms"]["max_ms"]),
        ("ui_render_ms", results["ui_render_ms"]["median_ms"], results["ui_render_ms"]["p95_ms"], results["ui_render_ms"]["max_ms"]),
        ("full_refresh_ms", results["full_refresh_ms"]["median_ms"], results["full_refresh_ms"]["p95_ms"], results["full_refresh_ms"]["max_ms"]),
        ("resize_step_ms", results["resize_step_ms"]["median_ms"], results["resize_step_ms"]["p95_ms"], results["resize_step_ms"]["max_ms"]),
        ("resize_storm_step_ms", results["resize_storm_step_ms"]["median_ms"], results["resize_storm_step_ms"]["p95_ms"], results["resize_storm_step_ms"]["max_ms"]),
        ("input_latency_ms", results["input_latency_ms"]["median_ms"], results["input_latency_ms"]["p95_ms"], results["input_latency_ms"]["max_ms"]),
        ("many_proc_collect_ms", results["many_proc_collect_ms"]["median_ms"], results["many_proc_collect_ms"]["p95_ms"], results["many_proc_collect_ms"]["max_ms"]),
        ("many_proc_refresh_ms", results["many_proc_refresh_ms"]["median_ms"], results["many_proc_refresh_ms"]["p95_ms"], results["many_proc_refresh_ms"]["max_ms"]),
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["metric", "median_ms", "p95_ms", "max_ms"])
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="VOID System Monitor Benchmark")
    parser.add_argument("--label", default="baseline")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "benchmarks" / "results_baseline")
    parser.add_argument("--extra-procs", type=int, default=40)
    args = parser.parse_args()

    res = asyncio.run(run_suite(args.label, extra_procs=args.extra_procs))
    save_results(res, args.out)

    print(f"\n=== BENCHMARK [{args.label}] ===")
    for key in (
        "telemetry_ms",
        "proc_collect_ms",
        "ui_render_ms",
        "full_refresh_ms",
        "resize_step_ms",
        "resize_storm_step_ms",
        "input_latency_ms",
        "many_proc_collect_ms",
        "many_proc_refresh_ms",
    ):
        s = res[key]
        print(f"  {key:<22} median={s['median_ms']:7.2f}ms  p95={s['p95_ms']:7.2f}ms  max={s['max_ms']:7.2f}ms")
    print(f"  resize_storm_total_ms  {res['resize_storm_total_ms']:.2f}ms (24 steps)")
    print(f"  void_cpu_1s_live       avg={res['void_cpu_percent_1s_live']['avg']}%  peak={res['void_cpu_percent_1s_live']['peak']}%")
    print(f"  void_ram_mb            start={res['void_ram_mb']['start']}MB  peak={res['void_ram_mb']['peak']}MB  end={res['void_ram_mb']['end']}MB")
    print(f"  asyncio_tasks          start={res['asyncio_tasks']['start']}  peak={res['asyncio_tasks']['peak']}  end={res['asyncio_tasks']['end']}")
    print("\n--- TOP CPROFILE HOTSPOTS ---")
    print(res["cprofile_top"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
