# XAC routing records: what the local tails mean and how to generate them

December 2, 2026. This closes the open question "local relationship records
(bit 8, modes, multiplicity): generation rule unknown". Code:
`ntg1/local_records.py`, tests `tests/test_local_records.py`. Compare the
rules with any detailed tile:

```sh
python3 -m ntg1 local-records ISO ED722_MO00_1.xac ED722_LU00_1.xac
```

The storage format (record sizes, target addresses, end groups) was already
known ([LOCAL-LINK-REFERENCES](archive/LOCAL-LINK-REFERENCES.md),
[LOCAL-ENDPOINT-GROUPS](archive/LOCAL-ENDPOINT-GROUPS.md)). New here: what
the records are for, which ones a tile needs, and every field in them.

## The router works at a level

- The low three bits of a link's attribute word are its **routing class**:
  0 is the most important road, 7 the least. Classes 0–3 are functional
  classes 1–4; 4 and 5 are local roads; 6 and 7 are local roads with
  restricted access.
- The router has a current **level** and works on the links whose class
  is not above it. Far from start and destination the level is low, so
  only main roads are searched. Firmware: the level is the word at
  `0x0c657918`; the expansion loop combines it with `attribute & 7` at
  `0x0c38442e`, and the record selector compares record levels with it.
- A link end that has records is marked in its payload header (mode bits);
  only then the router reads them (`0x0c39c958`, called from the expansion
  loop at `0x0c3843e2`). Without a usable record it expands the node as
  usual. The records are shortcuts and junction tables on top of the plain
  graph, not a second network.

## Wide records: chain shortcuts

A wide record (header `0x0700`, three extra words) says: *from this link
end, at level L, the road runs without a choice to that link*.

Take the network of links with class ≤ L. A **chain** is a run of links
through nodes that have exactly two such links. Along a chain:

- all links have the same class and the same direction of travel (two-way,
  or one-way in the same sense),
- attribute bits 9, 10, 11, 12 and 30 agree,
- no link is a roundabout, tunnel or other special link (pair word 0 bits
  8, 11, 2, 6),
- a link that ends at a tile-border node is left out.

A chain of **at least five links** gets one record at its first link
pointing to its last link, and one back. The links in between are skipped.
The same road usually gives different chains at different levels (side
roads of class 6 only split it when the level is 6 or 7), so one link end
can carry several records. Where two levels give the same chain, only the
higher level is stored. Records at one link end are stored by rising level.

The router picks the record with the smallest level that is ≥ its own level
(`0x0c39cad0`–`0x0c39cb22`), which is the longest chain it may use.

| Word | Content |
|---|---|
| 1, bits 2–0 | level L |
| 1, bits 4–3 | direction bits of the source link (attribute bits 4–3) |
| 1, bits 7–5 | speed category − 1 of the mean speed over the skipped links (length ÷ time, with a typical speed per category) |
| 1, bit 8 | every skipped link has attribute bit 19 |
| 1, bits 12–10 | attribute bits 12–10 of the source link |
| 2 | cost: for each skipped link length × cost per metre (`ETA-KOSTEN`, index from attribute bits 12–10, class, speed), plus a penalty per degree of bend ([LOCAL-COST-FORMULA](archive/LOCAL-COST-FORMULA.md)) |
| 3 | length of the skipped links in metres |

Words 2 and 3 use the base-4 number format (`mantissa << 2·exponent`).

**Bit 8** was the long-standing unknown. The firmware copies it to row flag
17 and tests it in one place (`0x0c39cb34`): when the option word at
`0x0c654ef4` is set and the level is 2 or lower, the router raises the
level to 3 and only takes chains with bit 8. So bit 8 marks chains that
stay on roads with attribute bit 19 (fast roads), for a route option that
wants those. Which menu option sets `0x0c654ef4` is not traced.

## Short records: ways through a junction

A short record (header class 2 or 6, no extra words) describes one way
through a **junction made of internal links**. Internal links are
roundabout links (pair word 0 bit 8), links with pair word 0 bit 6, and
links with attribute bit 8 or 9 (the short connecting pieces inside a
large crossing).

