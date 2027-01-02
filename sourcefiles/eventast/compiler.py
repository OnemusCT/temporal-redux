"""Two-pass O(N) lowering compiler from EventScript AST to Chrono Trigger bytecode."""
from __future__ import annotations

from typing import TYPE_CHECKING

from jetsoftime.byteops import to_little_endian
from jetsoftime.eventcommand import EventCommand, Platform

from eventast.nodes import (
    CommandNode,
    CompiledScript,
    CompileError,
    ConditionalNode,
    DanglingJumpError,
    DanglingLinkError,
    EmptyFunctionError,
    EmptyPointerStrategy,
    EmptySlot,
    FUNCTIONS_PER_OBJECT,
    FunctionEndTarget,
    FunctionEntryTarget,
    FunctionLink,
    GOTO_OPCODES,
    GotoNode,
    JumpRangeError,
    JumpTarget,
    MAX_JUMP_OFFSET,
    MAX_PC_OBJECTS,
    MAX_SCRIPT_ADDRESS,
    MAX_SNES_OBJECTS,
    MidInstructionTarget,
    NodeId,
    NodeTarget,
    OBJ_PTR_TABLE_SIZE,
    ObjectId,
    ObjectLimitError,
    OwnedFunction,
    PacketSizeError,
    RawConditionalNode,
    RawOffsetLinkTarget,
    RawRelativeTarget,
    ScriptEndTarget,
    ScriptLayout,
    ScriptObject,
    Statement,
    StatementEntryTarget,
    clone_command,
)

if TYPE_CHECKING:
    from eventast.script import EventScript


def _empty_layout(script_end: int = 0) -> ScriptLayout:
    return ScriptLayout(
        node_offset={},
        node_size={},
        cond_body_size={},
        func_span={},
        slot_ptr={},
        goto_encoded={},
        raw_cond_jump={},
        script_end=script_end,
    )


def _resolve_jump_target_addr(
    source_node_id: NodeId,
    target: JumpTarget,
    node_offset: dict[NodeId, int],
    node_size: dict[NodeId, int],
    cond_body_size: dict[NodeId, int],
    func_span: dict[tuple[ObjectId, int], tuple[int, int]],
    script_end: int,
) -> int:
    match target:
        case NodeTarget(node_id=target_id):
            addr = node_offset.get(target_id)
            if addr is None:
                raise DanglingJumpError(
                    source_node_id,
                    f"Jump at node {source_node_id} targets nonexistent node {target_id}",
                )
            return addr

        case FunctionEndTarget(object_uid=obj_uid, func_id=func_id):
            span = func_span.get((obj_uid, func_id))
            if span is None:
                raise DanglingJumpError(
                    source_node_id,
                    f"Jump at node {source_node_id} targets nonexistent function "
                    f"({obj_uid}, {func_id})",
                )
            return span[1]

        case ScriptEndTarget():
            return script_end

        case MidInstructionTarget(node_id=target_id, byte_offset=byte_offset):
            base = node_offset.get(target_id)
            if base is None:
                raise DanglingJumpError(
                    source_node_id,
                    f"Jump at node {source_node_id} targets nonexistent node {target_id}",
                )
            hdr_len = node_size[target_id] - cond_body_size.get(target_id, 0)
            if not (0 < byte_offset < hdr_len):
                raise CompileError(
                    f"Mid-instruction jump at node {source_node_id} has out-of-bounds "
                    f"offset +{byte_offset} for node {target_id} (command length {hdr_len})"
                )
            return base + byte_offset

        case _:
            raise TypeError(f"Unsupported jump target type: {type(target)!r}")


