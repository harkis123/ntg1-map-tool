"""The ways to the settlements that the map's layer 1 names (``gdb_country.ways_to``), and screens no fuller than V19's."""
from __future__ import annotations

import unittest
from collections import Counter
from unittest import mock

from ntg1 import gdb_country as gc
from ntg1.gdb_writer import build_gdb
from tests.test_gdb_places import TileTests, gdb_of, tile_of

X, Y = 1800000, 6080000             # Vilnius: 1 km is 1,113 units east and 998 north


def at(east: float, north: float) -> tuple:
    return X + round(east * 1.1128), Y + round(north * 0.998)


def road(points: list, cat: int, name=None, bits: int = 0, extra: bool = False) -> list:
    """Segments of a road through ``points`` (metres east, north)."""
    pts = [at(*p) for p in points]
    return [(a, b, cat, bits, 0, name, (), False, False, extra) for a, b in zip(pts, pts[1:])]


def marked(S) -> list:
    return [i for i in range(len(S)) if S.flags[i] & gc.WAY]


class WayTests(unittest.TestCase):
    MAIN = road([(0, 0), (4000, 0), (8000, 0)], 3, "MOLETU PLENTAS")                                   # 0, 1

    def ways(self, segments: list, *places) -> tuple:
        S, report = gc.Segments(segments), Counter()
        gc.ways_to(S, [at(*p) for p in places], report)
        return marked(S), S, report

    def test_a_village_gets_the_way_from_the_layers_roads(self):
        side = road([(4000, 0), (4000, 1000), (4000, 2000), (4000, 3000)], 4, "KAIMO GATVE")            # 2, 3, 4
        got, S, report = self.ways(self.MAIN + side, (4060, 2050))
        self.assertEqual(got, [2, 3])                       # to the node beside the name, no farther
        self.assertEqual(dict(report), dict(places=1, with_a_road=0, joined=1, without=0, km=2))
        lines = {text: (a & 0xFF, pts[0], pts[-1], extra) for a, text, pts, extra in gc.layer_lines(S, 1, 3)}
        self.assertEqual(lines, {"MOLETU PLENTAS": (3, at(0, 0), at(8000, 0), False),
                                 None: (3, at(4000, 0), at(4000, 2000), True)})     # in the layer's least category, unnamed, the first to go
        for layer, there in ((0, [(3, "MOLETU PLENTAS"), (4, "KAIMO GATVE")]), (2, [])):
            self.assertEqual(sorted((a & 0xFF, text) for a, text, _, _ in gc.layer_lines(S, layer, 3)), there)  # the other layers as they were

    def test_a_village_on_a_road_of_the_layer_gets_none(self):
        """Within 300 m of the road, though 2 km from its nodes; 310 m off is without a road."""
        side = road([(4000, 0), (2000, 280), (2000, 310)], 4)
        self.assertEqual(self.ways(self.MAIN + side, (2000, 290))[0], [])
        got, _, report = self.ways(self.MAIN + side, (2000, 310))
        self.assertEqual((got, report["with_a_road"], report["joined"]), ([2, 3], 0, 1))

    def test_villages_share_their_way_and_streets_are_the_longer_choice(self):
        roads = self.MAIN + road([(4000, 0), (4000, 2000), (4000, 4000)], 4) + road([(8000, 0), (8000, 2000), (4000, 2000)], 6)
        got, _, report = self.ways(roads, (4000, 2000), (4000, 4000), (8000, 2000))
        self.assertEqual((got, report["km"]), ([2, 3, 4], 6))
        # the same length twice: the local road, not the residential street
        pair = road([(0, 0), (0, 2000)], 6) + road([(4000, 0), (0, 2000)], 4)       # 2,000 m x 1.5 and 4,472 m
        self.assertEqual(self.ways(self.MAIN + pair, (0, 2000))[0], [2])
        pair = road([(0, 0), (0, 2000)], 6) + road([(0, 0), (400, 1000), (0, 2000)], 4)     # 2,154 m
        self.assertEqual(self.ways(self.MAIN + pair, (0, 2000))[0], [3, 4])

    def test_what_is_no_way(self):
        for cat, bits, extra in ((7, 0, False), (4, gc.FERRY, False), (4, 0, True)):
            got, _, report = self.ways(self.MAIN + road([(4000, 0), (4000, 2000)], cat, None, bits, extra), (4000, 2000))
            self.assertEqual((got, report["without"]), ([], 1))
        # a road that nothing joins to the layer's, and a village whose nearest road ends 600 m from it
        self.assertEqual(self.ways(self.MAIN + road([(4000, 900), (4000, 2000)], 4), (4000, 2000))[2]["without"], 1)
        self.assertEqual(self.ways(self.MAIN + road([(4000, 0), (4000, 1400)], 4), (4000, 2000))[2]["without"], 1)
        self.assertEqual(self.ways([], (0, 0))[0], [])
        self.assertEqual(self.ways(self.MAIN)[0], [])

    def test_the_order_of_the_roads_does_not_matter(self):
        roads = self.MAIN + road([(4000, 0), (4000, 2000), (4000, 4000)], 4) + road([(8000, 0), (8000, 2000), (4000, 2000)], 6)
        places = (4000, 4000), (8000, 2000), (100, 3000)
        first = {roads[i][:2] for i in self.ways(roads, *places)[0]}
        turned = roads[::-1]
        self.assertEqual({turned[i][:2] for i in self.ways(turned, *places[::-1])[0]}, first)


class ScreenTests(unittest.TestCase):
    """Four tiles together have no more than V19's fullest screen: a tile that a build fills is divided before that."""
    rebuild = TileTests.rebuild

    def divided(self, screen: tuple, names: list, tiles: int = 490) -> int:
        gdb = gdb_of([tile_of(TileTests.OLD, 190)] + [tile_of([])] * 3)
        with mock.patch.object(gc, "SCREEN", {0: screen}), mock.patch.object(gc, "CLUSTER_TILES", {0: tiles}):
            out = self.rebuild(gdb, names)
        build_gdb(gdb, out)
        new = out.get((0, 0, 0), b"")
        return 1 if isinstance(new, bytes) else len(new)

    def test_a_tile_that_gets_more_than_its_share_is_divided(self):
        name = [("KENA", 0x49, (9, 9))]
        plenty = 10 ** 6
        self.assertEqual(self.divided((plenty, plenty, plenty), name), 1)
        self.assertEqual(self.divided((plenty, plenty, 4 * 190), name), 1)
        self.assertGreater(self.divided((plenty, plenty, 4 * 189), name), 1)        # lines
        self.assertGreater(self.divided((plenty, 4 * 200, plenty), name), 1)        # points
        self.assertGreater(self.divided((4 * 1000, plenty, plenty), name), 1)       # bytes
        self.assertEqual(self.divided((4 * 1000, plenty, plenty), []), 1)           # nothing new: left as it is
        self.assertEqual(self.divided((4 * 1000, plenty, plenty), name, 4), 1)      # the cluster's last tiles are for others
        self.assertEqual(self.divided((4 * 1000, plenty, plenty), name, 8), 1)      # room for four more, half of what it may have
        self.assertGreater(self.divided((4 * 1000, plenty, plenty), name, 9), 1)


if __name__ == "__main__":
    unittest.main()
