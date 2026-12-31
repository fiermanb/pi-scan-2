import io
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageOps

from pi_scan import orientation
from pi_scan.cameras.fake import SimulatedCamera
from pi_scan.domain.capture import CaptureCoordinator
from pi_scan.orientation import TURNS, TurnError, turn

LYING = {270: Image.Transpose.ROTATE_270, 90: Image.Transpose.ROTATE_90}


@pytest.fixture(params=["pixels", "mark"])
def way(request):
    """Turn with the library where it is installed, and with the mark alone."""
    if request.param == "pixels":
        if orientation._turbojpeg() is None:
            pytest.skip("the library turbojpeg is not installed")
        yield request.param
    else:
        with patch("pi_scan.orientation._turbojpeg", return_value=None):
            yield request.param


def page() -> Image.Image:
    """An upright page, red above, with a blue lower left corner."""
    picture = Image.new("RGB", (96, 160), "white")
    picture.paste("red", (0, 0, 96, 64))
    picture.paste("blue", (0, 96, 48, 160))
    return picture


def photograph(degrees: int, **options) -> bytes:
    """The page as a camera on its side takes it, to be turned by these degrees."""
    stream = io.BytesIO()
    page().transpose(LYING[degrees]).save(stream, "JPEG", quality=95, subsampling=1, **options)
    return stream.getvalue()


def shown(path: Path) -> list[str]:
    with Image.open(path) as opened:
        picture = ImageOps.exif_transpose(opened).convert("RGB")
    assert picture.size == (96, 160)
    names = {(1, 0, 0): "red", (0, 0, 1): "blue", (1, 1, 1): "white"}
    spots = ((10, 10), (86, 10), (10, 150), (86, 150))
    return [names[tuple(value // 200 for value in picture.getpixel(spot))] for spot in spots]


@pytest.mark.parametrize("side", ["even", "odd"])
def test_a_photograph_becomes_an_upright_page(tmp_path, way, side):
    path = tmp_path / "page.jpg"
    path.write_bytes(photograph(TURNS[side]))
    turn(path, TURNS[side])
    assert shown(path) == ["red", "red", "blue", "white"]
    with Image.open(path) as opened:
        assert opened.size == ((96, 160) if way == "pixels" else (160, 96))
    assert [entry.name for entry in tmp_path.iterdir()] == ["page.jpg"]


def test_a_mark_of_the_camera_is_taken_into_account_and_its_data_are_kept(tmp_path, way):
    exif = Image.Exif()
    exif[272], exif[274] = "Camera", 3
    path = tmp_path / "page.jpg"
    path.write_bytes(photograph(270, exif=exif))
    turn(path, 90)
    assert shown(path) == ["red", "red", "blue", "white"]
    with Image.open(path) as opened:
        assert opened.getexif()[272] == "Camera"


def test_turning_loses_nothing(tmp_path):
    if orientation._turbojpeg() is None:
        pytest.skip("the library turbojpeg is not installed")
    path = tmp_path / "page.jpg"
    path.write_bytes(photograph(270))
    with Image.open(path) as opened:
        before = opened.convert("RGB").tobytes()
    turn(path, 270)
    turn(path, 90)
    with Image.open(path) as opened:
        assert opened.convert("RGB").tobytes() == before


def test_the_picture_for_the_camera_screen_is_not_kept_lying_down(tmp_path, way):
    extra = b"\xff\xe2\x00\x08MPF\x00ab"
    source = photograph(90)
    path = tmp_path / "page.jpg"
    path.write_bytes(source[:2] + extra + source[2:])
    turn(path, 90)
    assert (extra in path.read_bytes()) == (way == "mark")


def test_a_photograph_without_whole_blocks_keeps_its_edge(tmp_path):
    path = tmp_path / "page.jpg"
    Image.new("RGB", (45, 21), "white").save(path)
    turn(path, 90)
    with Image.open(path) as opened:
        assert opened.size == (45, 21)
        assert ImageOps.exif_transpose(opened).size == (21, 45)


@pytest.mark.parametrize(
    "content", [b"", b"page", b"\xff\xd8\xff", b"\xff\xd8\xff\xe1\x00\x20Exif\0\0II"]
)
def test_a_file_that_cannot_be_turned_stays_as_it_was(tmp_path, way, content):
    path = tmp_path / "page.jpg"
    path.write_bytes(content)
    with pytest.raises(TurnError, match=r"could not turn page\.jpg"):
        turn(path, 90)
    assert path.read_bytes() == content
    with pytest.raises(TurnError):
        turn(tmp_path / "missing.jpg", 90)


def test_a_pair_is_stored_upright_and_a_page_is_never_lost(tmp_path, way):
    even = SimulatedCamera("even", files={".jpg": photograph(270), ".dng": b"raw"})
    odd = SimulatedCamera("odd", files={".jpg": photograph(90)})
    broken = SimulatedCamera("broken", files={".jpg": b"damaged"})
    for camera in (even, odd, broken):
        camera.prepare()
        camera.autofocus_and_lock()
    result = CaptureCoordinator(even, odd).capture_pair(tmp_path, 0)
    assert result.not_turned == {}
    assert shown(tmp_path / "0000.jpg") == shown(tmp_path / "0001.jpg")
    assert (tmp_path / "0000.dng").read_bytes() == b"raw"

    result = CaptureCoordinator(even, broken).capture_pair(tmp_path, 2)
    assert list(result.not_turned) == ["odd"]
    assert (tmp_path / "0003.jpg").read_bytes() == b"damaged"
