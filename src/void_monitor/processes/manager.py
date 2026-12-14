"""High-performance, accurate Linux /proc process enumeration, tree builder, and inspection."""

from __future__ import annotations

import asyncio
import getpass
import grp
import os
import pwd
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional

import psutil

from void_monitor.models import ProcessEntry

_PROC_STATE_MAP: dict[str, str] = {
    "R": "running",
    "S": "sleeping",
    "D": "disk-sleep",
    "Z": "zombie",
    "T": "stopped",
    "t": "tracing-stop",
    "X": "dead",
    "x": "dead",
    "K": "wake-kill",
    "W": "waking",
    "P": "parked",
    "I": "idle",
}


@dataclass(slots=True)
class _StaticProcMeta:
    """Cached process metadata immutable for a given (pid, starttime_ticks) lifetime."""

    starttime_ticks: int
    uid: int
    username: str
    group_name: str
    cmdline: str
    exe_path: str
    is_kernel_thread: bool


@dataclass
class ProcessFilter:
    """Active process view state (search, filter mode, sort, tree view)."""

    search: str = ""
    mode: str = "all"  # all | user | active | high_mem | root
    sort_by: str = "cpu"  # cpu | ram | mem | gpu | disk_io | pid | name | runtime | user
    descending: bool = True
    tree_mode: bool = False
    show_kernel_threads: bool = False


def parse_proc_stat(raw: str) -> Optional[tuple[str, str, int, int, int, int, int, int]]:
    """Parse /proc/<pid>/stat safely even when comm contains spaces or parentheses.

    Returns (comm, state_char, ppid, cpu_ticks, nice, num_threads, starttime_ticks, rss_pages).
    """
    lparen = raw.find("(")
    rparen = raw.rfind(")")
    if lparen == -1 or rparen == -1 or rparen <= lparen:
        return None
    comm = raw[lparen + 1 : rparen]
    rest = raw[rparen + 2 :].split()
    if len(rest) < 22:
        return None
    try:
        state_char = rest[0]
        ppid = int(rest[1])
        utime = int(rest[11])
        stime = int(rest[12])
        nice = int(rest[16])
        num_threads = int(rest[17])
        starttime_ticks = int(rest[19])
        rss_pages = int(rest[21])
        return (comm, state_char, ppid, utime + stime, nice, num_threads, starttime_ticks, rss_pages)
    except (ValueError, IndexError):
        return None


def parse_proc_io_bytes(raw: str) -> Optional[int]:
    """Parse read_bytes + write_bytes from /proc/<pid>/io."""
    r_bytes: Optional[int] = None
    w_bytes: Optional[int] = None
    for line in raw.splitlines():
        if line.startswith("read_bytes:"):
            try:
                r_bytes = int(line.split(":", 1)[1].strip())
            except ValueError:
                return None
        elif line.startswith("write_bytes:"):
            try:
                w_bytes = int(line.split(":", 1)[1].strip())
            except ValueError:
                return None
    if r_bytes is None or w_bytes is None:
        return None
    return r_bytes + w_bytes


