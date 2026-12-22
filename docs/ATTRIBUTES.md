# Link attributes: what the bits mean

December 1, 2026. Measured by matching XAC links to OpenStreetMap, not
taken from vendor documentation. Code: `ntg1/link_attributes.py` (named
fields), `ntg1/osm_match.py` (matching), `ntg1/osm_pbf.py` (PBF reader).
Reproduce the tables with

```sh
python3 -m ntg1 osm-match ISO ~/.cache/ntg1/osm/luxembourg-latest.osm.pbf ED722_LU00_1.xac ED722_LU01_1.xac ED722_LU02_1.xac
```

## Data and method

- OSM extracts from Geofabrik, December 1, 2026: Monaco (0.7 MB) and
  Luxembourg (48 MB), kept in `~/.cache/ntg1/osm/` (not in the repo;
  © OpenStreetMap contributors, ODbL).
- XAC tiles `ED722_MO00_1`, `ED722_LU00_1`, `ED722_LU01_1`,
  `ED722_LU02_1` (V19, NAVTEQ Q2/2017): 100,777 links with attributes.
- A link matches an OSM highway way when at least two of three points
  along it (20, 50, 80 %) lie within 12 m of that way and the link is
  parallel to it (|cos| ≥ 0.85). **86,703 links matched.** Where both
  carry a name, 92 % agree (the rest are mostly spelling and language
  variants), so the matches are sound.
- A bit's meaning was judged by its rate on links with an OSM property
  against comparable links without it, within the same OSM road class.
  NAVTEQ 2017 and OSM 2026 differ in places, so no rule reaches 100 %.

## The attribute word

`AttributeDecoder` expands each link's 32-bit word from the 2,048-word
`ATTRIBUTE` dictionary in `ED722.xah` (bit 31 of a dictionary entry: the
high half is overridden by a payload word; bit 15: the low half).

| Bits | Meaning | Evidence |
|---|---|---|
| 3, 4 | **Direction of travel**: 00 two-way, bit 3 one-way from → to (stored direction), bit 4 one-way to → from, both set closed to vehicles | OSM two-way: 98.3 % have neither bit. OSM one-way: 80 % carry exactly the right bit, 1.5 % the opposite one, the rest none (NAVTEQ two-way). Both bits: footways, steps, pedestrian zones (Monaco: 187 links) |
| 7–5 | **Speed category** − 1 (NAVTEQ domain 1…8) | OSM maxspeed medians per value: 1 → 130, 2 → 130 (100–130), 3 → 90, 4 → 70, 5 → 50 (30–50), 6 → 30, 7 → 30 (20–30) km/h |
| 10 | **Ramp** (slip road) | `*_link` 88 %, other roads 1 % |
| 12 | clear = **controlled access** | motorways 4 % set, all other classes 97–100 % |
| 13 | **Multiply digitised** (separate carriageway) | motorways 95 %, one-way trunk/primary 29 %, two-way primary 0 % |
| 16 | road carries both directions (this link or a parallel carriageway) | two-way 98 %, motorways 95 %, single one-way streets 0–13 %, ramps 10–17 % |
| 17 | multi-lane | 3+ lanes 28 %, 1–2 lanes 1 % |
| 19 | high-speed road | maxspeed ≥ 110: 58 %, 90: 7 %. The router can ask for chains made only of such links ([XAC-ROUTING.md](XAC-ROUTING.md)) |
| 2–0 | **routing class** 0 (most important) … 7: the router ignores links above its current level | firmware `0x0c38442e`; chain records ([XAC-ROUTING.md](XAC-ROUTING.md)) |
| 9, 8 | link **inside a junction** (short connecting piece of a large crossing) | the paths of the junction records run over these links and roundabout links |
| 25, 24 | the **highest level** the road is on: 1, 2, 3, and 0 for level 4 | exact: all 477,707 links of 19 tiles in 10 countries, against the paths of the levels (Dec 22) |
| 12–10 | together the **kind of road**, below: 0 motorway | the unit's route option *motorway* tests `word & 0x1C00 == 0` ([REA-PREDICATE-FIELD-ORIGINS](archive/REA-PREDICATE-FIELD-ORIGINS.md)) |
| 14 | outside the mapped towns, in a country not mapped in full; set on every link of levels 2–4 | BA BG CS CZ EE GR HR HU LT LV MK PL RO SI SK, 7–100 % of the links; none in AU BE CH DE DM FI FR IR IT NO PO SP SW UK (every 16th tile, Dec 22) |
| 18 | local road there | half to a fifth of those links; never on a road of levels 3 and 4 |
| 30 | two **pair words** follow (see below) | set on roundabouts 94 %, ramps 98 %, motorways 42 % |
| 29 | a **list** follows (see below) | set on motorway / primary / secondary 87–99 %, tertiary 11 %, local roads 1–3 % |
| 29, 25, 24 and 2, 1, 0 | **road class** (functional class), see the table | patterns below |
| 31, 28, 27, 26, 23–20, 18, 15, 14 | always 0 in the expanded word of Luxembourg (31 and 15 are the override flags) | all 86,703 links |
| 26 | open (7–17 % of the links in the countries of Western Europe, always 0 at levels 2–4) | |

