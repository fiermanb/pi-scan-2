import json
import re
from dataclasses import replace
from datetime import date
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

import pytest
from PIL import Image, ImageOps

from pi_scan.appliance import (
    ApplianceStartupError,
    HardwareApplication,
    PhysicalCameraDiscovery,
    create_appliance,
)
from pi_scan.cameras.chdk import ChdkCaptureError, ChdkProcessResult
from pi_scan.cameras.gphoto import (
    GphotoExecutableNotFound,
    GphotoLaunchError,
    GphotoProcessResult,
    GphotoTimeout,
)
from pi_scan.commands import ApplicationCommand, ApplicationCommandRunner
from pi_scan.domain.capture import CapturePairError
from pi_scan.domain.configuration import CameraSide, ScannerConfiguration
from pi_scan.domain.session import (
    CameraAssignmentError,
    InvalidSessionTransition,
    SessionOperationError,
)
from pi_scan.input import InputController
from pi_scan.sides import SavedSides, default_sides_path
from pi_scan.storage import (
    FakeRemovableStorage,
    StorageError,
    StorageExchanged,
    StorageVolume,
    StorageWaitCancelled,
    StorageWaiter,
)
from pi_scan.storage.books import BookFolders
from pi_scan.update import UpdateError
from pi_scan.viewmodel import ScannerViewModel, UiEventBridge, UiScreen


class ChdkTransportStub:
    def run(self, commands, *, connection=None):
        if commands == ["list"]:
            return ChdkProcessResult(
                (),
                "1:Canon A2500 b=bus-0 d=device-1 v=0x4a9 p=0x3259 s=canon-1\n"
                "2:Canon A2500 b=bus-0 d=device-2 v=0x4a9 p=0x3259 s=canon-2\n",
                "",
            )
        return ChdkProcessResult((), "", "")


class NoChdkTransportStub:
    """No CHDK camera answers, which is when 1.5 fell back to gPhoto2."""

    def run(self, commands, *, connection=None):
        return ChdkProcessResult((), "", "")


class UnusedGphotoTransport:
    def run(self, arguments):
        raise AssertionError("gPhoto2 must not be queried when CHDK cameras answer")


class GphotoTransportStub:
    def run(self, arguments):
        if arguments == ["--auto-detect"]:
            return GphotoProcessResult((), "Model Port\n------\nNikon 1 J5       usb:001,006\n", "")
        return GphotoProcessResult((), "Current: nikon-1\n", "")


def mounted_volume(root):
    return StorageVolume(Path("/dev/fake1"), "exfat", mount_points=(root,), transport="usb")


def test_appliance_mounts_storage_and_builds_chdk_camera_pair(tmp_path):
    class MountedStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

    storage = MountedStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    runtime = create_appliance(
        storage,
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=UnusedGphotoTransport(),
    )
    session = runtime.application.initialize()
    assert session.cameras.even.identity.backend == "chdk"
    assert session.cameras.odd.identity.backend == "chdk"
    assert runtime.application.image_directory == tmp_path / new_book()
    assert not (tmp_path / new_book()).exists()
    records = [
        json.loads(line)
        for line in runtime.diagnostics_path.read_text(encoding="utf-8").splitlines()
    ]
    assert records[0]["kind"] == "discovery_started"
    assert records[-1]["kind"] == "state_changed"
    runtime.eject()
    runtime.eject()
    assert [volume.mounted for volume in storage.discover()] == [False]


@pytest.mark.parametrize("count", [0, 2])
def test_appliance_requires_exactly_one_removable_volume(count):
    volumes = [StorageVolume(Path(f"/dev/fake{index}"), "exfat") for index in range(count)]
    with pytest.raises(ApplianceStartupError, match=f"found {count}"):
        create_appliance(FakeRemovableStorage(volumes), chdk_transport=ChdkTransportStub())


def test_appliance_loads_camera_roles_from_mounted_configuration(tmp_path):
    (tmp_path / "pi-scan.conf").write_text(
        '{"canon-1": {"position": "odd"}, "canon-2": {"position": "even"}}',
        encoding="utf-8",
    )

    class MountedStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

    runtime = create_appliance(
        MountedStorage([StorageVolume(Path("/dev/fake1"), "exfat")]),
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=UnusedGphotoTransport(),
    )
    session = runtime.application.initialize()
    assert session.cameras.odd.identity.identifier == "canon-1"
    assert session.cameras.even.identity.identifier == "canon-2"


def test_gphoto_is_not_queried_when_chdk_cameras_answer():
    """Pi Scan 1.5 searched gPhoto2 only when no CHDK camera replied."""
    cameras = PhysicalCameraDiscovery(
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=UnusedGphotoTransport(),
    ).discover(ScannerConfiguration({}))
    assert [(camera.identity.identifier, camera.identity.backend) for camera in cameras] == [
        ("canon-1", "chdk"),
        ("canon-2", "chdk"),
    ]


def test_the_cameras_get_the_white_balance_of_the_scanner(tmp_path):
    class Transport(ReadyChdkTransport):
        def __init__(self):
            self.sent = []

        def run(self, commands, *, connection=None):
            self.sent.extend(commands)
            return super().run(commands, connection=connection)

    for name, value in ((None, 0), ("fluorescent", 4)):
        transport = Transport()
        place = tmp_path / str(value)
        place.mkdir()
        hardware = HardwareApplication(
            SharedPlace(place),
            chdk_transport=transport,
            minimum_free_bytes=0,
            **({} if name is None else {"white_balance": name}),
        )
        stick = tmp_path / f"stick-{value}"
        stick.mkdir()
        hardware.storage.insert(stick)
        hardware.initialize()
        hardware.prepare()
        set_values = [text for text in transport.sent if "WB_MODE" in text]
        assert len(set_values) == 2
        assert all(f"set_prop(props.WB_MODE,{value});" in text for text in set_values)
        hardware.close()


def test_gphoto_is_used_when_no_chdk_camera_answers():
    cameras = PhysicalCameraDiscovery(
        chdk_transport=NoChdkTransportStub(),
        gphoto_transport=GphotoTransportStub(),
    ).discover(ScannerConfiguration({}))
    assert [(camera.identity.identifier, camera.identity.backend) for camera in cameras] == [
        ("nikon-1", "gphoto2"),
    ]


def test_duplicate_gphoto_serial_warns_instead_of_silently_omitting_camera():
    class DuplicateSerialTransport:
        def run(self, arguments):
            if arguments == ["--auto-detect"]:
                return GphotoProcessResult(
                    (),
                    "Model Port\n------\nNikon One       usb:001,006\n"
                    "Nikon Two       usb:001,007\n",
                    "",
                )
            return GphotoProcessResult((), "Current: duplicate-serial\n", "")

    events = []
    cameras = PhysicalCameraDiscovery(
        chdk_transport=NoChdkTransportStub(),
        gphoto_transport=DuplicateSerialTransport(),
        event_sink=events.append,
    ).discover(ScannerConfiguration({}))
    assert [camera.identity.identifier for camera in cameras] == ["duplicate-serial"]
    assert len(events) == 1
    assert events[0].kind.value == "hardware_warning"
    assert events[0].details == {
        "component": "gphoto2",
        "identifier": "duplicate-serial",
        "port": "usb:001,007",
        "error": "duplicate stable camera identifier",
    }


@pytest.mark.parametrize(
    "failure",
    [
        GphotoLaunchError("gphoto2 is not executable"),
        GphotoTimeout("gphoto2 timed out"),
    ],
)
def test_optional_gphoto_failure_warns_without_stopping_startup(failure):
    class FailingGphotoTransport:
        def run(self, arguments):
            raise failure

    events = []
    cameras = PhysicalCameraDiscovery(
        chdk_transport=NoChdkTransportStub(),
        gphoto_transport=FailingGphotoTransport(),
        event_sink=events.append,
    ).discover(ScannerConfiguration({}))
    assert cameras == ()
    assert events[0].kind.value == "hardware_warning"
    assert events[0].details["component"] == "gphoto2"
    assert events[0].details["error_type"] == type(failure).__name__


def test_a_scanner_without_gphoto2_gives_no_warning_when_no_camera_answers():
    class NotInstalled:
        def run(self, arguments):
            raise GphotoExecutableNotFound("gphoto2 not installed")

    events = []
    cameras = PhysicalCameraDiscovery(
        chdk_transport=NoChdkTransportStub(),
        gphoto_transport=NotInstalled(),
        event_sink=events.append,
    ).discover(ScannerConfiguration({}))
    assert cameras == ()
    assert events == []


