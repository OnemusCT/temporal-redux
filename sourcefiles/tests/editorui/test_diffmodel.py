"""Tests for the DiffModel Qt model."""
import pytest
from PyQt6.QtCore import Qt

from editorui.diffmodel import DiffColumn, DiffModel, _COLOR_EQUAL, _COLOR_MODIFIED
from editorui.eventdiff import DiffStatus, compute_location_diff
from jetsoftime.eventcommand import EventCommand, Platform
from tests.helpers import build_script_from_map


def _make_diff_model(left_funcs, right_funcs, num_objects=1, platform=Platform.SNES, right_read_only=False):
    left = build_script_from_map(num_objects, left_funcs, platform)
    right = build_script_from_map(num_objects, right_funcs, platform)
    diff = compute_location_diff(left, right, 0, right_read_only=right_read_only)
    model = DiffModel()
    model.set_diff(diff)
    return model, diff


def _find_row_with_status(model: DiffModel, parent, symbol: str) -> int:
    for row in range(model.rowCount(parent)):
        if model.data(model.index(row, DiffColumn.STATUS, parent), Qt.ItemDataRole.DisplayRole) == symbol:
            return row
    pytest.fail(f"No row with status symbol {symbol!r} found")


class TestEmptyModel:
    def test_no_diff_set(self):
        model = DiffModel()
        assert model.rowCount() == 0
        assert model.columnCount() == 5

    def test_empty_diff(self, qtmodeltester):
        cmds = [EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})
        qtmodeltester.check(model)


class TestRowCounts:
    def test_top_level_row_count(self):
        cmds_a = [EventCommand.script_speed(1), EventCommand.return_cmd()]
        cmds_b = [EventCommand.set_speed(2), EventCommand.return_cmd()]
        model, diff = _make_diff_model(
            {(0, 0): cmds_a, (0, 1): cmds_b},
            {(0, 0): cmds_a, (0, 1): cmds_b},
        )
        assert model.rowCount() == len(diff.functions)

    def test_child_row_count(self):
        left_cmds = [EventCommand.script_speed(1), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(2), EventCommand.return_cmd()]
        model, diff = _make_diff_model({(0, 0): left_cmds}, {(0, 0): right_cmds})
        assert model.rowCount(model.index(0, 0)) == len(diff.functions[0].lines)


class TestDisplayDataAndColors:
    def test_header_row_shows_function_name(self):
        cmds = [EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})
        text = model.data(model.index(0, DiffColumn.LEFT_COMMAND), Qt.ItemDataRole.DisplayRole)
        assert "Object 00" in text and "Startup" in text

    @pytest.mark.parametrize("col", [DiffColumn.LEFT_ADDRESS, DiffColumn.RIGHT_ADDRESS])
    def test_child_addresses_formatted_as_hex(self, col):
        cmds = [EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})
        child = model.index(0, col, model.index(0, 0))
        assert model.data(child, Qt.ItemDataRole.DisplayRole).startswith("0x")

    @pytest.mark.parametrize(
        "left_cmds,right_cmds,symbol,expected_bg",
        [
            (
                [EventCommand.return_cmd()],
                [EventCommand.return_cmd()],
                "=",
                _COLOR_EQUAL,
            ),
            (
                [EventCommand.script_speed(1), EventCommand.return_cmd()],
                [EventCommand.script_speed(2), EventCommand.return_cmd()],
                "~",
                _COLOR_MODIFIED,
            ),
        ],
        ids=["equal", "modified"],
    )
    def test_child_status_symbol_and_background(self, left_cmds, right_cmds, symbol, expected_bg):
        model, _ = _make_diff_model({(0, 0): left_cmds}, {(0, 0): right_cmds})
        parent = model.index(0, 0)
        assert model.data(parent, Qt.ItemDataRole.BackgroundRole) == expected_bg
        row = _find_row_with_status(model, parent, symbol)
        bg = model.data(model.index(row, DiffColumn.LEFT_COMMAND, parent), Qt.ItemDataRole.BackgroundRole)
        assert bg == expected_bg

    def test_left_only_has_empty_right(self):
        model, _ = _make_diff_model(
            {(0, 0): [EventCommand.script_speed(1), EventCommand.return_cmd()]},
            {(0, 0): [EventCommand.return_cmd()]},
        )
        parent = model.index(0, 0)
        row = _find_row_with_status(model, parent, "<")
        assert model.data(model.index(row, DiffColumn.RIGHT_COMMAND, parent), Qt.ItemDataRole.DisplayRole) == ""
        assert model.data(model.index(row, DiffColumn.RIGHT_ADDRESS, parent), Qt.ItemDataRole.DisplayRole) == ""

    def test_nested_conditional_body_is_indented(self):
        body = EventCommand.script_speed(5)
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=len(body) + 1)
        cmds = [if_cmd, body, EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})
        parent = model.index(0, 0)
        if_text = model.data(model.index(0, DiffColumn.LEFT_COMMAND, parent), Qt.ItemDataRole.DisplayRole)
        body_text = model.data(model.index(1, DiffColumn.LEFT_COMMAND, parent), Qt.ItemDataRole.DisplayRole)
        ret_text = model.data(model.index(2, DiffColumn.LEFT_COMMAND, parent), Qt.ItemDataRole.DisplayRole)
        assert not if_text.startswith("  ")
        assert body_text.startswith("  ")
        assert not ret_text.startswith("  ")


