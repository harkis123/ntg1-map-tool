"""Which street record of a tile a road belongs to (``osm_xac.build``).

A tile's name table (``ZE-NAMEN``) has a street once for each place it runs through: a
record is a text and a place (its parent in ``ZE-NAMEN-MMI``). V19's 21 Lithuanian tiles have
19,436 street records for 7,934 texts, up to 30 of one text in a tile, each with links,
house numbers and a place of its own. No two of a tile have the same text and the same
place (Lithuania, Latvia, Estonia; 3 records of 96,144 in Czechia, 40 of 9,076 in
Luxembourg). A name on a link is a street (class 11) or, on one link each, the centre of a
place (class 10); the places (8 a town, 9 a village or district of one, below 8 the areas
above) have no links.

A road on a link of the disc keeps that link's records, and in a country whose names compare
word for word (Lithuania) gets that of its own street besides, when the disc's are of
another name (``renamed``). ``Records.assign`` finds the record of the other roads that have
a name:

1. **Street.** Roads of one text within ``JOIN_M`` of each other are one street, as in
   destination entry (``lit_update``). 90 % of V19's records have no wider gap between
   their links; of the records that share a text with another street of the tile without
   touching it, 95 % are farther from it (Lithuania; both are clearer in the other countries).
2. **Place.** Each road of the street votes, with its length, for the place of the street of
   the disc nearest to it. A village counts only within ``VILLAGE_M`` of one of its
   streets, beyond that the town above it: in Lithuania the nearest street's village is a
   street's own in 6,397 of 7,502 cases up to 200 m, in 52 of 301 beyond (else mostly the town).
   In Lithuania the town that the street's houses name (``addr:city``) goes before that
   guess, if the disc has it as a place around: destination entry puts the street there
   (``lit_places``), and on V19 the place of a street's record is the one destination entry
   has the street in, for 97.6 % of its 27,148 streets. Elsewhere destination entry goes by
   the streets around too, and ``addr:city`` may be something else than the disc's places
   (Denmark's is the postal district: right for 64 % of the disc's own streets in ``DM06``,
   the nearest street's place for 96 %).
3. **Record.** One of the street's name with a link within ``JOIN_M`` is the street's own: that
   of its place, else the nearest. Else the one of its name and place, or a new one. But not
   if that has a street already with a house number in common: the unit takes the first
   group of a record that has the number (docs/archive/REA-HOUSE-POSITION.md), a house in the
   other village. Then the street gets a new record of the nearest place without a street of
   the name.

Test on V19 itself (without houses): a piece of a street taken out of the tile and assigned
again gets its own record, or a new one of the right place, in 83 % of 28,072 cases in
Lithuania (87 % in Latvia, 83 % in Czechia); in 13 % the record of the same street next to
it, across the edge of a place; in 0.7 % a street more than 300 m away.

Records of one text whose roads meet are pieces of one street and name each other in the
auxiliary table of ``ZE-NAMEN-MMI`` (``Records.meeting``, ``name_order.with_pieces``).

The houses of a village without street names have only the village in OSM (``addr:place``).
The disc names such a village's roads after it, and so does ``village_roads``.
"""
from __future__ import annotations

import collections
import math
from dataclasses import dataclass
from typing import Optional

from .lit_places import disc_name
from .lit_update import JOIN_M
from .name_order import NO_PARENT, NameRecord
from .osm_house_numbers import near_to, nearest_links

STREET, VILLAGE, TOWN = 11, 9, 8        # low byte of a name's class
VILLAGE_M = 200.0
AROUND_M = 6000.0                       # a street lies in a place that its houses name when one of the place's streets is this
                                        # near: so 99.9 % of V19's 19,109 Lithuanian streets with others in their place
ASIDE_M = 100.0
MOST_BESIDE = 3                         # names a road takes from houses; on V19 a link has up to 10 names, one in 700 has 4 or more
MOST_NAMES = 1 << 15                    # of a tile (``xac_refs.rebuild_names``); the disc has 13,411 at most


