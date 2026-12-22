"""Replace a detailed XAC tile's roads with OpenStreetMap (ROADMAP M5, test disc
``monaco-osm-routing``).

``build(disc, tile, osm, sides)`` returns new member bytes for the tile and for every
member that refers to it. What each part does:

* roads: ``osm_tile.tile_graph_from_osm`` (clipped to the old tile area, border nodes
  kept where the neighbours expect them);
* attributes: the disc link under an OSM piece is inherited (``attribute_encode.inherit``,
  including its pair and road-number list words), other pieces get template words learned
  from the tile's own disc links matched to OSM;
* vector blocks: ``xac_tile.build_blocks`` with the routing records; links of the level-2
  network go into the first block band;
* street names: inherited from the disc link, else the disc name with the same text, else
  a new name appended to the tile's name table (``street_names``);
* house numbers and POIs: moved to the new link that covers the old one, or the nearest;
* level 2: rebuilt from the new roads (``higher_levels``);
* neighbours' border tails, global POIs, ``ED722.xah`` rows: moved like a relayout.
"""
from __future__ import annotations

import collections
import math
import os
from array import array
from dataclasses import dataclass, field
from struct import pack, pack_into, unpack_from
from typing import Optional

from .core import InvalidError, demand
from .osm_tile import BORDER_SNAP_M as BORDER_SNAP
from . import attribute_encode as ae
from . import progress as P
from .ferries import OLD_FERRY
from .local_records import PAIR_FERRY
from .model import distance_m
from . import xac_tile, xac_vector as xv


@dataclass
class NewTile:
    tile: object                        # xac_tile.TileInput
    link_info: dict                     # link id -> dict(tags, old (old edge record offset, same dir), names)
    old_of_border: dict                 # node id -> old border node record offset
    new_border: dict = field(default_factory=dict)      # node id -> key of a new border node
    border_joined: dict = field(default_factory=dict)   # how the old border nodes are attached
    payloads: list = field(default_factory=list)
    addresses: dict = field(default_factory=dict)
    templates: Optional[ae.Templates] = None            # for a class changed later (apply_classes)


def _old_tail(record) -> list:
    from .geometry import GeometryDecoder
    return list(GeometryDecoder.node_layout(record).tail)


def learn_templates(disc, member_name: str, osm) -> ae.Templates:
    """Templates from the tile's own links matched to OSM."""
    from .model_osm import FUNCTIONAL_CLASS, link_from_tags
    from .osm_match import build_index, match_tile
    idx, cell = build_index(osm)
    rows = []
    for m in match_tile(disc, member_name, osm, idx, cell)[0]:
        t = m["tags"]
        if t.get("highway") not in FUNCTIONAL_CLASS:
            continue
        link = link_from_tags(0, 0, 1, [], t, 0)
        if link.direction in ("forward", "backward") and not m["same_dir"]:
            link.direction = {"forward": "backward", "backward": "forward"}[link.direction]
        ad = m["edge"].attributeDecoding
        rows.append((link, t, ad["expandedDictionaryWord"], tuple(ad["pairWords"] or ())))
    return ae.Templates.learn(rows)


def _flip(word: int) -> int:
    """The same attribute for the opposite storage direction."""
    d = word & 0x18
    return (word & ~0x18) | {0: 0, 0x08: 0x10, 0x10: 0x08, 0x18: 0x18}[d]


NEW_BORDER_TAIL = [0, 0, 0x8000, 0, 0x8000, 0, 0x8000, 0, 0]     # a border node's tail, no slot filled


INWARD_M = 30.0                         # how far along the old road its direction is read


def old_border_nodes(disc, member_name: str, old=None) -> tuple:
    """({record offset: (x, y)} of a detailed tile's border nodes, {record offset: a point
    of the old road inside the tile, about ``INWARD_M`` from the border node}).

    Only the border nodes that have a partner: a node whose tail names no node at any
    level (451 of the 7,850 in Czechia's tiles, none in Luxembourg's) is the end of an
    old road at a place where the disc has nothing beyond it, an unfinished motorway for
    one. No tile points at it, and today's road does not end there: taken as a crossing,
    it would cut that road, also in the middle of the tile."""
    from .geometry import GeometryDecoder
    if old is None:
        old = GeometryDecoder.decode(disc, next(m for m in disc.members if m.name == member_name), plain=True)
    index = {p.recordOffset: i for i, p in enumerate(old.points)}
    at = collections.defaultdict(list)
    for e in old.edges:
        at[e.from_].append(e.to)
        at[e.to].append(e.from_)
    border, inward = {}, {}
    for b in old.boundaryNodes:
        if all(s.is_empty for s in b.slots):
            continue
        i = index[b.recordOffset]
        x, y = old.points[i].x, old.points[i].y
        border[b.recordOffset] = (x, y)
        prev, cur, far = None, i, 0.0
        while at[cur] and far < INWARD_M:
            nxt = [n for n in at[cur] if n != prev]
            if prev is not None and len(at[cur]) != 2 or not nxt:
                break                   # a junction or the road's end
            prev, cur = cur, nxt[0]
            far = math.hypot((old.points[cur].x - x) * 0.9, (old.points[cur].y - y) * 1.0)
        if cur != i:
            inward[b.recordOffset] = (old.points[cur].x, old.points[cur].y)
    return border, inward


def new_tile_input(disc, member_name: str, osm, sides, templates: Optional[ae.Templates] = None,
                   include=None, simplify_m: Optional[float] = None, graph=None, region=None) -> NewTile:
    """``graph``: the tile's ``osm_tile.tile_graph_from_osm`` when the caller has it
    already (``build_group`` marks new border nodes in it). ``region``: for a half of a
    split tile, the test for its side of the line: only the old border nodes there are
    its own."""
    from .geometry import GeometryDecoder
    from .model_osm import link_from_tags
    from . import osm_tile
    member = next(m for m in disc.members if m.name == member_name)
    old = GeometryDecoder.decode(disc, member)
    position = {p.recordOffset: i for i, p in enumerate(old.points)}
    records = {r.recordOffset: r for r in old.records}
    old_border, inward = old_border_nodes(disc, member_name, old)
    if region is not None:
        old_border = {key: xy for key, xy in old_border.items() if region(xy)}
    options = {"include": include} if include else {}
    if simplify_m is not None:
        options["simplify_m"] = simplify_m
    if graph is None:
        graph = osm_tile.tile_graph_from_osm(osm, sides, old_border, inward=inward, **options)
    templates = templates or learn_templates(disc, member_name, osm)
    segs = [(lid, graph.nodes[a], graph.nodes[b]) for lid, a, b, tags, wid in graph.links
            if wid is not None and tags["highway"] != OLD_FERRY]
    matched = ae.match_segments(segs, old)
    # a piece of a new roundabout on a plain old road (or the reverse) is not that road
    tags_of = {lid: tags for lid, a, b, tags, wid in graph.links}
    matched = {lid: m for lid, m in matched.items()
               if ae.may_inherit(tags_of[lid], tuple(m[0].attributeDecoding["pairWords"] or ()),
                                 m[0].attributeDecoding["expandedDictionaryWord"])}
    old_edges = {e.recordOffset: e for e in old.edges}
    edges_at = collections.defaultdict(list)
    for e in old.edges:
        edges_at[e.from_].append((e, 0))
        edges_at[e.to].append((e, 1))

    links, info = {}, {}
    for lid, a, b, tags, wid in graph.links:
        if wid is None:                 # connector to an unreached border node
            key = graph.border[a]
            e, end = edges_at[position[key]][0]
            ad = e.attributeDecoding
            word = ad["expandedDictionaryWord"] if end == 0 else _flip(ad["expandedDictionaryWord"])
            links[lid] = xac_tile.TileLink(lid, a, b, word, tuple(ad["pairWords"] or ()),
                                           tuple(ad["listWords"] or ()))
            info[lid] = dict(tags=None, old=(e.recordOffset, end == 0), names=list(e.nameIDs))
            continue
        if tags["highway"] == OLD_FERRY:            # a ferry line kept from the disc, as its link there
            e = old_edges[tags["old"]]
            ad = e.attributeDecoding
            links[lid] = xac_tile.TileLink(lid, a, b, ad["expandedDictionaryWord"], tuple(ad["pairWords"] or ()),
                                           tuple(ad["listWords"] or ()))
            info[lid] = dict(tags=tags, old=(e.recordOffset, True), names=list(e.nameIDs))
            continue
        link = link_from_tags(lid, a, b, [], tags, wid)
        if lid in matched:
            e, same = matched[lid]
            ad = e.attributeDecoding
            word = ad["expandedDictionaryWord"] if same else _flip(ad["expandedDictionaryWord"])
            word = ae.inherit(word, (), link, tags)
            pair, lst = tuple(ad["pairWords"] or ()), tuple(ad["listWords"] or ())
            info[lid] = dict(tags=tags, old=(e.recordOffset, same), names=list(e.nameIDs))
        else:
            word, pair, lst = ae.encode(link, tags, templates)
            info[lid] = dict(tags=tags, old=None, names=[])
        links[lid] = xac_tile.TileLink(lid, a, b, word, pair, lst)
    # A piece without a disc link under it, on a way that has one elsewhere: the attributes
    # of the nearest matched piece along the way (same OSM way, same tags), not the
    # template's. Otherwise the road class changes back and forth along one road, which
    # cuts the long-distance links there and sends the class-limited searches elsewhere.
    by_way = collections.defaultdict(list)
    for lid, a, b, tags, wid in graph.links:
        if wid is not None:
            by_way[wid].append(lid)
    for lids in by_way.values():
        have = [k for k, lid in enumerate(lids) if info[lid]["old"]]
        if not have or len(have) == len(lids):
            continue
        for k, lid in enumerate(lids):
            if not info[lid]["old"]:
                like = links[lids[min(have, key=lambda h: abs(h - k))]]
                links[lid] = xac_tile.TileLink(lid, links[lid].a, links[lid].b, like.word, like.pair, like.lst)
                info[lid]["like"] = like.id
    # A piece of a numbered road whose class would still come from a template: the class
    # of the nearest piece of that road that has the disc's (attribute_encode.even_classes)
    import math
    # a road OSM closes or restricts, of class 6 or 7 (a motorway section not yet opened):
    # no class network counts it, and none of the rules below raises it
    shut = {lid for lid, l in links.items() if l.word & 7 >= ae.CLOSED_CLASS and ae.restricted(info[lid]["tags"])}
    pieces = {}
    for lid, a, b, tags, wid in graph.links:
        if wid is not None and lid not in shut:
            (ax, ay), (bx, by) = graph.nodes[a], graph.nodes[b]
            known = info[lid]["old"] or "like" in info[lid]
            pieces[lid] = (a, b, math.hypot(bx - ax, by - ay), links[lid].word & 7 if known else None, ae.road_numbers(tags))
    def with_class(lid, cls, why):
        _with_class(links, info, templates, lid, cls, why)
    for lid, cls in ae.even_classes(pieces).items():
        with_class(lid, cls, "evened")
    # a slip road is not less important than both roads it joins (attribute_encode.ramp_classes)
    slip = lambda lid: bool(links[lid].word & 0x400) or str((info[lid]["tags"] or {}).get("highway", "")).endswith("_link")
    for lid, cls in ae.ramp_classes({lid: (l.a, l.b, l.word & 7, slip(lid)) for lid, l in links.items()
                                     if lid not in shut}).items():
        with_class(lid, cls, "ramp")
    # ... and the network of every class in one piece, as on the disc (attribute_encode.connect_classes)
    joined = ae.connect_classes({lid: (l.a, l.b, _road_length(l, graph.nodes), l.word & 7, bool(info[lid]["old"]) or info[lid]["tags"] is None,
                                       ae.main_road_class(info[lid]["tags"]))
                                 for lid, l in links.items() if lid not in shut},
                                set(graph.border) | set(graph.free_cuts))
    for lid, cls in joined.items():
        with_class(lid, cls, "joined")
    border = {n: _old_tail(records[key]) for n, key in graph.border.items()}
    new_border = sorted(graph.new_border)   # a set of ("cut", n): in another order each run
    for n in new_border:                # the slots are filled when both tiles are laid out
        border[n] = list(NEW_BORDER_TAIL)
    from .turn_restrictions import from_osm
    forbidden, _ = from_osm(osm, {lid: (a, b, wid, links[lid].word) for lid, a, b, tags, wid in graph.links})
    tile = xac_tile.TileInput(dict(graph.nodes), links, border, forbidden=forbidden)
    # how the old border nodes are attached: on a road of the new graph, by a connector
    # link, or not at all; "higher": the latter two among the nodes of levels 2-4, where
    # long-distance routes enter and leave the tile
    loose = {graph.border[a] for _, a, _, _, wid in graph.links if wid is None} | set(graph.unmatched_border)
    joined = {"road": len(old_border) - len(loose),
              "connector": len(loose) - len(graph.unmatched_border), "alone": len(graph.unmatched_border),
              "higher": sum(1 for n, key in graph.border.items() if key in loose and (border[n][3] or border[n][4] & 0x7FFF)),
              "ends_at_edge": len(graph.free_cuts) - len(graph.new_border), "ways_added": graph.ways_added,
              "classes_evened": sum(1 for i in info.values() if "evened" in i),
              "classes_ramp": sum(1 for i in info.values() if "ramp" in i),
              "classes_joined": sum(1 for i in info.values() if "joined" in i)}
    return NewTile(tile, info, dict(graph.border), {n: graph.free_cuts[n] for n in new_border}, joined,
                   templates=templates)


SHIP_M = 2000.0             # a ferry's link counts as this much road at most
QUAY_M = 1500.0             # the harbour's roads: this near to where a ferry lands


def _road_length(l, nodes: dict) -> float:
    """The length of a link (native units, about metres) for the rules that make a class
    network one piece. They take the longest piece for the network, and a ship's 200 km
    are not the roads of a tile (Klaipeda's tile alone has 95 km of class 0); up to
    ``SHIP_M`` a link they still let a line raise the road to its harbour."""
    (ax, ay), (bx, by) = nodes[l.a], nodes[l.b]
    length = math.hypot(bx - ax, by - ay)
    return min(length, SHIP_M) if len(l.pair) > 1 and l.pair[1] & PAIR_FERRY else length


def _with_class(links: dict, info: dict, templates, lid, cls: int, why: str) -> None:
    """Link ``lid`` with routing class ``cls``; ``info[lid][why]`` notes it."""
    from .model_osm import link_from_tags
    l, i = links[lid], info[lid]
    if cls == l.word & 7:
        return
    if i["tags"] is None or i["old"] or "like" in i:        # a disc word: only the class changes
        links[lid] = xac_tile.TileLink(lid, l.a, l.b, (l.word & ~7) | cls, l.pair, l.lst)
    else:
        word, pair, lst = ae.encode(link_from_tags(lid, l.a, l.b, [], i["tags"], 0), i["tags"], templates, cls=cls)
        links[lid] = xac_tile.TileLink(lid, l.a, l.b, word, pair, lst)
    i[why] = cls


TRAVEL = {0: 0, 0x08: 1, 0x10: -1, 0x18: 2}     # attribute bits 4-3 -> travel a -> b (2: closed)
OUTSIDE_M = 300.0           # border nodes that lead outside this near each other: one crossing


def class_view(nt: NewTile) -> tuple:
    """What ``group_classes`` needs of a tile: ({link: (node a, node b, length, class,
    travel, the class of OSM's road type)} for its main roads (by OSM's type or a class
    <= 3; a road OSM restricts only by its class) and for all roads of a harbour, which on
    the disc have the class of the ferry they lead to and in OSM are service roads, {old
    border node: place})."""
    tile, pieces = nt.tile, {}
    ships, ashore = set(), set()
    for l in tile.links.values():
        (ships if len(l.pair) > 1 and l.pair[1] & PAIR_FERRY else ashore).update((l.a, l.b))
    quays = [tile.nodes[n] for n in ships & ashore]
    for lid, l in tile.links.items():
        tags = nt.link_info[lid]["tags"]
        main = None if ae.restricted(tags) else ae.main_road_class(tags)
        if main is None and l.word & 7 > ae.LEVELS[-1] and (ae.restricted(tags) or not any(
                distance_m(tile.nodes[l.a], q) <= QUAY_M for q in quays)):
            continue
        pieces[lid] = (l.a, l.b, _road_length(l, tile.nodes), l.word & 7, TRAVEL[l.word & 0x18], main)
    return pieces, {n: tile.nodes[n] for n in nt.old_of_border}


