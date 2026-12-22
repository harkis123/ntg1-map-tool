"""The names of settlements that the map lacks (ntg1/gdb_places.py; docs/GDB-LIT.md, "Settlements")."""
from __future__ import annotations

import random
import unittest
from collections import Counter, defaultdict
from types import SimpleNamespace
from unittest import mock

from ntg1 import gdb_country as gc
from ntg1 import gdb_places as gp
from ntg1.gdb import FORM_POINT, FORM_POLYLINE, NO_NAME, TILE_STRING_BASE, Element
from ntg1.gdb_writer import build_gdb, encode_tile
from ntg1.model import distance_m, native
from tests.test_gdb_divide import CELL, Limits, open_file, stand_in_file

NOWHERE = SimpleNamespace(inside=lambda p: False)
EXTENT = CELL << 2                      # of a quarter of the stand-in file


def tile_of(points: list, roads: int = 0) -> bytes:
    """A tile with ``roads`` lines and the points [(code, name, x, y)]."""
    els = [Element(0, FORM_POLYLINE, 0xFFFF, 0, NO_NAME, 0x400004, [(0, k % EXTENT, 0), (90, (3 * k) % EXTENT, 0)], 0)
           for k in range(roads)]
    names = [name.encode("latin-1") for _, name, _, _ in points]
    els += [Element(0, FORM_POINT, 0xFFFF, 0, TILE_STRING_BASE + i, code, [(x, y, 0)], 0)
            for i, (code, _, x, y) in enumerate(points)]
    return encode_tile(els, names, [0x400004] if roads > 1 else [], 12)


def gdb_of(quarters: list):
    """A map of one layer with the four tiles; south-west, south-east, north-west, north-east."""
    return open_file(stand_in_file([(x, y, 2, 2, 12, data) for data, (x, y) in
                                    zip(quarters, ((0, 0), (4, 0), (0, 4), (4, 4)))]))


def points_of(gdb, key=None) -> list:
    """[(code, name, native point)] of the map's points in the tiles' order."""
    L = gdb.layer(0)
    entries, dictionary = gdb.cluster(L, 0)
    out = []
    for e in entries:
        if key is None or e.key == key:
            tile = gdb.tile(L, e, dictionary)
            kinds = [el.form == FORM_POINT for el in tile.elements]
            assert kinds == sorted(kinds), "a point before a line"
            out += [(el.attribute, tile.name(el), tile.native(*el.points[0][:2])) for el in tile.elements if el.form == FORM_POINT]
    return out


