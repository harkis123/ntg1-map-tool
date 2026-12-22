"""Local relationship records of detailed XAC tiles: meaning and generation (ROADMAP M4/M5).

Some links of a ``_1.xac`` tile carry a *local tail*: records that point at
other links of the tile. docs/XAC-ROUTING.md has the evidence; in short:

* The low three bits of a link's attribute word are its **routing class**
  (0 = most important … 7). The router works at a *level* and ignores links
  whose class is above it (firmware: level at 0x0c657918, test at 0x0c38442e).
* **Wide records** (class 7 in the record header) are chain shortcuts. In the
  network of links with class <= ``level``, a run of at least five links
  through nodes with exactly two such links gets one record from its first
  link to its last link and one back. The record carries the level, the
  length of the links in between and their cost. The router takes the record
  with the smallest level >= its own (0x0c39cad0).
* **Short records** (classes 2 and 6) are manoeuvres through a junction made
  of *internal* links (roundabout links and the links flagged with attribute
  bits 8/9): one record for each legal way from a link that enters the
  junction to a link that leaves it, stored at both links, with the direction
  it may be driven and a code for path length / straight distance.

``wide_records`` and ``short_records`` generate both kinds from a graph;
``compare`` measures them against the records on a disc.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from .costs import CostTables
from .quantity_codec import decode_base4

# 2 x (path length / straight distance) for the code of a short record (firmware table 0x0c21415c)
RATIO_TABLE = (2, 3, 4, 5, 6, 8, 10, 12, 16, 20, 24, 32, 40, 48, 56, 64)
MIN_STRAIGHT_M = 5                      # the firmware uses at least 5 m as the straight distance
MIN_CHAIN_LINKS = 5                     # shortest chain that gets a wide record
# attribute bits that must agree along a chain (9 internal, 10 ramp, 11, 12 controlled access, 30 pair words)
CHAIN_MASK = 0x40001E00
PAIR_ROUNDABOUT, PAIR_TUNNEL = 0x0100, 0x0800
PAIR_NO_CHAIN = PAIR_ROUNDABOUT | PAIR_TUNNEL | 0x0004 | 0x0040   # pair word 0: these links are in no chain
PAIR_INTERNAL = PAIR_ROUNDABOUT | 0x0040
PAIR_FERRY = 0x0400                     # pair word 1: the unit's route option Ferry (0x0200: Cartrain)
ATTR_INTERNAL = 0x0300                  # attribute bits 8 and 9: link inside a junction
MAX_JUNCTION_LINKS = 60                 # larger groups of internal links are skipped
# speed categories (attribute bits 7-5 hold category - 1): a typical speed for each, and the lower limits
SPEED_KMH = (140, 115, 95, 80, 60, 40, 20, 6)
SPEED_LIMITS = (130, 100, 90, 70, 50, 30, 11)


def routing_class(word: int) -> int:
    return word & 7


def travel(word: int, entry_end: int) -> int:
    """Direction of travel when a link is walked from ``entry_end`` (0 = from, 1 = to):
    0 both ways, 1 allowed, -1 against the one-way, 2 closed to vehicles."""
    along, against = (word >> 3) & 1, (word >> 4) & 1
    if along and against:
        return 2
    if not along and not against:
        return 0
    return 1 if (along if entry_end == 0 else against) else -1


@dataclass
class GLink:
    id: object
    a: object                           # node at the "from" end
    b: object                           # node at the "to" end
    word: int                           # expanded attribute word
    pair: tuple = ()                    # pair words, when the attribute has them
    run: tuple = ()                     # higher levels: (length in metres, cost) of the run

    @property
    def cls(self) -> int:
        return self.word & 7

    @property
    def internal(self) -> bool:
        return bool(self.word & ATTR_INTERNAL) or bool(self.pair and self.pair[0] & PAIR_INTERNAL)

    @property
    def ferry(self) -> bool:
        return len(self.pair) > 1 and bool(self.pair[1] & PAIR_FERRY)

    @property
    def chainable(self) -> bool:
        return not (self.pair and self.pair[0] & PAIR_NO_CHAIN)

    def node(self, end: int):
        return self.b if end else self.a


@dataclass
class Graph:
    """Links of one tile. ``xy`` gives each node's position in metres (any local frame);
    ``border`` holds the nodes where a link continues in a neighbouring tile."""
    links: dict
    xy: dict
    border: set = field(default_factory=set)
    forbidden: set = field(default_factory=set)     # turn restrictions: (node, from link, to link)

    def __post_init__(self):
        self.at = {}
        for link in self.links.values():
            self.at.setdefault(link.a, []).append((link.id, 0))
            self.at.setdefault(link.b, []).append((link.id, 1))

    def distance(self, n1, n2) -> float:
        (x1, y1), (x2, y2) = self.xy[n1], self.xy[n2]
        return math.hypot(x2 - x1, y2 - y1)

    def length(self, link_id) -> float:
        link = self.links[link_id]
        return link.run[0] if link.run else self.distance(link.a, link.b)

    def heading(self, link_id, entry_end: int) -> float:
        link = self.links[link_id]
        (x1, y1), (x2, y2) = self.xy[link.node(entry_end)], self.xy[link.node(1 - entry_end)]
        return math.degrees(math.atan2(x2 - x1, y2 - y1))

    @staticmethod
    def from_decoded(decoded, level: int = 1, restrictions: bool = False) -> "Graph":
        """Graph of a tile read with ``GeometryDecoder.decode``; at higher levels every link
        carries its run's length and cost (the first two payload words)."""
        from .geometry import ED722Projection
        xy = {}
        lat0 = None
        for i, p in enumerate(decoded.points):
            lon, lat = ED722Projection.geographic(p.x, p.y)
            if lat0 is None:
                lat0 = lat
            xy[i] = (lon * 111195.0 * math.cos(math.radians(lat0)), lat * 111195.0)
        links = {}
        for e in decoded.edges:
            ad = e.attributeDecoding
            if ad is None or ad.get("expandedDictionaryWord") is None:
                continue
            run = ()
            if level > 1 and len(ad.get("localTail") or ()) >= 2:
                run = tuple(decode_base4(w & 0x7FFF) for w in ad["localTail"][:2])
            links[e.recordOffset] = GLink(e.recordOffset, e.from_, e.to, ad["expandedDictionaryWord"],
                                          tuple(ad.get("pairWords") or ()), run)
        offsets = {p.recordOffset: i for i, p in enumerate(decoded.points)}
        border = {offsets[b.recordOffset] for b in decoded.boundaryNodes if b.recordOffset in offsets}
        forbidden = set()
        if restrictions:
            from .turn_restrictions import from_decoded as forbidden_turns
            forbidden = {t for t in forbidden_turns(decoded) if t[1] in links and t[2] in links}
        return Graph(links, xy, border, forbidden)


