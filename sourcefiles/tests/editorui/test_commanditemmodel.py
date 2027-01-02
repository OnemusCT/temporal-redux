"""Consolidated pytest suite for editorui.commanditemmodel.CommandModel:
Qt model interface/signals, CRUD, conditionals & jump sync, copy/cut/paste,
drag/drop, and overlapping-pointer regression tests (synthetic + ROM)."""
from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtCore import QModelIndex, Qt

from editorui.commanditem import CommandItem, process_script
from editorui.commanditemmodel import CommandModel, _get_all_commands
from eventast import EmptyFunctionError, EventScript, JumpRangeError
from jetsoftime.ctrom import CTRom
from jetsoftime.eventcommand import EventCommand, Operation
from tests.helpers import StubBackend, build_minimal_script, build_script, make_command_model

_TEST_ROM = Path(__file__).parent.parent / 'Chrono Trigger (U) [!].smc'
_LOC_ID = 0x001  # Scene 001 - Crono's Kitchen


def _func0_idx(model: CommandModel) -> QModelIndex:
    obj0 = model.index(0, 0, QModelIndex())
    return model.index(0, 0, obj0)


def _jump_byte_in_data(script: EventScript, item: CommandItem) -> int:
    """Read the compiled conditional jump-offset byte directly from compiled bytecode."""
    cmd = item.command
    arg_offset = len(cmd) - cmd.arg_lens[-1]
    return script.compile().data[item.address + arg_offset]


def _compare_items(current_items, processed_items, path, discrepancies) -> bool:
    if len(current_items) != len(processed_items):
        discrepancies.append(
            f"Length mismatch at {' > '.join(path)}: "
            f"expected {len(processed_items)}, got {len(current_items)}"
        )
        return False

    is_match = True
    for current, processed in zip(current_items, processed_items):
        current_path = path + [current.name]
        if current.name != processed.name:
            discrepancies.append(
                f"Name mismatch at {' > '.join(current_path)}: "
                f"expected '{processed.name}', got '{current.name}'"
            )
            is_match = False

        if current.command != processed.command:
            discrepancies.append(
                f"Command mismatch at {' > '.join(current_path)}: "
                f"expected {processed.command}, got {current.command}"
            )
            is_match = False

        if current.address != processed.address:
            discrepancies.append(
                f"Address mismatch at {' > '.join(current_path)}: "
                f"expected 0x{processed.address:02X}, got 0x{current.address:02X}"
            )
            return False

        if not _compare_items(current.children, processed.children, current_path, discrepancies):
            is_match = False

    return is_match


def _snapshot_unrelated_jumps(model: CommandModel, last_obj_row: int) -> dict[int, int]:
    jumps: dict[int, int] = {}
    for item in _get_all_commands(model._root_item):
        if (item.command is not None
                and item.command.command in EventCommand.conditional_commands
                and item.address is not None):
            obj_item = item
            while obj_item.parent is not None and obj_item.parent != model._root_item:
                obj_item = obj_item.parent
            if model._root_item.children.index(obj_item) < last_obj_row:
                jumps[item.address] = item.command.args[-1]
    return jumps


def _find_if_cl_return_func(model: CommandModel):
    """Locate the `[If, ChangeLocation, ...]` function in the script's last object.

    Used by the overlapping-pointer drag-drop regression tests (both the
    synthetic multi-object test and the Scene 001 ROM test, whose appended
    Object 0x10 holds `[If, ChangeLocation, Return]` at the top level) so the
    test can drag the ChangeLocation command into the preceding If statement.

    Returns `(func_index, if_index, change_loc_index)`, or `(None, None, None)`
    if the last object has no matching function.
    """
    last_obj_row = model.rowCount(QModelIndex()) - 1
    last_obj_index = model.index(last_obj_row, 0, QModelIndex())

    for func_row in range(model.rowCount(last_obj_index)):
        func_index = model.index(func_row, 0, last_obj_index)
        if model.rowCount(func_index) < 2:
            continue
        child0 = model.index(0, 0, func_index).internalPointer()
        child1 = model.index(1, 0, func_index).internalPointer()
        if (child0.command is not None
                and child0.command.command in EventCommand.conditional_commands
                and child1.command is not None
                and child1.command.command in EventCommand.change_loc_commands):
            return (
                func_index,
                model.index(0, 0, func_index),
                model.index(1, 0, func_index),
            )
    return None, None, None


@pytest.fixture
def minimal_model():
    """Single-object model whose Startup contains only `[Return]` at `start` (0x20)."""
    script = build_minimal_script()
    model = make_command_model(script)
    start = script.layout().slot_ptr[(0, 0)]
    return model, script, _func0_idx(model), start


@pytest.fixture
def scene_001_ct_rom():
    if not _TEST_ROM.exists():
        pytest.skip(f"Test ROM not found: {_TEST_ROM}")
    return CTRom.from_file(str(_TEST_ROM), ignore_checksum=True)


# ------------------------------------------------------------------ #
# Qt Model Interface, Signals, Roles, Sections, and Links            #
# ------------------------------------------------------------------ #

class TestQtModelInterface:
    def test_empty_model_passes_qtmodeltester(self, qtmodeltester, minimal_model):
        model, _, _, _ = minimal_model
        qtmodeltester.check(model)

    def test_rows_inserted_signal_on_flat_insert(self, qtbot, minimal_model):
        model, _, f0, _ = minimal_model
        with qtbot.waitSignal(model.rowsInserted, timeout=100) as blocker:
            model.insert_command(f0, 0, EventCommand.script_speed(1))
        parent_idx, first, last = blocker.args
        assert parent_idx == f0
        assert (first, last) == (0, 0)

    def test_rows_inserted_signal_on_child_insert(self, qtbot, minimal_model):
        model, _, f0, _ = minimal_model
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=0)
        model.insert_command(f0, 0, if_cmd)
        cond_idx = model.index(0, 0, f0)

        with qtbot.waitSignal(model.rowsInserted, timeout=100) as blocker:
            model.insert_command(cond_idx, 0, EventCommand.return_cmd())
        parent_idx, first, last = blocker.args
        assert parent_idx == cond_idx
        assert (first, last) == (0, 0)

    def test_rows_removed_signal_on_delete(self, qtbot, minimal_model):
        model, _, f0, _ = minimal_model
        model.insert_command(f0, 0, EventCommand.script_speed(1))
        with qtbot.waitSignal(model.rowsRemoved, timeout=100) as blocker:
            model.delete_command(model.index(0, 0, f0))
        parent_idx, _, _ = blocker.args
        assert parent_idx == f0

    def test_data_changed_signal_on_update(self, qtbot, minimal_model):
        model, _, f0, _ = minimal_model
        model.insert_command(f0, 0, EventCommand.script_speed(1))
        item = model.index(0, 0, f0).internalPointer()
        with qtbot.waitSignal(model.dataChanged, timeout=100):
            model.update_command(item, EventCommand.script_speed(3))

    def test_data_roles_flags_and_headers(self, minimal_model):
        model, _, f0, start = minimal_model
        model.insert_command(f0, 0, EventCommand.script_speed(1))

        idx0 = model.index(0, 0, f0)
        idx1 = model.index(0, 1, f0)
        assert model.data(idx0, Qt.ItemDataRole.DisplayRole) == f"0x{start:02X}"
        text = model.data(idx1, Qt.ItemDataRole.DisplayRole)
        assert isinstance(text, str) and len(text) > 0
        assert model.data(QModelIndex(), Qt.ItemDataRole.DisplayRole) is None
        assert model.data(idx0, Qt.ItemDataRole.DecorationRole) is None

        flags = model.flags(idx0)
        assert flags & Qt.ItemFlag.ItemIsEnabled
        assert flags & Qt.ItemFlag.ItemIsSelectable
        assert model.flags(QModelIndex()) == Qt.ItemFlag.NoItemFlags

        assert model.headerData(0, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole) == "Address"
        assert model.headerData(1, Qt.Orientation.Horizontal, Qt.ItemDataRole.DisplayRole) == "Command"

    def test_startup_idle_separator_appears_and_disappears_on_edits(self):
        c_start = EventCommand.pause(1)
        ret = EventCommand.return_cmd()
        c_idle = EventCommand.script_speed(3)
        ev = build_script([c_start, ret])
        model = make_command_model(ev)
        f0 = _func0_idx(model)

        assert model.rowCount(f0) == 2  # Pause, Return (no Idle separator yet)

        model.insert_command(f0, 2, c_idle)
        assert model.rowCount(f0) == 4  # Pause, Return, --- Idle ---, Speed
        sep_idx = model.index(2, 0, f0)
        assert sep_idx.internalPointer().is_section_label
        assert model.flags(sep_idx) == Qt.ItemFlag.ItemIsEnabled
        assert model.data(sep_idx, Qt.ItemDataRole.DisplayRole) == ""
        assert "Idle" in model.data(model.index(2, 1, f0), Qt.ItemDataRole.DisplayRole)

        model.delete_command(model.index(3, 0, f0))
        assert model.rowCount(f0) == 2

    def test_command_model_link_data_roles(self):
        ev = build_script([{0: [EventCommand.return_cmd()]}, {0: [EventCommand.return_cmd()]}])
        ev.set_function_link(0, 1, 1, 0)
        model = make_command_model(ev)
        obj0 = model.index(0, 0, QModelIndex())
        link_idx = model.index(1, 0, obj0)
        assert link_idx.internalPointer().is_link
        assert "Obj 01" in model.data(link_idx, Qt.ItemDataRole.ToolTipRole)
        assert model.data(link_idx, Qt.ItemDataRole.ForegroundRole) is not None


