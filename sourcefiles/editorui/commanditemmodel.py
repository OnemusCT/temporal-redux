from __future__ import annotations

import weakref

from PyQt6.QtCore import QAbstractItemModel, QMimeData, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont

from editorui.activitylog import ActivityLog
from editorui.commanditem import CommandItem, get_function_name, process_script
from eventast import (
    CompileError,
    ConditionalNode,
    EventScript,
    GotoNode,
    NodeId,
    ObjectId,
    OwnedFunction,
    RawConditionalNode,
    Statement,
    StatementContainer,
    clone_command,
)
from gamebackend import GameBackend
from jetsoftime.eventcommand import EventCommand


def _get_all_commands(root: CommandItem) -> list[CommandItem]:
    commands: list[CommandItem] = []

    def traverse(item: CommandItem) -> None:
        commands.append(item)
        for child in item.children:
            traverse(child)

    traverse(root)
    return commands


def _item_identity_key(item: CommandItem) -> tuple:
    if item.node_id is not None:
        return ("stmt", item.node_id)
    if item.func_id is not None:
        return ("func", item.obj_uid, item.func_id)
    if item.obj_uid is not None:
        return ("obj", item.obj_uid)
    if item.is_section_label:
        return ("sep", item.name)
    return ("fallback", id(item))


def _lis_indices(seq: list[int]) -> set[int]:
    """Return the set of indices in `seq` forming a longest strictly increasing subsequence."""
    if not seq:
        return set()
    tails: list[int] = []
    prev: list[int] = [-1] * len(seq)
    for idx, val in enumerate(seq):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if seq[tails[mid]] < val:
                lo = mid + 1
            else:
                hi = mid
        if lo > 0:
            prev[idx] = tails[lo - 1]
        if lo == len(tails):
            tails.append(idx)
        else:
            tails[lo] = idx
    result: set[int] = set()
    cur = tails[-1]
    while cur != -1:
        result.add(cur)
        cur = prev[cur]
    return result


def _collect_external_jump_fallbacks(
    items: list[CommandItem],
    out: dict[NodeId, tuple[int, int]],
) -> None:
    """Record materialized `(opcode, raw_offset)` for copied Goto/RawConditional nodes
    so cross-script pastes can fall back to `RawRelativeTarget` instead of colliding NodeIds."""
    for item in items:
        if (
            isinstance(item.ast_node, (GotoNode, RawConditionalNode))
            and item.command is not None
            and item.command.args
        ):
            out[item.ast_node.node_id] = (item.command.command, item.command.args[-1])
        if item.children:
            _collect_external_jump_fallbacks(item.children, out)


def _command_item_to_statement(script: EventScript, item: CommandItem) -> Statement:
    """Convert a synthetic CommandItem (without an attached AST Statement) into a Statement."""
    assert item.command is not None
    stmt = script.make_statement(item.command)
    if isinstance(stmt, ConditionalNode):
        stmt.body = [
            _command_item_to_statement(script, child)
            for child in item.children
            if child.command is not None
        ]
    return stmt


