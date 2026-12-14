"""Formatting, Noir color helpers, horizontal bars, and Braille line graphs."""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from rich.text import Text

# Noir Palette Constants
COLOR_BG = "#0b0c0e"
COLOR_PANEL = "#111316"
COLOR_BORDER = "#3a3d42"
COLOR_WHITE = "#e6e8ec"
COLOR_GREY = "#8c919a"
COLOR_DIM = "#52565e"
COLOR_ACCENT = "#e0b83a"
COLOR_ACCENT_DIM = "#8a7124"
COLOR_GREEN = "#5cb870"
COLOR_RED = "#d9534f"

# Braille dot bit masks: (col 0..1, row 0..3 from top)
_BRAILLE_DOTS = (
    (0x01, 0x08),
    (0x02, 0x10),
    (0x04, 0x20),
    (0x40, 0x80),
)

_STATUS_SHORT: dict[str, str] = {
    "running": "R",
    "sleeping": "S",
    "disk-sleep": "D",
    "stopped": "T",
    "tracing-stop": "t",
    "zombie": "Z",
    "dead": "X",
    "wake-kill": "K",
    "waking": "W",
    "idle": "I",
    "parked": "P",
}

_STATUS_LABEL_DE: dict[str, str] = {
    "R": "Laufend",
    "S": "Schlafend",
    "D": "I/O-Wartezeit",
    "T": "Pausiert",
    "t": "Debug-Stopp",
    "Z": "Zombie",
    "X": "Beendet",
    "I": "Leerlauf",
    "W": "Aufwachend",
    "P": "Geparkt",
}


def format_bytes(num_bytes: Optional[float], decimals: int = 1, compact: bool = False) -> str:
    """Format a byte count into human-readable units."""
    if num_bytes is None:
        return "N/A"
    val = float(max(0.0, num_bytes))
    units = ("B", "K", "M", "G", "T", "P") if compact else ("B", "KB", "MB", "GB", "TB", "PB")
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(val)}{'' if compact else ' '}{units[idx]}"
    if compact:
        if val >= 100:
            return f"{val:.0f}{units[idx]}"
        return f"{val:.{decimals}f}{units[idx]}" if idx >= 3 else f"{val:.0f}{units[idx]}"
    return f"{val:.{decimals}f} {units[idx]}"


def format_rate(bytes_per_sec: Optional[float]) -> str:
    """Format a throughput rate in B/s, KB/s, MB/s, GB/s."""
    if bytes_per_sec is None:
        return "N/A"
    val = float(max(0.0, bytes_per_sec))
    units = ("B/s", "KB/s", "MB/s", "GB/s")
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(val)} B/s"
    if val >= 100:
        return f"{val:.0f} {units[idx]}"
    return f"{val:.1f} {units[idx]}"


