import os
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from pi_scan.touch import (
    Finger,
    FingerTracker,
    TapDetector,
    TouchscreenReader,
    TwoFingers,
    find_touchscreen,
)

REPORT = (0, 0, 0)


def finger(slot, x, y, *, down=False):
    """The events of one finger that comes down or moves."""
    tracking = [(3, 0x39, 100 + slot)] if down else []
    return [(3, 0x2F, slot), *tracking, (3, 0x35, x), (3, 0x36, y)]


def lifted(slot):
    return [(3, 0x2F, slot), (3, 0x39, -1)]


class FingerTests(TestCase):
    def test_the_fingers_are_known_after_each_report(self) -> None:
        tracker = FingerTracker((800, 400))
        reports = []
        for event in (
            *finger(0, 400, 100, down=True),
            REPORT,
            *finger(1, 800, 400, down=True),
            *finger(0, 200, 100),
            REPORT,
            *lifted(0),
            REPORT,
            (3, 0x2F, 0),
            (3, 0x39, 102),
            (3, 0x35, 0),
            (1, 330, 1),
            (3, 0, 5),
            REPORT,
            (0, 3, 0),
            REPORT,
        ):
            report = tracker.feed(*event)
            if report is not None:
                reports.append(set(report))
        first = Finger(100, (0.5, 0.25), (0.5, 0.25))
        moved = Finger(100, (0.5, 0.25), (0.25, 0.25))
        second = Finger(101, (1.0, 1.0), (1.0, 1.0))
        again = Finger(102, (0.0, 0.25), (0.0, 0.25))
        expected = [{first}, {moved, second}, {second}, {again, second}, set()]
        self.assertEqual(reports, expected)


class TwoFingerTests(TestCase):
    WINDOW = (800, 480)
    # What a touchscreen reports for a point of the window, for each way to turn the screen.
    TURNED = (
        lambda x, y: (x, 1 - y),
        lambda x, y: (y, x),
        lambda x, y: (1 - x, y),
        lambda x, y: (1 - y, 1 - x),
    )
    PRESSED = (200, 100)

    def follow(self, gesture, turned, *places, number=5):
        def reported(place):
            return turned(place[0] / self.WINDOW[0], place[1] / self.WINDOW[1])

        first, second = (reported(place) for place in places)
        fingers = (
            Finger(number, reported(self.PRESSED), first),
            Finger(number + 1, second, second),
        )
        return gesture.follow(fingers, self.PRESSED, self.WINDOW)

    def test_they_enlarge_and_move_what_lies_under_them(self) -> None:
        for index, turned in enumerate(self.TURNED):
            with self.subTest(turned=index):
                gesture = TwoFingers()
                self.assertIsNone(self.follow(gesture, turned, (200, 100), (300, 100)))
                movement = self.follow(gesture, turned, (150, 120), (350, 120))
                self.assertAlmostEqual(movement.factor, 2.0)
                for value, expected in zip(
                    (*movement.spot, *movement.shift), (250, 100, 0, 20), strict=True
                ):
                    self.assertAlmostEqual(value, expected)
                movement = self.follow(gesture, turned, (150, 120), (250, 120))
                self.assertAlmostEqual(movement.factor, 0.5)

    def test_other_fingers_begin_another_movement(self) -> None:
        gesture, turned = TwoFingers(), self.TURNED[0]
        near, far = ((200, 100), (300, 100)), ((200, 100), (700, 100))
        self.assertIsNone(self.follow(gesture, turned, *near))
        self.assertIsNone(self.follow(gesture, turned, *far, number=7))
        self.assertIsNotNone(self.follow(gesture, turned, *near, number=7))
        self.assertIsNone(gesture.follow((), self.PRESSED, self.WINDOW))
        self.assertIsNone(self.follow(gesture, turned, *far, number=7))
        # Fingers on one spot have no distance.
        self.assertIsNotNone(self.follow(gesture, turned, near[0], near[0], number=7))


