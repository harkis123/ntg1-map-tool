# Writing XAC vector blocks

December 2, 2026. Code: `ntg1/xac_vector.py` (format, exact re-encoding,
layout), `ntg1/xac_tile.py` (a tile's blocks from a road graph), tests
`tests/test_xac_vector.py`. The routing records in the payloads come from
`ntg1/local_records.py` ([XAC-ROUTING.md](XAC-ROUTING.md)).

## Format, as far as a writer needs it

A `VEKTORBLOCK` payload (after the 20-byte frame):

| Bytes | Content |
|---|---|
| 0 | version 3 |
| 2 | horizontal scale (from the Y bounds, [VECTOR-METRICS](archive/VECTOR-METRICS.md)) |
| 4–19 | bounds: the union of the group boxes |
| 20–27 | origin for the node coordinates |
| 28, 30 | number of links (forward entries) and nodes |
| 32 | global block number (numbered through the disc, tile by tile, level 1 then 2…) |
| 34 | number of the tile's first block |
| 36–55 | the same in every block of a tile (tile number at 42); kept |

Then groups: `0xC000 | node count`, the section offset of the next group (0
for the last), and a box that covers the group's nodes **and the far ends
of their links** (true for every group checked). Node records follow, each
ending with a backlink word holding its own word address; a zero word pads
the block to 4 bytes. Word addresses count from the start of the framed
section, so a block is at most 32 KB.

A node record: two coordinate words relative to the origin (x + 16384,
y + 32768), or three with a `0x8000` prefix word (high bits of x and y and
the metadata counts); metadata words (extended nodes only); one entry per
link; an optional border tail (a zero word, then four (block number, node
offset) slots, one per routing level).

| Entry | Words |
|---|---|
| forward, at the link's from node | `0xC000 \| target node word`, then the payload |
| reverse, at the to node, same block | `0x4000 \| forward entry word` |
| reverse, other block | `0x8000 \| forward entry word`, block ordinal of the forward entry |

Payload, first word: bit 15 more words follow (set on all but the last
word); **bit 14 the target node is in another block and the next word is
its block ordinal** (this was called "local scalar word" before; it is set
exactly on the 187 cross-block links of Monaco); bits 13–12 which link ends
have routing records; bit 11 the attribute is shared with an earlier
forward entry of the block, bits 10–0 the distance in words; else bits 10–0
index the `ATTRIBUTE` dictionary. Then override, pair and list words as the
dictionary entry asks, then (levels 2–4) run length and cost, then the
routing records.

## What is checked

- `parse_block` / `encode_block`: **5,658 of 5,658 blocks** of every 20th
  tile (291 tiles, levels 1 and 2) re-encode byte for byte.
- `tile_graph` turns a tile into nodes and links with symbolic references
  (link ids instead of addresses, also inside payloads: shared attributes,
  cross-block words, record targets). `layout_blocks` assigns the addresses
  again: the same 5,658 blocks come out byte for byte, also with group
  boxes and block bounds computed by the rule above.
- `xac_tile.build_blocks` lays out a tile from a road graph: Hilbert-curve
  node order, cut into the tile's block count (block numbers run through
  the disc, so a replaced tile keeps its count) and groups of 64, compact
  coordinates where they fit, the attribute from the dictionary (with
  override words when there is no exact entry; entry 2047 takes any word),
  and the routing records of each link end. Monaco and Luxembourg `LU01`
  rebuilt this way read back with the normal readers: the same links with
  the same attribute words, all border nodes, and every routing record
  where the rules put it.

## References into a tile and the relayout test disc

Code: `ntg1/xac_refs.py` (one function per kind of reference),
`ntg1/xac_relayout.py` (relayout a tile and move every reference; read
everything back), tests `tests/test_xac_relayout.py`.

What points at a detailed tile's link and node addresses, found from the
formats and by scanning every member of the disc for Monaco's block numbers:

| Where | What | Change in size |
|---|---|---|
| tile `ZE-NAMEN` | street name → links: per block, name words followed by the links' byte offsets in ascending order | none (re-sorted) |
| tile `HAUSNUMMERN` | house-number group → links: (block, word) front-coded across the section (1-byte delta, 2-byte delta, 3-byte absolute) | grows where a delta no longer fits |
| tile `LOCAL POIS` | POI → link (block, byte offset; 1- or 2-byte offset) and extension lists | none while offsets fit their width |
| `_2` tile, `.v` units | higher-level link → anchors (block, orientation, word) | none: the continuation rule follows the order of entries inside a node, which the relayout keeps |
| neighbour tiles, all levels | border tail slot → our border node (global block number, byte offset) | none |
| `ED722_n.poi` | global POI → link (global block number, byte offset) | none |
| `ED722.xah` `XAC-STRUKTUR` | per tile: block-band byte offsets and the offsets and sizes of `ZE-NAMEN`, MMI, `HAUSNUMMERN`, `LOCAL POIS`, `RASTERINFOS` | rewritten |

Not found holding addresses: `RASTERINFOS` (the cells a tile owns), the LIT,
`ED722.ras`, `.ort`. Not proven for formats still opaque (`FE_MIX_INFO`,
the TMC tables `.tlt`): their counts of Monaco block numbers are at the
level of chance.

**Block numbers are global and nearly used up.** Each `XAC-STRUKTUR L1–L4`
row holds the tile's block count and first global block number (u16 at +16,
+18; MO00: 3 blocks from 40457 at level 1, 1 block at 40460 at level 2).
Numbering runs tile by tile, levels 1 to 4, with no gaps, and the disc uses
**64,729 of the 65,536** u16 numbers (level 1: 56,765 blocks, level 2: 3,121,
level 3: 2,772, level 4: 2,071). A tile can therefore only grow by shifting
the numbers of every later block wherever they are stored. Each tile's
levels are numbered together (LU01: level 1 blocks 40132–40135, level 2
40136, level 3 40137, level 4 40138), so the tile's own higher levels move
too. Holders found:

