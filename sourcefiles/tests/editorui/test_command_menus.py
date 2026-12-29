"""Consolidated tests for editorui/menus/* round-trips, input validation,
menu-specific edge cases, and commandgroups/commandmenus mapping integrity."""
from __future__ import annotations

import pytest

from editorui.commandgroups import EventCommandType, event_command_groupings
import editorui.commandmenus as cm
from editorui.menus.AddGoldMenu import AddGoldMenu
from editorui.menus.AnimationLimiterMenu import AnimationLimiterMenu
from editorui.menus.AnimationMenu import AnimationMenu
from editorui.menus.ChangeLocationMenu import ChangeLocationMenu
from editorui.menus.ChangePaletteMenu import ChangePaletteMenu
from editorui.menus.CheckButtonMenu import CheckButtonMenu
from editorui.menus.CheckDrawnMenu import CheckDrawnMenu
from editorui.menus.CheckInBattleMenu import CheckInBattleMenu
from editorui.menus.CheckPartyMenu import CheckPartyMenu
from editorui.menus.CheckResultMenu import CheckResultMenu
from editorui.menus.CheckStorylineMenu import CheckStorylineMenu
from editorui.menus.ColorAddMenu import ColorAddMenu
from editorui.menus.ColorMathMenu import ColorMathMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ComparisonMenu import ComparisonMenu
from editorui.menus.DrawStatusMenu import DrawStatusMenu
from editorui.menus.EquipItemMenu import EquipItemMenu
from editorui.menus.FollowTargetMenu import FollowTargetMenu
from editorui.menus.GetItemQuantityMenu import GetItemQuantityMenu
from editorui.menus.GetPC1Menu import GetPC1Menu
from editorui.menus.ItemFromMemMenu import ItemFromMemMenu
from editorui.menus.ItemMenu import ItemMenu
from editorui.menus.LoadASCIIMenu import LoadASCIIMenu
from editorui.menus.LoadSpriteMenu import LoadSpriteMenu
from editorui.menus.MemToMemAssignMenu import MemToMemAssignMenu
from editorui.menus.Mode7Menu import Mode7Menu
from editorui.menus.MoveTowardTargetMenu import MoveTowardTargetMenu
from editorui.menus.MultiModeMenu import MultiModeMenu
from editorui.menus.ObjectMovementPropertiesMenu import ObjectMovementPropertiesMenu
from editorui.menus.PauseMenu import PauseMenu
from editorui.menus.RandomNumberMenu import RandomNumberMenu
from editorui.menus.ScriptSpeedMenu import ScriptSpeedMenu
from editorui.menus.SetFacingMenu import SetFacingMenu
from editorui.menus.SetObjectCoordMenu import SetObjectCoordMenu
from editorui.menus.SetStorylineMenu import SetStorylineMenu
from editorui.menus.SoundMenu import SoundMenu
from editorui.menus.SpecialDialogMenu import SpecialDialogMenu
from editorui.menus.SpriteCollisionMenu import SpriteCollisionMenu
from editorui.menus.SpritePriorityMenu import SpritePriorityMenu
from editorui.menus.StringIndexMenu import StringIndexMenu
from editorui.menus.TextboxMenu import TextboxMenu
from editorui.menus.Unknown2CMenu import Unknown2CMenu
from editorui.menus.ValToMemAssignMenu import ValToMemAssignMenu
from editorui.menus.VectorMoveMenu import VectorMoveMenu
from editorui.menus.WaitForAddMenu import WaitForAddMenu
from jetsoftime.eventcommand import EventCommand, Operation, Platform, get_command