class TestHeadersAndAccessors:
    def test_column_headers_and_count(self):
        model = DiffModel()
        assert model.columnCount() == 5
        for col in range(5):
            assert model.headerData(col, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole) is not None

    def test_get_diff_line_and_function_diff_accessors(self):
        cmds = [EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})
        header = model.index(0, 0)
        child = model.index(0, 0, header)

        assert model.get_diff_line(header) is None
        dl = model.get_diff_line(child)
        assert dl is not None and dl.status == DiffStatus.EQUAL

        assert model.get_function_diff(child) is None
        fd = model.get_function_diff(header)
        assert fd is not None and fd.function_name == "Startup / Idle"


class TestModelConsistency:
    def test_qtmodeltester_identical(self, qtmodeltester):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})
        qtmodeltester.check(model)

    def test_qtmodeltester_with_diffs(self, qtmodeltester):
        model, _ = _make_diff_model(
            {(0, 0): [EventCommand.script_speed(1), EventCommand.return_cmd()]},
            {(0, 0): [EventCommand.script_speed(2), EventCommand.set_speed(3), EventCommand.return_cmd()]},
        )
        qtmodeltester.check(model)

    def test_qtmodeltester_multi_object(self, qtmodeltester):
        cmds_a = [EventCommand.script_speed(1), EventCommand.return_cmd()]
        cmds_b = [EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds_a, (1, 0): cmds_b}, {(0, 0): cmds_b}, num_objects=2)
        qtmodeltester.check(model)

    def test_parent_child_navigation(self):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})

        top = model.index(0, 0)
        assert not model.parent(top).isValid()
        parent_of_child = model.parent(model.index(0, 0, top))
        assert parent_of_child.isValid() and parent_of_child.row() == 0


class TestTooltips:
    def test_no_tooltip_when_copyable(self):
        cmds = [EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds})
        child = model.index(0, 0, model.index(0, 0))
        assert model.data(child, Qt.ItemDataRole.ToolTipRole) is None

    def test_tooltip_when_read_only(self):
        cmds = [EventCommand.return_cmd()]
        model, _ = _make_diff_model({(0, 0): cmds}, {(0, 0): cmds}, right_read_only=True)
        child = model.index(0, 0, model.index(0, 0))
        tip = model.data(child, Qt.ItemDataRole.ToolTipRole)
        assert tip is not None and "read-only" in tip.lower()
