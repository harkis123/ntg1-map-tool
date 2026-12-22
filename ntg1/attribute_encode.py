"""Attribute words for links from OpenStreetMap (ROADMAP M5).

The inverse of ``link_attributes.decode``: from a model link (``model.Link``) and its OSM
tags, the expanded attribute word and pair words a disc link would carry
(docs/ATTRIBUTES.md, docs/XAC-ROUTING.md):

| Bits | From |
|---|---|
| 2-0 routing class | OSM road type and access (``routing_class``); 0 most important .. 7 |
| 4-3 direction | the link's direction (relative to its stored from -> to) |
| 7-5 speed category - 1 | the link's speed category (``maxspeed`` or the class default) |
| 10 ramp, 12 not controlled access, 13 dual carriageway | link fields |
| 16 carries both directions | two-way, or one carriageway of a dual road |
| 17 multi-lane | ``lanes`` >= 3 (both directions) |
| 19 high-speed | ``maxspeed`` >= 110 |
| 30 pair words | roundabout (word 0 bit 8), tunnel (11), bridge (10), unpaved (1), ramp (word 1 bit 7) |
| 29 list | road numbers; only when the caller supplies list words |
| 25, 24, 11, 9, 8 and the rest | the most common value on disc links of the same kind (``Templates``) |

Two ways to use it:

* ``Templates.learn(rows)`` from links of the disc matched to OSM (``osm_match``), then
  ``encode(link, tags, templates)`` for a new road;
* ``inherit(word, pair, link, tags)`` for an OSM road that matches a road of the disc:
  keep the disc's word and change only what OSM states explicitly (one-way, maxspeed).

The routing class drives the router (docs/XAC-ROUTING.md), so ``routing_class`` follows
the measured distribution per OSM road type (motorway 0, trunk 1, primary 2, secondary 3,
tertiary and local roads 4, restricted 6, steps and pedestrian 7).
"""
from __future__ import annotations

import collections
import re
from dataclasses import dataclass, field
from typing import Optional

from .model import PEDESTRIAN

DIRECTION_BITS = {"both": 0, "forward": 0x08, "backward": 0x10, "closed": 0x18}
SET_BY_FIELDS = 0x7 | 0x18 | 0xE0 | 0x400 | 0x1000 | 0x2000 | 0x10000 | 0x20000 | 0x80000 | 0x40000000 | 0x20000000

ROUTING_CLASS = {
    "motorway": 0, "motorway_link": 1, "trunk": 1, "trunk_link": 1,
    "primary": 2, "primary_link": 2, "secondary": 3, "secondary_link": 3,
    "tertiary": 4, "tertiary_link": 4, "unclassified": 4, "residential": 4, "living_street": 4,
    "service": 6, "track": 6, "road": 4,
    "pedestrian": 6, "footway": 6, "path": 6, "cycleway": 6, "bridleway": 6, "steps": 7,
}
RESTRICTED = ("private", "no", "destination")
CLOSED_CLASS = 6            # the disc's classes 6 and 7: restricted roads, roads being built
# A service road or a track that the disc does not have: a restricted local road, slow.
# The disc's own (57 % of its links under paved tracks are class 4 at 71-90 km/h) keep
# their word through ``inherit``; a new one must not become a short cut through fields
# and yards, for the router or for the long-distance levels.
MINOR, MINOR_CLASS, MINOR_SPEED = ("service", "track"), 6, 7


def _kmh(tags: dict) -> Optional[int]:
    m = re.match(r"(\d+)", (tags or {}).get("maxspeed", ""))
    return int(m.group(1)) if m else None


def _lanes(tags: dict) -> Optional[int]:
    try:
        return int((tags or {}).get("lanes", ""))
    except ValueError:
        return None


def restricted(tags: dict) -> bool:
    tags = tags or {}
    return tags.get("access") in RESTRICTED or tags.get("motor_vehicle") in RESTRICTED


def routing_class(tags: dict) -> int:
    hw = (tags or {}).get("highway", "road")
    cls = ROUTING_CLASS.get(hw, 4)
    if restricted(tags):                # also a motorway OSM closes: a section not yet opened
        cls = max(cls, CLOSED_CLASS)
    return cls


def _kind(link, tags: dict) -> tuple:
    """What a template is chosen by."""
    direction = "closed" if link.direction == "closed" else ("both" if link.direction == "both" else "oneway")
    return (routing_class(tags), direction, bool(link.ramp), bool(link.roundabout), bool(link.tunnel),
            bool(link.bridge), bool(link.unpaved), bool(link.controlled_access), bool(link.dual_carriageway))


def field_bits(link, tags: dict, cls: Optional[int] = None) -> int:
    """The bits set from the link's fields (all of ``SET_BY_FIELDS`` except 29 and 30)."""
    cls = routing_class(tags) if cls is None else cls
    w = cls | DIRECTION_BITS[link.direction] | ((max(1, min(8, link.speed_category)) - 1) << 5)
    if link.ramp:
        w |= 0x400
    if not link.controlled_access:
        w |= 0x1000
    if link.dual_carriageway:
        w |= 0x2000
    if link.direction == "both" or link.dual_carriageway:
        w |= 0x10000
    lanes = _lanes(tags)
    if lanes is not None and lanes >= 3:    # bit 17: carriageways, slip roads and two-way roads of kind 2 (bits 12-10)
        if link.dual_carriageway or link.ramp:
            w |= 0x20000
        elif link.direction == "both":
            w = w & ~0x1000 | 0x20800
    kmh = _kmh(tags)
    if kmh is not None and kmh >= 110:
        w |= 0x80000
    return w


