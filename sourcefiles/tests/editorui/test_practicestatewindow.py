"""Tests for PracticeSaveStateWindow: bitmask widgets, disabled field restoration,
inventory editor integration, save refresh, and unsaved-changes guards."""
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QCheckBox, QFormLayout, QGroupBox, QSpinBox, QWidget

from editorui.activitylog import ActivityLog
from editorui.inventoryeditor import InventoryEditorWidget
from editorui.practicestatewindow import PracticeSaveStateWindow
from editorui.unsavedchanges import UnsavedChangesChoice
from eventast import CommandNode, EventScript, NodeId
from jetsoftime.ctenums import ItemID
from jetsoftime.eventcommand import EventCommand
from practice.fields import BitFieldOption, FieldKind, ResolvedField
from practice.memorymap import MemoryFieldDef, build_address_index
from practice.scanner import PracticeSaveState
from tests.helpers import (
    StubBackend,
    build_mem_copy_script,
    build_two_mem_copy_script,
    make_save_state,
)


@pytest.fixture
def window(qtbot):
    win = PracticeSaveStateWindow(StubBackend(), ActivityLog(enabled=False), Path("dummy.smc"))
    qtbot.addWidget(win)
    return win


def _bitmask_field(current_value: int, bit_options: list[BitFieldOption]) -> ResolvedField:
    dummy_node = CommandNode(NodeId(0), EventCommand.mem_copy(0x7E0000, bytearray([current_value])))
    return ResolvedField(
        address=0x7E0000, length=1, kind=FieldKind.BITMASK,
        label="Test Bitmask", current_bytes=bytes([current_value]),
        command_node=dummy_node, blob_offset=0, bit_options=bit_options,
    )


def _tracked_widget(window, field: ResolvedField):
    option_widgets = window._build_bitmask_option_widgets(field)
    tracker = QWidget()
    tracker.setProperty('bit_option_widgets', option_widgets)
    return tracker, option_widgets


def test_single_bit_mask_uses_bare_checkbox_and_round_trips(window):
    field = _bitmask_field(0x81, [BitFieldOption(0x01, "Bit 0"), BitFieldOption(0x80, "Bit 7")])

    tracker, option_widgets = _tracked_widget(window, field)
    assert all(isinstance(w, QCheckBox) for _, w in option_widgets)
    assert all(w.text() == '' for _, w in option_widgets)

    assert window._read_widget_value(field, tracker) == field.current_bytes


def test_multi_bit_mask_untouched_round_trips_exactly(window):
    field = _bitmask_field(0x03, [BitFieldOption(0x07, "Sub-field")])

    tracker, option_widgets = _tracked_widget(window, field)
    assert not any(isinstance(w, QCheckBox) for _, w in option_widgets)
    spin_box = option_widgets[0][1]
    assert isinstance(spin_box, QSpinBox)
    assert spin_box.value() == 0x03

    assert window._read_widget_value(field, tracker) == field.current_bytes


def test_multi_bit_mask_edit_changes_only_its_own_bits(window):
    field = _bitmask_field(0b1000_0011, [
        BitFieldOption(0b1000_0000, "High flag"),
        BitFieldOption(0b0000_0111, "Sub-field"),
    ])

    tracker, option_widgets = _tracked_widget(window, field)
    sub_field_spin_box = next(w for option, w in option_widgets if option.mask == 0b0000_0111)
    sub_field_spin_box.setValue(0b101)

    assert window._read_widget_value(field, tracker) == bytes([0b1000_0101])


def test_add_bitmask_rows_adds_one_row_per_bit_with_its_own_description(window):
    field = _bitmask_field(0x81, [BitFieldOption(0x01, "Bit 0 flag"), BitFieldOption(0x80, "Bit 7 flag")])
    group_box = QGroupBox()
    form = QFormLayout(group_box)

    window._add_bitmask_rows(form, field)

    assert form.rowCount() == 2
    labels = [form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget().text() for row in range(2)]
    assert labels == ["Bit 0 flag", "Bit 7 flag"]
    assert len(window._field_widgets) == 1
    assert window._field_widgets[0][0] is field


def test_apply_restores_disabled_field_bytes_even_if_they_were_changed(window):
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    disabled_field = ResolvedField(
        address=0x7E2603, length=2, kind=FieldKind.DISABLED,
        label="Crono current HP", current_bytes=bytes([0x64, 0x00]),
        command_node=mc_node, blob_offset=0,
    )

    window._backend = StubBackend({0: script}, locations=[(0, "Test Room")])
    window._save_states = {(0, 1): PracticeSaveState(location_id=0, location_name="Test Room", segments=[], guard_value=1)}
    window._current_key = (0, 1)
    window._current_fields = []
    window._current_disabled_fields = [disabled_field]
    window._field_widgets = []

    script.patch_mem_copy_bytes(mc_node.node_id, 0, bytes([0xFF, 0xFF]))

    window._on_save()

    assert bytes(mc_node.command.args[3]) == bytes([0x64, 0x00])


