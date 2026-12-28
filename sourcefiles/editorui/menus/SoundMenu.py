from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand

from PyQt6.QtWidgets import QComboBox, QFormLayout, QLabel, QWidget


# (label, opcode, sub, param1_label, param2_label)
# sub=None means opcode has no sub-command byte
# param1_label=None means no param1; param2_label=None means no param2
_COMMANDS = [
    ("Play song",               0xEA, None,  "Song",     None),
    ("Interrupt and play song", 0xEC, 0x14,  "Song",     "Param 2"),
    ("Play sound (E8)",         0xE8, None,  "Sound",    None),
    ("Play sound (EC/18)",      0xEC, 0x18,  "Sound",    "Panning"),
    ("Play sound (EC/19)",      0xEC, 0x19,  "Sound",    "Panning"),
    ("Sound volume (82)",       0xEC, 0x82,  "Duration", "Volume"),
    ("Unknown (83)",            0xEC, 0x83,  "Param 1",  "Param 2"),
    ("Song speed (85)",         0xEC, 0x85,  "Duration", "Speed"),
    ("Song speed (86)",         0xEC, 0x86,  "Duration", "Speed"),
    ("Change song state",       0xEC, 0x88,  None,       None),
    ("Song to silence",         0xEC, 0xF0,  None,       None),
    ("Sound to silence",        0xEC, 0xF2,  None,       None),
    ("Song volume (EB)",        0xEB, None,  "Duration", "Volume"),
    ("Play song (EC/11)",       0xEC, 0x11,  "Song",     "Param 2"),
]

# Map (opcode, sub) -> command index
_CMD_INDEX: dict[tuple, int] = {}
for _i, (_lbl, _op, _sub, _p1, _p2) in enumerate(_COMMANDS):
    _CMD_INDEX[(_op, _sub)] = _i


class SoundMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QFormLayout()

        self.cmd_combo = QComboBox()
        self.cmd_combo.addItems([c[0] for c in _COMMANDS])
        self.cmd_combo.currentIndexChanged.connect(self._on_cmd_changed)
        layout.addRow("Command", self.cmd_combo)

        self._p1_label = QLabel("Param 1")
        self.param1 = ValidatingLineEdit(min_value=0, max_value=0xFF)
        layout.addRow(self._p1_label, self.param1)

        self._p2_label = QLabel("Param 2")
        self.param2 = ValidatingLineEdit(min_value=0, max_value=0xFF)
        layout.addRow(self._p2_label, self.param2)

        self._ec_trailing_p1 = 0
        self._ec_trailing_p2 = 0

        result.setLayout(layout)
        self._on_cmd_changed(0)
        return result

    def _on_cmd_changed(self, index: int):
        _, _, _, p1_lbl, p2_lbl = _COMMANDS[index]
        show1 = p1_lbl is not None
        show2 = p2_lbl is not None
        self._p1_label.setVisible(show1)
        self.param1.setVisible(show1)
        self._p2_label.setVisible(show2)
        self.param2.setVisible(show2)
        if show1:
            self._p1_label.setText(p1_lbl)
        if show2:
            self._p2_label.setText(p2_lbl)

    def get_command(self) -> EventCommand:
        idx = self.cmd_combo.currentIndex()
        _, opcode, sub, p1_lbl, p2_lbl = _COMMANDS[idx]
        p1 = self.param1.get_value() if p1_lbl is not None else self._ec_trailing_p1
        p2 = self.param2.get_value() if p2_lbl is not None else self._ec_trailing_p2
        if p1 is None:
            p1 = 0
        if p2 is None:
            p2 = 0

        if opcode in (0xEA, 0xE8):
            return EventCommand.generic_one_arg(opcode, p1)
        elif opcode == 0xEB:
            return EventCommand.generic_two_arg(0xEB, p1, p2)
        else:
            # 0xEC is always 4 bytes: [0xEC, sub, p1, p2]
            return EventCommand.generic_command(0xEC, sub, p1, p2)

    def apply_arguments(self, command: int, args: list):
        self._ec_trailing_p1 = 0
        self._ec_trailing_p2 = 0
        if command == 0xEA:
            self._set_index(_CMD_INDEX[(0xEA, None)])
            if args:
                self.param1.set_value(args[0])
        elif command == 0xE8:
            self._set_index(_CMD_INDEX[(0xE8, None)])
            if args:
                self.param1.set_value(args[0])
        elif command == 0xEB:
            self._set_index(_CMD_INDEX[(0xEB, None)])
            if len(args) >= 1:
                self.param1.set_value(args[0])
            if len(args) >= 2:
                self.param2.set_value(args[1])
        elif command == 0xEC:
            sub = args[0] if args else 0x88
            idx = _CMD_INDEX.get((0xEC, sub), _CMD_INDEX[(0xEC, 0x88)])
            self._set_index(idx)
            _, _, _, p1_lbl, p2_lbl = _COMMANDS[idx]
            if len(args) >= 2:
                self._ec_trailing_p1 = args[1]
                if p1_lbl is not None:
                    self.param1.set_value(args[1])
            if len(args) >= 3:
                self._ec_trailing_p2 = args[2]
                if p2_lbl is not None:
                    self.param2.set_value(args[2])

    def _set_index(self, idx: int):
        self.cmd_combo.setCurrentIndex(idx)
        self._on_cmd_changed(idx)
