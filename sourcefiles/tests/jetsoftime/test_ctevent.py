"""Unit tests for jetsoftime.ctevent.Event: region detection, script_digest,
jump shifting & overflow atomicity, object/function mutations, links, and
string-index updates."""
from __future__ import annotations

import pytest

from jetsoftime.ctevent import Region, detect_region, script_digest
from jetsoftime.ctstrings import CTString
from jetsoftime.eventcommand import EventCommand, Platform
from tests.helpers import SNES_REGION_CODE_OFFSET, build_event

_BETA_PROBE_OFFSET = 0xFF05

# 1-byte filler command: 0xB9 = Pause 1/4s (0 arguments).
_PAUSE_QUARTER = EventCommand.generic_zero_arg(0xB9)


def _rom_with_header(destination_code: int, beta_probe: int = 0x00) -> bytearray:
    """Minimal 64KB buffer populated with the two SNES header bytes read by detect_region()."""
    rom = bytearray(0x10000)
    rom[SNES_REGION_CODE_OFFSET] = destination_code
    rom[_BETA_PROBE_OFFSET] = beta_probe
    return rom


class TestRegionDetection:
    @pytest.mark.parametrize(
        "destination_code,beta_probe,expected",
        [
            (0x00, 0x00, Region.JAPAN),
            (0x01, 0x00, Region.USA),
            (0x00, 0xC7, Region.BETA),
            # Near-miss probe byte (0xC0 in real JP Practice ROM) must stay JAPAN
            (0x00, 0xC0, Region.JAPAN),
            # Any unrecognized SNES destination code falls back to USA
            (0x09, 0x00, Region.USA),
        ],
        ids=["japan", "usa", "beta_probe", "japan_near_miss_probe", "unknown_fallback_usa"],
    )
    def test_detect_region(self, destination_code, beta_probe, expected):
        assert detect_region(_rom_with_header(destination_code, beta_probe)) == expected


class TestScriptDigest:
    def test_script_digest_changes_when_string_is_modified(self):
        """Modifying a textbox string without changing bytecode must change
        script_digest so unsaved-changes detection notices string-only edits."""
        s0 = CTString.from_ascii("Hello{null}")
        s0.compress()
        ev = build_event([EventCommand.return_cmd()], strings=[s0])
        before = script_digest(ev)

        s1 = CTString.from_ascii("Goodbye{null}")
        s1.compress()
        ev.strings[0] = s1
        ev.modified_strings = True
        after = script_digest(ev)

        assert before != after


