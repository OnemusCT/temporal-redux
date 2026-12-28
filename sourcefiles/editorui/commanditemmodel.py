from __future__ import annotations
from PyQt6.QtCore import QAbstractItemModel, QModelIndex, Qt, QMimeData
from PyQt6.QtGui import QBrush, QColor, QFont
from jetsoftime.eventcommand import EventCommand
from jetsoftime.eventcommand import get_command
from editorui.commanditem import CommandItem, process_script
from editorui.activitylog import ActivityLog
from gamebackend import GameBackend
import difflib

def _get_all_commands(root: CommandItem) -> list[CommandItem]:
    commands = []
    def traverse(item: CommandItem):
        commands.append(item)
        for child in item.children:
            traverse(child)
    traverse(root)
    return commands

class CommandModel(QAbstractItemModel):
    def __init__(self, root_item: CommandItem, parent=None, backend: GameBackend=None, location_id: int=None):
        super().__init__(parent)
        self._root_item = root_item
        self._backend = backend
        self._location_id = location_id
        self._log: ActivityLog | None = None

    def set_backend(self, backend: GameBackend) -> None:
        self._backend = backend

    def set_log(self, log: ActivityLog | None) -> None:
        self._log = log

    @staticmethod
    def _item_context(item: CommandItem) -> str:
        parts = []
        node = item.parent
        while node is not None and node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return " > ".join(reversed(parts))

    def _sync_all_from_backend(self):
        if self._backend is None:
            return
        new_items = process_script(self._backend.get_script(self._location_id))
        new_root = CommandItem(name="Root", children=new_items)
        self._sync_tree(QModelIndex(), self._root_item, new_root)

    def _update_item_in_place(
        self,
        old_parent_index: QModelIndex,
        row: int,
        old_child: CommandItem,
        new_child: CommandItem,
    ) -> None:
        data_changed = False
        if old_child.address != new_child.address:
            old_child.address = new_child.address
            data_changed = True
        if old_child.name != new_child.name:
            old_child.name = new_child.name
            data_changed = True
        if old_child.command != new_child.command:
            old_child.command = new_child.command
            data_changed = True
        if old_child.is_link != new_child.is_link:
            old_child.is_link = new_child.is_link
            data_changed = True
        if old_child.link_target != new_child.link_target:
            old_child.link_target = new_child.link_target
            data_changed = True
        if hasattr(new_child, 'func_id'):
            old_child.func_id = new_child.func_id

        child_idx = self.index(row, 0, old_parent_index)
        if data_changed:
            self.dataChanged.emit(
                child_idx,
                self.index(row, 1, old_parent_index),
                [Qt.ItemDataRole.DisplayRole],
            )

        if old_child.children or new_child.children:
            self._sync_tree(child_idx, old_child, new_child)

    def _sync_tree(self, old_parent_index: QModelIndex, old_parent_item: CommandItem, new_parent_item: CommandItem):
        old_list = old_parent_item.children
        new_list = new_parent_item.children
        
        class HashableItem:
            def __init__(self, item: CommandItem):
                self.item = item
            def __hash__(self):
                if self.item.command:
                    return hash(self.item.command.command)
                return hash(self.item.name)
            def __eq__(self, other):
                if self.item.is_section_label and other.item.is_section_label:
                    return self.item.name == other.item.name
                if self.item.is_section_label != other.item.is_section_label: return False
                
                if self.item.is_link and other.item.is_link:
                    return self.item.name == other.item.name
                if self.item.is_link != other.item.is_link: return False
                
                if self.item.command and other.item.command:
                    return self.item.command.command == other.item.command.command
                if self.item.command or other.item.command: return False
                return self.item.name == other.item.name

        sm = difflib.SequenceMatcher(None, [HashableItem(x) for x in old_list], [HashableItem(x) for x in new_list])
        
        for tag, i1, i2, j1, j2 in reversed(sm.get_opcodes()):
            if tag == 'delete':
                self.beginRemoveRows(old_parent_index, i1, i2 - 1)
                del old_list[i1:i2]
                self.endRemoveRows()
            elif tag == 'insert':
                self.beginInsertRows(old_parent_index, i1, i1 + (j2 - j1) - 1)
                for j in range(j1, j2):
                    new_item = new_list[j]
                    new_item.parent = old_parent_item
                    old_list.insert(i1 + (j - j1), new_item)
                self.endInsertRows()
            elif tag == 'replace':
                # Update 1-to-1 command replacements in place so editing a
                # command's opcode preserves tree expansion and selection.
                if (
                    (i2 - i1) == 1
                    and (j2 - j1) == 1
                    and old_list[i1].command is not None
                    and new_list[j1].command is not None
                ):
                    self._update_item_in_place(old_parent_index, i1, old_list[i1], new_list[j1])
                else:
                    self.beginRemoveRows(old_parent_index, i1, i2 - 1)
                    del old_list[i1:i2]
                    self.endRemoveRows()
                    self.beginInsertRows(old_parent_index, i1, i1 + (j2 - j1) - 1)
                    for j in range(j1, j2):
                        new_item = new_list[j]
                        new_item.parent = old_parent_item
                        old_list.insert(i1 + (j - j1), new_item)
                    self.endInsertRows()
            elif tag == 'equal':
                for k in range(i2 - i1):
                    self._update_item_in_place(
                        old_parent_index, i1 + k, old_list[i1 + k], new_list[j1 + k]
                    )

    def _get_func_node(self, item: CommandItem) -> CommandItem | None:
        node = item
        while node is not None:
            if hasattr(node, 'func_id'):
                return node
            node = node.parent
        return None

    @staticmethod
    def _has_ancestor_in(item: CommandItem, item_set: set[CommandItem]) -> bool:
        node = item.parent
        while node is not None:
            if node in item_set:
                return True
            node = node.parent
        return False

    @staticmethod
    def _subtree_byte_size(item: CommandItem) -> int:
        return sum(len(c.command) for c in _get_all_commands(item) if c.command)

    def _should_shift_starts_at_pos(self, parent_item: CommandItem, insert_address: int) -> bool:
        if not self._backend:
            return False
        func_node = self._get_func_node(parent_item)
        if func_node is None or func_node.parent is None:
            return False
        try:
            obj_id = self._root_item.children.index(func_node.parent)
        except ValueError:
            return False
        script = self._backend.get_script(self._location_id)
        func_start = script.get_function_start(obj_id, func_node.func_id)
        return insert_address > func_start

    def _collect_boundary_conditional_ancestors(
        self,
        parent_item: CommandItem,
        insert_address: int,
        deleted_spans: list[tuple[int, int]] | None = None,
    ) -> list[int]:
        """Return live addresses of conditional ancestors whose jump target is
        at or before insert_address (so insert_commands.__shift_jumps will not
        automatically extend them)."""
        if not self._backend:
            return []
        from jetsoftime.eventcommand import get_command
        script = self._backend.get_script(self._location_id)
        addrs: list[int] = []
        node = parent_item
        while node is not None and node != self._root_item:
            if (node.command is not None
                    and node.command.command in EventCommand.conditional_commands
                    and node.address is not None):
                live_addr = node.address
                if deleted_spans:
                    for span_addr, span_size in deleted_spans:
                        if span_addr < node.address:
                            live_addr -= span_size
                cmd = get_command(script.data, live_addr, script.platform)
                if cmd.args and cmd.arg_lens:
                    jump_target = live_addr + len(cmd) + cmd.args[-1] - 1
                    if jump_target <= insert_address:
                        addrs.append(live_addr)
            node = node.parent
        return addrs

    def _extend_boundary_jumps(self, ancestor_addrs: list[int], size_delta: int) -> None:
        if not self._backend or not ancestor_addrs or size_delta == 0:
            return
        script = self._backend.get_script(self._location_id)
        updates: list[tuple[int, int]] = []
        for node_addr in ancestor_addrs:
            cmd = get_command(script.data, node_addr, script.platform)
            arg_offset = len(cmd) - cmd.arg_lens[-1]
            byte_pos = node_addr + arg_offset
            cur_val = script.data[byte_pos]
            base = cur_val if cur_val >= 1 else 1
            new_val = base + size_delta
            if not (0 <= new_val <= 0xFF):
                raise ValueError(
                    f"Conditional jump at 0x{node_addr:04X} out of range (0..255): {new_val}"
                )
            updates.append((byte_pos, new_val))
        for byte_pos, new_val in updates:
            script.data[byte_pos] = new_val

    def _insert_bytes_at(
        self,
        parent_item: CommandItem,
        insert_address: int,
        data: bytearray,
        deleted_spans: list[tuple[int, int]] | None = None,
    ) -> None:
        if not self._backend or not data:
            return
        script = self._backend.get_script(self._location_id)
        boundary_ancestors = self._collect_boundary_conditional_ancestors(
            parent_item, insert_address, deleted_spans=deleted_spans
        )
        shift_at_pos = self._should_shift_starts_at_pos(parent_item, insert_address)
        snapshot = bytes(script.data)
        try:
            script.insert_commands(data, insert_address, shift_at_pos=shift_at_pos)
            self._extend_boundary_jumps(boundary_ancestors, len(data))
        except ValueError:
            script.data[:] = snapshot
            raise

    def _delete_root_items(self, indexes: list[QModelIndex]) -> bool:
        col0 = [
            idx for idx in indexes
            if idx.isValid() and idx.column() == 0
            and not idx.internalPointer().is_section_label
            and idx.internalPointer().parent is not None
        ]
        if not col0:
            return False

        selected_items = {idx.internalPointer() for idx in col0}
        root_indexes = [
            idx for idx in col0
            if not self._has_ancestor_in(idx.internalPointer(), selected_items)
        ]
        if not root_indexes:
            return False

        def sort_key(idx: QModelIndex) -> tuple[int, int]:
            item = idx.internalPointer()
            if item.command is None and item.parent == self._root_item:
                return (1, idx.row())
            addr = item.address if item.address is not None else -1
            return (0, addr)

        script = self._backend.get_script(self._location_id) if self._backend else None
        for index in sorted(root_indexes, key=sort_key, reverse=True):
            item = index.internalPointer()
            if self._log is not None and item.command is not None:
                self._log.log_command_delete(
                    self._location_id, item.address, item.command, self._item_context(item)
                )
            if item.command is None and item.parent == self._root_item:
                if script is not None:
                    script.delete_object(index.row())
            elif script is not None and item.command is not None:
                del_size = self._subtree_byte_size(item)
                script.delete_commands_range(item.address, item.address + del_size)

        self._sync_all_from_backend()
        return True

    def update_command(self, item: CommandItem, new_command: EventCommand):
        preserved_jump: int | None = None
        if (new_command.command in EventCommand.conditional_commands
                and new_command.args):
            new_command = new_command.copy()
            if (item.command is not None
                    and item.command.command in EventCommand.conditional_commands
                    and item.command.args):
                body_len = sum(len(c.command) for c in _get_all_commands(item)[1:] if c.command)
                preserved_jump = body_len + 1
                new_command.args[-1] = preserved_jump
            elif new_command.args[-1] == 0:
                preserved_jump = 1
                new_command.args[-1] = 1

        if self._log is not None:
            self._log.log_command_update(
                self._location_id, item.address,
                item.command, new_command,
                self._item_context(item),
            )
        if self._backend is not None:
            script = self._backend.get_script(self._location_id)
            snapshot = bytes(script.data)
            try:
                # Insert with jump=1 when replacing a conditional so deleting
                # the old command immediately after it does not shrink the new
                # conditional's own jump offset, then restore preserved_jump.
                insert_cmd = new_command
                if preserved_jump is not None and preserved_jump > 1:
                    insert_cmd = new_command.copy()
                    insert_cmd.args[-1] = 1

                # Backward jumps (0x11) whose target is item.address must keep
                # pointing at item.address after replacement.  Because
                # insert_commands() only extends backward jumps with
                # jump_target < before_pos, record any backward jumps targeting
                # item.address beforehand and bump them by len(insert_cmd)
                # right after insertion so the subsequent delete_commands()
                # lands them back on item.address (net delta = new_len - old_len).
                back_jump_positions: list[int] = []
                if script.num_objects > 0:
                    scan_pos = script.get_object_start(0)
                    while True:
                        scan_pos, jmp_cmd = script.find_command_opt(
                            EventCommand.back_jump_commands, scan_pos
                        )
                        if scan_pos is None:
                            break
                        if jmp_cmd.args and jmp_cmd.arg_lens and scan_pos != item.address:
                            jmp_target = scan_pos + len(jmp_cmd) - jmp_cmd.args[-1] - 1
                            if jmp_target == item.address:
                                back_jump_positions.append(scan_pos)
                        scan_pos += len(jmp_cmd)

                new_bytes = insert_cmd.to_bytearray()
                new_len = len(new_bytes)
                old_cmd = get_command(script.data, item.address, script.platform)
                old_len = len(old_cmd)

                # Pre-validate that final offsets after net delta stay in 0..255
                net_delta = new_len - old_len
                for jmp_pos in back_jump_positions:
                    jmp_cmd = get_command(script.data, jmp_pos, script.platform)
                    final_off = jmp_cmd.args[-1] + net_delta
                    if not (0 <= final_off <= 0xFF):
                        raise ValueError(
                            f"Backward jump at 0x{jmp_pos:04X} out of range (0..255): {final_off}"
                        )

                script.insert_commands(new_bytes, item.address)
                script.delete_commands(item.address + new_len, 1)

                # After insert (+0 to these jumps) and delete (-old_len to these
                # jumps because their shifted target hit item.address + new_len),
                # each jump was decremented by old_len; add new_len so net is
                # (new_len - old_len), keeping target == item.address.
                for jmp_pos in back_jump_positions:
                    final_pos = jmp_pos + net_delta
                    jmp_cmd = get_command(script.data, final_pos, script.platform)
                    arg_offset = len(jmp_cmd) - jmp_cmd.arg_lens[-1]
                    script.data[final_pos + arg_offset] += new_len

                if preserved_jump is not None and preserved_jump > 1:
                    if not (0 <= preserved_jump <= 0xFF):
                        raise ValueError(
                            f"Conditional jump at 0x{item.address:04X} out of range: {preserved_jump}"
                        )
                    arg_offset = len(new_command) - new_command.arg_lens[-1]
                    script.data[item.address + arg_offset] = preserved_jump
            except ValueError:
                script.data[:] = snapshot
                raise
            
        self._sync_all_from_backend()

    def insert_command(self, parent_index: QModelIndex, position: int, command: EventCommand, address: int) -> bool:
        parent_item = self._root_item if not parent_index.isValid() else parent_index.internalPointer()
        self._insert_bytes_at(parent_item, address, command.to_bytearray())
        if self._log is not None:
            _ctx_item = CommandItem("", command, address)
            _ctx_item.parent = parent_item
            self._log.log_command_insert(
                self._location_id, address, command, self._item_context(_ctx_item)
            )
        self._sync_all_from_backend()
        return True

    def delete_command(self, index: QModelIndex) -> bool:
        return self._delete_root_items([index])

    def _deep_copy_item(self, item: CommandItem) -> CommandItem:
        if item.command:
            new_command = item.command.copy()
        else:
            new_command = None
        new_item = CommandItem(name=item.name, command=new_command, address=item.address)
        for child in item.children:
            child_copy = self._deep_copy_item(child)
            child_copy.parent = new_item
            new_item.children.append(child_copy)
        return new_item

    def copy_items(self, indexes: list[QModelIndex]) -> list[tuple[CommandItem, int]]:
        if not indexes: return []
        col0 = [
            idx for idx in indexes
            if idx.column() == 0 and idx.internalPointer().command is not None
        ]
        selected_items = {idx.internalPointer() for idx in col0}
        root_indexes = [
            idx for idx in col0
            if not self._has_ancestor_in(idx.internalPointer(), selected_items)
        ]
        if not root_indexes: return []
        root_indexes.sort(key=lambda idx: idx.internalPointer().address if idx.internalPointer().address is not None else 0)
        addrs = [idx.internalPointer().address for idx in root_indexes if idx.internalPointer().address is not None]
        base_addr = min(addrs) if addrs else 0
        copied_items = []
        for index in root_indexes:
            item = index.internalPointer()
            copied_item = self._deep_copy_item(item)
            addr_offset = (item.address - base_addr) if item.address is not None else 0
            copied_items.append((copied_item, addr_offset))
        return copied_items

    def cut_items(self, indexes: list[QModelIndex]) -> list[tuple[CommandItem, int]]:
        copied_items = self.copy_items(indexes)
        self._delete_root_items(indexes)
        return copied_items

    def _extract_bytes(self, item: CommandItem) -> bytearray:
        b = bytearray()
        if item.command:
            b.extend(item.command.to_bytearray())
        for child in item.children:
            b.extend(self._extract_bytes(child))
        return b

    def paste_items(self, items: list[tuple[CommandItem, int]], target_index: QModelIndex):
        if not items or not target_index.isValid(): return
        target_item = target_index.internalPointer()
        if target_item.is_section_label or target_item.is_link:
            return

        if target_item.command and target_item.command.command in EventCommand.conditional_commands:
            target_parent = target_item
            insert_address = target_item.address + len(target_item.command)
        elif target_item.command is None:
            # Only allow pasting onto a real function node (not an Object/Root node)
            if not hasattr(target_item, 'func_id'):
                return
            target_parent = target_item
            first_cmd = next((c for c in target_item.children if c.address is not None), None)
            if first_cmd is not None:
                insert_address = first_cmd.address
            elif self._backend is not None and target_item.parent is not None:
                obj_id = self._root_item.children.index(target_item.parent)
                insert_address = self._backend.get_script(self._location_id).get_function_start(
                    obj_id, target_item.func_id
                )
            else:
                return
        else:
            target_parent = target_item.parent if target_item.parent else self._root_item
            insert_address = target_item.address + len(target_item.command)

        all_bytes = bytearray()
        for item, _offset in items:
            all_bytes.extend(self._extract_bytes(item))
        self._insert_bytes_at(target_parent, insert_address, all_bytes)
        self._sync_all_from_backend()

    def get_index_for_item(self, item: CommandItem) -> QModelIndex:
        if item == self._root_item or item is None:
            return QModelIndex()
        if item.parent == self._root_item:
            try:
                row = self._root_item.children.index(item)
                return self.createIndex(row, 0, item)
            except ValueError:
                return QModelIndex()
        else:
            parent = item.parent
            try:
                row = parent.children.index(item)
                parent_index = self.get_index_for_item(parent)
                return self.index(row, 0, parent_index)
            except ValueError:
                return QModelIndex()

    def rowCount(self, parent: QModelIndex) -> int:
        if parent.isValid() and parent.column() != 0: return 0
        if not parent.isValid(): return len(self._root_item.children)
        parent_item: CommandItem = parent.internalPointer()
        return len(parent_item.children)

    def columnCount(self, parent: QModelIndex) -> int: return 2

    def data(self, index: QModelIndex, role: Qt.ItemDataRole):
        if not index.isValid(): return None
        item: CommandItem = index.internalPointer()
        if item.is_section_label:
            if role == Qt.ItemDataRole.DisplayRole: return item.name if index.column() == 1 else ""
            if role == Qt.ItemDataRole.ForegroundRole: return QBrush(QColor("#888888"))
            if role == Qt.ItemDataRole.FontRole:
                font = QFont(); font.setItalic(True); return font
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 1: return item.name
            elif index.column() == 0: return "0x{:02X}".format(item.address) if item.address is not None else ""
        if role == Qt.ItemDataRole.ForegroundRole and item.is_link: return QBrush(QColor("#888888"))
        if role == Qt.ItemDataRole.ToolTipRole and item.is_link:
            if item.link_target is not None:
                from editorui.commanditem import _get_function_name
                tgt_obj, tgt_func = item.link_target
                return f"Shares bytecode with Obj {tgt_obj:02X} {_get_function_name(tgt_func)}"
            return "Unresolved link"
        return None

    def headerData(self, section: int, orientation: Qt.Orientation, role: Qt.ItemDataRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return ["Address", "Command"][section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid(): return Qt.ItemFlag.NoItemFlags
        item: CommandItem = index.internalPointer()
        if item.is_section_label:
            return Qt.ItemFlag.ItemIsEnabled
        item_flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if item.command is not None:
            item_flags |= Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsDropEnabled
        elif hasattr(item, 'func_id') and not item.is_link:
            item_flags |= Qt.ItemFlag.ItemIsDropEnabled
        return item_flags

    def index(self, row: int, column: int, parent: QModelIndex) -> QModelIndex:
        if not self.hasIndex(row, column, parent): return QModelIndex()
        parent_item = self._root_item if not parent.isValid() else parent.internalPointer()
        child_item = parent_item.get_child(row)
        if child_item: return self.createIndex(row, column, child_item)
        return QModelIndex()

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid(): return QModelIndex()
        child_item: CommandItem = index.internalPointer()
        parent_item = child_item.parent
        if parent_item is None or parent_item == self._root_item: return QModelIndex()
        row = parent_item.parent.children.index(parent_item) if parent_item.parent is not None else 0
        return self.createIndex(row, 0, parent_item)

    def replace_items(self, new_root_item: CommandItem):
        self.beginResetModel()
        def setup_parents(item: CommandItem, parent: CommandItem):
            item.parent = parent
            for child in item.children: setup_parents(child, item)
        for child in new_root_item.children: setup_parents(child, new_root_item)
        self._root_item = new_root_item
        self.endResetModel()

    def supportedDropActions(self) -> Qt.DropAction: return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]: return ['application/x-commanditem']

    def mimeData(self, indexes: list[QModelIndex]) -> QMimeData:
        mime_data = QMimeData()
        selected_items = []
        for index in indexes:
            if index.column() == 0:
                selected_items.append((index.internalPointer(), index))
        mime_data.setData('application/x-commanditem', bytes(str(id(selected_items)), 'utf-8'))
        self._drag_items = selected_items
        return mime_data

    def canDropMimeData(self, data: QMimeData, action: Qt.DropAction, row: int, column: int, parent: QModelIndex) -> bool:
        if not data.hasFormat('application/x-commanditem'): return False
        if not hasattr(self, '_drag_items') or not self._drag_items: return False
        if not parent.isValid(): return False
        target_item = parent.internalPointer()
        if getattr(target_item, 'is_section_label', False): return False
        if getattr(target_item, 'is_link', False): return False
        # Only commands and real function nodes may receive drops
        if target_item.command is None and not hasattr(target_item, 'func_id'):
            return False
        for (item, _) in self._drag_items:
            if item.command is None or item.address is None:
                return False
            current = target_item
            while current is not None:
                if current == item: return False
                current = current.parent
        return True

    def dropMimeData(self, data: QMimeData, action: Qt.DropAction, row: int, column: int, parent: QModelIndex) -> bool:
        if not self.canDropMimeData(data, action, row, column, parent): return False
        if action == Qt.DropAction.IgnoreAction: return True

        target_item = parent.internalPointer()
        drag_item_set = {item for item, _ in self._drag_items}
        root_drag = [
            (item, idx) for item, idx in self._drag_items
            if item.parent and not self._has_ancestor_in(item, drag_item_set)
        ]
        root_drag.sort(key=lambda x: x[0].address if x[0].address is not None else 0)

        script = self._backend.get_script(self._location_id) if self._backend else None
        if not script: return False

        deep_copies = [self._deep_copy_item(item) for item, _ in root_drag]
        deleted_spans = [
            (item.address, self._subtree_byte_size(item))
            for item, _ in root_drag
        ]
        snapshot = bytes(script.data)

        try:
            for item, _ in sorted(root_drag, key=lambda x: x[0].address or 0, reverse=True):
                deleted_size = self._subtree_byte_size(item)
                script.delete_commands_range(item.address, item.address + deleted_size)

            if target_item.command is None:
                target_parent = target_item
                obj_id = self._root_item.children.index(target_item.parent)
                insert_address = script.get_function_start(obj_id, target_item.func_id)
            else:
                target_addr = target_item.address
                for span_addr, span_size in deleted_spans:
                    if span_addr < target_item.address:
                        target_addr -= span_size
                if target_item.command.command in EventCommand.conditional_commands:
                    target_parent = target_item
                    insert_address = target_addr + len(target_item.command)
                else:
                    target_parent = target_item.parent
                    insert_address = target_addr + len(target_item.command)

            all_bytes = bytearray()
            for deep_copy in deep_copies:
                all_bytes.extend(self._extract_bytes(deep_copy))

            if all_bytes:
                boundary_ancestors = self._collect_boundary_conditional_ancestors(
                    target_parent, insert_address, deleted_spans=deleted_spans
                )
                shift_at_pos = self._should_shift_starts_at_pos(target_parent, insert_address)
                script.insert_commands(all_bytes, insert_address, shift_at_pos=shift_at_pos)
                self._extend_boundary_jumps(boundary_ancestors, len(all_bytes))
        except ValueError:
            script.data[:] = snapshot
            raise

        self._sync_all_from_backend()
        return True

    def change_location(self, location_id: int):
        self._location_id = location_id
        items = process_script(self._backend.get_script(location_id))
        new_root = CommandItem(name="Root", children=items)
        self.replace_items(new_root)

    def append_function(self, obj_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        script.append_function(obj_id)
        self._sync_all_from_backend()

    def init_function(self, obj_id: int, func_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        script.init_function(obj_id, func_id)
        self._sync_all_from_backend()

    def remove_function(self, obj_id: int, func_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        script.remove_function(obj_id, func_id)
        self._sync_all_from_backend()

    def break_link(self, obj_id: int, func_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        script.break_function_link(obj_id, func_id)
        self._sync_all_from_backend()

    def convert_to_link(self, obj_id: int, func_id: int, target_obj_id: int, target_func_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        script.set_function_link(obj_id, func_id, target_obj_id, target_func_id)
        self._sync_all_from_backend()