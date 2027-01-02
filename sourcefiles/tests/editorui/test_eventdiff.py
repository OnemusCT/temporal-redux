"""Tests for the event diff engine."""
from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtCore import QItemSelectionModel

from editorui.diffwindow import DiffFilterMode, DiffWindow, _Direction
from editorui.eventdiff import (
    CROSS_PLATFORM_INCOMPATIBLE_OPCODES,
    CopyEligibility,
    DiffStatus,
    PC_ONLY_OPCODES,
    compute_location_diff,
    compute_location_identical,
    copy_diff_lines,
    get_copy_eligibility,
)
from eventast import (
    ConditionalNode,
    EmptyPointerStrategy,
    EmptySlot,
    EventScript,
    GotoNode,
    JumpRangeError,
    NodeTarget,
    RawRelativeTarget,
    ScriptObject,
)
from jetsoftime.eventcommand import EventCommand, Platform
from jetsoftime.freespace import FreeSpaceError
from tests.helpers import StubBackend, build_script_from_map as _build_script


class TestIdenticalScripts:
    def test_single_function_identical(self):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 0)
        assert diff.is_identical
        assert diff.left_num_objects == 1
        assert diff.right_num_objects == 1
        assert len(diff.functions) == 1
        assert all(line.status == DiffStatus.EQUAL for line in diff.functions[0].lines)

    def test_multiple_objects_identical(self):
        cmds0 = [EventCommand.script_speed(1), EventCommand.return_cmd()]
        cmds1 = [EventCommand.set_speed(3), EventCommand.return_cmd()]
        left = _build_script(2, {(0, 0): cmds0, (1, 0): cmds1})
        right = _build_script(2, {(0, 0): cmds0, (1, 0): cmds1})

        diff = compute_location_diff(left, right, 0)
        assert diff.is_identical

    def test_empty_scripts_identical(self):
        left = _build_script(1, {(0, 0): [EventCommand.return_cmd()]})
        right = _build_script(1, {(0, 0): [EventCommand.return_cmd()]})

        diff = compute_location_diff(left, right, 0)
        assert diff.is_identical


