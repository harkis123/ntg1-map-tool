"""An OSM extract cut into the tiles' parts as a stream (docs/PERFORMANCE.md, "Less
memory and disk").

``osm_pbf.read_osm`` and ``osm_pbf.split`` hold a whole extract as Python objects, each
node a dictionary entry with a tuple of two floats: Belgium took 11.7 GB, Germany 46 GB
before half of it was read (Dec 14), more than the build computer has. ``cut`` gives
the same parts without ever holding the extract:

1. **ways** (and relations): the selected ways go to disk in the file's order, a file
   for each run of blocks; the ids of their nodes are marked in a bitmap (one bit for
   each node id of the planet, about 1.6 GB at 13 billion ids);
2. **nodes**: the marked nodes' coordinates are kept in arrays, 16 bytes a node (id,
   and longitude and latitude in the file's units of 100 nanodegrees), sorted by id as
   the file is; the selected tagged nodes (addresses) go straight to their tiles;
3. **each way to its tiles**: the boxes its nodes are in, as ``split`` finds them; a way
   in no box waits on disk;
4. **the joined ways**: a way in no box that shares a node with a way of a tile goes to
   that tile (``split(..., joined=True)``);
5. relations, and then each tile's part is put together from what was filed for it and
   written.

What a part holds differs from ``split``'s in one way (``compact``): a way that only
carries an address (``point(tags)``: a building, mostly) keeps one node, the centre of
its nodes, since that is all its readers take of it
(``osm_house_numbers._addresses``, ``model_osm._add_addresses``); its outline's nodes are
not kept. A Belgian tile's part has 3 of 4 ways and 4 of 5 nodes of that kind.

The address points of the whole extract and the ways only the map draws are written
beside the parts as they pass (``records``), so destination entry and the map do not
read the extract a second time (``osm_country._country_entry_input``).

Everything is decoded in ``workers`` forked processes where there is ``fork``, and in
this process elsewhere, with the same result. An extract whose nodes are not sorted by
id, or whose coordinates are not whole units of 100 nanodegrees, raises ``Unsupported``
(Geofabrik's and openstreetmap.fr's are both); the caller then reads it whole.
"""
from __future__ import annotations

import array
import bisect
import collections
import math
import os
import pickle
import shutil
import struct
import tempfile
import time
import zlib
from typing import Callable, Iterator, Optional

from . import osm_pbf
from .osm_pbf import OsmData, _blob_data, _blobs, _delta_zz, _fields, _packed, _zz

VERSION = 2                     # what a part holds: 2: the car ferries as well
CELL = 0.25                     # degrees, the grid the boxes are filed under (as ``osm_pbf.split``)
UNIT = 100                      # nanodegrees a stored coordinate counts
_BITS = (1, 2, 4, 8, 16, 32, 64, 128)
_PROTOCOL = pickle.HIGHEST_PROTOCOL


class Unsupported(ValueError):
    """The extract cannot be cut as a stream (module notes)."""


# what the forked processes of a phase work on (inherited, not pickled)
_JOB: dict = {}


# -- small files of pickled objects --------------------------------------------------------------

def _blob(obj) -> bytes:
    return zlib.compress(pickle.dumps(obj, protocol=_PROTOCOL), 1)


def _dump(path: str, obj) -> None:
    with open(path, "wb") as f:
        f.write(_blob(obj))


def _load(path: str):
    with open(path, "rb") as f:
        return pickle.loads(zlib.decompress(f.read()))


def _append(path: str, kind: bytes, blob: bytes) -> None:
    with open(path, "ab") as f:
        f.write(kind + struct.pack("<Q", len(blob)))
        f.write(blob)


def _spool(path: str) -> Iterator[tuple]:
    """(kind, object) of each entry appended to ``path``."""
    with open(path, "rb") as f:
        while True:
            head = f.read(9)
            if not head:
                return
            yield head[:1], pickle.loads(zlib.decompress(f.read(struct.unpack("<Q", head[1:])[0])))


