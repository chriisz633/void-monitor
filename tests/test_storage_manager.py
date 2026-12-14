"""Automated unit, security, accuracy, and Textual UI tests for the VOID Storage Manager."""

from __future__ import annotations

import ast
import asyncio
import os
import stat
import threading
import time
from pathlib import Path

import pytest
from textual.widgets import Button, Checkbox, DataTable, Input

from void_monitor.storage.analyzer import (
    StorageAnalyzer,
    categorize_file,
    compute_allocated_bytes,
    is_protected_system_path,
    is_virtual_fs_path,
    sort_dir_entries,
    sort_file_entries,
)
from void_monitor.storage.browser import DirectoryBrowser
from void_monitor.storage.cleanup import (
    CleanupScanner,
    delete_cleanup_candidate,
    is_safe_cleanup_target,
)
from void_monitor.storage.drives import list_drives
from void_monitor.storage.file_actions import (
    copy_path_to_clipboard,
    delete_user_path,
    is_safe_user_delete_target,
    open_file_external,
    reveal_in_file_manager,
)
from void_monitor.storage.models import CleanupCandidate, InstalledPackage, STORAGE_CATEGORIES
from void_monitor.storage.packages import (
    SoftwareManager,
    parse_apt_dry_run_removals,
    parse_dnf_dry_run_removals,
    parse_dpkg_output,
    parse_flatpak_output,
    parse_human_size,
    parse_pacman_output,
    parse_rpm_output,
    parse_snap_output,
    sort_packages,
    validate_package_id,
)
from void_monitor.ui.app import VoidMonitorApp
from void_monitor.ui.storage_screen import (
    CleanupConfirmModal,
    FileDeleteConfirmModal,
    PackageUninstallModal,
    StorageDetailInspector,
    StorageManagerScreen,
)
from void_monitor.ui.widgets.treemap import StorageTreemap, TreemapItem, compute_treemap_rects


def _write_sized(path: Path, size_bytes: int, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"X" * size_bytes)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_storage_analyzer_categories_sizes_sparse_and_sorting(tmp_path: Path) -> None:
    """Verify recursive folder totals, all 9 categories, logical vs allocated sparse size, and 4 sorts."""
    now = time.time()
    _write_sized(tmp_path / "docs" / "report.pdf", 8192, now - 500)
    _write_sized(tmp_path / "media" / "pic.png", 12288, now - 400)
    _write_sized(tmp_path / "media" / "movie.mkv", 32768, now - 300)
    _write_sized(tmp_path / "audio" / "track.flac", 16384, now - 200)
    _write_sized(tmp_path / "backups" / "data.tar.gz", 20480, now - 100)
    _write_sized(tmp_path / "code" / "main.py", 4096, now - 50)
    _write_sized(tmp_path / ".cache" / "app" / "blob.bin", 24576, now - 40)
    _write_sized(tmp_path / "apps" / "tool.AppImage", 10240, now - 30)
    _write_sized(tmp_path / "misc" / "blob.unknownext", 6144, now - 20)

    # Sparse file: logical = 8 MiB, allocated = 0 blocks (or tiny compared to 8 MiB)
    sparse = tmp_path / "misc" / "disk_sparse.raw"
    sparse.parent.mkdir(parents=True, exist_ok=True)
    with sparse.open("wb") as fh:
        fh.truncate(8 * 1024 * 1024)
    st_sparse = os.lstat(sparse)
    logic_sp, alloc_sp = compute_allocated_bytes(st_sparse)
    assert logic_sp == 8 * 1024 * 1024
    assert alloc_sp < logic_sp

    res = StorageAnalyzer().scan_sync(tmp_path)
    assert res.completed is True
    assert res.cancelled is False
    assert res.scanned_files == 10
    assert res.total_logical_bytes >= 8 * 1024 * 1024
    assert res.total_allocated_bytes < res.total_logical_bytes

    # Every one of the 9 categories must exist and non-empty categories carry positive counts
    assert set(res.categories.keys()) == {cid for cid, _ in STORAGE_CATEGORIES}
    for cid in ("documents", "images", "videos", "music", "archives", "development", "cache_temp", "applications", "other"):
        assert res.categories[cid].file_count >= 1
        assert res.categories[cid].logical_bytes > 0

    cat_sum = sum(cs.allocated_bytes for cs in res.categories.values())
    assert cat_sum == res.total_allocated_bytes

    # Folder aggregation accuracy: "media" = pic.png (12288) + movie.mkv (32768) = 45056 logical
    media_dir = next(d for d in res.top_dirs if d.name == "media")
    assert media_dir.logical_bytes == 12288 + 32768
    assert media_dir.file_count == 2

    # Sorting modes
    by_size = sort_file_entries(res.top_files, "size", descending=True)
    assert [f.allocated_bytes for f in by_size] == sorted([f.allocated_bytes for f in by_size], reverse=True)

    by_type = sort_file_entries(res.top_files, "type", descending=True)
    assert [f.file_type.lower() for f in by_type] == sorted(f.file_type.lower() for f in by_type)

    by_loc = sort_file_entries(res.top_files, "location", descending=True)
    assert [(f.parent_dir.lower(), f.name.lower()) for f in by_loc] == sorted(
        (f.parent_dir.lower(), f.name.lower()) for f in by_loc
    )

    by_mtime = sort_file_entries(res.top_files, "mtime", descending=True)
    assert [f.mtime for f in by_mtime] == sorted([f.mtime for f in by_mtime], reverse=True)


