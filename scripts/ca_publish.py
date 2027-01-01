#!/usr/bin/env python3
"""Registry-driven Canada publish helpers (N areas per run, one province per run).

Canada lane on the UNMODIFIED generic engine (no --region, no country flags). Cloned from
the earlier country-lane registry tooling with its rule sets, container machinery, update and remove
families removed. Nothing here calls R2/AWS; the sync workflow does that with the files this
script builds. Ids are hand-set `<slug>-ca-<prov>` (never generated), single state "Canada".

  select            resolve the dispatch `areas` input (ids or batch=<n>) against
                    trailforge/golden/ca-areas.json for ONE province; enforce the chunk cap
  prepare-areas     derive each area's boundary bbox from the PBF boundary relation/way,
                    check/propose the padded bbox + centre, write the per-area one-row
                    publish index. Fail closed on a missing or inconsistent registry bbox
  check-boundary-unique   fail closed unless exactly one boundary of the registry name sits
                    in the area's AOI extract (the generic engine unions same-name polygons)
  assert-expected   refuse unless a published geom matches the blessed table
  report-area       qualify: per-area report from the pipeline outputs
  qualify-aggregate qualify: merge per-area reports + proposed tables; fails closed on a
                    route listed in two areas of the set or in a nearby live area
  merge-index       append the new area rows to public/areas/index.json
  verify-staged / verify-commit   exact 2N+2 path allowlist, rows append-only
  derive-areas / build-candidates   splice N areas onto LIVE R2 bytes
  rollback-decide   per shared file restore/skip (refuse on third-party bytes)
                    plus the exact 2N keys to delete
  UPDATE mode (clone of the earlier country lane's reviewed update mode; republishes LIVE Canadian areas in place):
  replace-index     replace ONLY the listed areas' rows in public/areas/index.json (row identity kept;
                    registry `allow_rename` is the one opt-in for a name change)
  live-ca-ids / derive-update-areas / build-update-candidates
                    the update set = live Canadian areas whose repo files differ from live R2; shared
                    files = LIVE bytes with only those areas' records replaced in place
  rollback-decide-update   per overwritten object restore/skip (refuse on third-party bytes)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ca_adopt_ways  # noqa: E402
import ca_boundary_parts  # noqa: E402
import ca_hiking_tag_wins  # noqa: E402
import ca_leg_merge  # noqa: E402
import ca_join_unnamed  # noqa: E402
import ca_park_boundary  # noqa: E402
import ca_trail_filter  # noqa: E402
import ca_way_name_override  # noqa: E402
import r2_release_contract as contract  # noqa: E402
import simple_mols_publish as smp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / "trailforge" / "golden" / "ca-areas.json"
EXPECTED_PATH = ROOT / "trailforge" / "golden" / "ca-areas-expected.json"
INDEX_REPO = "public/areas/index.json"
BUNDLE_REPO = "ios/SouthMountainExplorer/Resources/areas-index.json"
REGISTRY_SCHEMA = "trekdex-ca-areas-v1"
EXPECTED_SCHEMA = "trekdex-ca-areas-expected-v1"
STATE = "Canada"
EXTRACT_BASE = "north-america/canada"
# Province code -> Geofabrik extract slug (one province per run). NT/NU are supported as territories.
PROVINCES = {
    "ab": "alberta", "bc": "british-columbia", "mb": "manitoba", "nb": "new-brunswick",
    "nl": "newfoundland-and-labrador", "ns": "nova-scotia", "on": "ontario",
    "pe": "prince-edward-island", "qc": "quebec", "sk": "saskatchewan", "yt": "yukon",
    "nt": "northwest-territories", "nu": "nunavut",
}
# Documented hold reasons (a held entry is skipped by batch= selection; name it in areas= to run it).
HOLD_REASONS = {
    "island", "np-nested", "name-collision", "duplicate-of-live", "needs-rescope",
    "merge-pending", "mtb-centre", "curated-do-not-ship", "few-trails", "municipal-deferred",
    "discovery-draft",  # unreviewed row from scripts/ca_discover.py; cleared only by per-area curation
}
# Curated per-area exclusions (registry `exclude_trails`): {"id": "n:<name>" | "n*:<name>", "name",
# "reason"}; applied by scripts/ca_trail_filter.py (fail closed on no match). The generic assembler
# writes no relation ids on its trails, so there is no r<id> selector.
EXCLUDE_ID = re.compile(r"^n:\S.*$")
EXCLUDE_ALL_ID = re.compile(r"^n\*:\S.*$")
EXCLUDE_KEYS = {"id", "name", "reason"}
DEFAULT_CHUNK = 25
HARD_MAX_CHUNK = 40
MAX_SYNC_AREAS = 120
PAD = 0.05
MARGIN_MIN = 0.02          # registry bbox must clear the boundary by this much...
MARGIN_MAX = 0.10          # ...and by no more than this
DEFAULT_MI_TOLERANCE = 0.05
SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*-ca-(" + "|".join(sorted(PROVINCES)) + r")$")
SHARED_KEYS = smp.SHARED_KEYS
CA_LON, CA_LAT = (-141.1, -52.0), (41.0, 84.0)


class CaError(Exception):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path, what: str) -> Any:
    try:
        return contract.strict_json_loads(Path(path).read_text(encoding="utf-8"), what)
    except (OSError, contract.InventoryError) as error:
        raise CaError(f"cannot read {what}: {error}") from error


def _write_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def province_of(area_id: str) -> str:
    return area_id.rsplit("-", 1)[1]


def pbf_url(province: str) -> str:
    # Geofabrik moved Canadian extracts to <base>/<slug>/<slug>-latest.osm.pbf (old flat URL 301s to a 404).
    slug = PROVINCES[province]
    return f"https://download.geofabrik.de/{EXTRACT_BASE}/{slug}/{slug}-latest.osm.pbf"


# ----------------------------------------------------------------- registry --

def _check_exclude_trails(aid: str, entry: dict[str, Any], field: str = "exclude_trails") -> None:
    if field not in entry:
        return
    items = entry[field]
    if not isinstance(items, list) or not items:
        raise CaError(f"{aid}: {field} must be a non-empty list when present")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != EXCLUDE_KEYS:
            raise CaError(f"{aid}: {field} entries need exactly {sorted(EXCLUDE_KEYS)}")
        if not all(isinstance(item[k], str) and item[k].strip() for k in EXCLUDE_KEYS):
            raise CaError(f"{aid}: {field} entry has an empty field: {item.get('id')!r}")
        ident, name = item["id"], item["name"]
        multi = bool(EXCLUDE_ALL_ID.fullmatch(ident))
        if (ident != unicodedata.normalize("NFC", ident) or name != unicodedata.normalize("NFC", name)
                or not (multi or EXCLUDE_ID.fullmatch(ident))):
            raise CaError(f"{aid}: {field} id/name is invalid: {ident!r}")
        if (ident.startswith("n:") and ident[2:] != name) or (multi and ident[3:] != name):
            raise CaError(f"{aid}: {field} {ident!r}: name must equal the id name")
        if ident in seen:
            raise CaError(f"{aid}: {field} repeats {ident!r}")
        seen.add(ident)


def _check_allow_rename(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in for an update-mode display-name change: {"from": <exact live name>, "reason": text}.
    The new name is the entry's display_name, so display_name is required."""
    if "allow_rename" not in entry:
        return
    item = entry["allow_rename"]
    if not isinstance(item, dict) or set(item) != {"from", "reason"}:
        raise CaError(f"{aid}: allow_rename needs exactly from and reason")
    for key in ("from", "reason"):
        if not isinstance(item[key], str) or not item[key].strip():
            raise CaError(f"{aid}: allow_rename.{key} must be non-empty text")
    if item["from"] != unicodedata.normalize("NFC", item["from"]):
        raise CaError(f"{aid}: allow_rename.from must be NFC text")
    if entry.get("display_name") is None:
        raise CaError(f"{aid}: allow_rename needs a display_name (the new name)")
    if item["from"] == entry["display_name"]:
        raise CaError(f"{aid}: allow_rename.from equals display_name; nothing to rename")


def _check_keep_trails(aid: str, entry: dict[str, Any]) -> None:
    """Official-source waiver that keeps a trail the vocabulary or stub rules would drop."""
    if "keep_trails" not in entry:
        return
    items = entry["keep_trails"]
    if not isinstance(items, list) or not items:
        raise CaError(f"{aid}: keep_trails must be a non-empty list when present")
    try:
        ca_trail_filter.validate_keep_trails(items, f"{aid}: keep_trails")
    except ca_trail_filter.FilterError as error:
        raise CaError(str(error)) from None


