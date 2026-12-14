"""Fast, non-blocking, symlink-safe recursive filesystem analyzer & categorizer."""

from __future__ import annotations

import heapq
import os
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import psutil

from void_monitor.storage.models import (
    CATEGORY_LABELS,
    STORAGE_CATEGORIES,
    CategorySummary,
    ScanProgress,
    ScanResult,
    ScannedDirEntry,
    ScannedFileEntry,
)

VIRTUAL_SYSTEM_DIRS: tuple[str, ...] = ("/proc", "/sys", "/dev", "/run")

PROTECTED_SYSTEM_DIRS: tuple[str, ...] = (
    "/boot",
    "/etc",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/var",
    "/root",
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/snap",
    "/opt",
)

_DOC_EXTS = frozenset(
    {
        ".pdf",
        ".doc",
        ".docx",
        ".odt",
        ".rtf",
        ".txt",
        ".md",
        ".rst",
        ".csv",
        ".tsv",
        ".xls",
        ".xlsx",
        ".ods",
        ".ppt",
        ".pptx",
        ".odp",
        ".epub",
        ".tex",
        ".pages",
    }
)

_IMAGE_EXTS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".bmp",
        ".tiff",
        ".tif",
        ".svg",
        ".ico",
        ".heic",
        ".avif",
        ".raw",
        ".cr2",
        ".nef",
        ".dng",
        ".psd",
        ".xcf",
    }
)

_VIDEO_EXTS = frozenset(
    {
        ".mp4",
        ".mkv",
        ".avi",
        ".mov",
        ".webm",
        ".wmv",
        ".flv",
        ".m4v",
        ".mpg",
        ".mpeg",
        ".ts",
        ".3gp",
        ".vob",
        ".ogv",
    }
)

_MUSIC_EXTS = frozenset(
    {
        ".mp3",
        ".flac",
        ".wav",
        ".ogg",
        ".opus",
        ".aac",
        ".m4a",
        ".wma",
        ".aiff",
        ".alac",
        ".mid",
        ".midi",
    }
)

_ARCHIVE_EXTS = frozenset(
    {
        ".zip",
        ".tar",
        ".tar.gz",
        ".tar.xz",
        ".tar.bz2",
        ".tar.zst",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".zst",
        ".7z",
        ".rar",
        ".iso",
        ".img",
        ".deb",
        ".rpm",
        ".cab",
        ".lzma",
    }
)

_DEV_EXTS = frozenset(
    {
        ".py",
        ".pyi",
        ".pyx",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".rs",
        ".go",
        ".js",
        ".mjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".java",
        ".kt",
        ".cs",
        ".rb",
        ".php",
        ".sh",
        ".bash",
        ".zsh",
        ".sql",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".xml",
        ".html",
        ".css",
        ".tcss",
        ".scss",
        ".vue",
        ".svelte",
        ".cmake",
        ".o",
        ".a",
        ".rlib",
        ".whl",
    }
)

_APP_EXTS = frozenset({".appimage", ".flatpak", ".snap", ".so", ".dll", ".exe", ".bin"})

_CACHE_EXTS = frozenset({".tmp", ".temp", ".cache", ".bak", ".swp", ".swo", ".log", ".part", ".crdownload"})


def is_virtual_fs_path(path: str) -> bool:
    """Return True if path is Linux pseudo/virtual filesystem (/proc, /sys, /dev, /run)."""
    norm = os.path.normpath(path)
    for prefix in VIRTUAL_SYSTEM_DIRS:
        if norm == prefix or norm.startswith(prefix + "/"):
            return True
    return False


def is_protected_system_path(path: str) -> bool:
    """Return True when path lies in a protected Linux system location or is not writable."""
    norm = os.path.normpath(path)
    if norm == "/":
        return True
    for prefix in PROTECTED_SYSTEM_DIRS:
        if norm == prefix or norm.startswith(prefix + "/"):
            return True
    try:
        if os.path.lexists(norm) and not os.access(norm, os.W_OK):
            return True
    except OSError:
        return True
    return False


