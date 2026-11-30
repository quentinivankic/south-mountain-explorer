"""Tests for the Canada extend_trail bridge (scripts/ca_extend_trail.py) and the container_from_routes extra_way_ids
option (trailforge/assemble/areas.py ca_route_container, ca_rules.validate_container_from_routes). One input-mutation
or constant-mutation test per gate, a positive control shaped like Cape Spear Path, and a negative control for every
refused candidate of the mechanism vet (Le Castor, L'Assomption, Poland Lake, Cowichan, Buller Pass, Heart Mountain,
Robitaille, Grande Baie, Woodland Walk, Lost Lake), built from the OSM tags the vet recorded."""
from __future__ import annotations
import json
import math
import os
import subprocess
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ca_extend_trail as ext  # noqa: E402
import ca_publish  # noqa: E402
from test_ca_publish import _entry, _registry  # noqa: E402
shapely_geometry = pytest.importorskip("shapely.geometry")
pytest.importorskip("osmium")
SRC = "https://www.openstreetmap.org/relation/2199386"
LON0, LAT0 = -52.70, 47.50
BOX = shapely_geometry.box(LON0 - 0.05, LAT0 - 0.05, LON0 + 0.10, LAT0 + 0.05)
M_PER_DEG_LON = math.pi / 180 * 6371008.8 * math.cos(math.radians(LAT0))
def P(dx, dy=0.0):
    return (LON0 + dx, LAT0 + dy)
def entry(**over):
    base = {"name": "Spear Path", "way_ids": [500], "source": SRC, "reason": "bridge"}
    base.update(over)
    return base
def way(points, nodes, **tags):
    return {"tags": {"highway": "path", **tags}, "nodes": list(nodes), "coords": list(points)}
def feature(name, lines, member_ways, kind="trail"):
    return {"type": "Feature",
            "properties": {"name": name, "kind": kind, "member_ways": list(member_ways), "length_mi": 1.0},
            "geometry": {"type": "MultiLineString", "coordinates": [[list(p) for p in line] for line in lines]}}
# Target: two pieces, A on dx 0..0.01 and B on dx 0.02..0.03, a 0.01 deg (about 750 m) gap. Way 500 bridges it.
PIECE_A, PIECE_B = [P(0.0), P(0.01)], [P(0.02), P(0.03)]
BRIDGE = way([P(0.01), P(0.015), P(0.02)], [1, 2, 3])
def target(lines=(PIECE_A, PIECE_B), member_ways=(10, 11), name="Spear Path"):
    return feature(name, lines, member_ways)
def build(entries=None, ways=None, routes=None, features=None, boundary=BOX):
    feats = features if features is not None else [target(), feature("Other Trail", [[P(0.0, 0.03), P(0.01, 0.03)]], [99])]
    ev = ext.build(entries or [entry()], ways if ways is not None else {500: BRIDGE}, routes or {}, feats, boundary)
    return ev, feats
def refused(match, **kw):
    with pytest.raises(ext.ExtendError, match=match):
        build(**kw)
# ------------------------------------------------------------------ validator
@pytest.mark.parametrize("bad", [
    [], "x", {}, [entry(extra=1)], [{"name": "A"}], [entry(way_ids=[])], [entry(way_ids=[1, 1])],
    [entry(way_ids=[0])], [entry(way_ids=[True])], [entry(way_ids=list(range(1, 7)))], [entry(name=" padded ")],
    [entry(name="")], [entry(source="http://x.ca/y")], [entry(source="https://")], [entry(reason=" ")],
    [entry(), entry()], [entry(max_added_mi=0)], [entry(max_added_mi=5.01)], [entry(max_added_mi=True)],
    [entry(max_added_mi="1")], [entry(allow_track=True)], [entry(allow_piste=[500])],
])
def test_validator_rejects(bad):
    with pytest.raises(ext.ExtendError):
        ext.validate_extend_trail(bad)
