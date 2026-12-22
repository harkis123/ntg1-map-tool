"""Attribute words for OSM roads (ntg1/attribute_encode.py)."""
from __future__ import annotations

import unittest

from tests.support import require_iso

from ntg1 import attribute_encode as ae
from ntg1.link_attributes import decode
from ntg1.model import Link


def link(**kw):
    base = dict(id=1, start=1, end=2, functional_class=5, direction="both", speed_category=6)
    base.update(kw)
    return Link(**base)


class RuleTests(unittest.TestCase):
    def test_fields_round_trip_through_the_decoder(self):
        tags = {"highway": "secondary", "maxspeed": "120", "lanes": "4"}
        word, pair, lst = ae.encode(link(direction="forward", speed_category=2, ramp=True, roundabout=True,
                                         controlled_access=False), tags)
        a = decode(word, (pair[0] | 0x8000, pair[1]))
        self.assertEqual((word & 7, a.direction, a.speed_category), (3, "forward", 2))
        self.assertTrue(a.ramp and a.roundabout and a.multi_lane and a.high_speed and a.ramp_pair)
        self.assertFalse(a.controlled_access or a.carries_both_directions or a.has_list)
        self.assertEqual(lst, ())

    def test_routing_class(self):
        self.assertEqual(ae.routing_class({"highway": "motorway"}), 0)
        self.assertEqual(ae.routing_class({"highway": "residential"}), 4)
        self.assertEqual(ae.routing_class({"highway": "residential", "access": "private"}), 6)
        self.assertEqual(ae.routing_class({"highway": "steps"}), 7)

    def test_service_roads_and_tracks_the_disc_lacks_are_restricted_and_slow(self):
        # whatever the disc's own links under such ways are, a new one is no short cut
        rows = [(link(speed_category=4), {"highway": "track"}, 0x02011064, ())] * 5
        t = ae.Templates.learn(rows)
        for tags in ({"highway": "track", "tracktype": "grade1"}, {"highway": "service"}):
            word, _, _ = ae.encode(link(speed_category=4), tags, t)
            self.assertEqual((word & 7, ((word >> 5) & 7) + 1), (ae.MINOR_CLASS, ae.MINOR_SPEED))
        word, _, _ = ae.encode(link(speed_category=6), {"highway": "service", "maxspeed": "50"}, t)
        self.assertEqual(((word >> 5) & 7) + 1, 6)                  # a signed speed stands
        self.assertEqual(ae.routing_class({"highway": "service"}), 6)

    def test_a_numbered_road_keeps_its_class_across_pieces_the_disc_lacks(self):
        # N7: class 2 - new roundabout (two pieces) - class 2 ... class 3; and a new spur of N7 off to the side
        pieces = {"a": (1, 2, 500.0, 2, ("N7",)), "r1": (2, 3, 30.0, None, ("N7",)), "r2": (3, 4, 30.0, None, ("N7",)),
                  "b": (4, 5, 800.0, 2, ("N7",)), "gap": (5, 6, 100.0, None, ("N7",)), "c": (6, 7, 300.0, 3, ("N7",)),
                  "far": (20, 21, 50.0, None, ("N7",)),             # joined to nothing: the road's usual class
                  "new": (30, 31, 900.0, None, ("N99",)),           # a number the disc lacks: the template stands
                  "side": (2, 40, 60.0, None, ()),                  # no number
                  "both": (7, 8, 40.0, None, ("N7", "CR5")), "cr": (8, 9, 400.0, 4, ("CR5",))}
        got = ae.even_classes(pieces)
        self.assertEqual({k: got[k] for k in ("r1", "r2", "far")}, {"r1": 2, "r2": 2, "far": 2})
        self.assertEqual(got["gap"], 2)                             # between class 2 and class 3: the more important
        self.assertEqual(got["both"], 3)                            # the more important of N7 (3) and CR5 (4)
        self.assertNotIn("new", got)
        self.assertNotIn("side", got)
        self.assertEqual(ae.road_numbers({"highway": "primary", "ref": "N 7;E 421"}), ("N7", "E421"))
        self.assertEqual(ae.road_numbers({"highway": "primary_link", "ref": "N 7"}), ())
        word, _, _ = ae.encode(link(), {"highway": "residential"}, cls=2)
        self.assertEqual(word & 7, 2)

    def test_the_network_of_a_class_is_one_piece(self):
        piece = lambda a, b, cls, fixed=True, length=100.0: (a, b, length, cls, fixed)
        main = {"m%d" % i: piece(i, i + 1, 1) for i in range(1, 10)}                # nodes 1..10, node 1 leads outside
        # a new roundabout (class 3 from its tags) between the main road and its continuation
        gap = dict(main, r=piece(10, 11, 3, False, 40.0), far=piece(11, 12, 1), far2=piece(12, 13, 1))
        self.assertEqual(ae.connect_classes(gap, anchors={1}), {"r": 1})
        # a piece that took the class of a crossing street: a short gap is closed over it
        wrong = dict(main, x=piece(10, 11, 4, True, 9.0), far=piece(11, 12, 1))
        self.assertEqual(ae.connect_classes(wrong, anchors={1}), {"x": 1})
        # ... a long way over disc roads is not: the stray piece sinks to the class around it
        island = dict(main, low=piece(10, 11, 3, True, 900.0), stray=piece(11, 12, 1, True, 50.0))
        self.assertEqual(ae.connect_classes(island, anchors={1}), {"stray": 3})
        # a new road of a high class that joins nothing of its class sinks until it does
        new = dict(main, a=piece(20, 21, 3), b=piece(21, 22, 3, True, 400.0), c=piece(22, 1, 3, True, 400.0),
                   t=piece(21, 30, 0, False, 500.0))
        self.assertEqual(ae.connect_classes(new, anchors={1}), {"t": 3})
        # a part that reaches a border node is the network going on in the next tile
        two = dict(main, e=piece(40, 41, 1), f=piece(41, 42, 1))
        self.assertEqual(ae.connect_classes(two, anchors={1, 42}), {})
        # ... joined to the rest only over a short gap in a main road (here a primary piece of class 2),
        # not over a side street
        two["p"] = (10, 40, 20.0, 2, True, ae.main_road_class({"highway": "primary"}))
        self.assertEqual(ae.connect_classes(two, anchors={1, 42}), {"p": 1})
        two["p"] = (10, 40, 20.0, 4, True, ae.main_road_class({"highway": "residential"}))
        self.assertEqual(ae.connect_classes(two, anchors={1, 42}), {})
        self.assertEqual([ae.main_road_class({"highway": h}) for h in ("motorway", "primary_link", "tertiary", "service")],
                         [0, 2, 4, None])

    def test_the_network_of_a_class_can_be_driven_both_ways(self):
        km = 1000.0
        # motorway A between two crossings abroad ("in", "out"), one carriageway each way
        east = {"e%d" % i: (a, b, 5 * km, 0, 1, 0) for i, (a, b) in enumerate(
            [("in", "e1"), ("e1", "e2"), ("e2", "e3"), ("e3", "out")])}
        west = {"w%d" % i: (a, b, 5 * km, 0, 1, 0) for i, (a, b) in enumerate(
            [("out", "w1"), ("w1", "w2"), ("w2", "w3"), ("w3", "in")])}
        a = dict(east, **west)
        self.assertEqual(ae.connect_directed(a, anchors={"in", "out"}), {})
        # motorway B ends inside the country: its two carriageways meet at both ends
        b = {"n0": ("b0", "b1", 4 * km, 0, 1, 0), "n1": ("b1", "b2", 4 * km, 0, 1, 0),
             "s0": ("b2", "c1", 4 * km, 0, 1, 0), "s1": ("c1", "b0", 4 * km, 0, 1, 0)}
        # the interchange's slip roads have the class of their tags (2); a way round over a
        # side road costs more; a closed slip road is no way
        ramps = {"on": ("e1", "b1", 400.0, 2, 1, 1), "off": ("c1", "e2", 500.0, 2, 1, 1),
                 "closed": ("e1", "b1", 100.0, 2, 2, 1),
                 "side1": ("e1", "x", 300.0, 4, 0, None), "side2": ("x", "b1", 300.0, 4, 0, None)}
        report = {}
        got = ae.connect_directed(dict(a, **b, **ramps), anchors={"in", "out"}, report=report)
        self.assertEqual(got, {"on": 0, "off": 0})
        self.assertEqual(report[0], {"raised": 2, "sunk": 0, "parts_left": 0, "left": []})
        done = dict(a, **b, **ramps)
        done.update(on=("e1", "b1", 400.0, 0, 1, 1), off=("c1", "e2", 500.0, 0, 1, 1))
        self.assertEqual(ae.connect_directed(done, anchors={"in", "out"}), {})
        # a piece of the carriageway that took a service road's class (the ring of Praha on v6)
        broken = dict(a, e1=("e1", "e2", 568.0, 6, 1, 0))
        self.assertEqual(ae.connect_directed(broken, anchors={"in", "out"}), {"e1": 0})
        # ... a closed piece is not driven, and the two ends stay as they lead outside
        closed = dict(a, e1=("e1", "e2", 568.0, 0, 2, 0))
        self.assertEqual(ae.connect_directed(closed, anchors={"in", "out"}, report=report), {})
        self.assertEqual(report[0]["parts_left"], 2)
        # a slip road of class 0 from a class-3 road that the class-0 network does not reach:
        # as important as the road it comes from
        road = {"r0": ("in3", "x", 3 * km, 3, 0, 3), "r1": ("x", "y", 3 * km, 3, 0, 3)}
        slip = {"slip": ("x", "e2", 300.0, 0, 1, 1), "exit": ("e3", "y", 300.0, 0, 1, 1)}
        self.assertEqual(ae.connect_directed(dict(a, **road, **slip), anchors={"in", "out", "in3"}),
                         {"slip": 3, "exit": 3})
        # a small part that would need a long way sinks; a large one gets its way
        far = dict(a, t0=("p", "q", 1 * km, 0, 0, 0), link=("e2", "p", 2 * km, 2, 0, 2))
        self.assertEqual(ae.connect_directed(far, anchors={"in", "out"}), {"t0": 2})
        # ... over a trunk road only to class 1, where that road is of the level's own type
        far["link"] = ("e2", "p", 2 * km, 2, 0, 1)
        self.assertEqual(ae.connect_directed(far, anchors={"in", "out"}), {"t0": 1, "link": 1})
        far["t1"] = ("q", "r", 4 * km, 0, 0, 0)
        self.assertEqual(ae.connect_directed(far, anchors={"in", "out"}), {"link": 0})
        # a road entered from the network that leads to another border crossing and has a gap
        # in its way back: the gap is closed. A way round through the other crossing does not
        # count (the D3 on the first Czech build: every crossing led to one outside, and a
        # turning loop back to the border was raised instead of the 55 m in the carriageway)
        d3 = dict(a, s0=("e2", "s1", 10 * km, 0, 1, 0), s1=("s1", "at", 10 * km, 0, 0, 0),
                  n0=("s1", "g", 9 * km, 0, 1, 0), gap=("g", "h", 55.0, 2, 1, 1), n1=("h", "w2", 900.0, 0, 1, 0),
                  loop=("g", "s1", 40.0, 2, 1, 1))
        self.assertEqual(ae.connect_directed(d3, {"in": "west", "out": "east", "at": "south"}), {"gap": 0})
        self.assertEqual(ae.connect_directed(d3, {"in", "out", "at"}), {"gap": 0})
        # the two carriageways at one crossing turn into each other abroad
        stub = {"o": ("x", "bo", 6 * km, 0, 1, 0), "i": ("bi", "x", 6 * km, 0, 1, 0), "t": ("x", "y", 9 * km, 0, 0, 0)}
        self.assertEqual(ae.connect_directed(stub, {"bo": "A17", "bi": "A17"}, report=report), {})
        self.assertEqual(report[0]["parts_left"], 0)
        self.assertEqual(ae.connect_directed(stub, {"bo", "bi"}, report=report), {})      # two places: left as they are
        self.assertEqual([(size, out) for size, _, out in report[0]["left"]], [(6 * km, True), (6 * km, True)])
        # a part sinks only beside a core much larger than itself: two of a size are both left
        apart = {"c": (1, 2, 4 * km, 0, 0, 0), "big": (5, 6, 5 * km, 0, 0, 0), "x": (2, 5, 30 * km, 3, 0, 3)}
        self.assertEqual(ae.connect_directed(apart, levels=(0,), report=report), {})
        self.assertEqual(report[0]["parts_left"], 1)
        apart["c"] = (1, 2, 400.0, 0, 0, 0)
        self.assertEqual(ae.connect_directed(apart, levels=(0,)), {"c": 1})
        # one-way streets: a pair that leads round is fine, a dead end the wrong way sinks
        town = {"m0": ("in", "t1", km, 3, 0, 3), "m1": ("t1", "t2", km, 3, 0, 3),
                "o1": ("t1", "u", 200.0, 3, 1, 3), "o2": ("u", "t2", 200.0, 3, 1, 3),
                "d": ("t2", "v", 200.0, 3, 1, 3), "res": ("v", "t1", 2 * km, 4, 0, None)}
        self.assertEqual(ae.connect_directed(town, anchors={"in"}), {"d": 4})

    def test_a_gap_in_a_motorway_is_closed_however_short_the_part_beyond(self):
        # North of a town one carriageway of the motorway is class 1 for 5 km (its pieces
        # took an old trunk road's class); the old road beside it is class 0 both ways and
        # joins the motorway again further on. The 600 m after the last exit lead only into
        # the gap: too short a part to pay for 5 km of any other road, but the gap is
        # motorway. Without the rule that stub and the 400 m beyond the gap sink to 1.
        km = 1000.0
        ring = {"r1": ("in", "s", 10 * km, 0, 0, 0)}
        north = {"exit": ("s", "x", 2 * km, 0, 1, 0), "stub": ("x", "g0", 600.0, 0, 1, 0),
                 "gap": ("g0", "g1", 5 * km, 1, 1, 0), "after": ("g1", "y", 400.0, 0, 1, 0),
                 "on": ("y", "n", 3 * km, 0, 1, 0)}
        south = {"back": ("n", "s", 11 * km, 0, 1, 0)}
        old = {"old1": ("x", "o", 6 * km, 0, 0, 2), "old2": ("o", "y", 2 * km, 0, 0, 2)}
        net = dict(ring, **north, **south, **old)
        self.assertEqual(ae.connect_directed(net, anchors={"in"}), {"gap": 0})
        self.assertEqual(ae.connect_directed(net, anchors={"in"}, own=1.0), {"stub": 1, "after": 1})
        # a trunk road in the same place is no motorway: the stub sinks, as before
        trunk = dict(net, gap=("g0", "g1", 5 * km, 1, 1, 1))
        self.assertEqual(ae.connect_directed(trunk, anchors={"in"}), {"stub": 1, "after": 1})

    def test_templates_supply_class_speed_and_other_bits(self):
        rows = [(link(), {"highway": "residential"}, 0x02011086, ())] * 3 + \
               [(link(), {"highway": "residential"}, 0x020110A4, ())]
        t = ae.Templates.learn(rows)
        word, _, _ = ae.encode(link(speed_category=7), {"highway": "residential"}, t)
        self.assertEqual(word & 7, 6)                       # the disc's class for this road type
        self.assertEqual((word >> 5) & 7, 4)                # and its speed (category 5)
        self.assertEqual(word & 0x03000000, 0x02000000)     # template bit 25

    def test_a_few_links_with_pair_words_do_not_speak_for_all(self):
        track = {"highway": "track", "surface": "gravel"}
        few = [(link(unpaved=True), track, 0x410110C6, (0x8000, 0x2000))] * 4       # roads of a rest area
        rows = few + [(link(unpaved=True), track, 0x010110C6, ())] * 9
        self.assertEqual(ae.encode(link(unpaved=True), track, ae.Templates.learn(rows))[1], (0x2, 0))
        self.assertEqual(ae.encode(link(unpaved=True), track, ae.Templates.learn(few))[1], (0x2, 0x2000))
        self.assertEqual(ae.encode(link(), {"highway": "unclassified"}, ae.Templates.learn(rows))[1], ())

    def test_only_class_6_is_marked_unpaved(self):
        gravel = {"surface": "gravel"}
        for highway, want in (("track", (0x2, 0)), ("service", (0x2, 0)), ("unclassified", ()), ("tertiary", ()), ("residential", ())):
            word, pair, _ = ae.encode(link(unpaved=True), dict(gravel, highway=highway))
            self.assertEqual((pair, bool(word & 0x40000000)), (want, bool(want)), highway)
        self.assertEqual(ae.encode(link(unpaved=True, bridge=True), dict(gravel, highway="unclassified"))[1], (0x400, 0))
        self.assertEqual(ae.encode(link(unpaved=True), dict(gravel, highway="unclassified"), cls=6)[1], (0x2, 0))

    def test_kind_of_road(self):
        kind = lambda w: (w >> 10 & 7, w >> 13 & 1, w >> 16 & 3)         # with bits 16 and 17
        mw, trunk = {"highway": "motorway", "oneway": "yes"}, {"highway": "trunk", "oneway": "yes"}
        one = link(direction="forward", controlled_access=True, dual_carriageway=True)
        self.assertEqual(kind(ae.encode(one, mw)[0]), (0, 1, 1))
        self.assertEqual(kind(ae.encode(link(direction="backward"), trunk)[0]), (1, 1, 2))
        self.assertEqual(kind(ae.encode(link(direction="forward"), dict(trunk, lanes="1"))[0]), (3, 1, 0))
        self.assertEqual(kind(ae.encode(link(direction="forward", controlled_access=True), dict(trunk, motorroad="yes"))[0]), (1, 1, 2))
        for tags in ({"highway": "trunk"}, {"highway": "secondary", "oneway": "yes"}):
            self.assertEqual(kind(ae.encode(link(direction="forward" if "oneway" in tags else "both"), tags)[0])[:2], (4, 0))
        self.assertEqual(kind(ae.encode(link(controlled_access=True), {"highway": "trunk", "motorroad": "yes"})[0])[:2], (4, 0))
        slip = link(direction="forward", controlled_access=True, ramp=True)
        self.assertEqual(kind(ae.encode(slip, {"highway": "motorway_link"})[0])[:2], (5, 0))
        ring = dict(trunk, junction="roundabout")
        self.assertEqual(kind(ae.encode(link(direction="forward", roundabout=True), ring)[0])[:2], (4, 0))
        # inherited: a road widened to a motorway, a motorway that is none any more, a road that got a second carriageway
        self.assertEqual(kind(ae.inherit(0x200110A2, (), one, mw)), (0, 1, 1))
        self.assertEqual(kind(ae.inherit(0x60096028, (0, 0x80), link(direction="forward"), trunk)), (1, 1, 2))
        self.assertEqual(kind(ae.inherit(0x60096028, (0, 0x80), one, mw)), (0, 1, 1))
        self.assertEqual(kind(ae.inherit(0x200110A2, (), link(direction="forward"), trunk)), (1, 1, 2))
        self.assertEqual(kind(ae.inherit(0x200010AA, (), link(direction="forward"), trunk)), (4, 0, 0))     # one-way before as well
        self.assertEqual(ae.inherit(0x60096028, (0, 0x80), link(direction="forward"), {}), 0x60096028)      # OSM says nothing
        self.assertEqual(ae.inherit(0x4200556A, (0, 0x80), link(direction="forward"), {"highway": "motorway_link"}) & 0x3FFF, 0x4200556A & 0x3FFF)

        # one road again: with several lanes a wide one, else a plain one
        both = dict(trunk, oneway="no")
        self.assertEqual(kind(ae.inherit(0x2002248A, (), link(), both)), (2, 0, 3))
        self.assertEqual(kind(ae.inherit(0x20002C8A, (), link(), both)), (4, 0, 1))
        self.assertEqual(kind(ae.inherit(0x220B0882, (), link(direction="forward"), {"highway": "secondary", "oneway": "yes"})), (2, 0, 1))

    def test_a_wide_road(self):
        """Three lanes and more: V19 has bit 17 on two-way roads of kind 2, not on plain ones; and
        a car park's kind (6) on roads of classes 5 and 6 alone, a kind 7 nowhere."""
        kind = lambda w: (w >> 10 & 7, w >> 16 & 3)
        wide = {"highway": "secondary", "lanes": "4"}
        self.assertEqual(kind(ae.encode(link(), wide)[0]), (2, 3))
        self.assertEqual(kind(ae.encode(link(direction="forward"), dict(wide, oneway="yes"))[0]), (4, 0))
        self.assertEqual(kind(ae.encode(link(), dict(wide, lanes="2"))[0]), (4, 1))
        for highway, cls, want in (("trunk", 2, 4), ("service", 6, 6)):
            t = ae.Templates.learn([(link(), {"highway": highway}, 0x00011800 | cls, ())] * 9)
            self.assertEqual(kind(ae.encode(link(), {"highway": highway}, t)[0])[0], want, highway)
        t = ae.Templates.learn([(link(ramp=True), {"highway": "primary_link"}, 0x00011C02, ())] * 9)
        self.assertEqual(kind(ae.encode(link(ramp=True), {"highway": "primary_link"}, t)[0])[0], 5)

    def test_the_mark_of_a_pedestrian_zone(self):
        """V19 has it on links closed to cars alone (7,866 of 7,866)."""
        for direction, want in (("both", 0x2), ("closed", 0x6)):
            self.assertEqual(ae.pair_words(link(unpaved=True, direction=direction), (0x6, 0))[0], want)

    def test_an_open_road_never_inherits_a_closed_link(self):
        """A street that was being built in 2017, or a footpath, is closed on the disc."""
        closed = 0x010010FF
        for tags in ({"highway": "residential"}, {"highway": "service"}, {"highway": "trunk_link"}):
            self.assertEqual([ae.may_inherit(tags, (), closed), ae.may_inherit(tags, (), 0x010010EC)], [False, True], tags)
        for tags in ({"highway": "residential", "access": "no"}, {"highway": "service", "motor_vehicle": "private"}, None):
            self.assertTrue(ae.may_inherit(tags, (), closed), tags)

    def test_templates_do_not_learn_a_main_road_from_a_link_far_below_it(self):
        # the only motorway of the tile was opened after 2017: the disc links under it are
        # the building site's (class 6, slow); elsewhere a few pieces of a real motorway
        mw, site = {"highway": "motorway", "ref": "D11"}, 0x02011066
        t = ae.Templates.learn([(link(direction="forward"), mw, site, ())] * 9)
        word, _, _ = ae.encode(link(direction="forward", speed_category=2), mw, t)
        self.assertEqual((word & 7, ((word >> 5) & 7) + 1), (0, 2))            # OSM's rule stands
        t = ae.Templates.learn([(link(direction="forward"), mw, site, ())] * 9 +
                               [(link(direction="forward"), mw, 0x02011020, ())] * 2)
        word, _, _ = ae.encode(link(direction="forward", speed_category=4), mw, t)
        self.assertEqual((word & 7, ((word >> 5) & 7) + 1), (0, 2))            # the real motorway's
        # a motorway OSM closes may be the disc's road being built; a primary road two
        # classes down is not learned, a slip road is (class 6 apart), a street always
        closed = dict(mw, access="no")
        self.assertEqual(ae.Templates.learn([(link(), closed, site, ())]).routing_class(closed), 6)
        self.assertEqual(ae.Templates.learn([(link(), {"highway": "primary"}, 4, ())]).routing_class({"highway": "primary"}), 2)
        self.assertEqual(ae.Templates.learn([(link(), {"highway": "primary"}, 3, ())]).routing_class({"highway": "primary"}), 3)
        slip = {"highway": "motorway_link"}
        self.assertEqual(ae.Templates.learn([(link(), slip, 4, ())]).routing_class(slip), 4)
        self.assertEqual(ae.Templates.learn([(link(), slip, 6, ())]).routing_class(slip), 1)
        self.assertEqual(ae.Templates.learn([(link(), {"highway": "residential"}, 6, ())]).routing_class({"highway": "residential"}), 6)
        self.assertTrue(ae.far_below({"highway": "trunk"}, 3))
        self.assertFalse(ae.far_below({"highway": "trunk"}, 2))
        self.assertFalse(ae.far_below({"highway": "service"}, 6))

    def test_inherit_changes_only_explicit_tags(self):
        disc = 0x020110A4                                   # two-way, speed category 6
        self.assertEqual(ae.inherit(disc, (), link(direction="forward"), {"highway": "residential"}), disc)
        w = ae.inherit(disc, (), link(direction="forward", speed_category=7),
                       {"highway": "residential", "oneway": "yes", "maxspeed": "30"})
        self.assertEqual((w & 0x18, (w >> 5) & 7, w & 0x10000), (0x08, 6, 0))
        w = ae.inherit(0x220B0882, (), link(direction="forward"), {"highway": "primary", "oneway": "yes"})       # several lanes, no divider
        self.assertEqual((w & 0x18, w & 0x10000), (0x08, 0x10000))

    def test_roundabout_never_inherits_a_plain_road(self):
        ring, road = {"highway": "tertiary", "junction": "roundabout"}, {"highway": "tertiary"}
        self.assertFalse(ae.may_inherit(ring, ()))                  # old road without pair words
        self.assertFalse(ae.may_inherit(ring, (0x8002, 0)))         # pair words, no roundabout bit
        self.assertTrue(ae.may_inherit(ring, (0x8100, 0)))          # an old roundabout
        self.assertTrue(ae.may_inherit({**ring, "junction": "circular"}, (0x0100, 0)))
        self.assertFalse(ae.may_inherit(road, (0x8100, 0)))         # an old roundabout gone
        self.assertTrue(ae.may_inherit(road, ()))
        self.assertTrue(ae.may_inherit(None, ()))                   # a connector

    def test_a_main_road_never_inherits_a_closed_or_far_lower_link(self):
        mw, word = {"highway": "motorway"}, 0x6103242E                      # class 6: the ring of Praha on v6
        self.assertFalse(ae.may_inherit(mw, (), word))
        self.assertTrue(ae.may_inherit(mw, (), word & ~7))
        self.assertTrue(ae.may_inherit(mw, (), (word & ~7) | 1))
        self.assertFalse(ae.may_inherit(mw, (), (word & ~7) | 2))
        self.assertFalse(ae.may_inherit({"highway": "primary"}, (), 4))
        self.assertTrue(ae.may_inherit({"highway": "primary"}, (), 3))
        self.assertFalse(ae.may_inherit({"highway": "tertiary"}, (), 6))
        self.assertTrue(ae.may_inherit(dict(mw, access="no"), (), word))            # a section OSM closes
        self.assertEqual(ae.routing_class(dict(mw, access="no")), 6)                # ... is class 6 when it is new
        self.assertEqual(ae.routing_class({"highway": "steps", "access": "private"}), 7)
        self.assertTrue(ae.may_inherit({"highway": "tertiary", "access": "private"}, (), 6))
        self.assertTrue(ae.may_inherit({"highway": "secondary"}, (), 5))
        for tags in ({"highway": "motorway_link"}, {"highway": "residential"}, {"highway": "service"}, None):
            self.assertTrue(ae.may_inherit(tags, (), 6))                     # slip roads and streets: as the disc has them

    def test_a_slip_road_is_not_below_both_its_roads(self):
        # motorway 1-2-3 (class 0), motorway 10-11 (class 0), a road 20-21 (class 3)
        roads = {"m1": (1, 2, 0, False), "m2": (2, 3, 0, False), "n": (10, 11, 0, False), "r": (20, 21, 3, False)}
        # 2 -> 5 -> 10 between the motorways; at 5 a branch to the road (5 -> 20); 3 -> 21 exit of class 4
        slips = {"a": (2, 5, 2, True), "b": (5, 10, 2, True), "c": (5, 20, 2, True), "x": (3, 21, 4, True)}
        got = ae.ramp_classes(dict(roads, **slips))
        self.assertEqual(got, {"a": 0, "b": 0, "x": 3})                     # c: between class 0 and class 3, stays 2
        # a slip road more important than its roads is left (connect_directed sinks it if it is stranded)
        self.assertEqual(ae.ramp_classes(dict(roads, x=(3, 21, 1, True))), {})
        # a dead end gives no class; off and on at one road node are two chains, not one through it
        self.assertEqual(ae.ramp_classes(dict(roads, d=(2, 30, 4, True))), {})
        both = dict(roads, off=(2, 20, 4, True), on=(20, 3, 4, True))
        self.assertEqual(ae.ramp_classes(both), {"off": 3, "on": 3})

    def test_a_ring_piece_on_an_old_road_is_matched_but_not_inherited(self):
        """The case of the Dec 7 car test (docs/ROUNDABOUTS.md): a ring whose centre lies
        off the old straight road has pieces parallel to it within 10 m."""
        import math
        from types import SimpleNamespace as NS
        from ntg1.osm_tile import _metres, _simplify
        lat, lon = 50.0, 14.4
        kx, ky = 111320 * math.cos(math.radians(lat)), 111320

        def nat(dx, dy):
            return (round((lon + dx / kx) * 72000), round((lat + dy / ky) / 0.000009))
        old = NS(points=[NS(x=x, y=y) for x, y in (nat(-300, 0), nat(300, 0))],
                 edges=[NS(from_=0, to=1, recordOffset=1, attributeDecoding={"pairWords": None})])
        angles = list(range(0, 361, 5))
        pts = [nat(12 * math.cos(math.radians(a)), 8 + 12 * math.sin(math.radians(a))) for a in angles]
        idx = _simplify(pts, {i for i, a in enumerate(angles) if a % 90 == 0}, 3.0, _metres(lat))
        segs = [(k, pts[i], pts[j]) for k, (i, j) in enumerate(zip(idx, idx[1:]))]
        matched = ae.match_segments(segs, old)
        self.assertTrue(matched)                                    # the shape that lost the flag
        ring = {"highway": "tertiary", "junction": "roundabout"}
        self.assertFalse(any(ae.may_inherit(ring, tuple(e.attributeDecoding["pairWords"] or ()))
                             for e, _ in matched.values()))
        word, pair, _ = ae.encode(link(direction="forward", roundabout=True), ring)
        self.assertTrue(word & 0x40000000 and pair[0] & 0x100 and word & 0x18 == 0x08)


