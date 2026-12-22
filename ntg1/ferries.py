"""The sea ferries that leave a rebuilt tile (docs/COUNTRIES.md, "Ferries").

OSM's ferries are no roads (``route=ferry``), so a tile built from OSM loses the lines
that leave the original tile over the sea. Their old border nodes stay, without a road,
and the tiles behind them, which stay as the disc has them, keep their half of a line
that nobody can board: Klaipeda - Karlshamn, Klaipeda - Kiel.

On the disc a line is a chain of two-way links with the Ferry flag (``PAIR_FERRY``, the
unit's route option), speed category 7, the class of its importance and its harbours as
road number ("KLAIPEDA-KIEL" in ``ZF-NAMEN``). It goes from tile to tile over border nodes
like any road, and levels 2-4 hold it from the harbour to the border node as one link
with the same flag.

``lines`` finds the lines a tile keeps from the disc: along the old links from every old
border node that a ferry leaves by to its harbour, if OSM still has a ferry for cars
between the line's two harbours. The harbour abroad is where the line ends on the disc,
followed through the tiles behind the border node. (Klaipeda - Sassnitz, on the disc of
2017, is in no extract of 2026: it is left out.) A line that only passes the tile stays:
its extract does not speak for the harbours of others.

At its harbour a line ends at a road of today (``_gate``): harbours move within a town, so
the way goes from where OSM's ferry lands along the harbour's roads to the first node of
the network that cars can drive to and from. The old line is left where it is nearest to
that node. ``osm_tile.tile_graph_from_osm`` takes the lines as ways of their own
(``OLD_FERRY``), one for each old link, so they are cut and paired at the line of a split
tile, get their levels and are drawn on the map like a road; ``osm_xac.new_tile_input``
gives them the old links' attributes.
"""
from __future__ import annotations

import collections
import heapq
import math
from struct import unpack_from

from .core import demand
from .local_records import PAIR_FERRY
from .model import distance_m, lonlat, native
from .osm_pbf import OsmData

OLD_FERRY = "old ferry"                 # the ``highway`` value of a kept line's ways
HARBOUR_M = 10000.0                     # the harbour of a line on the disc and in OSM: at most this far apart,
HARBOUR_SHARE = 0.3                     # and this share of the way between its two (the sides of a strait)
PART_SHARE, STRAIGHT = 0.2, 1.05        # a line the extract cuts off at sea: at least this share of the way,
                                        # and the way over its end at most this much longer
ROAD_M = 3000.0                         # the road a line ends at: at most this far from where it lands
FIRST_M = 1000.0                        # a node this far from the border node, so that a tile's split line cuts
                                        # the line and not the piece whose side the border node decides
NODE_M = 30.0                           # an old node this near to where a line is left serves for it
MAX_TILES = 100                         # tiles a line is followed through
CLOSED = ("no", "private")
SHUT = ("no", "private", "destination", "delivery", "permit", "agricultural", "forestry", "military")


def car_ferry(tags: dict) -> bool:
    """A ferry of OSM that takes cars, as far as its tags say, and is not a road as well (a
    prepared extract can have the short ones between two of its roads as roads)."""
    if tags.get("route") != "ferry" or "highway" in tags:
        return False
    for key in ("motorcar", "motor_vehicle", "vehicle", "access"):
        if key in tags:
            return tags[key] not in CLOSED
    return True


# -- the lines on the disc -----------------------------------------------------------------

