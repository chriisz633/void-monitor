"""Safe user-initiated file/folder actions and deletion guards for the VOID Storage Manager."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Optional

from void_monitor.models import ActionResult
from void_monitor.storage.analyzer import PROTECTED_SYSTEM_DIRS, compute_allocated_bytes
from void_monitor.storage.models import ScanResult

_EXTRA_SYSTEM_DIRS: tuple[str, ...] = (
    "/lib32",
    "/libx32",
    "/lost+found",
    "/mnt",
    "/media",
    "/srv",
    "/efi",
    "/cdrom",
    "/timeshift",
)

_PROTECTED_HOME_SUBDIRS: tuple[str, ...] = (
    ".ssh",
    ".gnupg",
    ".config",
    ".local",
    ".local/share",
    ".cache",
    "Desktop",
    "Documents",
    "Downloads",
    "Music",
    "Pictures",
    "Videos",
)

# Directories inside $HOME whose contents must also never be deleted via Storage Manager
_PROTECTED_HOME_TREES: tuple[str, ...] = (".ssh", ".gnupg")


def _void_project_root() -> str:
    """Return the resolved root directory containing this VOID installation."""
    return str(Path(__file__).resolve().parents[3])


def _is_under_tmp(path: str) -> bool:
    return path.startswith("/tmp/") or path.startswith("/var/tmp/")


def is_safe_user_delete_target(
    target_path: str | Path,
    home_dir: Optional[Path] = None,
) -> tuple[bool, str]:
    """Validate strictly that a user-selected file or folder may be deleted safely.

    Blocks system roots, OS/system directories, user's home root and top-level
    special folders, foreign-owned paths, and VOID's own installation directory.
    Never resolves the leaf component so symlinks themselves are checked without
    following into external targets.
    """
    raw = str(target_path) if target_path is not None else ""
    if not raw or "\x00" in raw or "\n" in raw or "\r" in raw:
        return (False, "Ungültiger Pfad abgelehnt.")
    if not os.path.isabs(raw):
        return (False, "Nur absolute Pfade werden zur Löschung akzeptiert.")

    norm = os.path.abspath(raw)
    try:
        st = os.lstat(norm)
    except OSError as exc:
        return (False, f"Element nicht mehr vorhanden oder nicht lesbar: {exc}")

    parent = os.path.dirname(norm) or "/"

    # Reject any symlinked ancestor directory so symlinked parents cannot redirect deletions
    probe = parent
    while probe and probe not in {"/", "/tmp", "/var/tmp", "/home"}:
        if os.path.islink(probe):
            return (
                False,
                f"Symlink im Elternpfad '{probe}' erkannt — Löschen über verknüpfte Elternordner ist gesperrt.",
            )
        next_probe = os.path.dirname(probe)
        if next_probe == probe:
            break
        probe = next_probe

    try:
        real_parent = os.path.realpath(parent)
    except OSError as exc:
        return (False, f"Übergeordneter Ordner nicht auflösbar: {exc}")

    leaf_name = os.path.basename(norm)
    real_norm_view = f"/{leaf_name}" if real_parent == "/" else os.path.join(real_parent, leaf_name)

    for candidate_path in (norm, real_norm_view):
        if candidate_path in {"/", "/home", "/tmp", "/var/tmp"}:
            return (
                False,
                f"Wurzel-/Basisverzeichnis '{candidate_path}' ist geschützt und darf nicht gelöscht werden.",
            )

    # Block OS & system directories (evaluated on both raw normalized path and resolved-parent path)
    all_sys_dirs = PROTECTED_SYSTEM_DIRS + _EXTRA_SYSTEM_DIRS
    for candidate_path in (norm, real_norm_view):
        if _is_under_tmp(candidate_path):
            continue
        for sys_dir in all_sys_dirs:
            if candidate_path == sys_dir or candidate_path.startswith(sys_dir + "/"):
                return (
                    False,
                    f"Systempfad '{candidate_path}' liegt unter dem geschützten Systembereich '{sys_dir}' und bleibt gesperrt.",
                )

    # Block VOID's own application/repo root
    app_root = _void_project_root()
    if app_root not in {"/", "/tmp", "/var/tmp"}:
        for candidate_path in (norm, real_norm_view):
            if candidate_path == app_root or candidate_path.startswith(app_root + "/"):
                return (False, "Das aktive VOID-Programmverzeichnis ist vor Selbstlöschung geschützt.")

    # Block Home root, top-level standard folders themselves, and sensitive key trees (~/.ssh, ~/.gnupg)
    home = os.path.realpath(str(home_dir or Path.home()))
    protected_home_roots = {home} | {f"{home}/{sub}" for sub in _PROTECTED_HOME_SUBDIRS}
    if norm in protected_home_roots or real_norm_view in protected_home_roots:
        return (
            False,
            f"Geschütztes Basisverzeichnis '{real_norm_view}' darf nicht komplett gelöscht werden (nur einzelne Elemente darin).",
        )
    for secret_sub in _PROTECTED_HOME_TREES:
        secret_tree = f"{home}/{secret_sub}"
        for candidate_path in (norm, real_norm_view):
            if candidate_path == secret_tree or candidate_path.startswith(secret_tree + "/"):
                return (
                    False,
                    f"Sicherheitsverzeichnis '{secret_tree}' (Schlüssel/Zertifikate) ist vollständig gesperrt.",
                )

    # Ownership & write permission checks when running non-root
    euid = os.geteuid()
    if euid != 0:
        if st.st_uid != euid:
            return (False, f"Keine Eigentümerrechte für '{os.path.basename(norm)}' (fremder Benutzer/Root).")
        if not os.access(parent, os.W_OK | os.X_OK):
            return (False, f"Fehlende Schreibrechte im übergeordneten Ordner '{parent}'.")
        if stat.S_ISDIR(st.st_mode) and not os.access(norm, os.R_OK | os.W_OK | os.X_OK):
            return (False, f"Fehlende Schreib-/Zugriffsrechte für Ordner '{norm}'.")

    return (True, "")


def delete_user_path(
    target_path: str | Path,
    home_dir: Optional[Path] = None,
) -> tuple[ActionResult, int, int, bool]:
    """Delete one validated file, symlink (unlinked only), or user directory safely.

    Returns ``(ActionResult, freed_logical_bytes, freed_allocated_bytes, was_dir)``.
    Never follows symlinks during recursive traversal and never invokes a shell.
    """
    ok, reason = is_safe_user_delete_target(target_path, home_dir=home_dir)
    if not ok:
        return (ActionResult(ok=False, message=f"Sicherheitsblockade: {reason}"), 0, 0, False)

    norm = os.path.abspath(str(target_path))
    try:
        st = os.lstat(norm)
    except OSError as exc:
        return (ActionResult(ok=False, message=f"Element nicht gefunden: {exc}"), 0, 0, False)

    is_link = stat.S_ISLNK(st.st_mode)
    if is_link or not stat.S_ISDIR(st.st_mode):
        logical, allocated = (0, 0) if is_link else compute_allocated_bytes(st)
        try:
            os.unlink(norm)
            msg = (
                f"Symbolischer Link '{os.path.basename(norm)}' entfernt (Ziel blieb unberührt)."
                if is_link
                else f"Datei '{os.path.basename(norm)}' dauerhaft gelöscht."
            )
            return (
                ActionResult(ok=True, message=msg),
                logical,
                allocated,
                False,
            )
        except OSError as exc:
            return (ActionResult(ok=False, message=f"Löschen fehlgeschlagen: {exc}"), 0, 0, False)

    # Directory: iterative post-order removal with symlink non-traversal
    freed_logical = 0
    freed_allocated = 0
    seen_inodes: set[tuple[int, int]] = set()
    dir_stack: list[tuple[str, bool]] = [(norm, False)]

    try:
        while dir_stack:
            cur_dir, visited = dir_stack.pop()
            if visited:
                os.rmdir(cur_dir)
                continue
            dir_stack.append((cur_dir, True))
            with os.scandir(cur_dir) as it:
                for entry in it:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        try:
                            est = entry.stat(follow_symlinks=False)
                            if est.st_nlink > 1 and not entry.is_symlink():
                                ino = (est.st_dev, est.st_ino)
                                if ino not in seen_inodes:
                                    seen_inodes.add(ino)
                                    l_b, a_b = compute_allocated_bytes(est)
                                    freed_logical += l_b
                                    freed_allocated += a_b
                            else:
                                l_b, a_b = compute_allocated_bytes(est)
                                freed_logical += l_b
                                freed_allocated += a_b
                        except OSError:
                            pass
                        os.unlink(entry.path)
                    else:
                        dir_stack.append((entry.path, False))
    except OSError as exc:
        return (
            ActionResult(
                ok=False,
                message=f"Ordnerlöschung unvollständig/fehlgeschlagen: {exc}",
            ),
            freed_logical,
            freed_allocated,
            True,
        )

    return (
        ActionResult(ok=True, message=f"Ordner '{os.path.basename(norm)}' dauerhaft gelöscht."),
        freed_logical,
        freed_allocated,
        True,
    )


def prune_deleted_from_scan_result(
    res: ScanResult,
    deleted_path: str,
    freed_logical: int,
    freed_allocated: int,
    was_dir: bool,
) -> None:
    """Update cached ScanResult metrics and lists in place after a user-approved deletion."""
    norm = os.path.abspath(deleted_path)
    prefix = norm + os.sep

    def _matches(p: str) -> bool:
        np = os.path.abspath(p)
        return np == norm or (was_dir and np.startswith(prefix))

    removed_category_totals: dict[str, tuple[int, int, int]] = {}
    kept_top_files = []
    for f in res.top_files:
        if _matches(f.path):
            prev = removed_category_totals.get(f.category, (0, 0, 0))
            removed_category_totals[f.category] = (
                prev[0] + f.logical_bytes,
                prev[1] + f.allocated_bytes,
                prev[2] + 1,
            )
        else:
            kept_top_files.append(f)

    # Also catch files that only lived in category_top_files if not in top_files
    seen_top_paths = {os.path.abspath(f.path) for f in res.top_files}
    for cid, flist in list(res.category_top_files.items()):
        kept_cat = []
        for f in flist:
            if _matches(f.path):
                if os.path.abspath(f.path) not in seen_top_paths:
                    prev = removed_category_totals.get(cid, (0, 0, 0))
                    removed_category_totals[cid] = (
                        prev[0] + f.logical_bytes,
                        prev[1] + f.allocated_bytes,
                        prev[2] + 1,
                    )
            else:
                kept_cat.append(f)
        res.category_top_files[cid] = kept_cat

    res.top_files = kept_top_files

    removed_file_count = 0
    kept_dirs = []
    for d in res.top_dirs:
        nd = os.path.abspath(d.path)
        if _matches(nd):
            if nd == norm and was_dir:
                removed_file_count = max(removed_file_count, d.file_count)
            continue
        # If deleted entry lived inside this tracked parent directory, decrement its totals
        if norm.startswith(nd + os.sep) or nd == "/":
            d.logical_bytes = max(0, d.logical_bytes - freed_logical)
            d.allocated_bytes = max(0, d.allocated_bytes - freed_allocated)
            dec_count = removed_category_totals and sum(v[2] for v in removed_category_totals.values()) or 1
            if was_dir and removed_file_count > 0:
                dec_count = removed_file_count
            d.file_count = max(0, d.file_count - dec_count)
        kept_dirs.append(d)
    res.top_dirs = kept_dirs

    res.total_logical_bytes = max(0, res.total_logical_bytes - freed_logical)
    res.total_allocated_bytes = max(0, res.total_allocated_bytes - freed_allocated)
    if was_dir:
        res.scanned_dirs = max(0, res.scanned_dirs - 1)
        if removed_file_count > 0:
            res.scanned_files = max(0, res.scanned_files - removed_file_count)
    else:
        res.scanned_files = max(0, res.scanned_files - 1)

    for cid, (rem_l, rem_a, rem_c) in removed_category_totals.items():
        cs = res.categories.get(cid)
        if cs is not None:
            cs.logical_bytes = max(0, cs.logical_bytes - rem_l)
            cs.allocated_bytes = max(0, cs.allocated_bytes - rem_a)
            cs.file_count = max(0, cs.file_count - rem_c)

    denom = max(1, res.total_allocated_bytes)
    for cs in res.categories.values():
        cs.share_of_used_percent = (cs.allocated_bytes / denom) * 100.0 if res.total_allocated_bytes > 0 else 0.0


def copy_path_to_clipboard(app: object, target_path: str) -> ActionResult:
    """Copy a path via Textual's clipboard (OSC-52) and Wayland/X11 clipboards when available."""
    if not target_path or "\x00" in target_path or "\n" in target_path:
        return ActionResult(ok=False, message="Ungültiger Pfad für Zwischenablage.")

    used_osc52 = False
    copy_fn = getattr(app, "copy_to_clipboard", None)
    if callable(copy_fn):
        try:
            copy_fn(target_path)
            used_osc52 = True
        except Exception:
            pass

    used_sys_clip = False
    try:
        if os.environ.get("WAYLAND_DISPLAY"):
            wl_copy = shutil.which("wl-copy")
            if wl_copy:
                res = subprocess.run(
                    [wl_copy, "--", target_path],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                    check=False,
                )
                used_sys_clip = res.returncode == 0
        if not used_sys_clip and os.environ.get("DISPLAY"):
            xclip = shutil.which("xclip")
            if xclip:
                res = subprocess.run(
                    [xclip, "-selection", "clipboard"],
                    input=target_path.encode("utf-8"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=1.5,
                    check=False,
                )
                used_sys_clip = res.returncode == 0
            else:
                xsel = shutil.which("xsel")
                if xsel:
                    res = subprocess.run(
                        [xsel, "--clipboard", "--input"],
                        input=target_path.encode("utf-8"),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=1.5,
                        check=False,
                    )
                    used_sys_clip = res.returncode == 0
    except Exception:
        pass

    if used_sys_clip or used_osc52:
        return ActionResult(ok=True, message=f"Pfad kopiert: {target_path}")
    return ActionResult(ok=False, message="Zwischenablage nicht verfügbar (kein X11/Wayland/OSC-52).")


def _has_graphical_desktop() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _launch_desktop_opener(target: str) -> tuple[bool, str]:
    xdg_open = shutil.which("xdg-open")
    gio = shutil.which("gio")
    if xdg_open:
        argv = [xdg_open, target]
    elif gio:
        argv = [gio, "open", target]
    else:
        return (False, "Weder 'xdg-open' noch 'gio' ist auf diesem System installiert.")

    try:
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return (True, "")
    except OSError as exc:
        return (False, f"Start fehlgeschlagen: {exc}")


def open_file_external(target_path: str) -> ActionResult:
    """Open a local file or folder in the user's configured desktop application (never shell=True)."""
    if not target_path or "\x00" in target_path or not os.path.lexists(target_path):
        return ActionResult(ok=False, message="Datei existiert nicht mehr auf dem Datenträger.")
    if not _has_graphical_desktop():
        return ActionResult(
            ok=False,
            message="Keine grafische Desktop-Sitzung aktiv — externes Öffnen im reinen Terminal nicht möglich.",
        )
    ok, err = _launch_desktop_opener(os.path.abspath(target_path))
    if not ok:
        return ActionResult(ok=False, message=err)
    return ActionResult(ok=True, message=f"Öffne '{os.path.basename(target_path) or target_path}' extern …")


def reveal_in_file_manager(target_path: str) -> ActionResult:
    """Open the target item (or its containing folder) in the desktop file manager."""
    if not target_path or "\x00" in target_path or not os.path.lexists(target_path):
        return ActionResult(ok=False, message="Zielpfad existiert nicht mehr.")
    if not _has_graphical_desktop():
        return ActionResult(
            ok=False,
            message="Keine grafische Desktop-Sitzung aktiv — Dateimanager kann nicht gestartet werden.",
        )

    norm = os.path.abspath(target_path)
    folder = norm if (os.path.isdir(norm) and not os.path.islink(norm)) else (os.path.dirname(norm) or "/")

    # Prefer DBus FileManager1.ShowItems when target is a file so it highlights the file cleanly
    dbus_send = shutil.which("dbus-send")
    if dbus_send and folder != norm and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        try:
            uri = Path(norm).as_uri()
            res = subprocess.run(
                [
                    dbus_send,
                    "--session",
                    "--dest=org.freedesktop.FileManager1",
                    "--type=method_call",
                    "/org/freedesktop/FileManager1",
                    "org.freedesktop.FileManager1.ShowItems",
                    f"array:string:{uri}",
                    "string:",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                return ActionResult(ok=True, message=f"Im Dateimanager markiert: {os.path.basename(norm)}")
        except Exception:
            pass

    ok, err = _launch_desktop_opener(folder)
    if not ok:
        return ActionResult(ok=False, message=err)
    return ActionResult(ok=True, message=f"Im Dateimanager geöffnet: {folder}")
