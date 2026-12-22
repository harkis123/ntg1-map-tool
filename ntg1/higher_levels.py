"""Higher routing levels of a tile: what they hold and how to select them (ROADMAP M6).

Every tile exists at four levels: the detailed ``_1.xac``, the sparse
``_2.xac``, and one unit each in the ``_3``/``_4`` containers (``.b`` links,
``.v`` references). docs/XAC-ROUTING.md has the evidence; in short:

* A higher level is the **transit network** of a tile: the links that lie on
  a best route between two of the tile's border nodes of that level, searched
  once per routing level (class limit) and once more without the links a route
  option can exclude (tunnels). Roads that only serve the inside of the tile
  are left out, whatever their class.
* Its nodes are nodes of the level below: the border nodes, the nodes where
  the transit network branches or ends, and the nodes where the road class
  changes. Each run of links between two kept nodes
  becomes one link, with the summed length and cost in two payload words.
* ``LAYER 1 VERWEISE`` lists, for each higher-level link, the links it stands
  for (``read_references`` / ``expand_path``).

``transit_links`` and ``merged_links`` generate level 2 from a detailed graph;
``compare_level2`` measures them against a disc.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from struct import unpack_from

from .core import demand
from .costs import CostTables
from .local_records import PAIR_TUNNEL, Graph, travel


# -- LAYER 1 VERWEISE ---------------------------------------------------------------

@dataclass
class ReferencePath:
    block: int                          # vector block of the higher-level link
    descriptor: int                     # its byte offset in that block
    commands: list                      # (extra links, block, orientation, descriptor) per anchor
    block_lists: list = field(default_factory=list)     # (class 1 or 2, detailed block ordinal)


def read_references(section: bytes) -> list:
    """Paths of a ``LAYER 1 VERWEISE`` section (the bytes of the whole section, with its
    20-byte name and size). An anchor command is five bytes: the number of links that
    follow it without a choice, then block << 16 | orientation << 15 | path start << 14 |
    descriptor / 2. Single bytes >= 0x40 name detailed blocks to load with the path: two
    lists (top bits 01, then 10), each a rising list of block ordinals stored as deltas."""
    demand(section[:16] == b"LAYER 1 VERWEISE" and unpack_from(">H", section, 20)[0] == 1,
           "Unsupported layer reference section")
    rows, index_at, _, _, stream_at, stream_len = unpack_from(">6I", section, 24)
    keys = []
    for r in range(rows):
        block, descriptor, _, deltas = unpack_from(">HHI16s", section, index_at + r * 24)
        keys.append((block, descriptor))
        for delta in deltas:
            if delta == 0:
                break
            descriptor += delta
            keys.append((block, descriptor))
    stream = section[stream_at:stream_at + stream_len]
    paths, at = [], 0
    while at < len(stream) and len(paths) <= len(keys):
        op = stream[at]
        if op < 0x40:
            if at + 5 > len(stream):
                break                   # padding
            word = unpack_from(">I", stream, at + 1)[0]
            if word & 0x4000 or not paths:
                if len(paths) == len(keys):
                    break
                paths.append(ReferencePath(*keys[len(paths)], []))
            paths[-1].commands.append((op, word >> 16, (word >> 15) & 1, (word & 0x3FFF) * 2))
            at += 5
        else:
            demand(bool(paths), "Block list before the first path")
            lists = paths[-1].block_lists
            kind = op >> 6
            base = lists[-1][1] if lists and lists[-1][0] == kind else 0
            lists.append((kind, base + (op & 0x3F)))   # deltas, from 0 in each list
            at += 1
    demand(len(paths) == len(keys), "Layer reference index and command stream disagree")
    return paths


class DetailedIndex:
    """Links of a decoded detailed tile by address, for following reference paths."""

    def __init__(self, decoded, block_offsets):
        self.blocks = list(block_offsets)
        self.edges = {e.recordOffset: e for e in decoded.edges}
        self.at = {}
        for e in decoded.edges:
            self.at.setdefault(e.from_, []).append((e.recordOffset, e.recordOffset, 1))
            self.at.setdefault(e.to, []).append((e.reverseRecordOffset, e.recordOffset, 0))
        for rows in self.at.values():
            rows.sort()

    def _class(self, link) -> int:
        return self.edges[link].attributeDecoding["expandedDictionaryWord"] & 7

    def expand_path(self, path: ReferencePath) -> list:
        """The detailed links of a path as (record offset, orientation); orientation 1 walks
        from -> to. After an anchor, each further link is the first one of the lowest class
        at the node, other than the link just walked."""
        out = []
        for extra, block, orientation, descriptor in path.commands:
            cur = (self.blocks[block] + descriptor, orientation)
            demand(cur[0] in self.edges, "Reference path names no link")
            out.append(cur)
            for _ in range(extra):
                e = self.edges[cur[0]]
                rows = [r for r in self.at[e.to if cur[1] else e.from_] if r[1] != cur[0]]
                demand(bool(rows), "Reference path runs into a dead end")
                _, link, o = min(rows, key=lambda r: self._class(r[1]))
                cur = (link, o)
                out.append(cur)
        return out


# -- selection: the transit network ---------------------------------------------------

def link_costs(graph: Graph, tables: CostTables) -> dict:
    return {i: max(graph.length(i), 0.5) * tables.primaryValues[CostTables.primary_index(l.word)]
            for i, l in graph.links.items()}


def _best_routes(graph: Graph, cost: dict, bend: list, source) -> tuple:
    """Cheapest way from a node to every (link, entry end), with the bend penalty of the
    cost model and without the forbidden turns. Returns (cost, predecessor) by state."""
    dist, prev, queue, n = {}, {}, [], 0
    for i, e in graph.at[source]:
        if travel(graph.links[i].word, e) in (0, 1):
            dist[(i, e)] = cost[i]
            heapq.heappush(queue, (cost[i], n, (i, e)))
            n += 1
    while queue:
        d, _, state = heapq.heappop(queue)
        if d > dist[state]:
            continue
        i, e = state
        heading = graph.heading(i, e)
        per_degree = bend[graph.links[i].cls]
        node = graph.links[i].node(1 - e)
        for j, f in graph.at[node]:
            if j == i or travel(graph.links[j].word, f) not in (0, 1) or (node, i, j) in graph.forbidden:
                continue
            turn = abs((graph.heading(j, f) - heading + 180) % 360 - 180)
            nd = d + cost[j] + per_degree * turn
            if nd < dist.get((j, f), float("inf")):
                dist[(j, f)] = nd
                prev[(j, f)] = state
                heapq.heappush(queue, (nd, n, (j, f)))
                n += 1
    return dist, prev


WORKERS = 1             # processes for the searches from the border nodes (``workers``)
PARALLEL_FROM = 64      # ... used only when a search has at least this many border nodes


def _processes() -> int:
    """How many of ``WORKERS`` forked processes the memory that is free holds. A search
    reads the shared graph's objects, which writes their counts, so each process may come
    to hold a copy of what this one holds; the build's worker count goes by the cores
    (``osm_country.default_workers``) and does not look."""
    from . import memory
    try:
        own, free = memory.footprint(), memory.available()
    except Exception:                   # no measure on this system: as told
        return WORKERS
    if not own or free is None:
        return WORKERS
    return int(max(1, min(WORKERS, free // own)))


def banned_after(graph: Graph) -> dict:
    """{(link, entry end): the links that may not be entered at the far end}, of the turns
    in ``graph.forbidden``. A link with both ends at the node is left out: which of its
    ends the turn means is not known, and the disc's node record cannot say it either
    (``turn_restrictions.node_metadata``)."""
    out = {}
    for n, i, j in graph.forbidden:
        a, b = graph.links.get(i), graph.links.get(j)
        if a is not None and b is not None and a.a != a.b and b.a != b.b and n in (a.a, a.b):
            out.setdefault((i, 1 if a.a == n else 0), set()).add(j)
    return out


class _Search:
    """What the search from every border node shares, computed once per graph: for each
    node the links that may be entered there (in ``graph.at`` order, so the queue breaks
    ties as ``_best_routes`` does) with their cost and heading, the heading and bend
    rate of each state, and for a state with a forbidden turn at its end the links that
    are left (``after``). The same numbers as ``_best_routes``, looked up instead of
    recomputed."""

    def __init__(self, graph: Graph, cost: dict, bend: list):
        self.graph, self.cost = graph, cost
        self.heading, self.rate, self.exit = {}, {}, {}
        for i, l in graph.links.items():
            for e in (0, 1):
                if travel(l.word, e) in (0, 1):
                    self.heading[(i, e)] = graph.heading(i, e)
                    self.exit[(i, e)] = l.node(1 - e)
            self.rate[i] = bend[l.cls]
        self.enter = {n: [(i, e, cost[i], self.heading[(i, e)]) for i, e in rows if (i, e) in self.heading]
                      for n, rows in graph.at.items()}
        self.after = {st: [r for r in self.enter[self.exit[st]] if r[0] not in links]
                      for st, links in banned_after(graph).items() if st in self.exit}

    def best_routes(self, source) -> tuple:
        dist, prev, queue, n = {}, {}, [], 0
        push, pop = heapq.heappush, heapq.heappop
        for i, e, c, _ in self.enter.get(source, ()):
            dist[(i, e)] = c
            push(queue, (c, n, (i, e)))
            n += 1
        heading, rate, exit_, enter, after = self.heading, self.rate, self.exit, self.enter, self.after
        while queue:
            d, _, state = pop(queue)
            if d > dist[state]:
                continue
            i = state[0]
            h = heading[state]
            per_degree = rate[i]
            for j, f, c, hj in after[state] if state in after else enter[exit_[state]]:
                if j == i:
                    continue
                nd = d + c + per_degree * abs((hj - h + 180) % 360 - 180)
                if nd < dist.get((j, f), float("inf")):
                    dist[(j, f)] = nd
                    prev[(j, f)] = state
                    push(queue, (nd, n, (j, f)))
                    n += 1
        return dist, prev

    def through(self, sources, border) -> set:
        """Links on the cheapest routes from each of ``sources`` to every other border node.
        A route traced back stops where it meets one already traced from the same source:
        the rest of it is that route's."""
        used = set()
        at = self.graph.at
        for source in sources:
            dist, prev = self.best_routes(source)
            traced = set()
            for target in border:
                if target == source:
                    continue
                arrivals = [(i, 1 - e) for i, e in at[target] if (i, 1 - e) in dist]
                state = min(arrivals, key=lambda st: dist[st]) if arrivals else None
                while state is not None and state not in traced:
                    traced.add(state)
                    used.add(state[0])
                    state = prev.get(state)
        return used


