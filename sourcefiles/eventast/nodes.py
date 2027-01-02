"""AST node definitions, target references, layout results, and error types
for Chrono Trigger event scripts (SNES and PC)."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto
from typing import NewType, TypeAlias

from jetsoftime.eventcommand import EventCommand

BytesLike: TypeAlias = bytes | bytearray | memoryview

ObjectId = NewType("ObjectId", int)
NodeId = NewType("NodeId", int)

FUNCTIONS_PER_OBJECT = 16
OBJ_PTR_TABLE_SIZE = FUNCTIONS_PER_OBJECT * 2  # 32 bytes per object
MAX_SNES_OBJECTS = 0x40
MAX_PC_OBJECTS = 0x80  # 128 objects: max addressable by 1-byte (2 * obj_id) operands
MAX_SNES_EVENT_SIZE = 0x1700  # Enforced at ROM write-back time, not during AST compilation
MAX_JUMP_OFFSET = 0xFF
MAX_CONDITIONAL_BODY_BYTES = MAX_JUMP_OFFSET - 1  # jump_bytes = body_len + 1 <= 255
MAX_SCRIPT_ADDRESS = 0xFFFF

CONDITIONAL_OPCODES: frozenset[int] = frozenset(EventCommand.conditional_commands)
GOTO_OPCODES: frozenset[int] = frozenset({0x10, 0x11})
STR_OPCODES: frozenset[int] = frozenset(EventCommand.str_commands)

# Every opcode whose arg0 encodes `2 * obj_id`.
# Note: 0x27 and 0x28 are conditional commands (ConditionalNode.condition).
OBJ_REF_OPCODES: frozenset[int] = frozenset({
    0x02, 0x03, 0x04, 0x0A, 0x0B, 0x0C,
    0x1E, 0x1F, 0x21, 0x23, 0x25, 0x26,
    0x27, 0x28, 0x7C, 0x7D, 0x94, 0x98,
    0x9E, 0xA8, 0xB5,
})

OBJ_CALL_OPCODES: frozenset[int] = frozenset({0x02, 0x03, 0x04})


def is_conditional_command(command: EventCommand) -> bool:
    """Return True if `command` is a conditional jump carrying a jump-offset operand."""
    return (
        command.command in CONDITIONAL_OPCODES
        and command.num_args > 0
        and bool(command.args)
    )


def is_goto_command(command: EventCommand) -> bool:
    """Return True if `command` is an unconditional Goto (0x10/0x11) with an operand."""
    return (
        command.command in GOTO_OPCODES
        and command.num_args > 0
        and bool(command.args)
    )


def clone_command(command: EventCommand) -> EventCommand:
    """Deep-copy an EventCommand, including mutable bytearray payload args."""
    copied = command.copy()
    copied.args = [
        bytearray(arg) if isinstance(arg, bytearray) else arg
        for arg in command.args
    ]
    return copied


# --------------------------------------------------------------------------- #
# Structured compilation errors                                               #
# --------------------------------------------------------------------------- #

class CompileError(ValueError):
    """Raised when an EventScript cannot be lowered to valid bytecode.

    Subclasses ValueError so existing callers catching ValueError keep working.
    """


class JumpRangeError(CompileError):
    """Raised when a conditional or Goto jump offset falls outside 0..255."""

    def __init__(
        self,
        node_id: NodeId,
        distance: int,
        max_distance: int = MAX_JUMP_OFFSET,
        message: str = "",
    ):
        self.node_id = node_id
        self.distance = distance
        self.max_distance = max_distance
        if not message:
            message = (
                f"Jump at node {node_id} out of range (0..{max_distance}): {distance}"
            )
        super().__init__(message)


class ObjectLimitError(CompileError):
    """Raised when a SNES script exceeds the 0x40-object hardware limit."""


class PacketSizeError(CompileError):
    """Raised when a compiled script exceeds the platform packet size limit."""


class DanglingJumpError(CompileError):
    """Raised when a Goto or RawConditionalNode references a missing target."""

    def __init__(self, node_id: NodeId, message: str = ""):
        self.node_id = node_id
        super().__init__(message or f"Jump at node {node_id} references a missing target")


class DanglingLinkError(CompileError):
    """Raised when a FunctionLink references a missing function or statement."""

    def __init__(self, obj_index: int, func_id: int, message: str = ""):
        self.obj_index = obj_index
        self.func_id = func_id
        super().__init__(
            message or f"Link at Obj {obj_index:02X} Func {func_id:X} references a missing target"
        )


class EmptyFunctionError(CompileError):
    """Raised when an OwnedFunction compiles to zero bytes."""

    def __init__(self, obj_index: int, func_id: int, message: str = ""):
        self.obj_index = obj_index
        self.func_id = func_id
        super().__init__(
            message
            or f"OwnedFunction at Obj {obj_index:02X} Func {func_id:X} cannot be empty (0 bytes)"
        )


# --------------------------------------------------------------------------- #
# Jump and link target references                                             #
# --------------------------------------------------------------------------- #

@dataclass(frozen=True, slots=True)
class NodeTarget:
    """Targets the start of any Statement anywhere in the script."""
    node_id: NodeId


@dataclass(frozen=True, slots=True)
class FunctionEndTarget:
    """Targets the exact byte immediately after a specific OwnedFunction."""
    object_uid: ObjectId
    func_id: int


@dataclass(frozen=True, slots=True)
class ScriptEndTarget:
    """Targets len(data) (the exact end of the event script)."""


@dataclass(frozen=True, slots=True)
class MidInstructionTarget:
    """Targets byte +byte_offset inside a specific Statement (e.g. vanilla 0x11D)."""
    node_id: NodeId
    byte_offset: int


@dataclass(frozen=True, slots=True)
class RawRelativeTarget:
    """Escape hatch for an unresolvable raw jump offset."""
    opcode: int
    raw_offset: int


JumpTarget: TypeAlias = (
    NodeTarget
    | FunctionEndTarget
    | ScriptEndTarget
    | MidInstructionTarget
    | RawRelativeTarget
)


@dataclass(frozen=True, slots=True)
class FunctionEntryTarget:
    """Standard link targeting another OwnedFunction's entry point."""
    object_uid: ObjectId
    func_id: int


