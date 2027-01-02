from pathlib import Path

import pytest

from eventast import (
    ConditionalNode,
    EventScript,
    MidInstructionTarget,
    RawConditionalNode,
)
from gamebackend import SnesBackend
from jetsoftime.eventcommand import EventCommand, Operation, Platform

from practice.scanner import (
    MalformedPracticeGuardError,
    PRACTICE_FLAG_ADDRESS,
    find_practice_save_states,
    find_practice_segments,
    is_unscannable_location,
    scan_backend_for_save_states,
)
from tests.helpers import StubBackend

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_PRACTICE_US_ROM = _REPO_ROOT / "Chrono Trigger Practice.smc"
_PRACTICE_JP_ROM = _REPO_ROOT / "Chrono Trigger Practice (J).smc"


def _practice_guard(jump_bytes: int = 0, value: int = 1) -> EventCommand:
    return EventCommand.if_mem_op_value(PRACTICE_FLAG_ADDRESS, Operation.EQUALS, value, 1, jump_bytes)


def _other_guard(jump_bytes: int = 0) -> EventCommand:
    # Different flag-memory address; must never be mistaken for the practice guard.
    return EventCommand.if_mem_op_value(0x7F0022, Operation.EQUALS, 1, 1, jump_bytes)


def _mem_copy_dest(command: EventCommand) -> int:
    """Decode a Mem Copy (0x4E) command's 24-bit SNES destination address
    from args[0] (16-bit offset) and args[1] (bank byte)."""
    return command.args[0] | (command.args[1] << 16)


def _build_guarded_script(
    *blocks: tuple[EventCommand, list[EventCommand]],
    extra_plain_prefix_object: bool = False,
) -> EventScript:
    """Build an EventScript whose Startup (on Obj 0, or Obj 1 when
    `extra_plain_prefix_object=True`) holds the given `(condition, body_cmds)`
    blocks followed by a trailing Return."""
    script = EventScript()
    if extra_plain_prefix_object:
        script.append_object()
    obj_idx = script.append_object([])
    f0 = script.get_owned_function(obj_idx, 0)
    stmts = [
        ConditionalNode(
            script.allocate_node_id(),
            cond,
            [script.make_statement(cmd) for cmd in body_cmds],
        )
        for cond, body_cmds in blocks
    ]
    stmts.append(script.make_statement(EventCommand.return_cmd()))
    script.insert_statements(f0, 0, stmts)
    return script


def test_finds_single_segment_with_mem_copy():
    script = _build_guarded_script(
        (_practice_guard(), [EventCommand.mem_copy(0x7E2603, bytearray([0x64, 0x00]))]),
    )

    segments = find_practice_segments(script)

    assert len(segments) == 1
    assert isinstance(segments[0].guard_node, ConditionalNode)
    assert len(segments[0].mem_copies) == 1
    command = segments[0].mem_copies[0].command
    assert command.command == EventCommand.mem_copy(0x7E0000, bytearray()).command  # 0x4E Mem Copy
    assert _mem_copy_dest(command) == 0x7E2603
    assert bytes(command.args[3]) == bytes([0x64, 0x00])  # args[3] = copied payload bytes


def test_finds_multiple_segments_in_execution_order():
    """Mirrors the real ROM: state too large for one 0xFF-byte jump gets split
    across several consecutive guarded blocks."""
    script = _build_guarded_script(
        (_practice_guard(), [EventCommand.mem_copy(0x7E2600, bytearray([0x01]))]),
        (_practice_guard(), [EventCommand.mem_copy(0x7F0050, bytearray([0x02]))]),
    )

    segments = find_practice_segments(script)

    assert len(segments) == 2
    addresses = [
        _mem_copy_dest(node.command)
        for segment in segments
        for node in segment.mem_copies
    ]
    assert addresses == [0x7E2600, 0x7F0050]


def test_ignores_guard_on_different_address():
    script = _build_guarded_script(
        (_other_guard(), [EventCommand.mem_copy(0x7E2603, bytearray([0x64]))]),
    )

    assert find_practice_segments(script) == []


def test_ignores_practice_guard_with_no_mem_copy():
    script = _build_guarded_script(
        (_practice_guard(), [EventCommand.return_cmd()]),
    )

    assert find_practice_segments(script) == []


def test_empty_script_has_no_segments():
    assert find_practice_segments(EventScript()) == []


