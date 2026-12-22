"""The ferry lines a rebuilt tile keeps from the disc (ntg1/ferries.py; docs/COUNTRIES.md,
"Ferries"): which lines still run, the road each ends at, how the lines go through the
tile's graph, its class networks, levels 2-4 and the map. No disc needed but for the last
class."""
from __future__ import annotations

import json
import os
import struct
import tempfile
import unittest
from types import SimpleNamespace

from ntg1 import ferries as F
from ntg1 import gdb_country as gc
from ntg1 import higher_levels as hl
from ntg1 import osm_country as oc
from ntg1 import osm_cut, osm_tile, osm_xac, xac_tile
from ntg1.geometry import BoundarySlot
from ntg1.local_records import GLink, Graph
from ntg1.model import distance_m, lonlat, native
from ntg1.osm_pbf import OsmData

SHIP = (0, 0x400)                       # the pair words of a ferry
LINE = 0x600810C0                       # Klaipeda - Karlshamn's word on V19: class 0, two-way, 11-30 km/h
EMPTY = BoundarySlot(0, 0)
SEA = (17.0, 55.0)                      # where the made-up tiles are


def at(x: float, y: float) -> tuple:
    """Native units, ``x`` and ``y`` in metres from ``SEA``."""
    lon, lat = SEA
    return native(lon + x / 63850.0, lat + y / 111320.0)       # (cos 55 deg x 111320 m)


def extract(nodes: dict, ways: dict) -> OsmData:
    """``nodes``: {id: (x, y) in metres}; ``ways``: {id: (tags, refs)}."""
    osm = OsmData()
    osm.nodes = {n: lonlat(*at(*p)) for n, p in nodes.items()}
    osm.ways = dict(ways)
    return osm


class Tile:
    """A stand-in for ``ferries._Tile``: ``nodes`` {number: (x, y) in metres}, ``ships`` and
    ``roads`` [(a, b)] in the direction they are stored in, ``border`` {node: slot}."""

    def __init__(self, nodes: dict, ships: list, roads: list = (), border: dict = {}, block: int = 1):
        self.places = {n: at(*p) for n, p in nodes.items()}
        self.map = SimpleNamespace(points={n: SimpleNamespace(recordOffset=1000 + n) for n in nodes})
        self.links = [SimpleNamespace(from_=a, to=b, recordOffset=10 * i, ship=i < len(ships))
                      for i, (a, b) in enumerate(list(ships) + list(roads))]
        self.border = dict(border)
        self.by_slot = {(block, 100 + n): n for n in nodes}

    def xy(self, n):
        return self.places[n]

    def attribute(self, e):
        return SimpleNamespace(listWords=[0])

    def ferries(self, n):
        return [(e, e.to if e.from_ == n else e.from_) for e in self.links if e.ship and n in (e.from_, e.to)]

    def harbour(self, n):
        return any(not e.ship and n in (e.from_, e.to) for e in self.links)


class RunningTests(unittest.TestCase):
    def test_a_ferry_for_cars(self):
        for tags in ({"route": "ferry"}, {"route": "ferry", "motor_vehicle": "yes"}, {"route": "ferry", "motor_vehicle": "customers"},
                     {"route": "ferry", "motor_vehicle": "no", "motorcar": "yes"}):
            self.assertTrue(F.car_ferry(tags), tags)
        for tags in ({"route": "bus"}, {"highway": "primary"}, {"route": "ferry", "motor_vehicle": "no"}, {"route": "ferry", "access": "private"},
                     {"route": "ferry", "highway": "secondary"}):      # the last: made a road by whoever prepared the extract
            self.assertFalse(F.car_ferry(tags), tags)

    def test_the_line_between_the_same_two_harbours(self):
        osm = extract({1: (0, 0), 2: (90e3, 0), 3: (180e3, 20e3), 4: (200, 300), 5: (0, 260e3), 6: (400, 0)},
                      {10: ({"route": "ferry"}, [1, 2]), 11: ({"route": "ferry", "motor_vehicle": "yes"}, [2, 3]),
                       12: ({"route": "ferry", "motor_vehicle": "no"}, [4, 5]), 13: ({"highway": "service"}, [1, 6])})
        lines = F.osm_lines(osm)                    # two ways, one line; the one for passengers is none
        self.assertEqual([[(n, loose) for _, n, loose in ends] for ends in lines], [[(1, False), (2, False), (3, True)]])
        here, there = at(3000, -2000), at(181e3, 22e3)              # both harbours have moved within their towns
        self.assertEqual([n for _, n in F._runs(here, [there], lines)], [1])
        self.assertEqual(F._runs(here, [at(180e3, 45e3)], lines), [])       # another harbour abroad
        self.assertEqual(F._runs(here, [], lines), [])                      # nobody knows where it went

    def test_the_two_sides_of_a_strait_are_two_harbours(self):
        lines = F.osm_lines(extract({1: (0, 0), 2: (0, 300e3)}, {10: ({"route": "ferry"}, [1, 2])}))
        self.assertEqual(F._runs(at(0, 0), [at(4000, 0)], lines), [])       # each is within 10 km of the other

    def test_a_line_the_extract_cuts_off_at_sea(self):
        part = {1: (0, 0), 2: (100e3, 1000)}
        lines = F.osm_lines(extract(part, {10: ({"route": "ferry"}, [1, 2])}))
        self.assertTrue(F._runs(at(0, 0), [at(280e3, 0)], lines))           # on the straight way there
        self.assertFalse(F._runs(at(0, 0), [at(100e3, 260e3)], lines))      # ... and not
        self.assertFalse(F._runs(at(0, 0), [at(900e3, 0)], lines))          # hardly begun
        ashore = F.osm_lines(extract({**part, 3: (100e3, 0)}, {10: ({"route": "ferry"}, [1, 2]), 11: ({"highway": "service"}, [2, 3])}))
        self.assertFalse(F._runs(at(0, 0), [at(280e3, 0)], ashore))         # it ends at an island's road


