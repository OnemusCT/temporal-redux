"""EventScript AST container, transactional mutation API, and script helpers."""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
import hashlib
from pathlib import Path
from typing import TypeAlias
import warnings

from jetsoftime import ctstrings
from jetsoftime.ctdecompress import decompress
from jetsoftime.eventcommand import EventCommand as EC, Platform

from eventast.compiler import compile_event_script, materialize_command
from eventast.nodes import (
    BytesLike,
    CommandNode,
    CompileError,
    CompiledScript,
    ConditionalNode,
    EmptyPointerStrategy,
    EmptySlot,
    FUNCTIONS_PER_OBJECT,
    FunctionEndTarget,
    FunctionEntryTarget,
    FunctionLink,
    FunctionSlot,
    GotoNode,
    JumpTarget,
    MAX_PC_OBJECTS,
    MAX_SNES_OBJECTS,
    MidInstructionTarget,
    NodeId,
    NodeTarget,
    OBJ_CALL_OPCODES,
    OBJ_REF_OPCODES,
    ObjectId,
    ObjectLimitError,
    OwnedFunction,
    RawConditionalNode,
    RawRelativeTarget,
    STR_OPCODES,
    ScriptEndTarget,
    ScriptLayout,
    ScriptObject,
    Statement,
    StatementEntryTarget,
    clone_command,
    is_conditional_command,
    is_goto_command,
)
from eventast.parser import attach_snes_strings, parse_event_script, parse_flux_file

StatementContainer: TypeAlias = OwnedFunction | ConditionalNode


def _remap_jump_target(
    target: JumpTarget,
    id_map: dict[NodeId, NodeId],
    obj_uid_remap: tuple[ObjectId, ObjectId] | None = None,
    external_fallback: tuple[int, int] | None = None,
    live_node_ids: set[NodeId] | None = None,
    live_funcs: set[tuple[ObjectId, int]] | None = None,
) -> JumpTarget:
    if isinstance(target, NodeTarget):
        if target.node_id in id_map:
            return NodeTarget(id_map[target.node_id])
        if live_node_ids is not None and target.node_id in live_node_ids:
            return target
        if external_fallback is not None:
            return RawRelativeTarget(external_fallback[0], external_fallback[1])
        return target
    if isinstance(target, MidInstructionTarget):
        if target.node_id in id_map:
            return MidInstructionTarget(id_map[target.node_id], target.byte_offset)
        if live_node_ids is not None and target.node_id in live_node_ids:
            return target
        if external_fallback is not None:
            return RawRelativeTarget(external_fallback[0], external_fallback[1])
        return target
    if isinstance(target, FunctionEndTarget):
        if obj_uid_remap is not None and target.object_uid == obj_uid_remap[0]:
            return FunctionEndTarget(obj_uid_remap[1], target.func_id)
        if live_funcs is not None and (target.object_uid, target.func_id) in live_funcs:
            return target
        if external_fallback is not None:
            return RawRelativeTarget(external_fallback[0], external_fallback[1])
        return target
    return target


def _clone_statement(
    stmt: Statement,
    id_map: dict[NodeId, NodeId] | None = None,
    obj_uid_remap: tuple[ObjectId, ObjectId] | None = None,
    external_fallbacks: dict[NodeId, tuple[int, int]] | None = None,
    live_node_ids: set[NodeId] | None = None,
    live_funcs: set[tuple[ObjectId, int]] | None = None,
) -> Statement:
    """Deep-clone a Statement, optionally remapping NodeIds and jump targets."""
    new_id = id_map[stmt.node_id] if id_map is not None else stmt.node_id
    fallback = external_fallbacks.get(stmt.node_id) if external_fallbacks is not None else None
    match stmt:
        case CommandNode(command=cmd):
            return CommandNode(node_id=new_id, command=clone_command(cmd))
        case ConditionalNode(condition=cond, body=body, zero_jump_raw=zero_raw):
            return ConditionalNode(
                node_id=new_id,
                condition=clone_command(cond),
                body=[
                    _clone_statement(
                        child,
                        id_map,
                        obj_uid_remap,
                        external_fallbacks,
                        live_node_ids,
                        live_funcs,
                    )
                    for child in body
                ],
                zero_jump_raw=zero_raw,
            )
        case GotoNode(target=target, original_opcode=orig_op):
            remapped = (
                _remap_jump_target(
                    target, id_map, obj_uid_remap, fallback, live_node_ids, live_funcs
                )
                if id_map is not None
                else target
            )
            return GotoNode(
                node_id=new_id,
                target=remapped,
                original_opcode=orig_op,
            )
        case RawConditionalNode(condition=cond, target=target):
            remapped = (
                _remap_jump_target(
                    target, id_map, obj_uid_remap, fallback, live_node_ids, live_funcs
                )
                if id_map is not None
                else target
            )
            return RawConditionalNode(
                node_id=new_id,
                condition=clone_command(cond),
                target=remapped,
            )
        case _:
            raise TypeError(f"Unknown Statement type: {type(stmt)!r}")


def _clone_slot_preserve_ids(slot: FunctionSlot) -> FunctionSlot:
    if isinstance(slot, OwnedFunction):
        return OwnedFunction(
            body=[_clone_statement(stmt) for stmt in slot.body],
            trailing_raw=slot.trailing_raw,
        )
    if isinstance(slot, EmptySlot):
        return EmptySlot(pointer_strategy=slot.pointer_strategy)
    if isinstance(slot, FunctionLink):
        return FunctionLink(target=slot.target)
    raise TypeError(f"Unknown FunctionSlot type: {type(slot)!r}")


def _clone_object_preserve_ids(obj: ScriptObject) -> ScriptObject:
    return ScriptObject(
        uid=obj.uid,
        slots=[_clone_slot_preserve_ids(slot) for slot in obj.slots],
    )


def _walk_statements(stmts: list[Statement]) -> Iterator[Statement]:
    for stmt in stmts:
        yield stmt
        if isinstance(stmt, ConditionalNode):
            yield from _walk_statements(stmt.body)


def _collect_subtree_ids(stmt: Statement, out: set[NodeId]) -> None:
    out.add(stmt.node_id)
    if isinstance(stmt, ConditionalNode):
        for child in stmt.body:
            _collect_subtree_ids(child, out)


def _sanitize_edit_target(
    target: JumpTarget | None,
    *,
    stacklevel: int = 3,
) -> JumpTarget | None:
    """Prevent edits from creating new MidInstructionTargets; snap to command start and warn."""
    if isinstance(target, MidInstructionTarget):
        warnings.warn(
            f"Edits cannot create MidInstructionTarget (node {target.node_id} "
            f"+{target.byte_offset}); snapped to start of node {target.node_id}.",
            UserWarning,
            stacklevel=stacklevel,
        )
        return NodeTarget(target.node_id)
    return target