class RuleTests(unittest.TestCase):
    def test_the_code_tells_the_size(self):
        self.assertEqual([hex(gp.size_code(n)) for n in (0, 4999, 5000, 9999, 10000, 20000, 99999, 100000, 500000, 2000000)],
                         ["0x49", "0x49", "0x48", "0x48", "0x47", "0x46", "0x46", "0x45", "0x44", "0x43"])
        self.assertEqual([gp.is_settlement(c) for c in (0x42, 0x43, 0x49, 0x4A, 0x4B, 0x443, 0x449, 0x44B)],
                         [False, True, True, True, False, True, True, False])

    def test_points_near_one_are_found_at_every_latitude(self):
        rng = random.Random(3)
        for lat in (36.0, 55.0, 71.9):
            cx, cy = native(24.0, lat)
            points = [(cx + rng.randrange(-20000, 20000), cy + rng.randrange(-9000, 9000)) for _ in range(300)]
            near = gp._Near(2800.0)
            for i, p in enumerate(points):
                near.add(p, i)
            for p in points[:60]:
                self.assertEqual(sorted(near.of(p)), [i for i, q in enumerate(points) if distance_m(p, q) < 2800.0])

    def test_a_settlement_is_named_once(self):
        at = lambda km, km_north=0.0: native(24.0 + km / 63.85, 55.0 + km_north / 111.32)
        places = [("GUDELIAI", at(0), 3, 120), ("GUDELIAI", at(9), 3, 40), ("LAPIAI", at(20), 2, 0),
                  ("SEMELISKES", at(40), 3, 44), ("SEMELISKES", at(41.5), 4, 580), ("RUKLA", at(60), 4, 2098),
                  ("KAZLU RUDA", at(80), 4, 6635)]
        count = Counter()
        got = gp.choose(places, {0: [("GUDELIAI", at(1.9)), ("LAPES", at(20))]}, count)
        # the original has the first of the two GUDELIAI, 1.9 km from the settlement's node; the village
        # beside the town of its name has the town's name; towns come before villages, by their people
        self.assertEqual([(name, hex(code), round(distance_m(at(0), p) / 1000, 1)) for name, code, p in got[0]],
                         [("KAZLU RUDA", "0x48", 80.0), ("RUKLA", "0x49", 60.0), ("SEMELISKES", "0x49", 41.5),
                          ("GUDELIAI", "0x49", 9.0), ("LAPIAI", "0x49", 20.0)])
        self.assertEqual(count, {"with_a_name": 1, "beside_one_of_its_name": 1})

    def test_the_layers_above_are_thinned_as_the_original_is(self):
        at = lambda km: native(24.0 + km / 63.85, 55.0)
        old = {0: [("OLD", at(0)), ("SMALL OLD", at(30))], 1: [("OLD", at(0)), ("SMALL OLD", at(30))], 2: [("OLD", at(0))]}
        places = [("A", at(0.5), 3, 900), ("B", at(0.7), 3, 800), ("C", at(5), 3, 700), ("D", at(7.5), 3, 600),
                  ("E", at(10), 3, 500), ("F", at(30.6), 3, 400)]
        got = {layer: [name for name, _, _ in items] for layer, items in gp.choose(places, old).items()}
        self.assertEqual(got[0], ["A", "B", "C", "D", "E", "F"])
        self.assertEqual(got[1], ["C", "D", "E", "F"])      # A is 500 m from OLD, B 200 m from A
        # D is 2.5 km from C, and E is 2.5 km from D: not there, though D is not either
        self.assertEqual(got[2], ["C", "F"])

    def test_another_spelling_of_a_name(self):
        for a, b in (("STUMBRIAI", "STUBRIAI"), ("DIDEIJI IBENAI", "DIDIEJI IBENAI"), ("KANIUKAI", "KANIUKAI I"),
                     ("BUDA III K.", "BUDA III"), ("KARKISKIAI", "KARKISKES"), ("KAZLU RUDOS SAVIVALDYBE", "KAZLU RUDA")):
            self.assertTrue(gp.alike(a, b) and gp.alike(b, a), (a, b))
        for a, b in (("RAMANAVA", "RAMONAI"), ("RASOS", "RASAI"), ("JAKENAI", "ZILINAI"), ("DIDIEJI IBENAI", "MAZIEJI IBENAI")):
            self.assertFalse(gp.alike(a, b) or gp.alike(b, a), (a, b))

    def test_a_name_that_no_settlement_has_is_the_nearest_ones_that_is_spelled_alike(self):
        at = lambda km: native(24.0 + km / 63.85, 55.0)
        old = [("STUMBRIAI", at(0)), ("SODAI", at(10)), ("KENAI", at(20)), ("PIRMA", at(30)), ("PIRMA", at(30.5)), ("RASOS", at(40))]
        places = [("STUBRIAI", at(0.6), 3, 90), ("STUBRIAI", at(-0.5), 3, 10),      # the nearer of two
                  ("SODAI", at(9), 3, 90), ("SODAI II", at(10.1), 2, 5),            # SODAI is there, 1 km away
                  ("KENAS", at(20.8), 3, 90),                                       # too far
                  ("PIRMA I", at(30.1), 3, 50),                                     # one settlement, one of the two names
                  ("UZUPIS", at(40), 3, 50)]                                        # another name
        self.assertEqual(gp.respelled(places, old), [("PIRMA", at(30), "PIRMA I"), ("STUMBRIAI", at(0), "STUBRIAI")])

    def test_the_order_of_the_settlements_does_not_matter(self):
        rng = random.Random(8)
        places = [("N%d" % rng.randrange(200), native(24 + rng.random(), 55 + rng.random()), rng.randrange(2, 5), rng.randrange(900))
                  for _ in range(400)]
        old = {0: [("N%d" % k, native(24 + rng.random(), 55 + rng.random())) for k in range(40)]}
        first = gp.choose(places, old)
        rng.shuffle(places)
        self.assertEqual(gp.choose(places, old), first)
        for layer, metres in gp.NEAREST.items():
            spots = [p for _, _, p in first[layer]]
            self.assertTrue(all(distance_m(a, b) >= metres for i, a in enumerate(spots) for b in spots[:i]))
            self.assertLess(len(spots), len(first[0]))