# ------------------------------------------------------------------ #
# Basic CRUD and Address Shifting                                    #
# ------------------------------------------------------------------ #

class TestCommandCrud:
    def test_basic_insertion_and_deletion(self, minimal_model):
        model, _, f0, start = minimal_model
        pause = EventCommand.pause(1)  # 1 byte
        ret = EventCommand.return_cmd()
        assert model.insert_command(f0, 0, pause)

        assert model.rowCount(f0) == 2
        child0 = model.index(0, 0, f0).internalPointer()
        child1 = model.index(1, 0, f0).internalPointer()
        assert (child0.command, child0.address) == (pause, start)
        assert (child1.command, child1.address) == (ret, start + len(pause))

        model.delete_command(model.index(0, 0, f0))
        assert model.rowCount(f0) == 1
        remaining = model.index(0, 0, f0).internalPointer()
        assert (remaining.command, remaining.address) == (ret, start)

    def test_insert_at_position_zero_shifts_existing(self, minimal_model):
        model, _, f0, start = minimal_model
        existing = EventCommand.end_cmd()       # 1 byte
        new_cmd = EventCommand.script_speed(1)  # 2 bytes
        model.insert_command(f0, 0, existing)
        model.insert_command(f0, 0, new_cmd)

        first = model.index(0, 0, f0).internalPointer()
        second = model.index(1, 0, f0).internalPointer()
        assert (first.command, first.address) == (new_cmd, start)
        assert (second.command, second.address) == (existing, start + len(new_cmd))

    @pytest.mark.parametrize(
        "initial_cmd,updated_cmd",
        [
            (EventCommand.pause(1), EventCommand.script_speed(1)),  # 1B -> 2B
            (EventCommand.script_speed(1), EventCommand.pause(1)),  # 2B -> 1B
        ],
        ids=["size_increase", "size_decrease"],
    )
    def test_update_command_resizing_shifts_following_addresses(
        self, minimal_model, initial_cmd, updated_cmd
    ):
        model, _, f0, start = minimal_model
        follower = EventCommand.end_cmd()
        model.insert_command(f0, 0, initial_cmd)
        model.insert_command(f0, 1, follower)

        item = model.index(0, 0, f0).internalPointer()
        model.update_command(item, updated_cmd)

        assert model.index(0, 0, f0).internalPointer().command == updated_cmd
        assert model.index(1, 0, f0).internalPointer().address == start + len(updated_cmd)

    def test_update_command_preserves_backward_goto_targeting_edited_command(self):
        """Updating a command targeted by a backward Goto (0x11) must keep the
        Goto pointing at `start` across same-size, growing, and shrinking edits.

        CT backward jump target = (jump_addr + 1) - jump_arg.
        Initial layout (at `start`): [c0 (2B), c1 (1B), jmp (2B, arg=4 -> target start), ret (1B)].
        """
        c0 = EventCommand.script_speed(1)
        c1 = EventCommand.pause(1)
        jmp = EventCommand.jump_back(4)
        ret = EventCommand.return_cmd()
        ev = build_script([c0, c1, jmp, ret])
        start = ev.layout().slot_ptr[(0, 0)]
        model = make_command_model(ev)

        for replacement in (
            EventCommand.script_speed(2),              # 2B -> 2B
            EventCommand.generic_two_arg(0x2C, 1, 2),  # 2B -> 3B
            EventCommand.pause(1),                     # 3B -> 1B
        ):
            f0 = _func0_idx(model)
            model.update_command(model.index(0, 0, f0).internalPointer(), replacement)
            f0 = _func0_idx(model)
            jmp_item = model.index(2, 0, f0).internalPointer()
            assert jmp_item.command.command == EventCommand.jump_back(0).command
            assert jmp_item.address + 1 - jmp_item.command.args[0] == start


# ------------------------------------------------------------------ #
# Conditionals, Nesting, and script.data Jump-Byte Sync              #
# ------------------------------------------------------------------ #

