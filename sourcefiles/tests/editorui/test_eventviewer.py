"""Consolidated pytest suite for temporalredux.EventViewer:
unsaved-changes guards, selection & menu wiring, editing & object/function
actions, search persistence, shortcuts, save/save-as, and textbox strings."""
from __future__ import annotations

from pathlib import Path

import pytest
from PyQt6.QtCore import QItemSelectionModel, QModelIndex, Qt
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QMessageBox

from editorui.commandgroups import EventCommandSubtype, EventCommandType
from editorui.commanditem import process_script
from editorui.menus.GotoMenu import GotoMenu
from editorui.menus.TextboxMenu import TextboxMenu
from editorui.menus.UnassignedMenu import UnassignedMenu
from editorui.unsavedchanges import UnsavedChangesChoice
from eventast import (
    EmptySlot,
    EventScript,
    FunctionLink,
    OwnedFunction,
    RawOffsetLinkTarget,
)
from jetsoftime.ctstrings import CTString
from jetsoftime.eventcommand import EventCommand, Operation
import temporalredux
from tests.helpers import build_script, make_viewer


def _f0(win: temporalredux.EventViewer) -> QModelIndex:
    return win.model.index(0, 0, win.model.index(0, 0, QModelIndex()))


# ------------------------------------------------------------------ #
# Unsaved-Changes Guards (Location Switch, Close, Open)              #
# ------------------------------------------------------------------ #

class TestUnsavedChangesGuards:
    def test_switching_with_no_edits_does_not_prompt(self, qtbot, monkeypatch):
        win, _, _ = make_viewer(qtbot, {0: EventScript(), 1: EventScript()})

        def _fail(*_a, **_k):
            raise AssertionError("prompt_unsaved_changes should not be called with no pending edits")

        monkeypatch.setattr(temporalredux, 'prompt_unsaved_changes', _fail)
        win.location_selector.setCurrentIndex(1)
        assert win._active_location_id == 1

    @pytest.mark.parametrize(
        "choice,expected_loc,expected_written,expected_discarded,expected_saved",
        [
            (UnsavedChangesChoice.SAVE, 1, [0], [], True),
            (UnsavedChangesChoice.DISCARD, 1, [], [0], False),
            (UnsavedChangesChoice.CANCEL, 0, [], [], False),
        ],
        ids=["save", "discard", "cancel"],
    )
    def test_switching_with_pending_edits_handles_choice(
        self, qtbot, monkeypatch, choice, expected_loc, expected_written, expected_discarded, expected_saved
    ):
        win, backend, _ = make_viewer(qtbot, {0: EventScript(), 1: EventScript()})
        monkeypatch.setattr(temporalredux, 'prompt_unsaved_changes', lambda *a, **k: choice)
        backend.modified_locations.add(0)

        win.location_selector.setCurrentIndex(1)

        assert win._active_location_id == expected_loc
        assert win.location_selector.currentIndex() == expected_loc
        assert backend.written_locations == expected_written
        assert backend.discarded_locations == expected_discarded
        assert backend.saved_paths == ([win.state.file] if expected_saved else [])

    def test_read_only_backend_never_prompts(self, qtbot, monkeypatch):
        win, backend, _ = make_viewer(qtbot, {0: EventScript(), 1: EventScript()}, read_only=True)

        def _fail(*_a, **_k):
            raise AssertionError("prompt_unsaved_changes should not fire for a read-only backend")

        monkeypatch.setattr(temporalredux, 'prompt_unsaved_changes', _fail)
        backend.modified_locations.add(0)
        win.location_selector.setCurrentIndex(1)
        assert win._active_location_id == 1

    def test_close_event_prompts_unsaved_changes_and_cancel_ignores_close(self, qtbot, monkeypatch):
        ev = build_script([EventCommand.return_cmd()])
        win, backend, _ = make_viewer(qtbot, {0: ev})
        backend.modified_locations.add(0)

        monkeypatch.setattr(temporalredux, 'prompt_unsaved_changes', lambda *a, **k: UnsavedChangesChoice.CANCEL)
        close_ev = QCloseEvent()
        win.closeEvent(close_ev)
        assert not close_ev.isAccepted()
        assert backend.written_locations == []

        monkeypatch.setattr(temporalredux, 'prompt_unsaved_changes', lambda *a, **k: UnsavedChangesChoice.SAVE)
        close_ev2 = QCloseEvent()
        win.closeEvent(close_ev2)
        assert close_ev2.isAccepted()
        assert backend.written_locations == [0]

    def test_on_open_prompts_unsaved_changes_and_cancel_aborts(self, qtbot, monkeypatch):
        ev = build_script([EventCommand.return_cmd()])
        win, backend, _ = make_viewer(qtbot, {0: ev})
        backend.modified_locations.add(0)

        loaded = []
        monkeypatch.setattr(win, 'load_state', lambda p: loaded.append(p))
        monkeypatch.setattr(temporalredux, '_open_file_or_directory', lambda *a: Path("other.smc"))
        monkeypatch.setattr(temporalredux, 'prompt_unsaved_changes', lambda *a, **k: UnsavedChangesChoice.CANCEL)

        win.on_open()
        assert loaded == []


