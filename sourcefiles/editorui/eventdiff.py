"""AST-backed diff engine for comparing EventScripts between two backends."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import difflib
from enum import Enum, auto
from typing import Optional

from editorui.commanditem import collect_func_strings, get_function_name
import editorui.commandtotext as c2t
from eventast import (
    CommandNode,
    ConditionalNode,
    EventScript,
    FUNCTIONS_PER_OBJECT,
    GotoNode,
    NodeId,
    NodeTarget,
    OwnedFunction,
    RawConditionalNode,
    RawRelativeTarget,
    ScriptEndTarget,
    ScriptLayout,
    Statement,
    StatementContainer,
    is_goto_command,
    materialize_command,
)
from jetsoftime.eventcommand import (
    CROSS_PLATFORM_INCOMPATIBLE_OPCODES,
    EventCommand,
    PC_ONLY_OPCODES,
    Platform,
)


class DiffStatus(Enum):
    """Status of a single diff line."""
    EQUAL = auto()
    MODIFIED = auto()
    LEFT_ONLY = auto()
    RIGHT_ONLY = auto()


class CopyEligibility(Enum):
    """Whether a diff line's command can be copied to the other side."""
    ALLOWED = auto()
    BLOCKED_PC_ONLY = auto()
    BLOCKED_CROSS_PLATFORM = auto()
    BLOCKED_READ_ONLY = auto()


def get_copy_eligibility(
    command: EventCommand,
    source_platform: Platform,
    target_platform: Platform,
    target_read_only: bool,
) -> CopyEligibility:
    """Determine whether a command can be copied from source to target.

    Returns the most specific blocking reason, or ALLOWED.
    """
    if target_read_only:
        return CopyEligibility.BLOCKED_READ_ONLY
    if source_platform == target_platform:
        return CopyEligibility.ALLOWED
    # Cross-platform copy
    if command.command in PC_ONLY_OPCODES:
        return CopyEligibility.BLOCKED_PC_ONLY
    if command.command in CROSS_PLATFORM_INCOMPATIBLE_OPCODES:
        return CopyEligibility.BLOCKED_CROSS_PLATFORM
    return CopyEligibility.ALLOWED


@dataclass
class DiffLine:
    """A single aligned pair of commands in the diff."""
    left: Optional[EventCommand]
    right: Optional[EventCommand]
    status: DiffStatus
    left_address: Optional[int] = None
    right_address: Optional[int] = None
    left_name: str = ""
    right_name: str = ""
    left_node_id: Optional[NodeId] = None
    right_node_id: Optional[NodeId] = None
    left_depth: int = 0
    right_depth: int = 0
    copy_left_to_right: CopyEligibility = CopyEligibility.ALLOWED
    copy_right_to_left: CopyEligibility = CopyEligibility.ALLOWED


@dataclass
class FunctionDiff:
    """Diff result for a single object function."""
    object_index: int
    function_index: int
    function_name: str
    lines: list[DiffLine] = field(default_factory=list)

    @property
    def is_identical(self) -> bool:
        return all(line.status == DiffStatus.EQUAL for line in self.lines)


@dataclass
class LocationDiff:
    """Diff result for an entire location's event script."""
    location_id: int
    functions: list[FunctionDiff] = field(default_factory=list)
    left_num_objects: int = 0
    right_num_objects: int = 0

    @property
    def is_identical(self) -> bool:
        return all(f.is_identical for f in self.functions)


def _freeze_args(args: Sequence) -> tuple:
    return tuple(
        bytes(a) if isinstance(a, (bytearray, bytes)) else a
        for a in args
    )


