from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import sleep
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from pi_scan.application import PiScanApplication
from pi_scan.cameras.chdk.camera import ChdkCamera, ChdkCaptureSettings
from pi_scan.cameras.chdk.models import ChdkDevice
from pi_scan.cameras.chdk.transport import ChdkPtpTransport
from pi_scan.cameras.fake import SimulatedCamera
from pi_scan.domain.capture import CapturePairError
from pi_scan.domain.configuration import (
    CameraConfiguration,
    CameraSide,
    ScannerConfiguration,
    load_legacy_configuration,
)
from pi_scan.domain.session import (
    CameraAssignmentError,
    InvalidSessionTransition,
    SessionOperationError,
    SessionState,
)
from pi_scan.events import EventKind
from pi_scan.preview import PreviewError


def device(identifier: str, index: int) -> ChdkDevice:
    return ChdkDevice(
        index=index,
        model=f"Canon {identifier}",
        bus="bus-0",
        device=f"device-{index}",
        vendor_id="0x4a9",
        product_id="0x3259",
        serial_number=identifier,
        status="",
    )


class SwitchedCameras:
    """Two CHDK cameras, of which one that is switched on again has another device number.

    A search opens each camera, so no camera may be at work meanwhile.
    """

    def __init__(self) -> None:
        self.numbers = {"one": 1, "two": 2}
        self.sent: list[tuple[str, str]] = []
        self.searches = 0
        self.search_failure: Exception | None = None
        self.at_work: list[str] = []

    def switch_off(self, *names: str) -> None:
        for name in names:
            del self.numbers[name]

    def switch_on(self, *names: str) -> None:
        for name in names:
            self.numbers[name] = 3 + len(self.numbers)

    def search(self, transport) -> tuple[ChdkDevice, ...]:
        assert self.at_work == []
        self.searches += 1
        if self.search_failure is not None:
            raise self.search_failure
        return tuple(device(name, number) for name, number in self.numbers.items())

    def run(self, commands, *, connection):
        names = {f"device-{number}": name for name, number in self.numbers.items()}
        if connection.device not in names:
            raise RuntimeError("no answer")
        name, command = names[connection.device], commands[-1]
        self.at_work.append(name)
        sleep(0.02)
        self.sent.append((name, command))
        if command.startswith(("rs ", "d ROMLOG.LOG ")):
            target = Path(command.split('"')[1])
            if command.startswith("rs "):
                Image.new("RGB", (40, 20)).save(target.with_suffix(".jpg"))
            else:
                target.write_text(f"log of {name}", encoding="utf-8")
        self.at_work.remove(name)
        return type("Result", (), {"stdout": "1:return:10\n", "stderr": ""})()