class TestAddedRemovedCommands:
    def test_command_added_on_right(self):
        left_cmds = [EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        assert not diff.is_identical
        lines = diff.functions[0].lines

        # Should have at least one RIGHT_ONLY line for the added command
        right_only = [l for l in lines if l.status == DiffStatus.RIGHT_ONLY]
        assert len(right_only) >= 1

    def test_command_removed_on_right(self):
        left_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        right_cmds = [EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        assert not diff.is_identical
        lines = diff.functions[0].lines

        left_only = [l for l in lines if l.status == DiffStatus.LEFT_ONLY]
        assert len(left_only) >= 1

    def test_extra_object_on_left(self):
        cmds = [EventCommand.return_cmd()]
        left = _build_script(2, {(0, 0): cmds, (1, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 0)
        assert diff.left_num_objects == 2
        assert diff.right_num_objects == 1
        assert not diff.is_identical

        # Object 1's functions should be LEFT_ONLY
        obj1_funcs = [f for f in diff.functions if f.object_index == 1]
        assert len(obj1_funcs) > 0
        for func_diff in obj1_funcs:
            assert all(l.status == DiffStatus.LEFT_ONLY for l in func_diff.lines)

    def test_extra_object_on_right(self):
        cmds = [EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(2, {(0, 0): cmds, (1, 0): cmds})

        diff = compute_location_diff(left, right, 0)
        assert diff.left_num_objects == 1
        assert diff.right_num_objects == 2

        obj1_funcs = [f for f in diff.functions if f.object_index == 1]
        assert len(obj1_funcs) > 0
        for func_diff in obj1_funcs:
            assert all(l.status == DiffStatus.RIGHT_ONLY for l in func_diff.lines)


class TestModifiedCommands:
    def test_same_opcode_different_args(self):
        left_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(10), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        assert not diff.is_identical
        lines = diff.functions[0].lines

        modified = [l for l in lines if l.status == DiffStatus.MODIFIED]
        assert len(modified) == 1
        assert modified[0].left == EventCommand.script_speed(5)
        assert modified[0].right == EventCommand.script_speed(10)

    def test_different_opcodes_in_same_position(self):
        left_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        right_cmds = [EventCommand.set_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        assert not diff.is_identical
        lines = diff.functions[0].lines

        # The differing command should show up as MODIFIED or LEFT_ONLY/RIGHT_ONLY
        non_equal = [l for l in lines if l.status != DiffStatus.EQUAL]
        assert len(non_equal) >= 1


class TestMultipleFunctions:
    def test_different_functions_diffed_independently(self):
        """Startup identical, Activate differs."""
        startup = [EventCommand.return_cmd()]
        activate_left = [EventCommand.script_speed(1), EventCommand.return_cmd()]
        activate_right = [EventCommand.script_speed(2), EventCommand.return_cmd()]

        left = _build_script(1, {(0, 0): startup, (0, 1): activate_left})
        right = _build_script(1, {(0, 0): startup, (0, 1): activate_right})

        diff = compute_location_diff(left, right, 0)

        startup_diffs = [f for f in diff.functions if f.function_name == "Startup / Idle"]
        activate_diffs = [f for f in diff.functions if f.function_name == "Activate"]

        assert len(startup_diffs) == 1
        assert startup_diffs[0].is_identical

        assert len(activate_diffs) == 1
        assert not activate_diffs[0].is_identical


class TestDiffLineAddresses:
    def test_addresses_preserved(self):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 0)
        lines = diff.functions[0].lines

        for line in lines:
            assert line.left_address is not None
            assert line.right_address is not None

    def test_left_only_has_no_right_address(self):
        left_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        right_cmds = [EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        lines = diff.functions[0].lines

        left_only = [l for l in lines if l.status == DiffStatus.LEFT_ONLY]
        for line in left_only:
            assert line.left is not None
            assert line.right is None


class TestFunctionDiffProperties:
    def test_is_identical_true_when_all_equal(self):
        cmds = [EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 0)
        assert diff.functions[0].is_identical

    def test_is_identical_false_when_any_differ(self):
        left = _build_script(1, {(0, 0): [EventCommand.script_speed(1), EventCommand.return_cmd()]})
        right = _build_script(1, {(0, 0): [EventCommand.script_speed(2), EventCommand.return_cmd()]})

        diff = compute_location_diff(left, right, 0)
        assert not diff.functions[0].is_identical


class TestLocationDiffProperties:
    def test_location_id_stored(self):
        cmds = [EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 42)
        assert diff.location_id == 42

    def test_num_objects_stored(self):
        cmds = [EventCommand.return_cmd()]
        left = _build_script(3, {(0, 0): cmds, (1, 0): cmds, (2, 0): cmds})
        right = _build_script(2, {(0, 0): cmds, (1, 0): cmds})

        diff = compute_location_diff(left, right, 0)
        assert diff.left_num_objects == 3
        assert diff.right_num_objects == 2


# ---------------------------------------------------------------------------
# Step 2: Copy eligibility
# ---------------------------------------------------------------------------

def _make_cmd(opcode: int, args: list[int] | None = None) -> EventCommand:
    """Create a minimal EventCommand with the given opcode and args."""
    cmd = EventCommand(opcode, len(args) if args else 0, [1] * (len(args) if args else 0),
                       [], "test", "test")
    cmd.args = args if args else []
    return cmd


class TestGetCopyEligibility:
    def test_same_platform_always_allowed(self):
        cmd = _make_cmd(0xBB, [0x01])  # textbox — in overrides
        assert get_copy_eligibility(cmd, Platform.SNES, Platform.SNES, False) == CopyEligibility.ALLOWED
        assert get_copy_eligibility(cmd, Platform.PC, Platform.PC, False) == CopyEligibility.ALLOWED

    def test_read_only_target_blocked(self):
        cmd = EventCommand.return_cmd()
        assert get_copy_eligibility(cmd, Platform.SNES, Platform.SNES, True) == CopyEligibility.BLOCKED_READ_ONLY

    def test_read_only_takes_precedence(self):
        cmd = _make_cmd(0x3A, [1, 2])  # PC-only
        assert get_copy_eligibility(cmd, Platform.PC, Platform.SNES, True) == CopyEligibility.BLOCKED_READ_ONLY

    def test_pc_only_to_snes_blocked(self):
        for opcode in PC_ONLY_OPCODES:
            cmd = _make_cmd(opcode, [1, 1])
            result = get_copy_eligibility(cmd, Platform.PC, Platform.SNES, False)
            assert result == CopyEligibility.BLOCKED_PC_ONLY, f"opcode 0x{opcode:02X}"

    def test_pc_only_to_pc_allowed(self):
        for opcode in PC_ONLY_OPCODES:
            cmd = _make_cmd(opcode, [1, 1])
            result = get_copy_eligibility(cmd, Platform.PC, Platform.PC, False)
            assert result == CopyEligibility.ALLOWED

    def test_cross_platform_incompatible_blocked(self):
        for opcode in CROSS_PLATFORM_INCOMPATIBLE_OPCODES:
            cmd = _make_cmd(opcode, [1])
            result = get_copy_eligibility(cmd, Platform.SNES, Platform.PC, False)
            assert result == CopyEligibility.BLOCKED_CROSS_PLATFORM, f"opcode 0x{opcode:02X}"
            result = get_copy_eligibility(cmd, Platform.PC, Platform.SNES, False)
            assert result == CopyEligibility.BLOCKED_CROSS_PLATFORM, f"opcode 0x{opcode:02X}"

    def test_platform_neutral_cross_platform_allowed(self):
        # Return (0x00) has no PC override - should be allowed cross-platform
        cmd = EventCommand.return_cmd()
        assert get_copy_eligibility(cmd, Platform.SNES, Platform.PC, False) == CopyEligibility.ALLOWED
        assert get_copy_eligibility(cmd, Platform.PC, Platform.SNES, False) == CopyEligibility.ALLOWED

    def test_script_speed_cross_platform_allowed(self):
        # 0x87 is not in overrides - same encoding on both platforms
        cmd = EventCommand.script_speed(5)
        assert get_copy_eligibility(cmd, Platform.SNES, Platform.PC, False) == CopyEligibility.ALLOWED


class TestCopyEligibilityOnDiffLines:
    def test_same_platform_all_allowed(self):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 0)
        for func in diff.functions:
            for line in func.lines:
                assert line.copy_left_to_right == CopyEligibility.ALLOWED
                assert line.copy_right_to_left == CopyEligibility.ALLOWED

    def test_read_only_right_blocks_left_to_right(self):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 0, right_read_only=True)
        for func in diff.functions:
            for line in func.lines:
                assert line.copy_left_to_right == CopyEligibility.BLOCKED_READ_ONLY
                # Right to left should still be allowed
                assert line.copy_right_to_left == CopyEligibility.ALLOWED

    def test_read_only_left_blocks_right_to_left(self):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})

        diff = compute_location_diff(left, right, 0, left_read_only=True)
        for func in diff.functions:
            for line in func.lines:
                assert line.copy_left_to_right == CopyEligibility.ALLOWED
                assert line.copy_right_to_left == CopyEligibility.BLOCKED_READ_ONLY

    def test_cross_platform_textbox_blocked(self):
        """Textbox opcode 0xBB has different arg encoding — blocked cross-platform."""
        # Build a command with opcode 0xBB manually
        textbox_cmd = _make_cmd(0xBB, [0x01])
        neutral_cmd = EventCommand.return_cmd()

        left = _build_script(1, {(0, 0): [textbox_cmd, neutral_cmd]}, platform=Platform.SNES)
        right = _build_script(1, {(0, 0): [textbox_cmd, neutral_cmd]}, platform=Platform.PC)

        diff = compute_location_diff(left, right, 0)
        lines = diff.functions[0].lines

        # Find the textbox line
        textbox_lines = [l for l in lines if l.left is not None and l.left.command == 0xBB]
        assert len(textbox_lines) == 1
        assert textbox_lines[0].copy_left_to_right == CopyEligibility.BLOCKED_CROSS_PLATFORM
        assert textbox_lines[0].copy_right_to_left == CopyEligibility.BLOCKED_CROSS_PLATFORM

        # Return command (0x00) should be allowed
        return_opcode = EventCommand.return_cmd().command
        return_lines = [l for l in lines if l.left is not None and l.left.command == return_opcode]
        assert len(return_lines) == 1
        assert return_lines[0].copy_left_to_right == CopyEligibility.ALLOWED
        assert return_lines[0].copy_right_to_left == CopyEligibility.ALLOWED


class TestOpcodeSetIntegrity:
    def test_pc_only_and_incompatible_are_disjoint(self):
        assert PC_ONLY_OPCODES.isdisjoint(CROSS_PLATFORM_INCOMPATIBLE_OPCODES)

    def test_pc_only_are_in_overrides(self):
        from jetsoftime.eventcommand import _PC_ARG_LENS_OVERRIDES
        for opcode in PC_ONLY_OPCODES:
            assert opcode in _PC_ARG_LENS_OVERRIDES, f"0x{opcode:02X} not in overrides"

    def test_incompatible_are_in_overrides(self):
        from jetsoftime.eventcommand import _PC_ARG_LENS_OVERRIDES
        for opcode in CROSS_PLATFORM_INCOMPATIBLE_OPCODES:
            assert opcode in _PC_ARG_LENS_OVERRIDES, f"0x{opcode:02X} not in overrides"

    def test_union_covers_all_overrides(self):
        from jetsoftime.eventcommand import _PC_ARG_LENS_OVERRIDES
        covered = PC_ONLY_OPCODES | CROSS_PLATFORM_INCOMPATIBLE_OPCODES
        for opcode in _PC_ARG_LENS_OVERRIDES:
            assert opcode in covered, f"0x{opcode:02X} not classified"


# ---------------------------------------------------------------------------
# Step 5: Copy operations (Event-level)
# ---------------------------------------------------------------------------

class TestCopyModifiedCommand:
    def test_replace_modified_command_in_target(self):
        """Copying a MODIFIED line replaces the target command via AST."""
        left_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(10), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        modified = [l for l in diff.functions[0].lines if l.status == DiffStatus.MODIFIED]
        assert len(modified) == 1

        copy_diff_lines(diff, modified, left, right, left_to_right=True)

        diff2 = compute_location_diff(left, right, 0)
        assert diff2.is_identical

    def test_replace_preserves_subsequent_commands(self):
        """After replacing a command, subsequent commands remain intact."""
        left_cmds = [EventCommand.script_speed(5), EventCommand.set_speed(3), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(10), EventCommand.set_speed(3), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        modified = [l for l in diff.functions[0].lines if l.status == DiffStatus.MODIFIED]

        copy_diff_lines(diff, modified, left, right, left_to_right=True)

        diff2 = compute_location_diff(left, right, 0)
        assert diff2.is_identical


class TestCopyInsertCommand:
    def test_insert_left_only_into_right(self):
        """Copying a LEFT_ONLY line inserts the command into the right script."""
        left_cmds = [EventCommand.script_speed(5), EventCommand.set_speed(3), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        left_only = [l for l in diff.functions[0].lines if l.status == DiffStatus.LEFT_ONLY]
        assert len(left_only) == 1

        copy_diff_lines(diff, left_only, left, right, left_to_right=True)

        diff2 = compute_location_diff(left, right, 0)
        assert diff2.is_identical

    def test_insert_right_only_into_left(self):
        """Copying a RIGHT_ONLY line inserts the command into the left script."""
        left_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(5), EventCommand.set_speed(3), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        right_only = [l for l in diff.functions[0].lines if l.status == DiffStatus.RIGHT_ONLY]
        assert len(right_only) == 1

        copy_diff_lines(diff, right_only, right, left, left_to_right=False)

        diff2 = compute_location_diff(left, right, 0)
        assert diff2.is_identical


class TestCopyDeleteCommand:
    def test_delete_left_only_from_left(self):
        """Copying absence from right removes the LEFT_ONLY command from left."""
        left_cmds = [EventCommand.script_speed(5), EventCommand.set_speed(3), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        left_only = [l for l in diff.functions[0].lines if l.status == DiffStatus.LEFT_ONLY]
        assert len(left_only) == 1

        copy_diff_lines(diff, left_only, right, left, left_to_right=False)

        diff2 = compute_location_diff(left, right, 0)
        assert diff2.is_identical

    def test_delete_right_only_from_right(self):
        """Copying absence from left removes the RIGHT_ONLY command from right."""
        left_cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        right_cmds = [EventCommand.script_speed(5), EventCommand.set_speed(3), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): left_cmds})
        right = _build_script(1, {(0, 0): right_cmds})

        diff = compute_location_diff(left, right, 0)
        right_only = [l for l in diff.functions[0].lines if l.status == DiffStatus.RIGHT_ONLY]
        assert len(right_only) == 1

        copy_diff_lines(diff, right_only, left, right, left_to_right=True)

        diff2 = compute_location_diff(left, right, 0)
        assert diff2.is_identical


class TestCopyBlocked:
    def test_blocked_command_not_allowed(self):
        """Verify that blocked commands have correct eligibility on diff lines."""
        textbox_cmd = _make_cmd(0xBB, [0x01])
        neutral_cmd = EventCommand.return_cmd()

        left = _build_script(1, {(0, 0): [textbox_cmd, neutral_cmd]}, platform=Platform.SNES)
        right = _build_script(1, {(0, 0): [textbox_cmd, neutral_cmd]}, platform=Platform.PC)

        diff = compute_location_diff(left, right, 0)
        for func in diff.functions:
            for line in func.lines:
                if line.left is not None and line.left.command == 0xBB:
                    assert line.copy_left_to_right != CopyEligibility.ALLOWED
                    assert line.copy_right_to_left != CopyEligibility.ALLOWED


# ---------------------------------------------------------------------------
# Step 6: Batch identical check
# ---------------------------------------------------------------------------

class TestComputeLocationIdentical:
    def test_identical_scripts(self):
        cmds = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})
        assert compute_location_identical(left, right) is True

    def test_different_commands(self):
        left = _build_script(1, {(0, 0): [EventCommand.script_speed(5), EventCommand.return_cmd()]})
        right = _build_script(1, {(0, 0): [EventCommand.script_speed(10), EventCommand.return_cmd()]})
        assert compute_location_identical(left, right) is False

    def test_different_num_objects(self):
        cmds = [EventCommand.return_cmd()]
        left = _build_script(2, {(0, 0): cmds, (1, 0): cmds})
        right = _build_script(1, {(0, 0): cmds})
        assert compute_location_identical(left, right) is False

    def test_extra_command_on_one_side(self):
        left = _build_script(1, {(0, 0): [EventCommand.return_cmd()]})
        right = _build_script(1, {(0, 0): [EventCommand.script_speed(5), EventCommand.return_cmd()]})
        assert compute_location_identical(left, right) is False

    def test_multiple_functions_identical(self):
        startup = [EventCommand.return_cmd()]
        activate = [EventCommand.script_speed(1), EventCommand.return_cmd()]
        left = _build_script(1, {(0, 0): startup, (0, 1): activate})
        right = _build_script(1, {(0, 0): startup, (0, 1): activate})
        assert compute_location_identical(left, right) is True

    def test_agrees_with_full_diff(self):
        """compute_location_identical should agree with LocationDiff.is_identical."""
        cmds_a = [EventCommand.script_speed(5), EventCommand.return_cmd()]
        cmds_b = [EventCommand.script_speed(10), EventCommand.return_cmd()]

        # Identical case
        left = _build_script(1, {(0, 0): cmds_a})
        right = _build_script(1, {(0, 0): cmds_a})
        diff = compute_location_diff(left, right, 0)
        assert compute_location_identical(left, right) == diff.is_identical

        # Different case
        left2 = _build_script(1, {(0, 0): cmds_a})
        right2 = _build_script(1, {(0, 0): cmds_b})
        diff2 = compute_location_diff(left2, right2, 0)
        assert compute_location_identical(left2, right2) == diff2.is_identical


# ---------------------------------------------------------------------------
# AST Diff & Transactional Copy Regressions
# ---------------------------------------------------------------------------

class TestAstConditionalDiffAndCopy:
    def test_body_edit_does_not_flag_enclosing_conditional_header_as_modified(self):
        """Ignoring computed jump_bytes means adding a command inside an If block
        keeps the enclosing If header EQUAL rather than MODIFIED."""
        pause = EventCommand.pause(1)
        speed = EventCommand.script_speed(5)
        ret = EventCommand.return_cmd()

        left = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=len(pause) + 1),
            pause,
            ret,
        ]})
        right = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=len(pause) + len(speed) + 1),
            pause,
            speed,
            ret,
        ]})

        assert compute_location_identical(left, right) is False
        diff = compute_location_diff(left, right, 0)
        lines = diff.functions[0].lines
        assert [l.status for l in lines] == [
            DiffStatus.EQUAL,       # If(item=1) — unchanged header!
            DiffStatus.EQUAL,       # Pause
            DiffStatus.RIGHT_ONLY,  # Speed(5)
            DiffStatus.EQUAL,       # Return
        ]
        assert lines[0].left.args[-1] == 2
        assert lines[0].right.args[-1] == 4

        # Copying Speed(5) R->L inserts inside Left's If and updates its jump_bytes
        copy_diff_lines(diff, [lines[2]], right, left, left_to_right=False)
        assert compute_location_identical(left, right) is True
        assert compute_location_diff(left, right, 0).is_identical

    def test_same_flat_commands_at_different_nesting_depths_are_not_identical(self):
        """Pause inside If (depth 1) vs Pause after empty If (depth 0) must differ."""
        pause = EventCommand.pause(1)
        ret = EventCommand.return_cmd()

        inside = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=len(pause) + 1),
            pause,
            ret,
        ]})
        outside = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=1),
            pause,
            ret,
        ]})

        assert compute_location_identical(inside, outside) is False
        diff = compute_location_diff(inside, outside, 0)
        assert not diff.is_identical

    def test_copy_sibling_after_conditional_stays_outside_conditional(self):
        pause = EventCommand.pause(1)
        speed = EventCommand.script_speed(5)
        ret = EventCommand.return_cmd()
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=len(pause) + 1)

        left = _build_script(1, {(0, 0): [if_cmd, pause, speed, ret]})
        right = _build_script(1, {(0, 0): [if_cmd, pause, ret]})

        diff = compute_location_diff(left, right, 0)
        left_only = [l for l in diff.functions[0].lines if l.status == DiffStatus.LEFT_ONLY]
        assert len(left_only) == 1
        assert left_only[0].left_depth == 0

        copy_diff_lines(diff, left_only, left, right, left_to_right=True)
        assert compute_location_identical(left, right) is True
        # Right's If jump must remain 2 (only Pause inside, Speed is outside)
        r_if = right.get_owned_function(0, 0).body[0]
        assert right.materialize_command(r_if).args[-1] == 2

    def test_copy_multiline_nested_conditional_block_in_reverse_selection_order(self):
        c1 = EventCommand.script_speed(1)
        c2 = EventCommand.script_speed(2)
        c3 = EventCommand.script_speed(3)
        if_b = EventCommand.if_storyline_counter_lt(5, len(c1) + 1)
        if_a = EventCommand.if_has_item(item_id=1, jump_bytes=len(if_b) + len(c1) + len(c2) + 1)
        pause = EventCommand.pause(1)
        ret = EventCommand.return_cmd()

        left = _build_script(1, {(0, 0): [pause, if_a, if_b, c1, c2, c3, ret]})
        right = _build_script(1, {(0, 0): [pause, ret]})

        diff = compute_location_diff(left, right, 0)
        left_only = [l for l in diff.functions[0].lines if l.status == DiffStatus.LEFT_ONLY]
        assert len(left_only) == 5

        # Pass in reversed selection order to verify canonical forward-order application
        copy_diff_lines(diff, list(reversed(left_only)), left, right, left_to_right=True)
        assert compute_location_identical(left, right) is True
        assert compute_location_diff(left, right, 0).is_identical

    def test_copy_modified_command_preserves_backward_goto_in_target(self):
        """Replacing a command targeted by a backward Goto (0x11) with a differently
        sized command must keep the Goto pointing at that command."""
        big_cmd = EventCommand.generic_two_arg(0x2C, 1, 2)  # 3B
        small_cmd = EventCommand.pause(1)                   # 1B
        mid = EventCommand.script_speed(1)                  # 2B
        ret = EventCommand.return_cmd()

        # Right: [small(0x20, 1B), mid(0x21, 2B), jmp(0x23, arg=4 -> 0x20), ret]
        right = _build_script(1, {(0, 0): [small_cmd, mid, EventCommand.jump_back(4), ret]})
        # Left:  [big(0x20, 3B),   mid(0x23, 2B), jmp(0x25, arg=6 -> 0x20), ret]
        left = _build_script(1, {(0, 0): [big_cmd, mid, EventCommand.jump_back(6), ret]})

        diff = compute_location_diff(left, right, 0)
        # Copy ONLY the first modified line (1B -> 3B)
        first_line = diff.functions[0].lines[0]
        assert first_line.status == DiffStatus.MODIFIED
        copy_diff_lines(diff, [first_line], left, right, left_to_right=True)

        # Target's backward Goto must have auto-adjusted from arg=4 to arg=6 (-> 0x20)
        body = right.get_owned_function(0, 0).body
        jmp_stmt = body[2]
        jmp_cmd = right.materialize_command(jmp_stmt)
        jmp_addr = right.layout().node_offset[jmp_stmt.node_id]
        start_addr = right.layout().node_offset[body[0].node_id]
        assert jmp_cmd.command == 0x11
        assert jmp_addr + 1 - jmp_cmd.args[0] == start_addr
        assert compute_location_identical(left, right) is True

    def test_copy_self_contained_loop_remaps_goto_symbolically(self):
        head = EventCommand.script_speed(7)  # 2B
        loop = EventCommand.jump_back(3)     # 2B -> jumps back 3 to head
        ret = EventCommand.return_cmd()

        left = _build_script(1, {(0, 0): [EventCommand.pause(1), head, loop, ret]})
        right = _build_script(1, {(0, 0): [EventCommand.pause(1), ret]})

        diff = compute_location_diff(left, right, 0)
        left_only = [l for l in diff.functions[0].lines if l.status == DiffStatus.LEFT_ONLY]
        copy_diff_lines(diff, left_only, left, right, left_to_right=True)

        # Inserting a command between head and loop in right proves loop is symbolically bound
        f0 = right.get_owned_function(0, 0)
        with right.transaction():
            right.insert_command(f0, 2, EventCommand.pause(1))
        head_addr = right.layout().node_offset[f0.body[1].node_id]
        loop_stmt = f0.body[3]
        loop_addr = right.layout().node_offset[loop_stmt.node_id]
        loop_cmd = right.materialize_command(loop_stmt)
        assert loop_cmd.command == 0x11
        assert loop_addr + 1 - loop_cmd.args[0] == head_addr

    def test_copy_rolls_back_atomically_on_jump_range_error(self):
        anchor = EventCommand.end_cmd()                              # 1B unique anchor
        pad = EventCommand.pause(1)                                  # 1B
        filler = [EventCommand.script_speed(1) for _ in range(126)]  # 252B (total body = 254B max)
        extra = EventCommand.script_speed(9)                         # 2B
        ret = EventCommand.return_cmd()

        right = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=255),
            anchor,
            pad,
            *filler,
            ret,
        ]})
        left = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=len(extra) + len(anchor) + len(pad) + 1),
            extra,
            anchor,
            pad,
            ret,
        ]})

        diff = compute_location_diff(left, right, 0)
        extra_line = next(l for l in diff.functions[0].lines if l.status == DiffStatus.LEFT_ONLY)
        snap = bytes(right.to_packet_bytes())

        with pytest.raises(JumpRangeError):
            copy_diff_lines(diff, [extra_line], left, right, left_to_right=True)
        assert bytes(right.to_packet_bytes()) == snap


