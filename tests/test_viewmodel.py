from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase

from pi_scan.commands import ApplicationCommand, ApplicationCommandRunner
from pi_scan.domain.configuration import LEGACY_SHUTTER_SEQUENCE, LEGACY_ZOOM_SEQUENCE
from pi_scan.domain.session import SessionOperationError
from pi_scan.events import ApplicationEvent, EventKind, JsonValue
from pi_scan.simulator import create_simulator
from pi_scan.viewmodel import (
    PageSignal,
    Picture,
    PreviewViewport,
    ScannerViewModel,
    ScannerViewState,
    UiEventBridge,
    UiScreen,
)


class UiEventBridgeTests(TestCase):
    def test_drains_events_in_order_and_honors_limit(self) -> None:
        bridge = UiEventBridge()
        bridge(ApplicationEvent(EventKind.DISCOVERY_STARTED, "one"))
        bridge(ApplicationEvent(EventKind.OPERATION_STARTED, "two"))
        self.assertEqual([event.message for event in bridge.drain(limit=1)], ["one"])
        self.assertEqual([event.message for event in bridge.drain()], ["two"])
        self.assertEqual(bridge.drain(), ())


class RecordingApplication:
    """Notes what is asked of it, and in which order."""

    def __init__(self) -> None:
        self.calls = []
        self.failure = None

    def configure_camera(self, identifier, *, zoom, shutter):
        self.calls.append((identifier, zoom, shutter))
        if self.failure is not None:
            raise self.failure

    def prepare(self):
        self.calls.append("prepare")

    def focus(self):
        self.calls.append("focus")

    def test_capture(self, identifier):
        self.calls.append(f"test {identifier}")


class CameraSettingTests(TestCase):
    READY = ScannerViewState(
        scanner_state="new",
        screen=UiScreen.PREPARATION,
        can_prepare=True,
        even_camera="canon-a",
        odd_camera="canon-b",
        even_backend="chdk",
        odd_backend="chdk",
    )

    def setUp(self) -> None:
        self.application = RecordingApplication()
        self.runner = ApplicationCommandRunner(self.application)
        self.addCleanup(self.runner.shutdown)
        self.view_model = ScannerViewModel(self.runner, UiEventBridge())
        self.view_model.state = self.READY

    def settled(self) -> ScannerViewState:
        deadline = monotonic() + 2
        while self.runner.busy and monotonic() < deadline:
            sleep(0.001)
        return self.view_model.poll()

    def test_each_direction_ends_at_its_last_value(self) -> None:
        for side in ("even", "odd"):
            for setting, values in (
                ("zoom", LEGACY_ZOOM_SEQUENCE),
                ("shutter", LEGACY_SHUTTER_SEQUENCE),
            ):
                with self.subTest(side=side, setting=setting):
                    name = f"{side}_{setting}"
                    self.view_model.state = replace(self.READY, **{name: values[0]})
                    self.assertFalse(self.view_model.step_setting(side, setting, -1))
                    for value in values[1:]:
                        self.assertTrue(self.view_model.step_setting(side, setting, 1))
                        self.assertEqual(
                            self.view_model.state, replace(self.READY, **{name: value})
                        )
                    self.assertFalse(self.view_model.step_setting(side, setting, 1))
                    for value in reversed(values[:-1]):
                        self.assertTrue(self.view_model.step_setting(side, setting, -1))
                        self.assertEqual(getattr(self.view_model.state, name), value)
        self.assertEqual(self.application.calls, [])

    def test_a_setting_cannot_be_changed_where_it_would_have_no_effect(self) -> None:
        for change in (
            {"busy": True},
            {"can_prepare": False},
            {"even_backend": "gphoto2"},
            {"even_camera": None},
        ):
            with self.subTest(change=change):
                state = replace(self.READY, **change)
                self.view_model.state = state
                self.assertFalse(self.view_model.step_setting("even", "zoom", 1))
                self.assertIs(self.view_model.state, state)

    def test_the_next_operation_saves_the_settings_on_the_screen_first(self) -> None:
        for _ in range(3):
            self.assertTrue(self.view_model.step_setting("even", "zoom", 1))
        self.assertTrue(self.view_model.step_setting("odd", "shutter", -1))
        self.assertEqual(self.application.calls, [])
        settings = [("canon-a", "6.5", "1/15"), ("canon-b", "5", "1/16")]
        self.view_model.test_capture("canon-b").result(timeout=2)
        self.assertEqual(self.application.calls, [*settings, "test canon-b"])
        self.settled()
        self.application.calls.clear()
        self.view_model.dispatch(ApplicationCommand.PREPARE).result(timeout=2)
        self.assertEqual(self.application.calls, [*settings, "prepare"])
        self.settled()
        self.application.calls.clear()
        self.view_model.state = replace(self.READY, can_prepare=False, can_focus=True)
        self.view_model.dispatch(ApplicationCommand.FOCUS).result(timeout=2)
        self.assertEqual(self.application.calls, ["focus"])

    def test_an_operation_does_not_run_with_settings_that_were_not_saved(self) -> None:
        self.view_model.step_setting("even", "zoom", 1)
        self.application.failure = OSError("media failed")
        with self.assertRaisesRegex(OSError, "media failed"):
            self.view_model.dispatch(ApplicationCommand.PREPARE).result(timeout=2)
        self.assertEqual(self.application.calls, [("canon-a", "5.5", "1/15")])
        # The choice stays on the screen, and the next operation tries again.
        self.assertEqual(self.settled().even_zoom, "5.5")
        self.application.failure = None
        self.application.calls.clear()
        self.view_model.dispatch(ApplicationCommand.PREPARE).result(timeout=2)
        self.assertEqual(
            self.application.calls,
            [("canon-a", "5.5", "1/15"), ("canon-b", "5", "1/15"), "prepare"],
        )

    def test_settings_can_be_saved_without_an_operation(self) -> None:
        self.view_model.step_setting("odd", "zoom", -1)
        self.view_model.save_settings()
        self.assertEqual(
            self.application.calls, [("canon-a", "5", "1/15"), ("canon-b", "4.5", "1/15")]
        )
        self.application.calls.clear()
        self.view_model.state = ScannerViewState()
        self.view_model.save_settings()
        self.assertEqual(self.application.calls, [])

    def test_a_step_removes_the_error_of_an_earlier_operation(self) -> None:
        self.view_model.state = replace(self.READY, error="camera does not answer")
        self.view_model.step_setting("even", "shutter", 1)
        self.assertIsNone(self.view_model.state.error)


