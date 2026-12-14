"""Symlink-safe interactive directory browser with on-demand folder size calculation."""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from typing import Optional

from void_monitor.storage.analyzer import (
    StorageAnalyzer,
    categorize_file,
    compute_allocated_bytes,
    is_protected_system_path,
    is_virtual_fs_path,
)
from void_monitor.storage.models import BrowserEntry


class DirectoryBrowser:
    """Navigates Linux directories safely without blindly following symlinks."""

    def __init__(self) -> None:
        self._analyzer = StorageAnalyzer()
        # Cached recursive directory sizes: dir_path -> (logical_bytes, allocated_bytes)
        self.dir_sizes_cache: dict[str, tuple[int, int]] = {}

    def list_directory(
        self,
        path: str | Path,
        sort_by: str = "size",
        descending: bool = True,
    ) -> tuple[str, bool, Optional[str], list[BrowserEntry]]:
        """List directory contents cleanly without following symlinks.

        Returns (normalized_path, is_protected, error_message, entries).
        """
        norm = os.path.normpath(os.path.abspath(str(path)))
        is_prot = is_protected_system_path(norm)
        entries: list[BrowserEntry] = []

        try:
            with os.scandir(norm) as it:
                for item in it:
                    item_path = item.path
                    try:
                        is_link = item.is_symlink()
                        st = item.stat(follow_symlinks=False)
                    except OSError:
                        entries.append(
                            BrowserEntry(
                                name=item.name,
                                path=item_path,
                                is_dir=False,
                                is_symlink=False,
                                is_protected=is_protected_system_path(item_path),
                                permission_denied=True,
                                logical_bytes=0,
                                allocated_bytes=0,
                                file_type="Kein Zugriff",
                                mtime=0.0,
                                size_known=False,
                            )
                        )
                        continue

                    mode = st.st_mode
                    if is_link or stat.S_ISLNK(mode):
                        try:
                            target = os.readlink(item_path)
                            ftype = f"Symlink → {target}"
                        except OSError:
                            ftype = "Symlink"
                        logical, allocated = compute_allocated_bytes(st)
                        entries.append(
                            BrowserEntry(
                                name=item.name,
                                path=item_path,
                                is_dir=False,
                                is_symlink=True,
                                is_protected=is_protected_system_path(item_path),
                                permission_denied=False,
                                logical_bytes=logical,
                                allocated_bytes=allocated,
                                file_type=ftype,
                                mtime=float(st.st_mtime),
                                size_known=True,
                            )
                        )
                    elif stat.S_ISDIR(mode):
                        cached = self.dir_sizes_cache.get(item_path)
                        if cached is not None:
                            log_b, alloc_b = cached
                            known = True
                        else:
                            log_b, alloc_b = 0, 0
                            known = False
                        entries.append(
                            BrowserEntry(
                                name=item.name,
                                path=item_path,
                                is_dir=True,
                                is_symlink=False,
                                is_protected=is_protected_system_path(item_path),
                                permission_denied=False,
                                logical_bytes=log_b,
                                allocated_bytes=alloc_b,
                                file_type="Ordner",
                                mtime=float(st.st_mtime),
                                size_known=known,
                            )
                        )
                    elif stat.S_ISREG(mode):
                        log_b, alloc_b = compute_allocated_bytes(st)
                        _, ftype = categorize_file(item_path, item.name)
                        entries.append(
                            BrowserEntry(
                                name=item.name,
                                path=item_path,
                                is_dir=False,
                                is_symlink=False,
                                is_protected=is_protected_system_path(item_path),
                                permission_denied=False,
                                logical_bytes=log_b,
                                allocated_bytes=alloc_b,
                                file_type=ftype,
                                mtime=float(st.st_mtime),
                                size_known=True,
                            )
                        )
                    else:
                        entries.append(
                            BrowserEntry(
                                name=item.name,
                                path=item_path,
                                is_dir=False,
                                is_symlink=False,
                                is_protected=True,
                                permission_denied=False,
                                logical_bytes=0,
                                allocated_bytes=0,
                                file_type="Spezialdatei",
                                mtime=float(st.st_mtime),
                                size_known=True,
                            )
                        )
        except PermissionError:
            return norm, is_prot, f"Keine Leseberechtigung für Verzeichnis: {norm}", []
        except OSError as exc:
            return norm, is_prot, f"Verzeichnis konnte nicht geöffnet werden ({norm}): {exc}", []

        entries = self.sort_entries(entries, sort_by=sort_by, descending=descending)
        return norm, is_prot, None, entries

    @staticmethod
    def sort_entries(
        entries: list[BrowserEntry], sort_by: str = "size", descending: bool = True
    ) -> list[BrowserEntry]:
        if sort_by == "name":
            return sorted(entries, key=lambda e: (not e.is_dir, e.name.lower()), reverse=not descending)
        if sort_by == "type":
            return sorted(entries, key=lambda e: (e.file_type.lower(), e.name.lower()), reverse=not descending)
        if sort_by == "mtime":
            return sorted(entries, key=lambda e: (e.mtime, e.allocated_bytes), reverse=descending)
        # "size": known sizes highest first; unmeasured folders stay visible in alphabetical group
        if descending:
            return sorted(
                entries,
                key=lambda e: (
                    1 if e.size_known else 0,
                    e.allocated_bytes,
                    e.logical_bytes,
                    1 if e.is_dir else 0,
                    e.name.lower(),
                ),
                reverse=True,
            )
        return sorted(entries, key=lambda e: (e.allocated_bytes, e.name.lower()))

    def measure_subfolders_sync(
        self,
        dir_path: str | Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict[str, tuple[int, int]]:
        """Measure recursive sizes for immediate subdirectories of `dir_path` safely."""
        norm = os.path.normpath(os.path.abspath(str(dir_path)))
        if is_virtual_fs_path(norm):
            return {}

        computed: dict[str, tuple[int, int]] = {}
        try:
            with os.scandir(norm) as it:
                children = [
                    e.path
                    for e in it
                    if not e.is_symlink() and e.is_dir(follow_symlinks=False) and not is_virtual_fs_path(e.path)
                ]
        except OSError:
            return {}

        for child in children:
            if cancel_event is not None and cancel_event.is_set():
                break
            res = self._analyzer.scan_sync(
                child,
                cancel_event=cancel_event,
                cross_mounts=False,
                top_limit=10,
            )
            val = (res.total_logical_bytes, res.total_allocated_bytes)
            computed[child] = val
            self.dir_sizes_cache[child] = val
        return computed
