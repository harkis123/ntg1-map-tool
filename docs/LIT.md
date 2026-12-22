# LIT: the destination-entry database

`ED722a.LIT` (797 MB, in `kN172EUx13La.DB_LIT`) holds everything the head
unit searches by name: countries, towns, postcodes, streets with crossings
and house numbers, and all POIs with their names, positions and phone data.
It is self-describing: a schema in the file header defines every record,
and the navigation software reads records by running that schema.

Reader: `ntg1/lit.py` (container, token tables) and `ntg1/lit_records.py`
(schema interpreter, records). CLI:

```sh
python3 -m ntg1 lit ISO                      # header, schema size, block directory
python3 -m ntg1 lit ISO schema               # the schema, disassembled
python3 -m ntg1 lit ISO block N [COUNT]      # one block: header, tokens, records
python3 -m ntg1 lit ISO countries            # countries and their names
python3 -m ntg1 lit ISO country MONACO MONACO    # a town's streets, positions, house numbers
```

Status (December 1, 2026): the container, the schema interpreter and all
record layouts are decoded. All 44,401 blocks of V19 decode to their last
byte, every block's entry count matches its header, and all 113.9 million
references land on an existing entry (a sample of V16, which has the same
schema, decodes the same way). The meaning of the main fields is
established from Monaco and the Vatican (below); the rest are listed as
open. A writer re-encodes blocks byte for byte and can rename streets
(see "Writer"); generating blocks for new data is the next step.

The container (file header, section table, block directories) is described
in [GDB-LIT.md](GDB-LIT.md).

## Block

Every block is decoded by the schema, starting with its header structure:

| Bytes | Field | Meaning |
|---|---|---|
| u16 | 70 | number of entries in the block (see "Entries") |
| u8 | 41 | coordinate **shift** (0…5) |
| u8 | — | coordinate **bits**: 8, 12, 16 or 24 |
| s32, s32 | 37, 38 | origin `x0`, `y0` in XAC native units |
| u8 + tokens | 71, 91, 93 | token table (per-block string dictionary) |

A stored coordinate `(x, y)` is `x0 + (x << shift)`, `y0 + (y << shift)`
in XAC native units (`lon = x / 72000`, `lat = y * 0.000009`). With 12
bits, the third byte carries the high nibbles (`x += (b & 15) << 8`,
`y += (b & 0xF0) << 4`), as in the GDB. Checked: Place du Casino, Monaco
decodes to 7.4275, 43.7396; Viale Centro del Bosco to the Vatican Gardens.

**Token table:** `u8 count`, then per token a head byte `(step << 4) |
length`. The code is the previous code + `step`; `step` 0 means an absolute
code byte follows; `length` 0 means a length byte follows. Then the body.
Tokens take the byte values the block doesn't use as characters; a byte in
text that is a token code expands to that token, recursively (up to 9 deep
in V19, never cyclic). Text is Latin-1.

After the header come the records, each starting with a type byte, up to
the end marker `0x80`.

## Schema (`TTD`)

The `TTD` section of the file header is a table of u16 words: record 0 is
`(0, 10, 0, 0, 10, 3900, …)` = 10 words per instruction, 3,900 words in
all (390 instructions; identical in V16 and V19). The firmware's
interpreter is at `0c44b7e4` (set-up `0c44b728`) in the `ISLIT 1.95`
library of the V19 application; `ntg1/lit_records.py` is a port of it.

Instruction words: `w0` = flags | opcode, `w1` destination, `w2` field id,
`w3` field sub-id, `w4`, `w5` operands, `w6:w7` condition mask, `w8:w9`
condition value.

Flags in `w0`:

| Bit | Meaning |
|---|---|
| 0x8000 | disabled |
| 0x4000 | header instruction: skipped when the structure is entered by GOTO (the dispatcher already read that byte) |
| 0x2000 | peek: read without consuming |
| 0x1000 | accumulate: add to the previous value (of the destination, or of the field for the consumer) |
| 0x0800 | conditional: run only if `(flags & mask) == value` |
| 0x0400 | negate the condition |