def _statement_signature(
    stmt: Statement,
    depth: int,
    script: EventScript,
    layout_cache: list[ScriptLayout | None],
) -> tuple:
    """Hashable structural signature for an AST Statement at `depth`.

    For `ConditionalNode`, the computed trailing `jump_bytes` operand is
    intentionally excluded so edits inside a conditional body do not flag
    unchanged enclosing `If` headers as MODIFIED. Including `depth` ensures
    the flattened pre-order sequence remains in 1-to-1 correspondence with
    the nested conditional tree.
    """
    match stmt:
        case CommandNode(command=cmd):
            return (depth, False, cmd.command, _freeze_args(cmd.args))
        case ConditionalNode(condition=cond):
            # Exclude trailing computed jump_bytes arg
            cond_args = cond.args[:-1] if cond.args else ()
            return (depth, True, cond.command, _freeze_args(cond_args))
        case GotoNode():
            if layout_cache[0] is None:
                layout_cache[0] = script.layout()
            opcode, arg = layout_cache[0].goto_encoded[stmt.node_id]
            return (depth, False, opcode, (arg,))
        case RawConditionalNode(condition=cond):
            if layout_cache[0] is None:
                layout_cache[0] = script.layout()
            jump_val = layout_cache[0].raw_cond_jump[stmt.node_id]
            base_args = cond.args[:-1] if cond.args else ()
            return (depth, False, cond.command, _freeze_args((*base_args, jump_val)))
        case _:
            raise TypeError(f"Unknown Statement type: {type(stmt)!r}")


def _flatten_ast_statements(
    stmts: list[Statement],
    depth: int = 0,
) -> list[tuple[Statement, int]]:
    """Flatten an AST statement tree into pre-order `(stmt, depth)` pairs."""
    out: list[tuple[Statement, int]] = []
    for stmt in stmts:
        out.append((stmt, depth))
        if isinstance(stmt, ConditionalNode):
            out.extend(_flatten_ast_statements(stmt.body, depth + 1))
    return out


@dataclass(slots=True)
class _FlatEntry:
    stmt: Statement
    cmd: EventCommand
    address: int
    name: str
    depth: int
    sig: tuple


def _build_flat_entries(
    slot: OwnedFunction,
    script: EventScript,
    layout: ScriptLayout,
) -> list[_FlatEntry]:
    func_strings = collect_func_strings(slot.body, script.strings)
    layout_box: list[ScriptLayout | None] = [layout]
    entries: list[_FlatEntry] = []
    for stmt, depth in _flatten_ast_statements(slot.body):
        addr = layout.node_offset[stmt.node_id]
        cmd = materialize_command(stmt, layout)
        text = c2t.command_to_text(cmd, addr, func_strings)
        sig = _statement_signature(stmt, depth, script, layout_box)
        entries.append(_FlatEntry(
            stmt=stmt,
            cmd=cmd,
            address=addr,
            name=text,
            depth=depth,
            sig=sig,
        ))
    return entries


