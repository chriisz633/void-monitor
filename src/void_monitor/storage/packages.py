"""Native Linux software detection, dry-run dependency planning, and safe uninstallation."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from typing import Optional

from void_monitor.models import ActionResult
from void_monitor.storage.models import InstalledPackage, UninstallPlan

# Strict package identifier allow-list: rejects shell metacharacters, leading '-', '..', whitespace, NUL
SAFE_PACKAGE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9+._:@/-]{0,127}$")
_FORBIDDEN_SUBSTRINGS = ("..", "//", ";", "&", "|", "$", "`", "\\", "'", '"', "(", ")", "<", ">", "\n", "\r", "\x00")

_PROTECTED_BASE_PACKAGES = frozenset(
    {
        "systemd",
        "systemd-sysv",
        "udev",
        "init",
        "base-files",
        "base",
        "bash",
        "dash",
        "coreutils",
        "util-linux",
        "glibc",
        "libc6",
        "libc-bin",
        "sudo",
        "policykit-1",
        "polkitd",
        "polkit",
        "pkexec",
        "dpkg",
        "apt",
        "dnf",
        "rpm",
        "pacman",
        "login",
        "passwd",
        "shadow",
        "mount",
        "procps",
        "python3",
        "python3-minimal",
        "filesystem",
        "void-monitor",
    }
)

_PROTECTED_PREFIXES = (
    "linux-image-",
    "linux-headers-",
    "linux-modules-",
    "grub-",
    "grub2-",
    "org.freedesktop.Platform",
    "org.freedesktop.Sdk",
    "org.gnome.Platform",
    "org.kde.Platform",
)


def validate_package_id(raw_id: str) -> Optional[str]:
    """Validate package/application identifier strictly to prevent command or flag injection."""
    if not isinstance(raw_id, str) or not raw_id:
        return None
    if raw_id != raw_id.strip():
        return None
    if raw_id.startswith("-"):
        return None
    if any(tok in raw_id for tok in _FORBIDDEN_SUBSTRINGS):
        return None
    if not SAFE_PACKAGE_ID_RE.match(raw_id):
        return None
    return raw_id


def is_protected_package_name(name: str) -> bool:
    base = name.split(":", 1)[0]
    if base in _PROTECTED_BASE_PACKAGES or name in _PROTECTED_BASE_PACKAGES:
        return True
    return base.startswith(_PROTECTED_PREFIXES)


def parse_human_size(text: str) -> Optional[int]:
    """Parse localized/ASCII human-readable size strings like '599.2 MB', '599,2\xa0MB', '12.4 MiB'."""
    if not text:
        return None
    cleaned = text.replace("\xa0", " ").replace("?", " ").replace(",", ".").strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(bytes|B|KiB|MiB|GiB|TiB|KB|MB|GB|TB|K|M|G|T)?", cleaned, re.IGNORECASE)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or "B").lower()
    mult = {
        "b": 1,
        "bytes": 1,
        "k": 1024,
        "kb": 1000,
        "kib": 1024,
        "m": 1024**2,
        "mb": 1000**2,
        "mib": 1024**2,
        "g": 1024**3,
        "gb": 1000**3,
        "gib": 1024**3,
        "t": 1024**4,
        "tb": 1000**4,
        "tib": 1024**4,
    }.get(unit, 1)
    return max(0, int(val * mult))


def parse_dpkg_output(stdout: str, manager_label: str = "APT/DPKG") -> list[InstalledPackage]:
    """Parse tab-separated `dpkg-query -W` lines safely."""
    pkgs: list[InstalledPackage] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        pkg_id = parts[0].strip()
        version = parts[1].strip()
        size_kib = parts[2].strip()
        status_abbr = parts[3].strip()
        essential = parts[4].strip().lower() if len(parts) > 4 else ""
        summary = parts[5].strip() if len(parts) > 5 else ""

        if not status_abbr.startswith(("ii", "hi")):
            continue
        size_bytes = int(size_kib) * 1024 if size_kib.isdigit() and int(size_kib) > 0 else None
        status_label = "Installiert (Hold)" if status_abbr.startswith("hi") else "Installiert"
        protected = (essential == "yes") or is_protected_package_name(pkg_id)

        pkgs.append(
            InstalledPackage(
                name=pkg_id,
                raw_id=pkg_id,
                version=version or "N/A",
                manager=manager_label,
                size_bytes=size_bytes,
                status=status_label,
                installation_scope="system",
                is_protected=protected,
                description=summary,
            )
        )
    return pkgs


def parse_rpm_output(stdout: str, manager_label: str = "DNF/RPM") -> list[InstalledPackage]:
    """Parse tab-separated `rpm -qa --queryformat` output."""
    pkgs: list[InstalledPackage] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        pkg_id = parts[0].strip()
        version = parts[1].strip()
        size_raw = parts[2].strip()
        summary = parts[3].strip() if len(parts) > 3 else ""
        size_bytes = int(size_raw) if size_raw.isdigit() and int(size_raw) > 0 else None
        pkgs.append(
            InstalledPackage(
                name=pkg_id,
                raw_id=pkg_id,
                version=version or "N/A",
                manager=manager_label,
                size_bytes=size_bytes,
                status="Installiert",
                installation_scope="system",
                is_protected=is_protected_package_name(pkg_id),
                description=summary,
            )
        )
    return pkgs


def parse_pacman_output(stdout: str) -> list[InstalledPackage]:
    """Parse `pacman -Qi` key-value blocks."""
    pkgs: list[InstalledPackage] = []
    cur: dict[str, str] = {}

    def _flush() -> None:
        if not cur.get("Name"):
            return
        pkg_id = cur["Name"]
        pkgs.append(
            InstalledPackage(
                name=pkg_id,
                raw_id=pkg_id,
                version=cur.get("Version", "N/A"),
                manager="Pacman",
                size_bytes=parse_human_size(cur.get("Installed Size", "")),
                status="Installiert",
                installation_scope="system",
                is_protected=is_protected_package_name(pkg_id),
                description=cur.get("Description", ""),
            )
        )

    for line in stdout.splitlines():
        if not line.strip():
            _flush()
            cur = {}
            continue
        if ":" in line and not line[0].isspace():
            k, v = line.split(":", 1)
            cur[k.strip()] = v.strip()
    _flush()
    return pkgs


def parse_flatpak_output(stdout: str) -> list[InstalledPackage]:
    """Parse tab-separated `flatpak list --app --columns=application,name,version,size,installation`."""
    pkgs: list[InstalledPackage] = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) < 1:
            continue
        app_id = parts[0].strip()
        if not app_id or app_id.lower() in {"application", "application id"}:
            continue
        human_name = parts[1].strip() if len(parts) > 1 else ""
        version = parts[2].strip() if len(parts) > 2 else ""
        size_raw = parts[3].strip() if len(parts) > 3 else ""
        inst_raw = parts[4].strip().lower() if len(parts) > 4 else "system"

        scope = "user" if "user" in inst_raw else "system"
        display = f"{human_name} ({app_id})" if human_name and human_name != app_id else app_id
        pkgs.append(
            InstalledPackage(
                name=display,
                raw_id=app_id,
                version=version or "N/A",
                manager="Flatpak",
                size_bytes=parse_human_size(size_raw),
                status=f"Installiert ({scope})",
                installation_scope=scope,
                is_protected=is_protected_package_name(app_id),
            )
        )
    return pkgs


def parse_snap_output(stdout: str, snap_dir: Path = Path("/var/lib/snapd/snaps")) -> list[InstalledPackage]:
    """Parse `snap list` output and read `.snap` squashfs file sizes when readable."""
    pkgs: list[InstalledPackage] = []
    for idx, line in enumerate(stdout.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        if idx == 0 and stripped.lower().startswith("name "):
            continue
        parts = stripped.split()
        if len(parts) < 3:
            continue
        name, version, rev = parts[0], parts[1], parts[2]
        size_bytes: Optional[int] = None
        if rev.isdigit():
            snap_file = snap_dir / f"{name}_{rev}.snap"
            try:
                if snap_file.is_file():
                    size_bytes = snap_file.stat().st_size
            except OSError:
                pass
        protected = name in {"snapd", "bare"} or name.startswith("core")
        pkgs.append(
            InstalledPackage(
                name=name,
                raw_id=name,
                version=version,
                manager="Snap",
                size_bytes=size_bytes,
                status=f"Installiert (rev {rev})",
                installation_scope="system",
                is_protected=protected,
            )
        )
    return pkgs


def parse_apt_dry_run_removals(stdout: str, target_id: str) -> list[str]:
    """Extract all packages marked `Remv <name>` other than `target_id` from `apt-get -s remove`."""
    target_base = target_id.split(":", 1)[0]
    additional: list[str] = []
    seen: set[str] = set()
    for line in stdout.splitlines():
        if line.startswith("Remv "):
            pkg = line.split()[1].strip()
            pkg_base = pkg.split(":", 1)[0]
            if pkg != target_id and pkg_base != target_base and pkg not in seen:
                seen.add(pkg)
                additional.append(pkg)
    return additional


def parse_dnf_dry_run_removals(stdout: str, target_id: str) -> list[str]:
    """Extract packages under 'Removing dependent packages:' / 'Removing:' from dnf --assumeno."""
    additional: list[str] = []
    seen: set[str] = set()
    in_section = False
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith(("Removing dependent packages:", "Removing unused dependencies:", "Removing:")):
            in_section = True
            continue
        if in_section:
            if not stripped or stripped.startswith(("Transaction Summary", "=====")):
                in_section = False
                continue
            pkg = stripped.split()[0]
            if pkg != target_id and pkg not in seen and not pkg.startswith("---"):
                seen.add(pkg)
                additional.append(pkg)
    return additional


def sort_packages(
    packages: list[InstalledPackage], sort_by: str = "size", descending: bool = True
) -> list[InstalledPackage]:
    """Sort installed packages by size, name, or manager."""
    if sort_by == "name":
        return sorted(packages, key=lambda p: (p.name.lower(), p.manager), reverse=not descending)
    if sort_by == "manager":
        return sorted(
            packages,
            key=lambda p: (p.manager.lower(), -(p.size_bytes or 0), p.name.lower()),
            reverse=not descending,
        )
    # "size": known sizes highest first, unknown (None) at bottom when descending
    if descending:
        return sorted(
            packages,
            key=lambda p: (1 if p.size_bytes is not None else 0, p.size_bytes or 0, p.name.lower()),
            reverse=True,
        )
    return sorted(
        packages,
        key=lambda p: (0 if p.size_bytes is not None else 1, p.size_bytes or 0, p.name.lower()),
    )


class SoftwareManager:
    """Multi-distro Linux package discovery and safe native uninstallation."""

    def __init__(self, elevation: str = "auto") -> None:
        self.elevation = elevation if elevation in {"auto", "pkexec", "sudo", "none"} else "auto"
        self._dpkg_query = shutil.which("dpkg-query")
        self._apt_get = shutil.which("apt-get")
        self._dnf = shutil.which("dnf")
        self._rpm = shutil.which("rpm")
        self._pacman = shutil.which("pacman")
        self._flatpak = shutil.which("flatpak")
        self._snap = shutil.which("snap")
        self._sudo = shutil.which("sudo")
        self._pkexec = shutil.which("pkexec")
        self._env_bin = shutil.which("env") or "/usr/bin/env"
        self._path_pkg_cache: dict[str, Optional[InstalledPackage]] = {}

    def detected_managers(self) -> list[str]:
        managers: list[str] = []
        if self._dpkg_query:
            managers.append("APT/DPKG" if self._apt_get else "DPKG")
        if self._dnf:
            managers.append("DNF/RPM")
        elif self._rpm and not self._dpkg_query:
            managers.append("RPM")
        if self._pacman:
            managers.append("Pacman")
        if self._flatpak:
            managers.append("Flatpak")
        if self._snap:
            managers.append("Snap")
        return managers

    @staticmethod
    async def _run_exec(
        argv: list[str], timeout: float = 20.0
    ) -> tuple[int, str, str]:
        """Run subprocess securely via execve argument list (never shell=True)."""
        env = dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            try:
                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
                return (124, "", f"Zeitüberschreitung beim Ausführen von: {argv[0]}")
            return (
                int(proc.returncode or 0),
                out_b.decode("utf-8", errors="replace"),
                err_b.decode("utf-8", errors="replace"),
            )
        except FileNotFoundError:
            return (127, "", f"Befehl nicht gefunden: {argv[0]}")
        except OSError as exc:
            return (1, "", str(exc))

    async def list_installed_packages(self) -> tuple[list[str], list[InstalledPackage]]:
        """Query all available native package managers concurrently."""
        tasks: list[tuple[str, asyncio.Task[tuple[int, str, str]]]] = []

        if self._dpkg_query:
            tasks.append(
                (
                    "dpkg",
                    asyncio.create_task(
                        self._run_exec(
                            [
                                self._dpkg_query,
                                "-W",
                                "-f=${Package}\t${Version}\t${Installed-Size}\t${db:Status-Abbrev}\t${Essential}\t${binary:Summary}\n",
                            ],
                            timeout=15.0,
                        )
                    ),
                )
            )
        if self._rpm and (self._dnf or not self._dpkg_query):
            tasks.append(
                (
                    "rpm",
                    asyncio.create_task(
                        self._run_exec(
                            [
                                self._rpm,
                                "-qa",
                                "--queryformat",
                                "%{NAME}\t%{VERSION}-%{RELEASE}\t%{SIZE}\t%{SUMMARY}\n",
                            ],
                            timeout=20.0,
                        )
                    ),
                )
            )
        if self._pacman:
            tasks.append(
                ("pacman", asyncio.create_task(self._run_exec([self._pacman, "-Qi"], timeout=15.0)))
            )
        if self._flatpak:
            tasks.append(
                (
                    "flatpak",
                    asyncio.create_task(
                        self._run_exec(
                            [
                                self._flatpak,
                                "list",
                                "--app",
                                "--columns=application,name,version,size,installation",
                            ],
                            timeout=15.0,
                        )
                    ),
                )
            )
        if self._snap:
            tasks.append(
                ("snap", asyncio.create_task(self._run_exec([self._snap, "list"], timeout=15.0)))
            )

        packages: list[InstalledPackage] = []
        if tasks:
            results = await asyncio.gather(*(t for _, t in tasks), return_exceptions=True)
            for (kind, _), res in zip(tasks, results):
                if isinstance(res, Exception):
                    continue
                rc, out, _ = res
                if rc != 0:
                    continue
                if kind == "dpkg":
                    lbl = "APT/DPKG" if self._apt_get else "DPKG"
                    packages.extend(parse_dpkg_output(out, manager_label=lbl))
                elif kind == "rpm":
                    lbl = "DNF/RPM" if self._dnf else "RPM"
                    packages.extend(parse_rpm_output(out, manager_label=lbl))
                elif kind == "pacman":
                    packages.extend(parse_pacman_output(out))
                elif kind == "flatpak":
                    packages.extend(parse_flatpak_output(out))
                elif kind == "snap":
                    packages.extend(parse_snap_output(out))

        return self.detected_managers(), packages

    @staticmethod
    def _lookup_known_package(
        known_packages: Optional[list[InstalledPackage]],
        pkg_id: str,
        managers: tuple[str, ...],
    ) -> Optional[InstalledPackage]:
        if not known_packages:
            return None
        base_id = pkg_id.split(":", 1)[0]
        for p in known_packages:
            if p.manager in managers and (p.raw_id == pkg_id or p.raw_id.split(":", 1)[0] == base_id):
                return p
        return None

    async def resolve_package_for_path(
        self,
        target_path: str,
        known_packages: Optional[list[InstalledPackage]] = None,
    ) -> Optional[InstalledPackage]:
        """Resolve an installed application/package strictly for verified managed app paths.

        Normal user files (documents, downloads, installers like `.deb`/`.AppImage`,
        scripts, or `/tmp` paths) NEVER resolve to a package and always return None.
        """
        if not target_path or "\x00" in target_path or "\n" in target_path or "\r" in target_path:
            return None
        if not os.path.isabs(target_path):
            return None

        norm = os.path.abspath(target_path)
        if norm in self._path_pkg_cache and known_packages is None:
            return self._path_pkg_cache[norm]

        matched: Optional[InstalledPackage] = None
        user_flatpak_app = os.path.abspath(str(Path.home() / ".local" / "share" / "flatpak" / "app")) + "/"

        # 1. Flatpak installed application directory trees
        for fp_root in ("/var/lib/flatpak/app/", user_flatpak_app):
            if norm.startswith(fp_root):
                app_id = norm[len(fp_root):].split("/", 1)[0].strip()
                clean_id = validate_package_id(app_id)
                if clean_id:
                    matched = self._lookup_known_package(known_packages, clean_id, ("Flatpak",))
                    if matched is None and os.path.lexists(norm):
                        matched = InstalledPackage(
                            name=clean_id,
                            raw_id=clean_id,
                            version="N/A",
                            manager="Flatpak",
                            size_bytes=None,
                            status="Installiert",
                            installation_scope="user" if fp_root == user_flatpak_app else "system",
                            is_protected=is_protected_package_name(clean_id),
                        )
                self._path_pkg_cache[norm] = matched
                return matched

        # 2. Snap mount points (/snap/<name>/...)
        if norm.startswith("/snap/"):
            snap_name = norm[len("/snap/"):].split("/", 1)[0].strip()
            if snap_name and snap_name not in {"bin", "README"}:
                clean_id = validate_package_id(snap_name)
                if clean_id:
                    matched = self._lookup_known_package(known_packages, clean_id, ("Snap",))
                    if matched is None and os.path.lexists(norm):
                        matched = InstalledPackage(
                            name=clean_id,
                            raw_id=clean_id,
                            version="N/A",
                            manager="Snap",
                            size_bytes=None,
                            status="Installiert",
                            installation_scope="system",
                            is_protected=clean_id in {"snapd", "bare"} or clean_id.startswith("core"),
                        )
                self._path_pkg_cache[norm] = matched
                return matched

        # 3. Managed system paths only (never user home, /tmp, /media, /mnt, etc.)
        system_managed_prefixes = ("/usr/", "/bin/", "/sbin/", "/lib/", "/lib32/", "/lib64/", "/opt/")
        if not norm.startswith(system_managed_prefixes):
            return None
        if not os.path.lexists(norm):
            return None

        if self._dpkg_query:
            rc, out, _ = await self._run_exec([self._dpkg_query, "-S", "--", norm], timeout=2.5)
            if rc != 0:
                real_p = os.path.realpath(norm)
                if real_p != norm and real_p.startswith(system_managed_prefixes):
                    rc, out, _ = await self._run_exec([self._dpkg_query, "-S", "--", real_p], timeout=2.5)
            if rc == 0 and out.strip():
                first_line = out.splitlines()[0]
                if ":" in first_line:
                    pkg_token = first_line.split(":", 1)[0].split(",")[0].strip()
                    clean_id = validate_package_id(pkg_token)
                    if clean_id:
                        lbl = "APT/DPKG" if self._apt_get else "DPKG"
                        matched = self._lookup_known_package(known_packages, clean_id, ("APT/DPKG", "DPKG"))
                        if matched is None:
                            rc_w, out_w, _ = await self._run_exec(
                                [
                                    self._dpkg_query,
                                    "-W",
                                    "-f=${Package}\t${Version}\t${Installed-Size}\t${db:Status-Abbrev}\t${Essential}\t${binary:Summary}\n",
                                    "--",
                                    clean_id,
                                ],
                                timeout=2.5,
                            )
                            if rc_w == 0:
                                parsed = parse_dpkg_output(out_w, manager_label=lbl)
                                matched = parsed[0] if parsed else None
        elif self._rpm:
            rc, out, _ = await self._run_exec(
                [self._rpm, "-qf", "--queryformat", "%{NAME}\t%{VERSION}-%{RELEASE}\t%{SIZE}\t%{SUMMARY}\n", "--", norm],
                timeout=2.5,
            )
            if rc == 0 and out.strip():
                parsed = parse_rpm_output(out.splitlines()[0], manager_label="DNF/RPM" if self._dnf else "RPM")
                if parsed:
                    matched = self._lookup_known_package(known_packages, parsed[0].raw_id, ("DNF/RPM", "RPM")) or parsed[0]
        elif self._pacman:
            rc, out, _ = await self._run_exec([self._pacman, "-Qoq", "--", norm], timeout=2.5)
            if rc == 0 and out.strip():
                pkg_token = out.splitlines()[0].strip()
                clean_id = validate_package_id(pkg_token)
                if clean_id:
                    matched = self._lookup_known_package(known_packages, clean_id, ("Pacman",))
                    if matched is None:
                        matched = InstalledPackage(
                            name=clean_id,
                            raw_id=clean_id,
                            version="N/A",
                            manager="Pacman",
                            size_bytes=None,
                            status="Installiert",
                            installation_scope="system",
                            is_protected=is_protected_package_name(clean_id),
                        )

        self._path_pkg_cache[norm] = matched
        return matched

    async def _resolve_elevation_method(self, requires_root: bool) -> str:
        if not requires_root or os.geteuid() == 0:
            return "direct"
        if self.elevation in {"auto", "sudo"} and self._sudo:
            rc, _, _ = await self._run_exec([self._sudo, "-n", "true"], timeout=2.0)
            if rc == 0:
                return "sudo -n"
        if self.elevation in {"auto", "pkexec"} and self._pkexec:
            if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
                return "pkexec"
        return "unavailable"

    async def plan_uninstall(self, pkg: InstalledPackage) -> UninstallPlan:
        """Inspect package dependencies via native dry-run before asking confirmation."""
        clean_id = validate_package_id(pkg.raw_id)
        if not clean_id:
            return UninstallPlan(
                package=pkg,
                manager=pkg.manager,
                target_id=pkg.raw_id,
                additional_removals=[],
                command_argv=[],
                requires_root=True,
                elevation_method="none",
                hard_blocked=True,
                block_reason=f"Sicherheitsprüfung: Ungültiger Paketname '{pkg.raw_id}' abgelehnt.",
            )

        if pkg.is_protected or is_protected_package_name(clean_id):
            return UninstallPlan(
                package=pkg,
                manager=pkg.manager,
                target_id=clean_id,
                additional_removals=[],
                command_argv=[],
                requires_root=True,
                elevation_method="none",
                hard_blocked=True,
                block_reason=(
                    f"Systemschutz: '{clean_id}' ist ein kritisches Basissystem-/Systempaket "
                    "und wird nicht zur Deinstallation freigegeben."
                ),
            )

        additional: list[str] = []
        argv: list[str] = []
        requires_root = True
        warn = ""

        if pkg.manager in {"APT/DPKG", "DPKG"}:
            if not self._apt_get:
                return UninstallPlan(
                    package=pkg,
                    manager=pkg.manager,
                    target_id=clean_id,
                    additional_removals=[],
                    command_argv=[],
                    requires_root=True,
                    elevation_method="none",
                    hard_blocked=True,
                    block_reason="apt-get ist auf diesem System nicht verfügbar.",
                )
            rc, out, err = await self._run_exec([self._apt_get, "-s", "remove", "--", clean_id], timeout=15.0)
            if rc != 0:
                return UninstallPlan(
                    package=pkg,
                    manager=pkg.manager,
                    target_id=clean_id,
                    additional_removals=[],
                    command_argv=[],
                    requires_root=True,
                    elevation_method="none",
                    hard_blocked=True,
                    block_reason=f"Dry-Run fehlgeschlagen: {(err or out).strip()}",
                )
            additional = parse_apt_dry_run_removals(out, clean_id)
            argv = [
                self._env_bin,
                "DEBIAN_FRONTEND=noninteractive",
                self._apt_get,
                "remove",
                "-y",
                "--",
                clean_id,
            ]

        elif pkg.manager in {"DNF/RPM", "RPM"}:
            if self._dnf:
                rc, out, err = await self._run_exec(
                    [self._dnf, "remove", "--assumeno", "--setopt=clean_requirements_on_remove=False", "--", clean_id],
                    timeout=20.0,
                )
                additional = parse_dnf_dry_run_removals(out + "\n" + err, clean_id)
                argv = [
                    self._dnf,
                    "remove",
                    "-y",
                    "--setopt=clean_requirements_on_remove=False",
                    "--",
                    clean_id,
                ]
            elif self._rpm:
                rc, out, err = await self._run_exec([self._rpm, "-e", "--test", "--", clean_id], timeout=15.0)
                if rc != 0:
                    return UninstallPlan(
                        package=pkg,
                        manager=pkg.manager,
                        target_id=clean_id,
                        additional_removals=[],
                        command_argv=[],
                        requires_root=True,
                        elevation_method="none",
                        hard_blocked=True,
                        block_reason=f"Abhängigkeitsprüfung (rpm -e --test) fehlgeschlagen: {(err or out).strip()}",
                    )
                argv = [self._rpm, "-e", "--", clean_id]
            else:
                return UninstallPlan(
                    package=pkg,
                    manager=pkg.manager,
                    target_id=clean_id,
                    additional_removals=[],
                    command_argv=[],
                    requires_root=True,
                    elevation_method="none",
                    hard_blocked=True,
                    block_reason="Weder dnf noch rpm verfügbar.",
                )

        elif pkg.manager == "Pacman":
            if not self._pacman:
                return UninstallPlan(
                    package=pkg,
                    manager=pkg.manager,
                    target_id=clean_id,
                    additional_removals=[],
                    command_argv=[],
                    requires_root=True,
                    elevation_method="none",
                    hard_blocked=True,
                    block_reason="pacman ist nicht verfügbar.",
                )
            rc, out, err = await self._run_exec([self._pacman, "-Rp", "--print-format", "%n", "--", clean_id], timeout=15.0)
            if rc != 0:
                return UninstallPlan(
                    package=pkg,
                    manager=pkg.manager,
                    target_id=clean_id,
                    additional_removals=[],
                    command_argv=[],
                    requires_root=True,
                    elevation_method="none",
                    hard_blocked=True,
                    block_reason=f"Pacman verweigert Entfernung wegen Abhängigkeiten: {(err or out).strip()}",
                )
            argv = [self._pacman, "-R", "--noconfirm", "--", clean_id]

        elif pkg.manager == "Flatpak":
            if not self._flatpak:
                return UninstallPlan(
                    package=pkg,
                    manager=pkg.manager,
                    target_id=clean_id,
                    additional_removals=[],
                    command_argv=[],
                    requires_root=False,
                    elevation_method="none",
                    hard_blocked=True,
                    block_reason="flatpak ist nicht verfügbar.",
                )
            scope_flag = "--user" if pkg.installation_scope == "user" else "--system"
            requires_root = scope_flag == "--system"
            rc, out, _ = await self._run_exec(
                [self._flatpak, "list", scope_flag, "--columns=application,runtime"], timeout=10.0
            )
            if rc == 0:
                for line in out.splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2 and clean_id in parts[1] and parts[0].strip() != clean_id:
                        additional.append(parts[0].strip())
            argv = [self._flatpak, "uninstall", scope_flag, "-y", "--noninteractive", "--", clean_id]

        elif pkg.manager == "Snap":
            if not self._snap:
                return UninstallPlan(
                    package=pkg,
                    manager=pkg.manager,
                    target_id=clean_id,
                    additional_removals=[],
                    command_argv=[],
                    requires_root=True,
                    elevation_method="none",
                    hard_blocked=True,
                    block_reason="snap ist nicht verfügbar.",
                )
            argv = [self._snap, "remove", clean_id]

        else:
            return UninstallPlan(
                package=pkg,
                manager=pkg.manager,
                target_id=clean_id,
                additional_removals=[],
                command_argv=[],
                requires_root=True,
                elevation_method="none",
                hard_blocked=True,
                block_reason=f"Unbekannter Paketmanager: {pkg.manager}",
            )

        elev = await self._resolve_elevation_method(requires_root)
        if elev == "unavailable":
            warn = (
                "Root-Berechtigung benötigt, aber kein aktiver Polkit-Agent (pkexec) "
                "und kein passwortloses sudo verfügbar."
            )
        elif elev == "pkexec":
            warn = "Privilegierte Deinstallation erfordert Authentifizierung über Polkit."

        return UninstallPlan(
            package=pkg,
            manager=pkg.manager,
            target_id=clean_id,
            additional_removals=additional,
            command_argv=argv,
            requires_root=requires_root,
            elevation_method=elev,
            hard_blocked=False,
            warning=warn,
        )

    async def execute_uninstall(
        self,
        plan: UninstallPlan,
        allow_additional_deps: bool = False,
    ) -> ActionResult:
        """Execute a validated native uninstallation command cleanly without shell=True."""
        if plan.hard_blocked:
            return ActionResult(ok=False, message=plan.block_reason or "Deinstallation blockiert.")

        clean_id = validate_package_id(plan.target_id)
        if not clean_id or not plan.command_argv:
            return ActionResult(ok=False, message="Ungültiger Deinstallationsplan abgelehnt.")

        if plan.additional_removals and not allow_additional_deps:
            return ActionResult(
                ok=False,
                message=(
                    f"Abgebrochen: '{clean_id}' würde {len(plan.additional_removals)} weitere Pakete "
                    "entfernen. Ohne ausdrückliche Zustimmung werden keine Abhängigkeiten entfernt."
                ),
            )

        exec_argv = list(plan.command_argv)
        if plan.requires_root and os.geteuid() != 0:
            if plan.elevation_method == "sudo -n" and self._sudo:
                exec_argv = [self._sudo, "-n", *exec_argv]
            elif plan.elevation_method == "pkexec" and self._pkexec:
                exec_argv = [self._pkexec, *exec_argv]
            else:
                manual_cmd = " ".join(exec_argv)
                return ActionResult(
                    ok=False,
                    message="Keine privilegierte Ausführung möglich (kein pkexec-Agent / passwortloses sudo).",
                    details=f"Manuell im Terminal ausführen:\n  sudo {manual_cmd}",
                )

        rc, out, err = await self._run_exec(exec_argv, timeout=120.0)
        combined = "\n".join(x for x in (out.strip(), err.strip()) if x)
        if rc == 0:
            return ActionResult(
                ok=True,
                message=f"Paket '{clean_id}' ({plan.manager}) erfolgreich deinstalliert.",
                details=combined,
            )
        if rc in (126, 127):
            return ActionResult(
                ok=False,
                message=f"Authentifizierung für '{clean_id}' abgebrochen oder verweigert (Exit {rc}).",
                details=combined or "Authentifizierung fehlgeschlagen.",
            )
        return ActionResult(
            ok=False,
            message=f"Deinstallation von '{clean_id}' fehlgeschlagen (Exit {rc}).",
            details=combined or f"Fehlercode {rc}",
        )
