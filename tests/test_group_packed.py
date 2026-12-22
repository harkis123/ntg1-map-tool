"""The network of the levels over a group of tiles as arrays (``higher_levels.PackedGraph``,
``transit_marks``, ``osm_xac._group_selection_packed``) against the object form."""
from __future__ import annotations

import random
import unittest
from types import SimpleNamespace as NS

from ntg1 import higher_levels as hl
from ntg1 import native
from ntg1 import osm_xac as ox
from ntg1.local_records import GLink, Graph

TUNNEL = (0x0800,)
# classes 0 to 4, two-way; then one-way along, one-way against and closed
WORDS = [0x000910A0, 0x000910A1, 0x000910A2, 0x020110A3, 0x020110A4,
         0x000910A2 | 0x08, 0x020110A4 | 0x10, 0x020110A4 | 0x18]


def tables(rnd):
    return NS(primaryValues=[rnd.choice((10.0, 50.0, 77.0)) for _ in range(512)],
              auxiliaryValues=[rnd.choice((0.0, 3.0, 77.0)) for _ in range(8)])


def lattice(rnd, size=12):
    """A lattice with no two routes of the same cost (every node a little off its place),
    some tunnels, one-way and closed links, and border nodes on two sides."""
    links, xy = {}, {}
    for x in range(size):
        for y in range(size):
            xy[(x, y)] = (500.0 * x + rnd.uniform(-90, 90), 500.0 * y + rnd.uniform(-90, 90))
            for dx, dy in ((1, 0), (0, 1), (1, 1)):
                if x + dx < size and y + dy < size and rnd.random() < (0.9 if dx + dy == 1 else 0.15):
                    i = (x, y, dx, dy)
                    links[i] = GLink(i, (x, y), (x + dx, y + dy), rnd.choice(WORDS),
                                     TUNNEL if rnd.random() < 0.1 else ())
    border = {(0, y) for y in range(size)} | {(size - 1, y) for y in range(size)} | {(5, 0), (6, size - 1)}
    g = Graph(links, xy)
    g.border = {n for n in border if n in g.at}
    return g


def packed(g: Graph) -> hl.PackedGraph:
    net = hl.PackedGraph()
    number = {}
    for n in g.at:
        number[n] = net.node()
        net.place(number[n], *g.xy[n])
    at = {i: net.link(number[l.a], number[l.b], l.word, hl.is_tunnel(l)) for i, l in g.links.items()}
    net.border = {n: number[n] for n in g.border}
    net.forbidden = [(number[n], at[i], at[j]) for n, i, j in g.forbidden]
    return net


def turns(rnd, links, share):
    """A share of the turns between links that meet: {(node, from link, to link)}."""
    at = {}
    for i, l in links.items():
        for n in (l.a, l.b):
            at.setdefault(n, []).append(i)
    return {(n, i, j) for n, here in at.items() for i in here for j in here if i != j and rnd.random() < share}


def needs_library(test):
    if native.through_kept() is None:
        test.skipTest("the route search is not compiled (python3 -m ntg1 build-native)")


