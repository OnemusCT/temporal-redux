"""Tests for GameBackend implementations (PcBackend and SnesBackend):
unified unsaved-edit tracking contract and SNES string modification."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from gamebackend import SnesBackend
from jetsoftime import ctevent
from jetsoftime.ctrom import CTRom
from jetsoftime.ctstrings import CTString
from jetsoftime.eventcommand import EventCommand
from jetsoftime.eventfunction import EventFunction
from pcbackend import PcBackend
from tests.helpers import build_event, build_rom_with_raw_packets

_SCRIPT_INDEX = 7
_VPATH = f"Game/field/atel/Atel_{_SCRIPT_INDEX:04d}.dat"


class _FakeGameData:
    def __init__(self, files: dict[str, bytes]):
        self._files = dict(files)
        self.is_archive = False

    def exists(self, vpath: str) -> bool:
        return vpath in self._files

    def read(self, vpath: str) -> bytes:
        return self._files[vpath]

    def write(self, vpath: str, data: bytes) -> None:
        self._files[vpath] = data


def _make_pc_backend(data_byte: int = 0x64) -> PcBackend:
    """In-memory PcBackend holding a minimal 2-byte event blob (num_objects=1 + 1 byte)."""
    backend = PcBackend.__new__(PcBackend)
    backend._gd = _FakeGameData({_VPATH: bytes([0x01, data_byte])})
    backend._script_cache = {}
    backend._orig_digest_cache = {}
    backend._scene_to_script = {0: _SCRIPT_INDEX}
    backend._location_list = [(0, "Test Scene")]
    backend._msg_prefix = None
    return backend


def _make_snes_backend() -> SnesBackend:
    """In-memory SnesBackend holding a single compressed location script at 0x001000."""
    startup = EventFunction()
    startup.add(EventCommand.mem_copy(0x7E2603, bytearray([0x64, 0x00])))
    startup.add(EventCommand.return_cmd())
    compressed = bytes(ctevent.compress(build_event(startup).get_bytearray()))
    rom_bytes = build_rom_with_raw_packets([(0, 5, 0x001000, compressed)])
    rom = CTRom(rom_bytes, ignore_checksum=True)
    return SnesBackend(rom)


@pytest.fixture(params=["pc", "snes"])
def backend(request):
    if request.param == "pc":
        return _make_pc_backend()
    return _make_snes_backend()


class TestUnsavedEditContract:
    """Shared contract for PcBackend and SnesBackend unsaved-edit tracking."""

    def test_is_script_modified_is_false_when_never_loaded(self, backend):
        assert backend.is_script_modified(0) is False

    def test_freshly_loaded_script_is_not_modified(self, backend):
        backend.get_script(0)
        assert backend.is_script_modified(0) is False

    def test_editing_cached_event_marks_it_modified(self, backend):
        event = backend.get_script(0)
        event.data[-1] ^= 0xFF  # mutate in-memory event bytes
        assert backend.is_script_modified(0) is True

    def test_write_script_clears_modified_flag(self, backend):
        event = backend.get_script(0)
        event.data[-1] ^= 0xFF
        assert backend.is_script_modified(0) is True

        backend.write_script(0)
        assert backend.is_script_modified(0) is False

    def test_discard_script_changes_reverts_to_persisted_bytes(self, backend):
        event = backend.get_script(0)
        original_bytes = bytes(event.get_bytearray())
        event.data[-1] ^= 0xFF
        assert backend.is_script_modified(0) is True

        backend.discard_script_changes(0)
        assert backend.is_script_modified(0) is False
        assert bytes(backend.get_script(0).get_bytearray()) == original_bytes

    def test_discard_script_changes_on_unloaded_location_is_a_no_op(self, backend):
        backend.discard_script_changes(0)  # must not raise
        assert backend.is_script_modified(0) is False


def test_pc_write_script_persists_bytes_to_gamedata():
    backend = _make_pc_backend()
    event = backend.get_script(0)
    event.data[-1] = 0xFF

    backend.write_script(0)
    assert backend._gd.read(_VPATH) == bytes(event.get_bytearray())


def test_snes_modify_string_compresses_and_null_terminates():
    """SnesBackend.modify_string must compress the CTString and guarantee a
    0x00 null terminator even if the caller omitted {null}."""
    ev = build_event([EventCommand.return_cmd()], strings=[CTString(b"\x00")])
    fake_rom = SimpleNamespace(script_manager=SimpleNamespace(get_script=lambda _id: ev))
    backend = SnesBackend(fake_rom)

    backend.modify_string(0, 0, "The hero enters")
    result = ev.strings[0]
    assert result[-1] == 0x00
    expected = CTString.from_ascii("The hero enters{null}")
    expected.compress()
    assert result == expected
