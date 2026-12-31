import gc
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageOps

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
            self.assertEqual((preview.width, preview.height), (20, 40))

    def test_a_test_shot_keeps_its_photograph(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.jpg"
            Image.new("RGB", (40, 20), color="white").save(source)
            generator = PreviewGenerator(root / "previews", maximum_size=(10, 10))
            generator.generate_test(source, side="odd")
            kept = root / "previews" / "test-odd-original.jpg"
            photograph = kept.read_bytes()
            with Image.open(kept) as opened:
                self.assertEqual(ImageOps.exif_transpose(opened).size, (20, 40))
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

    def test_a_picture_names_its_photograph_and_the_size_of_its_page(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            generator = PreviewGenerator(root / "previews", maximum_size=(30, 30))
            capture = capture_result(root, size=(400, 200))
            pair = generator.generate(capture)
            self.assertEqual(pair.even.photograph, capture.even_files[0])
            self.assertEqual(pair.odd.photograph, capture.odd_files[0])
            self.assertEqual((pair.even.page_size, pair.odd.page_size), ((400, 200),) * 2)

            shots, colours = {}, {"even": (200, 0, 0), "odd": (0, 0, 200)}
            for side, colour in colours.items():
                source = root / f"{side}-test.jpg"
                Image.new("RGB", (400, 200), color=colour).save(source)
                shots[side] = generator.generate_test(source, side=side)
            swapped = generator.swap_tests(shots)
            for shown, exchanged in ((shots, False), (swapped, True)):
                for side, preview in shown.items():
                    with self.subTest(side=side, exchanged=exchanged):
                        self.assertEqual(preview.page_size, (200, 400))
                        name = f"test-{side}-original.jpg"
                        self.assertEqual(preview.photograph, generator.directory / name)
            with Image.open(swapped["even"].photograph) as opened:
                self.assertGreater(opened.convert("RGB").getpixel((9, 9))[2], 150)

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

    def test_bounds_dimensions_and_keeps_the_pictures_of_the_last_pair(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            generator = PreviewGenerator(root / "previews", maximum_size=(100, 100))
            generator.directory.mkdir()
            for name in ("0098.jpg", "10000.jpg", "test-even.jpg"):
                (generator.directory / name).write_bytes(b"earlier")
            previews = generator.generate(capture_result(root))
            self.assertEqual((previews.even.width, previews.even.height), (100, 50))
            self.assertEqual((previews.odd.width, previews.odd.height), (100, 50))
            self.assertEqual(
                {path.name for path in generator.directory.iterdir()},
                {"0000.jpg", "0001.jpg", "test-even.jpg"},
            )
            self.assertTrue(previews.even.path.exists())
            self.assertTrue(previews.odd.path.exists())

    def test_a_folder_of_its_own_lasts_as_long_as_the_generator(self) -> None:
        generator = PreviewGenerator()
        directory = generator.directory
        self.assertTrue(directory.is_dir())
        del generator
        gc.collect()
        self.assertFalse(directory.exists())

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
