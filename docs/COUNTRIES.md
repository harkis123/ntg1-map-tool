# Countries from OpenStreetMap: the general step

Code: `ntg1/osm_country.py`, tests `tests/test_osm_country.py`. ROADMAP M6
and M6b. Nothing built this way has run on a head unit yet (the
`luxembourg-osm` and `czechia-osm` discs it rebuilds are waiting there).

```sh
python3 -m ntg1 build-native        # once per computer: the compiled route search (optional)
python3 -m ntg1 osm-countries --list
python3 -m ntg1 osm-regions mbndvdca-entg1v19_valid.iso 1,2,3 outputs/new.iso
python3 -m ntg1 osm-countries mbndvdca-entg1v19_valid.iso CZ outputs/new.iso
python3 -m ntg1 osm-countries mbndvdca-entg1v19_valid.iso LU outputs/new.iso --regions 1,2,3
```

Until Dec 6 each country from OSM was a test-disc function of its own
(Luxembourg's tiles, splits and extract written in code, Czechia's
likewise). The general step takes any of the disc's countries by its code
and decides the rest itself. It is what the app's OSM step will call.

## Countries and extracts

A country is named by its **NAVTEQ code**, the two letters its tile codes
start with. The disc has 38: most are what one expects, a few are not
(`AU` Austria, `SP` Spain, `PO` Portugal, `SW` Sweden, `DM` Denmark, `IR`
Ireland, `AB` Albania, `CS` Serbia and Montenegro with Kosovo, `MO`
Monaco). The destination-entry country table (block 1 of the LIT) holds the
same codes, so a country's entry blocks are found by code too
(`lit_update.country_blocks(lit, "CZ")`).

`COUNTRIES` gives each code the Geofabrik extracts that cover it (checked
against the Geofabrik index, Dec 6). They are read from `~/.cache/ntg1/osm`
under Geofabrik's file names (`czech-republic-latest.osm.pbf`); this step
does not download. A country can need several extracts: `CS` takes Serbia,
Montenegro and Kosovo; `UK` takes the United Kingdom, the Isle of Man and
Guernsey/Jersey (its tiles reach the Channel Islands). Gibraltar, San Marino
and the Vatican have no extract of their own and are taken from Spain's and
Italy's (not checked yet). Each extract is read once, cut into the parts of
its tiles in a process of its own, and a country with several extracts gets
the parts of each tile joined.

## The steps

1. The extracts are cut into tile parts (`osm_xac.write_clips`), kept in the
   build cache (`~/.cache/ntg1/build/<codes>/clips/<extract>/`).
2. The routing tiles of all the chosen countries are built as **one group**
   (`osm_xac.build_group`, six worker processes, the cache), so two
   neighbouring countries built together get roads across their border as
   two tiles of one country do. Tiles without roads on the disc (`AB0B` and
   the other 24) are left as they are.
3. **Tiles that do not fit** are split (`tile_split.split_tiles`), with new
   codes `ZZ00`, `ZZ01` … that sort after the disc's. A tile may have 34
   blocks. How many it needs is known only when it is laid out, after the
   hours of the group's searches; the number of links of its road graph,
   known minutes in, predicts it well enough to catch the clear cases. In
   Czechia's 66 tiles a tile that grew took 1,590 to 1,955 links per block,
   so a tile with more than 34 × 1,950 = 66,300 links cannot fit: the build
   stops there (`osm_xac.TileTooLarge`) and starts again with that tile
   split. A tile under that line that still does not fit stops the build at
   its layout, and is split the same way. A half that does not fit either
   is split again (Dec 11, [TILES.md](TILES.md) "More pieces"), up to
   eight pieces of one tile.
4. The map's road layers 0–4 (GDB) over the area of all the countries,
   with the roads the tiles leave out and the map draws taken from each
   extract once; destination entry (LIT) country by country, each from its
   own tiles' roads and its own extracts' addresses
   (`gdb_country.gdb_for_tiles`, `lit_update.lit_for_tiles`).
5. Block numbers renumbered behind the tiles that grew (`subset.builder`).

The roads taken are the street network, service roads other than parking
aisles and driveways, and paved tracks (`osm_country.roads`), with shapes
simplified to 3 m: the settings of the `luxembourg-osm` and `czechia-osm`
discs, which the test-disc kinds now build through this step.

