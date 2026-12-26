"""GDB road polylines generated from the road model (ntg1/gdb_generate.py)."""
from __future__ import annotations

import math
import unittest
from collections import Counter

from ntg1 import gdb as G
from ntg1.gdb_generate import (Coverage, category, clip_polyline, encode_label, is_road, label_priority,
                               natural_name, regenerate_tile, road_attribute)
from ntg1.model import Link, RoadModel


class RuleTests(unittest.TestCase):
    def test_natural_name(self):
        self.assertEqual(natural_name("CENTRO DEL BOSCO, VIALE"), "VIALE CENTRO DEL BOSCO")
        self.assertEqual(natural_name("ABBAYE, RUE DE L"), "RUE DE L'ABBAYE")
        self.assertEqual(natural_name("ADELAIDE, RUE MARIE-"), "RUE MARIE-ADELAIDE")
        self.assertEqual(natural_name("GRANDE RUE"), "GRANDE RUE")

    def test_attribute(self):
        one_way = Link(1, 1, 2, functional_class=3, direction="forward", tunnel=True)
        self.assertEqual(road_attribute(one_way, True, 3), 0x400000 | 3 << 17 | 0x800 | 0x200 | 2)
        self.assertEqual(road_attribute(one_way, False, 0) & 0x600, 0x400)
        self.assertEqual(category(Link(1, 1, 2, functional_class=5, restricted=True)), 6)
        self.assertEqual(category(Link(1, 1, 2, functional_class=6, direction="closed")), 7)
        self.assertEqual(road_attribute(Link(1, 1, 2, functional_class=6, direction="closed"), True, 0) & 0x300000,
                         0x300000)
        self.assertEqual([label_priority(m) for m in (50, 200, 3000)], [1, 2, 7])

    def test_clip(self):
        box = (0, 0, 100, 100)
        self.assertEqual(clip_polyline([(-50, 50), (50, 50), (150, 50)], box), [[(0, 50), (50, 50), (100, 50)]])
        pieces = clip_polyline([(10, 10), (10, 150), (20, 150), (20, 10)], box)
        self.assertEqual(pieces, [[(10, 10), (10, 100)], [(20, 100), (20, 10)]])

    def test_nordic_letters_taken_by_dictionary_tokens(self):
        tokens = {0xC6: b"EN", 0xD8: b"ER", 0xE6: b"VE", 0xF8: b"GA"}
        label = "SØNDER ÆRØ øst æble"
        self.assertEqual(G.expand_tokens(encode_label(label, tokens), tokens), b"SONDER AERO ost aeble")
        self.assertEqual(encode_label(label, {}), label.encode("latin-1"))
        lower = {**tokens, ord("a"): b"ZZ", ord("o"): b"XY"}
        self.assertEqual(encode_label("æø", lower), b"AEO")
        self.assertEqual(encode_label("Æ", {**tokens, ord("E"): b"ZZ"}), b"")
        self.assertEqual(encode_label("SØ", {0xD8: b"ER", ord("O"): b"ZZ"}), b"S")

    def test_label_tokens(self):
        dictionary = {0xC9: b"XY"}                     # the byte of 'É' is a token here
        self.assertEqual(encode_label("ÉCOLE", dictionary), b"ECOLE")
        self.assertEqual(encode_label("RUE D’ITALIE", {}), b"RUE D'ITALIE")
        self.assertEqual(encode_label("ZXY", dictionary), b"Z\xc9")   # tokens used where they fit


class MonacoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.support import disc, member, member_range, require_iso
        from ntg1.model_xac import from_xac
        require_iso()
        gdb = "ED722_15_v32a.gdb"
        head = member_range(gdb, 0, 0x14000)

        def read(off, n):
            return head[off:off + n] if off + n <= len(head) else member_range(gdb, off, n)
        cls.g = G.GdbFile(read, member(gdb).size)
        cls.model = from_xac(disc(), ["ED722_MO00_1.xac"]).merge_chains()

    def test_regenerated_monaco_tile(self):
        layer = self.g.layer(0)
        entries, dictionary = self.g.cluster(layer, 1715)
        entry = next(e for e in entries if e.key == 0x0BA8120C)
        old = self.g.read(entry.offset, entry.size)
        new = regenerate_tile(self.g, 0, entry, dictionary, self.model)
        a, b = G.parse_tile_elements(old, entry.bits), G.parse_tile_elements(new, entry.bits)
        self.assertEqual([(e.form, e.attribute, e.points) for e in a if not is_road(e)],
                         [(e.form, e.attribute, e.points) for e in b if not is_road(e)])

        def length(elements):
            c = Counter()
            for e in elements:
                if is_road(e):
                    c[e.attribute & 0xFF] += sum(math.hypot(q[0] - p[0], q[1] - p[1])
                                                 for p, q in zip(e.points, e.points[1:]))
            return c
        la, lb = length(a), length(b)
        for cat in la:                                  # road length per category within 5 %
            self.assertAlmostEqual(lb[cat] / la[cat], 1.0, delta=0.05)
        strings = G.parse_tile_strings(new, dictionary)
        self.assertIn("BOULEVARD DU LARVOTTO", strings)
        cats = [e.attribute & 0xFF for e in b if is_road(e)]
        self.assertEqual(cats, sorted(cats, reverse=True))   # minor roads first, major on top

    def test_coverage(self):
        cov = Coverage(self.model)
        start = next(iter(self.model.links.values()))
        self.assertTrue(cov.near(self.model.nodes[start.start]))
        self.assertFalse(cov.near((round(7.2 * 72000), round(43.7 / 0.000009))))


if __name__ == "__main__":
    unittest.main()