For every link that can be driven into the junction and every link that
can be driven out of it, the shortest legal path over internal links gives
a pair of records: one at the entering link (direction 1) and one at the
leaving link (direction 2, used by the backward search). If the same
internal links can be driven both ways, there is one record with direction
0 at each link instead. Driving all the way round a roundabout back to the
own link is stored as a U-turn record.

| Header bits | Content |
|---|---|
| 3–0 | code for path length ÷ straight distance between the two link ends: index into 2, 3, 4, 5, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 56, 64 (twice the ratio; firmware table `0x0c21415c`, read at `0x0c21419c`; the straight distance counts as at least 5 m) |
| 4 | 1 (0 in a handful of records) |
| 5 | end of the source link: 0 from, 1 to |
| 7–6 | direction: 0 both, 1 source → target, 2 target → source, 3 none |
| 9–8 | 2 (record kind) |
| 11–10 | direction once more; both fields must allow the drive (table at `0x0c39c4c4`). They differ in under 2 % of the records, e.g. 3 here for a forbidden turn |
| 12 | U-turn |
| 13, 14 | target in another vector block; another record follows |

"Class 6" and "class 2" of the older notes are the same record kind with
direction 1 and 2 in bits 11–10.

## How well the rules reproduce the disc

`compare` generates the records of a tile from its links alone and matches
them with the stored ones.

Thirty tiles spread over the whole disc (every 97th detailed tile, none
of them used to find the rules):

| | On the disc | Generated too | Generated, not on the disc |
|---|---:|---:|---:|
| Wide records | 123,990 | 121,906 (98.3 %) | 7,014 |
| Short records with matching direction fields | 71,606 | 71,271 (99.5 %) | 4,495 |
| U-turn records | 7,123 | 6,023 (84.6 %) | 17 |

Of the matched wide records, the level is equal in all, the whole first
word in 99.6 %, the length within 5 % in all and the cost within 5 % in
99.7 %. Of the matched short records, the length code is equal in 96.9 %
(the rest are one step off: the tile stores no shape points, so path
lengths are approximate). 1,182 short records (1.6 %) have two different
direction fields.

The misses and extras are small groups that the rules do not cover yet:
some chains the disc does not store (about 5 % of the generated ones),
junction paths the disc leaves out (about 6 %; most are turn restrictions,
see below), U-turn records at junctions that are not roundabouts, and the
direction fields that differ.

For a new map this is enough: every generated record is true for the
generated graph (a chain really has no branch at its level, a junction path
really exists), and the router treats records as shortcuts.

## What a compiler has to do

1. Give every link its class (low three attribute bits), direction, speed
   category and the internal/roundabout flags.
2. Run `wide_records` and `short_records` on the tile's graph.
3. For each link end, order the records ("to" end first, then "from" end;
   wide records by level), fill in target addresses once the links are laid
   out in their vector blocks, and write the words with `encode_tail`. The
   payload mode says which ends have records. All stored tails of Monaco
   re-encode to the same words.

Open: the list words of the attribute (bit 29) and the levels above 2
(`.b`/`.v`).

## Turn restrictions (node records)

Forbidden turns are stored in the node record (found Dec 2,
`ntg1/turn_restrictions.py`). An extended node (`0x8000` prefix word) has
metadata words after its coordinates: bits 11–8 of the prefix word count
**restriction words**, bit 12 adds one **z-level word** after them.

| Word | Content |
|---|---|
| restriction | one byte per forbidden turn, `(to << 4) \| from`; `from` and `to` index the node's link entries in stored order (forward and reverse entries alike); `0xFF` pads the last word |
| z-level | `(16 + level) << 8`: `0x1100` on bridges (OSM layer 1), `0x0F00`/`0x0E00` in tunnels (layers −1, −2) |

No byte names a U-turn, and turns that a one-way forbids anyway are left
out (under 1 % of the stored ones are redundant). Bytes are mostly, not
always, sorted. Five tiles checked: no index out of range, `0xFF` only as
padding. Level-2 tiles have them too, with the indices of the level-2 node's
entries (MO00_2: 34).

Matched against OSM `type=restriction` relations in Luxembourg: at nodes
with restriction words, `no_*` relations are found for 151 of 196, and
`only_*` relations forbid the other exits (the one-way exits are left out).
About half of the disc's restrictions sit inside junctions (internal links).