Each structure has a 32-bit `flags` register and five counters. The
destination `w1` says where an integer goes besides (or instead of) being
reported as a field: 1 loop count, 2 string length, 3 coordinate bits, 4–7
`flags` (shifted left by 0, 8, 16, 24 bits, masked to the value's width), 8
repeat count, 9 byte-string length. An instruction with field id 0 reports
nothing.

| Opcode | Name | Reads |
|---|---|---|
| 0x10 | BEGIN | start of a structure; `w2` = type id (reported as field 82) |
| 0x11 | END | next repeat item, else return (`w4` = 0) or jump to instruction `w4 / 10` |
| 0x20 | svar | s8; `0x84`, `0x83`, `0x82` announce a 2-, 3-, 4-byte signed value |
| 0x21–0x24 | s8…s32 | fixed signed |
| 0x25 | uvar | u8; `0xFC`, `0xFD`, `0xFE` announce a 2-, 3-, 4-byte value |
| 0x26–0x29 | u8…u32 | fixed unsigned |
| 0x40 | coord | 2, 3, 4 or 6 bytes for 8/12/16/24 coordinate bits |
| 0x41 | ref | reference to an entry (below) |
| 0x42 | string | `string length` bytes |
| 0x43, 0x44 | bytes, text | `byte-string length` bytes |
| 0x60–0x62 | arg | the argument passed by CALL |
| 0x63, 0x64 | index | current repeat / loop index |
| 0x65 | next_id | the entry after this record's items: (own block, own entry + 1 + repeat count), or the first entry of the next block if that is past the end |
| 0x80 | const | `w4:w5` |
| 0x81 | bits | `(flags >> w4) & ((1 << w5) - 1)` |
| 0xA0, 0xA1 | LOOP, ENDLOOP | repeat the enclosed instructions `loop count` times |
| 0xA2 | REPEAT | the rest of the structure repeats `repeat count` times; each pass is one **item** |
| 0xC0 | GOTO | continue at instruction `w4 / 10` |
| 0xC1, 0xC2 | CALL | nested structure at `w4 / 10`; argument `w5`, or for 0xC2 the bit field `flags >> (w5 >> 8)` of width `w5 & 255` |
| 0xC3 | TRAP | error: no record type matched |

**Dispatcher** (instructions 18–43): reads the type byte into `flags` and
jumps: bit 7 clear → type 7; `0x80` end; `0x90`…`0x99` → types 1, 32, 24,
4, 33, 34, 35, 52, 2, 37; by the top five bits `0xA0` → 3, `0xA8` → 36,
`0xB0` → 6, `0xB8` → 16, `0xC8` → 18, `0xD0` → 48, `0xD8` → 50, `0xE0` →
49, `0xE8` → 5, `0xF0` → 51. The low bits of the type byte stay in `flags`
and steer the record's optional fields.

**References** (`ref`): a pair (block, entry), delta-coded against the
previous reference of the block (one running register, starting at 0, 0):

| First byte | Meaning |
|---|---|
| `0xFF` | none |
| `0x00`…`0x7F` | same block, entry + byte |
| `0x8n`, `0x9n` | block + n |
| `0xAn`, `0xBn` | block − n |
| `0xCn`, `0xDn` + u8 | block + signed 12-bit value |
| `0xEC`, `0xFC` | the block being read |
| `0xED`, `0xFD` + s8 | the block being read + s8 |
| `0xEE`, `0xFE` | skip three bytes, block unchanged |
| `0xEn`, `0xFn` + u16 (other n) | absolute block `n << 16 | u16` |

For all but the first two rows the entry follows: bit 4 of the first byte
set → u16 absolute entry, clear → s8 added to the previous entry.

**Entries.** Every record is one entry and every repeat item of a record
is one more: a record at entry *e* with *n* items covers *e*…*e* + *n*, and
item *i* is entry *e* + 1 + *i*. The header's entry count is the total
without the end marker. References point at records or at single items
(for example at one name of a name page).

## Record types

Sub-ids are written `field.sub`. Fields without a name are open.

| Type | Byte | What | Fields |
|---|---|---|---|
| 1 | `90` | **Root** (block 0, entry 0) | 518, 46 build stamps; 39, 40 constants 6,480,000 and 10,000,000; 74 → POI category directory; 54.16 → POI name index by category; 84 → raw tables; items = languages: 73 index, 55 three-byte code, 517 language id, 60.2 → country-name list in that language |
| 2 | `98` | **Country** | 513 country number; 55 ISO codes (`MC`, `MCO`); 54.4 → town names; 54.3 → postcodes; 54.16 → POI index; 34 position; 62/61 box; items: 73 POI category → 60 |
| 3 | `A0`–`A7` | **Town / place** | 57 = 1 a commune, 0 a locality; 102 → its name; 54.7 → street names; 54.3 → postcodes; 54.6 → its centres (type 36, by name); 54.16 → POI index; 34 position; 62/61 box; 533 a u32 id; 520 next place, 521 commune, 522 last entry; items: 73 POI category → 60 list for that category |
| 4 | `93` | **Postcode area** | 102 → its name; 54.4 → towns; 54.7 → streets; 54.16; 54.6; 62/61 box |
| 7 | `00`–`7F` | **Street** | 34 position; 85 (0…3); 62/61 box when 85 = 3; 52.10 house numbers (type 4098); items: 86 → name entry of a **crossing street**, optional 124 position, 125 |
| 16, 5, 18 | `B8`, `E8`, `C8` | Street within a postcode area and similar | 54.x refs, 52.10 house numbers |
| 6 | `B0` | Group of street records | 69 count; 87 refs, or the 69 records that follow (they may start the next block) |
| 48 | `D0`–`D7` | **Name page** | 56 flag; 102 → owner; 36 annotation mode; items: 53 prefix length, 59 name, 60 → target; optional 35 (type 4097) and 525 (type 4099) |
| 50 | `D8`–`DF` | **Letter index** of a long name list | 102 → owner; 101 number of names; 45 → first name; items: 83 letter → 60 first name with that letter |
| 51 | `F0`–`F7` | **Key index** | items: 73 key (accumulated) → 60 |
| 49 | `E0`–`E7` | Target set | 86 refs; items: 60 |
| 32 | `91` | **POI category directory** (first block after the last country) | items: 73 category id, 60 → spatial tree, 62/61 box, 137 symbol name (`POI_AIRPORT`) |
| 33, 34, 35, 52 | `94`…`97` | POI spatial tree: header (65 count), node (two boxes 97/96 and 100/99 with refs 95, 98), leaf header (66 count), leaf with entries (34, 79, 60) | |
| 36 | `A8`–`AF` | **POI** | 102 → its name; 34 position; 79 category; 77 text (name and address line); 533 id; 534; 75 bytes; 44 further positions; 128–131 |
| 24, 37 | `92`, `99` | Raw tables | 33 id, 32 string; 132 bytes |
| 128 | `80` | End of block | |
| 4097, 4098, 4099 | — | Sub-structures: name annotation; house numbers; name-item extras (523, 524, position) | |

**Name lists.** A name page (type 48) stores names front-coded on the raw
token bytes: field 53 is the number of bytes kept from the previous name,
field 59 the rest. Field 60 points at what the name stands for (a country,
town, street, POI…); several names may share a target (`MONTE CARLO`,
`MONTE-CARLO`, `MONTECARLO`). A short list is one page. A long list has a
letter index (type 50) and fills consecutive pages of up to 50 names.

**How a search walks the data** (checked on Monaco and the Vatican):
root → language → country names → country (type 2) → `54.4` town names →
town (type 3) → `54.7` street names → street (type 7) → crossing streets
and house numbers. The town's items lead by POI category to that town's
POI names; `54.16` leads to a key index (type 51) over categories.

**House numbers** (type 4098, firmware reader `0c44a3a4`): a list of
ranges in ascending order. Packed form, field 515: the low two bits are
the kind, the rest a number *n*. Kind 0 is the single number *n*.
Otherwise the next item holds a count *d* and the range is *n*…*n* + *d*:
kind 1 doubles both ends (even numbers), kind 2 doubles and adds one (odd
numbers), kind 3 is a plain range. Rue Grimaldi, Monaco decodes to
`1 2 3 5 5–7 8 9–15 10 12–18 … 49`. The explicit form (flag `0x40`) has
fields 49 first, 48 last, 50 kind, 138 text, 34 position, 113.

## Counts (V19)

38 countries, 409,120 towns and places, 260,671 postcode areas,
10,116,404 street records (7,120,590 with house numbers), 213,834 type-16
records, 4,195,914 POIs in 52 categories, 4,681,051 name pages with
34,092,344 names, 296,205 letter indexes, 4,633,315 key indexes,
2,261,089 target sets, 832,999 groups. Types 5, 18 and 37 are defined in
the schema but not used.

Blocks by coordinate format: 8 bits 266 blocks, 12 bits 14,810, 16 bits
15,048, 24 bits 14,277; shift 0 12,372 blocks, shift 1 11,732, shift 2
4,337, shift 3 3,714, shift 4 3,894, shift 5 8,352.

## What this means for a generated map

- The LIT carries its own copy of street and place names with positions.
  A street has no XAC link id here: the unit gets a name, a position and a
  house number from the LIT and must find the road in the XAC tiles by
  itself. The positions are points on the road network, rounded to the
  block's grid: of Monaco's 263 street records, 261 lie within 40 m of a
  node of `ED722_MO00_1.xac` (median 12 m; the grid step there is 32
  units, about 35 m). Field 533 (towns, POIs) may be an id shared with
  XAC; not checked.
- A rename in XAC alone (the M1c `rename` disc) can't appear in destination
  entry: `CENTRO DEL BOSCO, VIALE` is stored here, unchanged.
- POIs for search live here (names, categories, positions, phone text),
  apart from the XAC `LOCAL POIS` and the GDB labels.
- A writer has to produce: per-block token tables, name pages with front
  coding and letter indexes, delta-coded references, and the entry
  numbering. All of it follows from the schema, which can be copied from
  the original disc.

## Writer

`ntg1/lit_writer.py` runs the decoder's interpreter with a byte *writer*
in place of the reader, so the schema drives encoding exactly as it drives
decoding. A record supplies two things: its fields, and its **controls**,
the values read without a field id (type byte, flag bytes, counts,
lengths), which the decoder keeps in `Record.controls`. Fields the schema
computes instead of reading (constants, flag bits, `next_id`) are checked
against the record, so a record whose controls contradict its fields is
refused.

Choices the schema leaves open, measured on V19 and reproduced:
- Variable-length numbers use the shortest form.
- References: same block with entry + 0…127 → one byte; same block
  otherwise → "block − 0"; another block → previous ± 15, previous ±
  2,047, the block being written, that block ± 127, absolute, in this
  order. The entry follows as a signed byte when the difference is within
  ±126 (not ±127), else as an absolute u16. The first reference of a
  block, and any reference after a null one, uses only the absolute forms.
- Token table heads use the 4-bit step and length when they fit.
- Name pages share as many leading raw bytes with the previous name as
  possible, up to 7 (true for all 86,844 names checked).

Checked: every V19 block and every V16 block re-encodes byte-identically
(44,401 and 39,940 blocks); `build_lit` rebuilds the whole 797 MB V19 file with the
same SHA-256 from its blocks.

Editing: `set_page_names` rewrites a name page (recomputing prefixes and
controls; pages with annotations are not supported yet), `rename` renames
a name everywhere in a block, `encode_text` encodes text with the block's
tokens, `replace_blocks` rebuilds the file with some blocks replaced
(blocks keep their numbers, so references stay valid). The `rename-lit`
test disc uses this to rename `CENTRO DEL BOSCO, VIALE` in both Vatican
street lists (the town's and the postcode area's).

Not done: generating blocks for new data. That needs per-type builders
that compute controls from content (as `set_page_names` does for name
pages), a token-table builder (pick frequent substrings, assign unused
byte values), and a block packer (records into blocks under 64 KB, with
entry numbering and references across blocks).

## Building records and country blocks

`ntg1/lit_build.py`: `controls_for(record)` computes a record's control
bytes (type byte, flag bytes, counts, lengths) from its fields, following
the schema: one flag bit per optional field present, counts from items,
lengths from byte strings. Type-byte bits that no field reflects are taken
from the record's existing type byte (or a default for new records).
Checked: 280,794 records of every 97th block match the decoder's controls
exactly; not covered are the POI spatial-tree types (34, 35, 52) and the
root (1).

`ntg1/lit_country.py` rebuilds a country block with new street lists:
- `extract_streets` reads every town's streets as content: names (raw),
  position, house numbers (structure 4098), crossing streets.
- `rebuild_streets` regenerates each town's street list (letter index when
  needed, name pages of up to 50 names broken at first letters, front
  coding) and its street records; every other record (country, towns,
  postcode areas, places, POI name pages and POI target sets) is kept, and
  all references inside the block are renumbered. The town's "last name"
  references (fields 43.7 / 42.7) point at the last name of the new list.
  A letter-index entry points at a page when its letter starts the page,
  else at the name (as the original does).
