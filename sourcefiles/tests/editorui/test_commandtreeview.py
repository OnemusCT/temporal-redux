"""Tests for editorui.commandtreeview.CommandTreeView drag-and-drop indicator behavior."""
from __future__ import annotations

from PyQt6.QtCore import QMimeData, QModelIndex, QPointF, Qt
from PyQt6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent

from jetsoftime.eventcommand import EventCommand
from tests.helpers import build_script, make_viewer


def test_command_tree_view_drag_events_and_indicator(qtbot):
    c1, c2 = EventCommand.pause(1), EventCommand.end_cmd()
    ev = build_script([c1, c2, EventCommand.return_cmd()])
    win, _, _ = make_viewer(qtbot, ev)
    win.tree.show()
    win.tree.expandAll()

    obj0 = win.model.index(0, 0, QModelIndex())
    f0 = win.model.index(0, 0, obj0)
    idx0 = win.model.index(0, 0, f0)
    idx1 = win.model.index(1, 0, f0)

    # Unknown mime type rejected
    bad_mime = QMimeData()
    bad_mime.setText("not a command")
    enter_bad = QDragEnterEvent(
        win.tree.visualRect(idx1).center(),
        Qt.DropAction.MoveAction,
        bad_mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.tree.dragEnterEvent(enter_bad)
    assert not enter_bad.isAccepted()

    # Valid command drag accepted
    mime = win.model.mimeData([idx0])
    enter_ok = QDragEnterEvent(
        win.tree.visualRect(idx1).center(),
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.tree.dragEnterEvent(enter_ok)
    assert enter_ok.isAccepted()

    # Hovering over Object node rejects drop and clears indicator
    move_obj = QDragMoveEvent(
        win.tree.visualRect(obj0).center(),
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.tree.dragMoveEvent(move_obj)
    assert not move_obj.isAccepted()
    assert win.tree.drop_indicator_rect is None

    # Hovering over command node accepts drop and sets indicator
    move_ok = QDragMoveEvent(
        win.tree.visualRect(idx1).center(),
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.tree.dragMoveEvent(move_ok)
    assert move_ok.isAccepted()
    assert win.tree.drop_indicator_rect is not None

    # Leaving clears indicator
    win.tree.dragLeaveEvent(QDragLeaveEvent())
    assert win.tree.drop_indicator_rect is None

    # Dropping on idx1 moves c1 after c2 and clears indicator
    drop_ev = QDropEvent(
        QPointF(win.tree.visualRect(idx1).center()),
        Qt.DropAction.MoveAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    win.tree.dropEvent(drop_ev)
    assert drop_ev.isAccepted()
    assert win.tree.drop_indicator_rect is None
    assert win.model.index(0, 0, f0).internalPointer().command == c2
    assert win.model.index(1, 0, f0).internalPointer().command == c1
