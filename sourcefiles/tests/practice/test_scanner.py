from jetsoftime.ctevent import Event
from jetsoftime.eventcommand import EventCommand, Operation
from jetsoftime.eventfunction import EventFunction

from practice.scanner import (
    PRACTICE_FLAG_ADDRESS,
    find_practice_save_states,
    find_practice_segments,
    is_unscannable_location,
    scan_backend_for_save_states,
)
from tests.helpers import StubBackend, build_event as _build_event


def _practice_guard(jump_bytes: int = 0, value: int = 1) -> EventCommand:
    return EventCommand.if_mem_op_value(PRACTICE_FLAG_ADDRESS, Operation.EQUALS, value, 1, jump_bytes)


def _other_guard(jump_bytes: int = 0) -> EventCommand:
    # Different flag-memory address; must never be mistaken for the practice guard.
    return EventCommand.if_mem_op_value(0x7F0022, Operation.EQUALS, 1, 1, jump_bytes)


def _mem_copy_dest(command: EventCommand) -> int:
    """Decode a Mem Copy (0x4E) command's 24-bit SNES destination address
    from args[0] (16-bit offset) and args[1] (bank byte)."""
    return command.args[0] | (command.args[1] << 16)


def test_finds_single_segment_with_mem_copy():
    body = EventFunction().add(EventCommand.mem_copy(0x7E2603, bytearray([0x64, 0x00])))
    startup = EventFunction()
    startup.add_if(_practice_guard(), body)
    startup.add(EventCommand.return_cmd())

    segments = find_practice_segments(_build_event(startup))

    assert len(segments) == 1
    assert len(segments[0].mem_copies) == 1
    _, command = segments[0].mem_copies[0]
    assert command.command == EventCommand.mem_copy(0x7E0000, bytearray()).command  # 0x4E Mem Copy
    assert _mem_copy_dest(command) == 0x7E2603
    assert bytes(command.args[3]) == bytes([0x64, 0x00])  # args[3] = copied payload bytes


def test_finds_multiple_segments_in_execution_order():
    """Mirrors the real ROM: state too large for one 0xFF-byte jump gets split
    across several consecutive guarded blocks."""
    first_body = EventFunction().add(EventCommand.mem_copy(0x7E2600, bytearray([0x01])))
    second_body = EventFunction().add(EventCommand.mem_copy(0x7F0050, bytearray([0x02])))

    startup = EventFunction()
    startup.add_if(_practice_guard(), first_body)
    startup.add_if(_practice_guard(), second_body)
    startup.add(EventCommand.return_cmd())

    segments = find_practice_segments(_build_event(startup))

    assert len(segments) == 2
    addresses = [
        _mem_copy_dest(command)
        for segment in segments
        for _, command in segment.mem_copies
    ]
    assert addresses == [0x7E2600, 0x7F0050]


def test_ignores_guard_on_different_address():
    body = EventFunction().add(EventCommand.mem_copy(0x7E2603, bytearray([0x64])))
    startup = EventFunction()
    startup.add_if(_other_guard(), body)
    startup.add(EventCommand.return_cmd())

    assert find_practice_segments(_build_event(startup)) == []


def test_ignores_practice_guard_with_no_mem_copy():
    body = EventFunction().add(EventCommand.return_cmd())
    startup = EventFunction()
    startup.add_if(_practice_guard(), body)
    startup.add(EventCommand.return_cmd())

    assert find_practice_segments(_build_event(startup)) == []


def test_empty_event_has_no_segments():
    assert find_practice_segments(Event()) == []


def test_separates_save_states_by_guard_value():
    """A room reachable at two entry points carries one guarded block set
    per entry point, distinguished only by the value compared against.
    They hold different data and must never be merged into one state."""
    first_body = EventFunction().add(EventCommand.mem_copy(0x7E2603, bytearray([0xAA])))
    second_body = EventFunction().add(EventCommand.mem_copy(0x7E2603, bytearray([0xBB])))

    startup = EventFunction()
    startup.add_if(_practice_guard(), first_body)
    startup.add_if(_practice_guard(value=2), second_body)
    startup.add(EventCommand.return_cmd())

    save_states = find_practice_save_states(_build_event(startup), 0x070, "Truce Canyon")

    assert [state.guard_value for state in save_states] == [1, 2]
    assert [state.key for state in save_states] == [(0x070, 1), (0x070, 2)]
    values = [bytes(command.args[3]) for state in save_states for _, command in state.mem_copies_in_order]
    assert values == [bytes([0xAA]), bytes([0xBB])]


def test_ignores_guard_on_value_zero():
    """Value 0 is the flag's cleared/default state -- 'arrived through
    normal gameplay' -- so a block gated on it is ordinary game code, not
    practice-hack state setup, and must never be treated as editable."""
    body = EventFunction().add(EventCommand.mem_copy(0x7E2603, bytearray([0x64])))
    startup = EventFunction()
    startup.add_if(_practice_guard(value=0), body)
    startup.add(EventCommand.return_cmd())

    assert find_practice_segments(_build_event(startup)) == []


def test_finds_segments_outside_object_zero_startup():
    """A second save state can live in an unrelated object/function (seen
    at object 8 / function 4 on the real ROM), so every object's every
    function is searched -- not just Object 0's Startup."""
    plain_startup = EventFunction()
    plain_startup.add(EventCommand.return_cmd())

    other_body = EventFunction().add(EventCommand.mem_copy(0x7E2603, bytearray([0x77])))
    other_function = EventFunction()
    other_function.add_if(_practice_guard(value=2), other_body)
    other_function.add(EventCommand.return_cmd())

    # Two objects: Object 0 holds the plain startup; Object 1 holds the guarded block.
    event = _build_event([{0: plain_startup}, {0: other_function}])

    segments = find_practice_segments(event)

    assert len(segments) == 1
    assert segments[0].guard_value == 2
    _, command = segments[0].mem_copies[0]
    assert bytes(command.args[3]) == bytes([0x77])


def test_is_unscannable_location():
    assert is_unscannable_location("(Bad Event Data Packet)")
    # "(Empty Data)" is a stale label in some ROM builds -- real Practice ROM
    # locations carrying that name have been observed with real content, so
    # it must NOT be treated as unscannable.
    assert not is_unscannable_location("(Empty Data)")
    assert not is_unscannable_location("Manoria Sanctuary")


def test_scan_backend_skips_unscannable_locations_and_collects_hits():
    body = EventFunction().add(EventCommand.mem_copy(0x7E2603, bytearray([0x64])))
    startup = EventFunction()
    startup.add_if(_practice_guard(), body)
    startup.add(EventCommand.return_cmd())
    practice_event = _build_event(startup)

    plain_startup = EventFunction()
    plain_startup.add(EventCommand.return_cmd())
    plain_event = _build_event(plain_startup)

    class _BadPacketBackend(StubBackend):
        def get_script(self, location_id):
            # A real bad-packet location can hang forever when decoded, so the
            # scanner must skip it by name and never reach this call.
            if location_id == 2:
                raise AssertionError("get_script must not be called for unscannable locations")
            return super().get_script(location_id)

    backend = _BadPacketBackend(
        {0: practice_event, 1: plain_event},
        locations=[(0, "Practice Room"), (1, "Plain Room"), (2, "(Bad Event Data Packet)")],
    )

    save_states = scan_backend_for_save_states(backend)

    assert set(save_states) == {(0, 1)}
    assert save_states[(0, 1)].location_name == "Practice Room"
    assert len(save_states[(0, 1)].segments) == 1