def test_startup_failure_ejects_already_mounted_storage(tmp_path):
    (tmp_path / "pi-scan.conf").write_text("[]", encoding="utf-8")

    class TrackingStorage(FakeRemovableStorage):
        ejected = False

        def mount(self, volume):
            return mounted_volume(tmp_path)

        def unmount(self, volume, *, force=False):
            self.ejected = True

    storage = TrackingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    with pytest.raises(Exception, match="top-level"):
        create_appliance(storage, chdk_transport=ChdkTransportStub())
    assert storage.ejected


def test_read_only_storage_is_rejected_and_ejected(tmp_path):
    class TrackingStorage(FakeRemovableStorage):
        ejected = False

        def mount(self, volume):
            return StorageVolume(
                Path("/dev/fake1"),
                "exfat",
                mount_points=(tmp_path,),
                read_only=True,
            )

        def unmount(self, volume, *, force=False):
            self.ejected = True

    storage = TrackingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    with pytest.raises(Exception, match="read-only"):
        create_appliance(storage, chdk_transport=ChdkTransportStub())
    assert storage.ejected


@pytest.mark.parametrize(
    ("mount_points", "message"),
    [
        ((), "exactly one mount point"),
        ((Path("relative-mount"),), "not absolute"),
    ],
)
def test_invalid_mount_point_is_rejected_and_ejected(mount_points, message):
    class TrackingStorage(FakeRemovableStorage):
        ejected = False

        def mount(self, volume):
            return StorageVolume(Path("/dev/fake1"), "exfat", mount_points=mount_points)

        def unmount(self, volume, *, force=False):
            self.ejected = True

    storage = TrackingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    with pytest.raises(Exception, match=message):
        create_appliance(storage, chdk_transport=ChdkTransportStub())
    assert storage.ejected


def test_multiply_mounted_storage_is_rejected_and_ejected(tmp_path):
    class TrackingStorage(FakeRemovableStorage):
        ejected = False

        def mount(self, volume):
            return StorageVolume(
                Path("/dev/fake1"),
                "exfat",
                mount_points=(tmp_path, tmp_path / "second"),
            )

        def unmount(self, volume, *, force=False):
            self.ejected = True

    storage = TrackingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    with pytest.raises(Exception, match="found 2"):
        create_appliance(storage, chdk_transport=ChdkTransportStub())
    assert storage.ejected


@pytest.mark.parametrize(
    "managed_name",
    ["pi-scan.conf", "debug", "events.jsonl", "session.txt", "book.txt"],
)
def test_symbolic_link_managed_path_is_rejected_and_ejected(tmp_path, managed_name):
    class TrackingStorage(FakeRemovableStorage):
        ejected = False

        def mount(self, volume):
            return mounted_volume(tmp_path)

        def unmount(self, volume, *, force=False):
            self.ejected = True

    storage = TrackingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    real_is_symlink = Path.is_symlink

    def selected_path_is_symlink(path):
        return path.name == managed_name or real_is_symlink(path)

    with (
        patch.object(Path, "is_symlink", selected_path_is_symlink),
        pytest.raises(StorageError, match="symbolic link"),
    ):
        create_appliance(storage, chdk_transport=ChdkTransportStub())
    assert storage.ejected


@pytest.mark.parametrize(
    "invalid_path", ["debug", "debug/events.jsonl", "debug/session.txt", "debug/book.txt"]
)
def test_wrong_managed_path_type_is_rejected_and_ejected(tmp_path, invalid_path):
    path = tmp_path / invalid_path
    if invalid_path == "debug":
        path.write_bytes(b"not a directory")
    else:
        path.mkdir(parents=True)

    class TrackingStorage(FakeRemovableStorage):
        ejected = False

        def mount(self, volume):
            return mounted_volume(tmp_path)

        def unmount(self, volume, *, force=False):
            self.ejected = True

    storage = TrackingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    with pytest.raises(StorageError, match="not a directory|not a regular file"):
        create_appliance(storage, chdk_transport=ChdkTransportStub())
    assert storage.ejected


def test_unwritable_storage_is_rejected_and_ejected_before_camera_discovery(tmp_path):
    class TrackingStorage(FakeRemovableStorage):
        ejected = False

        def mount(self, volume):
            return mounted_volume(tmp_path)

        def unmount(self, volume, *, force=False):
            self.ejected = True

    storage = TrackingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])

    def reject_write(_root):
        raise OSError("permission denied")

    with pytest.raises(OSError, match="permission denied"):
        create_appliance(
            storage,
            chdk_transport=ChdkTransportStub(),
            write_probe=reject_write,
        )
    assert storage.ejected


def test_hardware_application_reports_storage_then_initializes(tmp_path):
    events = []

    class MountedStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

    storage = MountedStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=GphotoTransportStub(),
        event_sink=events.append,
        minimum_free_bytes=0,
    )
    session = hardware.initialize()
    assert session.state.value == "new"
    assert events[0].kind.value == "storage_status"
    assert events[0].details["state"] == "ready"
    hardware.close()


def test_hardware_finish_retries_a_failing_ejection_before_the_deadline(tmp_path):
    """Pi Scan 1.5 kept retrying the unmount while the media finished syncing."""

    class RetryableEjectStorage(FakeRemovableStorage):
        eject_count = 0

        def mount(self, volume):
            return mounted_volume(tmp_path)

        def unmount(self, volume, *, force=False):
            self.eject_count += 1
            if self.eject_count == 1:
                raise StorageError("target is busy")
            return super().unmount(volume, force=force)

    storage = RetryableEjectStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    elapsed = [0.0]
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=None,
        minimum_free_bytes=0,
        clock=lambda: elapsed[0],
        sleeper=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds),
    )
    session = hardware.initialize()
    hardware.finish()
    assert session.state.value == "complete"
    assert storage.eject_count == 2
    hardware.close()


def test_hardware_finish_forces_the_unmount_once_the_grace_period_expires(tmp_path):
    class StubbornStorage(FakeRemovableStorage):
        forced = False

        def mount(self, volume):
            return mounted_volume(tmp_path)

        def unmount(self, volume, *, force=False):
            if not force:
                raise StorageError("target is busy")
            self.forced = True
            super().unmount(volume, force=force)

    storage = StubbornStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    elapsed = [0.0]
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=None,
        minimum_free_bytes=0,
        force_eject_after=5.0,
        clock=lambda: elapsed[0],
        sleeper=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds),
    )
    session = hardware.initialize()
    hardware.finish()
    assert storage.forced is True
    assert session.state.value == "complete"
    hardware.close()


def test_hardware_finish_leaves_session_retryable_when_even_forcing_fails(tmp_path):
    class UnejectableStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

        def unmount(self, volume, *, force=False):
            raise StorageError("target is busy")

    storage = UnejectableStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    elapsed = [0.0]
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=None,
        minimum_free_bytes=0,
        force_eject_after=3.0,
        clock=lambda: elapsed[0],
        sleeper=lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds),
    )
    session = hardware.initialize()
    with pytest.raises(StorageError, match="including a forced unmount"):
        hardware.finish()
    assert session.state.value == "new"
    hardware.close()


def test_hardware_application_rejects_reinitialization_without_remounting(tmp_path):
    class CountingStorage(FakeRemovableStorage):
        mount_count = 0

        def mount(self, volume):
            self.mount_count += 1
            return mounted_volume(tmp_path)

    storage = CountingStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=GphotoTransportStub(),
        minimum_free_bytes=0,
    )
    hardware.initialize()
    with pytest.raises(ApplianceStartupError, match="already initialized"):
        hardware.initialize()
    assert storage.mount_count == 1
    hardware.close()


class LateChdkTransport(ChdkTransportStub):
    """Both cameras are switched on after the first search."""

    def __init__(self):
        self.searches = 0

    def run(self, commands, *, connection=None):
        if commands == ["list"]:
            self.searches += 1
            if self.searches == 1:
                return ChdkProcessResult((), "", "")
        return super().run(commands, connection=connection)


class RecordingStorage(FakeRemovableStorage):
    """One stick, whose mount answers in turn as the test prescribes."""

    def __init__(self, root, *failures):
        super().__init__([StorageVolume(Path("/dev/fake1"), "exfat")])
        self.root = root
        self.failures = list(failures)
        self.ejections = 0

    def mount(self, volume):
        if self.failures:
            raise self.failures.pop(0)
        return mounted_volume(self.root)

    def unmount(self, volume, *, force=False):
        self.ejections += 1
        return super().unmount(volume, force=force)


def test_a_start_without_cameras_can_be_repeated_with_the_same_media(tmp_path):
    events = []
    storage = RecordingStorage(tmp_path)
    hardware = HardwareApplication(
        storage,
        chdk_transport=LateChdkTransport(),
        event_sink=events.append,
        minimum_free_bytes=0,
    )
    with pytest.raises(CameraAssignmentError, match="found 0"):
        hardware.initialize()
    assert storage.ejections == 0
    failures = [event for event in events if event.kind.value == "operation_failed"]
    assert [event.details["operation"] for event in failures] == ["initialize"]

    assert hardware.initialize().state.value == "new"
    assert storage.ejections == 0
    hardware.finish()
    assert storage.ejections == 1
    hardware.close()


