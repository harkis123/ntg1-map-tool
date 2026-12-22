"""Lithuanian street names: as OpenStreetMap writes them and as the disc does.

V19 writes the type of a street out and keeps the hyphens and the dots of initials:
``VILNIAUS GATVE``, ``KELMIJOS SODU 1-OJI GATVE``, ``J. BASANAVICIAUS GATVE``. That holds for
all 7,934 street texts of its 21 tiles, and destination entry has the same texts, letter
for letter. No name has a comma or its type in front. OSM abbreviates the type
(``Vilniaus g.``; 15,800 of the 16,600 names of the extract of December 2026).

``model_osm.normalize_name`` leaves out words of one or two characters. In Lithuanian names
those are the type (``g.``), the number (78 streets from ``Kelmijos Sodų 1-oji g.`` to
``78-oji g.``) and the initials (``S. Nėries g.`` is a poet, ``Neries g.`` a river). So here
every word counts, the type counts as written out and an ordinal as its number.

Used where the names are Lithuania's (``latin.style_for``: a tile ``LT..``, or the country of
destination entry); every other country keeps its own rule.
"""
from __future__ import annotations

import re

from .latin import fold

# the abbreviations of OSM and of the national address register -> the disc's word. All but
# BULVARAS are the last word of street names in V19
TYPES = {"G": "GATVE", "PR": "PROSPEKTAS", "PL": "PLENTAS", "AL": "ALEJA", "SKG": "SKERSGATVIS", "A": "AIKSTE",
         "KEL": "KELIAS", "TAK": "TAKAS", "AKLG": "AKLIGATVIS", "APLINKL": "APLINKKELIS", "KRANT": "KRANTINE",
         "SKV": "SKVERAS", "BUL": "BULVARAS", "K": "KAIMAS", "VS": "VIENSEDIS"}

# 1-oji, 3-ioji, 9-ojo, 16-osios, 1-asis; also 1oji and 1 -oji
_ORDINAL = re.compile(r"\b(\d+)\s*-?\s*(I?(?:OJI|OJO|OSIOS|ASIS))\b")


def in_full(name: str) -> str:
    """``name`` in ASCII capitals with the type of the street written out: an abbreviation
    at the end, or a lower-case one in front (``g. Vilniaus``; a capital there is an
    initial, ``A. Jakšto g.``), which goes to the end as the disc has it."""
    words = fold(name).split()
    if len(words) > 1:
        first, last = words[0], words[-1]
        if last.endswith(".") and last[:-1].upper() in TYPES:
            words[-1] = TYPES[last[:-1].upper()]
        elif first.endswith(".") and first.islower() and first[:-1].upper() in TYPES:
            words = words[1:] + [TYPES[first[:-1].upper()]]
    return " ".join(words).upper()


def street_key(name: str) -> str:
    """What ``normalize_name`` gives for a Lithuanian name: every word of it, the type in
    full, an ordinal as its number (``1-oji``, ``1oji`` and ``1 -oji`` are 1)."""
    return " ".join(sorted(re.findall(r"[A-Z0-9]+", _ORDINAL.sub(r"\1", in_full(name)))))


def disc_text(name: str) -> str:
    """``name`` as V19 would write it (``street_names.disc_text``): capitals without
    accents, the type in full, ordinals with their hyphen."""
    text = _ORDINAL.sub(r"\1-\2", in_full(name))
    text = "".join(c if c.isalnum() or c in " .-,/()&" else " " for c in text)
    return " ".join(w for w in text.split() if w.strip("-"))


# the last letters of a village's name -> what the disc has for them in the name of its road
_GENITIVE = (("CIAI", "CIU"), ("AI", "U"), ("AS", "O"), ("TIS", "CIO"), ("TYS", "CIO"), ("DIS", "DZIO"), ("DYS", "DZIO"),
             ("JIS", "JO"), ("JYS", "JO"), ("IS", "IO"), ("IS", "IES"), ("YS", "IO"), ("YS", "IU"), ("US", "AUS"),
             ("TES", "CIU"), ("DES", "DZIU"), ("ES", "IU"), ("OS", "U"), ("A", "OS"), ("E", "ES"))
_VILLAGE = {"KAIMAS", "VIENSEDIS", "MIESTELIS"}


def is_village_road(text: str, village: str) -> bool:
    """Whether ``text`` is what V19 calls the road of a village without street names: the
    village's name in the genitive and ``KAIMAS`` or ``VIENSEDIS``, as ``MOZURU KAIMAS`` for
    MOZURAI (both as the disc spells them)."""
    words, name = text.split(), village.split()
    if len(words) < 2 or words[-1] not in _VILLAGE or not name:
        return False
    number = name[-1:] if len(name) > 1 and set(name[-1]) <= set("IV") else []     # ANTAKALNIS II
    if number:
        name = name[:-1]
    if words[-1 - len(number):-1] != number:
        return False
    stem, last = words[:len(words) - 1 - len(number)], name[-1]
    return stem[:-1] == name[:-1] and any(
        last.endswith(a) and stem[-1] == last[:len(last) - len(a)] + b for a, b in _GENITIVE)