class _Tile:
    """A detailed tile of the disc: its links, which of them are ferries, its border nodes."""

    def __init__(self, disc, name: str):
        from .attributes import AttributeDictionary
        from .geometry import GeometryDecoder
        member = next(m for m in disc.members if m.name == name + "_1.xac")
        self.map = GeometryDecoder.decode(disc, member, plain=True)
        self._words = AttributeDictionary.decode(disc).words
        self._parts = {}
        self._links = {e.recordOffset: e for e in self.map.edges}
        self.at = collections.defaultdict(list)     # node -> its links
        for e in self.map.edges:
            self.at[e.from_].append(e)
            self.at[e.to].append(e)
        index = {p.recordOffset: i for i, p in enumerate(self.map.points)}
        # the border nodes that lead somewhere, and where (the slot of level 1)
        self.border = {index[b.recordOffset]: b.slots[0] for b in self.map.boundaryNodes
                       if b.recordOffset in index and not b.slots[0].is_empty}
        self.by_slot = {(b.blockID, b.nodeByteOffset): index[b.recordOffset] for b in self.map.boundaryNodes
                        if b.recordOffset in index}

    def xy(self, n: int) -> tuple:
        return self.map.points[n].x, self.map.points[n].y

    def attribute(self, e):
        """The link's attribute (``attributes.PayloadParts``), of the link it shares it with."""
        from .attributes import AttributeDecoder
        at = e.recordOffset if e.payloadReferenceOffset is None else e.payloadReferenceOffset
        if at not in self._parts:
            self._parts[at] = AttributeDecoder.split(self._links[at].attributeWords, self._words)
        return self._parts[at]

    def ferry(self, e) -> bool:
        pair = self.attribute(e).pairWords
        return bool(pair and pair[1] & PAIR_FERRY)

    def ferries(self, n: int) -> list:
        """[(link, the node at its other end)] of the ferries at a node."""
        return [(e, e.to if e.from_ == n else e.from_) for e in self.at[n] if self.ferry(e)]

    def harbour(self, n: int) -> bool:
        """Whether a road joins the ferries at a node."""
        return any(not self.ferry(e) for e in self.at[n])


def _owners(disc) -> dict:
    """{global number of a level-1 block: tile (``ED722_LT0J``)}."""
    from .subset import tile_table
    table = tile_table(disc, strict=False)
    return {first + i: "ED722_" + code for t, code in enumerate(table.codes)
            for count, first in [table.rows[(t, 1)]] for i in range(count)}


def _beyond(slot, owners: dict, tiles) -> list:
    """Where the ferry that crosses to the border slot ``slot`` lands: the harbours, [(x,
    y)], followed through the tiles behind it (``tiles(name)``: a ``_Tile``)."""
    found, seen, slots = [], set(), [slot]
    while slots and len(seen) < MAX_TILES:
        slot = slots.pop()
        name = None if slot.is_empty else owners.get(slot.blockID)
        if name is None or (slot.blockID, slot.nodeByteOffset) in seen:
            continue
        seen.add((slot.blockID, slot.nodeByteOffset))
        tile = tiles(name)
        start = tile.by_slot.get((slot.blockID, slot.nodeByteOffset))
        if start is None:
            continue
        nodes, todo = {start}, [start]
        while todo:
            n = todo.pop()
            if tile.harbour(n):
                found.append(tile.xy(n))
                continue
            if n != start and n in tile.border:
                slots.append(tile.border[n])
            for _, m in tile.ferries(n):
                if m not in nodes:
                    nodes.add(m)
                    todo.append(m)
    return found


def _from_border(tile: _Tile, start: int) -> tuple:
    """The ferries of a tile from one of its border nodes: ({harbour or other border node:
    [(link, node it is taken from, node it leads to)] of the shortest way there}, whether
    any of them is a harbour). No way goes on through a harbour."""
    far, came, queue, ends = {start: 0.0}, {}, [(0.0, start)], []
    while queue:
        d, n = heapq.heappop(queue)
        if d > far[n]:
            continue
        if n != start and (n in tile.border or tile.harbour(n)):
            ends.append(n)
            if tile.harbour(n):
                continue
        for e, m in tile.ferries(n):
            dm = d + distance_m(tile.xy(n), tile.xy(m))
            if dm < far.get(m, math.inf):
                far[m], came[m] = dm, (e, n)
                heapq.heappush(queue, (dm, m))
    ways = {}
    for end in ends:
        way, n = [], end
        while n != start:
            e, before = came[n]
            way.append((e, before, n))
            n = before
        ways[end] = way[::-1]
    return ways, any(tile.harbour(n) for n in ends)