class FollowTests(unittest.TestCase):
    def test_the_harbour_behind_two_tiles(self):
        slot = lambda block, n: BoundarySlot(block, 100 + n)
        tiles = {"a": Tile({0: (0, 0), 1: (50e3, 0)}, [(0, 1)], border={0: slot(9, 0), 1: slot(2, 0)}),
                 "b": Tile({0: (50e3, 0), 1: (90e3, 0), 2: (91e3, 0)}, [(1, 0)], [(1, 2)], {0: slot(1, 1)}, block=2)}
        self.assertEqual(F._beyond(slot(1, 0), {1: "a", 2: "b"}, tiles.get), [at(90e3, 0)])
        self.assertEqual(F._beyond(EMPTY, {1: "a", 2: "b"}, tiles.get), [])
        self.assertEqual(F._beyond(slot(1, 0), {1: "a"}, tiles.get), [])    # it leads off the disc

    def test_from_the_border_to_the_harbour(self):
        tile = Tile({0: (0, 0), 1: (10e3, 0), 2: (20e3, 0), 3: (21e3, 0), 4: (30e3, 0)}, [(0, 1), (2, 1), (2, 4)], [(2, 3)],
                    {0: BoundarySlot(5, 100)})
        ways, lands = F._from_border(tile, 0)
        self.assertTrue(lands)
        self.assertEqual({end: [(a, b) for _, a, b in way] for end, way in ways.items()}, {2: [(0, 1), (1, 2)]})     # not through it

    def test_a_line_that_only_passes(self):
        tile = Tile({0: (0, 0), 1: (10e3, 0), 2: (20e3, 0)}, [(0, 1), (1, 2)], (), {0: BoundarySlot(5, 100), 2: BoundarySlot(6, 100)})
        ways, lands = F._from_border(tile, 0)
        self.assertFalse(lands)
        self.assertEqual(list(ways), [2])


class HarbourTests(unittest.TestCase):
    """A harbour: the ship lands at 1, its yard (2, 3) leads by a gate to the street 4-5-6;
    a track behind the fence (7, 8) is nearer; 20-21 is an island's road."""
    NODES = {1: (0, 0), 2: (100, 0), 3: (400, 0), 4: (500, 0), 5: (500, 500), 6: (500, 1000), 7: (150, 60), 8: (150, 900),
             9: (520, 1100), 20: (-9000, 0), 21: (-9000, 500), 22: (-8900, 0)}
    WAYS = {10: ({"highway": "service", "service": "driveway"}, [1, 2, 3]), 11: ({"highway": "service", "access": "private"}, [3, 4]),
            12: ({"highway": "primary"}, [4, 5, 6]), 13: ({"highway": "track", "tracktype": "grade1"}, [7, 8]),
            14: ({"highway": "residential", "oneway": "yes"}, [6, 9]), 15: ({"highway": "residential"}, [20, 21, 22])}

    def setUp(self):
        self.osm = extract(self.NODES, self.WAYS)
        self.roads = F.open_roads(self.osm, oc.roads)

    def test_the_roads_cars_drive_to_and_from(self):
        self.assertEqual(self.roads, {4: 3, 5: 3, 6: 3, 7: 2, 8: 2, 9: 1, 20: 3, 21: 3, 22: 3})       # 9 is a one-way street's end

    def test_the_gate_and_not_the_track_behind_the_fence(self):
        self.assertEqual(F._gate(self.osm, at(0, 0), 1, self.roads, lambda p: True), 4)
        self.assertEqual(F._gate(self.osm, at(0, 0), 1, self.roads, lambda p: p != at(500, 0)), 5)      # 4 is the next tile's

    def test_an_island_has_its_own_roads(self):
        self.assertEqual(F._gate(self.osm, at(-9200, 0), 99, self.roads, lambda p: True), 20)           # no way from the landing: the nearest
        self.assertIsNone(F._gate(self.osm, at(-20e3, 0), 99, self.roads, lambda p: True))


