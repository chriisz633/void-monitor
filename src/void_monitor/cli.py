"""CLI entrypoint for `void-monitor` / `vsm` with rock-solid terminal state restoration."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import termios
from pathlib import Path
from typing import Optional

from void_monitor import __version__
from void_monitor.config import load_config


class TerminalGuard:
    """Saves original TTY attributes and guarantees clean restoration on normal or signal exit."""

    def __init__(self, maximize_hint: bool = False) -> None:
        self._maximize_hint = maximize_hint
        self._stdin_fd: Optional[int] = None
        self._saved_termios: Optional[list] = None
        self._is_tty = False

    def __enter__(self) -> "TerminalGuard":
        try:
            if sys.stdin.isatty() and sys.stdout.isatty():
                self._is_tty = True
                self._stdin_fd = sys.stdin.fileno()
                self._saved_termios = termios.tcgetattr(self._stdin_fd)
                if self._maximize_hint:
                    # Optional xterm/VTE maximize hint; safely ignored by emulators without support
                    sys.stdout.write("\x1b[9;1t")
                    sys.stdout.flush()
        except Exception:
            self._saved_termios = None
        return self

    def restore(self) -> None:
        """Restore terminal cursor, alternate screen buffer, mouse modes, and termios."""
        if self._stdin_fd is not None and self._saved_termios is not None:
            try:
                termios.tcsetattr(self._stdin_fd, termios.TCSADRAIN, self._saved_termios)
            except Exception:
                pass
        if self._is_tty:
            try:
                # Disable mouse reporting, disable bracketed paste, show cursor, leave alt screen, reset SGR
                sys.stdout.write(
                    "\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l"
                    "\x1b[?2004l\x1b[?25h\x1b[?1049l\x1b[0m"
                )
                sys.stdout.flush()
            except Exception:
                pass

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.restore()


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="void-monitor",
        description="VOID System Monitor — Minimalist Noir Linux Terminal Task Manager",
    )
    parser.add_argument(
        "-V", "--version", action="version", version=f"VOID System Monitor v{__version__}"
    )
    parser.add_argument(
        "-c", "--config", type=Path, default=None, help="Pfad zu einer benutzerdefinierten TOML-Konfiguration"
    )
    parser.add_argument(
        "-i", "--interval", type=float, default=None, help="Aktualisierungsintervall in Sekunden (Standard: 1.0)"
    )
    parser.add_argument(
        "--maximize",
        action="store_true",
        help="Optionalen Terminal-Maximierungshinweis senden (emulatorabhängig)",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    """Launch VOID System Monitor immediately into the fullscreen Noir TUI."""
    args = _parse_args(argv)
    cfg = load_config(args.config)
    if args.interval is not None:
        cfg.general.refresh_interval = max(0.25, min(30.0, float(args.interval)))
    maximize = bool(args.maximize or cfg.general.maximize_hint)

    # Import UI lazily so `--version` / `--help` stay instantaneous
    from void_monitor.ui.app import VoidMonitorApp

    app = VoidMonitorApp(config=cfg)

    def _early_sigterm_handler(_signum: int, _frame) -> None:
        # Handles SIGTERM arriving before Textual's asyncio event loop finishes mounting
        if app.is_running:
            try:
                app.exit()
                return
            except Exception:
                pass
        raise SystemExit(0)

    prev_sigterm = signal.getsignal(signal.SIGTERM)
    with TerminalGuard(maximize_hint=maximize):
        signal.signal(signal.SIGTERM, _early_sigterm_handler)
        try:
            app.run(inline=False, mouse=True)
        except (KeyboardInterrupt, SystemExit):
            pass
        finally:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except Exception:
                pass
            # Ensure background executors & NVML handles are always closed
            try:
                app.telemetry.close()
                app.proc_manager.close()
            except Exception:
                pass

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
