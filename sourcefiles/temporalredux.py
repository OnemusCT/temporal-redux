from __future__ import annotations
import sys
from pathlib import Path
# Ensure sourcefiles/ is on sys.path
sys.path.insert(0, str(Path(__file__).parent))

from typing import Optional
from dataclasses import dataclass
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget,
    QComboBox, QCompleter, QPushButton, QLabel, QGridLayout,
    QVBoxLayout, QHBoxLayout, QFileDialog, QDialog, QLineEdit, QMenu,
    QListWidget, QDialogButtonBox, QMessageBox
)
from PyQt6.QtCore import Qt, QModelIndex, QPersistentModelIndex, QPoint, pyqtSlot
from PyQt6.QtGui import QShortcut, QKeySequence

from gamebackend import GameBackend, SnesBackend
from pcbackend import PcBackend
from jetsoftime.eventcommand import EventCommand, event_commands
from jetsoftime.eventfunction import EventFunction as EF
from editorui.commandgroups import event_command_groupings, EventCommandType, EventCommandSubtype
import editorui.commandmenus as cm
from editorui.commanditemmodel import CommandModel
from editorui.commandtreeview import CommandTreeView
from editorui.commanditem import CommandItem, process_script
from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.UnassignedMenu import UnassignedMenu
from editorui.activitylog import ActivityLog
from editorui.unsavedchanges import UnsavedChangesChoice, prompt_unsaved_changes


class _LinkTargetDialog(QDialog):
    '''Dialog for selecting a link target function from the current script.'''

    def __init__(self, script, source_obj_id: int, source_func_id: int, parent=None):
        super().__init__(parent)
        from editorui.commanditem import _get_function_name
        self.setWindowTitle("Select Link Target")
        self.setMinimumWidth(300)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Link to which function?"))

        self._list = QListWidget()
        self._targets: list[tuple[int, int]] = []

        for obj_id in range(script.num_objects):
            for func_id in range(16):
                if (obj_id, func_id) == (source_obj_id, source_func_id):
                    continue
                if not script._function_is_real(obj_id, func_id):
                    continue
                label = f"Obj {obj_id:02X} {_get_function_name(func_id)}"
                self._list.addItem(label)
                self._targets.append((obj_id, func_id))

        if self._list.count() > 0:
            self._list.setCurrentRow(0)
        layout.addWidget(self._list)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_target(self) -> tuple[int, int] | None:
        row = self._list.currentRow()
        if row < 0 or row >= len(self._targets):
            return None
        return self._targets[row]


def _open_file_or_directory(parent=None) -> Optional[Path]:
    """
    Show a small dialog letting the user pick either a file (SNES ROM /
    resources.bin) or an extracted PC data directory.  Returns the chosen
    Path, or None if the dialog was canceled.
    """
    dialog = QDialog(parent)
    dialog.setWindowTitle("Open")
    dialog.setMinimumWidth(340)
    result: Optional[Path] = None

    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("Open a Chrono Trigger file or extracted PC data directory:"))

    btn_file = QPushButton("Open File  (ROM / resources.bin)…")
    btn_dir  = QPushButton("Open Directory  (extracted PC data)…")
    btn_cancel = QPushButton("Cancel")

    layout.addWidget(btn_file)
    layout.addWidget(btn_dir)
    layout.addWidget(btn_cancel)

    def pick_file():
        nonlocal result
        filename, _ = QFileDialog.getOpenFileName(
            dialog,
            "Open File",
            "",
            "Chrono Trigger Files (*.smc *.sfc *.bin)"
            ";;SNES ROM Files (*.smc *.sfc)"
            ";;PC Archive (*.bin)"
            ";;All Files (*.*)",
        )
        if filename:
            result = Path(filename)
            dialog.accept()

    def pick_dir():
        nonlocal result
        directory = QFileDialog.getExistingDirectory(dialog, "Open PC Data Directory")
        if directory:
            result = Path(directory)
            dialog.accept()

    btn_file.clicked.connect(pick_file)
    btn_dir.clicked.connect(pick_dir)
    btn_cancel.clicked.connect(dialog.reject)

    dialog.exec()
    return result


def detect_backend(path: Path) -> GameBackend:
    """
    Detect the correct backend for a given path.

    - .smc / .sfc  -> SnesBackend
    - .bin         -> PcBackend (resources.bin archive)
    - directory    -> PcBackend (extracted PC data directory)
    """
    if path.is_dir():
        return PcBackend(path)
    suffix = path.suffix.lower()
    if suffix in ('.smc', '.sfc'):
        return SnesBackend.from_path(path)
    if suffix == '.bin':
        return PcBackend(path)
    raise ValueError(f"Unrecognised file type: {path}")


@dataclass
class ViewerState:
    """Holds the current state of the viewer"""
    backend: Optional[GameBackend] = None
    file: Optional[Path] = None