class TransitMarksTests(unittest.TestCase):
    def chosen(self, g, marks):
        return {i for i, m in zip(g.links, marks) if m}

    def test_the_links_of_the_object_form(self):
        needs_library(self)
        for seed in range(10):
            rnd = random.Random(seed)
            g, t = lattice(rnd), tables(rnd)
            for levels, avoid in ((hl.ALL_LEVELS, True), (hl.ALL_LEVELS, False), ((7,), False), ((7, 2), True)):
                want = hl.transit_links(g, t, levels, (hl.is_tunnel,) if avoid else ())
                got = hl.transit_marks(packed(g), t, levels, avoid)
                self.assertEqual(len(got), len(g.links))
                self.assertEqual(self.chosen(g, got), want, (seed, levels, avoid))
            self.assertGreater(len(want), 20)

    def test_forbidden_turns(self):
        needs_library(self)
        other = 0
        for seed in range(10):
            rnd = random.Random(400 + seed)
            g, t = lattice(rnd), tables(rnd)
            free = hl.transit_links(g, t, hl.ALL_LEVELS, (hl.is_tunnel,))
            g.forbidden = turns(rnd, g.links, 0.25)
            want = hl.transit_links(g, t, hl.ALL_LEVELS, (hl.is_tunnel,))
            self.assertEqual(self.chosen(g, hl.transit_marks(packed(g), t, hl.ALL_LEVELS, True)), want, seed)
            other += want != free
        self.assertEqual(other, 10)

    def test_links_of_no_length_and_links_due_north(self):
        """Seen from its far end a link of no length heads 0 as from its near end, not
        -180 (``Graph.heading``'s differences, each end its own): a route through one pays
        for no turn there. Poland's split tiles have such links at the split line; the
        array form took a dearer way round them and chose other links (Dec 18)."""
        needs_library(self)
        for seed in range(10):
            rnd = random.Random(100 + seed)
            g, t = lattice(rnd), tables(rnd)
            for x in (3, 7):                        # two columns in line: their links head due north
                for y in range(12):
                    g.xy[(x, y)] = (500.0 * x, g.xy[(x, y)][1])
            flat = [i for i in g.links if i[2:] == (1, 0) and i[0] not in (2, 3, 6, 7) and rnd.random() < 0.2]
            for x, y, _, _ in flat:                 # its far node where its near node is
                g.xy[(x + 1, y)] = g.xy[(x, y)]
            self.assertGreater(len(flat), 5)
            want = hl.transit_links(g, t, hl.ALL_LEVELS, (hl.is_tunnel,))
            net = packed(g)
            self.assertEqual(self.chosen(g, hl.transit_marks(net, t, hl.ALL_LEVELS, True)), want, seed)
            self.assertTrue(any(i in want for i in flat), seed)
        self.assertGreater(len(want), 20)

    def test_of_two_routes_of_one_cost_both_forms_take_the_same(self):
        """Roads drawn twice over the same nodes (a two-way road and a one-way one in
        Poland's PL07) make routes that cost the same to the last bit. Both forms take
        the links in the network's order, so both choose the same one, whatever the
        names' hashes are in this run: of two links that are the same, the first."""
        needs_library(self)
        decided = 0
        for seed in range(10):
            rnd = random.Random(200 + seed)
            g, t = lattice(rnd), tables(rnd)
            links, same = {}, []
            for i, l in g.links.items():            # a third of the links twice, some of those one-way
                name = ("tile %d" % (i[0] % 3), i)
                if rnd.random() < 0.35:
                    again = ("tile %d" % rnd.randrange(3), i + ("again",))
                    word = l.word | rnd.choice((0, 0, 0x08, 0x10))
                    pair = [(name, l.word), (again, word)]
                    rnd.shuffle(pair)
                    for n, w in pair:
                        links[n] = GLink(n, l.a, l.b, w, l.pair)
                    if word == l.word:
                        same.append((pair[0][0], pair[1][0]))
                else:
                    links[name] = GLink(name, l.a, l.b, l.word, l.pair)
            g2 = Graph(links, g.xy)
            g2.border = set(g.border)
            want = hl.transit_links(g2, t, hl.ALL_LEVELS, (hl.is_tunnel,), in_order=True)
            self.assertEqual(self.chosen(g2, hl.transit_marks(packed(g2), t, hl.ALL_LEVELS, True)), want, seed)
            for first, second in same:
                self.assertNotIn(second, want, seed)
                decided += first in want
        self.assertGreater(decided, 20)

    def test_in_threads_and_with_progress_the_same(self):
        needs_library(self)
        rnd = random.Random(77)
        g, t = lattice(rnd, 16), tables(rnd)
        plain = hl.transit_marks(packed(g), t, hl.ALL_LEVELS, True)
        saved = hl.WORKERS, hl.PROGRESS
        try:
            for workers in (1, 3):
                counts = {"done": 0, "added": 0}

                def hook(done=0, added=0):
                    counts["done"] += done
                    counts["added"] += added
                hl.WORKERS, hl.PROGRESS = workers, hook
                self.assertEqual(hl.transit_marks(packed(g), t, hl.ALL_LEVELS, True), plain)
                self.assertEqual(counts["done"], counts["added"])
                # the searches the object form counts
                counts["done"] = counts["added"] = 0
                hl.transit_links(g, t, hl.ALL_LEVELS, (hl.is_tunnel,))
                added = counts["added"]
                counts["done"] = counts["added"] = 0
                hl.transit_marks(packed(g), t, hl.ALL_LEVELS, True)
                self.assertEqual(counts["added"], added)
        finally:
            hl.WORKERS, hl.PROGRESS = saved

    def test_an_empty_network_and_one_without_border_nodes(self):
        needs_library(self)
        t = tables(random.Random(1))
        self.assertEqual(hl.transit_marks(hl.PackedGraph(), t, hl.ALL_LEVELS, True), b"")
        g = lattice(random.Random(2), 4)
        g.border = set()
        self.assertEqual(hl.transit_marks(packed(g), t, hl.ALL_LEVELS, True), bytes(len(g.links)))


