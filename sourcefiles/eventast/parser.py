"""Pure bytecode parser lifting raw Chrono Trigger event packets into EventScript ASTs,
plus SNES ROM and Temporal Flux (.flux) string loaders."""
from __future__ import annotations

from bisect import bisect_right
from pathlib import Path
from typing import TYPE_CHECKING

from jetsoftime import ctstrings
from jetsoftime.byteops import get_value_from_bytes, to_file_ptr
from jetsoftime.eventcommand import EventCommand as EC, Platform, get_command

from eventast.nodes import (
    BytesLike,
    CommandNode,
    ConditionalNode,
    EmptyPointerStrategy,
    EmptySlot,
    FUNCTIONS_PER_OBJECT,
    FunctionEntryTarget,
    FunctionLink,
    FunctionSlot,
    GotoNode,
    JumpTarget,
    MidInstructionTarget,
    NodeId,
    NodeTarget,
    OBJ_PTR_TABLE_SIZE,
    ObjectId,
    OwnedFunction,
    RawConditionalNode,
    RawOffsetLinkTarget,
    RawRelativeTarget,
    STR_OPCODES,
    ScriptEndTarget,
    ScriptObject,
    Statement,
    StatementEntryTarget,
    is_conditional_command,
    is_goto_command,
)

# EventScript is imported only for type checking here (and imported locally
# inside parse_event_script) to avoid a circular import: eventast.script
# imports this module at top level for its EventScript.from_* factory methods.
if TYPE_CHECKING:
    from eventast.script import EventScript


def _header_is_sane(num_objects: int, data_len: int, ptrs: list[list[int]]) -> bool:
    """Validate that the leading pointer table forms a coherent CT event header."""
    header_size = OBJ_PTR_TABLE_SIZE * num_objects
    if ptrs[0][0] != header_size:
        return False
    for obj_idx in range(num_objects):
        obj_start = ptrs[obj_idx][0]
        if obj_start > data_len:
            return False
        obj_end = ptrs[obj_idx + 1][0] if obj_idx + 1 < num_objects else data_len
        if obj_end < obj_start:
            return False

        # Ensure owned function entry points within an object are monotonic so
        # slot-order emission in the compiler preserves bytecode order losslessly.
        seen_ptrs: set[int] = set()
        max_owned = obj_start
        for func_id in range(FUNCTIONS_PER_OBJECT):
            p = ptrs[obj_idx][func_id]
            if obj_start <= p < obj_end and p not in seen_ptrs:
                if p < max_owned:
                    return False
                seen_ptrs.add(p)
                max_owned = p
    return True


def _resolve_jump_target(
    target_addr: int,
    opcode: int,
    raw_arg: int,
    data_len: int,
    offset_to_node: dict[int, NodeId],
    span_starts: list[int],
    span_entries: list[tuple[int, int, NodeId]],
) -> JumpTarget:
    """Resolve a raw bytecode jump target address to the most specific symbolic JumpTarget."""
    node_id = offset_to_node.get(target_addr)
    if node_id is not None:
        return NodeTarget(node_id)

    if target_addr == data_len:
        return ScriptEndTarget()

    # Check if target lands strictly inside a multi-byte instruction (e.g. vanilla 0x11D).
    idx = bisect_right(span_starts, target_addr) - 1
    if idx >= 0:
        start, end, nid = span_entries[idx]
        if start < target_addr < end:
            return MidInstructionTarget(nid, target_addr - start)

    return RawRelativeTarget(opcode, raw_arg)


def _has_overlapping_inner_conditional(
    flat_cmds: list[tuple[int, EC, NodeId]],
    start_idx: int,
    end_idx: int,
    outer_target: int,
    pos_to_index: dict[int, int],
) -> bool:
    """Return True if any structured conditional inside [start_idx, end_idx) jumps past outer_target."""
    for k in range(start_idx, end_idx):
        k_pos, k_cmd, _ = flat_cmds[k]
        if is_conditional_command(k_cmd):
            k_jarg = k_cmd.args[-1]
            if k_jarg == 0:
                continue
            k_target = k_pos + len(k_cmd) + k_jarg - 1
            if k_target in pos_to_index and k_target > outer_target:
                return True
    return False


