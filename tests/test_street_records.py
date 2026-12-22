"""The street record of a road in a tile's name table (ntg1/street_records.py)."""
from __future__ import annotations

import unittest

from tests import support  # noqa: F401  (puts the repo on sys.path)

from ntg1 import osm_house_numbers as ohn
from ntg1 import street_records as sr
from ntg1.latin import style_for
from ntg1.model_osm import normalize_name
from ntg1.name_order import NO_PARENT, NameRecord, with_pieces, with_street_bits
from ntg1.street_names import disc_text

X0, Y0 = 1720000, 6120000               # native units, in Lithuania: 0.888 m to the east, 1.002 m to the north
CLASSES = [0x5C00, 0x5C08, 0x5C09, 0x6A0B, 0x6B0B, 0x690A]      # country, town, village, two street rows, a place's centre
COUNTRY, TOWN, VILLAGE_A, VILLAGE_B = range(4)


def at(east: float, north: float) -> tuple:
    """The point so many metres from the corner of the test's tile."""
    return X0 + round(east / 0.888), Y0 + round(north / 1.002)


def road(e1, n1, e2, n2) -> tuple:
    return at(e1, n1), at(e2, n2)


def places() -> list:
    """Lithuania > a town > two of its villages."""
    return [NameRecord("LIETUVA", 0, False, None, None), NameRecord("KAUNAS", 1, False, None, None, COUNTRY),
            NameRecord("ALPHA", 2, False, None, None, TOWN), NameRecord("BETA", 2, False, None, None, TOWN)]


def street(text: str, place: int, row: int = 3, bits: int = 48) -> NameRecord:
    return NameRecord(text, row, False, None, None, bits << 18 | place)


def records(streets: list, links: list) -> sr.Records:
    return sr.Records(places() + streets, CLASSES, links, normalize_name, disc_text)


class PieceTests(unittest.TestCase):
    def test_roads_of_one_name_as_streets(self):
        roads = {"a": road(0, 0, 100, 0), "b": road(5000, 0, 5100, 0),      # 4.9 km apart
                 "c": road(100, 0, 200, 50),                                # touches a
                 "d": road(480, 50, 600, 50),                               # 280 m on
                 "e": road(910, 50, 990, 50)}                               # 310 m on
        self.assertEqual(sr.pieces(roads), [["a", "c", "d"], ["b"], ["e"]])
        self.assertEqual(sr.pieces(roads, join=100), [["a", "c"], ["b"], ["d"], ["e"]])
        self.assertEqual(sr.pieces({}), [])

    def test_roads_near_each_other_across_the_grid_of_the_search(self):
        """The same in every place: 250 m apart is one street, 350 m two, in each direction."""
        for shift in range(0, 700, 53):
            for east, north in ((1, 0), (0, 1), (0.7071, 0.7071), (0.7071, -0.7071), (-0.7071, 0.7071)):
                a = road(shift, shift, shift, shift)
                near, far = ((at(shift + east * m, shift + north * m),) * 2 for m in (250, 350))
                self.assertEqual(len(sr.pieces({1: a, 2: near})), 1, (shift, east, north))
                self.assertEqual(len(sr.pieces({1: a, 2: far})), 2, (shift, east, north))

    def test_metres(self):
        self.assertAlmostEqual(sr.metres_off(road(0, 0, 100, 0), at(50, 30)), 30, delta=0.6)
        self.assertAlmostEqual(sr.metres_off(road(0, 0, 100, 0), at(140, 30)), 50, delta=0.6)


