"""The roads of rebuilt routing tiles on the map (GDB), detail layers 0-4 (ROADMAP M6).

``osm_xac.build_group`` reports the roads it built (``report[tile]["roads"]``) and the
area of each tile (``report["sides"]``). From them this module draws the map of the same
area: in every map tile over the area, the original road polylines inside the area are
taken out and the built roads are put in; areas, rail, water, borders and points stay.
Rules measured on the original (docs/GDB-LIT.md, "A country's roads"):

* layer 0 shows every road, layer 1 categories 0-3, layer 2 categories 0-2, layers 3 and
  4 categories 0-1; layers 5 and 6 (Europe at a glance) are left as they are;
* category 0 is a motorway, written without the road bit (``0x400000``); the others
  follow the functional class (1 = classes 1 and 2 ... 4 = local, 6 = restricted, 7 = no
  vehicles, with ``0x300000``); on layer 4 category 0 is class 1, motorway or not;
  ``0x800`` tunnel, ``0x1000`` bridge, ``0x2000`` ferry (a line in the category of its class,
  never a motorway; its road bit stays at category 0, too);
* one-way bits only at layer 0; from layer 1 up the shape is simplified to a few grid
  steps and short lines that touch no other are left out; from layer 2 up there are
  neither bridges nor dead ends shorter than four grid steps. (The original
  also draws a motorway's two carriageways as one line from layer 1 up; here both stay,
  which looks the same at those scales and cannot leave a gap.);
* a label is the street name, then ``~`` and a road number as ``<shield>§<number>``
  (``ROUTE D'ARLON~W§N6``, ``V§A13``); the shield letter depends on the kind of road
  number (``number_kind``) and is learnt from the original tiles of the area; from layer
  2 up only road numbers are written.
"""
from __future__ import annotations

import bisect
import heapq
import math
from array import array
import re
import unicodedata
from collections import Counter, defaultdict
from itertools import islice
from typing import Optional

from .gdb import (FORM_POINT, FORM_POLYGON, FORM_POLYLINE, NO_NAME, TILE_STRING_BASE, Element, GdbError, TileEntry,
                  expand_tokens, parse_tile_elements, parse_tile_strings_raw)
from . import gdb_areas
from .gdb_generate import LABEL_LENGTHS, ROAD, clip_polyline, encode_label
from .gdb_writer import CLUSTER_TILES, TileOver64K, encode_tile
from .gdb_places import IN_A_TILE, is_settlement, names_of, new_names
from .link_attributes import decode
from .model import PEDESTRIAN, distance_m
from .model_xac import functional_class
from .osm_tile import _BIAS
from .latin import fold

LAYER_CATEGORIES = {0: 7, 1: 3, 2: 2, 3: 1, 4: 1}       # the highest road category a layer shows
NAME_LAYERS = (0, 1)                                    # layers whose labels carry street names
PRIORITY_CAP = {2: 5, 3: 4, 4: 4}                       # highest label priority seen on these layers
SIMPLIFY_STEPS = {1: 3.0, 2: 1.0, 3: 1.0, 4: 1.0}       # shape tolerance in grid steps (layer 0: none)
SHORTEST_STEPS = 4.0                                    # shortest dead end from layer 2 up, in grid steps
TILE_BYTES, TILE_ELEMENTS = 32000, 1400                 # the original's largest tiles have 32,117 bytes and
                                                        # 1,418 elements (all 103,540 tiles of the file)
# V19's fullest screen, where four tiles meet, as (bytes, points, lines): a tile with more than a quarter of
# one of these is divided while its cluster has room, so that no screen of rebuilt tiles is fuller
SCREEN = {0: (107268, 39981, 3889), 1: (97164, 30023, 4174), 2: (83012, 28976, 3422)}
SPECK = 300.0                                           # shortest line that touches no other, from layer 1 up (units)
# Of the settlements V19 names on layer 1 in Lithuania, 58 % have a road of that layer within 300 m and 69 % within
# 500 m; with every village named, 33 and 42 %. One without a road that near gets the way to it from the layer's
# roads, by the smaller ones, to its node within WAY_REACH_M that is near the name (a metre nearer to it is worth
# WAY_NEARER on the way there)
WAY_LAYER, WAY_FREE_M, WAY_REACH_M, WAY_NEARER = 1, 300.0, 500.0, 3.0
WAY = 8                                                 # the bit of ``Segments.flags`` for it
CLASS_LAYER = 4                                         # from this layer up functional class 1 is category 0, too
CLASS_1 = 0x1                                           # a segment's bit for that class (not one of the attribute's)
FERRY = 0x2000                                          # a ferry line
KEPT_ACCENTS = "ÄÖÜ"
PLAIN_SHIELD = " "                                      # as France's D and Poland's national roads have it


def is_road(e: Element) -> bool:
    """A road polyline: categories 0-7; motorways (category 0) lack the road bit."""
    cat = e.attribute & 0xFF
    return e.form == FORM_POLYLINE and cat <= 7 and bool(e.attribute & ROAD or cat == 0)


def category(word: int, tags: Optional[dict]) -> int:
    """The road category on layers 0 to 3. Motorways (0) are told by OSM's tags; the class
    alone does not: of Lithuania's roads of class 1 the original draws 37 % as motorways,
    of Latvia's and Estonia's none, and hardly any ramp (docs/GDB-LIT.md)."""
    fc = functional_class(word)
    if fc == PEDESTRIAN:
        return 7
    highway = (tags or {}).get("highway")
    if highway == "motorway" or fc == 1 and not highway:
        return 0
    if fc <= 4:
        return max(1, fc - 1)
    return 6 if word & 2 else 4


def segment_bits(word: int, at) -> int:
    return (0x800 if at.tunnel else 0) | (0x1000 if at.bridge else 0) | (FERRY if at.ferry else 0) \
        | (CLASS_1 if functional_class(word) == 1 else 0)


def on_layer(cat: int, bits: int, layer: int) -> tuple:
    """(category, attribute bits) of a segment on a layer: from ``CLASS_LAYER`` up all roads
    of class 1 look like motorways; no bridges where there are no names."""
    if layer >= CLASS_LAYER and cat == 1 and bits & CLASS_1:
        cat = 0
    return cat, bits & ((0x1800 if layer in NAME_LAYERS else 0x800) | FERRY)


def base_attribute(cat: int, tunnel: bool, bridge: bool) -> int:
    a = cat | (0x800 if tunnel else 0) | (0x1000 if bridge else 0)
    if cat == 7:
        return a | ROAD | 0x300000
    return a if cat == 0 else a | ROAD


def display_text(name: str) -> str:
    """A name as the map writes it: upper case, without accents except Ä, Ö, Ü."""
    out = []
    for ch in name.upper().replace("’", "'").replace("‘", "'").replace("–", "-").replace("—", "-"):
        if ch in KEPT_ACCENTS or ord(ch) < 128:
            out.append(ch)
        else:
            out.append(fold(ch))
    return " ".join("".join(out).replace("~", " ").replace("§", " ").split())


def number_kind(number: str) -> str:
    """What the original chooses the shield of a road number by: the letters it starts with
    ("A" of A13), or without letters one "#" for each digit ("###" of 141, "##" of 49A):
    Estonia's roads of one, two and three digits have a shield each; Lithuania and Czechia
    have one for three digits and never write a number of four. "" for anything else."""
    m = re.match(r"([A-Z]+)[0-9]|([0-9]+)[A-Z]?$", number)
    return "" if m is None else m.group(1) or "#" * len(m.group(2))


def road_numbers(tags: Optional[dict], shields: dict) -> list:
    """The road numbers of a way that its label shows: [(shield letter, number)]. The
    original writes two at most, with one shield letter (all of V19's 1.9 million labels
    with a number, but for 280 in Portugal); here the first number's. An E number (OSM's
    ``int_ref``, or ``ref`` too) comes before the national ones if it is in ``shields``
    itself, else after them (``shield_letters``). A ``ref`` of letters alone (Denmark's ring
    roads "O") is the name of a kind in ``shields``, but no number: it is not shown."""
    tags, out = tags or {}, []
    for part in ("%s;%s" % (tags.get("ref") or "", tags.get("int_ref") or "")).split(";"):
        number = part.replace(" ", "").upper()
        kind = number_kind(number)
        letter = kind and (shields.get(number) or shields.get(kind))
        if letter and (letter, number) not in out:
            out.append((letter, number))
    out.sort(key=lambda n: 0 if number_kind(n[1]) != "E" else -1 if n[1] in shields else 1)
    return [n for n in out if n[0] == out[0][0]][:2]


def label_text(name: Optional[str], numbers: list) -> Optional[str]:
    parts = ([name] if name else []) + ["%s§%s" % n for n in numbers]
    return "~".join(parts) if parts else None


def writable_label(text: str, dictionary: dict) -> Optional[str]:
    """The label as a cluster with this token dictionary can hold it. A token's code is a
    byte that no label of the cluster had, so it can be "~", "§", a digit or a shield
    letter that only the new roads bring. ``encode_label`` leaves such a character out or
    writes it without its accent: another road's number ("e§E45" as "e§E4") or another
    country's shield ("¹§A1" as "1§A1"). Here the number gets the plain shield, or is left
    out where that does not help; without "~" the label's first part stays alone."""
    fits = lambda part: not any(ord(c) in dictionary for c in part)
    parts = []
    for part in text.split("~"):
        if part[1:2] == "§":
            part = next((p for p in (part, PLAIN_SHIELD + part[1:]) if fits(p)), None)
        if part:
            parts.append(part)
    return "~".join(parts if fits("~") else parts[:1]) or None


def _cluster_jobs(L, clusters: list, tiles_a_job: int) -> tuple:
    """(spans of ``clusters`` of about ``tiles_a_job`` tiles each, the clusters' tile counts)."""
    weight = [L.clusters[ci].tile_count for ci in clusters]
    spans, start, held = [], 0, 0
    for i, n in enumerate(weight):
        held += n
        if held >= tiles_a_job or i == len(weight) - 1:
            spans.append((start, i + 1))
            start, held = i + 1, 0
    return spans, weight