def test_validator_accepts_the_cap_and_default():
    assert ext.validate_extend_trail([entry(max_added_mi=5.0)])
    assert ext.validate_extend_trail([entry()])
    assert (ext.DEFAULT_MAX_ADDED_MI, ext.HARD_CAP_MI, ext.MAX_WAYS) == (1.0, 5.0, 5)
def test_mutation_hard_cap_is_the_gate(monkeypatch):
    monkeypatch.setattr(ext, "HARD_CAP_MI", 6.0)
    assert ext.validate_extend_trail([entry(max_added_mi=5.5)])
# ------------------------------------------------------------ registry wiring
def test_registry_validator_wired(tmp_path):
    ca_publish._check_extend_trail("x-ca-nl", {})
    ca_publish._check_extend_trail("x-ca-nl", {"extend_trail": [entry()]})
    with pytest.raises(ca_publish.CaError, match="way_ids"):
        ca_publish._check_extend_trail("x-ca-nl", {"extend_trail": [entry(way_ids=[])]})
    with pytest.raises(ca_publish.CaError, match="relation-backed"):
        ca_publish._check_extend_trail("x-ca-nl", {"way_id": 5, "extend_trail": [entry()]})
    with pytest.raises(ca_publish.CaError, match="adopt_ways"):
        ca_publish._check_extend_trail("x-ca-nl", {"extend_trail": [entry()], "adopt_ways": [
            {"name": "Spear Path", "way_ids": [9], "source": SRC, "reason": "r"}]})
    with pytest.raises(ca_publish.CaError, match="whole_route"):
        ca_publish._check_extend_trail("x-ca-nl", {"extend_trail": [entry()], "whole_route": [{"name": "Spear Path"}]})
    with pytest.raises(ca_publish.CaError, match="listed way_names"):
        ca_publish._check_extend_trail("x-ca-nl", {"extend_trail": [entry()], "container_from_routes": {
            "way_names": ["Other Path", "Third Path"]}})
    reg = _registry(tmp_path, [_entry(0, extend_trail=[entry(way_ids=[1, 1])])])
    with pytest.raises(ca_publish.CaError, match="extend_trail"):
        ca_publish.load_registry(reg)
    assert ca_publish.load_registry(_registry(tmp_path, [_entry(0, extend_trail=[entry()])]))
def test_committed_registry_has_only_the_approved_entry():
    reg = ca_publish.load_registry()
    found = {(a["id"], e["name"], tuple(e["way_ids"])) for a in reg["areas"] for e in a.get("extend_trail", [])}
    assert found == {("east-coast-trail-ca-nl", "Cape Spear Path", (439052976,))}
    extras = {a["id"]: a["container_from_routes"]["extra_way_ids"] for a in reg["areas"]
              if "extra_way_ids" in a.get("container_from_routes", {})}
    assert extras == {"east-coast-trail-ca-nl": [439052976]}
    ect = reg["by_id"]["east-coast-trail-ca-nl"]
    assert ect["extend_trail"][0]["max_added_mi"] <= ext.HARD_CAP_MI
    assert "Cape Spear Path" in ect["container_from_routes"]["way_names"]
    assert not any(a["id"].startswith("whiteshell") and "extend_trail" in a for a in reg["areas"])
# ------------------------------------------------------- positive (Cape Spear)
def test_bridge_joins_two_pieces_and_adds_only_the_bridge():
    ev, feats = build()
    t = feats[0]
    assert len(t["geometry"]["coordinates"]) == 3 and t["geometry"]["coordinates"][-1] == [list(p) for p in BRIDGE["coords"]]
    assert t["properties"]["member_ways"] == [10, 11, 500] and t["properties"]["extend_source"] == SRC
    (e,) = ev
    assert (e["pieces_before"], e["pieces_after"], e["inside_share"], e["overlap_share"]) == (2, 1, 1.0, 0.0)
    assert abs(e["added_mi"] * ext.M_PER_MI - 0.01 * M_PER_DEG_LON) < 5
    assert feats[1]["geometry"]["coordinates"] == [[list(P(0.0, 0.03)), list(P(0.01, 0.03))]]
