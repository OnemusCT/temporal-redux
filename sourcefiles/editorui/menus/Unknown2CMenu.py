from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand

from PyQt6.QtWidgets import QFormLayout, QWidget


class Unknown2CMenu(BaseCommandMenu):
    """Menu for opcode 0x2C (2 raw byte parameters)."""

    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QFormLayout()

        self.param1 = ValidatingLineEdit(min_value=0, max_value=0xFF)
        self.param2 = ValidatingLineEdit(min_value=0, max_value=0xFF)

        layout.addRow("Param 1", self.param1)
        layout.addRow("Param 2", self.param2)
        result.setLayout(layout)
        return result

    def get_command(self) -> EventCommand:
        p1 = self.param1.get_value()
        p2 = self.param2.get_value()
        if p1 is None or p2 is None:
            raise CommandError("Invalid parameters for 0x2C")
        return EventCommand.generic_two_arg(0x2C, p1, p2)

    def apply_arguments(self, command: int, args: list):
        if len(args) >= 1:
            self.param1.set_value(args[0])
        if len(args) >= 2:
            self.param2.set_value(args[1])