def test_storage_analyzer_symlink_loops_hardlinks_and_virtual_guards(tmp_path: Path) -> None:
    """Ensure symlink cycles never loop, hardlinks count once, and virtual FS dirs are rejected."""
    assert is_virtual_fs_path("/proc")
    assert is_virtual_fs_path("/sys/class/block")
    assert is_virtual_fs_path("/dev/pts")
    assert is_protected_system_path("/etc")
    assert is_protected_system_path("/usr/bin")

    scan_root = tmp_path / "scan_root"
    sub = scan_root / "sub"
    sub.mkdir(parents=True)

    orig = _write_sized(sub / "original.bin", 65536)
    # Hardlink to same inode: must be counted only once
    os.link(orig, sub / "hardlink.bin")

    # Outside big file referenced by symlink: must NOT be counted
    outside = _write_sized(tmp_path / "outside_512k.bin", 512 * 1024)
    os.symlink(outside, sub / "link_to_outside.bin")
    # Cyclic directory symlink pointing to ancestor
    os.symlink(scan_root, sub / "loop_back")

    res = StorageAnalyzer().scan_sync(scan_root)
    assert res.completed is True
    assert res.scanned_files == 1  # original + hardlink = 1 unique inode
    assert res.total_logical_bytes == 65536
    assert res.skipped_symlinks == 2

    # Direct virtual FS root is skipped immediately
    vres = StorageAnalyzer().scan_sync("/proc")
    assert vres.scanned_files == 0
    assert vres.skipped_mounts >= 1


def test_storage_analyzer_permission_errors_and_cancellation(tmp_path: Path) -> None:
    """Permission errors must never abort scans; cancel_event stops scans cleanly mid-flight."""
    readable = tmp_path / "readable"
    for i in range(40):
        _write_sized(readable / f"f{i:02d}.txt", 4096)

    locked = tmp_path / "locked_dir"
    _write_sized(locked / "secret.bin", 8192)
    os.chmod(locked, 0o000)
    try:
        if os.geteuid() != 0:
            res = StorageAnalyzer().scan_sync(tmp_path)
            assert res.completed is True
            assert res.permission_errors >= 1
            assert res.scanned_files >= 40
    finally:
        os.chmod(locked, stat.S_IRWXU)

    # Pre-cancelled event stops before descending
    ev = threading.Event()
    ev.set()
    res_pre = StorageAnalyzer().scan_sync(tmp_path, cancel_event=ev)
    assert res_pre.cancelled is True
    assert res_pre.completed is False

    # Mid-scan cancel inside progress_cb (set progress_interval=0.0 so callback triggers immediately after dir 1)
    ev_mid = threading.Event()
    sub_many = tmp_path / "many"
    for d in range(8):
        _write_sized(sub_many / f"d{d}" / "a.dat", 4096)

    def _cancel_cb(_p) -> None:
        ev_mid.set()

    res_mid = StorageAnalyzer().scan_sync(
        tmp_path,
        cancel_event=ev_mid,
        progress_cb=_cancel_cb,
        progress_interval=0.0,
    )
    assert res_mid.cancelled is True
    assert res_mid.completed is False


def test_directory_browser_and_drives_overview(tmp_path: Path) -> None:
    """Test drive listing and safe directory browsing with protected badges & symlink guards."""
    drives = list_drives()
    assert len(drives) >= 1
    assert any(d.mountpoint == "/" and d.total_bytes > 0 for d in drives)

    _write_sized(tmp_path / "alpha" / "data.bin", 16384)
    _write_sized(tmp_path / "top.log", 8192)
    os.symlink(tmp_path / "alpha", tmp_path / "sym_alpha")

    browser = DirectoryBrowser()
    measured = browser.measure_subfolders_sync(tmp_path)
    assert str(tmp_path / "alpha") in measured
    assert measured[str(tmp_path / "alpha")][0] == 16384

    norm, is_prot, err, entries = browser.list_directory(tmp_path, sort_by="size")
    assert norm == str(tmp_path.resolve())
    assert err is None
    assert not is_prot

    sym_entry = next(e for e in entries if e.name == "sym_alpha")
    assert sym_entry.is_symlink is True
    assert sym_entry.is_dir is False  # Symlink to dir is NOT treated as traversable folder

    alpha_entry = next(e for e in entries if e.name == "alpha")
    assert alpha_entry.is_dir is True
    assert alpha_entry.size_known is True
    assert alpha_entry.logical_bytes == 16384

    # Protected OS folder flagged clearly
    _, etc_prot, _, _ = browser.list_directory("/etc")
    assert etc_prot is True


