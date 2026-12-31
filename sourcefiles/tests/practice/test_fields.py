import pytest

from jetsoftime.eventcommand import get_command

from practice.fields import (
    BitFieldOption,
    FieldKind,
    apply_field_value,
    merge_consecutive_raw_fields,
    resolve_displayable_and_disabled_fields,
)
from practice.memorymap import MemoryFieldDef, build_address_index
from practice.scanner import PRACTICE_FLAG_ADDRESS
from tests.helpers import (
    build_mem_copy_event as _build_mem_copy_event,
    build_two_mem_copy_event as _build_two_mem_copy_event,
    make_save_state as _make_save_state,
)


def _make_save_state_two(event, first_offset: int, second_offset: int):
    return _make_save_state(event, first_offset, second_offset)


def resolve_fields(save_state, address_index):
    return resolve_displayable_and_disabled_fields(save_state, address_index)[0]


def find_disabled_fields(save_state, address_index):
    return resolve_displayable_and_disabled_fields(save_state, address_index)[1]


def test_bit_field_option_single_bit_and_shift_round_trip():
    assert BitFieldOption(0x01, "").is_single_bit
    assert BitFieldOption(0x80, "").is_single_bit
    assert not BitFieldOption(0x07, "").is_single_bit
    assert not BitFieldOption(0x00, "").is_single_bit

    assert BitFieldOption(0x01, "").extract(0xFF) == 1
    assert BitFieldOption(0x04, "").extract(0xFF) == 1
    assert BitFieldOption(0x30, "").extract(0x20) == 2

    option = BitFieldOption(0x30, "")
    assert option.extract(option.clear_from(0xFF) | option.shifted_into_place(2)) == 2


def test_resolves_numeric_field():
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP"),
    ])

    resolved_fields = resolve_fields(save_state, address_index)

    assert len(resolved_fields) == 1
    resolved_field = resolved_fields[0]
    assert resolved_field.kind == FieldKind.NUMERIC
    assert resolved_field.label == "Crono current HP"
    assert resolved_field.length == 2
    assert resolved_field.current_bytes == bytes([0x64, 0x00])


def test_resolves_bitmask_field():
    event, command_offset = _build_mem_copy_event(0x7E00F2, [0x81])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E00F2, 1, 0x01, "Start button"),
        MemoryFieldDef(0x7E00F2, 1, 0x80, "A button"),
    ])

    resolved_fields = resolve_fields(save_state, address_index)

    assert len(resolved_fields) == 1
    resolved_field = resolved_fields[0]
    assert resolved_field.kind == FieldKind.BITMASK
    assert resolved_field.length == 1
    assert {option.mask for option in resolved_field.bit_options} == {0x01, 0x80}
    assert "Start button" in resolved_field.label
    assert "A button" in resolved_field.label


def test_falls_back_to_raw_for_undocumented_bytes():
    event, command_offset = _build_mem_copy_event(0x7E9999, [0x01, 0x02])
    save_state = _make_save_state(event, command_offset)

    resolved_fields = resolve_fields(save_state, {})

    assert len(resolved_fields) == 2
    assert all(f.kind == FieldKind.RAW for f in resolved_fields)
    assert resolved_fields[0].label == "Unknown ($7E9999)"
    assert resolved_fields[1].label == "Unknown ($7E999A)"


def test_falls_back_to_raw_when_documented_field_does_not_fit():
    # Documented as 2 bytes, but this Mem Copy only writes 1 -- must not overrun.
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP"),
    ])

    resolved_fields = resolve_fields(save_state, address_index)

    assert len(resolved_fields) == 1
    assert resolved_fields[0].kind == FieldKind.RAW


def test_disabled_numeric_field_is_hidden_not_shown_as_raw():
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP", disabled=True),
    ])

    resolved_fields = resolve_fields(save_state, address_index)

    assert resolved_fields == []