- `patch_references` renumbers references from other blocks;
  `incoming_index` (all blocks, parallel, about 5 minutes, cached in
  `~/.cache/ntg1/`) says which blocks point into which. For Monaco:
  blocks 0 and 1 (country lists, to the country record), the POI blocks
  23444–23450, 30502, 30850, 31310, 32781 (POI records point back to their
  names) and 36372 (the global POI index, to town names).
- `streets_from_model` merges a road model's streets into the towns: same
  display name (or a close spelling within 500 m) → update position,
  crossings, union of house numbers; otherwise add to the town of the
  nearest street (within 150 m of the country's streets; bare street types
  and car-park entrances skipped); disc streets the model lacks stay.
  Display names are matched to the disc's inverted form
  (`invert_name("Boulevard du Larvotto")` = `LARVOTTO, BOULEVARD DU`).

Checked on Monaco: rebuilt from its own content, every street comes back
with the same names, position, house numbers and crossings; all 1,355
other internal references and all 754 references from outside land on the
same records and names. The Vatican rebuilds to the same size. With OSM
2026: 134 streets matched, 63 added, 129 kept; 754 outside references
still correct. Test disc `monaco-osm`. Limits: single-block countries
(larger countries use street lists that start with a target set and
streets split over several records, not handled yet); POIs are not
regenerated.