# ------------------------------------------------------------------ #
# Selection States, Dropdown Wiring, Menu Placement & Validation     #
# ------------------------------------------------------------------ #

class TestSelectionAndMenus:
    def test_selection_states_empty_and_multi(self, qtbot):
        ev = build_script([EventCommand.script_speed(1), EventCommand.pause(1), EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        f0 = _f0(win)

        win.tree.selectionModel().clearSelection()
        assert not win.update_button.isEnabled()
        assert not win.insert_button.isEnabled()
        assert not win.delete_button.isEnabled()
        assert not win.new_command_button.isEnabled()
        assert win.command_label.text() == ""

        for row in (0, 1):
            win.tree.selectionModel().select(
                win.model.index(row, 0, f0),
                QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
            )
        assert win.delete_button.isEnabled()
        assert not win.update_button.isEnabled()
        assert not win.insert_button.isEnabled()
        assert not win.new_command_button.isEnabled()
        assert isinstance(win.command_menu, UnassignedMenu)
        assert "Multiple commands selected:" in win.command_label.text()

    def test_selecting_non_command_after_command_disables_update_and_insert(self, qtbot):
        ev = build_script([EventCommand.pause(1), EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        obj0 = win.model.index(0, 0, QModelIndex())
        f0 = win.model.index(0, 0, obj0)
        cmd0 = win.model.index(0, 0, f0)

        win.tree.setCurrentIndex(cmd0)
        assert win.update_button.isEnabled() and win.insert_button.isEnabled()

        win.tree.setCurrentIndex(f0)
        assert not win.update_button.isEnabled()
        assert not win.insert_button.isEnabled()
        assert not win.delete_button.isEnabled()

        win.tree.setCurrentIndex(obj0)
        assert not win.update_button.isEnabled()
        assert not win.insert_button.isEnabled()
        assert win.delete_button.isEnabled()

    def test_group_dropdown_unassigned_and_unknown_switch_to_unassigned_menu(self, qtbot):
        ev = build_script([EventCommand.pause(1), EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        win.tree.setCurrentIndex(win.model.index(0, 0, _f0(win)))
        assert not isinstance(win.command_menu, UnassignedMenu)

        win.command_group_selector.setCurrentIndex(
            win.command_group_selector.findData(EventCommandType.UNASSIGNED)
        )
        assert win.command_subgroup_selector.count() == 0
        assert isinstance(win.command_menu, UnassignedMenu)

        win.command_group_selector.setCurrentIndex(
            win.command_group_selector.findData(EventCommandType.UNKNOWN)
        )
        assert win.command_subgroup_selector.count() == 2
        assert isinstance(win.command_menu, UnassignedMenu)

    def test_selecting_commands_does_not_leak_subgroup_connections(self, qtbot):
        c_pause = EventCommand.pause(1)
        c_cmp = EventCommand.if_mem_op_value(0x7F0200, 0, 1, 1, 1)
        ev = build_script([c_pause, c_cmp, EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        f0 = _f0(win)

        for _ in range(5):
            win.tree.setCurrentIndex(win.model.index(0, 0, f0))
            win.tree.setCurrentIndex(win.model.index(1, 0, f0))

        calls = []
        orig_update = win.update_command_menu

        def spy_update(menu):
            calls.append(menu)
            return orig_update(menu)

        win.update_command_menu = spy_update
        drawn_idx = win.command_subgroup_selector.findText(EventCommandSubtype.CHECK_DRAWN.value)
        assert drawn_idx != -1
        assert win.command_subgroup_selector.itemData(drawn_idx) == EventCommandSubtype.CHECK_DRAWN
        win.command_subgroup_selector.setCurrentIndex(drawn_idx)
        assert len(calls) == 1
        assert type(win.command_menu).__name__ == "CheckDrawnMenu"

    def test_update_command_menu_places_widget_below_subgroup_selector(self, qtbot):
        ev = build_script([EventCommand.pause(1), EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        win.tree.setCurrentIndex(win.model.index(0, 0, _f0(win)))

        sub_pos = win.command_layout.indexOf(win.command_subgroup_selector)
        menu_pos = win.command_layout.indexOf(win.command_menu_widget)
        assert menu_pos > sub_pos

    def test_switching_dropdown_to_goto_sets_current_command_address(self, qtbot):
        c0, c1, c2 = EventCommand.script_speed(1), EventCommand.pause(1), EventCommand.return_cmd()
        ev = build_script([c0, c1, c2])
        win, _, _ = make_viewer(qtbot, ev)
        win.tree.setCurrentIndex(win.model.index(1, 0, _f0(win)))  # select c1

        goto_grp = win.command_group_selector.findData(EventCommandType.GOTO)
        assert goto_grp != -1
        win.command_group_selector.setCurrentIndex(goto_grp)

        expected_addr = ev.layout().slot_ptr[(0, 0)] + len(c0)
        assert isinstance(win.command_menu, GotoMenu)
        assert win.command_menu._current_address == expected_addr

    def test_on_update_command_validates_and_marks_invalid_field(self, qtbot):
        ev = build_script([EventCommand.check_gold(0x100, 1), EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        win.tree.setCurrentIndex(win.model.index(0, 0, _f0(win)))
        win.command_menu.amount.setText("ZZZZ")

        snapshot = bytes(ev.to_packet_bytes())
        win.on_update_command()
        assert bytes(ev.to_packet_bytes()) == snapshot
        assert win.command_menu.amount.toolTip() != ""

    def test_update_same_opcode_refreshes_label_and_opcode_change_preserves_expansion(self, qtbot):
        body = EventCommand.script_speed(1)
        if_cmd = EventCommand.if_mem_op_value(0x7F0200, Operation.EQUALS, 1, 1, len(body) + 1)
        ev = build_script([if_cmd, body, EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        win.tree.expandAll()

        f0 = _f0(win)
        if_idx = win.model.index(0, 0, f0)
        win.tree.setCurrentIndex(if_idx)
        assert win.tree.isExpanded(if_idx)

        # Same-opcode update refreshes command_label (displays new value 0x05)
        win.command_menu.value.set_value(5)
        win.on_update_command()
        assert "05" in win.command_label.text() or "[0, 5," in win.command_label.text()

        # Different-opcode update (1-byte 0x12 -> 2-byte 0x13) keeps node expanded & selected
        win.command_menu.width_2byte.setChecked(True)
        win.on_update_command()
        new_if_idx = win.model.index(0, 0, f0)
        expected_2byte_opcode = EventCommand.if_mem_op_value(0x7F0200, Operation.EQUALS, 5, 2, 0).command
        assert new_if_idx.internalPointer().command.command == expected_2byte_opcode
        assert win.tree.isExpanded(new_if_idx)
        assert win.tree.currentIndex() == new_if_idx


# ------------------------------------------------------------------ #
# Editing, Insert/New-Command, Object & Function Context Actions     #
# ------------------------------------------------------------------ #

class TestEditingAndObjectActions:
    def test_viewer_copy_cut_paste_delete_and_logging(self, qtbot):
        c1, c2 = EventCommand.script_speed(1), EventCommand.pause(1)
        ev = build_script([c1, c2, EventCommand.return_cmd()])
        win, _, log = make_viewer(qtbot, ev)
        f0 = _f0(win)

        win.tree.setCurrentIndex(win.model.index(0, 0, f0))
        win.on_copy()
        assert any(name == "log_copy" for name, _ in log.events)

        win.tree.setCurrentIndex(win.model.index(1, 0, f0))
        win.on_paste()
        assert any(name == "log_paste" for name, _ in log.events)
        assert win.model.rowCount(f0) == 4

        # Delete logs log_command_delete
        log.events.clear()
        win.tree.setCurrentIndex(win.model.index(2, 0, f0))
        win.on_delete_pressed()
        assert win.model.rowCount(f0) == 3
        assert any(name == "log_command_delete" for name, _ in log.events)

        # Cut also logs log_command_delete and removes source before paste
        log.events.clear()
        win.tree.setCurrentIndex(win.model.index(0, 0, f0))
        win.on_cut()
        assert win.model.rowCount(f0) == 2
        assert any(name == "log_command_delete" for name, _ in log.events)

        win.tree.setCurrentIndex(win.model.index(0, 0, f0))
        win.on_paste()
        assert win.model.rowCount(f0) == 3
        assert win.model.index(0, 0, f0).internalPointer().command == c2
        assert win.model.index(1, 0, f0).internalPointer().command == c1

    def test_on_insert_pressed_on_empty_conditional_inserts_as_first_child(self, qtbot):
        ev = build_script([EventCommand.if_has_item(1, 1), EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        f0 = _f0(win)

        win.tree.setCurrentIndex(win.model.index(0, 0, f0))
        win.on_insert_pressed()

        new_if_idx = win.model.index(0, 0, f0)
        assert win.model.rowCount(new_if_idx) == 1
        assert new_if_idx.internalPointer().command.args[-1] == 2

    def test_on_insert_pressed_at_last_command_of_func0_stays_in_func0(self, qtbot):
        f1_cmd = EventCommand.script_speed(9)
        ev = build_script([{0: [EventCommand.script_speed(1)], 1: [f1_cmd, EventCommand.return_cmd()]}])
        win, _, _ = make_viewer(qtbot, ev)
        obj0 = win.model.index(0, 0, QModelIndex())
        f0 = win.model.index(0, 0, obj0)

        win.tree.setCurrentIndex(win.model.index(0, 0, f0))
        win.on_insert_pressed()

        assert win.model.rowCount(win.model.index(0, 0, obj0)) == 2
        assert win.model.index(0, 0, win.model.index(1, 0, obj0)).internalPointer().command == f1_cmd

    def test_on_new_command_pressed_uses_func_id_and_blocks_linked_functions(self, qtbot):
        c_start, c_f01, ret = EventCommand.script_speed(0), EventCommand.script_speed(2), EventCommand.return_cmd()
        ev = build_script([{0: [c_start, ret], 4: [c_f01, ret]}])
        # Mark Object 0 slot 3 as an unresolved link (0x0000), so process_script
        # hides slot 3 and places Function 01 (slot 4) at tree row 3.
        ev.objects[0].slots[3] = FunctionLink(RawOffsetLinkTarget(0x0000))
        ev.mark_dirty()

        win, _, _ = make_viewer(qtbot, ev)
        obj0 = win.model.index(0, 0, QModelIndex())

        act_link_idx = win.model.index(1, 0, obj0)
        assert act_link_idx.internalPointer().is_link
        win.tree.setCurrentIndex(act_link_idx)
        assert not win.new_command_button.isEnabled()
        snap = bytes(ev.to_packet_bytes())
        win.on_new_command_pressed()
        assert bytes(ev.to_packet_bytes()) == snap

        f01_idx = win.model.index(3, 0, obj0)
        assert f01_idx.internalPointer().func_id == 4
        win.tree.setCurrentIndex(f01_idx)
        win.on_new_command_pressed()
        f4_cmds = [ev.materialize_command(s) for s in ev.get_owned_function(0, 4).body]
        assert f4_cmds == [ret, c_f01, ret]

    def test_viewer_new_object_init_add_remove_and_link_actions(self, qtbot):
        ret = EventCommand.return_cmd()
        ev = build_script([
            {0: [EventCommand.pause(1), ret]},
            {0: [EventCommand.script_speed(2), ret]},
        ])
        win, _, _ = make_viewer(qtbot, ev)

        # New Object appends Object 2 with an editable Startup/Idle (not a link)
        win.on_new_object_pressed()
        assert ev.num_objects == 3
        assert win.model.rowCount(QModelIndex()) == 3
        new_obj = process_script(ev)[2]
        assert not new_obj.children[0].is_link
        assert [c.command for c in new_obj.children[0].children] == [ret]

        # Initialize empty Activate (slot 1) on Object 0
        assert process_script(ev)[0].children[1].is_link
        win.on_init_function_pressed(0, 1)
        assert not process_script(ev)[0].children[1].is_link
        assert isinstance(ev.get_slot(0, 1), OwnedFunction)
        assert [ev.materialize_command(s) for s in ev.get_owned_function(0, 1).body] == [ret]

        # Add arbitrary function (slot 3) -> remove -> slot 3 empty again
        win.on_add_function_pressed(0)
        assert isinstance(ev.get_slot(0, 3), OwnedFunction)
        win.on_remove_function_pressed(0, 3)
        assert isinstance(ev.get_slot(0, 3), EmptySlot)

        # Convert Obj 0 Activate to link -> break link via viewer
        win.model.convert_to_link(0, 1, 1, 0)
        assert isinstance(ev.get_slot(0, 1), FunctionLink)
        assert ev.resolve_slot_target(0, 1) == (1, 0)
        win.on_break_link_pressed(0, 1)
        assert isinstance(ev.get_slot(0, 1), EmptySlot)

    def test_link_target_dialog_lists_only_owned_functions(self, qtbot):
        ret = EventCommand.return_cmd()
        ev = build_script([
            {0: [ret], 1: [ret]},
            {0: [ret]},
        ])
        dlg = temporalredux._LinkTargetDialog(ev, source_obj_id=0, source_func_id=1)
        qtbot.addWidget(dlg)
        assert dlg._targets == [(0, 0), (1, 0)]
        assert dlg.selected_target() == (0, 0)

    def test_deleting_only_command_shows_error_without_crashing(self, qtbot):
        ev = build_script([EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)
        f0 = _f0(win)
        win.tree.setCurrentIndex(win.model.index(0, 0, f0))
        win.on_delete_pressed()
        assert win.model.rowCount(f0) == 1
        assert "empty" in win.command_label.text().lower()

    def test_new_object_button_enforces_0x40_limit(self, qtbot):
        max_snes_objects = 0x40  # 64-object hardware/script ceiling
        ret = EventCommand.return_cmd()
        ev = build_script([{0: [ret]} for _ in range(max_snes_objects)])
        win, _, _ = make_viewer(qtbot, ev)
        win.on_new_object_pressed()
        assert ev.num_objects == max_snes_objects
        assert "0x40" in win.command_label.text()


# ------------------------------------------------------------------ #
# Search, Shortcuts, Save/Save-As, and Textbox String Safety         #
# ------------------------------------------------------------------ #

class TestSearchShortcutsSaveAndStrings:
    def test_search_next_survives_model_mutation_without_dangling_index(self, qtbot):
        c0, c1 = EventCommand.script_speed(1), EventCommand.script_speed(2)
        ev = build_script([c0, c1, EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)

        win.search_box.setText("Speed")
        assert len(win._search_results) == 2

        win.model.delete_command(win.model.index(0, 0, _f0(win)))
        win._on_search_next()
        assert win.search_label.text() == "1 / 1"
        cur = win.tree.currentIndex()
        assert cur.isValid() and cur.internalPointer().command == c1

    def test_edit_shortcuts_are_not_window_global(self, qtbot):
        """Cut/Copy/Paste actions must not have WindowShortcut context that steals
        Ctrl+C/X/V from QLineEdit / QPlainTextEdit widgets."""
        ev = build_script([EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, ev)

        edit_menu = next(a.menu() for a in win.menuBar().actions() if a.text() == "Edit")
        for act in edit_menu.actions():
            assert act.shortcutContext() != Qt.ShortcutContext.WindowShortcut

    def test_creating_textbox_from_non_textbox_does_not_wipe_existing_string(self, qtbot):
        s0 = CTString.from_ascii("Keep me!{null}")
        s0.compress()
        ev = build_script([EventCommand.return_cmd()], strings=[s0])
        win, backend, _ = make_viewer(qtbot, ev)

        win.tree.setCurrentIndex(win.model.index(0, 0, _f0(win)))
        win.command_group_selector.setCurrentIndex(
            win.command_group_selector.findData(EventCommandType.TEXT)
        )
        win.command_subgroup_selector.setCurrentIndex(
            win.command_subgroup_selector.findData(EventCommandSubtype.TEXTBOX)
        )
        assert isinstance(win.command_menu, TextboxMenu)

        win.command_menu.string_id.setText("00")
        win.on_update_command()

        assert backend.modified_strings == []
        assert CTString.ct_bytes_to_ascii(bytes(ev.strings[0])) == "Keep me!{null}"

    def test_editing_textbox_string_refreshes_tree_preserving_expansion(self, qtbot):
        s0 = CTString.from_ascii("Old text{null}")
        s0.compress()
        tb = EventCommand.text_box(0)
        if_cmd = EventCommand.if_has_item(item_id=1, jump_bytes=len(tb) + 1)
        ev = build_script([if_cmd, tb, EventCommand.return_cmd()], strings=[s0])
        win, backend, _ = make_viewer(qtbot, ev)
        win.tree.expandAll()

        if_idx = win.model.index(0, 0, _f0(win))
        tb_idx = win.model.index(0, 0, if_idx)
        win.tree.setCurrentIndex(tb_idx)
        assert win.tree.isExpanded(if_idx)
        assert isinstance(win.command_menu, TextboxMenu)

        win.command_menu._string_content.setPlainText("New text{null}")
        win.on_update_command()

        assert backend.modified_strings == [(0, 0, "New text{null}")]
        assert win.tree.isExpanded(if_idx)
        assert win.tree.currentIndex() == tb_idx
        assert "New text" in tb_idx.internalPointer().name

    def test_save_read_only_and_write_error_handling(self, qtbot, monkeypatch, tmp_path):
        ev = build_script([EventCommand.return_cmd()])

        ro_win, ro_backend, _ = make_viewer(qtbot, ev, read_only=True)
        ro_win.on_save()
        assert ro_backend.written_locations == []
        assert ro_backend.saved_paths == []

        win, backend, _ = make_viewer(qtbot, ev)
        backend.write_error = RuntimeError("disk full")
        warnings = []
        monkeypatch.setattr(QMessageBox, 'warning', lambda *a, **k: warnings.append(a))
        assert win._save_location(0, dest=tmp_path / "other.smc") is False
        assert len(warnings) == 1
        assert win.state.file == Path("test.smc")

    def test_save_as_updates_state_file(self, qtbot, monkeypatch, tmp_path):
        ev = build_script([EventCommand.return_cmd()])
        win, backend, _ = make_viewer(qtbot, ev)

        dest = tmp_path / "new.smc"
        monkeypatch.setattr(temporalredux.QFileDialog, 'getSaveFileName', lambda *a, **k: (str(dest), ""))
        win.on_save_as()
        assert win.state.file == dest
        assert backend.saved_paths == [dest]

    def test_location_selector_appends_hex_location_id(self, qtbot):
        ev = build_script([EventCommand.return_cmd()])
        win, _, _ = make_viewer(qtbot, {0x001: ev, 0x10F: ev})
        labels = [win.location_selector.itemText(i) for i in range(win.location_selector.count())]
        assert labels == ["Loc 1 (0x001)", "Loc 271 (0x10F)"]

    def test_add_function_selects_filled_gap_and_context_menu_hides_remove_on_linked_arb(self, qtbot, monkeypatch):
        from PyQt6.QtWidgets import QMenu

        ret = EventCommand.return_cmd()
        ev = build_script([
            {0: [ret], 4: [EventCommand.pause(1), ret]},
            {0: [ret]},
        ])
        # Slot 3 is empty, slot 4 is Function 01; adding a function fills slot 3 (Function 00)
        win, _, _ = make_viewer(qtbot, ev)
        win.on_add_function_pressed(0)
        cur = win.tree.currentIndex().internalPointer()
        assert cur.func_id == 3

        # Link slot 5 (Function 02) -> Obj 1 Startup, and inspect context menu actions on it
        win.model.convert_to_link(0, 5, 1, 0)
        obj0 = win.model.index(0, 0, QModelIndex())
        linked_arb_idx = next(
            win.model.index(r, 0, obj0)
            for r in range(win.model.rowCount(obj0))
            if win.model.index(r, 0, obj0).internalPointer().func_id == 5
        )
        assert linked_arb_idx.internalPointer().is_link

        captured_actions: list[str] = []
        monkeypatch.setattr(
            QMenu,
            "exec",
            lambda self_menu, *_a, **_k: captured_actions.extend(a.text() for a in self_menu.actions()),
        )
        win.tree.expandAll()
        rect = win.tree.visualRect(linked_arb_idx)
        win._on_tree_context_menu(rect.center())
        assert "Remove Function" not in captured_actions
        assert "Initialize Function" in captured_actions
        assert "Break Link" in captured_actions

    def test_paste_onto_invalid_target_does_not_log_paste_and_drop_error_updates_label(self, qtbot):
        ret = EventCommand.return_cmd()
        ev = build_script([{0: [ret], 1: [EventCommand.pause(1), ret]}])
        win, _, log = make_viewer(qtbot, ev)
        obj0 = win.model.index(0, 0, QModelIndex())
        f0 = win.model.index(0, 0, obj0)
        f1 = win.model.index(1, 0, obj0)

        win.tree.setCurrentIndex(win.model.index(0, 0, f0))
        win.on_copy()
        # Paste onto Object 0 node (invalid target -> no-op) must not log command_paste
        win.tree.setCurrentIndex(obj0)
        win.on_paste()
        assert not any(name == "log_paste" for name, _ in log.events)

        # Dragging sole Return out of Startup into Activate emits editError -> command_label
        mime = win.model.mimeData([win.model.index(0, 0, f0)])
        assert win.model.dropMimeData(mime, Qt.DropAction.MoveAction, -1, 0, f1) is False
        assert "empty" in win.command_label.text().lower()