def test_disabled_numeric_field_is_findable_for_restoration():
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP", disabled=True),
    ])

    disabled_fields = find_disabled_fields(save_state, address_index)

    assert len(disabled_fields) == 1
    assert disabled_fields[0].kind == FieldKind.DISABLED
    assert disabled_fields[0].address == 0x7E2603
    assert disabled_fields[0].length == 2
    assert disabled_fields[0].current_bytes == bytes([0x64, 0x00])


def test_practice_guard_flag_is_hidden_even_with_no_definition_row():
    """dumpapply.py refuses to write scanner.PRACTICE_FLAG_ADDRESS because the
    location's own state-restore block is gated on it. The editor has to agree:
    the byte is resolved as DISABLED whatever the definition rows say, so it is
    never offered as an editable row and is restored verbatim by Apply."""
    event, command_offset = _build_mem_copy_event(PRACTICE_FLAG_ADDRESS - 1, [0x11, 0x22, 0x33])
    save_state = _make_save_state(event, command_offset)

    resolved_fields, disabled_fields = resolve_displayable_and_disabled_fields(save_state, {})

    assert [f.address for f in disabled_fields] == [PRACTICE_FLAG_ADDRESS]
    assert disabled_fields[0].current_bytes == bytes([0x22])
    assert PRACTICE_FLAG_ADDRESS not in [f.address for f in resolved_fields]


def test_practice_guard_flag_is_hidden_even_inside_a_documented_span():
    """The guard flag sits inside the 0x4F-byte treasure-flag row, so the
    definition table alone would leave it editable."""
    event, command_offset = _build_mem_copy_event(PRACTICE_FLAG_ADDRESS - 1, [0x11, 0x22, 0x33])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7F0001, 0x4F, 0xFF, "Treasure chest status flags"),
    ])

    resolved_fields, disabled_fields = resolve_displayable_and_disabled_fields(
        save_state, address_index)

    assert [f.address for f in disabled_fields] == [PRACTICE_FLAG_ADDRESS]
    assert PRACTICE_FLAG_ADDRESS not in [f.address for f in resolved_fields]


def test_guard_flag_breaks_a_raw_run_so_a_merge_cannot_span_it():
    """merge_consecutive_raw_fields() joins adjacent RAW bytes into one
    editable hex row. The guard flag must not end up inside such a run, or it
    would be writable through the merged row's bytes."""
    event, command_offset = _build_mem_copy_event(PRACTICE_FLAG_ADDRESS - 1, [0x11, 0x22, 0x33])
    save_state = _make_save_state(event, command_offset)

    resolved_fields, _disabled = resolve_displayable_and_disabled_fields(save_state, {})
    merged = merge_consecutive_raw_fields(resolved_fields)

    assert [(f.address, f.length) for f in merged] == [
        (PRACTICE_FLAG_ADDRESS - 1, 1),
        (PRACTICE_FLAG_ADDRESS + 1, 1),
    ]


def test_disabled_bitmask_byte_is_hidden_not_shown_as_raw():
    event, command_offset = _build_mem_copy_event(0x7E00F2, [0x81])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E00F2, 1, 0x01, "Start button", disabled=True),
        MemoryFieldDef(0x7E00F2, 1, 0x80, "A button", disabled=True),
    ])

    resolved_fields = resolve_fields(save_state, address_index)
    disabled_fields = find_disabled_fields(save_state, address_index)

    assert resolved_fields == []
    assert len(disabled_fields) == 1
    assert disabled_fields[0].address == 0x7E00F2
    assert disabled_fields[0].length == 1


def test_mixed_enabled_and_disabled_bits_only_shows_the_enabled_one():
    """One bit disabled, one enabled, same byte: the byte is still resolved
    (as BITMASK, with only the enabled option) rather than hidden outright,
    and the disabled bit's value is preserved because it's simply never
    listed as an option to clear/set -- not because of the separate
    find_disabled_fields() restoration path, which must not double-handle it."""
    event, command_offset = _build_mem_copy_event(0x7E00F2, [0x81])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E00F2, 1, 0x01, "Start button", disabled=True),
        MemoryFieldDef(0x7E00F2, 1, 0x80, "A button"),
    ])

    resolved_fields = resolve_fields(save_state, address_index)
    disabled_fields = find_disabled_fields(save_state, address_index)

    assert len(resolved_fields) == 1
    assert resolved_fields[0].kind == FieldKind.BITMASK
    assert {option.mask for option in resolved_fields[0].bit_options} == {0x80}
    assert disabled_fields == []