def line_names(numbers: bytes, tokens: bytes) -> list:
    """The texts of a tile's ``ZF-NAMEN`` section, which a link's list words name (``tokens``:
    ``ZF-TOKEN`` of ``ED722.xah``; both with their frames; docs/archive/LOCALITY-NAMES.md)."""
    count = unpack_from(">H", tokens, 22)[0]
    parts = []
    for i in range(count):
        token = tokens[28 + 10 * i:38 + 10 * i].split(b"\0", 1)[0]
        end = token.find(b"\2")
        parts.append(token if end < 0 else token[:end + 1])
    n, words, _, _, stream, _ = unpack_from(">6I", numbers, 36)
    out, before, at = [], b"", stream
    for i in range(n):
        text = bytearray(before[:unpack_from(">H", numbers, words + 2 * i)[0] & 31])
        while not text.endswith(b"\2"):
            code = numbers[at]
            at += 1
            if code == 1:
                text.append(numbers[at])
                at += 1
            elif code == 2:
                text.append(2)
            elif code == 3:
                size = numbers[at]
                text += numbers[at + 1:at + 1 + size]
                at += 1 + size
            else:
                demand(6 <= code < 6 + count, "Unknown code in ZF-NAMEN")
                text += parts[code - 6]
        before = bytes(text)
        out.append(before[:-1].decode("latin-1"))
    return out


def _names(disc, name: str) -> list:
    from .osm_xac import _sections_of
    members = {m.name: m for m in disc.members}
    return line_names(dict(_sections_of(disc, members[name + "_1.xac"]))["ZF-NAMEN"],
                      dict(_sections_of(disc, members["ED722.xah"]))["ZF-TOKEN"])


# -- the lines in OSM ------------------------------------------------------------------------

def osm_lines(osm) -> list:
    """The car ferries of an extract's part: for each line (its ways joined at the nodes they
    share) the nodes where its ways end, [[((x, y), node, loose)]]; ``loose``: neither a
    road nor another way of the line is there, the extract may have cut the line off."""
    ways = [[n for n in refs if n in osm.nodes] for tags, refs in osm.ways.values() if car_ferry(tags)]
    ways = [refs for refs in ways if len(refs) > 1]
    group = {}

    def find(n):
        while group.setdefault(n, n) != n:
            group[n] = group[group[n]]
            n = group[n]
        return n
    for refs in ways:
        for n in refs[1:]:
            group[find(n)] = find(refs[0])
    ends, uses = collections.defaultdict(set), collections.Counter(n for refs in ways for n in refs)
    for refs in ways:
        ends[find(refs[0])] |= {refs[0], refs[-1]}
    ashore = {n for tags, refs in osm.ways.values() if "highway" in tags for n in refs if n in uses}
    return [sorted((native(*osm.nodes[n]), n, uses[n] == 1 and n not in ashore) for n in found) for found in ends.values()]


def _runs(harbour: tuple, abroad: list, lines: list) -> list:
    """Where the lines of OSM (``osm_lines``) that run between ``harbour`` and one of the
    harbours ``abroad`` land at ``harbour``: [((x, y), node)], none when no line does. A
    line the extract has only the near part of (Tallinn - Mariehamn in Estonia's ends in the
    open sea) counts for the harbours it is on the straight way to."""
    out = []
    for ends in lines:
        for other in abroad:
            size = distance_m(harbour, other)
            reach = min(HARBOUR_M, HARBOUR_SHARE * size)
            if any(distance_m(p, other) <= reach or loose and distance_m(harbour, p) >= PART_SHARE * size
                   and distance_m(harbour, p) + distance_m(p, other) <= STRAIGHT * size for p, _, loose in ends):
                out += [(p, n) for p, n, _ in ends if distance_m(p, harbour) <= reach]
    return out