def _lift_statements(
    flat_cmds: list[tuple[int, EC, NodeId]],
    start_idx: int,
    end_idx: int,
    pos_to_index: dict[int, int],
    data_len: int,
    offset_to_node: dict[int, NodeId],
    span_starts: list[int],
    span_entries: list[tuple[int, int, NodeId]],
) -> list[Statement]:
    """Recursively lift a flat instruction slice into structured Statement AST nodes."""
    stmts: list[Statement] = []
    i = start_idx

    while i < end_idx:
        pos, cmd, nid = flat_cmds[i]

        if is_conditional_command(cmd):
            jarg = cmd.args[-1]
            if jarg == 0:
                stmts.append(ConditionalNode(node_id=nid, condition=cmd, body=[], zero_jump_raw=True))
                i += 1
                continue

            target = pos + len(cmd) + jarg - 1
            target_idx = pos_to_index.get(target)
            if (
                target >= pos + len(cmd)
                and target_idx is not None
                and i + 1 <= target_idx <= end_idx
                and not _has_overlapping_inner_conditional(
                    flat_cmds, i + 1, target_idx, target, pos_to_index
                )
            ):
                body = _lift_statements(
                    flat_cmds,
                    i + 1,
                    target_idx,
                    pos_to_index,
                    data_len,
                    offset_to_node,
                    span_starts,
                    span_entries,
                )
                stmts.append(ConditionalNode(node_id=nid, condition=cmd, body=body))
                i = target_idx
                continue

            # Misaligned / escaping / overlapping conditional in hand-hacked scripts.
            resolved = _resolve_jump_target(
                target, cmd.command, jarg, data_len, offset_to_node, span_starts, span_entries
            )
            stmts.append(RawConditionalNode(node_id=nid, condition=cmd, target=resolved))
            i += 1
            continue

        if is_goto_command(cmd):
            jarg = cmd.args[-1]
            if cmd.command == 0x10:
                target = pos + len(cmd) + jarg - 1
            else:
                target = pos + len(cmd) - jarg - 1
            resolved = _resolve_jump_target(
                target, cmd.command, jarg, data_len, offset_to_node, span_starts, span_entries
            )
            stmts.append(GotoNode(node_id=nid, target=resolved, original_opcode=cmd.command))
            i += 1
            continue

        stmts.append(CommandNode(node_id=nid, command=cmd))
        i += 1

    return stmts


