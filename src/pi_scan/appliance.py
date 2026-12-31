"""Composition root for a physical Pi Scan appliance."""

import os
import re
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, sleep

from pi_scan import __version__
from pi_scan.application import EventSink, PiScanApplication
from pi_scan.cameras.chdk import (
    ChdkCamera,
    ChdkPtpTransport,
    capture_settings_from_legacy,
)
from pi_scan.cameras.chdk import (
    discover as discover_chdk,
)
from pi_scan.cameras.gphoto import (
    GphotoCamera,
    GphotoError,
    GphotoExecutableNotFound,
    GphotoTransport,
)
from pi_scan.cameras.gphoto import (
    discover_cameras as discover_gphoto,
)
from pi_scan.diagnostics import EventFanout, JsonLineEventLog, TextEventLog
from pi_scan.domain.configuration import (
    ScannerConfiguration,
    load_legacy_configuration,
)
from pi_scan.domain.session import CameraSetup, SessionCamera, SessionState
from pi_scan.events import ApplicationEvent, EventKind, JsonValue, program_output
from pi_scan.sides import SavedSides
from pi_scan.storage import (
    BookFolders,
    RemovableStorage,
    StorageCapacityGuard,
    StorageError,
    StorageExchanged,
    StorageMark,
    StorageVolume,
    StorageWaitCancelled,
    StorageWaiter,
    StorageWaitStatus,
)
from pi_scan.update import UpdatePackage, apply_update, find_update

_STORED_PICTURE = re.compile(r"(\d{4,}|(test|detail)-(even|odd)(-original)?)\.jpg")


class ApplianceStartupError(RuntimeError):
    pass


def _ignore_event(event: ApplicationEvent) -> None:
    del event


def _verify_writable_storage(root: Path) -> None:
    """Prove the mounted filesystem can durably accept data before cameras fire."""
    try:
        with NamedTemporaryFile(
            mode="wb",
            prefix=".pi-scan-write-test-",
            dir=root,
            delete=True,
        ) as probe:
            probe.write(b"pi-scan\n")
            probe.flush()
            os.fsync(probe.fileno())
    except OSError as error:
        raise StorageError(f"removable storage is not writable: {root}: {error}") from error


def _remove_stored_pictures(folder: Path) -> None:
    """Remove the pictures for the screen that Pi Scan 2.0 to 2.3 left on the scan media."""
    if folder.is_symlink() or not folder.is_dir():
        return
    with suppress(OSError):
        for path in folder.iterdir():
            if _STORED_PICTURE.fullmatch(path.name):
                path.unlink()
        folder.rmdir()


def _while_present(mark: StorageMark, sink: EventSink) -> EventSink:
    """Pass events on to a file on the scan media, but not when other media are in their place."""

    def deliver(event: ApplicationEvent) -> None:
        if mark.is_present():
            sink(event)

    return deliver


