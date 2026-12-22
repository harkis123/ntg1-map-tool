"""Letter indexes of destination entry's long lists (``ntg1/lit_update.PagedList``), without a disc."""
from __future__ import annotations

import unittest

from ntg1 import lit_update as lu
from ntg1.lit import TokenTable
from ntg1.lit_records import Block, Field, Record, Ref


def session(records: list) -> lu.Session:
    """A session of one block with these records, enough to read and change its lists."""
    s = object.__new__(lu.Session)
    entry = 0
    for r in records:
        r.entry = entry
        entry += 1 + len(r.items)
    s.first = s.last = 5
    s.blocks = {5: Block(5, entry, 0, 24, 0, 0, TokenTable({}, 0), records + [Record(lu.END, entry=entry)])}
    s.where = {id(r): 5 for r in s.blocks[5].records}
    s.raws, s.holder, s.changed, s.exact, s.list_of = {}, {}, {}, {}, {}
    s.key = lu.collation_key
    s.old = lu._Entries()
    s.old.add(5, s.blocks[5].records)
    return s


def page(names: list, flag: int = 0) -> Record:
    return Record(lu.PAGE, [Field(56, 0, flag), Field(102, 0, Ref(5, 0))],
                  [[Field(53, 0, 0), Field(59, 0, n.encode()), Field(60, 0, Ref(9, 0))] for n in names])


def index(prefix: str, count: int, first: int, letters: list) -> Record:
    fields = [Field(56, 0, 0 if prefix else 1), Field(102, 0, Ref(5, 0)), Field(101, 0, count)]
    if prefix:
        fields.append(Field(81, 0, prefix.encode()))
    return Record(lu.INDEX, fields + [Field(45, 0, Ref(5, first))],
                  [[Field(83, 0, ord(c) if c else b""), Field(60, 0, Ref(5, e))] for c, e in letters])


class IndexTests(unittest.TestCase):
    def test_an_index_that_skips_letters(self):
        """Vilnius: the letter M under ``KEL`` leads to the index of ``KELMIJOS SODU ``, all
        that its 60 names have in common."""
        sodu = sorted(("KELMIJOS SODU %d-OJI GATVE" % n for n in range(1, 61)), key=lu.collation_key)
        digits = sorted({n[14] for n in sodu})
        head, kelio = index("", 61, 0, []), page(["KELIO GATVE"])
        nested, pages = index("KELMIJOS SODU ", 60, 0, []), [page([n for n in sodu if n[14] == c]) for c in digits]
        s = session([head, kelio, nested] + pages)
        lst = lu.PagedList(s, Ref(5, 0))
        letters = [letters for _, _, _, letters in lst.index_content()]
        self.assertIs(letters[0][0][1][0], kelio)       # K has no index of its own here: its first name's page
        self.assertEqual([(chr(c), t[0]) for c, t in letters[1]], list(zip(digits, pages)))
        kelio.items[0][1].value = b"KALNO GATVE"        # K, then: A its page, E the index below KELM...
        s.raws.clear()
        head.fields.insert(3, Field(81, 0, b"K"))
        under = {chr(c): t[0] for c, t in lst.index_content()[0][3]}
        self.assertIs(under["A"], kelio)
        self.assertIs(under["E"], nested)

    def test_a_name_that_is_the_prefix(self):
        """Poland's towns: ``BOR`` stands under the empty letter, always by its name."""
        names = page(["BOR", "BOR ZAPILSKI", "BORKI"])                  # entries 4-7
        nested = index("BOR", 3, 5, [("", 5), (" ", 6), ("K", 7)])      # entries 0-3
        s = session([nested, names])
        lst = lu.PagedList(s, Ref(5, 0))
        self.assertTrue(lst.index_matches())
        self.assertEqual([letter for letter, _ in lst.index_content()[0][3]], [b"", 32, ord("K")])


class GroupTests(unittest.TestCase):
    """A name or a member of a locality's set that stands for several street records."""

    def test_a_group_names_its_records_or_is_followed_by_them(self):
        street = lambda x: Record(lu.STREET, [Field(34, 0, (x, 0)), Field(85, 0, 0)])
        a, b, c, d = street(1), street(2), street(3), street(4)
        named = Record(lu.GROUP, [Field(69, 0, 2)], [[Field(87, 0, Ref(5, 0))], [Field(87, 0, Ref(5, 7))]])
        followed = Record(lu.GROUP, [Field(69, 0, 2), Field(87, 0, Ref(5, 6))])
        s = session([a, named, street(9), followed, b, c, d])       # entries 0, 1-3, 4, 5, 6, 7, 8
        commune = object.__new__(lu.Commune)
        commune.s = s
        self.assertEqual([r.entry for r in commune._records(Ref(5, 1))], [0, 7])
        self.assertEqual([r.entry for r in commune._records(Ref(5, 5))], [6, 7])


if __name__ == "__main__":
    unittest.main()
