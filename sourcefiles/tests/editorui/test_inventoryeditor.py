import pytest

from jetsoftime.ctenums import ItemID

from editorui.inventoryeditor import InventoryEditorWidget, _InventoryRow


def _bytes(*item_ids_and_quantities: tuple[int, int], total_length: int = 8) -> tuple[bytes, bytes]:
    items = bytearray(total_length)
    quantities = bytearray(total_length)
    for index, (item_id, quantity) in enumerate(item_ids_and_quantities):
        items[index] = item_id
        quantities[index] = quantity
    return bytes(items), bytes(quantities)


@pytest.fixture
def widget(qtbot):
    item_bytes, quantity_bytes = _bytes(
        (ItemID.IRON_BLADE, 0x00), (ItemID.TONIC, 0x0C), (ItemID.PENDANT, 0x00),
    )
    win = InventoryEditorWidget(item_bytes, quantity_bytes)
    qtbot.addWidget(win)
    return win


def test_initial_rows_match_occupied_slots(widget):
    assert len(widget._slots) == 3
    assert widget._rows_layout.count() == 3


def test_untouched_widget_round_trips_bytes_exactly(widget):
    original_items, original_quantities = _bytes(
        (ItemID.IRON_BLADE, 0x00), (ItemID.TONIC, 0x0C), (ItemID.PENDANT, 0x00),
    )

    assert widget.item_bytes() == original_items
    assert widget.quantity_bytes() == original_quantities


def test_remove_slot_compacts(widget):
    widget.remove_slot(0)

    assert [slot.item_id for slot in widget._slots] == [ItemID.TONIC, ItemID.PENDANT]
    assert widget._rows_layout.count() == 2
    new_items, _ = widget.item_bytes(), widget.quantity_bytes()
    assert new_items[0] == ItemID.TONIC
    assert new_items[1] == ItemID.PENDANT
    assert new_items[2] == ItemID.NONE


def test_move_slot_reorders_forward(widget):
    # Drag slot 0 (Iron Blade) to land after slot 1 (Tonic).
    widget.move_slot(source_index=0, target_index=1, insert_after=True)

    assert [slot.item_id for slot in widget._slots] == [ItemID.TONIC, ItemID.IRON_BLADE, ItemID.PENDANT]


def test_move_slot_reorders_backward(widget):
    # Drag slot 2 (Pendant) to land before slot 0 (Iron Blade).
    widget.move_slot(source_index=2, target_index=0, insert_after=False)

    assert [slot.item_id for slot in widget._slots] == [ItemID.PENDANT, ItemID.IRON_BLADE, ItemID.TONIC]


def test_move_slot_onto_itself_is_a_no_op(widget):
    before = list(widget._slots)

    widget.move_slot(source_index=1, target_index=1, insert_after=False)

    assert widget._slots == before


def test_add_button_appends_a_default_item(widget):
    widget._on_add_clicked()

    assert len(widget._slots) == 4
    assert widget._rows_layout.count() == 4


def test_add_button_disabled_at_capacity(qtbot):
    item_bytes, quantity_bytes = _bytes((ItemID.TONIC, 0x01), total_length=1)
    win = InventoryEditorWidget(item_bytes, quantity_bytes)
    qtbot.addWidget(win)

    assert win._add_button.isEnabled() is False

    win._on_add_clicked()
    assert len(win._slots) == 1  # unchanged -- no room


def test_quantity_control_disabled_for_equipment_enabled_for_consumables(widget):
    rows = [
        widget._rows_layout.itemAt(i).widget()
        for i in range(widget._rows_layout.count())
    ]
    iron_blade_row = next(r for r in rows if r.current_item_id == ItemID.IRON_BLADE)
    tonic_row = next(r for r in rows if r.current_item_id == ItemID.TONIC)

    assert iron_blade_row.quantity.isEnabled() is False
    assert tonic_row.quantity.isEnabled() is True
    assert tonic_row.quantity.value() == 0x0C


def test_changing_item_to_non_stackable_disables_quantity(widget):
    tonic_row: _InventoryRow = next(
        widget._rows_layout.itemAt(i).widget()
        for i in range(widget._rows_layout.count())
        if widget._rows_layout.itemAt(i).widget().current_item_id == ItemID.TONIC
    )

    tonic_row.set_current_item_id(int(ItemID.BRONZE_BOW))

    assert tonic_row.quantity.isEnabled() is False
    assert widget.slot_at(tonic_row.index).item_id == ItemID.BRONZE_BOW


def test_decoded_gap_shows_as_already_compacted(qtbot):
    """An occupied slot after an empty one -- e.g. from a hand-edited save
    state -- must not appear as a gap in the widget at all."""
    item_bytes, quantity_bytes = _bytes(
        (ItemID.IRON_BLADE, 0x00), (ItemID.NONE, 0x00), (ItemID.BRONZE_BOW, 0x00),
    )
    win = InventoryEditorWidget(item_bytes, quantity_bytes)
    qtbot.addWidget(win)

    assert [slot.item_id for slot in win._slots] == [ItemID.IRON_BLADE, ItemID.BRONZE_BOW]


def test_unrecognized_item_id_gets_its_own_combo_entry_and_round_trips(qtbot):
    # 0xEA (UNUSED_EA) is a real ItemID value but filtered out of
    # selectable_items() -- garbage bytes can still land here from an
    # untouched save state, and must not be silently swapped for whatever
    # sorts first in the dropdown.
    item_bytes, quantity_bytes = _bytes((0xEA, 0x00), total_length=4)
    win = InventoryEditorWidget(item_bytes, quantity_bytes)
    qtbot.addWidget(win)

    row: _InventoryRow = win._rows_layout.itemAt(0).widget()
    assert row.current_item_id == 0xEA
    assert row.combo.currentText() == "Unknown (0xEA)"
    assert win.item_bytes() == item_bytes