class CamerasSwitchedOffAndOnTests(TestCase):
    """What addresses the cameras, apart from scanning, finds one again that was off."""

    def make_application(self, directory: str):
        cameras, events = SwitchedCameras(), []
        application = PiScanApplication(
            cameras,
            Path(directory) / "images",
            ScannerConfiguration({}),
            event_sink=events.append,
            device_discovery=cameras.search,
            diagnostics_directory=Path(directory) / "debug",
        )
        application.initialize()
        events.clear()
        return application, cameras, events

    # What the operator chooses, the sides that it is for, and what is then reported.
    OPERATIONS = (
        ("test_cameras", (), ("even", "odd"), ["Test capture started"]),
        ("test_capture", ("one",), ("odd",), ["Test capture started"]),
        ("test_capture", ("two",), ("even",), ["Test capture started"]),
        ("save_debug_logs", (), ("even", "odd"), []),
        ("turn_off_cameras", (), ("even", "odd"), []),
        ("prepare", (), ("even", "odd"), ["Prepare started"]),
    )
    DONE = {
        "test_cameras": ["Test shot captured for {side} camera"],
        "test_capture": ["Test shot captured for {side} camera"],
        "save_debug_logs": ["Camera debug log saved to {side}-rom.log"],
        "turn_off_cameras": ["Cameras turned off"],
        "prepare": ["Scanner state changed to ready_to_focus"],
    }

    def expected(self, operation: str, sides) -> list[str]:
        return sorted({text.format(side=side) for text in self.DONE[operation] for side in sides})

    def test_nothing_is_searched_for_while_the_cameras_answer(self) -> None:
        for operation, arguments, sides, started in self.OPERATIONS:
            with (
                self.subTest(operation=operation, arguments=arguments),
                TemporaryDirectory() as directory,
            ):
                application, cameras, events = self.make_application(directory)
                pair = application.session.cameras
                getattr(application, operation)(*arguments)
                messages = [event.message for event in events]
                self.assertEqual(
                    started + sorted(messages[len(started) :]),
                    started + self.expected(operation, sides),
                )
                self.assertEqual(cameras.searches, 1)
                self.assertEqual(
                    (application.session.cameras.even, application.session.cameras.odd),
                    (pair.even, pair.odd),
                )

    def test_a_camera_that_was_switched_off_and_on_is_found_again(self) -> None:
        names = {"even": "two", "odd": "one"}
        for off, found in (
            (("odd",), "Odd camera found"),
            (("even",), "Even camera found"),
            (("even", "odd"), "Both cameras found"),
        ):
            for operation, arguments, sides, started in self.OPERATIONS:
                if not set(off) <= set(sides):
                    continue
                with (
                    self.subTest(off=off, operation=operation, arguments=arguments),
                    TemporaryDirectory() as directory,
                ):
                    application, cameras, events = self.make_application(directory)
                    cameras.switch_off(*(names[side] for side in off))
                    cameras.switch_on(*(names[side] for side in off))
                    getattr(application, operation)(*arguments)
                    messages = [event.message for event in events]
                    before = [*started, "Searching for cameras", found]
                    self.assertEqual(
                        messages[: len(before)] + sorted(messages[len(before) :]),
                        before + self.expected(operation, sides),
                    )
                    self.assertEqual({name for name, _ in cameras.sent}, set(map(names.get, sides)))
                    self.assertEqual(cameras.searches, 2)
                    search = next(e for e in events if e.kind is EventKind.DISCOVERY_STARTED)
                    self.assertEqual(search.details, {"again": True})

    def test_only_the_camera_that_was_off_is_another_one_after_the_search(self) -> None:
        for operation, arguments in (("test_capture", ("one",)), ("test_cameras", ())):
            with self.subTest(operation=operation), TemporaryDirectory() as directory:
                application, cameras, _ = self.make_application(directory)
                application.configure_camera("one", zoom="7", shutter="1/30")
                before = application.session.cameras
                cameras.switch_off("one")
                cameras.switch_on("one")
                getattr(application, operation)(*arguments)
                after = application.session.cameras
                self.assertIs(after.even, before.even)
                self.assertEqual(after.odd.device.device, f"device-{cameras.numbers['one']}")
                self.assertEqual(
                    (after.odd.settings.zoom, after.odd.settings.shutter), ("7", "1/30")
                )
                # What follows has the address already.
                getattr(application, operation)(*arguments)
                application.prepare()
                self.assertEqual(cameras.searches, 2)

    def test_a_camera_that_is_off_is_missed_only_where_it_is_needed(self) -> None:
        with TemporaryDirectory() as directory:
            application, cameras, events = self.make_application(directory)
            cameras.switch_off("two")
            application.test_capture("one")
            self.assertEqual(cameras.searches, 1)
            for reason, failure in (
                ("camera not found", None),
                ("the search failed", RuntimeError("the search failed")),
            ):
                cameras.search_failure = failure
                for operation, name, done in (
                    ("test_cameras", "test capture", "Test shot captured for odd camera"),
                    ("save_debug_logs", "debug log", "Camera debug log saved to odd-rom.log"),
                    ("turn_off_cameras", "turn off cameras", None),
                    ("prepare", "prepare", None),
                ):
                    with self.subTest(reason=reason, operation=operation):
                        cameras.sent.clear()
                        events.clear()
                        with self.assertRaises(SessionOperationError) as raised:
                            getattr(application, operation)()
                        self.assertEqual(
                            str(raised.exception), f"{name} failed on: even ({reason})"
                        )
                        failed = next(e for e in events if e.kind is EventKind.OPERATION_FAILED)
                        self.assertEqual(failed.details["error"], str(raised.exception))
                        self.assertEqual(set(failed.details["camera_failures"]), {"even"})
                        messages = [event.message for event in events]
                        self.assertEqual(done is None, done not in messages)
                        self.assertNotIn("Cameras turned off", messages)
                        self.assertNotIn("Even camera found", messages)
                        self.assertEqual({name for name, _ in cameras.sent}, {"one"})
                        self.assertEqual(application.session.state, SessionState.NEW)
                with (
                    self.subTest(reason=reason),
                    self.assertRaisesRegex(RuntimeError, f"^{reason}$"),
                ):
                    application.test_capture("two")

    def test_nothing_is_prepared_until_both_cameras_are_there(self) -> None:
        def prepared():
            return sorted(name for name, command in cameras.sent if "set_zoom(" in command)

        with TemporaryDirectory() as directory:
            application, cameras, events = self.make_application(directory)
            cameras.switch_off("one", "two")
            missing = "even (camera not found), odd (camera not found)"
            for off, reasons, found in (
                ("two", missing, []),
                ("one", "odd (camera not found)", ["Even camera found"]),
            ):
                events.clear()
                with self.assertRaises(SessionOperationError) as raised:
                    application.prepare()
                self.assertEqual(str(raised.exception), f"prepare failed on: {reasons}")
                messages = [event.message for event in events]
                self.assertEqual(messages[:2], ["Prepare started", "Searching for cameras"])
                self.assertEqual(messages[2:-2], found)
                failure, state = events[-2:]
                self.assertEqual(failure.message, "Prepare failed")
                self.assertEqual(state.details["state"], "new")
                self.assertEqual(prepared(), [])
                cameras.switch_on(off)
                # The settings can still be chosen.
                application.configure_camera(off, zoom="6")
            application.prepare()
            self.assertEqual(prepared(), ["one", "two"])
            self.assertEqual(application.session.state, SessionState.READY_TO_FOCUS)

    def test_a_camera_that_is_there_but_fails_to_prepare_leads_to_the_recovery(self) -> None:
        with TemporaryDirectory() as directory:
            application, cameras, events = self.make_application(directory)
            cameras.switch_off("one")
            cameras.switch_on("one")
            run = cameras.run

            def without_chdk(commands, *, connection):
                if connection.device == f"device-{cameras.numbers['one']}":
                    raise RuntimeError("no CHDK")
                return run(commands, connection=connection)

            cameras.run = without_chdk
            with self.assertRaisesRegex(SessionOperationError, r"^prepare .+: odd \(no CHDK\)$"):
                application.prepare()
            self.assertEqual(events[-1].details["state"], "failed")

    def test_a_log_does_not_bring_a_camera_without_focus_back_into_the_book(self) -> None:
        with TemporaryDirectory() as directory:
            application, cameras, _ = self.make_application(directory)
            application.prepare()
            application.focus()
            cameras.switch_off("one")
            with self.assertRaises(CapturePairError):
                application.capture()
            cameras.switch_on("one")
            saved = application.save_debug_logs()
            self.assertEqual(
                [path.read_text(encoding="utf-8") for path in saved], ["log of two", "log of one"]
            )
            self.assertEqual(application.session.state, SessionState.CAPTURE_FAILED)
            application.dismiss_failure()
            with self.assertRaises(CapturePairError):
                application.capture()
            application.recover()
            self.assertEqual(application.capture().even_page, 0)


