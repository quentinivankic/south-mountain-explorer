#!/usr/bin/env python3
"""Canada boundary_parts: one way-backed area whose park is mapped as the area's own boundary way plus a few
detached same-name boundary ways (OSM mapped the park in separate pieces).

Registry opt-in, per entry, Canada only, absent by default:
    boundary_parts: {"way_ids": [<closed same-name boundary way>, ...], "reason": "<why these are parts of this park>"}

`ca_publish.py check-boundary-unique` normally refuses an area when another boundary carries the same name
(hold: name-collision). With this key it lifts that refusal only when every gate below passes; the engine itself
already unions the same-name polygons of a way-backed area, so nothing downstream changes. Gates, all fail closed
(CaPartsError -> check-boundary-unique raises, ca-run-area.sh stops):
  1. set equality: the same-name boundary set in the AOI is exactly the area's own way plus the listed ways, so a
     polygon that later appears in OSM under the same name fails closed (checked by ca_publish);
  2. the own way and every listed way are present, closed rings with a valid polygon, the exact area name, and a
     park-class tag (the engine's own park test);
  3. a listed part overlaps the area's own polygon by at most 1% of the part;
  4. a listed part is at most 50% of the area's own polygon (a detached piece, not the other half of the park);
  5. a listed part lies within 500 m of the area's own polygon;
  6. same operator when both the own way and the part carry an operator tag.
The returned report lists each part's size, distance and overlap. Nothing here edits OSM or shared engine code.
"""
from __future__ import annotations
import math
import unicodedata
from pathlib import Path
from typing import Any

PARTS_KEYS = {"way_ids", "reason"}
MAX_PARTS = 5
MAX_OVERLAP = 0.01          # of the part's own area
MAX_PART_SHARE = 0.50       # of the area's own polygon
MAX_DISTANCE_M = 500.0


class CaPartsError(Exception):
    pass


def validate_boundary_parts(value: object, own_way_id: int, where: str = "boundary_parts") -> dict:
    """The validated opt-in, or CaPartsError. Shared by ca_publish.load_registry."""
    if not isinstance(value, dict) or set(value) != PARTS_KEYS:
        raise CaPartsError(f"{where} must be exactly {{way_ids, reason}}")
    ids = value["way_ids"]
    if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_PARTS
            or not all(isinstance(i, int) and not isinstance(i, bool) and i > 0 for i in ids)
            or len(set(ids)) != len(ids)):
        raise CaPartsError(f"{where}: way_ids must be 1 to {MAX_PARTS} distinct positive way ids")
    if own_way_id in ids:
        raise CaPartsError(f"{where}: way_ids must not list the area's own way {own_way_id}")
    reason = value["reason"]
    if not isinstance(reason, str) or not reason.strip() or reason != reason.strip():
        raise CaPartsError(f"{where}: reason must be non-empty text")
    return value


def is_park_class(tags: dict[str, str]) -> bool:
    """The engine's park test (trailforge/assemble/areas.py _is_park_area)."""
    if tags.get("boundary") in ("national_park", "protected_area", "national_forest"):
        return True
    if tags.get("leisure") in ("nature_reserve", "park"):
        return True
    return "protect_class" in tags


def _read_ways(pbf: Path, wanted: set[int]) -> dict[int, dict[str, Any]]:
    import osmium
    found: dict[int, dict[str, Any]] = {}

    class _H(osmium.SimpleHandler):
        def way(self, w):
            if w.id not in wanted:
                return
            try:
                coords = [(n.lon, n.lat) for n in w.nodes]
            except Exception:  # a node outside the extract
                coords = []
            found[w.id] = {"tags": {t.k: t.v for t in w.tags}, "coords": coords}
    _H().apply_file(str(pbf), locations=True)
    return found


def _polygon(way_id: int, item: dict[str, Any], name: str, label: str):
    from shapely.geometry import Polygon
    tags, coords = item["tags"], item["coords"]
    if len(coords) < 4 or coords[0] != coords[-1]:
        raise CaPartsError(f"{label}: way {way_id} is not a closed ring in the AOI")
    if unicodedata.normalize("NFC", tags.get("name", "")) != unicodedata.normalize("NFC", name):
        raise CaPartsError(f"{label}: way {way_id} is named {tags.get('name')!r}, not exactly {name!r}")
    if not is_park_class(tags):
        raise CaPartsError(f"{label}: way {way_id} has no park-class tag")
    poly = Polygon(coords)
    if not poly.is_valid or poly.area <= 0:
        raise CaPartsError(f"{label}: way {way_id} is not a valid polygon")
    return poly


def _project(poly, lat0: float):
    from shapely.ops import transform
    ky = 111320.0
    kx = ky * math.cos(math.radians(lat0))
    return transform(lambda x, y, z=None: (x * kx, y * ky), poly)


def check_parts(pbf: Path, entry: dict[str, Any], matches: list[tuple[str, int]]) -> list[dict[str, Any]]:
    """Run every gate for one entry; `matches` is ca_publish.boundary_name_matches for the area name. Returns the
    per-part evidence, or raises CaPartsError."""
    aid, name = entry["id"], entry["name"]
    own_id = entry["way_id"]
    spec = validate_boundary_parts(entry["boundary_parts"], own_id, f"{aid}: boundary_parts")
    ids = spec["way_ids"]
    want = sorted([("way", own_id)] + [("way", i) for i in ids])
    if sorted(matches) != want:
        raise CaPartsError(f"{aid}: boundary_parts needs the same-name boundaries to be exactly way {own_id} plus "
                           f"{ids}, found {sorted(matches)}; hold it as name-collision")
    ways = _read_ways(pbf, {own_id, *ids})
    missing = [i for i in (own_id, *ids) if i not in ways]
    if missing:
        raise CaPartsError(f"{aid}: boundary_parts ways {missing} are not in the AOI extract")
    own_geo = _polygon(own_id, ways[own_id], name, aid)
    lat0 = own_geo.centroid.y
    own = _project(own_geo, lat0)
    own_op = ways[own_id]["tags"].get("operator")
    report = []
    for i in ids:
        part = _project(_polygon(i, ways[i], name, aid), lat0)
        overlap = own.intersection(part).area / part.area
        share = part.area / own.area
        dist = own.distance(part)
        part_op = ways[i]["tags"].get("operator")
        if overlap > MAX_OVERLAP:
            raise CaPartsError(f"{aid}: part way {i} overlaps the area's own polygon by {overlap:.1%} "
                               f"(limit {MAX_OVERLAP:.0%})")
        if share > MAX_PART_SHARE:
            raise CaPartsError(f"{aid}: part way {i} is {share:.1%} of the area's own polygon "
                               f"(limit {MAX_PART_SHARE:.0%}): not a detached part")
        if dist > MAX_DISTANCE_M:
            raise CaPartsError(f"{aid}: part way {i} is {dist:.0f} m from the area's own polygon "
                               f"(limit {MAX_DISTANCE_M:.0f} m)")
        if own_op and part_op and own_op != part_op:
            raise CaPartsError(f"{aid}: part way {i} operator {part_op!r} differs from the area's {own_op!r}")
        report.append({"way_id": i, "part_sqmi": round(part.area / 2589988.11, 4),
                       "share_of_own": round(share, 4), "overlap": round(overlap, 4),
                       "distance_m": round(dist, 1), "operator": part_op})
    return report