@pytest.mark.asyncio
async def test_package_manager_detection_parsers_and_dry_run_consent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify multi-distro parsers, live host listing, dry-run dep checks, and consent gate."""
    # Real host query smoke check
    mgr = SoftwareManager(elevation="none")
    managers, host_pkgs = await mgr.list_installed_packages()
    if mgr.detected_managers():
        assert len(managers) >= 1
        assert len(host_pkgs) >= 1

    # Parsers across APT, RPM, Pacman, Flatpak (comma/UTF-8 sizes), Snap
    dpkg_pkgs = parse_dpkg_output(
        "htop\t3.2.2\t400\tii \tno\n"
        "bash\t5.1\t6000\tii \tyes\n"
        "removed-pkg\t1.0\t100\trc \tno\n"
    )
    assert len(dpkg_pkgs) == 2
    assert dpkg_pkgs[0].raw_id == "htop" and dpkg_pkgs[0].size_bytes == 400 * 1024 and not dpkg_pkgs[0].is_protected
    assert dpkg_pkgs[1].raw_id == "bash" and dpkg_pkgs[1].is_protected

    rpm_pkgs = parse_rpm_output("vim-enhanced\t9.0-1.fc40\t10485760\nsystemd\t255-1.fc40\t5000000\n")
    assert rpm_pkgs[0].manager == "DNF/RPM" and rpm_pkgs[0].size_bytes == 10485760
    assert rpm_pkgs[1].is_protected

    pac_pkgs = parse_pacman_output(
        "Name            : firefox\nVersion         : 130.0-1\nInstalled Size  : 245.50 MiB\nDescription     : Browser\n\n"
    )
    assert len(pac_pkgs) == 1 and pac_pkgs[0].size_bytes == parse_human_size("245.50 MiB")

    fp_pkgs = parse_flatpak_output("com.discordapp.Discord\tDiscord Inc.\t1.0.1\t599,2\xa0MB\tsystem\n")
    assert len(fp_pkgs) == 1
    assert fp_pkgs[0].raw_id == "com.discordapp.Discord"
    assert fp_pkgs[0].installation_scope == "system"
    assert fp_pkgs[0].size_bytes and fp_pkgs[0].size_bytes > 500_000_000

    snap_pkgs = parse_snap_output("Name   Version  Rev  Tracking  Publisher  Notes\nfirefox 130 4800 latest/stable mozilla -\n")
    assert len(snap_pkgs) == 1 and snap_pkgs[0].raw_id == "firefox"

    # Sorting checks
    sorted_pkgs = sort_packages(dpkg_pkgs + fp_pkgs + rpm_pkgs, sort_by="size")
    assert sorted_pkgs[0].raw_id == "com.discordapp.Discord"

    # Dry-run parser checks reverse-dependencies cleanly
    apt_sim = (
        "The following packages will be REMOVED:\n"
        "  file-roller mint-meta-cinnamon zip\n"
        "Remv mint-meta-cinnamon [2023.08]\n"
        "Remv file-roller [3.42]\n"
        "Remv zip [3.0]\n"
    )
    extra_apt = parse_apt_dry_run_removals(apt_sim, "zip")
    assert extra_apt == ["mint-meta-cinnamon", "file-roller"]

    dnf_sim = "Removing:\n zip  x86_64\nRemoving dependent packages:\n file-roller  x86_64\n\nTransaction Summary\n"
    assert parse_dnf_dry_run_removals(dnf_sim, "zip") == ["file-roller"]

    # Dry-run planning & strict refusal when additional_removals unconsented
    async def fake_run(argv: list[str], timeout: float = 20.0):
        if "apt-get" in " ".join(argv) and "-s" in argv:
            return (0, apt_sim, "")
        return (1, "", "unexpected call")

    sm = SoftwareManager(elevation="none")
    sm._apt_get = "/usr/bin/apt-get"
    monkeypatch.setattr(sm, "_run_exec", fake_run)

    zip_pkg = InstalledPackage(name="zip", raw_id="zip", version="3.0", manager="APT/DPKG", size_bytes=1024, status="Installiert")
    plan = await sm.plan_uninstall(zip_pkg)
    assert not plan.hard_blocked
    assert plan.additional_removals == ["mint-meta-cinnamon", "file-roller"]
    assert "autoremove" not in " ".join(plan.command_argv)
    assert "--" in plan.command_argv

    # Must refuse execution unless allow_additional_deps=True!
    refused = await sm.execute_uninstall(plan, allow_additional_deps=False)
    assert not refused.ok
    assert "Zustimmung" in refused.message

    # Protected system package hard-blocked
    sys_pkg = InstalledPackage(name="systemd", raw_id="systemd", version="249", manager="APT/DPKG", size_bytes=1024, status="Installiert", is_protected=True)
    blocked_plan = await sm.plan_uninstall(sys_pkg)
    assert blocked_plan.hard_blocked


@pytest.mark.asyncio
async def test_package_manager_shell_injection_and_ast_safety() -> None:
    """Reject malicious package IDs and prove zero shell=True / os.system usage via AST."""
    bad_inputs = [
        "",
        "  vim",
        "vim; rm -rf /",
        "$(whoami)",
        "`id`",
        "--purge",
        "-y",
        "pkg && cat /etc/shadow",
        "pkg | bash",
        "../../etc/passwd",
        "pkg\nwhoami",
        "pkg\x00evil",
    ]
    sm = SoftwareManager(elevation="none")
    for bad in bad_inputs:
        assert validate_package_id(bad) is None, f"Accepted unsafe package id: {bad!r}"
        fake_pkg = InstalledPackage(name=bad, raw_id=bad, version="1", manager="APT/DPKG", size_bytes=10, status="Installiert")
        plan = await sm.plan_uninstall(fake_pkg)
        assert plan.hard_blocked is True
        assert plan.command_argv == []

    # Valid IDs still pass
    for good in ("htop", "g++", "libstdc++6", "com.discordapp.Discord", "python3.10:amd64"):
        assert validate_package_id(good) == good

    # AST audit across every module in src/void_monitor/storage/
    storage_dir = Path(__file__).resolve().parents[1] / "src" / "void_monitor" / "storage"
    for py_file in storage_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                if isinstance(node.value, ast.Constant) and node.value.value is True:
                    raise AssertionError(f"Forbidden shell=True found in {py_file}")
            if isinstance(node, ast.Attribute) and node.attr in {"system", "popen"}:
                if isinstance(node.value, ast.Name) and node.value.id == "os":
                    raise AssertionError(f"Forbidden os.{node.attr} found in {py_file}")


def test_cleanup_scanner_and_safe_deletion_guards(tmp_path: Path) -> None:
    """System directories & root folders blocked; individual cache item deleted without symlink escape."""
    fake_home = tmp_path / "home"
    cache_dir = fake_home / ".cache"
    target_cache = cache_dir / "old_app_cache"
    _write_sized(target_cache / "chunk1.bin", 90 * 1024)
    _write_sized(target_cache / "sub" / "chunk2.bin", 16 * 1024)

    # Plant a symlink inside target_cache pointing OUTSIDE to sentinel file!
    outside_sentinel = _write_sized(tmp_path / "do_not_delete.txt", 1024)
    os.symlink(outside_sentinel, target_cache / "escape_link")

    dl_dir = fake_home / "Downloads"
    _write_sized(dl_dir / "installer.iso", 2 * 1024 * 1024)

    scanner = CleanupScanner()
    cands = scanner.scan_sync(home_dir=fake_home, tmp_dirs=())
    assert any(c.path == str(target_cache) for c in cands)
    assert any(c.path == str(dl_dir / "installer.iso") for c in cands)

    # Protected targets must ALWAYS be refused
    for forbidden in ("/", "/etc", "/etc/passwd", "/usr/bin", "/boot", str(fake_home), str(cache_dir), str(dl_dir)):
        ok, _ = is_safe_cleanup_target(forbidden, allowed_roots=(cache_dir, dl_dir), home_dir=fake_home)
        assert not ok, f"Unsafe target allowed: {forbidden}"

    # Delete target_cache safely -> removes folder + symlink itself, OUTSIDE sentinel remains intact!
    cand = next(c for c in cands if c.path == str(target_cache))
    res = delete_cleanup_candidate(cand, allowed_roots=(cache_dir, dl_dir), home_dir=fake_home)
    assert res.ok, res.message
    assert not target_cache.exists()
    assert outside_sentinel.exists(), "Symlink target outside cleanup root was touched!"


@pytest.mark.asyncio
async def test_storage_manager_ui_tabs_scan_browser_and_modals(tmp_path: Path) -> None:
    """End-to-end UI test: open Storage Manager via 's', run scan, browse, test modal gates, Esc back."""
    _write_sized(tmp_path / "alpha_folder" / "video.mp4", 64 * 1024)
    _write_sized(tmp_path / "notes.md", 4096)

    app = VoidMonitorApp()
    async with app.run_test(size=(130, 38)) as pilot:
        await asyncio.sleep(0.35)
        await pilot.pause()

        # Open Storage Manager via key 's'
        await pilot.press("s")
        await pilot.pause()
        await asyncio.sleep(0.25)
        await pilot.pause()
        assert isinstance(app.screen, StorageManagerScreen)
        sm_screen = app.screen

        # Tab 1: Drives populated
        drives_tbl = sm_screen.query_one("#drives-table", DataTable)
        assert drives_tbl.row_count >= 1

        # Tab 2: Run real scan on tmp_path
        await pilot.press("2")
        await pilot.pause()
        sm_screen.start_scan(str(tmp_path))
        await asyncio.sleep(0.35)
        await pilot.pause()
        assert sm_screen._scan_result is not None
        assert sm_screen._scan_result.scanned_files == 2
        assert sm_screen.query_one("#analysis-cat-table", DataTable).row_count >= 9

        # Tab 3: Directory Browser on tmp_path + folder measurement
        await pilot.press("3")
        await pilot.pause()
        await sm_screen._load_browser_async(str(tmp_path))
        await sm_screen._measure_browser_sizes_async()
        await pilot.pause()
        browser_tbl = sm_screen.query_one("#browser-table", DataTable)
        assert browser_tbl.row_count >= 2

        # Verify PackageUninstallModal enforces consent checkbox when additional_removals non-empty
        from void_monitor.storage.models import UninstallPlan

        fake_pkg = InstalledPackage("zip", "zip", "3.0", "APT/DPKG", 1024, "Installiert")
        fake_plan = UninstallPlan(
            package=fake_pkg,
            manager="APT/DPKG",
            target_id="zip",
            additional_removals=["file-roller"],
            command_argv=["/usr/bin/apt-get", "remove", "-y", "--", "zip"],
            requires_root=True,
            elevation_method="pkexec",
        )
        modal_result: list[object] = []
        app.push_screen(PackageUninstallModal(fake_plan), callback=modal_result.append)
        await pilot.pause()
        assert isinstance(app.screen, PackageUninstallModal)
        # Try clicking confirm without checking consent -> stays open with error!
        await pilot.click("#confirm-btn")
        await pilot.pause()
        assert isinstance(app.screen, PackageUninstallModal)
        assert "bestätigen" in str(app.screen.query_one("#pkg-modal-error").render())
        await pilot.press("escape")
        await pilot.pause()
        assert modal_result == [None]

        # Verify CleanupConfirmModal renders exact path and cancels cleanly
        cand = CleanupCandidate("c1", "Benutzer-Cache", "dummy", str(tmp_path / "dummy"), 4096, 4096, 1, 0.0, True, "Test")
        clean_res: list[bool] = []
        app.push_screen(CleanupConfirmModal(cand), callback=clean_res.append)
        await pilot.pause()
        assert isinstance(app.screen, CleanupConfirmModal)
        await pilot.press("escape")
        await pilot.pause()
        assert clean_res == [False]

        # Escape on StorageManagerScreen returns cleanly to main VoidMonitorApp dashboard
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, StorageManagerScreen)
        assert app._proc_table.selected_process is not None



def test_user_file_actions_deletion_symlink_and_system_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify isolated file/folder deletion, symlink non-traversal, system blocks, and headless desktop guards."""
    fake_home = tmp_path / "home"
    dl_dir = fake_home / "Downloads"
    folder = dl_dir / "temp_bundle"
    _write_sized(folder / "part1.bin", 24 * 1024)
    _write_sized(folder / "sub" / "part2.bin", 12 * 1024)
    single_file = _write_sized(dl_dir / "old_archive.zip", 16 * 1024)

    # Plant external sentinel referenced via symlink inside `folder`
    sentinel = _write_sized(tmp_path / "keep_me.txt", 2048)
    os.symlink(sentinel, folder / "escape_link")

    # Protected OS paths, home root, top-level XDG roots, relative paths, and VOID codebase itself MUST be rejected
    project_root = Path(__file__).resolve().parents[1]
    forbidden_targets = [
        "/",
        "/home",
        "/tmp",
        "/var/tmp",
        "/etc",
        "/etc/passwd",
        "/usr/bin",
        "/boot",
        "relative/path.txt",
        str(fake_home),
        str(dl_dir),
        str(fake_home / ".ssh") if (fake_home / ".ssh").exists() else str(fake_home),
        str(project_root),
        str(project_root / "pyproject.toml"),
    ]
    for bad in forbidden_targets:
        safe_ok, reason = is_safe_user_delete_target(bad, home_dir=fake_home)
        assert not safe_ok, f"Unsafe target was allowed: {bad!r}"
        assert reason

    # Safe targets succeed cleanly
    ok_file, _ = is_safe_user_delete_target(single_file, home_dir=fake_home)
    ok_dir, _ = is_safe_user_delete_target(folder, home_dir=fake_home)
    assert ok_file and ok_dir

    # Delete folder -> removes tree + symlink itself WITHOUT touching external sentinel
    res_dir, freed_l, freed_a, was_dir = delete_user_path(folder, home_dir=fake_home)
    assert res_dir.ok, res_dir.message
    assert was_dir is True
    assert freed_l >= 36 * 1024
    assert freed_a >= 0
    assert not folder.exists()
    assert sentinel.exists(), "Symlink outside target folder was dereferenced!"

    # Delete standalone file
    res_f, f_l, _f_a, f_dir = delete_user_path(single_file, home_dir=fake_home)
    assert res_f.ok and f_dir is False and f_l == 16 * 1024
    assert not single_file.exists()

    # Clipboard + headless open/reveal checks
    copied: list[str] = []

    class _DummyApp:
        def copy_to_clipboard(self, txt: str) -> None:
            copied.append(txt)

    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    clip_res = copy_path_to_clipboard(_DummyApp(), str(sentinel))
    assert clip_res.ok and copied == [str(sentinel)]

    open_res = open_file_external(str(sentinel))
    rev_res = reveal_in_file_manager(str(sentinel))
    assert not open_res.ok and "Desktop" in open_res.message
    assert not rev_res.ok and "Desktop" in rev_res.message


