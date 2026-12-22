"""Meaning of XAC link attributes (ROADMAP M4), established by matching against OpenStreetMap.

A link's attributes come from ``attributes.AttributeDecoder``: a 32-bit word
(an entry of the 2,048-word ``ATTRIBUTE`` dictionary in ``ED722.xah``, with
optional overrides of its high or low half), optional *pair words* (present
when bit 30 is set) and an optional *list* (bit 29). The meanings below were
measured on 86,703 links of Monaco and Luxembourg matched to OSM ways
(``ntg1/osm_match.py``, docs/ATTRIBUTES.md). "Measured" means the rate on
links with the OSM property against the rate on comparable links without it;
nothing here comes from vendor documentation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

# Bits of the expanded attribute word that were 0 on every matched link.
ZERO_BITS = (31, 28, 27, 26, 23, 22, 21, 20, 18, 15, 14)

# NAVTEQ-style speed categories: value in bits 7-5 is the category - 1.
SPEED_CATEGORY_KMH = {1: (131, None), 2: (101, 130), 3: (91, 100), 4: (71, 90), 5: (51, 70),
                      6: (31, 50), 7: (11, 30), 8: (0, 10)}


@dataclass
class LinkAttributes:
    word: int
    direction: str            # "both", "forward" (stored from->to only), "backward",
                              # "closed" (no vehicles: footways, steps, pedestrian zones)
    speed_category: int       # 1 (fastest) .. 8, from bits 7-5 (+1)
    ramp: bool                # bit 10
    controlled_access: bool   # bit 12 clear (motorways)
    dual_carriageway: bool    # bit 13
    carries_both_directions: bool  # bit 16: two-way, or one carriageway of a road that is
    multi_lane: bool          # bit 17
    high_speed: bool          # bit 19
    class_code: int           # bits 29, 25, 24 as a 3-bit number (see docs/ATTRIBUTES.md)
    local_code: int           # bits 2, 1, 0
    has_pair_words: bool      # bit 30
    has_list: bool            # bit 29
    roundabout: Optional[bool] = None   # pair word 0 bit 8
    tunnel: Optional[bool] = None       # pair word 0 bit 11
    bridge: Optional[bool] = None       # pair word 0 bit 10 (weaker)
    unpaved: Optional[bool] = None      # pair word 0 bit 1 (also private/service roads)
    ramp_pair: Optional[bool] = None    # pair word 1 bit 7
    ferry: Optional[bool] = None        # pair word 1 bit 10 (the unit's route option)

    @property
    def speed_kmh(self) -> tuple:
        return SPEED_CATEGORY_KMH.get(self.speed_category, (None, None))


def decode(word: int, pair: Sequence[int] = ()) -> LinkAttributes:
    """Named fields of an expanded attribute word (and its pair words, if any)."""
    b = lambda n: (word >> n) & 1
    direction = {(0, 0): "both", (1, 0): "forward", (0, 1): "backward", (1, 1): "closed"}[(b(3), b(4))]
    a = LinkAttributes(
        word=word, direction=direction, speed_category=((word >> 5) & 7) + 1,
        ramp=bool(b(10)), controlled_access=not b(12), dual_carriageway=bool(b(13)),
        carries_both_directions=bool(b(16)), multi_lane=bool(b(17)), high_speed=bool(b(19)),
        class_code=(b(29) << 2) | (b(25) << 1) | b(24), local_code=word & 7,
        has_pair_words=bool(b(30)), has_list=bool(b(29)))
    if len(pair) >= 2:
        w0, w1 = pair[0], pair[1]
        a.roundabout = bool((w0 >> 8) & 1)
        a.tunnel = bool((w0 >> 11) & 1)
        a.bridge = bool((w0 >> 10) & 1)
        a.unpaved = bool((w0 >> 1) & 1)
        a.ramp_pair = bool((w1 >> 7) & 1)
        a.ferry = bool((w1 >> 10) & 1)
    return a


def speed_category_for_kmh(kmh: float) -> int:
    for cat, (lo, hi) in SPEED_CATEGORY_KMH.items():
        if kmh >= lo and (hi is None or kmh <= hi):
            return cat
    return 8


def osm_direction(tags: dict, along: bool) -> str:
    """Travel direction of an OSM way relative to a link stored in the same
    (``along``) or opposite direction: "both", "forward" or "backward"."""
    o = tags.get("oneway")
    if o in ("yes", "1", "true"):
        sign = 1
    elif o == "-1":
        sign = -1
    elif o in ("no", "false", "0"):
        sign = 0
    elif tags.get("junction") in ("roundabout", "circular") or tags.get("highway") in ("motorway", "motorway_link"):
        sign = 1
    else:
        sign = 0
    if sign == 0:
        return "both"
    return "forward" if (sign > 0) == along else "backward"