def tiles(rnd, count=3, size=7):
    """Tiles in a row. Each has a lattice of its own; the nodes of its right column are
    the places of the next tile's left column, border nodes of both with slots at the
    levels ``slots`` gives them. The first tile's left column and the last one's right
    column lead out of the group. One more pair of nodes between two tiles is a new
    border pair (no slot), and one node a new border node towards a tile outside."""
    slots = {3: [0, 1, 0x8002, 1, 0x8002, 1, 0x8002, 0, 0], 4: [0, 1, 0x8002, 1, 0x8002, 1, 0x8002, 1, 0x8002],
             2: [0, 1, 0x8002, 1, 0x8002, 0, 0x8000, 0, 0x8000]}
    out, within = {}, {}
    column = [(6000 * 0 + rnd.randrange(-400, 400), 1000 * y + rnd.randrange(-300, 300)) for y in range(size)]
    for t in range(count):
        nodes, links, border = {}, {}, {}
        right = [(6000 * (t + 1) + rnd.randrange(-400, 400), 1000 * y + rnd.randrange(-300, 300))
                 for y in range(size)]
        for x in range(size):
            for y in range(size):
                n = 100 + x * size + y
                if x == 0:
                    nodes[n] = column[y]
                elif x == size - 1:
                    nodes[n] = right[y]
                else:
                    nodes[n] = (6000 * t + 1000 * x + rnd.randrange(-300, 300), 1000 * y + rnd.randrange(-300, 300))
                if x in (0, size - 1) and rnd.random() < 0.8:
                    border[n] = slots[rnd.choice((2, 3, 3, 4, 4))]
                for dx, dy in ((1, 0), (0, 1)):
                    if t and x == 0 and dx == 0:
                        # a road along the shared column is in one of the two tiles only:
                        # in both it is two links of one cost between the same two nodes,
                        # and which of them a route takes depends on the links' order (in
                        # the object form on the hashes of the tiles' names, so on the run)
                        continue
                    if x + dx < size and y + dy < size and rnd.random() < 0.9:
                        links[len(links) * 3 + 1] = NS(a=n, b=100 + (x + dx) * size + y + dy, word=rnd.choice(WORDS),
                                                       pair=TUNNEL if rnd.random() < 0.1 else ())
        # the two columns' borders agree between neighbours: a place is a border node of both
        if out:
            before = out["T%d" % (t - 1)]
            for y in range(size):
                left, far = 100 + y, 100 + (size - 1) * size + y
                if far in before.border:
                    border[left] = before.border[far]
                else:
                    border.pop(left, None)
        out["T%d" % t] = NS(nodes=nodes, links=links, border=border, forbidden=set())
        within["T%d" % t] = {i for i in links if rnd.random() < 0.9}
        column = right
    return out, within


class GroupSelectionTests(unittest.TestCase):
    def test_the_links_of_the_object_form(self):
        needs_library(self)
        size = 7
        some = other = 0
        for seed in range(12):
            rnd = random.Random(seed)
            group, within = tiles(rnd, size=size)
            t = tables(rnd)
            # a new border pair between T0 and T1 where neither has a slot, and new border
            # nodes that lead out of the group
            far, left = 100 + (size - 1) * size + 3, 100 + 3
            group["T0"].border[far] = list(ox.NEW_BORDER_TAIL)
            group["T1"].border[left] = list(ox.NEW_BORDER_TAIL)
            joins = [(("T0", far), ("T1", left)), (("T9", 1), ("T1", 2))]
            also = [("T1", 100 + 3 * size + 3), ("T2", 100 + 2 * size + 1), ("T7", 5), ("T0", 99999)]
            for level in (2, 3, 4):
                for j, a in ((joins, also), ((), ()), (joins, ()), ((), also)):
                    want = ox.group_selection(group, t, level, within, j, a, packed=False)
                    got = ox.group_selection(group, t, level, within, j, a, packed=True)
                    self.assertEqual(got, want, (seed, level))
                    some += sum(map(len, want.values()))
            part = {k: group[k] for k in ("T1", "T2")}
            self.assertEqual(ox.group_selection(part, t, 3, within, joins, also, packed=True),
                             ox.group_selection(part, t, 3, within, joins, also, packed=False))
            free = ox.group_selection(group, t, 3, within, joins, also)
            for tile in group.values():                 # some turns of links the level does not have, too
                tile.forbidden = turns(rnd, tile.links, 0.2)
            want = ox.group_selection(group, t, 3, within, joins, also, packed=False)
            self.assertEqual(ox.group_selection(group, t, 3, within, joins, also, packed=True), want, seed)
            other += want != free
        self.assertGreater(some, 2000)
        self.assertGreater(other, 8)

    def test_the_default_is_the_array_form_with_the_library(self):
        needs_library(self)
        rnd = random.Random(5)
        group, within = tiles(rnd)
        t = tables(rnd)
        seen = []
        saved = ox._group_selection_packed
        ox._group_selection_packed = lambda *a: seen.append(1) or saved(*a)
        try:
            ox.group_selection(group, t, 3, within)
            self.assertEqual(seen, [1])
            native._LIB, native._TRIED = None, True         # no library: the object form
            ox.group_selection(group, t, 3, within)
            self.assertEqual(seen, [1])
        finally:
            ox._group_selection_packed = saved
            native.reset()


