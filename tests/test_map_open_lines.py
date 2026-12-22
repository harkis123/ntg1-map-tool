"""The map gets no road line that passes a point twice: the original has none, and a
roundabout is open lines between its arms (docs/ROUNDABOUTS.md). Synthetic coordinates
only."""
from __future__ import annotations

import math
import unittest

from ntg1 import gdb_country as gc


def seg(a, b, name=None, sign=0, cat=3):
    return (a, b, cat, 0, sign, name, (), False, False, False)


def ring(n=7, r=13, name="RING"):
    """A small one-way ring of ``n`` straight pieces round (1000, 1000), counter-clockwise."""
    pts = [(1000 + round(r * math.cos(2 * math.pi * k / n)), 1000 + round(r * math.sin(2 * math.pi * k / n))) for k in range(n)]
    return pts, [seg(pts[k], pts[(k + 1) % n], name, 1) for k in range(n)]


class OpenLineTests(unittest.TestCase):
    def check(self, segs, lines):
        for l in lines:
            self.assertEqual(len(set(l[5])), len(l[5]), "a line passes a point twice: %r" % (l[5],))
        # every piece of road is drawn exactly once
        drawn = sorted(tuple(sorted(pq)) for l in lines for pq in zip(l[5], l[5][1:]))
        self.assertEqual(drawn, sorted(tuple(sorted(s[:2])) for s in segs))

    def test_a_roundabout_is_two_open_lines_between_its_arms(self):
        pts, segs = ring()
        arms = [0, 2, 3, 5]                                     # four arms, two-way, same name as the ring
        segs += [seg(pts[k], (pts[k][0] + 20 * (pts[k][0] - 1000), pts[k][1] + 20 * (pts[k][1] - 1000)), "RING") for k in arms]
        lines = gc.chains(segs, with_direction=True)
        self.check(segs, lines)
        on_ring = [l for l in lines if l[2] == 1]               # the one-way lines: the ring
        self.assertEqual(len(on_ring), 2)
        for l in on_ring:                                       # each from an arm to an arm, driven along its points
            self.assertIn(l[5][0], [pts[k] for k in arms])
            self.assertIn(l[5][-1], [pts[k] for k in arms])
            i, j = pts.index(l[5][0]), pts.index(l[5][1])
            self.assertEqual(j, (i + 1) % len(pts))
        self.assertEqual(sorted(len(l[5]) - 1 for l in on_ring), [3, 4])
        # the layer's lines keep the one-way bit on both pieces
        self.assertEqual(sum(1 for a, _, p, _ in gc.layer_lines(segs, 0, 0) if a & 0x200), 2)

    def test_a_ring_without_arms_and_a_two_piece_ring(self):
        pts, segs = ring(5)
        lines = gc.chains(segs, with_direction=True)
        self.check(segs, lines)
        self.assertEqual(len(lines), 2)
        two = [seg((0, 0), (30, 0), "R", 1), seg((30, 0), (0, 0), "R", 1)]     # two links between the same two nodes
        lines = gc.chains(two, with_direction=True)
        self.assertEqual(sorted(l[5] for l in lines), [[(0, 0), (30, 0)], [(30, 0), (0, 0)]])

    def test_a_street_that_comes_back_to_itself(self):
        # a stem and a loop at its end, all one street: the loop is cut where the stem joins and once more
        loop = [(100, 0), (150, 40), (200, 0), (150, -40)]
        segs = [seg((0, 0), (100, 0), "S")] + [seg(loop[k], loop[(k + 1) % 4], "S") for k in range(4)]
        lines = gc.chains(segs, with_direction=False)
        self.check(segs, lines)
        self.assertEqual(gc.open_lines([(0, 0), (1, 0), (2, 0)]), [[(0, 0), (1, 0), (2, 0)]])    # a plain line stays


if __name__ == "__main__":
    unittest.main()