def pair_words(link, template: Optional[tuple] = None, cls: int = CLOSED_CLASS) -> tuple:
    """Pair words (without continuation bits) for a link that needs them, else ().
    ``cls``: the link's routing class. Bit 1 of word 0 is on tracks and unpaved roads of
    class 6 alone: all 342,611 links of V19 that have it (every 14th tile). An unpaved
    public road has no mark of its own on the disc; in Lithuania it was on 152,000 links
    of class 4."""
    unpaved = link.unpaved and cls == CLOSED_CLASS
    if not (link.roundabout or link.tunnel or link.bridge or unpaved or link.ramp):
        return ()
    w0, w1 = (template or (0, 0))
    # (bit 2, the pedestrian zone's, is on closed links alone: V19 7,866 of 7,866)
    w0 &= ~(0x100 | 0x800 | 0x400 | 0x2 | (0 if link.direction == "closed" else 0x4)) & 0x7FFF
    w1 &= ~0x80 & 0x7FFF
    w0 |= (0x100 if link.roundabout else 0) | (0x800 if link.tunnel else 0) | \
        (0x400 if link.bridge else 0) | (0x2 if unpaved else 0)
    w1 |= 0x80 if link.ramp else 0
    return (w0, w1)


def _road(tags: dict) -> tuple:
    tags = tags or {}
    return (tags.get("highway", "road"), restricted(tags), "ref" in tags)


@dataclass
class Templates:
    """Learned from disc links matched to OSM: the most common routing class and speed
    category per OSM road type (with access and route number), and the most common
    remaining bits and pair words per kind of link.

    Class and speed are not learned from a link ``far_below`` the OSM road. In a tile
    whose only motorway in OSM was opened after 2017, the disc links under it are the
    class-6 roads of the building site, and every new motorway piece there was coded
    class 6 (Czechia v6: D11 north of Hradec Kralove, D55 at Otrokovice, 19 km, and the
    motorways around them cut off; docs/LONG-ROUTES.md)."""
    classes: dict = field(default_factory=dict)     # (highway, restricted, has ref) -> class
    speeds: dict = field(default_factory=dict)      # (highway, restricted, has ref, oneway) -> category
    words: dict = field(default_factory=dict)       # kind -> bits outside SET_BY_FIELDS
    pairs: dict = field(default_factory=dict)       # kind -> pair words
    by_class: dict = field(default_factory=dict)    # routing class -> bits (fallback)

    @staticmethod
    def learn(rows) -> "Templates":
        """``rows``: (model link from the OSM tags, tags, disc word, disc pair words)."""
        classes, speeds, words, pairs, by_class = (collections.defaultdict(collections.Counter)
                                                   for _ in range(5))
        for link, tags, word, pair in rows:
            road = _road(tags)
            # a disc link far below OSM's main road is not that road in 2017 (the track
            # along a motorway being built): it says nothing of the road type
            if not far_below(tags, word & 7):
                classes[road][word & 7] += 1
                if _kmh(tags) is None:
                    speeds[road + (link.direction,)][((word >> 5) & 7) + 1] += 1
            k = (word & 7,) + _kind(link, tags)[1:]
            rest = word & ~SET_BY_FIELDS
            words[k][rest] += 1
            by_class[word & 7][rest] += 1
            # a link without pair words counts as well: else the few that have them speak for
            # all (in Lithuania 25,000 new unpaved roads were marked as roads of rest areas,
            # bit 13 of word 1, and 17,000 tracks as pedestrian, bit 2 of word 0)
            pairs[k][tuple(w & 0x7FFF for w in pair) if pair else (0, 0)] += 1
        t = Templates()
        top = lambda d: {k: c.most_common(1)[0][0] for k, c in d.items()}
        t.classes, t.speeds, t.words, t.pairs, t.by_class = map(top, (classes, speeds, words, pairs, by_class))
        return t

    def routing_class(self, tags: dict) -> int:
        if (tags or {}).get("highway") in MINOR:
            return MINOR_CLASS
        return self.classes.get(_road(tags), routing_class(tags))

    def speed_category(self, link, tags: dict) -> int:
        if _kmh(tags) is not None:
            return link.speed_category
        if (tags or {}).get("highway") in MINOR:
            return MINOR_SPEED
        return self.speeds.get(_road(tags) + (link.direction,), link.speed_category)


def encode(link, tags: dict, templates: Optional[Templates] = None, lst: tuple = (), cls: Optional[int] = None) -> tuple:
    """(attribute word, pair words, list words) for a new road. ``cls``: its routing class,
    when the caller knows better than the tags (``even_classes``)."""
    k = _kind(link, tags)
    if cls is not None:
        k = (cls,) + k[1:]
    rest = 0
    if templates:
        k = (templates.routing_class(tags) if cls is None else cls,) + k[1:]
        rest = templates.words.get(k, templates.by_class.get(k[0], 0))
        speed = templates.speed_category(link, tags)
        if speed != link.speed_category:
            import copy
            link = copy.copy(link)
            link.speed_category = speed
    # bit 11 with 12 is a car park's road: on V19 none above class 5 is of this kind, and none of kind 7
    kind = 0x800 if k[0] < CLOSED_CLASS - 1 or link.ramp else 0
    word = road_kind(field_bits(link, tags, k[0]) | (rest & ~(SET_BY_FIELDS | kind)), link, tags, one_way=True)
    pair = pair_words(link, templates.pairs.get(k) if templates else None, k[0])
    if pair:
        word |= 0x40000000
    if lst:
        word |= 0x20000000
    return word, pair, tuple(lst)


def main_road_class(tags: dict) -> Optional[int]:
    """The routing class OSM's road type stands for, for the main roads (motorway to
    tertiary and their links); None for streets, service roads and tracks."""
    kind = (tags or {}).get("highway", "")
    if kind.split("_")[0] in ("motorway", "trunk", "primary", "secondary", "tertiary"):
        return ROUTING_CLASS.get(kind)
    return None


