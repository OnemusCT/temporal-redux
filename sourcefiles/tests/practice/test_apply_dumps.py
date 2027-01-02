from pathlib import Path

from eventast import ConditionalNode, EventScript
from jetsoftime.eventcommand import EventCommand, Operation

from practice.apply_dumps import (
    apply_all,
    group_dumps_by_location,
    guard_value_for_variant,
    pair_dumps_to_save_states,
)
from practice.dumpimport import LocationDump, MemoryDumpChunk
from practice.scanner import PRACTICE_FLAG_ADDRESS, find_practice_save_states
from tests.helpers import StubBackend

_STAT_ADDRESS = 0x7E2603


def _dump(location_id: int, variant: str | None, chunks=None) -> LocationDump:
    return LocationDump(
        location_id=location_id, variant=variant, header=f"{location_id:03x} Test",
        source_path=Path(f"{location_id:03x}{'-' + variant if variant else ''}.txt"),
        chunks=chunks or [],
    )


def _guard(value: int) -> EventCommand:
    return EventCommand.if_mem_op_value(PRACTICE_FLAG_ADDRESS, Operation.EQUALS, value, 1, 0)


def _build_event(blocks: list[tuple[int, list[int]]]) -> EventScript:
    """A one-object EventScript whose Startup holds one practice-flag-guarded
    Mem Copy per (guard_value, bytes) entry."""
    script = EventScript()
    script.append_object([])
    f0 = script.get_owned_function(0, 0)
    stmts = [
        ConditionalNode(
            script.allocate_node_id(),
            _guard(guard_value),
            [script.make_statement(EventCommand.mem_copy(_STAT_ADDRESS, bytearray(data_bytes)))],
        )
        for guard_value, data_bytes in blocks
    ]
    stmts.append(script.make_statement(EventCommand.return_cmd()))
    script.insert_statements(f0, 0, stmts)
    return script


def test_group_dumps_by_location_puts_the_base_file_first():
    grouped = group_dumps_by_location([_dump(0x070, "MIDROOM"), _dump(0x070, None)])

    assert [d.variant for d in grouped[0x070]] == [None, "MIDROOM"]


def test_guard_value_for_variant_maps_base_and_midroom():
    assert guard_value_for_variant(None) == 1
    assert guard_value_for_variant("MIDROOM") == 2


def test_guard_value_for_unknown_variant_is_none():
    """An unrecognised suffix has no designated slot -- better to report it
    than to guess an entry point for it."""
    assert guard_value_for_variant("SOMETHING_ELSE") is None


def test_single_dump_and_single_save_state_are_paired():
    event = _build_event([(1, [0x11, 0x22])])
    save_states = find_practice_save_states(event, 0x001, "Test")
    dumps = [_dump(0x001, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x11, 0x22]))])]

    assignments, leftover_dumps, leftover_states = pair_dumps_to_save_states(dumps, save_states)

    assert len(assignments) == 1
    assert leftover_dumps == [] and leftover_states == []


def test_base_goes_to_slot_one_and_midroom_to_slot_two():
    event = _build_event([(1, [0x01, 0x01]), (2, [0x02, 0x02])])
    save_states = find_practice_save_states(event, 0x070, "Truce Canyon")
    base_dump = _dump(0x070, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x11, 0x11]))])
    midroom_dump = _dump(0x070, "MIDROOM", [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x22, 0x22]))])

    assignments, _, _ = pair_dumps_to_save_states([base_dump, midroom_dump], save_states)

    by_slot = {a.save_state.guard_value: a.dump.variant for a in assignments}
    assert by_slot == {1: None, 2: "MIDROOM"}


def test_pairing_ignores_which_slot_currently_holds_matching_bytes():
    """A slot's existing contents say nothing about which dump belongs
    there -- every covered byte is overwritten anyway, and a slot can still
    hold a leftover from an earlier build of the ROM. Here slot 1 already
    holds exactly the MIDROOM dump's bytes and slot 2 the base dump's, and
    the assignment must still follow the filename convention rather than
    being pulled around by that."""
    event = _build_event([(1, [0x22, 0x22]), (2, [0x11, 0x11])])
    save_states = find_practice_save_states(event, 0x070, "Truce Canyon")
    base_dump = _dump(0x070, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x11, 0x11]))])
    midroom_dump = _dump(0x070, "MIDROOM", [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x22, 0x22]))])

    assignments, _, _ = pair_dumps_to_save_states([base_dump, midroom_dump], save_states)

    by_slot = {a.save_state.guard_value: a.dump.variant for a in assignments}
    assert by_slot == {1: None, 2: "MIDROOM"}


def test_dump_order_does_not_affect_pairing():
    event = _build_event([(1, [0x01]), (2, [0x02])])
    save_states = find_practice_save_states(event, 0x070, "Truce Canyon")
    base_dump = _dump(0x070, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x11]))])
    midroom_dump = _dump(0x070, "MIDROOM", [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x22]))])

    assignments, _, _ = pair_dumps_to_save_states([midroom_dump, base_dump], save_states)

    by_slot = {a.save_state.guard_value: a.dump.variant for a in assignments}
    assert by_slot == {1: None, 2: "MIDROOM"}


