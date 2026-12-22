"""Lithuanian street names: OSM's and the disc's spelling (ntg1/lithuanian.py)."""
from __future__ import annotations

import re
import unittest

from tests import support  # noqa: F401  (puts the repo on sys.path)

from ntg1 import lithuanian
from ntg1.latin import STYLE_OF, fold, style_for
from ntg1.model_osm import normalize_name
from ntg1.osm_country import COUNTRIES
from ntg1.street_names import disc_text, writable

# as OSM writes a name, as the disc (V19) does
PAIRS = [("Vilniaus g.", "VILNIAUS GATVE"), ("Gedimino pr.", "GEDIMINO PROSPEKTAS"), ("Savanorių pl.", "SAVANORIU PLENTAS"),
         ("Liepų al.", "LIEPU ALEJA"), ("Bažnyčios skg.", "BAZNYCIOS SKERSGATVIS"), ("Rotušės a.", "ROTUSES AIKSTE"),
         ("Vareikių kel.", "VAREIKIU KELIAS"), ("Vėjų aklg.", "VEJU AKLIGATVIS"), ("Neries krant.", "NERIES KRANTINE"),
         ("Pietinis aplinkl.", "PIETINIS APLINKKELIS"), ("Taikos skv.", "TAIKOS SKVERAS"), ("Treigių k.", "TREIGIU KAIMAS"),
         ("Svironių vs.", "SVIRONIU VIENSEDIS"), ("Kranto 3-ioji g.", "KRANTO 3-IOJI GATVE"),
         ("Kelmijos Sodų 11-oji g.", "KELMIJOS SODU 11-OJI GATVE"), ("Vasario 16-osios g.", "VASARIO 16-OSIOS GATVE"),
         ("Raudondvario 1-asis tak.", "RAUDONDVARIO 1-ASIS TAKAS"), ("9-ojo Forto g.", "9-OJO FORTO GATVE"),
         ("S. Dariaus ir S. Girėno g.", "S. DARIAUS IR S. GIRENO GATVE"), ("J. Tumo-Vaižganto g.", "J. TUMO-VAIZGANTO GATVE"),
         ("Pamolainių g. II-asis aklg.", "PAMOLAINIU G. II-ASIS AKLIGATVIS")]


def _general(s: str) -> str:
    """``normalize_name`` as it is for every other country (as it was before Lithuania's)."""
    return " ".join(sorted(w for w in re.findall(r"[A-Z0-9]+", fold(s).upper()) if len(w) > 2))