**Whole regions** (`osm-regions`, `build_regions`): the first version
with OSM data offers the regions of the original disc, every country in
them from OSM, the rest left out (decided Dec 6). It is the step above
with the countries of the regions (`region_codes`) and those regions kept.
Monaco and Andorra come with France, Liechtenstein with Switzerland, San
Marino and the Vatican with Italy, Gibraltar with Spain.

## Regions and OSM countries in one build

Block numbers are one u16 range for the whole disc with 806 spare, and the
extra blocks of a grown tile take temporary numbers from them until the
renumbering. Czechia alone took 211. A larger country, or several, needs
the numbers that left-out regions free.

With `--regions` (`build(..., keep_regions=…)`) the kept regions are
renumbered first, as the subset numbers them (`subset.kept_members`): a
working view in which every kept tile already has its final place and
every number the left-out regions used is free. The countries are built
on that view, and the subset builder then renumbers again from it
(`subset.builder(..., base=…)`). Renumbering twice is safe: slots the first
pass emptied stay empty. The cuts and the countries' new data go in
together:

- **map**: a map tile the subset blanks (only left-out ground under it)
  stays blank, even if the countries' roads touched it; all other new map
  tiles go in (`subset_gdb.cut(..., tiles=…)`);
- **destination entry**: the countries' new blocks first, then the
  left-out countries are cut from the country lists of the result
  (`subset_lit.cut_countries` on the patched file).

A country must lie in the kept regions.

**Crossings towards left-out regions** (Dec 6). The first renumbering used
to empty the border slots towards left-out tiles, as a subset does. The
build then took those crossings for old road ends without a partner and
dropped them, at every level. Levels 3 and 4 are the best routes between
crossings, so Luxembourg alone (region 3) came out with no level-3 or
level-4 network at all, and so would any disc of whole regions: the long
roads to the outside are what those levels are made of. On the working
view such a slot now names `subset.OUTSIDE` (0xFFFE, never a placeholder
number) with its node offset kept; the build keeps the crossing as a
border node at the levels it has and chooses levels 3 and 4 as on the full
disc, and the final renumbering empties the slot, as on a subset of the
original data. A road at such a crossing ends there; nothing is beyond it
on the disc.

## Ferries (Dec 22)

OSM's ferries (`route=ferry`) are no roads, and the step has no roads from
them. A tile on the coast lost every line that leaves it over the sea, while
the tiles on the other side, built or not, kept their half: Lithuania's
`LT0J` has 618 km of ferries on the disc, and without them the unit finds no
way from Klaipeda to Karlshamn or Kiel but over Latvia's ferries (level 4:
1,040 and 956 km instead of 418 and 794).

`ntg1/ferries.py` keeps such a line from the disc, for every country:

- **Which.** From each old border node that a ferry leaves by, along the old
  links to its harbour. The line stays if OSM has a car ferry between the
  same two harbours; the one abroad is found by following the line through
  the tiles behind the border node (Klaipeda's three end at Karlshamn, Kiel
  and Sassnitz). A harbour may have moved by 10 km, or by 0.3 of the way on a
  strait. An extract can hold only the near part of a line (Estonia's of
  Tallinn – Mariehamn): it counts if its loose end lies on the straight way.
  Klaipeda – Sassnitz, Tallinn – Rostock and Paldiski – Hanko are left out so.
  A line that only passes a tile stays.
- **Its harbour.** The line ends at the first node of the road network on the
  way from where OSM's ferry lands, over the harbour's own roads (Klaipeda's
  terminal has moved 3 km since). The roads up to there rise to the class of
  the ferry (`group_classes`), as on the disc.
- **How.** Each old link is a way of its own (`OLD_FERRY`) with the old
  attributes: the Ferry flag (pair word 1, bit 10), its class, its name in
  the road-number list. The rest is as for a road: cut and paired at a split
  line, levels 2–4 (one link with the flag, never one with a road), the map
  (`0x2000`, with the name).
- **The extract's parts** hold the car ferries for this (`osm_cut.VERSION` 2;
  older parts are cut again).

A ferry between two roads of the same country is still no road of the build,
unless whoever prepares the extract makes it one. Such a line is left out
here, so that it is not there twice.

`LT0J` alone, built with and without (Dec 22): 24 links more, 408 km; 22
links at the terminal (0.8 km) in class 0 instead of 2, 4 and 6; the other
68,626 links are the same. Klaipeda – Karlshamn is 412 km (disc: 422),
– Malmö 556 (566), – Kiel 788 (798).

