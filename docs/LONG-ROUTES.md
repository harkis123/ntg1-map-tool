# Long routes on discs from OSM: analysis of faults 2 and 6 (Dec 7)

The first car test of `czechia-osm` v5 ([HARDWARE-TESTS.md](HARDWARE-TESTS.md),
"`czechia-osm` v5 in the car") found:

- **Fault 2.** A route from home to a district on the edge of Praha (about
  12 km) is refused with a message like "cannot navigate to this location".
  Several destinations, picked on the map, on old and new streets alike.
- **Fault 6.** Guidance to Brno (about 200 km) starts, but no route line is
  drawn.
- A short route (about 4 km, inside the home area) is calculated and guided.

This note is analysis only: no code changed. It collects what the unit
needs for a route that leaves the start's surroundings, where v5 departs
from V19 there, which of those departures fit the two faults, and how to
tell them apart. The desk checks were then run read-only on the v5 image
and the original ISO the same evening ("Measured", next).

## Measured (Dec 7 evening)

Checks 1, 2, 3, 5 and 6 below, over the 66 Czech tiles and their 32
foreign neighbours (scripts kept on the build Mac, outside the repository).

**Result: candidate 1 holds, candidates 3 and 4 are ruled out, candidate 2
is real at class 0 but does not cut off Praha or Brno.**

- **Dead slots (check 1).** A slot is dead when the node it names has no
  link at that level. V19 has none at any level; v5 has them at every
  level, and every node without links on v5 is an old border node that kept
  its tail:

  | Level | Nodes without links, V19 | v5 | Dead slots of the node's own level, V19 | v5 |
  |---|---:|---:|---:|---:|
  | 1 | 0 of 2,146,291 | 225 of 2,345,004 | 0 of 6,905 | 221 of 9,709 |
  | 2 | 0 of 38,742 | 724 of 37,627 | 0 of 6,196 | 364 of 6,199 |
  | 3 | 0 of 7,150 | 196 of 10,118 | 0 of 1,094 | 34 of 1,095 |
  | 4 | 0 of 3,716 | 69 of 3,459 | 0 of 759 | 68 of 760 |

  The slots of levels 2, 3 and 4 that level-1 border nodes carry (the
  crossings where a route changes level) name a node without links at that
  level in 712, 191 and 68 cases on v5, none on V19 (6,552, 1,257 and 759
  such slots). At levels 2–4 nearly all dead slots lead to a Czech partner
  (364, 34, 68), almost none to a foreign one (9, 1, 1): the crossings
  between two rebuilt tiles are the broken ones. Most per tile: level 2
  `CZ0A` 49, `CZ0F` 47, `CZ19` 40, `CZ09` 37; level 3 `CZ0R` 22, `CZ08` 21;
  level 4 `CZ0B` 36, `CZ10` 20, `CZ07` 20.
- **The tiles of the two faults.** Praha (centre and north edge) is
  `CZ0A`: 25 of its 153 level-2 crossings are dead on v5, 0 on V19. Brno is
  `CZ09`: 20 of 124. The home tile: 13 of 106; of the 9 level-2 crossings
  between the home tile and `CZ0A`, 2 are dead on v5, none on V19.
- **Correction to "What a longer route needs", item 3.** V19 is not
  symmetric on the own side: 355 slot-2 and 163 slot-3 entries of level-1
  border nodes have no node of that level at the same place in their own
  tile (nearly always more than 16 units away). V19's invariant is
  therefore **every set slot names a partner node that has links at that
  level**; v5 breaks exactly that.
- **Class pieces (check 2).** The 66 tiles joined at their level-1 pairs
  (V19 6,682 joins, v5 9,486; crossings abroad left out):

  | Class ≤ | V19 | v5 |
  |---|---|---|
  | 0 | 1 piece, 2,452 km | 34 pieces, 23 over 1 km; largest 1,890, 208, 68, 60, 59 km |
  | 1 | 1 piece, 8,416 km | 25 pieces, 7 over 1 km; largest 9,220 and 55 km |
  | 2 | 1 piece, 22,557 km | 22 pieces, 5 over 1 km; largest 23,834 and 33 km |
  | 3 | 1 piece, 58,671 km | 44 pieces, 9 over 1 km; largest 60,519 and 4 km |

  Praha and Brno are in the largest piece at every class on both discs. The
  class-0 fragments are long motorway stretches whose class changes inside
  a tile, not at an edge: 208 km around Ostrava (`CZ18`, `CZ1Q`–`CZ1T`),
  68 km in `CZ04`/`CZ05`, 58 km of the D3 near České Budějovice (`CZ00`,
  `CZ02`). They do not explain faults 2 and 6, but a router at level 0 far
  from both ends would leave the motorway there: fix them with the rest.
- **Levels joined across tiles (check 3)**, at crossings with the level's
  slot on both sides: level 2 V19 2 pieces, v5 3 (stubs of 0.1 km); level 3
  V19 13 (small islands joined only abroad), v5 2; level 4 one piece on
  both. Each level is connected in itself; Praha and Brno are in the main
  piece. The fault is getting **on and off** a level, at the dead slots.
- **Sizes (check 5).** No Czech tile on v5 exceeds V19's disc-wide maximum
  in any field (level-1 blocks 33 against `SP4Y`'s 34, bytes before `c1`
  277,496 against `SP75`'s 395,604, before `c3` 307,992 against 624,740,
  level-3 units 9,744 bytes against 19,488). Czechia as a whole: bytes
  before `c1` 12.65 → 13.47 MB, before `c3` 17.73 → 15.19 MB, level 3
  183 → 258 KB (×1.4), levels 2 and 4 about equal. Only `CZ0A` is above
  V19's 99th percentile of level-1 blocks (31). Candidate 3 is out.