class LithuanianTests(unittest.TestCase):
    def test_osm_and_the_disc_have_one_key(self):
        with style_for("LT09"):                 # a tile; destination entry gives the country's code, "LT"
            for osm, disc in PAIRS:
                self.assertEqual(normalize_name(osm), normalize_name(disc), osm)
                self.assertEqual(disc_text(osm), disc)
                self.assertEqual(disc_text(disc), disc)
                self.assertTrue(writable(disc))
            keys = {normalize_name(osm) for osm, _ in PAIRS}
        self.assertEqual(len(keys), len(PAIRS))

    def test_numbers_tell_streets_apart(self):
        with style_for("LT"):
            keys = {normalize_name("Kelmijos Sodų %d-oji g." % n) for n in range(1, 79)}
            self.assertEqual(len(keys), 78)
            # an ordinal is its number, however its ending is written
            same = ["Rasos 3-ioji g.", "Rasos 3-oji g.", "Rasos 3ioji gatvė", "Rasos 3 -oji g.", "RASOS 3-IOJI GATVE"]
            self.assertEqual({normalize_name(s) for s in same}, {"3 GATVE RASOS"})
            self.assertEqual([disc_text(s) for s in same[2:4]], ["RASOS 3-IOJI GATVE", "RASOS 3-OJI GATVE"])
            self.assertNotEqual(normalize_name("Ilgižių I k."), normalize_name("Ilgižių II k."))
            self.assertNotEqual(normalize_name("Mažeikių 50-mečio g."), normalize_name("Mažeikių 100-mečio g."))

    def test_initials_tell_streets_apart(self):
        with style_for("LT"):
            self.assertNotEqual(normalize_name("K. Borutos g."), normalize_name("J. Borutos g."))
            self.assertNotEqual(normalize_name("S. Nėries g."), normalize_name("Neries g."))        # a poet, a river
            # a capital in front is an initial, not a type; a small letter there is the type
            self.assertEqual(normalize_name("A. Jakšto g."), "A GATVE JAKSTO")
            self.assertEqual(disc_text("G. Zemkalnio g."), "G. ZEMKALNIO GATVE")
            self.assertEqual(disc_text("g. Vilniaus"), "VILNIAUS GATVE")
            self.assertEqual(normalize_name("pr. Taikos"), normalize_name("TAIKOS PROSPEKTAS"))

    def test_a_type_alone_or_inside_a_name_stays(self):
        with style_for("LT"):
            self.assertEqual(disc_text("Via Baltica"), "VIA BALTICA")       # not turned round as an Italian name
            self.assertEqual(disc_text("g."), "G.")
            self.assertEqual(disc_text("Kaunas – Vilnius - Minskas"), "KAUNAS VILNIUS MINSKAS")
            self.assertEqual(disc_text('Klubas „2 Taktai“'), "KLUBAS 2 TAKTAI")
            self.assertFalse(writable(disc_text("„–“")))

    def test_what_the_disc_calls_a_village_s_road(self):
        """Nearly all 1,814 records of V19 are the genitive of a village beside them and KAIMAS."""
        for village, text in (("MOZURAI", "MOZURU KAIMAS"), ("PUPIAI", "PUPIU KAIMAS"), ("BONKISKE", "BONKISKES KAIMAS"),
                              ("EGLINISKIS", "EGLINISKIO KAIMAS"), ("ELIZAVA", "ELIZAVOS VIENSEDIS"), ("GOJUS", "GOJAUS KAIMAS"),
                              ("BUDVIETIS", "BUDVIECIO KAIMAS"), ("PABUDYS", "PABUDZIO KAIMAS"), ("PAGOJYS", "PAGOJO KAIMAS"),
                              ("BUNDZISKES", "BUNDZISKIU KAIMAS"), ("ANTAKALNIS II", "ANTAKALNIO II KAIMAS")):
            self.assertTrue(lithuanian.is_village_road(text, village), text)
        for village, text in (("MOZURAI", "MOZURU GATVE"), ("MOZURAI", "MOZURAI"), ("MOZURAI", "PUPIU KAIMAS"),
                              ("ANTAKALNIS II", "ANTAKALNIO KAIMAS"), ("ANTAKALNIS II", "ANTAKALNIO I KAIMAS"),
                              ("ANTAKALNIS", "ANTAKALNIO II KAIMAS"), ("PUPAI", "PUPIU KAIMAS"), ("", "KAIMAS")):
            self.assertFalse(lithuanian.is_village_road(text, village), (village, text))

    def test_every_other_country_keeps_its_rule(self):
        names = [n for pair in PAIRS for n in pair] + [
            "17. listopadu", "Náměstí 28. října", "U 1. baterie", "Rue de l'Abbaye", "ABBAYE, RUE DE L", "Av. J.-F. Kennedy",
            "Straße des 17. Juni", "1. līnija", "Brīvības g.", "Кнеза Милоша", "Пчињски", "ul. 3 Maja", "Via Roma", "A", ""]
        for code in [c for c in COUNTRIES if c != "LT"] + ["", "ZZ00"]:
            with style_for(code):
                self.assertEqual([normalize_name(n) for n in names], [_general(n) for n in names], code)
        self.assertEqual([normalize_name(n) for n in names], [_general(n) for n in names])      # no country given
        self.assertEqual([c for c, s in STYLE_OF.items() if s == "lt"], ["LT"])
        self.assertEqual(disc_text("Vilniaus g."), "VILNIAUS G.")

    def test_destination_entry_takes_an_extract_as_it_is(self):
        """``lit_update``: the streets of a sheet of garden streets and their addresses, the
        roads written ``g.`` and the addresses ``gatvė`` (or the other way round)."""
        from ntg1.lit_update import Roads, osm_streets
        roads, addresses = [], []
        for n in range(1, 13):
            y = 6066000 + 40 * n                # 40 units apart: one street without the numbers
            roads.append(((1820000, y), (1820600, y), 0, (), {"name": "Kelmijos Sodų %d-oji g." % n}))
            addresses.append(((1820300, y + 9), "Kelmijos Sodų %d-oji gatvė" % n, n))
        with style_for("LT"):
            streets = osm_streets(roads, addresses)
            packed = list(Roads(roads).streets(addresses))
        plain = lambda found: [dict(s, numbers=list(s["numbers"])) for s in found]
        self.assertEqual(plain(streets), plain(packed))
        self.assertEqual(len(streets), 12)
        self.assertEqual([[number for _, number in s["numbers"]] for s in streets], [[n] for n in range(1, 13)])
        self.assertEqual(len(osm_streets(roads, addresses)), 1)         # by the general rule: one street with all of them

    def test_the_country_is_that_of_the_names(self):
        self.assertEqual(lithuanian.street_key("Vilniaus g."), "GATVE VILNIAUS")
        with style_for("LT03"):
            with style_for("LV0A"):
                self.assertEqual(normalize_name("Vilniaus g."), "VILNIAUS")
            self.assertEqual(normalize_name("Vilniaus g."), "GATVE VILNIAUS")


if __name__ == "__main__":
    unittest.main()
