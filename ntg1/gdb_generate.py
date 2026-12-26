"""Generate GDB road polylines from the road model (ROADMAP M3/M5).

``regenerate_tile`` keeps a tile's areas, non-road lines (rail, ferry,
borders: categories 8 and up) and points, and replaces the road polylines
(categories 0-7) that the model covers with polylines built from the model,
clipped to the tile; roads outside the model's area stay as they are.
Encoding rules measured on the original (docs/GDB-LIT.md, "Road
polylines"):

* attribute ``0x400000 | label priority << 17 | pedestrian 0x300000 |
  tunnel 0x800 | one-way along 0x200 / against 0x400 | category``;
* category: 0 = functional class 1 … 3 = class 4, 4 = local road, 6 =
  restricted local road, 7 = pedestrian;
* label priority (bits 17-19): 0 for unnamed roads, else 1-7 by the total
  length of the named street;
* labels in natural order ("CENTRO DEL BOSCO, VIALE" -> "VIALE CENTRO DEL
  BOSCO");
* order: areas, non-road lines, roads from category 7 down to 0 (major roads
  drawn last), points; strings in order of first use.
"""
from __future__ import annotations

import re
import struct
import unicodedata
from collections import Counter, defaultdict
from typing import Optional

from .gdb import (FORM_POINT, FORM_POLYGON, FORM_POLYLINE, NO_NAME, TILE_STRING_BASE, Element, GdbError,
                  _attribute_table, parse_tile_elements, parse_tile_strings_raw)
from .gdb_writer import encode_tile
from .model import PEDESTRIAN, RoadModel, distance_m
from .latin import fold

ROAD = 0x400000
LABEL_LENGTHS = (150, 300, 600, 900, 1300, 2500)      # metres: priority 1 below 150 m … 7 above 2,500 m


def natural_name(name: str) -> str:
    """XAC/LIT inverted street names to the display form used by the GDB."""
    if ", " not in name:
        return name
    rest, kind = name.split(", ", 1)
    if kind.endswith("-"):
        return kind + rest
    if re.search(r"\b(L|D|DELL|ALL|DALL|NELL|SULL|QU|J|S)$", kind):
        return kind + "'" + rest
    return kind + " " + rest


def label_priority(total_m: float) -> int:
    return 1 + sum(total_m >= limit for limit in LABEL_LENGTHS)


def category(link) -> int:
    if link.functional_class == PEDESTRIAN or link.direction == "closed":
        return 7
    if link.functional_class <= 4:
        return link.functional_class - 1
    return 6 if link.restricted else 4


def road_attribute(link, along: bool, priority: int) -> int:
    a = ROAD | (priority << 17) | category(link)
    if category(link) == 7:
        a |= 0x300000
    if link.tunnel:
        a |= 0x800
    if link.direction in ("forward", "backward"):
        a |= 0x200 if (link.direction == "forward") == along else 0x400
    return a


def _clip(p, q, box):
    """Liang-Barsky clip of segment p-q to box; returns (p', q') or None."""
    x0, y0, x1, y1 = box
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for pv, qv in ((-dx, p[0] - x0), (dx, x1 - p[0]), (-dy, p[1] - y0), (dy, y1 - p[1])):
        if pv == 0:
            if qv < 0:
                return None
        else:
            t = qv / pv
            if pv < 0:
                t0 = max(t0, t)
            else:
                t1 = min(t1, t)
    if t0 > t1:
        return None
    return (p[0] + t0 * dx, p[1] + t0 * dy), (p[0] + t1 * dx, p[1] + t1 * dy)


def clip_polyline(points, box) -> list:
    """Pieces of a polyline inside ``box`` (inclusive), as lists of points."""
    pieces, cur = [], []
    for p, q in zip(points, points[1:]):
        c = _clip(p, q, box)
        if c is None:
            if len(cur) >= 2:
                pieces.append(cur)
            cur = []
            continue
        a, b = c
        if cur and cur[-1] == a:
            cur.append(b)
        else:
            if len(cur) >= 2:
                pieces.append(cur)
            cur = [a, b]
        if b != q:                     # left the box
            pieces.append(cur)
            cur = []
    if len(cur) >= 2:
        pieces.append(cur)
    return pieces


