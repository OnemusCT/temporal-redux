from practice.memorymap import MemoryFieldDef, build_address_index


def test_build_address_index_groups_shared_addresses():
    field_defs = [
        MemoryFieldDef(0x7E00F2, 1, 0x01, "Controller 1 Start button"),
        MemoryFieldDef(0x7E00F2, 1, 0x02, "Controller 1 Select button"),
        MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP"),
    ]

    address_index = build_address_index(field_defs)

    assert len(address_index[0x7E00F2]) == 2
    assert {d.bitmask for d in address_index[0x7E00F2]} == {0x01, 0x02}
    assert len(address_index[0x7E2603]) == 1


def test_is_whole_value():
    assert MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP").is_whole_value
    assert not MemoryFieldDef(0x7E00F2, 1, 0x01, "Start button").is_whole_value


def test_disabled_defaults_to_false():
    assert MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP").disabled is False


def test_disabled_can_be_set():
    assert MemoryFieldDef(0x7E2603, 2, 0xFF, "Crono current HP", disabled=True).disabled is True
