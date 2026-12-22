"""A detailed tile from OSM (ntg1/osm_tile.py, ntg1/osm_xac.py) and the reference rebuilders
(ntg1/xac_refs.py)."""
from __future__ import annotations

import collections
import os
import unittest

from tests.support import require_iso

from ntg1 import osm_tile

OSM = os.path.expanduser("~/.cache/ntg1/osm/monaco-latest.osm.pbf")
OSM_LU = os.path.expanduser("~/.cache/ntg1/osm/luxembourg-latest.osm.pbf")
SLOW = bool(os.environ.get("NTG1_SLOW_TESTS"))         # the Luxembourg tile takes about 3 minutes


def _nearest_reference(self, x, y, squared):
    """``_LinkGrid.nearest`` as first written: every cell of each ring."""
    c = self.CELL
    cx, cy = int(x) // c, int(y) // c
    best, seen = None, set()
    for r in range(self.reach + 1 + max(abs(cx), abs(cy))):
        ring = [(cx + i, cy + j) for i in range(-r, r + 1) for j in range(-r, r + 1) if max(abs(i), abs(j)) == r]
        for cell in ring:
            for lid in self.cells.get(cell, ()):
                if lid in seen:
                    continue
                seen.add(lid)
                d = squared(lid, x, y)
                if best is None or (d, self.order[lid]) < best:
                    best = (d, self.order[lid], lid)
        # every link not seen yet lies outside the square of cells reached: at least
        # r cells from the point's cell, so farther than r * CELL from the point
        if best is not None and best[0] < (r * c) ** 2:
            break
    return best[2]


