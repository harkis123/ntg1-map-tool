"""Countries from OpenStreetMap, any of the disc's (ROADMAP M6): routing, map and
destination entry of chosen countries rebuilt from OSM extracts.

    python3 -m ntg1 osm-regions ISO REGION,... OUT.iso      whole regions, all from OSM
    python3 -m ntg1 osm-countries ISO CODE,... OUT.iso
    python3 -m ntg1 osm-countries --list

A country is named by its **NAVTEQ code**, the two letters that start its tile codes:
``CZ`` Czechia, ``LU`` Luxembourg, ``AU`` Austria, ``SP`` Spain, ``DM`` Denmark … (the
destination-entry country table holds the same codes, ``subset_lit.country_blocks``).
``COUNTRIES`` gives each the Geofabrik extracts that cover it; the extracts are read from
``EXTRACT_DIR`` as Geofabrik names them (``czech-republic-latest.osm.pbf``) and are not
downloaded here.

What the step does for the countries, together (``build``):

1. each extract is cut into the parts of the tiles (``cut_extract``: roads, addresses,
   turn restrictions; as a stream, ``osm_cut``, so that a large country's extract never
   has to fit in memory), in a process of its own; a country with several extracts gets
   the parts joined;
2. the routing tiles of all the countries are built as one group
   (``osm_xac.build_group``), in ``workers`` processes, with the work of each tile kept
   in ``cache``; neighbouring countries thus get roads across their border;
3. a tile whose roads cannot fit the 34 blocks a tile may have is **split** in two
   (``tile_split.split_tiles``; new codes ``ZZ00``, ``ZZ01`` …, sorting after the
   disc's). The build stops right after reading a tile's roads when it has more links
   than any tile could hold (``MAX_LINKS``), and at the layout for one that is close
   and still does not fit; it starts again with that tile split. A half that does not
   fit either is split again, up to ``MAX_PIECES`` pieces of one tile (Dec 11);
4. the map (GDB layers 0-4) and destination entry (LIT) from the roads as built:
   ``map_and_entry``, one country after the other for the entry, all of them at once
   for the map;
5. the block numbers of the whole disc renumbered behind the tiles that grew
   (``subset.builder``).

The roads taken (``roads``): the street network, service roads other than parking
aisles and driveways, and paved tracks; shapes simplified to 3 m. With these settings
the step gives the ``luxembourg-osm`` and ``czechia-osm`` test discs. A disc has 806
spare block numbers: Czechia takes 211, Luxembourg 22, so a large country fills them;
more needs regions left out (the M6b open item).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from .core import InvalidError
from .ferries import car_ferry
from .xac_tile import MAX_TILE_BLOCKS

EXTRACT_DIR = "~/.cache/ntg1/osm"
BUILD_DIR = "~/.cache/ntg1/build"
GEOFABRIK = "https://download.geofabrik.de/"
SIMPLIFY_M = 3.0                                        # Luxembourg's LU00 needed it at 2 m
LEFT_OUT = frozenset({"service", "track", "pedestrian"})  # taken back by ``roads`` where wanted
# memory of a build: the main process and the computer's own needs, and a worker of a
# pool that does not look at the memory (the decoding of an extract's blocks, well under
# 1 GB each). The jobs that hold a tile's roads or a country's records take far more
# (up to 2.3 GB a tile, Poland; the count was once sized for them at 3.5 GB a worker,
# which gave a 16 GB computer two): how many of those run at once follows the memory as
# they run (``memory.run_forked``), so the count goes by the cores. Germany from its
# cache and Poland from nothing as a 16 GB computer with seven workers stayed within
# its memory (Dec 19), in the time the Mac Pro's 48 GB and eleven workers took.
BUILD_BASE_BYTES, WORKER_BYTES, SYSTEM_BYTES = 6 << 30, 1 << 30, 2 << 30
MAX_WORKERS = 16


def physical_memory() -> Optional[int]:
    """The computer's memory in bytes, None if unknown."""
    from .memory import total
    return total()


def default_workers(memory: Optional[int] = None, cores: Optional[int] = None, fork: Optional[bool] = None) -> int:
    """Worker processes for a build on this computer: one core left for the rest of the
    computer, and no more than its memory holds of the small ones next to the main
    process (``WORKER_BYTES``; one when it is unknown). The large jobs start by the
    memory that is free (``memory.run_forked``). Without ``fork`` (Windows,
    ``memory.can_fork``) the build runs in one process: its workers are forked."""
    from .memory import can_fork
    memory = physical_memory() if memory is None else memory
    cores = (os.cpu_count() or 1) if cores is None else cores
    fork = can_fork() if fork is None else fork
    if not fork or not memory:
        return 1
    fits = (memory - BUILD_BASE_BYTES - SYSTEM_BYTES) // WORKER_BYTES
    return int(max(1, min(cores - 1, fits, MAX_WORKERS)))


WORKERS = default_workers()
# links of a tile's road graph per block where Czech tiles grew: 1,590-1,955 (Dec 6), so
# beyond this many links no tile fits; a tile below it may still not (its layout tells)
LINKS_PER_BLOCK = 1950
MAX_LINKS = LINKS_PER_BLOCK * MAX_TILE_BLOCKS
MAX_PIECES = 8                  # pieces of one tile (splits of its halves included); more is an error
GDB_MEMBER = "ED722_15_v32a.gdb"
LIT_MEMBER = "ED722a.LIT"


@dataclass(frozen=True)
class Country:
    code: str               # NAVTEQ code, the start of the tile codes
    name: str
    iso: str                # ISO 3166-1
    extracts: tuple         # Geofabrik paths that cover the country