- **`L4 LOAD TABLE` (check 6)**, 9,952 bytes: a u16 header (1, 0, 0, 49,
  0, 36, 0, 136), 49 tile numbers (1–209: tiles of `AB`, `AU`, `BA`, `BE`,
  `CS`, `CH`, `AN`), then 1,225 lists of region numbers (0–15) ended by
  `FFFF`; 1,225 = 50 × 49 / 2, so probably the level-4 regions to load per
  pair of 50 entries (decoded since: 49 country keys and the lists of the
  1,225 pairs of keys, [SUBSETS.md](SUBSETS.md)). **No offsets or sizes**: no u32 at any alignment
  equals an `ED722_4.b` offset or size. On v5 2,661 of the 2,905 entries of
  `ED722_4.b` moved (mostly by −2,552 bytes), and nothing in the table
  names them. Candidate 4 is out for this table; `FE_MIX_INFO`,
  `VIA-LISTE`, `NACHBARN` and the group tables are the original's bytes
  on v5, as expected.

Also found by the roundabout analysis (`docs/ROUNDABOUTS.md` on its
branch, `claude/project-thread-1bvkj4`): runs of levels
2–4 can merge one-way and two-way pieces and take the first piece's
direction (`higher_levels.kept_nodes` keeps no node where the direction of
travel changes; `level2_tile` copies the first link's word). The home tile
has 11, 2 and 3 such two-way links at levels 2, 3 and 4; V19's has none. A
wrong direction is not a failed route, but it belongs to the same fix.

Two more leads from the snapping analysis (`docs/SNAPPING.md` on branch
`claude/project-thread-734lg9`), not measured here:
- **How the route line is drawn.** The firmware's GDB component has "ref
  table" directories (`CISGdbRefTableDirectory`, "loaded %d of 128
  directories"), `CIsGdbMrd`/`MrdWay` with 128-bit ids and
  `MRD_GetSegments`, and `CIsGdbRouteAdministration` with `RawRoute`: very
  likely the path that maps a calculated route onto GDB lines to draw it.
  Czechia's road lines on the map are all new on v5, and those tables
  (possibly in the undecoded structure 9200 or the blobs of the GDB) are
  the original's. The short route's line was drawn (the roundabout photo
  shows it), so the detailed route may be drawn another way; but for the
  missing Brno line this is a second candidate beside the dead slots.
  Telling them apart: does the Brno line appear once the dead slots are
  fixed, or does a long route on `luxembourg-osm-routing` (new routing,
  original map) draw its line?
  **Confirmed from the firmware (Dec 12, [GDB-LIT.md](GDB-LIT.md) "Not
  decoded yet"):** the 225 MB region of the map file after the layer
  headers holds those reference tables, records of a tile key and an
  element number in that tile, read by `gdb_verweise_c` (`0c40b608`) for
  `gdb_route_c` and `CISGdbRouteMatcher`. A rebuilt map tile numbers its
  elements anew, so the records of every rebuilt tile are stale; the
  unit only logs a failed check. What that does to the route line is
  still to be seen on the unit (v6: is the line there on a short and a
  long route over OSM roads?).
- **The home tile's level 1** has 96 connected parts on v5 against 21 on
  V19 (147 border nodes against 120), and 111 forbidden turns against
  2,429. Small cut-off parts can make a picked destination unreachable;
  worth a look with the dead slots.

## What a longer route needs

From the firmware work so far ([XAC-ROUTING.md](XAC-ROUTING.md),
[archive/NATIVE-LEVEL-ACQUISITION-PRIORITY.md](archive/NATIVE-LEVEL-ACQUISITION-PRIORITY.md),
[archive/REA-CORRIDOR-COMPACTION.md](archive/REA-CORRIDOR-COMPACTION.md),
[archive/REA-LAYER1-PATH-EXPANSION.md](archive/REA-LAYER1-PATH-EXPANSION.md)):

1. **Road classes.** The router has a current level and expands only links
   whose class (attribute bits 2–0) is not above it. Far from start and
   destination the level is low, so only main roads are searched. On V19
   the links of class ≤ k form **one connected network** for every k
   ([ATTRIBUTES.md](ATTRIBUTES.md), "The network of a class is one piece").
2. **One level per tile.** Each tile (area) has one vector owner; a resident
   detailed tile is kept when its level 2 is read. So a route search works
   on tiles held at different levels (detailed near start and destination,
   levels 2–4 farther away), and it passes from one tile to the next at
   **border nodes**.
3. **Crossings.** A border node's tail has four slots, one per level, each
   naming the same node in the neighbouring tile at that level. On V19
   **every set slot of level k names a node that has links at level k**
   (measured: "Measured" above; on its own side a level-1 border node may
   carry a slot k with no level-k node at its place). A route can only
   change from a tile at one level to a tile at another where the crossing
   has the slot.
4. **Presentation.** A route found on levels 2–4 is expanded to detailed
   links through `LAYER 1 VERWEISE` (anchors and the continuation rule), and
   along the route the unit keeps only the first block bands of each
   detailed tile (up to `c1` or `c3`, by a memory profile it chooses from
   the free memory) plus the blocks the paths' lists name.
5. **Not known:** when the router changes level (by distance? by tile?;
   answered on Dec 22, "Which level the router takes in each tile", below),
   which message belongs to which failure, and what `L4 LOAD TABLE`,
   `FE_MIX_INFO` and `VIA-LISTE` in `ED722.xah` hold. These have never been
   read in the firmware.

A 4 km route inside the home area can be found on detailed data at a high
router level, where none of 1–4 matters. A 12 km route to Praha very likely
crosses at least one tile edge and runs part of the way at a lower router
level; a 200 km route certainly uses levels 2–4 and their expansion. That
is where the faults start, so the candidates are below.

## What the v5 read-back checks, and what it does not

The full read-back of v5 ([CZECHIA.md](CZECHIA.md), "The disc") is
structural: every border slot of every changed tile names a node **at the
same place**, every path of levels 2–4 expands over detailed links from one
end of its link to the other inside the first bands, POIs and house numbers
sit on links, members, CRCs and MD5s are right.

Not checked anywhere:
- whether the node a slot names **has a link** at that level;
- whether the class ≤ k networks are connected **across the 66 tiles**
  (only inside Luxembourg's three tiles and inside single tiles,
  [ATTRIBUTES.md](ATTRIBUTES.md));
- whether a route between two places in different tiles exists on the
  built data at all (no route search runs on the built image);
- how much the unit has to hold along a route compared with V19's largest
  tiles and units;
- the `ED722.xah` tables that were never decoded.

## Candidates, most likely first

### 1. Crossings at levels 2–4 keep V19's slots on a new network

`osm_xac.build_group` keeps the **old** crossings at the long-distance
levels: new border pairs between Czech tiles exist at level 1 only (1,402
on v5), and every old border node keeps the slots it had on V19. The roads
behind those slots are chosen anew:

- **Level 2**, per tile (`level_selection`): through routes between the
  tile's old level-2 border nodes. An old level-2 border node that the new
  network does not reach (its OSM road is off, cut off, or one-way the wrong
  way) is still written, as a node **without links**: `level2_tile` adds
  every old border tail that is not on a run as an isolated node
  ("every old level-2 border node stays"). The same code writes levels 3
  and 4.
- **Levels 3 and 4**, over the region (`group_selection`): through routes
  between the group's **outer** border nodes only. A crossing between two
  Czech tiles that has a level-3 slot is joined, but it is not a terminal of
  the search, so it is on level 3 only if some route between two foreign
  crossings happens to pass it. On V19 the slot would not exist then. On v5
  the slot stays, and the node is isolated at level 3 (and 4) on both sides.
  The group itself also differs: V19 chose region 6 (Czechia, Slovakia,
  Poland, Hungary, the Baltic states, the Balkans) as one group, v5 the
  Czech tiles alone, so every crossing into Slovakia and Poland became an
  outer node.

So on v5 a slot of level k can lead to a node that has no link at level k:
a dead end that V19 never has. If the router changes from a detailed tile
to a level-2/3 tile (or back down near the destination) at such a crossing,
that way is closed; if all crossings it considers around one end are like
that, the route fails. This fits fault 2 (a medium route that has to climb
from the detailed start area to the next level) and fault 6 (a long route
whose higher-level part reaches the destination area but cannot come down
to the detailed tiles, or the other way round). How many crossings are
affected is unknown; nothing counts isolated nodes per level.

**Fix direction:** restore V19's rule that slot k is set exactly where the
crossing road is in level k, on both sides. Either make every crossing that
keeps a slot a terminal of the level's search (level 2 already does that;
levels 3/4 would search between all crossings of the level, inner ones too,
which makes them larger), or choose the levels first and then **clear the
slots** of crossings whose road is not in the level, in both tiles
(`set_border_slots` already writes all four slots of a node). The second is
closer to V19 and keeps the levels small. Then let new border pairs take
the slots of the levels their road is in (today they are level 1 only), so
that a bypass or a rebuilt junction on a main road can carry levels 2–4.

### 2. Class networks are made whole per tile, not across tiles

`attribute_encode.connect_classes` runs inside each tile when its links are
prepared. A part of the class ≤ k network that reaches a border node never
sinks and is not joined further, because "it may be the network coming in
from the next tile". Nothing checks that it is: each tile classes its side
of a crossing on its own, so the same road can be class 1 on one side of a
tile edge and class 3 on the other, or a main-road stub can run up to a
crossing whose other side is a local road. Luxembourg was measured across
its three tiles (1–4 pieces per class, the largest holding almost all
length); Czechia's 66 tiles together were never measured.

Where the class ≤ k network is cut, the router at level k cannot get
through, although every road is there: the same kind of failure as the
roads that dropped out of level 2 before the class rules
([HARDWARE-TESTS.md](HARDWARE-TESTS.md), `luxembourg-osm`: "a long route ...
may leave the main road for no reason or fail"). This fits fault 2 if the
destination's main roads in Praha, or the home area's, form a piece that is
not joined to the country's network at the level the router uses there. It
also feeds candidate 1: the level searches run per class level, so a class
break moves roads out of levels 2–4.

**Fix direction:** after the tiles have agreed their edges (`_agree`), run
the class rule once more over the joined graph of all tiles of the group
(border pairs joined, as `group_selection` does), and make the two sides of
every crossing agree on the class; then check, as the read-back does for
slots, that every class ≤ k network has as many pieces as on V19.

### 3. More to hold along a route than V19 ever needs

The unit keeps only parts of each tile along a route, chosen from a memory
profile it computes from the free memory
([archive/REA-CORRIDOR-LOADING-SCHEDULE.md](archive/REA-CORRIDOR-LOADING-SCHEDULE.md)).
Built tiles are larger in exactly what it keeps:
- level-1 blocks: 1,448 for V19's 1,237 in Czechia; `CZ0A` 33 blocks;
- the first bands (levels 2–4 and the nodes one link away): the home tile
  built alone filled 8 of its 17 blocks before `c1` (3 + 1 + 4);
- levels 3 and 4: about 1.5 times V19's links in Luxembourg even with the
  group rule (`LU00` level 3 1,381 nodes for 844); Czech figures were not
  reported;
- `ED722_4.b`, the file that holds every tile's level-4 unit, grows by the
  difference.

None of these is checked against V19's largest values. A route that needs
more than the unit can hold may be calculated on the coarse levels and then
not expanded or drawn, which fits fault 6 better than any other candidate
(guidance starts, the line is missing). It fits fault 2 less well (12 km).

**Fix direction:** measure first. If v5 exceeds V19's maxima, trim the
levels toward V19's size (the group rule's excess, see
[XAC-ROUTING.md](XAC-ROUTING.md); "the nodes one link away" in the bands)
and keep each tile's bands and units within the largest V19 has.

### 4. Global tables that were never rebuilt

`ED722.xah` holds `L4 LOAD TABLE`, `FE_MIX_INFO` and `VIA-LISTE`, which no
builder touches ([TILES.md](TILES.md), [XAC-WRITER.md](XAC-WRITER.md)). They
were searched for block numbers only, not for offsets or name IDs:
- **`L4 LOAD TABLE`**, by its name, tells the unit how to load level 4.
  v5 replaces Czechia's level-4 units in `ED722_4.b`, so every later unit
  in that file moves. If the table holds offsets or sizes in that file, the
  level 4 of every tile after Czechia is read from the wrong place, and
  long routes fail anywhere on any disc from OSM.
- **`FE_MIX_INFO`** appears to pair tile numbers with `ZE-NAMEN` record
  IDs (16 rows checked, [archive/MIX-NAME-IDENTITY.md](archive/MIX-NAME-IDENTITY.md));
  new street names renumber those IDs in every rebuilt tile. Likely a name table for
  long-distance guidance; a wrong name is a display fault, not a failed
  route.

**Fix direction:** decode `L4 LOAD TABLE` against the `ED722_4.b` directory
(offsets, sizes, tile numbers) on the original; if it holds offsets, rewrite
it with every level-4 change. `FE_MIX_INFO` follows the name renumbering.

### 5. A destination picked on the map

Faults 3 and 5 (position and destination snap to 2017 roads near home) are
analysed apart. If the unit cannot snap a map point in Praha to a link of
the rebuilt tile at all, the message of fault 2 could also be "no road at
the destination" rather than "no route". Old streets failed too, so this is
less likely, but the wording of the message would tell (below).

## How to tell them apart at the desk

All read-only, on the v5 image and the original ISO, with the existing
readers (`GeometryDecoder`, `higher_levels`, `xac_relayout.overlay`):

1. **Dead slots** (candidate 1). For every border node of every Czech tile
   and level k = 1–4 with a slot set: does the node have a link at level k
   in this tile, and does the node the slot names have one in the
   neighbour? Count per level, v5 against the original. V19 is expected to
   have none.
2. **Class pieces** (candidate 2). Join the level-1 links of all 66 tiles at
   their border pairs; for k = 0–3 count the connected pieces of class ≤ k,
   their lengths, and which piece holds the home area, the Praha district
   and Brno. The same on the original.
3. **Levels joined across tiles** (candidates 1 and 2). Join each level's
   links of all tiles at the crossings that have that level's slot; count
   pieces per level and the tiles each piece covers.
4. **A route on the built data** (all of the above). Run the project's own
   search (`higher_levels`, `route_search.c`) from the home area to the
   Praha district and to Brno: first on detailed data only, then with
   tiles beyond the start's and destination's at level 2, 3 or 4, changing
   level only at crossings with both slots. If it fails on v5 and not on
   the original, the failing crossing or class break names the cause.
5. **Sizes** (candidate 3). Per tile and level: nodes, links and bytes of
   the level-2/3/4 units; bytes before `c1` and `c3`; the size of
   `ED722_4.b` and of the region containers; each against the largest value
   on the original disc.
6. **`L4 LOAD TABLE`** (candidate 4). Its bytes on the original, read
   against the `ED722_4.b` directory; and whether any of its values equals
   an offset that moved on v5.

1–3 and 5 are counts over decoded data (minutes each); 4 needs a small
driver around the existing search; 6 is format work.

## What to note in the next car test

- The exact wording of the message of fault 2 (a photo), and whether it
  comes at once or after a calculation.
- For the Brno route: are turns announced, are the distance and arrival
  time shown, does the line appear after a few minutes, or at another zoom?
- Routes from home of growing length, to find where they start to fail:
  a village in the next tile, a town 8–10 km away, the edge of Praha by a
  main road, Praha centre, then 50 km. (The tile of each place can be read
  from `ED722.ras` at the desk; a list can be prepared.)
- The failing destination entered by address instead of on the map.
- A route that stays far from home (Praha → Brno, picked as start and
  destination if the unit allows a chosen start).
- The same two routes on the original disc, as the baseline for timing and
  messages.

If the desk checks find nothing, discs that isolate the parts help: the
home-tile disc (one tile from OSM, levels 3/4 chosen inside it) and
`subset-east` (renumbering only) for the same routes.

## Order of work proposed

1. ~~Desk checks 1, 2, 3, 5 and 6~~ (done Dec 7 evening, "Measured").
2. Check 4, the route search on the built data from the home tile to
   `CZ0A` and `CZ09`, changing level only at live crossings: does
   avoiding the dead slots alone still find both routes, and does using
   them fail as the unit did?
3. **The fix (approved Dec 7, done for the dead slots).**
   `osm_xac.clear_dead_slots` runs at the end of `build_group`: it finds
   every node with a border tail and no link at its level in the built
   tiles (levels 1–4, both copies of level 4), and empties every slot
   that names one, in the built tiles and in every tile their slots name
   (foreign neighbours included). That restores V19's invariant without
   laying out a block again; the link-less nodes stay where they are, with
   nothing naming them. The build reports it as `report["dead_slots"]`.
   `subset.check` (the read-back) now counts `dead slots`, which must be 0
   on a build (counted, not refused, so v5 and older can still be read).
   Tests: `tests/test_dead_slots.py`; on the ISO, the original's
   Luxembourg tiles and neighbours have no dead node and no dead slot.
   Not in this fix, as follow-ups: new border pairs with slots at the
   levels their road is in (more crossings, not needed for the faults:
   each level is connected and live crossings remain on every edge), and
   the motorway class breaks (Ostrava, D3; a class-0 rule over the joined
   tiles). Keeping a node where a run's direction of travel changes is in
   the roundabout fix (branch `claude/project-thread-1bvkj4`). Then:
   rebuild Czechia's routing from the cache, run check 1 on the image
   (expected: no dead slot at any level), and a new image for the car.
4. If the car still fails long routes after that: read in the firmware when
   the router changes level and what each failure message means (REA,
   Rizin; the step ROADMAP marks for the stronger model).

## The Brno route that avoids the D1 (`czechia-osm` v6, Dec 13)

The second car test ([HARDWARE-TESTS.md](HARDWARE-TESTS.md), "`czechia-osm`
v6 in the car", fault 2): home (north of Praha) → Brno is calculated, but
not over the D1 from Praha. The unit took the D4 south, minor roads east
over the Vltava to road 3, the D3 south, minor roads east again, and joined
the D1 only near Želiv (about km 80–90). The checks below were run on the
v6 image and on the original, over the 66 Czech tiles (scripts on the build
Mac, outside the repository).

### What is right on v6

- **The D1 itself.** Both carriageways from the Praha ring (D0) to Brno at
  level 1: 892 links towards Brno, 885 towards Praha, no gap, all class 0,
  one-way the right way, speed category 2, nothing closed; cost per metre
  as on V19.
- **The tile edges.** The D1 crosses seven edges each way; every crossing
  is an old border pair with all four slots set, on both sides, each
  naming a node with links at its level, as on V19. No new (level-1-only)
  pair.
- **Levels 2–4.** The D1 is in every level, class 0, without a hole, in
  both directions, joined at the slots; the stored run costs are 1.04
  times the sum of the detailed links' costs; the chain records agree with
  their chains. (v6 cuts it into 85 level-2 links towards Brno, V19 51.)
- **Cost alone.** The project's own search with the unit's cost tables,
  on level 1 of all tiles and on the tiles at levels 2, 3 and 4 joined at
  their slots, takes D8 → Praha → D1 every time (232 km).

### What is wrong: the class networks cannot be driven

The router's level k drives only links of class ≤ k
([XAC-ROUTING.md](XAC-ROUTING.md)). "Measured" above counted the pieces of
those networks without the direction of travel. With it (one-ways
respected, closed links left out, every crossing abroad joined to one
outside place):

| Links of class | V19: strongly connected pieces | v6 |
|---|---|---|
| 0 | **1**, 2,444 km, all of the length | 60; the largest holds 239 of 2,633 km (9 %) |
| ≤ 1 | **1**, 8,399 km | 142; the largest 82.6 % |
| ≤ 2 | **1**, 22,500 km | 165; the largest 97.0 % (707 km outside) |
| ≤ 3 | **1**, 58,548 km | 188; the largest 99.1 % (533 km outside) |

On V19 every link of a class network is reached from every other over
that network, for every class. On v6 a motorway is a pair of one-way
chains that nothing of class 0 joins to the next motorway: at class 0
nothing on the Praha side reaches the D1 (only 2,253 nodes do at all,
none of them on the D0, D4, D5, D8, D10 or D11), while the D1's piece does
reach road 3, the D3 and Brno. That is the route the unit found: it could
meet the D1 only from there. A search whose class limit falls with the
distance from both ends finds no route on v6 once class 0 is asked for
beyond 20 km (V19: 234 km over the D1), and the D1 again at class ≤ 1; it
does not give the unit's exact route, whose level rule is still not read
in the firmware.

Three sources, measured:

1. **A main road that inherits a closed 2017 link.** 667 pieces of
   motorways, trunk and primary roads (93 km) carry a class two or more
   below their road: 278 motorway, 175 trunk and 106 primary pieces of
   class 6. They lie on 2017 links that were under construction, closed
   carriageways or side roads (`attribute_encode.match_segments` takes the
   nearest link). Three are on the Praha ring at the D1 junction (568 m,
   142 m and 117 m), where V19 had extra class-6 carriageway links 14–16 m
   beside its class-0 ring and OSM's ring now runs on them; 2.5 km pieces
   of the D1 near Přerov, 1.9 km of the D3, 1.2 km of the D4.
2. **Slip roads.** On V19 a chain of slip roads between two roads of
   class k has class k (300 of 304 chains with equal ends), and between
   roads of two classes it is never below the less important one. On v6
   the chains that inherit a word mostly keep that (80 of 86 between
   class-0 roads); those coded from the templates do not (36 % at the
   less important end's class; between two class-0 roads 4 of 11 are
   class 0). In Praha 4.6 km of V19's class-0 motorway slip roads and
   4.6 km of its trunk slip roads are class 1–6 on v6; the through roads
   themselves (ring, Jižní spojka, Štěrboholská, 5. května, Brněnská) kept
   class 0.
3. **No rule over the tiles.** `connect_classes` makes each class network
   one piece per tile, without the direction of travel and without the
   neighbours: a part that reaches a border node is taken for the network
   coming in from the next tile.

### The fix (Dec 13)

Rules in `attribute_encode`, run from `osm_xac`; tests in
`tests/test_attribute_encode.py` and `tests/test_osm_xac.py`:

1. **`may_inherit`** (`far_below`): a main road (motorway to tertiary,
   slip roads apart) does not take the word of a disc link of class 6 or 7
   unless OSM restricts the road, and a motorway, trunk or primary road not
   that of a link two or more classes below it. The piece is coded as a new
   road (the nearest matched piece of its way, or the templates).
2. **`ramp_classes`**: a slip road that is below both roads it joins
   rises to the less important of them, chain by chain, per tile
   (`osm_xac.new_tile_input`, after `even_classes`).
3. **`connect_directed`**, run once over the main roads of all tiles of a
   build (`osm_xac.group_classes` in `build_group`, between the tiles'
   inputs and their level 2). The tiles are joined at their old border
   pairs and new border pairs. An old border node without a partner in
   the build leads outside; the nodes within 300 m of each other are one
   crossing (the two carriageways of a motorway at the border), and every
   crossing is its own outside place. For k = 0…3: the core is the largest
   strongly connected part of the class ≤ k links. Every stranded part
   looks for the cheapest way from the core to one of its links and back
   over lower pieces, which rise to k. Length counts a twentieth for a
   road that is of class k or better by OSM's type (a motorway at k = 0),
   once for a main road one class below, twice for other main roads, four
   times for the rest; the way may cost up to half the part's own length
   (at least 300 m, at most 40 km). A part still stranded sinks a class
   and is looked at again one level down, unless it touches a crossing or
   is longer than a tenth of the core.

   One outside place for all crossings is wrong here: with it the D3 and
   road 3 south of Praha (306 km) counted as joined to the rest through
   Austria, and a 55 m gap in it stayed.

The tile's input is cached as the tile made it (`-base`), and the
classes chosen over the group go in when it is loaded; the level-2 links
and every later stage are named by them.

**V19 is the rule's fixed point.** The 66 original tiles (2.3 million
links, 223 border nodes abroad in 197 crossings) go through
`connect_directed` with no change at any level. With one place per
crossing V19 still has one piece per class; the only part outside it is
80 m of class 2 at one border bridge.

On the Czech tiles from OSM (measured on the tiles' inputs, before and
after the rule, one place per crossing):

| Links of class | before: pieces, km outside the largest | after |
|---|---|---|
| 0 | 36, 1,256 km | 3, 10.1 km of 3,006 |
| ≤ 1 | 78, 563 km | 3, 17.7 km of 9,848 |
| ≤ 2 | 113, 277 km | 3, 3.2 km of 24,166 |
| ≤ 3 | 139, 230 km | 9, 8.1 km of 60,447 |

What is left outside are stubs at border crossings whose road is more
important at the border than inland (the D3's last 9 km before Austria
the longest), which the disc has too. 8,709 of the 773,294 main-road
links change. No road that is not a motorway or its slip road rises to
class 0, and roads that are neither motorways nor trunk roads rise only
in short pieces (slip roads, junctions). What sinks from class 0 are carriageways of motorways opened since
2017 that no class-0 road reaches yet (D35 east of Hradec Králové to
class 1), the old main road beside a new motorway, and dead ends.

**A motorway with a lower class is a gap, however short the part
beyond.** The third build still had one carriageway of the D11 north of
Hradec Králové at class 1 for 5 km (pieces lying on an old trunk road's
links, and pieces numbered D11;D35 that `even_classes` gave the D35's
class), between a short class-0 stub after the last exit and the new
motorway. Half the stub's length did not pay for 5 km, so stub and gap
stayed class 1 while the old road beside the motorway is class 0, and a
search limited to class 0 left the motorway there. Hence the twentieth
above. It also makes the D1 between Vyškov and Hulín class 0 (V19: class
1, when the D1 ended there; OSM has it complete, and its new class-0
pieces towards Přerov were stranded): 112 km of motorway rise from class
1 to 0 by it. V19's other class-1 motorways (D4, D6, D7, D10, 1,049 km
in all) stay as they are, as nothing of class 0 is stranded on them.