class RuleTests(unittest.TestCase):
    def test_nearest_link_is_the_reference(self):
        """The ring search clipped to the occupied cells finds the link the first version
        finds, for points among the links, on cell borders, with ties, and far away."""
        import random
        from types import SimpleNamespace
        from ntg1.osm_xac import _LinkGrid
        rng = random.Random(5)
        for trial in range(6):
            pts, links = {}, {}
            ox, oy = rng.randrange(-300000, 600000), rng.randrange(-300000, 600000)
            for n in range(60):
                pts[n] = (ox + rng.randrange(0, 40000) // 512 * 512, oy + rng.randrange(0, 30000) // 512 * 512)
            for k in range(80):
                a, b = rng.sample(range(60), 2)
                links[1000 - k] = SimpleNamespace(a=a, b=b)

            def squared(lid, x, y):
                (ax, ay), (bx, by) = pts[links[lid].a], pts[links[lid].b]
                return min((ax - x) ** 2 + (ay - y) ** 2, (bx - x) ** 2 + (by - y) ** 2)
            grid = _LinkGrid(links, pts)
            probes = [(ox + rng.randrange(-5000, 45000), oy + rng.randrange(-5000, 35000)) for _ in range(150)]
            probes += [pts[n] for n in range(0, 60, 7)]
            probes += [(ox - 200000, oy + 10000), (ox + 10000, oy + 150000), (0, 0)]
            for x, y in probes:
                self.assertEqual(grid.nearest(x, y, squared), _nearest_reference(grid, x, y, squared), (trial, x, y))

    def test_nearest_spot_is_the_first_of_the_nearest(self):
        """A new name's nearest old named link (``build``): the grid over the links'
        middles with the measure 1.25 dx² + dy² gives what ``min`` over all of them gives,
        the first of equally near ones (middles that coincide, and equal measures)."""
        import random
        from ntg1.osm_xac import _LinkGrid, _Spot
        rng = random.Random(11)
        for trial in range(8):
            ox, oy = rng.randrange(-400000, 900000), rng.randrange(-400000, 900000)
            spots = [(ox + rng.randrange(0, 30000) // 256 * 256, oy + rng.randrange(0, 50000) // 256 * 256) for _ in range(300)]
            spots += rng.sample(spots, 40)              # the same place twice
            grid = _LinkGrid({k: _Spot(k, k) for k in range(len(spots))}, spots)

            def measure(k, x, y):
                return (spots[k][0] - x) ** 2 * 1.25 + (spots[k][1] - y) ** 2
            probes = [(ox + rng.randrange(-9000, 40000), oy + rng.randrange(-9000, 60000)) for _ in range(150)]
            probes += spots[::25] + [(ox - 300000, oy), (ox, oy + 700000), (0, 0)]
            for x, y in probes:
                want = min(range(len(spots)), key=lambda k: measure(k, x, y))
                self.assertEqual(grid.nearest(x, y, measure), want, (trial, x, y))

    def test_simplify_keeps_corners_and_junctions(self):
        pts = [(0, 0), (1000, 1), (2000, 0), (2000, 2000), (2001, 4000)]
        idx = osm_tile._simplify(pts, {1}, 2.0, osm_tile._metres(43.7))
        self.assertEqual(idx, [0, 1, 2, 4])

    def test_sides(self):
        s = osm_tile.Sides([(0, 0), (100, 0)], [(10000, 0)])
        self.assertTrue(s.inside((200, 50)))
        self.assertFalse(s.inside((9000, 0)))

    def test_sides_scan_only_the_rings(self):
        # the same answers as a scan of every cell of the square, ties included (the first
        # point found in scan order wins)
        import random

        def square_scan(self, p):
            x, y = p
            cx, cy = int(x // self.cell), int(y // self.cell)
            best, found_at = None, None
            for r in range(0, 240):
                for gx in range(cx - r, cx + r + 1):
                    for gy in range(cy - r, cy + r + 1):
                        if r and max(abs(gx - cx), abs(gy - cy)) != r:
                            continue
                        for qx, qy, side in self.grid.get((gx, gy), ()):
                            d = ((qx - x) * 1.117) ** 2 + (qy - y) ** 2
                            if best is None or d < best[0]:
                                best = (d, side)
                if best is not None and found_at is None:
                    found_at = r
                if found_at is not None and r >= found_at + 1:
                    break
            return bool(best and best[1])
        rnd = random.Random(7)
        inside = [(rnd.randrange(20000), rnd.randrange(20000)) for _ in range(200)] + [(500, 500)]
        outside = [(rnd.randrange(20000), rnd.randrange(20000)) for _ in range(200)] + [(500, 500)]
        s = osm_tile.Sides(inside, outside)
        for p in [(rnd.randrange(-9000, 29000), rnd.randrange(-9000, 29000)) for _ in range(500)] + [(500, 500)]:
            self.assertEqual(s.inside(p), square_scan(s, p), p)
        far = osm_tile.Sides([(0, 0)], [(40000, 0)])
        self.assertEqual([far.inside((19000 + i, 3)) for i in (0, 2000)], [True, False])


    def test_sides_packed_are_the_sides_as_lists(self):
        # ``Sides`` keeps its points packed (memory); the reference keeps them as it did
        # before, {cell: [(x, y, own)]}: the same cells, the same answers (ties included:
        # points given twice, own and other at one place), also from a pickle, from the
        # state the build caches of earlier versions hold, and when the unpacked cells
        # are dropped all the time. In Python (``NTG1_SIDES=python``): unpacking is for
        # its loop; then the compiled side test's answers, where the library is built.
        from unittest import mock
        with mock.patch.dict(os.environ, {"NTG1_SIDES": "python"}):
            inside, outside, asked, want = self._sides_packed_are_the_sides_as_lists()
        from ntg1 import native
        if native.side_test() is not None:
            s = osm_tile.Sides(inside, outside)
            self.assertFalse(s.open())                  # the compiled test reads the packed cells
            self.assertTrue(s._native())
            self.assertEqual([s.inside(p) for p in asked], want)

    def _sides_packed_are_the_sides_as_lists(self):
        import pickle
        import random

        class Plain:
            def __init__(self, inside_nodes, outside_nodes, cell=250):
                self.cell, self.grid = cell, {}
                self.lat0 = sum(y for _, y in inside_nodes) / len(inside_nodes) * 0.000009 if inside_nodes else None
                for side, pts in ((True, inside_nodes), (False, outside_nodes)):
                    for x, y in pts:
                        self.grid.setdefault((x // cell, y // cell), []).append((x, y, side))

            def inside(self, p):
                x, y = p
                cx, cy = int(x // self.cell), int(y // self.cell)
                best, found_at = None, None
                for r in range(0, 240):
                    for gx in range(cx - r, cx + r + 1):
                        edge = gx == cx - r or gx == cx + r
                        for gy in (range(cy - r, cy + r + 1) if edge else ((cy - r, cy + r) if r else (cy,))):
                            for qx, qy, side in self.grid.get((gx, gy), ()):
                                d = ((qx - x) * 1.117) ** 2 + (qy - y) ** 2
                                if best is None or d < best[0]:
                                    best = (d, side)
                    if best is not None and found_at is None:
                        found_at = r
                    if found_at is not None and r >= found_at + 1:
                        break
                return bool(best and best[1])
        rnd = random.Random(3)
        inside = [(rnd.randrange(-6000, 14000), rnd.randrange(-3000, 20000)) for _ in range(900)]
        outside = [(rnd.randrange(-6000, 14000), rnd.randrange(-3000, 20000)) for _ in range(900)]
        outside += rnd.sample(inside, 40) + [(x + 1, y) for x, y in rnd.sample(inside, 40)]
        inside += rnd.sample(inside, 20)
        asked = [(rnd.randrange(-9000, 17000), rnd.randrange(-6000, 23000)) for _ in range(1500)]
        asked += rnd.sample(inside, 60) + [(x + .5, y - .25) for x, y in rnd.sample(outside, 60)]
        plain = Plain(inside, outside)
        want = [plain.inside(p) for p in asked]
        s = osm_tile.Sides(inside, outside)
        self.assertEqual(dict(s.grid.items()), plain.grid)
        self.assertEqual((len(s.grid), s.lat0, s.cell), (len(plain.grid), plain.lat0, 250))
        self.assertEqual(list(s.flags), [(1 if any(o for _, _, o in plain.grid[c]) else 0)
                                         | (2 if not all(o for _, _, o in plain.grid[c]) else 0) for c in s.grid])
        self.assertEqual(s.grid.get((10 ** 6, 3)), None)
        self.assertNotIn((10 ** 6, 3), s.grid)
        self.assertEqual([s.inside(p) for p in asked], want)
        self.assertTrue(s.open())                   # every cell unpacked, for a job on one tile
        self.assertFalse(s.open())
        self.assertEqual((s._all, [s.inside(p) for p in asked]), (plain.grid, want))
        self.assertNotIn(b"_all", pickle.dumps(s))
        s.close()
        self.assertIsNone(s._all)
        again = pickle.loads(pickle.dumps(s))
        self.assertEqual([again.inside(p) for p in asked], want)
        earlier = osm_tile.Sides.__new__(osm_tile.Sides)
        earlier.__setstate__({"cell": 250, "grid": plain.grid, "lat0": plain.lat0})
        self.assertEqual(dict(earlier.grid.items()), plain.grid)
        self.assertEqual([earlier.inside(p) for p in asked], want)
        limit = osm_tile._HOT_POINTS
        osm_tile._HOT_POINTS = 50
        try:
            small, other = pickle.loads(pickle.dumps(s)), osm_tile.Sides(outside, inside)
            got = []
            for p in asked:
                got.append(small.inside(p))
                other.inside(p)
            self.assertEqual(got, want)
            self.assertLessEqual(sum(len(v) for v in small._hot.values()), 50 + 92 * 250)
        finally:
            osm_tile._HOT_POINTS = limit
        # other cell sizes and places that are not whole numbers: kept as they are
        odd = osm_tile.Sides([(0.5, 0), (700, 10)], [(3000, 0)], cell=400)
        self.assertEqual((odd.inside((100, 0)), odd.inside((2900, 5))), (True, False))
        self.assertEqual(dict(pickle.loads(pickle.dumps(odd)).grid.items()), {(0, 0): [(0.5, 0, True)],
                                                                             (1, 0): [(700, 10, True)], (7, 0): [(3000, 0, False)]})
        return inside, outside, asked, want

    def test_road_is_cut_at_the_old_border_node(self):
        # a road along x (its shape points go, the junction at x=600 stays); the old tile's nodes end at x=300 and the
        # neighbour's start at x=700, so the sides put the boundary near x=500. The old
        # border node is at x=620: the road has to end exactly there.
        from types import SimpleNamespace as NS
        y = 5550000
        ll = lambda x, yy: (x / 72000.0, yy * 0.000009)
        nodes = {i: ll(100 * i, y) for i in range(11)}
        nodes.update({20: ll(600, y + 100), 21: ll(600, y + 200), 30: ll(600, y - 700)})
        osm = NS(nodes=nodes, ways={1: ({"highway": "primary"}, list(range(11))),
                                    2: ({"highway": "residential"}, [6, 20, 21]),
                                    3: ({"highway": "residential"}, [6, 30])})
        sides = osm_tile.Sides([(100 * i, y) for i in range(4)], [(100 * i, y) for i in range(7, 11)])
        for inward in ({7: (590, y)},):                     # where the old road runs into the tile
            g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y)}, inward=inward)
            self.assertEqual(g.on_road, 1)
            self.assertEqual(g.border, {("border", 7): 7})
            self.assertEqual(g.nodes[("border", 7)], (620, y))
            self.assertEqual([(a, b) for _, a, b, _, _ in g.links if ("border", 7) in (a, b)], [(6, ("border", 7))])
            self.assertEqual(max(x for x, _ in g.nodes.values()), 620)      # nothing beyond it
            self.assertIn((0, 6), [(a, b) for _, a, b, _, _ in g.links])    # one straight piece up to the junction
            # the side roads at x=600 leave the tile where there is no border node: each
            # ends at a point both tiles would compute alike (the middle of the piece)
            self.assertEqual({g.nodes[n]: key for n, key in g.free_cuts.items()},
                             {(600, y + 100): (2, 6, 21), (600, y - 350): (3, 6, 30)})
        # the same road as a field track, which the selection leaves out: the old disc has
        # a road there (the border node is on it), so the track is taken in, and with it the
        # left-out way that joins it to the roads
        nodes = {i: ll(100 * i, y) for i in range(11)}
        osm = NS(nodes=nodes, ways={1: ({"highway": "residential"}, [0, 1, 2]), 2: ({"highway": "service"}, [2, 3, 4]),
                                    3: ({"highway": "track"}, [4, 5, 6, 7, 8]), 4: ({"highway": "track"}, [8, 9, 10])})
        g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y)}, include={"residential"}, inward={7: (590, y)})
        self.assertEqual((g.on_road, g.ways_added), (1, 2))
        self.assertEqual(sorted({w for _, _, _, _, w in g.links}), [1, 2, 3])
        g = osm_tile.tile_graph_from_osm(osm, sides, {}, include={"residential"})
        self.assertEqual(sorted({w for _, _, _, _, w in g.links}), [1])     # no border node, no track
        # a road that only passes near the border node at a right angle does not take it
        osm = NS(nodes={1: ll(620, y - 300), 2: ll(620, y + 300)}, ways={1: ({"highway": "primary"}, [1, 2])})
        g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y)}, inward={7: (590, y)})
        self.assertEqual(g.on_road, 0)

    def test_border_node_takes_the_agreed_road(self):
        # two parallel roads 10 m apart; on its own the border node takes the one it lies
        # on and reports both; with a road agreed (the neighbour's choice), that one
        from types import SimpleNamespace as NS
        y = 5550000
        ll = lambda x, yy: (x / 72000.0, yy * 0.000009)
        nodes = {i: ll(100 * i, y) for i in range(11)}
        nodes.update({40 + i: ll(100 * i, y + 10) for i in range(11)})
        osm = NS(nodes=nodes, ways={1: ({"highway": "primary"}, list(range(11))),
                                    5: ({"highway": "primary"}, [40 + i for i in range(11)])})
        sides = osm_tile.Sides([(100 * i, y) for i in range(4)], [(100 * i, y) for i in range(7, 11)])
        g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y)}, inward={7: (590, y)})
        self.assertEqual(osm_tile.placements(g), {7: (1, -1)})
        # ... with the road's next node on the tile's side and beyond (shape points are gone)
        self.assertEqual([r[1:] for r in g.border_roads[7]], [(1, -1, 0, 10, None), (5, -1, 40, 50, None)])
        self.assertEqual(g.border_on, {7: (1, -1, 0, 10, None)})
        self.assertLess(g.border_roads[7][0][0], 0.01)
        self.assertAlmostEqual(g.border_roads[7][1][0], 10.0, delta=0.5)
        g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y)}, inward={7: (590, y)}, agreed={7: (5, -1, 15.0)})
        self.assertEqual(osm_tile.placements(g), {7: (5, -1)})
        self.assertEqual(g.border_on, {7: (5, -1, 40, 50, None)})
        self.assertEqual([w for _, a, b, _, w in g.links if ("border", 7) in (a, b)], [5])
        self.assertEqual(len(g.free_cuts), 1)               # the other road ends at the estimated edge
        # the agreed road, the other way round: the tile's part is beyond the border node
        g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y)}, inward={7: (590, y)}, agreed={7: (5, 1, 15.0)})
        self.assertEqual(osm_tile.placements(g), {7: (5, 1)})
        # at a bend of the road the place is as near to two pieces: the one named is taken
        nodes = {0: ll(0, y), 1: ll(600, y), 2: ll(600, y + 600), 3: ll(1200, y + 600)}
        bend = NS(nodes=nodes, ways={1: ({"highway": "primary"}, [0, 1, 2, 3])})
        for piece, link in (((0, 1), (0, ("border", 7))), ((1, 2), (1, ("border", 7))), ((None, 2), (1, ("border", 7)))):
            g = osm_tile.tile_graph_from_osm(bend, sides, {7: (603, y - 3)}, inward={7: (590, y)},
                                             agreed={7: (1, -1, 10.0) + piece})
            self.assertEqual([(a, b) for _, a, b, _, _ in g.links if ("border", 7) in (a, b)], [link])
        # a road that is not there, or further away than agreed: the node stays off the roads
        for road in ((99, 1, 15.0), (5, -1, 6.0)):
            g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y)}, inward={7: (590, y)}, agreed={7: road})
            self.assertEqual(osm_tile.placements(g), {})

    def test_two_border_nodes_on_one_road_have_the_tile_on_different_sides(self):
        # two old roads crossed the edge 80 m apart; OSM has one of them 8 m from the
        # second border node and the other 12 m from it. The second node cannot go on the
        # first one's road with the tile on the same side again: it takes the other road
        from types import SimpleNamespace as NS
        y = 5550000
        ll = lambda x, yy: (x / 72000.0, yy * 0.000009)
        nodes = {i: ll(100 * i, y) for i in range(11)}
        nodes.update({40 + i: ll(100 * i, y + 20) for i in range(11)})
        osm = NS(nodes=nodes, ways={1: ({"highway": "primary"}, list(range(11))),
                                    5: ({"highway": "primary"}, [40 + i for i in range(11)])})
        sides = osm_tile.Sides([(100 * i, y) for i in range(4)], [(100 * i, y) for i in range(7, 11)])
        g = osm_tile.tile_graph_from_osm(osm, sides, {7: (620, y), 8: (700, y + 8)}, inward={7: (590, y), 8: (670, y + 8)})
        self.assertEqual(osm_tile.placements(g), {7: (1, -1), 8: (5, -1)})

    def test_a_junction_two_border_nodes_claim(self):
        # border node 7 has the junction (node 6) on the tile's side, border node 8 on the
        # road that leaves it northwards has it on the other side, and is nearer to it
        from types import SimpleNamespace as NS
        y = 5550000
        ll = lambda x, yy: (x / 72000.0, yy * 0.000009)
        nodes = {i: ll(100 * i, y) for i in range(11)}
        nodes[20] = ll(600, y + 300)
        osm = NS(nodes=nodes, ways={1: ({"highway": "primary"}, list(range(11))), 2: ({"highway": "primary"}, [6, 20])})
        sides = osm_tile.Sides([(100 * i, y) for i in range(4)], [(100 * i, y) for i in range(7, 11)])
        border, inward = {7: (620, y), 8: (600, y + 10)}, {7: (590, y), 8: (600, y + 50)}
        # on its own, or when 7's partner is in a tile that stays as it is: both keep their road
        for shared in (None, {8}):
            g = osm_tile.tile_graph_from_osm(osm, sides, border, inward=inward, shared=shared)
            self.assertEqual(osm_tile.placements(g), {7: (1, -1), 8: (2, 1)})
            self.assertIn(6, g.nodes)
        # both partners in tiles built together: the nearer border node decides, as it
        # does in the other tile, which has the junction then; 7 is left without its road
        g = osm_tile.tile_graph_from_osm(osm, sides, border, inward=inward, shared={7, 8})
        self.assertEqual(osm_tile.placements(g), {8: (2, 1)})
        self.assertNotIn(6, g.nodes)

    def test_blocks_per_band(self):
        from ntg1 import xac_tile
        from ntg1.core import InvalidError
        self.assertEqual(xac_tile.allot_blocks([10000, 0, 50000], 4), [1, 0, 3])
        self.assertEqual(xac_tile.allot_blocks([31000, 0, 20000], 3), [2, 0, 1])
        with self.assertRaises(InvalidError):
            xac_tile.allot_blocks([31000, 100, 20000], 3)
        # a tile that grows takes spare blocks, and only as many as it needs
        self.assertEqual(xac_tile.allot_blocks([31000, 100, 20000], 3, spare=5), [2, 1, 1])
        with self.assertRaises(InvalidError):
            xac_tile.allot_blocks([91000, 100, 20000], 3, spare=2)

    def test_direction_bits_are_the_travel_from_the_first_node(self):
        from ntg1 import osm_xac as ox
        from ntg1.local_records import travel
        for d, bits in ox.DIRECTION_BITS.items():
            self.assertEqual((travel(bits, 0), travel(bits, 1)), (d, -d if d != 2 else 2))

    def test_block_bands(self):
        # a chain 0-1-2-3-4-5-6 of local roads; the level-2 network is link 0 (nodes 0, 1)
        from types import SimpleNamespace as NS
        from ntg1 import osm_xac as ox
        links = {i: NS(a=i, b=i + 1, word=4) for i in range(6)}
        links[2].word = 3                                   # nodes 2, 3: a more important road
        tile = NS(links=links, nodes={i: (i, 0) for i in range(7)})
        bands = ox.block_bands(tile, {2: ({0}, {0})})
        self.assertEqual(bands[:3], [set(), set(), {0, 1, 2}])       # the network and one link away
        self.assertEqual(bands[3:], [set(), set(), {3, 4}])          # class 3 and its neighbours
        bands = ox.block_bands(tile, {2: ({0, 1}, ()), 4: ({0}, ())})
        self.assertEqual(bands[0], {0, 1, 2})
        self.assertEqual(bands[2], {3})
        links[3].word = 3                                   # node 4 too
        bands = ox.block_bands(tile, {2: ({0, 1}, ()), 4: ({0}, ())})
        self.assertEqual(bands[3:], [{4, 5}, set(), set()])          # the middle of the first network

    def test_levels_over_a_group_of_tiles(self):
        # Two tiles side by side. A: outer border node 0 - 1 - 2 (shared with B) and a
        # branch 1 - 3 (shared with B too). B: 2' - 5 - 6 (outer border node); B's node at
        # the branch (3') leads nowhere. A alone keeps the branch (a route between two of
        # its border nodes); over the group it goes: no route across the two tiles uses it.
        from types import SimpleNamespace as NS
        from ntg1 import osm_xac as ox
        tail = [0, 1, 0x8002, 1, 0x8002, 1, 0x8002, 0, 0]          # slots at levels 1 to 3
        link = lambda a, b: NS(a=a, b=b, word=3, pair=())
        a = NS(nodes={0: (0, 0), 1: (1000, 0), 2: (2000, 0), 3: (1000, 1000)},
               links={0: link(0, 1), 1: link(1, 2), 2: link(1, 3)}, border={0: tail, 2: tail, 3: tail}, forbidden=set())
        b = NS(nodes={2: (2000, 0), 3: (1000, 1000), 5: (3000, 0), 6: (4000, 0)},
               links={0: link(2, 5), 1: link(5, 6)}, border={2: tail, 3: tail, 6: tail}, forbidden=set())
        tables = NS(primaryValues=[1.0] * 512, auxiliaryValues=[0.0] * 8)
        alone = ox.level_selection(a, tables, 3)[0]
        self.assertEqual(alone, {0, 1, 2})
        group = ox.group_selection({"A": a, "B": b}, tables, 3, {"A": {0, 1, 2}, "B": {0, 1}})
        self.assertEqual(group, {"A": {0, 1}, "B": {0, 1}})
        # the tile's own selection then follows what the group chose
        runs = ox.level_selection(a, tables, 3, {0, 1, 2}, group["A"])[1]
        self.assertEqual([[i for i, _ in run] for run in runs], [[0, 1]])       # one link from node 0 to node 2

    def test_a_main_road_keeps_the_crossing_the_disc_has_at_the_level(self):
        # A: outer border node 0 - 1, and from 1 two ways into B, over the crossing 2 and,
        # longer, over the crossing 3; B: 2' - 5 and 3' - 7 - 5, 5 - 6 (outer). The best
        # route from 0 to 6 needs only the first, but the disc has both crossings at level 3
        # (a main road between two towns): a main road keeps its crossing, a lesser one or
        # one that ends at the edge does not, nor a pair whose road is another now (a join
        # without a route over it). At level 2 a tile's own border nodes decide.
        from types import SimpleNamespace as NS
        from ntg1 import osm_xac as ox
        tail = [0, 1, 0x8002, 1, 0x8002, 1, 0x8002, 0, 0]          # slots at levels 1 to 3
        tables = NS(primaryValues=[1.0] * 512, auxiliaryValues=[0.0] * 8)

        def group(cls, beyond=True):
            link = lambda a, b: NS(a=a, b=b, word=cls, pair=())
            a = NS(nodes={0: (0, 0), 1: (1000, 0), 2: (2000, 0), 3: (2000, 3000)},
                   links={0: link(0, 1), 1: link(1, 2), 2: link(1, 3)}, border={0: tail, 2: tail, 3: tail}, forbidden=set())
            b = NS(nodes={2: (2000, 0), 3: (2000, 3000), 5: (3000, 0), 6: (4000, 0), 7: (3000, 3000)},
                   links={0: link(2, 5), 1: link(5, 6), 3: link(7, 5)}, border={2: tail, 3: tail, 6: tail}, forbidden=set())
            if beyond:
                b.links[2] = link(3, 7)
            return {"A": a, "B": b}, {"A": set(a.links), "B": set(b.links)}
        best = {"A": {0, 1}, "B": {0, 1}}
        for packed in (None, False):
            choose = lambda tiles, within, level=3, joins=(): ox.group_selection(tiles, tables, level, within, joins, packed=packed)
            self.assertEqual(choose(*group(2)), {"A": {0, 1, 2}, "B": {0, 1, 2, 3}})
            self.assertEqual(choose(*group(3)), best)
            self.assertEqual(choose(*group(2, beyond=False)), best)
            self.assertEqual(choose(*group(2), joins=[(("A", 3), ("B", 3))]), best)
            self.assertEqual(choose(*group(2), level=2), best)

    def test_a_new_border_pair_carries_the_levels_its_road_is_chosen_for(self):
        # A new road (a motorway opened since 2017) crosses from A to B where the disc has
        # no border node: a new pair 9 / 9', with a slot at level 1 only. The old crossing
        # (2) is on a longer way round. A: outer node 0 - 1, then 1 - 9 (new) and 1 - 2
        # (old, long); B: 9' - 5 and 2' - 5 (long), 5 - 6 (outer).
        from types import SimpleNamespace as NS
        from ntg1 import osm_xac as ox
        tail = [0, 1, 0x8002, 1, 0x8002, 1, 0x8002, 0, 0]          # slots at levels 1 to 3
        link = lambda a, b: NS(a=a, b=b, word=3, pair=())
        a = NS(nodes={0: (0, 0), 1: (1000, 0), 2: (2000, 3000), 9: (2000, 0)},
               links={0: link(0, 1), 1: link(1, 2), 2: link(1, 9)},
               border={0: tail, 2: tail, 9: list(ox.NEW_BORDER_TAIL)}, forbidden=set())
        b = NS(nodes={2: (2000, 3000), 9: (2000, 0), 5: (3000, 0), 6: (4000, 0)},
               links={0: link(2, 5), 1: link(5, 6), 2: link(9, 5)},
               border={2: tail, 6: tail, 9: list(ox.NEW_BORDER_TAIL)}, forbidden=set())
        tables = NS(primaryValues=[1.0] * 512, auxiliaryValues=[0.0] * 8)
        # level 2, per tile: without the new node only the old crossing's road is a through
        # route; with it the new road is one too
        self.assertEqual(ox.level_selection(a, tables, 2)[0], {0, 1})
        self.assertEqual(ox.level_selection(a, tables, 2, also={9})[0], {0, 1, 2})
        self.assertEqual(ox.level_selection(a, tables, 2, also={9, 77})[0], {0, 1, 2})     # 77: no node of the tile
        # level 3, over both tiles: the pair is one place, the route takes the new road
        within = {"A": {0, 1, 2}, "B": {0, 1, 2}}
        pair = (("A", 9), ("B", 9))
        self.assertEqual(ox.group_selection({"A": a, "B": b}, tables, 3, within), {"A": {0, 1}, "B": {0, 1}})
        self.assertEqual(ox.group_selection({"A": a, "B": b}, tables, 3, within, [pair]), {"A": {0, 2}, "B": {1, 2}})
        # a pair that leads to a tile outside the search is an outer border node on request
        self.assertEqual(ox.group_selection({"A": a}, tables, 2, {"A": {0, 1, 2}}, [pair]), {"A": {0, 1}})
        self.assertEqual(ox.group_selection({"A": a}, tables, 2, {"A": {0, 1, 2}}, [pair], [("A", 9), ("B", 9)]),
                         {"A": {0, 1, 2}})

    def test_an_old_border_node_keeps_the_levels_it_gains_when_its_slots_are_read_again(self):
        # build() reads an old border node's slots again (the neighbours laid out before
        # have moved): build_group's marks for the levels the node gains must stay, or the
        # node has no tail at those levels and the road is cut there (D11 at Hradec, Dec 14)
        from ntg1 import osm_xac as ox
        marked = [0, 7, 0x8010, 7, 0x8020, 0, 0x8001, 0, 1]         # slots 12--, marked at 3 and 4
        again = ox._with_marks([0, 9, 0x8040, 9, 0x8060, 0, 0x8000, 0, 0], marked)
        self.assertEqual(again, [0, 9, 0x8040, 9, 0x8060, 0, 0x8001, 0, 1])
        self.assertTrue(ox._placeholder(again, 3) and ox._placeholder(again, 4))
        self.assertFalse(ox._placeholder(again, 2))
        # a level the node has is left as the disc has it, and a tail without marks too
        plain = [0, 9, 0x8040, 9, 0x8060, 9, 0x8080, 0, 0]
        self.assertEqual(ox._with_marks(list(plain), marked), plain[:8] + [1])
        self.assertEqual(ox._with_marks(list(plain), plain), plain)

    def test_an_old_border_node_whose_road_changed(self):
        # The disc's slots at an old border node were chosen for the road of 2017. Where
        # the road there is still the disc's, they stand; where it is a road built since
        # (no disc link under it) or a rule gave it another class, the levels are chosen
        # again (build_group joins such a pair at levels 3 and 4)
        from types import SimpleNamespace as NS
        from ntg1 import osm_xac as ox
        link = lambda a, b: NS(a=a, b=b)
        tags = {"highway": "primary"}
        nt = NS(tile=NS(links={0: link(0, 9), 1: link(1, 9), 2: link(2, 9), 3: link(3, 9), 4: link(4, 9), 5: link(5, 9)}),
                link_info={0: dict(tags=tags, old=(40, True), names=[]),                 # the disc's link
                           1: dict(tags=tags, old=None, names=[]),                       # built since
                           2: dict(tags=tags, old=(48, True), names=[], driven=0),       # raised over the group
                           3: dict(tags=None, old=(56, True), names=[]),                 # connector: a disc word
                           4: dict(tags=tags, old=None, names=[], like=0),               # like its way's disc piece
                           5: dict(tags=tags, old=(64, False), names=[], ramp=1)},       # a slip road's class
                old_of_border={0: 100, 1: 108, 2: 116, 3: 124, 4: 132, 5: 140})
        self.assertEqual(ox._changed_at(nt), {1, 2, 5})

    def test_classes_over_a_group_of_tiles(self):
        # A motorway (class 0, one-way west -> east) crosses from tile A into tile B at an
        # old border node pair; in B a piece of it took a service road's class. A second
        # carriageway runs back. Both lead outside at their far ends. Each tile on its own
        # finds its class-0 network in one piece; driven, the east-bound one is cut in B.
        from types import SimpleNamespace as NS
        from ntg1 import osm_xac as ox
        from ntg1.xac_tile import TileLink
        mw = {"highway": "motorway", "oneway": "yes"}
        east, west, service = 0x08 | 0x20, 0x10 | 0x20, 0x08 | 0xC6

        def tile(nodes, links, border):
            info = {i: dict(tags=mw, old=(8 * i, True), names=[]) for i in links}
            return ox.NewTile(NS(nodes=nodes, links={i: TileLink(i, *l) for i, l in links.items()}),
                              info, {n: 100 + n for n in border})
        a = tile({0: (0, 0), 1: (5000, 0), 10: (0, 20), 11: (5000, 20)},
                 {0: (0, 1, east), 1: (10, 11, west)}, (0, 1, 10, 11))
        b = tile({1: (5000, 0), 2: (5600, 0), 3: (6100, 0), 4: (15000, 0), 11: (5000, 20), 14: (15000, 20), 7: (5600, 300)},
                 {0: (1, 2, east), 1: (2, 3, service), 2: (3, 4, east), 3: (11, 14, west),
                  9: (2, 7, 0xC6)}, (1, 4, 11, 14))
        b.link_info[9] = dict(tags={"highway": "service"}, old=None, names=[])
        views = {"A": ox.class_view(a), "B": ox.class_view(b)}
        self.assertEqual(sorted(views["B"][0]), [0, 1, 2, 3])               # the yard's road is no main road
        b.link_info[1] = dict(b.link_info[1], tags=dict(mw, access="no"))   # a section OSM closes: left out
        self.assertEqual(sorted(ox.class_view(b)[0]), [0, 2, 3])
        b.link_info[1] = dict(b.link_info[1], tags=mw)
        self.assertEqual(views["B"][0][3][3:], (0, -1, 0))                  # class, travel b -> a, motorway
        report = {}
        classes = ox.group_classes(views, report=report)
        self.assertEqual(classes, {"B": {1: 0}})
        self.assertEqual((report["links"], report["tiles"], report["levels"][0]["raised"]), (1, 1, 1))
        ox.apply_classes(b, classes["B"])
        self.assertEqual((b.tile.links[1].word, b.link_info[1]["driven"]), (service & ~7, 0))
        self.assertEqual(ox.group_classes({"A": ox.class_view(a), "B": ox.class_view(b)}), {})
        # a new border node pair joins two tiles as well
        b.tile.links[1] = TileLink(1, 2, 3, service)
        del b.old_of_border[1], a.old_of_border[1]
        views = {"A": ox.class_view(a), "B": ox.class_view(b)}
        report = {}
        self.assertEqual(ox.group_classes(views, report=report), {})        # two dead ends: no way round at all
        self.assertEqual((report["levels"][0]["parts_left"], report["outside_places"]), (3, 2))
        self.assertEqual(ox.group_classes(views, [[("A", 1), ("B", 1)]]), {"B": {1: 0}})

    def test_replace_unit(self):
        from struct import pack, unpack_from
        from ntg1 import osm_xac as ox
        def container(units, b):
            stride = 16 if b else 12
            head_len = 24 + stride * len(units)
            body, entries = b"", []
            for tile, data in units:
                smart = b"SMART XAC HEADER" + pack(">IHH", 4, 1, tile)
                at = head_len + len(body) + len(smart)
                entries.append(pack(">HHII", tile, 0, at, len(data)) + (pack(">I", 8) if b else b""))
                body += smart + data + (b"ZFZFZFZF" if b else b"")
            return b"VERYSMART XAC HD" + pack(">IHH", head_len - 20, 1, len(units)) + b"".join(entries) + body
        for b in (True, False):
            raw = container([(5, b"A" * 8), (7, b"B" * 12), (9, b"C" * 4)], b)
            new = ox.replace_unit(raw, 7, b, b"N" * 20)
            self.assertEqual(new, container([(5, b"A" * 8), (7, b"N" * 20), (9, b"C" * 4)], b))
            self.assertEqual(ox.unit_entry(new, 9, b)[1], ox.unit_entry(raw, 9, b)[1] + 8)
            self.assertIsNone(ox.unit_entry(raw, 6, b))