def test_separates_save_states_by_guard_value():
    """A room reachable at two entry points carries one guarded block set
    per entry point, distinguished only by the value compared against.
    They hold different data and must never be merged into one state."""
    script = _build_guarded_script(
        (_practice_guard(), [EventCommand.mem_copy(0x7E2603, bytearray([0xAA]))]),
        (_practice_guard(value=2), [EventCommand.mem_copy(0x7E2603, bytearray([0xBB]))]),
    )

    save_states = find_practice_save_states(script, 0x070, "Truce Canyon")

    assert [state.guard_value for state in save_states] == [1, 2]
    assert [state.key for state in save_states] == [(0x070, 1), (0x070, 2)]
    values = [bytes(node.command.args[3]) for state in save_states for node in state.mem_copies_in_order]
    assert values == [bytes([0xAA]), bytes([0xBB])]


def test_ignores_guard_on_value_zero():
    """Value 0 is the flag's cleared/default state -- 'arrived through
    normal gameplay' -- so a block gated on it is ordinary game code, not
    practice-hack state setup, and must never be treated as editable."""
    script = _build_guarded_script(
        (_practice_guard(value=0), [EventCommand.mem_copy(0x7E2603, bytearray([0x64]))]),
    )

    assert find_practice_segments(script) == []


def test_finds_segments_outside_object_zero_startup():
    """A second save state can live in an unrelated object/function (seen
    at object 8 / function 4 on the real ROM), so every object's every
    function is searched -- not just Object 0's Startup."""
    # Two objects: Object 0 holds the plain startup; Object 1 holds the guarded block.
    script = _build_guarded_script(
        (_practice_guard(value=2), [EventCommand.mem_copy(0x7E2603, bytearray([0x77]))]),
        extra_plain_prefix_object=True,
    )

    segments = find_practice_segments(script)

    assert len(segments) == 1
    assert segments[0].guard_value == 2
    assert bytes(segments[0].mem_copies[0].command.args[3]) == bytes([0x77])


def test_finds_nested_practice_guard_inside_outer_conditional():
    """A practice guard nested inside another conditional must still be discovered."""
    script = EventScript()
    script.append_object([])
    f0 = script.get_owned_function(0, 0)

    mc_node = script.make_statement(EventCommand.mem_copy(0x7E2603, bytearray([0x55])))
    inner_guard = ConditionalNode(script.allocate_node_id(), _practice_guard(value=1), [mc_node])
    outer_cond = ConditionalNode(script.allocate_node_id(), _other_guard(), [inner_guard])
    script.insert_statements(f0, 0, [outer_cond, script.make_statement(EventCommand.return_cmd())])

    segments = find_practice_segments(script)

    assert len(segments) == 1
    assert segments[0].guard_node is inner_guard
    assert segments[0].mem_copies == [mc_node]


def test_misaligned_practice_guard_raises_error():
    """A misaligned practice guard (parsed as RawConditionalNode) must be
    treated as an error, bailing out of the whole location even when earlier
    segments in the same script were valid."""
    script = EventScript()
    script.append_object([])
    f0 = script.get_owned_function(0, 0)

    valid_mc = script.make_statement(EventCommand.mem_copy(0x7E2603, bytearray([0x11])))
    valid_guard = ConditionalNode(script.allocate_node_id(), _practice_guard(value=1), [valid_mc])
    mc_bad = script.make_statement(EventCommand.mem_copy(0x7F0050, bytearray(range(20))))
    raw_guard = RawConditionalNode(
        node_id=script.allocate_node_id(),
        condition=_practice_guard(value=1),
        target=MidInstructionTarget(mc_bad.node_id, 14),
    )
    script.insert_statements(
        f0, 0, [valid_guard, raw_guard, mc_bad, script.make_statement(EventCommand.return_cmd())]
    )

    with pytest.raises(MalformedPracticeGuardError):
        find_practice_segments(script)


def test_nested_misaligned_practice_guard_inside_valid_guard_raises_error():
    script = EventScript()
    script.append_object([])
    f0 = script.get_owned_function(0, 0)

    mc_bad = script.make_statement(EventCommand.mem_copy(0x7F0050, bytearray(range(20))))
    nested_raw = RawConditionalNode(
        node_id=script.allocate_node_id(),
        condition=_practice_guard(value=1),
        target=MidInstructionTarget(mc_bad.node_id, 14),
    )
    outer_guard = ConditionalNode(
        script.allocate_node_id(),
        _practice_guard(value=1),
        [nested_raw, mc_bad],
    )
    script.insert_statements(f0, 0, [outer_guard, script.make_statement(EventCommand.return_cmd())])

    with pytest.raises(MalformedPracticeGuardError):
        find_practice_segments(script)


