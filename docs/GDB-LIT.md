# GDB and LIT

Static work on the V19 application image (`B00306710.XBD`, decoded with
`python3 -m ntg1 firmware`; addresses are in that image, base `0x0c002000`).
These two files make up 47 % of the disc. The GDB is decoded (December 1,
2026; reader `ntg1/gdb.py`). Of the LIT, the container and directories are
decoded (`ntg1/lit.py`) and so are its records (`ntg1/lit_records.py`, [LIT.md](LIT.md)).

## Roles (from firmware class and file names)

| File | Size | Firmware component | Role |
|---|---:|---|---|
| `ED722_15_v32a.gdb` (`kN172EUx13G32a.DB_GDB`) | 1.41 GB | `framework/Is/ISGdb` (`ISGDB 34.70`): `gdb_c`, `gdb_ebenen_header_c`, `gdb_cluster_c`, `gdb_kachel_c`, `gdb_kachel_elemente_c`, `CISGdbTileElementPointIterator`; `ISGdbController/CISMapPrefetchTask` etc. | **Map display database**: what the map screen draws. Seven zoom layers of clusters of tiles holding polygons, polylines and labelled points. |
| `ED722a.LIT` (`kN172EUx13La.DB_LIT`) | 797 MB | `framework/Is/ISLIM/CISGdbLit*` (MainDirectory, Directory, LocDescTransform, HNRRange, TryBestMatch, CountrySet, SDSListHandler/FileHelper), `mmiOnLITSpellmMatch` | **Location index for destination entry**: town/street spell matching, house-number ranges, best match, country set, voice-entry (SDS) lists, and the POI database. Location descriptions resolve to XAC country IDs. |

**Consequences** (to be confirmed on hardware with the M1c rename disc):
- The map screen is drawn from the GDB. It carries its own copy of the road
  geometry (it matches the XAC links, see below), street names, area
  polygons (sea, parks, land) and POI labels. Road changes in XAC alone
  would route but not appear on the map.
- Destination entry spells against the LIT. The Vatican rename edits only the
  XAC street name, so the new name probably won't appear when typing an
  address or on the map, though route guidance might use it.
- An updated map needs XAC (routing and names), GDB (display) and LIT
  (address search) rebuilt consistently.

## GDB format

All integers big-endian. Coordinates use the XAC native units
(`lon = x / 72000`, `lat = y * 0.000009`): GDB polylines lie on the XAC road
links (Monaco: 73 % of polyline vertices within 32 units of an XAC node, the
rest are shape points between nodes). Decoded by `ntg1/gdb.py`, checked on
4,856 tiles from all seven layers (1.5 M elements, every tile parses to its
section boundaries exactly) and on the V16 GDB.

### File header (`gdb_c`, `0c3e7f08` and `0c3e8088`)

| Offset | V19 | Meaning |
|---|---|---|
| 0x00 | `DEADBEEF` | magic |
| 0x04 | `00000020` | header length (must be 20…34) |
| 0x08 | `66` | format byte (must be `0x66`) |
| 0x09 | `01` | flag |
| 0x0A | `5A3B85DD` | build time (2017-12-21) |
| 0x0E, 0x10 | `0000`, `0014` | u16 values returned to the caller (not interpreted) |
| 0x12 | `021F` | not consumed |
| 0x14 | `-2424832, 2949120, 3500000, 8000000` | bounding box `min_x, min_y, max_x, max_y` (lon −33.68…48.61, lat 26.54…72.00) |
| 0x24 | `07` | layer count (1…32) |
| 0x25 | `0, 0` | two u32 |
| 0x2D | 7 × `(u32 offset, u16 size)` | layer headers |

At +0xEF: build timestamp `20171202204257` and dataset `ED722`.

### Layers (`gdb_ebenen_header_c`)

| Offset | Field |
|---|---|
| +0x00 | u32 cell width, u32 cell height (native units) |
| +0x08 | u8 `pot_x`, u8 `pot_y`: a cluster is 2^pot × 2^pot cells |
| +0x0A | u32 min scale, u32 max scale (map scale 1:N this layer serves) |
| +0x12 | 16 × u32, all `0x7FFFFFFF` (unknown) |
| +0x52 | u8 coordinate **shift**: native = tile origin + (local << shift) |
| +0x53 | u8 (7, 6, 2, 1, 1, 1, 1): read only for tiles the unit makes up from road tiles (`0c3f64a2`) |
| +0x54 | 1,075 bytes: u8 flag (0), u16 count (268), 268 u32 values, the same on every layer (their meaning is open; no tile keys or counts) |
| +0x487 | u32 cluster count = `clusters_x × clusters_y` |
| +0x48B | per cluster `(u32 offset, u16 header size)`, then per cluster `(u16 tile count, u16 dictionary size)` |

Clusters form a row-major grid from (`min_x`, `min_y`), `clusters_x =
ceil((max_x − min_x) / (cell << pot))`.

| Layer | Cell | Cluster | Grid | Shift | Scale 1:N |
|---|---:|---|---|---:|---|
| 0 | 640 | 2^7 | 73 × 62 | 0 | 0 … 29,900 |
| 1 | 1,984 | 2^6 | 47 × 40 | 3 | … 149,900 |
| 2 | 3,968 | 2^6 | 24 × 20 | 5 | … 350,000 |
| 3 | 7,936 | 2^6 | 12 × 10 | 7 | … 749,900 |
| 4 | 15,872 | 2^5 | 12 × 10 | 8 | … 3,750,000 |
| 5 | 63,488 | 2^3 | 12 × 10 | 10 | … 12,500,000 |
| 6 | 253,952 | 2^3 | 3 × 3 | 12 | above |

### Clusters (`gdb_cluster_c`, tile list parsed at `0c3f54dc`)

A cluster header holds one 18-byte entry per tile, then a token dictionary,
and nothing else: all 7,255 headers of the file are rebuilt byte for byte
from the two (Dec 12). Its size in the layer header is `18 × tiles + 510 +
token text`; the dictionary-size field beside it is `510 + token text`, or
0 where the cluster has no tokens (the 510 zero bytes are written all the
same: that was the "more bytes than those two" of 73 % of the clusters).

| Tile entry | Field |
|---|---|
| +0 | u32 tile **key** |
| +4 | u16 `pot_x`, u16 `pot_y`: the tile spans 2^pot × 2^pot cells |
| +8 | u8 flag (always 0 here), u8 coordinate **bits** (8, 12 or 16) |
| +10 | u32 data offset (absolute in the file), u32 data size |

Key → (layer, x, y) in cells (`0c3f3b58`): bit 31 clear and bit 15 clear →
layer 0, x = low 16 bits, y = high 16 bits; bit 15 set → layer 1, x = low 15
bits; bit 31 set → layer = low half >> 12, x, y = 12 bits each (with bit 30
also set: 8-bit fields). Tile origin = (`min_x` + x·cell, `min_y` + y·cell).