class ApplicationTests(TestCase):
    def make_romlog_application(self, directory: str, *, failing_device: str | None = None):
        class RomlogTransport:
            def run(self, commands, *, connection=None):
                if commands[0].startswith("d ROMLOG.LOG "):
                    if connection is not None and connection.device == failing_device:
                        raise RuntimeError("camera disconnected")
                    target = Path(commands[0].split('"')[1])
                    target.write_bytes(f"log from {connection.device}".encode())
                return type("Result", (), {"stdout": "", "stderr": ""})()

        root = Path(directory)
        events = []
        transport = RomlogTransport()
        cameras = (
            ChdkCamera(device("one", 1), transport),
            ChdkCamera(device("two", 2), transport),
        )
        application = PiScanApplication(
            transport,
            root / "images",
            ScannerConfiguration({}),
            event_sink=events.append,
            session_camera_discovery=lambda configuration: cameras,
            diagnostics_directory=root / "debug",
        )
        application.initialize()
        return application, events

    def test_saves_and_reports_both_chdk_debug_logs(self) -> None:
        with TemporaryDirectory() as directory:
            application, events = self.make_romlog_application(directory)
            saved = application.save_debug_logs()
            self.assertEqual({path.name for path in saved}, {"even-rom.log", "odd-rom.log"})
            self.assertTrue(all(path.read_bytes().startswith(b"log from") for path in saved))
            self.assertEqual(
                len([event for event in events if event.kind is EventKind.DEBUG_LOG_SAVED]),
                2,
            )

    def test_reports_successful_debug_log_when_other_camera_fails(self) -> None:
        with TemporaryDirectory() as directory:
            application, events = self.make_romlog_application(
                directory,
                failing_device="device-2",
            )
            with self.assertRaises(SessionOperationError):
                application.save_debug_logs()
            self.assertEqual(
                len([event for event in events if event.kind is EventKind.DEBUG_LOG_SAVED]),
                1,
            )
            failure = next(event for event in events if event.kind is EventKind.OPERATION_FAILED)
            self.assertEqual(failure.details["operation"], "debug_log")

    def make_test_shot_application(self, directory: str, *, failing=(), together: int = 1):
        """Two CHDK cameras; the first photographs a red page and the second a blue one.

        The cameras in `failing` do not answer. A shot waits until `together` cameras shoot.
        """
        shooting = Barrier(together, timeout=5)

        class TestShotTransport:
            def run(self, commands, *, connection=None):
                if "get_zoom_steps" in commands[-1] or "get_focus_ok" in commands[-1]:
                    return type("Result", (), {"stdout": "1:return:10\n", "stderr": ""})()
                if commands[-1].startswith("rs "):
                    if connection.device in failing:
                        raise RuntimeError(f"{connection.device} does not answer")
                    shooting.wait()
                    base = Path(commands[-1].split('"')[1])
                    colour = "red" if connection.device == "device-1" else "blue"
                    Image.new("RGB", (40, 20), color=colour).save(base.with_suffix(".jpg"))
                return type("Result", (), {"stdout": "", "stderr": ""})()

        events = []
        application = PiScanApplication(
            TestShotTransport(),
            Path(directory) / "images",
            ScannerConfiguration({}),
            event_sink=events.append,
            device_discovery=lambda selected: (device("one", 1), device("two", 2)),
        )
        application.initialize()
        return application, events

    def test_test_shots_change_sides_with_their_cameras(self) -> None:
        def colours(event) -> dict[str, str]:
            found = {}
            for side in ("even", "odd"):
                path = event.details.get(f"{side}_test_preview")
                if path is not None:
                    with Image.open(path) as opened:
                        red, _, blue = opened.convert("RGB").getpixel((10, 20))
                    found[side] = "red" if red > blue else "blue"
            return found

        def assignment(events):
            return [event for event in events if event.kind is EventKind.CAMERAS_ASSIGNED][-1]

        with TemporaryDirectory() as directory:
            application, events = self.make_test_shot_application(directory)
            cameras = application.session.cameras
            one_at = "even" if cameras.even.identity.identifier == "one" else "odd"
            two_at = "odd" if one_at == "even" else "even"
            application.swap_cameras()
            self.assertEqual(colours(assignment(events)), {})
            application.swap_cameras()

            application.test_capture("one")
            application.swap_cameras()
            self.assertEqual(colours(assignment(events)), {two_at: "red"})
            application.test_capture("two")
            application.swap_cameras()
            self.assertEqual(colours(assignment(events)), {one_at: "red", two_at: "blue"})

            application.initialize()
            application.swap_cameras()
            self.assertEqual(colours(assignment(events)), {})

    def test_cameras_are_swapped_even_if_a_test_shot_cannot_follow(self) -> None:
        with TemporaryDirectory() as directory:
            application, events = self.make_test_shot_application(directory)
            even = application.session.cameras.even
            application.test_capture("one").unlink()
            application.swap_cameras()
            self.assertIs(application.session.cameras.odd, even)
            failure, assigned, state = events[-3:]
            self.assertEqual(failure.kind, EventKind.OPERATION_FAILED)
            self.assertEqual(failure.details["operation"], "preview")
            self.assertEqual(assigned.kind, EventKind.CAMERAS_ASSIGNED)
            self.assertNotIn("even_test_preview", assigned.details)
            self.assertNotIn("odd_test_preview", assigned.details)
            self.assertEqual(state.kind, EventKind.STATE_CHANGED)

    def test_both_cameras_take_their_test_shots_at_the_same_time(self) -> None:
        with TemporaryDirectory() as directory:
            application, events = self.make_test_shot_application(directory, together=2)
            events.clear()
            application.test_cameras()
            started, *shots = events
            self.assertEqual(
                (started.kind, started.message),
                (EventKind.OPERATION_STARTED, "Test capture started"),
            )
            self.assertEqual({event.kind for event in shots}, {EventKind.TEST_CAPTURE_SUCCEEDED})
            self.assertEqual({event.details["side"] for event in shots}, {"even", "odd"})
            self.assertEqual({event.details["identifier"] for event in shots}, {"one", "two"})
            for event in shots:
                self.assertTrue(Path(event.details["preview"]).exists())
            self.assertEqual(application.session.state, SessionState.NEW)

    def test_one_camera_can_fail_its_test_shot_without_the_other(self) -> None:
        with TemporaryDirectory() as directory:
            application, events = self.make_test_shot_application(directory, failing={"device-2"})
            events.clear()
            side = (
                "even" if application.session.cameras.even.identity.identifier == "two" else "odd"
            )
            with self.assertRaises(SessionOperationError):
                application.test_cameras()
            _, shot, failure = events
            self.assertEqual(shot.kind, EventKind.TEST_CAPTURE_SUCCEEDED)
            self.assertEqual(shot.details["identifier"], "one")
            self.assertEqual(failure.kind, EventKind.OPERATION_FAILED)
            self.assertEqual(failure.message, "Test capture failed")
            self.assertEqual(
                failure.details["error"],
                f"test capture failed on: {side} (device-2 does not answer)",
            )
            self.assertEqual(
                failure.details["camera_failures"],
                {side: {"type": "RuntimeError", "error": "device-2 does not answer"}},
            )
            # With its own button it is plain which camera failed.
            with self.assertRaisesRegex(RuntimeError, "^device-2 does not answer$"):
                application.test_capture("two")
            self.assertEqual(events[-1].details["error"], "device-2 does not answer")

    def test_test_shots_need_a_chdk_camera_and_come_before_preparation(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, _ = self.make_application(directory)
            application.initialize()
            events.clear()
            with self.assertRaisesRegex(RuntimeError, "no CHDK camera"):
                application.test_cameras()
            application.prepare()
            with self.assertRaisesRegex(RuntimeError, "before preparation"):
                application.test_cameras()
            with self.assertRaisesRegex(RuntimeError, "before preparation"):
                application.test_capture("odd-serial")

    def test_a_test_shot_leaves_a_kept_focus_alone_until_the_zoom_changes(self) -> None:
        with TemporaryDirectory() as directory:
            application, _ = self.make_test_shot_application(directory)
            application.prepare()
            application.focus()
            application.finish()
            application.initialize()
            run, scripts = application.transport.run, []

            def noting(commands, *, connection=None):
                scripts.extend(command for command in commands if "set_" in command)
                return run(commands, connection=connection)

            application.transport.run = noting
            application.test_cameras()
            application.configure_camera("one", shutter="1/30")
            application.test_capture("one")
            self.assertEqual(scripts, [])
            application.configure_camera("one", zoom="6")
            application.test_cameras()
            self.assertEqual(len(scripts), 1)
            self.assertIn("set_zoom(5)", scripts[0])
            application.prepare()
            self.assertFalse(application.session.can_keep_focus)

    def test_test_shots_can_be_inspected_until_the_cameras_are_prepared(self) -> None:
        with TemporaryDirectory() as directory:
            application, events = self.make_test_shot_application(directory)
            with self.assertRaisesRegex(RuntimeError, "no picture"):
                application.inspect_detail(0.0, 0.0, (10, 16))
            application.test_capture("one")
            even_first = application.session.cameras.even.identity.identifier == "one"
            tested, empty = ("even", "odd") if even_first else ("odd", "even")
            application.inspect_detail(0.25, 0.0, (10, 16))
            ready = events[-1]
            self.assertEqual(ready.kind, EventKind.DETAIL_READY)
            self.assertEqual(ready.details[f"{tested}_detail_size"], [10, 16])
            self.assertEqual(ready.details["centre"], [0.25, 0.0])
            self.assertEqual(ready.details[f"{tested}_detail_page_size"], [20, 40])
            # Eight pixels remain on the left of the window, and two on the right.
            self.assertAlmostEqual(ready.details[f"{tested}_detail_centre"][0], 0.3)
            self.assertNotIn(f"{empty}_detail", ready.details)
            application.test_cameras()
            application.inspect_detail(0.0, 0.0, (10, 16))
            self.assertIn("even_detail", events[-1].details)
            self.assertIn("odd_detail", events[-1].details)
            Path(application.preview_generator.directory / "test-odd-original.jpg").unlink()
            with self.assertRaises(PreviewError):
                application.inspect_detail(0.0, 0.0, (10, 16))
            self.assertEqual(events[-1].message, "Inspect detail failed")
            application.prepare()
            with self.assertRaisesRegex(RuntimeError, "no picture"):
                application.inspect_detail(0.0, 0.0, (10, 16))

    def test_settings_that_do_not_change_are_not_saved_again(self) -> None:
        with TemporaryDirectory() as directory:
            application, events = self.make_test_shot_application(directory)
            path = Path(directory) / "pi-scan.conf"
            application.configuration_path = path
            events.clear()
            application.configure_camera("one", zoom="5", shutter="1/15")
            self.assertEqual(events, [])
            self.assertFalse(path.exists())
            application.configure_camera("one", zoom="5", shutter="1/30")
            self.assertEqual([event.kind for event in events], [EventKind.CAMERA_SETTINGS_CHANGED])
            saved = path.stat().st_mtime_ns
            application.configure_camera("one", zoom="5", shutter="1/30")
            self.assertEqual(len(events), 1)
            self.assertEqual(path.stat().st_mtime_ns, saved)

    def test_chdk_test_capture_creates_preview_without_scan_page(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            application, events = self.make_test_shot_application(directory)
            preview = application.test_capture("one")
            self.assertTrue(preview.exists())
            self.assertEqual(list((root / "images").glob("[0-9]*.jpg")), [])
            self.assertEqual(
                list(application.preview_generator.directory.glob(".pi-scan-test-*")),
                [],
            )
            event = next(item for item in events if item.kind is EventKind.TEST_CAPTURE_SUCCEEDED)
            self.assertEqual(event.details["identifier"], "one")

    def make_application(self, directory: str):
        events = []
        made: dict[str, tuple[SimulatedCamera, ChdkCaptureSettings]] = {}

        def discovery(transport):
            return (device("odd-serial", 1), device("even-serial", 2))

        def factory(chdk_device, transport, settings):
            camera = SimulatedCamera(chdk_device.identity.identifier)
            made[chdk_device.identity.identifier] = (camera, settings)
            return camera

        configuration = ScannerConfiguration(
            {
                "odd-serial": CameraConfiguration(
                    position=CameraSide.ODD, zoom="7.5", shutter="1/30"
                ),
                "even-serial": CameraConfiguration(position=CameraSide.EVEN),
            }
        )
        application = PiScanApplication(
            ChdkPtpTransport(),
            Path(directory),
            configuration,
            event_sink=events.append,
            device_discovery=discovery,
            camera_factory=factory,
        )
        return application, events, made

    def test_initialization_builds_configured_camera_pair(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, made = self.make_application(directory)
            session = application.initialize()
            self.assertEqual(session.cameras.odd.identity.identifier, "odd-serial")
            self.assertEqual(session.cameras.even.identity.identifier, "even-serial")
            odd_settings = made["odd-serial"][1]
            self.assertEqual((odd_settings.zoom, odd_settings.shutter), ("7.5", "1/30"))
            self.assertEqual(events[0].kind, EventKind.DISCOVERY_STARTED)
            self.assertEqual(events[0].details, {"again": False})
            self.assertEqual(events[1].kind, EventKind.CAMERAS_ASSIGNED)

    def test_initialization_can_accept_backend_independent_cameras(self) -> None:
        with TemporaryDirectory() as directory:
            cameras = [SimulatedCamera("one"), SimulatedCamera("two")]
            application = PiScanApplication(
                ChdkPtpTransport(),
                Path(directory),
                ScannerConfiguration({}),
                session_camera_discovery=lambda configuration: cameras,
            )
            session = application.initialize()
            self.assertEqual(
                {session.cameras.even.identity.identifier, session.cameras.odd.identity.identifier},
                {"one", "two"},
            )

    def test_service_drives_complete_workflow_and_emits_capture(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, _ = self.make_application(directory)
            application.initialize()
            application.prepare()
            application.focus()
            result = application.capture()
            self.assertEqual((result.even_page, result.odd_page), (0, 1))
            self.assertEqual(application.session.state, SessionState.READY)
            captures = [event for event in events if event.kind is EventKind.CAPTURE_SUCCEEDED]
            self.assertEqual(captures[0].details["even_page"], 0)

    def test_recovery_searches_for_the_cameras_with_the_settings_in_use(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, made = self.make_application(directory)
            application.initialize()
            application.swap_cameras()
            application.configuration = application.configuration.with_camera_settings(
                "odd-serial", zoom="8"
            )
            application.prepare()
            application.focus()
            application.capture()
            before = application.session.cameras
            before.odd.connected = False
            with self.assertRaises(CapturePairError):
                application.capture()
            events.clear()
            application.recover()
            self.assertEqual(
                [(event.kind, event.message) for event in events],
                [
                    (EventKind.OPERATION_STARTED, "Recover started"),
                    (EventKind.DISCOVERY_STARTED, "Searching for cameras"),
                    (
                        EventKind.OPERATION_STARTED,
                        "Both cameras found; preparing and focusing them",
                    ),
                    (EventKind.STATE_CHANGED, "Scanner state changed to ready"),
                ],
            )
            again = application.session.cameras
            self.assertIs(again.even, made["odd-serial"][0])
            self.assertIs(again.odd, made["even-serial"][0])
            self.assertIsNot(again.odd, before.odd)
            settings = made["odd-serial"][1]
            self.assertEqual((settings.zoom, settings.shutter), ("8", "1/30"))
            self.assertEqual(application.capture().even_page, 2)

    def test_a_recovery_that_misses_a_camera_changes_nothing(self) -> None:
        with TemporaryDirectory() as directory:
            cameras = [SimulatedCamera("one"), SimulatedCamera("two")]
            events, searches = [], []

            def search(configuration):
                searches.append(configuration)
                if not cameras:
                    raise RuntimeError("the search failed")
                return cameras

            application = PiScanApplication(
                ChdkPtpTransport(),
                Path(directory),
                ScannerConfiguration({}),
                event_sink=events.append,
                session_camera_discovery=search,
            )
            application.initialize()
            application.prepare()
            application.focus()
            with self.assertRaises(InvalidSessionTransition):
                application.recover()
            self.assertEqual(len(searches), 1)

            pair = application.session.cameras
            lost = cameras.pop()
            lost.connected = False
            with self.assertRaises(CapturePairError):
                application.capture()
            for reason in (r"recover failed on: even \(camera not found\)", "the search failed"):
                with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, reason):
                    application.recover()
                self.assertEqual(events[-2].message, "Recover failed")
                self.assertEqual(events[-1].details["state"], "capture_failed")
                self.assertIs(application.session.cameras, pair)
                cameras.clear()
            self.assertIs(searches[-1], application.configuration)
            application.dismiss_failure()
            self.assertEqual(application.session.state, SessionState.READY)

    def test_the_next_book_is_told_whether_the_focus_can_be_kept(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, _ = self.make_application(directory)

            def told():
                states = [event for event in events if event.kind is EventKind.STATE_CHANGED]
                events.clear()
                return [(item.details["state"], item.details["can_keep_focus"]) for item in states]

            application.initialize()
            application.prepare()
            with self.assertRaises(InvalidSessionTransition):
                application.keep_focus()
            failure = next(event for event in events if event.kind is EventKind.OPERATION_FAILED)
            self.assertEqual(failure.message, "Keep focus failed")
            refused = ("ready_to_focus", False)
            self.assertEqual(told(), [("new", False), refused, refused])
            application.focus()
            application.finish()
            events.clear()
            application.initialize()
            application.prepare()
            application.swap_cameras()
            application.keep_focus()
            offered = ("ready_to_focus", True)
            self.assertEqual(told(), [("new", False), offered, offered, ("ready", False)])
            self.assertEqual(application.capture().even_page, 0)

    def test_a_camera_that_could_not_focus_is_named(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, made = self.make_application(directory)
            application.initialize()
            application.prepare()
            odd = made["odd-serial"][0]
            odd.finds_focus = False
            application.focus()
            self.assertEqual(
                events[-1].message, "Scanner state changed to ready_to_focus; could not focus: odd"
            )
            self.assertEqual(events[-1].details["unfocused"], ["odd"])
            application.swap_cameras()
            self.assertEqual(events[-1].details["unfocused"], ["even"])
            odd.finds_focus = True
            application.focus()
            self.assertEqual(events[-1].details["state"], "ready")
            self.assertEqual(events[-1].details["unfocused"], [])

    def test_the_setup_is_that_of_the_book_before_until_the_cameras_are_found(self) -> None:
        with TemporaryDirectory() as directory:
            first, _, _ = self.make_application(directory)
            self.assertIsNone(first.setup)
            session = first.initialize()
            first.swap_cameras()
            setup = first.setup
            self.assertIs(setup.cameras, session.cameras)
            self.assertEqual(
                setup.configuration.cameras,
                {
                    "odd-serial": CameraConfiguration(CameraSide.EVEN, "7.5", "1/30"),
                    "even-serial": CameraConfiguration(CameraSide.ODD),
                },
            )
            cameras = []
            second = PiScanApplication(
                ChdkPtpTransport(),
                Path(directory),
                ScannerConfiguration({}),
                session_camera_discovery=lambda configuration: cameras,
                earlier=setup,
            )
            with self.assertRaises(CameraAssignmentError):
                second.initialize()
            self.assertIs(second.setup, setup)
            cameras.extend((SimulatedCamera("odd-serial"), SimulatedCamera("even-serial")))
            second.initialize()
            self.assertIs(second.setup.cameras.even, cameras[0])
            # Also a book that ends before the preparation passes the sides on.
            self.assertEqual(
                second.setup.configuration.camera("odd-serial").position, CameraSide.EVEN
            )

    def make_application_on_disk(self, directory: str, saved: str | None):
        events = []
        path = Path(directory) / "pi-scan.conf"
        if saved is not None:
            path.write_text(saved, encoding="utf-8")
        cameras = [SimulatedCamera("one"), SimulatedCamera("two")]
        application = PiScanApplication.from_legacy_paths(
            ChdkPtpTransport(),
            Path(directory) / "images",
            path,
            event_sink=events.append,
            session_camera_discovery=lambda configuration: cameras,
        )
        application.initialize()
        return application, events, path, cameras

    def test_prepare_saves_the_sides_and_the_settings_that_the_file_lacks(self) -> None:
        even, odd = CameraSide.EVEN, CameraSide.ODD
        for saved, expected in (
            (None, {"one": CameraConfiguration(odd), "two": CameraConfiguration(even)}),
            (
                '{"one": {"position": "even", "zoom": "7"}, "other": {"zoom": "9"}}',
                {
                    "one": CameraConfiguration(even, "7"),
                    "two": CameraConfiguration(odd),
                    "other": CameraConfiguration(None, "9"),
                },
            ),
        ):
            with self.subTest(saved=saved), TemporaryDirectory() as directory:
                application, _, path, _ = self.make_application_on_disk(directory, saved)
                self.assertEqual(path.exists(), saved is not None)
                application.prepare()
                self.assertEqual(load_legacy_configuration(path).cameras, expected)
                self.assertEqual(application.configuration.cameras, expected)

    def test_prepare_leaves_a_file_alone_that_names_what_is_in_use(self) -> None:
        saved = '{"two":{"position":"odd","zoom":"5","shutter":"1/15","serial":"7"},'
        saved += '"one":{"position":"even","zoom":"6"},"other":{"position":"even"}}'
        with TemporaryDirectory() as directory:
            application, _, path, _ = self.make_application_on_disk(directory, saved)
            application.prepare()
            self.assertEqual(path.read_text(encoding="utf-8"), saved)

    def test_prepare_leaves_the_cameras_alone_when_it_cannot_save(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, _, cameras = self.make_application_on_disk(directory, None)
            with (
                patch(
                    "pi_scan.application.save_legacy_configuration",
                    side_effect=OSError("media failed"),
                ),
                self.assertRaisesRegex(OSError, "media failed"),
            ):
                application.prepare()
            self.assertFalse(any(camera.prepared for camera in cameras))
            failure, state = events[-2:]
            self.assertEqual(failure.message, "Prepare failed")
            self.assertEqual(state.details["state"], "new")
            application.prepare()
            self.assertTrue(all(camera.prepared for camera in cameras))

    def test_a_failure_in_the_work_with_the_cameras_is_audible(self) -> None:
        with TemporaryDirectory() as directory:
            application, _ = self.make_test_shot_application(directory)
            sent = []

            def noting(commands, *, connection=None):
                sent.append((commands, connection.device))

            application.transport.run = noting
            tone = ["=play_sound(6); return true"]
            for operation in ("prepare", "keep_focus", "focus", "capture", "rescan", "recover"):
                with self.subTest(operation=operation):
                    sent.clear()
                    application.report_failure(operation, RuntimeError("no answer"))
                    self.assertEqual(sorted(sent), [(tone, "device-1"), (tone, "device-2")])
            sent.clear()
            application.report_failure("finish", RuntimeError("no answer"))
            self.assertEqual(sent, [])

    def test_failure_event_contains_camera_diagnostics(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, made = self.make_application(directory)
            application.initialize()
            application.prepare()
            application.focus()
            made["odd-serial"][0].failure = RuntimeError("disconnected")
            with self.assertRaises(CapturePairError):
                application.capture()
            failure = next(event for event in events if event.kind is EventKind.OPERATION_FAILED)
            self.assertEqual(failure.details["operation"], "capture")
            self.assertIn("odd", failure.details["camera_failures"])

    def test_capture_preflight_runs_before_either_camera(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, made = self.make_application(directory)
            application.initialize()
            application.prepare()
            application.focus()
            application.before_capture = lambda: (_ for _ in ()).throw(RuntimeError("drive full"))
            with self.assertRaisesRegex(RuntimeError, "drive full"):
                application.capture()
            self.assertEqual(made["odd-serial"][0].capture_count, 0)
            self.assertEqual(made["even-serial"][0].capture_count, 0)
            failure = next(event for event in events if event.kind is EventKind.OPERATION_FAILED)
            self.assertEqual(failure.details["operation"], "capture")

    def test_missing_legacy_configuration_uses_defaults(self) -> None:
        with TemporaryDirectory() as directory:
            application = PiScanApplication.from_legacy_paths(
                ChdkPtpTransport(),
                Path(directory) / "images",
                Path(directory) / "missing.conf",
            )
            self.assertEqual(application.configuration, ScannerConfiguration({}))

    def test_swap_updates_and_persists_camera_roles(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, _ = self.make_application(directory)
            session = application.initialize()
            path = Path(directory) / "pi-scan.conf"
            application.swap_cameras(save_to=path)
            self.assertEqual(session.cameras.even.identity.identifier, "odd-serial")
            persisted = path.read_text(encoding="utf-8")
            self.assertIn('"position": "even"', persisted)
            self.assertEqual(events[-2].kind, EventKind.CAMERAS_ASSIGNED)

    def test_swap_uses_default_appliance_configuration_path(self) -> None:
        with TemporaryDirectory() as directory:
            application, _, _ = self.make_application(directory)
            path = Path(directory) / "pi-scan.conf"
            application.configuration_path = path
            application.initialize()
            application.swap_cameras()
            self.assertTrue(path.exists())

    def test_swap_persistence_failure_restores_camera_roles_and_configuration(self) -> None:
        with TemporaryDirectory() as directory:
            application, events, _ = self.make_application(directory)
            session = application.initialize()
            original_pair = session.cameras
            original_configuration = application.configuration
            with (
                patch(
                    "pi_scan.application.save_legacy_configuration",
                    side_effect=OSError("media failed"),
                ),
                self.assertRaisesRegex(OSError, "media failed"),
            ):
                application.swap_cameras(save_to=Path(directory) / "pi-scan.conf")
            self.assertEqual(session.cameras, original_pair)
            self.assertEqual(application.configuration, original_configuration)
            self.assertEqual(events[-1].kind, EventKind.OPERATION_FAILED)
            self.assertEqual(events[-1].message, "Swap cameras failed")
            self.assertEqual(events[-1].details["operation"], "swap_cameras")
            self.assertEqual(events[-1].details["error"], "media failed")

    def test_configure_chdk_camera_updates_runtime_and_persists(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pi-scan.conf"
            chdk_cameras = {}

            def factory(chdk_device, transport, settings):
                camera = ChdkCamera(chdk_device, transport, settings=settings)
                chdk_cameras[chdk_device.identity.identifier] = camera
                return camera

            application = PiScanApplication(
                ChdkPtpTransport(),
                Path(directory) / "images",
                ScannerConfiguration({}),
                device_discovery=lambda transport: (device("one", 1), device("two", 2)),
                camera_factory=factory,
                configuration_path=path,
            )
            application.initialize()
            selected = application.configure_camera("one", zoom="8", shutter="1/30")
            self.assertEqual((selected.zoom, selected.shutter), ("8", "1/30"))
            self.assertEqual(chdk_cameras["one"].settings.zoom, "8")
            self.assertEqual(load_legacy_configuration(path).camera("one"), selected)

    def test_setting_persistence_failure_restores_runtime_camera_settings(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pi-scan.conf"
            cameras = {}

            def factory(chdk_device, transport, settings):
                camera = ChdkCamera(chdk_device, transport, settings=settings)
                cameras[chdk_device.identity.identifier] = camera
                return camera

            application = PiScanApplication(
                ChdkPtpTransport(),
                Path(directory) / "images",
                ScannerConfiguration({}),
                device_discovery=lambda transport: (device("one", 1), device("two", 2)),
                camera_factory=factory,
                configuration_path=path,
            )
            application.initialize()
            original_configuration = application.configuration
            original_settings = cameras["one"].settings
            with (
                patch(
                    "pi_scan.application.save_legacy_configuration",
                    side_effect=OSError("media failed"),
                ),
                self.assertRaisesRegex(OSError, "media failed"),
            ):
                application.configure_camera("one", zoom="8", shutter="1/30")
            self.assertEqual(cameras["one"].settings, original_settings)
            self.assertEqual(application.configuration, original_configuration)

    def test_camera_settings_are_locked_after_preparation(self) -> None:
        with TemporaryDirectory() as directory:
            application, _, _ = self.make_application(directory)
            application.initialize()
            application.prepare()
            with self.assertRaisesRegex(RuntimeError, "before preparation"):
                application.configure_camera("odd-serial", zoom="8")