class TestConditionalsAndNesting:
    """In CT event bytecode, a conditional's jump argument equals `body_len + 1`
    (so an empty conditional has jump_bytes == 1)."""

    def test_insert_and_delete_child_syncs_conditional_jump_and_script_data(self, minimal_model):
        model, event, f0, _ = minimal_model
        # Initial state:
        # 0x20: Return
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=0)
        child_cmd = EventCommand.end_cmd()  # 1 byte
        model.insert_command(f0, 0, if_cmd)
        model.insert_command(model.index(0, 0, f0), 0, child_cmd)
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=2 -> 0x24]
        # 0x23:   End                           [1B]
        # 0x24: Return

        if_idx = model.index(0, 0, f0)
        if_item = if_idx.internalPointer()
        expected_jump = len(child_cmd) + 1  # 1B body + 1 = 2
        assert if_item.command.args[-1] == expected_jump
        assert _jump_byte_in_data(event, if_item) == expected_jump

        model.delete_command(model.index(0, 0, if_idx))
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=1 -> 0x23]
        # 0x23: Return
        if_item = model.index(0, 0, f0).internalPointer()
        assert if_item.command.args[-1] == 1  # empty body: 0 + 1
        assert _jump_byte_in_data(event, if_item) == 1

    def test_three_level_nested_conditional_insert_update_delete(self):
        """3-deep nested conditionals must keep all three jump offsets synchronized
        (in tree and raw script.data) across insert, resize-update, and delete."""
        leaf = EventCommand.pause(1)  # 1B
        if3 = EventCommand.if_storyline_counter_lt(3, len(leaf) + 1)                         # 3B, jump=2
        if2 = EventCommand.if_storyline_counter_lt(2, len(if3) + len(leaf) + 1)              # 3B, jump=5
        if1 = EventCommand.if_storyline_counter_lt(1, len(if2) + len(if3) + len(leaf) + 1)   # 3B, jump=8
        ev = build_script([if1, if2, if3, leaf, EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: If(Storyline < 0x01)                       [jump=8 -> 0x2A]
        # 0x23:   If(Storyline < 0x02)                     [jump=5 -> 0x2A]
        # 0x26:     If(Storyline < 0x03)                   [jump=2 -> 0x2A]
        # 0x29:       Pause for 1 second                   [1B]
        # 0x2A: Return

        def _jumps():
            f0 = _func0_idx(model)
            i1 = model.index(0, 0, f0)
            i2 = model.index(0, 0, i1)
            i3 = model.index(0, 0, i2)
            items = (i1.internalPointer(), i2.internalPointer(), i3.internalPointer())
            tree_jumps = tuple(it.command.args[-1] for it in items)
            raw_jumps = tuple(_jump_byte_in_data(ev, it) for it in items)
            assert tree_jumps == raw_jumps
            return tree_jumps, (i1, i2, i3)

        jumps, (_, _, i3) = _jumps()
        assert jumps == (8, 5, 2)

        # Insert 2B command inside innermost block -> all three jumps +2
        model.insert_command(i3, 1, EventCommand.script_speed(5))
        # 0x20: If(Storyline < 0x01)                       [jump=10 -> 0x2C]
        # 0x23:   If(Storyline < 0x02)                     [jump=7  -> 0x2C]
        # 0x26:     If(Storyline < 0x03)                   [jump=4  -> 0x2C]
        # 0x29:       Pause for 1 second                   [1B]
        # 0x2A:       Set script speed to 05               [2B]
        # 0x2C: Return
        jumps, (_, _, i3) = _jumps()
        assert jumps == (10, 7, 4)

        # Resize leaf 1B -> 2B -> all three jumps +1
        leaf_item = model.index(0, 0, i3).internalPointer()
        model.update_command(leaf_item, EventCommand.script_speed(9))
        # 0x20: If(Storyline < 0x01)                       [jump=11 -> 0x2D]
        # 0x23:   If(Storyline < 0x02)                     [jump=8  -> 0x2D]
        # 0x26:     If(Storyline < 0x03)                   [jump=5  -> 0x2D]
        # 0x29:       Set script speed to 09               [2B]
        # 0x2B:       Set script speed to 05               [2B]
        # 0x2D: Return
        jumps, (_, _, i3) = _jumps()
        assert jumps == (11, 8, 5)

        # Delete second child (2B) -> all three jumps -2
        model.delete_command(model.index(1, 0, i3))
        # 0x20: If(Storyline < 0x01)                       [jump=9 -> 0x2B]
        # 0x23:   If(Storyline < 0x02)                     [jump=6 -> 0x2B]
        # 0x26:     If(Storyline < 0x03)                   [jump=3 -> 0x2B]
        # 0x29:       Set script speed to 09               [2B]
        # 0x2B: Return
        jumps, _ = _jumps()
        assert jumps == (9, 6, 3)

    def test_update_conditional_preserves_jump_and_children(self):
        """Updating an existing conditional (including size change) must keep its
        jump offset and child commands intact instead of zeroing the jump byte."""
        body_cmd = EventCommand.script_speed(1)  # 2B
        if_cmd = EventCommand.if_mem_op_value(0x7F0200, Operation.EQUALS, 1, 1, len(body_cmd) + 1)
        ev = build_script([if_cmd, body_cmd, EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: If(0x7F0200 == 01)              [5B, jump=3 -> 0x27]
        # 0x25:   Set script speed to 01        [2B]
        # 0x27: Return
        f0 = _func0_idx(model)

        if_idx = model.index(0, 0, f0)
        assert model.rowCount(if_idx) == 1

        # Menus emit jump_bytes=0; switch 1-byte compare (0x12, 5B) -> 2-byte compare (0x13, 6B)
        updated_if = EventCommand.if_mem_op_value(0x7F0200, Operation.EQUALS, 2, 2, 0)
        model.update_command(if_idx.internalPointer(), updated_if)
        # 0x20: If(0x7F0200 == 02)              [6B, jump=3 -> 0x28]
        # 0x26:   Set script speed to 01        [2B]
        # 0x28: Return

        new_if_idx = model.index(0, 0, f0)
        expected_if = EventCommand.if_mem_op_value(0x7F0200, Operation.EQUALS, 2, 2, len(body_cmd) + 1)
        assert new_if_idx.internalPointer().command == expected_if
        assert model.rowCount(new_if_idx) == 1
        assert model.index(0, 0, new_if_idx).internalPointer().command == body_cmd

    def test_update_non_conditional_to_conditional_sets_empty_jump_to_one(self):
        ev = build_script([EventCommand.pause(1), EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: Pause for 1 second              [1B]
        # 0x21: Return
        f0 = _func0_idx(model)

        item = model.index(0, 0, f0).internalPointer()
        model.update_command(item, EventCommand.if_storyline_counter_lt(0x10, 0))
        # 0x20: If(Storyline < Marle disappears in castle)  [3B, jump=1 -> 0x23]
        # 0x23: Return

        updated = model.index(0, 0, f0).internalPointer()
        assert updated.command == EventCommand.if_storyline_counter_lt(0x10, 1)
        assert model.rowCount(f0) == 2  # Return not swallowed

    def test_delete_command_on_conditional_deletes_children(self):
        child = EventCommand.script_speed(5)
        if_cmd = EventCommand.if_has_item(item_id=2, jump_bytes=len(child) + 1)
        ret_cmd = EventCommand.return_cmd()
        ev = build_script([if_cmd, child, ret_cmd])
        model = make_command_model(ev)
        # 0x20: If(!has_item(Iron Blade))       [3B, jump=3 -> 0x25]
        # 0x23:   Set script speed to 05        [2B]
        # 0x25: Return
        f0 = _func0_idx(model)

        assert model.delete_command(model.index(0, 0, f0))
        # 0x20: Return
        assert model.rowCount(f0) == 1
        assert model.index(0, 0, f0).internalPointer().command == ret_cmd


# ------------------------------------------------------------------ #
# Copy, Cut, and Paste                                               #
# ------------------------------------------------------------------ #

class TestCopyCutPaste:
    def test_copy_produces_independent_command(self, minimal_model):
        model, _, f0, _ = minimal_model
        cmd = EventCommand.script_speed(1)
        model.insert_command(f0, 0, cmd)
        # 0x20: Set script speed to 01          [2B]
        # 0x22: Return

        copied_items = model.copy_items([model.index(0, 0, f0)])
        assert len(copied_items) == 1
        copied_item, _ = copied_items[0]

        model.update_command(model.index(0, 0, f0).internalPointer(), EventCommand.end_cmd())
        # 0x20: End                             [1B]
        # 0x21: Return
        assert copied_item.command == cmd

    def test_copy_conditional_includes_independent_children(self, minimal_model):
        model, _, f0, _ = minimal_model
        if_cmd = EventCommand.if_has_item(item_id=5, jump_bytes=0)
        child = EventCommand.end_cmd()
        model.insert_command(f0, 0, if_cmd)
        model.insert_command(model.index(0, 0, f0), 0, child)
        # 0x20: If(!has_item(Red Katana))       [3B, jump=2 -> 0x24]
        # 0x23:   End                           [1B]
        # 0x24: Return

        if_idx = model.index(0, 0, f0)
        if_item = if_idx.internalPointer()
        copied_item, _ = model.copy_items([if_idx])[0]

        assert copied_item.command.command == if_cmd.command
        assert len(copied_item.children) == 1
        assert copied_item.children[0].command == child

        copied_item.children[0].command.args = [0xFF]
        assert if_item.children[0].command.args != [0xFF]

    def test_cut_and_paste_reorders_commands(self, minimal_model):
        model, _, f0, _ = minimal_model
        cmd1 = EventCommand.pause(1)
        cmd2 = EventCommand.end_cmd()
        model.insert_command(f0, 0, cmd1)
        model.insert_command(f0, 1, cmd2)
        # 0x20: Pause for 1 second              [1B]
        # 0x21: End                             [1B]
        # 0x22: Return

        copied = model.cut_items([model.index(0, 0, f0)])
        # 0x20: End                             [1B]
        # 0x21: Return
        assert len(copied) == 1

        idx_target = model.index(0, 0, f0)
        assert idx_target.internalPointer().command == cmd2

        model.paste_items(copied, idx_target)
        # 0x20: End                             [1B]
        # 0x21: Pause for 1 second              [1B]
        # 0x22: Return
        assert model.index(0, 0, f0).internalPointer().command == cmd2
        assert model.index(1, 0, f0).internalPointer().command == cmd1

    def test_paste_inserts_after_target_at_correct_address(self, minimal_model):
        model, _, f0, _ = minimal_model
        cmd1 = EventCommand.script_speed(1)  # 2 bytes
        cmd2 = EventCommand.end_cmd()        # 1 byte
        model.insert_command(f0, 0, cmd1)
        model.insert_command(f0, 1, cmd2)
        # 0x20: Set script speed to 01          [2B]
        # 0x22: End                             [1B]
        # 0x23: Return

        copied = model.copy_items([model.index(0, 0, f0)])
        model.paste_items(copied, model.index(1, 0, f0))
        # 0x20: Set script speed to 01          [2B]
        # 0x22: End                             [1B]
        # 0x23: Set script speed to 01          [2B]
        # 0x25: Return

        cmd2_item = model.index(1, 0, f0).internalPointer()
        pasted = model.index(2, 0, f0).internalPointer()
        assert pasted.command == cmd1
        assert pasted.address == cmd2_item.address + len(cmd2_item.command)

    def test_paste_onto_conditional_inserts_as_first_child(self, minimal_model):
        model, _, f0, _ = minimal_model
        if_cmd = EventCommand.if_has_item(item_id=5, jump_bytes=0)
        existing_child = EventCommand.end_cmd()
        dummy = EventCommand.pause(1)

        model.insert_command(f0, 0, if_cmd)
        model.insert_command(model.index(0, 0, f0), 0, existing_child)
        model.insert_command(f0, 1, dummy)
        # 0x20: If(!has_item(Red Katana))       [3B, jump=2 -> 0x24]
        # 0x23:   End                           [1B]
        # 0x24: Pause for 1 second              [1B]
        # 0x25: Return

        copied = model.copy_items([model.index(1, 0, f0)])
        model.paste_items(copied, model.index(0, 0, f0))
        # 0x20: If(!has_item(Red Katana))       [3B, jump=3 -> 0x25]
        # 0x23:   Pause for 1 second            [1B]
        # 0x24:   End                           [1B]
        # 0x25: Pause for 1 second              [1B]
        # 0x26: Return

        if_idx = model.index(0, 0, f0)
        assert model.rowCount(if_idx) == 2
        assert model.index(0, 0, if_idx).internalPointer().command == dummy

    def test_cut_conditional_deletes_children_and_paste_does_not_duplicate(self):
        child = EventCommand.script_speed(5)
        if_cmd = EventCommand.if_has_item(item_id=2, jump_bytes=len(child) + 1)
        anchor = EventCommand.pause(1)
        ev = build_script([if_cmd, child, anchor, EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: If(!has_item(Iron Blade))       [3B, jump=3 -> 0x25]
        # 0x23:   Set script speed to 05        [2B]
        # 0x25: Pause for 1 second              [1B]
        # 0x26: Return
        f0 = _func0_idx(model)

        copied = model.cut_items([model.index(0, 0, f0)])
        # 0x20: Pause for 1 second              [1B]
        # 0x21: Return
        assert model.rowCount(f0) == 2
        assert model.index(0, 0, f0).internalPointer().command == anchor

        model.paste_items(copied, model.index(0, 0, f0))
        # 0x20: Pause for 1 second              [1B]
        # 0x21: If(!has_item(Iron Blade))       [3B, jump=3 -> 0x26]
        # 0x24:   Set script speed to 05        [2B]
        # 0x26: Return
        assert model.rowCount(f0) == 3
        pasted_if_idx = model.index(1, 0, f0)
        assert pasted_if_idx.internalPointer().command == if_cmd
        assert model.rowCount(pasted_if_idx) == 1
        assert model.index(0, 0, pasted_if_idx).internalPointer().command == child

    def test_paste_after_last_child_of_trailing_conditional_stays_in_current_func(self):
        child = EventCommand.return_cmd()
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=len(child) + 1)
        f1_cmd = EventCommand.script_speed(7)
        ev = build_script([{0: [if_cmd, child], 1: [f1_cmd, EventCommand.return_cmd()]}])
        model = make_command_model(ev)
        # Startup / Idle:
        #   0x20: If(!has_item(Wood Sword))     [3B, jump=2 -> 0x24]
        #   0x23:   Return                      [1B]
        # Activate:
        #   0x24: Set script speed to 07        [2B]
        #   0x26: Return
        obj0 = model.index(0, 0, QModelIndex())
        f0 = model.index(0, 0, obj0)

        to_paste = [(CommandItem("Pause", EventCommand.pause(1), 0), 0)]
        if_idx = model.index(0, 0, f0)
        model.paste_items(to_paste, model.index(0, 0, if_idx))
        # Startup / Idle:
        #   0x20: If(!has_item(Wood Sword))     [3B, jump=3 -> 0x25]
        #   0x23:   Return                      [1B]
        #   0x24:   Pause for 1 second          [1B]
        # Activate:
        #   0x25: Set script speed to 07        [2B]
        #   0x27: Return

        new_f0 = model.index(0, 0, obj0)
        new_f1 = model.index(1, 0, obj0)
        assert model.rowCount(model.index(0, 0, new_f0)) == 2
        assert model.rowCount(new_f1) == 2
        assert model.index(0, 0, new_f1).internalPointer().command == f1_cmd

    def test_copy_and_paste_ignore_non_command_nodes(self):
        ev = build_script([EventCommand.pause(1), EventCommand.return_cmd()])
        model = make_command_model(ev)
        # Object 00:
        #   Startup / Idle:
        #     0x20: Pause for 1 second
        #     0x21: Return
        #   Activate -> Link to Startup / Idle
        obj0 = model.index(0, 0, QModelIndex())
        f0 = model.index(0, 0, obj0)
        f1_link = model.index(1, 0, obj0)
        cmd0 = model.index(0, 0, f0)

        assert model.copy_items([obj0]) == []
        assert model.copy_items([f0]) == []

        copied = model.copy_items([cmd0])
        snapshot = bytes(ev.to_packet_bytes())
        model.paste_items(copied, obj0)
        model.paste_items(copied, f1_link)
        # State unchanged
        assert bytes(ev.to_packet_bytes()) == snapshot

    def test_cut_multiple_objects_deletes_the_selected_objects(self):
        c0, c1, c2 = EventCommand.script_speed(0), EventCommand.script_speed(1), EventCommand.script_speed(2)
        ret = EventCommand.return_cmd()
        ev = build_script([{0: [c0, ret]}, {0: [c1, ret]}, {0: [c2, ret]}])
        model = make_command_model(ev)
        # Object 00 -> Startup: 0x60: Set script speed to 00, 0x62: Return
        # Object 01 -> Startup: 0x63: Set script speed to 01, 0x65: Return
        # Object 02 -> Startup: 0x66: Set script speed to 02, 0x68: Return

        model.cut_items([model.index(0, 0, QModelIndex()), model.index(1, 0, QModelIndex())])
        # Object 00 -> Startup: 0x20: Set script speed to 02, 0x22: Return

        assert ev.num_objects == 1
        rem_f0 = _func0_idx(model)
        assert model.index(0, 0, rem_f0).internalPointer().command == c2


# ------------------------------------------------------------------ #
# Drag & Drop (Ordering, Conditionals, Guards, Overlapping Pointers) #
# ------------------------------------------------------------------ #

class TestDragDrop:
    def test_drag_drop_moves_commands(self, minimal_model):
        model, _, f0, _ = minimal_model
        cmd1 = EventCommand.pause(1)
        cmd2 = EventCommand.end_cmd()
        model.insert_command(f0, 0, cmd1)
        model.insert_command(f0, 1, cmd2)
        # 0x20: Pause for 1 second              [1B]
        # 0x21: End                             [1B]
        # 0x22: Return

        mime = model.mimeData([model.index(0, 0, f0)])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(1, 0, f0))
        # 0x20: End                             [1B]
        # 0x21: Pause for 1 second              [1B]
        # 0x22: Return

        assert model.index(0, 0, f0).internalPointer().command == cmd2
        assert model.index(1, 0, f0).internalPointer().command == cmd1

    def test_drop_into_conditional_syncs_script_data(self, minimal_model):
        model, event, f0, _ = minimal_model
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=0)
        to_drop = EventCommand.end_cmd()
        model.insert_command(f0, 0, if_cmd)
        model.insert_command(f0, 1, to_drop)
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=1 -> 0x23]
        # 0x23: End                             [1B]
        # 0x24: Return

        mime = model.mimeData([model.index(1, 0, f0)])
        model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(0, 0, f0))
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=2 -> 0x24]
        # 0x23:   End                           [1B]
        # 0x24: Return

        if_item = model.index(0, 0, f0).internalPointer()
        expected_jump = len(to_drop) + 1
        assert if_item.command.args[-1] == expected_jump
        assert _jump_byte_in_data(event, if_item) == expected_jump

    def test_drop_downward_into_conditional_does_not_corrupt(self):
        pause_cmd = EventCommand.pause(1)
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=1)  # empty block
        ret_cmd = EventCommand.return_cmd()
        ev = build_script([pause_cmd, if_cmd, ret_cmd])
        model = make_command_model(ev)
        # 0x20: Pause for 1 second              [1B]
        # 0x21: If(!has_item(Wood Sword))       [3B, jump=1 -> 0x24]
        # 0x24: Return
        f0 = _func0_idx(model)

        mime = model.mimeData([model.index(0, 0, f0)])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(1, 0, f0))
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=2 -> 0x24]
        # 0x23:   Pause for 1 second            [1B]
        # 0x24: Return

        new_if_idx = model.index(0, 0, f0)
        assert new_if_idx.internalPointer().command == EventCommand.if_has_item(
            item_id=1, jump_bytes=len(pause_cmd) + 1
        )
        assert model.rowCount(new_if_idx) == 1
        assert model.index(0, 0, new_if_idx).internalPointer().command == pause_cmd
        assert model.index(1, 0, f0).internalPointer().command == ret_cmd

    def test_drop_reorder_inside_same_conditional_preserves_jump(self):
        cmd_a = EventCommand.script_speed(1)
        cmd_b = EventCommand.script_speed(2)
        body_jump = len(cmd_a) + len(cmd_b) + 1  # 4B body + 1 = 5
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=body_jump)
        after_cmd = EventCommand.pause(1)
        ev = build_script([if_cmd, cmd_a, cmd_b, after_cmd, EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=5 -> 0x27]
        # 0x23:   Set script speed to 01        [2B]
        # 0x25:   Set script speed to 02        [2B]
        # 0x27: Pause for 1 second              [1B]
        # 0x28: Return
        f0 = _func0_idx(model)
        if_idx = model.index(0, 0, f0)

        mime = model.mimeData([model.index(0, 0, if_idx)])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(1, 0, if_idx))
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=5 -> 0x27]
        # 0x23:   Set script speed to 02        [2B]
        # 0x25:   Set script speed to 01        [2B]
        # 0x27: Pause for 1 second              [1B]
        # 0x28: Return

        new_if_idx = model.index(0, 0, f0)
        assert new_if_idx.internalPointer().command.args[-1] == body_jump
        assert model.rowCount(new_if_idx) == 2
        assert model.index(0, 0, new_if_idx).internalPointer().command == cmd_b
        assert model.index(1, 0, new_if_idx).internalPointer().command == cmd_a
        assert model.index(1, 0, f0).internalPointer().command == after_cmd

    def test_drop_multiple_items_out_of_conditional_updates_jump_for_all(self):
        c1, c2, c3 = EventCommand.script_speed(1), EventCommand.script_speed(2), EventCommand.script_speed(3)
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=len(c1) + len(c2) + len(c3) + 1)
        outside = EventCommand.pause(1)
        ev = build_script([if_cmd, c1, c2, c3, outside, EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=7 -> 0x29]
        # 0x23:   Set script speed to 01        [2B]
        # 0x25:   Set script speed to 02        [2B]
        # 0x27:   Set script speed to 03        [2B]
        # 0x29: Pause for 1 second              [1B]
        # 0x2A: Return
        f0 = _func0_idx(model)
        if_idx = model.index(0, 0, f0)

        mime = model.mimeData([model.index(0, 0, if_idx), model.index(1, 0, if_idx)])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(1, 0, f0))
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=3 -> 0x25]
        # 0x23:   Set script speed to 03        [2B]
        # 0x25: Pause for 1 second              [1B]
        # 0x26: Set script speed to 01          [2B]
        # 0x28: Set script speed to 02          [2B]
        # 0x2A: Return

        new_if_idx = model.index(0, 0, f0)
        # Only c3 (2B) remains inside -> jump = 2 + 1 = 3
        assert new_if_idx.internalPointer().command.args[-1] == len(c3) + 1
        assert model.rowCount(new_if_idx) == 1
        assert model.index(0, 0, new_if_idx).internalPointer().command == c3
        assert model.index(1, 0, f0).internalPointer().command == outside

    def test_drop_onto_last_command_of_func0_stays_in_func0(self):
        c0, c1 = EventCommand.pause(1), EventCommand.end_cmd()
        f1_cmd = EventCommand.script_speed(9)
        ev = build_script([{0: [c0, c1], 1: [f1_cmd, EventCommand.return_cmd()]}])
        model = make_command_model(ev)
        # Startup / Idle:
        #   0x20: Pause for 1 second            [1B]
        #   0x21: End                           [1B]
        # Activate:
        #   0x22: Set script speed to 09        [2B]
        #   0x24: Return
        obj0 = model.index(0, 0, QModelIndex())
        f0 = model.index(0, 0, obj0)

        mime = model.mimeData([model.index(0, 0, f0)])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(1, 0, f0))
        # Startup / Idle:
        #   0x20: End                           [1B]
        #   0x21: Pause for 1 second            [1B]
        # Activate:
        #   0x22: Set script speed to 09        [2B]
        #   0x24: Return

        new_f0 = model.index(0, 0, obj0)
        new_f1 = model.index(1, 0, obj0)
        assert model.rowCount(new_f0) == 2
        assert model.index(0, 0, new_f0).internalPointer().command == c1
        assert model.index(1, 0, new_f0).internalPointer().command == c0
        assert model.index(0, 0, new_f1).internalPointer().command == f1_cmd

    def test_object_and_function_nodes_not_draggable_and_invalid_drops_rejected(self):
        ev = build_script([{
            0: [EventCommand.pause(1), EventCommand.return_cmd()],
            1: [EventCommand.script_speed(5), EventCommand.return_cmd()],
        }])
        model = make_command_model(ev)
        # Object 00:
        #   Startup / Idle:
        #     0x20: Pause for 1 second          [1B]
        #     0x21: Return
        #   Activate:
        #     0x22: Set script speed to 05      [2B]
        #     0x24: Return
        #   Touch -> Link to Activate
        obj0 = model.index(0, 0, QModelIndex())
        f0 = model.index(0, 0, obj0)
        f1 = model.index(1, 0, obj0)
        f2_link = model.index(2, 0, obj0)
        assert f2_link.internalPointer().is_link

        assert not (model.flags(obj0) & Qt.ItemFlag.ItemIsDragEnabled)
        assert not (model.flags(f0) & Qt.ItemFlag.ItemIsDragEnabled)
        assert not (model.flags(f2_link) & Qt.ItemFlag.ItemIsDragEnabled)

        cmd_idx = model.index(0, 0, f0)
        mime = model.mimeData([cmd_idx])
        assert not model.canDropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, obj0)
        assert not model.canDropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, f2_link)
        assert not model.canDropMimeData(model.mimeData([obj0]), Qt.DropAction.MoveAction, -1, 0, f1)

        assert model.dropMimeData(model.mimeData([cmd_idx]), Qt.DropAction.MoveAction, -1, 0, f1)
        # Object 00:
        #   Startup / Idle:
        #     0x20: Return
        #   Activate:
        #     0x21: Pause for 1 second          [1B]
        #     0x22: Set script speed to 05      [2B]
        #     0x24: Return
        new_f1 = model.index(1, 0, obj0)
        assert model.index(0, 0, new_f1).internalPointer().command == EventCommand.pause(1)
        assert model.index(1, 0, new_f1).internalPointer().command == EventCommand.script_speed(5)

    def test_multi_item_copy_and_drop_preserve_script_address_order(self):
        c1, c2, c3 = EventCommand.script_speed(1), EventCommand.script_speed(2), EventCommand.script_speed(3)
        ev = build_script([c1, c2, c3, EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: Set script speed to 01          [2B]
        # 0x22: Set script speed to 02          [2B]
        # 0x24: Set script speed to 03          [2B]
        # 0x26: Return
        f0 = _func0_idx(model)
        idx0, idx1, idx2 = model.index(0, 0, f0), model.index(1, 0, f0), model.index(2, 0, f0)

        # Reverse click order [idx1, idx0] must still copy and move in script order [c1, c2]
        copied = model.copy_items([idx1, idx0])
        assert [it.command for it, _ in copied] == [c1, c2]

        mime = model.mimeData([idx1, idx0])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, idx2)
        # 0x20: Set script speed to 03          [2B]
        # 0x22: Set script speed to 01          [2B]
        # 0x24: Set script speed to 02          [2B]
        # 0x26: Return
        assert [model.index(r, 0, f0).internalPointer().command for r in range(3)] == [c3, c1, c2]

    def test_nested_selection_grandchild_and_ancestor_copy_and_drop(self):
        """Selecting OuterIf and LeafCmd (skipping InnerIf) must treat only OuterIf
        as a root: copy must not duplicate LeafCmd and drop must not over-delete."""
        leaf = EventCommand.script_speed(1)
        inner = EventCommand.if_storyline_counter_lt(5, len(leaf) + 1)
        outer = EventCommand.if_has_item(item_id=1, jump_bytes=len(inner) + len(leaf) + 1)
        survivor = EventCommand.script_speed(9)
        ev = build_script([outer, inner, leaf, survivor, EventCommand.return_cmd()])
        model = make_command_model(ev)
        # 0x20: If(!has_item(Wood Sword))       [3B, jump=6 -> 0x28]
        # 0x23:   If(Storyline < 0x05)          [3B, jump=3 -> 0x28]
        # 0x26:     Set script speed to 01      [2B]
        # 0x28: Set script speed to 09          [2B]
        # 0x2A: Return
        f0 = _func0_idx(model)

        outer_idx = model.index(0, 0, f0)
        inner_idx = model.index(0, 0, outer_idx)
        leaf_idx = model.index(0, 0, inner_idx)
        survivor_idx = model.index(1, 0, f0)

        assert len(model.copy_items([outer_idx, leaf_idx])) == 1

        mime = model.mimeData([outer_idx, leaf_idx])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, survivor_idx)
        # 0x20: Set script speed to 09          [2B]
        # 0x22: If(!has_item(Wood Sword))       [3B, jump=6 -> 0x2A]
        # 0x25:   If(Storyline < 0x05)          [3B, jump=3 -> 0x2A]
        # 0x28:     Set script speed to 01      [2B]
        # 0x2A: Return

        assert model.rowCount(f0) == 3  # survivor, outer, Return
        assert model.index(0, 0, f0).internalPointer().command == survivor
        moved_outer = model.index(1, 0, f0)
        assert moved_outer.internalPointer().command == outer
        moved_inner = model.index(0, 0, moved_outer)
        assert model.index(0, 0, moved_inner).internalPointer().command == leaf

    def test_synthetic_overlapping_pointers_drag_drop_into_if_preserves_unrelated_objects(self):
        """Synthetic CI-safe counterpart to the Scene 001 ROM overlap regression:
        multiple objects with shared function pointers and conditionals in earlier
        objects, plus a newly-appended last object containing [If, ChangeLocation, Return].
        Dragging ChangeLocation into If must leave tree == re-parsed script and
        leave every unrelated object's conditional jump bytes intact."""
        ret = EventCommand.return_cmd()
        body0 = EventCommand.script_speed(2)
        if_obj0 = EventCommand.if_has_item(item_id=1, jump_bytes=len(body0) + 1)
        body1 = EventCommand.pause(1)
        if_obj1 = EventCommand.if_storyline_counter_lt(5, len(body1) + 1)

        if_last = EventCommand.if_has_item(item_id=3, jump_bytes=1)  # empty If
        cl_last = EventCommand.change_location(0x001, 5, 6)

        ev = build_script([
            {0: [if_obj0, body0, ret]},
            {0: [if_obj1, body1, ret]},
            {0: [if_last, cl_last, ret]},
        ])
        # Introduce a cross-object shared pointer (Obj 1 Activate -> Obj 0 Startup)
        ev.set_function_link(1, 1, 0, 0)

        model = make_command_model(ev)
        # Object 00 -> Startup:
        #   0x60: If(!has_item(Wood Sword))               [3B, jump=3 -> 0x65]
        #   0x63:   Set script speed to 02                [2B]
        #   0x65: Return
        # Object 01 -> Startup:
        #   0x66: If(Storyline < 0x05)                    [3B, jump=2 -> 0x6A]
        #   0x69:   Pause for 1 second                    [1B]
        #   0x6A: Return
        #   Activate -> Link to Object 00 Startup (0x60)
        # Object 02 -> Startup:
        #   0x6B: If(!has_item(SteelSaber))               [3B, jump=1 -> 0x6E]
        #   0x6E: Change Location(Crono's Kitchen, 5,6)   [5B]
        #   0x73: Return
        last_obj_row = model.rowCount(QModelIndex()) - 1
        before = _snapshot_unrelated_jumps(model, last_obj_row)
        assert len(before) == 2

        func_index, if_index, cl_index = _find_if_cl_return_func(model)
        assert func_index is not None

        mime = model.mimeData([cl_index])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, if_index)
        # Object 00 & Object 01 unchanged; Object 02 -> Startup becomes:
        #   0x6B: If(!has_item(SteelSaber))               [3B, jump=6 -> 0x73]
        #   0x6E:   Change Location(Crono's Kitchen, 5,6) [5B]
        #   0x73: Return

        discrepancies: list[str] = []
        assert _compare_items(model._root_item.children, process_script(ev), [], discrepancies), (
            "\n".join(discrepancies)
        )
        assert _snapshot_unrelated_jumps(model, last_obj_row) == before

    @pytest.mark.rom
    def test_rom_drag_drop_into_if_no_discrepancy(self, scene_001_ct_rom):
        """ROM regression: after moving ChangeLocation into If in the last object of
        Scene 001, re-projecting the EventScript must produce an identical tree."""
        script = scene_001_ct_rom.script_manager.get_script(_LOC_ID)
        model = make_command_model(script, location_id=_LOC_ID)

        func_index, if_index, cl_index = _find_if_cl_return_func(model)
        if func_index is None:
            pytest.skip("Test ROM does not have [If, ChangeLocation] in the last object of Scene 001.")

        # Last object's function starts as:
        #   If(...)
        #   Change Location(...)
        #   Return
        if_item = if_index.internalPointer()
        cl_command = cl_index.internalPointer().command.copy()
        model.delete_command(cl_index)
        model.insert_command(model.get_index_for_item(if_item), 0, cl_command)
        # After moving Change Location inside the If:
        #   If(...)
        #     Change Location(...)
        #   Return

        discrepancies: list[str] = []
        assert _compare_items(model._root_item.children, process_script(script), [], discrepancies), (
            "Tree discrepancies after drag-drop into If:\n" + "\n".join(f"  - {d}" for d in discrepancies)
        )

    @pytest.mark.rom
    def test_rom_resync_does_not_corrupt_unrelated_objects(self, scene_001_ct_rom):
        """ROM regression: objects other than the last one must keep identical
        conditional jump bytes after moving ChangeLocation into If."""
        script = scene_001_ct_rom.script_manager.get_script(_LOC_ID)
        model = make_command_model(script, location_id=_LOC_ID)

        func_index, if_index, cl_index = _find_if_cl_return_func(model)
        if func_index is None:
            pytest.skip("Test ROM does not have [If, ChangeLocation] in the last object of Scene 001.")

        last_obj_row = model.rowCount(QModelIndex()) - 1
        before = _snapshot_unrelated_jumps(model, last_obj_row)

        # Move Change Location inside the preceding If in the last object
        if_item = if_index.internalPointer()
        cl_command = cl_index.internalPointer().command.copy()
        model.delete_command(cl_index)
        model.insert_command(model.get_index_for_item(if_item), 0, cl_command)

        after = _snapshot_unrelated_jumps(model, last_obj_row)
        corrupted = {a: (before[a], after.get(a)) for a in before if before[a] != after.get(a)}
        assert not corrupted, (
            "Jump bytes corrupted for unrelated objects:\n"
            + "\n".join(f"  addr=0x{a:04X}: was {v[0]}, now {v[1]}" for a, v in sorted(corrupted.items()))
        )


