"""Street names in search order with their ID references (ntg1/name_order.py)."""
from __future__ import annotations

import unittest
from struct import unpack_from

from tests.support import require_iso

from ntg1 import name_order as no
from tests.test_osm_house_numbers import _section


class RuleTests(unittest.TestCase):
    def test_trailer_codes(self):
        self.assertEqual(no.decode_trailer(b"\x80\x81\x02"), [0, 1, 2])         # the Vatican's name 22
        self.assertEqual(no.encode_trailer([2, 0, 1, 1]), b"\x80\x81\x02")
        self.assertIsNone(no.encode_trailer([]))
        for blocks in ([5], [125, 126, 381, 382, 32767], [0, 200, 40000 & 0x7FFF]):
            raw = no.encode_trailer(blocks)
            self.assertEqual(no.decode_trailer(raw), sorted(set(blocks)))
            self.assertEqual(no._trailer_end(raw + b"\x55", 0), len(raw))

    def test_with_trailers(self):
        recs = [no.NameRecord("A", 1, False, None, b"\x04"), no.NameRecord("B", 1, False, None, None),
                no.NameRecord("C", 1, False, None, b"\x84\x08")]
        out = no.with_trailers(recs, {1: {12, 9}, 2: {14}})
        self.assertEqual([r.trailer for r in out], [None, b"\x89\x0c", b"\x0e"])
        self.assertEqual([r.text for r in out], ["A", "B", "C"])

    def test_order_and_renumber(self):
        recs = [no.NameRecord("B", 0, False, 2, None, no.NO_PARENT),
                no.NameRecord("A", 0, False, None, b"\x01", 1 << 18 | 0),
                no.NameRecord("C", 0, True, None, None, 2 << 18 | no.NO_PARENT)]
        perm = no.order(recs)
        self.assertEqual(perm, [1, 0, 2])
        new = no.renumber(recs, perm)
        self.assertEqual([r.text for r in new], ["A", "B", "C"])
        self.assertEqual(new[1].tag, 2)                     # B's tag C keeps ID 2
        self.assertEqual(new[0].parent, 1 << 18 | 1)        # A's parent B moved to 1
        self.assertEqual(new[2].parent, 2 << 18 | no.NO_PARENT)

    def test_aux_value(self):
        self.assertEqual(no.remap_aux_value(0x87510002, 0x751, [5, 6, 7]), 0x87510007)
        self.assertEqual(no.remap_aux_value(0x84890002, 0x751, [5, 6, 7]), 0x84890002)

    def test_reorder_house_numbers_keeps_aliases(self):
        group = bytes([0x01, 5, 0x40, 0x10, 0x00])
        sec = _section([group, b"\x00\x00", b""])
        # names 0, 1 (alias of 0), 2 -> new order 2, 0, 1 ... keep alias right after
        new = no.reorder_house_numbers(sec, [1, 2, 0])
        count, t_off = unpack_from(">2I", new, 24)
        p_off = unpack_from(">I", new, 40)[0]
        bounds = [int.from_bytes(new[t_off + 3 * i:t_off + 3 * i + 3], "big") for i in range(count)]
        recs = [new[p_off + bounds[i]:p_off + bounds[i + 1]] for i in range(count - 1)]
        self.assertEqual(recs, [b"", group, b"\x00\x00"])
        new = no.reorder_house_numbers(sec, [0, 2, 1])      # a name sorted in between
        recs = [new[p_off + int.from_bytes(new[t_off + 3 * i:t_off + 3 * i + 3], "big"):
                    p_off + int.from_bytes(new[t_off + 3 * i + 3:t_off + 3 * i + 6], "big")] for i in range(3)]
        self.assertEqual(recs[2], b"\x00\x01")


class DiscTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        require_iso()
        from tests.support import disc
        cls.disc = disc()

    def test_monaco_names_round_trip(self):
        from ntg1.names import NameDecoder
        m = next(x for x in self.disc.members if x.name == "ED722_MO00_1.xac")
        secs = self.disc.inspect(m).sections
        read = lambda n: self.disc.read(m.offset + next(s for s in secs if s.name == n).offset,
                                        next(s for s in secs if s.name == n).size)[20:]
        ze, mmi = read("ZE-NAMEN"), read("ZE-NAMEN-MMI")
        recs = no.read_parents(mmi, no.read_names(ze))
        perm = no.order(recs)
        self.assertEqual(perm, list(range(286)))            # the disc is in collation order

        class S:
            name = "ZE-NAMEN"
        key = lambda r: (r["text"], r["tag"], r["trailer"], r["area"])
        new = no.write_names(ze, recs)
        self.assertEqual([key(r) for r in NameDecoder.decode_all(new, S)], [key(r) for r in NameDecoder.decode_all(ze, S)])
        words = lambda p: p[unpack_from(">I", p, 20)[0] - 20:][:2 * 286]
        self.assertEqual(words(new), words(ze))              # reuse counts as the vendor's
        self.assertEqual(no.stale_trailers(ze), [])        # trailer = the blocks of the name's links
        blocks = no.association_blocks(ze)
        self.assertEqual([r.trailer for r in no.with_trailers(recs, blocks)], [r.trailer for r in recs])
        mm = no.write_mmi(mmi, recs, no.catalog(ze), perm, 0x751)
        self.assertEqual(mm[40:40 + 3 * 286], mmi[40:40 + 3 * 286])
        self.assertEqual(no.aux_table(mm), no.aux_table(mmi))

    def test_dictionary_starts_where_the_vendors_does(self):
        """An odd number of names: two bytes 0 between the words and the dictionary."""
        odd = {}
        for m in self.disc.members:
            if not m.name.startswith("ED722_L") or not m.name.endswith("_1.xac"):
                continue
            s = next(x for x in self.disc.inspect(m).sections if x.name == "ZE-NAMEN")
            ze = self.disc.read(m.offset + s.offset, s.size)[20:]
            count, dictionary = unpack_from(">I", ze, 16)[0], unpack_from(">I", ze, 32)[0]
            new = no.write_names(ze, no.read_names(ze))
            self.assertEqual(unpack_from(">I", new, 32)[0], dictionary, m.name)
            self.assertEqual(dictionary % 4, 0, m.name)
            odd[count % 2] = odd.get(count % 2, 0) + 1
        self.assertGreater(min(odd[0], odd[1]), 5)


if __name__ == "__main__":
    unittest.main()
