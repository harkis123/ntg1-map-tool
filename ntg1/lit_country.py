"""Rebuild a country block of the LIT with regenerated street lists (ROADMAP M3/M5).

A country block holds the country record, town and postcode lists, the towns,
their street lists (a letter index over name pages) and street records, plus
POI name pages and POI target sets that the POI blocks point back to (see
docs/LIT.md). ``rebuild_streets`` regenerates every town's street list and
street records from content (``TownStreets``: names, position, house numbers,
crossings), keeps every other record, renumbers all references inside the
block, and ``patch_references`` updates other blocks that point into it.

The round-trip (content extracted from the original, rebuilt) is the check:
the same streets, positions, house numbers and crossings come back, and every
reference from outside still lands on the same name.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from .lit import LitError, TokenTable
from .lit_build import controls_for
from .lit_records import Block, Field, Record, Ref, Struct, decode_block
from .lit_writer import encode_block, encode_text
from .latin import fold

PAGE_NAMES = 50


@dataclass
class Street:
    names: list                       # raw (token-coded) name bytes; the first is the main name
    position: tuple                   # stored coordinate (block-relative, see Block.native)
    field85: int = 0
    box: Optional[tuple] = None       # (62, 61) when field85 == 3
    house_numbers: Optional[Struct] = None     # structure 4098 as stored
    crossings: list = field(default_factory=list)   # raw names of crossing streets (same town)
    crossing_extras: list = field(default_factory=list)  # per crossing: (124, 125) or None
    old_entry: Optional[int] = None   # entry of the street record in the source block


@dataclass
class TownStreets:
    town_entry: int                   # entry of the town record (type 3) in the source block
    streets: list                     # Street, any order


class _Sym:
    """A reference to a record or item of the block being built."""
    __slots__ = ("key",)

    def __init__(self, key):
        self.key = key

    def __repr__(self):
        return f"<{self.key}>"


def collation_key(text: str):
    plain = fold(text)
    return (plain, text)


def _all_refs(s: Struct):
    for lst in [s.fields] + s.items:
        for f in lst:
            if isinstance(f.value, Ref):
                yield f
            elif isinstance(f.value, Struct):
                yield from _all_refs(f.value)


def extract_streets(block: Block) -> list:
    """Every town's streets as content (names, position, house numbers, crossings)."""
    towns = []
    for town in [r for r in block.records if r.type == 3]:
        ref = town.get(54, 7)
        if not ref or ref.block != block.index:
            continue
        names_of: dict[int, list] = {}
        order = []
        for raw, target in _list_names(block, block.entry(ref.entry)[0]):
            if target.block != block.index:
                raise LitError("street list points outside the block")
            if target.entry not in names_of:
                order.append(target.entry)
                names_of[target.entry] = []
            names_of[target.entry].append(raw)
        name_of_item = {}
        for raw, target, item_entry in _list_items(block, block.entry(ref.entry)[0]):
            name_of_item[item_entry] = raw
        streets = []
        for e in order:
            r, _ = block.entry(e)
            if r.type != 7:
                raise LitError(f"street name points to a type-{r.type} record")
            crossings, extras = [], []
            for i in range(len(r.items)):
                m = r.get(86, item=i)
                if m.block != block.index or m.entry not in name_of_item:
                    raise LitError("crossing outside the town's street list")
                crossings.append(name_of_item[m.entry])
                extras.append((r.get(124, item=i), r.get(125, item=i)) if r.get(124, item=i) is not None else None)
            streets.append(Street(names_of[e], r.get(34), r.get(85, default=0),
                                  (r.get(62), r.get(61)) if r.get(62) is not None else None,
                                  r.get(52, 10), crossings, extras, e))
        towns.append(TownStreets(town.entry, streets))
    return towns


def _list_records(block: Block, head: Record) -> list:
    """The name pages of a list: the page itself, or the pages after a letter index."""
    if head.type == 48:
        return [head]
    if head.type != 50:
        raise LitError(f"list starts with a type-{head.type} record")
    first = head.get(45)
    _, page, _ = (None,) + block.entry(first.entry)
    i = block.records.index(page)
    out, left = [], head.get(101)
    while left > 0:
        p = block.records[i]
        out.append(p)
        left -= len(p.items)
        i += 1
    return out


def _list_names(block, head):
    for raw, target, _ in _list_items(block, head):
        yield raw, target


