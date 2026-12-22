"""Streets of a country that fills many LIT blocks, updated in place (ROADMAP M6).

A larger country's destination-entry data is a chain of blocks (Luxembourg: 24) in which
every commune has its street list, the list's street records, its localities and its
postcodes, all pointing at one another (docs/LIT.md, "A country in many blocks"). This
module does not regenerate that; it makes the smallest change that brings the roads of
rebuilt routing tiles into it:

* a street the data has (same name, a record within ``MATCH_M`` of the road) keeps its
  records; a record whose position is no longer on the road moves onto it, and house
  numbers the road has in OpenStreetMap are added to the nearest record;
* a street the data lacks gets a name in the street list of the commune around it (at
  its place in the list's order, the letter indexes follow), a street record with its
  position, house numbers and crossing streets, and a place in the street set of the
  locality around it; the boxes of commune and locality widen to hold it;
* everything else stays: streets the roads no longer have, postcodes, POIs. Every
  reference in the country's blocks and in the blocks that point into them is moved to
  the new entry numbers.

Blocks keep their numbers and grow; none may pass the largest block of the file. A
block that would is relieved by its neighbours: the country's records are one run that
the blocks cut at any place (a street list in one block, its records in the next), so the
last records of a full block become the first of the next one, or its first records the
last of the one before (``Session._spread``). A record that changes its block gets its
positions on the new block's grid and its names in the new block's tokens.
"""
from __future__ import annotations

import bisect
import functools
import math
import os
import pickle
import tempfile
from array import array
from collections import Counter, defaultdict
from typing import Optional

from .lit import LitError
from .lit_build import controls_for
from .lit_country import _TYPE_WORDS, _all_refs, house_struct
from .lit_records import Field, Record, Ref, Struct, decode_block, from_plain, house_numbers, plain, sharing
from .lit_writer import encode_block, encode_text, set_page_names
from .model import distance_m

TOWN, STREET, GROUP, PAGE, SET, INDEX, END = 3, 7, 6, 48, 49, 50, 128
PAGE_ITEMS = 50             # most names on a page
MATCH_M = 400.0             # a record of the same name this near the road is the road's
KEEP_M = 60.0               # ... and keeps its position when it is this near
NEAR_M = 1500.0             # a new street joins the commune of a street record this near
JOIN_M = 300.0              # pieces of one name this near each other are one street
PLACE_M = 2000.0            # a village address goes to a record named like the village this near
EXPAND = {"Ä": "AE", "Ö": "OE", "Ü": "UE", "ß": "SS"}
UMLAUTS = "ÄÖÜ"
PUNCTUATION = " '.,-"
MARGIN = 1024               # bytes left free in a block that hands records on: sizes shift a little on the way
ROUNDS = 12                 # most passes of spreading over the neighbours
_COORD_BYTES = {8: 2, 12: 3, 16: 4, 24: 6}
_TEXT_FIELDS = (32, 75, 77, 137, 138)       # token-coded text outside the name pages (none in a country's blocks)


def collation_key(text: str, umlauts_last: bool = False) -> list:
    """The order of the name lists: Ä, Ö, Ü as AE, OE, UE; space and punctuation before
    letters, digits after them (measured on Luxembourg's 630 lists). ``umlauts_last``:
    Ä, Ö, Ü as letters of their own after Z, the order of the Czech lists (all 6,252
    of them follow it, 19 of them break the other rule)."""
    out = []
    for ch in text:
        if umlauts_last and ch in UMLAUTS:
            out.append(100 + ord("Z") + 1 + UMLAUTS.index(ch))
            continue
        for c in EXPAND.get(ch, ch):
            if c in PUNCTUATION:
                out.append(PUNCTUATION.index(c))
            elif c.isdigit():
                out.append(200 + ord(c))
            elif "A" <= c <= "Z":
                out.append(100 + ord(c))
            else:
                out.append(50 + ord(c) % 40)
    return out


class _To:
    """A reference to a record, or to one of its items, that gets its number at the end."""
    __slots__ = ("record", "item")

    def __init__(self, record, item=None):
        self.record, self.item = record, item


class BlockTooLarge(LitError):
    """A block that would pass the largest block of the file after the update."""

    def __init__(self, block: int, size: int, limit: int):
        super().__init__("block %d would have %d bytes, more than any block of the file" % (block, size))
        self.block, self.size, self.limit = block, size, limit


def _coords(record) -> list:
    """The fields of a record that hold a position, those of its sub-structures too."""
    out = []

    def walk(s):
        for lst in [s.fields] + s.items:
            for f in lst:
                if isinstance(f.value, tuple):
                    out.append(f)
                elif isinstance(f.value, Struct):
                    walk(f.value)
    walk(record)
    return out


def _byte_fields(record) -> list:
    out = []

    def walk(s):
        for lst in [s.fields] + s.items:
            for f in lst:
                if isinstance(f.value, (bytes, bytearray)):
                    out.append(f)
                elif isinstance(f.value, Struct):
                    walk(f.value)
    walk(record)
    return out


def _write_names(page, raws: list) -> None:
    """The names of a name page from their raw bytes; pages with annotations too."""
    if not page.controls[0] & 0x06:
        set_page_names(page, raws)
        return
    prev = b""
    for item, raw in zip(page.items, raws):
        shared = 0
        while shared < min(len(prev), len(raw), 7) and prev[shared] == raw[shared]:
            shared += 1
        for f in item:
            if f.id == 53:
                f.value = shared
            elif f.id == 59:
                f.value = raw[shared:]
        prev = raw
    page.controls = controls_for(page)


class _Entries:
    """The entries of a session's blocks as they were decoded, read like the dict they
    were: (block, entry) -> (record, item or None), in the blocks' and entries' order.
    Two lists a block, 16 bytes an entry; as a dict of tuples they were a sixth of a
    session (0.45 GB of Poland's 2.65 GB, Dec 16)."""

    def __init__(self):
        self._records, self._items = {}, {}     # block -> the record of each entry (None: no such entry), its item
        self._numbers = {}                      # block -> ``item_numbers``, once asked for

    def item_numbers(self, block: int) -> array:
        """For each entry of the block: 0 for a record's own entry, k for its k-th item."""
        ks = self._numbers.get(block)
        if ks is None:
            ks, k = array("I"), 0
            for item in self._items[block]:
                k = 0 if item is None else k + 1
                ks.append(k)
            self._numbers[block] = ks
        return ks

    def add(self, block: int, records: list) -> None:
        recs, items = self._records.setdefault(block, []), self._items.setdefault(block, [])
        self._numbers.pop(block, None)
        for r in records:
            for k in range(1 + len(r.items)):
                e = r.entry + k
                if e >= len(recs):
                    recs.extend([None] * (e + 1 - len(recs)))
                    items.extend([None] * (e + 1 - len(items)))
                recs[e], items[e] = r, r.items[k - 1] if k else None

    def get(self, key: tuple, default=None):
        recs, e = self._records.get(key[0]), key[1]
        if recs is None or not 0 <= e < len(recs) or recs[e] is None:
            return default
        return recs[e], self._items[key[0]][e]

    def __getitem__(self, key: tuple) -> tuple:
        found = self.get(key)
        if found is None:
            raise KeyError(key)
        return found

    def __contains__(self, key: tuple) -> bool:
        return self.get(key) is not None

    def __iter__(self):
        for block, recs in self._records.items():
            for e, r in enumerate(recs):
                if r is not None:
                    yield block, e

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def items(self):
        for block, recs in self._records.items():
            items = self._items[block]
            for e, r in enumerate(recs):
                if r is not None:
                    yield (block, e), (r, items[e])


# A country's blocks are decoded and encoded one by one, each by itself: with ``WORKERS``
# > 1 in that many forked processes (``memory.run_forked``) where there are
# ``PARALLEL_FROM`` blocks or more, ``BLOCKS_A_JOB`` or more together (a job is a fork of
# a process that holds a country: no more than ``JOBS_A_WORKER`` for each worker).
# Germany's 4,000 blocks took 17 minutes each time they were decoded and as long to
# encode (Dec 17). Decoded blocks come back in plain form (``lit_records.plain``), encoded
# ones as their bytes. The build sets ``WORKERS`` in the process that works on a country
# (``osm_country._entry``); ``NTG1_LIT_WORKERS`` sets it from outside (the tests with
# worker processes).
WORKERS = int(os.environ.get("NTG1_LIT_WORKERS") or 1)
APART = True                # a country's update in a process of its own, where one can fork (``_lit_for_tiles``)
BLOCKS_A_JOB = 8
JOBS_A_WORKER = 8
PARALLEL_FROM = 16


def _forked(count: int) -> bool:
    """Whether ``count`` blocks are worth worker processes here."""
    import multiprocessing
    from .memory import can_fork
    return (WORKERS > 1 and count >= PARALLEL_FROM and can_fork()
            and not multiprocessing.current_process().daemon)