_SHARED = None                                  # the _Search a forked worker reads
# progress of the searches (``osm_xac.build_group`` sets it): called with ``added=n`` for
# the source nodes a search will start from, and ``done=n`` as they are searched
PROGRESS = None


def _through_part(args) -> set:
    sources, border = args
    return _SHARED.through(sources, border)


class _NativeSearch:
    """``_Search`` in compiled code (``native``): the graph as arrays of states (link,
    entry end) and nodes, in the order the Python search takes them. A state with a
    forbidden turn at its end leaves its link at a node of its own (``part_nodes``)."""

    def __init__(self, lib, graph: Graph, cost: dict, bend: list):
        from array import array
        self.lib, self.links = lib, list(graph.links)
        link_index = {i: k for k, i in enumerate(self.links)}
        nodes = list(graph.at)
        self.node_index = node_index = {n: k for k, n in enumerate(nodes)}
        state = {}
        st_link, st_exit, st_head, st_rate = array("i"), array("i"), array("d"), array("d")
        for i, l in graph.links.items():
            for e in (0, 1):
                if travel(l.word, e) in (0, 1):
                    state[(i, e)] = len(state)
                    st_link.append(link_index[i])
                    st_exit.append(node_index[l.node(1 - e)])
                    st_head.append(graph.heading(i, e))
                    st_rate.append(bend[l.cls])
        en_ptr, en_state, en_cost, ar_ptr, ar_state = array("i", [0]), array("i"), array("d"), array("i", [0]), array("i")
        for n in nodes:
            for i, e in graph.at[n]:
                s = state.get((i, e))
                if s is not None:
                    en_state.append(s)
                    en_cost.append(cost[i])
                s = state.get((i, 1 - e))
                if s is not None:
                    ar_state.append(s)
            en_ptr.append(len(en_state))
            ar_ptr.append(len(ar_state))
        part_nodes({state[st]: {link_index[j] for j in links} for st, links in banned_after(graph).items() if st in state},
                   st_link, st_exit, en_ptr, en_state, en_cost, ar_ptr)
        self.arrays = (st_link, st_exit, st_head, st_rate, en_ptr, en_state, en_cost, ar_ptr, ar_state)
        self.n_nodes, self.n_states = len(en_ptr) - 1, len(state)

    def through(self, sources, border) -> set:
        import ctypes
        from array import array
        srcs = array("i", [self.node_index[n] for n in sources])
        targets = array("i", [self.node_index[n] for n in border])
        used = (ctypes.c_uint8 * max(1, len(self.links)))()

        def ptr(a, kind):
            return ctypes.cast((kind * max(1, len(a))).from_buffer(a) if len(a) else (kind * 1)(),
                               ctypes.POINTER(kind))
        i32, dbl = ctypes.c_int32, ctypes.c_double
        st_link, st_exit, st_head, st_rate, en_ptr, en_state, en_cost, ar_ptr, ar_state = self.arrays
        rc = self.lib.ntg1_through(self.n_nodes, self.n_states, ptr(st_link, i32), ptr(st_exit, i32),
                                   ptr(st_head, dbl), ptr(st_rate, dbl), ptr(en_ptr, i32), ptr(en_state, i32),
                                   ptr(en_cost, dbl), ptr(ar_ptr, i32), ptr(ar_state, i32),
                                   ptr(srcs, i32), len(srcs), ptr(targets, i32), len(targets), used)
        demand(rc == 0, "The route search ran out of memory")
        return {self.links[k] for k in range(len(self.links)) if used[k]}