def _check_adopt_ways(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: name a set of unnamed OSM ways as one agency-listed trail (scripts/ca_adopt_ways.py)."""
    if "adopt_ways" not in entry:
        return
    try:
        ca_adopt_ways.validate_adopt_ways(entry["adopt_ways"], f"{aid}: adopt_ways")
    except ca_adopt_ways.AdoptError as error:
        raise CaError(str(error)) from None
    if "way_id" in entry:
        raise CaError(f"{aid}: adopt_ways needs a relation-backed entry (the exact-area boundary file)")
def _check_hiking_tag_wins(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: keep hiking ways the ingest filter drops for a skitour/nordic tag (scripts/ca_hiking_tag_wins.py)."""
    if "hiking_tag_wins" not in entry:
        return
    try:
        ca_hiking_tag_wins.validate_hiking_tag_wins(entry["hiking_tag_wins"], f"{aid}: hiking_tag_wins")
    except ca_hiking_tag_wins.HikingTagWinsError as error:
        raise CaError(str(error)) from None
    if "way_id" in entry:
        raise CaError(f"{aid}: hiking_tag_wins needs a relation-backed entry (the exact-area boundary file)")
    overlap = {i for e in entry.get("adopt_ways", []) for i in e["way_ids"]} & {
        i for e in entry["hiking_tag_wins"] for i in e.get("way_ids", [])}
    if overlap:
        raise CaError(f"{aid}: hiking_tag_wins and adopt_ways both list way ids {sorted(overlap)[:6]}")
def _check_way_name_overrides(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: name specific ways with the signed trail name an agency lists (scripts/ca_way_name_override.py)."""
    if "way_name_overrides" not in entry:
        return
    try:
        ca_way_name_override.validate_way_name_overrides(entry["way_name_overrides"], f"{aid}: way_name_overrides")
    except ca_way_name_override.NameOverrideError as error:
        raise CaError(str(error)) from None
    if "way_id" in entry:
        raise CaError(f"{aid}: way_name_overrides needs a relation-backed entry (the exact-area boundary file)")
    listed = {i for e in entry["way_name_overrides"] for i in e["way_ids"]}
    other = {i for e in entry.get("adopt_ways", []) for i in e["way_ids"]} | {
        i for e in entry.get("hiking_tag_wins", []) for i in e.get("way_ids", [])}
    if listed & other:
        raise CaError(f"{aid}: way_name_overrides and adopt_ways/hiking_tag_wins both list way ids "
                      f"{sorted(listed & other)[:6]}")
def _check_leg_merges(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: merge the OSM legs of one agency trail into one named trail (scripts/ca_leg_merge.py)."""
    if "leg_merges" not in entry:
        return
    try:
        ca_leg_merge.validate_leg_merges(entry["leg_merges"], f"{aid}: leg_merges")
    except ca_leg_merge.MergeError as error:
        raise CaError(str(error)) from None
    if "way_id" in entry:
        raise CaError(f"{aid}: leg_merges needs a relation-backed entry (the exact-area boundary file)")
    # The legs stop existing before the filter runs, so a registry row that still names one is stale.
    leg_names = {leg["name"] for e in entry["leg_merges"] for leg in e["legs"]}
    stale = {f["osm_name"] for f in entry.get("trail_name_fixes", [])} & leg_names
    stale |= {k["name"] for k in entry.get("keep_trails", [])} & leg_names
    stale |= {str(x["id"]).split(":", 1)[1] for x in entry.get("exclude_trails", [])
              if str(x.get("id", "")).startswith(("n:", "n*:"))} & leg_names
    if stale:
        raise CaError(f"{aid}: leg_merges legs are still named by trail_name_fixes/keep_trails/exclude_trails: "
                      f"{sorted(stale)[:4]}")
def _check_join_unnamed(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: append listed unnamed OSM ways to one named assembled trail (scripts/ca_join_unnamed.py)."""
    if "join_unnamed" not in entry:
        return
    try:
        items = ca_join_unnamed.validate_join_unnamed(entry["join_unnamed"], f"{aid}: join_unnamed")
    except ca_join_unnamed.JoinError as error:
        raise CaError(str(error)) from None
    listed = {i for e in items for i in e["way_ids"]}
    other = {i for key in ("adopt_ways", "hiking_tag_wins") for e in entry.get(key, []) for i in e.get("way_ids", [])}
    other |= {i for e in entry.get("way_name_overrides", []) for i in e.get("way_ids", [])}
    if listed & other:
        raise CaError(f"{aid}: join_unnamed and adopt_ways/hiking_tag_wins/way_name_overrides both list way ids "
                      f"{sorted(listed & other)[:6]}")
    gone = {str(x["id"]).split(":", 1)[1] for x in entry.get("exclude_trails", [])
            if str(x.get("id", "")).startswith(("n:", "n*:"))}
    stale = {e["trail"] for e in items} & gone
    if stale:
        raise CaError(f"{aid}: join_unnamed trails are excluded by exclude_trails (stale entry): {sorted(stale)[:4]}")
    legs = {leg["name"] for e in entry.get("leg_merges", []) for leg in e["legs"]}
    if {e["trail"] for e in items} & legs:
        raise CaError(f"{aid}: join_unnamed names a trail that leg_merges replaces")
def apply_leg_merge_id_plan(aid: str, geom: dict[str, Any], merges: list[dict[str, Any]], live_path: Path) -> None:
    """Registry `leg_merges` id plan: each merged trail must carry its planned `new_id`, none of the dropped
    `old_ids` may remain, and when the area is already live its trail ids must be the plan's "before" (every old
    id live) or "after" (new id live, no dropped old id) state; anything else is a stale plan. The geom is not
    changed."""
    trails = geom.get("trails") or []
    by_id = {t.get("id"): t for t in trails if isinstance(t, dict)}
    live_ids: set[Any] | None = None
    if live_path.is_file():
        live_ids = {t.get("id") for t in (_read_json(live_path, f"{aid} live geom").get("trails") or [])
                    if isinstance(t, dict)}
    for merge in merges:
        hits = [t for t in trails if isinstance(t, dict) and t.get("name") == merge["name"]]
        if len(hits) != 1 or hits[0].get("id") != merge["new_id"]:
            got = [t.get("id") for t in hits]
            raise CaError(f"{aid}: leg_merges {merge['name']!r} must publish as id {merge['new_id']!r} (got {got})")
        left = sorted(i for i in merge["old_ids"] if i != merge["new_id"] and i in by_id)
        if left:
            raise CaError(f"{aid}: leg_merges {merge['name']!r}: old leg ids still published: {left}")
        if live_ids is not None:
            before = set(merge["old_ids"]) <= live_ids
            after = merge["new_id"] in live_ids and not (set(merge["old_ids"]) - {merge["new_id"]}) & live_ids
            if not (before or after):
                raise CaError(f"{aid}: leg_merges {merge['name']!r}: the live trail ids match neither the old ids "
                              f"{merge['old_ids']} nor the merged result {merge['new_id']!r} (the id plan is stale)")
def _check_whole_route(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: publish listed trails with their complete geometry when this area holds at least 75% of the
    route (trailforge/assemble/ca_rules.py whole_route_decisions); the rivals' consistency is checked after
    the whole registry is read."""
    if "whole_route" not in entry:
        return
    try:
        _ca_rules().validate_whole_route(entry["whole_route"], f"{aid}: whole_route")
    except ValueError as error:
        raise CaError(str(error)) from None
    built = {e.get("name") for key in ("adopt_ways", "hiking_tag_wins", "way_name_overrides", "leg_merges")
             for e in entry.get(key, [])}
    clash = {e["name"] for e in entry["whole_route"]} & built
    if clash:
        raise CaError(f"{aid}: whole_route lists trails that adopt_ways/hiking_tag_wins/way_name_overrides/"
                      f"leg_merges build: {sorted(clash)[:4]}")
def _check_remnant_drop(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: drop the stray pieces of the named trails at publish (trailforge/assemble/ca_rules.py
    drop_stray_remnants; at most 0.1 mi unless the entry raises it, and more than 5 m from the main piece)."""
    if "remnant_drop" not in entry:
        return
    try:
        _ca_rules().validate_remnant_drop(entry["remnant_drop"], f"{aid}: remnant_drop")
    except ValueError as error:
        raise CaError(str(error)) from None
# Registry `container_from_routes` is mutually exclusive with every other per-area engine opt-in and boundary
# opt-in: a route-defined area has no polygon for them to act on, and one mechanism per area keeps each proof small.
CONTAINER_EXCLUSIVE = ("boundary_by_id", "dedupe_ring_way", "keep_park_boundary", "park_boundary", "span_waiver",
                       "small_polygon_waiver", "whole_route", "adopt_ways", "hiking_tag_wins", "way_name_overrides",
                       "leg_merges", "accept_gap", "keep_superroute", "remnant_drop", "center_cluster",
                       "boundary_parts", "join_unnamed")
def _check_container_from_routes(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in: the area is a ROUTE (relation_id = the anchor route relation), its container derived from the listed
    member ways (trailforge/assemble/areas.py ca_route_container). Long-distance rules stay in force: no listed
    name and not the anchor's own name may be a long-distance, winter, motorised, bike or portage name by the
    Canada trail vocabulary (the Bruce Trail main line and the Trans Canada Trail can never be listed)."""
    if "container_from_routes" not in entry:
        return
    if "way_id" in entry:
        raise CaError(f"{aid}: container_from_routes needs a relation-backed entry (relation_id = the anchor route)")
    clash = [key for key in CONTAINER_EXCLUSIVE if key in entry]
    if clash:
        raise CaError(f"{aid}: container_from_routes excludes {clash}")
    try:
        item = _ca_rules().validate_container_from_routes(entry["container_from_routes"], f"{aid}: container_from_routes")
    except ValueError as error:
        raise CaError(str(error)) from None
    for name in [item["anchor_name"], *item["way_names"]]:
        verdict = ca_trail_filter.vocabulary_category(name, "")
        if verdict is not None:
            raise CaError(f"{aid}: container_from_routes name {name!r} is not publishable here "
                          f"({verdict[0]}: {verdict[1]})")
def _check_whole_route_rivals(areas: list[dict[str, Any]]) -> None:
    """Every whole_route rival must be another registry area with that exact boundary object ("r<id>" or
    "w<id>") and name (a rival is a live area that also holds part of the route)."""
    by_osm = {(f"r{a['relation_id']}" if "relation_id" in a else f"w{a['way_id']}"): a for a in areas}
    for entry in areas:
        own = f"r{entry['relation_id']}" if "relation_id" in entry else f"w{entry['way_id']}"
        for item in entry.get("whole_route", []):
            for rival in item.get("rivals", []):
                other = by_osm.get(rival["osm"])
                if other is None or other["name"] != rival["name"]:
                    raise CaError(f"{entry['id']}: whole_route {item['name']!r} rival {rival['osm']} "
                                  f"({rival['name']!r}) is not a registry area with that name")
                if rival["osm"] == own:
                    raise CaError(f"{entry['id']}: whole_route {item['name']!r} lists the area as its own rival")
def _ca_rules():
    """trailforge/assemble/ca_rules.py (the one definition of a valid accept_gap / keep_superroute
    list), loaded by path so the assemble directory is not put on sys.path. Stdlib-only imports at the
    top except member_safety, which it resolves from its own directory."""
    import importlib.util
    folder = ROOT / "trailforge" / "assemble"
    added = str(folder) not in sys.path
    if added:
        sys.path.insert(0, str(folder))
    try:
        spec = importlib.util.spec_from_file_location("ca_rules_registry", folder / "ca_rules.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if added:
            sys.path.remove(str(folder))
def _areas_module():
    """trailforge/assemble/areas.py (the one route-container derivation), loaded by path; it only imports
    typing at module level (shapely is imported inside the functions)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("areas_route_container", ROOT / "trailforge" / "assemble" / "areas.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
def _check_engine_rules(aid: str, entry: dict[str, Any]) -> None:
    """Opt-in engine rules (region ca): per-relation accept_gap and keep_superroute. Both need a
    relation-backed entry and a non-empty valid list; assemble.py validates them again."""
    for key, check in (("accept_gap", "validate_accept_gap"), ("keep_superroute", "validate_keep_superroute")):
        if key not in entry:
            continue
        if "way_id" in entry:
            raise CaError(f"{aid}: {key} needs a relation-backed entry (relation_id)")
        items = entry[key]
        if not isinstance(items, list) or not items:
            raise CaError(f"{aid}: {key} must be a non-empty list when present")
        try:
            getattr(_ca_rules(), check)(items)
        except ValueError as error:
            raise CaError(f"{aid}: {key} is invalid: {error}") from None
def _check_canada_boundary_opt_ins(aid: str, entry: dict[str, Any]) -> None:
    """Per-area, explicit, Canada-only boundary opt-ins: span_waiver, keep_park_boundary,
    dedupe_ring_way. Absent = the entry runs exactly as before."""
    if "span_waiver" in entry:
        waiver = entry["span_waiver"]
        if (not isinstance(waiver, dict) or set(waiver) != SPAN_WAIVER_KEYS
                or not _is_num(waiver["max_deg"]) or not REL_SPAN_MAX < waiver["max_deg"] <= SPAN_WAIVER_MAX_DEG
                or not isinstance(waiver["reason"], str) or not waiver["reason"].strip()):
            raise CaError(f"{aid}: span_waiver needs exactly max_deg ({REL_SPAN_MAX} < max_deg <= "
                          f"{SPAN_WAIVER_MAX_DEG}) and a reason")
    if "small_polygon_waiver" in entry:
        small = entry["small_polygon_waiver"]
        if (not isinstance(small, dict) or set(small) != SMALL_POLYGON_WAIVER_KEYS
                or not _is_num(small["min_deg"])
                or not SMALL_POLYGON_MIN_DEG_FLOOR <= small["min_deg"] < REL_SPAN_MIN
                or not isinstance(small["reason"], str) or not small["reason"].strip()):
            raise CaError(f"{aid}: small_polygon_waiver needs exactly min_deg ({SMALL_POLYGON_MIN_DEG_FLOOR} <= "
                          f"min_deg < {REL_SPAN_MIN}) and a reason")
    for key in ("keep_park_boundary", "dedupe_ring_way"):
        if key not in entry:
            continue
        if entry[key] is not True:
            raise CaError(f"{aid}: {key} must be true when present")
        if "way_id" in entry:
            raise CaError(f"{aid}: {key} needs a relation-backed entry (relation_id)")
    if "dedupe_ring_way" in entry and "boundary_by_id" in entry:
        raise CaError(f"{aid}: dedupe_ring_way and boundary_by_id are mutually exclusive")
    if "boundary_parts" in entry:
        # Opt-in: a way-backed area whose park OSM maps as its own way plus detached same-name ways
        # (scripts/ca_boundary_parts.py; the gates run in check-boundary-unique).
        if "way_id" not in entry:
            raise CaError(f"{aid}: boundary_parts needs a way-backed entry (way_id)")
        clash = [k for k in ("boundary_by_id", "dedupe_ring_way", "keep_park_boundary", "park_boundary")
                 if k in entry]
        if clash:
            raise CaError(f"{aid}: boundary_parts excludes {clash}")
        try:
            ca_boundary_parts.validate_boundary_parts(entry["boundary_parts"], entry["way_id"],
                                                      f"{aid}: boundary_parts")
        except ca_boundary_parts.CaPartsError as error:
            raise CaError(str(error)) from None
    if "park_boundary" in entry:
        # Opt-in: keep this area's own leisure=park relation or way (scripts/ca_park_boundary.py).
        try:
            ca_park_boundary.validate_park_boundary(entry["park_boundary"], f"{aid}: park_boundary")
        except ca_park_boundary.ParkBoundaryError as error:
            raise CaError(str(error)) from None
        if "keep_park_boundary" in entry:
            raise CaError(f"{aid}: park_boundary and keep_park_boundary are mutually exclusive")


# Per-area, explicit, Canada-only pin opt-ins (this registry is region=ca only; dk/US never read it).
#   center_cluster {trails: [<published trail name>...], reason}: the merge/verify centre gate measures
#     the pin against the bbox midpoint of THOSE trails (a dominant cluster: >= CLUSTER_MIN_SHARE of the
#     area's trail miles) instead of all trails, and the pin must sit within CENTRE_GATE_DEG of one of
#     their points. For two-cluster parks whose all-trails midpoint falls in empty ground (Kluane).
#   trail_id_pins [{name, id, reason}]: finish-publish keeps a LIVE trail id the engine would otherwise
#     re-derive (accent-fold drift / name fix); the id must be live in this area's repo geom on a trail
#     whose name folds to the same slug, and unique (and app-canonical unique) in the new geom.
CENTRE_GATE_DEG = 0.1
CLUSTER_MIN_SHARE = 0.5
CENTER_CLUSTER_KEYS = {"trails", "reason"}
TRAIL_ID_PIN_KEYS = {"name", "id", "reason"}
TRAIL_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
def _nfc_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == unicodedata.normalize("NFC", value)
def _check_canada_pin_opt_ins(aid: str, entry: dict[str, Any]) -> None:
    if "center_cluster" in entry:
        cluster = entry["center_cluster"]
        names = cluster.get("trails") if isinstance(cluster, dict) else None
        if (not isinstance(cluster, dict) or set(cluster) != CENTER_CLUSTER_KEYS
                or not isinstance(names, list) or not names or not all(_nfc_text(n) for n in names)
                or len(set(names)) != len(names) or not _nfc_text(cluster["reason"])):
            raise CaError(f"{aid}: center_cluster needs exactly trails (non-empty list of unique NFC "
                          "trail names) and a reason")
        if entry.get("center") is None:
            raise CaError(f"{aid}: center_cluster needs a registry center")
    if "trail_id_pins" in entry:
        pins = entry["trail_id_pins"]
        if not isinstance(pins, list) or not pins:
            raise CaError(f"{aid}: trail_id_pins must be a non-empty list when present")
        names: set[str] = set()
        ids: set[str] = set()
        for pin in pins:
            if (not isinstance(pin, dict) or set(pin) != TRAIL_ID_PIN_KEYS or not _nfc_text(pin["name"])
                    or not isinstance(pin["id"], str) or not TRAIL_ID.fullmatch(pin["id"])
                    or len(pin["id"]) > 64 or not _nfc_text(pin["reason"])):
                raise CaError(f"{aid}: trail_id_pins entries need exactly name (NFC text), id "
                              "(lowercase slug) and reason")
            if pin["name"] in names or pin["id"] in ids:
                raise CaError(f"{aid}: trail_id_pins repeats {pin['name']!r} / {pin['id']!r}")
            names.add(pin["name"])
            ids.add(pin["id"])
def load_registry(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    doc = _read_json(path, "Canada area registry")
    if not isinstance(doc, dict) or doc.get("schema") != REGISTRY_SCHEMA:
        raise CaError("registry schema is not " + REGISTRY_SCHEMA)
    if (doc.get("extract_base"), doc.get("state")) != (EXTRACT_BASE, STATE):
        raise CaError("registry extract_base/state are not the Canada pins")
    areas = doc.get("areas")
    if not isinstance(areas, list):
        raise CaError("registry areas is not a list")
    ids: set[str] = set()
    rels: set[int] = set()
    ways: set[int] = set()
    for entry in areas:
        if not isinstance(entry, dict):
            raise CaError("registry entry is not an object")
        aid, name, rel = entry.get("id"), entry.get("name"), entry.get("relation_id")
        way = entry.get("way_id")
        if not isinstance(aid, str) or not SLUG.fullmatch(aid):
            raise CaError(f"registry id is invalid: {aid!r}")
        if aid in ids:
            raise CaError(f"registry repeats id {aid}")
        if entry.get("province") != province_of(aid) or entry.get("province") not in PROVINCES:
            raise CaError(f"{aid}: province must equal the id suffix and be a supported province")
        if (not isinstance(name, str) or not name.strip()
                or name != unicodedata.normalize("NFC", name)):
            raise CaError(f"{aid}: name is invalid")
        if entry.get("state") != STATE:
            raise CaError(f"{aid}: state must be {STATE!r}")
        if "way_id" in entry:
            if "relation_id" in entry:
                raise CaError(f"{aid}: exactly one of relation_id and way_id is allowed")
            if not isinstance(way, int) or isinstance(way, bool) or way <= 0 or way in ways:
                raise CaError(f"{aid}: way_id is invalid or repeated")
        elif not isinstance(rel, int) or isinstance(rel, bool) or rel <= 0 or rel in rels:
            raise CaError(f"{aid}: relation_id is invalid or repeated")
        shown = entry.get("display_name")
        if shown is not None and (not isinstance(shown, str) or not shown.strip() or shown == name
                                  or shown != unicodedata.normalize("NFC", shown)):
            raise CaError(f"{aid}: display_name must be a non-empty NFC text different from name")
        _check_allow_rename(aid, entry)
        bbox, center = entry.get("bbox"), entry.get("center")
        if (bbox is None) != (center is None):
            raise CaError(f"{aid}: bbox and center must both be set or both be null")
        if bbox is not None:
            if (not isinstance(bbox, list) or len(bbox) != 4 or not all(_is_num(v) for v in bbox)
                    or not (CA_LON[0] <= bbox[0] < bbox[2] <= CA_LON[1]
                            and CA_LAT[0] <= bbox[1] < bbox[3] <= CA_LAT[1])):
                raise CaError(f"{aid}: bbox must be [lon_min, lat_min, lon_max, lat_max] inside Canada")
            if (not isinstance(center, list) or len(center) != 2
                    or not all(_is_num(v) for v in center)):
                raise CaError(f"{aid}: center must be [lat, lon]")
        if entry.get("tier") not in (1, 2, 3) or isinstance(entry.get("tier"), bool):
            raise CaError(f"{aid}: tier must be 1 (national), 2 (provincial/reserve) or 3 (regional)")
        if not isinstance(entry.get("notes", ""), str):
            raise CaError(f"{aid}: notes must be text")
        hold = entry.get("hold")
        if hold is not None and (not isinstance(hold, str) or not hold.strip()):
            raise CaError(f"{aid}: hold must be null or a reason string")
        if hold is not None and hold not in HOLD_REASONS:
            raise CaError(f"{aid}: hold {hold!r} is not one of {sorted(HOLD_REASONS)}")
        _check_exclude_trails(aid, entry)
        _check_keep_trails(aid, entry)
        _check_adopt_ways(aid, entry)
        _check_hiking_tag_wins(aid, entry)
        _check_way_name_overrides(aid, entry)
        _check_leg_merges(aid, entry)
        _check_join_unnamed(aid, entry)
        _check_whole_route(aid, entry)
        _check_remnant_drop(aid, entry)
        _check_container_from_routes(aid, entry)
        _check_engine_rules(aid, entry)
        if "boundary_by_id" in entry:
            # Opt-in: pick the boundary by the registry relation id when OSM holds several same-name
            # polygons (assemble --boundary-by-id; check-boundary-unique then requires the collision).
            if entry["boundary_by_id"] is not True:
                raise CaError(f"{aid}: boundary_by_id must be true when present")
            if "way_id" in entry:
                raise CaError(f"{aid}: boundary_by_id needs a relation-backed entry (relation_id)")
        _check_canada_boundary_opt_ins(aid, entry)
        _check_canada_pin_opt_ins(aid, entry)
        if "trail_name_fixes" in entry:
            try:
                ca_trail_filter.validate_fixes(entry["trail_name_fixes"], f"{aid}: trail_name_fixes")
            except ca_trail_filter.FilterError as error:
                raise CaError(str(error)) from None
        est_mi = entry.get("est_mi")
        if est_mi is not None and (not _is_num(est_mi) or est_mi < 0):
            raise CaError(f"{aid}: est_mi must be a non-negative number")
        est_trails = entry.get("est_trails")
        if est_trails is not None and (not isinstance(est_trails, int) or isinstance(est_trails, bool)
                                       or est_trails < 0):
            raise CaError(f"{aid}: est_trails must be a non-negative integer")
        ids.add(aid)
        if "way_id" in entry:
            ways.add(way)
        else:
            rels.add(rel)
    _check_whole_route_rivals(areas)
    doc["by_id"] = {a["id"]: a for a in areas}
    return doc


def bbox_arg(bbox: list[float]) -> str:
    return ",".join(f"{v:.2f}" for v in bbox)


# ------------------------------------------------------------ expected table --

def load_expected(path: Path = EXPECTED_PATH) -> dict[str, dict[str, Any]]:
    doc = _read_json(path, "blessed expected table")
    if not isinstance(doc, dict) or doc.get("schema") != EXPECTED_SCHEMA or not isinstance(doc.get("areas"), dict):
        raise CaError("expected table schema is invalid")
    for aid, entry in doc["areas"].items():
        if (not isinstance(entry, dict) or not SLUG.fullmatch(aid)
                or not isinstance(entry.get("trail_count"), int) or isinstance(entry.get("trail_count"), bool)
                or entry["trail_count"] <= 0 or not _is_num(entry.get("total_mi")) or entry["total_mi"] <= 0
                or not _is_num(entry.get("total_mi_tolerance", DEFAULT_MI_TOLERANCE))
                or not all(isinstance(entry.get(k), list) and all(isinstance(n, str) for n in entry[k])
                           for k in ("required_names", "forbidden_names"))):
            raise CaError(f"expected table entry {aid!r} is invalid")
    return doc["areas"]


def expected_problems(geom: Any, area_id: str, entry: dict[str, Any]) -> list[str]:
    trails = geom.get("trails") if isinstance(geom, dict) else None
    names = [t.get("name") for t in trails] if isinstance(trails, list) else []
    problems: list[str] = []
    if not isinstance(geom, dict) or geom.get("id") != area_id:
        problems.append(f"area id {geom.get('id') if isinstance(geom, dict) else None!r}")
        return problems
    if geom.get("trail_count") != entry["trail_count"] or len(names) != entry["trail_count"]:
        problems.append(f"trail_count {geom.get('trail_count')} / {len(names)} trails, expected {entry['trail_count']}")
    miles = geom.get("total_mi")
    tol = entry.get("total_mi_tolerance", DEFAULT_MI_TOLERANCE)
    if not _is_num(miles) or abs(miles - entry["total_mi"]) > tol:
        problems.append(f"total_mi {miles}, expected {entry['total_mi']} +/- {tol}")
    problems += [f"missing required trail {n!r}" for n in entry["required_names"] if n not in names]
    problems += [f"unqualified trail present {n!r}" for n in entry["forbidden_names"] if n in names]
    return problems


def assert_expected(args: argparse.Namespace) -> int:
    expected = load_expected(args.expected)
    if args.area_id not in expected:
        raise CaError(f"{args.area_id} is not in the blessed expected table; run qualify and bless it first")
    geom = _read_json(args.geom, "published geom")
    problems = expected_problems(geom, args.area_id, expected[args.area_id])
    if problems:
        raise CaError(f"{args.area_id} is not the blessed result: " + "; ".join(problems))
    print(f"{args.area_id}: matches blessed table ({geom['trail_count']} trails, {geom['total_mi']} mi)")
    return 0


# ------------------------------------------------------------------- select --

def _index_ids(path: Path) -> set[str]:
    rows = _read_json(path, "area index")
    return {r[0] for r in rows if isinstance(r, list) and r and isinstance(r[0], str)}






def check_update_eligible(registry: dict[str, Any], expected: dict[str, Any], published: set[str],
                          ids: list[str]) -> None:
    for aid in ids:
        if aid not in registry["by_id"]:
            raise CaError(f"update: {aid} is not in the registry")
        if aid not in published:
            raise CaError(f"update: {aid} is not in public/areas/index.json (update republishes existing "
                          "areas only; new areas go through mode=publish)")
        if aid not in expected:
            raise CaError(f"update: {aid} is not in the blessed expected table (re-bless it first)")


def select_areas(registry: dict[str, Any], published: set[str], areas: str, chunk_size: int,
                 mode: str, province: str, expected: dict[str, Any] | None = None) -> list[str]:
    if mode not in ("qualify", "publish", "update"):
        raise CaError("mode must be qualify, publish or update")
    if mode == "update" and areas.startswith("batch="):
        raise CaError("update takes an explicit id list, not batch=")
    if province not in PROVINCES:
        raise CaError(f"province must be one of {sorted(PROVINCES)}")
    if not 1 <= chunk_size <= HARD_MAX_CHUNK:
        raise CaError(f"chunk_size must be 1..{HARD_MAX_CHUNK}")
    if areas.startswith("batch="):
        text = areas[len("batch="):]
        if not re.fullmatch(r"[1-9][0-9]{0,3}", text):
            raise CaError("batch must be a positive integer")
        n = int(text)
        # Held entries (non-null `hold`) are skipped; name them in `areas=` to select them.
        # Only the dispatched province is considered. Order: tier 1 (national parks) first,
        # then tier, then est_mi descending, then registry order.
        rank = {a["id"]: (a["tier"], -(a.get("est_mi") or 0), n_) for n_, a in enumerate(registry["areas"])}
        unpublished = sorted((a["id"] for a in registry["areas"]
                              if a["province"] == province and a["id"] not in published
                              and a.get("hold") is None), key=rank.__getitem__)
        chosen = unpublished[(n - 1) * chunk_size: n * chunk_size]
        if not chosen:
            raise CaError(f"batch={n} selects nothing ({len(unpublished)} unpublished {province} areas, "
                          f"chunk {chunk_size})")
    else:
        chosen = areas.split(",")
        if any(not SLUG.fullmatch(i) for i in chosen):
            raise CaError("areas must be a comma list of registry ids (no spaces) or batch=<n>")
        if len(set(chosen)) != len(chosen):
            raise CaError("areas repeats an id")
        unknown = [i for i in chosen if i not in registry["by_id"]]
        if unknown:
            raise CaError(f"not in the registry: {unknown}")
        if len(chosen) > chunk_size:
            raise CaError(f"{len(chosen)} areas exceeds the chunk cap {chunk_size} (hard max {HARD_MAX_CHUNK})")
        wrong = [i for i in chosen if province_of(i) != province]
        if wrong:
            raise CaError(f"one province per run: {wrong} are not {province} areas")
    if mode == "publish":
        already = [i for i in chosen if i in published]
        if already:
            raise CaError(f"already in public/areas/index.json (publish appends new areas only): {already}")
    if mode == "update":
        check_update_eligible(registry, expected if expected is not None else load_expected(),
                              published, chosen)
    return chosen


def select_cmd(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry)
    expected = load_expected(args.expected) if args.mode == "update" else None
    chosen = select_areas(registry, _index_ids(args.index), args.areas, int(args.chunk_size), args.mode,
                          args.province, expected)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(chosen) + "\n", encoding="utf-8")
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as stream:
            ids = [f"w{registry['by_id'][i]['way_id']}" if "way_id" in registry["by_id"][i]
                   else f"r{registry['by_id'][i]['relation_id']}" for i in chosen]
            relations = " ".join(dict.fromkeys(ids))
            parks = " ".join(f"r{registry['by_id'][i]['relation_id']}" for i in chosen
                             if registry["by_id"][i].get("keep_park_boundary") is True)
            stream.write(f"area_ids={','.join(chosen)}\narea_count={len(chosen)}\n"
                         f"getid_args={relations}\n")
            if parks:
                stream.write(f"park_args={parks}\n")
    print(f"selected {len(chosen)} area(s): {','.join(chosen)}")
    return 0


# ------------------------------------------------------ boundary bbox / prep --

def boundary_info(pbf: Path, relation_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Per boundary relation: bbox of every way reachable from it (nested relations
    followed), its tags, and how many times the relation id occurs in the file.
    Reads a small `osmium getid -r` extract."""
    import osmium
    way_bbox: dict[int, list[float]] = {}
    members: dict[int, list[tuple[str, int]]] = {}
    tags: dict[int, dict[str, str]] = {}
    seen_count: dict[int, int] = {}

    class _Collector(osmium.SimpleHandler):  # works on pyosmium 3.7.x and 4.x
        def way(self, w):
            lons, lats = [], []
            for node in w.nodes:
                try:
                    lons.append(node.lon)
                    lats.append(node.lat)
                except Exception:  # missing location: skip the node
                    continue
            if lons:
                way_bbox[w.id] = [min(lons), min(lats), max(lons), max(lats)]

        def relation(self, r):
            members[r.id] = [(m.type, m.ref) for m in r.members]
            tags[r.id] = {t.k: t.v for t in r.tags}
            seen_count[r.id] = seen_count.get(r.id, 0) + 1

    _Collector().apply_file(str(pbf), locations=True)

    def collect(rel: int, seen: set[int]) -> list[list[float]]:
        if rel in seen or rel not in members:
            return []
        seen.add(rel)
        boxes: list[list[float]] = []
        for kind, ref in members[rel]:
            if kind == "w" and ref in way_bbox:
                boxes.append(way_bbox[ref])
            elif kind == "r":
                boxes += collect(ref, seen)
        return boxes

    result: dict[int, dict[str, Any]] = {}
    for rel in relation_ids:
        boxes = collect(rel, set())
        result[rel] = {
            "bbox": ([min(b[0] for b in boxes), min(b[1] for b in boxes),
                      max(b[2] for b in boxes), max(b[3] for b in boxes)] if boxes else None),
            "tags": tags.get(rel), "count": seen_count.get(rel, 0)}
    return result


def way_boundary_info(pbf: Path, way_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Per way-backed boundary: bbox of the way, its tags, whether it is a closed
    ring, and how many times the way id occurs in the file (small `osmium getid -r`
    extract). Counterpart of boundary_info for registry `way_id` entries."""
    import osmium
    wanted = set(way_ids)
    found: dict[int, dict[str, Any]] = {}
    seen_count: dict[int, int] = {}
    class _Collector(osmium.SimpleHandler):  # works on pyosmium 3.7.x and 4.x
        def way(self, w):
            if w.id not in wanted:
                return
            seen_count[w.id] = seen_count.get(w.id, 0) + 1
            lons, lats, refs = [], [], []
            for node in w.nodes:
                refs.append(node.ref)
                try:
                    lons.append(node.lon)
                    lats.append(node.lat)
                except Exception:  # missing location: skip the node
                    continue
            found[w.id] = {
                "bbox": ([min(lons), min(lats), max(lons), max(lats)] if lons else None),
                "tags": {t.k: t.v for t in w.tags},
                "closed": len(refs) >= 4 and refs[0] == refs[-1]}
    _Collector().apply_file(str(pbf), locations=True)
    return {way: {**found.get(way, {"bbox": None, "tags": None, "closed": False}),
                  "count": seen_count.get(way, 0)} for way in way_ids}
def route_container_info(pbf: Path, entry: dict[str, Any]) -> dict[str, Any]:
    """Per registry `container_from_routes` entry: the anchor route relation's tags and count, and the container
    derived from the listed member ways exactly as assemble.py derives it (areas.ca_route_container): its bbox,
    or the reason it could not be derived. Reads the small `osmium getid -r` extract of the anchor relation."""
    import osmium
    rid, cfg = entry["relation_id"], entry["container_from_routes"]
    nodes: dict[int, tuple[float, float]] = {}
    ways: dict[int, dict[str, Any]] = {}
    relations: dict[int, dict[str, Any]] = {}
    seen = 0
    class _Collector(osmium.SimpleHandler):  # works on pyosmium 3.7.x and 4.x
        def node(self, n):
            try:
                nodes[n.id] = (n.location.lon, n.location.lat)
            except Exception:  # missing location: skip the node
                pass
        def way(self, w):
            ways[w.id] = {"tags": {t.k: t.v for t in w.tags}, "nodes": [n.ref for n in w.nodes]}
        def relation(self, r):
            nonlocal seen
            if r.id == rid:
                seen += 1
            relations[r.id] = {"tags": {t.k: t.v for t in r.tags},
                               "members": [(m.type, m.ref, m.role) for m in r.members]}
    _Collector().apply_file(str(pbf))
    anchor = relations.get(rid)
    info: dict[str, Any] = {"bbox": None, "tags": anchor["tags"] if anchor else None, "count": seen,
                            "container_failure": None}
    if anchor is None:
        return info
    area, failure = _areas_module().ca_route_container(
        relations, ways, nodes, rid, cfg["way_names"], entry["name"], cfg["max_span_deg"])
    if area is None:
        info["container_failure"] = failure
    else:
        info["bbox"] = [float(v) for v in area["geom"].bounds]
        info["container_sha256"] = area["route_cluster"]["route_linework_sha256"]
    return info
def boundary_bboxes(pbf: Path, relation_ids: list[int]) -> dict[int, list[float] | None]:
    return {rel: info["bbox"] for rel, info in boundary_info(pbf, relation_ids).items()}


# The registry entry is cross-checked against its own OSM relation/way (identity, type, name,
# size). There is no discovery step in the Canada lane.
REL_TYPES = {"boundary", "multipolygon"}
# The generic engine keys boundaries on the OSM `name` tag only, so the registry name must equal it.
REL_NAME_KEYS = ("name",)
REL_SPAN_MIN, REL_SPAN_MAX = 0.01, 3.0     # degrees, per axis (Canadian parks can be very large)


# Per-area span waiver (registry `span_waiver`): raises ONLY the upper span limit for that one area
# (Kluane NP is 3.992 deg wide). The lower limit and the inside-Canada check are never waived.
SPAN_WAIVER_MAX_DEG = 5.0
SPAN_WAIVER_KEYS = {"max_deg", "reason"}
# Per-area small-polygon waiver (registry `small_polygon_waiver`): lowers ONLY the lower span limit for
# that one area (Lighthouse Park is 0.016 x 0.009 deg). The upper limit, the inside-Canada check and
# every other gate are never waived; absent = the 0.01 deg floor applies unchanged.
SMALL_POLYGON_MIN_DEG_FLOOR = 0.001
SMALL_POLYGON_WAIVER_KEYS = {"min_deg", "reason"}
def _size_problems(box: list[float] | None, span_max: float = REL_SPAN_MAX,
                   span_min: float = REL_SPAN_MIN) -> list[str]:
    problems: list[str] = []
    if box is None:
        return problems
    w, h = box[2] - box[0], box[3] - box[1]
    if not (span_min <= w <= span_max and span_min <= h <= span_max):
        problems.append(f"boundary size {w:.3f} x {h:.3f} degrees is implausible "
                        f"(each side must be {span_min}..{span_max})")
    if not (CA_LON[0] <= box[0] and box[2] <= CA_LON[1] and CA_LAT[0] <= box[1] and box[3] <= CA_LAT[1]):
        problems.append(f"boundary bbox {box} is outside Canada")
    return problems


def _span_max(entry: dict[str, Any]) -> float:
    waiver = entry.get("span_waiver")
    return waiver["max_deg"] if isinstance(waiver, dict) else REL_SPAN_MAX
def _span_min(entry: dict[str, Any]) -> float:
    waiver = entry.get("small_polygon_waiver")
    return waiver["min_deg"] if isinstance(waiver, dict) else REL_SPAN_MIN
def _names(tags: dict[str, str]) -> set[str]:
    return {unicodedata.normalize("NFC", tags[k]) for k in REL_NAME_KEYS if tags.get(k)}


def container_problems(entry: dict[str, Any], info: dict[str, Any] | None) -> list[str]:
    """Fail-closed identity/size check of a container_from_routes entry against its anchor route relation: it
    must be present once, a hiking/foot route named as the entry says, and the container must derive."""
    cfg = entry["container_from_routes"]
    if not info or info.get("tags") is None:
        return [f"anchor route relation {entry['relation_id']} is not in the PBF"]
    problems: list[str] = []
    if info.get("count") != 1:
        problems.append(f"anchor route relation {entry['relation_id']} occurs {info.get('count')} times (not unique)")
    tags = info["tags"]
    if tags.get("type") != "route" or (tags.get("route") or "").strip().lower() not in ("hiking", "foot"):
        problems.append(f"relation {entry['relation_id']} is type={tags.get('type')!r} route={tags.get('route')!r}, "
                        "expected a hiking/foot route")
    if unicodedata.normalize("NFC", tags.get("name") or "") != cfg["anchor_name"]:
        problems.append(f"relation {entry['relation_id']} name {tags.get('name')!r} does not match anchor_name "
                        f"{cfg['anchor_name']!r}")
    if info.get("container_failure"):
        problems.append(f"route container cannot be derived: {info['container_failure']}")
    return problems + _size_problems(info.get("bbox"), cfg["max_span_deg"], REL_SPAN_MIN)
def relation_problems(entry: dict[str, Any], info: dict[str, Any] | None) -> list[str]:
    """Fail-closed identity/size check of a registry entry against its own PBF relation."""
    if "container_from_routes" in entry:
        return container_problems(entry, info)
    if not info or info.get("tags") is None:
        return [f"registry relation {entry['relation_id']} is not in the PBF"]
    problems: list[str] = []
    if info.get("count") != 1:
        problems.append(f"registry relation {entry['relation_id']} occurs {info.get('count')} times (not unique)")
    tags = info["tags"]
    if tags.get("type") not in REL_TYPES:
        problems.append(f"relation {entry['relation_id']} has type={tags.get('type')!r}, expected boundary/multipolygon")
    names = _names(tags)
    if entry["name"] not in names:
        problems.append(f"relation {entry['relation_id']} name {sorted(names)} does not match registry name {entry['name']!r}")
    if entry.get("keep_park_boundary") is True and not (
            tags.get("leisure") == "park" and (tags.get("operator") or "").strip()):
        problems.append(f"relation {entry['relation_id']} is not a leisure=park boundary with an operator "
                        "tag (keep_park_boundary needs both)")
    if "park_boundary" in entry and tags.get("leisure") != "park":
        problems.append(f"relation {entry['relation_id']} is not leisure=park (park_boundary needs it)")
    return problems + _size_problems(info.get("bbox"), _span_max(entry), _span_min(entry))


def way_problems(entry: dict[str, Any], info: dict[str, Any] | None) -> list[str]:
    """Fail-closed identity/size check of a way-backed registry entry against its own
    PBF way: present once, a closed ring, named like the registry, plausible size."""
    if not info or info.get("tags") is None:
        return [f"registry way {entry['way_id']} is not in the PBF"]
    problems: list[str] = []
    if info.get("count") != 1:
        problems.append(f"registry way {entry['way_id']} occurs {info.get('count')} times (not unique)")
    if not info.get("closed"):
        problems.append(f"way {entry['way_id']} is not a closed ring")
    names = _names(info["tags"])
    if entry["name"] not in names:
        problems.append(f"way {entry['way_id']} name {sorted(names)} does not match registry name {entry['name']!r}")
    if "park_boundary" in entry and info["tags"].get("leisure") != "park":
        problems.append(f"way {entry['way_id']} is not leisure=park (park_boundary needs it)")
    return problems + _size_problems(info.get("bbox"), _span_max(entry), _span_min(entry))


def union_bbox(boxes: list[list[float]]) -> list[float]:
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def pad_bbox(box: list[float]) -> list[float]:
    return [round(box[0] - PAD, 2), round(box[1] - PAD, 2), round(box[2] + PAD, 2), round(box[3] + PAD, 2)]


def center_of(box: list[float]) -> list[float]:
    return [round((box[1] + box[3]) / 2, 1), round((box[0] + box[2]) / 2, 1)]


def check_area_geometry(entry: dict[str, Any], boundary: list[float] | None, mode: str,
                        info: dict[str, Any] | None = None) -> dict[str, Any]:
    """Derive/check one area's bbox + centre. Returns the per-area prepare record."""
    problems: list[str] = []
    way_backed = "way_id" in entry
    rec: dict[str, Any] = {"id": entry["id"], "name": entry["name"], "province": entry["province"],
                           **({"way_id": entry["way_id"]} if way_backed
                              else {"relation_id": entry["relation_id"]}),
                           "boundary_bbox": boundary, "registry_bbox": entry.get("bbox"),
                           "registry_center": entry.get("center")}
    if boundary is None:
        if "container_from_routes" in entry:
            problems += container_problems(entry, info) or ["route container has no geometry in the PBF"]
        else:
            problems.append("boundary way not found in the PBF (no node geometry)" if way_backed
                            else "boundary relation not found in the PBF (no member way geometry)")
        rec.update(status="failed", problems=problems, bbox_source=None, effective_bbox=None, center=None)
        return rec
    reg = entry.get("bbox")
    padded, centre = pad_bbox(boundary), center_of(boundary)
    rec["proposed_bbox"], rec["proposed_center"] = padded, centre
    if way_backed:
        rec["cross_check"] = "registry-way"
        problems += way_problems(entry, info)
    else:
        rec["cross_check"] = "registry-relation"
        problems += relation_problems(entry, info)
    if reg is None:
        if mode == "publish":
            problems.append("registry bbox/center missing: run qualify and commit the proposed values first")
        rec.update(bbox_source="computed", effective_bbox=padded, center=centre)
    else:
        margins = [boundary[0] - reg[0], boundary[1] - reg[1], reg[2] - boundary[2], reg[3] - boundary[3]]
        rec["registry_margins"] = [round(m, 4) for m in margins]
        if any(m < MARGIN_MIN - 1e-9 or m > MARGIN_MAX + 1e-9 for m in margins):
            problems.append(f"registry bbox margins {rec['registry_margins']} outside "
                            f"[{MARGIN_MIN}, {MARGIN_MAX}] of the boundary bbox {boundary}")
        # The pin may sit on the trails instead of the rounded boundary midpoint, but it must
        # stay inside the boundary bbox (the trail-centroid check runs at merge/verify time).
        c = entry["center"]
        if not (boundary[1] <= c[0] <= boundary[3] and boundary[0] <= c[1] <= boundary[2]):
            problems.append(f"registry center {entry['center']} is outside the boundary bbox {boundary}")
        rec.update(bbox_source="registry", effective_bbox=reg, center=entry["center"])
    rec["problems"] = problems
    rec["status"] = "failed" if problems else "ok"
    return rec


def prepare_areas(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry)
    ids = [i for i in args.selected.read_text(encoding="utf-8").split() if i]
    entries = [registry["by_id"][i] for i in ids]
    rel_entries = [e for e in entries if "way_id" not in e]
    way_entries = [e for e in entries if "way_id" in e]
    infos = boundary_info(args.bounds_pbf, [e["relation_id"] for e in rel_entries
                                            if "container_from_routes" not in e])
    for entry in rel_entries:
        if "container_from_routes" in entry:
            infos[entry["relation_id"]] = route_container_info(args.bounds_pbf, entry)
    way_infos = (way_boundary_info(args.bounds_pbf, [e["way_id"] for e in way_entries])
                 if way_entries else {})
    out: list[dict[str, Any]] = []
    for entry in entries:
        info = way_infos[entry["way_id"]] if "way_id" in entry else infos[entry["relation_id"]]
        rec = check_area_geometry(entry, info["bbox"], args.mode, info)
        if rec["status"] == "ok":
            rec["bbox_arg"] = bbox_arg(rec["effective_bbox"])
            rec["display_name"] = entry.get("display_name") or entry["name"]
            row = [entry["id"], rec["display_name"], STATE, rec["center"][0], rec["center"][1], None, None]
            if "way_id" not in entry:
                # Way-backed rows stay 7 long (the field is ABSENT, not null): see check_new_row.
                row.append(entry["relation_id"])
            _write_json(args.out_dir / entry["id"] / "index.json", [row])
        _write_json(args.out_dir / entry["id"] / "area.json", rec)
        out.append(rec)
        print(f"{entry['id']}: {rec['status']} bbox={rec.get('bbox_arg')} source={rec.get('bbox_source')} "
              f"{'; '.join(rec['problems'])}")
    _write_json(args.out_dir / "prepare.json", {"areas": out})
    failed = [r["id"] for r in out if r["status"] != "ok"]
    if failed and args.mode == "publish":
        raise CaError(f"area geometry check failed for {failed}")
    return 0


def index_for_publish_cmd(args: argparse.Namespace) -> int:
    """The generic publisher finds an area's boundary by the index row NAME, which must be the OSM
    name. Copy the one-row index with the OSM name; finish-publish restores the display name."""
    rows = _read_json(args.index, "area index row")
    area = _read_json(args.area_json, "area.json")
    if not isinstance(rows, list) or len(rows) != 1 or rows[0][0] != area["id"]:
        raise CaError("index must hold exactly this area's row")
    row = list(rows[0])
    row[1] = area["name"]
    _write_json(args.out, [row])
    return 0


def _canonical_trail_id(tid: str) -> str:
    """Mirror Trail.canonicalTrailId (the app strips a trailing -<1-3 digits>)."""
    return re.sub(r"-\d{1,3}$", "", tid)


def _fold_slug(name: Any) -> str:
    import _seed_constants
    return "-".join(p for p in re.split(r"[^a-z0-9]+", _seed_constants.ca_ascii_fold(str(name or "")).lower()) if p)


def apply_trail_id_pins(aid: str, geom: dict[str, Any], pins: list[dict[str, Any]], live_path: Path) -> None:
    """Registry `trail_id_pins` (opt-in): set each pinned trail's id back to its LIVE id, in place.
    Fails closed unless the area is live (repo geom present), each pin names exactly one new trail,
    the id is a trail id in the live geom on a trail whose name folds to the same slug as the pin
    name, the engine id actually differs (else the pin is stale), and the resulting ids are unique and
    app-canonical unique."""
    if not live_path.is_file():
        raise CaError(f"{aid}: trail_id_pins needs a live area (no {live_path.name} in the repo geoms)")
    live = _read_json(live_path, f"{aid} live geom")
    live_names = {t.get("id"): t.get("name") for t in (live.get("trails") or []) if isinstance(t, dict)}
    trails = geom.get("trails") or []
    for pin in pins:
        hits = [t for t in trails if t.get("name") == pin["name"]]
        if len(hits) != 1:
            raise CaError(f"{aid}: trail_id_pins {pin['name']!r} matches {len(hits)} trail(s), expected 1")
        if pin["id"] not in live_names:
            raise CaError(f"{aid}: trail_id_pins id {pin['id']!r} is not a live trail id of this area")
        if _fold_slug(live_names[pin["id"]]) != _fold_slug(pin["name"]):
            raise CaError(f"{aid}: trail_id_pins id {pin['id']!r} is live on {live_names[pin['id']]!r}, "
                          f"not on {pin['name']!r}")
        if hits[0]["id"] == pin["id"]:
            raise CaError(f"{aid}: trail_id_pins {pin['name']!r} already gets id {pin['id']!r}; "
                          "the pin is stale (remove it)")
        print(f"{aid}: trail id pinned {hits[0]['id']!r} -> live {pin['id']!r} ({pin['name']!r})")
        hits[0]["id"] = pin["id"]
    ids = [t.get("id") for t in trails]
    canon = [_canonical_trail_id(str(i)) for i in ids]
    if len(set(ids)) != len(ids) or len(set(canon)) != len(canon):
        raise CaError(f"{aid}: trail_id_pins would make trail ids non-unique in the area")


def finish_publish_cmd(args: argparse.Namespace) -> int:
    """Take the counts the publisher wrote into the OSM-name index, keep the registry display
    name in the row and in the geom, and fail closed on any identity drift."""
    rows = _read_json(args.index, "area index row")
    published = _read_json(args.publish_index, "published index row")
    area = _read_json(args.area_json, "area.json")
    if (len(rows) != 1 or len(published) != 1 or rows[0][0] != published[0][0] != area["id"]
            or published[0][2:5] != rows[0][2:5] or published[0][1] != area["name"]):
        raise CaError("published index row differs from the prepared row")
    row = list(rows[0])
    row[5], row[6] = published[0][5], published[0][6]
    geom = _read_json(args.geom, "geom")
    shown = area.get("display_name") or area["name"]
    if geom.get("id") != area["id"] or geom.get("name") != area["name"]:
        raise CaError("published geom identity differs from the registry")
    changed = False
    if args.registry is not None:
        entry = load_registry(args.registry)["by_id"].get(area["id"])
        if entry is None:
            raise CaError(f"{area['id']} is not in the Canada registry")
        if "trail_id_pins" in entry:
            apply_trail_id_pins(area["id"], geom, entry["trail_id_pins"],
                                args.live_geom_dir / f"{area['id']}.json")
            changed = True
        if "leg_merges" in entry:
            apply_leg_merge_id_plan(area["id"], geom, entry["leg_merges"], args.live_geom_dir / f"{area['id']}.json")
    if shown != geom["name"]:
        geom["name"] = shown
        changed = True
    if changed:
        # Same serialization as the publisher's atomic_write_json (default separators, ASCII).
        args.geom.write_bytes(json.dumps(geom, ensure_ascii=True, allow_nan=False).encode("utf-8"))
    _write_json(args.index, [row])
    print(f"{area['id']}: {row[5]} trails, {row[6]} mi, shown as {shown!r}")
    return 0


# The generic engine unions every boundary that carries the same name inside the AOI, and
# --require-exact-area only pins relation ids. So the AOI extract must hold exactly one
# boundary of the registry name (itself), or the area fails closed (hold: name-collision).
def boundary_name_matches(pbf: Path, name: str, contains: bool = False) -> list[tuple[str, int]]:
    """Relations (type boundary/multipolygon) and closed non-trail ways whose `name` equals
    `name` (or, with contains=True, contains it case-insensitively: assemble's --only-area is a
    contains match) in the AOI extract. Ways that are members of any relation are rings."""
    import osmium
    wanted = unicodedata.normalize("NFC", name)

    def hit(tags: dict[str, str]) -> bool:
        have = tags.get("name")
        if not have:
            return False
        have = unicodedata.normalize("NFC", have)
        return wanted.casefold() in have.casefold() if contains else have == wanted

    rel_hits: list[int] = []
    way_hits: dict[int, bool] = {}
    member_ways: set[int] = set()

    class _Scan(osmium.SimpleHandler):  # works on pyosmium 3.7.x and 4.x
        def way(self, w):
            tags = {t.k: t.v for t in w.tags}
            if not hit(tags) or "highway" in tags or "route" in tags:
                return
            refs = [n.ref for n in w.nodes]
            way_hits[w.id] = len(refs) >= 4 and refs[0] == refs[-1]

        def relation(self, r):
            for m in r.members:
                if m.type == "w":
                    member_ways.add(m.ref)
            tags = {t.k: t.v for t in r.tags}
            if tags.get("type") in REL_TYPES and hit(tags):
                rel_hits.append(r.id)

    _Scan().apply_file(str(pbf))
    return ([("relation", r) for r in sorted(set(rel_hits))]
            + [("way", w) for w, closed in sorted(way_hits.items()) if closed and w not in member_ways])


def ring_way_twins(pbf: Path, name: str, relation_id: int) -> list[int]:
    """Closed, same-name, non-trail ways that are `outer` members of relation `relation_id`."""
    import osmium
    wanted = unicodedata.normalize("NFC", name)
    named: set[int] = set()
    outer: set[int] = set()
    class _Scan(osmium.SimpleHandler):
        def way(self, w):
            tags = {t.k: t.v for t in w.tags}
            have = tags.get("name")
            if (have and unicodedata.normalize("NFC", have) == wanted
                    and "highway" not in tags and "route" not in tags):
                refs = [n.ref for n in w.nodes]
                if len(refs) >= 4 and refs[0] == refs[-1]:
                    named.add(w.id)
        def relation(self, r):
            if r.id == relation_id:
                outer.update(m.ref for m in r.members if m.type == "w" and m.role == "outer")
    _Scan().apply_file(str(pbf))
    return sorted(named & outer)
def pbf_url_cmd(args: argparse.Namespace) -> int:
    print(pbf_url(args.province))
    return 0


def check_boundary_unique_cmd(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry)
    entry = registry["by_id"][args.area_id]
    kind, ident = (("way", entry["way_id"]) if "way_id" in entry else ("relation", entry["relation_id"]))
    if "container_from_routes" in entry:
        # A route container has no polygon of its own: ANY boundary carrying the area name would be a second
        # candidate for the same area (assemble.py fails closed on it too), so none may exist.
        hits = boundary_name_matches(args.pbf, entry["name"], contains=True)
        if hits:
            raise CaError(f"{args.area_id}: container_from_routes area {entry['name']!r} must have no boundary "
                          f"of that name in the AOI, found {hits}")
        print(f"{args.area_id}: route container {kind} {ident}: no same-name boundary")
        return 0
    # Way-backed areas have no --require-exact-area pin, so no other boundary may even contain the name.
    hits = boundary_name_matches(args.pbf, entry["name"], contains="way_id" in entry)
    if entry.get("boundary_by_id") is True:
        # Id-pinned opt-in: the name MUST collide (else the opt-in is stale) and the registry
        # relation must be one of the same-name boundaries; assemble --boundary-by-id re-checks.
        if len(hits) < 2 or hits.count((kind, ident)) != 1:
            raise CaError(f"{args.area_id}: boundary_by_id needs several boundaries named "
                          f"{entry['name']!r} including {kind} {ident} in the AOI, found {hits}")
        print(f"{args.area_id}: boundary {kind} {ident} pinned by id among {len(hits)} same-name boundaries")
        return 0
    if "boundary_parts" in entry:
        # Opt-in: the same-name boundary set must be the own way plus the listed detached parts (every gate in
        # scripts/ca_boundary_parts.py), else the area fails closed exactly like the unflagged name-collision.
        try:
            report = ca_boundary_parts.check_parts(args.pbf, entry, hits)
        except ca_boundary_parts.CaPartsError as error:
            raise CaError(str(error)) from None
        print(f"{args.area_id}: boundary {kind} {ident} plus {len(report)} listed same-name part(s): "
              + json.dumps(report, sort_keys=True))
        return 0
    if hits != [(kind, ident)]:
        raise CaError(f"{args.area_id}: expected exactly one boundary named {entry['name']!r} "
                      f"({kind} {ident}) in the AOI, found {hits}; hold it as name-collision")
    if entry.get("dedupe_ring_way") is True:
        # Ring ways of any relation are ignored by boundary_name_matches; the opt-in must have a
        # same-name outer ring way of the registry relation to dedupe (else it is stale).
        twins = ring_way_twins(args.pbf, entry["name"], ident)
        if not twins:
            raise CaError(f"{args.area_id}: dedupe_ring_way is not needed: no way named "
                          f"{entry['name']!r} is an outer ring of relation {ident}")
        print(f"{args.area_id}: unique boundary {kind} {ident}; same-name outer ring way(s) "
              f"{twins} deduped")
        return 0
    print(f"{args.area_id}: unique boundary {kind} {ident}")
    return 0


# ------------------------------------------------------------- qualify report --

def _features(path: Path) -> list[dict[str, Any]]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    return [f.get("properties") or {} for f in doc.get("features") or []]


# ----------------------------------------------- cross-area duplicate gate --
# A route (relation id, or identical geometry, or the same name over the same ground)
# must not be listed in two areas: the selected set, or any nearby live area (Canadian,
# US border; only areas whose index centre is within LIVE_NEAR_DEG are read).
DUP_NODE_SAMPLE = 4          # keep nodes whose hash % 4 == 0 (same rule on both sides)
DUP_NAME_OVERLAP = 0.5       # same normalized name + this share of the smaller sample
DUP_MIN_SAMPLE = 5
LIVE_NEAR_DEG = 3.0
LIVE_GEOM_DIR = ROOT / "public" / "areas" / "geom"


def _norm_name(name: Any) -> str:
    return " ".join(unicodedata.normalize("NFC", str(name or "")).casefold().split())


def _segments(trail: dict[str, Any]) -> list[list[tuple[float, float]]]:
    out = []
    for seg in trail.get("segments") or []:
        pts = [(round(float(p[0]), 5), round(float(p[1]), 5)) for p in seg]
        if pts:
            out.append(min(pts, list(reversed(pts))))
    return sorted(out)


def trail_identity(trail: dict[str, Any]) -> dict[str, Any]:
    segs = _segments(trail)
    digest = hashlib.sha256(json.dumps(segs, separators=(",", ":")).encode("utf-8")).hexdigest()
    nodes = {hashlib.sha1(f"{a:.5f},{b:.5f}".encode("ascii")).hexdigest()[:8]
             for seg in segs for a, b in seg}
    sample = sorted(n for n in nodes if int(n, 16) % DUP_NODE_SAMPLE == 0)
    return {"name": trail.get("name"), "geom_sha256": digest, "nodes": sample}


def _overlap(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    if min(len(sa), len(sb)) < DUP_MIN_SAMPLE:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


def _same_route(a: dict[str, Any], b: dict[str, Any]) -> str | None:
    if a["geom_sha256"] == b["geom_sha256"]:
        return "identical geometry"
    if _norm_name(a["name"]) == _norm_name(b["name"]) and _overlap(a["nodes"], b["nodes"]) >= DUP_NAME_OVERLAP:
        return "same name over the same ground"
    return None


def nearby_live_ids(index_path: Path, area_id: str, center: Any, radius: float = LIVE_NEAR_DEG) -> list[str]:
    """Live area ids to compare against: every Canadian row, plus any row whose index centre is
    within `radius` degrees of this area's centre (US border states)."""
    rows = _read_json(index_path, "live area index")
    near = []
    for r in rows:
        if not isinstance(r, list) or len(r) < 5 or r[0] == area_id:
            continue
        in_box = (isinstance(center, list) and len(center) == 2 and _is_num(r[3]) and _is_num(r[4])
                  and abs(r[3] - center[0]) <= radius and abs(r[4] - center[1]) <= radius)
        if in_box or SLUG.fullmatch(str(r[0])):
            near.append(r[0])
    return sorted(set(near))


def live_conflicts(area_id: str, identities: list[dict[str, Any]], live_dir: Path,
                   live_ids: list[str]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for lid in live_ids:
        path = live_dir / f"{lid}.json"
        if lid == area_id or not path.is_file():
            continue
        live = _read_json(path, "live geom")
        if not isinstance(live, dict):
            continue
        for lt in live.get("trails") or []:
            li = trail_identity(lt)
            for mine in identities:
                why = _same_route(mine, li)
                if why:
                    found.append({"area": area_id, "trail": mine["name"], "other_area": live.get("id"),
                                  "other_trail": li["name"], "other_is_live": True, "reason": why})
    return found


def selected_conflicts(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for i, ra in enumerate(reports):
        for rb in reports[i + 1:]:
            for ta in ra.get("trail_identities") or []:
                for tb in rb.get("trail_identities") or []:
                    shared = sorted(set(ta.get("relation_ids") or []) & set(tb.get("relation_ids") or []))
                    if shared:
                        why = "relation " + ", ".join(f"r{r}" for r in shared) + " in both"
                    else:
                        why = _same_route(ta, tb)
                    if why:
                        found.append({"area": ra["id"], "trail": ta["name"], "other_area": rb["id"],
                                      "other_trail": tb["name"], "other_is_live": False, "reason": why})
    return found


def duplicate_conflicts(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = selected_conflicts(reports)
    for r in reports:
        found += r.get("live_duplicates") or []
    return found


def duplicate_message(c: dict[str, Any]) -> str:
    where = "live area" if c.get("other_is_live") else "area"
    return (f"{c['area']} '{c['trail']}' duplicates {where} {c['other_area']} '{c['other_trail']}' "
            f"({c['reason']})")


def _trail_relations(features: list[dict[str, Any]], name: Any) -> list[int]:
    rels: set[int] = set()
    for p in features:
        if p.get("name") == name and p.get("kind") != "poi":
            for key in ("relation_ids", "root_relation_ids"):
                rels.update(int(r) for r in (p.get(key) or []) if isinstance(r, int))
    return sorted(rels)


# Removed categories that mean "a rule said this is not a Canadian hiking trail"; their
# names go into the blessed table's forbidden_names so a regression fails loudly.
JUNK_CATEGORIES = {
    "disconnected-name-stitch", "unresolved-relation-gap", "thru-hike", *ca_trail_filter.CATEGORIES,
}


def report_area(args: argparse.Namespace) -> int:
    area = _read_json(args.area_json, "area.json")
    geom = _read_json(args.geom, "geom")
    kept = _features(args.trails_geojson)
    removed = _features(args.removed_geojson)
    assembly = _read_json(args.assembly_json, "assembly report")
    names = [t.get("name") for t in geom.get("trails") or []]
    categories: dict[str, int] = {}
    for props in removed:
        cat = props.get("removed_category") or "removed"
        categories[cat] = categories.get(cat, 0) + 1
    routes = [{"name": p.get("name"), "length_mi": p.get("length_mi")}
              for p in kept if p.get("kind") == "route"]
    forbidden = sorted({p.get("name") for p in removed
                        if p.get("removed_category") in JUNK_CATEGORIES and p.get("name")} - set(names))
    curated = sorted(
        ({"id": p.get("curated_exclude_id"), "name": p.get("name"), "length_mi": p.get("length_mi"),
          "reason": p.get("curated_exclude_reason")}
         for p in removed if p.get("removed_category") == "ca-curated-exclude"),
        key=lambda item: str(item["id"]))
    rec = {
        "id": area["id"], "name": area["name"], "province": area.get("province"),
        **({"way_id": area["way_id"]} if "way_id" in area else {"relation_id": area["relation_id"]}),
        "status": "ok",
        "trail_count": geom.get("trail_count"), "total_mi": geom.get("total_mi"),
        "pre_clip_trail_count": assembly.get("pre_clip_trail_count"),
        "post_clip_trail_count": assembly.get("post_clip_trail_count"),
        "removed_category_counts": dict(sorted(categories.items())),
        "trail_names": names,
        "route_segments": routes,
        "curated_excluded": curated,
        "boundary_bbox": area.get("boundary_bbox"), "effective_bbox": area.get("effective_bbox"),
        "bbox_source": area.get("bbox_source"), "center": area.get("center"),
        "proposed_bbox": area.get("proposed_bbox"), "proposed_center": area.get("proposed_center"),
        "proposed_expected": {
            "trail_count": geom.get("trail_count"), "total_mi": geom.get("total_mi"),
            "total_mi_tolerance": DEFAULT_MI_TOLERANCE,
            "required_names": sorted({r["name"] for r in routes if r["name"] in names}),
            "forbidden_names": forbidden[:50],
        },
    }
    identities = []
    for t in geom.get("trails") or []:
        ident = trail_identity(t)
        ident["relation_ids"] = _trail_relations(kept, t.get("name"))
        identities.append(ident)
    rec["trail_identities"] = identities
    if assembly.get("ca_whole_route"):
        # Whole-route publishes (registry whole_route) with their share and rival shares, for the reviewer.
        rec["ca_whole_route"] = assembly["ca_whole_route"]
    if assembly.get("ca_rules"):
        # Engine opt-ins used by this area (registry accept_gap / keep_superroute), for the reviewer.
        rec["ca_rules"] = assembly["ca_rules"]
    live_ids = nearby_live_ids(args.live_index, area["id"], area.get("center"))
    rec["live_duplicates"] = live_conflicts(area["id"], identities, args.live_geom_dir, live_ids)
    if args.expected and Path(args.expected).is_file():
        table = load_expected(args.expected)
        if area["id"] in table:
            rec["blessed_match"] = expected_problems(geom, area["id"], table[area["id"]]) or "match"
    _write_json(args.out, rec)
    print(f"{area['id']}: {rec['trail_count']} trails, {rec['total_mi']} mi, removed {rec['removed_category_counts']}")
    return 0


def mark_failed(args: argparse.Namespace) -> int:
    area = _read_json(args.area_json, "area.json") if args.area_json and Path(args.area_json).is_file() else {}
    _write_json(args.out, {"id": args.area_id, "name": area.get("name"), "status": "failed",
                           "stage": args.stage, "problems": area.get("problems") or [f"failed at {args.stage}"]})
    return 0


def qualify_aggregate(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry)
    reports = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(args.reports_dir.glob("*/report.json"))]
    ok = [r for r in reports if r["status"] == "ok"]
    failed = [r for r in reports if r["status"] != "ok"]
    proposed_expected = {"schema": EXPECTED_SCHEMA, "areas": {r["id"]: r["proposed_expected"] for r in ok}}
    proposed_registry = json.loads(json.dumps({k: v for k, v in registry.items() if k != "by_id"}))
    for entry in proposed_registry["areas"]:
        rec = next((r for r in ok if r["id"] == entry["id"]), None)
        if rec and entry["bbox"] is None and rec.get("proposed_bbox"):
            entry["bbox"], entry["center"] = rec["proposed_bbox"], rec["proposed_center"]
    conflicts = duplicate_conflicts(ok)
    _write_json(args.out_dir / "duplicate-conflicts.json", {"conflicts": conflicts})
    _write_json(args.out_dir / "qualify-report.json", {"areas": reports})
    _write_json(args.out_dir / "ca-areas-expected.proposed.json", proposed_expected)
    _write_json(args.out_dir / "ca-areas.proposed.json", proposed_registry)
    lines = ["# Canada qualify report", "",
             "| area | status | trails | mi | pre>post clip | bbox source | blessed |", "|---|---|---|---|---|---|---|"]
    for r in reports:
        lines.append("| {id} | {status} | {t} | {m} | {pre}>{post} | {src} | {b} |".format(
            id=r["id"], status=r["status"], t=r.get("trail_count", "-"), m=r.get("total_mi", "-"),
            pre=r.get("pre_clip_trail_count", "-"), post=r.get("post_clip_trail_count", "-"),
            src=r.get("bbox_source", "-"), b=r.get("blessed_match", "-")))
    for r in ok:
        lines += ["", f"## {r['id']}",
                  f"removed: `{json.dumps(r['removed_category_counts'], ensure_ascii=False)}`",
                  f"route segments: {[(x['name'], x['length_mi']) for x in r['route_segments']]}",
                  f"curated excluded: {[(x['id'], x['name'], x['length_mi'], x['reason']) for x in r.get('curated_excluded', [])]}",
                  f"bbox: boundary {r['boundary_bbox']} proposed {r['proposed_bbox']} centre {r['proposed_center']}",
                  "", "trails: " + "; ".join(str(n) for n in r["trail_names"])]
    lines += ["", "## Cross-area duplicates", ""]
    lines += [f"- {duplicate_message(c)}" for c in conflicts] or ["none"]
    for r in failed:
        lines += ["", f"## {r['id']} FAILED at {r.get('stage', 'prepare')}", *[f"- {p}" for p in r.get("problems", [])]]
    (args.out_dir / "qualify-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:6 + len(reports)]))
    for c in conflicts:
        print(f"REFUSED: {duplicate_message(c)}", file=sys.stderr)
    return 1 if failed or conflicts else 0


# ------------------------------------------------------------- index handling --

def _dumps_default(rows: list[Any]) -> bytes:
    return json.dumps(rows, ensure_ascii=True, allow_nan=False).encode("utf-8")


def _dumps_compact(rows: list[Any]) -> bytes:
    return json.dumps(rows, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _rows(payload: bytes, context: str, compact: bool) -> list[list[Any]]:
    try:
        rows = contract.strict_json_loads(payload.decode("utf-8"), context)
    except (UnicodeDecodeError, contract.InventoryError) as error:
        raise CaError(f"{context} is invalid: {error}") from error
    if not isinstance(rows, list) or (_dumps_compact if compact else _dumps_default)(rows) != payload:
        raise CaError(f"{context} byte framing differs from its producer")
    seen: set[str] = set()
    for number, row in enumerate(rows, start=1):
        if not isinstance(row, list) or len(row) < 5 or not isinstance(row[0], str) or row[0] in seen:
            raise CaError(f"{context} row {number} is invalid")
        seen.add(row[0])
    return rows


def _cluster_points(entry: dict[str, Any], geom: dict[str, Any], context: str) -> list[Any]:
    """Points of the registry `center_cluster` trails (opt-in). Fails closed unless every named trail
    is in the geom exactly once, the cluster carries >= CLUSTER_MIN_SHARE of the area's trail miles,
    and the pin sits within CENTRE_GATE_DEG (both axes) of one of the cluster's points."""
    aid, names = entry["id"], entry["center_cluster"]["trails"]
    trails = geom.get("trails") or []
    picked = []
    for name in names:
        hits = [t for t in trails if t.get("name") == name]
        if len(hits) != 1:
            raise CaError(f"{context}: {aid} center_cluster trail {name!r} is in the geom "
                          f"{len(hits)} time(s), expected exactly 1")
        picked.append(hits[0])
    total = sum(t.get("distanceMi") or 0 for t in trails)
    share = sum(t.get("distanceMi") or 0 for t in picked) / total if total > 0 else 0.0
    if share < CLUSTER_MIN_SHARE:
        raise CaError(f"{context}: {aid} center_cluster holds {share:.0%} of the trail miles; a dominant "
                      f"cluster needs at least {CLUSTER_MIN_SHARE:.0%}")
    pts = [pt for t in picked for seg in t.get("segments") or [] for pt in seg]
    lat, lon = entry["center"]
    if not pts or min(max(abs(p[0] - lat), abs(p[1] - lon)) for p in pts) > CENTRE_GATE_DEG:
        raise CaError(f"{context}: {aid} centre is more than {CENTRE_GATE_DEG} deg from every "
                      "center_cluster trail point")
    return pts


def check_new_row(row: list[Any], entry: dict[str, Any], geom: dict[str, Any], context: str) -> None:
    if "way_id" in entry:
        # Way-backed: no relation id exists, so the row has no 8th element at all.
        id_ok = len(row) == 7
    else:
        id_ok = len(row) == 8 and row[7] == entry["relation_id"]
    if (not id_ok or row[0] != entry["id"] or row[1] != (entry.get("display_name") or entry["name"])
            or row[2] != STATE):
        raise CaError(f"{context}: {entry['id']} row has the wrong identity")
    if entry.get("center") is None or [row[3], row[4]] != entry["center"]:
        raise CaError(f"{context}: {entry['id']} row centre differs from the registry")
    pts = [pt for t in geom.get("trails") or [] for seg in t.get("segments") or [] for pt in seg]
    if pts and "center_cluster" in entry:
        pts = _cluster_points(entry, geom, context)
    if pts:
        mid = ((min(p[0] for p in pts) + max(p[0] for p in pts)) / 2,
               (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2)
        if abs(mid[0] - entry["center"][0]) > 0.1 or abs(mid[1] - entry["center"][1]) > 0.1:
            raise CaError(f"{context}: {entry['id']} centre is more than 0.1 deg from the trails")
    if (row[5] != geom.get("trail_count") or row[5] != len(geom.get("trails") or [])
            or not _is_num(row[6]) or row[6] != geom.get("total_mi") or row[6] <= 0 or row[5] <= 0):
        raise CaError(f"{context}: {entry['id']} row counts differ from its geom")


def merge_index(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry)
    target = args.target
    if target.is_symlink() or not target.is_file():
        raise CaError("index target is missing or unsafe")
    before = target.read_bytes()
    rows = _rows(before, "canonical master index", compact=False)
    ids = [i for i in args.selected.read_text(encoding="utf-8").split() if i]
    new_rows = []
    for aid in sorted(ids):
        src = _read_json(args.rows_dir / aid / "index.json", f"{aid} published row")
        if not isinstance(src, list) or len(src) != 1:
            raise CaError(f"{aid}: published index is not exactly one row")
        row = src[0]
        geom = _read_json(args.geom_dir / f"{aid}.json", f"{aid} geom")
        check_new_row(row, registry["by_id"][aid], geom, "published row")
        if any(r[0] == aid for r in rows):
            raise CaError(f"{aid} is already in the canonical master index")
        new_rows.append(row)
    target.write_bytes(_dumps_default([*rows, *new_rows]))
    after = target.read_bytes()
    if not after.startswith(before[:-1] + b", "):
        raise CaError("merge would change existing index bytes")
    print(f"appended {len(new_rows)} row(s) to {target}")
    return 0


def _git(repo: Path, *argv: str) -> bytes:
    try:
        done = subprocess.run(["git", *argv], cwd=repo, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise CaError(f"git probe failed: {type(error).__name__}") from error
    if done.returncode != 0:
        raise CaError("git probe returned nonzero: " + " ".join(argv[:3]))
    return done.stdout


def area_paths(ids: list[str]) -> list[str]:
    paths = [INDEX_REPO, BUNDLE_REPO]
    for aid in ids:
        paths += [f"public/areas/geom/{aid}.json", f"public/areas/silhouettes/{aid}.json"]
    return sorted(paths)


def _verify_delta(repo: Path, ids: list[str], *, staged: bool) -> dict[str, Any]:
    registry = load_registry(repo / "trailforge/golden/ca-areas.json")
    names_cmd = ["diff", "--cached"] if staged else ["diff"]
    span = [] if staged else ["HEAD^", "HEAD"]
    changed = [n for n in _git(repo, *names_cmd, "--name-only", "--diff-filter=ACMR", "-z", *span)
               .decode("utf-8").split("\0") if n]
    if _git(repo, *names_cmd, "--name-only", "--diff-filter=D", "-z", *span):
        raise CaError("diff contains a deletion")
    want = area_paths(ids)
    if len(want) != 2 * len(ids) + 2 or changed != want:
        raise CaError(f"diff is not the exact 2N+2 allowlist: {changed}")

    def show(path: str, new: bool) -> bytes:
        return _git(repo, "show", (f":{path}" if staged else f"HEAD:{path}") if new else
                    (f"HEAD:{path}" if staged else f"HEAD^:{path}"))

    geoms = {}
    for aid in ids:
        geom = contract.strict_json_loads(show(f"public/areas/geom/{aid}.json", True).decode("utf-8"), f"{aid} geom")
        if not isinstance(geom, dict) or geom.get("id") != aid or not geom.get("trails"):
            raise CaError(f"{aid}: geom identity/trails are invalid")
        sil = contract.strict_json_loads(show(f"public/areas/silhouettes/{aid}.json", True).decode("utf-8"),
                                         f"{aid} silhouette")
        if (not isinstance(sil, dict) or set(sil) != {"b", "l"} or not isinstance(sil["b"], list)
                or len(sil["b"]) != 4 or not isinstance(sil["l"], list) or not sil["l"]):
            raise CaError(f"{aid}: silhouette is malformed")
        geoms[aid] = geom
    transitions = []
    for path, compact in ((INDEX_REPO, False), (BUNDLE_REPO, True)):
        before, after = show(path, False), show(path, True)
        brows, arows = _rows(before, f"baseline {path}", compact), _rows(after, f"candidate {path}", compact)
        added = arows[len(brows):]
        if arows[:len(brows)] != brows or [r[0] for r in added] != sorted(ids):
            raise CaError(f"{path}: rows are not baseline + the new areas appended in sorted id order")
        dump = _dumps_compact if compact else _dumps_default
        sep = b"," if compact else b", "
        if after != before[:-1] + sep + sep.join(dump([r])[1:-1] for r in added) + b"]":
            raise CaError(f"{path}: existing bytes changed")
        for row in added:
            check_new_row(row, registry["by_id"][row[0]], geoms[row[0]], path)
        transitions.append({"path": path, "baseline_sha256": _sha(before), "candidate_sha256": _sha(after),
                            "appended_ids": [r[0] for r in added]})
    return {"schema": "trekdex-ca-delta-v1", "area_ids": ids, "allowed_paths": want, "index_transitions": transitions}


def verify_cmd(args: argparse.Namespace) -> int:
    ids = [i for i in args.areas.split(",") if i]
    if not ids or len(ids) > HARD_MAX_CHUNK or len(set(ids)) != len(ids):
        raise CaError("areas must be 1..40 unique ids")
    staged = args.command == "verify-staged"
    if args.mode == "update":
        if len(ids) > MAX_UPDATE_AREAS:
            raise CaError(f"update is capped at {MAX_UPDATE_AREAS} areas")
        summary = _verify_update_delta(args.repo.resolve(), ids, staged=staged)
    else:
        summary = _verify_delta(args.repo.resolve(), ids, staged=staged)
    summary["receipt_sha256"] = contract.canonical_sha256(summary)
    if args.output:
        _write_json(args.output, summary)
    print(f"verified {args.mode} delta for {len(ids)} area(s) ({len(summary.get('allowed_paths', []))} allowed paths) "
          f"sha256={summary['receipt_sha256']}")
    return 0


# ----------------------------------------------------------- R2 candidates ---

def _area_geom_trails(payload: bytes, area_id: str) -> list[dict[str, Any]]:
    doc = contract.strict_json_loads(payload.decode("utf-8"), f"{area_id} geom")
    trails = doc.get("trails") if isinstance(doc, dict) else None
    if doc.get("id") != area_id or not isinstance(trails, list) or not trails:
        raise CaError(f"{area_id}: geom identity/trails are invalid")
    seen: set[str] = set()
    for number, trail in enumerate(trails, start=1):
        if (not isinstance(trail, dict) or not contract._is_plain_safe_text(trail.get("id"), maximum=512)
                or trail["id"] in seen):
            raise CaError(f"{area_id}: trail {number} identity is invalid or duplicate")
        seen.add(trail["id"])
    return trails


def expected_records(key: str, area_id: str, geom: bytes) -> list[list[Any]]:
    records: list[list[Any]] = []
    for trail in _area_geom_trails(geom, area_id):
        if key == "trail-search.json":
            if not contract._is_safe_display_text(trail.get("name"), maximum=1024):
                raise CaError(f"{area_id}: a trail has no qualified name")
            records.append([trail["name"], area_id, trail["id"], trail.get("distanceMi"), trail.get("difficulty")])
        else:
            segments = trail.get("segments") or []
            if not isinstance(segments, list) or not segments or any(not isinstance(s, list) for s in segments):
                raise CaError(f"{area_id}: trail {trail['id']} has no qualified segment")
            shape = contract._mols_shape(max(segments, key=len))
            if shape is None:
                raise CaError(f"{area_id}: trail {trail['id']} has no drawable segment")
            records.append([f"{area_id}/{trail['id']}", shape])
    if key == "trail-search.json":
        contract._strict_trail_search_records(
            json.dumps(records, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8"),
            f"{area_id} expected search records")
    else:
        contract._strict_trail_shape_records(
            json.dumps({r[0]: r[1] for r in records}, separators=(",", ":")).encode("utf-8"),
            f"{area_id} expected shape records")
    return records


def prove_global_delta(key: str, before: bytes, after: bytes, geoms: dict[str, bytes]) -> dict[str, Any]:
    """Only the exact deterministic records for the N areas are added, after every
    live record, in sorted area order; every other record is identical."""
    ids = sorted(geoms)
    if key == "trail-search.json":
        base = contract._strict_trail_search_records(before, "baseline trail-search")
        cand = contract._strict_trail_search_records(after, "candidate trail-search")
        belongs = lambda row: row[1] in geoms  # noqa: E731
    else:
        base = contract._strict_trail_shape_records(before, "baseline trail-shapes")
        cand = contract._strict_trail_shape_records(after, "candidate trail-shapes")
        prefixes = tuple(f"{i}/" for i in ids)
        belongs = lambda row: row[0].startswith(prefixes)  # noqa: E731
    if any(belongs(r) for r in base):
        raise CaError(f"live {key} already has records for one of the new areas; refusing to overwrite")
    want = [rec for aid in ids for rec in expected_records(key, aid, geoms[aid])]
    if cand[:len(base)] != base or cand[len(base):] != want:
        raise CaError(f"candidate {key} is not live records + the exact deterministic additions")
    return {"key": key, "baseline_records": len(base), "added_records": len(want),
            "baseline_sha256": _sha(before), "candidate_sha256": _sha(after)}


def derive_new_ids(repo: Path, live_index: bytes) -> list[str]:
    """The new areas = repo bundle rows beyond the LIVE index rows (the committed
    publish diff vs what R2 serves). Nothing comes from an input."""
    registry = load_registry(repo / "trailforge/golden/ca-areas.json")
    bundle = (repo / BUNDLE_REPO).read_bytes()
    new_rows = _rows(bundle, "repo bundle index", compact=True)
    live_rows = json.loads(live_index)
    if new_rows[:len(live_rows)] != live_rows:
        raise CaError("repo bundle index does not start with the live index rows")
    ids = [r[0] for r in new_rows[len(live_rows):]]
    if not 1 <= len(ids) <= MAX_SYNC_AREAS:
        raise CaError(f"{len(ids)} new areas (need 1..{MAX_SYNC_AREAS})")
    if ids != sorted(ids):
        raise CaError("new index rows are not in sorted id order")
    unknown = [i for i in ids if i not in registry["by_id"]]
    if unknown:
        raise CaError(f"new index rows not in the Canada registry: {unknown}")
    if any(r[0] in set(ids) for r in live_rows):
        raise CaError("a new area is already in the live index")
    return ids


def derive_areas_cmd(args: argparse.Namespace) -> int:
    ids = derive_new_ids(args.repo, args.live_index.read_bytes())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(ids) + "\n", encoding="utf-8")
    print(f"{len(ids)} new area(s) from the committed index diff: {','.join(ids)}")
    return 0


def build_candidates(args: argparse.Namespace) -> int:
    repo = args.repo
    registry = load_registry(repo / "trailforge/golden/ca-areas.json")
    expected = load_expected(repo / "trailforge/golden/ca-areas-expected.json")
    live = {k: Path(v).read_bytes() for k, v in (("index.json", args.live_index),
            ("trail-search.json", args.live_search), ("trail-shapes.json", args.live_shapes))}
    ids = derive_new_ids(repo, live["index.json"])
    if args.areas_file:
        listed = [i for i in args.areas_file.read_text(encoding="utf-8").split() if i]
        if listed != ids:
            raise CaError("areas file differs from the committed index diff")
    geoms: dict[str, bytes] = {}
    sils: dict[str, bytes] = {}
    for aid in ids:
        geoms[aid] = (repo / f"public/areas/geom/{aid}.json").read_bytes()
        sils[aid] = (repo / f"public/areas/silhouettes/{aid}.json").read_bytes()
        _area_geom_trails(geoms[aid], aid)
        contract.strict_json_loads(sils[aid].decode("utf-8"), f"{aid} silhouette")
        if aid not in expected:
            raise CaError(f"{aid} is not in the blessed expected table")
        problems = expected_problems(json.loads(geoms[aid]), aid, expected[aid])
        if problems:
            raise CaError(f"{aid} is not the blessed result: " + "; ".join(problems))
    bundle = (repo / BUNDLE_REPO).read_bytes()
    rows = json.loads(bundle)
    for row in rows[len(rows) - len(ids):]:
        check_new_row(row, registry["by_id"][row[0]], json.loads(geoms[row[0]]), "repo bundle index")
    if _dumps_compact(rows) != bundle:
        raise CaError("repo bundle index framing is not the compact producer framing")
    candidates: dict[str, bytes] = {}
    proofs = []
    for key, opener, closer, as_dict in (("trail-search.json", b"[", b"]", False),
                                         ("trail-shapes.json", b"{", b"}", True)):
        records = [rec for aid in ids for rec in expected_records(key, aid, geoms[aid])]
        after = smp._splice(live[key], records, opener, closer, as_dict)
        proofs.append(prove_global_delta(key, live[key], after, geoms))
        candidates[key] = after
    candidates["index.json"] = bundle

    out = args.out_dir
    plan: dict[str, Any] = {"schema": "trekdex-ca-r2-plan-v1", "areas": ids, "writes": [], "baseline": {},
                            "proofs": proofs}
    order: list[tuple[str, str, bytes]] = []
    order += [(f"{a}.json", f"geom/{a}.json", geoms[a]) for a in ids]
    order += [(f"silhouettes/{a}.json", f"sil/{a}.json", sils[a]) for a in ids]
    order += [("trail-shapes.json", "trail-shapes.json", candidates["trail-shapes.json"]),
              ("trail-search.json", "trail-search.json", candidates["trail-search.json"]),
              ("index.json", "index.json", candidates["index.json"])]
    keys = [k for k, _, _ in order]
    if len(keys) != 2 * len(ids) + 3 or len(set(keys)) != len(keys):
        raise CaError("write set is not exactly 2N area keys + the three shared files")
    for key, name, data in order:
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
        plan["writes"].append({"key": key, "file": name, "bytes": len(data), "sha256": _sha(data)})
    for key, data in live.items():
        plan["baseline"][key] = {"bytes": len(data), "sha256": _sha(data)}
    _write_json(out / "plan.json", plan)
    print(json.dumps({"areas": ids, "writes": len(plan["writes"])}, indent=2))
    return 0


def classify_orphans(args: argparse.Namespace) -> int:
    """Adopt-orphan gate. `--existing` is a TSV `key<TAB>etag` of per-area keys that ALREADY exist in R2,
    their bytes saved under `--orphan-dir/<key>`. A key may be overwritten only when (a) its area id is NOT in
    the live index.json, (b) the area's geom object is a System-1 leftover (an object with state "Canada", the
    same id and a cached_at stamp), and (c) a silhouette is the usual {"b","l"} document. Anything else refuses.
    Writes the adopt list (key, etag, sha256, file) to `--out`."""
    ids = [i for i in args.areas_file.read_text(encoding="utf-8").split() if i]
    live_ids = {row[0] for row in json.loads(args.live_index.read_bytes())}
    existing: dict[str, str] = {}
    for line in args.existing.read_text(encoding="utf-8").splitlines():
        if line.strip():
            key, etag = line.split("\t")
            existing[key] = etag
    wanted = {k for i in ids for k in (f"{i}.json", f"silhouettes/{i}.json")}
    extra = sorted(set(existing) - wanted)
    if extra:
        raise CaError("existing key is not a per-area key of this plan: " + ", ".join(extra))
    adopt = []
    for aid in ids:
        geom_key, sil_key = f"{aid}.json", f"silhouettes/{aid}.json"
        if geom_key not in existing and sil_key not in existing:
            continue
        if aid in live_ids:
            raise CaError(f"{aid}: already in the live index; a live area is never adopted")
        if geom_key not in existing:
            raise CaError(f"{aid}: silhouette exists without a System-1 geom; refusing to adopt")
        geom = json.loads((args.orphan_dir / geom_key).read_bytes())
        if (not isinstance(geom, dict) or geom.get("id") != aid or geom.get("state") != STATE
                or not isinstance(geom.get("cached_at"), str) or not geom["cached_at"]):
            raise CaError(f"{aid}: existing geom is not a System-1 Canada leftover (id/state/cached_at)")
        keys = [geom_key] + ([sil_key] if sil_key in existing else [])
        for key in keys:
            data = (args.orphan_dir / key).read_bytes()
            if key == sil_key:
                sil = json.loads(data)
                if not isinstance(sil, dict) or "b" not in sil or "l" not in sil:
                    raise CaError(f"{aid}: existing silhouette is not a silhouette document")
            if not existing[key]:
                raise CaError(f"{key}: existing object has no ETag")
            adopt.append({"key": key, "etag": existing[key], "sha256": _sha(data), "file": key})
    _write_json(args.out, {"schema": "trekdex-ca-r2-adopt-v1", "adopt": adopt})
    for item in adopt:
        print(f"ADOPT\t{item['key']}\t{item['etag']}\t{item['sha256']}")
    print(f"adopt {len(adopt)} existing orphan key(s)")
    return 0


def check_adopt_files(args: argparse.Namespace) -> int:
    """Every adopted key's file under `--dir` must exist and hash to the sha256 recorded in adopt.json."""
    adopt = json.loads(args.adopt.read_text(encoding="utf-8"))["adopt"]
    for item in adopt:
        path = args.dir / item["key"]
        if not path.is_file():
            raise CaError(f"{item['key']}: file is missing under {args.dir}")
        if _sha(path.read_bytes()) != item["sha256"]:
            raise CaError(f"{item['key']}: bytes differ from the adopt sha256")
    print(f"adopt files verified: {len(adopt)}")
    return 0


def rollback_decide(args: argparse.Namespace) -> int:
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    actions = smp.rollback_actions(plan, args.live_dir)
    for key in ("index.json", "trail-search.json", "trail-shapes.json"):
        print(f"{key}\t{actions[key]}")
    adopted: dict[str, dict[str, Any]] = {}
    if args.adopt:
        adopted = {a["key"]: a for a in json.loads(args.adopt.read_text(encoding="utf-8"))["adopt"]}
    candidate = {w["key"]: w["sha256"] for w in plan["writes"]}
    for key in candidate:
        if key in SHARED_KEYS:
            continue
        if key not in adopted:
            print(f"{key}\tdelete")
            continue
        # An adopted key goes back to its saved orphan bytes, never deleted. Anything that is neither the
        # candidate nor the orphan is a third party's write and refuses.
        if not args.cur_dir:
            raise CaError("rollback with adopted keys needs --cur-dir")
        cur = args.cur_dir / key
        if not cur.exists():
            print(f"{key}\trestore-orphan")
            continue
        got = _sha(cur.read_bytes())
        if got == candidate[key]:
            print(f"{key}\trestore-orphan")
        elif got == adopted[key]["sha256"]:
            print(f"{key}\tskip")
        else:
            raise CaError(f"{key}: live bytes are neither the candidate nor the saved orphan; refusing")
    return 0


# ------------------------------------------------------------ UPDATE mode ----
# Republish EXISTING Canadian areas. Cloned from the earlier country lane's reviewed update mode. Everything above
# (append-only publish, N-area sync) is untouched; these helpers only ever REPLACE the records of
# the listed areas in place and prove every other record is byte-identical. Canada adds one proof
# the earlier lane checked by hand: a trail that is still in the area keeps its id (retained ids are permanent).

MAX_UPDATE_AREAS = HARD_MAX_CHUNK
UPDATE_SCHEMA = "trekdex-ca-r2-update-plan-v1"


def _split_records(live: bytes, as_dict: bool, context: str, sep: str = ",") -> list[tuple[Any, str]]:
    """Top-level records of a JSON array/object WITH their exact raw text, so records can be kept
    or replaced byte-for-byte. Refuses any framing it cannot reproduce exactly."""
    try:
        text = live.decode("utf-8")
    except UnicodeDecodeError as error:
        raise CaError(f"{context} is not UTF-8") from error
    opener, closer = ("{", "}") if as_dict else ("[", "]")
    if len(text) < 2 or not text.startswith(opener) or not text.endswith(closer):
        raise CaError(f"{context} has unexpected framing")
    decoder = json.JSONDecoder()
    end = len(text) - 1
    pos = 1
    out: list[tuple[Any, str]] = []
    while pos < end:
        start = pos
        if as_dict:
            key, pos = decoder.raw_decode(text, pos)
            if not isinstance(key, str) or text[pos:pos + 1] != ":":
                raise CaError(f"{context} has an unexpected object entry")
            value, pos = decoder.raw_decode(text, pos + 1)
            rec: Any = [key, value]
        else:
            rec, pos = decoder.raw_decode(text, pos)
        out.append((rec, text[start:pos]))
        if pos == end:
            break
        if not text.startswith(sep, pos):
            raise CaError(f"{context} has unexpected record separators")
        pos += len(sep)
    if opener + sep.join(raw for _, raw in out) + closer != text:
        raise CaError(f"{context} framing cannot be reproduced exactly")
    return out


def _row_identity_kept(old: list[Any], new: list[Any], aid: str, entry: dict[str, Any] | None = None) -> None:
    """Update mode keeps the index row identity (id, name, state, relation/way). The one exception is
    an explicit registry opt-in `allow_rename: {from, reason}`: the live name must equal `from` exactly
    and the new name must be the entry's display_name; id, state and relation stay equal. A row that
    already carries the new name passes (idempotent re-run); anything else is refused."""
    if (len(old) not in (7, 8) or len(old) != len(new)
            or (old[0], old[2], *old[7:]) != (new[0], new[2], *new[7:])):
        raise CaError(f"{aid}: update must keep the row identity (id, name, state, relation)")
    if old[1] == new[1]:
        return
    rename = (entry or {}).get("allow_rename")
    if rename is None:
        raise CaError(f"{aid}: update must keep the row identity (id, name, state, relation)")
    if old[1] != rename["from"] or new[1] != entry.get("display_name"):
        raise CaError(f"{aid}: allow_rename needs the live name {rename['from']!r} and the registry "
                      f"display_name as the new name (live {old[1]!r}, new {new[1]!r})")


def trail_ids_retained(aid: str, old_geom: bytes, new_geom: bytes) -> dict[str, Any]:
    """A trail that stays in the area keeps its id. Ids present in both geoms are retained. An id
    that disappears while a NEW id carries the same trail name is a re-id of a retained trail and is
    refused. Plain additions and plain removals are allowed (the blessed table gates those)."""
    def trails(payload: bytes) -> dict[str, str]:
        return {t["id"]: _norm_name(t.get("name")) for t in _area_geom_trails(payload, aid)}
    old, new = trails(old_geom), trails(new_geom)
    dropped = sorted(set(old) - set(new))
    added = sorted(set(new) - set(old))
    dropped_names = {old[i] for i in dropped}
    reid = sorted(i for i in added if new[i] in dropped_names)
    if reid:
        raise CaError(f"{aid}: a retained trail changed id (same name, new id): {reid}; "
                      "trail ids are permanent once live")
    return {"area": aid, "retained": len(set(old) & set(new)), "dropped": dropped, "added": added}


def replace_index(args: argparse.Namespace) -> int:
    """Replace ONLY the listed areas' rows in public/areas/index.json, in place."""
    registry = load_registry(args.registry)
    target = args.target
    if target.is_symlink() or not target.is_file():
        raise CaError("index target is missing or unsafe")
    before = target.read_bytes()
    _rows(before, "canonical master index", compact=False)
    pieces = _split_records(before, False, "canonical master index", sep=", ")
    ids = [i for i in args.selected.read_text(encoding="utf-8").split() if i]
    if not 1 <= len(ids) <= MAX_UPDATE_AREAS or len(set(ids)) != len(ids):
        raise CaError(f"update needs 1..{MAX_UPDATE_AREAS} unique areas")
    raws = [raw for _, raw in pieces]
    for aid in ids:
        if aid not in registry["by_id"]:
            raise CaError(f"{aid} is not in the Canada registry")
        src = _read_json(args.rows_dir / aid / "index.json", f"{aid} published row")
        if not isinstance(src, list) or len(src) != 1:
            raise CaError(f"{aid}: published index is not exactly one row")
        geom = _read_json(args.geom_dir / f"{aid}.json", f"{aid} geom")
        check_new_row(src[0], registry["by_id"][aid], geom, "published row")
        spots = [n for n, (row, _) in enumerate(pieces) if row[0] == aid]
        if len(spots) != 1:
            raise CaError(f"{aid} is not in the canonical master index; update never adds areas")
        _row_identity_kept(pieces[spots[0]][0], src[0], aid, registry["by_id"][aid])
        raws[spots[0]] = _dumps_default([src[0]])[1:-1].decode("utf-8")
    after = ("[" + ", ".join(raws) + "]").encode("utf-8")
    after_rows = _rows(after, "updated master index", compact=False)
    if [r[0] for r in after_rows] != [r[0] for r, _ in pieces]:
        raise CaError("row order changed")
    target.write_bytes(after)
    print(f"replaced {len(ids)} row(s) in place in {target}")
    return 0


def _verify_update_delta(repo: Path, ids: list[str], *, staged: bool) -> dict[str, Any]:
    registry = load_registry(repo / "trailforge/golden/ca-areas.json")
    names_cmd = ["diff", "--cached"] if staged else ["diff"]
    span = [] if staged else ["HEAD^", "HEAD"]

    def names(flt: str) -> list[str]:
        return [n for n in _git(repo, *names_cmd, "--name-only", f"--diff-filter={flt}", "-z", *span)
                .decode("utf-8").split("\0") if n]

    if names("D") or names("A") or names("R") or names("C") or names("T"):
        raise CaError("update diff contains an added, deleted, renamed or type-changed path")
    changed = names("M")
    allowed = set(area_paths(ids))
    if len(allowed) != 2 * len(ids) + 2 or set(changed) - allowed or len(changed) != len(set(changed)):
        raise CaError(f"update diff is outside the 2N+2 allowlist: {changed}")
    missing = [f"public/areas/geom/{a}.json" for a in ids if f"public/areas/geom/{a}.json" not in changed]
    if missing:
        raise CaError(f"update did not change these geoms: {missing}")
    index_changed = [INDEX_REPO in changed, BUNDLE_REPO in changed]
    if index_changed[0] != index_changed[1]:
        raise CaError("only one of the two index files changed")

    def show(path: str, new: bool) -> bytes:
        return _git(repo, "show", (f":{path}" if staged else f"HEAD:{path}") if new else
                    (f"HEAD:{path}" if staged else f"HEAD^:{path}"))

    geoms = {}
    retention = []
    for aid in ids:
        new_geom = show(f"public/areas/geom/{aid}.json", True)
        geom = contract.strict_json_loads(new_geom.decode("utf-8"), f"{aid} geom")
        if not isinstance(geom, dict) or geom.get("id") != aid or not geom.get("trails"):
            raise CaError(f"{aid}: geom identity/trails are invalid")
        retention.append(trail_ids_retained(aid, show(f"public/areas/geom/{aid}.json", False), new_geom))
        sil = contract.strict_json_loads(show(f"public/areas/silhouettes/{aid}.json", True).decode("utf-8"),
                                         f"{aid} silhouette")
        if (not isinstance(sil, dict) or set(sil) != {"b", "l"} or not isinstance(sil["b"], list)
                or len(sil["b"]) != 4 or not isinstance(sil["l"], list) or not sil["l"]):
            raise CaError(f"{aid}: silhouette is malformed")
        geoms[aid] = geom
    transitions = []
    for path, compact in ((INDEX_REPO, False), (BUNDLE_REPO, True)):
        before, after = show(path, False), show(path, True)
        _rows(before, f"baseline {path}", compact)
        _rows(after, f"candidate {path}", compact)
        sep = "," if compact else ", "
        bp = _split_records(before, False, f"baseline {path}", sep)
        ap = _split_records(after, False, f"candidate {path}", sep)
        if [r[0] for r, _ in bp] != [r[0] for r, _ in ap]:
            raise CaError(f"{path}: row ids or order changed (update replaces rows in place)")
        dump = _dumps_compact if compact else _dumps_default
        replaced = []
        for (brow, braw), (arow, araw) in zip(bp, ap):
            if arow[0] in geoms:
                check_new_row(arow, registry["by_id"][arow[0]], geoms[arow[0]], path)
                _row_identity_kept(brow, arow, arow[0], registry["by_id"][arow[0]])
                if araw != dump([arow])[1:-1].decode("utf-8"):
                    raise CaError(f"{path}: {arow[0]} row framing differs from the producer")
                replaced.append(arow[0])
            elif araw != braw:
                raise CaError(f"{path}: row {arow[0]} is not one of the updated areas but its bytes changed")
        if sorted(replaced) != sorted(ids):
            raise CaError(f"{path}: an updated area has no row")
        transitions.append({"path": path, "baseline_sha256": _sha(before), "candidate_sha256": _sha(after),
                            "replaced_ids": sorted(replaced)})
    return {"schema": "trekdex-ca-update-delta-v1", "area_ids": ids, "allowed_paths": sorted(allowed),
            "changed_paths": changed, "index_transitions": transitions, "trail_id_retention": retention}


def _owner_search(rec: Any) -> Any:
    return rec[1] if isinstance(rec, list) and len(rec) > 1 else None


def _owner_shapes(rec: Any) -> Any:
    return rec[0].split("/", 1)[0] if isinstance(rec[0], str) and "/" in rec[0] else None


def replace_area_records(live: bytes, key: str, new_records: dict[str, list[Any]]) -> bytes:
    """LIVE bytes with each listed area's contiguous record block replaced IN PLACE by its
    new records; every other record keeps its exact live bytes and position."""
    as_dict = key == "trail-shapes.json"
    owner = _owner_shapes if as_dict else _owner_search
    pieces = _split_records(live, as_dict, f"live {key}")
    out: list[str] = []
    blocks: dict[int, str] = {}
    skip: set[int] = set()
    for aid, records in new_records.items():
        idx = [n for n, (rec, _) in enumerate(pieces) if owner(rec) == aid]
        if not idx or idx != list(range(idx[0], idx[-1] + 1)):
            raise CaError(f"live {key} has no single contiguous block for {aid}; refusing to update in place")
        if as_dict:
            parts = [json.dumps({r[0]: r[1]}, separators=(",", ":"))[1:-1] for r in records]
        else:
            parts = [json.dumps(r, separators=(",", ":"), ensure_ascii=True) for r in records]
        blocks[idx[0]] = ",".join(parts)
        skip.update(idx)
    for n, (_, raw) in enumerate(pieces):
        if n in blocks:
            out.append(blocks[n])
        elif n not in skip:
            out.append(raw)
    opener, closer = ("{", "}") if as_dict else ("[", "]")
    return (opener + ",".join(out) + closer).encode("utf-8")


def prove_update_delta(key: str, before: bytes, after: bytes, geoms: dict[str, bytes]) -> dict[str, Any]:
    """Only the listed areas' records changed (to the exact deterministic records), all in
    their original position; every other record is byte-identical."""
    as_dict = key == "trail-shapes.json"
    owner = _owner_shapes if as_dict else _owner_search
    strict = contract._strict_trail_shape_records if as_dict else contract._strict_trail_search_records
    base = strict(before, f"baseline {key}")
    cand = strict(after, f"candidate {key}")
    bp = _split_records(before, as_dict, f"baseline {key}")
    ap = _split_records(after, as_dict, f"candidate {key}")
    others_b = [raw for rec, raw in bp if owner(rec) not in geoms]
    others_a = [raw for rec, raw in ap if owner(rec) not in geoms]
    if others_b != others_a:
        raise CaError(f"candidate {key} changed a record outside the updated areas")
    # list-level cross-check: same positions, blocks swapped for the deterministic records
    expect: list[Any] = []
    done: set[str] = set()
    for rec in base:
        aid = owner(rec)
        if aid in geoms:
            if aid not in done:
                expect += expected_records(key, aid, geoms[aid])
                done.add(aid)
        else:
            expect.append(rec)
    if done != set(geoms):
        raise CaError(f"live {key} is missing records for an updated area")
    if cand != expect:
        raise CaError(f"candidate {key} is not live records with the exact deterministic replacements")
    old_n = sum(1 for r in base if owner(r) in geoms)
    new_n = sum(1 for r in cand if owner(r) in geoms)
    return {"key": key, "baseline_records": len(base), "candidate_records": len(cand),
            "replaced_records_old": old_n, "replaced_records_new": new_n,
            "other_records_byte_identical": len(others_b),
            "baseline_sha256": _sha(before), "candidate_sha256": _sha(after)}


def live_ca_ids(repo: Path, live_index: bytes) -> list[str]:
    registry = load_registry(repo / "trailforge/golden/ca-areas.json")
    return [r[0] for r in json.loads(live_index) if isinstance(r, list) and r and r[0] in registry["by_id"]]


def live_ca_ids_cmd(args: argparse.Namespace) -> int:
    ids = live_ca_ids(args.repo, args.live_index.read_bytes())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(ids) + "\n", encoding="utf-8")
    print(f"{len(ids)} Canadian area(s) in the live index")
    return 0


def derive_update_ids(repo: Path, live_index: bytes, live_areas_dir: Path) -> list[str]:
    """The update set = Canadian areas whose repo geom/silhouette (or index row) differ from
    the LIVE R2 objects. The repo bundle must list exactly the live areas in the same order
    (update never adds or removes an area), and any non-Canadian row must equal live."""
    registry = load_registry(repo / "trailforge/golden/ca-areas.json")
    expected = load_expected(repo / "trailforge/golden/ca-areas-expected.json")
    live_rows = json.loads(live_index)
    bundle_rows = _rows((repo / BUNDLE_REPO).read_bytes(), "repo bundle index", compact=True)
    if [r[0] for r in live_rows] != [r[0] for r in bundle_rows]:
        raise CaError("repo bundle index lists different areas (or order) than the live index; "
                      "update replaces existing areas only, publish new ones first")
    changed: set[str] = set()
    for live_row, bundle_row in zip(live_rows, bundle_rows):
        if live_row != bundle_row:
            if bundle_row[0] not in registry["by_id"]:
                raise CaError(f"non-Canadian index row {bundle_row[0]} differs from live; refusing")
            changed.add(bundle_row[0])
    for aid in live_ca_ids(repo, live_index):
        for rel, live_path in ((f"public/areas/geom/{aid}.json", live_areas_dir / f"{aid}.json"),
                               (f"public/areas/silhouettes/{aid}.json", live_areas_dir / "silhouettes" / f"{aid}.json")):
            if not live_path.is_file():
                raise CaError(f"live object for {rel} was not downloaded: the 2N keys must already exist")
            repo_path = repo / rel
            if not repo_path.is_file():
                raise CaError(f"{rel} is missing from the repo")
            if repo_path.read_bytes() != live_path.read_bytes():
                changed.add(aid)
    ids = sorted(changed)
    if not 1 <= len(ids) <= MAX_UPDATE_AREAS:
        raise CaError(f"{len(ids)} area(s) to update (need 1..{MAX_UPDATE_AREAS})")
    check_update_eligible(registry, expected, {r[0] for r in live_rows}, ids)
    return ids


def derive_update_areas_cmd(args: argparse.Namespace) -> int:
    ids = derive_update_ids(args.repo, args.live_index.read_bytes(), args.live_areas_dir)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(ids) + "\n", encoding="utf-8")
    print(f"{len(ids)} area(s) to update from the repo vs live R2: {','.join(ids)}")
    return 0


def build_update_candidates(args: argparse.Namespace) -> int:
    repo = args.repo
    registry = load_registry(repo / "trailforge/golden/ca-areas.json")
    expected = load_expected(repo / "trailforge/golden/ca-areas-expected.json")
    live = {k: Path(v).read_bytes() for k, v in (("index.json", args.live_index),
            ("trail-search.json", args.live_search), ("trail-shapes.json", args.live_shapes))}
    ids = derive_update_ids(repo, live["index.json"], args.live_areas_dir)
    if args.areas_file:
        listed = [i for i in args.areas_file.read_text(encoding="utf-8").split() if i]
        if listed != ids:
            raise CaError("areas file differs from the repo-vs-live derivation")
    geoms: dict[str, bytes] = {}
    sils: dict[str, bytes] = {}
    old: dict[str, bytes] = {}
    retention = []
    for aid in ids:
        geoms[aid] = (repo / f"public/areas/geom/{aid}.json").read_bytes()
        sils[aid] = (repo / f"public/areas/silhouettes/{aid}.json").read_bytes()
        _area_geom_trails(geoms[aid], aid)
        contract.strict_json_loads(sils[aid].decode("utf-8"), f"{aid} silhouette")
        problems = expected_problems(json.loads(geoms[aid]), aid, expected[aid])
        if problems:
            raise CaError(f"{aid} is not the blessed result: " + "; ".join(problems))
        old[f"{aid}.json"] = (args.live_areas_dir / f"{aid}.json").read_bytes()
        old[f"silhouettes/{aid}.json"] = (args.live_areas_dir / "silhouettes" / f"{aid}.json").read_bytes()
        retention.append(trail_ids_retained(aid, old[f"{aid}.json"], geoms[aid]))
    # index.json: splice the new rows onto the LIVE bytes (live framing kept), then prove the
    # result is exactly the repo bundle's rows.
    bundle = (repo / BUNDLE_REPO).read_bytes()
    bundle_rows = _rows(bundle, "repo bundle index", compact=True)
    live_pieces = _split_records(live["index.json"], False, "live index.json")
    by_id = {r[0]: r for r in bundle_rows}
    raws = []
    for row, raw in live_pieces:
        if row[0] in geoms:
            new_row = by_id[row[0]]
            check_new_row(new_row, registry["by_id"][row[0]], json.loads(geoms[row[0]]), "repo bundle index")
            _row_identity_kept(row, new_row, row[0], registry["by_id"][row[0]])
            raws.append(_dumps_compact([new_row])[1:-1].decode("utf-8"))
        else:
            raws.append(raw)
    index_after = ("[" + ",".join(raws) + "]").encode("utf-8")
    if json.loads(index_after) != bundle_rows:
        raise CaError("candidate index.json rows differ from the repo bundle index")
    candidates: dict[str, bytes] = {"index.json": index_after}
    proofs = [{"key": "index.json", "baseline_sha256": _sha(live["index.json"]),
               "candidate_sha256": _sha(index_after), "replaced_ids": ids,
               "other_rows_byte_identical": len(live_pieces) - len(ids)}]
    for key in ("trail-search.json", "trail-shapes.json"):
        new_records = {aid: expected_records(key, aid, geoms[aid]) for aid in ids}
        after = replace_area_records(live[key], key, new_records)
        proofs.append(prove_update_delta(key, live[key], after, geoms))
        candidates[key] = after

    out = args.out_dir
    plan: dict[str, Any] = {"schema": UPDATE_SCHEMA, "mode": "update", "areas": ids,
                            "writes": [], "baseline": {}, "old_objects": {}, "proofs": proofs,
                            "trail_id_retention": retention}
    order: list[tuple[str, str, bytes]] = []
    order += [(f"{a}.json", f"geom/{a}.json", geoms[a]) for a in ids]
    order += [(f"silhouettes/{a}.json", f"sil/{a}.json", sils[a]) for a in ids]
    order += [("trail-shapes.json", "trail-shapes.json", candidates["trail-shapes.json"]),
              ("trail-search.json", "trail-search.json", candidates["trail-search.json"]),
              ("index.json", "index.json", candidates["index.json"])]
    keys = [k for k, _, _ in order]
    if len(keys) != 2 * len(ids) + 3 or len(set(keys)) != len(keys) or any("parking" in k for k in keys):
        raise CaError("write set is not exactly 2N area keys + the three shared files")
    for key, name, data in order:
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
        plan["writes"].append({"key": key, "file": name, "bytes": len(data), "sha256": _sha(data)})
    for key, data in live.items():
        plan["baseline"][key] = {"bytes": len(data), "sha256": _sha(data)}
    for key, data in old.items():
        plan["old_objects"][key] = {"file": f"areas/{key}", "bytes": len(data), "sha256": _sha(data)}
    _write_json(out / "plan.json", plan)
    print(json.dumps({"areas": ids, "writes": len(plan["writes"])}, indent=2))
    return 0


def rollback_update_actions(plan: dict[str, Any], live_dir: Path) -> list[tuple[str, str]]:
    """Per overwritten object: 'restore' when live is the applied candidate, 'skip' when it
    is already the old bytes, REFUSE for anything else (a third party wrote it).
    Shared files first (index first so the app stops listing new data), then per-area."""
    if plan.get("schema") != UPDATE_SCHEMA:
        raise CaError("plan is not an update plan")
    actions: list[tuple[str, str]] = []
    shared = smp.rollback_actions(plan, live_dir)
    actions += [(key, shared[key]) for key in SHARED_KEYS]
    cand = {w["key"]: w["sha256"] for w in plan["writes"]}
    for key, old in plan["old_objects"].items():
        path = live_dir / key
        if not path.is_file():
            raise CaError(f"live {key} is missing; an update never removes objects, refusing to roll back over it")
        now = _sha(path.read_bytes())
        if now == cand[key] and now != old["sha256"]:
            actions.append((key, "restore"))
        elif now == old["sha256"]:
            actions.append((key, "skip"))
        else:
            raise CaError(f"live {key} is neither the applied candidate nor the old bytes; refusing to roll back over it")
    return actions


def rollback_decide_update(args: argparse.Namespace) -> int:
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    for key, action in rollback_update_actions(plan, args.live_dir):
        print(f"{key}\t{action}")
    return 0


# ----------------------------------------------------------------------- CLI --

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("select")
    s.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    s.add_argument("--index", type=Path, default=ROOT / INDEX_REPO)
    s.add_argument("--areas", required=True)
    s.add_argument("--province", required=True, choices=sorted(PROVINCES))
    s.add_argument("--chunk-size", default=str(DEFAULT_CHUNK))
    s.add_argument("--mode", required=True)
    s.add_argument("--expected", type=Path, default=EXPECTED_PATH)
    s.add_argument("--out", required=True, type=Path)
    s.add_argument("--github-output", type=Path)
    a = sub.add_parser("prepare-areas")
    a.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    a.add_argument("--selected", required=True, type=Path)
    a.add_argument("--bounds-pbf", required=True, type=Path)
    a.add_argument("--mode", required=True, choices=["qualify", "publish"])
    a.add_argument("--out-dir", required=True, type=Path)
    u = sub.add_parser("check-boundary-unique")
    u.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    u.add_argument("--area-id", required=True)
    u.add_argument("--pbf", required=True, type=Path)
    pu = sub.add_parser("pbf-url")
    pu.add_argument("--province", required=True, choices=sorted(PROVINCES))
    ip = sub.add_parser("index-for-publish")
    ip.add_argument("--index", required=True, type=Path)
    ip.add_argument("--area-json", required=True, type=Path)
    ip.add_argument("--out", required=True, type=Path)
    fp = sub.add_parser("finish-publish")
    fp.add_argument("--index", required=True, type=Path)
    fp.add_argument("--publish-index", required=True, type=Path)
    fp.add_argument("--geom", required=True, type=Path)
    fp.add_argument("--area-json", required=True, type=Path)
    fp.add_argument("--registry", type=Path, default=None,
                    help="Canada registry: applies the area's trail_id_pins opt-in (ca-run-area.sh passes it)")
    fp.add_argument("--live-geom-dir", type=Path, default=LIVE_GEOM_DIR)
    e = sub.add_parser("assert-expected")
    e.add_argument("--geom", required=True, type=Path)
    e.add_argument("--area-id", required=True)
    e.add_argument("--expected", type=Path, default=EXPECTED_PATH)
    r = sub.add_parser("report-area")
    for name in ("area-json", "geom", "trails-geojson", "removed-geojson", "assembly-json", "out"):
        r.add_argument(f"--{name}", required=True, type=Path)
    r.add_argument("--expected", type=Path, default=EXPECTED_PATH)
    r.add_argument("--live-geom-dir", type=Path, default=LIVE_GEOM_DIR)
    r.add_argument("--live-index", type=Path, default=ROOT / INDEX_REPO)
    f = sub.add_parser("mark-failed")
    f.add_argument("--area-id", required=True)
    f.add_argument("--stage", required=True)
    f.add_argument("--area-json", type=Path)
    f.add_argument("--out", required=True, type=Path)
    q = sub.add_parser("qualify-aggregate")
    q.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    q.add_argument("--reports-dir", required=True, type=Path)
    q.add_argument("--out-dir", required=True, type=Path)
    m = sub.add_parser("merge-index")
    m.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    m.add_argument("--selected", required=True, type=Path)
    m.add_argument("--rows-dir", required=True, type=Path)
    m.add_argument("--geom-dir", required=True, type=Path)
    m.add_argument("--target", required=True, type=Path)
    for name in ("verify-staged", "verify-commit"):
        v = sub.add_parser(name)
        v.add_argument("--repo", type=Path, default=Path("."))
        v.add_argument("--areas", required=True)
        v.add_argument("--mode", choices=["publish", "update"], default="publish")
        v.add_argument("--output", type=Path)
    d = sub.add_parser("derive-areas")
    d.add_argument("--repo", type=Path, default=Path("."))
    d.add_argument("--live-index", required=True, type=Path)
    d.add_argument("--out", required=True, type=Path)
    b = sub.add_parser("build-candidates")
    b.add_argument("--repo", type=Path, default=Path("."))
    for name in ("live-index", "live-search", "live-shapes"):
        b.add_argument(f"--{name}", required=True, type=Path)
    b.add_argument("--areas-file", type=Path)
    b.add_argument("--out-dir", required=True, type=Path)
    c = sub.add_parser("rollback-decide")
    c.add_argument("--plan", required=True, type=Path)
    c.add_argument("--live-dir", required=True, type=Path)
    c.add_argument("--adopt", type=Path)
    c.add_argument("--cur-dir", type=Path)
    k = sub.add_parser("check-adopt-files")
    k.add_argument("--adopt", required=True, type=Path)
    k.add_argument("--dir", required=True, type=Path)
    o = sub.add_parser("classify-orphans")
    o.add_argument("--areas-file", required=True, type=Path)
    o.add_argument("--live-index", required=True, type=Path)
    o.add_argument("--existing", required=True, type=Path)
    o.add_argument("--orphan-dir", required=True, type=Path)
    o.add_argument("--out", required=True, type=Path)
    ri = sub.add_parser("replace-index")
    ri.add_argument("--registry", type=Path, default=REGISTRY_PATH)
    ri.add_argument("--selected", required=True, type=Path)
    ri.add_argument("--rows-dir", required=True, type=Path)
    ri.add_argument("--geom-dir", required=True, type=Path)
    ri.add_argument("--target", required=True, type=Path)
    ld = sub.add_parser("live-ca-ids")
    ld.add_argument("--repo", type=Path, default=Path("."))
    ld.add_argument("--live-index", required=True, type=Path)
    ld.add_argument("--out", required=True, type=Path)
    du = sub.add_parser("derive-update-areas")
    du.add_argument("--repo", type=Path, default=Path("."))
    du.add_argument("--live-index", required=True, type=Path)
    du.add_argument("--live-areas-dir", required=True, type=Path)
    du.add_argument("--out", required=True, type=Path)
    bu = sub.add_parser("build-update-candidates")
    bu.add_argument("--repo", type=Path, default=Path("."))
    for name in ("live-index", "live-search", "live-shapes", "live-areas-dir"):
        bu.add_argument(f"--{name}", required=True, type=Path)
    bu.add_argument("--areas-file", type=Path)
    bu.add_argument("--out-dir", required=True, type=Path)
    ru = sub.add_parser("rollback-decide-update")
    ru.add_argument("--plan", required=True, type=Path)
    ru.add_argument("--live-dir", required=True, type=Path)
    args = p.parse_args(argv)
    handlers = {"select": select_cmd, "prepare-areas": prepare_areas,
                "check-boundary-unique": check_boundary_unique_cmd,
                "pbf-url": pbf_url_cmd, "index-for-publish": index_for_publish_cmd, "finish-publish": finish_publish_cmd, "assert-expected": assert_expected,
                "report-area": report_area, "mark-failed": mark_failed, "qualify-aggregate": qualify_aggregate,
                "merge-index": merge_index, "verify-staged": verify_cmd, "verify-commit": verify_cmd,
                "derive-areas": derive_areas_cmd, "build-candidates": build_candidates,
                "rollback-decide": rollback_decide, "classify-orphans": classify_orphans,
                "check-adopt-files": check_adopt_files,
                "replace-index": replace_index, "live-ca-ids": live_ca_ids_cmd,
                "derive-update-areas": derive_update_areas_cmd,
                "build-update-candidates": build_update_candidates,
                "rollback-decide-update": rollback_decide_update}
    try:
        return handlers[args.command](args)
    except (CaError, smp.SimpleError, contract.ManifestError, contract.InventoryError, OSError, ValueError,
            KeyError) as error:
        print(f"REFUSED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
