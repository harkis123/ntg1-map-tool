"""A country's roads on the map and in destination entry (ntg1/gdb_country.py,
ntg1/lit_update.py)."""
from __future__ import annotations

import os
import pickle
import unittest
from collections import Counter

from ntg1 import gdb_country as gc
from ntg1.lit import LitError
from ntg1 import lit_update as lu

MOTORWAY_WORD = 0x0001                  # functional class 2, both ways
LOCAL_WORD = 0x0004                     # functional class 5


class MapRuleTests(unittest.TestCase):
    def test_category_and_attribute(self):
        self.assertEqual(gc.category(0x0000, None), 0)                              # class 1
        self.assertEqual(gc.category(0x0001, {"highway": "motorway"}), 0)           # a motorway of class 2
        self.assertEqual(gc.category(0x0001, {"highway": "primary"}), 1)
        self.assertEqual(gc.category(0x0000, {"highway": "trunk"}), 1)              # class 1, but no motorway
        self.assertEqual(gc.category(0x0000, {"highway": "motorway_link"}), 1)      # nor is a ramp
        self.assertEqual(gc.category(0x0003, None), 3)
        self.assertEqual(gc.category(0x0004, None), 4)
        self.assertEqual(gc.category(0x0006, None), 6)                              # restricted local road
        self.assertEqual(gc.category(0x0018, None), 7)                              # no vehicles
        self.assertEqual(gc.base_attribute(0, True, False), 0x800)                  # motorway: no road bit
        self.assertEqual(gc.base_attribute(2, False, True), 0x400000 | 0x1000 | 2)
        self.assertEqual(gc.base_attribute(7, False, False), 0x700007)

    def test_labels(self):
        shields = {"A": "V", "N": "W", "E": "U"}
        self.assertEqual(gc.display_text("Rue de l'Église"), "RUE DE L'EGLISE")
        self.assertEqual(gc.display_text("Sauertalbrücke"), "SAUERTALBRÜCKE")
        self.assertEqual(gc.road_numbers({"ref": "N 4;N 31"}, shields), [("W", "N4"), ("W", "N31")])
        self.assertEqual(gc.road_numbers({"ref": "CR 188"}, shields), [])           # a kind the map does not show
        self.assertEqual(gc.label_text("ROUTE D'ARLON", [("W", "N6")]), "ROUTE D'ARLON~W§N6")
        self.assertEqual(gc.label_text(None, [("V", "A13")]), "V§A13")
        self.assertIsNone(gc.label_text(None, []))

    def test_a_street_is_one_line_across_its_side_streets(self):
        seg = lambda a, b, name, sign=0, cat=4: (a, b, cat, 0, sign, name, (), False, False, False)
        segs = [seg((0, 0), (100, 0), "A"), seg((100, 0), (200, 0), "A"), seg((100, 0), (100, 90), "B"),
                seg((200, 0), (300, 0), "A")]
        lines = gc.chains(segs, with_direction=True)
        self.assertEqual(sorted(len(l[5]) for l in lines), [2, 4])
        # a one-way piece stored against the walk keeps its direction; the line breaks where the direction changes
        segs = [seg((0, 0), (100, 0), "A", 1), seg((200, 0), (100, 0), "A", -1), seg((200, 0), (300, 0), "A", 0)]
        lines = gc.chains(segs, with_direction=True)
        self.assertEqual(sorted((l[2], len(l[5])) for l in lines), [(0, 2), (1, 3)])
        self.assertEqual(len(gc.chains(segs, with_direction=False)), 1)

    def test_at_a_fork_the_straightest_pair_runs_on(self):
        seg = lambda a, b: (a, b, 4, 0, 0, None, (), False, False, False)
        fork = [seg((0, 0), (100, 0)), seg((100, 0), (200, 5)), seg((100, 0), (100, 80))]
        lines = gc.chains(fork, with_direction=False)
        self.assertEqual(sorted(len(l[5]) for l in lines), [2, 3])
        self.assertIn([(0, 0), (100, 0), (200, 5)], [l[5] for l in lines] + [l[5][::-1] for l in lines])
        cross = [seg((0, 0), (100, 0)), seg((0, 0), (-100, 3)), seg((0, 0), (2, 100)), seg((0, 0), (0, -100))]
        self.assertEqual(sorted(len(l[5]) for l in gc.chains(cross, with_direction=False)), [3, 3])

    def test_simplify_and_cut(self):
        line = [(0, 0), (50, 3), (100, 0), (150, 40), (200, 0)]
        self.assertEqual(gc.simplify(line, 8), [(0, 0), (100, 0), (150, 40), (200, 0)])
        self.assertEqual(gc.simplify(line, 0), line)
        self.assertEqual(gc._outside_runs(list(range(6)), [False, False, True, True, False, False]), [[0, 1, 2], [3, 4, 5]])
        self.assertEqual(gc._outside_runs(list(range(3)), [True, True, True]), [])

    def test_layers(self):
        seg = lambda a, b, cat, name, numbers=(): (a, b, cat, 0, 0, name, numbers, False, False, False)
        segs = [seg((0, 0), (4000, 0), 1, "ROUTE", (("W", "N7"),)), seg((0, 0), (0, 4000), 4, "RUE")]
        self.assertEqual(sorted(l[1] for l in gc.layer_lines(segs, 0, 0)), ["ROUTE~W§N7", "RUE"])
        self.assertEqual([l[1] for l in gc.layer_lines(segs, 2, 5)], ["W§N7"])     # no names, no local roads
        self.assertEqual(gc.layer_lines(segs, 2, 5)[0][0] & 0xFF, 1)

    def test_a_label_ranks_by_its_own_street(self):
        """Forty villages, each with its street of the name; one of them is long, in another it goes on after a gap."""
        x0, y0 = 1720000, 6120000                               # 0.888 m to the east, 1.002 m to the north
        at = lambda east, north: (x0 + round(east / 0.888), y0 + round(north / 1.002))
        seg = lambda a, b, name="LIEPU GATVE", numbers=(): (a, b, 4, 0, 0, name, numbers, False, False, False)
        segs = [seg(at(0, 5000 * k), at(200, 5000 * k)) for k in range(40)] + [seg(at(9000, 0), at(12000, 0))]
        segs += [seg(at(450, 5000), at(650, 5000)), seg(at(0, 400), at(100, 400), None), seg(at(0, 800), at(40, 800), None, (("W", "141"),))]
        for made in (segs, gc.Segments(segs)):
            rank = {pts[0]: a >> 17 & 7 for a, _, pts, _ in gc.layer_lines(made, 0, 0)}
            self.assertEqual([rank[at(0, 5000 * k)] for k in range(40)], [2, 3] + [2] * 38)
            self.assertEqual([rank[p] for p in (at(9000, 0), at(450, 5000), at(0, 400), at(0, 800))], [7, 3, 0, 1])
        self.assertEqual(list(gc.street_lengths([])), [])

    def test_a_main_road_looks_like_a_motorway_from_layer_4_up_only(self):
        # one road of two classes, a bridge between them, and a motorway of class 2
        way = lambda x, y, word, highway, pair=(): ((x, y), (x + 40000, y), word, pair, {"highway": highway, "ref": "A6"})
        ways = [way(0, 0, 0x0000, "trunk"), way(40000, 0, 0x0001, "trunk"), way(0, 90000, 0x0001, "motorway")]
        for made in (gc.segments, gc.packed_segments):
            segs = made(ways, {"A": "¹"})
            look = lambda layer, shift: sorted((pts[0][1], a & 0x1FFFF, len(pts)) for a, _, pts, _ in gc.layer_lines(segs, layer, shift))
            for layer, shift in ((0, 0), (1, 3), (2, 5), (3, 7)):       # one line: the class is no reason to break it
                self.assertEqual([(y, a & 0xFF) for y, a, _ in look(layer, shift)], [(0, 1), (90000, 0)], (made, layer))
            self.assertEqual([(y, a) for y, a, _ in look(4, 8)], [(0, 0), (0, 1), (90000, 0)])