class TileTests(unittest.TestCase):
    OLD = [(0x444, "VILNIUS", 100, 100), (0x47, "LENTVARIS", 20, 300), (0x49, "GALINE", 200, 310), (0x2C, "FUEL\n2MAIN ST", 101, 100),
           (0x19, "DOCTOR", 5, 5)]

    def rebuild(self, gdb, names: list, report=None, **options) -> dict:
        """The map with ``names`` [(name, code, native point)] given to its one cluster."""
        box = (0, 0, 2 * EXTENT, 2 * EXTENT)
        report = {} if report is None else report
        return gc.rebuild_area(gdb, [], NOWHERE, box, layers=(0,), report=report, names={0: {0: names}}, **options)

    def test_new_names_stand_with_the_settlements(self):
        gdb = gdb_of([tile_of(self.OLD, 3), tile_of([(0x2C, "FUEL", 1, 1)], 2), tile_of([], 1), tile_of(self.OLD[:2])])
        names = [("TRAKAI", 0x48, (300, 40)), ("KARIOTISKES", 0x49, (0, 639)), ("DVARCIONYS", 0x49, (640, 639)),
                 ("KENA", 0x49, (639, 640))]
        report = {}
        tiles = self.rebuild(gdb, names, report)
        self.assertEqual({k: type(v) for k, v in tiles.items()}, {(0, 0, k): bytes for k in (0x00000, 0x00004, 0x40000)})
        out = open_file(b"".join(build_gdb(gdb, tiles)))
        code = {name: c for name, c, _ in names}
        # the first tile: by the codes, a new name after the original's of its size, the other points as they were
        self.assertEqual([(c, n) for c, n, _ in points_of(out, 0x00000)],
                         [(0x444, "VILNIUS"), (0x47, "LENTVARIS"), (0x48, "TRAKAI"), (0x49, "GALINE"), (0x49, "KARIOTISKES"),
                          (0x2C, "FUEL\n2MAIN ST"), (0x19, "DOCTOR")])
        self.assertEqual([n for _, n, _ in points_of(out, 0x00004)], ["DVARCIONYS", "FUEL"])
        self.assertEqual([n for _, n, _ in points_of(out, 0x40000)], ["KENA"])
        # each new name once, where it was asked for; every old point is still there
        self.assertEqual(Counter(points_of(out)), Counter(points_of(gdb)) + Counter((code[n], n, p) for n, _, p in names))
        self.assertEqual(report[0]["names"], 4)
        self.assertNotIn("names_left_out", report[0])
        # and without names nothing changes
        self.assertEqual(self.rebuild(gdb, []), {})

    def test_a_settlement_gets_its_own_name(self):
        gdb = gdb_of([tile_of(self.OLD, 3), tile_of(self.OLD)] + [tile_of([])] * 2)
        report = {}
        tiles = self.rebuild(gdb, [("LENTVARIO KAIMAS", None, (20, 300)), ("KENA", 0x49, (2, 2))], report)
        self.assertEqual(list(tiles), [(0, 0, 0)])
        out = open_file(b"".join(build_gdb(gdb, tiles)))
        self.assertEqual([(c, n, p) for c, n, p in points_of(out, 0)],      # its code, place and turn stay
                         [(0x444, "VILNIUS", (100, 100)), (0x47, "LENTVARIO KAIMAS", (20, 300)), (0x49, "GALINE", (200, 310)),
                          (0x49, "KENA", (2, 2)), (0x2C, "FUEL\n2MAIN ST", (101, 100)), (0x19, "DOCTOR", (5, 5))])
        self.assertEqual((report[0]["names"], report[0]["names_respelled"]), (1, 1))

    def test_a_point_is_cut_down_to_the_layers_grid(self):
        gdb = gdb_of([tile_of([])] * 4)
        gdb.layer(0).shift = 3                              # as layer 1: steps of eight units
        tiles = self.rebuild(gdb, [("KENA", 0x49, (647, 1271)), ("ZUJUNAI", 0x49, (639, 8))])
        self.assertEqual({key: gc.parse_tile_elements(data, 12)[0].points for (_, _, key), data in tiles.items()},
                         {0x00000: [(79, 1, 0)], 0x40004: [(0, 78, 0)]})

    def test_the_names_of_a_divided_tile_are_in_its_pieces(self):
        rng = random.Random(5)
        gdb = gdb_of([tile_of(self.OLD, 250)] + [tile_of([])] * 3)
        names = [("N%d" % k, 0x49, (rng.randrange(EXTENT), rng.randrange(EXTENT))) for k in range(60)]
        report = {}
        with Limits(32600, 260):
            tiles = self.rebuild(gdb, names, report)
        self.assertGreater(len(tiles[(0, 0, 0)]), 1)
        out = open_file(b"".join(build_gdb(gdb, tiles)))
        self.assertEqual(Counter(points_of(out)), Counter(points_of(gdb)) + Counter((c, n, p) for n, c, p in names))
        for e, _ in tiles[(0, 0, 0)]:
            codes = [c & 0x3FF for c, _, _ in points_of(out, e.key)]
            towns = [c for c in codes if gp.is_settlement(c)]
            self.assertEqual(codes[:len(towns)], sorted(towns))
        self.assertEqual(report[0]["names"], 60)

    def test_a_tile_has_no_more_settlements_than_the_originals_fullest(self):
        rng = random.Random(6)
        gdb = gdb_of([tile_of(self.OLD)] + [tile_of([])] * 3)
        names = [("N%d" % k, 0x49, (rng.randrange(EXTENT), rng.randrange(EXTENT))) for k in range(27)]
        with mock.patch.object(gc, "IN_A_TILE", {0: 30}):   # three are there
            self.assertIsInstance(self.rebuild(gdb, names)[(0, 0, 0)], bytes)
            tiles = self.rebuild(gdb, names + [("KENA", 0x49, (9, 9))])[(0, 0, 0)]
            self.assertIsInstance(self.rebuild(gdb, names + [("KENA", 0x49, (9, 9))], divide=False)[(0, 0, 0)], bytes)
        towns = [sum(gp.is_settlement(e.attribute) for e in gc.parse_tile_elements(data, entry.bits)) for entry, data in tiles]
        self.assertEqual((len(towns) > 1, sum(towns), max(towns) <= 30), (True, 31, True))

    def test_in_a_full_tile_names_give_way_before_roads(self):
        gdb = gdb_of([tile_of(self.OLD, 190)] + [tile_of([])] * 3)
        names = [("N%d" % k, 0x49, (k, k)) for k in range(20)]
        report = {}
        with Limits(32000, 200):                            # room for five more elements
            tiles = self.rebuild(gdb, names, report, divide=False)
        out = open_file(b"".join(build_gdb(gdb, tiles)))
        elements = gc.parse_tile_elements(tiles[(0, 0, 0)], 12)
        self.assertEqual(sum(1 for e in elements if gc.is_road(e)), 190)
        self.assertEqual([n for _, n, _ in points_of(out, 0) if n.startswith("N")], ["N%d" % k for k in range(5)])
        self.assertEqual((report[0]["names"], report[0]["names_left_out"], report[0].get("roads_left_out", 0)), (5, 15, 0))


