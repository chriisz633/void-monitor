"""Tests for TOML configuration loading and formatting/N/A rendering."""

from __future__ import annotations

from pathlib import Path

from void_monitor.config import load_config
from void_monitor.formatting import (
    detailed_status,
    format_bytes,
    format_freq_mhz,
    format_percent,
    format_rate,
    format_runtime,
    format_temp,
    format_uptime,
    render_bar,
    render_braille_graph,
)


def test_default_and_custom_toml_config(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "nonexistent.toml")
    assert cfg.general.refresh_interval == 1.0
    assert cfg.process.default_sort == "cpu"
    assert cfg.services.default_scope == "system"

    custom = tmp_path / "custom.toml"
    custom.write_text(
        """
[general]
refresh_interval = 2.5
history_length = 40

[process]
default_sort = "ram"
show_kernel_threads = true

[services]
default_scope = "user"
""",
        encoding="utf-8",
    )
    cfg2 = load_config(custom)
    assert cfg2.general.refresh_interval == 2.5
    assert cfg2.general.history_length == 40
    assert cfg2.process.default_sort == "ram"
    assert cfg2.process.show_kernel_threads is True
    assert cfg2.services.default_scope == "user"

    # Malformed TOML falls back cleanly without raising
    broken = tmp_path / "broken.toml"
    broken.write_text("[[[not valid toml", encoding="utf-8")
    cfg3 = load_config(broken)
    assert cfg3.general.refresh_interval == 1.0


def test_formatting_and_na_handling() -> None:
    assert format_bytes(None) == "N/A"
    assert format_bytes(0) == "0 B"
    assert format_bytes(1024 * 1024 * 672, compact=True) == "672M"
    assert format_rate(None) == "N/A"
    assert "MB/s" in format_rate(12.4 * 1024 * 1024)
    assert format_temp(None) == "N/A"
    assert format_temp(62.4) == "62°C"
    assert format_freq_mhz(None) == "N/A"
    assert format_freq_mhz(2400.0) == "2.40 GHz"
    assert format_freq_mhz(350.0) == "350 MHz"
    assert format_percent(None) == "N/A"
    assert format_percent(14.2, 0) == "14%"
    assert format_uptime(2 * 86400 + 14 * 3600 + 37 * 60) == "2d 14h 37m"
    assert format_runtime(2 * 3600 + 16 * 60 + 42) == "2:16:42"
    assert detailed_status("sleeping") == "S (Schlafend)"

    bar = render_bar(50.0, 20)
    assert len(bar.plain) == 20

    graph = render_braille_graph([10, 25, 60, 40, 80, 30], width=24, height=3)
    lines = graph.plain.splitlines()
    assert len(lines) == 3
    assert all(len(line) == 24 for line in lines)
