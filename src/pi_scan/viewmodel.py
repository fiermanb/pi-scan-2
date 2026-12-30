"""Thread-safe event bridge and framework-neutral scanner presentation state."""

from concurrent.futures import Future
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from queue import Empty, SimpleQueue
from textwrap import shorten
from typing import Any

from pi_scan.commands import ApplicationCommand, ApplicationCommandRunner
from pi_scan.domain.configuration import LEGACY_SHUTTER_SEQUENCE, LEGACY_ZOOM_SEQUENCE
from pi_scan.events import ApplicationEvent, EventKind, JsonValue

_SETTING_VALUES = {"zoom": LEGACY_ZOOM_SEQUENCE, "shutter": LEGACY_SHUTTER_SEQUENCE}
# The message above the buttons has room for about two lines of a small screen more.
PROGRAM_OUTPUT_LENGTH = 200


class UiEventBridge:
    """Move application events from worker threads to the UI thread."""

    def __init__(self) -> None:
        self._events: SimpleQueue[ApplicationEvent] = SimpleQueue()

    def __call__(self, event: ApplicationEvent) -> None:
        self._events.put(event)

    def drain(self, *, limit: int = 100) -> tuple[ApplicationEvent, ...]:
        if limit <= 0:
            raise ValueError("limit must be positive")
        events: list[ApplicationEvent] = []
        while len(events) < limit:
            try:
                events.append(self._events.get_nowait())
            except Empty:
                break
        return tuple(events)


class UiScreen(StrEnum):
    START = "start"
    STORAGE = "storage"
    STORAGE_EXCHANGED = "storage_exchanged"
    START_FAILED = "start_failed"
    PREPARATION = "preparation"
    FOCUS_CONFIRMATION = "focus_confirmation"
    FOCUS_CHOICE = "focus_choice"
    CAPTURE = "capture"
    ERROR = "error"
    COMPLETE = "complete"


@dataclass(frozen=True, slots=True)
class PreviewViewport:
    scale: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0

    def zoomed(self, factor: float) -> "PreviewViewport":
        if factor <= 0:
            raise ValueError("zoom factor must be positive")
        # An enlarged picture shows the original pixels, so there is one size above 1.0.
        return replace(self, scale=min(max(self.scale * factor, 0.5), 1.25))

    def panned(self, delta_x: float, delta_y: float) -> "PreviewViewport":
        return replace(
            self,
            offset_x=min(max(self.offset_x + delta_x, -1.0), 1.0),
            offset_y=min(max(self.offset_y + delta_y, -1.0), 1.0),
        )

    def within(self, page: tuple[int, int], place: tuple[float, float]) -> "PreviewViewport":
        """The viewport of which a place on the screen shows nothing outside the page."""
        reach_x, reach_y = (max(1.0 - place[axis] / page[axis], 0.0) for axis in (0, 1))
        return replace(
            self,
            offset_x=min(max(self.offset_x, -reach_x), reach_x),
            offset_y=min(max(self.offset_y, -reach_y), reach_y),
        )


@dataclass(frozen=True, slots=True)
class Picture:
    """A picture to show.

    A later picture can have the same file name. Its number tells it from the earlier one.
    """

    path: str
    number: int
    # Of an unscaled window: the size of its page, and where on the page its centre lies.
    page_size: tuple[int, int] | None = None
    centre: tuple[float, float] = (0.0, 0.0)


@dataclass(frozen=True, slots=True)
class PageView:
    """What a screen shows of both pages.

    Unscaled pictures are windows of original pixels. Other pictures fit into their place,
    which they fill at a scale of 1.0.
    """

    even: Picture | None
    odd: Picture | None
    scale: float = 1.0
    unscaled: bool = False