def test_treemap_geometry_and_proportional_fallback() -> None:
    """Verify non-overlapping 2D treemap subdivision and compact bar fallback on small widgets."""
    items = [
        TreemapItem("0", "huge.iso", 1000, "file", share_pct=50.0, type_badge="DATEI"),
        TreemapItem("1", "big_dir", 500, "dir", share_pct=25.0, type_badge="ORDNER"),
        TreemapItem("2", "medium.bin", 250, "file", share_pct=12.5, type_badge="DATEI"),
        TreemapItem("3", "small.log", 125, "file", share_pct=6.25, type_badge="DATEI"),
        TreemapItem("4", "tiny.txt", 60, "file", share_pct=3.0, type_badge="DATEI"),
    ]
    w, h = 80, 12
    rects = compute_treemap_rects(items, w, h)
    assert len(rects) >= 4
    assert sum(r.w * r.h for r in rects) == w * h

    # Every rect fits strictly within bounds and never overlaps another rect
    for i, r1 in enumerate(rects):
        assert 0 <= r1.x and 0 <= r1.y
        assert r1.x + r1.w <= w and r1.y + r1.h <= h
        assert r1.w >= 4 and r1.h >= 3
        for r2 in rects[i + 1 :]:
            no_overlap = (
                r1.x + r1.w <= r2.x
                or r2.x + r2.w <= r1.x
                or r1.y + r1.h <= r2.y
                or r2.y + r2.h <= r1.y
            )
            assert no_overlap, f"Overlapping rects: {r1} vs {r2}"

    area_by_key = {r.item.key: r.w * r.h for r in rects}
    assert area_by_key["0"] > area_by_key["3"]

    # Compact bar fallback output check
    tm = StorageTreemap(id="probe-tm")
    tm.set_items(items, selected_index=0)
    bar_txt = str(tm._render_compact_bars(38, 4))
    assert "huge.iso" in bar_txt and "█" in bar_txt