class KeepTests(unittest.TestCase):
    TILE = Tile({0: (0, 0), 1: (60e3, 0), 2: (100e3, 0), 3: (100e3, -9e3)}, [(1, 0), (1, 2), (2, 3)], [(3, 3)], {0: BoundarySlot(5, 100)})

    def kept(self, road=None):
        out = OsmData()
        way = F._from_border(self.TILE, 0)[0][3]
        F._keep(self.TILE, way, ["A-B"], out, *((77, at(*road)) if road else ()))
        return out

    def test_the_old_links_are_ways_of_their_own(self):
        out = self.kept()
        self.assertEqual([t for t, _ in out.ways.values()], [{"highway": F.OLD_FERRY, "old": old, "line": "A-B"} for old in (0, 0, 10, 20, 20)])
        # the first link runs towards the border node, and has a node a kilometre from it (as the last has,
        # which without a road to end at leads to another border node)
        near, far, _, _, last = [refs for _, refs in out.ways.values()]
        self.assertEqual((near[1], far[1], far[0]), (("ferry", 1000, 0, 0), near[0], ("ferry", 1001, 0, 0)))
        self.assertAlmostEqual(distance_m(native(*out.nodes[near[0]]), at(0, 0)), 1000.0, delta=3)
        self.assertEqual(native(*out.nodes[last[1]]), at(100e3, -9e3))

    def test_the_line_is_left_where_it_is_nearest_to_the_road(self):
        out = self.kept((101e3, -4e3))                  # the harbour is before the old one
        *_, (tags, refs), (_, last) = out.ways.values()
        self.assertEqual((tags["old"], refs[0], last[0], last[1]), (20, ("ferry", 1002, 0, 0), refs[1], 77))
        self.assertLess(distance_m(native(*out.nodes[last[0]]), at(100e3, -4e3)), 3)
        self.assertNotIn(77, out.nodes)                 # the extract has it
        self.assertNotIn(("ferry", 1003, 0, 0), out.nodes)
        end = self.kept((100e3, -9.5e3))                # beyond it: the old harbour's node serves
        self.assertEqual(list(end.ways.values())[-1][1], [("ferry", 1003, 0, 0), 77])

    def test_names_of_the_road_number_table(self):
        tokens = b"ZF-TOKEN".ljust(16) + (0).to_bytes(4, "big") + bytes(2) + (2).to_bytes(2, "big") + bytes(4) + b"KIEL\2".ljust(10, b"\0") + b"A".ljust(10, b"\0")
        words = [(224 << 8), (224 << 8) | 2, 224 << 8]
        stream = bytes([7, 1]) + b"-" + bytes([6]) + bytes([3, 1]) + b"9" + bytes([2]) + bytes([1]) + b"B" + bytes([2])
        head = bytes(36) + b"".join(v.to_bytes(4, "big") for v in (3, 60, 6, 3, 66, len(stream)))
        section = head + b"".join(w.to_bytes(2, "big") for w in words) + stream
        self.assertEqual(F.line_names(section, tokens), ["A-KIEL", "A-9", "B"])


def built(nodes: dict, links: list, border: dict = {}) -> osm_xac.NewTile:
    """A tile's input: ``links`` [(a, b, word, pair, tags)], places in metres."""
    tile = xac_tile.TileInput({n: at(*p) for n, p in nodes.items()},
                              {i: xac_tile.TileLink(i, a, b, w, pair) for i, (a, b, w, pair, _) in enumerate(links)}, dict(border))
    info = {i: dict(tags=l[4], old=None, names=[]) for i, l in enumerate(links)}
    return osm_xac.NewTile(tile, info, {n: n for n in border})


class Everywhere:
    """Sides of a tile without neighbours."""
    lat0 = SEA[1]
    inside = staticmethod(lambda p: True)
    open = staticmethod(lambda: False)
    close = staticmethod(lambda: None)