class OldArea:
    """``gdb_country.Area`` as it was before Dec 12 (answers kept per tile and cell, and
    per point without a limit): the reference for ``AreaTests``."""

    def __init__(self, sides: list):
        self.sides = []
        for s in sides:
            while hasattr(s, "base"):
                s = s.base
            if not any(s is x for x in self.sides):
                self.sides.append(s)
        self.cache = {}
        self.cells = []
        self.around = [{} for _ in self.sides]
        for s in self.sides:
            flags = {}
            for cell, pts in s.grid.items():
                f = 0
                for _, _, own in pts:
                    f |= 1 if own else 2
                flags[cell] = f
            self.cells.append(flags)

    def _around(self, k: int, cell: tuple) -> int:
        hit = self.around[k].get(cell)
        if hit is None:
            flags, (cx, cy) = self.cells[k], cell
            near = wide = 0
            for gx in range(cx - 3, cx + 4):
                for gy in range(cy - 3, cy + 4):
                    f = flags.get((gx, gy), 0)
                    wide |= f
                    if abs(gx - cx) <= 1 and abs(gy - cy) <= 1:
                        near |= f
            hit = self.around[k][cell] = (wide if near and wide in (1, 2) else 0) if wide else 2
        return hit

    def inside(self, p) -> bool:
        key = (int(p[0]), int(p[1]))
        hit = self.cache.get(key)
        if hit is None:
            hit = False
            for k, s in enumerate(self.sides):
                a = self._around(k, (key[0] // s.cell, key[1] // s.cell))
                if a == 1 or (a == 0 and s.inside(key)):
                    hit = True
                    break
            self.cache[key] = hit
        return hit


class AreaTests(unittest.TestCase):
    def test_area_is_the_old_area(self):
        import random
        from ntg1.osm_tile import HalfSides, Sides
        rnd = random.Random(12)
        # a row of tiles 3 km wide, each with its own roads and its neighbours' near
        # the border, a gap without roads, a far tile, and a tile split in two
        sides = []
        for t in range(4):
            x0 = t * 3000 + (9000 if t == 3 else 0)
            own = [(x0 + rnd.randrange(3000), rnd.randrange(3000)) for _ in range(300)]
            other = [(x0 + rnd.choice((-1, 1)) * rnd.randrange(400) + (3000 if rnd.random() < .5 else 0),
                      rnd.randrange(3000)) for _ in range(60)]
            sides.append(Sides(own, other))
        sides.append(HalfSides(sides[1], 0, 4500, True))
        sides.append(HalfSides(sides[1], 0, 4500, False))
        old = OldArea(sides[:1] + sides[2:])
        for limit in (gc.Area.CACHE_LIMIT, 7):
            new = gc.Area(sides[:1] + sides[2:])
            new.CACHE_LIMIT = limit
            pts = [(rnd.uniform(-2000, 23000), rnd.uniform(-2000, 5000)) for _ in range(3000)]
            pts += rnd.sample(pts, 1000)                # asked again
            got, want = [new.inside(p) for p in pts], [old.inside(p) for p in pts]
            self.assertEqual(got, want)
            self.assertGreater(sum(want), 300)
            self.assertGreater(len(want) - sum(want), 300)
            if limit == 7:
                self.assertLessEqual(len(new.cache), 7)
                self.assertLessEqual(sum(len(a) for a in new.answers.values()), 7)


class SelectionTests(unittest.TestCase):
    def test_a_selection_is_a_set_of_kinds_or_a_test_of_the_tags(self):
        from ntg1 import osm_tile
        by_kind = osm_tile.wanted({"residential", "primary"})
        self.assertTrue(by_kind({"highway": "primary"}))
        self.assertFalse(by_kind({"highway": "service"}))
        chosen = lambda tags: tags.get("highway") == "residential" or osm_tile.minor_roads(tags)
        self.assertIs(osm_tile.wanted(chosen), chosen)
        self.assertTrue(osm_tile.minor_roads({"highway": "track", "tracktype": "grade1"}))
        self.assertTrue(osm_tile.minor_roads({"highway": "service"}))
        self.assertFalse(osm_tile.minor_roads({"highway": "track", "tracktype": "grade3"}))
        self.assertFalse(osm_tile.minor_roads({"highway": "service", "service": "driveway"}))
        out = osm_tile.left_out(chosen)
        self.assertTrue(out({"highway": "track"}))                  # a vehicle way the selection leaves out
        self.assertFalse(out({"highway": "service"}))
        self.assertFalse(out({"highway": "footway"}))               # not a vehicle way at all


class EntryRuleTests(unittest.TestCase):
    def test_collation(self):
        ordered = ["HAAPTSTROOSS", "HÄREWISS", "HALLER, ROUTE DE", "HÜLSEMANN, RUE MICHEL", "HUGO, AVENUE VICTOR",
                   "MERSCH, RUE JULES", "MERSCH-WITTENAUER, RUE JEAN", "ZONE INDUSTRIELLE", "22 MAI 2008, RUE DU"]
        keys = [lu.collation_key(t) for t in ordered]
        self.assertEqual(keys, sorted(keys))

    def test_streets_from_roads(self):
        roads = [((0, 0), (100, 0), 0, (), {"name": "Rue du Test"}), ((100, 0), (200, 0), 0, (), {"name": "Rue du Test"}),
                 ((200, 0), (200, 100), 0, (), {"name": "Rue Autre"}), ((90000, 0), (90100, 0), 0, (), {"name": "Rue du Test"})]
        streets = lu.osm_streets(roads, [((50, 10), "Rue du Test", 7), ((90050, 5), "rue du test", 12)])
        tests = sorted((s for s in streets if s["name"] == "Rue du Test"), key=lambda s: s["points"][0])
        self.assertEqual(len(tests), 2)                                             # two streets of one name, far apart
        self.assertEqual([[n for _, n in s["numbers"]] for s in tests], [[7], [12]])
        self.assertEqual(len(tests[0]["crossing"]), 1)

    @staticmethod
    def _plain(streets) -> list:
        return [dict(st, numbers=list(st["numbers"])) for st in streets]

    def test_packed_roads_give_the_same_streets_and_grid(self):
        # ``Roads`` (arrays, one name's streets at a time) against the list's ``osm_streets``
        # and ``_Roads``: roads in clusters, names that repeat far apart, loops, unnamed
        # roads, names without a key, addresses of both kinds of input
        import random
        rnd = random.Random(7)
        names = ["Rue Nom%d" % i for i in range(40)] + ["rue nom3", "NOM7, RUE", "A", "Ab", None, None, ""]
        roads = []
        for _ in range(60):
            cx, cy = rnd.randrange(-200000, 200000), rnd.randrange(4000000, 4200000)
            p = (cx, cy)
            for _ in range(rnd.randrange(1, 40)):
                q = (p[0] + rnd.randrange(-300, 300), p[1] + rnd.randrange(-300, 300)) if rnd.random() < 0.95 else p
                name = rnd.choice(names)
                roads.append((p, q, 0, (), None if name is None and rnd.random() < 0.5 else {"name": name}))
                if rnd.random() < 0.7:
                    p = q
        ends = [r[0] for r in roads]
        addresses = [((x + rnd.randrange(-200, 200), y + rnd.randrange(-200, 200)), rnd.choice(names[:44]), rnd.randrange(1, 90))
                     for x, y in (rnd.choice(ends) for _ in range(600))]
        want = self._plain(lu.osm_streets(roads, addresses))
        self.assertGreater(sum(1 for st in want if st["numbers"]), 20)
        self.assertGreater(sum(1 for st in want if st["crossing"]), 20)
        packed = lu.Roads(roads[:500])
        packed.extend(roads[500:])
        self.assertEqual(self._plain(packed.streets(addresses)), want)
        self.assertEqual(self._plain(packed.streets(lu.Points(addresses))), want)       # and once more, from arrays
        old, new = lu._Roads(roads), packed.grid()
        asked = 0
        for x, y in ends[::3]:
            for metres in (5.0, 60.0, 400.0):
                p = (x + rnd.randrange(-500, 500), y + rnd.randrange(-500, 500))
                self.assertEqual(new.near(p, metres), old.near(p, metres))
                asked += old.near(p, metres)
        self.assertGreater(asked, 50)
        self.assertEqual(self._plain(lu.Roads().streets([])), [])
        self.assertFalse(lu.Roads().grid().near((0, 0), 60.0))

    def test_the_crossings_of_each_record_of_a_street(self):
        """One street through two villages, a name record for each in the tile (0 and 5), another tile beyond."""
        main, side = {"name": "Ilgoji gatvė"}, {"name": "Šoninė gatvė"}
        first = [((0, 0), (500, 0), 0, (), main), ((500, 0), (1000, 0), 0, (), main), ((1000, 0), (1500, 0), 0, (), main),
                 ((0, 0), (0, 300), 0, (), side), ((1500, 0), (1500, 300), 0, (), {"name": "Galinė gatvė"})]
        roads = lu.Roads()
        roads.extend(first, [0, 0, 5, 7, 8])
        roads.extend([((1500, 0), (2000, 0), 0, (), main), ((2000, 0), (2000, 50), 0, (), {"name": "Tolimoji gatvė"})], [0, -1])
        keys = {st["name"]: st["key"] for st in roads.streets([])}
        street = next(st for st in roads.streets([]) if st["name"] == "Ilgoji gatvė")
        self.assertEqual(street["records"], [0, 0, 5, 1 << 17])
        self.assertEqual({i: set(names) for i, names in street["crosses"].items()}, {
            0: {keys["Šoninė gatvė"]}, 5: {keys["Galinė gatvė"]}, 1 << 17: {keys["Galinė gatvė"], keys["Tolimoji gatvė"]}})
        self.assertEqual(street["crossing"], set().union(*street["crosses"].values()))
        self.assertNotIn("records", next(st for st in roads.streets([]) if st["name"] == "Tolimoji gatvė"))     # no record known
        with self.assertRaises(ValueError):
            lu.Roads().extend(first, [0, 0])

    def test_pairs_in_order(self):
        from array import array
        import random
        rnd = random.Random(3)
        keys = array("q", [rnd.randrange(-1 << 40, 1 << 40) >> rnd.choice((0, 20)) for _ in range(5000)])
        values = array("I", range(5000))
        k, v = lu._in_order(keys, values, 30)
        self.assertEqual(list(zip(k, v)), sorted(zip(keys, values)))


class CollationTests(unittest.TestCase):
    def test_umlauts_as_two_letters_or_after_z(self):
        k = lu.collation_key
        self.assertLess(k("TRÄGERUV DVUR"), k("TRESNOVA"))             # Luxembourg: Ä as AE
        last = lambda t: k(t, umlauts_last=True)                         # Czechia: Ä, Ö, Ü after Z
        self.assertEqual(sorted(["TRÄGERUV DVUR", "TRESNOVA", "U PISKARNY"], key=last),
                         ["TRESNOVA", "TRÄGERUV DVUR", "U PISKARNY"])
        self.assertEqual(sorted(["BÖHMOVA", "BZENECKA", "BYSTRINOVA", "CACOVICE"], key=last),
                         ["BYSTRINOVA", "BZENECKA", "BÖHMOVA", "CACOVICE"])
        self.assertLess(last("ZVONKOVA"), last("5. KVETNA"))             # digits after letters in both


LIT = "ED722a.LIT"
DIRECTORY_END = 0x1FF8 + 44401 * 6


class LuxembourgEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.support import member, member_range, require_iso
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
        cls.first, cls.last = lu.country_blocks(cls.lit, "LUXEMBOURG")

    def test_the_country_as_it_is(self):
        self.assertEqual((self.first, self.last), (12867, 12890))
        s = lu.Session(self.lit, self.first, self.last)
        found = lu.communes(s)
        self.assertEqual(len(found), 106)
        self.assertTrue(all(c.usable for c in found))                   # every list follows the rules this module writes
        self.assertEqual(sum(len(c.names) for c in found), 7846)
        self.assertEqual(sum(1 for c in found for _, lst in c.localities if lst is not None), 413)
        for c in found:
            keys = [lu.collation_key(n[0]) for n in c.names]
            self.assertEqual(keys, sorted(keys))
        self.assertIs(lu.choose_collation(s, found), lu.collation_key)
        self.assertEqual(lu.update_streets(self.lit, self.first, self.last, [], [], self.incoming), {})

    def test_a_new_street_and_new_house_numbers(self):
        s = lu.Session(self.lit, self.first, self.last)
        commune = next(c for c in lu.communes(s) if s.name_text(*s.hit(c.record.get(102))) == "BECH")
        text, _, _, records = next(n for n in commune.names if n[3] and lu._numbers(n[3][0]))
        x, y = s.native(records[0], records[0].get(34))
        had = lu._numbers(records[0])
        missing = next(n for n in range(1, 400) if n not in had)
        roads = [((x + 300, y + 300), (x + 500, y + 300), 0, (), {"name": "Rue de l'Essai NTG"}),
                 ((x - 30, y), (x + 30, y), 0, (), {"name": text.title()})]
        addresses = [((x + 400, y + 320), "Rue de l'Essai NTG", 7), ((x + 410, y + 280), "Rue de l'Essai NTG", 8),
                     ((x, y + 15), text.title(), missing)]
        report = {}
        blocks = lu.update_streets(self.lit, self.first, self.last, roads, addresses, self.incoming, report)
        self.assertEqual((report["added"], report["matched"], report["numbers_added"]), (1, 1, 1))
        self.assertGreater(report["blocks_outside_changed"], 5)         # blocks that point into the renumbered ones
        check = lu.check_update(self.lit, self.first, self.last, blocks, report["renumbered"])
        self.assertEqual(check["names"], 7847)
        self.assertEqual(check, lu.check_update_together(self.lit, self.first, self.last, blocks, report["renumbered"]))
        after = lu.Session(lu.Patched(self.lit, blocks), self.first, self.last)
        bech = next(c for c in lu.communes(after) if after.name_text(*after.hit(c.record.get(102))) == "BECH")
        new = next(n for n in bech.names if n[0] == "ESSAI NTG, RUE DE L")
        self.assertEqual(lu._numbers(new[3][0]), {7, 8})
        px, py = after.native(new[3][0], new[3][0].get(34))
        self.assertLess(abs(px - (x + 400)) + abs(py - (y + 300)), 150)
        old = next(n for n in bech.names if n[0] == text)
        self.assertIn(missing, lu._numbers(old[3][0]))

    def test_a_new_street_behind_the_last_one_ends_the_commune(self):
        """Field 522 of a commune and its localities is the last entry of its data (all
        12,389 communes of eight countries). Latvia has communes whose data end with a
        street record: a new last street, and a new crossing of the last one, move it."""
        first, last = lu.country_blocks(self.lit, "LV")
        s = lu.Session(self.lit, first, last)
        commune = next(c for c in lu.communes(s) if c.usable and not c.localities
                       and s.hit(c.record.get(522))[0].type == lu.STREET and len(c.names) > 1)
        text, _, _, records = commune.names[-1]
        x, y = s.native(records[0], records[0].get(34))
        roads = [((x, y), (x + 300, y), 0, (), {"name": "Zzz iela"}), ((x, y), (x, y + 200), 0, (), {"name": text.title()})]
        blocks = lu.update_streets(self.lit, first, last, roads, [], self.incoming, report := {})
        self.assertEqual((report["added"], report["ends_moved"]), (1, 1))
        after = lu.Session(lu.Patched(self.lit, blocks), first, last)
        run = [r for b in after.blocks.values() for r in b.records if r.type != lu.END]
        for k, r in enumerate(run):
            if r.type == lu.TOWN and r.get(57) == 1:
                end, item = after.hit(r.get(522))
                self.assertIs(item, end.items[-1] if end.items else None)
                n = next(n for n in range(k, len(run)) if run[n] is end) + 1
                self.assertNotIn(run[n].type if n < len(run) else lu.TOWN, (lu.STREET, lu.GROUP))

    def test_a_name_the_original_has_without_a_street_record(self):
        """A name of a street list that leads to no street record: Lithuania's V19 list
        has one (it leads to a set, Dec 21). In the original it is let be, and counted; a
        name the update leaves so is a fault."""
        from ntg1.lit_records import Field
        s = lu.Session(self.lit, self.first, self.last)
        c = next(c for c in lu.communes(s) if c.usable and len(c.names) > 3)
        _, page, item, records = c.names[1]
        self.assertTrue(records)
        item[-1] = Field(item[-1].id, item[-1].sub, lu._To(c.record))     # to the commune: no street record
        s.touch(page)
        blocks, remap = s.finish()
        sources = {b for moved in remap for b in self.incoming.get(moved, ()) if not self.first <= b <= self.last}
        blocks.update(lu.patch_outside(self.lit, remap, sources))
        for check_it in (lu.check_update, lu.check_update_together):
            with self.assertRaisesRegex(LitError, "a street name without a street record"):
                check_it(self.lit, self.first, self.last, blocks, remap)
        original = lu.Patched(self.lit, blocks)
        check = lu.check_update(original, self.first, self.last, {}, {})
        self.assertEqual((check["names_without_record_before"], check["names"]), (1, 7846))
        self.assertEqual(check, lu.check_update_together(original, self.first, self.last, {}, {}))
        before = lu.Session(original, self.first, self.last)
        kept = lu._Kept(original, self.first, self.last, lu._Before(before, found=lu.communes(before)))
        self.assertEqual(lu.check_update(original, self.first, self.last, {}, {}, kept), check)
        kept.close()

    def same_before(self, a, b):
        """Two ``_Before`` hold the same."""
        self.assertEqual(sorted(vars(a)), sorted(vars(b)))
        for name in vars(a):
            x, y = getattr(a, name), getattr(b, name)
            if name == "key":
                x, y = (getattr(x, "func", x), getattr(x, "keywords", {})), (getattr(y, "func", y), getattr(y, "keywords", {}))
            self.assertEqual(x, y, name)
            self.assertIs(type(x), type(y), name)

    def test_the_update_keeps_what_the_check_needs_of_the_original(self):
        """``update_streets``'s ``keep``: taken from the update's own session before it
        changed anything, it is what the check takes from a session decoded for it, and
        the check counts the same with it. Another range or other bytes: not used."""
        s = lu.Session(self.lit, self.first, self.last)
        commune = next(c for c in lu.communes(s) if s.name_text(*s.hit(c.record.get(102))) == "BECH")
        text, _, _, records = next(n for n in commune.names if n[3] and lu._numbers(n[3][0]))
        x, y = s.native(records[0], records[0].get(34))
        missing = next(n for n in range(1, 400) if n not in lu._numbers(records[0]))
        roads = [((x + 300, y + 300), (x + 500, y + 300), 0, (), {"name": "Rue de l'Essai NTG"}),
                 ((x - 30, y), (x + 30, y), 0, (), {"name": text.title()})]
        addresses = [((x + 400, y + 320), "Rue de l'Essai NTG", 7), ((x, y + 15), text.title(), missing)]
        report, keep, plain = {}, {}, {}
        blocks = lu.update_streets(self.lit, self.first, self.last, roads, addresses, self.incoming, report, keep=keep)
        self.assertEqual(blocks, lu.update_streets(self.lit, self.first, self.last, roads, addresses, self.incoming, plain))
        self.assertEqual(report, plain)                                 # keeping it changes nothing of the update
        kept = keep["before"]
        again = dict(keep)
        lu.update_streets(self.lit, self.first, self.last, roads, addresses, self.incoming, {}, keep=again)
        self.assertIs(again["before"], kept)                            # a second attempt keeps the first's
        remap = report["renumbered"]
        fresh = lu._Before(lu.Session(self.lit, self.first, self.last), remap)
        mine = kept.before(self.lit, self.first, self.last)
        self.assertIsNone(mine.was_fine)
        mine.place(remap)
        self.same_before(mine, fresh)
        self.assertGreater(len(mine), 20000)
        self.assertEqual(lu.check_update(self.lit, self.first, self.last, blocks, remap, kept),
                         lu.check_update(self.lit, self.first, self.last, blocks, remap))
        # the same blocks through another view: used; one byte of a block changed, or
        # another run of blocks: not used
        self.assertIsNotNone(kept.before(lu.Patched(self.lit, {}), self.first, self.last))
        other = bytearray(self.lit.block(self.first + 3))
        other[-1] ^= 1
        self.assertIsNone(kept.before(lu.Patched(self.lit, {self.first + 3: bytes(other)}), self.first, self.last))
        self.assertIsNone(kept.before(self.lit, self.first + 1, self.last))
        self.assertIsNone(kept.before(self.lit, self.first, self.last + 1))
        self.assertIsNone(kept.before(self.lit, self.first, self.last - 1))       # its last block holds records
        kept.close()

    def test_a_block_budget_holds_additions_back(self):
        s = lu.Session(self.lit, self.first, self.last)
        commune = next(c for c in lu.communes(s) if s.name_text(*s.hit(c.record.get(102))) == "BECH")
        text, _, _, records = next(n for n in commune.names if n[3] and lu._numbers(n[3][0]))
        x, y = s.native(records[0], records[0].get(34))
        missing = next(n for n in range(1, 400) if n not in lu._numbers(records[0]))
        roads = [((x + 300, y + 300), (x + 500, y + 300), 0, (), {"name": "Rue de l'Essai NTG"}),
                 ((x - 30, y), (x + 30, y), 0, (), {"name": text.title()})]
        addresses = [((x + 400, y + 320), "Rue de l'Essai NTG", 7), ((x, y + 15), text.title(), missing)]
        budgets = {b: size for b, size in s.sizes.items()}             # no block may grow
        report = {}
        lu.update_streets(self.lit, self.first, self.last, roads, addresses, self.incoming, report, budgets=budgets)
        self.assertEqual((report.get("added", 0), report.get("numbers_added", 0)), (0, 0))
        self.assertEqual((report["new_no_room"], report["numbers_not_added"]), (1, 1))

    def test_finishing_without_tables_gives_what_the_tables_gave(self):
        """``Session.finish`` finds each reference's new number from the entries as they
        were decoded; ``finish_by_tables`` is the way with a table of every record and
        item. With records handed between blocks, so that most entries get new numbers."""
        limit = 24000
        new = lu.Session(self.lit, self.first, self.last, limit=limit).finish()
        old = lu.Session(self.lit, self.first, self.last, limit=limit).finish_by_tables()
        self.assertEqual(new, old)
        self.assertGreater(sum(map(len, new[1].values())), 10000)
        self.assertTrue(any(isinstance(v, tuple) for m in new[1].values() for v in m.values()))    # in another block

    def test_a_full_block_hands_records_to_its_neighbours(self):
        limit = 24000                                                   # eight of the 24 blocks are larger
        self.assertGreater(sum(1 for i in range(self.first, self.last + 1) if len(self.lit.block(i)) > limit), 5)
        with self.assertRaises(lu.BlockTooLarge):
            lu.Session(self.lit, self.first, self.last, spread=False, limit=limit).finish()
        s = lu.Session(self.lit, self.first, self.last, limit=limit)
        blocks, remap = s.finish()
        after = lu.Patched(self.lit, blocks)
        self.assertLessEqual(max(len(after.block(i)) for i in range(self.first, self.last + 1)), limit)
        self.assertGreater(s.moved["records"], 1000)
        self.assertGreater(s.moved["token_codes_freed"], 0)             # a name brought a character that was a token
        sources = {b for moved in remap for b in self.incoming.get(moved, ()) if not self.first <= b <= self.last}
        blocks.update(lu.patch_outside(self.lit, remap, sources))
        same = lu.same_content(self.lit, self.first, self.last, blocks, remap)
        self.assertEqual((same["records"], same["names"]), (26000, 20556))
        self.assertLessEqual(same["records_in_another_block"], s.moved["records"])    # some moved on twice
        self.assertGreater(same["positions_off_grid"], 0)              # on the new block's grid, less than a step off
        check = lu.check_update(self.lit, self.first, self.last, blocks, remap)
        self.assertEqual((check["names"], check["house_numbers"]), (7846, check["house_numbers_before"]))
        self.assertGreater(check["old_entries_in_another_block"], 5000)
        # the check that decodes the original and the result one after the other (``_Before``)
        # against the one that held both: the same counts, and the same fault found in a
        # result that is wrong (a block left as it was, an entry sent to another number)
        self.assertEqual(check, lu.check_update_together(self.lit, self.first, self.last, blocks, remap))
        moved = next(b for b in sorted(remap) if self.first <= b <= self.last and b in blocks and remap[b])
        without = {b: d for b, d in blocks.items() if b != moved}
        e, to = next((e, to) for e, to in sorted(remap[moved].items()) if not isinstance(to, tuple))
        wrong = {**remap, moved: {**remap[moved], e: to + 1}}
        for bad in ((without, remap), (blocks, wrong), (blocks, {})):
            faults = []
            for check_it in (lu.check_update, lu.check_update_together):
                with self.assertRaises(LitError) as caught:
                    check_it(self.lit, self.first, self.last, *bad)
                faults.append(str(caught.exception))
            self.assertEqual(faults[0], faults[1])

    def test_a_token_code_is_freed_for_a_name_that_needs_the_character(self):
        s = lu.Session(self.lit, self.first, self.last)
        commune = next(c for c in lu.communes(s) if s.name_text(*s.hit(c.record.get(102))) == "BECH")
        page = commune.streets.pages[0]
        block = s.blocks[s.where[id(page)]]
        code = next(c for c in sorted(block.tokens.codes) if 0xC0 <= c <= 0xDF)      # an accented capital the block lacks
        names = block.names(page)
        raw = lu._encode(s, page, "ESSAI %s NTG" % chr(code))
        self.assertEqual(block.text(raw), "ESSAI %s NTG" % chr(code))
        self.assertNotIn(code, block.tokens.codes)
        self.assertEqual(block.names(page), names)                     # the page's names read as before
        blocks, remap = s.finish()
        lu.check_update(self.lit, self.first, self.last, blocks, remap)

    def test_village_addresses_go_to_the_record_named_like_the_village(self):
        s = lu.Session(self.lit, self.first, self.last)
        commune = next(c for c in lu.communes(s) if s.name_text(*s.hit(c.record.get(102))) == "BECH")
        text, _, _, records = next(n for n in commune.names if n[3] and lu._numbers(n[3][0]))
        x, y = s.native(records[0], records[0].get(34))
        had = lu._numbers(records[0])
        missing = [n for n in range(1, 400) if n not in had][:2]
        places = [((x + 200, y + 100), text.title(), missing[0]), ((x - 100, y), text.title(), missing[1]),
                  ((x + 900000, y), text.title(), 999)]                  # far from every such record
        report = {}
        blocks = lu.update_streets(self.lit, self.first, self.last, [], [], self.incoming, report, places=places)
        self.assertEqual((report["place_numbers_added"], report["place_numbers_without_record"]), (2, 1))
        lu.check_update(self.lit, self.first, self.last, blocks, report["renumbered"])
        after = lu.Session(lu.Patched(self.lit, blocks), self.first, self.last)
        bech = next(c for c in lu.communes(after) if after.name_text(*after.hit(c.record.get(102))) == "BECH")
        old = next(n for n in bech.names if n[0] == text)
        self.assertTrue(set(missing) <= lu._numbers(old[3][0]))


    def test_no_crossing_is_put_into_a_list_out_of_order(self):
        # a crossing goes in by its name's key; in a list out of order that is not the
        # list's order (Benelux build, Dec 9: "street record 546:537: crossings out of order")
        s = lu.Session(self.lit, self.first, self.last)
        found = lu.communes(s)
        lu.choose_collation(s, found)
        c = next(c for c in found if len(c.names) > 3 and c.names[0][3] and not c.names[0][3][0].items)
        record, ref = c.names[0][3][0], lu._To(c.names[2][1], c.names[2][2])
        s.ordered = set()
        self.assertFalse(lu._add_crossing(s, record, ref))
        s.ordered = {id(c)}
        self.assertTrue(lu._add_crossing(s, record, ref))

    def test_lists_out_of_order_on_the_disc_stay_as_they_were(self):
        # Belgium's original lists: 31 out of order under both collations (4 counted as with
        # another index too, until indexes that skip letters were read right); the check
        # stopped the Benelux build (Dec 9) though nothing made them so
        first, last = lu.country_blocks(self.lit, "BE")
        s = lu.Session(self.lit, first, last)
        blocks, remap = s.finish()
        check = lu.check_update(self.lit, first, last, blocks, remap)
        self.assertEqual(check["lists_not_in_order_before"], 31)
        self.assertEqual(check, lu.check_update_together(self.lit, first, last, blocks, remap))


class BlocksInProcessesTests(unittest.TestCase):
    """A country's blocks decoded and encoded in worker processes (``lit_update.WORKERS``)."""

    @classmethod
    def setUpClass(cls):
        from tests.support import disc, require_iso
        from ntg1.lit import LitFile
        require_iso()
        cls.lit = LitFile.from_disc(disc())

    def test_the_plain_form_gives_the_block_back(self):
        from ntg1.lit_records import from_plain, plain, sharing
        first, last = lu.country_blocks(self.lit, "LUXEMBOURG")
        for i in (first, last):
            block = self.lit.decode_block(i)
            back = from_plain(pickle.loads(pickle.dumps(plain(block))))
            self.assertEqual(back, block)
            self.assertEqual([type(r) for r in back.records], [type(r) for r in block.records])
        with sharing():                                 # shared as the decoder shares
            a, b = self.lit.decode_block(first), from_plain(plain(self.lit.decode_block(first)))
        refs = lambda blk: [f.value for r in blk.records for it in [r.fields] + r.items for f in it
                            if isinstance(f.value, lu.Ref)]
        self.assertGreater(len(refs(a)), len({id(v) for v in refs(a)}))
        self.assertEqual({id(v) for v in refs(a)}, {id(v) for v in refs(b)})

    def test_blocks_from_worker_processes_are_the_same(self):
        import multiprocessing
        from unittest import mock
        if "fork" not in multiprocessing.get_all_start_methods():
            self.skipTest("no fork here: the blocks are decoded and encoded in one process")
        first, last = lu.country_blocks(self.lit, "LUXEMBOURG")
        one = lu.Session(self.lit, first, last)
        forked = []
        real = lu._in_jobs
        with mock.patch.object(lu, "WORKERS", 3), \
                mock.patch.object(lu, "_in_jobs", lambda *a, **k: forked.append(len(a[1])) or real(*a, **k)):
            many = lu.Session(self.lit, first, last)
            self.assertEqual(list(many.blocks), list(one.blocks))
            for i in one.blocks:
                self.assertEqual(many.blocks[i], one.blocks[i])
            # every block encoded in a worker is the original's bytes: nothing changed
            self.assertEqual(many.finish(), ({}, {}))
        both = os.environ.get("NTG1_FINISH") == "both"          # then the old way encodes them once more
        self.assertEqual(forked, [last - first + 1] * (3 if both else 2))       # decoded and encoded apart
        self.assertEqual(one.finish(), ({}, {}))


class MonacoMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.support import disc, member, member_range, require_iso
        from ntg1 import gdb as G
        from ntg1.model_xac import from_xac
        from ntg1.osm_xac import tile_sides
        require_iso()
        name = "ED722_15_v32a.gdb"
        head = member_range(name, 0, 0x14000)

        def read(off, n):
            return head[off:off + n] if off + n <= len(head) else member_range(name, off, n)
        cls.g = G.GdbFile(read, member(name).size)
        cls.area = gc.Area([tile_sides(disc(), "ED722_MO00")])
        model = from_xac(disc(), ["ED722_MO00_1.xac"])
        cls.roads = [(model.nodes[l.start], model.nodes[l.end], l.source["word"], tuple(l.source["pair"] or ()), None)
                     for l in model.links.values()]

    def test_clusters_in_processes_of_their_own_give_the_same_tiles(self):
        import multiprocessing
        from unittest import mock
        if "fork" not in multiprocessing.get_all_start_methods():
            self.skipTest("no fork here: the map's tiles are built in one process")
        x0, y0, x1, y1 = gc.area_box(self.area)
        layer, wide = self.g.layer(0), 0
        while len(self.g.clusters_in(layer, x0 - wide, y0, x1 + wide, y1)) < 3:     # a strip through Monaco
            wide += 20000
        box = (x0 - wide, y0, x1 + wide, y1)
        segs = gc.segments(self.roads, {})
        one, shares = {}, []
        tiles = gc.rebuild_area(self.g, segs, self.area, box, layers=(0, 1), report=one, part=shares.append)
        self.assertAlmostEqual(sum(shares), 2.0)                # each layer's clusters: all of it
        with mock.patch.object(gc, "TILES_A_JOB", 1):           # every cluster a job
            many, lines = {}, []
            apart = gc.rebuild_area(self.g, segs, self.area, box, layers=(0, 1), report=many, workers=3,
                                    progress=lines.append)
        self.assertGreaterEqual(one[0]["tiles"], 3)
        self.assertEqual(list(apart.items()), list(tiles.items()))      # the same tiles in the same order
        self.assertEqual([list(many[k].items()) for k in many], [list(one[k].items()) for k in one])
        self.assertTrue(any(l.startswith("memory: ") for l in lines), lines)   # the jobs ran apart

    def test_shield_letters_from_clusters_in_processes_of_their_own(self):
        import multiprocessing
        from types import SimpleNamespace
        from unittest import mock
        if "fork" not in multiprocessing.get_all_start_methods():
            self.skipTest("no fork here: the shields are read in one process")
        x0, y0, x1, y1 = gc.area_box(self.area)
        layer, wide = self.g.layer(0), 0
        while len(self.g.clusters_in(layer, x0 - wide, y0, x1 + wide, y1)) < 3:     # a strip through Monaco
            wide += 20000
        box = (x0 - wide, y0, x1 + wide, y1)
        everywhere = SimpleNamespace(inside=lambda p: True)
        one = gc.shield_letters(self.g, box, everywhere)
        self.assertTrue(one)                                    # the strip has numbered roads
        with mock.patch.object(gc, "TILES_A_JOB", 1):           # every cluster a job
            self.assertEqual(list(gc.shield_letters(self.g, box, everywhere, workers=3).items()), list(one.items()))

    def test_monaco_from_its_own_roads(self):
        from ntg1 import gdb as G
        from ntg1.model import distance_m
        box = gc.area_box(self.area)
        report = {}
        tiles = gc.rebuild_area(self.g, gc.segments(self.roads, {}), self.area, box, layers=(0, 1), report=report)
        self.assertGreaterEqual(len(tiles), 4)
        layer = self.g.layer(0)
        km = {"old": Counter(), "new": Counter()}
        for (li, ci, key), data in tiles.items():
            if li != 0:
                continue
            entries, dictionary = self.g.cluster(layer, ci)
            e = next(e for e in entries if e.key == key)
            origin = self.g.tile_origin(layer, e)
            before = G.parse_tile_elements(self.g.read(e.offset, e.size), e.bits)
            after = G.parse_tile_elements(data, e.bits)
            others = lambda els: [(x.form, x.attribute, x.points) for x in els if not gc.is_road(x)]
            self.assertEqual(others(before), others(after))             # areas, other lines and points stay
            for which, els in (("old", before), ("new", after)):
                for x in els:
                    pts = [(origin[0] + px, origin[1] + py) for px, py, _ in x.points]
                    if gc.is_road(x) and all(self.area.inside(p) for p in pts):
                        km[which][x.attribute & 0xFF] += sum(distance_m(a, b) for a, b in zip(pts, pts[1:])) / 1000
        self.assertGreater(sum(km["old"].values()), 40)
        self.assertLess(abs(sum(km["new"].values()) - sum(km["old"].values())), 0.05 * sum(km["old"].values()))
        self.assertEqual(report[0]["old_kept"] > 0, True)               # the French roads around stay


if __name__ == "__main__":
    unittest.main()