def test_a_start_that_failed_on_the_media_is_reported_and_can_be_repeated(tmp_path):
    events = []
    hardware = HardwareApplication(
        RecordingStorage(tmp_path, StorageError("not authorized")),
        chdk_transport=ChdkTransportStub(),
        event_sink=events.append,
        minimum_free_bytes=0,
    )
    with pytest.raises(StorageError, match="not authorized"):
        hardware.initialize()
    assert events[-1].kind.value == "operation_failed"
    assert events[-1].details == {
        "operation": "initialize",
        "error_type": "StorageError",
        "error": "not authorized",
    }
    assert hardware.initialize().state.value == "new"
    hardware.close()


def test_operator_repeats_a_failed_start_with_enter(tmp_path):
    bridge = UiEventBridge()
    hardware = HardwareApplication(
        RecordingStorage(tmp_path),
        chdk_transport=LateChdkTransport(),
        event_sink=bridge,
        minimum_free_bytes=0,
    )
    runner = ApplicationCommandRunner(hardware)
    view_model = ScannerViewModel(runner, bridge)
    controller = InputController()

    def settled():
        deadline = monotonic() + 5
        while runner.busy and monotonic() < deadline:
            sleep(0.01)
        return view_model.poll()

    try:
        view_model.dispatch(ApplicationCommand.INITIALIZE)
        state = settled()
        assert state.screen is UiScreen.START_FAILED
        assert state.error == "expected exactly two cameras, found 0"
        assert controller.press_key(13, None, view_model)
        state = settled()
        assert state.screen is UiScreen.PREPARATION
        assert state.can_prepare
    finally:
        runner.shutdown()
        hardware.close()


class StickSocket(FakeRemovableStorage):
    """One USB socket, which takes one stick after the other."""

    def __init__(self):
        super().__init__()
        self.ejections = 0

    def take_out(self):
        self._volumes.clear()

    def insert(self, root):
        root.mkdir(exist_ok=True)
        self._volumes[Path("/dev/fake1")] = StorageVolume(Path("/dev/fake1"), "exfat")
        self.root = root

    def mount(self, volume):
        self._require(volume)
        return mounted_volume(self.root)

    def unmount(self, volume, *, force=False):
        super().unmount(volume, force=force)
        self.ejections += 1


class ReadyChdkTransport(ChdkTransportStub):
    """Two cameras that can be prepared and focused."""

    def run(self, commands, *, connection=None):
        if any("get_zoom_steps" in command for command in commands):
            return ChdkProcessResult((), "1:return:20\n", "")
        if any("get_focus_ok" in command for command in commands):
            return ChdkProcessResult((), "1:return:1\n", "")
        return super().run(commands, connection=connection)


def test_the_next_book_goes_to_the_stick_that_is_inserted_then(tmp_path):
    socket = StickSocket()
    socket.insert(tmp_path / "first")
    hardware = HardwareApplication(socket, chdk_transport=ChdkTransportStub(), minimum_free_bytes=0)
    first = hardware.initialize()
    with pytest.raises(ApplianceStartupError, match="already initialized"):
        hardware.initialize()
    hardware.finish()
    assert socket.ejections == 1
    assert hardware.turn_off_cameras() == ("canon-2", "canon-1")

    socket.insert(tmp_path / "second")
    unfinished = a_book(tmp_path / "second", "book_2026-01-02_03", "open", "0007.jpg")
    second = hardware.initialize()
    assert first.state.value == "complete"
    assert second.state.value == "new"
    assert second.image_directory == unfinished
    assert second.next_even_page == 8
    hardware.finish()
    assert socket.ejections == 2
    hardware.close()
    assert socket.ejections == 2


def test_the_operator_is_told_to_leave_the_stick_while_it_is_ejected(tmp_path):
    shown = []

    class WatchedSocket(StickSocket):
        def unmount(self, volume, *, force=False):
            shown.append(events[-1].message)
            super().unmount(volume, force=force)

    events = []
    socket = WatchedSocket()
    socket.insert(tmp_path)
    hardware = HardwareApplication(
        socket,
        chdk_transport=ChdkTransportStub(),
        event_sink=events.append,
        minimum_free_bytes=0,
    )
    hardware.initialize()
    hardware.finish()
    assert shown == ["Ejecting storage; do not remove it yet"]
    assert events[-1].details["state"] == "complete"


def test_the_next_book_waits_for_a_stick_and_the_wait_can_be_ended(tmp_path):
    events = []
    socket = StickSocket()
    socket.insert(tmp_path)

    def end_the_program(_seconds):
        hardware.cancel_startup()

    waiter = StorageWaiter(socket, sleeper=end_the_program)
    hardware = HardwareApplication(
        socket,
        chdk_transport=ChdkTransportStub(),
        event_sink=events.append,
        minimum_free_bytes=0,
        waiter=waiter,
    )
    hardware.initialize()
    hardware.finish()
    socket.take_out()
    events.clear()
    with pytest.raises(StorageWaitCancelled):
        hardware.initialize()
    hardware.close()
    assert socket.ejections == 1
    assert events == []


def test_operator_goes_from_one_book_to_the_next_with_the_keypad(tmp_path):
    bridge = UiEventBridge()
    socket = StickSocket()
    socket.insert(tmp_path)
    hardware = HardwareApplication(
        socket,
        chdk_transport=ReadyChdkTransport(),
        event_sink=bridge,
        minimum_free_bytes=0,
    )
    hardware.waiter.interval = 0.01
    runner = ApplicationCommandRunner(hardware)
    view_model = ScannerViewModel(runner, bridge)
    controller = InputController()

    def reached(screen, *, busy=False):
        deadline = monotonic() + 5
        state = view_model.poll()
        while (state.screen, state.busy) != (screen, busy) and monotonic() < deadline:
            sleep(0.01)
            state = view_model.poll()
        assert (state.screen, state.busy) == (screen, busy)
        return state

    def press(digit):
        assert controller.press_key(256 + int(digit), None, view_model)
        controller.release_key(256 + int(digit))

    try:
        view_model.dispatch(ApplicationCommand.INITIALIZE)
        reached(UiScreen.PREPARATION)
        press("1")
        reached(UiScreen.FOCUS_CONFIRMATION)
        press("1")
        assert reached(UiScreen.CAPTURE).even_camera == "canon-2"
        press("5")
        finished = reached(UiScreen.COMPLETE)
        assert finished.can_turn_off_cameras
        press("2")
        reached(UiScreen.COMPLETE)
        socket.take_out()
        press("1")
        waiting = reached(UiScreen.STORAGE, busy=True)
        assert waiting.even_camera is None
        socket.insert(tmp_path)
        state = reached(UiScreen.PREPARATION)
        assert state.even_camera == "canon-2"
        assert not state.closing
        press("1")
        reached(UiScreen.FOCUS_CONFIRMATION)
        press("1")
        reached(UiScreen.CAPTURE)
        # The cameras were turned off after the first book, and not after this one.
        for digit in "13":
            press("5")
            reached(UiScreen.COMPLETE)
            socket.insert(tmp_path)
            press("1")
            reached(UiScreen.PREPARATION)
            press("1")
            state = reached(UiScreen.FOCUS_CHOICE)
            assert state.can_keep_focus and state.can_focus and state.can_switch_sides
            press(digit)
            assert not reached(UiScreen.CAPTURE).can_keep_focus
        press("5")
        reached(UiScreen.COMPLETE)
        press("9")
        assert view_model.poll().closing
    finally:
        hardware.cancel_startup()
        runner.shutdown()
        hardware.close()
    assert socket.ejections == 4


class PhotographingTransport(ReadyChdkTransport):
    """Two cameras that photograph a page on its side and note the zoom step they are set to."""

    def __init__(self):
        self.zoom_steps = {}

    def run(self, commands, *, connection=None):
        for command in commands:
            if "set_zoom(" in command:
                step = int(command.split("set_zoom(")[1].split(")")[0])
                self.zoom_steps.setdefault(connection.device, []).append(step)
            if command.startswith("rs "):
                Image.new("RGB", (400, 200), color="white").save(command.split('"')[1] + ".jpg")
        return super().run(commands, connection=connection)