def test_enabled_field_that_does_not_fit_is_raw_not_disabled():
    """A documented-but-enabled field that doesn't fit in the remaining
    bytes must still fall back to the ordinary RAW path (pre-existing
    behavior), not get miscategorized as disabled."""
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP"),
    ])

    resolved_fields = resolve_fields(save_state, address_index)
    disabled_fields = find_disabled_fields(save_state, address_index)

    assert len(resolved_fields) == 1
    assert resolved_fields[0].kind == FieldKind.RAW
    assert disabled_fields == []


def test_apply_field_value_can_restore_a_disabled_field():
    """Mechanically exercises the exact call the window's Apply safety net
    makes: writing a disabled field's own current_bytes back over itself."""
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP", disabled=True),
    ])
    disabled_field = find_disabled_fields(save_state, address_index)[0]

    apply_field_value(event, disabled_field, disabled_field.current_bytes)

    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0x64, 0x00])


def test_falls_back_to_raw_for_oversized_documented_field():
    # Some documented "whole value" rows span thousands of bytes (tile/palette
    # arrays) -- those must never be treated as an editable integer.
    event, command_offset = _build_mem_copy_event(0x7E3000, [0x01, 0x02, 0x03])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E3000, 0x40, 0xFF, "Layer 1 Tile"),
    ])

    resolved_fields = resolve_fields(save_state, address_index)

    assert all(f.kind == FieldKind.RAW for f in resolved_fields)


def test_curated_group_wins_over_undocumented_bytes():
    """Bytes with no documented row still land in a curated group if their
    address falls inside one (e.g. undocumented bytes inside Crono's block),
    rather than falling all the way through to "Unknown"."""
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = _make_save_state(event, command_offset)

    resolved_fields = resolve_fields(save_state, {})  # no doc rows at all

    assert resolved_fields[0].kind == FieldKind.RAW
    assert resolved_fields[0].group == "Crono"


def test_defined_field_outside_any_curated_range_is_unknown():
    """Having a definition does not by itself put a field in a group --
    grouping is decided by address alone (see grouping.py)."""
    event, command_offset = _build_mem_copy_event(0x7E00F2, [0x81])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E00F2, 1, 0x01, "Start button"),
        MemoryFieldDef(0x7E00F2, 1, 0x80, "A button"),
    ])

    resolved_field = resolve_fields(save_state, address_index)[0]

    assert resolved_field.label == "Start button / A button"
    assert resolved_field.group == "Unknown / Undocumented"


def test_undocumented_field_outside_any_curated_range_is_unknown():
    event, command_offset = _build_mem_copy_event(0x7E9999, [0x01])
    save_state = _make_save_state(event, command_offset)

    resolved_field = resolve_fields(save_state, {})[0]

    assert resolved_field.group == "Unknown / Undocumented"


def test_resolve_fields_orders_by_group_then_address_not_execution_order():
    """Two Mem Copies executed in an order that would put Marle before Crono
    on screen if fields.py just returned Mem-Copy execution order.  The
    curated group order (Crono before Marle, see grouping.py) must win."""
    event, crono_offset, marle_offset = _build_two_mem_copy_event(
        0x7E2650, [0xAA],  # Marle's block, written first
        0x7E2603, [0x64, 0x00],  # Crono's HP, written second
    )
    save_state = _make_save_state_two(event, crono_offset, marle_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP"),
    ])

    resolved_fields = resolve_fields(save_state, address_index)

    groups_in_order = [f.group for f in resolved_fields]
    assert groups_in_order == ["Crono", "Marle"]


