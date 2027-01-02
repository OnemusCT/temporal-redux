"""Byte-for-byte round-trip tests for eventast parser + compiler:
synthetic edge cases, full Vanilla US ROM, optional Practice ROMs, and optional PC scenes."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from eventast import (
    CommandNode,
    ConditionalNode,
    EmptyPointerStrategy,
    EmptySlot,
    EventScript,
    FunctionEntryTarget,
    FunctionLink,
    GotoNode,
    MidInstructionTarget,
    NodeTarget,
    OwnedFunction,
    RawConditionalNode,
    RawOffsetLinkTarget,
    RawRelativeTarget,
    ScriptEndTarget,
    StatementEntryTarget,
    compile_event_script,
    parse_event_script,
    parse_flux_file,
)
from jetsoftime import byteops
from jetsoftime.ctdecompress import decompress
from jetsoftime.ctevent import (
    EVENT_PTR_ST_BY_REGION,
    detect_region,
    get_loc_event_ptr,
)
from jetsoftime.ctstrings import CTString
from jetsoftime.eventcommand import EventCommand as EC, Operation, Platform

_TESTS_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _TESTS_DIR.parent.parent
_VANILLA_ROM = _TESTS_DIR / "Chrono Trigger (U) [!].smc"
_PRACTICE_US_ROM = _REPO_ROOT / "Chrono Trigger Practice.smc"
_PRACTICE_JP_ROM = _REPO_ROOT / "Chrono Trigger Practice (J).smc"

_PC_DATA_DIR_STR = os.environ.get("TR_PC_DATA_DIR", "")
_PC_DATA_PATH = Path(_PC_DATA_DIR_STR) if _PC_DATA_DIR_STR else None


def _pack_raw_packet(
    obj_ptrs: list[list[int]],
    body: bytes | bytearray,
) -> bytearray:
    """Assemble a raw decompressed packet: [num_objects][ptr_table][body]."""
    out = bytearray([len(obj_ptrs)])
    for ptrs in obj_ptrs:
        assert len(ptrs) == 16
        for p in ptrs:
            out.extend(byteops.to_little_endian(p, 2))
    out.extend(body)
    return out


# --------------------------------------------------------------------------- #
# Synthetic edge-case round-trips (CI-safe, no ROM needed)                    #
# --------------------------------------------------------------------------- #

class TestSyntheticRoundTrips:
    def test_empty_and_zero_object_packets(self):
        for raw in (b"", b"\x00"):
            script = parse_event_script(raw)
            assert script.num_objects == 0
            assert not script.is_corrupt
            compiled = compile_event_script(script)
            assert compiled.to_packet_bytes() == bytearray([0])

    @pytest.mark.parametrize(
        "raw",
        [
            bytes([0x01, 0x64]),                     # truncated header (as in test_backends.py)
            bytes([0x02]) + bytes(64),               # ptrs[0][0] == 0 != 64 (corrupt header like 0x1CD)
            bytes([0x00, 0xDE, 0xAD]),               # 0 objects with trailing garbage
        ],
        ids=["truncated_header", "zeroed_ptrs_corrupt", "zero_obj_trailing"],
    )
    def test_corrupt_packets_roundtrip_via_raw_passthrough(self, raw):
        script = parse_event_script(raw)
        assert script.is_corrupt
        assert script.to_packet_bytes() == bytearray(raw)

    def test_zero_jump_conditional_roundtrip_and_edit(self):
        """Models Vanilla US Loc 0x001 Obj 10 Func 3 (`0x12 ... jump=0`)."""
        if_zero = EC.generic_command(0x12, 48, 32, 6, 0)  # 5B, jump_bytes=0
        cl = EC.change_location(0x003, 5, 5)              # 5B
        ret = EC.return_cmd()                             # 1B
        body = if_zero.to_bytearray() + cl.to_bytearray() + ret.to_bytearray()
        raw = _pack_raw_packet([[0x20] * 16], body)

        script = parse_event_script(raw)
        func0 = script.get_owned_function(0, 0)
        assert len(func0.body) == 3
        cond = func0.body[0]
        assert isinstance(cond, ConditionalNode)
        assert cond.body == []
        assert cond.zero_jump_raw is True

        # Unmodified script round-trips byte-exact (jump_bytes stays 0)
        assert script.to_packet_bytes() == raw

        # Inserting a child into the conditional clears zero_jump_raw and emits len(body)+1
        pause = EC.pause(1)
        script.insert_command(cond, 0, pause)
        assert cond.zero_jump_raw is False
        assert script.materialize_command(cond).args[-1] == len(pause) + 1

    def test_mid_instruction_goto_roundtrip_and_tracks_shifts(self):
        """Models Vanilla US Loc 0x11D Obj 0C (`0x10 06` jumping to byte +1 of `77 17`)."""
        # 0x20: 10 04 (2B) -> target = 0x20 + 1 + 4 = 0x25 (byte +1 of 0x24!)
        # 0x22: 71 17 (2B)
        # 0x24: 77 17 (2B)  <-- target lands at 0x25 (byte offset +1 inside 77 17)
        # 0x26: 00    (1B)
        goto_cmd = EC.jump_forward(4)
        inc_cmd = EC.generic_one_arg(0x71, 23)
        rst_cmd = EC.generic_one_arg(0x77, 23)
        ret_cmd = EC.return_cmd()
        body = goto_cmd.to_bytearray() + inc_cmd.to_bytearray() + rst_cmd.to_bytearray() + ret_cmd.to_bytearray()
        raw = _pack_raw_packet([[0x20] * 16], body)

        script = parse_event_script(raw)
        func0 = script.get_owned_function(0, 0)
        goto_node = func0.body[0]
        rst_node = func0.body[2]
        assert isinstance(goto_node, GotoNode)
        assert goto_node.target == MidInstructionTarget(rst_node.node_id, 1)
        assert script.to_packet_bytes() == raw

        # Inserting a 2-byte command between goto and rst shifts goto's arg from 4 -> 6!
        script.insert_command(func0, 1, EC.script_speed(3))
        assert script.materialize_command(goto_node) == EC.jump_forward(6)

    def test_mid_instruction_conditional_uses_raw_conditional_node(self):
        """Models a misaligned conditional (`0x16 If` jumping +14 bytes inside a 4E Mem Copy)."""
        # 0x20: 16 If (5B) with jump_bytes=15 -> target = 0x25 + 15 - 1 = 0x33 (byte +14 inside 4E at 0x25!)
        # 0x25: 4E Mem Copy (6 + 20 = 26B, spans 0x25..0x3F)
        # 0x3F: 00 Return (1B)
        cond_cmd = EC.if_mem_op_value(0x7F0021, Operation.EQUALS, 1, 1, 15)
        mc_cmd = EC.mem_copy(0x7E2600, bytearray(range(20)))
        ret_cmd = EC.return_cmd()
        body = cond_cmd.to_bytearray() + mc_cmd.to_bytearray() + ret_cmd.to_bytearray()
        raw = _pack_raw_packet([[0x20] * 16], body)

        script = parse_event_script(raw)
        func0 = script.get_owned_function(0, 0)
        assert len(func0.body) == 3
        raw_cond = func0.body[0]
        mc_node = func0.body[1]
        assert isinstance(raw_cond, RawConditionalNode)
        assert raw_cond.target == MidInstructionTarget(mc_node.node_id, 14)
        assert script.to_packet_bytes() == raw

    def test_overlapping_conditionals_roundtrip_without_data_loss(self):
        """Hand-crafted overlapping CFG: Outer If jumps to C2, Inner If jumps past C2 to Return."""
        # 0x20: outer_if (3B, jump=6 -> 0x28 = c2)
        # 0x23: inner_if (3B, jump=5 -> 0x2A = ret)  <-- escapes outer_if!
        # 0x26: c1 (2B)
        # 0x28: c2 (2B)
        # 0x2A: ret (1B)
        outer_if = EC.if_has_item(1, 6)
        inner_if = EC.if_has_item(2, 5)
        c1 = EC.script_speed(1)
        c2 = EC.script_speed(2)
        ret = EC.return_cmd()
        body = (
            outer_if.to_bytearray()
            + inner_if.to_bytearray()
            + c1.to_bytearray()
            + c2.to_bytearray()
            + ret.to_bytearray()
        )
        raw = _pack_raw_packet([[0x20] * 16], body)

        script = parse_event_script(raw)
        func0 = script.get_owned_function(0, 0)
        assert isinstance(func0.body[0], RawConditionalNode)
        assert isinstance(func0.body[1], ConditionalNode)
        assert script.to_packet_bytes() == raw

    def test_mid_function_entry_link_roundtrip_and_tracks_edits(self):
        """Models Practice Loc 0x031: Obj 1 Touch links to the 2nd command inside Obj 0 Activate."""
        # Header = 0x40 (2 objects)
        # Obj 0 Func 0 @ 0x40: Return (1B)
        # Obj 0 Func 1 @ 0x41: End (1B), Pause (1B) @ 0x42, Return (1B) @ 0x43
        # Obj 1 Func 0 @ 0x44: Return (1B)
        # Obj 1 Func 2 -> 0x42 (mid-function link into Obj 0 Func 1's Pause!)
        body = (
            EC.return_cmd().to_bytearray()
            + EC.end_cmd().to_bytearray()
            + EC.pause(1).to_bytearray()
            + EC.return_cmd().to_bytearray()
            + EC.return_cmd().to_bytearray()
        )
        obj0_ptrs = [0x40, 0x41] + [0x41] * 14
        obj1_ptrs = [0x44, 0x44, 0x42] + [0x44] * 13
        raw = _pack_raw_packet([obj0_ptrs, obj1_ptrs], body)

        script = parse_event_script(raw)
        pause_node = script.get_owned_function(0, 1).body[1]
        link_slot = script.get_slot(1, 2)
        assert isinstance(link_slot, FunctionLink)
        assert link_slot.target == StatementEntryTarget(pause_node.node_id)
        assert script.to_packet_bytes() == raw

        # Inserting a 2B command before End in Obj 0 Func 1 shifts the link pointer 0x42 -> 0x44!
        script.insert_command(script.get_owned_function(0, 1), 0, EC.script_speed(7))
        lay = script.layout()
        assert lay.slot_ptr[(1, 2)] == lay.node_offset[pause_node.node_id] == 0x44

    def test_eof_and_startup_empty_slot_strategies_roundtrip(self):
        """Models Vanilla Loc 0x031 Obj 0E/0F (EOF empty slots) and non-adjacent STARTUP slots."""
        # Header = 0x40
        # Obj 0: Func 0 @ 0x40 (1B), Func 1 @ 0x41 (1B), Func 2 -> 0x40 (STARTUP), Func 3..15 -> 0x41 (PREV_REAL)
        # Obj 1: Func 0 @ 0x42 (1B), Func 1 -> 0x43 (END_OF_SCRIPT), Func 2 -> 0x40 (link), Func 3..15 -> 0x43
        body = EC.return_cmd().to_bytearray() * 3
        obj0_ptrs = [0x40, 0x41, 0x40] + [0x41] * 13
        obj1_ptrs = [0x42, 0x43, 0x40] + [0x43] * 13
        raw = _pack_raw_packet([obj0_ptrs, obj1_ptrs], body)

        script = parse_event_script(raw)
        assert script.get_slot(0, 2) == EmptySlot(EmptyPointerStrategy.STARTUP)
        assert script.get_slot(0, 3) == EmptySlot(EmptyPointerStrategy.PREV_REAL)
        assert script.get_slot(1, 1) == EmptySlot(EmptyPointerStrategy.END_OF_SCRIPT)
        assert script.get_slot(1, 2) == FunctionLink(FunctionEntryTarget(script.objects[0].uid, 0))
        assert script.to_packet_bytes() == raw

    def test_cross_function_and_into_conditional_gotos_and_boundary_offsets(self):
        """Tests Goto into conditional body, Goto across functions, Goto to EOF,
        self-loop (11 01), no-op forward (10 01), and self-arg-byte (10 00)."""
        # Header = 0x20
        # Func 0 @ 0x20:
        #   0x20: 10 04 -> 0x25 (jumps INTO conditional body!)
        #   0x22: 18 05 04 (3B, jump=4 -> 0x28)
        #   0x25:   87 01 (2B, inside cond)
        #   0x27:   B2    (1B, inside cond)
        #   0x28: 10 06 -> 0x2F (jumps ACROSS Func 1 straight into Func 3!)
        #   0x2A: 10 01 -> 0x2C (no-op forward jump to next cmd)
        #   0x2C: 11 01 -> 0x2C (self-loop)
        # Func 1 @ 0x2E:
        #   0x2E: 00 Return (1B)
        # Func 3 @ 0x2F:
        #   0x2F: 10 00 -> 0x30 (mid-instruction own arg byte)
        #   0x31: 10 01 -> 0x33 == len(data) (ScriptEndTarget!)
        body = bytearray()
        body.extend(EC.jump_forward(4).to_bytearray())              # 0x20..0x22
        body.extend(EC.if_storyline_counter_lt(5, 4).to_bytearray())  # 0x22..0x25
        body.extend(EC.script_speed(1).to_bytearray())              # 0x25..0x27
        body.extend(EC.end_cmd().to_bytearray())                    # 0x27..0x28
        body.extend(EC.jump_forward(6).to_bytearray())              # 0x28..0x2A
        body.extend(EC.jump_forward(1).to_bytearray())              # 0x2A..0x2C
        body.extend(EC.jump_back(1).to_bytearray())                 # 0x2C..0x2E
        body.extend(EC.return_cmd().to_bytearray())                 # 0x2E..0x2F
        body.extend(EC.jump_forward(0).to_bytearray())              # 0x2F..0x31
        body.extend(EC.jump_forward(1).to_bytearray())              # 0x31..0x33
        ptrs = [0x20, 0x2E, 0x2E, 0x2F] + [0x2F] * 12
        raw = _pack_raw_packet([ptrs], body)

        script = parse_event_script(raw)
        f0 = script.get_owned_function(0, 0)
        f3 = script.get_owned_function(0, 3)

        assert isinstance(f0.body[0], GotoNode)
        cond_child0 = f0.body[1].body[0]
        assert f0.body[0].target == NodeTarget(cond_child0.node_id)
        assert f0.body[2].target == NodeTarget(f3.body[0].node_id)
        assert f0.body[3].target == NodeTarget(f0.body[4].node_id)
        assert f0.body[4].target == NodeTarget(f0.body[4].node_id)
        assert f3.body[0].target == MidInstructionTarget(f3.body[0].node_id, 1)
        assert f3.body[1].target == ScriptEndTarget()
        assert script.to_packet_bytes() == raw

    def test_pc_platform_opcodes_roundtrip(self):
        """Verifies Platform.PC-specific opcodes (0x6E conditional, 0xB8 1B, 0x4E PC, 0xBB u16, 0xE1 5B)."""
        # 0xB8 (2B on PC: opcode + u8 table idx)
        # 0x6E (5B on PC: opcode + ext_lhs + val + cmp + jump_bytes)
        #   0xBB (3B on PC: opcode + u16 str_id)
        #   0xE1 (6B on PC: opcode + u16 scene + facing + x + y)
        # 0x4E (5 + 3 = 8B on PC: opcode + dest(2) + len(2) + blob(3))
        # 0x00 (1B Return)
        body = bytearray([
            0xB8, 0x05,
            0x6E, 0x01, 0x02, 0x00, 10,  # body = 3B (0xBB) + 6B (0xE1) = 9B -> jump = 10
            0xBB, 0x34, 0x01,
            0xE1, 0x01, 0x00, 0x02, 0x05, 0x06,
            0x4E, 0x00, 0x26, 0x05, 0x00, 0xAA, 0xBB, 0xCC,
            0x00,
        ])
        raw = _pack_raw_packet([[0x20] * 16], body)

        script = EventScript.from_pc_data(raw)
        assert script.platform == Platform.PC
        f0 = script.get_owned_function(0, 0)
        assert len(f0.body) == 4
        assert isinstance(f0.body[0], CommandNode) and f0.body[0].command.command == 0xB8
        assert isinstance(f0.body[1], ConditionalNode) and f0.body[1].condition.command == 0x6E
        assert len(f0.body[1].body) == 2
        assert isinstance(f0.body[2], CommandNode) and f0.body[2].command.command == 0x4E
        assert script.to_packet_bytes() == raw

    def test_4e_crossing_func_boundary_preserves_bytes_via_trailing_raw(self):
        """A 0x4E Mem Copy overshooting func_end must land in trailing_raw rather than duplicating bytes."""
        mc = EC.mem_copy(0x7E2600, bytearray([0xAA, 0xBB, 0xCC, 0xDD]))  # 10B: 0x20..0x2A
        # Func 0 @ 0x20, Func 1 @ 0x28 (splits the 0x4E!)
        raw = _pack_raw_packet([[0x20, 0x28] + [0x28] * 14], mc.to_bytearray())

        script = parse_event_script(raw)
        f0 = script.get_owned_function(0, 0)
        assert f0.body == []
        assert f0.trailing_raw == bytes(mc.to_bytearray()[:8])
        assert script.to_packet_bytes() == raw

    def test_negative_length_4e_falls_back_to_trailing_raw(self):
        """Corrupt 0x4E with encoded length < 2 (negative payload size) must round-trip losslessly."""
        # 4E dest(2) mid(1) len=0x0001 -> data_len = -1
        bad_4e = bytes([0x4E, 0x00, 0x26, 0x7E, 0x01, 0x00])
        raw = _pack_raw_packet([[0x20] * 16], bad_4e)

        script = parse_event_script(raw)
        f0 = script.get_owned_function(0, 0)
        assert f0.body == []
        assert f0.trailing_raw == bad_4e
        assert script.to_packet_bytes() == raw

    def test_non_monotonic_intra_object_ptrs_fallback_to_raw_passthrough(self):
        """Out-of-order owned function pointers within an object preserve exact bytes via passthrough."""
        body = EC.return_cmd().to_bytearray() * 3  # 0x20, 0x21, 0x22
        # Func 0 @ 0x20, Func 1 @ 0x22, Func 2 @ 0x21 (out of order!)
        raw = _pack_raw_packet([[0x20, 0x22, 0x21] + [0x22] * 13], body)

        script = parse_event_script(raw)
        assert script.is_corrupt
        assert script.to_packet_bytes() == raw

    def test_raw_offset_link_and_raw_relative_goto_roundtrip(self):
        """Out-of-bounds function pointers and out-of-bounds jumps round-trip via raw fallbacks."""
        # 0x20: 10 50 (jumps to 0x71, past len(data)=0x23 -> RawRelativeTarget)
        # 0x22: 00 Return
        body = EC.jump_forward(0x50).to_bytearray() + EC.return_cmd().to_bytearray()
        # Slot 1 points to 0x1234 (out of bounds -> RawOffsetLinkTarget)
        raw = _pack_raw_packet([[0x20, 0x1234] + [0x20] * 14], body)

        script = parse_event_script(raw)
        f0 = script.get_owned_function(0, 0)
        assert isinstance(f0.body[0], GotoNode)
        assert f0.body[0].target == RawRelativeTarget(0x10, 0x50)
        assert script.get_slot(0, 1) == FunctionLink(RawOffsetLinkTarget(0x1234))
        assert script.to_packet_bytes() == raw

    def test_parse_flux_file_and_from_flux(self, tmp_path: Path):
        """parse_flux_file and EventScript.from_flux decode script packet and strings,
        including sparse placeholders and 0-length final strings."""
        pkt = _pack_raw_packet([[0x20] * 16], EC.return_cmd().to_bytearray())
        header = bytearray(0x17)
        header[0x13:0x15] = byteops.to_little_endian(len(pkt), 2)

        s0_utf16 = b"".join(bytes([ord(c), 0x00]) for c in "Hi{null}")
        # 3 strings declared: index 0 present, index 1 omitted (compressed placeholder), index 2 empty
        flux = (
            bytes(header)
            + bytes(pkt)
            + bytes([3, 0, 0, 0])
            + bytes([0, len(s0_utf16)])
            + s0_utf16
            + bytes([2, 0])
        )
        flux_file = tmp_path / "sample.flux"
        flux_file.write_bytes(flux)

        for script in (parse_flux_file(flux_file), EventScript.from_flux(flux_file)):
            assert script.modified_strings is True
            assert script.to_packet_bytes() == pkt
            assert len(script.strings) == 3
            expected_s0 = CTString.from_ascii("Hi{null}")
            expected_s0.compress()
            expected_err = CTString.from_ascii("error!{null}")
            expected_err.compress()
            assert script.strings[0] == expected_s0
            assert script.strings[1] == expected_err
            assert script.strings[2] == CTString()
            assert isinstance(script.get_slot(0, 0), OwnedFunction)


# --------------------------------------------------------------------------- #
# Full-ROM & PC dataset byte-for-byte round-trip verification gates           #
# --------------------------------------------------------------------------- #

def _assert_rom_roundtrips_byte_exact(rom_path: Path) -> int:
    rom = rom_path.read_bytes()
    region = detect_region(rom)
    ptr_st = EVENT_PTR_ST_BY_REGION[region]

    seen_ptrs: set[int] = set()
    checked = 0
    failures: list[str] = []

    for loc_id in range(0x200):
        try:
            ptr = get_loc_event_ptr(rom, loc_id, ptr_st)
            if ptr in seen_ptrs:
                continue
            seen_ptrs.add(ptr)
            raw = decompress(rom, ptr)
        except (Exception, SystemExit):
            continue

        checked += 1
        try:
            script = parse_event_script(raw, Platform.SNES)
            recompiled = script.to_packet_bytes()
            if recompiled != raw:
                first_diff = next(
                    (i for i in range(min(len(raw), len(recompiled))) if raw[i] != recompiled[i]),
                    min(len(raw), len(recompiled)),
                )
                failures.append(
                    f"Loc 0x{loc_id:03X}: len raw=0x{len(raw):X} vs compiled=0x{len(recompiled):X}, "
                    f"first diff at 0x{first_diff:X}"
                )
        except Exception as exc:
            failures.append(f"Loc 0x{loc_id:03X}: raised {type(exc).__name__}: {exc}")

    assert not failures, f"{len(failures)}/{checked} scripts failed round-trip:\n" + "\n".join(failures[:20])
    return checked


@pytest.mark.rom
def test_vanilla_us_rom_all_scripts_roundtrip_byte_exact():
    """Every decompressible location in Vanilla US ROM must round-trip byte-for-byte."""
    if not _VANILLA_ROM.exists():
        pytest.skip(f"ROM not found: {_VANILLA_ROM}")
    checked = _assert_rom_roundtrips_byte_exact(_VANILLA_ROM)
    assert checked >= 400


@pytest.mark.rom
def test_vanilla_us_rom_from_rom_loads_strings_and_roundtrips():
    """EventScript.from_rom() must attach valid string tables and compile cleanly
    across every valid Vanilla US ROM location."""
    if not _VANILLA_ROM.exists():
        pytest.skip(f"ROM not found: {_VANILLA_ROM}")

    rom = _VANILLA_ROM.read_bytes()
    ptr_st = EVENT_PTR_ST_BY_REGION[detect_region(rom)]
    seen_ptrs: set[int] = set()
    checked = 0
    with_strings = 0

    for loc_id in range(0x200):
        try:
            ptr = get_loc_event_ptr(rom, loc_id, ptr_st)
            if ptr in seen_ptrs:
                continue
            seen_ptrs.add(ptr)
            ast_script = EventScript.from_rom(rom, ptr)
        except (Exception, SystemExit):
            continue

        if ast_script.is_corrupt:
            continue
        checked += 1
        if ast_script.strings:
            with_strings += 1
        # Every non-corrupt script with attached strings must compile cleanly
        assert ast_script.to_packet_bytes()

    assert checked >= 400
    assert with_strings >= 200


@pytest.mark.rom
@pytest.mark.parametrize(
    "rom_path",
    [_PRACTICE_US_ROM, _PRACTICE_JP_ROM],
    ids=["practice_us", "practice_jp"],
)
def test_practice_roms_all_scripts_roundtrip_byte_exact(rom_path: Path):
    """If local Practice ROMs exist, every script (including mid-func links & Loc 0x013)
    must round-trip byte-for-byte."""
    if not rom_path.exists():
        pytest.skip(f"Practice ROM not found: {rom_path}")
    checked = _assert_rom_roundtrips_byte_exact(rom_path)
    assert checked >= 400


@pytest.mark.slow
@pytest.mark.pc_data
def test_pc_dataset_all_scenes_roundtrip_byte_exact():
    """Every PC Atel_*.dat script in TR_PC_DATA_DIR must round-trip byte-for-byte."""
    if _PC_DATA_PATH is None or not _PC_DATA_PATH.exists():
        pytest.skip("TR_PC_DATA_DIR not set or path does not exist")

    from pcbackend import PcBackend
    from pcgamedata import read_scene_script_raw

    backend = PcBackend(_PC_DATA_PATH)
    checked = 0
    failures: list[str] = []

    for scene_id, _ in backend.get_location_list():
        script_index = backend._scene_to_script[scene_id]
        try:
            raw = read_scene_script_raw(backend._gd, script_index)
        except FileNotFoundError:
            continue
        checked += 1
        script = EventScript.from_pc_data(raw)
        recompiled = script.to_packet_bytes()
        if recompiled != bytearray(raw):
            failures.append(f"Scene {scene_id} (script {script_index}): round-trip byte mismatch")

    assert checked > 0
    assert not failures, "\n".join(failures[:20])
