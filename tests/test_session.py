from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pi_scan.cameras.base import CameraIdentity
from pi_scan.cameras.fake import FakeCamera
from pi_scan.domain.capture import CapturePairError
from pi_scan.domain.configuration import (
    CameraConfiguration,
    CameraSide,
    ScannerConfiguration,
)
from pi_scan.domain.session import (
    CameraAssignmentError,
    CameraNotFound,
    CameraPair,
    InvalidSessionTransition,
    ScannerSession,
    SessionOperationError,
    SessionState,
    assign_camera_pair,
)


class SessionFakeCamera(FakeCamera):
    def __init__(self, identifier: str, **kwargs) -> None:
        super().__init__(identifier, **kwargs)
        self.prepare_count = 0
        self.focus_count = 0
        self.prepare_failure = None
        self.holds_focus = False
        self.finds_focus = True

    def continue_from(self, earlier) -> None:
        self.holds_focus = earlier.holds_focus

    def probe(self) -> None:
        pass

    def prepare(self) -> None:
        self.prepare_count += 1
        self.holds_focus = False
        if self.prepare_failure is not None:
            raise self.prepare_failure

    def autofocus_and_lock(self) -> bool:
        self.focus_count += 1
        self.holds_focus = True
        return self.finds_focus


class CameraAssignmentTests(TestCase):
    def test_uses_persisted_legacy_positions(self) -> None:
        first = SessionFakeCamera("first")
        second = SessionFakeCamera("second")
        configuration = ScannerConfiguration(
            {
                "first": CameraConfiguration(position=CameraSide.EVEN),
                "second": CameraConfiguration(position=CameraSide.ODD),
            }
        )
        pair = assign_camera_pair([first, second], configuration)
        self.assertIs(pair.even, first)
        self.assertIs(pair.odd, second)

    def test_assigns_missing_side_to_new_camera(self) -> None:
        known = SessionFakeCamera("known")
        new = SessionFakeCamera("new")
        configuration = ScannerConfiguration(
            {"known": CameraConfiguration(position=CameraSide.ODD)}
        )
        pair = assign_camera_pair([new, known], configuration)
        self.assertIs(pair.odd, known)
        self.assertIs(pair.even, new)

    def test_preserves_legacy_discovery_order_when_no_positions_exist(self) -> None:
        first = SessionFakeCamera("first")
        second = SessionFakeCamera("second")
        pair = assign_camera_pair([first, second], ScannerConfiguration({}))
        self.assertIs(pair.odd, first)
        self.assertIs(pair.even, second)

    def test_cameras_keep_their_sides_unless_the_settings_name_others(self) -> None:
        even, odd = CameraSide.EVEN, CameraSide.ODD
        earlier = {"one": even, "two": odd}
        for connected, named, expected in (
            (("one", "two"), {}, ("one", "two")),
            (("two", "one"), {}, ("one", "two")),
            (("two", "one"), {"one": odd, "two": even}, ("two", "one")),
            # One side in the settings leaves the other side to the other camera.
            (("one", "two"), {"one": odd}, ("two", "one")),
            # The settings are about cameras that are not connected.
            (("one", "two"), {"other": odd}, ("one", "two")),
            # A new camera takes the place of the one that it replaces.
            (("new", "two"), {}, ("new", "two")),
            (("new", "one"), {}, ("one", "new")),
            (("one", "new"), {"new": even}, ("new", "one")),
        ):
            with self.subTest(connected=connected, named=named):
                pair = assign_camera_pair(
                    [SessionFakeCamera(identifier) for identifier in connected],
                    self.sides(named),
                    earlier=self.sides(earlier),
                )
                found = (pair.even.identity.identifier, pair.odd.identity.identifier)
                self.assertEqual(found, expected)

    def sides(self, positions) -> ScannerConfiguration:
        return ScannerConfiguration(
            {
                identifier: CameraConfiguration(position=side)
                for identifier, side in positions.items()
            }
        )

    def test_each_camera_goes_on_with_its_own_focus(self) -> None:
        even, odd = SessionFakeCamera("one"), SessionFakeCamera("two")
        even.holds_focus = True
        # The sides differ, and one camera is another one.
        replaced, same = SessionFakeCamera("new"), SessionFakeCamera("one")
        CameraPair(even=replaced, odd=same).continue_from(CameraPair(even=even, odd=odd))
        self.assertTrue(same.holds_focus)
        self.assertFalse(replaced.holds_focus)

    def test_a_new_search_gives_each_camera_its_side_back(self) -> None:
        pair = CameraPair(even=SessionFakeCamera("one"), odd=SessionFakeCamera("two"))
        found = [SessionFakeCamera(identifier) for identifier in ("other", "two", "one")]
        again, missing = pair.found_among(found, tuple(CameraSide))
        self.assertIs(again.even, found[2])
        self.assertIs(again.odd, found[1])
        self.assertEqual(missing, {})

    def test_a_side_whose_camera_a_new_search_misses_keeps_the_one_that_it_had(self) -> None:
        pair = CameraPair(even=SessionFakeCamera("one"), odd=SessionFakeCamera("two"))
        one, two, other = (SessionFakeCamera(name) for name in ("one", "two", "other"))
        # gPhoto2 also lists a camera that came back without CHDK, with the same serial.
        without_chdk = SessionFakeCamera("two")
        without_chdk._identity = CameraIdentity("two", "Simulated camera", "gphoto2")
        even, odd = CameraSide.EVEN, CameraSide.ODD
        for case, found, expected, missed in (
            ("no even camera", [two], (pair.even, two), {even}),
            ("another odd camera", [one, other], (one, pair.odd), {odd}),
            ("odd camera without CHDK", [one, without_chdk], (one, pair.odd), {odd}),
            ("no cameras", [], (pair.even, pair.odd), {even, odd}),
        ):
            with self.subTest(case=case):
                again, missing = pair.found_among(found, (even, odd))
                self.assertIs(again.even, expected[0])
                self.assertIs(again.odd, expected[1])
                self.assertEqual(set(missing), missed)
                for reason in missing.values():
                    self.assertIsInstance(reason, CameraNotFound)
                    self.assertEqual(str(reason), "camera not found")

    def test_a_search_for_one_side_says_nothing_about_the_other(self) -> None:
        pair = CameraPair(even=SessionFakeCamera("one"), odd=SessionFakeCamera("two"))
        one, two = SessionFakeCamera("one"), SessionFakeCamera("two")
        for found in ([one, two], [two]):
            with self.subTest(found=len(found)):
                again, missing = pair.found_among(found, (CameraSide.ODD,))
                self.assertIs(again.even, pair.even)
                self.assertIs(again.odd, two)
                self.assertEqual(missing, {})

    def test_rejects_duplicate_position(self) -> None:
        cameras = [SessionFakeCamera("one"), SessionFakeCamera("two")]
        configuration = ScannerConfiguration(
            {
                "one": CameraConfiguration(position=CameraSide.ODD),
                "two": CameraConfiguration(position=CameraSide.ODD),
            }
        )
        with self.assertRaises(CameraAssignmentError):
            assign_camera_pair(cameras, configuration)