| Where | Field |
|---|---|
| every vector block (`_1`, `_2`, `.b`) | header +32 (own number), +34 (the tile's first block) |
| tile header (`XAC HEADER`) | u16 at framed +110: first block of this level |
| `ED722.xah` `XAC-STRUKTUR L1–L4` | +16 count, +18 first block |
| border tails, all tiles and levels | slot (global block number, byte offset) |
| `ED722_n.poi` | global POI → (global block number, byte offset) |

Not holders: the `_2` and `.v` references (`LAYER 1 VERWEISE`) use block
ordinals inside the tile (0–15 seen at level 3); the other `ED722.xah`
tables (`FE_MIX_INFO`, `VIA-LISTE`, `NACHBARN`, the group tables, `L4 LOAD
TABLE`) show no excess of block-number values at any level; the 11 TMC
`.tlt` tables show no excess of Luxembourg's numbers.

This matters for OSM, which is denser than NAVTEQ 2017: a Czech suburban
tile has 29,760 nodes on the disc and 34,254 from OSM without field tracks
(54,403 with them). A tile from OSM can need more blocks than the original,
and all of Europe would not fit the u16 numbering at all: a disc has to
leave out the countries the user does not select (M6b), and its blocks are
renumbered in any case.

**A tile that grows** (Dec 2; `xac_tile.build_blocks(spare=…)`,
`osm_xac.build(spare=…)`, `subset.builder(replaced=…, extra=…)`). The
numbering stays as the disc has it, without gaps and in tile order, so the
tile's extra blocks take their place right behind its own and every later
block of the disc moves up. Two steps:

1. `build` lays the tile out in as many blocks as its bands need (at
   `BLOCK_BYTES` a block). Extra blocks get numbers no tile uses
   (`subset.spare_blocks`: from the disc's total up to 0xFFFE; 0xFFFF means
   "no block" in 2-byte global POI references). The neighbours' border
   slots and the global POIs already name them. The result is in the disc's
   old numbering plus those out-of-sequence numbers
   (`report["blocks_added"]`); it is not a valid disc yet.
2. `subset.builder(disc, regions, replaced=members, extra={(tile, 1):
   numbers})` renumbers: the same pass as for a region subset, with the
   added blocks counted in their tile. It rewrites the block headers, tile
   headers, layer rows, border slots and global POI references of the whole
   disc and the block total. Members that come out as they are on the disc
   are left alone (all tiles before the grown one whose border slots don't
   reach behind it).

Limits. A tile takes at most `MAX_TILE_BLOCKS` = 34 blocks, the largest
tile of the disc (`SP4Y`); the format would allow 64 (block lists step by
6 bits; house numbers and POIs name the block in a byte). The unmodified
disc has 806 spare numbers; a subset has as many as it leaves out. Levels
2–4 keep their one block each (a level-2 tile with more blocks than the
original is not supported yet).

Checked: Monaco built with 12 KB blocks (5 or 6 blocks for 3; test
`test_monaco_with_more_blocks`), the three Luxembourg tiles (9 extra
blocks, "Several tiles" below) and the Czech suburban tile with service
roads (driveways, car parks) but no field tracks: 34,607 nodes, 37,967
links, 21 blocks for 17 (blocks of up to 29.5 KB), levels 2–4 with 733,
267 and 187 links. With field tracks too it takes about 33 blocks (54,000
nodes), just inside the limit. Read back on the built image (21-block
tile, 64,733 blocks on the disc): 5,535 members are the original with the
block numbers moved (each one equals the original again after the inverse
map) and 395 are untouched; the tile's rows read 21 blocks, with its
levels 2–4 and the next tile right behind; every path of levels 2–4
expands; all 5,698 border slots of the tile and its seven neighbours name
a node at the same place; every POI, house-number row and global POI is on
a link; software and GPS archives unchanged. Not tested on the unit.

**Counters the generator has to keep** (found Dec 2). The tile header
mirrors its sections' counters: +140, +144, +148 are the framed +36 words
of `ZF-NAMEN`, `ZE-NAMEN` and `HAUSNUMMERN`, +152 the POI count. `XACDB
HEADER` in `ED722.xah` holds the largest of these on the disc (6,385 ZF
names, 13,411 street names, 28,198 POIs in one tile; table in
[FORMAT.md](FORMAT.md)), most likely to size the unit's buffers. `build`
now mirrors +148 as well (it kept the original's value while adding house
numbers; discs built before that, such as `monaco-osm-routing-v5`, have
the mismatch) and raises a maximum when the new tile exceeds it.

**Block bands** (Dec 2; what the unit does with them comes from the
archived firmware runs, what they hold from the disc). The tile header
stores six block boundaries as byte offsets from the first vector block:
`c0`–`c3` at 124–136 and `s0`, `s1` at 164 and 168, always
`0 ≤ s0 ≤ c0 ≤ c1 ≤ s1 ≤ c2 ≤ c3 ≤ block count`. The tile's `XAC-STRUKTUR`
row repeats them (+4…+16, +68, +72). They cut the blocks into seven bands,
and each band starts a new block:

| Band | Blocks | Holds |
|---|---|---|
| 1 | 0 … `s0` | the level-4 network and the nodes one link away from it |
| 2 | `s0` … `c0` | the rest of the level-3 network, with its neighbours |
| 3 | `c0` … `c1` | the rest of the level-2 network, with its neighbours |
| 4, 5, 6 | `c1` … `s1` … `c2` … `c3` | the middle: local roads near those networks |
| 7 | `c3` … end | every other local road |

Checked on 12 tiles (`MO00`, `LU00`–`LU02`, `AN00`, `LI00`, `CZ00`, a Czech
suburban tile, `FRDX`, `GR0V`, `NL01`, `DE17`):
- Every detailed link under a level-4 path is in band 1, every level-3 one
  in bands 1–2 and every level-2 one in bands 1–3.
- Beyond the networks, these bands hold only nodes one link away (two
  links for a handful).
- In some tiles (`NL01`, `CZ00`) part of the level-3 network sits in band 1
  and band 2 is empty.
- Over the 2,880 tiles with roads, band 4 exists almost only where band 1
  does, 5 where 2 does and 6 where 3 does: each network has its own part
  of the middle.

**What the unit reads.** Only `c1` and `c3`: the `ED722.xah` reader copies
row +8 and +16 and skips +4, +12, +68 and +72
([REA-XAH-BASE-STRUCTURE](archive/REA-XAH-BASE-STRUCTURE.md),
[GENERATED-VECTOR-LOADING-METADATA](archive/GENERATED-VECTOR-LOADING-METADATA.md)).
Along a route corridor it keeps only part of a detailed tile in memory
([REA-CORRIDOR-COMPACTION](archive/REA-CORRIDOR-COMPACTION.md)), by mode:

| Mode | Kept |
|---|---|
| 1 | blocks before `c1` that the path's anchors or class-01 list name |
| 2 | all blocks before `c1` |
| 3 | all blocks before `c1`, and blocks before `c3` that a list names (class 10 included) |
| 4 | all blocks before `c3` |

The lists are the block lists after each path in `LAYER 1 VERWEISE`. The
disc agrees: in the 12 tiles, anchors and class-01 lists only name blocks
before `c1`, class-10 lists only blocks before `c3`, and nothing names the
last band. So a generator must put every link of the higher networks and
the side roads of their junctions before `c1` (guidance needs the side
roads). The middle band is a choice of which local roads stay loaded along
a route.

**What the generator does** (`osm_xac.block_bands`, `xac_tile.build_blocks`):
- Bands 1–3: the level-4, level-3 and level-2 networks it generates, each
  with the nodes one link away.
- Middle: nodes with a road of class 3 or better within 8 links of the
  first bands, and their neighbours. On the disc 99 % of such nodes are in
  the middle band, but the disc's middle band is about five times larger;
  its rule was not found (class, link distance and node degree were tried).
- Class 01 lists the first-band blocks of the path's nodes and of the
  nodes one link away; class 10 the other blocks before `c3` within about
  1 km of the path.
- Each band gets the blocks its size needs; spare blocks go to the fullest
  bands. The tile keeps its block count.

Not known: the rule of the disc's middle band, why level-3 roads are
sometimes in band 1, and whether anything reads `c0`, `c2`, `s0` or `s1`.

**Levels 3 and 4** (`osm_xac.build`). A tile has one unit per level in its
region's `ED722_n_3.b` / `_4.b` (a `SMART XAC HEADER`, the vector block and
`ZF-NAMEN`) and `.v` (the header and `LAYER 1 VERWEISE`, which names
detailed links); `ED722_4.b` holds a second copy of every level-4 block.
The container directory (`VERYSMART XAC HD`: tile, offset, sizes) gives
the place of each unit. The `XAC-STRUKTUR L3`/`L4` row gives the bounding
box and the sizes, with offsets as if the unit were a member of its own
(header 196, names, blocks, references). The generator builds both units
like level 2:
- the through routes between the border nodes that have a slot for the
  level, searched inside the level below so the levels stay nested
  (level 4 without the alternatives for route options);
