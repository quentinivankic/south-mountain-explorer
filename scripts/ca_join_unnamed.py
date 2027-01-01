#!/usr/bin/env python3
"""Canada join_unnamed: append the listed UNNAMED OSM ways to ONE named assembled trail that has broken into pieces.
Runs in scripts/ca-run-area.sh (relation- or way-backed area) after the optional adopt_ways / hiking_tag_wins / way_name_overrides / leg_merges
steps and before ca_trail_filter, only for an area whose registry entry has `join_unnamed`. The assembler groups
ways by name, so a free hiking-class way with NO name that lies between two pieces of a trail is never attached,
and `adopt_ways` refuses because an assembled trail already has the name. Each entry
  {trail, way_ids, reason, source}
appends exactly the listed ways (whole, never cut, never straightened, no invented geometry) to the one assembled
trail named `trail`. Absent key = this step never runs and every output is byte-identical.
Gates. Every gate fails closed; ANY failing entry fails the WHOLE area (exit 2, "SAFETY BLOCK: join_unnamed gate N
(...)"; trails file untouched):
  1  exactly one assembled trail carries the name, with at least 2 pieces (5 m rule); every listed way is needed
     (removing it leaves more pieces, so it touches two DIFFERENT pieces: a spur or a redundant way is refused) and
     both of its ends attach to the trail or to another listed way;
  2  each way has no name (or exactly the trail name) and is highway=path|footway|steps|pedestrian (no track,
     cycleway, bridleway, service or road class; no sidewalk/crossing footway, no area);
  3  strict tag allow-list: access and foot absent or yes|permissive|designated; no bicycle=designated, no
     mtb:scale*, piste:*, ski, nordic, snowmobile, seasonal, winter_road, informal (anything but "no"), no lifecycle
     key (disused, abandoned, construction, proposed, planned, ... bare or as a prefix), no non-prohibiting motor tag,
     no conditional/directional access form;
  4  each way is listed by id (no discovery), is in the extract, lies at least 90% inside the area boundary, is not a
     member of any assembled trail of the area, and has at most 10% of its length within 10 m of any other live
     trail of the province (the live geometry files of the province, plus the area's other assembled trails);
  5  added length at most max(3 x gap, gap + 150 m) and at most 0.25 mi per entry; the widest bridged gap at most
     200 m (gap = minimum-spanning-tree distance between the pieces the ways join);
  6  source is a real https page (no placeholder host) and reason names every OSM way id;
  7  the result has strictly fewer pieces than before, and no other trail in the area changes.
No OSM edit is made; nothing here touches shared engine code.
"""
from __future__ import annotations
import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ca_adopt_ways  # noqa: E402
import ca_trail_filter  # noqa: E402
JU_KEYS = {"trail", "way_ids", "reason", "source"}
MAX_WAYS = 8
M_PER_MI = 1609.344
LINK_M = 5.0                  # the 5 m rule: an end within 5 m of another piece (or a crossing) joins them
MIN_INSIDE = 0.90
MAX_OVERLAP = 0.10
OVERLAP_M = 10.0
MAX_GAP_M = 200.0
MAX_ADD_MI = 0.25
ALLOWED_HIGHWAY = frozenset({"path", "footway", "steps", "pedestrian"})
BAD_FOOTWAY = frozenset({"sidewalk", "crossing", "traffic_island"})
OK_ACCESS = frozenset({"yes", "permissive", "designated"})
# Keys that refuse the way when present with any value but "no" (exact key or a `<key>:` prefix).
BAN_PREFIXES = ("mtb:scale", "piste", "ski", "nordic", "snowmobile", "seasonal", "winter_road", "ice_road", "informal")
LIFECYCLE = ("disused", "abandoned", "construction", "proposed", "planned", "demolished", "razed", "removed", "was")
ACCESS_BASES = ("access", "foot", "bicycle", "motor_vehicle", "vehicle", "motorcar")
PLACEHOLDER_LABELS = frozenset({"example", "localhost", "test", "invalid", "local", "placeholder", "tbd", "todo",
                               "yourwebsite", "yoursite", "yourdomain", "mydomain", "mysite", "domain", "website"})
