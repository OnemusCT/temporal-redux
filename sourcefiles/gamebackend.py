from __future__ import annotations
from abc import ABC, abstractmethod
from pathlib import Path

from sourcefiles.jetsoftime import ctevent
from sourcefiles.jetsoftime.ctrom import CTRom
from sourcefiles.jetsoftime.base import basepatch
from sourcefiles.jetsoftime.eventcommand import Platform


class GameBackend(ABC):
    """Abstract interface for a game data backend (SNES ROM or PC data files)."""

    @abstractmethod
    def get_script(self, location_id: int) -> ctevent.Event:
        pass

    @abstractmethod
    def get_location_list(self) -> list[tuple[int, str]]:
        pass

    @abstractmethod
    def write_script(self, location_id: int) -> None:
        pass

    def write_scripts(self, location_ids: list[int]) -> list[int]:
        """Write several locations at once, returning any that could not be
        written.  Backends that have to pack scripts into a limited pool of
        free space (SNES) override this to place the whole batch together, 
        which fits cases a location-at-a-time loop cannot."""
        for location_id in location_ids:
            self.write_script(location_id)
        return []

    @abstractmethod
    def save_to_file(self, path: Path) -> None:
        pass

    @abstractmethod
    def is_script_modified(self, location_id: int) -> bool:
        """Whether location_id's cached script has been edited since it was
        loaded or last written (via write_script)."""

    @abstractmethod
    def discard_script_changes(self, location_id: int) -> None:
        """Reload location_id's script fresh, discarding any in-memory edits
        made since it was loaded or last written (via write_script)."""

    @property
    @abstractmethod
    def platform(self) -> Platform:
        pass

    @property
    @abstractmethod
    def is_read_only(self) -> bool:
        pass

    def modify_string(self, loc_id: int, string_idx: int, new_ascii: str) -> None:
        raise NotImplementedError


class SnesBackend(GameBackend):
    def __init__(self, ct_rom: CTRom):
        self._ct_rom = ct_rom

    @classmethod
    def from_path(cls, rom_path: Path, ignore_checksum: bool = True) -> SnesBackend:
        rom = CTRom(rom_path.read_bytes(), ignore_checksum)
        basepatch.mark_initial_free_space(rom)
        basepatch.mark_actual_script_space_used(rom)
        return cls(rom)

    def get_script(self, location_id: int) -> ctevent.Event:
        return self._ct_rom.script_manager.get_script(location_id)

    def get_location_list(self) -> list[tuple[int, str]]:
        from editorui.lookups import locations as snes_locations
        return list(snes_locations)

    def write_script(self, location_id: int) -> None:
        self._ct_rom.script_manager.write_script_to_rom(location_id)

    def write_scripts(self, location_ids: list[int]) -> list[int]:
        return self._ct_rom.script_manager.write_scripts_to_rom(location_ids)

    def is_script_modified(self, location_id: int) -> bool:
        return self._ct_rom.script_manager.is_modified(location_id)

    def discard_script_changes(self, location_id: int) -> None:
        self._ct_rom.script_manager.discard_script(location_id)

    def save_to_file(self, path: Path) -> None:
        path.write_bytes(self._ct_rom.rom_data.getvalue())

    @property
    def platform(self) -> Platform:
        return Platform.SNES

    @property
    def is_read_only(self) -> bool:
        return False

    def modify_string(self, loc_id: int, string_idx: int, new_ascii: str) -> None:
        from sourcefiles.jetsoftime.ctstrings import CTString
        event = self.get_script(loc_id)
        if not (0 <= string_idx < len(event.strings)):
            raise IndexError(f"String index {string_idx} out of range")
        ct_str = CTString.from_ascii(new_ascii)
        if not ct_str or ct_str[-1] != 0x00:
            ct_str.append(0x00)
        ct_str.compress()
        event.strings[string_idx] = ct_str
        event.modified_strings = True

    @property
    def ct_rom(self) -> CTRom:
        return self._ct_rom
