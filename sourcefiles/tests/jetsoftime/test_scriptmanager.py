"""Tests for ScriptManager's unsaved-edit tracking, in-place slot reuse,
batch placement, and SNES packet-size limit."""
import pytest

from eventast import CommandNode, EventScript
from jetsoftime import ctevent
from jetsoftime.eventcommand import EventCommand
from jetsoftime.freespace import FreeSpaceError, FSRom, FSWriteType
from tests.helpers import SNES_ROM_SIZE, build_mem_copy_script, build_rom_with_raw_packets, build_script


def _compressed_mem_copy_event(mem_copy_address: int, mem_copy_bytes: list[int] | bytes) -> bytes:
    script, _ = build_mem_copy_script(mem_copy_address, mem_copy_bytes)
    return bytes(ctevent.compress(script.to_packet_bytes()))


def _build_manager(loc_id: int = 0) -> ctevent.ScriptManager:
    # Single-location ROM with Crono HP (0x7E2603 = 100 = 0x0064 LE) at file offset 0x001000.
    compressed = _compressed_mem_copy_event(0x7E2603, [0x64, 0x00])
    rom_bytes = build_rom_with_raw_packets([(loc_id, 5, 0x001000, compressed)])
    fsrom = FSRom(bytes(rom_bytes), is_free=False)
    return ctevent.ScriptManager(fsrom, [])


def _manager_with_two_scripts(first_body: int, second_body: int) -> ctevent.ScriptManager:
    entries = [
        (0, 5, 0x001000, _compressed_mem_copy_event(0x7E2603, bytes(range(first_body)))),
        (1, 6, 0x002000, _compressed_mem_copy_event(0x7E2603, bytes(range(second_body)))),
    ]
    rom = build_rom_with_raw_packets(entries)
    return ctevent.ScriptManager(FSRom(bytes(rom), is_free=False), [])


def _mutate_payload_byte(script: EventScript) -> None:
    """Mutate the last byte of the Startup Mem Copy payload."""
    mc_node = script.get_owned_function(0, 0).body[0]
    assert isinstance(mc_node, CommandNode)
    payload = mc_node.command.args[-1]
    script.patch_mem_copy_bytes(mc_node.node_id, len(payload) - 1, bytes([0xFF]))


def _append_noise_mem_copy(script: EventScript, payload: bytes) -> None:
    """Grow `script` by inserting a valid Mem Copy command carrying `payload`."""
    f0 = script.get_owned_function(0, 0)
    script.insert_command(f0, 0, EventCommand.mem_copy(0x7E2603, bytearray(payload)))


def test_freshly_loaded_script_is_not_modified():
    manager = _build_manager()
    manager.get_script(0)
    assert manager.is_modified(0) is False


def test_editing_the_cached_event_marks_it_modified():
    manager = _build_manager()
    _mutate_payload_byte(manager.get_script(0))
    assert manager.is_modified(0) is True


def test_is_modified_is_false_for_a_location_never_loaded():
    manager = _build_manager()
    assert manager.is_modified(0) is False


def test_write_script_to_rom_clears_the_modified_flag():
    manager = _build_manager()
    _mutate_payload_byte(manager.get_script(0))
    assert manager.is_modified(0) is True

    manager.write_script_to_rom(0)
    assert manager.is_modified(0) is False


def test_discard_script_reverts_to_the_on_rom_bytes():
    manager = _build_manager()
    script = manager.get_script(0)
    original_bytes = bytes(script.to_packet_bytes())
    _mutate_payload_byte(script)
    assert manager.is_modified(0) is True

    manager.discard_script(0)
    assert manager.is_modified(0) is False
    assert bytes(manager.get_script(0).to_packet_bytes()) == original_bytes


def test_discard_script_replaces_the_cached_object_not_just_its_bytes():
    manager = _build_manager()
    stale_event = manager.get_script(0)
    _mutate_payload_byte(stale_event)

    manager.discard_script(0)
    assert manager.get_script(0) is not stale_event


def test_write_script_to_rom_prefers_reusing_its_own_freed_slot_over_an_earlier_free_block():
    manager = _build_manager()
    original_ptr = ctevent.get_loc_event_ptr(manager.fsrom.getbuffer(), 0, manager.event_data_ptr)

    # Free block earlier than the script's own 0x001000 slot; hinting must still keep 0x001000.
    manager.fsrom.space_manager.mark_block((0x000100, 0x000900), FSWriteType.MARK_FREE)

    _mutate_payload_byte(manager.get_script(0))
    manager.write_script_to_rom(0)

    new_ptr = ctevent.get_loc_event_ptr(manager.fsrom.getbuffer(), 0, manager.event_data_ptr)
    assert new_ptr == original_ptr