def _diff_entries(
    left_entries: list[_FlatEntry],
    right_entries: list[_FlatEntry],
) -> list[DiffLine]:
    """Diff two flat AST statement sequences using SequenceMatcher."""
    left_sigs = [e.sig for e in left_entries]
    right_sigs = [e.sig for e in right_entries]

    matcher = difflib.SequenceMatcher(None, left_sigs, right_sigs)
    lines: list[DiffLine] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                le, re = left_entries[i], right_entries[j]
                lines.append(DiffLine(
                    left=le.cmd, right=re.cmd,
                    status=DiffStatus.EQUAL,
                    left_address=le.address, right_address=re.address,
                    left_name=le.name, right_name=re.name,
                    left_node_id=le.stmt.node_id, right_node_id=re.stmt.node_id,
                    left_depth=le.depth, right_depth=re.depth,
                ))
        elif tag == "replace":
            left_slice = list(range(i1, i2))
            right_slice = list(range(j1, j2))
            paired = min(len(left_slice), len(right_slice))
            for k in range(paired):
                le, re = left_entries[left_slice[k]], right_entries[right_slice[k]]
                lines.append(DiffLine(
                    left=le.cmd, right=re.cmd,
                    status=DiffStatus.MODIFIED,
                    left_address=le.address, right_address=re.address,
                    left_name=le.name, right_name=re.name,
                    left_node_id=le.stmt.node_id, right_node_id=re.stmt.node_id,
                    left_depth=le.depth, right_depth=re.depth,
                ))
            for k in range(paired, len(left_slice)):
                le = left_entries[left_slice[k]]
                lines.append(DiffLine(
                    left=le.cmd, right=None,
                    status=DiffStatus.LEFT_ONLY,
                    left_address=le.address, left_name=le.name,
                    left_node_id=le.stmt.node_id, left_depth=le.depth,
                ))
            for k in range(paired, len(right_slice)):
                re = right_entries[right_slice[k]]
                lines.append(DiffLine(
                    left=None, right=re.cmd,
                    status=DiffStatus.RIGHT_ONLY,
                    right_address=re.address, right_name=re.name,
                    right_node_id=re.stmt.node_id, right_depth=re.depth,
                ))
        elif tag == "delete":
            for i in range(i1, i2):
                le = left_entries[i]
                lines.append(DiffLine(
                    left=le.cmd, right=None,
                    status=DiffStatus.LEFT_ONLY,
                    left_address=le.address, left_name=le.name,
                    left_node_id=le.stmt.node_id, left_depth=le.depth,
                ))
        elif tag == "insert":
            for j in range(j1, j2):
                re = right_entries[j]
                lines.append(DiffLine(
                    left=None, right=re.cmd,
                    status=DiffStatus.RIGHT_ONLY,
                    right_address=re.address, right_name=re.name,
                    right_node_id=re.stmt.node_id, right_depth=re.depth,
                ))

    return lines


def _apply_copy_eligibility(
    lines: list[DiffLine],
    left_platform: Platform,
    right_platform: Platform,
    left_read_only: bool,
    right_read_only: bool,
) -> None:
    """Set copy_left_to_right and copy_right_to_left on each DiffLine."""
    for line in lines:
        if line.left is not None:
            line.copy_left_to_right = get_copy_eligibility(
                line.left, left_platform, right_platform, right_read_only,
            )
        else:
            line.copy_left_to_right = CopyEligibility.ALLOWED

        if line.right is not None:
            line.copy_right_to_left = get_copy_eligibility(
                line.right, right_platform, left_platform, left_read_only,
            )
        else:
            line.copy_right_to_left = CopyEligibility.ALLOWED


def eligibility_reason(eligibility: CopyEligibility) -> str:
    """Human-readable explanation for a blocked copy."""
    if eligibility == CopyEligibility.BLOCKED_PC_ONLY:
        return "PC-only opcode cannot be copied to SNES"
    if eligibility == CopyEligibility.BLOCKED_CROSS_PLATFORM:
        return "Cross-platform argument encoding differs"
    if eligibility == CopyEligibility.BLOCKED_READ_ONLY:
        return "Target is read-only"
    return ""