class TooLargeTests(unittest.TestCase):
    """The size check before a group's layout (``osm_xac.too_large``)."""

    def test_spare_blocks_go_in_layout_order(self):
        from ntg1 import osm_xac
        from ntg1.xac_tile import BLOCK_BYTES as B
        sizes = {"A": (2, [3 * B]), "B": (2, [2 * B, B]), "C": (2, [B]), "D": (1, [40 * B])}
        # A takes the one spare block, so B (three blocks) finds none; D needs more than 34
        self.assertEqual([t for t, _ in osm_xac.too_large(["A", "B", "C", "D"], sizes, 1)], ["B", "D"])
        self.assertEqual([t for t, _ in osm_xac.too_large(["B", "A", "C"], sizes, 1)], ["A"])
        self.assertEqual(osm_xac.too_large(["A", "B", "C"], sizes, 2), [])
        self.assertEqual(osm_xac.too_large(["A"], sizes, 0), [("A", (3 * B, 2))])

    def test_a_half_uses_only_the_blocks_it_needs(self):
        from ntg1 import osm_xac
        from ntg1.xac_tile import BLOCK_BYTES as B
        sizes = {"H": (10, [B]), "T": (1, [3 * B])}
        self.assertEqual(osm_xac.too_large(["H", "T"], sizes, 2, {"H"}), [])
        self.assertEqual([t for t, _ in osm_xac.too_large(["H", "T"], sizes, 1, {"H"})], ["T"])