COUNTRIES = {c.code: c for c in (
    Country("AB", "Albania", "AL", ("europe/albania",)),
    Country("AN", "Andorra", "AD", ("europe/andorra",)),
    Country("AU", "Austria", "AT", ("europe/austria",)),
    Country("BA", "Bosnia and Herzegovina", "BA", ("europe/bosnia-herzegovina",)),
    Country("BE", "Belgium", "BE", ("europe/belgium",)),
    Country("BG", "Bulgaria", "BG", ("europe/bulgaria",)),
    Country("CH", "Switzerland", "CH", ("europe/switzerland",)),
    # NAVTEQ 2017 has Serbia, Montenegro and Kosovo as one country
    Country("CS", "Serbia and Montenegro", "RS", ("europe/serbia", "europe/montenegro", "europe/kosovo")),
    Country("CZ", "Czechia", "CZ", ("europe/czech-republic",)),
    Country("DE", "Germany", "DE", ("europe/germany",)),
    Country("DM", "Denmark", "DK", ("europe/denmark",)),
    Country("EE", "Estonia", "EE", ("europe/estonia",)),
    Country("FI", "Finland", "FI", ("europe/finland",)),
    Country("FR", "France", "FR", ("europe/france",)),
    Country("GI", "Gibraltar", "GI", ("europe/spain",)),           # no extract of its own (not checked)
    Country("GR", "Greece", "GR", ("europe/greece",)),
    Country("HR", "Croatia", "HR", ("europe/croatia",)),
    Country("HU", "Hungary", "HU", ("europe/hungary",)),
    Country("IR", "Ireland", "IE", ("europe/ireland-and-northern-ireland",)),
    Country("IT", "Italy", "IT", ("europe/italy",)),
    Country("LI", "Liechtenstein", "LI", ("europe/liechtenstein",)),
    Country("LT", "Lithuania", "LT", ("europe/lithuania",)),
    Country("LU", "Luxembourg", "LU", ("europe/luxembourg",)),
    Country("LV", "Latvia", "LV", ("europe/latvia",)),
    Country("MK", "North Macedonia", "MK", ("europe/macedonia",)),
    Country("MO", "Monaco", "MC", ("europe/monaco",)),
    Country("NL", "Netherlands", "NL", ("europe/netherlands",)),
    Country("NO", "Norway", "NO", ("europe/norway",)),
    Country("PL", "Poland", "PL", ("europe/poland",)),
    Country("PO", "Portugal", "PT", ("europe/portugal",)),
    Country("RO", "Romania", "RO", ("europe/romania",)),
    Country("SI", "Slovenia", "SI", ("europe/slovenia",)),
    Country("SK", "Slovakia", "SK", ("europe/slovakia",)),
    Country("SM", "San Marino", "SM", ("europe/italy",)),          # inside the Italy extract (not checked)
    Country("SP", "Spain", "ES", ("europe/spain",)),
    Country("SW", "Sweden", "SE", ("europe/sweden",)),
    # the UK tiles reach Northern Ireland and the Channel Islands
    Country("UK", "United Kingdom", "GB", ("europe/united-kingdom", "europe/isle-of-man", "europe/guernsey-jersey")),
    Country("VA", "Vatican City", "VA", ("europe/italy",)),        # inside the Italy extract (not checked)
)}


def roads(tags: dict) -> bool:
    """The roads a country is built with: the street network, service roads other than
    parking aisles and driveways, and paved tracks (``osm_tile.minor_roads``)."""
    if not _ROADS:                      # once: three million calls for a large tile
        from .osm_tile import VEHICLE, minor_roads
        _ROADS.append((frozenset(VEHICLE - LEFT_OUT), minor_roads))
    kinds, minor_roads = _ROADS[0]
    return tags.get("highway") in kinds or minor_roads(tags)


_ROADS: list = []


def extract_file(path: str, directory: str = EXTRACT_DIR) -> str:
    """The local file of a Geofabrik extract (``europe/czech-republic``)."""
    return os.path.join(os.path.expanduser(directory), path.rsplit("/", 1)[-1] + "-latest.osm.pbf")


def extract_url(path: str) -> str:
    return GEOFABRIK + path + "-latest.osm.pbf"


def country(code: str) -> Country:
    if code not in COUNTRIES:
        raise InvalidError("unknown country code %r; the disc's: %s" % (code, " ".join(sorted(COUNTRIES))))
    return COUNTRIES[code]


def missing_extracts(codes, directory: str = EXTRACT_DIR) -> list:
    """[(file, url)] of the extracts the countries need that are not in ``directory``."""
    out = []
    for path in dict.fromkeys(p for c in codes for p in country(c).extracts):
        f = extract_file(path, directory)
        if not os.path.exists(f):
            out.append((f, extract_url(path)))
    return out


def country_tiles(disc, code: str, table=None) -> list:
    """The country's routing tiles that have roads (names like ``ED722_CZ00``), in tile
    order. The disc's empty tiles (no block at any level) stay as they are."""
    from .subset import tile_table
    table = table or tile_table(disc)
    return ["ED722_" + c for t, c in enumerate(table.codes) if c[:2] == code and table.rows[(t, 1)][0]]


def new_codes(table, taken=()):
    """Codes for new tiles that sort after every tile of the disc: ``ZZ00``, ``ZZ01`` …"""
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    used = set(table.codes) | set(taken)
    for a in digits:
        for b in digits:
            code = "ZZ" + a + b
            if code not in used and code > max(table.codes):
                yield code


def region_codes(disc, regions, table=None) -> list:
    """The countries with roads in these regions (whole regions of the disc: what a disc
    built entirely from OSM holds; ``build_regions``)."""
    from .subset import tile_table
    table = table or tile_table(disc)
    regions = set(regions)
    return sorted({c[:2] for t, c in enumerate(table.codes) if table.region[t] in regions and table.rows[(t, 1)][0]})


# -- the extracts ------------------------------------------------------------------------------

# what a build reads of an extract: the ways with a ``highway`` tag or a house number and the
# car ferries (``ferries.lines``), the nodes with a house number, the turn restrictions
def _road_or_address(tags: dict) -> bool:
    return "highway" in tags or "addr:housenumber" in tags or "route" in tags and car_ferry(tags)


def _restriction(tags: dict) -> bool:
    return tags.get("type") == "restriction"


def _address(tags: dict) -> bool:
    return "addr:housenumber" in tags


def _address_only(tags: dict) -> bool:
    """A way taken for its house number alone (a building): its part is one point."""
    return "highway" not in tags and not ("route" in tags and car_ferry(tags))


def _map_only(tags: dict) -> bool:
    """A way the map draws and the tiles built with ``roads`` leave out."""
    from .gdb_country import map_only
    return map_only(tags, roads)


# beside an extract's parts: the address points and the map-only ways of the whole
# extract (``osm_cut.records``), and what the cut counted
ADDRESSES_FILE, LEFT_OUT_FILE, CUT_FILE = "addresses.spool", "left-out.spool", "cut.json"