def test_a_long_way_is_cut_at_the_joins():
    long_way = way([P(-0.005, 0.0005), P(0.01), P(0.015), P(0.02), P(0.025, 0.0005)], [7, 1, 2, 3, 8])
    ev, feats = build(ways={500: long_way})
    assert feats[0]["geometry"]["coordinates"][-1] == [list(P(0.01)), list(P(0.015)), list(P(0.02))]
def test_cape_spear_shape_unnamed_main_role_hiking_member_passes():
    ev, _ = build(ways={500: way(BRIDGE["coords"], [1, 2, 3], surface="ground", width="1")},
                  routes={500: [("hiking", "")]})
    assert ev[0]["pieces_after"] == 1
# ---------------------------------------------------------------- the gates --
def test_gate_exactly_one_trail_of_that_name():
    refused("0 assembled trails", features=[target(name="Another Path")])
    refused("2 assembled trails", features=[target(), target(member_ways=(12,))])
    _, feats = build(features=[target(), feature("Spear Path", [[P(0.5, 0.5), P(0.51, 0.5)]], [55], kind="poi")])
def test_gate_at_least_two_pieces():
    refused("already one piece", features=[target(lines=([P(0.0), P(0.01)], [P(0.01), P(0.02)]))])
@pytest.mark.parametrize("tags,why", [
    ({"highway": "service"}, "highway='service'"), ({"highway": "unclassified"}, "highway="),
    ({"highway": "track"}, "needs foot=yes"), ({"highway": "cycleway"}, "needs foot=yes"),
    ({"foot": "no"}, "foot=no"), ({"access": "private"}, "access=private"), ({"access": "no"}, "access=no"),
    ({"foot": "private"}, "foot=private"), ({"access": "customers"}, "access=customers"),
    ({"access": "permit"}, "access=permit"), ({"foot": "customers"}, "foot=customers"),
    ({"mtb:scale": "0"}, "mtb:scale"), ({"piste:type": "skitour"}, "piste:type"), ({"piste:type": "downhill"}, "piste:type"),
    ({"motor_vehicle": "yes"}, "motor access"), ({"motorcar": "destination"}, "motor access"),
    ({"motor_vehicle:conditional": "no @ (winter)"}, "motor access"),
])
def test_gate_way_tags(tags, why):
    refused(why, ways={500: way(BRIDGE["coords"], [1, 2, 3], **tags)})
@pytest.mark.parametrize("tags,routes", [
    ({"highway": "track", "foot": "yes"}, {}), ({"highway": "track", "foot": "designated"}, {}),
    ({"highway": "track"}, {500: [("hiking", "")]}), ({"highway": "cycleway", "foot": "designated"}, {}),
    ({"highway": "steps"}, {}), ({"highway": "footway"}, {}), ({"highway": "pedestrian"}, {}),
    ({"motor_vehicle": "no"}, {}), ({"access": "permissive"}, {}), ({"access": "yes", "foot": "permissive"}, {}),
])
def test_gate_way_tags_allow(tags, routes):
    assert build(ways={500: way(BRIDGE["coords"], [1, 2, 3], **tags)}, routes=routes)[0]
def test_mutation_conditional_highway_gate(monkeypatch):
    monkeypatch.setattr(ext, "CONDITIONAL_HW", frozenset({"track", "cycleway", "service"}))
    refused("needs foot=yes", ways={500: way(BRIDGE["coords"], [1, 2, 3], highway="service")})
def test_gate_bike_route_member():
    refused("bicycle/mtb route", routes={500: [("bicycle", "")]})
    refused("bicycle/mtb route", routes={500: [("mtb", "")]})
def test_mutation_bike_route_list(monkeypatch):
    monkeypatch.setattr(ext, "BIKE_ROUTES", frozenset())
    assert build(routes={500: [("bicycle", "")]})[0]
@pytest.mark.parametrize("role", ["approach", "connection", "excursion", "alternative"])
def test_gate_spur_role(role):
    refused("spur-role", routes={500: [("hiking", role)]})