class TileTests(unittest.TestCase):
    """A coast: the street 1-2-3, and the tile's old ferry to the border node B 80 km out."""
    NODES = {1: (0, 0), 2: (0, 1000), 3: (1000, 1000)}
    STREETS = {10: ({"highway": "residential"}, [1, 2, 3])}

    def graph(self, sides, border):
        tile = Tile({0: (-80e3, 0), 1: (-1000, 0), 2: (0, 10)}, [(0, 1), (1, 2)], [(2, 2)], {0: BoundarySlot(5, 100)})
        lines = OsmData()
        F._keep(tile, F._from_border(tile, 0)[0][2], ["A-B"], lines, 1, at(0, 0))
        return osm_tile.tile_graph_from_osm(extract(self.NODES, self.STREETS), sides, border, include=oc.roads,
                                            inward={"B": at(-70e3, 0)}, ferries=lines), lines

    def test_the_line_reaches_the_border_node(self):
        g, lines = self.graph(Everywhere, {"B": at(-80e3, 0)})
        self.assertEqual((g.unmatched_border, g.by_ship, g.ways_added), ([], {"B"}, 0))
        ships = [l for l in g.links if l[3]["highway"] == F.OLD_FERRY]
        self.assertEqual(len(ships), len(lines.ways))
        self.assertEqual(len(g.links), len(ships) + 2)
        near = {}
        for _, a, b, _, _ in g.links:
            near.setdefault(a, set()).add(b)
            near.setdefault(b, set()).add(a)
        seen, todo = {("border", "B")}, [("border", "B")]
        while todo:
            for n in near[todo.pop()] - seen:
                seen.add(n)
                todo.append(n)
        self.assertIn(3, seen)
        # two tiles built together do not look for a road for that border node
        self.assertEqual(osm_xac._border_view(g)[0], {})
        self.assertEqual(osm_xac._Cuts(g).places, {})

    def test_both_halves_of_a_split_tile_cut_the_line_at_one_place(self):
        x = at(-30e3, 0)[0]
        west, east = (self.graph(osm_tile.HalfSides(Everywhere, 0, x, low), border)[0]
                      for low, border in ((True, {"B": at(-80e3, 0)}), (False, {})))
        exact, loose = osm_xac._pair_ends({"w": west, "e": east}, ["w", "e"])
        self.assertEqual((len(exact), loose), (1, []))
        (_, a), (_, b) = exact[0]
        self.assertEqual(west.nodes[a], east.nodes[b])
        self.assertLessEqual(abs(west.nodes[a][0] - x), 1)

    def test_a_ship_is_not_the_main_network(self):
        road = {"highway": "primary"}
        nt = built({1: (0, 0), 2: (0, 40e3), 3: (100, 0), 4: (-200e3, 0), 5: (3000, 0), 6: (4000, 0)},
                   [(1, 2, 0x10A0, (), road), (3, 4, LINE, SHIP, {"highway": F.OLD_FERRY}), (1, 3, 0x10C6, (), {"highway": "service"}),
                    (5, 6, 0x10C6, (), {"highway": "service"})], {4: []})
        pieces, _ = osm_xac.class_view(nt)
        self.assertEqual({i: round(p[2], -3) for i, p in pieces.items()}, {0: 40e3, 1: 2000.0, 2: 0.0})     # the harbour's yard, no other
        # ... and the yard rises to the class of the ship it leads to, as on the disc
        self.assertEqual(osm_xac.group_classes({"T": osm_xac.class_view(nt)}), {"T": {2: 0}})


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

    def test_a_link_of_a_level_is_no_high_speed_road(self):
        # as on the disc: bit 19 stays at level 1, and with it bit 8 of the chain records
        tile = xac_tile.TileInput({i: (1230000 + 900 * i, 6190000 + 400 * (i % 2)) for i in range(9)}, {
            i: xac_tile.TileLink(i, i, i + 1, 0x000910A2 if i % 2 else 0x000910C3, (), ()) for i in range(8)}, {})
        graph = xac_tile.routing_graph(tile)
        graph.border = {0, 8}
        tables = SimpleNamespace(primaryValues=[50] * 512, auxiliaryValues=[77] * 8)
        old = SimpleNamespace(points=[], records=[]), struct.pack(">2H6i4H", 3, 30000, *[0] * 8, 1, 1) + bytes(20)
        runs = [[(i, 0)] for i in range(8)]                    # every link a link of the level: a chain long enough for a record
        payloads, _, _, _ = osm_xac.level2_tile(tile, runs, graph, tables, old, [0x80008000] + [0x18] * 2047)
        back = osm_xac._read_back_at(payloads, [0x80008000] + [0x18] * 2047, [0])
        self.assertEqual({e.attributeDecoding["expandedDictionaryWord"] for e in back.edges}, {0x000048A2, 0x000048C3})
        for i in range(8):
            tile.links[i].word = 0x000910A2                     # one class: the chain gets its two records
        payloads, _, _, _ = osm_xac.level2_tile(tile, runs, graph, tables, old, [0x80008000] + [0x18] * 2047)
        back = osm_xac._read_back_at(payloads, [0x80008000] + [0x18] * 2047, [0])
        tails = [e.attributeDecoding["localTail"] for e in back.edges]      # length, cost, then a record: control, summary, ...
        self.assertEqual([hex(t[3] & 0x7FFF) for t in tails if len(t) > 2], ["0x8a7", "0x8a7"])


