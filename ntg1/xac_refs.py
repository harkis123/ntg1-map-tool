"""Data that points at link and node addresses of a detailed tile, and how to move it
(ROADMAP M5: rebuilding a tile).

A detailed tile's links and nodes are addressed as (vector block, word address) or as
(block, byte offset = 2 x word address). When a tile is laid out again
(``xac_tile.relayout_within_blocks``), every one of these references has to follow:

| Where | What | Function |
|---|---|---|
| tile, ``ZE-NAMEN`` | street name -> links (block groups, sorted byte offsets) | ``remap_names`` |
| tile, ``HAUSNUMMERN`` | house-number groups -> links (front-coded word addresses) | ``remap_house_numbers`` |
| tile, ``LOCAL POIS`` | POI -> link (block, byte offset; extensions with more links) | ``remap_pois`` |
| ``_2`` tile, ``.v`` units | higher-level link -> run of detailed links (anchors) | ``remap_layer_refs`` |
| neighbour tiles (all levels) | border node -> our border node (global block id, byte offset) | ``remap_border_tails`` |
| ``ED722_n.poi`` | global POI -> link (global block id, byte offset) | ``remap_pois`` with ``global_ids`` |

The tile's own blocks (routing record targets, shared attributes, cross-block entries)
are handled by the layout itself. Found by reading the formats and by scanning the whole
disc for the block numbers of Monaco: no other member holds (block, address) pairs for
it. Not proven for formats whose content is still opaque (``FE_MIX_INFO``, TMC tables).

``remap`` arguments map old (block ordinal, word address) to new ones, for links and
for nodes (``xac_tile.relayout_within_blocks`` returns ("L"|"N", old) -> new).
"""
from __future__ import annotations

from struct import pack, pack_into, unpack_from
from typing import Optional

from .core import InvalidError, demand


def _split(remap: dict) -> tuple:
    links = {old: new for (kind, old), new in remap.items() if kind == "L"}
    nodes = {old: new for (kind, old), new in remap.items() if kind == "N"}
    return links, nodes


class _Within(dict):
    """Link remap that also moves an address a few words into a forward entry with that
    entry (one house-number reference in Monaco points at the second payload word)."""

    def __init__(self, links: dict):
        super().__init__(links)
        self.starts = {}
        for (b, w) in links:
            self.starts.setdefault(b, []).append(w)
        for v in self.starts.values():
            v.sort()

    def get(self, key, default=None):
        if key in self:
            return self[key]
        import bisect
        b, w = key
        starts = self.starts.get(b, [])
        i = bisect.bisect_right(starts, w) - 1
        if i >= 0 and w - starts[i] < 8:
            nb, nw = self[(b, starts[i])]
            return nb, nw + (w - starts[i])
        return default


# -- ZE-NAMEN ---------------------------------------------------------------------------