def test_mutation_spur_roles(monkeypatch):
    monkeypatch.setattr(ext, "SPUR_ROLES", frozenset())
    assert build(routes={500: [("hiking", "approach")]})[0]
def test_gate_missing_way():
    refused("missing from the extract", ways={})
def test_gate_way_already_in_an_assembled_trail():
    refused("already in an assembled trail", features=[target(), feature("Other Trail", [[P(0.5), P(0.6)]], [500])])
    refused("already in an assembled trail", features=[target(member_ways=(10, 11, 500))])
def test_gate_must_touch_two_different_pieces():
    spur = way([P(0.01), P(0.012, 0.005), P(0.014, 0.008)], [1, 4, 5])
    refused("do not join two different pieces", ways={500: spur})
def test_mutation_join_tolerance(monkeypatch):
    near = way([P(0.01, 0.0001), P(0.015), P(0.02, 0.0001)], [1, 2, 3])          # ends 11 m off each piece
    refused("do not join", ways={500: near})
    monkeypatch.setattr(ext, "JOIN_M", 15.0)
    assert build(ways={500: near})[0]
def test_gate_fewer_pieces(monkeypatch):
    real = ext._pieces
    calls = []
    def fake(lines):
        calls.append(1)
        return real(lines) if len(calls) == 1 else list(range(len(lines)))
    monkeypatch.setattr(ext, "_pieces", fake)
    refused("does not reduce the pieces")
def test_gate_every_listed_way_is_part_of_the_bridge():
    stray = way([P(0.5), P(0.51)], [90, 91])
    refused("not part of the bridge", entries=[entry(way_ids=[500, 501])], ways={500: BRIDGE, 501: stray})
def test_gate_max_added_mi_default_and_override():
    far_a, far_b = [P(0.0), P(0.01)], [P(0.035), P(0.045)]               # 0.025 deg = about 1.88 km gap
    feats = lambda: [target(lines=(far_a, far_b))]                          # noqa: E731
    long_bridge = way([P(0.01), P(0.02), P(0.035)], [1, 2, 3])
    refused("over max_added_mi 1", ways={500: long_bridge}, features=feats())
    assert build(entries=[entry(max_added_mi=1.5)], ways={500: long_bridge}, features=feats())[0]
def test_mutation_default_cap(monkeypatch):
    far = [target(lines=([P(0.0), P(0.01)], [P(0.035), P(0.045)]))]
    monkeypatch.setattr(ext, "DEFAULT_MAX_ADDED_MI", 2.0)
    assert build(ways={500: way([P(0.01), P(0.02), P(0.035)], [1, 2, 3])}, features=far)[0]
def test_gate_detour_over_twice_the_gap():
    loop = way([P(0.01), P(0.01, 0.006), P(0.02, 0.006), P(0.02)], [1, 2, 3, 4])   # 750 m gap, about 2.1 km path
    refused("over 2x the", entries=[entry(max_added_mi=3)], ways={500: loop})
def test_mutation_detour_factor(monkeypatch):
    loop = way([P(0.01), P(0.01, 0.006), P(0.02, 0.006), P(0.02)], [1, 2, 3, 4])
    monkeypatch.setattr(ext, "GAP_FACTOR", 3.5)
    assert build(entries=[entry(max_added_mi=3)], ways={500: loop})[0]
def test_gate_overlap_with_another_trail():
    twin = feature("Twin Trail", [[P(0.009, 0.00005), P(0.021, 0.00005)]], [77])      # 5.5 m off the bridge
    refused("within 15 m of another assembled trail", features=[target(), twin])
    edge = feature("Crossing Trail", [[P(0.015, -0.01), P(0.015, 0.01)]], [78])       # crosses once: about 4%
    assert build(features=[target(), edge])[0][0]["overlap_share"] < ext.MAX_OVERLAP_SHARE
def test_mutation_overlap_share(monkeypatch):
    twin = feature("Twin Trail", [[P(0.009, 0.00005), P(0.021, 0.00005)]], [77])
    monkeypatch.setattr(ext, "MAX_OVERLAP_SHARE", 1.0)
    assert build(features=[target(), twin])[0]
