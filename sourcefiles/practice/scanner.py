"""Detects Chrono Trigger Practice ROM save-state blocks in event scripts.

The practice hack gates room-startup state setup behind a check of flag byte
0x7F0021 (unused treasure-flag space in vanilla Chrono Trigger) against a
nonzero value.  That flag is set by the *previous* location's event code
before the room transition, never by the destination room itself, so the
guard is the only thing the destination room's own script needs to contain.

The value compared against selects *which* of that room's save states to
restore.

Because a conditional's forward jump distance is capped at 0xFF bytes, a
save state whose setup does not fit in one block splits it across several
consecutive `if (0x7F0021 == N) { ... }` blocks.  Each such block is a
"segment"; one save state is the union of every segment sharing its guard
value, in execution order.

Segments are not confined to Object 0's Startup function.  A second save
state in particular can live in an unrelated object and function (for
example, the Load Stats state for Masamune), so every object's every
OwnedFunction is searched.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
import warnings

from eventast import (
    CommandNode,
    ConditionalNode,
    EventScript,
    OwnedFunction,
    RawConditionalNode,
    Statement,
)
from gamebackend import GameBackend
from jetsoftime.eventcommand import EventCommand, Operation, Platform

PRACTICE_FLAG_ADDRESS = 0x7F0021
MEM_COPY_COMMAND = 0x4E

# A location's save states are keyed by (location id, guard value)
SaveStateKey = tuple[int, int]

_GUARD_COMMAND = 0x16
# The guard command encodes its flag as a byte offset from 0x7F0000, with
# offsets past 0x7F00FF setting the high bit of the operator byte instead of
# widening the offset. 0x7F0021 is below that, so the operator is a plain
# EQUALS.
_FLAG_OFFSET = PRACTICE_FLAG_ADDRESS - 0x7F0000
_EXPECTED_OPERATOR = int(Operation.EQUALS)

# Location name that decodes to bad event data and loops indefinitely rather
# than raise, so it must be skipped rather than caught.
_UNSCANNABLE_LOCATION_NAME_MARKER = "(Bad Event Data Packet)"


class MalformedPracticeGuardError(ValueError):
    """Raised when a practice-flag guard conditional has a misaligned or
    overlapping jump target (parsed as RawConditionalNode)."""


@dataclass
class PracticeSegment:
    """One practice-flag-guarded block whose body writes state.

    `guard_node` is the owning ConditionalNode, `mem_copies` holds the live
    Mem Copy CommandNodes in execution order, and `guard_value` is the flag
    value this block is gated on.
    """
    guard_node: Optional[ConditionalNode]
    mem_copies: list[CommandNode]
    guard_value: int


@dataclass
class PracticeSaveState:
    """One location's practice-hack setup for a single guard value."""
    location_id: int
    location_name: str
    segments: list[PracticeSegment]
    guard_value: int

    @property
    def key(self) -> SaveStateKey:
        return (self.location_id, self.guard_value)

    @property
    def mem_copies_in_order(self) -> list[CommandNode]:
        """Every Mem Copy CommandNode across all segments, in execution order."""
        return [mem_copy for segment in self.segments for mem_copy in segment.mem_copies]


def is_unscannable_location(location_name: str) -> bool:
    """Whether `location_name` is a known placeholder for degenerate event data."""
    return _UNSCANNABLE_LOCATION_NAME_MARKER in location_name


def mem_copy_destination(command: EventCommand) -> int:
    """The absolute WRAM address a Mem Copy writes to.

    The inverse of EventCommand.mem_copy()'s encoding: args[0] is the low
    16 bits, args[1] the bank byte. Kept here rather than open-coded at
    each caller so the opcode's arg layout is asserted in exactly one
    place."""
    return command.args[0] | (command.args[1] << 16)


def mem_copy_data(command: EventCommand) -> bytearray:
    """The payload a Mem Copy writes -- its trailing data blob arg."""
    return command.args[3]