class TestJumpShifting:
    def test_jump_overflow_raises_without_corrupting_script(self):
        """An insertion that pushes a later 1-byte jump past 255 must raise
        ValueError without leaving earlier jumps in script.data mutated."""
        # Layout:
        #   outer_goto (2B, jump=250): +3 -> 253 (fits in 1 byte)
        #   inner_if   (3B, jump=254): +3 -> 257 (overflows 255!)
        #   body       (253 bytes of 1-byte Pause 1/4 commands)
        #   ret        (1B)
        outer_goto = EventCommand.jump_forward(250)
        inner_if = EventCommand.if_has_item(item_id=2, jump_bytes=254)
        body = [_PAUSE_QUARTER] * 253
        ret = EventCommand.return_cmd()
        event = build_event([outer_goto, inner_if, *body, ret])
        snapshot = bytes(event.data)

        body_start = event.get_function_start(0, 0) + len(outer_goto) + len(inner_if)
        three_pauses = _PAUSE_QUARTER.to_bytearray() * 3
        with pytest.raises(ValueError):
            event.insert_commands(three_pauses, body_start)

        assert bytes(event.data) == snapshot

    def test_shift_jumps_snes_0x6e_does_not_crash(self):
        """On SNES, opcode 0x6E takes 0 args (unlike PC); inserting/deleting
        around it must not raise while scanning jump offsets."""
        snes_0x6e = EventCommand.generic_zero_arg(0x6E)
        ret = EventCommand.return_cmd()
        event = build_event([snes_0x6e, _PAUSE_QUARTER, ret])
        assert event.platform == Platform.SNES

        start = event.get_function_start(0, 0)
        event.insert_commands(_PAUSE_QUARTER.to_bytearray(), start + len(snes_0x6e))

        expected = b"".join(
            cmd.to_bytearray() for cmd in (snes_0x6e, _PAUSE_QUARTER, _PAUSE_QUARTER, ret)
        )
        assert bytes(event.data[start:start + len(expected)]) == expected

    def test_shift_jumps_backward_jump_delete_loop_start(self):
        """Deleting the first command of a backward-jump loop must shrink the
        backward jump so it targets the new loop start.

        CT backward jump formula: target = (jump_addr + 1) - jump_arg.
        Before delete (2B each): [c1@start, c2@start+2, loop@start+4, ret@start+6]
          -> loop targets (start + 4 + 1) - 5 == start (c1).
        After deleting c1:       [c2@start, loop@start+2, ret@start+4]
          -> loop must shrink to 3 so (start + 2 + 1) - 3 == start (c2).
        """
        c1 = EventCommand.script_speed(1)
        c2 = EventCommand.script_speed(2)
        loop = EventCommand.jump_back(5)
        ret = EventCommand.return_cmd()
        event = build_event([c1, c2, loop, ret])

        start = event.get_function_start(0, 0)
        event.delete_commands(start, 1)  # delete c1

        assert event.get_function(0, 0).commands == [
            c2,
            EventCommand.jump_back(3),
            ret,
        ]

    def test_shift_jumps_backward_jump_delete_self_small_offset(self):
        """Deleting a backward jump together with its preceding target command
        must not mutate the deleted jump's own offset below 0 and raise ValueError.

        Before delete: [p1@start (1B), p2@start+1 (1B), loop@start+2 (2B, targets p2), ret (1B)].
        Deleting 2 commands at p2 removes both p2 and loop (3 bytes > jump_arg 2).
        """
        p1 = EventCommand.pause(1)
        p2 = EventCommand.pause(1)
        loop = EventCommand.jump_back(2)  # (start + 2 + 1) - 2 == start + 1 (p2)
        ret = EventCommand.return_cmd()
        event = build_event([p1, p2, loop, ret])

        p2_addr = event.get_function_start(0, 0) + len(p1)
        event.delete_commands(p2_addr, 2)  # removes p2 and loop

        assert event.get_function(0, 0).commands == [p1, ret]

    def test_shift_jumps_multi_command_delete_straddling_conditional(self):
        """delete_commands(pos, 2) straddling the end of a conditional must shrink
        the conditional's jump by the bytes deleted inside it (leaving jump=1 for
        an empty conditional body)."""
        c_in = EventCommand.script_speed(1)   # 2B inside If
        c_out = EventCommand.script_speed(2)  # 2B outside If
        # CT conditional jump_bytes = body_len + 1 (2 + 1 = 3)
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=len(c_in) + 1)
        ret = EventCommand.return_cmd()
        event = build_event([if_cmd, c_in, c_out, ret])

        c_in_addr = event.get_function_start(0, 0) + len(if_cmd)
        event.delete_commands(c_in_addr, 2)  # deletes c_in (inside) + c_out (outside)

        assert event.get_function(0, 0).commands == [
            EventCommand.if_has_item(item_id=1, jump_bytes=1),  # empty block: 0 + 1
            ret,
        ]


