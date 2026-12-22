"""The street record of a road in a tile's name table (ntg1/street_records.py)."""
from __future__ import annotations

import collections
import unittest
from unittest import mock

from tests import support  # noqa: F401  (puts the repo on sys.path)

from ntg1 import osm_house_numbers as ohn
from ntg1 import street_records as sr
from ntg1.core import Section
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
        """Two streets of one name, neither in a village of the disc, no house on them: both are the town's."""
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


def houses(name: str, point: tuple, *numbers, town=None) -> list:
    """Houses at one point; ``town``: as OSM writes it."""
    return [(point, name, n) + ((town,) if town else ()) for n in numbers]


class HouseTests(unittest.TestCase):
    """What the houses say of their street: its town, and the numbers that no record can have twice.
    ALYVU GATVE in ALPHA, BERZU GATVE in BETA, 2.6 km apart, and new streets called KLEVU GATVE."""

    LINKS = [road(0, 0, 400, 0) + ([4],), road(3000, 0, 3400, 0) + ([5],)]
    # two streets that nothing but their houses tell apart: farther than 200 m from both villages, so the town's
    ROADS = {1: road(1000, 0, 1100, 0) + ("Klevų g.", []), 2: road(2000, 0, 2100, 0) + ("Klevų g.", [])}
    ONE, TWO = at(1050, 20), at(2050, 20)       # a house on each

    def given(self, roads: dict, lived: list, more: tuple = (), links: list = LINKS, numbers=None) -> tuple:
        """({road: [(text, place)]}, the counts); ``more``: other streets of the disc, 6 the first."""
        recs = places() + [street("ALYVU GATVE", VILLAGE_A), street("BERZU GATVE", VILLAGE_B), *more]
        with style_for("LT"):
            r = sr.Records(recs, CLASSES, links, normalize_name, disc_text, numbers)
            names, added = r.assign(roads, houses=lived)
        said = [(x.text, x.parent & NO_PARENT) for x in recs + added]
        self.assertEqual(len(set(said)), len(said))         # no two of a name in a place
        self.added = len(added)
        return {k: [said[i] for i in ids] for k, ids in names.items()}, dict(r.counts)

    def places_of(self, *a, **k) -> tuple:
        """The place of each road's KLEVU GATVE, and the counts."""
        names, counts = self.given(*a, **k)
        self.assertEqual({text for some in names.values() for text, _ in some}, {"KLEVU GATVE"})
        return {k: [p for _, p in some] for k, some in names.items()}, counts

    def test_streets_with_other_numbers_share_the_record_of_their_place(self):
        lived = houses("Klevų g.", self.ONE, 1, 3, 5) + houses("Klevų gatvė", self.TWO, 7, 9)
        self.assertEqual(self.places_of(self.ROADS, lived), ({1: [TOWN], 2: [TOWN]}, {"new": 2}))

    def test_a_number_on_both_streets_makes_two_records(self):
        """Else the unit would show the one house 5 for both. The other record is of the nearest place around."""
        lived = houses("Klevų g.", self.ONE, 1, 3, 5) + houses("Klevų gatvė", self.TWO, 5, 7)
        self.assertEqual(self.places_of(self.ROADS, lived), ({1: [TOWN], 2: [VILLAGE_B]}, {"new": 1, "around": 1}))
        lived = houses("Klevų g.", self.ONE, 5) + houses("Klevų gatvė", self.TWO, 5, 7)     # the one with more houses keeps the place
        self.assertEqual(self.places_of(self.ROADS, lived), ({1: [VILLAGE_A], 2: [TOWN]}, {"new": 1, "around": 1}))

    def test_a_part_leaves_a_crowded_record(self):
        """KLEVU GATVE of the town (record 6) has roads in ALPHA and in BETA; both have a house 5."""
        more, links = (street("KLEVU GATVE", TOWN),), self.LINKS + [road(0, 1000, 400, 1000) + ([6],), road(3000, 1000, 3400, 1000) + ([6],)]
        roads = {1: road(0, 1000, 400, 1000) + ("Klevų g.", [6]), 2: road(3000, 1000, 3400, 1000) + ("Klevų g.", [6]),
                 3: road(3400, 1000, 3500, 1000) + (None, [6])}
        west, east = lambda *n: houses("Klevų g.", at(200, 1020), *n), lambda *n: houses("Klevų g.", at(3200, 1020), *n)
        recs = places() + [street("ALYVU GATVE", VILLAGE_A), street("BERZU GATVE", VILLAGE_B), *more]

        def leaves(lived):
            with style_for("LT"):
                return sr.Records(recs, CLASSES, links, normalize_name, disc_text).crowded(roads, lived)
        self.assertEqual(leaves(west(1, 5) + east(5)), {2: {6}, 3: {6}})
        self.assertEqual(leaves(west(5) + east(3, 5)), {1: {6}})
        self.assertEqual((leaves(west(1, 5) + east(3)), leaves([])), ({}, {}))
        with style_for("LT"):
            r = sr.Records(recs, CLASSES, links, normalize_name, disc_text)
            asked = {1: roads[1], 2: roads[2][:3] + ([],), 3: roads[3][:3] + ([],), (3, "KLEVU GATVE"): roads[3][:2] + ("KLEVU GATVE", [])}
            names, added = r.assign(asked, True, west(1, 5) + east(5), {2: {6}, 3: {6}, (3, "KLEVU GATVE"): {6}})
        # a record of its own, in the place around it, though the disc's record has links right there
        self.assertEqual((names, [(x.text, x.parent & NO_PARENT) for x in added]), ({1: [6], 2: [7], 3: [], (3, "KLEVU GATVE"): [7]}, [("KLEVU GATVE", VILLAGE_B)]))

    def test_the_parts_of_one_street_of_a_town_are_one_record(self):
        """ALPHA's KLEVU GATVE in two parts, one beside a street of BETA: the houses of both name ALPHA."""
        roads = {1: road(0, 60, 400, 60) + ("Klevų g.", []), 2: road(3000, 60, 3400, 60) + ("Klevų g.", [])}
        west = lambda *n, town="Alfa": houses("Klevų g.", at(200, 80), *n, town=town)
        east = lambda *n, town="Alfa": houses("Klevų g.", at(3200, 80), *n, town=town)
        # "Alfa" is a village the disc does not have: without the houses each part has the place beside it
        self.assertEqual(self.places_of(roads, west(1, 3) + east(5)), ({1: [VILLAGE_A], 2: [VILLAGE_A]}, {"parts": 1, "new": 1}))
        self.assertEqual(self.places_of(roads, west(1) + east(3, 5)), ({1: [VILLAGE_B], 2: [VILLAGE_B]}, {"parts": 1, "new": 1}))
        for lived in (west(1, 3) + east(3), west(1, 3) + east(5, town="Beta"), west(1, 3) + east(5, town=None), []):
            self.assertEqual(self.places_of(roads, lived), ({1: [VILLAGE_A], 2: [VILLAGE_B]}, {"new": 2}))
        with mock.patch.object(sr, "AROUND_M", 2900.0):                 # too far apart to be one
            self.assertEqual(self.places_of(roads, west(1, 3) + east(5))[1], {"new": 2})

    def test_a_number_twice_on_one_street_is_one_street(self):
        """5 and 5A, or a house and its entrance; and a road of the same street 250 m on."""
        roads = {1: self.ROADS[1], 2: road(1350, 0, 1450, 0) + ("Klevų g.", [])}
        lived = houses("Klevų g.", self.ONE, 5, 5) + houses("Klevų g.", at(1400, 20), 5)
        self.assertEqual(self.places_of(roads, lived), ({1: [TOWN], 2: [TOWN]}, {"new": 1}))

    def test_houses_of_another_street_do_not_count(self):
        lived = houses("Klevų g.", self.ONE, 5) + houses("Ąžuolų g.", self.TWO, 5) + houses("Klevų g.", at(2050, 320), 5) + houses(
            "Klevų g.", at(9000, 9000), 5)              # another name, 320 m off, a village of the next tile
        self.assertEqual(self.places_of(self.ROADS, lived), ({1: [TOWN], 2: [TOWN]}, {"new": 2}))

    def test_the_numbers_a_record_has_on_the_disc(self):
        """KLEVU GATVE of ALPHA (record 6) has a road on the disc and 5 as a number; the new street is
        beside another street of ALPHA, 1 km from it."""
        more, links = (street("KLEVU GATVE", VILLAGE_A),), self.LINKS + [road(0, 1000, 400, 1000) + ([6],)]
        roads = {1: road(0, 60, 400, 60) + ("Klevų g.", [])}
        self.assertEqual(self.places_of(roads, houses("Klevų g.", at(200, 80), 7), more, links, {6: {1, 3, 5}}), ({1: [VILLAGE_A]}, {"place": 1}))
        self.assertEqual(self.added, 0)
        self.assertEqual(self.places_of(roads, houses("Klevų g.", at(200, 80), 5), more, links, {6: {1, 3, 5}}), ({1: [VILLAGE_B]}, {"around": 1}))
        # the numbers its road gets from OSM are the record's as well
        roads[2] = road(0, 1000, 400, 1000) + ("Klevų g.", [6])
        lived = houses("Klevų g.", at(200, 80), 5) + houses("Klevų g.", at(200, 1020), 5)
        self.assertEqual(self.places_of(roads, lived, more, links), ({1: [VILLAGE_B], 2: [VILLAGE_A]}, {"around": 1}))

    def test_no_place_left(self):
        """Every place with streets has a KLEVU GATVE: the record of the street's own place takes it, and it is counted."""
        more = (street("KLEVU GATVE", VILLAGE_A), street("KLEVU GATVE", VILLAGE_B))
        links = self.LINKS + [road(0, 1000, 400, 1000) + ([6],), road(3000, 1000, 3400, 1000) + ([7],)]
        roads, lived = {1: road(0, 60, 400, 60) + ("Klevų g.", [])}, houses("Klevų g.", at(200, 80), 5)
        self.assertEqual(self.places_of(roads, lived, more, links, {6: {5}, 7: {5}}), ({1: [VILLAGE_A]}, {"shared": 1}))
        # the same where the tile has no number left for a record of its own
        both = houses("Klevų g.", self.ONE, 5) + houses("Klevų g.", self.TWO, 5)
        with mock.patch.object(sr, "MOST_NAMES", 7):            # 6 names and two streets
            self.assertEqual(self.places_of(self.ROADS, both), ({1: [TOWN], 2: [TOWN]}, {"new": 1, "shared": 1}))
        with mock.patch.object(sr, "MOST_NAMES", 8):
            self.assertEqual(self.places_of(self.ROADS, both)[1], {"new": 1, "around": 1})

    def test_the_next_part_of_a_street_before_another_street_of_its_place(self):
        """A piece 250 m behind the end of ALPHA's KLEVU GATVE is the town's by its place, and the town has a
        KLEVU GATVE, 3.5 km away: the piece belongs to the near one."""
        more = (street("KLEVU GATVE", VILLAGE_A), street("KLEVU GATVE", TOWN))
        links = self.LINKS + [road(0, 1000, 400, 1000) + ([6],), road(4400, 1000, 4800, 1000) + ([7],)]
        roads = {1: road(650, 1000, 900, 1000) + ("Klevų g.", [])}
        self.assertEqual(self.places_of(roads, [], more, links), ({1: [VILLAGE_A]}, {"near": 1}))
        roads = {1: road(710, 1000, 900, 1000) + ("Klevų g.", [])}      # 310 m: the town's
        self.assertEqual(self.places_of(roads, [], more, links), ({1: [TOWN]}, {"place": 1}))

    def test_the_town_that_most_houses_name(self):
        roads = {1: road(0, 60, 400, 60) + ("Klevų g.", [])}            # beside ALPHA's street
        spot = at(200, 80)
        beta = houses("Klevų g.", spot, 1, 3, town="Bėta")
        for lived, place in ((beta, VILLAGE_B), (beta + houses("Klevų g.", spot, 5, town="Alpha"), VILLAGE_B),
                             (beta + houses("Klevų g.", spot, 5, 7, 9, town="Alpha"), VILLAGE_A),
                             (houses("Klevų g.", spot, 1, 3), VILLAGE_A),                               # no town given
                             (houses("Klevų g.", spot, 1, 3, town="Betaa"), VILLAGE_A),                 # not one of the disc's
                             (houses("Klevų g.", spot, 1, 3, town="Kauno rajono savivaldybė"), VILLAGE_A),
                             (houses("Klevų g.", spot, 1, 3, town="Kaunas"), VILLAGE_A)):               # no street of the town itself here
            self.assertEqual(self.places_of(roads, lived), ({1: [place]}, {"new": 1}), lived)
        far = [self.LINKS[0], road(6100, 0, 6500, 0) + ([5],)]          # a BETA 5.9 km from the street, one 6.1 km from it
        self.assertEqual(self.places_of(roads, beta, links=far), ({1: [VILLAGE_B]}, {"new": 1}))
        far = [self.LINKS[0], road(6300, 0, 6500, 0) + ([5],)]
        self.assertEqual(self.places_of(roads, beta, links=far), ({1: [VILLAGE_A]}, {"new": 1}))

    def test_a_street_guessed_to_be_there_makes_way(self):
        """Two streets beside ALPHA's: the houses of one name ALPHA, the more houses of the other a village the disc lacks."""
        roads = {1: road(0, 60, 400, 60) + ("Klevų g.", []), 2: road(0, -900, 100, -900) + ("Klevų g.", [])}
        lived = houses("Klevų g.", at(200, 80), 5, 7, 9, town="Gama") + houses("Klevų g.", at(50, -880), 5, town="Alpha")
        self.assertEqual(self.places_of(roads, lived), ({1: [VILLAGE_B], 2: [VILLAGE_A]}, {"new": 1, "around": 1}))

    def test_a_district_is_in_its_town(self):
        """The disc has the streets of Vilnius under its districts. That ALPHA is one, and no village, the houses on
        ALYVU GATVE say."""
        more, links = (street("KAUNO GATVE", TOWN),), self.LINKS + [road(1500, 0, 1900, 0) + ([6],)]
        roads = {1: road(0, 60, 400, 60) + ("Klevų g.", []), 2: road(0, 0, 400, 0) + ("Alyvų g.", [4])}
        lived = houses("Klevų g.", at(200, 80), 5, town="Kaunas")
        for own, place in (("Kaunas", VILLAGE_A), ("Alpha", TOWN)):
            names, _ = self.given(roads, lived + houses("Alyvų g.", at(200, -20), 1, 3, town=own) + houses("Alyvų g.", at(200, -20), 5, town="Beta"),
                                  more, links)
            self.assertEqual(names, {1: [("KLEVU GATVE", place)], 2: [("ALYVU GATVE", VILLAGE_A)]}, own)
        # beyond 200 m from the district's streets it is the town, which its houses name as well
        roads[1] = road(0, 500, 400, 500) + ("Klevų g.", [])
        lived = houses("Klevų g.", at(200, 520), 5, town="Kaunas") + houses("Alyvų g.", at(200, -20), 1, 3, town="Kaunas")
        self.assertEqual(self.given(roads, lived, more, links)[0][1], [("KLEVU GATVE", TOWN)])

    def test_a_name_the_disc_cannot_spell(self):
        roads = {k: r[:2] + ("„–“", []) for k, r in self.ROADS.items()}
        self.assertEqual(self.given(roads, houses("„–“", self.ONE, 5) + houses("„–“", self.TWO, 5)), ({1: [], 2: []}, {"not writable": 2}))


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

    def test_the_road_beside_houses_whose_street_has_none(self):
        roads = {1: road(0, 0, 400, 0), 2: road(400, 0, 800, 0), 3: road(0, 1000, 400, 1000), 4: road(3000, 0, 3400, 0)}
        named = {"LIEPU": [1], "PUSU": [2], "KLEVU": [4]}
        house = lambda east, north, street, number=1: (at(east, north), street, number, "Alfa")
        beside = lambda houses, minor=roads: sr.roads_by_houses(houses, roads, named, str.upper, minor)
        # a street with its own road within 300 m, though another is nearer; without one, the nearest road, with or without a name
        self.assertEqual(beside([house(600, 40, "liepu"), house(200, 950, "klevu"), house(700, 60, "klevu")]), {3: ["klevu"], 2: ["klevu"]})
        self.assertEqual(beside([house(200, 1290, "klevu"), house(200, 1310, "klevu"), house(9000, 9000, "klevu")]), {3: ["klevu"]})
        many = [house(200, 1020, s, n) for s, ns in (("a", (1,)), ("b", (1, 2, 3)), ("c", (1, 2)), ("d", (5,))) for n in ns]
        self.assertEqual(beside(many), {3: ["b", "c", "a"]})                # MOST_BESIDE of them, by their houses
        self.assertEqual(beside(many, {1: roads[1]}), {})                   # a motorway takes none
        # a road without a name rather than a named one that is a little nearer
        roads[5] = road(400, 120, 800, 120)
        self.assertEqual(beside([house(600, 40, "klevu")]), {5: ["klevu"]})
        roads[5] = road(400, 190, 800, 190)
        self.assertEqual(beside([house(600, 40, "klevu")]), {2: ["klevu"]})
        del roads[5]
        self.assertEqual((beside([]), beside(many, {})), ({}, {}))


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