def _show_inventory_location(window, item_bytes: list[int], quantity_bytes: list[int]) -> tuple[EventScript, StubBackend]:
    script, items_node, quantities_node = build_two_mem_copy_script(
        0x7E2400, item_bytes, 0x7E2500, quantity_bytes,
    )
    backend = StubBackend({0: script}, locations=[(0, "Test Room")])
    window._backend = backend
    window._save_states = {(0, 1): make_save_state(items_node, quantities_node)}
    window._show_location((0, 1))
    return script, backend


def test_inventory_group_renders_one_combined_widget_for_both_fields(window):
    item_bytes = [ItemID.IRON_BLADE, ItemID.TONIC] + [0x00] * 6
    quantity_bytes = [0x00, 0x0C] + [0x00] * 6

    _show_inventory_location(window, item_bytes, quantity_bytes)

    inventory_widgets = {
        widget for field, widget in window._field_widgets
        if field.kind in (FieldKind.INVENTORY_ITEMS, FieldKind.INVENTORY_QUANTITIES)
    }
    assert len(inventory_widgets) == 1
    widget = inventory_widgets.pop()
    assert isinstance(widget, InventoryEditorWidget)
    assert {f.kind for f, w in window._field_widgets if w is widget} == {
        FieldKind.INVENTORY_ITEMS, FieldKind.INVENTORY_QUANTITIES,
    }


def test_save_writes_back_inventory_edits_and_commits_to_rom(window):
    item_bytes = [ItemID.IRON_BLADE, ItemID.TONIC] + [0x00] * 6
    quantity_bytes = [0x00, 0x0C] + [0x00] * 6

    script, backend = _show_inventory_location(window, item_bytes, quantity_bytes)
    inventory_widget = next(
        w for f, w in window._field_widgets if f.kind == FieldKind.INVENTORY_ITEMS
    )

    inventory_widget.remove_slot(0)
    window._on_save()

    body = script.get_owned_function(0, 0).body
    items_command = body[0].command
    quantities_command = body[1].command
    # Mem Copy args[3] is the raw copied payload byte sequence
    assert bytes(items_command.args[3])[0] == ItemID.TONIC
    assert bytes(items_command.args[3])[1] == ItemID.NONE
    assert bytes(quantities_command.args[3])[0] == 0x0C
    assert backend.written_locations == [0]
    assert backend.saved_paths == [window._file_path]


def test_save_refreshes_display_from_the_newly_written_bytes_not_stale_cache(window):
    item_bytes = [ItemID.IRON_BLADE, ItemID.TONIC] + [0x00] * 6
    quantity_bytes = [0x00, 0x0C] + [0x00] * 6

    _show_inventory_location(window, item_bytes, quantity_bytes)
    inventory_widget = next(
        w for f, w in window._field_widgets if f.kind == FieldKind.INVENTORY_ITEMS
    )

    inventory_widget.move_slot(0, 1, insert_after=True)
    window._on_save()

    refreshed_field, refreshed_widget = next(
        (f, w) for f, w in window._field_widgets if f.kind == FieldKind.INVENTORY_ITEMS
    )
    assert refreshed_field.current_bytes[0] == ItemID.TONIC
    assert refreshed_field.current_bytes[1] == ItemID.IRON_BLADE
    assert [slot.item_id for slot in refreshed_widget._slots] == [ItemID.TONIC, ItemID.IRON_BLADE]


def test_save_with_no_changes_does_not_write_script_or_save_to_file(window):
    item_bytes = [ItemID.IRON_BLADE, ItemID.TONIC] + [0x00] * 6
    quantity_bytes = [0x00, 0x0C] + [0x00] * 6

    _, backend = _show_inventory_location(window, item_bytes, quantity_bytes)
    window._on_save()
    assert backend.written_locations == []
    assert backend.saved_paths == []


def test_disabled_fields_never_appear_in_field_widgets(window):
    script, mc_node = build_mem_copy_script(0x7E2603, [0x64, 0x00])
    window._address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP", disabled=True),
    ])
    window._save_states = {(0, 1): make_save_state(mc_node)}
    window._show_location((0, 1))

    assert window._field_widgets == []
    assert len(window._current_disabled_fields) == 1
    assert window._current_disabled_fields[0].address == 0x7E2603


