"""Keyboard and GPIO-level input mapping independent of Kivy and Raspberry Pi."""

from pi_scan.commands import ApplicationCommand, CommandInProgress
from pi_scan.viewmodel import ScannerViewModel, ScannerViewState, UiScreen

# Pi Scan 1.5 was driven from a numeric keypad: 1 advanced, 3 and 5 ran the
# screen's secondary actions, 2 turned the cameras off, 9 left the program from
# the first screen, and 8/2/4/6 panned the preview wherever the screen did not
# claim those digits. That map is kept here so a keypad-only console remains
# fully operable, with the letter and arrow bindings layered on top for keyboards
# and touchscreens.
# A digit may name more than one command. 1.5 used "1" to continue from either
# error screen, where continuing meant dismissing a failed capture on one and
# re-preparing the cameras on the other. The first command the current state
# allows is the one that runs.
SCREEN_DIGITS: dict[UiScreen, dict[str, tuple[ApplicationCommand, ...]]] = {
    UiScreen.START: {"2": (ApplicationCommand.TURN_OFF_CAMERAS,)},
    UiScreen.COMPLETE: {
        "1": (ApplicationCommand.INITIALIZE,),
        "2": (ApplicationCommand.TURN_OFF_CAMERAS,),
        "3": (ApplicationCommand.CONTINUE_BOOK,),
    },
    UiScreen.STORAGE_EXCHANGED: {"1": (ApplicationCommand.INITIALIZE,)},
    UiScreen.START_FAILED: {
        "1": (ApplicationCommand.INITIALIZE,),
        "3": (ApplicationCommand.CONTINUE_BOOK,),
    },
    UiScreen.PREPARATION: {
        "1": (ApplicationCommand.PREPARE,),
        # 1.5 offered the media update as "2" on the screen before the cameras.
        "2": (ApplicationCommand.APPLY_UPDATE,),
        "3": (ApplicationCommand.TEST_CAMERAS,),
        "5": (ApplicationCommand.SWITCH_SIDES,),
    },
    UiScreen.FOCUS_CONFIRMATION: {
        "1": (ApplicationCommand.FOCUS,),
        "3": (ApplicationCommand.FOCUS,),
        "5": (ApplicationCommand.SWITCH_SIDES,),
    },
    UiScreen.FOCUS_CHOICE: {
        "1": (ApplicationCommand.KEEP_FOCUS,),
        "3": (ApplicationCommand.FOCUS,),
        "5": (ApplicationCommand.SWITCH_SIDES,),
    },
    # 1.5 never captured from a digit: capture was the pedal, B, C or space, so
    # that a mistaken keypress could not consume a page number.
    UiScreen.CAPTURE: {
        "3": (ApplicationCommand.RESCAN,),
        "5": (ApplicationCommand.FINISH,),
    },
    UiScreen.ERROR: {
        "1": (ApplicationCommand.DISMISS_FAILURE, ApplicationCommand.RECOVER),
        "2": (ApplicationCommand.SAVE_DEBUG_LOGS,),
        "3": (ApplicationCommand.SAVE_DEBUG_LOGS,),
    },
}

_PERMISSIONS: dict[ApplicationCommand, str] = {
    ApplicationCommand.INITIALIZE: "can_initialize",
    ApplicationCommand.CONTINUE_BOOK: "can_continue_book",
    ApplicationCommand.TEST_CAMERAS: "can_test_cameras",
    ApplicationCommand.PREPARE: "can_prepare",
    ApplicationCommand.KEEP_FOCUS: "can_keep_focus",
    ApplicationCommand.FOCUS: "can_focus",
    ApplicationCommand.CAPTURE: "can_capture",
    ApplicationCommand.RESCAN: "can_rescan",
    ApplicationCommand.DISMISS_FAILURE: "can_dismiss_failure",
    ApplicationCommand.RECOVER: "can_recover",
    ApplicationCommand.SWITCH_SIDES: "can_switch_sides",
    ApplicationCommand.FINISH: "can_finish",
    ApplicationCommand.TURN_OFF_CAMERAS: "can_turn_off_cameras",
    ApplicationCommand.APPLY_UPDATE: "can_apply_update",
    ApplicationCommand.SAVE_DEBUG_LOGS: "can_save_debug_logs",
}

# 1.5 set zoom and shutter on a screen each, and U, I, O and P chose the previous and the
# next value for the even and the odd camera on both. Here one screen has both settings:
# these keys keep the zoom, and four keys of the row below them set the shutter.
SETTING_KEYS: dict[str, tuple[str, str, int]] = {
    "u": ("even", "zoom", -1),
    "i": ("even", "zoom", 1),
    "o": ("odd", "zoom", -1),
    "p": ("odd", "zoom", 1),
    "h": ("even", "shutter", -1),
    "j": ("even", "shutter", 1),
    "k": ("odd", "shutter", -1),
    "l": ("odd", "shutter", 1),
}

_ZOOM_KEYS: dict[str, float] = {"+": 1.25, "=": 1.25, "-": 0.8}