def shield_letters(gdb, box, area: "Area", layer: int = 0, workers: int = 1) -> dict:
    """{kind of road number (``number_kind``: "A", "N", "###", ...): shield letter} as the
    original writes them on the roads inside the area (the most frequent letter of each
    kind; the letters differ from country to country), and {number: letter} for the
    numbers it gives another one (Estonia's 10 and 92 are main roads, its other numbers of
    two digits are not) and for all E numbers it has where it writes a road's E number
    rather than its national one (``_e_numbers_first``). ``workers`` > 1: the clusters'
    tiles are read in that many forked processes (Germany's 10,291 tiles: five minutes in
    one loop, Dec 17)."""
    L = gdb.layer(layer)
    clusters = list(gdb.clusters_in(L, *box))

    def some(span) -> dict:
        """{(number, letter): (lines, their length)} of the clusters ``span``."""
        seen = {}
        for ci in clusters[span[0]:span[1]]:
            entries, dictionary = gdb.cluster(L, ci)
            for e in entries:
                x0, y0, x1, y1 = gdb.tile_bounds(L, e)
                if x1 < box[0] or x0 > box[2] or y1 < box[1] or y0 > box[3]:
                    continue
                data = gdb.read(e.offset, e.size)
                raw = parse_tile_strings_raw(data)
                origin = gdb.tile_origin(L, e)
                for el in parse_tile_elements(data, e.bits):
                    i = el.name_ref - TILE_STRING_BASE
                    if not is_road(el) or not 0 <= i < len(raw):
                        continue
                    text = expand_tokens(raw[i], dictionary).decode("latin-1")
                    if "§" not in text or not all(area.inside((origin[0] + (x << L.shift), origin[1] + (y << L.shift)))
                                                  for x, y, _ in el.points):
                        continue
                    length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(el.points, el.points[1:]))
                    for part in text.split("~"):
                        if part[1:2] == "§" and number_kind(part[2:]):
                            n, whole = seen.get((part[2:], part[0]), (0, 0))
                            seen[part[2:], part[0]] = n + 1, whole + round(length)
        return seen
    spans, weight = _cluster_jobs(L, clusters, TILES_A_JOB)
    if workers > 1 and len(spans) > 1:
        from .memory import run_forked
        parts = run_forked(some, spans, workers, size=lambda span: sum(weight[span[0]:span[1]]) << 14)
    else:
        parts = [some((0, len(clusters)))]
    numbers, kinds, lengths = defaultdict(Counter), defaultdict(Counter), Counter()
    for part in parts:                      # in the clusters' order: a letter counted first stays first
        for (number, letter), (n, length) in part.items():
            numbers[number][letter] += n
            kinds[number_kind(number)][letter] += n
            lengths[number] += length
    out = {kind: c.most_common(1)[0][0] for kind, c in kinds.items()}
    e_first = _e_numbers_first(lengths)
    for number, c in numbers.items():
        letter, kind = c.most_common(1)[0][0], number_kind(number)
        its_own = e_first if kind == "E" else letter != out[kind]
        if its_own:
            out[number] = letter
    return out


def _e_numbers_first(lengths: dict) -> bool:
    """Whether the original writes the E number of a road that has a national one too, from
    {number: length of its lines}. Where it does, the lines of an E number are 5 to 20
    times as long as those of another number (Lithuania 358 km against 37); elsewhere an E
    number stands only on pieces without another (Czechia 3 km against 45; Luxembourg 9
    against 13, the closest)."""
    e, other = ([n for number, n in lengths.items() if (number_kind(number) == "E") == want] for want in (True, False))
    return sum(e) * len(other) > 2 * sum(other) * len(e)


