"""Tests for ctdecompress.get_compressed_length()'s addendum-chain handling,
including the corruption guard against non-increasing addendum hops."""
import pytest

from jetsoftime.byteops import to_little_endian
from jetsoftime.ctdecompress import CorruptCompressedDataError, get_compressed_length


def _build_packet(main_body_len: int, hops: list[int], terminate: bool = True) -> bytearray:
    """Build a synthetic compressed packet with the given body length and addendum hops.

    Packet layout:
      [0..2)                  : 2-byte LE main body length
      [2..2+main_body_len)    : main body bytes
      [2+main_body_len]       : addendum flag (low 6 bits nonzero => 2-byte LE total length follows;
                                0x00 => stream terminator)
    """
    rom = bytearray(0x100)
    rom[0:2] = to_little_endian(main_body_len, 2)
    cursor = 2 + main_body_len
    for next_total_len in hops:
        rom[cursor] = 0x01  # addendum follows
        rom[cursor + 1:cursor + 3] = to_little_endian(next_total_len, 2)
        cursor = next_total_len
    if terminate:
        rom[cursor] = 0x00  # terminator
    return rom


@pytest.mark.parametrize(
    "main_body_len,hops,expected_len",
    [
        # No addendum: 2 (header) + 5 (body) + 1 (terminator byte) + 1 = 9
        (5, [], 9),
        # With addendum hops: final declared total_len + 1
        (5, [12], 13),
        (5, [12, 16], 17),
    ],
    ids=["no_addendum", "single_hop", "multiple_increasing_hops"],
)
def test_valid_addendum_chains_resolve_final_length(main_body_len, hops, expected_len):
    rom = _build_packet(main_body_len, hops)
    assert get_compressed_length(rom, 0) == expected_len


@pytest.mark.parametrize(
    "hops",
    [
        [12, 12],  # equal: does not increase
        [12, 4],   # decreasing: smaller than previous hop
    ],
    ids=["non_increasing_hop", "decreasing_hop"],
)
def test_non_increasing_addendum_hop_raises_instead_of_looping(hops):
    rom = _build_packet(5, hops, terminate=False)
    with pytest.raises(CorruptCompressedDataError):
        get_compressed_length(rom, 0)
