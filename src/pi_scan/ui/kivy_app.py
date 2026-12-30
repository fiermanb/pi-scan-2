"""Kivy shell for either the simulator or a physical scanner appliance."""

import argparse
import math
import os
from collections.abc import Sequence
from contextlib import suppress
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
from pi_scan.simulator import create_simulator
from pi_scan.storage import LinuxRemovableStorage
from pi_scan.touch import Gesture, TapDetector, TouchscreenReader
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
from pi_scan.viewmodel import ScannerViewModel, UiEventBridge, UiScreen

CAMERA_ERRORS = {"show": True, "hide": False}
PEDAL = {"on": True, "off": False}

# An unscaled window is cut this many times wider and higher than its place, so that there
# is more of the page beside it when it is moved.
DETAIL_MARGIN = 3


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
        from kivy.core.window import Window
        from kivy.metrics import dp
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.button import Button
        from kivy.uix.image import Image
        from kivy.uix.label import Label
        from kivy.uix.relativelayout import RelativeLayout
        from kivy.uix.scatterlayout import ScatterLayout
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
            minimum_free_bytes=minimum_free_bytes,
        )
        application = hardware_application
    else:
        application = create_simulator(output, event_sink=bridge)
    runner = ApplicationCommandRunner(application)
    view_model = ScannerViewModel(runner, bridge, show_program_output=show_program_output)
    input_controller = InputController()

    class PagePane(BoxLayout, StencilView):
        """The place of a page. It passes touches on, and shows nothing outside itself."""

        def __init__(self, scanner, picture):
            super().__init__()
            self.scanner = scanner
            self.picture = picture

        def spot(self, x, y):
            """Where a point of the window lies on the whole page, from -1.0 to 1.0."""
            scale = view_model.state.viewport.scale
            half = [max(size * scale / 2, 1) for size in self.picture.norm_image_size]
            return (
                min(max((x - self.center_x) / half[0], -1.0), 1.0),
                min(max((y - self.center_y) / half[1], -1.0), 1.0),
            )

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
            root.add_widget(self.status)
            self.buttons = {}
            self.step_buttons = {}
            self.setting_labels = {}
            self.test_buttons = {}
            self.pages = {}
            self.shown_pictures = {}
            self.preview_places = {}
            self.detail_key = None
            self.page_touch = None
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
                    "Select Begin scanning to use it with its own page numbers and settings.",
                    (("Begin scanning", ApplicationCommand.INITIALIZE),),
                )
            )
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.START_FAILED,
                    "Pi Scan could not start. Correct the problem named above, then try again.",
                    (("Try again", ApplicationCommand.INITIALIZE),),
                )
            )
            self.manager.add_widget(self._make_preparation_screen())
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.FOCUS_CONFIRMATION,
                    "Place text pages against the platen, then focus and lock both cameras.",
                    (
                        ("Focus and lock", ApplicationCommand.FOCUS),
                        ("Swap cameras", ApplicationCommand.SWAP_CAMERAS),
                    ),
                )
            )
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.FOCUS_CHOICE,
                    "The focus of both cameras is locked. Keep that focus, or place text pages\n"
                    "against the platen and focus again.",
                    (
                        ("Keep focus", ApplicationCommand.KEEP_FOCUS),
                        ("Focus and lock", ApplicationCommand.FOCUS),
                        ("Swap cameras", ApplicationCommand.SWAP_CAMERAS),
                    ),
                )
            )
            self.manager.add_widget(self._make_capture_screen())
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.COMPLETE,
                    "Scans are synchronized. Storage can now be removed safely.\n"
                    "For the next book insert removable storage and select Begin scanning.",
                    (
                        ("Begin scanning", ApplicationCommand.INITIALIZE),
                        ("Turn off cameras", ApplicationCommand.TURN_OFF_CAMERAS),
                    ),
                    closable=True,
                )
            )
            self.manager.add_widget(
                self._make_screen(
                    UiScreen.ERROR,
                    "A camera operation failed. Switch on or reconnect cameras, place text pages\n"
                    "against the platen, and recover. Both cameras are then focused again.",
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
                self.touchscreen = TouchscreenReader(
                    lambda gesture: Clock.schedule_once(lambda _delay: self.two_fingers(gesture))
                )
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
                    ("Swap cameras", ApplicationCommand.SWAP_CAMERAS),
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
                scatter, picture = self._preview_pane(ScatterLayout, Image)
                self.pages[screen].append((scatter, picture))
                area = RelativeLayout()
                area.add_widget(scatter)
                pane = PagePane(self, picture)
                pane.add_widget(area)
                page = BoxLayout(orientation="vertical", spacing=8)
                page.add_widget(pane)
                if controls is not None:
                    page.add_widget(controls(side))
                row.add_widget(page)
            return row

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

        @staticmethod
        def _picture_place(image_type):
            # Kivy draws an image without a picture as a white area.
            return image_type(
                allow_stretch=True,
                keep_ratio=True,
                nocache=True,
                opacity=0,
                pos_hint={"center_x": 0.5, "center_y": 0.5},
            )

        def _preview_pane(self, scatter_type, image_type):
            # The view model scales and moves both previews together. A scatter that follows
            # a touch by itself would leave the other one behind.
            scatter = scatter_type(do_rotation=False, do_scale=False, do_translation=False)
            image = self._picture_place(image_type)
            scatter.add_widget(image)
            return scatter, image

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
            page_text = "" if page is None else f"\nNext pages: {page}, {page + 1}"
            error_text = f"\nError: {state.error}" if state.error else ""
            warning_text = f"\nWarning: {state.warning}" if state.warning else ""
            self.status.text = f"{state.status}\n{camera_text}{page_text}{warning_text}{error_text}"
            self._request_detail(state)
            for screen, places in self.pages.items():
                view = state.page_view(screen)
                for (scatter, widget), picture in zip(places, (view.even, view.odd), strict=True):
                    widget.allow_stretch = not view.unscaled
                    margin = DETAIL_MARGIN if view.unscaled else 1
                    widget.size_hint = (margin, margin)
                    self._show_picture(widget, picture)
                    shift = (0, 0)
                    if view.unscaled and picture is not None:
                        shift = state.detail_shift(picture, tuple(scatter.parent.size))
                    self._place_preview(scatter, view.scale, shift)
            controls = {
                ApplicationCommand.INITIALIZE: state.can_initialize,
                ApplicationCommand.TURN_OFF_CAMERAS: state.can_turn_off_cameras,
                ApplicationCommand.APPLY_UPDATE: state.can_apply_update,
                ApplicationCommand.PREPARE: state.can_prepare,
                ApplicationCommand.SWAP_CAMERAS: state.can_swap,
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
            for choice, button in self.step_buttons.items():
                button.disabled = state.setting_after(*choice) is None
            for side, button in self.test_buttons.items():
                button.disabled = state.busy or state.adjustable_camera(side) is None

        def _place_preview(self, scatter, scale, shift):
            pane = scatter.parent
            # The pane is smaller while the message above it takes another line.
            wanted = (scale, shift, tuple(pane.size), tuple(scatter.size))
            if self.preview_places.get(scatter) == wanted:
                return
            self.preview_places[scatter] = wanted
            scatter.scale = scale
            scatter.center = (pane.width * 0.5 + shift[0], pane.height * 0.5 + shift[1])

        def press_page(self, pane, touch):
            """A finger or the mouse button goes down on a page."""
            self.page_touch = (pane, tuple(touch.pos))
            self.taps.press(*touch.pos, touch.time_start)

        def drag_page(self, pane, touch):
            if self.touchscreen is not None and self.touchscreen.fingers > 1:
                return
            view_model.drag_preview(touch.dx, touch.dy, tuple(pane.size))
            self.refresh(0)

        def release_page(self, pane, touch):
            double = self.taps.release(*touch.pos, touch.time_end)
            self.page_touch = None
            if double and view_model.state.enlarged:
                view_model.reset_preview()
            elif double and view_model.state.has_pictures:
                view_model.enlarge_preview(*pane.spot(*touch.pos))
            self.refresh(0)

        def two_fingers(self, gesture):
            """Two fingers spread or pinch. The first of them is also a touch of the window."""
            state = view_model.state
            if self.page_touch is None or not state.has_pictures:
                return
            pane, place = self.page_touch
            if gesture is Gesture.SPREAD and not state.enlarged:
                view_model.enlarge_preview(*pane.spot(*place))
            elif gesture is Gesture.PINCH and state.enlarged:
                view_model.reset_preview()
            self.refresh(0)

        def _request_detail(self, state):
            if not state.enlarged:
                self.detail_key = None
                return
            scatter, _picture = self.pages[state.screen][0]
            place = (
                round(scatter.width * DETAIL_MARGIN),
                round(scatter.height * DETAIL_MARGIN),
            )
            window = (round(state.viewport.offset_x, 2), round(state.viewport.offset_y, 2), place)
            key = (state.pictures(state.screen), window)
            # While a finger moves the pages there is no need for more than the margin.
            if key == self.detail_key or state.busy or self.page_touch is not None:
                return
            try:
                view_model.request_detail(*window)
            except (CommandInProgress, RuntimeError):
                return
            self.detail_key = key

        def on_key_down(self, _window, keycode, _scancode, codepoint, _modifiers):
            handled = input_controller.press_key(keycode, codepoint, view_model)
            if handled:
                self.refresh(0)
            return handled

        def on_key_up(self, _window, keycode, _scancode):
            input_controller.release_key(keycode)

        def _show_picture(self, widget, picture):
            if self.shown_pictures.get(widget) == picture:
                return
            self.shown_pictures[widget] = picture
            # Kivy loads a file when the name changes, and the name can be the same.
            widget.source = ""
            widget.opacity = 0
            if picture is not None:
                widget.source = picture.path
                # The file cannot be read when the scan disk is out by now.
                widget.opacity = 0 if widget.texture is None else 1

        def on_stop(self):
            if self.pedal is not None:
                self.pedal.close()
            if self.touchscreen is not None:
                self.touchscreen.close()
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