class NewNameTests(unittest.TestCase):
    def test_the_originals_names_are_read_and_what_cannot_be_written_is_counted(self):
        gdb = gdb_of([tile_of(TileTests.OLD, 3)] + [tile_of([])] * 3)
        box = (0, 0, 1200, 630)                             # touches the two tiles in the south
        self.assertEqual(gp.names_of(gdb, 0, box), [("VILNIUS", (100, 100)), ("LENTVARIS", (20, 300)), ("GALINE", (200, 310))])
        places = [("GALINE", (210, 300), 3, 5), ("FERMA", (700, 90), 2, 0), ("KENA", (1210, 639), 3, 9), ("ZUJUNAI", (1210, 640), 3, 9),
                  ("LENTVARYS", (30, 290), 4, 11000)]
        entries, _ = gdb.cluster(gdb.layer(0), 0)
        report = {}
        with mock.patch.object(gp, "LAYERS", (0,)), mock.patch.object(gc, "LAYER_CATEGORIES", {0: 7}), \
                mock.patch.object(gdb, "cluster", lambda L, ci: (entries, {ord("F"): b"GATVE"})):
            got = gp.new_names(gdb, places, box, report)
        self.assertEqual(got, {0: {0: [("LENTVARYS", None, (20, 300)), ("KENA", 0x49, (1210, 639))]}})
        self.assertEqual(report, {"settlements": 5, "respelled": 1, "with_a_name": 2, "names_layer_0": 1,
                                  "not_writable_layer_0": 1, "outside_layer_0": 1})

    def test_the_map_gets_the_places_of_a_build(self):
        seen, asked = {}, []
        with mock.patch.object(gc, "area_box", lambda area: (0, 0, 10, 10)), \
                mock.patch.object(gc, "Area", lambda sides: SimpleNamespace(sides=sides, inside=lambda p: p != (8, 8))), \
                mock.patch.object(gc, "new_names", lambda gdb, places, box, report, workers: {0: {5: places}, 1: {
                    2: [("KENA", 0x49, (1, 1)), ("ZUJUNAI", None, (7, 7))]}}), \
                mock.patch.object(gc, "names_of", lambda gdb, layer, box, workers: [("ZUJUNAY", (7, 7)), ("ASTRAVAS", (8, 8))] if layer == 1 else None), \
                mock.patch.object(gc, "ways_to", lambda segs, points, report: asked.append(points)), \
                mock.patch.object(gc, "rebuild_area", lambda gdb, segs, area, box, **options: seen.update(options) or {}):
            for places, names in ((None, None), ([], None), ([("KENA", (1, 1), 3, 9)], {0: {5: [("KENA", (1, 1), 3, 9)]}})):
                gc.gdb_for_tiles(None, {"sides": {"T": None}}, places=places)
                self.assertEqual(seen["names"] and {0: seen["names"][0]}, names)
        self.assertEqual(asked, [[(7, 7), (1, 1)]])         # the ways go to every name of layer 1 in the area, each once


