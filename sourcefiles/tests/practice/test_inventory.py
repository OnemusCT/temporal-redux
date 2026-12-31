import pytest

from jetsoftime.ctenums import ItemID

from practice.inventory import (
    REAL_SLOT_COUNT,
    InventorySlot,
    decode_slots,
    encode_slots,
    is_stackable,
    reorder,
    selectable_items,
)


def test_decode_slots_drops_empty_slots_and_keeps_order():
    item_bytes = bytes([ItemID.IRON_BLADE, ItemID.NONE, ItemID.TONIC])
    quantity_bytes = bytes([0x00, 0x00, 0x0C])

    slots = decode_slots(item_bytes, quantity_bytes)

    assert slots == [InventorySlot(ItemID.IRON_BLADE, 0), InventorySlot(ItemID.TONIC, 0x0C)]


def test_decode_slots_compacts_a_gap():
    """A save state with an occupied slot after an empty one -- which the
    in-game list, stopping at the first empty slot, would never show past --
    reads back with the gap already closed."""
    item_bytes = bytes([ItemID.IRON_BLADE, ItemID.NONE, ItemID.BRONZE_BOW])
    quantity_bytes = bytes([0x00, 0x00, 0x00])

    slots = decode_slots(item_bytes, quantity_bytes)

    assert [slot.item_id for slot in slots] == [ItemID.IRON_BLADE, ItemID.BRONZE_BOW]


def test_decode_slots_ignores_bytes_past_real_slot_count():
    item_bytes = bytes([ItemID.NONE] * REAL_SLOT_COUNT) + bytes([ItemID.TONIC])
    quantity_bytes = bytes([0x00] * REAL_SLOT_COUNT) + bytes([0x01])

    slots = decode_slots(item_bytes, quantity_bytes)

    assert slots == []


def test_decode_slots_handles_shorter_than_real_slot_count():
    item_bytes = bytes([ItemID.TONIC] + [ItemID.NONE] * 63)  # a 64-byte Mem Copy
    quantity_bytes = bytes([0x05] + [0x00] * 63)

    slots = decode_slots(item_bytes, quantity_bytes)

    assert slots == [InventorySlot(ItemID.TONIC, 0x05)]


def test_encode_slots_round_trips_when_untouched():
    item_bytes = bytes([ItemID.IRON_BLADE, ItemID.TONIC] + [ItemID.NONE] * 62)
    quantity_bytes = bytes([0x00, 0x0C] + [0x00] * 62)

    slots = decode_slots(item_bytes, quantity_bytes)
    new_items, new_quantities = encode_slots(slots, item_bytes, quantity_bytes)

    assert new_items == item_bytes
    assert new_quantities == quantity_bytes


def test_encode_slots_closes_a_gap():
    item_bytes = bytes([ItemID.IRON_BLADE, ItemID.NONE, ItemID.BRONZE_BOW] + [ItemID.NONE] * 61)
    quantity_bytes = bytes([0x00] * 64)

    slots = decode_slots(item_bytes, quantity_bytes)
    new_items, _ = encode_slots(slots, item_bytes, quantity_bytes)

    assert new_items[0] == ItemID.IRON_BLADE
    assert new_items[1] == ItemID.BRONZE_BOW
    assert new_items[2] == ItemID.NONE


def test_encode_slots_preserves_padding_tail_untouched():
    item_bytes = bytes([ItemID.TONIC] + [ItemID.NONE] * (REAL_SLOT_COUNT - 1)) + bytes([0xAB] * 14)
    quantity_bytes = bytes([0x01] + [0x00] * (REAL_SLOT_COUNT - 1)) + bytes([0xCD] * 14)

    slots = decode_slots(item_bytes, quantity_bytes)
    new_items, new_quantities = encode_slots(slots, item_bytes, quantity_bytes)

    assert new_items[REAL_SLOT_COUNT:] == bytes([0xAB] * 14)
    assert new_quantities[REAL_SLOT_COUNT:] == bytes([0xCD] * 14)


def test_encode_slots_rejects_more_slots_than_fit():
    item_bytes = bytes([ItemID.NONE] * 4)
    quantity_bytes = bytes([0x00] * 4)
    too_many_slots = [InventorySlot(ItemID.TONIC, 1) for _ in range(5)]

    with pytest.raises(ValueError):
        encode_slots(too_many_slots, item_bytes, quantity_bytes)


def test_reorder_moves_without_mutating_input():
    slots = [InventorySlot(1, 1), InventorySlot(2, 1), InventorySlot(3, 1)]

    result = reorder(slots, 0, 2)

    assert [slot.item_id for slot in result] == [2, 3, 1]
    assert [slot.item_id for slot in slots] == [1, 2, 3]


def test_reorder_move_backward():
    slots = [InventorySlot(1, 1), InventorySlot(2, 1), InventorySlot(3, 1)]

    result = reorder(slots, 2, 0)

    assert [slot.item_id for slot in result] == [3, 1, 2]


@pytest.mark.parametrize("item_id", [
    ItemID.WOOD_SWORD, ItemID.IRON_BLADE, ItemID.TABAN_SUIT, ItemID.PRISMSPECS,
])
def test_equipment_is_not_stackable(item_id):
    assert not is_stackable(item_id)


@pytest.mark.parametrize("item_id", [
    ItemID.TONIC, ItemID.MID_ETHER, ItemID.ELIXIR, ItemID.POWER_TAB,
])
def test_consumables_are_stackable(item_id):
    assert is_stackable(item_id)


@pytest.mark.parametrize("item_id", ItemID.get_key_items())
def test_key_items_are_not_stackable(item_id):
    assert not is_stackable(item_id)


def test_selectable_items_excludes_none_and_boundary_markers():
    items = selectable_items()

    assert ItemID.NONE not in items
    assert ItemID.OBJ_COUNT not in items
    assert ItemID.WEAPON_END_5A not in items
    assert ItemID.ARMOR_END_7B not in items
    assert ItemID.HELM_END_94 not in items
    assert ItemID.ACCESSORY_END_BC not in items
    assert ItemID.UNUSED_1C not in items


def test_selectable_items_includes_real_items():
    items = selectable_items()

    assert ItemID.IRON_BLADE in items
    assert ItemID.TONIC in items
    assert ItemID.GATE_KEY in items