def _in_jobs(fn, blocks: list, done=None, weight=None) -> list:
    """[``fn(some of blocks)``] in forked processes, the blocks in their order
    (``memory.run_forked``); ``weight``: {block: what its job's memory grows with}."""
    from .memory import run_forked
    per = max(BLOCKS_A_JOB, -(-len(blocks) // (WORKERS * JOBS_A_WORKER)))
    spans = [blocks[k:k + per] for k in range(0, len(blocks), per)]
    return run_forked(fn, spans, WORKERS, done=done,
                      size=(lambda span: sum(weight.get(i, 0) for i in span)) if weight else None)


def decoded_blocks(lit, first: int, last: int) -> dict:
    """{block: ``lit.decode_block(block)``} of the blocks first..last, in their order."""
    indices = list(range(first, last + 1))
    if not _forked(len(indices)):
        return {i: lit.decode_block(i) for i in indices}
    sizes = dict(enumerate(size for _, size in lit.blocks()))
    got = {}

    def some(span):
        return [plain(lit.decode_block(i)) for i in span]

    def done(span, result):
        for data in result:
            got[data[0]] = from_plain(data)
        result.clear()                  # the plain form of a country is not kept beside its blocks
    _in_jobs(some, indices, done, sizes)
    return {i: got[i] for i in indices}


class Session:
    """The decoded blocks of one country, open for changes. ``budgets``: {block: bytes}
    lower than the file's largest block, for blocks that came out too large before.
    ``spread``: a block that would pass the limit hands records to its neighbours; without
    it, what does not fit in its block is not added. ``limit``: a lower limit, for tests."""

    def __init__(self, lit, first: int, last: int, budgets: Optional[dict] = None, spread: bool = True,
                 limit: Optional[int] = None):
        self.lit, self.first, self.last = lit, first, last
        self._numbers = {}              # the house-number items and fields of ``shared``
        with sharing():                 # a country in memory: equal references and numbers once
            self.blocks = decoded_blocks(lit, first, last)
        for b in self.blocks.values():
            for r in b.records:
                for f in r.fields:
                    if f.id == 52 and f.sub == 10 and isinstance(f.value, Struct):
                        self.shared(f.value)
        self.sizes = {i: len(lit.block(i)) for i in self.blocks}
        self.limit = limit or max(size for _, size in lit.blocks())    # no block larger than the file's largest
        self.budgets = budgets or {}
        self.spread = spread
        self.total = sum(self.sizes.values())       # bytes of the country's blocks, with what was added
        self.moved = Counter()          # what spreading did: records, blocks relieved, token codes freed
        self._match = {}                # block -> its tokens by first byte, for writing text
        self.exact = {}                 # id(position field) -> its place before it changed block
        self.list_of = {}               # id(name page) -> id of the commune whose street list it is part of
        self.key = collation_key            # see choose_collation
        self.old = _Entries()           # (block, old entry) -> (record, item or None)
        self.where = {}                 # id(record) -> block
        self.changed = {}               # id(record) -> record: controls to compute again
        self.raws = {}                  # id(name page) -> raw names
        self.grown = Counter()          # block -> estimated bytes added
        self.holder = {}                # id(item) -> the record that holds it now (after a page split)
        self.short = 0                  # bytes refused because all of the country's blocks were full
        for bi, b in self.blocks.items():
            for r in b.records:
                self.where[id(r)] = bi
            self.old.add(bi, b.records)
        self.group_members = set()      # ids of the records that follow a group record
        for bi, b in self.blocks.items():
            for r in b.records:
                if r.type == GROUP and not r.items:         # one with items names its records (field 87)
                    for m in self.following(r, r.get(69, default=0)):
                        self.group_members.add(id(m))

    # -- reading --
    def hit(self, ref) -> tuple:
        if isinstance(ref, _To):
            record, item = ref.record, ref.item
        else:
            found = self.old.get((ref.block, ref.entry))
            if found is None:
                raise LitError("reference %s leaves the country's blocks" % ref)
            record, item = found
        return (record, item) if item is None else (self.holder.get(id(item), record), item)

    def inside(self, ref) -> bool:
        return isinstance(ref, _To) or (ref is not None and bool(ref) and self.first <= ref.block <= self.last)

    def following(self, record, n: int) -> list:
        """The n records after ``record``, on into the next block."""
        bi = self.where[id(record)]
        recs = self.blocks[bi].records
        k = next(i for i, r in enumerate(recs) if r is record) + 1
        out = []
        while len(out) < n:
            if k >= len(recs) or recs[k].type == END:
                bi += 1
                if bi > self.last:
                    raise LitError("records run past the country's last block")
                recs, k = self.blocks[bi].records, 0
                continue
            out.append(recs[k])
            k += 1
        return out

    def page_raws(self, page) -> list:
        raws = self.raws.get(id(page))
        if raws is None:
            raws, prev = [], b""
            for i in range(len(page.items)):
                raw = prev[:page.get(53, item=i, default=0)] + bytes(page.get(59, item=i, default=b""))
                raws.append(raw)
                prev = raw
            self.raws[id(page)] = raws
        return raws

    def name_text(self, page, item) -> str:
        k = next(i for i, it in enumerate(page.items) if it is item)
        return self.blocks[self.where[id(page)]].text(self.page_raws(page)[k])

    def native(self, record, xy) -> tuple:
        return self.blocks[self.where[id(record)]].native(xy)

    def stored(self, block: int, point) -> Optional[tuple]:
        b = self.blocks[block]
        x, y = round((point[0] - b.x0) / (1 << b.shift)), round((point[1] - b.y0) / (1 << b.shift))
        limit = (1 << b.coord_bits) - 1
        return (x, y) if 0 <= x <= limit and 0 <= y <= limit else None

    def room(self, block: int, need: int) -> bool:
        if self.sizes[block] + self.grown[block] + need + 256 <= self.budgets.get(block, self.limit):
            return True
        # a full block hands records to its neighbours, while the country's blocks have room in all
        if not self.spread or block in self.budgets:
            return False
        if self.total + need <= len(self.blocks) * (self.limit - 2 * MARGIN):
            return True
        self.short += need              # the country needs more blocks (``lit_for_tiles`` moves it)
        return False

    def touch(self, record, grow: int = 0) -> None:
        self.changed[id(record)] = record
        self.grown[self.where[id(record)]] += grow
        self.total += grow

    def insert_record(self, block: int, at: int, record, grow: int) -> None:
        self.blocks[block].records.insert(at, record)
        self.where[id(record)] = block
        self.touch(record, grow)

    # -- writing --
    def shared(self, numbers: Optional[Struct]) -> Optional[Struct]:
        """A house-number structure (field 52.10 of a street record) with its items, and
        its own fields, shared with the equal ones of the session. An item is field 139 = 0
        and a number (``_numbers``), and a country's millions of items are a few thousand
        different ones: Poland has 2.28 million, 3,385 different, and they were two fifths
        of a session's fields and a third of its lists (Dec 16). Nothing changes such an
        item in place: new numbers are a new structure (``lit_country.house_struct``),
        which goes through here too."""
        if numbers is None:
            return None
        seen = self._numbers
        for k, item in enumerate(numbers.items):
            key = tuple([(f.id, f.sub, f.value) for f in item])
            if all(type(v) is int for _, _, v in key):
                numbers.items[k] = seen.setdefault((1, key), item)
        key = tuple([(f.id, f.sub, f.value) for f in numbers.fields])
        if all(type(v) is int for _, _, v in key):
            numbers.fields = seen.setdefault((0, key), numbers.fields)
        return numbers

    def finish(self) -> tuple:
        """({block: bytes} of the blocks that changed, {block: {old entry: new entry, or
        (block, entry) for an entry that is in another block now}}).

        The references stay as they are until their block is written: an old one names
        its target through the entries as they were decoded (``self.old``), a ``_To``
        names it itself. A target's number now is its block (``self.where``), its
        record's entry and the item's place in the record, which is where it was unless
        the record's items changed. ``NTG1_FINISH=both``: ``finish_by_tables`` after it
        must give the same."""
        out = self._finish()
        if os.environ.get("NTG1_FINISH") == "both" and self.finish_by_tables() != out:
            raise LitError("the two ways of finishing a session give different blocks or numbers")
        return out

    def _finish(self) -> tuple:
        for r in self.changed.values():
            if r.type == PAGE:
                set_page_names(r, self.page_raws(r))
            else:
                r.controls = controls_for(r)
        schema = self.lit.schema()
        where, holder, inside = self.where, self.holder, self.inside
        old, old_records, old_items = self.old, self.old._records, self.old._items
        links = {}                          # block -> the fields of its records that hold a reference into the country
        index = {}                          # id(record) -> {id(item): its place}, of records whose items moved

        def fields_of(bi: int) -> list:
            out = []

            def walk(s: Struct):
                for lst in [s.fields] + s.items:
                    for f in lst:
                        v = f.value
                        if isinstance(v, Struct):
                            walk(v)
                        elif isinstance(v, _To) or (isinstance(v, Ref) and inside(v)):
                            out.append(f)
            for r in self.blocks[bi].records:
                walk(r)
            return out

        def number(record, item, k: int) -> int:
            """block << 24 | entry of the record, or of its item (``k``: where the item was
            among the record's items, if known); -1: it is gone."""
            bi = where.get(id(record))
            if bi is None:
                return -1
            at = bi << 24 | record.entry
            if item is None:
                return at
            items = record.items
            if not (0 <= k < len(items) and items[k] is item):
                places = index.get(id(record))
                if places is None:
                    places = index[id(record)] = {id(it): j for j, it in enumerate(items)}
                k = places.get(id(item), -1)
                if k < 0:
                    return -1
            return at + 1 + k

        def target(v) -> int:
            if isinstance(v, _To):
                record, item, k = v.record, v.item, -1
            else:
                recs, e = old_records.get(v.block), v.entry
                if recs is None or not 0 <= e < len(recs) or recs[e] is None:
                    raise LitError("reference %s leaves the country's blocks" % v)
                record, item, k = recs[e], old_items[v.block][e], old.item_numbers(v.block)[e] - 1
            if item is not None:
                record = holder.get(id(item), record)
            at = number(record, item, k)
            if at < 0:
                raise LitError("a reference points at an entry that is gone")
            return at

        data, sizes, drawn = {}, {}, {}
        dirty = set(self.blocks)
        for _ in range(ROUNDS):
            index.clear()
            for bi, b in self.blocks.items():       # every record's entry, as its block is now
                e = 0
                for r in b.records:
                    if where.get(id(r)) != bi:
                        raise LitError("a record of block %d is not known to be there" % bi)
                    r.entry = e
                    e += 1 + len(r.items)
                if e >> 24:
                    raise LitError("block %d has %d entries" % (bi, e))
            todo = {}                       # block -> the places its references point at
            for bi, b in self.blocks.items():
                fields = links.get(bi)
                if fields is None:
                    fields = links[bi] = fields_of(bi)
                refs = array("Q", [target(f.value) for f in fields])
                if bi not in dirty and drawn.get(bi) == refs:
                    continue                # nothing in it, and nothing it points at, has moved
                b.entry_count = sum(1 + len(r.items) for r in b.records if r.type != END)
                todo[bi] = refs

            def encode(span) -> list:
                """[(block, its bytes, its records' sizes)] of the blocks ``span``."""
                out = []
                for bi in span:
                    fields, symbolic = links[bi], []
                    for f, to in zip(fields, todo[bi]):
                        symbolic.append(f.value)
                        f.value = Ref(to >> 24, to & 0xFFFFFF)
                    try:
                        size = []
                        out.append((bi, encode_block(schema, self.blocks[bi], size), size))
                    finally:
                        for f, v in zip(fields, symbolic):
                            f.value = v
                return out
            order = list(todo)
            if _forked(len(order)):
                parts = _in_jobs(encode, order, weight={bi: self.sizes.get(bi, 0) for bi in order})
            else:
                parts = [encode([bi]) for bi in order]
            for part in parts:
                for bi, encoded, size in part:
                    data[bi], sizes[bi] = encoded, size
                    drawn[bi] = todo[bi]
            over = [bi for bi in sorted(data) if len(data[bi]) > self.limit]
            if not over:
                break
            dirty = self._spread(over, data, sizes) if self.spread else set()
            if not dirty:
                raise BlockTooLarge(over[0], len(data[over[0]]), self.limit)
            for bi in dirty:                # their records are others now
                links.pop(bi, None)
        else:
            raise BlockTooLarge(over[0], len(data[over[0]]), self.limit)
        remap = defaultdict(dict)
        for bi, recs in old_records.items():
            items, ks = old_items[bi], old.item_numbers(bi)
            for e, record in enumerate(recs):
                if record is None:
                    continue
                item = items[e]
                at = number(record if item is None else holder.get(id(item), record), item, ks[e] - 1)
                if at < 0:
                    raise LitError("entry %d:%d is gone" % (bi, e))
                if at != bi << 24 | e:
                    remap[bi][e] = at & 0xFFFFFF if at >> 24 == bi else (at >> 24, at & 0xFFFFFF)
        return {bi: d for bi, d in data.items() if d != self.lit.block(bi)}, dict(remap)

    def finish_by_tables(self) -> tuple:
        """``finish`` as it was until Dec 18, kept to compare with: every reference becomes
        a ``_To`` first (``_symbolic``), and two tables give every record's and every
        item's number in each round. For Germany's five million records and 13 million
        references that was 2 GB on top of the session."""
        links = self._symbolic()
        for r in self.changed.values():
            if r.type == PAGE:
                set_page_names(r, self.page_raws(r))
            else:
                r.controls = controls_for(r)
        schema = self.lit.schema()
        data, sizes, drawn = {}, {}, {}
        dirty = set(self.blocks)
        for _ in range(ROUNDS):
            # where each record and item is now, as one number (block << 24 | entry): a pair
            # for each of Germany's ten million entries was half a GB more
            place, item_place = {}, {}
            for bi, b in self.blocks.items():
                e, base = 0, bi << 24
                for r in b.records:
                    place[id(r)] = base | e
                    for k, item in enumerate(r.items):
                        item_place[id(item)] = base | (e + 1 + k)
                    e += 1 + len(r.items)
                if e >> 24:
                    raise LitError("block %d has %d entries" % (bi, e))
            todo = {}                       # block -> the places its references point at
            for bi, b in self.blocks.items():
                refs = []
                for r in b.records:
                    for f in links[id(r)]:
                        to = f.value
                        at = place.get(id(to.record)) if to.item is None else item_place.get(id(to.item))
                        if at is None:
                            raise LitError("a reference points at an entry that is gone")
                        refs.append(at)
                if bi not in dirty and drawn.get(bi) == refs:
                    continue                # nothing in it, and nothing it points at, has moved
                for r in b.records:
                    r.entry = place[id(r)] & 0xFFFFFF
                b.entry_count = sum(1 + len(r.items) for r in b.records if r.type != END)
                todo[bi] = refs

            def encode(span) -> list:
                """[(block, its bytes, its records' sizes)] of the blocks ``span``."""
                out = []
                for bi in span:
                    b = self.blocks[bi]
                    at, symbolic = iter(todo[bi]), []
                    for r in b.records:
                        for f in links[id(r)]:
                            symbolic.append(f.value)
                            to = next(at)
                            f.value = Ref(to >> 24, to & 0xFFFFFF)
                    try:
                        size = []
                        out.append((bi, encode_block(schema, b, size), size))
                    finally:
                        back = iter(symbolic)
                        for r in b.records:
                            for f in links[id(r)]:
                                f.value = next(back)
                return out
            order = list(todo)
            if _forked(len(order)):
                parts = _in_jobs(encode, order, weight={bi: self.sizes.get(bi, 0) for bi in order})
            else:
                parts = [encode([bi]) for bi in order]
            for part in parts:
                for bi, encoded, size in part:
                    data[bi], sizes[bi] = encoded, size
                    drawn[bi] = todo[bi]
            over = [bi for bi in sorted(data) if len(data[bi]) > self.limit]
            if not over:
                break
            dirty = self._spread(over, data, sizes) if self.spread else set()
            if not dirty:
                raise BlockTooLarge(over[0], len(data[over[0]]), self.limit)
        else:
            raise BlockTooLarge(over[0], len(data[over[0]]), self.limit)
        remap = defaultdict(dict)
        for (bi, old), (record, item) in self.old.items():
            at = place.get(id(record)) if item is None else item_place.get(id(item))
            if at is None:
                raise LitError("entry %d:%d is gone" % (bi, old))
            at = (at >> 24, at & 0xFFFFFF)
            if at != (bi, old):
                remap[bi][old] = at[1] if at[0] == bi else at
        return {bi: d for bi, d in data.items() if d != self.lit.block(bi)}, dict(remap)

    def _symbolic(self) -> dict:
        """Every reference into the country's blocks as a ``_To``, so that it follows its
        target wherever that ends up: {id(record): [the fields that hold one]} (a field and
        its ``_To`` as a pair were 0.7 GB more for Germany's 13 million references)."""
        links = {}
        for b in self.blocks.values():
            for r in b.records:
                out = []

                def walk(s: Struct):
                    for lst in [s.fields] + s.items:
                        for f in lst:
                            v = f.value
                            if isinstance(v, Struct):
                                walk(v)
                            elif isinstance(v, _To) or (isinstance(v, Ref) and self.inside(v)):
                                record, item = self.hit(v)
                                f.value = _To(record, item)
                                out.append(f)
                walk(r)
                links[id(r)] = out
        return links

    # -- a block too large: its neighbours take records --
    def _spread(self, over: list, data: dict, sizes: dict) -> set:
        """Hand records of the blocks in ``over`` to their neighbours: each to the nearest
        run of blocks, after it or before it, that holds its excess. Returns the blocks that
        changed (empty: the country's blocks are full)."""
        cap = self.limit - MARGIN
        size = {bi: len(d) for bi, d in data.items()}
        dirty = set()

        def reach(bi: int, step: int) -> Optional[int]:
            total, n = size[bi], 0
            while self.first <= bi + (n + 1) * step <= self.last:
                n += 1
                total += size[bi + n * step]
                if total <= (n + 1) * cap:
                    return n
            return None

        for bi in over:
            if size[bi] <= cap:
                continue                    # a neighbour's records have left through it already
            ahead, back = reach(bi, 1), reach(bi, -1)
            if ahead is None and back is None:
                return set()
            step = 1 if back is None or (ahead is not None and ahead <= back) else -1
            for k in range(ahead if step == 1 else back):
                a = bi + k * step
                if size[a] <= cap:
                    break
                got = self._hand(a, a + step, size[a] - cap, sizes)
                size[a] -= got[0]
                size[a + step] += got[0] + got[1]
                dirty |= {a, a + step}
            self.moved["blocks_relieved"] += 1
        return dirty

    def _hand(self, a: int, b: int, excess: int, sizes: dict) -> tuple:
        """The last records of block ``a`` become the first of ``b`` = a + 1, or its first
        records the last of ``b`` = a - 1, until ``excess`` bytes have left. Returns (bytes
        that left a, bytes b grows by on top of them)."""
        recs, sz, to = self.blocks[a].records, sizes[a], self.blocks[b].records
        n = got = 0
        if b > a:
            while got < excess and len(recs) - 1 - n > 1:       # the end marker stays, and one record
                n += 1
                got += sz[len(recs) - 1 - n]
            cut = slice(len(recs) - 1 - n, len(recs) - 1)
            at = 0
        else:
            while got < excess and n < len(recs) - 2:
                got += sz[n]
                n += 1
            cut = slice(0, n)
            at = len(to) - 1                                    # in front of the end marker
        moving = recs[cut]
        extra = self._adopt(moving, a, b)
        sizes[b][at:at] = sz[cut]
        to[at:at] = moving
        del recs[cut], sz[cut]
        self.moved["records"] += n
        return got, extra

    def _adopt(self, records: list, a: int, b: int) -> int:
        """Records of block ``a`` on their way into block ``b``: positions on b's grid (its
        origin and coordinate width follow when they must, the step stays, so that b's own
        positions keep their values), names in b's tokens. Returns the bytes b grows by
        besides the records themselves."""
        A, B = self.blocks[a], self.blocks[b]
        extra = 0
        fields = [f for r in records for f in _coords(r)]
        if fields:
            own = [f for r in B.records for f in _coords(r)]
            if not own:                     # a block of names only: the grid comes with the records
                B.shift, B.coord_bits, B.x0, B.y0 = A.shift, A.coord_bits, A.x0, A.y0
            else:
                # from where the position was at first, so that a second move adds no error
                points = [self.exact.setdefault(id(f), A.native(f.value)) for f in fields]
                step = 1 << B.shift
                kx = max(0, -((min(p[0] for p in points) - B.x0) // step))
                ky = max(0, -((min(p[1] for p in points) - B.y0) // step))
                if kx or ky:
                    B.x0 -= kx * step
                    B.y0 -= ky * step
                    for f in own:
                        f.value = (f.value[0] + kx, f.value[1] + ky)
                for f, p in zip(fields, points):
                    x, y = (p[0] - B.x0) / step, (p[1] - B.y0) / step
                    if f.id == 62:          # a box keeps what it holds
                        f.value = (int(x // 1), int(y // 1))
                    elif f.id == 61:
                        f.value = (int(-(-x // 1)), int(-(-y // 1)))
                    else:
                        f.value = (round(x), round(y))
                top = max(v for f in own + fields for v in f.value)
                bits = B.coord_bits
                while top >= 1 << bits:
                    if bits == 24:
                        raise LitError("block %d: positions too far apart" % b)
                    bits = {8: 12, 12: 16, 16: 24}[bits]
                extra += len(own) * (_COORD_BYTES[bits] - _COORD_BYTES[B.coord_bits])
                extra += len(fields) * (_COORD_BYTES[bits] - _COORD_BYTES[A.coord_bits])
                B.coord_bits = bits
        # the characters the records bring must not be token codes of b: free those first
        plain, need = {}, set()
        for r in records:
            if r.type == PAGE:
                plain[id(r)] = [A.tokens.expand(raw) for raw in self.page_raws(r)]
                need.update(c for text in plain[id(r)] for c in text)
            else:
                for f in _byte_fields(r):
                    if f.id in _TEXT_FIELDS and any(c in A.tokens.codes or c in B.tokens.codes for c in f.value):
                        raise LitError("a text of a type-%d record cannot change its block" % r.type)
                    need.update(f.value)    # plain bytes (an index's letters) stay readable
        for c in sorted(need):
            if c in B.tokens.codes:
                extra += self._free(b, c, need)
        for r in records:
            if r.type == PAGE:
                raws = [self._tokenize(b, text) for text in plain[id(r)]]
                extra += sum(map(len, raws)) - sum(map(len, self.page_raws(r)))
                self.raws[id(r)] = raws
                _write_names(r, raws)
            self.where[id(r)] = b
        return extra

    def _tokenize(self, b: int, plain: bytes) -> bytes:
        """Text in block ``b``'s tokens: the longest token at each place, as ``encode_text``."""
        tokens = self.blocks[b].tokens
        match = self._match.get(b)
        if match is None:
            match = self._match[b] = defaultdict(list)
            for exp, code in sorted(((tokens.expand(bytes((c,))), c) for c in tokens.codes), key=lambda e: -len(e[0])):
                if len(exp) > 1:
                    match[exp[0]].append((exp, code))
        out, i = bytearray(), 0
        while i < len(plain):
            for exp, code in match.get(plain[i], ()):
                if plain.startswith(exp, i):
                    out.append(code)
                    i += len(exp)
                    break
            else:
                out.append(plain[i])
                i += 1
        return bytes(out)

    def _free(self, b: int, c: int, coming: set) -> int:
        """Byte ``c`` is a token code of block ``b`` and a text now needs it as a character:
        the token takes a byte value that neither the block nor the texts on their way
        (their bytes: ``coming``) use, or, when there is none, it is written out wherever
        it stands. Returns the bytes the block grows by."""
        B = self.blocks[b]
        codes = B.tokens.codes
        pages = [r for r in B.records if r.type == PAGE]
        used = set(codes)
        for body in codes.values():
            used.update(body)
        for r in B.records:
            if r.type == PAGE:
                for raw in self.page_raws(r):
                    used.update(raw)
            else:
                for f in _byte_fields(r):
                    used.update(f.value)
        spare = [x for x in range(1, 256) if x not in used and x not in coming and x != c]
        body = codes.pop(c)
        grow = 0
        if spare:
            change = lambda raw: raw.translate(bytes.maketrans(bytes((c,)), bytes((spare[0],))))
            codes[spare[0]] = body
        else:
            change = lambda raw: raw.replace(bytes((c,)), body)
            grow -= len(body) + 2
        for code in list(codes):
            codes[code] = change(codes[code])
        for r in pages:
            old = self.page_raws(r)
            raws = [change(raw) for raw in old]
            grow += sum(map(len, raws)) - sum(map(len, old))
            self.raws[id(r)] = raws
            _write_names(r, raws)
        self._match.pop(b, None)
        self.moved["token_codes_freed"] += 1
        return grow


def now_at(remap: dict, block: int, entry: int) -> tuple:
    """Where an old entry is after an update: (block, entry), by ``Session.finish``'s map."""
    new = remap.get(block, {}).get(entry, entry)
    return new if isinstance(new, tuple) else (block, new)


def patch_outside(lit, remap: dict, sources) -> dict:
    """New bytes of the blocks in ``sources`` whose references into renumbered blocks move."""
    out, schema = {}, lit.schema()
    limit = max(size for _, size in lit.blocks())
    for b in sorted(sources):
        blk = lit.decode_block(b)
        changed = False
        for r in blk.records:
            for f in _all_refs(r):
                if f.value.entry in remap.get(f.value.block, ()):
                    f.value = Ref(*now_at(remap, f.value.block, f.value.entry))
                    changed = True
        if changed:
            out[b] = encode_block(schema, blk)
            if len(out[b]) > limit:
                raise LitError("block %d, which points into the country, would have %d bytes" % (b, len(out[b])))
    return out


# -- lists ----------------------------------------------------------------------------------

class PagedList:
    """A sorted list: one page, or a letter index over pages. The pages are name pages
    (type 48) or, for a locality's streets, sets of names of its commune's list (type 49)."""

    def __init__(self, session: Session, head_ref, owner=None):
        self.s, self.owner = session, owner
        head, item = session.hit(head_ref)
        if item is not None:
            raise LitError("a list head is an item")
        self.head, self.indexes, self.pages = head, [], []
        if head.type in (PAGE, SET):
            self.pages = [head]
        elif head.type == INDEX:
            self.indexes = [head]
            left = head.get(101)
            for r in self._after(head):
                if r.type == INDEX:
                    self.indexes.append(r)
                elif r.type in (PAGE, SET):
                    self.pages.append(r)
                    left -= len(r.items)
                else:
                    raise LitError("a type-%d record inside a list" % r.type)
                if left <= 0:
                    break
            if left:
                raise LitError("a list's pages do not add up to its count")
        else:
            raise LitError("a list starts with a type-%d record" % head.type)
        self.kind = self.pages[0].type
        self.changed = False
        self._kept = None               # (the session's key, the entries' keys): ``_keys``
        if any(p.type != self.kind for p in self.pages):
            raise LitError("a list with pages of two kinds")

    def _after(self, record):
        bi = self.s.where[id(record)]
        recs = self.s.blocks[bi].records
        k = next(i for i, r in enumerate(recs) if r is record) + 1
        while True:
            if k >= len(recs) or recs[k].type == END:
                bi += 1
                if bi > self.s.last:
                    return
                recs, k = self.s.blocks[bi].records, 0
                continue
            yield recs[k]
            k += 1

    def members(self, page) -> list:
        """The fields of a set that name its members, one per item."""
        return [f for f in page.fields if f.id == 86]

    def text(self, page, k: int) -> str:
        if self.kind == PAGE:
            return self.s.blocks[self.s.where[id(page)]].text(self.s.page_raws(page)[k])
        record, item = self.s.hit(self.members(page)[k].value)
        return self.s.name_text(record, item)

    def entries(self) -> list:
        """[(text, page, item)] in list order."""
        return [(self.text(p, k), p, item) for p in self.pages for k, item in enumerate(p.items)]

    def simple(self) -> bool:
        """Only what this module writes: plain names or members, one target each."""
        for p in self.pages:
            if self.kind == PAGE:
                if p.controls[0] & 0x06 or any([(f.id, f.sub) for f in it] != [(53, 0), (59, 0), (60, 0)] for it in p.items):
                    return False
            else:
                if len(self.members(p)) != len(p.items) or any(len(it) != 1 or it[0].id != 60 for it in p.items) \
                        or any(f.id not in (56, 102, 86) for f in p.fields):
                    return False
        return True

    # -- the letter indexes --
    def _prefix(self, index) -> str:
        raw = index.get(81)
        return self.s.blocks[self.s.where[id(index)]].text(raw) if raw else ""

    def index_content(self) -> list:
        """What each index holds by the rule: [(index, count, first, [(letter, target)])];
        a target is (record, item or None). An index lists the letters that follow its
        prefix, in list order; a letter leads to its own index if it has one, else to the
        page that starts with its first name, else to that name. The prefix of a letter's
        index is all that its names have in common (``KELMIJOS SODU `` right under ``KEL``
        in Vilnius); a name that is the prefix itself has an empty letter, which leads to
        the name (``BOR`` in Poland's towns)."""
        entries = self.entries()
        prefixes = {self._prefix(ix): ix for ix in self.indexes}
        out = []
        for ix in self.indexes:
            p = self._prefix(ix)
            group = [e for e in entries if e[0].startswith(p)]
            under = {}                          # letter -> what the names of the group that have it next start with
            for text, _, _ in group:
                c, known = text[len(p):len(p) + 1], under.get(text[len(p):len(p) + 1], text)
                n = len(p)
                while n < min(len(known), len(text)) and known[n] == text[n]:
                    n += 1
                under[c] = known[:n]
            letters, seen = [], set()
            for text, page, item in group:
                c = text[len(p):len(p) + 1]
                if c in seen:
                    continue
                seen.add(c)
                if not c:
                    letters.append((b"", (page, item)))
                    continue
                sub = prefixes.get(p + c) or prefixes.get(under[c])
                target = (sub, None) if sub is not None else ((page, None) if page.items[0] is item else (page, item))
                letter = ord(c)                 # stored as a number below 0x80, else as one byte
                letters.append((letter if letter < 0x80 else bytes((letter,)), target))
            out.append((ix, len(group), (group[0][1], group[0][2]) if group else None, letters))
        return out

    def index_matches(self) -> bool:
        content = self.index_content()
        for ix, count, first, letters in content:
            if ix.get(101) != count or first is None or self.s.hit(ix.get(45)) != first:
                return False
            have = [(ix.get(83, item=i), self.s.hit(ix.get(60, item=i))) for i in range(len(ix.items))]
            if [(l, (id(t[0]), id(t[1]))) for l, t in have] != [(l, (id(t[0]), id(t[1]))) for l, t in letters]:
                return False
        return self._cut_off(content) is None

    def _cut_off(self, content: list):
        """The first index of ``index_content`` below the head that no letter leads to (V19 has
        none in any country)."""
        led = {id(target[0]) for _, _, _, letters in content for _, target in letters}
        return next((ix for ix in self.indexes if ix is not self.head and id(ix) not in led), None)

    def _index_above(self, lost) -> None:
        """An index in front of ``lost``, which a new name cut off: the name has the letter that
        led there but not the whole prefix (``DARZIELVE`` beside the 62 names of ``DARZINU ``
        in Latvia). By the original's rule the letter leads to an index of all that its names
        have in common now, and one of that index's letters to ``lost``."""
        prefix = self._prefix(lost)
        above = max((p for p in map(self._prefix, self.indexes) if p != prefix and prefix.startswith(p)), key=len, default="")
        names = [t for t, _, _ in self.entries() if t.startswith(prefix[:len(above) + 1])]
        shared = names[0]
        while not all(t.startswith(shared) for t in names):
            shared = shared[:-1]
        if len(shared) >= len(prefix):
            raise LitError("no letter leads to the index %r of a list" % prefix)
        block = self.s.where[id(lost)]
        # the prefix is plain, as the original's are, and a part of the other's: none of it is a token of the block
        index = Record(INDEX, [Field(56, 0, 0), Field(102, 0, _To(self.head)), Field(101, 0, len(names)),
                               Field(81, 0, shared.encode("latin-1")), Field(45, 0, None)], [])
        recs = self.s.blocks[block].records
        self.s.insert_record(block, next(i for i, r in enumerate(recs) if r is lost), index, 14 + len(shared))
        self.indexes.insert(next(i for i, ix in enumerate(self.indexes) if ix is lost), index)

    def write_indexes(self) -> None:
        content = self.index_content()
        while (lost := self._cut_off(content)) is not None:
            self._index_above(lost)
            content = self.index_content()
        for ix, count, first, letters in content:
            if any([(f.id, f.sub) for f in it] != [(83, 0), (60, 0)] for it in ix.items):
                raise LitError("unexpected letter-index item")
            before = len(ix.items)
            for f in ix.fields:
                if f.id == 101:
                    f.value = count
                elif f.id == 45:
                    f.value = _To(*first)
            old = {ix.get(83, item=i): ix.items[i] for i in range(len(ix.items))}
            items = []
            for letter, target in letters:
                item = old.get(letter) or [Field(83, 0, letter), Field(60, 0, None)]
                item[1].value = _To(*target)
                items.append(item)
            gone = [it for it in ix.items if not any(it is x for x in items)]
            if gone:
                raise LitError("a letter left its index")
            ix.items[:] = items
            self.s.touch(ix, 4 * (len(items) - before))

    # -- adding --
    def insert(self, text: str, make) -> Optional[tuple]:
        """Add an entry at its place in the order. ``make(page)`` returns (member value or
        raw name, target value). Returns (page, item), or None when there is no room."""
        keys, key = self._keys(), self.s.key(text)
        spot = bisect.bisect_right(keys, key)
        if spot < len(keys):
            page, k = self._place(spot)
            if k == 0 and spot > 0 and len(page.items) >= PAGE_ITEMS:
                before = self._place(spot - 1)[0]
                if len(before.items) < PAGE_ITEMS:
                    page, k = before, len(before.items)
        else:
            page, k = self.pages[-1], len(self.pages[-1].items)
        if len(page.items) >= PAGE_ITEMS:
            if not self.indexes and not self._index():
                return None             # a single page or set that is full
            page, k = self._split(page, k)
            if page is None:
                return None
        block = self.s.where[id(page)]
        first, target = make(page)
        if first is None:
            return None
        if self.kind == PAGE:
            if not self.s.room(block, len(first) + 6):
                return None
            item = [Field(53, 0, 0), Field(59, 0, b""), Field(60, 0, target)]
            page.items.insert(k, item)
            self.s.page_raws(page).insert(k, first)
            self.s.touch(page, len(first) + 6)
            self.changed = True
            keys.insert(spot, key)
        else:
            if not self.s.room(block, 10):
                return None
            item = [Field(60, 0, target)]
            members = self.members(page)
            at = lambda f: next(i for i, x in enumerate(page.fields) if x is f)
            pos = at(members[k]) if k < len(members) else (at(members[-1]) + 1 if members else len(page.fields))
            page.fields.insert(pos, Field(86, 0, first))
            page.items.insert(k, item)
            self.s.touch(page, 10)
            self.changed = True
            keys.insert(spot, key)
        return page, item

    def _keys(self) -> list:
        """The entries' collation keys in list order, kept with the list and brought along
        by ``insert``. Made again for every insert (all names of a town's list read each
        time) they were most of Poland's destination entry (Dec 16)."""
        kept = self._kept
        if kept is None or kept[0] is not self.s.key or len(kept[1]) != sum(len(p.items) for p in self.pages):
            kept = self._kept = (self.s.key, [self.s.key(e[0]) for e in self.entries()])
        return kept[1]

    def _place(self, spot: int) -> tuple:
        """(page, place in it) of the list's entry number ``spot``."""
        for p in self.pages:
            if spot < len(p.items):
                return p, spot
            spot -= len(p.items)
        raise LitError("a list has no entry %d" % spot)

    def _index(self) -> bool:
        """A letter index for a list that was one page and is full: the index becomes the
        head of the list and the owner of its pages."""
        page = self.pages[0]
        block = self.s.where[id(page)]
        if self.kind != PAGE or self.owner is None or self.owner.get(54, 7) is None or not self.s.room(block, 64):
            return False
        index = Record(INDEX, [Field(56, 0, 1), Field(102, 0, _To(self.owner)), Field(101, 0, len(page.items)),
                               Field(45, 0, _To(page, page.items[0]))], [])
        recs = self.s.blocks[block].records
        self.s.insert_record(block, next(i for i, r in enumerate(recs) if r is page), index, 16)
        for f in page.fields:
            if f.id == 102:
                f.value = _To(index)
            elif f.id == 56:
                f.value = 0
        page.controls[0] &= ~1          # field 56 is bit 0 of a name page's type byte
        for f in self.owner.fields:
            if f.id == 54 and f.sub == 7:
                f.value = _To(index)
        self.s.touch(page)
        self.head, self.indexes, self.changed = index, [index], True
        return True

    def _split(self, page, k: int) -> tuple:
        """Two pages for a full one; returns the page and position for entry ``k``."""
        block = self.s.where[id(page)]
        if not self.s.room(block, 16):
            return None, None
        half = len(page.items) // 2
        new = Record(page.type, [Field(f.id, f.sub, f.value) for f in page.fields if f.id != 86], page.items[half:])
        new.controls = list(page.controls)
        del page.items[half:]
        for item in new.items:
            self.s.holder[id(item)] = new
        if id(page) in self.s.list_of:
            self.s.list_of[id(new)] = self.s.list_of[id(page)]
        if self.kind == PAGE:
            raws = self.s.page_raws(page)
            self.s.raws[id(new)] = raws[half:]
            del raws[half:]
        else:
            members = self.members(page)
            for f in members[half:]:
                page.fields.remove(f)
                new.fields.append(f)
        recs = self.s.blocks[block].records
        self.s.insert_record(block, next(i for i, r in enumerate(recs) if r is page) + 1, new, 8)
        self.s.touch(page)
        self.pages.insert(next(i for i, p in enumerate(self.pages) if p is page) + 1, new)
        self.changed = True
        return (page, k) if k <= half else (new, k - half)


# -- the country's streets ------------------------------------------------------------------

class Commune:
    def __init__(self, session: Session, record):
        self.s, self.record = session, record
        self.streets = PagedList(session, record.get(54, 7), record)
        for page in self.streets.pages:
            session.list_of[id(page)] = id(self)
        self.usable = self.streets.kind == PAGE and self.streets.simple() and self.streets.index_matches()
        self.names = []                 # (text, page, item, [street records])
        for text, page, item in self.streets.entries():
            self.names.append((text, page, item, self._records(item[-1].value)))
        self.localities = []            # (locality record, PagedList or None)
        self.sets_of = defaultdict(list)    # id(street record) -> [index into localities]
        ref, seen = record.get(521), set()
        while ref and ref not in seen:
            seen.add(ref)
            loc, _ = session.hit(ref)
            lst = None
            head = loc.get(54, 7)
            if head and session.inside(head) and session.hit(head)[0].type in (SET, INDEX):
                try:
                    lst = PagedList(session, head)
                except LitError:
                    lst = None
                if lst is not None and not (lst.kind == SET and lst.simple() and lst.index_matches()):
                    lst = None
            if lst is not None:
                for page in lst.pages:
                    for item in page.items:
                        for r in self._records(item[0].value):
                            if len(self.localities) not in self.sets_of[id(r)]:
                                self.sets_of[id(r)].append(len(self.localities))
            self.localities.append((loc, lst))
            ref = loc.get(520)

    def _records(self, ref, depth: int = 0) -> list:
        """The street records a name, a group or a set leads to."""
        if ref is None or not self.s.inside(ref) or depth > 4:
            return []
        r, item = self.s.hit(ref)
        if item is not None:
            return []
        if r.type == STREET:
            return [r]
        if r.type == GROUP and r.items:         # its records by reference (a street of a locality's set)
            return [x for it in r.items for x in self._records(it[-1].value, depth + 1)]
        if r.type == GROUP:
            out = []
            for m in self.s.following(r, r.get(69, default=0)):
                out += [m] if m.type == STREET else self._records(_To(m), depth + 1)
            return out
        if r.type == SET:
            return [x for it in r.items for x in self._records(it[-1].value, depth + 1)]
        return []


def _commune_name(session: Session, c) -> str:
    """A commune for a message: its record's place and first street names."""
    where = next(((b, e) for (b, e), (r, item) in session.old.items() if r is c.record and item is None), None)
    first = c.names[0][0] if c.names else "-"
    return "entry %s (streets from %r)" % ("%d:%d" % where if where else "?", first)


def _bare_names(session: Session, found: list) -> list:
    """(block, entry) of what the names of the communes' lists lead to where that is no
    street record (``Commune.names`` with no records), inside the country. The original
    has a few: Lithuania one, a name that leads to a set of two items (V19, Dec 21)."""
    return sorted({(ref.block, ref.entry) for c in found for _, _, item, records in c.names
                   for ref in [item[-1].value] if not records and isinstance(ref, Ref) and session.inside(ref)})


def _bare_name_left(session: Session, c, bare: set) -> int:
    """How many of commune ``c``'s names lead to no street record and were like that in
    the original (``bare``: where those lead now); raises for a name that was not."""
    left = 0
    for _, _, item, records in c.names:
        ref = item[-1].value
        if records or not session.inside(ref):
            continue
        if isinstance(ref, Ref) and (ref.block, ref.entry) in bare:
            left += 1
            continue
        raise LitError("a street name without a street record")
    return left


def choose_collation(session: Session, found: list):
    """Set ``session.key`` to the order the country's own lists follow: the one of
    ``collation_key`` under which none of them is out of order (Luxembourg's rule when
    both or neither fit)."""
    def fits(key):
        return all(all(key(a[0]) <= key(b[0]) for a, b in zip(c.names, c.names[1:])) for c in found)
    last = functools.partial(collation_key, umlauts_last=True)
    session.key = last if not fits(collation_key) and fits(last) else collation_key
    return session.key


def communes(session: Session) -> list:
    return [Commune(session, r) for b in session.blocks.values() for r in list(b.records)
            if r.type == TOWN and r.get(57) == 1 and r.get(54, 7) is not None and session.inside(r.get(54, 7))]


def _numbers(record) -> Optional[set]:
    """The house numbers of a street record; None when they are stored in a form this
    module does not rewrite (explicit ranges, letters)."""
    hn = record.get(52, 10)
    if hn is None:
        return set()
    plain = [(139, 0), (515, 0)]            # an item of the packed form: field 139 = 0, then the number
    if any(f.value for f in hn.fields) or any([(f.id, f.value if f.id == 139 else 0) for f in it] != plain for it in hn.items):
        return None
    out = set()
    for a, b, step in house_numbers(hn):
        if b - a > 20000:
            return None
        out.update(range(a, b + 1, step))
    return out


def osm_streets(roads: list, addresses: list) -> list:
    """The named streets of built roads: [{"name", "key", "points", "nodes", "numbers":
    [(point, number)], "crossing": {keys}}]. Pieces of one name that touch, or lie within
    ``JOIN_M`` of each other, are one street."""
    from .model_osm import normalize_name
    by_key = defaultdict(list)
    at_node = defaultdict(set)
    for a, b, word, pair, tags in roads:
        if tags and tags.get("name") and a != b:
            key = normalize_name(tags["name"])
            if key:
                by_key[key].append((a, b, tags["name"]))
                at_node[a].add(key)
                at_node[b].add(key)
    cell = 400
    out, where = [], defaultdict(list)
    for key, segs in by_key.items():
        parent = {}

        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        grid = defaultdict(list)
        for a, b, _ in segs:
            parent[find(a)] = find(b)
            for p in (a, b):
                grid[(p[0] // cell, p[1] // cell)].append(p)
        for (cx, cy), pts in grid.items():
            for gx in (cx - 1, cx, cx + 1):
                for gy in (cy - 1, cy, cy + 1):
                    for q in grid.get((gx, gy), ()):
                        if find(q) != find(pts[0]) and any(distance_m(p, q) <= JOIN_M for p in pts):
                            parent[find(q)] = find(pts[0])
        groups = defaultdict(list)
        for a, b, name in segs:
            groups[find(a)].append((a, b, name))
        for members in groups.values():
            nodes = {p for a, b, _ in members for p in (a, b)}
            names = Counter(name for _, _, name in members)
            street = {"name": names.most_common(1)[0][0], "key": key, "points": sorted(nodes), "nodes": nodes,
                      "segments": [(a, b) for a, b, _ in members],
                      "numbers": (), "crossing": {k for n in nodes for k in at_node[n]} - {key}}
            for p in nodes:
                where[(key, p[0] // cell, p[1] // cell)].append((p, len(out)))
            out.append(street)
    for point, street, number in addresses:
        key = normalize_name(street)
        best = None
        cx, cy = point[0] // cell, point[1] // cell
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for p, i in where.get((key, gx, gy), ()):
                    d = distance_m(point, p)
                    if d <= JOIN_M and (best is None or d < best[0]):
                        best = (d, i)
        if best:
            street = out[best[1]]
            if not street["numbers"]:
                street["numbers"] = _Numbers()      # in an array: a country has millions
            street["numbers"].append((point, number))
    return out


class _NewStreet:
    """What the crossings need of a street that was added: its points, in an array, and the
    names it crosses, in order. The street as ``Roads.streets`` gives it holds its nodes
    three times as tuples, and all of a country's new streets wait for the crossings
    (Poland's 239,383: 1.4 GB of the 2.1 GB that the loop over the streets added, Dec 16)."""
    __slots__ = ("flat", "crossing")

    def __init__(self, street: dict):
        self.flat = array("i", [v for p in street["points"] for v in p])
        self.crossing = tuple(sorted(street["crossing"]))

    def points(self) -> list:
        flat = self.flat
        return [(flat[i], flat[i + 1]) for i in range(0, len(flat), 2)]


def _nearest(points: list, p) -> tuple:
    best = min(points, key=lambda q: (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2)
    return distance_m(best, p), best


class _Roads:
    """Is there a road near a point?"""

    def __init__(self, roads: list, cell: int = 128):
        self.cell = cell
        self.grid = defaultdict(list)
        for a, b, word, pair, tags in roads:
            for gx in range(min(a[0], b[0]) // cell, max(a[0], b[0]) // cell + 1):
                for gy in range(min(a[1], b[1]) // cell, max(a[1], b[1]) // cell + 1):
                    self.grid[(gx, gy)].append((a, b))

    def near(self, p, metres: float) -> bool:
        reach = int(metres // self.cell) + 1
        cx, cy = p[0] // self.cell, p[1] // self.cell
        segments = [sg for gx in range(cx - reach, cx + reach + 1) for gy in range(cy - reach, cy + reach + 1)
                    for sg in self.grid.get((gx, gy), ())]
        return bool(segments) and _nearest_on(segments, p)[0] <= metres


def _nearest_on(segments: list, p) -> tuple:
    """(metres, the point) of the road nearest to ``p``."""
    best = None
    for a, b in segments:
        dx, dy = b[0] - a[0], b[1] - a[1]
        ll = dx * dx + dy * dy
        t = 0.0 if ll == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll))
        q = (a[0] + t * dx, a[1] + t * dy)
        d = (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2
        if best is None or d < best[0]:
            best = (d, q)
    return distance_m(best[1], p), (round(best[1][0]), round(best[1][1]))


NAME_CELL = 4096            # native units: the grid of one name's records (``_NameGrid``)


class _NameGrid:
    """The street records of one name by place, to find those that can lie within
    ``MATCH_M`` of a street. A common name ("Hauptstraße": thousands of records, and as
    many streets in OSM) had every record measured against every street of the name;
    Germany's destination entry stood in that for hours.

    ``near(segments)`` gives the records in their order, those left out farther than
    ``MATCH_M`` from every point of the segments: within it, a record is no more than
    ``MATCH_M`` metres north or south and east or west of the street's nearest point,
    which lies in the segments' box; a metre is at most 1 / 1.0018 units north-south
    and 1 / (1.546 cos latitude) east-west (``distance_m``), with the latitude taken
    0.1° beyond the box (the record's own is that of a point 400 m away at most)."""

    FEW = 24                # so few records are measured as they are

    def __init__(self, records: list):
        self.records = records
        self.cells = None
        if len(records) > self.FEW:
            self.cells = defaultdict(list)
            for n, rec in enumerate(records):
                self.cells[(int(rec[3][0]) // NAME_CELL, int(rec[3][1]) // NAME_CELL)].append(n)

    def near(self, segments: list) -> list:
        if self.cells is None:
            return self.records
        xs = [p[0] for sg in segments for p in sg[:2]]
        ys = [p[1] for sg in segments for p in sg[:2]]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        lat = min(89.0, max(abs(y0), abs(y1)) * 0.000009 + 0.1)
        pad_x = int(MATCH_M / (111320 / 72000 * math.cos(math.radians(lat))) * 1.02) + 2
        pad_y = int(MATCH_M / (0.000009 * 111320) * 1.02) + 2
        gx0, gx1 = int(x0 - pad_x) // NAME_CELL, int(x1 + pad_x) // NAME_CELL
        gy0, gy1 = int(y0 - pad_y) // NAME_CELL, int(y1 + pad_y) // NAME_CELL
        if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) >= len(self.cells):     # a long road: every cell that has records
            picked = [n for (gx, gy), ns in self.cells.items() if gx0 <= gx <= gx1 and gy0 <= gy <= gy1 for n in ns]
        else:
            picked = [n for gx in range(gx0, gx1 + 1) for gy in range(gy0, gy1 + 1) for n in self.cells.get((gx, gy), ())]
        picked.sort()
        return [self.records[n] for n in picked]


class _RecordGrid:
    """All street records by place, to find the record nearest to a street that the data
    lacks: of the records in the nine cells around the street's anchor, the one whose
    place is nearest to the street's points, within ``NEAR_M`` (of equal ones the first,
    in the order of the cells and of the records in them).

    ``nearest_one_by_one`` is the search as it was, the reference: every record of the
    nine cells (four square kilometres each; a city's thousands of records) measured
    against every point of the street. Poland's destination entry stood in it for most
    of its loop over the streets (Dec 17). ``nearest`` gives the same record: one record
    near the anchor is measured first, and no record farther than that one from the box
    of the street's points can be nearer than it (a metre is at most 1 / 1.0018 units
    north-south and 1 / (1.546 cos latitude) east-west, the latitude taken 0.1° beyond
    the box), so only the records in the box so widened are measured, in their order."""

    CELL = 2000             # native units: the cells the search is defined by
    FINE = 250              # the cells the records are found in; divides CELL

    def __init__(self):
        self.cells = defaultdict(list)      # (gx, gy) -> [(place, commune, record)]
        self.fine = defaultdict(list)       # fine cell -> [(gx, gy, index in its cell, place, commune, record)]

    def add(self, pos, commune, record) -> None:
        gx, gy = pos[0] // self.CELL, pos[1] // self.CELL
        row = self.cells[(gx, gy)]
        self.fine[(pos[0] // self.FINE, pos[1] // self.FINE)].append((gx, gy, len(row), pos, commune, record))
        row.append((pos, commune, record))

    def nearest_one_by_one(self, points: list, anchor) -> Optional[tuple]:
        best = None
        cx, cy = anchor[0] // self.CELL, anchor[1] // self.CELL
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for pos, c, r in self.cells.get((gx, gy), ()):
                    d = _nearest(points, pos)[0]
                    if d <= NEAR_M and (best is None or d < best[0]):
                        best = (d, c, r)
        return best

    def nearest(self, points: list, anchor) -> Optional[tuple]:
        """(distance in metres, commune, record) or None, as ``nearest_one_by_one``."""
        cell, fine, per = self.CELL, self.FINE, self.CELL // self.FINE
        cx, cy = anchor[0] // cell, anchor[1] // cell
        fx0, fx1, fy0, fy1 = (cx - 1) * per, (cx + 2) * per - 1, (cy - 1) * per, (cy + 2) * per - 1    # the nine cells
        # one record near the anchor: the fine cells around it, ring by ring
        ax, ay = int(anchor[0] // fine), int(anchor[1] // fine)
        first = None
        for ring in range(2 * per):
            for fx in range(max(fx0, ax - ring), min(fx1, ax + ring) + 1):
                if fx in (ax - ring, ax + ring):        # a side of the ring; else its two ends in this column
                    ys = range(max(fy0, ay - ring), min(fy1, ay + ring) + 1)
                else:
                    ys = [y for y in (ay - ring, ay + ring) if fy0 <= y <= fy1]
                for fy in ys:
                    found = self.fine.get((fx, fy))
                    if found:
                        first = found[0]
                        break
                if first is not None:
                    break
            if first is not None:
                break
        if first is None:
            return None
        within = min(NEAR_M, _nearest(points, first[3])[0])
        x0, x1 = min(p[0] for p in points), max(p[0] for p in points)
        y0, y1 = min(p[1] for p in points), max(p[1] for p in points)
        lat = min(89.0, max(abs(y0), abs(y1)) * 0.000009 + 0.1)
        pad_x = int(within / (111320 / 72000 * math.cos(math.radians(lat))) * 1.02) + 2
        pad_y = int(within / (0.000009 * 111320) * 1.02) + 2
        x0, x1, y0, y1 = x0 - pad_x, x1 + pad_x, y0 - pad_y, y1 + pad_y
        picked = []
        for fx in range(max(fx0, int(x0 // fine)), min(fx1, int(x1 // fine)) + 1):
            for fy in range(max(fy0, int(y0 // fine)), min(fy1, int(y1 // fine)) + 1):
                for entry in self.fine.get((fx, fy), ()):
                    if x0 <= entry[3][0] <= x1 and y0 <= entry[3][1] <= y1:
                        picked.append(entry)
        picked.sort(key=lambda e: e[:3])            # the order of the nine cells and of the records in them
        best = None
        for _, _, _, pos, c, r in picked:
            d = _nearest(points, pos)[0]
            if d <= NEAR_M and (best is None or d < best[0]):
                best = (d, c, r)
        return best


def _in_order(keys, values, shift: int) -> tuple:
    """``keys`` (64-bit numbers) and ``values`` as two arrays in the order of the keys,
    equal keys in the order they came. Sorted one slice of the key range at a time
    (``key >> shift``): a country's tens of millions of pairs are never a list of
    Python numbers."""
    parts = defaultdict(lambda: array("I"))
    for i, k in enumerate(keys):
        parts[k >> shift].append(i)
    out_k, out_v = array("q"), array("I")
    for part in sorted(parts):
        order = sorted(parts[part], key=keys.__getitem__)
        out_k.extend(map(keys.__getitem__, order))
        out_v.extend(map(values.__getitem__, order))
    return out_k, out_v


_X = 1 << 32                    # a point or a cell as one number: x * _X + y + _Y
_Y = 1 << 31


class Roads:
    """A country's built roads as destination entry reads them: the two ends and the name
    of each, in arrays (20 bytes a road). ``streets`` gives what ``osm_streets`` gives of
    the roads as a list, ``grid`` what ``_Roads`` does. Poland's 6.3 million roads took
    2.0 GB as ``build_group``'s list, their streets 1.4 GB and their grid 1.5 GB more
    (Dec 16); here they are 0.4 GB together, and the streets are made one name at a time."""

    def __init__(self, roads=()):
        self.ax, self.ay, self.bx, self.by = array("i"), array("i"), array("i"), array("i")
        self.name = array("i")          # each road's name: its place in ``names``, -1 without one
        self.names, self._index = [], {}
        self.record, self._tiles = array("i"), 0        # each road's street record in its tile, numbered over all tiles; -1: not known
        self._grid = self._keyed = None
        self.done = (0, 0)              # ``streets``: (named pieces done, named pieces in all)
        self.extend(roads)

    def extend(self, roads, records=None) -> None:
        """More built roads: (a, b, word, pair, tags) each. ``records``: the record that each of
        them has for its name in the tile's name table, -1 without one (``osm_xac.build``'s
        ``report["records"]``)."""
        ax, ay, bx, by, name, names, index = self.ax, self.ay, self.bx, self.by, self.name, self.names, self._index
        for a, b, word, pair, tags in roads:
            raw = tags.get("name") if tags else None
            if raw:
                i = index.get(raw)
                if i is None:
                    i = index[raw] = len(names)
                    names.append(raw)
            else:
                i = -1
            ax.append(a[0])
            ay.append(a[1])
            bx.append(b[0])
            by.append(b[1])
            name.append(i)
        if records is not None:
            if len(self.record) + len(records) != len(name):
                raise ValueError("%d roads with %d records" % (len(name) - len(self.record), len(records)))
            self.record.extend((self._tiles << 17) + i if i >= 0 else -1 for i in records)
            self._tiles += 1
        self.record.extend(array("i", [-1]) * (len(name) - len(self.record)))
        self._grid = self._keyed = None

    def __len__(self) -> int:
        return len(self.name)

    def forget(self) -> None:
        """Lets go of the tables made from the roads (``grid``, ``streets``); they are
        made again when they are asked for."""
        self._grid = self._keyed = None

    def grid(self) -> "_RoadGrid":
        if self._grid is None:
            self._grid = _RoadGrid(self)
        return self._grid

    def _by_key(self) -> tuple:
        """(the names' keys in the order the roads first have them, {key: its number},
        where each key's roads start in the next, the named roads key after key, the
        ends of the named roads in order, the key of each of those)."""
        if self._keyed is None:
            from .model_osm import normalize_name
            key_of = [normalize_name(n) for n in self.names]
            ax, ay, bx, by = self.ax, self.ay, self.bx, self.by
            ids, keys, counts, which = {}, [], [], array("i")
            for i, n in enumerate(self.name):
                k = -1
                if n >= 0 and (ax[i] != bx[i] or ay[i] != by[i]) and key_of[n]:
                    k = ids.get(key_of[n])
                    if k is None:
                        k = ids[key_of[n]] = len(keys)
                        keys.append(key_of[n])
                        counts.append(0)
                    counts[k] += 1
                which.append(k)
            start = array("I", [0])
            for n in counts:
                start.append(start[-1] + n)
            fill, grouped = list(start[:-1]), array("I", bytes(4 * start[-1]))
            ends, end_keys = array("q"), array("I")
            for i, k in enumerate(which):
                if k >= 0:
                    grouped[fill[k]] = i
                    fill[k] += 1
                    ends.append(ax[i] * _X + ay[i] + _Y)
                    end_keys.append(k)
                    ends.append(bx[i] * _X + by[i] + _Y)
                    end_keys.append(k)
            self._keyed = (keys, ids, start, grouped) + _in_order(ends, end_keys, 40)
        return self._keyed

    def streets(self, addresses):
        """The streets of the roads and ``addresses`` as ``osm_streets`` gives them, in
        its order, one name's streets at a time (an iterator). Where the roads' records are
        known, with "records" (of each segment) and "crosses" {record: the keys that cross
        its segments}."""
        from .model_osm import normalize_name
        keys, ids, start, grouped, ends, end_keys = self._by_key()
        ax, ay, bx, by, name, names = self.ax, self.ay, self.bx, self.by, self.name, self.names
        if not isinstance(addresses, Points):
            addresses = Points(addresses)
        # each name's addresses, in their order
        key_of = [ids.get(normalize_name(n), -1) for n in addresses.names]
        first = array("I", bytes(4 * (len(keys) + 1)))
        for w in addresses.which:
            if key_of[w] >= 0:
                first[key_of[w] + 1] += 1
        for k in range(len(keys)):
            first[k + 1] += first[k]
        fill, theirs = list(first[:-1]), array("I", bytes(4 * first[-1]))
        for j, w in enumerate(addresses.which):
            k = key_of[w]
            if k >= 0:
                theirs[fill[k]] = j
                fill[k] += 1
        del fill
        xs, ys, numbers = addresses.xs, addresses.ys, addresses.numbers
        cell, total = 400, len(ends)
        for k, key in enumerate(keys):
            self.done = (start[k], start[-1])       # not the names: the first few are most of a country
            segs = [((ax[i], ay[i]), (bx[i], by[i]), names[name[i]], self.record[i]) for i in grouped[start[k]:start[k + 1]]]
            parent = {}

            def find(x):
                while parent.setdefault(x, x) != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            grid = defaultdict(list)
            for a, b, *_ in segs:
                parent[find(a)] = find(b)
                for p in (a, b):
                    grid[(p[0] // cell, p[1] // cell)].append(p)
            for (cx, cy), pts in grid.items():
                for gx in (cx - 1, cx, cx + 1):
                    for gy in (cy - 1, cy, cy + 1):
                        for q in grid.get((gx, gy), ()):
                            if find(q) != find(pts[0]) and any(distance_m(p, q) <= JOIN_M for p in pts):
                                parent[find(q)] = find(pts[0])
            groups = defaultdict(list)
            for segment in segs:
                groups[find(segment[0])].append(segment)
            out, where = [], defaultdict(list)
            for members in groups.values():
                nodes = {p for a, b, *_ in members for p in (a, b)}
                texts = Counter(text for _, _, text, _ in members)
                crossed = {}                    # node -> the other names there
                for n in nodes:
                    v = n[0] * _X + n[1] + _Y
                    at, crossed[n] = bisect.bisect_left(ends, v), set()
                    while at < total and ends[at] == v:
                        crossed[n].add(keys[end_keys[at]])
                        at += 1
                    crossed[n].discard(key)
                street = {"name": texts.most_common(1)[0][0], "key": key, "points": sorted(nodes), "nodes": nodes,
                          "segments": [(a, b) for a, b, *_ in members], "numbers": (), "crossing": set().union(*crossed.values())}
                if any(i >= 0 for *_, i in members):
                    street["records"], street["crosses"] = [i for *_, i in members], defaultdict(set)
                    for a, b, _, i in members:
                        street["crosses"][i] |= crossed[a] | crossed[b]
                for p in nodes:
                    where[(p[0] // cell, p[1] // cell)].append((p, len(out)))
                out.append(street)
            for j in theirs[first[k]:first[k + 1]]:
                point = (xs[j], ys[j])
                best = None
                cx, cy = point[0] // cell, point[1] // cell
                for gx in (cx - 1, cx, cx + 1):
                    for gy in (cy - 1, cy, cy + 1):
                        for p, i in where.get((gx, gy), ()):
                            d = distance_m(point, p)
                            if d <= JOIN_M and (best is None or d < best[0]):
                                best = (d, i)
                if best:
                    street = out[best[1]]
                    if not street["numbers"]:
                        street["numbers"] = _Numbers()
                    street["numbers"].append((point, numbers[j]))
            yield from out


class _RoadGrid:
    """``_Roads`` of a ``Roads``: the cells and the roads in them as two arrays in the
    cells' order (12 bytes for a road in a cell), read by bisection."""

    def __init__(self, roads: Roads, cell: int = 128):
        self.cell, self.roads = cell, roads
        cells, which = array("q"), array("I")
        for i, (x0, y0, x1, y1) in enumerate(zip(roads.ax, roads.ay, roads.bx, roads.by)):
            for gx in range(min(x0, x1) // cell, max(x0, x1) // cell + 1):
                for gy in range(min(y0, y1) // cell, max(y0, y1) // cell + 1):
                    cells.append(gx * _X + gy + _Y)
                    which.append(i)
        self.cells, self.which = _in_order(cells, which, 32)

    def near(self, p, metres: float) -> bool:
        reach = int(metres // self.cell) + 1
        cx, cy = p[0] // self.cell, p[1] // self.cell
        r, cells, segments = self.roads, self.cells, []
        for gx in range(cx - reach, cx + reach + 1):
            lo = bisect.bisect_left(cells, gx * _X + cy - reach + _Y)
            hi = bisect.bisect_right(cells, gx * _X + cy + reach + _Y, lo)
            for i in self.which[lo:hi]:
                segments.append(((r.ax[i], r.ay[i]), (r.bx[i], r.by[i])))
        return bool(segments) and _nearest_on(segments, p)[0] <= metres


def update_streets(lit, first: int, last: int, roads: list, addresses: list, incoming: dict,
                   report: Optional[dict] = None, places: list = (), budgets: Optional[dict] = None,
                   spread: bool = True, tell=None, keep: Optional[dict] = None, new_streets: bool = True) -> dict:
    """New bytes of every block that changes when the streets of ``roads`` (built roads:
    ``osm_xac.build_group``'s ``report[tile]["roads"]``) and the house numbers of
    ``addresses`` (``osm_house_numbers.address_points``) are brought into the country in
    blocks ``first`` … ``last``. ``incoming``: ``lit_country.incoming_index``.
    ``places``: addresses of villages without street names
    (``osm_house_numbers.place_points``); each number goes to the nearest street record
    named like its place, within ``PLACE_M`` (the disc's street for such a village).
    ``budgets``, ``spread``: see ``Session``. ``tell``: called now and then with (street
    pieces done, of all), for progress. ``keep``: a dict that gets, as "before", what
    ``check_update`` needs of the original (``_Kept``), unless it has one.
    ``new_streets``: whether streets that the data lacks are added (``lit_places.enter``,
    which knows the settlement of each house, adds them where it follows).

    The country's session lives in ``_streets_in_session`` and is gone when the blocks
    are written: the blocks outside the country are then decoded in the room it leaves
    (Germany's update stood at 10.4 GB with its blocks written and rose to 11.1 over
    the 1,700 blocks outside, the peak of the whole build, Dec 19)."""
    import gc
    report = report if report is not None else {}
    count = Counter()
    blocks, remap, total, short, moved = _streets_in_session(lit, first, last, roads, addresses, incoming, count,
                                                             places, budgets, spread, tell, keep, new_streets)
    gc.collect()                        # a session's lists and its communes point at each other
    sources = set()
    for b in remap:
        sources |= set(incoming.get(b, ()))
    outside = patch_outside(lit, remap, {b for b in sources if not first <= b <= last})
    count["blocks_changed"], count["blocks_outside_changed"] = len(blocks), len(outside)
    count["country_bytes"] = total
    if short:
        count["short_of_room_bytes"] = short
    count["largest_block"] = max(len(d) for d in blocks.values()) if blocks else 0
    if moved:                           # full blocks handed records to their neighbours
        count["records_in_another_block"] = moved["records"]
        count["blocks_relieved"] = moved["blocks_relieved"]
        count["token_codes_freed"] = moved["token_codes_freed"]
    blocks.update(outside)
    report.update(count)
    report["renumbered"] = remap
    return blocks


def _streets_in_session(lit, first: int, last: int, roads, addresses, incoming: dict, count: Counter, places,
                        budgets: Optional[dict], spread: bool, tell, keep: Optional[dict],
                        new_streets: bool = True) -> tuple:
    """``update_streets`` in the country's session, up to its blocks: ({block: bytes} of
    the country's blocks that changed, ``Session.finish``'s map of the entries, the
    country's bytes now, the bytes refused for want of room, what spreading did).
    ``count`` gets the counts."""
    from .model_osm import normalize_name
    from .street_names import disc_text
    s = Session(lit, first, last, budgets, spread)
    all_communes = communes(s)
    choose_collation(s, all_communes)
    if keep is not None and "before" not in keep:
        keep["before"] = _Kept(lit, first, last, _Before(s, found=all_communes))
    # the lists in collation order: a crossing is put in its place by its name's key, which
    # is the list's order only there (Belgium and the Netherlands have lists out of order)
    s.ordered = {id(c) for c in all_communes
                 if [s.key(n[0]) for n in c.names] == sorted(s.key(n[0]) for n in c.names)}
    by_key = defaultdict(list)          # normalized name -> [(commune, name entry index, record, native position)]
    grid = _RecordGrid()                # all street records by place
    for c in all_communes:
        for i, (text, page, item, records) in enumerate(c.names):
            for r in records:
                pos = s.native(r, r.get(34))
                by_key[normalize_name(text)].append((c, i, r, pos))
                grid.add(pos, c, r)
    count["communes"], count["lists_not_usable"] = len(all_communes), sum(1 for c in all_communes if not c.usable)
    count["street_names"] = sum(len(c.names) for c in all_communes)
    if not isinstance(roads, Roads):
        roads = Roads(roads)
    count["osm_streets"] = 0
    all_roads = roads.grid()

    # a commune's names as the loop below asks for them, made once and kept with the list
    # (made again for every new street they took hours on Poland, Dec 16)
    names_of = {}                       # id(commune) -> (texts, normalized names, collation keys)

    def names(c) -> tuple:
        got = names_of.get(id(c))
        if got is None:
            got = names_of[id(c)] = ({n[0] for n in c.names}, {normalize_name(n[0]) for n in c.names},
                                     [s.key(n[0]) for n in c.names])
        return got
    new_item = {}                       # (id(commune), key) -> _To of the new name
    tails = {}                          # id(commune) -> a new record behind the last of its data
    numbered = set()                    # ids of the records that got house numbers
    added = []                          # (the street as ``_NewStreet``, commune, name ref, record)
    named = (None, None)                # (a name's key, its records as ``_NameGrid``)
    for st in roads.streets(addresses):
        count["osm_streets"] += 1
        if tell is not None and count["osm_streets"] % 2000 == 0:
            tell(roads.done)
        if st["key"] != named[0]:       # the streets come one name at a time
            named = (st["key"], _NameGrid(by_key.get(st["key"], [])))
        near = [(d, c, i, r, pos) for c, i, r, pos in named[1].near(st["segments"])
                for d in [_nearest_on(st["segments"], pos)[0]] if d <= MATCH_M]
        if near:
            count["matched"] += 1
            for d, c, i, r, pos in near:
                if d > KEEP_M and not all_roads.near(pos, KEEP_M):
                    spot = s.stored(s.where[id(r)], _nearest_on(st["segments"], pos)[1])
                    if spot is not None:
                        for f in r.fields:
                            if f.id == 34:
                                f.value = spot
                        s.touch(r)
                        count["positions_moved"] += 1
            # house numbers the records lack, each to the record nearest to it
            have = {id(r): _numbers(r) for _, _, _, r, _ in near}
            known = set().union(*[v for v in have.values() if v])
            extra = defaultdict(set)
            for point, number in st["numbers"]:
                if number in known or number >= 1 << 20:
                    continue
                d, c, i, r, pos = min(near, key=lambda n: distance_m(n[4], point))
                if have[id(r)] is None:
                    count["numbers_not_added"] += 1
                else:
                    extra[id(r)].add(number)
            for d, c, i, r, pos in near:
                more = extra.get(id(r))
                if not more or id(r) in numbered:
                    continue
                if not s.room(s.where[id(r)], 2 * len(more) + 4):
                    count["numbers_not_added"] += len(more)
                    continue
                hs = s.shared(house_struct(have[id(r)] | more))
                r.fields = [f for f in r.fields if not (f.id == 52 and f.sub == 10)] + [Field(52, 10, hs)]
                s.touch(r, 2 * len(more) + 4)
                count["numbers_added"] += len(more)
                count["records_with_new_numbers"] += 1
                numbered.add(id(r))
            continue

        # a street the data lacks
        if not new_streets:
            count["new_left_to_the_settlements"] += 1
            continue
        centre = (sum(p[0] for p in st["points"]) / len(st["points"]), sum(p[1] for p in st["points"]) / len(st["points"]))
        anchor = _nearest(st["points"], centre)[1]
        best = grid.nearest(st["points"], anchor)
        text = disc_text(st["name"])
        plain = text.replace(",", " ").split()
        if best is None:
            count["new_far_from_any_street"] += 1
            continue
        if not plain or all(w in _TYPE_WORDS for w in plain) or any(w in text for w in ("PARKING", "ENTREE", "SORTIE")):
            count["new_not_an_address"] += 1
            continue
        _, c, neighbour = best
        if not c.usable:
            count["new_list_not_usable"] += 1
            continue
        texts, normalized, keys = names(c)
        if text in texts or st["key"] in normalized:
            count["new_same_name_elsewhere_in_commune"] += 1
            continue
        # the street record: before the record of the next name in the list
        at = bisect.bisect_right(keys, s.key(text))
        spot_record = None
        for text2, page2, item2, records2 in c.names[at:]:
            if not s.inside(item2[-1].value):
                continue
            target, sub = s.hit(item2[-1].value)
            if sub is None and target.type in (STREET, GROUP) and id(target) not in s.group_members:
                spot_record = target
                break
        after = 0
        if spot_record is None:         # the last name of the list: after the record of a name before it
            for text2, page2, item2, records2 in reversed(c.names[:at]):
                if not s.inside(item2[-1].value):
                    continue
                target, sub = s.hit(item2[-1].value)
                if sub is None and target.type == STREET and id(target) not in s.group_members:
                    spot_record, after = target, 1
                    break
        if spot_record is None:
            count["new_no_place_for_record"] += 1
            continue
        block = s.where[id(spot_record)]
        position = s.stored(block, anchor)
        numbers = {n for _, n in st["numbers"] if n < 1 << 20}
        hs = s.shared(house_struct(numbers)) if numbers else None
        need = 10 + (2 * len(numbers) + 4 if hs else 0)
        if position is None:
            count["new_outside_the_block_area"] += 1
            continue
        if not s.room(block, need):
            count["new_no_room"] += 1
            continue
        record = Record(STREET, [Field(34, 0, position), Field(85, 0, 0)] + ([Field(52, 10, hs)] if hs else []), [])
        why = []
        name_page = c.streets.insert(text, lambda page: (_encode(s, page, text, why), _To(record)))
        if name_page is None:
            count["new_name_not_writable" if why else "new_no_room"] += 1
            continue
        recs = s.blocks[block].records
        s.insert_record(block, next(i for i, r in enumerate(recs) if r is spot_record) + after, record, need)
        if after and tails.get(id(c), s.hit(c.record.get(522))[0]) is spot_record:
            tails[id(c)] = record
        c.names.insert(at, (text, name_page[0], name_page[1], [record]))
        texts.add(text)
        normalized.add(normalize_name(text))
        keys.insert(at, s.key(text))
        new_item[(id(c), st["key"])] = name_ref = _To(*name_page)
        added.append((_NewStreet(st), c, name_ref, record))
        count["added"] += 1
        count["added_with_numbers"] += 1 if hs else 0
        _widen(s, c.record, anchor)
        # the localities the neighbouring street belongs to
        for li in c.sets_of.get(id(neighbour), ()):
            loc, lst = c.localities[li]
            if lst.insert(text, lambda page: (_To(*name_page), _To(record))) is None:
                count["locality_set_full"] += 1
            else:
                count["added_to_locality"] += 1
                _widen(s, loc, anchor)

    # addresses of villages without street names: on the record named like the village
    extra = defaultdict(set)
    for point, place, number in places:
        if number >= 1 << 20:
            continue
        near = [(distance_m(pos, point), r) for c, i, r, pos in by_key.get(normalize_name(place), ())]
        near = [n for n in near if n[0] <= PLACE_M]
        if not near:
            count["place_numbers_without_record"] += 1
            continue
        extra[id(min(near, key=lambda n: n[0])[1])].add(number)
    records_by_id = {id(r): r for keyed in by_key.values() for _, _, r, _ in keyed}
    for rid, more in extra.items():
        r = records_by_id[rid]
        have = _numbers(r)
        if have is None:
            count["numbers_not_added"] += len(more)
            continue
        more = more - have
        if not more:
            continue
        if not s.room(s.where[rid], 2 * len(more) + 4):
            count["numbers_not_added"] += len(more)
            continue
        hs = s.shared(house_struct(have | more))
        r.fields = [f for f in r.fields if not (f.id == 52 and f.sub == 10)] + [Field(52, 10, hs)]
        s.touch(r, 2 * len(more) + 4)
        count["place_numbers_added"] += len(more)
        count["place_records_with_new_numbers"] += 1

    # crossings of the new streets, both ways
    named_of = {}                       # id(commune) -> {normalized name: [its names with records]}

    def named(c) -> dict:               # the lists stay as they are from here on
        got = named_of.get(id(c))
        if got is None:
            got = named_of[id(c)] = defaultdict(list)
            for n in c.names:
                if n[3]:
                    got[normalize_name(n[0])].append(n)
        return got
    record_of = {id(ref): r for _, _, ref, r in added}      # a new name's record (not a search of
    for st, c, name_ref, record in added:                   # ``added`` for every crossing: hours on Poland)
        points = None
        for key in st.crossing:
            other = new_item.get((id(c), key))
            other_record = None
            if other is not None:
                other_record = record_of[id(other)]
            else:
                hits = named(c).get(key, ())
                if len(hits) == 1:
                    other = _To(hits[0][1], hits[0][2])
                    points = points if points is not None else st.points()
                    other_record = min(hits[0][3], key=lambda r: _nearest(points, s.native(r, r.get(34)))[0])
            if other is None:
                continue
            if _add_crossing(s, record, other):
                count["crossings"] += 1
            if other_record is not None:
                _add_crossing(s, other_record, name_ref)

    # lists that changed: letter indexes, and the towns' "last name" references
    for c in all_communes:
        for owner, lst in [(c.record, c.streets)] + [x for x in c.localities if x[1] is not None]:
            if not lst.changed:
                continue
            if lst.indexes:
                lst.write_indexes()
            last_page = lst.pages[-1]
            last_name = _To(last_page, last_page.items[-1])
            same = owner.get(42, 7) == owner.get(43, 7)
            for f in owner.fields:
                if f.id == 43 and f.sub == 7 or (same and f.id == 42 and f.sub == 7):
                    f.value = last_name
    # the last entry of a commune's data (field 522 of the commune and of its localities):
    # a new street behind the last one, or a new crossing of the last one
    for c in all_communes:
        end = s.hit(c.record.get(522))
        r = tails.get(id(c), end[0])
        last = (r, r.items[-1] if r.items else None)
        if last[0] is not end[0] or last[1] is not end[1]:
            for town in [c.record] + [loc for loc, _ in c.localities]:
                for f in town.fields:
                    if f.id == 522:
                        f.value = _To(*last)
            count["ends_moved"] += 1
    # what only the search for the streets' records needed goes before the blocks are
    # written (the records by name and by place, the roads by place, the communes' names
    # as sets: Germany's update grew by 2.5 GB between its blocks decoded and here)
    by_key = grid = all_roads = records_by_id = names_of = named_of = new_item = added = record_of = named = None
    roads.forget()
    blocks, remap = s.finish()
    return blocks, remap, s.total, s.short, Counter(s.moved)


def _add_crossing(s: Session, record, name_ref) -> bool:
    """List the street named by ``name_ref`` as a crossing of ``record``, at its place: a
    record's crossings are in the order of the street list."""
    if any(len(it) != 1 or it[0].id != 86 or not s.inside(it[0].value) for it in record.items) \
            or not s.room(s.where[id(record)], 3):
        return False
    target = s.hit(name_ref)
    if any(s.hit(it[0].value) == target for it in record.items):
        return False
    # the crossings of a record are names of one list (a record that two communes' names
    # lead to keeps to the list of its first crossing)
    if any(s.list_of.get(id(s.hit(it[0].value)[0])) != s.list_of.get(id(target[0])) for it in record.items):
        return False
    if s.list_of.get(id(target[0])) not in getattr(s, "ordered", ()):
        return False
    key = s.key(s.name_text(*target))
    at = sum(1 for it in record.items if s.key(s.name_text(*s.hit(it[0].value))) <= key)
    record.items.insert(at, [Field(86, 0, name_ref)])
    s.touch(record, 3)
    return True


def _widen(s: Session, town, point) -> None:
    """A town's box (fields 62 and 61) reaches a new street of the town."""
    spot = s.stored(s.where[id(town)], point)
    low, high = town.get(62), town.get(61)
    if spot is None or low is None or high is None:
        return
    for f in town.fields:
        if f.id == 62:
            f.value = (min(low[0], spot[0]), min(low[1], spot[1]))
        elif f.id == 61:
            f.value = (max(high[0], spot[0]), max(high[1], spot[1]))


def _encode(s: Session, page, text: str, why: Optional[list] = None) -> Optional[bytes]:
    b = s.where[id(page)]
    block = s.blocks[b]
    raw = encode_text(block.tokens, text)
    if block.text(raw) != text and s.spread:
        # a character of the name is a token code of the block: the token gets another code
        try:
            plain = set(text.encode("latin-1"))
        except UnicodeEncodeError:
            plain = set()
        for c in sorted(plain):
            if c in block.tokens.codes:
                grow = s._free(b, c, plain)
                s.grown[b] += grow
                s.total += grow
        raw = encode_text(block.tokens, text)
    if block.text(raw) == text:
        return raw
    if why is not None:
        why.append(text)
    return None


def _base(lit):
    """The LIT a ``Patched`` view starts from."""
    while isinstance(lit, Patched):
        lit = lit.lit
    return lit


def country_blocks(lit, name: str) -> tuple:
    """(first, last) block of the country called ``name`` in the LIT's English list, or
    with the NAVTEQ code ``name`` (two letters, the start of its XAC tile codes: ``CZ``,
    ``LU``; the country table of ``subset_lit.country_blocks``).

    A country ends where the next one starts, or where the POI part starts (its category
    directory follows the last country). The starts of the LIT a ``Patched`` view starts
    from count too, so that the blocks a moved country left (``lit_move``) end the run of
    the country before them. A country moved to the end of the file runs up to the next
    moved one, or to the last block."""
    from .lit_records import iter_names
    from .subset_lit import country_blocks as by_code
    root = lit.decode_block(0).records[0]
    english = next(it for it in root.items if bytes(next(f.value for f in it if f.id == 55)) == b"eng")
    starts = {}
    for text, target, _, _, _ in iter_names(lit, next(f.value for f in english if f.id == 60), {}):
        starts[target.block] = text
    if len(name) == 2:
        first = by_code(lit)[name]
        if first not in starts:
            raise LitError("country %s starts at block %d, which no country name leads to" % (name, first))
    else:
        first = next(b for b in sorted(starts) if starts[b] == name)
    directory = root.get(74).block       # the POI category directory follows the last country
    if first > directory:
        later = [b for b in starts if b > first]
        return first, (min(later) if later else len(lit.blocks())) - 1
    base = _base(lit)
    bounds = set(starts) | (set(by_code(base).values()) if base is not lit else set())
    later = [b for b in bounds if first < b < directory]
    return first, (min(later) if later else directory) - 1


def lit_for_tiles(lit, country: str, report: dict, osm, incoming: dict, points: Optional[tuple] = None,
                  move: bool = True, tell=None, settled: Optional[tuple] = None) -> dict:
    """New LIT blocks for ``country`` (its name in the English country list, or its code) from the
    roads of a ``build_group`` report and the address points of ``osm``; the result is
    read back and compared (``check_update``). ``report["entry"]`` gets the counts.
    ``points``: (addresses, places) as ``entry_points`` gives them, instead of ``osm``.

    A country whose blocks are too few for what it gets (Albania, Bosnia, Serbia and
    Montenegro, North Macedonia: docs/LIT.md) moves to new blocks at the end of the file
    (``lit_move``, unless ``move`` is false) and is updated there; the new blocks are in
    the result, and ``incoming`` is brought up to the new numbering in place. ``tell``:
    called now and then with (named road pieces done, of all, the pass: 0, and 1 or more
    for a country that is entered again in the blocks it moved to), for progress.
    ``settled``: the country's settlements and what its addresses say of them
    (``lit_places.read``); those the data lacks, the new streets of all and the house
    numbers are entered by ``lit_places.enter`` (its counts in ``report["entry"]["places"]``),
    and the update only moves the records that are off their road."""
    from .latin import style_for
    with style_for(country if len(country) == 2 else ""):         # Cyrillic as the country writes it
        return _lit_for_tiles(lit, country, report, osm, incoming, points, move, tell, settled)


def _lit_for_tiles(lit, country: str, report: dict, osm, incoming: dict, points, move: bool, tell=None,
                   settled: Optional[tuple] = None) -> dict:
    from .memory import apart
    first, last = country_blocks(lit, country)
    addresses, places = points if points is not None else entry_points(osm)
    roads = Roads()                     # a tile's list after another (``gdb_country.built_roads``)
    for v in report.values():
        if isinstance(v, dict) and "roads" in v:
            roads.extend(v["roads"], v.get("records"))

    passes = []
    # Where the settlements are known, ``lit_places.enter`` enters the streets and the numbers, by
    # the settlement that each address names. Here a new street joins the commune and the locality
    # of the nearest street record: 3,000 of Lithuania's were then in two communes, once in the
    # neighbour's (V19: 486)
    alone = settled is None

    def update(L, first: int, last: int, incoming: dict) -> tuple:
        # a block that comes out larger than the file's largest is done again with a lower
        # budget, so that additions to it stop earlier (they are counted as not added)
        budgets = {}
        for keep in passes:             # an earlier pass's original is not the one the check reads
            if "before" in keep:
                keep.pop("before").close()
        keep = {}                       # "before": what the check needs of this pass's original
        passes.append(keep)             # a country that needs more blocks is entered again where it moved
        say = None if tell is None else lambda done, n=len(passes) - 1: tell((done[0], done[1], n))
        def once(say=None) -> tuple:
            """(the blocks, the counts), or (None, the block too large with its size and the
            limit); and the file of what the check needs of the original, if this made it."""
            stats, mine = {}, dict(keep)
            try:
                out = update_streets(L, first, last, roads, addresses if alone else Points(), incoming, stats,
                                     places=places if alone else (), budgets=budgets, tell=say, keep=mine,
                                     new_streets=alone), stats
            except BlockTooLarge as e:      # as a value: the exception does not come across whole
                out = None, (e.block, e.size, e.limit)
            made = mine.get("before") if "before" not in keep else None
            return out + (made.handed_over() if made is not None else None,)

        for attempt in range(8):
            # in a process of its own (``APART``): the update's session is the largest thing
            # of a country's build, and the check's session then starts in a process that
            # never held it (in one process the check of Germany rose to 10.7 GB again
            # after the update's 11: a freed session leaves its pages behind, Dec 17)
            if not APART:
                blocks, stats, path = once(say)
            elif say is None:
                blocks, stats, path = apart(once)
            else:
                blocks, stats, path = apart(once, say)
            if path is not None:
                keep["before"] = _Kept(L, first, last, path=path)
            if blocks is not None:
                break
            block, size, limit = stats
            budgets[block] = budgets.get(block, limit) - (size - limit) - 256
        else:
            raise LitError("blocks too large after %d attempts: %s" % (attempt + 1, sorted(budgets)))
        stats["blocks_held_back"] = dict(budgets)
        return blocks, stats

    blocks, stats = update(lit, first, last, incoming)
    if move and stats.get("short_of_room_bytes"):
        from .lit_move import move_country
        moved, blocks, (first, last), stats, now = move_country(lit, first, last, update, incoming, stats)
        incoming.clear()
        incoming.update(now)
        stats["check"] = check_update(Patched(lit, moved), first, last, blocks, stats["renumbered"],
                                      passes[-1].get("before"))
        blocks = {**moved, **blocks}
    else:
        stats["check"] = check_update(lit, first, last, blocks, stats["renumbered"], passes[-1].get("before"))
    for keep in passes:
        if "before" in keep:
            keep.pop("before").close()
    if settled is not None:
        from .lit_places import FAST, enter
        ordinary = Roads()              # a place stands on a road that people live on
        for v in report.values():
            if isinstance(v, dict) and "roads" in v:
                ordinary.extend(r for r in v["roads"] if not (r[4] and r[4].get("highway") in FAST))
        blocks, _, stats["places"] = enter(lit, first, last, settled, incoming, (roads, ordinary), blocks)
    report["entry"] = stats
    return blocks


class Points:
    """Address points, [((x, y) native, name, number)], kept in arrays: 16 bytes each,
    where a list of tuples takes about 230 (Germany's 20.8 million addresses: 0.33 GB in
    place of 4.7). Iterating gives the tuples in the order they were added."""

    def __init__(self, items=()):
        self.xs, self.ys, self.numbers, self.which = array("i"), array("i"), array("i"), array("I")
        self.names, self._index = [], {}
        for point, name, number in items:
            self.add(point, name, number)

    def add(self, point: tuple, name: str, number: int) -> None:
        i = self._index.get(name)
        if i is None:
            i = self._index[name] = len(self.names)
            self.names.append(name)
        self.xs.append(point[0])
        self.ys.append(point[1])
        self.numbers.append(number)
        self.which.append(i)

    def __len__(self) -> int:
        return len(self.xs)

    def __iter__(self):
        names = self.names
        for x, y, n, i in zip(self.xs, self.ys, self.numbers, self.which):
            yield (x, y), names[i], n

    def __eq__(self, other) -> bool:
        return list(self) == list(other)

    def __getstate__(self):
        return self.xs, self.ys, self.numbers, self.which, self.names

    def __setstate__(self, state) -> None:
        self.xs, self.ys, self.numbers, self.which, self.names = state
        self._index = {name: i for i, name in enumerate(self.names)}


class _Numbers:
    """A street's house numbers, [((x, y), number)], in one array."""
    __slots__ = ("flat",)

    def __init__(self):
        self.flat = array("i")

    def append(self, item: tuple) -> None:
        (x, y), number = item
        self.flat.extend((x, y, number))

    def __len__(self) -> int:
        return len(self.flat) // 3

    def __iter__(self):
        flat = self.flat
        for i in range(0, len(flat), 3):
            yield (flat[i], flat[i + 1]), flat[i + 2]


def entry_points(osm) -> tuple:
    """(addresses, places) of an extract, what ``lit_for_tiles`` reads of it: the address
    points with a street, and the addresses with a place and no street."""
    from .osm_house_numbers import _raw_addresses
    return entry_points_of(_raw_addresses(osm))


def entry_points_of(raw) -> tuple:
    """``entry_points`` from the extract's addresses themselves: ((lon, lat), tags) of
    each node and way with a house number, nodes first (``osm_house_numbers._raw_addresses``,
    or the file ``osm_cut.cut`` writes of them). Both as ``Points``."""
    from .model import native
    from .osm_house_numbers import house_numbers
    addresses, places = Points(), Points()
    for (lon, lat), tags in raw:
        point = native(lon, lat)
        street = tags.get("addr:street")
        if street:
            for n in house_numbers(tags):
                addresses.add(point, street, n)
        elif "addr:street" not in tags and tags.get("addr:place"):
            for n in house_numbers(tags):
                places.add(point, tags["addr:place"], n)
    return addresses, places


# -- checking a result ----------------------------------------------------------------------

class Patched:
    """A LIT with some blocks replaced, for reading a result back before it is written."""

    def __init__(self, lit, new_blocks: dict):
        self.lit, self.new = lit, new_blocks
        self.header = lit.header

    def schema(self):
        return self.lit.schema()

    def block(self, index: int) -> bytes:
        return self.new.get(index) or self.lit.block(index)

    def blocks(self) -> list:
        base = [(off, len(self.new[i]) if i in self.new else size) for i, (off, size) in enumerate(self.lit.blocks())]
        added = sorted(i for i in self.new if i >= len(base))
        if added and added[-1] != len(base) + len(added) - 1:
            raise LitError("new blocks %d-%d do not follow the last block %d" % (added[0], added[-1], len(base) - 1))
        return base + [(0, len(self.new[i])) for i in added]

    def decode_block(self, index: int):
        return decode_block(self.schema(), self.new[index], index) if index in self.new else self.lit.decode_block(index)

    def resolve(self, ref, cache: Optional[dict] = None):
        from .lit import LitFile
        return LitFile.resolve(self, ref, cache)        # through this view's blocks

    def __getattr__(self, name):        # the rest (country tables, names) as the LIT has it
        return getattr(self.lit, name)


def same_content(lit, first: int, last: int, new_blocks: dict, remap: dict) -> dict:
    """For a result that only moved records (no street added, no number): every old record
    is the same record at its new place. Its numbers and bytes are equal, its names read
    the same, each reference leads to what it led to, and each position is the old one on
    the new block's grid (off by less than one step; a box holds its old box). Raises
    ``LitError`` on a difference; returns counts."""
    after_lit = Patched(lit, new_blocks)
    old, new = Session(lit, first, last), Session(after_lit, first, last)
    count = Counter()

    def same(a: Struct, A, b: Struct, B, where: str):
        if a.type != b.type or len(a.items) != len(b.items):
            raise LitError("%s: another record" % where)
        for x, y in zip([a.fields] + a.items, [b.fields] + b.items):
            if [(f.id, f.sub) for f in x] != [(f.id, f.sub) for f in y]:
                raise LitError("%s: other fields" % where)
            for f, g in zip(x, y):
                v, w = f.value, g.value
                if isinstance(v, Struct):
                    same(v, A, w, B, where)
                elif isinstance(v, Ref):
                    want = Ref(*now_at(remap, v.block, v.entry)) if v and old.inside(v) else v
                    if w != want:
                        raise LitError("%s: reference %s became %s, not %s" % (where, v, w, want))
                    count["references"] += 1
                elif isinstance(v, tuple):
                    p, q, step = A.native(v), B.native(w), 1 << B.shift
                    ok = (q[0] <= p[0] and q[1] <= p[1]) if f.id == 62 else (q[0] >= p[0] and q[1] >= p[1]) if f.id == 61 else True
                    if not ok or abs(p[0] - q[0]) >= step or abs(p[1] - q[1]) >= step:
                        raise LitError("%s: position %s became %s" % (where, p, q))
                    count["positions"] += 1
                    count["positions_off_grid"] += p != q
                elif a.type == PAGE and f.id in (53, 59):
                    pass                    # compared as names below
                elif v != w:
                    raise LitError("%s: field %d is %r, was %r" % (where, f.id, w, v))

    for (b, e), (record, item) in old.old.items():
        if item is not None:
            continue
        at = now_at(remap, b, e)
        hit = new.old.get(at)
        if hit is None or hit[1] is not None:
            raise LitError("record %d:%d is gone" % (b, e))
        same(record, old.blocks[b], hit[0], new.blocks[at[0]], "record %d:%d" % (b, e))
        if record.type == PAGE:
            if old.blocks[b].names(record) != new.blocks[at[0]].names(hit[0]):
                raise LitError("record %d:%d: other names" % (b, e))
            count["names"] += len(record.items)
        count["records"] += 1
        count["records_in_another_block"] += at[0] != b
    if sum(len(b.records) for b in old.blocks.values()) != sum(len(b.records) for b in new.blocks.values()):
        raise LitError("the number of records changed")
    records = [k for k in old.old if old.old[k][1] is None and old.old[k][0].type != END]
    order = [id(old.old[k][0]) for k in sorted(records)]
    after = {now_at(remap, *k): id(old.old[k][0]) for k in records}
    if [after[k] for k in sorted(after)] != order:
        raise LitError("the records are in another order")
    return dict(count)


class _Before:
    """What ``check_update`` compares a result with, taken from a session of the original
    and kept in arrays: its entries (what each is), its communes' lists (were they in
    order) and its street records (house numbers, crossings). The original and the
    result are then never decoded together: a session of Germany's blocks takes about
    10 GB, of France's 14 (Dec 16).

    ``remap`` may come later (``place``), and ``found`` may be the session's communes
    where they are known: so ``update_streets`` takes it from its own session before it
    changes anything (``_Kept``), and the original is not decoded a second time for it.
    The session is left as it was (its collation, its cache of raw names)."""

    def __init__(self, old: Session, remap: Optional[dict] = None, found: Optional[list] = None):
        key_was, raws_were = old.key, set(old.raws)
        # the entries in their order: (block, entry), the record's type, and what it is:
        # -2 a record, -1 an item, else an item of a name page: its text's place in
        # ``names``, which holds a mark of each text (``_name_mark``; the texts themselves,
        # with the pages' raw names read for them and a table of every record's place,
        # were 1.9 GB beside Germany's session, Dec 18)
        self.block, self.entry, self.kind, self.what, self.names = array("I"), array("I"), array("i"), array("i"), array("Q")
        page, marks = None, {}              # the name page whose items are being read: {id(item): its mark}
        # the street records: (block, entry), their house numbers (``numbered`` 0: in a form
        # not rewritten) and the names they cross: (block, entry) of each crossing item
        self.street_block, self.street_entry, self.numbered = array("I"), array("I"), array("b")
        self.numbers_from, self.numbers = array("I", [0]), array("i")
        self.crossings_from, self.crossing_block, self.crossing_entry = array("I", [0]), array("i"), array("i")
        for (b, e), (record, item) in old.old.items():
            self.block.append(b)
            self.entry.append(e)
            self.kind.append(record.type)
            if item is None:
                self.what.append(-2)
            elif record.type == PAGE:
                if record is not page:
                    known = id(record) in old.raws
                    text = old.blocks[old.where[id(record)]].text
                    page, marks = record, {id(it): _name_mark(text(raw))
                                           for it, raw in zip(record.items, old.page_raws(record))}
                    if not known:
                        del old.raws[id(record)]
                self.what.append(len(self.names))
                self.names.append(marks[id(item)])
            else:
                self.what.append(-1)
            if record.type == STREET and item is None:
                self.street_block.append(b)
                self.street_entry.append(e)
                had = _numbers(record)
                self.numbered.append(had is not None)
                self.numbers.extend(sorted(had or ()))
                self.numbers_from.append(len(self.numbers))
                for it in record.items:
                    if it[0].id == 86:
                        self.crossing_block.append(it[0].value.block)
                        self.crossing_entry.append(it[0].value.entry)
                self.crossings_from.append(len(self.crossing_block))
        found = {id(c.record): c for c in (communes(old) if found is None else found)}
        self.key = key = choose_collation(old, list(found.values()))
        self.communes = len(found)
        # was each commune's list in order: by where its record is, and (``place``) by
        # where it is after the update
        at = {i: _decoded_at(old, c.record) for i, c in found.items()}
        self.fine_at = [(at[i], _in_order_by(key, c)) for i, c in found.items() if at[i] is not None]
        self.was_fine = None
        # names that lead to no street record in the original too (``_bare_names``)
        self.bare_at, self.bare = _bare_names(old, list(found.values())), None
        if remap is not None:
            self.place(remap)
        old.key = key_was
        for k in [k for k in old.raws if k not in raws_were]:
            del old.raws[k]

    def place(self, remap: dict) -> None:
        self.was_fine = {now_at(remap, *at): fine for at, fine in self.fine_at}
        self.bare = {now_at(remap, *at) for at in self.bare_at}

    def upto(self, last: int) -> bool:
        """Leave out the blocks after ``last`` (a country that moved gives its empty last
        blocks back, ``lit_move.trim``). False, and nothing done, if those blocks hold
        more than their end markers."""
        keep = len(self.block)
        while keep and self.block[keep - 1] > last:
            keep -= 1
        if (any(self.kind[i] != END or self.what[i] != -2 for i in range(keep, len(self.block)))
                or any(b > last for b in self.block[:keep]) or any(b > last for b in self.street_block)
                or any(at[0] > last for at, _ in self.fine_at) or any(at[0] > last for at in self.bare_at)):
            return False
        for a in (self.block, self.entry, self.kind, self.what):
            del a[keep:]
        return True

    def __len__(self) -> int:
        return len(self.block)

    def sig(self, i: int) -> tuple:
        """(type, is it a record, the mark of its text for a name) of entry ``i``."""
        what = self.what[i]
        return self.kind[i], what == -2, self.names[what] if what >= 0 else None

    def streets(self):
        """(block, entry, house numbers or None, [(block, entry) of the crossings])."""
        for i in range(len(self.street_block)):
            a, z = self.crossings_from[i], self.crossings_from[i + 1]
            yield (self.street_block[i], self.street_entry[i],
                   set(self.numbers[self.numbers_from[i]:self.numbers_from[i + 1]]) if self.numbered[i] else None,
                   list(zip(self.crossing_block[a:z], self.crossing_entry[a:z])))


def _name_mark(text: str) -> int:
    """64 bits that stand for a name where ``check_update`` asks whether an entry still
    reads the same (the same in every process, unlike ``hash``)."""
    import hashlib
    return int.from_bytes(hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=8).digest(), "big")


def _decoded_at(s: Session, record) -> Optional[tuple]:
    """(block, entry) of a record of a session that has not changed since it was decoded;
    None for a record that is not one of its entries. (A table of every record's place
    for the few communes asked about was 1 GB of Germany's check, Dec 18.)"""
    block = s.where.get(id(record))
    hit = s.old.get((block, record.entry)) if block is not None else None
    return (block, record.entry) if hit is not None and hit[0] is record and hit[1] is None else None


def _in_order_by(key, c) -> bool:
    """Is a commune's street list usable and in the order of ``key``?"""
    keys = [key(n[0]) for n in c.names]
    return c.usable and keys == sorted(keys)


class _Kept:
    """The ``_Before`` of an update's own session, taken before the update changed
    anything and kept in a temporary file until the check (not in memory: the update's
    session is the largest thing of a country's build). Decoding a country's blocks is
    a third of its destination entry's time, and the check decoded the original once
    more only for this (Germany: 17 minutes of a session of 8 GB, Dec 17). The file has
    a name, so that the process of the update can hand it to the one of the check
    (``handed_over``, ``path``)."""

    def __init__(self, lit, first: int, last: int, before: Optional[_Before] = None, path: Optional[str] = None):
        self.lit, self.first, self.last = lit, first, last
        if path is None:
            fd, path = tempfile.mkstemp(prefix="ntg1-entry-", suffix=".pkl")
            with os.fdopen(fd, "wb") as f:
                pickle.dump(before, f, pickle.HIGHEST_PROTOCOL)
        self.path = path

    def before(self, lit, first: int, last: int) -> Optional[_Before]:
        """It, if it is what ``_Before(Session(lit, first, last))`` would be: the blocks
        are the same bytes, and the blocks the update's session had after ``last`` held
        only their end markers. Else None: the original is decoded again."""
        if first != self.first or last > self.last or self.path is None:
            return None
        if lit is not self.lit and any(lit.block(i) != self.lit.block(i) for i in range(first, last + 1)):
            return None
        with open(self.path, "rb") as f:
            before = pickle.load(f)
        return before if before.upto(last) else None

    def handed_over(self) -> Optional[str]:
        """The file's name, for a ``_Kept`` of another process (``path``); this one lets go of it."""
        path, self.path = self.path, None
        return path

    def close(self) -> None:
        path, self.path = self.path, None
        if path is not None:
            try:
                os.remove(path)
            except OSError:
                pass

    def __del__(self):
        self.close()


def check_update(lit, first: int, last: int, new_blocks: dict, remap: dict, kept: Optional[_Kept] = None) -> dict:
    """Read an ``update_streets`` result back and compare it with the original: every old
    entry is the same thing at its new number, every reference in and into the country
    lands on an entry, the lists are in order with indexes that follow the rule, and no
    street lost a house number or a crossing. Raises ``LitError`` on a fault; returns
    counts. The original is decoded first and what the comparison needs of it kept
    (``_Before``), then the result: one session in memory at a time. ``kept``: what the
    update kept of its own session of the original (``update_streets``'s ``keep``), in
    place of decoding it once more."""
    import gc
    after_lit = Patched(lit, new_blocks)
    before = kept.before(lit, first, last) if kept is not None else None
    if before is None:
        before = _Before(Session(lit, first, last), remap)
    else:
        before.place(remap)
    gc.collect()
    new = Session(after_lit, first, last)
    count = Counter()

    def sig(s: Session, record, item):
        return (record.type, item is None,
                _name_mark(s.name_text(record, item)) if record.type == PAGE and item is not None else None)

    for i in range(len(before)):
        b, e = before.block[i], before.entry[i]
        at = now_at(remap, b, e)
        hit = new.old.get(at)
        if hit is None or before.sig(i) != sig(new, *hit):
            raise LitError("entry %d:%d is not the same thing after the update" % (b, e))
        count["old_entries_in_place"] += 1
        count["old_entries_in_another_block"] += at[0] != b
    outside = {}

    def exists(ref) -> bool:
        if first <= ref.block <= last:
            return (ref.block, ref.entry) in new.old
        if ref.block not in outside:
            outside[ref.block] = after_lit.decode_block(ref.block)
        return outside[ref.block].entry(ref.entry) is not None

    for bi, b in new.blocks.items():
        if b.entry_count != sum(1 + len(r.items) for r in b.records if r.type != END):
            raise LitError("block %d: entry count" % bi)
        for r in b.records:
            for f in _all_refs(r):
                if f.value:
                    if not exists(f.value):
                        raise LitError("block %d entry %d: reference %s leads nowhere" % (bi, r.entry, f.value))
                    count["references_inside"] += 1
    for bi in sorted(b for b in new_blocks if not first <= b <= last):
        was, now = lit.decode_block(bi), after_lit.decode_block(bi)
        refs_a = [f.value for r in was.records for f in _all_refs(r)]
        refs_b = [f.value for r in now.records for f in _all_refs(r)]
        if len(refs_a) != len(refs_b):
            raise LitError("block %d: references lost" % bi)
        for a, b in zip(refs_a, refs_b):
            want = Ref(*now_at(remap, a.block, a.entry)) if a else a
            if b != want:
                raise LitError("block %d: reference %s became %s" % (bi, a, b))
            count["references_from_outside"] += 1 if a and first <= a.block <= last else 0

    after = communes(new)
    new.key = before.key
    # lists that the original has out of order or with another index (Belgium 33 of 657,
    # the Netherlands about 100 of 393: neither collation fits all) need only stay as they were
    for c in after:
        if not before.was_fine.get(_decoded_at(new, c.record), True):
            count["lists_not_in_order_before"] += 1
            continue
        if not _in_order_by(new.key, c):
            raise LitError("the street list of %s is out of order or its index does not follow the rule"
                           % _commune_name(new, c))
        count["names_without_record_before"] += _bare_name_left(new, c, before.bare)
        for owner, lst in [(c.record, c.streets)] + list(c.localities):
            if lst is None:
                continue
            last_page = lst.pages[-1]
            if new.hit(owner.get(43, 7)) != (last_page, last_page.items[-1]):
                raise LitError("a town's last-name reference is not the last name")
            if lst.kind == SET:
                members = [(f.value.block, f.value.entry) for p in lst.pages for f in lst.members(p)]
                if members != sorted(members):
                    raise LitError("a locality's streets are not in the order of the commune's list")
        count["names"] += len(c.names)
        count["street_records"] += len({id(r) for n in c.names for r in n[3]})
        count["locality_sets"] += sum(1 for _, lst in c.localities if lst is not None)
        count["names_in_locality_sets"] += sum(len(p.items) for _, lst in c.localities if lst is not None for p in lst.pages)
    count["communes"] = len(after)
    if len(after) != before.communes:
        raise LitError("communes lost")
    for b, e, had, was in before.streets():
        now, _ = new.old[now_at(remap, b, e)]
        has = _numbers(now)
        if had is not None and (has is None or not had <= has):
            raise LitError("street record %d:%d lost house numbers" % (b, e))
        count["house_numbers"] += len(has or ())
        count["house_numbers_before"] += len(had or ())
        crossed = {new.hit(Ref(*now_at(remap, vb, ve)))[1] is not None and now_at(remap, vb, ve)
                   for vb, ve in was if first <= vb <= last}
        crosses = {(it[0].value.block, it[0].value.entry) for it in now.items if it[0].id == 86}
        if not {x for x in crossed if x} <= crosses:
            raise LitError("street record %d:%d lost a crossing" % (b, e))
        order = [(it[0].value.block, it[0].value.entry) for it in now.items if it[0].id == 86]
        if was == sorted(was) and order != sorted(order):
            raise LitError("street record %d:%d: crossings out of order" % (b, e))
    count["blocks"] = len(new_blocks)
    count["largest_block"] = max((len(d) for d in new_blocks.values()), default=0)
    return dict(count)


def check_update_together(lit, first: int, last: int, new_blocks: dict, remap: dict) -> dict:
    """``check_update`` with the original and the result decoded together, as it was
    until Dec 16: the reference of the tests."""
    after_lit = Patched(lit, new_blocks)
    old, new = Session(lit, first, last), Session(after_lit, first, last)
    count = Counter()

    def sig(s: Session, record, item):
        return (record.type, item is None, s.name_text(record, item) if record.type == PAGE and item is not None else None)

    for (b, e), (record, item) in old.old.items():
        at = now_at(remap, b, e)
        hit = new.old.get(at)
        if hit is None or sig(old, record, item) != sig(new, *hit):
            raise LitError("entry %d:%d is not the same thing after the update" % (b, e))
        count["old_entries_in_place"] += 1
        count["old_entries_in_another_block"] += at[0] != b
    outside = {}

    def exists(ref) -> bool:
        if first <= ref.block <= last:
            return (ref.block, ref.entry) in new.old
        if ref.block not in outside:
            outside[ref.block] = after_lit.decode_block(ref.block)
        return outside[ref.block].entry(ref.entry) is not None

    for bi, b in new.blocks.items():
        if b.entry_count != sum(1 + len(r.items) for r in b.records if r.type != END):
            raise LitError("block %d: entry count" % bi)
        for r in b.records:
            for f in _all_refs(r):
                if f.value:
                    if not exists(f.value):
                        raise LitError("block %d entry %d: reference %s leads nowhere" % (bi, r.entry, f.value))
                    count["references_inside"] += 1
    for bi in sorted(b for b in new_blocks if not first <= b <= last):
        before, after = lit.decode_block(bi), after_lit.decode_block(bi)
        refs_a = [f.value for r in before.records for f in _all_refs(r)]
        refs_b = [f.value for r in after.records for f in _all_refs(r)]
        if len(refs_a) != len(refs_b):
            raise LitError("block %d: references lost" % bi)
        for a, b in zip(refs_a, refs_b):
            want = Ref(*now_at(remap, a.block, a.entry)) if a else a
            if b != want:
                raise LitError("block %d: reference %s became %s" % (bi, a, b))
            count["references_from_outside"] += 1 if a and first <= a.block <= last else 0

    before, after = {id(c.record): c for c in communes(old)}, communes(new)
    new.key = choose_collation(old, list(before.values()))
    bare = {now_at(remap, *at) for at in _bare_names(old, list(before.values()))}

    def fine(c) -> bool:
        keys = [new.key(n[0]) for n in c.names]
        return c.usable and keys == sorted(keys)
    # lists that the original has out of order or with another index (Belgium 33 of 657,
    # the Netherlands about 100 of 393: neither collation fits all) need only stay as they were
    at_old = {id(r): k for k, (r, item) in old.old.items() if item is None}
    at_new = {id(r): k for k, (r, item) in new.old.items() if item is None}
    was_fine = {now_at(remap, *at_old[i]): fine(c) for i, c in before.items() if i in at_old}
    for c in after:
        if not was_fine.get(at_new.get(id(c.record)), True):
            count["lists_not_in_order_before"] += 1
            continue
        if not fine(c):
            raise LitError("the street list of %s is out of order or its index does not follow the rule"
                           % _commune_name(new, c))
        count["names_without_record_before"] += _bare_name_left(new, c, bare)
        for owner, lst in [(c.record, c.streets)] + list(c.localities):
            if lst is None:
                continue
            last_page = lst.pages[-1]
            if new.hit(owner.get(43, 7)) != (last_page, last_page.items[-1]):
                raise LitError("a town's last-name reference is not the last name")
            if lst.kind == SET:
                members = [(f.value.block, f.value.entry) for p in lst.pages for f in lst.members(p)]
                if members != sorted(members):
                    raise LitError("a locality's streets are not in the order of the commune's list")
        count["names"] += len(c.names)
        count["street_records"] += len({id(r) for n in c.names for r in n[3]})
        count["locality_sets"] += sum(1 for _, lst in c.localities if lst is not None)
        count["names_in_locality_sets"] += sum(len(p.items) for _, lst in c.localities if lst is not None for p in lst.pages)
    count["communes"] = len(after)
    if len(after) != len(before):
        raise LitError("communes lost")
    for (b, e), (record, item) in old.old.items():
        if record.type != STREET or item is not None:
            continue
        now, _ = new.old[now_at(remap, b, e)]
        had, has = _numbers(record), _numbers(now)
        if had is not None and (has is None or not had <= has):
            raise LitError("street record %d:%d lost house numbers" % (b, e))
        count["house_numbers"] += len(has or ())
        count["house_numbers_before"] += len(had or ())
        crossed = {new.hit(Ref(*now_at(remap, v.block, v.entry)))[1] is not None and
                   now_at(remap, v.block, v.entry) for it in record.items for v in [it[0].value]
                   if it[0].id == 86 and old.inside(v)}
        crosses = {(it[0].value.block, it[0].value.entry) for it in now.items if it[0].id == 86}
        if not {x for x in crossed if x} <= crosses:
            raise LitError("street record %d:%d lost a crossing" % (b, e))
        was = [(it[0].value.block, it[0].value.entry) for it in record.items if it[0].id == 86]
        order = [(it[0].value.block, it[0].value.entry) for it in now.items if it[0].id == 86]
        if was == sorted(was) and order != sorted(order):
            raise LitError("street record %d:%d: crossings out of order" % (b, e))
    count["blocks"] = len(new_blocks)
    count["largest_block"] = max((len(d) for d in new_blocks.values()), default=0)
    return dict(count)
