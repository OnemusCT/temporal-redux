"""SNES ROM event pointer helpers, region detection, and ScriptManager."""
from __future__ import annotations

import enum

from eventast import (
    BytesLike,
    CommandNode,
    EventScript,
    MAX_SNES_EVENT_SIZE,
    script_digest as ast_script_digest,
)
from .byteops import get_value_from_bytes, to_file_ptr, to_little_endian, to_rom_ptr
from .ctdecompress import compress, get_compressed_length, get_compressed_packet
from .ctenums import LocID
from .freespace import FreeSpaceError, FSRom, FSWriteType


class FunctionID(enum.IntEnum):
    '''Convenience enum for TF-style object function naming.'''
    STARTUP = 0
    ACTIVATE = 1
    TOUCH = 2
    ARBITRARY_0 = 3
    ARBITRARY_1 = 4
    ARBITRARY_2 = 5
    ARBITRARY_3 = 6
    ARBITRARY_4 = 7
    ARBITRARY_5 = 8
    ARBITRARY_6 = 9
    ARBITRARY_7 = 0xA
    ARBITRARY_8 = 0xB
    ARBITRARY_9 = 0xC
    ARBITRARY_A = 0xD
    ARBITRARY_B = 0xE
    ARBITRARY_C = 0xF


class Region(enum.IntEnum):
    """SNES destination-code-based ROM region. Values match the byte at
    header offset 0xFFD9 (and Temporal Flux's own nRomType), not chosen
    arbitrarily: JAPAN=0 and USA=1 are the real SNES destination codes;
    BETA=2 is TF's own promotion of a Japan-coded ROM that also carries a
    second marker byte (see detect_region()) identifying the CT beta build
    rather than a retail JP ROM.

    The location/event pointer tables (see EVENT_PTR_ST_BY_REGION) sit at a
    different ROM offset in each of these three, because the US localization
    reorganized the JP ROM's data rather than patching it in place.
    """
    JAPAN = 0
    USA = 1
    BETA = 2


# Location event-pointer-table start, by region.
EVENT_PTR_ST_BY_REGION: dict[Region, int] = {
    Region.JAPAN: 0x36A000,
    Region.USA: 0x3CF9F0,
    Region.BETA: 0x372000,
}

# What the event-pointer-table address defaults to wherever one isn't passed
# explicitly, preserving this module's pre-existing US-only behavior. Derived
# from the table above rather than restated, so correcting the US entry can't
# leave the defaults disagreeing with it.
DEFAULT_EVENT_PTR_ST = EVENT_PTR_ST_BY_REGION[Region.USA]

# SNES header offsets used to detect region on a headerless rom.
_DESTINATION_CODE_OFFSET = 0xFFD9
_BETA_PROBE_OFFSET = 0xFF05
_BETA_PROBE_VALUE = 0xC7

# Chrono Trigger's SNES decompressed event RAM buffer is 0x1700 (5888) bytes.
_MAX_SNES_EVENT_SIZE = MAX_SNES_EVENT_SIZE


def detect_region(rom: BytesLike) -> Region:
    """The Region a rom's own SNES header identifies as. Any
    destination code other than Japan's is treated as USA."""
    destination_code = rom[_DESTINATION_CODE_OFFSET]
    if destination_code == Region.JAPAN and rom[_BETA_PROBE_OFFSET] == _BETA_PROBE_VALUE:
        return Region.BETA
    if destination_code == Region.JAPAN:
        return Region.JAPAN
    return Region.USA


def get_compressed_script(rom: BytesLike, event_id: int) -> bytearray:
    '''
    Gets the compressed event packet for the given event_id.

    Note: event_id is not the same as location id.
    '''
    event_ptr_st = 0x3CF9F0

    # Each event pointer is an absolute, 3 byte pointer
    start = event_ptr_st + 3 * event_id
    event_ptr = get_value_from_bytes(rom[start:start + 3])
    event_ptr = to_file_ptr(event_ptr)

    return get_compressed_packet(rom, event_ptr)


def get_loc_event_ptr(
    rom: BytesLike,
    loc_id: int,
    event_ptr_st: int = DEFAULT_EVENT_PTR_ST,
) -> int:
    '''Get the address of a location's event packet.

    `event_ptr_st` is the region-specific event-pointer-table address (see
    EVENT_PTR_ST_BY_REGION). It defaults to the US value so existing
    US-only callers are unaffected.'''
    # Location data begins at 0x360000.
    # Each record is 14 bytes. Bytes 8 and 9 (0-indexed) hold an index into
    # the pointer table for event scripts.
    loc_data_st = 0x360000
    event_ind_st = loc_data_st + 14 * loc_id + 8
    loc_script_ind = get_value_from_bytes(rom[event_ind_st:event_ind_st + 2])

    # Each event pointer is an absolute, 3 byte pointer
    start = event_ptr_st + 3 * loc_script_ind
    event_ptr = get_value_from_bytes(rom[start:start + 3])
    return to_file_ptr(event_ptr)