### Adding one street (`ntg1/lit_street.py`)

`add_street(lit, block, town_entry, name, native_point, crossings)` adds a
single street to one town without regenerating the block, so it also works
in multi-block countries whose lists `rebuild_streets` does not handle. A
small town's street list is one name page (at most 50 names, no letter
index), followed by its street records in name order; each record's items
are its crossing streets (field 86 → a name on the same page). The function:
- inserts the name at its sorted place and recomputes the front coding;
- inserts a street record after the record of the name before it, copied
  from a street of the same town (house-number fields 52, 61, 62 dropped,
  position 34 set, 85 = 0);
- lists each crossing both ways (the new street on the crossing's record
  too);
- renumbers the block and patches the blocks that point into it
  (`incoming_index`). A Czech town: 12 other blocks, 1,142 references, all
  checked to land on the same records.
The postcode list of such a town points at the same page, so the street is
found by postcode too. Refused: towns whose list is not a single page in
the same block, full pages, and blocks that would pass 64 KB. Test:
`tests/test_osm_area.py` (a street added to a Vatican town).

## A country in many blocks (`ntg1/lit_update.py`, Dec 3)

Monaco and the Vatican are one block each. Luxembourg is 24 (12867–12890),
and its layout is the one every larger country has. The records run on from
block to block (a block is simply cut at about 22 KB), and everything
points at everything else, mostly at single names:

| Blocks | Content |
|---|---|
| 12867 | the country record; its postcode list (3,947 postcodes, a letter index with an index per first two digits); its town list (536 names) |
| 12867–12885 | the 106 communes, one after the other |
| 12885–12889 | the 3,947 postcode areas (type 4): towns and a street list each |
| 12889, 12890 | the street lists of the postcode areas (one small name page per street), POI name pages of the country |

**A commune** (type 3 with field 57 = 1) is followed by, in this order:
1. its street list: a name page (type 48) for up to 50 names, else a letter
   index (type 50) and its pages. A page's owner (102) is the index, or the
   commune when there is no index; a page under an index has field 56 = 0;
2. *name-level sets* (type 49) for a street name that stands for streets in
   several localities: owner = the name, members (86) = the names of those
   localities and postcodes in the country's lists, items (60) = the street
   record of each;
3. the street records (type 7), in the order of the names. A name leads to
   one record, to a *group* (type 6: field 69 = n, the n records that
   follow it), or to a name-level set. Crossing streets (item field 86)
   are names of the same list;
4. the names of its localities (54.6) and their place records (type 36),
   its postcodes (54.3) with one set per postcode (members = street names,
   items = street records), its POI sets;
5. its localities (type 3 with 57 = 0), each with its own little family:
   a *street set* (54.7 → type 49: owner = the locality, members = names of
   the commune's list, items = street records in that locality; a large
   locality has a letter index over several sets), its name, its place.
   520 is the next locality (the last points at the first), 521 the
   commune, 522 the last entry of the commune's data. A commune's 521 is
   its first locality and its 520 the next commune.

Half of the street records (4,863 of 8,383 in communes with localities) are
in no locality's set: they belong to the commune's main place.

**Rules** (checked on all 106 communes, 7,846 street names, 413 locality
sets):
- *Order of a list*: Ä, Ö, Ü count as AE, OE, UE; space, apostrophe, full
  stop, comma and hyphen come before letters (in this order), digits after
  them (`HÄREWISS` < `HALLER`, `MERSCH, RUE JULES` < `MERSCH-WITTENAUER`,
  `ZONE INDUSTRIELLE` < `22 MAI 2008`). **The order is the country's own**:
  Czechia's lists (Dec 4, all 6,252 communes) put Ä, Ö, Ü after Z as letters
  of their own (`BZENECKA` < `BÖHMOVA` < `CACOVICE`, `TRESNOVA` <
  `TRÄGERUV DVUR`); 19 of them break the Luxembourg rule, none this one.
  Czech names are stored without háček and čárka, and `CH` is not a letter
  of its own. `choose_collation` takes the rule under which none of the
  country's lists is out of order.
- *Letter index*: 101 = the number of names, 45 = the first name; one item
  per first letter in list order, each leading to the page that starts
  with the letter's first name, else to that name. A letter with many
  names has an index of its own in front of its pages (field 81 = the
  prefix, items = the letters that follow it; Luxembourg city has five),
  and the first-letter item leads to that index. A letter below 0x80 is
  stored as a number, another as one byte (`Ü`).