def compute_location_identical(
    left_script: EventScript,
    right_script: EventScript,
) -> bool:
    """Fast check: are two EventScripts identical structurally and command-by-command?

    Walks `OwnedFunction` ASTs directly with zero `command_to_text()` formatting
    and short-circuits on the first mismatch. Ignores computed `jump_bytes` on
    `ConditionalNode`s (while preserving nesting depth) and skips empty/unowned
    slots so it agrees exactly with `compute_location_diff(...).is_identical`.
    Note: like `compute_location_diff`, this compares owned function bodies rather
    than pointer-table-only `FunctionLink` target differences.
    """
    if left_script.is_corrupt or right_script.is_corrupt:
        return (
            left_script.is_corrupt == right_script.is_corrupt
            and left_script.raw_passthrough == right_script.raw_passthrough
        )

    left_objs = left_script.objects
    right_objs = right_script.objects
    max_objects = max(len(left_objs), len(right_objs))

    left_layout_box: list[ScriptLayout | None] = [None]
    right_layout_box: list[ScriptLayout | None] = [None]

    for obj_idx in range(max_objects):
        left_obj = left_objs[obj_idx] if obj_idx < len(left_objs) else None
        right_obj = right_objs[obj_idx] if obj_idx < len(right_objs) else None

        for func_id in range(FUNCTIONS_PER_OBJECT):
            left_slot = left_obj.slots[func_id] if left_obj is not None else None
            right_slot = right_obj.slots[func_id] if right_obj is not None else None

            left_flat = (
                _flatten_ast_statements(left_slot.body)
                if isinstance(left_slot, OwnedFunction)
                else []
            )
            right_flat = (
                _flatten_ast_statements(right_slot.body)
                if isinstance(right_slot, OwnedFunction)
                else []
            )
            if len(left_flat) != len(right_flat):
                return False
            for (l_stmt, l_depth), (r_stmt, r_depth) in zip(left_flat, right_flat):
                l_sig = _statement_signature(l_stmt, l_depth, left_script, left_layout_box)
                r_sig = _statement_signature(r_stmt, r_depth, right_script, right_layout_box)
                if l_sig != r_sig:
                    return False

    return True


def compute_location_diff(
    left_script: EventScript,
    right_script: EventScript,
    location_id: int,
    left_read_only: bool = False,
    right_read_only: bool = False,
) -> LocationDiff:
    """Compute a command-level diff between two EventScripts for the same location.

    Each object's 16 function slots are compared independently. Objects that
    exist only on one side produce entirely one-sided diff lines. Computed
    `jump_bytes` on `ConditionalNode`s are ignored so body edits do not flag
    unchanged enclosing conditional headers as MODIFIED.
    """
    left_objs = [] if left_script.is_corrupt else left_script.objects
    right_objs = [] if right_script.is_corrupt else right_script.objects

    left_layout = left_script.layout() if left_objs else None
    right_layout = right_script.layout() if right_objs else None

    max_objects = max(len(left_objs), len(right_objs))
    functions: list[FunctionDiff] = []

    for obj_idx in range(max_objects):
        left_obj = left_objs[obj_idx] if obj_idx < len(left_objs) else None
        right_obj = right_objs[obj_idx] if obj_idx < len(right_objs) else None

        for func_id in range(FUNCTIONS_PER_OBJECT):
            left_slot = left_obj.slots[func_id] if left_obj is not None else None
            right_slot = right_obj.slots[func_id] if right_obj is not None else None

            left_entries = (
                _build_flat_entries(left_slot, left_script, left_layout)
                if isinstance(left_slot, OwnedFunction) and left_layout is not None
                else []
            )
            right_entries = (
                _build_flat_entries(right_slot, right_script, right_layout)
                if isinstance(right_slot, OwnedFunction) and right_layout is not None
                else []
            )

            # Skip functions empty/unowned on both sides
            if not left_entries and not right_entries:
                continue

            diff_lines = _diff_entries(left_entries, right_entries)
            _apply_copy_eligibility(
                diff_lines,
                left_script.platform, right_script.platform,
                left_read_only, right_read_only,
            )

            functions.append(FunctionDiff(
                object_index=obj_idx,
                function_index=func_id,
                function_name=get_function_name(func_id),
                lines=diff_lines,
            ))

    return LocationDiff(
        location_id=location_id,
        functions=functions,
        left_num_objects=left_script.num_objects,
        right_num_objects=right_script.num_objects,
    )


def _find_node_with_depth(
    script: EventScript,
    node_id: NodeId,
) -> tuple[StatementContainer, int, Statement, int]:
    """Locate `(parent_container, index_in_body, statement, live_depth)` for `node_id`."""
    def _search(
        container: StatementContainer,
        depth: int,
    ) -> tuple[StatementContainer, int, Statement, int] | None:
        for idx, stmt in enumerate(container.body):
            if stmt.node_id == node_id:
                return (container, idx, stmt, depth)
            if isinstance(stmt, ConditionalNode):
                found = _search(stmt, depth + 1)
                if found is not None:
                    return found
        return None

    for obj in script.objects:
        for slot in obj.slots:
            if isinstance(slot, OwnedFunction):
                found = _search(slot, 0)
                if found is not None:
                    return found
    raise KeyError(f"NodeId {node_id} not found")