def test_operator_sets_up_the_cameras_from_the_keyboard(tmp_path):
    bridge = UiEventBridge()
    transport = PhotographingTransport()
    hardware = HardwareApplication(
        RecordingStorage(tmp_path),
        chdk_transport=transport,
        event_sink=bridge,
        minimum_free_bytes=0,
    )
    runner = ApplicationCommandRunner(hardware)
    view_model = ScannerViewModel(runner, bridge)
    controller = InputController()

    def settled():
        deadline = monotonic() + 10
        while runner.busy and monotonic() < deadline:
            sleep(0.01)
        return view_model.poll()

    def press(*keys):
        for key in keys:
            assert controller.press_key(ord(key), key, view_model), key
            controller.release_key(ord(key))

    def saved():
        return json.loads((tmp_path / "pi-scan.conf").read_text(encoding="utf-8"))

    try:
        view_model.dispatch(ApplicationCommand.INITIALIZE)
        state = settled()
        assert (state.even_camera, state.odd_camera) == ("canon-2", "canon-1")
        assert state.can_test_cameras
        press("i", "i", "i", "u", "p", "h", "h", "l")
        state = view_model.poll()
        assert (state.even_zoom, state.odd_zoom) == ("6", "5.5")
        assert (state.even_shutter, state.odd_shutter) == ("1/18", "1/14")
        assert not (tmp_path / "pi-scan.conf").exists()

        press("3")
        state = settled()
        assert state.error is None
        assert state.even_test_preview and state.odd_test_preview
        assert transport.zoom_steps == {"device-2": [11], "device-1": [10]}
        assert saved() == {
            "canon-1": {"shutter": "1/14", "zoom": "5.5"},
            "canon-2": {"shutter": "1/18", "zoom": "6"},
        }

        press("+", "6")
        state = view_model.poll()
        assert state.enlarged
        for picture in state.pictures(UiScreen.PREPARATION):
            with Image.open(picture.photograph) as opened:
                assert picture.page_size == ImageOps.exif_transpose(opened).size

        press("5")
        state = settled()
        assert state.even_camera == "canon-1"
        assert (state.even_zoom, state.odd_shutter) == ("5.5", "1/18")
        press("o", "1")
        state = settled()
        assert state.screen is UiScreen.FOCUS_CONFIRMATION
        assert not state.enlarged
        assert saved()["canon-2"] == {"position": "odd", "shutter": "1/18", "zoom": "5.5"}
        assert transport.zoom_steps["device-2"] == [11, 10]
        assert controller.press_key(ord("i"), "i", view_model) is False
    finally:
        runner.shutdown()
        hardware.close()


class SharedPlace(FakeRemovableStorage):
    """One USB socket. Its sticks have the same name, so each is mounted at the same place."""

    def __init__(self, root):
        super().__init__()
        self.place = root / "mounted"
        self.stick = None
        self.device = "/dev/fake1"
        self.ejected = []

    def insert(self, stick, *, mounted=True, device="/dev/fake1"):
        self.pull()
        stick.mkdir(exist_ok=True)
        self.stick, self.device = stick, device
        volume = StorageVolume(Path(device), "vfat", label="SCANS")
        self._volumes = {volume.device_path: volume}
        if mounted:
            self.mount(volume)

    def pull(self):
        self._volumes = {}
        if self.place.exists():
            self.place.rename(self.stick)

    def mount(self, volume):
        self._require(volume)
        if not self.place.exists():
            self.stick.rename(self.place)
        volume = StorageVolume(
            volume.device_path, "vfat", label="SCANS", mount_points=(self.place,)
        )
        self._volumes[volume.device_path] = volume
        return volume

    def unmount(self, volume, *, force=False):
        self._require(volume)
        self.ejected.append((self.stick.name, str(volume.device_path.as_posix())))
        self.pull()
        super().__init__([replace(volume, mount_points=())])


def new_book(number=1):
    return f"book_{date.today().isoformat()}_{number:02d}"


def a_book(stick, name, state, *pages):
    """A book that was scanned earlier, and the note that tells whether it is finished."""
    (stick / name).mkdir(parents=True)
    for page in pages:
        (stick / name / page).write_bytes(b"an earlier book")
    (stick / "debug").mkdir()
    (stick / "debug" / "book.txt").write_text(f"{name} {state}\n", encoding="ascii")
    return stick / name


def files_of(folder):
    return {
        path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
    }


@pytest.fixture
def exchange(tmp_path):
    """A session on the stick `first`, and the stick `second` with a book and settings."""

    class Exchange:
        def __init__(self):
            self.first, self.second = tmp_path / "first", tmp_path / "second"
            self.socket = SharedPlace(tmp_path)
            self.cameras = PhotographingTransport()
            self.events = []
            self.hardware = HardwareApplication(
                self.socket,
                chdk_transport=self.cameras,
                event_sink=self.events.append,
                minimum_free_bytes=0,
            )

        def kinds(self):
            return [event.kind.value for event in self.events]

    exchange = Exchange()
    a_book(exchange.second, "book_2026-01-02_03", "open", "0000.jpg", "0001.jpg")
    (exchange.second / "debug" / "session.txt").write_text("0123456789abcdef\n", encoding="ascii")
    (exchange.second / "pi-scan.conf").write_text(
        '{"canon-2": {"position": "even", "zoom": "8"}, "canon-1": {"position": "odd"}}',
        encoding="utf-8",
    )
    exchange.socket.insert(exchange.first)
    exchange.hardware.initialize()
    yield exchange
    exchange.hardware.close()


@pytest.mark.parametrize(
    "command",
    [
        "prepare",
        "keep_focus",
        "focus",
        "capture",
        "rescan",
        "recover",
        "switch_sides",
        "test_cameras",
        "test_capture",
        "configure_camera",
        "save_debug_logs",
        "apply_update",
        "finish",
    ],
)
def test_a_command_leaves_an_exchanged_stick_alone(exchange, command):
    arguments = {
        "test_capture": ("canon-1",),
        "configure_camera": ("canon-1",),
    }.get(command, ())
    options = {"zoom": "7"} if command == "configure_camera" else {}
    before = files_of(exchange.second)
    exchange.socket.insert(exchange.second)
    with pytest.raises(StorageExchanged):
        getattr(exchange.hardware, command)(*arguments, **options)
    assert exchange.kinds()[-2:] == ["operation_failed", "storage_exchanged"]
    assert files_of(exchange.socket.place) == before
    assert exchange.socket.ejected == []

    session = exchange.hardware.initialize()
    assert (session.state.value, session.next_even_page) == ("new", 2)
    assigned = [event for event in exchange.events if event.kind.value == "cameras_assigned"][-1]
    assert assigned.details["even_zoom"] == "8"


def test_a_book_goes_on_with_the_stick_that_was_put_back(exchange):
    hardware, socket = exchange.hardware, exchange.socket
    hardware.prepare()
    hardware.focus()
    hardware.capture()
    socket.pull()
    exchange.events.clear()
    beeps = []
    exchange.cameras.run = lambda commands, connection=None: beeps.append(commands)
    with pytest.raises(StorageError, match="not inserted"):
        hardware.capture()
    del exchange.cameras.run
    assert [commands[0] for commands in beeps] == ["=play_sound(6); return true"] * 2
    assert exchange.kinds() == ["operation_failed"]
    assert exchange.events[0].message == "Capture failed"
    assert "insert it again" in exchange.events[0].details["error"]

    # Another program that used the stick kept its name occupied, and nothing mounted it.
    socket.insert(exchange.first, mounted=False, device="/dev/fake2")
    assert hardware.capture().even_page == 2
    hardware.finish()
    assert socket.ejected == [("first", "/dev/fake2")]
    pages = {path.name for path in (exchange.first / new_book()).glob("*.jpg")}
    assert pages == {"0000.jpg", "0001.jpg", "0002.jpg", "0003.jpg"}


def test_what_needs_no_stick_works_without_one(exchange):
    exchange.socket.pull()
    exchange.events.clear()
    exchange.hardware.configure_camera("canon-1", zoom="5", shutter="1/15")
    assert exchange.hardware.turn_off_cameras() == ("canon-2", "canon-1")
    assert exchange.kinds() == ["operation_started"]
    with pytest.raises(StorageError, match="not inserted"):
        exchange.hardware.configure_camera("canon-1", zoom="6")


def test_nothing_is_logged_on_the_stick_of_the_next_book(exchange):
    exchange.hardware.finish()
    before = files_of(exchange.second)
    exchange.socket.insert(exchange.second)
    exchange.hardware.turn_off_cameras()
    assert exchange.events[-1].message == "Cameras turned off"
    assert files_of(exchange.socket.place) == before


def test_closing_leaves_an_exchanged_stick_alone(exchange):
    before = files_of(exchange.second)
    exchange.socket.insert(exchange.second)
    exchange.hardware.close()
    assert exchange.socket.ejected == []
    assert files_of(exchange.socket.place) == before


def test_closing_ejects_the_stick_that_was_put_back(exchange):
    exchange.socket.insert(exchange.first, device="/dev/fake2")
    exchange.hardware.close()
    assert exchange.socket.ejected == [("first", "/dev/fake2")]