def _metres(y: float) -> tuple:
    """Metres per native unit, west-east and south-north, at the native latitude ``y``."""
    return 111320 / 72000 * math.cos(math.radians(y * 0.000009)), 111320 * 0.000009


def _off(a, b, x, y, mx, my) -> float:
    """Metres from the point (x, y) to the link a-b."""
    ax, ay, dx, dy = (a[0] - x) * mx, (a[1] - y) * my, (b[0] - a[0]) * mx, (b[1] - a[1]) * my
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / ll))
    return math.hypot(ax + t * dx, ay + t * dy)


def metres_off(road: tuple, point: tuple) -> float:
    """Metres from ``point`` to the ``road`` (a, b), native units."""
    return _off(*road, *point, *_metres(point[1]))


def pieces(roads: dict, join: float = JOIN_M) -> list:
    """``roads`` ({road: (a, b)} in native units) of one name as streets, [[road, ...], ...]:
    the roads that touch, or have ends within ``join`` metres of each other."""
    if not roads:
        return []
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b in roads.values():
        parent[find(a)] = find(b)
    if len({find(p) for p in list(parent)}) > 1:
        ys = [p[1] for p in parent]
        mx, my = min(_metres(min(ys))[0], _metres(max(ys))[0]), _metres(0)[1]
        cx, cy = int(join / mx) + 1, int(join / my) + 1
        cells = collections.defaultdict(list)
        for p in list(parent):
            cells[(p[0] // cx, p[1] // cy)].append(p)
        for (gx, gy), here in cells.items():
            for near in ((gx, gy), (gx + 1, gy), (gx - 1, gy + 1), (gx, gy + 1), (gx + 1, gy + 1)):
                for q in cells.get(near, ()):
                    for p in here:
                        if find(p) != find(q):
                            m = _metres((p[1] + q[1]) / 2)
                            if math.hypot((p[0] - q[0]) * m[0], (p[1] - q[1]) * m[1]) <= join:
                                parent[find(q)] = find(p)
    out = collections.OrderedDict()
    for road, (a, _) in roads.items():
        out.setdefault(find(a), []).append(road)
    return list(out.values())


class _Near:
    """The nearest of the ``roads`` [(a, b)] to a point: (its index, metres). By a grid."""

    def __init__(self, roads: list):
        from .osm_xac import _LinkGrid, _Spot

        class Grid(_LinkGrid):
            CELL = 256                  # one search for each road, in towns too: small cells
        self.roads = roads
        self.grid = Grid({k: _Spot((k, 0), (k, 1)) for k in range(len(roads))}, {(k, e): r[e] for k, r in enumerate(roads) for e in (0, 1)})

    def __call__(self, x: float, y: float) -> tuple:
        mx, my = _metres(y)
        unit = min(mx, my)              # the grid's rings are bounded by the distance in native units
        k = self.grid.nearest(x, y, lambda k, x, y: (_off(*self.roads[k], x, y, mx, my) / unit) ** 2)
        return k, _off(*self.roads[k], x, y, mx, my)


def village_roads(points: list, roads: dict, named) -> dict:
    """{road: place}: the roads that take a village's name. ``points``: the houses with a place and
    no street (``osm_house_numbers.place_points``: [((x, y), place, number)]); ``roads``:
    {road: (a, b)}, without motorways and trunk roads (on V19 0.4 % of the links called
    after a village are of classes 1 and 2); ``named``: the roads with a name of their own
    in OSM. A road without one takes the name of the place whose houses it is the nearest
    road of, within ``JOIN_M`` (of several places the one with most of them); a house beside
    a named road gives no road a name."""
    if not points or not roads:
        return {}
    ids, votes = list(roads), collections.defaultdict(collections.Counter)
    near, beside = _Near([roads[i] for i in ids]), near_to(roads.values())
    for (x, y), place, _ in points:
        if not beside((x, y)):          # most are the neighbour tiles'; the rings of cells to the nearest road are many
            continue
        k, off = near(x, y)
        if off <= JOIN_M and ids[k] not in named:
            votes[ids[k]][place] += 1
    return {road: min(c, key=lambda p: (-c[p], p)) for road, c in votes.items()}


def roads_by_houses(houses: list, roads: dict, named: dict, word, minor: dict) -> dict:
    """{road: [streets]}: the streets a road is called after for the houses beside it, besides
    the name it has. ``houses``: [((x, y), street, number, ...)] (``osm_house_numbers.
    address_points``); ``roads``: {road: (a, b)}; ``named``: {word of a name: [its roads]};
    ``word``: a name's word; ``minor``: the roads that may take a name.

    Houses can stand where their street has no road within ``JOIN_M``: the street is still
    ``highway=proposed`` in OSM and a track without a name leads to them (new quarters), or
    they are farms on a drive of their own. So with 47,000 of Lithuania's 1,085,000
    addresses. The nearest road, within ``JOIN_M``, takes the name, for the number to have a
    road there; one without a name rather than one that has its own and is up to ``ASIDE_M``
    nearer, since the unit may show either name of a road with two. Of several streets a
    road takes those with most houses, ``MOST_BESIDE`` at most."""
    if not houses or not minor:
        return {}
    ends = {p: p for r in roads.values() for p in r}
    alone = [h for h, best in zip(houses, nearest_links(houses, ends, roads, named, lambda name: [word(name)])) if best is None]
    own = {road for some in named.values() for road in some}
    kinds = []                          # the roads without a name, then all: [(ids, quick test, nearest)]
    for ids in ([i for i in minor if i not in own], list(minor)):
        lines = [minor[i] for i in ids]
        kinds.append((ids, near_to(lines), _Near(lines) if ids and alone else None))
    votes = collections.defaultdict(collections.Counter)
    for (x, y), street, *_ in alone:
        found = []
        for ids, beside, near in kinds:
            if beside((x, y)):          # else a house of a neighbour tile
                k, off = near(x, y)
                if off <= JOIN_M:
                    found.append((off, ids[k]))
        if found:
            (off, road), (least, _) = found[0], found[-1]
            votes[road if off <= least + ASIDE_M else found[-1][1]][street] += 1
    return {road: sorted(c, key=lambda s: (-c[s], s))[:MOST_BESIDE] for road, c in votes.items()}


def _pairs(at: dict) -> set:
    """{(i, j)}, i < j: the records that share a node; ``at``: {node: {records}}."""
    return {(i, j) for ids in at.values() if len(ids) > 1 for i in ids for j in ids if i < j}


@dataclass(slots=True)
class _Street:
    """Roads of one name that are one street and are to get a record."""
    text: str                   # the name as the disc spells it
    roads: list                 # its roads
    lines: list                 # [(a, b)], the ends of each
    place: int                  # the place it is in,
    like: Optional[int]         # and a street of the disc there
    told: bool                  # its houses name the place, else the streets around
    houses: int
    numbers: set                # of its houses


class Records:
    """The street records of an old tile, and those that its new roads add.

    ``records``: ``name_order.NameRecord`` of every name with its parent; ``classes``: the class
    code of each catalog row; ``links``: [(a, b, name IDs)] of the old tile, the ends in
    native units; ``key``, ``text``: a name's key and its spelling on the disc
    (``model_osm.normalize_name``, ``street_names.disc_text``); ``numbers``: {record: its house
    numbers on the disc}."""

    def __init__(self, records: list, classes: list, links: list, key, text, numbers: Optional[dict] = None):
        self.records, self.key, self.text, self.numbers = records, key, text, numbers or {}
        self.kind = [classes[r.row] & 255 for r in records]
        self.of_key, self.of_text = collections.defaultdict(list), collections.defaultdict(list)
        for i, r in enumerate(records):
            if self.kind[i] == STREET:
                self._add(i, key(r.text), r.text)
        at = collections.defaultdict(set)
        self.links = collections.defaultdict(list)      # street record -> its links on the disc
        self.near = []                                  # the disc's links with a street: (a, b, its first record)
        for a, b, ids in links:
            streets = [i for i in ids if self.kind[i] == STREET]
            for i in streets:
                self.links[i].append((a, b))
                at[a].add(i)
                at[b].add(i)
            if streets:
                self.near.append((a, b, streets[0]))
        self.boxes = {i: (min(p[0] for l in ls for p in l), min(p[1] for l in ls for p in l),
                          max(p[0] for l in ls for p in l), max(p[1] for l in ls for p in l)) for i, ls in self.links.items()}
        self.nearest = _Near([(a, b) for a, b, _ in self.near])
        self.streets_of = collections.defaultdict(list)     # place -> its streets with a link
        for i in self.boxes:
            if self.place_of(i) != NO_PARENT:
                self.streets_of[self.place_of(i)].append(i)
        self.met = _pairs(at)                   # the records whose roads meet on the disc
        # streets by the record they got: "place" (the disc's of the name and place), "near", "new", "around" (a new
        # one of a place around), "shared" (another street's, with a number in common), "not writable" (none)
        self.counts = collections.Counter()
        self._ids, self._words = {}, {}

    def _add(self, i: int, key: str, text: str) -> None:
        if key:
            self.of_key[key].append(i)
        self.of_text[text].append(i)

    def is_street(self, i: int) -> bool:
        return self.kind[i] == STREET

    def place_of(self, i: int) -> int:
        return self.records[i].parent & NO_PARENT

    def word(self, name: str) -> str:
        """What the streets of a name have in common: its key, or its text where that is empty."""
        if name not in self._words:
            self._words[name] = self.key(name) or self.text(name)
        return self._words[name]

    def meeting(self, names: dict, ends: dict, texts: list) -> tuple:
        """The street records whose roads meet, by what ``names`` ({road: [name IDs]}) and
        ``ends`` ({road: (node, node)}) say, and did not on the disc. [(i, j)] of one text:
        pieces of one street, which the disc ties to each other (3,767 of 3,777 in
        Lithuania; ``name_order.with_pieces``). {i} that meet one of another text: streets
        with a crossing (``name_order.with_street_bits``). ``texts``: of all records, the
        new ones included."""
        at = collections.defaultdict(set)
        for road, ids in names.items():
            for i in ids:
                if i >= len(self.records) or self.is_street(i):
                    for node in ends[road]:
                        at[node].add(i)
        new = _pairs(at) - self.met
        return (sorted((i, j) for i, j in new if texts[i] == texts[j]),
                {k for i, j in new if texts[i] != texts[j] for k in (i, j)})

    def ids(self, name: str) -> list:
        """Every record that a street of this name can have (in all places): those of its key,
        or of its text where the key is empty."""
        if name not in self._ids:
            key = self.key(name)
            self._ids[name] = self.of_key.get(key, []) if key else self.of_text.get(self.text(name), [])
        return self._ids[name]

    def place(self, roads: list) -> tuple:
        """(the place of a street with these ``roads`` [(a, b)], the record of the disc's
        street it was taken from); (``NO_PARENT``, None) in a tile without streets."""
        votes = {}                              # place -> [metres of road, metres to its nearest street, that record]
        for a, b in roads if self.near else ():
            k, off = self.nearest((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            i, (mx, my) = self.near[k][2], _metres((a[1] + b[1]) / 2)
            vote = votes.setdefault(self.place_of(i), [0.0, off, i])
            vote[0] += max(1.0, math.hypot((a[0] - b[0]) * mx, (a[1] - b[1]) * my))
            if off < vote[1]:
                vote[1:] = off, i
        if not votes:
            return NO_PARENT, None
        place = max(votes, key=lambda p: (votes[p][0], -votes[p][1], -p))
        _, off, i = votes[place]
        while off > VILLAGE_M and place != NO_PARENT and self.kind[place] == VILLAGE and self.place_of(place) != NO_PARENT:
            place = self.place_of(place)
        return place, i

    def nearest_place(self, roads: list, places, reach: float = math.inf) -> Optional[tuple]:
        """(place, its street on the disc) of the one of ``places`` whose streets come nearest
        to the middle of ``roads``; None when none is within ``reach`` metres."""
        a, b = roads[len(roads) // 2]
        x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        (mx, my), best = _metres(y), (reach, None)
        for place in places:
            for i in self.streets_of.get(place, ()):
                x0, y0, x1, y1 = self.boxes[i]
                if math.hypot(max(x0 - x, x - x1, 0) * mx, max(y0 - y, y - y1, 0) * my) < best[0]:
                    off = min(_off(a, b, x, y, mx, my) for a, b in self.links[i])
                    if off < best[0]:
                        best = off, (place, i)
        return best[1]

    def towns(self, held: dict) -> dict:
        """{name: [places]}: what the disc has for the town or village a house names: the
        places called so and the districts of the town. A district is to the disc a village
        of the town like any other, but most houses on its streets name the town (``held``:
        {record of the disc: its houses [(number, town)]}): so 31 districts of Vilnius and
        Kaunas, and 4 villages of the 599 others in nine Lithuanian tiles."""
        named, out = collections.defaultdict(collections.Counter), collections.defaultdict(list)
        for i, lived in held.items():
            named[self.place_of(i)].update(town for _, town in lived if town)
        for place, kind in enumerate(self.kind):
            if kind in (TOWN, VILLAGE):
                out[disc_name(self.records[place].text)].append(place)
                above = self.place_of(place)
                if kind == VILLAGE and above != NO_PARENT and named[place]:
                    town = disc_name(self.records[above].text)
                    if 2 * named[place][town] > sum(named[place].values()):
                        out[town].append(place)
        return out

    def _nearest(self, candidates: list, roads: list):
        """The record among ``candidates`` whose links on the disc come nearest to ``roads``,
        within ``JOIN_M``; None without one."""
        best = None
        spots = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in roads] + [p for l in roads for p in l]
        mx, my = _metres(spots[0][1])
        rx, ry = JOIN_M / mx + 1, JOIN_M / my + 1
        for i in candidates:
            if i not in self.boxes:
                continue
            x0, y0, x1, y1 = self.boxes[i]
            for x, y in spots:
                if x0 - rx <= x <= x1 + rx and y0 - ry <= y <= y1 + ry:
                    off = min(_off(a, b, x, y, mx, my) for a, b in self.links[i])
                    if off <= JOIN_M and (best is None or off < best[0]):
                        best = (off, i)
        return best and best[1]

    def homes(self, houses: list, roads: dict, wanted: dict) -> dict:
        """{(word of a name, road): [(number, town or None)]}: the ``houses`` ``assign`` has,
        each at the nearest road of its street's name, where its number goes
        (``osm_house_numbers.place``): a road with such a record of the disc, or one of
        ``wanted`` ({text: [roads that get a record of it]})."""
        named = collections.defaultdict(dict)   # word -> its roads
        for road, (_, _, _, had) in roads.items():
            for i in had:
                if self.is_street(i):
                    named[self.word(self.records[i].text)][road] = None
        for road in (road for some in wanted.values() for road in some):
            named[self.word(roads[road][2])][road] = None
        out, spelled = collections.defaultdict(list), {None: None}
        ends, lines = {p: p for r in roads.values() for p in r[:2]}, {road: r[:2] for road, r in roads.items()}
        for (_, _, number, *town), best in zip(houses, nearest_links(houses, ends, lines, named, lambda name: [self.word(name)])):
            if best is not None:
                town = town[0] if town else None
                if town not in spelled:
                    spelled[town] = disc_name(town)
                out[best[3], best[1]].append((number, spelled[town]))
        return out

    def of_one_town(self, parts: list, roads: dict) -> list:
        """``parts`` ([roads, houses [(number, town)], the town most of them name or None]) of one
        name, those of one town put together that have no house number in common and lie
        within ``AROUND_M`` of each other: destination entry has one street of a name in a
        settlement, with all its numbers, and the unit looks for the number in the record
        beside that street. The farms of a village without street names are such parts, and
        a street that goes on behind a field. With each its first part, the one with most houses."""
        out = []                        # [roads, houses, town, first part, numbers]
        for street, houses, town in sorted(parts, key=lambda part: -len(part[1])):
            (x, y), numbers = roads[street[0]][0], {n for n, _ in houses}
            mx, my = _metres(y)
            for other in out if town else ():
                if other[2] == town and not numbers & other[4] and any(
                        math.hypot((roads[road][0][0] - x) * mx, (roads[road][0][1] - y) * my) <= AROUND_M for road in other[0]):
                    other[0], other[1], other[4] = other[0] + street, other[1] + houses, other[4] | numbers
                    self.counts["parts"] += 1
                    break
            else:
                out.append([street, houses, town, street, numbers])
        return [part[:4] for part in out]

    def streets(self, wanted: dict, roads: dict, homes: dict, towns: dict) -> list:
        """The ``_Street``s of the roads that get a record (``wanted``: {text: [road]}), each
        with its place: the disc's for the town that most of its houses name (``homes``,
        ``towns``), without one the place of the streets around (``place``). In the order in
        which they choose: one that is only guessed to be in its place makes way for those
        whose houses name it, one with few houses for one with many."""
        out = []
        for text in sorted(wanted):
            word = self.word(roads[wanted[text][0]][2])
            parts = []
            for street in pieces({road: roads[road][:2] for road in wanted[text]}):
                lived = [house for road in street for house in homes.get((word, road), ())]
                votes = collections.Counter(town for _, town in lived if town)
                parts.append((street, lived, min(votes, key=lambda t: (-votes[t], t)) if votes else None))
            for street, lived, town, first in self.of_one_town(parts, roads):
                lines, most = [roads[road][:2] for road in street], [roads[road][:2] for road in first]
                place, told = self.place(most), None
                if town:
                    places = towns.get(town, ())
                    told = place if place[0] in places else self.nearest_place(most, places, AROUND_M)
                out.append(_Street(text, street, lines, *(told or place), told is not None, len(lived), {n for n, _ in lived}))
        return sorted(out, key=lambda st: (not st.told, -st.houses))

    def crowded(self, roads: dict, houses: list) -> dict:
        """{road: {records of the disc}}: the roads that leave a record (``roads`` and ``houses`` as
        ``assign`` has them). V19 has the streets of a name in several villages of a commune in
        one record here and there, and where two parts of it, more than ``JOIN_M`` apart, have
        a house number in common, the unit shows the first for both: so for 4,000 of
        Lithuania's addresses. The part with most houses keeps the record."""
        of = collections.defaultdict(list)
        for road, (_, _, _, had) in roads.items():
            for i in had:
                if self.is_street(i):
                    of[i].append(road)
        out, homes = collections.defaultdict(set), self.homes(houses, roads, {})
        for i, some in of.items():
            word, taken = self.word(self.records[i].text), set()
            parts = [(part, {n for road in part for n, _ in homes.get((word, road), ())})
                     for part in pieces({road: roads[road][:2] for road in some})]
            for part, numbers in sorted(parts, key=lambda p: -len(p[1])) if len(parts) > 1 else ():
                if numbers & taken:
                    for road in part:
                        out[road].add(i)
                else:
                    taken |= numbers
        return dict(out)

    def assign(self, roads: dict, renamed: bool = False, houses: list = (), leaves: Optional[dict] = None) -> tuple:
        """({road: [name IDs]}, [the new records]). ``roads``: {road: (a, b, the name OSM has
        for it or None, the name IDs of the disc's link under it)}. The new records follow
        the old ones in the numbering, by text and place. ``houses``: [((x, y), street,
        number)] (``osm_house_numbers.address_points``), with the town as a fourth where
        that is to say the place of the street. ``renamed``: a road whose streets
        on the disc all have another name gets the street of its name as well: it was
        renamed (``LVOVO GATVE``, now "Lvivo gatvė"), is spelled in another way (``S. BATORO
        GATVE``, "Stepono Batoro gatvė"), or lies on the disc's link of the street next to
        it. Destination entry has the street by its name in OSM, so the tile must; the disc's
        name stays, because destination entry keeps that too. ``leaves``: {road: {records}} that
        its street does not get (``crowded``)."""
        from .street_names import writable
        names = {road: list(had) for road, (_, _, _, had) in roads.items()}
        spelled, wanted = {}, collections.defaultdict(list)
        for road, (a, b, name, had) in roads.items():
            on_disc = {self.key(self.records[i].text) for i in had if self.is_street(i)} if name else ()
            if name and (not on_disc or renamed and self.key(name) not in on_disc):
                if name not in spelled:
                    spelled[name] = self.text(name)
                wanted[spelled[name]].append(road)
        homes, held = self.homes(houses, roads, wanted), collections.defaultdict(list)
        for (word, road), lived in homes.items():       # record of the disc -> the houses on its roads
            for i in roads[road][3]:
                if self.is_street(i) and self.word(self.records[i].text) == word:
                    held[i] += lived
        taken = collections.defaultdict(set)    # record of the disc, or (text, place) of a new one -> its house numbers
        for i in set(self.numbers) | set(held):
            taken[i] = self.numbers.get(i, set()) | {n for n, _ in held.get(i, ())}
        streets = self.streets(wanted, roads, homes, self.towns(held))
        room = len(self.records) + len(streets) <= MOST_NAMES       # for a record for each of them
        new = {}                                # (text, place) -> [the record its class is copied from, roads]
        for st in streets:
            key, place, like = self.key(roads[st.roads[0]][2]), st.place, st.like
            known = self.of_text.get(st.text) or (self.of_key.get(key) if key else None) or []
            left = set().union(*(leaves.get(road, ()) for road in st.roads)) if leaves else ()
            here = {self.place_of(i): i for i in reversed(known)}       # place -> its record of the name on the disc
            how, i = "place", self._nearest([i for i in known if self.place_of(i) == place and i not in left], st.lines)
            if i is None:
                how, i = "near", self._nearest([i for i in known if i not in left], st.lines)
            if i is None:                       # no street of the name within JOIN_M
                i = here.get(place)
                how = "new" if i is None else "place"
                if i in left or st.numbers & taken[(st.text, place) if i is None else i]:
                    free = [p for p in self.streets_of if p not in here and (st.text, p) not in new] if room else ()
                    how, other = "shared", self.nearest_place(st.lines, free)
                    if other is not None:
                        how, i, (place, like) = "around", None, other
            if i is None and not writable(st.text):     # a name with nothing the disc can spell ("µ")
                self.counts["not writable"] += 1
                continue
            self.counts[how] += 1
            taken[(st.text, place) if i is None else i] |= st.numbers
            if i is None:
                new.setdefault((st.text, place), [like, []])[1].extend(st.roads)
            else:
                for road in st.roads:
                    names[road].append(i)
        added = []
        for text, place in sorted(new):
            like, street = new[(text, place)]
            model = self.records[like if like is not None else 0]
            i = len(self.records) + len(added)
            added.append(NameRecord(text, model.row, False, None, None, place))
            self._add(i, self.key(roads[street[0]][2]), text)
            for road in street:
                names[road].append(i)
        self._ids.clear()
        return names, added