def part_nodes(banned: dict, st_link, st_exit, en_ptr, en_state, en_cost, ar_ptr) -> None:
    """Forbidden turns in the arrays of the compiled search, which knows none: each state
    in ``banned`` ({state: links that may not be entered behind it}) gets a node of its
    own to leave its link at, behind the nodes there are, where only the other links can
    be entered. It still arrives at its real node (``ar_ptr``), where routes end."""
    for s in sorted(banned):
        n = st_exit[s]
        st_exit[s] = len(en_ptr) - 1
        for k in range(en_ptr[n], en_ptr[n + 1]):
            if st_link[en_state[k]] not in banned[s]:
                en_state.append(en_state[k])
                en_cost.append(en_cost[k])
        en_ptr.append(len(en_state))
        ar_ptr.append(ar_ptr[-1])


def _through_native(lib, graph: Graph, cost: dict, bend: list) -> set:
    """``_through_routes`` with the compiled search; with ``WORKERS`` > 1 the sources are
    shared out among threads (the library runs without Python's lock). With ``PROGRESS``
    the sources go in more, smaller parts, each counted as it is done."""
    border = sorted(graph.border, key=str)
    search = _NativeSearch(lib, graph, cost, bend)
    parts_per_worker = 4 if PROGRESS is None else 32
    if WORKERS <= 1 or len(border) < 2 * WORKERS:
        if PROGRESS is None or len(border) < 64:
            used = search.through(border, border)
            _count(len(border))
            return used
        chunks = [border[k::parts_per_worker] for k in range(parts_per_worker)]
        used = set()
        for c in chunks:
            used |= search.through(c, border)
            _count(len(c))
        return used
    from concurrent.futures import ThreadPoolExecutor, as_completed
    n = WORKERS * parts_per_worker
    chunks = [c for c in (border[k::n] for k in range(n)) if c]
    used = set()
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {pool.submit(search.through, c, border): len(c) for c in chunks}
        for f in as_completed(futures):
            used |= f.result()
            _count(futures[f])
    return used


