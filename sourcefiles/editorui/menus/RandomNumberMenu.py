from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand


from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget


class RandomNumberMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()
        address_label = QLabel("Destination Address")
        self.address = ValidatingLineEdit(min_value=0x7F0200, max_value=0x7F0400)

        layout.addWidget(address_label)
        layout.addWidget(self.address)
        result.setLayout(layout)
        return result

    def get_command(self) -> EventCommand:
        address = self.address.get_value()
        if address is None:
            raise CommandError("Invalid Destination Address")
        try:
            return EventCommand.random_number(address)
        except ValueError as e:
            raise CommandError(str(e))

    def apply_arguments(self, command: int, args: list):
        if len(args) > 0:
            self.address.setText("{:02X}".format(args[0]*2 + 0x7F0200))