- *Layout of a list* (Dec 22, `lit_places.layout`): up to 50 names are one
  page. A longer list has a letter index, and under each letter with more
  than 50 names an index of its own, whose prefix is all that those names
  have in common (`KELMIJOS SODU ` right under `KEL` in Vilnius). A letter
  with 11 to 50 names has a page of its own; the smaller ones between
  share pages of up to 50 names. So the names under a letter are never on
  two pages. A name that is the prefix itself stands under an empty
  letter. This gives every list of places and streets of Lithuania (V19
  and V16) and Latvia page for page, and the town lists of Ireland
  (39,947 names), Poland, Czechia, Slovenia and Romania; how letters with
  accents count is not known (Luxembourg and Estonia differ in a few
  lists), and POI name lists follow another rule.
- *A name of several streets* leads to a set whose members are the names of
  their places, the commune's own for its main place, then postcodes; or
  to a group. A group (type 6) with items names its records (field 87),
  one without is followed by them: 1,004 of Lithuania's 4,271 have items.
- *A town's 43.7* is the last name of its list (for a locality, the last
  item of its set); *42.7* is the last entry of the list's structure: the
  last name-level set where there are any, else the same as 43.7.

**The update** (`update_streets`, `lit_for_tiles`) does not regenerate
this. It brings the roads of rebuilt routing tiles in with the smallest
change:
- A street of OSM is all pieces of one name that touch or lie within 300 m
  of each other (so the same name in two villages is two streets).
- It *is in the data* when a street record of the same name (words
  compared without accents, order and short words; Lithuania's names by
  their own rule, `ntg1/lithuanian.py`) lies within 400 m of
  it. Such a record stays. It moves onto the street only when no road at
  all is left within 60 m of its old position. House numbers that OSM has
  for the street and the records lack go to the nearest record, written
  as runs of even and of odd numbers (records with explicit ranges are
  left alone).