**How a cluster is divided into tiles** (all 136,132 entries, Dec 12): a
tile is a square of 2^p cells or the half of one (`pot_x` = `pot_y` or
`pot_y` + 1), aligned to its own size, and the tiles cover every cell of
the cluster exactly once. A square has a south and a north half, a half a
west and an east one. Layer 0 has no tile above 2^5 cells (16 or more tiles
in each of its clusters, 490 at most, in Paris; the other layers at most
120, 45, 41, 17, 3 and 2). The coordinate bits are the smallest of 8, 12
and 16 that hold the tile's width `(cell << pot_x) >> shift`; the flag is
always 0 (it would select a second table that V19 does not have). Entries
are in Z-order of their first cells (x in the lower bit: south-west,
south-east, north-west, north-east), and the tiles' data follows the header
in the same order; empty sea (one polygon) and the empty tile are stored
once and shared.

**The unit** (`0c3f54dc`, `0c3f5b04`, `0c3f5880`) reads the header into one
block of memory and builds a table there that gives every cell of the
cluster its tile, from each entry's key and size (one byte per cell up to
255 tiles, two above). It checks neither the order of the entries nor
their shape; it needs every cell covered (the table is not cleared), the
key at the tile's first cell, and the data offsets rising with the
entries (`0c3f6a2c` finds a tile by its offset). Its limits are 65,535
tiles, a header of 64 KB and a tile of 64 KB (`0c3fa0d2`; a tile is
allocated at its own size); none on the elements of a tile was found. All
its checks only log.

Dictionary: 255 u16 cumulative end offsets, then the token text. Byte value
`c` (1…255) is a token if its entry is non-empty (`0c3f6a94`); tokens nest.
The dictionary assigns tokens only to byte values that don't occur as
characters, so plain text passes through.

### Tiles (`gdb_kachel_c`)

`u16 string table offset, u16 attribute table offset, u16 element count`,
the elements, the string table, then the attribute table (u32 entries up to
the end of the tile).

**Elements** (`0c408388` reset, `0c4084e8` next). Each starts with a head
byte. Prefix bytes come first: `0xA0|n` changes a class counter (n = 0: u16
follows; not seen in V19), `0xC0|f` sets the form for this and following
elements (initially 0).

| Form | Head byte | Then |
|---|---|---|
| 0 polygon | bits 0–1 name, 2–3 attribute, 4–6 count (1: u8 follows, 0xFF → u16) | point stream |
| 1 polyline | bits 0–1 name, 2–3 attribute, 4–5 count (0/1/2 → 2/3/4, 3: u8/u16), bit 6 side record | [side record], point stream |
| 2 point | bits 0–5 code (62: u8 follows, 63: u16) | u32 name, one fixed-width point |

Name mode: 0 repeat previous, 1 none (`0x3FFFF`), 2 previous + s16, 3 u32.
Names `0x3FF40000 + i` refer to string i of the tile. Attribute mode: 0
repeat, 1 u8 index into the attribute table, 2 u16 index, 3 literal u32.

**Point stream** (`CISGdbTileElementPointIterator`, `0c3fea74`), MSB-first
bits: 1 flag bit F, 2-bit mode, 5-bit width W, reference point X0, Y0 with
*bits* bits each. Mode 0: each point is (X0 + W bits, Y0 + W bits). Mode 1:
two 5-bit widths A, C, a first point (X0 + W bits, Y0 + W bits), then per
point sign + A bits and sign + C bits as deltas. Mode 2: two-point segment
(W-bit extents and two orientation bits). With F set each point carries 2
more flag bits: the flags of the polygon edge from this point to the next
(2: the edge is not outlined, as along a tile border or where an area was
cut in pieces; only 0 and 2 occur). Every polygon of the file has F, no
polyline has. The stream is padded to a byte.
Single points: 8 bits → u8 x, u8 y; 12 → `b0 + (b2&15)<<8`,
`b1 + (b2&0xF0)<<4`; 16/24/32 → plain.

**Side record** (polylines with head bit 6, `0c3fde50`): first byte bit 7 →
4 bytes; bit 6 → count-dependent length; else u16 size at +2. Content not
decoded. Only road lines have one, and not few (Dec 12): 3.4 % of the
polylines of layer 0 (63 % of its motorway lines, 65 % of category 1),
25 % on layer 1, 39 %, 61 %, 33 % and 31 % on layers 2 to 5.

**Strings** (`0c3fa5a0`): u16 count; every 256th and 16th string is preceded
by a skip byte (0xFF → u16); header byte = prefix length (from the previous
string) << 5 | new length (31 → u16 follows); then the bytes, which expand
through the cluster dictionary. Point labels can hold extra lines
`0<postcode>`, `1<town>`, `2<street>`, `4<phone>`; road names carry suffixes
such as `~P§A8`.

**Attributes (observed around Monaco, not decoded):** polylines
`0x00XXYYCC` with a road category `CC`: 0 motorway (A8 "La Provençale"),
1–3 main roads, 4 and 6 local streets, 7 lanes, 8 and `0x0C` unnamed lines
(`0x0C` probably the railway);
polygons 0x10 sea, 0x12 park, 0x13 built-up area (Dec 7, [AREAS.md](AREAS.md)), 0x14 industrial zone, 0x1B hospital, 0x1C
cemetery, 0x1F country land (named `FR`, `MO`). Point codes are POI/label
categories.

### Monaco example

`python3 -m ntg1 gdb ISO at 7.4246 43.7384` → layer 0 cluster 1715
(124 tiles, 202 tokens). Tile `0BA8120C` (2^2 × 2^1 cells, 12-bit) holds 807
elements (25 polygons, 509 polylines, 273 points) and 487 strings
(`PORT DE MONACO`, `BOULEVARD RAINIER III`, …). The viewer draws it with the
"GDB display layer" option on any XAC tile (checked in Chrome on
`ED722_MO00_1.xac`, also over the OpenStreetMap background: 98 polygons,
1,539 polylines and 875 points around the tile, roads and labels aligned
with OSM, layer switching works, no script errors; overlapping labels are
skipped; Node test `viewer/tests/test_gdb_layer.mjs`);
`ntg1 gdb ISO geojson …` exports GeoJSON.

### Not decoded yet (GDB)

- The meaning of the 268 values in each layer header's 1,075-byte block.
- Attribute and point-code meanings; the side records; the class prefix
  (unused in V19).
- How elements tie to XAC links, if at all (needed only if the firmware
  matches displayed roads to routing links, for example for the route
  highlight). `CIsGdbRouteAdministration`/`gdb_route_c` are the places to look.
- The 225 MB between the last layer header (ends at 81,261) and the first
  cluster (224,866,632) were not read until Dec 13: the first 95,105 bytes
  are still not decoded (32-byte records and a structure with its own
  bounding box, a 1,000-unit grid and an offset table); the rest are the
  route reference tables, see "The route line and the reference tables".
- The string-table skip values near 250: the original sometimes writes 248
  in the long form and 250 in the short one (2 of 1,139 sampled tiles);
  both decode the same.

### The route line and the reference tables (Dec 13, `ntg1/gdb_refs.py`)

The blue route line is not drawn from the route's own coordinates. For
every routing link of the route the unit looks for the piece of a road
line of the map that shows it, per map layer, and paints that. The map
file holds tables for this lookup, the **route reference tables**
(`CISGdbRefTableDirectory`, parser `gdb_verweise_c` `0c40b608`, finder
`0c3f8748`): 224.7 MB on the original, 16 % of the file.