def records(path: str) -> Iterator:
    """The records of a file written beside the parts (``cut``'s ``addresses_file``:
    (0 for a node or 1 for a way, id, (lon, lat), tags), nodes first, each in the
    extract's order; ``left_out_file``: (way id, tags, [(lon, lat) of its nodes]))."""
    for _, items in _spool(path):
        yield from items


# -- the parts as ``split`` gives them, for comparison ---------------------------------------------

def compact(part: OsmData, point: Optional[Callable] = None) -> OsmData:
    """A part of ``osm_pbf.split`` as ``cut`` writes it: each way of ``point`` with one
    node (id: minus the way's), the centre of its nodes; the nodes of the other ways,
    the tagged nodes and the relations' node members, by id, then the centres."""
    out = OsmData()
    used, centres = set(part.node_tags), {}
    for w, (tags, refs) in part.ways.items():
        if point is not None and point(tags):
            pts = [part.nodes[n] for n in refs if n in part.nodes]
            if pts:
                centres[-w] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
            out.ways[w] = (tags, [-w] if pts else [])
        else:
            out.ways[w] = (tags, refs)
            used.update(refs)
    for _, members in part.relations.values():
        used.update(m for t, m, _ in members if t == "node")
    out.nodes = {n: part.nodes[n] for n in sorted(used) if n in part.nodes}
    out.nodes.update(centres)
    out.node_tags = dict(part.node_tags)
    out.relations = dict(part.relations)
    return out


# -- running a phase -------------------------------------------------------------------------------

READER_BYTES = 3 << 28          # what a reader process is given (0.75 GB; about 0.5 GB measured)