def group_classes(views: dict, pairs=(), report: Optional[dict] = None) -> dict:
    """{tile: {link: routing class}}: the changes that let every class network of the
    tiles built together be driven both ways (``attribute_encode.connect_directed``,
    docs/LONG-ROUTES.md). ``views``: {tile: ``class_view``}; the tiles are joined where
    their old border nodes share a place and at the new border node ``pairs``; an old
    border node without a partner among the tiles leads outside, to a place it shares
    with the other such nodes near it. Each tile has made its
    own networks one piece before (``connect_classes``), without the direction of travel
    and without its neighbours: a motorway junction's slip roads, a piece that took a
    side road's class, and the same across a tile edge are closed here."""
    at = collections.defaultdict(list)
    for t, (_, border) in views.items():
        for n, xy in border.items():
            at[xy].append((t, n))
    joined = {tn: group[0] for group in at.values() if len(group) > 1 for tn in group}
    # the crossings outside: the border nodes without a partner, those within OUTSIDE_M of
    # each other one place (the carriageways of one road at a border)
    alone = sorted((xy, group[0]) for xy, group in at.items() if len(group) == 1)
    cells, place = collections.defaultdict(list), {}
    for k, (xy, tn) in enumerate(alone):
        cells[(int(xy[0] // OUTSIDE_M), int(xy[1] // OUTSIDE_M))].append(k)

    def find(k):
        while place.setdefault(k, k) != k:
            place[k] = place[place[k]]
            k = place[k]
        return k
    for k, ((x, y), _) in enumerate(alone):
        cx, cy = int(x // OUTSIDE_M), int(y // OUTSIDE_M)
        for i in (cx - 1, cx, cx + 1):
            for j in (cy - 1, cy, cy + 1):
                for m in cells.get((i, j), ()):
                    if m < k and math.hypot(alone[m][0][0] - x, alone[m][0][1] - y) <= OUTSIDE_M:
                        place[find(k)] = find(m)
    anchors = {tn: find(k) for k, (_, tn) in enumerate(alone)}
    for a, b in pairs:
        a, b = tuple(a), tuple(b)
        if a[0] in views and b[0] in views:
            joined[b] = joined[a] = joined.get(a, joined.get(b, a))
    pieces = {}
    for t, (links, _) in views.items():
        for lid, piece in links.items():
            pieces[(t, lid)] = tuple(joined.get((t, n), (t, n)) for n in piece[:2]) + tuple(piece[2:])
    levels = {}
    out = collections.defaultdict(dict)
    # NTG1_CLASSES: "python" keeps the passes over the network in Python (the reference),
    # "both" runs them both ways and demands the same classes and report
    import time
    mode, began = os.environ.get("NTG1_CLASSES", ""), time.time()
    found = ae.connect_directed(pieces, anchors, report=levels, compiled=False if mode in ("python", "both") else None)
    if mode == "both":
        again, took, began = {}, time.time() - began, time.time()
        demand(ae.connect_directed(pieces, anchors, report=again, compiled=True) == found and again == levels,
               "The compiled passes of the class networks give other classes than Python's")
        if report is not None:
            report["both"] = "the class networks in Python (%d s) and compiled (%d s): the same classes and report" % (
                took, time.time() - began)
    for (t, lid), cls in found.items():
        out[t][lid] = cls
    if report is not None:
        report.update(levels=levels, links=sum(map(len, out.values())), tiles=len(out), main_road_links=len(pieces),
                      outside_places=len(set(anchors.values())))
    return dict(out)


def apply_classes(nt: NewTile, classes: dict) -> NewTile:
    """``nt`` with the classes of ``group_classes`` (in place; ``link_info`` notes them
    as "driven")."""
    for lid, cls in sorted(classes.items(), key=lambda kv: str(kv[0])):
        _with_class(nt.tile.links, nt.link_info, nt.templates, lid, cls, "driven")
    return nt


# -- level 2 ---------------------------------------------------------------------------------

TOP_LEVEL = 0x3000000       # attribute bits 25-24: the highest level a road is on, 4 as 0
PART_MAPPED = 0x44000       # attribute bits 14 and 18, see ``settle_words``
DIRECTION_BITS = {0: 0, 1: 0x08, -1: 0x10, 2: 0x18}     # travel from -> to: bits 4-3


def settle_words(tile, transit: dict) -> None:
    """The bits of the attribute words of a tile's links (in place) that follow from the
    whole network. ``transit``: {level: the links chosen for it}, for the levels above 1.

    Bits 25-24 give the highest level the road is on: 1, 2, 3, and 0 for level 4. V19 has
    no exception (all 477,707 links of 19 tiles in 10 countries). A word learned from
    another road or kept from the disc says so of the old network.

    Bits 14 and 18 are clear: V19 has them only in the countries of Eastern Europe that
    were not mapped in full, 14 on the roads outside the mapped towns and 18 on the local
    ones among them; in Germany, France, Italy or Finland no link has either, and next to
    none in the tile of Vilnius. A tile from OpenStreetMap is mapped in full."""
    top = {}
    for level, links in sorted(transit.items()):
        top.update(dict.fromkeys(links, level))
    for lid, l in tile.links.items():
        word = l.word & ~(TOP_LEVEL | PART_MAPPED) | (top.get(lid, 1) & 3) << 24
        if word != l.word:
            tile.links[lid] = xac_tile.TileLink(lid, l.a, l.b, word, l.pair, l.lst)


def level_border(tile, level: int) -> set:
    """Border nodes that also exist at ``level`` (their tail has a slot for it)."""
    at = 2 * level - 1
    return {n for n, tail in tile.border.items() if tail[at] or tail[at + 1] & 0x7FFF}


def level2_border(tile) -> set:
    return level_border(tile, 2)


def level_selection(tile, tables, level: int = 2, within: Optional[set] = None,
                    transit: Optional[set] = None, also=()) -> tuple:
    """(transit links, runs, kept nodes, graph) of the new tile's network at ``level``:
    the through routes between the border nodes of that level. Level 4 leaves out the
    alternatives for route options (docs/XAC-ROUTING.md). ``within``: the links of the
    level below; the search runs on those, so the levels stay nested. ``transit``: the
    links when they were chosen over a group of tiles (``group_selection``). ``also``:
    nodes that count as border nodes of the level without a slot for it yet (the new
    border nodes: their slots follow from what is chosen here)."""
    from . import higher_levels as hl
    graph = xac_tile.routing_graph(tile)
    if within is not None:
        graph = hl.restricted(graph, within)
    graph.border = level_border(tile, level) | {n for n in also if n in tile.border}
    if transit is None:
        transit = hl.transit_links(graph, tables, hl.ALL_LEVELS, (hl.is_tunnel,) if level < 4 else ())
    runs = hl.merged_links(graph, transit)
    kept = hl.kept_nodes(graph, transit) | {n for n in graph.border if n in graph.at}
    return transit, runs, kept, graph


def level2_selection(tile, tables) -> tuple:
    return level_selection(tile, tables, 2)


def group_selection(tiles: dict, tables, level: int, within: dict, joins=(), also=(),
                    packed: Optional[bool] = None) -> dict:
    """{tile: transit links} at level 3 or 4 for tiles built together (``tiles``: name ->
    TileInput, ``within``: name -> the links of the level below). The disc chooses these
    levels over a group of tiles, a country or several (docs/XAC-ROUTING.md): the tiles are
    joined at the border nodes they share at this level, and a link stays when a best route
    between two of the group's outer border nodes of the level uses it. With the whole
    group given this is the disc's rule; with a part of it the search still sees more than
    one tile at a time. A second search runs over the main roads alone (``CROSSING_LEVELS``)
    between all the crossings of the level, those between two tiles of the group too: a
    crossing the disc has at the level keeps a road there although no route across the
    group needs it. ``joins``: pairs ((tile, node), (tile, node)) that are one place
    whatever their slots say: the new border nodes between two tiles of the group (a
    road that crosses where the disc has no border node; at level 2 only between the
    halves of a split tile, which is searched as the whole it was). ``also``: (tile,
    node) that are outer border nodes of the level without a slot for it (at level 2 a
    half's new border nodes towards other tiles).

    With the compiled search (``native.through_kept``) the network is made as arrays
    (``_group_selection_packed``); ``packed=False`` makes it of objects as before, the
    tests' reference and the form for a computer without the library."""
    from math import cos, radians
    from . import higher_levels as hl
    from .local_records import GLink, Graph
    at = collections.defaultdict(list)              # place -> [(tile, border node of the level)]
    for t, tile in tiles.items():
        nodes = tile.nodes                          # once a tile: a _GroupTile makes them anew each time
        for n in level_border(tile, level):
            at[nodes[n]].append((t, n))
    del nodes
    joined = {tn: group[0] for group in at.values() if len(group) > 1 for tn in group}
    inner = set()
    for a, b in joins:
        if a[0] in tiles and b[0] in tiles:
            joined[a] = joined[b] = a
            inner.update((a, b))
    lat0 = next(iter(next(iter(tiles.values())).nodes.values()))[1] * 0.000009
    kx, ky = 111195.0 / 72000.0 * cos(radians(lat0)), 0.000009 * 111195.0
    if packed is None:
        from . import native
        packed = native.through_kept() is not None
    if packed:
        return _group_selection_packed(tiles, tables, level, within, at, joined, inner, also, kx, ky)
    links, xy = {}, {}
    for t, tile in tiles.items():
        tile_links, nodes = tile.links, tile.nodes
        for i in within[t]:
            l = tile_links[i]
            ends = []
            for n in (l.a, l.b):
                node = joined.get((t, n), (t, n))
                xy[node] = (nodes[n][0] * kx, nodes[n][1] * ky)
                ends.append(node)
            links[(t, i)] = GLink((t, i), ends[0], ends[1], l.word, tuple(l.pair))
    graph = Graph(links, xy, forbidden={(joined.get((t, n), (t, n)), (t, f), (t, g)) for t, tile in tiles.items()
                                        for n, f, g in tile.forbidden if f in within[t] and g in within[t]})
    graph.border = {tn for group in at.values() if len(group) == 1 for tn in group
                    if tn in graph.at and tn not in inner}
    graph.border |= {tn for tn in map(tuple, also) if tn[0] in tiles and tn in graph.at and tn not in inner}
    avoid = (hl.is_tunnel,) if level < 4 else ()
    used = hl.transit_links(graph, tables, hl.ALL_LEVELS, avoid, in_order=True)
    linked = {(t, n) for t, i in links for n in (tiles[t].links[i].a, tiles[t].links[i].b)} if level > 2 else ()
    crossings = _crossings(at, inner, linked)
    if crossings:
        graph.border |= crossings
        used |= hl.transit_links(graph, tables, CROSSING_LEVELS, avoid, in_order=True)
    out = {t: set() for t in tiles}
    for t, i in used:
        out[t].add(i)
    return out


# the class limits of ``group_selection``'s search between all the crossings of level 3 or 4.
# V19's level 3 holds roads of class 0-2 nearly alone (Lithuania 5,102 of 5,173 km). With
# this search the rule finds 92 % of it (85 % without) and 98 % of Czechia's level 4 (88 %)
CROSSING_LEVELS = (2, 1, 0)


def _crossings(at: dict, inner: set, linked) -> set:
    """The places of ``at`` (place -> [(tile, node)]) that two tiles of the group share,
    as ``group_selection`` names them: with a road on every side (``linked``: the nodes
    with one), and not among its ``joins``, for whose roads the disc's slots say nothing."""
    return {group[0] for group in at.values() if len(group) > 1 and not inner & set(group) and all(tn in linked for tn in group)}


def _group_selection_packed(tiles: dict, tables, level: int, within: dict, at: dict, joined: dict, inner: set,
                            also, kx: float, ky: float) -> dict:
    """``group_selection``'s network as arrays (``higher_levels.PackedGraph``) and its
    search on them: the same links in the same order, each with its two nodes' numbers.
    Only the nodes that may be asked for by name (the places two tiles share and the
    border nodes) have their name kept."""
    from . import higher_levels as hl
    from .local_records import PAIR_TUNNEL
    names_of = collections.defaultdict(dict)        # tile -> {node: its name where it is not (tile, node)}
    for (t, n), name in joined.items():
        names_of[t][n] = name
    asked = collections.defaultdict(set)            # tile -> the nodes that may be border nodes
    for group in at.values():
        for t, n in group:
            asked[t].add(n)
    also = [tuple(tn) for tn in also]
    for t, n in also:
        asked[t].add(n)
    net = hl.PackedGraph()
    named = {}                                      # name -> node, of the nodes above
    linked = set()                                  # those of them with a link, (tile, node)
    for t, tile in tiles.items():
        names, may, nodes, links = names_of.get(t, {}), asked.get(t, ()), tile.nodes, tile.links
        local, number = {}, {}
        for i in within[t]:
            l = links[i]
            ends = []
            for n in (l.a, l.b):
                k = local.get(n)
                if k is None:
                    name = names.get(n)
                    if name is None and n in may:
                        name = (t, n)
                    if name is None:
                        k = net.node()
                    else:
                        k = named.get(name)
                        if k is None:
                            k = named[name] = net.node()
                    local[n] = k
                    net.place(k, nodes[n][0] * kx, nodes[n][1] * ky)
                elif n in names:                    # a shared place is where its last link has it
                    net.place(k, nodes[n][0] * kx, nodes[n][1] * ky)
                ends.append(k)
            number[i] = net.link(ends[0], ends[1], l.word, bool(l.pair and l.pair[0] & PAIR_TUNNEL))
        net.forbidden += [(local[n], number[f], number[g]) for n, f, g in tile.forbidden if f in number and g in number]
        linked |= {(t, n) for n in may if n in local}
    border = [tn for group in at.values() if len(group) == 1 for tn in group if tn in named and tn not in inner]
    border += [tn for tn in also if tn[0] in tiles and tn in named and tn not in inner]
    net.border = {tn: named[tn] for tn in border}
    marks = hl.transit_marks(net, tables, hl.ALL_LEVELS, avoid_tunnels=level < 4)
    crossings = _crossings(at, inner, linked) if level > 2 else ()
    if crossings:
        net.border.update((tn, named[tn]) for tn in crossings)
        more = hl.transit_marks(net, tables, CROSSING_LEVELS, avoid_tunnels=level < 4)
        marks = bytes(a | b for a, b in zip(marks, more))
    out, k = {}, 0
    for t in tiles:
        chosen = out[t] = set()
        for i in within[t]:
            if marks[k]:
                chosen.add(i)
            k += 1
    return out


MIDDLE_CLASS, MIDDLE_HOPS = 3, 8


def block_bands(tile, networks: dict) -> list:
    """Node sets for the seven block bands of a detailed tile (docs/XAC-WRITER.md, "Block
    bands"). ``networks``: {level: (links, border nodes)} for levels 2-4. The first three
    bands hold the level-4, level-3 and level-2 networks, each with the nodes one link away
    (the unit keeps only these blocks along a route corridor, and guidance needs the side
    roads of every junction). The middle band holds the more important local roads near
    them, with their neighbours; everything else goes last."""
    near = collections.defaultdict(set)
    best = {}
    for l in tile.links.values():
        near[l.a].add(l.b)
        near[l.b].add(l.a)
        for n in (l.a, l.b):
            best[n] = min(best.get(n, 7), l.word & 7)
    bands, seen = [], set()
    for level in (4, 3, 2):
        links, border = networks.get(level, ((), ()))
        core = {n for i in links for n in (tile.links[i].a, tile.links[i].b)} | set(border)
        band = (core | {m for n in core for m in near[n]}) - seen
        bands.append(band)
        seen |= band
    hops, frontier = dict.fromkeys(seen, 0), list(seen)
    for h in range(1, MIDDLE_HOPS + 1):
        nxt = []
        for n in frontier:
            for m in near[n]:
                if m not in hops:
                    hops[m] = h
                    nxt.append(m)
        frontier = nxt
    main = {n for n in hops if n not in seen and best.get(n, 7) <= MIDDLE_CLASS}
    middle = (main | {m for n in main for m in near[n]}) - seen
    slot = next((i for i in range(3) if bands[i]), 2)       # as on the disc: the middle band
    bands += [middle if i == slot else set() for i in range(3)]     # of the first network
    return bands


UNIT_BYTES = 32000                      # estimate up to which one block is tried (the format: 32,768)


def level2_tile(tile, runs, graph, tables, old_level2, dictionary, headers: Optional[list] = None,
                spare: Optional[list] = None, layout: Optional[dict] = None, region=None,
                new_tails: Optional[dict] = None, shrink: bool = False) -> tuple:
    """Vector block payloads and LLinks of the new level-2 tile. ``old_level2``: the old
    ``_2`` member's decoded map and its first raw block (for the header and the border
    tails). ``headers``: the 56-byte headers of the level's old blocks when it has several
    (one block per header, more from ``spare`` block numbers when the data needs them;
    ``layout["added"]`` receives the numbers taken). For a half of a split tile:
    ``region`` keeps only the old border nodes on its side, ``new_tails`` gives the tails
    of new border nodes that exist at this level ({node: words}), ``shrink`` uses only the
    blocks the data needs.

    None when the level has neither a link nor a border node (a half of a split tile
    whose side has no through route and none of the parent's crossings at the level)."""
    from .local_records import (SPEED_KMH, SPEED_LIMITS, WIDE_CONTROL, GLink, Graph, encode_base4,
                                short_records, wide_records, wide_words)
    from . import higher_levels as hl
    from .quantity_codec import decode_base4
    from .attributes import AttributeDictionary  # noqa: F401
    old_decoded, old_raw = old_level2
    pos = {p.recordOffset: i for i, p in enumerate(old_decoded.points)}
    old_tails = {}
    for r in old_decoded.records:
        if r.pointIndex is not None:
            t = _old_tail(r)
            if t:
                p = old_decoded.points[r.pointIndex]
                if region is None or region((p.x, p.y)):
                    old_tails[(p.x, p.y)] = t
    new_tails = new_tails or {}
    nodes, links, cache, payloads, glinks = {}, {}, {}, {}, {}
    for i, run in enumerate(runs):
        (s, se), (t, te) = run[0], run[-1]
        a = graph.links[s].node(se)
        b = graph.links[t].node(1 - te)
        # speed of the run: mean speed over its links
        total = sum(graph.length(l) for l, _ in run) or 1.0
        hours = sum(graph.length(l) / SPEED_KMH[(tile.links[l].word >> 5) & 7] for l, _ in run)
        mean = total / hours if hours else SPEED_KMH[(tile.links[s].word >> 5) & 7]
        speed = next((k for k, lim in enumerate(SPEED_LIMITS) if mean > lim), 7)
        # the direction of the whole run, not of its first piece (a -> b is from -> to)
        w, pair = hl.level_link([tile.links[l].word for l, _ in run], [tile.links[l].pair for l, _ in run],
                                DIRECTION_BITS[hl.run_travel(graph, run)], speed)
        cost = run_cost(graph, tables, tile, run)
        index, extra = xac_tile.attribute_entry(w, dictionary, cache)
        extra = list(extra) + list(pair)
        suffix = [encode_base4(int(round(total))), encode_base4(int(cost))]
        payloads[i] = xv.LinkPayload(0, None, index, extra, [], suffix)
        glinks[i] = GLink(i, a, b, w, pair, (decode_base4(suffix[0]), decode_base4(suffix[1])))
        for n in (a, b):
            if n not in nodes:
                x, y = tile.nodes[n]
                nodes[n] = xv.LNode(n, x, y, [], tail=list(old_tails.get((x, y)) or new_tails.get(n, [])))
        nodes[a].links.append(("fwd", i))
        nodes[b].links.append(("rev", i))
    # routing records over the level-2 links, by the level-1 rules with the runs' stored
    # length and cost (docs/XAC-ROUTING.md)
    from math import cos, radians
    lat0 = next(iter(tile.nodes.values()))[1] * 0.000009
    xy = {n: (v.x / 72000.0 * 111195.0 * cos(radians(lat0)), v.y * 0.000009 * 111195.0) for n, v in nodes.items()}
    # turn restrictions at the ends of runs: a run stands for its first and last level-1 link
    ends = {}
    for i, run in enumerate(runs):
        ends[(glinks[i].a, i)] = run[0][0]
        ends[(glinks[i].b, i)] = run[-1][0]
    forbidden2 = set()
    for n, v in nodes.items():
        here = [i for _, i in v.links]
        for f in here:
            for t in here:
                if f != t and (n, ends[(n, f)], ends[(n, t)]) in tile.forbidden:
                    forbidden2.add((n, f, t))
    g2 = Graph(glinks, xy, {n for n, v in nodes.items() if v.tail}, forbidden2)
    tails = {}
    for r in wide_records(g2):
        tails.setdefault((r.source, r.source_end), []).append(
            (WIDE_CONTROL, wide_words(g2, tables, r), r.target, 1 - r.target_end))
    for r in short_records(g2):
        tails.setdefault((r.source, r.source_end), []).append((r.control, [], r.target, 1 - r.target_end))
    for i, p in payloads.items():
        to_group, from_group = tails.get((i, 1), []), tails.get((i, 0), [])
        p.mode = (1 if from_group else 0) | (2 if to_group else 0)
        p.tail = to_group + from_group
        links[i] = xv.LLink(i, glinks[i].a, glinks[i].b, _L2Payload(i, p, glinks[i].b))
    # every old level-2 border node stays (the neighbours point at it), joined or not
    present = {(v.x, v.y) for v in nodes.values()}
    for (x, y), tail in old_tails.items():
        if (x, y) not in present:
            nodes[("border2", x, y)] = xv.LNode(("border2", x, y), x, y, [], tail=list(tail))
    if not nodes:
        return None                     # no link and no border node: the tile has no such level
    from .turn_restrictions import encode
    per_node = {}
    for n, f, t in forbidden2:
        here = [i for _, i in nodes[n].links]
        if here.count(f) == 1 and here.count(t) == 1:
            per_node.setdefault(n, []).append((here.index(f), here.index(t)))
    for n, turns in per_node.items():
        nodes[n].extended = True
        nodes[n].flags, nodes[n].metadata = encode(turns)
    # blocks: the curve order cut into equal parts, as many as the old tile has or the
    # data needs
    order = xac_tile.curve_order({n: (v.x, v.y) for n, v in nodes.items()})
    headers = list(headers or [old_raw[:56]])

    def size(n):
        v = nodes[n]
        words = 3 + len(v.metadata) + len(v.tail) + 1
        for kind, i in v.links:
            p = payloads[i]
            words += 2 + len(p.extra) + len(p.suffix) + sum(2 + len(x) for _, x, _, _ in p.tail) if kind == "fwd" else 2
        return int(2 * words * 1.04) + 1
    sizes = {n: size(n) for n in order}
    total = sum(sizes.values())
    need = max(1, -(-total // xac_tile.BLOCK_BYTES))
    if len(headers) == 1 and total <= UNIT_BYTES:
        need = 1                        # a level that has one block keeps it while the data fits
    if shrink:
        headers = headers[:need]
    demand(need <= len(headers) + len(spare or ()), "Too much data for the level's %d blocks (about %d bytes)"
           % (len(headers), total))
    added = list(spare[:need - len(headers)]) if need > len(headers) else []
    headers += [headers[-1][:32] + pack(">H", i) + headers[-1][34:] for i in added]
    demand(len(order) >= len(headers), "Fewer nodes than blocks at this level")
    parts, acc = [[]], 0
    for k, n in enumerate(order):
        left = len(order) - k           # every later block still gets a node
        if parts[-1] and len(parts) < len(headers) and (acc >= total * len(parts) / len(headers)
                                                         or left <= len(headers) - len(parts)):
            parts.append([])
        parts[-1].append(n)
        acc += sizes[n]
    blocks = [xv.LBlock(h, [part[i:i + xac_tile.GROUP_NODES] for i in range(0, len(part), xac_tile.GROUP_NODES)])
              for h, part in zip(headers, parts)]
    xac_tile.mark_extended(blocks, nodes, links)
    addresses: dict = {}
    out = xv.layout_blocks(blocks, nodes, links, addresses=addresses, share=True)
    if layout is not None:
        layout["added"] = added
    return out, addresses, nodes, links


def run_cost(graph, tables, tile, run) -> float:
    """Cost of a run of links as stored at level 2: length x cost per metre of every link
    plus the bend penalty between them (a single 20 m class-4 link stores 20 x 100)."""
    from .costs import CostTables
    linear = sum(graph.length(l) * tables.primaryValues[CostTables.primary_index(tile.links[l].word)]
                 for l, _ in run)
    heads = [graph.heading(l, e) for l, e in run]
    bend = sum(abs((b - a + 180) % 360 - 180) for a, b in zip(heads, heads[1:]))
    return linear + tables.auxiliaryValues[tile.links[run[0][0]].word & 7] * bend


class _L2Payload:
    def __init__(self, lid, p, target):
        self.lid, self.p, self.target = lid, p, target

    def __call__(self, addr):
        return self.p.words(self.lid, addr, addr[("N", self.target)][0])


LIST_MARGIN = 1000                      # native units (about a metre) around a path


def encode_references(runs, l2_addresses, l1_decoded, l1_block_offsets, l1_address_of,
                      cutoffs: Optional[tuple] = None, boxes: Optional[list] = None) -> bytes:
    """LAYER 1 VERWEISE for the links of a higher level (``runs`` in link-id order): anchors
    where the continuation rule of ``higher_levels.DetailedIndex`` would not follow the
    run, then the two block lists. ``cutoffs`` = (end of the first bands, end of the middle
    band) as block ordinals and ``boxes`` = the detailed blocks' bounding boxes: class 01
    lists the first-band blocks of the path's nodes and of the nodes one link away, class
    10 the other blocks before the second cutoff within ``LIST_MARGIN`` of the path (the
    unit keeps listed blocks along a route corridor). Without ``cutoffs``: the blocks of
    the path's nodes, and every other block."""
    from . import higher_levels as hl
    from .layer_reference_paths import IndexedPath, encode_layer1_references
    index = hl.DetailedIndex(l1_decoded, l1_block_offsets)
    block_at = {off: i for i, off in enumerate(l1_block_offsets)}
    node_block = {i: block_at[p.sectionOffset] for i, p in enumerate(l1_decoded.points)}
    paths = []
    nblocks = len(l1_block_offsets)
    for i, run in enumerate(runs):
        seq = [(l1_address_of[l], 1 if e == 0 else 0) for l, e in run]   # (record offset, orientation)
        commands, at = bytearray(), 0
        anchors = set()
        while at < len(seq):
            ro, o = seq[at]
            block = max(b for b, off in enumerate(l1_block_offsets) if off <= ro)
            anchors.add(block)
            extra, cur = 0, (ro, o)
            while at + 1 + extra < len(seq) and extra < 63:
                e = index.edges[cur[0]]
                rows = [r for r in index.at[e.to if cur[1] else e.from_] if r[1] != cur[0]]
                if not rows or len(rows) > 7:
                    break
                _, link, orient = min(rows, key=lambda r: index._class(r[1]))
                if (link, orient) != seq[at + 1 + extra]:
                    break
                extra += 1
                cur = (link, orient)
            word = (block << 16) | (o << 15) | ((ro - l1_block_offsets[block]) // 2) | (0x4000 if at == 0 else 0)
            commands += pack(">BI", extra, word)
            at += 1 + extra
        blocks, on_path = set(), set()
        for ro, o in seq:
            e = index.edges[ro]
            on_path.update((e.from_, e.to))
        for n in on_path:
            blocks.add(node_block[n])
        if cutoffs is None:
            k1 = sorted(blocks - anchors)
            k2 = sorted(set(range(nblocks)) - anchors - set(k1))
        else:
            for n in on_path:
                for _, link, _ in index.at[n]:
                    e = index.edges[link]
                    blocks.update(b for b in (node_block[e.from_], node_block[e.to]) if b < cutoffs[0])
            k1 = sorted(blocks - anchors)
            xs = [l1_decoded.points[n].x for n in on_path]
            ys = [l1_decoded.points[n].y for n in on_path]
            x0, y0, x1, y1 = min(xs) - LIST_MARGIN, min(ys) - LIST_MARGIN, max(xs) + LIST_MARGIN, max(ys) + LIST_MARGIN
            k2 = sorted(b for b in range(cutoffs[1]) if b not in anchors and b not in blocks
                        and boxes[b][0] <= x1 and boxes[b][2] >= x0 and boxes[b][1] <= y1 and boxes[b][3] >= y0)
        for cls, lst in ((1, k1), (2, k2)):
            prev = 0
            for b in lst:
                commands += bytes([(cls << 6) | (b - prev)])
                prev = b
        bi, w = l2_addresses[("L", i)]
        paths.append(IndexedPath(bi, w * 2, bytes(commands)))
    return _encode_paths(paths)


def _encode_paths(paths) -> bytes:
    """``encode_layer1_references`` without its absolute-only restriction."""
    rows, stream, count, previous = [], bytearray(), 0, None
    paths = sorted(paths, key=lambda p: (p.block_ordinal, p.descriptor))
    for p in paths:
        delta = p.descriptor - previous.descriptor if previous else 0
        if previous is None or p.block_ordinal != previous.block_ordinal or delta > 254 or len(rows[-1][3]) == 16:
            rows.append([p.block_ordinal, p.descriptor, len(stream), []])
        else:
            rows[-1][3].append(delta)
        stream += p.commands
        previous = p
    records = 0                         # anchors and block-list bytes
    for p in paths:
        at = 0
        while at < len(p.commands):
            records += 1
            at += 5 if p.commands[at] < 0x40 else 1
    index = b"".join(pack(">HHI16s", b, d, o, bytes(ds)) for b, d, o, ds in rows)
    payload = pack(">HH6I", 1, 0, len(rows), 48, len(index), records, 48 + len(index), len(stream))
    payload += index + stream + bytes(-len(stream) % 4)
    return b"LAYER 1 VERWEISE" + pack(">I", len(payload)) + payload


# -- the whole tile ----------------------------------------------------------------------

def _frame(name: str, payload: bytes) -> bytes:
    return name.encode("ascii").ljust(16, b" ") + pack(">I", len(payload)) + payload


def _sections_of(disc, member) -> list:
    return [(s.name, disc.read(member.offset + s.offset, s.size)) for s in disc.inspect(member).sections]


def _assemble(sections: list) -> tuple:
    """Member bytes and section offsets from [(name, framed bytes)]."""
    out, offsets = bytearray(), []
    for name, data in sections:
        offsets.append((name, len(out), len(data)))
        out += data
    return bytes(out), offsets


def unit_entry(raw: bytes, tile_number: int, b: bool):
    """(entry index, offset, size) of a tile's vector blocks in a ``.b`` container or of its
    references in a ``.v`` container; None if the container has no such tile."""
    stride = 16 if b else 12
    for i in range(unpack_from(">H", raw, 22)[0]):
        at = 24 + stride * i
        if unpack_from(">H", raw, at)[0] == tile_number:
            return (i,) + unpack_from(">2I", raw, at + 4)
    return None


def replace_unit(raw: bytes, tile_number: int, b: bool, section: bytes) -> bytes:
    """A ``.b`` / ``.v`` container with the tile's vector block / references replaced by
    ``section`` (framed); the later units move and the directory follows."""
    i, off, size = unit_entry(raw, tile_number, b)
    demand(size > 0, "The tile has no unit in this container")
    out = bytearray(raw[:off] + section + raw[off + size:])
    stride = 16 if b else 12
    for j in range(unpack_from(">H", raw, 22)[0]):
        at = 24 + stride * j + 4
        o = unpack_from(">I", raw, at)[0]
        if o > off:
            pack_into(">I", out, at, o + len(section) - size)
    pack_into(">I", out, 24 + stride * i + 8, len(section))
    return bytes(out)


def _union(payloads: list) -> tuple:
    boxes = [unpack_from(">4i", p, 4) for p in payloads]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _patch_header(header: bytes, payloads: list, layout: list, cut_ordinals=None, sub_ordinals=None,
                  refs_records: Optional[int] = None) -> bytes:
    """XAC HEADER fields that follow the vector blocks."""
    h = bytearray(header)
    vec = [(o, s) for n, o, s in layout if n == "VEKTORBLOCK"]
    starts = [0]
    for _, s in vec:
        starts.append(starts[-1] + s)
    pack_into(">4i", h, 84, *_union(payloads))
    pack_into(">I", h, 100, sum(unpack_from(">H", p, 30)[0] for p in payloads))
    pack_into(">I", h, 104, sum(unpack_from(">H", p, 28)[0] for p in payloads))
    pack_into(">3I", h, 112, len(vec), vec[0][0], starts[-1])
    if cut_ordinals is not None:
        pack_into(">4I", h, 124, *[starts[i] for i in cut_ordinals])
        pack_into(">2I", h, 164, *[starts[i] for i in sub_ordinals])
    if refs_records is not None:
        pack_into(">I", h, 160, refs_records)
    return bytes(h)


def _ordinals(header: bytes, sizes: list) -> tuple:
    """Old band cutoffs as block ordinals."""
    starts = [0]
    for s in sizes:
        starts.append(starts[-1] + s)
    cuts = unpack_from(">4I", header, 124)
    subs = unpack_from(">2I", header, 164)
    return [starts.index(c) for c in cuts], [starts.index(c) for c in subs]


_Spot = collections.namedtuple("_Spot", "a b")      # a point as a link for ``_LinkGrid``


class _LinkGrid:
    """The link nearest to a point, as a scan of all links in order finds it (the first of
    equally near ones), from a grid of the links' boxes instead of a scan."""

    CELL = 2048

    def __init__(self, links: dict, pts: dict):
        self.order = {lid: k for k, lid in enumerate(links)}
        self.cells = collections.defaultdict(list)
        c = self.CELL
        for lid, l in links.items():
            (ax, ay), (bx, by) = pts[l.a], pts[l.b]
            for gx in range(min(ax, bx) // c, max(ax, bx) // c + 1):
                for gy in range(min(ay, by) // c, max(ay, by) // c + 1):
                    self.cells[(gx, gy)].append(lid)
        keys = list(self.cells) or [(0, 0)]
        self.reach = max(max(abs(gx) for gx, _ in keys), max(abs(gy) for _, gy in keys)) * 2 + 2
        self.box = (min(gx for gx, _ in keys), min(gy for _, gy in keys),
                    max(gx for gx, _ in keys), max(gy for _, gy in keys))

    def nearest(self, x, y, squared):
        """Rings of cells around the point's cell, outwards, until no link outside the
        rings can be nearer. Only the cells of a ring inside the box of the occupied cells
        are visited, and the search starts at the first ring that reaches the box and ends
        once the rings cover it: a point far from the tile's roads (a POI of the other
        half of a split tile) took (2r + 1)² steps a ring, minutes a point."""
        c = self.CELL
        cx, cy = int(x) // c, int(y) // c
        x0, y0, x1, y1 = self.box
        near = max(x0 - cx, cx - x1, y0 - cy, cy - y1, 0)      # first ring that reaches the box
        far = max(cx - x0, x1 - cx, cy - y0, y1 - cy)           # the rings cover the box
        cells = self.cells
        best, seen = None, set()
        for r in range(near, self.reach + 1 + max(abs(cx), abs(cy))):
            ilo, ihi = max(-r, x0 - cx), min(r, x1 - cx)
            jlo, jhi = max(-r, y0 - cy), min(r, y1 - cy)
            for i in range(ilo, ihi + 1):
                js = range(jlo, jhi + 1) if abs(i) == r else [j for j in (-r, r) if jlo <= j <= jhi]
                for j in js:
                    for lid in cells.get((cx + i, cy + j), ()):
                        if lid in seen:
                            continue
                        seen.add(lid)
                        d = squared(lid, x, y)
                        if best is None or (d, self.order[lid]) < best:
                            best = (d, self.order[lid], lid)
            # every link not seen yet lies outside the square of cells reached: at least
            # r cells from the point's cell, so farther than r * CELL from the point
            if best is not None and (best[0] < (r * c) ** 2 or r >= far):
                break
        return best[2]


def build(disc, tile: str, osm, sides, include=None, report: Optional[dict] = None,
          simplify_m: Optional[float] = None, spare: Optional[list] = None, graph=None,
          prepared: Optional[tuple] = None, half: Optional[dict] = None, sizes_only: bool = False,
          own_only: bool = False):
    """New member bytes for the tile from OSM and for the members that refer to it.
    ``include`` (highway values) and ``simplify_m`` (shape tolerance) trade detail for size
    when the OSM roads don't fit the tile's blocks. ``spare``: block numbers no tile uses
    (``subset.spare_blocks``); a tile that needs more blocks than the original takes them
    for its extra blocks and names them in ``report["blocks_added"]``. Those numbers are
    out of sequence: the result is complete only after ``subset.builder(...,
    replaced=result, extra=report["extra_blocks"])`` has renumbered the disc (the level-2
    tile can take spare blocks too). ``graph``: see ``new_tile_input``. ``prepared``: (the
    tile's ``NewTile``, {level: transit links}) from ``build_group``, which chooses levels
    3 and 4 over all its tiles.

    ``half``: the tile is one half of a tile that is split (docs/TILES.md), and its old
    data are the parent's. ``half["region"]`` tests a point for this half's side of the
    line: old border nodes, house numbers and POIs elsewhere are the other half's, and
    so are the street names this half has no road for (``report["names"]``: the new IDs
    of the names that stay). ``half["takes_over"]`` ({level: block
    numbers}): the parent's blocks, when this is the new tile: the neighbours' border
    slots and the global POIs that name them are moved to this tile's blocks.

    ``sizes_only``: return only (the tile's blocks, the estimated bytes of each band) as
    ``xac_tile.build_blocks`` would lay them out (``osm`` is not needed then).

    ``own_only``: return (the tile's own two members, what ``_shared`` needs to make the
    changes in the members of others) and leave those to the caller: ``build_group`` lays
    its tiles out at the same time, each from the disc as it was, and makes the changes
    in the tiles' order afterwards (``_merge_layouts``)."""
    from .attributes import AttributeDictionary
    from .costs import CostTables
    from .geometry import GeometryDecoder
    from .pois import PoiDecoder
    from .model_osm import normalize_name
    from . import xac_refs
    from .xac_relayout import block_ids, neighbours
    members = {m.name: m for m in disc.members}
    m1, m2 = members[tile + "_1.xac"], members[tile + "_2.xac"]
    dictionary = AttributeDictionary.decode(disc).words
    tables = CostTables.decode(disc)
    report = report if report is not None else {}

    # roads, level-2 selection, blocks
    old = GeometryDecoder.decode(disc, m1)
    region = half["region"] if half else None
    takes = (half or {}).get("takes_over") or {}
    if prepared is None:
        nt, chosen = new_tile_input(disc, m1.name, osm, sides, include=include, simplify_m=simplify_m, graph=graph,
                                    region=region), {}
    else:
        # prepared against the original disc; the neighbours built since then have moved
        # their border nodes, and the old tile's slots (same record offsets) follow them
        nt, chosen = prepared
        records = {r.recordOffset: r for r in old.records}
        for n, key in nt.old_of_border.items():
            nt.tile.border[n] = _with_marks(_old_tail(records[key]), nt.tile.border[n])
    old1 = _sections_of(disc, m1)
    old_vec = [d for n, d in old1 if n == "VEKTORBLOCK"]
    number = unpack_from(">H", old1[0][1], 76)[0]
    from .subset import tile_table
    table = tile_table(disc, strict=False)
    units = {}                          # level 3/4 -> its container names and old vector block
    for level in (3, 4):
        count, first_id = table.rows[(number, level)]
        if count:
            demand(count == 1 and number in table.region, "Unsupported level-%d unit" % level)
            names = ["ED722_%d_%d.b" % (table.region[number], level)] + (["ED722_4.b"] if level == 4 else [])
            raw = disc.read(members[names[0]].offset, members[names[0]].size)
            _, off, size = unit_entry(raw, number, True)
            demand(unpack_from(">I", raw, off + 16)[0] + 20 == size, "Level-%d unit with several blocks" % level)
            units[level] = {"b": names, "v": names[0][:-1] + "v", "block": raw[off:off + size], "id": first_id}
    selection, within = {}, None        # level -> (transit links, runs, kept nodes, graph)
    for level in [2] + sorted(units):
        selection[level] = level_selection(nt.tile, tables, level, within, chosen.get(level))
        within = selection[level][0]
    settle_words(nt.tile, {level: s[0] for level, s in selection.items()})
    within = None
    for level, (links, *_) in sorted(selection.items()):        # the runs end where the words change
        selection[level] = level_selection(nt.tile, tables, level, within, links)
        within = links
    transit, runs, kept, graph = selection[2]
    bands = block_bands(nt.tile, {lv: (s[0], level_border(nt.tile, lv)) for lv, s in selection.items()})
    if sizes_only:
        return len(old_vec), xac_tile.build_blocks(nt.tile, [v[20:76] for v in old_vec], dictionary, tables,
                                                   bands=bands, sizes_only=True)
    banding = {}
    payloads, addr = xac_tile.build_blocks(nt.tile, [v[20:76] for v in old_vec], dictionary, tables,
                                           bands=bands, layout=banding, spare=spare, shrink=bool(half))
    ends = banding["bounds"]            # block ordinal after each of the seven bands
    cuts, subs = [ends[1], ends[2], ends[4], ends[5]], [ends[0], ends[3]]
    report.update(nodes=len(nt.tile.nodes), links=len(nt.tile.links), inherited=sum(1 for i in nt.link_info.values() if i["old"]),
                  turn_restrictions=len(nt.tile.forbidden),
                  level2_links=len(runs), blocks=[len(p) for p in payloads], band_ends=ends,
                  band_bytes=banding["sizes"], level_links={lv: len(s[1]) for lv, s in selection.items()})
    report["tile_number"], report["blocks_added"] = number, banding["added"]
    report["border_joined"] = nt.border_joined
    # the roads as built, for the map and the destination entry of the same area
    # (``gdb_country``, ``lit_country``): ends, attribute word, pair words, OSM tags
    lines = {lid for lid, i in nt.link_info.items() if (i["tags"] or {}).get("highway") == OLD_FERRY}
    in_order = [lid for lid in nt.tile.links if lid not in lines]
    report["roads"] = [(nt.tile.nodes[l.a], nt.tile.nodes[l.b], l.word, tuple(l.pair), nt.link_info[lid]["tags"])
                       for lid in in_order for l in (nt.tile.links[lid],)]
    # ... and the ferry lines kept from the disc, for the map alone
    report["ferries"] = [(nt.tile.nodes[l.a], nt.tile.nodes[l.b], l.word, tuple(l.pair), {
        "highway": OLD_FERRY, "name": nt.link_info[lid]["tags"]["line"]}) for lid, l in nt.tile.links.items() if lid in lines]

    old_secs = disc.inspect(m1).sections
    old_vo = [s.offset for s in old_secs if s.name == "VEKTORBLOCK"]
    link_of = {lid: v for (k, lid), v in addr.items() if k == "L" and isinstance(v, tuple)}
    node_of = {nid: v for (k, nid), v in addr.items() if k == "N" and isinstance(v, tuple)}
    new_from_old = collections.defaultdict(list)
    for lid, i in nt.link_info.items():
        if i["old"]:
            new_from_old[i["old"][0]].append(lid)
    pts = {n: xy for n, xy in nt.tile.nodes.items()}

    def squared(lid, x, y):
        l = nt.tile.links[lid]
        (ax, ay), (bx, by) = pts[l.a], pts[l.b]
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0 if L == 0 else max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / L))
        return (ax + t * dx - x) ** 2 + (ay + t * dy - y) ** 2

    link_grid = _LinkGrid({lid: l for lid, l in nt.tile.links.items() if lid not in lines} or nt.tile.links, pts)

    def nearest_link(x, y, candidates=None):
        if not candidates:
            return link_grid.nearest(x, y, squared)
        best = None
        for lid in candidates:
            d = squared(lid, x, y)
            if best is None or d < best[0]:
                best = (d, lid)
        return best[1]

    def link_ref(lid):
        bi, w = link_of[lid]
        return bi, w * 2

    old_xy = {e.recordOffset: ((old.points[e.from_].x + old.points[e.to].x) // 2,
                               (old.points[e.from_].y + old.points[e.to].y) // 2) for e in old.edges}
    old_dir = {e.recordOffset: (old.points[e.to].x - old.points[e.from_].x,
                                old.points[e.to].y - old.points[e.from_].y) for e in old.edges}

    # street names
    # a tile without street names (CS0U: roads, but no ZE-NAMEN, ZE-NAMEN-MMI or
    # HAUSNUMMERN) stays without: its new roads have no names, as its old ones had none
    ze_sec = next((s for s in old_secs if s.name == "ZE-NAMEN"), None)
    named_tile = ze_sec is not None
    ze = disc.read(m1.offset + ze_sec.offset, ze_sec.size) if named_tile else None
    if not named_tile:
        report["names_no_section"] = True
    # a road on an old link keeps that link's names (and has its own street's besides,
    # ``assign``'s ``renamed``); the others with a name get the record of their street: one
    # the disc has for that name there, or a new one with the place its houses or the
    # streets around say (``street_records``). The new ones are numbered after the old ones
    # here and sorted in at the end; every name's trailer is written again once the links
    # have their blocks, below
    from . import name_order, osm_house_numbers as ohn, street_records
    from .latin import EXACT, current_style
    from .street_names import disc_text
    roads = {lid: (pts[l.a], pts[l.b]) for lid, l in nt.tile.links.items()}
    hn_sec = next((s for s in old_secs if s.name == "HAUSNUMMERN"), None)
    hn = disc.read(m1.offset + hn_sec.offset, hn_sec.size) if hn_sec is not None else None
    exact = current_style() in EXACT
    # the houses, with the town of each where destination entry goes by it (``lit_places``):
    # that is the place of their street
    houses = ohn.address_points(osm, towns=exact)
    if named_tile:
        mmi_sec = next(s for s in old_secs if s.name == "ZE-NAMEN-MMI")
        mmi = disc.read(m1.offset + mmi_sec.offset, mmi_sec.size)
        old_recs = name_order.read_parents(mmi[20:], name_order.read_names(ze[20:]))
        xy = lambda i: (old.points[i].x, old.points[i].y)
        own_numbers = ohn.numbers_by_street(hn) if hn is not None else {}
        streets = street_records.Records(old_recs, name_order.catalog(ze[20:]), [
            (xy(e.from_), xy(e.to), e.nameIDs) for e in old.edges if e.nameIDs], normalize_name, disc_text, own_numbers)
        called = {lid: (i["tags"] or {}).get("name") for lid, i in nt.link_info.items()}
        if exact:                       # a village without street names: its roads have its name
            minor = {lid: r for lid, r in roads.items() if not str((nt.link_info[lid]["tags"] or {}).get("highway")).startswith(
                ("motorway", "trunk", OLD_FERRY))}
            village = street_records.village_roads(ohn.place_points(osm), minor, {lid for lid, name in called.items() if name})
            called.update(village)
            report["village_roads"] = len(village)
        asked, leaves = {lid: roads[lid] + (called[lid], i["names"]) for lid, i in nt.link_info.items()}, {}
        if exact:                       # a part of a record whose house numbers another part has too: a street of its own
            leaves = streets.crowded(asked, houses)
            for lid, gone in leaves.items():
                asked[lid] = roads[lid] + (called[lid], [i for i in nt.link_info[lid]["names"] if i not in gone])
            for lid, gone in list(leaves.items()):
                for text in {old_recs[i].text for i in gone} if called[lid] is None else {
                        old_recs[i].text for i in gone if streets.word(old_recs[i].text) != streets.word(called[lid])}:
                    asked[lid, text] = roads[lid] + (text, [])
                    leaves[lid, text] = gone
            report["records_left"] = len({i for gone in leaves.values() for i in gone})
        if exact:                       # houses without a road of their street: the road beside them has its name as well
            named = collections.defaultdict(dict)
            for key, (_, _, name, had) in asked.items():
                for word in ([streets.word(name)] if name else []) + [streets.word(old_recs[i].text) for i in had if streets.is_street(i)]:
                    named[word][key if key in roads else key[0]] = None
            beside = street_records.roads_by_houses(houses, roads, named, streets.word, minor)
            asked.update({(lid, street): roads[lid] + (street, []) for lid, some in beside.items() for street in some})
            report["roads_by_houses"] = sum(map(len, beside.values()))
        link_names, additions = streets.assign(asked, exact, houses, leaves)
        for key in [k for k in link_names if k not in roads]:       # (road, street): one more name of the road
            link_names[key[0]] += [n for n in link_names.pop(key) if n not in link_names[key[0]]]
        report["streets_given"] = dict(streets.counts)
    else:
        mmi, old_recs, link_names, additions, leaves = None, [], {lid: [] for lid in nt.link_info}, [], {}
    first_new = len(old_recs)

    # house numbers: old link -> the new links on it that carry the street, else the
    # nearest new link that carries it, else the nearest link
    street_links = collections.defaultdict(list)
    for lid, names in link_names.items():
        for nid in names:
            street_links[nid].append(lid)

    moved = {}                          # (record, its group) -> a road that left the record and has the group's links
    split = {i for gone in leaves.values() for i in gone}       # the records that a part of them left
    text_of = lambda n: (old_recs[n] if n < first_new else additions[n - first_new]).text

    def chain_fn(name, gi, chain):
        out, along = [], 0
        for b, w in chain:
            ro = old_vo[b] + 2 * w if b is not None and b < len(old_vo) else None
            if region is not None and ro in old_xy and not region(old_xy[ro]):
                continue                # the other half's link
            gone = next((lid for lid in new_from_old.get(ro, ()) if name in leaves.get(lid, ())), None)
            if gone is not None:
                moved.setdefault((name, gi), gone)
                continue
            new = [lid for lid in new_from_old.get(ro, ()) if name in link_names[lid]]
            if not new and ro in old_xy:
                lid = nearest_link(*old_xy[ro], street_links.get(name))
                if street_records.metres_off(roads[lid], old_xy[ro]) > street_records.JOIN_M:
                    lid = nearest_link(*old_xy[ro])         # the record's other street, in the next village
                    if name in split and name not in link_names[lid] and any(
                            text_of(n) == text_of(name) for n in link_names[lid]):
                        moved.setdefault((name, gi), lid)   # that left the record: this road has the one it has now
                        continue
                if name not in link_names[lid]:
                    # a street with no road of its own (steps, footpaths): its numbers go
                    # to the nearest road, which carries the street's name as well
                    link_names[lid].append(name)
                    street_links[name].append(lid)
                new = [lid]
            for lid in new:
                l = nt.tile.links[lid]
                (ax, ay), (bx, by) = pts[l.a], pts[l.b]
                ox_, oy_ = old_dir.get(ro, (0, 0))
                along += 1 if (bx - ax) * ox_ * 1.25 + (by - ay) * oy_ >= 0 else -1
                bi, nw = link_of[lid]
                if (bi, nw) not in out:
                    out.append((bi, nw))
        return out, along < 0
    new_hn, alias = None, {}
    if hn is None:
        # a tile without house numbers (the disc has some, CZ01 for one) stays without:
        # a section of its own is not written, OSM's numbers are left out of the tile
        report.update(osm_house_numbers=0, house_numbers_added=0, house_numbers_unplaced=0,
                      house_numbers_no_section=True)
    else:
        unreadable = []
        new_hn = xac_refs.rebuild_house_numbers(hn, chain_fn, unreadable)
        report["house_numbers_unreadable"] = len(unreadable)
        new_hn = xac_refs.extend_house_numbers(new_hn, len(additions))

        # house numbers from OSM, each on the nearest road with the street's name, whichever
        # record of that name the road has; the disc's groups come after them, and only
        # where they have a number more (``ohn.renew``). A record can hold two streets (on
        # the disc one name in two villages of a town): each has its own numbers
        from .core import Section
        from .housenumbers import HouseNumberDecoder
        piece = {(nid, lid): k for nid, lids in street_links.items() for k, street in enumerate(
            street_records.pieces({lid: roads[lid] for lid in lids})) for lid in street}
        along, where = {}, collections.defaultdict(dict)        # where the houses are along their links
        placed, unplaced = ohn.place(houses, pts, {lid: (l.a, l.b) for lid, l in nt.tile.links.items()},
                                     street_links, streets.ids, piece, along)
        have = HouseNumberDecoder.decode(new_hn, Section("HAUSNUMMERN", 0, len(new_hn), 5, 0))["streets"]
        lid_at = {ref: lid for lid, ref in link_of.items()}

        def there(nid, lid):            # the numbers of the record on the street of this road
            k = piece.get((nid, lid))
            return ohn.covered(g for g in have.get(nid, ()) if k is None or not g.chain
                               or any(piece.get((nid, lid_at.get(ref)), k) == k for ref in g.chain))
        # a street that shares another's record (an alias) has its numbers there
        alias = name_order.house_aliases(new_hn)
        merged = {}
        for (nid, lid), sides_ in placed.items():
            slot = merged.setdefault((alias.get(nid, nid), lid), {"L": set(), "R": set()})
            slot["L"] |= sides_["L"]
            slot["R"] |= sides_["R"]
            where[alias.get(nid, nid), lid].update(along[nid, lid])
        if moved:                       # the disc's numbers that OSM lacks, in the record the street has now
            was = HouseNumberDecoder.decode(hn, Section("HAUSNUMMERN", 0, len(hn), 5, 0))["streets"]
            known = collections.defaultdict(set)
            for (nid, _), sides_ in merged.items():
                known[nid] |= sides_["L"] | sides_["R"]
            for (name, gi), lid in moved.items():
                nid = next((n for n in link_names[lid] if n != name and text_of(n) == old_recs[name].text), None)
                if nid is not None:
                    slot = merged.setdefault((nid, lid), {"L": set(), "R": set()})
                    for side, numbers in (("L", was[name][gi].left.numbers()), ("R", was[name][gi].right.numbers())):
                        slot[side] |= set(numbers or ()) - known[nid]
        per_street, given = collections.defaultdict(list), collections.defaultdict(set)
        added = 0
        for (nid, lid), sides_ in merged.items():
            both = sides_["L"] | sides_["R"]
            per_street[nid].append((sides_["L"], sides_["R"], link_of[lid], where.get((nid, lid)), distance_m(*roads[lid])))
            given[nid, piece.get((nid, lid))] |= both
            added += len(both - there(nid, lid))

        def now(nid, chain):            # the numbers of OSM on the street, or streets, of these links
            return set().union(*(given.get((nid, k), ()) for k in {piece.get((nid, lid_at.get(ref))) for ref in chain} | {None}))
        new_hn, dropped = ohn.renew(new_hn, per_street, now)
        report.update(osm_house_numbers=sum(len(s["L"]) + len(s["R"]) for s in placed.values()),
                      house_numbers_added=added, house_numbers_unplaced=unplaced, house_number_groups_replaced=dropped)

    # POIs: a half keeps those in its area
    po_sec = next((s for s in old_secs if s.name == "LOCAL POIS"), None)
    po = disc.read(m1.offset + po_sec.offset, po_sec.size) if po_sec else None
    pois = PoiDecoder.decode(po[20:]) if po_sec else []
    poi_keep = [i for i, p in enumerate(pois) if region is None or region((p["x"], p["y"]))]

    # every name in search order: renumber names, tags, parents, search trees, the
    # auxiliary table, house-number records, links and POI cities (name_order). A half
    # keeps the names it uses (roads, house numbers, its POIs' cities) and what they need.
    all_recs = old_recs + additions
    kept = None
    if half:
        used = {nid for names in link_names.values() for nid in names} | {pois[i]["cityNameID"] for i in poi_keep}
        numbered = name_order.house_numbered(new_hn) - set(alias) if new_hn is not None else set()
        kept = name_order.with_dependants(all_recs, used | numbered, {a: t for a, t in alias.items() if t in numbered})
    perm = name_order.order(all_recs, kept)
    recs = name_order.renumber(all_recs, perm)
    report["names"] = {"old": {i: perm[i] for i in range(first_new) if perm[i] is not None},
                       "new": {(r.text, r.parent & name_order.NO_PARENT): perm[first_new + k]
                               for k, r in enumerate(additions) if perm[first_new + k] is not None}}
    report["names_left_out"], report["pois_left_out"] = len(all_recs) - len(recs), len(pois) - len(poi_keep)
    tile_number = unpack_from(">H", old1[0][1], 76)[0]
    by_block = collections.defaultdict(lambda: collections.defaultdict(list))
    for lid, names in link_names.items():
        for nid in names:
            bi, off = link_ref(lid)
            by_block[bi][perm[nid]].append(off)
    report["named_links"] = sum(1 for v in link_names.values() if v)

    def record_of(lid):                 # the record that a road has for its name in OSM, -1 without one
        name = (nt.link_info[lid]["tags"] or {}).get("name")
        return next((n for n in link_names[lid] if (n >= first_new or streets.is_street(n))
                     and streets.word(text_of(n)) == streets.word(name)), -1) if name and named_tile else -1
    # of each of ``report["roads"]``, for destination entry (``lit_places``): the unit looks for a
    # crossing on the links of one record, the nearest to where the street is entered
    report["records"] = array("i", map(record_of, in_order))
    report["new_names"] = len(additions)
    # each name's trailer: the blocks that hold its links, as on the original (the
    # firmware's street iterator searches only these blocks; docs/SNAPPING.md)
    blocks_of = collections.defaultdict(set)
    for bi, names in by_block.items():
        for nid, offs in names.items():
            if offs:
                blocks_of[nid].add(bi)
    recs = name_order.with_trailers(recs, blocks_of)
    if new_hn is not None:
        new_hn = name_order.reorder_house_numbers(new_hn, perm)
    new_ze = new_mmi = None
    if named_tile:
        new_ze = _frame("ZE-NAMEN", xac_refs.rebuild_names(name_order.write_names(ze[20:], recs), by_block))
        tied, crossing = streets.meeting(link_names, {lid: (l.a, l.b) for lid, l in nt.tile.links.items()}, [r.text for r in all_recs])
        recs = name_order.with_street_bits(recs, name_order.catalog(ze[20:]), name_order.house_numbered(new_hn) if new_hn is not None else (),
                                           {perm[i] for i in crossing})
        new_mmi = _frame("ZE-NAMEN-MMI", name_order.write_mmi(mmi[20:], recs, name_order.catalog(ze[20:]), perm,
                                                              tile_number, [(perm[i], perm[j]) for i, j in tied]))

    # POIs: nearest of the new links on the old one, else the nearest link; then the table
    # with the POIs that stay, its search trees under the places' new IDs (poi_table)
    def poi_fn(i, k, block, off):
        ro = old_vo[block] + off if block < len(old_vo) else None
        p = pois[i]
        if region is not None and not region((p["x"], p["y"])):
            return None if k == 0 else (0, 0)       # the other half's POI: left out below
        lid = nearest_link(p["x"], p["y"], new_from_old.get(ro) or None)
        return link_ref(lid)
    new_po = None
    if poi_keep:                        # a tile without POIs has no section (as 68 tiles of the disc)
        demand(named_tile, "%s has POIs but no street names" % tile)
        from . import poi_table
        new_po = xac_refs.rebuild_pois(po[20:], poi_fn, lambda c: perm[c] or 0)
        classes = name_order.catalog(ze[20:])
        new_po = _frame("LOCAL POIS", poi_table.select(new_po, poi_keep, name_order.place_above(recs, classes),
                                                       root=lambda r: perm[r]))

    # assemble level 1
    sections = []
    for name, data in old1:
        if name == "VEKTORBLOCK":
            if not any(n == "VEKTORBLOCK" for n, _ in sections):
                sections += [("VEKTORBLOCK", _frame("VEKTORBLOCK", p)) for p in payloads]
        elif name == "ZE-NAMEN":
            sections.append((name, new_ze))
        elif name == "ZE-NAMEN-MMI":
            sections.append((name, new_mmi))
        elif name == "HAUSNUMMERN":
            sections.append((name, new_hn))
        elif name == "LOCAL POIS":
            if new_po is not None:
                sections.append((name, new_po))
        else:
            sections.append((name, data))
    _, layout = _assemble(sections)
    header = bytearray(_patch_header(old1[0][1], payloads, layout, cuts, subs))
    pack_into(">I", header, 144, len(recs))
    if new_hn is not None:
        pack_into(">I", header, 148, unpack_from(">I", new_hn, 36)[0])     # mirrors HAUSNUMMERN +36
    pack_into(">I", header, 152, len(poi_keep))
    sections[0] = ("XAC HEADER", bytes(header))
    new1, layout1 = _assemble(sections)

    # level 2
    old2 = _sections_of(disc, m2)
    g2 = GeometryDecoder.decode(disc, m2)
    old_vec2 = [d for n, d in old2 if n == "VEKTORBLOCK"]
    offs = [o for n, o, s in layout1 if n == "VEKTORBLOCK"]
    back = _read_back_at(payloads, dictionary, offs)
    address_of = {lid: offs[bi] + 2 * w for lid, (bi, w) in link_of.items()}
    lay2 = {}
    wanted = getattr(nt, "tails", ())    # (old border node, level) that needs a tail though it has the slot

    def new_tails(level):               # border nodes that exist at a level by build_group's mark
        return {n: tail for n, tail in nt.tile.border.items() if len(tail) == 9 and (
            _has_slot(tail, level) if n in nt.new_border else _placeholder(tail, level) or (n, level) in wanted)}
    tails2 = new_tails(2)
    if old_vec2:
        level2 = level2_tile(nt.tile, runs, graph, tables, (g2, old_vec2[0][20:]), dictionary,
                             headers=[v[20:76] for v in old_vec2],
                             spare=[i for i in spare or () if i not in banding["added"]], layout=lay2,
                             region=region, new_tails=tails2, shrink=bool(half))
    else:
        # the disc's own tile is without level 2 (19 tiles with level 1: DE4W in Germany's
        # build, FI1X, NO1V…): the new one stays so, its member as the disc has it. A level
        # where the disc has none (its blocks, its row, its references) is not made.
        demand(not runs and not tails2, "%s has no level 2 on the disc, and its new roads have one "
               "(%d runs, %d crossings): a level is not made where the disc has none" % (tile, len(runs), len(tails2)))
        level2 = None
    # a half of a split tile can have nothing at level 2 (no road of the level on its side
    # and no crossing of the parent's): it is written as the disc's 44 tiles without
    # level 2 are (docs/TILES.md "A half without level 2")
    empty2 = level2 is None
    demand(not empty2 or ((bool(half) or not old_vec2) and not tails2),
           "%s has no road and no crossing at level 2: only the half of a split tile is written without level 2" % tile)
    pays2, addr2, nodes2, links2 = ([], {}, {}, {}) if empty2 else level2
    lay2.setdefault("added", [])
    report["extra_blocks"] = {k: v for k, v in (((number, 1), banding["added"]), ((number, 2), lay2["added"])) if v}
    lists = ((ends[2], ends[5]), [unpack_from(">4i", p, 4) for p in payloads])
    if empty2:
        refs = None
        new2, layout2 = empty_level2(old2[0][1], empty_level2_names(disc, table))
    else:
        refs = encode_references(runs, addr2, back, offs, address_of, *lists)
        records = unpack_from(">I", refs, 36)[0]
        sections2 = []
        for name, data in old2:
            if name == "VEKTORBLOCK":
                if not any(n == "VEKTORBLOCK" for n, _ in sections2):
                    sections2 += [(name, _frame("VEKTORBLOCK", p)) for p in pays2]
            elif name == "LAYER 1 VERWEISE":
                sections2.append((name, refs))
            else:
                sections2.append((name, data))
        _, layout2 = _assemble(sections2)
        sections2[0] = ("XAC HEADER", _patch_header(old2[0][1], pays2, layout2, refs_records=records))
        new2, layout2 = _assemble(sections2)
    out = {m1.name: new1, m2.name: new2}

    # neighbours' border tails: old border node addresses -> new ones, at both levels
    ids1, ids2 = block_ids(disc, m1), block_ids(disc, m2)
    new_ids1, new_ids2 = (ids1 + banding["added"])[:len(payloads)], (ids2 + lay2["added"])[:len(pays2)]
    src1, src2 = takes.get(1, ids1), takes.get(2, ids2)     # whose border slots follow the nodes
    # where each new border node is a border node (has a tail): at level 1, and at a higher
    # level only where it is marked as one (the halves of a split tile); elsewhere the road's
    # end may be a plain node of the level, and the long-distance levels keep the old crossings
    border_at = {key: {1: node_of[n], 2: addr2.get(("N", n)) if n in tails2 else None} for n, key in nt.new_border.items()}
    # ... and the old border nodes, for those that gain a level (their pair's slots are
    # written like a new pair's then): at a level where the node has a tail
    old_at = {n: {1: node_of[n]} for n in nt.old_of_border if n in node_of}
    for n, at in old_at.items():
        if not empty2 and isinstance(addr2.get(("N", n)), tuple) and nodes2[n].tail:
            at[2] = addr2[("N", n)]
    remap1 = {("N", (old_vo.index(old.points[old.points.index(p)].sectionOffset), (key - p.sectionOffset) // 2)):
              node_of[n] for n, key in nt.old_of_border.items()
              for p in [next(q for q in old.points if q.recordOffset == key)]}
    vo2 = [s.offset for s in disc.inspect(m2).sections if s.name == "VEKTORBLOCK"]
    remap2 = {} if empty2 else {("N", (vo2.index(p.sectionOffset), (p.recordOffset - p.sectionOffset) // 2)): v
                                for p, v in _by_place(g2.points, addr2, nodes2)}
    report["border_level1"], report["border_level2"] = len(remap1), len(remap2)

    # levels 3 and 4: the tile's units in the region containers, built like level 2
    higher = []                         # (block ids, border remap) per level
    emptied = {}                        # level -> its unit, where the new tile has nothing
    for level, unit in sorted(units.items()):
        old_raw = unit["block"][20:]
        old_dec = GeometryDecoder.block(old_raw, section_offset=0)
        _, lruns, _, lgraph = selection[level]
        tails = new_tails(level)
        built = level2_tile(nt.tile, lruns, lgraph, tables, (old_dec, old_raw), dictionary,
                            region=region, new_tails=tails)
        if built is None:
            # nothing of this level on the tile's side (the half of a split tile, when the
            # through routes and the parent's crossings are all in the other half): the
            # tile has no unit at the level, as the disc's tiles without one (NL14, NL18)
            emptied[level] = unit
            continue
        (pay,), laddr, lnodes, _ = built
        for n, key in nt.new_border.items():
            border_at[key][level] = laddr.get(("N", n)) if n in tails else None
        for n, at in old_at.items():
            if isinstance(laddr.get(("N", n)), tuple) and lnodes[n].tail:
                at[level] = laddr[("N", n)]
        unit["new"] = _frame("VEKTORBLOCK", pay)
        unit["refs"] = encode_references(lruns, laddr, back, offs, address_of, *lists)
        unit["box"] = unpack_from(">4i", pay, 4)
        remap = {("N", (0, (q.recordOffset - q.sectionOffset) // 2)): v
                 for q, v in _by_place(old_dec.points, laddr, lnodes)}
        higher.append((takes.get(level, [unit["id"]]), remap, [unit["id"]]))
        report["border_level%d" % level] = len(remap)
    for level in emptied:
        del units[level]
    report["levels_emptied"] = sorted(emptied) if not empty2 else [2] + sorted(emptied)
    # where the new border nodes are at each level, and each level's blocks (build_group
    # fills their slots when both tiles are laid out)
    report["new_border"] = {key: {lv: v for lv, v in at.items() if isinstance(v, tuple)} for key, at in border_at.items()}
    report["new_border"].update((("old", n), at) for n, at in old_at.items())
    report["level_ids"] = {1: new_ids1, 2: new_ids2}
    report["level_ids"].update({lv: [u["id"]] for lv, u in units.items()})
    report["unit_containers"] = {lv: u["b"] for lv, u in units.items()}

    def global_pois(disc) -> dict:
        """{``.poi`` member: {section offset: {reference number: (global block, byte
        offset)}}}: the global POIs that point into the tile, at the nearest new link."""
        found = {}
        for m in disc.members:
            if not m.name.endswith(".poi"):
                continue
            for s in disc.inspect(m).sections:
                if s.name != "GLOBAL POIS":
                    continue
                gp = PoiDecoder.decode(disc.read(m.offset + s.offset + 20, s.size - 20), global_references=True)
                changes = {}
                k = 0
                for p in gp:
                    for r in [p] + list((p["referenceExtension"] or {}).get("references", [])):
                        if r["linkPrefix"] in src1 and (region is None or region((p["x"], p["y"]))):
                            bi, off = link_ref(nearest_link(p["x"], p["y"]))
                            changes[k] = (new_ids1[bi], off)
                        k += 1
                if changes:
                    found.setdefault(m.name, {})[s.offset] = changes
        return found

    # what the tile's layout changes in the members of others (``_shared``)
    state = {"m1": m1.name, "m2": m2.name, "half": bool(half), "number": number, "perm": perm,
             "remaps": [(src1, remap1, new_ids1), (src2, remap2, new_ids2)] + higher,
             "units": units, "emptied": emptied, "header1": old1[0][1], "new1": new1, "layout1": layout1,
             "new2": new2, "layout2": layout2, "refs": refs, "empty2": empty2, "empty_row_tail": table.empty_row_tail}
    if own_only:
        state["neighbours"] = [m.name for m in neighbours(disc, m1, [i for ids, _, _ in state["remaps"] for i in ids])]
        state["pois"] = global_pois(disc)
        return out, state
    return _shared(disc, state, out, report, global_pois(disc))


def _follow(disc, m, state: dict, report: dict, names=None) -> Optional[bytes]:
    """A member that names a tile laid out anew (``state``, from ``build``), with its
    border slots at the tile's new node addresses and its street links at the tile's new
    name IDs; None when nothing in it changes. ``names(at, payload)``: whether the vector
    block at ``at`` on the disc names any of the tile's old blocks, ``payload()`` giving
    its bytes if they are needed for that (None: every block is read)."""
    from . import name_order, xac_refs
    from .xac_relayout import _rebuild
    rep = {}
    for s in disc.inspect(m).sections:
        if s.name == "VEKTORBLOCK":
            at = m.offset + s.offset
            if names is not None and not names(at, lambda: disc.read(at + 20, s.size - 20)):
                continue
            raw = disc.read(at, s.size)
            new = raw[20:]
            for ids, remap, new_ids in state["remaps"]:
                new = xac_refs.remap_border_tails(new, ids, remap, new_ids)
            if new != raw[20:]:
                rep[s.offset] = raw[:20] + new
        elif s.name == "ZE-NAMEN-MMI" and not state["half"]:
            # the same street in our tile, by our (renumbered) name ID (for the halves
            # of a split tile, tile_split.link_streets does it once both are built)
            raw = disc.read(m.offset + s.offset, s.size)
            new = name_order.remap_neighbour_mmi(raw[20:], state["number"], state["perm"])
            if new != raw[20:]:
                rep[s.offset] = raw[:20] + new
                report["neighbour_name_refs"] = report.get("neighbour_name_refs", 0) + 1
    return _rebuild(disc, m, rep) if rep else None


def _shared(disc, state: dict, out: dict, report: dict, pois: dict, named=None, names=None) -> dict:
    """The second part of ``build``: what a tile's layout changes outside its own two
    members. ``state``: what ``build`` knows of the tile by then; ``out``: its new members,
    which the other members changed here join (the result). ``disc`` is the disc as the
    tiles laid out before have left it.

    * the members whose border slots name the tile (``xac_relayout.neighbours``, or
      ``named`` when the caller knows them) follow its nodes and names (``_follow``);
    * the global POIs that point into it (``pois``, from ``build``) take their new links;
    * its level-3/4 units go into their containers, its rows into ``ED722.xah``."""
    from . import xac_refs
    from .xac_relayout import _rebuild, neighbours
    members = {m.name: m for m in disc.members}
    number, units, emptied = state["number"], state["units"], state["emptied"]
    if named is None:
        named = neighbours(disc, members[state["m1"]], [i for ids, _, _ in state["remaps"] for i in ids])
    for m in named:
        new = _follow(disc, m, state, report, names)
        if new is not None:
            out[m.name] = new

    # global POIs pointing into the tile: nearest new link (same widths)
    for name, sections in pois.items():
        m = members[name]
        for offset, changes in sections.items():
            raw = disc.read(m.offset + offset, unpack_from(">I", disc.read(m.offset + offset + 16, 4))[0] + 20)
            demand(raw[:11] == b"GLOBAL POIS", "The global POIs are not where they were")
            payload = raw[20:]
            # a reference whose new offset needs a wider field widens it (the
            # section grows: it is the member's only one)
            new = xac_refs.rewrite_global_pois(payload, changes)
            report["global_pois_widened"] = report.get("global_pois_widened", 0) + (len(new) != len(payload))
            out[m.name] = _rebuild(disc, m, {offset: raw[:16] + pack(">I", len(new)) + new})

    # the level-3/4 containers: our unit, after the neighbours' units in them were patched
    for level, unit in units.items():
        for name in unit["b"]:
            raw = out.get(name) or disc.read(members[name].offset, members[name].size)
            out[name] = replace_unit(raw, number, True, unit["new"])
        v = members[unit["v"]]
        out[v.name] = replace_unit(disc.read(v.offset, v.size), number, False, unit["refs"])

    for level, unit in emptied.items():
        for name in unit["b"] + [unit["v"]]:
            raw = out.get(name) or disc.read(members[name].offset, members[name].size)
            out[name] = empty_unit(raw, number, name.endswith(".b"))

    # ED722.xah: the tile row and the level rows
    xah = _patch_xah(disc, members["ED722.xah"], state["header1"], state["new1"], state["layout1"], state["new2"],
                     state["layout2"], state["refs"])
    xah = _patch_xah_units(disc, members["ED722.xah"], xah, number, units)
    out["ED722.xah"] = _empty_xah_rows(xah, number, ([2] if state["empty2"] else []) + sorted(emptied), state["empty_row_tail"])
    return out


def numbers_in_turn(tiles: list, spare: list, took: dict) -> tuple:
    """({tile: the extra block numbers it takes one after another}, the tile that stops
    the build or None), from what each took when it was given all the spare numbers
    (``took[t]``; None: too much data even so).

    One after another, a tile is given the spare numbers that the tiles before it left
    and takes the first of them that it needs: at level 1, then at level 2. How many it
    needs follows from its data alone (``xac_tile.build_blocks``: the count is not a
    matter of the numbers, only whether there are enough), so each tile takes as many
    as it took here, from where the tiles before it ended. The build stops at the first
    tile that has too much data or finds fewer numbers left than it needs."""
    left, out = list(spare), {}
    for t in tiles:
        if took[t] is None or len(took[t]) > len(left):
            return out, t
        out[t], left = left[:len(took[t])], left[len(took[t]):]
    return out, None


def with_numbers(laid: tuple, numbers: dict) -> tuple:
    """A tile's layout (its own members, state, report from ``build(..., own_only=True)``)
    with its extra block numbers exchanged: ``numbers`` {the number it took: the number
    it has}. The values are changed in place; the result is the three again.

    A tile laid out from the disc as it was holds a number it took in the header of that
    block, in ``state`` where the members of others are given its blocks (the block
    numbers of each level in ``remaps``, the global POIs' blocks) and in its report;
    border tails that name such a block are looked for too (in its own blocks and in its
    units of levels 3 and 4). Everything else addresses a block by its place among the
    tile's blocks or in the member, which is why the final renumbering
    (``subset.patch_tile``) changes no more than this in a tile either."""
    from .subset import _sections_of as sections
    own, state, rep = laid
    numbers = {a: b for a, b in numbers.items() if a != b}
    if not numbers:
        return laid

    def block(payload: bytes) -> bytes:
        out = bytearray(payload)
        for at in (32, 34):             # the block's number, its level's first
            i = unpack_from(">H", payload, at)[0]
            if i in numbers:
                pack_into(">H", out, at, numbers[i])
        for at, tail in xv.border_tails(payload):
            new = list(tail)
            for k in range(4):
                if tail[1 + 2 * k] in numbers:
                    new[1 + 2 * k] = numbers[tail[1 + 2 * k]]
            if new != list(tail):
                pack_into(">9H", out, at, *new)
        return bytes(out)

    def ids(numbered: list) -> list:
        return [numbers.get(i, i) for i in numbered]
    for name, data in list(own.items()):
        out = bytearray(data)
        for section, at, size in sections(data):
            if section == "VEKTORBLOCK":
                out[at + 20:at + size] = block(data[at + 20:at + size])
        own[name] = bytes(out)
    state["new1"], state["new2"] = own[state["m1"]], own[state["m2"]]
    state["remaps"] = [(src, remap, ids(new_ids)) for src, remap, new_ids in state["remaps"]]
    for unit in state["units"].values():
        unit["new"] = unit["new"][:20] + block(unit["new"][20:])
    state["pois"] = {member: {at: {k: (numbers.get(b, b), offset) for k, (b, offset) in changes.items()}
                              for at, changes in found.items()} for member, found in state["pois"].items()}
    rep["blocks_added"] = ids(rep["blocks_added"])
    rep["extra_blocks"] = {key: ids(v) for key, v in rep["extra_blocks"].items()}
    rep["level_ids"] = {lv: ids(v) for lv, v in rep["level_ids"].items()}
    return own, state, rep


def _merge_layouts(disc, tiles: list, laid: dict, done=None) -> dict:
    """The new members of a group of tiles that were each laid out from the disc as it
    was (``laid[t]``: (its own members, state, report) from ``build(..., own_only=True)``),
    as laying them out one after another in the order of ``tiles`` gives them: byte for
    byte what the serial loop of ``build_group`` returns, which stays as the reference.

    One after another, a tile's layout does two things with the tiles around it. It
    reads its own old members as the tiles before it left them: the border slots that
    name their nodes and the street links that name their streets have their new values.
    And it writes into the members of others (``_shared``). The values a tile reads so
    are carried into its new members as they are, slot for slot, so here they are set
    afterwards: a tile's new members wait (``ahead``) and follow each earlier tile as its
    old ones would have (``_follow``), its level-3/4 units too, until its turn comes.
    Everything else is ``_shared`` in the tiles' order on the disc as the tiles so far
    have left it (``live``), with the members to look at from the scan each tile's
    layout made of the disc as it was: of those, one that a tile before has laid out
    anew counts only if it still names this tile, as ``xac_relayout.neighbours`` would
    find on the changed disc. ``done(tile)`` after each.

    ``laid[t]`` may be a function that gives the three (a file of the build cache read
    then): a tile's state is in memory only while its turn lasts; what waits of the tiles
    still to come is their members and units as bytes."""
    import hashlib
    from . import xac_refs
    from .xac_relayout import Live, _sections, beside

    def get(t):
        return laid[t]() if callable(laid[t]) else laid[t]
    live, ahead = Live(disc), Live(disc)
    waiting = {}                        # the own members of the tiles still to come, as they stand
    pending = {}                        # (tile, level) -> its new level-3/4 unit, as it stands
    for t in tiles:
        own, state, _ = get(t)
        for name, data in own.items():
            demand(name not in waiting, "Two tiles with the member %s" % name)
            waiting[name] = data
            ahead.put(name, data)
        for lv, unit in state["units"].items():
            pending[(t, lv)] = unit["new"]
        del own, state
    seen = {}                           # digest of a vector block -> the blocks its border tails name

    def named_by(payload) -> frozenset:
        key = hashlib.blake2b(payload, digest_size=16).digest()
        if key not in seen:
            seen[key] = frozenset(tail[1 + 2 * k] for _, tail in xv.border_tails(payload) for k in range(4))
        return seen[key]
    # ... and by where a block is in ``live``: the bytes at a place never change there (a
    # member put anew gets a new place), so a block is read and hashed once, not for
    # every tile that asks (most of Germany's 16 minutes here were that, Dec 18)
    at_names = {}

    def names_at(at: int, payload) -> frozenset:
        found = at_names.get(at)
        if found is None:
            found = at_names[at] = named_by(payload())
        return found

    def names_any(m, wanted: set) -> bool:
        """``xac_relayout.names_blocks`` of a member of ``live``."""
        view = live.view
        for s in _sections(view, m):
            if s.name == "VEKTORBLOCK":
                at = m.offset + s.offset
                if not wanted.isdisjoint(names_at(at, lambda: view.read(at + 20, s.size - 20))):
                    return True
        return False
    units = {key: named_by(unit[20:]) for key, unit in pending.items()}
    out = {}
    for t in tiles:
        own, state, rep = get(t)
        wanted = {i for ids, _, _ in state["remaps"] for i in ids}
        new = {name: waiting.pop(name) for name in own}
        for lv in state["units"]:
            del units[(t, lv)]
            state["units"][lv]["new"] = pending.pop((t, lv))
        box = unpack_from(">4i", live.view.read(live.member(state["m1"]).offset, 100), 84)
        named = []
        for name in state["neighbours"]:
            if name in new:
                # its own level 2 as it was: found by the scan when an unused slot of its
                # border tails reads as one of the tile's blocks (a slot left at zero and
                # the tile that holds block 0: a piece of Germany's first tile, Dec 17).
                # One after another it is looked at as any member is, and nothing in it
                # changes: the tile's new member stays
                demand(_follow(live.view, live.member(name), state, {}) is None,
                       "%s as it was follows its own tile's new layout" % name)
                continue
            if name in waiting:         # of a tile still to come: its new member follows, as its old one would have
                changed = _follow(ahead.view, ahead.member(name), state, rep)
                if changed is not None:
                    waiting[name] = changed
                    ahead.put(name, changed)
            elif name.endswith(".b"):
                named.append(live.member(name))
            else:
                m = live.member(name)
                if beside(box, unpack_from(">4i", live.view.read(m.offset, 100), 84)) and names_any(m, wanted):
                    named.append(m)
        for (u, lv), ids in units.items():      # ... and the units of the tiles still to come
            if wanted.isdisjoint(ids):
                continue
            payload = pending[(u, lv)][20:]
            for src, remap, new_ids in state["remaps"]:
                payload = xac_refs.remap_border_tails(payload, src, remap, new_ids)
            pending[(u, lv)] = pending[(u, lv)][:20] + payload
            units[(u, lv)] = named_by(payload)
        _shared(live.view, state, new, rep, state["pois"], named=named,
                names=lambda at, payload, wanted=wanted: not wanted.isdisjoint(names_at(at, payload)))
        out.update(new)
        for name, data in new.items():
            live.put(name, data)
        if done:
            done(t)
    return out


EMPTY2_SECTIONS = 2                     # XAC HEADER (framed) +140: the member's sections


def empty_level2(header: bytes, names: bytes) -> tuple:
    """(member bytes, layout) of a ``_2.xac`` without roads, as the disc's 44 tiles without
    level 2 have it (DE4W, FI1X, NO1V…; 308 bytes): the XAC HEADER and an empty ZF-NAMEN,
    no VEKTORBLOCK and no LAYER 1 VERWEISE. ``header``: the tile's own level-2 header
    (framed); it keeps the tile's code, number, region and block number (+108, the number
    after the tile's level-1 blocks once the disc is renumbered). The fields that differ
    from a header with blocks: the box (+84) is the empty box, no nodes (+100), no links
    (+104), no vector blocks (+112), first vector block at 0xFFFFFFFF (+116), size 0 (+120),
    two sections (+140; four with blocks), no level-1 references (+160)."""
    from .subset import EMPTY_BOX
    h = bytearray(header)
    h[84:100] = EMPTY_BOX
    pack_into(">2I", h, 100, 0, 0)
    pack_into(">3I", h, 112, 0, 0xFFFFFFFF, 0)
    pack_into(">I", h, 140, EMPTY2_SECTIONS)
    pack_into(">I", h, 160, 0)
    return _assemble([("XAC HEADER", bytes(h)), ("ZF-NAMEN", names)])


def empty_level2_names(disc, table) -> bytes:
    """The ZF-NAMEN section (framed) of a tile without level 2 on the disc (they are all the same)."""
    members = {m.name: m for m in disc.members}
    for (t, lv), (count, _) in sorted(table.rows.items()):
        name = "ED722_%s_2.xac" % table.codes[t]
        if lv == 2 and count == 0 and name in members:
            secs = _sections_of(disc, members[name])
            if [n for n, _ in secs] == ["XAC HEADER", "ZF-NAMEN"]:
                return secs[1][1]
    raise InvalidError("No tile without level 2 on the disc to copy an empty ZF-NAMEN from")


def empty_unit(raw: bytes, tile_number: int, b: bool) -> bytes:
    """A ``.b`` / ``.v`` container with the tile's unit in the form of a tile without roads
    at the level: after the smart header an empty ZF-NAMEN in ``.b`` (that of another
    empty unit of the container: they are all the same), nothing in ``.v``."""
    from .subset import empty_unit_names
    from .tile_add import _set_unit
    if not b:
        return _set_unit(raw, tile_number, False, b"", (0,))
    names = empty_unit_names(raw)
    return _set_unit(raw, tile_number, True, names, (0, len(names)))


def _empty_xah_rows(xah: bytes, tile_number: int, levels, empty_tail: bytes) -> bytes:
    """``ED722.xah`` with the tile's rows of ``levels`` as a level without blocks has them:
    the empty box, no block, the sizes of an empty unit. The block number stays until the
    disc is renumbered (``subset.patch_xah`` names the next one in sequence)."""
    from .subset import EMPTY_BOX, _sections_of as sections
    if not levels:
        return xah
    demand(len(empty_tail) == 24, "No row of a level without blocks to copy")
    out = bytearray(xah)
    at = {name: a for name, a, _ in sections(xah)}
    for level in levels:
        r = at["XAC-STRUKTUR L%d" % level] + 24 + 44 * tile_number
        out[r:r + 16] = EMPTY_BOX
        pack_into(">H", out, r + 16, 0)
        out[r + 20:r + 44] = empty_tail
    return bytes(out)


def _by_place(old_points, addresses: dict, nodes) -> list:
    """(old point, new address) for the new border nodes of a level: each to the old
    nodes at its place. Two or more nodes can share a place (a tile has two level-2
    nodes on one point in Czechia): equal counts pair in order, otherwise every old one
    goes to the first new one, so that no neighbour's slot keeps an old address."""
    old_at = collections.defaultdict(list)
    for p in old_points:
        old_at[(p.x, p.y)].append(p)
    new_at = collections.defaultdict(list)
    for nid, v in addresses.items():
        if nid[0] == "N" and isinstance(v, tuple) and nodes[nid[1]].tail:
            new_at[(nodes[nid[1]].x, nodes[nid[1]].y)].append(v)
    out = []
    for place, news in new_at.items():
        olds = sorted(old_at.get(place, ()), key=lambda p: (p.sectionOffset, p.recordOffset))
        news = sorted(news)
        out += zip(olds, news) if len(olds) == len(news) else [(p, news[0]) for p in olds]
    return out


def clear_dead_slots(disc, out: dict, tiles: list) -> dict:
    """Empty every border slot that names a node without links at its level, in the tiles
    built (``tiles``, names like ``ED722_CZ0A``; their members in ``out``) and in every
    tile their slots name. ``out`` is updated in place.

    On the original disc every set slot names a node that has links at that level. A
    build keeps the old crossings' tails while the roads behind them are new, so an old
    border node that the new network of a level does not reach stays at that level as a
    node without links, and the slots that lead to it are dead ends for the router
    (czechia-osm v5: 712, 191 and 68 such slots of levels 2, 3 and 4; docs/LONG-ROUTES.md).
    Emptying them is what the disc does where a crossing's road is not in a level. The
    nodes themselves stay (nothing names them any more), so no block is laid out again.

    Returns {"dead nodes": {level: count}, "cleared": {level: count}, "tiles": scanned}."""
    from .subset import tile_table, _sections_of as sections
    table = tile_table(disc, strict=False)
    number = {"ED722_" + c: i for i, c in enumerate(table.codes)}
    members = {m.name: m for m in disc.members}
    owner = {}
    for (t, lv), (count, first) in table.rows.items():
        for i in range(count):
            owner[first + i] = t
    data = {}

    def raw(name):
        if name not in data:
            data[name] = bytearray(out[name] if name in out else disc.read(members[name].offset, members[name].size))
        return data[name]

    def places(t):
        """(level, member, start, end) of each vector block payload of tile ``t``."""
        res = []
        for lv in (1, 2):
            name = "ED722_%s_%d.xac" % (table.codes[t], lv)
            if name in out or name in members:
                res += [(lv, name, at + 20, at + size) for n, at, size in sections(bytes(raw(name)))
                        if n == "VEKTORBLOCK"]
        for lv in (3, 4):
            for name in ["ED722_%d_%d.b" % (table.region[t], lv)] + (["ED722_4.b"] if lv == 4 else []):
                if name not in out and name not in members:
                    continue
                entry = unit_entry(raw(name), t, True)
                if entry is None:
                    continue
                _, off, size = entry
                if size > 20 + xv.HEADER_BYTES and raw(name)[off:off + 11] == b"VEKTORBLOCK":
                    res.append((lv, name, off + 20, off + size))
        return res

    dead, found, tails = set(), collections.defaultdict(set), {}
    group = [number[t] for t in tiles if t in number]
    scope, seen = list(group), set(group)
    for i, t in enumerate(scope):
        for place in places(t):
            lv, name, a, b = place
            p = bytes(raw(name)[a:b])
            bid = unpack_from(">H", p, 32)[0]
            nodes = xv.tailed_nodes(p)
            tails[place] = [tail for _, _, tail, _ in nodes]
            for addr, _, tail, linked in nodes:
                if not linked:
                    dead.add((bid, addr))
                    found[lv].add((bid, addr))          # level 4 is in two containers
                if i < len(group):              # the tiles the built ones lead to are scanned too
                    for k in range(4):
                        o = owner.get(tail[1 + 2 * k])
                        if o is not None and o not in seen and (tail[1 + 2 * k] or tail[2 + 2 * k] & 0x7FFF):
                            seen.add(o)
                            scope.append(o)
    cleared, changed = collections.Counter(), set()
    for place, ts in tails.items():
        if not any((tail[1 + 2 * k], tail[2 + 2 * k] & 0x7FFF) in dead for tail in ts for k in range(4)):
            continue
        lv, name, a, b = place
        new, c = xv.clear_slots(bytes(raw(name)[a:b]), dead)
        raw(name)[a:b] = new
        if name != "ED722_4.b":                 # its level-4 units repeat the regions'
            cleared.update(c)
        changed.add(name)
    for name in changed:
        out[name] = bytes(data[name])
    return {"dead nodes": {lv: len(v) for lv, v in found.items()}, "cleared": dict(cleared), "tiles": len(scope)}


def _slots_in_block(payload: bytes, changes: dict) -> bytes:
    """A VEKTORBLOCK payload with the tails of new border nodes written: ``changes`` maps
    a node's word address to {level: (global block number, byte offset) or None}; the
    four slots are set as given, a level without a peer as an empty slot. Same size."""
    origin = unpack_from(">2i", payload, 20)
    blk = xv.parse_block(payload)
    todo = dict(changes)
    word = (xv.FRAME_BYTES + xv.HEADER_BYTES) // 2
    for g in blk.groups:
        word += xv.GROUP_BYTES // 2
        for rn in g.nodes:
            slots = todo.pop(word, None)
            word += len(rn.words) + 1
            if slots is None:
                continue
            f = xv.node_fields(rn.words, origin)
            demand(len(f.tail) == 9, "Not a border node")
            tail = [0]
            for level in (1, 2, 3, 4):
                block, offset = slots.get(level) or (0, 0)
                demand(0 <= offset < 0x8000, "Border slot offset out of range")
                tail += [block, (0x8000 if level < 4 else 0) | offset]
            f.tail = tail
            rn.words = xv.node_words(f, origin)
    demand(not todo, "No node at a border slot address")
    new = xv.encode_block(blk)
    demand(len(new) == len(payload), "Border slots changed the block size")
    return new


def set_border_slots(member: bytes, changes: dict) -> bytes:
    """A tile member with the tails of new border nodes written: ``changes`` maps (block
    ordinal, word address of the node) to {level: (global block number, byte offset) of
    the same node in the neighbouring tile at that level}. Same size."""
    from .subset import _sections_of as sections
    out = bytearray(member)
    blocks = [(at, size) for name, at, size in sections(member) if name == "VEKTORBLOCK"]
    for bi in sorted({b for b, _ in changes}):
        at, size = blocks[bi]
        out[at + 20:at + size] = _slots_in_block(member[at + 20:at + size],
                                                 {w: v for (b, w), v in changes.items() if b == bi})
    return bytes(out)


CLIP_MARGIN = 0.1           # degrees around a tile's old roads: its part of the extract
CACHE_VERSION = 14          # bump when what the per-tile phases of build_group compute changes; 8: templates not learned from links far below a main road, 9: nor from links matched to an address building's outline, 10: a loose piece joined by its ways in the order of their ids (the same in every run), 11: a group's search with a link of no length right from both ends, equal routes by the links' order, 12: a loose piece joined in the order a set of its nodes' ids has, as before 10, the same in every run, 13: motorways and carriageways as OSM has them, no pair words from a few links of a kind, 14: no open road takes the word of a closed link
LAYOUT_VERSION = 26         # bump when build() changes (the layouts kept in the cache); 3: Cyrillic names (latin.py), 4: V19 punctuation only, 5: old border pairs can gain a level, 6: their marks survive the second read of the slots, 7: a tail for an old node that has the slot without a node of its own, 8: the roads in a file of their own (KeptRoads), 9: Lithuanian street names (lithuanian.py), 10: a street's record by its place (street_records.py), 11: what a street's record says of its numbers and crossings, 12: Lithuania: the street OSM has on a link of another name, 13: house numbers up to 300 m from their street, 14: Lithuania: the roads of a village without street names, 15: ferry lines, 16: the attribute words of levels 2-4 and the highest level in those of level 1, 17: a street's record by its houses: their town (Lithuania), no number twice, 18: a house's number on the link beside it before the disc's ranges, 19: Lithuania: the street of houses without a road of it on the road beside them, 20: house numbers in as few ranges as they can be, 21: the parts of one street of one town in one record, a plain number before one with a letter, 22: a part of a record leaves it when another has its house numbers, 23: and does not come back with the disc's numbers, 24: ranges of house numbers as they run along the link, 25: no more groups on a link than the disc has, 26: the record of each road, for destination entry
_JOB = {}                   # what build_group's worker processes read (inherited by fork)


def tile_box(disc, tile: str, margin: float = CLIP_MARGIN) -> tuple:
    """(lon min, lat min, lon max, lat max) of the tile's old roads, ``margin`` degrees
    wider: the part of an extract the tile is built from (``osm_pbf.split``). OSM roads
    the tile takes are near its old ones, and house numbers further than
    ``osm_house_numbers.MAX_M`` from a road are not used."""
    from .geometry import GeometryDecoder
    from .model import lonlat
    m = next(m for m in disc.members if m.name == tile + "_1.xac")
    g = GeometryDecoder.decode(disc, m)
    (x0, y0), (x1, y1) = (lonlat(min(p.x for p in g.points), min(p.y for p in g.points)),
                          lonlat(max(p.x for p in g.points), max(p.y for p in g.points)))
    return x0 - margin, y0 - margin, x1 + margin, y1 + margin


def write_clips(disc, tiles: list, osm, directory: str) -> dict:
    """{tile: file}: each tile's part of ``osm`` (``tile_box``, with the ways joined to
    its ways: ``osm_pbf.split``), pickled into ``directory`` for ``build_group(...,
    clips=…)``."""
    return write_box_clips({t: tile_box(disc, t) for t in tiles}, osm, directory)


def write_box_clips(boxes: dict, osm, directory: str) -> dict:
    """``write_clips`` with the tiles' boxes given: {tile: box}."""
    import pickle
    from .osm_pbf import split
    os.makedirs(directory, exist_ok=True)
    out = {}
    for t, part in split(osm, boxes, joined=True).items():
        out[t] = os.path.join(directory, "%s.osm.pkl" % t)
        with open(out[t] + ".new", "wb") as f:
            pickle.dump(part, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(out[t] + ".new", out[t])
    return out


def _run(fn, items: list, workers: int, weight=None, done=None, size=None, report=None) -> list:
    """[fn(item)] in item order; with ``workers`` > 1 in forked processes, the heaviest
    items (``weight``) first. A process does one item and ends, so its memory goes back.
    ``done(item, result)`` is called in this process as each item is finished (progress).
    Only as many run at once as the memory holds (``memory.run_forked``: ``size(item)``,
    what an item's memory grows with, default ``weight``); ``report``: a progress callable
    told when items are held back or stopped for memory."""
    from .memory import can_fork
    if workers <= 1 or len(items) <= 1 or not can_fork():
        out = []
        for x in items:
            out.append(fn(x))
            if done:
                done(x, out[-1])
        return out
    import gc
    from .memory import run_forked
    order = sorted(range(len(items)), key=lambda i: -(weight(items[i]) if weight else 0))
    gc.freeze()                         # the workers' collector leaves this process's objects alone
    try:
        return run_forked(fn, items, workers, order=order, done=done, size=size or weight,
                          initializer=_in_worker, report=report, budget=_budget_of(fn))
    finally:
        gc.unfreeze()


_BUDGETS: dict = {}                     # a kind of job -> what its jobs took so far in this process


def _budget_of(fn):
    """The memory estimate (``memory.Budget``) for the jobs of ``fn``, one for all the
    runs of a build: a tile's graph is made in the first round, again with the border
    nodes' roads agreed and again for the halves of every round of splits, and each run
    started on the first guess, its largest job alone until it ended (Poland: a dozen
    such starts, a minute or two each). None for a function without a name of its own."""
    from .memory import Budget
    key = (getattr(fn, "__module__", None), getattr(fn, "__qualname__", None))
    if None in key or "<lambda>" in key[1]:
        return None
    return _BUDGETS.setdefault(key, Budget())


def _in_worker():
    from . import higher_levels as hl
    hl.WORKERS = 1                      # a worker process cannot have workers of its own


def _osm_of(t):
    clips = _JOB["clips"]
    if clips is None:
        return _JOB["osm"]
    from .osm_pbf import load_part
    return load_part(clips[t])


def _stamp(*parts) -> str:
    import hashlib
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:16]


def _cached(name: str, make, directory: Optional[str] = None):
    """``make()``, kept in ``directory`` (default ``_JOB["cache"]``; None: no cache)
    under ``name``."""
    import pickle
    directory = directory or _JOB["cache"]
    if directory is None:
        return make()
    path = os.path.join(directory, name + ".pkl")
    if os.path.exists(path):
        used(path)
        with open(path, "rb") as f:
            return pickle.load(f)
    value = make()
    with open(path + ".%d" % os.getpid(), "wb") as f:
        pickle.dump(value, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(path + ".%d" % os.getpid(), path)
    return value


class KeptRoads:
    """A tile's built roads (``build``'s ``report["roads"]``) in a file of the build
    cache, read when they are iterated: a country's roads (GBs as objects) are in memory
    only where the map or destination entry works on them, not in the process that
    builds the disc."""

    def __init__(self, path: str, count: int = 0):
        self.path, self.count = path, count

    def keep(self, roads: list) -> int:
        """Write the roads; their number."""
        import pickle
        with open(self.path + ".%d" % os.getpid(), "wb") as f:
            pickle.dump(roads, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(self.path + ".%d" % os.getpid(), self.path)
        return len(roads)

    def touch(self) -> None:
        used(self.path)                 # a build reads it: not for ``prune_cache`` yet

    def __len__(self) -> int:
        return self.count

    def __iter__(self):
        import pickle
        used(self.path)
        with open(self.path, "rb") as f:
            return iter(pickle.load(f))

    def digest(self) -> bytes:
        """What names the roads' content (for ``osm_country.stage_key``)."""
        import hashlib
        h = hashlib.sha256()
        with open(self.path, "rb") as f:
            for piece in iter(lambda: f.read(1 << 20), b""):
                h.update(piece)
        return h.digest()


def used(path: str) -> None:
    """Mark a build-cache file as read now (its time of change is when a build last used
    it: ``osm_country.prune_cache`` removes the files no build uses any more)."""
    try:
        os.utime(path)
    except OSError:
        pass


def too_large(tiles: list, sizes: dict, spare: int, shrink=frozenset()) -> list:
    """[(tile, (bytes, blocks it may have))] for the tiles whose estimated band sizes
    (``sizes[t]``: (its blocks, [bytes of each band]) from ``build(..., sizes_only=True)``)
    do not fit, as the layout of ``tiles`` in this order would find them: each tile may take
    up to ``xac_tile.MAX_TILE_BLOCKS`` blocks from the ``spare`` ones that the tiles before
    it left; the tiles in ``shrink`` (halves of split tiles) use only the blocks they need."""
    out = []
    for t in tiles:
        k, bands = sizes[t]
        try:
            if t in shrink:
                k = min(k, max(1, sum(xac_tile.allot_blocks(bands, 0, xac_tile.MAX_TILE_BLOCKS))))
            room = max(0, min(spare, xac_tile.MAX_TILE_BLOCKS - k))
            spare -= max(0, sum(xac_tile.allot_blocks(bands, k, room)) - k)
        except xac_tile.TooMuchData:
            out.append((t, (sum(bands), min(xac_tile.MAX_TILE_BLOCKS, k + spare))))
    return out


def _tile_stamp(t) -> str:
    """What a tile's input depends on: the old tile, the extract's part, the options."""
    import hashlib
    disc, h = _JOB["disc"], _JOB["halves"].get(t)
    m = next(m for m in disc.members if m.name == t + "_1.xac")
    old = hashlib.sha1(disc.read(m.offset, m.size)).hexdigest()
    clips = _JOB["clips"]
    with open(clips[t], "rb") as f:
        part = hashlib.sha1(f.read()).hexdigest()
    sides = h and (h["parent"],) + h["sides"].stamp()
    lines = _JOB["ferries"].get(t)
    return _stamp(CACHE_VERSION, t, old, part, _JOB["include_key"], _JOB["simplify_m"], sides, sorted(_JOB["shared"][t]),
                  *([sorted(lines.ways.items()), sorted(lines.nodes.items())] if lines else []))


class TileTooLarge(InvalidError):
    """Tiles whose roads need more blocks than a tile may have (``xac_tile.MAX_TILE_BLOCKS``):
    ``tiles`` (names like ``ED722_LU00``). Such a tile has to be split
    (``tile_split.split_tiles``)."""

    def __init__(self, tiles, message: str):
        super().__init__(message)
        self.tiles = list(tiles)


class _Cuts:
    """What build_group keeps of a tile's graph while the graph itself waits in the cache:
    the free cuts with their places, and the new border nodes found among them."""

    def __init__(self, graph):
        self.free_cuts = graph.free_cuts
        self.nodes = {n: graph.nodes[n] for n in graph.free_cuts}
        self.new_border = set()
        self.moved = {}                 # free cut -> its new place (``_pair_ends``)
        self.counts = (len(graph.nodes), len(graph.links))
        # the old border nodes, for ``_agree``: where each is, the road it lies on, the
        # roads it could lie on
        self.places, self.placed, _ = _border_view(graph)
        self.roads = graph.border_roads


AGREE_ROUNDS = 5
AGREED_SLACK_M = 5.0        # an agreed road may lie this much further from the border node than measured
NO_ROAD = (None, 0, 0.0, None, None)     # agreed for a border node: it stays off the roads


def _border_view(graph) -> tuple:
    """({old border key: place}, the road of those on one, the roads each could lie on:
    ``OsmTileGraph.border_on`` and ``border_roads``) of a tile's graph or its ``_Cuts``. A
    node that a ferry line of the disc crosses at is not among them: it is on the line,
    whatever road the other tile has there."""
    if isinstance(graph, _Cuts):
        return graph.places, graph.placed, graph.roads
    ships = getattr(graph, "by_ship", ())           # (not in the graphs of an earlier build's cache)
    return {key: graph.nodes[n] for n, key in graph.border.items() if key not in ships}, graph.border_on, graph.border_roads


def _one_crossing(a: tuple, b: tuple) -> bool:
    """Whether two tiles' roads at a shared border node, (way id, direction, inner,
    outer, joint) each, are one road through it: the same way from there in opposite
    directions (the same piece of it: a track can pass a place twice), or two ways that
    go on into each other at an OSM node there, each tile with its own (OSM's ways are
    often divided where the old tiles are). Not two ways that end at a junction: a slip
    road in one tile and the motorway it joins in the other would leave the motorway of
    the second cut at the junction."""
    if a[0] == b[0]:
        return a[1] == -b[1] and (None not in (a[2], b[3]) and a[2] == b[3] or None not in (a[3], b[2]) and a[3] == b[2])
    return a[4] is not None and a[4] == b[4]


def _agree(graphs: dict, tiles: list, tried: Optional[dict] = None, own: Optional[dict] = None,
           failed: Optional[dict] = None) -> tuple:
    """One road for each old border node pair that two of the tiles share: ({tile: {key:
    (way id, direction, metres, inner, outer)}}, as ``osm_tile._border_splits`` takes
    them, counts by how the pair was decided).

    An old border node and its partner in the neighbouring tile are at one place, and a
    route crosses there from the road of the one to the road of the other. Each tile puts
    its node on a road on its own (``osm_tile._border_splits``: the nearest road that runs
    into the tile as the old road did), and where OSM's roads lie away from the old ones,
    or several meet at the place, the two choices can be two different roads: a motorway
    in one tile and its slip road in the other, with the motorway of the second tile
    ending at the edge. So the pair is decided here, once for both:

    * the two already lie on one road through the place (``_one_crossing``): kept;
    * else the road one of them took on its own: the one that the other tile found to
      run into it there as well, in the opposite direction (``border_roads``), else
      the nearer of the two, else the road of the tile whose node lies on one. The other tile takes
      it whatever the old road's direction says there: a crossing that works is worth
      more than its doubt, and at a junction on the edge it gets the junction (its own
      roads meet the crossing there);
    * neither on a road: left as it is.

    ``build_group`` builds the tiles whose own choice was another again, with the
    decided roads given (``agreed``), and asks again. ``tried``: what the tiles were
    given so far; ``own``: {tile: (the roads its border nodes took, those they could
    take)} when the tiles were built on their own, from which a pair is decided also
    in later rounds; ``failed``: {(tile, key): roads}, filled here. A tile that was
    given a road and still is not on it cannot take it (the road's next node on its
    side belongs to the other tile already, through another border node: two old
    crossings at a junction). That road is out (``failed``) and the other tile's is
    tried. When none is left, neither tile puts the node on a road (``NO_ROAD``): on
    one side only, it would cut that tile's road for a crossing that leads nowhere."""
    view = {t: _border_view(graphs[t]) for t in tiles}
    tried = tried or {}
    own = own or {t: view[t][1:] for t in tiles}
    failed = failed if failed is not None else {}
    at = collections.defaultdict(list)
    for t in tiles:
        for key, xy in view[t][0].items():
            at[xy].append((t, key))
    decided, counts = {t: {} for t in tiles}, collections.Counter()
    pairs = []
    for xy in sorted(at):
        here = collections.defaultdict(list)
        for t, key in at[xy]:
            here[t].append(key)
        if len(here) != 2:
            continue
        (ta, keys_a), (tb, keys_b) = sorted(here.items())
        if len(keys_a) != len(keys_b) or len(keys_a) > 3:
            continue
        # two nodes of each tile at one place (the disc has such): which belongs to which
        # is the way round in which more of them lie on one road
        import itertools
        fit = lambda ka, kb: (ka in view[ta][1] and kb in view[tb][1] and _one_crossing(view[ta][1][ka], view[tb][1][kb]))
        order = max(itertools.permutations(sorted(keys_b)), key=lambda perm: sum(fit(ka, kb) for ka, kb in zip(sorted(keys_a), perm)))
        pairs += [(ta, ka, tb, kb) for ka, kb in zip(sorted(keys_a), order)]
    for ta, ka, tb, kb in pairs:
        on_a, on_b = view[ta][1].get(ka), view[tb][1].get(kb)
        given = [tried.get(t, {}).get(k) for t, k in ((ta, ka), (tb, kb))]
        if NO_ROAD in given:
            decided[ta][ka] = decided[tb][kb] = NO_ROAD
            counts["no road for both"] += 1
            continue
        if on_a is None and on_b is None:
            counts["no road"] += 1
            continue
        if on_a is not None and on_b is not None and _one_crossing(on_a, on_b):
            counts["agree"] += 1                        # also two ways that meet there: each keeps its own
            for t, k, on in ((ta, ka, on_a), (tb, kb, on_b)):
                metres = next((r[0] for r in view[t][2].get(k, ()) if r[1:3] == on[:2]), BORDER_SNAP)
                decided[t][k] = on[:2] + (metres + AGREED_SLACK_M,) + on[2:4]
            continue
        # a road a tile was given and is not on is out; roads as tile A sees them
        out = failed.setdefault((ta, ka), set())
        for g, t, k, turn in ((given[0], ta, ka, 1), (given[1], tb, kb, -1)):
            if g is not None and not _on_its_road(graphs[t], k, g):
                out.add((g[0], g[1] * turn))
        # the tiles' own choices: (way id, A's direction) -> metres, and the roads taken
        ra = {(r[1], r[2]): r[0] for r in own[ta][1].get(ka, ())}
        rb = {(r[1], -r[2]): r[0] for r in own[tb][1].get(kb, ())}
        on_a, on_b = own[ta][0].get(ka), own[tb][0].get(kb)
        pa, pb = on_a and on_a[:2], on_b and (on_b[0], -on_b[1])
        # the road of one of the two: one that the other tile can take as well (the same
        # piece of it: as far from the place for both), else the nearer
        options = []
        for road, mine, theirs in ((pa, ra, rb), (pb, rb, ra)):
            if road is not None and road not in out:
                metres = mine.get(road, BORDER_SNAP)
                options.append((not (road in theirs and abs(theirs[road] - metres) <= AGREED_SLACK_M), metres, road))
        if not options:
            decided[ta][ka] = decided[tb][kb] = NO_ROAD
            counts["no road for both"] += 1
            continue
        other, metres, choice = min(options)
        counts["a road both take" if not other else "the nearer of two roads" if pa is not None and pb is not None
               else "the road of the one tile"] += 1
        # the piece of the road as well: that of the tile whose road it is, the other
        # tile's on the far side of the border node (inner and outer the other way round)
        piece = on_a[2:4] if pa == choice else on_b[3:1:-1]
        decided[ta][ka] = tuple(choice) + (metres + AGREED_SLACK_M,) + piece
        decided[tb][kb] = (choice[0], -choice[1], metres + AGREED_SLACK_M) + piece[::-1]
    return decided, counts


def _on_its_road(graph, key, road: tuple) -> bool:
    """Whether the tile's border node lies on the road decided for it (``_agree``): the
    way, the direction, and no further from it than decided."""
    _, placed, roads = _border_view(graph)
    on = placed.get(key)
    if road[0] is None:
        return on is None
    if on is None or on[:2] != road[:2]:
        return False
    metres = next((r[0] for r in roads.get(key, ()) if r[1:3] == on[:2]), None)
    return metres is None or metres <= road[2]


def _on_its_piece(graph, key, road: tuple) -> bool:
    """... and on the piece of the road decided, where one is named and the tile's road
    has it (the next node on the tile's side or on the other is the one named)."""
    on = _border_view(graph)[1].get(key)
    return _on_its_road(graph, key, road) and (on is None or road[3:5] == (None, None)
                                                or any(w is not None and w == b for w, b in zip(road[3:5], on[2:4])))


PAIR_M = 150.0      # how far apart two ends of one road may be cut and still be made a pair


def _pair_ends(graphs: dict, tiles: list) -> list:
    """The new border node pairs among the tiles' free cuts: [[(tile, node), (tile, node)]].

    Both tiles cut a road that crosses between them, each at its own estimate of the
    edge. Where the two estimates agree, the two ends lie on the same piece of road at the
    same place (``free_cuts`` key and place equal), and they pair as they are. Where they
    do not, because each tile simplifies the road with its own neighbours or takes its
    side from a border node, the ends lie apart: on the same OSM way, or on two ways that
    meet at an OSM node. These pair too, the nearest first, up to ``PAIR_M``; the end in
    the later tile moves to the place of the other (``_Cuts.moved``), so the pair has one
    place. Ends that stay open are towards tiles outside the group, or where the other
    tile's road runs on past the end (its road has no end there)."""
    from .osm_tile import _metres
    ends = collections.defaultdict(list)            # (road piece, place) -> [(tile, node)]
    for t in tiles:
        for n, key in graphs[t].free_cuts.items():
            ends[(key, graphs[t].nodes[n])].append((t, n))
    pairs = sorted([sorted(v) for v in ends.values() if len(v) == 2 and v[0][0] != v[1][0]])
    taken = {e for v in pairs for e in v}
    by = collections.defaultdict(set)               # OSM way or OSM node -> open ends
    for t in tiles:
        for n, key in graphs[t].free_cuts.items():
            if (t, n) not in taken:
                by[("way", key[0])].add((t, n))
                for o in key[1:]:
                    if o is not None:
                        by[("node", o)].add((t, n))
    order = {t: i for i, t in enumerate(tiles)}
    near = set()
    for group in by.values():
        group = sorted(group)
        for i, (ta, na) in enumerate(group):
            for tb, nb in group[i + 1:]:
                if ta == tb:
                    continue
                (ax, ay), (bx, by_) = graphs[ta].nodes[na], graphs[tb].nodes[nb]
                kx, ky = _metres(ay * 0.000009)
                d = math.hypot((ax - bx) * kx, (ay - by_) * ky)
                if d <= PAIR_M:
                    near.add((d, (ta, na), (tb, nb)) if order[ta] < order[tb] else (d, (tb, nb), (ta, na)))
    loose = []
    for d, a, b in sorted(near):
        if a in taken or b in taken:
            continue
        taken |= {a, b}
        loose.append([a, b])
        (ta, na), (tb, nb) = a, b
        place = graphs[ta].nodes[na]
        if graphs[tb].nodes[nb] != place:
            graphs[tb].nodes[nb] = place
            if isinstance(graphs[tb], _Cuts):
                graphs[tb].moved[nb] = place
    return pairs, loose


class _GroupTile:
    """What the search over a group needs of a tile: its border nodes with their tails,
    the links of a level's network (``links``) and their nodes. The tile's first node
    stays first (``group_selection`` takes its latitude).

    The nodes and the links are held packed (their pickle) and made anew each time they
    are read, so a reader takes them once (``nodes = tile.nodes``) and lets them go with
    the tile. As objects, Germany's 443 tiles were 5 GB in the main process from the
    inputs to the levels (a half of a split tile comes with all its links), and what was
    left of them between the build's lasting data kept 3 GB from going back afterwards
    (Dec 17). ``border`` is held as it is: the search marks the tails (``mark``). So are
    the forbidden turns between the links."""

    def __init__(self, tile, links: set):
        need = {n for i in links for n in (tile.links[i].a, tile.links[i].b)} | set(tile.border)
        first = next(iter(tile.nodes))
        self.border = {n: list(tail) for n, tail in tile.border.items()}
        self.forbidden = {t for t in tile.forbidden if t[1] in links and t[2] in links}
        self._pack({n: xy for n, xy in tile.nodes.items() if n in need or n == first},
                   {i: tile.links[i] for i in links})

    def _pack(self, nodes: dict, links: dict) -> None:
        import pickle
        self.count = len(links)
        self.packed_nodes = pickle.dumps(nodes, pickle.HIGHEST_PROTOCOL)
        self.packed_links = pickle.dumps(links, pickle.HIGHEST_PROTOCOL)

    @property
    def nodes(self) -> dict:
        import pickle
        return pickle.loads(self.packed_nodes)

    @property
    def links(self) -> dict:
        import pickle
        return pickle.loads(self.packed_links)

    def keep(self, links) -> None:
        """Only these links from here on, with their nodes and the border nodes: a level's
        network once it is chosen (the search of the next level reads no other link)."""
        if len(links) >= self.count:
            return
        nodes, kept = self.nodes, {i: l for i, l in self.links.items() if i in links}
        self.forbidden = {t for t in self.forbidden if t[1] in kept and t[2] in kept}
        need = {n for l in kept.values() for n in (l.a, l.b)}
        first = next(iter(nodes))
        self._pack({n: xy for n, xy in nodes.items() if n in need or n in self.border or n == first}, kept)


def _graph_name(t, own: bool = False) -> str:
    """The cache name of the tile's graph: built with the roads agreed for its border
    nodes (``_JOB["agreed"]``) or, without any or with ``own``, on its own."""
    agreed = None if own else _JOB.get("agreed", {}).get(t)
    if agreed:
        return "%s-%s-%s-graph" % (t, _JOB["stamps"][t], _stamp(sorted(agreed.items())))
    return "%s-%s-graph" % (t, _JOB["stamps"][t])


def _base_name(t, new_border, moved=None, classes=None) -> str:
    """The cache name of the tile's input as the tile makes it on its own
    (``new_tile_input``); with ``classes``, of what follows from it with the classes
    chosen over the group (``_input_name``)."""
    parts, agreed = [sorted(new_border)], _JOB.get("agreed", {}).get(t)
    if moved:
        parts.append(sorted(moved.items()))
    if agreed:
        parts.append(("agreed", sorted(agreed.items())))
    if classes:
        parts.append(("classes", sorted(classes.items(), key=repr)))
    if classes is not None:
        # the rules of _input_job
        parts.append("new border nodes at level 2, no route over a forbidden turn")
    return "%s-%s-%s-%s" % (t, _JOB["stamps"][t], _stamp(*parts), "input" if classes is not None else "base")


def _input_name(t, new_border, moved=None) -> str:
    """The name of the tile's input with the classes chosen over the group
    (``_JOB["classes"]``): its level-2 links in the cache, and what the later stages'
    names are made from."""
    return _base_name(t, new_border, moved, _JOB.get("classes", {}).get(t, {}))


def _load(name: str, directory: Optional[str] = None):
    import pickle
    path = os.path.join(directory or _JOB["cache"], name + ".pkl")
    used(path)
    with open(path, "rb") as f:
        return pickle.load(f)


def _places_job(t):
    """{key: place} of the tile's old border nodes (a half of a split tile: its own)."""
    h = _JOB["halves"].get(t)
    border = old_border_nodes(_JOB["disc"], t + "_1.xac")[0]
    return {key: xy for key, xy in border.items() if h["sides"].half(xy)} if h else border


def _ferry_job(t):
    """The ferry lines the tile keeps from the disc, and what became of each
    (``ferries.lines``; the halves of a split tile both have the whole tile's)."""
    from . import ferries, osm_tile
    disc, h, whole = _JOB["disc"], _JOB["halves"].get(t), []

    def inside(p) -> bool:
        if not whole:
            whole.append(h["sides"] if h else tile_sides(disc, t, kept=None if _JOB["cache"] is None else _cached))
            while hasattr(whole[0], "base"):
                whole[0] = whole[0].base
        return whole[0].inside(p)
    return ferries.lines(disc, t, lambda: _osm_of(t), osm_tile.wanted(_JOB["include"] or osm_tile.VEHICLE), inside)


def _graph_job(t):
    """Phase 1 of build_group for one tile: its sides and its graph from OSM (with a
    cache: None and the graph's ``_Cuts``, the rest stays in the cache). With roads
    agreed for its border nodes (``_JOB["agreed"]``, the second time round), the graph
    with these."""
    from . import osm_tile
    agreed = _JOB.get("agreed", {}).get(t)

    def make():
        disc, h = _JOB["disc"], _JOB["halves"].get(t)
        if h:
            sides = h["sides"]
        elif agreed:                    # the tile's area is the same as the first time
            sides = _JOB["sides"][t] if _JOB["cache"] is None else _load(_graph_name(t, own=True))[0]
        else:
            sides = tile_sides(disc, t, kept=None if _JOB["cache"] is None else _cached)
        border, inward = old_border_nodes(disc, t + "_1.xac")
        if h:
            border = {key: xy for key, xy in border.items() if h["sides"].half(xy)}
        return sides, osm_tile.tile_graph_from_osm(_osm_of(t), sides, border, inward=inward, agreed=agreed,
                                                   shared=_JOB["shared"][t], ferries=_JOB["ferries"].get(t), **_JOB["options"])
    if _JOB["cache"] is None:
        return make()
    return None, _Cuts(_cached(_graph_name(t), make)[1])


def _base_job(t):
    """Phase 2 of build_group for one tile: its input (``new_tile_input``), with the
    classes it gives its roads on its own. The result is (the input, its ``class_view``);
    with a cache the input stays there and the result is the view."""
    cuts = _JOB["graphs"][t]

    def make():
        sides, graph = (_JOB["sides"][t], cuts) if _JOB["cache"] is None else _load(_graph_name(t))
        graph.new_border |= cuts.new_border
        graph.nodes.update(getattr(cuts, "moved", {}))
        return new_tile_input(_JOB["disc"], t + "_1.xac", _osm_of(t), sides, include=_JOB["include"],
                              simplify_m=_JOB["simplify_m"], graph=graph, region=_JOB["regions"][t])
    if _JOB["cache"] is None:
        nt = make()
        return nt, class_view(nt)
    return class_view(_cached(_base_name(t, cuts.new_border, cuts.moved), make))


def _input_job(t):
    """Phase 3 for one tile, with the classes chosen over the group (``_JOB["classes"]``)
    in its input: unless it is a half of a split tile, its level-2 links. With a cache
    these are kept there, and the result is (the tile's ``_GroupTile`` for the level-2
    links, the level-2 links, the first link at each new border node)."""
    cuts = _JOB["graphs"][t]
    if _JOB["cache"] is None:
        nt = _JOB["inputs"][t]                          # build_group has put the classes in
    else:
        nt = apply_classes(_load(_base_name(t, cuts.new_border, cuts.moved)), _JOB["classes"].get(t, {}))

    def make():
        # a new border node is a border node of level 2 as nearly every one of the disc's
        # is: its road is a way into the tile like any other (docs/LONG-ROUTES.md)
        return None if t in _JOB["whole"] else level_selection(nt.tile, _JOB["tables"], 2, also=nt.new_border)[0]
    if _JOB["cache"] is None:
        return make()
    level2 = _cached(_input_name(t, cuts.new_border, cuts.moved), make)
    return (_GroupTile(nt.tile, level2 if level2 is not None else set(nt.tile.links)), level2, _link_at(nt),
            _changed_at(nt))


def _link_at(nt) -> dict:
    """{border node: its links}, for the tile's new and old border nodes."""
    ends_of = collections.defaultdict(list)
    for i, l in nt.tile.links.items():
        for n in (l.a, l.b):
            if n in nt.tile.border:
                ends_of[n].append(i)
    return {n: tuple(v) for n, v in ends_of.items()}


def _changed_at(nt) -> set:
    """The old border nodes whose road is not the disc's road of 2017 any more: a link
    there has no disc link under it (a road built since, or one too far from the disc's
    link to take its attributes: ``attribute_encode.may_inherit``), or a rule has given
    it another class (``ramp_classes``, ``connect_classes``, ``group_classes``). The
    disc's slots at such a node were chosen for another road."""
    out = set()
    for i, l in nt.tile.links.items():
        info = nt.link_info[i]
        as_on_disc = info["tags"] is None or info["old"] or "like" in info
        if not as_on_disc or any(why in info for why in ("ramp", "joined", "driven")):
            out.update(n for n in (l.a, l.b) if n in nt.old_of_border)
    return out


def _has_slot(tail, level: int) -> bool:
    """Whether a border node's tail has a slot (or ``build_group``'s placeholder) at ``level``."""
    return bool(tail[2 * level - 1] or tail[2 * level] & 0x7FFF)


def _placeholder(tail, level: int) -> bool:
    """Whether the tail's slot at ``level`` is ``build_group``'s mark: no block, offset 1
    (a slot's offset is even)."""
    return tail[2 * level - 1] == 0 and tail[2 * level] & 0x7FFF == 1


def _with_marks(tail: list, marked: list) -> list:
    """``tail`` (an old border node's slots as the disc has them now, after the neighbours
    laid out before) with ``build_group``'s marks of ``marked`` (the same node's tail as
    the search left it): the levels the node gains stay marked when its slots are read
    again."""
    if len(tail) == 9 and len(marked) == 9:
        for level in (2, 3, 4):
            if _placeholder(marked, level) and not _has_slot(tail, level):
                tail[2 * level] |= 1
    return tail


def _graph_counts(graph) -> tuple:
    return getattr(graph, "counts", None) or (len(graph.nodes), len(graph.links))


def _search_hook(progress, key: str):
    """``higher_levels.PROGRESS`` for a stage: (sources done, sources added)."""
    if not isinstance(progress, P.Tracker):
        return None

    def hook(done=0, added=0):
        if added:
            progress.grow(key, added)
        if done:
            progress.advance(key, done)
    return hook


def _split_level2(group: dict, tables, tiles: list, whole: dict, joins, progress=None,
                  cache: Optional[str] = None, names: Optional[dict] = None, also=()) -> dict:
    """{tile: level-2 links} of the pieces of the split tiles (``whole``: piece -> its
    parent): each parent's pieces are searched as the one tile they were
    (``group_selection`` over them, joined at ``joins``). With a ``cache``, each parent's
    result is kept there, named by its pieces' inputs (``names``: piece -> the cache name
    of its input, ``_input_name``) and their joins, so a restart does not search again.
    ``also``: the new border nodes (tile, node), border nodes of the level where they lead
    to a tile outside the parent."""
    from . import higher_levels as hl
    parts = {}
    for t in tiles:
        if t in whole:
            parts.setdefault(whole[t], []).append(t)

    def name(parent):
        part = parts[parent]
        own = sorted(map(sorted, (j for j in joins if j[0][0] in part and j[1][0] in part)))
        out = sorted(tn for tn in map(tuple, also) if tn[0] in part)
        return "%s-%s-level2" % (str(parent).replace("/", "_"), _stamp(
            CACHE_VERSION, [(t, names[t]) for t in part], own, *([out] if out else [])))
    kept = set()
    if cache is not None:                               # the stage's scale: the splits (pieces - 1)
        kept = {p for p in parts if os.path.exists(os.path.join(cache, name(p) + ".pkl"))}
        P.plan(progress, "level2", sum(len(v) - 1 for p, v in parts.items() if p not in kept),
               sum(len(v) - 1 for p, v in parts.items() if p in kept))
    P.start(progress, "level2", None)
    saved, hl.PROGRESS = hl.PROGRESS, _search_hook(progress, "level2")
    within = {}
    try:
        for parent in sorted(parts, key=str):
            part = {t: group[t] for t in parts[parent]}

            def search(part=part):
                if also:
                    return group_selection(part, tables, 2, {t: set(x.links) for t, x in part.items()}, joins, also)
                return group_selection(part, tables, 2, {t: set(x.links) for t, x in part.items()}, joins)
            within.update(search() if cache is None else _cached(name(parent), search, cache))
    finally:
        hl.PROGRESS = saved
    P.finish(progress, "level2", "level 2 of split tiles from the cache: %s" % ", ".join(sorted(map(str, kept)))
             if cache is not None and kept else None)
    return within


def _level_groups(disc, tiles: list, whole: dict) -> list:
    """The tiles split by the disc's region (a split tile's new half by its parent's), in
    tile order: the groups over which levels 3 and 4 are chosen."""
    from .subset import tile_table
    table = tile_table(disc, strict=False)
    index = {"ED722_" + c: i for i, c in enumerate(table.codes)}
    parts = collections.defaultdict(list)
    for t in tiles:
        w = whole.get(t, t)             # split_tiles names the parent by its code ("NL14")
        parts[table.region.get(index.get(w if w.startswith("ED722_") else "ED722_" + w))].append(t)
    return [parts[r] for r in sorted(parts, key=lambda r: (r is None, r or 0))]


def build_group(disc, tiles: list, osm, include=None, simplify_m: Optional[float] = None,
                report: Optional[dict] = None, spare: Optional[list] = None, progress=None,
                halves: Optional[dict] = None, workers: int = 1, clips: Optional[dict] = None,
                cache: Optional[str] = None, max_links: Optional[int] = None) -> dict:
    """New member bytes for several tiles from OSM, a country for example (``tiles``:
    names like ``ED722_LU00``). The tiles are built one after the other, each against the
    result so far, so they point at each other's new border nodes.

    Where a road crosses between two of these tiles at a place without a border node, the
    two ends become a **new border node pair** (level 1 only: the long-distance levels keep
    the original crossings). Towards tiles outside the group only the original border nodes
    are used; other roads end at the tile edge.

    ``halves``: {tile: {"parent": tile, "sides": its ``osm_tile.HalfSides``, "takes_over":
    {level: block numbers} for the new tile}} for the two halves of a tile that is split
    (docs/TILES.md; ``disc`` is the working view in which the new tile is a copy of its
    parent, and the new tile comes first in ``tiles``). The halves are searched as one
    tile, and a new border node pair between them exists at every level whose network
    uses the road.

    ``workers``: processes for the work of each tile (its graph from OSM, its input, its
    level-2 links) and for the searches of levels 3 and 4 over the group; the tiles are
    then laid out one after the other in this process. ``clips``: {tile: file} from
    ``write_clips``, each tile's part of the extract (``osm`` may then be None); with
    ``workers`` or ``cache`` and no clips, they are made from ``osm``. ``cache``: a
    directory that keeps the clips, each tile's graph and input and the group's levels
    3 and 4, so a build that
    stopped, or one with a tile changed, does the rest again only. The result is the same
    byte for byte whatever ``workers``, ``clips`` and ``cache`` are.

    ``report[tile]`` is each tile's build report; ``report["extra_blocks"]`` goes to
    ``subset.builder(..., extra=…)`` with the result (see ``build``); ``report["sides"]``
    are the tiles' areas (``osm_tile.Sides``) and ``report[tile]["roads"]`` the roads as
    built, from which the map and the destination entry of the area are made (with a
    ``cache`` a ``KeptRoads``: read from the cache when iterated).

    ``max_links``: stop with ``TileTooLarge`` right after the roads are read from OSM
    when a tile has more links than this (the hours of the group's searches are not
    spent on a build that cannot fit). A tile that passes and still needs more blocks
    than it may have stops the build with ``TileTooLarge`` before the layout, together
    with every other such tile (``too_large``)."""
    from . import higher_levels as hl
    from .costs import CostTables
    from .xac_relayout import overlay
    report = report if report is not None else {}
    halves = halves or {}
    options = {"include": include} if include else {}
    if simplify_m is not None:
        options["simplify_m"] = simplify_m
    from . import native
    told = native.refresh()             # before any job: a library left behind by an update
    if told and progress is not None:
        progress(told)
    scratch = None
    if clips is None and (workers > 1 or cache is not None):
        import tempfile
        if cache is None:
            scratch = tempfile.mkdtemp(prefix="ntg1-clips-")
        clips = write_clips(disc, tiles, osm, cache or scratch)
    include_key = sorted(include) if isinstance(include, (set, frozenset)) else getattr(include, "__qualname__", include)
    _JOB.clear()
    _JOB.update(disc=disc, osm=osm, clips=clips, cache=cache, options=options, include=include, simplify_m=simplify_m,
                include_key=include_key, halves=halves, tables=CostTables.decode(disc),
                whole={t: halves[t]["parent"] for t in halves},
                regions={t: (halves[t]["sides"].half if t in halves else None) for t in tiles})
    weight = {t: next(m.size for m in disc.members if m.name == t + "_1.xac") for t in tiles}.get
    # what a tile's job needs in memory grows with its part of the extracts (Dec 7: 3 to
    # 12.6 GB for the Netherlands' parts of 0.1 to 0.34 GB, pickled)
    from .osm_pbf import part_size
    size = {t: part_size(clips[t]) for t in tiles}.get if clips else weight
    try:
        # the old border nodes that two of the tiles share: each tile is told its own
        at = collections.defaultdict(set)
        places = dict(zip(tiles, _run(_places_job, tiles, workers)))
        for t in tiles:
            for xy in places[t].values():
                at[xy].add(t)
        _JOB["shared"] = {t: {key for key, xy in places[t].items() if len(at[xy]) > 1} for t in tiles}
        del at, places
        # the ferries that leave over the sea, from the disc: OSM's are no roads
        found = dict(zip(tiles, _run(_ferry_job, tiles, workers, weight, size=size, report=progress)))
        _JOB["ferries"] = {t: kept for t, (kept, _) in found.items() if kept}
        report["ferry_lines"] = {halves[t]["parent"] if t in halves else t[6:]: dict(told) for t, (_, told) in found.items() if told}
        if progress and report["ferry_lines"]:
            progress("ferry lines of the disc: %s" % "; ".join("%s: %s" % (t, ", ".join(
                "%s %s" % (name, "kept" if stays else "left out (not in OSM)") for name, stays in told.items()))
                for t, told in report["ferry_lines"].items()))
        if cache is not None:
            _JOB["stamps"] = dict(zip(tiles, _run(_tile_stamp, tiles, workers)))
        # the old tile boundaries, before anything is rebuilt, and the roads from OSM
        sides, graphs = {}, {}
        mb = {t: size(t) / 1e6 for t in tiles}         # the progress estimate's scale
        P.plan_units(progress, "roads", mb, workers=workers, cached=None if cache is None else [
            t for t in tiles if os.path.exists(os.path.join(cache, _graph_name(t) + ".pkl"))])
        P.start(progress, "roads", len(tiles))
        for t, (sides[t], graphs[t]) in zip(tiles, _run(_graph_job, tiles, workers, weight, size=size, report=progress, done=lambda t, r: P.advance(
                progress, "roads", 1, "%s: %d nodes, %d links from OSM" % ((t,) + _graph_counts(r[1]))))):
            pass
        if max_links is not None:
            links = {t: (getattr(graphs[t], "counts", None) or (0, len(graphs[t].links)))[1] for t in tiles}
            over = [t for t in tiles if links[t] > max_links]
            if over:
                raise TileTooLarge(over, "More links than a tile can hold (%d): %s" % (
                    max_links, ", ".join("%s %d" % (t, links[t]) for t in over)))
        for t in halves:
            sides[t] = halves[t]["sides"]
        # the old border nodes that two of the tiles share: one road for both (_agree),
        # and the tiles that had chosen another are built again with it
        agreed = _JOB["agreed"] = {}
        _JOB["sides"] = sides
        own, failed = {t: _border_view(graphs[t])[1:] for t in tiles}, {}
        for again in range(AGREE_ROUNDS + 1):
            decided, agreement = _agree(graphs, tiles, agreed, own, failed)
            redo = [t for t in tiles if agreed.get(t) != decided[t]
                    and not all(_on_its_piece(graphs[t], key, road) for key, road in decided[t].items())]
            if not redo or again == AGREE_ROUNDS:
                break
            for t in redo:
                agreed[t] = decided[t]
            P.grow(progress, "roads", len(redo))
            for t, (_, graphs[t]) in zip(redo, _run(_graph_job, redo, workers, weight, size=size, report=progress, done=lambda t, r: P.advance(
                    progress, "roads", 1, "%s: %d nodes, %d links with the border nodes' roads agreed"
                    % ((t,) + _graph_counts(r[1]))))):
                pass
        P.finish(progress, "roads")
        report["border_agreement"] = dict(agreement, tiles_built_again=len(agreed), nodes_off_their_road=sum(
            1 for t in tiles for key, road in decided[t].items() if not _on_its_road(graphs[t], key, road)))
        regions, whole = _JOB["regions"], _JOB["whole"]
        exact, loose = _pair_ends(graphs, tiles)
        pairs = exact + loose
        for v in pairs:
            for t, n in v:
                graphs[t].new_border.add(n)
        # the long-distance levels: level 2 per tile, levels 3 and 4 over all the tiles; the
        # halves of a split tile as the one tile they were, at every level
        tables = _JOB["tables"]
        _JOB.update(sides=sides, graphs=graphs)
        # each tile's input (kept in the cache when there is one: what the search over the
        # group needs of it is its _GroupTile), its level-2 links, its new border nodes' links
        inputs, group, level2, link_at, changed = {}, {}, {}, {}, {}

        def input_done(t, result):
            l2 = result if cache is None else result[1]
            P.advance(progress, "input", 1, ("%s: input%s" % (t, "" if l2 is None else ", %d level-2 links" % len(l2)))
                      if len(tiles) > 1 else None)
        P.plan_units(progress, "input", mb, workers=workers, cached=None if cache is None else [
            t for t in tiles if os.path.exists(os.path.join(cache, _base_name(
                t, graphs[t].new_border, getattr(graphs[t], "moved", None)) + ".pkl"))])
        P.start(progress, "input", 2 * len(tiles))
        # the classes over all the tiles: every class network can be driven both ways. With a
        # cache they are kept, named by the tiles' own inputs and the new border pairs (what
        # ``group_classes`` is given): building Germany again from its cache read 443 inputs
        # for their views and searched 17 minutes at 7.6 GB, in each round of splits.
        bases = {t: _base_name(t, graphs[t].new_border, getattr(graphs[t], "moved", None)) for t in tiles} if cache is not None else {}
        kept = cache and os.path.join(cache, "classes-%s.pkl" % _stamp(CACHE_VERSION, sorted(bases.items()), pairs, "harbours"))
        if kept and os.path.exists(kept) and all(os.path.exists(os.path.join(cache, name + ".pkl")) for name in bases.values()):
            classes, report["classes_driven"] = _load(os.path.basename(kept)[:-4], cache)
            _JOB["classes"] = classes
            P.advance(progress, "input", len(tiles))
        else:
            views = {}
            for t, result in zip(tiles, _run(_base_job, tiles, workers, weight, size=size, report=progress,
                                             done=lambda t, r: P.advance(progress, "input", 1))):
                if cache is None:
                    inputs[t], views[t] = result
                else:
                    views[t] = result
            report["classes_driven"] = {}
            classes = _JOB["classes"] = group_classes(views, pairs, report["classes_driven"])
            del views
            if kept:
                import pickle
                with open(kept + ".%d" % os.getpid(), "wb") as f:
                    pickle.dump((classes, report["classes_driven"]), f, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(kept + ".%d" % os.getpid(), kept)
        if progress and report["classes_driven"].get("both"):
            progress(report["classes_driven"]["both"])
        if progress:
            progress("classes over the group: %d of %d main-road links in %d tiles changed (%s)" % (
                report["classes_driven"]["links"], report["classes_driven"]["main_road_links"],
                report["classes_driven"]["tiles"], "; ".join(
                    "class %d: %d raised, %d sunk, %d parts left" % (k, v["raised"], v["sunk"], v["parts_left"])
                    for k, v in sorted(report["classes_driven"]["levels"].items()))))
            for k, v in sorted(report["classes_driven"]["levels"].items()):
                for metres, (t, lid), out in v["left"][:10]:
                    progress("  class %d, left stranded: %.1f km at %s link %s%s" % (
                        k, metres / 1000.0, t, lid, ", leads outside" if out else ""))
        if cache is None:
            for t in tiles:
                apply_classes(inputs[t], classes.get(t, {}))
            _JOB["inputs"] = inputs
        for t, result in zip(tiles, _run(_input_job, tiles, workers, weight, size=size, report=progress, done=input_done)):
            if cache is None:
                level2[t] = result
                group[t], link_at[t], changed[t] = inputs[t].tile, _link_at(inputs[t]), _changed_at(inputs[t])
            else:
                group[t], level2[t], link_at[t], changed[t] = result
        _JOB.pop("inputs", None)
        P.finish(progress, "input")
        new_border = {t: set(graphs[t].new_border) for t in tiles}
        moved = {t: dict(getattr(graphs[t], "moved", {})) for t in tiles}
        key_of = {(t, n): graphs[t].free_cuts[n] for v in pairs for t, n in v}
        del graphs
        _JOB.pop("graphs")
        # the new border node pairs: one place at levels 3 and 4 wherever both tiles are
        # searched together; at level 2 only between the halves of a split tile, the other
        # pairs' nodes are border nodes of their tiles there
        every = [tuple(map(tuple, v)) for v in pairs]
        joins = [v for v in every if whole.get(v[0][0]) is not None and whole.get(v[0][0]) == whole.get(v[1][0])]
        inner = set(joins)
        apart = [tn for v in every if v not in inner for tn in v]
        # ... and the old pairs between two tiles of the build whose road has changed
        # (``_changed_at``). An old pair's slots are the disc's, chosen for the road of
        # 2017: where today's road is another (a motorway opened since, a road the classes
        # have raised), the pair is one place at levels 3 and 4 like a new pair and gains
        # the levels its road is chosen for. The other old pairs stay as the disc has them:
        # one place at the levels they have a slot for, and no way through above. (With
        # every old pair one place the search leaves out a third of the disc's own level 3,
        # main roads between towns among it: docs/LONG-ROUTES.md.)
        places = collections.defaultdict(list)
        for t in tiles:
            nodes = group[t].nodes
            for n in group[t].border:
                if n not in new_border[t]:
                    places[nodes[n]].append((t, n))
        del nodes
        old_pairs = [tuple(v) for v in places.values() if len(v) == 2 and v[0][0] != v[1][0]
                     and any(n in changed[t] for t, n in v)]
        report["old_border_pairs_changed"] = len(old_pairs)
        key_of.update(((t, n), ("old", n)) for v in old_pairs for t, n in v)
        del places
        marks = []                                      # (tile, node, level), for the inputs as built
        tails = set()                                   # (tile, node, level): has the slot, needs a tail

        def mark(level, chosen_links):
            """Pairs whose road is in the level's network on both sides become border nodes
            of it (where they are not yet). An old node can have the disc's slot for a
            level without a node of its own there (163 Czech nodes at level 3: the slot
            leads from the tile's level 1 into the neighbour's level 3); now that its
            road is in the level on its side too, that node needs a tail (``tails``)."""
            for (ta, na), (tb, nb) in every + old_pairs:
                if all(any(i in chosen_links[t] for i in link_at[t].get(n, ())) for t, n in ((ta, na), (tb, nb))):
                    for t, n in ((ta, na), (tb, nb)):
                        if not _has_slot(group[t].border[n], level):
                            group[t].border[n][2 * level] |= 1      # a placeholder until both are laid out
                            marks.append((t, n, level))
                        elif not _placeholder(group[t].border[n], level):
                            tails.add((t, n, level))
        chosen = {t: {} for t in tiles}
        saved, hl.WORKERS = hl.WORKERS, max(workers, 1)     # the searches over the group
        saved_hook = hl.PROGRESS
        if len(tiles) > 1:
            within = {}
            if whole:
                within = _split_level2(group, tables, tiles, whole, joins, progress, cache=cache, names=None if cache is None else {
                    t: _input_name(t, new_border[t], moved[t]) for t in whole}, also=apart)
            for t in tiles:
                if t not in within:
                    within[t] = level2[t]
                chosen[t][2] = within[t]
            mark(2, within)
            for t in tiles:                     # levels 3 and 4 are searched within level 2
                if isinstance(group[t], _GroupTile):        # without a cache: the tile's input itself
                    group[t].keep(within[t])

            # the disc chooses levels 3 and 4 per region (L3 GRUPPEN in ED722.xah are the 16
            # regions): tiles of different regions are searched apart, so a crossing between
            # two regions stays an outer border node of both (a split half: its parent's)
            parts = _level_groups(disc, tiles, whole)

            def higher(within=within):
                levels = {}
                for level in (3, 4):
                    key = "level%d" % level
                    P.start(progress, key, None)
                    hl.PROGRESS = _search_hook(progress, key)
                    try:
                        chosen_level = {}
                        for part in parts:
                            chosen_level.update(group_selection({t: group[t] for t in part}, tables, level,
                                                                {t: within[t] for t in part}, every + old_pairs))
                        within = chosen_level
                        for t in tiles:
                            if isinstance(group[t], _GroupTile):
                                group[t].keep(within[t])
                    finally:
                        hl.PROGRESS = saved_hook
                    levels[level] = within
                    mark(level, within)
                    P.finish(progress, key, "level %d over the group: %s links"
                             % (level, {t[6:]: len(v) for t, v in within.items()}))
                return levels
            stamp = [[(t, _JOB.get("stamps", {}).get(t)) for t in tiles], sorted(map(sorted, pairs)),
                     include_key, sorted((t, sorted(a.items())) for t, a in agreed.items())]
            if classes:
                stamp.append(["classes"] + sorted((t, sorted(c.items(), key=repr)) for t, c in classes.items()))
            stamp.append("new pairs and old pairs whose road changed are one place at levels 3 and 4")
            stamp.append("no route over a forbidden turn, main roads keep the crossings of levels 3 and 4")
            if len(parts) > 1:
                stamp.append(["by region"] + parts)     # one region: the key of the builds before
            if cache is not None:
                kept = os.path.exists(os.path.join(cache, "group-%s.pkl" % _stamp(*stamp)))
                for key in ("level3", "level4"):
                    P.plan_units(progress, key, mb, cached=tiles if kept else ())
            levels = higher() if cache is None else _cached("group-%s" % _stamp(*stamp), higher)
            for level in (3, 4):
                for t in tiles:
                    chosen[t][level] = levels[level][t]
                mark(level, levels[level])
                P.finish(progress, "level%d" % level)          # from the cache: done
        else:
            for key in ("level2", "level3", "level4"):          # one tile: no search over a group
                P.finish(progress, key)
        del group
        stamps = _JOB.get("stamps")
    finally:
        if "saved" in locals():
            hl.WORKERS = saved
            hl.PROGRESS = saved_hook
        osm_of = dict(clips) if clips else None
        _JOB.clear()

    def input_name(t, base=False):
        _JOB.update(stamps=stamps, agreed=agreed, classes=classes)
        name = (_base_name if base else _input_name)(t, new_border[t], moved[t])
        _JOB.clear()
        return name

    def input_of(t, keep=False):
        """The tile's input as the search left it (``keep``: also for a later call)."""
        if cache is None:
            nt = inputs[t] if keep else inputs.pop(t)
        else:
            nt = apply_classes(_load(input_name(t, base=True), cache), classes.get(t, {}))
            for tm, n, level in marks:
                if tm == t:
                    nt.tile.border[n][2 * level] |= 1
        nt.tails = {(n, level) for tm, n, level in tails if tm == t}
        return nt

    def marks_of(t):                    # for the names of what is kept in the cache
        return sorted({repr(m) for m in marks if m[0] == t}) + sorted(repr(m) for m in tails if m[0] == t)
    out, extra, spare = {}, {}, list(spare or ())

    # every tile's size before any is laid out: all the tiles too large for their blocks
    # stop the build at once (one round of splits, not one layout of the group per tile)
    def sizes_of(t):
        h = halves.get(t)

        def estimate():
            return build(disc, t, None, sides[t], include, {}, simplify_m, prepared=(input_of(t, keep=True), chosen[t]),
                         half={"region": regions[t], "takes_over": h.get("takes_over")} if h else None,
                         sizes_only=True)
        if cache is None:
            return estimate()
        key = _stamp(CACHE_VERSION, LAYOUT_VERSION, include_key, simplify_m, t, input_name(t),
                     sorted((lv, sorted(map(repr, v))) for lv, v in chosen[t].items()),
                     marks_of(t), bool(h))
        return _cached("%s-%s-sizes" % (t, key), estimate, cache)
    if progress:
        progress("checking the size of %d tiles before the layout" % len(tiles))
    over = too_large(tiles, dict(zip(tiles, _run(sizes_of, tiles, workers))), len(spare), set(halves))
    if over:
        raise TileTooLarge([t for t, _ in over], "Too much data for the blocks a tile may have: %s" % "; ".join(
            "%s about %d bytes for %d blocks" % (t, b, k) for t, (b, k) in over))
    # with a cache, each tile's layout is kept too, named by all that came before it
    chain, chains = cache and _stamp(CACHE_VERSION, LAYOUT_VERSION, include_key, simplify_m, sorted(spare), disc.path), {}
    if cache is not None:
        for t in tiles:
            chain = chains[t] = _stamp(chain, t, input_name(t), sorted((lv, sorted(map(repr, v))) for lv, v in chosen[t].items()),
                                       marks_of(t), bool(halves.get(t)))
    # The tiles are laid out at the same time, each from the disc as it was, and put
    # together in their order afterwards (``_merge_layouts``); one after another, each on
    # the disc the tiles before it left (the loop below: the reference, and what
    # ``NTG1_LAYOUTS=serial`` asks for), a country took a minute a tile on one core.
    # ``NTG1_LAYOUTS=both`` does both and stops the build unless they give the same.
    mode = os.environ.get("NTG1_LAYOUTS", "")
    together = workers > 1 and len(tiles) > 1 and mode != "serial"
    both = None
    group_key = cache and _stamp(CACHE_VERSION, LAYOUT_VERSION, include_key, simplify_m, disc.path, tiles, sorted(
        (t, h.get("parent"), h["sides"].stamp() if h.get("sides") is not None else None, sorted((h.get("takes_over") or {}).items()))
        for t, h in halves.items()))

    def own_name(t, numbers):
        return "%s-%s-own" % (t, _stamp(group_key, t, input_name(t), sorted((lv, sorted(map(repr, v))) for lv, v in chosen[t].items()),
                                        marks_of(t), numbers))

    def numbers_in(rep):
        return [i for ids in rep["extra_blocks"].values() for i in ids]

    def lay_out_own(job):
        """A worker's job: the tile from the disc as it was, with these spare block numbers
        to take from. (Its own members, state, report); with a cache they are kept there
        and the job gives the list of the numbers it took. Why not, as text, when the
        tile has too much data."""
        t, numbers = job
        h = halves.get(t)

        def make():
            from .latin import style_for
            rep = dict(report.get(t, {}))
            with style_for(h["parent"] if h and h.get("parent") else t[6:]):    # Cyrillic as the country writes it
                tile_osm = osm
                if osm_of:
                    from .osm_pbf import load_part
                    tile_osm = load_part(osm_of[t])
                own, state = build(disc, t, tile_osm, sides[t], include, rep, simplify_m, numbers,
                                   prepared=(input_of(t, keep=True), chosen[t]),
                                   half={"region": regions[t], "takes_over": h.get("takes_over")} if h else None,
                                   own_only=True)
            return own, state, rep
        try:
            if cache is None:
                return make()
            name = own_name(t, numbers)
            roads = KeptRoads(os.path.join(cache, name + "-roads.pkl"))

            def kept():
                own, state, rep = make()
                return own, state, dict(rep, roads=roads.keep(rep["roads"]))
            return numbers_in(_cached(name, kept, cache)[2])
        except xac_tile.TooMuchData as e:
            return str(e)

    def lay_out_together():
        """({member: new bytes}, {(tile number, level): extra block numbers}) of the
        tiles, laid out in the workers. A tile that takes spare block numbers takes the
        first of those the tiles before it left, and how many a tile takes is known only
        when it is laid out: so every tile is given all of them, and the numbers it took
        are exchanged for those it has in its turn (``numbers_in_turn``, ``with_numbers``;
        nine of ten Polish tiles take some, a quarter of Germany's)."""
        laid, took, why = {}, {}, {}

        def have(t):                    # in the cache already
            name = own_name(t, spare)
            if not os.path.exists(os.path.join(cache, name + "-roads.pkl")) and os.path.exists(os.path.join(cache, name + ".pkl")):
                os.remove(os.path.join(cache, name + ".pkl"))       # the roads' file went without it
            return os.path.exists(os.path.join(cache, name + ".pkl"))

        def load(t, numbers):           # from the cache: the roads stay in their file until they are read
            name = own_name(t, spare)
            own, state, rep = _cached(name, None, cache)
            roads = KeptRoads(os.path.join(cache, name + "-roads.pkl"), rep["roads"])
            roads.touch()
            mine = report.setdefault(t, {})
            mine.update(rep, roads=roads)
            return with_numbers((own, state, mine), numbers)
        P.plan_units(progress, "layout", {t: size(t) / 1e6 for t in tiles}, workers=workers,
                     cached=None if cache is None else [t for t in tiles if have(t)])
        P.start(progress, "layout", len(tiles))
        jobs = [(t, spare) for t in tiles if cache is None or not have(t)]
        results = dict(zip((t for t, _ in jobs), _run(
            lay_out_own, jobs, workers, lambda job: weight(job[0]), size=lambda job: size(job[0]), report=progress,
            done=lambda job, result: P.advance(progress, "layout", 1, "%s laid out" % job[0]))))
        for t in tiles:
            if t not in results:
                P.advance(progress, "layout", 1, "%s laid out (from the cache)" % t)
            r = results[t] if t in results else numbers_in(_cached(own_name(t, spare), None, cache)[2])
            if isinstance(r, str):      # too much data
                took[t], why[t] = None, r
            elif isinstance(r, list):
                took[t] = r
            else:
                laid[t], took[t] = r, numbers_in(r[2])
        theirs, stops = numbers_in_turn(tiles, spare, took)
        if stops is not None:
            raise TileTooLarge([stops], "%s: %s" % (stops, why.get(stops) or "no block numbers left for its %d more blocks" % len(took[stops])))
        if progress:
            progress("putting the layouts of %d tiles together (%d with extra blocks, %d blocks)" % (
                len(tiles), sum(1 for t in tiles if took[t]), sum(len(took[t]) for t in tiles)))
        for t in tiles:
            numbers = dict(zip(took[t], theirs[t]))
            if cache is None:
                inputs.pop(t, None)
                own, state, rep = laid[t]
                mine = report.setdefault(t, {})
                mine.update(rep)
                laid[t] = with_numbers((own, state, mine), numbers)
            else:
                laid[t] = lambda t=t, numbers=numbers: load(t, numbers)
        merged = _merge_layouts(disc, tiles, laid)
        return merged, {k: v for t in tiles for k, v in report[t]["extra_blocks"].items()}

    if together:
        before = {t: dict(report.get(t, {})) for t in tiles} if mode == "both" else None
        out, extra = lay_out_together()
        if mode == "both":
            both = out, extra, {t: {k: v for k, v in report[t].items() if k != "roads"} for t in tiles}, {
                t: report[t]["roads"] for t in tiles}
            out, extra = {}, {}
            for t in tiles:             # the reports as they were, for the second way
                report[t].clear()
                report[t].update(before[t])
            if progress:
                progress("the same layouts one after another, to compare")
    else:
        P.plan_units(progress, "layout", {t: size(t) / 1e6 for t in tiles}, cached=None if cache is None else [
            t for t in tiles if os.path.exists(os.path.join(cache, "%s-%s-layout.pkl" % (t, chains[t])))])
        P.start(progress, "layout", len(tiles))
    for t in () if together and both is None else tiles:
        rep = report.setdefault(t, {})
        h = halves.get(t)

        def lay_out(t=t, rep=rep, h=h):
            from .latin import style_for
            with style_for(h["parent"] if h and h.get("parent") else t[6:]):    # Cyrillic as the country writes it
                return _lay_out(t, rep, h)

        def _lay_out(t, rep, h):
            tile_osm = osm
            if osm_of:
                from .osm_pbf import load_part
                tile_osm = load_part(osm_of[t])
            new = build(overlay(disc, out) if out else disc, t, tile_osm, sides[t], include, rep, simplify_m, spare,
                        prepared=(input_of(t), chosen[t]),
                        half={"region": regions[t], "takes_over": h.get("takes_over")} if h else None)
            return new, rep
        try:
            if cache is None:
                new = lay_out()[0]
            else:
                name = "%s-%s-layout" % (t, chains[t])
                roads = KeptRoads(os.path.join(cache, name + "-roads.pkl"))

                def kept_apart(roads=roads):
                    new, rep = lay_out()
                    rep = dict(rep, roads=roads.keep(rep["roads"]))
                    return new, rep
                if not os.path.exists(roads.path) and os.path.exists(os.path.join(cache, name + ".pkl")):
                    os.remove(os.path.join(cache, name + ".pkl"))       # the roads' file went without it
                if not os.path.exists(os.path.join(cache, name + ".pkl")):
                    # in a process of its own: what the layout of a tile takes (its part of
                    # the extract, GBs for a dense tile) goes back, and this process stays
                    # as small as its results (Benelux grew by 7 GB over 123 layouts)
                    from .memory import apart
                    apart(lambda: _cached(name, kept_apart, cache) and None)
                new, kept = _cached(name, kept_apart, cache)
                roads.count = kept["roads"]
                roads.touch()
                rep.update(kept, roads=roads)       # the roads stay in their file until they are read
        except xac_tile.TooMuchData as e:
            raise TileTooLarge([t], "%s: %s" % (t, e)) from e
        out.update(new)
        extra.update(rep["extra_blocks"])
        used = {i for ids in rep["extra_blocks"].values() for i in ids}
        spare = [i for i in spare if i not in used]
        P.advance(progress, "layout", 1, "%s: %d blocks" % (t, len(rep["blocks"])))
    P.finish(progress, "layout")
    if both is not None:
        differ = sorted(n for n in set(out) | set(both[0]) if out.get(n) != both[0].get(n))
        reports = sorted((t, k) for t in tiles for k in set(report[t]) | set(both[2][t])
                         if k != "roads" and report[t].get(k) != both[2][t].get(k))
        reports += [(t, "roads") for t in tiles if list(report[t]["roads"]) != list(both[3][t])]
        if progress:
            progress("layouts at the same time and one after another: %d members, %d of them differ%s; %d report entries differ%s" % (
                len(set(out) | set(both[0])), len(differ), ": " + ", ".join(differ[:12]) if differ else "",
                len(reports), ": " + ", ".join("%s %s" % r for r in reports[:12]) if reports else ""))
        demand(not differ and not reports and extra == both[1], "The layouts at the same time are not the layouts one after another")
        both = None
    # the new border nodes name each other, at every level both have
    changes = collections.defaultdict(dict)         # (tile, level) -> {(block ordinal, word): slots}
    gained = {(t, n) for t, n, _ in marks}
    gained = [v for v in old_pairs if v[0] in gained or v[1] in gained]     # old pairs with a new level
    report["old_border_pairs_gained"] = dict(collections.Counter(
        level for t, n, level in set(marks) if key_of.get((t, n), (None,))[0] == "old"))
    for (ta, na), (tb, nb) in pairs + gained:
        a, b = report[ta]["new_border"][key_of[(ta, na)]], report[tb]["new_border"][key_of[(tb, nb)]]
        levels = [lv for lv in (1, 2, 3, 4) if lv in a and lv in b]
        for t, mine, theirs, other in ((ta, a, b, tb), (tb, b, a, ta)):
            slots = {lv: (report[other]["level_ids"][lv][theirs[lv][0]], 2 * theirs[lv][1]) for lv in levels}
            for lv in mine:
                changes[(t, lv)][mine[lv]] = slots
    for (t, lv), ch in changes.items():
        if lv <= 2:
            name = "%s_%d.xac" % (t, lv)
            out[name] = set_border_slots(out[name], ch)
            continue
        for name in report[t]["unit_containers"][lv]:
            raw = out[name]
            _, off, size = unit_entry(raw, report[t]["tile_number"], True)
            new = _slots_in_block(raw[off + 20:off + size], {w: v for (_, w), v in ch.items()})
            out[name] = raw[:off + 20] + new + raw[off + size:]
    # no slot may lead to a node without links at its level (old crossings whose road the
    # new network of a level does not take)
    report["dead_slots"] = clear_dead_slots(disc, out, tiles)
    report["extra_blocks"], report["new_border_pairs"] = extra, len(pairs)
    report["new_border_pairs_apart"] = len(loose)
    if cache is not None:               # the tiles' areas wait in the cache until now
        _JOB.update(cache=cache, stamps=stamps, agreed=agreed)
        for t in tiles:
            if sides[t] is None:
                sides[t] = _load(_graph_name(t))[0]
        _JOB.clear()
    report["sides"] = sides
    report["new_border_levels"] = dict(collections.Counter(max(lv for lv in (1, 2, 3, 4)
                                                               if all(lv in report[t]["new_border"][key_of[(t, n)]] for t, n in v))
                                                           for v in pairs))
    return out


def _read_back_at(payloads: list, dictionary: list, offsets: list):
    from .attributes import AttributeDecoder
    from .geometry import DecodedMap, GeometryDecoder, MapRecord
    out = DecodedMap()
    for off, p in zip(offsets, payloads):
        part = GeometryDecoder.block(p, section_offset=off)
        base = len(out.points)
        out.points.extend(part.points)
        for r in part.records:
            out.records.append(MapRecord(r.nodeIndex, r.sectionOffset, r.recordOffset, r.coordinateWords,
                                         r.words, (r.pointIndex + base) if r.pointIndex is not None else None))
        out.boundaryNodes.extend(part.boundaryNodes)
        out.declaredNodes += part.declaredNodes
        out.declaredLinks += part.declaredLinks
    GeometryDecoder.topology(out, offsets)
    AttributeDecoder.attach(out, dictionary, detailed_block_offsets=offsets)
    return out


XACDB_MAXIMA = ((120, 140), (132, 144), (140, 152))     # XACDB HEADER (framed) <- tile header: the
                                                        # most ZF names, street names and POIs of a tile


def _patch_xah(disc, xah, header1: bytes, new1: bytes, layout1: list, new2: bytes, layout2: list, refs: bytes) -> bytes:
    data = bytearray(disc.read(xah.offset, xah.size))
    secs = {s.name: s for s in disc.inspect(xah).sections}
    top = secs["XACDB HEADER"].offset
    for at, field in XACDB_MAXIMA:                      # the disc-wide maxima cover the new tile
        value = unpack_from(">I", new1, field)[0]
        if value > unpack_from(">I", data, top + at)[0]:
            pack_into(">I", data, top + at, value)
    tile_number = unpack_from(">H", header1, 76)[0]
    where = {n: (o, s) for n, o, s in layout1}
    h1 = new1[:196]
    row = secs["XAC-STRUKTUR"].offset + 24 + 84 * tile_number
    pack_into(">4I", data, row + 4, *unpack_from(">4I", h1, 124))
    for off, name in {20: "ZE-NAMEN", 28: "ZE-NAMEN-MMI", 36: "HAUSNUMMERN", 44: "LOCAL POIS", 60: "RASTERINFOS"}.items():
        pack_into(">2I", data, row + off, *where.get(name, (0, 0)))
    pack_into(">2I", data, row + 68, *unpack_from(">2I", h1, 164))
    for level, (new, layout) in ((1, (new1, layout1)), (2, (new2, layout2))):
        s = secs["XAC-STRUKTUR L%d" % level]
        r = s.offset + 24 + 44 * tile_number
        h = new[:196]
        demand(unpack_from(">H", data, r + 18)[0] == unpack_from(">I", h, 108)[0], "Layer row of another tile")
        pack_into(">4i", data, r, *unpack_from(">4i", h, 84))
        pack_into(">H", data, r + 16, unpack_from(">I", h, 112)[0])       # block count
        pack_into(">2I", data, r + 20, *unpack_from(">2I", h, 116))
        if level == 2 and unpack_from(">I", h, 112)[0]:      # (a level 2 without blocks: _empty_xah_rows)
            w = {n: (o, sz) for n, o, sz in layout}
            pack_into(">2I", data, r + 36, *w["LAYER 1 VERWEISE"])
    return bytes(data)


def _patch_xah_units(disc, xah, data: bytes, tile_number: int, units: dict) -> bytes:
    """The level-3/4 rows: bounding box and the sizes of the vector block and references
    (the offsets describe the unit as if it were a member: header, names, blocks,
    references)."""
    data = bytearray(data)
    secs = {s.name: s for s in disc.inspect(xah).sections}
    for level, unit in units.items():
        r = secs["XAC-STRUKTUR L%d" % level].offset + 24 + 44 * tile_number
        demand(unpack_from(">H", data, r + 18)[0] == unit["id"], "Layer row of another tile")
        voff, vsize, zoff, zsize, roff, rsize = unpack_from(">6I", data, r + 20)
        demand(vsize == len(unit["block"]) and roff == voff + vsize, "Unexpected level-%d row" % level)
        pack_into(">4i", data, r, *unit["box"])
        pack_into(">6I", data, r + 20, voff, len(unit["new"]), zoff, zsize, voff + len(unit["new"]), len(unit["refs"]))
    return bytes(data)


def check_levels(view, tile: str) -> dict:
    """Read a tile's levels 2-4 back (``view``: a disc or ``xac_relayout.overlay``): every
    path expands over detailed links from one end of its link to the other, all its links
    lie in the first block bands, and its block lists stay inside the bands they may name.
    The attribute word of a link follows from those of its path (``higher_levels.level_link``),
    and every detailed link names the highest level it is on.
    Returns {level: {"paths", "links", "blocks 01", "blocks 10"}} and the band ends."""
    from .attributes import AttributeDictionary
    from .geometry import GeometryDecoder
    from . import higher_levels as hl
    from .local_records import Graph
    from .subset import tile_table
    members = {m.name: m for m in view.members}
    m1, m2 = members[tile + "_1.xac"], members[tile + "_2.xac"]
    dictionary = AttributeDictionary.decode(view).words
    g1 = GeometryDecoder.decode(view, m1)
    secs1 = _sections_of(view, m1)
    vec = [len(d) for n, d in secs1 if n == "VEKTORBLOCK"]
    cuts, subs = _ordinals(secs1[0][1], vec)
    vo = [s.offset for s in view.inspect(m1).sections if s.name == "VEKTORBLOCK"]
    index = hl.DetailedIndex(g1, vo)
    block_of = lambda ro: max(b for b, off in enumerate(vo) if off <= ro)
    number = unpack_from(">H", secs1[0][1], 76)[0]
    table = tile_table(view, strict=False)
    xah = members["ED722.xah"]
    xs = {s.name: s for s in view.inspect(xah).sections}
    row = view.read(xah.offset + xs["XAC-STRUKTUR"].offset + 24 + 84 * number, 84)
    demand(unpack_from(">4I", row, 4) == unpack_from(">4I", secs1[0][1], 124)
           and unpack_from(">2I", row, 68) == unpack_from(">2I", secs1[0][1], 164), "XAH row and tile header disagree on the bands")
    units = {}
    s2 = _sections_of(view, m2)
    units[2] = ([d[20:] for n, d in s2 if n == "VEKTORBLOCK"], next(d for n, d in s2 if n == "LAYER 1 VERWEISE"))
    for level in (3, 4):
        if table.rows[(number, level)][0]:
            parts = []
            for ext, b in ((".b", True), (".v", False)):
                m = members["ED722_%d_%d%s" % (table.region[number], level, ext)]
                raw = view.read(m.offset, m.size)
                _, off, size = unit_entry(raw, number, b)
                parts.append(raw[off:off + size])
            units[level] = ([parts[0][20:]], parts[1])
            if level == 4:
                m = members["ED722_4.b"]
                raw = view.read(m.offset, m.size)
                _, off, size = unit_entry(raw, number, True)
                demand(raw[off:off + size] == parts[0], "ED722_4.b holds another level-4 block")
    out, top = {"cutoffs": (cuts, subs)}, {}
    graph = Graph.from_decoded(g1)
    for level, (payloads, refs) in sorted(units.items()):
        starts = [0]                    # the blocks one after the other, each with its frame
        for p in payloads[:-1]:
            starts.append(starts[-1] + 20 + len(p))
        back = _read_back_at(payloads, dictionary, starts)
        edges = {e.recordOffset: e for e in back.edges}
        stats = collections.Counter()
        paths = hl.read_references(refs)
        demand(len(paths) == len(edges), "Level %d: %d paths for %d links" % (level, len(paths), len(edges)))
        for p in paths:
            e = edges[starts[p.block] + p.descriptor]
            run = index.expand_path(p)
            first, last = index.edges[run[0][0]], index.edges[run[-1][0]]
            a = g1.points[first.from_ if run[0][1] else first.to]
            b = g1.points[last.to if run[-1][1] else last.from_]
            ha, hb = back.points[e.from_], back.points[e.to]
            demand((a.x, a.y, b.x, b.y) == (ha.x, ha.y, hb.x, hb.y), "Level %d path does not join its link's nodes" % level)
            for ro, _ in run:
                demand(block_of(ro) < cuts[1], "Level %d link outside the first bands" % level)
                top[ro] = level
            word, pair = hl.level_link([graph.links[ro].word for ro, _ in run], [graph.links[ro].pair for ro, _ in run],
                                       DIRECTION_BITS[hl.run_travel(graph, [(ro, 1 - o) for ro, o in run])], 0)
            ad = e.attributeDecoding
            stats["words not as the path's"] += (word, pair) != (ad["expandedDictionaryWord"] & ~0x800080E0,
                                                                 tuple(w & 0x7FFF for w in ad["pairWords"] or ()))
            for kind, blk in p.block_lists:
                demand(blk < (cuts[1] if kind == 1 else cuts[3]), "Block list names a block outside its band")
                stats["blocks %02d" % (1 if kind == 1 else 10)] += 1
            stats["paths"] += 1
            stats["links"] += len(run)
        out[level] = dict(stats)
    out["links with another highest level"] = sum(1 for i, l in graph.links.items() if l.word >> 24 & 3 != top.get(i, 1) & 3)
    return out


def check_names(view, tile: str) -> dict:
    """Read a detailed tile's street names back: {"names", "with_links", "stale"}, where
    "stale" counts the names whose trailer is not exactly the blocks of their links
    (``name_order.stale_trailers``; 0 on every tile of the original disc)."""
    from . import name_order
    m1 = next(m for m in view.members if m.name == tile + "_1.xac")
    ze = dict(_sections_of(view, m1)).get("ZE-NAMEN")
    if ze is None:                      # a tile without street names (CS0U)
        return {"names": 0, "with_links": 0, "stale": 0}
    payload = ze[20:]
    return {"names": len(name_order.read_names(payload)),
            "with_links": len(name_order.association_blocks(payload)),
            "stale": len(name_order.stale_trailers(payload))}


def check_borders(view, tile: str) -> dict:
    """How a detailed tile's border nodes sit in its road network, read back from the disc
    or an overlay: {"border": all, "isolated": without a link, "isolated_higher": of those,
    the nodes that also exist at level 2 (long-distance routes enter and leave there),
    "reachable": border nodes in the largest connected part of the tile}."""
    from .geometry import GeometryDecoder
    m1 = next(m for m in view.members if m.name == tile + "_1.xac")
    g = GeometryDecoder.decode(view, m1)
    index = {p.recordOffset: i for i, p in enumerate(g.points)}
    near = collections.defaultdict(list)
    for e in g.edges:
        near[e.from_].append(e.to)
        near[e.to].append(e.from_)
    tails = {r.recordOffset: _old_tail(r) for r in g.records if r.pointIndex is not None}
    border = [index[b.recordOffset] for b in g.boundaryNodes]
    seen, largest = set(), set()
    for start in range(len(g.points)):
        if start in seen or start not in near:
            continue
        part, stack = {start}, [start]
        while stack:
            for n in near[stack.pop()]:
                if n not in part:
                    part.add(n)
                    stack.append(n)
        seen |= part
        if len(part) > len(largest):
            largest = part
    isolated = [i for i in border if i not in near]
    higher = [i for i in isolated if (lambda t: t[3] or t[4] & 0x7FFF)(tails[g.points[i].recordOffset])]
    return {"border": len(border), "isolated": len(isolated), "isolated_higher": len(higher),
            "reachable": sum(1 for i in border if i in largest)}


SIDE_SAMPLE = 40                        # native units between the points taken along an old link
SIDE_PAD = 3000             # native units: how near another tile's box has to come to count as a neighbour


def side_neighbours(disc, tile: str) -> list:
    """The members of the detailed tiles whose boxes (member header) come within
    ``SIDE_PAD`` of the tile's own (``tile_sides`` reads their roads)."""
    from struct import unpack_from
    m1 = next(m for m in disc.members if m.name == tile + "_1.xac")
    box = unpack_from(">4i", disc.read(m1.offset, 100), 84)
    out = []
    for m in disc.members:
        if m is m1 or not m.name.endswith("_1.xac"):
            continue
        b = unpack_from(">4i", disc.read(m.offset, 100), 84)
        if b[0] > box[2] + SIDE_PAD or b[2] < box[0] - SIDE_PAD or b[1] > box[3] + SIDE_PAD or b[3] < box[1] - SIDE_PAD:
            continue
        out.append(m)
    return out


def sides_stamp(disc, tile: str) -> str:
    """What ``tile_sides`` depends on: the bytes of the tile and of its
    ``side_neighbours``, and the sampling. For keys of the build cache."""
    import hashlib
    h = hashlib.sha1()
    m1 = next(m for m in disc.members if m.name == tile + "_1.xac")
    for m in [m1] + sorted(side_neighbours(disc, tile), key=lambda m: m.name):
        h.update(m.name.encode() + b"\0" + hashlib.sha1(disc.read(m.offset, m.size)).digest())
    return _stamp(SIDE_SAMPLE, SIDE_PAD, h.hexdigest())


def side_points(disc, member) -> tuple:
    """What ``tile_sides`` takes of one detailed tile, as its own or as a neighbour: (the
    places of its nodes, in their order; the points along its links, every
    ``SIDE_SAMPLE`` units; the places of its border nodes, a set)."""
    from .geometry import GeometryDecoder
    g = GeometryDecoder.decode(disc, member, plain=True)
    nodes = [(p.x, p.y) for p in g.points]
    along = []
    for e in g.edges:
        a, b = g.points[e.from_], g.points[e.to]
        n = int(max(abs(b.x - a.x), abs(b.y - a.y)) // SIDE_SAMPLE)
        along += [(a.x + (b.x - a.x) * i // (n + 1), a.y + (b.y - a.y) * i // (n + 1)) for i in range(1, n + 1)]
    pos = {p.recordOffset: p for p in g.points}
    border = {(pos[b.recordOffset].x, pos[b.recordOffset].y) for b in g.boundaryNodes}
    return nodes, along, border


def side_points_name(disc, member) -> str:
    """The name of a tile's ``side_points`` in a build cache: one file for the tile and
    for each tile it is a neighbour of."""
    import hashlib
    return "%s-%s-points" % (member.name[:-len("_1.xac")], _stamp(
        CACHE_VERSION, SIDE_SAMPLE, hashlib.sha1(disc.read(member.offset, member.size)).hexdigest()))


def tile_sides(disc, tile: str, kept=None):
    """``osm_tile.Sides`` for a tile: its own roads against those of the neighbouring
    detailed tiles. Each road counts with its nodes and with points along its links
    (every ``SIDE_SAMPLE`` units), so a point on an old road belongs to that road's tile
    also between two nodes that are far apart; border nodes, which both tiles share, are
    left out.

    The neighbours are the detailed tiles whose boxes (member header) come within
    ``SIDE_PAD`` of this tile's, not only those it shares a border node with: two tiles
    can lie side by side with no old road between them (``CZ18`` and ``CZ1B`` along a
    military area), and each would take the other's roads for its own. Points that this
    tile and a neighbour both have are left out as well, so that two tiles' sides are
    each other's reverse: a place is in one of them and not in the other.

    ``kept(name, make)``: where a tile's ``side_points`` are kept (a build cache), so
    that a tile is read once and not again for each of its neighbours (a large Polish
    tile's sides: 55 seconds for nine tiles read in full, Dec 18)."""
    from .osm_tile import Sides

    def of(m):
        return kept(side_points_name(disc, m), lambda: side_points(disc, m)) if kept else side_points(disc, m)

    def points(m, border):
        nodes, along, _ = of(m)
        return [p for p in nodes if p not in border] + along
    m1 = next(m for m in disc.members if m.name == tile + "_1.xac")
    border = of(m1)[2]
    outside = []
    for m in side_neighbours(disc, tile):
        outside += points(m, border)
    # a point that this tile and a neighbour both have (not only border nodes: the disc
    # has other nodes of two tiles at one place) says nothing about the side, and each
    # tile would count it as its own
    inside = points(m1, border)
    both = set(inside) & set(outside)
    if both:
        inside, outside = [p for p in inside if p not in both], [p for p in outside if p not in both]
    return Sides(inside, outside)


def tile_sides_whole(disc, tile: str):
    """``tile_sides`` as it was until Dec 18, each tile decoded in full: the tests'
    reference."""
    from .geometry import GeometryDecoder
    from .osm_tile import Sides

    def points(g, border):
        out = [(p.x, p.y) for p in g.points if (p.x, p.y) not in border]
        for e in g.edges:
            a, b = g.points[e.from_], g.points[e.to]
            n = int(max(abs(b.x - a.x), abs(b.y - a.y)) // SIDE_SAMPLE)
            out += [(a.x + (b.x - a.x) * i // (n + 1), a.y + (b.y - a.y) * i // (n + 1)) for i in range(1, n + 1)]
        return out
    m1 = next(m for m in disc.members if m.name == tile + "_1.xac")
    g = GeometryDecoder.decode(disc, m1)
    pos = {p.recordOffset: p for p in g.points}
    border = {(pos[b.recordOffset].x, pos[b.recordOffset].y) for b in g.boundaryNodes}
    outside = []
    for m in side_neighbours(disc, tile):
        outside += points(GeometryDecoder.decode(disc, m), border)
    inside = points(g, border)
    both = set(inside) & set(outside)
    if both:
        inside, outside = [p for p in inside if p not in both], [p for p in outside if p not in both]
    return Sides(inside, outside)