## Results (Dec 6)

- **Luxembourg through the general step** with the splits of the
  `luxembourg-osm` images (`--splits LU00:ZZ00,LU02:ZZ01`): the image is
  `test-luxembourg-osm-v5.iso` byte for byte (SHA-256 `40eb8f0d…2145e`),
  built with six workers, the cache and the clips where v5 used one
  process and none.
- **Luxembourg with the splits the step finds itself**: `LU00` has 94,135
  links, more than any tile holds, and is split as soon as its roads are
  read; `LU02` (57,756 links) is laid out in 33 blocks and needs no split.
  The note of Dec 3 that it needs 36 dates from before the class and edge
  rules. One new tile (`ZZ00`) instead of two, 18 extra blocks, 110 new
  border pairs. Read back in full: 649,218 border slots of 1,231 changed
  tiles, every level of the four tiles expands, all 36,347 house-number
  rows and 3,911 POIs on a link, no error. The `luxembourg-osm` test disc
  keeps v5's two splits, so that it stays the disc being tested.
- **Czechia**: the 66 tiles' parts of the extract, cut by the new step,
  are the ones image v5 was built from byte for byte, and the build is
  called as before (no Czech tile passes the early limit; `CZ0A` has
  61,165 links). Not built again end to end (3 h).
- **Region 3 alone, all from OSM** (`osm-regions … 3`, the form of the
  first disc with OSM data; `outputs/test-region3-osm.iso`, 1,124,214,784
  bytes, SHA-256 `5f962672…7487a`): Luxembourg from OSM and nothing else,
  `LU00` split. Read back in full: 2,078 border slots of the four tiles,
  levels 2–4 of every tile expand (as many paths as on the full disc:
  `LU00` 1,164, 746 and 705), house numbers and POIs all on links, no
  error. Built before the crossings towards left-out regions were kept,
  the same disc had no path at levels 3 and 4.