def test_operator_goes_on_with_an_exchanged_stick_from_the_keyboard(exchange):
    exchange.hardware.close()
    exchange.socket.insert(exchange.first)
    bridge = UiEventBridge()
    hardware = HardwareApplication(
        exchange.socket,
        chdk_transport=exchange.cameras,
        event_sink=bridge,
        minimum_free_bytes=0,
    )
    runner = ApplicationCommandRunner(hardware)
    view_model = ScannerViewModel(runner, bridge)
    controller = InputController()

    def settled():
        deadline = monotonic() + 10
        while runner.busy and monotonic() < deadline:
            sleep(0.01)
        return view_model.poll()

    def press(number, character=None):
        assert controller.press_key(number, character, view_model)
        controller.release_key(number)
        return settled()

    try:
        view_model.dispatch(ApplicationCommand.INITIALIZE)
        assert settled().next_even_page == 0
        for screen in (UiScreen.FOCUS_CONFIRMATION, UiScreen.CAPTURE):
            assert press(13).screen is screen
        before = files_of(exchange.second)
        exchange.socket.insert(exchange.second)
        state = press(32, " ")
        assert state.screen is UiScreen.STORAGE_EXCHANGED
        assert (state.next_even_page, state.error) == (None, None)
        assert state.can_initialize
        assert files_of(exchange.socket.place) == before
        assert not controller.press_key(32, " ", view_model)
        controller.release_key(32)
        state = press(13)
        assert (state.screen, state.next_even_page) == (UiScreen.PREPARATION, 2)
        assert state.even_zoom == "8"
        for _ in range(2):
            press(13)
        assert press(32, " ").last_even_page == 2
        images = exchange.socket.place / "book_2026-01-02_03"
        assert (images / "0000.jpg").read_bytes() == b"an earlier book"
        assert (images / "0003.jpg").is_file()
    finally:
        runner.shutdown()
        hardware.close()


class FocusingTransport(PhotographingTransport):
    """Two cameras that keep their zoom and a locked focus while they are switched on.

    A camera that is switched on again, or connected again, has another device number.
    """

    def __init__(self):
        super().__init__()
        self.numbers = {"canon-1": 1, "canon-2": 2}
        self.zoom = {}
        self.focused = {}
        self.pages = []
        self.turned_off = []

    def switch_off(self, serial):
        del self.numbers[serial]

    def switch_on(self, serial, number):
        self.numbers[serial] = number

    def run(self, commands, *, connection=None):
        if commands == ["list"]:
            listed = "".join(
                f"{place}:Canon A2500 b=bus-0 d=device-{number} v=0x4a9 p=0x3259 s={serial}\n"
                for place, (serial, number) in enumerate(sorted(self.numbers.items()), start=1)
            )
            return ChdkProcessResult((), listed, "")
        devices = {f"device-{number}": serial for serial, number in self.numbers.items()}
        if connection.device not in devices:
            raise ChdkCaptureError(f"{connection.device} is not connected")
        camera = connection.device
        for command in commands:
            for lock, step in re.findall(r"set_aflock\((\d)\)|set_zoom\((\d+)\)", command):
                if step:
                    self.zoom[camera] = int(step)
                else:
                    self.focused[camera] = self.zoom.get(camera) if lock == "1" else None
            if command.startswith("rs "):
                page = (devices[camera], command.split("-tv=")[1].split()[0])
                self.pages.append((*page, self.zoom[camera], self.focused[camera]))
            if command.startswith("d ROMLOG.LOG "):
                Path(command.split('"')[1]).write_text(
                    f"log of {devices[camera]}", encoding="utf-8"
                )
            if "PressPowerButton" in command:
                self.turned_off.append(devices[camera])
        return super().run(commands, connection=connection)


@pytest.fixture
def scanner(tmp_path):
    """A scanner that has done a book with other sides, zooms and shutters than the usual ones."""

    class Scanner:
        def __init__(self):
            self.socket = SharedPlace(tmp_path)
            self.cameras = FocusingTransport()
            self.events = []
            self.start_program()

        def start_program(self):
            self.hardware = HardwareApplication(
                self.socket,
                chdk_transport=self.cameras,
                event_sink=self.events.append,
                minimum_free_bytes=0,
            )

        def insert(self, name, settings=None):
            stick = tmp_path / name
            stick.mkdir()
            if settings is not None:
                (stick / "pi-scan.conf").write_text(json.dumps(settings), encoding="utf-8")
            self.socket.insert(stick)

        def start(self):
            """Begin a book, and tell how the cameras are set up for it."""
            self.hardware.initialize()
            assigned = [event for event in self.events if event.kind.value == "cameras_assigned"]
            return {
                side: tuple(
                    assigned[-1].details[f"{side}_{name}"] for name in ("camera", "zoom", "shutter")
                )
                for side in ("even", "odd")
            }

        def prepare(self):
            """Prepare the cameras, and tell whether their focus can be kept."""
            self.hardware.prepare()
            return self.events[-1].details["can_keep_focus"]

        def photograph(self):
            """Take the next pages, and tell the shutter, the zoom and the focus of each camera."""
            self.cameras.pages.clear()
            self.hardware.capture()
            return {serial: tuple(page) for serial, *page in self.cameras.pages}

        def books(self):
            """The pages in the folder of each book."""
            return {
                folder.name: sorted(path.name for path in folder.iterdir())
                for folder in sorted(self.socket.place.glob("book_*"))
            }

        def saved(self):
            path = self.socket.place / "pi-scan.conf"
            return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    scanner = Scanner()
    scanner.insert("first")
    scanner.start()
    scanner.hardware.switch_sides()
    scanner.hardware.configure_camera("canon-1", zoom="7", shutter="1/30")
    scanner.hardware.configure_camera("canon-2", zoom="6")
    assert not scanner.prepare()
    scanner.hardware.focus()
    assert scanner.photograph() == FIRST_BOOK
    yield scanner
    scanner.hardware.close()


FIRST_BOOK = {"canon-1": ("1/30", 13, 13), "canon-2": ("1/15", 11, 11)}
FIRST_SETUP = {"even": ("canon-1", "7", "1/30"), "odd": ("canon-2", "6", "1/15")}
FIRST_SETTINGS = {
    "canon-1": {"position": "even", "zoom": "7", "shutter": "1/30"},
    "canon-2": {"position": "odd", "zoom": "6", "shutter": "1/15"},
}


def test_the_next_book_goes_on_with_the_cameras_as_they_are(scanner):
    scanner.hardware.finish()
    scanner.insert("second")
    assert scanner.start() == FIRST_SETUP
    assert scanner.saved() is None
    scanner.cameras.zoom_steps.clear()
    assert scanner.prepare()
    assert scanner.saved() == FIRST_SETTINGS
    scanner.hardware.keep_focus()
    assert scanner.photograph() == FIRST_BOOK
    assert scanner.cameras.zoom_steps == {}

    # The settings are with the pages, also for a program that starts anew in this book.
    scanner.hardware.close()
    scanner.socket.insert(scanner.socket.stick)
    scanner.start_program()
    assert scanner.start() == FIRST_SETUP
    assert not scanner.prepare()


def test_the_next_book_can_go_on_the_same_stick_without_taking_it_out(scanner):
    scanner.hardware.finish()
    assert [volume.mounted for volume in scanner.socket.discover()] == [False]
    assert scanner.start() == FIRST_SETUP
    assert scanner.events[-1].details["next_even_page"] == 0
    assert scanner.prepare()
    scanner.hardware.keep_focus()
    assert scanner.photograph() == FIRST_BOOK
    assert scanner.books() == {
        new_book(1): ["0000.jpg", "0001.jpg"],
        new_book(2): ["0000.jpg", "0001.jpg"],
    }


def test_the_last_book_can_be_continued(scanner):
    scanner.hardware.finish()
    scanner.hardware.continue_book()
    assert scanner.events[-1].details["next_even_page"] == 2
    assert scanner.prepare()
    scanner.hardware.keep_focus()
    scanner.photograph()
    assert scanner.books() == {new_book(): ["0000.jpg", "0001.jpg", "0002.jpg", "0003.jpg"]}
    scanner.hardware.finish()
    scanner.start()
    assert scanner.events[-1].details["next_even_page"] == 0


def test_only_the_inserted_stick_tells_which_book_was_the_last(scanner):
    scanner.hardware.finish()
    scanner.insert("second")
    with pytest.raises(StorageError, match="no last book"):
        scanner.hardware.continue_book()
    assert scanner.events[-1].details["operation"] == "continue_book"
    assert scanner.start() == FIRST_SETUP
    assert scanner.events[-1].details["next_even_page"] == 0


def test_an_interrupted_book_goes_on_after_a_restart(scanner):
    scanner.hardware.close()
    scanner.start_program()
    scanner.start()
    assert scanner.events[-1].details["next_even_page"] == 2