@pytest.mark.parametrize(
    "menu_cls,sample_cmd",
    [
        (AddGoldMenu, EventCommand.add_gold(0x1234)),
        (AddGoldMenu, EventCommand.remove_gold(0x0050)),
        (AnimationLimiterMenu, EventCommand.animation_limiter(0x04)),
        (ChangePaletteMenu, EventCommand.change_palette(0x12)),
        (EquipItemMenu, EventCommand.equip_item(0x01, 0x20)),
        (GetItemQuantityMenu, EventCommand.get_item_quantity(0x05, 0x7F0210)),
        (GetPC1Menu, EventCommand.get_pc1(0x7F0208)),
        (ItemFromMemMenu, EventCommand.add_item_from_mem(0x7F020A)),
        (LoadASCIIMenu, EventCommand.load_ascii(0x10)),
        (MemToMemAssignMenu, EventCommand.assign_mem_to_mem(0x7F0202, 0x7F0204, 1)),
        (MemToMemAssignMenu, EventCommand.assign_mem_to_mem(0x7F0202, 0x7F0204, 2)),
        (RandomNumberMenu, EventCommand.random_number(0x7F020C)),
        (ScriptSpeedMenu, EventCommand.script_speed(0x40)),
        (SpecialDialogMenu, EventCommand.replace_characters()),
        (SpecialDialogMenu, EventCommand.rename_character(0x02)),
        (SpecialDialogMenu, EventCommand.special_dialog(0x15)),
        (SpriteCollisionMenu, EventCommand.sprite_collision(0x03)),
        (StringIndexMenu, EventCommand.string_index(0x1E0000)),
    ],
)
def test_menu_valid_round_trip(qtbot, menu_cls, sample_cmd):
    """Each menu must populate from sample_cmd and produce an equal command."""
    menu = menu_cls()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    menu.apply_arguments(sample_cmd.command, sample_cmd.args)
    assert menu.safe_get_command() == sample_cmd