class PhysicalCameraDiscovery:
    """Create session cameras from CHDK first, then optional gPhoto2 devices."""

    def __init__(
        self,
        *,
        chdk_transport: ChdkPtpTransport,
        gphoto_transport: GphotoTransport | None = None,
        event_sink: EventSink = _ignore_event,
        white_balance: str = "auto",
    ) -> None:
        self.chdk_transport = chdk_transport
        self.gphoto_transport = gphoto_transport
        self.event_sink = event_sink
        self.white_balance = white_balance

    def discover(self, configuration: ScannerConfiguration) -> tuple[SessionCamera, ...]:
        cameras: list[SessionCamera] = []
        for device in discover_chdk(
            self.chdk_transport,
            warning_sink=self._chdk_device_warning,
        ):
            settings = capture_settings_from_legacy(
                configuration.camera(device.identity.identifier)
            )
            cameras.append(
                ChdkCamera(
                    device,
                    self.chdk_transport,
                    settings=settings,
                    white_balance=self.white_balance,
                )
            )
        # Pi Scan 1.5 fell back to gPhoto2 only when no CHDK camera answered, so a
        # session is wholly CHDK or wholly gPhoto2 and never a mixture of the two.
        if not cameras and self.gphoto_transport is not None:
            try:
                devices = discover_gphoto(
                    self.gphoto_transport,
                    error_sink=self._gphoto_device_warning,
                )
            except GphotoExecutableNotFound:
                # The program is only installed for cameras without CHDK.
                devices = ()
            except GphotoError as error:
                self.event_sink(
                    ApplicationEvent(
                        EventKind.HARDWARE_WARNING,
                        f"gPhoto2 discovery unavailable; continuing with CHDK cameras: {error}",
                        {
                            "component": "gphoto2",
                            "error_type": type(error).__name__,
                            "error": str(error),
                        }
                        | program_output(error),
                    )
                )
                devices = ()
            known: set[str] = set()
            gphoto_identifiers: set[str] = set()
            for device in devices:
                # A CHDK Canon can also appear in gPhoto's generic PTP listing.
                # Prefer CHDK when both backends report the same stable serial.
                identifier = device.identity.identifier
                if identifier in gphoto_identifiers:
                    self.event_sink(
                        ApplicationEvent(
                            EventKind.HARDWARE_WARNING,
                            f"Ignoring duplicate gPhoto2 camera identifier {identifier!r} "
                            f"at {device.port}",
                            {
                                "component": "gphoto2",
                                "identifier": identifier,
                                "port": device.port,
                                "error": "duplicate stable camera identifier",
                            },
                        )
                    )
                    continue
                gphoto_identifiers.add(identifier)
                if identifier not in known:
                    cameras.append(GphotoCamera(device, self.gphoto_transport))
                    known.add(identifier)
        return tuple(cameras)

    def _chdk_device_warning(self, message: str) -> None:
        self.event_sink(
            ApplicationEvent(
                EventKind.HARDWARE_WARNING,
                f"CHDK ignored one unusable USB entry: {message}",
                {"component": "chdk", "error": message},
            )
        )

    def _gphoto_device_warning(self, model: str, port: str, error: GphotoError) -> None:
        self.event_sink(
            ApplicationEvent(
                EventKind.HARDWARE_WARNING,
                f"Ignoring unavailable gPhoto2 camera {model} at {port}: {error}",
                {
                    "component": "gphoto2",
                    "model": model,
                    "port": port,
                    "error_type": type(error).__name__,
                    "error": str(error),
                }
                | program_output(error),
            )
        )


@dataclass(slots=True)
class ApplianceRuntime:
    application: PiScanApplication
    storage: RemovableStorage
    volume: StorageVolume
    mark: StorageMark
    books: BookFolders
    configuration_path: Path
    diagnostics_path: Path
    update_package: UpdatePackage | None = None
    force_eject_after: float = 60.0
    retry_interval: float = 1.0
    clock: Callable[[], float] = monotonic
    sleeper: Callable[[float], None] = sleep
    _ejected: bool = field(default=False, init=False)

    def attached_volume(self) -> StorageVolume | None:
        """The scan media under their present device name, or nothing when they are absent.

        A stick that was pulled out and put back can have received another name.
        """
        try:
            volumes = self.storage.discover()
        except StorageError:
            return self.volume
        for volume in volumes:
            if set(volume.mount_points) & set(self.volume.mount_points):
                return volume
        attached = {volume.device_path for volume in volumes}
        return self.volume if self.volume.device_path in attached else None

    def eject(self) -> None:
        """Unmount the scan media, by force once 1.5's grace period expires.

        They can then be taken out, or stay for the next book.
        """
        if self._ejected:
            return
        volume = self.attached_volume() or self.volume
        deadline = self.clock() + self.force_eject_after
        while self.clock() < deadline:
            try:
                self.storage.unmount(volume)
            except StorageError:
                self.sleeper(self.retry_interval)
            else:
                self._ejected = True
                return
        try:
            self.storage.unmount(volume, force=True)
        except StorageError as error:
            raise StorageError(
                f"could not eject removable storage after {self.force_eject_after:g}s, "
                f"including a forced unmount: {error}"
            ) from error
        self._ejected = True