PLACEHOLDER_PATH = re.compile(r"placeholder|\btbd\b|\btodo\b|xxx|lorem", re.I)
class JoinError(Exception):
    def __init__(self, gate: int, message: str) -> None:
        super().__init__(f"join_unnamed gate {gate} ({GATE_NAMES[gate]}): {message}")
        self.gate = gate
GATE_NAMES = {1: "trail and pieces", 2: "way class", 3: "tag allow-list", 4: "listed, inside, unowned",
              5: "length and gap", 6: "source", 7: "result"}
def _posint(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0
def validate_join_unnamed(items: object, where: str = "join_unnamed") -> list[dict]:
    """The validated list, or JoinError (gate 6 for source/reason, gate 1 for the entry shape). Shared by
    ca_publish.load_registry. Way-id and source checks run here so a bad registry never reaches the runner."""
    if not isinstance(items, list) or not items:
        raise JoinError(1, f"{where} must be a non-empty list when present")
    trails: set[str] = set()
    used: set[int] = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != JU_KEYS:
            raise JoinError(1, f"{where} entries need exactly {sorted(JU_KEYS)}")
        label = f"{where} {item.get('trail')!r}"
        try:
            ca_trail_filter._clean_text(item["trail"], where, "trail")
        except ca_trail_filter.FilterError as error:
            raise JoinError(1, str(error)) from None
        key = ca_trail_filter.fold(item["trail"])
        if key in trails:
            raise JoinError(1, f"{where} repeats trail {item['trail']!r} (one entry per trail)")
        trails.add(key)
        ids = item["way_ids"]
        if (not isinstance(ids, list) or not ids or len(ids) > MAX_WAYS or not all(_posint(i) for i in ids)
                or len(set(ids)) != len(ids)):
            raise JoinError(4, f"{label}: way_ids must be 1..{MAX_WAYS} unique positive integers (listed by id)")
        if used & set(ids):
            raise JoinError(4, f"{label}: a way id is already listed by another entry")
        used |= set(ids)
        _check_source(item, label)
    return items
def _check_source(item: dict, label: str) -> None:
    try:
        ca_trail_filter._check_source(item, label)
    except ca_trail_filter.FilterError as error:
        raise JoinError(6, str(error)) from None
    parsed = urlparse(item["source"])
    host = (parsed.hostname or "").lower().rstrip(".")
    if (not host or "." not in host or PLACEHOLDER_LABELS & set(host.split(".")) or re.fullmatch(r"[0-9.]+", host)
            or PLACEHOLDER_PATH.search(parsed.path + parsed.query)):
        raise JoinError(6, f"{label}: source {item['source']!r} is not a real page (placeholder or bare host)")
    if len(item["reason"].strip()) < 20:
        raise JoinError(6, f"{label}: reason must explain the join")
    missing = [i for i in item["way_ids"] if not re.search(rf"(?<![0-9]){i}(?![0-9])", item["reason"])]
    if missing:
        raise JoinError(6, f"{label}: reason must name every OSM way id (missing {missing[:6]})")
# ------------------------------------------------------------------ tags --
def _banned(key: str) -> bool:
    return any(key == p or key.startswith(p + ":") for p in BAN_PREFIXES) \
        or key.startswith("mtb:scale")
def way_class_problems(wid: int, tags: dict[str, str], trail: str) -> list[str]:
    """Gate 2: name and highway class."""
    out = []
    name = tags.get("name")
    if name is not None and ca_trail_filter.fold(name) != ca_trail_filter.fold(trail):
        out.append(f"way {wid}: named {name!r} (only an unnamed way, or one named {trail!r}, may be joined)")
    for key, value in tags.items():
        if (key.startswith("name:") or key.endswith("_name")) and ca_trail_filter.fold(value) != ca_trail_filter.fold(trail):
            out.append(f"way {wid}: {key}={value!r}")
    if tags.get("highway") not in ALLOWED_HIGHWAY:
        out.append(f"way {wid}: highway={tags.get('highway')!r} is not one of {sorted(ALLOWED_HIGHWAY)}")
    if tags.get("footway") in BAD_FOOTWAY:
        out.append(f"way {wid}: footway={tags['footway']}")
    if tags.get("area") == "yes":
        out.append(f"way {wid}: area=yes")
    return out
def tag_problems(wid: int, tags: dict[str, str]) -> list[str]:
    """Gate 3: the strict tag allow-list."""
    out = []
    for key in ("access", "foot"):
        if key in tags and tags[key] not in OK_ACCESS:
            out.append(f"way {wid}: {key}={tags[key]}")
    if tags.get("bicycle") == "designated":
        out.append(f"way {wid}: bicycle=designated")
    for key, value in sorted(tags.items()):
        if key.startswith(("access:", "foot:")) and value not in OK_ACCESS:
            out.append(f"way {wid}: {key}={value}")
        if _banned(key) and value != "no":
            out.append(f"way {wid}: {key}={value}")
        for prefix in LIFECYCLE:
            if (key == prefix and value != "no") or key.startswith(prefix + ":"):
                out.append(f"way {wid}: lifecycle tag {key}={value}")
        if key.split(":", 1)[0] in ACCESS_BASES and ":" in key and key.split(":", 1)[0] != "motor_vehicle":
            if any(s in key for s in (":conditional", ":forward", ":backward", ":lanes", ":seasonal")):
                out.append(f"way {wid}: {key}={value}")
    for key in ca_adopt_ways.motor_tags(tags):
        out.append(f"way {wid}: motor access {key}={tags[key]}")
    if tags.get("highway") in ("proposed", "construction", "abandoned", "disused"):
        out.append(f"way {wid}: highway={tags['highway']}")
    return sorted(set(out))
# -------------------------------------------------------------- geometry --
def _xy(lines: list[list[tuple[float, float]]], lat0: float) -> list[Any]:
    from shapely.geometry import LineString
    kx = 111320.0 * math.cos(math.radians(lat0))
    return [LineString([(lon * kx, lat * 110574.0) for lon, lat in line]) for line in lines if len(line) >= 2]
def _labels(lines: list[Any], thr: float = LINK_M) -> list[int]:
    """Component label per line under the 5 m rule: an end within thr of another line, or a crossing, joins."""
    import numpy as np
    import shapely
    n = len(lines)
    parent = list(range(n))
    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    if n > 1:
        arr = np.array(lines, dtype=object)
        touch = np.zeros((n, n), dtype=bool)
        for end in (0, -1):
            pts = shapely.points([ln.coords[end] for ln in lines])
            d = shapely.distance(pts[:, None], arr[None, :])
            touch |= (d <= thr) | (d.T <= thr)
        touch |= shapely.intersects(arr[:, None], arr[None, :])
        for i, j in zip(*np.where(touch)):
            parent[find(int(i))] = find(int(j))
    return [find(i) for i in range(n)]
def _count(labels: list[int]) -> int:
    return len(set(labels))
def _line_lengths_m(lines: list[list[tuple[float, float]]]) -> float:
    return sum(ca_adopt_ways._line_m(ln) for ln in lines)
def _mst(groups: list[list[int]], lines: list[Any]) -> list[float]:
    """Edges of the minimum spanning tree over the given groups of line indices (distance between groups)."""
    from shapely.ops import unary_union
    geoms = [unary_union([lines[i] for i in g]) for g in groups]
    n = len(geoms)
    dist = {(i, j): float(geoms[i].distance(geoms[j])) for i in range(n) for j in range(i + 1, n)}
    tree, edges = {0}, []
    while len(tree) < n:
        best = min((dist[(min(i, j), max(i, j))], j) for i in tree for j in range(n) if j not in tree)
        edges.append(best[0])
        tree.add(best[1])
    return edges
def _overlap_share(way: list[tuple[float, float]], others: list[list[tuple[float, float]]]) -> float:
    """Share of the way's length within OVERLAP_M of any other trail line."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    lons, lats = [p[0] for p in way], [p[1] for p in way]
    pad = 0.01
    near = [o for o in others if o and min(p[0] for p in o) <= max(lons) + pad and max(p[0] for p in o) >= min(lons) - pad
            and min(p[1] for p in o) <= max(lats) + pad and max(p[1] for p in o) >= min(lats) - pad]
    if not near:
        return 0.0
    lat0 = sum(lats) / len(lats)
    ways_xy = _xy([way], lat0)[0]
    buf = unary_union([g.buffer(OVERLAP_M) for g in _xy(near, lat0)])
    return float(ways_xy.intersection(buf).length) / max(ways_xy.length, 1e-9)
def _trail_lines(feature: dict) -> list[list[tuple[float, float]]]:
    geom = feature.get("geometry") or {}
    coords = geom.get("coordinates") or []
    if geom.get("type") == "LineString":
        coords = [coords]
    elif geom.get("type") != "MultiLineString":
        raise JoinError(1, f"trail {feature['properties'].get('name')!r} has no line geometry")
    return [[(float(p[0]), float(p[1])) for p in part] for part in coords if len(part) >= 2]
# ------------------------------------------------------------------ build --
def build(entries: list[dict], features: list[dict], ways: dict[int, dict], boundary: Any,
          others_lines: list[list[tuple[float, float]]], area_name: str) -> tuple[list[dict], list[dict]]:
    """(features after, per-entry evidence). Raises JoinError (with the failing gate) on any failed check. The
    input features are not mutated. `others_lines`: (lon, lat) lines of the other live trails of the province
    (T's own live geometry already left out)."""
    from shapely.geometry import LineString, Point
    out = copy.deepcopy(features)
    evidence = []
    for entry in entries:
        name, ids = entry["trail"], entry["way_ids"]
        label = f"{name!r}"
        _check_source(entry, label)
        # ---- gate 1: the trail
        hits = [i for i, f in enumerate(out) if (f.get("properties") or {}).get("name") == name
                and (f.get("properties") or {}).get("kind") != "poi"]
        if len(hits) != 1:
            raise JoinError(1, f"{label}: {len(hits)} assembled trails carry this name "
                               f"({'stale entry' if not hits else 'ambiguous'}), exactly one is required")
        feat = out[hits[0]]
        own_lines = _trail_lines(feat)
        # ---- gates 2, 3, 4 (per way)
        missing = [i for i in ids if i not in ways]
        if missing:
            raise JoinError(4, f"{label}: ways missing from the extract: {missing[:8]}")
        problems = [p for i in ids for p in way_class_problems(i, ways[i]["tags"], name)]
        if problems:
            raise JoinError(2, f"{label}: " + "; ".join(problems[:6]))
        problems = [p for i in ids for p in tag_problems(i, ways[i]["tags"])]
        if problems:
            raise JoinError(3, f"{label}: " + "; ".join(problems[:6]))
        owned = sorted(i for f in out for i in ((f.get("properties") or {}).get("member_ways") or []) if i in ids)
        if owned:
            raise JoinError(4, f"{label}: ways already in an assembled trail: {owned[:8]}")
        if boundary is None:
            raise JoinError(4, f"{label}: no exact-area boundary file to check the ways against")
        inside_m = total_m = 0.0
        overlaps = {}
        other_area_lines = [ln for j, f in enumerate(out) if j != hits[0]
                            and (f.get('geometry') or {}).get('type') in ('LineString', 'MultiLineString')
                            for ln in _trail_lines(f)]
        for i in ids:
            coords = [tuple(c) for c in ways[i]["coords"]]
            length = ca_adopt_ways._line_m(coords)
            ins = sum(ca_adopt_ways._line_m(list(s.coords)) for s in ca_adopt_ways._lines_of(LineString(coords).intersection(boundary)))
            total_m += length
            inside_m += ins
            if ins < MIN_INSIDE * length:
                raise JoinError(4, f"{label}: way {i} is {ins / max(length, 1e-9):.0%} inside the boundary (needs {MIN_INSIDE:.0%})")
            share = _overlap_share(coords, others_lines + other_area_lines)
            overlaps[i] = round(share, 3)
            if share > MAX_OVERLAP:
                raise JoinError(4, f"{label}: way {i} has {share:.0%} of its length within {OVERLAP_M:g} m of another "
                                   f"live trail (at most {MAX_OVERLAP:.0%})")
        # ---- gate 1 (structure), 5, 7
        lat0 = sum(p[1] for ln in own_lines for p in ln) / sum(len(ln) for ln in own_lines)
        way_coords = [[tuple(c) for c in ways[i]["coords"]] for i in ids]
        own_xy = _xy(own_lines, lat0)
        way_xy = _xy(way_coords, lat0)
        before = _labels(own_xy)
        pieces_before = _count(before)
        if pieces_before < 2:
            raise JoinError(1, f"{label}: the trail is one piece already (at least 2 pieces are required)")
        after = _labels(own_xy + way_xy)
        pieces_after = _count(after)
        nown = len(own_xy)
        for k, i in enumerate(ids):
            rest = own_xy + way_xy[:k] + way_xy[k + 1:]
            if _count(_labels(rest)) <= pieces_after:
                raise JoinError(1, f"{label}: way {i} is not needed (removing it leaves {_count(_labels(rest))} "
                                   f"piece(s), not more than the {pieces_after} after the join): a spur, a loop "
                                   "on one piece or a redundant way is refused")
            ends_ok = 0
            for end in (0, -1):
                pt = Point(way_xy[k].coords[end])
                if any(pt.distance(g) <= LINK_M for g in own_xy + way_xy[:k] + way_xy[k + 1:]):
                    ends_ok += 1
            if ends_ok < 2:
                raise JoinError(1, f"{label}: way {i} has a free end (both ends must attach within {LINK_M:g} m)")
        groups: dict[int, list[int]] = {}
        for idx, lab in enumerate(before):
            groups.setdefault(lab, []).append(idx)
        piece_groups = list(groups.values())
        merged: dict[int, list[list[int]]] = {}
        for g in piece_groups:
            merged.setdefault(after[g[0]], []).append(g)
        gaps = [e for gs in merged.values() if len(gs) > 1 for e in _mst(gs, own_xy)]
        gap_total, gap_max = sum(gaps), max(gaps, default=0.0)
        if gap_max > MAX_GAP_M:
            raise JoinError(5, f"{label}: the bridged gap is {gap_max:.0f} m (at most {MAX_GAP_M:g} m)")
        limit_m = min(max(3 * gap_total, gap_total + 150.0), MAX_ADD_MI * M_PER_MI)
        if total_m > limit_m:
            raise JoinError(5, f"{label}: adds {total_m:.0f} m, over the {limit_m:.0f} m limit "
                               f"(max(3 x gap, gap + 150 m) of a {gap_total:.0f} m gap, and {MAX_ADD_MI} mi)")
        _check_result(pieces_before, pieces_after, label)
        props = feat["properties"]
        props["member_ways"] = list(props.get("member_ways") or []) + list(ids)
        props["length_mi"] = round(float(props.get("length_mi") or 0) + total_m / M_PER_MI, 3)
        props["join_unnamed_ways"] = list(ids)
        props["join_unnamed_source"] = entry["source"]
        geom = feat["geometry"]
        geom_parts = [list(map(list, ln)) for ln in own_lines] + [[list(c) for c in w] for w in way_coords]
        feat["geometry"] = {"type": "MultiLineString", "coordinates": geom_parts}
        evidence.append({"trail": name, "way_ids": ids, "pieces_before": pieces_before, "pieces_after": pieces_after,
                         "gap_m": round(gap_total, 1), "widest_gap_m": round(gap_max, 1),
                         "added_m": round(total_m, 1), "added_mi": round(total_m / M_PER_MI, 3),
                         "limit_m": round(limit_m, 1), "inside_share": round(inside_m / max(total_m, 1e-9), 3),
                         "overlap_share": overlaps, "source": entry["source"], "reason": entry["reason"]})
    _assert_others_unchanged(features, out, [e["trail"] for e in entries])
    return out, evidence
def _check_result(pieces_before: int, pieces_after: int, label: str) -> None:
    """Gate 7: strictly fewer pieces than before."""
    if pieces_after >= pieces_before:
        raise JoinError(7, f"{label}: {pieces_before} pieces before, {pieces_after} after (must be fewer)")
def _assert_others_unchanged(before: list[dict], after: list[dict], names: list[str]) -> None:
    """Gate 7: only the named trails differ, and nothing was added or removed."""
    if len(before) != len(after):
        raise JoinError(7, "the number of assembled trails changed")
    for b, a in zip(before, after):
        if (b.get("properties") or {}).get("name") in names and (b.get("properties") or {}).get("kind") != "poi":
            continue
        if json.dumps(b, sort_keys=True) != json.dumps(a, sort_keys=True):
            raise JoinError(7, f"trail {(b.get('properties') or {}).get('name')!r} changed and is not listed")
# --------------------------------------------------------------------- io --
def load_live_lines(live_dir: Path, area_id: str, skip_names: set[str]) -> list[list[tuple[float, float]]]:
    """(lon, lat) lines of every live trail of the province (`*-ca-<prov>.json` in live_dir), except the trails of
    THIS area whose folded name is in skip_names (the trails being joined). Fails closed (gate 4) when the
    directory or the province's files are missing, so the ownership check can never be skipped silently."""
    prov = area_id.rsplit("-", 1)[-1]
    if not live_dir.is_dir():
        raise JoinError(4, f"live geometry directory {live_dir} is missing (cannot prove the ways are unowned)")
    files = sorted(live_dir.glob(f"*-ca-{prov}.json"))
    if not files:
        raise JoinError(4, f"no live geometry files for province {prov} in {live_dir}")
    lines: list[list[tuple[float, float]]] = []
    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        own = doc.get("id") == area_id
        for trail in doc.get("trails") or []:
            if own and ca_trail_filter.fold(trail.get("name")) in skip_names:
                continue
            for seg in trail.get("segments") or []:
                if len(seg) >= 2:
                    lines.append([(float(p[1]), float(p[0])) for p in seg])
    return lines
def load_boundary(trails_path: Path, area_name: str) -> Any:
    """The area's boundary: the sealed `<id>.exact-area.geojson` of a relation-backed area, else (way-backed area)
    the union of the same-name polygons in `<id>.areas.geojson`, the polygon the assemble clip already uses
    (check-boundary-unique guarantees the name is the area's own). None when neither exists."""
    found = ca_adopt_ways.load_boundary(trails_path)
    if found is not None:
        return found
    path = trails_path.with_name(trails_path.name.replace(".trails.geojson", ".areas.geojson"))
    if not path.is_file():
        return None
    from shapely.geometry import shape
    from shapely.ops import unary_union
    doc = json.loads(path.read_text(encoding="utf-8"))
    geoms = [shape(f["geometry"]) for f in doc.get("features") or []
             if (f.get("properties") or {}).get("name") == area_name and f.get("geometry")]
    return unary_union(geoms) if geoms else None
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--registry", required=True)
    ap.add_argument("--area-id", required=True)
    ap.add_argument("--pbf", required=True)
    ap.add_argument("--trails", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--live-dir", required=True, help="directory of the live area geometry files (public/areas/geom)")
    args = ap.parse_args(argv)
    try:
        registry = json.loads(Path(args.registry).read_text(encoding="utf-8"))
        entry = next((a for a in registry["areas"] if a["id"] == args.area_id), None)
        if entry is None or "join_unnamed" not in entry:
            raise JoinError(1, f"{args.area_id}: no join_unnamed in the registry")
        entries = validate_join_unnamed(entry["join_unnamed"], f"{args.area_id}: join_unnamed")
        trails_path = Path(args.trails)
        doc = json.loads(trails_path.read_text(encoding="utf-8"))
        fixes = {f["osm_name"]: f["name"] for f in entry.get("trail_name_fixes") or []}
        skip = {ca_trail_filter.fold(n) for e in entries for n in (e["trail"], fixes.get(e["trail"], e["trail"]))}
        others = load_live_lines(Path(args.live_dir), args.area_id, skip)
        ways = ca_adopt_ways.read_ways(args.pbf, {i for e in entries for i in e["way_ids"]})
        features, evidence = build(entries, doc["features"], ways, load_boundary(trails_path, entry["name"]), others,
                                   entry["name"])
    except (JoinError, ca_adopt_ways.AdoptError, OSError, ValueError, KeyError) as error:
        print(f"SAFETY BLOCK: {error}", file=sys.stderr)
        return 2
    doc["features"] = features
    trails_path.write_text(json.dumps(doc), encoding="utf-8")
    Path(args.report).write_text(json.dumps({"area": args.area_id, "joined": evidence}, indent=2) + "\n",
                                 encoding="utf-8")
    print(f"join_unnamed: {len(evidence)} trail(s) joined in {trails_path.name}")
    return 0
if __name__ == "__main__":
    sys.exit(main())