def _find_insertion_slot(
    func_diff: FunctionDiff,
    line_index: int,
    src_depth: int,
    target_script: EventScript,
    *,
    left_to_right: bool,
    inserted_nodes: dict[int, NodeId],
) -> tuple[StatementContainer, int]:
    """Resolve `(dest_container, dest_index)` for inserting a one-sided command
    into `target_script`.

    Walks backwards through `func_diff.lines` to find the nearest preceding
    surviving node in `target_script` (either pre-existing or inserted earlier
    in this batch) and uses its live nesting depth to place the new statement
    inside a preceding `ConditionalNode`, as a sibling, or outside enclosing
    conditionals.
    """
    obj_idx = func_diff.object_index
    func_id = func_diff.function_index
    if not (0 <= obj_idx < len(target_script.objects)):
        raise ValueError(f"Target Object {obj_idx:02X} does not exist.")

    slot = target_script.objects[obj_idx].slots[func_id]
    if not isinstance(slot, OwnedFunction):
        slot = OwnedFunction(body=[])
        target_script.objects[obj_idx].slots[func_id] = slot
        target_script.mark_dirty()

    for prev_idx_in_diff in range(line_index - 1, -1, -1):
        prev_dl = func_diff.lines[prev_idx_in_diff]
        prev_nid = inserted_nodes.get(id(prev_dl))
        if prev_nid is None:
            prev_nid = prev_dl.right_node_id if left_to_right else prev_dl.left_node_id
        if prev_nid is None:
            continue
        try:
            prev_container, idx_in_container, prev_node, prev_depth = _find_node_with_depth(
                target_script, prev_nid
            )
        except KeyError:
            # Preceding node was deleted earlier in this batch; keep walking back.
            continue

        if isinstance(prev_node, ConditionalNode) and src_depth > prev_depth:
            return (prev_node, 0)

        if src_depth < prev_depth:
            cur_container: StatementContainer = prev_container
            cur_idx = idx_in_container
            cur_depth = prev_depth
            while cur_depth > src_depth and isinstance(cur_container, ConditionalNode):
                cur_container, cur_idx, _ = target_script.find_node(cur_container.node_id)
                cur_depth -= 1
            return (cur_container, cur_idx + 1)

        return (prev_container, idx_in_container + 1)

    return (slot, 0)