def _list_items(block, head):
    for page in _list_records(block, head):
        prev = b""
        for i in range(len(page.items)):
            raw = prev[:page.get(53, item=i)] + bytes(page.get(59, item=i))
            prev = raw
            yield raw, page.all(60, item=i)[-1], page.entry + 1 + i


def _letter(text: str) -> int:
    plain = fold(text[:1]).encode("ascii")
    return plain[0] if plain else ord("?")


def _pages(names: list) -> list:
    """Split sorted names into pages of up to PAGE_NAMES, breaking at first letters where possible."""
    groups, cur, letter = [], [], None
    for n in names:
        l = _letter(n[0])
        if cur and l != letter:
            groups.append(cur)
            cur = []
        letter = l
        cur.append(n)
    if cur:
        groups.append(cur)
    pages, page = [], []
    for g in groups:
        while len(g) > PAGE_NAMES:
            if page:
                pages.append(page)
                page = []
            pages.append(g[:PAGE_NAMES])
            g = g[PAGE_NAMES:]
        if len(page) + len(g) > PAGE_NAMES:
            pages.append(page)
            page = []
        page += g
    if page:
        pages.append(page)
    return pages


def _name_page(owner, entries: list, flag56: int = 0) -> Record:
    """entries: [(raw name, target)] sorted; front-coded on the raw bytes, up to 7 shared bytes."""
    items, prev = [], b""
    for raw, target in entries:
        shared = 0
        while shared < min(len(prev), len(raw), 7) and prev[shared] == raw[shared]:
            shared += 1
        items.append([Field(53, 0, shared), Field(59, 0, raw[shared:]), Field(60, 0, target)])
        prev = raw
    fields = [Field(56, 0, flag56)] + ([Field(102, 0, owner)] if owner is not None else [])
    return Record(48, fields, items)


def _street_list(town_key, streets: list, tokens: TokenTable) -> tuple:
    """Records of a town's street list: (records, key of the list head, key of the last name item)."""
    entries = []
    for si, s in enumerate(streets):
        for ni, raw in enumerate(s.names):
            entries.append((raw, _Sym(("street", town_key, si)), (si, ni)))
    text = lambda raw: tokens.expand(raw).decode("latin-1")
    entries.sort(key=lambda e: collation_key(text(e[0])))
    pages = _pages([(text(raw), raw, tgt, key) for raw, tgt, key in entries])
    records, name_keys = [], {}
    head_key = ("list", town_key)
    if len(entries) > PAGE_NAMES or len(pages) > 1:
        letters, first_items = [], []
        for pi, page in enumerate(pages):
            for ii, (t, raw, tgt, key) in enumerate(page):
                l = _letter(t)
                if not letters or letters[-1][0] != l:
                    # a letter that starts a page points at the page, otherwise at its first name
                    letters.append((l, ("pagehead", town_key, pi) if ii == 0 else ("page", town_key, pi, ii)))
        idx = Record(50, [Field(56, 0, 1), Field(102, 0, _Sym(("town", town_key))), Field(101, 0, len(entries)),
                          Field(45, 0, _Sym(("page", town_key, 0, 0)))],
                     [[Field(83, 0, l), Field(60, 0, _Sym(k))] for l, k in letters])
        records.append((head_key, idx))
        owner = _Sym(head_key)
    else:
        owner = _Sym(("town", town_key))
    for pi, page in enumerate(pages):
        rec = _name_page(owner, [(raw, tgt) for t, raw, tgt, key in page], 0)
        key = head_key if not records and pi == 0 else ("pagerec", town_key, pi)
        records.append((key, rec))
        for ii, (t, raw, tgt, k) in enumerate(page):
            name_keys[k] = ("page", town_key, pi, ii)
    return records, name_keys


def _street_record(s: Street, town_key, si: int, name_keys: dict, crossing_key) -> Record:
    fields = [Field(34, 0, s.position), Field(85, 0, s.field85)]
    if s.field85 == 3 and s.box:
        fields += [Field(62, 0, s.box[0]), Field(61, 0, s.box[1])]
    if s.house_numbers is not None:
        fields.append(Field(52, 10, s.house_numbers))
    items = []
    for raw, extra in zip(s.crossings, s.crossing_extras or [None] * len(s.crossings)):
        item = [Field(86, 0, _Sym(crossing_key(raw)))]
        if extra is not None:
            item += [Field(124, 0, extra[0]), Field(125, 0, extra[1])]
        items.append(item)
    return Record(7, fields, items)