class PlaceTests(unittest.TestCase):
    def setUp(self):
        self.r = records([street("ALYVU GATVE", VILLAGE_A), street("BERZU GATVE", VILLAGE_B)],
                         [road(0, 0, 400, 0) + ([4],), road(3000, 0, 3400, 0) + ([5],)])

    def test_the_village_of_the_nearest_street(self):
        self.assertEqual(self.r.place([road(0, 100, 400, 100)]), (VILLAGE_A, 4))
        self.assertEqual(self.r.place([road(3000, 100, 3400, 100)]), (VILLAGE_B, 5))

    def test_farther_than_200_m_it_is_the_town(self):
        self.assertEqual(self.r.place([road(0, 190, 400, 190)])[0], VILLAGE_A)
        self.assertEqual(self.r.place([road(0, 210, 400, 210)]), (TOWN, 4))

    def test_the_longer_part_of_a_street_decides(self):
        """A street of the second village that begins in the first one."""
        self.assertEqual(self.r.place([road(1400, 50, 1500, 50), road(2000, 50, 2500, 50), road(2500, 50, 3300, 50)])[0], VILLAGE_B)

    def test_a_tile_without_streets(self):
        self.assertEqual(records([], []).place([road(0, 0, 9, 9)]), (NO_PARENT, None))


