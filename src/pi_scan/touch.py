"""Fingers on the pictures of the screen: double taps, and two fingers that spread or pinch.

A desktop can pass a touchscreen on as a mouse with one pointer, as Raspberry Pi OS does.
The window then never learns of a second finger. Two fingers are therefore followed on the
touchscreen itself, and one finger is left to the window.
"""

import math
import os
import select
import struct
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread

_SYN, _ABS = 0, 3
_SYN_REPORT, _SYN_DROPPED = 0, 3
_SLOT, _POSITION_X, _POSITION_Y, _TRACKING_ID = 0x2F, 0x35, 0x36, 0x39
_DIRECT = 1 << 1
_LONG_BITS = struct.calcsize("l") * 8
_INPUT_EVENT = struct.Struct("llHHi")
# The value, the smallest and largest value, and three numbers more; and the request for them.
_AXIS_INFO = struct.Struct("6i")
_READ_AXIS = 0x80184540


class TapDetector:
    """Tell the second of two quick taps at one spot from other touches."""

    def __init__(self, *, movement: float, distance: float) -> None:
        self.movement = movement
        self.distance = distance
        self._pressed: tuple[float, float, float] | None = None
        self._tapped: tuple[float, float, float] | None = None

    def press(self, x: float, y: float, time: float) -> None:
        self._pressed = (x, y, time)

    def cancel(self) -> None:
        """The present touch turned into something else than a tap."""
        self._pressed = self._tapped = None

    def release(self, x: float, y: float, time: float) -> bool:
        """End a touch. Returns whether it completes a double tap."""
        pressed, self._pressed = self._pressed, None
        tapped, self._tapped = self._tapped, None
        if pressed is None:
            return False
        if time - pressed[2] > 0.4 or math.dist(pressed[:2], (x, y)) > self.movement:
            return False
        if (
            tapped is not None
            and time - tapped[2] <= 0.6
            and math.dist(tapped[:2], (x, y)) <= self.distance
        ):
            return True
        self._tapped = (x, y, time)
        return False


@dataclass(frozen=True, slots=True)
class Finger:
    """A finger on the touchscreen, in parts of its width and height from the upper left."""

    number: int
    landed: tuple[float, float]
    place: tuple[float, float]


class FingerTracker:
    """Follow the fingers in the events of a touchscreen."""

    def __init__(self, ranges: tuple[int, int]) -> None:
        self._ranges = ranges
        self._slot = 0
        self._places: dict[int, list[float]] = {}
        self._numbers: dict[int, int] = {}
        self._fingers: dict[int, Finger] = {}

    def feed(self, kind: int, code: int, value: int) -> tuple[Finger, ...] | None:
        """Take one event. Returns the fingers when it completes a report."""
        if kind == _ABS:
            if code == _SLOT:
                self._slot = value
            elif code == _TRACKING_ID and value < 0:
                self._numbers.pop(self._slot, None)
            elif code == _TRACKING_ID:
                self._numbers[self._slot] = value
            elif code in (_POSITION_X, _POSITION_Y):
                axis = code - _POSITION_X
                place = self._places.setdefault(self._slot, [0.0, 0.0])
                place[axis] = value / max(self._ranges[axis], 1)
        elif kind == _SYN and code == _SYN_DROPPED:
            self._numbers.clear()
        elif kind == _SYN and code == _SYN_REPORT:
            return self._report()
        return None

    def _report(self) -> tuple[Finger, ...]:
        fingers: dict[int, Finger] = {}
        for slot, number in self._numbers.items():
            x, y = self._places.get(slot, (0.0, 0.0))
            before = self._fingers.get(slot)
            landed = (x, y) if before is None or before.number != number else before.landed
            fingers[slot] = Finger(number, landed, (x, y))
        self._fingers = fingers
        return tuple(fingers.values())


@dataclass(frozen=True, slots=True)
class Movement:
    """What two fingers did to a page: enlarge it at a spot, and move it. In pixels."""

    factor: float
    spot: tuple[float, float]
    shift: tuple[float, float]


# A touchscreen reports the places as it was built, also when the screen is turned. The
# results count from the lower left, as the window does.
_TURNS: tuple[Callable[[float, float], tuple[float, float]], ...] = (
    lambda x, y: (x, 1 - y),
    lambda x, y: (y, x),
    lambda x, y: (1 - x, y),
    lambda x, y: (1 - y, 1 - x),
)


