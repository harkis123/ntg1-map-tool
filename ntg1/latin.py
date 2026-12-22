"""OSM names in the Latin letters the disc spells with.

The disc's street names are upper-case ASCII (accents dropped: "NAMESTI MIRU"). The
folding everywhere was Unicode NFKD with the non-ASCII rest dropped, which loses a
name in another script entirely and the Latin letters that do not decompose. In
region 6 that left most of Serbia's and all of North Macedonia's streets without a
name: OSM writes them in Cyrillic (Dec 12, Balkans build). ``to_latin`` first
transliterates Cyrillic (Serbian and Macedonian as their Latin alphabets write it,
the other letters as Bulgarian and Russian are usually romanized) and spells out the
Latin letters that have no decomposition (Đ, ß, Ł, Ø, Æ…); ``fold`` then drops the
accents.

V19 spells the Balkan countries in upper-case ASCII with digraphs (Dec 12, every
ZE-NAMEN of CS, BA, HR, MK, AB): Serbia, Bosnia, Croatia Đ as DJ, Dž as DZ, Č Ć C,
Š S, Ž Z (DJURE DJAKOVICA, DZORDZA VASINGTONA); North Macedonia as its Latin
alphabet romanizes, Ж ZH, Ч CH, Ш SH, Џ DZH, Ќ KJ, Ѓ GJ (ALEKSANDAR TURUNDZHEV,
PCHINJSKI, VLAHOVIKJ). Which one a Cyrillic name takes is the country's
(``style_for``: the tile's or the destination-entry country's code). Germany keeps
Ä Ö Ü and writes ß as SS, Denmark keeps Æ Ø Å, Poland drops every accent and Ł is L.
"""
from __future__ import annotations

import contextlib
import unicodedata

_CYRILLIC = {
    # Serbian (Gaj's alphabet) and Macedonian
    "А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Ђ": "Đ", "Е": "E", "Ж": "Ž", "З": "Z",
    "И": "I", "Ј": "J", "К": "K", "Л": "L", "Љ": "Lj", "М": "M", "Н": "N", "Њ": "Nj", "О": "O",
    "П": "P", "Р": "R", "С": "S", "Т": "T", "Ћ": "Ć", "У": "U", "Ф": "F", "Х": "H", "Ц": "C",
    "Ч": "Č", "Џ": "Dž", "Ш": "Š", "Ѓ": "Gj", "Ѕ": "Dz", "Ќ": "Kj",
    # Bulgarian, Russian, Ukrainian, Belarusian
    "Й": "J", "Щ": "Sht", "Ъ": "A", "Ь": "", "Ю": "Ju", "Я": "Ja", "Ы": "Y", "Э": "E", "Ё": "E",
    "Є": "Je", "І": "I", "Ї": "Ji", "Ґ": "G", "Ў": "U",
}
_CYRILLIC.update({k.lower(): v.lower() for k, v in list(_CYRILLIC.items())})

# Latin letters that NFKD does not take apart
_LETTERS = {
    "Đ": "Dj", "đ": "dj", "Ð": "D", "ð": "d", "ß": "ss", "ẞ": "SS", "Ł": "L", "ł": "l",
    "Ø": "O", "ø": "o", "Æ": "AE", "æ": "ae", "Œ": "OE", "œ": "oe", "Þ": "TH", "þ": "th",
    "ı": "i", "Ħ": "H", "ħ": "h", "Ŧ": "T", "ŧ": "t", "Ŋ": "NG", "ŋ": "ng", "ĸ": "k",
}

_TABLE = {ord(k): v for k, v in {**_CYRILLIC, **_LETTERS}.items()}
# a transliterated letter that is itself one of the special Latin letters (Ђ -> Đ)
_TABLE.update({ord(k): v.translate({ord(a): b for a, b in _LETTERS.items()})
               for k, v in _CYRILLIC.items()})


# North Macedonia: the letters where its romanization differs from the Serbian one
_MACEDONIAN = {"Ж": "Zh", "Ч": "Ch", "Ш": "Sh", "Џ": "Dzh", "Ќ": "Kj", "Ѓ": "Gj", "Ѕ": "Dz", "Ц": "C"}
_MACEDONIAN.update({k.lower(): v.lower() for k, v in list(_MACEDONIAN.items())})
_TABLES = {"sr": _TABLE, "mk": {**_TABLE, **{ord(k): v for k, v in _MACEDONIAN.items()}}, "lt": _TABLE}
# country code -> style; every other country: "sr". "lt" romanizes like it and has rules
# of its own for street names (``lithuanian``)
STYLE_OF = {"MK": "mk", "LT": "lt"}
EXACT = {"lt"}                          # styles whose names compare word for word (``model_osm.normalize_name``)
_STYLE = ["sr"]


def current_style() -> str:
    """The style of the country whose names are being read (``style_for``)."""
    return _STYLE[-1]


@contextlib.contextmanager
def style_for(country: str):
    """Cyrillic names inside the block are romanized as ``country`` (a two-letter disc
    code such as "MK", or a tile code such as "MK03") does it."""
    _STYLE.append(STYLE_OF.get((country or "")[:2].upper(), "sr"))
    try:
        yield
    finally:
        _STYLE.pop()


def to_latin(text: str, style: str = None) -> str:
    """``text`` with Cyrillic transliterated and the undecomposable Latin letters spelled
    out; accents stay (``fold`` drops them). A digraph from an upper-case letter is upper
    case where the next letter is too (ЉУБЕ -> LJUBE, Љубе -> Ljube)."""
    table = _TABLES[style or _STYLE[-1]]
    out = []
    for i, ch in enumerate(text):
        t = table.get(ord(ch), ch)
        if len(t) > 1 and t[0].isupper() and i + 1 < len(text) and text[i + 1].isupper():
            t = t.upper()
        out.append(t)
    return "".join(out)


def fold(text: str, style: str = None) -> str:
    """``text`` in ASCII: ``to_latin``, then the accents dropped (whatever is left that
    is not ASCII, such as Greek, is dropped too)."""
    return unicodedata.normalize("NFKD", to_latin(text, style)).encode("ascii", "ignore").decode()
