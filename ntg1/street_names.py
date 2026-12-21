"""Adding street names to a tile's ZE-NAMEN section (ROADMAP M5).

Layout of a ZE-NAMEN payload (offsets in the header are section-relative, i.e. payload +20):

| Header | Region |
|---|---|
| +4 count, +8 offset, +12 size | search anchors: one 12-byte row per 16 names (8-byte folded key of the block's first name, stream offset of its text) |
| +16 and +40 names, +20 offset, +24 size | one 16-bit word per name: bits 0-4 characters reused from the previous name, 5 place flag, 6 tag follows, 7 trailer follows, 8-15 catalog row |
| +28 250, +32 offset, +36 2500 | token dictionary, 10 bytes per token |
| +44 offset, +48 size | text stream: tokens 6-255, ``01 xx`` literal, ``02`` end, ``03 nn ...`` raw run; tag and trailer after the text |
| +52, +56, +60, +64 | street name -> link associations (``xac_refs.rebuild_names``) |
| +72, +76 | the class catalog (trailing region) |

The firmware reads a name by ID from its 16-name block: the block's anchor gives the stream
offset, the first record of a block reuses nothing (docs/archive/REA-NAME-SCANNER.md).

``append_names`` adds names after the existing ones (existing IDs stay, so the house-number
records and the search trees stay valid) and returns the new IDs. The new names are not in
the search trees of ZE-NAMEN-MMI, so text search does not find them; reading a name by ID
(guidance, the current street) does. ``append_mmi_entries`` keeps the MMI section's name
count and per-name table in step.
"""
from __future__ import annotations

import unicodedata
from struct import pack, pack_into, unpack_from

from . import lithuanian
from .core import demand
from .latin import current_style, fold


def disc_text(name: str) -> str:
    """OSM name -> the disc's spelling: upper case, accents removed, inverted street type
    ("Rue de l'Abbaye" -> "ABBAYE, RUE DE L"). Lithuania's is ``lithuanian.disc_text``
    ("Vilniaus g." -> "VILNIAUS GATVE")."""
    from .lit_country import invert_name
    if current_style() == "lt":
        return lithuanian.disc_text(name)
    plain = fold(name)
    text = invert_name(plain).replace("'", " ").replace("-", " ")
    # only what V19's street names use (A-Z, digits, space and . , / ( ) &): an OSM name
    # with a quote, ";" or "=" (Serbia, Dec 12) has a space there
    return " ".join("".join(c if c.isalnum() or c in DISC_PUNCTUATION else " " for c in text).split())


DISC_PUNCTUATION = " .,/()&"


MAX_TEXT = 223                  # bytes of a street search text (street_search_writer)


def writable(text: str) -> bool:
    """Whether ``disc_text``'s result can be a street name on the disc: not empty (an OSM
    name in another script, or "µ", has no letter left), no control characters, and not
    longer than ``MAX_TEXT``."""
    return 0 < len(text) <= MAX_TEXT and all(" " <= c <= "~" for c in text)


def anchor_key(text: str) -> bytes:
    """8-byte search key of a name: letters, digits (0xE0 + d) and spaces, commas dropped."""
    out = bytearray()
    for ch in text.upper():
        if ch == ",":
            continue
        if ch == "-":
            ch = " "
        if ch.isdigit():
            out.append(0xE0 + int(ch))
        elif "A" <= ch <= "Z" or ch == " ":
            out.append(ord(ch))
        if len(out) == 8:
            break
    return bytes(out).ljust(8, b"\0")


def tokens_of(payload: bytes) -> list:
    dict_at = unpack_from(">I", payload, 32)[0] - 20
    out = []
    for i in range(250):
        entry = payload[dict_at + 10 * i:dict_at + 10 * i + 10]
        t = bytearray()
        for ch in entry:
            if ch == 0:
                break
            t.append(ch)
            if ch == 2:
                break
        out.append(bytes(t))
    return out


def encode_text(text: bytes, tokens: list) -> bytes:
    """Compressed text of ``text`` (Latin-1, ending with 0x02): longest token first, raw
    runs for digits and punctuation, literals for other characters."""
    out, p = bytearray(), 0
    by_first = {}
    for i, t in enumerate(tokens):
        if t:
            by_first.setdefault(t[0], []).append((len(t), i, t))
    for v in by_first.values():
        v.sort(reverse=True)
    while p < len(text):
        best = next(((i, t) for _, i, t in by_first.get(text[p], ()) if text.startswith(t, p)), None)
        if best:
            out.append(best[0] + 6)
            p += len(best[1])
            continue
        ch = text[p]
        if ch == 2:
            out.append(2)
            p += 1
        elif chr(ch).isalpha():
            out += bytes([1, ch])
            p += 1
        else:
            q = p
            while q < len(text) and text[q] != 2 and not chr(text[q]).isalpha() and q - p < 255:
                q += 1
            out += bytes([3, q - p]) + text[p:q]
            p = q
    return bytes(out)