class TestDiffWindowIntegration:
    def test_diff_window_copy_under_active_filter_and_scan_all(self, qtbot):
        pause = EventCommand.pause(1)
        speed = EventCommand.script_speed(5)
        ret = EventCommand.return_cmd()

        left_loc0 = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=len(pause) + len(speed) + 1),
            pause,
            speed,
            ret,
        ]})
        right_loc0 = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=len(pause) + 1),
            pause,
            ret,
        ]})
        same_loc1 = _build_script(1, {(0, 0): [ret]})

        left_backend = StubBackend({0: left_loc0, 1: same_loc1})
        right_backend = StubBackend({0: right_loc0, 1: same_loc1})

        win = DiffWindow(open_callback=lambda: None)
        qtbot.addWidget(win)
        win.load_left(left_backend, Path("left.smc"))
        win._right_backend = right_backend
        win._right_path = Path("right.smc")
        win._update_save_actions()
        win._refresh_location_list()

        # Filter to LEFT_ONLY so EQUAL anchor lines are hidden in the view model
        win._filter_combo.setCurrentText(DiffFilterMode.LEFT_ONLY)
        func_idx = win.diff_model.index(0, 0)
        assert win.diff_model.rowCount(func_idx) == 1
        line_idx = win.diff_model.index(0, 0, func_idx)
        win._tree.selectionModel().select(
            line_idx,
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )

        win._on_copy_left_to_right()
        assert right_backend.written_locations == [0]
        assert compute_location_identical(left_loc0, right_loc0) is True

        # Batch scan now sees both locations identical
        win._on_scan_all()
        assert "0 different, 2 identical" in win._status_bar.currentMessage()

    def test_diff_window_copy_error_reports_status_without_writing(self, qtbot):
        anchor = EventCommand.end_cmd()                              # 1B
        pad = EventCommand.pause(1)                                  # 1B
        filler = [EventCommand.script_speed(1) for _ in range(126)]  # 252B (total body = 254B max)
        extra = EventCommand.script_speed(9)                         # 2B
        ret = EventCommand.return_cmd()

        left = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=len(extra) + len(anchor) + len(pad) + 1),
            extra,
            anchor,
            pad,
            ret,
        ]})
        right = _build_script(1, {(0, 0): [
            EventCommand.if_has_item(item_id=1, jump_bytes=255),
            anchor,
            pad,
            *filler,
            ret,
        ]})

        left_backend = StubBackend({0: left})
        right_backend = StubBackend({0: right})

        win = DiffWindow(open_callback=lambda: None)
        qtbot.addWidget(win)
        win.load_left(left_backend, Path("left.smc"))
        win._right_backend = right_backend
        win._right_path = Path("right.smc")
        win._refresh_location_list()

        extra_line = next(l for l in win._full_diff.functions[0].lines if l.status == DiffStatus.LEFT_ONLY)
        snap = bytes(right.to_packet_bytes())
        win._do_copy([extra_line], _Direction.LEFT_TO_RIGHT)

        assert bytes(right.to_packet_bytes()) == snap
        assert right_backend.written_locations == []
        assert "Copy failed:" in win._status_bar.currentMessage()

    def test_diff_window_copy_write_failure_catches_freespace_and_discards(self, qtbot):
        """A FreeSpaceError or ValueError raised during write_script must be caught
        and discard the uncommitted mutations on target_script."""
        left = _build_script(1, {(0, 0): [EventCommand.script_speed(5), EventCommand.return_cmd()]})
        right = _build_script(1, {(0, 0): [EventCommand.script_speed(1), EventCommand.return_cmd()]})

        left_backend = StubBackend({0: left})
        right_backend = StubBackend({0: right}, write_error=FreeSpaceError("ROM full"))

        win = DiffWindow(open_callback=lambda: None)
        qtbot.addWidget(win)
        win.load_left(left_backend, Path("left.smc"))
        win._right_backend = right_backend
        win._right_path = Path("right.smc")
        win._refresh_location_list()

        mod_line = next(l for l in win._full_diff.functions[0].lines if l.status == DiffStatus.MODIFIED)
        win._do_copy([mod_line], _Direction.LEFT_TO_RIGHT)

        assert right_backend.discarded_locations == [0]
        assert "Copy failed: ROM full" in win._status_bar.currentMessage()


