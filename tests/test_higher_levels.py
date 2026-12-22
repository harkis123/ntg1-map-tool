"""Higher routing levels: reference paths and the transit selection (ntg1/higher_levels.py)."""
from __future__ import annotations

import unittest
from struct import pack

from tests.support import require_iso

from ntg1 import higher_levels as hl
from ntg1 import native
from ntg1.local_records import GLink, Graph, travel

LOCAL = 0x020110A4          # class 4, two-way
MAIN = 0x000910A2           # class 2, two-way


class Tables:
    primaryValues = [50] * 512
    auxiliaryValues = [77] * 8


def grid_graph():
    """A main road west-east through nodes 0..4 between two border nodes, a slower detour
    over node 9 and a cul-de-sac at node 2."""
    links = {i: GLink(i, i, i + 1, MAIN) for i in range(4)}
    xy = {i: (1000.0 * i, 0.0) for i in range(5)}
    links["up"] = GLink("up", 1, 9, LOCAL)
    links["down"] = GLink("down", 9, 3, LOCAL)
    links["stub"] = GLink("stub", 2, 8, LOCAL)
    xy[9], xy[8] = (2000.0, 1500.0), (2000.0, -400.0)
    return Graph(links, xy, border={0, 4})


class RuleTests(unittest.TestCase):
    def test_transit_is_the_through_route_only(self):
        g = grid_graph()
        self.assertEqual(hl.transit_links(g, Tables), {0, 1, 2, 3})

    def test_one_way_blocks_a_route(self):
        g = grid_graph()
        g.links[1].word |= 0x10              # one-way to -> from: no way east over the main road
        used = hl.transit_links(g, Tables)
        self.assertIn("up", used)             # east goes over the detour
        self.assertIn(1, used)                # west still uses the main road

    def test_levels_and_options_add_alternatives(self):
        g = grid_graph()
        for i in range(4):
            g.links[i].word = (g.links[i].word & ~0xE0) | 0xE0     # main road slowest speed class
        tables = type("T", (), {"primaryValues": [10 if (k & 7) == 0 else 500 for k in range(512)],
                                "auxiliaryValues": [0] * 8})
        g.links["up"].word &= ~0xE0                                 # fast local detour
        g.links["down"].word &= ~0xE0
        plain = hl.transit_links(g, tables)
        self.assertIn("up", plain)
        self.assertNotIn(1, plain)                                  # the detour beats the main road
        self.assertEqual(hl.transit_links(g, tables, hl.ALL_LEVELS), {0, 1, 2, 3, "up", "down"})
        g2 = grid_graph()
        g2.links[1].pair = (0x8800, 0)                              # a tunnel on the main road
        self.assertEqual(hl.transit_links(g2, Tables), {0, 1, 2, 3})
        self.assertEqual(hl.transit_links(g2, Tables, avoid=(hl.is_tunnel,)), {0, 1, 2, 3, "up", "down"})

    def test_no_route_makes_a_forbidden_turn(self):
        """The router obeys the node records, so a level that holds only the way with the
        forbidden turn sends it past the junction: Vilnius to Siauliai went 22 km round the
        bypass of Panevezys, whose loop slip roads level 2 had left out for a shorter way
        that turned back over a turn OSM forbids."""
        for off in (False, True):
            g = grid_graph()
            g.forbidden = {(1, 0, 1)}                               # no way on along the main road at node 1, east
            saved = native._LIB, native._TRIED
            try:
                if off:
                    native._LIB, native._TRIED = None, True         # the Python search
                self.assertEqual(hl.transit_links(g, Tables), {0, 1, 2, 3, "up", "down"})
                g.forbidden |= {(1, 1, 0)}                          # nor back: the main road from 1 to 3 is off
                self.assertEqual(hl.transit_links(g, Tables), {0, 3, "up", "down"})
                g.forbidden |= {(1, 0, "up")}                       # east there is no way at all, west there is
                self.assertEqual(hl.transit_links(g, Tables), {0, 3, "up", "down"})
                g.forbidden |= {(3, 3, "down")}
                self.assertEqual(hl.transit_links(g, Tables), set())
            finally:
                native._LIB, native._TRIED = saved

    def test_a_link_with_both_ends_at_the_node_has_no_forbidden_turn(self):
        g = grid_graph()
        g.links["loop"] = GLink("loop", 2, 2, LOCAL)
        g = Graph(g.links, g.xy, g.border, {(2, "loop", 1), (2, 1, "loop"), (2, 1, 2), (2, "gone", 1), (4, 1, 2)})
        self.assertEqual(hl.banned_after(g), {(1, 0): {2}})

    def test_the_searches_agree_with_forbidden_turns(self):
        """``_best_routes``, ``_Search`` and the compiled search on lattices where a third of
        the turns is forbidden: the same links, and no forbidden turn on a cheapest route."""
        import random
        for seed in range(6):
            rnd = random.Random(300 + seed)
            links, xy = {}, {}
            for x in range(10):
                for y in range(10):
                    xy[(x, y)] = (500.0 * x + rnd.choice((0, 0, 40, -70)), 500.0 * y + rnd.choice((0, 0, 30)))
                    for dx, dy in ((1, 0), (0, 1), (1, 1)):
                        if x + dx < 10 and y + dy < 10 and rnd.random() < (0.95 if dx + dy == 1 else 0.2):
                            i = (x, y, dx, dy)
                            links[i] = GLink(i, (x, y), (x + dx, y + dy), rnd.choice((LOCAL, MAIN, MAIN, LOCAL | 0x10, MAIN | 0x08)))
            g = Graph(links, xy)
            g.border = {n for n in xy if n[0] in (0, 9) and n in g.at}
            g.forbidden = {(n, i, j) for n, here in g.at.items() for i, _ in here for j, _ in here if i != j and rnd.random() < 0.33}
            cost = hl.link_costs(g, Tables)
            search = hl._Search(g, cost, Tables.auxiliaryValues)
            nodes = sorted(g.border, key=str)
            free = Graph(links, xy, g.border)
            for source in nodes:
                dist, prev = hl._best_routes(g, cost, Tables.auxiliaryValues, source)
                self.assertEqual(search.best_routes(source), (dist, prev))
                for (j, f), (i, e) in prev.items():
                    self.assertNotIn((links[i].node(1 - e), i, j), g.forbidden)
            python = search.through(nodes, nodes)
            self.assertNotEqual(python, hl._Search(free, cost, Tables.auxiliaryValues).through(nodes, nodes))
            if native.library() is not None:
                compiled = hl._NativeSearch(native.library(), g, cost, Tables.auxiliaryValues)
                self.assertEqual(compiled.through(nodes, nodes), python, seed)

    def test_shared_search_is_the_plain_search(self):
        """``_Search`` (turn data computed once, the searches spread over workers) finds the
        same costs, predecessors and links as ``_best_routes`` from every border node, ties
        included: a lattice of equal links has many routes of the same cost."""
        import random
        rnd = random.Random(7)
        links, xy = {}, {}
        for x in range(8):
            for y in range(8):
                xy[(x, y)] = (500.0 * x + rnd.choice((0, 0, 40)), 500.0 * y)
                for dx, dy in ((1, 0), (0, 1)):
                    if x + dx < 8 and y + dy < 8 and rnd.random() < 0.9:
                        word = rnd.choice((LOCAL, MAIN, LOCAL | 0x10, MAIN | 0x08))
                        links[(x, y, dx)] = GLink((x, y, dx), (x, y), (x + dx, y + dy), word)
        g = Graph(links, xy, border={(0, y) for y in range(8)} | {(7, y) for y in range(8)} | {(3, 0), (4, 7)})
        cost = hl.link_costs(g, Tables)
        search = hl._Search(g, cost, Tables.auxiliaryValues)
        border = sorted((n for n in g.border if n in g.at), key=str)
        for source in border:
            self.assertEqual(search.best_routes(source), hl._best_routes(g, cost, Tables.auxiliaryValues, source))
        plain = set()
        for source in border:
            dist, prev = hl._best_routes(g, cost, Tables.auxiliaryValues, source)
            for target in border:
                arrivals = [(i, 1 - e) for i, e in g.at[target] if (i, 1 - e) in dist and target != source]
                state = min(arrivals, key=lambda st: dist[st]) if arrivals else None
                while state is not None:
                    plain.add(state[0])
                    state = prev.get(state)
        self.assertEqual(search.through(border, border), plain)
        saved = hl.WORKERS, hl.PARALLEL_FROM
        hl.WORKERS, hl.PARALLEL_FROM = 3, 1
        try:
            self.assertEqual(hl._through_routes(g, cost, Tables.auxiliaryValues), plain)
        finally:
            hl.WORKERS, hl.PARALLEL_FROM = saved

    def test_forked_searches_only_as_many_as_the_memory_holds(self):
        # each forked search may come to copy what the process holds: the worker count goes
        # by the cores, this pool by the memory that is free
        from unittest import mock
        from ntg1 import memory
        g = 1 << 30
        saved = hl.WORKERS
        hl.WORKERS = 7
        try:
            for own, free, want in ((2 * g, 20 * g, 7), (2 * g, 9 * g, 4), (4 * g, 3 * g, 1), (None, 3 * g, 7),
                                    (2 * g, None, 7), (0, 0, 7)):
                with mock.patch.object(memory, "footprint", lambda own=own: own), \
                        mock.patch.object(memory, "available", lambda free=free: free):
                    self.assertEqual(hl._processes(), want, (own, free))
        finally:
            hl.WORKERS = saved

    def test_compiled_search_is_the_python_search(self):
        """The compiled search (``native``, when built) finds the same links as the Python
        one on lattices full of equal-cost routes and bends, alone and in threads."""
        import random
        from ntg1 import native
        lib = native.library()
        if lib is None:
            self.skipTest("the route search is not compiled (python3 -m ntg1 build-native)")
        for seed in range(12):
            rnd = random.Random(seed)
            links, xy = {}, {}
            for x in range(12):
                for y in range(12):
                    xy[(x, y)] = (500.0 * x + rnd.choice((0, 0, 40, -70)), 500.0 * y + rnd.choice((0, 0, 30)))
                    for dx, dy in ((1, 0), (0, 1), (1, 1)):
                        if x + dx < 12 and y + dy < 12 and rnd.random() < (0.9 if dx + dy == 1 else 0.15):
                            word = rnd.choice((LOCAL, MAIN, LOCAL | 0x10, MAIN | 0x08, LOCAL | 0x18))
                            links[(x, y, dx, dy)] = GLink((x, y, dx, dy), (x, y), (x + dx, y + dy), word)
            border = {(0, y) for y in range(12)} | {(11, y) for y in range(12)} | {(5, 0), (6, 11)}
            g = Graph(links, xy, border=border)
            tables = type("T", (), {"primaryValues": [rnd.choice((10, 50, 77)) for _ in range(512)],
                                    "auxiliaryValues": [rnd.choice((0, 3, 77)) for _ in range(8)]})
            cost = hl.link_costs(g, tables)
            nodes = sorted((n for n in g.border if n in g.at), key=str)
            g.border = set(nodes)                       # as transit_links gives it
            python = hl._Search(g, cost, tables.auxiliaryValues).through(nodes, nodes)
            compiled = hl._NativeSearch(lib, g, cost, tables.auxiliaryValues)
            self.assertEqual(compiled.through(nodes, nodes), python, seed)
            saved = hl.WORKERS
            hl.WORKERS = 3
            try:
                self.assertEqual(hl._through_native(lib, g, cost, tables.auxiliaryValues), python, seed)
            finally:
                hl.WORKERS = saved

    def test_compiled_search_on_a_disc_tile(self):
        require_iso()
        from ntg1 import native
        from ntg1.costs import CostTables
        from ntg1.geometry import GeometryDecoder
        from tests.support import disc
        if native.library() is None:
            self.skipTest("the route search is not compiled (python3 -m ntg1 build-native)")
        d = disc()
        g = Graph.from_decoded(GeometryDecoder.decode(d, next(m for m in d.members if m.name == "ED722_MO00_1.xac")))
        tables = CostTables.decode(d)
        fast = hl.transit_links(g, tables, hl.ALL_LEVELS, (hl.is_tunnel,))
        try:
            native._LIB, native._TRIED = None, True             # the Python search
            slow = hl.transit_links(g, tables, hl.ALL_LEVELS, (hl.is_tunnel,))
        finally:
            native.reset()
        self.assertEqual(fast, slow)
        self.assertGreater(len(fast), 1000)

    def test_merging(self):
        g = grid_graph()
        runs = hl.merged_links(g, {0, 1, 2, 3})
        self.assertEqual(runs, [[(0, 0), (1, 0), (2, 0), (3, 0)]])
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 4})
        g.links[3].word = (MAIN & ~7) | 1    # the class changes at node 3
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 3, 4})
        self.assertEqual(len(hl.merged_links(g, {0, 1, 2, 3})), 2)
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3, "up", "down"}), {0, 1, 3, 4})

    def test_a_run_ends_where_the_kind_of_road_changes(self):
        g = grid_graph()
        for bits in (0x400, 0x2000, 0x1000000, 0x40000):        # slip road, separate carriageway, highest level, bit 18
            word, g.links[3].word = g.links[3].word, g.links[3].word ^ bits
            self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 3, 4}, hex(bits))
            g.links[3].word = word
        for old, new in ((0x1000, 0x800), (0, 0xE0), (0, 0x10000), (0, 0x80000), (0, 0x100)):
            word, g.links[3].word = g.links[3].word, g.links[3].word & ~old | new   # no other bit ends it
            self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 4}, hex(new))
            g.links[3].word = word

    def test_words_of_a_higher_level_link(self):
        """Links of level 2 of V19 (LT08, LT00, LT03, LT0G, CZ00, CZ10) and the level-1 links of their paths."""
        ramp, ring, tunnel, toll, ferry = (0, 0x80), (0x100, 0), (0x800, 0), (0, 0x180), (0, 0x400)
        for name, words, pairs, stored, kept in (
                ("road", (0x22005172, 0x22015262), ((), ()), 0x02004B72, ()),                      # bits 12-10: 4 -> 2
                ("expressway", (0x02091082, 0x020B0882, 0x020B0882), ((), (), ()), 0x02004882, ()),
                ("motorway", (0x60096028, 0x60096028), (ramp, ramp), 0x40006028, ramp),             # 0 stays: the route option
                ("motorway of two kinds", (0x60086C68, 0x600A6468), (ramp, ramp), 0x40006468, ramp),
                ("only some pieces have the pair words", (0x620A6472, 0x220A6472), (ramp, ()), 0x02006472, ()),
                ("slip road", (0x4200556A, 0x4200556A), (ramp, ramp), 0x4200556A, ramp),
                ("roundabout", (0x430050B1, 0x430050B1), (ring, ring), 0x030048B1, ()),             # one at level 1 alone
                ("partly inside a junction", (0x220150A2, 0x020152A2, 0x020152A2), ((), (), ()), 0x020048A2, ()),
                ("tunnel", (0x60092068, 0x60092070), (tunnel, tunnel), 0x40006070, tunnel),
                ("toll", (0x60012028, 0x60012028), (toll, toll), 0x40006028, toll),
                ("ferry", (0x600010C4, 0x600010C4), (ferry, ferry), 0x400048C4, ferry)):
            word, pair = hl.level_link(list(words), list(pairs), stored & 0x18, stored >> 5 & 7)
            self.assertEqual((hex(word), pair), (hex(stored), kept), name)

    def test_a_run_ends_where_the_turn_along_it_is_forbidden(self):
        """One link over both would allow it; between two links the node's record forbids it."""
        g = grid_graph()
        for turn in ((2, 1, 2), (2, 2, 1)):
            g.forbidden = {turn}
            self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 2, 4})
            self.assertEqual(hl.merged_links(g, {0, 1, 2, 3}), [[(0, 0), (1, 0)], [(2, 0), (3, 0)]])
        g.forbidden = {(2, 1, "stub"), (2, "stub", 2)}              # a turn into a road the level does not have
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 4})

    def test_a_run_is_one_way_when_a_piece_is(self):
        """The disc merges two-way and one-way pieces into one higher-level link, which is
        one-way (Monaco 7 of 289 level-2 links); only opposite one-ways or a closed piece
        end a run."""
        g = grid_graph()
        g.links[2].word |= 0x08                     # one-way east in the middle of a two-way road
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 4})
        (run,) = hl.merged_links(g, {0, 1, 2, 3})
        self.assertEqual(hl.run_travel(g, run), 1)
        self.assertEqual(hl.run_travel(g, [(i, 1 - e) for i, e in reversed(run)]), -1)
        g.links[3] = GLink(3, 4, 3, g.links[3].word | 0x08)            # stored the other way round: west
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 3, 4})
        for run in hl.merged_links(g, {0, 1, 2, 3}):
            self.assertEqual(len({travel(g.links[i].word, e) for i, e in run} - {0}), 1)
        g.links[3] = GLink(3, 4, 3, g.links[3].word & ~0x08 | 0x10)    # east, as link 2
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 4})
        g.links[1].word |= 0x18                     # closed to vehicles
        self.assertEqual(hl.kept_nodes(g, {0, 1, 2, 3}), {0, 1, 2, 4})
        with self.assertRaises(Exception):
            hl.run_travel(g, [(1, 0), (2, 0)])

    def test_roundabout_runs_never_allow_the_wrong_way(self):
        """Two-way arms into a counter-clockwise ring: every higher-level link over the ring
        is one-way the ring's way round (docs/ROUNDABOUTS.md)."""
        import math
        for arms in ((0, 150, 270), (0, 105, 150, 225, 270), (0, 180)):
            xy, links = {}, {}
            for a in arms:
                xy["r%d" % a] = (8 * math.cos(math.radians(a)), 8 * math.sin(math.radians(a)))
                xy["b%d" % a] = (500 * math.cos(math.radians(a)), 500 * math.sin(math.radians(a)))
                links["arm%d" % a] = GLink("arm%d" % a, "r%d" % a, "b%d" % a, MAIN)
            for a, b in zip(arms, arms[1:] + arms[:1]):
                links["ring%d" % a] = GLink("ring%d" % a, "r%d" % a, "r%d" % b, (MAIN & ~0x10000) | 0x08)
            g = Graph(links, xy, border={"b%d" % a for a in arms})
            for run in hl.merged_links(g, hl.transit_links(g, Tables, hl.ALL_LEVELS)):
                ring = {travel(g.links[i].word, e) for i, e in run if str(i).startswith("ring")}
                if ring:
                    self.assertEqual(len(ring), 1, run)
                    self.assertEqual({hl.run_travel(g, run)}, ring, run)

    def test_read_references(self):
        stream = pack(">BI", 2, (0 << 16) | 0x8000 | 0x4000 | 0x123) + b"\x81" \
            + pack(">BI", 0, (1 << 16) | 0x4000 | 0x200) + pack(">BI", 5, 0x300) + b"\x42\x80"
        stream += bytes(-len(stream) % 4)
        index = pack(">HHI16s", 0, 104, 0, bytes([40]))
        head = pack(">HH6I", 1, 0, 1, 48, len(index), 3, 48 + len(index), len(stream))
        body = head + index + stream
        paths = hl.read_references(b"LAYER 1 VERWEISE" + pack(">I", len(body)) + body)
        self.assertEqual([(p.block, p.descriptor) for p in paths], [(0, 104), (0, 144)])
        self.assertEqual(paths[0].commands, [(2, 0, 1, 0x246)])
        self.assertEqual(paths[0].block_lists, [(2, 1)])
        self.assertEqual(paths[1].commands, [(0, 1, 0, 0x400), (5, 0, 0, 0x600)])
        self.assertEqual(paths[1].block_lists, [(1, 2), (2, 0)])


class DiscTests(unittest.TestCase):
    def test_monaco_level2(self):
        require_iso()
        from tests.support import disc
        from ntg1.costs import CostTables
        res = hl.compare_level2(disc(), "ED722_MO00_1.xac", CostTables.decode(disc()))
        self.assertEqual((res["links_2"], res["paths"]), (289, 289))
        self.assertEqual(res["transit_disc"], 1144)
        self.assertGreaterEqual(res["transit_both"], 1080)
        self.assertLessEqual(res["transit_generated"], 1115)
        self.assertGreaterEqual(res["options_both"], 1110)
        self.assertLessEqual(res["options_generated"], 1180)
        self.assertEqual(res["nodes_both"], res["nodes_from_disc_selection"])    # no node kept wrongly
        self.assertGreaterEqual(res["nodes_both"], res["nodes_disc"] - 30)
        self.assertLessEqual(abs(res["links_from_disc_selection"] - res["links_2"]), 30)
        self.assertEqual(res["directions_agree"], 289)     # one-way when any piece is


if __name__ == "__main__":
    unittest.main()