def _resolve_slot_pointers(
    objects: list[ScriptObject],
    func_span: dict[tuple[ObjectId, int], tuple[int, int]],
    obj_start: dict[ObjectId, int],
    node_offset: dict[NodeId, int],
    script_end: int,
) -> dict[tuple[int, int], int]:
    slot_ptr: dict[tuple[int, int], int] = {}

    for obj_idx, obj in enumerate(objects):
        if len(obj.slots) != FUNCTIONS_PER_OBJECT:
            raise ValueError(
                f"Object {obj_idx:02X} has {len(obj.slots)} slots (expected {FUNCTIONS_PER_OBJECT})"
            )

        # First determine slot 0's resolved pointer (needed by EmptyPointerStrategy.STARTUP).
        # An EmptySlot at slot 0 uses this object's Pass 1 cursor (`obj_start`), which equals
        # `script_end` when the object is last and keeps header pointers monotonic otherwise.
        slot0 = obj.slots[0]
        match slot0:
            case OwnedFunction():
                startup_ptr = func_span[(obj.uid, 0)][0]
            case EmptySlot():
                if any(isinstance(s, OwnedFunction) for s in obj.slots[1:]):
                    raise CompileError(
                        f"Object {obj_idx:02X} has an EmptySlot at Startup (slot 0) "
                        f"while owning non-Startup function slot(s)"
                    )
                startup_ptr = obj_start[obj.uid]
            case FunctionLink():
                startup_ptr = _resolve_link_ptr(
                    obj_idx, 0, slot0, func_span, node_offset
                )
            case _:
                raise TypeError(f"Unknown FunctionSlot: {type(slot0)!r}")

        last_owned_ptr = startup_ptr

        for func_id, slot in enumerate(obj.slots):
            match slot:
                case OwnedFunction():
                    ptr = func_span[(obj.uid, func_id)][0]
                    last_owned_ptr = ptr
                case EmptySlot(pointer_strategy=strategy):
                    if func_id == 0:
                        ptr = startup_ptr
                    elif strategy == EmptyPointerStrategy.PREV_REAL:
                        ptr = last_owned_ptr
                    elif strategy == EmptyPointerStrategy.STARTUP:
                        ptr = startup_ptr
                    elif strategy == EmptyPointerStrategy.END_OF_SCRIPT:
                        ptr = script_end
                    else:
                        raise ValueError(f"Unknown EmptyPointerStrategy: {strategy!r}")
                case FunctionLink():
                    ptr = _resolve_link_ptr(obj_idx, func_id, slot, func_span, node_offset)
                case _:
                    raise TypeError(f"Unknown FunctionSlot: {type(slot)!r}")

            if not (0 <= ptr <= MAX_SCRIPT_ADDRESS):
                raise PacketSizeError(
                    f"Function pointer at Obj {obj_idx:02X} Func {func_id:X} "
                    f"(0x{ptr:X}) exceeds 16-bit range"
                )
            slot_ptr[(obj_idx, func_id)] = ptr

    return slot_ptr


def _resolve_link_ptr(
    obj_idx: int,
    func_id: int,
    link: FunctionLink,
    func_span: dict[tuple[ObjectId, int], tuple[int, int]],
    node_offset: dict[NodeId, int],
) -> int:
    match link.target:
        case FunctionEntryTarget(object_uid=obj_uid, func_id=target_func_id):
            span = func_span.get((obj_uid, target_func_id))
            if span is None:
                raise DanglingLinkError(
                    obj_idx,
                    func_id,
                    f"Link at Obj {obj_idx:02X} Func {func_id:X} points to missing "
                    f"function ({obj_uid}, {target_func_id})",
                )
            return span[0]

        case StatementEntryTarget(node_id=target_id):
            addr = node_offset.get(target_id)
            if addr is None:
                raise DanglingLinkError(
                    obj_idx,
                    func_id,
                    f"Link at Obj {obj_idx:02X} Func {func_id:X} points to missing "
                    f"statement {target_id}",
                )
            return addr

        case RawOffsetLinkTarget(offset=offset):
            return offset

        case _:
            raise TypeError(f"Unknown LinkTarget: {type(link.target)!r}")


def _emit_with_jump_arg(cmd: EventCommand, jump_val: int) -> bytearray:
    """Serialize a conditional command with its trailing jump byte set to `jump_val`."""
    emitted = clone_command(cmd)
    emitted.args[-1] = jump_val
    return emitted.to_bytearray()


