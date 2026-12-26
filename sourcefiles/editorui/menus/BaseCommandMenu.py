from __future__ import annotations

from editorui.menus.CommandError import CommandError
from editorui.menus.ValidatingLineEdit import ValidatingLineEdit
from jetsoftime.eventcommand import Platform


class BaseCommandMenu:
    """Base class for command menus with error handling."""

    def __init__(self):
        self.platform: Platform = Platform.SNES
        self._current_address: int | None = None

    def set_address(self, address: int | None) -> None:
        """Set the address of the command being edited, used by menus that need it."""
        self._current_address = address

    def set_platform(self, platform: Platform) -> None:
        """Set the target platform so get_command() can encode accordingly."""
        self.platform = platform

    def validate(self):
        """Validate all inputs. Returns True if valid, False if not."""
        return True  # Override in subclasses

    def apply_string(self, string_text: str) -> None:
        """Called with the decoded string content when a textbox command is selected."""
        pass

    def get_modified_string(self) -> str | None:
        """Return new string text if the user changed it, else None."""
        return None

    def apply_arguments(self, command: int, args: list) -> None:
        """Populate menu widgets from an existing command's arguments."""
        pass

    def _live_line_edits(self) -> list[ValidatingLineEdit]:
        return [
            val for val in self.__dict__.values()
            if isinstance(val, ValidatingLineEdit)
        ]

    def safe_get_command(self):
        """Get the command, handling any errors."""
        try:
            if not self.validate():
                raise CommandError("Invalid input")
            return self.get_command()
        except CommandError as e:
            edits = self._live_line_edits()
            error_shown = False
            for edit in edits:
                if edit.isVisible() and edit.get_value() is None:
                    edit.set_error(str(e))
                    error_shown = True
            if not error_shown and edits:
                edits[0].set_error(str(e))
            return None
        except Exception as e:
            edits = self._live_line_edits()
            if edits:
                edits[0].set_error(f"Unexpected error: {str(e)}")
            return None