def far_below(tags: dict, cls: int) -> bool:
    """Whether a disc link of routing class ``cls`` is far below the main road OSM has
    (motorway to tertiary and their slip roads): a restricted link (class 6 or 7) where
    OSM restricts nothing, or, slip roads apart, a link two or more classes below a
    motorway, trunk or primary road. A road OSM restricts is never far below."""
    main = main_road_class(tags)
    if main is None or restricted(tags):
        return False
    if cls >= CLOSED_CLASS:
        return True
    return not str(tags.get("highway", "")).endswith("_link") and main <= 2 and cls >= main + 2


def road_numbers(tags: dict) -> tuple:
    """The road numbers of a way ("N 7;E 421" -> ("N7", "E421")); none for a ramp, whose
    class is its own."""
    tags = tags or {}
    if str(tags.get("highway", "")).endswith("_link"):
        return ()
    return tuple(p.replace(" ", "").upper() for p in (tags.get("ref") or "").split(";") if p.strip())


def even_classes(pieces: dict) -> dict:
    """The routing class of the pieces of numbered roads that have no class from the disc.

    ``pieces``: {id: (node a, node b, length, class or None, road numbers)}; the class is
    None for a piece whose class would come from a template (no disc road under it, none
    on its OSM way). Such a piece takes the class of the nearest piece of the same road
    number that has one, measured along that road (of two equally near, the more
    important class); a piece that no such piece is joined
    to takes the class most of the road's length has in the tile; a road number without
    any classed piece is left out of the result (the template stands). A piece with
    several numbers takes the most important class they give.

    Without this the class changes back and forth along a road wherever OSM has a piece
    the disc lacks (a new roundabout, a rebuilt junction, a bypass), and a level of the
    router that leaves the lower class out loses the road there."""
    import heapq
    import itertools
    by_number = collections.defaultdict(list)
    for i, (a, b, length, cls, numbers) in pieces.items():
        for r in numbers:
            by_number[r].append(i)
    found = collections.defaultdict(list)           # piece -> classes, one per road number
    for r, ids in by_number.items():
        if all(pieces[i][3] is not None for i in ids) or all(pieces[i][3] is None for i in ids):
            continue
        at = collections.defaultdict(list)
        usual = collections.Counter()
        for i in ids:
            at[pieces[i][0]].append(i)
            at[pieces[i][1]].append(i)
            if pieces[i][3] is not None:
                usual[pieces[i][3]] += pieces[i][2]
        best = {}                                   # unclassed piece -> class of the nearest classed one
        order = itertools.count()                   # equally near: the more important class
        heap = [(0.0, pieces[i][3], next(order), i) for i in ids if pieces[i][3] is not None]
        heapq.heapify(heap)
        done = set()
        while heap:
            dist, cls, _, i = heapq.heappop(heap)
            if i in done:
                continue
            done.add(i)
            if pieces[i][3] is None:
                best[i] = cls
            for n in pieces[i][:2]:
                for j in at[n]:
                    if j not in done and pieces[j][3] is None:
                        heapq.heappush(heap, (dist + pieces[j][2], cls, next(order), j))
        common = usual.most_common(1)[0][0]
        for i in ids:
            if pieces[i][3] is None:
                found[i].append(best.get(i, common))
    return {i: min(classes) for i, classes in found.items()}


BRIDGE_M = 2000.0           # the longest gap in a class network that is closed over pieces without a disc class
SHORT_GAP_M = 300.0         # ... and over any pieces (a piece that took a wrong disc road's class)
LEVELS = (0, 1, 2, 3)       # the classes whose networks the router's levels use


