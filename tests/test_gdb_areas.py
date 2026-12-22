"""Built-up areas from OSM land use on the map (ntg1/gdb_areas.py, docs/AREAS.md)."""
from __future__ import annotations

import unittest
from collections import Counter
from types import SimpleNamespace

from ntg1 import gdb_areas as ga
from ntg1 import gdb_country as gc
from ntg1.gdb import FORM_POLYGON, FORM_POLYLINE, NO_NAME, Element, TileEntry, parse_tile_elements
from ntg1.gdb_writer import encode_tile
from ntg1.osm_pbf import OsmData


def square(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def cells(rows):
    return sum(bin(r).count("1") for r in rows)


def ring_area(ring):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1])) / 2


class RasterTests(unittest.TestCase):
    def test_burn_counts_cell_centres(self):
        rows = ga.burn([(None, [square(0, 0, 40, 30)])], 0, 0, 10, 8, 8)
        self.assertEqual(cells(rows), 12)
        self.assertEqual(rows[0], 0b1111)
        # a hole (even-odd within one item) and the union of two items
        rows = ga.burn([(None, [square(0, 0, 50, 50), square(20, 20, 30, 30)])], 0, 0, 10, 5, 5)
        self.assertEqual(cells(rows), 24)
        rows = ga.burn([(None, [square(0, 0, 30, 30)]), (None, [square(0, 0, 30, 30)])], 0, 0, 10, 5, 5)
        self.assertEqual(cells(rows), 9)

    def test_opening_and_growth(self):
        w = 10
        sliver = [0, 0b1111111111, 0, 0]
        self.assertEqual(cells(ga.dilate(ga.erode(sliver, w), w)), 0)
        block = [0, 0b0111110, 0b0111110, 0b0111110, 0]
        opened = ga.dilate(ga.erode(block, w), w)          # corners go (a cross-shaped opening) ...
        self.assertTrue(all(o & ~b == 0 for o, b in zip(opened, block)))
        self.assertEqual([a & b for a, b in zip(ga.dilate(opened, w), block)], block)   # ... and grow back

    def test_simplify_keeps_fixed_points(self):
        stairs = [(0, 0), (10, 0), (10, 1), (9, 1), (9, 2), (8, 2), (8, 3), (0, 3)]
        out = ga.simplify(stairs, 1.0, lambda p: p == (0, 3))
        self.assertIn((0, 3), out)
        self.assertLess(len(out), len(stairs))


class LandUseTests(unittest.TestCase):
    def test_ways_and_relations(self):
        osm = OsmData()
        pts = {1: (14.0, 50.0), 2: (14.01, 50.0), 3: (14.01, 50.01), 4: (14.0, 50.01)}
        osm.nodes.update(pts)
        osm.ways[10] = ({"landuse": "residential"}, [1, 2, 3, 4, 1])
        osm.ways[11] = ({"landuse": "farmland"}, [1, 2, 3, 1])
        osm.ways[12] = ({}, [1, 2, 3])                     # two open members that close
        osm.ways[13] = ({}, [3, 4, 1])
        osm.relations[20] = ({"type": "multipolygon", "landuse": "residential"},
                             [("way", 12, "outer"), ("way", 13, "outer")])
        osm.relations[21] = ({"type": "multipolygon", "landuse": "residential"}, [("way", 12, "outer")])
        items = ga.land_use(osm)
        self.assertEqual(len(items), 2)                    # way 10 and relation 20; 21 does not close
        index = ga.LandUseIndex(items)
        self.assertEqual(len(index.in_box((14.005 * 72000, 50.005 / 0.000009) * 2)), 2)
        self.assertEqual(index.in_box((0, 0, 10, 10)), [])


def background(extent):
    pts = [(0, 0, 2), (extent, 0, 2), (extent, extent, 2), (0, extent, 2)]
    return Element(0, FORM_POLYGON, 0xFFFF, 0, NO_NAME, 0x1F, pts, 0, b"", True, -1)