class CommandModel(QAbstractItemModel):
    editError = pyqtSignal(str)

    def __init__(
        self,
        root_item: CommandItem,
        parent=None,
        backend: GameBackend | None = None,
        location_id: int | None = None,
    ):
        super().__init__(parent)
        self._root_item = root_item
        self._backend = backend
        self._location_id = location_id
        self._log: ActivityLog | None = None
        self._drag_items: list[tuple[CommandItem, QModelIndex]] = []

    def set_backend(self, backend: GameBackend) -> None:
        self._backend = backend

    def set_log(self, log: ActivityLog | None) -> None:
        self._log = log

    def refresh_from_backend(self) -> None:
        """Incrementally reconcile the tree with the current backend EventScript."""
        self._sync_all_from_backend()

    def is_object_item(self, item: CommandItem) -> bool:
        """Return True if `item` is a top-level Object node in the tree."""
        return item.parent is self._root_item

    def is_function_item(self, item: CommandItem) -> bool:
        """Return True if `item` is a Function slot node under an Object node."""
        return item.parent is not None and item.parent.parent is self._root_item

    def object_index_for_item(self, item: CommandItem) -> int:
        """Return the 0-based object index for a top-level Object node."""
        return self._root_item.children.index(item)

    @staticmethod
    def item_context(item: CommandItem) -> str:
        parts = []
        node = item.parent
        while node is not None and node.parent is not None:
            parts.append(node.name)
            node = node.parent
        return " > ".join(reversed(parts))

    def _get_script(self) -> EventScript | None:
        if self._backend is None or self._location_id is None:
            return None
        return self._backend.get_script(self._location_id)

    def _sync_all_from_backend(self) -> None:
        script = self._get_script()
        if script is None:
            return
        new_items = process_script(script)
        new_root = CommandItem(name="Root", children=new_items)
        self._sync_tree(QModelIndex(), self._root_item, new_root)

    def _update_item_in_place(
        self,
        old_parent_index: QModelIndex,
        row: int,
        old_child: CommandItem,
        new_child: CommandItem,
    ) -> None:
        display_changed = False
        link_changed = False

        if old_child.address != new_child.address:
            old_child.address = new_child.address
            display_changed = True
        if old_child.name != new_child.name:
            old_child.name = new_child.name
            display_changed = True
        if old_child.command != new_child.command:
            old_child.command = new_child.command
            display_changed = True
        if old_child.is_link != new_child.is_link:
            old_child.is_link = new_child.is_link
            link_changed = True
        if old_child.link_target != new_child.link_target:
            old_child.link_target = new_child.link_target
            link_changed = True

        old_child.is_section_label = new_child.is_section_label
        old_child.ast_node = new_child.ast_node
        old_child.obj_uid = new_child.obj_uid
        old_child.func_id = new_child.func_id
        old_child.node_id = new_child.node_id

        child_idx = self.index(row, 0, old_parent_index)
        if display_changed or link_changed:
            roles = [Qt.ItemDataRole.DisplayRole]
            if link_changed:
                roles.extend([Qt.ItemDataRole.ForegroundRole, Qt.ItemDataRole.ToolTipRole])
            self.dataChanged.emit(
                child_idx,
                self.index(row, 1, old_parent_index),
                roles,
            )

        if old_child.children or new_child.children:
            self._sync_tree(child_idx, old_child, new_child)

    def _sync_tree(
        self,
        old_parent_index: QModelIndex,
        old_parent_item: CommandItem,
        new_parent_item: CommandItem,
    ) -> None:
        """Reconcile `old_parent_item.children` against `new_parent_item.children`
        using exact AST identity keys (`ObjectId`, `func_id`, `NodeId`), preserving
        expansion and selection across in-place edits and minimizing Qt row churn."""
        old_list = old_parent_item.children
        new_list = new_parent_item.children

        new_pos: dict[tuple, int] = {
            _item_identity_key(item): j for j, item in enumerate(new_list)
        }

        # Find old items that still belong in this parent and keep a longest
        # increasing subsequence stationary so reorders emit minimal remove+insert.
        common_old_indices: list[int] = []
        common_target_positions: list[int] = []
        for i, item in enumerate(old_list):
            pos = new_pos.get(_item_identity_key(item))
            if pos is not None:
                common_old_indices.append(i)
                common_target_positions.append(pos)

        lis_positions = _lis_indices(common_target_positions)
        stationary_old_indices = {
            common_old_indices[k] for k in lis_positions
        }

        # Pass 1: Remove deleted or displaced rows in contiguous runs (back to front).
        to_remove = [
            i for i in range(len(old_list)) if i not in stationary_old_indices
        ]
        if to_remove:
            runs: list[tuple[int, int]] = []
            run_start = run_end = to_remove[0]
            for idx in to_remove[1:]:
                if idx == run_end + 1:
                    run_end = idx
                else:
                    runs.append((run_start, run_end))
                    run_start = run_end = idx
            runs.append((run_start, run_end))

            for start, end in reversed(runs):
                self.beginRemoveRows(old_parent_index, start, end)
                del old_list[start:end + 1]
                self.endRemoveRows()

        # Pass 2: `old_list` is now a strict subsequence of `new_list`.
        # Walk forward, updating matching items in place and inserting gaps in runs.
        i = 0
        j = 0
        while j < len(new_list):
            if (
                i < len(old_list)
                and _item_identity_key(old_list[i]) == _item_identity_key(new_list[j])
            ):
                self._update_item_in_place(old_parent_index, i, old_list[i], new_list[j])
                i += 1
                j += 1
            else:
                next_old_key = _item_identity_key(old_list[i]) if i < len(old_list) else None
                run_start = j
                while j < len(new_list) and _item_identity_key(new_list[j]) != next_old_key:
                    j += 1
                run_len = j - run_start
                self.beginInsertRows(old_parent_index, i, i + run_len - 1)
                for offset, new_item in enumerate(new_list[run_start:j]):
                    new_item.parent = old_parent_item
                    old_list.insert(i + offset, new_item)
                self.endInsertRows()
                i += run_len

    @staticmethod
    def _has_ancestor_in(item: CommandItem, item_set: set[CommandItem]) -> bool:
        node = item.parent
        while node is not None:
            if node in item_set:
                return True
            node = node.parent
        return False

    @staticmethod
    def _resolve_container(
        script: EventScript,
        parent_item: CommandItem,
    ) -> StatementContainer | None:
        """Resolve a tree parent CommandItem to its live AST StatementContainer by ID."""
        if parent_item.node_id is not None:
            node = script.get_node(parent_item.node_id)
            if isinstance(node, ConditionalNode):
                return node
            return None
        if parent_item.obj_uid is not None and parent_item.func_id is not None:
            obj_idx = script.get_object_index(parent_item.obj_uid)
            slot = script.get_slot(obj_idx, parent_item.func_id)
            if isinstance(slot, OwnedFunction):
                return slot
        return None

    @staticmethod
    def _resolve_insert_target(
        script: EventScript,
        target_item: CommandItem,
    ) -> tuple[StatementContainer, int] | None:
        """Resolve a drop/paste target CommandItem to `(dest_container, dest_index)`.

        - ConditionalNode -> first child of its body `(cond, 0)`
        - Any other Statement -> immediately after it `(parent_container, idx + 1)`
        - OwnedFunction -> start of function body `(slot, 0)`
        """
        if target_item.is_section_label or target_item.is_link:
            return None
        if target_item.node_id is not None:
            container, idx, node = script.find_node(target_item.node_id)
            if isinstance(node, ConditionalNode):
                return (node, 0)
            return (container, idx + 1)
        if target_item.obj_uid is not None and target_item.func_id is not None:
            obj_idx = script.get_object_index(target_item.obj_uid)
            slot = script.get_slot(obj_idx, target_item.func_id)
            if isinstance(slot, OwnedFunction):
                return (slot, 0)
        return None

    @staticmethod
    def _tree_pos_to_ast_index(parent_item: CommandItem, position: int) -> int:
        """Convert a Qt child row index to an AST `body` index, ignoring section labels."""
        labels_before = sum(
            1 for child in parent_item.children[:position] if child.is_section_label
        )
        return max(0, position - labels_before)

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

        script = self._get_script()
        if script is None:
            return False

        obj_uids: list[ObjectId] = []
        stmt_items: list[CommandItem] = []
        for idx in root_indexes:
            item: CommandItem = idx.internalPointer()
            if item.command is None and item.parent == self._root_item and item.obj_uid is not None:
                obj_uids.append(item.obj_uid)
            elif item.node_id is not None:
                stmt_items.append(item)

        if not obj_uids and not stmt_items:
            return False

        log_entries = [
            (item.address, item.command, self.item_context(item))
            for item in sorted(
                stmt_items,
                key=lambda it: it.address if it.address is not None else -1,
                reverse=True,
            )
            if item.command is not None
        ]

        with script.transaction():
            if stmt_items:
                script.delete_nodes([it.node_id for it in stmt_items if it.node_id is not None])
            if obj_uids:
                obj_indices = sorted(
                    (script.get_object_index(uid) for uid in obj_uids),
                    reverse=True,
                )
                for obj_idx in obj_indices:
                    script.delete_object(obj_idx)

        if self._log is not None:
            for addr, cmd, ctx in log_entries:
                self._log.log_command_delete(self._location_id, addr, cmd, ctx)

        self._sync_all_from_backend()
        return True

    def update_command(self, item: CommandItem, new_command: EventCommand) -> None:
        script = self._get_script()
        if script is None or item.node_id is None:
            return

        old_addr = item.address
        old_cmd = item.command
        context = self.item_context(item)

        with script.transaction():
            updated_stmt = script.replace_statement(item.node_id, new_command)

        if self._log is not None:
            mat_cmd = script.materialize_command(updated_stmt)
            self._log.log_command_update(
                self._location_id,
                old_addr,
                old_cmd,
                mat_cmd,
                context,
            )

        self._sync_all_from_backend()

    def insert_command(
        self,
        parent_index: QModelIndex,
        position: int,
        command: EventCommand,
    ) -> bool:
        script = self._get_script()
        if script is None:
            return False
        parent_item = (
            self._root_item if not parent_index.isValid() else parent_index.internalPointer()
        )
        container = self._resolve_container(script, parent_item)
        if container is None:
            return False
        ast_index = self._tree_pos_to_ast_index(parent_item, position)
        clamped_index = min(ast_index, len(container.body))

        with script.transaction():
            inserted_stmt = script.insert_command(container, clamped_index, command)

        if self._log is not None:
            inserted_addr = script.layout().node_offset[inserted_stmt.node_id]
            _ctx_item = CommandItem("", command, inserted_addr)
            _ctx_item.parent = parent_item
            self._log.log_command_insert(
                self._location_id,
                inserted_addr,
                command,
                self.item_context(_ctx_item),
            )

        self._sync_all_from_backend()
        return True

    def delete_command(self, index: QModelIndex) -> bool:
        return self._delete_root_items([index])

    def delete_items(self, indexes: list[QModelIndex]) -> bool:
        return self._delete_root_items(indexes)

    def _deep_copy_item(
        self,
        item: CommandItem,
        cloned_stmt: Statement | None = None,
    ) -> CommandItem:
        new_command = clone_command(item.command) if item.command is not None else None
        new_item = CommandItem(
            name=item.name,
            command=new_command,
            address=item.address,
            ast_node=cloned_stmt,
            node_id=cloned_stmt.node_id if cloned_stmt is not None else None,
        )
        if isinstance(cloned_stmt, ConditionalNode) and len(cloned_stmt.body) == len(item.children):
            for child, child_stmt in zip(item.children, cloned_stmt.body):
                new_item.add_child(self._deep_copy_item(child, child_stmt))
        else:
            for child in item.children:
                new_item.add_child(self._deep_copy_item(child))
        return new_item

    def copy_items(self, indexes: list[QModelIndex]) -> list[tuple[CommandItem, int]]:
        if not indexes:
            return []
        col0 = [
            idx for idx in indexes
            if idx.isValid() and idx.column() == 0 and idx.internalPointer().command is not None
        ]
        selected_items = {idx.internalPointer() for idx in col0}
        root_indexes = [
            idx for idx in col0
            if not self._has_ancestor_in(idx.internalPointer(), selected_items)
        ]
        if not root_indexes:
            return []

        root_indexes.sort(
            key=lambda idx: idx.internalPointer().address
            if idx.internalPointer().address is not None
            else 0
        )
        addrs = [
            idx.internalPointer().address
            for idx in root_indexes
            if idx.internalPointer().address is not None
        ]
        base_addr = min(addrs) if addrs else 0

        script = self._get_script()
        cloned_stmts: list[Statement | None]
        if script is not None and all(idx.internalPointer().node_id is not None for idx in root_indexes):
            cloned_stmts = list(
                script.clone_statements([idx.internalPointer().node_id for idx in root_indexes])
            )
        else:
            cloned_stmts = [None] * len(root_indexes)

        source_ref = weakref.ref(script) if script is not None else None
        copied_items: list[tuple[CommandItem, int]] = []
        for index, cloned_stmt in zip(root_indexes, cloned_stmts):
            item: CommandItem = index.internalPointer()
            copied_item = self._deep_copy_item(item, cloned_stmt)
            copied_item._source_script_ref = source_ref
            addr_offset = (item.address - base_addr) if item.address is not None else 0
            copied_items.append((copied_item, addr_offset))
        return copied_items

    def cut_items(self, indexes: list[QModelIndex]) -> list[tuple[CommandItem, int]]:
        copied_items = self.copy_items(indexes)
        self._delete_root_items(indexes)
        return copied_items

    def paste_items(
        self,
        items: list[tuple[CommandItem, int]],
        target_index: QModelIndex,
    ) -> bool:
        if not items or not target_index.isValid():
            return False
        script = self._get_script()
        if script is None:
            return False

        target_item: CommandItem = target_index.internalPointer()
        resolved = self._resolve_insert_target(script, target_item)
        if resolved is None:
            return False
        dest_container, dest_index = resolved

        clipboard_items = [item for item, _ in items]
        all_have_ast = all(isinstance(it.ast_node, Statement) for it in clipboard_items)
        if not all_have_ast and not any(it.command is not None for it in clipboard_items):
            return False

        with script.transaction():
            if all_have_ast:
                same_script = all(
                    it._source_script_ref is not None and it._source_script_ref() is script
                    for it in clipboard_items
                )
                external_fallbacks: dict[NodeId, tuple[int, int]] = {}
                _collect_external_jump_fallbacks(clipboard_items, external_fallbacks)
                stmts_to_insert = script.clone_detached(
                    [it.ast_node for it in clipboard_items if isinstance(it.ast_node, Statement)],
                    external_fallbacks=external_fallbacks,
                    keep_live_targets=same_script,
                )
            else:
                stmts_to_insert = [
                    _command_item_to_statement(script, it)
                    for it in clipboard_items
                    if it.command is not None
                ]

            script.insert_statements(dest_container, dest_index, stmts_to_insert)

        self._sync_all_from_backend()
        return True

    def get_index_for_item(self, item: CommandItem | None) -> QModelIndex:
        if item == self._root_item or item is None:
            return QModelIndex()
        if item.parent == self._root_item:
            try:
                row = self._root_item.children.index(item)
                return self.createIndex(row, 0, item)
            except ValueError:
                return QModelIndex()
        parent = item.parent
        if parent is None:
            return QModelIndex()
        try:
            row = parent.children.index(item)
            parent_index = self.get_index_for_item(parent)
            return self.index(row, 0, parent_index)
        except ValueError:
            return QModelIndex()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid() and parent.column() != 0:
            return 0
        if not parent.isValid():
            return len(self._root_item.children)
        parent_item: CommandItem = parent.internalPointer()
        return len(parent_item.children)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 2

    def data(self, index: QModelIndex, role: Qt.ItemDataRole):
        if not index.isValid():
            return None
        item: CommandItem = index.internalPointer()
        if item.is_section_label:
            if role == Qt.ItemDataRole.DisplayRole:
                return item.name if index.column() == 1 else ""
            if role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor("#888888"))
            if role == Qt.ItemDataRole.FontRole:
                font = QFont()
                font.setItalic(True)
                return font
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if index.column() == 1:
                return item.name
            if index.column() == 0:
                return f"0x{item.address:02X}" if item.address is not None else ""
        if role == Qt.ItemDataRole.ForegroundRole and item.is_link:
            return QBrush(QColor("#888888"))
        if role == Qt.ItemDataRole.ToolTipRole and item.is_link:
            if item.link_target is not None:
                tgt_obj, tgt_func = item.link_target
                return f"Shares bytecode with Obj {tgt_obj:02X} {get_function_name(tgt_func)}"
            return "Unresolved link"
        return None

    def headerData(self, section: int, orientation: Qt.Orientation, role: Qt.ItemDataRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return ["Address", "Command"][section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        item: CommandItem = index.internalPointer()
        if item.is_section_label:
            return Qt.ItemFlag.ItemIsEnabled
        item_flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if item.command is not None:
            item_flags |= Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsDropEnabled
        elif item.func_id is not None and not item.is_link:
            item_flags |= Qt.ItemFlag.ItemIsDropEnabled
        return item_flags

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:
        if not self.hasIndex(row, column, parent):
            return QModelIndex()
        parent_item = self._root_item if not parent.isValid() else parent.internalPointer()
        child_item = parent_item.get_child(row)
        if child_item is not None:
            return self.createIndex(row, column, child_item)
        return QModelIndex()

    def parent(self, index: QModelIndex) -> QModelIndex:
        if not index.isValid():
            return QModelIndex()
        child_item: CommandItem = index.internalPointer()
        parent_item = child_item.parent
        if parent_item is None or parent_item == self._root_item:
            return QModelIndex()
        row = parent_item.parent.children.index(parent_item) if parent_item.parent is not None else 0
        return self.createIndex(row, 0, parent_item)

    def replace_items(self, new_root_item: CommandItem) -> None:
        self.beginResetModel()

        def setup_parents(item: CommandItem, parent: CommandItem) -> None:
            item.parent = parent
            for child in item.children:
                setup_parents(child, item)

        for child in new_root_item.children:
            setup_parents(child, new_root_item)
        self._root_item = new_root_item
        self.endResetModel()

    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        return ['application/x-commanditem']

    def mimeData(self, indexes: list[QModelIndex]) -> QMimeData:
        mime_data = QMimeData()
        selected_items = [
            (index.internalPointer(), index)
            for index in indexes
            if index.isValid() and index.column() == 0
        ]
        mime_data.setData('application/x-commanditem', bytes(str(id(selected_items)), 'utf-8'))
        self._drag_items = selected_items
        return mime_data

    def canDropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        if not data.hasFormat('application/x-commanditem'):
            return False
        if not hasattr(self, '_drag_items') or not self._drag_items:
            return False
        if not parent.isValid():
            return False
        target_item: CommandItem = parent.internalPointer()
        if target_item.is_section_label or target_item.is_link:
            return False
        # Only commands and real function nodes may receive drops
        if target_item.command is None and target_item.func_id is None:
            return False
        for item, _ in self._drag_items:
            if item.command is None or item.node_id is None:
                return False
            current = target_item
            while current is not None:
                if current == item:
                    return False
                current = current.parent
        return True

    def dropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex,
    ) -> bool:
        if not self.canDropMimeData(data, action, row, column, parent):
            return False
        if action == Qt.DropAction.IgnoreAction:
            return True

        script = self._get_script()
        if script is None:
            return False

        try:
            target_item: CommandItem = parent.internalPointer()
            resolved = self._resolve_insert_target(script, target_item)
            if resolved is None:
                return False
            dest_container, dest_index = resolved

            drag_item_set = {item for item, _ in self._drag_items}
            root_items = [
                item
                for item, _ in self._drag_items
                if item.parent is not None
                and item.node_id is not None
                and not self._has_ancestor_in(item, drag_item_set)
            ]
            root_node_ids = [item.node_id for item in root_items if item.node_id is not None]
            if not root_node_ids:
                return False

            move_log_info = [
                (item.node_id, item.address, item.command)
                for item in root_items
                if item.node_id is not None and item.command is not None
            ]
            target_context = self.item_context(target_item)

            try:
                with script.transaction():
                    script.move_nodes(root_node_ids, dest_container, dest_index)
            except CompileError as e:
                self.editError.emit(str(e))
                return False

            if self._log is not None:
                lay = script.layout()
                for nid, from_addr, cmd in move_log_info:
                    to_addr = lay.node_offset.get(nid, 0)
                    self._log.log_command_move(
                        self._location_id,
                        from_addr if from_addr is not None else 0,
                        to_addr,
                        cmd,
                        target_context,
                    )

            self._sync_all_from_backend()
            return True
        finally:
            self._drag_items = []

    def change_location(self, location_id: int) -> None:
        self._location_id = location_id
        items = process_script(self._backend.get_script(location_id))
        new_root = CommandItem(name="Root", children=items)
        self.replace_items(new_root)

    def append_object(self) -> int:
        script = self._backend.get_script(self._location_id)
        with script.transaction():
            new_obj_idx = script.append_object()
        self._sync_all_from_backend()
        return new_obj_idx

    def append_function(self, obj_id: int) -> int:
        script = self._backend.get_script(self._location_id)
        with script.transaction():
            new_func_id = script.append_function(obj_id)
        self._sync_all_from_backend()
        return new_func_id

    def init_function(self, obj_id: int, func_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        with script.transaction():
            script.init_function(obj_id, func_id)
        self._sync_all_from_backend()

    def remove_function(self, obj_id: int, func_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        with script.transaction():
            script.remove_function(obj_id, func_id)
        self._sync_all_from_backend()

    def break_link(self, obj_id: int, func_id: int) -> None:
        script = self._backend.get_script(self._location_id)
        with script.transaction():
            script.break_function_link(obj_id, func_id)
        self._sync_all_from_backend()

    def convert_to_link(
        self,
        obj_id: int,
        func_id: int,
        target_obj_id: int,
        target_func_id: int,
    ) -> None:
        script = self._backend.get_script(self._location_id)
        with script.transaction():
            script.set_function_link(obj_id, func_id, target_obj_id, target_func_id)
        self._sync_all_from_backend()