def _match_reference(segments, decoded, max_m=10.0):
    """The first version of ``match_segments`` (a grid of 600-unit cells, each link filed
    under every cell of its box): the result the faster one must give."""
    import collections
    import math
    cell = 600
    grid = collections.defaultdict(list)
    pts = [(p.x, p.y) for p in decoded.points]
    for e in decoded.edges:
        a, b = pts[e.from_], pts[e.to]
        for cx in range(min(a[0], b[0]) // cell - 1, max(a[0], b[0]) // cell + 2):
            for cy in range(min(a[1], b[1]) // cell - 1, max(a[1], b[1]) // cell + 2):
                grid[(cx, cy)].append(e)
    lat = (sum(p[1] for p in pts) / max(1, len(pts))) * 0.000009
    kx, ky = 111320 / 72000 * math.cos(math.radians(lat)), 111320 * 0.000009

    def metres(p, q):
        return (q[0] - p[0]) * kx, (q[1] - p[1]) * ky
    out = {}
    for sid, a, b in segments:
        sx, sy = metres(a, b)
        slen = math.hypot(sx, sy)
        if slen < 1:
            continue
        votes, cosines = collections.Counter(), collections.defaultdict(list)
        for f in (0.2, 0.5, 0.8):
            p = (a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]))
            best, seen = None, set()
            r = int(max_m / min(kx, ky) / cell) + 1
            for cx in range(int(p[0] // cell) - r, int(p[0] // cell) + r + 1):
                for cy in range(int(p[1] // cell) - r, int(p[1] // cell) + r + 1):
                    for e in grid.get((cx, cy), ()):
                        if id(e) in seen:
                            continue
                        seen.add(id(e))
                        ea, eb = pts[e.from_], pts[e.to]
                        ax, ay = metres(p, ea)
                        dx, dy = metres(ea, eb)
                        L = dx * dx + dy * dy
                        t = 0 if L == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L))
                        d = math.hypot(ax + t * dx, ay + t * dy)
                        if d <= max_m and (best is None or d < best[0]):
                            best = (d, e, (dx, dy))
            if best:
                votes[best[1].recordOffset] += 1
                dx, dy = best[2]
                cosines[best[1].recordOffset].append((sx * dx + sy * dy) / (slen * math.hypot(dx, dy) + 1e-9))
                cosines.setdefault("edge:%d" % best[1].recordOffset, best[1])
        if not votes:
            continue
        ro, n = votes.most_common(1)[0]
        c = sum(cosines[ro]) / len(cosines[ro])
        if n >= 2 and abs(c) >= 0.85:
            out[sid] = (cosines["edge:%d" % ro], c > 0)
    return out


class CompiledPassesTests(unittest.TestCase):
    """``connect_directed`` with its passes over the network in the compiled library
    gives what it gives in Python: the classes that change and the report."""

    @staticmethod
    def network(rnd):
        """A town grid with a few through roads: classes and one-ways at random, lengths
        that repeat (equal costs), some roads closed, some ends abroad."""
        side = rnd.randrange(3, 9)
        nodes = [(i, j) for i in range(side) for j in range(side)]
        pieces = {}
        for (i, j) in nodes:
            for di, dj in ((1, 0), (0, 1)):
                if i + di < side and j + dj < side and rnd.random() < 0.9:
                    through = i % 3 == 0 and dj or j % 3 == 0 and di
                    cls = rnd.choice((0, 0, 1, 2) if through else (2, 3, 4, 4, 5))
                    main = rnd.choice((None, cls, cls, max(0, cls - 1), min(5, cls + 1))) if cls < 5 else None
                    ends = ((i, j), (i + di, j + dj)) if rnd.random() < 0.5 else ((i + di, j + dj), (i, j))
                    pieces[len(pieces)] = ends + (rnd.choice((0.0, 100.0, 100.0, 250.0, 1000.0, 4000.5)), cls,
                                                  rnd.choice((0, 0, 0, 1, 1, -1, 2)), main)
        for _ in range(rnd.randrange(0, 4)):            # a second road between two nodes, a loop
            a = rnd.choice(nodes)
            pieces[len(pieces)] = (a, rnd.choice((a, rnd.choice(nodes))), 100.0, rnd.choice((0, 1, 3)), 0, None)
        border = rnd.sample(nodes, rnd.randrange(0, 4))
        anchors = {x: rnd.choice(("west", "east")) for x in border} if rnd.random() < 0.5 else set(border)
        return pieces, anchors

    def test_as_in_python(self):
        import random
        from ntg1 import native
        if native.class_network() is None:
            self.skipTest("the compiled library is not built (python3 -m ntg1 build-native)")
        rnd = random.Random(11)
        changed = 0
        for trial in range(400):
            pieces, anchors = self.network(rnd)
            more = dict(share=rnd.choice((0.5, 2.0)), most=rnd.choice((40000.0, 900.0)),
                        sink_share=rnd.choice((0.1, 0.9)))
            want_report, got_report = {}, {}
            want = ae.connect_directed(pieces, anchors, report=want_report, compiled=False, **more)
            got = ae.connect_directed(pieces, anchors, report=got_report, compiled=True, **more)
            self.assertEqual(got, want, trial)
            self.assertEqual(got_report, want_report, trial)
            changed += bool(want)
        self.assertGreater(changed, 200)                # the networks are not all in order as they come
        self.assertEqual(ae.connect_directed({}, compiled=None), {})
        # classes the passes cannot take stay in Python
        odd = {"a": (1, 2, 10.0, 300, 0, None), "b": (2, 1, 10.0, 0, 0, 0)}
        self.assertEqual(ae.connect_directed(odd), ae.connect_directed(odd, compiled=False))
        with self.assertRaises(Exception):
            ae.connect_directed(odd, compiled=True)


class MatchTests(unittest.TestCase):
    def test_same_links_as_the_first_version(self):
        """Random roads (short and long, many ends shared, so that two links are often
        equally near) and pieces along and across them: the same links, the same way."""
        import random
        from types import SimpleNamespace as NS
        rnd = random.Random(7)
        x0, y0 = 330000, 5500000
        points = [NS(x=x0 + rnd.randrange(0, 3000), y=y0 + rnd.randrange(0, 3000)) for _ in range(300)]
        points += [NS(x=x0 + 20 * i, y=y0 + 20 * j) for i in range(15) for j in range(15)]       # a street grid
        edges, offset = [], 0
        for _ in range(900):
            a = rnd.randrange(len(points))
            b = (a + rnd.choice((1, 2, 15, 16, 150))) % len(points)
            edges.append(NS(from_=a, to=b, recordOffset=offset))
            offset += rnd.choice((8, 12))
        decoded = NS(points=points, edges=edges)
        segments = []
        for k in range(1500):
            e = rnd.choice(edges)
            a, b = points[e.from_], points[e.to]
            jx, jy = rnd.randrange(-12, 13), rnd.randrange(-12, 13)
            if rnd.random() < 0.3:
                a, b = b, a
            if rnd.random() < 0.2:                  # across the road
                segments.append((k, (a.x + jx, a.y + jy), (a.x - (b.y - a.y) // 4, a.y + (b.x - a.x) // 4)))
            else:
                segments.append((k, (a.x + jx, a.y + jy), (b.x + jx, b.y + jy)))
        new, ref = ae.match_segments(segments, decoded), _match_reference(segments, decoded)
        self.assertGreater(len(ref), 300)
        self.assertEqual(new.keys(), ref.keys())
        for k in ref:
            self.assertIs(new[k][0], ref[k][0])
            self.assertEqual(new[k][1], ref[k][1])


class DiscTests(unittest.TestCase):
    def test_osm_pieces_match_monaco_links(self):
        require_iso()
        from tests.support import disc
        from ntg1.geometry import GeometryDecoder
        d = disc()
        g = GeometryDecoder.decode(d, next(m for m in d.members if m.name == "ED722_MO00_1.xac"))
        # the disc's own links, shifted by 2 m, must match themselves in the right direction
        pts = [(p.x, p.y) for p in g.points]
        segs = [(e.recordOffset, (pts[e.from_][0] + 2, pts[e.from_][1]), (pts[e.to][0] + 2, pts[e.to][1]))
                for e in g.edges]
        m = ae.match_segments(segs, g)
        good = sum(1 for sid, (e, same) in m.items() if e.recordOffset == sid and same)
        self.assertGreater(good, 0.9 * len(segs))


if __name__ == "__main__":
    unittest.main()