def test_a_session_without_pages_leaves_no_folder(scanner):
    scanner.hardware.finish()
    for _ in range(2):
        scanner.start()
        assert scanner.hardware.runtime.application.image_directory.name == new_book(2)
        scanner.hardware.finish()
    scanner.start()
    assert list(scanner.books()) == [new_book()]
    scanner.hardware.finish()
    scanner.hardware.continue_book()
    assert scanner.events[-1].details["next_even_page"] == 2


def test_a_stick_that_takes_no_note_can_still_be_ejected(scanner):
    with patch.object(BookFolders, "_write", side_effect=OSError("input/output error")):
        scanner.hardware.finish()
    assert [volume.mounted for volume in scanner.socket.discover()] == [False]


@pytest.mark.parametrize("note", ["", "book_2026-01-02_03", "../first open", "\xff open"])
def test_a_damaged_note_leads_to_a_new_book(tmp_path, note):
    a_book(tmp_path, "book_2026-01-02_03", "open", "0000.jpg")
    (tmp_path / "debug" / "book.txt").write_bytes(note.encode("latin-1"))
    assert BookFolders(tmp_path).begin() == tmp_path / new_book()


def test_a_new_book_has_the_number_after_the_highest_of_the_day(tmp_path):
    (tmp_path / "debug").mkdir()
    for name in (new_book(2), new_book(11), "book_2001-01-01_40", "images", f"{new_book(50)} copy"):
        (tmp_path / name).mkdir()
    assert BookFolders(tmp_path).begin() == tmp_path / new_book(12)


def test_the_stick_holds_no_pictures_for_the_screen(scanner):
    scanner.hardware.finish()
    folder = scanner.socket.stick / "images" / ".pi-scan-previews"
    folder.mkdir(parents=True)
    for name in ("0000", "10001", "test-odd", "test-odd-original", "detail-even"):
        (folder / f"{name}.jpg").write_bytes(b"made for the screen")
    scanner.start()
    assert list((scanner.socket.place / "images").iterdir()) == []


def test_an_unknown_file_among_the_pictures_for_the_screen_is_left_alone(scanner):
    scanner.hardware.finish()
    folder = scanner.socket.stick / "images" / ".pi-scan-previews"
    folder.mkdir(parents=True)
    (folder / "0000.jpg").write_bytes(b"made for the screen")
    (folder / "notes.txt").write_bytes(b"not from Pi Scan")
    scanner.start()
    kept = scanner.socket.place / "images" / ".pi-scan-previews"
    assert [path.name for path in kept.iterdir()] == ["notes.txt"]


def test_a_program_that_was_closed_starts_with_the_stick_that_is_still_there(scanner):
    scanner.hardware.close()
    scanner.start_program()
    assert scanner.start() == FIRST_SETUP


def test_the_cameras_can_be_focused_again_for_the_next_book(scanner):
    scanner.hardware.finish()
    scanner.insert("second")
    scanner.start()
    assert scanner.prepare()
    scanner.cameras.focused.clear()
    scanner.hardware.focus()
    assert scanner.photograph() == FIRST_BOOK


def test_a_book_after_an_exchange_goes_on_with_the_cameras_as_they_are(scanner):
    scanner.insert("second")
    with pytest.raises(StorageExchanged):
        scanner.hardware.capture()
    assert scanner.start() == FIRST_SETUP
    assert scanner.prepare()
    scanner.hardware.keep_focus()
    assert scanner.photograph() == FIRST_BOOK
    assert scanner.saved() == FIRST_SETTINGS


def turn_off(scanner):
    scanner.hardware.turn_off_cameras()


def switch_one_off_and_on(scanner):
    scanner.cameras.switch_off("canon-2")
    scanner.cameras.switch_on("canon-2", 3)


@pytest.mark.parametrize("between", [turn_off, switch_one_off_and_on])
def test_a_camera_that_was_switched_off_is_focused_again(scanner, between):
    scanner.hardware.finish()
    between(scanner)
    scanner.insert("second")
    assert scanner.start() == FIRST_SETUP
    assert not scanner.prepare()
    with pytest.raises(InvalidSessionTransition):
        scanner.hardware.keep_focus()
    scanner.hardware.focus()
    assert scanner.photograph() == FIRST_BOOK


@pytest.mark.parametrize("names", [("canon-1",), ("canon-2",), ("canon-1", "canon-2")])
def test_a_book_goes_on_after_a_camera_was_switched_off_and_on(scanner, names):
    hardware, cameras = scanner.hardware, scanner.cameras
    for name in names:
        cameras.switch_off(name)
    with pytest.raises(CapturePairError):
        hardware.capture()
    sides = {"canon-1": "even", "canon-2": "odd"}
    missing = ", ".join(f"{sides[name]} (camera not found)" for name in names)
    with pytest.raises(SessionOperationError, match=re.escape(f"recover failed on: {missing}")):
        hardware.recover()
    assert scanner.events[-1].details["state"] == "capture_failed"

    for number, name in enumerate(names, start=3):
        cameras.switch_on(name, number)
    # A camera that was off has no focus, so it takes no page before the recovery.
    hardware.dismiss_failure()
    with pytest.raises(CapturePairError):
        hardware.capture()
    hardware.recover()
    assert scanner.events[-1].details == {
        "state": "ready",
        "next_even_page": 2,
        "can_keep_focus": False,
        "unfocused": [],
    }
    assert scanner.photograph() == FIRST_BOOK
    assert hardware.rescan().even_page == 2
    pages = sorted(path.name for path in (scanner.socket.place / new_book()).glob("*.jpg"))
    assert pages == ["0000.jpg", "0001.jpg", "0002.jpg", "0003.jpg"]
    assert scanner.saved() == FIRST_SETTINGS

    hardware.finish()
    scanner.insert("second")
    assert scanner.start() == FIRST_SETUP
    assert scanner.prepare()


def test_a_camera_that_was_off_before_the_preparation_gets_the_chosen_settings(scanner):
    scanner.hardware.finish()
    scanner.insert("second")
    scanner.start()
    scanner.hardware.configure_camera("canon-2", zoom="5", shutter="1/60")
    scanner.cameras.switch_off("canon-2")
    scanner.hardware.configure_camera("canon-2", shutter="1/125")
    missing = re.escape("prepare failed on: odd (camera not found)")
    with pytest.raises(SessionOperationError, match=missing):
        scanner.hardware.prepare()
    assert scanner.events[-1].details["state"] == "new"
    scanner.cameras.switch_on("canon-2", 3)
    # The other camera still has its focus, but a book needs that of both.
    scanner.cameras.zoom_steps.clear()
    assert not scanner.prepare()
    assert scanner.cameras.zoom_steps == {"device-3": [9]}
    scanner.hardware.focus()
    assert scanner.photograph() == {**FIRST_BOOK, "canon-2": ("1/125", 9, 9)}


def test_test_pictures_show_a_camera_again_that_was_switched_off(scanner):
    scanner.hardware.finish()
    scanner.insert("second")
    scanner.start()
    scanner.cameras.switch_off("canon-2")
    for number in (3, 4):
        scanner.cameras.pages.clear()
        with pytest.raises(SessionOperationError, match="odd \\(camera not found\\)"):
            scanner.hardware.test_cameras()
        assert scanner.cameras.pages == [("canon-1", "1/30", 13, 13)]
        scanner.cameras.switch_on("canon-2", number)
        scanner.hardware.test_cameras()
        # A camera that was off focuses by itself until both are focused.
        assert sorted(scanner.cameras.pages[1:]) == [
            ("canon-1", "1/30", 13, 13),
            ("canon-2", "1/15", 11, None),
        ]
        scanner.cameras.switch_off("canon-2")
    scanner.cameras.switch_on("canon-2", 5)
    assert not scanner.prepare()
    scanner.hardware.focus()
    assert scanner.photograph() == FIRST_BOOK


@pytest.mark.parametrize("before_scanning", [True, False])
def test_cameras_that_were_switched_off_and_on_can_be_turned_off(scanner, before_scanning):
    scanner.hardware.finish()
    if before_scanning:
        scanner.insert("second")
        scanner.start()
    scanner.cameras.switch_off("canon-2")
    missing = re.escape("turn off cameras failed on: odd (camera not found)")
    with pytest.raises(SessionOperationError, match=missing):
        scanner.hardware.turn_off_cameras()
    assert scanner.cameras.turned_off == ["canon-1"]
    scanner.cameras.switch_on("canon-2", 3)
    scanner.cameras.turned_off.clear()
    assert scanner.hardware.turn_off_cameras() == ("canon-1", "canon-2")
    assert scanner.cameras.turned_off == ["canon-1", "canon-2"]
    if not before_scanning:
        scanner.insert("second")
        scanner.start()
    assert not scanner.prepare()