def rebuild_streets(block: Block, towns: Optional[list] = None) -> tuple:
    """New block bytes and the entry renumbering {old entry: new entry}.

    ``towns`` (from ``extract_streets``, possibly edited) replaces the street
    lists and street records of those towns; all other records stay."""
    towns = extract_streets(block) if towns is None else towns
    by_town = {t.town_entry: t for t in towns}
    # records that are replaced: each town's list pages, letter index and street records
    replaced = set()
    for town in [r for r in block.records if r.type == 3 and r.entry in by_town]:
        head = block.entry(town.get(54, 7).entry)[0]
        if head.type == 50:
            replaced.add(head.entry)
        for p in _list_records(block, head):
            replaced.add(p.entry)
        for s in extract_streets_one(block, town):
            replaced.add(s)
    plan = []                                    # (key, record) in output order
    old_to_key = {}                              # old entry -> key of its replacement (record or item)
    emitted_lists = set()
    for r in block.records:
        if r.entry in replaced:
            continue
        rec = _copy(r)
        plan.append((("old", r.entry), rec))
        old_to_key[r.entry] = ("old", r.entry)
        for i in range(len(r.items)):
            old_to_key[r.entry + 1 + i] = ("olditem", r.entry, i)
        if r.type == 3 and r.entry in by_town:
            t = by_town[r.entry]
            lists, name_keys = _street_list(r.entry, t.streets, block.tokens)
            crossing = {}
            for si, s in enumerate(t.streets):
                for ni, raw in enumerate(s.names):
                    crossing.setdefault(raw, name_keys[(si, ni)])
            plan += lists
            last_key = max((k for k in name_keys.values()), key=lambda k: (k[2], k[3]))
            for si, s in enumerate(t.streets):
                plan.append((("street", r.entry, si), _street_record(s, r.entry, si, name_keys,
                                                                      lambda raw: crossing[raw])))
                if s.old_entry is not None:
                    old_to_key[s.old_entry] = ("street", r.entry, si)
            _set(rec, 54, 7, _Sym(("list", r.entry)))
            _set(rec, 43, 7, _Sym(last_key))
            _set(rec, 42, 7, _Sym(last_key))
            # old name items of this town's list -> new name items (by name and target)
            old_items = {}
            head = block.entry(r.get(54, 7).entry)[0]
            for raw, target, item_entry in _list_items(block, head):
                old_items[item_entry] = (raw, target.entry)
            new_items = {}
            for si, s in enumerate(t.streets):
                for ni, raw in enumerate(s.names):
                    new_items[(raw, s.old_entry)] = name_keys[(si, ni)]
            for item_entry, key in old_items.items():
                if key in new_items:
                    old_to_key[item_entry] = new_items[key]
            if head.type == 50:
                old_to_key[head.entry] = ("list", r.entry)
            else:
                old_to_key[head.entry] = ("list", r.entry)
            emitted_lists.add(r.entry)

    # layout
    entry_of, item_base, e = {}, {}, 0
    for key, rec in plan:
        entry_of[key] = e
        e += 1 + len(rec.items)
    item_of = {}
    for key, rec in plan:
        for i in range(len(rec.items)):
            item_of[key + (i,)] = entry_of[key] + 1 + i

    def resolve_key(k) -> int:
        if k in entry_of:
            return entry_of[k]
        if k[0] == "olditem":
            return entry_of[("old", k[1])] + 1 + k[2]
        if k[0] == "page":
            _, town, pi, ii = k
            pkey = ("list", town) if (("list", town) in entry_of and plan_types[("list", town)] == 48 and pi == 0) \
                else ("pagerec", town, pi)
            if pi == 0 and plan_types.get(("list", town)) == 48:
                pkey = ("list", town)
            return entry_of[pkey] + 1 + ii
        if k[0] == "pagehead":
            _, town, pi = k
            return entry_of[("list", town) if pi == 0 and plan_types.get(("list", town)) == 48
                            else ("pagerec", town, pi)]
        if k[0] == "town":
            return entry_of[("old", k[1])]
        raise LitError(f"unresolved key {k}")

    plan_types = {key: rec.type for key, rec in plan}
    remap = {old: resolve_key(k) for old, k in old_to_key.items()}

    def fix(s: Struct):
        for lst in [s.fields] + s.items:
            for f in lst:
                if isinstance(f.value, _Sym):
                    f.value = Ref(block.index, resolve_key(f.value.key))
                elif isinstance(f.value, Ref) and f.value.block == block.index:
                    if f.value.entry not in remap:
                        raise LitError(f"reference to removed entry {f.value.entry}")
                    f.value = Ref(block.index, remap[f.value.entry])
                elif isinstance(f.value, Struct):
                    fix(f.value)

    records = []
    for key, rec in plan:
        fix(rec)
        rec.entry = entry_of[key]
        rec.controls = controls_for(rec) if key[0] != "old" else rec.controls
        records.append(rec)
    out = Block(block.index, e - 1, block.shift, block.coord_bits, block.x0, block.y0, block.tokens, records)
    return out, remap