def compile_event_script(script: EventScript) -> CompiledScript:
    """Lower an EventScript AST to raw bytecode + ScriptLayout in two O(N) passes.

    Enforces platform object limits and the 16-bit pointer ceiling
    (`MAX_SCRIPT_ADDRESS`). The tighter SNES decompressed RAM buffer ceiling
    (`MAX_SNES_EVENT_SIZE`) is intentionally enforced at ROM write-back time.
    """
    if script.raw_passthrough is not None:
        raw = bytearray(script.raw_passthrough)
        if not raw:
            return CompiledScript(num_objects=0, data=bytearray(), layout=_empty_layout(0))
        return CompiledScript(
            num_objects=raw[0],
            data=raw[1:],
            layout=_empty_layout(len(raw) - 1),
        )

    num_objects = len(script.objects)
    max_objects = (
        MAX_SNES_OBJECTS if script.platform == Platform.SNES else MAX_PC_OBJECTS
    )
    if num_objects > max_objects:
        plat_name = "SNES" if script.platform == Platform.SNES else "PC"
        raise ObjectLimitError(
            f"{plat_name} event script cannot have more than 0x{max_objects:02X} objects "
            f"(got 0x{num_objects:02X})"
        )

    if num_objects == 0:
        return CompiledScript(num_objects=0, data=bytearray(), layout=_empty_layout(0))

    # ------------------------------------------------------------------ #
    # Pass 1: Compute exact byte offset and size for every node/function #
    # ------------------------------------------------------------------ #
    cursor = OBJ_PTR_TABLE_SIZE * num_objects
    node_offset: dict[NodeId, int] = {}
    node_size: dict[NodeId, int] = {}
    cond_body_size: dict[NodeId, int] = {}
    func_span: dict[tuple[ObjectId, int], tuple[int, int]] = {}
    obj_start: dict[ObjectId, int] = {}

    def layout_statements(stmts: list[Statement]) -> None:
        nonlocal cursor
        for stmt in stmts:
            if stmt.node_id in node_offset:
                raise CompileError(f"Duplicate NodeId {stmt.node_id} in EventScript")
            match stmt:
                case CommandNode(command=cmd):
                    sz = len(cmd)
                    node_offset[stmt.node_id] = cursor
                    node_size[stmt.node_id] = sz
                    cursor += sz
                case GotoNode():
                    node_offset[stmt.node_id] = cursor
                    node_size[stmt.node_id] = 2
                    cursor += 2
                case RawConditionalNode(condition=cond):
                    sz = len(cond)
                    node_offset[stmt.node_id] = cursor
                    node_size[stmt.node_id] = sz
                    cursor += sz
                case ConditionalNode(condition=cond, body=body):
                    node_offset[stmt.node_id] = cursor
                    hdr_sz = len(cond)
                    cursor += hdr_sz
                    body_start = cursor
                    layout_statements(body)
                    body_len = cursor - body_start
                    cond_body_size[stmt.node_id] = body_len
                    node_size[stmt.node_id] = hdr_sz + body_len
                case _:
                    raise TypeError(f"Unknown Statement type: {type(stmt)!r}")

    for obj_idx, obj in enumerate(script.objects):
        if obj.uid in obj_start:
            raise CompileError(f"Duplicate ObjectId {obj.uid} in EventScript")
        obj_start[obj.uid] = cursor
        for func_id, slot in enumerate(obj.slots):
            if isinstance(slot, OwnedFunction):
                func_start = cursor
                layout_statements(slot.body)
                cursor += len(slot.trailing_raw)
                if cursor == func_start:
                    raise EmptyFunctionError(obj_idx, func_id)
                func_span[(obj.uid, func_id)] = (func_start, cursor)

    script_end = cursor
    if script_end > MAX_SCRIPT_ADDRESS:
        raise PacketSizeError(
            f"Compiled script size (0x{script_end:X} bytes) exceeds 16-bit pointer ceiling"
        )

    # ------------------------------------------------------------------ #
    # Pass 2: Emit pointer table & bytecode, resolving all jump offsets  #
    # ------------------------------------------------------------------ #
    slot_ptr = _resolve_slot_pointers(
        script.objects, func_span, obj_start, node_offset, script_end
    )

    out = bytearray()
    for obj_idx in range(num_objects):
        for func_id in range(FUNCTIONS_PER_OBJECT):
            out.extend(to_little_endian(slot_ptr[(obj_idx, func_id)], 2))

    goto_encoded: dict[NodeId, tuple[int, int]] = {}
    raw_cond_jump: dict[NodeId, int] = {}

    def emit_statements(stmts: list[Statement]) -> None:
        for stmt in stmts:
            match stmt:
                case CommandNode(command=cmd):
                    out.extend(cmd.to_bytearray())
                case ConditionalNode(condition=cond, body=body, zero_jump_raw=zero_raw):
                    body_len = cond_body_size[stmt.node_id]
                    jump_val = 0 if (zero_raw and body_len == 0) else body_len + 1
                    if not (0 <= jump_val <= MAX_JUMP_OFFSET):
                        addr = node_offset[stmt.node_id]
                        raise JumpRangeError(
                            stmt.node_id,
                            jump_val,
                            MAX_JUMP_OFFSET,
                            f"Conditional jump at 0x{addr:04X} out of range (0..255): {jump_val}",
                        )
                    out.extend(_emit_with_jump_arg(cond, jump_val))
                    emit_statements(body)
                case GotoNode(target=target, original_opcode=orig_op):
                    goto_addr = node_offset[stmt.node_id]
                    if isinstance(target, RawRelativeTarget):
                        opcode = target.opcode
                        if opcode not in GOTO_OPCODES:
                            raise CompileError(
                                f"Invalid Goto opcode 0x{opcode:02X} at node {stmt.node_id} "
                                f"(expected 0x10 or 0x11)"
                            )
                        arg = target.raw_offset
                        if not (0 <= arg <= MAX_JUMP_OFFSET):
                            raise JumpRangeError(
                                stmt.node_id,
                                arg,
                                MAX_JUMP_OFFSET,
                                f"Jump offset at 0x{goto_addr:04X} out of range (0..255): {arg}",
                            )
                    else:
                        target_addr = _resolve_jump_target_addr(
                            stmt.node_id,
                            target,
                            node_offset,
                            node_size,
                            cond_body_size,
                            func_span,
                            script_end,
                        )
                        if target_addr >= goto_addr + 2:
                            opcode = 0x10
                            arg = target_addr - goto_addr - 1
                        elif target_addr <= goto_addr:
                            opcode = 0x11
                            arg = goto_addr + 1 - target_addr
                        else:
                            # target_addr == goto_addr + 1 (mid-instruction into Goto's own arg byte)
                            if orig_op not in GOTO_OPCODES:
                                raise CompileError(
                                    f"Invalid Goto opcode 0x{orig_op:02X} at node {stmt.node_id} "
                                    f"(expected 0x10 or 0x11)"
                                )
                            opcode = orig_op
                            arg = 0
                        if not (0 <= arg <= MAX_JUMP_OFFSET):
                            raise JumpRangeError(
                                stmt.node_id,
                                arg,
                                MAX_JUMP_OFFSET,
                                f"Jump offset at 0x{goto_addr:04X} out of range (0..255): {arg}",
                            )
                    goto_encoded[stmt.node_id] = (opcode, arg)
                    out.append(opcode)
                    out.append(arg)
                case RawConditionalNode(condition=cond, target=target):
                    cond_addr = node_offset[stmt.node_id]
                    if isinstance(target, RawRelativeTarget):
                        jump_val = target.raw_offset
                    else:
                        target_addr = _resolve_jump_target_addr(
                            stmt.node_id,
                            target,
                            node_offset,
                            node_size,
                            cond_body_size,
                            func_span,
                            script_end,
                        )
                        jump_val = target_addr - (cond_addr + len(cond)) + 1
                    if not (0 <= jump_val <= MAX_JUMP_OFFSET):
                        raise JumpRangeError(
                            stmt.node_id,
                            jump_val,
                            MAX_JUMP_OFFSET,
                            f"Conditional jump at 0x{cond_addr:04X} out of range (0..255): {jump_val}",
                        )
                    raw_cond_jump[stmt.node_id] = jump_val
                    out.extend(_emit_with_jump_arg(cond, jump_val))
                case _:
                    raise TypeError(f"Unknown Statement type: {type(stmt)!r}")

    for obj in script.objects:
        for slot in obj.slots:
            if isinstance(slot, OwnedFunction):
                emit_statements(slot.body)
                if slot.trailing_raw:
                    out.extend(slot.trailing_raw)

    layout = ScriptLayout(
        node_offset=node_offset,
        node_size=node_size,
        cond_body_size=cond_body_size,
        func_span=func_span,
        slot_ptr=slot_ptr,
        goto_encoded=goto_encoded,
        raw_cond_jump=raw_cond_jump,
        script_end=script_end,
    )
    return CompiledScript(num_objects=num_objects, data=out, layout=layout)


def materialize_command(stmt: Statement, layout: ScriptLayout) -> EventCommand:
    """Return a fresh EventCommand copy for `stmt` with its compiled jump operand hydrated."""
    match stmt:
        case CommandNode(command=cmd):
            return clone_command(cmd)

        case ConditionalNode(condition=cond, zero_jump_raw=zero_raw):
            body_len = layout.cond_body_size[stmt.node_id]
            jump_val = 0 if (zero_raw and body_len == 0) else body_len + 1
            cmd = clone_command(cond)
            cmd.args[-1] = jump_val
            return cmd

        case GotoNode():
            opcode, arg = layout.goto_encoded[stmt.node_id]
            if opcode == 0x10:
                return EventCommand.jump_forward(arg)
            return EventCommand.jump_back(arg)

        case RawConditionalNode(condition=cond):
            cmd = clone_command(cond)
            cmd.args[-1] = layout.raw_cond_jump[stmt.node_id]
            return cmd

        case _:
            raise TypeError(f"Unknown Statement type: {type(stmt)!r}")
