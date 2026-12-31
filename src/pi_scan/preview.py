"""Bounded preview generation for completed scan pairs and test shots."""

import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from uuid import uuid4
from weakref import finalize

from PIL import Image, ImageOps, UnidentifiedImageError

from pi_scan.domain.capture import CapturePairResult
from pi_scan.orientation import TURNS, TurnError, turn

_PAGE = re.compile(r"\d{4,}\.jpg")


class PreviewError(RuntimeError):
    """A captured page could not be converted into a safe preview."""


@dataclass(frozen=True, slots=True)
class PreviewImage:
    page: int
    path: Path
    width: int
    height: int
    # The photograph that the picture was made from, and the size of its upright page.
    photograph: Path
    page_size: tuple[int, int]


@dataclass(frozen=True, slots=True)
class PreviewPair:
    even: PreviewImage
    odd: PreviewImage


class PreviewGenerator:
    """Make the pictures for the screen, in a folder of the scanner itself.

    Without a folder of its own the generator has a temporary one, as long as it exists.
    """

    def __init__(
        self,
        directory: Path | None = None,
        *,
        maximum_size: tuple[int, int] = (1600, 1200),
        maximum_source_pixels: int = 100_000_000,
    ) -> None:
        if maximum_size[0] <= 0 or maximum_size[1] <= 0:
            raise ValueError("preview dimensions must be positive")
        if maximum_source_pixels <= 0:
            raise ValueError("maximum_source_pixels must be positive")
        if directory is None:
            directory = Path(mkdtemp(prefix="pi-scan-"))
            finalize(self, shutil.rmtree, directory, ignore_errors=True)
        self.directory = directory
        self.maximum_size = maximum_size
        self.maximum_source_pixels = maximum_source_pixels

    def generate(self, capture: CapturePairResult) -> PreviewPair:
        pair = PreviewPair(
            even=self._generate_page(_jpeg(capture.even_files), capture.even_page),
            odd=self._generate_page(_jpeg(capture.odd_files), capture.odd_page),
        )
        for path in self.directory.iterdir():
            if _PAGE.fullmatch(path.name) and path not in {pair.even.path, pair.odd.path}:
                path.unlink(missing_ok=True)
        return pair

    def generate_test(
        self,
        source: Path,
        *,
        side: str,
    ) -> PreviewImage:
        """Make the picture of a test shot, and keep the photograph to enlarge it from."""
        if side not in TURNS:
            raise ValueError("test preview side must be even or odd")
        try:
            turn(source, TURNS[side])
        except TurnError as error:
            raise PreviewError(str(error)) from error
        preview = self._generate_page(
            source, 0 if side == "even" else 1, target_name=f"test-{side}.jpg"
        )
        try:
            os.replace(source, self._test_photograph(side))
        except OSError as error:
            raise PreviewError(f"failed to keep the test photograph {source}: {error}") from error
        return replace(preview, photograph=self._test_photograph(side))

    def _test_photograph(self, side: str) -> Path:
        """The place of the photograph of a test shot."""
        return self.directory / f"test-{side}-original.jpg"

    def swap_tests(self, previews: Mapping[str, PreviewImage]) -> dict[str, PreviewImage]:
        """Give each test picture to the other side.

        The pages of the two sides are turned in opposite directions, so a picture that
        changes sides is turned by 180 degrees.
        """
        if not previews:
            return {}
        swapped: dict[str, PreviewImage] = {}
        try:
            # The files of the two sides exchange their names.
            with TemporaryDirectory(prefix=".pi-scan-test-", dir=self.directory) as directory:
                files = {
                    side: self._test_photograph(side).replace(Path(directory) / f"{side}.jpg")
                    for side in previews
                }
                for preview in previews.values():
                    preview.path.unlink()
                for side, preview in previews.items():
                    other = "odd" if side == "even" else "even"
                    turn(files[side], 180)
                    photograph = files[side].replace(self._test_photograph(other))
                    swapped[other] = self._generate_page(
                        photograph, 1 - preview.page, target_name=f"test-{other}.jpg"
                    )
        except (OSError, TurnError) as error:
            raise PreviewError(f"failed to swap the test previews: {error}") from error
        return swapped

    def _generate_page(
        self,
        source: Path,
        page: int,
        target_name: str | None = None,
    ) -> PreviewImage:
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / (target_name or f"{page:04d}.jpg")
        temporary = self.directory / f".{target.name}.tmp-{uuid4().hex}"
        try:
            with Image.open(source) as opened:
                if opened.width * opened.height > self.maximum_source_pixels:
                    raise PreviewError(
                        f"image exceeds preview pixel limit: {opened.width}x{opened.height}"
                    )
                image = ImageOps.exif_transpose(opened)
                image.load()
                page_size = image.size
                image.thumbnail(self.maximum_size, Image.Resampling.LANCZOS)
                if image.mode != "RGB":
                    image = image.convert("RGB")
                image.save(temporary, format="JPEG", quality=85)
                width, height = image.size
            os.replace(temporary, target)
        except PreviewError:
            raise
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as error:
            raise PreviewError(f"failed to generate preview for {source}: {error}") from error
        finally:
            temporary.unlink(missing_ok=True)
        return PreviewImage(page, target, width, height, source, page_size)


def _jpeg(files: tuple[Path, ...]) -> Path:
    for path in files:
        if path.suffix.lower() in {".jpg", ".jpeg"}:
            return path
    raise PreviewError("capture result contains no JPEG image")