**Where they are.** Header offset `0x203`: u16 number of tables, u32
offset of the directory, u32 its size (8 bytes a table: u32 offset, u32
size; 0, 0 = no table). On the original: 28,384 tables, directory at
176,366, tables from 403,438 to 224,866,630, the first cluster two bytes
later. The tables follow each other without gaps.

**A table** (format version 32) starts with seven 10-byte heads, one per
map layer 0 to 6 (u32 offset of the layer's part in the file, u32 its
size, u16 its number of links) and a zero u32. The parts follow, each on a
multiple of four bytes; a layer without links has a part of two bytes
(count 0). A part: u16 number of links, then per link

- a lead byte: bit 7 set = the link's offset is the previous one plus one
  byte, else three bytes hold it; bits 5–0 = number of references (63: a
  count byte follows; 255 there: a u16 follows);
- its references, each a lead byte and operands. Bits 7–6, the tile key:
  0 as in the reference before, 1 a signed byte, doubled, added to the low
  half, 2 a signed byte shifted to bit 17 added to the high half, 3 four
  bytes. Bits 5–3, the element number: 0–3 added to the one before, 4 two
  bytes, 5 a signed byte added, 6 two less, 7 one less. Bits 2–0, the
  points: 0 the whole line, 1 from the start to point u8, 2 from point u8
  to the end, 3 two 4-bit numbers, 4 two bytes, 5 two u16 (0 = the end),
  6 point u8 and the next, 7 point u16 and the next.

So an entry says: this link is drawn as points A to B of element N of
tile K, and a link that crosses a tile edge or runs over two lines has
two or three references. All 28,384 tables of the original read to their
last byte with this, and `gdb_refs.encode_table` writes them back byte for
byte. On one Czech tile (32,756 links) every reference names a road line
with the points it gives, and the link's ends lie on it (layer 0: 1,485 of
1,485 within 30 map units; layer 1: 8,938 of 9,572, the rest within 100).
Few links have an entry on layer 0 (4.5 % there), 29 % on layer 1, 11 % on
layer 2.

**Which table and which offset: the unit's own numbering.** The routing
kernel knows a link by the number of its vector block on the disc and the
byte offset of the link's forward entry in the framed block
(`ntg1/geometry.py`: `recordOffset`). For the map this is translated
(`CISGraVidTranslator`, set up at `0c2ca6e4`, translation `0c2ca950`) in
one of three ways, chosen from the disc's own tile table when the disc is
loaded:

1. fewer than 32,768 blocks on the disc: table = the block's number,
   offset = the byte offset;
2. otherwise, with at most 32,766 level-1 blocks: table = the block's
   place among the level-1 blocks of all tiles, counted in tile order,
   offset = the byte offset;
3. otherwise (the original: 64,729 blocks, 56,765 of them level 1): a
   table serves two level-1 blocks. Table = place among the level-1
   blocks / 2, offset = byte offset / 2 without its lowest bit, plus
   16,384 for the odd block. The number of tables is (level-1 blocks
   rounded up to even + 2) / 2 = 28,384, the count in the file's header;
   blocks of levels 2 to 4 get the last number, whose directory entry is
   empty.

Nothing of this is stored: the unit counts it from the tile table. On 64
blocks of four tiles of the original every table entry is a link of the
block the third way gives (100 %).

**What the unit does with the answer** (finder `0c3f8748`, conversion of a
route `0c4016f8`): an entry found: the named piece is painted. A table
without an entry for the link: on layers 1 and up the link is painted from
the route's own points; on layer 0 the unit matches the link to the
tile's road lines itself (next paragraph). No table at all (on the
original: the blocks of levels 2 to 4): the conversion of that link ends
with an error code; what is painted then was not traced.

**The unit's own matching on layer 0** (`0c3f890c`, read Dec 13). It
knows only the link's two end points. With both in one map tile it goes
through the tile's road lines (polylines of categories 0 to 7) in element
order, skips a line whose bounding box does not hold both points, and
takes the **first line that has a point exactly equal to each end**; the
piece between the two is painted, lower point number first. There is no
tolerance and no look at shape, length, direction or name. While it scans
a line, a later point equal to an end replaces the earlier one until both
ends are found. With the ends in two tiles it looks for a line of the
first tile that has the first end and a point on the second tile's edge,
then for a line of the second tile with that edge point and the second
end. No line found: an error code, as without a table.

So the unit paints the wrong piece in two cases, and the original avoids
both with table entries (measured on one Czech tile, 32,756 links):

- **Two lines hold both end points.** A side street that leaves a road and
  comes back to it shares two points with the road; in element order minor
  roads come first, so the piece of road between the two points would be
  painted along the side street. The original has a layer-0 entry for 253
  of 255 such links and for 10 of 30,930 links with one line only. The
  entry names the line on which the two points are neighbours, from the
  first to the second (209 of 209 where there is such a line).
- **An end is not a point of any line** (the map line was thinned): 1,129
  links, all with an entry.

A third case does not occur on the original: **a line that passes a point
twice**. The original has no closed road line and none that touches
itself (0 of 31,350 in that area). On a closed line of n points the link
that ends on the closing point is matched as points 0 to n-2: the rest of
the ring.

Both happened on v6 (car test, faults 4 and 6): in the home routing tile
97 links are matched to another line and 181 to the wrong part of a line
that passes a point twice (26,978 lines, 217 of them closed). One of the
97 is the short route's loop near its end; the roundabout painted all
round is one of the 181.

**The fault this explains (v6 car test, fault 5).** A disc with fewer
blocks than the original is numbered another way, and a disc where a
rebuilt tile has more or fewer level-1 blocks moves the numbers of every
later tile. Up to Dec 13 the builder copied the original's tables as they
were. On the region-6 disc v6 (8,064 blocks: the first way) every link
therefore looked into the table of an unrelated pair of blocks somewhere
in Europe. Most links find no entry at their offset and are painted the
fallback way, which is why the route line was there at all. A link whose
offset happens to exist in the foreign table gets a valid answer: a road
line in another country, whose tile is still on the disc. That piece is
painted there, and the link's own stretch stays bare. In the home routing
tile of v6 this hits 2,154 of 32,199 links on layer 1 (6.7 %), 911 on
layer 2 and 204 on layer 0. On the southbound D8 north of Praha three
links are hit on layers 1 and 2 and none on layer 0; one of them is a
307 m link beside Panenské Břežany, where the car test saw the gap at the
500 m scale and a whole line at 200 m. Its foreign entry names a road line
near 42.0° N, 25.0° E. The photo's gap is 400 to 500 m long: the link
before it is 218 m, and a run of links painted from the route's points
may end one link early (a route part carries one point per link); that
part is a guess, not read in the firmware. Blocks of levels 2 to 4 also
read foreign tables on such a disc.

**The fix: the tables are written for each disc** (`gdb_refs.rebuild`,
called from `subset.builder` through `gdb_writer.build_gdb(refs=…)`):

