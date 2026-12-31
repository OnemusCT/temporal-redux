"""Tests for FreeSpace.get_free_addr()'s hint handling.

A hint into a free block must only short-circuit the search when that
block genuinely has room for the requested size, respecting the same
bank-boundary rule the fallback search applies. Previously the hint fast
path returned the hint whenever its block had *any* free space at all
(markers[ind+1] - hint > 0), regardless of whether it actually fit `size`
-- a caller trusting that address (as ScriptManager.write_script_to_rom()
now does, to reuse a location's own just-freed slot) would then write past
the end of an undersized block, corrupting whatever real data follows it.
"""
import pytest

from jetsoftime.freespace import FreeSpace, FreeSpaceError, FSWriteType


def test_hint_into_a_large_enough_free_block_is_returned_directly():
    space = FreeSpace(0x10000, is_free=False)
    space.mark_block((0x100, 0x200), FSWriteType.MARK_FREE)

    assert space.get_free_addr(0x50, hint=0x100) == 0x100


def test_hint_into_a_too_small_free_block_falls_through_to_a_real_search():
    space = FreeSpace(0x10000, is_free=False)
    space.mark_block((0x100, 0x110), FSWriteType.MARK_FREE)  # only 0x10 bytes here
    space.mark_block((0x300, 0x400), FSWriteType.MARK_FREE)  # big enough, elsewhere

    assert space.get_free_addr(0x50, hint=0x100) == 0x300


def test_hint_into_a_too_small_free_block_raises_when_nothing_else_fits():
    space = FreeSpace(0x10000, is_free=False)
    space.mark_block((0x100, 0x110), FSWriteType.MARK_FREE)  # only 0x10 bytes, nowhere else

    with pytest.raises(FreeSpaceError):
        space.get_free_addr(0x50, hint=0x100)


def test_hint_that_would_straddle_a_bank_boundary_snaps_to_the_next_bank():
    """A hinted block with enough *raw* bytes but that crosses a bank
    boundary must not be handed back as the hint address itself -- it goes
    through the same bank-respecting logic the full search uses, exactly
    as if there were no hint at all."""
    space = FreeSpace(0x20000, is_free=False)
    # 0x30 bytes free starting just before the 0x10000 bank boundary, but
    # only 0x10 of them are before it.
    space.mark_block((0xFFF0, 0x10020), FSWriteType.MARK_FREE)

    assert space.get_free_addr(0x20, hint=0xFFF0) == 0x10000


def test_no_hint_behaves_as_before():
    space = FreeSpace(0x10000, is_free=False)
    space.mark_block((0x100, 0x200), FSWriteType.MARK_FREE)

    assert space.get_free_addr(0x50) == 0x100
