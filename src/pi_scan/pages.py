"""Photographs in the tiles that a graphics chip takes, to enlarge pages on the screen."""

import io
from collections import deque
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

# Each graphics chip that runs Kivy takes textures of this size.
TILE_SIZE = 2048

_TURNS = {"even": Image.Transpose.ROTATE_90, "odd": Image.Transpose.ROTATE_270}


@dataclass(frozen=True, slots=True)
class PageTile:
    """A part of a page as rows of RGB pixels, the upper row first.

    The resolution is that of its level: 1.0 has the pixels of the photograph. The box holds
    the left, upper, right and lower edge as parts of the page.
    """

    side: str
    number: int
    resolution: float
    count: int
    box: tuple[float, float, float, float]
    size: tuple[int, int]
    pixels: bytes


def read_tiles(photograph: Path, side: str, number: int) -> Iterator[PageTile]:
    """The upright page, first at half its resolution and then in full.

    A chip that reduces the full page to less than half of its size skips pixels.
    """
    # The file is closed before the picture is decoded, so that the disk can be ejected.
    with Image.open(io.BytesIO(photograph.read_bytes())) as opened:
        page = ImageOps.exif_transpose(opened).convert("RGB").transpose(_TURNS[side])
    for resolution, image in ((0.5, page.reduce(2)), (1.0, page)):
        width, height = image.size
        boxes = [
            (left, upper, min(left + TILE_SIZE, width), min(upper + TILE_SIZE, height))
            for upper in range(0, height, TILE_SIZE)
            for left in range(0, width, TILE_SIZE)
        ]
        for box in boxes:
            tile = image.crop(box)
            yield PageTile(
                side,
                number,
                resolution,
                len(boxes),
                (box[0] / width, box[1] / height, box[2] / width, box[3] / height),
                tile.size,
                tile.tobytes(),
            )


class PageReader:
    """Read pages in the background, without holding up the work of the scanner."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pi-scan-pages")
        self._tiles: deque[PageTile] = deque()
        self._wanted: dict[str, int] = {}

    def request(self, side: str, number: int, photograph: Path) -> None:
        """Read the page of a side. It takes the place of the one asked for before."""
        if self._wanted.get(side) != number:
            self._wanted[side] = number
            self._executor.submit(self._read, side, number, photograph)

    def take(self) -> PageTile | None:
        """The next tile that is ready, of a page that is still wanted."""
        while self._tiles:
            tile = self._tiles.popleft()
            if self._wanted.get(tile.side) == tile.number:
                return tile
        return None

    def close(self) -> None:
        self._wanted.clear()
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _read(self, side: str, number: int, photograph: Path) -> None:
        if self._wanted.get(side) != number:
            return
        try:
            for tile in read_tiles(photograph, side, number):
                if self._wanted.get(side) != number:
                    return
                self._tiles.append(tile)
        except (OSError, Image.DecompressionBombError):
            # The scan disk can be out by now. The smaller picture stays on the screen.
            return
