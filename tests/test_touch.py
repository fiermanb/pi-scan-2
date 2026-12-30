import os
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from pi_scan.touch import (
    Gesture,
    PinchTracker,
    TapDetector,
    TouchscreenReader,
    find_touchscreen,
)

REPORT = (0, 0, 0)


def finger(slot, x, y, *, down=False):
    """The events of one finger that comes down or moves."""
    tracking = [(3, 0x39, 100 + slot)] if down else []
    return [(3, 0x2F, slot), *tracking, (3, 0x35, x), (3, 0x36, y)]


def lifted(slot):
    return [(3, 0x2F, slot), (3, 0x39, -1)]


class PinchTests(TestCase):
    def gestures(self, tracker, *events):
        return [gesture for event in events if (gesture := tracker.feed(*event)) is not None]

    def two_down(self, tracker, distance):
        self.assertEqual(
            self.gestures(
                tracker,
                *finger(0, 300, 200, down=True),
                REPORT,
                *finger(1, 300 + distance, 200, down=True),
                REPORT,
            ),
            [],
        )
        self.assertEqual(tracker.fingers, 2)

    def test_fingers_that_move_apart_or_together_are_a_gesture(self) -> None:
        for distance, expected in (
            (100, []),
            (124, []),
            (125, [Gesture.SPREAD]),
            (81, []),
            (80, [Gesture.PINCH]),
        ):
            with self.subTest(distance=distance):
                tracker = PinchTracker()
                self.two_down(tracker, 100)
                moved = self.gestures(tracker, *finger(1, 300 + distance, 200), REPORT)
                self.assertEqual(moved, expected)

    def test_one_movement_can_go_both_ways(self) -> None:
        tracker = PinchTracker()
        self.two_down(tracker, 100)
        moved = [
            self.gestures(tracker, *finger(1, 300 + distance, 200), REPORT)
            for distance in (130, 140, 100)
        ]
        self.assertEqual(moved, [[Gesture.SPREAD], [], [Gesture.PINCH]])

    def test_another_number_of_fingers_starts_again(self) -> None:
        tracker = PinchTracker()
        self.two_down(tracker, 100)
        self.assertEqual(self.gestures(tracker, *lifted(1), REPORT), [])
        self.assertEqual(tracker.fingers, 1)
        self.assertEqual(self.gestures(tracker, *finger(0, 900, 900), REPORT), [])
        again = self.gestures(tracker, *finger(1, 900, 500, down=True), REPORT)
        self.assertEqual(again, [])
        third = self.gestures(tracker, *finger(2, 0, 0, down=True), *finger(1, 900, 0), REPORT)
        self.assertEqual(third, [])
        # After lost events the fingers are not known any more.
        tracker.feed(0, 3, 0)
        self.assertEqual(tracker.fingers, 0)

    def test_other_events_say_nothing(self) -> None:
        self.assertEqual(self.gestures(PinchTracker(), (1, 330, 1), (3, 0, 5), REPORT), [])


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

        def sink(gesture):
            reported.append(gesture)
            done.set()

        events = [
            *finger(0, 0, 0, down=True),
            *finger(1, 100, 0, down=True),
            REPORT,
            *finger(1, 200, 0),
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
                reader = TouchscreenReader(sink, find=lambda: node)
                reader.start()
                self.assertTrue(done.wait(5))
                reader.close()
        self.assertEqual(reported, [Gesture.SPREAD])
        self.assertEqual(reader.fingers, 0)

    def test_no_touchscreen_or_no_right_to_read_it_is_no_failure(self) -> None:
        for find in (lambda: None, lambda: Path("missing") / "event0"):
            with self.subTest(node=find()):
                reader = TouchscreenReader(self.fail, find=find)
                reader.close()
                reader.start()
                reader.close()
