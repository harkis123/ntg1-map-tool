"""House numbers from OSM (ntg1/osm_house_numbers.py)."""
from __future__ import annotations

import unittest
from struct import pack

from ntg1 import osm_house_numbers as ohn
from ntg1.core import Section
from ntg1.house_numeric_codec import NumberRange
from ntg1.housenumbers import HouseNumberDecoder


def _section(records: list, entries: int = 3) -> bytes:
    bounds = [0]
    for r in records:
        bounds.append(bounds[-1] + len(r))
    table = b"".join(b.to_bytes(3, "big") for b in bounds)
    p_off = (48 + len(table) + 3) & ~3
    body = b"".join(records)
    head = b"HAUSNUMMERN     " + pack(">IHH6I", 0, 5, 0, len(bounds), 48, len(table), entries, p_off, len(body))
    out = bytearray(head + table + bytes(p_off - 48 - len(table)) + body)
    out += bytes(-len(out) % 4)
    out[16:20] = (len(out) - 20).to_bytes(4, "big")
    return bytes(out)


class AddressTests(unittest.TestCase):
    def test_numbers_of_an_address(self):
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "12a"}), [12])
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "3;5, 7"}), [3, 5, 7])
        # Czech: conscription number / orientation number; the disc stores the second
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "1234/5", "addr:streetnumber": "5",
                                            "addr:conscriptionnumber": "1234"}), [5])
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "1234/5b", "addr:conscriptionnumber": "1234"}), [5])
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "88/3", "addr:country": "SK"}), [3])
        # elsewhere a slash is something else (Poland: building/flat)
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "12/3"}), [12])
        # a number only in the conscription register: that is the one on the house
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "417", "addr:conscriptionnumber": "417"}), [417])
        self.assertEqual(ohn.house_numbers({"addr:housenumber": "ev.12"}), [])
        kinds = [type(n) for n in ohn.house_numbers({"addr:housenumber": "12a; 14 ,16-1,18"})]
        self.assertEqual(kinds, [ohn.Lettered, int, ohn.Lettered, int])

    def test_village_addresses(self):
        from types import SimpleNamespace as NS
        osm = NS(nodes={1: (14.0, 50.0), 2: (14.001, 50.0), 3: (14.002, 50.0)},
                 node_tags={1: {"addr:street": "Hlavní", "addr:housenumber": "1234/5", "addr:streetnumber": "5",
                                "addr:conscriptionnumber": "1234"},
                            2: {"addr:place": "Lhota", "addr:housenumber": "17", "addr:conscriptionnumber": "17"},
                            3: {"amenity": "bench"}},
                 ways={})
        self.assertEqual([(s, n) for _, s, n in ohn.address_points(osm)], [("Hlavní", 5), ("Lhota", 17)])
        self.assertEqual([(s, n) for _, s, n in ohn.address_points(osm, places=False)], [("Hlavní", 5)])
        self.assertEqual([(s, n) for _, s, n in ohn.place_points(osm)], [("Lhota", 17)])

    def test_the_town_of_an_address(self):
        from types import SimpleNamespace as NS
        tags = [{"addr:street": "Liepų g.", "addr:city": "Kaunas", "addr:housenumber": "5;7"}, {"addr:street": "Liepų g.", "addr:housenumber": "9"},
                {"addr:place": "Mizarai", "addr:city": "Mizarai", "addr:housenumber": "3"}, {"addr:city": "Kaunas", "addr:housenumber": "1"},
                {"addr:street": "Næstvedvej", "addr:place": "Fensmark", "addr:city": "Næstved", "addr:housenumber": "2"}]
        osm = NS(nodes={k: (24.0, 54.0 + k / 1000) for k in range(5)}, node_tags=dict(enumerate(tags)), ways={})
        self.assertEqual([house[1:] for house in ohn.address_points(osm, towns=True)], [
            ("Liepų g.", 5, "Kaunas"), ("Liepų g.", 7, "Kaunas"), ("Liepų g.", 9, None), ("Mizarai", 3, "Mizarai"), ("Næstvedvej", 2, "Næstved")])
        self.assertEqual(ohn.address_points(osm), [house[:3] for house in ohn.address_points(osm, towns=True)])


