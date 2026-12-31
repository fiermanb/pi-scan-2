"""Application service joining discovery, configuration, and scanner sessions."""

from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from typing import cast

from pi_scan.cameras.chdk import (
    ChdkCamera,
    ChdkCaptureSettings,
    ChdkDevice,
    ChdkPtpTransport,
    capture_settings_from_legacy,
    discover,
)
from pi_scan.domain.capture import CapturePairError, CapturePairResult
from pi_scan.domain.configuration import (
    CameraConfiguration,
    CameraSide,
    ScannerConfiguration,
    load_legacy_configuration,
    save_legacy_configuration,
)
from pi_scan.domain.session import (
    CameraNotFound,
    CameraPair,
    CameraSetup,
    ScannerSession,
    SessionCamera,
    SessionOperationError,
    assign_camera_pair,
    failures_of,
)
from pi_scan.events import ApplicationEvent, EventKind, JsonValue, program_output
from pi_scan.preview import PreviewError, PreviewGenerator, PreviewImage
from pi_scan.sides import SavedSides

type EventSink = Callable[[ApplicationEvent], None]
type DeviceDiscovery = Callable[[ChdkPtpTransport], Sequence[ChdkDevice]]
type CameraFactory = Callable[[ChdkDevice, ChdkPtpTransport, ChdkCaptureSettings], SessionCamera]
type SessionCameraDiscovery = Callable[[ScannerConfiguration], Sequence[SessionCamera]]


_AUDIBLE_FAILURES = frozenset({"prepare", "keep_focus", "focus", "capture", "rescan", "recover"})


# A camera leaves the bus about one second after the command, and is back after about five.
_RESTART_DEADLINE_SECONDS = 25.0
_RESTART_INTERVAL_SECONDS = 1.0


def _ignore_event(event: ApplicationEvent) -> None:
    del event


def _in_words(operation: str) -> str:
    """The name of an operation in a message for the operator."""
    return operation.replace("_", " ").capitalize()


def _photograph(prefix: str, preview: PreviewImage) -> dict[str, JsonValue]:
    """What the screen needs to enlarge a picture."""
    return {
        f"{prefix}photograph": str(preview.photograph),
        f"{prefix}page_size": [*preview.page_size],
    }


def _chdk_cameras(pair: CameraPair) -> dict[CameraSide, ChdkCamera]:
    return {
        side: camera
        for side, camera in pair.by_side(CameraSide).items()
        if isinstance(camera, ChdkCamera)
    }


def _make_chdk_camera(
    device: ChdkDevice,
    transport: ChdkPtpTransport,
    settings: ChdkCaptureSettings,
) -> SessionCamera:
    return ChdkCamera(device, transport, settings=settings)


