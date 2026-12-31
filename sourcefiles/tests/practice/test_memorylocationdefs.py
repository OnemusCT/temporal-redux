"""Internal-consistency checks on the hand-maintained definition table.

memorylocationdefs.py is edited by hand, so these guard the invariants that
used to be enforced by construction, back when the six non-Crono stat blocks
were generated from Crono's at import time.
"""
from practice.grouping import CHARACTER_BASE_ADDRESSES, CHARACTER_STAT_BLOCK_LENGTH
from practice.memorylocationdefs import MEMORY_FIELD_DEFS

_CRONO_NAME, _CRONO_BASE_ADDRESS = CHARACTER_BASE_ADDRESSES[0]


def _stat_block(base_address: int):
    return [
        d for d in MEMORY_FIELD_DEFS
        if base_address <= d.address < base_address + CHARACTER_STAT_BLOCK_LENGTH
    ]


def test_rows_are_in_ascending_address_order():
    addresses = [d.address for d in MEMORY_FIELD_DEFS]
    assert addresses == sorted(addresses)


def test_character_stat_blocks_are_parallel():
    """Every character's block must keep Crono's exact layout: same offsets,
    lengths and bitmasks, and the same labels bar the leading name. The
    editor's per-character groups (see grouping.py) assume this, and a
    mistyped address here would silently mislabel another character's byte."""
    crono_block = _stat_block(_CRONO_BASE_ADDRESS)
    assert crono_block, "Crono's stat block is missing"

    crono_shape = [
        (d.address - _CRONO_BASE_ADDRESS, d.length, d.bitmask, d.disabled)
        for d in crono_block
    ]
    crono_labels = [d.description for d in crono_block]
    assert all(label.startswith(_CRONO_NAME) for label in crono_labels)

    for character_name, base_address in CHARACTER_BASE_ADDRESSES[1:]:
        block = _stat_block(base_address)
        shape = [(d.address - base_address, d.length, d.bitmask, d.disabled) for d in block]
        assert shape == crono_shape, f"{character_name}'s block does not match Crono's layout"

        expected_labels = [
            label.replace(_CRONO_NAME, character_name, 1) for label in crono_labels
        ]
        assert [d.description for d in block] == expected_labels


def test_stat_block_rows_do_not_collide_with_anything_else():
    """build_address_index() keeps same-address rows in list order and the
    first whole-value row wins, so a duplicate -- an opaque "<Name>'s Data"
    blob row, say -- would silently shadow a real stat field."""
    stat_block_addresses = set()
    for _name, base_address in CHARACTER_BASE_ADDRESSES:
        stat_block_addresses.update(d.address for d in _stat_block(base_address))

    whole_value_addresses = [
        d.address for d in MEMORY_FIELD_DEFS
        if d.is_whole_value and d.address in stat_block_addresses
    ]
    assert len(whole_value_addresses) == len(set(whole_value_addresses)), \
        "two whole-value rows share a stat-block address"


def test_enabled_bitmask_rows_have_a_contiguous_mask():
    """BitFieldOption.extract/shifted_into_place shift by get_minimal_shift(),
    which only round-trips for a contiguous run of bits. A scattered mask
    (0x90, 0xAA) would render a spin box whose values do not map back onto the
    byte, so such a row must be disabled=True until the bit math handles it."""
    for definition in MEMORY_FIELD_DEFS:
        if definition.is_whole_value or definition.disabled:
            continue
        lowest_set_bit = definition.bitmask & -definition.bitmask
        normalized = definition.bitmask // lowest_set_bit
        assert normalized & (normalized + 1) == 0, (
            f"${definition.address:06X} mask 0x{definition.bitmask:02X} "
            f"({definition.description!r}) is not a contiguous run of bits"
        )
