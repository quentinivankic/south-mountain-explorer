#!/usr/bin/env python3
"""Canada extend_trail: close a gap in ONE assembled trail with a bridge of explicit OSM ways.
Runs in scripts/ca-run-area.sh after the optional builders (adopt_ways, hiking_tag_wins, way_name_overrides,
leg_merges) and before ca_trail_filter, only for an area whose registry entry has `extend_trail`. Each entry
{name, way_ids, source, reason[, max_added_mi]} appends the shortest path along the listed ways that joins two
DIFFERENT pieces of the named trail (the ways are cut at the joins, so only the bridge is added, never the rest of a
long way). The trail keeps its name and id; only its pieces and length change. It is a pure bridge: a path that would
only add a spur, or that does not reduce the number of pieces, is refused.
Every gate fails closed (exit 2 "SAFETY BLOCK", trails file untouched):
  - the entry shape (name, 1..5 distinct way ids, https source, reason, max_added_mi in (0, 5.0], default 1.0);
  - exactly one assembled trail carries the name and it has at least 2 pieces (pieces = parts within 3 m);
  - every listed way is in the extract; highway=path|footway|steps|pedestrian, or track|cycleway only with
    foot=yes|designated or membership of a route=hiking|foot relation; access only yes|permissive|designated when tagged, foot only yes|permissive|designated when tagged (so no private/no/customers/permit), mtb:scale or
    piste:type tag; no motor access tag that does not prohibit motors; not a member of a route=bicycle|mtb relation;
    not a spur-role (approach, connection, excursion, alternative) member of a route=hiking|foot relation;
  - no listed way is a member of any assembled trail: not of another trail, not of the target trail (a way the engine
    kept as a member but left out of the linework was left out on purpose), and not of a trail the registry's
    exclude_trails removes (the bridge must not bring a curated-out trail back);
  - the shortest path along the listed ways touches two different pieces and the result has fewer pieces;
  - every listed way is part of that path (a stale or surplus way fails);
  - the bridge is at most max_added_mi and at most twice the straight gap between the two pieces plus 30 m;
  - at most 10% of the bridge lies within 15 m of any other assembled trail (a bridge may not duplicate a trail);
  - at least 90% of the bridge lies inside the area boundary (the exact-area file must exist).
Nothing here touches shared engine code; no OSM edit is made. Absent key = this step never runs.
"""
from __future__ import annotations
import argparse
import heapq
import json
import math
import re
import sys
from pathlib import Path
from typing import Any
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ca_adopt_ways as aw  # noqa: E402
EXT_KEYS = {"name", "way_ids", "source", "reason"}
OPTIONAL_KEYS = {"max_added_mi"}
MAX_WAYS = 5
DEFAULT_MAX_ADDED_MI = 1.0
HARD_CAP_MI = 5.0
JOIN_M = 3.0                     # parts of a trail closer than this are one piece; a bridge end must be this close
GAP_FACTOR, GAP_SLACK_M = 2.0, 30.0
M_PER_MI = aw.M_PER_MI
MIN_INSIDE = aw.MIN_INSIDE
OVERLAP_M, MAX_OVERLAP_SHARE = 15.0, 0.10
SPUR_ROLES = frozenset({"approach", "connection", "excursion", "alternative"})
BIKE_ROUTES = frozenset({"bicycle", "mtb"})
ACCESS_OK = frozenset({"yes", "permissive", "designated"})
FOOT_OK = frozenset({"yes", "permissive", "designated"})
HIKE_HW = frozenset({"path", "footway", "steps", "pedestrian"})
CONDITIONAL_HW = frozenset({"track", "cycleway"})
M_PER_DEG = math.pi / 180 * 6371008.8
class ExtendError(Exception):
    pass