class Area:
    """The ground of the rebuilt tiles: a point belongs to it when one of the tiles'
    ``osm_tile.Sides`` (the nearest old road) says so. Away from the edge of a tile the
    answer comes from the cells around the point: old roads of the tile within a cell,
    and none of another tile within three.

    Memory (Benelux map, Dec 12): the answers are kept per grid cell for all tiles at
    once, not per tile and cell (a point outside the area asked every tile, 123 for
    Benelux, and each kept its answer), and both that and the answers per point are
    emptied when they reach ``CACHE_LIMIT`` entries: the map asks for every point of
    every old road in five layers. The answers are the same (``inside`` of a tile has no
    state), only asked again."""

    CACHE_LIMIT = 1 << 20

    def __init__(self, sides: list):
        self.sides = []                     # the halves of a split tile are the tile's whole area
        for s in sides:
            while hasattr(s, "base"):       # a piece of a split tile (split again: a piece of a piece)
                s = s.base
            if not any(s is x for x in self.sides):
                self.sides.append(s)
        self.cache = {}
        # per cell size of the tiles (one in practice): the tiles by the blocks of 64 x 64
        # cells that the box of their cells touches (three cells wider), and the answers
        # per cell. Which tiles have points in a cell is read from the tiles' own sorted
        # cells (``Sides.keys``, ``flags``): a dictionary of every cell of every tile took
        # GBs for a country (Germany: 30 million cells)
        self.blocks, self.answers = {}, {}
        for k, s in enumerate(self.sides):
            blocks = self.blocks.setdefault(s.cell, {})
            self.answers.setdefault(s.cell, {})
            if not len(s.keys):
                continue
            rows = [key & 0xffffffff for key in s.keys]
            gx0, gx1 = (s.keys[0] >> 32) - _BIAS, (s.keys[-1] >> 32) - _BIAS
            gy0, gy1 = min(rows) - _BIAS, max(rows) - _BIAS
            for bx in range((gx0 - 3) >> 6, ((gx1 + 3) >> 6) + 1):
                for by in range((gy0 - 3) >> 6, ((gy1 + 3) >> 6) + 1):
                    blocks.setdefault((bx, by), []).append(k)

    def _around(self, size: int, cell: tuple):
        """True: a tile has only its own roads near the cell; else the tiles whose
        ``inside`` decides (old roads of their own and others' near the cell)."""
        cx, cy = cell
        wide, near = {}, {}
        for k in self.blocks[size].get((cx >> 6, cy >> 6), ()):
            keys, flags = self.sides[k].keys, self.sides[k].flags
            n, w, n_near = len(keys), 0, 0
            for gx in range(cx - 3, cx + 4):
                # the seven cells of a column lie together in the sorted keys
                first = (gx + _BIAS) << 32 | (cy - 3 + _BIAS)
                i = bisect.bisect_left(keys, first)
                close = -1 <= gx - cx <= 1
                while i < n:
                    row = keys[i] - first
                    if row > 6:
                        break
                    w |= flags[i]
                    if close and 2 <= row <= 4:
                        n_near |= flags[i]
                    i += 1
            if w:
                wide[k] = w
            if n_near:
                near[k] = n_near
        look = []
        for k in sorted(wide):
            w = wide[k]
            if near.get(k) and w in (1, 2):
                if w == 1:
                    return True
            else:
                look.append(k)
        return tuple(look)

    def inside(self, p) -> bool:
        key = (int(p[0]), int(p[1]))
        hit = self.cache.get(key)
        if hit is None:
            hit = False
            for size, answers in self.answers.items():
                cell = (key[0] // size, key[1] // size)
                a = answers.get(cell)
                if a is None:
                    if len(answers) >= self.CACHE_LIMIT:
                        answers.clear()
                    a = answers[cell] = self._around(size, cell)
                if a is True or any(self.sides[k].inside(key) for k in a):
                    hit = True
                    break
            if len(self.cache) >= self.CACHE_LIMIT:
                self.cache.clear()
            self.cache[key] = hit
        return hit


# -- the roads as lines ---------------------------------------------------------------------

def segments(roads: list, shields: dict) -> list:
    """Built roads -> [(a, b, category, attribute bits, sign, name, numbers, roundabout,
    ramp, extra)]; ``sign`` is +1 for one-way from a to b, -1 the other way, 0 for both
    ways; ``extra`` marks the roads only the map has (``left_out_segments``)."""
    out = []
    names, numbers = {}, {}                 # one string and one tuple for each name and ref (memory)
    for a, b, word, pair, tags in roads:
        if a == b:
            continue
        at = decode(word, pair)
        cat = category(word, tags)
        sign = {"forward": 1, "backward": -1}.get(at.direction, 0)
        raw = tags.get("name") if tags else None
        if raw not in names:
            names[raw] = (display_text(raw) if raw else None) or None
        ref = (tags.get("ref"), tags.get("int_ref")) if tags else None
        if ref not in numbers:
            numbers[ref] = tuple(road_numbers(tags, shields))
        ramp = bool(at.ramp) or str((tags or {}).get("highway", "")).endswith("_link")
        out.append((a, b, cat, segment_bits(word, at), sign, names[raw], numbers[ref], bool(at.roundabout), ramp, False))
    return _even_categories(out)


def _even_categories(segs: list) -> list:
    """A numbered road in one category along its whole length: the category most of its
    length has, where a piece has a lower one. (The classes of rebuilt tiles change along
    a road where a piece has no old road under it; on the overview layers that would be a
    gap.) A road that is mostly motorway, as many an E road, lifts its other pieces to
    category 1 only: they are no motorway, and every layer has category 1."""
    length = defaultdict(Counter)
    for a, b, cat, bits, sign, name, numbers, roundabout, ramp, extra in segs:
        if not ramp:
            for n in numbers:
                length[n][cat] += math.hypot(b[0] - a[0], b[1] - a[1])
    usual = {n: max(1, c.most_common(1)[0][0]) for n, c in length.items()}
    out = []
    for s in segs:
        best = min([s[2]] + [usual[n] for n in s[6] if n in usual and not s[8]])
        out.append(s if best == s[2] or s[2] == 7 else s[:2] + (best,) + s[3:])
    return out


def left_out_segments(osm, area: Area, taken=None) -> list:
    """Roads of the extract inside the area that the routing tiles leave out and the map
    still draws: pedestrian streets (category 7), and as restricted local roads (category
    6) the service roads other than parking aisles and driveways and the paved tracks
    (``osm_tile.minor_roads``), which the original map has as roads. ``taken``: the test
    for the ways the routing tiles were built with (their ``include``); those are not
    drawn a second time."""
    return left_out_of(((tags, [osm.nodes[n] for n in refs if n in osm.nodes]) for tags, refs in osm.ways.values()
                        if map_only(tags, taken)), area, taken)


def map_only(tags: dict, taken=None) -> bool:
    """Whether the way is one the map draws and the routing tiles (``taken``) leave out
    (``left_out_segments``)."""
    from .osm_tile import minor_roads
    if tags.get("area") == "yes" or (taken is not None and taken(tags)):
        return False
    return tags.get("highway") == "pedestrian" or minor_roads(tags)


def left_out_of(ways, area: Area, taken=None) -> list:
    """``left_out_segments`` for ``ways``: (tags, [(lon, lat) of the way's nodes]) of an
    extract's ways in its order (those not ``map_only`` are passed over)."""
    from .model import native
    from .osm_tile import minor_roads
    out, names = [], {}
    for tags, places in ways:
        kind = tags.get("highway")
        if tags.get("area") == "yes" or (taken is not None and taken(tags)):
            continue
        if kind == "pedestrian":
            cat = 7
        elif minor_roads(tags):
            cat = 6
        else:
            continue
        pts = [native(*xy) for xy in places]
        raw = tags.get("name")
        if raw not in names:                # one string for each name (memory)
            names[raw] = (display_text(raw) if raw else None) or None
        name = names[raw]
        on = lambda key: tags.get(key) not in (None, "no")
        bits = (0x800 if on("tunnel") else 0) | (0x1000 if on("bridge") else 0)
        for a, b in zip(pts, pts[1:]):
            if a != b and area.inside(a) and area.inside(b):
                out.append((a, b, cat, bits, 0, name or None, (), False, False, True))
    return out


def chains(segs: list, with_direction: bool) -> list:
    """Join segments end to end: [(category, bits, sign, name, numbers, [points], extra)].
    A line runs on through a node where two ends of its kind (category, tunnel or bridge,
    name, road numbers) meet, whatever else joins there: a street is one line across its
    side streets. Where more than two of a kind meet (a fork), the straightest pairs run
    on, if they are within 60 degrees of straight."""
    key = [(s[2], s[3], s[5], s[6], s[9]) for s in segs]
    at = defaultdict(list)
    for i, s in enumerate(segs):
        at[s[0]].append(i)
        at[s[1]].append(i)
    partner = {}                            # (segment, node) -> the segment that continues it
    for n, ends in at.items():
        kinds = defaultdict(list)
        for i in ends:
            kinds[key[i]].append(i)
        for group in kinds.values():
            if len(group) < 2 or len(set(group)) != len(group):
                continue

            def agree(i, j):
                # one runs into n, the other out of it: the signs agree when both run the same way
                di = segs[i][4] if segs[i][1] == n else -segs[i][4]
                dj = segs[j][4] if segs[j][0] == n else -segs[j][4]
                return not with_direction or di == dj
            if len(group) == 2:
                pairs = [tuple(group)] if agree(*group) else []
            else:
                def away(i):            # unit vector from n along the segment
                    o = segs[i][1] if segs[i][0] == n else segs[i][0]
                    d = math.hypot(o[0] - n[0], o[1] - n[1]) or 1.0
                    return (o[0] - n[0]) / d, (o[1] - n[1]) / d
                dirs = {i: away(i) for i in group}
                ranked = sorted((dirs[i][0] * dirs[j][0] + dirs[i][1] * dirs[j][1], i, j)
                                for a, i in enumerate(group) for j in group[a + 1:] if agree(i, j))
                pairs, taken = [], set()
                for cos, i, j in ranked:
                    if cos > -0.5:
                        break
                    if i not in taken and j not in taken:
                        pairs.append((i, j))
                        taken.update((i, j))
            for i, j in pairs:
                partner[(i, n)], partner[(j, n)] = j, i

    used = [False] * len(segs)
    out = []

    def walk(i, start):
        pts, sign, n = [start], None, start
        while True:
            used[i] = True
            a, b = segs[i][0], segs[i][1]
            along = a == n
            n = b if along else a
            pts.append(n)
            if sign is None:
                sign = segs[i][4] if along else -segs[i][4]
            j = partner.get((i, n))
            if j is None or used[j]:
                break
            i = j
        return pts, sign

    for i, s in enumerate(segs):
        if used[i]:
            continue
        for start in (s[0], s[1]):
            if (i, start) not in partner:
                pts, sign = walk(i, start)
                out.append((s[2], s[3], sign if with_direction else 0, s[5], s[6], pts, s[9]))
                break
    for i, s in enumerate(segs):            # rings without an end
        if not used[i]:
            pts, sign = walk(i, s[0])
            out.append((s[2], s[3], sign if with_direction else 0, s[5], s[6], pts, s[9]))
    # no line passes a point twice: the original map has no closed road line and none that
    # touches itself (a roundabout is two or more open lines between its arms)
    joins = {n for n, ends in at.items() if len(ends) > 2}
    return [l[:5] + (pts, l[6]) for l in out for pts in open_lines(l[5], joins)]


def open_lines(points: list, joins=()) -> list:
    """The line as pieces none of which passes a point twice, in the same order. A loop
    (a roundabout, a street that comes back to itself) is cut in two: at a point where
    other roads join (``joins``), near its middle if there is a choice; a ring that is a
    loop from end to end starts at such a point, too."""
    out, cur, seen = [], [points[0]], {points[0]: 0}
    for p in points[1:]:
        if p not in seen:
            seen[p] = len(cur)
            cur.append(p)
            continue
        if p == cur[-1]:
            continue
        k = seen[p]
        if k:
            out.append(cur[:k + 1])
        ring = cur[k:]                      # the loop, from p round to the point before p
        if k == 0 and p == points[-1] and len(points) == len(cur) + 1:
            first = next((i for i, q in enumerate(ring) if q in joins), 0)
            ring = ring[first:] + ring[:first]
        n = len(ring)
        cut = min(range(1, n), key=lambda i: (ring[i] not in joins, abs(i - n / 2)))
        out.append(ring[:cut + 1])
        cur = ring[cut:] + ring[:1]
        seen = {q: i for i, q in enumerate(cur)}
    if len(cur) > 1:
        out.append(cur)
    return out


def simplify(points: list, tol: float) -> list:
    """Douglas-Peucker in native units (about a metre here), end points kept."""
    if tol <= 0 or len(points) < 3:
        return list(points)
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi - lo < 2:
            continue
        (ax, ay), (bx, by) = points[lo], points[hi]
        dx, dy = bx - ax, by - ay
        ll = dx * dx + dy * dy
        worst, at = -1.0, None
        for k in range(lo + 1, hi):
            px, py = points[k]
            if ll == 0:
                d = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / ll))
                d = (ax + t * dx - px) ** 2 + (ay + t * dy - py) ** 2
            if d > worst:
                worst, at = d, k
        if worst > tol * tol:
            keep[at] = True
            stack += [(lo, at), (at, hi)]
    return [p for p, k in zip(points, keep) if k]


def _without_loose_ends(lines: list, shortest: float, speck: float) -> list:
    """Without the lines that would only be dots: those shorter than ``speck`` that touch
    no other line, and dead ends shorter than ``shortest``. A short line between two
    others stays, so that no road gets a gap."""
    used = Counter(p for l in lines for p in set(l[5]))
    out = []
    for l in lines:
        pts = l[5]
        free = (used[pts[0]] == 1) + (used[pts[-1]] == 1)
        length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
        if (free == 2 and length < speck) or (free and length < shortest):
            continue
        out.append(l)
    return out


# -- the same in arrays, for a country ---------------------------------------------------------
#
# A country's segments as a list of tuples, and the dictionaries ``chains`` joins them with,
# are most of what the map stage holds: 5 GB for Poland's 6.3 million built roads (Dec 16),
# three to four times that for Germany. ``Segments`` keeps them in arrays, and
# ``layer_lines`` of a ``Segments`` chains them by numbers (``packed_chains``) and gives its
# lines as ``Lines``, in arrays too. The list forms above stay as they are: they are the
# references the tests compare the packed forms with, line for line.

_NX = 1 << 32                   # a point as one number: x * _NX + y + _NY
_NY = 1 << 31


class Segments:
    """``segments``' list in arrays: 29 bytes a segment, where a tuple with its two points
    takes about 380. It reads like the list (length, index, iteration give the same
    tuples) and grows by ``append`` and ``extend``."""

    def __init__(self, items=()):
        self.ax, self.ay, self.bx, self.by = array("i"), array("i"), array("i"), array("i")
        self.cat, self.sign, self.bits = array("b"), array("b"), array("H")
        self.flags = array("B")                 # 1 roundabout, 2 ramp, 4 extra (the map's only), 8 ``WAY``
        self.name, self.numbers = array("I"), array("I")        # places in ``names``, ``number_sets``
        self.names, self._names = [None], {None: 0}
        self.number_sets, self._number_sets = [()], {(): 0}
        self.extend(items)

    def append(self, segment: tuple) -> None:
        (ax, ay), (bx, by), cat, bits, sign, name, numbers, roundabout, ramp, extra = segment
        n = self._names.get(name)
        if n is None:
            n = self._names[name] = len(self.names)
            self.names.append(name)
        numbers = tuple(numbers)
        k = self._number_sets.get(numbers)
        if k is None:
            k = self._number_sets[numbers] = len(self.number_sets)
            self.number_sets.append(numbers)
        self.ax.append(ax)
        self.ay.append(ay)
        self.bx.append(bx)
        self.by.append(by)
        self.cat.append(cat)
        self.sign.append(sign)
        self.bits.append(bits)
        self.flags.append((1 if roundabout else 0) | (2 if ramp else 0) | (4 if extra else 0))
        self.name.append(n)
        self.numbers.append(k)

    def extend(self, segments) -> None:
        for s in segments:
            self.append(s)

    def __len__(self) -> int:
        return len(self.cat)

    def __getitem__(self, i: int) -> tuple:
        f = self.flags[i]
        return ((self.ax[i], self.ay[i]), (self.bx[i], self.by[i]), self.cat[i], self.bits[i], self.sign[i],
                self.names[self.name[i]], self.number_sets[self.numbers[i]], bool(f & 1), bool(f & 2), bool(f & 4))

    def __iter__(self):
        return (self[i] for i in range(len(self)))

    def even_categories(self, start: int = 0) -> None:
        """``_even_categories`` of the segments from ``start``, in place."""
        ax, ay, bx, by, cat, flags = self.ax, self.ay, self.bx, self.by, self.cat, self.flags
        length = defaultdict(Counter)
        for i, k in islice(enumerate(self.numbers), start, None):
            if k and not flags[i] & 2:
                d = math.hypot(bx[i] - ax[i], by[i] - ay[i])
                for n in self.number_sets[k]:
                    length[n][cat[i]] += d
        usual = {n: max(1, c.most_common(1)[0][0]) for n, c in length.items()}
        lowest = [min([8] + [usual[n] for n in numbers if n in usual]) for numbers in self.number_sets]
        for i, k in islice(enumerate(self.numbers), start, None):
            if k and not flags[i] & 2 and lowest[k] < cat[i] != 7:
                cat[i] = lowest[k]


