from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from pi_scan.domain.capture import CapturePairResult
from pi_scan.preview import PreviewError, PreviewGenerator


def capture_result(directory: Path, *, size: tuple[int, int] = (400, 200)):
    even = directory / "0000.jpg"
    odd = directory / "0001.jpg"
    Image.new("RGB", size, color="red").save(even)
    Image.new("RGB", size, color="blue").save(odd)
    return CapturePairResult(0, 1, (even,), (odd,))


class PreviewGeneratorTests(TestCase):
    def test_generates_side_specific_test_preview_without_numbered_name(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.jpg"
            Image.new("RGB", (40, 20), color="white").save(source)
            preview = PreviewGenerator(root / "previews").generate_test(source, side="odd")
            self.assertEqual(preview.path.name, "test-odd.jpg")
            self.assertEqual(preview.rotation_degrees, 270)
            self.assertEqual((preview.width, preview.height), (20, 40))

    def test_a_test_shot_keeps_its_photograph(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.jpg"
            Image.new("RGB", (40, 20), color="white").save(source)
            photograph = source.read_bytes()
            generator = PreviewGenerator(root / "previews", maximum_size=(10, 10))
            generator.generate_test(source, side="odd")
            kept = root / "previews" / "test-odd-original.jpg"
            self.assertEqual(kept.read_bytes(), photograph)
            self.assertFalse(source.exists())

            # A photograph that cannot be read leaves the earlier one in its place.
            source.write_bytes(b"not-an-image")
            with self.assertRaises(PreviewError):
                generator.generate_test(source, side="odd")
            self.assertEqual(kept.read_bytes(), photograph)

            Image.new("RGB", (40, 20), color="white").save(source)
            kept.unlink()
            kept.mkdir()
            with self.assertRaisesRegex(PreviewError, "keep the test photograph"):
                generator.generate_test(source, side="odd")

    def test_test_shots_are_inspected_in_the_pixels_of_their_photographs(self) -> None:
        def colours(window) -> tuple[str, str]:
            with Image.open(window.path) as opened:
                self.assertEqual(opened.size, (window.width, window.height))
                upper, lower = (
                    opened.getpixel((window.width // 2, y)) for y in (4, window.height - 5)
                )
            return tuple(
                "white" if min(pixel) > 200 else "red" if pixel[0] > 200 else "blue"
                for pixel in (upper, lower)
            )

        with TemporaryDirectory() as directory:
            root = Path(directory)
            generator = PreviewGenerator(root / "previews", maximum_size=(300, 300))
            shots = {}
            # Two upright pages of 200 x 400 pixels with a white upper half, photographed by
            # cameras that lie on their sides in opposite directions.
            for side, colour, lying in (
                ("even", "red", Image.Transpose.ROTATE_270),
                ("odd", "blue", Image.Transpose.ROTATE_90),
            ):
                page = Image.new("RGB", (200, 400), color=colour)
                page.paste("white", (0, 0, 200, 200))
                source = root / f"{side}.jpg"
                page.transpose(lying).save(source, quality=95)
                shots[side] = generator.generate_test(source, side=side)

            both = generator.generate_test_detail(shots, 0.0, 0.0, (60, 80))
            self.assertEqual((both.even.width, both.even.height), (60, 80))
            self.assertEqual((both.even.page, both.odd.page), (0, 1))
            self.assertEqual(colours(both.even), ("white", "red"))
            self.assertEqual(colours(both.odd), ("white", "blue"))
            lower = generator.generate_test_detail(shots, 0.0, -1.0, (60, 80))
            self.assertEqual(colours(lower.even), ("red", "red"))
            single = generator.generate_test_detail(["odd"], 0.0, 0.0, (60, 80))
            self.assertIsNone(single.even)
            self.assertEqual(colours(single.odd), ("white", "blue"))

            # The cameras change sides: each photograph is now turned the other way.
            swapped = generator.swap_tests(shots)
            both = generator.generate_test_detail(swapped, 0.0, 0.0, (60, 80))
            self.assertEqual(colours(both.even), ("blue", "white"))
            self.assertEqual(colours(both.odd), ("red", "white"))

            with self.assertRaisesRegex(ValueError, "positive"):
                generator.generate_test_detail(swapped, 0.0, 0.0, (0, 80))
            (generator.directory / "test-even-original.jpg").unlink()
            with self.assertRaises(PreviewError):
                generator.generate_test_detail(swapped, 0.0, 0.0, (60, 80))

    def test_rejects_unknown_test_preview_side(self) -> None:
        with TemporaryDirectory() as directory, self.assertRaises(ValueError):
            PreviewGenerator(Path(directory)).generate_test(Path("unused.jpg"), side="middle")

    def test_swapped_test_previews_are_those_of_the_other_side(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def photograph(camera: str) -> Path:
                # The upper edge of the lying picture is marked, so each turn shows.
                source = Image.new("RGB", (80, 40), color="red" if camera == "left" else "blue")
                source.paste("white", (0, 0, 80, 10))
                path = root / f"{camera}.jpg"
                source.save(path, quality=95)
                return path

            generator = PreviewGenerator(root / "previews")
            shots = {
                "even": generator.generate_test(photograph("left"), side="even"),
                "odd": generator.generate_test(photograph("right"), side="odd"),
            }
            expected = PreviewGenerator(root / "expected")
            for camera_at_even, camera_at_odd in (("right", "left"), ("left", "right")):
                shots = generator.swap_tests(shots)
                for side, camera in (("even", camera_at_even), ("odd", camera_at_odd)):
                    wanted = expected.generate_test(photograph(camera), side=side)
                    with self.subTest(side=side, camera=camera):
                        self.assertEqual(shots[side].path.name, wanted.path.name)
                        self.assertEqual(shots[side].page, wanted.page)
                        self.assertEqual(shots[side].rotation_degrees, wanted.rotation_degrees)
                        self.assertEqual((shots[side].width, shots[side].height), (40, 80))
                        with (
                            Image.open(shots[side].path) as actual,
                            Image.open(wanted.path) as right,
                        ):
                            for place in ((4, 40), (36, 40), (20, 8), (20, 72)):
                                difference = [
                                    abs(one - other)
                                    for one, other in zip(
                                        actual.getpixel(place), right.getpixel(place), strict=True
                                    )
                                ]
                                self.assertLess(max(difference), 20)

    def test_a_single_test_preview_leaves_its_side_empty_when_swapped(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.jpg"
            Image.new("RGB", (40, 20), color="white").save(source)
            generator = PreviewGenerator(root / "previews")
            swapped = generator.swap_tests({"odd": generator.generate_test(source, side="odd")})
            self.assertEqual(list(swapped), ["even"])
            self.assertEqual(
                {path.name for path in generator.directory.iterdir()},
                {"test-even.jpg", "test-even-original.jpg"},
            )
            self.assertEqual(PreviewGenerator(root / "unused").swap_tests({}), {})
            self.assertFalse((root / "unused").exists())

    def test_reports_a_test_preview_that_cannot_be_swapped(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.jpg"
            Image.new("RGB", (40, 20), color="white").save(source)
            generator = PreviewGenerator(root / "previews")
            preview = generator.generate_test(source, side="even")
            preview.path.unlink()
            with self.assertRaisesRegex(PreviewError, "swap"):
                generator.swap_tests({"even": preview})

    def test_rotates_even_and_odd_pages_and_bounds_dimensions(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            generator = PreviewGenerator(root / "previews", maximum_size=(100, 100))
            previews = generator.generate(capture_result(root))
            self.assertEqual((previews.even.width, previews.even.height), (50, 100))
            self.assertEqual((previews.odd.width, previews.odd.height), (50, 100))
            self.assertEqual(previews.even.rotation_degrees, 90)
            self.assertEqual(previews.odd.rotation_degrees, 270)
            self.assertTrue(previews.even.path.exists())
            self.assertTrue(previews.odd.path.exists())

    def test_detail_window_has_the_size_of_its_place_and_is_not_scaled(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            generator = PreviewGenerator(root / "previews", maximum_size=(300, 200))
            # The camera lies on its side: a page of 200 x 400 upright pixels.
            capture = capture_result(root, size=(400, 200))
            detail = generator.generate_detail(capture, 0.0, 0.0, (120, 30))
            for page in (detail.even, detail.odd):
                self.assertEqual((page.width, page.height), (120, 30))
                with Image.open(page.path) as opened:
                    self.assertEqual(opened.size, (120, 30))
            # A place larger than the page, or than the limit, gets what there is.
            detail = generator.generate_detail(capture, 0.0, 0.0, (5000, 5000))
            self.assertEqual((detail.even.width, detail.even.height), (200, 200))

    def test_detail_window_tells_where_it_lies_on_the_page(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            capture = capture_result(root, size=(400, 200))
            generator = PreviewGenerator(root / "previews")
            for asked, centre in (((0.0, 0.5), (0.0, 0.5)), ((1.0, -1.0), (0.5, -0.9))):
                with self.subTest(asked=asked):
                    detail = generator.generate_detail(capture, *asked, (100, 40))
                    for page in (detail.even, detail.odd):
                        self.assertEqual(page.page_size, (200, 400))
                        self.assertAlmostEqual(page.centre[0], centre[0])
                        self.assertAlmostEqual(page.centre[1], centre[1])

    def test_detail_window_shows_the_pixels_of_the_page(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            # Dark and light columns of 8 pixels in the upright page.
            page = Image.new("L", (160, 320), color=255)
            for left in range(0, 160, 16):
                page.paste(0, (left, 0, left + 8, 320))
            lying = page.transpose(Image.Transpose.ROTATE_270)
            capture = capture_result(root)
            lying.save(capture.even_files[0], quality=95)
            detail = PreviewGenerator(root / "previews").generate_detail(
                capture, 0.0, 0.0, (64, 32)
            )
            with Image.open(detail.even.path) as opened:
                row = [opened.convert("L").getpixel((x, 16)) for x in range(64)]
            self.assertEqual([value < 128 for value in row], [(48 + x) % 16 < 8 for x in range(64)])

    def test_detail_window_needs_a_place(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for size in ((0, 100), (100, -1)):
                with self.subTest(size=size), self.assertRaisesRegex(ValueError, "positive"):
                    PreviewGenerator(root).generate_detail(capture_result(root), 0.0, 0.0, size)

    def test_rejects_corrupt_capture(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            even = root / "0000.jpg"
            odd = root / "0001.jpg"
            even.write_bytes(b"not-an-image")
            Image.new("RGB", (10, 10)).save(odd)
            capture = CapturePairResult(0, 1, (even,), (odd,))
            with self.assertRaises(PreviewError):
                PreviewGenerator(root / "previews").generate(capture)

    def test_rejects_source_over_configured_pixel_limit(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            capture = capture_result(root, size=(20, 20))
            with self.assertRaisesRegex(PreviewError, "pixel limit"):
                PreviewGenerator(root / "previews", maximum_source_pixels=399).generate(capture)

    def test_maps_pillow_decompression_bomb_to_preview_error(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            capture = capture_result(root)
            with (
                patch(
                    "pi_scan.preview.Image.open",
                    side_effect=Image.DecompressionBombError("unsafe dimensions"),
                ),
                self.assertRaisesRegex(PreviewError, "unsafe dimensions"),
            ):
                PreviewGenerator(root / "previews").generate(capture)

    def test_rejects_capture_without_jpeg(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "0000.dng"
            raw.write_bytes(b"raw")
            capture = CapturePairResult(0, 1, (raw,), (raw,))
            with self.assertRaisesRegex(PreviewError, "no JPEG"):
                PreviewGenerator(root / "previews").generate(capture)
