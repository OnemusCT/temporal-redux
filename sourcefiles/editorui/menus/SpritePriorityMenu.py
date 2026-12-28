from editorui.menus.BaseCommandMenu import BaseCommandMenu
from jetsoftime.eventcommand import EventCommand

from PyQt6.QtWidgets import QCheckBox, QComboBox, QLabel, QVBoxLayout, QWidget

class SpritePriorityMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()

        # Mode selection (bit 7)
        mode_label = QLabel("Mode")
        self.mode = QComboBox()
        self.mode.addItems(["Mode 0", "Mode 1"])

        # Layer priorities (bits 1-0)
        priority_label = QLabel("Layer Priority")
        self.priority = QComboBox()
        self.priority.addItems([
            "Below Both (0)",
            "Below Both (1)",
            "Below L1, Above L2",
            "Above Both"
        ])

        # Bits 5-4 (0x30)
        bits54_label = QLabel("Priority Bits 5-4 (0-3)")
        self.bits_54 = QComboBox()
        self.bits_54.addItems(["0", "1", "2", "3"])

        # Individual flag bits
        self.unknown_40 = QCheckBox("Unknown Flag (0x40)")
        self.unknown_08 = QCheckBox("Unknown Flag (0x08)")
        self.unknown_04 = QCheckBox("Unknown Flag (0x04)")

        layout.addWidget(mode_label)
        layout.addWidget(self.mode)
        layout.addWidget(priority_label)
        layout.addWidget(self.priority)
        layout.addWidget(bits54_label)
        layout.addWidget(self.bits_54)
        layout.addWidget(self.unknown_40)
        layout.addWidget(self.unknown_08)
        layout.addWidget(self.unknown_04)
        
        result.setLayout(layout)
        return result

    def get_command(self) -> EventCommand:
        priority_value = 0

        # Set mode bit (bit 7)
        if self.mode.currentIndex() == 1:
            priority_value |= 0x80

        # Set unknown / sub-priority flags
        if self.unknown_40.isChecked():
            priority_value |= 0x40
        priority_value |= (self.bits_54.currentIndex() & 0x3) << 4
        if self.unknown_08.isChecked():
            priority_value |= 0x08
        if self.unknown_04.isChecked():
            priority_value |= 0x04

        # Set priority bits (bits 1-0)
        priority_value |= (self.priority.currentIndex() & 0x3)

        return EventCommand.generic_one_arg(0x8E, priority_value)

    def apply_arguments(self, command: int, args: list):
        if len(args) >= 1:
            priority = args[0]
            
            self.mode.setCurrentIndex(1 if priority & 0x80 else 0)
            self.unknown_40.setChecked(bool(priority & 0x40))
            self.bits_54.setCurrentIndex((priority >> 4) & 0x3)
            self.unknown_08.setChecked(bool(priority & 0x08))
            self.unknown_04.setChecked(bool(priority & 0x04))
            self.priority.setCurrentIndex(priority & 0x3)