def packed_segments(roads, shields: dict, out: Optional[Segments] = None) -> Segments:
    """``segments`` of built roads as ``Segments``; the roads are read one after another
    (an iterator will do: a country's are never one list). ``out``: another country's
    segments, to add these to."""
    out = Segments() if out is None else out
    start = len(out)
    names, numbers = {}, {}
    for a, b, word, pair, tags in roads:
        if a == b:
            continue
        at = decode(word, pair)
        cat = category(word, tags)
        sign = {"forward": 1, "backward": -1}.get(at.direction, 0)
        raw = tags.get("name") if tags else None
        if raw not in names:
            names[raw] = (display_text(raw) if raw else None) or None
        ref = (tags.get("ref"), tags.get("int_ref")) if tags else None
        if ref not in numbers:
            numbers[ref] = tuple(road_numbers(tags, shields))
        ramp = bool(at.ramp) or str((tags or {}).get("highway", "")).endswith("_link")
        out.append((a, b, cat, segment_bits(word, at), sign, names[raw], numbers[ref], bool(at.roundabout), ramp, False))
    out.even_categories(start)
    return out


def _nodes(S: Segments, sel) -> array:
    """The nodes of the segments ``sel``, as numbers, in order: sorted a slice of the range at a time."""
    parts = defaultdict(lambda: array("q"))
    for i in sel:
        for v in (S.ax[i] * _NX + S.ay[i] + _NY, S.bx[i] * _NX + S.by[i] + _NY):
            parts[v >> 42].append(v)
    nodes = array("q")
    for part in sorted(parts):
        nodes.extend(sorted(set(parts.pop(part))))
    return nodes


def _ends(A: array, B: array, count: int) -> tuple:
    """(first, ends): the segments k that have an end at node n are ends[first[n]:first[n + 1]], as they came."""
    first = array("I", bytes(4 * (count + 1)))
    for n in A:
        first[n + 1] += 1
    for n in B:
        first[n + 1] += 1
    for n in range(count):
        first[n + 1] += first[n]
    fill, ends = array("I", first[:count]), array("I", bytes(8 * len(A)))
    for k in range(len(A)):
        for n in (A[k], B[k]):
            ends[fill[n]] = k
            fill[n] += 1
    return first, ends