def _setup_two_locations(window) -> StubBackend:
    window._address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 1, 0xFF, "Location A Value"),
        MemoryFieldDef(0x7E2604, 1, 0xFF, "Location B Value"),
    ])
    script_a, node_a = build_mem_copy_script(0x7E2603, [0x05])
    script_b, node_b = build_mem_copy_script(0x7E2604, [0x09])

    backend = StubBackend(
        {0: script_a, 1: script_b},
        locations=[(0, "Location A"), (1, "Location B")],
    )
    window._backend = backend
    window._save_states = {
        (0, 1): make_save_state(node_a, location_id=0, location_name="Location A"),
        (1, 1): make_save_state(node_b, location_id=1, location_name="Location B"),
    }
    window._populate_location_list()
    return backend


def test_has_pending_changes_is_false_until_a_field_is_edited(window):
    _setup_two_locations(window)
    window._location_list.setCurrentItem(window._location_list.item(0))
    assert window._has_pending_changes() is False

    window._field_widgets[0][1].setValue(0x42)
    assert window._has_pending_changes() is True


def test_switching_location_with_no_edits_does_not_prompt(window, monkeypatch):
    def _fail(*_a, **_k):
        raise AssertionError("prompt_unsaved_changes should not be called with no pending edits")

    monkeypatch.setattr('editorui.practicestatewindow.prompt_unsaved_changes', _fail)
    _setup_two_locations(window)
    window._location_list.setCurrentItem(window._location_list.item(0))
    window._location_list.setCurrentItem(window._location_list.item(1))
    assert window._current_key == (1, 1)


@pytest.mark.parametrize(
    "choice,expected_key,expected_written,expected_byte",
    [
        (UnsavedChangesChoice.SAVE, (1, 1), [0], 0x42),
        (UnsavedChangesChoice.DISCARD, (1, 1), [], 0x05),
        (UnsavedChangesChoice.CANCEL, (0, 1), [], 0x05),
    ],
    ids=["save", "discard", "cancel"],
)
def test_switching_location_with_pending_edits_handles_choice(
    window, monkeypatch, choice, expected_key, expected_written, expected_byte
):
    monkeypatch.setattr('editorui.practicestatewindow.prompt_unsaved_changes', lambda *a, **k: choice)
    backend = _setup_two_locations(window)
    window._location_list.setCurrentItem(window._location_list.item(0))
    window._field_widgets[0][1].setValue(0x42)

    window._location_list.setCurrentItem(window._location_list.item(1))

    assert window._current_key == expected_key
    assert backend.written_locations == expected_written
    assert backend.saved_paths == ([window._file_path] if expected_written else [])
    if choice == UnsavedChangesChoice.CANCEL:
        assert window._location_list.currentItem() is window._location_list.item(0)
    script_a = backend._events[0]
    cmd = script_a.get_owned_function(0, 0).body[0].command
    assert bytes(cmd.args[3]) == bytes([expected_byte])


def test_show_location_and_save_survive_transaction_rollback_detaching_nodes(window):
    """If a transaction rolls back on the shared EventScript (e.g. from EventViewer),
    PracticeSaveStateWindow must re-bind live nodes instead of showing stale bytes."""
    window._address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 1, 0xFF, "Test Value"),
    ])
    script, mc_node = build_mem_copy_script(0x7E2603, [0x05])
    backend = StubBackend({0: script}, locations=[(0, "Test Room")])
    window._backend = backend
    window._save_states = {(0, 1): make_save_state(mc_node, location_id=0, location_name="Test Room")}
    window._show_location((0, 1))

    # Roll back a transaction on the shared script so `mc_node` becomes detached
    try:
        with script.transaction():
            raise RuntimeError("abort")
    except RuntimeError:
        pass

    window._field_widgets[0][1].setValue(0x77)
    window._on_save()

    live_bytes = bytes(script.get_owned_function(0, 0).body[0].command.args[3])
    assert live_bytes == bytes([0x77])
    # Display must refresh from the live updated bytes (0x77), not the detached 0x05 node
    assert window._field_widgets[0][1].value() == 0x77


def test_on_save_write_failure_discards_and_warns(window, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox

    window._address_index = build_address_index([
        MemoryFieldDef(0x7E2603, 1, 0xFF, "Test Value"),
    ])
    script, mc_node = build_mem_copy_script(0x7E2603, [0x05])
    backend = StubBackend(
        {0: script},
        locations=[(0, "Test Room")],
        write_error=RuntimeError("ROM full"),
    )
    window._backend = backend
    window._save_states = {(0, 1): make_save_state(mc_node, location_id=0, location_name="Test Room")}
    window._show_location((0, 1))

    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *a, **k: warnings.append(a))

    window._field_widgets[0][1].setValue(0x42)
    window._on_save()

    assert len(warnings) == 1
    assert backend.discarded_locations == [0]
    assert backend.saved_paths == []
    assert "Save failed" in window._status_label.text()
