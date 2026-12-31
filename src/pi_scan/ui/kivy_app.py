"""Kivy shell for either the simulator or a physical scanner appliance."""

import argparse
import math
import os
from collections.abc import Sequence
from contextlib import suppress
from functools import partial
from pathlib import Path

from pi_scan import __version__
from pi_scan.appliance import HardwareApplication
from pi_scan.cameras.chdk.camera import WHITE_BALANCE_CHOICES
from pi_scan.cameras.gphoto import GphotoTransport
from pi_scan.commands import (
    ApplicationCommand,
    ApplicationCommandRunner,
    CommandInProgress,
)
from pi_scan.events import ApplicationEvent, EventKind
from pi_scan.hardware import GpioZeroPedal, Pedal, PedalUnavailable
from pi_scan.input import InputController
from pi_scan.pages import PageReader
from pi_scan.sides import SavedSides, default_sides_path
from pi_scan.simulator import create_simulator
from pi_scan.storage import LinuxRemovableStorage
from pi_scan.touch import TapDetector, TouchscreenReader, TwoFingers
from pi_scan.ui.display_profiles import AUTOMATIC as DISPLAY_AUTOMATIC
from pi_scan.ui.display_profiles import PROFILES as DISPLAY_PROFILES
from pi_scan.ui.display_profiles import (
    DisplayUnavailable,
    apply_display_profile,
    select_display_profile,
)
from pi_scan.ui.input_profiles import (
    DEFAULT_PROFILE,
    PROFILES,
    TOUCH,
    apply_input_profile,
    select_profile,
)
from pi_scan.viewmodel import PageGeometry, PageSignal, ScannerViewModel, UiEventBridge, UiScreen

CAMERA_ERRORS = {"show": True, "hide": False}
PEDAL = {"on": True, "off": False}

SIGNAL_COLORS = {
    None: (0, 0, 0, 0),
    PageSignal.WAIT: (0.75, 0.08, 0.08, 1),
    PageSignal.TURN: (0, 0.45, 0.15, 1),
    PageSignal.READY: (0, 0.45, 0.15, 1),
}

# A zoom button that is held goes on after the first delay, with the second one in between.
ZOOM_DELAYS = (0.4, 0.1)


class KivyUnavailableError(RuntimeError):
    """The optional Kivy UI dependency is not installed."""