def parse_event_script(raw: BytesLike, platform: Platform = Platform.SNES) -> EventScript:
    """Parse a raw decompressed CT event packet (leading num_objects byte + data)
    into an EventScript AST.

    Pure function: does not touch ROM state or attach strings.
    Corrupt/unparseable packets (e.g. unused Loc 0x1CD) are preserved losslessly
    via `raw_passthrough`.
    """
    # Local import to break circular import: eventast.script imports parser
    # functions at top level for its EventScript.from_* factory classmethods.
    from eventast.script import EventScript

    if not raw:
        return EventScript(platform=platform)

    num_objects = raw[0]
    data = raw[1:]

    if num_objects == 0:
        if len(data) == 0:
            return EventScript(platform=platform)
        return EventScript(platform=platform, raw_passthrough=bytearray(raw))

    if len(data) < OBJ_PTR_TABLE_SIZE * num_objects:
        return EventScript(platform=platform, raw_passthrough=bytearray(raw))

    # Decode the header pointer table into a [object][function] matrix of byte
    # offsets into `data`. Each object occupies 32 bytes (OBJ_PTR_TABLE_SIZE):
    # 16 little-endian 2-byte pointers for slots 0..15 (Startup, Activate,
    # Touch, and Functions 00..0C). Because `data` strips the leading
    # `num_objects` count byte, the stored values index directly into `data`.
    ptrs: list[list[int]] = [
        [
            get_value_from_bytes(data[OBJ_PTR_TABLE_SIZE * o + 2 * f: OBJ_PTR_TABLE_SIZE * o + 2 * f + 2])
            for f in range(FUNCTIONS_PER_OBJECT)
        ]
        for o in range(num_objects)
    ]

    if not _header_is_sane(num_objects, len(data), ptrs):
        return EventScript(platform=platform, raw_passthrough=bytearray(raw))

    script = EventScript(platform=platform)
    obj_uids: list[ObjectId] = [script.allocate_object_id() for _ in range(num_objects)]

    # ------------------------------------------------------------------ #
    # Pass 1: Identify owned function slots & decode flat command lists  #
    # ------------------------------------------------------------------ #
    owned_keys: set[tuple[int, int]] = set()
    raw_func_cmds: dict[tuple[int, int], tuple[list[tuple[int, EC, NodeId]], int, bytes]] = {}
    offset_to_node: dict[int, NodeId] = {}
    offset_to_func: dict[int, tuple[ObjectId, int]] = {}
    span_entries: list[tuple[int, int, NodeId]] = []

    for obj_idx in range(num_objects):
        obj_start = ptrs[obj_idx][0]
        obj_end = ptrs[obj_idx + 1][0] if obj_idx + 1 < num_objects else len(data)

        seen_ptrs: set[int] = set()
        owned_in_obj: list[tuple[int, int]] = []
        for func_id in range(FUNCTIONS_PER_OBJECT):
            p = ptrs[obj_idx][func_id]
            if obj_start <= p < obj_end and p not in seen_ptrs:
                seen_ptrs.add(p)
                owned_keys.add((obj_idx, func_id))
                owned_in_obj.append((func_id, p))

        for idx, (func_id, func_start) in enumerate(owned_in_obj):
            func_end = owned_in_obj[idx + 1][1] if idx + 1 < len(owned_in_obj) else obj_end
            offset_to_func[func_start] = (obj_uids[obj_idx], func_id)

            pos = func_start
            flat_cmds: list[tuple[int, EC, NodeId]] = []
            trailing_raw = b""
            while pos < func_end and pos < len(data):
                try:
                    cmd = get_command(data, pos, platform)
                except IndexError:
                    trailing_raw = bytes(data[pos:func_end])
                    break
                cmd_len = len(cmd)
                if (
                    any(al < 0 for al in cmd.arg_lens)
                    or pos + cmd_len > len(data)
                    or pos + cmd_len > func_end
                ):
                    trailing_raw = bytes(data[pos:func_end])
                    break
                nid = script.allocate_node_id()
                flat_cmds.append((pos, cmd, nid))
                offset_to_node[pos] = nid
                span_entries.append((pos, pos + cmd_len, nid))
                pos += cmd_len

            raw_func_cmds[(obj_idx, func_id)] = (flat_cmds, func_end, trailing_raw)

    span_entries.sort(key=lambda entry: entry[0])
    span_starts = [entry[0] for entry in span_entries]

    # ------------------------------------------------------------------ #
    # Pass 2 & 3: Lift structured statements & resolve all slot links    #
    # ------------------------------------------------------------------ #
    data_len = len(data)

    for obj_idx in range(num_objects):
        slots: list[FunctionSlot] = []
        last_owned_ptr: int | None = None
        startup_ptr = ptrs[obj_idx][0]

        for func_id in range(FUNCTIONS_PER_OBJECT):
            p = ptrs[obj_idx][func_id]
            if (obj_idx, func_id) in owned_keys:
                flat_cmds, func_end, trailing_raw = raw_func_cmds[(obj_idx, func_id)]
                pos_to_index = {c_pos: idx for idx, (c_pos, _, _) in enumerate(flat_cmds)}
                if trailing_raw:
                    pos_to_index[func_end - len(trailing_raw)] = len(flat_cmds)
                else:
                    pos_to_index[func_end] = len(flat_cmds)

                body = _lift_statements(
                    flat_cmds,
                    0,
                    len(flat_cmds),
                    pos_to_index,
                    data_len,
                    offset_to_node,
                    span_starts,
                    span_entries,
                )
                slots.append(OwnedFunction(body=body, trailing_raw=trailing_raw))
                last_owned_ptr = p
            else:
                if func_id > 0 and last_owned_ptr is not None and p == last_owned_ptr:
                    slots.append(EmptySlot(EmptyPointerStrategy.PREV_REAL))
                elif func_id > 0 and p == startup_ptr:
                    slots.append(EmptySlot(EmptyPointerStrategy.STARTUP))
                elif p == data_len:
                    slots.append(EmptySlot(EmptyPointerStrategy.END_OF_SCRIPT))
                elif p in offset_to_func:
                    tgt_uid, tgt_func = offset_to_func[p]
                    slots.append(FunctionLink(FunctionEntryTarget(tgt_uid, tgt_func)))
                elif p in offset_to_node:
                    slots.append(FunctionLink(StatementEntryTarget(offset_to_node[p])))
                else:
                    slots.append(FunctionLink(RawOffsetLinkTarget(p)))

        script.objects.append(ScriptObject(uid=obj_uids[obj_idx], slots=slots))

    return script