# -- wide records: chains ---------------------------------------------------------

@dataclass
class Wide:
    source: object
    source_end: int                     # end of the source link where the chain goes on
    target: object
    target_end: int                     # end of the target link where the chain arrives
    level: int
    interior: list                      # [(link, entry end)] between source and target

    @property
    def key(self):
        return (self.source, self.source_end, self.target, self.target_end)


def _continues(graph: Graph, a: GLink, a_entry: int, b: GLink, b_entry: int) -> bool:
    """May a chain run from link ``a`` (walked from ``a_entry``) on into link ``b``?"""
    if a.cls != b.cls or not a.chainable or not b.chainable:
        return False
    if travel(a.word, a_entry) != travel(b.word, b_entry):
        return False
    return (a.word & CHAIN_MASK) == (b.word & CHAIN_MASK)


def level_chains(graph: Graph, level: int) -> list:
    """Maximal chains of the network with class <= level, as lists of (link, entry end)."""
    links = graph.links
    near = {n: [(i, e) for i, e in inc if links[i].cls <= level] for n, inc in graph.at.items()}

    def through(node):
        inc = near[node]
        if len(inc) != 2 or inc[0][0] == inc[1][0]:
            return False
        (i0, e0), (i1, e1) = inc
        return _continues(graph, links[i0], 1 - e0, links[i1], e1)

    seen, out = set(), []
    for start, link in links.items():
        if link.cls > level or start in seen:
            continue
        cur, end, ring = start, 0, False
        while through(links[cur].node(end)):            # back to the start of the chain
            nxt, e = next((i, e) for i, e in near[links[cur].node(end)] if i != cur)
            if nxt == start:
                ring = True
                break
            cur, end = nxt, 1 - e
        chain = [(cur, end)]
        seen.add(cur)
        entry = end
        while True:
            node = links[cur].node(1 - entry)
            if not through(node):
                break
            nxt, e = next((i, e) for i, e in near[node] if i != cur)
            if nxt in seen:
                break
            cur, entry = nxt, e
            chain.append((cur, entry))
            seen.add(cur)
        if ring:
            continue
        # a link that leaves the tile is not part of a chain
        if links[chain[0][0]].node(chain[0][1]) in graph.border:
            chain = chain[1:]
        if chain and links[chain[-1][0]].node(1 - chain[-1][1]) in graph.border:
            chain = chain[:-1]
        if chain:
            out.append(chain)
    return out