def get_location_script(rom: BytesLike, loc_id: int) -> bytearray:
    loc_data_st = 0x360000
    event_ind_st = loc_data_st + 14 * loc_id + 8
    loc_script_ind = get_value_from_bytes(rom[event_ind_st:event_ind_st + 2])
    return get_compressed_script(rom, loc_script_ind)


def get_compressed_event_length(
    rom: BytesLike,
    loc_id: int,
    event_ptr_st: int = DEFAULT_EVENT_PTR_ST,
) -> int:
    """Find the compressed length of a location's event script in `rom`."""
    ptr = get_loc_event_ptr(rom, loc_id, event_ptr_st)
    return get_compressed_length(rom, ptr)


class ScriptManager:
    """Reads `EventScript`s from an FSRom, caches edits, and writes them back
    respecting the FSRom's free space."""

    def __init__(
        self,
        fsrom: FSRom,
        location_list: list[LocID],
        loc_data_ptr: int = 0x360000,
        event_data_ptr: int = DEFAULT_EVENT_PTR_ST,
    ):
        self.fsrom = fsrom

        self.script_dict: dict[LocID, EventScript] = {}
        self.orig_len_dict: dict[LocID, int] = {}
        # Fingerprint of to_packet_bytes() at load time (or as of the last
        # write_script_to_rom()), used to detect unsaved edits
        self.orig_digest_dict: dict[LocID, bytes] = {}

        self.loc_data_ptr = loc_data_ptr
        self.event_data_ptr = event_data_ptr

        for loc_id in location_list:
            self._load_location(loc_id)

    def _load_location(self, loc_id: LocID) -> EventScript:
        """Read loc_id's script fresh from the rom and (re)populate every
        per-location cache from it. The single place all three are written
        together, so they cannot drift apart."""
        script = EventScript.from_rom_location(
            self.fsrom.getbuffer(), loc_id, self.event_data_ptr
        )
        self.script_dict[loc_id] = script
        self.orig_len_dict[loc_id] = get_compressed_event_length(
            self.fsrom.getbuffer(), loc_id, self.event_data_ptr
        )
        self.orig_digest_dict[loc_id] = ast_script_digest(script)
        return script

    def get_script(self, loc_id: LocID) -> EventScript:
        if loc_id not in self.script_dict:
            return self._load_location(loc_id)
        return self.script_dict[loc_id]

    def set_script(self, script: EventScript, loc_id: LocID) -> None:
        if loc_id not in self.script_dict:
            # Caches the rom's own version first, so the incoming script
            # correctly reads as a modification of it.
            self._load_location(loc_id)
        self.script_dict[loc_id] = script

    def is_modified(self, loc_id: LocID) -> bool:
        """Whether loc_id's cached script has been edited since it was
        loaded or last written to the rom."""
        if loc_id not in self.script_dict:
            return False
        return ast_script_digest(self.script_dict[loc_id]) != self.orig_digest_dict.get(loc_id)

    def discard_script(self, loc_id: LocID) -> None:
        """Reload loc_id's script fresh from the rom, discarding any
        in-memory edits made since it was loaded or last written."""
        self._load_location(loc_id)

    def free_script(self, loc_id: LocID) -> int:
        """Mark loc_id's currently-compiled script free. Returns the address
        it occupied, so write_script_to_rom() can try to reuse that exact
        spot for the replacement rather than fragmenting space elsewhere."""
        script_ptr = get_loc_event_ptr(self.fsrom.getbuffer(), loc_id, self.event_data_ptr)
        script_compr_len = self.orig_len_dict[loc_id]

        # Note: freeing old string tables requires cross-location reference tracking.
        self.fsrom.space_manager.mark_block(
            (script_ptr, script_ptr + script_compr_len),
            FSWriteType.MARK_FREE,
        )
        return script_ptr

    @staticmethod
    def _needs_inserted_string_index(script: EventScript) -> bool:
        """Return True if `set_string_index` will prepend a new 4-byte 0xB8 command."""
        if not script.strings or not script.objects:
            return False
        return not any(
            isinstance(stmt, CommandNode) and stmt.command.command == 0xB8
            for stmt in script.iter_statements()
        )

    def _prepare_snes_packet(self, loc_id: LocID, script: EventScript) -> bytearray:
        """Validate packet size, write modified strings if needed, and return packet bytes."""
        raw_bytes = script.to_packet_bytes()
        extra_b8 = (
            4 if (script.modified_strings and self._needs_inserted_string_index(script)) else 0
        )
        if len(raw_bytes) + extra_b8 > _MAX_SNES_EVENT_SIZE:
            raise ValueError(
                f"Location 0x{loc_id:03X} event packet size "
                f"(0x{len(raw_bytes) + extra_b8:X} bytes) exceeds maximum SNES buffer "
                f"size of 0x{_MAX_SNES_EVENT_SIZE:X} bytes."
            )

        if script.modified_strings:
            self._allocate_and_write_strings(script)
            raw_bytes = script.to_packet_bytes()
            if len(raw_bytes) > _MAX_SNES_EVENT_SIZE:
                raise ValueError(
                    f"Location 0x{loc_id:03X} event packet size "
                    f"(0x{len(raw_bytes):X} bytes) exceeds maximum SNES buffer "
                    f"size of 0x{_MAX_SNES_EVENT_SIZE:X} bytes."
                )
        return raw_bytes

    def _allocate_and_write_strings(self, script: EventScript) -> None:
        """Find space for `script`'s edited strings, write them out, and
        point the script at them."""
        spaceman = self.fsrom.space_manager

        strings_len = sum(len(x) for x in script.strings)
        ptrs_len = 2 * len(script.strings)
        total_len = strings_len + ptrs_len

        # Note: fsrom doesn't let the block cross bank boundaries
        string_index = spaceman.get_free_addr(total_len)

        str_pos = string_index % 0x10000 + ptrs_len
        self.fsrom.seek(string_index)

        for i in range(len(script.strings)):
            self.fsrom.write(to_little_endian(str_pos, 2), FSWriteType.MARK_USED)
            str_pos += len(script.strings[i])

        for x in script.strings:
            self.fsrom.write(x, FSWriteType.MARK_USED)

        script.set_string_index(to_rom_ptr(string_index))

    def _store_compiled_script(
        self,
        loc_id: LocID,
        compr_event: bytearray,
        script_ptr: int,
    ) -> None:
        """Write an already-compressed script at `script_ptr` and repoint
        `loc_id` at it, refreshing the bookkeeping that later edits are
        detected against."""
        self.fsrom.seek(script_ptr)
        self.fsrom.write(compr_event, FSWriteType.MARK_USED)

        event_ind_st = self.loc_data_ptr + 14 * loc_id + 8
        loc_script_ind = get_value_from_bytes(
            self.fsrom.getbuffer()[event_ind_st:event_ind_st + 2]
        )

        loc_ptr = self.event_data_ptr + 3 * loc_script_ind
        self.fsrom.seek(loc_ptr)
        self.fsrom.write(to_little_endian(to_rom_ptr(script_ptr), 3))

        script = self.get_script(loc_id)
        script.modified_strings = False
        self.orig_len_dict[loc_id] = len(compr_event)
        self.orig_digest_dict[loc_id] = ast_script_digest(script)

    def write_script_to_rom(self, loc_id: LocID, free_old: bool = True) -> None:
        spaceman = self.fsrom.space_manager

        script = self.get_script(loc_id)
        raw_bytes = self._prepare_snes_packet(loc_id, script)
        compr_event = compress(raw_bytes)

        freed_script_ptr = self.free_script(loc_id) if free_old else None

        hint = freed_script_ptr if freed_script_ptr is not None else 0
        try:
            script_ptr = spaceman.get_free_addr(len(compr_event), hint)
        except FreeSpaceError:
            if freed_script_ptr is None:
                raise
            script_ptr = spaceman.get_free_addr(len(compr_event))

        self._store_compiled_script(loc_id, compr_event, script_ptr)

    def write_scripts_to_rom(self, loc_ids: list[LocID]) -> list[LocID]:
        """Rewrite several locations as one batch, packing them into free
        space together rather than one at a time. Returns the locations
        that could not be placed (empty on success) instead of raising."""
        spaceman = self.fsrom.space_manager

        unplaced: list[LocID] = []
        payloads: dict[LocID, bytearray] = {}
        placeable_ids: list[LocID] = []
        for loc_id in loc_ids:
            script = self.get_script(loc_id)
            try:
                raw_bytes = self._prepare_snes_packet(loc_id, script)
            except ValueError:
                unplaced.append(loc_id)
                continue
            payloads[loc_id] = compress(raw_bytes)
            placeable_ids.append(loc_id)

        relocating: list[tuple[LocID, int]] = []
        for loc_id in placeable_ids:
            original_length = self.orig_len_dict[loc_id]
            original_ptr = self.free_script(loc_id)
            if len(payloads[loc_id]) <= original_length:
                self._store_compiled_script(loc_id, payloads[loc_id], original_ptr)
            else:
                relocating.append((loc_id, original_ptr))

        for loc_id, original_ptr in sorted(
            relocating, key=lambda pair: -len(payloads[pair[0]])
        ):
            compr_event = payloads[loc_id]
            try:
                script_ptr = spaceman.get_free_addr(len(compr_event), original_ptr)
            except FreeSpaceError:
                try:
                    script_ptr = spaceman.get_free_addr(len(compr_event))
                except FreeSpaceError:
                    unplaced.append(loc_id)
                    continue
            self._store_compiled_script(loc_id, compr_event, script_ptr)

        return unplaced
