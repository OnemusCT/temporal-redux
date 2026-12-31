"""Unit tests for jetsoftime.eventcommand table integrity and factory methods."""
from __future__ import annotations

import pytest

from editorui.commandgroups import EventCommandSubtype, EventCommandType
import editorui.commandmenus as cm
from editorui.menus.Unknown2CMenu import Unknown2CMenu
from jetsoftime.eventcommand import EventCommand, Operation, event_commands


def test_event_commands_table_integrity():
    """Every entry in event_commands must have matching opcode and num_args."""
    for opcode in range(0x100):
        cmd = event_commands[opcode]
        assert cmd.command == opcode, f"0x{opcode:02X} has command=0x{cmd.command:02X}"
        assert cmd.num_args == len(cmd.arg_lens), f"0x{opcode:02X} num_args mismatch"

    assert event_commands[0xB1].command_type == EventCommandType.END       # Break (0xB1)
    assert event_commands[0xB1].command_subtype == EventCommandSubtype.END
    assert event_commands[0xB2].command_type == EventCommandType.END       # End (0xB2)
    assert event_commands[0xB2].command_subtype == EventCommandSubtype.END
    assert event_commands[0xD7].command_subtype == EventCommandSubtype.GET_AMOUNT  # Get Item Quantity (0xD7)
    assert isinstance(cm.menu_mapping[EventCommandType.UNKNOWN][EventCommandSubtype.UNKNOWN], Unknown2CMenu)


def test_pc_ext_factories_set_num_args():
    """PC extended factories must set num_args = len(arg_lens) instead of
    leaving num_args == 0 from the SNES template."""
    cmd = EventCommand.pc_jumpif_ext(0x01, 0x02, 0x00, 0x05)
    assert cmd.num_args == 4
    assert len(cmd) == 5  # 1-byte opcode + 4 single-byte args

    copy_cmd = EventCommand.pc_copy_imm_to_ext(0x10, 0x02)
    assert copy_cmd.num_args == 2


def test_if_mem_op_value_rejects_out_of_range_address():
    # Valid script memory is 0x7F0000..0x7F03FF; 0x7F0500 is out of range.
    with pytest.raises(ValueError):
        EventCommand.if_mem_op_value(0x7F0500, Operation.EQUALS, 1, 1, 1)


def test_check_drawn_and_in_battle_factories_double_object_id():
    """Opcodes 0x27 (Check Drawn) and 0x28 (Check In Battle) store `2 * obj_id`
    as their first argument in bytecode."""
    assert EventCommand.check_drawn(obj_id=4, jump_bytes=3).args == [2 * 4, 3]
    assert EventCommand.check_in_battle(obj_id=6, jump_bytes=3).args == [2 * 6, 3]