def connect_classes(pieces: dict, anchors=(), bridge: float = BRIDGE_M, short_gap: float = SHORT_GAP_M) -> dict:
    """Routing classes that make the network of every class one piece again.

    On the disc the links of class <= k form one connected network for every k (Luxembourg:
    1, 2, 1 and 1 pieces for k = 0..3): the router's level k uses only those links. Tiles
    from OSM break that wherever a piece gets another class than the road it belongs to:
    from its tags, where it has no disc road under it, or from a wrong disc road (a
    crossing street, a parallel service road).

    ``pieces``: {id: (node a, node b, length, class, fixed[, main])}; ``fixed``: the class
    is that of the disc road under the piece; ``main``: the class the piece's OSM tags
    give a main road (``main_road_class``), else None. ``anchors``: nodes where the
    network goes on outside (border nodes). For k = 0..3 in turn, every part of the class
    <= k network that neither holds an anchor nor is the largest

    * is joined to the rest of that network over the shortest way of lower pieces, which
      rise to k: a way of pieces that are not fixed, up to ``bridge`` long (length units),
      else any way up to ``short_gap``;
    * else sinks by one class, and is looked at again one level down: a road is as
      important as the network it joins.

    A part that does hold an anchor may be the network coming in from another tile, so it
    never sinks; it is joined to the rest only over a way up to ``short_gap`` whose pieces
    OSM itself has as main roads of at most one class below k (the same road with a piece
    of another class in it, not two roads with a side street between them).

    Returns {id: new class} for the pieces that change."""
    import heapq
    import itertools
    cls = {i: p[3] for i, p in pieces.items()}
    at = collections.defaultdict(list)
    for i, piece in pieces.items():
        at[piece[0]].append(i)
        at[piece[1]].append(i)
    anchors = set(anchors)

    def components(k):
        parent = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i, c in cls.items():
            if c <= k:
                parent[find(pieces[i][0])] = find(pieces[i][1])
        groups = collections.defaultdict(list)
        for i, c in cls.items():
            if c <= k:
                groups[find(pieces[i][0])].append(i)
        return list(groups.values())

    def loose(groups):
        """The groups that are not the network: without an anchor, and not the largest."""
        size = [sum(pieces[i][2] for i in g) for g in groups]
        keep = {n for n, g in enumerate(groups) if any(x in anchors for i in g for x in pieces[i][:2])}
        if groups:
            keep.add(max(range(len(groups)), key=lambda n: size[n]))
        return sorted((n for n in range(len(groups)) if n not in keep), key=lambda n: size[n])

    def way_out(k, g, others, limit, any_piece, main_only=False):
        """The pieces of the shortest way from group ``g`` to another part of the network."""
        own = {x for i in g for x in pieces[i][:2]}
        order = itertools.count()
        heap = [(0.0, next(order), x, None) for x in own]
        came = {}
        while heap:
            dist, _, node, by = heapq.heappop(heap)
            if node in came:
                continue
            came[node] = by
            if node in others:
                path = []
                while came[node] is not None:
                    i, node = came[node]
                    path.append(i)
                return path
            for i in at[node]:
                if cls[i] <= k or (pieces[i][4] and not any_piece):
                    continue
                if main_only and (len(pieces[i]) < 6 or pieces[i][5] is None or pieces[i][5] > k + 1):
                    continue
                nxt = pieces[i][1] if pieces[i][0] == node else pieces[i][0]
                if nxt not in came and dist + pieces[i][2] <= limit:
                    heapq.heappush(heap, (dist + pieces[i][2], next(order), nxt, (i, node)))
        return None

    for k in LEVELS:
        tried = set()
        while True:                     # close gaps, the smallest part first; then look again
            groups = components(k)
            todo = [n for n in loose(groups) if min(groups[n], key=str) not in tried]
            if not todo:
                break
            g = groups[todo[0]]
            tried.add(min(g, key=str))
            others = {x for n, h in enumerate(groups) if n != todo[0] for i in h for x in pieces[i][:2]}
            path = way_out(k, g, others, bridge, False) or way_out(k, g, others, short_gap, True)
            for i in path or ():
                cls[i] = k
        groups = components(k)
        for n in loose(groups):         # what is still apart sinks a class
            for i in groups[n]:
                cls[i] = k + 1
        tried = set()
        while True:                     # parts that go on outside: a short gap in a main road
            groups = components(k)
            size = [sum(pieces[i][2] for i in g) for g in groups]
            todo = sorted((n for n in range(len(groups)) if min(groups[n], key=str) not in tried), key=lambda n: size[n])[:-1]
            if not todo:
                break
            g = groups[todo[0]]
            tried.add(min(g, key=str))
            others = {x for n, h in enumerate(groups) if n != todo[0] for i in h for x in pieces[i][:2]}
            for i in way_out(k, g, others, short_gap, True, True) or ():
                cls[i] = k
    return {i: c for i, c in cls.items() if c != pieces[i][3]}


RISE_SHARE = 0.5            # a part of a class network may raise a way to the rest up to this share of its own length
RISE_FLOOR_M = 300.0        # ... or this much, whichever is more
RISE_MOST_M = 40000.0       # ... and never more than this
SINK_SHARE = 0.1            # a part that cannot be joined sinks when it is at most this share of the core's length
RISE_OWN = 0.05             # what a metre costs on a road that is of the level's class by OSM's type
RISE_ROUNDS = 400


class _Reached:
    """What ``connect_directed``'s ``reach`` gives, over the arrays of the compiled one:
    as the cost of a node (``get``; infinity where no way is) or as the link and the node
    it was reached from (``in``, ``[]``)."""
    __slots__ = ("cost", "piece", "node")

    def __init__(self, cost, piece, node):
        self.cost, self.piece, self.node = cost, piece, node

    def get(self, x, default):
        return self.cost[x]

    def __contains__(self, x):
        return self.piece[x] >= 0

    def __getitem__(self, x):
        return self.piece[x], self.node[x]


