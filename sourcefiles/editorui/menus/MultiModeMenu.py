from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from editorui.menus.MemCopyMenu import HexValidator
from jetsoftime.eventcommand import EventCommand, event_commands

from PyQt6.QtWidgets import QLabel, QLineEdit, QVBoxLayout, QWidget

class MultiModeMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()
        
        # Mode selection (raw byte: 00, 20, 30, 4x, 5x, 8x)
        mode_label = QLabel("Mode")
        mode_label.setObjectName("Mode")
        self.mode = ValidatingLineEdit(min_value=0, max_value=0xFF)
        self.mode.set_value(0)
        self.mode.textChanged.connect(self._update_ui)
        
        # Param inputs
        param1_label = QLabel("Param 1")
        param1_label.setObjectName("Param1")
        self.param1 = ValidatingLineEdit(min_value=0, max_value=0xFF)
        
        param2_label = QLabel("Param 2")
        param2_label.setObjectName("Param2") 
        self.param2 = ValidatingLineEdit(min_value=0, max_value=0xFF)
        
        param3_label = QLabel("Param 3")
        param3_label.setObjectName("Param3")
        self.param3 = ValidatingLineEdit(min_value=0, max_value=0xFF)
        
        # Hex data input for mode 80
        data_label = QLabel("Data (Hex)")
        data_label.setObjectName("Data")
        self.data = QLineEdit()
        self.data.setValidator(HexValidator())
        
        # Add all widgets
        layout.addWidget(mode_label)
        layout.addWidget(self.mode)
        layout.addWidget(param1_label)
        layout.addWidget(self.param1)
        layout.addWidget(param2_label)
        layout.addWidget(self.param2)
        layout.addWidget(param3_label)
        layout.addWidget(self.param3)
        layout.addWidget(data_label)
        layout.addWidget(self.data)
        
        result.setLayout(layout)
        self._update_ui()  # Initialize UI state
        return result

    def _mode_nibble(self) -> int:
        val = self.mode.get_value()
        return (val >> 4) if val is not None else 0
        
    def _update_ui(self, *_args):
        """Update visible parameters based on mode high nibble."""
        nibble = self._mode_nibble()
        
        # Show/hide param1
        show_param1 = nibble in [0x2, 0x3, 0x4, 0x5, 0x8]
        self.param1.setVisible(show_param1)
        self.param1.parent().findChild(QLabel, "Param1").setVisible(show_param1)
        
        # Show/hide param2
        show_param2 = nibble in [0x2, 0x3, 0x4, 0x5]
        self.param2.setVisible(show_param2)
        self.param2.parent().findChild(QLabel, "Param2").setVisible(show_param2)
        
        # Show/hide param3
        show_param3 = nibble in [0x4, 0x5]
        self.param3.setVisible(show_param3)
        self.param3.parent().findChild(QLabel, "Param3").setVisible(show_param3)
        
        # Show/hide hex data input
        show_data = nibble == 0x8
        self.data.setVisible(show_data)
        self.data.parent().findChild(QLabel, "Data").setVisible(show_data)

    def validate(self) -> bool:
        if self.mode.get_value() is None:
            return False
        nibble = self._mode_nibble()
        if nibble not in [0x0, 0x2, 0x3, 0x4, 0x5, 0x8]:
            return False
        if nibble in [0x2, 0x3, 0x4, 0x5, 0x8] and self.param1.get_value() is None:
            return False
        if nibble in [0x2, 0x3, 0x4, 0x5] and self.param2.get_value() is None:
            return False
        if nibble in [0x4, 0x5] and self.param3.get_value() is None:
            return False
        if nibble == 0x8:
            cleaned_data = self.data.text().strip().replace(" ", "")
            if len(cleaned_data) % 2 != 0:
                return False
        return True

    def get_command(self) -> EventCommand:
        cmd = event_commands[0x88].copy()
        mode = self.mode.get_value()
        nibble = mode >> 4

        if nibble == 0x0:
            cmd.arg_lens = [1]
            cmd.args = [mode]
        elif nibble in [0x2, 0x3]:
            cmd.arg_lens = [1, 1, 1]
            cmd.args = [mode, self.param1.get_value(), self.param2.get_value()]
        elif nibble in [0x4, 0x5]:
            cmd.arg_lens = [1, 1, 1, 1]
            cmd.args = [
                mode,
                self.param1.get_value(),
                self.param2.get_value(),
                self.param3.get_value(),
            ]
        elif nibble == 0x8:
            hex_data = self.data.text().strip().replace(" ", "")
            data_bytes = bytes.fromhex(hex_data) if hex_data else b""
            # CT/TF layout: [mode, len(data)+2, param1, data...]
            cmd.arg_lens = [1, 1, 1, len(data_bytes)]
            cmd.args = [
                mode,
                len(data_bytes) + 2,
                self.param1.get_value(),
                bytearray(data_bytes),
            ]
        cmd.num_args = len(cmd.arg_lens)
        return cmd
        
    def apply_arguments(self, command: int, args: list):
        if not args:
            return
        mode = args[0]
        self.mode.set_value(mode)
        nibble = mode >> 4

        if nibble in [0x2, 0x3]:
            if len(args) > 1:
                self.param1.set_value(args[1])
            if len(args) > 2:
                self.param2.set_value(args[2])
        elif nibble in [0x4, 0x5]:
            if len(args) > 1:
                self.param1.set_value(args[1])
            if len(args) > 2:
                self.param2.set_value(args[2])
            if len(args) > 3:
                self.param3.set_value(args[3])
        elif nibble == 0x8:
            # CT/TF layout: args = [mode, len_byte, param1, bytearray_data]
            if len(args) > 2:
                self.param1.set_value(args[2])
            if len(args) > 3 and isinstance(args[3], (bytes, bytearray)):
                hex_str = " ".join(f"{b:02X}" for b in args[3])
                self.data.setText(hex_str)
            else:
                self.data.clear()