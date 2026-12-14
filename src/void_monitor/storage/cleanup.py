"""Targeted Linux storage cleanup discovery & strictly guarded single-item deletion."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import threading
from pathlib import Path
from typing import Optional, Sequence

from void_monitor.formatting import format_bytes
from void_monitor.models import ActionResult
from void_monitor.storage.analyzer import (
    PROTECTED_SYSTEM_DIRS,
    compute_allocated_bytes,
    is_virtual_fs_path,
)
from void_monitor.storage.models import CleanupCandidate

_TMP_PROTECTED_PREFIXES = (
    ".X11-unix",
    ".XIM-unix",
    ".ICE-unix",
    ".font-unix",
    ".Test-unix",
    "systemd-private-",
    "ssh-",
    "tmux-",
    "dbus-",
    "pulse-",
    "void_",
)

_DOWNLOAD_HOG_EXTS = frozenset(
    {
        ".iso",
        ".img",
        ".deb",
        ".rpm",
        ".appimage",
        ".flatpak",
        ".zip",
        ".tar.gz",
        ".tar.xz",
        ".tar.bz2",
        ".tgz",
        ".7z",
        ".rar",
    }
)


def _measure_tree_safe(path: Path, cancel_event: Optional[threading.Event] = None) -> tuple[int, int, int, float]:
    """Measure (logical_bytes, allocated_bytes, file_count, newest_mtime) without following symlinks."""
    try:
        st = os.lstat(path)
    except OSError:
        return (0, 0, 0, 0.0)

    if stat.S_ISLNK(st.st_mode):
        return (0, 0, 0, float(st.st_mtime))
    if stat.S_ISREG(st.st_mode):
        log_b, alloc_b = compute_allocated_bytes(st)
        return (log_b, alloc_b, 1, float(st.st_mtime))
    if not stat.S_ISDIR(st.st_mode):
        return (0, 0, 0, float(st.st_mtime))

    log_sum = 0
    alloc_sum = 0
    files = 0
    newest = float(st.st_mtime)
    root_dev = st.st_dev
    stack = [str(path)]

    while stack:
        if cancel_event is not None and cancel_event.is_set():
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for item in it:
                    try:
                        if item.is_symlink():
                            continue
                        ist = item.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(ist.st_mode):
                        if ist.st_dev == root_dev and not is_virtual_fs_path(item.path):
                            stack.append(item.path)
                    elif stat.S_ISREG(ist.st_mode):
                        lb, ab = compute_allocated_bytes(ist)
                        log_sum += lb
                        alloc_sum += ab
                        files += 1
                        if ist.st_mtime > newest:
                            newest = float(ist.st_mtime)
        except OSError:
            continue
    return (log_sum, alloc_sum, files, newest)


def _installed_flatpak_ids() -> Optional[set[str]]:
    """Return installed Flatpak app IDs or None if flatpak is unavailable/failed."""
    fb = shutil.which("flatpak")
    if not fb:
        return None
    try:
        proc = subprocess.run(
            [fb, "list", "--app", "--columns=application"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    except Exception:
        return None


def _default_allowed_cleanup_roots(home_dir: Optional[Path] = None) -> tuple[Path, ...]:
    home = (home_dir or Path.home()).resolve()
    return (
        home / ".cache",
        home / ".local" / "share" / "Trash" / "files",
        home / ".var" / "app",
        home / "Downloads",
        home / ".local" / "state",
        home,
        Path("/tmp"),
        Path("/var/tmp"),
        Path("/var/log"),
    )


def is_safe_cleanup_target(
    target_path: str | Path,
    allowed_roots: Optional[Sequence[Path]] = None,
    home_dir: Optional[Path] = None,
) -> tuple[bool, str]:
    """Strictly verify that `target_path` is an identifiable non-system cleanup item."""
    raw = str(target_path)
    if not raw or not os.path.isabs(raw):
        return False, "Nur absolute Zielpfade sind für Bereinigungen erlaubt."

    norm = os.path.normpath(raw)
    if norm == "/":
        return False, "Systemwurzel '/' ist absolut geschützt."

    home = (home_dir or Path.home()).resolve()
    if Path(norm) == home or norm in {"/home", "/tmp", "/var/tmp", "/var/log"}:
        return False, f"Basisverzeichnis '{norm}' darf nicht pauschal gelöscht werden."

    # Reject root containers like ~/.cache, ~/Downloads, ~/.local/share/Trash themselves
    protected_home_containers = {
        str(home / ".cache"),
        str(home / "Downloads"),
        str(home / ".local"),
        str(home / ".local" / "share"),
        str(home / ".local" / "share" / "Trash"),
        str(home / ".local" / "share" / "Trash" / "files"),
        str(home / ".var"),
        str(home / ".var" / "app"),
        str(home / ".config"),
    }
    if norm in protected_home_containers:
        return False, f"Übergeordneter Benutzerordner '{norm}' ist geschützt."

    p = Path(norm)
    probe = os.path.dirname(norm) or "/"
    while probe and probe not in {"/", "/tmp", "/var/tmp", "/home"}:
        if os.path.islink(probe):
            return False, f"Symlink im Elternpfad '{probe}' ist für Bereinigungen gesperrt."
        nxt = os.path.dirname(probe)
        if nxt == probe:
            break
        probe = nxt

    try:
        st = os.lstat(p)
        resolved_parent = p.parent.resolve(strict=True)
    except OSError as exc:
        return False, f"Ziel existiert nicht oder ist unzugänglich: {exc}"

    resolved_view = str(resolved_parent / p.name)
    for candidate_path in (norm, resolved_view):
        if Path(candidate_path) == home or candidate_path in {"/", "/home", "/tmp", "/var/tmp", "/var/log"}:
            return False, f"Basisverzeichnis '{candidate_path}' darf nicht pauschal gelöscht werden."
        if candidate_path in protected_home_containers:
            return False, f"Übergeordneter Benutzerordner '{candidate_path}' ist geschützt."
        for sys_dir in PROTECTED_SYSTEM_DIRS:
            if sys_dir == "/var":
                if candidate_path.startswith("/var/") and not candidate_path.startswith(("/var/tmp/", "/var/log/")):
                    return False, f"Systemverzeichnis '{candidate_path}' ist geschützt."
            elif candidate_path == sys_dir or candidate_path.startswith(sys_dir + "/"):
                return False, f"Systemverzeichnis '{candidate_path}' ist absolut geschützt."

    # Verify target parent resides within an explicit allowed cleanup root
    roots = tuple(r.resolve() for r in (allowed_roots if allowed_roots is not None else _default_allowed_cleanup_roots(home)))
    in_allowed = False
    for r in roots:
        if resolved_parent == r or (r != home and r in resolved_parent.parents):
            # Home itself is only allowed for top-level ~/.xsession-errors* files
            if r == home and not p.name.startswith(".xsession-errors"):
                continue
            # /var/log only allows individual rotated archives, never live active logs or subdirs
            if r == Path("/var/log") and (
                stat.S_ISDIR(st.st_mode) or not p.name.endswith((".gz", ".1", ".old"))
            ):
                continue
            in_allowed = True
            break

    if not in_allowed:
        return False, f"Pfad '{norm}' liegt außerhalb zulässiger Bereinigungsbereiche."

    if norm.startswith(("/tmp/", "/var/tmp/")):
        if st.st_uid != os.geteuid() and os.geteuid() != 0:
            return False, f"Fremde temporäre Datei '{norm}' gehört einem anderen Benutzer."

    if not os.access(resolved_parent, os.W_OK | os.X_OK):
        return False, f"Keine Schreibberechtigung im Verzeichnis '{resolved_parent}'."

    return True, ""


def delete_cleanup_candidate(
    candidate: CleanupCandidate,
    allowed_roots: Optional[Sequence[Path]] = None,
    home_dir: Optional[Path] = None,
) -> ActionResult:
    """Safely delete one confirmed cleanup target in pure Python without following symlinks."""
    ok, reason = is_safe_cleanup_target(
        candidate.path, allowed_roots=allowed_roots, home_dir=home_dir
    )
    if not ok:
        return ActionResult(ok=False, message=reason)

    target = Path(os.path.normpath(candidate.path))
    freed_bytes = 0
    removed_files = 0

    try:
        st = os.lstat(target)
        if stat.S_ISLNK(st.st_mode) or stat.S_ISREG(st.st_mode):
            _, alloc_b = compute_allocated_bytes(st)
            target.unlink()
            return ActionResult(
                ok=True,
                message=f"Gelöscht: {candidate.name} ({format_bytes(alloc_b, 1)} freigegeben).",
            )

        if stat.S_ISDIR(st.st_mode):
            # Iterative post-order directory deletion: never follow symlinks!
            stack: list[tuple[str, bool]] = [(str(target), False)]
            while stack:
                cur_dir, visited = stack.pop()
                if not visited:
                    subdirs: list[str] = []
                    with os.scandir(cur_dir) as it:
                        for item in it:
                            if item.is_symlink():
                                os.unlink(item.path)
                                continue
                            ist = item.stat(follow_symlinks=False)
                            if stat.S_ISDIR(ist.st_mode):
                                subdirs.append(item.path)
                            else:
                                _, ab = compute_allocated_bytes(ist)
                                os.unlink(item.path)
                                freed_bytes += ab
                                removed_files += 1
                    stack.append((cur_dir, True))
                    for sd in subdirs:
                        stack.append((sd, False))
                else:
                    os.rmdir(cur_dir)

            return ActionResult(
                ok=True,
                message=(
                    f"Bereinigt: {candidate.name} — {removed_files} Dateien gelöscht, "
                    f"{format_bytes(freed_bytes, 1)} freigegeben."
                ),
            )
    except PermissionError:
        return ActionResult(
            ok=False,
            message=f"Berechtigungsfehler beim Löschen von '{candidate.path}'.",
        )
    except OSError as exc:
        return ActionResult(
            ok=False,
            message=f"Löschen fehlgeschlagen ({candidate.path}): {exc}",
        )

    return ActionResult(ok=False, message=f"Nicht unterstützter Dateityp: {candidate.path}")


class CleanupScanner:
    """Identifies concrete, reviewable storage cleanup candidates without auto-deletion."""

    def scan_sync(
        self,
        home_dir: Optional[Path] = None,
        tmp_dirs: tuple[Path, ...] = (Path("/tmp"), Path("/var/tmp")),
        cancel_event: Optional[threading.Event] = None,
    ) -> list[CleanupCandidate]:
        home = (home_dir or Path.home()).resolve()
        euid = os.geteuid()
        candidates: list[CleanupCandidate] = []

        # 1. Benutzer-Caches (~/.cache/<subdir>, >= 64 KB)
        cache_root = home / ".cache"
        if cache_root.is_dir():
            try:
                with os.scandir(cache_root) as it:
                    for item in it:
                        if cancel_event is not None and cancel_event.is_set():
                            return candidates
                        if item.is_symlink():
                            continue
                        p = Path(item.path)
                        log_b, alloc_b, cnt, mt = _measure_tree_safe(p, cancel_event)
                        if alloc_b >= 64 * 1024:
                            candidates.append(
                                CleanupCandidate(
                                    candidate_id=f"cache:{item.name}",
                                    category="Benutzer-Cache",
                                    name=item.name,
                                    path=str(p),
                                    logical_bytes=log_b,
                                    allocated_bytes=alloc_b,
                                    item_count=cnt,
                                    mtime=mt,
                                    writable=os.access(cache_root, os.W_OK | os.X_OK),
                                    reason="Anwendungs-Cache (~/.cache)",
                                )
                            )
            except OSError:
                pass

        # 2. Temporäre Dateien (/tmp, /var/tmp) — nur eigene UID, keine aktiven Sockets/Locks
        for tdir in tmp_dirs:
            if not tdir.is_dir():
                continue
            try:
                with os.scandir(tdir) as it:
                    for item in it:
                        if cancel_event is not None and cancel_event.is_set():
                            return candidates
                        if item.is_symlink() or item.name.startswith(_TMP_PROTECTED_PREFIXES):
                            continue
                        try:
                            st = item.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if st.st_uid != euid:
                            continue
                        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                            continue
                        p = Path(item.path)
                        log_b, alloc_b, cnt, mt = _measure_tree_safe(p, cancel_event)
                        if alloc_b >= 64 * 1024 or item.name.endswith((".tmp", ".bak", ".log")):
                            candidates.append(
                                CleanupCandidate(
                                    candidate_id=f"tmp:{p}",
                                    category="Temporäre Dateien",
                                    name=item.name,
                                    path=str(p),
                                    logical_bytes=log_b,
                                    allocated_bytes=alloc_b,
                                    item_count=cnt,
                                    mtime=mt,
                                    writable=os.access(tdir, os.W_OK | os.X_OK),
                                    reason=f"Temporäres Element in {tdir} (eigener Benutzer)",
                                )
                            )
            except OSError:
                pass

        # 3a. Papierkorb (~/.local/share/Trash/files)
        trash_files = home / ".local" / "share" / "Trash" / "files"
        if trash_files.is_dir():
            try:
                with os.scandir(trash_files) as it:
                    for item in it:
                        if item.is_symlink():
                            continue
                        p = Path(item.path)
                        log_b, alloc_b, cnt, mt = _measure_tree_safe(p, cancel_event)
                        if alloc_b > 0 or cnt > 0:
                            candidates.append(
                                CleanupCandidate(
                                    candidate_id=f"trash:{item.name}",
                                    category="Alte Anwendungsreste",
                                    name=f"Papierkorb: {item.name}",
                                    path=str(p),
                                    logical_bytes=log_b,
                                    allocated_bytes=alloc_b,
                                    item_count=cnt,
                                    mtime=mt,
                                    writable=os.access(trash_files, os.W_OK | os.X_OK),
                                    reason="Gelöschtes Element im Papierkorb",
                                )
                            )
            except OSError:
                pass

        # 3b. Eindeutig verwaiste Flatpak-Datenordner (~/.var/app/<app_id> ohne installierte App)
        var_app = home / ".var" / "app"
        installed_fp = _installed_flatpak_ids() if var_app.is_dir() else None
        if installed_fp is not None and var_app.is_dir():
            try:
                with os.scandir(var_app) as it:
                    for item in it:
                        if item.is_symlink() or not item.is_dir(follow_symlinks=False):
                            continue
                        if item.name not in installed_fp:
                            p = Path(item.path)
                            log_b, alloc_b, cnt, mt = _measure_tree_safe(p, cancel_event)
                            if alloc_b >= 1024 * 1024:
                                candidates.append(
                                    CleanupCandidate(
                                        candidate_id=f"flatpak_leftover:{item.name}",
                                        category="Alte Anwendungsreste",
                                        name=item.name,
                                        path=str(p),
                                        logical_bytes=log_b,
                                        allocated_bytes=alloc_b,
                                        item_count=cnt,
                                        mtime=mt,
                                        writable=os.access(var_app, os.W_OK | os.X_OK),
                                        reason="Verwaister Flatpak-Datenordner (App nicht installiert)",
                                    )
                                )
            except OSError:
                pass

        # 4. Große Logdateien (~/.xsession-errors*, ~/.local/state/**/*.log, /var/log/*.gz|.1)
        for xs in home.glob(".xsession-errors*"):
            if xs.is_file() and not xs.is_symlink():
                try:
                    st = xs.stat()
                    lb, ab = compute_allocated_bytes(st)
                    if ab >= 1024 * 1024:
                        candidates.append(
                            CleanupCandidate(
                                candidate_id=f"log:{xs}",
                                category="Große Logdateien",
                                name=xs.name,
                                path=str(xs),
                                logical_bytes=lb,
                                allocated_bytes=ab,
                                item_count=1,
                                mtime=float(st.st_mtime),
                                writable=os.access(home, os.W_OK | os.X_OK),
                                reason="Großes X-Session-Fehlerprotokoll",
                            )
                        )
                except OSError:
                    pass

        var_log = Path("/var/log")
        if var_log.is_dir():
            try:
                with os.scandir(var_log) as it:
                    for item in it:
                        if item.is_symlink() or not item.name.endswith((".gz", ".1", ".old")):
                            continue
                        try:
                            st = item.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        lb, ab = compute_allocated_bytes(st)
                        if ab >= 5 * 1024 * 1024:
                            candidates.append(
                                CleanupCandidate(
                                    candidate_id=f"syslog:{item.name}",
                                    category="Große Logdateien",
                                    name=item.name,
                                    path=item.path,
                                    logical_bytes=lb,
                                    allocated_bytes=ab,
                                    item_count=1,
                                    mtime=float(st.st_mtime),
                                    writable=os.access(var_log, os.W_OK | os.X_OK) and os.access(item.path, os.W_OK),
                                    reason="Rotiertes System-Logarchiv in /var/log",
                                )
                            )
            except OSError:
                pass

        # 5. Große / Installer-Downloads (~/Downloads/<file>)
        dl_dir = home / "Downloads"
        if dl_dir.is_dir():
            try:
                with os.scandir(dl_dir) as it:
                    for item in it:
                        if cancel_event is not None and cancel_event.is_set():
                            return candidates
                        if item.is_symlink() or not item.is_file(follow_symlinks=False):
                            continue
                        try:
                            st = item.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        lb, ab = compute_allocated_bytes(st)
                        lower = item.name.lower()
                        is_pkg_or_iso = any(lower.endswith(ext) for ext in _DOWNLOAD_HOG_EXTS)
                        if ab >= 25 * 1024 * 1024 or (is_pkg_or_iso and ab >= 1024 * 1024):
                            candidates.append(
                                CleanupCandidate(
                                    candidate_id=f"download:{item.name}",
                                    category="Downloads",
                                    name=item.name,
                                    path=item.path,
                                    logical_bytes=lb,
                                    allocated_bytes=ab,
                                    item_count=1,
                                    mtime=float(st.st_mtime),
                                    writable=os.access(dl_dir, os.W_OK | os.X_OK),
                                    reason="Große Download-Datei / Installationspaket",
                                )
                            )
            except OSError:
                pass

        candidates.sort(key=lambda c: (c.allocated_bytes, c.logical_bytes, c.name.lower()), reverse=True)
        return candidates