def _practice_guard_value(condition: EventCommand) -> Optional[int]:
    """If `condition` is a nonzero practice-flag guard (`0x7F0021 == N`),
    return `N`; otherwise None."""
    if condition.command != _GUARD_COMMAND or len(condition.args) < 3:
        return None
    offset, value, operator = condition.args[0], condition.args[1], condition.args[2]
    if offset == _FLAG_OFFSET and operator == _EXPECTED_OPERATOR and value != 0:
        return value
    return None


def _collect_mem_copies(stmts: list[Statement]) -> list[CommandNode]:
    """Collect every Mem Copy CommandNode inside `stmts` in execution order,
    raising `MalformedPracticeGuardError` if any nested misaligned practice
    guard is encountered."""
    found: list[CommandNode] = []
    for stmt in stmts:
        if isinstance(stmt, CommandNode) and stmt.command.command == MEM_COPY_COMMAND:
            found.append(stmt)
        elif isinstance(stmt, ConditionalNode):
            found.extend(_collect_mem_copies(stmt.body))
        elif isinstance(stmt, RawConditionalNode):
            guard_value = _practice_guard_value(stmt.condition)
            if guard_value is not None:
                raise MalformedPracticeGuardError(
                    f"Misaligned practice guard (value={guard_value}) at node {stmt.node_id}"
                )
    return found


def find_practice_segments(script: EventScript) -> list[PracticeSegment]:
    """Every practice-flag-guarded, Mem-Copy-bearing block anywhere in
    `script`, in execution order, each tagged with the guard value that
    selects it."""
    if script.num_objects == 0 or script.is_corrupt or script.platform != Platform.SNES:
        return []

    segments: list[PracticeSegment] = []

    def _scan_body(stmts: list[Statement]) -> None:
        for stmt in stmts:
            if isinstance(stmt, ConditionalNode):
                guard_value = _practice_guard_value(stmt.condition)
                if guard_value is not None:
                    mem_copies = _collect_mem_copies(stmt.body)
                    if mem_copies:
                        segments.append(PracticeSegment(stmt, mem_copies, guard_value))
                else:
                    # Descend into non-guard conditionals so any nested
                    # practice-flag guard is still found.
                    _scan_body(stmt.body)
            elif isinstance(stmt, RawConditionalNode):
                guard_value = _practice_guard_value(stmt.condition)
                if guard_value is not None:
                    raise MalformedPracticeGuardError(
                        f"Misaligned practice guard (value={guard_value}) at node {stmt.node_id}"
                    )

    for obj in script.objects:
        for slot in obj.slots:
            if isinstance(slot, OwnedFunction):
                _scan_body(slot.body)

    return segments


def find_practice_save_states(
        script: EventScript,
        location_id: int,
        location_name: str,
) -> list[PracticeSaveState]:
    """`script`'s save states, one per distinct guard value, ordered by value."""
    segments_by_value: dict[int, list[PracticeSegment]] = {}
    for segment in find_practice_segments(script):
        segments_by_value.setdefault(segment.guard_value, []).append(segment)

    return [
        PracticeSaveState(location_id, location_name, segments_by_value[value], value)
        for value in sorted(segments_by_value)
    ]


def scan_backend_for_save_states(backend: GameBackend) -> dict[SaveStateKey, PracticeSaveState]:
    """Scan every location in `backend` for practice-hack save-state blocks,
    keyed by (location id, guard value) -- a location with more than one
    entry point contributes more than one entry.

    Locations with no such block, or with known-degenerate event data, are
    omitted from the result.
    """
    save_states: dict[SaveStateKey, PracticeSaveState] = {}
    for location_id, location_name in backend.get_location_list():
        if is_unscannable_location(location_name):
            continue

        script = backend.get_script(location_id)
        try:
            location_states = find_practice_save_states(script, location_id, location_name)
        except MalformedPracticeGuardError as error:
            warnings.warn(
                f"Skipping location 0x{location_id:03X} ({location_name}): {error}",
                stacklevel=2,
            )
            continue

        for save_state in location_states:
            save_states[save_state.key] = save_state

    return save_states