class MapTests(unittest.TestCase):
    def lines(self, layer, cls):
        roads = [((0, 0), (90000, 0), LINE & ~7 | cls, SHIP, {"highway": F.OLD_FERRY, "name": "KLAIPEDA-KIEL"}),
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


class ExtractTests(unittest.TestCase):
    def test_the_parts_hold_the_ferries(self):
        ferry = {"route": "ferry", "motor_vehicle": "yes"}
        self.assertTrue(oc._road_or_address(ferry))
        self.assertFalse(oc._address_only(ferry))                   # all its nodes, not their middle
        self.assertFalse(oc._road_or_address({"route": "ferry", "motor_vehicle": "no"}))
        self.assertFalse(oc.roads(ferry))                           # and it is no road
        self.assertTrue(oc._address_only({"addr:housenumber": "1"}))

    def test_parts_of_an_older_cut_are_cut_again(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(oc._old_cut(d))                        # cut the old way, or by hand
            for version, old in ((osm_cut.VERSION - 1, True), (osm_cut.VERSION, False)):
                with open(os.path.join(d, oc.CUT_FILE), "w") as f:
                    json.dump({"version": version}, f)
                self.assertEqual(oc._old_cut(d), old)


class DiscTests(unittest.TestCase):
    """The three lines of Klaipeda's tile on V19."""

    def test_klaipeda(self):
        from tests import support
        disc = support.disc()
        ends = {"KLAIPEDA-KARLSHAMN": (14.817, 56.160), "KLAIPEDA-KIEL": (10.177, 54.334), "KLAIPEDA-SASSNITZ": (13.588, 54.484)}
        old, texts, owners, read = F._Tile(disc, "ED722_LT0J"), F._names(disc, "ED722_LT0J"), F._owners(disc), {}
        found = {}
        for start in old.border:
            if old.ferries(start):
                ways, lands = F._from_border(old, start)
                (harbour, way), = ways.items()
                self.assertEqual((lands, [round(v, 3) for v in lonlat(*old.xy(harbour))]), (True, [21.145, 55.658]))
                abroad, = F._beyond(old.border[start], owners, lambda name: read.setdefault(name, None) or read.update(
                    {name: F._Tile(disc, name)}) or read[name])
                found[texts[old.attribute(way[0][0]).listWords[0]]] = tuple(round(v, 3) for v in lonlat(*abroad))
        self.assertEqual(found, ends)

        # with an extract that has two of them, one landing further north, and a street there
        osm = OsmData()
        osm.nodes = {1: (21.139, 55.684), 2: ends["KLAIPEDA-KIEL"], 3: (14.82, 56.16), 4: (21.144, 55.684), 5: (21.150, 55.684)}
        osm.ways = {10: ({"route": "ferry"}, [2, 1]), 11: ({"route": "ferry"}, [1, 3]), 12: ({"highway": "service", "service": "driveway"}, [1, 4]),
                    13: ({"highway": "secondary"}, [4, 5])}
        kept, told = F.lines(disc, "ED722_LT0J", lambda: osm, oc.roads)
        self.assertEqual(told, [("KLAIPEDA-KARLSHAMN", True), ("KLAIPEDA-KIEL", True), ("KLAIPEDA-SASSNITZ", False)])
        self.assertEqual(sum(4 in refs for _, refs in kept.ways.values()), 2)
        self.assertEqual({tags["line"] for tags, _ in kept.ways.values()}, {"KLAIPEDA-KARLSHAMN", "KLAIPEDA-KIEL"})
        self.assertEqual(F.lines(disc, "ED722_LT0G", self.fail, oc.roads), (None, []))         # a tile without: nothing is read


if __name__ == "__main__":
    unittest.main()
