"""Shared test builders, stubs, and comparison helpers for the Temporal Redux test suite."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from PyQt6.QtWidgets import QMainWindow

from editorui.commanditem import CommandItem
from editorui.commanditemmodel import CommandModel
from eventast import CommandNode, EventScript, parse_event_script
from jetsoftime import byteops
from jetsoftime.ctevent import Event
from jetsoftime.ctstrings import CTString
from jetsoftime.eventcommand import EventCommand, Platform, get_command
from jetsoftime.eventfunction import EventFunction
from practice.scanner import PracticeSaveState, PracticeSegment
import temporalredux

# Each object header in an Event script holds 16 little-endian 2-byte function pointers.
FUNCTIONS_PER_OBJECT = 16
OBJ_PTR_TABLE_SIZE = FUNCTIONS_PER_OBJECT * 2  # 0x20 bytes per object

LOCATION_DATA_START = 0x360000
EVENT_PTR_TABLE_START = 0x3CF9F0
SNES_REGION_CODE_OFFSET = 0xFFD9
SNES_REGION_USA = 0x01
SNES_ROM_SIZE = 0x400000


def _to_bytes(source: bytearray | bytes | EventFunction | Iterable[EventCommand]) -> bytearray:
    if isinstance(source, (bytearray, bytes)):
        return bytearray(source)
    if isinstance(source, EventFunction):
        return bytearray(source.get_bytearray())
    out = bytearray()
    for cmd in source:
        out.extend(cmd.to_bytearray())
    return out


def build_event(
    obj_funcs: (
        list[dict[int, bytearray | bytes | EventFunction | Iterable[EventCommand]]]
        | bytearray
        | bytes
        | EventFunction
        | Iterable[EventCommand]
    ),
    *,
    platform: Platform = Platform.SNES,
    strings: list[CTString] | None = None,
) -> Event:
    """Build a synthetic Event from per-object function bytecode or command lists.

    `obj_funcs` may be a list of `{func_id: cmds_or_bytes}` dicts (one per object)
    or a single command sequence / bytearray / EventFunction shorthand for a
    1-object Startup-only event.

    Undefined function slots inherit the preceding defined slot's start pointer.
    """
    if not isinstance(obj_funcs, list) or (obj_funcs and not isinstance(obj_funcs[0], dict)):
        obj_funcs = [{0: obj_funcs}]

    num_objects = len(obj_funcs)
    ptr_table_size = OBJ_PTR_TABLE_SIZE * num_objects
    ptrs = bytearray(ptr_table_size)
    body = bytearray()

    for obj_id, funcs in enumerate(obj_funcs):
        last_start = ptr_table_size + len(body)
        for func_id in range(FUNCTIONS_PER_OBJECT):
            if func_id in funcs:
                last_start = ptr_table_size + len(body)
                body.extend(_to_bytes(funcs[func_id]))
            pos = OBJ_PTR_TABLE_SIZE * obj_id + 2 * func_id
            ptrs[pos:pos + 2] = byteops.to_little_endian(last_start, 2)

    event = Event()
    event.num_objects = num_objects
    event.data = ptrs + body
    event.platform = platform
    event.strings = list(strings) if strings is not None else []
    return event


def build_event_from_map(
    num_objects: int,
    functions: dict[tuple[int, int], list[EventCommand]],
    platform: Platform = Platform.SNES,
) -> Event:
    """Build an Event from a `(obj_id, func_id) -> [EventCommand]` mapping."""
    obj_funcs: list[dict[int, list[EventCommand]]] = [{} for _ in range(num_objects)]
    for (obj_id, func_id), cmds in functions.items():
        obj_funcs[obj_id][func_id] = cmds
    return build_event(obj_funcs, platform=platform)


def build_minimal_event() -> Event:
    """Single-object Event whose Startup holds a single Return (0x00) command."""
    return build_event([EventCommand.return_cmd()])


def build_script(
    obj_funcs: (
        list[dict[int, bytearray | bytes | EventFunction | Iterable[EventCommand]]]
        | bytearray
        | bytes
        | EventFunction
        | Iterable[EventCommand]
    ),
    *,
    platform: Platform = Platform.SNES,
    strings: list[CTString] | None = None,
) -> EventScript:
    """Build a synthetic EventScript AST from per-object function bytecode or commands."""
    legacy = build_event(obj_funcs, platform=platform, strings=strings)
    script = parse_event_script(legacy.get_bytearray(), platform=platform)
    if strings is not None:
        script.strings = list(strings)
    return script


def build_minimal_script(*, platform: Platform = Platform.SNES) -> EventScript:
    """Single-object EventScript whose Startup holds a single Return (0x00) command."""
    return build_script([EventCommand.return_cmd()], platform=platform)


def build_mem_copy_script(
    address: int,
    data_bytes: list[int] | bytes,
    *,
    platform: Platform = Platform.SNES,
) -> tuple[EventScript, CommandNode]:
    """One-object EventScript whose Startup holds a Mem Copy + Return.
    Returns `(script, mem_copy_node)`."""
    script = EventScript(platform=platform)
    script.append_object([
        EventCommand.mem_copy(address, bytearray(data_bytes)),
        EventCommand.return_cmd(),
    ])
    mc_node = script.get_owned_function(0, 0).body[0]
    assert isinstance(mc_node, CommandNode)
    return script, mc_node


def build_mem_copy_event(address: int, data_bytes: list[int]) -> tuple[Event, int]:
    """One-object Event whose Startup is a single Mem Copy + Return.
    Returns `(event, command_offset)` where `command_offset == OBJ_PTR_TABLE_SIZE` (0x20)."""
    startup = EventFunction()
    startup.add(EventCommand.mem_copy(address, bytearray(data_bytes)))
    startup.add(EventCommand.return_cmd())
    return build_event(startup), OBJ_PTR_TABLE_SIZE


def build_two_mem_copy_event(
    first_address: int,
    first_bytes: list[int],
    second_address: int,
    second_bytes: list[int],
) -> tuple[Event, int, int]:
    """One-object Event whose Startup holds two consecutive Mem Copies + Return.
    Returns `(event, first_offset, second_offset)`."""
    startup = EventFunction()
    startup.add(EventCommand.mem_copy(first_address, bytearray(first_bytes)))
    first_offset = OBJ_PTR_TABLE_SIZE
    second_offset = first_offset + len(startup.data)
    startup.add(EventCommand.mem_copy(second_address, bytearray(second_bytes)))
    startup.add(EventCommand.return_cmd())
    return build_event(startup), first_offset, second_offset


def make_save_state(
    event: Event,
    *command_offsets: int,
    location_id: int = 0,
    location_name: str = "Test Room",
    guard_value: int = 1,
) -> PracticeSaveState:
    mem_copies = [
        (offset, get_command(event.data, offset, event.platform))
        for offset in command_offsets
    ]
    segment = PracticeSegment(guard_offset=0, mem_copies=mem_copies, guard_value=guard_value)
    return PracticeSaveState(
        location_id=location_id,
        location_name=location_name,
        segments=[segment],
        guard_value=guard_value,
    )


class RecordingLog:
    """Drop-in ActivityLog stand-in that records every log_* invocation."""

    def __init__(self):
        self.events: list[tuple[str, tuple]] = []

    def close(self) -> None:
        pass

    def __getattr__(self, name: str):
        def _record(*args, **kwargs):
            self.events.append((name, args))
        return _record


class StubBackend:
    """Configurable in-memory GameBackend stand-in for UI, model, and practice tests."""

    def __init__(
        self,
        events: Event | EventScript | dict[int, Event | EventScript] | None = None,
        *,
        locations: list[tuple[int, str]] | None = None,
        platform: Platform | None = None,
        read_only: bool = False,
        write_error: Exception | None = None,
    ):
        if events is None:
            self._events: dict[int, Event | EventScript] = {}
        elif isinstance(events, (Event, EventScript)):
            self._events = {0: events}
        else:
            self._events = dict(events)

        self._locations = locations
        if platform is not None:
            self.platform = platform
        elif self._events:
            self.platform = next(iter(self._events.values())).platform
        else:
            self.platform = Platform.SNES

        self.is_read_only = read_only
        self.write_error = write_error
        self.modified_locations: set[int] = set()
        self.written_locations: list[int] = []
        self.write_batches: list[list[int]] = []
        self.discarded_locations: list[int] = []
        self.saved_paths: list[Path] = []
        self.modified_strings: list[tuple[int, int, str]] = []

    def get_script(self, location_id: int) -> Event:
        return self._events[location_id]

    def get_location_list(self) -> list[tuple[int, str]]:
        if self._locations is not None:
            return list(self._locations)
        return [(loc_id, f"Loc {loc_id}") for loc_id in self._events]

    def is_script_modified(self, location_id: int) -> bool:
        return location_id in self.modified_locations

    def write_script(self, location_id: int) -> None:
        if self.write_error is not None:
            raise self.write_error
        self.written_locations.append(location_id)
        self.modified_locations.discard(location_id)

    def write_scripts(self, location_ids: list[int]) -> list[int]:
        if self.write_error is not None:
            raise self.write_error
        self.write_batches.append(list(location_ids))
        self.written_locations.extend(location_ids)
        for loc_id in location_ids:
            self.modified_locations.discard(loc_id)
        return []

    def discard_script_changes(self, location_id: int) -> None:
        self.discarded_locations.append(location_id)
        self.modified_locations.discard(location_id)

    def save_to_file(self, path: Path) -> None:
        self.saved_paths.append(path)

    def modify_string(self, location_id: int, string_idx: int, new_ascii: str) -> None:
        self.modified_strings.append((location_id, string_idx, new_ascii))
        ev = self._events[location_id]
        ct = CTString.from_ascii(new_ascii)
        ct.compress()
        ev.strings[string_idx] = ct
        ev.modified_strings = True


def make_command_model(
    event_or_backend: Event | StubBackend,
    *,
    location_id: int = 0,
    log: RecordingLog | None = None,
) -> CommandModel:
    """Create a CommandModel populated via `change_location(location_id)`."""
    backend = (
        event_or_backend
        if isinstance(event_or_backend, StubBackend)
        else StubBackend({location_id: event_or_backend})
    )
    model = CommandModel(CommandItem("Root"), backend=backend, location_id=location_id)
    if log is not None:
        model.set_log(log)
    model.change_location(location_id)
    return model


def make_viewer(
    qtbot,
    events: Event | dict[int, Event],
    *,
    read_only: bool = False,
    file_path: Path = Path("test.smc"),
    initial_location: int = 0,
) -> tuple[temporalredux.EventViewer, StubBackend, RecordingLog]:
    """Construct a real EventViewer UI wired to an in-memory StubBackend."""
    win = temporalredux.EventViewer.__new__(temporalredux.EventViewer)
    QMainWindow.__init__(win)
    qtbot.addWidget(win)

    backend = StubBackend(events, read_only=read_only)
    log = RecordingLog()
    win.state = temporalredux.ViewerState(file=file_path, backend=backend)
    win._log = log
    win._active_location_id = None
    win._active_location_name = ''
    win._clipboard_data = None
    win._differ_window = None
    win._practice_state_window = None
    win.setup_ui()
    win.model.set_log(log)
    win.on_location_changed(initial_location)
    return win, backend, log


def build_rom_with_raw_packets(
    entries: list[tuple[int, int, int, bytes]],
    *,
    region_code: int = SNES_REGION_USA,
) -> bytearray:
    """Build a 4MB synthetic SNES ROM populated with location event pointers.

    Each entry is `(loc_id, script_index, file_offset, payload_bytes)`.
    If `file_offset` is negative, `payload_bytes` is written verbatim as the
    3-byte pointer entry in the event pointer table (useful for invalid pointer tests).
    """
    rom = bytearray(SNES_ROM_SIZE)
    rom[SNES_REGION_CODE_OFFSET] = region_code
    for loc_id, script_index, file_offset, payload in entries:
        event_index_start = LOCATION_DATA_START + 14 * loc_id + 8
        rom[event_index_start:event_index_start + 2] = byteops.to_little_endian(script_index, 2)
        ptr_entry_start = EVENT_PTR_TABLE_START + 3 * script_index
        if file_offset < 0:
            rom[ptr_entry_start:ptr_entry_start + 3] = payload
        else:
            rom_ptr = byteops.to_rom_ptr(file_offset)
            rom[ptr_entry_start:ptr_entry_start + 3] = byteops.to_little_endian(rom_ptr, 3)
            rom[file_offset:file_offset + len(payload)] = payload
    return rom


def flatten_command_items(items) -> list[tuple[int, int, str]]:
    """Recursively collect `(address, byte_length, display_name)` sorted by address."""
    out: list[tuple[int, int, str]] = []
    for item in items:
        if item.command is not None and item.address is not None:
            out.append((item.address, len(item.command), item.name))
        out.extend(flatten_command_items(item.children))
    return sorted(out, key=lambda t: t[0])


def compare_command_lengths(
    ref_cmds: list[tuple[int, int, str]] | list[tuple[int, int]],
    tr_cmds: list[tuple[int, int, str]],
    *,
    ref_label: str = "ref",
    ref_addr_shift: int = 0,
) -> tuple[bool, list[str]]:
    """Align commands by address and compare byte lengths between a reference decoder and TR.

    `ref_cmds` entries may be `(addr, length)` or `(addr, length, name)`.
    `ref_addr_shift` is added to each reference address before alignment.
    """
    ref_map: dict[int, tuple[int, str]] = {}
    for entry in ref_cmds:
        if len(entry) == 2:
            addr, length = entry
            ref_map[addr + ref_addr_shift] = (length, "")
        else:
            addr, length, name = entry
            ref_map[addr + ref_addr_shift] = (length, name)

    tr_map = {addr: (length, name) for addr, length, name in tr_cmds}
    all_addrs = sorted(set(ref_map) | set(tr_map))

    passed = True
    diff: list[str] = []
    for addr in all_addrs:
        ref_pair = ref_map.get(addr)
        tr_pair = tr_map.get(addr)
        if ref_pair is not None and tr_pair is not None:
            ref_len, ref_name = ref_pair
            tr_len, tr_name = tr_pair
            ok = "✓" if ref_len == tr_len else "✗"
            if ref_len != tr_len:
                passed = False
            name_col = f"  {ref_name!s:25s}  {tr_name}" if ref_name else f"  {tr_name}"
            diff.append(f"  0x{addr:04X}  {ref_label}={ref_len:3d}B  tr={tr_len:3d}B  {ok}{name_col}")
        elif ref_pair is not None:
            passed = False
            ref_len, ref_name = ref_pair
            name_col = f"  {ref_name!s:25s}  (missing in TR)" if ref_name else "  (missing in TR)"
            diff.append(f"  0x{addr:04X}  {ref_label}={ref_len:3d}B  tr=---    ✗{name_col}")
        else:
            passed = False
            tr_len, tr_name = tr_pair
            diff.append(f"  0x{addr:04X}  {ref_label}=---   tr={tr_len:3d}B  ✗  (missing in {ref_label.upper()})  {tr_name}")
    return passed, diff