class GroupTileTests(unittest.TestCase):
    def test_packed_and_opened(self):
        """A tile's group data is its border nodes and the pickles of its nodes and
        links: read, they are the tile's; ``keep`` leaves a level's links, their nodes,
        the border nodes and the first node; a job hands it on as it is."""
        import pickle
        rnd = random.Random(3)
        group, within = tiles(rnd)
        tile, links = group["T1"], within["T1"]
        g = ox._GroupTile(tile, set(tile.links))
        self.assertEqual(g.count, len(tile.links))
        self.assertEqual(list(g.links), list(tile.links))
        self.assertEqual({i: (l.a, l.b, l.word, l.pair) for i, l in g.links.items()},
                         {i: (l.a, l.b, l.word, l.pair) for i, l in tile.links.items()})
        self.assertEqual(list(g.nodes.items()), list(tile.nodes.items()))
        self.assertEqual(g.border, tile.border)
        self.assertIsNot(g.border[next(iter(g.border))], tile.border[next(iter(tile.border))])
        g.border[next(iter(g.border))][4] |= 1                  # the search marks a tail: it stays
        sent = pickle.loads(pickle.dumps(g))
        self.assertEqual((sent.border, sent.packed_nodes, sent.packed_links), (g.border, g.packed_nodes, g.packed_links))
        some = set(sorted(links)[::4])
        g.keep(some)
        self.assertEqual(list(g.links), [i for i in tile.links if i in some])
        need = {n for i in some for n in (tile.links[i].a, tile.links[i].b)} | set(tile.border) | {next(iter(tile.nodes))}
        self.assertEqual(list(g.nodes.items()), [(n, xy) for n, xy in tile.nodes.items() if n in need])
        self.assertEqual(next(iter(g.nodes)), next(iter(tile.nodes)))
        before = g.packed_links
        g.keep(set(tile.links))                                 # not fewer: as it is
        self.assertIs(g.packed_links, before)

    def test_the_search_over_packed_tiles_is_the_search_over_the_tiles(self):
        needs_library(self)
        for seed in (1, 2, 3):
            rnd = random.Random(seed)
            group, within = tiles(rnd)
            t = tables(rnd)
            for tile in group.values():
                tile.forbidden = turns(rnd, tile.links, 0.1)
            packed_tiles = {k: ox._GroupTile(tile, set(tile.links)) for k, tile in group.items()}
            for form in (True, False):
                want = ox.group_selection(group, t, 3, within, packed=form)
                self.assertEqual(ox.group_selection(packed_tiles, t, 3, within, packed=form), want)
            for k, tile in packed_tiles.items():
                tile.keep(want[k])
                self.assertEqual(tile.forbidden, {f for f in group[k].forbidden if f[1] in want[k] and f[2] in want[k]})
            self.assertEqual(ox.group_selection(packed_tiles, t, 4, want), ox.group_selection(group, t, 4, want))


class RefreshTests(unittest.TestCase):
    def test_a_library_older_than_its_source_is_compiled_again(self):
        """Only the decision is tested (the build is replaced): nothing to do without a
        library, with one as new as its source, or with the search turned off."""
        import os
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            lib, src, other = os.path.join(d, "lib.so"), os.path.join(d, "route_search.c"), os.path.join(d, "more.c")
            built = []
            with mock.patch.object(native, "library_path", lambda directory=None: lib), \
                    mock.patch.object(native, "SOURCE", src), mock.patch.object(native, "MORE_SOURCES", [other]), \
                    mock.patch.object(native, "build", lambda: built.append(1)):
                open(src, "w").close()
                open(other, "w").close()
                os.utime(other, (500, 500))
                self.assertIsNone(native.refresh())                 # no library: left without
                open(lib, "w").close()
                os.utime(lib, (2000, 2000))
                os.utime(src, (1000, 1000))
                self.assertIsNone(native.refresh())                 # newer than its source
                os.utime(src, (3000, 3000))
                with mock.patch.dict(os.environ, {"NTG1_NATIVE": "0"}):
                    self.assertIsNone(native.refresh())
                self.assertEqual(built, [])
                self.assertIn("compiled again", native.refresh())
                self.assertEqual(built, [1])
                os.utime(src, (1000, 1000))
                self.assertIsNone(native.refresh())
                os.utime(other, (3000, 3000))                       # any of its sources
                self.assertIn("compiled again", native.refresh())
                self.assertEqual(built, [1, 1])

                def fails():
                    raise RuntimeError("no compiler")
                with mock.patch.object(native, "build", fails):
                    self.assertIn("run in Python", native.refresh())


if __name__ == "__main__":
    unittest.main()