- **Benelux with Luxembourg from OSM** (`--regions 1,2,3`, image
  `outputs/test-benelux-lu-osm-v2.iso`, 1,260,867,584 bytes, SHA-256
  `7c54b349…1ca82ca4`): Belgium and the Netherlands as on the original,
  Luxembourg from OSM with `LU00` split, everything else left out. 88
  tiles and 2,253 blocks on the disc; all 77,366 border slots of the kept
  tiles name a node at their place, levels 2–4 of the Luxembourg tiles
  have as many paths as on the full disc, house numbers and POIs all on
  links, no error. The first image (`test-benelux-lu-osm.iso`, SHA-256
  `f05b48df…6df60b`) was built before the crossings towards left-out
  regions were kept: its Luxembourg tiles lost part of their
  long-distance levels. Destination
  entry lists Belgium, Luxembourg and the Netherlands; 59 blocks differ
  from the original (the two country-list blocks, Luxembourg's 24 and the
  33 that point into them). Two faults found on the way and fixed: a new
  tile took a left-out tile as its pattern (`tile_add.empty_model` now
  reads the tile's own header), and the neighbour table of a split read
  the border slots of left-out neighbours, which the working view leaves
  in the old numbering. The build also touches left-out members through
  global POI references; those changes are dropped, as the members are.
- **Regions 1–3 all from OSM** (`osm-regions … 1,2,3`: Belgium, the
  Netherlands and Luxembourg; Geofabrik extracts of Dec 6, Belgium 701 MB,
  Netherlands 1.42 GB): **stopped by hand on Dec 7** in the layout (the
  computer was needed), so there is no image. As far as it got: 87 tiles,
  25 of them over the early limit of 66,300 links (`NL0X` 92,625, `NL0V`
  91,097, `LU00` 94,133, `BE06` 75,205 …), each split once into a new tile
  `ZZ00`–`ZZ0O`; no half needed a second split, and levels 2–4 over all
  112 tiles were done. Many tiles had no level-4 links over the group
  (`LU01`, `NL00`, `NL01`, `NL08`, `NL09` …; built alone, region 3 gives
  `LU01` 1,487, here 0). **A fault, fixed Dec 7:** the disc chooses levels
  3 and 4 per region (`L3 GRUPPEN` in `ED722.xah`,
  [XAC-ROUTING.md](XAC-ROUTING.md)), and the build searched all its tiles
  as one group, so the crossings between Belgium, the Netherlands and
  Luxembourg were inner nodes and the tiles near them lost their through
  routes. On the original these tiles have level-4 paths (`NL01` 414,
  `NL08` 682, `NL00` 207, `LU01` 72); others have none there either
  (`NL0V`, `NL14`, `BE0J`; `NL18` has only level 2). `osm_xac.build_group`
  now searches levels 3 and 4 over each region apart (a split half with its
  parent's region); a build of one region is unchanged, cache key
  included. Built again on the Mac Pro: "Results (Dec 8–10)".

## Results (Dec 8–10)

Built on the Mac Pro ([PERFORMANCE.md](PERFORMANCE.md)) from a clone of
master; images copied to `outputs/` (Dec 11).

- **Regions 1–3 all from OSM** (`osm-regions … 1,2,3`, image
  `test-benelux-osm.iso`, 1.29 GB, SHA-256 `8b823800…0012e5e2`, master
  `269d855`, so with the car-test fixes of Dec 7): Belgium, the
  Netherlands and Luxembourg from OSM, nothing else of Europe. 87 tiles,
  36 of them split once (the 25 found when the roads were read and 11 more
  found by the size check before the layout: `BE00`, `BE02`, `BE04`,
  `BE05`, `BE09`, `BE0A`, `BE0B`, `BE0I`, `BE0N`, `BE0Y`, `NL09`), 123
  tiles laid out; no half needed a second split. Destination entry: 19,890
  new streets in Belgium and 1,901 in Luxembourg (the Netherlands' count
  was not noted).
  Read back: all 9 manifest MD5s over 326 members, no dead border slot
  (0 of 92,705). `ZZ0N`, a half with no level-4 unit, has the tile-table
  rows and containers of its parent `NL14` (which has no level 4 on the
  original either); its levels 2 and 3 expand (681 and 91 links), its 347
  border slots are live.
  The build stopped about eight times on the way, each on a fault no
  smaller build had shown; each was fixed on master and the build resumed
  from its cache:
  - an oversized tile stopped the serial layout, one at a time (three
    rounds of about 2 h): every tile's size is now estimated before the
    layout and all are split together (`699b51a`);
  - a split half with no level-4 through route laid out an empty block:
    such a level is now stored as the disc stores a tile without it
    (`9074da6`, [TILES.md](TILES.md));
  - 11 of the disc's 10.9 M house-number records do not read to their end
    (one in `NL0T`): they come out empty (`f7fd877`);
  - an OSM name the disc cannot spell (a way named "µ"): no new name
    (`05c403d`);
  - the place index of Belgium and the Netherlands (a padded catalog), a
    header field behind the name stream left pointing at its old place
    (Luxembourg's split discs had it too), and a limit of 15 tiles per
    place (the disc lists up to 49) (`e9a5eb6`);
  - street lists of the original out of order (Belgium 33 of 657, the
    Netherlands about 100): only the lists that were in order must stay
    so, and no crossing is put into one out of order (`a9c6507`,
    `be0d326`);
  - two countries' updates of the same LIT blocks (blocks that point into
    both): each country is now updated on the LIT the ones before left
    (`de8c403`);
  - a layer-4 map tile with 1,409 elements (limit 1,400) after every road
    it may drop: the remaining new roads give way too, least category and
    shortest first (`269d855`).
- **Czechia v6** (`osm-countries … CZ … --regions 6`, image
  `test-czechia-osm-v6.iso`, 1.55 GB, SHA-256 `2634e403…3c2b784270`, master
  `269d855`): region 6 with Czechia from OSM and its other countries as
  on the original. 2 h 16 min with no build cache; no tile needed a split.
  Read back: all 9 manifest MD5s over 1,044 members. Destination entry:
  14,949 new streets and 1.92 M house numbers, as v3–v5 (798,616 on
  street records, 1,118,048 village addresses). Desk check of the car-test
  fixes passed (Dec 11, [HARDWARE-TESTS.md](HARDWARE-TESTS.md)). The car-test checklist is in
  [HARDWARE-TESTS.md](HARDWARE-TESTS.md), "`czechia-osm` v6".

## Results (Dec 18–19): Germany and Poland

The first big countries, each built alone (`osm-countries ISO DE OUT`,
`… PL …`) on the Mac Pro, from nothing and again as a 16 GB computer
(`NTG1_PRETEND_MEMORY_GB=16`, seven workers); the stage-by-stage numbers
are in [PERFORMANCE.md](PERFORMANCE.md), "Germany and Poland".

- **Germany** (region 14; 4.90 GB extract, 307 tiles, 497 after two
  rounds of splits): image 1.45 GB, SHA-256 `2a73eda8…980d9d`; 8 h 41 min
  from nothing with 11 workers; as a 16 GB computer from its cache the
  same image, at most 12.3 GB with all processes (destination entry).
  Work folder 24.1 GB. A tile the disc has without level 2 stays without
  it ([TILES.md](TILES.md)).
- **Poland** (region 6; 2.44 GB extract, 108 tiles, 149 after the
  splits): SHA-256 `3ea64132…e417b9`; 3 h 31 min from nothing, 3 h 30 min
  as a 16 GB computer, never short of memory. Work folder 7.7 GB.
- Neither has been tried on the unit.

## Build time and memory (Dec 6)

The build is pure Python on the CPU. The app has to run on ordinary
computers (macOS, Linux, Windows; ARM and x86; down to 8 GB of memory,
often without a usable GPU), so the speed has to come from the CPU's cores
and from less work: the work is graphs, dictionaries and byte encoding,
nothing a GPU takes over.

Measured on an M1 Pro (10 cores, 32 GB) with six workers:

| Step | Czechia (66 tiles) | Benelux (87 tiles, 25 split) | Cores |
|---|---|---|---|
| read the extracts, cut each tile's part | (cached) | 30 min | 1 |
| roads from OSM per tile | 12 min | 27 min, 11 min for the halves | 6 |
| split lines | — | 58 min | 1 (now 6) |
| each tile's input and level 2 | 34 min | | 6 |
| levels 3 and 4 over the group | 53 min | | partly 6 |
| layout | 28 min | | 1 |
| destination entry, map | 8 + 20 min | | 1 |

A profile of two Luxembourg tiles on one core: 43 % matching the new road
pieces to the old disc links (`attribute_encode.match_segments`), 26 % the
searches for levels 2–4 (`higher_levels`, a Dijkstra in Python from every
border node), 15 % layout, 9 % the roads from OSM.

Memory: the main process about 5.5 GB, each worker up to 3.4 GB while it
holds a dense tile's roads (Benelux). The build cache took 15 GB, 13 GB of
it the tiles' parts of the extracts.

Out of memory on the Mac Pro (Dec 7): the Benelux build ran "tile input
and level 2" in 11 workers (3.5 GB each by the rule below), heaviest tiles
first. The Netherlands' dense tiles took 3 to 12.6 GB a worker, about
84 GB in all on 48 GB: macOS compressed the rest until its compressor was
full (`JetsamEvent` report, reason `vm-compressor-space-shortage`), showed
the out-of-memory dialog with the build's memory under Terminal (the app
it was started from, through `claude`; the `progress --watch` loop only
reads a small JSON file) and hung until restarted. The 3.4 GB above and
the build's own lines ("11 workers 7.7 GB, 10.6 GB free") were the
resident set, which on macOS leaves out compressed pages, with inactive
pages counted as free. Fixed:
- `ntg1/memory.py`: a process's footprint with its compressed and swapped
  pages (macOS `phys_footprint`, Linux PSS), and the memory still
  available with compressed pages counted at their uncompressed size.
  The progress lines and `progress.json` show these now.
- `osm_xac._run` (roads, inputs, split lines) runs its jobs with
  `memory.run_forked`: a job starts only while the memory it is expected
  to need is there, above a reserve of 8 % (at least 2 GB). The estimate
  grows with the tile's part of the extracts (pickled bytes) and is
  learned from the jobs' own peaks as they run (before the first ends:
  1 GB + 40 bytes per byte, 14 GB for the largest Dutch part). If the
  memory still runs short (under 4 %, at least 1 GB) the job started
  last is stopped and runs again later; a job the system kills runs again
  once, alone. One job always runs. The worker count of
  `default_workers` is now only a ceiling (and since Dec 19 goes by the
  cores: [PERFORMANCE.md](PERFORMANCE.md) "Workers by the cores").