class TestAstDiffRegressionFixes:
    def test_modified_goto_in_batch_does_not_compile_mid_transaction(self):
        """A valid batch with LEFT_ONLY insert + MODIFIED Goto + trailing RIGHT_ONLY
        deletes (net <= 254B) must not fail with a premature mid-transaction JumpRangeError."""
        ret = EventCommand.return_cmd()
        left = EventScript()
        left.append_object([])
        lf0 = left.get_owned_function(0, 0)
        l_ret = left.make_statement(ret)
        l_cond = ConditionalNode(left.allocate_node_id(), EventCommand.if_has_item(1, 0), [
            left.make_statement(EventCommand.script_speed(9)),  # LEFT_ONLY (+2B)
            left.make_statement(EventCommand.end_cmd()),        # EQUAL anchor (1B)
            GotoNode(left.allocate_node_id(), NodeTarget(l_ret.node_id)),  # MODIFIED (was Pause 1B -> Goto 2B)
            *[left.make_statement(EventCommand.script_speed(i % 50 + 10)) for i in range(124)],  # 248B EQUAL
        ])
        left.insert_statements(lf0, 0, [l_cond, l_ret])

        right = EventScript()
        right.append_object([])
        rf0 = right.get_owned_function(0, 0)
        r_cond = ConditionalNode(right.allocate_node_id(), EventCommand.if_has_item(1, 0), [
            right.make_statement(EventCommand.end_cmd()),       # EQUAL anchor (1B)
            right.make_statement(EventCommand.pause(1)),        # 1B -> replaced by 2B Goto
            *[right.make_statement(EventCommand.script_speed(i % 50 + 10)) for i in range(124)],  # 248B EQUAL
            right.make_statement(EventCommand.script_speed(99)),  # RIGHT_ONLY (-2B)
            right.make_statement(EventCommand.script_speed(98)),  # RIGHT_ONLY (-2B)
        ])
        right.insert_statements(rf0, 0, [r_cond, right.make_statement(ret)])

        diff = compute_location_diff(left, right, 0)
        non_eq = [l for l in diff.functions[0].lines if l.status != DiffStatus.EQUAL]
        copy_diff_lines(diff, non_eq, left, right, left_to_right=True)
        assert compute_location_identical(left, right) is True

    def test_modified_goto_with_unaligned_target_preserves_raw_relative_without_warning(self):
        """A MODIFIED Goto whose source target is unaligned (LEFT_ONLY) must keep
        RawRelativeTarget rather than resolving its source offset against target_script's addresses."""
        import warnings

        ret = EventCommand.return_cmd()
        left = EventScript()
        left.append_object([])
        lf0 = left.get_owned_function(0, 0)
        l_only_target = left.make_statement(EventCommand.script_speed(77))  # LEFT_ONLY (not in right)
        l_goto = GotoNode(left.allocate_node_id(), NodeTarget(l_only_target.node_id))
        # Left:  [Goto(0x20, 2B -> 0x23), Pause(0x22, 1B), Speed77(0x23, 2B), Return(0x25)]
        left.insert_statements(lf0, 0, [l_goto, left.make_statement(EventCommand.pause(1)), l_only_target, left.make_statement(ret)])

        right = EventScript()
        right.append_object([])
        rf0 = right.get_owned_function(0, 0)
        # Right: [End(0x20, 1B), ChangeLocation(0x21..0x26, 5B), Pause(0x26, 1B), Return(0x27)]
        # Note: 0x23 falls strictly inside ChangeLocation in right, and l_only_target is LEFT_ONLY!
        r_cl = right.make_statement(EventCommand.change_location(1, 2, 3))
        right.insert_statements(rf0, 0, [right.make_statement(EventCommand.end_cmd()), r_cl, right.make_statement(EventCommand.pause(1)), right.make_statement(ret)])

        diff = compute_location_diff(left, right, 0)
        mod_line = next(l for l in diff.functions[0].lines if l.status == DiffStatus.MODIFIED)
        assert any(l.status == DiffStatus.LEFT_ONLY and l.left_node_id == l_only_target.node_id for l in diff.functions[0].lines)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            copy_diff_lines(diff, [mod_line], left, right, left_to_right=True)

        assert caught == []
        new_goto = right.get_owned_function(0, 0).body[0]
        assert isinstance(new_goto, GotoNode)
        assert isinstance(new_goto.target, RawRelativeTarget)

    def test_compute_location_identical_agrees_with_diff_on_empty_object(self):
        left = _build_script(1, {(0, 0): [EventCommand.return_cmd()]})
        right = _build_script(1, {(0, 0): [EventCommand.return_cmd()]})
        right.objects.append(
            ScriptObject(
                uid=right.allocate_object_id(),
                slots=[EmptySlot(EmptyPointerStrategy.STARTUP) for _ in range(16)],
            )
        )
        right.mark_dirty()
        assert compute_location_identical(left, right) == compute_location_diff(left, right, 0).is_identical