class BorderRemapTests(unittest.TestCase):
    def test_every_old_node_at_a_place_gets_a_new_address(self):
        from types import SimpleNamespace as N
        from ntg1.osm_xac import _by_place
        old = [N(x=5, y=5, sectionOffset=0, recordOffset=0x51c0), N(x=5, y=5, sectionOffset=0, recordOffset=0x51f4),
               N(x=7, y=7, sectionOffset=0, recordOffset=0x10), N(x=7, y=7, sectionOffset=0, recordOffset=0x20),
               N(x=9, y=9, sectionOffset=0, recordOffset=0x30)]
        nodes = [N(x=5, y=5, tail=True), N(x=7, y=7, tail=True), N(x=7, y=7, tail=True), N(x=9, y=9, tail=False)]
        addresses = {("N", 0): (1, 0x257c), ("N", 1): (2, 0x40), ("N", 2): (2, 0x30), ("N", 3): (3, 0)}
        got = {p.recordOffset: v for p, v in _by_place(old, addresses, nodes)}
        # two old nodes, one new: both to it; two and two: in order; no tail: not a border node
        self.assertEqual(got, {0x51c0: (1, 0x257c), 0x51f4: (1, 0x257c), 0x10: (2, 0x30), 0x20: (2, 0x40)})


class PairEndsTests(unittest.TestCase):
    def test_ends_cut_apart_on_one_road_pair_and_meet(self):
        from types import SimpleNamespace as N
        from ntg1.osm_xac import _pair_ends
        y = 5_520_000                                   # about 49.7 degrees north: 1 unit about 1 m
        a = N(free_cuts={"a1": (10, 1, 2), "a2": (20, 5, 6), "a3": (30, 7, 8), "a4": (40, 9, 10)},
              nodes={"a1": (100, y), "a2": (500, y), "a3": (900, y), "a4": (1300, y)})
        b = N(free_cuts={"b1": (10, 1, 2), "b2": (21, 6, 99), "b3": (31, 77, 88), "b4": (40, 11, 12)},
              nodes={"b1": (100, y), "b2": (540, y), "b3": (900, y), "b4": (1600, y)})
        exact, loose = _pair_ends({"A": a, "B": b}, ["A", "B"])
        # the same piece at the same place; another way that meets the road at an OSM node,
        # 40 m on; not a road of the same way or node; the same way but too far apart
        self.assertEqual(exact, [[("A", "a1"), ("B", "b1")]])
        self.assertEqual(loose, [[("A", "a2"), ("B", "b2")]])
        self.assertEqual(b.nodes["b2"], (500, y))       # the later tile's end moves to the other's place
        self.assertEqual(b.nodes["b4"], (1600, y))