def _varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def append_names(payload: bytes, names: list) -> tuple:
    """ZE-NAMEN payload (without frame) with ``names`` appended: (text, catalog row,
    trailer or None). Returns (new payload, first new ID)."""
    from .names import NameDecoder

    class _S:
        name = "ZE-NAMEN"
    old = NameDecoder.decode_all(payload, _S)
    tokens = tokens_of(payload)
    count = len(old)
    anchors_at, n_anchors = unpack_from(">I", payload, 8)[0] - 20, unpack_from(">I", payload, 4)[0]
    words_at = unpack_from(">I", payload, 20)[0] - 20
    dict_at = unpack_from(">I", payload, 32)[0] - 20
    enc_at, enc_size = unpack_from(">2I", payload, 44)
    enc_at -= 20
    assoc_at, assoc_size = unpack_from(">I", payload, 60)[0] - 20, unpack_from(">I", payload, 64)[0]
    trail_at, trail_size = unpack_from(">2I", payload, 72)
    demand(anchors_at == 80 and n_anchors == (count + 15) // 16, "Unexpected ZE-NAMEN layout")
    anchors = bytearray(payload[anchors_at:anchors_at + 12 * n_anchors])
    words = list(unpack_from(">%dH" % count, payload, words_at))
    stream = bytearray(payload[enc_at:enc_at + enc_size])
    prev = (old[-1]["text"].encode("latin-1") + b"\x02") if old else b""
    for k, (text, row, trailer) in enumerate(names):
        i = count + k
        full = text.encode("latin-1") + b"\x02"
        reuse = 0
        if i % 16:
            while reuse < min(31, len(prev), len(full) - 1) and prev[reuse] == full[reuse]:
                reuse += 1
        if i % 16 == 0:
            anchors += anchor_key(text) + pack(">I", len(stream))
        words.append((row << 8) | (0x80 if trailer is not None else 0) | reuse)
        stream += encode_text(full[reuse:], tokens)
        if trailer is not None:
            stream += _varint(trailer)
        prev = full
    total = count + len(names)
    out = bytearray(payload[:80])
    out += anchors
    new_words_at = len(out)
    out += pack(">%dH" % total, *words)
    new_dict_at = len(out)
    out += payload[dict_at:dict_at + 2500]
    new_enc_at = len(out)
    out += stream
    out += bytes(-len(out) % 4)
    new_assoc_at = len(out)
    out += payload[assoc_at:assoc_at + assoc_size]
    new_trail_at = len(out)
    out += payload[trail_at - 20:trail_at - 20 + trail_size]
    pack_into(">3I", out, 4, len(anchors) // 12, 100, len(anchors))
    pack_into(">3I", out, 16, total, new_words_at + 20, 2 * total)
    pack_into(">I", out, 32, new_dict_at + 20)
    pack_into(">3I", out, 40, total, new_enc_at + 20, len(stream))
    pack_into(">I", out, 60, new_assoc_at + 20)
    pack_into(">I", out, 72, new_trail_at + 20)
    return bytes(out), count


def append_mmi_entries(payload: bytes, entries: list) -> bytes:
    """ZE-NAMEN-MMI payload with one 3-byte per-name entry appended per new name and the
    name count raised; the regions after the per-name table move along."""
    count, table_at, table_size = unpack_from(">3I", payload, 4)
    demand(table_size == 3 * count and table_at == 60, "Unexpected ZE-NAMEN-MMI layout")
    table_end = table_at - 20 + table_size
    rest_at = (table_end + 3) & ~3
    head = bytearray(payload[:table_at - 20])
    table = payload[table_at - 20:table_end] + b"".join(entries)
    pad = bytes(-(len(head) + len(table)) % 4)
    shift = len(head) + len(table) + len(pad) - rest_at
    out = head + table + pad + payload[rest_at:]
    pack_into(">I", out, 4, count + len(entries))
    pack_into(">I", out, 12, len(table))
    for off in (16, 28, 36):              # offsets of the later regions (0 when absent)
        v = unpack_from(">I", out, off)[0]
        if v:
            pack_into(">I", out, off, v + shift)
    return bytes(out)
