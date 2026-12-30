"""Bounded, rotated preview generation for completed scan pairs."""

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class PreviewPair:
    even: PreviewImage
    odd: PreviewImage


@dataclass(frozen=True, slots=True)
class DetailImage(PreviewImage):
    """An unscaled window of a page.

    The centre runs from -1.0 to 1.0 over the page. Near an edge it is not the one that was
    asked for, because the window stays inside the page.
    """

    page_size: tuple[int, int]
    centre: tuple[float, float]


@dataclass(frozen=True, slots=True)
class DetailPair:
    """The inspected window of each page. A page without a photograph has none."""

    even: DetailImage | None
    odd: DetailImage | None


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

    def generate_detail(
        self,
        capture: CapturePairResult,
        centre_x: float,
        centre_y: float,
        size: tuple[int, int],
    ) -> DetailPair:
        """Cut an unscaled window out of each captured page.

        The fitted preview is downsampled, so magnifying it cannot show whether
        the text is sharp. Pi Scan 1.5 solved that by displaying the capture at
        native resolution in tiles; this cuts one native-resolution window
        instead, which stays inside the texture limits of the Pi's GPU.

        `size` is that of the window in pixels. One pixel of the page is one pixel of
        the screen.
        """
        photographs = {"even": _jpeg(capture.even_files), "odd": _jpeg(capture.odd_files)}
        pages = (capture.even_page, capture.odd_page)
        return self._generate_details(photographs, pages, centre_x, centre_y, size)

    def generate_test_detail(
        self,
        sides: Collection[str],
        centre_x: float,
        centre_y: float,
        size: tuple[int, int],
    ) -> DetailPair:
        """Cut the same window out of the test shots of these sides."""
        photographs = {side: self._test_photograph(side) for side in sides}
        return self._generate_details(photographs, (0, 1), centre_x, centre_y, size)

    def _generate_details(
        self,
        photographs: Mapping[str, Path],
        pages: tuple[int, int],
        centre_x: float,
        centre_y: float,
        size: tuple[int, int],
    ) -> DetailPair:
        if size[0] <= 0 or size[1] <= 0:
            raise ValueError("detail window must be positive")
        window = (min(size[0], self.maximum_size[0]), min(size[1], self.maximum_size[1]))

        def cut(
            side: str, page: int, transpose: Image.Transpose, rotation_degrees: int
        ) -> DetailImage | None:
            source = photographs.get(side)
            if source is None:
                return None
            return self._generate_detail_page(
                source, page, transpose, rotation_degrees, centre_x, centre_y, window, side
            )

        return DetailPair(
            even=cut("even", pages[0], Image.Transpose.ROTATE_90, 90),
            odd=cut("odd", pages[1], Image.Transpose.ROTATE_270, 270),
        )

    def _generate_detail_page(
        self,
        source: Path,
        page: int,
        transpose: Image.Transpose,
        rotation_degrees: int,
        centre_x: float,
        centre_y: float,
        window: tuple[int, int],
        side: str,
    ) -> DetailImage:
        if not -1.0 <= centre_x <= 1.0 or not -1.0 <= centre_y <= 1.0:
            raise ValueError("detail centre must be within -1.0 and 1.0")
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"detail-{side}.jpg"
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
                box = _detail_box(page_size, window, centre_x, centre_y)
                image = image.crop(box)
                if image.mode != "RGB":
                    image = image.convert("RGB")
                image.save(temporary, format="JPEG", quality=92)
                width, height = image.size
            os.replace(temporary, target)
        except PreviewError:
            raise
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError) as error:
            raise PreviewError(f"failed to inspect {source}: {error}") from error
        finally:
            temporary.unlink(missing_ok=True)
        centre = (
            (box[0] + box[2]) / page_size[0] - 1.0,
            1.0 - (box[1] + box[3]) / page_size[1],
        )
        return DetailImage(page, target, width, height, rotation_degrees, page_size, centre)

    def generate_test(
        self,
        source: Path,
        *,
        side: str,
    ) -> PreviewImage:
        """Make the picture of a test shot, and take the photograph over to cut details from."""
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
        return preview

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
                    swapped[other] = self._generate_page(
                        picture,
                        1 - preview.page,
                        Image.Transpose.ROTATE_180,
                        (preview.rotation_degrees + 180) % 360,
                        target_name=f"test-{other}.jpg",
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
        return PreviewImage(page, target, width, height, rotation_degrees)


def _detail_box(
    size: tuple[int, int],
    window: tuple[int, int],
    centre_x: float,
    centre_y: float,
) -> tuple[int, int, int, int]:
    """Place an unscaled window over the image, clamped inside its bounds."""
    width, height = size
    crop_width = min(window[0], width)
    crop_height = min(window[1], height)
    # Viewport offsets run -1.0 to 1.0 with the origin at the centre of the page,
    # and the vertical axis points up, as it does in the preview widget.
    centre_pixel_x = (centre_x + 1.0) / 2.0 * width
    centre_pixel_y = (1.0 - centre_y) / 2.0 * height
    left = int(round(min(max(centre_pixel_x - crop_width / 2, 0), width - crop_width)))
    upper = int(round(min(max(centre_pixel_y - crop_height / 2, 0), height - crop_height)))
    return left, upper, left + crop_width, upper + crop_height


def _jpeg(files: tuple[Path, ...]) -> Path:
    for path in files:
        if path.suffix.lower() in {".jpg", ".jpeg"}:
            return path
    raise PreviewError("capture result contains no JPEG image")