def compute_allocated_bytes(st: os.stat_result) -> tuple[int, int]:
    """Return (logical_bytes, allocated_bytes) respecting sparse files via st_blocks*512."""
    logical = max(0, int(st.st_size))
    blocks = getattr(st, "st_blocks", None)
    if blocks is not None:
        allocated = max(0, int(blocks) * 512)
    else:
        allocated = logical
    return logical, allocated


def _extract_extension(name: str) -> str:
    lower = name.lower()
    for multi in (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst"):
        if lower.endswith(multi):
            return multi
    idx = lower.rfind(".")
    if idx <= 0:
        return ""
    return lower[idx:]


def categorize_file(path: str, name: str, root_path: str = "") -> tuple[str, str]:
    """Classify a file into (category_id, file_type_label) deterministically."""
    lower_path = path.lower()
    lower_root = os.path.normpath(root_path).lower() if root_path else ""
    lower_name = name.lower()
    ext = _extract_extension(name)
    type_label = ext.lstrip(".").upper() if ext else "Datei"

    # Explicit temporary/cache subdirectories or extensions
    if (
        "/.cache/" in lower_path
        or "/__pycache__/" in lower_path
        or "/.pytest_cache/" in lower_path
        or "/.local/share/trash/" in lower_path
        or "/var/cache/" in lower_path
        or "/var/log/" in lower_path
        or ext in _CACHE_EXTS
        or lower_name.endswith("~")
    ):
        return ("cache_temp", type_label if ext else "Cache/Temp")

    # Software / applications / package directories & binaries
    if (
        lower_path.startswith(
            (
                "/usr/bin/",
                "/usr/sbin/",
                "/usr/lib/",
                "/usr/share/",
                "/bin/",
                "/sbin/",
                "/lib/",
                "/lib64/",
                "/opt/",
                "/snap/",
                "/var/lib/flatpak/",
                "/var/lib/snapd/",
                "/var/lib/dpkg/",
            )
        )
        or "/.local/share/flatpak/" in lower_path
        or "/.var/app/" in lower_path
        or ext in _APP_EXTS
    ):
        return ("applications", type_label if ext else "Programm")

    if ext in _VIDEO_EXTS:
        return ("videos", type_label)
    if ext in _IMAGE_EXTS:
        return ("images", type_label)
    if ext in _MUSIC_EXTS:
        return ("music", type_label)
    if ext in _ARCHIVE_EXTS:
        return ("archives", type_label)
    if ext in _DOC_EXTS:
        return ("documents", type_label)
    if (
        ext in _DEV_EXTS
        or "/.git/" in lower_path
        or "/node_modules/" in lower_path
        or "/.venv/" in lower_path
        or "/venv/" in lower_path
        or "/target/" in lower_path
        or lower_name in {"makefile", "dockerfile", "cmakelists.txt", "pyproject.toml"}
    ):
        return ("development", type_label if ext else "Quelltext/Dev")

    # Files inside /tmp or /var/tmp count as temporary when scanning a parent like /
    if lower_path.startswith(("/tmp/", "/var/tmp/")) and not (
        lower_root in {"/tmp", "/var/tmp"} or lower_root.startswith(("/tmp/", "/var/tmp/"))
    ):
        return ("cache_temp", type_label if ext else "Temp")

    return ("other", type_label)


def sort_file_entries(
    entries: list[ScannedFileEntry], sort_by: str, descending: bool = True
) -> list[ScannedFileEntry]:
    """Sort file scan entries by size, type, location, or mtime."""
    if sort_by == "type":
        return sorted(
            entries,
            key=lambda e: (e.file_type.lower(), -e.allocated_bytes, e.name.lower()),
            reverse=not descending,
        )
    if sort_by == "location":
        return sorted(
            entries,
            key=lambda e: (e.parent_dir.lower(), e.name.lower()),
            reverse=not descending,
        )
    if sort_by == "mtime":
        return sorted(
            entries,
            key=lambda e: (e.mtime, e.allocated_bytes, e.name.lower()),
            reverse=descending,
        )
    # Default: size descending
    return sorted(
        entries,
        key=lambda e: (e.allocated_bytes, e.logical_bytes, e.name.lower()),
        reverse=descending,
    )


def sort_dir_entries(
    entries: list[ScannedDirEntry], sort_by: str, descending: bool = True
) -> list[ScannedDirEntry]:
    """Sort folder scan entries by size, location, or mtime."""
    if sort_by == "location":
        return sorted(
            entries,
            key=lambda e: (e.parent_dir.lower(), e.name.lower()),
            reverse=not descending,
        )
    if sort_by == "mtime":
        return sorted(
            entries,
            key=lambda e: (e.mtime, e.allocated_bytes, e.name.lower()),
            reverse=descending,
        )
    return sorted(
        entries,
        key=lambda e: (e.allocated_bytes, e.logical_bytes, e.name.lower()),
        reverse=descending,
    )


@dataclass(slots=True)
class _DirFrame:
    path: str
    parent: str
    name: str
    mtime: float
    is_protected: bool
    parent_frame: Optional["_DirFrame"] = None
    logical_bytes: int = 0
    allocated_bytes: int = 0
    file_count: int = 0


class StorageAnalyzer:
    """Iterative, symlink-safe, hardlink-aware, cancellable Linux filesystem scanner."""

    def scan_sync(
        self,
        root_path: str | Path,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[Callable[[ScanProgress], None]] = None,
        cross_mounts: bool = False,
        top_limit: int = 150,
        progress_interval: float = 0.12,
    ) -> ScanResult:
        t0 = time.monotonic()
        norm_root = os.path.normpath(os.path.abspath(str(root_path)))

        categories: dict[str, CategorySummary] = {
            cid: CategorySummary(category_id=cid, label=CATEGORY_LABELS[cid])
            for cid, _ in STORAGE_CATEGORIES
        }

        if is_virtual_fs_path(norm_root):
            return ScanResult(
                root_path=norm_root,
                completed=False,
                cancelled=False,
                total_logical_bytes=0,
                total_allocated_bytes=0,
                partition_used_bytes=0,
                scanned_files=0,
                scanned_dirs=0,
                permission_errors=0,
                skipped_symlinks=0,
                skipped_mounts=1,
                elapsed_seconds=0.0,
                categories=categories,
            )

        try:
            root_st = os.lstat(norm_root)
        except OSError:
            return ScanResult(
                root_path=norm_root,
                completed=False,
                cancelled=False,
                total_logical_bytes=0,
                total_allocated_bytes=0,
                partition_used_bytes=0,
                scanned_files=0,
                scanned_dirs=0,
                permission_errors=1,
                skipped_symlinks=0,
                skipped_mounts=0,
                elapsed_seconds=0.0,
                categories=categories,
            )

        if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
            return ScanResult(
                root_path=norm_root,
                completed=False,
                cancelled=False,
                total_logical_bytes=0,
                total_allocated_bytes=0,
                partition_used_bytes=0,
                scanned_files=0,
                scanned_dirs=0,
                permission_errors=0,
                skipped_symlinks=1 if stat.S_ISLNK(root_st.st_mode) else 0,
                skipped_mounts=0,
                elapsed_seconds=0.0,
                categories=categories,
            )

        try:
            part_used = int(psutil.disk_usage(norm_root).used)
        except OSError:
            part_used = 0

        root_dev = root_st.st_dev
        seen_hardlinks: set[tuple[int, int]] = set()
        top_files_heap: list[tuple[int, int, str, ScannedFileEntry]] = []
        top_dirs_heap: list[tuple[int, int, str, ScannedDirEntry]] = []
        cat_heaps: dict[str, list[tuple[int, int, str, ScannedFileEntry]]] = {
            cid: [] for cid, _ in STORAGE_CATEGORIES
        }

        scanned_files = 0
        scanned_dirs = 0
        permission_errors = 0
        skipped_symlinks = 0
        skipped_mounts = 0
        cancelled = False
        last_progress_ts = t0

        def _maybe_report(cur_path: str, total_log: int, total_alloc: int, force: bool = False) -> None:
            nonlocal last_progress_ts
            if progress_cb is None:
                return
            now = time.monotonic()
            if not force and (now - last_progress_ts) < progress_interval:
                return
            last_progress_ts = now
            progress_cb(
                ScanProgress(
                    current_path=cur_path,
                    scanned_files=scanned_files,
                    scanned_dirs=scanned_dirs,
                    logical_bytes=total_log,
                    allocated_bytes=total_alloc,
                    permission_errors=permission_errors,
                    skipped_symlinks=skipped_symlinks,
                    skipped_mounts=skipped_mounts,
                    elapsed_seconds=now - t0,
                )
            )

        def _push_heap(
            heap: list,
            limit: int,
            alloc_b: int,
            logic_b: int,
            key_path: str,
            item: object,
        ) -> None:
            if len(heap) < limit:
                heapq.heappush(heap, (alloc_b, logic_b, key_path, item))
            elif heap[0][0] < alloc_b or (heap[0][0] == alloc_b and heap[0][1] < logic_b):
                heapq.heapreplace(heap, (alloc_b, logic_b, key_path, item))

        root_frame = _DirFrame(
            path=norm_root,
            parent=os.path.dirname(norm_root),
            name=os.path.basename(norm_root) or norm_root,
            mtime=float(root_st.st_mtime),
            is_protected=is_protected_system_path(norm_root),
        )
        # Explicit stack holds (frame, pending_child_frames_or_None)
        stack: list[tuple[_DirFrame, bool]] = [(root_frame, False)]
        running_logical = 0
        running_allocated = 0

        while stack:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            frame, expanded = stack.pop()
            if not expanded:
                # Open and scan immediate directory entries
                if is_virtual_fs_path(frame.path):
                    skipped_mounts += 1
                    continue

                scanned_dirs += 1
                sub_frames: list[_DirFrame] = []
                try:
                    with os.scandir(frame.path) as it:
                        for idx, entry in enumerate(it):
                            if (idx & 255) == 255 and cancel_event is not None and cancel_event.is_set():
                                cancelled = True
                                break
                            try:
                                if entry.is_symlink():
                                    skipped_symlinks += 1
                                    continue
                                st = entry.stat(follow_symlinks=False)
                            except OSError:
                                permission_errors += 1
                                continue

                            mode = st.st_mode
                            if stat.S_ISDIR(mode):
                                child_path = entry.path
                                if is_virtual_fs_path(child_path):
                                    skipped_mounts += 1
                                    continue
                                if not cross_mounts and st.st_dev != root_dev:
                                    skipped_mounts += 1
                                    continue
                                sub_frames.append(
                                    _DirFrame(
                                        path=child_path,
                                        parent=frame.path,
                                        name=entry.name,
                                        mtime=float(st.st_mtime),
                                        is_protected=is_protected_system_path(child_path),
                                        parent_frame=frame,
                                    )
                                )
                            elif stat.S_ISREG(mode):
                                if st.st_nlink > 1:
                                    hk = (st.st_dev, st.st_ino)
                                    if hk in seen_hardlinks:
                                        continue
                                    seen_hardlinks.add(hk)

                                logical, allocated = compute_allocated_bytes(st)
                                scanned_files += 1
                                frame.logical_bytes += logical
                                frame.allocated_bytes += allocated
                                frame.file_count += 1
                                running_logical += logical
                                running_allocated += allocated

                                cat_id, ftype = categorize_file(entry.path, entry.name, root_path=norm_root)
                                cs = categories[cat_id]
                                cs.logical_bytes += logical
                                cs.allocated_bytes += allocated
                                cs.file_count += 1

                                f_entry = ScannedFileEntry(
                                    name=entry.name,
                                    path=entry.path,
                                    parent_dir=frame.path,
                                    logical_bytes=logical,
                                    allocated_bytes=allocated,
                                    category=cat_id,
                                    file_type=ftype,
                                    mtime=float(st.st_mtime),
                                    is_protected=frame.is_protected,
                                )
                                _push_heap(top_files_heap, top_limit, allocated, logical, entry.path, f_entry)
                                _push_heap(cat_heaps[cat_id], 100, allocated, logical, entry.path, f_entry)
                except OSError:
                    permission_errors += 1

                if cancelled:
                    # Push partial counts into parent frames before exiting
                    stack.append((frame, True))
                    break

                stack.append((frame, True))
                for sf in reversed(sub_frames):
                    stack.append((sf, False))
                _maybe_report(frame.path, running_logical, running_allocated)
            else:
                # Post-order: propagate subdirectory totals to its true parent_frame
                if frame.parent_frame is not None:
                    parent_frame = frame.parent_frame
                    parent_frame.logical_bytes += frame.logical_bytes
                    parent_frame.allocated_bytes += frame.allocated_bytes
                    parent_frame.file_count += frame.file_count

                if frame is not root_frame and frame.allocated_bytes > 0:
                    d_entry = ScannedDirEntry(
                        name=frame.name,
                        path=frame.path,
                        parent_dir=frame.parent,
                        logical_bytes=frame.logical_bytes,
                        allocated_bytes=frame.allocated_bytes,
                        file_count=frame.file_count,
                        mtime=frame.mtime,
                        is_protected=frame.is_protected,
                    )
                    _push_heap(top_dirs_heap, top_limit, frame.allocated_bytes, frame.logical_bytes, frame.path, d_entry)

        # If cancelled mid-traversal, flush remaining post-order frames so folder totals remain consistent
        if cancelled:
            while stack:
                frame, expanded = stack.pop()
                if expanded and frame.parent_frame is not None:
                    parent_frame = frame.parent_frame
                    parent_frame.logical_bytes += frame.logical_bytes
                    parent_frame.allocated_bytes += frame.allocated_bytes
                    parent_frame.file_count += frame.file_count
                    if frame is not root_frame and frame.allocated_bytes > 0:
                        d_entry = ScannedDirEntry(
                            name=frame.name,
                            path=frame.path,
                            parent_dir=frame.parent,
                            logical_bytes=frame.logical_bytes,
                            allocated_bytes=frame.allocated_bytes,
                            file_count=frame.file_count,
                            mtime=frame.mtime,
                            is_protected=frame.is_protected,
                        )
                        _push_heap(top_dirs_heap, top_limit, frame.allocated_bytes, frame.logical_bytes, frame.path, d_entry)

        elapsed = time.monotonic() - t0
        total_alloc = running_allocated
        total_logic = running_logical
        denom = max(1, part_used if (part_used > 0 and norm_root == "/") else total_alloc)
        if total_alloc > denom:
            denom = total_alloc

        for cs in categories.values():
            cs.share_of_used_percent = (cs.allocated_bytes / denom) * 100.0 if denom > 0 else 0.0

        top_files = [item[3] for item in sorted(top_files_heap, key=lambda x: (x[0], x[1], x[2]), reverse=True)]
        top_dirs = [item[3] for item in sorted(top_dirs_heap, key=lambda x: (x[0], x[1], x[2]), reverse=True)]
        category_top_files = {
            cid: [item[3] for item in sorted(h, key=lambda x: (x[0], x[1], x[2]), reverse=True)]
            for cid, h in cat_heaps.items()
        }

        _maybe_report(norm_root, total_logic, total_alloc, force=True)

        return ScanResult(
            root_path=norm_root,
            completed=not cancelled,
            cancelled=cancelled,
            total_logical_bytes=total_logic,
            total_allocated_bytes=total_alloc,
            partition_used_bytes=part_used,
            scanned_files=scanned_files,
            scanned_dirs=scanned_dirs,
            permission_errors=permission_errors,
            skipped_symlinks=skipped_symlinks,
            skipped_mounts=skipped_mounts,
            elapsed_seconds=elapsed,
            top_files=top_files,
            top_dirs=top_dirs,
            categories=categories,
            category_top_files=category_top_files,
            installed_packages_bytes=categories["applications"].allocated_bytes,
        )