- the merged runs as links, with the old border tails by coordinates;
- references and block lists as at level 2.
It then replaces the units in the three containers (later units move, the
directory follows), updates the rows, and moves the level-3 and level-4
border slots of the neighbours. The selection inside one tile keeps more
than the disc's group-wide one (suburban tile: 176 and 109 links against
88 and 70), which costs space but loses no route.

**Relayout test** (`relayout_within_blocks`): each block keeps its nodes,
its group sizes and its byte size; the nodes after the first group of each
block are put in reverse order (the first group keeps its place, because
one-byte POI offsets point into it); attribute sharing is chosen again
(nearest earlier identical record within 0x7FF words, the disc's rule in
99.6 % of cases) and topped up with explicit records to the old size. For
Monaco every reference resolves to the same road, node and coordinates
before and after, on the built image too; the tile grows by 36 bytes
(house-number deltas). House-number alias records (`00 nn`) are copied
unchanged; before Dec 2 evening the remap rewrote them as references, which
pointed them at the wrong street (fixed in `relayout-monaco-v2`). Test disc `relayout-monaco`
([HARDWARE-TESTS.md](HARDWARE-TESTS.md)).

## A tile from OpenStreetMap (test disc `monaco-osm-routing`)

Code: `ntg1/osm_tile.py` (road graph), `ntg1/osm_xac.py` (the whole tile),
reference rebuilders in `ntg1/xac_refs.py`, tests `tests/test_osm_xac.py`.

1. **Roads.** OSM ways of vehicle road types plus pedestrian streets
   (footways, paths and steps are left out, as NAVTEQ mostly did; with them
   Monaco would need three times the space). Shapes are simplified to 2 m;
   every remaining shape point becomes a node, as on the disc.
2. **Area.** A point belongs to the tile when the nearest old road is one
   of the tile's rather than a neighbour's (`osm_xac.tile_sides`: the old
   nodes and points every 40 units along the old links), which follows the
   old tile boundary (the OSM country boundary does not: only 4 of 53
   border nodes lay on it). It is an estimate; with the nodes alone, as
   until Dec 2 night, it sat up to a few hundred metres off between sparse
   nodes (a motorway). Two tiles' areas have to be each other's reverse (a
   place in one of them and not in the other), which takes two things
   (Dec 4 night):
   - the neighbours are all detailed tiles whose boxes come within 3,000
     units of the tile's, not only those it shares a border node with.
     `CZ18` and `CZ1B` lie side by side along a military area with no old
     road between them: each took the other's roads for its own, and 655
     road nodes of a 12 × 10 km area were built into both;
   - a point that the tile and a neighbour both have is left out, as the
     border nodes are (the disc has other nodes of two tiles at one place).
     Counted for both, it made each tile claim the roads around it.
