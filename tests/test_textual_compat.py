"""Guards the private Textual DataTable internals used by ProcessDataTable.sync_rows()."""

from __future__ import annotations

import textual
from textual.widgets import DataTable

from void_monitor.ui.widgets.process_table import (
    TEXTUAL_PRIVATE_DATATABLE_ATTRS,
    ProcessDataTable,
)


def test_textual_version_is_in_validated_range() -> None:
    major, minor = (int(x) for x in textual.__version__.split(".")[:2])
    assert (major, minor) == (8, 2), (
        f"Textual {textual.__version__} was not validated for ProcessDataTable's private-API use. "
        "Re-run tests/test_selection_and_scroll.py and widen the pin deliberately."
    )


def test_private_datatable_attributes_still_exist() -> None:
    table = ProcessDataTable(id="probe")
    missing = [a for a in TEXTUAL_PRIVATE_DATATABLE_ATTRS if not hasattr(table, a)]
    assert not missing, f"Textual DataTable no longer provides: {missing}"
    assert issubclass(ProcessDataTable, DataTable)


def test_tests_run_against_working_tree_not_installed_copy() -> None:
    import void_monitor
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    assert Path(void_monitor.__file__).resolve().is_relative_to(src), (
        f"void_monitor imported from {void_monitor.__file__}, not {src}: tests would not cover local edits"
    )


def test_all_private_datatable_accesses_are_guarded() -> None:
    """AST check: every private DataTable attribute accessed in ProcessDataTable must be declared."""
    import ast
    import inspect
    import void_monitor.ui.widgets.process_table as pt_mod

    tree = ast.parse(inspect.getsource(ProcessDataTable))
    own_private = {"_syncing_rows", "_last_row_snapshot"}
    accessed: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr.startswith("_")
            and node.attr not in own_private
        ):
            accessed.add(node.attr)

    declared = set(pt_mod.TEXTUAL_PRIVATE_DATATABLE_ATTRS)
    undeclared = accessed - declared
    assert not undeclared, f"Unguarded private DataTable attributes in ProcessDataTable: {undeclared}"