- *Village addresses* (`addr:place` and no street; Czechia has 1.41 M):
  the original keeps them in a street record named like the village (4,363
  Czech records carry a town's name). Each number goes to the nearest
  record of the place's name within 2 km, if it has room; a village
  without such a record keeps its numbers in the routing tile only.
- A street *the data lacks* gets a name in the street list of the commune
  whose nearest street record is within 1.5 km (the name in the disc's
  spelling, the same as in the road tile: `ABBAYE, RUE DE L`), a street
  record in front of the record of the next name, with a position on the
  street, its house numbers and its crossing streets (both ways, each at
  its place: a record's crossings are in list order), and a member in the
  street set of every locality that the neighbouring record belongs to;
  the boxes (62, 61) of the commune and of those localities widen to hold
  the street. A full page is split in two; a list that was one full page
  gets a letter index; indexes, counts and the towns' last-name references
  are written again by the rules above. A new name can cut an index off: in
  a Latvian list the letter I under `DARZ` leads straight to the index of the
  62 names of `DARZINU `, and a `DARZIELVE` has that letter but not the rest.
  Then an index of what the letter's names share now is put in front of the
  old one, and one of its letters leads there (Dec 22; V19 has no index that
  no letter leads to, in any country, and `check_update` asks for the same).
- Not added: a street whose name the commune's list already has for a
  street elsewhere (that needs a group or a name-level set), a street that
  does not fit the block's coordinate range, a member for a locality set
  that is full (50) and has no index. A name with a character that is a
  token code of its block is written after the token got another code
  (below).
- Blocks keep their numbers and grow (none beyond the largest block of the
  file, 45,807 bytes); entries are renumbered, and every reference in the
  country's blocks and in the blocks pointing into them (`incoming_index`:
  POI blocks, the country lists, the global POI index) follows. A block
  that would pass the limit hands records to its neighbours (next
  section), so everything is added while the country's blocks have room
  in all.

### A full block hands records to its neighbours (Dec 4)

The first Czech build filled the blocks of the towns and left 554,236
house numbers out. No new block numbers are needed for them: the country's
250 blocks hold 5.6 MB, and 11.4 MB fit below the limit. **The records of a
country are one run, and the blocks cut it at any place**: the original
ends a block after a letter index (its pages start the next block), after
a group (its records follow in the next), after a town. What belongs to a
block is only its **grid** (shift, bits and origin, fitted to the positions
it holds) and its **token table**.

`Session.finish` (`_spread`, `_hand`, `_adopt`):
- All references inside the country are kept as "this record" or "this
  item" until the end, so they follow their target wherever it is.
- Every block is encoded. A block over the limit gives its excess (down to
  1,024 bytes below the limit) to the nearest run of blocks, after it or
  before it, that has the room: its last records become the first of the
  next block, or its first records the last of the one before, and so on
  along the run. The order of the records never changes, so the fields the
  schema computes ("the entry after this record", `next_id`) stay right.
  This repeats until every block fits, because sizes shift a little when
  records move.
- **Positions** of a moved record go onto the new block's grid, from their
  exact old place: rounded to the step, a box (62, 61) outwards. The new
  block keeps its step, so its own positions keep their values; its origin
  moves by whole steps and its coordinate width grows (12 → 16 bits) when
  the new positions lie outside. A block of names only takes over the grid
  of the records it gets. A moved position is off by less than one step
  (at most 32 units, about 35 m; the grid half of the original's blocks
  have anyway).
- **Names** of a moved name page are expanded with the old block's tokens
  and written with the new block's (the longest token at each place).
  When a character is a token code in the new block, the token gets a byte
  value the block does not use (every value from 1 to 255 is a token code
  in some block of the disc); if none is free, the token is written out
  where it stands. The same frees a character for a new street's name.
- The map of old entries to new ones says `(block, entry)` for an entry
  that changed block (`now_at`); the blocks outside the country that point
  into it are patched with it, and none of them may pass the limit either.

Checked: with the limit lowered to 24,000 bytes, Luxembourg's 24 blocks
(eight are larger) spread without any other change, and `same_content`
finds every one of the 26,000 records again in the same order with the
same numbers, names and references, 4,370 of them in another block, each
position less than a step from where it was (unit test). Without a block
over the limit the result is the same byte for byte as before.

**New block numbers** for a country that outgrows the sum of its blocks:
see "A country moves to new blocks" below.

**Which countries need them (Dec 11).** The room of each country is its
blocks times the file's largest block (45,807 bytes) over the bytes they
hold now (V19, `country_blocks` of every code):

| Room | Countries |
|---|---|
| ×1.8–1.9 | Finland 1.79, Ireland 1.86, Estonia 1.89 |
| ×1.9–2.1 | Portugal, Denmark, Slovenia, the Netherlands, Norway, Slovakia, Croatia, Lithuania, Poland, Romania, Luxembourg, Czechia (2.05), Latvia, Sweden, Greece, Germany, Hungary, the UK |
| ×2.1–2.3 | Belgium, Austria, Switzerland, Italy, Serbia and Montenegro (2.22), France, Bulgaria, Spain, Bosnia (2.31) |
| one to four blocks | Albania 1 block (10 KB, 12 routing tiles), North Macedonia 1 (12 KB, 10 tiles), Bosnia 2 (40 KB, 22 tiles), Serbia and Montenegro 4 (83 KB, 39 tiles); Andorra, Liechtenstein, San Marino, Monaco, Gibraltar, the Vatican (small countries, little to add) |

Czechia from OSM took ×1.46 of its bytes (5.6 → 8.2 MB, 1.92 M house
numbers), within its ×2.05. The western countries have about the same room
and NAVTEQ's 2017 data there is as dense as OSM's, so they should fit,
the three at ×1.8–1.9 with the least margin. **The four Balkan countries
cannot**: NAVTEQ had almost no streets there (Serbia's 39 routing tiles
have 4 entry blocks, Albania's 12 have one), and OSM has tens of thousands
of streets and house numbers in each. Their blocks fill at about twice
today's bytes, and `update_streets` then leaves the rest out
(`new_no_room`; the build does not stop). So **region 6 from OSM needs new
block numbers** for Albania, Bosnia, Serbia and Montenegro and North
Macedonia, or it keeps only a few thousand of their streets.

### A country moves to new blocks (Dec 12, `ntg1/lit_move.py`)

Of the two ways considered (move the country to the end of the file, or
renumber every block after it), the move changes least: every other block
keeps its number and its bytes, apart from the blocks that point into the
country. `lit_for_tiles` updates a country in place first; when the update
was refused room because all of the country's blocks were full
(`short_of_room_bytes`), it moves the country and updates it again there:
- **Copy.** The run of blocks is copied, in order, to the numbers after
  the last block of the file, every reference inside the run moved by the
  same distance; empty blocks (only the end marker, the grid of the run's
  last block) follow for the update to spread into: the country's bytes
  and the refused bytes, a quarter more, one block of slack. The update
  runs on the copy; if it is still short, again with twice the blocks.
  Empty blocks left at the end are dropped.
- **Pointers in.** The blocks that point into the run (`incoming_index`:
  the country lists in blocks 0 and 1, the POI blocks whose records point
  back at their names, the global POI index) are patched to the copy, and
  the country table in block 1 (raw tables with id 7000) names the new
  first block in every row that named the old one. The index of incoming
  references follows, so the countries built after it patch the copy.
- **The old blocks stay** as they were, unreferenced: anything that still
  reads them finds what it found before. They cost 10–83 KB per country.
- `replace_blocks` and `build_lit` append blocks after the last (the
  directory is one flat array of 6-byte entries, and the block count at
  0x48 follows); `country_blocks` ends a moved country at the next moved
  one or the end of the file, and ends the country before its old place at
  its old first block.

`check_relocated` reads the move back: every copied block, and every block
outside that changed, encodes to its original bytes when its references
into the copy are moved back. Unit tests (`tests/test_lit_move.py`):
Luxembourg moved with three empty blocks (every other country keeps its
extent); Luxembourg moved with its blocks' limit lowered so that its
records need the new blocks (they spread into them, every record is found
again with the same content, the empty rest is dropped).

**Firmware** (V19 application, REA and `tools/sh`, Dec 12):
- The country table is read in one place, `0c437b98`: it looks a row up by
  the XAC country id (row bytes 4–5) and takes the country record's block
  and entry from bytes 0–3. Its callers are `CISGdbLitLocDescTransform`
  (`0c1c8318`, an XAC country id to a LIT country) and the voice-entry list
  handler (`0c1c9a98`). Nothing found takes a country's extent from block
  numbers.
- The main directory (`0c1c71a8`) accepts any block count up to 2^24 and
  allocates one 8-byte slot per 256 blocks; directories load on demand.
  V19's 44,401 blocks fill 174 directories, which hold 44,544, so up to 143
  blocks are added without a new directory (more only adds slots).
- Not checked: whether some reader treats blocks after the POI category
  directory (root field 74) as POI data. The hardware test decides it
  (search a town and a street of a moved country).

**First build (Balkans, Dec 12, `test-balkans-osm`).** All four countries
moved, each on the first try except Serbia and Montenegro (second try, the
first copy's 7 blocks were short). The file grows from 44,401 to 44,426
blocks, within the 174 directories of the original (room for 44,544):

| Country | Old blocks | New blocks | Streets added (with numbers) | Bytes | House numbers (before) |
|---|---|---|---|---|---|
| Albania | 23 | 44401–44403 | 3,845 (400) | 159,839 | 527 (2) |
| Bosnia | 434–435 | 44404–44407 | 4,048 (2,131) | 291,080 | 4,038 (2,341) |
| Serbia and Montenegro | 1306–1309 | 44408–44423 | 18,437 (15,905) | 1,584,519 | 18,806 (8,351) |
| North Macedonia | 12915 | 44424–44425 | 1,511 (584) | 78,205 | 622 (508) |

Blocks pointing in that were patched: 5, 7, 13 and 9. `check_update`
passed on each; the largest block is 44,789 bytes (the file's largest
45,807). An earlier run, before Cyrillic names were romanized
(`ntg1/latin.py`), added only 5,817 streets to Serbia (7 new blocks) and 93
to North Macedonia (not moved). Not checked on the unit yet.

`check_update` reads the result back: every old entry is the same thing at
its new number, every reference lands on an entry, each list is in order
with indexes that follow the rule, each town's last-name reference is
right, a locality's streets and a record's crossings are in list order,
and no street record lost a house number or a crossing.

Luxembourg from OSM (test disc `luxembourg-osm`, images v2 and v3; the roads of the
five rebuilt tiles, with service roads and paved tracks, give 8,916
streets):

| | |
|---|---|
| Streets the data has | 6,815 (44 records moved onto the road) |
| House numbers added | 17,766, to 3,914 records (164,353 → 182,119) |
| Streets added | 1,893 (1,230 with house numbers), 915 members in locality sets, 2,761 crossings |
| Not added | 187 same name elsewhere in the commune, 33 locality sets full, 9 names not spellable, 8 outside the block's range, 2 far from any street, 2 not an address |
| Street names | 7,846 → 9,739; street records 9,538 → 11,431 |
| Blocks | all 24 of the country change (the largest 28,098 bytes), and 33 outside it that point into them (4,040 references); 93,119 old entries are found again at their new numbers |

Czechia from OSM (test disc `czechia-osm`, image v3, Dec 4; the roads of
all 66 rebuilt tiles, 84,126 streets):

| | |
|---|---|
| Streets the data has | 67,945 (1,051 records moved onto the road) |
| House numbers added | 798,598 to 55,366 street records, and 1,118,050 village addresses to 19,803 records named like their village: 508,224 → 2,424,872 on the records the disc has, 2,579,446 with the new streets |
| House numbers not added | none for lack of room (554,236 on images v1 and v2, built before blocks could hand records on); 37,092 village addresses with no record of the village's name within 2 km |
| Streets added | 14,951 (11,926 with house numbers), 1,633 members in locality sets, 24,571 crossings |
| Streets not added | 775 same name elsewhere in the commune, 337 far from any street, 87 no place for the record, 30 outside the block's range, 8 locality sets full, 1 not an address |
| Street names | 92,066 → 107,017 in 6,252 communes; 115,652 street records |
| Blocks | 245 of the country's 250 change, 5.6 MB → 8.2 MB; 18 would have passed the limit (the largest 58,047 bytes) and handed 3,624 records to their neighbours (12,697 entries are in another block), 36 token codes were freed; the largest block is now 44,820 bytes. 413 blocks outside point into them; 1,055,973 old entries found again |
| Time | 9 minutes |

Not done: postcodes of new streets (a new street is found by town, not by
postcode), new places outside Lithuania (next section), POIs, the
voice-entry lists, streets that OSM no longer has (they stay).

### New places (Dec 22, `ntg1/lit_places.py`)

NAVTEQ named 1,771 places in Lithuania; OpenStreetMap has 20,925
settlements there (5 cities, 359 towns, 18,973 villages, 1,588 hamlets).
`lit_for_tiles` enters those that the data lacks, for the countries of
`lit_places.LEVELS`: Lithuania. `NTG1_PLACES` chooses among them (empty:
none). Another country has to be put in `LEVELS` first, with the admin
levels of the areas that its communes on the disc stand for; until then its
code in `NTG1_PLACES` is an error, not left out without a word. For these
countries `update_streets` only moves the records that are off their road;
the streets and the house numbers are entered here, where the settlement of
each address is known. (The update puts a new street in the commune and the
locality of the nearest street record: 3,000 streets were then in two
communes' lists, once in the neighbour's.)

**Places**

- **A place without streets** is a locality without field 54.7: its name,
  position, a box that is that point, an id, and a page (54.6) with the one
  name, which leads to its centre (type 36). V19 has 17 of them in
  Lithuania (V16 845), 376 in Estonia, 1,875 of 4,510 places in Greece and
  4,259 of 5,957 in Romania. Nothing else in the file points at one, no
  postcode area and no POI index. The commune's own 54.6 lists the centre
  of every locality too, with the same id, and so it does here.
- **The town list has every name once.** A name of several places leads to
  a list of its own, whose owner is the name: a locality stands there by
  its commune's name, a commune by the area above it, both with the
  postcodes that tell it apart (`DOTNUVA (583XX)`, `KAUNO RAJONO
  SAVIVALDYBE (541XX)`). `NOVA VES` has 56 in Czechia, a Polish name 82. New
  ones have the commune's name; two of one name in a commune (126 + 57
  here) also their postcode or the nearest larger place in brackets. A
  place's 102 is its item in that list.
- **The commune** is that of the nearest place of the disc in the same area
  of admin level 6 (*seniūnija*), else of level 5: 788 of the 799
  localities with a position have the commune this gives without them.
- **On the disc already**: a place of the same name within 2.5 km (the
  farthest of the 752 pairs is 2,310 m, the next 5,015 m). One that has no
  centre gets it (632); nothing else of it changes.
- **Position**: the nearest road that is no motorway or trunk road, within
  2 km. 99% of the original's 2,497 centres are within 20 m of a road. 68%
  of the settlements' nodes have a road within 100 m, 99% within 1 km.

**Streets**

- **Whose house.** `addr:city` names the settlement of 1,085,118 of the
  1,085,313 addresses. Of several near ones with the name it is the one in
  the address's own area: 433 houses of the city of Alytus are nearer to the
  village of Alytus, 4 km away in another municipality. A town reaches as
  far as its municipality (Palanga 17 km, Neringa 40). An address of a name
  that OpenStreetMap has no settlement for belongs to the disc's place of
  the name (179 of Videniškiai), else to the settlement around it.
- **A street record is one place's.** V19 has 13,140 records in the sets of
  Lithuania's localities, each in one set; so do Latvia, Luxembourg and
  Slovakia (Estonia has 4 exceptions, Slovenia 88). A street through two
  villages gets a record in each, with its own numbers, for both count from
  1. A record of the disc within 400 m of the street that no locality has
  goes to the village whose house on the street is nearest to it. One of
  another commune or of a place that names none of the houses stays what it
  is and gets the numbers near it as well.
- **Parts of a city** that are no settlements of OpenStreetMap (the 30 of
  Vilnius and Kaunas have all but 62 of the cities' 9,000 street records)
  keep their streets, and a new street of the city goes to the part of the
  street record nearest to it.
- **A locality that only the disc names**, and no city (24: BENDORAI, whose
  houses say Bendoriai, NIDA, a part of Neringa), has the new streets beside
  it as well, by records of its own, if they are of the settlement whose
  houses stand at its old ones (265 of them).
- **A street without houses** belongs to the settlement with the most houses
  within 150 m, then 500 m, else to the nearest one in the same area. So do
  the records of the disc that no street of OpenStreetMap stands for (2,375:
  renamed streets, names of villages).
- **More than one record.** Houses farther than 2 km from their street's
  record get one more, near them.
- **Villages without street names.** Their houses are a street named like
  the village, as the routing tiles name its roads. This is not how V19
  writes them: it has 1,814 records `MOZURU KAIMAS` (the name in the
  genitive), 1,196 of them with numbers, and only 4 with numbers under a
  place's plain name. Where a village has such a record (1,321), it is in the
  village's street set as well, with the same numbers
  (`lithuanian.is_village_road`).
- **Names in several places.** The commune's name of the street leads to a
  set of places. It has an entry for every locality with the street (1,110
  of 1,110 in V19) and under the commune's own name only what is no
  locality's (541 of 541); the postcodes that V19 has there, for streets
  whose village it did not know, stay. A locality called like its commune
  shares its entry (248 records).
- **Several records in one place.** The name leads to a group (type 6) that
  stands in front of its records; new ones follow the old. A group whose
  items name the records (field 87) is only for the entries of sets: none of
  7.2 million names in 29 countries leads to one.

Every list is laid out again by the rule. On the map the settlements get
their names, too, where destination entry has them (`gdb_places`;
[GDB-LIT.md](GDB-LIT.md), "Settlements"). The records are one run again, cut
into blocks of up to 43 KB (`Book.pack`), with empty blocks appended at the
end of the file and dropped where they are not needed.

`check_update` compares every old entry, `check_places` reads the result
back: lists, owners, rings, boxes, whose the streets are (`street_faults`),
each settlement by its name.

Lithuania (the extract of December 2026, all 1,084,650 addresses looked up):

| | V19 | With the settlements |
|---|---|---|
| Places | 1,771 | 21,035 |
| Names of the town list | 1,682 | 15,376, 2,838 of them of several places (28 at most) |
| Localities in a commune, at most | 21 | 148 |
| Street sets | 1,235 | 18,081; 2,435 localities without streets |
| Street names in the communes' lists | 17,137 | 62,133 |
| Street records | 26,240 | 82,394 |
| Blocks | 52, 1.19 MB | 111, the largest 44,945 bytes; 4.45 MB |
| Addresses found by place, street and number: towns | 47.6% | 100% |
| villages with street names | 7.7% | 99.97% |
| villages without | 0% | 99.98% |
| of those found, the record is farther than 2 km from the house: towns | 1.5% | 0.3% |
| villages with street names | 2.7% | 0.07% |

The addresses not found are those of namesakes that the count does not tell
apart. The same street stands in two communes' lists within 400 m 899 times
(V19: 486): it runs along their border and has houses in both. Ireland has
43,675 places, 39,947 names in its list and up to 1,339 localities in a
commune, so none of these sizes is new. With Latvia and Estonia rebuilt too,
Estonia behind Lithuania at the end of the file (Latvia keeps its blocks),
there are 44,535 blocks; the 174 directories hold 44,544. Not checked:
anything on a unit.

## Open

- Meaning of the unnamed fields (table above), by comparing with XAC and
  OSM: 533, 54.21, 85, 36, 134, 535, 64, 84. New places have ids (533) from
  600,000,000 on; the largest in every 40th block of V19 is 522,004,377.
- Records 5, 16, 18 and the postcode side; the raw tables (type 24).
- How the unit turns a LIT street into an XAC position
  (`CISGdbLitLocDescTransform`), and whether house numbers are matched
  against XAC `HAUSNUMMERN`.
- The voice-entry (SDS) lists.
- Generating blocks for new data: streets of single-block countries done
  (see "Building records and country blocks"); streets of a country in
  many blocks are updated in place and spread over the country's blocks
  ("A country in many blocks"), and a country that outgrows its blocks
  moves to new ones ("A country moves to new blocks"); POIs and postcode
  areas open.