Done (Dec 6), each giving the same image byte for byte:
- `match_segments` files each link under the small cells it passes
  through, not under every 600 m cell of its box: 35–75 times faster on
  real tiles (`NL0X` 306 s → 5 s), the same matches (of two equally near
  links the one first in the old cell order is still taken).
- The split lines and the parents' sides are found for all split tiles at
  once, in the workers.
- The searches for levels 2–4 in C (`ntg1/route_search.c`, loaded by
  `ntg1/native.py` with ctypes; `python3 -m ntg1 build-native` compiles
  it; the app's CI is set to compile it for each target, not run yet):
  every step of the Python search
  kept (the queue's order of equal costs, the order of the links at a
  node, the same floating-point sums with no fused multiply-add), so the
  same links are chosen. Luxembourg's largest tile (57k links, 181 border
  nodes, all 16 searches) 382 s → 14 s on one core; the searches over the
  group run in threads instead of forked processes. Without the library
  (no compiler, `NTG1_NATIVE=0`) the Python search runs.
- The number of workers follows the memory as well as the cores
  (`osm_country.default_workers`: one core left free, 6 GB for the main
  process, 2 GB for the computer, 3.5 GB per worker): 1 on 8 GB, 2 on
  16 GB, 6 on 32 GB. Without `fork` (Windows, or `NTG1_NO_FORK=1`
  elsewhere: `memory.can_fork`) the build runs its jobs one after another
  in one process instead of failing; the extracts are still cut in a
  process of their own (spawned).

