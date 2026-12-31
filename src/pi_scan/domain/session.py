"""Scanner-level camera assignment and workflow state transitions."""

from collections.abc import Callable, Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pi_scan.cameras.base import Camera

from .capture import CaptureCoordinator, CapturePairResult
from .configuration import CameraSide, ScannerConfiguration
from .numbering import is_taken, next_even_page


class SessionCamera(Camera, Protocol):
    """Camera operations required by the scanner session."""

    @property
    def holds_focus(self) -> bool:
        """Whether the lens still stands as autofocus_and_lock left it."""
        ...

    def continue_from(self, earlier: "SessionCamera") -> None:
        """Take over the focus from the object that stood for this camera before."""
        ...

    def probe(self) -> None: ...

    def prepare(self) -> object: ...

    def autofocus_and_lock(self) -> bool:
        """Focus once and hold that focus. Returns whether the camera could focus."""
        ...


class SessionState(StrEnum):
    NEW = "new"
    PREPARING = "preparing"
    READY_TO_FOCUS = "ready_to_focus"
    FOCUSING = "focusing"
    READY = "ready"
    CAPTURING = "capturing"
    CAPTURE_FAILED = "capture_failed"
    FAILED = "failed"
    COMPLETE = "complete"


class CameraAssignmentError(ValueError):
    """Exactly two distinct cameras could not be assigned safely."""


class InvalidSessionTransition(RuntimeError):
    """An operation was requested from an incompatible session state."""


class SessionOperationError(RuntimeError):
    """A scanner operation failed on one or both camera sides."""

    def __init__(self, operation: str, failures: dict[CameraSide, Exception]) -> None:
        reasons = ", ".join(
            f"{side.value} ({str(failures[side]) or type(failures[side]).__name__})"
            for side in sorted(failures)
        )
        super().__init__(f"{operation.replace('_', ' ')} failed on: {reasons}")
        self.operation = operation
        self.failures = failures


class CameraNotFound(RuntimeError):
    """A camera of the session is switched off, disconnected or still starting."""


@dataclass(frozen=True, slots=True)
class CameraPair:
    even: SessionCamera
    odd: SessionCamera

    def for_side(self, side: CameraSide) -> SessionCamera:
        return self.even if side is CameraSide.EVEN else self.odd

    def swapped(self) -> "CameraPair":
        return CameraPair(even=self.odd, odd=self.even)

    def by_side(self, sides: Iterable[CameraSide]) -> dict[CameraSide, SessionCamera]:
        return {side: self.for_side(side) for side in sides}

    def found_among(
        self, cameras: Iterable[SessionCamera], sides: Collection[CameraSide]
    ) -> tuple["CameraPair", dict[CameraSide, Exception]]:
        """The same cameras, with those of the given sides as a new search found them.

        A camera that was switched off or unplugged comes back with another address, which
        only the object of the new search has. The sides that the search misses are named
        with the reason, and their cameras stay as they are.
        """
        found = {camera.identity: camera for camera in cameras}
        again = {
            side: found[camera.identity]
            for side, camera in self.by_side(sides).items()
            if camera.identity in found
        }
        missing: dict[CameraSide, Exception] = {
            side: CameraNotFound("camera not found") for side in sides if side not in again
        }
        pair = CameraPair(
            even=again.get(CameraSide.EVEN, self.even), odd=again.get(CameraSide.ODD, self.odd)
        )
        return pair, missing

    def continue_from(self, earlier: "CameraPair") -> None:
        """Let each camera go on with the focus that it has held since the book before."""
        known = {camera.identity.identifier: camera for camera in (earlier.even, earlier.odd)}
        for camera in (self.even, self.odd):
            before = known.get(camera.identity.identifier)
            if before is not None:
                camera.continue_from(before)


@dataclass(frozen=True, slots=True)
class CameraSetup:
    """The cameras of a book, their sides and their settings, for the book after it."""

    cameras: CameraPair
    configuration: ScannerConfiguration