@dataclass(frozen=True, slots=True)
class ScannerViewState:
    status: str = "Not initialized"
    scanner_state: str = "uninitialized"
    screen: UiScreen = UiScreen.START
    busy: bool = False
    even_camera: str | None = None
    odd_camera: str | None = None
    even_backend: str | None = None
    odd_backend: str | None = None
    even_zoom: str = "5"
    odd_zoom: str = "5"
    even_shutter: str = "1/15"
    odd_shutter: str = "1/15"
    even_test_preview: Picture | None = None
    odd_test_preview: Picture | None = None
    next_even_page: int | None = None
    last_even_page: int | None = None
    last_odd_page: int | None = None
    even_preview: Picture | None = None
    odd_preview: Picture | None = None
    even_detail: Picture | None = None
    odd_detail: Picture | None = None
    viewport: PreviewViewport = PreviewViewport()
    error: str | None = None
    warning: str | None = None
    update_version: str | None = None
    closing: bool = False
    can_initialize: bool = False
    can_test_cameras: bool = False
    can_prepare: bool = False
    can_keep_focus: bool = False
    can_focus: bool = False
    can_capture: bool = False
    can_rescan: bool = False
    can_dismiss_failure: bool = False
    can_recover: bool = False
    can_swap: bool = False
    can_finish: bool = False
    can_turn_off_cameras: bool = False
    can_apply_update: bool = False
    can_save_debug_logs: bool = False

    def adjustable_camera(self, side: str) -> str | None:
        """The camera of a side, while Pi Scan can set its zoom and shutter and test it."""
        if not self.can_prepare or getattr(self, f"{side}_backend") != "chdk":
            return None
        return getattr(self, f"{side}_camera")

    def setting_after(self, side: str, setting: str, step: int) -> str | None:
        """The value that lies `step` places after the present one, if it can be chosen."""
        if self.busy or self.adjustable_camera(side) is None:
            return None
        values = _SETTING_VALUES[setting]
        place = values.index(getattr(self, f"{side}_{setting}")) + step
        return values[place] if 0 <= place < len(values) else None

    def pictures(self, screen: UiScreen) -> tuple[Picture | None, Picture | None]:
        """The pictures of the even and the odd page that belong to a screen."""
        if screen is UiScreen.PREPARATION:
            return self.even_test_preview, self.odd_test_preview
        if screen is UiScreen.CAPTURE:
            return self.even_preview, self.odd_preview
        return None, None

    @property
    def has_pictures(self) -> bool:
        return self.pictures(self.screen) != (None, None)

    @property
    def enlarged(self) -> bool:
        return self.viewport.scale > 1.0 and self.has_pictures

    def detail_shift(self, detail: Picture, place: tuple[float, float]) -> tuple[int, int]:
        """How far a window stands from the middle of its place, in pixels.

        It follows the viewport at once, while a new window is still being cut.
        """
        if detail.page_size is None:
            return 0, 0
        viewport = self.viewport.within(detail.page_size, place)
        return (
            round((detail.centre[0] - viewport.offset_x) * detail.page_size[0] / 2),
            round((detail.centre[1] - viewport.offset_y) * detail.page_size[1] / 2),
        )

    def page_view(self, screen: UiScreen) -> PageView:
        fitted = self.pictures(screen)
        if screen is not self.screen:
            return PageView(*fitted)
        if not self.enlarged:
            return PageView(*fitted, self.viewport.scale)
        # Past 1:1 the fitted preview cannot answer whether the page is sharp, so the
        # unscaled window replaces it. Panning moves the window, and not the picture.
        if self.even_detail is None and self.odd_detail is None:
            return PageView(*fitted)
        return PageView(self.even_detail, self.odd_detail, unscaled=True)


_FOCUS = "focus"
_CAMERA_COMPONENTS = frozenset({"chdk", "gphoto2", _FOCUS})