class TestObjectsFunctionsAndLinks:
    def test_delete_object_with_cross_object_link_on_slot_15_and_in_other_object(self):
        """delete_object must not break when slot 15 (0xF) is linked or when an
        earlier object has a cross-object link pointing to a later object."""
        c0 = EventCommand.script_speed(0)
        c1 = EventCommand.script_speed(1)
        c2 = EventCommand.script_speed(2)
        ret = EventCommand.return_cmd()
        event = build_event([
            {0: [c0, ret]},
            {0: [c1, ret]},
            {0: [c2, ret]},
        ])
        event.set_function_link(1, 15, 0, 0)
        event.set_function_link(0, 1, 2, 0)

        event.delete_object(1)
        assert event.num_objects == 2
        # Obj 0 Activate must still follow old Obj 2 (now Obj 1) Startup
        assert event.get_function_start(0, 1) == event.get_function_start(1, 0)
        assert event.get_function(1, 0).commands == [c2, ret]

    def test_delete_object_fixes_dangling_cross_links_and_shifts_all_obj_ref_opcodes(self):
        """Deleting an object must reset cross-object links targeting the deleted
        object and decrement object IDs in all object-referencing opcodes.

        Note: CT encodes object-ID arguments in bytecode as `2 * obj_id`
        (so Obj 2 is encoded as 4, shifting to Obj 1 encoded as 2).
        """
        ret = EventCommand.return_cmd()
        c_refs = [
            EventCommand.remove_object(2),                    # 0x0A Remove Object (arg = 2*2 = 4)
            EventCommand.generic_one_arg(0x0B, 2 * 2),        # 0x0B Disable Processing
            EventCommand.set_object_drawing_status(2, True),  # 0x7C Turn Drawing On
            EventCommand.generic_one_arg(0xA8, 2 * 2),        # 0xA8 NPC Facing
            ret,
        ]
        ev = build_event([
            {0: c_refs},
            {0: [EventCommand.script_speed(1), ret]},
            {0: [EventCommand.script_speed(2), ret]},
        ])
        # Link Obj 0 Activate -> Obj 1 Startup (about to be deleted)
        ev.set_function_link(0, 1, 1, 0)

        ev.delete_object(1)
        assert ev.num_objects == 2
        # Dangling link reset to Obj 0 Startup
        assert ev.get_function_start(0, 1) == ev.get_function_start(0, 0)
        # All references to old Obj 2 now target Obj 1 (encoded as 2*1 = 2)
        assert ev.get_function(0, 0).commands == [
            EventCommand.remove_object(1),
            EventCommand.generic_one_arg(0x0B, 2 * 1),
            EventCommand.set_object_drawing_status(1, True),
            EventCommand.generic_one_arg(0xA8, 2 * 1),
            ret,
        ]

    def test_remove_function_marks_slot_empty_and_preserves_next_function(self):
        """Removing Function 00 (slot 3) when Function 01 (slot 4) exists must
        make slot 3 empty and leave slot 4 real with its own bytecode."""
        c_start = EventCommand.script_speed(0)
        c_f00 = EventCommand.script_speed(1)
        c_f01 = EventCommand.script_speed(2)
        ret = EventCommand.return_cmd()
        event = build_event([{0: [c_start, ret], 3: [c_f00, ret], 4: [c_f01, ret]}])

        event.remove_function(0, 3)

        assert event._function_is_empty(0, 3)
        assert not event._function_is_linked(0, 3)
        assert event._function_is_real(0, 4)
        assert event.get_function(0, 4).commands == [c_f01, ret]

    def test_remove_last_function_of_last_object_leaves_slot_reusable(self):
        """Removing the last arbitrary function of the last object must mark it
        empty (not out-of-bounds linked) so append_function can reuse slot 3."""
        ret = EventCommand.return_cmd()
        event = build_event([{0: [EventCommand.pause(1), ret], 3: [EventCommand.script_speed(1), ret]}])

        event.remove_function(0, 3)
        assert event._function_is_empty(0, 3)
        assert not event._function_is_linked(0, 3)
        assert event.append_function(0) == 3

    def test_cross_object_link_does_not_corrupt_preceding_function_end(self):
        """Linking Obj 1 Activate to Obj 0 Startup (backward) or Obj 0 Activate to
        Obj 2 Startup (forward) must not corrupt the preceding Startup function."""
        c0 = EventCommand.script_speed(0)
        c1 = EventCommand.script_speed(1)
        c2 = EventCommand.script_speed(2)
        ret = EventCommand.return_cmd()
        event = build_event([{0: [c0, ret]}, {0: [c1, ret]}, {0: [c2, ret]}])

        event.set_function_link(1, 1, 0, 0)
        assert event.get_function(1, 0).commands == [c1, ret]

        event.set_function_link(0, 1, 2, 0)
        assert event.get_function(0, 0).commands == [c0, ret]

    def test_set_string_index_updates_all_b8_across_objects(self):
        """set_string_index must update String Index (0xB8) commands in any object
        without inserting a duplicate into Object 0 Startup."""
        b8 = EventCommand.set_string_index(0xD80000)
        ret = EventCommand.return_cmd()
        ev = build_event([{0: [ret]}, {0: [b8, ret]}])

        ev.set_string_index(0xDE1234)
        assert ev.get_function(1, 0).commands == [EventCommand.set_string_index(0xDE1234), ret]
        assert ev.get_function(0, 0).commands == [ret]
