"""Settlements that destination entry lacks, added from OpenStreetMap (docs/LIT.md, "New
places").

NAVTEQ's 2017 data names 1,771 places in Lithuania, OpenStreetMap has 20,925 settlements
there. ``enter`` works on the result of ``lit_update`` and writes only what the original
itself has:

* a settlement is a **locality** (type 3 with field 57 = 0) of the commune around it, with
  a position and a name page that leads to its centre (type 36). A locality without
  streets is common in the original: 17 in V19's Lithuania, 845 in V16's, 4,259 of
  Romania's 5,957 places;
* the country's **town list** has every name once. A name that several places have leads to
  a list of its own, in which each place is told apart by its commune (a commune by the
  area above it, as ``KAUNO RAJONO SAVIVALDYBE``);
* the commune's list of **centres** (54.6) names every locality;
* the addresses of a village without street names are the house numbers of a **street
  record named like the village**, and the streets of a settlement are its **street set**.

The lists are laid out by the original's own rule (``layout``), which gives every list of
Lithuania's and Latvia's places and streets in V19 and the town lists of Ireland (39,947
names), Poland, Czechia, Slovenia and Romania page for page. The country's records are then
cut into blocks again (``Book.pack``), over new blocks at the end of the file.

Which commune a settlement belongs to is read from the boundaries in the extract: NAVTEQ's
communes in Lithuania are the *seniūnijos* (admin level 6): of the 799 localities with a
position 788 have the commune of the nearest other place in the same area.
"""
from __future__ import annotations

import bisect
import math
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Optional

from .lit import LitError, TokenTable
from .lit_country import house_struct
from .lit_records import Block, Field, Record, Ref
from .lit_update import (END, GROUP, INDEX, MARGIN, PAGE, PLACE_M, SET, STREET, TOWN, PagedList, Session, _byte_fields,
                         _coords, _To, _TEXT_FIELDS, _write_names)
from .model import distance_m, native

CENTRE = 36                     # a named point: a POI, or the centre of a place
FULL = 50                       # most names on a page; a letter with more has an index of its own
BIG = 11                        # a letter with this many names has a page of its own
KINDS = {"city": 5, "town": 4, "village": 3, "hamlet": 2, "isolated_dwelling": 1}
# the countries whose settlements are entered: the admin levels of the areas that the
# disc's communes stand for, and of the areas above them (``NTG1_PLACES``: other codes)
LEVELS = {"LT": ("6", "5")}     # seniūnija, savivaldybė
SAME_M = 2500.0                 # a place of the same name this near is the settlement (V19: up to 2,310 m, then 5,015)
FAST = ("motorway", "motorway_link", "trunk", "trunk_link")      # no place stands on these roads
ROAD_M = 2000.0                 # a place stands on the nearest road, as the original's do, if one is this near
REACH_M = {5: 25000.0, 4: 12000.0}      # an address this near a settlement of the name it gives belongs to it
VILLAGE_M = 8000.0              # ... where the settlement is no city or town
MATCH_M = 400.0                 # a street record of the same name this near is the street
CROSS_M = 1500.0                # the record of a street that crosses a new one is this near
NO_REF = Ref(-1, -1)
IDS = 600_000_000               # ids of new places (field 533); the original's end at 522 million
STEP = 32                       # native units of a block's coarsest grid (shift 5)
NEW = -1                        # the "block" of a record that has none yet: native positions, plain names


def wanted(code: str) -> bool:
    """Whether the settlements of the country ``code`` are entered. ``NTG1_PLACES``: the
    codes, in place of all of ``LEVELS`` (empty: none)."""
    codes = os.environ.get("NTG1_PLACES")
    return code in LEVELS and (codes is None or code in codes.replace(",", " ").split())


# -- the original's lists --------------------------------------------------------------------

def common(a: str, b: str) -> str:
    """What two names start with alike; of a sorted run of names, the first and the last
    have alike what all of them do."""
    n = 0
    while n < len(a) and n < len(b) and a[n] == b[n]:
        n += 1
    return a[:n]


def layout(names: list) -> list:
    """How the original lays out a sorted list: [("index", prefix, from, to) or ("page",
    from, to)] in file order. Up to ``FULL`` names are one page. More have a letter index
    and pages of the names under each letter: a letter with more than ``FULL`` names has an
    index of its own (its prefix is all that the names have in common), one with ``BIG``
    or more has a page of its own, and the letters between those share pages. So the
    names under a letter are never on two pages, and no page has names of two indexes."""
    if len(names) <= FULL:
        return [("page", 0, len(names))]
    out = []

    def index(prefix: str, lo: int, hi: int) -> None:
        out.append(("index", prefix, lo, hi))
        n, a, held = len(prefix), lo, None
        while a < hi:
            c, b = names[a][n:n + 1], a + 1
            while b < hi and names[b][n:n + 1] == c:
                b += 1
            if held is not None and (b - a >= BIG or b - held > FULL):
                out.append(("page", held, a))
                held = None
            if b - a > FULL and c:
                index(common(names[a], names[b - 1]), a, b)
            elif b - a >= BIG:
                out.append(("page", a, b))
            elif held is None:
                held = a
            a = b
        if held is not None:
            out.append(("page", held, hi))
    index("", 0, len(names))
    return out


# -- what the extract says -------------------------------------------------------------------