def assign_camera_pair(
    cameras: list[SessionCamera],
    configuration: ScannerConfiguration,
    *,
    earlier: ScannerConfiguration | None = None,
) -> CameraPair:
    """Assign two cameras to the sides that the configuration names.

    When it names neither of them, they keep the sides of the book before.
    """
    if len(cameras) != 2:
        raise CameraAssignmentError(f"expected exactly two cameras, found {len(cameras)}")
    identifiers = [camera.identity.identifier for camera in cameras]
    if len(set(identifiers)) != 2:
        raise CameraAssignmentError("camera identifiers must be distinct")
    if earlier is not None and all(
        configuration.camera(identifier).position is None for identifier in identifiers
    ):
        configuration = earlier

    assigned: dict[CameraSide, SessionCamera] = {}
    unassigned: list[SessionCamera] = []
    for camera in cameras:
        side = configuration.camera(camera.identity.identifier).position
        if side is None:
            unassigned.append(camera)
        elif side in assigned:
            raise CameraAssignmentError(f"multiple cameras are configured as {side.value}")
        else:
            assigned[side] = camera

    missing = [side for side in (CameraSide.ODD, CameraSide.EVEN) if side not in assigned]
    for side, camera in zip(missing, unassigned, strict=True):
        assigned[side] = camera
    return CameraPair(even=assigned[CameraSide.EVEN], odd=assigned[CameraSide.ODD])


def failures_of(
    action: Callable[[SessionCamera], object], cameras: Mapping[CameraSide, SessionCamera]
) -> dict[CameraSide, Exception]:
    """Do something with all these cameras at the same time, and tell which of them failed."""
    failures: dict[CameraSide, Exception] = {}
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="pi-scan-camera") as executor:
        futures = {executor.submit(action, camera): side for side, camera in cameras.items()}
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as error:
                failures[futures[future]] = error
    return failures