def test_pc_script_returns_no_practice_segments():
    pc_script = EventScript(platform=Platform.PC)
    pc_script.append_object([])
    f0 = pc_script.get_owned_function(0, 0)
    # PC 0x4E has only 3 args [dest(2), len(2), blob] — must never crash scanner
    pc_mc = EventCommand.mem_copy(0x7E2603, bytearray([0x11]))
    pc_mc.arg_lens = [2, 2, 1]
    pc_mc.num_args = 3
    pc_mc.args = [0x2603, 3, bytearray([0x11])]
    cond = ConditionalNode(pc_script.allocate_node_id(), _practice_guard(), [pc_script.make_statement(pc_mc)])
    pc_script.insert_statements(f0, 0, [cond, pc_script.make_statement(EventCommand.return_cmd())])

    assert find_practice_segments(pc_script) == []


def test_scan_backend_bails_out_of_location_with_misaligned_practice_guard():
    """When scanning a backend, a location with a misaligned practice guard
    warns and is skipped entirely without disrupting other valid locations."""
    bad_script = EventScript()
    bad_script.append_object([])
    bad_f0 = bad_script.get_owned_function(0, 0)
    valid_mc = bad_script.make_statement(EventCommand.mem_copy(0x7E2603, bytearray([0x11])))
    valid_guard = ConditionalNode(bad_script.allocate_node_id(), _practice_guard(value=1), [valid_mc])
    mc_bad = bad_script.make_statement(EventCommand.mem_copy(0x7F0050, bytearray(range(20))))
    raw_guard = RawConditionalNode(
        node_id=bad_script.allocate_node_id(),
        condition=_practice_guard(value=1),
        target=MidInstructionTarget(mc_bad.node_id, 14),
    )
    bad_script.insert_statements(
        bad_f0, 0, [valid_guard, raw_guard, mc_bad, bad_script.make_statement(EventCommand.return_cmd())]
    )

    good_script = _build_guarded_script(
        (_practice_guard(), [EventCommand.mem_copy(0x7E2603, bytearray([0x64]))]),
    )

    backend = StubBackend(
        {0: bad_script, 1: good_script},
        locations=[(0, "Corrupt Room"), (1, "Good Room")],
    )

    with pytest.warns(UserWarning, match="Skipping location 0x000"):
        save_states = scan_backend_for_save_states(backend)

    assert set(save_states) == {(1, 1)}
    assert save_states[(1, 1)].location_name == "Good Room"


def test_is_unscannable_location():
    assert is_unscannable_location("(Bad Event Data Packet)")
    # "(Empty Data)" is a stale label in some ROM builds -- real Practice ROM
    # locations carrying that name have been observed with real content, so
    # it must NOT be treated as unscannable.
    assert not is_unscannable_location("(Empty Data)")
    assert not is_unscannable_location("Manoria Sanctuary")


def test_scan_backend_skips_unscannable_locations_and_collects_hits():
    practice_script = _build_guarded_script(
        (_practice_guard(), [EventCommand.mem_copy(0x7E2603, bytearray([0x64]))]),
    )
    plain_script = _build_guarded_script()

    class _BadPacketBackend(StubBackend):
        def get_script(self, location_id):
            # A real bad-packet location can hang forever when decoded, so the
            # scanner must skip it by name and never reach this call.
            if location_id == 2:
                raise AssertionError("get_script must not be called for unscannable locations")
            return super().get_script(location_id)

    backend = _BadPacketBackend(
        {0: practice_script, 1: plain_script},
        locations=[(0, "Practice Room"), (1, "Plain Room"), (2, "(Bad Event Data Packet)")],
    )

    save_states = scan_backend_for_save_states(backend)

    assert set(save_states) == {(0, 1)}
    assert save_states[(0, 1)].location_name == "Practice Room"
    assert len(save_states[(0, 1)].segments) == 1


@pytest.mark.rom
@pytest.mark.parametrize(
    "rom_path,expected_segments",
    [
        (_PRACTICE_US_ROM, 2301),
        (_PRACTICE_JP_ROM, 1305),
    ],
    ids=["practice_us", "practice_jp"],
)
def test_scan_practice_roms_finds_all_segments_via_ast(rom_path: Path, expected_segments: int):
    """End-to-end scan through SnesBackend + EventScript AST must match every
    segment count observed on the workspace Practice ROMs."""
    if not rom_path.exists():
        pytest.skip(f"Practice ROM not found: {rom_path}")
    backend = SnesBackend.from_path(rom_path)
    save_states = scan_backend_for_save_states(backend)
    total_segments = sum(len(s.segments) for s in save_states.values())
    assert total_segments == expected_segments
    assert (0x013, 1) in save_states
    assert len(save_states[(0x013, 1)].segments) == 9
    assert all(isinstance(seg.guard_node, ConditionalNode) for seg in save_states[(0x013, 1)].segments)
