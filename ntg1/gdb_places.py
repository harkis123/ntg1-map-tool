"""The names of settlements on the map (GDB): those destination entry has and the original
map does not show (docs/GDB-LIT.md, "Settlements").

Measured on all 383,548 settlements of V19's map (Dec 22):

* a settlement is a point whose code tells its size (``SIZES``: 0x43 from a million people
  to 0x49 below 5,000, and 0x400 more for a capital), with its name and nothing else, where
  destination entry has it, on a road;
* the settlements are the first of a tile's points, in the order of their codes, and each is
  in one tile of a layer;
* layer 0 has them all. Each layer above has those of the one below, but for the names that
  lie nearer than ``NEAREST`` to one that matters more. So a country with many settlements
  has about as many names on an overview layer as any other: 42 to 48 in 1,000 square
  kilometres on layer 2 in Poland, Germany, Slovenia and Czechia, 6 to 7 on layer 3 and 2 on
  layer 4 everywhere.

Lithuania has 7 and 2 of them on layers 3 and 4, too, but only 43, 42 and 27 on layers 0 to
2, of the 320 settlements it has there: those layers get the others by the same rules.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Optional

from .gdb import FORM_POINT, TILE_STRING_BASE, expand_tokens, parse_tile_elements, parse_tile_strings_raw
from .model import distance_m

SIZES = ((1_000_000, 0x43), (500_000, 0x44), (100_000, 0x45), (20_000, 0x46), (10_000, 0x47), (5_000, 0x48), (0, 0x49))
LAYERS = (0, 1, 2)                  # the layers that get names; the original's are full from 3 up
NEAREST = {1: 575.0, 2: 2800.0}     # metres: a name on the layer has no other nearer than this
IN_A_TILE = {0: 158, 1: 298, 2: 696}        # the most settlements in a tile of the original; one with more is divided
LIKE_M = 700.0                      # an old name this near a settlement without one may be its own, spelled otherwise


def is_settlement(code: int) -> bool:
    """Whether a point's code is a settlement's (0x4A is a quarter; V19 has none)."""
    return 0x43 <= code & 0x3FF <= 0x4A


def size_code(people: int) -> int:
    return next(code for least, code in SIZES if people >= least)


class _Near:
    """Points by grid cells at least ``metres`` wide and high anywhere on the map (a native
    unit of x is 0.48 m at its north end, 72 degrees, and 1.5 m on the equator)."""

    def __init__(self, metres: float):
        self.metres, self.wide, self.high = metres, int(metres / 0.45) + 1, int(metres) + 1
        self.cells = defaultdict(list)

    def add(self, p, what=None) -> None:
        self.cells[(p[0] // self.wide, p[1] // self.high)].append((p, what))

    def of(self, p) -> list:
        """[``what``] of the points nearer than ``metres``."""
        cx, cy = p[0] // self.wide, p[1] // self.high
        return [what for x in (cx - 1, cx, cx + 1) for y in (cy - 1, cy, cy + 1)
                for q, what in self.cells.get((x, y), ()) if distance_m(p, q) < self.metres]


def alike(a: str, b: str) -> bool:
    """Whether two names are one name spelled in two ways: a letter in five may differ
    (STUMBRIAI, STUBRIAI), besides a number at the end (KANIUKAI I), an -iskiai for -iskes
    and a municipality's title (KAZLU RUDOS SAVIVALDYBE is on the town of Kazlu Ruda)."""
    a, b = (re.sub(r"( [IVX]+| K\.| SAVIVALDYBE)+$", "", name).replace("ISKIAI", "ISKES") for name in (a, b))
    row = list(range(len(b) + 1))           # the letters to change, put in or leave out up to each of b's
    for i, x in enumerate(a, 1):
        before, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            before, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, before + (x != y))
    return row[-1] <= max(len(a), len(b)) // 5


def respelled(places: list, old: list) -> list:
    """[(name, point, the settlement's name)]: the names ``old`` of layer 0 that no settlement
    near has, but for one within ``LIKE_M`` that has no name there and is spelled almost the
    same (``alike``), the nearest pairs first. ``places``, ``old``: as for ``choose``."""
    from .lit_places import SAME_M
    there, named = (defaultdict(lambda: _Near(SAME_M)) for _ in range(2))
    for name, point, _, _ in places:
        there[name].add(point)
    for name, point in old:
        named[name].add(point)
    bare = _Near(LIKE_M)
    for place in places:
        if not named[place[0]].of(place[1]):
            bare.add(place[1], place)
    pairs = [(distance_m(point, p[1]), p[0], p[1], name, point) for name, point in old if not there[name].of(point)
             for p in bare.of(point) if alike(name, p[0])]
    out, used = [], set()
    for _, new, place, name, point in sorted(pairs):
        if not used & {(new, place), (name, point)}:
            used |= {(new, place), (name, point)}
            out.append((name, point, new))
    return out