class ScannerViewModelTests(TestCase):
    def test_hardware_warning_is_persistent_and_non_blocking(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            runner = ApplicationCommandRunner(create_simulator(Path(directory)))
            view_model = ScannerViewModel(runner, bridge)
            try:
                bridge(
                    ApplicationEvent(
                        EventKind.HARDWARE_WARNING,
                        "Foot pedal unavailable; use touch controls",
                    )
                )
                bridge(ApplicationEvent(EventKind.DISCOVERY_STARTED, "Finding cameras"))
                state = view_model.poll()
                self.assertEqual(state.warning, "Foot pedal unavailable; use touch controls")
                self.assertEqual(state.status, "Finding cameras")
                self.assertIsNone(state.error)
            finally:
                runner.shutdown()

    def test_storage_status_selects_storage_screen(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            runner = ApplicationCommandRunner(create_simulator(Path(directory)))
            view_model = ScannerViewModel(runner, bridge)
            try:
                bridge(
                    ApplicationEvent(
                        EventKind.STORAGE_STATUS,
                        "Insert one drive",
                        {"state": "no_volume", "volume_count": 0},
                    )
                )
                state = view_model.poll()
                self.assertEqual(state.screen, UiScreen.STORAGE)
                self.assertEqual(state.status, "Insert one drive")
            finally:
                runner.shutdown()

    def states_after(self, *events: ApplicationEvent):
        """The view state after each of these events."""
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            runner = ApplicationCommandRunner(create_simulator(Path(directory)))
            view_model = ScannerViewModel(runner, bridge)
            try:
                states = []
                for event in events:
                    bridge(event)
                    states.append(view_model.poll())
                return states
            finally:
                runner.shutdown()

    def test_the_words_of_the_camera_program_are_shown_unless_they_are_hidden(self) -> None:
        for output, show, expected in (
            ("even, odd: ERROR: no lens", True, "prepare failed\neven, odd: ERROR: no lens"),
            ("even, odd: ERROR: no lens", False, "prepare failed"),
            (None, True, "prepare failed"),
        ):
            with self.subTest(output=output, show=show):
                bridge = UiEventBridge()
                runner = ApplicationCommandRunner(None)  # type: ignore[arg-type]
                view_model = ScannerViewModel(runner, bridge, show_program_output=show)
                try:
                    bridge(
                        ApplicationEvent(
                            EventKind.OPERATION_FAILED,
                            "Prepare failed",
                            {"error": "prepare failed", "program_output": output},
                        )
                    )
                    self.assertEqual(view_model.poll().error, expected)
                    bridge(
                        ApplicationEvent(
                            EventKind.OPERATION_FAILED,
                            "Prepare failed",
                            {"error": "prepare failed", "program_output": "word " * 200},
                        )
                    )
                    self.assertLess(len(view_model.poll().error or ""), 230)
                finally:
                    runner.shutdown()

    def test_a_failed_start_can_be_repeated(self) -> None:
        _, failed, searching, started = self.states_after(
            ApplicationEvent(EventKind.STORAGE_STATUS, "Found removable storage"),
            ApplicationEvent(
                EventKind.OPERATION_FAILED,
                "Initialize failed",
                {"operation": "initialize", "error": "expected exactly two cameras, found 0"},
            ),
            ApplicationEvent(EventKind.DISCOVERY_STARTED, "Searching for cameras"),
            ApplicationEvent(EventKind.STATE_CHANGED, "started", {"state": "new"}),
        )
        self.assertEqual(failed.screen, UiScreen.START_FAILED)
        self.assertTrue(failed.can_initialize)
        self.assertEqual(failed.error, "expected exactly two cameras, found 0")
        self.assertEqual(searching.screen, UiScreen.START)
        self.assertFalse(searching.can_initialize)
        self.assertIsNone(searching.error)
        self.assertEqual(started.screen, UiScreen.PREPARATION)
        self.assertFalse(started.can_initialize)

    def test_a_repeated_start_that_waits_for_storage_shows_the_storage_screen(self) -> None:
        failed, waiting = self.states_after(
            ApplicationEvent(
                EventKind.OPERATION_FAILED, "Initialize failed", {"operation": "initialize"}
            ),
            ApplicationEvent(EventKind.STORAGE_STATUS, "Insert one removable storage device"),
        )
        self.assertTrue(failed.can_initialize)
        self.assertEqual(waiting.screen, UiScreen.STORAGE)
        self.assertFalse(waiting.can_initialize)

    def test_an_exchanged_disk_leaves_only_a_new_start(self) -> None:
        *_, scanning, _, exchanged = self.states_after(
            ApplicationEvent(EventKind.HARDWARE_WARNING, "no pedal", {"component": "gpio_pedal"}),
            ApplicationEvent(
                EventKind.CAMERAS_ASSIGNED,
                "Two cameras assigned",
                {"even_camera": "left", "even_backend": "chdk", "next_even_page": 4},
            ),
            ApplicationEvent(EventKind.STATE_CHANGED, "ready", {"state": "ready"}),
            ApplicationEvent(
                EventKind.OPERATION_FAILED,
                "Capture failed",
                {"operation": "capture", "error": "this is not the storage"},
            ),
            ApplicationEvent(EventKind.STORAGE_EXCHANGED, "The storage was exchanged"),
        )
        self.assertTrue(scanning.can_capture)
        self.assertEqual(
            exchanged,
            ScannerViewState(
                screen=UiScreen.STORAGE_EXCHANGED,
                status="The storage was exchanged",
                warning="no pedal",
                can_initialize=True,
            ),
        )

    def test_the_failure_of_another_operation_offers_no_new_start(self) -> None:
        *_, state = self.states_after(
            ApplicationEvent(EventKind.STATE_CHANGED, "started", {"state": "new"}),
            ApplicationEvent(
                EventKind.OPERATION_FAILED, "Test capture failed", {"operation": "test_capture"}
            ),
        )
        self.assertEqual(state.screen, UiScreen.PREPARATION)
        self.assertFalse(state.can_initialize)

    def test_the_signal_tells_when_the_pages_can_be_turned(self) -> None:
        for operation in ("capture", "rescan"):
            with self.subTest(operation=operation):
                bridge = UiEventBridge()
                model = ScannerViewModel(ApplicationCommandRunner(RecordingApplication()), bridge)
                details = {"operation": operation}
                self.assertIsNone(model.poll().page_signal)
                bridge(ApplicationEvent(EventKind.OPERATION_STARTED, "started", details))
                self.assertIs(model.poll().page_signal, PageSignal.WAIT)
                bridge(ApplicationEvent(EventKind.PAGES_PHOTOGRAPHED, "photographed"))
                self.assertIs(model.poll().page_signal, PageSignal.TURN)
                bridge(ApplicationEvent(EventKind.STATE_CHANGED, "state", {"state": "ready"}))
                self.assertIs(model.poll().page_signal, PageSignal.TURN)
                bridge(ApplicationEvent(EventKind.CAPTURE_SUCCEEDED, "captured", {}))
                self.assertIs(model.poll().page_signal, PageSignal.READY)
                bridge(ApplicationEvent(EventKind.OPERATION_STARTED, "started", details))
                bridge(ApplicationEvent(EventKind.OPERATION_FAILED, "failed", details))
                self.assertIsNone(model.poll().page_signal)

    def test_the_scanning_screen_begins_ready_and_shows_what_another_operation_does(self) -> None:
        bridge = UiEventBridge()
        model = ScannerViewModel(ApplicationCommandRunner(RecordingApplication()), bridge)
        bridge(ApplicationEvent(EventKind.STATE_CHANGED, "state", {"state": "ready_to_focus"}))
        self.assertIsNone(model.poll().page_signal)
        bridge(ApplicationEvent(EventKind.STATE_CHANGED, "state", {"state": "ready"}))
        self.assertIs(model.poll().page_signal, PageSignal.READY)
        ejecting = {"operation": "eject"}
        bridge(ApplicationEvent(EventKind.OPERATION_STARTED, "Ejecting storage", ejecting))
        self.assertIsNone(model.poll().page_signal)
        self.assertEqual(model.poll().status, "Ejecting storage")

    def test_a_new_search_drops_the_camera_warning_of_the_previous_one(self) -> None:
        search = ApplicationEvent(EventKind.DISCOVERY_STARTED, "Searching for cameras")
        pedal = ApplicationEvent(
            EventKind.HARDWARE_WARNING, "no pedal", {"component": "gpio_pedal"}
        )
        for component in ("chdk", "gphoto2"):
            with self.subTest(component=component):
                camera = ApplicationEvent(
                    EventKind.HARDWARE_WARNING, "a camera warning", {"component": component}
                )
                warned, searching = self.states_after(camera, search)
                self.assertEqual(warned.warning, "a camera warning")
                self.assertIsNone(searching.warning)
                _, warned, searching = self.states_after(pedal, camera, search)
                self.assertEqual(warned.warning, "a camera warning")
                self.assertEqual(searching.warning, "no pedal")

    def test_an_offered_update_belongs_to_the_media_that_carries_it(self) -> None:
        offered, other_media = self.states_after(
            ApplicationEvent(EventKind.UPDATE_AVAILABLE, "available", {"version": "3.0"}),
            ApplicationEvent(EventKind.STORAGE_STATUS, "Found removable storage"),
        )
        self.assertEqual(offered.update_version, "3.0")
        self.assertIsNone(other_media.update_version)

    def test_camera_setting_event_updates_the_assigned_side(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            runner = ApplicationCommandRunner(create_simulator(Path(directory)))
            view_model = ScannerViewModel(runner, bridge)
            try:
                bridge(
                    ApplicationEvent(
                        EventKind.CAMERAS_ASSIGNED,
                        "assigned",
                        {
                            "even_camera": "camera-a",
                            "odd_camera": "camera-b",
                            "even_backend": "chdk",
                            "odd_backend": "gphoto2",
                            "even_zoom": "5",
                            "odd_zoom": "5",
                            "even_shutter": "1/15",
                            "odd_shutter": "1/15",
                        },
                    )
                )
                bridge(
                    ApplicationEvent(
                        EventKind.CAMERA_SETTINGS_CHANGED,
                        "updated",
                        {"identifier": "camera-a", "zoom": "7.5", "shutter": "1/30"},
                    )
                )
                state = view_model.poll()
                self.assertEqual((state.even_zoom, state.even_shutter), ("7.5", "1/30"))
                self.assertEqual(state.odd_backend, "gphoto2")
            finally:
                runner.shutdown()

    def test_test_capture_event_updates_only_its_side_preview(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            runner = ApplicationCommandRunner(create_simulator(Path(directory)))
            view_model = ScannerViewModel(runner, bridge)
            try:
                bridge(
                    ApplicationEvent(
                        EventKind.TEST_CAPTURE_SUCCEEDED,
                        "test ready",
                        {"side": "odd", "preview": "/preview/test-odd.jpg"},
                    )
                )
                state = view_model.poll()
                self.assertEqual(state.odd_test_preview.path, "/preview/test-odd.jpg")
                self.assertIsNone(state.even_test_preview)
            finally:
                runner.shutdown()

    def test_test_shots_change_places_when_the_cameras_are_swapped(self) -> None:
        shots = [
            ApplicationEvent(
                EventKind.TEST_CAPTURE_SUCCEEDED,
                "test",
                {"side": side, "preview": f"test-{side}.jpg"},
            )
            for side in ("even", "odd")
        ]
        both = {"even_test_preview": "test-even.jpg", "odd_test_preview": "test-odd.jpg"}
        for details, even, odd in (
            (both, "test-even.jpg", "test-odd.jpg"),
            ({"odd_test_preview": "test-odd.jpg"}, None, "test-odd.jpg"),
            ({}, None, None),
        ):
            with self.subTest(details=details):
                *_, before, after = self.states_after(
                    *shots, ApplicationEvent(EventKind.CAMERAS_ASSIGNED, "swapped", details)
                )
                for name, path in (("even_test_preview", even), ("odd_test_preview", odd)):
                    picture = getattr(after, name)
                    self.assertEqual(picture and picture.path, path)
                    # The file has its former name, and the UI has to load it again.
                    self.assertNotEqual(picture, getattr(before, name))

    def test_the_first_pages_are_not_enlarged_like_the_test_shots(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            runner = ApplicationCommandRunner(create_simulator(Path(directory)))
            view_model = ScannerViewModel(runner, bridge)
            try:
                bridge(ApplicationEvent(EventKind.STATE_CHANGED, "new", {"state": "new"}))
                shot = {"side": "even", "preview": "test-even.jpg", "page_size": [3000, 4000]}
                bridge(ApplicationEvent(EventKind.TEST_CAPTURE_SUCCEEDED, "test", shot))
                view_model.poll()
                view_model.zoom_preview(1.25)
                bridge(ApplicationEvent(EventKind.STATE_CHANGED, "still new", {"state": "new"}))
                state = view_model.poll()
                self.assertEqual(state.viewport, PreviewViewport(1.25))

                bridge(
                    ApplicationEvent(EventKind.STATE_CHANGED, "ready", {"state": "ready_to_focus"})
                )
                state = view_model.poll()
                self.assertEqual(state.viewport, PreviewViewport())

                bridge(ApplicationEvent(EventKind.STATE_CHANGED, "ready", {"state": "ready"}))
                pair = {"even_page": 0, "even_preview": "0.jpg", "even_page_size": [3000, 4000]}
                bridge(ApplicationEvent(EventKind.CAPTURE_SUCCEEDED, "captured", pair))
                view_model.poll()
                view_model.zoom_preview(1.25)
                bridge(ApplicationEvent(EventKind.STATE_CHANGED, "busy", {"state": "capturing"}))
                bridge(ApplicationEvent(EventKind.STATE_CHANGED, "ready", {"state": "ready"}))
                bridge(ApplicationEvent(EventKind.CAPTURE_SUCCEEDED, "captured", pair))
                self.assertEqual(view_model.poll().viewport, PreviewViewport(1.25))
            finally:
                runner.shutdown()

    def test_a_screen_shows_its_own_pictures(self) -> None:
        tests = (Picture("test-even.jpg", 1), Picture("test-odd.jpg", 2))
        pages = (Picture("0.jpg", 3), Picture("1.jpg", 4))
        state = ScannerViewState(
            even_test_preview=tests[0],
            odd_test_preview=tests[1],
            even_preview=pages[0],
            odd_preview=pages[1],
            viewport=PreviewViewport(2.0),
        )
        own = {UiScreen.PREPARATION: tests, UiScreen.CAPTURE: pages}
        for screen in UiScreen:
            with self.subTest(screen=screen):
                shown = replace(state, screen=screen)
                self.assertEqual(shown.pictures(screen), own.get(screen, (None, None)))
                self.assertEqual(shown.has_pictures, screen in own)
                self.assertEqual(shown.enlarged, screen in own)
                self.assertFalse(replace(shown, viewport=PreviewViewport()).enlarged)

    def with_page(self, page_size: JsonValue = None) -> ScannerViewModel:
        """A view model with a page of 1000 by 2000 pixels in a place of 100 by 100."""
        runner = ApplicationCommandRunner(RecordingApplication())
        self.addCleanup(runner.shutdown)
        bridge = UiEventBridge()
        view_model = ScannerViewModel(runner, bridge)
        view_model.place = (100, 100)
        view_model.state = ScannerViewState(scanner_state="ready")
        details: dict[str, JsonValue] = {
            "even_preview": "0.jpg",
            "even_photograph": "/images/0000.jpg",
            "even_page_size": page_size or [1000, 2000],
        }
        bridge(ApplicationEvent(EventKind.CAPTURE_SUCCEEDED, "captured", details))
        view_model.poll()
        return view_model

    def test_a_page_is_enlarged_and_moved_until_it_is_reset(self) -> None:
        view_model = self.with_page()
        picture = view_model.state.even_preview
        self.assertEqual(
            (picture.page_size, picture.photograph), ((1000, 2000), "/images/0000.jpg")
        )
        # The page takes 50 by 100 pixels when it fits, and 20 times as many here.
        self.assertEqual(view_model.enlarge_preview((10, 0)).viewport.scale, 20.0)
        self.assertAlmostEqual(view_model.state.viewport.offset_x, 0.38)
        state = view_model.move_preview(50, -20)
        self.assertAlmostEqual(state.viewport.offset_x, 0.28)
        self.assertAlmostEqual(state.viewport.offset_y, 0.02)
        state = view_model.pan_preview(0.5, 0.0)
        self.assertAlmostEqual(state.viewport.offset_x, 0.38)
        self.assertEqual(view_model.zoom_preview(9.0).viewport.scale, 40.0)
        self.assertEqual(view_model.reset_preview().viewport, PreviewViewport())

    def test_a_page_of_unknown_size_is_not_enlarged(self) -> None:
        for page_size in ([1], ["a", 2], [0, 5], "large"):
            with self.subTest(page_size=page_size):
                view_model = self.with_page(page_size)
                self.assertEqual(view_model.state.even_preview.path, "0.jpg")
                self.assertEqual(view_model.zoom_preview(2.0).viewport, PreviewViewport())

    def test_a_picture_of_the_same_name_is_a_new_picture(self) -> None:
        test_shot = ApplicationEvent(
            EventKind.TEST_CAPTURE_SUCCEEDED, "test", {"side": "even", "preview": "test-even.jpg"}
        )
        pair = {"even_page": 2, "odd_page": 3, "even_preview": "2.jpg", "odd_preview": "3.jpg"}
        captured = ApplicationEvent(EventKind.CAPTURE_SUCCEEDED, "captured", pair)
        rescanned = ApplicationEvent(EventKind.CAPTURE_SUCCEEDED, "rescanned", pair)
        for events, fields in (
            ((test_shot, test_shot), ("even_test_preview",)),
            ((captured, rescanned), ("even_preview", "odd_preview")),
        ):
            earlier, later = self.states_after(*events)
            for name in fields:
                with self.subTest(name=name):
                    before, after = getattr(earlier, name), getattr(later, name)
                    self.assertEqual(before.path, after.path)
                    self.assertNotEqual(before, after)

    def test_an_event_without_pictures_keeps_the_shown_ones(self) -> None:
        captured, searching = self.states_after(
            ApplicationEvent(
                EventKind.CAPTURE_SUCCEEDED,
                "captured",
                {"even_page": 0, "odd_page": 1, "even_preview": "0.jpg", "odd_preview": "1.jpg"},
            ),
            ApplicationEvent(EventKind.STATE_CHANGED, "state", {"state": "ready"}),
        )
        self.assertEqual(captured.even_preview, searching.even_preview)
        self.assertEqual(captured.odd_preview, searching.odd_preview)

    def test_complete_async_simulator_workflow_updates_controls(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            application = create_simulator(Path(directory), event_sink=bridge)
            runner = ApplicationCommandRunner(application)
            view_model = ScannerViewModel(runner, bridge)
            try:
                view_model.dispatch(ApplicationCommand.INITIALIZE).result(timeout=2)
                state = view_model.poll()
                self.assertEqual(state.scanner_state, "new")
                self.assertEqual(state.screen, UiScreen.PREPARATION)
                self.assertTrue(state.can_prepare)
                self.assertEqual(state.odd_camera, "sim-odd")
                # Simulated cameras have no settings and take no test shots.
                self.assertFalse(state.can_test_cameras)
                self.assertIsNone(state.adjustable_camera("odd"))

                view_model.dispatch(ApplicationCommand.PREPARE).result(timeout=2)
                state = view_model.poll()
                self.assertEqual(state.scanner_state, "ready_to_focus")
                self.assertEqual(state.screen, UiScreen.FOCUS_CONFIRMATION)
                self.assertTrue(state.can_focus)
                self.assertTrue(state.can_switch_sides)

                view_model.dispatch(ApplicationCommand.FOCUS).result(timeout=2)
                state = view_model.poll()
                self.assertTrue(state.can_capture)
                self.assertEqual(state.screen, UiScreen.CAPTURE)

                view_model.dispatch(ApplicationCommand.CAPTURE).result(timeout=2)
                state = view_model.poll()
                self.assertEqual((state.last_even_page, state.last_odd_page), (0, 1))
                self.assertEqual(state.next_even_page, 2)
                self.assertTrue(Path(state.even_preview.path).exists())
                self.assertTrue(Path(state.odd_preview.path).exists())
                self.assertTrue(state.can_rescan)
                self.assertTrue(state.can_finish)
                view_model.zoom_preview(1.25)
                view_model.pan_preview(0.25, -0.25)
                self.assertTrue(view_model.state.enlarged)
                view_model.dispatch(ApplicationCommand.FINISH).result(timeout=2)
                state = view_model.poll()
                self.assertEqual(state.screen, UiScreen.COMPLETE)
                self.assertFalse(state.can_capture)
                self.assertTrue(state.can_initialize)
                self.assertEqual(state.viewport, PreviewViewport())

                view_model.dispatch(ApplicationCommand.INITIALIZE).result(timeout=2)
                state = view_model.poll()
                self.assertEqual(state.screen, UiScreen.PREPARATION)
                self.assertFalse(state.can_initialize)
                self.assertEqual(state.next_even_page, 2)
                view_model.dispatch(ApplicationCommand.PREPARE).result(timeout=2)
                self.assertEqual(view_model.poll().screen, UiScreen.FOCUS_CHOICE)
                view_model.dispatch(ApplicationCommand.KEEP_FOCUS).result(timeout=2)
                state = view_model.poll()
                self.assertTrue(state.can_capture)
                self.assertFalse(state.can_rescan)
                view_model.dispatch(ApplicationCommand.CAPTURE).result(timeout=2)
                state = view_model.poll()
                self.assertEqual((state.last_even_page, state.last_odd_page), (2, 3))
                self.assertTrue(state.can_rescan)
            finally:
                runner.shutdown()

    def a_book(self) -> tuple[ApplicationEvent, ...]:
        """The events of a book of one pair, after which the operator inspects the focus."""
        return (
            ApplicationEvent(EventKind.HARDWARE_WARNING, "no pedal", {"component": "gpio_pedal"}),
            ApplicationEvent(
                EventKind.CAMERAS_ASSIGNED,
                "assigned",
                {
                    "even_camera": "canon-a",
                    "odd_camera": "canon-b",
                    "even_backend": "chdk",
                    "odd_backend": "chdk",
                    "even_zoom": "7.5",
                    "next_even_page": 4,
                },
            ),
            ApplicationEvent(
                EventKind.TEST_CAPTURE_SUCCEEDED, "test", {"side": "even", "preview": "test.jpg"}
            ),
            ApplicationEvent(
                EventKind.STATE_CHANGED, "ready", {"state": "ready", "next_even_page": 6}
            ),
            ApplicationEvent(
                EventKind.CAPTURE_SUCCEEDED,
                "captured",
                {"even_page": 4, "odd_page": 5, "even_preview": "4.jpg", "odd_preview": "5.jpg"},
            ),
        )

    def test_the_operator_is_asked_whether_to_keep_a_focus_that_is_there(self) -> None:
        def changed(state, **details):
            return ApplicationEvent(EventKind.STATE_CHANGED, state, {"state": state, **details})

        asked, focused, usual = self.states_after(
            changed("ready_to_focus", can_keep_focus=True),
            changed("ready", can_keep_focus=False),
            changed("ready_to_focus", can_keep_focus=False),
        )
        self.assertEqual(asked.screen, UiScreen.FOCUS_CHOICE)
        self.assertTrue(asked.can_keep_focus and asked.can_focus and asked.can_switch_sides)
        self.assertEqual(focused.screen, UiScreen.CAPTURE)
        self.assertFalse(focused.can_keep_focus)
        self.assertEqual(usual.screen, UiScreen.FOCUS_CONFIRMATION)
        self.assertFalse(usual.can_keep_focus)
        self.assertTrue(usual.can_focus)

    def test_a_camera_that_could_not_focus_is_a_warning_until_that_is_settled(self) -> None:
        def changed(state, *unfocused):
            details = {"state": state, "can_keep_focus": True, "unfocused": list(unfocused)}
            return ApplicationEvent(EventKind.STATE_CHANGED, state, details)

        advice = " Place pages against the platen and focus again."
        pedal = ApplicationEvent(
            EventKind.HARDWARE_WARNING, "no pedal", {"component": "gpio_pedal"}
        )
        search = ApplicationEvent(EventKind.DISCOVERY_STARTED, "Searching for cameras")
        states = self.states_after(
            pedal,
            changed("ready_to_focus", "even"),
            changed("ready_to_focus", "odd"),
            changed("ready_to_focus", "even", "odd"),
            changed("ready"),
            changed("ready_to_focus", "even"),
            search,
        )
        self.assertEqual(
            [state.warning for state in states],
            [
                "no pedal",
                "The even camera could not focus." + advice,
                "The odd camera could not focus." + advice,
                "No camera could focus." + advice,
                "no pedal",
                "The even camera could not focus." + advice,
                "no pedal",
            ],
        )
        self.assertEqual(states[1].screen, UiScreen.FOCUS_CHOICE)
        self.assertTrue(states[1].can_keep_focus and states[1].can_focus)

    def test_a_finished_book_leaves_only_its_cameras_behind(self) -> None:
        *_, finished = self.states_after(
            *self.a_book(),
            ApplicationEvent(
                EventKind.STATE_CHANGED, "complete", {"state": "complete", "next_even_page": 6}
            ),
        )
        self.assertEqual(
            finished,
            ScannerViewState(
                status="complete",
                scanner_state="complete",
                screen=UiScreen.COMPLETE,
                even_camera="canon-a",
                odd_camera="canon-b",
                even_backend="chdk",
                odd_backend="chdk",
                warning="no pedal",
                can_initialize=True,
                can_continue_book=True,
                can_turn_off_cameras=True,
            ),
        )

    def test_the_last_book_can_be_continued(self) -> None:
        def after(*events: ApplicationEvent) -> tuple[bool, UiScreen]:
            *_, state = self.states_after(*self.a_book(), *events)
            return state.can_continue_book, state.screen

        finished = ApplicationEvent(
            EventKind.STATE_CHANGED, "complete", {"state": "complete", "next_even_page": 6}
        )
        failed = tuple(
            ApplicationEvent(
                EventKind.OPERATION_FAILED, "failed", {"operation": name, "error": "no storage"}
            )
            for name in ("initialize", "continue_book")
        )
        waiting = ApplicationEvent(EventKind.STORAGE_STATUS, "Insert storage")
        self.assertEqual(after(finished), (True, UiScreen.COMPLETE))
        for failure in failed:
            self.assertEqual(after(finished, waiting, failure), (True, UiScreen.START_FAILED))
        empty = ApplicationEvent(
            EventKind.STATE_CHANGED, "complete", {"state": "complete", "next_even_page": 0}
        )
        self.assertFalse(after(empty)[0])
        self.assertTrue(after(finished, waiting, *self.a_book(), empty)[0])

    def test_a_new_start_begins_without_the_cameras_of_the_previous_one(self) -> None:
        for kind in (EventKind.STORAGE_STATUS, EventKind.DISCOVERY_STARTED):
            with self.subTest(kind=kind):
                *_, started, failed = self.states_after(
                    *self.a_book(),
                    ApplicationEvent(EventKind.STATE_CHANGED, "complete", {"state": "complete"}),
                    ApplicationEvent(kind, "a new start", {"again": False}),
                    ApplicationEvent(
                        EventKind.OPERATION_FAILED,
                        "Initialize failed",
                        {"operation": "initialize", "error": "expected exactly two cameras"},
                    ),
                )
                for state in (started, failed):
                    self.assertIsNone(state.even_camera)
                    self.assertIsNone(state.odd_camera)
                    self.assertIsNone(state.next_even_page)
                    self.assertFalse(state.can_turn_off_cameras)
                    self.assertEqual(state.warning, "no pedal")
                self.assertFalse(started.can_initialize)
                self.assertTrue(failed.can_initialize)

    def test_a_search_that_is_made_again_leaves_the_session_on_the_screen(self) -> None:
        for scanner_state, screen in (
            ("new", UiScreen.PREPARATION),
            ("capture_failed", UiScreen.ERROR),
            ("failed", UiScreen.ERROR),
            ("complete", UiScreen.COMPLETE),
        ):
            with self.subTest(scanner_state=scanner_state):
                *_, before, searching, recovered = self.states_after(
                    *self.a_book(),
                    ApplicationEvent(
                        EventKind.STATE_CHANGED,
                        scanner_state,
                        {"state": scanner_state, "next_even_page": 6},
                    ),
                    ApplicationEvent(
                        EventKind.HARDWARE_WARNING, "a camera warning", {"component": "chdk"}
                    ),
                    ApplicationEvent(
                        EventKind.DISCOVERY_STARTED, "Searching for cameras", {"again": True}
                    ),
                    ApplicationEvent(
                        EventKind.STATE_CHANGED, "ready", {"state": "ready", "next_even_page": 6}
                    ),
                )
                self.assertEqual(before.screen, screen)
                self.assertEqual(
                    searching,
                    replace(before, status="Searching for cameras", warning="no pedal"),
                )
                # A book that is over has left nothing to rescan.
                self.assertEqual(recovered.can_rescan, scanner_state != "complete")

    def test_an_update_found_on_the_media_is_still_offered_after_the_search(self) -> None:
        *_, searching = self.states_after(
            ApplicationEvent(EventKind.STORAGE_STATUS, "Found removable storage"),
            ApplicationEvent(EventKind.UPDATE_AVAILABLE, "available", {"version": "3.0"}),
            ApplicationEvent(EventKind.DISCOVERY_STARTED, "Searching for cameras"),
        )
        self.assertEqual(searching.update_version, "3.0")

    def test_failure_event_exposes_recovery_controls(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            application = create_simulator(Path(directory), event_sink=bridge)
            runner = ApplicationCommandRunner(application)
            view_model = ScannerViewModel(runner, bridge)
            try:
                for command in (ApplicationCommand.INITIALIZE, ApplicationCommand.PREPARE):
                    view_model.dispatch(command).result(timeout=2)
                    view_model.poll()
                application.session.cameras.odd.connected = False
                with self.assertRaises(SessionOperationError):
                    view_model.dispatch(ApplicationCommand.FOCUS).result(timeout=2)
                state = view_model.poll()
                self.assertEqual(state.scanner_state, "failed")
                self.assertEqual(state.screen, UiScreen.ERROR)
                self.assertIsNotNone(state.error)
                self.assertTrue(state.can_recover)
                self.assertFalse(state.can_save_debug_logs)
            finally:
                runner.shutdown()

    def test_chdk_failure_exposes_debug_log_control(self) -> None:
        with TemporaryDirectory() as directory:
            bridge = UiEventBridge()
            runner = ApplicationCommandRunner(create_simulator(Path(directory)))
            view_model = ScannerViewModel(runner, bridge)
            try:
                bridge(
                    ApplicationEvent(
                        EventKind.CAMERAS_ASSIGNED,
                        "assigned",
                        {
                            "even_camera": "canon",
                            "odd_camera": "nikon",
                            "even_backend": "chdk",
                            "odd_backend": "gphoto2",
                        },
                    )
                )
                bridge(
                    ApplicationEvent(
                        EventKind.STATE_CHANGED,
                        "failed",
                        {"state": "failed"},
                    )
                )
                self.assertTrue(view_model.poll().can_save_debug_logs)
            finally:
                runner.shutdown()
