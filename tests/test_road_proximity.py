"""The two road grids test the distance to any link in metres."""
import math
import unittest

from ntg1 import lit_update as lu
from ntg1.street_records import metres_off


class RoadProximityTests(unittest.TestCase):
    def check_near(self, segments, p, metres, expected):
        roads = [(a, b, 0, (), {}) for a, b in segments]
        for grid in (lu._Roads(roads), lu.Roads(roads).grid()):
            with self.subTest(grid=type(grid).__name__, p=p, metres=metres, segments=segments):
                self.assertIs(grid.near(p, metres), expected)

    def test_a_farther_link_does_not_hide_a_near_one(self):
        y = 7_000_000                 # 63 degrees north
        east = ((80, y - 10), (80, y + 10))      # 56 m
        north = ((-10, y + 65), (10, y + 65))    # 65 m
        self.check_near([north], (0, y), 60, False)
        for segments in ([east], [north, east], [east, north]):
            self.check_near(segments, (0, y), 60, True)

    def test_the_projection_onto_a_diagonal_is_in_metres_too(self):
        y = 7_000_000
        a, b = (0, y - 100), (200, y + 100)
        for link in ((a, b), (b, a)):
            self.check_near([link], (0, y), 60, True)
            self.check_near([link], (0, y), 57, False)

    def test_a_link_two_cells_across_can_be_within_reach(self):
        y = 7_000_000
        other = [((128 * i, 0), (128 * i, 1)) for i in range(32)]
        for x, road in ((127, 257), (-128, -258)):
            self.check_near(other + [((road, y), (road, y + 10))], (x, y), 100, True)

    def test_a_wide_search_on_a_small_grid(self):
        y = 9_900_000
        link = ((2000, y), (2000, y + 10))
        self.check_near([link], (0, y), 60, True)
        self.check_near([link], (0, y), 40, False)

    def test_an_end_at_the_limit_counts_but_not_the_extension(self):
        p = (0, 7_000_000)
        link = ((0, p[1] + 60), (0, p[1] + 100))
        limit = metres_off(link, p)
        self.check_near([link], p, limit, True)
        self.check_near([link], p, math.nextafter(limit, 0), False)

    def test_no_roads_far_roads_and_a_point(self):
        p = (0, 7_000_000)
        self.check_near([], p, 60, False)
        self.check_near([((0, 0), (1, 1))], p, 60, False)
        self.check_near([(p, p)], p, 0, True)
        self.check_near([((80, p[1]),) * 2], p, 60, True)
