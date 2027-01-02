from __future__ import annotations

import weakref

import editorui.commandtotext as c2t
from eventast import (
    CommandNode,
    ConditionalNode,
    EventScript,
    FunctionSlot,
    NodeId,
    ObjectId,
    OwnedFunction,
    STR_OPCODES,
    ScriptLayout,
    ScriptObject,
    Statement,
    materialize_command,
)
from jetsoftime.eventcommand import EventCommand


class CommandItem:
    def __init__(
        self,
        name: str,
        command: EventCommand | None = None,
        address: int | None = None,
        children: list[CommandItem] | None = None,
        *,
        ast_node: ScriptObject | FunctionSlot | Statement | None = None,
        obj_uid: ObjectId | None = None,
        func_id: int | None = None,
        node_id: NodeId | None = None,
    ):
        self.name = name
        self.command = command
        self.address = address
        self.children: list[CommandItem] = children if children is not None else []
        for child in self.children:
            child.parent = self
        self.parent: CommandItem | None = None
        self.is_link: bool = False
        self.is_section_label: bool = False
        self.link_target: tuple[int, int] | None = None  # (obj_id, func_id)
        self.ast_node = ast_node
        self.obj_uid = obj_uid
        self.func_id = func_id
        self.node_id = node_id
        self._source_script_ref: weakref.ref[EventScript] | None = None

    def add_child(self, child: CommandItem) -> None:
        child.parent = self
        self.children.append(child)

    def get_child(self, index: int) -> CommandItem | None:
        if index < len(self.children):
            return self.children[index]
        return None

    def add_children(self, children: list[CommandItem]) -> None:
        for c in children:
            c.parent = self
            self.children.append(c)

    @property
    def row(self) -> int:
        """Get the row number of this item within its parent's children."""
        if self.parent:
            return self.parent.children.index(self)
        return 0


def collect_func_strings(
    stmts: list[Statement],
    script_strings: list[bytearray],
) -> dict[int, bytearray]:
    func_strings: dict[int, bytearray] = {}

    def _walk(nodes: list[Statement]) -> None:
        for stmt in nodes:
            if isinstance(stmt, CommandNode):
                if stmt.command.command in STR_OPCODES and stmt.command.args:
                    idx = stmt.command.args[0]
                    if 0 <= idx < len(script_strings):
                        func_strings[idx] = bytearray(script_strings[idx])
            elif isinstance(stmt, ConditionalNode):
                _walk(stmt.body)

    _walk(stmts)
    return func_strings


def _build_ast_command_items(
    stmts: list[Statement],
    layout: ScriptLayout,
    func_strings: dict[int, bytearray],
) -> list[CommandItem]:
    items: list[CommandItem] = []
    for stmt in stmts:
        addr = layout.node_offset[stmt.node_id]
        cmd = materialize_command(stmt, layout)
        text = c2t.command_to_text(cmd, addr, func_strings)
        item = CommandItem(
            text,
            cmd,
            addr,
            ast_node=stmt,
            node_id=stmt.node_id,
        )
        if isinstance(stmt, ConditionalNode):
            child_items = _build_ast_command_items(stmt.body, layout, func_strings)
            item.add_children(child_items)
        items.append(item)
    return items


def process_script(script: EventScript) -> list[CommandItem]:
    """Project an EventScript AST into CommandItem nodes using its compiled layout."""
    if script.is_corrupt:
        return []

    layout = script.layout()
    result: list[CommandItem] = []

    for obj_idx, obj in enumerate(script.objects):
        object_item = CommandItem(
            f"Object {obj_idx:02X}",
            ast_node=obj,
            obj_uid=obj.uid,
        )

        for func_id, slot in enumerate(obj.slots):
            func_name = get_function_name(func_id)
            if not isinstance(slot, OwnedFunction):
                target = script.resolve_slot_target(obj_idx, func_id)
                # Hide unresolvable arbitrary slots to reduce noise
                if target is None and func_id >= 3:
                    continue
                if target is not None:
                    tgt_obj, tgt_func = target
                    display_name = (
                        f"{func_name} \u2192 Link to "
                        f"Obj {tgt_obj:02X} {get_function_name(tgt_func)}"
                    )
                else:
                    display_name = f"{func_name} \u2192 Link (unresolved)"
                func_item = CommandItem(
                    display_name,
                    ast_node=slot,
                    obj_uid=obj.uid,
                    func_id=func_id,
                )
                func_item.is_link = True
                func_item.link_target = target
                object_item.add_child(func_item)
                continue

            func_item = CommandItem(
                func_name,
                ast_node=slot,
                obj_uid=obj.uid,
                func_id=func_id,
            )
            func_strings = collect_func_strings(slot.body, script.strings)
            children = _build_ast_command_items(slot.body, layout, func_strings)

            if func_id == 0:
                for idx, child in enumerate(children):
                    if child.command is not None and child.command.command == 0x00:
                        if idx + 1 < len(children):
                            sep = CommandItem("─── Idle ───")
                            sep.is_section_label = True
                            children.insert(idx + 1, sep)
                        break

            func_item.add_children(children)
            object_item.add_child(func_item)

        result.append(object_item)
    return result


def get_function_name(num: int) -> str:
    """Get the function name based on its number."""
    if num == 0:
        return "Startup / Idle"
    if num == 1:
        return "Activate"
    if num == 2:
        return "Touch"
    func_id = num - 3
    return f"Function {func_id:02X}"
