"""Real Linux process actions (SIGTERM, SIGKILL, SIGSTOP, SIGCONT, renice) with safety guards."""

from __future__ import annotations

import os
import signal
from typing import Optional

import psutil

from void_monitor.models import ActionResult, ProcessEntry

_CRITICAL_PROCESS_NAMES = frozenset(
    {
        "systemd",
        "init",
        "kthreadd",
        "systemd-journald",
        "systemd-udevd",
        "systemd-logind",
        "dbus-daemon",
        "dbus-broker",
        "sshd",
        "Xorg",
        "Xwayland",
        "wayland",
        "NetworkManager",
    }
)


def is_protected_process(pid: int, name: str = "", ppid: Optional[int] = None) -> tuple[bool, str]:
    """Return (is_protected, reason) for system-critical or self processes."""
    if pid <= 0:
        return True, "Ungültige PID."
    if pid == os.getpid():
        return True, "VOID System Monitor kann sich nicht selbst beenden oder pausieren."
    if pid == 1:
        return True, "PID 1 (Init/systemd) ist ein kritischer Systemprozess."
    if pid == 2 or ppid == 2:
        return True, "Kernel-Threads können nicht direkt beendet oder pausiert werden."

    resolved_name = name
    if not resolved_name:
        try:
            resolved_name = psutil.Process(pid).name()
        except Exception:
            resolved_name = ""

    if resolved_name in _CRITICAL_PROCESS_NAMES:
        return True, f"'{resolved_name}' (PID {pid}) ist ein geschützter Systemdienst/-prozess."
    return False, ""


def assess_process_risk(
    pid: int,
    action: str,
    name: str = "",
    username: str = "",
    ppid: Optional[int] = None,
) -> tuple[bool, str]:
    """Assess whether an action is hard-blocked or needs an elevated warning message.

    Returns (hard_blocked, warning_message).
    """
    if pid == os.getpid() and action in {"terminate", "kill", "suspend"}:
        return True, "Selbstschutz: VOID System Monitor kann sich nicht selbst signalisieren."
    if pid in (1, 2) or ppid == 2:
        if action in {"terminate", "kill", "suspend"}:
            return True, f"Systemschutz: PID {pid} ({name or 'System'}) ist geschützt und darf nicht beendet/pausiert werden."

    protected, reason = is_protected_process(pid, name=name, ppid=ppid)
    warnings: list[str] = []
    if protected:
        warnings.append(reason)
    if username == "root":
        warnings.append("Root-Systemprozess: Aktion kann Systemstabilität beeinträchtigen und erfordert ggf. Berechtigungen.")
    if action == "kill":
        warnings.append("SIGKILL beendet den Prozess sofort ohne Speichern offener Daten.")
    elif action == "suspend":
        warnings.append("SIGSTOP friert den Prozess ein, bis SIGCONT gesendet wird.")

    return False, " ".join(warnings)


def get_action_availability(entry: Optional[ProcessEntry]) -> dict[str, tuple[bool, str]]:
    """Determine enabled/disabled state and clear reason for all 8 process actions.

    Keys: details, terminate, kill, suspend, resume, renice, path, tree.
    """
    action_ids = ("details", "terminate", "kill", "suspend", "resume", "renice", "path", "tree")
    if entry is None:
        return {aid: (False, "Kein Prozess ausgewählt.") for aid in action_ids}

    st = (entry.status or "").lower()
    is_zombie = st in {"zombie", "dead"}
    is_stopped = st in {"stopped", "tracing-stop"}
    is_kthread = entry.is_kernel_thread or entry.pid == 2 or entry.ppid == 2
    is_self = entry.pid == os.getpid()
    is_pid1 = entry.pid == 1

    avail: dict[str, tuple[bool, str]] = {
        "details": (True, ""),
        "tree": (True, ""),
    }

    if is_kthread and (not entry.exe_path or entry.exe_path == "N/A"):
        avail["path"] = (False, "Kernel-Thread besitzt keinen Dateisystempfad.")
    else:
        avail["path"] = (True, "")

    # Signal actions: terminate, kill
    if is_self:
        reason = "Selbstschutz: VOID System Monitor kann sich nicht selbst beenden."
        avail["terminate"] = (False, reason)
        avail["kill"] = (False, reason)
    elif is_pid1 or is_kthread:
        reason = f"Systemschutz: PID {entry.pid} ({entry.name}) kann nicht beendet werden."
        avail["terminate"] = (False, reason)
        avail["kill"] = (False, reason)
    elif is_zombie:
        reason = "Zombie-Prozess ist bereits beendet."
        avail["terminate"] = (False, reason)
        avail["kill"] = (False, reason)
    else:
        avail["terminate"] = (True, "")
        avail["kill"] = (True, "")

    # Pause (SIGSTOP)
    if is_self:
        avail["suspend"] = (False, "Selbstschutz: VOID kann sich nicht selbst pausieren.")
    elif is_pid1 or is_kthread:
        avail["suspend"] = (False, f"Systemschutz: PID {entry.pid} kann nicht pausiert werden.")
    elif is_zombie:
        avail["suspend"] = (False, "Zombie-Prozess kann nicht pausiert werden.")
    elif is_stopped:
        avail["suspend"] = (False, "Prozess ist bereits pausiert.")
    else:
        avail["suspend"] = (True, "")

    # Resume (SIGCONT)
    if is_self or is_pid1 or is_kthread:
        avail["resume"] = (False, f"Systemschutz: Fortsetzen für PID {entry.pid} nicht verfügbar.")
    elif is_zombie:
        avail["resume"] = (False, "Zombie-Prozess kann nicht fortgesetzt werden.")
    elif not is_stopped:
        avail["resume"] = (False, "Prozess ist aktuell nicht pausiert.")
    else:
        avail["resume"] = (True, "")

    # Priority (renice)
    if is_pid1 or is_kthread:
        avail["renice"] = (False, f"Systemschutz: Priorität von PID {entry.pid} ist geschützt.")
    elif is_zombie:
        avail["renice"] = (False, "Priorität eines Zombie-Prozesses kann nicht geändert werden.")
    else:
        avail["renice"] = (True, "")

    return avail