def reader_workers(memory: Optional[int] = None, cores: Optional[int] = None) -> int:
    """Processes that decode an extract for ``cut_extract``: they are small (a run of
    blocks each), so more of them fit than build workers; the node table and the main
    process are left 6 GB."""
    memory = physical_memory() if memory is None else memory
    cores = (os.cpu_count() or 1) if cores is None else cores
    if not memory:
        return 1
    return int(max(1, min(cores - 1, (memory - (6 << 30)) // (3 << 28), MAX_WORKERS)))


def cut_extract(disc, tiles: list, source: str, where: str, workers: Optional[int] = None, progress=None,
                boxes: Optional[dict] = None) -> dict:
    """{tile: file}: each tile's part of the extract ``source`` (``osm_xac.tile_box``, with
    the ways joined to its ways) written into ``where``, with the extract's address
    points and map-only ways beside them (``ADDRESSES_FILE``, ``LEFT_OUT_FILE``), cut as
    a stream (``osm_cut.cut``). An extract that cannot be (``osm_cut.Unsupported``) is
    read whole as before (``road_extract``, ``osm_xac.write_box_clips``), without the two
    files. ``progress``: called with the fraction done. ``boxes``: {tile: box} where they
    are known already (then ``disc`` is not read)."""
    import json
    import shutil
    from . import osm_cut
    from .osm_xac import write_box_clips
    os.makedirs(where, exist_ok=True)
    for name in os.listdir(where):
        if name.startswith(".cut-"):                # the work files of a cut that was stopped
            shutil.rmtree(os.path.join(where, name), ignore_errors=True)
        elif name in (ADDRESSES_FILE, LEFT_OUT_FILE, CUT_FILE):
            os.remove(os.path.join(where, name))
    files = {t: os.path.join(where, "%s.osm.pkl" % t) for t in tiles}
    workers = reader_workers() if workers is None else workers
    try:
        if os.environ.get("NTG1_STREAM_CUT") == "0":        # the old way, to compare with
            raise osm_cut.Unsupported("NTG1_STREAM_CUT=0")
        if boxes is None:
            _BOX["disc"] = disc                             # each box decodes its tile: a second a tile
            try:
                boxes = dict(zip(tiles, osm_cut._each(_tile_box, tiles, workers)))
            finally:
                _BOX.clear()
        stats = osm_cut.cut(source, boxes, files, ways=_road_or_address,
                            relations=_restriction, node_tags=_address, point=_address_only, address=_address,
                            candidate=_map_only, addresses_file=os.path.join(where, ADDRESSES_FILE),
                            left_out_file=os.path.join(where, LEFT_OUT_FILE), workers=workers, progress=progress,
                            part_workers=min(workers, WORKERS))
    except osm_cut.Unsupported:
        if boxes is None:
            from .osm_xac import tile_box
            boxes = {t: tile_box(disc, t) for t in tiles}
        write_box_clips(boxes, road_extract(source), where)
        return files
    with open(os.path.join(where, CUT_FILE + ".new"), "w") as f:
        json.dump(dict(stats, source=os.path.basename(source), size=os.path.getsize(source)), f, indent=1)
    os.replace(os.path.join(where, CUT_FILE + ".new"), os.path.join(where, CUT_FILE))
    return files


_BOX: dict = {}             # the disc, for the forked ``_tile_box``


def _tile_box(tile: str) -> tuple:
    from .osm_xac import tile_box
    return tile_box(_BOX["disc"], tile)


def road_extract(path: str, workers: Optional[int] = None):
    """Roads, addresses and turn restrictions of an OSM extract, whole in memory (a
    build cuts it with ``cut_extract`` instead; this is the reference, and the way for an
    extract that cannot be cut as a stream). A large extract is read once (minutes, its
    blocks decoded in ``workers`` processes, default ``WORKERS``) and kept pickled beside
    it (half a minute to load)."""
    import pickle
    from .osm_pbf import read_osm
    path = os.path.expanduser(path)
    kept = path + ".roads.pkl"
    large = os.path.getsize(path) > 200 << 20
    if large and os.path.exists(kept) and os.path.getmtime(kept) > os.path.getmtime(path):
        with open(kept, "rb") as f:
            return pickle.load(f)
    osm = read_osm(path, ways=_road_or_address, relations=_restriction, node_tags=_address,
                   workers=WORKERS if workers is None else workers)
    if large:
        with open(kept + ".new", "wb") as f:
            pickle.dump(osm, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(kept + ".new", kept)
    return osm


def land_use_extract(path: str, workers: Optional[int] = None) -> list:
    """The residential land use of an OSM extract for the map's built-up areas
    (``gdb_areas.land_use`` items): multipolygon relations first, then their member ways
    with the tagged ways. Kept pickled beside a large extract, like ``road_extract``; a
    large extract is read in a process of its own where it can fork, so that the ways and
    their nodes (several GB for a big country) never enter the main process, which holds
    the build's roads for the map meanwhile."""
    import multiprocessing
    import pickle
    path = os.path.expanduser(path)
    kept = path + ".landuse.pkl"
    large = os.path.getsize(path) > 200 << 20
    if large and os.path.exists(kept) and os.path.getmtime(kept) > os.path.getmtime(path):
        with open(kept, "rb") as f:
            return pickle.load(f)
    if not large:
        return _land_use(path, workers)

    def work():
        with open(kept + ".new", "wb") as f:
            pickle.dump(_land_use(path, workers), f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(kept + ".new", kept)
    from .memory import can_fork
    if can_fork():
        child = multiprocessing.get_context("fork").Process(target=work)
        child.start()
        child.join()
        if child.exitcode != 0:
            raise RuntimeError("reading the land use of %s failed" % path)
    else:
        work()
    with open(kept, "rb") as f:
        return pickle.load(f)


def _land_use(path: str, workers: Optional[int] = None) -> list:
    from . import gdb_areas
    from .osm_pbf import read_osm
    workers = WORKERS if workers is None else workers
    rel = read_osm(path, relations=gdb_areas.wanted_relation, workers=workers)
    members = {m for _, ms in rel.relations.values() for t, m, _ in ms if t == "way"}
    osm = read_osm(path, ways=gdb_areas.wanted, way_ids=members, workers=workers)
    osm.relations = rel.relations
    return gdb_areas.land_use(osm)


def _old_cut(where: str) -> bool:
    """Whether the parts in ``where`` were cut before a part held what it does now
    (``osm_cut.VERSION``). Parts without a record of their cut count as they are."""
    import json
    from .osm_cut import VERSION
    try:
        with open(os.path.join(where, CUT_FILE)) as f:
            return json.load(f).get("version") != VERSION
    except (OSError, ValueError):
        return False


def _cut(source: str, boxes: dict, where: str, share=None) -> None:
    """``clips``' child where nothing is inherited (Windows): the extract ``source`` cut
    into the parts of the tiles' ``boxes`` in ``where`` (``cut_extract``, in this one
    process); ``share.value``: the fraction done."""
    cut_extract(None, list(boxes), source, where, workers=1, boxes=boxes,
                progress=(lambda f: setattr(share, "value", f)) if share is not None else None)


def _merge(parts: list):
    from .osm_pbf import OsmData
    out = OsmData()
    for p in parts:
        out.nodes.update(p.nodes)
        out.node_tags.update(p.node_tags)
        out.ways.update(p.ways)
        out.relations.update(p.relations)
    return out


def clips(disc, codes, directory: str, extracts: str = EXTRACT_DIR, progress=None, tiles: Optional[dict] = None) -> dict:
    """{tile: file} of each tile's part of its country's extracts (``cut_extract``) in
    ``directory``. Each extract is cut in a process of its own (its memory goes back):
    forked, or on Windows a fresh one that is given the tiles' boxes. Parts already cut
    from the same extract are used again. ``tiles``: {code: tile names} (default
    ``country_tiles``)."""
    from . import progress as P
    from .memory import can_fork, process_context
    from .osm_pbf import load_part, save_part
    from .osm_xac import tile_box
    tiles = tiles or {c: country_tiles(disc, c) for c in codes}
    users = {}                                      # extract -> tiles
    for c in codes:
        for path in country(c).extracts:
            users.setdefault(path, []).extend(tiles[c])
    todo = {}                                       # extract -> its tiles' part files, when to cut
    for path, ts in users.items():
        source = extract_file(path, extracts)
        where = os.path.join(directory, path.rsplit("/", 1)[-1])
        files = {t: os.path.join(where, "%s.osm.pkl" % t) for t in ts}
        if not all(os.path.exists(f) and os.path.getmtime(f) > os.path.getmtime(source) for f in files.values()) or _old_cut(where):
            todo[path] = os.path.getsize(source)
    whole, at = sum(todo.values()), 0
    P.plan(progress, "cut", whole / 1e6)
    P.start(progress, "cut", whole or None)
    cut = {}
    for path, ts in users.items():
        source = extract_file(path, extracts)
        where = os.path.join(directory, path.rsplit("/", 1)[-1])
        files = {t: os.path.join(where, "%s.osm.pkl" % t) for t in ts}
        if path in todo:
            P.advance(progress, "cut", 0, "cutting %s into %d tiles' parts" % (os.path.basename(source), len(ts)))
            if can_fork():
                ctx = process_context()
                share = ctx.Value("d", 0.0)         # the child's fraction

                def work(source=source, ts=ts, where=where, share=share):
                    cut_extract(disc, ts, source, where, progress=lambda f: setattr(share, "value", f))
                child = ctx.Process(target=work)
            else:                                   # Windows: nothing is inherited, so the boxes are given
                ctx = process_context()
                share = ctx.Value("d", 0.0)
                child = ctx.Process(target=_cut, args=(source, {t: tile_box(disc, t) for t in ts}, where, share))
            child.start()
            while True:
                child.join(5)
                if child.exitcode is not None:
                    break
                P.update(progress, "cut", at + share.value * todo[path], whole)
            if child.exitcode != 0:
                raise RuntimeError("cutting %s into the tiles' parts failed (exit %s)" % (source, child.exitcode))
            at += todo[path]
            P.update(progress, "cut", at, whole)
        cut[path] = files
    P.finish(progress, "cut")
    out = {}
    for c in codes:
        paths = country(c).extracts
        for t in tiles[c]:
            if len(paths) == 1:
                out[t] = cut[paths[0]][t]
                continue
            out[t] = os.path.join(directory, "%s.osm.pkl" % t)
            if not all(os.path.exists(out[t]) and os.path.getmtime(out[t]) > os.path.getmtime(cut[p][t]) for p in paths):
                save_part(out[t], _merge([load_part(cut[p][t]) for p in paths]))
    return out


# -- progress ------------------------------------------------------------------------------------

ROUTING_STAGES = ("roads", "split", "input", "level2", "level3", "level4", "layout")


# MB of a tile's part of the extracts (``osm_pbf.part_size``: as ``split`` gives it,
# pickled) per MB of its share of the extract file, before the parts are cut (Czechia 3.5,
# Benelux 6.3, Luxembourg 3.1; Dec 10)
PART_PER_EXTRACT = 4.0


def part_sizes(codes, tiles: dict, directory: Optional[str] = None, extracts: str = EXTRACT_DIR) -> dict:
    """{tile: MB} of the tiles' parts of the extracts (``clips``): the files in
    ``directory`` where they are cut already, else the country's extracts shared out
    evenly over its tiles (``PART_PER_EXTRACT``). For the progress estimate."""
    from .osm_pbf import part_size
    out = {}
    for c in codes:
        paths = country(c).extracts
        whole = sum(os.path.getsize(f) for f in (extract_file(p, extracts) for p in paths) if os.path.exists(f)) / 1e6
        for t in tiles[c]:
            found = [os.path.join(directory, p.rsplit("/", 1)[-1], "%s.osm.pkl" % t) for p in paths] if directory else []
            if found and all(os.path.exists(f) for f in found):
                out[t] = sum(part_size(f) for f in found) / 1e6
            else:
                out[t] = PART_PER_EXTRACT * whole / max(1, len(tiles[c]))
    return out


def _plan_routing(progress, sizes: dict, splits=(), workers: int = WORKERS) -> None:
    """The routing stages' scale (``progress.Tracker``) from the tiles' parts ``sizes``
    ({tile: MB}); each split [(parent code, new code)] adds a tile with its parent's part.
    How much of each comes from the build cache is said as each stage starts."""
    from . import progress as P
    every = dict(sizes)
    for p, n in splits:                             # a piece split again: its tile's part
        every["ED722_" + n] = every.get("ED722_" + p, 0.0)
    for key in ("roads", "input"):
        P.plan_units(progress, key, every, workers=workers)
    for key in ("level3", "level4", "layout"):
        P.plan_units(progress, key, every)
    if splits:
        P.plan_units(progress, "split", {"%s/%d" % (p, i): every.get("ED722_" + p, 0.0) for i, (p, _) in enumerate(splits)},
                     workers=workers)
        P.plan(progress, "level2", len(splits))


def extract_mb(codes, extracts: str = EXTRACT_DIR) -> float:
    """MB of the countries' extract files (each once): the scale of destination entry
    and the map, which read whole extracts."""
    paths = dict.fromkeys(extract_file(p, extracts) for c in codes for p in country(c).extracts)
    return sum(os.path.getsize(f) for f in paths if os.path.exists(f)) / 1e6


def plan(progress, disc, codes, keep_regions=None, write: bool = True, verify: bool = True,
         workers: int = WORKERS, cache: Optional[str] = None, extracts: str = EXTRACT_DIR) -> None:
    """The stages of ``build`` (and of writing and reading back the image) planned at
    their scale, so the percentage covers the whole build from the start."""
    from . import progress as P
    from .subset import tile_table
    if not isinstance(progress, P.Tracker):
        return
    table = tile_table(disc)
    tiles = {c: country_tiles(disc, c, table) for c in codes}
    if keep_regions is not None:
        P.plan(progress, "renumber", 1)
    cache = os.path.expanduser(cache or os.path.join(BUILD_DIR, "-".join(dict.fromkeys(codes))))
    _plan_routing(progress, part_sizes(codes, tiles, os.path.join(cache, "clips"), extracts), workers=workers)
    P.plan(progress, "index", 1)
    for key in ("entry", "map"):
        P.plan(progress, key, extract_mb(codes, extracts))
    size = os.path.getsize(disc.path) / 1e6 if getattr(disc, "path", None) and os.path.exists(disc.path) else 4700
    P.plan(progress, "assemble", size)
    if write:
        P.plan(progress, "write", size)
    if verify:
        P.plan(progress, "verify", size)


# -- routing -------------------------------------------------------------------------------------

def build_routing(disc, codes, report: dict, progress=None, workers: int = WORKERS, cache: Optional[str] = None,
                  extracts: str = EXTRACT_DIR, include=roads, simplify_m: Optional[float] = SIMPLIFY_M,
                  splits=()) -> tuple:
    """(replaced members, added members, extra block numbers) for ``subset.builder``: the
    routing tiles of the countries ``codes`` from OSM, built together. ``splits``:
    [(parent code, new code)] to split from the start; tiles that turn out too large are
    split as well (module notes). ``report["split_pairs"]`` gives the splits made and
    ``report["country_tiles"]`` {code: tiles, the new halves included}."""
    from . import osm_xac
    from . import progress as P
    from .subset import spare_blocks, tile_table
    from .tile_split import split_tiles
    codes = list(dict.fromkeys(codes))
    missing = missing_extracts(codes, extracts)
    if missing:
        raise InvalidError("extracts not found (download them first): " + ", ".join(u for _, u in missing))
    cache = os.path.expanduser(cache or os.path.join(BUILD_DIR, "-".join(codes)))
    os.makedirs(cache, exist_ok=True)
    table = tile_table(disc)
    tiles = {c: country_tiles(disc, c, table) for c in codes}
    files = clips(disc, codes, os.path.join(cache, "clips"), extracts, progress, tiles)
    every = [t for c in codes for t in tiles[c]]
    from .osm_pbf import part_size
    sizes = {t: part_size(files[t]) / 1e6 for t in every}              # the parts as cut
    splits, codes_left = list(splits), new_codes(table, [n for _, n in splits])
    options = dict(include=include, simplify_m=simplify_m, progress=progress, workers=workers, cache=cache,
                   clips=files, max_links=MAX_LINKS)
    while True:
        report.clear()
        _plan_routing(progress, sizes, splits, workers)
        try:
            if splits:
                parents = {"ED722_" + p for p, _ in splits}
                replaced, added, extra = split_tiles(disc, list(splits), None, with_tiles=[t for t in every if t not in parents],
                                                     report=report, **options)
            else:
                replaced, added = osm_xac.build_group(disc, every, None, spare=spare_blocks(table), report=report, **options), {}
                extra = report["extra_blocks"]
            break
        except osm_xac.TileTooLarge as e:
            root = {}
            for p, n in splits:
                root[n] = root.get(p, p)
            for t in e.tiles:                       # a piece of a split tile is split again
                whole = root.get(t[6:], t[6:])
                if 1 + sum(1 for x in root.values() if x == whole) >= MAX_PIECES:
                    raise InvalidError("%s is still too large in %d pieces: %s" % (whole, MAX_PIECES, e)) from e
                splits.append((t[6:], next(codes_left)))
            P.reset(progress, ROUTING_STAGES)
            if progress:
                progress("%s; built again with %s split" % (e, ", ".join(t[6:] for t in e.tiles)))
    report["split_pairs"] = list(splits)
    country_of = {t: c for c in codes for t in tiles[c]}
    for p, n in splits:                             # in order: a piece's piece follows it
        country_of["ED722_" + n] = country_of.get("ED722_" + p)
    report["country_tiles"] = {c: tiles[c] + ["ED722_" + n for _, n in splits if country_of["ED722_" + n] == c]
                               for c in codes}
    return replaced, added, extra


# -- map and destination entry ---------------------------------------------------------------------

def _with_references(incoming: dict, lit, changed) -> dict:
    """``incoming`` (``lit_country.incoming_index``) with the references of the blocks
    ``changed`` on ``lit`` added: a record a country's update moved to another block
    points from there now (the old sources stay; ``patch_outside`` checks each)."""
    from .lit import LitError
    from .lit_country import _all_refs
    out = dict(incoming)
    for b in changed:
        try:
            blk = lit.decode_block(b)
        except LitError:
            continue
        for r in blk.records:
            for f in _all_refs(r):
                if f.value and f.value.block != b and b not in out.get(f.value.block, ()):
                    out[f.value.block] = set(out.get(f.value.block, ())) | {b}
    return out


def _country_entry_input(code: str, new_paths, area, taken, extracts: str, cut: Optional[str] = None) -> tuple:
    """((addresses, places), left-out segments) of the country's extracts: what
    destination entry and the map take of them (``lit_update.entry_points``,
    ``gdb_country.left_out_segments`` of the extracts in ``new_paths``). ``cut``: the
    directory of the build's parts (``clips``); the address points and map-only ways
    written there with them are read where every extract of the country has them
    (``cut_extract``), and the extracts are not read again."""
    from .gdb_country import left_out_of, left_out_segments
    from .lit_update import entry_points, entry_points_of
    from .osm_cut import records
    paths = country(code).extracts
    beside = {p: _beside_parts(p, cut, extracts) for p in paths} if taken is roads else {}
    if beside and all(beside.values()):
        left = []
        for path in paths:
            if path in new_paths:
                left += left_out_of(((tags, places) for _, tags, places in records(beside[path][1])), area, taken)
        if len(paths) == 1:
            return entry_points_of((xy, tags) for _, _, xy, tags in records(beside[paths[0]][0])), left
        found = {}                                  # as ``_merge``: an object's first place, its last form
        for path in paths:
            for kind, ident, xy, tags in records(beside[path][0]):
                found[(kind, ident)] = (xy, tags)
        return entry_points_of([v for (kind, _), v in found.items() if kind == 0]
                               + [v for (kind, _), v in found.items() if kind == 1]), left
    parts, left = [], []
    for path in country(code).extracts:
        osm = road_extract(extract_file(path, extracts))
        if path in new_paths:
            left += left_out_segments(osm, area, taken)
        parts.append(osm)
    osm = parts[0] if len(parts) == 1 else _merge(parts)
    del parts
    return entry_points(osm), left


def _country_places(code: str, extracts: str, cut: Optional[str] = None, workers: int = 1) -> Optional[tuple]:
    """The country's settlements with what its addresses say of them (``lit_places.read``),
    None for a country whose settlements are not entered (``lit_places.wanted``). ``cut``:
    as for ``_country_entry_input``."""
    from . import lit_places
    from .osm_cut import records
    from .osm_house_numbers import _raw_addresses
    if not lit_places.wanted(code):
        return None
    paths = country(code).extracts
    beside = [_beside_parts(p, cut, extracts) for p in paths]
    if all(beside):
        raw = ((xy, tags) for files in beside for _, _, xy, tags in records(files[0]))
    else:
        raw = (a for p in paths for a in _raw_addresses(road_extract(extract_file(p, extracts))))
    return lit_places.read([extract_file(p, extracts) for p in paths], code, country(code).iso, raw, workers)


def _beside_parts(path: str, cut: Optional[str], extracts: str):
    """(addresses file, map-only ways file) of the extract ``path`` in the parts'
    directory ``cut``, None unless both were written by a finished cut of the extract as
    it is now."""
    if not cut:
        return None
    where, source = os.path.join(cut, path.rsplit("/", 1)[-1]), extract_file(path, extracts)
    names = [os.path.join(where, n) for n in (ADDRESSES_FILE, LEFT_OUT_FILE, CUT_FILE)]
    if all(os.path.exists(n) and os.path.getmtime(n) > os.path.getmtime(source) for n in names):
        return names[0], names[1]
    return None


# the modules whose code decides what destination entry and the map compute: a change to
# any of them makes their cached results stale (stage_key)
STAGE_MODULES = ("osm_country", "lit", "lit_update", "lit_places", "lit_move", "lit_country", "lit_writer",
                 "lit_records",
                 "lit_build", "lit_street", "gdb", "gdb_country", "gdb_areas", "gdb_places", "gdb_writer", "gdb_generate",
                 "latin", "lithuanian", "street_names", "osm_house_numbers", "model_osm", "osm_pbf", "osm_cut",
                 "osm_tile", "street_records")


def stage_key(replaced: dict, added: dict, report: dict, extracts: str, *more) -> str:
    """The key of the cached destination entry and map of a build (``map_and_entry``,
    ``cache``): the routing result (its members, the built roads of every tile), the
    countries and their extracts (size and time), the code of ``STAGE_MODULES`` and
    ``more``. Equal keys give equal results; any difference computes them again."""
    import hashlib
    import importlib
    import pickle
    h = hashlib.sha256()
    for name in sorted(replaced):
        h.update(name.encode() + b"\0")
        h.update(replaced[name])
    for name in sorted(added):
        data, joins = added[name]
        h.update(name.encode() + b"\0" + str(joins).encode() + b"\0")
        h.update(data)
    tiles = report["country_tiles"]
    h.update(repr(sorted((c, list(t)) for c, t in tiles.items())).encode())
    for t in sorted(k for k, v in report.items() if isinstance(v, dict) and "roads" in v):
        h.update(t.encode())
        roads = report[t]["roads"]
        h.update(roads.digest() if hasattr(roads, "digest") else pickle.dumps(roads, protocol=4))
        h.update(bytes(report[t].get("records") or b""))        # each road's street record, for destination entry
    for code in sorted(tiles):
        for path in country(code).extracts:
            f = extract_file(path, extracts)
            st = os.stat(f) if os.path.exists(f) else None
            h.update(repr((code, path, st and (st.st_size, int(st.st_mtime)))).encode())
    for name in STAGE_MODULES:
        h.update(_module_code(importlib.import_module("ntg1." + name)))
    h.update(repr(more).encode())
    return h.hexdigest()[:20]


def _module_code(module) -> bytes:
    """The source of ``module``; in the packaged app, where the modules are archived and
    their ``__file__`` does not exist, its compiled code (fixed for one app version)."""
    import marshal
    try:
        with open(module.__file__, "rb") as f:
            return f.read()
    except (OSError, TypeError):
        return marshal.dumps(module.__loader__.get_code(module.__name__))


def _stage_cached(cache: Optional[str], name: str, make):
    """``make()``, or what it gave last time under ``name`` in the build cache ``cache``
    (None: no cache): (value, whether it came from the cache)."""
    import pickle
    if cache is None:
        return make(), False
    path = os.path.join(cache, name + ".pkl")
    if os.path.exists(path):
        from .osm_xac import used
        used(path)
        with open(path, "rb") as f:
            return pickle.load(f), True
    value = make()
    os.makedirs(cache, exist_ok=True)
    with open(path + ".%d" % os.getpid(), "wb") as f:
        pickle.dump(value, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(path + ".%d" % os.getpid(), path)
    return value, False


# a file of the build cache that no build has read or written for this many days is removed
# after a build that did not use it either (``prune_cache``; ``NTG1_CACHE_DAYS`` overrides)
CACHE_DAYS = 2.0


def prune_cache(cache: str, started: float, days: Optional[float] = None) -> tuple:
    """Remove the results in the build cache ``cache`` that are kept under the keys of
    earlier code, options or extracts: the ``.pkl`` files there (not the tiles' parts)
    that the build begun at ``started`` (``time.time()``) neither read nor wrote and that
    nothing has used for ``days``. Benelux's cache held 32 GB of which a build used
    18.6 GB (Dec 14). Returns (files removed, their bytes). Each use of a file sets its
    time (``osm_xac.used``); call this after a build that went through."""
    import re
    import time
    if days is None:
        days = float(os.environ.get("NTG1_CACHE_DAYS", CACHE_DAYS))
    limit = min(started, time.time() - days * 86400)
    count = size = 0
    for name in os.listdir(cache):
        path = os.path.join(cache, name)
        if not re.search(r"\.pkl(\.\d+)?$", name) or not os.path.isfile(path):
            continue
        try:
            st = os.stat(path)
            if st.st_mtime < limit:
                os.remove(path)
                count, size = count + 1, size + st.st_size
        except OSError:
            pass
    return count, size


class _Aside:
    """A part of the build's report in a file while the process that holds the report
    only waits for others: ``values()`` and ``items()`` read it (for ``gdb_country``), and
    ``back()`` gives it again and removes the file. The tiles' areas (``report["sides"]``)
    are read by destination entry for its input and by the map, each in its own process;
    under them, in the main process, they were a third of what it held beside a
    country's destination entry, the build's peak (Poland 0.45 of 1.5 GB, Dec 17)."""

    def __init__(self, value, folder: Optional[str] = None):
        import pickle
        import tempfile
        if folder is not None:          # in the build's cache under one name: a build that
            self.path = os.path.join(folder, "aside.pkl")   # was stopped leaves one file at most
            f = open(self.path, "wb")
        else:
            fd, self.path = tempfile.mkstemp(prefix="ntg1-aside-", suffix=".pkl")
            f = os.fdopen(fd, "wb")
        with f:
            pickle.dump(value, f, protocol=pickle.HIGHEST_PROTOCOL)

    def back(self):
        import pickle
        with open(self.path, "rb") as f:
            value = pickle.load(f)
        return value

    def values(self):
        return self.back().values()

    def items(self):
        return self.back().items()

    def close(self) -> None:
        try:
            os.remove(self.path)
        except OSError:
            pass


def map_and_entry(disc, report: dict, progress=None, include=roads, extracts: str = EXTRACT_DIR,
                  built_up: bool = True, cache: Optional[str] = None, key: Optional[str] = None,
                  cut: Optional[str] = None, workers: int = 1) -> tuple:
    """``_map_and_entry`` with the tiles' areas (``report["sides"]``) in a file meanwhile
    (``_Aside``): they are back in the report when it returns."""
    aside = _Aside(report["sides"], cache if cache and os.path.isdir(cache) else None) \
        if isinstance(report.get("sides"), dict) else None
    if aside is not None:
        report["sides"] = aside
    try:
        return _map_and_entry(disc, report, progress, include, extracts, built_up, cache, key, cut, workers)
    finally:
        if aside is not None:
            report["sides"] = aside.back()
            aside.close()


def _map_and_entry(disc, report: dict, progress=None, include=roads, extracts: str = EXTRACT_DIR,
                   built_up: bool = True, cache: Optional[str] = None, key: Optional[str] = None,
                   cut: Optional[str] = None, workers: int = 1) -> tuple:
    """({map tile: bytes} for ``gdb_writer.build_gdb``, {LIT block: bytes}) with the roads
    of a ``build_routing`` report: the map's road layers 0-4 of all the countries' area
    (with the roads the tiles leave out and the map draws, from each extract once; with
    ``built_up``, the built-up areas OSM's residential land use adds on layers 0 and 1,
    docs/AREAS.md; with the names of the settlements entered, ``gdb_places``) and each
    country's streets, house numbers and crossings in destination entry.
    ``report["entry"]``: {code: counts}.

    ``cache``, ``key``: the build cache and ``stage_key`` of the routing result; each of
    the two stages is kept there (``entry-KEY``, ``map-KEY``), so a restart after a
    crash in the map or the assembly does not repeat destination entry (Balkans, Dec 12:
    27 min) or the map (27 min). ``cut``: the directory of the build's parts, for
    ``_country_entry_input``. ``workers``: processes for the map's tiles
    (``gdb_country.rebuild_area``)."""
    from .gdb import GdbFile
    from .gdb_country import gdb_for_tiles
    from .osm_tile import wanted
    from . import progress as P
    taken = wanted(include) if include is not None else None
    if key is None:
        cache = None
    mb = extract_mb(list(report["country_tiles"]), extracts)

    def is_cached(stage):
        return cache is not None and os.path.exists(os.path.join(cache, "%s-%s.pkl" % (stage, key)))
    for stage in ("entry", "map"):
        P.plan(progress, stage, 0.0 if is_cached(stage) else mb, mb if is_cached(stage) else 0.0)
    (blocks, entry, left, places), from_cache = _stage_cached(cache, "entry-%s" % key, lambda: _entry(
        disc, report, progress, taken, extracts, cut, workers))
    report["entry"] = entry
    if from_cache:
        for stage in ("index", "entry"):           # the index is read for destination entry only
            P.plan(progress, stage, 0.0, 1.0)
        P.start(progress, "index", None)
        P.finish(progress, "index")
        P.start(progress, "entry", 1)
        P.advance(progress, "entry", 1, "destination entry from the cache: %s" % {
            c: e.get("added") for c, e in entry.items()})
        P.finish(progress, "entry")

    def make_map():
        from .memory import apart
        P.start(progress, "map", 5)                     # the map's road layers 0-4
        told = [0.0]                                    # of the layer being built: the share done

        def step(said):
            if isinstance(said, float):                 # some more clusters of the layer
                told[0] += said
                if isinstance(progress, P.Tracker):
                    P.advance(progress, "map", said)
            elif isinstance(progress, P.Tracker):
                if said.startswith("map layer "):       # the layer's counts: it is done
                    P.advance(progress, "map", max(0.0, 1.0 - told[0]), said)
                    told[0] = 0.0
                else:                                   # a note (jobs held back for memory)
                    progress(said)
            elif progress:
                progress(said)

        def work(say):
            land = []
            if built_up:
                for path in dict.fromkeys(p for code in report["country_tiles"] for p in country(code).extracts):
                    land += land_use_extract(extract_file(path, extracts))
            tiles = gdb_for_tiles(GdbFile.from_disc(disc), report, None, say if progress else None, include,
                                  left_out=left, land_use=land if built_up else None, workers=workers,
                                  part=(lambda share: say(float(share))) if progress else None, places=places)
            return tiles, report.get("map")
        # in a process of its own: all the roads as the map's lines, layer by layer (8 GB
        # on Benelux), go back when it ends and never stay under the disc's assembly
        tiles, report["map"] = apart(work, step)
        P.finish(progress, "map")
        return tiles, report["map"]
    (tiles, stats), from_cache = _stage_cached(cache, "map-%s" % key, make_map)
    if from_cache:
        report["map"] = stats
        P.start(progress, "map", 1)
        P.advance(progress, "map", 1, "map from the cache: %d tiles" % len(tiles))
        P.finish(progress, "map")
    return tiles, blocks


def _counts_only(entry: dict) -> dict:
    """A country's destination-entry counts without the maps of moved entries."""
    return {k: _counts_only(v) if isinstance(v, dict) else v for k, v in entry.items() if k != "renumbered"}


def _entry(disc, report: dict, progress, taken, extracts: str, cut: Optional[str] = None, workers: int = 1) -> tuple:
    """Destination entry of ``map_and_entry``: (LIT blocks, {code: counts}, the road
    segments the tiles leave out and the map draws, the settlements entered as
    ``gdb_places.choose`` has them). ``workers``: processes that decode and encode a
    country's blocks (``lit_update.WORKERS``)."""
    from .lit import LitFile
    from .lit_country import default_index_cache, incoming_index
    from .lit_update import Patched, lit_for_tiles
    from .gdb_country import report_area
    from .testdiscs import _lit_from_iso
    from . import progress as P
    import functools
    lit = LitFile.from_disc(disc)
    index_file = default_index_cache(lit)
    if os.path.exists(index_file):                  # read from its cache
        P.plan(progress, "index", 0, 1)
    else:
        P.plan(progress, "index", 1, 0)
    P.start(progress, "index", None)
    incoming = incoming_index(functools.partial(_lit_from_iso, disc.path), cache=index_file,
                              progress=lambda done, total: P.update(progress, "index", done, total))
    P.finish(progress, "index")
    from .memory import apart
    left, done, blocks, entry, places = [], set(), {}, {}, []
    P.start(progress, "entry", len(report["country_tiles"]))
    countries = len(report["country_tiles"])
    for at, (code, tiles) in enumerate(report["country_tiles"].items()):
        new_paths = [p for p in country(code).extracts if p not in done]

        def one(say, code=code, tiles=tiles, new_paths=new_paths):
            from . import lit_update
            lit_update.WORKERS = workers            # in this process: the country's own
            # the tiles' area is made where it is asked (the map makes its own), and for the
            # country's input alone, so in a process that ends with it: read back from its
            # file it stayed under the country's update, the build's peak (Germany: this
            # process held 1.9 GB beside the update's 11, Dec 19)
            points, segments = apart(lambda: _country_entry_input(code, new_paths, report_area(report), taken,
                                                                  extracts, cut))
            settled = apart(lambda: _country_places(code, extracts, cut, workers))
            own = {t: v for t, v in report.items() if t in set(tiles)}
            # each country on the LIT as the ones before left it: blocks that point into two
            # countries (neighbours, shared indexes) carry both updates (Benelux: 10 or more)
            new = lit_for_tiles(Patched(lit, dict(blocks)) if blocks else lit, code, own, None, incoming, points=points,
                                tell=say, settled=settled)
            named = [(st.name, st.spot or st.point, st.rank, st.people) for st in settled[0].settlements
                     if st.rank] if settled else []          # (the original's map has no names of quarters)
            return segments, named, new, own["entry"], incoming

        def told(done, at=at):
            # the named road pieces done, of all, and the pass (0, or 1 and more for a country
            # entered again in the blocks it moved to): the count moves within the country.
            # Its lists are read before, its blocks written and checked after: a tenth, three.
            part = 0.3 * (min(done[2], 1) + done[0] / max(1, done[1]))
            P.update(progress, "entry", at + 0.1 + part, countries)
        # in a process of its own: a country's addresses and its streets as destination
        # entry works on them (GBs) go back when it ends; the index comes back as the
        # country left it (a country that moves to new blocks renumbers it)
        segments, named, new, entry[code], incoming = apart(one, told)
        left += segments
        places += named
        done.update(new_paths)
        del segments
        blocks.update(new)
        if at + 1 < countries:          # for the next country; decoding Germany's new blocks takes 17 minutes
            incoming = _with_references(incoming, Patched(lit, blocks), new)
        P.update(progress, "entry", at + 1, countries, "destination entry %s: %s"
                 % (code, _counts_only(entry[code])))
    P.finish(progress, "entry")
    return blocks, entry, left, places


def build(disc, codes, keep_regions=None, report: Optional[dict] = None, progress=None, workers: int = WORKERS,
          cache: Optional[str] = None, extracts: str = EXTRACT_DIR, splits=(), licence: bool = True):
    """A ``DiscBuilder`` with the countries ``codes`` rebuilt from OSM in all three
    databases (module notes). ``keep_regions``: a region subset (``subset.builder``)
    that holds the countries; the countries are then built on the subset's numbering
    (``subset.kept_members``), so every block number of the left-out regions is free
    for their tiles. ``splits``: as for ``build_routing``. ``report["subset"]``: the
    subset's report. ``licence``: the OSM licence notice in the disc's root
    (``odbl.notice``, ``report["licence_file"]``)."""
    import time
    from . import lit_places
    from . import progress as P
    from . import subset
    from .xac_relayout import overlay
    report = report if report is not None else {}
    started = time.time()
    settled = sorted(c for c in codes if lit_places.wanted(c))     # says now what is wrong with NTG1_PLACES
    plan(progress, disc, codes, keep_regions, workers=workers, cache=cache, extracts=extracts)
    base, view = None, disc
    if keep_regions is not None:
        table = subset.tile_table(disc)
        outside = {c for c in codes if any(table.region[t] not in set(keep_regions)
                                           for t, code in enumerate(table.codes) if code[:2] == c)}
        if outside:
            raise InvalidError("countries outside the kept regions: %s" % " ".join(sorted(outside)))
        P.plan(progress, "renumber", 1)
        P.start(progress, "renumber", None, "renumbering the kept regions")
        base = subset.kept_members(disc, keep_regions, progress=(
            lambda phase, i, n, name: P.update(progress, "renumber", i, n)) if isinstance(progress, P.Tracker) else None)
        P.finish(progress, "renumber")
        view = overlay(disc, base)
    replaced, added, extra = build_routing(view, codes, report, progress, workers, cache, extracts, splits=splits)
    if keep_regions is not None:
        # members of left-out regions keep their old numbering on the view, and the build may
        # have touched them (global POI references): they leave the disc in any case
        _, removed = subset.Subset(set(keep_regions), subset.tile_table(view)).member_plan(view)
        dropped = sorted(set(replaced) & set(removed))
        replaced = {k: v for k, v in replaced.items() if k not in set(removed)}
        report["left_out_members_touched"] = dropped
    cache = os.path.expanduser(cache or os.path.join(BUILD_DIR, "-".join(codes)))
    key = stage_key(replaced, added, report, extracts, sorted(keep_regions or ()), getattr(disc, "path", None), settled)
    report["stage_key"] = key
    tiles, blocks = map_and_entry(view, report, progress, extracts=extracts, cache=cache, key=key,
                                  cut=os.path.join(cache, "clips"), workers=workers)
    P.start(progress, "assemble", None, "assembling the disc")
    # the subset builder's phases: the routing members, the map, destination entry
    share = {"xac": (0.0, 0.5), "gdb": (0.5, 0.45), "lit": (0.95, 0.05)}

    def assembled(phase, done, total, detail=""):
        first, part = share.get(phase, (0.0, 1.0))
        P.update(progress, "assemble", first + part * (done / total if total else 0), 1.0)
    b, s = subset.builder(disc, keep_regions, replaced=replaced, extra=extra, added=added, gdb_tiles=tiles,
                          lit_blocks=blocks, base=base, workers=workers,
                          progress=assembled if isinstance(progress, P.Tracker) else None)
    P.finish(progress, "assemble")
    report["subset"] = s.report
    report["cache_pruned"] = prune_cache(cache, started)
    if progress and report["cache_pruned"][0]:
        progress("build cache: %d files of earlier keys removed, %.1f GB" % (
            report["cache_pruned"][0], report["cache_pruned"][1] / 1e9))
    if licence:
        from . import odbl
        b.add_root_file(odbl.FILE_NAME, odbl.notice(codes, extracts))
        report["licence_file"] = odbl.FILE_NAME
    return b


def build_regions(disc, regions, report: Optional[dict] = None, progress=None, **options):
    """A ``DiscBuilder`` for a disc of whole regions, every country in them rebuilt from
    OSM and every other region left out: the selection of the app's first version with
    OSM data (countries inside a region come later). ``options``: as for ``build``."""
    return build(disc, region_codes(disc, regions), set(regions), report, progress, **options)