The short-record rule must not route through a forbidden turn: with the
disc's own restrictions, generated junction paths drop from 5,090 to 4,866
in LU02 while the matches rise (4,725 to 4,731); LU00 2,480 to 2,376, MO00 492
to 486, matches unchanged. `Graph.forbidden` holds them, `short_records`
skips such paths.

For an OSM tile, `turn_restrictions.from_osm` reads the relations with a via
node (via ways and `except=motorcar` are skipped); `node_metadata` writes the
words in the entry order `xac_tile.build_blocks` uses. At level 2 a run
stands for its first and last level-1 link at the run's end nodes. Monaco:
45 relations, 40 forbidden turns stored at level 1, 21 at level 2, each read
back and checked against its relation's via node and ways.

**At level 2** (`_2` tiles) every link payload starts with two words, the
run's length and cost (base 4), and the routing records follow them in the
same format (the decoder reads them since Dec 2; before, it took the two
words for records and found none). About one link in ten has records
(Monaco 27 of 289). The attribute word of a link of levels 2–4 follows from
those of its level-1 links (`higher_levels.level_link`, [ATTRIBUTES.md](ATTRIBUTES.md)):
no bit 19 (high-speed road), and so no bit 8 in the wide records there (none
of 290), but the kind of road and the pair words the route options test. In
turn bits 25–24 of every level-1 link name the highest level it is on
(`osm_xac.settle_words`). Until December 22 the builder wrote every link of
the higher levels as a road that is no motorway, without pair words, and left
bits 25–24 as the disc or a similar road had them. The level-1 rules applied to
the level-2 links, with each link's stored length and cost, reproduce them:

| Tile `_2` | Short on disc | generated, same code | Wide on disc | generated | length and cost close | summary equal |
|---|---:|---:|---:|---:|---:|---:|
| `MO00` | 34 | 34 | 6 | 4 | 4 | 2 |
| `LU01` | 26 | 26 | 8 | 6 | 6 | 6 |
| `CZ00` | 102 | 102 | 34 | 32 | 32 | 24 |
| `BE0A` | 448 | 446 | 70 | 54 | 54 | 36 |
| `FR9E` | 101 | 98 | 20 | 20 | 20 | 18 |

A chain's cost at level 2 is the **sum of its runs' stored costs, without
a bend penalty** (equal up to the base-4 rounding on all four tiles
checked); its length the sum of the run lengths. Open: the speed category
of the summary word (one category slower than the disc in a quarter of the
cases; neither level-1 speeds under the runs, the fastest or the longest
run explain it), the wide records the chain rule misses where neighbouring
links differ in bit 25 or 30, and about 20 % extra short records (paths
over internal links that the disc leaves out). The generator writes them
anyway (`osm_xac.level2_tile`): routing records are shortcuts and junction
hints, and plausible values are the target.

## The higher levels (`_2` tiles, `_3`/`_4` containers)

December 2, 2026, second pass. Code: `ntg1/higher_levels.py`, tests
`tests/test_higher_levels.py`; compare with `python3 -m ntg1 level2 ISO
ED722_MO00_1.xac`.

**Every tile exists at four levels.** Level 1 is the detailed `_1.xac`,
level 2 the `_2.xac`. Levels 3 and 4 are one unit per tile inside the
containers `ED722_n_3.b` / `ED722_n_4.b` (links) and `.v` (references),
n = 0…15 by region; `ED722_4.b` repeats all level-4 units in one file. The
nodes are nested: every node of a level is a node of the level below, with
the same coordinates (Andorra: 15,079 → 260 → 151 → 127 nodes).

**A higher-level link is a merged run of links of the level below.**
`LAYER 1 VERWEISE` in the `_2` tile lists the run for each link:

- An index row gives a vector block, a first link address and up to 16
  address steps; one path per link, in that order.
- A path is a list of 5-byte anchors: the number of links that follow
  without a choice (0–63), then `block << 16 | orientation << 15 |
  path start << 14 | address / 2`. After an anchor, each further link is
  the first link of the lowest class at the node (rule from the earlier
  work, confirmed: all paths of the tiles checked expand, end at the nodes
  of their link, and no detailed link is in two paths).