class ProcessActionManager:
    """Executes real OS signals and priority changes safely."""

    @staticmethod
    def _send_signal(pid: int, sig: signal.Signals, label: str, allow_protected: bool = False) -> ActionResult:
        try:
            proc = psutil.Process(pid)
            name = proc.name()
            ppid = proc.ppid()
        except psutil.NoSuchProcess:
            return ActionResult(
                ok=False,
                message=f"Prozess PID {pid} existiert nicht mehr (bereits beendet).",
            )
        except psutil.AccessDenied:
            name = f"PID {pid}"
            ppid = None

        action_map = {
            signal.SIGTERM: "terminate",
            signal.SIGKILL: "kill",
            signal.SIGSTOP: "suspend",
            signal.SIGCONT: "resume",
        }
        action_key = action_map.get(sig, "signal")
        hard_blocked, warning = assess_process_risk(pid, action_key, name=name, ppid=ppid)
        if hard_blocked:
            return ActionResult(ok=False, message=warning)
        if warning and not allow_protected and sig in (signal.SIGTERM, signal.SIGKILL, signal.SIGSTOP):
            protected, _ = is_protected_process(pid, name=name, ppid=ppid)
            if protected:
                return ActionResult(
                    ok=False,
                    message=warning,
                    requires_confirmation=True,
                    warning=warning,
                )

        try:
            os.kill(pid, sig)
            return ActionResult(
                ok=True,
                message=f"{label} erfolgreich an '{name}' (PID {pid}) gesendet.",
            )
        except ProcessLookupError:
            return ActionResult(
                ok=False,
                message=f"Prozess PID {pid} wurde zwischenzeitlich beendet.",
            )
        except PermissionError:
            return ActionResult(
                ok=False,
                message=f"Keine Berechtigung für {label} auf PID {pid} ({name}). Root-Rechte erforderlich.",
            )
        except OSError as exc:
            return ActionResult(
                ok=False,
                message=f"Systemfehler bei {label} für PID {pid}: {exc}",
            )

    def terminate(self, pid: int, force_protected: bool = False) -> ActionResult:
        """Send SIGTERM to cleanly stop a process."""
        return self._send_signal(pid, signal.SIGTERM, "SIGTERM", allow_protected=force_protected)

    def kill(self, pid: int, force_protected: bool = False) -> ActionResult:
        """Send SIGKILL to immediately kill a process."""
        return self._send_signal(pid, signal.SIGKILL, "SIGKILL", allow_protected=force_protected)

    def suspend(self, pid: int, force_protected: bool = False) -> ActionResult:
        """Send SIGSTOP to pause a process."""
        return self._send_signal(pid, signal.SIGSTOP, "SIGSTOP", allow_protected=force_protected)

    def resume(self, pid: int) -> ActionResult:
        """Send SIGCONT to resume a paused process."""
        return self._send_signal(pid, signal.SIGCONT, "SIGCONT", allow_protected=True)

    def set_nice(self, pid: int, nice_value: int) -> ActionResult:
        """Change process scheduling priority (-20 highest .. +19 lowest)."""
        if not isinstance(nice_value, int) or nice_value < -20 or nice_value > 19:
            return ActionResult(
                ok=False,
                message="Ungültiger Nice-Wert: Erlaubter Bereich ist -20 bis +19.",
            )
        if pid in (1, 2):
            return ActionResult(
                ok=False,
                message=f"Systemschutz: Priorität von PID {pid} wird nicht geändert.",
            )
        try:
            proc = psutil.Process(pid)
            name = proc.name()
            old_nice = proc.nice()
            proc.nice(nice_value)
            new_nice = proc.nice()
            return ActionResult(
                ok=True,
                message=f"Priorität (Nice) von '{name}' (PID {pid}) geändert: {old_nice} -> {new_nice}.",
            )
        except psutil.NoSuchProcess:
            return ActionResult(
                ok=False,
                message=f"Prozess PID {pid} existiert nicht mehr.",
            )
        except (psutil.AccessDenied, PermissionError):
            return ActionResult(
                ok=False,
                message=(
                    f"Keine Berechtigung für Nice={nice_value} auf PID {pid}. "
                    "Höhere Priorität (kleinerer Nice-Wert) oder fremde Prozesse erfordern Root-Rechte."
                ),
            )
        except OSError as exc:
            return ActionResult(
                ok=False,
                message=f"Prioritätsänderung für PID {pid} fehlgeschlagen: {exc}",
            )