def copy_diff_lines(
    diff: LocationDiff,
    lines: Sequence[DiffLine],
    source_script: EventScript,
    target_script: EventScript,
    *,
    left_to_right: bool,
) -> None:
    """Apply a batch of selected `DiffLine` copies to `target_script` atomically.

    Runs inside `with target_script.transaction():` so any `CompileError`
    (e.g. `JumpRangeError`, `EmptyFunctionError`) rolls back the entire batch.
    Handles modifications (preserving `NodeId`s and backward/forward `Goto`s),
    one-sided insertions (respecting conditional nesting and multi-line new
    conditional blocks), one-sided deletions, and symbolic `Goto` target
    remapping onto aligned or co-copied statements.
    """
    if not lines:
        return

    line_locations: dict[int, tuple[int, int, FunctionDiff]] = {}
    src_to_tgt_nid: dict[NodeId, NodeId] = {}
    for f_pos, fd in enumerate(diff.functions):
        for l_pos, dl in enumerate(fd.lines):
            line_locations[id(dl)] = (f_pos, l_pos, fd)
            if dl.left_node_id is not None and dl.right_node_id is not None:
                if left_to_right:
                    src_to_tgt_nid[dl.left_node_id] = dl.right_node_id
                else:
                    src_to_tgt_nid[dl.right_node_id] = dl.left_node_id

    ordered_entries: list[tuple[int, int, FunctionDiff, DiffLine]] = []
    for dl in lines:
        loc = line_locations.get(id(dl))
        if loc is not None:
            f_pos, l_pos, fd = loc
            ordered_entries.append((f_pos, l_pos, fd, dl))
    ordered_entries.sort(key=lambda item: (item[0], item[1]))

    if not ordered_entries:
        return

    with target_script.transaction():
        inserted_nodes: dict[int, NodeId] = {}
        copied_gotos: list[tuple[NodeId, NodeId]] = []

        for _, l_pos, fd, dl in ordered_entries:
            if dl.status == DiffStatus.EQUAL:
                continue

            if left_to_right:
                src_cmd = dl.left
                src_nid = dl.left_node_id
                src_depth = dl.left_depth
                tgt_nid = dl.right_node_id
                is_insert = dl.status == DiffStatus.LEFT_ONLY
                is_delete = dl.status == DiffStatus.RIGHT_ONLY
            else:
                src_cmd = dl.right
                src_nid = dl.right_node_id
                src_depth = dl.right_depth
                tgt_nid = dl.left_node_id
                is_insert = dl.status == DiffStatus.RIGHT_ONLY
                is_delete = dl.status == DiffStatus.LEFT_ONLY

            if dl.status == DiffStatus.MODIFIED:
                if tgt_nid is None or src_cmd is None:
                    continue
                # Pass an explicit RawRelativeTarget for Gotos so replace_statement
                # neither triggers a premature mid-transaction compile nor resolves
                # source-script offsets against target-script addresses; aligned
                # targets are upgraded symbolically in the post-loop pass below.
                explicit_target = (
                    RawRelativeTarget(src_cmd.command, src_cmd.args[-1])
                    if is_goto_command(src_cmd)
                    else None
                )
                replaced = target_script.replace_statement(
                    tgt_nid, src_cmd, target=explicit_target
                )
                if isinstance(replaced, GotoNode) and src_nid is not None:
                    copied_gotos.append((replaced.node_id, src_nid))

            elif is_insert:
                if src_cmd is None:
                    continue
                dest_container, dest_index = _find_insertion_slot(
                    fd,
                    l_pos,
                    src_depth,
                    target_script,
                    left_to_right=left_to_right,
                    inserted_nodes=inserted_nodes,
                )
                inserted = target_script.insert_command(dest_container, dest_index, src_cmd)
                inserted_nodes[id(dl)] = inserted.node_id
                if src_nid is not None:
                    src_to_tgt_nid[src_nid] = inserted.node_id
                    if isinstance(inserted, GotoNode):
                        copied_gotos.append((inserted.node_id, src_nid))

            elif is_delete:
                if tgt_nid is not None:
                    target_script.delete_nodes([tgt_nid])

        # Remap copied GotoNodes whose source target aligns with a target-side
        # node (either an existing EQUAL/MODIFIED line or a co-copied node).
        for tgt_goto_nid, src_goto_nid in copied_gotos:
            try:
                src_stmt = source_script.get_node(src_goto_nid)
                tgt_stmt = target_script.get_node(tgt_goto_nid)
            except KeyError:
                continue
            if not (isinstance(src_stmt, GotoNode) and isinstance(tgt_stmt, GotoNode)):
                continue
            if isinstance(src_stmt.target, NodeTarget):
                mapped_tgt = src_to_tgt_nid.get(src_stmt.target.node_id)
                if mapped_tgt is not None:
                    try:
                        target_script.get_node(mapped_tgt)
                    except KeyError:
                        continue
                    tgt_stmt.target = NodeTarget(mapped_tgt)
                    target_script.mark_dirty()
            elif isinstance(src_stmt.target, ScriptEndTarget):
                tgt_stmt.target = ScriptEndTarget()
                target_script.mark_dirty()