class AgreeTests(unittest.TestCase):
    def test_one_road_for_a_shared_border_node(self):
        from ntg1.osm_xac import _agree, _on_its_road, NO_ROAD, AGREED_SLACK_M as slack
        G = osm_tile.OsmTileGraph
        place = {k: (100 * k, 5) for k in range(1, 9)}
        # tile A: its nodes on ways 10, 30, 40, 50, 70, 80, 90 towards the way's start; 5 on no road
        a = G(nodes={("border", k): xy for k, xy in place.items()}, border={("border", k): k for k in place},
              border_on={1: (10, -1, "p", "q", None), 2: (30, -1, "p", "q", None), 3: (40, -1, "p", "q", None),
                         4: (50, -1, "p", "q", None), 6: (70, -1, "p", "e", "e"), 7: (80, -1, "p", "q", None),
                         8: (90, -1, "p", "j", None)},
              border_roads={1: [(3.0, 10, -1, "p", "q", None), (8.0, 20, -1, "r", "s", None)], 2: [(1.0, 30, -1, "p", "q", None)],
                            3: [(1.0, 40, -1, "p", "q", None)], 4: [(2.0, 50, -1, "p", "q", None)],
                            6: [(0.5, 70, -1, "p", "e", "e")], 7: [(1.0, 80, -1, "p", "q", None)],
                            8: [(4.0, 90, -1, "p", "j", None)]})
        # tile B has the same places under its own keys: 11 on way 20 (it could take 10
        # too), 12 on no road, 13 on way 40 as A, 14 on way 60 (A's way 50 does not run
        # into B there, and 60 is further away), 15 on no road, 16 on way 71, into which
        # A's way 70 goes on at OSM node e, 17 on A's way 80 but on another piece of it,
        # 18 on way 91, which meets A's way 90 at a junction (node j, not a joint)
        b = G(nodes={("border", k + 10): xy for k, xy in place.items()}, border={("border", k + 10): k + 10 for k in place},
              border_on={11: (20, 1, "s", "r", None), 13: (40, 1, "q", "p", None), 14: (60, 1, "x", "y", None),
                         16: (71, 1, "z", "e", "e"), 17: (80, 1, "v", "w", None), 18: (91, 1, "z", "j", None)},
              border_roads={11: [(8.0, 20, 1, "s", "r", None), (3.0, 10, 1, "q", "p", None)], 13: [(1.0, 40, 1, "q", "p", None)],
                            14: [(6.0, 60, 1, "x", "y", None)], 16: [(0.5, 71, 1, "z", "e", "e")],
                            17: [(20.0, 80, 1, "v", "w", None)], 18: [(9.0, 91, 1, "z", "j", None)]})
        decided, counts = _agree({"A": a, "B": b}, ["A", "B"])
        self.assertEqual({k: v[:2] for k, v in decided["A"].items()},
                         {1: (10, -1), 2: (30, -1), 3: (40, -1), 4: (50, -1), 6: (70, -1), 7: (80, -1), 8: (90, -1)})
        self.assertEqual({k: v[:2] for k, v in decided["B"].items()},
                         {11: (10, 1), 12: (30, 1), 13: (40, 1), 14: (50, 1), 16: (71, 1), 17: (80, 1), 18: (90, 1)})
        # how far the road may lie: as measured, and a little more
        self.assertEqual((decided["B"][11][2], decided["B"][12][2], decided["B"][17][2]), (3.0 + slack, 1.0 + slack, 1.0 + slack))
        self.assertEqual(counts, {"a road both take": 1, "the road of the one tile": 1, "agree": 2,
                                  "the nearer of two roads": 3, "no road": 1})
        # B was given A's road for node 12 before and is still not on it: no road for both
        again, counts = _agree({"A": a, "B": b}, ["A", "B"], {"B": {12: (30, 1, 6.0)}})
        self.assertEqual((again["A"][2], again["B"][12], counts["no road for both"]), (NO_ROAD, NO_ROAD, 1))
        self.assertFalse(_on_its_road(a, 2, NO_ROAD))
        self.assertTrue(_on_its_road(b, 12, NO_ROAD))
        self.assertEqual(_agree({"A": a, "B": b}, ["A", "B"], {"A": {2: NO_ROAD}})[0]["B"][12], NO_ROAD)     # and it stays so
        # B was given A's road for node 18 and cannot take it: now A is given B's
        again, _ = _agree({"A": a, "B": b}, ["A", "B"], {"B": {18: decided["B"][18]}})
        self.assertEqual((again["A"][8][:2], again["B"][18][:2]), ((91, -1), (91, 1)))
        self.assertEqual((again["A"][8][3:], again["B"][18][3:]), (("j", "z"), ("z", "j")))
        # a road both could take but neither did is not the answer: the nearer of their own
        a.border_roads[4].append((12.0, 55, -1, "x", "y", None))
        b.border_roads[14].append((12.0, 55, 1, "y", "x", None))
        decided, counts = _agree({"A": a, "B": b}, ["A", "B"])
        self.assertEqual((decided["A"][4][:2], decided["B"][14][:2]), ((50, -1), (50, 1)))
        self.assertTrue(_on_its_road(b, 13, decided["B"][13]))
        self.assertFalse(_on_its_road(b, 17, decided["B"][17]))      # the way, but 20 m off
        # the piece of the road is A's, seen from the other side of the border node
        self.assertEqual((decided["A"][7][3:], decided["B"][17][3:]), (("p", "q"), ("q", "p")))


class DiscTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_iso()
        from tests.support import disc
        cls.disc = disc()

    def section(self, member, name):
        m = next(x for x in self.disc.members if x.name == member)
        s = next(s for s in self.disc.inspect(m).sections if s.name == name)
        return s, self.disc.read(m.offset + s.offset, s.size)

    def test_unreadable_house_number_record_is_dropped(self):
        """NL0T's street 3447 has a chain that runs past its record (so do ten of PO1D's):
        that record comes out empty and is listed; every other record keeps its groups and links."""
        from struct import unpack_from
        from ntg1 import xac_refs
        _, hn = self.section("ED722_NL0T_1.xac", "HAUSNUMMERN")
        unreadable = []
        new = xac_refs.rebuild_house_numbers(hn, lambda n, g, c: c, unreadable)
        self.assertEqual(unreadable, [3447])

        def records(section):
            count, t_off, _, _, p_off, _ = unpack_from(">6I", section, 24)
            bounds = [int.from_bytes(section[t_off + 3 * i:t_off + 3 * i + 3], "big") for i in range(count)]
            return [section[p_off + bounds[i]:p_off + bounds[i + 1]] for i in range(count - 1)]

        def groups(recs):                   # [(group head, [(block, word)...])...] per record
            out, prev = [], None
            for i, rec in enumerate(recs):
                if i == 3447 or rec[:1] == b"\0":
                    out.append(rec if i != 3447 else None)
                    continue
                gs, p = [], 0
                while p < len(rec):
                    q = p + 1 + xac_refs._SIDE_BYTES[rec[p] & 15] + xac_refs._SIDE_BYTES[rec[p] >> 4]
                    head, chain = rec[p:q], []
                    while True:
                        h, item = rec[q], rec[q:q + xac_refs._CHAIN_LENGTH[rec[q] & 0x60]]
                        if len(item) == 3:
                            prev = (item[2], ((item[0] & 0x3F) << 8) | item[1])
                        elif len(item) == 2:
                            prev = (prev[0], prev[1] + ((((item[0] & 0x1F) << 8) | item[1]) - 0x1000))
                        else:
                            prev = (prev[0], prev[1] + (item[0] & 0x1F) - 0x10)
                        chain.append(prev)
                        q += len(item)
                        if not h & 0x80:
                            break
                    gs.append((head, chain))
                    p = q
                out.append(gs)
            return out
        old_recs, new_recs = records(hn), records(new)
        self.assertEqual(len(new_recs), len(old_recs))
        self.assertEqual(new_recs[3447], b"")
        self.assertEqual(groups(new_recs), groups(old_recs))

    def test_level_2_without_blocks_as_the_disc_writes_it(self):
        """A tile's level-2 member emptied (the half of a split tile without level 2) is a
        native empty one (DE4W, FI1X…: 308 bytes, header and ZF-NAMEN) up to the bytes that
        name the tile; its xah row is a native empty row (box, count 0, tail)."""
        from struct import unpack_from
        from ntg1 import osm_xac
        from ntg1.subset import EMPTY_BOX, tile_table
        table = tile_table(self.disc, strict=False)
        members = {m.name: m for m in self.disc.members}
        empty = [t for (t, lv), (c, _) in table.rows.items() if lv == 2 and c == 0
                 and "ED722_%s_2.xac" % table.codes[t] in members]
        self.assertGreaterEqual(len(empty), 19)
        names = osm_xac.empty_level2_names(self.disc, table)
        native = members["ED722_DE4W_2.xac"]
        native = self.disc.read(native.offset, native.size)
        identity = set(range(24, 28)) | set(range(34, 38)) | set(range(53, 58)) | set(range(76, 80)) \
            | {81, 181} | set(range(108, 112))
        # a tile that is without level 2 on the disc and stays so (DE4W in Germany's build):
        # from its own header the member is the disc's, byte for byte
        for t in empty:
            m = members["ED722_%s_2.xac" % table.codes[t]]
            own = osm_xac._sections_of(self.disc, m)
            self.assertEqual([n for n, _ in own], ["XAC HEADER", "ZF-NAMEN"])
            self.assertEqual(osm_xac.empty_level2(own[0][1], names)[0], self.disc.read(m.offset, m.size), table.codes[t])
        for code in ("LU00", "CZ0A", "DE4V"):
            m = members.get("ED722_%s_2.xac" % code)
            if m is None:
                continue
            old = osm_xac._sections_of(self.disc, m)
            new, layout = osm_xac.empty_level2(old[0][1], names)
            self.assertEqual(len(new), len(native))
            self.assertEqual([n for n, _, _ in layout], ["XAC HEADER", "ZF-NAMEN"])
            self.assertEqual(new[196:], native[196:])
            differ = {i for i in range(196) if new[i] != native[i]}
            self.assertLessEqual(differ, identity, code)
            self.assertEqual(new[108:112], old[0][1][108:112])
        # a native empty row: box, count 0, the tail every empty row has
        xah = members["ED722.xah"]
        raw = self.disc.read(xah.offset, xah.size)
        at = {s.name: s.offset for s in self.disc.inspect(xah).sections}["XAC-STRUKTUR L2"]
        t = table.codes.index("DE4W")
        r = at + 24 + 44 * t
        self.assertEqual(raw[r:r + 16], EMPTY_BOX)
        self.assertEqual(unpack_from(">H", raw, r + 16)[0], 0)
        self.assertEqual(raw[r + 20:r + 44], table.empty_row_tail)

    def test_a_tile_with_roads_and_no_street_names(self):
        """CS0U has roads but no ZE-NAMEN, ZE-NAMEN-MMI or HAUSNUMMERN (the only such tile in
        AB/BA/CS/MK); build keeps it without names, and the read-back counts none."""
        from ntg1 import osm_xac
        m = next(x for x in self.disc.members if x.name == "ED722_CS0U_1.xac")
        names = [s.name for s in self.disc.inspect(m).sections]
        self.assertIn("VEKTORBLOCK", names)
        self.assertNotIn("ZE-NAMEN", names)
        self.assertEqual(osm_xac.check_names(self.disc, "ED722_CS0U"), {"names": 0, "with_links": 0, "stale": 0})

    def test_rebuilders_keep_content(self):
        from ntg1 import xac_refs
        from ntg1.housenumbers import HouseNumberDecoder
        from ntg1.pois import PoiDecoder
        s, hn = self.section("ED722_MO00_1.xac", "HAUSNUMMERN")
        new = xac_refs.rebuild_house_numbers(hn, lambda n, g, c: c)

        def chains(section, sec):
            return {k: [(g.flags, g.chain) for g in v] for k, v in HouseNumberDecoder.decode(section, sec)["streets"].items()}
        self.assertEqual(chains(new, s), chains(hn, s))
        _, po = self.section("ED722_MO00_1.xac", "LOCAL POIS")
        new = xac_refs.rebuild_pois(po[20:], lambda i, k, b, o: (b, o))
        key = lambda p: (p["x"], p["y"], p["linkBlock"], p["linkOffset"])
        self.assertEqual([key(p) for p in PoiDecoder.decode(new)], [key(p) for p in PoiDecoder.decode(po[20:])])
        from ntg1.names import NameDecoder
        s, ze = self.section("ED722_MO00_1.xac", "ZE-NAMEN")
        m = next(x for x in self.disc.members if x.name == "ED722_MO00_1.xac")
        vo = [x.offset for x in self.disc.inspect(m).sections if x.name == "VEKTORBLOCK"]
        by = {}
        for link in NameDecoder.associations(ze[20:], s.offset, vo)["links"]:
            b = link["blockOrdinal"]
            by.setdefault(b, {}).setdefault(link["nameID"], []).append(link["linkOffset"] - vo[b])
        self.assertEqual(xac_refs.rebuild_names(ze[20:], by), ze[20:])

    def test_the_original_has_no_dead_slots(self):
        """Every set border slot of the original names a node with links at its level
        (docs/LONG-ROUTES.md): the pass that empties dead slots finds nothing to do."""
        from ntg1 import osm_xac as ox
        from ntg1.subset import check, tile_table
        out = {}
        res = ox.clear_dead_slots(self.disc, out, ["ED722_LU00", "ED722_LU01", "ED722_LU02"])
        self.assertEqual((res["dead nodes"], res["cleared"], out), ({}, {}, {}))
        self.assertGreater(res["tiles"], 3)                 # and the tiles in Belgium, France, Germany
        table = tile_table(self.disc)
        counts = check(self.disc, [table.codes.index(c) for c in ("LU00", "LU01", "LU02")], table)
        self.assertGreater(counts["slots"], 1000)
        self.assertEqual(counts["dead slots"], 0)

    @unittest.skipUnless(SLOW and os.path.exists(OSM_LU), "set NTG1_SLOW_TESTS=1 (needs the Luxembourg extract)")
    def test_luxembourg_tile_with_levels_3_and_4(self):
        """LU01 has level-3 and level-4 units and neighbours in another region."""
        from ntg1.osm_pbf import read_osm
        from ntg1 import osm_xac as ox, xac_relayout as xr
        from ntg1.osm_tile import VEHICLE
        from ntg1.subset import check, tile_table
        osm = read_osm(OSM_LU, ways=lambda t: "highway" in t or "addr:housenumber" in t,
                       relations=lambda t: t.get("type") == "restriction",
                       node_tags=lambda t: "addr:housenumber" in t)
        from ntg1 import subset as ss
        before = tile_table(self.disc)
        report = {}
        new = ox.build(self.disc, "ED722_LU01", osm, ox.tile_sides(self.disc, "ED722_LU01"),
                       include=VEHICLE - {"service", "track", "pedestrian"}, simplify_m=5.0, report=report,
                       spare=ss.spare_blocks(before))
        self.assertEqual((report["border_level3"], report["border_level4"]), (14, 14))
        self.assertEqual(report["border_joined"]["road"], 39)           # every border node on a road
        for name in ("ED722_3_3.b", "ED722_3_3.v", "ED722_3_4.b", "ED722_3_4.v", "ED722_4.b", "ED722_1_3.b"):
            self.assertIn(name, new)                        # its region's containers; Belgium's
        # the tile takes a block or two more than the original's four: renumber what was built
        s = ss.Subset(set(before.region.values()), before, extra=report["extra_blocks"])
        rewrite, _ = s.member_plan(self.disc)
        empty = ss.empty_unit_names(new["ED722_4.b"])
        v = xr.overlay(self.disc, {n: s.rewrite(n, d, empty) if n in rewrite else d for n, d in new.items()})
        levels = ox.check_levels(v, "ED722_LU01")
        self.assertEqual([levels[k]["paths"] for k in (2, 3, 4)], [report["level_links"][k] for k in (2, 3, 4)])
        self.assertEqual([levels[k]["words not as the path's"] for k in (2, 3, 4)], [0, 0, 0])
        self.assertEqual(levels["links with another highest level"], 0)
        self.assertEqual(ox.check_borders(v, "ED722_LU01")["isolated"], 0)
        self.assertEqual(ox.check_names(v, "ED722_LU01")["stale"], 0)      # trailers name the links' blocks
        table = tile_table(v)
        number = report["tile_number"]
        self.assertEqual(table.rows[(number, 1)][0], 4 + len(report["blocks_added"]))
        res = check(v, [table.codes.index(n[6:10]) for n in new if n.endswith("_1.xac")], table)
        self.assertGreater(res["slots"], 4000)              # every border slot names its node

    @unittest.skipUnless(os.path.exists(OSM), "Monaco OSM extract not downloaded")
    def test_monaco_with_more_blocks(self):
        """A tile that needs more blocks than the original: the extra blocks get spare
        numbers, and the renumbering gives them their place (every later block moves)."""
        from unittest import mock
        from ntg1.geometry import GeometryDecoder
        from ntg1.osm_pbf import read_osm
        from ntg1 import osm_xac as ox, subset as ss, xac_relayout as xr, xac_tile
        osm = read_osm(OSM, ways=lambda t: "highway" in t or "addr:housenumber" in t,
                       relations=lambda t: t.get("type") == "restriction",
                       node_tags=lambda t: "addr:housenumber" in t)
        table = ss.tile_table(self.disc)
        report = {}
        with mock.patch.object(xac_tile, "BLOCK_BYTES", 12000):           # small blocks: Monaco needs six
            new = ox.build(self.disc, "ED722_MO00", osm, ox.tile_sides(self.disc, "ED722_MO00"), report=report,
                           spare=ss.spare_blocks(table))
        number = report["tile_number"]
        added = len(report["blocks_added"])
        self.assertGreaterEqual(added, 2)
        self.assertEqual(report["blocks_added"], list(range(64729, 64729 + added)))
        self.assertEqual(len(report["blocks"]), 3 + added)
        self.assertEqual(report["extra_blocks"], {(number, 1): report["blocks_added"]})
        s = ss.Subset(set(table.region.values()), table, extra={(number, 1): report["blocks_added"]})
        rewrite, _ = s.member_plan(self.disc)
        final = {name: s.rewrite(name, data) if name in rewrite else data for name, data in new.items()}
        v = xr.overlay(self.disc, final)
        after = ss.tile_table(v)
        first = table.rows[(number, 1)][1]
        self.assertEqual([after.rows[(number, lv)] for lv in (1, 2)], [(3 + added, first), (1, first + 3 + added)])
        self.assertEqual(after.rows[(number + 1, 1)], (table.rows[(number + 1, 1)][0], table.rows[(number + 1, 1)][1] + added))
        self.assertEqual(after.total, table.total + added)
        self.assertEqual(after.rows[(number - 1, 1)], table.rows[(number - 1, 1)])     # earlier tiles stay
        # block numbers match the rows and every border slot names its node (the tile and
        # its neighbour; the rest of the disc is not rewritten in this test)
        tiles = [after.codes.index(n[6:10]) for n in final if n.endswith("_1.xac")]
        res = ss.check(v, tiles, after)
        self.assertGreater(res["slots"], 1000)
        members = {m.name: m for m in v.members}
        g = GeometryDecoder.decode(v, members["ED722_MO00_1.xac"])
        self.assertEqual((g.notes, len(g.edges)), ([], report["links"]))
        self.assertEqual(sum(1 for p in g.pois if p.get("linkRecordOffset")), len(g.pois))
        levels = ox.check_levels(v, "ED722_MO00")
        self.assertEqual(levels[2]["paths"], report["level2_links"])
        names = ox.check_names(v, "ED722_MO00")
        self.assertEqual(names["stale"], 0)                 # trailers name the links' blocks
        self.assertGreater(names["with_links"], 200)
        r = xr.resolved(v, "ED722_MO00", ["ED722_0.poi"])
        for key in ("border ED722_FR9E_1.xac", "border ED722_FR9E_2.xac"):
            self.assertTrue(all(nxy == xy for xy, _, nxy in r[key]), key)
        self.assertTrue(all(x[1] is not None for x in r["global ED722_0.poi"]))
        self.assertTrue(all(l is not None for _, _, links in r["house"] for l in links))

    @unittest.skipUnless(os.path.exists(OSM), "Monaco OSM extract not downloaded")
    def test_monaco_from_osm(self):
        from ntg1.geometry import GeometryDecoder
        from ntg1.osm_pbf import read_osm
        from ntg1 import higher_levels as hl, osm_xac as ox, xac_relayout as xr
        osm = read_osm(OSM, ways=lambda t: "highway" in t or "addr:housenumber" in t,
                       relations=lambda t: t.get("type") == "restriction",
                       node_tags=lambda t: "addr:housenumber" in t)
        report = {}
        new = ox.build(self.disc, "ED722_MO00", osm, ox.tile_sides(self.disc, "ED722_MO00"), report=report)
        self.assertEqual(len(report["blocks"]), 3)
        self.assertEqual(report["border_level1"], 53)
        v = xr.overlay(self.disc, new)
        members = {m.name: m for m in v.members}
        g = GeometryDecoder.decode(v, members["ED722_MO00_1.xac"])
        self.assertEqual((g.notes, len(g.edges)), ([], report["links"]))
        self.assertEqual(sum(1 for p in g.pois if p.get("linkRecordOffset")), len(g.pois))
        m2 = members["ED722_MO00_2.xac"]
        g2 = GeometryDecoder.decode(v, m2)
        self.assertEqual(g2.notes, [])
        from ntg1 import local_records as lr
        wide, short = lr.disc_records(g2)                  # routing records at level 2
        self.assertGreater(len(short), 10)     # chains (wide) need 5 links through plain nodes: rare
        sec = next(s for s in v.inspect(m2).sections if s.name == "LAYER 1 VERWEISE")
        vo = [s.offset for s in v.inspect(members["ED722_MO00_1.xac"]).sections if s.name == "VEKTORBLOCK"]
        index = hl.DetailedIndex(g, vo)
        paths = hl.read_references(v.read(m2.offset + sec.offset, sec.size))
        self.assertEqual(len(paths), report["level2_links"])
        for p in paths:
            index.expand_path(p)
        # block bands: the level-2 network and its side roads first; lists stay in their bands
        levels = ox.check_levels(v, "ED722_MO00")
        self.assertEqual(levels[2]["paths"], report["level2_links"])
        self.assertEqual((levels[2]["words not as the path's"], levels["links with another highest level"]), (0, 0))
        cuts, subs = levels["cutoffs"]
        ends = report["band_ends"]
        self.assertEqual((subs[0], cuts[0], cuts[1], subs[1], cuts[2], cuts[3]), tuple(ends[:6]))
        self.assertEqual(ends[:2], [0, 0])                 # Monaco has no level 3 or 4
        self.assertGreater(ends[2], 0)
        self.assertEqual(ends[-1], 3)
        r = xr.resolved(v, "ED722_MO00", ["ED722_0.poi"])
        for key in ("border ED722_FR9E_1.xac", "border ED722_FR9E_2.xac"):
            self.assertTrue(all(nxy == xy for xy, _, nxy in r[key]), key)
        self.assertTrue(all(x[1] is not None for x in r["global ED722_0.poi"]))
        # house numbers: aliases kept, every reference on a road of its own street, OSM
        # numbers added
        from ntg1 import name_order
        m1 = members["ED722_MO00_1.xac"]
        ze = next(s for s in v.inspect(m1).sections if s.name == "ZE-NAMEN")
        recs = name_order.read_names(v.read(m1.offset + ze.offset, ze.size)[20:])
        self.assertEqual(len(recs), 286 + report["new_names"])
        # the tile header mirrors the sections' counters, and the disc-wide maxima cover them
        from struct import unpack_from
        head = v.read(m1.offset, 196)
        hs = next(s for s in v.inspect(m1).sections if s.name == "HAUSNUMMERN")
        self.assertEqual(unpack_from(">I", head, 144)[0], len(recs))
        self.assertEqual(unpack_from(">I", head, 148)[0], unpack_from(">I", v.read(m1.offset + hs.offset, 40), 36)[0])
        xah = members["ED722.xah"]
        top = next(s for s in v.inspect(xah).sections if s.name == "XACDB HEADER")
        self.assertEqual(unpack_from(">I", v.read(xah.offset + top.offset, 160), 132)[0], 13411)   # most names of a tile
        self.assertEqual(name_order.order(recs), list(range(len(recs))))      # search order
        aliases = dict(r["house_aliases"])
        self.assertEqual(len(aliases), 2)
        for k, rec in aliases.items():
            self.assertEqual(recs[k - 1 - rec[1]].text, recs[k].text)
        self.assertEqual(report["neighbour_name_refs"], 1)                     # FR9E's MMI
        from ntg1.housenumbers import HouseNumberDecoder
        hn = HouseNumberDecoder.decode_item(v, m1, v.inspect(m1))
        names = {e.recordOffset: e.nameIDs for e in g.edges}
        refs = [(nid, ref["recordOffset"]) for nid, rows in hn["streets"].items() if nid not in aliases
                for row in rows for ref in row["links"]]
        self.assertGreater(len(refs), 1000)
        self.assertEqual([x for x in refs if x[0] not in names.get(x[1], ())], [])
        self.assertGreater(report["house_numbers_added"], 50)
        # turn restrictions: every one stored names the via node and the from and to ways of
        # an OSM relation
        from ntg1 import turn_restrictions as tr
        from ntg1.osm_tile import native
        ways_at = collections.defaultdict(set)
        for wid, (tags, refs) in osm.ways.items():
            for n in refs:
                if n in osm.nodes:
                    ways_at[native(*osm.nodes[n])].add(wid)
        rel_at = collections.defaultdict(list)
        for tags, mem in osm.relations.values():
            via = [m for t, m, role in mem if role == "via" and t == "node"]
            if via and via[0] in osm.nodes:
                rel_at[native(*osm.nodes[via[0]])].append(
                    (tags.get("restriction", ""), {m for t, m, role in mem if role == "from"},
                     {m for t, m, role in mem if role == "to"}))
        xy = lambda i: (g.points[i].x, g.points[i].y)
        edge = {e.recordOffset: e for e in g.edges}
        def ways(e):                    # a link that ends at the tile edge has one OSM node only
            ends = [ways_at[p] for p in (xy(edge[e].from_), xy(edge[e].to)) if p in ways_at]
            return set.intersection(*ends) if ends else set()
        stored = tr.from_decoded(g)
        self.assertEqual(len(stored), report["turn_restrictions"])
        for node, f, t in stored:
            self.assertTrue(any(fr & ways(f) and (bool(to & ways(t)) == kind.startswith("no_"))
                                for kind, fr, to in rel_at[xy(node)]), (node, f, t))


if __name__ == "__main__":
    unittest.main()
