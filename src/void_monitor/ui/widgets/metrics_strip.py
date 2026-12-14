"""Compact single-row Noir telemetry strip: CPU | GPU | RAM | DISK | NET."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Static

from void_monitor.config import ThresholdConfig
from void_monitor.formatting import (
    COLOR_ACCENT,
    COLOR_DIM,
    COLOR_GREY,
    COLOR_WHITE,
    format_bytes,
    format_freq_mhz,
    format_percent,
    format_rate,
    format_temp,
    metric_color,
    render_bar,
    render_braille_graph,
)
from void_monitor.models import (
    CpuMetrics,
    DiskMetrics,
    GpuMetrics,
    MemoryMetrics,
    NetworkMetrics,
    TelemetrySnapshot,
)


def _join_lr(left: Text, right: Text, width: int) -> Text:
    line = Text()
    avail = max(1, width - len(right) - 1)
    if len(left) > avail:
        trimmed = left[: max(1, avail - 1)]
        trimmed.append("…", style=COLOR_GREY)
        line.append_text(trimmed)
    else:
        line.append_text(left)
    gap = max(1, width - len(line) - len(right))
    line.append(" " * gap)
    line.append_text(right)
    return line


class _CachedCard(Static):
    """Static metric card that skips DOM repaints when rendered text and spans are identical."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._last_render_key: Optional[tuple] = None

    def _update_if_changed(self, text: Text) -> None:
        key = (text.plain, tuple((s.start, s.end, s.style) for s in text.spans))
        if key == self._last_render_key:
            return
        self._last_render_key = key
        self.update(text)


class CpuCard(_CachedCard):
    """CPU utilization, Braille curve, temperature, and frequency."""

    def __init__(self, thresholds: ThresholdConfig, **kwargs) -> None:
        super().__init__("", classes="metric-card", **kwargs)
        self._thr = thresholds
        self._cpu: Optional[CpuMetrics] = None

    def update_data(self, cpu: CpuMetrics) -> None:
        self._cpu = cpu
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def _redraw(self) -> None:
        w = max(6, self.content_size.width or 26)
        h = max(1, self.content_size.height or 3)
        cpu = self._cpu
        if cpu is None:
            self.update(Text("CPU …"[:w], style=COLOR_GREY))
            return

        pct_color = metric_color(cpu.total_percent, self._thr.cpu_warn, self._thr.cpu_crit)
        temp_color = metric_color(cpu.temperature_c, self._thr.temp_warn, self._thr.temp_crit, COLOR_ACCENT)

        hdr_l = Text("CPU", style=f"bold {COLOR_WHITE}")
        hdr_r = Text(f"{cpu.total_percent:.0f}%", style=f"bold {pct_color}")
        out = _join_lr(hdr_l, hdr_r, w)
        if h <= 1:
            self._update_if_changed(out)
            return

        temp_s = format_temp(cpu.temperature_c)
        freq_s = format_freq_mhz(cpu.freq_current_mhz)
        stat_lines = [
            Text(temp_s, style=temp_color),
            Text(freq_s, style=COLOR_GREY),
        ]
        stat_w = max(len(s) for s in stat_lines) + 1
        graph_rows = max(1, h - 1)
        graph_w = w - stat_w - 1

        if graph_w >= 6:
            graph = render_braille_graph(
                cpu.history, width=graph_w, height=graph_rows, min_val=0.0, max_val=100.0, line_color=COLOR_ACCENT
            )
            g_lines = graph.split("\n")
            for i in range(graph_rows):
                out.append("\n")
                gl = g_lines[i] if i < len(g_lines) else Text(" " * graph_w)
                out.append_text(gl)
                if i < len(stat_lines):
                    sl = stat_lines[i]
                    pad = max(1, w - len(gl) - len(sl))
                    out.append(" " * pad)
                    out.append_text(sl)
        else:
            out.append("\n")
            compact = Text()
            compact.append(temp_s, style=temp_color)
            if w >= len(temp_s) + len(freq_s) + 1:
                compact.append(" ", style=COLOR_DIM)
                compact.append(freq_s, style=COLOR_GREY)
            out.append_text(compact[:w])

        self._update_if_changed(out)