def street_lengths(model: RoadModel) -> dict:
    total = defaultdict(float)
    for link in model.links.values():
        if link.names:
            total[natural_name(link.names[0]).upper()] += model.length_m(link)
    return total


def road_polylines(model: RoadModel, box, origin, shift, bits, lengths: Optional[dict] = None) -> list:
    """(attribute, label or None, [(x, y, 0) tile-local]) for the model's roads inside ``box``."""
    lengths = street_lengths(model) if lengths is None else lengths
    limit = (1 << bits) - 1
    out = []
    for link in model.links.values():
        pts = [model.nodes[link.start]] + list(link.shape) + [model.nodes[link.end]]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if max(xs) < box[0] or min(xs) > box[2] or max(ys) < box[1] or min(ys) > box[3]:
            continue
        name = natural_name(link.names[0]).upper() if link.names else None
        prio = label_priority(lengths.get(name, 0)) if name else 0
        for piece in clip_polyline(pts, box):
            local = []
            for x, y in piece:
                lx = min(limit, max(0, round((x - origin[0]) / (1 << shift))))
                ly = min(limit, max(0, round((y - origin[1]) / (1 << shift))))
                if not local or local[-1][:2] != (lx, ly):
                    local.append((lx, ly, 0))
            if len(local) >= 2:
                out.append((road_attribute(link, True, prio), name, local))
    return out


def encode_label(text: str, dictionary: dict, ascii_only: bool = False) -> bytes:
    """Latin-1 label for a cluster: dictionary tokens used greedily; a letter whose byte is a
    token code is written without its accent (the disc's French labels are unaccented).
    With ``ascii_only`` every accent is dropped, as in the disc's Czech labels (``PRAZSKA``)."""
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u2013", "-").replace("\u2014", "-")
    folded = []
    for ch in text:
        try:
            if ascii_only:
                ch.encode("ascii")
            else:
                ch.encode("latin-1")
            folded.append(ch)
        except UnicodeEncodeError:
            folded.append(fold(ch))
    raw = "".join(folded).encode("latin-1")
    from .gdb import expand_tokens
    tokens = sorted(((expand_tokens(bytes((c,)), dictionary), c) for c in dictionary), key=lambda t: -len(t[0]))
    out = bytearray()
    i = 0
    while i < len(raw):
        for exp, code in tokens:
            if len(exp) > 1 and raw.startswith(exp, i):
                out.append(code)
                i += len(exp)
                break
        else:
            c = raw[i]
            if c in dictionary:                    # taken by a token: use the unaccented letter
                # NFKD does not decompose Ø or Æ. Their existing Latin
                # transliterations may span two bytes, neither a token.
                plain = unicodedata.normalize("NFKD", chr(c)).encode("ascii", "ignore")[:1]
                if not plain:
                    plain = fold(chr(c)).encode("ascii")
                    if any(b in dictionary for b in plain):
                        plain = plain.upper()   # many dictionaries reserve lower-case bytes too
                if all(b not in dictionary for b in plain):
                    out.extend(plain)
                i += 1
                continue
            out.append(c)
            i += 1
    return bytes(out)


def is_road(e: Element) -> bool:
    return e.form == FORM_POLYLINE and e.attribute & ROAD and (e.attribute & 0xFF) <= 7