def validate_extend_trail(items: Any, where: str = "extend_trail") -> list[dict]:
    if not isinstance(items, list) or not items:
        raise ExtendError(f"{where} must be a non-empty list when present")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or not EXT_KEYS <= set(item) or set(item) - EXT_KEYS - OPTIONAL_KEYS:
            raise ExtendError(f"{where} entries need exactly {sorted(EXT_KEYS)} and may add {sorted(OPTIONAL_KEYS)}")
        name = item["name"]
        if not isinstance(name, str) or not name.strip() or name != name.strip():
            raise ExtendError(f"{where} name must be trimmed non-empty text: {name!r}")
        if name in seen:
            raise ExtendError(f"{where} repeats {name!r}")
        seen.add(name)
        ids = item["way_ids"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_WAYS or len(set(ids)) != len(ids)
                or not all(aw._posint(i) for i in ids)):
            raise ExtendError(f"{where} {name!r}: way_ids must be 1-{MAX_WAYS} distinct positive ints")
        if not isinstance(item["source"], str) or not re.fullmatch(r"https://[A-Za-z0-9.-]+(/\S*)?", item["source"]):
            raise ExtendError(f"{where} {name!r}: source must be an https URL")
        if not isinstance(item["reason"], str) or not item["reason"].strip():
            raise ExtendError(f"{where} {name!r}: reason must be non-empty text")
        if "max_added_mi" in item:
            cap = item["max_added_mi"]
            if not isinstance(cap, (int, float)) or isinstance(cap, bool) or not 0 < cap <= HARD_CAP_MI:
                raise ExtendError(f"{where} {name!r}: max_added_mi must be a number in (0, {HARD_CAP_MI}]")
    return items
def read_ways(pbf: str, wanted: set[int]) -> tuple[dict[int, dict], dict[int, list[tuple[str, str]]]]:
    """({way id: {tags, nodes, coords}}, {way id: [(route kind, member role)] of every route relation listing it})."""
    import osmium
    found: dict[int, dict] = {}
    routes: dict[int, list[tuple[str, str]]] = {}
    class _H(osmium.SimpleHandler):
        def way(self, w):
            if w.id in wanted:
                try:
                    coords = [(n.lon, n.lat) for n in w.nodes]
                except Exception:
                    return
                found[w.id] = {"tags": {t.k: t.v for t in w.tags}, "nodes": [n.ref for n in w.nodes], "coords": coords}
        def relation(self, r):
            tags = {t.k: t.v for t in r.tags}
            if tags.get("type") == "route":
                for m in r.members:
                    if m.type == "w" and m.ref in wanted:
                        routes.setdefault(m.ref, []).append((tags.get("route") or "", m.role))
    _H().apply_file(pbf, locations=True)
    return found, routes
def _project(lat0: float):
    k = math.cos(math.radians(lat0))
    return lambda p: (p[0] * k * M_PER_DEG, p[1] * M_PER_DEG)
def _pieces(lines_xy: list[list[tuple[float, float]]]) -> list[int]:
    """Piece label per line: lines within JOIN_M of each other share a label."""
    from shapely.geometry import LineString
    shapes = [LineString(c) for c in lines_xy]
    parent = list(range(len(shapes)))
    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(shapes)):
        for j in range(i + 1, len(shapes)):
            if shapes[i].distance(shapes[j]) <= JOIN_M:
                parent[find(i)] = find(j)
    return [find(i) for i in range(len(shapes))]
def _way_gate_problems(wid: int, way: dict, routes: dict[int, list[tuple[str, str]]]) -> list[str]:
    tags = way["tags"]
    memberships = routes.get(wid, [])
    hiking_member = any(kind in ("hiking", "foot") for kind, _role in memberships)
    problems = aw._way_problems(wid, way, [], HIKE_HW | CONDITIONAL_HW)
    if any(kind in BIKE_ROUTES for kind, _role in memberships):
        problems.append(f"way {wid}: member of a bicycle/mtb route relation")
    spur = sorted({role for kind, role in memberships if kind in ("hiking", "foot") and role in SPUR_ROLES})
    if spur:
        problems.append(f"way {wid}: spur-role member ({', '.join(spur)}) of a hiking route relation")
    if tags.get("highway") in CONDITIONAL_HW and not (tags.get("foot") in ("yes", "designated") or hiking_member):
        problems.append(f"way {wid}: highway={tags['highway']} needs foot=yes|designated or membership of a hiking route relation")
    if "access" in tags and tags["access"] not in ACCESS_OK:
        problems.append(f"way {wid}: access={tags['access']} is not one of {sorted(ACCESS_OK)}")
    if "foot" in tags and tags["foot"] not in FOOT_OK:
        problems.append(f"way {wid}: foot={tags['foot']} is not one of {sorted(FOOT_OK)}")
    if aw.motor_tags(tags):
        problems.append(f"way {wid}: motor access tags {aw.motor_tags(tags)}")
    return problems
def _lines(geometry: Any) -> list[list]:
    if not geometry:
        return []
    if geometry.get("type") == "LineString":
        return [geometry["coordinates"]]
    if geometry.get("type") == "MultiLineString":
        return list(geometry["coordinates"])
    return []
