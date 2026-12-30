"""Fingers on the pictures of the screen: double taps, and two fingers that spread or pinch.

A desktop can pass a touchscreen on as a mouse with one pointer, as Raspberry Pi OS does.
The window then never learns of a second finger. Two fingers are therefore followed on the
touchscreen itself. Only their distance counts, so the rotation of the screen has no part
in it, and the touches of the window are not doubled.
"""

import math
import os
import select
import struct
from collections.abc import Callable
from contextlib import suppress
from enum import StrEnum
from pathlib import Path
from threading import Event, Thread

_SYN, _ABS = 0, 3
_SYN_REPORT, _SYN_DROPPED = 0, 3
_SLOT, _POSITION_X, _POSITION_Y, _TRACKING_ID = 0x2F, 0x35, 0x36, 0x39
_DIRECT = 1 << 1
_LONG_BITS = struct.calcsize("l") * 8
_INPUT_EVENT = struct.Struct("llHHi")


class Gesture(StrEnum):
    SPREAD = "spread"
    PINCH = "pinch"


class TapDetector:
    """Tell the second of two quick taps at one spot from other touches."""

    def __init__(self, *, movement: float, distance: float) -> None:
        self.movement = movement
        self.distance = distance
        self._pressed: tuple[float, float, float] | None = None
        self._tapped: tuple[float, float, float] | None = None

    def press(self, x: float, y: float, time: float) -> None:
        self._pressed = (x, y, time)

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


class PinchTracker:
    """Follow the fingers in the events of a touchscreen."""

    RATIO = 1.25

    def __init__(self) -> None:
        self._slot = 0
        self._places: dict[int, list[int]] = {}
        self._down: set[int] = set()
        self._start: float | None = None

    @property
    def fingers(self) -> int:
        return len(self._down)

    def feed(self, kind: int, code: int, value: int) -> Gesture | None:
        """Take one event. Returns a gesture as soon as it is complete."""
        if kind == _ABS:
            place = self._places.setdefault(self._slot, [0, 0])
            if code == _SLOT:
                self._slot = value
            elif code == _TRACKING_ID and value < 0:
                self._down.discard(self._slot)
            elif code == _TRACKING_ID:
                self._down.add(self._slot)
            elif code == _POSITION_X:
                place[0] = value
            elif code == _POSITION_Y:
                place[1] = value
        elif kind == _SYN and code == _SYN_DROPPED:
            self._down.clear()
            self._start = None
        elif kind == _SYN and code == _SYN_REPORT:
            return self._measure()
        return None

    def _measure(self) -> Gesture | None:
        if len(self._down) != 2:
            self._start = None
            return None
        first, second = (self._places[slot] for slot in self._down)
        distance = max(math.dist(first, second), 1.0)
        if self._start is None:
            self._start = distance
        elif distance >= self._start * self.RATIO:
            self._start = distance
            return Gesture.SPREAD
        elif distance <= self._start / self.RATIO:
            self._start = distance
            return Gesture.PINCH
        return None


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


class TouchscreenReader:
    """Report the gestures of two fingers from a thread of its own.

    Without a touchscreen, or without the right to read it, nothing is reported.
    """

    def __init__(
        self,
        sink: Callable[[Gesture], None],
        *,
        find: Callable[[], Path | None] = find_touchscreen,
    ) -> None:
        self._sink = sink
        self._find = find
        self._closed = Event()
        self._tracker = PinchTracker()
        self._thread = Thread(target=self._run, name="pi-scan-touch", daemon=True)

    @property
    def fingers(self) -> int:
        return self._tracker.fingers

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
            self._tracker = PinchTracker()
            self._closed.wait(5)

    def _follow(self, node: Path) -> None:
        descriptor = os.open(node, os.O_RDONLY)
        try:
            while not self._closed.is_set():
                ready, _, _ = select.select([descriptor], [], [], 0.5)
                if not ready:
                    continue
                events = os.read(descriptor, 64 * _INPUT_EVENT.size)
                if not events:
                    return
                for _, _, kind, code, value in _INPUT_EVENT.iter_unpack(events):
                    gesture = self._tracker.feed(kind, code, value)
                    if gesture is not None:
                        self._sink(gesture)
        finally:
            os.close(descriptor)