class AssignTests(unittest.TestCase):
    """LIEPU GATVE in both villages, 3 km apart, and roads of 2026 there."""

    def setUp(self):
        self.r = records([street("LIEPU GATVE", VILLAGE_A), street("LIEPU GATVE", VILLAGE_B, row=4, bits=16),
                          street("BETA", VILLAGE_B, row=5, bits=0)],
                         [road(0, 0, 400, 0) + ([4],), road(3000, 0, 3400, 0) + ([5],), road(3400, 0, 3500, 0) + ([6],)])

    def assign(self, roads: dict) -> tuple:
        with style_for("LT"):
            r = sr.Records(self.r.records, CLASSES, [(a, b, [i]) for i, ls in ((4, self.r.links[4]), (5, self.r.links[5])) for a, b in ls]
                           + [road(3400, 0, 3500, 0) + ([6],)], normalize_name, disc_text)
            names, added = r.assign(roads)
            self.r = r
            return names, added

    def test_each_road_gets_the_record_of_its_own_street(self):
        names, added = self.assign({1: road(400, 0, 500, 0) + ("Liepų g.", []), 2: road(3000, 0, 3000, 90) + ("Liepų g.", [])})
        self.assertEqual((names, added), ({1: [4], 2: [5]}, []))
        self.assertEqual(dict(self.r.counts), {"place": 2})

    def test_a_road_on_a_link_of_the_disc_keeps_its_names(self):
        names, added = self.assign({1: road(3000, 0, 3400, 0) + ("Liepų g.", [4]), 2: road(0, 0, 400, 0) + ("Ąžuolų g.", (4, 6))})
        self.assertEqual((names, added), ({1: [4], 2: [4, 6]}, []))

    def test_a_street_renamed_since_has_both_names(self):
        roads = {1: road(0, 0, 200, 0) + ("Klevų g.", [4]), 2: road(200, 0, 400, 0) + ("Liepų gatvė", [4]),
                 3: road(400, 0, 500, 0) + ("Klevų gatvė", []), 4: road(3000, 0, 3400, 0) + (None, [5])}
        self.assertEqual(self.assign(roads), ({1: [4], 2: [4], 3: [7], 4: [5]}, [NameRecord("KLEVU GATVE", 3, False, None, None, VILLAGE_A)]))
        with style_for("LT"):
            names, added = records(self.r.records[4:], [(a, b, [i]) for i, ls in self.r.links.items() for a, b in ls]).assign(roads, renamed=True)
        self.assertEqual(names, {1: [4, 7], 2: [4], 3: [7], 4: [5]})
        self.assertEqual([(r.text, r.parent) for r in added], [("KLEVU GATVE", VILLAGE_A)])

    def test_the_centre_of_a_place_is_no_street(self):
        """V19 has a place's own name (class 10) on one link: its street is still to be told."""
        names, added = self.assign({1: road(3400, 0, 3500, 0) + ("Liepų g.", [6])})
        self.assertEqual((names, added), ({1: [6, 5]}, []))

    def test_a_new_name_in_two_villages_is_two_records(self):
        names, added = self.assign({1: road(3000, 60, 3400, 60) + ("Klevų g.", []), 2: road(0, 60, 400, 60) + ("Klevų g.", []),
                                    3: road(400, 60, 500, 60) + ("Klevų gatvė", []), 4: road(0, 90, 400, 90) + (None, []),
                                    5: road(0, 99, 400, 99) + ("Ąžuolų tak.", [])})
        self.assertEqual([(r.text, r.parent, r.row) for r in added],
                         [("AZUOLU TAKAS", VILLAGE_A, 3), ("KLEVU GATVE", VILLAGE_A, 3), ("KLEVU GATVE", VILLAGE_B, 4)])
        self.assertEqual(names, {1: [9], 2: [8], 3: [8], 4: [], 5: [7]})
        with style_for("LT"):
            self.assertEqual([self.r.ids(n) for n in ("Klevų g.", "KLEVU GATVE", "Liepų gatvė", "Pušų g.")], [[8, 9], [8, 9], [4, 5], []])

    def test_one_name_twice_in_one_place_is_one_record(self):
        """Two streets of one name, neither in a village of the disc: both are the town's."""
        names, added = self.assign({1: road(1000, 0, 1100, 0) + ("Klevų g.", []), 2: road(2000, 0, 2100, 0) + ("Klevų g.", [])})
        self.assertEqual([(r.text, r.parent & NO_PARENT) for r in added], [("KLEVU GATVE", TOWN)])
        self.assertEqual(names, {1: [7], 2: [7]})
        self.assertEqual(self.r.counts["new"], 2)

    def test_the_next_part_of_a_street_beyond_its_village(self):
        """Farther than 200 m from the village's streets, so of the town, but the same street."""
        names, added = self.assign({1: road(690, 0, 900, 0) + ("Liepų g.", [])})
        self.assertEqual((names, added), ({1: [4]}, []))
        self.assertEqual(dict(self.r.counts), {"near": 1})
        names, added = self.assign({1: road(710, 0, 900, 0) + ("Liepų g.", [])})        # more than 300 m from it
        self.assertEqual([(r.text, r.parent & NO_PARENT) for r in added], [("LIEPU GATVE", TOWN)])

    def test_the_numbers_of_a_name_tell_streets_apart(self):
        names, added = self.assign({n: road(0, 40 * n, 400, 40 * n) + ("Sodų %d-oji g." % n, []) for n in (1, 2, 3)})
        self.assertEqual([r.text for r in added], ["SODU 1-OJI GATVE", "SODU 2-OJI GATVE", "SODU 3-OJI GATVE"])
        self.assertEqual(names, {1: [7], 2: [8], 3: [9]})

    def test_a_name_the_disc_cannot_spell(self):
        names, added = self.assign({1: road(0, 60, 400, 60) + ("„–“", [])})
        self.assertEqual((names, added), ({1: []}, []))
        self.assertEqual(dict(self.r.counts), {"not writable": 1})


class VillageRoadTests(unittest.TestCase):
    """Houses with a village and no street (addr:place)."""

    def test_the_roads_beside_the_houses_take_the_villages_name(self):
        roads = {1: road(0, 0, 400, 0), 2: road(400, 0, 800, 0), 3: road(800, 0, 1200, 0), 4: road(0, 400, 400, 400)}
        houses = [(at(100, 50), "Treigiai", 1), (at(300, 60), "Treigiai", 3), (at(350, 40), "Verduliai", 7),       # road 1
                  (at(600, 30), "Verduliai", 9),                    # road 2 has a street name of its own
                  (at(1000, 290), "Verduliai", 11), (at(1500, 60), "Treigiai", 5),      # road 3: 290 m, 306 m off
                  (at(200, 1000), "Treigiai", 13)]                  # farther than 300 m from every road
        self.assertEqual(sr.village_roads(houses, roads, {2}), {1: "Treigiai", 3: "Verduliai"})
        self.assertEqual(sr.village_roads(houses[1:3], roads, ()), {1: "Treigiai"})          # one house each: by the name
        self.assertEqual((sr.village_roads([], roads, ()), sr.village_roads(houses, {}, ())), ({}, {}))