def wide_records(graph: Graph) -> list:
    """One record per chain end and level; where several levels give the same chain, the highest."""
    best = {}
    for level in range(8):
        for chain in level_chains(graph, level):
            if len(chain) < MIN_CHAIN_LINKS:
                continue
            (s, s_entry), (t, t_entry) = chain[0], chain[-1]
            inner = chain[1:-1]
            fwd = Wide(s, 1 - s_entry, t, t_entry, level, inner)
            back = Wide(t, t_entry, s, 1 - s_entry, level, [(i, 1 - e) for i, e in reversed(inner)])
            best[fwd.key] = fwd
            best[back.key] = back
    return sorted(best.values(), key=lambda r: (str(r.source), r.source_end, r.level))


def path_cost(graph: Graph, tables: CostTables, source, interior, target) -> int:
    """Cost of a chain as the disc stores it: cost per metre of each inner link plus a
    penalty per degree of bend, both from ETA-KOSTEN (docs/archive/LOCAL-COST-FORMULA.md).
    ``source`` and ``target`` are (link, entry end)."""
    if interior and all(graph.links[i].run for i, _ in interior):
        # higher levels: the sum of the runs' stored costs, no bend penalty between them
        # (MO00, CZ00, BE0A, FR9E level 2: equal up to the base-4 rounding)
        return int(round(sum(graph.links[i].run[1] for i, _ in interior)))
    linear = sum(graph.length(i) * tables.primaryValues[CostTables.primary_index(graph.links[i].word)]
                 for i, _ in interior)
    seq = [source] + list(interior) + [target]
    headings = [graph.heading(i, e) for i, e in seq]
    bend = sum(abs((b - a + 180) % 360 - 180) for a, b in zip(headings, headings[1:]))
    return int(round(linear + tables.auxiliaryValues[graph.links[source[0]].cls] * bend))


