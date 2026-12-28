from __future__ import annotations

from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand, Platform


from PyQt6.QtWidgets import QComboBox, QLabel, QPlainTextEdit, QVBoxLayout, QWidget


class TextboxMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()

        string_label = QLabel("String ID")
        self.string_id = ValidatingLineEdit(min_value=0, max_value=0xFF)

        self.box_type = QComboBox()
        self.box_type.addItem("Decision Box (Auto)")
        self.box_type.addItem("Textbox (Top)")
        self.box_type.addItem("Textbox (Bottom)")
        self.box_type.addItem("Decision Box (Top)")
        self.box_type.addItem("Decision Box (Bottom)")
        self.box_type.addItem("Textbox (Auto)")

        self._first_line_label = QLabel("First Choice Line")
        self.first_line = QComboBox()
        self._last_line_label = QLabel("Last Choice Line")
        self.last_line = QComboBox()
        for i in range(4):
            self.first_line.addItem(f"Line {i}")
            self.last_line.addItem(f"Line {i}")

        self.box_type.currentIndexChanged.connect(self._on_type_changed)

        layout.addWidget(string_label)
        layout.addWidget(self.string_id)
        layout.addWidget(self.box_type)
        layout.addWidget(self._first_line_label)
        layout.addWidget(self.first_line)
        layout.addWidget(self._last_line_label)
        layout.addWidget(self.last_line)

        layout.addWidget(QLabel("String Content"))
        self._string_content = QPlainTextEdit()
        self._string_content.setMaximumHeight(120)
        self._original_string: str | None = None
        layout.addWidget(self._string_content)

        result.setLayout(layout)
        self._on_type_changed(0)  # Initialize state
        return result

    def set_platform(self, platform: Platform) -> None:
        super().set_platform(platform)
        if hasattr(self, 'string_id'):
            self.string_id.max_value = 0xFFFF if platform == Platform.PC else 0xFF

    def _on_type_changed(self, index):
        # Show line selection only for decision-box types (0xC0, 0xC3, 0xC4)
        needs_lines = index in [0, 3, 4]
        self._first_line_label.setVisible(needs_lines)
        self.first_line.setVisible(needs_lines)
        self._last_line_label.setVisible(needs_lines)
        self.last_line.setVisible(needs_lines)

    def get_command(self) -> EventCommand:
        string_id = self.string_id.get_value()
        if string_id is None:
            raise CommandError("Invalid String ID")
        box_type = self.box_type.currentIndex()

        if box_type == 0:  # Auto decision box (0xC0)
            cmd = EventCommand.textbox_auto(string_id,
                                            self.first_line.currentIndex(),
                                            self.last_line.currentIndex())
        elif box_type == 1:  # Top (0xC1)
            cmd = EventCommand.textbox_top(string_id)
        elif box_type == 2:  # Bottom (0xC2)
            cmd = EventCommand.textbox_bottom(string_id)
        elif box_type == 3:  # Top decision box (0xC3)
            cmd = EventCommand.textbox_auto_top(string_id,
                                                self.first_line.currentIndex(),
                                                self.last_line.currentIndex())
        elif box_type == 4:  # Bottom decision box (0xC4)
            cmd = EventCommand.textbox_auto_bottom(string_id,
                                                   self.first_line.currentIndex(),
                                                   self.last_line.currentIndex())
        else:  # Auto textbox (0xBB)
            cmd = EventCommand.personal_textbox(string_id)

        if self.platform == Platform.PC:
            cmd.arg_lens[0] = 2
        return cmd

    def apply_arguments(self, command: int, args: list):
        if len(args) > 0:
            fmt = f"{args[0]:04X}" if self.platform == Platform.PC else f"{args[0]:02X}"
            self.string_id.setText(fmt)

            if command == 0xBB:  # Auto textbox
                self.box_type.setCurrentIndex(5)
            elif command == 0xC0:  # Auto decision box
                self.box_type.setCurrentIndex(0)
                if len(args) > 1:
                    self.first_line.setCurrentIndex((args[1] >> 2) & 0x03)
                    self.last_line.setCurrentIndex(args[1] & 0x03)
            elif command == 0xC1:  # Top
                self.box_type.setCurrentIndex(1)
            elif command == 0xC2:  # Bottom
                self.box_type.setCurrentIndex(2)
            elif command == 0xC3:  # Top decision box
                self.box_type.setCurrentIndex(3)
                if len(args) > 1:
                    self.first_line.setCurrentIndex((args[1] >> 2) & 0x03)
                    self.last_line.setCurrentIndex(args[1] & 0x03)
            elif command == 0xC4:  # Bottom decision box
                self.box_type.setCurrentIndex(4)
                if len(args) > 1:
                    self.first_line.setCurrentIndex((args[1] >> 2) & 0x03)
                    self.last_line.setCurrentIndex(args[1] & 0x03)

    def apply_string(self, string_text: str) -> None:
        self._original_string = string_text
        self._string_content.setPlainText(string_text)

    def get_modified_string(self) -> str | None:
        current = self._string_content.toPlainText()
        if self._original_string is None:
            return current if current else None
        if current != self._original_string:
            return current
        return None