class HardwareApplication:
    """Deferred appliance facade so storage waiting runs in the UI worker."""

    def __init__(
        self,
        storage: RemovableStorage,
        *,
        chdk_transport: ChdkPtpTransport | None = None,
        gphoto_transport: GphotoTransport | None = None,
        event_sink: EventSink = _ignore_event,
        storage_timeout: float | None = None,
        minimum_free_bytes: int = 256 * 1024 * 1024,
        white_balance: str = "auto",
        saved_sides: SavedSides | None = None,
        waiter: StorageWaiter | None = None,
        force_eject_after: float = 60.0,
        retry_interval: float = 1.0,
        clock: Callable[[], float] = monotonic,
        sleeper: Callable[[float], None] = sleep,
    ) -> None:
        self.storage = storage
        self.chdk_transport = chdk_transport
        self.gphoto_transport = gphoto_transport
        self.event_sink = event_sink
        self.storage_timeout = storage_timeout
        self.minimum_free_bytes = minimum_free_bytes
        self.white_balance = white_balance
        self.saved_sides = saved_sides
        self.force_eject_after = force_eject_after
        self.retry_interval = retry_interval
        self.clock = clock
        self.sleeper = sleeper
        self.waiter = waiter or StorageWaiter(storage, status_sink=self._storage_status)
        self.runtime: ApplianceRuntime | None = None
        self._setup: CameraSetup | None = None
        self._closed = False

    def initialize(self):
        """Begin a new book, or go on with one that was interrupted."""
        return self._start("initialize")

    def continue_book(self):
        """Go on with the book that was finished last."""
        return self._start("continue_book", continue_last=True)

    def _start(self, operation: str, *, continue_last: bool = False):
        """Find the scan media and both cameras.

        A start that failed may be repeated, and a finished book may be followed by the
        next one. Both begin with the scan media again, because the operator may have
        exchanged it. A session also ends when other scan media are found in its place.
        The next session goes on with the cameras as the one before it used them.
        """
        if self._closed:
            raise ApplianceStartupError("hardware application is closed")
        session = None if self.runtime is None else self.runtime.application.session
        if session is not None and session.state is not SessionState.COMPLETE:
            raise ApplianceStartupError("hardware application is already initialized")
        with self._failure_reported(operation):
            selected = self.waiter.wait(timeout=self.storage_timeout)
            # create_appliance ejects the media itself when it fails.
            self._end_session()
            self.runtime = create_appliance(
                self.storage,
                selected_volume=selected,
                chdk_transport=self.chdk_transport,
                gphoto_transport=self.gphoto_transport,
                event_sink=self.event_sink,
                minimum_free_bytes=self.minimum_free_bytes,
                white_balance=self.white_balance,
                force_eject_after=self.force_eject_after,
                retry_interval=self.retry_interval,
                clock=self.clock,
                sleeper=self.sleeper,
                earlier=self._setup,
                saved_sides=self.saved_sides,
                continue_last=continue_last,
            )
        return self.runtime.application.initialize()

    def prepare(self):
        return self._with_storage("prepare").prepare()

    def keep_focus(self):
        return self._with_storage("keep_focus").keep_focus()

    def focus(self):
        return self._with_storage("focus").focus()

    def dismiss_failure(self):
        return self._application().dismiss_failure()

    def recover(self):
        return self._with_storage("recover").recover()

    def switch_sides(self):
        return self._with_storage("switch_sides").switch_sides()

    def turn_off_cameras(self):
        return self._application().turn_off_cameras()

    def apply_update(self) -> str:
        """Install an update carried on the scan media, then eject it."""
        self._with_storage("update")
        runtime = self._current_runtime()
        package = runtime.update_package
        if package is None:
            raise ApplianceStartupError("no application update is present on the scan media")
        with self._failure_reported("update"):
            installed = apply_update(package)
            runtime.eject()
        self.event_sink(
            ApplicationEvent(
                EventKind.UPDATE_APPLIED,
                f"Installed Pi Scan {package.version}; restart to run it",
                {"version": package.version, "wheel": installed},
            )
        )
        return package.version

    def capture(self):
        return self._with_storage("capture").capture()

    def rescan(self):
        return self._with_storage("rescan").rescan()

    def finish(self):
        application = self._with_storage("finish")
        application.ensure_can_finish()
        self.event_sink(
            ApplicationEvent(
                EventKind.OPERATION_STARTED,
                "Ejecting storage; do not remove it yet",
                {"operation": "eject"},
            )
        )
        with self._failure_reported("finish"):
            runtime = self._current_runtime()
            runtime.books.finish(application.image_directory)
            runtime.eject()
        return application.finish()

    def configure_camera(
        self,
        identifier: str,
        *,
        zoom: str | None = None,
        shutter: str | None = None,
    ):
        application = self._application()
        if not application.has_settings(identifier, zoom=zoom, shutter=shutter):
            application = self._with_storage("configure_camera")
        return application.configure_camera(
            identifier,
            zoom=zoom,
            shutter=shutter,
        )

    def test_capture(self, identifier: str):
        return self._with_storage("test_capture").test_capture(identifier)

    def test_cameras(self):
        return self._with_storage("test_capture").test_cameras()

    def save_debug_logs(self):
        return self._with_storage("debug_log").save_debug_logs()

    def cancel_startup(self) -> None:
        self.waiter.cancel()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.cancel_startup()
        runtime = self.runtime
        if runtime is None or not runtime.mark.is_present() or runtime.attached_volume() is None:
            return
        try:
            runtime.eject()
        except StorageError as error:
            # Shutdown has no caller left to retry, so report and continue.
            self.event_sink(
                ApplicationEvent(
                    EventKind.HARDWARE_WARNING,
                    f"Removable storage could not be ejected during shutdown: {error}",
                    {"component": "storage", "error": str(error)},
                )
            )

    @contextmanager
    def _failure_reported(self, operation: str) -> Generator[None]:
        """Report a failure of the appliance itself; the application reports its own."""
        try:
            yield
        except StorageWaitCancelled:
            raise
        except Exception as error:
            self.event_sink(
                ApplicationEvent(
                    EventKind.OPERATION_FAILED,
                    f"{operation.capitalize()} failed",
                    {
                        "operation": operation,
                        "error_type": type(error).__name__,
                        "error": str(error),
                    }
                    | program_output(error),
                )
            )
            raise

    def _current_runtime(self) -> ApplianceRuntime:
        if self._closed:
            raise ApplianceStartupError("hardware application is closed")
        if self.runtime is None:
            raise ApplianceStartupError("hardware application is not initialized")
        return self.runtime

    def _application(self) -> PiScanApplication:
        return self._current_runtime().application

    def _end_session(self) -> None:
        """Leave the scan media. The cameras stay set up for the next session."""
        if self.runtime is not None:
            self._setup = self.runtime.application.setup
            self.runtime = None

    def _with_storage(self, operation: str) -> PiScanApplication:
        """The application, for an operation that uses the scan media of this session.

        The operation does not begin when other scan media are in their place. Those can
        have pages and settings of their own, which only a new start takes into account.
        """
        application = self._application()
        try:
            self._current_runtime().mark.require(self.storage)
        except StorageError as error:
            application.report_failure(operation, error)
            if isinstance(error, StorageExchanged):
                self._end_session()
                self.event_sink(
                    ApplicationEvent(EventKind.STORAGE_EXCHANGED, "The storage was exchanged")
                )
            raise
        return application

    def _storage_status(self, status: StorageWaitStatus) -> None:
        details: dict[str, JsonValue] = {
            "state": status.state.value,
            "volume_count": status.volume_count,
        }
        if status.error is not None:
            details["error"] = status.error
        self.event_sink(ApplicationEvent(EventKind.STORAGE_STATUS, status.message, details))