@pytest.fixture
def operator(tmp_path):
    """The keys and the screen of a program that has found its stick and its cameras."""

    class Operator:
        def __init__(self):
            self.socket = SharedPlace(tmp_path)
            self.socket.insert(tmp_path / "stick")
            self.cameras = FocusingTransport()
            bridge = UiEventBridge()
            self.hardware = HardwareApplication(
                self.socket, chdk_transport=self.cameras, event_sink=bridge, minimum_free_bytes=0
            )
            self.runner = ApplicationCommandRunner(self.hardware)
            self.view_model = ScannerViewModel(self.runner, bridge)
            self.controller = InputController()
            self.view_model.dispatch(ApplicationCommand.INITIALIZE)
            assert self.settled().screen is UiScreen.PREPARATION

        def settled(self):
            deadline = monotonic() + 10
            while self.runner.busy and monotonic() < deadline:
                sleep(0.01)
            return self.view_model.poll()

        def press(self, *keys):
            """Press keys one after the other, and tell what the screen shows after them."""
            for key in keys:
                assert self.controller.press_key(ord(key), key, self.view_model), key
                self.controller.release_key(ord(key))
                self.settled()
            return self.view_model.state

    operator = Operator()
    yield operator
    operator.runner.shutdown()
    operator.hardware.close()


def test_operator_goes_on_after_a_camera_was_switched_off(operator):
    for screen in (UiScreen.FOCUS_CONFIRMATION, UiScreen.CAPTURE):
        assert operator.press("1").screen is screen
    scanned = operator.press(" ")
    assert scanned.last_even_page == 0

    operator.cameras.switch_off("canon-1")
    assert operator.press(" ").screen is UiScreen.ERROR
    state = operator.press("x")
    assert (state.screen, state.can_dismiss_failure) == (UiScreen.ERROR, True)
    assert state.error == "recover failed on: odd (camera not found)"

    operator.cameras.switch_on("canon-1", 3)
    state = operator.press("x")
    assert (state.screen, state.error) == (UiScreen.CAPTURE, None)
    for kept in ("even_camera", "odd_camera", "even_preview", "odd_preview", "can_rescan"):
        assert getattr(state, kept) == getattr(scanned, kept)
    assert operator.press(" ").last_even_page == 2


def test_operator_sets_up_the_cameras_after_one_was_switched_off(operator):
    operator.cameras.switch_off("canon-1")
    tested = operator.press("3")
    assert tested.screen is UiScreen.PREPARATION
    assert tested.error == "test capture failed on: odd (camera not found)"
    assert tested.even_test_preview is not None
    assert tested.odd_test_preview is None

    # The zoom is chosen while the camera is off.
    refused = operator.press("p", "p", "1")
    assert refused.screen is UiScreen.PREPARATION
    assert refused.error == "prepare failed on: odd (camera not found)"
    assert refused.even_test_preview == tested.even_test_preview
    assert (refused.odd_zoom, refused.can_prepare, refused.can_test_cameras) == ("6", True, True)

    operator.cameras.switch_on("canon-1", 3)
    tested = operator.press("3")
    assert (tested.screen, tested.error) == (UiScreen.PREPARATION, None)
    assert tested.odd_test_preview is not None
    for screen in (UiScreen.FOCUS_CONFIRMATION, UiScreen.CAPTURE):
        assert operator.press("1").screen is screen
    operator.cameras.pages.clear()
    assert operator.press(" ").last_even_page == 0
    assert sorted(operator.cameras.pages) == [
        ("canon-1", "1/15", 11, 11),
        ("canon-2", "1/15", 9, 9),
    ]


def test_operator_saves_the_log_of_a_camera_that_was_switched_off(operator):
    operator.press("1", "1", " ")
    operator.cameras.switch_off("canon-1")
    assert operator.press(" ").screen is UiScreen.ERROR
    state = operator.press("3")
    assert (state.screen, state.can_recover) == (UiScreen.ERROR, True)
    assert state.error == "debug log failed on: odd (camera not found)"

    operator.cameras.switch_on("canon-1", 3)
    state = operator.press("3")
    assert (state.screen, state.error) == (UiScreen.ERROR, None)
    assert state.status == "Camera debug log saved to odd-rom.log"
    debug = operator.socket.place / "debug"
    assert (debug / "even-rom.log").read_text(encoding="utf-8") == "log of canon-2"
    assert (debug / "odd-rom.log").read_text(encoding="utf-8") == "log of canon-1"

    # Without Recover this camera has no focus and takes no page.
    assert operator.press("1").screen is UiScreen.CAPTURE
    assert operator.press(" ").screen is UiScreen.ERROR
    assert operator.press("x").screen is UiScreen.CAPTURE
    assert operator.press(" ").last_even_page == 2


def test_operator_turns_off_a_camera_that_was_switched_off_and_on(operator):
    assert operator.press("1", "1", " ", "5").screen is UiScreen.COMPLETE
    operator.cameras.switch_off("canon-1")
    state = operator.press("2")
    assert state.screen is UiScreen.COMPLETE
    assert state.error == "turn off cameras failed on: odd (camera not found)"
    operator.cameras.switch_on("canon-1", 3)
    operator.cameras.turned_off.clear()
    state = operator.press("2")
    assert (state.screen, state.status) == (UiScreen.COMPLETE, "Cameras turned off")
    assert (state.error, state.can_initialize, state.can_turn_off_cameras) == (None, True, True)
    assert operator.cameras.turned_off == ["canon-2", "canon-1"]


def test_the_settings_of_the_next_stick_go_before_those_of_the_last_book(scanner):
    scanner.hardware.finish()
    scanner.insert("second", {"canon-1": {"position": "odd", "zoom": "8"}})
    assert scanner.start() == {"even": ("canon-2", "6", "1/15"), "odd": ("canon-1", "8", "1/30")}
    assert not scanner.prepare()
    assert scanner.saved() == {
        "canon-1": {"position": "odd", "zoom": "8", "shutter": "1/30"},
        "canon-2": {"position": "even", "zoom": "6", "shutter": "1/15"},
    }
    scanner.hardware.focus()
    assert scanner.photograph() == {"canon-1": ("1/30", 15, 15), "canon-2": ("1/15", 11, 11)}


def test_a_stick_with_the_same_zoom_lets_the_focus_be_kept(scanner):
    scanner.hardware.finish()
    settings = {
        "canon-1": {"position": "odd", "zoom": "7", "shutter": "1/8"},
        "canon-2": {"position": "even", "zoom": "6", "shutter": "1/15"},
    }
    scanner.insert("second", settings)
    assert scanner.start() == {"even": ("canon-2", "6", "1/15"), "odd": ("canon-1", "7", "1/8")}
    assert scanner.prepare()
    scanner.hardware.keep_focus()
    assert scanner.photograph() == {**FIRST_BOOK, "canon-1": ("1/8", 13, 13)}
    assert scanner.saved() == settings


def test_a_zoom_that_is_chosen_for_the_next_book_needs_a_new_focus(scanner):
    scanner.hardware.finish()
    scanner.insert("second")
    scanner.start()
    scanner.hardware.configure_camera("canon-2", zoom="5", shutter="1/60")
    scanner.cameras.pages.clear()
    scanner.hardware.test_cameras()
    # The test shot of the camera with the new zoom focuses by itself.
    assert sorted(scanner.cameras.pages) == [
        ("canon-1", "1/30", 13, 13),
        ("canon-2", "1/60", 9, None),
    ]
    assert not scanner.prepare()
    scanner.hardware.focus()
    assert scanner.photograph() == {**FIRST_BOOK, "canon-2": ("1/60", 9, 9)}


def test_a_start_that_fails_does_not_lose_the_cameras(scanner):
    scanner.hardware.finish()
    scanner.insert("second")
    with (
        patch.object(scanner.socket, "mount", side_effect=StorageError("not authorized")),
        pytest.raises(StorageError, match="not authorized"),
    ):
        scanner.hardware.initialize()
    # The list of cameras can be incomplete, although each is still connected.
    scanner.cameras.switch_off("canon-1")
    for _ in range(2):
        with pytest.raises(CameraAssignmentError, match="found 1"):
            scanner.hardware.initialize()
    scanner.cameras.switch_on("canon-1", 1)
    assert scanner.start() == FIRST_SETUP
    assert scanner.prepare()
    scanner.hardware.keep_focus()
    assert scanner.photograph() == FIRST_BOOK


def test_closing_does_not_eject_media_that_is_no_longer_attached(tmp_path):
    events = []
    storage = RecordingStorage(tmp_path)
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        event_sink=events.append,
        minimum_free_bytes=0,
        sleeper=lambda seconds: pytest.fail("closing must not wait for absent media"),
    )
    hardware.initialize()
    storage._volumes.clear()
    hardware.close()
    assert storage.ejections == 0
    assert not [event for event in events if event.kind.value == "hardware_warning"]