class BuildTests(unittest.TestCase):
    """The smallest tile of Lithuania laid out by ``osm_xac.build`` from four streets of the disc and a few
    made-up ones around the villages Grūtas and Latežeris, and read back."""

    CORNER = 1734692, 6004359           # an end of Grūtas's ILGIO GATVE; Latežeris is 5.7 km south of it

    @classmethod
    def at(cls, east: float, north: float) -> tuple:
        return cls.CORNER[0] + round(east / 0.909), cls.CORNER[1] + round(north / 1.002)

    @classmethod
    def setUpClass(cls):
        support.require_iso()
        from ntg1 import name_order as no, osm_xac as ox, xac_relayout as xr
        from ntg1.geometry import GeometryDecoder
        from ntg1.housenumbers import HouseNumberDecoder
        from ntg1.osm_pbf import OsmData
        disc, tile = support.disc(), "ED722_LT07"
        osm, node_at, ids = OsmData(), {}, iter(range(1, 100000))

        def node(p, **tags):
            k = next(ids)
            osm.nodes[k] = p[0] / 72000, p[1] * 0.000009
            if tags:
                osm.node_tags[k] = {"addr:" + tag: text for tag, text in tags.items()}
            return k

        def way(name, *points):
            refs = [node_at[p] if p in node_at else node_at.setdefault(p, node(p)) for p in points]
            osm.ways[next(ids)] = {"highway": "residential", **({"name": name} if name else {})}, refs

        def names_of(view):
            """The member's records, those that are streets, its geometry, vector blocks and sections."""
            m = next(m for m in view.members if m.name == tile + "_1.xac")
            secs = view.inspect(m).sections
            read = lambda n: next(view.read(m.offset + s.offset, s.size) for s in secs if s.name == n)
            ze, mmi = read("ZE-NAMEN"), read("ZE-NAMEN-MMI")
            recs, classes = no.read_parents(mmi[20:], no.read_names(ze[20:])), no.catalog(ze[20:])
            said = {i: (r.text, recs[r.parent & NO_PARENT].text) for i, r in enumerate(recs) if classes[r.row] & 255 == sr.STREET}
            g = GeometryDecoder.decode(view, m)
            xy = lambda i: (g.points[i].x, g.points[i].y)
            links = {e.recordOffset: ((xy(e.from_), xy(e.to)), [said[i] for i in e.nameIDs if i in said]) for e in g.edges}
            return recs, said, links, [s.offset for s in secs if s.name == "VEKTORBLOCK"], mmi, read("HAUSNUMMERN")
        _, _, links, _, _, _ = names_of(disc)
        cls.old = collections.defaultdict(list)         # (text, place) -> its links on the disc
        for line, streets in links.values():
            for name in streets:
                cls.old[name].append(line)
        # the disc's own roads: both KRANTO GATVE, Grūtas's ILGIO GATVE; of VIECIUNAI's, which is "Ežero gatvė" now,
        # not the west end, where the disc has its numbers 1 to 4
        for name, today in ((("KRANTO GATVE", "VIECIUNAI"), "Kranto g."), (("KRANTO GATVE", "LATEZERIS"), "Kranto g."),
                            (("ILGIO GATVE", "GRUTAS"), "Ilgio g."), (("ILGIO GATVE", "VIECIUNAI"), "Ežero g.")):
            for a, b in cls.old[name]:
                if today != "Ežero g." or min(a[0], b[0]) > cls.at(-800, 0)[0]:
                    way(today, a, b)
        way("Ilgio g.", (1734710, 6004354), cls.at(150, 60), (1735084, 6004557))       # joins the two ILGIO GATVE

        def new(name, east, north, *lived, **tags):     # a road of 300 m and the houses on it
            way(name, cls.at(east, north), cls.at(east + 300, north))
            for number in lived:
                node(cls.at(east + 150, north + 20), housenumber=number, **({"street": name} if name else {}), **tags)
        new("Klevų g.", -900, 0, "5", city="Grūtas")            # the villages' own streets are farther than 200 m
        new("Klevų g.", 0, -5060, "5a", city="Latežeris")
        new("Beržų g.", -900, -1500, "5", city="Naujasodė")     # villages that the disc does not have
        new("Beržų g.", 0, -4180, "5", "7", city="Kitasodė")
        new("Vertamedžio g.", 2500, -2500, "5", city="Naujasodė")       # 4.5 km from the disc's, which has a 5
        new(None, 1300, -3200, "3", place="Mizarai", city="Mizarai")
        for east, north, number in ((4600, -5500, "4"), (4600, -5500, "22"), (-100, -5640, "22")):      # KRANTO GATVE's two ends
            node(cls.at(east, north), housenumber=number, street="Kranto g.", city="Viečiūnai")
        # a street that is only planned: a road without a name, and one of another name, lead to its houses
        new(None, -2500, -3200)
        node(cls.at(-2350, -3180), housenumber="9", street="Naujakurių g.", city="Grūtas")
        node(cls.at(200, -4150), housenumber="15", street="Takelio g.", city="Kitasodė")
        cls.report = {}
        with style_for("LT07"):
            made, _ = ox.build(disc, tile, osm, ox.tile_sides(disc, tile), report=cls.report, own_only=True)
        recs, said, links, blocks, mmi, hn = names_of(xr.overlay(disc, made))
        cls.names = sorted(said.values())
        cls.bits = {said[i]: recs[i].parent & (no.HAS_NUMBERS | no.CROSSES) for i in said}
        cls.on, cls.lived = collections.defaultdict(list), collections.defaultdict(lambda: collections.defaultdict(list))
        for line, streets in links.values():
            for name in streets:
                cls.on[name].append(line)
        for i, groups in HouseNumberDecoder.decode(hn, Section("HAUSNUMMERN", 0, len(hn), 5, 0))["streets"].items():
            for g in groups:
                for ref in g.chain:             # a number is on a link of its street
                    line, streets = links[blocks[ref[0]] + 2 * ref[1]]
                    assert said[i] in streets, (said[i], line)
                    for number in ohn.covered([g]):
                        cls.lived[said[i]][number].append(line)
        member = support.member(tile + "_1.xac")
        number = int.from_bytes(disc.read(member.offset + 76, 2), "big")
        cls.tied = {(said[i], said[v & 0xFFFF]) for i, _, values in no.aux_table(mmi[20:]) for v in values if v >> 16 & 0x7FFF == number}

    def houses_at(self, name: tuple, number: int, east: float, north: float) -> int:
        """How many roads with the number the record has within 300 m of a point."""
        return sum(sr.metres_off(line, self.at(east, north)) <= 300 for line in self.lived[name][number])

    def test_two_streets_of_one_name_in_two_villages(self):
        """The place that their houses name; each its own number 5."""
        self.assertEqual([n for n in self.names if n[0] == "KLEVU GATVE"], [("KLEVU GATVE", "GRUTAS"), ("KLEVU GATVE", "LATEZERIS")])
        for place, east, north in (("GRUTAS", -900, 0), ("LATEZERIS", 0, -5060)):
            name, line = ("KLEVU GATVE", place), (self.at(east, north), self.at(east + 300, north))
            self.assertEqual([set(l) for l in self.on[name]], [set(line)])
            self.assertEqual({n: [set(l) for l in ls] for n, ls in self.lived[name].items()}, {5: [set(line)]})

    def test_two_streets_whose_villages_the_disc_lacks(self):
        """Both are the town's by the streets around; both have a house 5."""
        self.assertEqual([n for n in self.names if n[0] == "BERZU GATVE"], [("BERZU GATVE", "GRUTAS"), ("BERZU GATVE", "VIECIUNAI")])
        self.assertEqual([sorted(self.lived["BERZU GATVE", p]) for p in ("GRUTAS", "VIECIUNAI")], [[5], [5, 7]])
        self.assertEqual(self.houses_at(("BERZU GATVE", "GRUTAS"), 5, -750, -1500), 1)
        self.assertEqual(self.houses_at(("BERZU GATVE", "VIECIUNAI"), 5, 150, -4180), 1)

    def test_a_number_that_the_disc_has(self):
        """The disc's VERTAMEDZIO GATVE has a number 5; the new street of the name has its own record."""
        mine = [n for n in self.names if n[0] == "VERTAMEDZIO GATVE" and n[1] != "VIECIUNAI"]
        self.assertEqual(len(mine), 1)
        self.assertEqual((list(self.lived[mine[0]]), self.houses_at(mine[0], 5, 2650, -2500)), ([5], 1))
        self.assertEqual(self.houses_at(("VERTAMEDZIO GATVE", "VIECIUNAI"), 5, 2650, -2500), 0)

    def test_a_renamed_street_has_both_names(self):
        new, old = ("EZERO GATVE", "VIECIUNAI"), ("ILGIO GATVE", "VIECIUNAI")
        kept = {frozenset(l) for l in self.old[old] if min(l[0][0], l[1][0]) > self.at(-800, 0)[0]}
        self.assertEqual(len(kept), 3)
        self.assertEqual({frozenset(l) for l in self.on[new]}, kept)
        self.assertLessEqual(kept, {frozenset(l) for l in self.on[old]})

    def test_houses_without_a_street(self):
        name = "MIZARAI", "VIECIUNAI"
        self.assertEqual([set(l) for l in self.on[name]], [{self.at(1300, -3200), self.at(1600, -3200)}])
        self.assertEqual((list(self.lived[name]), self.report["village_roads"]), ([3], 1))

    def test_houses_whose_street_has_no_road(self):
        """The road beside them has the street's name, as its only one or as one more."""
        for text, number, (east, north), own in (("NAUJAKURIU GATVE", 9, (-2500, -3200), False), ("TAKELIO GATVE", 15, (0, -4180), True)):
            (name,) = [n for n in self.names if n[0] == text]
            line = {self.at(east, north), self.at(east + 300, north)}
            self.assertEqual([set(l) for l in self.on[name]], [line], text)
            self.assertEqual({n: [set(l) for l in ls] for n, ls in self.lived[name].items()}, {number: [line]}, text)
            self.assertEqual(line in [set(l) for l in self.on["BERZU GATVE", "VIECIUNAI"]], own, text)
        self.assertEqual(self.report["roads_by_houses"], 2)

    def test_two_parts_of_a_record_with_one_number(self):
        """KRANTO GATVE of VIECIUNAI, two parts on the disc, 4.7 km apart: the disc has a 4 on the west one, OSM one on
        the east one, and a 22 on each. The west one, with fewer houses, goes on as KRANTO GATVE of LATEZERIS: it leaves
        the record for that one, with the disc's numbers that OSM lacks."""
        east, west = ("KRANTO GATVE", "VIECIUNAI"), ("KRANTO GATVE", "LATEZERIS")
        for number in (4, 22):
            self.assertEqual([self.houses_at(name, number, 4600, -5500) for name in (east, west)], [1, 0], number)
            self.assertEqual([self.houses_at(name, number, -100, -5500) for name in (east, west)], [0, 1], number)
        self.assertEqual([n for n in self.names if n[0] == "KRANTO GATVE"], [west, east])
        self.assertEqual(self.report["records_left"], 1)

    def test_numbers_of_the_disc_whose_road_is_gone(self):
        """They go to a road nearby, not to the rest of the street, 1.4 km away."""
        name = "ILGIO GATVE", "VIECIUNAI"
        for number in (1, 2, 3, 4):
            self.assertEqual((self.houses_at(name, number, -1040, -620), self.houses_at(name, number, 70, 350)), (1, 0), number)

    def test_what_the_records_say(self):
        """Bit 22: numbers in the tile, for every street; bit 23: a street that meets another, or is another as well."""
        from ntg1.name_order import CROSSES, HAS_NUMBERS
        self.assertEqual({n for n, b in self.bits.items() if b & HAS_NUMBERS}, {n for n, numbers in self.lived.items() if numbers})
        self.assertEqual({n: self.bits[n] & CROSSES for n in [("EZERO GATVE", "VIECIUNAI"), ("KLEVU GATVE", "LATEZERIS"), ("MIZARAI", "VIECIUNAI")]},
                         {("EZERO GATVE", "VIECIUNAI"): CROSSES, ("KLEVU GATVE", "LATEZERIS"): 0, ("MIZARAI", "VIECIUNAI"): 0})

    def test_the_two_records_of_a_street_through_two_places_name_each_other(self):
        a, b = ("ILGIO GATVE", "GRUTAS"), ("ILGIO GATVE", "VIECIUNAI")
        self.assertLessEqual({(a, b), (b, a)}, self.tied)


if __name__ == "__main__":
    unittest.main()