class RuleTests(unittest.TestCase):
    def test_runs(self):
        self.assertEqual(ohn.runs({1, 3, 5, 9, 10}), [NumberRange(1, 10, 1)])
        self.assertEqual(ohn.runs({1, 3, 5, 9, 10}, {2, 7}), [NumberRange(1, 5, 2), NumberRange(9, 9), NumberRange(10, 10)])
        self.assertEqual(ohn.runs({1, 3, 5, 9}, {2, 4, 6, 8}), [NumberRange(1, 9, 2)])                  # 7 is no house
        self.assertEqual(ohn.runs(range(43, 88), {42, 88}), [NumberRange(43, 87, 1)])
        self.assertEqual(ohn.runs({4, 24, 46}), [NumberRange(4, 24, 2), NumberRange(46, 46)])           # GAP
        self.assertEqual(ohn.runs({2, 3, 6, 7}, {1, 4, 5, 8}), [NumberRange(2, 3, 1), NumberRange(6, 7, 1)])
        self.assertEqual(ohn.runs(()), [])
        # whatever the numbers, the ranges have all of them and none that is taken
        from random import Random
        rnd = Random(5)
        for _ in range(300):
            here = {rnd.randint(1, 60) for _ in range(rnd.randint(1, 25))}
            away = {rnd.randint(1, 60) for _ in range(rnd.randint(0, 25))} - here
            got = [n for r in ohn.runs(here, away) for n in range(r.first, r.last + 1, r.step)]
            self.assertTrue(here <= set(got) and not away & set(got) and len(got) == len(set(got)), (here, away))

    def test_link_groups_pair_sides(self):
        self.assertEqual(ohn.link_groups({1, 3}, {2, 4, 8}),
                         [(NumberRange(1, 3, 2), NumberRange(2, 8, 2))])
        self.assertEqual(ohn.link_groups({1, 3}, {2, 4, 8}, {1, 2, 3, 4, 6, 8}),
                         [(NumberRange(1, 3, 2), NumberRange(2, 4, 2)), (None, NumberRange(8, 8))])

    def test_ranges_run_along_the_link(self):
        """The unit puts the first number at the link's start, the last at its end, one alone at its middle."""
        up, down = {1: 0.1, 3: 0.4, 5: 0.9}, {1: 0.9, 3: 0.6, 5: 0.0}
        self.assertEqual(ohn.runs({1, 3, 5}, {2, 4}, up, 300.0), [NumberRange(1, 5, 2)])
        self.assertEqual(ohn.runs({1, 3, 5}, {2, 4}, down, 300.0), [NumberRange(5, 1, 2)])
        self.assertEqual(ohn.runs({1, 3, 5, 7}, {2}, down, 300.0), [NumberRange(7, 1, 2)])          # 7 is one of the disc's
        self.assertEqual(ohn.runs({4}, (), {4: 0.9}, 300.0), [NumberRange(4, 4)])
        # two houses at the middle of a long link are nearer to it than to its ends; on a short one it does not matter
        self.assertEqual(ohn.runs({1, 3}, {2}, {1: 0.45, 3: 0.6}, 300.0), [NumberRange(1, 1), NumberRange(3, 3)])
        self.assertEqual(ohn.runs({1, 3}, {2}, {1: 0.45, 3: 0.6}, 50.0), [NumberRange(1, 3, 2)])
        self.assertEqual(ohn.link_groups({1, 3}, {2, 4}, {1, 2, 3, 4}, {1: 0.9, 3: 0.1, 2: 0.1, 4: 0.9}, 200.0),
                         [(NumberRange(3, 1, 2), NumberRange(2, 4, 2))])

    def test_no_more_groups_on_a_link_than_the_disc_has(self):
        """Six pairs of neighbours, each pair at the middle: ranges after all."""
        here = {n + k for n in range(100, 700, 100) for k in (0, 2, 4)}
        along = {n: 0.5 + (n % 100) / 1000 for n in here}
        self.assertEqual(len(ohn.runs(here, (), along, 300.0)), 18)
        self.assertEqual(len(ohn.link_groups(here, set(), frozenset(here), along, 300.0)), 6)

    def test_place_side_and_duplicates(self):
        nodes = {"a": (0, 0), "b": (1000, 0)}
        links = {1: ("a", "b")}
        pts = [((500, 20), "X", 1), ((500, -20), "X", 2), ((500, 10), "X", 1), ((500, 20), "Y", 5)]
        along = {}
        found, unplaced = ohn.place(pts, nodes, links, {7: [1]}, lambda s: [7] if s == "X" else [], along=along)
        self.assertEqual((found, along), ({(7, 1): {"L": {1}, "R": {2}}}, {(7, 1): {1: 0.5, 2: 0.5}}))
        self.assertEqual([ohn._along(p, (0, 0), (1000, 0)) for p in ((-50, 9), (250, 9), (2000, 9))], [0.0, 0.25, 1.0])
        self.assertEqual(unplaced, 1)

    def test_a_plain_number_before_one_with_a_letter(self):
        nodes, links = {"a": (0, 0), "b": (1000, 0), "c": (2000, 0)}, {1: ("a", "b"), 2: ("b", "c")}
        five, five_a = ((400, 60), "X", 5), ((1600, 10), "X", ohn.Lettered(5))      # the house 5A is nearer to its road
        for houses in ([five, five_a], [five_a, five]):
            found, _ = ohn.place(houses, nodes, links, {7: [1, 2]}, lambda s: [7])
            self.assertEqual(found, {(7, 1): {"L": {5}, "R": set()}})
        found, _ = ohn.place([five_a], nodes, links, {7: [1, 2]}, lambda s: [7])
        self.assertEqual([type(n) for sides in found.values() for n in sides["L"]], [int])      # for the encoder
        self.assertEqual(list(found), [(7, 2)])

    def test_place_as_far_as_destination_entry(self):
        from ntg1.lit_update import JOIN_M
        self.assertEqual(ohn.MAX_M, JOIN_M)
        nodes = {"a": (1720000, 6120000), "b": (1721000, 6120000), "c": (1720000, 6120500)}
        links = {1: ("a", "b"), 2: ("a", "c")}
        # houses 295 and 305 m north of the road, and one 250 m off that is nearer to the other road of the name
        pts = [((1720500, 6120000 + round(m / 1.002)), "X", n) for m, n in ((295, 1), (305, 3), (-295, 2), (-305, 4))]
        found, unplaced = ohn.place(pts, nodes, links, {7: [1]}, lambda s: [7])
        self.assertEqual((found, unplaced), ({(7, 1): {"L": {1}, "R": {2}}}, 2))
        found, unplaced = ohn.place([((1720200, 6120250), "X", 5)], nodes, links, {7: [1], 8: [2]}, lambda s: [7, 8])
        self.assertEqual((found, unplaced), ({(8, 2): {"L": set(), "R": {5}}}, 0))

    def test_near_to_leaves_out_no_point_within_reach(self):
        """At every latitude of Europe, along a road and all around its ends, a street and a ferry line: a point within
        ``MAX_M`` may be near, one ten times as far beside it is not."""
        from math import cos, hypot, radians, sin
        for lat in (35.0, 54.7, 71.0):
            for x, y, east, north in ((1720000, round(lat / 0.000009), 900, 500), (-400123, round(lat / 0.000009), 61000, -83000),
                                      (1720000, round(lat / 0.000009), 0, 0), (400123, round(lat / 0.000009), -40, 25000)):
                mx, my, long = 111320 / 72000 * cos(radians(y * 0.000009)), 111320 * 0.000009, hypot(east, north) or 1
                near = ohn.near_to([((x, y), (x + round(east / mx), y + round(north / my))), ((x + 900000, y), (x + 900001, y))])
                spot = lambda along, off, turn: (x + round((east * along + off * cos(radians(turn))) / mx), y + round((north * along + off * sin(radians(turn))) / my))
                for along in [k / 40 for k in range(41)]:
                    for turn in range(0, 360, 30):
                        self.assertTrue(near(spot(along, ohn.MAX_M - 2, turn)), (lat, east, along, turn))
                    aside = -north / long, east / long          # square to the road
                    if long > 1:
                        self.assertFalse(near((x + round((east * along + 10 * ohn.MAX_M * aside[0]) / mx),
                                               y + round((north * along + 10 * ohn.MAX_M * aside[1]) / my))), (lat, east, along))
        self.assertFalse(ohn.near_to([])((0, 0)))

    def test_numbers_by_street(self):
        # number 5; an alias of the street before it; 1-9 odd on one side, 2-8 even on the other; nothing
        sec = _section([bytes([0x01, 5, 0x40, 0x10, 0x00]), b"\0\0", bytes([0xD3, 1, 9, 0x97, 0x40, 0, 0]), b""])
        self.assertEqual({k: n for k, n in ohn.numbers_by_street(sec).items() if n}, {0: {5}, 1: {5}, 2: set(range(1, 10))})

    def test_the_middle_of_the_link_decides_between_two_that_are_near(self):
        nodes = {"a": (0, 0), "b": (0, 4000), "c": (300, 0), "d": (2000, 0)}
        links = {1: ("a", "b"), 2: ("a", "c"), 3: ("c", "d")}       # a long link north, a short one and a long one east
        house = ((12, 12), "X", 1)                                  # at the corner, 12 m north of link 2, 18 m east of link 1
        for ids, want in (([1, 2], (2, "L")), ([1, 3], (1, "R"))):
            found, _ = ohn.place([house], nodes, links, {7: ids}, lambda s: [7])
            self.assertEqual(found, {(7, want[0]): {"L": {1} if want[1] == "L" else set(), "R": {1} if want[1] == "R" else set()}})
        # another street of the name is not taken for its middle, nor a link 40 m farther
        self.assertEqual(list(ohn.nearest_links([((3, 30), "X", 1)], nodes, links, {7: [1], 8: [2]}, lambda s: [7, 8], middle=True))[0][3], 7)
        self.assertEqual(list(ohn.nearest_links([((3, 45), "X", 1)], nodes, links, {7: [1, 2]}, lambda s: [7], middle=True))[0][1], 1)
        self.assertEqual(list(ohn.nearest_links([((3, 20), "X", 1)], nodes, links, {7: [1, 2]}, lambda s: [7]))[0][1], 1)

    def test_renew(self):
        # street 0: 1-9 odd left with 2-8 even right along two links, then 21; street 1: nothing; 2: alias of 0; 3: number 5
        rec0 = bytes([0xD3, 1, 9, 0x97, 0xC0, 0x10, 0x00, 0x18]) + bytes([0x01, 21, 0x40, 0x40, 0x00])
        sec = _section([rec0, b"", b"\0\0", bytes([0x01, 5, 0x40, 0x10, 0x00])])
        groups = lambda s: {i: [(g.left.numbers(), g.right.numbers(), g.chain) for g in gs] for i, gs in HouseNumberDecoder.decode(
            s, Section("HAUSNUMMERN", 0, len(s), 5, 0))["streets"].items() if gs}
        entries = lambda s: HouseNumberDecoder.decode(s, Section("HAUSNUMMERN", 0, len(s), 5, 0))["entries"]
        before = groups(sec)
        houses = {0: [({7, 9}, {8}, (1, 32)), ({3}, set(), (0, 24))], 1: [(set(), {4}, (0, 16))]}
        new, dropped = ohn.renew(sec, houses, lambda nid, chain: {3, 7, 8, 9})
        self.assertEqual(dropped, 0)
        after = groups(new)
        self.assertEqual([g[2] for g in after[0]], [[(0, 24)], [(1, 32)]] + [g[2] for g in before[0]])    # the houses first
        self.assertEqual((after[0][0][0], after[0][1][:2], after[0][2:]), ([3], ([7, 9], [8]), before[0]))
        self.assertEqual((after[1][0][1:], after[3]), (([4], [(0, 16)]), before[3]))
        self.assertEqual(entries(new) - entries(sec), 4)                                                # sides added
        # with every number of a group on the street it goes, the other stays
        new, dropped = ohn.renew(sec, houses, lambda nid, chain: set(range(1, 10)))
        self.assertEqual((dropped, groups(new)[0][2:]), (1, before[0][1:]))
        self.assertEqual(entries(new) - entries(sec), 2)
        self.assertEqual(ohn.renew(sec, {}, None), (sec, 0))

    def test_a_link_of_several_streets_has_no_more_groups_than_the_disc(self):
        """Houses at the middle of a long link are numbers alone; with those of a third street there they are 18
        groups on one link. The disc has 14 at most."""
        groups = lambda s: {i: [(g.left.numbers(), g.chain) for g in gs] for i, gs in HouseNumberDecoder.decode(
            s, Section("HAUSNUMMERN", 0, len(s), 5, 0))["streets"].items() if gs}
        six = set(range(1, 13, 2))
        item = lambda ref: (six, set(), ref, {n: 0.5 for n in six}, 300.0)
        sec = _section([b""] * 4, 0)
        new, _ = ohn.renew(sec, {0: [item((0, 8)), item((0, 16))], 1: [item((0, 8)), item((0, 16))]}, lambda nid, chain: set())
        self.assertEqual([len(g) for g in groups(new).values()], [12, 12])          # 12 on each link: as they were
        new, _ = ohn.renew(sec, {0: [item((0, 8)), item((0, 16))], 1: [item((0, 8)), item((0, 16))], 2: [item((0, 16))]},
                           lambda nid, chain: set())
        got = groups(new)
        self.assertEqual({nid: [len(n) for n, chain in g if chain == [(0, 8)]] for nid, g in got.items()}, {0: [1] * 6, 1: [1] * 6, 2: []})
        self.assertEqual({nid: [n for n, chain in g if chain == [(0, 16)]] for nid, g in got.items()}, {nid: [sorted(six)] for nid in range(3)})

    def test_a_crowded_link_gives_up_the_groups_of_the_disc_last(self):
        old = bytes([0x01, 99, 0x40, 0x10, 0x00])               # number 99 of the disc on the link (0, 16)
        chains = lambda s: [g.left.numbers() for gs in HouseNumberDecoder.decode(
            s, Section("HAUSNUMMERN", 0, len(s), 5, 0))["streets"].values() for g in gs]
        for streets, stays in ((13, True), (14, False)):
            sec = _section([old] + [b""] * streets, 1)
            new, dropped = ohn.renew(sec, {nid: [({nid + 1}, set(), (0, 16))] for nid in range(streets)}, lambda nid, chain: set())
            self.assertEqual(([99] in chains(new), dropped, len(chains(new))), (stays, int(not stays), 14))

    def test_the_least_groups_of_streets_without_a_house_go(self):
        """14 groups of the disc on the link (0, 16), of streets that OpenStreetMap has no house of, and one new one:
        the one with the fewest numbers goes, no other."""
        single, odd = lambda n: bytes([0x01, n, 0x40, 0x10, 0x00]), bytes([0x03, 1, 9, 0x40, 0x10, 0x00])        # 1-9 odd
        numbers = lambda s: {i: [g.left.numbers() for g in gs] for i, gs in HouseNumberDecoder.decode(
            s, Section("HAUSNUMMERN", 0, len(s), 5, 0))["streets"].items() if gs}
        sec = _section([odd] * 6 + [single(33)] + [odd] * 7 + [b""], 14)
        new, dropped = ohn.renew(sec, {14: [({5}, set(), (0, 16))]}, lambda nid, chain: set())
        got = numbers(new)
        self.assertEqual((dropped, sorted(got), got[14], got[0]), (1, [i for i in range(15) if i != 6], [[5]], [[1, 3, 5, 7, 9]]))
        same, dropped = ohn.renew(sec, {14: [({5}, set(), (0, 24))]}, lambda nid, chain: set())     # another link: all stay
        self.assertEqual((dropped, len(numbers(same))), (0, 15))

    def test_swap_sides(self):
        from ntg1.xac_refs import swap_sides
        # 1-9 odd left, right derived 2-8 (0x97) -> right 9-1 odd, left 8-2 even
        head = bytes([0xD3, 1, 9, 0x97])
        sec = _section([swap_sides(head) + bytes([0x40, 0, 0]), b""])
        g = HouseNumberDecoder.decode(sec, Section("HAUSNUMMERN", 0, len(sec), 5, 0))["streets"][0][0]
        self.assertEqual((g.left.numbers(), g.right.numbers()), ([8, 6, 4, 2], [9, 7, 5, 3, 1]))
        self.assertEqual(swap_sides(bytes([0x10, 4])), bytes([0x01, 4]))


if __name__ == "__main__":
    unittest.main()