**Not solved: a new border crossing.** A road that reaches the border
where the disc has no border node (the D11 at Královec, the I/6's new
carriageway at Pomezí) ends there: the region beyond is not rebuilt, so
there is no border pair. Its last stretch is a dead end for the router
and sinks to class 4. Routes abroad use the 2017 crossings.

### New motorways coded as restricted roads (found by the same check)

After the rule, 137 km of motorways and trunk roads were still class 2 or
lower, among them **19 km of open motorway at class 6**: the D11 north of
Hradec Králové and the D55 at Otrokovice, every link a plain template
piece, one-way and open. The cause is the tile's learned templates
(`Templates.learn`, from every disc link matched to an OSM way). In a
tile whose only motorway in OSM was opened after 2017, the disc links
under it are the building site's class-6 roads, so "motorway" learned
class 6 there. Five Czech tiles had learned such a class for a main road
type OSM does not restrict. No route could use these sections at any
level above the lowest, and the motorway beyond them was cut off and
sunk.

Fix: `Templates.learn` takes neither class nor speed from a link
`far_below` the OSM road (the `may_inherit` rule, slip roads included for
classes 6 and 7). In the other direction, a main road that OSM restricts
(`access` or `motor_vehicle` = no, private, destination: a section not
yet opened) may keep a class-6 disc word, is class 6 by the tag rule
when it is new (before: class 0, later sunk to 4), and stays out of
`even_classes`, `ramp_classes`, `connect_classes` and the group's rule,
so nothing raises it into a class network (`CACHE_VERSION` 8).