class EventScript:
    """Structured AST representation of a Chrono Trigger location event script.

    Mutation methods invalidate the cached layout automatically. Callers that
    mutate public AST containers (`objects`, `OwnedFunction.body`,
    `ConditionalNode.body`, or `CommandNode.command`) directly must call
    `mark_dirty()` so `layout()` and `materialize_command()` recompute.
    """

    _flux_path: Path = Path(__file__).resolve().parent.parent / "jetsoftime" / "flux"

    def __init__(
        self,
        platform: Platform = Platform.SNES,
        objects: list[ScriptObject] | None = None,
        strings: list[bytearray] | None = None,
        modified_strings: bool = False,
        raw_passthrough: bytearray | None = None,
    ):
        self.platform: Platform = platform
        self.objects: list[ScriptObject] = objects if objects is not None else []
        self.strings: list[bytearray] = strings if strings is not None else []
        self.modified_strings: bool = modified_strings
        self.raw_passthrough: bytearray | None = raw_passthrough

        self._next_obj_id: int = (
            max((int(obj.uid) for obj in self.objects), default=-1) + 1
        )
        self._next_node_id: int = (
            max((int(stmt.node_id) for stmt in self.iter_statements()), default=-1) + 1
        )
        self._cached_compiled: CompiledScript | None = None

    # ------------------------------------------------------------------ #
    # Internal validation guards                                         #
    # ------------------------------------------------------------------ #

    def _require_mutable(self) -> None:
        if self.raw_passthrough is not None:
            raise ValueError("Cannot mutate a corrupt raw-passthrough script.")

    def _check_object_capacity(self) -> None:
        max_objects = (
            MAX_SNES_OBJECTS if self.platform == Platform.SNES else MAX_PC_OBJECTS
        )
        if len(self.objects) >= max_objects:
            raise ObjectLimitError("No room for additional objects.")

    def _validate_obj_idx(self, obj_idx: int, *, allow_end: bool = False) -> None:
        upper = len(self.objects) if allow_end else len(self.objects) - 1
        if not (0 <= obj_idx <= upper):
            raise IndexError(f"Object index {obj_idx} out of range (0..{upper})")

    def _validate_func_id(self, func_id: int) -> None:
        if not (0 <= func_id < FUNCTIONS_PER_OBJECT):
            raise ValueError(f"Invalid function id: {func_id}")

    # ------------------------------------------------------------------ #
    # ID allocation & layout cache                                       #
    # ------------------------------------------------------------------ #

    def allocate_object_id(self) -> ObjectId:
        oid = ObjectId(self._next_obj_id)
        self._next_obj_id += 1
        return oid

    def allocate_node_id(self) -> NodeId:
        nid = NodeId(self._next_node_id)
        self._next_node_id += 1
        return nid

    def mark_dirty(self) -> None:
        """Invalidate any cached compilation output after an AST mutation."""
        self._cached_compiled = None

    @property
    def num_objects(self) -> int:
        if self.raw_passthrough is not None:
            return self.raw_passthrough[0] if self.raw_passthrough else 0
        return len(self.objects)

    @property
    def is_corrupt(self) -> bool:
        return self.raw_passthrough is not None

    # ------------------------------------------------------------------ #
    # Factory constructors                                               #
    # ------------------------------------------------------------------ #

    @classmethod
    def from_bytes(cls, raw: BytesLike, platform: Platform = Platform.SNES) -> EventScript:
        """Parse a raw decompressed packet (count byte + pointer table + bytecode)."""
        return parse_event_script(raw, platform)

    @classmethod
    def from_rom(cls, rom: BytesLike, ptr: int) -> EventScript:
        """Decompress an event packet at `ptr` in `rom`, parse its AST, and load strings."""
        raw = decompress(rom, ptr)
        script = parse_event_script(raw, Platform.SNES)
        if not script.is_corrupt:
            attach_snes_strings(script, rom)
        return script

    @classmethod
    def from_rom_location(
        cls,
        rom: BytesLike,
        loc_id: int,
        event_ptr_st: int | None = None,
    ) -> EventScript:
        """Read and parse the event script for a SNES location ID."""
        from jetsoftime.ctevent import DEFAULT_EVENT_PTR_ST, get_loc_event_ptr

        table_addr = DEFAULT_EVENT_PTR_ST if event_ptr_st is None else event_ptr_st
        ptr = get_loc_event_ptr(rom, loc_id, table_addr)
        return cls.from_rom(rom, ptr)

    @classmethod
    def from_pc_data(cls, raw: BytesLike) -> EventScript:
        """Parse a PC Atel_*.dat event script (strings are attached by PcBackend)."""
        return parse_event_script(raw, Platform.PC)

    @classmethod
    def from_flux(cls, filename: Path | str) -> EventScript:
        """Read a Temporal Flux (.flux) file into an EventScript."""
        parts = Path(filename).parts
        if parts and parts[0] == "flux":
            parts = parts[1:]
        flux_path = Path(cls._flux_path, *parts)
        if not flux_path.exists() and Path(filename).exists():
            flux_path = Path(filename)
        return parse_flux_file(flux_path)

    # ------------------------------------------------------------------ #
    # Compilation & layout queries                                       #
    # ------------------------------------------------------------------ #

    def compile(self) -> CompiledScript:
        """Lower the AST to bytecode fresh and refresh the cached compilation."""
        compiled = compile_event_script(self)
        self._cached_compiled = compiled
        return compiled

    def layout(self) -> ScriptLayout:
        """Return the cached ScriptLayout, compiling once if dirty."""
        if self._cached_compiled is None:
            self._cached_compiled = compile_event_script(self)
        return self._cached_compiled.layout

    def to_packet_bytes(self) -> bytearray:
        """Return a fresh packet bytearray (num_objects byte + data), compiling if dirty."""
        if self._cached_compiled is None:
            self._cached_compiled = compile_event_script(self)
        return self._cached_compiled.to_packet_bytes()

    def materialize_command(self, stmt: Statement) -> EC:
        """Return `stmt`'s effective EventCommand with live compiled jump args."""
        return materialize_command(stmt, self.layout())

    # ------------------------------------------------------------------ #
    # Transactional safety                                               #
    # ------------------------------------------------------------------ #

    @contextmanager
    def transaction(self) -> Iterator[EventScript]:
        """Execute one or more AST mutations atomically.

        Snapshots the AST and string table on entry, validates layout via
        `compile()` on normal exit, and restores the snapshot verbatim if any
        exception is raised.

        Note: On rollback, `self.objects` and `self.strings` are replaced with
        the snapshot copies, so references to AST nodes held across a failed
        transaction become detached.
        """
        snap_objects = [_clone_object_preserve_ids(obj) for obj in self.objects]
        snap_strings = [type(s)(s) for s in self.strings]
        snap_modified_strings = self.modified_strings
        snap_next_obj = self._next_obj_id
        snap_next_node = self._next_node_id
        snap_passthrough = (
            bytearray(self.raw_passthrough) if self.raw_passthrough is not None else None
        )
        snap_compiled = self._cached_compiled
        try:
            yield self
            self.compile()
        except Exception:
            self.objects = snap_objects
            self.strings = snap_strings
            self.modified_strings = snap_modified_strings
            self._next_obj_id = snap_next_obj
            self._next_node_id = snap_next_node
            self.raw_passthrough = snap_passthrough
            self._cached_compiled = snap_compiled
            raise

    # ------------------------------------------------------------------ #
    # Tree traversal & lookups                                           #
    # ------------------------------------------------------------------ #

    def get_object(self, obj_idx: int) -> ScriptObject:
        return self.objects[obj_idx]

    def get_object_index(self, obj_uid: ObjectId) -> int:
        for idx, obj in enumerate(self.objects):
            if obj.uid == obj_uid:
                return idx
        raise KeyError(f"ObjectId {obj_uid} not found")

    def get_slot(self, obj_idx: int, func_id: int) -> FunctionSlot:
        return self.objects[obj_idx].slots[func_id]

    def get_owned_function(self, obj_idx: int, func_id: int) -> OwnedFunction:
        slot = self.objects[obj_idx].slots[func_id]
        if not isinstance(slot, OwnedFunction):
            raise ValueError(f"Obj {obj_idx:02X} Func {func_id:X} is not an OwnedFunction")
        return slot

    def iter_statements(self) -> Iterator[Statement]:
        """Yield every Statement across all objects and OwnedFunctions in execution order."""
        for obj in self.objects:
            for slot in obj.slots:
                if isinstance(slot, OwnedFunction):
                    yield from _walk_statements(slot.body)

    def iter_function_statements(self, obj_idx: int, func_id: int) -> Iterator[Statement]:
        """Yield every Statement in a specific OwnedFunction in execution order."""
        func = self.get_owned_function(obj_idx, func_id)
        yield from _walk_statements(func.body)

    def find_node(self, node_id: NodeId) -> tuple[StatementContainer, int, Statement]:
        """Locate `(parent_container, index_in_body, statement)` for `node_id`."""
        def _search(
            container: StatementContainer,
        ) -> tuple[StatementContainer, int, Statement] | None:
            for idx, stmt in enumerate(container.body):
                if stmt.node_id == node_id:
                    return (container, idx, stmt)
                if isinstance(stmt, ConditionalNode):
                    found = _search(stmt)
                    if found is not None:
                        return found
            return None

        for obj in self.objects:
            for slot in obj.slots:
                if isinstance(slot, OwnedFunction):
                    found = _search(slot)
                    if found is not None:
                        return found

        raise KeyError(f"NodeId {node_id} not found")

    def get_node(self, node_id: NodeId) -> Statement:
        _, _, stmt = self.find_node(node_id)
        return stmt

    def find_node_owner(self, node_id: NodeId) -> tuple[int, int]:
        """Return `(obj_idx, func_id)` of the OwnedFunction containing `node_id`."""
        for obj_idx, obj in enumerate(self.objects):
            for func_id, slot in enumerate(obj.slots):
                if isinstance(slot, OwnedFunction):
                    for stmt in _walk_statements(slot.body):
                        if stmt.node_id == node_id:
                            return (obj_idx, func_id)
        raise KeyError(f"NodeId {node_id} not found")

    def resolve_slot_target(self, obj_idx: int, func_id: int) -> tuple[int, int] | None:
        """If slot `(obj_idx, func_id)` is an EmptySlot or FunctionLink pointing to
        an OwnedFunction entry, return `(target_obj_idx, target_func_id)`, else None."""
        self._validate_obj_idx(obj_idx)
        self._validate_func_id(func_id)
        obj = self.objects[obj_idx]
        slot = obj.slots[func_id]
        if isinstance(slot, OwnedFunction):
            return None

        if isinstance(slot, EmptySlot):
            if slot.pointer_strategy == EmptyPointerStrategy.PREV_REAL:
                for prev_f in range(func_id - 1, -1, -1):
                    if isinstance(obj.slots[prev_f], OwnedFunction):
                        return (obj_idx, prev_f)
                if func_id == 0:
                    return None
                return self.resolve_slot_target(obj_idx, 0)
            if slot.pointer_strategy == EmptyPointerStrategy.STARTUP:
                if func_id == 0:
                    return None
                if isinstance(obj.slots[0], OwnedFunction):
                    return (obj_idx, 0)
                return self.resolve_slot_target(obj_idx, 0)
            return None  # END_OF_SCRIPT has no owning function target

        if isinstance(slot, FunctionLink):
            if isinstance(slot.target, FunctionEntryTarget):
                try:
                    tgt_obj_idx = self.get_object_index(slot.target.object_uid)
                except KeyError:
                    return None
                if isinstance(self.objects[tgt_obj_idx].slots[slot.target.func_id], OwnedFunction):
                    return (tgt_obj_idx, slot.target.func_id)
            return None

        return None

    def resolve_address_to_target(
        self,
        target_addr: int,
        *,
        fallback_opcode: int = 0x10,
        fallback_raw_offset: int = 0,
    ) -> JumpTarget:
        """Convert an absolute bytecode address (e.g. from GotoMenu) into a symbolic JumpTarget.

        Edits never create new MidInstructionTargets: if `target_addr` falls
        strictly inside a command's bytes, emits a `UserWarning` and snaps the
        target to the start of that command (`NodeTarget`).
        """
        lay = self.layout()
        for nid, offset in lay.node_offset.items():
            if offset == target_addr:
                return NodeTarget(nid)
        if target_addr == lay.script_end:
            return ScriptEndTarget()
        for nid, offset in lay.node_offset.items():
            hdr_len = lay.node_size[nid] - lay.cond_body_size.get(nid, 0)
            if offset < target_addr < offset + hdr_len:
                warnings.warn(
                    f"Jump target 0x{target_addr:04X} falls mid-instruction inside "
                    f"node {nid} (0x{offset:04X}..0x{offset + hdr_len:04X}); "
                    f"snapped to command start at 0x{offset:04X}.",
                    UserWarning,
                    stacklevel=2,
                )
                return NodeTarget(nid)
        return RawRelativeTarget(fallback_opcode, fallback_raw_offset)

    # ------------------------------------------------------------------ #
    # Statement construction & mutation API                              #
    # ------------------------------------------------------------------ #

    def make_statement(
        self,
        cmd: EC,
        *,
        target: JumpTarget | None = None,
        node_id: NodeId | None = None,
    ) -> Statement:
        """Build a Statement node from an EventCommand, allocating a fresh NodeId if omitted."""
        nid = self.allocate_node_id() if node_id is None else node_id
        copied = clone_command(cmd)
        if is_conditional_command(copied):
            copied.args[-1] = 1
            return ConditionalNode(node_id=nid, condition=copied, body=[])
        if is_goto_command(copied):
            sanitized = _sanitize_edit_target(target, stacklevel=3)
            resolved_target = (
                sanitized
                if sanitized is not None
                else RawRelativeTarget(copied.command, copied.args[-1])
            )
            return GotoNode(node_id=nid, target=resolved_target, original_opcode=copied.command)
        return CommandNode(node_id=nid, command=copied)

    def insert_statements(
        self,
        container: StatementContainer,
        index: int,
        statements: Sequence[Statement],
    ) -> None:
        """Insert one or more Statement nodes into `container.body` at `index`."""
        self._require_mutable()
        if not (0 <= index <= len(container.body)):
            raise IndexError(
                f"Insert index {index} out of range (0..{len(container.body)})"
            )
        if not statements:
            return
        if isinstance(container, ConditionalNode):
            container.zero_jump_raw = False
        container.body[index:index] = list(statements)
        self.mark_dirty()

    def insert_command(
        self,
        container: StatementContainer,
        index: int,
        cmd: EC,
        *,
        target: JumpTarget | None = None,
    ) -> Statement:
        """Construct a Statement from `cmd` and insert it into `container.body` at `index`."""
        self._require_mutable()
        stmt = self.make_statement(cmd, target=target)
        self.insert_statements(container, index, [stmt])
        return stmt

    def replace_statement(
        self,
        node_id: NodeId,
        new_cmd: EC,
        *,
        target: JumpTarget | None = None,
    ) -> Statement:
        """Replace the command on `node_id` in place, preserving `node_id` so all
        forward/backward Gotos and mid-function links stay attached to it.

        - Conditional -> Conditional: updates condition, preserves body intact.
        - RawConditional -> Conditional: updates condition, preserves raw jump target.
        - Command/Goto -> Conditional: creates empty ConditionalNode(node_id).
        - Conditional -> Command/Goto: promotes old.body immediately after the new node.
        - Any -> Goto: if `target` is omitted, resolves the relative offset from `new_cmd`
          against the current layout address of `node_id`.
        """
        self._require_mutable()
        is_new_cond = is_conditional_command(new_cmd)
        is_new_goto = is_goto_command(new_cmd)

        # Resolve implicit Goto target BEFORE mutating the AST so addresses match pre-edit layout.
        sanitized_target = _sanitize_edit_target(target, stacklevel=3)
        resolved_goto_target = sanitized_target
        if is_new_goto and resolved_goto_target is None:
            lay = self.layout()
            src_addr = lay.node_offset[node_id]
            jarg = new_cmd.args[-1]
            target_addr = (src_addr + 1 + jarg) if new_cmd.command == 0x10 else (src_addr + 1 - jarg)
            resolved_goto_target = self.resolve_address_to_target(
                target_addr,
                fallback_opcode=new_cmd.command,
                fallback_raw_offset=jarg,
            )

        container, idx, old_stmt = self.find_node(node_id)
        copied = clone_command(new_cmd)

        if isinstance(old_stmt, ConditionalNode) and is_new_cond:
            old_stmt.condition = copied
            old_stmt.zero_jump_raw = False
            result: Statement = old_stmt
        elif isinstance(old_stmt, RawConditionalNode) and is_new_cond:
            old_stmt.condition = copied
            if sanitized_target is not None:
                old_stmt.target = sanitized_target
            result = old_stmt
        else:
            if is_new_cond:
                copied.args[-1] = 1
                replacement: Statement = ConditionalNode(node_id=node_id, condition=copied, body=[])
            elif is_new_goto:
                assert resolved_goto_target is not None
                replacement = GotoNode(
                    node_id=node_id,
                    target=resolved_goto_target,
                    original_opcode=copied.command,
                )
            else:
                replacement = CommandNode(node_id=node_id, command=copied)

            if isinstance(old_stmt, ConditionalNode) and old_stmt.body:
                # Promote former conditional body into parent immediately after the replaced node.
                container.body[idx: idx + 1] = [replacement, *old_stmt.body]
            else:
                container.body[idx] = replacement
            result = replacement

        # Preexisting MidInstructionTargets into the edited node are snapped to its start
        # because its internal byte layout has been touched.
        for stmt in self.iter_statements():
            if (
                isinstance(stmt, (GotoNode, RawConditionalNode))
                and isinstance(stmt.target, MidInstructionTarget)
                and stmt.target.node_id == node_id
            ):
                byte_off = stmt.target.byte_offset
                stmt.target = NodeTarget(node_id)
                warnings.warn(
                    f"Node {node_id} was modified while targeted mid-instruction "
                    f"(+{byte_off}) by node {stmt.node_id}; snapped jump to start of node {node_id}.",
                    UserWarning,
                    stacklevel=2,
                )

        self.mark_dirty()
        return result

    def delete_nodes(self, node_ids: Iterable[NodeId]) -> list[Statement]:
        """Delete the specified nodes (and descendants of deleted conditionals).

        Any surviving GotoNode, RawConditionalNode, or StatementEntryTarget link
        pointing to a deleted node is deterministically retargeted to the next
        surviving Statement in pre-order execution order (or ScriptEndTarget).
        Returns the removed root Statement objects in execution order.
        """
        self._require_mutable()
        requested = set(node_ids)
        if not requested:
            return []

        # Collect pre-order list and expand `deleted_set` to include all descendants.
        preorder: list[Statement] = []
        node_to_func: dict[NodeId, tuple[ObjectId, int]] = {}
        for obj in self.objects:
            for func_id, slot in enumerate(obj.slots):
                if isinstance(slot, OwnedFunction):
                    for stmt in _walk_statements(slot.body):
                        preorder.append(stmt)
                        node_to_func[stmt.node_id] = (obj.uid, func_id)

        deleted_set: set[NodeId] = set()
        for stmt in preorder:
            if stmt.node_id in requested:
                _collect_subtree_ids(stmt, deleted_set)

        if not deleted_set:
            return []

        # Build map from each deleted NodeId -> next surviving Statement (or None).
        next_survivor: dict[NodeId, Statement | None] = {}
        pending_deleted: list[NodeId] = []
        for stmt in preorder:
            if stmt.node_id in deleted_set:
                pending_deleted.append(stmt.node_id)
            else:
                for del_id in pending_deleted:
                    next_survivor[del_id] = stmt
                pending_deleted.clear()
        for del_id in pending_deleted:
            next_survivor[del_id] = None

        # Retarget surviving Gotos and RawConditionalNodes before removing nodes.
        for stmt in preorder:
            if stmt.node_id in deleted_set:
                continue
            if isinstance(stmt, (GotoNode, RawConditionalNode)):
                if isinstance(stmt.target, (NodeTarget, MidInstructionTarget)):
                    target_nid = stmt.target.node_id
                    if target_nid in deleted_set:
                        survivor = next_survivor[target_nid]
                        if survivor is not None:
                            stmt.target = NodeTarget(survivor.node_id)
                        else:
                            stmt.target = ScriptEndTarget()

        # Retarget any mid-function StatementEntryTarget links targeting deleted nodes.
        for obj in self.objects:
            for func_id, slot in enumerate(obj.slots):
                if isinstance(slot, FunctionLink) and isinstance(slot.target, StatementEntryTarget):
                    tgt_nid = slot.target.node_id
                    if tgt_nid in deleted_set:
                        owner_func = node_to_func.get(tgt_nid)
                        survivor = next_survivor[tgt_nid]
                        if survivor is not None and node_to_func.get(survivor.node_id) == owner_func:
                            slot.target = StatementEntryTarget(survivor.node_id)
                        else:
                            obj.slots[func_id] = EmptySlot(EmptyPointerStrategy.STARTUP)

        # Remove root-most deleted nodes from their parent containers.
        removed_roots: list[Statement] = []

        def _prune(container: StatementContainer) -> None:
            kept: list[Statement] = []
            for stmt in container.body:
                if stmt.node_id in deleted_set:
                    removed_roots.append(stmt)
                else:
                    if isinstance(stmt, ConditionalNode):
                        _prune(stmt)
                    kept.append(stmt)
            container.body = kept

        for obj in self.objects:
            for slot in obj.slots:
                if isinstance(slot, OwnedFunction):
                    _prune(slot)

        self.mark_dirty()
        return removed_roots

    def move_nodes(
        self,
        node_ids: Sequence[NodeId],
        dest_container: StatementContainer,
        dest_index: int,
    ) -> None:
        """Move root-most selected nodes (preserving NodeIds and subtrees) to
        `dest_container.body[dest_index]`."""
        self._require_mutable()
        if not (0 <= dest_index <= len(dest_container.body)):
            raise IndexError(
                f"Destination index {dest_index} out of range (0..{len(dest_container.body)})"
            )
        requested = set(node_ids)
        if not requested:
            return

        # Deduplicate nested selections and preserve execution order.
        root_entries: list[tuple[StatementContainer, int, Statement]] = []
        moved_ids: set[NodeId] = set()

        def _collect_roots(container: StatementContainer) -> None:
            for idx, stmt in enumerate(container.body):
                if stmt.node_id in requested:
                    root_entries.append((container, idx, stmt))
                    _collect_subtree_ids(stmt, moved_ids)
                elif isinstance(stmt, ConditionalNode):
                    _collect_roots(stmt)

        for obj in self.objects:
            for slot in obj.slots:
                if isinstance(slot, OwnedFunction):
                    _collect_roots(slot)

        if not root_entries:
            return

        # Reject dropping a node into itself or its own descendant.
        if isinstance(dest_container, ConditionalNode) and dest_container.node_id in moved_ids:
            raise ValueError("Cannot move a conditional inside itself or its descendant")

        # Adjust dest_index for nodes being detached from earlier indices in dest_container.
        adjusted_index = dest_index
        for src_container, src_idx, _ in root_entries:
            if src_container is dest_container and src_idx < dest_index:
                adjusted_index -= 1

        # Detach from highest index to lowest per container.
        by_container: dict[int, tuple[StatementContainer, list[int]]] = {}
        for src_container, src_idx, _ in root_entries:
            by_container.setdefault(id(src_container), (src_container, []))[1].append(src_idx)

        for src_container, indices in by_container.values():
            for idx in sorted(indices, reverse=True):
                del src_container.body[idx]

        moved_stmts = [stmt for _, _, stmt in root_entries]
        self.insert_statements(dest_container, adjusted_index, moved_stmts)

    def clone_statements(self, node_ids: Sequence[NodeId]) -> list[Statement]:
        """Deep-clone root-most selected statements in execution order with fresh NodeIds.

        Any Goto / RawConditional targeting a node inside the cloned set is remapped
        to the cloned target's fresh NodeId; external targets remain unchanged.
        """
        requested = set(node_ids)
        if not requested:
            return []

        roots: list[Statement] = []

        def _collect_roots(container: StatementContainer) -> None:
            for stmt in container.body:
                if stmt.node_id in requested:
                    roots.append(stmt)
                elif isinstance(stmt, ConditionalNode):
                    _collect_roots(stmt)

        for obj in self.objects:
            for slot in obj.slots:
                if isinstance(slot, OwnedFunction):
                    _collect_roots(slot)

        return self._clone_statement_list_fresh_ids(roots)[0]

    def clone_detached(
        self,
        statements: Sequence[Statement],
        *,
        external_fallbacks: dict[NodeId, tuple[int, int]] | None = None,
        keep_live_targets: bool = False,
    ) -> list[Statement]:
        """Deep-clone detached Statement subtrees (e.g. clipboard entries) with fresh
        NodeIds allocated from this script.

        Internal jumps between statements in `statements` are remapped to the new
        NodeIds. When `external_fallbacks` is supplied, external jump targets are
        converted to `RawRelativeTarget` using the recorded `(opcode, raw_offset)`
        fallback—unless `keep_live_targets` is True and the referenced node or
        function still exists in this script.
        """
        if not statements:
            return []
        id_map: dict[NodeId, NodeId] = {}
        self._alloc_fresh_ids(statements, id_map)
        live_node_ids: set[NodeId] | None = None
        live_funcs: set[tuple[ObjectId, int]] | None = None
        if keep_live_targets:
            live_node_ids = {stmt.node_id for stmt in self.iter_statements()}
            live_funcs = {
                (obj.uid, f_id)
                for obj in self.objects
                for f_id, slot in enumerate(obj.slots)
                if isinstance(slot, OwnedFunction)
            }
        return [
            _clone_statement(
                stmt,
                id_map,
                external_fallbacks=external_fallbacks,
                live_node_ids=live_node_ids,
                live_funcs=live_funcs,
            )
            for stmt in statements
        ]

    def _alloc_fresh_ids(
        self,
        stmts: Sequence[Statement],
        id_map: dict[NodeId, NodeId],
    ) -> None:
        for stmt in stmts:
            id_map[stmt.node_id] = self.allocate_node_id()
            if isinstance(stmt, ConditionalNode):
                self._alloc_fresh_ids(stmt.body, id_map)

    def _clone_statement_list_fresh_ids(
        self,
        roots: Sequence[Statement],
    ) -> tuple[list[Statement], dict[NodeId, NodeId]]:
        id_map: dict[NodeId, NodeId] = {}
        self._alloc_fresh_ids(roots, id_map)
        return ([_clone_statement(stmt, id_map) for stmt in roots], id_map)

    def patch_mem_copy_bytes(self, node_id: NodeId, blob_offset: int, new_bytes: BytesLike) -> None:
        """Overwrite a slice of a Mem Copy (0x4E) command's payload in place."""
        self._require_mutable()
        stmt = self.get_node(node_id)
        if not isinstance(stmt, CommandNode) or stmt.command.command != 0x4E:
            raise ValueError(f"Node {node_id} is not a Mem Copy (0x4E) CommandNode")
        payload = stmt.command.args[-1]
        if not isinstance(payload, bytearray):
            payload = bytearray(payload)
            stmt.command.args[-1] = payload
        end = blob_offset + len(new_bytes)
        if blob_offset < 0 or end > len(payload):
            raise ValueError(
                f"Patch range [{blob_offset}, {end}) out of bounds for {len(payload)}-byte Mem Copy"
            )
        payload[blob_offset:end] = new_bytes
        self.mark_dirty()

    # ------------------------------------------------------------------ #
    # Object & function lifecycle mutations                              #
    # ------------------------------------------------------------------ #

    def _iter_obj_ref_commands(self) -> Iterator[EC]:
        """Yield every EventCommand whose args[0] encodes `2 * obj_id`,
        including conditional opcodes 0x27 and 0x28."""
        for stmt in self.iter_statements():
            if isinstance(stmt, CommandNode):
                cmd = stmt.command
            elif isinstance(stmt, (ConditionalNode, RawConditionalNode)):
                cmd = stmt.condition
            else:
                continue
            if cmd.command in OBJ_REF_OPCODES and cmd.args:
                yield cmd

    def _shift_obj_refs(self, threshold_obj_idx: int, delta: int) -> None:
        """Adjust `args[0]` by `2 * delta` on all object-ref commands referencing
        objects >= threshold_obj_idx (for insertion) or > threshold_obj_idx (when delta < 0)."""
        byte_delta = 2 * delta
        byte_thresh = 2 * threshold_obj_idx
        for cmd in self._iter_obj_ref_commands():
            should_shift = (
                cmd.args[0] >= byte_thresh if delta > 0 else cmd.args[0] > byte_thresh
            )
            if should_shift:
                new_val = cmd.args[0] + byte_delta
                if not (0 <= new_val <= 0xFF):
                    raise CompileError(
                        f"Object-reference operand overflow on opcode "
                        f"0x{cmd.command:02X}: {new_val}"
                    )
                cmd.args[0] = new_val

    def _first_statement_after(self, obj_idx: int, func_id: int) -> Statement | None:
        """Return the first Statement strictly after `(obj_idx, func_id)` in script order."""
        for oi in range(obj_idx, len(self.objects)):
            start_f = func_id + 1 if oi == obj_idx else 0
            for fi in range(start_f, FUNCTIONS_PER_OBJECT):
                slot = self.objects[oi].slots[fi]
                if isinstance(slot, OwnedFunction) and slot.body:
                    return slot.body[0]
        return None

    def _ensure_startup_owned(self, obj_idx: int) -> None:
        """Ensure slot 0 (Startup) owns a valid function before populating a later slot."""
        obj = self.objects[obj_idx]
        if isinstance(obj.slots[0], EmptySlot):
            obj.slots[0] = OwnedFunction(body=[self.make_statement(EC.return_cmd())])

    def append_object(
        self,
        startup_commands: Sequence[EC] | None = None,
    ) -> int:
        """Append a new ScriptObject and return its object index.

        When `startup_commands` is None, Startup (slot 0) is initialized with a
        single Return (0x00) command so the object is immediately valid and editable.
        """
        self._require_mutable()
        self._check_object_capacity()

        cmds = [EC.return_cmd()] if startup_commands is None else list(startup_commands)
        startup_body = [self.make_statement(cmd) for cmd in cmds]
        slots: list[FunctionSlot] = [OwnedFunction(body=startup_body)] + [
            EmptySlot(EmptyPointerStrategy.PREV_REAL) for _ in range(FUNCTIONS_PER_OBJECT - 1)
        ]
        self.objects.append(ScriptObject(uid=self.allocate_object_id(), slots=slots))
        self.mark_dirty()
        return len(self.objects) - 1

    def _clone_script_object(self, src_obj: ScriptObject) -> ScriptObject:
        new_uid = self.allocate_object_id()
        # Pass 1: allocate fresh NodeIds across all OwnedFunctions so cross-function
        # jumps and intra-object links are remapped cleanly in a single clone pass.
        id_map: dict[NodeId, NodeId] = {}
        for slot in src_obj.slots:
            if isinstance(slot, OwnedFunction):
                self._alloc_fresh_ids(slot.body, id_map)

        uid_remap = (src_obj.uid, new_uid)
        cloned_slots: list[FunctionSlot] = []
        for slot in src_obj.slots:
            if isinstance(slot, OwnedFunction):
                cloned_slots.append(
                    OwnedFunction(
                        body=[_clone_statement(stmt, id_map, uid_remap) for stmt in slot.body],
                        trailing_raw=slot.trailing_raw,
                    )
                )
            elif isinstance(slot, EmptySlot):
                cloned_slots.append(EmptySlot(pointer_strategy=slot.pointer_strategy))
            elif isinstance(slot, FunctionLink):
                target = slot.target
                if isinstance(target, FunctionEntryTarget) and target.object_uid == src_obj.uid:
                    target = FunctionEntryTarget(new_uid, target.func_id)
                elif isinstance(target, StatementEntryTarget) and target.node_id in id_map:
                    target = StatementEntryTarget(id_map[target.node_id])
                cloned_slots.append(FunctionLink(target=target))
            else:
                raise TypeError(f"Unknown FunctionSlot type: {type(slot)!r}")

        return ScriptObject(uid=new_uid, slots=cloned_slots)

    def append_copy_object(self, copy_idx: int) -> int:
        """Append a deep copy of `objects[copy_idx]` and return the new index."""
        self._require_mutable()
        self._check_object_capacity()
        self._validate_obj_idx(copy_idx)
        cloned = self._clone_script_object(self.objects[copy_idx])
        self.objects.append(cloned)
        self.mark_dirty()
        return len(self.objects) - 1

    def insert_copy_object(self, copy_idx: int, insert_idx: int) -> int:
        """Insert a deep copy of `objects[copy_idx]` at `insert_idx`, shifting
        object-ref commands for objects >= insert_idx forward by 1."""
        self._require_mutable()
        self._check_object_capacity()
        self._validate_obj_idx(copy_idx)
        self._validate_obj_idx(insert_idx, allow_end=True)
        cloned = self._clone_script_object(self.objects[copy_idx])
        self.objects.insert(insert_idx, cloned)
        self._shift_obj_refs(insert_idx, +1)
        self.mark_dirty()
        return insert_idx

    def delete_object(self, obj_idx: int, remove_calls: bool = True) -> None:
        """Delete `objects[obj_idx]`, clean up dangling links/jumps, remove calls
        to the deleted object (if `remove_calls`), and decrement higher object refs."""
        self._require_mutable()
        self._validate_obj_idx(obj_idx)
        target_obj = self.objects[obj_idx]
        target_uid = target_obj.uid

        # Collect all NodeIds owned by the deleted object so jumps/links targeting them retarget cleanly.
        owned_node_ids: list[NodeId] = []
        for slot in target_obj.slots:
            if isinstance(slot, OwnedFunction):
                for stmt in _walk_statements(slot.body):
                    owned_node_ids.append(stmt.node_id)

        if owned_node_ids:
            self.delete_nodes(owned_node_ids)

        next_after = self._first_statement_after(obj_idx, FUNCTIONS_PER_OBJECT - 1)
        end_fallback: JumpTarget = (
            NodeTarget(next_after.node_id) if next_after is not None else ScriptEndTarget()
        )

        # Reset any FunctionLinks and FunctionEndTarget jumps targeting the deleted object.
        for other_idx, other_obj in enumerate(self.objects):
            if other_idx == obj_idx:
                continue
            for func_id, slot in enumerate(other_obj.slots):
                if isinstance(slot, FunctionLink) and isinstance(slot.target, FunctionEntryTarget):
                    if slot.target.object_uid == target_uid:
                        other_obj.slots[func_id] = EmptySlot(EmptyPointerStrategy.STARTUP)
                elif isinstance(slot, OwnedFunction):
                    for stmt in _walk_statements(slot.body):
                        if (
                            isinstance(stmt, (GotoNode, RawConditionalNode))
                            and isinstance(stmt.target, FunctionEndTarget)
                            and stmt.target.object_uid == target_uid
                        ):
                            stmt.target = end_fallback

        del self.objects[obj_idx]

        if self.objects:
            if remove_calls:
                call_ids = [
                    stmt.node_id
                    for stmt in self.iter_statements()
                    if isinstance(stmt, CommandNode)
                    and stmt.command.command in OBJ_CALL_OPCODES
                    and stmt.command.args
                    and stmt.command.args[0] == 2 * obj_idx
                ]
                if call_ids:
                    self.delete_nodes(call_ids)
            self._shift_obj_refs(obj_idx, -1)

        self.mark_dirty()

    def _clear_owned_slot_refs(
        self,
        obj_idx: int,
        func_id: int,
    ) -> None:
        """Retarget any jumps/links pointing into an OwnedFunction before removing/replacing it."""
        obj = self.objects[obj_idx]
        slot = obj.slots[func_id]
        if not isinstance(slot, OwnedFunction):
            return

        owned_ids = [stmt.node_id for stmt in _walk_statements(slot.body)]
        if owned_ids:
            self.delete_nodes(owned_ids)

        next_after = self._first_statement_after(obj_idx, func_id)
        end_fallback: JumpTarget = (
            NodeTarget(next_after.node_id) if next_after is not None else ScriptEndTarget()
        )

        for other_obj in self.objects:
            for other_f, other_slot in enumerate(other_obj.slots):
                if isinstance(other_slot, FunctionLink) and isinstance(
                    other_slot.target, FunctionEntryTarget
                ):
                    if other_slot.target.object_uid == obj.uid and other_slot.target.func_id == func_id:
                        other_obj.slots[other_f] = EmptySlot(EmptyPointerStrategy.STARTUP)
                elif isinstance(other_slot, OwnedFunction):
                    for stmt in _walk_statements(other_slot.body):
                        if (
                            isinstance(stmt, (GotoNode, RawConditionalNode))
                            and isinstance(stmt.target, FunctionEndTarget)
                            and stmt.target.object_uid == obj.uid
                            and stmt.target.func_id == func_id
                        ):
                            stmt.target = end_fallback

    def append_function(self, obj_idx: int) -> int:
        """Initialize the first empty arbitrary function slot (3..15) with a Return command."""
        self._require_mutable()
        self._validate_obj_idx(obj_idx)
        self._ensure_startup_owned(obj_idx)
        obj = self.objects[obj_idx]
        first_empty = next(
            (f for f in range(3, FUNCTIONS_PER_OBJECT) if isinstance(obj.slots[f], EmptySlot)),
            None,
        )
        if first_empty is None:
            raise IndexError("Object already has the maximum 13 arbitrary functions.")
        obj.slots[first_empty] = OwnedFunction(body=[self.make_statement(EC.return_cmd())])
        self.mark_dirty()
        return first_empty

    def init_function(self, obj_idx: int, func_id: int) -> OwnedFunction:
        """Initialize an empty or linked function slot with a single Return command."""
        self._require_mutable()
        self._validate_obj_idx(obj_idx)
        self._validate_func_id(func_id)
        if func_id > 0:
            self._ensure_startup_owned(obj_idx)
        obj = self.objects[obj_idx]
        if isinstance(obj.slots[func_id], OwnedFunction):
            raise ValueError("Function already has its own bytecode.")
        new_fn = OwnedFunction(body=[self.make_statement(EC.return_cmd())])
        obj.slots[func_id] = new_fn
        self.mark_dirty()
        return new_fn

    def remove_function(self, obj_idx: int, func_id: int) -> None:
        """Remove an arbitrary function (slot >= 3) and mark the slot empty."""
        self._require_mutable()
        self._validate_obj_idx(obj_idx)
        self._validate_func_id(func_id)
        if func_id < 3:
            raise ValueError("Cannot remove Startup, Activate, or Touch functions.")
        obj = self.objects[obj_idx]
        slot = obj.slots[func_id]
        if isinstance(slot, EmptySlot):
            raise ValueError("Function is already empty.")
        if isinstance(slot, FunctionLink):
            raise ValueError("Cannot remove a linked function.")
        self._clear_owned_slot_refs(obj_idx, func_id)
        obj.slots[func_id] = EmptySlot(EmptyPointerStrategy.PREV_REAL)
        self.mark_dirty()

    def set_function(
        self,
        obj_idx: int,
        func_id: int,
        statements: Sequence[Statement],
    ) -> None:
        """Replace slot `(obj_idx, func_id)` with an OwnedFunction holding `statements`
        (or an EmptySlot if `statements` is empty and `func_id > 0`)."""
        self._require_mutable()
        self._validate_obj_idx(obj_idx)
        self._validate_func_id(func_id)
        new_body = list(statements)
        becomes_empty = not new_body and func_id > 0
        if becomes_empty:
            self._clear_owned_slot_refs(obj_idx, func_id)
            self.objects[obj_idx].slots[func_id] = EmptySlot(EmptyPointerStrategy.PREV_REAL)
            self.mark_dirty()
            return

        if func_id > 0:
            self._ensure_startup_owned(obj_idx)

        old_slot = self.objects[obj_idx].slots[func_id]
        old_preorder = (
            list(_walk_statements(old_slot.body))
            if isinstance(old_slot, OwnedFunction)
            else []
        )
        keep_ids: set[NodeId] = set()
        for stmt in new_body:
            _collect_subtree_ids(stmt, keep_ids)
        removed_ids = {stmt.node_id for stmt in old_preorder if stmt.node_id not in keep_ids}

        self.objects[obj_idx].slots[func_id] = OwnedFunction(body=new_body)

        if removed_ids:
            # Map each removed node to its next kept successor in old execution
            # order, falling back to the replacement function's entry (or the
            # first statement after this function) without cascading deletion
            # onto kept descendants of removed conditionals.
            fallback_entry: Statement | None = (
                new_body[0] if new_body else self._first_statement_after(obj_idx, func_id)
            )
            next_survivor: dict[NodeId, Statement | None] = {}
            pending: list[NodeId] = []
            for stmt in old_preorder:
                if stmt.node_id in removed_ids:
                    pending.append(stmt.node_id)
                else:
                    for rem_id in pending:
                        next_survivor[rem_id] = stmt
                    pending.clear()
            for rem_id in pending:
                next_survivor[rem_id] = fallback_entry

            for stmt in self.iter_statements():
                if isinstance(stmt, (GotoNode, RawConditionalNode)) and isinstance(
                    stmt.target, (NodeTarget, MidInstructionTarget)
                ):
                    tgt_nid = stmt.target.node_id
                    if tgt_nid in removed_ids:
                        survivor = next_survivor[tgt_nid]
                        stmt.target = (
                            NodeTarget(survivor.node_id)
                            if survivor is not None
                            else ScriptEndTarget()
                        )

            for other_obj in self.objects:
                for other_f, other_slot in enumerate(other_obj.slots):
                    if isinstance(other_slot, FunctionLink) and isinstance(
                        other_slot.target, StatementEntryTarget
                    ):
                        tgt_nid = other_slot.target.node_id
                        if tgt_nid in removed_ids:
                            survivor = next_survivor[tgt_nid]
                            if survivor is not None and survivor.node_id in keep_ids:
                                other_slot.target = StatementEntryTarget(survivor.node_id)
                            else:
                                other_obj.slots[other_f] = EmptySlot(
                                    EmptyPointerStrategy.STARTUP
                                )

        self.mark_dirty()

    def set_function_link(
        self,
        obj_idx: int,
        func_id: int,
        target_obj_idx: int,
        target_func_id: int,
    ) -> None:
        """Turn slot `(obj_idx, func_id)` into a link to `(target_obj_idx, target_func_id)`."""
        self._require_mutable()
        self._validate_obj_idx(obj_idx)
        self._validate_func_id(func_id)
        self._validate_obj_idx(target_obj_idx)
        self._validate_func_id(target_func_id)
        if func_id == 0:
            raise ValueError("Startup function cannot be linked.")
        target_obj = self.objects[target_obj_idx]
        if not isinstance(target_obj.slots[target_func_id], OwnedFunction):
            raise ValueError("Link target must be a real (non-linked) function.")
        if (obj_idx, func_id) == (target_obj_idx, target_func_id):
            raise ValueError("Function cannot link to itself.")
        self._clear_owned_slot_refs(obj_idx, func_id)
        self.objects[obj_idx].slots[func_id] = FunctionLink(
            FunctionEntryTarget(target_obj.uid, target_func_id)
        )
        self.mark_dirty()

    def break_function_link(self, obj_idx: int, func_id: int) -> None:
        """Convert a linked/empty slot into an EmptySlot aliasing Startup."""
        self._require_mutable()
        self._validate_obj_idx(obj_idx)
        self._validate_func_id(func_id)
        if func_id == 0:
            raise ValueError("Startup function cannot be broken.")
        if isinstance(self.objects[obj_idx].slots[func_id], OwnedFunction):
            raise ValueError("Function is not a link.")
        self.objects[obj_idx].slots[func_id] = EmptySlot(EmptyPointerStrategy.STARTUP)
        self.mark_dirty()

    # ------------------------------------------------------------------ #
    # String helpers                                                     #
    # ------------------------------------------------------------------ #

    def add_py_string(self, new_string: str) -> int:
        ct_str = ctstrings.CTString.from_str(new_string)
        ct_str.compress()
        return self.add_string(ct_str)

    def add_string(self, new_string: bytearray) -> int:
        self.strings.append(new_string)
        self.modified_strings = True
        return len(self.strings) - 1

    def get_string_index(self) -> int | None:
        """Return the last 0xB8 String Index value in Object 0, or None if absent.

        Note: All observed 0xB8 commands across vanilla/practice/PC scripts reside
        in Object 0; event-engine behavior when placed in another object is
        unverified and needs further analysis before broadening this lookup.
        """
        if not self.objects:
            return None
        found: int | None = None
        for slot in self.objects[0].slots:
            if isinstance(slot, OwnedFunction):
                for stmt in _walk_statements(slot.body):
                    if isinstance(stmt, CommandNode) and stmt.command.command == 0xB8:
                        found = stmt.command.args[0]
        return found

    def set_string_index(self, rom_ptr: int) -> None:
        """Update all 0xB8 String Index commands across all objects.

        If none exist and `self.strings` is non-empty, prepends one to Object 0 Startup.
        """
        self._require_mutable()
        found = False
        for stmt in self.iter_statements():
            if isinstance(stmt, CommandNode) and stmt.command.command == 0xB8:
                stmt.command.args[0] = rom_ptr
                found = True

        if found:
            self.mark_dirty()
            return

        if self.strings and self.objects:
            slot0 = self.objects[0].slots[0]
            if not isinstance(slot0, OwnedFunction):
                slot0 = self.init_function(0, 0)
            cmd = EC.set_string_index(rom_ptr)
            if self.platform == Platform.PC:
                cmd.arg_lens = [1]
                cmd.num_args = 1
            self.insert_command(slot0, 0, cmd)

    def get_obj_strings(self, obj_idx: int) -> dict[int, bytearray]:
        if not (0 <= obj_idx < len(self.objects)):
            if not self.objects:
                raise ValueError(
                    f"Error: requested object {obj_idx:02X} (script has no objects)"
                )
            raise ValueError(
                f"Error: requested object {obj_idx:02X} (max {len(self.objects) - 1:02X})"
            )
        indices: set[int] = set()
        for slot in self.objects[obj_idx].slots:
            if isinstance(slot, OwnedFunction):
                for stmt in _walk_statements(slot.body):
                    if isinstance(stmt, CommandNode) and stmt.command.command in STR_OPCODES:
                        indices.add(stmt.command.args[0])
        return {
            index: bytearray(self.strings[index])
            for index in indices
            if 0 <= index < len(self.strings)
        }


def script_digest(script: EventScript) -> bytes:
    """Short blake2b fingerprint of a script's compiled bytes and strings
    for unsaved-edit detection."""
    hasher = hashlib.blake2b(script.to_packet_bytes(), digest_size=16)
    hasher.update(len(script.strings).to_bytes(4, "little"))
    for s in script.strings:
        b = bytes(s)
        hasher.update(len(b).to_bytes(4, "little"))
        hasher.update(b)
    return hasher.digest()
