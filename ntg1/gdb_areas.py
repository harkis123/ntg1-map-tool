"""Built-up areas on the map from OpenStreetMap land use (docs/AREAS.md).

The map's dark fill of built-up land is polygon type ``0x13`` on layers 0 and 1. The
original's fill is NAVTEQ's of 2017, so streets built since lie outside it. Here the
fill of a map tile gets what OSM's residential land use adds to it, and nothing else
changes: every original element stays as it is.

Per map tile and layer:

1. on a raster (bit rows, one Python int per row of cells), OSM's residential land use
   (ways and multipolygon relations) and the original ``0x13`` polygons of the tile are
   burnt in (even-odd, cell centres); what OSM adds is OSM minus the original, opened by
   one cell (slivers along the original's edge do not count);
2. every outer ring of the land use that adds at least ``MIN_CELLS`` of those cells is
   added with OSM's own outline, cut to the blocks of ``BLOCK`` cells where it adds and
   to the tile, in tile units, simplified by a few metres (Douglas-Peucker, points on
   the cuts kept); a tile that would not hold it simplifies it again (``coarser``,
   ``gdb_country.rebuild_tile``) before leaving any out. It overlaps the
   original fill, which is drawn in the same colour. Holes are filled, as in the
   original's coarse outlines; anything drawn on them, parks or water, is drawn after
   the fill. (Until Dec 13 the outline was traced along the raster's cells and
   simplified by a cell, which left the edges up to two cells, 30 m, off and stepped:
   v6 car test, fault 3.)
3. each ring becomes an unnamed polygon with attribute ``0x13``, counter-clockwise,
   placed right after the tile's background (``0x1f``) so that every other area paints
   over it. A point's flag is that of the edge to the next point: 2 along the tile's
   border (not outlined), as the original's are, else 0.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Optional

from .gdb import FORM_POLYGON, NO_NAME, Element

BUILT_UP = 0x13
BACKGROUND = (0x1F, 0x1D)
LAND_USE = ("residential",)
AREA_LAYERS = (0, 1)
CELL = {0: 16, 1: 32}            # raster cell in native units (about 15 m and 30 m; 60 m on layer 1
                                 # opened away the strips a new estate adds, Dec 7)
MOST_POINTS = 290               # of one outline; the largest on the disc have 291 points (V19) and 327 (V16)
MAX_CELLS = 1 << 21              # larger windows take coarser cells
MIN_CELLS = 6                    # smaller pieces are left out
TOLERANCE_NATIVE = {0: 3, 1: 16} # outline simplification, native units (about 3 and 16 m)
TOLERANCE_MIN = 0.5              # ... and at least half a tile unit
PAD = 3                          # window margin around the land use, in cells
COARSER = (8, 16, 32)            # simplified again by these (native units) before fill is left out for room
BLOCK = 32                       # a ring goes into the tile only in blocks of this many cells where it adds
BORDER_FLAG = 2


def wanted(tags: dict) -> bool:
    return tags.get("landuse") in LAND_USE


def wanted_relation(tags: dict) -> bool:
    return tags.get("type") == "multipolygon" and tags.get("landuse") in LAND_USE


def native(p) -> tuple:
    return p[0] * 72000.0, p[1] / 0.000009


def _item(lines: list) -> tuple:
    xs = [x for l in lines for x, _ in l]
    ys = [y for l in lines for _, y in l]
    return (min(xs), min(ys), max(xs), max(ys)), lines


def land_use(osm) -> list:
    """The residential land use of an extract (``OsmData`` with the ways and relations
    ``wanted`` and ``wanted_relation`` select): [(box, lines)], native coordinates; an
    item is filled even-odd over all its lines. A relation whose member ways do not close
    (a member outside the extract) is left out."""
    out = []
    for tags, members in osm.relations.values():
        if not wanted_relation(tags):
            continue
        lines, ends = [], defaultdict(int)
        for kind, ref, _ in members:
            if kind != "way" or ref not in osm.ways:
                continue
            refs = [n for n in osm.ways[ref][1] if n in osm.nodes]
            if len(refs) < 2:
                continue
            lines.append([native(osm.nodes[n]) for n in refs])
            if refs[0] != refs[-1]:
                ends[refs[0]] += 1
                ends[refs[-1]] += 1
        if lines and all(n % 2 == 0 for n in ends.values()):
            out.append(_item(lines))
    for tags, refs in osm.ways.values():
        if wanted(tags) and len(refs) >= 4 and refs[0] == refs[-1] and all(n in osm.nodes for n in refs):
            out.append(_item([[native(osm.nodes[n]) for n in refs]]))
    return out


class LandUseIndex:
    """Land-use items by grid cell of their boxes."""

    def __init__(self, items: list, cell: int = 16384):
        self.items, self.cell = items, cell
        self.grid = defaultdict(list)
        for i, ((x0, y0, x1, y1), _) in enumerate(items):
            for gx in range(int(x0 // cell), int(x1 // cell) + 1):
                for gy in range(int(y0 // cell), int(y1 // cell) + 1):
                    self.grid[(gx, gy)].append(i)

    def in_box(self, box) -> list:
        found = set()
        for gx in range(int(box[0] // self.cell), int(box[2] // self.cell) + 1):
            for gy in range(int(box[1] // self.cell), int(box[3] // self.cell) + 1):
                found.update(self.grid.get((gx, gy), ()))
        out = []
        for i in sorted(found):
            b = self.items[i][0]
            if b[2] >= box[0] and b[0] <= box[2] and b[3] >= box[1] and b[1] <= box[3]:
                out.append(self.items[i])
        return out


# -- the raster: one int per row, bit i = cell column i ----------------------------------------

def burn(items: list, x0: float, y0: float, c: float, w: int, h: int) -> list:
    """Rows of the cells whose centres lie inside the items (even-odd per item, union of items)."""
    rows = [0] * h
    for _, lines in items:
        cross = defaultdict(list)
        for line in lines:
            for (ax, ay), (bx, by) in zip(line, line[1:]):
                if ay == by:
                    continue
                lo, hi = (ay, by) if ay < by else (by, ay)
                j0 = max(0, math.ceil((lo - y0) / c - 0.5))
                j1 = min(h - 1, math.ceil((hi - y0) / c - 0.5) - 1)
                for j in range(j0, j1 + 1):
                    yc = y0 + (j + 0.5) * c
                    cross[j].append(ax + (yc - ay) * (bx - ax) / (by - ay))
        for j, xs in cross.items():
            xs.sort()
            bits = 0
            for a, b in zip(xs[0::2], xs[1::2]):
                i0 = max(0, math.ceil((a - x0) / c - 0.5))
                i1 = min(w, math.ceil((b - x0) / c - 0.5))
                if i1 > i0:
                    bits |= ((1 << i1) - 1) ^ ((1 << i0) - 1)
            rows[j] |= bits
    return rows


def erode(rows: list, w: int) -> list:
    """Cells set with their four neighbours set; outside the window counts as set."""
    full, h = (1 << w) - 1, len(rows)
    out = []
    for j, r in enumerate(rows):
        up = rows[j + 1] if j + 1 < h else full
        down = rows[j - 1] if j > 0 else full
        out.append(r & up & down & (((r << 1) & full) | 1) & ((r >> 1) | (1 << (w - 1))))
    return out


def dilate(rows: list, w: int) -> list:
    full, h = (1 << w) - 1, len(rows)
    return [r | (rows[j + 1] if j + 1 < h else 0) | (rows[j - 1] if j > 0 else 0) | ((r << 1) & full) | (r >> 1)
            for j, r in enumerate(rows)]


def _dp(pts: list, tol: float) -> list:
    """Douglas-Peucker on an open line; both ends kept."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        s, e = stack.pop()
        (ax, ay), (bx, by) = pts[s], pts[e]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        best, at = -1.0, -1
        for k in range(s + 1, e):
            px, py = pts[k]
            dist = abs(dx * (ay - py) - dy * (ax - px)) / length if length else math.hypot(px - ax, py - ay)
            if dist > best:
                best, at = dist, k
        if at >= 0 and best > tol:
            keep[at] = True
            stack += [(s, at), (at, e)]
    return [p for p, k in zip(pts, keep) if k]


