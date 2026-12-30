"""Bounded, rotated preview generation for completed scan pairs."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError

from pi_scan.domain.capture import CapturePairResult


class PreviewError(RuntimeError):
    """A captured page could not be converted into a safe preview."""


@dataclass(frozen=True, slots=True)
class PreviewImage:
    page: int
    path: Path
    width: int
    height: int
    rotation_degrees: int
    # The photograph that the picture was made from, and the size of its upright page.
    photograph: Path
    page_size: tuple[int, int]


@dataclass(frozen=True, slots=True)
class PreviewPair:
    even: PreviewImage
    odd: PreviewImage


class PreviewGenerator:
    def __init__(
        self,
        directory: Path,
        *,
        maximum_size: tuple[int, int] = (1600, 1200),
        maximum_source_pixels: int = 100_000_000,
    ) -> None:
        if maximum_size[0] <= 0 or maximum_size[1] <= 0:
            raise ValueError("preview dimensions must be positive")
        if maximum_source_pixels <= 0:
            raise ValueError("maximum_source_pixels must be positive")
        self.directory = directory
        self.maximum_size = maximum_size
        self.maximum_source_pixels = maximum_source_pixels

    def generate(self, capture: CapturePairResult) -> PreviewPair:
        return PreviewPair(
            even=self._generate_page(
                _jpeg(capture.even_files), capture.even_page, Image.Transpose.ROTATE_90, 90
            ),
            odd=self._generate_page(
                _jpeg(capture.odd_files), capture.odd_page, Image.Transpose.ROTATE_270, 270
            ),
        )

    def generate_test(
        self,
        source: Path,
        *,
        side: str,
    ) -> PreviewImage:
        """Make the picture of a test shot, and keep the photograph to enlarge it from."""
        if side == "even":
            transpose, degrees, page = Image.Transpose.ROTATE_90, 90, 0
        elif side == "odd":
            transpose, degrees, page = Image.Transpose.ROTATE_270, 270, 1
        else:
            raise ValueError("test preview side must be even or odd")
        preview = self._generate_page(
            source,
            page,
            transpose,
            degrees,
            target_name=f"test-{side}.jpg",
        )
        try:
            os.replace(source, self._test_photograph(side))
        except OSError as error:
            raise PreviewError(f"failed to keep the test photograph {source}: {error}") from error
        return replace(preview, photograph=self._test_photograph(side))

    def _test_photograph(self, side: str) -> Path:
        """The place of the photograph of a test shot, as the camera delivered it."""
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
                    side: [
                        path.replace(Path(directory) / path.name)
                        for path in (preview.path, self._test_photograph(side))
                    ]
                    for side, preview in previews.items()
                }
                for side, preview in previews.items():
                    other = "odd" if side == "even" else "even"
                    picture, photograph = files[side]
                    photograph.replace(self._test_photograph(other))
                    turned = self._generate_page(
                        picture,
                        1 - preview.page,
                        Image.Transpose.ROTATE_180,
                        (preview.rotation_degrees + 180) % 360,
                        target_name=f"test-{other}.jpg",
                    )
                    swapped[other] = replace(
                        turned,
                        photograph=self._test_photograph(other),
                        page_size=preview.page_size,
                    )
        except OSError as error:
            raise PreviewError(f"failed to swap the test previews: {error}") from error
        return swapped

    def _generate_page(
        self,
        source: Path,
        page: int,
        transpose: Image.Transpose,
        rotation_degrees: int,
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
                image = image.transpose(transpose)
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
        return PreviewImage(page, target, width, height, rotation_degrees, source, page_size)


def _jpeg(files: tuple[Path, ...]) -> Path:
    for path in files:
        if path.suffix.lower() in {".jpg", ".jpeg"}:
            return path
    raise PreviewError("capture result contains no JPEG image")