_PAN_KEYS: dict[str, tuple[float, float]] = {
    "left": (-0.25, 0.0),
    "a": (-0.25, 0.0),
    "4": (-0.25, 0.0),
    "right": (0.25, 0.0),
    "d": (0.25, 0.0),
    "6": (0.25, 0.0),
    "up": (0.0, 0.25),
    "w": (0.0, 0.25),
    "8": (0.0, 0.25),
    "down": (0.0, -0.25),
    "s": (0.0, -0.25),
    "2": (0.0, -0.25),
}

# The numbers Kivy gives to Tab, Enter, the arrows and the numeric keypad. These keys
# come with no character, or with one that is not printed on the key.
_KEY_NAMES: dict[int, str] = {
    9: "tab",
    13: "enter",
    **{256 + digit: str(digit) for digit in range(10)},
    269: "-",
    270: "+",
    271: "numpadenter",
    273: "up",
    274: "down",
    275: "right",
    276: "left",
}


def key_name(number: int, character: str | None) -> str:
    """Name a key of the window in the terms of `InputController.handle_key`."""
    return _KEY_NAMES.get(number) or character or ""


def is_allowed(state: ScannerViewState, command: ApplicationCommand) -> bool:
    permission = _PERMISSIONS.get(command)
    return permission is None or bool(getattr(state, permission))


class InputController:
    """Translate keyboard and active-low pedal input into safe UI actions."""

    def __init__(self) -> None:
        self._last_pedal_level: int | None = None
        self._held_keys: set[int] = set()

    def press_key(self, number: int, character: str | None, view_model: ScannerViewModel) -> bool:
        """Handle a key press of the window, which repeats itself while a key is held."""
        repeated = number in self._held_keys
        self._held_keys.add(number)
        return self.handle_key(key_name(number, character), view_model, repeated=repeated)

    def release_key(self, number: int) -> None:
        self._held_keys.discard(number)

    def handle_key(self, key: str, view_model: ScannerViewModel, *, repeated: bool = False) -> bool:
        """Run what a key stands for. Only zooming and panning follow a repeated press."""
        normalized = key.lower()
        state = view_model.state
        if normalized == "9" and state.screen is UiScreen.COMPLETE:
            view_model.close()
            return True

        # Only an enlarged picture moves. Every key that pans then does so, also a digit
        # which the screen uses otherwise.
        if state.enlarged and normalized in _PAN_KEYS:
            view_model.pan_preview(*_PAN_KEYS[normalized])
            return True
        claimed = SCREEN_DIGITS.get(state.screen, {})
        command = _first_allowed(state, claimed.get(normalized))
        if command is None:
            if state.has_pictures and normalized in _ZOOM_KEYS:
                view_model.zoom_preview(_ZOOM_KEYS[normalized])
                return True
            if state.has_pictures and normalized == "0":
                view_model.reset_preview()
                return True
            if state.screen is UiScreen.PREPARATION and normalized in SETTING_KEYS:
                return not repeated and view_model.step_setting(*SETTING_KEYS[normalized])

            if normalized in {" ", "spacebar", "space", "b", "c"}:
                command = ApplicationCommand.CAPTURE
            elif normalized == "r":
                command = ApplicationCommand.RESCAN
            elif normalized == "f":
                command = ApplicationCommand.FOCUS
            elif normalized == "x":
                command = ApplicationCommand.RECOVER
            elif normalized == "tab":
                command = ApplicationCommand.SWITCH_SIDES
            elif normalized in {"enter", "numpadenter"}:
                command = _default_command(state)

        if command is None or repeated or state.busy or not is_allowed(state, command):
            return False
        try:
            view_model.dispatch(command)
        except CommandInProgress:
            return False
        return True

    def handle_pedal_level(self, level: int, view_model: ScannerViewModel) -> bool:
        if level not in {0, 1}:
            raise ValueError("pedal level must be 0 or 1")
        previous = self._last_pedal_level
        self._last_pedal_level = level
        if previous != 1 or level != 0:
            return False
        state = view_model.state
        if state.busy or not state.can_capture:
            return False
        try:
            view_model.dispatch(ApplicationCommand.CAPTURE)
        except CommandInProgress:
            return False
        return True


def _first_allowed(
    state: ScannerViewState, candidates: tuple[ApplicationCommand, ...] | None
) -> ApplicationCommand | None:
    if candidates is None:
        return None
    for command in candidates:
        if is_allowed(state, command):
            return command
    return None


def _default_command(state: ScannerViewState) -> ApplicationCommand | None:
    if state.can_initialize:
        return ApplicationCommand.INITIALIZE
    if state.can_prepare:
        return ApplicationCommand.PREPARE
    if state.can_keep_focus:
        return ApplicationCommand.KEEP_FOCUS
    if state.can_focus:
        return ApplicationCommand.FOCUS
    if state.can_capture:
        return ApplicationCommand.CAPTURE
    if state.can_dismiss_failure:
        return ApplicationCommand.DISMISS_FAILURE
    if state.can_recover:
        return ApplicationCommand.RECOVER
    return None