### On the image (Dec 14, the build that becomes `czechia-osm` v7)

Four Czech builds carried the rules as they grew (2 h 26 min to 2 h 53
min each on the build Mac; the tiles' inputs come from the cache when
only the group's rule changes). Read from the last image, against v6 and
the original:

- **Read-back.** 9 manifest MD5s, 1,044 members; `subset.check`: 0 dead
  slots, no `L4 LOAD TABLE` list names an absent region.
- **Class networks**, level 1 of the 66 tiles, nothing joined abroad:
  class 0 has 4 pieces, 2,830 km (94.4 %) in the largest; ≤ 1: 99.2 %;
  ≤ 2: 99.8 %; ≤ 3: 99.9 %. Every part outside is a carriageway or stub at
  a border crossing (the D5's carriageway from Germany is 148 km of them:
  one-way, entered only at the border). v6: 60 pieces at class 0, 9 % in
  the largest.
- **Class 0 from anywhere to anywhere.** 16 places on the D0, D1, D3, D4,
  D5, D8, D10, D11 and road 3 all reach each other over class-0 links
  (v6: nothing on the Praha side reached the D1).
- **The D1.** Class 0, drivable and without a hole in both directions at
  levels 1 to 4, the same spans as on v6 (level 2 now 67 links towards
  Brno; v6 85, V19 51).
- **Home → Brno**: 232.1 km over D8, Praha and 175 km of the D1, in the
  plain cost search, with class 0 only beyond 20 km from both ends, with
  class ≤ 1, and in the search whose class limit falls at 2, 5, 10 and
  20 km (v6: no route in that one; V19: 233.8 km).
- **The new motorways.** Praha → Trutnov and Praha → Jaroměř stay on the
  D11 to its end, also in the falling-class search (on the third build
  it left the motorway at Hradec Králové for the old road); Hradec
  Králové ↔ Jaroměř over the D11; Otrokovice ↔ Uherské Hradiště over the
  open pieces of the D55.
- **Slip roads.** A template slip road has the class of its less
  important end in 80 % of the chains (v6: 36 %).
- **Totals.** Level-1 links of class 0: 21,809 (v6 18,276), class 1:
  70,358 (67,392); the long-distance levels are smaller, as fewer class
  changes cut the runs: level 2 46,503 links (48,261), level 3 11,490
  (12,878), level 4 3,372 (4,105). On the image 120 km rose to class 0
  and 70 km sank from it.
- **Route line.** `gdb … refs`: route reference tables OK; the link of
  the short-route loop (fault 4 of the same test) resolves to the through
  road's map element.

**The original software agrees.** The disc's own navigation program,
run on the image in the emulator of `tools/sh`
([tools/README.md](../tools/README.md)), calculates home → Brno as
235.2 km: D8, Praha, 176 km of the D1.
On the original it gives 233 km over the same roads, and on v6 it gives
the car's detour road by road (317.7 km). So the desk now has the search
the plain cost searches could not reproduce, and it takes the D1. The
car has the last word.

### A road that crosses a tile edge at a new place (Dec 14)

The same emulator run found what the class rules cannot repair. Praha →
a town north of Hradec Králové leaves the D11 at the D35 junction, goes
through the city on roads 37, 31 and 11 and joins the D11 again at the
next junction north (146 km; the original, which has no motorway there,
140 km over the old road). Level 1 is right there: 27 km of class 0 in
both directions. But the D11 crosses the edge between two tiles where
the 2017 disc has no border node, and a new border pair has a slot only
at level 1 (`osm_xac.NEW_BORDER_TAIL`). At levels 2 to 4 the motorway ends
at the tile edge on both sides, so it is no through route of those levels
between its last junction before the edge and the first after it, and the
long-distance search crosses on the old roads.

Counted on the image: 1,396 new crossings, all with a level-1 slot only.
26 of them carry a class-0 road (the D11 here, the D1 at Hulín, the D3
twice, D5, D46, D48, D55), 44 a class-1 road (D35, D10, D7, D4, D48,
roads 8, 16, 20, 34, 6), 25 class 2, 18 class 3. A second kind: an old
crossing on a link that was class 6 in 2017 (a motorway not yet open)
keeps that link's slots, levels 1 and 2 only, though the road is class 0
now.

What the original gives its border nodes, by the class of the link there
(Czech tiles, level 1):

| Class | levels 2, 3 and 4 | 2 and 3 | 2 only | none |
|---|---|---|---|---|
| 0 | 240 | 12 | | |
| 1 | 371 | 123 | 22 | |
| 2 | 80 | 326 | 615 | |
| 3 | 64 | 37 | 2,328 | |
| 4 and lower | 4 | | 2,330 | 353 |

So nearly every crossing exists at level 2, and a motorway's at every
level.

**The fix** (`osm_xac.build_group`). The mechanism existed for the new
pairs between the halves of a split tile; it now serves every pair:

- A new border node is a border node of **level 2** in its tile's own
  search (`level_selection`, `also`), as nearly every one of the disc's
  is.
- At **levels 3 and 4** a new pair is one place in the search over the
  tiles (`group_selection`, `joins`).
- So is an old pair **whose road has changed** (`_changed_at`): a link at
  the node has no disc link under it (a road built since, or one that may
  not take the disc link's attributes, `attribute_encode.may_inherit`), or
  a class rule gave it another class. 275 of the 3,339 old pairs between
  two Czech tiles: 250 with a new link, 43 with a class from the rule over
  the group.
- A pair whose road is chosen at a level on both sides gets its slots for
  that level (`mark`, the placeholder in the tail, the last pass of
  `build_group`); an old pair is then written like a new one.

**Why not every old pair.** The first build joined every old pair at
levels 3 and 4, since the slots of 2017 say nothing about today's roads.
Level 3 came out 47 % smaller in links, and 115 old crossings lost a
level, main roads between towns among them (I/12 Praha–Kolín, I/16, I/27,
I/38: no level-3 road within 6 km). The same search run on the original
itself (66 Czech tiles, level 3 inside the disc's own level 2, 56 min)
shows that this is the rule and not the build:

| Level 3 on the original (173,815 detailed links) | pairs joined where both have the slot | every old pair joined |
|---|---|---|
| chosen | 220,802 | 140,485 |
| in both | 151,333 | 123,487 |
| extra | 69,469 | 16,998 |
| missing | 22,482 | 50,328 |
| of the 492 pairs the disc has at level 3: kept | 478 | 379 |

So the disc's level 3 is **not** only the through routes between the
outer border nodes of the group: with every crossing open, that search
drops 113 of the disc's own crossings and 29 % of its level 3. The rule
with the disc's slots fits only because it is circular (routes must cross
where the disc crosses). What else feeds the disc's level 3 is open
([XAC-ROUTING.md](XAC-ROUTING.md), "The group rule, checked"); at level 4
both variants miss about 55 of the disc's 335 pairs. Until that is
known, the disc's own choice stands wherever the road is still the
disc's road, and only changed roads are decided again. The original run
through this rule is unchanged, since none of its roads has changed.

A fault found on the way: `build()` reads every old border node's slots
again before the layout (the neighbours laid out earlier have moved) and
dropped the marks with them, so an old pair that gained a level got no
tail there and the road was cut at that edge (118 nodes at level 3, 128
at level 4 on the first build; `_with_marks`).

And a property of the disc met on the way: a slot need not have a twin.
163 old Czech border nodes have a level-3 slot on their level-1 tail but
no level-3 node of their own at the place (all with slots for levels 1 to
3; none at level 4): the slot leads from the tile's level 1 into the
neighbour's level 3, whose node there has a tail without a level-3 slot
back. Where the road of such a pair changed and both tiles now take it at
level 3, the node without a twin gets a level-3 node with a tail too, and
the pair its slots on both sides (5 places on the Czech build;
`build_group`, `tails`).

**On the image** (Dec 14, the build that becomes `czechia-osm` v8;
against the v7 build):

- 0 dead slots; level 1 identical to v7 link for link (2,527,102 links),
  so the class networks are the same.
- New crossings (1,396 places, 2,802 nodes), by the node's slots: levels
  1–4 86, 1–3 150, 1–2 1,632, level 1 only 934 (v7: all level 1 only). Of
  the 26 class-0 crossings 19 have every level and 7 levels 1–3; the six
  of the D11 at Hradec have every level.
- Old crossings: 100 places gained a level, among them the 8 of the D11
  at Hradec (levels 1–2 → 1–4) and the 12 of the D1 Vyškov–Hulín (1–3 →
  1–4); 33 lost one, nearly all a class-1 road's level-4 slot that the
  search does not keep on the original either. Old places on a main road
  with fewer levels than the original gives its class: 42 (v7: 65).
- The D11 from Praha has every tile edge at all four levels in both
  directions; the D1 has no hole at any level.
- Size and pieces of the long-distance levels (km of links, strongly
  connected pieces with the tiles joined at slotted pairs):

| | level 3 links | km | pieces | largest | level 4 links | km | pieces | largest |
|---|---|---|---|---|---|---|---|---|
| original | 8,494 | 14,696 | 22 | 98.2 % | 4,208 | 8,826 | 10 | 95.1 % |
| v7 | 11,490 | 20,525 | 2 | 99.7 % | 3,372 | 9,057 | 2 | 95.7 % |
| v8 | 12,104 | 21,554 | 2 | 99.7 % | 3,356 | 9,053 | 2 | 97.9 % |

  Level 2: 52,597 links (v7 46,503, the original 49,943), since the new
  border nodes are ways into their tiles now.

**The original software agrees** (emulator, [tools/README.md](../tools/README.md)):

| request | v7 | v8 |
|---|---|---|
| Praha → a town north of Hradec Králové | 146.6 km, through the city | 139.6 km, on the D11 (the original: 140.5 km on the old road) |
| Praha → Trutnov | 145.6 km over Jičín | 153.6 km, D11 for 113 km to its end, then road 37 |
| Brno → Ostrava | 173.3 km over Olomouc, as the original | 171.8 km, all on the D1 over Hulín and Přerov |
| home → Brno | 235 km over the D1 | the same route |

Seven more requests give v7's route link for link (Praha → České
Budějovice, Plzeň → Praha, Praha → Kolín, Kolín → Jihlava among them);
Mladá Boleslav → Slaný differs on its last 9 km.

**Still open.** 150 level-3 links end at an old crossing that has no
level-3 slot (157 on v7): dead ends of a tile's own level 3, as the
searches leave them. A road that reaches the country's border at a new
place still ends there. And the rule itself: what the disc's levels 3 and
4 hold beyond the through routes of the group.

## Which level the router takes in each tile (Dec 22)

The first route the software reports in the simulator ([tools/README.md](../tools/README.md))
still names links of levels 2 to 4, so the level of every tile it crossed can
be read from the block numbers (`ntg1/route_links.py` leaves these links
unresolved; `subset.tile_table` gives their tile and level). 119 routes on V19
and on two discs with Lithuania from OSM, 41 to 1,347 km:

- the tile of the start and the tile of the destination: **level 1**;
- their neighbours in `NACHBARN` of `ED722.xah`: **level 2**;
- every tile beyond: **level 3**, however long the route is.

All 50 routes on V19 and 113 of the 119 follow this to the tile. In the other
six the start lies at a tile's edge (Jurbarkas, or Vilnius where the split line
runs through the city): the tile beyond the edge is held at level 1 as well,
and its neighbours at level 2.

