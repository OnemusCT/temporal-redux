from editorui.menus.BaseCommandMenu import BaseCommandMenu
from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import EventCommand


from PyQt6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget


class MoveTowardTargetMenu(BaseCommandMenu):
    def command_widget(self) -> QWidget:
        result = QWidget()
        layout = QVBoxLayout()

        # Target type selector
        type_layout = QHBoxLayout()
        type_label = QLabel("Target Type:")
        self.target_type = QComboBox()
        self.target_type.addItem("Object")
        self.target_type.addItem("PC")
        self.target_type.currentIndexChanged.connect(self._update_validator)
        type_layout.addWidget(type_label)
        type_layout.addWidget(self.target_type)

        # Target ID input
        target_layout = QHBoxLayout()
        target_label = QLabel("Target ID:")
        self.target_id = ValidatingLineEdit(min_value=0, max_value=0xFF)
        target_layout.addWidget(target_label)
        target_layout.addWidget(self.target_id)

        # Distance input (only for Normal mode 0x98/0x99; Vector mode 0x9E/0x9F has 1 arg)
        dist_layout = QHBoxLayout()
        self._dist_label = QLabel("Distance:")
        self.distance = ValidatingLineEdit(min_value=0, max_value=0xFF)
        dist_layout.addWidget(self._dist_label)
        dist_layout.addWidget(self.distance)

        # Vector mode checkbox (0x9E/0x9F)
        self.keep_facing = QCheckBox("Vector Move (No Distance)")
        self.keep_facing.toggled.connect(self._update_distance_visibility)

        layout.addLayout(type_layout)
        layout.addLayout(target_layout)
        layout.addLayout(dist_layout)
        layout.addWidget(self.keep_facing)

        result.setLayout(layout)
        self._update_validator(0)  # Initialize for Object
        self._update_distance_visibility(False)
        return result

    def _update_validator(self, index):
        """Update target ID range based on type."""
        if index == 0:  # Object
            self.target_id.min_value = 0
            self.target_id.max_value = 0x7F
        else:  # PC (0=Crono .. 6=Magus)
            self.target_id.min_value = 0
            self.target_id.max_value = 6

    def _update_distance_visibility(self, is_vector: bool):
        self._dist_label.setVisible(not is_vector)
        self.distance.setVisible(not is_vector)

    def validate(self) -> bool:
        if self.target_id.get_value() is None:
            return False
        if not self.keep_facing.isChecked() and self.distance.get_value() is None:
            return False

        if self.target_type.currentText() == "PC":
            return 0 <= self.target_id.get_value() <= 6
        else:
            return 0 <= self.target_id.get_value() <= 0x7F

    def get_command(self) -> EventCommand:
        if not self.validate():
            raise CommandError("Invalid target ID or distance")

        is_vector = self.keep_facing.isChecked()
        return EventCommand.move_toward_object(
            self.target_id.get_value(),
            0 if is_vector else self.distance.get_value(),
            self.target_type.currentText() == "PC",
            is_vector,
        )

    def apply_arguments(self, command: int, args: list):
        if len(args) >= 1:
            is_pc = command in [0x99, 0x9F]
            is_vector = command in [0x9E, 0x9F]
            self.target_type.setCurrentText("PC" if is_pc else "Object")
            self.target_id.set_value(args[0] // 2)
            self.keep_facing.setChecked(is_vector)
            if not is_vector and len(args) >= 2:
                self.distance.set_value(args[1])