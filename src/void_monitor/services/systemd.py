"""Real Linux systemd integration via systemctl and journalctl without permanent root."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from typing import Optional

from void_monitor.models import ActionResult, ServiceEntry

_UNIT_NAME_RE = re.compile(r"^[a-zA-Z0-9@_.:\\-]+$")
_ALLOWED_ACTIONS = frozenset({"start", "stop", "restart", "enable", "disable"})


class SystemdManager:
    """Async systemd service listing, log inspection, and controlled unit actions."""

    def __init__(self, scope: str = "system", elevation: str = "auto") -> None:
        self.scope = scope if scope in {"system", "user"} else "system"
        self.elevation = elevation if elevation in {"auto", "pkexec", "sudo", "none"} else "auto"
        self._systemctl = shutil.which("systemctl")
        self._journalctl = shutil.which("journalctl")
        self._pkexec = shutil.which("pkexec")
        self._sudo = shutil.which("sudo")

    @property
    def is_available(self) -> bool:
        return self._systemctl is not None

    @staticmethod
    def _validate_unit(name: str) -> Optional[str]:
        clean = name.strip()
        if not clean or clean.startswith("-") or not _UNIT_NAME_RE.match(clean):
            return None
        return clean

    async def _run_cmd(
        self, args: list[str], timeout: float = 10.0
    ) -> tuple[int, str, str]:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.communicate()
                return (124, "", "Zeitüberschreitung beim Ausführen des Systemd-Befehls.")
            return (
                int(proc.returncode or 0),
                stdout_b.decode("utf-8", errors="replace"),
                stderr_b.decode("utf-8", errors="replace"),
            )
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
            raise
        except FileNotFoundError:
            return (127, "", f"Befehl nicht gefunden: {args[0]}")
        except OSError as exc:
            return (1, "", str(exc))

    def _scope_args(self, scope: Optional[str] = None) -> list[str]:
        effective = scope or self.scope
        return ["--user"] if effective == "user" else []

    async def list_services(self, scope: Optional[str] = None) -> list[ServiceEntry]:
        """List systemd services (active, inactive, failed) with unit-file autostart states."""
        if not self._systemctl:
            return []

        effective_scope = scope or self.scope
        scope_flags = self._scope_args(effective_scope)

        units_cmd = [
            self._systemctl,
            *scope_flags,
            "list-units",
            "--type=service",
            "--all",
            "--no-pager",
            "--plain",
            "--no-legend",
        ]
        files_cmd = [
            self._systemctl,
            *scope_flags,
            "list-unit-files",
            "--type=service",
            "--no-pager",
            "--plain",
            "--no-legend",
        ]

        (rc_u, out_u, _), (rc_f, out_f, _) = await asyncio.gather(
            self._run_cmd(units_cmd, timeout=8.0),
            self._run_cmd(files_cmd, timeout=8.0),
        )

        # Map service name -> unit_file_state (enabled, disabled, static, masked, ...)
        unit_file_states: dict[str, str] = {}
        if rc_f == 0:
            for line in out_f.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(".service"):
                    unit_file_states[parts[0]] = parts[1]

        services: list[ServiceEntry] = []
        seen: set[str] = set()
        if rc_u == 0:
            for line in out_u.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                parts = stripped.split(None, 4)
                if len(parts) < 4:
                    continue
                unit_name, load_st, active_st, sub_st = parts[0], parts[1], parts[2], parts[3]
                if not unit_name.endswith(".service"):
                    continue
                desc = parts[4] if len(parts) >= 5 else ""
                seen.add(unit_name)
                services.append(
                    ServiceEntry(
                        name=unit_name,
                        load_state=load_st,
                        active_state=active_st,
                        sub_state=sub_st,
                        description=desc,
                        unit_file_state=unit_file_states.get(unit_name, "N/A"),
                        scope=effective_scope,
                    )
                )

        # Include notable disabled/static unit files not yet loaded so user can enable/start them
        for unit_name, ustate in unit_file_states.items():
            if unit_name in seen or "@" in unit_name:
                continue
            services.append(
                ServiceEntry(
                    name=unit_name,
                    load_state="unloaded",
                    active_state="inactive",
                    sub_state="dead",
                    description="",
                    unit_file_state=ustate,
                    scope=effective_scope,
                )
            )

        # Order: failed first, then active running, then active exited, then inactive
        def _rank(s: ServiceEntry) -> tuple[int, str]:
            if s.is_failed:
                return (0, s.name.lower())
            if s.active_state == "active" and s.sub_state == "running":
                return (1, s.name.lower())
            if s.active_state == "active":
                return (2, s.name.lower())
            return (3, s.name.lower())

        services.sort(key=_rank)
        return services

    async def execute_action(
        self,
        service_name: str,
        action: str,
        scope: Optional[str] = None,
    ) -> ActionResult:
        """Execute start/stop/restart/enable/disable with controlled, non-blocking privilege handling."""
        if not self._systemctl:
            return ActionResult(ok=False, message="systemctl ist auf diesem System nicht verfügbar.")

        if action not in _ALLOWED_ACTIONS:
            return ActionResult(ok=False, message=f"Unbekannte Dienstaktion: {action}")

        unit = self._validate_unit(service_name)
        if not unit:
            return ActionResult(ok=False, message=f"Ungültiger Dienstname: {service_name!r}")

        effective_scope = scope or self.scope
        base_cmd = [self._systemctl, *self._scope_args(effective_scope), action, unit]

        # User scope or already root -> direct execution
        if effective_scope == "user" or os.geteuid() == 0:
            rc, out, err = await self._run_cmd(base_cmd, timeout=15.0)
            if rc == 0:
                return ActionResult(
                    ok=True,
                    message=f"Dienst '{unit}': Aktion '{action}' erfolgreich ausgeführt.",
                    details=out.strip(),
                )
            return ActionResult(
                ok=False,
                message=f"Fehler bei '{action}' für '{unit}': {(err or out).strip() or f'Exit {rc}'}",
            )

        # Non-root system service action -> controlled privilege elevation
        elevated_cmd: Optional[list[str]] = None

        if self.elevation in {"auto", "sudo"} and self._sudo:
            # Test non-interactive passwordless sudo first so TUI never hangs waiting for TTY password
            test_rc, _, _ = await self._run_cmd([self._sudo, "-n", "true"], timeout=2.0)
            if test_rc == 0:
                elevated_cmd = [self._sudo, "-n", *base_cmd]

        if elevated_cmd is None and self.elevation in {"auto", "pkexec"} and self._pkexec:
            # Use Polkit graphical/agent auth only if a session/display is available
            if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
                elevated_cmd = [self._pkexec, *base_cmd]

        if elevated_cmd is None:
            return ActionResult(
                ok=False,
                message=(
                    f"Root-Berechtigung erforderlich für 'systemctl {action} {unit}'. "
                    "Kein aktiver Polkit-Agent oder passwortloses sudo verfügbar."
                ),
                details=f"Manuell ausführen: sudo systemctl {action} {unit}",
            )

        rc, out, err = await self._run_cmd(elevated_cmd, timeout=30.0)
        if rc == 0:
            return ActionResult(
                ok=True,
                message=f"Dienst '{unit}': Aktion '{action}' privilegiert ausgeführt.",
                details=out.strip(),
            )
        if rc in (126, 127):
            return ActionResult(
                ok=False,
                message=f"Authentifizierung für '{action} {unit}' abgebrochen oder verweigert.",
                details=(err or out).strip(),
            )
        return ActionResult(
            ok=False,
            message=f"Dienstaktion '{action}' für '{unit}' fehlgeschlagen: {(err or out).strip() or f'Exit {rc}'}",
        )

    async def get_logs(
        self,
        service_name: str,
        lines: int = 60,
        scope: Optional[str] = None,
    ) -> ActionResult:
        """Fetch recent journalctl log lines for a systemd unit."""
        unit = self._validate_unit(service_name)
        if not unit:
            return ActionResult(ok=False, message=f"Ungültiger Dienstname: {service_name!r}")

        effective_scope = scope or self.scope
        lines = max(5, min(500, int(lines)))

        if self._journalctl:
            cmd = [self._journalctl]
            if effective_scope == "user":
                cmd.extend(["--user", "-u", unit])
            else:
                cmd.extend(["-u", unit])
            cmd.extend(["-n", str(lines), "--no-pager", "-o", "short-iso"])
            rc, out, err = await self._run_cmd(cmd, timeout=8.0)
            content = out.strip()
            if rc == 0 and content:
                return ActionResult(
                    ok=True,
                    message=f"Journal-Protokoll für {unit} ({lines} Zeilen)",
                    details=content,
                )
            if err.strip():
                # Fallback to systemctl status if journalctl restricted
                status_res = await self.get_status_text(unit, scope=effective_scope)
                if status_res.ok and status_res.details:
                    return ActionResult(
                        ok=True,
                        message=f"Status/Log für {unit} (eingeschränkter Journal-Zugriff)",
                        details=status_res.details,
                    )
                return ActionResult(
                    ok=False,
                    message=f"Keine Protokolle lesbar für {unit}: {err.strip()}",
                )
            return ActionResult(
                ok=True,
                message=f"Keine aktuellen Journal-Einträge für {unit}.",
                details="(Keine Protokolleinträge gefunden)",
            )

        return await self.get_status_text(unit, scope=effective_scope)

    async def get_status_text(
        self, service_name: str, scope: Optional[str] = None
    ) -> ActionResult:
        """Fetch detailed systemctl status output for a unit."""
        if not self._systemctl:
            return ActionResult(ok=False, message="systemctl nicht verfügbar.")
        unit = self._validate_unit(service_name)
        if not unit:
            return ActionResult(ok=False, message=f"Ungültiger Dienstname: {service_name!r}")

        cmd = [self._systemctl, *self._scope_args(scope), "status", unit, "--no-pager", "-l"]
        rc, out, err = await self._run_cmd(cmd, timeout=8.0)
        # systemctl status returns 3 for inactive units — output is still valid!
        text = (out or err).strip()
        if text:
            return ActionResult(ok=True, message=f"Status: {unit}", details=text)
        return ActionResult(ok=False, message=f"Status für {unit} konnte nicht gelesen werden (Exit {rc}).")