def format_uptime(seconds: float) -> str:
    """Format uptime as '2d 14h 37m' or '4h 12m' or '18m 05s'."""
    total = int(max(0, seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs:02d}s"


def format_runtime(seconds: float) -> str:
    """Format process runtime as H:MM:SS."""
    total = int(max(0, seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


def format_timestamp(epoch: float) -> str:
    """Format epoch time as DD.MM.YYYY HH:MM:SS."""
    if not epoch or epoch <= 0:
        return "N/A"
    try:
        return datetime.fromtimestamp(epoch).strftime("%d.%m.%Y %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return "N/A"


def format_freq_mhz(mhz: Optional[float]) -> str:
    """Format frequency in GHz or MHz."""
    if mhz is None or mhz <= 0:
        return "N/A"
    if mhz >= 1000.0:
        return f"{mhz / 1000.0:.2f} GHz"
    return f"{mhz:.0f} MHz"


def format_temp(temp_c: Optional[float]) -> str:
    """Format temperature in Celsius or N/A."""
    if temp_c is None:
        return "N/A"
    return f"{temp_c:.0f}°C"


def format_percent(val: Optional[float], decimals: int = 0) -> str:
    """Format percentage or N/A."""
    if val is None:
        return "N/A"
    return f"{val:.{decimals}f}%"


def short_status(psutil_status: str) -> str:
    """Map psutil status string to single-letter Linux proc state."""
    return _STATUS_SHORT.get(psutil_status.lower(), psutil_status[:1].upper() or "?")


def detailed_status(psutil_status: str) -> str:
    """Format status as 'S (Schlafend)'."""
    code = short_status(psutil_status)
    label = _STATUS_LABEL_DE.get(code, psutil_status)
    return f"{code} ({label})"


def metric_color(
    value: Optional[float],
    warn: float,
    crit: float,
    normal_color: str = COLOR_WHITE,
) -> str:
    """Select Noir semantic color based on warning/critical thresholds."""
    if value is None:
        return COLOR_GREY
    if value >= crit:
        return COLOR_RED
    if value >= warn:
        return COLOR_ACCENT
    return normal_color


def render_bar(percent: float, width: int, fill_color: str = COLOR_ACCENT) -> Text:
    """Render a sleek horizontal bar using thick half-block/full-block characters."""
    width = max(4, width)
    clamped = max(0.0, min(100.0, percent))
    filled = int(round((clamped / 100.0) * width))
    empty = width - filled
    text = Text()
    if filled > 0:
        text.append("━" * filled, style=f"bold {fill_color}")
    if empty > 0:
        text.append("━" * empty, style=COLOR_DIM)
    return text


def render_braille_graph(
    values: Sequence[float],
    width: int,
    height: int = 3,
    min_val: float = 0.0,
    max_val: Optional[float] = 100.0,
    line_color: str = COLOR_ACCENT,
    baseline_color: str = COLOR_DIM,
) -> Text:
    """Render a smooth, thin Braille line chart suitable for dark Noir panels.

    Each character cell holds 2x4 sub-pixels (2 columns, 4 vertical dots),
    producing crisp continuous curves across `width` chars x `height` lines.
    """
    width = max(4, width)
    height = max(1, height)
    px_w = width * 2
    px_h = height * 4

    # Prepare resampled data points across px_w horizontal subpixels
    if not values:
        samples = [0.0] * px_w
    else:
        raw = [float(v) for v in values[-px_w:]]
        if len(raw) < px_w:
            # Right-align recent history, pad left with oldest/zero
            pad = [0.0] * (px_w - len(raw))
            samples = pad + raw
        else:
            samples = raw

    if max_val is None:
        peak = max(samples) if samples else 1.0
        hi = max(peak * 1.15, 1.0)
    else:
        hi = max(max_val, min_val + 1e-6)
    lo = min_val

    # Grid of Braille bitmasks: height rows x width cols
    grid = [[0] * width for _ in range(height)]

    def to_y(val: float) -> int:
        norm = (val - lo) / (hi - lo)
        norm = max(0.0, min(1.0, norm))
        # row 0 is top, px_h - 1 is bottom
        return int(round((1.0 - norm) * (px_h - 1)))

    prev_y: Optional[int] = None
    for x in range(px_w):
        y = to_y(samples[x])
        if prev_y is None:
            ys = [y]
        else:
            step = 1 if y >= prev_y else -1
            ys = list(range(prev_y, y + step, step))
        for py in ys:
            cell_row = py // 4
            sub_row = py % 4
            cell_col = x // 2
            sub_col = x % 2
            if 0 <= cell_row < height and 0 <= cell_col < width:
                grid[cell_row][cell_col] |= _BRAILLE_DOTS[sub_row][sub_col]
        prev_y = y

    out = Text()
    for r in range(height):
        is_bottom = r == height - 1
        run_chars: list[str] = []
        run_is_base: Optional[bool] = None

        for c in range(width):
            bits = grid[r][c]
            cell_is_base = is_bottom and bits == 0
            ch = chr(0x2800 | 0x40 | 0x80) if cell_is_base else chr(0x2800 + bits)
            if run_is_base is None:
                run_is_base = cell_is_base
                run_chars.append(ch)
            elif cell_is_base == run_is_base:
                run_chars.append(ch)
            else:
                out.append("".join(run_chars), style=baseline_color if run_is_base else line_color)
                run_chars = [ch]
                run_is_base = cell_is_base

        if run_chars:
            out.append("".join(run_chars), style=baseline_color if run_is_base else line_color)
        if r < height - 1:
            out.append("\n")
    return out