class Area:
    """The inside of closed lines, by the number of crossings west of a point."""

    ROW = 1000                  # native units

    def __init__(self, segments: list):
        self.rows = defaultdict(list)
        xs = [p[0] for sg in segments for p in sg]
        ys = [p[1] for sg in segments for p in sg]
        self.box = (min(xs), min(ys), max(xs), max(ys))
        for (x0, y0), (x1, y1) in segments:
            if y0 != y1:
                for row in range(min(y0, y1) // self.ROW, max(y0, y1) // self.ROW + 1):
                    self.rows[row].append((x0, y0, x1, y1))

    def __contains__(self, p) -> bool:
        x, y = p
        if not (self.box[0] <= x <= self.box[2] and self.box[1] <= y <= self.box[3]):
            return False
        inside = False
        for x0, y0, x1, y1 in self.rows.get(int(y // self.ROW), ()):
            if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                inside = not inside
        return inside


@dataclass(slots=True)
class Settlement:
    name: str                   # as the disc spells it
    point: tuple                # of its node, native
    rank: int                   # ``KINDS``
    people: int
    zones: tuple = ()           # the areas it lies in, by ``Atlas.levels`` (None: in none)
    codes: Counter = field(default_factory=Counter)     # postcode -> its addresses
    numbers: list = field(default_factory=list)         # [(point, number)] of its addresses without a street
    spot: Optional[tuple] = None    # where destination entry has it (``enter``), for its name on the map (``gdb_places``)


class Atlas:
    """A country's settlements and the administrative areas they lie in. ``levels``: for
    each admin level the areas [(name, ``Area``)], the finest level first."""

    def __init__(self, settlements: list, levels: list):
        self.settlements, self.levels = settlements, levels
        self.by_name = defaultdict(list)
        for i, st in enumerate(settlements):
            self.by_name[st.name].append(i)
            st.zones = self.zones(st.point)

    def zones(self, point) -> tuple:
        return tuple(next((k for k, (_, area) in enumerate(level) if point in area), None) for level in self.levels)

    def settlement_of(self, name: str, point) -> Optional[int]:
        """The settlement called ``name`` (disc spelling) that an address at ``point`` means."""
        best = None
        for i in self.by_name.get(name, ()):
            st = self.settlements[i]
            d = distance_m(st.point, point)
            if d <= REACH_M.get(st.rank, VILLAGE_M) and (best is None or d < best[0]):
                best = (d, i)
        return best and best[1]


def disc_name(name: str) -> str:
    """A settlement's name as the disc spells it: capitals without accents, with only the
    space, the full stop and the hyphen of V19's place names between the letters."""
    from .latin import fold
    text = "".join(c if c.isalnum() or c in ".-" else " " for c in fold(name).upper())
    return " ".join(text.split())


def _boundary(relation: tuple, ways: dict, nodes: dict) -> Optional[Area]:
    """The area of an administrative relation; None when a line is missing or open (a
    neighbour's, cut off by the extract)."""
    segments, ends = [], Counter()
    for kind, ref, _ in relation[1]:
        if kind != "way":
            continue
        if ref not in ways or any(n not in nodes for n in ways[ref][1]):
            return None
        refs = ways[ref][1]
        ends.update((refs[0], refs[-1]))
        points = [native(*nodes[n]) for n in refs]
        segments += zip(points, points[1:])
    return Area(segments) if segments and all(n % 2 == 0 for n in ends.values()) else None


def read_atlas(paths: list, code: str, iso: str, workers: int = 1) -> Atlas:
    """The settlements of the country (``place`` = ``KINDS``, with a name, inside its
    border) from its extracts. A Geofabrik extract holds a strip of the neighbours too:
    509 of the 21,434 settlements in Lithuania's are Latvian, Belarusian or Polish."""
    from .osm_pbf import read_osm
    levels = LEVELS[code]

    def area(t: dict) -> bool:
        return t.get("boundary") == "administrative" and (t.get("admin_level") in levels or (
            t.get("admin_level") == "2" and iso in (t.get("ISO3166-1"), t.get("ISO3166-1:alpha2"))))
    found, relations, ways, nodes = {}, {}, {}, {}
    for path in paths:
        got = read_osm(path, relations=area, workers=workers).relations
        lines = {ref for _, members in got.values() for kind, ref, _ in members if kind == "way"}
        osm = read_osm(path, ways=lambda t: False, way_ids=lines, workers=workers,
                       node_tags=lambda t: t.get("place") in KINDS and bool(t.get("name")))
        relations.update(got)
        ways.update(osm.ways)
        nodes.update(osm.nodes)
        found.update({n: (osm.nodes[n], t) for n, t in osm.node_tags.items()})
    by_level = defaultdict(list)
    for rid in sorted(relations):
        inside = _boundary(relations[rid], ways, nodes)
        if inside is not None:
            by_level[relations[rid][0]["admin_level"]].append((disc_name(relations[rid][0].get("name", "")), inside))
    if not by_level["2"]:
        raise LitError("the extracts of %s have no closed border of the country" % code)
    settlements = []
    for n in sorted(found):
        place, t = found[n]
        point, name = native(*place), disc_name(t["name"])
        if name and any(point in inside for _, inside in by_level["2"]):
            people = re.match(r"\d+", t.get("population", ""))
            settlements.append(Settlement(name, point, KINDS[t["place"]], int(people.group()) if people else 0))
    return Atlas(settlements, [by_level[level] for level in levels])


class Homes:
    """The addresses of the country with the settlement each belongs to: ``points`` as
    ``lit_update.entry_points`` has them, with the address's place in ``number`` and
    ``home`` for its number. OpenStreetMap's Lithuanian addresses name their settlement in
    ``addr:city`` (1,085,118 of 1,085,313)."""

    def __init__(self, atlas: Atlas, raw=()):
        from array import array
        from .lit_update import Points
        self.points, self.number, self.home = Points(), array("i"), array("i")
        self.lost = Counter()           # addresses without a settlement: by what was missing
        from .osm_house_numbers import house_numbers
        names = {}
        for (lon, lat), tags in raw:
            street = tags.get("addr:street")
            told = tags.get("addr:city") if street else tags.get("addr:place") or tags.get("addr:city")
            numbers = house_numbers(tags)
            if not told or not numbers:
                self.lost["no settlement or number"] += 1
                continue
            name = names.get(told)
            if name is None:
                name = names[told] = disc_name(told)
            point = native(lon, lat)
            i = atlas.settlement_of(name, point)
            if i is None:
                self.lost["no settlement of the name near"] += 1
                if not street:
                    continue
            else:
                st = atlas.settlements[i]
                if tags.get("addr:postcode"):
                    st.codes[tags["addr:postcode"].strip()] += 1
                if not street:
                    st.numbers += [(point, n) for n in numbers if n < 1 << 20]
                    continue
            for n in numbers:
                self.points.add(point, street, len(self.number))
                self.number.append(n if n < 1 << 20 else 0)
                self.home.append(-1 if i is None else i)


def read(paths: list, code: str, iso: str, raw, workers: int = 1) -> tuple:
    """(``Atlas``, ``Homes``) of a country: its settlements from the extracts ``paths`` and
    its addresses ``raw`` (((lon, lat), tags) of each)."""
    atlas = read_atlas(paths, code, iso, workers)
    return atlas, Homes(atlas, raw)


# -- the country's records while they change ----------------------------------------------------

class Book:
    """The records of a country as one run, open for new ones. A record that is new or
    ``lift``-ed has no block: its positions are native and its names plain until
    ``pack`` cuts the run into blocks."""

    def __init__(self, lit, first: int, last: int):
        s = self.s = Session(lit, first, last)
        self.run = [r for b in s.blocks.values() for r in b.records if r.type != END]
        self.at = {id(r): k for k, r in enumerate(self.run)}
        self.size, self.home = {}, {}           # id(record) -> its bytes as decoded, its (block, entry)
        for bi, b in s.blocks.items():
            for r, n in zip(b.records, b.records[1:]):
                self.size[id(r)] = n.offset - r.offset
                self.home[id(r)] = (bi, r.entry)
        self.before, self.after, self.gone = defaultdict(list), defaultdict(list), set()
        self.end = {}                           # id(the last of replaced records) -> the last in their place
        s.blocks[NEW] = Block(NEW, 0, 0, 24, 0, 0, TokenTable({}, 0), [])   # reads what has no block yet

    def make(self, rtype: int, fields: list, items: list = (), names: Optional[list] = None) -> Record:
        r = Record(rtype, [Field(*f) for f in fields], [[Field(*f) for f in it] for it in items])
        self.s.where[id(r)] = NEW
        self.s.changed[id(r)] = r
        if names is not None:
            self.s.raws[id(r)] = names
        return r

    def lift(self, r) -> Record:
        s, b = self.s, self.s.where[id(r)]
        if b != NEW:
            block = s.blocks[b]
            for f in _coords(r):
                f.value = s.exact.get(id(f)) or block.native(f.value)
            if r.type == PAGE:
                s.raws[id(r)] = [block.tokens.expand(raw) for raw in s.page_raws(r)]
            s.where[id(r)] = NEW
        s.changed[id(r)] = r
        return r

    def native(self, r, value) -> tuple:
        return self.s.native(r, value)

    def set(self, r, fid: int, sub: int, value) -> None:
        for f in r.fields:
            if f.id == fid and f.sub == sub:
                f.value = value
                return
        raise LitError("a type-%d record has no field %d.%d" % (r.type, fid, sub))

    def put(self, r, fid: int, sub: int, value, order: tuple) -> None:
        """``set``, or the field added at its place in ``order`` (the schema's)."""
        if r.get(fid, sub) is not None:
            return self.set(r, fid, sub, value)
        rank = {key: k for k, key in enumerate(order)}
        at = next((k for k, f in enumerate(r.fields) if rank[(f.id, f.sub)] > rank[(fid, sub)]), len(r.fields))
        r.fields.insert(at, Field(fid, sub, value))

    def widen(self, r, points: list) -> None:
        """The box of a place (fields 62 and 61) holds ``points``."""
        low, high = self.native(r, r.get(62)), self.native(r, r.get(61))
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        new = ((min(xs + [low[0]]), min(ys + [low[1]])), (max(xs + [high[0]]), max(ys + [high[1]])))
        if new != (low, high):
            self.lift(r)
            self.set(r, 62, 0, new[0])
            self.set(r, 61, 0, new[1])

    def replace(self, old: list, new: list) -> None:
        """``new`` in place of the records ``old`` of the run, where the first of them was;
        a record may be in both."""
        old = sorted(old, key=lambda r: self.at[id(r)])
        self.gone.update(id(r) for r in old)
        self.before[id(old[0])] += new
        self.end[id(old[-1])] = new[-1]

    def follow(self, r, records: list) -> None:
        """``records`` after the record ``r`` of the run; after what is in its place, where it
        was the last of records that were replaced."""
        self.after[id(self.end.get(id(r), r))] += records

    def stands_for(self, old, new) -> None:
        """Whatever pointed at the record ``old`` points at ``new``."""
        b, e = self.home[id(old)]
        self.s.old._records[b][e] = new

    # -- lists --
    def loose(self, r) -> Record:
        """A record without positions, about to be written anew, has no block any more."""
        self.s.where[id(r)] = NEW
        self.s.changed[id(r)] = r
        return r

    def relist(self, kind: int, owner, entries: list, old: Optional[PagedList] = None) -> list:
        """The records of a list laid out by the original's rule (``layout``), in file order.
        ``entries``: [(text, item, member)] in the list's order; ``old``: the list as it
        was, whose records are used again. ``kind``: ``PAGE``, or ``SET`` for a list whose
        names are those of another list (``member``: the reference to the name).
        ``owner``: whose list it is (field 102)."""
        s, texts, items = self.s, [e[0] for e in entries], [e[1] for e in entries]
        pages = {id(p.items[0]): p for p in old.pages} if old else {}
        firsts = [(p, p.items[0]) for p in old.pages] if old else []
        indexes = {old._prefix(ix): ix for ix in old.indexes} if old else {}
        records, top, index_of = [], None, {}
        for part in layout(texts):
            if part[0] == "index":
                _, prefix, lo, hi = part
                ix = self.loose(indexes.pop(prefix, None) or self.make(INDEX, []))
                ix.fields = [Field(56, 0, 0 if top else 1), Field(102, 0, _To(top) if top else owner),
                             Field(101, 0, hi - lo)] + ([Field(81, 0, prefix.encode("latin-1"))] if prefix else []) \
                    + [Field(45, 0, _To(None, items[lo]))]
                top = top or ix
                index_of[prefix] = (ix, lo, hi)
                records.append(ix)
                continue
            _, lo, hi = part
            page = next((pages.pop(id(it)) for it in items[lo:hi] if id(it) in pages), None) or self.make(kind, [])
            self.loose(page)
            page.fields = [Field(56, 0, 0 if top else 1), Field(102, 0, _To(top) if top else owner)]
            if kind == SET:
                page.fields += [Field(86, 0, e[2]) for e in entries[lo:hi]]
            page.items = items[lo:hi]
            if kind == PAGE:
                page.controls = [0xD0 if top else 0xD1]     # bit 0 is field 56; the rest is computed
                s.raws[id(page)] = [t.encode("latin-1") for t in texts[lo:hi]]
            for it in page.items:
                s.holder[id(it)] = page
            records.append(page)
        for page, item in firsts:               # an old page that no new one took over
            if id(item) in pages:
                self.stands_for(page, s.holder[id(item)])
        if indexes:
            raise LitError("a letter index of a list has no names any more")
        self._letters(texts, items, index_of)
        return records

    def _letters(self, texts: list, items: list, index_of: dict) -> None:
        """The items of a list's letter indexes: a letter leads to its own index, to the
        page that its first name starts, or to that name; the empty letter, of a name that
        is the prefix itself, to the name."""
        for prefix, (ix, lo, hi) in index_of.items():
            n = len(prefix)
            was = {ix.get(83, item=k): it for k, it in enumerate(ix.items)}
            out, a = [], lo
            while a < hi:
                c, b = texts[a][n:n + 1], a + 1
                while b < hi and texts[b][n:n + 1] == c:
                    b += 1
                page = self.s.holder[id(items[a])]
                if c and b - a > FULL:
                    target = _To(index_of[common(texts[a], texts[b - 1])][0])
                else:
                    target = _To(page) if c and page.items[0] is items[a] else _To(None, items[a])
                letter = b"" if not c else ord(c) if ord(c) < 0x80 else c.encode("latin-1")
                item = was.pop(letter, None) or [Field(83, 0, letter), Field(60, 0, None)]
                item[1].value = target
                out.append(item)
                a = b
            if was:
                raise LitError("a letter left its index")
            ix.items = out

    def laid_out(self, lst: PagedList) -> bool:
        """Whether a list as it is follows ``layout``."""
        plan, at = [], 0
        for r in self.list_records(lst):
            n = r.get(101) if r.type == INDEX else len(r.items)
            plan.append(("index", lst._prefix(r), at, at + n) if r.type == INDEX else ("page", at, at + n))
            at += n if r.type != INDEX else 0
        return plan == layout([e[0] for e in lst.entries()])

    def list_records(self, lst: PagedList) -> list:
        """The records of a list as it is, in file order."""
        return sorted(lst.indexes + lst.pages, key=lambda r: self.at[id(r)])

    # -- blocks --
    def order(self) -> list:
        """The run with what was added and without what went."""
        out = []

        def add(r) -> None:
            stack = [r]
            while stack:                    # what follows a new record follows it wherever it is put
                x = stack.pop()
                out.append(x)
                stack.extend(reversed(self.after.pop(id(x), ())))
        for r in self.run:
            for x in self.before.pop(id(r), ()):
                add(x)
            if id(r) not in self.gone:
                add(r)
            else:
                for x in self.after.pop(id(r), ()):
                    add(x)
        if self.before or self.after:
            raise LitError("new records without a place in the run")
        return out

    def estimate(self, r) -> int:
        """The bytes of a record, about: a new one's from its parts, as they come out in
        Lithuania's blocks (names in tokens take half their letters)."""
        if self.s.where[id(r)] != NEW:
            return self.size[id(r)]
        n = len(r.items)
        if r.type == PAGE:
            size, prev = 5 + 3.5 * n, b""
            for raw in self.s.page_raws(r):
                k = 0
                while k < min(len(prev), len(raw), 7) and prev[k] == raw[k]:
                    k += 1
                size, prev = size + 0.6 * (len(raw) - k), raw
            return round(size)
        if r.type == STREET:
            numbers = r.get(52, 10)
            return round(6 + 2 * n + (1 + 1.2 * len(numbers.items) if numbers is not None else 0))
        return {TOWN: 38 + 3 * n, CENTRE: 10, INDEX: 11 + 2 * n, SET: 5 + 4 * n, GROUP: 2 + 2 * n}.get(
            r.type, self.size.get(id(r), 40))

    def pack(self, run: list) -> int:
        """Cut the run (``order``) into the country's blocks, each filled up to a few
        kilobytes below the largest block of the file. A block takes the grid (the step
        stays, the origin and the width follow the positions) and the tokens of the old
        block that most of it comes from. Returns the blocks used."""
        s = self.s
        cap = s.limit - 4 * MARGIN - 1000       # a token table takes up to a kilobyte
        parts, part, size = [], [], 0
        for r in run:
            n = self.estimate(r)
            if part and size + n > cap:
                parts.append(part)
                part, size = [], 0
            part.append(r)
            size += n
        parts.append(part)
        if len(parts) > s.last - s.first + 1:
            raise LitError("the country needs %d blocks and has %d" % (len(parts), s.last - s.first + 1))
        old, base = s.blocks, s.first
        del old[NEW]
        s.blocks, fresh = {}, {}
        s._match.clear()
        for k, bi in enumerate(old):
            part = parts[k] if k < len(parts) else []
            weight = Counter()
            for r in part:
                if s.where[id(r)] != NEW:
                    weight[s.where[id(r)]] += self.size[id(r)]
            base = weight.most_common(1)[0][0] if weight else base
            fresh[bi] = self._fill(bi, part, old, base)
            fresh[bi].records.append(old[bi].records[-1])
        s.blocks = fresh
        for bi, b in fresh.items():
            for r in b.records:
                s.where[id(r)] = bi
        return len(parts)

    def _fill(self, bi: int, part: list, old: dict, base: int) -> Block:
        """The block ``bi`` with the records ``part``, on the grid and in the tokens of ``base``."""
        s, like = self.s, old[base]
        b = Block(bi, 0, like.shift, like.coord_bits, like.x0, like.y0, TokenTable(dict(like.tokens.codes), 0), [])
        s.blocks = {bi: b}
        s._match.pop(bi, None)
        mine = [r for r in part if s.where[id(r)] == base]
        rest = [r for r in part if s.where[id(r)] != base]
        # positions: the block's own keep their values, but for whole steps of the origin
        moving = [(f, f.value if s.where[id(r)] == NEW else s.exact.get(id(f)) or old[s.where[id(r)]].native(f.value))
                  for r in rest for f in _coords(r)]
        own = [f for r in mine for f in _coords(r)]
        if moving:
            step = 1 << b.shift
            kx = max(0, -((min(p[0] for _, p in moving) - b.x0) // step))
            ky = max(0, -((min(p[1] for _, p in moving) - b.y0) // step))
            b.x0, b.y0 = b.x0 - kx * step, b.y0 - ky * step
            for f in own:
                f.value = (f.value[0] + kx, f.value[1] + ky)
            for f, p in moving:
                x, y = (p[0] - b.x0) / step, (p[1] - b.y0) / step
                if f.id == 62:                  # a box keeps what it holds
                    f.value = (math.floor(x), math.floor(y))
                elif f.id == 61:
                    f.value = (math.ceil(x), math.ceil(y))
                else:
                    f.value = (round(x), round(y))
                s.exact[id(f)] = p
        top = max((v for f in own + [f for f, _ in moving] for v in f.value), default=0)
        b.coord_bits = next((bits for bits in (8, 12, 16, 24) if top < 1 << bits), None)
        if b.coord_bits is None:
            raise LitError("block %d: positions too far apart" % bi)
        # names: in the block's tokens; a character that is a token code is freed first
        plain, need = {}, set()
        for r in rest:
            src = s.where[id(r)]
            if r.type == PAGE:
                raws = s.page_raws(r)
                plain[id(r)] = raws if src == NEW else [old[src].tokens.expand(raw) for raw in raws]
                need.update(c for text in plain[id(r)] for c in text)
            else:
                for f in _byte_fields(r):
                    if f.id in _TEXT_FIELDS:
                        raise LitError("a text of a type-%d record cannot change its block" % r.type)
                    need.update(f.value)
        b.records = mine
        for c in sorted(need):
            if c in b.tokens.codes:
                s._free(bi, c, need)
        for r in rest:
            if r.type == PAGE:
                raws = s.raws[id(r)] = [s._tokenize(bi, text) for text in plain[id(r)]]
                _write_names(r, raws)
        b.records = part[:]
        return b


# -- the update --------------------------------------------------------------------------------

# the fields of a place (type 3) in the schema's order
TOWN_FIELDS = tuple((f, s) for f, s in (
    (57, 0), (513, 0), (102, 0), (54, 7), (43, 7), (42, 7), (34, 0), (62, 0), (61, 0), (533, 0), (54, 6), (54, 3),
    (54, 16), (520, 0), (521, 0), (522, 0)))


class _Town:
    """A place of the disc: ``name`` of the town list that its record names (field 102),
    ``texts`` all its names there, ``commune`` the commune's ``_Town`` (its own for a
    commune), ``locals`` a commune's localities in order, ``spot`` where it is (native, None:
    the original does not say), ``node`` the settlement it is, ``new`` its records but the
    first, for a place that is added."""
    __slots__ = ("record", "name", "texts", "commune", "locals", "spot", "zones", "node", "new", "centres", "streets")

    def __init__(self, record, name: str):
        self.record, self.name, self.texts = record, name, [name]
        self.commune, self.locals, self.spot, self.zones, self.node, self.new = self, [], None, (), None, None
        self.centres, self.streets = {}, None


class _Name:
    """A name of the town list: its item, its places [[``_Town``, text in the list of the
    name's places or None, item there]], and that list as it was (None: one place)."""
    __slots__ = ("item", "places", "list")

    def __init__(self, item, places: list, lst):
        self.item, self.places, self.list = item, places, lst


class Stage:
    """The settlements of ``atlas`` entered in the country of the blocks ``first`` ...
    ``last`` of ``lit``. ``roads``: the built roads a place may stand on
    (``lit_update.Roads``), ``count``: a ``Counter`` that gets the counts."""

    def __init__(self, lit, first: int, last: int, atlas: Atlas, roads, count: Counter):
        from .lit_update import choose_collation, communes
        self.book, self.atlas, self.count = Book(lit, first, last), atlas, count
        s = self.s = self.book.s
        self.grid = roads.grid() if roads is not None else None
        self.country = s.blocks[first].records[0]
        if self.country.type != 2:
            raise LitError("block %d does not start with a country" % first)
        self.next_id = IDS + 1_000_000 * self.country.get(513, default=0)
        found = communes(s)
        choose_collation(s, found)
        self.town_list = PagedList(s, self.country.get(54, 4), self.country)
        if not self.town_list.simple():
            raise LitError("the country's town list has names of a form this module does not write")
        self.names, self.towns = {}, {}         # text -> _Name; id(record) -> _Town
        for text, _, item in self.town_list.entries():
            record, _ = s.hit(item[-1].value)
            if record.type == TOWN:
                self.names[text] = _Name(item, [[self._town(record, text), None, item]], None)
            else:
                lst, places = PagedList(s, item[-1].value), []
                for sub, page, it in lst.entries():
                    s.holder[id(it)] = page
                    places.append([self._town(s.hit(it[-1].value)[0], text), sub, it])
                self.names[text] = _Name(item, places, lst)
        if any(ord(ch) > 0x7F for text in self.names for ch in text):
            raise LitError("the rule of the lists is not known for names with accents")     # Ü lies among U
        for r in self.book.run:                 # its own name is the one its record names
            if r.type == TOWN:
                t = self.towns[id(r)]
                own = s.hit(r.get(102))
                t.name = next((x for x in t.texts for _, _, it in self.names[x].places if it is own[1]), t.name)
        for r in self.book.run:
            if r.type != TOWN or r.get(57) != 1:
                continue
            c, ref, seen = self.towns[id(r)], r.get(521), set()
            while ref and ref not in seen:
                seen.add(ref)
                t = self.towns[id(s.hit(ref)[0])]
                t.commune = c
                c.locals.append(t)
                ref = t.record.get(520)
        for c in found:
            t = self.towns[id(c.record)]
            t.streets = c
        self.communes = [t for t in self.towns.values() if t.record.get(57) == 1]
        for t in self.towns.values():
            t.centres = self._centres_of(t)
            t.spot = next((t.centres[x] for x in t.texts if x in t.centres), None)
            if t.spot is None and t is not t.commune and t.record.get(34) is not None:
                t.spot = self.book.native(t.record, t.record.get(34))
            t.zones = atlas.zones(t.spot or self._middle(t))
        # where each commune's data ends: the record after it stays the next one
        self.beyond = {}
        for t in self.communes:
            k = self.book.at[id(s.hit(t.record.get(522))[0])] + 1
            while k < len(self.book.run) and self.book.run[k].type in (STREET, GROUP):
                k += 1
            self.beyond[id(t)] = self.book.run[k] if k < len(self.book.run) else None
        # where each place's street lists are, before anything points elsewhere; the last
        # record of those that are written again
        self.part, self.tail = {id(t): self._part(t) for t in self.towns.values()}, {}
        count["places_before"] = len(self.towns)

    # -- reading --
    def _town(self, record, text: str) -> _Town:
        t = self.towns.get(id(record))
        if t is None:
            t = self.towns[id(record)] = _Town(record, text)
        elif text not in t.texts:
            t.texts.append(text)
        return t

    def _centres_of(self, t: _Town) -> dict:
        """{name: native position} of a place's list of centres (54.6)."""
        ref, out = t.record.get(54, 6), {}
        if ref:
            for text, _, item in PagedList(self.s, ref).entries():
                r, _ = self.s.hit(item[-1].value)
                if r.type == CENTRE:
                    out[text] = self.book.native(r, r.get(34))
        return out

    def _box(self, t: _Town) -> tuple:
        return self.book.native(t.record, t.record.get(62)), self.book.native(t.record, t.record.get(61))

    def _hold(self, t: _Town, points: list) -> None:
        """A place's box holds ``points``, to a step of the coarsest grid, as the original's
        do. (``lit_update`` leaves a box as it is where its block's grid does not reach.)"""
        (x0, y0), (x1, y1) = self._box(t)
        if any(p[0] < x0 - STEP or p[1] < y0 - STEP or p[0] > x1 + STEP or p[1] > y1 + STEP for p in points):
            self.book.widen(t.record, points)
            self.count["boxes_widened_to_what_they_had"] += 1

    def _middle(self, t: _Town) -> tuple:
        (x0, y0), (x1, y1) = self._box(t)
        return (x0 + x1) // 2, (y0 + y1) // 2

    def _apart(self, t: _Town, point) -> float:
        """Metres from a settlement's node to a place of the disc: to its centre, or to its
        box where it has none."""
        if t.spot is not None:
            return distance_m(t.spot, point)
        (x0, y0), (x1, y1) = self._box(t)
        return distance_m((min(max(point[0], x0), x1), min(max(point[1], y0), y1)), point)

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id

    def on_road(self, point) -> tuple:
        """The nearest point of a road, as the original's places stand on one (99% of its
        2,497 centres within 20 m); the point itself where there is none near."""
        g = self.grid
        if g is None:
            return point
        from .lit_update import _X, _Y, _nearest_on
        r, cx, cy = g.roads, point[0] // g.cell, point[1] // g.cell
        for metres in (100.0, 400.0, ROAD_M):
            reach, segments = int(metres // g.cell) + 1 + int(metres * 0.7 // g.cell), []
            for gx in range(cx - reach, cx + reach + 1):
                lo = bisect.bisect_left(g.cells, gx * _X + cy - reach + _Y)
                hi = bisect.bisect_right(g.cells, gx * _X + cy + reach + _Y, lo)
                segments += [((r.ax[i], r.ay[i]), (r.bx[i], r.by[i])) for i in g.which[lo:hi]]
            if segments:
                d, spot = _nearest_on(segments, point)
                if d <= metres:
                    return spot
        return point

    # -- which settlements the disc has --
    def match(self) -> None:
        """Give each settlement the place of the disc that it is: of the same name, within
        ``SAME_M``, the nearest pairs first; a town before a hamlet where both lie in a
        commune's box."""
        pairs = []
        for i, st in enumerate(self.atlas.settlements):
            name = self.names.get(st.name)
            for k, (t, _, _) in enumerate(name.places if name else ()):
                d = self._apart(t, st.point)
                if d <= SAME_M:
                    pairs.append((round(d), -st.rank, -st.people, i, k, t))
        taken = set()
        for d, _, _, i, _, t in sorted(pairs, key=lambda p: p[:5]):
            if t.node is None and i not in taken:
                t.node = i
                taken.add(i)
        self.count["settlements"] = len(self.atlas.settlements)
        self.count["on_the_disc"] = len(taken)
        self.missing = [i for i in range(len(self.atlas.settlements)) if i not in taken]

    # -- the commune of a new place --
    def choose_communes(self) -> dict:
        """{settlement: the ``_Town`` of its commune}: the commune of the nearest place of the
        disc in the same area of the finest level, else in the next one, else of all."""
        by_zone = defaultdict(list)
        for t in self.towns.values():
            point = t.spot or self._middle(t)
            by_zone[None].append((point, t.commune))
            for level, zone in enumerate(t.zones):
                if zone is not None:
                    by_zone[(level, zone)].append((point, t.commune))
        out = {}
        for i in self.missing:
            st = self.atlas.settlements[i]
            for level, key in enumerate([(k, z) for k, z in enumerate(st.zones)] + [None]):
                near = by_zone.get(key) if key is None or key[1] is not None else None
                if near:
                    out[i] = min(near, key=lambda n: distance_m(n[0], st.point))[1]
                    self.count["commune_by_level_%d" % level] += 1
                    break
        return out

    # -- records --
    def _centre(self, owner, name: str, spot: tuple, ident: int) -> list:
        """A place's own list of centres with the one name: [name page, centre]."""
        b, item = self.book, [Field(53, 0, 0), Field(59, 0, b""), Field(60, 0, None)]
        page = b.make(PAGE, [(56, 0, 1), (102, 0, _To(owner))], names=[name.encode("latin-1")])
        page.controls, page.items = [0xD1], [item]
        self.s.holder[id(item)] = page
        centre = b.make(CENTRE, [(102, 0, _To(page, item)), (34, 0, spot), (533, 0, ident)])
        item[-1].value = _To(centre)
        return [page, centre]

    def add(self) -> None:
        """The places the disc lacks, and a centre for those it has without one."""
        b = self.book
        self.new_centres = defaultdict(list)            # id(commune) -> [(name, spot, id of the centre, settlement)]
        self.own_centre = {}                            # id(town) -> its new list of centres, for one that had none
        for i, commune in sorted(self.choose_communes().items()):
            st = self.atlas.settlements[i]
            spot, ident = self.on_road(st.point), self._id()
            r = b.make(TOWN, [(57, 0, 0), (102, 0, None), (34, 0, spot), (62, 0, spot), (61, 0, spot),
                              (533, 0, self._id()), (54, 6, None), (54, 16, NO_REF), (520, 0, NO_REF),
                              (521, 0, _To(commune.record)), (522, 0, None)])
            t = self.towns[id(r)] = _Town(r, st.name)
            t.commune, t.spot, t.zones, t.node = commune, spot, st.zones, i
            t.new = self._centre(r, st.name, spot, ident)
            b.set(r, 54, 6, _To(t.new[0]))
            commune.locals.append(t)
            name = self.names.get(st.name)
            if name is None:
                name = self.names[st.name] = _Name(None, [], None)
            name.places.append([t, None, None])
            self.new_centres[id(commune)].append((st.name, spot, ident, i))
            self.count["added"] += 1
        for t in list(self.towns.values()):             # places of the disc without a centre of their own
            if t.new is not None or t.node is None or t.name in t.centres or any(x in t.centres for x in t.texts):
                continue
            spot, ident = self.on_road(self.atlas.settlements[t.node].point), self._id()
            if t is not t.commune:
                if t.record.get(54, 6):
                    continue
                self.own_centre[id(t)] = self._centre(t.record, t.name, spot, ident)
                b.lift(t.record)
                b.put(t.record, 54, 6, _To(self.own_centre[id(t)][0]), TOWN_FIELDS)
            if t.record.get(34) is None:
                b.lift(t.record)
                b.put(t.record, 34, 0, spot, TOWN_FIELDS)
            t.spot = spot
            b.widen(t.record, [spot])
            b.widen(t.commune.record, [spot])
            self.new_centres[id(t.commune)].append((t.name, spot, ident, t.node))
            self.count["centres_added_to_places_of_the_disc"] += 1

    def _streets_end(self, t: _Town):
        """The last record of a place's own streets part: its list, the sets of its names, the
        groups and, for a commune, its street records."""
        b = self.book
        lo, hi = self.part.get(id(t)) or self._part(t)
        while hi < len(b.run) and b.run[hi].type in (STREET, GROUP):
            hi += 1
        return self.tail.get(id(t), b.run[hi - 1]) if b.run[hi - 1].type in (PAGE, SET, INDEX, TOWN) else b.run[hi - 1]

    def _part(self, t: _Town) -> tuple:
        """Where a place's street list and the sets of its names are in the run: from, to."""
        b = self.book
        if not t.record.get(54, 7):
            k = b.at[id(t.record)] + 1
            return k, k
        return b.at[id(self.s.hit(t.record.get(54, 7))[0])], b.at[id(self.s.hit(t.record.get(42, 7))[0])] + 1

    # -- the lists --
    def _told_apart(self, places: list, base) -> dict:
        """{index in ``places``: text} for places of one name that have no text yet, each
        text once: ``base(town)``, its commune; where two have the same, with the postcode
        or, when that does not tell them apart either, with the nearest larger place."""
        taken = {sub for _, sub, _ in places if sub}
        same = defaultdict(list)
        for k, (t, sub, _) in enumerate(places):
            if not sub:
                same[base(t)].append(k)
        out = {}
        for text, ks in same.items():
            if len(ks) == 1 and text not in taken:
                out[ks[0]] = text
                taken.add(text)
                continue
            codes = [self._code(places[k][0]) for k in ks]
            for k, code in zip(ks, codes):
                told = "%s (%s)" % (text, code)
                if code is None or codes.count(code) > 1 or told in taken:
                    near = ("%s (%s)" % (text, n) for n in self._neighbours(places[k][0]))
                    told = next(x for x in near if x not in taken)
                    self.count["told_apart_by_a_neighbour"] += 1
                else:
                    self.count["told_apart_by_postcode"] += 1
                out[k] = told
                taken.add(told)
        return out

    def _code(self, t: _Town) -> Optional[str]:
        codes = self.atlas.settlements[t.node].codes if t.node is not None else None
        code = codes.most_common(1)[0][0] if codes else ""
        return code if re.fullmatch(r"[0-9A-Z][0-9A-Z -]{2,9}", code) else None

    def _neighbours(self, t: _Town):
        """Names of other settlements, the nearest first; those with more people than this
        place before the rest."""
        me = self.atlas.settlements[t.node] if t.node is not None else None
        point, people = me.point if me else t.spot or self._middle(t), me.people if me else 0
        others = sorted((st for st in self.atlas.settlements if st.name not in t.texts),
                        key=lambda st: (st.people <= people, distance_m(st.point, point)))
        for st in others:
            yield st.name
        for n in range(1, 1000):
            yield str(n)

    def _sorted(self, entries: list) -> list:
        return sorted(entries, key=lambda e: (self.s.key(e[0]), e[0]))

    @staticmethod
    def _item(target) -> list:
        return [Field(53, 0, 0), Field(59, 0, b""), Field(60, 0, target)]

    def town_names(self) -> None:
        """The country's town list with the new names, and the lists of the names that several
        places have, in the order of the names; every place names its item (field 102)."""
        b, s = self.book, self.s
        entries, lists = [], []
        old = b.list_records(self.town_list)
        for name in self.names.values():
            if name.list is not None:
                old += b.list_records(name.list)

        def told_by(t: _Town) -> str:
            if t is not t.commune:
                return t.commune.name
            zone = t.zones[-1] if t.zones else None
            return self.atlas.levels[-1][zone][0] if zone is not None else t.name
        for text, name in sorted(self.names.items(), key=lambda n: (s.key(n[0]), n[0])):
            if name.item is None:
                name.item = self._item(None)
            entries.append((text, name.item, None))
            if len(name.places) == 1:
                t = name.places[0][0]
                name.places[0][2] = name.item
                name.item[-1].value = _To(t.record)
            elif name.list is None or any(item is None for _, _, item in name.places) or any(
                    sub is None for _, sub, _ in name.places):
                for k, sub in self._told_apart(name.places, told_by).items():
                    t = name.places[k][0]
                    name.places[k][1:] = [sub, self._item(_To(t.record))]
                subs = self._sorted([(sub, item, None) for _, sub, item in name.places])
                subs = b.relist(PAGE, _To(None, name.item), subs, name.list)
                name.item[-1].value = _To(subs[0])
                lists += subs
                self.count["names_of_several_places_changed"] += 1
            else:
                lists += b.list_records(name.list)
            for t, _, item in name.places:
                if text == t.name:
                    b.set(t.record, 102, 0, _To(None, item))
            self.count["largest_list_of_one_name"] = max(self.count["largest_list_of_one_name"], len(name.places))
        records = b.relist(PAGE, _To(self.country), entries, self.town_list)
        b.replace(old, records + lists)
        last = records[-1].items[-1]
        b.set(self.country, 54, 4, _To(records[0]))
        b.set(self.country, 43, 4, _To(None, last))
        b.set(self.country, 42, 4, _To(None, lists[-1].items[-1]) if lists else _To(None, last))
        self.count["town_names"] = len(entries)
        self.count["names_of_several_places"] = sum(1 for n in self.names.values() if len(n.places) > 1)

    # -- streets --
    def streets(self, roads, homes: Homes) -> None:
        """The streets of every settlement in its commune's street list and, for a locality,
        in its street set: the record of the name that stands on the street, or a new one
        with the house numbers that the settlement has there. The addresses of a village
        without street names are a street named like the village."""
        from .lit_country import _TYPE_WORDS
        from .lit_update import _nearest_on, _numbers
        from .model_osm import normalize_name
        from .street_names import disc_text, writable
        b, s, count, settlements = self.book, self.s, self.count, self.atlas.settlements

        def key(text: str) -> tuple:        # with the numbers that ``normalize_name`` leaves out
            return normalize_name(text), tuple(sorted(re.findall(r"\d+", text)))
        known = defaultdict(list)               # key -> [(commune, name in its list, record, position)]
        for c in self.communes:
            places = []
            for text, _, _, records in c.streets.names if c.streets is not None and c.streets.usable else ():
                for r in records:
                    places.append(b.native(r, r.get(34)))
                    known[key(text)].append((c, text, r, places[-1]))
            self._hold(c, places)
        place_of = {t.node: t for t in self.towns.values() if t.node is not None}
        self.new_streets = defaultdict(lambda: defaultdict(list))   # id(commune) -> {name: [(place, new record)]}
        self.members = defaultdict(lambda: defaultdict(list))       # id(locality) -> {name: [record]}
        self.crosses = defaultdict(list)        # id(commune) -> [(new record, its name, position, names that cross it)]
        cells = defaultdict(list)
        for i, st in enumerate(settlements):
            cells[(st.point[0] // 5000, st.point[1] // 5000)].append(i)

        def nearest_settlement(p) -> int:
            cx, cy = p[0] // 5000, p[1] // 5000
            near = [(distance_m(settlements[i].point, p), i) for gx in (cx - 1, cx, cx + 1)
                    for gy in (cy - 1, cy, cy + 1) for i in cells.get((gx, gy), ())]
            d, i = min(near, default=(SAME_M + 1, -1))
            return i if d <= SAME_M else -1

        def enter_street(t: _Town, text: str, k: tuple, spot, numbers: set, near: list, crossing=()) -> None:
            """The street of place ``t`` at ``spot`` with ``numbers``; ``near``: the records of
            the name in the commune that stand on it, [(metres, name, record)]; ``crossing``:
            the names that cross it, as ``normalize_name`` gives them."""
            c = t.commune
            if near:
                _, text, r = min(near, key=lambda n: n[0])
                have = [_numbers(x) for _, _, x in near]
                more = numbers - set().union(*[h for h in have if h])
                mine = _numbers(r)
                if more and mine is not None:
                    r.fields = [f for f in r.fields if (f.id, f.sub) != (52, 10)] \
                        + [Field(52, 10, s.shared(house_struct(mine | more)))]
                    s.changed[id(r)] = r
                    if id(r) in b.size:
                        b.size[id(r)] += 2 * len(more) + 4
                    count["house_numbers_added"] += len(more)
                elif more:                      # explicit ranges, which nothing here writes
                    count["house_numbers_not_added"] += len(more)
            else:
                fields = [(34, 0, spot), (85, 0, 0)] + ([(52, 10, s.shared(house_struct(numbers)))] if numbers else [])
                r = b.make(STREET, fields)
                self.new_streets[id(c)][text].append((t, r))
                if crossing:
                    self.crosses[id(c)].append((r, text, spot, tuple(sorted(crossing))))
                known[k].append((c, text, r, spot))
                count["streets_added"] += 1
                count["house_numbers_added"] += len(numbers)
            place = b.native(r, r.get(34))
            b.widen(c.record, [place])
            if t is not c and not any(x is r for x in self.members[id(t)][text]):
                self.members[id(t)][text].append(r)
                b.widen(t.record, [place])

        def usable(t: Optional[_Town]) -> bool:
            if t is None:
                count["streets_of_no_settlement"] += 1
            elif t.commune.streets is None or not t.commune.streets.usable:
                count["streets_of_communes_without_a_usable_list"] += 1
            else:
                return True
            return False
        done = bytearray(len(homes.number))     # the addresses on a road of their street's name
        for st in roads.streets(homes.points) if roads is not None else ():
            parts = defaultdict(list)
            for point, k in st["numbers"]:
                parts[homes.home[k]].append((point, homes.number[k]))
                done[k] = 1
            if not parts:
                xs, ys = [p[0] for p in st["points"]], [p[1] for p in st["points"]]
                parts[nearest_settlement((sum(xs) // len(xs), sum(ys) // len(ys)))] = []
            text = disc_text(st["name"])
            plain = text.replace(",", " ").split()
            if not writable(text) or not plain or all(w in _TYPE_WORDS for w in plain):
                count["streets_without_a_name_to_write"] += 1
                continue
            k = key(text)
            for i, numbers in sorted(parts.items()):
                t = place_of.get(i)
                if not usable(t):
                    continue
                points = [p for p, _ in numbers] or st["points"]
                middle = (sum(p[0] for p in points) // len(points), sum(p[1] for p in points) // len(points))
                spot = _nearest_on(st["segments"], middle)[1]
                near = [(distance_m(pos, spot), name, r) for c2, name, r, pos in known.get(k, ())
                        if c2 is t.commune and _nearest_on(st["segments"], pos)[0] <= MATCH_M]
                enter_street(t, text, k, spot, {n for _, n in numbers if n > 0}, near, st["crossing"])
                count["streets_of_settlements"] += 1
        # houses far from any road of their street's name: the settlement's own street of the
        # name takes them, else they are a street on the road nearest to them
        rest = defaultdict(list)
        for k, home in enumerate(homes.home):
            if not done[k] and home >= 0:
                rest[(home, homes.points.which[k])].append(k)
        for (i, w), ks in sorted(rest.items()):
            text = disc_text(homes.points.names[w])
            t = place_of.get(i)
            if not writable(text) or not usable(t):
                continue
            k, com, xs, ys = key(text), t.commune.streets, homes.points.xs, homes.points.ys
            mine = {id(r) for records in self.members[id(t)].values() for r in records}

            theirs = {id(r) for x in t.commune.locals for records in self.members[id(x)].values() for r in records} \
                if t is t.commune else set()

            def own(r) -> bool:
                of = [com.localities[n][0] for n in com.sets_of.get(id(r), ())]
                if t is t.commune:              # the commune's main place: in no locality's set
                    return not of and id(r) not in theirs
                return id(r) in mine or any(x is t.record for x in of)
            middle = (sum(xs[n] for n in ks) // len(ks), sum(ys[n] for n in ks) // len(ks))
            near = [(distance_m(pos, middle), name, r) for c2, name, r, pos in known.get(k, ())
                    if c2 is t.commune and own(r)]
            enter_street(t, text, k, self.on_road(middle), {homes.number[n] for n in ks if homes.number[n] > 0}, near)
            count["streets_of_houses_far_from_their_road"] += 1
        for i, st in enumerate(settlements):    # villages whose houses have no street
            t = place_of.get(i)
            if not st.numbers or t is None or t.commune.streets is None or not t.commune.streets.usable:
                continue
            spot = t.spot or self.on_road(st.point)
            near = [(distance_m(pos, spot), name, r) for c2, name, r, pos in known.get(key(t.name), ())
                    if c2 is t.commune and distance_m(pos, spot) <= PLACE_M]
            enter_street(t, t.name, key(t.name), spot, {n for _, n in st.numbers}, near)
            count["villages_without_street_names"] += 1
        for c in self.communes:                 # those that ``lit_update`` split pages of too
            com = c.streets
            if com is not None and com.usable and (
                    self.new_streets.get(id(c)) or any(self.members.get(id(t)) for t in c.locals)
                    or not all(b.laid_out(lst) for lst in [com.streets] + [x for _, x in com.localities if x])):
                self._street_lists(c)

    def _group(self, records: list, groups: list) -> _To:
        """A reference to one record, or to a new group (type 6) of several."""
        if len(records) == 1:
            return _To(records[0])
        g = self.book.make(GROUP, [(69, 0, len(records))], [[(87, 0, _To(r))] for r in records])
        groups.append(g)
        return _To(g)

    def _entries(self, lst: PagedList) -> list:
        """[(name, item, member)] of a list of sets."""
        out = []
        for page in lst.pages:
            for k, (f, item) in enumerate(zip(lst.members(page), page.items)):
                out.append((lst.text(page, k), item, f.value))
        return out

    def _set_at(self, ref) -> Optional[PagedList]:
        """The list of sets a name or a member leads to; None: a street or a group."""
        r, sub = self.s.hit(ref) if ref and self.s.inside(ref) else (None, None)
        return PagedList(self.s, ref) if sub is None and r is not None and r.type in (SET, INDEX) else None

    def _street_lists(self, c: _Town) -> None:
        """A commune's street list with the new names, the sets of the names that stand for
        streets of several places, the new records among the old ones, and the street sets
        of its localities."""
        b, s, new, com = self.book, self.s, self.new_streets.get(id(c), {}), c.streets
        local = [self.towns[id(loc)] for loc, _ in com.localities]
        items, records_of, sets, leads, groups = {}, {}, {}, {}, []
        for text, _, item, records in com.names:
            items[text], records_of[text] = item, records
            lst = self._set_at(item[-1].value)
            if lst is not None:                 # name -> the records of its set
                sets[text] = b.list_records(lst)
            elif s.inside(item[-1].value):
                leads[text], _ = s.hit(item[-1].value)
        for text, added in new.items():
            who = defaultdict(list)             # name of a place in the town list -> its records of the street
            for t, r in added:
                who[t.name].append(r)
            item = items.get(text)
            if item is None:
                item = items[text] = self._item(None)
                if len(who) == 1:
                    item[-1].value = self._group(next(iter(who.values())), groups)
                    continue
            lst, entries = self._set_at(item[-1].value), []
            if lst is not None:                 # the set the name has
                for name, it, member in self._entries(lst):
                    if name in who:
                        it[-1].value = self._group(com._records(it[-1].value) + who.pop(name), groups)
                    entries.append((name, it, member))
            elif text in records_of:            # it led to one street, or to a group
                was, old = item[-1].value, defaultdict(list)
                for r in records_of[text]:
                    for name in sorted({local[k].name for k in com.sets_of.get(id(r), ())} or {c.name}):
                        old[name].append(r)
                if len(old) == 1 and set(who) == set(old):
                    item[-1].value = self._group(records_of[text] + next(iter(who.values())), groups)
                    continue
                for name, records in old.items():
                    more = who.pop(name, [])
                    target = was if len(old) == 1 and not more else self._group(records + more, groups)
                    entries.append((name, [Field(60, 0, target)], self._member(name)))
            entries += [(name, [Field(60, 0, self._group(records, groups))], self._member(name))
                        for name, records in who.items()]
            sets[text] = b.relist(SET, _To(None, item), self._sorted(entries), lst)
            item[-1].value = _To(sets[text][0])
            self.count["names_of_streets_in_several_places"] += 1
        # the list, the sets of its names and the new groups, in place of the old ones
        entries = self._sorted([(text, item, None) for text, item in items.items()])
        records = b.relist(PAGE, _To(c.record), entries, com.streets)
        for text, _, _ in entries:
            records += sets.get(text, [])
        self._written(c, records, groups, entries[-1][1])
        lo, hi = self.part[id(c)]
        b.replace(b.run[lo:hi], records + groups)
        # the new street records: each in front of the record that the next name leads to
        end = hi
        while end < len(b.run) and b.run[end].type in (STREET, GROUP):
            end += 1
        anchor, ahead = None, defaultdict(list)
        for text, _, _ in reversed(entries):
            ahead[id(anchor) if anchor is not None else None] += [r for _, r in reversed(new.get(text, ()))]
            r = leads.get(text)
            if r is not None and hi <= b.at.get(id(r), -1) < end and id(r) not in s.group_members:
                anchor = r
        for r in b.run[hi:end]:
            if ahead.get(id(r)):
                b.before[id(r)] += reversed(ahead[id(r)])
        if ahead.get(None):
            b.after[id(b.run[end - 1] if end > hi else (records + groups)[-1])] += reversed(ahead[None])
        for t in c.locals:
            self._street_set(c, t, items)
        self._crossings(c, {text: records + [r for _, r in new.get(text, ())] for text, records in records_of.items()},
                        new, items, {id(item): k for k, (_, item, _) in enumerate(entries)})

    def _crossings(self, c: _Town, records_of: dict, new: dict, items: dict, order: dict) -> None:
        """The crossing streets of a commune's new records, both ways: names of its list that
        have a record near, each in the list's order (``order``)."""
        from .model_osm import normalize_name
        if not self.crosses.get(id(c)):
            return
        by_key = defaultdict(list)              # name as the roads have it -> [(name, record, position)]
        for text in items:
            for r in records_of.get(text) or [r for _, r in new.get(text, ())]:
                by_key[normalize_name(text)].append((text, r, self.book.native(r, r.get(34))))

        def put(r, item) -> None:
            have = [self.s.hit(it[0].value)[1] if len(it) == 1 and it[0].id == 86 else None for it in r.items]
            places = [order.get(id(x)) for x in have]
            if any(k is None for k in places) or order[id(item)] in places:
                return
            r.items.insert(sum(1 for k in places if k < order[id(item)]), [Field(86, 0, _To(None, item))])
            self.s.changed[id(r)] = r
            if id(r) in self.book.size:
                self.book.size[id(r)] += 3
            self.count["crossings_added"] += 1
        for r, text, spot, names in self.crosses[id(c)]:
            for name in names:
                near = min(((distance_m(pos, spot), other, x) for other, x, pos in by_key.get(name, ()) if x is not r),
                           key=lambda n: n[0], default=None)
                if near and near[0] <= CROSS_M and near[1] != text:
                    put(r, items[near[1]])
                    put(near[2], items[text])

    def _member(self, name: str) -> _To:
        """The name of a place in the town list, as the sets of the streets' names have it."""
        return _To(None, self.names[name].item)

    def _written(self, t: _Town, records: list, groups: list, last: list) -> None:
        """A place's street list is ``records``, its sets included, with ``last`` for its last
        name: fields 54.7, 43.7 and 42.7 (the last entry of the list and its sets)."""
        b = self.book
        self.tail[id(t)] = (records + groups)[-1]
        end = records[-1]
        if t.record.get(54, 7) is None:
            b.lift(t.record)
        b.put(t.record, 54, 7, _To(records[0]), TOWN_FIELDS)
        b.put(t.record, 43, 7, _To(None, last), TOWN_FIELDS)
        b.put(t.record, 42, 7, _To(end, end.items[-1]), TOWN_FIELDS)

    def _street_set(self, c: _Town, t: _Town, items: dict) -> None:
        """A locality's street set (54.7) with the streets of ``members``."""
        b, com, groups, new = self.book, c.streets, [], self.members.get(id(t), {})
        lst = next((x for loc, x in com.localities if loc is t.record), None)
        if not new and (lst is None or b.laid_out(lst)):
            return
        if lst is None and t.record.get(54, 7) is not None:
            self.count["street_sets_not_usable"] += 1
            return
        entries = self._entries(lst) if lst is not None else []
        have, sets = {e[0]: e[1] for e in entries}, {}
        for name, it, _ in entries:
            of = self._set_at(it[-1].value)
            if of is not None:
                sets[name] = b.list_records(of)
        for text, records in new.items():
            it = have.get(text)
            if it is None:
                entries.append((text, [Field(60, 0, self._group(records, groups))], _To(None, items[text])))
            else:
                old = com._records(it[-1].value)
                more = [r for r in records if not any(r is x for x in old)]
                if not more:
                    continue
                if text in sets:
                    self.count["streets_not_added_to_a_set_in_a_set"] += len(more)
                    continue
                it[-1].value = self._group(old + more, groups)
            self.count["streets_put_in_sets"] += 1
        entries = self._sorted(entries)
        records = b.relist(SET, _To(t.record), entries, lst)
        for name, _, _ in entries:
            records += sets.get(name, [])
        self._written(t, records, groups, entries[-1][1])
        self.count["largest_street_set"] = max(self.count["largest_street_set"], len(entries))
        if lst is not None:
            lo, hi = self.part[id(t)]
            b.replace(b.run[lo:hi], records + groups)
        elif t.new is not None:
            t.new = records + groups + t.new
        else:
            b.after[id(t.record)] += records + groups

    def centres(self) -> None:
        """The centres of the new places in their communes' lists (54.6)."""
        b, s = self.book, self.s
        for commune in self.communes:
            new = self.new_centres.get(id(commune))
            if not new:
                continue
            ref = commune.record.get(54, 6)
            old = PagedList(s, ref) if ref else None
            entries = [(text, item, None) for text, _, item in old.entries()] if old else []
            taken, centre_of = {e[0] for e in entries}, {id(e[1]): s.hit(e[1][-1].value)[0] for e in entries}
            fresh = set()
            for text, spot, ident, i in sorted(new, key=lambda n: (-self.atlas.settlements[n[3]].people, n[2])):
                if text in taken:               # twins of one commune: the smaller one with its neighbour's name
                    t = next(t for t in [commune] + commune.locals if t.node == i)
                    text = next(x for x in ("%s (%s)" % (text, n) for n in self._neighbours(t)) if x not in taken)
                    self.count["centres_of_twins"] += 1
                taken.add(text)
                item = self._item(None)
                centre = b.make(CENTRE, [(102, 0, _To(None, item)), (34, 0, spot), (533, 0, ident)])
                centre_of[id(item)] = centre
                item[-1].value = _To(centre)
                fresh.add(id(item))
                entries.append((text, item, None))
            entries = self._sorted(entries)
            records = b.relist(PAGE, _To(commune.record), entries, old)
            if old is not None:
                b.replace(b.list_records(old), records)
                b.set(commune.record, 54, 6, _To(records[0]))
            else:
                b.lift(commune.record)
                b.put(commune.record, 54, 6, _To(records[0]), TOWN_FIELDS)
                b.after[id(self._streets_end(commune))] += records
            at = records[-1]
            for _, item, _ in entries:
                if id(item) in fresh:
                    b.after[id(at)].append(centre_of[id(item)])
                else:
                    at = centre_of[id(item)]
            self.count["largest_list_of_centres"] = max(self.count["largest_list_of_centres"], len(entries))

    def families(self) -> None:
        """The new places among their commune's localities, in the order of the names, with
        their records after them; the boxes that hold them, and the ring of localities."""
        b, s = self.book, self.s
        for t in self.towns.values():
            if id(t) in self.own_centre:
                b.after[id(self._streets_end(t))] += self.own_centre[id(t)]
        for commune in self.communes:
            # exactly: the records go to blocks with other grids, and ``check_places`` allows
            # one step of the coarser of the two, not a leftover of ``STEP`` and a rounding
            b.widen(commune.record, [p for t in commune.locals for p in self._box(t)])
            new = [t for t in commune.locals if t.new is not None]
            if not new:
                continue
            old = [t for t in commune.locals if t.new is None]
            ring = sorted(new, key=lambda t: (s.key(t.name), t.name, t.node))
            keys, places = [s.key(t.name) for t in old], defaultdict(list)
            for t in ring:
                places[bisect.bisect_right(keys, s.key(t.name))].append(t)
            commune.locals = []
            for k in range(len(old) + 1):
                commune.locals += places[k]
                family = [r for t in places[k] for r in [t.record] + t.new]
                if k < len(old):
                    b.before[id(old[k].record)] += family
                    commune.locals.append(old[k])
                else:
                    b.follow(self._last(commune), family)
            b.widen(commune.record, [t.spot for t in new])
            self.count["most_places_in_a_commune"] = max(self.count["most_places_in_a_commune"], len(commune.locals))
            b.set(commune.record, 521, 0, _To(commune.locals[0].record))
            for t, after in zip(commune.locals, commune.locals[1:] + commune.locals[:1]):
                b.set(t.record, 520, 0, _To(after.record) if after is not t else NO_REF)
        points = [t.spot for t in self.towns.values() if t.new is not None]
        if points:
            b.widen(self.country, points)

    def _last(self, commune: _Town):
        """The last record of a commune's data as it was (field 522)."""
        k = self.book.at[id(self.beyond[id(commune)])] if self.beyond[id(commune)] is not None else len(self.book.run)
        return self.book.run[k - 1]

    def ends(self, run: list) -> None:
        """Field 522 of a commune and its localities: the last entry of the commune's data."""
        b, at = self.book, {id(r): k for k, r in enumerate(run)}
        for commune in self.communes:
            beyond = self.beyond[id(commune)]
            last = run[at[id(beyond)] - 1 if beyond is not None else -1]
            to = _To(last, last.items[-1] if last.items else None)
            for t in [commune] + commune.locals:
                b.set(t.record, 522, 0, to)

    def finish(self) -> tuple:
        """({block: bytes} that changed, ``Session.finish``'s map of the old entries)."""
        run = self.book.order()
        self.ends(run)
        self.count["blocks_used"] = self.book.pack(run)
        self.count["records"] = len(run)
        return self.s.finish()


def check_places(lit, first: int, last: int, atlas: Atlas) -> dict:
    """Read a result back: every list of the country's places, centres and streets is laid
    out by ``layout`` and in order without a name twice; a place's record names the item of
    the town list, or of the list of its name, that leads to it; a commune's localities
    are a ring in the order of their names, each inside the commune's box and with its
    centre in the commune's list, and field 522 is the last entry of their records; every
    settlement is found by its name. Raises ``LitError``; returns counts."""
    from .lit_update import choose_collation, communes
    b = Book(lit, first, last)
    s, count = b.s, Counter()
    choose_collation(s, communes(s))
    country = b.run[0]

    def need(ok: bool, what: str, r) -> None:
        if not ok:
            raise LitError("%s (entry %d:%d)" % ((what,) + b.home.get(id(r), (first, 0))))

    def read_list(ref, owner, kind: int = PAGE) -> list:
        """[(name, item)] of a list that must follow the rules."""
        lst = PagedList(s, ref)
        entries = lst.entries()
        keys = [s.key(e[0]) for e in entries]
        need(lst.kind == kind and lst.simple(), "a list of another form", lst.head)
        need(all(x < y for x, y in zip(keys, keys[1:])), "a list out of order", lst.head)
        need(b.laid_out(lst) and lst.index_matches(), "a list not laid out by the rule", lst.head)
        need(s.hit(lst.head.get(102)) == owner and lst.head.get(56) == 1, "a list with another owner", lst.head)
        count["largest_list"] = max(count["largest_list"], len(entries))
        count["lists"] += 1
        return [(text, item) for text, _, item in entries]
    # the town list: every place by its names
    names, item_of, places = defaultdict(list), {}, {}
    for text, item in read_list(country.get(54, 4), (country, None)):
        r, _ = s.hit(item[-1].value)
        page = s.hit(Ref(*b.home[id(country)]))[0]
        if r.type == TOWN:
            found = [(item, r)]
        else:
            holder = next(p for p in PagedList(s, item[-1].value).pages[:1])
            top = s.hit(holder.get(102))[0] if holder.get(56) == 0 else holder
            need(s.hit(top.get(102))[1] is item, "the list of a name does not belong to it", top)
            found = [(it, s.hit(it[-1].value)[0]) for _, it in read_list(item[-1].value, s.hit(top.get(102)))]
        for it, r in found:
            need(r.type == TOWN, "a name of the town list leads to no place", page)
            names[text].append(r)
            item_of[id(it)] = r
            places[id(r)] = text
    count["town_names"], count["places"] = len(names), len(places)
    grid = lambda r: 1 << s.blocks[s.where[id(r)]].shift

    def box(r) -> tuple:
        return b.native(r, r.get(62)) + b.native(r, r.get(61))
    starts = [k for k, r in enumerate(b.run) if r.type == TOWN] + [len(b.run)]
    for n, k in enumerate(starts[:-1]):
        r = b.run[k]
        for sub in (7, 6, 3):                   # its lists stand between it and the next place
            ref = r.get(54, sub)
            need(not ref or k < b.at[id(s.hit(ref)[0])] < starts[n + 1], "a place's list among another's records", r)
        need(item_of.get(id(s.hit(r.get(102))[1])) is r, "a place that its own name does not lead to", r)
        x0, y0, x1, y1 = box(r)
        if r.get(34) is not None:
            x, y = b.native(r, r.get(34))
            need(x0 <= x <= x1 and y0 <= y <= y1, "a place outside its box", r)
        if r.get(57) != 1:
            continue
        # the commune's localities, its centres, its last entry
        end = b.at[id(s.hit(r.get(522))[0])]
        last = b.run[end]
        need(s.hit(r.get(522)) == (last, last.items[-1] if last.items else None), "field 522 is not an entry's end", r)
        after = b.run[end + 1] if end + 1 < len(b.run) else None
        need(after is None or after.type != TOWN or after.get(57) == 1, "a commune's data go on", r)
        ring, ref = [], r.get(521)
        while ref and not any(s.hit(ref)[0] is x for x in ring[:1]):
            ring.append(s.hit(ref)[0])
            ref = ring[-1].get(520)
        need(ring == [x for x in b.run[k + 1:end + 1] if x.type == TOWN], "a commune's localities are not its ring", r)
        centres = set()
        if r.get(54, 6):
            centres = {s.hit(it[-1].value)[0].get(533) for _, it in read_list(r.get(54, 6), (r, None))}
        if r.get(54, 7) and s.hit(r.get(54, 7))[0].type in (PAGE, INDEX):
            lst = PagedList(s, r.get(54, 7))
            need(not lst.simple() or b.laid_out(lst), "a street list not laid out by the rule", r)
        for x in ring:
            need(s.hit(x.get(521))[0] is r and x.get(522) == r.get(522), "a locality of another commune", x)
            a, step = box(x), max(grid(r), grid(x))
            need(x0 - step <= a[0] and y0 - step <= a[1] and a[2] <= x1 + step and a[3] <= y1 + step,
                 "a locality outside its commune's box", x)
            if x.get(54, 6):
                own = [s.hit(it[-1].value)[0] for _, it in read_list(x.get(54, 6), (x, None))]
                need(all(c.get(533) in centres for c in own), "a centre that the commune does not list", x)
                count["localities_with_a_centre"] += 1
            if x.get(54, 7):
                read_list(x.get(54, 7), (x, None), SET)
            else:
                count["localities_without_streets"] += 1
    # the settlements, as the unit finds them
    metres = []
    for st in atlas.settlements:
        near = []
        for r in names.get(st.name, ()):
            if r.get(54, 6):
                for text, _, it in PagedList(s, r.get(54, 6)).entries():
                    if r.get(57) != 1 or text == st.name or text.startswith(st.name + " ("):
                        c = s.hit(it[-1].value)[0]
                        near.append(distance_m(b.native(c, c.get(34)), st.point))
        if not near or min(near) > SAME_M:
            raise LitError("the settlement %s at %s is not found" % (st.name, st.point))
        metres.append(min(near))
    count["settlements_found"] = len(metres)
    for limit in (100, 300, 1000):
        count["settlements_within_%d_m" % limit] = sum(1 for d in metres if d <= limit)
    count["settlements_farthest_m"] = round(max(metres, default=0))
    return dict(count)


def enter(lit, first: int, last: int, settled: tuple, incoming: dict, roads: tuple = (None, None),
          blocks: Optional[dict] = None) -> tuple:
    """The country in blocks ``first`` ... ``last`` of ``lit`` (with ``blocks`` in place of
    its own, an update's result) with the settlements ``settled`` (``read``) in it:
    ({block: bytes} of all that differs from ``lit``, (first, last), counts).
    ``incoming``: ``lit_country.incoming_index``, brought up to a new numbering in place.
    ``roads``: the built roads (``lit_update.Roads``), all for the streets and those a
    place may stand on."""
    from .lit_move import block_count, check_relocated, empty_block, relocate, trim
    from .lit_update import Patched, check_update, patch_outside
    from .lit_writer import encode_block
    atlas, homes = settled
    base = Patched(lit, dict(blocks)) if blocks else lit
    limit = max(size for _, size in base.blocks())
    sizes = [size for _, size in base.blocks()][first:last + 1]
    cap = limit - 4 * MARGIN - 1000
    need = sum(sizes) + 115 * len(atlas.settlements) + 40 * len(homes.points) // 25
    extra = max(0, -(-need // cap) + 2 - len(sizes))
    out = dict(blocks or {})
    if last == block_count(base) - 1:           # it is at the end of the file: more empty blocks follow
        tail, schema = base.decode_block(last), lit.schema()
        moved = {last + 1 + k: encode_block(schema, empty_block(tail, last + 1 + k)) for k in range(extra)}
        last += extra
    else:
        moved, (a, z), now = relocate(base, first, last, extra, incoming)
        check_relocated(base, first, last, a, moved)
        first, last = a, z
        incoming.clear()
        incoming.update(now)
    there = Patched(base, moved)
    count = Counter()
    stage = Stage(there, first, last, atlas, roads[1], count)
    stage.match()
    stage.add()
    stage.town_names()
    stage.streets(roads[0], homes)
    stage.centres()
    stage.families()
    new, remap = stage.finish()
    count.update({k: stage.s.moved[k] for k in ("blocks_relieved", "token_codes_freed")})
    for t in stage.towns.values():
        if t.node is not None:
            atlas.settlements[t.node].spot = t.spot
    del stage
    sources = set()
    for b in remap:
        sources |= set(incoming.get(b, ()))
    new.update(patch_outside(there, remap, {b for b in sources if not first <= b <= last}))
    stats = dict(count)
    stats["check"] = check_update(there, first, last, new, remap)
    last = trim(base, first, last, moved, new)      # the empty blocks at the end of the file
    there = Patched(base, moved)
    stats["places"] = check_places(Patched(there, new), first, last, atlas)
    stats["blocks"] = [first, last]
    stats["country_bytes"] = sum(size for _, size in Patched(there, new).blocks()[first:last + 1])
    stats["largest_block"] = max(len(d) for b, d in new.items())
    stats["renumbered"] = remap
    out.update(moved)
    out.update(new)
    return out, (first, last), stats