def _read_ct_string(rom: BytesLike, start_ptr: int) -> bytearray:
    end_ptr = start_ptr
    rom_len = len(rom)
    while end_ptr < rom_len and rom[end_ptr] != 0:
        end_ptr += 1
    if end_ptr == rom_len:
        raise ValueError("Error, failed to find string end.")
    return bytearray(rom[start_ptr: end_ptr + 1])


def attach_snes_strings(script: EventScript, rom: BytesLike) -> None:
    """Populate `script.strings` from `rom` and compact non-contiguous string indices
    on AST text commands (matching legacy Event.__init_strings)."""
    str_pos: int | None = None
    str_indices: set[int] = set()
    str_nodes: list[CommandNode] = []

    for stmt in script.iter_statements():
        if isinstance(stmt, CommandNode):
            if stmt.command.command == 0xB8 and stmt.command.args:
                str_pos = stmt.command.args[0]
            elif stmt.command.command in STR_OPCODES and stmt.command.args:
                str_indices.add(stmt.command.args[0])
                str_nodes.append(stmt)

    script.modified_strings = False
    script.strings = []

    if not str_indices:
        return

    if str_pos is None:
        raise ValueError("Strings present but no string index set.")

    str_indices_list = sorted(str_indices)
    bank = to_file_ptr((str_pos >> 16) << 16)

    for index in str_indices_list:
        ptr_st = to_file_ptr(str_pos + 2 * index)
        str_st = get_value_from_bytes(rom[ptr_st: ptr_st + 2]) + bank
        script.strings.append(_read_ct_string(rom, str_st))

    index_remap = {orig: new_idx for new_idx, orig in enumerate(str_indices_list)}
    for node in str_nodes:
        old_idx = node.command.args[0]
        new_idx = index_remap[old_idx]
        if new_idx != old_idx:
            script.modified_strings = True
            node.command.args[0] = new_idx
            script.mark_dirty()


def parse_flux_file(flux_path: Path | str) -> EventScript:
    """Read a Temporal Flux (.flux) file into an EventScript AST with its strings."""
    flux = Path(flux_path).read_bytes()

    script_start = 0x17
    if len(flux) < script_start:
        raise ValueError(f"Truncated .flux file (length {len(flux)} < header size {script_start})")
    script_len = get_value_from_bytes(flux[0x13:0x15])
    script_end = script_start + script_len
    if script_end >= len(flux):
        raise ValueError(
            f"Truncated .flux file (script end 0x{script_end:X} >= file length 0x{len(flux):X})"
        )

    script = parse_event_script(flux[script_start:script_end], Platform.SNES)

    num_strings = flux[script_end]
    placeholder = ctstrings.CTString.from_ascii("error!{null}")
    placeholder.compress()
    script.strings = [ctstrings.CTString(placeholder) for _ in range(num_strings)]

    pos = script_end + 4
    while pos < len(flux):
        if pos + 1 >= len(flux):
            raise ValueError(f"Truncated string header at offset 0x{pos:X} in .flux file")
        string_ind = flux[pos]
        string_len = flux[pos + 1]
        pos += 2

        if pos < len(flux) and flux[pos] < 12:
            string_len += 0x80 * (flux[pos] - 1)
            pos += 1

        if pos + string_len > len(flux):
            raise ValueError(
                f"Truncated string payload at offset 0x{pos:X} "
                f"(expected {string_len} bytes, only {len(flux) - pos} available)"
            )

        if not (0 <= string_ind < num_strings):
            raise ValueError(
                f"String index {string_ind} out of range for {num_strings} strings"
            )

        cur_string = bytearray(b for b in flux[pos: pos + string_len] if b != 0)
        ct_str = ctstrings.CTString.from_ascii(cur_string.decode("ascii"))
        ct_str.compress()
        script.strings[string_ind] = ct_str

        pos += string_len

    script.modified_strings = True
    return script