def test_gate_inside_boundary():
    refused("inside the boundary", boundary=None)
    refused("inside the boundary", boundary=shapely_geometry.box(LON0 - 0.05, LAT0 - 0.05, LON0 + 0.0105, LAT0 + 0.05))
    # 90% inside passes: the boundary stops 0.0009 deg short of the far end (9% of the bridge outside).
    assert build(boundary=shapely_geometry.box(LON0 - 0.05, LAT0 - 0.05, LON0 + 0.0191, LAT0 + 0.05))[0]
def test_mutation_min_inside(monkeypatch):
    monkeypatch.setattr(ext, "MIN_INSIDE", 0.01)
    assert build(boundary=shapely_geometry.box(LON0 - 0.05, LAT0 - 0.05, LON0 + 0.0105, LAT0 + 0.05))[0]
# --------------------------------------------- negative controls (mechanism vet)
def test_negative_le_castor_is_not_listed_and_a_twin_bridge_is_refused():
    # Le Castor (Forillon) is refused by scope: it is not in the registry (test_committed_registry_has_only_the_approved_
    # entry). The vet's "19% within 15 m of Le Ruisseau" came from a harness that projected each trail with its own
    # latitude; on one projection the real bridge (way 1409643920) is about 4% within 15 m of Le Ruisseau, under the
    # 10% overlap gate (m3/decisions.md). This control proves the gate refuses a bridge that does run beside a trail.
    reg = ca_publish.load_registry()
    assert not any(e["name"] == "Le Castor" for a in reg["areas"] for e in a.get("extend_trail", []))
    ruisseau = feature("Le Ruisseau", [[P(0.010, 0.0001), P(0.0119, 0.0001)]], [1400])
    refused("within 15 m of another assembled trail",
            entries=[entry(name="Le Castor", max_added_mi=1.5)],
            features=[target(name="Le Castor"), ruisseau])
def test_negative_lassomption_bare_track():
    refused("needs foot=yes", entries=[entry(name="Sentier de la Rivière L'assomption")],
            ways={500: way(BRIDGE["coords"], [1, 2, 3], highway="track")},
            features=[target(name="Sentier de la Rivière L'assomption")])
def test_negative_poland_lake_ski_tagged():
    ways = {500: way(BRIDGE["coords"], [1, 2, 3], **{"piste:type": "skitour"}),
            501: way([P(0.02), P(0.0201)], [3, 9], foot="yes", bicycle="yes", **{"piste:type": "downhill"})}
    refused("piste:type", entries=[entry(name="Poland Lake Trail", way_ids=[500, 501], max_added_mi=3)], ways=ways,
            features=[target(name="Poland Lake Trail")])
@pytest.mark.parametrize("name,owner", [
    ("Cowichan River Footpath", "North Side Trail"), ("Buller Pass Trail", "South Buller Pass Trail"),
    ("Heart Mountain Trail", "Heart Mountain Horseshoe"),
])
def test_negative_bridge_ways_owned_by_another_trail(name, owner):
    refused("already in an assembled trail", entries=[entry(name=name, max_added_mi=5)],
            ways={500: way(BRIDGE["coords"], [1, 2, 3], foot="designated", bicycle="designated")},
            features=[target(name=name), feature(owner, [BRIDGE["coords"]], [500])])
def test_negative_robitaille_no_way_joins_two_pieces():
    off = way([P(0.01), P(0.01, 0.004)], [1, 6])
    refused("do not join two different pieces", entries=[entry(name="Robitaille Homestead Trail")], ways={500: off},
            features=[target(name="Robitaille Homestead Trail")])
def test_negative_grande_baie_paved_route_verte_cycleway(tmp_path):
    ways = {500: way(BRIDGE["coords"], [1, 2, 3], highway="cycleway", foot="designated", bicycle="designated",
                     surface="asphalt", name="La Vagabonde")}
    refused("bicycle/mtb route", entries=[entry(name="Sentier de la Grande Baie")], ways=ways,
            routes={500: [("bicycle", "")]}, features=[target(name="Sentier de la Grande Baie")])
    # Parc national d'Oka is way-backed in the registry: the key is refused before any run.
    with pytest.raises(ca_publish.CaError, match="relation-backed"):
        ca_publish._check_extend_trail("parc-national-doka-ca-qc", {"way_id": 213216039, "extend_trail": [entry()]})