def test_midroom_dump_with_no_second_slot_is_reported_not_forced_into_slot_one():
    """A room with only a normal entrance must not have a mid-room dump
    written into it just because that slot is the only one available."""
    event = _build_event([(1, [0x01])])
    save_states = find_practice_save_states(event, 0x001, "Test")
    midroom_dump = _dump(0x001, "MIDROOM", [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x22]))])

    assignments, leftover_dumps, leftover_states = pair_dumps_to_save_states([midroom_dump], save_states)

    assert assignments == []
    assert [d.variant for d in leftover_dumps] == ["MIDROOM"]
    assert [s.guard_value for s in leftover_states] == [1]


def test_extra_save_state_without_a_dump_is_reported_not_paired():
    event = _build_event([(1, [0x01]), (2, [0x02])])
    save_states = find_practice_save_states(event, 0x001, "Test")
    dumps = [_dump(0x001, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x01]))])]

    assignments, leftover_dumps, leftover_states = pair_dumps_to_save_states(dumps, save_states)

    assert len(assignments) == 1
    assert leftover_dumps == []
    assert [s.guard_value for s in leftover_states] == [2]


def test_extra_dump_without_a_save_state_is_reported_not_paired():
    event = _build_event([(1, [0x01])])
    save_states = find_practice_save_states(event, 0x001, "Test")
    dumps = [
        _dump(0x001, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x01]))]),
        _dump(0x001, "MIDROOM", [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x02]))]),
    ]

    assignments, leftover_dumps, leftover_states = pair_dumps_to_save_states(dumps, save_states)

    assert len(assignments) == 1
    assert [d.variant for d in leftover_dumps] == ["MIDROOM"]
    assert leftover_states == []


class _StubBackend(StubBackend):
    def __init__(self, locations, events):
        super().__init__(events, locations=locations)


def test_apply_all_writes_a_multi_slot_location_only_once():
    """Both slots live in one Event, so the location is recompiled once
    after every slot has been applied -- not once per slot."""
    event = _build_event([(1, [0xAA, 0xAA]), (2, [0xBB, 0xBB])])
    backend = _StubBackend(locations=[(0x070, "Truce Canyon")], events={0x070: event})
    dumps = [
        _dump(0x070, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0xBB, 0xCC]))]),
        _dump(0x070, "MIDROOM", [MemoryDumpChunk(_STAT_ADDRESS, bytes([0xAA, 0xDD]))]),
    ]

    batch = apply_all(backend, dumps)

    assert backend.written_locations == [0x070]
    assert len(batch.results) == 2
    assert all(result.changed for result in batch.results)
    assert {r.guard_value for r in batch.results} == {1, 2}


def test_apply_all_reports_dumps_and_save_states_that_could_not_be_paired():
    event = _build_event([(1, [0x01])])
    backend = _StubBackend(
        locations=[(0x001, "Has State"), (0x002, "No State")],
        events={0x001: event, 0x002: _build_event([])},
    )
    dumps = [
        _dump(0x001, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x99]))]),
        _dump(0x003, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x01]))]),  # no such location
    ]

    batch = apply_all(backend, dumps)

    assert [d.location_id for d in batch.unmatched_dumps] == [0x003]
    assert len(batch.results) == 1


def test_apply_all_writes_every_changed_location_in_one_batch():
    """The rom's free space is too scarce to place scripts one at a time
    (see ScriptManager.write_scripts_to_rom), so apply_all must hand the
    whole run over at once rather than writing location by location."""
    backend = _StubBackend(
        locations=[(0x001, "One"), (0x002, "Two")],
        events={0x001: _build_event([(1, [0x01])]), 0x002: _build_event([(1, [0x02])])},
    )
    dumps = [
        _dump(0x001, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x99]))]),
        _dump(0x002, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x99]))]),
    ]

    apply_all(backend, dumps)

    assert backend.write_batches == [[0x001, 0x002]]


def test_apply_all_records_locations_the_batch_could_not_place():
    """Locations the backend reports back as unplaced are surfaced as write
    failures rather than being silently dropped from the report."""
    class _PartialBackend(_StubBackend):
        def write_scripts(self, location_ids):
            super().write_scripts(location_ids)
            return [0x001]

    backend = _PartialBackend(
        locations=[(0x001, "Cramped"), (0x002, "Fine")],
        events={0x001: _build_event([(1, [0x01])]), 0x002: _build_event([(1, [0x02])])},
    )
    dumps = [
        _dump(0x001, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x99]))]),
        _dump(0x002, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x99]))]),
    ]

    batch = apply_all(backend, dumps)

    assert [location_id for location_id, _ in batch.write_failures] == [0x001]


def test_apply_all_records_every_location_when_the_batch_write_raises():
    """A backend that raises instead of reporting unplaced ids must still
    produce failures, not an apparently-clean run."""
    from jetsoftime.freespace import FreeSpaceError

    class _RaisingBackend(_StubBackend):
        def write_scripts(self, location_ids):
            raise FreeSpaceError('Not Enough Free Space.  Size: 000B88, hint: 000000')

    backend = _RaisingBackend(
        locations=[(0x001, "One")],
        events={0x001: _build_event([(1, [0x01])])},
    )
    dumps = [_dump(0x001, None, [MemoryDumpChunk(_STAT_ADDRESS, bytes([0x99]))])]

    batch = apply_all(backend, dumps)

    assert [location_id for location_id, _ in batch.write_failures] == [0x001]