def extract_streets_one(block: Block, town: Record) -> list:
    head = block.entry(town.get(54, 7).entry)[0]
    return sorted({t.entry for _, t in _list_names(block, head)})


def _copy(r: Record) -> Record:
    def cf(f):
        return Field(f.id, f.sub, _copy_struct(f.value) if isinstance(f.value, Struct) else f.value)

    def _copy_struct(s):
        return Struct(s.type, [cf(f) for f in s.fields], [[cf(f) for f in it] for it in s.items])
    c = Record(r.type, [cf(f) for f in r.fields], [[cf(f) for f in it] for it in r.items])
    c.controls = list(r.controls)
    c.entry = r.entry
    return c


def _set(r: Struct, fid: int, sub: int, value) -> None:
    for f in r.fields:
        if f.id == fid and f.sub == sub:
            f.value = value
            return
    raise LitError(f"field {fid}.{sub} missing")


def patch_references(lit, block_index: int, remap: dict, sources: list, cache: Optional[dict] = None) -> dict:
    """New bytes for the blocks in ``sources`` with their references into ``block_index`` renumbered."""
    out = {}
    schema = lit.schema()
    for b in sources:
        blk = lit.decode_block(b)
        changed = False
        for r in blk.records:
            for f in _all_refs(r):
                if f.value.block == block_index and f.value.entry in remap and remap[f.value.entry] != f.value.entry:
                    f.value = Ref(block_index, remap[f.value.entry])
                    changed = True
        if changed:
            out[b] = encode_block(schema, blk)
    return out


# -- streets from the road model ---------------------------------------------

STREET_TYPES = (
    "BOULEVARD", "AVENUE", "RUE", "PLACE", "CHEMIN", "ALLEE", "ESCALIER", "IMPASSE", "QUAI", "ROUTE", "SQUARE",
    "ESPLANADE", "PROMENADE", "RAMPE", "MONTEE", "DESCENTE", "PASSAGE", "GALERIE", "TUNNEL", "PONT", "ROND-POINT",
    "SENTIER", "COURS", "TRAVERSE", "VOIE", "PARVIS", "JARDIN", "VIA", "VIALE", "PIAZZA", "PIAZZALE", "LARGO", "VICOLO",
    "STRADA", "SALITA", "STRASSE", "WEG", "GASSE", "PLATZ")
ADD_WITHIN_M = 150      # a new street must lie this close to an existing street of the country
ARTICLES = ("DE LA ", "DE L'", "DES ", "DU ", "DE ", "D'", "L'", "LA ", "LE ", "LES ", "DELLA ", "DEL ", "DEI ", "DEGLI ")


_TYPE_WORDS = set(STREET_TYPES)


def display_name(inverted: str) -> str:
    from .gdb_generate import natural_name
    return natural_name(inverted)


def invert_name(display: str) -> str:
    """Display form ("BOULEVARD DU LARVOTTO") -> the disc's inverted form ("LARVOTTO, BOULEVARD DU")."""
    s = display.upper()
    for t in sorted(STREET_TYPES, key=len, reverse=True):
        if s.startswith(t + " "):
            rest = s[len(t) + 1:]
            kind = t
            for a in ARTICLES:
                if rest.startswith(a):
                    kind += " " + a.rstrip(" '")
                    rest = rest[len(a):]
                    break
            return f"{rest}, {kind}" if rest else s
    return s


def _plain(text: str) -> str:
    return fold(text).upper()


def house_struct(numbers) -> Optional[Struct]:
    """Structure 4098 for a set of house numbers: runs of even and odd numbers, sorted by start."""
    nums = sorted(set(n for n in numbers if 0 < n < (1 << 20)))
    if not nums:
        return None
    runs = []
    for parity in (0, 1):
        seq = [n for n in nums if n % 2 == parity]
        start = prev = None
        for n in seq + [None]:
            if n is not None and prev is not None and n == prev + 2:
                prev = n
                continue
            if start is not None:
                runs.append((start, prev))
            start = prev = n
    return range_struct((a, b, 2) for a, b in runs)


