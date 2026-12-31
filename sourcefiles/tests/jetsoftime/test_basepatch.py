"""Regression tests for mark_actual_script_space_used() reclaiming real script
ranges that overlap mark_initial_free_space()'s vanilla-free table."""
from jetsoftime import byteops, ctrom
from jetsoftime.base import basepatch
from tests.helpers import build_rom_with_raw_packets

# A known vanilla-free block in mark_initial_free_space(): [0x03FF0A, 0x040000).
_VANILLA_FREE_START = 0x03FF0A
_SCRIPT_OFFSET = 0x03FF20
_SCRIPT_BODY_LEN = 0x10


def _single_segment_packet(script_body_length: int) -> bytes:
    """2-byte little-endian body length + body bytes + 0x00 terminator byte."""
    return bytes(byteops.to_little_endian(script_body_length, 2)) + bytes(script_body_length) + b'\x00'


def _build_rom_with_one_script(event_file_offset: int, script_body_length: int) -> tuple[bytearray, int]:
    """Return `(rom_bytes, packet_length)` with Location 0 pointing to a single compressed packet."""
    packet = _single_segment_packet(script_body_length)
    rom = build_rom_with_raw_packets([(0, 5, event_file_offset, packet)])
    return rom, len(packet)


def test_mark_actual_script_space_used_reclaims_a_falsely_free_range():
    rom_bytes, packet_len = _build_rom_with_one_script(_SCRIPT_OFFSET, _SCRIPT_BODY_LEN)
    rom = ctrom.CTRom(rom_bytes, ignore_checksum=True)
    basepatch.mark_initial_free_space(rom)

    script_block = (_SCRIPT_OFFSET, _SCRIPT_OFFSET + packet_len)
    assert rom.rom_data.space_manager.is_block_free(script_block), (
        "test setup: the script's range must start out free, per the vanilla table"
    )

    basepatch.mark_actual_script_space_used(rom, location_count=1)
    assert not rom.rom_data.space_manager.is_block_free(script_block)


def test_mark_actual_script_space_used_does_not_touch_unrelated_free_space():
    rom_bytes, _ = _build_rom_with_one_script(_SCRIPT_OFFSET, _SCRIPT_BODY_LEN)
    rom = ctrom.CTRom(rom_bytes, ignore_checksum=True)
    basepatch.mark_initial_free_space(rom)

    # Same vanilla block, comfortably before the script
    unrelated_free_range = (_VANILLA_FREE_START, _SCRIPT_OFFSET - 0x04)
    basepatch.mark_actual_script_space_used(rom, location_count=1)

    assert rom.rom_data.space_manager.is_block_free(unrelated_free_range)


def test_mark_actual_script_space_used_runs_after_mark_initial_free_space_wins():
    """Running mark_actual_script_space_used() *before* mark_initial_free_space()
    lets the vanilla pass re-mark the script's range free -- pinning the
    ordering requirement."""
    rom_bytes, packet_len = _build_rom_with_one_script(_SCRIPT_OFFSET, _SCRIPT_BODY_LEN)
    rom = ctrom.CTRom(rom_bytes, ignore_checksum=True)

    basepatch.mark_actual_script_space_used(rom, location_count=1)
    basepatch.mark_initial_free_space(rom)  # wrong order

    assert rom.rom_data.space_manager.is_block_free((_SCRIPT_OFFSET, _SCRIPT_OFFSET + packet_len))


def test_mark_actual_script_space_used_skips_a_location_with_an_out_of_bounds_event_pointer():
    """Little-endian pointer `dbf0a3` = 0xA3F0DB; bank byte 0xA3 is untranslated
    by to_file_ptr(), landing past the 4MB ROM end and must be skipped."""
    out_of_bounds_ptr = byteops.to_little_endian(0xA3F0DB, 3)
    rom_bytes = build_rom_with_raw_packets([(0, 5, -1, bytes(out_of_bounds_ptr))])
    rom = ctrom.CTRom(rom_bytes, ignore_checksum=True)
    basepatch.mark_initial_free_space(rom)

    basepatch.mark_actual_script_space_used(rom, location_count=1)  # must not raise

    assert rom.rom_data.space_manager.is_block_free((_VANILLA_FREE_START, _SCRIPT_OFFSET))


def test_mark_actual_script_space_used_skips_a_location_with_a_corrupt_compressed_packet():
    """An in-bounds pointer leading to a non-increasing addendum chain must be
    skipped rather than crashing or hanging."""
    corrupt = bytearray(0x10)
    corrupt[0:2] = byteops.to_little_endian(5, 2)     # main body length = 5
    corrupt[7] = 0x01                                 # addendum 1 flag at 2 + 5
    corrupt[8:10] = byteops.to_little_endian(12, 2)   # addendum 1 total length = 12
    corrupt[12] = 0x01                                # addendum 2 flag at offset 12
    corrupt[13:15] = byteops.to_little_endian(12, 2)  # non-increasing: 12 <= 12

    rom_bytes = build_rom_with_raw_packets([(0, 5, _SCRIPT_OFFSET, bytes(corrupt))])
    rom = ctrom.CTRom(rom_bytes, ignore_checksum=True)
    basepatch.mark_initial_free_space(rom)

    basepatch.mark_actual_script_space_used(rom, location_count=1)  # must not raise

    assert rom.rom_data.space_manager.is_block_free((_VANILLA_FREE_START, _SCRIPT_OFFSET))


def test_get_free_addr_no_longer_offers_a_range_containing_a_real_script():
    rom_bytes, packet_len = _build_rom_with_one_script(_SCRIPT_OFFSET, _SCRIPT_BODY_LEN)
    rom = ctrom.CTRom(rom_bytes, ignore_checksum=True)
    basepatch.mark_initial_free_space(rom)
    basepatch.mark_actual_script_space_used(rom, location_count=1)

    alloc_size = 0x50
    allocated = rom.rom_data.space_manager.get_free_addr(alloc_size, hint=0x03FF00)

    script_range = range(_SCRIPT_OFFSET, _SCRIPT_OFFSET + packet_len)
    allocated_range = range(allocated, allocated + alloc_size)
    assert not (set(script_range) & set(allocated_range))
