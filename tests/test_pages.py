from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from pi_scan.pages import PageReader, read_tiles


class PageTests(TestCase):
    def photograph(self, directory: str, side: str) -> Path:
        """An upright page of 60 by 100 pixels that a camera photographed lying down."""
        page = Image.new("RGB", (60, 100), "white")
        page.paste("red", (0, 0, 60, 40))
        page.paste("blue", (0, 40, 20, 100))
        path = Path(directory) / f"{side}.png"
        lying = Image.Transpose.ROTATE_270 if side == "even" else Image.Transpose.ROTATE_90
        page.transpose(lying).save(path)
        return path

    def test_the_tiles_make_up_the_upright_page(self) -> None:
        for side in ("even", "odd"):
            with (
                self.subTest(side=side),
                TemporaryDirectory() as directory,
                patch("pi_scan.pages.TILE_SIZE", 32),
            ):
                tiles = list(read_tiles(self.photograph(directory, side), side, 7))
                self.assertEqual({(tile.side, tile.number) for tile in tiles}, {(side, 7)})
                for resolution, size in ((0.5, (30, 50)), (1.0, (60, 100))):
                    level = [tile for tile in tiles if tile.resolution == resolution]
                    self.assertEqual({tile.count for tile in level}, {len(level)})
                    page = Image.new("RGB", size)
                    for tile in level:
                        left, upper, right, lower = (
                            round(edge * size[axis % 2]) for axis, edge in enumerate(tile.box)
                        )
                        self.assertEqual(tile.size, (right - left, lower - upper))
                        page.paste(Image.frombytes("RGB", tile.size, tile.pixels), (left, upper))
                    spots = ((0.5, 0.1), (0.1, 0.9), (0.9, 0.9))
                    colours = [page.getpixel((x * size[0], y * size[1])) for x, y in spots]
                    self.assertEqual(colours, [(255, 0, 0), (0, 0, 255), (255, 255, 255)])

    def test_the_reader_gives_the_page_that_was_asked_for_last(self) -> None:
        with TemporaryDirectory() as directory:
            path, reader = self.photograph(directory, "even"), PageReader()
            going_on, begun = Event(), Event()

            def slow(photograph, side, number):
                begun.set()
                going_on.wait(5)
                return read_tiles(photograph, side, number)

            with patch("pi_scan.pages.read_tiles", slow):
                reader.request("even", 1, path)
                self.assertTrue(begun.wait(5))
                reader.request("even", 2, path)
                reader.request("even", 3, path)
                reader.request("even", 3, path)
                reader.request("odd", 4, Path(directory) / "missing.jpg")
                self.assertIsNone(reader.take())
                going_on.set()
                reader._executor.shutdown(wait=True)
            taken = []
            while (tile := reader.take()) is not None:
                taken.append((tile.side, tile.number, tile.resolution))
            self.assertEqual(taken, [("even", 3, 0.5), ("even", 3, 1.0)])
            reader.close()
