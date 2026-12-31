from pathlib import Path

from jetsoftime.eventcommand import get_command
from practice.dumpapply import apply_location_dump
from practice.dumpimport import LocationDump, MemoryDumpChunk
from practice.memorylocationdefs import MEMORY_FIELD_DEFS
from practice.scanner import PRACTICE_FLAG_ADDRESS
from tests.helpers import build_mem_copy_event, make_save_state


def _make_dump(chunks: list[MemoryDumpChunk], header: str = "001 Test Room") -> LocationDump:
    return LocationDump(location_id=0x001, variant=None, header=header, source_path=Path("001.txt"), chunks=chunks)


def test_writes_bytes_the_dump_and_mem_copy_both_cover():
    event, command_offset = build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(event, command_offset, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2603, bytes([0xE8, 0x03]))])

    result = apply_location_dump(event, save_state, dump)

    assert result.changed
    assert result.mem_copy_byte_count == 2
    assert result.matched_byte_count == 2
    assert result.changed_byte_count == 2
    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0xE8, 0x03])


def test_does_not_write_when_dump_byte_matches_current_value():
    event, command_offset = build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(event, command_offset, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2603, bytes([0x64, 0x00]))])

    result = apply_location_dump(event, save_state, dump)

    assert not result.changed
    assert result.matched_byte_count == 2
    assert result.changed_byte_count == 0


def test_dump_bytes_outside_any_mem_copy_range_are_not_written_or_matched():
    event, command_offset = build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(event, command_offset, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2400, bytes(range(20)))])

    result = apply_location_dump(event, save_state, dump)

    assert not result.changed
    assert result.matched_byte_count == 0
    assert result.dump_byte_count == 20
    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0x64, 0x00])


def test_mem_copy_bytes_missing_from_dump_are_left_alone():
    event, command_offset = build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(event, command_offset, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(0x7E2603, bytes([0xE8]))])

    result = apply_location_dump(event, save_state, dump)

    assert result.mem_copy_byte_count == 2
    assert result.matched_byte_count == 1
    assert result.changed_byte_count == 1
    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0xE8, 0x00])


def test_guard_flag_address_is_never_written_even_if_in_range():
    guard_offset = PRACTICE_FLAG_ADDRESS - 1
    event, command_offset = build_mem_copy_event(guard_offset, [0xAA, 0xBB, 0xCC])
    save_state = make_save_state(event, command_offset, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(guard_offset, bytes([0x01, 0x02, 0x03]))])

    result = apply_location_dump(event, save_state, dump)

    assert result.guard_flag_in_range
    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0x01, 0xBB, 0x03])


def test_disabled_field_bytes_are_written_like_any_other():
    """The disabled flag hides a field from the interactive editor; it does
    not hold bytes back from a dump."""
    disabled_def = next(d for d in MEMORY_FIELD_DEFS if d.disabled)
    event, command_offset = build_mem_copy_event(disabled_def.address, [0x11])
    save_state = make_save_state(event, command_offset, location_id=0x001)
    dump = _make_dump([MemoryDumpChunk(disabled_def.address, bytes([0x99]))])

    result = apply_location_dump(event, save_state, dump)

    assert result.changed
    assert result.matched_byte_count == 1
    assert result.changed_byte_count == 1
    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0x99])


def test_dump_byte_count_counts_every_chunk_regardless_of_overlap():
    event, command_offset = build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = make_save_state(event, command_offset, location_id=0x001)
    dump = _make_dump([
        MemoryDumpChunk(0x7E2603, bytes([0xE8, 0x03])),
        MemoryDumpChunk(0x7E2400, bytes(range(10))),
    ])

    result = apply_location_dump(event, save_state, dump)

    assert result.dump_byte_count == 12