- the directory has the number of tables the disc's numbering asks for;
- a level-1 block whose links are where they were on the source disc
  (same tile, same block of the tile, the same forward-entry offsets:
  `subset.link_layout`) takes its links' entries along to its new table
  and offsets. Renumbering and border slots patched in place leave a block
  so;
- an entry that names a map tile whose content is new (rebuilt from OSM,
  blanked by a subset, divided) is left out;
- a block of a tile rebuilt from OSM gets a table of its own. On layers 1
  to 6 it has no entries, so its links are painted from the route's
  points, as on v6 before but without the foreign hits. On layer 0 it has
  an entry for every link between two points that more than one road line
  of the new map tile holds (`gdb_refs.shared_pairs`, `link_ends`,
  `entries_of`): the line on which the two points are neighbours, as on
  the original. Every other link is left to the unit's own matching,
  which is right for it;
- the map itself gets no road line that passes a point twice
  (`gdb_country.open_lines`; [ROUNDABOUTS.md](ROUNDABOUTS.md));
- block numbers that are not level-1 blocks have no table, as on the
  original.

The clusters follow the new tables, so the file shrinks on a subset
(Luxembourg alone: 320 KB of tables for 53 blocks). Tables are written
again whenever the numbering, a level-1 tile or a map tile differs from
the source disc's, also on a full-Europe disc with one rebuilt country.

**Desk check**: `python3 -m ntg1 gdb DISC.iso refs [SOURCE.iso]` reads
every table of a disc against its own routing blocks: the number of
tables is the one the unit will count, every entry belongs to a link of
its block, every reference names a road line of the disc's own map with
the points it gives, and (with the source disc) a block with the source's
links finds what it found there or nothing. For a block of new links it
also plays the unit's own matching (`gdb_refs.UnitMatch`): an entry must
name the piece between the link's own end points, and a link without an
entry must not be matched to another line or round a ring; it must have
no entry above layer 0. A Luxembourg subset passes with all 53 blocks as
on the source (8 s). A whole-Europe disc with Monaco built from OSM
passes (17 min): 10,305 blocks and 18.9 million links, 10,302 blocks as
on the source, 3 new blocks with 17 new entries, 1,922 links matched to
their own line and 39 over two tiles. Its kept blocks lost 475, 2,341,
14,558, 5,794 and 18,780 entries on layers 0 to 4: links of France around
Monaco whose entries named a rebuilt map tile (the tiles of layers 3 and
4 are large). v6 fails the check from the first table on.

`czechia-osm` v7 (Dec 14, region 6 with Czechia from OSM) passes (about
an hour, most of it the 66 Czech tiles): mode 1, 8,064 tables, 6,789
blocks and 11,673,964 links; 5,342 blocks as on the source with all
their entries; 1,447 new blocks with 14,426 entries on layer 0 and none
above; 2,478,472 new links matched to their own line, 34,072 over two
tiles, none to another line, round a ring or to no line. Its kept blocks
lost 14,783, 217,673, 123,227, 64,845 and 111,391 entries on layers 0 to
4 (map tiles blanked by the subset or rebuilt). Every reference a link
finds names a road line of the image with the points it gives: 292,564,
2,998,694, 1,324,993, 591,591, 544,496, 400,902 and 307,778 on layers 0
to 6.

`python3 -m ntg1 gdb DISC.iso link-refs TILE LON LAT LON LAT` prints the
entries of the links between two points, with the points of the lines
they name, for a look at one place. `TILE` is the routing tile's code
(`CZ0E`, from the member `ED722_CZ0E_1.xac`), not a map tile key. Element
numbers belong to one image: the same road is another element after any
change to the tile's lines (a line cut open, a road of another class, an
area more or less before it).

**What the stale tables named on v6.** Over all level-1 blocks of v6, the
foreign entries that links hit name a real line in 7,890 cases on layer 0
and 80,651 on layer 1; but 99,176 and 505,213 name an element number in a
blanked tile, 1,063 and 1,931 one beyond the last element of a tile with
content, 1,661 and 20,372 an element that is an area or a point, and 3,634
and 14,139 a point beyond the line's end (layers 2 to 4: 27,347, 11,544
and 11,359 points beyond the end, in rebuilt Czech tiles). What the unit
does with such an entry was not traced. The unit converts a route right
after calculating it, so this is a candidate for the crashes of the v6
car test (fault 1), no more than that.

**Open.**
- A kept link loses its entry on a layer where the map tile it names was
  rebuilt (the Monaco numbers above; for a country the neighbours' links
  on layers 2 to 4). It is then painted from the route's points. The cure
  is the same as for the next item: entries for rebuilt tiles on every
  layer.
- Layers 1 to 6 of rebuilt tiles have no entries. The original has them
  for 29 % of links on layer 1; without one the unit paints the link from
  the route's points, which the car showed to work.
- Links that cross a map tile edge are matched over two tiles. On v6, 20
  links of the home tile find no line that way (in 18 the first tile's
  line touches the second tile at both of its ends, and the unit takes the
  wrong one as the crossing point). The original gives such links an
  entry with two references; the builder does not yet.
- What is painted after the error code (no table, no line): the caller
  waits half a second and leaves its loop (`0c42d720`); whether the line
  stops there or the link is skipped was not traced.
- The first 95,105 bytes of the region before the tables.

### Road polylines (attribute decoded Dec 1)

Matched against the XAC links they lie on (Luxembourg and Monaco, 7,479
layer-0 polylines):

| Bits | Meaning |
|---|---|
| 0–7 | category: 0 = motorway (and class 1), 1 = class 2, 2 = class 3, 3 = class 4, 4 = local road, 6 = restricted local road, 7 = pedestrian; 8, 9, 12 = non-road lines (ferry `FÄHRE …`, rail, rivers, borders) |
| 9 / 10 | one-way along / against the polyline's point order (443 and 390 cases right, 1 wrong) |
| 11 | tunnel |
| 12 | bridge |
| 13 | ferry line, in the category of its class (never 0 on layers 0–3; on layer 4 class 1 is `0x402000`, the road bit stays) |
| 17–19 | label priority: 0 = unnamed, 1–7 rise with the street's total length (medians about 100 m … several km) |
| 20–21 | pedestrian (with category 7) |
| 22 | set on categories 1–7, clear on category 0: a motorway is `0x000000` plus tunnel, bridge, direction and priority bits (Luxembourg, Dec 3: `A1`, `A3`, `A6` of class 1 and `A13`, `A7` of class 2 alike; class-2 roads that are not motorways are `0x400001`) |

Layers: 0 holds all roads, 1 classes 1–4, 2 classes 1–3. Labels are the
street names in natural order (`CENTRO DEL BOSCO, VIALE` →
`VIALE CENTRO DEL BOSCO`; the rule fits 97 % of matched streets), upper
case, French names without accents. Element order in a tile: areas,
non-road lines, roads from category 7 down to 0 (major roads drawn last),
points; strings in order of first use.

### Generator (`ntg1/gdb_generate.py`)