class ProcessManager:
    """Low-overhead Linux /proc process collector with exact (pid, starttime) reuse protection.

    CPU% definition:
        Interval delta CPU time across all threads of the process divided by wall-clock interval
        and normalized by logical CPU count (0.0% to 100.0% total-system scale, matching Task Manager).
    """

    def __init__(self) -> None:
        self._current_user = getpass.getuser()
        self._euid = os.geteuid()
        self._logical_cores = max(1, os.cpu_count() or 1)
        self._clk_tck = float(os.sysconf("SC_CLK_TCK"))
        self._page_size = int(os.sysconf("SC_PAGE_SIZE"))
        self._boot_time = float(psutil.boot_time())
        self._total_ram_bytes = max(1, int(psutil.virtual_memory().total))

        self._uid_cache: dict[int, str] = {}
        self._gid_cache: dict[int, str] = {}
        self._meta_cache: dict[int, _StaticProcMeta] = {}
        # pid -> (starttime_ticks, monotonic_ts, total_cpu_ticks)
        self._cpu_cache: dict[int, tuple[int, float, int]] = {}
        # pid -> (starttime_ticks, monotonic_ts, read_plus_write_bytes)
        self._io_cache: dict[int, tuple[int, float, int]] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="void-proc")

        # Prime initial /proc baselines so the first UI tick has real CPU & I/O deltas
        self._prime_baselines()

    def _resolve_user(self, uid: int) -> str:
        cached = self._uid_cache.get(uid)
        if cached is not None:
            return cached
        try:
            name = pwd.getpwuid(uid).pw_name
        except KeyError:
            name = str(uid)
        self._uid_cache[uid] = name
        return name

    def _resolve_group(self, gid: Optional[int]) -> str:
        if gid is None:
            return "N/A"
        cached = self._gid_cache.get(gid)
        if cached is not None:
            return cached
        try:
            name = grp.getgrgid(gid).gr_name
        except KeyError:
            name = str(gid)
        self._gid_cache[gid] = name
        return name

    def _prime_baselines(self) -> None:
        mono = time.monotonic()
        try:
            names = os.listdir("/proc")
        except OSError:
            return
        for entry in names:
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="ignore") as f:
                    parsed = parse_proc_stat(f.read())
                if parsed is None:
                    continue
                _, _, _, cpu_ticks, _, _, start_ticks, _ = parsed
                self._cpu_cache[pid] = (start_ticks, mono, cpu_ticks)
            except OSError:
                continue

    def _load_static_meta(self, pid: int, ppid: int, comm: str, start_ticks: int) -> _StaticProcMeta:
        proc_dir = f"/proc/{pid}"
        uid = -1
        gid: Optional[int] = None
        try:
            st = os.stat(proc_dir)
            uid = st.st_uid
            gid = st.st_gid
        except OSError:
            pass

        username = self._resolve_user(uid) if uid >= 0 else "N/A"
        group_name = self._resolve_group(gid)

        cmdline = ""
        try:
            with open(f"{proc_dir}/cmdline", "rb") as f:
                raw_cmd = f.read(4096)
            if raw_cmd:
                cmdline = " ".join(
                    part.decode("utf-8", errors="replace")
                    for part in raw_cmd.split(b"\x00")
                    if part
                ).strip()
        except OSError:
            cmdline = ""

        exe_path = ""
        if uid == self._euid or self._euid == 0:
            try:
                exe_path = os.readlink(f"{proc_dir}/exe")
            except OSError:
                exe_path = ""

        is_kthread = (pid == 2 or ppid == 2) and not cmdline
        return _StaticProcMeta(
            starttime_ticks=start_ticks,
            uid=uid,
            username=username,
            group_name=group_name,
            cmdline=cmdline or f"[{comm}]",
            exe_path=exe_path or (cmdline.split()[0] if cmdline else "N/A"),
            is_kernel_thread=is_kthread,
        )

    def collect_sync(
        self,
        per_process_gpu: Optional[dict[int, float]] = None,
        per_process_vram: Optional[dict[int, int]] = None,
    ) -> tuple[list[ProcessEntry], int, int]:
        """Snapshot all OS processes directly from /proc (runs inside worker thread).

        Returns (entries, total_process_count, total_thread_count).
        """
        now = time.time()
        mono_now = time.monotonic()
        gpu_map = per_process_gpu or {}
        vram_map = per_process_vram or {}
        seen_pids: set[int] = set()
        entries: list[ProcessEntry] = []
        total_threads = 0
        clk_tck = self._clk_tck
        page_size = self._page_size
        total_ram = self._total_ram_bytes
        boot_time = self._boot_time
        cores = self._logical_cores
        euid = self._euid

        try:
            proc_entries = os.listdir("/proc")
        except OSError:
            return [], 0, 0

        for name_dir in proc_entries:
            if not name_dir.isdigit():
                continue
            pid = int(name_dir)
            seen_pids.add(pid)
            try:
                with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="ignore") as f:
                    parsed = parse_proc_stat(f.read())
            except OSError:
                continue
            if parsed is None:
                continue

            comm, state_char, ppid, cpu_ticks, nice_val, num_threads, start_ticks, rss_pages = parsed
            total_threads += num_threads

            # Reuse static metadata if (pid, starttime_ticks) matches (PID-reuse safe)
            meta = self._meta_cache.get(pid)
            if meta is None or meta.starttime_ticks != start_ticks:
                meta = self._load_static_meta(pid, ppid, comm, start_ticks)
                self._meta_cache[pid] = meta

            # Compute exact normalized interval CPU%
            cpu_pct = 0.0
            prev_cpu = self._cpu_cache.get(pid)
            if prev_cpu is not None and prev_cpu[0] == start_ticks:
                dt = mono_now - prev_cpu[1]
                d_ticks = cpu_ticks - prev_cpu[2]
                if dt >= 0.04 and d_ticks >= 0:
                    cpu_pct = min(100.0, max(0.0, ((d_ticks / clk_tck) / dt / cores) * 100.0))
            self._cpu_cache[pid] = (start_ticks, mono_now, cpu_ticks)

            # Read real per-process Disk I/O only when readable (avoids ~150 PermissionError syscalls/s)
            disk_io_bps: Optional[float] = None
            if not meta.is_kernel_thread and (euid == 0 or meta.uid == euid):
                try:
                    with open(f"/proc/{pid}/io", "r", encoding="utf-8", errors="ignore") as f:
                        io_total = parse_proc_io_bytes(f.read())
                    if io_total is not None:
                        prev_io = self._io_cache.get(pid)
                        if prev_io is not None and prev_io[0] == start_ticks:
                            dt_io = mono_now - prev_io[1]
                            if dt_io >= 0.04 and io_total >= prev_io[2]:
                                disk_io_bps = (io_total - prev_io[2]) / dt_io
                            else:
                                disk_io_bps = 0.0
                        else:
                            disk_io_bps = 0.0
                        self._io_cache[pid] = (start_ticks, mono_now, io_total)
                except OSError:
                    disk_io_bps = None

            rss_bytes = max(0, rss_pages * page_size)
            mem_pct = (rss_bytes / total_ram) * 100.0
            ctime = boot_time + (start_ticks / clk_tck)
            runtime = max(0.0, now - ctime)
            status = _PROC_STATE_MAP.get(state_char, state_char)

            entries.append(
                ProcessEntry(
                    pid=pid,
                    ppid=ppid,
                    username=meta.username,
                    group_name=meta.group_name,
                    name=comm or f"pid-{pid}",
                    cpu_percent=cpu_pct,
                    memory_percent=mem_pct,
                    memory_rss_bytes=rss_bytes,
                    gpu_percent=gpu_map.get(pid),
                    gpu_vram_bytes=vram_map.get(pid),
                    runtime_seconds=runtime,
                    status=status,
                    nice=nice_val,
                    num_threads=num_threads,
                    cmdline=meta.cmdline,
                    exe_path=meta.exe_path,
                    create_time=ctime,
                    disk_io_bytes_per_sec=disk_io_bps,
                    is_kernel_thread=meta.is_kernel_thread,
                )
            )

        # Evict exited PIDs from all caches to guarantee bounded memory
        for cache in (self._meta_cache, self._cpu_cache, self._io_cache):
            stale = [pid for pid in cache if pid not in seen_pids]
            for pid in stale:
                cache.pop(pid, None)

        return entries, len(entries), total_threads

    async def collect(
        self,
        per_process_gpu: Optional[dict[int, float]] = None,
        per_process_vram: Optional[dict[int, int]] = None,
    ) -> tuple[list[ProcessEntry], int, int]:
        """Collect all OS processes asynchronously."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self.collect_sync, per_process_gpu, per_process_vram
        )

    def inspect_process_sync(self, pid: int) -> Optional[ProcessEntry]:
        """Fetch fresh, complete details (including exe_path and cwd) for one process."""
        now = time.time()
        try:
            proc = psutil.Process(pid)
            with proc.oneshot():
                ppid = int(proc.ppid())
                name = proc.name() or f"pid-{pid}"
                status = proc.status()
                ctime = float(proc.create_time())
                rss = int(proc.memory_info().rss)
                mem_pct = (rss / self._total_ram_bytes) * 100.0
                num_threads = int(proc.num_threads())
                try:
                    username = proc.username()
                except Exception:
                    username = "N/A"
                try:
                    gids = proc.gids()
                    group_name = self._resolve_group(gids.real if gids else None)
                except Exception:
                    group_name = "N/A"
                try:
                    nice_val = int(proc.nice())
                except Exception:
                    nice_val = 0
                try:
                    cmdline = " ".join(proc.cmdline()).strip()
                except Exception:
                    cmdline = ""
                try:
                    exe_path = proc.exe() or ""
                except Exception:
                    exe_path = ""
                try:
                    cwd = proc.cwd() or ""
                except Exception:
                    cwd = ""
                is_kthread = (pid == 2 or ppid == 2) and not cmdline
                return ProcessEntry(
                    pid=pid,
                    ppid=ppid,
                    username=username,
                    group_name=group_name,
                    name=name,
                    cpu_percent=0.0,
                    memory_percent=mem_pct,
                    memory_rss_bytes=rss,
                    gpu_percent=None,
                    gpu_vram_bytes=None,
                    runtime_seconds=max(0.0, now - ctime),
                    status=status,
                    nice=nice_val,
                    num_threads=num_threads,
                    cmdline=cmdline or f"[{name}]",
                    exe_path=exe_path or "N/A",
                    cwd=cwd or "N/A",
                    create_time=ctime,
                    is_kernel_thread=is_kthread,
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            return None

    async def inspect_process(self, pid: int) -> Optional[ProcessEntry]:
        """Inspect a single process asynchronously without blocking the UI thread."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self.inspect_process_sync, pid)

    def apply_view(
        self,
        processes: list[ProcessEntry],
        view: ProcessFilter,
    ) -> list[ProcessEntry]:
        """Filter, search, sort, and optionally build process tree."""
        filtered = self._filter_processes(processes, view)
        if view.tree_mode:
            return self._build_tree(filtered, view)
        return self._sort_processes(filtered, view.sort_by, view.descending)

    def _filter_processes(
        self, processes: list[ProcessEntry], view: ProcessFilter
    ) -> list[ProcessEntry]:
        q = view.search.strip().lower()
        out: list[ProcessEntry] = []
        for p in processes:
            if not view.show_kernel_threads and p.is_kernel_thread:
                continue
            if view.mode == "user" and p.username != self._current_user:
                continue
            elif view.mode == "root" and p.username != "root":
                continue
            elif view.mode == "active" and p.cpu_percent <= 0.05 and p.status != "running":
                continue
            elif view.mode == "high_mem" and p.memory_percent < 1.0:
                continue

            if q:
                haystack = f"{p.pid} {p.username} {p.name} {p.cmdline}".lower()
                if q not in haystack:
                    continue
            out.append(p)
        return out

    @staticmethod
    def _sort_key(p: ProcessEntry, sort_by: str):
        if sort_by == "cpu":
            return (p.cpu_percent, p.memory_rss_bytes, -p.pid)
        if sort_by in ("ram", "mem"):
            return (p.memory_rss_bytes, p.memory_percent, -p.pid)
        if sort_by == "gpu":
            return (
                p.gpu_percent if p.gpu_percent is not None else -1.0,
                p.gpu_vram_bytes if p.gpu_vram_bytes is not None else -1,
                p.cpu_percent,
            )
        if sort_by == "disk_io":
            return (
                p.disk_io_bytes_per_sec if p.disk_io_bytes_per_sec is not None else -1.0,
                p.cpu_percent,
            )
        if sort_by == "pid":
            return (p.pid,)
        if sort_by == "name":
            return (p.name.lower(), p.pid)
        if sort_by == "user":
            return (p.username.lower(), p.cpu_percent)
        if sort_by == "runtime":
            return (p.runtime_seconds, p.pid)
        return (p.cpu_percent, p.memory_rss_bytes)

    def _sort_processes(
        self, processes: list[ProcessEntry], sort_by: str, descending: bool
    ) -> list[ProcessEntry]:
        for p in processes:
            p.tree_depth = 0
            p.tree_prefix = ""
        return sorted(processes, key=lambda p: self._sort_key(p, sort_by), reverse=descending)

    def _build_tree(
        self, processes: list[ProcessEntry], view: ProcessFilter
    ) -> list[ProcessEntry]:
        by_pid: dict[int, ProcessEntry] = {p.pid: p for p in processes}
        children: dict[int, list[ProcessEntry]] = {}
        roots: list[ProcessEntry] = []

        for p in processes:
            if p.ppid in by_pid and p.ppid != p.pid:
                children.setdefault(p.ppid, []).append(p)
            else:
                roots.append(p)

        key_fn = lambda x: self._sort_key(x, view.sort_by)
        roots.sort(key=key_fn, reverse=view.descending)
        for kids in children.values():
            kids.sort(key=key_fn, reverse=view.descending)

        ordered: list[ProcessEntry] = []
        visited: set[int] = set()

        def walk(node: ProcessEntry, depth: int, prefix_parts: list[str], is_last: bool) -> None:
            if node.pid in visited:
                return
            visited.add(node.pid)
            node.tree_depth = depth
            if depth == 0:
                node.tree_prefix = ""
            else:
                branch = "└─ " if is_last else "├─ "
                node.tree_prefix = "".join(prefix_parts) + branch
            ordered.append(node)

            kids = children.get(node.pid, [])
            next_parts = prefix_parts + (["   "] if is_last else ["│  "]) if depth > 0 else []
            for idx, child in enumerate(kids):
                walk(child, depth + 1, next_parts, idx == len(kids) - 1)

        for idx, root in enumerate(roots):
            walk(root, 0, [], idx == len(roots) - 1)

        for p in processes:
            if p.pid not in visited:
                p.tree_depth = 0
                p.tree_prefix = ""
                ordered.append(p)
        return ordered

    @staticmethod
    def build_process_family(
        processes: list[ProcessEntry], target_pid: int
    ) -> list[tuple[ProcessEntry, str, bool]]:
        """Build ancestor chain + target process + full descendant tree."""
        by_pid: dict[int, ProcessEntry] = {p.pid: p for p in processes}
        target = by_pid.get(target_pid)
        if target is None:
            return []

        ancestors: list[ProcessEntry] = []
        seen_up: set[int] = {target_pid}
        cur_ppid = target.ppid
        while cur_ppid in by_pid and cur_ppid not in seen_up and cur_ppid != 0:
            anc = by_pid[cur_ppid]
            ancestors.append(anc)
            seen_up.add(cur_ppid)
            cur_ppid = anc.ppid
        ancestors.reverse()

        children: dict[int, list[ProcessEntry]] = {}
        for p in processes:
            if p.ppid in by_pid and p.ppid != p.pid:
                children.setdefault(p.ppid, []).append(p)
        for kids in children.values():
            kids.sort(key=lambda x: (-x.cpu_percent, x.pid))

        rows: list[tuple[ProcessEntry, str, bool]] = []
        depth = 0
        for anc in ancestors:
            prefix = ("  " * (depth - 1) + "└─ ") if depth > 0 else ""
            rows.append((anc, prefix, False))
            depth += 1

        target_prefix = ("  " * (depth - 1) + "└─ ") if depth > 0 else ""
        rows.append((target, target_prefix, True))

        visited_down: set[int] = {target.pid}

        def walk_desc(node: ProcessEntry, base_indent: str) -> None:
            kids = children.get(node.pid, [])
            for idx, child in enumerate(kids):
                if child.pid in visited_down:
                    continue
                visited_down.add(child.pid)
                is_last = idx == len(kids) - 1
                branch = "└─ " if is_last else "├─ "
                rows.append((child, base_indent + branch, False))
                next_indent = base_indent + ("   " if is_last else "│  ")
                walk_desc(child, next_indent)

        child_base_indent = "  " * depth
        walk_desc(target, child_base_indent)
        return rows

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