def _count(done: int) -> None:
    if PROGRESS is not None:
        PROGRESS(done=done)


def _through_routes(graph: Graph, cost: dict, bend: list) -> set:
    global _SHARED
    from . import native
    lib = native.library()
    if lib is not None:
        return _through_native(lib, graph, cost, bend)
    border = sorted(graph.border, key=str)
    search = _Search(graph, cost, bend)
    from .memory import can_fork
    if WORKERS <= 1 or len(border) < PARALLEL_FROM or not can_fork():
        used = set()
        step = max(1, len(border) // 32) if PROGRESS is not None else max(1, len(border))
        for k in range(0, len(border), step):
            used |= search.through(border[k:k + step], border)
            _count(len(border[k:k + step]))
        return used
    import gc
    import multiprocessing
    _SHARED = search
    gc.freeze()                         # the workers' collector leaves the shared search alone
    used = set()
    try:
        n = WORKERS * (4 if PROGRESS is None else 32)
        chunks = [(c, border) for c in (border[k::n] for k in range(n)) if c]
        with multiprocessing.get_context("fork").Pool(_processes()) as pool:
            for sources, part in pool.imap_unordered(_through_part_counted, chunks):
                used |= part
                _count(sources)
    finally:
        gc.unfreeze()
        _SHARED = None
    return used


def _through_part_counted(args) -> tuple:
    return len(args[0]), _through_part(args)


def is_tunnel(link) -> bool:
    return bool(link.pair and link.pair[0] & PAIR_TUNNEL)


def transit_links(graph: Graph, tables: CostTables, levels=(7,), avoid=(), in_order: bool = False) -> set:
    """Links on a cheapest legal route between any two border nodes.

    ``levels``: also search with only the links of class <= level, as the router does far
    from start and destination. ``avoid``: tests for links a route option excludes (for
    example ``is_tunnel``); each gives one more search without those links. The result is
    the union. ``graph.border`` may hold the border nodes of any level. No route makes a
    forbidden turn (``graph.forbidden``): the router does not either, and a level that
    holds only the way with that turn sends it past the junction to the next one.

    Two routes can cost the same to the last bit (OSM has roads drawn twice over the same
    nodes: a two-way road and a one-way one in Poland's PL07); which of them is taken
    follows the order of a part's links. ``in_order``: each part's links in the graph's
    order, as ``transit_marks`` has them. Without it they come out of a frozenset: for a
    tile's links, numbered, that is one order in every run and the one the tiles' level 2
    has been chosen with; for links named with text (a group's, ``(tile, number)``) it
    changes from run to run with the hashes of the names, so a group's search gives it."""
    cost = link_costs(graph, tables)
    keeps, done = [], set()
    for skip in (None,) + tuple(avoid):
        for level in levels:
            keep = frozenset(i for i, l in graph.links.items() if l.cls <= level and not (skip and skip(l)))
            if not keep or keep in done:
                continue
            done.add(keep)
            keeps.append(keep)
    if PROGRESS is not None:                    # the searches to do, one per source node
        PROGRESS(added=sum(1 for keep in keeps for n in graph.border
                           if any(i in keep for i, _ in graph.at.get(n, ()))))
    used = set()
    for keep in keeps:
        part = Graph({i: l for i, l in graph.links.items() if i in keep} if in_order
                     else {i: graph.links[i] for i in keep}, graph.xy,
                     forbidden={t for t in graph.forbidden if t[1] in keep and t[2] in keep})
        part.border = {n for n in graph.border if n in part.at}
        used |= _through_routes(part, cost, tables.auxiliaryValues)
    return used


class PackedGraph:
    """A network for ``transit_marks``: its links and nodes as arrays, no object a link.
    As a ``Graph`` of ``GLink`` a country's level took about 1,700 bytes a link while it
    was searched (the links, their lists at each node, a copy of both for each of the up
    to 16 parts searched, the compiled search's lookup tables): Germany's level 3 added
    7 GB to the main process (Dec 17). Here it is about 100.

    ``node()`` gives a new node's number; ``place(node, x, y)`` sets where it is, in
    metres (the last call for a node counts, as with ``Graph.xy``); ``link(a, b, word,
    tunnel)`` adds a link between two nodes, in the order a ``Graph``'s dict would have
    them. ``border``: {name: node} of the outer border nodes (the name as the object
    form has it: the searches start from them in the order of ``str(name)``).
    ``forbidden``: the forbidden turns, (node, from link, to link) by their numbers."""

    def __init__(self):
        from array import array
        self.a, self.b, self.word = array("i"), array("i"), array("I")
        self.tunnel = bytearray()
        self.x, self.y = array("d"), array("d")
        self.border = {}
        self.forbidden = []

    def node(self) -> int:
        self.x.append(0.0)
        self.y.append(0.0)
        return len(self.x) - 1

    def place(self, node: int, x: float, y: float) -> None:
        self.x[node], self.y[node] = x, y

    def link(self, a: int, b: int, word: int, tunnel: bool = False) -> int:
        self.a.append(a)
        self.b.append(b)
        self.word.append(word)
        self.tunnel.append(1 if tunnel else 0)
        return len(self.a) - 1

    def __len__(self) -> int:
        return len(self.a)


def transit_marks(net: PackedGraph, tables: CostTables, levels=(7,), avoid_tunnels: bool = False) -> bytes:
    """``transit_links`` on a ``PackedGraph`` with the compiled search: a byte a link, 1
    where a cheapest legal route between two border nodes uses it. ``avoid_tunnels``:
    ``transit_links``' ``avoid=(is_tunnel,)``. Needs ``native.through_kept()``.

    The arrays of the compiled search are made once, for the whole network; each part
    (the links of a class and below, with or without the tunnels) is a mask of its links
    there. A part's links stand in the network's order, as ``transit_links`` has them
    with ``in_order``: of two routes that cost the same to the last bit both forms take
    the same one."""
    import ctypes
    from array import array
    from . import native
    through = native.through_kept()
    demand(through is not None, "The compiled route search is not built (python3 -m ntg1 build-native)")
    n_links, n_nodes = len(net), len(net.x)
    a, b, word, x, y = net.a, net.b, net.word, net.x, net.y
    primary, bend = tables.primaryValues, tables.auxiliaryValues
    # the states (link, entry end) that may be driven, and each node's lists: the states
    # entered there and the states that arrive there, in the links' order (Graph.at)
    st_link, st_exit, st_head, st_rate = array("i"), array("i"), array("d"), array("d")
    cost = array("d")
    state = array("i", bytes(8 * n_links))          # the state of (link, end), -1 without one
    en_n, ar_n = array("i", bytes(4 * (n_nodes + 1))), array("i", bytes(4 * (n_nodes + 1)))
    hypot, atan2, degrees = math.hypot, math.atan2, math.degrees
    for k in range(n_links):
        ka, kb, w = a[k], b[k], word[k]
        dx, dy = x[kb] - x[ka], y[kb] - y[ka]
        cost.append(max(hypot(dx, dy), 0.5) * primary[CostTables.primary_index(w)])
        for e in (0, 1):
            if travel(w, e) in (0, 1):
                state[2 * k + e] = len(st_link)
                st_link.append(k)
                st_exit.append(ka if e else kb)
                # each end's own differences, as Graph.heading has them: with -dx and -dy a
                # link of no length would head -180 from its far end, not 0, and so pay for
                # a turn the object form does not know (Poland's split tiles, Dec 18)
                st_head.append(degrees(atan2(x[ka] - x[kb], y[ka] - y[kb]) if e else atan2(dx, dy)))
                st_rate.append(bend[w & 7])
                en_n[(kb if e else ka) + 1] += 1        # entered at the node of its entry end
            else:
                state[2 * k + e] = -1
            if travel(w, 1 - e) in (0, 1):
                ar_n[(kb if e else ka) + 1] += 1        # the state of the other end arrives here
    for n in range(n_nodes):
        en_n[n + 1] += en_n[n]
        ar_n[n + 1] += ar_n[n]
    en_ptr, ar_ptr = en_n, ar_n
    en_state, en_cost = array("i", bytes(4 * en_ptr[n_nodes])), array("d", bytes(8 * en_ptr[n_nodes]))
    ar_state = array("i", bytes(4 * ar_ptr[n_nodes]))
    en_at, ar_at = array("i", en_ptr[:n_nodes]), array("i", ar_ptr[:n_nodes])
    for k in range(n_links):
        c = cost[k]
        for e, n in ((0, a[k]), (1, b[k])):
            s = state[2 * k + e]
            if s >= 0:
                en_state[en_at[n]], en_cost[en_at[n]] = s, c
                en_at[n] += 1
            s = state[2 * k + 1 - e]
            if s >= 0:
                ar_state[ar_at[n]] = s
                ar_at[n] += 1
    banned = {}                                 # as banned_after
    for n, f, t in net.forbidden:
        if a[f] != b[f] and a[t] != b[t] and n in (a[f], b[f]) and state[2 * f + (a[f] == n)] >= 0:
            banned.setdefault(state[2 * f + (a[f] == n)], set()).add(t)
    part_nodes(banned, st_link, st_exit, en_ptr, en_state, en_cost, ar_ptr)
    n_nodes = len(en_ptr) - 1
    del en_at, ar_at, state, cost
    # the parts: what transit_links makes of its levels and its tests, one mask each. Two
    # parts are the same links when they take the same of the kinds (class, tunnel or not)
    kind = bytes((w & 7) | (t << 3) for w, t in zip(word, net.tunnel))
    kinds = set(kind)
    parts, done = [], set()
    for skip in ((False, True) if avoid_tunnels else (False,)):
        for level in levels:
            table = bytes(1 if (c & 7) <= level and not (skip and c & 8) else 0 for c in range(256))
            taken = frozenset(c for c in kinds if table[c])
            if not taken or taken in done:
                continue
            done.add(taken)
            parts.append(table)
    # a border node's links, to know the parts it is a node of
    at_border = {n: [] for n in net.border.values()}
    for k in range(n_links):
        if a[k] in at_border:
            at_border[a[k]].append(k)
        if b[k] in at_border:
            at_border[b[k]].append(k)
    borders = [sorted((name for name, n in net.border.items() if any(table[kind[k]] for k in at_border[n])),
                      key=str) for table in parts]
    if PROGRESS is not None:                    # the searches to do, one per source node
        PROGRESS(added=sum(map(len, borders)))
    i32, dbl, u8 = ctypes.c_int32, ctypes.c_double, ctypes.c_uint8

    def ptr(values, kind):
        return ctypes.cast((kind * max(1, len(values))).from_buffer(values) if len(values) else (kind * 1)(),
                           ctypes.POINTER(kind))
    fixed = (n_nodes, len(st_link), ptr(st_link, i32), ptr(st_exit, i32), ptr(st_head, dbl), ptr(st_rate, dbl),
             ptr(en_ptr, i32), ptr(en_state, i32), ptr(en_cost, dbl), ptr(ar_ptr, i32), ptr(ar_state, i32))
    used = 0
    for table, border in zip(parts, borders):
        kept = bytearray(kind.translate(table))
        kept_ptr = ptr(kept, u8)
        targets = array("i", [net.border[name] for name in border])

        def search(sources, kept_ptr=kept_ptr, targets=targets) -> bytes:
            srcs = array("i", [net.border[name] for name in sources])
            marks = (u8 * max(1, n_links))()
            rc = through(*fixed, ptr(srcs, i32), len(srcs), ptr(targets, i32), len(targets), kept_ptr, marks)
            demand(rc == 0, "The route search ran out of memory")
            return bytes(marks)
        parts_per_worker = 4 if PROGRESS is None else 32
        if WORKERS <= 1 or len(border) < 2 * WORKERS:
            n = 1 if PROGRESS is None or len(border) < 64 else parts_per_worker
            for c in (border[k::n] for k in range(n)):
                if c or n == 1:
                    used |= int.from_bytes(search(c), "little")
                    _count(len(c))
            continue
        from concurrent.futures import ThreadPoolExecutor, as_completed
        n = WORKERS * parts_per_worker
        with ThreadPoolExecutor(WORKERS) as pool:
            # a part's result is let go as soon as it is counted in
            futures = {pool.submit(search, c): len(c) for c in (border[k::n] for k in range(n)) if c}
            for f in as_completed(futures):
                used |= int.from_bytes(f.result(), "little")
                _count(futures.pop(f))
                del f
    return used.to_bytes(max(1, n_links), "little")[:n_links]


ALL_LEVELS = (7, 6, 5, 4, 3, 2, 1, 0)


def restricted(graph: Graph, links: set) -> Graph:
    """The graph with only these links (for the search of a level inside the level below)."""
    return Graph({i: l for i, l in graph.links.items() if i in links}, graph.xy, set(graph.border),
                 graph.forbidden)


ROAD_KIND = (0, 1, 2, 1, 2, 5, 2, 5)    # attribute bits 12-10 of a level-1 link -> of its link of levels 2-4


def run_key(word: int) -> tuple:
    """What the level-1 links of one higher-level link have in common on the disc, by their
    attribute words: routing class, bit 13 (separate carriageway), bit 18, the highest
    level of the road (bits 25-24) and the kind of road in bits 12-10: motorway (0, the
    route option's test), slip road (5), other road with separate carriageways (1), any
    other road (2). Of the nodes of 19 tiles of V19 where only one of these changes
    along a road of a higher level (377 of them), all are nodes of the level."""
    return word & 0x03042007, ROAD_KIND[word >> 10 & 7]


def level_link(words: list, pairs: list, direction: int, speed: int) -> tuple:
    """(attribute word, pair words) of a link of levels 2-4 from those of its level-1 links
    in driving order. ``direction``: bits 4-3, ``speed``: the speed category - 1.

    Gives both for 20,128 of the 20,139 links of levels 2-4 in 27 tiles of V19 bit for
    bit: ``run_key`` as in every piece, with the kind of road in bits 12-10; bit 14 set;
    bits 8 and 9 when every piece is inside a junction (has one of them); bits 16, 17, 19,
    26 and 29 clear. Of the pair words what every piece has of bits 3 and 11 (tunnel) of
    word 0 and 7-10 (toll, car train, ferry) of word 1; none of these: no pair words. The
    unit's route options test bits 12-10 and the pair words at every level, so a motorway
    or a tunnel has to be one here as well."""
    some, inside, w0, w1 = 0, True, 0x808, 0x780
    for word, pair in zip(words, pairs):
        some |= word
        inside = inside and bool(word & 0x300)
        w0, w1 = (w0 & pair[0], w1 & pair[1]) if len(pair) > 1 else (0, 0)
    word = words[0] & 0x03042007 | ROAD_KIND[words[0] >> 10 & 7] << 10 | 0x4000 | direction | speed << 5
    if inside:
        word |= some & 0x300
    return (word | 0x40000000, (w0, w1)) if w0 or w1 else (word, ())


def kept_nodes(graph: Graph, links: set) -> set:
    """Nodes of a selected network that stay nodes one level up: border nodes, nodes where
    it branches or ends, where the road's kind changes (``run_key``), where opposite one-ways meet, and
    where the turn from one of two links into the other is forbidden (one link over both
    would allow it: the node's record has to say it)."""
    near = {}
    for i in links:
        link = graph.links[i]
        near.setdefault(link.a, []).append(link)
        near.setdefault(link.b, []).append(link)
    kept = set()
    for node, inc in near.items():
        if node in graph.border or len(inc) != 2 or inc[0].id == inc[1].id:
            kept.add(node)
        elif run_key(inc[0].word) != run_key(inc[1].word) or inc[0].ferry != inc[1].ferry:
            kept.add(node)
        elif _conflict(_travel_through(inc[0], node), _travel_through(inc[1], node, leaving=True)):
            kept.add(node)              # opposite one-ways meet: a higher-level link has one direction
        elif (node, inc[0].id, inc[1].id) in graph.forbidden or (node, inc[1].id, inc[0].id) in graph.forbidden:
            kept.add(node)
    return kept


def _conflict(a: int, b: int) -> bool:
    """Whether two pieces with these directions of travel (``travel``, walked the same way)
    cannot lie in one higher-level link: one-way in opposite senses, or closed next to open.
    A two-way piece next to a one-way piece can: the disc merges them (``run_travel``)."""
    if a == b:
        return False
    return 2 in (a, b) or (a != 0 and b != 0)


def run_travel(graph: Graph, run: list) -> int:
    """Direction of travel of a higher-level link along its run (``travel`` from its first
    node): the sense of its one-way pieces when it has any, else that of its pieces. The
    disc's level-2 links over runs of two-way and one-way pieces are one-way (Monaco 7 of
    289 links, LU01 2 of 248), so a run that starts two-way does not make a one-way street
    or a roundabout two-way at the higher levels (docs/ROUNDABOUTS.md)."""
    found = {travel(graph.links[i].word, e) for i, e in run}
    one_way = found - {0}
    demand(len(one_way) <= 1, "A higher-level run has pieces of opposite directions of travel")
    return one_way.pop() if one_way else 0


def _travel_through(link, node, leaving: bool = False) -> int:
    """``travel`` of a link walked towards ``node`` (or away from it, ``leaving``), so that
    two links meeting at a node compare in one walking direction."""
    at_node = 1 if link.b == node else 0
    return travel(link.word, at_node if leaving else 1 - at_node)


def merged_links(graph: Graph, links: set) -> list:
    """The higher-level links: runs of selected links between kept nodes, each as a list of
    (link, entry end)."""
    kept = kept_nodes(graph, links)
    seen, out = set(), []
    for start in sorted(links, key=str):
        if start in seen:
            continue
        link = graph.links[start]
        for first_end in (0, 1):
            if link.node(first_end) in kept:
                break
        else:
            continue                    # inner link: reached from the run's end
        run, cur, entry = [(start, first_end)], start, first_end
        seen.add(start)
        while graph.links[cur].node(1 - entry) not in kept:
            node = graph.links[cur].node(1 - entry)
            cur, entry = next((i, e) for i, e in graph.at[node] if i in links and i != cur)
            run.append((cur, entry))
            seen.add(cur)
        out.append(run)
    return out


# -- comparison with a disc -----------------------------------------------------------

def compare_level2(disc, name_1: str, tables: CostTables) -> dict:
    """Generate the level-2 selection of a detailed tile and compare it with its ``_2`` tile."""
    from .geometry import GeometryDecoder
    members = {m.name: m for m in disc.members}
    m1, m2 = members[name_1], members[name_1.replace("_1.xac", "_2.xac")]
    d1, d2 = GeometryDecoder.decode(disc, m1), GeometryDecoder.decode(disc, m2)
    blocks1 = [s.offset for s in disc.inspect(m1).sections if s.name == "VEKTORBLOCK"]
    section = next(s for s in disc.inspect(m2).sections if s.name == "LAYER 1 VERWEISE")
    paths = read_references(disc.read(m2.offset + section.offset, section.size))
    index = DetailedIndex(d1, blocks1)
    stored = [index.expand_path(p) for p in paths]
    on_disc = {link for run in stored for link, _ in run}
    graph = Graph.from_decoded(d1)
    generated = transit_links(graph, tables)
    full = transit_links(graph, tables, ALL_LEVELS, (is_tunnel,))
    places = {(p.x, p.y) for p in d2.points}
    disc_nodes = {i for i, p in enumerate(d1.points) if (p.x, p.y) in places}      # Monaco has two nodes at one place
    # the direction of each stored link against its run's (paths are in the order of the links)
    agree = 0
    for path, edge in zip(stored, d2.edges):
        run = [(i, 1 - o) for i, o in path]
        first = d1.points[graph.links[run[0][0]].node(run[0][1])]
        start = d2.points[edge.from_]
        ad = edge.attributeDecoding or {}
        if ad.get("expandedDictionaryWord") is not None:
            entry = 0 if (first.x, first.y) == (start.x, start.y) else 1
            agree += travel(ad["expandedDictionaryWord"], entry) == run_travel(graph, run)
    return {"links_1": len(graph.links), "border_nodes": len(graph.border),
            "links_2": len(d2.edges), "paths": len(paths),
            "transit_disc": len(on_disc), "transit_generated": len(generated),
            "transit_both": len(on_disc & generated),
            "options_generated": len(full), "options_both": len(on_disc & full),
            "nodes_disc": len(disc_nodes), "nodes_from_disc_selection": len(kept_nodes(graph, on_disc)),
            "nodes_both": len(disc_nodes & kept_nodes(graph, on_disc)),
            "links_from_disc_selection": len(merged_links(graph, on_disc)),
            "directions_agree": agree}