@pytest.mark.parametrize(
    "menu_cls,raw_hex",
    [
        (LoadASCIIMenu, "2902"),                          # 0x29 Load ASCII
        (Unknown2CMenu, "2c1234"),                        # 0x2C Unknown 2-arg
        (ColorMathMenu, "2e4501023456"),                  # 0x2E Color Math mode 4 (addition)
        (ColorMathMenu, "2e5201023456"),                  # 0x2E Color Math mode 5 (subtraction)
        (ColorMathMenu, "2e800c0a00bd6bff7f5242e718"),    # 0x2E Color Math mode 8 (palette)
        (MemToMemAssignMenu, "4805017e0b"),               # 0x48 Assign 1B from SNES mem
        (MemToMemAssignMenu, "4905017e0b"),               # 0x49 Assign 2B from SNES mem
        (MemToMemAssignMenu, "4c00027e0e"),               # 0x4C Assign 1B to SNES mem
        (MemToMemAssignMenu, "4d03267e0f"),               # 0x4D Assign 2B to SNES mem
        (ValToMemAssignMenu, "4a7e020000"),               # 0x4A Assign val to SNES mem
        (ValToMemAssignMenu, "7506"),                     # 0x75 Set bit
        (ValToMemAssignMenu, "760f"),                     # 0x76 Reset bit
        (ValToMemAssignMenu, "7706"),                     # 0x77 Set script bit
        (SetStorylineMenu, "5a03"),                       # 0x5A Set Storyline Counter
        (LoadSpriteMenu, "8003"),                         # 0x80 Load PC sprite
        (LoadSpriteMenu, "8007"),                         # 0x80 Load PC sprite (Magus)
        (LoadSpriteMenu, "800d"),                         # 0x80 Load NPC sprite
        (MultiModeMenu, "8800"),                          # 0x88 Multi-mode 0x00
        (MultiModeMenu, "88201e08"),                      # 0x88 Multi-mode 0x20
        (MultiModeMenu, "8841010203"),                    # 0x88 Multi-mode 0x41
        (MultiModeMenu, "88800602aabbccdd"),              # 0x88 Multi-mode 0x80 (variable len)
        (SetObjectCoordMenu, "8df018f008"),               # 0x8D Set Object Coordinates (pixel)
        (SpritePriorityMenu, "8e26"),                     # 0x8E Sprite Priority
        (SpritePriorityMenu, "8eff"),                     # 0x8E Sprite Priority (0xFF)
        (FollowTargetMenu, "8f00"),                       # 0x8F Follow PC
        (FollowTargetMenu, "9406"),                       # 0x94 Follow Object
        (FollowTargetMenu, "9500"),                       # 0x95 Follow PC (alt)
        (FollowTargetMenu, "b508"),                       # 0xB5 Follow Object (alt)
        (FollowTargetMenu, "b60c"),                       # 0xB6 Follow Object (alt 2)
        (DrawStatusMenu, "91"),                           # 0x91 Drawing On (self)
        (DrawStatusMenu, "7e"),                           # 0x7E Drawing Off (self)
        (VectorMoveMenu, "920008"),                       # 0x92 Vector Move
        (VectorMoveMenu, "9cc013"),                       # 0x9C Vector Move (animated)
        (MoveTowardTargetMenu, "980818"),                 # 0x98 Move Toward Object
        (MoveTowardTargetMenu, "990010"),                 # 0x99 Move Toward PC
        (MoveTowardTargetMenu, "9e08"),                   # 0x9E Move Toward Object (fast)
        (MoveTowardTargetMenu, "9f00"),                   # 0x9F Move Toward PC (fast)
        (SetFacingMenu, "a603"),                          # 0xA6 Set Facing
        (AnimationMenu, "aa05"),                          # 0xAA Play Animation
        (AnimationMenu, "ab01"),                          # 0xAB Looping Animation
        (AnimationMenu, "ac02"),                          # 0xAC Static Frame
        (AnimationMenu, "b70403"),                        # 0xB7 Animation (with count)
        (PauseMenu, "adff"),                              # 0xAD Variable Pause
        (ChangeLocationMenu, "dce4020f06"),               # 0xDC Change Location (fast)
        (ChangeLocationMenu, "dd00000000"),               # 0xDD Change Location (fade)
        (ChangeLocationMenu, "ded301070a"),               # 0xDE Change Location (portal)
        (ChangeLocationMenu, "df0f030808"),               # 0xDF Change Location (wait vblank)
        (ChangeLocationMenu, "e0b1e30000"),               # 0xE0 Change Location (no fade)
        (SoundMenu, "ec142e00"),                          # 0xEC Sound: play song
        (SoundMenu, "ec190580"),                          # 0xEC Sound: volume fade
        (SoundMenu, "ec880000"),                          # 0xEC Sound: SFX
        (SoundMenu, "ecf00000"),                          # 0xEC Sound: stop
        (SoundMenu, "ecf20000"),                          # 0xEC Sound: silence
        (ColorAddMenu, "f100"),                           # 0xF1 Color Add (reset)
        (ColorAddMenu, "f1bf00"),                         # 0xF1 Color Add (2-arg)
        (ColorAddMenu, "f1bf84"),                         # 0xF1 Color Add (2-arg dark)
        (Mode7Menu, "ff8e"),                              # 0xFF Mode 7 (2B)
        (Mode7Menu, "ff9c"),                              # 0xFF Mode 7 (2B alt)
        (Mode7Menu, "ff90010203"),                        # 0xFF Mode 7 (5B)
    ],
)
def test_menu_exact_byte_round_trip(qtbot, menu_cls, raw_hex):
    """Decoding raw CT bytes and round-tripping through the menu must produce
    the exact same bytecode (no crashes, truncation, or bit corruption)."""
    raw = bytes.fromhex(raw_hex)
    cmd = get_command(raw, 0, Platform.SNES)
    assert bytes(cmd.to_bytearray()) == raw

    menu = menu_cls()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    menu.set_platform(Platform.SNES)
    menu.apply_arguments(cmd.command, cmd.args)
    out = menu.safe_get_command()
    assert out is not None, f"{menu_cls.__name__} returned None for {raw_hex}"
    assert bytes(out.to_bytearray()) == raw


