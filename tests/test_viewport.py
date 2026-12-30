from unittest import TestCase

from pi_scan.viewmodel import PageGeometry, PreviewViewport

# The page takes 50 by 100 pixels when it fits in its place.
PAGE = PageGeometry((1000, 2000), (100, 100))


class ViewportTests(TestCase):
    def under(self, viewport: PreviewViewport, spot: tuple[float, float]) -> tuple[float, float]:
        """The part of the page that lies at a spot, from its lower left corner."""
        left, bottom = viewport.corner(PAGE)
        width, height = PAGE.shown(viewport.scale)
        return ((50 + spot[0] - left) / width, (50 + spot[1] - bottom) / height)

    def test_a_whole_page_stands_in_the_middle_of_its_place(self) -> None:
        self.assertEqual(PreviewViewport().corner(PAGE), (25, 0))
        self.assertEqual(PreviewViewport().moved(30, 30, PAGE), PreviewViewport())

    def test_what_lies_under_the_fingers_stays_there(self) -> None:
        start = PreviewViewport(8.0, 0.1, -0.2)
        for factor in (0.6, 1.1, 2.0):
            for spot in ((0, 0), (30, -20), (-45, 10)):
                with self.subTest(factor=factor, spot=spot):
                    zoomed = start.zoomed(factor, PAGE, spot)
                    self.assertAlmostEqual(zoomed.scale, 8.0 * factor)
                    for before, after in zip(
                        self.under(start, spot), self.under(zoomed, spot), strict=True
                    ):
                        self.assertAlmostEqual(before, after)

    def test_a_page_follows_a_movement(self) -> None:
        start = PreviewViewport(8.0)
        moved = start.moved(12, -7, PAGE)
        self.assertAlmostEqual(moved.corner(PAGE)[0] - start.corner(PAGE)[0], 12)
        self.assertAlmostEqual(moved.corner(PAGE)[1] - start.corner(PAGE)[1], -7)

    def test_the_size_and_the_place_are_bounded(self) -> None:
        self.assertEqual(PreviewViewport().zoomed(0.5, PAGE).scale, 1.0)
        # The pixels of the photograph at 20, and twice that at most.
        self.assertEqual((PAGE.original_scale, PAGE.largest_scale), (20.0, 40.0))
        self.assertEqual(PreviewViewport().zoomed(99, PAGE).scale, 40.0)
        for x, y, corner in ((-9999, 0, (-300, -350)), (9999, 9999, (0, 0))):
            viewport = PreviewViewport(8.0).moved(x, y, PAGE)
            for value, expected in zip(viewport.corner(PAGE), corner, strict=True):
                self.assertAlmostEqual(value, expected)
        with self.assertRaisesRegex(ValueError, "positive"):
            PreviewViewport().zoomed(0, PAGE)

    def test_a_small_page_is_not_reduced_to_its_own_pixels(self) -> None:
        small = PageGeometry((10, 20), (100, 100))
        self.assertEqual((small.original_scale, small.largest_scale), (1.0, 2.0))