- Single bytes ≥ 0x40 after a path name detailed vector blocks to load
  with it (two top bits: list kind, low six bits: block number).

The payload of a higher-level link has two extra words: the length of the
run in metres and its cost, in the base-4 number format. Its attribute word
keeps class, direction and speed of the detailed links; bits 14 and 11 are
set and bits 12, 16, 17 and 30 cleared. Higher-level links carry junction
records of the same form as level 1.

**Which roads a level keeps.** Not a class cut: Luxembourg `LU01` level 2
holds all links of classes 1 and 2, 82 % of class 3 and 13 % of class 4;
levels 3 and 4 still hold some local roads. A level is the **transit
network** of the tile: every link on a best route between two of the
tile's border nodes of that level, with the cost model of the chain
records (cost per metre plus bend penalty, one-ways respected). The search
is repeated

- for each routing level, using only the links of class ≤ level (the main
  road stays in even where a local short cut is cheaper), and
- without the links a route option can exclude. Tunnels (pair word 0 bit
  11) are confirmed: in Andorra this adds the old pass road beside the
  toll tunnel, 377 links, all but 21 on the disc.

| Tile | Links, level 1 | Border nodes | Level-2 roads on the disc | Generated | In both |
|---|---:|---:|---:|---:|---:|
| Monaco `MO00` | 2,332 | 53 | 1,144 | 1,173 | 1,114 (97 %) |
| Luxembourg `LU01` | 4,999 | 39 | 2,090 | 2,171 | 1,970 (94 %) |
| Andorra `AN00` | 15,838 | 9 | 2,515 | 2,434 | 2,402 (96 %) |
| Liechtenstein `LI00` | 10,365 | 15 | 1,235 | 1,290 | 1,168 (95 %) |

The Vatican tile does not fit (8 of 45 links); it is 178 links large and
mostly pedestrian. The roads the rule misses are alternatives that attach
to the selected network at two points, so further options (ferries and
car trains have flags in pair word 0, bits 10 and 9; toll and motorway
are not identified) or small cost differences are the likely cause. A
plain distance rule was tried and does not fit.

**Levels 3 and 4 follow the same rule with fewer border nodes.** A border
node record has four slots, one per level, with the address of the same
node in the neighbouring tile; a slot is empty where the crossing road is
not in that level. Andorra has 9 border nodes at levels 1 and 2, 5 at
level 3 and 3 at level 4; Luxembourg `LU01` 39, 39, 14, 14. A slot does not
need a twin: in the 66 Czech tiles 163 border nodes have a level-3 slot on
their level-1 tail while their own tile has no level-3 node at the place
(1,094 have one; at level 4 all 759 have one), so the slot leads from one
tile's level 1 into the neighbour's level 3 (Dec 14). The references
of levels 3 and 4 name detailed links directly, and every link of a level
is also in the level below.

| Level | Links of level 1 it covers | Through routes between its border nodes | In both |
|---|---:|---:|---:|
| Andorra, level 3 | 1,622 | 1,606 | 1,549 |
| Andorra, level 4 | 1,111 | 1,087 | 1,085 |
| Luxembourg `LU01`, level 3 | 1,009 | 1,464 | 999 |

A slot holds the global number of the neighbour's vector block and the
byte offset of the node in it (checked for Andorra → `FR00`: block 17729
at level 1 and 17749 at level 2 both hold the same node). Vector blocks
are numbered through the whole disc, tile after tile, levels 1 to 4 in
turn (Andorra: 77–86 level 1, 87 level 2).

Which crossings survive at a level is decided over a larger region: a road
is in level 3 if it is on a best route across the *group* of tiles.
`L3 GRUPPEN` in `ED722.xah` lists the 16 groups by tile number, 2,905
tiles in all; they are countries or sets of countries (Luxembourg's three
tiles are group 3, Andorra is in group 0 with Spain) and match the 16
`_3`/`_4` container files. So in Luxembourg the search inside one tile
selects too much: not every pair of its 14 crossings is joined by a route
across the country.

Level 4 looks like level 3 without the alternatives for route options. In
Andorra, through routes between the three level-4 crossings give 1,087
links (1,085 on the disc) with or without the per-level searches, and
adding the no-tunnel search adds 318 links that level 4 does not have. In
Luxembourg, where no option applies, levels 3 and 4 are identical. Level 3
of Andorra is best matched with all levels and the no-tunnel search
(1,585 of 1,622, 63 extra). This rests on two tiles.