def _non_negative(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return parsed


def _non_negative_finite(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be a finite, non-negative number")
    return parsed


def select_camera_errors(name: str | None) -> bool:
    """Whether the screen shows the words of the camera program behind a failure."""
    return _choice("camera errors", CAMERA_ERRORS, name or "show")


def select_white_balance(name: str | None) -> str:
    """The white balance of the CHDK cameras."""
    return _choice("white balance", {name: name for name in WHITE_BALANCE_CHOICES}, name or "auto")


def select_pedal(name: str | None) -> bool:
    """Whether a pedal on GPIO21 is used."""
    return _choice("pedal", PEDAL, name or "on")


def _choice[T](setting: str, values: dict[str, T], name: str) -> T:
    try:
        return values[name]
    except KeyError:
        known = ", ".join(sorted(values))
        raise ValueError(f"unknown {setting} setting {name!r}; expected one of {known}") from None


def setting_text(setting: str, value: str) -> str:
    """A value of zoom or shutter as the screen shows it."""
    if setting == "shutter":
        return f"{value} s"
    # The values "Min Zoom" and "Max Zoom" name the setting themselves.
    return value if "Zoom" in value else f"Zoom {value}"


def create_app(
    output: Path,
    *,
    hardware: bool = False,
    include_gphoto: bool = True,
    enable_gpio: bool = True,
    storage_timeout: float | None = None,
    minimum_free_bytes: int = 256 * 1024 * 1024,
    input_profile: str | None = None,
    display_profile: str | None = None,
    show_program_output: bool = True,
    white_balance: str = "auto",
):
    """Create, but do not run, a simulator or physical Kivy application."""
    profile = select_profile(input_profile)
    apply_display_profile(select_display_profile(display_profile, os.environ), os.environ)
    # Kivy reads the command line as well, and would refuse the options of Pi Scan.
    os.environ["KIVY_NO_ARGS"] = "1"
    try:
        # Input providers must be configured before Kivy creates its window.
        from kivy.config import Config

        apply_input_profile(profile, Config)

        from kivy.app import App
        from kivy.clock import Clock
        from kivy.core.image import Image as CoreImage
        from kivy.core.window import Window
        from kivy.graphics import Color, Rectangle
        from kivy.graphics.texture import Texture
        from kivy.metrics import dp
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.button import Button
        from kivy.uix.label import Label
        from kivy.uix.screenmanager import Screen, ScreenManager
        from kivy.uix.stencilview import StencilView
    except ModuleNotFoundError as error:
        if error.name == "kivy" or (error.name and error.name.startswith("kivy.")):
            raise KivyUnavailableError(
                "Kivy is not installed; install Pi Scan with the 'ui' extra"
            ) from error
        raise

    bridge = UiEventBridge()
    hardware_application: HardwareApplication | None = None
    if hardware:
        storage = LinuxRemovableStorage()
        hardware_application = HardwareApplication(
            storage,
            gphoto_transport=GphotoTransport() if include_gphoto else None,
            event_sink=bridge,
            storage_timeout=storage_timeout,
            white_balance=white_balance,
            saved_sides=SavedSides(default_sides_path()),
            minimum_free_bytes=minimum_free_bytes,
        )
        application = hardware_application
    else:
        application = create_simulator(output, event_sink=bridge)
    runner = ApplicationCommandRunner(application)
    view_model = ScannerViewModel(runner, bridge, show_program_output=show_program_output)
    input_controller = InputController()

    class PagePane(StencilView):
        """The place of a page. It passes touches on, and shows nothing outside itself."""

        def __init__(self, scanner):
            super().__init__()
            self.scanner = scanner
            self.shown = None
            self.levels = []
            self.arriving = []
            self.drawn = []
            self.level = None

        def show(self, picture):
            """Show another picture, as soon as it changes."""
            if picture == self.shown:
                return
            self.shown = picture
            self.levels, self.arriving, self.level = [], [], None
            if picture is not None:
                # The file cannot be read when the scan disk is out by now.
                with suppress(Exception):
                    texture = CoreImage(picture.path, nocache=True).texture
                    width = texture.width if picture.page_size is None else picture.page_size[0]
                    self.levels = [(texture.width / width, [((0.0, 0.0, 1.0, 1.0), texture)])]
            self._draw(None)

        def add(self, tile):
            """Take a tile of the photograph. A level is used when all of its tiles are here."""
            if self.shown is None or tile.number != self.shown.number:
                return
            texture = Texture.create(size=tile.size, colorfmt="rgb")
            texture.blit_buffer(tile.pixels, colorfmt="rgb", bufferfmt="ubyte")
            texture.flip_vertical()
            self.arriving.append((tile.box, texture))
            if len(self.arriving) == tile.count:
                self.levels.append((tile.resolution, self.arriving))
                self.arriving = []

        def place(self, viewport):
            """Put the page where the viewport has it, in the pixels that suit its size."""
            if not self.levels:
                return
            texture = self.levels[0][1][0][1]
            geometry = PageGeometry(self.shown.page_size or texture.size, tuple(self.size))
            viewport = viewport.within(geometry)
            shown = geometry.fit * viewport.scale
            enough = [level for level in self.levels if level[0] >= shown * 0.999]
            level = enough[0] if enough else self.levels[-1]
            if level is not self.level:
                self._draw(level)
            left, bottom = viewport.corner(geometry)
            width, height = geometry.shown(viewport.scale)
            left, bottom = round(self.x + left), round(self.y + bottom)
            for (box, _), rectangle in zip(level[1], self.drawn, strict=True):
                rectangle.pos = (left + box[0] * width, bottom + (1.0 - box[3]) * height)
                rectangle.size = ((box[2] - box[0]) * width, (box[3] - box[1]) * height)

        def _draw(self, level):
            self.level = level
            self.canvas.clear()
            self.drawn = []
            if level is not None:
                with self.canvas:
                    Color(1, 1, 1, 1)
                    self.drawn = [Rectangle(texture=texture) for _, texture in level[1]]

        def spot(self, x, y):
            """A point of the window, in pixels from the middle of this place."""
            return x - self.center_x, y - self.center_y

        def on_touch_down(self, touch):
            other_button = "button" in touch.profile and touch.button != "left"
            if other_button or not self.collide_point(*touch.pos):
                return super().on_touch_down(touch)
            touch.grab(self)
            self.scanner.press_page(self, touch)
            return True

        def on_touch_move(self, touch):
            if touch.grab_current is not self:
                return super().on_touch_move(touch)
            self.scanner.drag_page(self, touch)
            return True

        def on_touch_up(self, touch):
            if touch.grab_current is not self:
                return super().on_touch_up(touch)
            touch.ungrab(self)
            self.scanner.release_page(self, touch)
            return True

    class PiScanKivyApp(App):
        pedal: Pedal | None = None
        touchscreen: TouchscreenReader | None = None

        def build(self):
            root = BoxLayout(orientation="vertical", padding=16, spacing=8)
            mode = "appliance" if hardware else "simulator"
            self.status = Label(text=f"Pi Scan {mode}", size_hint_y=0.4)
            # A message wider than the window continues on the next line. The label is as high
            # as its text, up to its share of the window, and the screen below it has the rest.
            self.status.bind(
                width=lambda label, width: setattr(label, "text_size", (width, None)),
                texture_size=lambda label, size: setattr(label, "size_hint_max_y", size[1]),
            )
            with self.status.canvas.before:
                self.signal_color = Color(*SIGNAL_COLORS[None])
                signal = Rectangle()
            self.status.bind(
                pos=lambda _label, pos: setattr(signal, "pos", pos),
                size=lambda _label, size: setattr(signal, "size", size),
            )
            root.add_widget(self.status)
            self.buttons = {}
            self.step_buttons = {}
            self.setting_labels = {}
            self.test_buttons = {}
            self.pages = {}
            self.zoom_buttons = []
            self.zooming = None
            self.page_reader = PageReader()
            self.page_touch = None
            self.two_fingers = TwoFingers()
            self.taps = TapDetector(movement=dp(12), distance=dp(40))
            self.manager = ScreenManager()
            self.manager.add_widget(self._make_screen(UiScreen.START, "Starting Pi Scan...", ()))
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.STORAGE,
                    "Insert exactly one removable storage device.",
                    (),
                )
            )
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.STORAGE_EXCHANGED,
                    "This is not the storage that Pi Scan began with. Nothing was written to it.\n"
                    "Select Begin scanning to use it.",
                    (("Begin scanning", ApplicationCommand.INITIALIZE),),
                )
            )
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.START_FAILED,
                    "Pi Scan could not start. Correct the problem named above, then try again.",
                    (
                        ("Try again", ApplicationCommand.INITIALIZE),
                        ("Continue last book", ApplicationCommand.CONTINUE_BOOK),
                    ),
                )
            )
            self.manager.add_widget(self._make_preparation_screen())
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.FOCUS_CONFIRMATION,
                    "Place pages against the platen.",
                    (
                        ("Focus cameras", ApplicationCommand.FOCUS),
                        ("Switch left and right", ApplicationCommand.SWITCH_SIDES),
                    ),
                )
            )
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.FOCUS_CHOICE,
                    "To focus again, place pages against the platen.",
                    (
                        ("Keep focus", ApplicationCommand.KEEP_FOCUS),
                        ("Focus cameras", ApplicationCommand.FOCUS),
                        ("Switch left and right", ApplicationCommand.SWITCH_SIDES),
                    ),
                )
            )
            self.manager.add_widget(self._make_capture_screen())
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.COMPLETE,
                    "The storage can now be removed, or stay for the next book.",
                    (
                        ("New book", ApplicationCommand.INITIALIZE),
                        ("Continue last book", ApplicationCommand.CONTINUE_BOOK),
                        ("Turn off cameras", ApplicationCommand.TURN_OFF_CAMERAS),
                    ),
                    closable=True,
                )
            )
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.ERROR,
                    "A camera operation failed. Switch on or reconnect cameras, place pages\n"
                    "against the platen, and recover.",
                    (
                        ("Continue", ApplicationCommand.DISMISS_FAILURE),
                        ("Save CHDK debug logs", ApplicationCommand.SAVE_DEBUG_LOGS),
                        ("Recover", ApplicationCommand.RECOVER),
                    ),
                )
            )
            root.add_widget(self.manager)
            Window.bind(on_key_down=self.on_key_down, on_key_up=self.on_key_up)
            Clock.schedule_interval(self.refresh, 0.05)
            Clock.schedule_once(lambda _delay: self.run_command(ApplicationCommand.INITIALIZE), 0)
            if profile.name == TOUCH.name:
                self.touchscreen = TouchscreenReader(Clock.create_trigger(self.follow_fingers))
                self.touchscreen.start()
            if hardware and enable_gpio:
                try:
                    self.pedal = GpioZeroPedal(self._on_pedal_level)
                except PedalUnavailable as error:
                    self.pedal = None
                    bridge(
                        ApplicationEvent(
                            EventKind.HARDWARE_WARNING,
                            f"Foot pedal unavailable; use touch or keyboard controls: {error}",
                            {"component": "gpio_pedal", "error": str(error)},
                        )
                    )
            self.refresh(0)
            return root

        def _on_pedal_level(self, level):
            if input_controller.handle_pedal_level(level, view_model):
                Clock.schedule_once(self.refresh, 0)

        def _make_screen(self, screen, instructions, actions, *, closable=False):
            widget = Screen(name=screen.value)
            layout = BoxLayout(orientation="vertical", spacing=8)
            layout.add_widget(Label(text=instructions))
            for label, command in actions:
                layout.add_widget(self._button(label, command))
            if closable:
                close = Button(text="Close Pi Scan")
                close.bind(on_release=lambda _button: self.stop())
                layout.add_widget(close)
            widget.add_widget(layout)
            return widget

        def _make_capture_screen(self):
            widget = Screen(name=UiScreen.CAPTURE.value)
            layout = BoxLayout(orientation="vertical", spacing=8)
            layout.add_widget(self._page_row(UiScreen.CAPTURE))
            layout.add_widget(
                self._command_row(
                    ("Rescan", ApplicationCommand.RESCAN),
                    ("Capture", ApplicationCommand.CAPTURE),
                    ("Done", ApplicationCommand.FINISH),
                )
            )
            widget.add_widget(layout)
            return widget

        def _make_preparation_screen(self):
            widget = Screen(name=UiScreen.PREPARATION.value)
            layout = BoxLayout(orientation="vertical", spacing=8)
            layout.add_widget(
                Label(
                    text="Configure CHDK cameras, then prepare both cameras.",
                    size_hint_y=None,
                    height=dp(26),
                )
            )
            layout.add_widget(self._page_row(UiScreen.PREPARATION, self._camera_row))
            layout.add_widget(
                self._command_row(
                    ("Switch left and right", ApplicationCommand.SWITCH_SIDES),
                    ("Turn off cameras", ApplicationCommand.TURN_OFF_CAMERAS),
                    ("Install update from media", ApplicationCommand.APPLY_UPDATE),
                    ("Prepare", ApplicationCommand.PREPARE),
                )
            )
            widget.add_widget(layout)
            return widget

        def _page_row(self, screen, controls=None):
            """The even and the odd page side by side, each above the controls of its camera."""
            row = BoxLayout(orientation="horizontal", spacing=8)
            self.pages[screen] = []
            for side in ("even", "odd"):
                pane = PagePane(self)
                self.pages[screen].append((side, pane))
                page = BoxLayout(orientation="vertical", spacing=8)
                page.add_widget(pane)
                if controls is not None:
                    page.add_widget(controls(side))
                row.add_widget(page)
            row.add_widget(self._zoom_column())
            return row

        def _zoom_column(self):
            """The buttons beside the pages, with the keys that do the same as their names."""
            column = BoxLayout(orientation="vertical", spacing=8, size_hint_x=None, width=dp(48))
            for name, action in (
                ("+", lambda: view_model.zoom_preview(1.25)),
                ("-", lambda: view_model.zoom_preview(0.8)),
                ("0", view_model.reset_preview),
            ):
                button = Button(text=name)
                button.bind(state=partial(self._hold_zoom, action))
                self.zoom_buttons.append(button)
                column.add_widget(button)
            return column

        def _hold_zoom(self, action, _button, state):
            if self.zooming is not None:
                self.zooming.cancel()
                self.zooming = None
            if state == "down":
                self._repeat_zoom(action, ZOOM_DELAYS[0])

        def _repeat_zoom(self, action, delay):
            action()
            self._place_pages()
            self.zooming = Clock.schedule_once(
                lambda _delay: self._repeat_zoom(action, ZOOM_DELAYS[1]), delay
            )

        def _camera_row(self, side):
            """The settings of one camera and its test shot."""
            row = BoxLayout(spacing=8, size_hint_y=0.13, size_hint_min_y=dp(48))
            # On a small screen "Min Zoom" needs all of its width, and "1/250 s" needs less.
            for setting, width in (("zoom", 0.95), ("shutter", 0.7)):
                choice = BoxLayout(spacing=2, size_hint_x=width + 2 * 0.45)
                choice.add_widget(self._step_button("<", side, setting, -1))
                value = Label(size_hint_x=width)
                self.setting_labels[(side, setting)] = value
                choice.add_widget(value)
                choice.add_widget(self._step_button(">", side, setting, 1))
                row.add_widget(choice)
            test_button = Button(text=f"Test {side.title()}")
            test_button.bind(on_release=lambda _button: self.test_capture(side))
            self.test_buttons[side] = test_button
            row.add_widget(test_button)
            return row

        def _step_button(self, text, side, setting, step):
            button = Button(text=text, size_hint_x=0.45)
            button.bind(on_release=lambda _button: self.step_setting(side, setting, step))
            self.step_buttons[(side, setting, step)] = button
            return button

        def _command_row(self, *actions):
            # The pages above the row get the height that it leaves. On a small screen the
            # buttons remain high enough for a finger.
            row = BoxLayout(spacing=8, size_hint_y=0.16, size_hint_min_y=dp(56))
            for label, command in actions:
                row.add_widget(self._button(label, command))
            return row

        def _button(self, label, command):
            button = Button(text=label)
            button.bind(on_release=lambda _button, selected=command: self.run_command(selected))
            self.buttons.setdefault(command, []).append(button)
            return button

        def run_command(self, command):
            try:
                view_model.dispatch(command)
            except CommandInProgress:
                return
            self.refresh(0)

        def step_setting(self, side, setting, step):
            if view_model.step_setting(side, setting, step):
                self.refresh(0)

        def test_capture(self, side):
            identifier = view_model.state.adjustable_camera(side)
            if identifier is None or view_model.state.busy:
                return
            try:
                view_model.test_capture(identifier)
            except CommandInProgress:
                return
            self.refresh(0)

        def refresh(self, _delay):
            state = view_model.poll()
            if state.closing:
                self.stop()
                return
            self.manager.current = state.screen.value
            camera_text = f"Even: {state.even_camera or '-'}    Odd: {state.odd_camera or '-'}"
            page = state.next_even_page
            page_text = "" if page is None else f"\n{state.book}: next pages {page}, {page + 1}"
            error_text = f"\nError: {state.error}" if state.error else ""
            warning_text = f"\nWarning: {state.warning}" if state.warning else ""
            signal = state.page_signal if state.screen is UiScreen.CAPTURE else None
            self.signal_color.rgba = SIGNAL_COLORS[signal]
            message = state.status if signal is None else signal.value
            self.status.text = f"{message}\n{camera_text}{page_text}{warning_text}{error_text}"
            self._show_pages(state)
            controls = {
                ApplicationCommand.INITIALIZE: state.can_initialize,
                ApplicationCommand.CONTINUE_BOOK: state.can_continue_book,
                ApplicationCommand.TURN_OFF_CAMERAS: state.can_turn_off_cameras,
                ApplicationCommand.APPLY_UPDATE: state.can_apply_update,
                ApplicationCommand.PREPARE: state.can_prepare,
                ApplicationCommand.SWITCH_SIDES: state.can_switch_sides,
                ApplicationCommand.KEEP_FOCUS: state.can_keep_focus,
                ApplicationCommand.FOCUS: state.can_focus,
                ApplicationCommand.CAPTURE: state.can_capture,
                ApplicationCommand.RESCAN: state.can_rescan,
                ApplicationCommand.DISMISS_FAILURE: state.can_dismiss_failure,
                ApplicationCommand.RECOVER: state.can_recover,
                ApplicationCommand.FINISH: state.can_finish,
                ApplicationCommand.SAVE_DEBUG_LOGS: state.can_save_debug_logs,
            }
            for command, enabled in controls.items():
                for button in self.buttons.get(command, ()):
                    button.disabled = state.busy or not enabled
            for (side, setting), label in self.setting_labels.items():
                label.text = setting_text(setting, getattr(state, f"{side}_{setting}"))
                label.disabled = state.adjustable_camera(side) is None
            for button in self.zoom_buttons:
                button.disabled = not state.has_pictures
            for choice, button in self.step_buttons.items():
                button.disabled = state.setting_after(*choice) is None
            for side, button in self.test_buttons.items():
                button.disabled = state.busy or state.adjustable_camera(side) is None

        def _show_pages(self, state):
            for screen, pages in self.pages.items():
                for (side, pane), picture in zip(pages, state.pictures(screen), strict=True):
                    pane.show(picture)
                    enlarged = state.enlarged and screen is state.screen
                    if enlarged and picture is not None and picture.photograph is not None:
                        self.page_reader.request(side, picture.number, Path(picture.photograph))
            # Few at a time, so that the screen keeps following the fingers.
            for _ in range(2):
                tile = self.page_reader.take()
                if tile is not None:
                    for pages in self.pages.values():
                        dict(pages)[tile.side].add(tile)
            self._place_pages()

        def _place_pages(self):
            pages = self.pages.get(view_model.state.screen)
            if pages:
                view_model.place = tuple(pages[0][1].size)
                for _side, pane in pages:
                    pane.place(view_model.state.viewport)

        def press_page(self, pane, touch):
            """A finger or the mouse button goes down on a page."""
            self.page_touch = (pane, tuple(touch.pos))
            self.pinched = False
            self.taps.press(*touch.pos, touch.time_start)

        def drag_page(self, _pane, touch):
            # What is left of two fingers does not move the page: it would jump.
            if not self.pinched and view_model.state.enlarged:
                view_model.move_preview(touch.dx, touch.dy)
                self._place_pages()

        def release_page(self, pane, touch):
            double = self.taps.release(*touch.pos, touch.time_end)
            self.page_touch = None
            if double and view_model.state.enlarged:
                view_model.reset_preview()
            elif double:
                view_model.enlarge_preview(pane.spot(*touch.pos))
            self._place_pages()

        def follow_fingers(self, _delay):
            """The fingers on the touchscreen moved."""
            if self.touchscreen is None or self.page_touch is None:
                return
            pane, pressed = self.page_touch
            fingers = self.touchscreen.fingers
            movement = self.two_fingers.follow(fingers, pressed, tuple(Window.size))
            if len(fingers) > 1:
                self.pinched = True
                self.taps.cancel()
            if movement is not None and view_model.state.has_pictures:
                view_model.zoom_preview(movement.factor, pane.spot(*movement.spot))
                view_model.move_preview(*movement.shift)
                self._place_pages()

        def on_key_down(self, _window, keycode, _scancode, codepoint, _modifiers):
            handled = input_controller.press_key(keycode, codepoint, view_model)
            if handled:
                self.refresh(0)
            return handled

        def on_key_up(self, _window, keycode, _scancode):
            input_controller.release_key(keycode)

        def on_stop(self):
            if self.pedal is not None:
                self.pedal.close()
            if self.touchscreen is not None:
                self.touchscreen.close()
            self.page_reader.close()
            if hardware_application is not None:
                hardware_application.cancel_startup()
            runner.shutdown(wait=True)
            view_model.poll()
            # The application reports a failure itself, and the scan disk still has to be ejected.
            with suppress(Exception):
                view_model.save_settings()
            if hardware_application is not None:
                hardware_application.close()

    return PiScanKivyApp()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pi-scan-ui")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--output", type=Path, default=Path("simulated-scans"))
    parser.add_argument(
        "--hardware",
        action="store_true",
        help="use removable storage and physical CHDK/gPhoto2 cameras",
    )
    parser.add_argument(
        "--no-gphoto",
        action="store_true",
        help="in hardware mode, discover only mandatory CHDK cameras",
    )
    parser.add_argument(
        "--no-gpio",
        action="store_true",
        help="in hardware mode, disable the GPIO21 active-low pedal",
    )
    parser.add_argument(
        "--storage-timeout",
        type=_non_negative_finite,
        help="seconds to wait for exactly one removable volume (default: wait forever)",
    )
    parser.add_argument(
        "--display",
        choices=[*sorted(DISPLAY_PROFILES), DISPLAY_AUTOMATIC],
        default=None,
        help=(
            "display server the scanner account's session runs "
            "(default: taken from XDG_SESSION_TYPE, falling back to x11)"
        ),
    )
    parser.add_argument(
        "--input",
        choices=sorted(PROFILES),
        default=None,
        help=(
            "input hardware profile, as the two Pi Scan 1.5 images chose it "
            f"(default: {DEFAULT_PROFILE})"
        ),
    )
    parser.add_argument(
        "--camera-errors",
        choices=sorted(CAMERA_ERRORS),
        default=None,
        help="whether the screen shows the error text of the camera program (default: show)",
    )
    parser.add_argument(
        "--minimum-free-mib",
        type=_non_negative,
        default=256,
        help="space reserved on scan media before capture is refused (default: 256)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    # 1.5 fixed the input hardware when the card was written. The environment
    # file is where that choice is now recorded; the flag overrides it.
    selected_input = arguments.input or os.environ.get("PI_SCAN_INPUT") or None
    selected_display = arguments.display or os.environ.get("PI_SCAN_DISPLAY") or None
    selected_errors = arguments.camera_errors or os.environ.get("PI_SCAN_CAMERA_ERRORS")
    try:
        app = create_app(
            arguments.output,
            hardware=arguments.hardware,
            include_gphoto=not arguments.no_gphoto,
            enable_gpio=select_pedal(os.environ.get("PI_SCAN_PEDAL")) and not arguments.no_gpio,
            storage_timeout=arguments.storage_timeout,
            minimum_free_bytes=arguments.minimum_free_mib * 1024 * 1024,
            input_profile=selected_input,
            display_profile=selected_display,
            show_program_output=select_camera_errors(selected_errors),
            white_balance=select_white_balance(os.environ.get("PI_SCAN_WHITE_BALANCE")),
        )
    except (KivyUnavailableError, DisplayUnavailable, ValueError, RuntimeError) as error:
        print(error)
        return 2
    app.run()
    return 0
