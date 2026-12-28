from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand


from PyQt6.QtWidgets import QComboBox, QLabel, QVBoxLayout, QWidget


class ValToMemAssignMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()

        value_label = QLabel("Value")
        self.value = ValidatingLineEdit(min_value=0, max_value=0xFFFF)

        addr_label = QLabel("Destination Address")
        self.dest_addr = ValidatingLineEdit(min_value=0x000000, max_value=0xFFFFFF)

        size_label = QLabel("Size")
        self.size = QComboBox()
        self.size.addItem("Byte", 1)
        self.size.addItem("Word", 2)

        layout.addWidget(value_label)
        layout.addWidget(self.value)
        layout.addWidget(addr_label)
        layout.addWidget(self.dest_addr)
        layout.addWidget(size_label)
        layout.addWidget(self.size)

        result.setLayout(layout)
        self._shortcut_cmd: int | None = None
        return result

    def get_command(self) -> EventCommand:
        value = self.value.get_value()
        dest_addr = self.dest_addr.get_value()
        if value is None or dest_addr is None:
            raise CommandError("Invalid value or destination address")
        num_bytes = self.size.currentData()
        if num_bytes == 1 and value > 0xFF:
            raise CommandError("Byte value must be 00-FF")
        # Preserve / emit compact 2-byte script-mem shortcuts (0x75/0x76/0x77)
        if 0x7F0200 <= dest_addr <= 0x7F03FF and dest_addr % 2 == 0:
            offset = (dest_addr - 0x7F0200) // 2
            if value == 1 and num_bytes == 1 and self._shortcut_cmd in (None, 0x75):
                return EventCommand.generic_one_arg(0x75, offset)
            if value == 1 and num_bytes == 2 and self._shortcut_cmd in (None, 0x76):
                return EventCommand.generic_one_arg(0x76, offset)
            if value == 0 and num_bytes == 1 and self._shortcut_cmd in (None, 0x77):
                return EventCommand.generic_one_arg(0x77, offset)
        try:
            return EventCommand.assign_val_to_mem(value, dest_addr, num_bytes)
        except ValueError as e:
            raise CommandError(str(e))

    def apply_arguments(self, command: int, args: list):
        self._shortcut_cmd = command if command in (0x75, 0x76, 0x77) else None
        if command in (0x75, 0x76, 0x77):
            if len(args) < 1:
                return
            value = 0 if command == 0x77 else 1
            dest_addr = 0x7F0200 + (args[0] * 2)
            self.value.setText(f"{value:X}")
            self.dest_addr.setText(f"{dest_addr:06X}")
            self.size.setCurrentIndex(1 if command == 0x76 else 0)
            return

        if len(args) < 2:
            return

        # Decode based on command type
        if command in [0x4A, 0x4B]:  # Any memory address
            value = args[1]
            dest_addr = args[0]
        elif command in [0x4F, 0x50]:  # Script memory
            value = args[0]
            dest_addr = 0x7F0200 + (args[1] * 2)
        else:  # 0x56 - Bank 7F
            value = args[0]
            dest_addr = 0x7F0000 + args[1]

        self.value.setText(f"{value:X}")
        self.dest_addr.setText(f"{dest_addr:06X}")

        # Set size based on command
        if command in [0x4A, 0x4F, 0x56]:  # Byte commands
            self.size.setCurrentIndex(0)
        else:  # Word commands
            self.size.setCurrentIndex(1)