# ------------------------------------------------------------------ #
# AST-Backed Model Guarantees (Direction Flip, Promotion, Rollback)  #
# ------------------------------------------------------------------ #

class TestAstModelGuarantees:
    def test_drag_drop_flips_goto_direction_automatically(self):
        """Dragging a Goto target from after the Goto to before it (and back)
        must automatically flip 0x10 (forward) <-> 0x11 (backward)."""
        anchor = EventCommand.script_speed(1)   # 2B at 0x20
        jmp = EventCommand.jump_forward(2)      # 2B at 0x22 -> target = 0x22 + 1 + 2 = 0x25
        filler = EventCommand.pause(1)          # 1B at 0x24
        target = EventCommand.script_speed(9)   # 2B at 0x25
        ret = EventCommand.return_cmd()         # 1B at 0x27
        script = build_script([anchor, jmp, filler, target, ret])
        model = make_command_model(script)
        f0 = _func0_idx(model)

        # Move `target` (row 3) right after `anchor` (row 0) -> before `jmp`
        mime = model.mimeData([model.index(3, 0, f0)])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(0, 0, f0))
        # Layout: [anchor(0x20,2B), target(0x22,2B), jmp(0x24,2B), filler(0x26,1B), ret(0x27,1B)]
        jmp_item = model.index(2, 0, f0).internalPointer()
        target_item = model.index(1, 0, f0).internalPointer()
        assert jmp_item.command.command == 0x11  # flipped to backward jump
        assert jmp_item.address + 1 - jmp_item.command.args[0] == target_item.address

        # Move `target` (row 1) back after `filler` (row 3) -> after `jmp`
        mime = model.mimeData([model.index(1, 0, f0)])
        assert model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, model.index(3, 0, f0))
        # Layout: [anchor(0x20,2B), jmp(0x22,2B), filler(0x24,1B), target(0x25,2B), ret(0x27,1B)]
        jmp_item = model.index(1, 0, f0).internalPointer()
        target_item = model.index(3, 0, f0).internalPointer()
        assert jmp_item.command.command == 0x10  # flipped back to forward jump
        assert jmp_item.address + 1 + jmp_item.command.args[0] == target_item.address

    def test_update_conditional_to_non_conditional_promotes_body(self):
        c1, c2 = EventCommand.script_speed(1), EventCommand.script_speed(2)
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=len(c1) + len(c2) + 1)
        ret = EventCommand.return_cmd()
        script = build_script([if_cmd, c1, c2, ret])
        model = make_command_model(script)
        f0 = _func0_idx(model)

        if_item = model.index(0, 0, f0).internalPointer()
        replacement = EventCommand.pause(1)
        model.update_command(if_item, replacement)

        assert model.rowCount(f0) == 4
        assert [model.index(r, 0, f0).internalPointer().command for r in range(4)] == [
            replacement, c1, c2, ret
        ]

    def test_update_command_to_goto_resolves_target_symbolically(self):
        """Updating a command to a Goto resolves the menu's relative offset into a
        symbolic NodeTarget so subsequent insertions between Goto and target shift it."""
        c0 = EventCommand.pause(1)              # 0x20 (1B)
        c1 = EventCommand.script_speed(1)       # 0x21 (2B)
        target = EventCommand.script_speed(9)   # 0x23 (2B)
        ret = EventCommand.return_cmd()         # 0x25 (1B)
        script = build_script([c0, c1, target, ret])
        model = make_command_model(script)
        f0 = _func0_idx(model)

        # Replace c0 at 0x20 with Goto targeting `target` at 0x23 -> arg = 0x23 - 0x20 - 1 = 2
        # Wait: replacing 1B c0 with 2B Goto shifts c1 to 0x22 and target to 0x24;
        # GotoMenu computes offset against the pre-edit layout where target is at 0x23.
        model.update_command(model.index(0, 0, f0).internalPointer(), EventCommand.jump_forward(2))
        jmp_item = model.index(0, 0, f0).internalPointer()
        target_item = model.index(2, 0, f0).internalPointer()
        assert jmp_item.command.command == 0x10
        assert jmp_item.address + 1 + jmp_item.command.args[0] == target_item.address

        # Insert a 2B command between Goto and target -> Goto must stay locked on target
        model.insert_command(f0, 1, EventCommand.script_speed(4))
        jmp_item = model.index(0, 0, f0).internalPointer()
        target_item = model.index(3, 0, f0).internalPointer()
        assert jmp_item.address + 1 + jmp_item.command.args[0] == target_item.address

    def test_paste_loop_twice_produces_independent_self_contained_loops(self):
        head = EventCommand.script_speed(7)  # 2B at 0x20
        loop = EventCommand.jump_back(3)     # 2B at 0x22 -> 0x22 + 1 - 3 = 0x20 (head)
        ret = EventCommand.return_cmd()      # 1B at 0x24
        script = build_script([head, loop, ret])
        model = make_command_model(script)
        f0 = _func0_idx(model)

        copied = model.copy_items([model.index(0, 0, f0), model.index(1, 0, f0)])
        model.paste_items(copied, model.index(1, 0, f0))
        model.paste_items(copied, model.index(3, 0, f0))

        # [head0, loop0, head1, loop1, head2, loop2, ret]
        assert model.rowCount(f0) == 7
        for pair_idx in (0, 2, 4):
            h = model.index(pair_idx, 0, f0).internalPointer()
            j = model.index(pair_idx + 1, 0, f0).internalPointer()
            assert h.command == head
            assert j.command.command == 0x11
            assert j.address + 1 - j.command.args[0] == h.address

    def test_cross_location_paste_preserves_internal_loop(self):
        head = EventCommand.script_speed(7)
        loop = EventCommand.jump_back(3)
        ret = EventCommand.return_cmd()
        src = build_script([head, loop, ret])
        dst = build_script([EventCommand.pause(1), ret])
        backend = StubBackend({0: src, 1: dst})
        model = make_command_model(backend, location_id=0)
        f0 = _func0_idx(model)

        copied = model.copy_items([model.index(0, 0, f0), model.index(1, 0, f0)])
        model.change_location(1)
        dst_f0 = _func0_idx(model)
        model.paste_items(copied, model.index(0, 0, dst_f0))

        assert model.rowCount(dst_f0) == 4
        pasted_head = model.index(1, 0, dst_f0).internalPointer()
        pasted_loop = model.index(2, 0, dst_f0).internalPointer()
        assert pasted_head.command == head
        assert pasted_loop.command.command == 0x11
        assert pasted_loop.address + 1 - pasted_loop.command.args[0] == pasted_head.address

    def test_failed_transaction_rolls_back_and_subsequent_edits_still_work(self):
        """After a failed edit (JumpRangeError), ID-based resolution ensures
        subsequent edits mutate the live restored AST rather than detached nodes."""
        filler = [EventCommand.script_speed(1) for _ in range(127)]  # 254 bytes (exact max body)
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=255)
        script = build_script([if_cmd, *filler, EventCommand.return_cmd()])
        model = make_command_model(script)
        f0 = _func0_idx(model)
        if_idx = model.index(0, 0, f0)

        snap = bytes(script.to_packet_bytes())
        with pytest.raises(JumpRangeError):
            model.insert_command(if_idx, 0, EventCommand.pause(1))
        assert bytes(script.to_packet_bytes()) == snap
        assert model.rowCount(if_idx) == 127

        # Subsequent valid edit on the same ConditionalNode index must succeed!
        model.delete_command(model.index(0, 0, if_idx))
        assert model.rowCount(if_idx) == 126
        assert if_idx.internalPointer().command.args[-1] == 253

    def test_deleting_only_command_in_function_raises_and_rolls_back(self, minimal_model):
        model, script, f0, _ = minimal_model
        snap = bytes(script.to_packet_bytes())
        with pytest.raises(EmptyFunctionError):
            model.delete_command(model.index(0, 0, f0))
        assert bytes(script.to_packet_bytes()) == snap
        assert model.rowCount(f0) == 1

    def test_drop_mime_data_catches_compile_errors_and_emits_signal(self, qtbot):
        """Dragging the sole command out of a function or overflowing a conditional
        must return False, roll back, and emit editError rather than raising into Qt."""
        ret = EventCommand.return_cmd()
        script = build_script([{0: [ret], 1: [EventCommand.pause(1), ret]}])
        model = make_command_model(script)
        obj0 = model.index(0, 0, QModelIndex())
        f0 = model.index(0, 0, obj0)
        f1 = model.index(1, 0, obj0)

        snap = bytes(script.to_packet_bytes())
        mime = model.mimeData([model.index(0, 0, f0)])
        with qtbot.waitSignal(model.editError, timeout=100) as blocker:
            ok = model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, f1)
        assert ok is False
        assert "empty" in blocker.args[0].lower()
        assert bytes(script.to_packet_bytes()) == snap
        assert model._drag_items == []

        # Also test JumpRangeError on drag-into-full-conditional
        filler = [EventCommand.script_speed(1) for _ in range(127)]  # 254B max
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=255)
        extra = EventCommand.pause(1)
        script2 = build_script([if_cmd, *filler, extra, ret])
        model2 = make_command_model(script2)
        f0_2 = _func0_idx(model2)
        snap2 = bytes(script2.to_packet_bytes())
        mime2 = model2.mimeData([model2.index(1, 0, f0_2)])
        with qtbot.waitSignal(model2.editError, timeout=100) as blocker2:
            ok2 = model2.dropMimeData(mime2, Qt.DropAction.MoveAction, -1, 0, model2.index(0, 0, f0_2))
        assert ok2 is False
        assert "out of range" in blocker2.args[0].lower()
        assert bytes(script2.to_packet_bytes()) == snap2

    def test_same_script_copy_delete_target_then_paste_falls_back_cleanly(self):
        """Copying a Goto, deleting its external target, and pasting back into the
        same script must fall back to RawRelativeTarget instead of DanglingJumpError."""
        c1 = EventCommand.script_speed(1)  # 2B at 0x20
        jmp = EventCommand.jump_back(3)    # 2B at 0x22 -> 0x20 (c1)
        ret = EventCommand.return_cmd()
        script = build_script([c1, jmp, ret])
        model = make_command_model(script)
        f0 = _func0_idx(model)

        copied = model.copy_items([model.index(1, 0, f0)])
        model.delete_command(model.index(0, 0, f0))  # deletes c1 (original target)

        assert model.paste_items(copied, model.index(0, 0, f0)) is True
        assert model.rowCount(f0) == 3
        pasted_jmp = model.index(1, 0, f0).internalPointer()
        assert pasted_jmp.command == EventCommand.jump_back(3)

    def test_append_function_returns_allocated_func_id(self):
        script = build_script([EventCommand.return_cmd()])
        model = make_command_model(script)
        assert model.append_function(0) == 3
        assert model.append_function(0) == 4
        model.remove_function(0, 3)
        assert model.append_function(0) == 3