def range_struct(ranges) -> Struct:
    """Structure 4098 for ranges (first, last, step) of house numbers, sorted by start."""
    items = []
    for a, b, step in sorted(ranges):
        if a == b:
            items.append([Field(139, 0, 0), Field(515, 0, a << 2)])
        else:
            kind, n, more = (3, a, b - a) if step == 1 else (1 + a % 2, a // 2, (b - a) // 2)
            items.append([Field(139, 0, 0), Field(515, 0, (n << 2) | kind)])
            items.append([Field(139, 0, 0), Field(515, 0, more)])
    return Struct(4098, [Field(89, 0, 0), Field(88, 0, 0)], items)


def streets_from_model(block: Block, model, towns: Optional[list] = None) -> tuple:
    """Merge the model's streets into the block's towns (see the module text).

    Returns (towns, report). A model street matches a disc street of the same
    display name (accents and case ignored), or of a close spelling (edit
    distance <= 2, or one name inside the other) within 500 m; matched streets
    take the model's position and crossings and the union of both sets of
    house numbers; new streets go to the town of the nearest disc street; disc
    streets the model lacks stay, so nothing that points at them breaks."""
    from .model import distance_m
    towns = extract_streets(block) if towns is None else towns
    tokens = block.tokens
    # disc streets by display name, and their native positions
    disc = []
    for ti, t in enumerate(towns):
        for s in t.streets:
            names = [tokens.expand(n).decode("latin-1") for n in s.names]
            disc.append((ti, s, {_plain(display_name(n)) for n in names}, block.native(s.position)))
    # model streets: links grouped by name
    groups: dict[str, list] = {}
    for link in model.links.values():
        if link.names and link.functional_class != 6:
            groups.setdefault(link.names[0], []).append(link)
    node_streets: dict = {}
    for name, links in groups.items():
        for l in links:
            for n in (l.start, l.end):
                node_streets.setdefault(n, set()).add(name)
    report = {"matched": 0, "added": 0, "kept": 0}
    touched = set()
    added: list = []
    for name, links in groups.items():
        pts = [model.nodes[l.start] for l in links] + [model.nodes[l.end] for l in links]
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        anchor = min(pts, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        key = _plain(name)
        numbers = [n for l in links for r in l.house_numbers for n in r.numbers()]
        crossing_names = sorted({o for l in links for n in (l.start, l.end) for o in node_streets.get(n, ()) if o != name})
        same = [d for d in disc if key in d[2]]
        if same:
            ti, s, _, pos = min(same, key=lambda d: distance_m(d[3], anchor))
            if distance_m(pos, anchor) > 2000:
                same = []
        if not same:                       # spelling variants nearby count as the same street
            close = [d for d in disc if distance_m(d[3], anchor) <= 500 and any(_similar(key, k) for k in d[2])]
            if close:
                same = close
                ti, s, _, pos = min(close, key=lambda d: distance_m(d[3], anchor))
        if same:
            s.position = _stored(block, anchor)
            old = set()
            if s.house_numbers is not None:
                from .lit_records import house_numbers as _hn
                for a, b, step in _hn(s.house_numbers):
                    old.update(range(a, b + 1, step))
            hs = house_struct(old | set(numbers))
            if hs is not None:
                s.house_numbers = hs
            s.crossings_model = crossing_names
            touched.add(id(s))
            report["matched"] += 1
        else:
            near = min(disc, key=lambda d: distance_m(d[3], anchor)) if disc else None
            if near is None or distance_m(near[3], anchor) > ADD_WITHIN_M:
                continue                   # outside the country's mapped streets (border areas)
            if key in _TYPE_WORDS or any(w in key for w in ("PARKING", "ENTREE", "SORTIE")):
                continue                   # a bare street type or a car-park entrance, not an address
            if all(l.restricted for l in links):
                continue
            raw = encode_text(tokens, invert_name(name))
            st = Street([raw], _stored(block, anchor), 0, None, house_struct(numbers), [], [])
            st.crossings_model = crossing_names
            towns[near[0]].streets.append(st)
            added.append(st)
            report["added"] += 1
    report["kept"] = sum(1 for d in disc if id(d[1]) not in touched)
    # crossings: model names -> raw names of streets in the same town
    for t in towns:
        by_display = {}
        for s in t.streets:
            for raw in s.names:
                by_display.setdefault(_plain(display_name(tokens.expand(raw).decode("latin-1"))), raw)
        for s in t.streets:
            if hasattr(s, "crossings_model"):
                raws = []
                for n in s.crossings_model:
                    r = by_display.get(_plain(n))
                    if r is not None and r not in s.names and r not in raws:
                        raws.append(r)
                s.crossings, s.crossing_extras = raws, [None] * len(raws)
    return towns, report


def _distance(a: str, b: str, limit: int = 3) -> int:
    """Edit distance, stopping early above ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _similar(a: str, b: str) -> bool:
    """Same street spelled differently: edit distance <= 2, or one name contained in the other."""
    if a == b:
        return True
    if len(a) >= 8 and len(b) >= 8 and (a in b or b in a):
        return True
    return _distance(a, b, 2) <= 2


def _stored(block: Block, native_point) -> tuple:
    step = 1 << block.shift
    x = round((native_point[0] - block.x0) / step)
    y = round((native_point[1] - block.y0) / step)
    limit = (1 << block.coord_bits) - 1
    if not (0 <= x <= limit and 0 <= y <= limit):
        raise LitError(f"position {native_point} is outside the block's coordinate range")
    return x, y


def referring_blocks(block: Block) -> list:
    """Blocks that may point back into ``block``: the blocks its own records point to
    (POI records point back to their names here). Country lists in blocks 0 and 1
    point at the country record, which keeps entry 0."""
    out = set()
    for r in block.records:
        for f in _all_refs(r):
            if f.value and f.value.block != block.index:
                out.add(f.value.block)
    return sorted(out)


def rebuild_country(lit, block_index: int, model, incoming: Optional[dict] = None) -> tuple:
    """Monaco-style update: merge the model's streets, rebuild the block, patch the
    blocks that point back (from ``incoming``, see ``incoming_index``; without it
    only the blocks this block points to). Returns ({block: bytes}, report)."""
    block = lit.decode_block(block_index)
    if block.records[0].type != 2:
        raise LitError("the block doesn't start with a country record")
    towns, report = streets_from_model(block, model)
    new, remap = rebuild_streets(block, towns)
    if remap.get(0, 0) != 0:
        raise LitError("the country record moved")
    out = {block_index: encode_block(lit.schema(), new)}
    sources = sorted(incoming.get(block_index, set())) if incoming is not None else referring_blocks(block)
    out.update(patch_references(lit, block_index, remap, sources))
    return out, report


# -- reverse references --------------------------------------------------------

def _scan(args):
    opener, k, w = args
    lit = opener()
    out = {}
    for i in range(k, lit.header.block_count, w):
        try:
            blk = lit.decode_block(i)
        except LitError:
            continue
        for r in blk.records:
            for f in _all_refs(r):
                if f.value and f.value.block != i:
                    out.setdefault(f.value.block, set()).add(i)
    return out


def incoming_index(opener, workers: int = 8, cache: Optional[str] = None, progress=None) -> dict:
    """{block: set of other blocks that point into it}, for the whole LIT.

    ``opener`` is a picklable callable returning a ``LitFile`` (each worker
    opens its own). Takes several minutes; with ``cache`` (a file path) the
    result is stored and reused. ``progress(done, total)``: parts of the scan
    finished (the blocks are scanned in ``4 * workers`` parts)."""
    import os
    import pickle
    if cache and os.path.exists(cache):
        with open(cache, "rb") as f:
            return pickle.load(f)
    import multiprocessing
    from .memory import can_fork
    n = workers * 4
    index: dict = {}
    # fork where the system has it, as the other parallel steps do: the default on macOS
    # (spawn) starts the program again, which in the packaged app is the app itself
    # (freeze_support makes that work, but forking is quicker); Windows spawns
    ctx = multiprocessing.get_context("fork" if can_fork() else "spawn")
    with ctx.Pool(workers) as pool:
        for done, part in enumerate(pool.imap_unordered(_scan, [(opener, k, n) for k in range(n)]), 1):
            for target, sources in part.items():
                index.setdefault(target, set()).update(sources)
            if progress:
                progress(done, n)
    if cache:
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        with open(cache, "wb") as f:
            pickle.dump(index, f)
    return index


def default_index_cache(lit) -> str:
    """Cache file of ``incoming_index`` for this LIT (keyed by its build time and block count)."""
    import os
    h = lit.header
    return os.path.expanduser(f"~/.cache/ntg1/lit-incoming-{h.build_time}-{h.block_count}.pkl")