class ScannerSession:
    """Coordinate the two cameras without depending on a UI framework."""

    def __init__(
        self,
        cameras: CameraPair,
        image_directory: Path,
        *,
        first_even_page: int | None = None,
    ) -> None:
        self.cameras = cameras
        self.image_directory = image_directory
        self.next_even_page = (
            next_even_page(image_directory) if first_even_page is None else first_even_page
        )
        if self.next_even_page < 0 or self.next_even_page % 2:
            raise ValueError("first_even_page must be a non-negative even number")
        self.state = SessionState.NEW
        self.last_capture: CapturePairResult | None = None
        self.last_error: Exception | None = None
        self._coordinator = CaptureCoordinator(cameras.even, cameras.odd)
        self._unfocused: list[SessionCamera] = []

    def replace_cameras(self, cameras: CameraPair) -> None:
        """Go on with the cameras as a new search found them.

        One that was switched off has lost its zoom and its focus, so the preparation must
        still follow.
        """
        self._require_state(SessionState.NEW, SessionState.FAILED)
        self._use(cameras)

    def begin_restart(self) -> None:
        """Cameras that restart have to be prepared again before they can focus."""
        self._require_state(SessionState.READY_TO_FOCUS)
        self._unfocused = []
        self.state = SessionState.NEW

    def prepare(self) -> None:
        """Make both cameras ready to focus. One that holds its focus stays as it is."""
        self._prepare(leave_focused=True)

    def _prepare(self, *, leave_focused: bool) -> None:
        def prepare_camera(camera: SessionCamera) -> None:
            if not (leave_focused and camera.holds_focus):
                camera.prepare()

        self._require_state(SessionState.NEW, SessionState.FAILED)
        self._unfocused = []
        self.state = SessionState.PREPARING
        try:
            self._run_both("prepare", prepare_camera)
        except SessionOperationError as error:
            self.last_error = error
            self.state = SessionState.FAILED
            raise
        self.last_error = None
        self.state = SessionState.READY_TO_FOCUS

    @property
    def can_keep_focus(self) -> bool:
        """Whether both cameras hold a focus that the book can be scanned with."""
        return self.state is SessionState.READY_TO_FOCUS and all(
            camera.holds_focus for camera in (self.cameras.even, self.cameras.odd)
        )

    @property
    def unfocused(self) -> tuple[CameraSide, ...]:
        """The sides that could not focus, until they focus again or their focus is kept."""
        if self.state is not SessionState.READY_TO_FOCUS:
            return ()
        return tuple(
            side
            for side, camera in self.cameras.by_side(CameraSide).items()
            if camera in self._unfocused
        )

    def keep_focus(self) -> None:
        """Scan with the focus that the cameras hold, as `Next` did in Pi Scan 1.5."""
        self._require_state(SessionState.READY_TO_FOCUS)
        if not self.can_keep_focus:
            raise InvalidSessionTransition("the cameras do not hold a focus to keep")
        self.state = SessionState.READY

    def focus(self) -> None:
        """Focus both cameras.

        When one could not focus, the choice remains to focus again or to keep the focus.
        """

        def focus_camera(camera: SessionCamera) -> None:
            if not camera.autofocus_and_lock():
                self._unfocused.append(camera)

        self._require_state(SessionState.READY_TO_FOCUS)
        self._unfocused = []
        self.state = SessionState.FOCUSING
        try:
            self._run_both("focus", focus_camera)
        except SessionOperationError as error:
            self.last_error = error
            self.state = SessionState.FAILED
            raise
        self.last_error = None
        self.state = SessionState.READY_TO_FOCUS if self._unfocused else SessionState.READY

    def capture(self, photographed: Callable[[], None] | None = None) -> CapturePairResult:
        self._require_state(SessionState.READY, SessionState.CAPTURE_FAILED)
        self.state = SessionState.CAPTURING
        try:
            result = self._coordinator.capture_pair(
                self.image_directory, self._free_even_page(), photographed=photographed
            )
        except Exception as error:
            self.last_error = error
            self.state = SessionState.CAPTURE_FAILED
            raise
        self.last_capture = result
        self.next_even_page = result.even_page + 2
        self.last_error = None
        self.state = SessionState.READY
        return result

    def dismiss_failure(self) -> None:
        """Acknowledge a failed capture without touching the cameras.

        Pi Scan 1.5 put a failed capture on its own screen whose only action
        returned to scanning, leaving the prepared and focused cameras alone.
        Recovery, which re-prepares and refocuses, stayed a separate choice.
        """
        self._require_state(SessionState.CAPTURE_FAILED)
        self.last_error = None
        self.state = SessionState.READY

    def recover(self, cameras: CameraPair) -> None:
        """Go on after a failure with the cameras as a new search found them.

        Both are prepared and refocused. The book continues at the same page.
        """
        self.ensure_can_recover()
        self._use(cameras)
        self.state = SessionState.NEW
        self._prepare(leave_focused=False)
        self.focus()

    def ensure_can_recover(self) -> None:
        """Validate that there is a failure to recover from without changing the state."""
        self._require_state(SessionState.FAILED, SessionState.CAPTURE_FAILED)

    def finish(self) -> None:
        """Close the workflow so no further camera operations can start."""
        self.ensure_can_finish()
        self.state = SessionState.COMPLETE

    def ensure_can_finish(self) -> None:
        """Validate that the workflow may finish without changing its state."""
        self._require_state(
            SessionState.NEW,
            SessionState.READY_TO_FOCUS,
            SessionState.READY,
            SessionState.CAPTURE_FAILED,
            SessionState.FAILED,
        )

    def switch_sides(self) -> CameraPair:
        """Swap page roles before focus and rebuild the capture coordinator."""
        self._require_state(SessionState.NEW, SessionState.READY_TO_FOCUS)
        self._use(self.cameras.swapped())
        return self.cameras

    def rescan(self, photographed: Callable[[], None] | None = None) -> CapturePairResult:
        self._require_state(SessionState.READY, SessionState.CAPTURE_FAILED)
        if self.last_capture is None:
            raise InvalidSessionTransition("cannot rescan before a successful capture")
        self.state = SessionState.CAPTURING
        try:
            result = self._coordinator.capture_pair(
                self.image_directory, self.last_capture.even_page, photographed=photographed
            )
        except Exception as error:
            self.last_error = error
            self.state = SessionState.CAPTURE_FAILED
            raise
        self.last_capture = result
        self.last_error = None
        self.state = SessionState.READY
        return result

    def _use(self, cameras: CameraPair) -> None:
        self.cameras = cameras
        self._coordinator = CaptureCoordinator(cameras.even, cameras.odd)

    def _free_even_page(self) -> int:
        """The next page, after any pages that came onto the scan disk since the start."""
        if any(
            is_taken(self.image_directory, page)
            for page in (self.next_even_page, self.next_even_page + 1)
        ):
            return next_even_page(self.image_directory)
        return self.next_even_page

    def _require_state(self, *allowed: SessionState) -> None:
        if self.state not in allowed:
            expected = ", ".join(state.value for state in allowed)
            raise InvalidSessionTransition(
                f"operation requires state {expected}; current state is {self.state.value}"
            )

    def _run_both(self, operation: str, action: Callable[[SessionCamera], object]) -> None:
        failures = failures_of(action, self.cameras.by_side(CameraSide))
        if failures:
            raise SessionOperationError(operation, failures)