class ScannerViewModel:
    """Convert domain events into controls and text consumable by any UI."""

    def __init__(
        self,
        runner: ApplicationCommandRunner,
        bridge: UiEventBridge,
        *,
        show_program_output: bool = True,
    ) -> None:
        self.runner = runner
        self.show_program_output = show_program_output
        self.bridge = bridge
        self.state = ScannerViewState()
        self._warnings: dict[str | None, str] = {}
        self._picture_count = 0

    def dispatch(self, command: ApplicationCommand) -> Future[Any]:
        save = partial(self._save_settings, self.state)
        return self._started(self.runner.submit(command, before=save))

    def _started(self, future: Future[Any]) -> Future[Any]:
        self.state = replace(self.state, busy=True, error=None)
        return future

    def poll(self) -> ScannerViewState:
        for event in self.bridge.drain():
            self._apply(event)
        self.state = replace(self.state, busy=self.runner.busy)
        return self.state

    def step_setting(self, side: str, setting: str, step: int) -> bool:
        """Choose the value `step` places further, if there is one.

        The screen shows the choice at once. The next operation saves and applies it, so a
        series of steps does not wait for the scan disk.
        """
        value = self.state.setting_after(side, setting, step)
        if value is None:
            return False
        self.state = replace(self.state, error=None, **{f"{side}_{setting}": value})
        return True

    def save_settings(self) -> None:
        """Save the choices of zoom and shutter that no operation has followed."""
        self._save_settings(self.state)

    def _save_settings(self, state: ScannerViewState) -> None:
        for side in ("even", "odd"):
            identifier = state.adjustable_camera(side)
            if identifier is not None:
                self.runner.application.configure_camera(
                    identifier,
                    zoom=getattr(state, f"{side}_zoom"),
                    shutter=getattr(state, f"{side}_shutter"),
                )

    def test_capture(self, identifier: str) -> Future[Any]:
        return self._started(
            self.runner.submit_action(
                "test_capture",
                lambda: self.runner.application.test_capture(identifier),
                before=partial(self._save_settings, self.state),
            )
        )

    def request_detail(
        self, centre_x: float, centre_y: float, size: tuple[int, int]
    ) -> Future[Any]:
        """Ask for unscaled windows of the pictures, of the size of their place on the screen."""
        return self._started(
            self.runner.submit_action(
                "inspect_detail",
                lambda: self.runner.application.inspect_detail(centre_x, centre_y, size),
            )
        )

    def zoom_preview(self, factor: float) -> ScannerViewState:
        self.state = replace(self.state, viewport=self.state.viewport.zoomed(factor))
        return self.state

    def pan_preview(self, delta_x: float, delta_y: float) -> ScannerViewState:
        self.state = replace(self.state, viewport=self.state.viewport.panned(delta_x, delta_y))
        return self.state

    def enlarge_preview(self, x: float, y: float) -> ScannerViewState:
        """Show the original pixels around a spot, given from -1.0 to 1.0 over the page."""
        self.state = replace(
            self.state,
            viewport=PreviewViewport().zoomed(1.25).panned(x, y),
            even_detail=None,
            odd_detail=None,
        )
        return self.state

    def drag_preview(
        self, delta_x: float, delta_y: float, place: tuple[float, float]
    ) -> ScannerViewState:
        """Move the enlarged pages by a number of pixels, as a finger does."""
        detail = self.state.even_detail or self.state.odd_detail
        if self.state.enlarged and detail is not None and detail.page_size is not None:
            width, height = detail.page_size
            viewport = self.state.viewport.within(detail.page_size, place)
            viewport = viewport.panned(-2 * delta_x / width, -2 * delta_y / height)
            self.state = replace(self.state, viewport=viewport.within(detail.page_size, place))
        return self.state

    def close(self) -> ScannerViewState:
        """Ask the UI to end the program."""
        self.state = replace(self.state, closing=True)
        return self.state

    def reset_preview(self) -> ScannerViewState:
        self.state = replace(
            self.state,
            viewport=PreviewViewport(),
            even_detail=None,
            odd_detail=None,
        )
        return self.state

    def _apply(self, event: ApplicationEvent) -> None:
        state = self.state
        if event.kind is EventKind.HARDWARE_WARNING:
            component = _optional_string(event.details.get("component"))
            state = replace(state, warning=self._warning_with(component, event.message))
        elif event.kind is EventKind.STORAGE_STATUS:
            # A start may meet other media and other cameras than the one before it.
            state = ScannerViewState(
                screen=UiScreen.STORAGE,
                status=event.message,
                error=_optional_string(event.details.get("error")),
                warning=state.warning,
            )
        elif event.kind is EventKind.STORAGE_EXCHANGED:
            # Only a new start reads the page numbers and the settings of the other media.
            state = ScannerViewState(
                screen=UiScreen.STORAGE_EXCHANGED,
                status=event.message,
                warning=state.warning,
                can_initialize=True,
            )
        elif event.kind is EventKind.DISCOVERY_STARTED:
            # What an earlier search reported about the cameras no longer holds. The most
            # recent of the other warnings takes its place.
            for component in _CAMERA_COMPONENTS:
                self._warnings.pop(component, None)
            # A search that is made again is for the cameras of the session on the screen.
            before = (
                state
                if event.details.get("again") is True
                else ScannerViewState(screen=UiScreen.START, update_version=state.update_version)
            )
            state = replace(
                before,
                status=event.message,
                warning=next(reversed(self._warnings.values()), None),
            )
        elif event.kind is EventKind.CAMERAS_ASSIGNED:
            state = replace(
                state,
                status=event.message,
                even_camera=_optional_string(event.details.get("even_camera")),
                odd_camera=_optional_string(event.details.get("odd_camera")),
                even_backend=_optional_string(event.details.get("even_backend")),
                odd_backend=_optional_string(event.details.get("odd_backend")),
                even_zoom=_optional_string(event.details.get("even_zoom")) or "5",
                odd_zoom=_optional_string(event.details.get("odd_zoom")) or "5",
                even_shutter=_optional_string(event.details.get("even_shutter")) or "1/15",
                odd_shutter=_optional_string(event.details.get("odd_shutter")) or "1/15",
                even_test_preview=self._picture(event.details.get("even_test_preview")),
                odd_test_preview=self._picture(event.details.get("odd_test_preview")),
                even_detail=None,
                odd_detail=None,
                next_even_page=_optional_int(
                    event.details.get("next_even_page"), state.next_even_page
                ),
            )
        elif event.kind is EventKind.CAMERA_SETTINGS_CHANGED:
            identifier = _optional_string(event.details.get("identifier"))
            zoom = _optional_string(event.details.get("zoom"))
            shutter = _optional_string(event.details.get("shutter"))
            changes = {"status": event.message, "error": None}
            if identifier == state.even_camera:
                changes.update(even_zoom=zoom or state.even_zoom)
                changes.update(even_shutter=shutter or state.even_shutter)
            elif identifier == state.odd_camera:
                changes.update(odd_zoom=zoom or state.odd_zoom)
                changes.update(odd_shutter=shutter or state.odd_shutter)
            state = replace(state, **changes)
        elif event.kind is EventKind.TEST_CAPTURE_SUCCEEDED:
            side = _optional_string(event.details.get("side"))
            preview = self._picture(event.details.get("preview"))
            state = replace(state, even_detail=None, odd_detail=None)
            if side == "even":
                state = replace(state, status=event.message, even_test_preview=preview)
            elif side == "odd":
                state = replace(state, status=event.message, odd_test_preview=preview)
        elif event.kind is EventKind.DEBUG_LOG_SAVED:
            state = replace(state, status=event.message)
        elif event.kind is EventKind.OPERATION_STARTED:
            state = replace(state, status=event.message, error=None)
        elif event.kind is EventKind.STATE_CHANGED:
            scanner_state = _optional_string(event.details.get("state")) or "unknown"
            if scanner_state == "complete":
                state = _without_the_book(state)
            else:
                state = replace(
                    state,
                    next_even_page=_optional_int(
                        event.details.get("next_even_page"), state.next_even_page
                    ),
                )
            shown = state.screen
            state = replace(
                state,
                status=event.message,
                scanner_state=scanner_state,
                can_keep_focus=event.details.get("can_keep_focus") is True,
                warning=self._warning_with(_FOCUS, _focus_warning(event.details.get("unfocused"))),
            )
            state = _with_controls(state)
            if shown is UiScreen.PREPARATION and state.screen is not shown:
                # What was enlarged are the test shots. The first pages are shown whole.
                state = replace(
                    state, viewport=PreviewViewport(), even_detail=None, odd_detail=None
                )
        elif event.kind is EventKind.CAPTURE_SUCCEEDED:
            state = replace(
                state,
                status=event.message,
                last_even_page=_optional_int(event.details.get("even_page"), 0),
                last_odd_page=_optional_int(event.details.get("odd_page"), 1),
                even_preview=self._picture(event.details.get("even_preview")),
                odd_preview=self._picture(event.details.get("odd_preview")),
                even_detail=None,
                odd_detail=None,
            )
            state = _with_controls(state)
        elif event.kind is EventKind.UPDATE_AVAILABLE:
            state = replace(
                state,
                status=event.message,
                update_version=_optional_string(event.details.get("version")),
            )
        elif event.kind is EventKind.UPDATE_APPLIED:
            # Only a new start runs the installed version.
            state = replace(state, status=event.message, update_version=None, closing=True)
        elif event.kind is EventKind.DETAIL_READY:
            state = replace(
                state,
                even_detail=self._detail(event, "even"),
                odd_detail=self._detail(event, "odd"),
            )
        elif event.kind is EventKind.OPERATION_FAILED:
            error = _optional_string(event.details.get("error")) or event.message
            output = _optional_string(event.details.get("program_output"))
            if output and self.show_program_output:
                error += "\n" + shorten(output, PROGRAM_OUTPUT_LENGTH, placeholder=" ...")
            state = replace(state, status=event.message, error=error)
            if event.details.get("operation") == ApplicationCommand.INITIALIZE.value:
                state = replace(state, screen=UiScreen.START_FAILED, can_initialize=True)
        self.state = state

    def _warning_with(self, component: str | None, message: str | None) -> str | None:
        """The warning to show when this one takes the place of the last of its component."""
        self._warnings.pop(component, None)
        if message is not None:
            self._warnings[component] = message
        return next(reversed(self._warnings.values()), None)

    def _picture(self, value: JsonValue) -> Picture | None:
        path = _optional_string(value)
        if path is None:
            return None
        self._picture_count += 1
        return Picture(path, self._picture_count)

    def _detail(self, event: ApplicationEvent, side: str) -> Picture | None:
        picture = self._picture(event.details.get(f"{side}_detail"))
        page_size = _numbers(event.details.get(f"{side}_detail_page_size"))
        centre = _numbers(event.details.get(f"{side}_detail_centre"))
        if picture is None or page_size is None or centre is None:
            return picture
        return replace(picture, page_size=(int(page_size[0]), int(page_size[1])), centre=centre)


