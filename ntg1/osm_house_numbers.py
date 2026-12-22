"""House numbers from OpenStreetMap for a rebuilt XAC tile (ROADMAP M5).

A house of OSM has its number on the link beside it; the disc's own numbers (moved onto the
new links by ``osm_xac.build``) stay behind those where OSM lacks one of them. Steps:

1. Address points: OSM nodes and ways (buildings, centroid) with ``addr:housenumber`` and
   ``addr:street``; the leading digits are the number (the disc stores no letter
   suffixes, docs/archive/HOUSE-NUMBERS.md §5.3). Czech and Slovak addresses carry two
   numbers, ``1234/5``: the conscription number of the building and the orientation
   number on the street. The disc stores the orientation number (``addr:streetnumber``,
   the part after the slash; docs/CZECHIA.md). An address with a place and no street
   (``addr:place``: a village without street names) takes the place name as its street:
   the disc names such a village's roads after the village.
2. Each point goes to the nearest new link carrying its street's name ID, within
   ``MAX_M``, or to one about as near (``NEAR_M``) whose middle is nearer, on the left (low
   nibble) or right (high nibble) of the link's stored a -> b direction.
3. Per link and side, the numbers become as few ranges as they can, of every number or of
   every second one (``runs``); one group per link pairs the left and right ranges.
4. ``renew`` writes the record of each such street: first the groups of the houses, then
   the disc's groups that have a number OSM does not have on that street. The unit takes
   the first group with the number and shows the middle of its first link
   (docs/archive/REA-HOUSE-POSITION.md); a range of the disc, 1-31 along several links,
   put number 25 at its start.

Header +36 (the "address-entry count") has no known generation rule; the firmware only
requires it to be positive (docs/archive/REA-HOUSE-HEADER-USES.md). It is raised by the
number of sides added, which keeps it tracking the side count as on the original discs.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from struct import pack_into, unpack_from
from typing import Optional

from .house_numeric_codec import NumberRange, encode_group
from .model import native

# as far as destination entry takes a number to a street of its name (``lit_update.JOIN_M``):
# what it offers, the tile must have. The disc's numbers reach as far: of the houses OSM has
# within 300 m of the link that carries their number on V19 (three country tiles of
# Lithuania), one in nine is more than 80 m from it, the limit here until Dec 22
MAX_M = 300.0
# The unit shows a house at the middle of its link. A link of the street up to this much
# farther than the nearest one takes the number when its middle is nearer: the houses near
# a corner, beside a long link and a short one (3 % more within 50 m of the house, 134,615
# addresses of four Lithuanian tiles; 200 m instead of 25 changes nothing more)
NEAR_M = 25.0
# A range runs over numbers that no house of the street has, as the disc's do, but over a
# gap of no more than this
GAP = 20
# The unit puts the first number of a range at the start of the link, the last at its end and
# the others between by their numbers, a number alone at the middle (measured with the
# disc's own software; so the disc writes half of its ranges from high to low). On a longer link
# than this, houses that a range would put farther off are numbers alone, up to so many
LONG_M, ALONE = 80.0, 6
MOST_GROUPS = 14                # on one link: as the disc has


TWO_NUMBERS = ("CZ", "SK")             # countries whose "1234/5" is conscription/orientation


class Lettered(int):
    """The number of a house that has more than a number (12A, 12-1): the disc stores no
    letters, so 12 it is, but where the street has a plain 12 as well that house decides."""


def house_numbers(tags: dict) -> list:
    """The numbers an address is found by on its street: the leading digits of each part
    of ``addr:housenumber`` (``;`` or ``,`` between parts; ``Lettered`` with more behind them), or
    of ``addr:streetnumber``, the orientation number, when the address has one. A ``1234/5`` with a conscription
    number or in a country that writes both numbers gives 5. Elsewhere a slash means
    something else (Poland: building/flat), so the leading number stays."""
    text = tags.get("addr:streetnumber")
    if not text:
        text = tags.get("addr:housenumber", "")
        if "/" in text and ("addr:conscriptionnumber" in tags or tags.get("addr:country") in TWO_NUMBERS):
            text = ";".join(part.split("/", 1)[1] for part in re.split(r"[;,]", text) if "/" in part)
    out = []
    for part in re.split(r"[;,]", text):
        m = re.match(r"\s*(\d+)", part)
        if m and 0 < int(m.group(1)) < 1 << 31:
            out.append((int if m.end() == len(part.rstrip()) else Lettered)(m.group(1)))
    return out


def address_points(osm, places: bool = True, towns: bool = False) -> list:
    """[((x, y) native, street, number)] from OSM nodes and ways with an address. With
    ``places``, an address without a street but with ``addr:place`` comes with the place
    name as its street; ``place_points`` gives those alone. With ``towns``, each has the town
    or village it names as well: ``addr:city`` (None without), or that place."""
    out = []
    for point, tags in _addresses(osm):
        street, place = tags.get("addr:street"), places and tags.get("addr:place")
        if street or place:
            more = (tags.get("addr:city") if street else place,) if towns else ()
            out += [(point, street or place, n) + more for n in house_numbers(tags)]
    return out


def place_points(osm) -> list:
    """[((x, y) native, place, number)]: the addresses with ``addr:place`` and no street."""
    return [(point, tags["addr:place"], n) for point, tags in _addresses(osm)
            if "addr:street" not in tags and tags.get("addr:place") for n in house_numbers(tags)]


def _raw_addresses(osm) -> list:
    """[((lon, lat), tags)] of the nodes and ways with a house number, a way at the centre
    of its nodes."""
    raw = [(osm.nodes[n], t) for n, t in osm.node_tags.items() if n in osm.nodes and "addr:housenumber" in t]
    for tags, refs in osm.ways.values():
        if "addr:housenumber" in tags:
            pts = [osm.nodes[n] for n in refs if n in osm.nodes]
            if pts:
                raw.append(((sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)), tags))
    return raw


def _addresses(osm) -> list:
    return [(native(lon, lat), tags) for (lon, lat), tags in _raw_addresses(osm)]


def _scale(lat_native: float) -> float:
    """Metres per native x unit over metres per native y unit."""
    lat = lat_native * 0.000009
    return (111320 / 72000 * math.cos(math.radians(lat))) / (111320 * 0.000009)


def near_to(roads):
    """A quick test for a point: False when it is farther than ``MAX_M`` from each of the
    ``roads`` [(a, b)] (native units), by a grid of that size. Most houses of a tile's
    extract are the neighbours' (340,000 of 405,000 in ``LT0B``)."""
    roads = list(roads)
    top = max((abs(p[1]) for r in roads for p in r), default=0)     # fewest metres per unit west-east
    cx = int(MAX_M / (111320 / 72000 * math.cos(math.radians(top * 0.000009)))) + 2
    cy = int(MAX_M / (111320 * 0.000009)) + 2
    cells = set()
    for (ax, ay), (bx, by) in roads:
        n = max(abs(bx - ax) // cx, abs(by - ay) // cy) // 4 + 1    # a long one in parts: the box of a ferry line is a sea
        for k in range(n):
            (x0, x1), (y0, y1) = (sorted((a + (b - a) * k // n, a + (b - a) * (k + 1) // n)) for a, b in ((ax, bx), (ay, by)))
            cells.update((gx, gy) for gx in range(x0 // cx - 1, x1 // cx + 2) for gy in range(y0 // cy - 1, y1 // cy + 2))
    return lambda p: (p[0] // cx, p[1] // cy) in cells


def nearest_links(points: list, nodes: dict, links: dict, street_links: dict, street_ids, middle: bool = False):
    """For each of the ``points`` [((x, y), street, ...)] the nearest link that has a street
    of its name: (metres, link id, side "L" or "R", name ID), or None when that is farther
    than ``MAX_M``. ``nodes``: id -> (x, y); ``links``: id -> (a, b); ``street_links``: name
    ID -> [link ids]; ``street_ids(street)``: the name IDs of the streets of that name.
    ``middle``: of that street's links within ``NEAR_M`` of the nearest, the one whose
    middle is nearest."""
    reach = MAX_M / (111320 * 0.000009)             # south-north, native units
    near = near_to([tuple(nodes[n] for n in links[lid]) for lid in {lid for lids in street_links.values() for lid in lids}])
    for (x, y), street, *_ in points:
        if not near((x, y)):
            yield None
            continue
        k, unit = _scale(y), 111320 * 0.000009
        best, found = None, []
        for i, lid in ((i, lid) for i in street_ids(street) for lid in street_links.get(i, ())):
            a, b = links[lid]
            (ax, ay), (bx, by) = nodes[a], nodes[b]
            if min(ay, by) - y > reach or y - max(ay, by) > reach:
                continue                # farther than MAX_M: most roads of a common name
            dx, dy = (bx - ax) * k, by - ay
            px, py = (x - ax) * k, y - ay
            L = dx * dx + dy * dy
            t = 0.0 if L == 0 else max(0.0, min(1.0, (px * dx + py * dy) / L))
            d = math.hypot(px - t * dx, py - t * dy) * unit
            if middle or best is None or d < best[0]:
                it = d, lid, "L" if dx * py - dy * px > 0 else "R", i
                best = it if best is None or d < best[0] else best
                if middle:
                    found.append((math.hypot(px - dx / 2, py - dy / 2) * unit, it))
        if best is not None and best[0] > MAX_M:
            best = None
        if best is not None and len(found) > 1:
            best = min(((m, it) for m, it in found if it[0] <= best[0] + NEAR_M and it[3] == best[3]), key=lambda f: f[0])[1]
        yield best


def _along(point: tuple, a: tuple, b: tuple) -> float:
    """Where a house stands along the road from ``a`` to ``b``: 0 at its start, 1 at its end."""
    k = _scale(point[1])
    dx, dy = (b[0] - a[0]) * k, b[1] - a[1]
    size = dx * dx + dy * dy
    return 0.5 if size == 0 else max(0.0, min(1.0, ((point[0] - a[0]) * k * dx + (point[1] - a[1]) * dy) / size))


def place(points: list, nodes: dict, links: dict, street_links: dict, street_ids, piece: Optional[dict] = None,
          along: Optional[dict] = None) -> tuple:
    """Assign points [((x, y), street, number, ...)] to links: each number to the nearest
    street of its name (``nearest_links`` with ``middle``; one name has several name IDs,
    ``street_records``). ``piece``: {(name ID, link id): k} where one name ID has several
    streets apart; a number is placed once on each. Returns ({(name ID, link id): {"L": set,
    "R": set}}, unplaced count). ``along`` gets {(name ID, link id): {number: where its house
    is along the link}}."""
    best_of = {}                        # (name ID, its street, number) -> (distance, link, side, the house)
    unplaced = 0
    for (point, _, number, *_), best in zip(points, nearest_links(points, nodes, links, street_links, street_ids, middle=True)):
        if best is None:
            unplaced += 1
            continue
        off, lid, side, nid = best
        spot, rank = (nid, piece.get((nid, lid)) if piece else None, int(number)), (isinstance(number, Lettered), off)
        if spot not in best_of or rank < best_of[spot][0]:
            best_of[spot] = rank, lid, side, point      # a number tagged twice (entrance and building), 5 and 5A
    found = defaultdict(lambda: {"L": set(), "R": set()})
    for (nid, _, number), (_, lid, side, point) in best_of.items():
        found[(nid, lid)][side].add(number)
        if along is not None:
            along.setdefault((nid, lid), {})[number] = _along(point, *(nodes[n] for n in links[lid]))
    return dict(found), unplaced


def runs(numbers, taken=(), along: Optional[dict] = None, metres: float = 0.0) -> list:
    """The numbers of one side of a link as NumberRanges, of every number or of every second
    one, whichever are fewer. ``taken``: numbers of the street that are elsewhere; no range
    runs over one of them (the unit takes the first group that has a number). On the disc a
    link has 14 groups at most; the 45 houses 43-87 along a road of a garden colony, all on
    one side, had been as many groups. ``along``: {number: where its house is along the link
    (0 to 1)}, ``metres``: how long that is: a range starts with the number at its start."""
    def join(some: list, step: int) -> list:
        out = []
        for n in some:
            if out and n - out[-1][1] <= GAP and not any(k in taken for k in range(out[-1][1] + step, n, step)):
                out[-1][1] = n
            else:
                out.append([n, n])
        return out
    numbers = sorted(numbers)
    second = join([n for n in numbers if n & 1], 2) + join([n for n in numbers if not n & 1], 2)
    every = join(numbers, 1)
    best, step = (every, 1) if len(every) < len(second) else (sorted(second), 2)
    out = []
    for a, b in best:
        some = [(n, along[n]) for n in numbers if a <= n <= b and (n - a) % step == 0 and n in along] if along and a != b else []
        middle = sum(n for n, _ in some) / max(1, len(some))
        if sum((n - middle) * t for n, t in some) < 0:
            a, b = b, a
        off = max((abs(t - (n - a) / (b - a)) for n, t in some), default=0.0)
        if some and metres > LONG_M and len(some) <= ALONE and off > max(abs(t - 0.5) for _, t in some):
            out += [NumberRange(n, n) for n in numbers if min(a, b) <= n <= max(a, b) and (n - a) % step == 0]
        else:
            out.append(NumberRange(a, b, step if a != b else 1))
    return out


def link_groups(left: set, right: set, taken=frozenset(), along: Optional[dict] = None, metres: float = 0.0) -> list:
    """[(left range or None, right range or None)] for one link. ``taken``: the numbers of
    the street, of this link and of others; ``along``, ``metres``: as for ``runs``."""
    lr, rr = runs(left, taken - left, along, metres), runs(right, taken - right, along, metres)
    if max(len(lr), len(rr)) > MOST_GROUPS and metres > 0:
        return link_groups(left, right, taken, along)
    return [(lr[i] if i < len(lr) else None, rr[i] if i < len(rr) else None)
            for i in range(max(len(lr), len(rr)))]


def covered(groups: list) -> set:
    """Numbers a decoded street record already holds (both sides)."""
    out = set()
    for g in groups:
        out.update(g.left.numbers() or ())
        out.update(g.right.numbers() or ())
    return out


def numbers_by_street(section: bytes) -> dict:
    """{name ID: its house numbers} of a HAUSNUMMERN section (with frame); a street that
    shares another's record (``name_order.house_aliases``) has the numbers of that."""
    from .core import Section
    from .housenumbers import HouseNumberDecoder
    from .name_order import house_aliases
    streets = HouseNumberDecoder.decode(section, Section("HAUSNUMMERN", 0, len(section), 5, 0))["streets"]
    out = {nid: covered(groups) for nid, groups in streets.items()}
    out.update({nid: out.get(of, set()) for nid, of in house_aliases(section).items()})
    return out


def street_groups(items: list, more: set = frozenset()) -> list:
    """The groups of ``items`` [(left set, right set, (block, word), and maybe where the
    houses are along the link and its length, as for ``runs``)], for
    ``xac_refs.join_groups``: in the order of their links, so that most references are short.
    ``more``: numbers that other groups of the record have."""
    taken = frozenset(more).union(*(side for left, right, *_ in items for side in (left, right)))
    return [(encode_group(lg, rg, [ref])[:-3], [ref])           # without its own, absolute reference
            for left, right, ref, *where in sorted(items, key=lambda i: i[2]) for lg, rg in link_groups(left, right, taken, *where)]


def _sides(groups: list) -> int:
    return sum((head[0] & 15 > 0) + (head[0] >> 4 > 0) for head, _ in groups)


def renew(section: bytes, streets: dict, known) -> tuple:
    """(HAUSNUMMERN section with frame, groups of the disc left out) with the records of
    ``streets`` {name ID: ``street_groups``'s items} written anew: these
    numbers first, then the groups the record had, but for those whose every number is in
    ``known(name ID, chain)``, the numbers the street now has where that chain runs.
    A link with more groups than ``MOST_GROUPS``, all its streets together (houses of three
    streets without a road of their own along one track), gets ranges only, and while these
    are still too many, those of the disc's groups with the fewest numbers go, whichever
    street they are of. Header +36 follows the number of sides."""
    from .core import Section
    from .housenumbers import HouseNumberDecoder
    from .xac_refs import join_groups, record_groups
    if not streets:
        return section, 0
    count, t_off, t_size, entries, p_off, p_size = unpack_from(">6I", section, 24)
    bounds = [int.from_bytes(section[t_off + 3 * i:t_off + 3 * i + 3], "big") for i in range(count)]
    records = [section[p_off + bounds[i]:p_off + bounds[i + 1]] for i in range(count - 1)]
    have = HouseNumberDecoder.decode(section, Section("HAUSNUMMERN", 0, len(section), 5, 0))["streets"]
    numbers_in = lambda g: set().union(*(side.numbers() or () for side in (g.left, g.right)))
    old, new = {}, {}                   # name ID -> its groups on the disc; (its groups now, the places of the disc's it kept)
    ranges, gone = set(), set()         # links whose numbers go in ranges only; the disc's groups left out, (name ID, place)

    def write(nid) -> None:
        if nid not in old:
            old[nid], _ = record_groups(records[nid])
            if len(have.get(nid, [])) != len(old[nid]):
                raise ValueError("House-number record %d reads as %d groups and as %d" % (nid, len(old[nid]), len(have.get(nid, []))))
        kept, more = [], set()
        for k, (group, g) in enumerate(zip(old[nid], have.get(nid, []))):
            numbers = numbers_in(g)
            if (nid, k) not in gone and not (numbers and numbers <= known(nid, group[1])):
                kept.append(k)
                more |= numbers
        items = [(left, right, ref, *(where[:1] if ref in ranges else where)) for left, right, ref, *where in streets.get(nid, ())]
        new[nid] = street_groups(items, more) + [old[nid][k] for k in kept], kept

    def crowded() -> dict:
        """{link with too many groups: how many too many}, over all streets of the tile."""
        on = Counter(ref for nid, groups in have.items() if nid not in new for g in groups for ref in g.chain or ())
        on.update(ref for groups, _ in new.values() for _, chain in groups for ref in chain)
        return {ref: n - MOST_GROUPS for ref, n in on.items() if n > MOST_GROUPS}
    for nid in streets:
        write(nid)
    ranges |= set(crowded())
    for nid in [nid for nid, (groups, _) in new.items() if any(ranges.intersection(chain) for _, chain in groups)]:
        write(nid)
    for _ in range(3):                  # a group that goes can part a range of its street on another link
        full = crowded()
        if not full:
            break
        spare = defaultdict(list)       # link -> the disc's groups on it, those with the fewest numbers first
        for nid, groups in have.items():
            for k in new[nid][1] if nid in new else range(len(groups)):
                for ref in full.keys() & set(groups[k].chain or ()):
                    spare[ref].append((len(numbers_in(groups[k])), nid, k))
        left = {(nid, k) for ref, some in spare.items() for _, nid, k in sorted(some)[:full[ref]]}
        gone |= left
        for nid in sorted({nid for nid, _ in left}):
            write(nid)
    sides = sum(_sides(groups) - _sides(old[nid]) for nid, (groups, _) in new.items())
    dropped = sum(len(old[nid]) - len(kept) for nid, (_, kept) in new.items())
    for nid, (groups, _) in new.items():
        records[nid] = join_groups(groups)
    new_bounds = [0]
    for r in records:
        new_bounds.append(new_bounds[-1] + len(r))
    if new_bounds[-1] > 0xFFFFFF:
        raise ValueError("House-number payload exceeds its 24-bit index")
    head = bytearray(section[:p_off])
    for i, b in enumerate(new_bounds):
        head[t_off + 3 * i:t_off + 3 * i + 3] = b.to_bytes(3, "big")
    pack_into(">I", head, 36, entries + sides)
    pack_into(">I", head, 44, new_bounds[-1])
    body = bytes(head) + b"".join(records)
    out = bytearray(body + bytes(-len(body) % 4))
    pack_into(">I", out, 16, len(out) - 20)
    return bytes(out), dropped