3. **Border nodes** (rewritten Dec 2 night, `osm_tile._border_splits`).
   Each old border node looks for the road through it: the nearest OSM way
   within 25 m that runs into the tile as the old road did (the direction
   of the old link at the border node, read 30 m along; the two have to
   agree to cos 0.7). That road is **cut exactly at the border node**, and
   its nodes near it take their side from it instead of from the estimate
   (at least the first node each way, then up to 150 m or the first
   junction, going on where two OSM ways meet end to end). The border node
   keeps its tail, so the neighbours still connect.
   - Only border nodes that have a partner count (Dec 4 night,
     `old_border_nodes`). A node whose tail names no node at any level is
     the end of an old road where the disc has nothing beyond it: 451 of
     the 7,850 border nodes of Czechia's tiles, none in Luxembourg's, all
     with one link. Taken as a crossing, such a node cut today's road, in
     the middle of a tile too (an expressway that ended there in the old
     data). They are left out of the new tile: no tile points at them.
   - Along one road the tile's side changes at every border node. A border
     node whose next neighbour on the road, within 300 m, has the tile on
     the same side does not take that road and looks further. On the D4
     south of Praha two old crossings 122 m apart both took the same
     carriageway; the second one's own road was 1 m away (the other
     carriageway, at a junction on the tile edge).
   - Where the roads of two border nodes meet, a node takes its side from
     the border node nearer along the road (the first node each way before
     any other). The tile across has the same border nodes with the sides
     reversed and so gives the node the other side. Before, "mine" won in
     both tiles and both kept the node. This holds for border nodes whose
     partner is in a tile built together with this one (`shared`). The
     partner of any other border node stays on its road as the disc has
     it, so the first node on the tile's side of such a node is the tile's
     whatever another border node says (a crossing from `LU00` into
     Belgium lost its road without this).
   - A border node on a way the selection leaves out (a field track that
     the old disc has as a road) takes that way in, with the left-out ways
     that lead from it to the nearest road. The same for a border node
     whose piece of the network is cut off from the main part: the shortest
     chain of left-out ways that joins them is taken in
     (`_ways_to_main_part`). The old disc has roads there, and a crossing
     that leads nowhere is of no use to the neighbour.
   - A road that leaves the area where there is no border node is cut at
     the estimate (a cut within 25 m of a border node still unmatched ends
     on it). Where the forced sides contradict the estimate, the cut is the
     middle of the piece, so two tiles built together find the same point.
   - A border node no road reaches is joined to the nearest new node within
     60 m (a connector with the old link's attributes), else kept on its
     own.

   Until this rewrite only the cut-and-snap step existed. It joined 34 of
   the 120 border nodes of a Czech suburban tile and left 61 without any
   road, two motorway and three primary crossings among them: the tile
   read back clean, because every reference resolved, but routes could not
   leave it there. Now 114 join a road, 2 hang on a connector and 4 stand
   alone (none of them on a road OSM has). `report["border_joined"]` gives
   these counts for every build, and `osm_xac.check_borders` reads them
   back from a built tile (the original tile: no border node without a
   link).
4. **Attributes.** The disc link under an OSM piece is inherited (word,
   pair and road-number list), with OSM's explicit `oneway` and `maxspeed`
   applied. A piece without a disc link, on an OSM way that has one
   elsewhere, takes the attributes of the nearest matched piece along the
   way; only the rest get template words learned from the tile's own
   matched links ([ATTRIBUTES.md](ATTRIBUTES.md)). (Until Dec 2 night
   every unmatched piece got the template: the road class then changed
   back and forth along one road, 88 of 97 class changes in the level-2
   network of `LU01`, each of which ends a long-distance link.)
5. **Blocks.** The tile keeps its block count, or takes more when the
   data needs them ("A tile that grows"); the nodes go into the block
   bands described above ("Block bands"), the higher networks first;
   routing records come from `local_records`.
6. **Level 2.** The transit network between the level-2 border nodes
   (`higher_levels`), merged runs as level-2 links (word: the first link's,
   bits 14 and 11 set, 12, 16, 17, 29, 30 cleared, speed of the mean speed;
   run length and cost as the two extra words), routing records by the
   level-1 rules over the level-2 links ([XAC-ROUTING.md](XAC-ROUTING.md)),
   `LAYER 1 VERWEISE` with anchors where the continuation rule does not
   follow the run, block lists as in "Block bands". All old level-2 border
   nodes stay. Levels 3 and 4 are built the same way where the tile has
   them ("Levels 3 and 4" above).
7. **References.** Street names: inherited from the disc link, else the
   disc name with the same text, else a **new name** appended to the
   tile's name table (`ntg1/street_names.py`, below). House
   numbers: each group moves to the new links on its old link that carry
   the street, else the nearest new link that carries it; where that link
   runs the other way, left and right are exchanged and each range reversed.
   A street with no road of its own (steps, footpaths) puts its numbers on
   the nearest road, which then carries its name too. Then the OSM numbers
   the street does not have yet are added (below). POIs: the nearest new
   link on the old one, else the nearest link; the POI table is then
   written again, with its search trees under the places' new name IDs
   ("The POI table" below). Neighbours' border slots, global POIs and the
   `ED722.xah` rows (tile row, level-1 and level-2 rows) follow.

Monaco from OSM 2026: 2,460 nodes, 2,694 links (1,695 inherited from the
disc), 1,955 named (55 new names), 237 level-2 links (the original: 289);
blocks of 23.5, 3.1 and 15.6 KB. Of the 53 border nodes 49 are on a road,
3 hang on a connector and 1 stands alone; 38 are in the main connected
part of the tile (the original: 47; the missing ones are joined by
footways and steps, which the rule leaves out). Read back with the normal
readers: no decoder notes, every POI and house number on a link, every
level-2 path expands to its run and ends at its link's nodes, every
neighbour border slot (53 at level 1, 50 at level 2) and global POI
resolves to a node or link at the same place.

A Czech suburban tile from OSM 2026 (17 blocks, with levels 3 and 4;
service roads, tracks and pedestrian streets left out, 89 of them taken
in again for the border nodes): 25,092 nodes and 27,437 links (21,348
inherited), 160 new names, 683, 252 and 181 links at levels 2, 3 and 4
(the original: 757, 88 and 70; levels 3 and 4 of a single tile are chosen
inside the tile and come out larger, see "Several tiles" below). The
level-2 network has the original's mix of road classes. The bands take 3,
1, 4, 1 and 8 blocks of up to 27 KB (the original fills its 17 blocks with
29,760 nodes). 114 of 120 border nodes are on a road and 96 in the main
connected part (the original: 95). Read back from the built image
(`osm_xac.check_levels`, `subset.check`, `xac_relayout.resolved`): no
decoder notes; every path of levels 2–4 expands to its run inside the
first bands; all 5,698 border slots of the tile and its seven neighbours,
at all four levels, name a node at the same place; every POI, house-number
row and global POI is on a link. Luxembourg `LU01` alone (opt-in test,
`NTG1_SLOW_TESTS=1`) builds the same way with shapes simplified to 5 m.

## Several tiles: a country (test disc `luxembourg-osm-routing`)

Code: `osm_xac.build_group`, `group_selection`, `set_border_slots`.
Luxembourg's three tiles (`LU00`, `LU01`, `LU02`) are one group of the
disc's level-3/4 hierarchy (`L3 GRUPPEN`, region 3), so it is the smallest
whole country that exercises everything. `build_group` also reports the
roads it built (`report[tile]["roads"]`) and the tiles' areas
(`report["sides"]`); the map and destination entry of the country are made
from them (test disc `luxembourg-osm`: [GDB-LIT.md](GDB-LIT.md) "A country's
roads", [LIT.md](LIT.md) "A country in many blocks").

- **Order.** The tile areas and road graphs come from the original disc for
  all tiles first; then each tile is built against the result so far
  (`xac_relayout.overlay`), so the tiles name each other's new border node
  addresses, level by level. One renumbering at the end places the extra
  blocks of all tiles ("A tile that grows").
- **New border nodes.** Where a road crosses between two of the tiles at a
  place without a border node, both tiles cut it at the same point (the
  same search from the same end of the same piece) and the two ends become
  a border node pair: degree 1, a 9-word tail with the level-1 slot and,
  since Dec 14, a slot for every higher level whose network takes the road
  on both sides (level 2: the node is a border node of its tile's search;
  levels 3 and 4: the pair is one place in the search over the tiles;
  [LONG-ROUTES.md](LONG-ROUTES.md), "A road that crosses a tile edge at a
  new place"). An old pair whose road has changed gains levels the same
  way. The slots are filled when both tiles are laid out. Towards tiles outside the group
  only the original border nodes are used. Luxembourg without service
  roads and tracks: 2 new pairs (almost every crossing has an old border
  node once those are matched properly).
  The two tiles do not always cut at the same point. Each simplifies the
  road with its own neighbours and may take a road's side from a border
  node, so the ends can lie apart on the same OSM way, or on two ways that
  meet at an OSM node. Czechia had 1,166 exact pairs and 1,519 open ends,
  among them motorway D35 between `CZ15` and `CZ1D` (one carriageway cut
  1 m apart, the other 53 m). `_pair_ends` now also pairs such ends, the
  nearest first, up to `PAIR_M` (150 m). The end in the later tile moves
  to the other's place (`_Cuts.moved`, part of the input's cache name).
  Czechia: 129 more pairs at first, 159 with the edge decided for both
  tiles (`report["new_border_pairs_apart"]`).
- **One edge for two tiles** (Dec 4 night, `_agree`). An old border node
  and its partner in the next tile are at one place, and a route crosses
  from the road of the one to the road of the other. Each tile used to
  choose that road on its own. Of Czechia's 3,339 pairs between two
  rebuilt tiles, 137 came out on different roads or on a road in one tile
  only: the D4 motorway in one tile and its slip road in the other, with
  the second tile's motorway ending at the edge. Now the pair is decided
  once:
  1. each tile's graph reports, per border node, the roads it could take
     and the one it took (`OsmTileGraph.border_roads`, `border_on`: way,
     direction, the road's next OSM node on the tile's side and beyond);
  2. `_agree` compares the two tiles of every shared pair. One road
     through the place (the same piece of one way in opposite directions,
     or two ways that go on into each other at an OSM node, each tile with
     its own): kept. Else the road of one of them: the one the other tile
     can take too, else the nearer, else the only one. The piece of the
     road is decided with it (a place at a bend is as near to two);
  3. tiles whose own choice was another are built again with the decided
     roads given (`agreed`; the graph takes them whatever the old road's
     direction says there) and compared again, up to five rounds. A tile
     may not be able to take the decided road: its next node there belongs
     to the other tile through another border node (two old crossings at
     one junction). Then that road is out and the other tile's own choice
     is tried: at a junction on the `LU00`/`LU01` edge the nearer road
     was `LU00`'s secondary road, which `LU01` could not take, while
     `LU00` can take `LU01`'s road as a few metres up to the junction it
     has. With no road left, both tiles leave the pair off the roads; on
     one side only it would cut that tile's road for nothing.
     A way that the road selection leaves out can be agreed too (a track
     the old disc has as a road): the tile takes it in with the ways that
     join it to its roads, as it does for its own border nodes.
  A doubled pair (two nodes of each tile at one place, on Wilsonova in
  Praha) is matched the way round in which more of them lie on one road.
  Czechia after it (`report["border_agreement"]`, image v4): 3,197 of
  3,341 pairs on one road, 144 on none (8 of them by decision), none on a
  road in one tile only; 55 of the 66 tiles built a second time, which
  costs minutes (graphs only). (With the second-choice rule, added after
  v4 on Luxembourg, the same graphs give 3,199 on one road, 6 off by
  decision and 1,402 new pairs; the main roads are the same. Image v5 is
  built with it.) No road node is in two tiles (688 before, with the area
  fixes of recipe step 2), and no main road ends at an edge with a Czech
  road across it (22 before). Of the 782 road ends left, 596 face a tile
  outside the country or nothing, 19 lie inside the tile's own area, 160
  are tracks and service roads that only one tile took in for a border
  node, and 7 are other minor roads towards a Czech tile.
  What cannot be joined: a road that runs on past the other tile's end.
  The original's border nodes all have one link (899 of 899 in eight
  tiles), so a crossing cannot sit in the middle of a road; the decisions
  above keep that from happening.
- **Levels 3 and 4 over the group.** The disc chooses these levels over the
  group, not per tile ([XAC-ROUTING.md](XAC-ROUTING.md)). `group_selection`
  joins the tiles at the border nodes they share at the level and keeps
  the links on best routes between the group's outer border nodes of that
  level; each tile then merges its part into runs. Checked on the original
  Luxembourg tiles (search inside the disc's own level below):

  | Level 3 | On the disc | Per tile | In both | Over the group | In both |
  |---|---:|---:|---:|---:|---:|
  | `LU00` | 9,625 | 12,586 | 9,402 | 11,133 | 9,352 |
  | `LU01` | 1,009 | 1,310 | 999 | 1,000 | 999 |
  | `LU02` | 5,871 | 6,940 | 5,695 | 6,372 | 5,557 |

  (detailed links covered). Level 4 inside the disc's level 3: `LU00`
  9,241 of 9,625, `LU01` 1,003 of 1,009, `LU02` 4,392 against 5,087. The
  group rule is the better one and exact for `LU01`; the excess in the
  two large tiles is not explained yet.
- **A level-2 tile with several blocks** (`LU00` has 2): `level2_tile`
  cuts the curve order into as many blocks as the old tile has, or more
  from the spare numbers. Levels 3 and 4 have one block each on the whole
  disc and keep it (a level-3 network that does not fit 32 KB is an
  error; `LU00` needed the group rule and consistent road classes to fit).

Result (OSM 2026, without service roads, tracks and pedestrian streets,
shapes simplified to 3 m: at 2 m `LU00` needs 36 blocks, more than any
tile of the disc has):

| Tile | Nodes (disc) | Blocks (disc) | Level 2 | Level 3 | Level 4 | Border nodes on a road |
|---|---:|---:|---:|---:|---:|---:|
| `LU00` | 53,582 (52,895) | 32 (29) | 2,072 (1,795) | 1,381 (844) | 1,236 (844) | 180 of 181 |
| `LU01` | 5,566 (4,731) | 6 (4) | 238 (248) | 117 (72) | 117 (72) | 39 of 39 |
| `LU02` | 33,567 (32,736) | 23 (20) | 1,976 (1,688) | 1,109 (673) | 717 (560) | 87 of 87 |

`LU02`'s level-2 tile takes a second block. Read back from the built
image (64,738 blocks): 2,469 members are the original with the block
numbers moved and 3,453 untouched (the country sits late in the
numbering); every path of levels 2–4 of the three tiles expands to its
run; all 9,641 border slots of the three tiles and their seven neighbours
in Belgium, Germany and France name a node at the same place, the two new
pairs included; every POI, house-number row and global POI is on a link;
as many border nodes are in the main connected part of each tile as on
the original (167, 35 and 84; the original: 166, 35 and 82); software and
GPS archives, the GDB and the LIT unchanged. The reader's note about
house-number records it does not decode names alias records with a long
distance, which the original `LU00` has too. Not tested on the unit.

Built again on Dec 5 with the shared edges decided for both tiles ("One
edge for two tiles" above; image `test-luxembourg-osm-routing-v4.iso`):
`LU00` 31, `LU01` 5 and `LU02` 23 blocks, three new pairs, 89 shared old
pairs all settled, the same border nodes on a road as in the table (180 of
181, 39 of 39, 87 of 87). Read back the same way: 2,502 changed members,
648,310 border slots of 1,230 tiles at the same place, no errors.

The higher levels hold about 1.5 times the original's links. Part is the
group rule's excess, part the denser OSM geometry; the long-distance
searches should behave the same with more links, only slower. It is the
first thing to look at if the unit is slow or short of memory on this
disc.

**New street names** (`ntg1/street_names.py`, `ntg1/name_order.py`).
`ZE-NAMEN` holds the names front-coded in the firmware's collation order,
read by ID through one anchor per 16 names (8-byte folded key and stream
offset; the first name of a block reuses nothing). The search trees of
`ZE-NAMEN-MMI` lead a typed prefix to a 16-name block, and the firmware
scans forward from there, so a name that search should find has to be
**sorted in**, and every name ID behind it changes. New names get the disc
spelling (upper case, no accents, street type after a comma; in Lithuania
the type written out behind the name: `VILNIAUS GATVE`,
`KRANTO 3-IOJI GATVE`, `ntg1/lithuanian.py`), the tile's
own 250 tokens, and the catalog row of the nearest old street. Then all
names are sorted and every holder of a name ID is renumbered:

| Where | What |
|---|---|
| `ZE-NAMEN` | the order; tags (a place name's next variant, 2 bytes after the text); links per name |
| `ZE-NAMEN-MMI` | parent per name (3 bytes: low 18 the parent, upper 6 bits kept but for the two of a street, below); one tree per (group, root name), generated (`street_search_writer`); auxiliary rows (name, offset) and values ((0x8000 + tile number) << 16 + name ID: the same street here or in a neighbour) |
| `HAUSNUMMERN` | record *i* is name *i*; alias records `00 nn` recomputed |
| `LOCAL POIS` | each POI's city name ID (1 or 2 bytes); the place name ID of each search tree (`FBB1`) |
| neighbour `ZE-NAMEN-MMI` | auxiliary values with our tile number (Monaco: 30 in `FR9E`) |

Found by reading the formats and scanning the disc for Monaco's
`0x8751xxxx` IDs: only `FR9E`'s MMI holds them (the other hits are chance,
against a neighbouring control prefix). **The POI search trees were missed
until Dec 3**: each tree in `LOCAL POIS` starts with the name ID of its
place, and every tile built from OSM before that kept the old IDs there, so
after new street names were sorted in, the trees stood under wrong names
(Luxembourg `LU01`: 16 of 17 POI towns without a tree; Monaco v7: the two
trees under `LAURIERS, RUE DES` and `LHIRONDELLE, QUAI DE`). A lookup of a
POI by name within a town finds nothing in those tiles; whether the unit
uses these trees is not established (destination entry lists POIs from the
LIT). The test images with a tile from OSM were built again on Dec 3
(`monaco-osm-routing` v8, `luxembourg-osm-routing` v2, `luxembourg-split`
v2 and the home discs); each differs from its predecessor only in the POI
tables of the rebuilt tiles, and every POI is reached in the trees of its
town again. Older images have the fault
([HARDWARE-TESTS.md](HARDWARE-TESTS.md)). The section is now written again
with every build (`ntg1/poi_table.py`, below). The LIT names towns by global u32
IDs and global POIs carry city ID 3, so neither changes. The global place
index (`ED722_n.ort`, `ORTSNAMEN`) names a place by its own global ID and
lists the **tile numbers** where it has streets in the trailer (every
`MONACO` record: 1873 = `0x751`), not tile name IDs, so it does not change
either; it has to change only when tiles are added or left out (M6b). The
`.plz` postcode indexes are empty on this disc (16 identical 104-byte
members).

Checks: the four tiles tried (Vatican, Monaco, Luxembourg, Nice) are in
exactly this order; re-encoding them gives the same texts, tags, trailers,
rows, anchor keys and even the vendor's reuse counts; the parent table
regenerates byte for byte. The vendor's trees are about half the size of
the generated ones, but both lead every prefix of every eligible name to a
block at or before its first match (2,985 to 75,508 prefixes per tile, no
failure), with the firmware's traversal (docs/archive/REA-FBB-TRAVERSAL.md).

**Which record a road gets** (`ntg1/street_records.py`, Dec 22). A street's
record is a text and a place (its parent in `ZE-NAMEN-MMI`: a village or
district, class 9, or a town, class 8), so one name has a record for each
place that has a street of it: V19's 21 Lithuanian tiles hold 19,436
street records for 7,934 texts, up to 30 of one text in a tile, and no two
with the same text and place. Until Dec 22 every new road of a name got the
first record of its text, and all new streets of one name in a tile one new
record: the Liepų gatvė of another village, with that village's numbers. A
road on a link of the disc still keeps the link's names; for the others:

1. Roads of one name within 300 m of each other are one street, as in
   destination entry. (90 % of V19's Lithuanian records have no wider gap
   between their links; of two streets of one name in a tile that do not
   touch, 95 % are farther apart.)
2. Its place is that of the nearest street of the disc, by the length of
   the street's roads; beyond 200 m from a village's streets it is the town
   above the village. (The nearest street's village is a street's own in
   6,397 of 7,502 cases up to 200 m, in 52 of 301 beyond.)
   In Lithuania the town that most of the street's houses name
   (`addr:city`) goes before that, if the tile has a place of that name with
   a street within 6 km (99.9 % of V19's streets have another one of their
   place that near). Destination entry puts the street into that settlement
   (`lit_places`), and on V19 the place of a street's record is the
   locality, or without one the commune, that destination entry has the
   street in: 26,493 of 27,148. It is not what V19 would have said: of its
   own streets in five tiles the nearest street's place is right for 94 %,
   the town of the houses for 90 %, as V19 has the streets of many a village
   under the town above it. A city's districts are villages (class 9) to the
   disc and have its streets, where the addresses name the city; so a
   place on whose streets most houses name the town above it counts as that
   town. In the other countries destination entry goes by the streets around
   too, and `addr:city` may be something else than the disc's places:
   Denmark's is the postal district (right for 64 % of the disc's own
   streets in `DM06`, the nearest street's place for 96 %).
3. A record of its name with a link within 300 m is the street's own: that
   of its place, else the nearest. Else it gets the one of its name and
   place, or a new one. But not if that has a street already with a **house
   number in common**: the unit takes the first group of a record that has
   the number ([archive/REA-HOUSE-POSITION.md](archive/REA-HOUSE-POSITION.md)),
   so it would show house 5 of one village for that of the other. Then the
   street gets a new record of the nearest place without a street of the
   name. The streets whose houses name the place choose before those guessed
   to be there, and of these the one with more houses. (V19 itself has 1 %
   of its 261,382 numbers at two spots of a record more than 300 m apart:
   some of its records hold the streets of several villages, which stay.)
   The records are numbered with 15 bits in the links per name: 32,768 a
   tile (the most on the disc: 13,411).
4. In Lithuania, where names compare word for word, a road on a link of the
   disc gets the street OSM has there as well when the link's streets all
   have another name (in `LT03`, `LT08` and `LT09` 2,982 of 28,042 links:
   streets renamed since 2017, initials written out or not). Destination
   entry has that street by its OSM name and keeps the disc's; so the tile
   has both. Two names on a link are the disc's practice too.
5. In Lithuania a road without a name (motorways and trunk roads apart)
   that is the nearest road, within 300 m, of a house with a village and
   no street (`addr:place`) takes the village's name
   (`street_records.village_roads`), so that the house's number has a
   road: the disc names the roads of such villages after them as well
   (`TREIGIU KAIMAS`), a few of them. In `LT05`, `LT08` and `LT09` 94 % of
   the houses with a place and no street stand beside such a road.
   So does the road beside a house whose street has no road within 300 m
   (`street_records.roads_by_houses`), also a road with a name of its own, which
   then has both: new quarters whose streets are only `highway=proposed`, and
   farms on a drive of their own; 47,000 of Lithuania's 1,085,000 addresses. At
   most three names a road; on V19 a link has up to ten.
6. Records of one name whose roads meet are pieces of one street and name
   each other in the auxiliary table, as on the disc (3,767 of 3,777
   records in Lithuania); not where a street has a piece in another tile
   already, whose row would not name the new piece.

**What a street's record says of itself** (Dec 22,
`name_order.with_street_bits`). Two of the six bits above the parent of a
street, 0 for the other four:

- **Bit 22: the tile has house numbers for the street**, a record of its own
  in `HAUSNUMMERN` or an alias. So for each of the 10,092,588 streets of
  V19's 2,779 tiles with house numbers, and never set in the 64 without; so
  too in V16's Lithuania.
- **Bit 23: its roads meet a road of another name.** 99.7 % of the streets of
  Lithuania, Latvia and Czechia; 889 of Luxembourg's 9,076 lack it, 629 of
  them of class `010B`, the names in Luxembourgish.

A row of the auxiliary table has the union of the bits of all its pieces.
What the firmware does with them is not known. Until Dec 22 an old street
kept its bits and a new one had those of its neighbour: in the first
Lithuania from OSM 2,724 streets had numbers without the bit and 940 the bit
without numbers. They are written from the tile's content now; an old street
keeps bit 23 and gets it when it meets a street it did not meet on the disc.

**The parts of one street.** Roads of a name that lie farther than 300 m
apart are parts of one street, up to 6 km from each other, when their houses
name one town and have no number in common (`Records.of_one_town`): the farms
of a village without street names, a street that goes on behind a field.
Destination entry has one street of a name in a settlement, with all its
numbers, and the unit looks for the number in the record beside that street;
in Lithuania 14,000 addresses had it in the record of another part.
And the reverse (`Records.crowded`): V19 has the streets of a name in several
villages of a commune in one record here and there. Where two parts of such a
record have a house number in common, the one with fewer houses leaves it, for
a record of its own or for that of the street it goes on as, and takes the
disc's numbers on its links along; 4,000 addresses led to the other village.

**House numbers from OSM** (`ntg1/osm_house_numbers.py`). A record per
street holds groups: a flags byte (low nibble the left side, high
nibble the right, of the link's stored direction), the numbers, and a chain
of link references ([archive/HOUSE-NUMBERS.md](archive/HOUSE-NUMBERS.md)).
Address points (`addr:housenumber` with `addr:street`, on nodes and
buildings; the leading digits, as the disc stores no letter suffixes) go to
the nearest link that has a street of that name, whichever of its records,
within 300 m (80 m until Dec 22; destination entry takes them as far, and
the disc has them as far: one number in nine is for a house more than 80 m
from its link), on its left or right; a record with streets in two places has
the numbers of both. Of the links of the street within 25 m of the nearest,
the one whose middle is nearest to the house takes the number (of the houses 5
and 5A the plain 5 decides), because the
unit shows a house at the middle of the first link of the first group that
has its number ([archive/REA-HOUSE-POSITION.md](archive/REA-HOUSE-POSITION.md)).
For the same reason the groups from OSM come first in a record and the
disc's behind them, and only those with a number OSM does not have on that
street (until Dec 22 the disc's came first and OSM added what they lacked:
a range such as 1–31 along several links put number 25 at its start, and in
Lithuania 30,000 addresses more than 300 m from the house). The disc's own numbers whose road is gone go to the
nearest link of the same record, or, when that is more than 300 m away, to
the nearest road.
**Czech and Slovak numbers** written `1234/5` (conscription number /
orientation number) give the orientation number, 5, as does
`addr:streetnumber`: the original stores that one (85,272 of the numbers in
four Czech tiles are the orientation number of an OSM address on the same
street nearby, 81 only the conscription number). **Village addresses**
(`addr:place`, no street) count as the street named like the place: the
original names the roads of villages without street names after the
village (`CZ06`: 6,654 of 26,256 named links). Per link and side the numbers
become as few ranges as they can, of every number or of every second one, and
a range runs over numbers that no house of the street has (`runs`): a link has
14 groups at most on the disc, and had 45 beside a garden colony. That is the
number of all its streets together: where the houses of three or four streets
without a road of their own stand along one track, `renew` gives the link ranges
only, and if these are too many as well, the groups of the disc on it go. The
unit puts the first number of a range at the start of the link and the last at
its end (measured with its own software in the simulator), so a range is
written from high to low where the houses run that way, as 45 % of the
original's are, and on a link of more than 80 m houses that the range would put
farther off than the middle are numbers alone. The groups
are in the order of their links, with relative references where they fit.
Records that start
with `00` are **aliases** of an earlier street (`00 nn`: the street
`nn + 1` names back; Monaco's two are duplicates of the name before them):
they have no links and are copied unchanged. Header +36 has no known
generation rule (the firmware only requires it to be positive); it grows
by the number of sides added. Monaco: 450 OSM address points, 334 placed
on a street, 88 numbers added; the side of a number matches the OSM point
for 340 of 371 single-link groups (the original disc: 267 of 297).

**The POI table** (Dec 3, `ntg1/poi_table.py`). `LOCAL POIS` is written
again with every tile build, for the POIs that stay (all of them; for the
half of a split tile, those in its area), in their order: grouped by
category, by name within one.

| Region | How it is written |
|---|---|
| text stream | a POI's name is front-coded against the name before it (up to 255 characters; the first of every 16 reuses nothing), then its field strings follow. Stored bytes are kept; a name whose predecessor changed is encoded again with the tile's tokens |
| anchors | per 16 POIs: the first eight collation weights of the first name (the firmware's default table, except Å, Æ, Ø: `5B`, `5C`, `5D`) and its stream offset |
| search trees | `FBB1` (place name ID, size, tree) per place: first for all categories, then after each `FBBT` (category) for that category. The places are every POI's city and the place above it. A tree lists the POIs whose city is its place or lies directly below it and is of a lower order: a district's POIs are in its town's trees too, while the other spelling of a town (also stored as a child) has its own. Trees ascend by place ID. Inside a tree, siblings stand in the order of first occurrence in the table, a sibling list before the lists below it, and a leaf names the 16-POI block of the first match |
| records | blocks of 16: the category bytes, then the records as stored; a 3-byte start per block |
| category index | 258 × u32: the first POI of category *c*, or of the next category that occurs |

Which prefixes get a child list is the vendor's choice and is not
understood ([archive/POI-TRIE-GENERATION.md](archive/POI-TRIE-GENERATION.md));
the writer branches where the original tree did. The firmware reads any
tree of this form: a leaf may come before the typed text ends, and the scan
from the leaf's block decides
([archive/REA-FBB-TRAVERSAL.md](archive/REA-FBB-TRAVERSAL.md)).

Checks: written again with nothing left out, 561 of 561 tiles (every fifth
tile of the disc, 580,834 POIs) are the original byte for byte; with every
name encoded again they decode to the same POIs (13,925,887 bytes of text
against 13,926,602); with every third POI left out, the rest decodes
unchanged, each anchor is the key of its block's first name, and every POI
is reached in its trees at or before its block (unit test, four tiles).

Turn restrictions from OSM are written into the node records at both levels
([XAC-ROUTING.md](XAC-ROUTING.md#turn-restrictions-node-records)).

`RASTERINFOS` is decoded (Dec 2, `ntg1/rasterinfos.py`): the 1 km cells
the tile owns, as column-wise runs over a grid; neighbouring tiles' cells do
not overlap, so it partitions the map between tiles. Every tile re-encodes
byte for byte. A tile whose roads come from OSM keeps its area, so the raster
is kept (Monaco: 86 % of the old nodes and 78 % of the OSM nodes lie in owned
cells; the rest are near the border). A writer for new tile areas exists
(`encode`); the rule that assigns a cell to a tile is not known yet. The box
is signed (negative west of Greenwich; read as unsigned before Dec 2, which
went unnoticed because the values still re-encode). Region subsets use the
rasters to decide which map tiles to blank ([SUBSETS.md](SUBSETS.md)).

Not done: z-levels of new nodes.

### Many tiles at once (Dec 4)

A country of 66 tiles (Czechia, [CZECHIA.md](CZECHIA.md)) is too slow in one
process, so `build_group(..., workers=N, cache=DIR)` spreads the work:

1. `write_clips` cuts each tile's part of the extract in one pass
   (`osm_pbf.split`): the box of the tile's old roads, 0.1° wider, with the
   ways that share a node with those (so a node is a junction exactly when
   it is one in the whole extract, and roads simplify the same).
2. Per tile, in worker processes (one tile per process, the densest
   first): its sides, its graph from OSM; then its input
   (`new_tile_input`) and its level-2 links. A forked worker opens the
   image again (`Disc.read` notices the new process).
3. Levels 3 and 4 over the group in this process, the searches from the
   border nodes spread over the workers (`higher_levels.WORKERS`; the
   search graph's turn data are computed once, `_Search`).
4. The tiles laid out one after the other, as before.

`cache` keeps the clips, each tile's graph and input, the group's levels 3
and 4 and each tile's layout (named by everything laid out before it),
named by what they depend on (the old tile's bytes, its clip, the options,
`CACHE_VERSION`), so a build that stopped does the rest only. With a cache
the parent process holds only what the search over the group needs of each
tile (`_GroupTile`: its level-2 links and border tails); graphs, inputs and
the tiles' areas wait on disk, and the collector is frozen before workers
fork (`gc.freeze`). Without that, Czechia's 66 inputs and areas (11 GB)
pushed the machine into swap and the searches ran at 6 % CPU. A tile's roads depend only on its own area: distances in metres use
the tile's mean latitude (`Sides.lat0`), not the extract's. The result is
the same byte for byte however it is run: Luxembourg's five-tile build
(`luxembourg-osm`) gives the same 39 members serial (34 min) and with six
workers (18 min, sharing the machine with another build).

Found by Czechia: a tile without a `HAUSNUMMERN` section (126 of the
disc's tiles, six Czech ones) stays without one, OSM's numbers for it are
left out of the tile (destination entry still gets them); a global POI
whose new link lies further into its block than the reference's offset
width holds gets a wider reference (`xac_refs.rewrite_global_pois`: the
record, block table and sizes follow; unchanged references give the same
bytes); a new border node pair between two tiles is a border node only at the
levels it is marked for (elsewhere the road's end can be a plain node of
the level, whose slots must not be written); and two old nodes of a level can share one point (`CZ0A` has
two level-2 nodes there, `DE0W` too): the remap that moves the
neighbours' slots from old node addresses to new ones (`_by_place`) maps
every old node at the place, where it used to keep one and leave a slot
naming a node that is no longer there. The layouts kept in the cache are
named by `LAYOUT_VERSION` too, so a change to `build` lays out again
without searching again.

Smaller fixes on the way: `xac_tile.curve_order` was quadratic in the
links of a block (61 s of a 13-minute tile build), and the nearest link of
a house number or POI is found in a grid (`_LinkGrid`, 37 s → 2 s).

## What a tile rebuild still has to do

For tiles that have level-3/4 units (Monaco's are empty), those units have
to be generated from the hierarchy rules over the tile's group.
