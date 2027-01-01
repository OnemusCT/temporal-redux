"""Unit tests for jetsoftime.ctevent ROM region detection helpers."""
from __future__ import annotations

import pytest

from jetsoftime.ctevent import Region, detect_region
from tests.helpers import SNES_REGION_CODE_OFFSET

_BETA_PROBE_OFFSET = 0xFF05


def _rom_with_header(destination_code: int, beta_probe: int = 0x00) -> bytearray:
    """Minimal 64KB buffer populated with the two SNES header bytes read by detect_region()."""
    rom = bytearray(0x10000)
    rom[SNES_REGION_CODE_OFFSET] = destination_code
    rom[_BETA_PROBE_OFFSET] = beta_probe
    return rom


class TestRegionDetection:
    @pytest.mark.parametrize(
        "destination_code,beta_probe,expected",
        [
            (0x00, 0x00, Region.JAPAN),
            (0x01, 0x00, Region.USA),
            (0x00, 0xC7, Region.BETA),
            # Near-miss probe byte (0xC0 in real JP Practice ROM) must stay JAPAN
            (0x00, 0xC0, Region.JAPAN),
            # Any unrecognized SNES destination code falls back to USA
            (0x09, 0x00, Region.USA),
        ],
        ids=["japan", "usa", "beta_probe", "japan_near_miss_probe", "unknown_fallback_usa"],
    )
    def test_detect_region(self, destination_code, beta_probe, expected):
        assert detect_region(_rom_with_header(destination_code, beta_probe)) == expected