def test_negative_woodland_walk_loop_variant_and_tracks():
    loop = feature("Woodland Walk Upper Loop", [BRIDGE["coords"]], [500])       # registry-excluded loop variant
    refused("already in an assembled trail", entries=[entry(name="Woodland Walk")],
            features=[target(name="Woodland Walk"), loop])
    refused("needs foot=yes", entries=[entry(name="Woodland Walk")],
            ways={500: way(BRIDGE["coords"], [1, 2, 3], highway="track", motor_vehicle="no")},
            features=[target(name="Woodland Walk")])
def test_negative_lost_lake_approach_member_of_its_own_trail():
    # Whiteshell: way 1109170983 is a role=approach member of the Lost Lake Trail relation. The engine keeps it as a
    # member but leaves it out of the linework, so the bridge would undo an engine decision.
    refused("already in an assembled trail", entries=[entry(name="Lost Lake Trail")],
            features=[target(name="Lost Lake Trail", member_ways=(10, 11, 500))])
    refused("spur-role", entries=[entry(name="Lost Lake Trail")], routes={500: [("hiking", "approach")]},
            features=[target(name="Lost Lake Trail")])
# --------------------------------------------------------------- CLI / wiring
def _cli(tmp_path, extend, boundary=True, features=None):
    reg = tmp_path / "reg.json"
    area = {"id": "x-ca-nl", "name": "X", **({"extend_trail": extend} if extend is not None else {})}
    reg.write_text(json.dumps({"areas": [area]}))
    trails = tmp_path / "x.trails.geojson"
    doc = {"type": "FeatureCollection", "features": features or [target()]}
    trails.write_text(json.dumps(doc))
    if boundary:
        (tmp_path / "x.exact-area.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {}, "geometry": shapely_geometry.mapping(BOX)}]}))
    osm = tmp_path / "x.osm"
    nodes = "".join(f'<node id="{i}" lat="{c[1]}" lon="{c[0]}"/>' for i, c in zip(BRIDGE["nodes"], BRIDGE["coords"]))
    osm.write_text(f"<?xml version='1.0' encoding='UTF-8'?><osm version='0.6'>{nodes}"
                   "<way id='500'><nd ref='1'/><nd ref='2'/><nd ref='3'/><tag k='highway' v='path'/></way>"
                   "<relation id='9'><member type='way' ref='500' role=''/><tag k='type' v='route'/>"
                   "<tag k='route' v='hiking'/></relation></osm>")
    report = tmp_path / "r.json"
    run = subprocess.run([sys.executable, str(Path(ext.__file__)), "--registry", str(reg), "--area-id", "x-ca-nl",
                          "--pbf", str(osm), "--trails", str(trails), "--report", str(report)],
                         capture_output=True, text=True)
    return run, trails, report, json.dumps(doc)
def test_cli_extends_and_reports(tmp_path):
    run, trails, report, _ = _cli(tmp_path, [entry()])
    assert run.returncode == 0, run.stderr
    assert json.loads(report.read_text())["extended"][0]["pieces_after"] == 1
    assert json.loads(trails.read_text())["features"][0]["properties"]["member_ways"] == [10, 11, 500]
def test_cli_fail_closed_leaves_trails_untouched(tmp_path):
    for sub in ("name", "nb", "nk"):
        (tmp_path / sub).mkdir()
    run, trails, report, before = _cli(tmp_path / "name", [entry(name="Missing Path")])
    assert run.returncode == 2 and "SAFETY BLOCK" in run.stderr
    assert trails.read_text() == before and not report.exists()
    run, trails, _, before = _cli(tmp_path / "nb", [entry()], boundary=False)
    assert run.returncode == 2 and "inside the boundary" in run.stderr and trails.read_text() == before
    run, _, _, _ = _cli(tmp_path / "nk", None)
    assert run.returncode == 2 and "no extend_trail" in run.stderr
SCRIPT = Path(ca_publish.__file__).parent / "ca-run-area.sh"
def _run_area(tmp_path, entry_over, relation="7"):
    area_id = "x-ca-nl"
    for d in ("trailforge/golden", "trailforge/extract", "trailforge/data/aoi"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "trailforge/extract/aoi.sh").write_text("#!/bin/bash\nexit 0\n")
    (tmp_path / f"trailforge/data/aoi/{area_id}.removed.geojson").write_text("{}")
    (tmp_path / "trailforge/golden/ca-areas.json").write_text(json.dumps({"areas": [{"id": area_id, **entry_over}]}))
    work = tmp_path / "w" / area_id
    work.mkdir(parents=True)
    (work / "area.json").write_text(json.dumps({"id": area_id, "status": "ok", "cross_check": "registry-relation"}))
    (work / "index.json").write_text("[]")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "argv.log"
    (bin_dir / "python3").write_text(f'#!/bin/bash\nprintf \'%s\\n\' "$*" >> "{log}"\nexit 0\n')
    (bin_dir / "python3").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "AREA_ID": area_id, "AREA_NAME": "X",
           "BBOX": "-53,47,-52,48", "W": str(tmp_path / "w"), "RELATION_ID": relation, "WAY_ID": ""}
    run = subprocess.run(["bash", str(SCRIPT)], env=env, cwd=tmp_path, capture_output=True, text=True)
    return run, (log.read_text().splitlines() if log.exists() else [])
