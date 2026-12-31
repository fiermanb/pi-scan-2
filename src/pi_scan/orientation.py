"""Turning photographs upright without losing quality.

A JPEG picture consists of small blocks. Turning the blocks themselves leaves their
contents as the camera made them, whereas opening and saving the picture would not.
"""

import ctypes
import struct
from collections.abc import Iterator
from ctypes.util import find_library
from functools import cache
from pathlib import Path
from typing import Any
from uuid import uuid4

# The cameras lie on their sides above the pages: degrees clockwise to turn a photograph.
TURNS = {"even": 270, "odd": 90}

_ORIENTATIONS = {0: 1, 90: 6, 180: 3, 270: 8}
_DEGREES = {value: degrees for degrees, value in _ORIENTATIONS.items()}
_OPERATIONS = {0: 0, 90: 5, 180: 6, 270: 7}
_PERFECT = 1
_ORIENTATION_TAG = 0x0112


class TurnError(RuntimeError):
    """A photograph could not be turned. Its file is as it was."""


class _Region(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int) for name in ("x", "y", "width", "height")]  # noqa: RUF012


class _Transform(ctypes.Structure):
    _fields_ = [  # noqa: RUF012
        ("region", _Region),
        ("operation", ctypes.c_int),
        ("options", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("filter", ctypes.c_void_p),
    ]


def turn(path: Path, degrees: int) -> None:
    """Turn a JPEG file clockwise, together with the turn that the file itself asks for.

    A picture that does not consist of whole blocks would lose its edge. It only receives the
    mark that tells programs how to show it, as every picture does without the library.
    """
    try:
        photograph = path.read_bytes()
        degrees = (degrees + orientation(photograph)) % 360
        upright = _turned(photograph, degrees)
        if upright is None:
            turned = _marked(photograph, degrees)
        else:
            turned = _marked(_without_second_picture(upright), 0)
        temporary = path.with_name(f".{path.name}.tmp-{uuid4().hex}")
        try:
            temporary.write_bytes(turned)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    except (OSError, ValueError, IndexError, struct.error) as error:
        raise TurnError(f"could not turn {path.name}: {error}") from error


def orientation(photograph: bytes) -> int:
    """The degrees clockwise by which the file asks programs to turn the picture."""
    place = _orientation_place(photograph)
    if place is None:
        return 0
    order, entry, _next = place
    return _DEGREES.get(struct.unpack_from(order + "H", photograph, entry + 8)[0], 0)


@cache
def _turbojpeg() -> Any | None:
    for name in ("libturbojpeg.so.0", find_library("turbojpeg")):
        try:
            library = ctypes.CDLL(name) if name else None
        except OSError:
            continue
        if library is None:
            continue
        library.tjInitTransform.restype = ctypes.c_void_p
        library.tjDestroy.argtypes = [ctypes.c_void_p]
        library.tjFree.argtypes = [ctypes.c_void_p]
        library.tjTransform.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(_Transform),
            ctypes.c_int,
        ]
        return library
    return None


def _turned(photograph: bytes, degrees: int) -> bytes | None:
    """The file with its blocks turned, or nothing when that is not possible."""
    library = _turbojpeg()
    handle = None if library is None else library.tjInitTransform()
    if library is None or not handle:
        return None
    target, size = ctypes.c_void_p(), ctypes.c_ulong()
    transform = _Transform(operation=_OPERATIONS[degrees], options=_PERFECT)
    try:
        failed = library.tjTransform(
            handle,
            photograph,
            len(photograph),
            1,
            ctypes.byref(target),
            ctypes.byref(size),
            ctypes.byref(transform),
            0,
        )
        if failed or not target.value:
            return None
        return ctypes.string_at(target.value, size.value)
    finally:
        library.tjFree(target)
        library.tjDestroy(handle)


def _segments(photograph: bytes) -> Iterator[tuple[int, int, int]]:
    """The marker, the start and the end of each part before the picture itself."""
    if photograph[:2] != b"\xff\xd8":
        raise ValueError("it is not a JPEG file")
    start = 2
    while photograph[start] == 0xFF and photograph[start + 1] != 0xDA:
        end = start + 2 + struct.unpack_from(">H", photograph, start + 2)[0]
        yield photograph[start + 1], start, end
        start = end


def _orientation_place(photograph: bytes) -> tuple[str, int, int] | None:
    """The byte order, the entry with the orientation, and the link to the small picture."""
    for marker, start, _end in _segments(photograph):
        if marker != 0xE1 or photograph[start + 4 : start + 10] != b"Exif\0\0":
            continue
        base = start + 10
        order = "<" if photograph[base : base + 2] == b"II" else ">"
        directory = base + struct.unpack_from(order + "I", photograph, base + 4)[0]
        count = struct.unpack_from(order + "H", photograph, directory)[0]
        entries = range(directory + 2, directory + 2 + 12 * count, 12)
        for entry in entries:
            if struct.unpack_from(order + "H", photograph, entry)[0] == _ORIENTATION_TAG:
                return order, entry, entries.stop
        return None
    return None


def _marked(photograph: bytes, degrees: int) -> bytes:
    """The file with this orientation, and without the small picture that still lies down."""
    place = _orientation_place(photograph)
    value = _ORIENTATIONS[degrees]
    if place is None:
        exif = b"Exif\0\0MM\0*" + struct.pack(
            ">IHHHIHHI", 8, 1, _ORIENTATION_TAG, 3, 1, value, 0, 0
        )
        part = b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
        return photograph[:2] + part + photograph[2:]
    order, entry, link = place
    changed = bytearray(photograph)
    struct.pack_into(order + "H", changed, entry + 8, value)
    struct.pack_into(order + "I", changed, link, 0)
    return bytes(changed)


def _without_second_picture(photograph: bytes) -> bytes:
    """Remove the reference to the picture for the camera screen, which is not turned along."""
    for marker, start, end in _segments(photograph):
        if marker == 0xE2 and photograph[start + 4 : start + 8] == b"MPF\0":
            return photograph[:start] + photograph[end:]
    return photograph
