"""Interactive Noir 2D Terminal Treemap & Proportional Fallback Bar Visualization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.message import Message
from textual.widgets import Static

from void_monitor.formatting import (
    COLOR_ACCENT,
    COLOR_ACCENT_DIM,
    COLOR_BG,
    COLOR_BORDER,
    COLOR_DIM,
    COLOR_GREY,
    COLOR_RED,
    COLOR_WHITE,
    format_bytes,
)

_MIN_RECT_W = 8
_MIN_RECT_H = 3
_COMPACT_MIN_W = 44
_COMPACT_MIN_H = 6


@dataclass(slots=True)
class TreemapItem:
    """Single item displayed as a proportional rectangle or bar in the Storage Treemap."""

    key: str
    label: str
    size_bytes: int
    kind: str  # "file" | "dir" | "pkg" | "cat"
    share_pct: float = 0.0
    is_protected: bool = False
    type_badge: str = ""


@dataclass(slots=True)
class TreemapRect:
    """Computed 2D terminal cell bounds for one TreemapItem."""

    item: TreemapItem
    index: int
    x: int
    y: int
    w: int
    h: int


def compute_treemap_rects(
    items: Sequence[TreemapItem],
    width: int,
    height: int,
    max_items: int = 12,
) -> list[TreemapRect]:
    """Subdivide (width x height) into non-overlapping proportional 2D rectangles."""
    if not items or width <= 0 or height <= 0:
        return []

    indexed = list(enumerate(items[:max_items]))
    # Sort descending by size for clean partition hierarchy while preserving original item index
    indexed.sort(key=lambda pair: pair[1].size_bytes, reverse=True)
    weights = [max(1, it.size_bytes) for _, it in indexed]
    rects: list[TreemapRect] = []

    def _subdivide(
        sub: list[tuple[int, TreemapItem]],
        sub_w: list[int],
        x: int,
        y: int,
        w: int,
        h: int,
    ) -> None:
        if not sub or w <= 0 or h <= 0:
            return
        if len(sub) == 1:
            orig_idx, item = sub[0]
            rects.append(TreemapRect(item=item, index=orig_idx, x=x, y=y, w=w, h=h))
            return

        # Terminal character cells are roughly 2x taller than wide
        can_split_x = w >= _MIN_RECT_W * 2
        can_split_y = h >= _MIN_RECT_H * 2
        if not can_split_x and not can_split_y:
            # Too small for two bordered boxes; render dominant box cleanly
            orig_idx, item = sub[0]
            rects.append(TreemapRect(item=item, index=orig_idx, x=x, y=y, w=w, h=h))
            return

        split_horiz = (can_split_x and (w >= h * 2 or not can_split_y))
        total = sum(sub_w)
        half = total / 2.0
        best_k = 1
        best_diff = abs(sub_w[0] - half)
        running = sub_w[0]
        for k in range(1, len(sub)):
            if k > 1:
                running += sub_w[k - 1]
            diff = abs(running - half)
            if diff < best_diff:
                best_diff = diff
                best_k = k

        left_sum = sum(sub_w[:best_k])
        ratio = left_sum / max(1, total)

        if split_horiz:
            w1 = round(w * ratio)
            w1 = max(_MIN_RECT_W, min(w - _MIN_RECT_W, w1))
            w2 = w - w1
            _subdivide(sub[:best_k], sub_w[:best_k], x, y, w1, h)
            _subdivide(sub[best_k:], sub_w[best_k:], x + w1, y, w2, h)
        else:
            h1 = round(h * ratio)
            h1 = max(_MIN_RECT_H, min(h - _MIN_RECT_H, h1))
            h2 = h - h1
            _subdivide(sub[:best_k], sub_w[:best_k], x, y, w, h1)
            _subdivide(sub[best_k:], sub_w[best_k:], x, y + h1, w, h2)

    _subdivide(indexed, weights, 0, 0, width, height)
    return rects


class StorageTreemap(Static):
    """Interactive 2D Noir Treemap with click/keyboard selection and compact bar fallback."""

    can_focus = True

    BINDINGS = [
        Binding("left", "prev_item", "Vorheriges"),
        Binding("up", "prev_item", "Vorheriges"),
        Binding("right", "next_item", "Nächstes"),
        Binding("down", "next_item", "Nächstes"),
        Binding("enter", "activate_item", "Öffnen/Aktion"),
    ]

    class ItemSelected(Message):
        """Posted when the user clicks or navigates to a Treemap item."""

        def __init__(self, treemap: StorageTreemap, index: int, item: TreemapItem) -> None:
            self.treemap = treemap
            self.index = index
            self.item = item
            super().__init__()

        @property
        def control(self) -> StorageTreemap:
            return self.treemap

    class ItemActivated(Message):
        """Posted when the user double-clicks or presses Enter on a Treemap item."""

        def __init__(self, treemap: StorageTreemap, index: int, item: TreemapItem) -> None:
            self.treemap = treemap
            self.index = index
            self.item = item
            super().__init__()

        @property
        def control(self) -> StorageTreemap:
            return self.treemap

    def __init__(self, id: str | None = None, classes: str | None = None) -> None:
        super().__init__("", id=id, classes=classes)
        self._items: list[TreemapItem] = []
        self._selected_index: int = 0
        self._rects: list[TreemapRect] = []
        self._compact_row_indices: list[int] = []

    @property
    def items(self) -> list[TreemapItem]:
        return self._items

    @property
    def selected_index(self) -> int:
        return self._selected_index

    @property
    def is_compact_fallback(self) -> bool:
        w, h = self._viewport_dims()
        return w < _COMPACT_MIN_W or h < _COMPACT_MIN_H

    def _viewport_dims(self) -> tuple[int, int]:
        w = self.content_region.width or self.size.width
        h = self.content_region.height or self.size.height
        if w <= 0 or h <= 0:
            return (64, 8)
        return (w, h)

    def set_items(self, items: Sequence[TreemapItem], selected_index: int = 0) -> None:
        self._items = list(items)
        if not self._items:
            self._selected_index = 0
            self._rects = []
            self._compact_row_indices = []
        else:
            self._selected_index = max(0, min(len(self._items) - 1, selected_index))
        self.refresh()

    def set_selected_index(self, index: int) -> None:
        if not self._items:
            return
        clamped = max(0, min(len(self._items) - 1, index))
        if clamped != self._selected_index:
            self._selected_index = clamped
            self.refresh()

    def _navigable_indices(self) -> list[int]:
        if self._rects and not self.is_compact_fallback:
            return sorted({r.index for r in self._rects})
        if self._compact_row_indices:
            return list(self._compact_row_indices)
        return list(range(len(self._items)))

    def action_prev_item(self) -> None:
        nav = self._navigable_indices()
        if not nav:
            return
        try:
            pos = nav.index(self._selected_index)
            new_idx = nav[max(0, pos - 1)]
        except ValueError:
            new_idx = nav[0]
        if new_idx != self._selected_index:
            self._selected_index = new_idx
            self.refresh()
        self.post_message(self.ItemSelected(self, self._selected_index, self._items[self._selected_index]))

    def action_next_item(self) -> None:
        nav = self._navigable_indices()
        if not nav:
            return
        try:
            pos = nav.index(self._selected_index)
            new_idx = nav[min(len(nav) - 1, pos + 1)]
        except ValueError:
            new_idx = nav[0]
        if new_idx != self._selected_index:
            self._selected_index = new_idx
            self.refresh()
        self.post_message(self.ItemSelected(self, self._selected_index, self._items[self._selected_index]))

    def action_activate_item(self) -> None:
        if 0 <= self._selected_index < len(self._items):
            self.post_message(self.ItemActivated(self, self._selected_index, self._items[self._selected_index]))

    def on_click(self, event: events.Click) -> None:
        if not self._items:
            return
        self.focus()
        cx = max(0, int(event.x))
        cy = max(0, int(event.y))
        hit_idx: int | None = None

        if self.is_compact_fallback or not self._rects:
            if 0 <= cy < len(self._compact_row_indices):
                hit_idx = self._compact_row_indices[cy]
        else:
            for r in self._rects:
                if r.x <= cx < r.x + r.w and r.y <= cy < r.y + r.h:
                    hit_idx = r.index
                    break

        if hit_idx is not None and 0 <= hit_idx < len(self._items):
            self._selected_index = hit_idx
            self.refresh()
            self.post_message(self.ItemSelected(self, hit_idx, self._items[hit_idx]))
            if event.chain >= 2:
                self.post_message(self.ItemActivated(self, hit_idx, self._items[hit_idx]))

    def _rect_styles(self, item: TreemapItem, is_sel: bool) -> tuple[str, str, str, str]:
        """Return (bg, border_style, title_style, meta_style) using Noir tokens."""
        if is_sel:
            bg = "#20232a"
            return (
                bg,
                f"bold {COLOR_ACCENT} on {bg}",
                f"bold #ffffff on {bg}",
                f"bold {COLOR_ACCENT} on {bg}",
            )
        if item.is_protected:
            bg = "#191214"
            return (bg, f"{COLOR_RED} on {bg}", f"{COLOR_WHITE} on {bg}", f"{COLOR_GREY} on {bg}")
        if item.kind == "pkg":
            bg = "#18191e"
            return (bg, f"{COLOR_ACCENT_DIM} on {bg}", f"bold {COLOR_ACCENT} on {bg}", f"{COLOR_WHITE} on {bg}")
        if item.kind == "dir":
            bg = "#15181e"
            return (bg, f"#565c66 on {bg}", f"{COLOR_ACCENT} on {bg}", f"{COLOR_GREY} on {bg}")
        bg = "#111419"
        return (bg, f"{COLOR_BORDER} on {bg}", f"{COLOR_WHITE} on {bg}", f"{COLOR_GREY} on {bg}")

    def _render_compact_bars(self, width: int, height: int) -> Text:
        """Clean proportional bar fallback for compact terminals (<44 cols or <6 rows)."""
        out = Text()
        max_bytes = max(1, max(it.size_bytes for it in self._items))
        self._rects = []
        self._compact_row_indices = []
        rows_to_draw = min(height, len(self._items))
        size_w = 14 if width >= 44 else 11
        bar_w = max(4, min(18, width // 4))
        label_w = max(8, width - size_w - bar_w - 4)

        for idx in range(rows_to_draw):
            it = self._items[idx]
            self._compact_row_indices.append(idx)
            is_sel = idx == self._selected_index
            marker = "▸ " if is_sel else "  "
            if it.type_badge:
                badge = f"[{it.type_badge}] " if width >= 54 else f"[{it.type_badge[0]}] "
            else:
                badge = ""
            raw_lbl = f"{badge}{it.label}"
            lbl = (raw_lbl[: label_w - 1] + "…") if len(raw_lbl) > label_w else raw_lbl.ljust(label_w)
            fill = round((max(0, it.size_bytes) / max_bytes) * bar_w)
            fill = max(1 if it.size_bytes > 0 else 0, min(bar_w, fill))

            row_style = f"bold {COLOR_ACCENT}" if is_sel else (COLOR_RED if it.is_protected else COLOR_WHITE)
            bar_style = COLOR_ACCENT if (is_sel or it.kind in {"dir", "pkg"}) else COLOR_WHITE
            out.append(marker, style=f"bold {COLOR_ACCENT}" if is_sel else COLOR_DIM)
            out.append(lbl + " ", style=row_style)
            out.append("█" * fill, style=bar_style)
            out.append("░" * (bar_w - fill), style=COLOR_DIM)
            pct_part = f" {it.share_pct:3.0f}%" if width >= 44 else ""
            size_txt = f" {format_bytes(it.size_bytes, 1):>8}{pct_part}"
            out.append(
                size_txt[: max(0, width - len(marker) - label_w - 1 - bar_w)],
                style=COLOR_GREY if not is_sel else COLOR_ACCENT,
            )
            if idx < rows_to_draw - 1:
                out.append("\n")
        return out

    def render(self) -> Text:
        w, h = self._viewport_dims()
        if not self._items:
            return Text("Keine Elemente für grafische Speicheransicht vorhanden.", style=COLOR_DIM)

        if w < _COMPACT_MIN_W or h < _COMPACT_MIN_H:
            return self._render_compact_bars(w, h)

        rects = compute_treemap_rects(self._items, w, h, max_items=12)
        self._rects = rects
        self._compact_row_indices = []

        chars: list[list[str]] = [[" " for _ in range(w)] for _ in range(h)]
        default_st = f"{COLOR_DIM} on {COLOR_BG}"
        styles: list[list[str]] = [[default_st for _ in range(w)] for _ in range(h)]

        # Paint unselected rectangles first, then selected last so its highlighted frame is crisp
        ordered = sorted(rects, key=lambda r: 1 if r.index == self._selected_index else 0)
        for r in ordered:
            is_sel = r.index == self._selected_index
            _bg, b_st, t_st, m_st = self._rect_styles(r.item, is_sel)
            tl, hz, tr, vt, bl, br = ("┏", "━", "┓", "┃", "┗", "┛") if is_sel else ("┌", "─", "┐", "│", "└", "┘")

            x0, y0, rw, rh = r.x, r.y, r.w, r.h
            x1, y1 = min(w - 1, x0 + rw - 1), min(h - 1, y0 + rh - 1)

            for py in range(y0, y1 + 1):
                for px in range(x0, x1 + 1):
                    styles[py][px] = b_st
                    chars[py][px] = " "

            if rw >= 2 and rh >= 2:
                for px in range(x0 + 1, x1):
                    chars[y0][px] = hz
                    chars[y1][px] = hz
                for py in range(y0 + 1, y1):
                    chars[py][x0] = vt
                    chars[py][x1] = vt
                chars[y0][x0] = tl
                chars[y0][x1] = tr
                chars[y1][x0] = bl
                chars[y1][x1] = br

            inner_w = rw - 2
            if inner_w > 0 and rh >= 3:
                badge = f"[{r.item.type_badge}] " if r.item.type_badge and inner_w >= 14 else ""
                size_s = format_bytes(r.item.size_bytes, 1)
                pct_s = f" {r.item.share_pct:.0f}%" if inner_w >= 16 else ""
                meta_line = f"{size_s}{pct_s}"

                if rh == 3:
                    # Single interior row: combine label + size
                    avail = max(1, inner_w - len(meta_line) - 1) if inner_w > len(meta_line) + 4 else inner_w
                    lbl = f"{badge}{r.item.label}"
                    if len(lbl) > avail:
                        lbl = lbl[: max(1, avail - 1)] + "…"
                    combined = f"{lbl} {meta_line}" if inner_w > len(lbl) + len(meta_line) + 1 else lbl
                    for i, ch in enumerate(combined[:inner_w]):
                        chars[y0 + 1][x0 + 1 + i] = ch
                        styles[y0 + 1][x0 + 1 + i] = t_st
                else:
                    lbl = f"{badge}{r.item.label}"
                    if len(lbl) > inner_w:
                        lbl = lbl[: max(1, inner_w - 1)] + "…"
                    for i, ch in enumerate(lbl):
                        chars[y0 + 1][x0 + 1 + i] = ch
                        styles[y0 + 1][x0 + 1 + i] = t_st

                    if len(meta_line) > inner_w:
                        meta_line = meta_line[:inner_w]
                    for i, ch in enumerate(meta_line):
                        chars[y0 + 2][x0 + 1 + i] = ch
                        styles[y0 + 2][x0 + 1 + i] = m_st

        # Convert 2D grid to run-length Rich Text
        text = Text()
        for row_idx in range(h):
            row_chars = chars[row_idx]
            row_styles = styles[row_idx]
            start = 0
            cur_st = row_styles[0]
            for col in range(1, w):
                if row_styles[col] != cur_st:
                    text.append("".join(row_chars[start:col]), style=cur_st)
                    start = col
                    cur_st = row_styles[col]
            text.append("".join(row_chars[start:w]), style=cur_st)
            if row_idx < h - 1:
                text.append("\n")
        return text