@pytest.mark.asyncio
async def test_package_path_attribution_never_treats_normal_files_as_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ensure normal user files/archives NEVER resolve as installed apps while managed paths do."""
    sm = SoftwareManager(elevation="none")
    known = [
        InstalledPackage("Discord (com.discordapp.Discord)", "com.discordapp.Discord", "1.0", "Flatpak", 500_000_000, "Installiert"),
        InstalledPackage("firefox", "firefox", "130.0", "Snap", 250_000_000, "Installiert"),
        InstalledPackage("htop", "htop", "3.2", "APT/DPKG", 400_000, "Installiert", description="Interactive process viewer"),
    ]

    # Normal user files (even installers like .deb or .AppImage) MUST ALWAYS return None
    deb_file = _write_sized(tmp_path / "installer.deb", 4096)
    appimage = _write_sized(tmp_path / "MyTool.AppImage", 8192)
    doc_file = _write_sized(tmp_path / "Downloads" / "notes.pdf", 2048)
    for normal in (str(deb_file), str(appimage), str(doc_file), "/tmp/random/app.bin"):
        assert await sm.resolve_package_for_path(normal, known_packages=known) is None

    # Flatpak & Snap app paths resolve unambiguously
    fp_match = await sm.resolve_package_for_path(
        "/var/lib/flatpak/app/com.discordapp.Discord/current/active/files/bin/discord",
        known_packages=known,
    )
    assert fp_match is not None and fp_match.raw_id == "com.discordapp.Discord"

    snap_match = await sm.resolve_package_for_path(
        "/snap/firefox/4800/usr/lib/firefox/firefox",
        known_packages=known,
    )
    assert snap_match is not None and snap_match.raw_id == "firefox"

    # System binary resolves via dpkg-query -S when verified
    async def fake_exec(argv: list[str], timeout: float = 20.0):
        if "-S" in argv:
            return (0, "htop: /usr/bin/python3\n", "")
        return (1, "", "")

    sm._dpkg_query = "/usr/bin/dpkg-query"
    monkeypatch.setattr(sm, "_run_exec", fake_exec)
    sys_match = await sm.resolve_package_for_path("/usr/bin/python3", known_packages=known)
    assert sys_match is not None and sys_match.raw_id == "htop"


@pytest.mark.asyncio
async def test_storage_analysis_interactive_selection_delete_modal_and_treemap_ui(
    tmp_path: Path,
) -> None:
    """Test interactive selection, live 7-field inspector, Treemap click, summary jump, and isolated file delete."""
    now = time.time()
    big_mkv = _write_sized(tmp_path / "Movies" / "giant_clip.mkv", 180 * 1024, now - 10)
    spec_pdf = _write_sized(tmp_path / "Docs" / "spec.pdf", 96 * 1024, now - 20)
    junk_bin = _write_sized(tmp_path / "tmp_junk.bin", 48 * 1024, now - 30)

    app = VoidMonitorApp()
    async with app.run_test(size=(130, 38)) as pilot:
        await asyncio.sleep(0.25)
        await pilot.press("s")
        await pilot.pause()
        await pilot.press("2")
        await pilot.pause()
        sm_screen = app.screen
        assert isinstance(sm_screen, StorageManagerScreen)

        sm_screen.start_scan(str(tmp_path))
        await asyncio.sleep(0.35)
        await pilot.pause()
        assert sm_screen._scan_result is not None
        assert sm_screen._scan_result.scanned_files == 3

        # Post-scan summary metrics & clickable top chips visible
        summary_strip = sm_screen.query_one("#analysis-summary-strip")
        assert not summary_strip.has_class("hidden")
        status_txt = str(sm_screen.query_one("#scan-status-line").render())
        assert "Dateien: 3" in status_txt and "Ordner:" in status_txt
        assert "giant_clip.mkv" in str(sm_screen.query_one("#btn-largest-file", Button).label)
        assert "Movies" in str(sm_screen.query_one("#btn-largest-dir", Button).label)

        # Live inspector displays all required file fields and hides package DEINSTALLIEREN for normal files
        meta_txt = str(sm_screen.query_one("#an-inspector-meta").render())
        for needle in ("giant_clip.mkv", str(big_mkv), "Belegt", "Dateigröße", "Änderungsdatum", "Zugehöriger Ordner"):
            assert needle in meta_txt, f"Missing inspector field '{needle}' in:\n{meta_txt}"
        assert sm_screen.query_one("#an-btn-uninstall", Button).display is False
        assert sm_screen.query_one("#an-btn-delete", Button).display is True

        # Pressing 'D' on a normal file MUST NEVER treat it as a package or open PackageUninstallModal
        sm_screen.query_one("#analysis-items-table", DataTable).focus()
        await pilot.pause()
        await pilot.press("d")
        await pilot.pause()
        assert isinstance(app.screen, StorageManagerScreen)

        # Clickable largest-dir chip jumps to Top 10 Folders and updates inspector to [ORDNER]
        await pilot.click("#btn-largest-dir")
        await pilot.pause()
        dir_meta = str(sm_screen.query_one("#an-inspector-meta").render())
        assert "[ORDNER]" in dir_meta and "Movies" in dir_meta

        # Clickable largest-file chip returns to Top 10 Files; click 2nd tile in 2D Treemap
        await pilot.click("#btn-largest-file")
        await pilot.pause()
        treemap = sm_screen.query_one("#analysis-treemap", StorageTreemap)
        assert len(treemap._rects) >= 3
        second_rect = next(r for r in treemap._rects if r.index == 1)
        await pilot.click("#analysis-treemap", offset=(second_rect.x + 1, second_rect.y + 1))
        await pilot.pause()
        assert str(spec_pdf) in str(sm_screen.query_one("#an-inspector-meta").render())

        # Select 3rd item (tmp_junk.bin), test copy path & real safe delete via FileDeleteConfirmModal
        items_tbl = sm_screen.query_one("#analysis-items-table", DataTable)
        items_tbl.move_cursor(row=2)
        await pilot.pause()
        assert "tmp_junk.bin" in str(sm_screen.query_one("#an-inspector-meta").render())

        await pilot.click("#an-btn-copy-path")
        await pilot.pause()
        assert "tmp_junk.bin" in str(sm_screen.query_one("#storage-toast").render())

        items_tbl.focus()
        await pilot.pause()
        await pilot.press("delete")
        await pilot.pause()
        assert isinstance(app.screen, FileDeleteConfirmModal)
        modal_body = str(app.screen.query_one(".modal-body").render())
        assert "tmp_junk.bin" in modal_body
        assert str(junk_bin) in modal_body
        assert "Freizugeben" in modal_body

        await pilot.click("#confirm-btn")
        await asyncio.sleep(0.25)
        await pilot.pause()
        assert isinstance(app.screen, StorageManagerScreen)
        assert not junk_bin.exists(), "Confirmed file deletion must remove isolated test file!"
        assert sm_screen._scan_result.scanned_files == 2

        # Folder open action switches cleanly into integrated Dateibrowser tab
        await pilot.click("#an-btn-open-folder")
        await asyncio.sleep(0.15)
        await pilot.pause()
        assert sm_screen._active_tab == "browser"


@pytest.mark.asyncio
async def test_storage_analysis_direct_package_uninstallation_dry_run_and_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify [PAKET] separation inside Storage Analysis and dry-run PackageUninstallModal + protection."""
    _write_sized(tmp_path / "dummy.txt", 4096)
    apt_sim = (
        "The following packages will be REMOVED:\n"
        "  file-roller zip\n"
        "Remv file-roller [3.42]\n"
        "Remv zip [3.0]\n"
    )

    async def fake_run(argv: list[str], timeout: float = 20.0):
        if "-s" in argv and "zip" in argv:
            return (0, apt_sim, "")
        return (1, "", "unexpected")

    app = VoidMonitorApp()
    async with app.run_test(size=(130, 38)) as pilot:
        await asyncio.sleep(0.25)
        await pilot.press("s")
        await pilot.pause()
        await pilot.press("2")
        await pilot.pause()
        sm_screen = app.screen
        assert isinstance(sm_screen, StorageManagerScreen)

        sm_screen._software_mgr._apt_get = "/usr/bin/apt-get"
        monkeypatch.setattr(sm_screen._software_mgr, "_run_exec", fake_run)
        sm_screen._all_packages = [
            InstalledPackage(
                name="zip",
                raw_id="zip",
                version="3.0",
                manager="APT/DPKG",
                size_bytes=512 * 1024,
                status="Installiert",
                description="Archiver for .zip files",
            ),
            InstalledPackage(
                name="systemd",
                raw_id="systemd",
                version="255",
                manager="APT/DPKG",
                size_bytes=8 * 1024 * 1024,
                status="Installiert",
                is_protected=True,
                description="System and service manager",
            ),
        ]
        sm_screen._packages_loaded = True

        sm_screen.start_scan(str(tmp_path))
        await asyncio.sleep(0.35)
        await pilot.pause()

        # Select "Installierte Anwendungen" inside Analysis category list
        cat_tbl = sm_screen.query_one("#analysis-cat-table", DataTable)
        cat_keys = [str(k.value) for k in cat_tbl.rows.keys()]
        pkg_cat_idx = cat_keys.index("installed_apps")
        cat_tbl.move_cursor(row=pkg_cat_idx)
        await pilot.pause()

        # Highlighted systemd (larger first) shows package details & DEINSTALLIEREN [D], never file delete
        sys_meta = str(sm_screen.query_one("#an-inspector-meta").render())
        assert "[INSTALLIERTE ANWENDUNG]" in sys_meta and "systemd" in sys_meta and "APT/DPKG" in sys_meta
        assert sm_screen.query_one("#an-btn-uninstall", Button).display is True
        assert sm_screen.query_one("#an-btn-delete", Button).display is False

        # Protected package dry-run/modal MUST block confirmation button
        items_tbl = sm_screen.query_one("#analysis-items-table", DataTable)
        items_tbl.focus()
        await pilot.pause()
        await pilot.press("d")
        await asyncio.sleep(0.1)
        await pilot.pause()
        assert isinstance(app.screen, PackageUninstallModal)
        assert len(app.screen.query("#confirm-btn")) == 0
        await pilot.press("escape")
        await pilot.pause()

        # Move to non-protected `zip` -> dry-run discovers `file-roller` and requires explicit consent
        items_tbl.move_cursor(row=1)
        await pilot.pause()
        zip_meta = str(sm_screen.query_one("#an-inspector-meta").render())
        assert "zip" in zip_meta and "Archiver for .zip files" in zip_meta

        await pilot.press("d")
        await asyncio.sleep(0.1)
        await pilot.pause()
        assert isinstance(app.screen, PackageUninstallModal)
        assert len(app.screen.query("#confirm-btn")) == 1
        assert "file-roller" in str(app.screen._plan.additional_removals)
        await pilot.press("escape")
        await pilot.pause()


