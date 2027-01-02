from pathlib import Path

from practice.dumpapply import apply_location_dump
from practice.dumpimport import LocationDump, MemoryDumpChunk
from practice.memorylocationdefs import MEMORY_FIELD_DEFS
from practice.scanner import PRACTICE_FLAG_ADDRESS
from tests.helpers import build_mem_copy_script, make_save_state


def _make_dump(chunks: list[MemoryDumpChunk], header: str = "001 Test Room") -> LocationDump:
    return LocationDump(location_id=0x001, variant=None, header=header, source_path=Path("001.txt"), chunks=chunks)


def test_writes_bytes_the_dump_and_mem_copy_both_cover():
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(mc_node, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2603, bytes([0xE8, 0x03]))])

    result = apply_location_dump(script, save_state, dump)

    assert result.changed
    assert result.mem_copy_byte_count == 2
    assert result.matched_byte_count == 2
    assert result.changed_byte_count == 2
    assert bytes(mc_node.command.args[3]) == bytes([0xE8, 0x03])


def test_does_not_write_when_dump_byte_matches_current_value():
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(mc_node, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2603, bytes([0x64, 0x00]))])

    result = apply_location_dump(script, save_state, dump)

    assert not result.changed
    assert result.matched_byte_count == 2
    assert result.changed_byte_count == 0


def test_dump_bytes_outside_any_mem_copy_range_are_not_written_or_matched():
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(mc_node, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2400, bytes(range(20)))])

    result = apply_location_dump(script, save_state, dump)

    assert not result.changed
    assert result.matched_byte_count == 0
    assert result.dump_byte_count == 20
    assert bytes(mc_node.command.args[3]) == bytes([0x64, 0x00])


def test_mem_copy_bytes_missing_from_dump_are_left_alone():
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(mc_node, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2603, bytes([0xE8]))])

    result = apply_location_dump(script, save_state, dump)

    assert result.mem_copy_byte_count == 2
    assert result.matched_byte_count == 1
    assert result.changed_byte_count == 1
    assert bytes(mc_node.command.args[3]) == bytes([0xE8, 0x00])


def test_guard_flag_address_is_never_written_even_if_in_range():
    guard_offset = PRACTICE_FLAG_ADDRESS - 1
    script, mc_node = build_mem_copy_script(guard_offset, [0xAA, 0xBB, 0xCC])
    save_state = make_save_state(mc_node, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(guard_offset, bytes([0x01, 0x02, 0x03]))])

    result = apply_location_dump(script, save_state, dump)

    assert result.guard_flag_in_range
    assert bytes(mc_node.command.args[3]) == bytes([0x01, 0xBB, 0x03])


def test_disabled_field_bytes_are_written_like_any_other():
    """The disabled flag hides a field from the interactive editor; it does
    not hold bytes back from a dump."""
    disabled_def = next(d for d in MEMORY_FIELD_DEFS if d.disabled)
    script, mc_node = build_mem_copy_script(disabled_def.address, [0x11])
    save_state = make_save_state(mc_node, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(disabled_def.address, bytes([0x99]))])

    result = apply_location_dump(script, save_state, dump)

    assert result.changed
    assert result.matched_byte_count == 1
    assert result.changed_byte_count == 1
    assert bytes(mc_node.command.args[3]) == bytes([0x99])


def test_dump_byte_count_counts_every_chunk_regardless_of_overlap():
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(mc_node, location_id=0x001)
    dump = _make_dump([
        MemoryDumpChunk(0x7E2603, bytes([0xE8, 0x03])),
        MemoryDumpChunk(0x7E2400, bytes(range(10))),
    ])

    result = apply_location_dump(script, save_state, dump)

    assert result.dump_byte_count == 12


def test_apply_location_dump_resolves_live_node_after_transaction_rollback():
    """A rolled-back transaction replaces AST objects while keeping NodeIds.
    apply_location_dump must resolve and patch the live CommandNode rather
    than mutating a detached snapshot node."""
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(mc_node, location_id=0x001)

    try:
        with script.transaction():
            raise RuntimeError("abort")
    except RuntimeError:
        pass

    dump = _make_dump([MemoryDumpChunk(0x7E2603, bytes([0xAA, 0xBB]))])
    result = apply_location_dump(script, save_state, dump)

    assert result.changed
    live_node = script.get_owned_function(0, 0).body[0]
    assert bytes(live_node.command.args[3]) == bytes([0xAA, 0xBB])
    assert b"\xAA\xBB" in bytes(script.to_packet_bytes())