def test_run_area_step_runs_only_when_listed(tmp_path):
    _, lines = _run_area(tmp_path / "plain", {})
    assert not any("ca_extend_trail.py" in x for x in lines)
    _, lines = _run_area(tmp_path / "listed", {"extend_trail": [entry()]})
    step = next(i for i, x in enumerate(lines) if "ca_extend_trail.py" in x)
    assert "--area-id x-ca-nl" in lines[step] and "--report w/x-ca-nl/ca-extend-trail.json" in lines[step].replace(
        str(tmp_path / "listed") + "/", "")
    assert step > next(i for i, x in enumerate(lines) if "assemble/assemble.py" in x)
    assert step < next(i for i, x in enumerate(lines) if "ca_trail_filter.py" in x)
def test_run_area_refuses_empty_or_way_backed(tmp_path):
    run, lines = _run_area(tmp_path / "empty", {"extend_trail": []})
    assert run.returncode == 2 and "extend_trail must be a non-empty list" in run.stderr
    run, lines = _run_area(tmp_path / "way", {"extend_trail": [entry()]}, relation="")
    assert run.returncode == 2 and not any("ca_extend_trail.py" in x for x in lines)
def test_canada_only_no_shared_engine_or_other_lane_uses_it():
    root = Path(__file__).resolve().parents[1]
    users = sorted(str(p.relative_to(root)) for d in ("scripts", "trailforge", ".github")
                   for p in (root / d).rglob("*") if p.is_file() and p.suffix in (".py", ".sh", ".yml")
                   and "test_" not in p.name and "ca_extend_trail" in p.read_text(errors="ignore"))
    assert users == ["scripts/ca-run-area.sh", "scripts/ca_publish.py"]
# ------------------------------------------------ container_from_routes extra_way_ids
AREAS = ca_publish._areas_module()
RULES = ca_publish._ca_rules()
CFG = {"anchor_name": "Coast Trail", "way_names": ["Alpha Path", "Beta Path"], "max_span_deg": 0.5,
       "source": "https://example.ca/paths", "reason": "each path is its own listed hike"}