def choose(places: list, old: dict, count: Optional[Counter] = None) -> dict:
    """{layer: [(name, code, point)]}: the names each of ``LAYERS`` gets, the places that
    matter most first. ``places``: [(name, point, rank, people)] of the country's
    settlements, ``old``: {layer: [(name, point)]} the original's names there.

    Layer 0 gets a settlement unless a name like its own is within ``lit_places.SAME_M``: it
    is the settlement's, or that of a larger one beside it (a town and the village of its
    name). A layer above gets those of layer 0 that no name it has and no larger one of the
    new ones is too near to: larger, whether that one is on the layer itself or not, which is
    what thins the original's."""
    from .lit_places import SAME_M
    count = Counter() if count is None else count
    same, out = defaultdict(lambda: _Near(SAME_M)), {0: []}
    for name, point in old.get(0, ()):
        same[name].add(point, True)
    for name, point, rank, people in sorted(places, key=lambda p: (-p[2], -p[3], p[0], p[1])):
        near = same[name].of(point)
        if near:
            count["with_a_name" if any(near) else "beside_one_of_its_name"] += 1
            continue
        same[name].add(point, False)
        out[0].append((name, size_code(people), point))
    for layer in LAYERS[1:]:
        near, larger, out[layer] = _Near(NEAREST[layer]), _Near(NEAREST[layer]), []
        for name, point in old.get(layer, ()):
            near.add(point)
        for item in out[0]:
            if not near.of(item[2]) and not larger.of(item[2]):
                out[layer].append(item)
            larger.add(item[2])
    return out


def _tiles(gdb, L, ci: int, box) -> list:
    """[(entry, bounds)] of the cluster's tiles that touch ``box``, those a build changes."""
    tiles = [(e, gdb.tile_bounds(L, e)) for e in gdb.cluster(L, ci)[0]]
    return [t for t in tiles if t[1][2] >= box[0] and t[1][0] <= box[2] and t[1][3] >= box[1] and t[1][1] <= box[3]]


def names_of(gdb, layer: int, box, workers: int = 1) -> list:
    """[(name, native point)] of the settlements on a layer of the original, in the tiles
    that touch ``box``. ``workers``: as for ``gdb_country.shield_letters``."""
    from .gdb_country import TILES_A_JOB, _cluster_jobs
    L = gdb.layer(layer)
    clusters = list(gdb.clusters_in(L, *box))

    def some(span) -> list:
        out = []
        for ci in clusters[span[0]:span[1]]:
            dictionary = gdb.cluster(L, ci)[1]
            for e, (x0, y0, _, _) in _tiles(gdb, L, ci, box):
                data = gdb.read(e.offset, e.size)
                found = [el for el in parse_tile_elements(data, e.bits) if el.form == FORM_POINT and is_settlement(el.attribute)]
                raw = parse_tile_strings_raw(data) if found else []
                for el in found:
                    i = el.name_ref - TILE_STRING_BASE
                    if 0 <= i < len(raw):
                        x, y, _ = el.points[0]
                        out.append((expand_tokens(raw[i], dictionary).decode("latin-1"),
                                    (x0 + (x << L.shift), y0 + (y << L.shift))))
        return out
    spans, weight = _cluster_jobs(L, clusters, TILES_A_JOB)
    if workers > 1 and len(spans) > 1:
        from .memory import run_forked
        parts = run_forked(some, spans, workers, size=lambda span: sum(weight[span[0]:span[1]]) << 14)
        return [name for part in parts for name in part]
    return some((0, len(clusters)))


def new_names(gdb, places: list, box, report: Optional[dict] = None, workers: int = 1) -> dict:
    """{layer: {cluster: [(name, code, native point)]}}: what the settlements ``places``
    (``choose``) that the original does not name get on the map, for
    ``gdb_country.rebuild_area`` with the same ``box``; without a code, the name that the
    original's settlement at the point gets in place of its own (``respelled``). A name with
    a letter whose byte is a token of the cluster's dictionary cannot be written there (an F
    on Lithuania's layer 2, where no name of the original has one) and is left out, as is one
    in a tile that the build does not touch. ``report`` gets the counts."""
    from .gdb_country import LAYER_CATEGORIES
    count, spelled = Counter(settlements=len(places)), defaultdict(list)
    old = {layer: names_of(gdb, layer, box, workers) for layer in LAYER_CATEGORIES}
    for name, point, new in respelled(places, old[0]):
        count["respelled"] += 1
        for layer, names in old.items():
            step, corner = 1 << gdb.layer(layer).shift, (gdb.header.min_x, gdb.header.min_y)
            at = tuple(v - (v - v0) % step for v, v0 in zip(point, corner))
            if (name, at) in names:
                names[names.index((name, at))] = (new, at)
                spelled[layer].append((new, None, at))
    chosen = choose(places, old, count)
    out = {}
    for layer in old:
        items = spelled[layer] + chosen.get(layer, [])
        L, clusters, bounds = gdb.layer(layer), defaultdict(list), {}
        for item in items:
            name, _, (x, y) = item
            ci = gdb.cluster_index_at(L, x, y)
            if ci not in bounds:
                bounds[ci] = [b for _, b in _tiles(gdb, L, ci, box)]
            if not any(b[0] <= x < b[2] and b[1] <= y < b[3] for b in bounds[ci]):
                count["outside_layer_%d" % layer] += 1
            elif any(ord(ch) in gdb.cluster(L, ci)[1] for ch in name):
                count["not_writable_layer_%d" % layer] += 1
            else:
                clusters[ci].append(item)
                if item[1] is not None:
                    count["names_layer_%d" % layer] += 1
        out[layer] = dict(clusters)
    if report is not None:
        report.update(count)
    return out