@pytest.mark.parametrize(
    "menu_cls,setup_bad",
    [
        (AddGoldMenu, lambda m: m.amount.setText("ZZZZ")),
        (AnimationLimiterMenu, lambda m: m.limit.setText("ZZ")),
        (ChangePaletteMenu, lambda m: m.palette.setText("ZZ")),
        (EquipItemMenu, lambda m: (m.pc_id.setText("ZZ"), m.item_id.setText("01"))),
        (GetItemQuantityMenu, lambda m: (m.item_id.setText("ZZ"), m.store_addr.setText("7F0200"))),
        (GetPC1Menu, lambda m: m.address.setText("ZZZZ")),
        (ItemFromMemMenu, lambda m: m.addr.setText("ZZZZ")),
        (LoadASCIIMenu, lambda m: m.index.setText("ZZ")),
        (MemToMemAssignMenu, lambda m: (m.source_addr.setText("ZZ"), m.dest_addr.setText("7F0200"))),
        (RandomNumberMenu, lambda m: m.address.setText("ZZZZ")),
        (ScriptSpeedMenu, lambda m: m.speed.setText("ZZ")),
        (SpecialDialogMenu, lambda m: (m.mode.setCurrentIndex(2), m.dialog_id.setText("ZZ"))),
        (SpriteCollisionMenu, lambda m: m.props.setText("ZZ")),
        (StringIndexMenu, lambda m: m.address.setText("ZZZZ")),
    ],
)
def test_menu_invalid_input_raises_command_error_and_marks_tooltip(qtbot, menu_cls, setup_bad):
    """Invalid hex input must raise CommandError so safe_get_command() marks an error tooltip."""
    menu = menu_cls()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    setup_bad(menu)

    with pytest.raises(CommandError):
        menu.get_command()

    assert menu.safe_get_command() is None
    assert any(e.toolTip() != "" for e in menu._live_line_edits())


@pytest.mark.parametrize("menu_cls", [CheckStorylineMenu, CheckResultMenu, ItemMenu])
def test_empty_required_field_raises_command_error(qtbot, menu_cls):
    menu = menu_cls()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    with pytest.raises(CommandError):
        menu.get_command()


def test_comparison_menu_round_trips_0x16_low_and_high_flag_memory(qtbot):
    """ComparisonMenu must decode 0x16 addresses in 0x7F0000..0x7F01FF
    (including bit-7 high-flag encoding) and round-trip them back to 0x16."""
    menu = ComparisonMenu(is_mem_to_mem=False)
    widget = menu.command_widget()
    qtbot.addWidget(widget)

    cmd_low = EventCommand.if_mem_op_value(0x7F0050, Operation.BITWISE_AND_NONZERO, 0x01, 1, 5)
    assert cmd_low.command == 0x16
    menu.apply_arguments(cmd_low.command, cmd_low.args)
    assert menu.mem1.get_value() == 0x7F0050
    out_low = menu.get_command()
    assert out_low.command == 0x16 and out_low.args[:3] == cmd_low.args[:3]

    cmd_high = EventCommand.if_mem_op_value(0x7F0150, Operation.BITWISE_AND_NONZERO, 0x04, 1, 5)
    assert cmd_high.command == 0x16
    assert cmd_high.args[2] == (0x80 | int(Operation.BITWISE_AND_NONZERO))
    menu.apply_arguments(cmd_high.command, cmd_high.args)
    assert menu.mem1.get_value() == 0x7F0150
    assert menu.operation.currentData() == int(Operation.BITWISE_AND_NONZERO)
    out_high = menu.get_command()
    assert out_high.command == 0x16 and out_high.args[:3] == cmd_high.args[:3]