class ScannerSessionTests(TestCase):
    def test_finish_closes_session_against_more_captures(self) -> None:
        with TemporaryDirectory() as directory:
            session, _, _ = self.make_session(directory)
            session.prepare()
            session.focus()
            session.finish()
            self.assertEqual(session.state, SessionState.COMPLETE)
            with self.assertRaises(InvalidSessionTransition):
                session.capture()

    def make_session(self, directory: str):
        even = SessionFakeCamera("even", files={".jpg": b"even"})
        odd = SessionFakeCamera("odd", files={".jpg": b"odd"})
        pair = assign_camera_pair(
            [odd, even],
            ScannerConfiguration(
                {
                    "even": CameraConfiguration(position=CameraSide.EVEN),
                    "odd": CameraConfiguration(position=CameraSide.ODD),
                }
            ),
        )
        return ScannerSession(pair, Path(directory)), even, odd

    def test_full_prepare_focus_capture_workflow(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            session.prepare()
            self.assertEqual(session.state, SessionState.READY_TO_FOCUS)
            session.focus()
            self.assertEqual(session.state, SessionState.READY)
            result = session.capture()
            self.assertEqual((result.even_page, result.odd_page), (0, 1))
            self.assertEqual(session.next_even_page, 2)
            self.assertEqual((even.prepare_count, odd.prepare_count), (1, 1))
            self.assertEqual((even.focus_count, odd.focus_count), (1, 1))

    def test_the_focus_of_the_book_before_can_be_kept(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            even.holds_focus = odd.holds_focus = True
            self.assertFalse(session.can_keep_focus)
            with self.assertRaisesRegex(InvalidSessionTransition, "current state is new"):
                session.keep_focus()
            self.assertEqual(session.state, SessionState.NEW)
            session.prepare()
            self.assertEqual((even.prepare_count, odd.prepare_count), (0, 0))
            self.assertTrue(session.can_keep_focus)
            session.keep_focus()
            self.assertEqual(session.state, SessionState.READY)
            self.assertFalse(session.can_keep_focus)
            self.assertEqual((even.focus_count, odd.focus_count), (0, 0))
            self.assertEqual(session.capture().even_page, 0)

    def test_a_camera_that_could_not_focus_leaves_the_choice_to_the_operator(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, _ = self.make_session(directory)
            even.finds_focus = False
            session.prepare()
            self.assertEqual(session.unfocused, ())
            session.focus()
            self.assertEqual(session.state, SessionState.READY_TO_FOCUS)
            self.assertEqual(session.unfocused, (CameraSide.EVEN,))
            session.swap_cameras()
            self.assertEqual(session.unfocused, (CameraSide.ODD,))
            session.swap_cameras()
            even.finds_focus = True
            session.focus()
            self.assertEqual((session.state, session.unfocused), (SessionState.READY, ()))

    def test_a_book_can_go_on_with_a_camera_that_could_not_focus(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            even.finds_focus = odd.finds_focus = False
            session.prepare()
            for _ in range(2):
                session.focus()
                self.assertEqual(set(session.unfocused), set(CameraSide))
                self.assertTrue(session.can_keep_focus)
                session.keep_focus()
                self.assertEqual((session.state, session.unfocused), (SessionState.READY, ()))
                even.failure = RuntimeError("camera stopped")
                with self.assertRaises(CapturePairError):
                    session.capture()
                even.failure = None
                # The recovery focuses as well.
                session.recover(session.cameras)
                self.assertEqual(set(session.unfocused), set(CameraSide))
            session.keep_focus()
            self.assertEqual(session.capture().even_page, 0)

    def test_cameras_that_hold_their_focus_can_be_focused_again(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            even.holds_focus = odd.holds_focus = True
            session.prepare()
            session.focus()
            self.assertEqual(session.state, SessionState.READY)
            self.assertEqual((even.focus_count, odd.focus_count), (1, 1))

    def test_the_focus_is_kept_with_both_cameras_or_not_at_all(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            even.holds_focus = True
            session.prepare()
            self.assertEqual((even.prepare_count, odd.prepare_count), (0, 1))
            self.assertFalse(session.can_keep_focus)
            with self.assertRaisesRegex(InvalidSessionTransition, "do not hold a focus"):
                session.keep_focus()
            self.assertEqual(session.state, SessionState.READY_TO_FOCUS)
            session.focus()
            self.assertEqual((even.focus_count, odd.focus_count), (1, 1))

    def test_capture_failure_does_not_advance_pages_and_can_retry(self) -> None:
        with TemporaryDirectory() as directory:
            session, _, odd = self.make_session(directory)
            session.prepare()
            session.focus()
            odd.failure = RuntimeError("camera disconnected")
            with self.assertRaises(CapturePairError):
                session.capture()
            self.assertEqual(session.state, SessionState.CAPTURE_FAILED)
            self.assertEqual(session.next_even_page, 0)
            odd.failure = None
            session.capture()
            self.assertEqual(session.next_even_page, 2)

    def test_a_capture_never_replaces_pages_that_came_onto_the_disk_since_the_start(self) -> None:
        for added in ({"0000.jpg"}, {"0001.dng"}, {"0000.jpg", "0001.jpg", "0004.jpg"}):
            with self.subTest(added=added), TemporaryDirectory() as directory:
                session, _, _ = self.make_session(directory)
                session.prepare()
                session.focus()
                for name in added:
                    (Path(directory) / name).write_bytes(b"added elsewhere")
                expected = 6 if "0004.jpg" in added else 2
                result = session.capture()
                self.assertEqual((result.even_page, result.odd_page), (expected, expected + 1))
                self.assertEqual(session.next_even_page, expected + 2)
                for name in added:
                    self.assertEqual((Path(directory) / name).read_bytes(), b"added elsewhere")

    def test_pages_after_the_next_ones_do_not_change_the_numbers(self) -> None:
        with TemporaryDirectory() as directory:
            session, _, _ = self.make_session(directory)
            session.prepare()
            session.focus()
            (Path(directory) / "0100.jpg").write_bytes(b"added elsewhere")
            self.assertEqual(session.capture().even_page, 0)
            self.assertEqual(session.next_even_page, 2)

    def test_a_disk_that_refuses_a_write_does_not_block_the_session(self) -> None:
        with TemporaryDirectory() as directory:
            session, _, _ = self.make_session(directory)
            session.prepare()
            session.focus()
            session.capture()
            for operation in (session.capture, session.rescan):
                with self.subTest(operation=operation.__name__):
                    with (
                        patch.object(Path, "mkdir", side_effect=OSError("read-only file system")),
                        self.assertRaisesRegex(OSError, "read-only file system"),
                    ):
                        operation()
                    self.assertEqual(session.state, SessionState.CAPTURE_FAILED)
                    self.assertIsInstance(session.last_error, OSError)
                    session.dismiss_failure()
            self.assertEqual(session.capture().even_page, 2)

    def test_rescan_replaces_last_pair_without_advancing(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            session.prepare()
            session.focus()
            session.capture()
            even.files = {".jpg": b"new-even"}
            odd.files = {".jpg": b"new-odd"}
            session.rescan()
            self.assertEqual(session.next_even_page, 2)
            self.assertEqual((Path(directory) / "0000.jpg").read_bytes(), b"new-even")

    def test_prepare_failure_records_side_and_failed_state(self) -> None:
        with TemporaryDirectory() as directory:
            session, _, odd = self.make_session(directory)
            odd.prepare_failure = RuntimeError("PTP failure")
            with self.assertRaises(SessionOperationError) as raised:
                session.prepare()
            self.assertIn(CameraSide.ODD, raised.exception.failures)
            self.assertEqual(str(raised.exception), "prepare failed on: odd (PTP failure)")
            self.assertEqual(session.state, SessionState.FAILED)

    def test_a_failure_of_both_sides_is_reported_in_words_with_each_reason(self) -> None:
        error = SessionOperationError(
            "turn_off_cameras",
            {CameraSide.ODD: RuntimeError("no answer"), CameraSide.EVEN: TimeoutError()},
        )
        self.assertEqual(
            str(error), "turn off cameras failed on: even (TimeoutError), odd (no answer)"
        )

    def test_recovery_reprepares_and_refocuses_both_cameras(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            odd.prepare_failure = RuntimeError("temporarily disconnected")
            with self.assertRaises(SessionOperationError):
                session.prepare()
            odd.prepare_failure = None
            session.recover(session.cameras)
            self.assertEqual(session.state, SessionState.READY)
            self.assertEqual((even.focus_count, odd.focus_count), (1, 1))

            # Also a camera that holds its focus, which can be the cause of the failure.
            odd.failure = RuntimeError("camera stopped")
            with self.assertRaises(CapturePairError):
                session.capture()
            session.recover(session.cameras)
            self.assertEqual((even.prepare_count, odd.prepare_count), (3, 3))
            self.assertEqual((even.focus_count, odd.focus_count), (2, 2))

    def test_a_book_goes_on_with_the_cameras_that_were_found_again(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            session.prepare()
            session.focus()
            session.capture()
            odd.failure = RuntimeError("switched off")
            with self.assertRaises(CapturePairError):
                session.capture()
            again = CameraPair(
                even=SessionFakeCamera("even", files={".jpg": b"even again"}),
                odd=SessionFakeCamera("odd", files={".jpg": b"odd again"}),
            )
            session.recover(again)
            for camera in (even, odd, again.even, again.odd):
                self.assertEqual((camera.prepare_count, camera.focus_count), (1, 1))
            self.assertEqual(session.rescan().even_page, 0)
            self.assertEqual(session.capture().even_page, 2)
            self.assertEqual(
                [path.read_bytes() for path in sorted(Path(directory).glob("*.jpg"))],
                [b"even again", b"odd again"] * 2,
            )

    def test_a_camera_is_replaced_only_when_the_preparation_still_follows(self) -> None:
        def fail_to_capture() -> None:
            session.cameras.odd.failure = RuntimeError("switched off")
            with self.assertRaises(CapturePairError):
                session.capture()

        with TemporaryDirectory() as directory:
            session, even, odd = self.make_session(directory)
            odd.prepare_failure = RuntimeError("switched off")
            again = CameraPair(even=even, odd=SessionFakeCamera("odd", files={".jpg": b"again"}))
            session.replace_cameras(session.cameras)
            with self.assertRaises(SessionOperationError):
                session.prepare()
            session.replace_cameras(again)
            steps = (session.prepare, session.focus, session.capture, fail_to_capture)
            for go_on in (*steps, session.finish):
                go_on()
                with self.assertRaises(InvalidSessionTransition):
                    session.replace_cameras(CameraPair(even=even, odd=odd))
                self.assertIs(session.cameras, again)
            self.assertEqual((odd.prepare_count, again.odd.prepare_count), (1, 1))
            self.assertEqual((Path(directory) / "0001.jpg").read_bytes(), b"again")

    def test_there_is_nothing_to_recover_from_without_a_failure(self) -> None:
        with TemporaryDirectory() as directory:
            session, even, _ = self.make_session(directory)
            for go_on in (session.prepare, session.focus, session.capture, session.finish):
                for refused in (
                    session.ensure_can_recover,
                    lambda: session.recover(session.cameras),
                ):
                    with self.assertRaises(InvalidSessionTransition):
                        refused()
                go_on()
            self.assertEqual((even.prepare_count, even.focus_count), (1, 1))

    def test_camera_pair_can_be_swapped_for_manual_correction(self) -> None:
        first = SessionFakeCamera("first")
        second = SessionFakeCamera("second")
        pair = assign_camera_pair([first, second], ScannerConfiguration({}))
        swapped = pair.swapped()
        self.assertIs(swapped.even, pair.odd)
        self.assertIs(swapped.odd, pair.even)

    def test_rejects_capture_before_focus(self) -> None:
        with TemporaryDirectory() as directory:
            session, _, _ = self.make_session(directory)
            with self.assertRaises(InvalidSessionTransition):
                session.capture()
