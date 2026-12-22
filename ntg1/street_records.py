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
3. **Record.** The one of the street's name and place; else the one of its name whose own links
   come nearest, within ``JOIN_M``; else a new one, of that name and place.

Test on V19 itself: a piece of a street taken out of the tile and assigned again gets its own
record, or a new one of the right place, in 83 % of 28,072 cases in Lithuania (87 % in
Latvia, 83 % in Czechia); in 13 % the record of the same street next to it, across the edge
of a place; in 0.7 % a street more than 300 m away.

Records of one text whose roads meet are pieces of one street and name each other in the
auxiliary table of ``ZE-NAMEN-MMI`` (``Records.meeting``, ``name_order.with_pieces``).

The houses of a village without street names have only the village in OSM (``addr:place``).
The disc names such a village's roads after it, and so does ``village_roads``.
"""
from __future__ import annotations

import collections
import math

from .lit_update import JOIN_M
from .name_order import NO_PARENT, NameRecord
from .osm_house_numbers import near_to

STREET, VILLAGE = 11, 9                 # low byte of a name's class
VILLAGE_M = 200.0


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


def _pairs(at: dict) -> set:
    """{(i, j)}, i < j: the records that share a node; ``at``: {node: {records}}."""
    return {(i, j) for ids in at.values() if len(ids) > 1 for i in ids for j in ids if i < j}


class Records:
    """The street records of an old tile, and those that its new roads add.

    ``records``: ``name_order.NameRecord`` of every name with its parent; ``classes``: the class
    code of each catalog row; ``links``: [(a, b, name IDs)] of the old tile, the ends in
    native units; ``key``, ``text``: a name's key and its spelling on the disc
    (``model_osm.normalize_name``, ``street_names.disc_text``)."""

    def __init__(self, records: list, classes: list, links: list, key, text):
        self.records, self.key, self.text = records, key, text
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
        self.met = _pairs(at)                   # the records whose roads meet on the disc
        self.counts = collections.Counter()     # streets by what they got: "place", "near", "new", "not writable"
        self._ids = {}

    def _add(self, i: int, key: str, text: str) -> None:
        if key:
            self.of_key[key].append(i)
        self.of_text[text].append(i)

    def is_street(self, i: int) -> bool:
        return self.kind[i] == STREET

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
            vote = votes.setdefault(self.records[i].parent & NO_PARENT, [0.0, off, i])
            vote[0] += max(1.0, math.hypot((a[0] - b[0]) * mx, (a[1] - b[1]) * my))
            if off < vote[1]:
                vote[1:] = off, i
        if not votes:
            return NO_PARENT, None
        place = max(votes, key=lambda p: (votes[p][0], -votes[p][1], -p))
        _, off, i = votes[place]
        while off > VILLAGE_M and place != NO_PARENT and self.kind[place] == VILLAGE \
                and self.records[place].parent & NO_PARENT != NO_PARENT:
            place = self.records[place].parent & NO_PARENT
        return place, i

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

    def assign(self, roads: dict, renamed: bool = False) -> tuple:
        """({road: [name IDs]}, [the new records]). ``roads``: {road: (a, b, the name OSM has
        for it or None, the name IDs of the disc's link under it)}. The new records follow
        the old ones in the numbering, by text and place. ``renamed``: a road whose streets
        on the disc all have another name gets the street of its name as well: it was
        renamed (``LVOVO GATVE``, now "Lvivo gatvė"), is spelled in another way (``S. BATORO
        GATVE``, "Stepono Batoro gatvė"), or lies on the disc's link of the street next to
        it. Destination entry has the street by its name in OSM, so the tile must; the disc's
        name stays, because destination entry keeps that too."""
        from .street_names import writable
        names = {road: list(had) for road, (_, _, _, had) in roads.items()}
        spelled, wanted = {}, collections.defaultdict(list)
        for road, (a, b, name, had) in roads.items():
            on_disc = {self.key(self.records[i].text) for i in had if self.is_street(i)} if name else ()
            if name and (not on_disc or renamed and self.key(name) not in on_disc):
                if name not in spelled:
                    spelled[name] = self.text(name)
                wanted[spelled[name]].append(road)
        new = {}                                # (text, place) -> [the record its class is copied from, roads]
        for text in sorted(wanted):
            key = self.key(roads[wanted[text][0]][2])
            known = self.of_text.get(text) or (self.of_key.get(key) if key else None) or []
            for street in pieces({road: roads[road][:2] for road in wanted[text]}):
                at = [roads[road][:2] for road in street]
                place, like = self.place(at)
                how, i = "place", next((i for i in known if self.records[i].parent & NO_PARENT == place), None)
                if i is None:
                    how, i = "near", self._nearest(known, at)
                if i is not None:
                    for road in street:
                        names[road].append(i)
                elif writable(text):            # not a name with nothing the disc can spell ("µ")
                    how = "new"
                    new.setdefault((text, place), [like, []])[1].extend(street)
                else:
                    how = "not writable"
                self.counts[how] += 1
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