def connect_directed(pieces: dict, anchors=(), levels=LEVELS, report: Optional[dict] = None, share: float = RISE_SHARE,
                     floor: float = RISE_FLOOR_M, most: float = RISE_MOST_M, sink_share: float = SINK_SHARE,
                     own: float = RISE_OWN, compiled: Optional[bool] = None) -> dict:
    """Routing classes that make the network of every class one piece **in the direction
    of travel**: from any link of class <= k every other is reached over links of class
    <= k, one-ways respected.

    The disc has this (Czechia's class-0 links of level 1: one strongly connected piece),
    and the router's level k drives only those links: a motorway whose slip roads have a
    lower class cannot be entered or left at level 0 although ``connect_classes`` finds
    its network in one piece (docs/LONG-ROUTES.md, the Brno route of ``czechia-osm`` v6).
    Meant for all the tiles of a build together, their nodes joined at the border pairs.

    ``pieces``: {id: (node a, node b, length, class, travel, main)}; ``travel``: 0 both
    ways, 1 a -> b, -1 b -> a, 2 closed; ``main``: the class OSM's tags give a main road
    (``main_road_class``), else None. ``anchors``: nodes where the network goes on
    outside, {node: outside place} (or just the nodes, each with a place of its own). The
    anchors of one place lead to and from it: the two carriageways of a motorway at a
    border crossing turn into each other abroad. Two places are not joined: a road that
    can only be left through one crossing and re-entered through another is not driven
    (the D3 on the first build with this rule; on a disc of one region the other side is
    not there at all).

    For k = 0..3 in turn: the core is the largest strongly connected part of the class
    <= k links. A link outside it is stranded. Each part of stranded links (joined to each
    other, not through the core) looks for the cheapest way from the core to one of its
    links and back, over pieces of lower classes, which rise to k; length counts
    ``own`` times for a road that is of class k or better by OSM's type (a motorway at
    k = 0: it belongs to that network, and a stretch of it with a lower class is a gap
    in it, however short the part beyond), once for a main road one class below k, twice
    for other main roads, four times for the rest. The way may cost up to ``share`` of
    the part's own length (at least ``floor``, at most ``most``). That repeats until
    nothing more is joined. A part
    still stranded then sinks by one class and is looked at again one level down (a road
    is as important as the network it joins), unless it leads outside or is longer than
    ``sink_share`` of the core (a core that small is not the network).

    Returns {id: new class} for the pieces that change; ``report`` gets per level the
    pieces raised and sunk and the stranded parts left (``left``: (length, a piece's id,
    leads outside) each).

    The three passes over the whole network (``core_of``, ``reach``, ``stranded_parts``)
    run in the compiled library when it has them (``native.class_network``,
    ``class_network.c``), with the same result link for link; ``compiled`` False keeps
    them in Python (the reference; tests), True demands the library."""
    import heapq
    index = {}                                      # node or outside place -> number
    anchors = anchors if isinstance(anchors, dict) else {x: x for x in anchors}
    ids = list(pieces)
    ends, length, cls, main = [], [], [], []
    for i in ids:
        p = pieces[i]
        ends.append(tuple(index.setdefault(("outside", anchors[x]) if x in anchors else ("node", x), len(index))
                          for x in p[:2]))
        length.append(float(p[2]))
        cls.append(p[3])
        main.append(p[5] if len(p) > 5 else None)
    n = len(index)
    outside = {x for key, x in index.items() if key[0] == "outside"}
    fwd, bwd = [[] for _ in range(n)], [[] for _ in range(n)]     # node -> [(next node, piece)] with / against travel
    for p, i in enumerate(ids):
        travel, (a, b) = pieces[i][4], ends[p]
        if travel in (0, 1):
            fwd[a].append((b, p))
            bwd[b].append((a, p))
        if travel in (0, -1):
            fwd[b].append((a, p))
            bwd[a].append((b, p))
    drivable = [pieces[i][4] != 2 for i in ids]

    def core_of(k) -> tuple:
        """(the nodes of the largest strongly connected part of the class <= k links, its length)."""
        number, low, comp = [0] * n, [0] * n, [-1] * n
        on, stack, count, parts = [False] * n, [], 0, 0
        for root in range(n):
            if number[root] or not any(cls[p] <= k for _, p in fwd[root]):
                continue
            count += 1
            number[root] = low[root] = count
            stack.append(root)
            on[root] = True
            work = [(root, 0)]
            while work:
                u, j = work[-1]
                adj, deeper = fwd[u], False
                while j < len(adj):
                    v, p = adj[j]
                    j += 1
                    if cls[p] > k:
                        continue
                    if not number[v]:
                        work[-1] = (u, j)
                        count += 1
                        number[v] = low[v] = count
                        stack.append(v)
                        on[v] = True
                        work.append((v, 0))
                        deeper = True
                        break
                    if on[v] and number[v] < low[u]:
                        low[u] = number[v]
                if deeper:
                    continue
                work.pop()
                if work and low[u] < low[work[-1][0]]:
                    low[work[-1][0]] = low[u]
                if low[u] == number[u]:
                    while True:
                        x = stack.pop()
                        on[x] = False
                        comp[x] = parts
                        if x == u:
                            break
                    parts += 1
        size, first = collections.Counter(), {}
        for p in range(len(ids)):
            if cls[p] <= k and drivable[p]:
                a, b = ends[p]
                if comp[a] == comp[b] and comp[a] >= 0:
                    size[comp[a]] += length[p]
                    first.setdefault(comp[a], p)
        if size:
            best = max(size, key=lambda c: (size[c], -first[c]))
            return {x for x in range(n) if comp[x] == best}, size[best]
        # one-way chains only: an end of the level's longest link
        level = [p for p in range(len(ids)) if cls[p] <= k and drivable[p]]
        return ({ends[max(level, key=lambda p: (length[p], -p))][0]} if level else set()), 0.0

    def weight(p: int, k: int) -> float:
        m = main[p]
        return 4 if m is None else own if m <= k else 1 if m == k + 1 else 2

    def reach(core: set, k: int, adj: list) -> tuple:
        """(cost, came) from the core over ``adj``: class <= k pieces are free."""
        cost, came = {x: 0.0 for x in core}, {}
        heap = [(0.0, x) for x in sorted(core)]
        done = set()
        while heap:
            d, u = heapq.heappop(heap)
            if u in done:
                continue
            done.add(u)
            for v, p in adj[u]:
                if v in done:
                    continue
                nd = d + (0.0 if cls[p] <= k else length[p] * weight(p, k))
                if nd <= most and nd < cost.get(v, float("inf")):
                    cost[v] = nd
                    came[v] = (p, u)
                    heapq.heappush(heap, (nd, v))
        return cost, came

    def stranded_parts(core: set, k: int) -> list:
        """The stranded links of level k in parts: joined at nodes outside the core."""
        parent, at = {}, {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for p in range(len(ids)):
            if cls[p] <= k and drivable[p] and not (ends[p][0] in core and ends[p][1] in core):
                find(p)
                for x in ends[p]:
                    if x not in core:
                        parent[find(p)] = find(at.setdefault(x, p))
        groups = collections.defaultdict(list)
        for p in parent:
            groups[find(p)].append(p)
        return [sorted(g) for g in sorted(groups.values(), key=min)]

    from . import native
    from .core import demand
    passes = None if compiled is False or not ids or not n else native.class_network()
    demand(compiled is not True or passes is not None, "The compiled passes of the class networks are not there")
    if passes is not None and all(isinstance(c, int) and 0 <= c < 256 for c in cls) \
            and all(m is None or (isinstance(m, int) and 0 <= m < 127) for m in main):
        import array
        import ctypes
        demand(array.array("i").itemsize == 4, "Arrays of 32-bit numbers expected")
        cls = bytearray(cls)                        # the passes read the classes as they change

        def given(kind, values, ctype):
            a = array.array(kind, values) if kind else values
            return a, (ctype * len(a)).from_buffer(a)

        def rows(adj):                              # each node's links in a row, in their order
            start, to, piece = array.array("i", [0]), array.array("i"), array.array("i")
            for row in adj:
                for v, p in row:
                    to.append(v)
                    piece.append(p)
                start.append(len(to))
            if not to:                              # no link can be driven: room for a pointer
                to.append(0)
                piece.append(0)
            return [given(None, a, ctypes.c_int32) for a in (start, to, piece)]
        held = {id(fwd): rows(fwd), id(bwd): rows(bwd)}
        c_cls = given(None, cls, ctypes.c_uint8)
        c_a, c_b = (given("i", [e[i] for e in ends], ctypes.c_int32) for i in (0, 1))
        c_length = given("d", length, ctypes.c_double)
        c_main = given("b", [-1 if m is None else m for m in main], ctypes.c_int8)
        c_drivable = given(None, bytearray(drivable), ctypes.c_uint8)
        c_piece, c_part = (given("i", bytes(4 * len(ids)), ctypes.c_int32) for _ in (0, 1))
        lib_core, lib_reach, lib_stranded = passes

        def core_of(k) -> tuple:                    # noqa: F811  (the nodes as a byte each)
            core, size = bytearray(n), ctypes.c_double()
            demand(lib_core(n, len(ids), *(c for _, c in held[id(fwd)]), c_a[1], c_b[1], c_length[1], c_cls[1],
                            c_drivable[1], k, (ctypes.c_uint8 * n).from_buffer(core), ctypes.byref(size)) == 0,
                   "No memory for the class networks")
            return core, size.value

        def reach(core, k: int, adj: list) -> tuple:        # noqa: F811
            cost = given("d", bytes(8 * n), ctypes.c_double)
            came = [given("i", bytes(4 * n), ctypes.c_int32) for _ in (0, 1)]
            demand(lib_reach(n, *(c for _, c in held[id(adj)]), c_length[1], c_cls[1], c_main[1], k, own, most,
                             (ctypes.c_uint8 * n).from_buffer(core), cost[1], came[0][1], came[1][1]) == 0,
                   "No memory for the class networks")
            found = _Reached(cost[0], came[0][0], came[1][0])
            return found, found

        def stranded_parts(core, k: int) -> list:           # noqa: F811
            count = lib_stranded(n, len(ids), c_a[1], c_b[1], c_cls[1], c_drivable[1], k,
                                 (ctypes.c_uint8 * n).from_buffer(core), c_piece[1], c_part[1])
            demand(count >= 0, "No memory for the class networks")
            groups = {}
            for p, part in zip(c_piece[0][:count], c_part[0][:count]):
                groups.setdefault(part, []).append(p)
            return [groups[part] for part in sorted(groups)]
    else:
        demand(compiled is not True, "The compiled passes of the class networks cannot take these classes")

    inf = float("inf")
    for k in levels:
        raised, hopeless = 0, set()
        for _ in range(RISE_ROUNDS):
            core = core_of(k)[0]
            parts = [g for g in stranded_parts(core, k) if g[0] not in hopeless]
            if not parts:
                break
            (to, came_to), (back, came_back) = reach(core, k, fwd), reach(core, k, bwd)
            changed = False
            for g in parts:
                best, where = inf, None
                for p in g:
                    a, b = ends[p]
                    travel = pieces[ids[p]][4]
                    if travel == 0:
                        tails, heads = (a, b), (a, b)
                    else:
                        tails, heads = ((a,), (b,)) if travel == 1 else ((b,), (a,))
                    t = min(tails, key=lambda x: to.get(x, inf))
                    h = min(heads, key=lambda x: back.get(x, inf))
                    c = to.get(t, inf) + back.get(h, inf)
                    if c < best:
                        best, where = c, (t, h)
                way = set()                         # a piece driven there and back counts once
                if where is not None and best < inf:
                    for x, came in ((where[0], came_to), (where[1], came_back)):
                        while x in came:
                            p, x = came[x]
                            if cls[p] > k:
                                way.add(p)
                    best = sum(length[p] * weight(p, k) for p in way)
                if best > min(most, max(floor, share * sum(length[p] for p in g))):
                    hopeless.add(g[0])
                    continue
                for p in way:
                    cls[p] = k
                raised += len(way)
                changed = changed or bool(way)
            if not changed:
                break
            hopeless.clear()                        # the core has grown: a way may be shorter now
        core, core_length = core_of(k)
        sunk, left = 0, []
        for g in stranded_parts(core, k):
            size = sum(length[p] for p in g)
            out = any(x in outside for p in g for x in ends[p])
            if out or size > sink_share * core_length:
                left.append((size, ids[g[0]], out))
                continue
            for p in g:
                cls[p] = k + 1
            sunk += len(g)
        if report is not None:
            report[k] = {"raised": raised, "sunk": sunk, "parts_left": len(left), "left": sorted(left, key=repr, reverse=True)}
    return {i: c for p, (i, c) in enumerate(zip(ids, cls)) if c != pieces[i][3]}


ROUNDABOUT_TAGS = ("roundabout", "circular")
PAIR_ROUNDABOUT = 0x100                 # pair word 0 bit 8


def is_roundabout(tags: dict) -> bool:
    return (tags or {}).get("junction") in ROUNDABOUT_TAGS


MINOR_HIGHWAYS = ("service", "track")    # osm_tile.minor_roads: below the street network
THROUGH_CLASS = 3                       # routing classes 0-3 (functional classes 1-4): the through roads


def may_inherit(tags: dict, pair: tuple, word: Optional[int] = None) -> bool:
    """Whether an OSM piece lying on a disc link (``match_segments``) may take that link's
    word and pair words (``inherit``).

    Not when one of them is a roundabout and the other is not. A new roundabout over a
    plain 2017 junction lies partly on the old road, and its pieces there would lose the
    roundabout flag (and take the old road's road-number list); a roundabout rebuilt as
    a plain junction would keep it (docs/ROUNDABOUTS.md).

    Not when OSM has a main road (motorway to tertiary, slip roads apart) and the disc
    link (``word``) is far below it: a restricted link (class 6 or 7) under a road OSM
    does not restrict, or a link two or more classes below a motorway, trunk or primary
    road. Those are 2017's roads under construction, closed carriageways and side roads
    that today's road lies on (Czechia: 667 pieces, 93 km, most of them motorway pieces
    of class 6), and one such piece cuts the road out of its class network
    (docs/LONG-ROUTES.md).

    Nor does any road that OSM does not restrict take the word of a link closed to cars:
    streets that were not built or were footpaths in 2017 stayed closed (Lithuania: 480
    pieces of residential streets, 31 km, and three slip roads).

    Nor does a service road or a track take the word of a through road (routing class
    0-3): the stub that is left of a road moved to a new junction, or a parking lane
    beside a main road, would get the main road's class, road numbers and street name,
    and the map would draw it as the main road.

    Such a piece is a new road and is encoded from the templates."""
    disc = bool(pair and pair[0] & PAIR_ROUNDABOUT)
    if is_roundabout(tags) != disc:
        return False
    if word is None:
        return True
    if tags and word & 0x18 == 0x18 and not restricted(tags):
        return False
    if (tags or {}).get("highway") in MINOR_HIGHWAYS and word & 7 <= THROUGH_CLASS:
        return False
    if str((tags or {}).get("highway", "")).endswith("_link"):
        return True                     # slip roads: as the disc has them
    return not far_below(tags, word & 7)


def ramp_classes(pieces: dict) -> dict:
    """The routing class of slip roads that are less important than both roads they join.

    ``pieces``: {id: (node a, node b, class, slip road)}. On the disc a slip road between
    two roads of class k has class k, and between roads of two classes it is never below
    the less important one (Czechia: 300 of 304 chains between equal ends; of the
    templates' slip roads on ``czechia-osm`` v6 only 36 % kept that). A slip road below
    both its roads cannot be driven at the level those roads meet at: the junction is
    there, and the router's level does not see it.

    A chain of slip roads runs from road to road (nodes with other links); each of its
    links takes the less important of the best road class at either side, when that is
    more important than its own. Returns {id: new class}."""
    at = collections.defaultdict(list)
    for i, (a, b, cls, ramp) in pieces.items():
        at[a].append(i)
        at[b].append(i)
    road = {}                                       # node -> the most important road class at it
    for n, ids in at.items():
        classes = [pieces[i][2] for i in ids if not pieces[i][3]]
        if classes:
            road[n] = min(classes)

    def best(start, without):
        """The most important road reached from ``start`` over slip roads, not ``without``."""
        found, seen, stack = None, {start}, [start]
        while stack:
            n = stack.pop()
            if n in road:                           # the chain ends at a road
                found = road[n] if found is None else min(found, road[n])
                continue
            for j in at[n]:
                if j != without and pieces[j][3]:
                    for m in pieces[j][:2]:
                        if m not in seen:
                            seen.add(m)
                            stack.append(m)
        return found
    out = {}
    for i, (a, b, cls, ramp) in pieces.items():
        if not ramp:
            continue
        sides = (best(a, i), best(b, i))
        if None not in sides and max(sides) < cls:
            out[i] = max(sides)
    return out


def road_kind(word: int, link, tags: dict, one_way: bool = False) -> int:
    """``word`` with the kind of road OSM states (bits 12-10, with 13, 16 and 17:
    docs/ATTRIBUTES.md). A motorway is one (bits 12-10 are 0, what the unit's route option
    tests), and what is no motorway any more is another road with separate carriageways, or
    any other road; a new slip road of a motorway is a slip road (the disc has no 1 without
    bit 13). With ``one_way`` (a new road, or one that was two-way on the disc) a one-way
    trunk or primary road is a carriageway of such a road: on V19 (Lithuania) four of five are."""
    highway, kind = (tags or {}).get("highway", ""), word >> 10 & 7
    if highway == "motorway":
        return word & ~0x21C00 | 0x12000
    if highway.endswith("_link"):
        return word | 0x1000 if kind == 1 and not word & 0x2000 else word
    if kind == 0:
        if word & 0x2000:
            return word & ~0x10000 | 0x20400
        word |= 0x1000
    if one_way and kind in (0, 4) and highway in ("trunk", "primary") and link.direction in ("forward", "backward") \
            and not link.roundabout:
        return word & ~0x11C00 | 0x2000 | (0xC00 if _lanes(tags) == 1 else 0x20400)
    return word


def inherit(word: int, pair: tuple, link, tags: dict) -> int:
    """A disc word with what OSM states explicitly: direction when ``oneway`` (or a
    roundabout / motorway) is tagged, speed when ``maxspeed`` is tagged, motorway or not
    (``road_kind``)."""
    tags, two_way = tags or {}, not word & 0x18
    explicit_dir = "oneway" in tags or tags.get("junction") in ("roundabout", "circular") or \
        tags.get("highway") in ("motorway", "motorway_link")
    if explicit_dir and link.direction != "closed" and word & 0x18 != 0x18:
        word = (word & ~0x18) | DIRECTION_BITS[link.direction]
        # bit 16 stays on motorways and on roads with several lanes and no divider (kinds 0 and 2)
        both = link.direction == "both" or link.dual_carriageway or word >> 10 & 7 in (0, 2)
        word = (word & ~0x10000) | (0x10000 if both else 0)
        if link.direction == "both" and word & 0x2000 and tags.get("highway") != "motorway":
            word = word & ~0x3C00 | (0x800 if word & 0x20000 else 0x1000)       # one road again, without a divider
        elif link.direction != "both" and word >> 10 & 7 == 2:
            word &= ~0x20000
    if _kmh(tags) is not None:
        word = (word & ~0xE0) | ((max(1, min(8, link.speed_category)) - 1) << 5)
    return road_kind(word, link, tags, two_way and bool(word & 0x18)) if "highway" in tags else word


# -- matching new road pieces to disc links (for ``inherit``) ---------------------------

def _cells_of(a: tuple, b: tuple, size: int) -> set:
    """The cells of a ``size`` grid that the segment a-b passes through, with the cells
    around them (a margin of one cell, so rounding never drops one)."""
    (ax, ay), (bx, by) = a, b
    if ax > bx:
        (ax, ay), (bx, by) = (bx, by), (ax, ay)
    out = set()
    for cx in range(ax // size, bx // size + 1):
        if ax == bx:
            ylo, yhi = min(ay, by), max(ay, by)
        else:
            x0, x1 = max(ax, cx * size), min(bx, (cx + 1) * size)
            y0, y1 = ay + (by - ay) * (x0 - ax) / (bx - ax), ay + (by - ay) * (x1 - ax) / (bx - ax)
            ylo, yhi = min(y0, y1), max(y0, y1)
        for cy in range(int(ylo // size) - 1, int(yhi // size) + 2):
            for dx in (-1, 0, 1):
                out.add((cx + dx, cy))
    return out


def match_segments(segments: list, decoded, max_m: float = 10.0) -> dict:
    """``segments``: (id, (x1, y1), (x2, y2)) in native units. Returns id -> (disc edge,
    same direction) for pieces that lie on a disc link: at least two of three points along
    the piece within ``max_m`` of the same link, parallel to it (|cos| >= 0.85).

    Of two links equally near a point (at a shared end, say) the one first in the order
    of a grid of 600-unit cells (about 600 m) is taken, the order of the first version of
    this search; the links near a point are found with a grid of small cells, each link
    filed under the cells it passes through (a large cell held hundreds of links)."""
    import math
    cell, fine = 600, 32                        # native units (about 1 m at 50° N)
    edges = decoded.edges
    pts = [(p.x, p.y) for p in decoded.points]
    lat = (sum(p[1] for p in pts) / max(1, len(pts))) * 0.000009
    kx, ky = 111320 / 72000 * math.cos(math.radians(lat)), 111320 * 0.000009
    starts, vectors, boxes = [], [], []
    grid = collections.defaultdict(list)
    for k, e in enumerate(edges):
        a, b = pts[e.from_], pts[e.to]
        dx, dy = (b[0] - a[0]) * kx, (b[1] - a[1]) * ky
        starts.append(a)
        vectors.append((dx, dy, dx * dx + dy * dy))
        boxes.append((min(a[0], b[0]) // cell - 1, max(a[0], b[0]) // cell + 1,
                      min(a[1], b[1]) // cell - 1, max(a[1], b[1]) // cell + 1))
        for c in _cells_of(a, b, fine):
            grid[c].append(k)
    r_old = int(max_m / min(kx, ky) / cell) + 1
    r = int(max_m / min(kx, ky) / fine) + 1
    hypot = math.hypot
    out = {}
    for sid, a, b in segments:
        sx, sy = (b[0] - a[0]) * kx, (b[1] - a[1]) * ky
        slen = hypot(sx, sy)
        if slen < 1:
            continue
        votes = collections.Counter()
        cosines = collections.defaultdict(list)
        for f in (0.2, 0.5, 0.8):
            p = (a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]))
            wx, wy = int(p[0] // cell), int(p[1] // cell)
            gx, gy = int(p[0] // fine), int(p[1] // fine)
            best = None
            seen = set()
            for cx in range(gx - r, gx + r + 1):
                for cy in range(gy - r, gy + r + 1):
                    for k in grid.get((cx, cy), ()):
                        if k in seen:
                            continue
                        seen.add(k)
                        ea = starts[k]
                        dx, dy, L = vectors[k]
                        ax, ay = (ea[0] - p[0]) * kx, (ea[1] - p[1]) * ky
                        t = 0 if L == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L))
                        d = hypot(ax + t * dx, ay + t * dy)
                        if d > max_m or (best is not None and d > best[0]):
                            continue
                        x0, x1, y0, y1 = boxes[k]
                        if x0 > wx + r_old or x1 < wx - r_old or y0 > wy + r_old or y1 < wy - r_old:
                            continue            # outside the large cells around the point
                        rank = (max(wx - r_old, x0), max(wy - r_old, y0), k)
                        if best is None or (d, rank) < (best[0], best[1]):
                            best = (d, rank, k)
            if best:
                e = edges[best[2]]
                votes[e.recordOffset] += 1
                dx, dy, _ = vectors[best[2]]
                cosines[e.recordOffset].append((sx * dx + sy * dy) / (slen * hypot(dx, dy) + 1e-9))
                cosines.setdefault("edge:%d" % e.recordOffset, e)
        if not votes:
            continue
        ro, n = votes.most_common(1)[0]
        c = sum(cosines[ro]) / len(cosines[ro])
        if n >= 2 and abs(c) >= 0.85:
            out[sid] = (cosines["edge:%d" % ro], c > 0)
    return out