class PiScanApplication:
    """Synchronous use-case API designed to be called by a UI worker."""

    def __init__(
        self,
        transport: ChdkPtpTransport,
        image_directory: Path,
        configuration: ScannerConfiguration,
        *,
        event_sink: EventSink = _ignore_event,
        device_discovery: DeviceDiscovery = discover,
        camera_factory: CameraFactory = _make_chdk_camera,
        session_camera_discovery: SessionCameraDiscovery | None = None,
        configuration_path: Path | None = None,
        before_capture: Callable[[], None] | None = None,
        diagnostics_directory: Path | None = None,
        preview_generator: PreviewGenerator | None = None,
        earlier: CameraSetup | None = None,
        saved_sides: SavedSides | None = None,
    ) -> None:
        self.transport = transport
        self.image_directory = image_directory
        self.configuration = configuration
        self.event_sink = event_sink
        self.device_discovery = device_discovery
        self.camera_factory = camera_factory
        self.session_camera_discovery = session_camera_discovery
        self.configuration_path = configuration_path
        self.before_capture = before_capture or (lambda: None)
        self.diagnostics_directory = diagnostics_directory
        self.preview_generator = preview_generator or PreviewGenerator()
        self.earlier = earlier
        self.saved_sides = saved_sides
        self.session: ScannerSession | None = None
        self._test_previews: dict[str, PreviewImage] = {}

    @classmethod
    def from_legacy_paths(
        cls,
        transport: ChdkPtpTransport,
        image_directory: Path,
        configuration_path: Path,
        *,
        event_sink: EventSink = _ignore_event,
        device_discovery: DeviceDiscovery = discover,
        camera_factory: CameraFactory = _make_chdk_camera,
        session_camera_discovery: SessionCameraDiscovery | None = None,
        before_capture: Callable[[], None] | None = None,
        diagnostics_directory: Path | None = None,
        preview_generator: PreviewGenerator | None = None,
    ) -> "PiScanApplication":
        configuration = (
            load_legacy_configuration(configuration_path)
            if configuration_path.exists()
            else ScannerConfiguration({})
        )
        return cls(
            transport,
            image_directory,
            configuration,
            event_sink=event_sink,
            device_discovery=device_discovery,
            camera_factory=camera_factory,
            session_camera_discovery=session_camera_discovery,
            configuration_path=configuration_path,
            before_capture=before_capture,
            diagnostics_directory=diagnostics_directory,
            preview_generator=preview_generator,
        )

    @property
    def setup(self) -> CameraSetup | None:
        """The cameras as they are used now, which the next book goes on with."""
        if self.session is None:
            return self.earlier
        cameras = self.session.cameras
        return CameraSetup(cameras, self._configuration_with_sides(cameras))

    def _configuration_with_sides(self, cameras: CameraPair) -> ScannerConfiguration:
        return self.configuration.with_camera_positions(
            even_identifier=cameras.even.identity.identifier,
            odd_identifier=cameras.odd.identity.identifier,
        )

    def initialize(self) -> ScannerSession:
        earlier = self.setup
        try:
            cameras = self._search_cameras()
            self._use_saved_sides(cameras)
            pair = assign_camera_pair(
                cameras,
                self.configuration,
                earlier=None if earlier is None else earlier.configuration,
            )
            if earlier is not None:
                pair.continue_from(earlier.cameras)
            self.session = ScannerSession(pair, self.image_directory)
            self._test_previews = {}
        except Exception as error:
            self._emit_failure("initialize", error)
            raise

        self._emit(
            EventKind.CAMERAS_ASSIGNED,
            "Two cameras assigned",
            {
                "even_camera": pair.even.identity.identifier,
                "odd_camera": pair.odd.identity.identifier,
                "even_backend": pair.even.identity.backend,
                "odd_backend": pair.odd.identity.backend,
                "even_zoom": self.configuration.camera(pair.even.identity.identifier).zoom,
                "odd_zoom": self.configuration.camera(pair.odd.identity.identifier).zoom,
                "even_shutter": self.configuration.camera(pair.even.identity.identifier).shutter,
                "odd_shutter": self.configuration.camera(pair.odd.identity.identifier).shutter,
                "next_even_page": self.session.next_even_page,
            },
        )
        self._emit_state()
        return self.session

    def _use_saved_sides(self, cameras: Collection[SessionCamera]) -> None:
        """Give the cameras the sides that the scanner remembers for exactly these two."""
        if self.saved_sides is None:
            return
        try:
            sides = self.saved_sides.load()
        except (OSError, ValueError) as error:
            self._warn_about_sides("read", error)
            return
        if sides is not None and set(sides.values()) == {
            camera.identity.identifier for camera in cameras
        }:
            self.configuration = self.configuration.with_camera_positions(
                even_identifier=sides[CameraSide.EVEN],
                odd_identifier=sides[CameraSide.ODD],
            )

    def _remember_sides(self, cameras: CameraPair) -> None:
        """Keep the sides for every start after this one. Scanning goes on without it."""
        if self.saved_sides is None:
            return
        sides = {
            side: camera.identity.identifier for side, camera in cameras.by_side(CameraSide).items()
        }
        try:
            known = self.saved_sides.load()
        except (OSError, ValueError):
            known = None
        if known == sides:
            return
        try:
            self.saved_sides.save(sides)
        except OSError as error:
            self._warn_about_sides("saved", error)

    def _warn_about_sides(self, what: str, error: Exception) -> None:
        self._emit(
            EventKind.HARDWARE_WARNING,
            f"The sides of the cameras could not be {what} on this scanner: {error}",
            {"component": "sides", "error_type": type(error).__name__, "error": str(error)},
        )

    def _search_cameras(self, *, again: bool = False) -> list[SessionCamera]:
        """The cameras that are connected now, with the settings that are in use now.

        A search is made again for the cameras of a session, which goes on after it.
        """
        self._emit(EventKind.DISCOVERY_STARTED, "Searching for cameras", {"again": again})
        if self.session_camera_discovery is not None:
            return list(self.session_camera_discovery(self.configuration))
        return [
            self.camera_factory(
                device,
                self.transport,
                capture_settings_from_legacy(self.configuration.camera(device.identity.identifier)),
            )
            for device in self.device_discovery(self.transport)
        ]

    def _reach(
        self, operation: str, sides: Collection[CameraSide]
    ) -> tuple[CameraPair, dict[CameraSide, Exception]]:
        """Look for the cameras of these sides again when one of them does not answer.

        One that was switched off and on has another address. Returns the cameras to use,
        and the sides that have none with the reason. The session itself does not change.
        """
        pair = self._require_session().cameras
        silent = failures_of(lambda camera: camera.probe(), pair.by_side(sides))
        if not silent:
            return pair, silent
        try:
            pair, missing = pair.found_among(self._search_cameras(again=True), silent)
        except Exception as error:
            return pair, dict.fromkeys(silent, error)
        found = [side for side in silent if side not in missing]
        if found:
            self._emit(
                EventKind.OPERATION_STARTED,
                "Both cameras found"
                if len(found) == 2
                else f"{found[0].value.capitalize()} camera found",
                {"operation": operation},
            )
        return pair, missing

    def prepare(self) -> None:
        self._operation("prepare", self._prepare)

    def _prepare(self, session: ScannerSession) -> None:
        """Make both cameras ready to focus.

        While a camera is missing, neither is prepared, and this can be asked for again.
        """
        self._save_setup(session.cameras)
        self._remember_sides(session.cameras)
        cameras, missing = self._reach("prepare", tuple(CameraSide))
        session.replace_cameras(cameras)
        if missing:
            raise SessionOperationError("prepare", missing)
        session.prepare()

    def _save_setup(self, cameras: CameraPair) -> None:
        """Keep the sides and the settings of the cameras with the pages, as 1.5 did.

        A new start with the same scan media then continues the book as it began.
        """
        self.configuration = self._configuration_with_sides(cameras)
        path = self.configuration_path
        if path is None:
            return
        used = {
            camera.identity.identifier: self.configuration.camera(camera.identity.identifier)
            for camera in (cameras.even, cameras.odd)
        }
        saved = load_legacy_configuration(path).cameras if path.exists() else {}
        if not used.items() <= saved.items():
            save_legacy_configuration(path, self.configuration)

    def keep_focus(self) -> None:
        self._operation("keep_focus", lambda session: session.keep_focus())

    def focus(self) -> None:
        self._operation("focus", lambda session: session.focus())

    def restart_cameras(self) -> None:
        self._operation("restart_cameras", self._restart_cameras)

    def _restart_cameras(self, session: ScannerSession) -> None:
        """Restart the CHDK cameras and prepare them again.

        When one does not come back, the session waits for the preparation, which looks for
        the cameras again.
        """
        session.begin_restart()
        before = _chdk_cameras(session.cameras)
        failures = failures_of(lambda camera: cast(ChdkCamera, camera).restart(), before)
        restarted = [side for side in before if side not in failures]
        waiting = restarted
        deadline = monotonic() + _RESTART_DEADLINE_SECONDS
        while waiting and monotonic() < deadline:
            sleep(_RESTART_INTERVAL_SECONDS)
            # While a camera starts, the search can miss it or fail on it.
            with suppress(Exception):
                pair, _missing = session.cameras.found_among(
                    self._search_cameras(again=True), restarted
                )
                found = _chdk_cameras(pair)
                waiting = [
                    side
                    for side in restarted
                    if found[side].device.connection == before[side].device.connection
                ]
                if not waiting:
                    session.replace_cameras(pair)
        failures |= {
            side: CameraNotFound("camera did not come back; switch it off and on")
            for side in waiting
        }
        if failures:
            raise SessionOperationError("restart_cameras", failures)
        session.prepare()

    def dismiss_failure(self) -> None:
        self._operation("dismiss_failure", lambda session: session.dismiss_failure())

    def recover(self) -> None:
        self._operation("recover", self._recover)

    def _recover(self, session: ScannerSession) -> None:
        """Go on with both cameras, also after one was switched off or unplugged.

        While a camera is missing, the session stays as it is.
        """
        session.ensure_can_recover()
        cameras, missing = session.cameras.found_among(
            self._search_cameras(again=True), tuple(CameraSide)
        )
        if missing:
            raise SessionOperationError("recover", missing)
        self._emit(
            EventKind.OPERATION_STARTED,
            "Both cameras found; preparing and focusing them",
            {"operation": "recover"},
        )
        session.recover(cameras)

    def finish(self) -> None:
        self._operation("finish", lambda session: session.finish())

    def ensure_can_finish(self) -> None:
        self._require_session().ensure_can_finish()

    def has_settings(
        self, identifier: str, *, zoom: str | None = None, shutter: str | None = None
    ) -> bool:
        """Whether a camera has these settings already, so that there is nothing to change."""
        saved = self.configuration.camera(identifier)
        return zoom in {None, saved.zoom} and shutter in {None, saved.shutter}

    def configure_camera(
        self,
        identifier: str,
        *,
        zoom: str | None = None,
        shutter: str | None = None,
    ) -> CameraConfiguration:
        try:
            session = self._require_session()
            if session.state.value != "new":
                raise RuntimeError("camera settings can only be changed before preparation")
            camera = next(
                (
                    candidate
                    for candidate in (session.cameras.even, session.cameras.odd)
                    if candidate.identity.identifier == identifier
                ),
                None,
            )
            if camera is None:
                raise ValueError(f"unknown camera identifier: {identifier}")
            if camera.identity.backend != "chdk" or not isinstance(camera, ChdkCamera):
                raise RuntimeError(
                    f"camera {identifier} uses {camera.identity.backend}; configure it manually"
                )
            if self.has_settings(identifier, zoom=zoom, shutter=shutter):
                return self.configuration.camera(identifier)
            updated = self.configuration.with_camera_settings(
                identifier,
                zoom=zoom,
                shutter=shutter,
            )
            settings = capture_settings_from_legacy(updated.camera(identifier))
            previous_settings = camera.settings
            camera.configure(settings)
            try:
                if self.configuration_path is not None:
                    save_legacy_configuration(self.configuration_path, updated)
            except Exception:
                camera.configure(previous_settings)
                raise
            self.configuration = updated
        except Exception as error:
            self._emit_failure("configure_camera", error)
            raise
        selected = updated.camera(identifier)
        self._emit(
            EventKind.CAMERA_SETTINGS_CHANGED,
            f"Settings updated for {identifier}",
            {
                "identifier": identifier,
                "zoom": selected.zoom,
                "shutter": selected.shutter,
            },
        )
        return selected

    def test_capture(self, identifier: str) -> Path:
        """Take a test shot with one camera."""
        pair = self._cameras_to_test()
        camera = next(
            (
                candidate
                for candidate in (pair.even, pair.odd)
                if candidate.identity.identifier == identifier
            ),
            None,
        )
        if camera is None:
            raise ValueError(f"unknown camera identifier: {identifier}")
        if camera.identity.backend != "chdk" or not isinstance(camera, ChdkCamera):
            raise RuntimeError(
                f"camera {identifier} uses {camera.identity.backend}; test it manually"
            )
        side = CameraSide.EVEN if pair.even is camera else CameraSide.ODD
        self._take_test_shots((side,))
        return self._test_previews[side.value].path

    def test_cameras(self) -> None:
        """Take a test shot with both cameras at the same time, as Pi Scan 1.5 did."""
        sides = _chdk_cameras(self._cameras_to_test())
        if not sides:
            raise RuntimeError("there is no CHDK camera to test")
        self._take_test_shots(sides)

    def _cameras_to_test(self) -> CameraPair:
        session = self._require_session()
        if session.state.value != "new":
            raise RuntimeError("test shots can only be taken before preparation")
        return session.cameras

    def _take_test_shots(self, sides: Collection[CameraSide]) -> None:
        """Show each shot as soon as it is there. One camera can fail without the other."""
        self._emit(
            EventKind.OPERATION_STARTED, "Test capture started", {"operation": "test_capture"}
        )
        cameras, failures = self._reach("test_capture", sides)
        self._require_session().replace_cameras(cameras)
        with ThreadPoolExecutor(
            max_workers=len(sides), thread_name_prefix="pi-scan-test"
        ) as executor:
            shots = {
                executor.submit(self._test_shot, side, cameras.for_side(side)): side
                for side in sides
                if side not in failures
            }
            for shot in as_completed(shots):
                side = shots[shot]
                try:
                    preview = shot.result()
                except Exception as error:
                    failures[side] = error
                    continue
                self._test_previews[side.value] = preview
                self._emit(
                    EventKind.TEST_CAPTURE_SUCCEEDED,
                    f"Test shot captured for {side.value} camera",
                    {
                        "identifier": cameras.for_side(side).identity.identifier,
                        "side": side.value,
                        "preview": str(preview.path),
                        "width": preview.width,
                        "height": preview.height,
                    }
                    | _photograph("", preview),
                )
        if failures:
            # With one camera the operator knows which one failed.
            error = (
                SessionOperationError("test_capture", failures)
                if len(sides) > 1
                else next(iter(failures.values()))
            )
            self._emit_failure("test_capture", error)
            raise error

    def _test_shot(self, side: CameraSide, camera: SessionCamera) -> PreviewImage:
        self.preview_generator.directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(
            prefix=".pi-scan-test-",
            dir=self.preview_generator.directory,
        ) as directory:
            if not camera.holds_focus:
                camera.prepare()
            files = tuple(camera.capture(Path(directory) / "test"))
            jpeg = next(
                (path for path in files if path.suffix.lower() in {".jpg", ".jpeg"}),
                None,
            )
            if jpeg is None:
                raise RuntimeError("test capture produced no JPEG")
            return self.preview_generator.generate_test(jpeg, side=side.value)

    def save_debug_logs(self) -> tuple[Path, ...]:
        session = self._require_session()
        if self.diagnostics_directory is None:
            raise RuntimeError("no diagnostics directory is configured")
        saved: list[Path] = []
        # A camera that is found again here has no focus. It must not take a page before
        # the recovery, so the session keeps the camera that does not answer.
        cameras, failures = self._reach("debug_log", _chdk_cameras(session.cameras))
        for side, camera in _chdk_cameras(cameras).items():
            if side in failures:
                continue
            try:
                path = camera.download_romlog(self.diagnostics_directory / f"{side.value}-rom.log")
                saved.append(path)
                self._emit(
                    EventKind.DEBUG_LOG_SAVED,
                    f"Camera debug log saved to {path.name}",
                    {"path": str(path)},
                )
            except Exception as error:
                failures[side] = error
        if failures:
            error = SessionOperationError("debug_log", failures)
            self._emit_failure("debug_log", error)
            raise error
        return tuple(saved)

    def turn_off_cameras(self) -> tuple[str, ...]:
        """Press the power button on both CHDK cameras, as Pi Scan 1.5 offered."""
        session = self._require_session()
        if session.state.value not in {"new", "complete"}:
            raise RuntimeError("cameras can only be turned off before or after scanning")
        turned_off: list[str] = []
        cameras, failures = self._reach("turn_off_cameras", _chdk_cameras(session.cameras))
        for side, camera in _chdk_cameras(cameras).items():
            if side in failures:
                continue
            try:
                camera.power_off()
            except Exception as error:
                failures[side] = error
            else:
                turned_off.append(camera.identity.identifier)
        if failures:
            error = SessionOperationError("turn_off_cameras", failures)
            self._emit_failure("turn_off_cameras", error)
            raise error
        self._emit(
            EventKind.OPERATION_STARTED,
            "Cameras turned off",
            {"operation": "turn_off_cameras", "cameras": list(turned_off)},
        )
        return tuple(turned_off)

    def _beep_failure(self) -> None:
        """Sound the camera failure tone; a silent camera must never mask an error."""
        if self.session is None:
            return
        for camera in (self.session.cameras.even, self.session.cameras.odd):
            if isinstance(camera, ChdkCamera):
                # A silent camera must never mask the failure that caused the beep.
                with suppress(Exception):
                    camera.beep_failure()

    def switch_sides(self, *, save_to: Path | None = None) -> None:
        session = self._require_session()
        pair = session.switch_sides()
        updated = self._configuration_with_sides(pair)
        destination = save_to or self.configuration_path
        try:
            if destination is not None:
                save_legacy_configuration(destination, updated)
        except Exception as error:
            session.switch_sides()
            self._emit_failure("switch_sides", error)
            raise
        self.configuration = updated
        self._remember_sides(pair)
        try:
            self._test_previews = self.preview_generator.swap_tests(self._test_previews)
        except PreviewError as error:
            self._test_previews = {}
            self._emit_failure("preview", error)
        self._emit(
            EventKind.CAMERAS_ASSIGNED,
            "Left and right switched",
            {
                **{
                    f"{side}_test_preview": str(preview.path)
                    for side, preview in self._test_previews.items()
                },
                **{
                    name: value
                    for side, preview in self._test_previews.items()
                    for name, value in _photograph(f"{side}_", preview).items()
                },
                "even_camera": pair.even.identity.identifier,
                "odd_camera": pair.odd.identity.identifier,
                "even_backend": pair.even.identity.backend,
                "odd_backend": pair.odd.identity.backend,
                "even_zoom": self.configuration.camera(pair.even.identity.identifier).zoom,
                "odd_zoom": self.configuration.camera(pair.odd.identity.identifier).zoom,
                "even_shutter": self.configuration.camera(pair.even.identity.identifier).shutter,
                "odd_shutter": self.configuration.camera(pair.odd.identity.identifier).shutter,
            },
        )
        self._emit_state()

    def capture(self) -> CapturePairResult:
        result = self._operation("capture", lambda session: self._capture(session))
        result = cast(CapturePairResult, result)
        self._emit_capture(result, rescan=False)
        return result

    def rescan(self) -> CapturePairResult:
        result = self._operation("rescan", lambda session: self._rescan(session))
        result = cast(CapturePairResult, result)
        self._emit_capture(result, rescan=True)
        return result

    def _capture(self, session: ScannerSession) -> CapturePairResult:
        self.before_capture()
        return session.capture(self._emit_photographed)

    def _rescan(self, session: ScannerSession) -> CapturePairResult:
        self.before_capture()
        return session.rescan(self._emit_photographed)

    def _emit_photographed(self) -> None:
        self._emit(EventKind.PAGES_PHOTOGRAPHED, "Pages photographed")

    def _operation(self, name: str, action: Callable[[ScannerSession], object]) -> object:
        session = self._require_session()
        self._emit(
            EventKind.OPERATION_STARTED,
            f"{_in_words(name)} started",
            {"operation": name, "state": session.state.value},
        )
        try:
            result = action(session)
        except Exception as error:
            self.report_failure(name, error)
            self._emit_state()
            raise
        self._emit_state()
        return result

    def report_failure(self, operation: str, error: Exception) -> None:
        """Report an operation that failed, or that could not begin."""
        if operation in _AUDIBLE_FAILURES:
            self._beep_failure()
        self._emit_failure(operation, error)

    def _require_session(self) -> ScannerSession:
        if self.session is None:
            raise RuntimeError("application must be initialized before camera operations")
        return self.session

    def _emit_capture(self, result: CapturePairResult, *, rescan: bool) -> None:
        details: dict[str, JsonValue] = {
            "even_page": result.even_page,
            "odd_page": result.odd_page,
            "rescan": rescan,
        }
        for side, error in result.not_turned.items():
            self._emit(
                EventKind.HARDWARE_WARNING,
                f"The {side} page is stored as the camera delivered it: {error}",
                {"component": "pages", "error_type": type(error).__name__, "error": str(error)},
            )
        try:
            previews = self.preview_generator.generate(result)
        except PreviewError as error:
            self._emit_failure("preview", error)
        else:
            details |= _photograph("even_", previews.even)
            details |= _photograph("odd_", previews.odd)
            details |= {
                "even_preview": str(previews.even.path),
                "odd_preview": str(previews.odd.path),
                "even_preview_size": [previews.even.width, previews.even.height],
                "odd_preview_size": [previews.odd.width, previews.odd.height],
            }
        self._emit(
            EventKind.CAPTURE_SUCCEEDED,
            "Page pair rescanned" if rescan else "Page pair captured",
            details,
        )

    def _emit_state(self) -> None:
        session = self._require_session()
        unfocused = [side.value for side in session.unfocused]
        message = f"Scanner state changed to {session.state.value}"
        if unfocused:
            message += f"; could not focus: {', '.join(unfocused)}"
        self._emit(
            EventKind.STATE_CHANGED,
            message,
            {
                "state": session.state.value,
                "next_even_page": session.next_even_page,
                "can_keep_focus": session.can_keep_focus,
                "unfocused": list(unfocused),
            },
        )

    def _emit_failure(self, operation: str, error: Exception) -> None:
        details: dict[str, JsonValue] = {
            "operation": operation,
            "error_type": type(error).__name__,
            "error": str(error),
        }
        failures = None
        if isinstance(error, (SessionOperationError, CapturePairError)):
            failures = error.failures
        if failures:
            details["camera_failures"] = {
                str(side): {"type": type(failure).__name__, "error": str(failure)}
                for side, failure in failures.items()
            }
        details |= program_output(
            error, {str(side): failure for side, failure in (failures or {}).items()}
        )
        if isinstance(error, CapturePairError) and error.recovery_directory is not None:
            details["recovery_directory"] = str(error.recovery_directory)
        self._emit(EventKind.OPERATION_FAILED, f"{_in_words(operation)} failed", details)

    def _emit(
        self,
        kind: EventKind,
        message: str,
        details: dict[str, JsonValue] | None = None,
    ) -> None:
        self.event_sink(ApplicationEvent(kind, message, details or {}))