def remap_names(payload: bytes, remap: dict) -> bytes:
    """Street-name associations of a ZE-NAMEN payload (without frame). Each block group
    lists names (``0x8000 | name``) followed by the byte offsets of their links in
    ascending order. Same size afterwards."""
    links, _ = _split(remap)
    out = bytearray(payload)
    start = unpack_from(">I", payload, 60)[0] - 20
    end = start + unpack_from(">I", payload, 64)[0]
    p = start
    while p + 8 <= end:
        if payload[p:p + 8] == b"\xff" * 8:
            break
        block, length = unpack_from(">H", payload, p)[0], unpack_from(">I", payload, p + 4)[0]
        words = list(unpack_from(">%dH" % (length // 2), payload, p + 8))
        new, run = [], []

        def flush():
            new.extend(sorted(run))
            run.clear()
        for w in words:
            if w & 0x8000:
                flush()
                new.append(w)
            else:
                nb, nw = links[(block, w // 2)]
                demand(nb == block, "A link changed block")
                run.append(nw * 2)
        flush()
        pack_into(">%dH" % len(new), out, p + 8, *new)
        p = (p + 8 + length + 3) & ~3
    return bytes(out)


# -- HAUSNUMMERN ------------------------------------------------------------------------

_SIDE_BYTES = (0, 1, 2, 2, 0, 2, 4, 4, 2, 2, 3, 3, 1, 1, 1, 1)
_CHAIN_LENGTH = {0x00: 1, 0x20: 2, 0x40: 3, 0x60: 3}


def _chain_element(kind: int, more: bool, prev, block: int, index: int) -> bytes:
    """Encode one reference, at least as wide as ``kind`` (1, 2 or 3 bytes)."""
    cont = 0x80 if more else 0
    if kind <= 1 and prev and prev[0] == block and -16 <= index - prev[1] < 16:
        return bytes([cont | ((index - prev[1] + 0x10) & 0x1F)])
    if kind <= 2 and prev and prev[0] == block and -4096 <= index - prev[1] < 4096:
        v = index - prev[1] + 0x1000
        return bytes([cont | 0x20 | (v >> 8), v & 0xFF])
    demand(0 <= index < 0x4000 and 0 <= block < 256, "House-number reference out of range")
    return bytes([cont | 0x40 | (index >> 8), index & 0xFF, block])


def remap_house_numbers(section: bytes, remap: dict) -> bytes:
    """A whole HAUSNUMMERN section (with frame). References keep their encoding width
    where the new delta fits and grow where it does not; the index table, payload size
    and frame size follow."""
    links = _Within(_split(remap)[0])
    demand(unpack_from(">H", section, 20)[0] == 5, "Unsupported house-number version")
    count, t_off, t_size, _, p_off, p_size = unpack_from(">6I", section, 24)
    bounds = [int.from_bytes(section[t_off + 3 * i:t_off + 3 * i + 3], "big") for i in range(count)]
    records = [section[p_off + bounds[i]:p_off + bounds[i + 1]] for i in range(count - 1)]
    old_prev = new_prev = None
    new_records = []
    for rec in records:
        if rec[:1] == b"\0":                # alias of an earlier street: no links
            new_records.append(rec)
            continue
        out, p, n = bytearray(), 0, len(rec)
        try:
            while p < n:
                flags = rec[p]
                q = p + 1 + _SIDE_BYTES[flags & 15] + _SIDE_BYTES[flags >> 4]
                demand(q < n, "group past record")
                out += rec[p:q]
                while True:
                    head = rec[q]
                    size = _CHAIN_LENGTH[head & 0x60]
                    item = rec[q:q + size]
                    if size == 3:
                        old = (item[2], ((item[0] & 0x3F) << 8) | item[1])
                    elif size == 2:
                        old = (old_prev[0], old_prev[1] + ((((item[0] & 0x1F) << 8) | item[1]) - 0x1000))
                    else:
                        old = (old_prev[0], old_prev[1] + (item[0] & 0x1F) - 0x10)
                    new = links.get(old, old)
                    out += _chain_element(size, bool(head & 0x80), new_prev, *new)
                    old_prev, new_prev = old, new
                    q += size
                    if not head & 0x80:
                        break
                p = q
        except Exception:
            raise ValueError("House-number record outside the known grammar")
        new_records.append(bytes(out))
    payload = b"".join(new_records)
    new_bounds = [0]
    for r in new_records:
        new_bounds.append(new_bounds[-1] + len(r))
    head = bytearray(section[:p_off])
    for i, b in enumerate(new_bounds):
        head[t_off + 3 * i:t_off + 3 * i + 3] = b.to_bytes(3, "big")
    pack_into(">I", head, 44, len(payload))
    body = bytes(head) + payload
    out = bytearray(body + bytes(-len(body) % 4))
    pack_into(">I", out, 16, len(out) - 20)
    return bytes(out)


# -- POIs -------------------------------------------------------------------------------

def remap_pois(payload: bytes, remap: dict, global_ids=None) -> bytes:
    """LOCAL POIS (or GLOBAL POIS with ``global_ids``: tile block ordinal -> global block
    id) payload without frame. References keep their byte widths; a new offset that no
    longer fits is an error. Same size afterwards."""
    from .pois import PoiDecoder
    links, _ = _split(remap)
    ordinal_of = {g: i for i, g in enumerate(global_ids)} if global_ids else None
    out = bytearray(payload)
    for rec in _poi_reference_positions(payload, bool(global_ids)):
        at, pw, ow = rec
        prefix = int.from_bytes(payload[at:at + pw], "big")
        offset = int.from_bytes(payload[at + pw:at + pw + ow], "big")
        if ordinal_of is not None:
            if prefix not in ordinal_of:
                continue
            block = ordinal_of[prefix]
        else:
            block = prefix
        if offset % 2 or (block, offset // 2) not in links:
            continue
        nb, nw = links[(block, offset // 2)]
        demand(nb == block, "A link changed block")
        demand(nw * 2 < 1 << (8 * ow), "POI link offset no longer fits its width")
        out[at + pw:at + pw + ow] = (nw * 2).to_bytes(ow, "big")
    return bytes(out)


def _poi_reference_positions(payload: bytes, global_references: bool) -> list:
    """(byte position, prefix width, offset width) of every link reference in a POI payload."""
    from .pois import PoiDecoder
    h = PoiDecoder._header(payload)
    base = h["record_offset"]
    offsets = [int.from_bytes(payload[h["block_table_offset"] + 3 * i:h["block_table_offset"] + 3 * i + 3], "big")
               for i in range(h["block_count"])] + [h["record_size"]]
    out = []
    for block in range(h["block_count"]):
        p = base + offsets[block]
        n = min(16, h["count"] - 16 * block)
        p += n
        for _ in range(n):
            flags, link_flags = payload[p], payload[p + 1]
            p += 2
            p += (1 + (flags & 3)) + (1 + (flags >> 2 & 3)) + (1 + (flags >> 4 & 1))
            if flags & 0x80:
                p += 1
            p += 2 if link_flags & 1 else 1
            if link_flags & 2:
                p += 2
            if global_references:
                pw, ow = 1 + (link_flags >> 2 & 3), 1 + (link_flags >> 4 & 1)
            else:
                pw, ow = 1, 1 + (link_flags >> 4 & 1)
            out.append((p, pw, ow))
            p += pw + ow
            if link_flags & 0x80:
                ext = PoiDecoder.reference_extension(payload[p:p + unpack_from(">H", payload, p)[0]],
                                                     global_references=global_references)
                demand(ext["status"] == "decoded", "Opaque POI reference extension")
                for r in ext["references"]:
                    out.append((p + r["byteOffset"], r["linkPrefixBytes"], r["linkOffsetBytes"]))
                p += unpack_from(">H", payload, p)[0]
        demand(p == base + offsets[block + 1], "POI block not walked exactly")
    return out


# -- LAYER 1 VERWEISE -------------------------------------------------------------------

def remap_layer_refs(section: bytes, remap: dict) -> bytes:
    """A whole LAYER 1 VERWEISE section (``_2`` tile or one ``.v`` unit): anchors move to
    the new link addresses. The continuation after an anchor follows the order of the link
    entries inside each node, which a relayout keeps, so the anchor count stays the same.
    Same size afterwards."""
    links, _ = _split(remap)
    demand(section[:16] == b"LAYER 1 VERWEISE", "Not a layer reference section")
    _, _, stream_at, stream_len = unpack_from(">4I", section, 32)
    out = bytearray(section)
    at, end = stream_at, stream_at + stream_len
    while at < end:
        op = section[at]
        if op < 0x40:
            if at + 5 > end:
                break
            word = unpack_from(">I", section, at + 1)[0]
            block, word_index = word >> 16, word & 0x3FFF
            if (block, word_index) in links:
                nb, nw = links[(block, word_index)]
                demand(nb == block, "A link changed block")
                pack_into(">I", out, at + 1, (word & 0xFFFFC000) | nw)
            at += 5
        else:
            at += 1
    return bytes(out)


# -- border tails of neighbouring tiles ---------------------------------------------------

def remap_border_tails(raw_block: bytes, block_ids: list, remap: dict, new_ids: Optional[list] = None) -> bytes:
    """A neighbour's vector block payload: border slots that name a node of the relaid tile
    (global block id in ``block_ids``, by ordinal) get the node's new byte offset.
    ``new_ids``: the tile's block ids after the relayout, when it has more blocks now."""
    from . import xac_vector as xv
    _, nodes = _split(remap)
    ordinal_of = {g: i for i, g in enumerate(block_ids)}
    out = None
    for at, tail in xv.border_tails(raw_block):         # slots patched in place
        changed = False
        for k in range(4):
            bid, word = tail[1 + 2 * k], tail[2 + 2 * k]
            if bid not in ordinal_of:
                continue
            old = (ordinal_of[bid], (word & 0x7FFF) // 2)
            if old in nodes:
                nb, nw = nodes[old]
                tail[1 + 2 * k] = (new_ids or block_ids)[nb]     # the node may be in another block now
                tail[2 + 2 * k] = (word & 0x8000) | (nw * 2)
                changed = True
        if changed:
            out = out if out is not None else bytearray(raw_block)
            pack_into(">9H", out, at, *tail)
    return bytes(out) if out is not None else raw_block


# -- rebuilding references for a tile with new roads -----------------------------------------

def rebuild_names(payload: bytes, by_block: dict) -> bytes:
    """ZE-NAMEN payload (without frame) with new street-name links: ``by_block`` maps block
    ordinal -> {name id: [link byte offsets]}. Block groups in block order, names in id
    order, offsets ascending; the 32-byte trailing region (+72/+76) follows the groups."""
    start = unpack_from(">I", payload, 60)[0] - 20
    trail_at, trail_size = unpack_from(">2I", payload, 72)
    trailing = payload[trail_at - 20:trail_at - 20 + trail_size]
    demand(trail_at - 20 == start + unpack_from(">I", payload, 64)[0], "Unexpected ZE-NAMEN layout")
    region = bytearray()
    groups = links = 0
    for block in sorted(by_block):
        words = []
        for name in sorted(by_block[block]):
            offs = sorted(set(by_block[block][name]))
            if not offs:
                continue
            demand(name < 0x8000, "More names than the 15 bits of a tile's name links can number")
            words.append(0x8000 | name)
            words += offs
            groups += 1
            links += len(offs)
        if not words:
            continue
        body = pack(">%dH" % len(words), *words)
        region += pack(">HHI", block, 0, len(body)) + body + bytes(-len(body) % 4)
    region += b"\xff" * 8
    out = bytearray(payload[:start]) + region + trailing
    pack_into(">I", out, 52, groups)
    pack_into(">I", out, 56, links)
    pack_into(">I", out, 64, len(region))
    pack_into(">I", out, 72, start + 20 + len(region))
    return bytes(out)


def swap_sides(head: bytes):
    """Group head (flags and side bytes) for the same numbers on a link stored the other
    way: left and right exchanged, each range reversed. None when a side form is not a
    plain range (the firmware-checked reader's forms only; derived ranges are re-encoded,
    as the firmware derives only the right side from the left)."""
    from .house_numeric_codec import NumberRange, encode_group
    from .house_numeric_reader import _Cursor
    try:
        cur = _Cursor(head, 1, len(head))
        left = cur.side(head[0] & 15)
        right = cur.side(head[0] >> 4, left)
        if cur.position != len(head):
            return None

        def rng(s):
            return None if s["first"] is None else NumberRange(s["last"], s["first"], s["step"])
        new_left, new_right = rng(right), rng(left)
        derive = (head[0] >> 4) in (12, 13) and new_left is not None and new_right is not None \
            and new_left.step == new_right.step and new_right.first != new_right.last \
            and -8 <= new_right.first - new_left.first <= 7 and -8 <= new_right.last - new_left.last <= 7
        group = encode_group(new_left, new_right, [(0, 0)], derive_right=derive)
        return group[:-3]
    except (ValueError, Exception):
        return None


def record_groups(record: bytes, prev: Optional[tuple] = None) -> tuple:
    """([(head bytes: flags and sides, [(block, word)...])], last reference) of a street's
    house-number record. ``prev``: the reference a relative first element counts from (a
    record written by ``rebuild_house_numbers`` or ``join_groups`` starts absolute)."""
    groups, p = [], 0
    while p < len(record):
        flags = record[p]
        q = p + 1 + _SIDE_BYTES[flags & 15] + _SIDE_BYTES[flags >> 4]
        head_bytes, chain = record[p:q], []
        while True:
            h = record[q]
            size = _CHAIN_LENGTH[h & 0x60]
            item = record[q:q + size]
            demand(len(item) == size, "Chain past the record")
            if size == 3:
                prev = (item[2], ((item[0] & 0x3F) << 8) | item[1])
            elif size == 2:
                prev = (prev[0], prev[1] + ((((item[0] & 0x1F) << 8) | item[1]) - 0x1000))
            else:
                prev = (prev[0], prev[1] + (item[0] & 0x1F) - 0x10)
            chain.append(prev)
            q += size
            if not h & 0x80:
                break
        groups.append((head_bytes, chain))
        p = q
    return groups, prev


def join_groups(groups: list) -> bytes:
    """A record of ``record_groups``' groups, its chains in the shortest form: absolute at
    the start of the record and on a block change."""
    out, prev = bytearray(), None
    for head_bytes, chain in groups:
        out += head_bytes
        for i, ref in enumerate(chain):
            out += _chain_element(1, i + 1 < len(chain), prev, *ref)
            prev = ref
    return bytes(out)


def rebuild_house_numbers(section: bytes, chain_fn, unreadable: Optional[list] = None) -> bytes:
    """HAUSNUMMERN section (with frame) with new link chains: ``chain_fn(name id, group
    number, [(block, word)...])`` returns the new chain, or (chain, flip) where ``flip``
    means the links run the other way (sides swapped, ``swap_sides``); groups left without
    links are dropped. Chains are written in the shortest form (absolute at a record start
    and on a block change).

    A record whose groups do not read to its end (11 of the disc's 10.9 million, one in
    ``NL0T``, ten in ``PO1D``; a chain runs past the record) is left empty, as a street
    whose groups all lost their links: its numbers are dropped, its name id is listed in
    ``unreadable``."""
    count, t_off, t_size, entries, p_off, p_size = unpack_from(">6I", section, 24)
    bounds = [int.from_bytes(section[t_off + 3 * i:t_off + 3 * i + 3], "big") for i in range(count)]
    records = [section[p_off + bounds[i]:p_off + bounds[i + 1]] for i in range(count - 1)]
    prev = None
    new_records = []
    for name, rec in enumerate(records):
        if rec[:1] == b"\0":                # alias of an earlier street: no links
            new_records.append(rec)
            continue
        try:
            groups, prev = record_groups(rec, prev)
        except (IndexError, TypeError, InvalidError):
            # TypeError: a relative element after an unreadable record (``prev`` unknown)
            prev = None
            if unreadable is not None:
                unreadable.append(name)
            new_records.append(b"")
            continue
        kept = []
        for gi, (head_bytes, chain) in enumerate(groups):
            new_chain = chain_fn(name, gi, chain)
            if isinstance(new_chain, tuple):
                new_chain, flip = new_chain
                if flip and new_chain:
                    head_bytes = swap_sides(head_bytes) or head_bytes
            if new_chain:
                kept.append((head_bytes, new_chain))
        new_records.append(join_groups(kept))
    payload = b"".join(new_records)
    new_bounds = [0]
    for r in new_records:
        new_bounds.append(new_bounds[-1] + len(r))
    head = bytearray(section[:p_off])
    for i, b in enumerate(new_bounds):
        head[t_off + 3 * i:t_off + 3 * i + 3] = b.to_bytes(3, "big")
    pack_into(">I", head, 44, len(payload))
    body = bytes(head) + payload
    out = bytearray(body + bytes(-len(body) % 4))
    pack_into(">I", out, 16, len(out) - 20)
    return bytes(out)


POI_NO_LINK = 0x06                      # a record's extra byte when it has no road reference


def rebuild_pois(payload: bytes, ref_fn, city_fn=None) -> bytes:
    """LOCAL POIS payload (without frame) with new link references: ``ref_fn(poi index,
    reference number, block, byte offset)`` returns the new (block, byte offset);
    ``city_fn(name ID)`` the new city name ID (renumbered names). Offset and city widths
    follow the new values; the record region, block table and sizes follow.

    ``ref_fn`` may return None for a POI's main reference: the POI then has **no road**,
    in the form 7,874 local POIs of the disc have (extra byte ``06``, reference 0/0, no
    extension). A tile that is split keeps the whole POI table in both halves; each half
    links the POIs in its own area."""
    from .pois import PoiDecoder
    h = PoiDecoder._header(payload)
    base = h["record_offset"]
    offsets = [int.from_bytes(payload[h["block_table_offset"] + 3 * i:h["block_table_offset"] + 3 * i + 3], "big")
               for i in range(h["block_count"])] + [h["record_size"]]
    new_blocks = []
    poi = 0
    for block in range(h["block_count"]):
        p = base + offsets[block]
        n = min(16, h["count"] - 16 * block)
        out = bytearray(payload[p:p + n])
        p += n
        for _ in range(n):
            start = p
            flags, link_flags = payload[p], payload[p + 1]
            p += 2 + (1 + (flags & 3)) + (1 + (flags >> 2 & 3)) + (1 + (flags >> 4 & 1))
            extra_at = p
            if flags & 0x80:
                p += 1
            city_at, cw = p, 2 if link_flags & 1 else 1
            city = int.from_bytes(payload[p:p + cw], "big")
            p += cw
            if link_flags & 2:
                p += 2
            ow = 1 + (link_flags >> 4 & 1)
            blk, off = payload[p], int.from_bytes(payload[p + 1:p + 1 + ow], "big")
            target = ref_fn(poi, 0, blk, off)
            nb, no = target if target is not None else (0, 0)
            now = 1 if no < 256 else 2
            new_flags = (link_flags & ~0x10) | (0x10 if now == 2 else 0)
            if city_fn is not None:
                city = city_fn(city)
                demand(0 <= city < 0x10000, "POI city name ID out of range")
                ncw = 1 if city < 256 else 2
                new_flags = (new_flags & ~1) | (1 if ncw == 2 else 0)
                rec = bytearray(payload[start:city_at]) + city.to_bytes(ncw, "big") + payload[city_at + cw:p]
            else:
                rec = bytearray(payload[start:p])
            if target is None:          # no road: the extra byte says so, and no extension follows
                new_flags &= ~0x80
                at = extra_at - start
                if flags & 0x80:
                    rec[at] = POI_NO_LINK
                else:
                    rec[0] |= 0x80
                    rec.insert(at, POI_NO_LINK)
            rec[1] = new_flags
            rec += bytes([nb]) + no.to_bytes(now, "big")
            p += 1 + ow
            if link_flags & 0x80 and target is None:
                p += unpack_from(">H", payload, p)[0]
            elif link_flags & 0x80:
                size = unpack_from(">H", payload, p)[0]
                ext = PoiDecoder.reference_extension(payload[p:p + size])
                demand(ext["status"] == "decoded", "Opaque POI reference extension")
                refs = [ref_fn(poi, i + 1, r["linkPrefix"], r["linkOffset"]) for i, r in enumerate(ext["references"])]
                body = bytearray()
                for g in range(0, len(refs), 2):
                    control, parts = 0, bytearray()
                    for slot, (rb, ro) in enumerate(refs[g:g + 2]):
                        w = 1 if ro < 256 else 2
                        control |= ((w - 1) << 2) << (4 * slot)
                        parts += bytes([rb]) + ro.to_bytes(w, "big")
                    body += bytes([control]) + parts
                rec += pack(">HH", 4 + len(body), len(refs)) + body
                p += size
            out += rec
            poi += 1
        demand(p == base + offsets[block + 1], "POI block not walked exactly")
        new_blocks.append(bytes(out))
    records = b"".join(new_blocks)
    table = bytearray()
    at = 0
    for b in new_blocks:
        table += at.to_bytes(3, "big")
        at += len(b)
    out = bytearray(payload[:base]) + records + table
    out += bytes(-(len(out) + 20) % 4)
    pack_into(">I", out, 60, len(records))
    pack_into(">I", out, 68, base + len(records) + 20)
    return bytes(out)


def _width(value: int, most: int) -> int:
    for w in range(1, most + 1):
        if value < 1 << (8 * w):
            return w
    demand(False, "POI reference value too large")


def rewrite_global_pois(payload: bytes, changes: dict) -> bytes:
    """GLOBAL POIS payload (without frame) with references replaced: ``changes`` maps a
    reference's number (the order of ``_poi_reference_positions``) to (global block,
    byte offset). Each reference keeps its byte widths unless the new value needs more
    (prefix up to 4 bytes, offset up to 2); then the record grows, and the record region,
    block table and sizes follow (as ``rebuild_pois``). Without a wider value the result
    is the in-place patch, byte for byte."""
    from .pois import PoiDecoder
    h = PoiDecoder._header(payload)
    base = h["record_offset"]
    # the records, the block table at the next multiple of 4 (counted with the frame),
    # padding to a multiple of 4: nothing else
    end = base + h["record_size"]
    demand(h["block_table_offset"] == end + (-(end + 20) % 4), "GLOBAL POIS: block table not after the records")
    end = h["block_table_offset"] + h["block_table_size"]
    demand(len(payload) == end + (-(end + 20) % 4), "GLOBAL POIS: more after the block table")
    offsets = [int.from_bytes(payload[h["block_table_offset"] + 3 * i:h["block_table_offset"] + 3 * i + 3], "big")
               for i in range(h["block_count"])] + [h["record_size"]]
    k = 0

    def ref(p, pw, ow):
        nonlocal k
        prefix, off = changes.get(k, (int.from_bytes(payload[p:p + pw], "big"),
                                      int.from_bytes(payload[p + pw:p + pw + ow], "big")))
        k += 1
        npw, now = max(pw, _width(prefix, 4)), max(ow, _width(off, 2))
        return npw, now, prefix.to_bytes(npw, "big") + off.to_bytes(now, "big")
    new_blocks = []
    for block in range(h["block_count"]):
        p = base + offsets[block]
        n = min(16, h["count"] - 16 * block)
        out = bytearray(payload[p:p + n])
        p += n
        for _ in range(n):
            start = p
            flags, link_flags = payload[p], payload[p + 1]
            p += 2 + (1 + (flags & 3)) + (1 + (flags >> 2 & 3)) + (1 + (flags >> 4 & 1))
            if flags & 0x80:
                p += 1
            p += 2 if link_flags & 1 else 1
            if link_flags & 2:
                p += 2
            rec = bytearray(payload[start:p])
            pw, ow = 1 + (link_flags >> 2 & 3), 1 + (link_flags >> 4 & 1)
            npw, now, data = ref(p, pw, ow)
            rec[1] = (link_flags & ~0x1C) | (npw - 1) << 2 | (now - 1) << 4
            rec += data
            p += pw + ow
            if link_flags & 0x80:
                size, count = unpack_from(">HH", payload, p)
                q, body = p + 4, bytearray()
                for g in range(0, count, 2):
                    control, new_control, parts = payload[q], 0, bytearray()
                    q += 1
                    for slot in range(min(2, count - g)):
                        nibble = control >> (4 * slot) & 15
                        demand(not nibble & 8, "Opaque POI reference extension")
                        epw, eow = 1 + (nibble & 3), 1 + (nibble >> 2 & 1)
                        npw, now, data = ref(q, epw, eow)
                        new_control |= ((npw - 1) | (now - 1) << 2) << (4 * slot)
                        parts += data
                        q += epw + eow
                    body += bytes([new_control]) + parts
                demand(q == p + size, "Opaque POI reference extension")
                rec += pack(">HH", 4 + len(body), count) + body
                p += size
            out += rec
        demand(p == base + offsets[block + 1], "POI block not walked exactly")
        new_blocks.append(bytes(out))
    demand(k >= len(changes) and all(0 <= i < k for i in changes), "POI reference number out of range")
    records = b"".join(new_blocks)
    if len(records) == h["record_size"]:
        return payload[:base] + records + payload[base + len(records):]
    table = bytearray()
    at = 0
    for b in new_blocks:
        table += at.to_bytes(3, "big")
        at += len(b)
    out = bytearray(payload[:base]) + records
    out += bytes(-(len(out) + 20) % 4)
    pack_into(">I", out, 60, len(records))
    pack_into(">I", out, 68, len(out) + 20)
    out += table
    out += bytes(-(len(out) + 20) % 4)
    return bytes(out)


def extend_house_numbers(section: bytes, extra: int) -> bytes:
    """HAUSNUMMERN section with ``extra`` empty records appended (one record per street
    name: names added to ZE-NAMEN get one each)."""
    if not extra:
        return section
    count, t_off, t_size, entries, p_off, p_size = unpack_from(">6I", section, 24)
    table = section[t_off:t_off + t_size] + section[t_off + t_size - 3:t_off + t_size] * extra
    head = bytearray(section[:t_off]) + table
    head += bytes(-len(head) % 4)
    new_p_off = len(head)
    body = head + section[p_off:p_off + p_size]
    out = bytearray(body + bytes(-len(body) % 4))
    pack_into(">I", out, 24, count + extra)
    pack_into(">I", out, 32, len(table))
    pack_into(">I", out, 40, new_p_off)
    pack_into(">I", out, 16, len(out) - 20)
    return bytes(out)