def build(entries: list[dict], ways: dict[int, dict], routes: dict[int, list[tuple[str, str]]],
          features: list[dict], boundary: Any) -> list[dict]:
    """Apply every entry to `features` in place; returns the per-entry evidence. Raises ExtendError on any failed gate."""
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union
    evidence = []
    for entry in entries:
        label = f"extend_trail {entry['name']!r}"
        hits = [f for f in features if (f.get("properties") or {}).get("name") == entry["name"]
                and (f.get("properties") or {}).get("kind") != "poi"]
        if len(hits) != 1:
            raise ExtendError(f"{label}: {len(hits)} assembled trails have this name (needs exactly 1)")
        feature = hits[0]
        props = feature["properties"]
        ids = entry["way_ids"]
        missing = [i for i in ids if i not in ways]
        if missing:
            raise ExtendError(f"{label}: ways missing from the extract: {missing[:8]}")
        problems = [p for i in ids for p in _way_gate_problems(i, ways[i], routes)]
        if problems:
            raise ExtendError(f"{label}: " + "; ".join(problems[:6]))
        taken = {w for f in features for w in (f.get("properties") or {}).get("member_ways") or []}
        clash = sorted(set(ids) & taken)
        if clash:
            raise ExtendError(f"{label}: ways already in an assembled trail: {clash[:8]}")
        geom = feature["geometry"]
        base = geom["coordinates"] if geom["type"] == "MultiLineString" else [geom["coordinates"]]
        base = [[(p[0], p[1]) for p in line] for line in base]
        proj = _project(sum(p[1] for line in base for p in line) / sum(len(line) for line in base))
        base_xy = [[proj(p) for p in line] for line in base]
        labels = _pieces(base_xy)
        n_before = len(set(labels))
        if n_before < 2:
            raise ExtendError(f"{label}: the trail is already one piece")
        # Graph of the listed ways (shared OSM node ids), then the shortest path between two different pieces.
        graph: dict[int, list[tuple[int, float, int]]] = {}
        node_xy: dict[int, tuple[float, float]] = {}
        node_ll: dict[int, tuple[float, float]] = {}
        for wid in ids:
            way = ways[wid]
            for ref, coord in zip(way["nodes"], way["coords"]):
                node_xy[ref] = proj(coord)
                node_ll[ref] = coord
            for a, b in zip(way["nodes"], way["nodes"][1:]):
                d = aw._haversine_m(node_ll[a], node_ll[b])
                graph.setdefault(a, []).append((b, d, wid))
                graph.setdefault(b, []).append((a, d, wid))
        union = {lab: unary_union([LineString(base_xy[i]) for i in range(len(base_xy)) if labels[i] == lab])
                 for lab in set(labels)}
        attach = {lab: [n for n in graph if Point(node_xy[n]).distance(u) <= JOIN_M] for lab, u in union.items()}
        best = None
        for lab_a, starts in attach.items():
            if not starts:
                continue
            dist = {n: 0.0 for n in starts}
            prev: dict[int, tuple[int, int]] = {}
            heap = [(0.0, n) for n in starts]
            heapq.heapify(heap)
            while heap:
                d, u = heapq.heappop(heap)
                if d > dist.get(u, math.inf):
                    continue
                for v, w, wid in graph[u]:
                    if d + w < dist.get(v, math.inf):
                        dist[v] = d + w
                        prev[v] = (u, wid)
                        heapq.heappush(heap, (d + w, v))
            for lab_b, ends in attach.items():
                if lab_b == lab_a:
                    continue
                for v in ends:
                    if v in dist and (best is None or dist[v] < best[0]):
                        best = (dist[v], lab_a, lab_b, v, prev, set(starts))
        if best is None:
            raise ExtendError(f"{label}: the listed ways do not join two different pieces of the trail "
                              f"(within {JOIN_M:g} m)")
        add_m, lab_a, lab_b, end, prev, starts = best
        nodes_path, used = [end], []
        while nodes_path[-1] not in starts:
            before_node, wid = prev[nodes_path[-1]]
            nodes_path.append(before_node)
            used.append(wid)
        nodes_path.reverse()
        bridge = [node_ll[n] for n in nodes_path]
        if len(bridge) < 2:
            raise ExtendError(f"{label}: the bridge has no length")
        unused = sorted(set(ids) - set(used))
        if unused:
            raise ExtendError(f"{label}: listed ways are not part of the bridge: {unused[:8]}")
        gap_m = union[lab_a].distance(union[lab_b])
        n_after = len(set(_pieces(base_xy + [[proj(p) for p in bridge]])))
        if n_after >= n_before:
            raise ExtendError(f"{label}: the bridge does not reduce the pieces ({n_before} -> {n_after})")
        cap_mi = float(entry.get("max_added_mi", DEFAULT_MAX_ADDED_MI))
        if add_m > cap_mi * M_PER_MI:
            raise ExtendError(f"{label}: the bridge is {add_m / M_PER_MI:.2f} mi, over max_added_mi {cap_mi:g}")
        if add_m > GAP_FACTOR * gap_m + GAP_SLACK_M:
            raise ExtendError(f"{label}: the bridge ({add_m:.0f} m) is over {GAP_FACTOR:g}x the {gap_m:.0f} m gap "
                              f"plus {GAP_SLACK_M:g} m (a detour)")
        others = [LineString([proj(p) for p in line]) for f in features
                  if f is not feature and (f.get("properties") or {}).get("kind") != "poi"
                  for line in _lines(f.get("geometry")) if len(line) >= 2]
        bridge_xy = LineString([proj(p) for p in bridge])
        overlap = (bridge_xy.intersection(unary_union(others).buffer(OVERLAP_M)).length / bridge_xy.length
                   if others else 0.0)
        if overlap > MAX_OVERLAP_SHARE:
            raise ExtendError(f"{label}: {overlap:.0%} of the bridge lies within {OVERLAP_M:g} m of another assembled "
                              f"trail (at most {MAX_OVERLAP_SHARE:.0%})")
        inside_m = 0.0
        if boundary is not None:
            inside_m = sum(aw._line_m(list(seg.coords)) for seg in aw._lines_of(LineString(bridge).intersection(boundary)))
        if boundary is None or inside_m < MIN_INSIDE * add_m:
            raise ExtendError(f"{label}: {inside_m / M_PER_MI:.2f} of {add_m / M_PER_MI:.2f} mi of the bridge are inside "
                              f"the boundary (needs {MIN_INSIDE:.0%}, and an exact-area boundary file)")
        feature["geometry"] = {"type": "MultiLineString",
                               "coordinates": [[list(p) for p in line] for line in base] + [[list(p) for p in bridge]]}
        props["member_ways"] = list(props.get("member_ways") or []) + sorted(set(used))
        props["length_mi"] = round((props.get("length_mi") or 0) + add_m / M_PER_MI, 3)
        props["extend_source"] = entry["source"]
        evidence.append({"name": entry["name"], "way_ids": ids, "added_mi": round(add_m / M_PER_MI, 3),
                         "gap_m": round(gap_m), "pieces_before": n_before, "pieces_after": n_after,
                         "inside_share": round(inside_m / add_m, 3), "overlap_share": round(overlap, 3), "source": entry["source"], "reason": entry["reason"],
                         "highways": sorted({ways[i]["tags"].get("highway") for i in used})})
    return evidence
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--registry", required=True)
    ap.add_argument("--area-id", required=True)
    ap.add_argument("--pbf", required=True)
    ap.add_argument("--trails", required=True)
    ap.add_argument("--report", required=True)
    args = ap.parse_args(argv)
    try:
        registry = json.loads(Path(args.registry).read_text(encoding="utf-8"))
        area = next((a for a in registry["areas"] if a["id"] == args.area_id), None)
        if area is None or "extend_trail" not in area:
            raise ExtendError(f"{args.area_id}: no extend_trail in the registry")
        entries = validate_extend_trail(area["extend_trail"], f"{args.area_id}: extend_trail")
        trails_path = Path(args.trails)
        doc = json.loads(trails_path.read_text(encoding="utf-8"))
        ways, routes = read_ways(args.pbf, {i for e in entries for i in e["way_ids"]})
        evidence = build(entries, ways, routes, doc["features"], aw.load_boundary(trails_path))
    except (ExtendError, aw.AdoptError, OSError, ValueError, KeyError) as error:
        print(f"SAFETY BLOCK: {error}", file=sys.stderr)
        return 2
    trails_path.write_text(json.dumps(doc), encoding="utf-8")
    Path(args.report).write_text(json.dumps({"area": args.area_id, "extended": evidence}, indent=2) + "\n",
                                 encoding="utf-8")
    print(f"extend_trail: {len(evidence)} trail(s) extended in {trails_path.name}")
    return 0
if __name__ == "__main__":
    sys.exit(main())