class PiecesOfOneStreetTests(unittest.TestCase):
    """The auxiliary table: a street that runs through two places has a record in each."""

    def test_records_of_one_text_whose_roads_meet(self):
        own = [street("LIEPU GATVE", VILLAGE_A), street("LIEPU GATVE", VILLAGE_B), street("BERZU GATVE", VILLAGE_B),
               street("BETA", VILLAGE_B, row=5)]
        r = records(own, [])
        texts = [x.text for x in r.records] + ["LIEPU GATVE", "BETA"]       # two new ones: 8 and 9
        ends = {1: ("a", "b"), 2: ("b", "c"), 3: ("c", "d"), 4: ("x", "y"), 5: ("y", "z"), 6: ("d", "d")}
        names = {1: [4], 2: [6, 5], 3: [8], 4: [5], 5: [6], 6: [7, 9]}
        # 7 is the centre of a place, no street; 6 and 9 have names of their own and meet the others
        self.assertEqual(r.meeting(names, ends, texts), ([(4, 5), (5, 8)], {4, 5, 6, 8, 9}))
        self.assertEqual(r.meeting({1: [4], 4: [5]}, ends, texts), ([], set()))
        met = records(own, [road(0, 0, 100, 0) + ([4],), road(100, 0, 200, 0) + ([5, 6],)])     # as on the disc
        self.assertEqual(met.meeting(names, ends, texts), ([(5, 8)], {6, 8, 9}))

    def test_what_a_record_says_of_its_street(self):
        """Numbers by what the tile has now; a crossing also when the disc says so."""
        recs = places() + [street("ALYVU GATVE", VILLAGE_A, bits=b) for b in (0, 16, 32, 48, 0)] + [street("ALPHA", VILLAGE_A, row=5, bits=0)]
        new = with_street_bits(recs, CLASSES, {0, 4, 6, 9}, {2, 5, 8})
        self.assertEqual([r.parent >> 18 for r in new[4:]], [16, 32, 48, 32, 32, 0])
        self.assertEqual([r.parent & NO_PARENT for r in new], [r.parent & NO_PARENT for r in recs])
        self.assertEqual(new[:4], recs[:4])

    def test_every_row_lists_the_whole_group(self):
        tile, value = 0x71F, lambda k, tile=0x71F: 0x80000000 | tile << 16 | k
        recs = [street("LIEPU GATVE", 0, bits=b) for b in (0, 16, 32, 48, 0, 16)]
        rows = [(0, 0x40000000, [value(1)]), (1, 0x40000000, [value(0)]), (3, 0xC0000000, [value(9, 0x720)])]
        self.assertEqual(with_pieces(rows, [], recs, tile), rows)
        self.assertEqual(sorted(with_pieces(rows, [(2, 4)], recs, tile)),
                         sorted(rows + [(2, 0x80000000, [value(4)]), (4, 0x80000000, [value(2)])]))
        # 1 meets 2 and 2 meets 4: one group of four, with the bits of all
        self.assertEqual(sorted(with_pieces(rows, [(1, 2), (2, 4)], recs, tile)), [
            (k, 0xC0000000, sorted(value(i) for i in (0, 1, 2, 4) if i != k)) for k in (0, 1, 2)] + rows[2:] + [
            (4, 0xC0000000, [value(0), value(1), value(2)])])
        # 3 has a piece in the next tile, whose row could not name 1 or 4 back
        self.assertEqual(sorted(with_pieces(rows, [(1, 3), (3, 4)], recs, tile)), rows)