class GpuCard(_CachedCard):
    """GPU utilization, Braille curve, temperature, VRAM or clock."""

    def __init__(self, thresholds: ThresholdConfig, **kwargs) -> None:
        super().__init__("", classes="metric-card", **kwargs)
        self._thr = thresholds
        self._gpu: Optional[GpuMetrics] = None

    def update_data(self, gpu: GpuMetrics) -> None:
        self._gpu = gpu
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def _redraw(self) -> None:
        w = max(6, self.content_size.width or 26)
        h = max(1, self.content_size.height or 3)
        gpu = self._gpu
        if gpu is None:
            self.update(Text("GPU …"[:w], style=COLOR_GREY))
            return

        pct_color = metric_color(gpu.utilization_percent, self._thr.gpu_warn, self._thr.gpu_crit)
        temp_color = metric_color(gpu.temperature_c, self._thr.temp_warn, self._thr.temp_crit, COLOR_ACCENT)

        hdr_l = Text("GPU", style=f"bold {COLOR_WHITE}")
        if w >= 26 and gpu.available and gpu.vendor != "N/A":
            hdr_l.append(f" {gpu.vendor}", style=COLOR_GREY)
        hdr_r = Text(format_percent(gpu.utilization_percent, 0), style=f"bold {pct_color}")
        out = _join_lr(hdr_l, hdr_r, w)
        if h <= 1:
            self._update_if_changed(out)
            return

        temp_s = format_temp(gpu.temperature_c)
        if gpu.vram_used_bytes is not None and gpu.vram_total_bytes is not None:
            sub_s = f"{format_bytes(gpu.vram_used_bytes, 1, compact=True)}/{format_bytes(gpu.vram_total_bytes, 0, compact=True)}"
        elif gpu.freq_current_mhz is not None:
            sub_s = f"{gpu.freq_current_mhz:.0f} MHz"
        else:
            sub_s = "N/A"

        stat_lines = [
            Text(temp_s, style=temp_color if gpu.temperature_c is not None else COLOR_GREY),
            Text(sub_s, style=COLOR_GREY),
        ]
        stat_w = max(len(s) for s in stat_lines) + 1
        graph_rows = max(1, h - 1)
        graph_w = w - stat_w - 1

        if graph_w >= 6:
            graph = render_braille_graph(
                gpu.history,
                width=graph_w,
                height=graph_rows,
                min_val=0.0,
                max_val=100.0,
                line_color=COLOR_ACCENT if gpu.available else COLOR_DIM,
            )
            g_lines = graph.split("\n")
            for i in range(graph_rows):
                out.append("\n")
                gl = g_lines[i] if i < len(g_lines) else Text(" " * graph_w)
                out.append_text(gl)
                if i < len(stat_lines):
                    sl = stat_lines[i]
                    pad = max(1, w - len(gl) - len(sl))
                    out.append(" " * pad)
                    out.append_text(sl)
        else:
            out.append("\n")
            out.append_text(Text(f"{temp_s} {sub_s}"[:w], style=COLOR_GREY))

        self._update_if_changed(out)


class RamCard(_CachedCard):
    """RAM usage bar, total/used, and Swap summary."""

    def __init__(self, thresholds: ThresholdConfig, **kwargs) -> None:
        super().__init__("", classes="metric-card", **kwargs)
        self._thr = thresholds
        self._mem: Optional[MemoryMetrics] = None

    def update_data(self, mem: MemoryMetrics) -> None:
        self._mem = mem
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def _redraw(self) -> None:
        w = max(6, self.content_size.width or 24)
        h = max(1, self.content_size.height or 3)
        mem = self._mem
        if mem is None:
            self.update(Text("RAM …"[:w], style=COLOR_GREY))
            return

        pct_color = metric_color(mem.ram_percent, self._thr.ram_warn, self._thr.ram_crit)
        bar_color = metric_color(mem.ram_percent, self._thr.ram_warn, self._thr.ram_crit, COLOR_ACCENT)

        used_s = f"{format_bytes(mem.ram_used_bytes, 1, compact=True)}/{format_bytes(mem.ram_total_bytes, 1, compact=True)}"
        hdr_l = Text("RAM", style=f"bold {COLOR_WHITE}")
        if w >= len(used_s) + 10:
            hdr_l.append(f" {used_s}", style=COLOR_GREY)
        hdr_r = Text(f"{mem.ram_percent:.0f}%", style=f"bold {pct_color}")
        out = _join_lr(hdr_l, hdr_r, w)
        if h <= 1:
            self._update_if_changed(out)
            return

        out.append("\n")
        out.append_text(render_bar(mem.ram_percent, w, fill_color=bar_color))

        if h >= 3:
            out.append("\n")
            if mem.swap_total_bytes > 0:
                sw = f"Swap {format_bytes(mem.swap_used_bytes, 1, compact=True)}/{format_bytes(mem.swap_total_bytes, 1, compact=True)} ({mem.swap_percent:.0f}%)"
                out.append(sw[:w], style=COLOR_GREY)
            else:
                av = f"Frei: {format_bytes(mem.ram_available_bytes, 1)}"
                out.append(av[:w], style=COLOR_GREY)

        self._update_if_changed(out)