class TwoFingers:
    """Tell how two fingers enlarge and move what lies under them.

    The first finger is also a touch of the window. Comparing both shows how the screen is
    turned.
    """

    def __init__(self) -> None:
        self._errors = [0.0] * len(_TURNS)
        self._compared: int | None = None
        self._last: tuple[tuple[int, int], tuple[float, float], float] | None = None

    def follow(
        self,
        fingers: tuple[Finger, ...],
        pressed: tuple[float, float],
        window: tuple[float, float],
    ) -> Movement | None:
        """Take the fingers as they are now, and the place where the window was touched."""
        if len(fingers) != 2:
            self._last = None
            return None
        first = min(fingers, key=lambda finger: finger.number)
        if first.number != self._compared:
            self._compared = first.number
            touched = (pressed[0] / window[0], pressed[1] / window[1])
            for index, turn in enumerate(_TURNS):
                self._errors[index] += math.dist(turn(*first.landed), touched)
        turn = _TURNS[self._errors.index(min(self._errors))]
        (x1, y1), (x2, y2) = (turn(*finger.place) for finger in fingers)
        middle = ((x1 + x2) / 2 * window[0], (y1 + y2) / 2 * window[1])
        distance = max(math.hypot((x1 - x2) * window[0], (y1 - y2) * window[1]), 1.0)
        numbers = (fingers[0].number, fingers[1].number)
        last, self._last = self._last, (numbers, middle, distance)
        if last is None or last[0] != numbers:
            return None
        shift = (middle[0] - last[1][0], middle[1] - last[1][1])
        return Movement(distance / last[2], last[1], shift)


def find_touchscreen(
    devices: Path = Path("/sys/class/input"), nodes: Path = Path("/dev/input")
) -> Path | None:
    """The first touchscreen that reports more than one finger."""
    needed = sum(1 << code for code in (_SLOT, _POSITION_X, _POSITION_Y, _TRACKING_ID))
    for device in sorted(devices.glob("event*")):
        try:
            axes = _bits((device / "device" / "capabilities" / "abs").read_text(encoding="ascii"))
            properties = _bits((device / "device" / "properties").read_text(encoding="ascii"))
        except (OSError, ValueError):
            continue
        # A touchpad reports fingers too, but not on the screen.
        if axes & needed == needed and properties & _DIRECT:
            return nodes / device.name
    return None


def _bits(text: str) -> int:
    """The number that Linux writes as words, of which the last holds the lowest bits."""
    number = 0
    for word in text.split():
        number = number << _LONG_BITS | int(word, 16)
    return number


def _ranges(descriptor: int) -> tuple[int, int]:
    """The largest x and y that the touchscreen reports."""
    if sys.platform != "linux":
        raise OSError("touchscreens are read on Linux only")
    import fcntl

    largest: list[int] = []
    for axis in (_POSITION_X, _POSITION_Y):
        answer = fcntl.ioctl(descriptor, _READ_AXIS + axis, bytes(_AXIS_INFO.size))
        largest.append(_AXIS_INFO.unpack(answer)[2])
    return largest[0], largest[1]


class TouchscreenReader:
    """Follow the fingers on the touchscreen in a thread of its own.

    `sink` is called after each change, and `fingers` then holds the fingers. Without a
    touchscreen, or without the right to read it, there are none.
    """

    def __init__(
        self,
        sink: Callable[[], object],
        *,
        find: Callable[[], Path | None] = find_touchscreen,
        ranges: Callable[[int], tuple[int, int]] = _ranges,
    ) -> None:
        self.fingers: tuple[Finger, ...] = ()
        self._sink = sink
        self._find = find
        self._ranges = ranges
        self._closed = Event()
        self._thread = Thread(target=self._run, name="pi-scan-touch", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread.is_alive():
            self._thread.join()

    def _run(self) -> None:
        while not self._closed.is_set():
            node = self._find()
            if node is not None:
                # It cannot be opened, or it was disconnected and can come back.
                with suppress(OSError):
                    self._follow(node)
            self.fingers = ()
            self._closed.wait(5)

    def _follow(self, node: Path) -> None:
        descriptor = os.open(node, os.O_RDONLY)
        try:
            tracker = FingerTracker(self._ranges(descriptor))
            while not self._closed.is_set():
                ready, _, _ = select.select([descriptor], [], [], 0.5)
                if not ready:
                    continue
                events = os.read(descriptor, 64 * _INPUT_EVENT.size)
                if not events:
                    return
                for _, _, kind, code, value in _INPUT_EVENT.iter_unpack(events):
                    fingers = tracker.feed(kind, code, value)
                    if fingers is not None and fingers != self.fingers:
                        self.fingers = fingers
                        self._sink()
        finally:
            os.close(descriptor)
