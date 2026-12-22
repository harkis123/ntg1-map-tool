"""Road numbers on the map: which shield letter a number gets, learnt from the original's
labels (ntg1/gdb_country.py; docs/GDB-LIT.md, "Road numbers"). No disc needed: the maps
here are a few tiles made up for the test."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from ntg1 import gdb_country as gc
from ntg1.gdb import FORM_POLYLINE, TILE_STRING_BASE, Element, TileEntry, parse_tile_strings
from ntg1.gdb_writer import encode_tile

ROAD, RAIL = 0x400002, 0x0C
SIZE = 1000                             # a tile's width and height


def a_map(clusters: list):
    """A stand-in for the map file, one layer: ``clusters`` = [[tile, ...], ...], a tile =
    [(label, attribute)], each a short line; tile k of the map begins at (k * SIZE, 0)."""
    data, entries = [], []
    for tiles in clusters:
        entries.append([])
        for labels in tiles:
            lines = [Element(0, FORM_POLYLINE, 0xFFFF, 0, TILE_STRING_BASE + i, attribute,
                             [(10, 10 + i, 0), (90, 10 + i, 0)], 0) for i, (_, attribute) in enumerate(labels)]
            data.append(encode_tile(lines, [t.encode("latin-1") for t, _ in labels], [], 12))
            entries[-1].append(TileEntry(len(data) - 1, 0, 0, 0, 12, len(data) - 1, len(data[-1])))
    layer = SimpleNamespace(shift=0, clusters=[SimpleNamespace(tile_count=len(e)) for e in entries])
    return SimpleNamespace(
        layer=lambda i: layer, clusters_in=lambda L, *box: range(len(entries)), cluster=lambda L, ci: (entries[ci], {}),
        read=lambda offset, size: data[offset], tile_origin=lambda L, e: (e.key * SIZE, 0),
        tile_bounds=lambda L, e: (e.key * SIZE, 0, (e.key + 1) * SIZE, SIZE)), (0, 0, len(data) * SIZE, SIZE)


def learnt(clusters: list, inside=lambda p: True) -> dict:
    gdb, box = a_map(clusters)
    return gc.shield_letters(gdb, box, SimpleNamespace(inside=inside))


def roads(*labels) -> list:
    return [(label, ROAD) for label in labels]


class KindTests(unittest.TestCase):
    def test_letters_or_the_number_of_digits(self):
        for number, kind in (("A13", "A"), ("E262", "E"), ("CR118", "CR"), ("A1(M)", "A"), ("141", "###"), ("5", "#"),
                             ("49A", "##"), ("2001", "####"), ("11390", "#####")):
            self.assertEqual(gc.number_kind(number), kind, number)
        for text in ("", "A", "NERIS", "1/18", "27A-003", "-1", "Р42", "141 AB"):       # the last "Р" is Cyrillic
            self.assertEqual(gc.number_kind(text), "", text)


class ShieldTests(unittest.TestCase):
    def test_numbers_without_letters_have_a_shield_of_their_own(self):
        # as Lithuania is on the original: E, A and three digits
        shields = learnt([[roads("º§141", "LAISVES GATVE~º§141", "¸§E85", "SODU GATVE"), roads("¹§A14", "º§102~º§103")]])
        self.assertEqual(shields, {"###": "º", "E": "¸", "A": "¹"})
        self.assertEqual(gc.road_numbers({"ref": "141"}, shields), [("º", "141")])
        self.assertEqual(gc.road_numbers({"ref": "A5"}, shields), [("¹", "A5")])
        self.assertEqual(gc.road_numbers({"ref": "E 85"}, shields), [("¸", "E85")])
        self.assertEqual(gc.road_numbers({"ref": "2001"}, shields), [])            # a kind the map does not show
        self.assertEqual(gc.road_numbers({"ref": "141;141"}, shields), [("º", "141")])
        self.assertEqual(gc.road_numbers({"name": "141"}, shields), [])
        self.assertEqual(gc.road_numbers({"ref": "141"}, {}), [])

    def test_the_number_of_digits_tells_the_shield_and_single_numbers_differ(self):
        # as Estonia is: main roads 1-9, 10 and 92, basic roads 12-95, others of three digits
        shields = learnt([[roads("µ§4", "µ§5", "¶§59", "¶§61"), roads("¶§76", "·§103", "µ§92")],
                          [roads("µ§92", "·§108", "TARTU MNT~µ§2", "¶§59")]])
        self.assertEqual(shields, {"#": "µ", "##": "¶", "###": "·", "92": "µ"})
        self.assertEqual([gc.road_numbers({"ref": n}, shields) for n in ("3", "13", "92", "141", "11390")],
                         [[("µ", "3")], [("¶", "13")], [("µ", "92")], [("·", "141")], []])

    def test_letters_without_a_number_are_no_number(self):
        # Denmark's ring roads: "O2" on the original, ref=O on some ways; the kinds' own names are keys too
        shields = learnt([[roads("ü§O2", "ü§O2", "¸§E45", "x§141")]])
        self.assertEqual(shields, {"O": "ü", "E": "¸", "###": "x"})
        self.assertEqual(gc.road_numbers({"ref": "O2"}, shields), [("ü", "O2")])
        for text in ("O", "o", "E", "###", "O;E", ";"):
            self.assertEqual(gc.road_numbers({"ref": text}, shields), [], text)
        self.assertEqual(gc.road_numbers({"ref": "O;141", "int_ref": "E"}, shields), [("x", "141")])

    def test_only_the_areas_own_roads_count(self):
        labels = [("º§141", ROAD), (" §16", ROAD), (" §16", ROAD), ("»§12", RAIL), ("PLAIN 7", ROAD)]
        self.assertEqual(learnt([[labels]]), {"###": "º", "##": " "})
        self.assertEqual(learnt([[labels]], inside=lambda p: p[1] not in (11, 12)), {"###": "º"})

    def test_the_most_frequent_letter(self):
        self.assertEqual(learnt([[roads("ü§35", "ü§3", "ü§603", " §7", "ü§6", "ü§105", "ü§7", "ü§7")]]),
                         {"##": "ü", "#": "ü", "###": "ü"})

    def test_the_same_for_any_number_of_jobs(self):
        # a tie: the letter met first stays first, also when the clusters are read apart
        clusters = [[roads("x§12", "y§13")], [roads("y§12", "x§14", "z§7")], [roads("y§15", "x§7", "x§16")]]
        gdb, box = a_map(clusters)
        area = SimpleNamespace(inside=lambda p: True)
        one = gc.shield_letters(gdb, box, area)

        def in_turn(some, spans, workers, **_):
            self.assertEqual(spans, [(0, 1), (1, 2), (2, 3)])
            return [some(span) for span in spans]
        from unittest import mock
        with mock.patch.object(gc, "TILES_A_JOB", 1), mock.patch("ntg1.memory.run_forked", in_turn):
            self.assertEqual(list(gc.shield_letters(gdb, box, area, workers=3).items()), list(one.items()))


class ERoadTests(unittest.TestCase):
    """OSM has the E numbers in ``int_ref`` beside the national number in ``ref``."""

    def test_where_the_original_writes_the_e_number_instead(self):
        # as Lithuania is: E85 along the A1 and the A15, A numbers only where there is no E road
        shields = learnt([[roads("º§141", "¸§E85", "KAUNO GATVE~¸§E85", "¸§E85"), roads("¹§A14", "º§102", "¸§E85", "¸§E67")]])
        self.assertEqual(shields, {"E": "¸", "###": "º", "A": "¹", "E85": "¸", "E67": "¸"})
        for tags, numbers in (({"ref": "A1", "int_ref": "E 85"}, [("¸", "E85")]), ({"ref": "A14"}, [("¹", "A14")]),
                              ({"ref": "A5;A16", "int_ref": "E 85;E 67"}, [("¸", "E85"), ("¸", "E67")]),
                              ({"ref": "2001", "int_ref": "E 67"}, [("¸", "E67")]), ({"int_ref": "E 85"}, [("¸", "E85")]),
                              ({"ref": "A5;E 67"}, [("¸", "E67")]), ({"ref": "A1", "int_ref": "AH6"}, [("¹", "A1")]),
                              # an E number the original does not have (Belgium's E46: its roads show "N89")
                              ({"ref": "A19", "int_ref": "E 46"}, [("¹", "A19")]), ({"int_ref": "E 46"}, [("¸", "E46")])):
            self.assertEqual(gc.road_numbers(tags, shields), numbers, tags)

    def test_where_it_does_not(self):
        # as Czechia is: E numbers only on the few pieces without a number of their own
        shields = learnt([[roads("ü§35", "ä§E442", "ü§35", "ü§35", "ö§D1", "ü§35")]])
        self.assertEqual(shields, {"##": "ü", "D": "ö", "E": "ä"})
        for tags, numbers in (({"ref": "35", "int_ref": "E 442"}, [("ü", "35")]), ({"int_ref": "E 442"}, [("ä", "E442")]),
                              ({"ref": "E 442;35"}, [("ü", "35")])):
            self.assertEqual(gc.road_numbers(tags, shields), numbers, tags)
        self.assertEqual(gc.road_numbers({"ref": "A1", "int_ref": "E 5"}, {"A": "N"}), [("N", "A1")])      # Great Britain

    def test_ways_with_one_ref_and_different_e_numbers(self):
        ways = [((9000 * k, 0), (9000 * k + 4000, 0), 1, (), {"highway": "trunk", "ref": "A1", **more})
                for k, more in enumerate(({"int_ref": "E 85"}, {}, {"int_ref": "E 67"}))]
        for made in (gc.segments, gc.packed_segments):
            segs = made(ways, {"E": "¸", "A": "¹", "E85": "¸", "E67": "¸"})
            self.assertEqual([s[6] for s in segs], [(("¸", "E85"),), (("¹", "A1"),), (("¸", "E67"),)])


class CountriesTests(unittest.TestCase):
    """Countries built together: each has the shields of its own original roads."""

    def test_each_country_has_its_own_shields(self):
        from unittest import mock
        from ntg1.osm_country import _Aside
        from ntg1.osm_tile import Sides
        # two countries' tiles side by side, as Lithuania and Estonia: both have a road 141, one writes E numbers
        gdb, _ = a_map([[roads("º§141", "º§102")], [roads("·§141", "·§103", "´§E20", "´§E20", "´§E20")]])
        own = lambda k: [(k * SIZE + x, 10 + i) for x in (10, 90) for i in range(5)]
        sides = {"ED722_LT00": Sides(own(0), own(1)), "ED722_EE00": Sides(own(1), own(0))}
        road = lambda k, word, **tags: ((k * SIZE, 0), (k * SIZE + 900, 0), word, (), {"highway": "primary", **tags})
        report = {"ED722_LT00": {"roads": [road(0, 1, ref="141", int_ref="E 67"), road(0, 3, ref="A9")]},
                  "ED722_EE00": {"roads": [road(1, 2, ref="141", int_ref="E 20"), road(1, 3, ref="141")]},
                  "country_tiles": {"LT": ["ED722_LT00"], "EE": ["ED722_EE00"]}, "sides": _Aside(sides)}
        self.addCleanup(report["sides"].close)
        with mock.patch.object(gc, "rebuild_area", lambda gdb, segs, area, box, **_: (list(segs), len(area.sides))):
            segs, areas = gc.gdb_for_tiles(gdb, report)
        self.assertEqual(areas, 2)
        self.assertEqual(report["map"]["shields"], {"LT": {"###": "º"}, "EE": {"E": "´", "E20": "´", "###": "·"}})
        self.assertEqual([s[6] for s in segs], [(("º", "141"),), (), (("´", "E20"),), (("·", "141"),)])
        self.assertEqual([s[2] for s in segs], [1, 3, 2, 3])        # the 141 of the one does not even the other's

    def test_one_area_as_before(self):
        from unittest import mock
        from ntg1.osm_tile import Sides
        gdb, _ = a_map([[roads("º§141")]])
        report = {"ED722_LT00": {"roads": [((0, 0), (900, 0), 1, (), {"highway": "primary", "ref": "141"})]},
                  "sides": {"ED722_LT00": Sides([(10, 10), (90, 10)], [])}}          # a group's report names no countries
        with mock.patch.object(gc, "rebuild_area", lambda gdb, segs, area, box, **_: list(segs)):
            self.assertEqual([s[6] for s in gc.gdb_for_tiles(gdb, report)], [(("º", "141"),)])


class LabelTests(unittest.TestCase):
    SHIELDS = {"###": "º", "E": "¸", "A": "¹"}

    def lines(self, tagged: list, layer: int) -> list:
        """The labels a layer gets for ways of two pieces: [(tags, class of each piece)]."""
        ways = [((0, 9000 * k), (4000, 9000 * k), cls[0], (), tags) for k, (tags, cls) in enumerate(tagged)]
        ways += [((4000, 9000 * k), (9000, 9000 * k), cls[1], (), tags) for k, (tags, cls) in enumerate(tagged)]
        plain = gc.layer_lines(gc.segments(ways, self.SHIELDS), layer, 3)
        self.assertEqual(list(gc.layer_lines(gc.packed_segments(ways, self.SHIELDS), layer, 3)), plain)
        return sorted((text or "", attribute & 0xFF, len(points)) for attribute, text, points, _ in plain)

    def test_a_number_of_digits_is_written_like_one_with_a_letter(self):
        tagged = [({"highway": "primary", "ref": "141", "name": "Laisvės gatvė"}, (2, 2)),
                  ({"highway": "secondary", "ref": "2001", "name": "Sodų gatvė"}, (2, 2)),
                  ({"highway": "trunk", "ref": "A5;130"}, (1, 1))]
        self.assertEqual([l[0] for l in self.lines(tagged, 0)], ["LAISVES GATVE~º§141", "SODU GATVE", "¹§A5"])
        self.assertEqual([l[0] for l in self.lines(tagged, 2)], ["", "¹§A5", "º§141"])

    def test_and_its_road_is_drawn_in_one_category(self):
        # a rebuilt piece of another class would be a gap on layer 2, which shows categories 0 to 2
        self.assertEqual(self.lines([({"highway": "primary", "ref": "141"}, (3, 2))], 2), [("º§141", 2, 2)])
        self.assertEqual(self.lines([({"highway": "secondary", "ref": "2001"}, (3, 2))], 2), [("", 2, 2)])

    def test_a_label_has_at_most_two_numbers_and_one_shield_letter(self):
        label = lambda name, ref: gc.label_text(name, gc.road_numbers({"ref": ref}, self.SHIELDS))
        self.assertEqual(label(None, "102;103;104"), "º§102~º§103")
        self.assertEqual(label("KAUNO GATVE", "A5;130;A16;A7"), "KAUNO GATVE~¹§A5~¹§A16")
        self.assertEqual(label("KAUNO GATVE", "2001"), "KAUNO GATVE")
        self.assertIsNone(label(None, "2001"))


class ClusterTests(unittest.TestCase):
    """A cluster whose token dictionary has taken a byte the new labels need."""

    def test_a_label_as_the_cluster_can_hold_it(self):
        taken = lambda letters: {ord(c): b"GATVE" for c in letters}
        for letters, text, held in (
                ("", "KAUNO GATVE~¹§A1", "KAUNO GATVE~¹§A1"),
                ("¹", "KAUNO GATVE~¹§A1", "KAUNO GATVE~ §A1"),             # not "1§A1": another country's shield
                ("º", "¹§A1", "¹§A1"),
                ("º", "º§102~º§103", " §102~ §103"),
                ("~", "º§102~º§103", "º§102"),                              # one part needs no "~"
                ("~", "KAUNO GATVE~º§102", "KAUNO GATVE"),
                ("~", "º§102", "º§102"),
                ("§", "KAUNO GATVE~º§102", "KAUNO GATVE"),
                ("§", "º§102", None),
                ("º ", "º§102", None),
                ("5", "e§E45", None),                                       # not "E4", another road
                ("5", "GATVE~e§E45~e§E4", "GATVE~e§E4"),
                ("º~", "º§102~º§103", " §102")):
            self.assertEqual(gc.writable_label(text, taken(letters)), held, (letters, text))

    def test_the_tile_holds_no_shield_that_nobody_asked_for(self):
        labels = ["KAUNO GATVE~¹§A1", "¹§A1", "º§141", "º§102~º§103", "LAISVES GATVE~º§141", "SODU GATVE", None]
        new = [(gc.base_attribute(2, False, False), t, [(0, i, 0), (50, i, 0)], False, 50.0) for i, t in enumerate(labels)]
        # tokens on the bytes the original's labels of this cluster did without
        for bytes_taken in ("", "¹", "º", "¹º", "o¹º", "§", "~", "~º"):
            dictionary = {ord(c): t for c, t in zip(bytes_taken, (b"GATVE", b"KAUNO ", b"IS"))}
            data, count = gc._assemble(gc._Content(new=new), [], dictionary, 12)
            self.assertEqual(count, len(labels))
            texts = parse_tile_strings(data, dictionary)
            self.assertIn("SODU GATVE", texts)
            numbers = [p for t in texts for p in t.split("~") if "§" in p]
            self.assertEqual({p[0] for p in numbers} - {" "}, set() if "§" in bytes_taken else {"¹", "º"} - set(bytes_taken))
            self.assertEqual(" " in {p[0] for p in numbers}, bool({"¹", "º"} & set(bytes_taken)))
            self.assertLessEqual({p[1:] for p in numbers}, {"§A1", "§141", "§102", "§103"})


if __name__ == "__main__":
    unittest.main()
