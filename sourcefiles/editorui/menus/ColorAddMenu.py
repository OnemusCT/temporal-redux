from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand

from PyQt6.QtWidgets import QCheckBox, QLabel, QVBoxLayout, QWidget

class ColorAddMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()
        
        # BGR Color (3 bits)
        color_label = QLabel("Color (BGR)")
        color_label.setObjectName("Color")
        self.color = ValidatingLineEdit(min_value=0, max_value=0x7)  # 3 bits
        
        # Intensity (5 bits)
        intensity_label = QLabel("Intensity")
        intensity_label.setObjectName("Intensity")
        self.intensity = ValidatingLineEdit(min_value=0, max_value=0x1F)  # 5 bits

        # Duration (7 bits, 1/16s ticks)
        duration_label = QLabel("Duration (00-7F)")
        duration_label.setObjectName("Duration")
        self.duration = ValidatingLineEdit(min_value=0, max_value=0x7F)
        self.duration.set_value(0)
        
        # Add/Sub mode flag (bit 7: checked = subtract '-', unchecked = add '+')
        self.add_sub = QCheckBox("Subtract Mode (-)")
        
        layout.addWidget(color_label)
        layout.addWidget(self.color)
        layout.addWidget(intensity_label)
        layout.addWidget(self.intensity)
        layout.addWidget(duration_label)
        layout.addWidget(self.duration)
        layout.addWidget(self.add_sub)
        
        result.setLayout(layout)
        return result
        
    def get_command(self) -> EventCommand:
        return EventCommand.color_add(
            self.color.get_value(),
            self.intensity.get_value(),
            self.add_sub.isChecked(),
            self.duration.get_value() or 0,
        )
        
    def apply_arguments(self, command: int, args: list):
        if len(args) >= 1:
            self.color.set_value((args[0] >> 5) & 0x7)
            self.intensity.set_value(args[0] & 0x1F)
            if len(args) >= 2:
                self.add_sub.setChecked(bool(args[1] & 0x80))
                self.duration.set_value(args[1] & 0x7F)
            else:
                self.add_sub.setChecked(False)
                self.duration.set_value(0)
