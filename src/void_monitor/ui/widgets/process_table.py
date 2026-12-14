"""Compact Noir process list & tree table widget with stable selection and native scrolling."""

from __future__ import annotations

from typing import Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.coordinate import Coordinate
from textual.geometry import Size
from textual.message import Message
from textual.widgets import DataTable, Input, Static
from textual.widgets._data_table import Row, RowKey
from textual._two_way_dict import TwoWayDict

from void_monitor.formatting import (
    COLOR_ACCENT,
    COLOR_DIM,
    COLOR_GREEN,
    COLOR_GREY,
    COLOR_RED,
    COLOR_WHITE,
    format_bytes,
    format_rate,
    short_status,
)
from void_monitor.models import ProcessEntry
from void_monitor.processes.manager import ProcessFilter

_SORT_LABELS = {
    "cpu": "CPU",
    "ram": "RAM",
    "mem": "RAM",
    "gpu": "GPU",
    "disk_io": "Disk I/O",
    "pid": "PID",
    "name": "Prozess",
    "runtime": "Laufzeit",
    "user": "Benutzer",
}

_FILTER_LABELS = {
    "all": "Alle",
    "user": "Eigene",
    "active": "Aktiv",
    "high_mem": "RAM ≥1%",
    "root": "Root",
}


class ProcessDataTable(DataTable):
    """DataTable subclass that decouples background telemetry updates from scroll & cursor jumps.

    - Preserves native Textual mouse-wheel scrolling and keyboard navigation.
    - Never calls `clear()` or `_scroll_cursor_into_view()` during background refreshes.
    - Updates rows & sort order in-place while keeping scroll_y and scroll_target_y intact.
    """

    def __init__(self, **kwargs) -> None:
        self._syncing_rows: bool = False
        self._last_row_snapshot: list[tuple[RowKey, tuple]] = []
        super().__init__(**kwargs)

    def watch_cursor_coordinate(
        self, old_coordinate: Coordinate, new_coordinate: Coordinate
    ) -> None:
        if self._syncing_rows:
            # Update visual row highlight silently without scheduling _scroll_cursor_into_view
            # or emitting spurious highlight events during telemetry sync.
            if old_coordinate != new_coordinate and self.cursor_type == "row":
                if self.is_valid_row_index(old_coordinate.row):
                    self.refresh_row(old_coordinate.row)
                if self.is_valid_row_index(new_coordinate.row):
                    self.refresh_row(new_coordinate.row)
            return
        super().watch_cursor_coordinate(old_coordinate, new_coordinate)

    def _scroll_cursor_into_view(self, animate: bool = False) -> None:
        if self._syncing_rows:
            return
        super()._scroll_cursor_into_view(animate=animate)

    def sync_rows(
        self,
        rows_data: list[tuple[str, tuple[object, ...]]],
        selected_index: Optional[int],
        row_sigs: Optional[list[tuple]] = None,
        force_full: bool = False,
    ) -> None:
        """Replace row data and order in-place with selective cache invalidation.

        Never resets scroll_y/scroll_target_y or triggers auto-follow.
        """
        ordered_cols = self.ordered_columns
        col_keys = [col.key for col in ordered_cols]

        new_rows: dict[RowKey, Row] = {}
        new_data: dict[RowKey, dict] = {}
        new_locations: dict[RowKey, int] = {}
        new_y_offsets: list[tuple[RowKey, int]] = []
        new_snapshot: list[tuple[RowKey, tuple]] = []
        empty_label = Text("")

        for idx, (key_str, cells) in enumerate(rows_data):
            rk = RowKey(key_str)
            new_locations[rk] = idx
            new_rows[rk] = Row(rk, 1, empty_label, False)
            new_data[rk] = {col_keys[c]: cells[c] for c in range(len(col_keys))}
            new_y_offsets.append((rk, 0))
            new_snapshot.append((rk, row_sigs[idx] if row_sigs is not None else (idx,)))

        old_snapshot = self._last_row_snapshot
        old_cursor_row = self.cursor_coordinate.row

        self._syncing_rows = True
        try:
            self.rows = new_rows
            self._data = new_data
            self._row_locations = TwoWayDict(new_locations)
            self._new_rows.clear()
            self._updated_cells.clear()
            self._require_update_dimensions = False

            # Recalculate virtual height directly (all rows have fixed height = 1)
            total_width = (
                sum(col.get_render_width(self) for col in self.columns.values())
                + self._row_label_column_width
            )
            header_h = self.header_height if self.show_header else 0
            new_virtual_h = len(new_rows) + header_h
            new_virtual_size = Size(total_width, new_virtual_h)
            size_changed = new_virtual_size != self.virtual_size
            if size_changed:
                self.virtual_size = new_virtual_size

            # Only clamp scroll_y if the list shrank shorter than current viewport offset;
            # never reset scroll_y or scroll_target_y during normal updates!
            view_h = max(1, self.scrollable_content_region.height)
            max_y = max(0, new_virtual_h - view_h)
            if self.scroll_y > max_y:
                self.scroll_y = float(max_y)
                self.scroll_target_y = float(max_y)

            # Update cursor coordinate to the selected PID's current row without auto-scrolling
            if selected_index is not None and len(new_rows) > 0:
                clamped_idx = max(0, min(selected_index, len(new_rows) - 1))
                new_coord = Coordinate(clamped_idx, self.cursor_coordinate.column)
            else:
                new_coord = Coordinate(0, 0)
            cursor_moved = new_coord != self.cursor_coordinate
            self.cursor_coordinate = new_coord

            # Determine changed row indices and keys for differential cache eviction
            can_partial = (
                not force_full
                and not size_changed
                and row_sigs is not None
                and len(old_snapshot) > 0
                and len(new_snapshot) == len(old_snapshot)
            )

            if can_partial:
                changed_indices: list[int] = []
                dirty_keys: set[RowKey] = set()
                for idx, (old_item, new_item) in enumerate(zip(old_snapshot, new_snapshot)):
                    if old_item != new_item:
                        changed_indices.append(idx)
                        dirty_keys.add(old_item[0])
                        dirty_keys.add(new_item[0])

                vis_start = max(0, int(self.scroll_y) - 1)
                vis_end = min(len(new_snapshot), vis_start + view_h + 2)
                vis_changed = [i for i in changed_indices if vis_start <= i < vis_end]

                if len(vis_changed) > max(10, view_h // 2):
                    can_partial = False

            if can_partial:
                self._ordered_row_cache.clear()
                self._offset_cache[self._update_count] = new_y_offsets

                # Evict ONLY dirty RowKeys from cell & row render caches
                if dirty_keys:
                    cell_cache = self._cell_render_cache
                    for ck in [k for k in cell_cache.keys() if k[0] in dirty_keys]:
                        cell_cache.discard(ck)
                    row_cache = self._row_render_cache
                    for rk_key in [k for k in row_cache.keys() if k[0] in dirty_keys]:
                        row_cache.discard(rk_key)

                # Evict ALL changed row indices (including off-screen rows) from
                # row_renderable & line caches so scrolling back never shows stale strips
                uc = self._update_count
                rr_cache = self._row_renderable_cache
                for idx in changed_indices:
                    rr_cache.discard((uc, idx))

                dirty_ys = {idx + header_h for idx in changed_indices}
                if cursor_moved:
                    dirty_ys.add(old_cursor_row + header_h)
                    dirty_ys.add(new_coord.row + header_h)
                if dirty_ys:
                    line_cache = self._line_cache
                    for lk in [k for k in line_cache.keys() if k[0] in dirty_ys]:
                        line_cache.discard(lk)

                # Schedule compositor region repaints ONLY for currently visible changed rows
                for idx in vis_changed:
                    self.refresh_row(idx)
            else:
                self._clear_caches()
                self._update_count += 1
                self.refresh()

            self._last_row_snapshot = new_snapshot
        finally:
            self._syncing_rows = False


class ProcessTablePanel(Vertical):
    """Compact main process table: PID | Prozess | CPU % | RAM | GPU % | Disk I/O | Status."""

    class ProcessSelected(Message):
        """Posted when the highlighted process changes."""

        def __init__(self, entry: Optional[ProcessEntry]) -> None:
            super().__init__()
            self.entry = entry

    class SearchChanged(Message):
        """Posted when search query changes."""

        def __init__(self, query: str) -> None:
            super().__init__()
            self.query = query

    class ProcessActivated(Message):
        """Posted when user presses Enter (or clicks active row) on a process."""

        def __init__(self, entry: ProcessEntry) -> None:
            super().__init__()
            self.entry = entry

    def __init__(self, **kwargs) -> None:
        super().__init__(id="process-panel", **kwargs)
        self._header = Static("", id="process-header")
        self._header.can_focus = False
        self._search_wrap = Vertical(id="search-bar")
        self._search_input = Input(
            placeholder="Prozess, PID, Benutzer oder Befehl suchen… (Enter = Anwenden, Esc = Schließen)",
            id="search-input",
        )
        self._table: ProcessDataTable = ProcessDataTable(
            id="process-table",
            cursor_type="row",
            zebra_stripes=False,
        )
        self._by_pid: dict[int, ProcessEntry] = {}
        self._ordered_pids: list[int] = []
        self._selected_pid: Optional[int] = None
        self._selected_row_idx: int = 0
        self._columns_initialized = False
        self._name_col_width: int = 20
        self._compact_ram: bool = False
        self._last_entries: list[ProcessEntry] = []
        self._last_total_count: int = 0
        self._last_view: Optional[ProcessFilter] = None
        self._last_hdr_sig: Optional[tuple] = None
        # pid -> (row_value_signature, formatted_7_cell_tuple)
        self._row_cache: dict[int, tuple[tuple, tuple[object, ...]]] = {}
        self._pending_resize_reformat: bool = False
        # Signature of what is currently painted; identical data => skip the table update entirely.
        self._painted_sig: Optional[tuple] = None
        self._last_selected_sig: Optional[tuple] = None
        self.sync_count: int = 0  # number of actual table repaints (observable in tests/benchmarks)

    def compose(self) -> ComposeResult:
        yield self._header
        with self._search_wrap:
            yield self._search_input
        yield self._table

    def on_mount(self) -> None:
        self._init_columns()

    def _init_columns(self) -> None:
        if self._columns_initialized:
            return
        self._table.add_column("PID", key="pid", width=7)
        self._table.add_column("Prozess", key="name", width=self._name_col_width)
        self._table.add_column("CPU %", key="cpu", width=6)
        self._table.add_column("RAM", key="ram", width=11)
        self._table.add_column("GPU %", key="gpu", width=5)
        self._table.add_column("Disk I/O", key="disk_io", width=9)
        self._table.add_column("Status", key="status", width=6)
        self._columns_initialized = True

    def _apply_column_widths(self) -> bool:
        if not self._columns_initialized:
            return False
        total_w = max(56, self.content_size.width or 84)
        # 7 columns * 2 cell padding = 14, + 2 vertical scrollbar = 16
        compact_ram = total_w < 74
        ram_w = 7 if compact_ram else 11
        disk_w = 8 if total_w < 74 else 9
        fixed_w = 7 + 6 + ram_w + 5 + disk_w + 6 + 16
        name_w = max(12, min(36, total_w - fixed_w))

        changed = (name_w != self._name_col_width) or (compact_ram != self._compact_ram)
        if not changed:
            return False
        self._name_col_width = name_w
        self._compact_ram = compact_ram

        try:
            cols = self._table.columns
            if "name" in cols:
                cols["name"].width = name_w  # type: ignore[index]
            if "ram" in cols:
                cols["ram"].width = ram_w  # type: ignore[index]
            if "disk_io" in cols:
                cols["disk_io"].width = disk_w  # type: ignore[index]
        except Exception:
            pass
        return True

    def on_resize(self) -> None:
        if not self._columns_initialized:
            return
        # Defer column width & row re-truncation during rapid drag-resizing;
        # app._on_resize_settled() calls redraw_for_resize() once inside batch_update().
        if getattr(self.app, "_resizing", False):
            self._pending_resize_reformat = True
            return
        if self._apply_column_widths() and self._last_view is not None:
            self.update_processes(
                self._last_entries, self._last_total_count, self._last_view, force_full=True
            )

    def redraw_for_resize(self) -> None:
        """Apply deferred column width update and row re-truncation once resize settles."""
        changed = self._apply_column_widths()
        if (changed or self._pending_resize_reformat) and self._last_view is not None:
            self._pending_resize_reformat = False
            self.update_processes(
                self._last_entries, self._last_total_count, self._last_view, force_full=True
            )

    @property
    def selected_process(self) -> Optional[ProcessEntry]:
        if self._selected_pid is not None and self._selected_pid in self._by_pid:
            return self._by_pid[self._selected_pid]
        if self._ordered_pids:
            idx = max(0, min(self._selected_row_idx, len(self._ordered_pids) - 1))
            return self._by_pid.get(self._ordered_pids[idx])
        return None

    def focus_table(self) -> None:
        self._table.focus()

    def open_search(self, initial: str = "") -> None:
        self._search_wrap.add_class("visible")
        if initial and self._search_input.value != initial:
            self._search_input.value = initial
        self._search_input.focus()

    def close_search(self, clear: bool = False) -> None:
        if clear and self._search_input.value:
            self._search_input.value = ""
            self.post_message(self.SearchChanged(""))
        self._search_wrap.remove_class("visible")
        self._table.focus()

    @property
    def is_search_open(self) -> bool:
        return self._search_wrap.has_class("visible")

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "search-input":
            self.post_message(self.SearchChanged(event.value))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "search-input":
            self._search_wrap.remove_class("visible")
            self._table.focus()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if self._table._syncing_rows:
            return
        row_key = event.row_key.value if event.row_key else None
        if row_key is None:
            return
        try:
            pid = int(row_key)
        except (TypeError, ValueError):
            return
        self._selected_pid = pid
        self._selected_row_idx = event.cursor_row
        self.post_message(self.ProcessSelected(self._by_pid.get(pid)))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        row_key = event.row_key.value if event.row_key else None
        if row_key is None:
            return
        try:
            pid = int(row_key)
        except (TypeError, ValueError):
            return
        entry = self._by_pid.get(pid)
        if entry is not None:
            self._selected_pid = pid
            self._selected_row_idx = event.cursor_row
            self.post_message(self.ProcessActivated(entry))

    def update_processes(
        self,
        entries: list[ProcessEntry],
        total_count: int,
        view: ProcessFilter,
        force_full: bool = False,
    ) -> None:
        """Refresh header & process rows in-place without moving scroll or auto-following."""
        self._init_columns()
        self._last_entries = entries
        self._last_total_count = total_count
        self._last_view = view

        # Compact header (skip DOM update when header text is unchanged)
        hdr_sig = (
            len(entries),
            total_count,
            view.sort_by,
            view.descending,
            view.mode,
            view.tree_mode,
            view.show_kernel_threads,
            view.search.strip(),
        )
        if hdr_sig != self._last_hdr_sig:
            self._last_hdr_sig = hdr_sig
            hdr = Text()
            hdr.append("Prozesse ", style=f"bold {COLOR_WHITE}")
            if len(entries) != total_count:
                hdr.append(f"({len(entries)}/{total_count})", style=COLOR_GREY)
            else:
                hdr.append(f"({total_count})", style=COLOR_GREY)

            arrow = "↓" if view.descending else "↑"
            sort_lbl = _SORT_LABELS.get(view.sort_by, view.sort_by.upper())
            hdr.append(f"  Sort: {sort_lbl} {arrow}", style=COLOR_ACCENT)

            if view.mode != "all":
                hdr.append(
                    f" │ Filter: {_FILTER_LABELS.get(view.mode, view.mode)}", style=COLOR_ACCENT
                )
            if view.tree_mode:
                hdr.append(" │ Baum", style=COLOR_GREEN)
            if view.show_kernel_threads:
                hdr.append(" │ +Kernel", style=COLOR_GREY)
            if view.search.strip():
                hdr.append(f" │ Suche: '{view.search.strip()}'", style=COLOR_ACCENT)
            self._header.update(hdr)

        prev_pid = self._selected_pid
        prev_idx = self._selected_row_idx

        self._by_pid = {p.pid: p for p in entries}
        self._ordered_pids = [p.pid for p in entries]

        # Build rows reusing cached formatted cell tuples for unchanged processes
        rows_data: list[tuple[str, tuple[object, ...]]] = []
        new_cache: dict[int, tuple[tuple, tuple[object, ...]]] = {}
        row_sig_by_pid: dict[int, tuple] = {}
        name_w = self._name_col_width
        compact_ram = self._compact_ram
        tree_mode = view.tree_mode
        old_cache = self._row_cache

        for p in entries:
            cpu_r = round(p.cpu_percent, 1)
            mem_r = round(p.memory_percent, 1)
            rss_k = p.memory_rss_bytes >> 10
            gpu_r = round(p.gpu_percent, 1) if p.gpu_percent is not None else None
            io_str = (
                "N/A"
                if p.disk_io_bytes_per_sec is None
                else self._compact_rate(p.disk_io_bytes_per_sec)
            )
            st_code = short_status(p.status)
            row_sig = (
                p.name,
                p.tree_prefix if tree_mode else "",
                cpu_r,
                mem_r,
                rss_k,
                gpu_r,
                io_str,
                st_code,
                name_w,
                compact_ram,
            )

            cached = old_cache.get(p.pid)
            if cached is not None and cached[0] == row_sig:
                cells = cached[1]
            else:
                proc_label = self.format_proc_name(p, tree_mode, name_w)
                gpu_str = f"{gpu_r:.1f}%" if gpu_r is not None else "N/A"
                if p.disk_io_bytes_per_sec is None:
                    io_style = COLOR_DIM
                else:
                    io_style = COLOR_ACCENT if p.disk_io_bytes_per_sec >= 512 * 1024 else COLOR_GREY

                st_style = COLOR_WHITE
                if st_code == "R":
                    st_style = COLOR_GREEN
                elif st_code in ("T", "t"):
                    st_style = COLOR_ACCENT
                elif st_code in ("Z", "X"):
                    st_style = COLOR_RED
                elif st_code == "S":
                    st_style = COLOR_GREY

                cpu_style = (
                    COLOR_RED
                    if cpu_r >= 50.0
                    else (COLOR_ACCENT if cpu_r >= 15.0 else COLOR_WHITE)
                )
                ram_style = (
                    COLOR_RED
                    if mem_r >= 25.0
                    else (COLOR_ACCENT if mem_r >= 10.0 else COLOR_WHITE)
                )

                rss_str = format_bytes(p.memory_rss_bytes, 1, compact=True)
                ram_cell = (
                    f"{rss_str:>6}"
                    if compact_ram
                    else f"{rss_str:>5} {mem_r:>4.1f}%"
                )
                cells = (
                    Text(f"{p.pid:>7}", style=COLOR_WHITE),
                    Text(proc_label, style=COLOR_WHITE),
                    Text(f"{cpu_r:>5.1f}%", style=cpu_style),
                    Text(ram_cell, style=ram_style),
                    Text(f"{gpu_str:>5}", style=COLOR_DIM if gpu_str == "N/A" else COLOR_WHITE),
                    Text(f"{io_str:>8}", style=io_style),
                    Text(f"  {st_code}", style=st_style),
                )

            new_cache[p.pid] = (row_sig, cells)
            row_sig_by_pid[p.pid] = row_sig
            rows_data.append((str(p.pid), cells))

        self._row_cache = new_cache

        # Stable PID selection with predictable replacement if the process disappeared
        target_idx: Optional[int]
        if self._ordered_pids:
            if prev_pid is not None and prev_pid in self._by_pid:
                target_idx = self._ordered_pids.index(prev_pid)
            else:
                target_idx = max(0, min(prev_idx, len(self._ordered_pids) - 1))
            self._selected_pid = self._ordered_pids[target_idx]
            self._selected_row_idx = target_idx
        else:
            target_idx = None
            self._selected_pid = None
            self._selected_row_idx = 0

        row_sigs = [row_sig_by_pid[int(key)] for key, _ in rows_data]
        painted_sig = (
            tuple((key, sig) for (key, _), sig in zip(rows_data, row_sigs)),
            target_idx,
        )
        if force_full or painted_sig != self._painted_sig:
            self._painted_sig = painted_sig
            self.sync_count += 1
            self._table.sync_rows(
                rows_data,
                selected_index=target_idx,
                row_sigs=row_sigs,
                force_full=force_full,
            )

        sel = self.selected_process
        sel_sig = (
            (
                sel.pid,
                sel.status,
                round(sel.cpu_percent, 1),
                sel.memory_rss_bytes >> 10,
                round(sel.memory_percent, 1),
                int(sel.runtime_seconds),
                sel.num_threads,
                sel.nice,
            )
            if sel is not None
            else None
        )
        if sel_sig != self._last_selected_sig:
            self._last_selected_sig = sel_sig
            self.post_message(self.ProcessSelected(sel))

    @staticmethod
    def _compact_rate(bps: float) -> str:
        """Compact Disk I/O string fitting cleanly inside 8-9 chars."""
        if bps < 1024:
            return f"{int(bps)} B/s"
        if bps < 1024 * 1024:
            kb = bps / 1024.0
            return f"{kb:.0f}K/s" if kb >= 100 else f"{kb:.1f}K/s"
        if bps < 1024 * 1024 * 1024:
            mb = bps / (1024.0 * 1024.0)
            return f"{mb:.0f}M/s" if mb >= 100 else f"{mb:.1f}M/s"
        return f"{bps / (1024.0**3):.1f}G/s"

    @staticmethod
    def format_proc_name(p: ProcessEntry, tree_mode: bool, max_width: int) -> str:
        """Return ONLY the short process name (plus tree prefix if active), strictly truncated."""
        raw = f"{p.tree_prefix}{p.name}" if tree_mode else p.name
        limit = max(6, max_width)
        if len(raw) > limit:
            return raw[: limit - 1] + "…"
        return raw


# ---------------------------------------------------------------------------
# Textual private-API dependency (documented on purpose)
# ---------------------------------------------------------------------------
# ProcessDataTable.sync_rows() updates rows in place with selective cache eviction instead of
# calling DataTable.clear(), because clear() resets scroll_y/cursor and schedules
# _scroll_cursor_into_view(), which made the list follow the selected process (the "auto-follow"
# bug) and invalidated all cell caches on every 1s tick. Textual has no public API for an
# in-place row/ordering swap, so this uses PRIVATE attributes. Verified ONLY against Textual
# 8.2.x (see pyproject pin). tests/test_textual_compat.py fails loudly if any of them disappears.
TEXTUAL_PRIVATE_DATATABLE_ATTRS = (
    "_clear_caches",
    "_y_offsets",
    "_data",
    "_row_locations",
    "_new_rows",
    "_updated_cells",
    "_require_update_dimensions",
    "_update_count",
    "_scroll_cursor_into_view",
    "_row_label_column_width",
    "_cell_render_cache",
    "_row_render_cache",
    "_row_renderable_cache",
    "_line_cache",
    "_ordered_row_cache",
    "_offset_cache",
)