Progress (Dec 7, `ntg1/progress.py`): `osm-countries` / `osm-regions`
print every line with the build's percentage, the time it has run, an
estimate of the time left and the memory of the main process, its workers
and the system, and a heartbeat line when nothing has been reported for a
minute (`NTG1_PROGRESS_EVERY` seconds). The state is kept in
`<build cache>/progress.json`, which `python3 -m ntg1 progress [--watch]`
shows from another terminal or over ssh. Each stage counts its own units:
the bytes of the extracts read while they are cut (in the child process),
the tiles of the roads from OSM, the inputs and the layout as each is
finished (`osm_xac._run` reports items as the workers end them), the split
lines, every source node of the searches of levels 2–4
(`higher_levels.PROGRESS`), the countries of destination entry, the map's
five road layers, the subset builder's phases, the bytes written and
read back. Since Dec 11 the stages are weighted by megabytes (the parts,
a worker's share of them, the extracts, the image) at rates measured on
the Mac Pro; each cacheable stage says how much of it comes from the
build cache, which counts at its own small rate, and a restart takes what
the last run finished as cached until the stage says. A stage wholly
computed or wholly cached stores this computer's own rate in
`~/.cache/ntg1/timings.json` for the next build (docs/PERFORMANCE.md,
Done). A restart with a tile split starts the routing stages again with
the new tiles. The app gets the same state
(`job.backend` in the job's JSON), its meter still follows the lines.

Next, by gain:
- Layout in parallel: each tile could take block numbers of its own, and
  the final renumbering (`subset.builder`) closes the gaps.
- Map and destination entry next to levels 3 and 4: they need only the
  tiles' roads, which are known after the inputs.
- Less memory: a leaner format for the tiles' parts (pickled OSM objects
  now) would let an 8 GB computer use workers, and smaller caches would let
  large regions fit on a laptop's disk.
- Extracts read in parallel blocks (each PBF block is compressed on its
  own); helps every first build.

## Open

- ~~More than one split per tile~~ (Dec 11, [TILES.md](TILES.md) "More
  pieces"); a split along another line than a straight cell line is not
  done (pieces stay rectangles cut along cell lines).
- Roads towards tiles that are not rebuilt end at the tile edge unless the
  original has a crossing there (ROADMAP M6). Not needed with whole
  regions from OSM.
- A country whose destination entry outgrows its blocks (new LIT blocks).
  Measured Dec 11 ([LIT.md](LIT.md), "Which countries need them"):
  Albania, Bosnia, Serbia and Montenegro and North Macedonia (region 6)
  have one to four blocks each and need new ones; the others have ×1.8 to
  ×2.3 their bytes of room (Czechia used ×1.46).
- Build time and memory for large regions (Czechia: 2 h 16 min on the Mac
  Pro, 10.7 GB at the peak; Benelux destination entry 33 GB), and restarts
  that repeat uncached work ([PERFORMANCE.md](PERFORMANCE.md)). Since
  Dec 19 Germany and Poland fit a 16 GB computer (above); France, Italy
  and all of region 6 at once have not been built.
- ~~ODbL attribution before any image is distributed~~: the notice
  `OSM_LICENSE.TXT` on every disc from OSM (Dec 11, [ODBL.md](ODBL.md));
  its hardware test (`licence-file`) is open.
