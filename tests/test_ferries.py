"""Ferries at levels 2-4 and on the map. No disc needed."""
from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace

from ntg1 import gdb_country as gc
from ntg1 import higher_levels as hl
from ntg1 import osm_xac, xac_tile
from ntg1.local_records import GLink, Graph

SHIP = (0, 0x400)                       # the pair words of a ferry
LINE = 0x600810C0                       # Klaipeda - Karlshamn's word on V19: class 0, two-way, 11-30 km/h
OLD_FERRY = "old ferry"


class LevelTests(unittest.TestCase):
    def test_a_ferry_and_a_road_are_two_links_of_a_level(self):
        links = {i: GLink(i, i, i + 1, 0x2, SHIP if i in (2, 3) else ()) for i in range(6)}
        g = Graph(links, {i: (1000.0 * i, 0.0) for i in range(7)}, border={0, 6})
        self.assertEqual([[i for i, _ in run] for run in hl.merged_links(g, set(links))], [[0, 1], [2, 3], [4, 5]])

    def test_the_link_of_a_level_says_it_is_a_ferry(self):
        # a road, two pieces of a ferry with the "high-speed road" bit, a road: written and read back
        tile = xac_tile.TileInput({i: (1230000 + 900 * i, 6190000) for i in range(5)}, {
            i: xac_tile.TileLink(i, i, i + 1, 0x600810C2 if i in (1, 2) else 0x000010A2, SHIP if i in (1, 2) else (), (7,) if i in (1, 2) else ())
            for i in range(4)}, {})
        graph = xac_tile.routing_graph(tile)
        graph.border = {0, 4}
        tables = SimpleNamespace(primaryValues=[50] * 512, auxiliaryValues=[77] * 8)
        dictionary = [0x80008000] + [0x18] * 2047              # one entry, both halves given with the link
        old = SimpleNamespace(points=[], records=[]), struct.pack(">2H6i4H", 3, 30000, *[0] * 8, 1, 1) + bytes(20)
        payloads, _, _, _ = osm_xac.level2_tile(tile, hl.merged_links(graph, set(tile.links)), graph, tables, old, dictionary)
        back = osm_xac._read_back_at(payloads, dictionary, [0])
        self.assertEqual(sorted((e.attributeDecoding["expandedDictionaryWord"], tuple(w & 0x7FFF for w in e.attributeDecoding["pairWords"]))
                                for e in back.edges), [(0x000048A2, ()), (0x000048A2, ()), (0x400048C2, SHIP)])


class MapTests(unittest.TestCase):
    def lines(self, layer, cls):
        roads = [((0, 0), (90000, 0), LINE & ~7 | cls, SHIP, {"highway": OLD_FERRY, "name": "KLAIPEDA-KIEL"}),
                 ((90000, 0), (90000, 9000), 0x10A2, (), {"highway": "primary"})]
        return [(hex(a & ~0xE0000), text) for a, text, _, _ in gc.layer_lines(gc.packed_segments(roads, {}), layer, 3)]

    def test_as_the_original_draws_them(self):
        # V19: 0x402001 for class 0, 0x402002 for class 2; from layer 2 without a name, at layer 4 0x402000
        self.assertIn(("0x402001", "KLAIPEDA-KIEL"), self.lines(0, 0))
        self.assertIn(("0x402002", "KLAIPEDA-KIEL"), self.lines(1, 2))
        self.assertIn(("0x402001", None), self.lines(2, 0))
        self.assertIn(("0x402000", None), self.lines(4, 0))
        self.assertNotIn(("0x402002", None), self.lines(3, 2))
        self.assertEqual(gc.layer_lines(gc.segments([((0, 0), (9000, 0), LINE, SHIP, None)], {}), 0, 3)[0][0] & 0x402000, 0x402000)

    def test_an_old_line_ends_at_the_edge(self):
        x, y, flags = gc._to_edge((40000, 500, 3), (0, 0, 0), lambda p: p[0] >= 1234)
        self.assertEqual((x, flags), (1234, 3))
        self.assertEqual(gc._to_edge((5, 5, 0), (4, 5, 0), lambda p: True), (5, 5, 0))


if __name__ == "__main__":
    unittest.main()