class DiskCard(_CachedCard):
    """Disk usage %, I/O Braille curve, and real-time R/W speeds."""

    def __init__(self, disk_label: str = "SSD", **kwargs) -> None:
        super().__init__("", classes="metric-card", **kwargs)
        self._label = disk_label
        self._disk: Optional[DiskMetrics] = None

    def update_data(self, disk: DiskMetrics) -> None:
        self._disk = disk
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def _redraw(self) -> None:
        w = max(6, self.content_size.width or 26)
        h = max(1, self.content_size.height or 3)
        disk = self._disk
        if disk is None:
            self.update(Text("DISK …"[:w], style=COLOR_GREY))
            return

        pct_color = metric_color(disk.used_percent, 80.0, 92.0)
        hdr_l = Text("DISK", style=f"bold {COLOR_WHITE}")
        if w >= 24:
            hdr_l.append(f" ({self._label})", style=COLOR_GREY)
        hdr_r = Text(f"{disk.used_percent:.0f}%", style=f"bold {pct_color}")
        out = _join_lr(hdr_l, hdr_r, w)
        if h <= 1:
            self._update_if_changed(out)
            return

        r_line = Text(f"R:{format_rate(disk.read_bytes_per_sec)}", style=COLOR_WHITE)
        w_line = Text(f"W:{format_rate(disk.write_bytes_per_sec)}", style=COLOR_GREY)
        stat_lines = [r_line, w_line]
        stat_w = max(len(s) for s in stat_lines) + 1
        graph_rows = max(1, h - 1)
        graph_w = w - stat_w - 1

        if graph_w >= 6:
            graph = render_braille_graph(
                disk.history, width=graph_w, height=graph_rows, min_val=0.0, max_val=None, line_color=COLOR_ACCENT
            )
            g_lines = graph.split("\n")
            for i in range(graph_rows):
                out.append("\n")
                gl = g_lines[i] if i < len(g_lines) else Text(" " * graph_w)
                out.append_text(gl)
                if i < len(stat_lines):
                    sl = stat_lines[i]
                    pad = max(1, w - len(gl) - len(sl))
                    out.append(" " * pad)
                    out.append_text(sl)
        else:
            out.append("\n")
            out.append_text(r_line[:w])
            if h >= 3:
                out.append("\n")
                out.append_text(w_line[:w])

        self._update_if_changed(out)


class NetworkCard(_CachedCard):
    """Network live download/upload rates and Braille traffic sparkline."""

    def __init__(self, **kwargs) -> None:
        super().__init__("", classes="metric-card", **kwargs)
        self._net: Optional[NetworkMetrics] = None

    def update_data(self, net: NetworkMetrics) -> None:
        self._net = net
        self._redraw()

    def on_resize(self) -> None:
        if getattr(self.app, "_resizing", False):
            return
        self._redraw()

    def _redraw(self) -> None:
        w = max(6, self.content_size.width or 28)
        h = max(1, self.content_size.height or 3)
        net = self._net
        if net is None:
            self.update(Text("NET …"[:w], style=COLOR_GREY))
            return

        dl = format_rate(net.download_bytes_per_sec)
        ul = format_rate(net.upload_bytes_per_sec)

        hdr_l = Text("NET", style=f"bold {COLOR_WHITE}")
        hdr_r = Text()
        if w <= 12:
            # Super compact for 80x22: show short download without overflowing
            dl_short = dl.replace(" ", "").replace("/s", "")
            hdr_r.append("↓", style=COLOR_ACCENT)
            hdr_r.append(dl_short, style=COLOR_WHITE)
        else:
            hdr_r.append("↓", style=COLOR_ACCENT)
            hdr_r.append(dl, style=COLOR_WHITE)
            if w >= len(dl) + len(ul) + 8:
                hdr_r.append(" ↑", style=COLOR_GREY)
                hdr_r.append(ul, style=COLOR_GREY)

        out = _join_lr(hdr_l, hdr_r, w)
        if h <= 1:
            self._update_if_changed(out)
            return

        graph_rows = max(1, h - 1)
        if w >= 16:
            graph = render_braille_graph(
                net.history, width=w, height=graph_rows, min_val=0.0, max_val=None, line_color=COLOR_ACCENT
            )
            out.append("\n")
            out.append_text(graph)
        else:
            out.append("\n")
            u_txt = Text()
            u_txt.append("↑ ", style=COLOR_GREY)
            u_txt.append(ul, style=COLOR_GREY)
            out.append_text(u_txt[:w])

        self._update_if_changed(out)


class MetricsStrip(Horizontal):
    """Single-row 5-card telemetry strip: CPU | GPU | RAM | DISK | NET."""

    def __init__(self, thresholds: ThresholdConfig, disk_label: str = "SSD", **kwargs) -> None:
        super().__init__(id="metrics-container", **kwargs)
        self.cpu_card = CpuCard(thresholds, id="cpu-card")
        self.gpu_card = GpuCard(thresholds, id="gpu-card")
        self.ram_card = RamCard(thresholds, id="ram-card")
        self.disk_card = DiskCard(disk_label=disk_label, id="disk-card")
        self.net_card = NetworkCard(id="net-card")

    def compose(self) -> ComposeResult:
        yield self.cpu_card
        yield self.gpu_card
        yield self.ram_card
        yield self.disk_card
        yield self.net_card

    def update_snapshot(self, snap: TelemetrySnapshot) -> None:
        self.cpu_card.update_data(snap.cpu)
        self.gpu_card.update_data(snap.gpu)
        self.ram_card.update_data(snap.memory)
        self.disk_card.update_data(snap.disk)
        self.net_card.update_data(snap.network)

    def redraw_for_resize(self) -> None:
        self.cpu_card._redraw()
        self.gpu_card._redraw()
        self.ram_card._redraw()
        self.disk_card._redraw()
        self.net_card._redraw()
