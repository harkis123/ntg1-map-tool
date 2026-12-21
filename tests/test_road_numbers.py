"""Road numbers on the map: which shield letter a number gets, learnt from the original's
labels (ntg1/gdb_country.py; docs/GDB-LIT.md, "Road numbers"). No disc needed: the maps
here are a few tiles made up for the test."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from ntg1 import gdb_country as gc
from ntg1.gdb import FORM_POLYLINE, TILE_STRING_BASE, Element, TileEntry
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
        self.assertEqual(gc.road_numbers({"ref": "A5;130"}, shields), [("¹", "A5"), ("º", "130")])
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
        self.assertEqual([l[0] for l in self.lines(tagged, 0)], ["LAISVES GATVE~º§141", "SODU GATVE", "¹§A5~º§130"])
        self.assertEqual([l[0] for l in self.lines(tagged, 2)], ["", "¹§A5~º§130", "º§141"])

    def test_and_its_road_is_drawn_in_one_category(self):
        # a rebuilt piece of another class would be a gap on layer 2, which shows categories 0 to 2
        self.assertEqual(self.lines([({"highway": "primary", "ref": "141"}, (3, 2))], 2), [("º§141", 2, 2)])
        self.assertEqual(self.lines([({"highway": "secondary", "ref": "2001"}, (3, 2))], 2), [("", 2, 2)])


if __name__ == "__main__":
    unittest.main()
