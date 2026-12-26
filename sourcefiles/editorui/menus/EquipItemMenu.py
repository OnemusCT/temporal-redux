from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand


from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget


class EquipItemMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()

        pc_label = QLabel("PC ID")
        self.pc_id = ValidatingLineEdit(min_value=0, max_value=0xFF)

        item_label = QLabel("Item ID")
        self.item_id = ValidatingLineEdit(min_value=0, max_value=0xFF)

        layout.addWidget(pc_label)
        layout.addWidget(self.pc_id)
        layout.addWidget(item_label)
        layout.addWidget(self.item_id)

        result.setLayout(layout)
        return result

    def get_command(self) -> EventCommand:
        pc_id = self.pc_id.get_value()
        item_id = self.item_id.get_value()
        if pc_id is None or item_id is None:
            raise CommandError("Invalid PC ID or Item ID")
        return EventCommand.equip_item(pc_id, item_id)

    def apply_arguments(self, command: int, args: list):
        if len(args) >= 2:
            self.pc_id.setText(f"{args[0]:02X}")
            self.item_id.setText(f"{args[1]:02X}")