def _without_the_book(state: ScannerViewState) -> ScannerViewState:
    """What is left after a finished book: the cameras, which can still be turned off."""
    return ScannerViewState(
        even_camera=state.even_camera,
        odd_camera=state.odd_camera,
        even_backend=state.even_backend,
        odd_backend=state.odd_backend,
        warning=state.warning,
    )


def _numbers(value: JsonValue) -> tuple[float, float] | None:
    if not isinstance(value, list) or len(value) != 2:
        return None
    first, second = value
    if not isinstance(first, int | float) or not isinstance(second, int | float):
        return None
    return first, second


def _focus_warning(sides: JsonValue) -> str | None:
    """What to do when cameras could not focus. The sides are those of the event."""
    if not isinstance(sides, list) or not sides:
        return None
    cameras = (
        f"The {sides[0]} camera could not focus." if len(sides) == 1 else "No camera could focus."
    )
    return f"{cameras} Place text pages against the platen and focus again."


def _with_controls(state: ScannerViewState) -> ScannerViewState:
    ready = state.scanner_state == "ready"
    with_chdk = "chdk" in (state.even_backend, state.odd_backend)
    screen = {
        "new": UiScreen.PREPARATION,
        "preparing": UiScreen.PREPARATION,
        "ready_to_focus": (
            UiScreen.FOCUS_CHOICE if state.can_keep_focus else UiScreen.FOCUS_CONFIRMATION
        ),
        "focusing": UiScreen.FOCUS_CONFIRMATION,
        "ready": UiScreen.CAPTURE,
        "capturing": UiScreen.CAPTURE,
        "capture_failed": UiScreen.ERROR,
        "failed": UiScreen.ERROR,
        "complete": UiScreen.COMPLETE,
    }.get(state.scanner_state, UiScreen.START)
    return replace(
        state,
        screen=screen,
        can_initialize=state.scanner_state == "complete",
        can_test_cameras=state.scanner_state == "new" and with_chdk,
        can_prepare=state.scanner_state == "new",
        can_focus=state.scanner_state == "ready_to_focus",
        # 1.5 kept capture off the failure screen so a pedal press could not
        # silently consume a page pair while an error was displayed.
        can_capture=ready,
        can_dismiss_failure=state.scanner_state == "capture_failed",
        can_rescan=ready and state.last_even_page is not None,
        can_recover=state.scanner_state in {"failed", "capture_failed"},
        can_swap=state.scanner_state in {"new", "ready_to_focus"},
        can_finish=state.scanner_state
        in {"new", "ready_to_focus", "ready", "capture_failed", "failed"},
        can_apply_update=state.update_version is not None and state.scanner_state == "new",
        can_turn_off_cameras=state.scanner_state in {"new", "complete"} and with_chdk,
        can_save_debug_logs=state.scanner_state in {"failed", "capture_failed"} and with_chdk,
    )


def _optional_string(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None


def _optional_int(value: JsonValue, default: int | None) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else default