def encode_base4(value: int) -> int:
    """Nearest 15-bit code ``mantissa << (2 * exponent)`` with the smallest exponent."""
    exponent = 0
    while (value + (1 << (2 * exponent)) // 2) >> (2 * exponent) > 0xFFF:
        exponent += 1
    if exponent > 7:
        return 0x7FFF
    return (exponent << 12) | ((value + ((1 << (2 * exponent)) // 2 if exponent else 0)) >> (2 * exponent))


def summary_word(graph: Graph, record: Wide) -> int:
    """First extra word of a wide record: level, direction and class bits of the source,
    speed category of the mean speed over the inner links, and bit 8 when all of them have attribute bit 19."""
    src = graph.links[record.source]
    inner = [graph.links[i] for i, _ in record.interior]
    total = sum(graph.length(l.id) for l in inner)
    hours = sum(graph.length(l.id) / SPEED_KMH[(l.word >> 5) & 7] for l in inner)
    mean = total / hours if hours else SPEED_KMH[(src.word >> 5) & 7]
    speed = next((i for i, limit in enumerate(SPEED_LIMITS) if mean > limit), 7)
    word = record.level | (src.word & 0x1C18) | (speed << 5)
    if inner and all(l.word & 0x80000 for l in inner):
        word |= 0x100
    return word


def wide_words(graph: Graph, tables: CostTables, record: Wide) -> list:
    """The three extra words of a wide record: summary, cost, length in metres."""
    src = (record.source, 1 - record.source_end)
    tgt = (record.target, record.target_end)
    length = int(round(sum(graph.length(i) for i, _ in record.interior)))
    return [summary_word(graph, record), encode_base4(path_cost(graph, tables, src, record.interior, tgt)),
            encode_base4(length)]


# -- short records: junction manoeuvres -------------------------------------------

@dataclass
class Short:
    source: object
    source_end: int
    target: object
    target_end: int
    direction: int                      # 1 = the path runs source -> target, 2 = target -> source, 0 = both
    code: int                           # index into RATIO_TABLE
    path: list                          # internal links, in driving order
    u_turn: bool = False

    @property
    def key(self):
        return (self.source, self.source_end, self.target, self.target_end, self.direction)

    @property
    def control(self) -> int:
        """Record header bits 0-12 (bits 13/14 belong to the list encoding)."""
        if self.u_turn and self.source == self.target:
            fields = (0, 1)
        else:
            fields = (self.direction, self.direction)
        return (0x1000 if self.u_turn else 0) | (fields[0] << 10) | 0x200 | (fields[1] << 6) \
            | (self.source_end << 5) | 0x10 | self.code


def ratio_code(path_m: float, straight_m: float) -> int:
    ratio = 2.0 * path_m / max(MIN_STRAIGHT_M, straight_m)
    return min(range(16), key=lambda c: abs(RATIO_TABLE[c] - ratio))


def junctions(graph: Graph) -> list:
    """Connected groups of internal links, as sets of link ids."""
    seen, out = set(), []
    for start, link in graph.links.items():
        if start in seen or not link.internal:
            continue
        group, stack = {start}, [start]
        seen.add(start)
        while stack:
            cur = graph.links[stack.pop()]
            for node in (cur.a, cur.b):
                for i, _ in graph.at[node]:
                    if i not in seen and graph.links[i].internal:
                        seen.add(i)
                        group.add(i)
                        stack.append(i)
        out.append(group)
    return out


def _paths(graph: Graph, group: set, start):
    """Simple legal paths inside a junction from ``start``: yields (end node, [links])."""
    stack = [(start, [], {start})]
    while stack:
        node, path, visited = stack.pop()
        if path:
            yield node, path
        for i, e in graph.at[node]:
            if i not in group or i in path or travel(graph.links[i].word, e) in (-1, 2):
                continue
            nxt = graph.links[i].node(1 - e)
            if nxt == start and len(path) >= 1:
                if all(graph.links[j].pair and graph.links[j].pair[0] & PAIR_INTERNAL for j in path + [i]):
                    yield nxt, path + [i]           # all the way round a roundabout: a U-turn
            elif nxt not in visited:
                stack.append((nxt, path + [i], visited | {nxt}))


def _uses_forbidden(graph: Graph, source, start, path: list, target) -> bool:
    """Whether driving source -> path -> target makes a forbidden turn."""
    node, prev = start, source
    for i in path + [target]:
        if (node, prev, i) in graph.forbidden:
            return True
        link = graph.links[i]
        node = link.b if link.a == node else link.a
        prev = i
    return False


def short_records(graph: Graph) -> list:
    """Two records (one at each link) for every legal way through a junction."""
    best = {}
    for group in junctions(graph):
        if len(group) > MAX_JUNCTION_LINKS:
            continue
        nodes = {n for i in group for n in (graph.links[i].a, graph.links[i].b)}
        for start in nodes:
            entries = [(i, e) for i, e in graph.at[start]
                       if i not in group and travel(graph.links[i].word, 1 - e) in (0, 1)]
            if not entries:
                continue
            for end, path in _paths(graph, group, start):
                length = sum(graph.length(i) for i in path)
                for t, t_end in graph.at[end]:
                    if t in group or travel(graph.links[t].word, t_end) not in (0, 1):
                        continue
                    for s, s_end in entries:
                        if end == start and (s, s_end) != (t, t_end):
                            continue                # a full circle is only stored as a U-turn
                        key = (s, s_end, t, t_end)
                        if graph.forbidden and _uses_forbidden(graph, s, start, path, t):
                            continue
                        if key not in best or length < best[key][0]:
                            best[key] = (length, path)
    out = []
    for (s, s_end, t, t_end), (length, path) in best.items():
        code = ratio_code(length, graph.distance(graph.links[s].node(s_end), graph.links[t].node(t_end)))
        if s == t and s_end == t_end:
            out.append(Short(s, s_end, t, t_end, 1, code, path, u_turn=True))
            continue
        back = best.get((t, t_end, s, s_end))
        if back is not None and set(back[1]) == set(path):
            out.append(Short(s, s_end, t, t_end, 0, code, path))     # the same links both ways: one record
            continue
        out.append(Short(s, s_end, t, t_end, 1, code, path))
        out.append(Short(t, t_end, s, s_end, 2, code, path))
    return sorted(out, key=lambda r: (str(r.source), r.source_end, str(r.target), r.direction))


# -- tail words --------------------------------------------------------------------

@dataclass
class TailRecord:
    """One record as stored: ``control`` is header bits 0-12, ``extra`` the three words of a
    wide record (else empty), ``target`` the byte offset of the target link in its vector
    block, ``block`` the block ordinal when the target is in another block."""
    control: int
    extra: list
    target: int
    target_end: int
    block: Optional[int] = None


WIDE_CONTROL = 0x0700


def encode_tail(to_group: list, from_group: list) -> tuple:
    """Local tail words and payload mode for the records at a link's "to" end and "from" end
    (the order of storage). Every word but the last carries bit 15."""
    records = list(to_group) + list(from_group)
    if not records:
        return [], 0
    words = []
    for n, r in enumerate(records):
        if not (20 <= r.target <= 0x7FFE and r.target % 2 == 0 and r.control & ~0x1FFF == 0):
            raise ValueError("local record out of range")
        head = r.control | (0x2000 if r.block is not None else 0) | (0x4000 if n + 1 < len(records) else 0)
        words += [head] + [w & 0x7FFF for w in r.extra] + [r.target | (1 - r.target_end)]
        if r.block is not None:
            words.append(r.block)
    words = [w | 0x8000 for w in words[:-1]] + [words[-1]]
    return words, (1 if from_group else 0) | (2 if to_group else 0)


# -- comparison with a disc -------------------------------------------------------

def disc_records(decoded) -> tuple:
    """Records of a decoded tile as (wide, short): wide maps (source, source end, target,
    target end) to the three extra words; short maps the same key plus the direction field
    to the control word."""
    by_link = {}
    for e in decoded.edges:
        refs = (e.attributeDecoding or {}).get("localReferences") or []
        by_link[e.recordOffset] = [r if isinstance(r, dict) else r.to_json() for r in refs]
    wide, short = {}, {}
    for source, refs in by_link.items():
        for r in refs:
            target, target_end = r["resolvedTargetByteOffset"], 1 - r["targetLowBit"]
            if r["prefixValues"]:
                ends = {1 - q["targetLowBit"] for q in by_link.get(target, ())
                        if q["prefixValues"] and q["resolvedTargetByteOffset"] == source}
                if len(ends) == 1:
                    wide[(source, ends.pop(), target, target_end)] = list(r["prefixValues"])
            else:
                control = r["controlWord"]
                short.setdefault((source, (control >> 5) & 1, target, target_end, (control >> 10) & 3), control)
    return wide, short


def compare(decoded, tables: Optional[CostTables] = None, level: int = 1, restrictions: bool = False) -> dict:
    """How well the generated records of a tile match the ones on the disc."""
    graph = Graph.from_decoded(decoded, level, restrictions)
    wide, short = disc_records(decoded)
    gen_wide = {r.key: r for r in wide_records(graph)}
    gen_short = {r.key: r for r in short_records(graph)}
    both = set(wide) & set(gen_wide)
    res = {"wide_disc": len(wide), "wide_generated": len(gen_wide), "wide_both": len(both),
           "wide_level_equal": sum(1 for k in both if wide[k][0] & 7 == gen_wide[k].level)}
    summary = length = cost = 0
    for k in both:
        words = wide_words(graph, tables, gen_wide[k]) if tables else None
        if words is None:
            continue
        summary += words[0] == wide[k][0]
        stored_len, stored_cost = decode_base4(wide[k][2]), decode_base4(wide[k][1])
        length += abs(decode_base4(words[2]) - stored_len) <= max(2, 0.05 * stored_len)
        cost += abs(decode_base4(words[1]) - stored_cost) <= max(64, 0.05 * stored_cost)
    if tables:
        res.update(wide_summary_equal=summary, wide_length_close=length, wide_cost_close=cost)
    turns = {k: v for k, v in short.items() if k[0] == k[2] and k[1] == k[3]}
    plain = {k: v for k, v in short.items() if (v >> 6) & 3 == k[4] and k not in turns}
    gen_plain = {k for k, r in gen_short.items() if not (r.u_turn and r.source == r.target)}
    gen_turns = {k[:4] for k, r in gen_short.items() if r.u_turn and r.source == r.target}
    both_s = set(plain) & gen_plain
    res.update(short_disc=len(plain), short_generated=len(gen_plain), short_both=len(both_s),
               short_code_equal=sum(1 for k in both_s if plain[k] & 15 == gen_short[k].code),
               short_other_disc=len(short) - len(plain) - len(turns),
               u_turn_disc=len(turns), u_turn_generated=len(gen_turns),
               u_turn_both=len({k[:4] for k in turns} & gen_turns))
    return res