def ways_to(S: Segments, places: list, report: Optional[Counter] = None) -> None:
    """Marks (``WAY``) the segments by which the settlements at ``places`` (native points) are
    reached from the roads ``WAY_LAYER`` shows, where none of these is within ``WAY_FREE_M``: from
    each the shortest way, together a forest, so that villages one after another share theirs.
    Residential streets and tracks count one and a half times; ferries, foot paths and roads that
    only the map has are no way. ``report`` gets the counts."""
    report = Counter() if report is None else report
    least = LAYER_CATEGORIES[WAY_LAYER]
    sel = array("I", (i for i, c in enumerate(S.cat) if c < 7 and not S.bits[i] & FERRY and not S.flags[i] & 4))
    if not sel or not places:
        return
    ax, ay, bx, by = S.ax, S.ay, S.bx, S.by
    unit = 111320 * 0.000009
    east = lambda y: 111320 / 72000 * math.cos(math.radians(y * 0.000009))
    size = lambda i: math.hypot((bx[i] - ax[i]) * east(ay[i]), (by[i] - ay[i]) * unit)
    # the places without a road of the layer near them
    cell = int(WAY_REACH_M / unit) + 1
    wide = lambda y: int(WAY_REACH_M / east(y + cell)) + 1       # of a cell east-west: at the latitude of its row
    column = lambda x, row: x // wide(row * cell)
    wanted = defaultdict(list)                                  # cell -> the places it is in reach of
    for k, (x, y) in enumerate(places):
        for row in range(y // cell - 1, y // cell + 2):
            for col in range(column(x, row) - 1, column(x, row) + 2):
                wanted[col, row].append(k)
    near = bytearray(len(places))
    for i in sel:
        if S.cat[i] > least:
            continue
        x0, y0, x1, y1 = ax[i], ay[i], bx[i], by[i]
        touched = {k for row in range(min(y0, y1) // cell, max(y0, y1) // cell + 1)
                   for col in range(column(min(x0, x1), row), column(max(x0, x1), row) + 1) for k in wanted.get((col, row), ())}
        for k in touched:
            if not near[k]:
                x, y = places[k]
                e = east(y)
                dx, dy, px, py = (x1 - x0) * e, (y1 - y0) * unit, (x - x0) * e, (y - y0) * unit
                t = max(0.0, min(1.0, (px * dx + py * dy) / ((dx * dx + dy * dy) or 1.0)))
                near[k] = math.hypot(px - t * dx, py - t * dy) <= WAY_FREE_M
    nodes = _nodes(S, sel)
    A = array("I", (bisect.bisect_left(nodes, ax[i] * _NX + ay[i] + _NY) for i in sel))
    B = array("I", (bisect.bisect_left(nodes, bx[i] * _NX + by[i] + _NY) for i in sel))
    first, ends = _ends(A, B, len(nodes))
    # from the layer's roads outwards
    far, back = array("d", [math.inf]) * len(nodes), array("i", [-1]) * len(nodes)
    for k, i in enumerate(sel):
        if S.cat[i] <= least:
            far[A[k]] = far[B[k]] = 0.0
    heap = [(0.0, n) for n, d in enumerate(far) if d == 0.0 and any(S.cat[sel[k]] > least for k in ends[first[n]:first[n + 1]])]
    while heap:
        d, n = heapq.heappop(heap)
        if d > far[n]:
            continue
        for k in ends[first[n]:first[n + 1]]:
            i = sel[k]
            other = B[k] if A[k] == n else A[k]
            there = d + size(i) * (1.5 if S.cat[i] == 6 else 1.0)
            if there < far[other]:
                far[other], back[other] = there, k
                heapq.heappush(heap, (there, other))
    # each place's node, and back from there
    best = {}
    for n, v in enumerate(nodes):
        if far[n] < math.inf:
            x, y = v >> 32, (v & 0xFFFFFFFF) - _NY
            for k in wanted.get((column(x, y // cell), y // cell), ()):
                if not near[k]:
                    off = math.hypot((x - places[k][0]) * east(places[k][1]), (y - places[k][1]) * unit)
                    if off <= WAY_REACH_M:
                        best[k] = min(best.get(k, (math.inf, 0)), (WAY_NEARER * off + far[n], n))
    metres = 0.0
    for _, n in best.values():
        while back[n] >= 0:
            k = back[n]
            if S.flags[sel[k]] & WAY:
                break
            S.flags[sel[k]] |= WAY
            metres += size(sel[k])
            n = B[k] if A[k] == n else A[k]
    report.update(places=len(places), with_a_road=sum(near), joined=len(best),
                  without=len(places) - sum(near) - len(best), km=round(metres / 1000))


class _Joins:
    """The nodes where more than two segment ends meet, for ``open_lines``."""
    __slots__ = ("first",)

    def __init__(self, first):
        self.first = first

    def __contains__(self, n: int) -> bool:
        return self.first[n + 1] - self.first[n] > 2


class _Chains:
    """``chains``' lines with their points as numbers of nodes: iterating gives the lines
    as ``chains`` gives them."""

    def __init__(self, segments: Segments, kinds: list, nodes):
        self.segments, self.kinds, self.nodes = segments, kinds, nodes
        self.kind, self.sign = array("I"), array("b")
        self.end = array("Q", [0])              # line i: points[end[i]:end[i + 1]]
        self.points = array("I")

    def add(self, kind: int, sign: int, points) -> None:
        self.kind.append(kind)
        self.sign.append(sign)
        self.points.extend(points)
        self.end.append(len(self.points))

    def __len__(self) -> int:
        return len(self.kind)

    def __iter__(self):
        S, nodes, points, end = self.segments, self.nodes, self.points, self.end
        for i, k in enumerate(self.kind):
            cat, bits, name, numbers, extra = self.kinds[k]
            pts = [(v >> 32, (v & 0xFFFFFFFF) - _NY) for v in map(nodes.__getitem__, points[end[i]:end[i + 1]])]
            yield cat, bits, self.sign[i], S.names[name], S.number_sets[numbers], pts, bool(extra)

    def without_loose_ends(self, shortest: float, speck: float) -> "_Chains":
        """``_without_loose_ends``."""
        nodes, points, end = self.nodes, self.points, self.end
        used = array("I", bytes(4 * len(nodes)))
        for i in range(len(self)):
            for p in set(points[end[i]:end[i + 1]]):
                used[p] += 1
        out = _Chains(self.segments, self.kinds, nodes)
        for i in range(len(self)):
            ids = points[end[i]:end[i + 1]]
            free = (used[ids[0]] == 1) + (used[ids[-1]] == 1)
            if free:
                pts = [(v >> 32, (v & 0xFFFFFFFF) - _NY) for v in map(nodes.__getitem__, ids)]
                length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
                if (free == 2 and length < speck) or length < shortest:
                    continue
            out.add(self.kind[i], self.sign[i], ids)
        return out


def packed_chains(S: Segments, limit: int = 127, plain: bool = False, with_direction: bool = True,
                  layer: Optional[int] = None) -> _Chains:
    """``chains`` of the segments of ``S`` with a category up to ``limit``; ``plain``:
    without street names and bridges, as ``layer_lines`` chains the layers that write
    none; ``layer``: with the category and bits they have there (``on_layer``), and on
    ``WAY_LAYER`` with the ways to the settlements (``ways_to``), in the least category the
    layer shows and without a name. The same
    lines in the same order, joined by numbers: a segment's kind and its two nodes are
    numbers, the ends at a node lie together in one array, and each end's partner is a
    place in another."""
    ax, ay, bx, by, sign = S.ax, S.ay, S.bx, S.by, S.sign
    way = WAY if layer == WAY_LAYER else 0
    sel = array("I", (i for i, c in enumerate(S.cat) if c <= limit or S.flags[i] & way))
    m = len(sel)
    kinds, kind_of, kind = [], {}, array("I")
    for i in sel:
        shown = S.cat[i] <= limit
        cat, bits = min(S.cat[i], limit), S.bits[i]
        if layer is not None:
            cat, bits = on_layer(cat, bits, layer)
        k = (cat, bits & ~0x1000 if plain else bits, S.name[i] if shown and not plain else 0, S.numbers[i],
             S.flags[i] & 4 or not shown)               # a way is the map's only, and the first to go from a full tile
        at = kind_of.get(k)
        if at is None:
            at = kind_of[k] = len(kinds)
            kinds.append(k)
        kind.append(at)
    del kind_of
    nodes = _nodes(S, sel)
    A = array("I", (bisect.bisect_left(nodes, ax[i] * _NX + ay[i] + _NY) for i in sel))
    B = array("I", (bisect.bisect_left(nodes, bx[i] * _NX + by[i] + _NY) for i in sel))
    count = len(nodes)
    first, ends = _ends(A, B, count)
    pa, pb = array("i", [-1]) * m, array("i", [-1]) * m        # the segment that continues k at its a, its b
    for n in range(count):
        lo, hi = first[n], first[n + 1]
        if hi - lo < 2:
            continue
        groups = defaultdict(list)
        for k in ends[lo:hi]:
            groups[kind[k]].append(k)
        for group in groups.values():
            if len(group) < 2 or len(set(group)) != len(group):
                continue

            def agree(i, j):
                # one runs into n, the other out of it: the signs agree when both run the same way
                di = sign[sel[i]] if B[i] == n else -sign[sel[i]]
                dj = sign[sel[j]] if A[j] == n else -sign[sel[j]]
                return not with_direction or di == dj
            if len(group) == 2:
                pairs = [tuple(group)] if agree(*group) else []
            else:
                nx, ny = nodes[n] >> 32, (nodes[n] & 0xFFFFFFFF) - _NY

                def away(i):            # unit vector from n along the segment
                    v = nodes[B[i] if A[i] == n else A[i]]
                    ox, oy = v >> 32, (v & 0xFFFFFFFF) - _NY
                    d = math.hypot(ox - nx, oy - ny) or 1.0
                    return (ox - nx) / d, (oy - ny) / d
                dirs = {i: away(i) for i in group}
                ranked = sorted((dirs[i][0] * dirs[j][0] + dirs[i][1] * dirs[j][1], i, j)
                                for a, i in enumerate(group) for j in group[a + 1:] if agree(i, j))
                pairs, taken = [], set()
                for cos, i, j in ranked:
                    if cos > -0.5:
                        break
                    if i not in taken and j not in taken:
                        pairs.append((i, j))
                        taken.update((i, j))
            for i, j in pairs:
                for k, other in ((i, j), (j, i)):
                    if A[k] == n:
                        pa[k] = other
                    else:
                        pb[k] = other
    del ends

    used = bytearray(m)
    out = _Chains(S, kinds, nodes)
    # no line passes a point twice: the original map has no closed road line and none that
    # touches itself (a roundabout is two or more open lines between its arms)
    joins = _Joins(first)

    def walk(i, n):
        pts, way = [n], None
        while True:
            used[i] = 1
            along = A[i] == n
            n = B[i] if along else A[i]
            pts.append(n)
            if way is None:
                way = sign[sel[i]] if along else -sign[sel[i]]
            j = pb[i] if along else pa[i]
            if j < 0 or used[j]:
                break
            i = j
        return pts, way

    rings = []
    for i in range(m):
        if used[i]:
            continue
        for start, partner in ((A[i], pa[i]), (B[i], pb[i])):
            if partner < 0:
                pts, way = walk(i, start)
                for piece in open_lines(pts, joins):
                    out.add(kind[i], way if with_direction else 0, piece)
                break
        else:
            rings.append(i)
    for i in rings:                         # rings without an end
        if not used[i]:
            pts, way = walk(i, A[i])
            for piece in open_lines(pts, joins):
                out.add(kind[i], way if with_direction else 0, piece)
    return out


class Lines:
    """A layer's lines, [(attribute, label or None, [points], extra)], in arrays: 8 bytes a
    point. Reads like the list."""

    def __init__(self, items=()):
        self.attribute, self.text, self.extra = array("I"), array("I"), array("B")
        self.end = array("Q", [0])              # line i: its points are flat[2 * end[i]:2 * end[i + 1]]
        self.flat = array("i")
        self.texts, self._texts = [None], {None: 0}
        for item in items:
            self.append(item)

    def append(self, line: tuple) -> None:
        attribute, text, points, extra = line
        t = self._texts.get(text)
        if t is None:
            t = self._texts[text] = len(self.texts)
            self.texts.append(text)
        self.attribute.append(attribute)
        self.text.append(t)
        self.extra.append(1 if extra else 0)
        for p in points:
            self.flat.extend(p)
        self.end.append(len(self.flat) // 2)

    def __len__(self) -> int:
        return len(self.attribute)

    def __getitem__(self, i: int) -> tuple:
        flat = self.flat[2 * self.end[i]:2 * self.end[i + 1]]
        return (self.attribute[i], self.texts[self.text[i]], list(zip(flat[::2], flat[1::2])), bool(self.extra[i]))

    def __iter__(self):
        return (self[i] for i in range(len(self)))

    def points(self) -> int:
        return len(self.flat) // 2


def street_lengths(lines) -> array:
    """For each of the lines ``layer_lines`` chains, the metres of the street it belongs to: of
    the lines with its label that touch or come within ``JOIN_M`` of each other (0 without
    a label). On V19 a label's priority follows the length of the one street: of Lithuania's
    LIEPU GATVE, 330 streets in as many villages, 12 lines have priority 7. By the length
    of all of them each had it, as 29 % of the lines of the country's local roads (V19: 1 %),
    and the unit had thirty times the labels of first importance to place."""
    from .lit_update import JOIN_M
    from .street_records import pieces
    texts, which, ends, metres = {None: 0}, array("i"), array("i"), array("d")
    for _, _, _, name, numbers, pts, _ in lines:
        text = label_text(name, list(numbers)) or None
        which.append(texts.setdefault(text, len(texts)))
        ends.extend((*pts[0], *pts[-1]))
        metres.append(sum(distance_m(a, b) for a, b in zip(pts, pts[1:])) if text else 0.0)
    out, k = array("d", metres), 0
    order = sorted((i for i in range(len(which)) if which[i]), key=which.__getitem__)
    while k < len(order):
        stop = k + 1
        while stop < len(order) and which[order[stop]] == which[order[k]]:
            stop += 1
        if stop - k > 1:
            for street in pieces({i: ((ends[4 * i], ends[4 * i + 1]), (ends[4 * i + 2], ends[4 * i + 3])) for i in order[k:stop]}, JOIN_M):
                total = sum(metres[i] for i in street)
                for i in street:
                    out[i] = total
        k = stop
    return out


def layer_lines(segs, layer: int, shift: int):
    """The lines of one layer in native units: [(attribute, label or None, [points], extra)].
    Of ``Segments`` (a country's): the same lines as ``Lines``, chained in arrays."""
    limit = LAYER_CATEGORIES[layer]
    loose = (SHORTEST_STEPS * (1 << shift) if layer not in NAME_LAYERS else 0.0,
             max(SPECK, 2 * SHORTEST_STEPS * (1 << shift)))
    packed = isinstance(segs, Segments)
    if packed:
        lines = packed_chains(segs, limit, layer not in NAME_LAYERS, with_direction=layer == 0, layer=layer)
        if layer > 0:
            lines = lines.without_loose_ends(*loose)
    else:
        segs = [s[:2] + on_layer(s[2], s[3], layer) + s[4:] for s in segs if s[2] <= limit]
        if layer not in NAME_LAYERS:        # no street names
            segs = [s[:5] + (None,) + s[6:] for s in segs]
        lines = chains(segs, with_direction=layer == 0)
        if layer > 0:
            lines = _without_loose_ends(lines, *loose)
    length = street_lengths(lines)
    scale = max(1.0, (1 << shift) / 8.0)
    out = Lines() if packed else []
    for i, (cat, bits, sign, name, numbers, pts, extra) in enumerate(lines):
        text = label_text(name, list(numbers))
        priority = 0
        if text:
            priority = min(1 + sum(length[i] >= m * scale for m in LABEL_LENGTHS), PRIORITY_CAP.get(layer, 7))
        attribute = base_attribute(cat, bool(bits & 0x800), bool(bits & 0x1000)) | priority << 17 \
            | (FERRY | ROAD if bits & FERRY else 0)
        if layer == 0 and sign:
            attribute |= 0x200 if sign > 0 else 0x400
        pts = simplify(pts, SIMPLIFY_STEPS.get(layer, 0.0) * (1 << shift))
        if len(pts) >= 2:
            out.append((attribute, text, pts, extra))
    return out


# -- tiles ----------------------------------------------------------------------------------

def _outside_runs(points: list, inside: list) -> list:
    """The parts of a line outside the area, each with one more point at an end that
    continues into the area: lists of point indexes."""
    runs, cur = [], []
    for i, flag in enumerate(inside):
        if not flag:
            if not cur and i > 0:
                cur.append(i - 1)
            cur.append(i)
        elif cur:
            cur.append(i)
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return [r for r in runs if len(r) >= 2]


def _to_edge(a: tuple, b: tuple, inside) -> tuple:
    """The point (x, y, flags) of the piece from ``a``, inside the area, to ``b``, outside
    it, where it leaves the area. A road is cut at its next point inside; a ferry's pieces
    are tens of kilometres long, and a line that is not kept would run on that far."""
    while abs(a[0] - b[0]) > 1 or abs(a[1] - b[1]) > 1:
        m = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2, a[2])
        if m[:2] in (a[:2], b[:2]):
            break
        a, b = (m, b) if inside(m) else (a, m)
    return a


class _Index:
    """Lines by the grid cells their bounding boxes touch."""

    def __init__(self, lines: list, cell: int):
        self.cell = cell
        self.lines = lines
        self.grid = defaultdict(list)
        for i, (_, _, pts, _) in enumerate(lines):
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            for gx in range(int(min(xs) // cell), int(max(xs) // cell) + 1):
                for gy in range(int(min(ys) // cell), int(max(ys) // cell) + 1):
                    self.grid[(gx, gy)].append(i)

    def in_box(self, box) -> list:
        found = set()
        for gx in range(int(box[0] // self.cell), int(box[2] // self.cell) + 1):
            for gy in range(int(box[1] // self.cell), int(box[3] // self.cell) + 1):
                found.update(self.grid.get((gx, gy), ()))
        return [self.lines[i] for i in sorted(found)]


class _Content:
    """What a tile, or a piece of a divided one, holds, in its own local coordinates:
    ``polygons``, ``fill`` (new built-up areas), ``lines`` (not roads) and ``points`` as
    (element, points, whole); ``kept`` old roads as (attribute, element, points, whole);
    ``new`` roads as (attribute, text, points, map only, length); ``names`` of settlements
    the original does not have (``gdb_places``) as (name, code, points), the places that
    matter most first. ``whole``: the points are all of the element's own, moved at most."""
    __slots__ = ("polygons", "fill", "lines", "kept", "new", "points", "names")

    def __init__(self, polygons=(), fill=(), lines=(), kept=(), new=(), points=(), names=()):
        self.polygons, self.fill, self.lines = list(polygons), list(fill), list(lines)
        self.kept, self.new, self.points, self.names = list(kept), list(new), list(points), list(names)

    def count(self) -> int:
        return (len(self.polygons) + len(self.fill) + len(self.lines) + len(self.kept) + len(self.new)
                + len(self.points) + len(self.names))

    def fills_a_screen(self, layer: int) -> bool:
        """More points or lines than a quarter of the original's fullest screen (``SCREEN``)."""
        _, points, lines = SCREEN.get(layer, (0, math.inf, math.inf))
        return 4 * (len(self.lines) + len(self.kept) + len(self.new)) > lines or 4 * (
            sum(len(x[1]) for part in (self.polygons, self.fill, self.lines) for x in part)
            + sum(len(x[2]) for part in (self.kept, self.new) for x in part) + len(self.points) + len(self.names)) > points


def _assemble(c: _Content, raw: list, dictionary: dict, bits: int) -> tuple:
    """(tile bytes or ``Oversize``, element count) of a tile's content. ``raw``: the
    strings of the original tile, which the old elements' names point into."""
    strings: list = []
    string_at: dict = {}

    def ref(raw_text) -> int:
        if raw_text is None:
            return NO_NAME
        if raw_text not in string_at:
            string_at[raw_text] = len(strings)
            strings.append(raw_text)
        return TILE_STRING_BASE + string_at[raw_text]

    def old_ref(e: Element) -> int:
        i = e.name_ref - TILE_STRING_BASE
        return ref(raw[i]) if 0 <= i < len(raw) else e.name_ref

    out: list = []
    at = gdb_areas.insert_at([e for e, _, _ in c.polygons])
    for e, pts, whole in c.polygons[:at] + c.fill + c.polygons[at:] + c.lines:
        out.append(Element(len(out), e.form, e.klass, 0, old_ref(e), e.attribute, pts, 0,
                           e.side_record if whole else b"",
                           e.point_flags if whole else e.form == FORM_POLYGON,
                           e.stream_mode if whole else -1))
    merged = [(a, None, pts, (e, whole)) for a, e, pts, whole in c.kept] + [(a, text, pts, None) for a, text, pts, _, _ in c.new]
    merged.sort(key=lambda r: -(r[0] & 0xFF))
    for attribute, text, pts, old in merged:
        if old is not None:
            e, whole = old
            out.append(Element(len(out), FORM_POLYLINE, e.klass, 0, old_ref(e), attribute, pts, 0,
                               e.side_record if whole else b"", e.point_flags if whole else False,
                               e.stream_mode if whole else -1))
        else:
            if text and "§" in text:
                text = writable_label(text, dictionary)
            r = ref(encode_label(text, dictionary) if text else b"")
            out.append(Element(len(out), FORM_POLYLINE, 0xFFFF, 0, r, attribute, pts, 0))
    points = [(e.attribute, e, pts) for e, pts, _ in c.points]
    if c.names:     # the settlements come first, by their codes: the new ones after the original's of their size
        at = next((i for i, p in enumerate(points) if not is_settlement(p[0])), len(points))
        points[:at] = sorted(points[:at] + [(code, name, pts) for name, code, pts in c.names], key=lambda p: p[0] & 0x3FF)
    for code, e, pts in points:
        if isinstance(e, str):
            out.append(Element(len(out), FORM_POINT, 0xFFFF, 0, ref(encode_label(e, dictionary)), code, pts, 0))
        else:
            out.append(Element(len(out), e.form, e.klass, 0, old_ref(e), code, pts, 0))
    counts = Counter(e.attribute for e in out if e.form != FORM_POINT)
    table = [a for a, n in counts.most_common() if n >= 2][:0xFFFF]
    try:
        return encode_tile(out, strings, table, bits), len(out)
    except TileOver64K as e:
        # too large to encode at all (a dense Balkan tile from OSM): its size alone, for
        # the caller that divides it or makes it fit
        return Oversize(e.size), len(out)


def _clip_polygon(pts: list, box: tuple) -> list:
    """A polygon's part inside ``box`` (Sutherland-Hodgman, cut points rounded to the
    grid), or [] when nothing with an area is left. A point's flag is its edge's, the one
    to the next point (``gdb_areas.BORDER_FLAG``: not outlined): an edge keeps its flag
    when it is cut, and every edge along the box's border is flagged, as the original's
    edges along a tile's border are (docs/GDB-LIT.md, "Dividing a tile")."""
    x0, y0, x1, y1 = box
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    if max(xs) <= x0 or min(xs) >= x1 or max(ys) <= y0 or min(ys) >= y1:
        return []
    ring = list(pts)
    if not (min(xs) >= x0 and max(xs) <= x1 and min(ys) >= y0 and max(ys) <= y1):
        for axis, limit, keep_low in ((0, x0, False), (0, x1, True), (1, y0, False), (1, y1, True)):
            if not ring:
                return []
            inside = (lambda p: p[axis] <= limit) if keep_low else (lambda p: p[axis] >= limit)
            out = []
            for a, b in zip(ring, ring[1:] + ring[:1]):
                ia, ib = inside(a), inside(b)
                if ia:
                    out.append(a)
                if ia != ib:
                    lo, hi = (a, b) if a[:2] <= b[:2] else (b, a)       # the same cut point whichever way round
                    t = (limit - lo[axis]) / (hi[axis] - lo[axis])
                    other = round(lo[1 - axis] + t * (hi[1 - axis] - lo[1 - axis]))
                    # going out, the next edge runs along the cut; coming in, it is the rest of this one
                    flag = gdb_areas.BORDER_FLAG if ia else a[2]
                    out.append((limit, other, flag) if axis == 0 else (other, limit, flag))
            ring = out
    out = []
    for p in ring:
        if out and out[-1][:2] == p[:2]:
            out[-1] = p                     # the edge between them had no length: the later point's edge counts
        else:
            out.append(p)
    if len(out) > 1 and out[0][:2] == out[-1][:2]:
        out.pop()
    if len(pts) >= 3 and (len(out) < 3 or not sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(out, out[1:] + out[:1]))):
        return []
    for i, (a, b) in enumerate(zip(out, out[1:] + out[:1])):
        if (a[0] == b[0] and a[0] in (x0, x1)) or (a[1] == b[1] and a[1] in (y0, y1)):
            out[i] = (a[0], a[1], a[2] | gdb_areas.BORDER_FLAG)
    return out


def _clip_line(pts: list, box: tuple, last_x: bool, last_y: bool) -> list:
    """A line's pieces inside ``box``, cut points rounded to the grid. A stretch that
    runs along the box's upper x or y border belongs to the box beyond it, unless the box
    is the last on that side (``last_x``, ``last_y``): it is drawn once."""
    x0, y0, x1, y1 = box
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    if min(xs) >= x0 and max(xs) <= x1 and min(ys) >= y0 and max(ys) <= y1:
        pieces = [list(pts)]
    elif max(xs) < x0 or min(xs) > x1 or max(ys) < y0 or min(ys) > y1:
        return []
    else:
        pieces = []
        for piece in clip_polyline([p[:2] for p in pts], box):
            cut = []
            for x, y in piece:
                q = (round(x), round(y), 0)
                if not cut or cut[-1] != q:
                    cut.append(q)
            if len(cut) >= 2:
                pieces.append(cut)
    if (last_x or max(xs) < x1) and (last_y or max(ys) < y1):
        return pieces
    out = []
    for piece in pieces:
        cur = [piece[0]]
        for a, b in zip(piece, piece[1:]):
            if (not last_x and a[0] == b[0] == x1) or (not last_y and a[1] == b[1] == y1):
                if len(cur) >= 2:
                    out.append(cur)
                cur = [b]
            else:
                cur.append(b)
        if len(cur) >= 2:
            out.append(cur)
    return out


def _cut(c: _Content, box: tuple, last_x: bool, last_y: bool) -> _Content:
    """The content inside ``box`` (local: min x, min y, max x, max y), in the box's own
    coordinates: areas and lines clipped to it, a point where it lies (on a shared border:
    in the box above it)."""
    x0, y0, x1, y1 = box
    out = _Content()

    def move(pts: list) -> list:
        return [(x - x0, y - y0, f) for x, y, f in pts]

    def same(a: list, b: list) -> bool:
        return len(a) == len(b) and all(p[:2] == q[:2] for p, q in zip(a, b))

    for source, target in ((c.polygons, out.polygons), (c.fill, out.fill)):
        for e, pts, whole in source:
            part = _clip_polygon(pts, box) if len(pts) >= 3 else (_clip_line(pts, box, last_x, last_y) or [[]])[0]
            if part:
                target.append((e, move(part), whole and part == pts))
    for e, pts, whole in c.lines:
        for part in _clip_line(pts, box, last_x, last_y):
            out.lines.append((e, move(part), whole and same(part, pts)))
    for attribute, e, pts, whole in c.kept:
        for part in _clip_line(pts, box, last_x, last_y):
            out.kept.append((attribute, e, move(part), whole and same(part, pts)))
    for attribute, text, pts, extra, _ in c.new:
        for part in _clip_line(pts, box, last_x, last_y):
            out.new.append((attribute, text, move(part), extra,
                            sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(part, part[1:]))))

    def holds(pts: list) -> bool:
        x, y = pts[0][:2]
        return x0 <= x and y0 <= y and (x < x1 or (last_x and x == x1)) and (y < y1 or (last_y and y == y1))
    out.points = [(e, move(pts), whole) for e, pts, whole in c.points if holds(pts)]
    out.names = [(name, code, move(pts)) for name, code, pts in c.names if holds(pts)]
    return out


class Room:
    """How many more tiles a cluster may take when its full tiles are divided."""
    def __init__(self, tiles: int):
        self.tiles = tiles


def cluster_room(gdb, L, ci: int) -> int:
    """How many more tiles the cluster may take: up to the most that a cluster of its
    layer has on the original (``gdb_writer.CLUSTER_TILES``)."""
    return max(0, CLUSTER_TILES.get(L.index, 0) - L.clusters[ci].tile_count)


def tile_bits(extent: int) -> int:
    """The coordinate width of a tile whose local coordinates run from 0 to ``extent``:
    the smallest of 8, 12 and 16 bits that holds it (every tile of the original)."""
    return 8 if extent <= 0xFF else 12 if extent <= 0xFFF else 16


def rebuild_tile(gdb, layer: int, entry, dictionary: dict, index: _Index, area: Area, stats: Optional[Counter] = None,
                 land_use=None, room: Optional[Room] = None, names=()):
    """The tile with the area's old roads taken out and the new lines put in; with
    ``land_use`` (``gdb_areas.LandUseIndex``) also the built-up area that OSM adds to the
    tile's own (``gdb_areas.tile_fill``), and with the ``names`` that lie in it, of the
    cluster's new ones (``gdb_places.new_names``). The tile's bytes, or, where the content
    needs more than one tile and the cluster has ``room``, the tiles that take its place:
    [(``TileEntry``, bytes)] (``gdb_writer.build_gdb``)."""
    stats = stats if stats is not None else Counter()
    L = gdb.layer(layer)
    data = gdb.read(entry.offset, entry.size)
    elements = parse_tile_elements(data, entry.bits)
    raw = parse_tile_strings_raw(data)
    origin = gdb.tile_origin(L, entry)
    box = gdb.tile_bounds(L, entry)
    limit = (1 << entry.bits) - 1
    # the names of this tile: new ones, on the grid point below and to the left as the
    # original's are, and those that a settlement of the original gets in place of its own
    fresh = [(name, code, ((x - origin[0]) >> L.shift, (y - origin[1]) >> L.shift)) for name, code, (x, y) in names
             if box[0] <= x < box[2] and box[1] <= y < box[3]]
    respelled = {at: name for name, code, at in fresh if code is None}
    for e in elements if respelled else ():
        if e.form == FORM_POINT and is_settlement(e.attribute) and e.points[0][:2] in respelled:
            e.name_ref = TILE_STRING_BASE + len(raw)
            raw.append(encode_label(respelled[e.points[0][:2]], dictionary))
            stats["names_respelled"] += 1

    kept = []                               # (attribute, element, points, whole)
    for e in elements:
        if not is_road(e):
            continue
        flags = [area.inside((origin[0] + (x << L.shift), origin[1] + (y << L.shift))) for x, y, _ in e.points]
        if len(e.points) == 2 and flags[0] != flags[1]:     # a two-point line: its middle decides
            mid = (origin[0] + ((e.points[0][0] + e.points[1][0]) << L.shift) / 2,
                   origin[1] + ((e.points[0][1] + e.points[1][1]) << L.shift) / 2)
            flags = [area.inside(mid)] * 2
        if not any(flags):
            kept.append((e.attribute, e, e.points, True))
            stats["old_kept"] += 1
        elif all(flags):
            stats["old_removed"] += 1
        elif e.side_record:
            kept.append((e.attribute, e, e.points, True))
            stats["old_kept"] += 1
        else:
            stats["old_cut"] += 1
            for run in _outside_runs(e.points, flags):
                pts = [e.points[i] for i in run]
                if e.attribute & FERRY:
                    there = lambda p: area.inside((origin[0] + (p[0] << L.shift), origin[1] + (p[1] << L.shift)))
                    if flags[run[0]]:
                        pts[0] = _to_edge(pts[0], pts[1], there)
                    if flags[run[-1]]:
                        pts[-1] = _to_edge(pts[-1], pts[-2], there)
                kept.append((e.attribute, e, pts, False))

    new = []                                # (attribute, text, points, extra, length)
    for attribute, text, pts, extra in index.in_box(box):
        for piece in clip_polyline(pts, box):
            local = []
            for x, y in piece:
                lx = min(limit, max(0, round((x - origin[0]) / (1 << L.shift))))
                ly = min(limit, max(0, round((y - origin[1]) / (1 << L.shift))))
                if not local or local[-1][:2] != (lx, ly):
                    local.append((lx, ly, 0))
            if len(local) >= 2:
                new.append((attribute, text, local, extra,
                            sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(local, local[1:]))))
    others = [e for e in elements if not is_road(e)]
    fill = []
    if land_use is not None and layer in gdb_areas.AREA_LAYERS:
        fill = gdb_areas.tile_fill(layer, L.shift, entry.bits, origin, box, elements, land_use, stats)
    content = _Content([(e, e.points, True) for e in others if e.form == FORM_POLYGON],
                       [(e, gdb_areas.at_most(e.points, L.shift), True) for e in fill],
                       [(e, e.points, True) for e in others if e.form == FORM_POLYLINE],
                       kept, new,
                       [(e, e.points, True) for e in others if e.form == FORM_POINT],
                       [(name, code, [at + (0,)]) for name, code, at in fresh if code is not None])

    grown = bool(new or fill or fresh)      # a tile that gets nothing stays as it is
    most = SCREEN.get(layer, (math.inf,))[0]

    def over(data, count: int) -> bool:
        return len(data) > TILE_BYTES or count > TILE_ELEMENTS

    def kept_in(c: _Content, count: int) -> None:
        """Counts of a finished tile with ``count`` elements."""
        stats["new"] += len(c.new)
        if c.names:
            stats["names"] += len(c.names)
        stats["most_elements"] = max(stats["most_elements"], count)

    def shed(c: _Content, bits: int) -> bytes:
        """The content made to fit one tile."""
        data, count = _assemble(c, raw, dictionary, bits)
        # the new names of settlements give way first, those of the places that matter least
        while over(data, count) and c.names:
            n = min(len(c.names), max(1, (len(data) - TILE_BYTES) // 20, count - TILE_ELEMENTS))
            stats["names_left_out"] += n
            del c.names[-n:]
            data, count = _assemble(c, raw, dictionary, bits)
        # a tile holds no more than the original's largest: new built-up fill gives way
        # next, simplified again (coarser outlines), then left out, the smallest
        # pieces first
        for tol in gdb_areas.COARSER:
            if not (over(data, count) and c.fill):
                break
            coarse = [(e, gdb_areas.coarser(pts, max(1.0, tol / (1 << L.shift))), w) for e, pts, w in c.fill]
            stats["fill_left_out"] += sum(1 for _, pts, _ in coarse if pts is None)
            c.fill = [x for x in coarse if x[1] is not None]
            stats["fill_coarser"] += 1
            data, count = _assemble(c, raw, dictionary, bits)
        while over(data, count) and c.fill:
            c.fill.sort(key=lambda x: len(x[1]))
            n = max(len(data) - TILE_BYTES, 0) // 12 + max(count - TILE_ELEMENTS, 0) + 1
            stats["fill_left_out"] += min(n, len(c.fill))
            del c.fill[:n]
            data, count = _assemble(c, raw, dictionary, bits)
        # then the least of the roads give way: those only the map has, then restricted
        # local roads, then unnamed local roads (on an overview layer, unnamed roads of its
        # lowest category); unnamed before named and short before long
        rank = lambda x: 0 if x[3] else (1 if x[0] & 0xFF == 6 else 2)
        least = LAYER_CATEGORIES[layer] if layer > 0 else 4      # an overview layer: its lowest category, unnamed
        spare = sorted((x for x in c.new if x[3] or x[0] & 0xFF == 6 or (x[0] & 0xFF == least and x[1] is None)),
                       key=lambda x: (rank(x), x[1] is not None, x[4]))
        # and where that is not enough, any road: the least category first, short before
        # long (Benelux, layer 4: a tile 9 elements over with every unnamed road gone)
        for any_road in (False, True):
            if any_road:
                spare = sorted(c.new, key=lambda x: (-(x[0] & 0xFF), x[4]))
            while over(data, count) and spare:
                n = max(len(data) - TILE_BYTES, 0) // 12 + max(count - TILE_ELEMENTS, 0) + 8
                gone, spare = spare[:n], spare[n:]
                gone_ids = {id(x) for x in gone}
                c.new = [x for x in c.new if id(x) not in gone_ids]
                stats["map_only_left_out"] += sum(1 for x in gone if x[3])
                stats["roads_left_out"] += sum(1 for x in gone if not x[3])
                if any_road:
                    stats["named_roads_left_out"] += sum(1 for x in gone if not x[3] and x[1] is not None)
                data, count = _assemble(c, raw, dictionary, bits)
        if over(data, count) or isinstance(data, Oversize):
            raise GdbError("layer %d tile %08x: %d bytes and %d elements, more than a tile holds (%d, %d)"
                           % (layer, entry.key, len(data), count, TILE_BYTES, TILE_ELEMENTS))
        kept_in(c, count)
        return data

    def fit(c: _Content, dx: int, dy: int, pot_x: int, pot_y: int, bits: int) -> list:
        """The tiles of the content of 2^pot_x by 2^pot_y cells at cell (dx, dy) of the
        original tile: one if it fits, else, while the cluster has room, its two halves,
        each fitted the same way. Halves as the original's: a square tile has a south
        and a north half, a half a west and an east one."""
        across = pot_x > pot_y              # a half: divided across x
        divisible = room is not None and room.tiles >= 1 and (pot_x if across else pot_y) > 0 \
            and pot_x - pot_y in (0, 1)
        # for a screen no fuller than the original's: only with the first half of the tiles a
        # cluster may take, the others are for tiles that do not fit
        thinned = divisible and grown and 2 * room.tiles > CLUSTER_TILES.get(layer, 0)
        count = c.count()
        crowded = c.names and len(c.names) + sum(is_settlement(e.attribute) for e, _, _ in c.points) > IN_A_TILE.get(layer, count)
        if not (divisible and (count > TILE_ELEMENTS or crowded) or thinned and c.fills_a_screen(layer)):
            data, count = _assemble(c, raw, dictionary, bits)
            if not over(data, count) and not (thinned and 4 * len(data) > most):
                kept_in(c, count)
                return [(dx, dy, pot_x, pot_y, bits, data)]
        if not divisible:
            if room is not None:
                stats["full_not_divided"] += 1
            return [(dx, dy, pot_x, pot_y, bits, shed(c, bits))]
        room.tiles -= 1
        stats["divided"] += 1
        w, h = (L.cell_w << pot_x) >> L.shift, (L.cell_h << pot_y) >> L.shift
        px, py = (pot_x - 1, pot_y) if across else (pot_x, pot_y - 1)
        out = []
        for k in (0, 1):
            part = (k * w // 2, 0, (k + 1) * w // 2, h) if across else (0, k * h // 2, w, (k + 1) * h // 2)
            out += fit(_cut(c, part, k == 1 or not across, k == 1 or across),
                       dx + (k << px if across else 0), dy + (0 if across else k << py), px, py,
                       tile_bits(max(part[2] - part[0], part[3] - part[1])))
        return out

    tiles = fit(content, 0, 0, entry.pot_x, entry.pot_y, entry.bits)
    if len(tiles) == 1:
        return tiles[0][5]
    stats["pieces"] += len(tiles)
    return [(TileEntry(entry.key + dx + (dy << 16), pot_x, pot_y, entry.flag, bits, 0, len(data)), data)
            for dx, dy, pot_x, pot_y, bits, data in tiles]


class Oversize:
    """Stands for a tile too large to encode (``gdb_writer.TileOver64K``): only its length."""
    def __init__(self, size: int):
        self.size = size

    def __len__(self) -> int:
        return self.size


# A job of ``rebuild_area`` in a process of its own: whole clusters (a cluster's tiles
# share its room for divided tiles) of about this many tiles together. Poland's layer 0
# has 4,079 tiles, a third of a second each in one loop (30 of the map's 37 minutes,
# Dec 17); a layer-0 cluster holds up to 490.
TILES_A_JOB = 128
_MOST = ("largest", "most_elements")       # counts that are the largest of the tiles', not their sum


def rebuild_area(gdb, segs: list, area: Area, box, layers=(0, 1, 2, 3, 4), report: Optional[dict] = None,
                 progress=None, land_use=None, divide: bool = True, workers: int = 1, part=None,
                 names: Optional[dict] = None) -> dict:
    """Replacement tiles (``gdb_writer.build_gdb``'s ``replace``) for every tile of the
    layers that touches ``box`` (native: min x, min y, max x, max y) and changes.
    ``segs``: ``segments(...)`` of the built roads, with ``left_out_segments`` if wanted;
    ``land_use``: a ``gdb_areas.LandUseIndex`` for the built-up areas OSM adds;
    ``divide``: a tile whose content does not fit is divided into smaller tiles while its
    cluster has room for them (a list of tiles in the result), before any road is left
    out. ``workers`` > 1: a layer's clusters in that many forked processes
    (``memory.run_forked``), with the same result as one after another; ``part(share)``
    is called with the share of a layer that some more clusters were. ``names``: the names
    of settlements to add (``gdb_places.new_names``)."""
    out = {}
    report = report if report is not None else {}
    for layer in layers:
        L = gdb.layer(layer)
        lines = layer_lines(segs, layer, L.shift)
        index = _Index(lines, max(L.cell_w, L.cell_h) * 2)
        stats = Counter(lines=len(lines),
                        points=lines.points() if isinstance(lines, Lines) else sum(len(l[2]) for l in lines))
        clusters = list(gdb.clusters_in(L, *box))
        named = (names or {}).get(layer, {})

        def some(span) -> tuple:
            """({tile: new}, counts) of the clusters ``span`` of the layer."""
            new_tiles, count = {}, Counter()
            for ci in clusters[span[0]:span[1]]:
                entries, dictionary = gdb.cluster(L, ci)
                room = Room(cluster_room(gdb, L, ci)) if divide else None
                for e in entries:
                    x0, y0, x1, y1 = gdb.tile_bounds(L, e)
                    if x1 < box[0] or x0 > box[2] or y1 < box[1] or y0 > box[3]:
                        continue
                    old = gdb.read(e.offset, e.size)
                    new = rebuild_tile(gdb, layer, e, dictionary, index, area, count, land_use, room, named.get(ci, ()))
                    count["tiles"] += 1
                    sizes = [len(new)] if isinstance(new, bytes) else [len(data) for _, data in new]
                    count["largest"] = max(count["largest"], *sizes)
                    if new != old:
                        new_tiles[(layer, ci, e.key)] = new
                        count["changed"] += 1
                        count["bytes_old"] += len(old)
                        count["bytes_new"] += sum(sizes)
            return new_tiles, count

        spans, weight = _cluster_jobs(L, clusters, TILES_A_JOB)
        whole = sum(weight) or 1

        def done(span, result=None):
            if part:
                part(sum(weight[span[0]:span[1]]) / whole)
        if workers > 1 and len(spans) > 1:
            from .memory import run_forked
            results = run_forked(some, spans, workers, done=done, report=progress,     # a tile: about 16 kB
                                 size=lambda span: sum(weight[span[0]:span[1]]) << 14)
        else:
            results = []
            for span in spans:
                results.append(some(span))
                done(span)
        for new_tiles, count in results:       # in the clusters' order, as one loop gives them
            out.update(new_tiles)
            for k, v in count.items():
                stats[k] = max(stats[k], v) if k in _MOST else stats[k] + v
        report[layer] = dict(stats)
        if progress:
            progress("map layer %d: %s" % (layer, dict(stats)))
    return out


def area_box(area: Area) -> tuple:
    """The bounding box (native) of the tiles' own old roads."""
    xs, ys = [], []
    for s in area.sides:
        for key, flags in zip(s.keys, s.flags):
            if flags & 1:
                gx, gy = (key >> 32) - _BIAS, (key & 0xffffffff) - _BIAS
                xs += [gx * s.cell, (gx + 1) * s.cell]
                ys += [gy * s.cell, (gy + 1) * s.cell]
    return min(xs), min(ys), max(xs), max(ys)


def built_roads(report: dict) -> list:
    """All roads of a ``build_group`` report."""
    return [r for v in report.values() if isinstance(v, dict) and "roads" in v for r in v["roads"]]


def report_area(report: dict) -> Area:
    """The area of the tiles of a ``build_group`` report."""
    return Area(list(report["sides"].values()))


def gdb_for_tiles(gdb, report: dict, osm=None, progress=None, include=None, left_out: Optional[list] = None,
                  land_use=None, workers: int = 1, part=None, places=None) -> dict:
    """Replacement map tiles for the area of the tiles of a ``build_group`` report
    (``osm``: the extract, for the roads the tiles leave out and the map draws:
    ``left_out_segments``; ``include``: the selection the tiles were built with;
    ``left_out``: those segments already found, from several extracts for example;
    ``land_use``: ``gdb_areas.land_use`` items or a ``LandUseIndex``, for built-up areas;
    ``workers``, ``part``: ``rebuild_area``'s; ``places``: the settlements whose names the map
    is to have, ``gdb_places.choose``). ``report["map"]`` gets the counts per layer."""
    sides = dict(report["sides"].items())
    area = report_area({"sides": sides})
    box = area_box(area)
    stats = report.setdefault("map", {})
    # country by country: the shields differ, and so do the roads of one number
    country_of = {t: c for c, tiles in report.get("country_tiles", {}).items() for t in tiles}
    roads = {}
    for t, v in report.items():
        if isinstance(v, dict) and "roads" in v:
            roads.setdefault(country_of.get(t), []).append(t)
    segs, stats["shields"] = Segments(), {}
    for c, tiles in roads.items():
        own = area if len(roads) == 1 else Area([sides[t] for t in tiles])
        shields = stats["shields"][c] = shield_letters(gdb, area_box(own), own, workers=workers)
        # in arrays, a tile's roads after another: a country's segments are never a list
        packed_segments((r for t in tiles for key in ("roads", "ferries") for r in report[t].get(key, ())), shields, segs)
    if osm is not None:
        from .osm_tile import wanted
        segs.extend(left_out_segments(osm, area, wanted(include) if include is not None else None))
    segs.extend(left_out or [])
    if land_use is not None and not isinstance(land_use, gdb_areas.LandUseIndex):
        land_use = gdb_areas.LandUseIndex(land_use)
    names = None
    if places:
        names = new_names(gdb, places, box, stats.setdefault("names", {}), workers)
        ways = Counter()                # the original's names inside the area and the new ones, which are the country's own
        ways_to(segs, [point for _, point in names_of(gdb, WAY_LAYER, box, workers) if area.inside(point)]
                + [point for items in names.get(WAY_LAYER, {}).values() for _, code, point in items if code is not None], ways)
        stats["ways"] = dict(ways)
        if progress:
            progress("names of settlements: %s; the ways to them: %s" % (stats["names"], stats["ways"]))
    return rebuild_area(gdb, segs, area, box, report=stats, progress=progress, land_use=land_use,
                        workers=workers, part=part, names=names)
