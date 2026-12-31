from practice.grouping import (
    _GROUP_RULES,
    GROUP_DISPLAY_ORDER,
    UNKNOWN_GROUP,
    group_for_address,
    group_sort_key,
)


def test_address_inside_a_curated_range_takes_its_name():
    assert group_for_address(0x7E2603) == "Crono"
    assert group_for_address(0x7E2650) == "Marle"
    assert group_for_address(0x7F0050) == "Story Flags / Events"


def test_curated_range_is_exclusive_of_end_address():
    # Marle's block starts exactly where Crono's ends.
    assert group_for_address(0x7E264F) == "Crono"
    assert group_for_address(0x7E2650) == "Marle"


def test_address_with_no_curated_range_is_unknown():
    assert group_for_address(0x7E9999) == UNKNOWN_GROUP


def test_undefined_bytes_inside_a_curated_range_still_group_there():
    """The reason grouping is address-based rather than a field on
    MemoryFieldDef: most of a character's stat block and most of the
    story-flag table have no definition at all, and still belong on screen
    beside their named neighbours."""
    assert group_for_address(0x7E2640) == "Crono"       # undefined tail of Crono's block
    assert group_for_address(0x7F0003) == "Story Flags / Events"


def test_named_ranges_for_the_formerly_mode_grouped_addresses():
    assert group_for_address(0x7E0290) == "Vehicles (Epoch & Dactyl)"   # Epoch X
    assert group_for_address(0x7E029E) == "Vehicles (Epoch & Dactyl)"   # Dactyl flags
    assert group_for_address(0x7E2989) == "Settings & Session State"    # D8 settings byte
    assert group_for_address(0x7E2990) == "Settings & Session State"    # battle speed
    assert group_for_address(0x7E2C7C) == "Save Cursors"                # Crono save cursor
    assert group_for_address(0x7E2C98) == "Save Cursors"


def test_new_ranges_stop_before_their_unrelated_neighbours():
    assert group_for_address(0x7E02A1) == UNKNOWN_GROUP   # first row past the vehicles
    assert group_for_address(0x7E2988) == "Party Composition"  # Reserve PC6, just before settings
    assert group_for_address(0x7E29B0) == UNKNOWN_GROUP


def test_every_rule_name_is_placed_in_the_display_order():
    unplaced = {rule.name for rule in _GROUP_RULES} - set(GROUP_DISPLAY_ORDER)
    assert not unplaced, f"add to GROUP_DISPLAY_ORDER: {sorted(unplaced)}"


def test_sort_key_orders_curated_groups_by_display_order():
    keys = [group_sort_key(name) for name in GROUP_DISPLAY_ORDER]
    assert keys == sorted(keys)


def test_sort_key_puts_listed_groups_before_unlisted_ones():
    assert group_sort_key(GROUP_DISPLAY_ORDER[-1]) < group_sort_key("Some Future Group")


def test_sort_key_puts_unknown_last():
    assert group_sort_key("Some Future Group") < group_sort_key(UNKNOWN_GROUP)


def test_sort_key_orders_unlisted_groups_alphabetically():
    assert group_sort_key("Apples") < group_sort_key("Oranges")
