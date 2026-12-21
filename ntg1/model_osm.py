"""Fill the road model from an OpenStreetMap extract (ROADMAP M5, first version).

    from ntg1.model_osm import from_osm_file
    model = from_osm_file("monaco-latest.osm.pbf")

Roads: highway ways, split at junctions (nodes shared by several ways, and
way ends); attributes from tags (docs/ATTRIBUTES.md for what the disc
stores). House numbers: address points (nodes and buildings with
``addr:housenumber`` and ``addr:street``) assigned to the nearest link of the
same street, by side. Places: ``place=*`` nodes. POIs: a mapping of common
OSM tags to the disc's POI categories.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from typing import Optional

from .link_attributes import speed_category_for_kmh
from .model import PEDESTRIAN, HouseRange, Link, Place, Poi, RoadModel, native
from .osm_pbf import OsmData, read_osm
from .latin import current_style, fold
from .lithuanian import street_key

# OSM highway -> NAVTEQ functional class, calibrated on 86,703 matched links of Luxembourg and
# Monaco (motorway: 60 % FC1, trunk 80 % FC2, primary 52 % FC3, secondary 87 % FC4, tertiary 75 %
# FC5; ramps mostly one class below their road). The disc's class is network importance, so
# this is a first approximation; a generator can refine it from the network.
FUNCTIONAL_CLASS = {
    "motorway": 1, "motorway_link": 2, "trunk": 2, "trunk_link": 2,
    "primary": 3, "primary_link": 3, "secondary": 4, "secondary_link": 4,
    "tertiary": 5, "tertiary_link": 5, "unclassified": 5,
    "residential": 5, "living_street": 5, "service": 5, "track": 5, "road": 5,
    "pedestrian": PEDESTRIAN, "footway": PEDESTRIAN, "steps": PEDESTRIAN, "path": PEDESTRIAN,
    "cycleway": PEDESTRIAN, "bridleway": PEDESTRIAN,
}
DEFAULT_KMH = {1: 130, 2: 110, 3: 90, 4: 70, 5: 50, PEDESTRIAN: 5}
UNPAVED = {"unpaved", "gravel", "dirt", "ground", "grass", "compacted", "fine_gravel", "earth", "mud", "sand"}
PLACES = {"city": "town", "town": "town", "village": "town", "hamlet": "town", "suburb": "district",
          "quarter": "district", "neighbourhood": "district", "isolated_dwelling": "town"}

# OSM tag -> NAVTEQ POI category (symbolic names from the LIT category directory)
POI_CATEGORIES = {
    ("amenity", "fuel"): "POI_PETROL_GASOLINE_STATION", ("amenity", "restaurant"): "POI_RESTAURANT",
    ("amenity", "fast_food"): "POI_RESTAURANT", ("amenity", "cafe"): "POI_RESTAURANT",
    ("tourism", "hotel"): "POI_HOTEL_OR_MOTEL", ("tourism", "motel"): "POI_HOTEL_OR_MOTEL",
    ("tourism", "guest_house"): "POI_HOTEL_OR_MOTEL", ("amenity", "parking"): "POI_PARKING_FACILITY",
    ("amenity", "hospital"): "POI_HOSPITAL_POLYCLINIC", ("amenity", "clinic"): "POI_HOSPITAL_POLYCLINIC",
    ("amenity", "pharmacy"): "POI_HOSPITAL_POLYCLINIC", ("amenity", "police"): "POI_POLICE_STATION",
    ("amenity", "post_office"): "POI_POST_OFFICE", ("amenity", "atm"): "POI_ATM", ("amenity", "bank"): "POI_ATM",
    ("amenity", "cinema"): "POI_CINEMA", ("amenity", "theatre"): "POI_THEATRE", ("amenity", "library"): "POI_LIBRARY",
    ("amenity", "school"): "POI_SCHOOL", ("amenity", "university"): "POI_UNIVERSITY_OR_COLLEGE",
    ("amenity", "college"): "POI_UNIVERSITY_OR_COLLEGE", ("amenity", "townhall"): "POI_CITY_HALL",
    ("amenity", "courthouse"): "POI_COURT_HOUSE", ("amenity", "embassy"): "POI_EMBASSY",
    ("office", "diplomatic"): "POI_EMBASSY", ("amenity", "car_rental"): "POI_RENT_A_CAR_FACILITY",
    ("amenity", "casino"): "POI_CASINO", ("amenity", "nightclub"): "POI_NIGHTLIFE", ("amenity", "bar"): "POI_NIGHTLIFE",
    ("amenity", "pub"): "POI_NIGHTLIFE", ("amenity", "bus_station"): "POI_BUS_STATION",
    ("amenity", "ferry_terminal"): "POI_FERRY_TERMINAL", ("railway", "station"): "POI_RAILWAY_STATION",
    ("aeroway", "aerodrome"): "POI_AIRPORT", ("tourism", "museum"): "POI_MUSEUM",
    ("tourism", "attraction"): "POI_TOURIST_ATTRACTION", ("tourism", "information"): "POI_TOURIST_INFORMATION",
    ("historic", "monument"): "POI_HISTORICAL_MONUMENT", ("historic", "memorial"): "POI_HISTORICAL_MONUMENT",
    ("shop", "supermarket"): "POI_GROCERY_STORE", ("shop", "convenience"): "POI_GROCERY_STORE",
    ("shop", "mall"): "POI_SHOPPING_CENTRE", ("shop", "car"): "POI_VEHICLE_MB_PKW",
    ("leisure", "golf_course"): "POI_GOLF_COURSE", ("leisure", "sports_centre"): "POI_SPORTS_CENTRE",
    ("leisure", "stadium"): "POI_SPORTS_COMPLEX", ("leisure", "ice_rink"): "POI_ICE_SKATING_RINK",
    ("leisure", "marina"): "POI_MARINA", ("leisure", "bowling_alley"): "POI_BOWLING_CENTRE",
    ("tourism", "theme_park"): "POI_AMUSEMENT_PARK", ("highway", "rest_area"): "POI_REST_AREA",
    ("highway", "services"): "POI_M_WAY_SERVICES", ("amenity", "exhibition_centre"): "POI_EXHIBITION_OR_CONFERENCE_CENTRE",
    ("craft", "winery"): "POI_WINERY", ("shop", "wine"): "POI_WINERY",
}


def poi_category(tags: dict) -> Optional[str]:
    for (k, v), cat in POI_CATEGORIES.items():
        if tags.get(k) == v:
            return cat
    return None


def normalize_name(s: str) -> str:
    """The key a street name is compared by: its words of three or more characters, without
    accents and in order. For a country with rules of its own (``latin.style_for``) those."""
    if current_style() == "lt":
        return street_key(s)
    s = fold(s).upper()
    return " ".join(sorted(w for w in re.findall(r"[A-Z0-9]+", s) if len(w) > 2))


def _kmh(tags: dict) -> Optional[int]:
    m = re.match(r"(\d+)", tags.get("maxspeed", ""))
    return int(m.group(1)) if m else None


def _oneway(tags: dict) -> int:
    o = tags.get("oneway")
    if o in ("yes", "1", "true"):
        return 1
    if o == "-1":
        return -1
    if o in ("no", "false", "0"):
        return 0
    if tags.get("junction") in ("roundabout", "circular") or tags.get("highway") in ("motorway", "motorway_link"):
        return 1
    return 0


def link_from_tags(lid, start, end, shape, tags: dict, way_id: int) -> Link:
    fc = FUNCTIONAL_CLASS[tags["highway"]]
    ow = _oneway(tags)
    if fc == PEDESTRIAN:
        direction = "closed"
    else:
        direction = {0: "both", 1: "forward", -1: "backward"}[ow]
    access = tags.get("access") in ("private", "no", "destination") or \
        tags.get("motor_vehicle") in ("no", "private", "destination")
    return Link(
        id=lid, start=start, end=end, shape=shape, functional_class=fc, direction=direction,
        speed_category=speed_category_for_kmh(_kmh(tags) or DEFAULT_KMH[fc]),
        ramp=tags["highway"].endswith("_link"), roundabout=tags.get("junction") in ("roundabout", "circular"),
        tunnel=tags.get("tunnel") not in (None, "no"), bridge=tags.get("bridge") not in (None, "no"),
        unpaved=tags.get("surface") in UNPAVED or (tags["highway"] == "track" and tags.get("tracktype") != "grade1"),
        controlled_access=tags["highway"] in ("motorway", "motorway_link") or tags.get("motorroad") == "yes",
        dual_carriageway=tags["highway"] == "motorway", restricted=access,
        names=[tags["name"]] if "name" in tags else [], source={"osm_way": way_id})


def from_osm(osm: OsmData) -> RoadModel:
    model = RoadModel()
    roads = {wid: (tags, refs) for wid, (tags, refs) in osm.ways.items()
             if tags.get("highway") in FUNCTIONAL_CLASS and tags.get("area") != "yes"}
    uses = defaultdict(int)
    for tags, refs in roads.values():
        for i, n in enumerate(refs):
            uses[n] += 2 if i in (0, len(refs) - 1) else 1
    lid = 0
    for wid, (tags, refs) in roads.items():
        refs = [n for n in refs if n in osm.nodes]
        if len(refs) < 2:
            continue
        piece = [refs[0]]
        for n in refs[1:]:
            piece.append(n)
            if uses[n] > 1 or n == refs[-1]:
                a, b = piece[0], piece[-1]
                for nid in (a, b):
                    if nid not in model.nodes:
                        model.nodes[nid] = native(*osm.nodes[nid])
                if a != b:
                    lid += 1
                    shape = [native(*osm.nodes[m]) for m in piece[1:-1]]
                    model.add_link(link_from_tags(lid, a, b, shape, tags, wid))
                piece = [n]
    _add_addresses(model, osm)
    for nid, tags in osm.node_tags.items():
        lon, lat = osm.nodes[nid]
        x, y = native(lon, lat)
        if tags.get("place") in PLACES and "name" in tags:
            model.places[nid] = Place(nid, [tags["name"]], PLACES[tags["place"]], x, y, source={"osm_node": nid})
        cat = poi_category(tags)
        if cat and "name" in tags:
            fields = {k[5:]: v for k, v in tags.items() if k.startswith("addr:")}
            if "phone" in tags:
                fields["phone"] = tags["phone"]
            model.pois[nid] = Poi(nid, tags["name"], cat, x, y, fields, {"osm_node": nid})
    return model


def _add_addresses(model: RoadModel, osm: OsmData, max_m: float = 80.0) -> None:
    """Assign address points to the nearest link of the same street, by side."""
    by_street = defaultdict(list)
    for l in model.links.values():
        for n in l.names:
            by_street[normalize_name(n)].append(l)
    points = []
    for nid, tags in osm.node_tags.items():
        if "addr:housenumber" in tags and "addr:street" in tags:
            points.append((osm.nodes[nid], tags))
    for wid, (tags, refs) in osm.ways.items():
        if "addr:housenumber" in tags and "addr:street" in tags and refs:
            pts = [osm.nodes[n] for n in refs if n in osm.nodes]
            if pts:
                points.append(((sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)), tags))
    found = defaultdict(lambda: defaultdict(list))     # link id -> side -> [(t, number)]
    for (lon, lat), tags in points:
        m = re.match(r"(\d+)", tags["addr:housenumber"])
        if not m:
            continue
        number = int(m.group(1))
        p = native(lon, lat)
        best = None
        for l in by_street.get(normalize_name(tags["addr:street"]), ()):
            pts = [model.nodes[l.start]] + list(l.shape) + [model.nodes[l.end]]
            run = 0.0
            for a, b in zip(pts, pts[1:]):
                d, t, side = _project(a, b, p)
                seg = _len(a, b)
                if best is None or d < best[0]:
                    best = (d, l.id, side, run + t * seg)
                run += seg
        if best and best[0] <= max_m:
            found[best[1]][best[2]].append((best[3], number))
    for lid, sides in found.items():
        link = model.links[lid]
        for side, items in sides.items():
            numbers = []
            for _, n in sorted(items):
                if not numbers or numbers[-1] != n:
                    numbers.append(n)
            link.house_numbers += _ranges(side, numbers)


def _ranges(side: str, numbers: list) -> list:
    out = []
    for n in numbers:
        if out and out[-1].step == 2 and n - out[-1].end == 2 and out[-1].end >= out[-1].start:
            out[-1].end = n
        elif out and out[-1].step == 2 and out[-1].end - n == 2 and out[-1].end <= out[-1].start:
            out[-1].end = n
        else:
            out.append(HouseRange(side, n, n, 2))
    return out


def _metric(a, p):
    lat = p[1] * 0.000009
    return ((a[0] - p[0]) / 72000 * 111320 * math.cos(math.radians(lat)), (a[1] - p[1]) * 0.000009 * 111320)


def _len(a, b) -> float:
    dx, dy = _metric(b, a)
    return math.hypot(dx, dy)


def _project(a, b, p):
    ax, ay = _metric(a, p)
    bx, by = _metric(b, p)
    dx, dy = bx - ax, by - ay
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / ll))
    qx, qy = ax + t * dx, ay + t * dy
    cross = dx * (-ay) - dy * (-ax)          # point relative to the segment direction
    return math.hypot(qx, qy), t, "left" if cross > 0 else "right"


def from_osm_file(path: str, box: Optional[tuple] = None, cache: Optional[str] = None) -> RoadModel:
    """The road model of an OSM extract; with ``box`` (lon/lat min, max) only the part
    around it (see ``osm_pbf.read_osm_box``)."""
    want_way = lambda t: "highway" in t or ("addr:housenumber" in t and "addr:street" in t)
    want_node = lambda t: ("addr:housenumber" in t and "addr:street" in t) or "place" in t or poi_category(t) is not None
    if box is not None:
        from .osm_pbf import read_osm_box
        return from_osm(read_osm_box(path, box, ways=want_way, node_tags=want_node, cache=cache))
    return from_osm(read_osm(path, ways=want_way, node_tags=want_node))