class TileFillTests(unittest.TestCase):
    EXTENT = 640

    def elements(self):
        old = Element(0, FORM_POLYGON, 0xFFFF, 0, NO_NAME, 0x13, [(0, 0, 2), (320, 0, 0), (320, 640, 0), (0, 640, 2)],
                      0, b"", True, -1)
        park = Element(0, FORM_POLYGON, 0xFFFF, 0, NO_NAME, 0x12, [(400, 400, 0), (450, 400, 0), (450, 450, 0)],
                       0, b"", False, -1)
        road = Element(0, FORM_POLYLINE, 0xFFFF, 0, NO_NAME, 0x400004, [(10, 10, 0), (600, 10, 0)], 0)
        return [background(self.EXTENT), old, park, road]

    def test_fill_adds_what_the_original_lacks(self):
        origin = (100000, 200000)
        bounds = origin + (origin[0] + 640, origin[1] + 640)
        land = ga.LandUseIndex([((origin[0] + 100, origin[1] + 100, origin[0] + 600, origin[1] + 640),
                                 [square(origin[0] + 100, origin[1] + 100, origin[0] + 600, origin[1] + 700)])])
        stats = Counter()
        fill = ga.tile_fill(0, 0, 16, origin, bounds, self.elements(), land, stats)
        self.assertEqual(len(fill), 1)
        pts = fill[0].points
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        # the land use's own outline, all of it (it overlaps the original's fill), cut at
        # the tile's top edge ...
        self.assertEqual(sorted(p[:2] for p in pts), [(100, 100), (100, 640), (600, 100), (600, 640)])
        self.assertGreater(ring_area(pts), 0)               # counter-clockwise
        # ... where its edge is flagged: a point's flag is that of the edge to the next point
        edges = list(zip(pts, pts[1:] + pts[:1]))
        self.assertTrue(any(a[1] == b[1] == 640 for a, b in edges))
        for a, b in edges:
            self.assertEqual(a[2], ga.BORDER_FLAG if a[1] == b[1] == 640 else 0)
        self.assertEqual(fill[0].attribute, 0x13)
        self.assertEqual(fill[0].name_ref, NO_NAME)
        # nothing to add where the original already covers the land use
        inside = ga.LandUseIndex([((origin[0] + 10, origin[1] + 10, origin[0] + 300, origin[1] + 600),
                                   [square(origin[0] + 10, origin[1] + 10, origin[0] + 300, origin[1] + 600)])])
        self.assertEqual(ga.tile_fill(0, 0, 16, origin, bounds, self.elements(), inside), [])

    def test_fill_follows_the_land_use_outline(self):
        # car test of Dec 13: a right-angled block, turned against the grid, came out of the
        # raster stepped and slanted (off by up to two cells); now its corners are OSM's
        import math
        origin = (0, 0)
        bounds = (0, 0, 640, 640)
        a = math.radians(17)
        corners = [(300 + x * math.cos(a) - y * math.sin(a), 300 + x * math.sin(a) + y * math.cos(a))
                   for x, y in ((-150, -90), (150, -90), (150, 90), (-150, 90))]
        ring = corners + corners[:1]
        land = ga.LandUseIndex([((min(x for x, _ in ring), min(y for _, y in ring),
                                  max(x for x, _ in ring), max(y for _, y in ring)), [ring])])
        fill = ga.tile_fill(0, 0, 16, origin, bounds, [background(self.EXTENT)], land)
        self.assertEqual(len(fill), 1)
        pts = fill[0].points
        self.assertEqual(len(pts), 4)
        for x, y in corners:
            self.assertTrue(any(abs(p[0] - x) <= 0.5 and abs(p[1] - y) <= 0.5 for p in pts), (x, y, pts))
        self.assertTrue(all(p[2] == 0 for p in pts))
        # on layer 1 (shift 3) the same in tile units
        fill = ga.tile_fill(1, 3, 12, origin, (0, 0, 640 * 8, 640 * 8), [background(self.EXTENT)],
                            ga.LandUseIndex([((b[0] * 8, b[1] * 8, b[2] * 8, b[3] * 8),
                                              [[(x * 8, y * 8) for x, y in r] for r in ls])
                                             for b, ls in land.items]))
        self.assertEqual(len(fill), 1)
        self.assertEqual(len(fill[0].points), 4)

    def test_fill_cut_at_the_tile_border(self):
        bounds = (0, 0, 640, 640)
        ring = [(500, 100), (800, 100), (800, 300), (500, 300), (500, 100)]
        land = ga.LandUseIndex([((500, 100, 800, 300), [ring])])
        fill = ga.tile_fill(0, 0, 16, (0, 0), bounds, [background(self.EXTENT)], land)
        self.assertEqual(len(fill), 1)
        pts = fill[0].points
        self.assertEqual(sorted(p[:2] for p in pts), [(500, 100), (500, 300), (640, 100), (640, 300)])
        for a, b in zip(pts, pts[1:] + pts[:1]):
            self.assertEqual(a[2], ga.BORDER_FLAG if a[0] == b[0] == 640 else 0)

    def test_blocks(self):
        w = 8
        self.assertEqual(ga.blocks([0] * 8, w, 2), [])
        # two cells far apart: not the box around both, but a box each
        rows = [0b1] + [0] * 6 + [0b10000000]
        self.assertEqual(sorted(ga.blocks(rows, w, 2)), [(0, 0, 2, 2), (6, 6, 8, 8)])
        # most of the bounding box: one box
        rows = [0b11111111] * 4 + [0b00001111] * 4
        self.assertEqual(ga.blocks(rows, w, 2), [(0, 0, 8, 8)])
        # a column of blocks: one tall box
        rows = [0b11] * 8 + [0b11000000]
        self.assertEqual(sorted(ga.blocks(rows + [0] * 7, w, 2)), [(0, 0, 2, 8), (6, 8, 8, 10)])

    def test_large_ring_cut_to_where_it_adds(self):
        # a town's ring over the whole tile that the original covers except one corner:
        # only the blocks around that corner go in, the cuts flagged as the border is
        bounds = (0, 0, 2048, 2048)
        own = Element(0, FORM_POLYGON, 0xFFFF, 0, NO_NAME, 0x13,
                      [(0, 0, 0), (2048, 0, 0), (2048, 1500, 0), (1500, 1500, 0), (1500, 2048, 0), (0, 2048, 0)],
                      0, b"", False, -1)
        ring = square(10, 10, 2040, 2040)
        land = ga.LandUseIndex([((10, 10, 2040, 2040), [ring])])
        fill = ga.tile_fill(0, 0, 16, (0, 0), bounds, [background(2048), own], land)
        self.assertEqual(len(fill), 1)
        pts = fill[0].points
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        self.assertGreaterEqual(min(xs), 1000)
        self.assertGreaterEqual(min(ys), 1000)
        self.assertEqual((max(xs), max(ys)), (2040, 2040))
        for a, b in zip(pts, pts[1:] + pts[:1]):
            cut = (a[0] == b[0] == min(xs)) or (a[1] == b[1] == min(ys))
            self.assertEqual(a[2], ga.BORDER_FLAG if cut else 0)

    def test_coarser_keeps_flagged_edges(self):
        import math
        # the border edge (100, 0) -> (900, 0), then an arc back over the tile
        pts = [(100, 0, ga.BORDER_FLAG), (900, 0, 0)] + [
            (round(500 + 400 * math.cos(math.pi * k / 30)), round(400 * math.sin(math.pi * k / 30)), 0)
            for k in range(1, 30)]
        out = ga.coarser(pts, 8)
        self.assertLess(len(out), len(pts))
        self.assertEqual(out[:2], pts[:2])                  # the flagged edge and its flag stay
        self.assertTrue(all(p[2] == 0 for p in out[1:]))

    def test_an_outline_has_no_more_points_than_the_discs(self):
        from math import cos, pi, sin
        ring = [(round(2000 + 1500 * cos(2 * pi * k / 720)) + k % 2 * 6, round(2000 + 1500 * sin(2 * pi * k / 720)), 0) for k in range(720)]
        ring[10] = ring[10][:2] + (ga.BORDER_FLAG,)
        for shift in (0, 3):
            out = ga.at_most(ring, shift)
            self.assertLessEqual(len(out), ga.MOST_POINTS)
            self.assertGreater(len(out), 10)
            self.assertIn(ring[10], out)                                    # a flagged edge stays
        self.assertIs(ga.at_most(ring[:ga.MOST_POINTS], 0)[0], ring[0])     # few enough: as they are
        self.assertEqual(ga.at_most(ring[:200], 0), ring[:200])

    def test_outer_rings(self):
        outer_a = [(0, 0), (100, 0), (100, 100)]
        outer_b = [(0, 100), (0, 0)]
        hole = square(40, 40, 60, 60)
        rings = ga.outer_rings([outer_a, [(100, 100), (0, 100)], outer_b, hole])
        self.assertEqual(len(rings), 1)
        self.assertEqual(sorted(rings[0]), [(0, 0), (0, 100), (100, 0), (100, 100)])
        # members that do not close are left out
        self.assertEqual(ga.outer_rings([outer_a]), [])

    def test_rebuilt_tile_keeps_the_original_and_puts_the_fill_after_the_background(self):
        origin = (0, 0)
        elements = self.elements()
        data = encode_tile(elements, [], [], 16)
        entry = TileEntry(0, 0, 0, 0, 16, 0, len(data))
        layer = SimpleNamespace(shift=0, cell_w=640, cell_h=640)
        gdb = SimpleNamespace(layer=lambda i: layer, read=lambda off, n: data,
                              tile_origin=lambda L, e: origin, tile_bounds=lambda L, e: (0, 0, 640, 640))
        area = SimpleNamespace(inside=lambda p: False)
        land = ga.LandUseIndex([((100, 100, 600, 640), [square(100, 100, 600, 700)])])
        stats = Counter()
        out = parse_tile_elements(gc.rebuild_tile(gdb, 0, entry, {}, gc._Index([], 1280), area, stats, land), 16)
        polys = [e for e in out if e.form == FORM_POLYGON]
        self.assertEqual([e.attribute for e in polys], [0x1F, 0x13, 0x13, 0x12])
        self.assertEqual(polys[2].points, elements[1].points)                       # the original's own fill
        self.assertEqual([e.attribute for e in out if e.form == FORM_POLYLINE], [0x400004])
        self.assertEqual(stats["fill_polygons"], 1)
        # without land use the tile is as before
        same = gc.rebuild_tile(gdb, 0, entry, {}, gc._Index([], 1280), area, Counter())
        self.assertEqual([e.attribute for e in parse_tile_elements(same, 16)], [e.attribute for e in elements])
        # a full tile drops the fill first
        old = gc.TILE_ELEMENTS
        gc.TILE_ELEMENTS = 4
        try:
            stats = Counter()
            full = parse_tile_elements(gc.rebuild_tile(gdb, 0, entry, {}, gc._Index([], 1280), area, stats, land), 16)
        finally:
            gc.TILE_ELEMENTS = old
        self.assertEqual(len(full), 4)
        self.assertEqual(stats["fill_left_out"], 1)
        # and then roads, the major ones too when nothing else is left (Benelux, Dec 10: a
        # layer-4 tile 9 elements over the limit with every unnamed road gone)
        lines = [(0x400002, None, [(10 + 100 * k, 10), (10 + 100 * k, 600)], None) for k in range(3)]
        gc.TILE_ELEMENTS = 4
        try:
            stats = Counter()
            full = parse_tile_elements(gc.rebuild_tile(gdb, 0, entry, {}, gc._Index(lines, 1280), area, stats), 16)
        finally:
            gc.TILE_ELEMENTS = old
        self.assertEqual(len(full), 4)
        self.assertEqual(stats["roads_left_out"], 3)
        # a tile too large to encode at all (over 64 KB, Balkans Dec 12) is made to fit the
        # same way instead of stopping the build
        from ntg1.gdb_writer import TileOver64K
        real = gc.encode_tile

        def encode(elements, *args, **kw):
            if len(elements) > 4:
                raise TileOver64K(70000)
            return real(elements, *args, **kw)
        gc.encode_tile = encode
        try:
            stats = Counter()
            full = parse_tile_elements(gc.rebuild_tile(gdb, 0, entry, {}, gc._Index(lines, 1280), area, stats), 16)
        finally:
            gc.encode_tile = real
        self.assertEqual(len(full), 4)
        self.assertEqual(stats["roads_left_out"], 3)


if __name__ == "__main__":
    unittest.main()