**Which nodes stay.** Of the selected network: border nodes, nodes where
it branches or ends, and nodes where the road class changes. Every node
this rule keeps is a node on the disc (Monaco 208 of 235, Luxembourg 181
of 193); the rest of the disc's nodes are not explained yet. A change of
**direction of travel** alone keeps no node: the disc merges a two-way and
a one-way piece of one class into one link (Monaco 7 of 289, LU01 2 of
248), and that link is **one-way** in the sense of its one-way piece. Only
opposite one-ways never share a link, and a closed link is a link of its
own. The generator does the same (Dec 7, `higher_levels.run_travel`,
`kept_nodes`): before, a run took the direction of its first piece, so a
two-way start made it two-way over a one-way part
([ROUNDABOUTS.md](ROUNDABOUTS.md), finding 3; `czechia-osm` v5 had 16 such
links in one tile). Every disc level-2 link of Monaco and LU01 has its
run's direction (`level2`: `directions_agree`).

**The group rule, checked** (Dec 3, `osm_xac.group_selection`). Luxembourg's
three tiles joined at the border nodes they share at level 3, through
routes between the group's outer level-3 border nodes, searched inside the
disc's own level 2: `LU01` 1,000 detailed links against 1,009 on the disc
(999 in both; the search inside the tile alone gives 1,310), `LU00` 11,133
against 9,625 (9,352 in both; alone 12,586), `LU02` 6,372 against 5,871
(5,557 in both; alone 6,940). Level 4 inside the disc's level 3, without
the tunnel alternative: 9,241 of 9,625, 1,003 of 1,009, and 4,392 against
5,087 (4,381 in both). So the rule is right in kind; what trims the two
large tiles further (or adds the 700 level-4 links in `LU02`) is open.

**The rule is not the whole of it** (Dec 14, the 66 Czech tiles, 56 min).
The check above joins the tiles only where both border nodes have the
level's slot, so the routes must cross where the disc crosses: it is
circular for the crossings. With **every** pair of border nodes between
two tiles joined, whatever its slots, the same search keeps 379 of the
492 pairs the disc has at level 3 and chooses 140,485 detailed links
against the disc's 173,815 (123,487 in both); with the slotted pairs only,
478 pairs and 220,802 links (151,333 in both). The 113 crossings the free
search drops carry main roads between towns (I/12, I/16, I/34, I/38) and
secondary roads. So the disc's level 3 holds more than the through routes
between the outer border nodes of the group: other sources inside the
group (towns, or each tile's own border nodes) are the likely rest, not
tried. At level 4 both variants miss about 55 of the disc's 335 pairs
(I/27, I/19, I/34 and others). The generator therefore keeps the disc's
slots for a road that is still the disc's and decides only new and changed
roads again ([LONG-ROUTES.md](LONG-ROUTES.md), "A road that crosses a tile
edge at a new place").

**For a generator**: compute level 2 per tile with `transit_links(graph,
tables, ALL_LEVELS, (is_tunnel,))`. For levels 3 and 4 join the tiles of a
group at their border nodes, run the same search between the group's outer
border nodes, and keep per tile what the routes use; the crossings they
use become the border nodes of that level. Each level stays consistent
with the one below because every link is a run of real links with summed
length and cost. Still open before whole levels can be written:

- the other route options, and a check of the level-4 rule on more tiles;
- when the router changes level (not read in the firmware; seen in the
  simulator on Dec 22: level 1 in the tiles of the start and the destination,
  level 2 in their neighbours, level 3 beyond, [LONG-ROUTES.md](LONG-ROUTES.md));
- the 27 of 235 level-2 nodes in Monaco that the node rule does not
  explain;
- `NACHBARN`, `VIA-LISTE` and `L4 LOAD TABLE` in `ED722.xah`. (The block
  lists after each path and the `XAC-STRUKTUR L1–L4` rows are understood:
  [XAC-WRITER.md](XAC-WRITER.md), "Block bands" and "Levels 3 and 4".
  `osm_xac.build` writes levels 2–4 of one tile with its old border nodes.)