class TapTests(TestCase):
    def test_two_quick_taps_at_one_spot_are_a_double_tap(self) -> None:
        for name, touches, expected in (
            ("twice", [(10, 10, 0.0, 10, 10, 0.1), (20, 10, 0.3, 20, 10, 0.4)], [False, True]),
            ("late", [(10, 10, 0.0, 10, 10, 0.1), (10, 10, 1.0, 10, 10, 1.1)], [False, False]),
            ("apart", [(10, 10, 0.0, 10, 10, 0.1), (90, 10, 0.3, 90, 10, 0.4)], [False, False]),
            ("held", [(10, 10, 0.0, 10, 10, 0.1), (10, 10, 0.2, 10, 10, 0.7)], [False, False]),
            ("drags", [(10, 10, 0.0, 60, 10, 0.1), (10, 10, 0.2, 60, 10, 0.3)], [False, False]),
            (
                "three times",
                [(10, 10, 0.0, 10, 10, 0.1), (10, 10, 0.2, 10, 10, 0.3), (9, 9, 0.4, 9, 9, 0.5)],
                [False, True, False],
            ),
        ):
            with self.subTest(name=name):
                taps, results = TapDetector(movement=12, distance=40), []
                for down_x, down_y, down, up_x, up_y, up in touches:
                    taps.press(down_x, down_y, down)
                    results.append(taps.release(up_x, up_y, up))
                self.assertEqual(results, expected)
        self.assertFalse(TapDetector(movement=12, distance=40).release(0, 0, 0.0))

    def test_a_touch_of_two_fingers_is_no_tap(self) -> None:
        taps = TapDetector(movement=12, distance=40)
        for time in (0.0, 0.2, 0.4):
            taps.press(10, 10, time)
            if time == 0.2:
                taps.cancel()
            self.assertFalse(taps.release(10, 10, time + 0.1))


class TouchscreenTests(TestCase):
    def device(self, root: Path, name: str, axes: str, properties: str) -> None:
        folder = root / name / "device"
        (folder / "capabilities").mkdir(parents=True)
        (folder / "capabilities" / "abs").write_text(axes + "\n", encoding="ascii")
        (folder / "properties").write_text(properties + "\n", encoding="ascii")

    def test_the_touchscreen_is_told_from_other_devices(self) -> None:
        with TemporaryDirectory() as directory, patch("pi_scan.touch._LONG_BITS", 64):
            root = Path(directory)
            self.device(root, "event0", "0", "0")
            self.device(root, "event1", "260800000000003", "5")  # touchpad
            self.device(root, "event2", "3", "2")  # one finger only
            (root / "event3").mkdir()
            self.device(root, "event4", "not a number", "2")
            nodes = Path("nodes")
            self.assertIsNone(find_touchscreen(root, nodes))
            self.device(root, "event5", "260800000000003", "2")
            self.assertEqual(find_touchscreen(root, nodes), nodes / "event5")

    def test_a_32_bit_system_writes_more_words(self) -> None:
        with TemporaryDirectory() as directory, patch("pi_scan.touch._LONG_BITS", 32):
            self.device(Path(directory), "event0", "2608000 3", "2")
            self.assertIsNotNone(find_touchscreen(Path(directory)))

    def test_the_reader_reports_and_stops(self) -> None:
        reported, done = [], Event()

        def sink():
            reported.append(len(reader.fingers))
            if len(reported) == 2:
                done.set()

        events = [
            *finger(0, 0, 0, down=True),
            *finger(1, 100, 0, down=True),
            REPORT,
            REPORT,
            *lifted(1),
            REPORT,
        ]
        data = b"".join(struct.pack("llHHi", 0, 0, *event) for event in events)
        # The idle moment, the events, and the end of a device that was disconnected.
        ready = iter([([], [], []), ([0], [], []), ([0], [], [])])
        with TemporaryDirectory() as directory:
            node = Path(directory) / "event0"
            node.write_bytes(data)
            real_open = os.open
            with (
                patch("select.select", lambda *_: next(ready)),
                patch(
                    "os.open",
                    lambda path, flags: real_open(path, flags | getattr(os, "O_BINARY", 0)),
                ),
            ):
                reader = TouchscreenReader(sink, find=lambda: node, ranges=lambda _: (100, 100))
                reader.start()
                self.assertTrue(done.wait(5))
                reader.close()
        self.assertEqual(reported, [2, 1])
        self.assertEqual(reader.fingers, ())

    def test_no_touchscreen_or_no_right_to_read_it_is_no_failure(self) -> None:
        for find in (lambda: None, lambda: Path("missing") / "event0"):
            with self.subTest(node=find()):
                reader = TouchscreenReader(self.fail, find=find)
                reader.close()
                reader.start()
                reader.close()
