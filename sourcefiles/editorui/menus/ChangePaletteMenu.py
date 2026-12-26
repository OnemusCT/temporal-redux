from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand


from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget


class ChangePaletteMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()
        palette_label = QLabel("Palette ID")
        self.palette = ValidatingLineEdit(min_value=0, max_value=0xFF)

        layout.addWidget(palette_label)
        layout.addWidget(self.palette)
        result.setLayout(layout)
        return result

    def get_command(self) -> EventCommand:
        palette = self.palette.get_value()
        if palette is None:
            raise CommandError("Invalid Palette ID")
        return EventCommand.change_palette(palette)

    def apply_arguments(self, command: int, args: list):
        if len(args) > 0:
            self.palette.setText(f"{args[0]:02X}")