class DiscTests(unittest.TestCase):
    """The rules on the original disc, around Vilnius and Kaunas."""

    def test_v19_follows_the_rules(self):
        from tests.support import disc
        from ntg1.gdb import GdbFile, parse_tile_elements
        gdb = GdbFile.from_disc(disc())
        box = native(23.0, 54.4) + native(25.6, 55.2)
        count, before = {}, None
        for layer in range(5):
            L, names = gdb.layer(layer), gp.names_of(gdb, layer, box)
            for ci in gdb.clusters_in(L, *box):
                entries, _ = gdb.cluster(L, ci)
                for e in entries[:12]:
                    codes = [el.attribute for el in parse_tile_elements(gdb.read(e.offset, e.size), e.bits) if el.form == FORM_POINT]
                    towns = [c & 0x3FF for c in codes if gp.is_settlement(c)]
                    self.assertEqual([c & 0x3FF for c in codes[:len(towns)]], sorted(towns))
            self.assertEqual(len(set(names)), len(names))       # each is on a layer once
            cut = lambda p: (p[0] - gdb.header.min_x >> L.shift, p[1] - gdb.header.min_y >> L.shift)
            if before is not None:                              # and on the layer below, at the same place
                inside = lambda p: all(box[k] + 40000 < p[k] < box[k + 2] - 40000 for k in (0, 1))
                below = {(n, cut(p)) for n, p in before}
                self.assertTrue(all((n, cut(p)) in below for n, p in names if inside(p)))
            before, names = names, [(n, p) for n, p in names if all(box[k] < p[k] < box[k + 2] for k in (0, 1))]
            count[layer] = len(names)
            if layer in gp.NEAREST:
                near = defaultdict(int)
                grid = gp._Near(gp.NEAREST[layer] - (2 << L.shift))
                for _, p in names:
                    near[bool(grid.of(p))] += 1
                    grid.add(p)
                self.assertLess(near[True], 0.03 * len(names))
        self.assertGreaterEqual(count[0], count[1])
        self.assertTrue(count[1] > count[2] > count[3] > count[4] > 0)


if __name__ == "__main__":
    unittest.main()
