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

    def test_countries(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NTG1_PLACES", None)
            self.assertTrue(lp.wanted("LT"))
            self.assertFalse(lp.wanted("CZ"))
            os.environ["NTG1_PLACES"] = ""
            self.assertFalse(lp.wanted("LT"))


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


class DiscTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.support import member, member_range, require_iso
        from tests.test_lit_move import DIRECTORY_END
        from ntg1.lit import LitFile
        from ntg1.lit_country import default_index_cache
        require_iso()
        head = member_range(LIT, 0, DIRECTORY_END)

        def read(off, n):
            return head[off:off + n] if off + n <= len(head) else member_range(LIT, off, n)
        cls.lit = LitFile(read, member(LIT).size)
        cache = default_index_cache(cls.lit)
        if not os.path.exists(cache):
            raise unittest.SkipTest("the LIT's reverse index is not cached (lit_country.incoming_index)")
        with open(cache, "rb") as f:
            cls.incoming = pickle.load(f)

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


if __name__ == "__main__":
    unittest.main()