def simplify(ring: list, tol: float, fixed) -> list:
    """A closed ring simplified, with the points ``fixed`` says kept."""
    n = len(ring)
    if n <= 4:
        return ring
    anchors = [k for k, p in enumerate(ring) if fixed(p)]
    if len(anchors) < 2:
        far = max(range(n), key=lambda k: (ring[k][0] - ring[0][0]) ** 2 + (ring[k][1] - ring[0][1]) ** 2)
        anchors = sorted(set(anchors) | {0, far})
    out = []
    for s, e in zip(anchors, anchors[1:] + [anchors[0] + n]):
        piece = [ring[k % n] for k in range(s, e + 1)]
        out += _dp(piece, tol)[:-1]
    return out


# -- a tile's new fill --------------------------------------------------------------------------

def tile_fill(layer: int, shift: int, bits: int, origin: tuple, bounds: tuple, elements: list,
              index: LandUseIndex, stats: Optional[dict] = None) -> list:
    """New ``0x13`` polygons (``Element``) for one map tile: what OSM's land use adds to
    the tile's own fill. ``bounds``: the tile's native box; ``elements``: its elements."""
    if layer not in CELL:
        return []
    tx0, ty0, tx1, ty1 = bounds
    items = index.in_box(bounds)
    if not items:
        return []
    c = CELL[layer]
    bx0 = max(tx0, min(b[0] for b, _ in items))
    by0 = max(ty0, min(b[1] for b, _ in items))
    bx1 = min(tx1, max(b[2] for b, _ in items))
    by1 = min(ty1, max(b[3] for b, _ in items))
    if bx0 >= bx1 or by0 >= by1:
        return []
    while True:
        x0 = max(tx0, tx0 + (int((bx0 - tx0) // c) - PAD) * c)
        y0 = max(ty0, ty0 + (int((by0 - ty0) // c) - PAD) * c)
        x1 = min(tx1, tx0 + (int((bx1 - tx0) // c) + PAD + 1) * c)
        y1 = min(ty1, ty0 + (int((by1 - ty0) // c) + PAD + 1) * c)
        w, h = math.ceil((x1 - x0) / c), math.ceil((y1 - y0) / c)
        if w * h <= MAX_CELLS:
            break
        c *= 2
    osm = burn(items, x0, y0, c, w, h)
    if not any(osm):
        return []
    own = []
    for e in elements:
        if e.form == FORM_POLYGON and e.attribute & 0xFF == BUILT_UP and len(e.points) >= 3:
            ring = [(origin[0] + (x << shift), origin[1] + (y << shift)) for x, y, _ in e.points]
            own.append((None, [ring + [ring[0]]]))
    old = burn(own, x0, y0, c, w, h)
    full = (1 << w) - 1
    add = [o & ~d & full for o, d in zip(osm, old)]
    add = dilate(erode(add, w), w)          # slivers along the original's edge do not count
    limit = (1 << bits) - 1
    if not any(add):
        return []
    tol = max(TOLERANCE_MIN, TOLERANCE_NATIVE[layer] / (1 << shift))
    ext = (min(limit, (tx1 - origin[0]) >> shift), min(limit, (ty1 - origin[1]) >> shift))
    out = []
    for _, lines in items:
        for ring in outer_rings(lines):
            # only a ring that adds to the original's fill, and then all of it (the two
            # overlap; both are drawn before every other area): its outline is OSM's, not
            # the raster's (Dec 13: the raster's outline was off by up to two cells)
            got = [g & a for g, a in zip(burn([(None, [ring + ring[:1]])], x0, y0, c, w, h), add)]
            cells = sum(bin(g).count("1") for g in got if g)
            if cells < MIN_CELLS:
                if cells and stats is not None:
                    stats["fill_specks"] = stats.get("fill_specks", 0) + 1
                continue
            # only the blocks of the ring where it adds: a town's ring that adds one
            # estate is not copied whole into the tile (the cuts are flagged like the
            # tile's border; the rest of the ring lies on the original's fill)
            for i0, j0, i1, j1 in blocks(got, w, BLOCK):
                cut = (min(ext[0], ((x0 - origin[0]) >> shift) + ((i0 * c) >> shift)),
                       min(ext[1], ((y0 - origin[1]) >> shift) + ((j0 * c) >> shift)),
                       min(ext[0], ((x0 - origin[0]) >> shift) + ((i1 * c) >> shift)),
                       min(ext[1], ((y0 - origin[1]) >> shift) + ((j1 * c) >> shift)))
                pts = _tile_ring(ring, origin, shift, cut, tol)
                if not pts:
                    continue
                out.append(Element(0, FORM_POLYGON, 0xFFFF, 0, NO_NAME, BUILT_UP, pts, 0, b"",
                                   any(f for _, _, f in pts), -1))
                if stats is not None:
                    stats["fill_polygons"] = stats.get("fill_polygons", 0) + 1
                    stats["fill_points"] = stats.get("fill_points", 0) + len(pts)
            if stats is not None:
                stats["fill_cells"] = stats.get("fill_cells", 0) + cells
    return out


def outer_rings(lines: list) -> list:
    """The closed rings of a land-use item (open member ways joined end to end), without
    those inside another ring of the item (holes; and islands in holes, rare, go too).
    Points as given, the first not repeated at the end."""
    rings, open_ = [], []
    for line in lines:
        if len(line) >= 4 and line[0] == line[-1]:
            rings.append(list(line[:-1]))
        elif len(line) >= 2:
            open_.append(list(line))
    while open_:
        cur = open_.pop()
        while cur[0] != cur[-1]:
            for k, other in enumerate(open_):
                if other[0] == cur[-1]:
                    cur += other[1:]
                elif other[-1] == cur[-1]:
                    cur += other[-2::-1]
                elif other[-1] == cur[0]:
                    cur = other + cur[1:]
                elif other[0] == cur[0]:
                    cur = other[::-1] + cur[1:]
                else:
                    continue
                del open_[k]
                break
            else:
                break
        if cur[0] == cur[-1] and len(cur) >= 4:
            rings.append(cur[:-1])
    if len(rings) < 2:
        return rings
    return [r for k, r in enumerate(rings)
            if not any(j != k and _inside(r[0], o) for j, o in enumerate(rings))]


def _inside(p, ring) -> bool:
    px, py = p
    c = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > py) != (y2 > py) and px < x1 + (py - y1) * (x2 - x1) / (y2 - y1):
            c = not c
    return c


def blocks(rows: list, w: int, size: int) -> list:
    """Boxes (column, row, column end, row end) over the ``size`` x ``size`` blocks of
    cells that hold a set cell: their bounding box when they fill at least half of it,
    else runs of blocks along each row of blocks, a run joined with the same run in the
    row of blocks below it."""
    mask = (1 << size) - 1
    n = (w + size - 1) // size
    runs = []                                  # (k0, k1, row of blocks)
    for b in range(0, (len(rows) + size - 1) // size):
        bits = 0
        for r in rows[b * size:(b + 1) * size]:
            bits |= r
        k = 0
        while bits and k < n:
            if not (bits >> (k * size)) & mask:
                k += 1
                continue
            e = k
            while e + 1 < n and (bits >> ((e + 1) * size)) & mask:
                e += 1
            runs.append((k, e + 1, b))
            k = e + 1
    if not runs:
        return []
    h = len(rows)
    box = lambda k0, k1, b0, b1: (k0 * size, b0 * size, min(w, k1 * size), min(h, b1 * size))
    k0, k1 = min(r[0] for r in runs), max(r[1] for r in runs)
    b0, b1 = min(r[2] for r in runs), max(r[2] for r in runs) + 1
    if 2 * sum(r[1] - r[0] for r in runs) >= (k1 - k0) * (b1 - b0):
        return [box(k0, k1, b0, b1)]
    out, open_ = [], {}
    for k0, k1, b in runs:
        top = open_.pop((k0, k1), None)
        if top is not None and top[1] == b:
            open_[(k0, k1)] = (top[0], b + 1)
        else:
            if top is not None:
                out.append(box(k0, k1, *top))
            open_[(k0, k1)] = (b, b + 1)
    out += [box(k0, k1, *rb) for (k0, k1), rb in open_.items()]
    return out


def _tile_ring(ring: list, origin: tuple, shift: int, box: tuple, tol: float) -> list:
    """A land-use ring as a tile's polygon: in tile units, cut to ``box`` (tile units,
    within the tile), simplified, counter-clockwise; a point's flag is that of the edge
    to the next point: BORDER_FLAG along the box's border (the tile's border or a cut,
    not outlined), else 0. [] if nothing is left."""
    from .gdb_country import _clip_polygon
    bx0, by0, bx1, by1 = box
    u = float(1 << shift)
    local = [((x - origin[0]) / u, (y - origin[1]) / u, 0) for x, y in ring]
    cut = _clip_polygon(local, box)
    if not cut:
        return []
    pts = []
    for x, y, _ in cut:
        q = (min(bx1, max(bx0, round(x))), min(by1, max(by0, round(y))))
        if not pts or pts[-1] != q:
            pts.append(q)
    while len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    on = lambda p: p[0] in (bx0, bx1) or p[1] in (by0, by1)
    pts = simplify(pts, tol, on)
    if len(pts) < 3:
        return []
    area = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1]))
    if area == 0:
        return []
    if area < 0:
        pts.reverse()
    return [(a[0], a[1], BORDER_FLAG if (a[0] == b[0] and a[0] in (bx0, bx1)) or (a[1] == b[1] and a[1] in (by0, by1))
             else 0) for a, b in zip(pts, pts[1:] + pts[:1])]


def coarser(points: list, tol: float) -> Optional[list]:
    """A fill polygon's points simplified again by ``tol`` (tile units), for a tile that
    would not hold it otherwise; the ends of flagged edges (the tile's border and cuts)
    are kept, with every kept point's flag. None if too little is left."""
    n = len(points)
    fixed = {points[i][:2] for i in range(n) if points[i][2]} | \
            {points[(i + 1) % n][:2] for i in range(n) if points[i][2]}
    flag = {p[:2]: p[2] for p in points}
    ring = simplify([p[:2] for p in points], tol, lambda p: p in fixed)
    if len(ring) < 3 or not sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1])):
        return None
    return [(x, y, flag[(x, y)]) for x, y in ring]


def at_most(points: list, shift: int, most: int = MOST_POINTS) -> list:
    """A fill polygon's points, simplified again (``coarser``) while they are more than ``most``."""
    for tol in COARSER:
        if len(points) <= most:
            break
        points = coarser(points, max(1.0, tol / (1 << shift))) or points
    return points


def insert_at(polygons: list) -> int:
    """Where new fill goes among a tile's polygons: after the leading background."""
    k = 0
    while k < len(polygons) and polygons[k].attribute & 0xFF in BACKGROUND:
        k += 1
    return k