Vilnius to Klaipeda (307 km): `LT09` 1, `LT02` 2, `LT03` and `LT05` 3, `LT06`
and `LT0G` 2, `LT0J` 1. Klaipeda to Wien (1,346 km): level 3 in all 40 tiles
between the neighbours of the two ends. **Level 4 was never used**, so what it
holds matters less than level 3. Splitting a tile brings level 3 nearer: the
half of a neighbour that does not touch the start's tile is a tile beyond.

A model with this rule (the tiles at those levels, joined where a crossing
has the slot, the cost tables with the bend penalty, one-ways and forbidden
turns) gives the software's length within 3 km for 34 of 44 routes in
Lithuania; the others differ in the first streets of a city.

### Forbidden turns (Dec 22)

The searches that choose levels 2 to 4 did not know the forbidden turns, the
router does. On the first disc with Lithuania from OSM the software went from
Vilnius to Siauliai over 234 km in 171 minutes (V19: 213 km, 153 minutes). At
the junction of the Panevezys bypass (`LT0C`, level 2 on this route) the level
held the slip road from the south to the city and, for the way west, the
turn back at its end, which OSM forbids (`no_left_turn`); the loop slip roads
that lead west were not in the level. The software went on to the next
junction and came back, 22 km. Vilnius to Mazeikiai took the other motorway
for the same reason (339 instead of 294 km).