def test_closing_ejects_media_whose_presence_cannot_be_determined(tmp_path):
    class UnreadableStorage(RecordingStorage):
        readable = True

        def discover(self):
            if not self.readable:
                raise StorageError("lsblk failed")
            return super().discover()

    storage = UnreadableStorage(tmp_path)
    hardware = HardwareApplication(
        storage, chdk_transport=ChdkTransportStub(), minimum_free_bytes=0
    )
    hardware.initialize()
    storage.readable = False
    hardware.close()
    assert storage.ejections == 1


def test_hardware_application_close_is_terminal_before_initialization():
    hardware = HardwareApplication(
        FakeRemovableStorage(),
        chdk_transport=ChdkTransportStub(),
    )
    hardware.close()
    hardware.close()
    with pytest.raises(ApplianceStartupError, match="closed"):
        hardware.initialize()


def test_hardware_application_rejects_operations_after_close(tmp_path):
    class MountedStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

    hardware = HardwareApplication(
        MountedStorage([StorageVolume(Path("/dev/fake1"), "exfat")]),
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=GphotoTransportStub(),
        minimum_free_bytes=0,
    )
    hardware.initialize()
    hardware.close()
    with pytest.raises(ApplianceStartupError, match="closed"):
        hardware.prepare()


def test_hardware_application_startup_can_be_cancelled():
    storage = FakeRemovableStorage()
    waiter = None

    def cancel(_seconds):
        assert waiter is not None
        waiter.cancel()

    waiter = StorageWaiter(storage, sleeper=cancel)
    events = []
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        event_sink=events.append,
        waiter=waiter,
    )
    with pytest.raises(StorageWaitCancelled, match="cancelled"):
        hardware.initialize()
    assert events == []


def test_human_readable_error_log_is_written_beside_the_json_events(tmp_path):
    """Field staff read debug/error.log off the media, as they did with 1.5."""

    class MountedStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

    runtime = create_appliance(
        MountedStorage([StorageVolume(Path("/dev/fake1"), "exfat")]),
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=None,
    )
    runtime.application.initialize()
    lines = (tmp_path / "debug" / "error.log").read_text(encoding="utf-8").splitlines()
    assert lines
    assert all(" -- " in line for line in lines)
    assert any("Searching for cameras" in line for line in lines)


def test_update_archive_on_the_media_is_announced_and_installed(tmp_path):
    import zipfile

    archive = tmp_path / "pi-scan-update-9.9.archive"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("pi_scan-9.9.0-py3-none-any.whl", "wheel")

    class MountedStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

    events = []
    storage = MountedStorage([StorageVolume(Path("/dev/fake1"), "exfat")])
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=None,
        event_sink=events.append,
        minimum_free_bytes=0,
    )
    hardware.initialize()
    announcements = [event for event in events if event.kind.value == "update_available"]
    assert [event.details["version"] for event in announcements] == ["9.9"]

    with patch("pi_scan.appliance.apply_update", return_value="pi_scan-9.9.0-py3-none-any.whl"):
        assert hardware.apply_update() == "9.9"
    assert [volume.mounted for volume in storage.discover()] == [False]
    assert [event.kind.value for event in events][-1] == "update_applied"


def test_an_update_that_fails_is_reported(tmp_path):
    (tmp_path / "pi-scan-update-9.9.archive").write_bytes(b"not a zip archive")
    events = []
    storage = RecordingStorage(tmp_path)
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        event_sink=events.append,
        minimum_free_bytes=0,
    )
    hardware.initialize()
    with pytest.raises(UpdateError, match="could not read"):
        hardware.apply_update()
    assert events[-1].kind.value == "operation_failed"
    assert events[-1].message == "Update failed"
    assert events[-1].details["operation"] == "update"
    assert "pi-scan-update-9.9.archive" in events[-1].details["error"]
    assert storage.ejections == 0


def test_a_book_that_cannot_be_finished_because_of_the_media_is_reported(tmp_path):
    class BusyStorage(RecordingStorage):
        busy = True

        def unmount(self, volume, *, force=False):
            if self.busy:
                raise StorageError("target is busy")
            return super().unmount(volume, force=force)

    events = []
    storage = BusyStorage(tmp_path)
    hardware = HardwareApplication(
        storage,
        chdk_transport=ChdkTransportStub(),
        event_sink=events.append,
        minimum_free_bytes=0,
        force_eject_after=0,
    )
    hardware.initialize()
    with pytest.raises(StorageError, match="could not eject"):
        hardware.finish()
    assert events[-1].kind.value == "operation_failed"
    assert events[-1].message == "Finish failed"
    assert "target is busy" in events[-1].details["error"]

    storage.busy = False
    hardware.finish()
    assert events[-1].details["state"] == "complete"


def test_no_update_is_offered_when_the_media_carries_none(tmp_path):
    class MountedStorage(FakeRemovableStorage):
        def mount(self, volume):
            return mounted_volume(tmp_path)

    hardware = HardwareApplication(
        MountedStorage([StorageVolume(Path("/dev/fake1"), "exfat")]),
        chdk_transport=ChdkTransportStub(),
        gphoto_transport=None,
        minimum_free_bytes=0,
    )
    hardware.initialize()
    with pytest.raises(ApplianceStartupError, match="no application update"):
        hardware.apply_update()
    hardware.close()


OTHER_SIDES = {"canon-1": {"position": "odd"}, "canon-2": {"position": "even"}}


def sides_after_a_restart(scanner, saved, name, settings=None):
    """Start the program anew with another stick, and tell which camera has which side."""
    scanner.hardware.close()
    scanner.insert(name, settings)
    scanner.start_program()
    scanner.hardware.saved_sides = saved
    return {side: camera[0] for side, camera in scanner.start().items()}


def test_the_scanner_remembers_switched_sides_for_every_stick(scanner, tmp_path):
    saved = SavedSides(tmp_path / "state" / "camera-sides.json")
    before = sides_after_a_restart(scanner, saved, "second")
    assert saved.load() is None
    scanner.hardware.switch_sides()
    switched = {"even": before["odd"], "odd": before["even"]}
    assert saved.load() == switched
    assert sides_after_a_restart(scanner, saved, "empty") == switched
    stale = {
        before[side]: {"position": side, "zoom": "7", "shutter": "1/30"} for side in ("even", "odd")
    }
    assert sides_after_a_restart(scanner, saved, "stale", stale) == switched
    # Only the sides are those of the scanner, and the stick receives them with the pages.
    scanner.prepare()
    assert scanner.saved() == {
        switched[side]: {"position": side, "zoom": "7", "shutter": "1/30"}
        for side in ("even", "odd")
    }


def test_the_scanner_remembers_the_sides_that_were_used(scanner, tmp_path):
    saved = SavedSides(tmp_path / "camera-sides.json")
    used = {"even": "canon-2", "odd": "canon-1"}
    assert sides_after_a_restart(scanner, saved, "second", OTHER_SIDES) == used
    scanner.prepare()
    assert saved.load() == used


def test_remembered_sides_are_for_these_two_cameras_only(scanner, tmp_path):
    saved = SavedSides(tmp_path / "camera-sides.json")
    saved.save({CameraSide.EVEN: "canon-1", CameraSide.ODD: "canon-9"})
    assert sides_after_a_restart(scanner, saved, "second", OTHER_SIDES) == {
        "even": "canon-2",
        "odd": "canon-1",
    }


@pytest.mark.parametrize("text", ["", "[]", '{"even": "canon-1"}', '{"even": "a", "odd": "a"}'])
def test_unreadable_sides_are_named_and_replaced(scanner, tmp_path, text):
    path = tmp_path / "camera-sides.json"
    path.write_text(text, encoding="utf-8")
    saved = SavedSides(path)
    used = sides_after_a_restart(scanner, saved, "second", OTHER_SIDES)
    warnings = [event for event in scanner.events if event.details.get("component") == "sides"]
    assert len(warnings) == 1 and "could not be read" in warnings[0].message
    scanner.prepare()
    assert saved.load() == used


def test_scanning_goes_on_when_the_sides_cannot_be_saved(scanner, tmp_path):
    (tmp_path / "file").write_text("", encoding="utf-8")
    saved = SavedSides(tmp_path / "file" / "camera-sides.json")
    before = sides_after_a_restart(scanner, saved, "second")
    scanner.hardware.switch_sides()
    assert any("could not be saved" in event.message for event in scanner.events)
    assert scanner.saved()[before["even"]]["position"] == "odd"
    scanner.prepare()
    scanner.hardware.focus()


def test_the_sides_are_kept_with_the_state_of_the_account(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert default_sides_path() == tmp_path / "pi-scan" / "camera-sides.json"
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    expected = tmp_path / "home" / ".local" / "state" / "pi-scan" / "camera-sides.json"
    assert default_sides_path() == expected