def _anchor(extra_tags=None, role="", extra_highway="path", extra_member=True):
    nodes = {1: P(0.0), 2: P(0.01), 3: P(0.03), 4: P(0.04), 5: P(0.01), 6: P(0.02), 7: P(0.03)}
    ways = {10: {"tags": {"highway": "path", "name": "Alpha Path"}, "nodes": [1, 2]},
            11: {"tags": {"highway": "path", "name": "Beta Path"}, "nodes": [3, 4]},
            12: {"tags": {"highway": extra_highway, **(extra_tags or {})}, "nodes": [5, 6, 7]}}
    members = [("w", 10, ""), ("w", 11, "")] + ([("w", 12, role)] if extra_member else [])
    relations = {3001: {"tags": {"type": "route", "route": "hiking", "name": "Coast Trail"}, "members": members}}
    return relations, ways, nodes
def _container(extra=(), **kw):
    relations, ways, nodes = _anchor(**kw)
    return AREAS.ca_route_container(relations, ways, nodes, 3001, CFG["way_names"], "Coast Trail Container", 0.5,
                                    list(extra))
def test_container_without_extra_is_unchanged():
    relations, ways, nodes = _anchor()
    legacy, _ = AREAS.ca_route_container(relations, ways, nodes, 3001, CFG["way_names"], "Coast Trail Container", 0.5)
    empty, _ = _container(())
    assert legacy["route_cluster"] == empty["route_cluster"] and legacy["geom"].equals_exact(empty["geom"], 0)
    assert "extra_way_ids" not in legacy["route_cluster"] and legacy["route_cluster"]["route_way_ids"] == [10, 11]
def test_container_extra_way_joins_the_container():
    area, failure = _container([12])
    assert failure is None and area["route_cluster"]["route_way_ids"] == [10, 11, 12]
    assert area["route_cluster"]["extra_way_ids"] == [12]
    assert area["geom"].contains(shapely_geometry.Point(P(0.02)))
    legacy, _ = _container(())
    assert not legacy["geom"].contains(shapely_geometry.Point(P(0.02)))
@pytest.mark.parametrize("kw,why", [
    ({"extra_member": False}, "not a main-role"), ({"role": "approach"}, "not a main-role"),
    ({"role": "excursion"}, "not a main-role"), ({"extra_highway": "track"}, "not a path/footway/steps"),
    ({"extra_highway": "cycleway"}, "not a path/footway/steps"), ({"extra_tags": {"name": "Gamma Path"}}, "carries a name"),
])
def test_container_extra_way_gates(kw, why):
    area, failure = _container([12], **kw)
    assert area is None and why in failure
def test_container_extra_way_gates_missing_way_nodes_and_repeat():
    assert "not a main-role" in _container([13])[1]
    relations, ways, nodes = _anchor()
    del nodes[6]
    assert "missing nodes" in AREAS.ca_route_container(relations, ways, nodes, 3001, CFG["way_names"], "X", 0.5, [12])[1]
    assert "repeats" in _container([12, 12])[1]
def test_mutation_container_extra_highways(monkeypatch):
    monkeypatch.setattr(AREAS, "CA_ROUTE_CONTAINER_EXTRA_HIGHWAYS", frozenset({"path", "track"}))
    assert _container([12], extra_highway="track")[1] is None
@pytest.mark.parametrize("bad", [[], [0], [True], [12, 12], list(range(1, 7)), "12", [1.5], None])
def test_container_validator_rejects_bad_extra(bad):
    with pytest.raises(ValueError, match="extra_way_ids"):
        RULES.validate_container_from_routes({**CFG, "extra_way_ids": bad})
def test_container_validator_accepts_extra_and_still_refuses_unknown_keys():
    assert RULES.validate_container_from_routes({**CFG, "extra_way_ids": [12]})
    assert RULES.validate_container_from_routes(dict(CFG))
    with pytest.raises(ValueError):
        RULES.validate_container_from_routes({**CFG, "extra": 1})
    with pytest.raises(ValueError):
        RULES.validate_container_from_routes({k: v for k, v in CFG.items() if k != "source"})
def test_mutation_container_extra_cap(monkeypatch):
    monkeypatch.setattr(RULES, "CONTAINER_EXTRA_WAY_CAP", 10)
    assert RULES.validate_container_from_routes({**CFG, "extra_way_ids": list(range(1, 7))})
