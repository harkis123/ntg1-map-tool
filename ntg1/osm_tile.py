"""A detailed XAC tile's road graph from OpenStreetMap (ROADMAP M5).

Steps, for one tile that is replaced as a whole (Monaco):

1. Roads: OSM ways with a vehicle ``highway`` type plus pedestrian streets (footways,
   paths and steps are left out, as NAVTEQ mostly did), shapes simplified to
   ``SIMPLIFY_M`` (the disc stores straight links between nodes, so every remaining
   shape point becomes a node).
2. Clip to the tile's area: a point belongs to the tile when the nearest road of the old
   disc is one of the tile's rather than a neighbour's (``Sides``, fed with the old nodes
   and points along the old links), which follows the old tile boundary. It is an
   estimate.
3. Border nodes: each old border node takes the road through it, the nearest way within
   ``BORDER_SNAP_M`` that runs into the tile as the old road did. The road is cut exactly
   there and the node keeps its border tail (the slots that name the same node in the
   neighbouring tiles, whose own slots point back at us); the road's nodes next to it take
   their side from it. Left-out ways are taken in where a border node lies on one or
   needs one to reach the main network. A road that leaves the area elsewhere ends at the
   estimated edge (``free_cuts``; a pair of tiles built together turns matching ends into
   new border nodes). A border node no road reaches is joined to the nearest node within
   ``CONNECT_M`` by a connector link (attributes from the old link at that node), else
   kept alone. Tiles built together decide the road of a border node they share once for
   both (``agreed``; osm_xac.build_group): each reports the roads the node could take
   (``border_roads``), and a tile whose own choice was another is built again.
4. Links: one per straight piece, stored in the way's direction.

``tile_graph_from_osm`` returns the nodes, links (with OSM tags) and border nodes; the
attributes and the layout come from ``attribute_encode`` and ``xac_tile``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .model import native

SIMPLIFY_M = 2.0
BORDER_SNAP_M = 25.0
BORDER_FAR_M = 150.0         # how far along a road its side of the tile boundary is read
BORDER_GAP_M = 30.0          # two border nodes on one road are at least this far apart
BORDER_MERGE_M = 2.0
BORDER_FORCE_M = 150.0       # how far along the road its nodes take their side from the border node
BORDER_TURN_M = 300.0        # two border nodes on one road with the tile on the same side: at least this far apart
HEADING_M = 20.0             # a road's direction at a border node is read this far along it
INWARD_COS = 0.7             # ... and has to agree this well with the old road's
JOIN_WAYS = 40               # left-out ways searched for the way from a border node to a road
REJECTED = None              # set to a list to collect why border nodes were not put on a road
CONNECT_M = 60.0
VEHICLE = {"motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary",
           "secondary_link", "tertiary", "tertiary_link", "unclassified", "residential", "living_street",
           "service", "track", "road", "pedestrian"}


def wanted(include):
    """The test of a way's tags for a selection: a set of ``highway`` values, or a
    function of the tags (for a finer choice, such as paved tracks only)."""
    return include if callable(include) else (lambda tags: tags.get("highway") in include)


def left_out(include):
    """The test for the vehicle ways a selection leaves out."""
    want = wanted(include)
    return lambda tags: tags.get("highway") in VEHICLE and not want(tags)


def minor_roads(tags: dict) -> bool:
    """Roads below the street network that the original disc has as roads: service roads
    other than parking aisles and driveways, and paved tracks (``tracktype=grade1``)."""
    kind = tags.get("highway")
    return (kind == "service" and tags.get("service") not in ("parking_aisle", "driveway")) or \
        (kind == "track" and tags.get("tracktype") == "grade1")


@dataclass
class OsmTileGraph:
    nodes: dict = field(default_factory=dict)       # id -> (x, y) native
    links: list = field(default_factory=list)       # (id, a, b, tags, way id); way id None: connector
    border: dict = field(default_factory=dict)      # node id -> old border node key
    unmatched_border: list = field(default_factory=list)   # old border nodes no road reaches
    # roads that leave the tile where the old tile has no border node: node id -> (way id,
    # OSM node before, OSM node after). The road ends there, unless the tile on the other
    # side is rebuilt too and the caller makes the two ends a new border node pair
    # (``new_border``, see osm_xac.build_group).
    free_cuts: dict = field(default_factory=dict)
    new_border: set = field(default_factory=set)
    # the roads each old border node could lie on: key -> [(metres, way id, direction,
    # inner, outer, joint)], every road within reach that runs into the tile there, whether
    # the node took it or not (``direction`` as in ``placements``; ``inner``, ``outer``: the
    # road's next OSM node on the tile's side and on the other, None where it ends;
    # ``joint``: that outer node when the way ends there and one other way goes on from
    # it, nothing else), and the road it lies on: key -> (way id, direction, inner, outer,
    # joint). Tiles built together agree on one road per shared border node from these
    # (osm_xac._agree).
    border_roads: dict = field(default_factory=dict)
    border_on: dict = field(default_factory=dict)
    by_ship: set = field(default_factory=set)       # the old border nodes on a ferry line kept from the disc
    on_road: int = 0                    # old border nodes found on a road and cut there
    ways_added: int = 0                 # left-out ways taken in for the border nodes
    added: set = field(default_factory=set)


def _metres(lat: float):
    kx = 111320 / 72000 * math.cos(math.radians(lat))
    ky = 111320 * 0.000009
    return kx, ky


def _simplify(points: list, keep: set, tol: float, k: tuple) -> list:
    """Douglas-Peucker on native points, never dropping indices in ``keep``.

    (The distance of ``_simplify_plain`` written into the loop, a span's own numbers
    taken once: a large tile's roads are five million distances, a quarter of its graph's
    time as calls.)"""
    kx, ky = k
    hypot = math.hypot
    out = {0, len(points) - 1} | set(keep)
    stack = []
    marks = sorted(out)
    for i, j in zip(marks, marks[1:]):
        stack.append((i, j))
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        a, b = points[i], points[j]
        a0, a1 = a
        dx, dy = (b[0] - a0) * kx, (b[1] - a1) * ky
        L = dx * dx + dy * dy
        best, bi = -1.0, None
        if L == 0:
            for m in range(i + 1, j):
                p = points[m]
                d = hypot((p[0] - a0) * kx, (p[1] - a1) * ky)
                if d > best:
                    best, bi = d, m
        else:
            for m in range(i + 1, j):
                p = points[m]
                ax, ay = (p[0] - a0) * kx, (p[1] - a1) * ky
                t = (ax * dx + ay * dy) / L
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                d = hypot(ax - t * dx, ay - t * dy)
                if d > best:
                    best, bi = d, m
        if best > tol:
            out.add(bi)
            stack += [(i, bi), (bi, j)]
    return sorted(out)


def _simplify_plain(points: list, keep: set, tol: float, k: tuple) -> list:
    """``_simplify`` as it was until Dec 18, the distance as a function: the tests'
    reference."""
    kx, ky = k

    def dist(p, a, b):
        ax, ay = (p[0] - a[0]) * kx, (p[1] - a[1]) * ky
        dx, dy = (b[0] - a[0]) * kx, (b[1] - a[1]) * ky
        L = dx * dx + dy * dy
        t = 0 if L == 0 else max(0.0, min(1.0, (ax * dx + ay * dy) / L))
        return math.hypot(ax - t * dx, ay - t * dy)
    out = {0, len(points) - 1} | set(keep)
    stack = []
    marks = sorted(out)
    for i, j in zip(marks, marks[1:]):
        stack.append((i, j))
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        best, bi = -1.0, None
        for m in range(i + 1, j):
            d = dist(points[m], points[i], points[j])
            if d > best:
                best, bi = d, m
        if best > tol:
            out.add(bi)
            stack += [(i, bi), (bi, j)]
    return sorted(out)


def boundary_polygon(osm, relation_id: int) -> list:
    """Outer rings of a boundary relation as lists of (lon, lat)."""
    tags, members = osm.relations[relation_id]
    segs = []
    for m in members:
        kind, ref, role = m
        if kind == "way" and role in ("outer", "") and ref in osm.ways:
            refs = [n for n in osm.ways[ref][1] if n in osm.nodes]
            if len(refs) >= 2:
                segs.append(refs)
    rings = []
    while segs:
        ring = segs.pop()
        changed = True
        while ring[0] != ring[-1] and changed:
            changed = False
            for i, s in enumerate(segs):
                if s[0] == ring[-1]:
                    ring += s[1:]
                elif s[-1] == ring[-1]:
                    ring += s[::-1][1:]
                elif s[-1] == ring[0]:
                    ring = s[:-1] + ring
                elif s[0] == ring[0]:
                    ring = s[::-1][:-1] + ring
                else:
                    continue
                segs.pop(i)
                changed = True
                break
        rings.append([osm.nodes[n] for n in ring])
    return rings


def _inside(p, rings) -> bool:
    x, y = p
    c = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                c = not c
    return c


def _crossing(a, b, rings):
    """First point where segment a-b crosses a ring, as a fraction along a-b."""
    best = None
    for ring in rings:
        for p, q in zip(ring, ring[1:] + ring[:1]):
            d = (b[0] - a[0]) * (q[1] - p[1]) - (b[1] - a[1]) * (q[0] - p[0])
            if d == 0:
                continue
            t = ((p[0] - a[0]) * (q[1] - p[1]) - (p[1] - a[1]) * (q[0] - p[0])) / d
            u = ((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) / d
            if 0 <= t <= 1 and 0 <= u <= 1 and (best is None or t < best):
                best = t
    return best


_BIAS = 1 << 30                 # added to a cell's column and row in its packed key
_RINGS = 240                    # rings of cells around a place in which ``Sides.inside`` looks for old points
_WHOLE = 1 << 40                # coordinates below this go to the compiled side test (exact as doubles)
_HOT_POINTS = 6_000_000         # unpacked points held by all the ``Sides`` of a process, at most
_HOT = {"points": 0, "holders": []}


def _hot_added(sides, n: int) -> None:
    """``n`` more points unpacked by ``sides``: over the limit, all are packed again."""
    import weakref
    if not sides._hot:
        _HOT["holders"].append(weakref.ref(sides))
    _HOT["points"] += n
    if _HOT["points"] > _HOT_POINTS or len(sides._hot) >= 1 << 21:
        for ref in _HOT["holders"]:
            other = ref()
            if other is not None:
                other._hot.clear()
        _HOT["points"] = 0
        _HOT["holders"] = [weakref.ref(sides)]


class _Cells:
    """The cells of a ``Sides`` as the dictionary they were: {(column, row): [(x, y,
    the tile's own), ...]}, each list unpacked when it is asked for."""

    def __init__(self, sides):
        self.sides = sides

    def __len__(self) -> int:
        return len(self.sides.keys)

    def __iter__(self):
        for key in self.sides.keys:
            yield (key >> 32) - _BIAS, (key & 0xffffffff) - _BIAS

    def __contains__(self, cell) -> bool:
        return self.sides._at(cell[0], cell[1]) is not None

    def get(self, cell, default=None):
        return self.sides._cell(cell[0], cell[1]) or default

    def __getitem__(self, cell):
        found = self.sides._cell(cell[0], cell[1])
        if not found:
            raise KeyError(cell)
        return found

    def items(self):
        s = self.sides
        for i, key in enumerate(s.keys):
            yield ((key >> 32) - _BIAS, (key & 0xffffffff) - _BIAS), s._points(i)

    def keys(self):
        return iter(self)

    def values(self):
        return (pts for _, pts in self.items())


class Sides:
    """Which tile a point belongs to: the nearest point of the old tile's roads against
    the nearest of its neighbours' (a Voronoi split that follows the old tile boundary;
    ``osm_xac.tile_sides`` gives the nodes and points along the links).

    The points are kept packed, three bytes each and thirteen a cell, sorted by cell
    (``keys``: (column + 2**30) << 32 | row + 2**30; ``starts``: where each cell's points
    begin; ``dx``, ``dy``: a point's place in its cell; ``own``: 1 for the tile's own;
    ``flags``: per cell 1 if it has own points, 2 if others'). Luxembourg's ``LU00``,
    1.29 million points in 141,807 cells (most of them its neighbours'), takes 6 MB so
    where the cells as lists of tuples took 258 MB, and a build holds every tile's for
    the map (Germany's 307: over 30 GB). ``grid`` gives the cells as the dictionary they
    were; a cell is unpacked when it is first asked for, and all are dropped again when
    a process holds more than ``_HOT_POINTS`` unpacked points."""

    def __init__(self, inside_nodes: list, outside_nodes: list, cell: int = 250):
        self.cell = cell
        grid = {}
        # the tile's mean latitude, for distances in metres (the tile's own, so that the
        # roads come out the same from a whole country's extract and from the tile's part)
        self.lat0 = sum(y for _, y in inside_nodes) / len(inside_nodes) * 0.000009 if inside_nodes else None
        for side, pts in ((True, inside_nodes), (False, outside_nodes)):
            for x, y in pts:
                grid.setdefault((x // cell, y // cell), []).append((x, y, side))
        self._pack(grid)

    def _pack(self, grid: dict) -> None:
        from array import array
        cell = self.cell
        cells = sorted(grid)
        whole = isinstance(cell, int) and 0 < cell <= 256 and all(
            type(x) is int and type(y) is int for pts in grid.values() for x, y, _ in pts)
        self.keys = array("q", [(int(gx) + _BIAS) << 32 | (int(gy) + _BIAS) for gx, gy in cells])
        self.flags = bytes((1 if any(o for _, _, o in grid[c]) else 0) | (2 if not all(o for _, _, o in grid[c]) else 0)
                           for c in cells)
        self._hot = {}
        if not whole:                   # (tests: other cells, fractions) the cells as they are
            self._plain = self._all = {(int(gx), int(gy)): grid[(gx, gy)] for gx, gy in cells}
            self.starts = self.dx = self.dy = self.own = None
            self._c = None
            return
        self._plain = self._all = None
        self._c = None
        self.starts = array("I", [0])
        dx, dy, own = bytearray(), bytearray(), bytearray()
        for gx, gy in cells:
            x0, y0 = gx * cell, gy * cell
            for x, y, o in grid[(gx, gy)]:
                dx.append(x - x0)
                dy.append(y - y0)
                own.append(1 if o else 0)
            self.starts.append(len(dx))
        self.dx, self.dy, self.own = bytes(dx), bytes(dy), bytes(own)

    def __getstate__(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k not in ("_hot", "_all", "_c")}

    def __setstate__(self, state: dict) -> None:
        if "grid" in state:             # as the build caches of earlier versions hold it
            self.cell, self.lat0 = state["cell"], state["lat0"]
            self._pack(state["grid"])
            return
        self.__dict__.update(state)
        self._hot, self._all, self._c = {}, self._plain, None

    def _compiled(self):
        """(the compiled side test, its arguments for the packed cells), False when the
        library is not there, the cells are not packed (tests) or ``NTG1_SIDES=python``;
        with ``NTG1_SIDES=both`` every answer is checked against the Python loop."""
        import ctypes
        import os
        from . import native
        mode = os.environ.get("NTG1_SIDES", "")
        fn = native.side_test() if mode != "python" else None
        if fn is None or self._plain is not None or self.keys.itemsize != 8 or self.starts.itemsize != 4:
            return False
        u8 = ctypes.POINTER(ctypes.c_uint8)
        n = len(self.keys)
        keys = (ctypes.c_int64 * max(1, n)).from_buffer(self.keys) if n else (ctypes.c_int64 * 1)()
        starts = (ctypes.c_uint32 * len(self.starts)).from_buffer(self.starts)
        packed = [ctypes.cast(ctypes.c_char_p(b), u8) for b in (self.dx, self.dy, self.own)]
        return fn, (keys, n, starts) + tuple(packed) + (self.cell,), mode == "both"

    def open(self) -> bool:
        """Unpack every cell, for a job that asks about places all over the tile (its
        roads from OSM: millions of questions, many far from any old road, where looking
        a cell up in the packed form costs twice the time). False when it was open
        already; ``close`` packs it again."""
        if self._all is not None or self._native():
            return False                # (the compiled side test reads the packed cells)
        self._all = dict(self.grid.items())
        return True

    def _native(self):
        c = getattr(self, "_c", None)
        if c is None:
            c = self._c = self._compiled()
        return c

    def close(self) -> None:
        self._all = self._plain

    @property
    def grid(self) -> _Cells:
        return _Cells(self)

    def _at(self, gx: int, gy: int):
        """The index of a cell in ``keys``, None when it has no point."""
        from bisect import bisect_left
        key, keys = (int(gx) + _BIAS) << 32 | (int(gy) + _BIAS), self.keys
        i = bisect_left(keys, key)
        return i if i < len(keys) and keys[i] == key else None

    def _points(self, i: int) -> list:
        """The points of the cell at index ``i``: [(x, y, the tile's own)], in the order
        they were given (own first)."""
        key = self.keys[i]
        if self._plain is not None:
            return self._plain[((key >> 32) - _BIAS, (key & 0xffffffff) - _BIAS)]
        x0, y0 = ((key >> 32) - _BIAS) * self.cell, ((key & 0xffffffff) - _BIAS) * self.cell
        a, b = self.starts[i], self.starts[i + 1]
        return [(x0 + x, y0 + y, o == 1) for x, y, o in zip(self.dx[a:b], self.dy[a:b], self.own[a:b])]

    def _cell(self, gx: int, gy: int):
        """The points of a cell, () when it has none; kept unpacked for the next time."""
        hot = self._hot
        pts = hot.get((gx, gy))
        if pts is None:
            i = self._at(gx, gy)
            pts = self._points(i) if i is not None else ()
            _hot_added(self, len(pts))
            hot[(gx, gy)] = pts
        return pts

    def inside(self, p) -> bool:
        """Whether the old road nearest to ``p`` is the tile's own: compiled
        (``side_test.c``) where the library is built, else ``inside_plain``; the same
        answer."""
        c = getattr(self, "_c", None)
        if c is None:
            c = self._c = self._compiled()
        if c:
            x, y = p
            tx, ty = type(x), type(y)
            if (tx is int or tx is float) and (ty is int or ty is float) \
                    and -_WHOLE < x < _WHOLE and -_WHOLE < y < _WHOLE:
                cell = self.cell
                got = c[0](*c[1], x, y, tx is int, ty is int, int(x // cell), int(y // cell), _RINGS) == 1
                if c[2] and got != self.inside_plain(p):
                    raise AssertionError("the compiled side test and Python's differ at %r" % (p,))
                return got
        return self.inside_plain(p)

    def inside_plain(self, p) -> bool:
        x, y = p
        cx, cy = int(x // self.cell), int(y // self.cell)
        best, found_at = None, None
        hot, cell_of, grid = self._hot, self._cell, self._all
        for r in range(0, _RINGS):
            # the cells of ring r (at distance r in either axis), in the order of a scan
            # of the whole square, column by column; only the ring, so that a point far
            # from the old roads (the Balkans: NAVTEQ had few) costs O(r) per ring, not O(r^2)
            for gx in range(cx - r, cx + r + 1):
                edge = gx == cx - r or gx == cx + r
                for gy in (range(cy - r, cy + r + 1) if edge else ((cy - r, cy + r) if r else (cy,))):
                    if grid is not None:
                        pts = grid.get((gx, gy), ())
                    else:
                        pts = hot.get((gx, gy))
                        if pts is None:
                            pts = cell_of(gx, gy)
                    for qx, qy, side in pts:
                        d = ((qx - x) * 1.117) ** 2 + (qy - y) ** 2
                        if best is None or d < best[0]:
                            best = (d, side)
            if best is not None and found_at is None:
                found_at = r
            if found_at is not None and r >= found_at + 1:
                break
        return bool(best and best[1])


def placements(g: OsmTileGraph) -> dict:
    """{old border key: (way id, direction)} of the border nodes that lie on a road:
    ``direction`` is -1 when the tile's part of the road is towards the way's start, +1
    towards its end (a link is stored in its way's direction, so the border node is the
    link's second or first node). The tile on the other side of the border node has the
    same road with the other direction when the two agree."""
    out = {}
    for _, a, b, _, wid in g.links:
        if wid is not None:
            if a in g.border:
                out[g.border[a]] = (wid, 1)
            if b in g.border:
                out[g.border[b]] = (wid, -1)
    return out


def _border_splits(chains: list, old_border: dict, k: tuple, inside, side: dict, uses: dict,
                   inward: Optional[dict] = None, agreed: Optional[dict] = None,
                   roads: Optional[dict] = None, on: Optional[dict] = None, shared: Optional[set] = None) -> dict:
    """Where the old border nodes lie on the roads: {chain index: {segment index: [(t, key,
    direction)], "drop": {node indexes}}}. ``direction`` is -1 when the tile's part of the
    road is towards the chain's start, +1 towards its end.

    A border node takes the nearest road within ``BORDER_SNAP_M`` that runs into the tile
    as the old road did (``inward[key]``: a point of the old road inside the tile), unless
    the next border node on that road has the tile on the same side. Without
    ``inward`` the road must have the tile on one side and not on the other, read
    ``BORDER_FAR_M`` along it. The road's nodes near the border node take their side from
    it (written to ``side``, so that roads joining there agree): at least the first node
    each way, then up to ``BORDER_FAR_M`` or the first junction. Where the roads of two
    border nodes meet, a node takes its side from the border node nearer along the road
    (the first node each way before any other), so that the tile on the other side,
    which has the same border nodes with the sides reversed, gives the node the other
    side: no node is in both tiles or in neither. That holds between tiles that are
    built together (``shared``: the border nodes whose partner is in such a tile; None:
    no tile is). The partner of any other border node stays as the disc has it, on its
    road, so the first node on the tile's side of such a border node is the tile's
    whatever another border node says: the crossing keeps its road.

    ``agreed``: {key: (way id, direction, metres, inner, outer)} for border nodes whose
    road is decided (by the tiles built together): the node goes on that way and no
    other, on a piece of it within ``metres``, whatever the old road's direction says,
    and before the other border nodes. ``inner`` and ``outer`` name the piece where a
    place is as near to two of them (a border node at a bend): the one whose next node on
    the tile's side or on the other is that one, if there is such a piece. ``roads`` and ``on``: dicts that take every road a border node could
    lie on and the one it is put on (``OsmTileGraph.border_roads``, ``border_on``)."""
    kx, ky = k
    agreed = agreed or {}

    def dist(p, q):
        return math.hypot((p[0] - q[0]) * kx, (p[1] - q[1]) * ky)
    cell = 1000
    grid = {}
    for x, y in old_border.values():
        for gx in range(x // cell - 1, x // cell + 2):
            for gy in range(y // cell - 1, y // cell + 2):
                grid.setdefault((gx, gy), [])
    for ci, (_, _, _, pts) in enumerate(chains):
        for j, (p, q) in enumerate(zip(pts, pts[1:])):
            for gx in range(min(p[0], q[0]) // cell, max(p[0], q[0]) // cell + 1):
                for gy in range(min(p[1], q[1]) // cell, max(p[1], q[1]) // cell + 1):
                    hit = grid.get((gx, gy))
                    if hit is not None:
                        hit.append((ci, j))
    ends = {}                           # node id -> [(chain, index)] of the roads ending there
    for ci, (_, _, chain, _) in enumerate(chains):
        ends.setdefault(chain[0], []).append((ci, 0))
        ends.setdefault(chain[-1], []).append((ci, len(chain) - 1))

    def walk(ci, j, direction, at, t=None, stops=None, far=None, dists=None):
        """The road from the border node in one direction, going on into the next OSM way
        where two ways simply meet: (node ids up to BORDER_FAR_M or the first junction, at
        least one; where the road points; side at the far end). No nodes: the road ends at
        the border node."""
        chain, pts = chains[ci][2], chains[ci][3]
        far = BORDER_FAR_M if far is None else far
        i = j if direction < 0 else j + 1
        acc, nodes, heading = dist(at, pts[i]), [], None
        if stops and any((u - t) * direction > 0 for u in stops.get((ci, j), ())):
            return [], None, None                               # another border node first
        for _ in range(100000):
            if heading is None and acc >= HEADING_M:
                heading = pts[i]
            at_end = i == (0 if direction < 0 else len(chain) - 1)
            onward = [e for e in ends.get(chain[i], ()) if e != (ci, i)] if at_end else []
            if at_end and not onward and not nodes and acc <= BORDER_MERGE_M:
                return [], None, None                           # the road ends here
            nodes.append(chain[i])
            if dists is not None:
                dists.append(acc)
            if acc >= far or uses[chain[i]] > (4 if at_end else 1):
                break                                           # far enough, or a junction
            if at_end:
                if len(onward) != 1:
                    break                                       # a dead end
                ci, i = onward[0]
                chain, pts = chains[ci][2], chains[ci][3]
                direction = 1 if i == 0 else -1
            if stops and (ci, min(i, i + direction)) in stops:
                break                                           # another border node ahead
            acc += dist(pts[i], pts[i + direction])
            i += direction
        return nodes, heading or pts[i], inside(chain[i])

    def cosine(at, towards, other):
        ax, ay = (towards[0] - at[0]) * kx, (towards[1] - at[1]) * ky
        bx, by = (other[0] - at[0]) * kx, (other[1] - at[1]) * ky
        n = math.hypot(ax, ay) * math.hypot(bx, by)
        return (ax * bx + ay * by) / n if n else 0.0

    order = []
    for key, xy in old_border.items():
        cands = set()
        for gx in range(xy[0] // cell - 1, xy[0] // cell + 2):
            for gy in range(xy[1] // cell - 1, xy[1] // cell + 2):
                cands.update(grid.get((gx, gy), ()))
        want = agreed.get(key)
        for ci, j in cands:
            if want is not None and chains[ci][0] != want[0]:
                continue
            p, q = chains[ci][3][j], chains[ci][3][j + 1]
            ax, ay = (xy[0] - p[0]) * kx, (xy[1] - p[1]) * ky       # metres from p
            bx, by = (q[0] - p[0]) * kx, (q[1] - p[1]) * ky
            L = bx * bx + by * by
            t = 0.0 if L == 0 else max(0.0, min(1.0, (ax * bx + ay * by) / L))
            d = math.hypot(ax - t * bx, ay - t * by)
            if d <= (BORDER_SNAP_M if want is None else want[2]):
                order.append((d, key, ci, j, t))

    def runs_in(key, ci, j):
        """Which way the road runs into the tile at the border node (-1, 1), or None with
        the reason; then the road's next node on the tile's side and on the other."""
        at = old_border[key]
        (nodes_b, head_b, far_b), (nodes_a, head_a, far_a) = walk(ci, j, -1, at), walk(ci, j, 1, at)
        if key in agreed:
            direction, why = agreed[key][1], None
            if not (nodes_b if direction < 0 else nodes_a):
                direction, why = None, "no road on the agreed side"
        elif inward is not None and key in inward:
            cb = cosine(at, inward[key], head_b) if nodes_b else -2.0
            ca = cosine(at, inward[key], head_a) if nodes_a else -2.0
            direction, why = (-1 if cb > ca else 1), None
            if max(ca, cb) < INWARD_COS:
                direction, why = None, "the road does not run into the tile there (%.2f, %.2f)" % (cb, ca)
        elif bool(far_b) == bool(far_a):        # the tile on both sides, or on neither
            direction, why = None, "sides %s/%s" % (far_b, far_a)
        else:
            direction, why = (-1 if far_b else 1), None
        first = (nodes_b[0] if nodes_b else None, nodes_a[0] if nodes_a else None)
        if direction is None:
            return None, why, None
        chain = chains[ci][2]
        end = len(chain) - 1 if direction < 0 else 0            # the way's end beyond the border node
        joint = None
        if (j + 1 if direction < 0 else j) == end and uses[chain[end]] == 4 \
                and len([e for e in ends.get(chain[end], ()) if e != (ci, end)]) == 1:
            joint = chain[end]
        return direction, why, (first[::-1] if direction == 1 else first) + (joint,)
    def other_piece(row):
        """For a border node with its road agreed: whether this is not the piece named."""
        want = tuple(agreed[row[1]][3:5])
        if want in ((), (None, None)):
            return False
        beside = runs_in(row[1], row[2], row[3])[2]
        return beside is None or not any(w is not None and w == b for w, b in zip(want, beside))
    found, taken, done = [], {}, set()  # taken: chain -> [distance along the chain]
    for d, key, ci, j, t in sorted(order, key=lambda r: (r[1] not in agreed, r[1] in agreed and other_piece(r), r[0])):
        if key in done and (roads is None or key in agreed):
            continue
        wid, tags, chain, pts = chains[ci]
        direction, why, beside = runs_in(key, ci, j)
        if direction is not None and roads is not None:
            rows = roads.setdefault(key, [])
            if not any(r[1:3] == (wid, direction) for r in rows):
                rows.append((d, wid, direction) + beside)         # the nearest piece of the way first
        if key in done:
            continue
        at = old_border[key]
        along = sum(dist(pts[i], pts[i + 1]) for i in range(j)) + dist(pts[j], at)
        if any(abs(along - a) < BORDER_GAP_M for a, _ in taken.get(ci, ())):
            if REJECTED is not None:
                REJECTED.append((key, "another border node close by on the road", d, tags.get("highway")))
            continue
        if direction is None:
            if REJECTED is not None:
                REJECTED.append((key, why, d, tags.get("highway")))
            continue
        # along a road the tile's side changes at every border node: the next one either
        # way cannot have the tile on the same side (two old roads that OSM has as one, or
        # a node whose own road is not in OSM: the nearer node has the road, this one
        # looks further)
        before = max((r for r in taken.get(ci, ()) if r[0] < along), default=None)
        after = min((r for r in taken.get(ci, ()) if r[0] > along), default=None)
        if any(r is not None and r[1] == direction and abs(r[0] - along) < BORDER_TURN_M for r in (before, after)):
            if REJECTED is not None:
                REJECTED.append((key, "the next border node on the road has the tile on the same side", d, tags.get("highway")))
            continue
        done.add(key)
        taken.setdefault(ci, []).append((along, direction))
        found.append((ci, j, t, key, direction))
        if on is not None:
            on[key] = (wid, direction) + beside
    # the sides of the nodes around each border node, up to the next one on the road
    stops = {}
    for ci, j, t, key, direction in found:
        stops.setdefault((ci, j), []).append(t)
    out = {}
    walks, best = [], {}                # best: node -> ((not first, metres, place), mine)
    for ci, j, t, key, direction in found:
        at, row = old_border[key], []
        for d, is_mine in ((direction, True), (-direction, False)):
            dists = []
            nodes = walk(ci, j, d, at, t, stops, BORDER_FORCE_M, dists)[0]
            row.append(nodes)
            for i, (n, far) in enumerate(zip(nodes, dists)):
                rank = (-1 if i == 0 and is_mine and (shared is None or key not in shared) else min(i, 1), far, at)
                if n not in best or rank < best[n][0]:
                    best[n] = (rank, is_mine)
        walks.append((ci, j, t, key, direction, row[0], row[1]))
    for n, (_, is_mine) in best.items():
        side[n] = is_mine
    for ci, j, t, key, direction, mine, _ in walks:
        chain, pts = chains[ci][2], chains[ci][3]
        entry = out.setdefault(ci, {})
        # a shape point of this road alone, right at the border node, gives way to it
        near = j if direction < 0 else j + 1
        if (len(mine) > 1 and chain[near] == mine[0] and uses[chain[near]] == 1
                and dist(pts[near], old_border[key]) <= BORDER_MERGE_M):
            entry.setdefault("drop", set()).add(near)
        entry.setdefault(j, []).append((t, key, direction))
    return out


class HalfSides:
    """One half of a tile that is split along a line: the points of the tile's area
    (``base``) on one side of ``at`` on an axis (0: a north-south line at x = ``at``, the
    half is west of it when ``low``; 1: an east-west line at y = ``at``). The other half
    is the same with ``low`` reversed, so the two halves cut a crossing road at the same
    point. A half split again has a ``HalfSides`` as its ``base``: a piece of the tile
    then lies on its side of every line above it."""

    def __init__(self, base: Sides, axis: int, at: int, low: bool):
        self.base, self.axis, self.at, self.low = base, axis, at, low
        self.lat0 = getattr(base, "lat0", None)       # the whole tile's, for all its pieces

    def half(self, p) -> bool:
        """The point lies on this piece's side of its line, and of the lines above it."""
        return (p[self.axis] < self.at) == self.low and (not isinstance(self.base, HalfSides) or self.base.half(p))

    def stamp(self) -> tuple:
        """The lines that make the piece: (axis, at, low), then those of the half it
        divides, if it was split from one."""
        own = (self.axis, self.at, self.low)
        return own + self.base.stamp() if isinstance(self.base, HalfSides) else own

    def inside(self, p) -> bool:
        return self.half(p) and self.base.inside(p)

    def open(self) -> bool:
        return self.base.open()

    def close(self) -> None:
        self.base.close()


def tile_graph_from_osm(osm, sides: Sides, *args, **kwargs) -> OsmTileGraph:
    """``_tile_graph_from_osm`` with the tile's ``sides`` unpacked while it works
    (``Sides.open``)."""
    opened = sides.open() if hasattr(sides, "open") else False
    try:
        return _tile_graph_from_osm(osm, sides, *args, **kwargs)
    finally:
        if opened:
            sides.close()


def _tile_graph_from_osm(osm, sides: Sides, old_border: dict,
                        include=VEHICLE, simplify_m: float = SIMPLIFY_M, inward: Optional[dict] = None,
                        agreed: Optional[dict] = None, shared: Optional[set] = None, ferries=None) -> OsmTileGraph:
    """``sides`` says which points belong to the tile; ``old_border``: key -> (x, y) native
    of the old tile's border nodes; ``inward``: key -> a point of the old road inside the
    tile, some way from the border node (which way the road runs into the tile).

    With a selection that leaves vehicle ways out (``include``), such ways are still taken
    in where an old border node needs them: the way a border node lies on, and the ways
    that join a border node's piece of the network to the main part. The old disc has
    roads there, and a crossing that leads nowhere is of no use to the neighbouring tile.

    ``agreed``: {key: (way id, direction, metres, inner, outer)}, the road of border nodes
    that the tiles built together have agreed on (``_border_splits``); a left-out way
    among them is taken in like one a border node lies on, with the ways that join it to
    the roads. ``shared``: the keys of the border nodes whose partner is in a tile that
    is built together with this one (``_border_splits``). ``ferries``: the ferry lines the
    tile keeps from the disc (``ferries.lines``), taken in whatever ``include`` says."""
    lines = set()
    if ferries is not None:
        from .ferries import added
        osm, lines = added(osm, ferries), set(ferries.ways)
    extra, estimate = set(lines), {}
    for _ in range(4):
        g = _graph_once(osm, sides, old_border, include, simplify_m, inward, extra, estimate, agreed, shared)
        more = (g.added | _ways_to_main_part(osm, g, include, extra | g.added)) - extra
        if not more:
            break
        extra |= more
    g.ways_added = len(extra) - len(lines)
    g.by_ship = {key for key, on in g.border_on.items() if on[0] in lines}
    return g


def _set_order(keys) -> list:
    """The whole numbers of ``keys`` in the order CPython's set has them when ``keys`` are
    added to it one after the other (its table of 8 slots and more, a number's slot from
    its value, nine slots tried in a row and then a jump, the table four times the
    count when it is three fifths full). What is not a whole number counts for the
    table's size and has no place in it.

    ``_ways_to_main_part`` looked through a piece's nodes in the order of such a set, and
    which of two chains of ways as short joins the piece follows from that order. For
    OSM's node ids the order is one in every run, and the graphs of every build so far
    were made with it; a border or cut node in the set (a tuple with a text, hashed
    anew each run) sat in some slot and now and then pushed a number to another one
    (Poland's ``PL1A``: one run in six). Here it never does: the order the set had
    whenever those nodes were not in a number's way, on every Python."""
    mask, table, count = 7, [None] * 8, 0

    def put(key):
        h = hash(key)
        i, jump = h & mask, h & 0xFFFFFFFFFFFFFFFF
        while table[i] is not None:
            if i + 9 <= mask:
                for j in range(i + 1, i + 10):
                    if table[j] is None:
                        table[j] = key
                        return
            jump >>= 5
            i = (i * 5 + 1 + jump) & mask
        table[i] = key
    seen = set()
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        count += 1
        if type(key) is int:
            put(key)
        if count * 5 >= mask * 3:
            size = 8
            while size <= (count * 2 if count > 50000 else count * 4):
                size <<= 1
            old, mask, table = table, size - 1, [None] * size
            for k in old:
                if k is not None:
                    put(k)
    return [k for k in table if k is not None]


def _ways_to_main_part(osm, g: OsmTileGraph, include, have: set) -> set:
    """Left-out vehicle ways that join the pieces holding a border node to the largest
    connected part of the graph: the shortest chain of such ways (at most ``JOIN_WAYS``
    looked at), per piece."""
    not_taken = left_out(include)
    if not g.border:
        return set()
    near = {}
    for _, a, b, _, _ in g.links:
        near.setdefault(a, []).append(b)
        near.setdefault(b, []).append(a)
    part_of, parts, added = {}, [], []
    for start in g.nodes:
        if start in part_of:
            continue
        part, stack, order = {start}, [start], [start]
        while stack:
            for n in near.get(stack.pop(), ()):
                if n not in part:
                    part.add(n)
                    stack.append(n)
                    order.append(n)
        for n in part:
            part_of[n] = len(parts)
        parts.append(part)
        added.append(order)
    main = max(range(len(parts)), key=lambda i: len(parts[i]))
    loose = {part_of[n] for n in g.border} - {main}
    if not loose:
        return set()
    others = {wid: [n for n in refs if n in osm.nodes] for wid, (t, refs) in osm.ways.items()
              if not_taken(t) and t.get("area") != "yes" and wid not in have}
    at_node = {}
    for wid, refs in others.items():
        for n in refs:
            at_node.setdefault(n, []).append(wid)
    add = set()
    for i in loose:
        # the ways at the piece's nodes, the nodes in the order a set of them has: as it
        # always was, but for the border and cut nodes in that set (tuples with a text,
        # so in another slot each run), which could push a node to another place and so
        # change the way found first among those as near (``_set_order``). Any other
        # order, the ways' ids for one, joins a quarter of Germany's graphs otherwise
        # than every build before (Dec 18)
        came, queue, goal = {}, [], None
        for n in _set_order(added[i]):
            for wid in at_node.get(n, ()):
                if wid not in came:
                    came[wid] = None
                    queue.append(wid)
        while queue and goal is None and len(came) <= JOIN_WAYS:
            wid = queue.pop(0)
            if any(part_of.get(n) == main for n in others[wid]):
                goal = wid
                break
            for n in others[wid]:
                for nxt in at_node[n]:
                    if nxt not in came:
                        came[nxt] = wid
                        queue.append(nxt)
        while goal is not None:
            add.add(goal)
            goal = came[goal]
    return add


def _graph_once(osm, sides: Sides, old_border: dict, include, simplify_m: float, inward: Optional[dict],
                extra_ways: set, estimate: dict, agreed: Optional[dict] = None, shared: Optional[set] = None) -> OsmTileGraph:
    """The graph with the ways of ``include`` and ``extra_ways`` (ids of left-out ways);
    ``estimate`` caches the sides of nodes between calls."""
    def ways_of(test, ids=()):
        return {wid: (t, [n for n in refs if n in osm.nodes]) for wid, (t, refs) in osm.ways.items()
                if (test(t) or wid in ids) and t.get("area") != "yes"}

    def count_uses(ways):
        uses = {}
        for t, refs in ways.values():
            for i, n in enumerate(refs):
                uses[n] = uses.get(n, 0) + (2 if i in (0, len(refs) - 1) else 1)
        return uses
    roads = ways_of(wanted(include), extra_ways)
    uses = count_uses(roads)
    lat0 = getattr(sides, "lat0", None)
    if lat0 is None:                    # sides without a tile (tests): the roads' mean
        lat0 = sum(osm.nodes[r[0]][1] for _, r in roads.values() if r) / max(1, len(roads))
    k = _metres(lat0)
    g = OsmTileGraph()
    cut_id = [0]
    side = {}

    def node_xy(n):
        return native(*osm.nodes[n])

    def estimated(n):                   # the side by the nearest old road
        if n not in estimate:
            estimate[n] = sides.inside(node_xy(n))
        return estimate[n]

    def inside(n):                      # ... unless a border node says otherwise
        forced = side.get(n)
        return estimated(n) if forced is None else forced

    cut_key, cut_runs = {}, {}

    def add_cut(a, b, a_in):
        """Bisect a-b (native) for the point where the side changes. Both tiles along a
        boundary find the same point: the search starts at the same end for both."""
        lo, hi = 0.0, 1.0
        if sides.inside(a) != a_in or sides.inside(b) == a_in:
            # the ends have their sides from a border node and the boundary estimate does
            # not change between them: the middle (the same point for both tiles)
            lo = hi = 0.5
        for _ in range(20 if lo != hi else 0):
            mid = (lo + hi) / 2
            p = (a[0] + mid * (b[0] - a[0]), a[1] + mid * (b[1] - a[1]))
            if sides.inside(p) == a_in:
                lo = mid
            else:
                hi = mid
        cut_id[0] += 1
        nid = ("cut", cut_id[0])
        g.nodes[nid] = (round(a[0] + lo * (b[0] - a[0])), round(a[1] + lo * (b[1] - a[1])))
        return nid

    kx, ky = k

    def dist(p, q):
        return math.hypot((p[0] - q[0]) * kx, (p[1] - q[1]) * ky)

    def chains_of(ways, uses):
        """(way id, tags, node ids, positions) per way, simplified."""
        out = []
        place_of = osm.nodes.__getitem__
        for wid, (tags, refs) in ways.items():
            if len(refs) < 2:
                continue
            # (``node_xy`` of each, written out: five million nodes for a large tile)
            pts = [(round(p[0] * 72000), round(p[1] / 0.000009)) for p in map(place_of, refs)]
            keep = {i for i, n in enumerate(refs) if uses[n] > 1}
            idx = _simplify(pts, keep, simplify_m, k)
            out.append((wid, tags, [refs[i] for i in idx], [pts[i] for i in idx]))
        return out
    chains = chains_of(roads, uses)

    # 0. An old border node on a way the selection leaves out (a field track that the old
    #    disc has as a road): that way joins the roads, with the left-out ways that lead
    #    from it to the nearest road, so the crossing stays connected.
    others = {wid: v for wid, v in ways_of(left_out(include)).items() if wid not in roads}
    if others and old_border:
        def keys_of(found):
            return {key for entry in found.values() for j, rows in entry.items() if j != "drop" for _, key, _ in rows}
        # (as the tile would on its own, whatever road is agreed for a border node: the
        # ways it takes in for the node are the same then, and an agreed way is one more)
        have = keys_of(_border_splits(chains, old_border, k, estimated, {}, uses, inward))
        left = {key: xy for key, xy in old_border.items() if key not in have}
        ouses = count_uses(others)
        ochains = chains_of(others, ouses)
        hit = {ochains[ci][0] for ci in _border_splits(ochains, left, k, estimated, {}, ouses, inward)} if left else set()
        hit |= {road[0] for road in (agreed or {}).values() if road[0] in others}
        if hit:
            at_node = {}
            for wid, (_, refs) in others.items():
                for n in refs:
                    at_node.setdefault(n, []).append(wid)
            add = set()
            for start in hit:
                came, queue, goal = {start: None}, [start], None
                while queue and goal is None:
                    wid = queue.pop(0)
                    if any(n in uses for n in others[wid][1]):
                        goal = wid
                        break
                    if len(came) > JOIN_WAYS:
                        break
                    for n in others[wid][1]:
                        for nxt in at_node[n]:
                            if nxt not in came:
                                came[nxt] = wid
                                queue.append(nxt)
                add.add(start)
                while goal is not None:
                    add.add(goal)
                    goal = came[goal]
            roads.update({wid: others[wid] for wid in add})
            uses = count_uses(roads)
            chains = chains_of(roads, uses)
            g.added = add

    # 1. Old border nodes on a road: the road is cut exactly there. The sides only say
    #    roughly where the tile ends (up to a few hundred metres off between sparse nodes),
    #    so near a border node the road's nodes take their side from it.
    on = {}
    splits = _border_splits(chains, old_border, k, estimated, side, uses, inward, agreed, g.border_roads, on, shared)
    used_k = set()
    for ci, (wid, tags, chain, pts) in enumerate(chains):
        here = splits.get(ci, {})
        items = []                      # ("n", node id) and ("b", border key, direction)
        for i, n in enumerate(chain):
            if i not in here.get("drop", ()):
                items.append(("n", n))
            for _, key, direction in sorted(here.get(i, ())):
                items.append(("b", key, direction))
        for u, v in zip(items, items[1:]):
            if u[0] == "n" and v[0] == "n":
                a, b = u[1], v[1]
                ia, ib = inside(a), inside(b)
                if ia and ib:
                    g.nodes.setdefault(a, node_xy(a))
                    g.nodes.setdefault(b, node_xy(b))
                    g.links.append((len(g.links), a, b, tags, wid))
                elif ia != ib:
                    c = add_cut(node_xy(a), node_xy(b), ia)
                    cut_key[c] = (wid, a, b)
                    cut_runs[c] = -1 if ia else 1
                    n = a if ia else b
                    g.nodes.setdefault(n, node_xy(n))
                    g.links.append((len(g.links), a, c, tags, wid) if ia else (len(g.links), c, b, tags, wid))
                continue
            # a border node: one link, towards its inside
            if u[0] == "n" and v[2] < 0 and inside(u[1]):
                a, b = u[1], ("border", v[1])
                g.nodes.setdefault(a, node_xy(a))
            elif v[0] == "n" and u[0] == "b" and u[2] > 0 and inside(v[1]):
                a, b = ("border", u[1]), v[1]
                g.nodes.setdefault(b, node_xy(b))
            elif u[0] == "b" and v[0] == "b" and u[2] > 0 and v[2] < 0:
                a, b = ("border", u[1]), ("border", v[1])
            else:
                continue
            for n in (a, b):
                if isinstance(n, tuple) and n[0] == "border" and n[1] not in used_k:
                    used_k.add(n[1])
                    g.nodes[n] = old_border[n[1]]
                    g.border[n] = n[1]
            g.links.append((len(g.links), a, b, tags, wid))
    g.on_road = len(used_k)
    # 2. Roads that leave the tile elsewhere: a cut near a border node not matched yet ends on it
    cuts = [n for n in g.nodes if isinstance(n, tuple) and n[0] == "cut"]
    pairs = sorted((dist(g.nodes[c], xy), c, key) for key, xy in old_border.items() for c in cuts
                   if dist(g.nodes[c], xy) <= BORDER_SNAP_M)
    used_c = set()
    for _, c, key in pairs:
        if c in used_c or key in used_k:
            continue
        if agreed and key in agreed and agreed[key][:2] != (cut_key[c][0], cut_runs[c]):
            continue                    # its road is decided: this one or none
        wid, a, b = cut_key[c]
        on[key] = (wid, cut_runs[c]) + ((a, b) if cut_runs[c] < 0 else (b, a)) + (None,)
        used_c.add(c)
        used_k.add(key)
        g.nodes[c] = old_border[key]
        g.border[c] = key
    g.free_cuts = {c: cut_key[c] for c in cuts if c not in g.border}
    g.border_on = {key: on[key] for key, road in placements(g).items() if on.get(key, ())[:2] == road}
    # a border node no clipped road reaches still has to exist (the neighbour points at it):
    # join it to the nearest node of the new graph, or keep it on its own
    for key in old_border:
        if key in used_k:
            continue
        xy = old_border[key]
        nid = ("border", key)
        g.nodes[nid] = xy
        g.border[nid] = key
        near = min(((dist(v, xy), n) for n, v in g.nodes.items() if n != nid and n not in g.border),
                   default=None, key=lambda dn: dn[0])
        if near and near[0] <= CONNECT_M:
            g.links.append((len(g.links), nid, near[1], None, None))
        else:
            g.unmatched_border.append(key)
    return g