def test_apply_field_value_round_trips():
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP"),
    ])
    resolved_field = resolve_fields(save_state, address_index)[0]

    apply_field_value(event, resolved_field, bytes([0xE8, 0x03]))  # 1000

    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0xE8, 0x03])


def test_apply_field_value_rejects_wrong_length():
    event, command_offset = _build_mem_copy_event(0x7E2603, [0x64, 0x00])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP"),
    ])
    resolved_field = resolve_fields(save_state, address_index)[0]

    with pytest.raises(ValueError):
        apply_field_value(event, resolved_field, bytes([0x01]))


def test_resolves_inventory_pair_when_both_present():
    item_bytes = [0x02, 0x00, 0x00, 0x00]
    quantity_bytes = [0x00, 0x00, 0x00, 0x00]
    event, items_offset, quantities_offset = _build_two_mem_copy_event(
        0x7E2400, item_bytes, 0x7E2500, quantity_bytes,
    )
    save_state = _make_save_state_two(event, items_offset, quantities_offset)

    resolved_fields = resolve_fields(save_state, {})

    assert len(resolved_fields) == 2
    items_field = next(f for f in resolved_fields if f.kind == FieldKind.INVENTORY_ITEMS)
    quantities_field = next(f for f in resolved_fields if f.kind == FieldKind.INVENTORY_QUANTITIES)
    assert items_field.address == 0x7E2400
    assert items_field.length == 4
    assert items_field.current_bytes == bytes(item_bytes)
    assert items_field.label == "Inventory Items"
    assert items_field.group == "Inventory (Items & Quantities)"
    assert quantities_field.address == 0x7E2500
    assert quantities_field.current_bytes == bytes(quantity_bytes)
    assert quantities_field.label == "Inventory Quantities"


def test_inventory_pair_detected_regardless_of_execution_order():
    """The quantities Mem Copy executes first in this event -- detection must
    not assume items always comes first."""
    event, quantities_offset, items_offset = _build_two_mem_copy_event(
        0x7E2500, [0x0C], 0x7E2400, [0x02],
    )
    save_state = _make_save_state_two(event, quantities_offset, items_offset)

    resolved_fields = resolve_fields(save_state, {})

    kinds = {f.kind for f in resolved_fields}
    assert kinds == {FieldKind.INVENTORY_ITEMS, FieldKind.INVENTORY_QUANTITIES}


def test_falls_back_to_generic_resolution_when_only_items_present():
    """Without a matching quantities Mem Copy in the same save state, the
    items span must not be special-cased -- it falls through to the ordinary
    per-byte RAW/NUMERIC/BITMASK path exactly as before this field kind
    existed."""
    event, command_offset = _build_mem_copy_event(0x7E2400, [0x02, 0x00])
    save_state = _make_save_state(event, command_offset)

    resolved_fields = resolve_fields(save_state, {})

    assert all(f.kind != FieldKind.INVENTORY_ITEMS for f in resolved_fields)
    assert all(f.kind != FieldKind.INVENTORY_QUANTITIES for f in resolved_fields)


def test_apply_field_value_on_second_field_in_a_multi_field_copy():
    """Exercises a nonzero blob_offset: the field being written isn't first
    in the Mem Copy's data, which is the easiest place to get an off-by-N
    error in the write-back math."""
    event, command_offset = _build_mem_copy_event(0x7E2980, [0x00, 0x02, 0x84])
    save_state = _make_save_state(event, command_offset)
    address_index = build_address_index([
        MemoryFieldDef(0x7E2980, 1, 0xFF, "PC1"),
        MemoryFieldDef(0x7E2981, 1, 0xFF, "PC2"),
        MemoryFieldDef(0x7E2982, 1, 0xFF, "PC3"),
    ])
    resolved_fields = resolve_fields(save_state, address_index)
    pc2_field = next(f for f in resolved_fields if f.label == "PC2")

    apply_field_value(event, pc2_field, bytes([0x05]))

    updated_command = get_command(event.data, command_offset, event.platform)
    assert bytes(updated_command.args[3]) == bytes([0x00, 0x05, 0x84])