def open_roads(osm, wanted) -> dict:
    """{node: how many nodes the part of the roads it is on has}: the roads
    (``wanted(tags)``) that cars may drive, without those OSM closes to the public, in parts
    whose nodes are reached from each other with the one-ways respected. A yard that can
    only be left is a part of its own, and so is an island."""
    from .link_attributes import osm_direction
    ahead, back = collections.defaultdict(list), collections.defaultdict(list)
    for tags, refs in osm.ways.values():
        if not wanted(tags) or tags.get("area") == "yes" or tags.get("highway") == "pedestrian" \
                or any(tags.get(k) in SHUT for k in ("access", "vehicle", "motor_vehicle", "motorcar")):
            continue
        way = osm_direction(tags, True)
        refs = [n for n in refs if n in osm.nodes]
        for a, b in zip(refs, refs[1:]):
            if way != "backward":
                ahead[a].append(b)
                back[b].append(a)
            if way != "forward":
                ahead[b].append(a)
                back[a].append(b)
    order, seen = [], set()                         # the nodes as a search along the roads leaves them
    for root in {**ahead, **back}:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(ahead.get(root, ())))]
        while stack:
            n, onward = stack[-1]
            m = next((m for m in onward if m not in seen), None)
            if m is None:
                order.append(n)
                stack.pop()
            else:
                seen.add(m)
                stack.append((m, iter(ahead.get(m, ()))))
    part, size = {}, {}
    for root in reversed(order):                    # ... and back against them: a part at a time
        if root in part:
            continue
        part[root], found = root, [root]
        for n in found:
            for m in back.get(n, ()):
                if m not in part:
                    part[m] = root
                    found.append(m)
        size[root] = len(found)
    return {n: size[root] for n, root in part.items()}


def _gate(osm, place: tuple, landing, roads: dict, inside):
    """The node of the open roads (``roads``: ``open_roads``; those ``inside`` the tile) by
    which cars come to the ship that lands at the node ``landing``: along the extract's
    roads, whatever they are, since a harbour's own are service roads the tile leaves out,
    the first one of the largest part around (what is nearest as the crow flies can be
    behind a fence); without such a way the nearest one. None beyond ``ROAD_M``."""
    from .osm_tile import VEHICLE
    reach = ROAD_M / (111320 * 0.000009)
    around = {n: native(lon, lat) for n, (lon, lat) in osm.nodes.items() if abs(lat / 0.000009 - place[1]) <= reach}
    near = collections.defaultdict(set)
    for tags, refs in osm.ways.values():
        if tags.get("highway") in VEHICLE and tags.get("area") != "yes":
            for a, b in zip(refs, refs[1:]):
                if a in around and b in around:
                    near[a].add(b)
                    near[b].add(a)
    far, queue, found = {landing: 0.0}, [(0.0, landing)], []
    while queue:
        d, n = heapq.heappop(queue)
        if d > far[n]:
            continue
        if n in roads:
            found.append((d, n))
        for m in near.get(n, ()):
            dm = d + distance_m(around[n], around[m])
            if dm <= ROAD_M and dm < far.get(m, math.inf):
                far[m] = dm
                heapq.heappush(queue, (dm, m))
    if not found:
        found = [(d, n) for d, n in ((distance_m(p, place), n) for n, p in around.items() if n in roads) if d <= ROAD_M]
    return next((n for _, _, n in sorted((-roads[n], d, n) for d, n in found) if inside(around[n])), None)


# -- the lines a tile keeps --------------------------------------------------------------------

def _towards(a: tuple, b: tuple, share: float) -> tuple:
    return round(a[0] + share * (b[0] - a[0])), round(a[1] + share * (b[1] - a[1]))


def _nearest(way: list, p: tuple) -> tuple:
    """(metres, number of the piece, share of that piece) of the place on ``way`` ([(x, y)])
    that is nearest to ``p``."""
    k = math.cos(math.radians(p[1] * 0.000009)) / (72000 * 0.000009)        # units of y in one of x
    best = None
    for i, (a, b) in enumerate(zip(way, way[1:])):
        dx, dy = (b[0] - a[0]) * k, b[1] - a[1]
        size = dx * dx + dy * dy
        s = 0.0 if size == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * k * dx + (p[1] - a[1]) * dy) / size))
        d = distance_m(_towards(a, b, s), p)
        if best is None or d < best[0]:
            best = d, i, s
    return best