class PackedTests(unittest.TestCase):
    """The map's lines chained in arrays (a country's: ``Segments``, ``packed_chains``,
    ``Lines``) are the lists' lines, one for one."""

    def town(self, seed: int, n: int = 900) -> list:
        """Streets on a grid of nodes with a few names, categories, one-ways, bridges,
        roundabouts, double links and map-only pieces: forks and loops of every kind."""
        import random
        rnd = random.Random(seed)
        node = lambda: (5000 + 40 * rnd.randrange(14), -3000 + 40 * rnd.randrange(14))
        names = [None, None, "RUE A", "RUE B", "ALLEE C", "RING"]
        numbers = [(), (), (), (("W", "N7"),), (("W", "N7"), ("V", "A1"))]
        out = []
        for _ in range(n):
            a = node()
            b = (a[0] + 40 * rnd.choice((-1, 0, 1)), a[1] + 40 * rnd.choice((-1, 0, 1)))
            if a == b:
                continue
            extra = rnd.random() < 0.1
            out.append((a, b, rnd.choice((0, 1, 2, 3, 4, 4, 6, 7)), rnd.choice((0, 0, 0, 0x800, 0x1000)),
                        rnd.choice((0, 0, 1, -1)), rnd.choice(names), () if extra else rnd.choice(numbers),
                        rnd.random() < 0.1, rnd.random() < 0.1, extra))
        pts, more = ring()
        return out + more + [seg(pts[k], (pts[k][0] + 300, pts[k][1]), "RING") for k in (0, 3)]

    def test_segments_read_like_the_list(self):
        segs = self.town(1)
        packed = gc.Segments(segs)
        self.assertEqual(len(packed), len(segs))
        self.assertEqual(list(packed), segs)
        self.assertEqual(packed[17], segs[17])

    def test_even_categories(self):
        segs = [s for s in self.town(2) if not s[9]]
        packed = gc.Segments(segs)
        packed.even_categories()
        self.assertEqual(list(packed), gc._even_categories(segs))
        self.assertNotEqual(list(packed), segs)

    def test_an_ordinary_piece_of_a_motorways_number_is_no_motorway(self):
        piece = lambda x, y, cat, ramp=False: ((x, 0), (y, 0), cat, 0, 0, None, (("¸", "E85"),), False, ramp, False)
        segs = [piece(0, 9000, 0), piece(9000, 9500, 1), piece(9500, 9900, 3), piece(9900, 9950, 3, ramp=True),
                piece(9950, 9990, 7)]
        self.assertEqual([s[2] for s in gc._even_categories(segs)], [0, 1, 1, 3, 7])
        packed = gc.Segments(segs)
        packed.even_categories()
        self.assertEqual(list(packed), gc._even_categories(segs))

    def test_chains_are_the_lists(self):
        for seed in range(6):
            segs = self.town(seed, 300 + 250 * seed)
            for with_direction in (True, False):
                want = gc.chains(segs, with_direction)
                self.assertEqual(list(gc.packed_chains(gc.Segments(segs), with_direction=with_direction)), want)
            some = [s for s in segs if s[2] <= 2]
            plain = [s[:3] + (s[3] & ~0x1000, s[4], None) + s[6:] for s in some]
            got = gc.packed_chains(gc.Segments(segs), 2, True, False)
            self.assertEqual(list(got), gc.chains(plain, False))
            for shortest, speck in ((0.0, 300.0), (60.0, 300.0), (200.0, 90.0)):
                self.assertEqual(list(got.without_loose_ends(shortest, speck)),
                                 gc._without_loose_ends(gc.chains(plain, False), shortest, speck))

    def test_layer_lines_are_the_lists(self):
        for seed in (3, 4):
            segs = self.town(seed, 1200)
            for layer, shift in enumerate((0, 3, 5, 7, 8)):
                want = gc.layer_lines(segs, layer, shift)
                got = gc.layer_lines(gc.Segments(segs), layer, shift)
                self.assertIsInstance(got, gc.Lines)
                self.assertEqual(list(got), want)
                self.assertEqual((len(got), got.points()), (len(want), sum(len(l[2]) for l in want)))
                a, b = gc._Index(want, 320), gc._Index(got, 320)
                self.assertEqual(a.grid, b.grid)
                self.assertEqual(a.in_box((5000, -3000, 5200, -2800)), b.in_box((5000, -3000, 5200, -2800)))
            self.assertTrue(gc.layer_lines(gc.Segments(segs), 0, 0)[0])
