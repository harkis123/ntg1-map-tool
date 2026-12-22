"""Settlements entered in destination entry (``ntg1/lit_places.py``)."""
from __future__ import annotations

import os
import pickle
import random
import unittest
from collections import Counter
from unittest import mock

from ntg1 import lit_places as lp
from ntg1 import lit_update as lu
from ntg1.lit import LitError
from ntg1.lit_records import Field, Record, Ref
from ntg1.model import native
from tests.test_lit_lists import page, session


def words(prefix: str, count: int) -> list:
    """``count`` names that start with ``prefix`` and have different next letters."""
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    return [prefix + letters[k % 26] + letters[k // 26] for k in range(count)]


class LayoutTests(unittest.TestCase):
    def test_one_page(self):
        self.assertEqual(lp.layout(["A", "B"]), [("page", 0, 2)])
        self.assertEqual(len(lp.layout(sorted(words("K", 50)))), 1)

    def test_pages_by_letter(self):
        """The start of Lithuania's own town list: 13 names of AD, AG and AK together, 19 of
        AL, one of AM by itself between two larger letters, 15 of AN, three small ones."""
        few = ["AD1", "AD2", "AG1", "AG2"] + ["AK%d" % k for k in range(9)]     # 13 names of small letters
        names = few + ["AL%02d" % k for k in range(19)] + ["AM"] + ["AN%02d" % k for k in range(15)] + ["AP", "AR", "AS"]
        names += ["B"]
        self.assertEqual(lp.layout(names), [
            ("index", "", 0, 52), ("index", "A", 0, 51), ("page", 0, 13), ("page", 13, 32), ("page", 32, 33),
            ("page", 33, 48), ("page", 48, 51), ("page", 51, 52)])

    def test_an_index_takes_all_that_its_names_share(self):
        names = ["KALNAS"] + ["KELMIJOS %02d" % k for k in range(60)] + ["LAUKAS"]
        plan = lp.layout(names)
        self.assertEqual([p[1] for p in plan if p[0] == "index"], ["", "K", "KELMIJOS "])

    def test_every_name_once_and_no_letter_on_two_pages(self):
        rnd = random.Random(7)
        for size in (51, 400, 3000):
            names = sorted({"".join(rnd.choice("AEIKLNS") for _ in range(rnd.randint(1, 7))) for _ in range(size)})
            plan = lp.layout(names)
            if len(names) <= lp.FULL:
                continue
            pages = [p[1:] for p in plan if p[0] == "page"]
            self.assertEqual([k for a, z in pages for k in range(a, z)], list(range(len(names))))
            self.assertLessEqual(max(z - a for a, z in pages), lp.FULL)
            for _, prefix, lo, hi in (p for p in plan if p[0] == "index"):
                self.assertTrue(hi - lo > lp.FULL and all(n.startswith(prefix) for n in names[lo:hi]))
                for c in {n[len(prefix):len(prefix) + 1] for n in names[lo:hi]}:
                    of = [k for k in range(lo, hi) if names[k][len(prefix):len(prefix) + 1] == c]
                    if len(of) <= lp.FULL:
                        self.assertEqual(len({a for a, z in pages if a <= of[-1] and of[0] < z}), 1)


class PartTests(unittest.TestCase):
    """A street 3 km long with a record in the tile for each of two places."""
    STREET = {"crossing": {"a", "b"}, "segments": [((0, 0), (0, 1000)), ((0, 1000), (0, 2000)), ((0, 2000), (0, 3000))],
              "records": [4, 4, 9], "crosses": {4: {"a"}, 9: {"b"}}}

    def test_what_stands_at_a_point(self):
        parts = lp._Parts(self.STREET)
        self.assertEqual([parts.crossing((50, y)) for y in (-300, 1900, 2100, 9000)], [{"a"}, {"a"}, {"b"}, {"b"}])
        whole = lp._Parts({k: self.STREET[k] for k in ("crossing", "segments")})        # its records are not known
        self.assertEqual((whole.crossing((50, 0)), whole.home((50, 0), [((0, 2900), 1)])), ({"a", "b"}, None))

    def test_a_record_stands_where_its_houses_are(self):
        parts = lp._Parts(self.STREET)
        there = [((30, y), n) for n, y in enumerate((2300, 2500, 2900), 1)]
        self.assertEqual(parts.home((10, 1500), there), (0, 2000))              # beside houses of the other place: to its own part
        self.assertIsNone(parts.home((10, 2600), there))
        self.assertIsNone(parts.home((10, 1500), there + [((30, 200), 4)]))     # one of its houses is on this part
        self.assertIsNone(parts.home((10, 1500), []))
        one = lp._Parts(dict(self.STREET, records=[4, 4, 4], crosses={4: {"a", "b"}}))
        self.assertIsNone(one.home((10, 1500), there))


class RangeTests(unittest.TestCase):
    """The ranges of a street record's house numbers (a unit of y is a metre here)."""

    def test_a_range_stays_near_its_first_house(self):
        houses = {n: (0, y) for n, y in ((1, 0), (3, 30), (5, 55), (7, 90), (9, 120), (13, 130), (2, 10), (4, 500))}
        self.assertEqual(lp.short_ranges(houses, []), [(2, 2, 2), (4, 4, 2), (1, 5, 2), (7, 9, 2), (13, 13, 2)])

    def test_numbers_that_no_house_has(self):
        """They keep the disc's ranges; one that two of its ranges have is in the first."""
        self.assertEqual(lp.short_ranges({3: (0, 0), 9: (0, 0)}, [(1, 11, 2), (20, 23, 1), (5, 13, 2)]),
                         [(3, 3, 2), (9, 9, 2), (1, 1, 2), (5, 7, 2), (11, 11, 2), (20, 23, 1), (13, 13, 2)])

    def test_no_more_of_them_than_the_original_has(self):
        houses = {2 * k + 1: (0, 100 * k) for k in range(300)}
        ranges = lp.short_ranges(houses, [(2, 40, 2)])
        self.assertLessEqual(sum(1 if a == b else 2 for a, b, _ in ranges), lp.MOST_ITEMS)
        self.assertEqual({n for a, b, step in ranges for n in range(a, b + 1, step)}, set(houses) | set(range(2, 41, 2)))

    def test_as_they_are_written(self):
        from ntg1.lit_country import range_struct
        from ntg1.lit_records import house_numbers
        read = house_numbers(range_struct([(20, 23, 1), (1, 5, 2), (8, 8, 2), (2, 6, 2)]))
        self.assertEqual([(a, b, step if a != b else 0) for a, b, step in read], [(1, 5, 2), (2, 6, 2), (8, 8, 0), (20, 23, 1)])


class ExtractTests(unittest.TestCase):
    def test_area(self):
        ring = [(0, 0), (4000, 0), (4000, 3000), (2000, 1000), (0, 3000), (0, 0)]       # a notch from above
        area = lp.Area(list(zip(ring, ring[1:])))
        self.assertIn((500, 500), area)
        self.assertIn((3900, 2500), area)
        self.assertNotIn((2000, 2500), area)
        self.assertNotIn((5000, 500), area)

    def test_names_as_the_disc_spells_them(self):
        self.assertEqual(lp.disc_name("Šiaulių kaimiškoji sen."), "SIAULIU KAIMISKOJI SEN.")
        self.assertEqual(lp.disc_name("Dauparai-Kvietiniai"), "DAUPARAI-KVIETINIAI")
        self.assertEqual(lp.disc_name("Ąžuolynė (Vilkija)"), "AZUOLYNE VILKIJA")

    def test_an_open_border_is_no_area(self):
        nodes = {1: (24.0, 55.0), 2: (24.1, 55.0), 3: (24.1, 55.1)}
        closed = ({}, [("way", 7, "outer"), ("way", 8, "outer")])
        ways = {7: ({}, [1, 2, 3]), 8: ({}, [3, 1])}
        self.assertIn(native(24.08, 55.02), lp._boundary(closed, ways, nodes))
        self.assertIsNone(lp._boundary(closed, {7: ways[7]}, nodes))                    # a line the extract cut off
        self.assertIsNone(lp._boundary(({}, [("way", 7, "outer")]), ways, nodes))       # not closed

    def test_an_address_belongs_to_the_nearest_settlement_of_its_name(self):
        a, b = lp.Settlement("GUDELIAI", (0, 0), 3, 90), lp.Settlement("GUDELIAI", (20000, 0), 3, 10)
        atlas = lp.Atlas([a, b], [])
        at = lambda x, **tags: ((x / 72000, 0.0), dict(tags))
        homes = lp.Homes(atlas, [
            at(19000, **{"addr:city": "Gudeliai", "addr:street": "Liepų g.", "addr:housenumber": "5"}),
            at(100, **{"addr:place": "Gudeliai", "addr:housenumber": "12A", "addr:postcode": "69205"}),
            at(100, **{"addr:city": "Kaunas", "addr:street": "Liepų g.", "addr:housenumber": "7"})])
        self.assertEqual((list(homes.number), list(homes.home)), ([5, 7], [1, -1]))
        self.assertEqual([n for _, n in a.numbers], [12])
        self.assertEqual(a.codes, Counter({"69205": 1}))

        self.assertEqual((homes.unknown, homes.lone), ({1: "KAUNAS"}, []))

    def test_a_namesake_in_the_area_of_the_address_goes_before_a_nearer_one(self):
        """Alytus: 433 houses of the city are nearer to the village of that name, which lies
        in another municipality."""
        box = lambda x0, x1: lp.Area([((a, b), (c, d)) for (a, b), (c, d) in zip(
            [(x0, -9000), (x1, -9000), (x1, 9000), (x0, 9000)], [(x1, -9000), (x1, 9000), (x0, 9000), (x0, -9000)])])
        city, village = lp.Settlement("ALYTUS", (0, 0), 5, 50000), lp.Settlement("ALYTUS", (6000, 0), 3, 400)
        atlas = lp.Atlas([city, village], [[("", box(-9000, 4000)), ("", box(4000, 9000))]])
        self.assertEqual([atlas.settlement_of("ALYTUS", (x, 0)) for x in (100, 3900, 4100)], [0, 0, 1])
        self.assertEqual(atlas.settlement_of("ALYTUS", (15000, 0)), 0)                  # in no area: the nearest there is

    def test_how_far_a_settlement_reaches(self):
        """A village 8 km, a town 12 km and all of its municipality (Palanga: 17 km)."""
        ring = [(-30000, -9000), (30000, -9000), (30000, 9000), (-30000, 9000), (-30000, -9000)]
        town, village = lp.Settlement("PALANGA", (0, 0), 4, 15000), lp.Settlement("KLAMPIAI", (0, 0), 3, 50)
        atlas = lp.Atlas([town, village], [[("", lp.Area(list(zip(ring, ring[1:]))))]])
        self.assertEqual([atlas.settlement_of("PALANGA", (x, 0)) for x in (7000, 20000, 40000)], [0, 0, None])
        self.assertEqual([atlas.settlement_of("KLAMPIAI", (x, 0)) for x in (4000, 20000)], [1, None])

    @staticmethod
    def _town_with_quarters(name: str, *quarters):
        """(its settlements, ``Atlas.apart``, its municipality) of a town at (0, 0) in
        ``APART`` with ``quarters`` = (name, metres north of it)."""
        ring = [(-9000, -40000), (9000, -40000), (9000, 40000), (-9000, 40000), (-9000, -40000)]
        area, settlements = lp.Area(list(zip(ring, ring[1:]))), [lp.Settlement(name, (0, 0), 4, 15000),
                                                                 lp.Settlement("MILDA", (0, 5200), 3, 50)]
        apart = lp._quarters(settlements, [lp.Settlement(q, (0, y), 0, 0) for q, y in quarters], lp.APART["LT"], [area])
        return settlements, apart, area

    @staticmethod
    def _addresses(town: str, *houses) -> list:
        """The raw addresses of ``houses`` = (street, metres north of the town, number)."""
        return [((0.0, y * 0.000009), {"addr:city": town, "addr:street": street, "addr:housenumber": str(n)})
                for street, y, n in houses]

    def test_quarters_that_are_entered(self):
        """Not one at the town's node, nor beside the settlement of its name; that of the name in
        another municipality (90 km) is none of the town's places."""
        found, apart, _ = self._town_with_quarters("PALANGA", ("SVENTOJI", 10000), ("CENTRAS", 900), ("MILDA", 5000),
                                                   ("KUNIGISKIAI", 2900), ("SVENTOJI", 90000))
        self.assertEqual([(st.name, st.point[1], st.rank) for st in found[2:]],
                         [("SVENTOJI", 10000, 3), ("KUNIGISKIAI", 2900, 0), ("SVENTOJI", 90000, 0)])
        self.assertEqual(apart, {0: (4500.0, [2])})
        self.assertEqual(sorted(lp.Atlas(found, [], apart).by_name), ["MILDA", "PALANGA", "SVENTOJI"])

    def test_streets_of_a_quarter_whose_addresses_name_the_town(self):
        """The street is one place's, that of most of its houses: one of JUROS is nearer to
        the town."""
        found, apart, area = self._town_with_quarters("PALANGA", ("SVENTOJI", 10000), ("KUNIGISKIAI", 2900))
        homes = lp.Homes(lp.Atlas(found, [[("", area)]], apart), self._addresses(
            "Palanga", ("Jūros g.", 9500, 1), ("Jūros g.", 10200, 2), ("Jūros g.", 4900, 3), ("Vytauto g.", 200, 4),
            ("Pušų g.", 3000, 5), ("Liepojos pl.", 5400, 6)))
        self.assertEqual((list(homes.number), list(homes.home)), ([1, 2, 3, 4, 5, 6], [2, 2, 2, 0, 0, 0]))

    def test_a_town_that_is_only_its_quarters_has_their_streets_too(self):
        found, apart, area = self._town_with_quarters("NERINGA", ("NIDA", -600), ("JUODKRANTE", 27000))
        homes = lp.Homes(lp.Atlas(found, [[("", area)]], apart), self._addresses(
            "Neringa", ("Taikos g.", -900, 5), ("L. Rėzos g.", 27100, 7), ("Smiltynės pl.", 12000, 9)))
        self.assertEqual((list(homes.number), list(homes.home)), ([5, 7, 9, 5, 7], [0, 0, 0, 2, 3]))
        self.assertEqual([name for _, name, _ in homes.points][3:], ["Taikos g.", "L. Rėzos g."])
        self.assertEqual([k for _, _, k in homes.points], [0, 1, 2, 3, 4])

    def test_whose_houses_stand_beside_a_road(self):
        near, far = lp.Settlement("A", (0, 0), 3, 9), lp.Settlement("B", (9000, 0), 3, 9)
        near.numbers = [((500, 60), 1), ((800, -70), 2), ((500, 400), 3)]
        homes = lp.Homes(lp.Atlas([near, far], []))
        for k, (x, i) in enumerate(((700, 1), (5000, 1), (650, -1))):                   # houses with a street, one of nobody
            homes.points.add((x, 90), "X", k)
            homes.number.append(k + 1)
            homes.home.append(i)
        houses = lp._Houses(homes, [near, far])
        self.assertEqual(houses.beside([((0, 0), (1000, 0))], 150.0), Counter({0: 2, 1: 1}))
        self.assertEqual(houses.beside([((0, 0), (1000, 0))], 500.0), Counter({0: 3, 1: 1}))
        self.assertEqual(houses.beside([((20000, 0), (20000, 9))], 500.0), Counter())

    def test_houses_that_stand_apart(self):
        houses = [((x, 0), n) for n, x in enumerate((0, 1400, 2900, 9000, 9100), 1)]
        self.assertEqual([[n for _, n in some] for some in lp._groups(houses)], [[1, 2, 3], [4, 5]])
        self.assertEqual(lp._middle(houses[3:]), (9050, 0))

    def test_countries(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NTG1_PLACES", None)
            self.assertTrue(lp.wanted("LT"))
            self.assertFalse(lp.wanted("CZ"))
            os.environ["NTG1_PLACES"] = ""
            self.assertFalse(lp.wanted("LT"))
            os.environ["NTG1_PLACES"] = "LT,LV"                                         # not left out without a word
            with self.assertRaisesRegex(LitError, "LV"):
                lp.wanted("LT")


class BookTests(unittest.TestCase):
    """Lists written again in a session made by hand."""

    def book(self, records: list) -> lp.Book:
        with mock.patch.object(lp, "Session", lambda lit, first, last: session(records)):
            return lp.Book(None, 5, 5)

    def test_a_list_grows_from_a_page_to_an_index(self):
        old = page(["BALTAI", "KELIAI", "SODAI"], 1)
        b = self.book([Record(lu.TOWN, [Field(57, 0, 1), Field(54, 7, Ref(5, 1))]), old])
        s, items = b.s, list(old.items)
        lst = lu.PagedList(s, Ref(5, 1))
        entries = [(text, item, None) for text, _, item in lst.entries()]
        for text in words("KA", 60):
            entries.append((text, lp.Stage._item(Ref(9, 9)), None))
        entries.sort(key=lambda e: s.key(e[0]))
        records = b.relist(lu.PAGE, lu._To(b.run[0]), entries, lst)
        self.assertEqual([r.type for r in records[:2]], [lu.INDEX, lu.PAGE])
        self.assertIn(old, records)                                         # the old page stays, under the index
        self.assertEqual(old.get(56), 0)
        self.assertEqual([len(r.items) for r in records if r.type == lu.PAGE][0], 1)
        for item, name in zip(items, ("BALTAI", "KELIAI", "SODAI")):        # an old item is the same item, on its page
            on = s.holder[id(item)]
            self.assertEqual(s.page_raws(on)[[x is item for x in on.items].index(True)], name.encode())
        b.replace([old], records)
        run = b.order()
        self.assertEqual(run[1:], records)
        # read back as a list: it follows the rule
        s.blocks[5].records[:] = run + s.blocks[5].records[-1:]
        for r in run:
            s.where[id(r)] = lp.NEW
        s.blocks[lp.NEW].records = s.blocks[5].records
        again = lu.PagedList(s, lu._To(records[0]))
        self.assertTrue(again.index_matches() and again.simple())
        self.assertEqual([e[0] for e in again.entries()], [e[0] for e in entries])

    def test_new_records_follow_what_they_were_put_after(self):
        a, z = page(["A"], 1), page(["Z"], 1)
        b = self.book([a, z])
        new = [b.make(lp.CENTRE, [(533, 0, k)]) for k in range(3)]
        b.after[id(a)] += new[:2]
        b.after[id(new[0])].append(new[2])
        self.assertEqual(b.order(), [a, new[0], new[2], new[1], z])
        b.after[id(Record(lp.CENTRE))].append(new[0])
        with self.assertRaises(LitError):
            b.order()

    def test_what_follows_a_list_follows_the_list_in_its_place(self):
        """A commune's last record may be a list that is written again with more pages: the
        old page is then not the last one any more."""
        old, more, z = page(["A"], 1), page(["B"]), page(["Z"], 1)
        b = self.book([Record(lu.TOWN, [Field(57, 0, 1)]), old, z])
        b.replace([old], [old, more])
        family = [b.make(lp.CENTRE, [(533, 0, 1)])]
        b.follow(old, family)
        self.assertEqual(b.order()[1:], [old, more] + family + [z])

    def test_fields_go_where_the_schema_has_them(self):
        t = Record(lu.TOWN, [Field(57, 0, 0), Field(102, 0, Ref(5, 0)), Field(62, 0, (1, 1)), Field(533, 0, 7),
                             Field(54, 16, lp.NO_REF)])
        b = self.book([t])
        b.put(t, 34, 0, (1, 1), lp.TOWN_FIELDS)
        b.put(t, 54, 6, Ref(5, 0), lp.TOWN_FIELDS)
        self.assertEqual([(f.id, f.sub) for f in t.fields], [(57, 0), (102, 0), (34, 0), (62, 0), (533, 0), (54, 6), (54, 16)])


LIT = "ED722a.LIT"


def disc_lit() -> tuple:
    """(the disc's LIT, its reverse index)"""
    from tests.support import member, member_range, require_iso
    from tests.test_lit_move import DIRECTORY_END
    from ntg1.lit import LitFile
    from ntg1.lit_country import default_index_cache
    require_iso()
    head = member_range(LIT, 0, DIRECTORY_END)

    def read(off, n):
        return head[off:off + n] if off + n <= len(head) else member_range(LIT, off, n)
    lit = LitFile(read, member(LIT).size)
    cache = default_index_cache(lit)
    if not os.path.exists(cache):
        raise unittest.SkipTest("the LIT's reverse index is not cached (lit_country.incoming_index)")
    with open(cache, "rb") as f:
        return lit, pickle.load(f)


class DiscTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lit, cls.incoming = disc_lit()

    def test_the_original_follows_the_rule(self):
        """Every list of Latvia's places and streets, and of Luxembourg's but one with Ü."""
        for code, other in (("LV", 0), ("LU", 1)):
            b = lp.Book(self.lit, *lu.country_blocks(self.lit, code))
            lists = [lu.PagedList(b.s, r.get(54, sub)) for r in b.run if r.type in (2, lu.TOWN)
                     for sub in (4, 6, 7) if r.get(54, sub)]
            self.assertGreater(len(lists), 200)
            self.assertEqual(sum(1 for lst in lists if not b.laid_out(lst)), other)
            self.assertEqual(sum(1 for lst in lists if not lst.index_matches()), 0)

    def test_settlements_in_latvia(self):
        """Made-up settlements between Latvia's places: two of one new name, one named
        like a place of the disc 20 km away, one that the disc has, one with village
        addresses and one with a street of its own."""
        first, last = lu.country_blocks(self.lit, "LV")
        stage = lp.Stage(self.lit, first, last, lp.Atlas([], []), None, Counter())
        named = sorted((t for t in stage.towns.values() if t.spot and t is not t.commune and len(t.texts) == 1
                        and len(stage.names[t.name].places) == 1), key=lambda t: t.name)
        here, there = named[0], max(named, key=lambda t: lp.distance_m(t.spot, named[0].spot))
        at = lambda t, dx, dy: (t.spot[0] + dx, t.spot[1] + dy)
        items = [lp.Settlement("NAUJASODIS", at(here, 300, 0), 3, 40), lp.Settlement("NAUJASODIS", at(there, 0, 300), 3, 9),
                 lp.Settlement(here.name, at(there, 500, 500), 2, 5), lp.Settlement(here.name, at(here, 20, 20), 3, 70),
                 lp.Settlement("ZEMOJI", at(here, -400, 90), 3, 12)]
        items[4].numbers = [(items[4].point, n) for n in (1, 3, 4)]
        atlas = lp.Atlas(items, [])
        homes = lp.Homes(atlas)
        a = items[0].point
        homes.points.add(a, "Beržų gatvė", 0)
        homes.number.append(8)
        homes.home.append(0)
        incoming = dict(self.incoming)
        blocks, (a, z), stats = lp.enter(self.lit, first, last, (atlas, homes), incoming, (lu.Roads(), None))
        self.assertEqual((stats["added"], stats["on_the_disc"], stats["streets_added"]), (4, 1, 2))
        self.assertEqual(stats["places"]["settlements_found"], 5)
        self.assertEqual(stats["places"]["settlements_within_100_m"], 5)
        self.assertEqual(stats["places"]["places"], 834 + 4)
        spots = [here.spot if st is items[3] else st.point for st in items]      # for the names on the map
        self.assertEqual([st.spot for st in items], spots)
        after = lu.Patched(self.lit, blocks)
        self.assertEqual(lu.country_blocks(after, "LV"), (a, z))
        s = lu.Session(after, a, z)
        towns = lu.PagedList(s, s.blocks[a].records[0].get(54, 4))
        found = {text: item for text, _, item in towns.entries()}
        both = lu.PagedList(s, found["NAUJASODIS"][-1].value)               # two places: told apart by their communes
        self.assertEqual(sorted(t for t, _, _ in both.entries()), sorted({here.commune.name, there.commune.name}))
        village = s.hit(found["ZEMOJI"][-1].value)[0]
        streets = lu.PagedList(s, village.get(54, 7))
        self.assertEqual([t for t, _, _ in streets.entries()], ["ZEMOJI"])  # its houses are a street of its name
        record = s.hit(streets.pages[0].items[0][-1].value)[0]
        self.assertEqual(lu._numbers(record), {1, 3, 4})

    def test_a_box_holds_what_its_place_has(self):
        """``lit_update`` leaves a box as it is where its block's grid does not reach."""
        stage = lp.Stage(self.lit, *lu.country_blocks(self.lit, "LV"), lp.Atlas([], []), None, Counter())
        t = stage.communes[0]
        low, high = stage._box(t)
        stage._hold(t, [low, high])
        self.assertEqual(stage._box(t), (low, high))
        stage._hold(t, [(high[0] + 500, low[1] - 500)])
        self.assertEqual(stage._box(t), ((low[0], low[1] - 500), (high[0] + 500, high[1])))


def road(name: str, *points) -> list:
    """The built roads from point to point."""
    return [(a, b, 0, (), {"name": name, "highway": "residential"} if name else {}) for a, b in zip(points, points[1:])]


class StreetTests(unittest.TestCase):
    """Made-up villages with streets and houses around some streets of the disc in Latvia:
    NERETAS IELA, that no locality has; MIERA IELA, which the set of its name has under its
    commune, AKNISTE; the two that ``MILENBAHA`` names, in LAIDZE and in its village
    ZVIRGZDI; and one of a locality (``theirs``)."""

    MILENBAHA = "KARLA MILENBAHA IELA"

    @classmethod
    def setUpClass(cls):
        cls.lit, incoming = disc_lit()
        first, last = lu.country_blocks(cls.lit, "LV")
        stage = lp.Stage(cls.lit, first, last, lp.Atlas([], []), None, Counter())
        cls.lists = lambda communes: [c for c in communes if c is not None and any(n[0] == "GARA IELA" for n in c.names)]
        cls.had = len(cls.lists([t.streets for t in stage.communes]))
        cls.was = {}                            # street -> (position, numbers) on the disc
        for commune, street in (("ABELI", "NERETAS IELA"), ("AKNISTE", "MIERA IELA"), ("LAIDZE", cls.MILENBAHA)):
            c = next(t for t in stage.communes if t.name == commune)
            item, records = next((n[2], n[3]) for n in c.streets.names if n[0] == street)
            lst = stage._set_at(item[-1].value)
            if lst is not None:
                records = next(c.streets._records(it[-1].value) for name, it, _ in stage._entries(lst) if name == commune)
            cls.was[street] = (stage.book.native(records[0], records[0].get(34)), lu._numbers(records[0]))
        c, cls.theirs, record = next(
            (c, text, r) for c in stage.communes if c.streets is not None and c.streets.usable and c.node is None
            for text, _, _, records in c.streets.names if text.endswith(" IELA") and len(records) == 1
            for r in records if c.streets.sets_of.get(id(r)))
        cls.owner = stage.towns[id(c.streets.localities[c.streets.sets_of[id(record)][0]][0])].name
        cls.was[cls.theirs] = (stage.book.native(record, record.get(34)), lu._numbers(record))
        x, y = cls.was["NERETAS IELA"][0]
        spot = {k: at for k, (at, _) in cls.was.items()}
        by = lambda street, dx, dy=0: (spot[street][0] + dx, spot[street][1] + dy)
        village = next(t for t, _, _ in stage.names["ZVIRGZDI"].places if t.commune.name == "LAIDZE")
        cls.at = at = {
            "SENAJI": (x + 300, y), "JAUNAJI": (x, y - 3500), "PIRMAJI": (x, y + 4000), "OTRAJI": (x + 3000, y + 4000),
            "MALAJI": (x - 4000, y), "DVINAJI": (x - 3000, y + 3500), "KATRAJI": by("MIERA IELA", 0, 100),
            "BLAKUSI": by(cls.theirs, 0, 200), "ZVIRGZDI": village.spot or stage._middle(village)}
        cls.farms = [(x - 9000, y), (x - 9000, y - 3000)]           # villages without street names, of a road at each centre
        cls.places = [lp.Settlement(name, point, 3, 10) for name, point in at.items()]
        for name, (fx, fy), off in (("TOLIMAJI", cls.farms[0], 900), ("ARTIMAJI", cls.farms[1], 150)):
            cls.places.append(lp.Settlement(name, (fx, fy), 3, 10))
            cls.places[-1].numbers = [((fx, fy + off), 1), ((fx + 20, fy + off + 40), 2), ((fx, fy + 1000), 3)]
        cls.places.append(lp.Settlement("DVINAJI", (x - 3000, y + 6500), 3, 10))        # two of a name in one commune
        homes, number = lp.Homes(lp.Atlas(cls.places, [])), {name: i for i, name in enumerate(at)}
        for name, street, point, numbers in (
                ("JAUNAJI", "Neretas iela", at["JAUNAJI"], (5, 7)),
                ("SENAJI", "Neretas iela", (x + 90, y + 40), (991,)),
                ("PIRMAJI", "Gara iela", (x, y + 4030), (1, 2, 3)),
                ("PIRMAJI", "Gara iela", (x + 30, y + 8000), (99,)),
                ("OTRAJI", "Gara iela", (x + 3000, y + 4030), (1, 2, 4)),
                ("PIRMAJI", "Skersu iela", (x - 200, y + 3900), (10,)),
                ("OTRAJI", "Tala iela", (x + 3000, y + 4500), (6, 8)),
                ("SENAJI", "Divu iela", (x + 900, y - 900), (1,)),
                ("SENAJI", "Divu iela", (x + 900, y + 1500), (2,)),
                ("MALAJI", "Lauku iela", (x - 4000, y - 400), (31, 33)), ("MALAJI", "Lauku iela", (x - 4000, y + 500), (32,)),
                ("SENAJI", "Neretas iela", (x + 300, y - 900), (992,)),                   # far from its street
                ("PIRMAJI", "Cita iela", (x + 2000, y + 5250), (21, 22)),
                ("OTRAJI", "Cita iela", (x + 2050, y + 5150), (23,)),
                ("KATRAJI", "Miera iela", by("MIERA IELA", 60, 30), (993,)),
                ("BLAKUSI", cls.theirs, by(cls.theirs, 50, 50), (977,)),
                ("BLAKUSI", "Jauna iela", by(cls.theirs, 500, 550), (978,)),
                ("ZVIRGZDI", cls.MILENBAHA, by(cls.MILENBAHA, 50, 50), (979,))):
            for n in numbers:
                homes.points.add(point, street, len(homes.number))
                homes.number.append(n)
                homes.home.append(number[name])
        across = lambda name, a, b, wide=200: road(name, (a - wide, b), (a + wide, b))
        roads = sum((
            across("Neretas iela", x, y - 3500), across("Neretas iela", x, y),
            # one street through both villages, and 4 km north from the first
            road("Gara iela", (x, y + 4000), (x + 1500, y + 4000), (x + 3000, y + 4000)),
            road("Gara iela", (x, y + 4000), *[(x, y + k) for k in range(4250, 8001, 250)]),
            road("Skersu iela", (x, y + 4000), (x - 400, y + 3800)),
            road("Gala iela", (x + 3000, y + 4000), (x + 3000, y + 3700)),              # crosses it in the second village
            across("Divu iela", x + 900, y - 900, 100), across("Divu iela", x + 900, y + 1500, 100),
            across("Tuksa iela", x + 2000, y + 5200, 100),                              # nobody lives there
            across("Miera iela", *spot["MIERA IELA"]), across(cls.theirs, *spot[cls.theirs]),
            across("Jauna iela", *by(cls.theirs, 500, 500)),
            across(cls.MILENBAHA, *spot[cls.MILENBAHA])), [])
        # as a build does it: the update first, which leaves the new streets and the numbers to ``enter``
        report = {"a tile": {"roads": roads + road(None, (x - 4500, y + 200), (x - 3500, y + 200))
                             + road(None, (x - 4100, y - 420), (x - 3900, y - 420))
                             + sum((road(None, (fx - 100, fy + off), (fx + 100, fy + off))
                                    for fx, fy in cls.farms for off in (10, 950)), [])}}
        # the records in the tile's name table: GARA IELA has one for each of the two villages
        ids = {}
        report["a tile"]["records"] = [-1 if not tags or not tags.get("name") else ids.setdefault(
            (tags["name"], tags["name"] == "Gara iela" and min(a[0], b[0]) >= x + 1500), len(ids)) for a, b, _, _, tags in report["a tile"]["roads"]]
        addresses = lu.Points((point, street, homes.number[k]) for point, street, k in homes.points)
        blocks = lu.lit_for_tiles(cls.lit, "LV", report, None, incoming, points=(addresses, []),
                                  settled=(lp.Atlas(cls.places, []), homes))
        cls.stats, cls.update = report["entry"]["places"], report["entry"]
        a, z = cls.stats["blocks"]
        cls.s = s = lu.Session(lu.Patched(cls.lit, blocks), a, z)
        cls.communes = {id(c.record): c for c in lu.communes(s)}
        lu.choose_collation(s, list(cls.communes.values()))
        cls.towns = {}
        for text, _, item in lu.PagedList(s, s.blocks[a].records[0].get(54, 4)).entries():
            r = s.hit(item[-1].value)[0]
            cls.towns[text] = [r] if r.type == lu.TOWN else [
                s.hit(it[-1].value)[0] for _, _, it in lu.PagedList(s, item[-1].value).entries()]

    def commune(self, name: str):
        """The commune of a place."""
        r = self.towns[name][0]
        return self.communes[id(r if r.get(57) == 1 else self.s.hit(r.get(521))[0])]

    def streets(self, name: str) -> dict:
        """{street: its records} of a locality's set."""
        lst = lu.PagedList(self.s, self.towns[name][0].get(54, 7))
        return {text: self.commune(name)._records(it[-1].value) for text, _, it in lst.entries()}

    def under(self, name: str, street: str):
        """What a street name leads to in the list of a place's commune: {place or postcode:
        its records} where that is a set, else the record that it is."""
        c = self.commune(name)
        ref = next(item[-1].value for text, _, item, _ in c.names if text == street)
        head = self.s.hit(ref)[0]
        if head.type not in (lu.SET, lu.INDEX):
            return head
        return {text: c._records(it[-1].value) for text, _, it in lu.PagedList(self.s, ref).entries()}

    def place(self, r) -> tuple:
        return self.s.native(r, r.get(34))

    def numbers(self, records: list) -> list:
        return [lu._numbers(r) for r in records]

    def test_villages_along_one_road_have_a_street_each(self):
        first, other = self.streets("PIRMAJI")["GARA IELA"], self.streets("OTRAJI")["GARA IELA"]
        self.assertEqual(self.numbers(other), [{1, 2, 4}])
        self.assertEqual(sorted(map(sorted, self.numbers(first))), [[1, 2, 3], [99]])   # one more 4 km up the road
        self.assertFalse({id(r) for r in first} & {id(r) for r in other})
        x, y = self.at["OTRAJI"]
        self.assertLess(lp.distance_m(self.place(other[0]), (x, y)), 20)
        self.assertLess(lp.distance_m(self.place(next(r for r in first if 99 in lu._numbers(r))), (x - 3000, y + 4000)), 60)
        told = self.under("OTRAJI", "GARA IELA")
        self.assertEqual({k: {id(r) for r in rs} for k, rs in told.items()},
                         {"PIRMAJI": {id(r) for r in first}, "OTRAJI": {id(r) for r in other}})

    def test_a_record_that_no_locality_had_goes_to_the_village_whose_house_is_nearest(self):
        """And the village 3.5 km away gets one of its own."""
        spot, had = self.was["NERETAS IELA"]
        old, new = self.streets("SENAJI")["NERETAS IELA"], self.streets("JAUNAJI")["NERETAS IELA"]
        self.assertEqual((len(old), self.numbers(old)), (1, [had | {991, 992}]))
        self.assertLess(lp.distance_m(self.place(old[0]), spot), 40)
        self.assertEqual(self.numbers(new), [{5, 7}])
        self.assertLess(lp.distance_m(self.place(new[0]), self.at["JAUNAJI"]), 40)
        self.assertEqual({k: [id(r) for r in rs] for k, rs in self.under("SENAJI", "NERETAS IELA").items()},
                         {"SENAJI": [id(old[0])], "JAUNAJI": [id(new[0])]})

    def test_a_record_of_another_locality_stays_its_own(self):
        """The new village on its street gets a record of its own, and the old one the number too."""
        old, new = self.streets(self.owner)[self.theirs], self.streets("BLAKUSI")[self.theirs]
        self.assertEqual((self.numbers(old), self.numbers(new)), ([self.was[self.theirs][1] | {977}], [{977}]))
        self.assertIsNot(old[0], new[0])
        self.assertEqual({k: [id(r) for r in rs] for k, rs in self.under("BLAKUSI", self.theirs).items()},
                         {self.owner: [id(old[0])], "BLAKUSI": [id(new[0])]})

    def test_a_new_street_is_found_under_the_old_name_of_the_place_too(self):
        """The locality is no settlement here, and the houses at its street say BLAKUSI."""
        old, new = self.streets(self.owner)["JAUNA IELA"], self.streets("BLAKUSI")["JAUNA IELA"]
        self.assertEqual((self.numbers(old), self.numbers(new)), ([{978}], [{978}]))
        self.assertIsNot(old[0], new[0])

    def test_the_set_of_a_name_has_the_village_in_place_of_the_commune(self):
        """MIERA IELA stood there under AKNISTE, and another record of it under a postcode;
        both are in the new village, and the postcode stays."""
        records = self.streets("KATRAJI")["MIERA IELA"]
        self.assertEqual(self.numbers(records)[0], self.was["MIERA IELA"][1] | {993})
        told = self.under("KATRAJI", "MIERA IELA")
        self.assertEqual({id(r) for r in told["KATRAJI"]}, {id(r) for r in records})
        self.assertEqual(sorted(told), ["5208", "KATRAJI"])
        self.assertNotIn(id(records[0]), {id(r) for r in told["5208"]})

    def test_a_name_with_two_records_in_one_place_leads_to_a_group_in_front_of_them(self):
        group = self.under("SENAJI", "DIVU IELA")
        self.assertEqual((group.type, group.get(69), group.items), (lu.GROUP, 2, []))
        behind = self.s.following(group, 2)
        self.assertEqual(sorted(map(sorted, self.numbers(behind))), [[1], [2]])
        self.assertIs(self.s.hit(group.get(87))[0], behind[0])
        lst = lu.PagedList(self.s, self.towns["SENAJI"][0].get(54, 7))
        self.assertIs(next(self.s.hit(it[-1].value)[0] for text, _, it in lst.entries() if text == "DIVU IELA"), group)

    def test_a_name_whose_set_has_one_place_left(self):
        """The commune's record is the village's now, by the house that names the village; no
        name of the original leads to a set of one place (0 of 1,051), so a group it is."""
        group = self.under("LAIDZE", self.MILENBAHA)
        self.assertEqual((group.type, group.get(69), group.items), (lu.GROUP, 2, []))
        c, records = self.commune("LAIDZE"), self.s.following(group, 2)
        self.assertEqual([979 in lu._numbers(r) for r in records].count(True), 1)
        self.assertIn(self.was[self.MILENBAHA][1] | {979}, self.numbers(records))
        self.assertEqual(len({k for r in records for k in c.sets_of[id(r)]}), 1)        # both are in the village's set

    def test_streets_that_cross(self):
        name = lambda it: self.s.name_text(*self.s.hit(it[0].value))
        gara = next(r for r in self.streets("PIRMAJI")["GARA IELA"] if 1 in lu._numbers(r))
        skersu, = self.streets("PIRMAJI")["SKERSU IELA"]
        self.assertEqual([name(it) for it in gara.items], ["SKERSU IELA"])
        self.assertEqual([name(it) for it in skersu.items], ["GARA IELA"])

    def test_a_street_through_two_villages_has_in_each_the_crossings_there(self):
        """The unit looks for a crossing on the part of the street beside its record alone."""
        name = lambda it: self.s.name_text(*self.s.hit(it[0].value))
        gara, = self.streets("OTRAJI")["GARA IELA"]
        gala, = self.streets("OTRAJI")["GALA IELA"]
        self.assertEqual(([name(it) for it in gara.items], [name(it) for it in gala.items]), (["GALA IELA"], ["GARA IELA"]))

    def test_houses_without_a_road_of_their_street(self):
        """The street is on the road nearest to them, here GARA IELA."""
        records = self.streets("OTRAJI")["TALA IELA"]
        self.assertEqual(self.numbers(records), [{6, 8}])
        self.assertLess(lp.distance_m(self.place(records[0]), self.at["OTRAJI"]), 5)

    def test_two_farms_without_a_road_of_their_street(self):
        """The record is on the road beside one of them (the routing tile gives that road the
        name), not on the one between them."""
        record, = self.streets("MALAJI")["LAUKU IELA"]
        self.assertEqual(self.numbers([record]), [{31, 32, 33}])
        x, y = self.at["MALAJI"]
        self.assertLess(lp.distance_m(self.place(record), (x, y - 420)), 5)

    def test_a_record_of_the_disc_far_from_its_street(self):
        """It is put on the road of the name: the street of KATRAJI has its houses 60 m from the
        record and its road through it. NERETAS IELA has a house 900 m from its road, and
        stays where the street is."""
        for name, street in (("KATRAJI", "MIERA IELA"), ("SENAJI", "NERETAS IELA")):
            record = self.streets(name)[street][0]
            self.assertLess(lp.distance_m(self.place(record), self.was[street][0]), 40)
        self.assertGreater(self.stats["number_items"], 0)

    def test_a_village_of_farms_without_street_names(self):
        """Its record is on the road beside the house that is nearest to the centre."""
        for name, (x, y), off in (("TOLIMAJI", self.farms[0], 950), ("ARTIMAJI", self.farms[1], 10)):
            record, = self.streets(name)[name]
            self.assertEqual(self.numbers([record]), [{1, 2, 3}])
            self.assertLess(lp.distance_m(self.place(record), (x, y + off)), 40, name)

    def test_the_update_leaves_the_streets_to_the_settlements(self):
        """Alone it would put GARA IELA into the commune of the nearest record as well."""
        self.assertEqual([self.update.get(k, 0) for k in ("added", "numbers_added", "place_numbers_added")], [0, 0, 0])
        self.assertGreater(self.update["new_left_to_the_settlements"], 3)
        self.assertEqual(len(type(self).lists(self.communes.values())), self.had + 1)

    def test_a_street_without_houses(self):
        """It is the village's whose houses stand beside it, two to one, though the other's
        centre is nearer."""
        records = self.streets("PIRMAJI")["TUKSA IELA"]
        self.assertEqual(self.numbers(records), [set()])
        self.assertNotIn("TUKSA IELA", self.streets("OTRAJI"))

    def test_a_place_stands_on_the_nearest_road(self):
        x, y = self.at["MALAJI"]
        self.assertEqual(self.places[list(self.at).index("MALAJI")].spot, (x, y + 200))

    def test_two_places_of_a_name_in_one_commune(self):
        self.assertEqual(len(self.towns["DVINAJI"]), 2)
        self.assertEqual(self.stats["told_apart_by_a_neighbour"], 2)
        lists = lu.PagedList(self.s, self.s.blocks[self.s.first].records[0].get(54, 4))
        item = next(item for text, _, item in lists.entries() if text == "DVINAJI")
        told = [text for text, _, _ in lu.PagedList(self.s, item[-1].value).entries()]
        self.assertEqual(sorted(t.rsplit(" (", 1)[1] for t in told), ["OTRAJI)", "PIRMAJI)"])

    def test_the_check_sees_streets_of_the_wrong_place(self):
        """``street_faults`` with an entry changed by hand, one at a time."""
        found, called = list(self.communes.values()), {id(r): {text} for text, towns in self.towns.items() for r in towns}
        kinds = lambda: {what for what, _ in lp.street_faults(self.s, lu.communes(self.s), called)}
        self.assertEqual(lp.street_faults(self.s, found, called), [])
        c = self.commune("OTRAJI")

        def swapped(field, value) -> set:
            was, field.value = field.value, value
            try:
                return kinds()
            finally:
                field.value = was
        entry = lambda head, name: next((p, k, it) for p in lu.PagedList(self.s, head).pages for k, it in enumerate(p.items)
                                        if lu.PagedList(self.s, head).text(p, k) == name)
        _, _, it = entry(self.towns["OTRAJI"][0].get(54, 7), "GARA IELA")
        self.assertIn("a street record in the sets of two localities",
                      swapped(it[-1], lu._To(self.streets("PIRMAJI")["GARA IELA"][0])))
        name = next(item for text, _, item, _ in c.names if text == "GARA IELA")
        told, k, it = entry(name[-1].value, "OTRAJI")
        towns = lu.PagedList(self.s, self.s.blocks[self.s.first].records[0].get(54, 4)).entries()
        town = next(lu._To(page, item) for text, page, item in towns if text in called[id(c.record)])
        self.assertIn("a locality's street that the set of its name does not have there",
                      swapped([f for f in told.fields if f.id == 86][k], town))
        self.assertIn("a street name that leads to a group with items",
                      swapped(name[-1], entry(name[-1].value, "PIRMAJI")[2][-1].value))

    def test_a_village_road_of_the_disc(self):
        """MOZURU KAIMAS in Lithuania, with 3 numbers and in no locality's set: in the new
        village MOZURAI it has all of the village's numbers, and so has the street MOZURAI."""
        from ntg1.latin import style_for
        lit, incoming = disc_lit()
        first, last = lu.country_blocks(lit, "LT")
        with style_for("LT"):
            s = lu.Session(lit, first, last)
            r, = next(n[3] for c in lu.communes(s) for n in c.names if n[0] == "MOZURU KAIMAS")
            spot, had = s.native(r, r.get(34)), lu._numbers(r)
            village = lp.Settlement("MOZURAI", (spot[0] + 300, spot[1] + 200), 3, 60)
            village.numbers = [((spot[0] + 20 * n, spot[1]), n) for n in (2, 4, 77)]
            atlas = lp.Atlas([village], [])
            blocks, (a, z), stats = lp.enter(lit, first, last, (atlas, lp.Homes(atlas)), incoming, (lu.Roads(), None))
        self.assertEqual((stats["added"], stats["village_roads_of_the_disc"]), (1, 1))
        s = lu.Session(lu.Patched(lit, blocks), a, z)
        c = next(c for c in lu.communes(s) if any(n[0] == "MOZURAI" for n in c.names))
        streets = next({lst.text(p, k): c._records(it[-1].value) for p in lst.pages for k, it in enumerate(p.items)}
                       for _, lst in c.localities if lst is not None and any("MOZURAI" == t for t, _, _ in lst.entries()))
        self.assertEqual({name: [lu._numbers(r) for r in streets[name]] for name in ("MOZURAI", "MOZURU KAIMAS")},
                         {"MOZURAI": [{2, 4, 77}], "MOZURU KAIMAS": [had | {2, 4, 77}]})


if __name__ == "__main__":
    unittest.main()