def test_comparison_menu_rejects_1byte_overflow(qtbot):
    menu = ComparisonMenu(is_mem_to_mem=False)
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    menu.mem1.set_value(0x7F0200)
    menu.width_1byte.setChecked(True)
    menu.value.set_value(0x1234)
    with pytest.raises(CommandError):
        menu.get_command()


@pytest.mark.parametrize(
    "menu_cls,cmd,expected_obj_id,expected_raw_arg",
    [
        (CheckDrawnMenu, EventCommand.check_drawn(0x04, 3), 0x04, 0x08),
        (CheckInBattleMenu, EventCommand.check_in_battle(0x06, 3), 0x06, 0x0C),
    ],
    ids=["check_drawn", "check_in_battle"],
)
def test_check_drawn_and_in_battle_menus_round_trip_object_id(
    qtbot, menu_cls, cmd, expected_obj_id, expected_raw_arg
):
    menu = menu_cls()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    menu.apply_arguments(cmd.command, cmd.args)
    assert menu.obj_id.get_value() == expected_obj_id
    assert menu.get_command().args[0] == expected_raw_arg


def test_check_button_menu_validates_when_switching_button_to_any(qtbot):
    menu = CheckButtonMenu()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    menu.check_type.setCurrentText("Button")
    menu.button_choice.setCurrentText("A")
    menu.check_mode.setCurrentIndex(1)  # Since Last Check
    menu.button_choice.setCurrentText("Any")

    assert menu.check_mode.currentIndex() == 0
    assert menu.validate() is True


def test_check_party_menu_uses_find_data_not_raw_index(qtbot):
    menu = CheckPartyMenu()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    menu.pc_id.clear()
    menu.pc_id.addItem("Magus", 0x06)
    menu.apply_arguments(0xD2, [0x06, 1])  # 0xD2 = Check Active PC (pc_id=6 Magus, jump=1)
    assert menu.pc_id.currentData() == 0x06


def test_wait_for_add_menu_supports_apply_arguments(qtbot):
    menu = WaitForAddMenu()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    menu.apply_arguments(0xF3, [])  # 0xF3 = Wait for Brighten End (0 args)


def test_textbox_menu_exposes_decision_box_lines_and_pc_u16(qtbot):
    menu = TextboxMenu()
    widget = menu.command_widget()
    qtbot.addWidget(widget)

    assert menu.first_line.parent() is widget
    assert menu.last_line.parent() is widget

    # 0xC0 = Decision Box Auto: arg1 packs `(first_line << 2) | last_line`
    packed_lines = (2 << 2) | 3
    menu.apply_arguments(0xC0, [0x05, packed_lines])
    assert menu.first_line.currentIndex() == 2
    assert menu.last_line.currentIndex() == 3
    out = menu.safe_get_command()
    assert out.command == 0xC0 and out.args == [0x05, packed_lines]

    # 0xC1 = Textbox Top: PC uses a 2-byte LE string ID (0x1234 -> bytes 34 12)
    menu.set_platform(Platform.PC)
    menu.apply_arguments(0xC1, [0x1234])
    assert bytes(menu.safe_get_command().to_bytearray()) == bytes.fromhex("c13412")


def test_object_movement_properties_labels(qtbot):
    menu = ObjectMovementPropertiesMenu()
    widget = menu.command_widget()
    qtbot.addWidget(widget)
    assert "Obeys Solidity" in menu.through_walls.text()
    assert "Around PCs" in menu.through_pcs.text()


def test_command_groups_and_menu_mapping_consistency():
    """Every EventCommandType (except UNASSIGNED) must exist in event_command_groupings
    and cm.menu_mapping, and cm.menu_mapping must not key on the enum class itself."""
    assert EventCommandType not in cm.menu_mapping
    for cmd_type in EventCommandType:
        if cmd_type == EventCommandType.UNASSIGNED:
            continue
        assert cmd_type in event_command_groupings, f"Missing grouping for {cmd_type}"
        assert cmd_type in cm.menu_mapping, f"Missing menu_mapping for {cmd_type}"