@dataclass(frozen=True, slots=True)
class StatementEntryTarget:
    """Mid-function entry link targeting a specific Statement (e.g. Practice 0x031)."""
    node_id: NodeId


@dataclass(frozen=True, slots=True)
class RawOffsetLinkTarget:
    """Fallback for genuinely out-of-bounds or unresolvable function pointers."""
    offset: int


LinkTarget: TypeAlias = (
    FunctionEntryTarget
    | StatementEntryTarget
    | RawOffsetLinkTarget
)


# --------------------------------------------------------------------------- #
# Statement AST nodes                                                         #
# --------------------------------------------------------------------------- #

@dataclass(slots=True)
class Statement:
    """Base class for executable AST nodes inside an OwnedFunction or ConditionalNode."""
    node_id: NodeId


@dataclass(slots=True)
class CommandNode(Statement):
    """Any non-conditional, non-Goto event command."""
    command: EventCommand


@dataclass(slots=True)
class ConditionalNode(Statement):
    """Structured conditional jump (0x12..0xD2, plus 0x6E on PC) owning its body.

    The trailing jump_bytes operand on `condition` is ignored during editing
    and recomputed from `len(compiled(body)) + 1` during lowering.
    """
    condition: EventCommand
    body: list[Statement] = field(default_factory=list)
    zero_jump_raw: bool = False  # Preserves vanilla Loc 0x001 Obj 10 (jump==0) until edited


@dataclass(slots=True)
class GotoNode(Statement):
    """Unconditional jump (0x10 forward / 0x11 backward) with a symbolic target."""
    target: JumpTarget
    original_opcode: int = 0x10  # Preserves opcode when target_addr == goto_addr + 1


@dataclass(slots=True)
class RawConditionalNode(Statement):
    """Flat fallback for misaligned or overlapping conditionals in existing ROMs.

    Allows lossless round-trip on hand-hacked scripts with non-hierarchical
    conditionals without corrupting surrounding commands.
    """
    condition: EventCommand
    target: JumpTarget


# --------------------------------------------------------------------------- #
# Function slots and script objects                                           #
# --------------------------------------------------------------------------- #

class EmptyPointerStrategy(Enum):
    """How an EmptySlot resolves its 16-bit entry pointer during compilation."""
    PREV_REAL = auto()      # Closest preceding OwnedFunction in same object (default)
    STARTUP = auto()        # Slot 0 of the same object (used by break_function_link)
    END_OF_SCRIPT = auto()  # len(data) (preserves vanilla Loc 0x031 Obj 0F)


@dataclass(slots=True)
class OwnedFunction:
    """Function slot that owns its own executable statement list."""
    body: list[Statement] = field(default_factory=list)
    trailing_raw: bytes = b""


@dataclass(slots=True)
class EmptySlot:
    """Uninitialized / vacant function slot (eligible for append/init)."""
    pointer_strategy: EmptyPointerStrategy = EmptyPointerStrategy.PREV_REAL


@dataclass(slots=True)
class FunctionLink:
    """Explicit link sharing bytecode with another function or sub-entry point."""
    target: LinkTarget


FunctionSlot: TypeAlias = OwnedFunction | EmptySlot | FunctionLink


@dataclass(slots=True)
class ScriptObject:
    """One event object with 16 function slots (Startup, Activate, Touch, Arb 0..C)."""
    uid: ObjectId
    slots: list[FunctionSlot]


# --------------------------------------------------------------------------- #
# Compilation layout & output                                                 #
# --------------------------------------------------------------------------- #

@dataclass(frozen=True, slots=True)
class ScriptLayout:
    """Resolved addresses and sizes produced by compiling an EventScript."""
    node_offset: dict[NodeId, int]
    node_size: dict[NodeId, int]
    cond_body_size: dict[NodeId, int]
    func_span: dict[tuple[ObjectId, int], tuple[int, int]]
    slot_ptr: dict[tuple[int, int], int]
    goto_encoded: dict[NodeId, tuple[int, int]]  # node_id -> (opcode, arg)
    raw_cond_jump: dict[NodeId, int]             # node_id -> computed jump byte
    script_end: int


@dataclass(frozen=True, slots=True)
class CompiledScript:
    """Result of lowering an EventScript to raw CT bytecode plus its layout."""
    num_objects: int
    data: bytearray
    layout: ScriptLayout

    def to_packet_bytes(self) -> bytearray:
        """Full decompressed packet including the leading object-count byte."""
        return bytearray([self.num_objects]) + self.data