def create_appliance(
    storage: RemovableStorage,
    *,
    selected_volume: StorageVolume | None = None,
    chdk_transport: ChdkPtpTransport | None = None,
    gphoto_transport: GphotoTransport | None = None,
    event_sink: EventSink = _ignore_event,
    minimum_free_bytes: int = 256 * 1024 * 1024,
    white_balance: str = "auto",
    write_probe: Callable[[Path], None] = _verify_writable_storage,
    force_eject_after: float = 60.0,
    retry_interval: float = 1.0,
    clock: Callable[[], float] = monotonic,
    sleeper: Callable[[float], None] = sleep,
    earlier: CameraSetup | None = None,
    saved_sides: SavedSides | None = None,
    continue_last: bool = False,
) -> ApplianceRuntime:
    """Mount one removable volume and construct the physical-camera application.

    Settings that the volume does not hold are those of the earlier session, if any. The
    saved sides, if any, go before those of the volume. An unfinished book on the
    volume goes on, or else a new one begins, unless the last one is to be continued.
    """
    if selected_volume is None:
        volumes = storage.discover()
        if len(volumes) != 1:
            raise ApplianceStartupError(
                f"expected exactly one removable storage volume, found {len(volumes)}"
            )
        selected_volume = volumes[0]
    volume = storage.mount(selected_volume)
    try:
        if len(volume.mount_points) != 1:
            raise StorageError(
                f"mounted volume must have exactly one mount point: {volume.device_path}; "
                f"found {len(volume.mount_points)}"
            )
        if volume.read_only:
            raise StorageError(f"removable storage is read-only: {volume.device_path}")
        root = volume.mount_points[0]
        if not root.is_absolute():
            raise StorageError(f"removable storage mount point is not absolute: {root}")
        write_probe(root)
        books = BookFolders(root)
        configuration_path = root / "pi-scan.conf"
        diagnostics_path = root / "debug" / "events.jsonl"
        error_log_path = root / "debug" / "error.log"
        mark = StorageMark(root / "debug" / "session.txt")
        managed_paths = (
            configuration_path,
            diagnostics_path.parent,
            diagnostics_path,
            error_log_path,
            mark.path,
            books.note,
        )
        for managed_path in managed_paths:
            if managed_path.is_symlink():
                raise StorageError(
                    f"managed removable-media path is a symbolic link: {managed_path}"
                )
        managed_directory = diagnostics_path.parent
        if managed_directory.exists() and not managed_directory.is_dir():
            raise StorageError(
                f"managed removable-media path is not a directory: {managed_directory}"
            )
        managed_directory.mkdir(parents=True, exist_ok=True)
        for managed_file in (
            configuration_path,
            diagnostics_path,
            error_log_path,
            mark.path,
            books.note,
        ):
            if managed_file.exists() and not managed_file.is_file():
                raise StorageError(
                    f"managed removable-media path is not a regular file: {managed_file}"
                )
        settings = ScannerConfiguration({}) if earlier is None else earlier.configuration
        configuration = (
            load_legacy_configuration(configuration_path, settings)
            if configuration_path.exists()
            else settings
        )
        mark.write()
        image_directory = books.begin(continue_last=continue_last)
        _remove_stored_pictures(root / "images" / ".pi-scan-previews")
        chdk = chdk_transport or ChdkPtpTransport()
        events = EventFanout(
            (
                event_sink,
                _while_present(mark, JsonLineEventLog(diagnostics_path)),
                _while_present(mark, TextEventLog(error_log_path)),
            )
        )
        discovery = PhysicalCameraDiscovery(
            chdk_transport=chdk,
            gphoto_transport=gphoto_transport,
            event_sink=events,
            white_balance=white_balance,
        )
        capacity_guard = StorageCapacityGuard(
            root,
            reserve_bytes=minimum_free_bytes,
        )
        application = PiScanApplication(
            chdk,
            image_directory,
            configuration,
            event_sink=events,
            session_camera_discovery=discovery.discover,
            configuration_path=configuration_path,
            before_capture=capacity_guard.check,
            diagnostics_directory=diagnostics_path.parent,
            earlier=earlier,
            saved_sides=saved_sides,
        )
        update_package = find_update(root, __version__)
        if update_package is not None:
            events(
                ApplicationEvent(
                    EventKind.UPDATE_AVAILABLE,
                    f"Pi Scan {update_package.version} is available on the scan media",
                    {
                        "version": update_package.version,
                        "path": str(update_package.path),
                    },
                )
            )
        return ApplianceRuntime(
            application,
            storage,
            volume,
            mark,
            books,
            configuration_path,
            diagnostics_path,
            update_package=update_package,
            force_eject_after=force_eject_after,
            retry_interval=retry_interval,
            clock=clock,
            sleeper=sleeper,
        )
    except Exception:
        with suppress(StorageError):
            storage.unmount(volume)
        raise