`regenerate_tile` / `regenerate_area` keep a tile's areas, non-road lines
and points, and replace the road polylines that the road model covers
(most of the line within 15 m of a model link) with polylines built from
the model: clipped to the tile, attribute and label by the rules above,
label priority from the street's total length. Roads the model doesn't
cover (across a border) stay. Labels use the cluster dictionary's tokens
where they fit; a letter whose byte is a token is written without its
accent. `ascii_only=True` writes every label without accents
(`PŘÍČNÁ` → `PRICNA`), as the disc's Czech labels are; `regenerate_area`
passes it through. Small areas of a large country come from
`model_osm.from_osm_file(path, box=…)`, which reads only that box of the
extract (`osm_pbf.read_osm_box`: three passes, nodes in the box, then the
ways and relations touching them, then their other nodes; about 10 minutes
for the Czech extract, cached).

Checked on Monaco's four layer-0 tiles, generated from the disc's own XAC
tile: areas, other lines and points are unchanged, road length per
category is within 1 % of the original, and the drawn map is visually the
same. Generated from OSM 2026 the tiles show the current network (more
footpaths, some class differences). Test discs `gdb-monaco` and
`gdb-monaco-osm`. Not yet: layers 1–6 (generalization), areas, labels and
POI points from the model. Built-up areas (polygon type `0x13`)
from OSM residential land use are added on layers 0 and 1 since Dec 7
(`ntg1/gdb_areas.py`, [AREAS.md](AREAS.md)).

### Writer (`ntg1/gdb_writer.py`)

`encode_tile` writes a tile from elements, raw (token-coded) strings and
the attribute table; `build_gdb` writes the whole file with some tiles
replaced; `rename_labels` renames a map label. Rules reproduced from the
original (measured on 1,139 tiles across all seven layers):
- Element names: "none" is always written explicitly; otherwise repeat,
  s16 difference, or literal u32. Attributes: repeat, table index (u8,
  u16) or literal.
- Point streams: reference point = minimum corner; mode 2 for every
  two-point line; widths minimal but at least 1 bit (also for mode-1
  differences); mode 1 keeps the bounding-box width for its first point.
  Mode 0 or 1 is otherwise the original's choice (no simple size rule;
  `keep_modes` keeps it, the free choice takes the smaller and is as
  small as the original in total).
- Counts of 250 points or more use the long form (0xff + u16).
- Strings: front-coded within each group of 16 only (a group starts with a
  whole string), up to 7 shared bytes; skip values before every 16th and
  256th string give the distance from after the value to the next group's
  skip value of the same kind, 0 for the last group, long form from 250.
- File: everything before the first cluster is copied; clusters follow in
  (layer, index) order, each header 4-byte aligned and followed by its
  tiles; the original's tile sharing (identical fill tiles stored once) is
  kept, a replaced tile gets its own copy.

Checked: 1,137 of 1,139 sampled tiles re-encode byte-identically and all
decode to the same content; with free mode choices, too. `build_gdb` with
no replacements rebuilds the 1.4 GB file byte for byte. The `rename-all`
test disc renames `VIALE CENTRO DEL BOSCO` in tile `0A6A1444` (layer 0).

### A country's roads, layers 0–4 (`ntg1/gdb_country.py`, Dec 3)

Measured on Luxembourg (the original tiles against the road tiles `LU00`–`LU02`):

| Layer | Road categories | Labels | Shape |
|---|---|---|---|
| 0 | all | street name and road numbers | as the road tiles, a vertex about every 50 m |
| 1 | 0–3 | street name and road numbers | about every 250 m; no one-way bits from here up |
| 2 | 0–2 | road numbers only | about every 500 m |
| 3, 4 | 0–1 | road numbers only | about every 0.9 and 1.3 km |
| 5, 6 | 0–1, Europe at a glance | | left as they are |

A label is the street name, then `~` and each road number as
`<shield letter>§<number>`: `ROUTE D'ARLON~W§N6`, `V§A13`, `W§N4~W§N31`. The
shield letter depends on the kind of number and on the country: Luxembourg
writes `V` for `A`, `W` for `N`, a space for `B` and `U` for `E` roads, and
shows no `CR` numbers; the generator learns the letters from the original
roads inside the area ("Road numbers" below). From layer 1 up the original
also draws a motorway's two carriageways as one line.

`gdb_for_tiles(gdb, report, osm)` draws the area of rebuilt road tiles from
the roads they were built with (`osm_xac.build_group` reports them: ends,
attribute word, pair words, OSM tags):
- **Which old roads go.** A point belongs to the area when the nearest
  road of the original road tiles is one of the rebuilt tiles' (`Area`, the
  rule that also decides which OSM roads a tile takes). An old road line
  with every vertex in the area is removed; one that leaves the area keeps
  the part outside, with one vertex more at each cut; everything else in
  the tile (areas, rail, water, borders, points) stays.
- **Categories.** From the attribute word of the built link (so the map
  agrees with the routing classes); category 0 is OSM's `motorway`, and on
  layer 4 class 1 as well ("Motorways" below). A numbered road is drawn in one
  category along its whole
  length, the one most of its length has: where a piece of the rebuilt
  tile has no old road under it, its class comes from a template and can
  differ, and on the overview layers that would be a gap. A number that is
  mostly on motorway (A1, E85) lifts its other pieces to category 1 only.
- **Lines.** Built links are joined end to end; a line runs on through a
  junction where two ends of its kind (category, tunnel or bridge, name,
  numbers) meet, and at a fork of more than two the straightest pair runs
  on (within 60° of straight). Layer 0 keeps the one-way direction; layers 1–4
  simplify the shape (Douglas-Peucker, 3 grid steps on layer 1, 1 step
  above) and leave out short lines that touch no other; layers 2–4 have no
  bridge bits and no dead ends shorter than four grid steps. Both
  carriageways of a motorway stay on every layer: at those scales it looks
  the same and cannot leave a gap.
- **Roads the routing tiles leave out.** The map draws pedestrian streets
  (category 7), and as restricted local roads (category 6) the service
  roads other than parking aisles and driveways and the paved tracks
  (`osm_tile.minor_roads`), which the original has as roads, unless the
  routing tiles were built with them (`include`). The first image of
  `luxembourg-osm` had those roads on the map only; from v2 they are in
  the routing tiles, and only pedestrian streets are map-only.
- **Label priority** from the length of the street: the lines with that label that lie
  within 300 m of each other (until Dec 22 all lines of the country with it, so that a
  common name had priority 7 in every village; on V19 1 % of the local roads have it),
  capped at the highest value the original uses on the layer (5 on layer
  2, 4 on layers 3 and 4).

Luxembourg, generated from the disc's own road tiles (a round trip): road
length per category within 2 % of the original on layer 0, apart from the
motorways of class 2, which only OSM's tags identify. From OSM (test disc
`luxembourg-osm`, image v3): 157 tiles of five layers change (124, 25, 5,
2, 1). Road lines inside the country, original → new, in km:

| Layer | Motorway (0) | 1 | 2 | 3 | Local (4) | Restricted (6) | Pedestrian (7) |
|---|---|---|---|---|---|---|---|
| 0 | 318 → 408 | 228 → 257 | 556 → 606 | 1,979 → 1,951 | 4,159 → 4,204 | 1,259 → 2,163 | 37 → 41 |
| 1 | 181 → 405 | 221 → 254 | 545 → 597 | 1,941 → 1,925 | | | |
| 2 | 156 → 402 | 204 → 250 | 481 → 590 | | | | |
| 3 | 152 → 342 | 194 → 233 | | | | | |
| 4 | 158 → 342 | 163 → 200 | | | | | |