class EventViewer(QMainWindow):
    def __init__(self, rom_path: Path):
        super().__init__()
        backend = detect_backend(rom_path)

        self.state = ViewerState(
            file=rom_path,
            backend=backend,
        )
        self._log = ActivityLog()
        self._log.log_file_open(str(rom_path))
        self.setWindowFlags(Qt.WindowType.Window)
        # The location currently shown in the tree -- distinct from
        # location_selector.currentData(), which by the time
        # on_location_changed() fires already reflects the *new* selection.
        # Used to know which location to check/save/discard on the way out.
        self._active_location_id: Optional[int] = None
        self.setup_ui()
        self.model.set_log(self._log)
        self.on_location_changed(0)
        self._clipboard_data = None
        self._differ_window = None
        self._practice_state_window = None

    def _has_unsaved_active_location(self) -> bool:
        return (
            self._active_location_id is not None
            and not self.state.backend.is_read_only
            and self.state.backend.is_script_modified(self._active_location_id)
        )

    def _confirm_leave_active_location(self) -> bool:
        """If the active location has unsaved edits, prompt Save/Discard/Cancel.
        Returns True if it is safe to leave, False if the user cancelled or Save failed."""
        if not self._has_unsaved_active_location():
            return True
        active_idx = self._active_location_index()
        active_name = self.location_selector.itemText(active_idx) if active_idx >= 0 else str(self._active_location_id)
        choice = prompt_unsaved_changes(self, active_name)
        if choice == UnsavedChangesChoice.CANCEL:
            return False
        if choice == UnsavedChangesChoice.SAVE:
            return self._save_location(self._active_location_id)
        self.state.backend.discard_script_changes(self._active_location_id)
        return True

    def closeEvent(self, event):
        if not self._confirm_leave_active_location():
            event.ignore()
            return
        self._log.close()
        super().closeEvent(event)

    def load_state(self, rom_path: Path):
        try:
            backend = detect_backend(rom_path)
        except ValueError as e:
            print(f"Error loading file: {e}")
            return

        self.state = ViewerState(
            file=rom_path,
            backend=backend,
        )
        self._log.log_file_open(str(rom_path))
        # A new file entirely replaces the backend any pending edits belonged
        # to, so there's nothing left for on_location_changed() to guard.
        self._active_location_id = None
        self.model.set_backend(backend)
        self._populate_location_selector()
        self.on_location_changed(0)
        if self._practice_state_window is not None:
            self._practice_state_window.set_backend(backend, rom_path)

    def create_menu_bar(self):
        """Create the main menu bar with File and Edit menus"""
        menubar = self.menuBar()

        file_menu = menubar.addMenu("File")

        open_action = file_menu.addAction("Open…")
        open_action.triggered.connect(self.on_open)

        save_action = file_menu.addAction("Save")
        save_action.triggered.connect(self.on_save)

        save_as_action = file_menu.addAction("Save As")
        save_as_action.triggered.connect(self.on_save_as)

        edit_menu = menubar.addMenu("Edit")

        self._cut_action = edit_menu.addAction("Cut")
        self._cut_action.setShortcut("Ctrl+X")
        self._cut_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._cut_action.triggered.connect(self.on_cut)

        self._copy_action = edit_menu.addAction("Copy")
        self._copy_action.setShortcut("Ctrl+C")
        self._copy_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._copy_action.triggered.connect(self.on_copy)

        self._paste_action = edit_menu.addAction("Paste")
        self._paste_action.setShortcut("Ctrl+V")
        self._paste_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._paste_action.triggered.connect(self.on_paste)

        tools_menu = menubar.addMenu("Tools")

        differ_action = tools_menu.addAction("Event Differ…")
        differ_action.triggered.connect(self.on_open_differ)

        practice_state_action = tools_menu.addAction("Practice Save States…")
        practice_state_action.triggered.connect(self.on_open_practice_states)

    def on_open(self):
        """Handle Open menu action (SNES ROM, resources.bin, or extracted directory)"""
        if not self._confirm_leave_active_location():
            return
        path = _open_file_or_directory(self)
        if path:
            self.load_state(path)

    def on_open_differ(self):
        """Open the Event Differ window."""
        from editorui.diffwindow import DiffWindow

        def open_callback():
            path = _open_file_or_directory(self._differ_window)
            if path is None:
                return None
            try:
                backend = detect_backend(path)
            except ValueError as e:
                print(f"Error loading file: {e}")
                return None
            return backend, path

        if self._differ_window is None:
            self._differ_window = DiffWindow(open_callback, self)
            self._differ_window.load_left(self.state.backend, self.state.file)
        self._differ_window.show()
        self._differ_window.raise_()
        self._differ_window.activateWindow()

    def on_open_practice_states(self):
        """Open the Practice Save State editor window."""
        from editorui.practicestatewindow import PracticeSaveStateWindow

        if self._practice_state_window is None:
            self._practice_state_window = PracticeSaveStateWindow(
                self.state.backend, self._log, self.state.file, self
            )
        else:
            self._practice_state_window.set_backend(self.state.backend, self.state.file)
        self._practice_state_window.show()
        self._practice_state_window.raise_()
        self._practice_state_window.activateWindow()

    def on_save(self):
        """Handle Save menu action"""
        if self.state.backend.is_read_only:
            print("Save not supported for this file type.")
            return
        self._save_location(self.location_selector.currentData())

    def _save_location(self, location_id: int, dest: Optional[Path] = None) -> bool:
        """Write location_id's script into the rom and to disk. Returns
        whether the save actually happened -- False if the tree/script
        consistency check or write failed, in which case nothing was written."""
        is_match, discrepancies = self.compare_tree_with_script(location_id)
        if not is_match:
            print("Tree discrepancies found:")
            for d in discrepancies:
                print(f"- {d}")
            print("Save cancelled")
            QMessageBox.warning(
                self,
                "Save Cancelled",
                "Tree view does not match script data; save cancelled.\n"
                + "\n".join(discrepancies[:10]),
            )
            return False
        target_path = dest if dest is not None else self.state.file
        try:
            self.state.backend.write_script(location_id)
            self.model.change_location(location_id)
            self.tree.expandAll()
            self.state.backend.save_to_file(target_path)
        except Exception as e:
            QMessageBox.warning(self, "Save Failed", str(e))
            return False
        if dest is not None:
            self.state.file = dest
        self._log.log_file_save(str(target_path))
        return True

    def on_save_as(self):
        """Handle Save As menu action"""
        if self.state.backend.is_read_only:
            print("Save not supported for this file type.")
            return
        if self.state.backend.platform == 'pc':
            dest = QFileDialog.getExistingDirectory(self, "Save As (choose destination directory)")
        else:
            dest, _ = QFileDialog.getSaveFileName(
                self,
                "Save As",
                "",
                "SNES ROM Files (*.smc *.sfc);;All Files (*.*)"
            )
        if dest:
            location_id = self.location_selector.currentData()
            self._save_location(location_id, dest=Path(dest))

    def _selected_col0_indexes(self) -> list[QModelIndex]:
        """Return unique column-0 indexes for the current tree selection."""
        return [
            index for index in self.tree.selectionModel().selectedIndexes()
            if index.column() == 0
        ]

    def _update_command_label(self, command: EventCommand) -> None:
        command_info = [
            str(command),
            command.desc,
            str(command.args),
            str(command.arg_descs),
        ]
        self.command_label.setText('\n'.join(command_info))

    def _populate_subgroups(self, command_type: EventCommandType) -> None:
        self.command_subgroup_selector.blockSignals(True)
        try:
            self.command_subgroup_selector.clear()
            for subtype in event_command_groupings.get(command_type, ()):
                self.command_subgroup_selector.addItem(subtype.value, subtype)
        finally:
            self.command_subgroup_selector.blockSignals(False)

    def on_copy(self):
        """Handle Copy menu action"""
        selected_indexes = self._selected_col0_indexes()
        if not selected_indexes:
            return
            
        self._clipboard_data = self.model.copy_items(selected_indexes)
        self._log.log_copy(
            self.location_selector.currentData(),
            [ActivityLog._cmd_dict(item.command) for item, _ in self._clipboard_data],
        )

    def on_cut(self):
        """Handle Cut menu action"""
        selected_indexes = self._selected_col0_indexes()
        if not selected_indexes:
            return
            
        self._clipboard_data = self.model.cut_items(selected_indexes)

    def on_paste(self):
        """Handle Paste menu action"""
        if not self._clipboard_data:
            return
            
        # Get current selection as paste target
        current_index = self.tree.currentIndex()
        if not current_index.isValid():
            return
            
        target_item = current_index.internalPointer()
        self._log.log_paste(
            self.location_selector.currentData(),
            target_item.address if target_item.address is not None else 0,
            CommandModel._item_context(target_item),
            [ActivityLog._cmd_dict(item.command) for item, _ in self._clipboard_data],
        )
        try:
            self.model.paste_items(self._clipboard_data, current_index)
        except Exception as e:
            QMessageBox.warning(self, "Paste Failed", str(e))
            return

    def setup_ui(self):
        """Initialize the UI components"""
        self.setWindowTitle("Chrono Trigger Event Editor")
        self.create_menu_bar()

        # Main layout
        central_widget = QWidget()
        self.main_layout = QGridLayout(central_widget)
        self.setCentralWidget(central_widget)
        
        # Create UI components
        self.create_location_selector()
        self.create_command_tree()
        self.tree.addAction(self._cut_action)
        self.tree.addAction(self._copy_action)
        self.tree.addAction(self._paste_action)
        self.create_command_editor()
        
        # Layout setup
        self.main_layout.addWidget(self.location_selector, 0, 0, 1, 2)
        tree_container = self._create_tree_with_search()
        self.main_layout.addWidget(tree_container, 1, 1)
        self.main_layout.addWidget(self.command_label, 2, 0, 1, 2)
        
        command_widget = QWidget()
        command_widget.setLayout(self.command_layout)
        self.main_layout.addWidget(command_widget, 1, 0, 1, 1, Qt.AlignmentFlag.AlignTop)
        
        # Layout configuration
        self.main_layout.setColumnStretch(0, 0)
        self.main_layout.setColumnStretch(1, 2)
        self.main_layout.setColumnMinimumWidth(1, 300)
    
    def setup_script_buttons(self):
        """Create New Object and New Command buttons."""
        layout = QHBoxLayout()

        self.new_object_button = QPushButton("New Object")
        self.new_object_button.clicked.connect(self.on_new_object_pressed)

        self.new_command_button = QPushButton("New Command")
        self.new_command_button.clicked.connect(self.on_new_command_pressed)
        self.new_command_button.setEnabled(False)

        layout.addWidget(self.new_object_button)
        layout.addWidget(self.new_command_button)
        return layout

    def on_new_object_pressed(self):
        """Append a new object with an editable Startup/Idle function."""
        loc_id = self.location_selector.currentData()
        script = self.state.backend.get_script(loc_id)
        if script.num_objects >= 0x40:
            self.command_label.setText("Error: cannot have more than 0x40 objects")
            return
        new_obj_id = script.append_empty_object()
        # Give Startup/Idle a Return command so the object has real bytecode
        # instead of being treated as an unresolved link.
        script.set_function_new(
            new_obj_id, 0, EF.from_bytearray(bytearray([0x00]), script.platform)
        )
        self.model.change_location(loc_id)
        self.tree.expandAll()
        last_row = self.model.rowCount(QModelIndex()) - 1
        if last_row >= 0:
            self.tree.setCurrentIndex(self.model.index(last_row, 0, QModelIndex()))

    def on_new_command_pressed(self):
        """Insert a Return command into the selected function or after the selected command."""
        selected_rows = self._selected_col0_indexes()
        if len(selected_rows) != 1:
            return

        current_index = selected_rows[0]
        current_item = current_index.internalPointer()

        if current_item.command is not None:
            self.on_insert_pressed()
            return

        func_item = current_item
        if func_item.is_link or func_item.is_section_label:
            return
        object_item = func_item.parent
        if object_item is None or object_item.parent is None:
            return
        func_id = getattr(func_item, 'func_id', None)
        if func_id is None:
            return

        obj_id = self.model._root_item.children.index(object_item)

        loc_id = self.location_selector.currentData()
        script = self.state.backend.get_script(loc_id)
        address = script.get_function_start(obj_id, func_id)

        return_cmd = event_commands[0].copy()
        self.model.insert_command(current_index, 0, return_cmd, address)

    def setup_command_buttons(self):
        """Create and configure the command manipulation buttons"""
        button_layout = QHBoxLayout()
        
        self.update_button = QPushButton(text="Update")
        self.update_button.clicked.connect(self.on_update_command)
        
        self.delete_button = QPushButton(text="Delete")
        self.delete_button.clicked.connect(self.on_delete_pressed)
        
        self.insert_button = QPushButton(text="Insert")
        self.insert_button.clicked.connect(self.on_insert_pressed)
        
        button_layout.addWidget(self.update_button)
        button_layout.addWidget(self.delete_button)
        button_layout.addWidget(self.insert_button)
        
        # Set initial button states
        self.delete_button.setEnabled(False)
        self.update_button.setEnabled(False)
        self.insert_button.setEnabled(False)
        
        return button_layout

    def on_delete_pressed(self):
        """Delete all currently selected commands"""
        selected_rows = self._selected_col0_indexes()
        if not selected_rows:
            return

        self.model.cut_items(selected_rows)
            
    def on_insert_pressed(self):
        """Insert a new command after the currently selected one"""
        selected_rows = self._selected_col0_indexes()
        if len(selected_rows) != 1:
            return
            
        current_index = selected_rows[0]
        if not current_index.isValid():
            return
            
        # Get current item's info
        current_item = current_index.internalPointer()
        parent_item = current_item.parent
        
        if parent_item is None or current_item.command is None:
            return
            
        # Create default command (Return - 0x00)
        default_command = event_commands[0].copy()
        
        # Calculate address for new command
        current_addr = current_item.address if current_item.address is not None else 0
        new_addr = current_addr + len(current_item.command)
        
        # Inserting on a conditional inserts as its first child (consistent
        # across empty and non-empty conditionals, and matching paste/drop).
        if current_item.command.command in EventCommand.conditional_commands:
            parent_index = current_index
            insert_pos = 0
        else:
            parent_index = self.model.parent(current_index)
            insert_pos = parent_item.children.index(current_item) + 1
        
        # Insert the new command
        self.model.insert_command(parent_index, insert_pos, default_command, new_addr)

    def _create_tree_with_search(self) -> QWidget:
        container = QWidget()
        vbox = QVBoxLayout(container)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(2)

        search_row = QHBoxLayout()
        search_row.setSpacing(4)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search commands or addresses…")
        self.search_box.textChanged.connect(self._on_search_changed)
        self.search_box.returnPressed.connect(self._on_search_next)

        self.search_label = QLabel("0 / 0")
        self.search_label.setMinimumWidth(50)

        btn_prev = QPushButton("↑")
        btn_prev.setFixedWidth(28)
        btn_prev.setToolTip("Previous match  (Shift+Enter)")
        btn_prev.clicked.connect(self._on_search_prev)

        btn_next = QPushButton("↓")
        btn_next.setFixedWidth(28)
        btn_next.setToolTip("Next match  (Enter)")
        btn_next.clicked.connect(self._on_search_next)

        search_row.addWidget(self.search_box)
        search_row.addWidget(self.search_label)
        search_row.addWidget(btn_prev)
        search_row.addWidget(btn_next)

        QShortcut(QKeySequence("Ctrl+F"), container).activated.connect(self.search_box.setFocus)
        QShortcut(QKeySequence("Shift+Return"), container).activated.connect(self._on_search_prev)

        vbox.addLayout(search_row)
        vbox.addWidget(self.tree)
        return container

    def _collect_search_matches(self, query: str) -> list[QPersistentModelIndex]:
        if not query:
            return []
        q = query.lower()
        matches: list[QPersistentModelIndex] = []

        def walk(parent: QModelIndex) -> None:
            for row in range(self.model.rowCount(parent)):
                idx = self.model.index(row, 0, parent)
                item = idx.internalPointer()
                if item and item.command is not None:
                    hit = (item.address is not None and q in f"0x{item.address:02x}")
                    if not hit:
                        hit = q in (item.name or '').lower()
                    if hit:
                        matches.append(QPersistentModelIndex(idx))
                walk(idx)

        walk(QModelIndex())
        return matches

    def _navigate_to_match(self, idx: QModelIndex | QPersistentModelIndex) -> None:
        if isinstance(idx, QPersistentModelIndex):
            idx = QModelIndex(idx)
        if not idx.isValid():
            return
        ancestors: list[QModelIndex] = []
        p = idx.parent()
        while p.isValid():
            ancestors.append(p)
            p = p.parent()
        for anc in reversed(ancestors):
            self.tree.expand(anc)
        self.tree.setCurrentIndex(idx)
        self.tree.scrollTo(idx)

    def _refresh_search_results_if_stale(self) -> None:
        if any(not idx.isValid() for idx in self._search_results):
            self._search_results = self._collect_search_matches(self.search_box.text())
            if self._search_results:
                self._search_index = min(self._search_index, len(self._search_results) - 1)
            else:
                self._search_index = 0

    def _on_search_changed(self, text: str) -> None:
        self._search_results = self._collect_search_matches(text)
        self._search_index = 0
        total = len(self._search_results)
        if total:
            self.search_label.setText(f"1 / {total}")
            self._navigate_to_match(self._search_results[0])
        else:
            self.search_label.setText("0 / 0")

    def _on_search_next(self) -> None:
        self._refresh_search_results_if_stale()
        if not self._search_results:
            self.search_label.setText("0 / 0")
            return
        self._search_index = (self._search_index + 1) % len(self._search_results)
        self.search_label.setText(f"{self._search_index + 1} / {len(self._search_results)}")
        self._navigate_to_match(self._search_results[self._search_index])

    def _on_search_prev(self) -> None:
        self._refresh_search_results_if_stale()
        if not self._search_results:
            self.search_label.setText("0 / 0")
            return
        self._search_index = (self._search_index - 1) % len(self._search_results)
        self.search_label.setText(f"{self._search_index + 1} / {len(self._search_results)}")
        self._navigate_to_match(self._search_results[self._search_index])

    def create_location_selector(self):
        """Create the location selection dropdown with substring search."""
        self.location_selector = QComboBox()
        self.location_selector.setEditable(True)
        self.location_selector.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._populate_location_selector()
        self.location_selector.currentIndexChanged.connect(self.on_location_changed)

    def _populate_location_selector(self):
        """Populate the location selector from the current backend's location list."""
        self.location_selector.blockSignals(True)
        self.location_selector.clear()
        for loc_id, name in self.state.backend.get_location_list():
            self.location_selector.addItem(f"{name} (0x{loc_id:03X})", loc_id)
        self.location_selector.blockSignals(False)

        names = [self.location_selector.itemText(i) for i in range(self.location_selector.count())]
        completer = QCompleter(names, self.location_selector)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.location_selector.setCompleter(None)
        self.location_selector.lineEdit().setCompleter(completer)
        completer.activated[str].connect(self._on_location_completion_selected)

    def _on_location_completion_selected(self, text: str) -> None:
        """Navigate to the location chosen via the completer popup."""
        index = self.location_selector.findText(text)
        if index >= 0:
            self.location_selector.setCurrentIndex(index)

    def create_command_tree(self):
        """Create the command tree view"""
        self.tree = CommandTreeView()
        self.tree.setMinimumSize(750, 750)
        self.tree.setColumnWidth(0, 70)
        self.tree.setTreePosition(1)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)

        self._search_results: list[QModelIndex] = []
        self._search_index: int = 0

        root = CommandItem("Root")
        self.model = CommandModel(root_item=root, backend=self.state.backend, location_id=0x10F)
        self.tree.setModel(self.model)
        self.tree.selectionModel().selectionChanged.connect(self.on_command_selected)

    def create_command_editor(self):
        """Create the command editing panel"""
        self.command_layout = QVBoxLayout()
        
        # Command group selector
        self.command_group_selector = QComboBox()
        self.command_subgroup_selector = QComboBox()
        
        for cmd_type in EventCommandType:
            self.command_group_selector.addItem(cmd_type.value, cmd_type)
            
        self.command_group_selector.currentIndexChanged.connect(self.on_command_group_changed)
        self.command_subgroup_selector.currentIndexChanged.connect(self.on_command_subgroup_changed)
        
        # Command menu
        self.command_menu = UnassignedMenu()
        self.command_menu_widget = self.command_menu.command_widget()
        
        # New Object / New Command buttons (above the type dropdowns)
        script_buttons = self.setup_script_buttons()

        # Update/Insert/Delete buttons
        command_buttons = self.setup_command_buttons()

        # Command label
        self.command_label = QLabel()

        # Add widgets to layout
        self.command_layout.addLayout(script_buttons)
        self.command_layout.addWidget(self.command_group_selector)
        self.command_layout.addWidget(self.command_subgroup_selector)
        self.command_layout.addWidget(self.command_menu_widget)
        self.command_layout.addLayout(command_buttons)

    @pyqtSlot("QItemSelection", "QItemSelection")
    def on_command_selected(self, selected, deselected):
        """Handle command selection changes"""
        selected_rows = self._selected_col0_indexes()
        
        # Update button states based on selection
        has_selection = len(selected_rows) > 0
        self.delete_button.setEnabled(has_selection)
        
        # If no selection, disable all buttons and clear display
        if not has_selection:
            self.update_button.setEnabled(False)
            self.insert_button.setEnabled(False)
            self.new_command_button.setEnabled(False)
            self.command_label.setText("")
            return

        # Multiple selection handling
        if len(selected_rows) > 1:
            # Disable update and insert for multiple selection
            self.update_button.setEnabled(False)
            self.insert_button.setEnabled(False)
            self.new_command_button.setEnabled(False)
            
            # Use unassigned menu for multiple selection
            self.update_command_menu(cm.menu_mapping[EventCommandType.UNASSIGNED][EventCommandSubtype.UNASSIGNED])
            
            # Update command info display for multiple selection
            selected_commands = [
                str(index.internalPointer().command)
                for index in selected_rows
                if index.internalPointer().command
            ]
            self.command_label.setText("Multiple commands selected:\n" + "\n".join(selected_commands))
            return
            
        # Single selection handling
        item = selected_rows[0].internalPointer()
        if not item.command:
            # Disable command-only actions for non-command nodes; allow Delete
            # only on Object nodes (top-level children of root).
            is_object_node = (item.parent is not None and item.parent == self.model._root_item)
            is_function_node = (
                item.parent is not None
                and item.parent.parent is not None
                and hasattr(item, 'func_id')
                and not item.is_link
            )
            self.update_button.setEnabled(False)
            self.insert_button.setEnabled(False)
            self.delete_button.setEnabled(is_object_node)
            self.new_command_button.setEnabled(is_function_node)
            self.command_label.setText("")
            if hasattr(self, 'command_layout'):
                self.update_command_menu(
                    cm.menu_mapping[EventCommandType.UNASSIGNED][EventCommandSubtype.UNASSIGNED]
                )
            return

        self._update_command_label(item.command)
        
        # Enable buttons for single command selection
        self.update_button.setEnabled(True)
        self.insert_button.setEnabled(True)
        self.new_command_button.setEnabled(True)
        
        # Update command type selectors
        if item.command.command_type:
            type_index = self.command_group_selector.findText(item.command.command_type.value)
            if type_index != -1:
                self.command_group_selector.blockSignals(True)
                try:
                    self.command_group_selector.setCurrentIndex(type_index)
                finally:
                    self.command_group_selector.blockSignals(False)

                self._populate_subgroups(item.command.command_type)
                subtype_index = self.command_subgroup_selector.findText(
                    item.command.command_subtype.value
                )
                if subtype_index != -1:
                    self.command_subgroup_selector.blockSignals(True)
                    try:
                        self.command_subgroup_selector.setCurrentIndex(subtype_index)
                    finally:
                        self.command_subgroup_selector.blockSignals(False)

                # Update command menu
                command_type = item.command.command_type
                command_subtype = item.command.command_subtype
                menu = (cm.menu_mapping.get(command_type, {})
                       .get(command_subtype, cm.menu_mapping[EventCommandType.UNASSIGNED][EventCommandSubtype.UNASSIGNED]))
                
                self.update_command_menu(menu)
                self.command_menu.set_platform(self.state.backend.platform)
                self.command_menu.set_address(item.address)
                self.command_menu.apply_arguments(item.command.command, item.command.args)

                if item.command.command in EventCommand.str_commands and item.command.args:
                    string_idx = item.command.args[0]
                    loc_id = self.location_selector.currentData()
                    event = self.state.backend.get_script(loc_id)
                    if string_idx < len(event.strings):
                        from jetsoftime.ctstrings import CTString
                        text = CTString.ct_bytes_to_ascii(bytes(event.strings[string_idx]))
                        self.command_menu.apply_string(text)
        else:
            self.command_group_selector.blockSignals(True)
            try:
                unassigned_idx = self.command_group_selector.findData(EventCommandType.UNASSIGNED)
                if unassigned_idx != -1:
                    self.command_group_selector.setCurrentIndex(unassigned_idx)
            finally:
                self.command_group_selector.blockSignals(False)
            self._populate_subgroups(EventCommandType.UNASSIGNED)
            self.update_command_menu(
                cm.menu_mapping[EventCommandType.UNASSIGNED][EventCommandSubtype.UNASSIGNED]
            )


    def _active_location_index(self) -> int:
        """Combo-box index of the location currently shown in the tree, which
        is not the current index once a selection change is in flight."""
        return self.location_selector.findData(self._active_location_id)

    def _revert_location_selector_to_active(self) -> None:
        """Undo a combo-box selection change that the user backed out of
        (Cancel, or a failed Save), without re-entering on_location_changed."""
        self.location_selector.blockSignals(True)
        self.location_selector.setCurrentIndex(self._active_location_index())
        self.location_selector.blockSignals(False)

    @pyqtSlot(int)
    def on_location_changed(self, index: int):
        """Handle location selection changes"""
        location_id = self.location_selector.itemData(index)
        if location_id is None:
            return

        if not self._confirm_leave_active_location():
            self._revert_location_selector_to_active()
            return

        self._log.log_location_change(location_id)
        self.search_box.blockSignals(True)
        self.search_box.clear()
        self.search_box.blockSignals(False)
        self._search_results = []
        self._search_index = 0
        self.search_label.setText("0 / 0")
        self.model.change_location(location_id)
        self.tree.expandAll()
        self._active_location_id = location_id

    def _on_tree_context_menu(self, pos: QPoint) -> None:
        index = self.tree.indexAt(pos)
        if not index.isValid():
            return
        item = index.internalPointer()
        is_object_node = (item.parent is not None and
                          item.parent == self.model._root_item)
        is_function_node = (item.parent is not None and
                            item.parent.parent == self.model._root_item)
        menu = QMenu(self)

        if is_object_node:
            obj_id = self.model._root_item.children.index(item)
            loc_id = self.location_selector.currentData()
            script = self.state.backend.get_script(loc_id)
            has_empty_arb = any(script._function_is_empty(obj_id, f) for f in range(3, 16))
            if has_empty_arb:
                act = menu.addAction("Add Function")
                act.triggered.connect(
                    lambda checked, oid=obj_id: self.on_add_function_pressed(oid)
                )

        if is_function_node:
            object_item = item.parent
            obj_id = self.model._root_item.children.index(object_item)
            func_id = getattr(item, 'func_id', None)
            loc_id = self.location_selector.currentData()
            script = self.state.backend.get_script(loc_id)
            if func_id is not None and func_id >= 3:
                act = menu.addAction("Remove Function")
                act.triggered.connect(
                    lambda checked, oid=obj_id, fid=func_id: self.on_remove_function_pressed(oid, fid)
                )
            if func_id is not None and item.is_link and func_id != 0:
                act_init = menu.addAction("Initialize Function")
                act_init.triggered.connect(
                    lambda checked, oid=obj_id, fid=func_id: self.on_init_function_pressed(oid, fid)
                )
            if func_id is not None and item.is_link and func_id != 0 and (
                item.link_target is not None or script._function_is_linked(obj_id, func_id)
            ):
                act = menu.addAction("Break Link")
                act.triggered.connect(
                    lambda checked, oid=obj_id, fid=func_id: self.on_break_link_pressed(oid, fid)
                )
            if func_id is not None and not item.is_link and func_id != 0:
                act = menu.addAction("Convert to Link\u2026")
                act.triggered.connect(
                    lambda checked, oid=obj_id, fid=func_id: self.on_convert_to_link_pressed(oid, fid)
                )

        if not menu.isEmpty():
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def on_add_function_pressed(self, obj_id: int) -> None:
        try:
            self.model.append_function(obj_id)
        except IndexError as e:
            self.command_label.setText(str(e))
            return
        self.tree.expandAll()
        obj_index = self.model.index(obj_id, 0, QModelIndex())
        obj_item = obj_index.internalPointer()
        if obj_item and obj_item.children:
            new_func_row = len(obj_item.children) - 1
            self.tree.setCurrentIndex(self.model.index(new_func_row, 0, obj_index))

    def on_remove_function_pressed(self, obj_id: int, func_id: int) -> None:
        try:
            self.model.remove_function(obj_id, func_id)
        except ValueError as e:
            self.command_label.setText(str(e))
            return
        self.tree.expandAll()

    def on_break_link_pressed(self, obj_id: int, func_id: int) -> None:
        try:
            self.model.break_link(obj_id, func_id)
        except ValueError as e:
            self.command_label.setText(str(e))
            return
        self.tree.expandAll()

    def on_init_function_pressed(self, obj_id: int, func_id: int) -> None:
        try:
            self.model.init_function(obj_id, func_id)
        except ValueError as e:
            self.command_label.setText(str(e))
            return
        self.tree.expandAll()

    def on_convert_to_link_pressed(self, obj_id: int, func_id: int) -> None:
        loc_id = self.location_selector.currentData()
        script = self.state.backend.get_script(loc_id)
        dialog = _LinkTargetDialog(script, obj_id, func_id, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        target = dialog.selected_target()
        if target is None:
            return
        tgt_obj, tgt_func = target
        try:
            self.model.convert_to_link(obj_id, func_id, tgt_obj, tgt_func)
        except ValueError as e:
            self.command_label.setText(str(e))
            return
        self.tree.expandAll()

    @pyqtSlot()
    def on_update_command(self):
        """Handle command updates"""
        current_index = self.tree.currentIndex()
        if not current_index.isValid():
            return
        current_item = current_index.internalPointer()
        if current_item is None or current_item.command is None:
            return
        try:
            self.command_menu.set_platform(self.state.backend.platform)
            self.command_menu.set_address(current_item.address)
            new_command = self.command_menu.safe_get_command()
            if new_command is None or new_command.command == 0x1:
                return
                
            self.model.update_command(current_item, new_command)

            modified_str = self.command_menu.get_modified_string()
            if (modified_str is not None
                    and new_command.command in EventCommand.str_commands
                    and new_command.args):
                loc_id = self.location_selector.currentData()
                string_idx = new_command.args[0]
                try:
                    self.state.backend.modify_string(loc_id, string_idx, modified_str)
                    expanded = self._save_expansion_state()
                    self.model.change_location(loc_id)
                    self._restore_expansion_state(expanded)
                except Exception as e:
                    print(f"String update failed: {e}")

            updated_idx = self.tree.currentIndex()
            if updated_idx.isValid() and updated_idx.internalPointer().command is not None:
                self._update_command_label(updated_idx.internalPointer().command)
            self.tree.viewport().update()
        except Exception as e:
            print(e)

    @pyqtSlot(int)
    def on_command_group_changed(self, index: int):
        """Handle command group selection changes"""
        command_type = self.command_group_selector.itemData(index)
        self._populate_subgroups(command_type)
                
        if self.command_subgroup_selector.count() > 0:
            self.on_command_subgroup_changed(0)
        else:
            self.update_command_menu(
                cm.menu_mapping[EventCommandType.UNASSIGNED][EventCommandSubtype.UNASSIGNED]
            )

    @pyqtSlot(int)
    def on_command_subgroup_changed(self, index: int):
        """Handle command subgroup selection changes"""
        if index < 0:
            return
            
        command_type = self.command_group_selector.currentData()
        command_subtype = self.command_subgroup_selector.itemData(index)
        
        menu = cm.menu_mapping.get(command_type, {}).get(
            command_subtype,
            cm.menu_mapping[EventCommandType.UNASSIGNED][EventCommandSubtype.UNASSIGNED],
        )
        self.update_command_menu(menu)
        self.command_menu.set_platform(self.state.backend.platform)
        current_index = self.tree.currentIndex()
        current_addr = None
        if current_index.isValid():
            item = current_index.internalPointer()
            if item is not None and item.command is not None:
                current_addr = item.address
        self.command_menu.set_address(current_addr)

    def _save_expansion_state(self) -> list[list[int]]:
        """Return row-path lists for every currently expanded tree node."""
        paths: list[list[int]] = []

        def recurse(parent: QModelIndex, path: list[int]) -> None:
            for row in range(self.model.rowCount(parent)):
                idx = self.model.index(row, 0, parent)
                child_path = path + [row]
                if self.tree.isExpanded(idx):
                    paths.append(child_path)
                recurse(idx, child_path)

        recurse(QModelIndex(), [])
        return paths

    def _restore_expansion_state(self, paths: list[list[int]]) -> None:
        """Re-expand nodes identified by their row paths."""
        for path in paths:
            idx = QModelIndex()
            for row in path:
                idx = self.model.index(row, 0, idx)
                if not idx.isValid():
                    break
            else:
                self.tree.setExpanded(idx, True)

    def update_command_menu(self, new_menu: BaseCommandMenu):
        """Update the command menu widget"""
        old_widget = self.command_menu_widget
        self.command_layout.removeWidget(old_widget)
        old_widget.setParent(None)
        old_widget.deleteLater()
        
        self.command_menu = new_menu
        self.command_menu_widget = self.command_menu.command_widget()
        self.command_layout.insertWidget(3, self.command_menu_widget)

    def _compare_items(self, current_items: list[CommandItem], 
                    processed_items: list[CommandItem], 
                    path: list[str],
                    discrepancies: list[str]) -> bool:
        """
        Recursively compare two lists of CommandItems.
        
        Args:
            current_items: List of CommandItems from the current tree view
            processed_items: List of CommandItems from the processed script
            path: Current path in the tree for error reporting
            discrepancies: List to collect discrepancy descriptions
            
        Returns:
            bool: True if the items match, False otherwise
        """
        if len(current_items) != len(processed_items):
            discrepancies.append(
                f"Length mismatch at {' > '.join(path)}: "
                f"expected {len(processed_items)}, got {len(current_items)}"
            )
            return False
        
        is_match = True
        for i, (current, processed) in enumerate(zip(current_items, processed_items)):
            current_path = path + [current.name]
            #print("Curr: {} Expected: {}".format(current.command, processed.command))
            # Compare basic properties
            if current.name != processed.name:
                discrepancies.append(
                    f"Name mismatch at {' > '.join(current_path)}: "
                    f"expected '{processed.name}', got '{current.name}'"
                )
                is_match = False
                
            if current.command != processed.command:
                discrepancies.append(
                    f"Command mismatch at {' > '.join(current_path)}: "
                    f"expected {processed.command}, got {current.command}"
                )
                is_match = False
                
            if current.address != processed.address:
                exp_addr = f"0x{processed.address:02X}" if processed.address is not None else "None"
                got_addr = f"0x{current.address:02X}" if current.address is not None else "None"
                discrepancies.append(
                    f"Address mismatch at {' > '.join(current_path)}: "
                    f"expected {exp_addr}, got {got_addr}"
                )
                is_match = False
                return False
            
            # Recursively compare children
            if not self._compare_items(
                current.children, 
                processed.children, 
                current_path,
                discrepancies
            ):
                is_match = False
        
        return is_match

    def compare_tree_with_script(self, location_id: Optional[int] = None) -> tuple[bool, list[str]]:
        """
        Compare the current tree view state with the processed script data.

        location_id defaults to the location currently selected in the combo
        box. Callers checking a location other than the one currently on screen
        e.g. the one being navigated away from, while the combo box has already
        moved on to the new selection

        Returns:
            tuple[bool, list[str]]: A tuple containing:
                - bool: True if trees match, False otherwise
                - list[str]: List of discrepancy descriptions if trees don't match
        """
        current_tree_root = self.model._root_item
        if location_id is None:
            location_id = self.location_selector.currentData()

        processed_items = process_script(self.state.backend.get_script(location_id))

        discrepancies = []
        is_match = self._compare_items(current_tree_root.children, processed_items, [], discrepancies)

        if not is_match:
            import traceback
            trigger = "".join(traceback.format_stack(limit=4)[:-1]).strip()
            self._log.log_tree_discrepancy(location_id, discrepancies, trigger)

        return is_match, discrepancies

def main():
    app = QApplication(sys.argv)

    input_file = None
    if len(sys.argv) > 1 and sys.argv[1] == "--input-file":
        if len(sys.argv) != 3:
            print("Usage: temporalredux.py --input-file <path>")
            sys.exit(1)
        input_file = Path(sys.argv[2])
    else:
        input_file = _open_file_or_directory()
        if input_file is None:
            sys.exit()

    if not input_file.exists():
        raise FileNotFoundError(f"Path not found: {input_file}")

    try:
        window = EventViewer(input_file)
    except ValueError as e:
        print(f"Error: {e}")
        sys.exit(1)
    window.show()
    app.exec()

if __name__ == "__main__":
    main()