def _keep(old: _Tile, way: list, texts: list, out: OsmData, road=None, place=None) -> None:
    """The old links of ``way`` (``_from_border``) into ``out`` as ways of their own, each
    in the direction the old link is stored in; with ``road`` (a node of the extract at
    ``place``) only up to the point nearest to it, and from there to it."""
    spots = [old.xy(way[0][1])] + [old.xy(n) for _, _, n in way]
    last, share = len(way) - 1, 1.0
    if road is not None:
        _, last, share = _nearest(spots, place)
        size = distance_m(spots[last], spots[last + 1])
        share = 0.0 if share * size < NODE_M else 1.0 if (1.0 - share) * size < NODE_M else share

    def node(i: int, s: float) -> tuple:
        """(id, place) of the node at the share ``s`` of piece ``i``."""
        e, a, b = way[i]
        if s in (0.0, 1.0):
            return ("ferry", old.map.points[b if s else a].recordOffset, 0, 0), spots[i + int(s)]
        p = _towards(spots[i], spots[i + 1], s)
        return ("ferry", e.recordOffset) + p, p
    for i, (e, a, _) in enumerate(way[:last + 1]):
        end, size = share if i == last else 1.0, distance_m(spots[i], spots[i + 1])
        cuts = {0.0, end}
        if size > 2 * FIRST_M:
            cuts |= ({FIRST_M / size} if i == 0 else set()) | ({1.0 - FIRST_M / size} if i == last and road is None else set())
        nodes = [node(i, s) for s in sorted(cuts) if s <= end]
        if i == last and road is not None:
            nodes.append((road, place))
        numbers = [w & 0x3FFF for w in old.attribute(e).listWords]
        tags = {"highway": OLD_FERRY, "old": e.recordOffset, "line": next((texts[w] for w in numbers if w < len(texts)), None)}
        for (m, p), (n, q) in zip(nodes, nodes[1:]):
            if p != q:
                out.ways[("ferry", e.recordOffset) + p + q] = tags, [m, n] if e.from_ == a else [n, m]
                out.nodes.update((k, lonlat(*xy)) for k, xy in ((m, p), (n, q)) if k != road)


def lines(disc, tile: str, osm, wanted, inside=lambda p: True) -> tuple:
    """(the ferry lines ``tile`` keeps from the disc as an ``OsmData``: a way for each old
    link, with the nodes that the extract does not have, None without any; [(a line's
    name, whether it stays)]).

    ``osm()``: the tile's part of the extract (asked for only when a ferry leaves the old
    tile); ``wanted(tags)``: the roads the tile is built with; ``inside(p)``: whether a
    place is in the tile (the whole one, for the halves of a split tile: both keep the
    same lines and each cuts them on its side)."""
    old = _Tile(disc, tile)
    starts = [n for n in old.border if old.ferries(n)]
    if not starts:
        return None, []
    osm, owners, texts = osm(), _owners(disc), _names(disc, tile)
    running, roads, read, out, told = osm_lines(osm), None, {tile: old}, OsmData(), {}

    def tiles(name: str) -> _Tile:
        if name not in read:
            read[name] = _Tile(disc, name)
        return read[name]
    for start in starts:
        ways, lands = _from_border(old, start)
        for end, way in ways.items():
            if lands and not old.harbour(end):
                continue                        # a branch of a line that lands in the tile
            name = next((texts[w & 0x3FFF] for w in old.attribute(way[0][0]).listWords if w & 0x3FFF < len(texts)), "without a name")
            told.setdefault(name, False)
            if not lands:                       # it only passes, from border node to border node
                if start < end:
                    _keep(old, way, texts, out)
                told[name] = True
                continue
            landings = _runs(old.xy(end), _beyond(old.border[start], owners, tiles), running)
            if not landings:
                continue
            spots = [old.xy(way[0][1])] + [old.xy(n) for _, _, n in way]
            if roads is None:
                roads = open_roads(osm, wanted)
            road = _gate(osm, *min(landings, key=lambda end: _nearest(spots, end[0])[0]), roads, inside)
            if road is not None:
                _keep(old, way, texts, out, road, native(*osm.nodes[road]))
                told[name] = True
    return (out if out.ways else None), sorted(told.items())


def added(osm, kept: OsmData) -> OsmData:
    """An extract's part with the lines a tile keeps among its ways."""
    out = OsmData()
    out.ways, out.nodes = {**osm.ways, **kept.ways}, {**osm.nodes, **kept.nodes}
    out.relations, out.node_tags = osm.relations, osm.node_tags
    return out