The searches now obey `graph.forbidden` (`higher_levels.banned_after`), and a
higher-level link does not run over a node where the turn along it is
forbidden (`kept_nodes`). V19's levels obey them as well: over 29 tiles the
rule finds 135,293 of the disc's 145,725 level-2 links with the forbidden
turns and 134,701 without, and no more links that the disc does not have.

### The crossings of levels 3 and 4 inside the group (Dec 22)

The question left open above ("Why not every old pair") was what the disc's
level 3 holds beyond the through routes of the group. Lithuania's 21 tiles
as the group, V19's own data, searched inside the level below:

| V19's level 3 (5,173 km) | chosen | in both | of V19 | of the choice |
|---|---|---|---|---|
| routes between the outer crossings (the rule so far) | 5,650 km | 4,379 km | 85 % | 77 % |
| between all crossings of the level, all classes | 6,634 km | 4,788 km | 93 % | 72 % |
| between all crossings, links of class 0 to 2 | 5,640 km | 4,762 km | 92 % | 84 % |

At level 4 the routes between all its crossings are the disc's level: 1,687 of
Lithuania's 1,688 km (1,633 by the rule so far), 8,683 of Czechia's 8,769 km
(7,718). So the crossings between the tiles of the group are ends of the
level's routes too, and level 3 is a net of main roads: 5,102 of its 5,173 km
are class 0 to 2.

`group_selection` keeps what it chose before and adds the routes of class 0 to
2 between all the crossings (`CROSSING_LEVELS`). Before, a country built alone
lost the crossings no route across it needs, a third of Lithuania's at level 3:
in `LT06` only the A1 was left (52 km of 183 km).

### A motorway to the border is two one-way roads (Dec 22)

Counted alone, 83 km of Lithuania's class-0 network and 10 % of its level 4 are
not connected: the carriageways of the A5 (motorway since 2025) between Kaunas
and the Polish border. That is no gap. Both carriageways have the disc's
border nodes at the border, and beyond it the road of the next tile joins
them: with the tiles of the neighbours joined, every class network and every
level of Lithuania is one piece again. V19 has the same at its motorways to a
border (Poland alone: 159 km of `PL05`'s level 4, 109 km of `PL04`'s). The
software drives the A5 both ways: Klaipeda to Suwalki 328 km and back 329 km,
Tallinn to Warszawa 1,010 km and back 1,011 km.