The motorway figures from layer 1 up are twice the original's because both
carriageways stay; on layer 0 OSM's motorway links count as motorway. The
restricted roads are more: service roads and paved tracks that the disc
lacks come in as restricted (class 6, [ATTRIBUTES.md](ATTRIBUTES.md)).
Lines on layer 0: 22,458 → 33,946; with a street name 13,854 → 17,262;
with a road number 1,481 → 2,519 (OSM carries the number along the whole
road).

**Road numbers (Dec 22).** Read from the labels of all road lines of V19 (layer
0: 1,041,314 with a number, layer 1: 799,235, layers 2 to 6: 108,567):
- **Numbers without letters** are 12 % of all: the national roads of
  Bulgaria, Czechia, Denmark, Estonia, Finland, Greece, Hungary, Lithuania,
  Norway, Poland, Slovakia, Sweden and Switzerland have them (motorways and
  E roads apart). In Czechia 95 % of the numbers on layer 0 are such: `ü§3`,
  `ü§35`, `ü§603`.
- **The number of digits can tell the shield.** Estonia writes `µ§4`, `¶§59`
  and `·§103` for its main, basic and other roads. Lithuania, Latvia and
  Czechia have one letter for all.
- **Single numbers can differ from their kind.** Estonia's 10 and 92 are main
  roads (`µ`), Finland's roads 1 to 30 have another shield than 40 to 98, and
  both of Norway's shields (`v`, `w`) stand on numbers of two and three
  digits. One letter for all numbers without letters would be wrong on 32 % of
  such labels in Finland, 21 % in Estonia and 19 % in Norway; the most
  frequent letter for each number of digits (`gdb_country.number_kind`), with
  the numbers that have another one listed on their own, on none in Finland
  and Estonia and 4 % in Norway.
- **No number of four or more digits is on the map, on any layer.** The
  routing tiles have them (`ZF-NAMEN`, the list words of the links): 1,525
  Lithuanian ones on 11,900 km of roads, and Czechia's roads of the third
  class. A kind the original never writes in the area is left out, as
  Luxembourg's `CR` numbers are.
- **A label has at most two numbers, both with one shield letter** (280 lines
  in Portugal have two letters). `road_numbers` keeps to that: OSM's `ref`
  can list five roads.
- **A cluster's dictionary can have taken a byte that only the new labels
  need**: a shield letter, a digit, `§` or `~`, where the original's labels
  did without. Over Lithuania `¹` is a token in 9 of the 24 clusters of
  layer 0, because the A roads there are written as E roads; in 12 clusters
  of layer 0 with few labels (the north of Sweden and Finland, Albania) a
  digit is. In none of the 7,255 dictionaries is such a character part of a
  token's text, so a label cannot have it at all. `encode_label` wrote the
  letter without its accent, `¹§A1` as `1§A1`, a shield code no label of the
  original has, and left the digit out, `E45` as `E4`. `writable_label`
  gives such a number the plain shield, a space, which 65 % of all numbers
  on layer 1 have (France's D roads, Poland's national roads), and leaves it
  out if a digit is missing. In the head unit's own switch from the
  letter to the sign type (HU 21.090, file offset `58A5C0`, read from the
  file, not seen on a unit) `¸`, `¹`, `º` and the space have one type, 0;
  `1` has type 66, a plate of another shape.