def readers_now(workers: int, tasks: int, available: Optional[int] = None, reserve: Optional[int] = None) -> int:
    """How many of ``workers`` reader processes a phase starts: as many as the memory
    that is free at this moment holds beside the reserve (``memory.reserve``), one at
    least. The later phases find the node table in this process (Germany: 4.9 GB with
    the bitmap), which the count for the whole cut (``osm_country.reader_workers``, from
    the computer's memory alone) does not know: on 16 GB, thirteen readers beside it."""
    from . import memory
    if available is None:
        available = memory.available()
    if available is None:
        return max(1, min(workers, tasks))
    if reserve is None:
        reserve = memory.reserve()
    return int(max(1, min(workers, tasks, (available - reserve) // READER_BYTES)))


def _each(fn, tasks: list, workers: int) -> Iterator:
    """fn(task) of each task in order: in ``workers`` forked processes (which see
    ``_JOB`` as it is now), or here. No more than a few results wait at a time, so a
    slow reader of the results does not fill the memory with them."""
    if workers <= 1 or len(tasks) <= 1 or not osm_pbf._can_fork():
        for t in tasks:
            yield fn(t)
        return
    import gc
    import multiprocessing
    gc.collect()
    gc.freeze()                         # the workers' collector leaves this process's objects alone
    workers = readers_now(workers, len(tasks))
    try:
        with multiprocessing.get_context("fork").Pool(workers) as pool:
            waiting = collections.deque()
            for t in tasks:
                waiting.append(pool.apply_async(fn, (t,)))
                if len(waiting) >= 2 * workers + 2:
                    yield waiting.popleft().get()
            while waiting:
                yield waiting.popleft().get()
    finally:
        gc.unfreeze()


# -- phase 1: ways and relations -------------------------------------------------------------------

def _ways_chunk(task: tuple) -> tuple:
    k, spans = task
    j = _JOB
    part = OsmData()
    with open(j["path"], "rb") as f:
        for at, size in spans:
            f.seek(at)
            osm_pbf._parse_block(_blob_data(f.read(size)), None, None, j["ways"], j["relations"], part)
    ways = [(w, tags, refs) for w, (tags, refs) in part.ways.items()]
    wanted = set()
    for _, _, refs in ways:
        wanted.update(refs)
    for _, members in part.relations.values():
        wanted.update(m for t, m, _ in members if t == "node")
    if ways:
        _dump(os.path.join(j["tmp"], "w%05d" % k), ways)
    return k, len(ways), array.array("q", wanted), part.relations


# -- phase 2: nodes ----------------------------------------------------------------------------------

def _mask(lo: float, la: float) -> int:
    """The bits of the boxes a place is in (``osm_pbf.split``'s test)."""
    m = 0
    for bit, b in _JOB["grid"].get((math.floor(lo / _JOB["cell"]), math.floor(la / _JOB["cell"])), ()):
        if b[0] <= lo <= b[2] and b[1] <= la <= b[3]:
            m |= bit
    return m


def _tiles(m: int) -> list:
    """The indices of the boxes of a mask."""
    known = _JOB["tiles_of"]
    if m not in known:
        known[m] = [i for i in range(m.bit_length()) if m >> i & 1]
    return known[m]


def _nodes_chunk(task: tuple) -> tuple:
    k, spans = task
    j = _JOB
    ids, lons, lats, found = array.array("q"), array.array("i"), array.array("i"), []
    with open(j["path"], "rb") as f:
        for at, size in spans:
            f.seek(at)
            try:
                _block_nodes(_blob_data(f.read(size)), j["bitmap"], len(j["bitmap"]) << 3, j["node_tags"],
                             ids, lons, lats, found)
            except OverflowError:
                raise Unsupported("a coordinate outside the range of the node table") from None
    if any(a >= b for a, b in zip(ids, ids[1:])):
        raise Unsupported("the nodes are not sorted by id")
    tagged, addresses = {}, []
    for nid, xy, tags in found:
        for i in _tiles(_mask(*xy)):
            tagged.setdefault(i, []).append((nid, xy, tags))
        if j["address"] is not None and j["address"](tags):
            addresses.append((0, nid, xy, tags))
    return (k, ids, lons, lats, {i: _blob(v) for i, v in tagged.items()},
            _blob(addresses) if addresses else None, len(found))


def _block_nodes(data: bytes, bitmap, limit: int, tagged, ids, lons, lats, found: list) -> None:
    """The nodes of a block that are marked in ``bitmap`` or pass ``tagged``: appended to
    the arrays (coordinates in ``UNIT``s); the tagged ones also to ``found`` as (id,
    (lon, lat), tags), the floats as ``osm_pbf._parse_block`` computes them."""
    strings = table = None
    gran, lat_off, lon_off = 100, 0, 0
    groups = []
    for num, _, v in _fields(data):
        if num == 1:
            table = bytes(v)
        elif num == 2:
            groups.append(bytes(v))
        elif num == 17:
            gran = v
        elif num == 19:
            lat_off = v
        elif num == 20:
            lon_off = v
    if gran % UNIT or lat_off % UNIT or lon_off % UNIT:
        raise Unsupported("coordinates finer than %d nanodegrees" % UNIT)

    def text():
        return [bytes(s).decode("utf-8", "replace") for n2, _, s in _fields(table or b"") if n2 == 1]
    for g in groups:
        for num, _, v in _fields(g):
            if num == 2:                                            # DenseNodes
                nid_s = la_s = lo_s = kv = None
                for n2, _, v2 in _fields(bytes(v)):
                    if n2 == 1:
                        nid_s = _delta_zz(_packed(v2))
                    elif n2 == 8:
                        la_s = _delta_zz(_packed(v2))
                    elif n2 == 9:
                        lo_s = _delta_zz(_packed(v2))
                    elif n2 == 10:
                        kv = _packed(v2)
                nkv = len(kv) if kv else 0
                if nkv and tagged is not None and strings is None:
                    strings = text()
                k = 0
                for i, nid in enumerate(nid_s or ()):
                    tags = None
                    if nkv:
                        if k < nkv and kv[k]:
                            if tagged is not None:
                                tags = {}
                                while k < nkv and kv[k]:
                                    tags[strings[kv[k]]] = strings[kv[k + 1]]
                                    k += 2
                            else:
                                while k < nkv and kv[k]:
                                    k += 2
                        k += 1
                    if tags and tagged(tags):
                        found.append((nid, (1e-9 * (lon_off + gran * lo_s[i]), 1e-9 * (lat_off + gran * la_s[i])), tags))
                    elif not (nid < limit and bitmap[nid >> 3] & _BITS[nid & 7]):
                        continue
                    ids.append(nid)
                    lons.append((lon_off + gran * lo_s[i]) // UNIT)
                    lats.append((lat_off + gran * la_s[i]) // UNIT)
            elif num == 1:                                          # a plain Node
                nid = lat = lon = 0
                keys = vals = []
                for n2, _, v2 in _fields(bytes(v)):
                    if n2 == 1:
                        nid = _zz(v2)
                    elif n2 == 2:
                        keys = _packed(v2)
                    elif n2 == 3:
                        vals = _packed(v2)
                    elif n2 == 8:
                        lat = _zz(v2)
                    elif n2 == 9:
                        lon = _zz(v2)
                tags = None
                if keys and tagged is not None:
                    if strings is None:
                        strings = text()
                    tags = {strings[a]: strings[b] for a, b in zip(keys, vals)}
                if tags and tagged(tags):
                    found.append((nid, (1e-9 * (lon_off + gran * lon), 1e-9 * (lat_off + gran * lat)), tags))
                elif not (nid < limit and bitmap[nid >> 3] & _BITS[nid & 7]):
                    continue
                ids.append(nid)
                lons.append((lon_off + gran * lon) // UNIT)
                lats.append((lat_off + gran * lat) // UNIT)


# -- phases 3 and 4: each way to its tiles ---------------------------------------------------------

def _place(n: int, memo: dict):
    """(lon, lat, the bits of its boxes) of a node, 0 for one the extract does not have."""
    e = memo.get(n)
    if e is None:
        j = _JOB
        e = 0
        c = bisect.bisect_right(j["firsts"], n) - 1
        if c >= 0:
            ids = j["ids"][c]
            p = bisect.bisect_left(ids, n)
            if p < len(ids) and ids[p] == n:
                lo, la = 1e-9 * (j["lons"][c][p] * UNIT), 1e-9 * (j["lats"][c][p] * UNIT)
                e = (lo, la, _mask(lo, la))
        memo[n] = e
    return e


def _centre(pts: list) -> tuple:
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


def _file(filed: dict, m: int, seq: int, wid: int, tags: dict, refs: list, memo: dict) -> None:
    """The way into the pieces of the tiles of ``m``: {tile index: ([ways], {node: place})}."""
    point = _JOB["point"]
    if point is not None and point(tags):
        pts = [e[:2] for e in (memo[n] for n in refs) if e]
        way, nodes = (seq, wid, tags, [-wid] if pts else []), ({-wid: _centre(pts)} if pts else {})
    else:
        way, nodes = (seq, wid, tags, refs), {n: e[:2] for n, e in ((n, memo[n]) for n in refs) if e}
    for i in _tiles(m):
        ways, places = filed.setdefault(i, ([], {}))
        ways.append(way)
        places.update(nodes)


def _assign_chunk(k: int) -> tuple:
    j = _JOB
    name = os.path.join(j["tmp"], "w%05d" % k)
    ways = _load(name) if os.path.exists(name) else []
    address, candidate, members = j["address"], j["candidate"], j["member_ways"]
    memo, filed, outside, outer, of_member, addresses, left = {}, {}, [], {}, {}, [], []
    for i, (wid, tags, refs) in enumerate(ways):
        m = 0
        for n in refs:
            e = _place(n, memo)
            if e:
                m |= e[2]
        seq = k << 24 | i
        if address is not None and address(tags):
            pts = [e[:2] for e in (memo[n] for n in refs) if e]
            if pts:
                addresses.append((1, wid, _centre(pts), tags))
        if candidate is not None and candidate(tags):
            left.append((wid, tags, [e[:2] for e in (memo[n] for n in refs) if e]))
        if not m:
            outside.append((seq, wid, tags, refs))
            continue
        for n in refs:                  # its nodes in no box: what a joined way shares with it
            e = memo[n]
            if not e or not e[2]:
                outer[n] = outer.get(n, 0) | m
        if wid in members:
            of_member[wid] = m
        _file(filed, m, seq, wid, tags, refs, memo)
    if outside:
        _dump(os.path.join(j["tmp"], "o%05d" % k), outside)
    return (k, {i: _blob(v) for i, v in filed.items()}, outer, of_member,
            _blob(addresses) if addresses else None, _blob(left) if left else None, len(outside))


def _join_chunk(k: int) -> tuple:
    j = _JOB
    outer, members = j["outer"], j["member_ways"]
    memo, filed, of_member, n = {}, {}, {}, 0
    for seq, wid, tags, refs in _load(os.path.join(j["tmp"], "o%05d" % k)):
        m = 0
        for r in refs:
            m |= outer.get(r, 0)
        if not m:
            continue
        for r in refs:
            _place(r, memo)
        if wid in members:
            of_member[wid] = m
        _file(filed, m, seq, wid, tags, refs, memo)
        n += 1
    return k, {i: _blob(v) for i, v in filed.items()}, of_member, n


# -- phase 5: the parts ------------------------------------------------------------------------------

def _finish(i: int) -> tuple:
    j = _JOB
    ways, nodes, tags_of = [], {}, {}
    name = os.path.join(j["tmp"], "t%05d" % i)
    if os.path.exists(name):
        for kind, obj in _spool(name):
            if kind == b"W":
                ways.extend(obj[0])
                nodes.update(obj[1])
            else:
                for nid, xy, tags in obj:
                    tags_of[nid] = tags
                    nodes[nid] = xy
    nodes.update(j["more_nodes"].get(i, {}))
    ways.sort(key=lambda w: w[0])
    words: dict = {}

    def one(tags: dict) -> dict:        # each key and value one string for the whole part
        return {words.setdefault(a, a): words.setdefault(b, b) for a, b in tags.items()}
    part = OsmData()
    for n in sorted(n for n in nodes if n >= 0):
        part.nodes[n] = nodes[n]
    for _, wid, tags, refs in ways:
        part.ways[wid] = (one(tags), refs)
        if len(refs) == 1 and refs[0] == -wid:
            part.nodes[-wid] = nodes[-wid]
    for nid, tags in tags_of.items():
        part.node_tags[nid] = one(tags)
    part.relations = j["relations_of"].get(i, {})
    osm_pbf.save_part(j["files"][i], part)
    if os.path.exists(name):
        os.remove(name)
    return i, len(part.ways), len(part.nodes)


# -- the whole -----------------------------------------------------------------------------------

def cut(path: str, boxes: dict, files: dict, ways: Callable, relations: Optional[Callable] = None,
        node_tags: Optional[Callable] = None, point: Optional[Callable] = None,
        address: Optional[Callable] = None, candidate: Optional[Callable] = None,
        addresses_file: Optional[str] = None, left_out_file: Optional[str] = None,
        workers: int = 1, progress: Optional[Callable] = None, cell: float = CELL,
        tmp: Optional[str] = None, part_workers: Optional[int] = None) -> dict:
    """Write ``files[key]``, the part of the extract ``path`` around ``boxes[key]`` (lon
    min, lat min, lon max, lat max), for every key: ``compact(part, point)`` of the
    parts ``osm_pbf.split(read_osm(path, ways, relations, node_tags), boxes,
    joined=True)`` gives, read with ``osm_pbf.load_part`` (module notes).

    ``address(tags)``: the tagged nodes and the ways (with a node in the extract) whose
    place goes to ``addresses_file``; ``candidate(tags)``: the ways that go to
    ``left_out_file`` with their nodes' places (``records`` reads both). ``progress``:
    called with the fraction done. ``tmp``: a directory for the work files (default: one
    made beside the first part, removed at the end). ``part_workers``: the processes
    that put the parts together at the end (default ``workers``); each holds a whole
    part, about 1 GB for a dense tile, where the others hold a run of blocks. Returns
    counts and the seconds of each phase."""
    keys = list(boxes)
    grid = collections.defaultdict(list)
    for i, key in enumerate(keys):
        b = boxes[key]
        for cx in range(int(math.floor(b[0] / cell)), int(math.floor(b[2] / cell)) + 1):
            for cy in range(int(math.floor(b[1] / cell)), int(math.floor(b[3] / cell)) + 1):
                grid[(cx, cy)].append((1 << i, b))
    own = tmp is None
    if own:
        where = os.path.dirname(os.path.abspath(files[keys[0]])) if keys else None
        if where:
            os.makedirs(where, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix=".cut-", dir=where)
    stats, clock = {"version": VERSION}, time.time()

    def phase(name):
        nonlocal clock
        stats.setdefault("seconds", {})[name] = round(time.time() - clock, 1)
        clock = time.time()

    def said(first, share, done, total):
        if progress:
            progress(first + share * done / max(1, total))
    saved = dict(_JOB)
    try:
        with open(path, "rb") as f:
            spans = [(at, size) for btype, at, size in _blobs(f) if btype == "OSMData"]
        chunks = [spans[i:i + osm_pbf.READ_CHUNK] for i in range(0, len(spans), osm_pbf.READ_CHUNK)]
        tasks = list(enumerate(chunks))
        _JOB.clear()
        _JOB.update(path=path, tmp=tmp, ways=ways, relations=relations, node_tags=node_tags, point=point,
                    address=address, candidate=candidate, grid=dict(grid), cell=cell, tiles_of={},
                    files=[files[key] for key in keys])
        # 1. the ways to disk, their nodes marked
        bitmap, related, n_ways = bytearray(1 << 20), {}, 0
        for k, n, wanted, rels in _each(_ways_chunk, tasks, workers):
            n_ways += n
            related.update(rels)
            if wanted:
                top = max(wanted) >> 3
                if top >= len(bitmap):
                    bitmap.extend(bytes(top + 1 - len(bitmap) + (16 << 20)))
                for r in wanted:
                    bitmap[r >> 3] |= _BITS[r & 7]
            said(0.0, 0.35, k + 1, len(tasks))
        stats.update(ways=n_ways, relations=len(related), bitmap_bytes=len(bitmap))
        phase("ways")
        # 2. the marked nodes' places; the tagged nodes to their tiles
        _JOB.update(bitmap=bitmap)
        firsts, ids_of, lons_of, lats_of, n_nodes, n_tagged, last = [], [], [], [], 0, 0, None
        for name in (addresses_file, left_out_file):
            if name:
                with open(name + ".new", "wb"):
                    pass
        for k, ids, lons, lats, tagged, addresses, n in _each(_nodes_chunk, tasks, workers):
            if len(ids):
                if last is not None and ids[0] <= last:
                    raise Unsupported("the nodes are not sorted by id")
                last = ids[-1]
                firsts.append(ids[0])
                ids_of.append(ids)
                lons_of.append(lons)
                lats_of.append(lats)
                n_nodes += len(ids)
            n_tagged += n
            for i, blob in tagged.items():
                _append(os.path.join(tmp, "t%05d" % i), b"T", blob)
            if addresses and addresses_file:
                _append(addresses_file + ".new", b"A", addresses)
            said(0.35, 0.35, k + 1, len(tasks))
        del bitmap
        _JOB.pop("bitmap")
        stats.update(nodes=n_nodes, tagged_nodes=n_tagged, table_bytes=16 * n_nodes)
        phase("nodes")
        # 3. each way to the tiles its nodes are in
        members = {m for _, ms in related.values() for t, m, _ in ms if t == "way"}
        _JOB.update(firsts=firsts, ids=ids_of, lons=lons_of, lats=lats_of, member_ways=members)
        outer, of_member, with_outside = {}, {}, []
        for k, filed, far, mine, addresses, left, n in _each(_assign_chunk, list(range(len(tasks))), workers):
            for i, blob in filed.items():
                _append(os.path.join(tmp, "t%05d" % i), b"W", blob)
            for node, m in far.items():
                outer[node] = outer.get(node, 0) | m
            of_member.update(mine)
            if addresses and addresses_file:
                _append(addresses_file + ".new", b"A", addresses)
            if left and left_out_file:
                _append(left_out_file + ".new", b"L", left)
            if n:
                with_outside.append(k)
            name = os.path.join(tmp, "w%05d" % k)
            if os.path.exists(name):
                os.remove(name)
            said(0.7, 0.18, k + 1, len(tasks))
        phase("tiles")
        # 4. the ways in no box that share a node with a tile's way
        _JOB.update(outer=outer)
        n_joined = 0
        for k, filed, mine, n in _each(_join_chunk, with_outside, workers):
            for i, blob in filed.items():
                _append(os.path.join(tmp, "t%05d" % i), b"W", blob)
            of_member.update(mine)
            n_joined += n
            os.remove(os.path.join(tmp, "o%05d" % k))
        stats.update(joined_ways=n_joined, outer_nodes=len(outer))
        said(0.9, 0.0, 0, 1)
        phase("joined")
        # 5. relations, and the parts
        memo, relations_of, more_nodes = {}, {}, {}
        for r, (tags, ms) in related.items():
            m = 0
            for t, ref, _ in ms:
                if t == "way":
                    m |= of_member.get(ref, 0)
                elif t == "node":
                    e = _place(ref, memo)
                    if e:
                        m |= e[2]
                        for i in _tiles(e[2]):     # a node in a box is in its part
                            more_nodes.setdefault(i, {})[ref] = e[:2]
            if m:
                for i in _tiles(m):
                    relations_of.setdefault(i, {})[r] = (tags, ms)
                    for t, ref, _ in ms:
                        if t == "node" and memo[ref]:
                            more_nodes.setdefault(i, {})[ref] = memo[ref][:2]
        for name in ("firsts", "ids", "lons", "lats", "outer"):        # the node table is not needed any more
            _JOB.pop(name)
        del firsts, ids_of, lons_of, lats_of, outer, memo
        _JOB.update(relations_of=relations_of, more_nodes=more_nodes)
        done = [0]

        def put_together(*_):
            done[0] += 1
            said(0.9, 0.1, done[0], len(keys))
        finishers = workers if part_workers is None else part_workers
        if finishers > 1 and len(keys) > 1 and osm_pbf._can_fork():
            # each of these holds a whole part: only as many at once as the memory that is
            # free holds, the largest first (Poland's twelve took 10 GB together, Dec 18;
            # a pool of a fixed size does not look)
            import gc
            from .memory import run_forked
            spooled = [os.path.join(tmp, "t%05d" % i) for i in range(len(keys))]
            sizes = [os.path.getsize(name) if os.path.exists(name) else 0 for name in spooled]
            gc.collect()
            run_forked(_finish, list(range(len(keys))), finishers, done=put_together, size=sizes.__getitem__,
                       order=sorted(range(len(keys)), key=lambda i: -sizes[i]))
        else:
            for i in range(len(keys)):
                _finish(i)
                put_together()
        for name in (addresses_file, left_out_file):
            if name:
                os.replace(name + ".new", name)
        phase("parts")
        if progress:
            progress(1.0)
        return stats
    finally:
        _JOB.clear()
        _JOB.update(saved)
        if own:
            shutil.rmtree(tmp, ignore_errors=True)