@pytest.mark.asyncio
async def test_storage_manager_responsive_terminal_sizes(tmp_path: Path) -> None:
    """Verify Storage Manager scan, treemap, fallback bar mode, and inspector across 4 terminal sizes."""
    _write_sized(tmp_path / "DirA" / "alpha.mkv", 120 * 1024)
    _write_sized(tmp_path / "DirB" / "beta.pdf", 60 * 1024)

    for size in ((80, 22), (100, 28), (130, 38), (160, 44)):
        app = VoidMonitorApp()
        async with app.run_test(size=size) as pilot:
            await asyncio.sleep(0.2)
            await pilot.press("s")
            await pilot.pause()
            sm_screen = app.screen
            assert isinstance(sm_screen, StorageManagerScreen)

            await pilot.press("2")
            await pilot.pause()
            sm_screen.start_scan(str(tmp_path))
            await asyncio.sleep(0.3)
            await pilot.pause()

            # Cycle view mode to Treemap ('v') and inspect rendered treemap / compact bars
            await pilot.press("v")
            await pilot.pause()
            tm = sm_screen.query_one("#analysis-treemap", StorageTreemap)
            assert tm.size.height >= 2
            rendered_tm = str(tm.render())
            assert "alpha" in rendered_tm

            insp = sm_screen.query_one("#analysis-inspector", StorageDetailInspector)
            assert insp.size.height >= 4

            # Verify no inspector action button overflows right viewport edge at narrow 80x22
            if size == (80, 22):
                for bid in ("#an-btn-open-file", "#an-btn-open-folder", "#an-btn-reveal-fm", "#an-btn-copy-path", "#an-btn-delete"):
                    btn = sm_screen.query_one(bid, Button)
                    assert btn.region.x + btn.region.width <= 79, f"Button {bid} clipped at 80x22: {btn.region}"

            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, StorageManagerScreen)