def test_write_script_to_rom_falls_back_to_a_full_search_when_the_freed_slot_is_too_small():
    manager = _build_manager()
    manager.fsrom.space_manager.mark_block((0x002000, 0x003000), FSWriteType.MARK_FREE)

    script = manager.get_script(0)
    _append_noise_mem_copy(script, bytes(0x0800))  # grow well past the original tiny compressed slot
    manager.write_script_to_rom(0)

    new_ptr = ctevent.get_loc_event_ptr(manager.fsrom.getbuffer(), 0, manager.event_data_ptr)
    assert 0x002000 <= new_ptr < 0x003000


def test_write_script_to_rom_rejects_oversized_snes_packet():
    """Decompressed SNES event packets > 0x1700 (5888) bytes must raise ValueError."""
    fsrom = FSRom(bytes(SNES_ROM_SIZE), False)
    mgr = ctevent.ScriptManager(fsrom, [])
    # 0x1700 1-byte Pause commands + 0x20 header exceeds the 0x1700 packet ceiling.
    mgr.script_dict[0] = build_script([EventCommand.pause(1)] * 0x1700)
    mgr.orig_len_dict[0] = 0x10

    with pytest.raises(ValueError, match="0x1700"):
        mgr.write_script_to_rom(0, free_old=False)


def test_batch_write_keeps_a_script_that_still_fits_at_its_exact_address():
    manager = _manager_with_two_scripts(0x40, 0x40)
    original = {
        loc_id: ctevent.get_loc_event_ptr(manager.fsrom.getbuffer(), loc_id, manager.event_data_ptr)
        for loc_id in (0, 1)
    }
    for loc_id in (0, 1):
        manager.get_script(loc_id)

    unplaced = manager.write_scripts_to_rom([0, 1])

    assert unplaced == []
    for loc_id in (0, 1):
        moved_to = ctevent.get_loc_event_ptr(
            manager.fsrom.getbuffer(), loc_id, manager.event_data_ptr)
        assert moved_to == original[loc_id]


def _noise(length: int) -> bytes:
    """Incompressible-ish filler so compressed sizes grow roughly 1:1."""
    return bytes((index * 37 + 11) & 0xFF for index in range(length))


def _strand_scenario() -> ctevent.ScriptManager:
    """Two grown scripts + two free blocks arranged so sequential placement strands
    the larger script (small script takes the 0x200-byte block first, leaving only
    the 0x100-byte block which cannot fit the large script)."""
    manager = _manager_with_two_scripts(0x40, 0x40)
    spaceman = manager.fsrom.space_manager
    spaceman.mark_block((0x000100, 0x000300), FSWriteType.MARK_FREE)  # 0x200 (512) bytes
    spaceman.mark_block((0x000800, 0x000900), FSWriteType.MARK_FREE)  # 0x100 (256) bytes

    _append_noise_mem_copy(manager.get_script(0), _noise(0x060))  # compresses to ~0x0C8 bytes
    _append_noise_mem_copy(manager.get_script(1), _noise(0x300))  # compresses to ~0x19E bytes
    return manager


def test_batch_write_places_scripts_that_a_location_at_a_time_write_strands():
    sequential = _strand_scenario()
    stranded = False
    try:
        sequential.write_script_to_rom(0)
        sequential.write_script_to_rom(1)
    except FreeSpaceError:
        stranded = True
    assert stranded, (
        "test setup no longer reproduces the bug: writing these two "
        "locations one at a time is supposed to strand the larger script"
    )

    batched = _strand_scenario()

    assert batched.write_scripts_to_rom([0, 1]) == []
    placed = {
        loc_id: ctevent.get_loc_event_ptr(
            batched.fsrom.getbuffer(), loc_id, batched.event_data_ptr)
        for loc_id in (0, 1)
    }
    assert 0x000100 <= placed[1] < 0x000300
    assert 0x000800 <= placed[0] < 0x000900


def test_batch_write_reports_what_it_cannot_place_instead_of_raising():
    manager = _manager_with_two_scripts(0x40, 0x40)
    _append_noise_mem_copy(manager.get_script(0), _noise(0x0800))  # far larger than any free space
    manager.get_script(1)

    unplaced = manager.write_scripts_to_rom([0, 1])

    assert unplaced == [0]
    assert manager.is_modified(1) is False


def test_write_script_to_rom_oversized_after_b8_does_not_free_old_block():
    """If adding a missing 0xB8 string-index command pushes a script past 0x1700,
    write_script_to_rom must fail BEFORE freeing the old block or allocating strings."""
    manager = _build_manager()
    spaceman = manager.fsrom.space_manager
    spaceman.mark_block((0x002000, 0x003000), FSWriteType.MARK_FREE)
    orig_markers = list(spaceman.markers)

    # 1B num_objects + 0x20 header + 0x16DD bytes of commands = 0x16FE (fits before 0xB8, overflows +4B = 0x1702)
    script = build_script([EventCommand.pause(1)] * 0x16DD)
    script.add_py_string("Hi!{null}")
    manager.script_dict[0] = script

    with pytest.raises(ValueError, match="0x1700"):
        manager.write_script_to_rom(0)

    # Neither the old script block nor any new string block should have changed in FreeSpace
    assert spaceman.markers == orig_markers