- **A road with an E number and a national one shows one of them, and which
  one depends on the country.** Compared on the links that carry both (their
  list words) with the line drawn there: the E number on all of them in
  Denmark, Estonia, Latvia, Lithuania, Norway and Sweden and on Belgium's
  motorways; the national one on 78 % in Bulgaria and on 99 to 100 % in
  Czechia, Finland, Hungary, Luxembourg, Romania and Slovakia, where an E
  number stands only on pieces without another. `shield_letters` tells the
  two apart by the length of an E number's lines against another number's (km
  on layer 0: Lithuania 358 and 37, Latvia 277 and 45, Estonia 192 and 38;
  Luxembourg 9 and 13, Bulgaria 48 and 131, Czechia 3 and 45), and
  `road_numbers` prefers the E numbers that the original has there (not
  Belgium's E46, whose roads show `N89`). OSM has them in `int_ref`.
- **Countries built together** each have their own letters and their own rule
  for E numbers (`gdb_for_tiles`): one letter for all would be Lithuania's `¸`
  on every E road of the Baltic states, and Belgium's plate on the N roads of
  the Netherlands and Luxembourg.

| Country | Shield letters on V19 |
|---|---|
| Lithuania | `¸` E, `¹` A, `º` three digits |
| Latvia | `Æ` E, `Ç` A, `È` P |
| Estonia | `´` E, `µ` one digit, 10 and 92, `¶` two digits, `·` three |
| Czechia, Slovakia | `ä` E, `ö` D, `ü` one to three digits |

**Motorways (Dec 22).** The lines of V19 under the disc's own links of routing
class 1, ramps left out (km as category 0 and as category 1):

| Layer | Lithuania | Latvia | Estonia | Luxembourg |
|---|---|---|---|---|
| 0 | 598, 1,014 | 0, 1,060 | 0, 418 | 153, 0 |
| 3 | 441, 894 | 0, 1,007 | 0, 354 | 145, 3 |
| 4 | 1,567, 3 | 1,072, 0 | 418, 2 | 161, 7 |

So category 0 is a motorway on layers 0 to 3 and any road of class 1 from layer
4 up. Class 1 as category 0 everywhere, as the generator had it, made motorways
of 2,250 km in Lithuania where the original has 618 km. Ramps have category 0 on
none of 1,990 km in the three Baltic countries and on 3 % in Czechia.

**A tile's limits.** Over all 103,540 tiles of the file the largest has
32,117 bytes and the fullest 1,418 elements, so the compiler divides a tile
before 32 KB. `rebuild_tile` keeps to 32,000 bytes and 1,400 elements:
where a tile would pass them, the least of its roads give way, unnamed
before named and short before long: those only the map has, then
restricted local roads, then unnamed local roads (on an overview layer,
unnamed roads of its lowest category). Luxembourg v3: 93 pedestrian lines
in the fullest tiles of layer 0, no routing road; the fullest tile has
31,721 bytes and 1,300 elements. A tile that is still over the limits is
refused. That was the rule until Dec 12, and it still is where a tile
cannot be divided (below).

**Dividing a tile (Dec 12).** Where V19 had few roads its tiles are large,
and OSM's roads do not fit: the first Balkans build left 358,306 road
pieces out on layer 0 (102,708 of them named), 14,333 on layer 1 and
about 3,000 to 7,000 on each of layers 2 to 4. With all its roads the
Belgrade tile needs 225 KB and 11,047 elements, where V19's had 11 KB; 180
tiles of layer 0 are over the limits. `rebuild_tile` now divides such a
tile the way the original's tiles are divided ("How a cluster is divided
into tiles" above) before it leaves anything out:
- a square tile becomes a south and a north half, a half a west and an
  east one, and each piece is fitted the same way, so a tile is divided
  only as far as its content needs (Belgrade: 11 or more tiles);
- **areas** are clipped to the piece; an edge keeps its flag when it is
  cut, and every edge along the piece's border gets flag 2 (not outlined),
  as 99.8 % of the original's edges along a tile border have;
- **lines** are cut on the border with the cut point rounded to the grid,
  the same point in both pieces (the original's neighbours share theirs in
  99.5 % of the cases); a line that only runs along the cut belongs to the
  piece above or to the right; a cut line loses its side record;
- a **point** goes to the piece it lies in (on the cut: the one above or
  to the right, the unit's own rule for a cell); none is repeated;
- the order of the elements stays; each piece has its own strings and
  attribute table, and the coordinate bits of its width;
- `build_gdb` writes the cluster with the new entries in Z-order, the data
  in the same order, and the cluster's header size and tile count in the
  layer header.

A cluster takes no more tiles than the fullest of its layer on the
original (490, 120, 45, 41, 17 on layers 0 to 4; the unit's memory for a
cluster is not known, so the original's own range is kept). Beyond that,
and in a tile of a single cell, the least roads give way as before
(`full_not_divided` in the build's map counts). The tile limits stay at
32,000 bytes and 1,400 elements. Not tried on the unit: nothing new for
its reader (clusters with many small tiles are what dense cities are on
the original), but no disc of ours has changed a cluster's tile list
before.

**A screen's limits (Dec 22).** The original's largest tiles do not lie side by side.
In a window of two by two cells, which touches four tiles at most where they are large,
V19 has at most 107,268 bytes, 39,981 points and 3,889 lines on layer 0, 97,164, 30,023
and 4,174 on layer 1, 83,012, 28,976 and 3,422 on layer 2. A build of Lithuania had
116,478 bytes at one place on layer 0 and 100,849 with 35,830 points at one on layer 1. A
tile that a build adds something to is therefore divided when it has more than a quarter
of one of these (`SCREEN`), as long as a quarter of the cluster's tiles is still free;
tiles that get nothing stay as they are. This is caution, not a known fault: in a window
of three by three cells V19 reaches 180,799 bytes, more than any build of Lithuania.

Checked (Dec 12–13, on the build Mac):
- **400 tiles of V19 divided on their own content** (layers 0–4, the
  limit set to a third of each tile, 3 to 10 pieces each): squares and
  halves, aligned, the tile covered once; every piece parses; the points
  and the texts are the original's; area per kind and line length per
  kind agree to the grid's rounding (worst 1.3 %, a line of 110 units);
  33,555 edges along the new borders, all flagged; no edge inside a piece
  newly flagged. The first run drew a line twice where it ran along a
  cut (26 tiles, mostly borders and rivers on the overview layers):
  fixed, such a stretch belongs to the piece above or to the right.
- **The Balkans build again** (`test-balkans-osm-v2.iso`, Dec 13): nothing
  left out on any layer. Tiles divided, layer 0 to 4: 216 into 800, 22
  into 56, 5 into 17, 2 into 8, 2 into 7; the largest tile has 31,885
  bytes, the fullest 1,398 elements. 52 clusters have a new tile list
  (36, 11, 3, 1, 1); the fullest has 69 tiles on layer 0 (16 on V19),
  16, 9, 10 and 7 on layers 1 to 4. Read back from the image against
  V19: in all 52 the entries are in Z-order, the tiles cover the cluster
  once, the data offsets rise, the header size and the counts in the
  layer header fit, and all 1,488 tiles parse; the clusters the build did
  not touch are the original's byte for byte. Road lines on the map of
  the area, first image → second: layer 0 167,459 → 272,009 km (321,935
  → 695,395 lines), layer 1 58,096 → 66,804 km, layer 2 40,704 → 51,381
  km, layer 3 27,752 → 33,353 km, layer 4 26,323 → 32,344 km. The
  Belgrade tile had no road line at all on the first image (over 64 KB,
  every road gave way) and has 11,512. The map file grew by 10.6 MB; the
  map stage takes as long as before (27 min).

**Settlements (Dec 22, `ntg1/gdb_places.py`).** The name of a town or a village is a
point. On all 383,548 of layer 0 (and 522,072 of layers 1 to 6):

- **The code tells the size**, by the names of the head unit's own style table
  (`poi.centerCity1000` ... `poi.centerCity0`, `poi.centerStadtteil`) and the
  towns that have it:

  | Code | People | Points on layer 0 |
  |---|---|---:|
  | 0x43 | a million and more | 18 |
  | 0x44 | from 500,000 | 44 |
  | 0x45 | from 100,000 | 499 |
  | 0x46 | from 20,000 | 3,860 |
  | 0x47 | from 10,000 | 4,537 |
  | 0x48 | from 5,000 | 7,749 |
  | 0x49 | fewer, or not known | 366,841 |
  | 0x4A | a quarter of a town | 0 |

  A country's capital has 0x400 more (Vilnius 0x444, Vaduz 0x448). Nothing else
  is in the element: the class is never set, the text is the name alone (35
  characters at most) without the lines that POI labels have.
- **They are the first of a tile's points**, in the order of their codes
  (without the 0x400), and all other points follow. So it is in each of the
  66,382 tiles that have a settlement. The head unit takes them as one run of
  the tile's points, from the first with a code of 0x43 to 0x4A and as many as
  there are (HU 21.090, `6A0A28`; read in the file, not seen on a unit).
- **Where**: the centre that destination entry has for the place, on a road.
  A layer above has the same point with the low bits cut off (all 4,774 of
  Lithuania's on layers 1 to 4). Each is in one tile of a layer, the one it
  lies in.
- **Which layers**: 0 has all. A layer above has those of the one below, but
  for a name that is too near to one that matters more: nearer than about 575
  m on layer 1, 2.8 km on layer 2, 7.5 km on layer 3 and 15 km on layer 4, at
  every latitude. Whether that one is on the layer itself does not matter: of the
  names that leave layers 2 to 4, 98.7 to 99.9% have such a neighbour on the
  layer below, 88 to 93% on the layer itself (5° to 27° E, 45° to 57° N). So the
  overview layers are as full in every country (settlements in 1,000 km², in a
  rectangle inside it):

  | | Layer 0 | 1 | 2 | 3 | 4 |
  |---|---:|---:|---:|---:|---:|
  | Slovenia | 508 | 412 | 45 | 7.2 | 1.9 |
  | Czechia | 213 | 206 | 48 | 6.9 | 2.1 |
  | Germany | 161 | 155 | 45 | 6.8 | 2.1 |
  | Poland | 136 | 133 | 43 | 7.1 | 2.0 |
  | Estonia | 51 | 50 | 25 | 6.2 | 2.1 |
  | Lithuania | 43 | 42 | 27 | 6.6 | 2.0 |
  | Latvia | 12 | 12 | 10 | 5.4 | 2.2 |
- **How many**: 158, 298, 696, 512 and 336 in a tile of layers 0 to 4 at most;
  103 names in a window of 14 by 8 km on layer 1.

V19's map names 2,533 settlements in Lithuania (726 of the names are not in its
destination entry); OpenStreetMap has 20,925. `gdb_for_tiles(places=...)` adds
the others where `lit_places` enters them, at the position destination entry
gives them, with these rules: on layer 0 every settlement that has no name like
its own within 2.5 km, on layers 1 and 2 those of them that no name of the
layer and no larger new one is too near to. Layers 3 and up stay as they are.
The names stand after the original's of their size, the larger places first. A
tile with more settlements than the original's fullest is divided, as one that is
too large is; in a too large one that cannot be divided the names give way before
anything else. A name with a letter whose byte is a token of the cluster's
dictionary cannot be written there and is left out (an F or an H on layer 2, where
no name of the original has one).

**Roads to the settlements (Dec 22).** Layer 1 shows the roads of categories 0 to 3
and nothing smaller, and of the settlements V19 names there in Lithuania 58 % have
one within 300 m and 69 % within 500 m. With every village named it was 33 and 42 %:
whole rows of names without a road on the scales of 500 m and 1 km. `ways_to` marks
the roads by which the others are reached: from all roads of the layer outwards over
the smaller ones (residential streets and tracks count one and a half times; no foot
paths, ferries or roads that only the map has), and back from the node near each name
that has no road of the layer within 300 m. The shortest ways are one forest, so
villages one after another share theirs. They are drawn in the layer's least category,
without a street name, and so are the first to give way in a tile that is too full.
A link has no reference for them (`gdb_refs` writes none for new links above layer 0),
so the route line there comes from the route's own coordinates, as on every small road
of the original. Lithuania: 12,494 of 19,297 names get a way, 17,500 km, 10,800 lines
with 60,000 points, 0.2 MB; 263 have no road within 500 m. Not seen on a unit yet.

**Names spelled otherwise.** 97 of the original's names in Lithuania are no
settlement's: quarters of Vilnius and Kaunas, villages that are gone, and 32 that
are another spelling of a settlement nearby (`STUMBRIAI` on Stubriai, `DIDEIJI
IBENAI`, `BUDA III K.`, `KAZLU RUDOS SAVIVALDYBE` on the town of Kazlu Ruda).
These 32 points get the settlement's name on every layer they are on
(`gdb_places.respelled`: within 700 m, a letter in five different at most, neither
of the two names anywhere near otherwise); they keep their code, place and order.
Without it the town would have both names on layer 0 and the wrong one above.

Lithuania with its roads from OSM (read back from the map file with another reader
than the compiler's): every point of the original is still there (32 with another
name), each new name is in one tile of its layer and among the settlements,
everything else is as without the names (in the 27 tiles they divide otherwise,
the length of every road by its class and label), and no tile changes that did
not change before. Every settlement has its name on layer 0.

| Layer | Settlements before | after | in 1,000 km² | Bytes | Fullest tile |
|---|---:|---:|---:|---:|---:|
| 0 | 2,533 | 20,645 | 316 | +299,701 | 1,397 elements |
| 1 | 2,507 | 18,525 | 284 | +245,242 | 1,378 |
| 2 | 1,676 | 2,755 | 42 | +15,499 | 1,076 |
| 3 and 4 | 450, 141 | the same | 7, 2 | 0 | 1,197 |

No name had to give way. 2,602 of the 20,925 settlements had theirs, 211 lie
within 2.5 km of a larger place of the same name (V19 itself has only 371 pairs of
one name within 3 km in all of Europe). A tile has 114, 292 and 551 settlements at
most, a window of 14 by 8 km on layer 1 has 82. Not checked: anything on a unit,
such as which names it draws where they do not all fit on the screen.

Open: the route reference tables (above), the side records (a rebuilt
road has none; the original has one on most main roads),
the `0x100000` bit on some ramps, one line for a motorway from layer 1 up,
areas and POI points from OSM, names of settlements outside Lithuania.

## LIT container and directories

Reader `ntg1/lit.py`, CLI `python3 -m ntg1 lit ISO [block N]`. From the
application's `CISGdbLitMainDirectory` header parser (`0c1c71a8`) and
`CISGdbLitDirectory` (`0c1d2940`, `0c1d2c4c`); checked on V19 and V16.

| Offset | V19 | Meaning |
|---|---|---|
| 0x00 | `Lit\x02` | magic (the firmware also knows a `0xABADCAFE` variant) |
| 0x04 | `0001` | s16; + 11 = format version 12 (must be 3…12) |
| 0x06 | `0140` | header size (320) |
| 0x08 | `5A253CAF HBIS 5A253CAF NT\0\0` | build time (2017-12-04), tags |
| 0x18 | `07E1` | year 2017; then two bytes `82 00` |
| 0x1C | `0` | u32 |
| 0x20 | `(0x140,1,0x20) (0x160,2,8) (0x170,1,0x10)` | section table: (offset, count, record size) |
| 0x44 | `0x1FF8` | first block directory |
| 0x48 | `0xAD71` | number of LIT blocks (44,401; V16 39,940) |
| 0x4C | `00 04 02 06` | block-directory entry: skip bytes, offset width, size width, entry size |
| 0x50 | `Europa NavTeq Q2/2017 NTG1` | dataset; at 0xA0 `Q2_17 NTG1 ECE`, at 0xF0 the Harman copyright |

Sections: 0 at 0x140 holds `"DVD"` (media); 1 at 0x160 lists components
`TTD` v1 and `HBIS` v1; 2 at 0x170 is the `TTD` record: `TTD\0`, version 1,
offset 0x180, size 7,800 → a table of 3,900 u16 (the firmware byte-swaps it
on little-endian hosts; it starts like 390 records of 10 words, the first
`0, 10, 0, 0, 10, 3900, …`). Its meaning is open; character or column
tables for the speller are candidates.

**Block directory:** one directory per 256 blocks (174 directories), entry
*n* at `0x1FF8 + 6n`: u32 offset, u16 size (the firmware masks the size
with `0xF0FFFFFF` and requires < 64 KB). The 44,401 blocks follow the
directory back to back and end exactly at the end of the file.

**Blocks and records:** see [LIT.md](LIT.md). In short: a block starts
with a 12-byte header (u16 entry count, u8 coordinate shift, u8 coordinate
bits, s32 `x0`, s32 `y0`), then a per-block token table (string
dictionary), then records up to an end marker `0x80`. The record layouts
are not in the firmware: the `TTD` table above is a schema (390
instructions of 10 words) that the `ISLIT 1.95` library interprets
(`0c44b7e4`). `ntg1/lit_records.py` is a port of that interpreter and
decodes all 44,401 blocks.

What the records hold: countries, towns, postcodes, streets with crossing
streets and house-number ranges, and all POIs (names, categories,
positions, phone text), reached through name pages, letter indexes and
key indexes. Coordinates are XAC native units. Example:
`python3 -m ntg1 lit ISO country MONACO MONACO` lists Monaco's 153 street
names with positions and house numbers.

## Next steps

1. LIT field meanings still open and the link to XAC: see the "Open" list
   in [LIT.md](LIT.md).
2. A LIT writer (the inverse of the schema interpreter, plus token tables,
   name pages and entry numbering).
3. GDB leftovers above, when a writer needs them.