class NumberTests(unittest.TestCase):
    def test_a_number_goes_to_the_nearest_street_of_the_name(self):
        nodes = {"a": (0, 0), "b": (1000, 0), "c": (0, 50000), "d": (1000, 50000)}
        links = {1: ("a", "b"), 2: ("c", "d")}
        points = [((500, 20), "X", 1), ((500, 50020), "X", 1), ((500, 49980), "X", 4), ((500, 25000), "X", 9)]
        found, unplaced = ohn.place(points, nodes, links, {7: [1], 8: [2]}, lambda s: [7, 8])
        self.assertEqual(found, {(7, 1): {"L": {1}, "R": set()}, (8, 2): {"L": {1}, "R": {4}}})
        self.assertEqual(unplaced, 1)

    def test_a_record_of_two_streets_has_the_numbers_of_both(self):
        nodes = {"a": (0, 0), "b": (1000, 0), "c": (0, 50000), "d": (1000, 50000)}
        links = {1: ("a", "b"), 2: ("c", "d")}
        points = [((500, 20), "X", 1), ((500, 50030), "X", 1), ((500, 25), "X", 1)]
        ids = lambda s: [7]
        found, _ = ohn.place(points, nodes, links, {7: [1, 2]}, ids, {(7, 1): 0, (7, 2): 1})
        self.assertEqual(found, {(7, 1): {"L": {1}, "R": set()}, (7, 2): {"L": {1}, "R": set()}})
        found, _ = ohn.place(points, nodes, links, {7: [1, 2]}, ids)            # one street: the nearer house
        self.assertEqual(found, {(7, 1): {"L": {1}, "R": set()}})


class DiscTests(unittest.TestCase):
    """The disc's own tiles, their street records said again from what the tile holds."""

    @classmethod
    def setUpClass(cls):
        support.require_iso()
        cls.disc = support.disc()

    def test_the_bits_and_the_auxiliary_rows_of_a_street(self):
        from ntg1 import name_order as no
        from ntg1.geometry import GeometryDecoder
        streets = 0
        for code in ("LT07", "LT01", "LV00", "MO00"):
            m = support.member("ED722_%s_1.xac" % code)
            secs = {s.name: s for s in self.disc.inspect(m).sections}
            ze, mmi, hn = (self.disc.read(m.offset + secs[n].offset, secs[n].size) for n in ("ZE-NAMEN", "ZE-NAMEN-MMI", "HAUSNUMMERN"))
            recs, classes = no.read_parents(mmi[20:], no.read_names(ze[20:])), no.catalog(ze[20:])
            number = int.from_bytes(self.disc.read(m.offset + 76, 2), "big")
            own = {i for i, r in enumerate(recs) if classes[r.row] & 255 == 11}
            streets += len(own)
            self.assertEqual({i for i in own if recs[i].parent & no.HAS_NUMBERS}, no.house_numbered(hn), code)
            g = GeometryDecoder.decode(self.disc, m)
            xy = lambda i: (g.points[i].x, g.points[i].y)
            r = sr.Records(recs, classes, [(xy(e.from_), xy(e.to), e.nameIDs) for e in g.edges if e.nameIDs], normalize_name, disc_text)
            met = r.meeting({e.recordOffset: e.nameIDs for e in g.edges}, {e.recordOffset: (xy(e.from_), xy(e.to)) for e in g.edges},
                            [x.text for x in recs])
            self.assertEqual(met, ([], set()), code)        # nothing new meets
            self.assertEqual(no.with_street_bits(recs, classes, no.house_numbered(hn), ()), recs, code)
            rows = no.aux_table(mmi[20:])
            self.assertEqual(sorted(no.with_pieces(rows, [], recs, number)), sorted(rows), code)
        self.assertGreater(streets, 1000)


if __name__ == "__main__":
    unittest.main()