Kind of road in bits 12–10, at level 1 (107,341 links of five Lithuanian tiles
against OSM): 0 motorway (with bits 13 and 16; 99 % OSM's `motorway`), 1 one
carriageway of a road with several lanes each way (always with bits 13 and 17,
never 16), 3 the same with one lane (bit 13), 2 road with several lanes and no
divider, 5 slip road, 6 parking places and yards (class 5, bit 5 of pair word 1),
4 any other road. Bit 13 of pair word 1 is on the roads of rest areas. A link of levels 2–4 has 2 where its pieces have 4 or 2, 1
where they have 1 or 3, and 5 and 0 as they are; the whole rule for such a word
is `higher_levels.level_link` (20,128 of 20,139 links of 27 tiles bit for bit).

Road-class patterns (Luxembourg, bits 29 25 24 · 2 1 0, most frequent):

| OSM class | Patterns |
|---|---|
| motorway | `100·000` 56 %, `100·001` 37 % |
| trunk | `100·001` 48 %, `010·001` 13 % |
| primary | `100·010` 26 %, `100·001` 21 %, `110·010` 17 %, `110·011` 11 % |
| secondary | `110·011` 36 %, `101·011` 28 %, `100·011` 17 % |
| tertiary | `001·100` 52 %, `010·011` 11 %, `001·011` 11 % |
| unclassified, residential, living street, service, track | `001·100` 54–79 %, `001·110` 13–36 %, `001·111` 2–7 % |

The class is network importance (functional class), not the OSM label:
in Monaco the same OSM classes use different patterns (residential there
is 46 % bit 25). For local roads, bit 1 rises with restricted access
(private 51 %, driveways 39 %, residential 17 %). A generator should take
the class pattern from the road's importance in the network, not from the
OSM tag alone.

## Pair words (bit 30)

Two payload words after the link's attribute word. Bit 15 of each is the
payload's "more words follow" marker, not an attribute.

| Bit | Meaning | Rate with / without the OSM property |
|---|---|---|
| word 0, bit 8 | **roundabout** | 99 % / 2 % |
| word 0, bit 11 | **tunnel** | 89 % / 1 % |
| word 0, bit 10 | bridge (weaker) | 45 % / 0 % |
| word 0, bit 1 | unpaved road (also private / service roads), **of class 6 alone**: all 342,611 links that have it in every 14th tile (Dec 22) | tracks and unpaved 98 % / 16 % |
| word 0, bit 2 | pedestrian-related; only on closed links of class 6 (7,866 of 7,866) | footways etc. 32 % / 0 % |
| word 1, bit 7 | ramp | 98 % / 25 % |
| word 1, bit 10 | **ferry**: the unit's route option *Ferry*, bit 10 of the two words read as one ([REA-ROUTE-OPTION-SEMANTICS](archive/REA-ROUTE-OPTION-SEMANTICS.md)) | every link of the lines named in `ZF-NAMEN` (`KLAIPEDA-KIEL`, `DOVER-CALAIS`) |
| word 1, bit 9 | **car train** (option *Cartrain*) | `CHANNEL TUNNEL`, `VEREINATUNNEL` |

## List (bit 29)

One to three words, mostly a single value shared by many links of a
region (`0x1b5` on most matched Luxembourg roads, `0x100` on CR 358); on
motorways `c010 0149`; three-word forms `c0xx c0xx 00xx` in Monaco. Likely
references to area or route records; not decoded.

## What this gives the generator

For a new road from OSM: direction bits from `oneway` and the stored
direction (`link_attributes.osm_direction`), speed category from
`maxspeed` (`speed_category_for_kmh`) or the class default, ramp,
controlled access, multiply digitised, multi-lane from the obvious tags,
roundabout / tunnel / bridge / unpaved in the pair words, and a class
pattern. The word must be an entry of the `ATTRIBUTE` dictionary (or an
entry plus a half override); pick the existing entry with the wanted bits.

## Encoding OSM roads (Dec 2)

`ntg1/attribute_encode.py` builds the word and pair words for an OSM road:
direction, speed, ramp, controlled access, dual carriageway, "carries both
directions", multi-lane (`lanes` ≥ 3), high-speed (`maxspeed` ≥ 110),
roundabout, tunnel, bridge, unpaved and ramp pair bits from the road's
fields; the routing class, the speed category of roads without `maxspeed`
and all other bits from **templates learned from disc links matched to
OSM** (most common value per OSM road type, access and route number). Bit
29 (list of road numbers, which point at `ZF-NAMEN` records) is only set
when the caller supplies list words.

Bit 29 is the road-number list: set on 95 % of matched roads with an OSM
`ref` and almost never without one.

Measured on matched links, templates learned from other tiles:

| Field | Luxembourg `LU01` (learned from `LU00`, `LU02`) | Monaco (learned from Luxembourg) |
|---|---:|---:|
| routing class exact / within one | 77 % / 94 % | 62 % / 80 % |
| direction | 97 % | 79 % |
| speed category exact / within one | 78 % / 89 % | 58 % / 81 % |
| roundabout pair bit | 100 % | 98 % |
| the three fields of the cost-table index | 60 % | 31 % |

Learning from the same country matters (class and speed conventions
differ). The disc's class is network importance, so part of the gap is
not in the tags at all; the rest is NAVTEQ 2017 against OSM 2026.

For a road that is on the disc already, `inherit` keeps the disc's word and
changes only what OSM states explicitly (`oneway`, `maxspeed`);
`match_segments` finds the disc link under each OSM piece. In Monaco 1,138
of 2,274 OSM vehicle roads lie on disc links over their whole length and
469 in part; 667 are not on the disc (new roads, and service and private
roads NAVTEQ left out).

## Service roads and tracks (Dec 3)

The disc has many of the roads OSM tags as tracks and service roads. Its
links under them, Luxembourg (class, speed category; the most frequent):

| OSM way | Links | On the disc |
|---|---:|---|
| `track`, `tracktype=grade1` (paved) | 11,271 | class 4 at 71–90 km/h 55 %, class 6 at 71–90 km/h 11 %, class 4 at 11–30 km/h 8 % |
| `track`, `grade2` | 863 | class 4 at 71–90 km/h 56 % |
| `service` (no kind) | 2,398 | class 4 at 31–50 km/h 26 %, class 4 at 71–90 km/h 19 %, class 6 about 25 % |
| `service=driveway` | 877 | class 4 at 31–50 km/h 35 %, at 71–90 km/h 23 % |
| `service=parking_aisle` | 645 | class 4 at 31–50 km/h 27 %, class 6 at up to 10 km/h 22 % |

So NAVTEQ has paved farm roads as ordinary rural local roads. A rebuilt
tile keeps them that way where the road is on the disc (`inherit`). A
service road or track **the disc lacks** gets class 6 (local road with
restricted access) and speed category 7 (11–30 km/h) unless a `maxspeed` is
tagged (`attribute_encode.MINOR_CLASS`, `MINOR_SPEED`): with the class and
speed of the disc's own, every new farm track would be a short cut for the
router and for the long-distance levels (a tile with all tracks at class 4
put 1,378 small roads into level 2 where the original has 625). Paved
tracks are not marked unpaved.

`osm_tile.minor_roads` is the selection the Luxembourg disc adds to the
street network: service roads other than parking aisles and driveways, and
`tracktype=grade1` tracks. A selection can be a set of `highway` values or
any test of a way's tags (`osm_tile.wanted`).

## The network of a class is one piece (Dec 3)

The router's level k uses only the links of class ≤ k
([XAC-ROUTING.md](XAC-ROUTING.md)). On the disc those links form one
connected network for every k; Luxembourg's three tiles together:

| Links of class | Original: links, km, connected pieces | Rebuilt from OSM, before the rules below | With them |
|---|---|---|---|
| 0 | 1,317, 186 km, 1 | 199 km in 44 pieces (42 under 1 km) | 191 km in 1 piece |
| ≤ 1 | 6,402, 554 km, 2 | 569 km in 121 pieces, the largest 370 km | 577 km in 4, the largest 575 km |
| ≤ 2 | 14,903, 1,112 km, 1 | 1,193 km in 144 pieces | 1,183 km in 2, the largest 1,181 km |
| ≤ 3 | 37,636, 3,094 km, 1 | 3,226 km in 151 pieces | 3,218 km in 3, the largest 3,218 km |

(Pieces are counted inside the country; a road that reaches the rest only
through a neighbouring country counts as its own piece, on the original
too.)

A tile from OSM breaks the networks wherever a piece gets another class
than the road it belongs to: from its tags, where OSM has a piece the disc
lacks (a new roundabout on a main road, a rebuilt junction, a bypass), or
from a wrong disc road under it (a crossing street, a service road beside a
motorway). At such a place the higher level loses the road. Two rules in
`attribute_encode`, applied when a tile's links are prepared
(`osm_xac.new_tile_input`), restore the property:

1. **`even_classes`**: a piece of a numbered road (`ref`; ramps apart)
   without a disc class takes the class of the nearest piece of the same
   road number that has one, measured along that road; a piece joined to
   none takes the class most of the road's length has in the tile.
2. **`connect_classes`**: for k = 0…3 in turn, every part of the class ≤ k
   network that neither reaches a border node nor is the tile's largest
   is joined to the rest over the shortest way of lower pieces, which rise
   to k (pieces without a disc road under them, up to 2 km; else any
   pieces, up to 300 m); a part that cannot be joined sinks by one class
   and is looked at again one level down. A road is as important as the
   network it joins. A part that does reach a border node may be the
   network coming in from the next tile, so it never sinks; it is joined
   to the rest only over a gap of at most 300 m whose pieces OSM itself
   has as main roads of at most one class below k: the same road with a
   piece of another class in it, not two roads with a side street between
   them.

A piece that keeps a disc word changes only its class bits; one coded from
tags is coded again for the new class. Luxembourg (five tiles, 160,624
links): the first rule sets 760 pieces, the second changes 456; class
changes along a numbered road fall from 702 to 212 (the original's own
are among those left), and the long-distance levels get shorter lists
(level-2 paths 4,581 → 4,197, level 3 2,762 → 2,424).

The single tiles built before the rules show the same fault, read from
the images (pieces inside the one tile; a piece that holds a border node
may go on in the next tile, one without is cut off):

| Tile, links of class | Original | Built before the rules | With them |
|---|---|---|---|
| Monaco, ≤ 2 | 2 pieces, none cut off | 19, 15 cut off with 32 % of the length | 3, none cut off |
| Monaco, ≤ 3 | 2, none cut off | 16, 13 cut off (6 %) | 3, none cut off |
| Czech suburban tile, 0 (motorway) | 2, none cut off | 4, 1 cut off (2 % of the motorway) | 3, none cut off |
| the same, ≤ 1 | 2, none cut off | 5, 2 cut off | 3, 1 cut off (0.1 %) |
| the same, ≤ 2 | 3, none cut off | 17, 13 cut off | 4, 1 cut off (0.06 %) |
| the same, ≤ 3 | 3, none cut off | 14, 8 cut off | 7, 1 cut off (0.02 %) |

(Monaco has no roads of class 0 or 1. The Czech tile is the one without
service roads; with them the counts are the same within one piece.) In the
Czech tile the rules set 23 pieces and change 11; the long-distance level 2
of the tile gets 660 paths instead of 683.

## The network of a class can be driven both ways (Dec 13)

"One piece" above counts roads without their direction, tile by tile. The
router needs more: from any link of class ≤ k every other must be reached
over links of class ≤ k with the one-ways respected, across the tiles. The
original has that (Czechia: one strongly connected piece for every k);
`czechia-osm` v6 did not (class 0 in 60 pieces, 9 % of its length in the
largest), and the unit's Brno route avoided the D1 from Praha
([LONG-ROUTES.md](LONG-ROUTES.md), "The Brno route that avoids the D1",
with the measurements). Four rules more:

1. **`may_inherit` / `far_below`**: a main road does not take the word of
   a disc link of class 6 or 7 unless OSM restricts the road, nor a
   motorway, trunk or primary road that of a link two or more classes
   below it (2017's building sites, closed carriageways and side roads
   under today's road).
2. **Templates** (`Templates.learn`) learn neither class nor speed from
   such a link. In a tile whose only motorway in OSM was opened after
   2017, "motorway" had learned class 6 from the building site's roads.
   A main road OSM restricts (`access=no`: a section not yet opened) is
   class 6 when new and stays out of every rule here.
3. **`ramp_classes`**: a slip road below both roads it joins rises to the
   less important of them.
4. **`connect_directed`**, once over the main roads of all tiles of a
   build (`osm_xac.group_classes`): per level the largest strongly
   connected part is the core; a stranded part raises the cheapest way to
   the core and back if that costs at most half its own length (a
   motorway with a lower class counts a twentieth at level 0), else it
   sinks a class. A crossing abroad is an outside place of its own.

The original's own links pass the fourth rule unchanged.

## Open

- The list words (road-number records in `ZF-NAMEN`), bit 11, and the exact class semantics (what
  separates `100·010` from `110·011` on primaries).
- ~~Turn restrictions~~: in the node records, not in these words (Dec 2,
  [XAC-ROUTING.md](XAC-ROUTING.md#turn-restrictions-node-records)).
- Whether the router reads these bits as found here (a targeted firmware
  check of the one-way test would confirm bits 3/4).