class Coverage:
    """Which places the model's roads cover (grid of link segments, native units)."""

    def __init__(self, model: RoadModel, tol_m: float = 15.0):
        self.tol = tol_m
        self.cell = 64
        self.cells = defaultdict(list)
        for link in model.links.values():
            pts = [model.nodes[link.start]] + list(link.shape) + [model.nodes[link.end]]
            for a, b in zip(pts, pts[1:]):
                c = self.cell
                for cx in range(int(min(a[0], b[0]) // c) - 1, int(max(a[0], b[0]) // c) + 2):
                    for cy in range(int(min(a[1], b[1]) // c) - 1, int(max(a[1], b[1]) // c) + 2):
                        self.cells[(cx, cy)].append((a, b))

    def near(self, p) -> bool:
        for a, b in self.cells.get((int(p[0] // self.cell), int(p[1] // self.cell)), ()):
            dx, dy = b[0] - a[0], b[1] - a[1]
            ll = dx * dx + dy * dy
            t = 0 if ll == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll))
            if distance_m(p, (a[0] + t * dx, a[1] + t * dy)) <= self.tol:
                return True
        return False

    def covers(self, points) -> bool:
        """Most of a polyline (vertices and segment midpoints) lies on the model's roads."""
        samples = list(points) + [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(points, points[1:])]
        return sum(self.near(p) for p in samples) * 2 >= len(samples)


def regenerate_tile(gdb, layer: int, entry, dictionary: dict, model: RoadModel,
                    lengths: Optional[dict] = None, coverage: Optional[Coverage] = None,
                    ascii_only: bool = False) -> bytes:
    """The tile with the road polylines the model covers rebuilt from the model.

    Original road polylines that the model doesn't cover (roads outside the
    model's area, for example across a border) are kept as they are."""
    L = gdb.layer(layer)
    data = gdb.read(entry.offset, entry.size)
    elements = parse_tile_elements(data, entry.bits)
    raw = parse_tile_strings_raw(data)
    origin = gdb.tile_origin(L, entry)
    box = gdb.tile_bounds(L, entry)
    roads = road_polylines(model, box, origin, L.shift, entry.bits, lengths)

    strings: list[bytes] = []
    index: dict[bytes, int] = {}

    def ref(raw_text: Optional[bytes]) -> int:
        if raw_text is None:
            return NO_NAME
        if raw_text not in index:
            index[raw_text] = len(strings)
            strings.append(raw_text)
        return TILE_STRING_BASE + index[raw_text]

    def old_ref(e: Element) -> int:
        i = e.name_ref - TILE_STRING_BASE
        return ref(raw[i]) if 0 <= i < len(raw) else e.name_ref

    coverage = coverage or Coverage(model)
    kept_roads = [e for e in elements if is_road(e)
                  and not coverage.covers([(origin[0] + (x << L.shift), origin[1] + (y << L.shift)) for x, y, _ in e.points])]
    out: list[Element] = []
    keep = [e for e in elements if not is_road(e)]
    for e in [e for e in keep if e.form == FORM_POLYGON] + [e for e in keep if e.form == FORM_POLYLINE]:
        out.append(Element(len(out), e.form, e.klass, 0, old_ref(e), e.attribute, e.points, 0,
                           e.side_record, e.point_flags, e.stream_mode))
    merged = [(attr, ("new", name), pts, None) for attr, name, pts in roads]
    merged += [(e.attribute, ("old", None), e.points, e) for e in kept_roads]
    merged.sort(key=lambda r: -(r[0] & 0xFF))
    for attr, (kind, name), pts, e in merged:
        if kind == "old":
            out.append(Element(len(out), FORM_POLYLINE, e.klass, 0, old_ref(e), attr, pts, 0,
                               e.side_record, e.point_flags, e.stream_mode))
        else:
            r = ref(encode_label(name, dictionary, ascii_only)) if name else ref(b"")
            out.append(Element(len(out), FORM_POLYLINE, 0xFFFF, 0, r, attr, pts, 0))
    for e in [e for e in keep if e.form == FORM_POINT]:
        out.append(Element(len(out), e.form, e.klass, 0, old_ref(e), e.attribute, e.points, 0))
    counts = Counter(e.attribute for e in out if e.form != FORM_POINT)
    table = [a for a, n in counts.most_common() if n >= 2][:0xFFFF]
    return encode_tile(out, strings, table, entry.bits)


def regenerate_area(gdb, layer: int, box, model: RoadModel, ascii_only: bool = False) -> dict:
    """Replacement tiles (``build_gdb`` replace dict) for every tile of ``layer`` touching ``box``.
    ``ascii_only``: labels without accents (countries whose disc labels have none, such as
    Czechia)."""
    L = gdb.layer(layer)
    lengths = street_lengths(model)
    coverage = Coverage(model)
    out = {}
    for ci in gdb.clusters_in(L, *box):
        entries, dictionary = gdb.cluster(L, ci)
        for e in entries:
            x0, y0, x1, y1 = gdb.tile_bounds(L, e)
            if x1 < box[0] or x0 > box[2] or y1 < box[1] or y0 > box[3]:
                continue
            new = regenerate_tile(gdb, layer, e, dictionary, model, lengths, coverage, ascii_only)
            if new != gdb.read(e.offset, e.size):
                out[(layer, ci, e.key)] = new
    return out
