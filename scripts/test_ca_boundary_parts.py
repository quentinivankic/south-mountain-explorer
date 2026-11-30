#!/usr/bin/env python3
"""Tests for the Canada boundary_parts opt-in (scripts/ca_boundary_parts.py, the registry validator and the
check-boundary-unique branch in ca_publish.py). One valid fixture, then one mutation per gate that breaks exactly
that gate with the refusal asserted (negative controls fail closed), and controls showing the unflagged behavior
is unchanged."""
import argparse
import copy
import json
import shutil
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ca_boundary_parts as bp  # noqa: E402
import ca_publish as ca  # noqa: E402
from test_ca_publish import _entry, _registry  # noqa: E402
ROOT = Path(__file__).resolve().parent.parent
needs_osmium = pytest.mark.skipif(shutil.which("osmium") is None, reason="osmium CLI not installed")
NAME = "Area 0"
OWN = 2000
PART = 2001
OWN_BOX = (-62.90, 45.00, -62.80, 45.10)            # about 7.9 x 11.1 km
NEAR_BOX = (-62.7985, 45.02, -62.7935, 45.03)       # about 118 m east of OWN_BOX, 0.2% of it
FAR_BOX = (-62.790, 45.02, -62.785, 45.03)          # about 787 m east
OVERLAP_BOX = (-62.805, 45.02, -62.795, 45.03)      # half of it inside OWN_BOX
BIG_BOX = (-62.799, 45.00, -62.699, 45.10)          # same size as OWN_BOX, 87 m east
PARTS = {"way_ids": [PART], "reason": "OSM maps the park as its own way plus one detached same-name way."}
def _ring(way_id, box, tags, closed=True):
    w, s, e, n = box
    base = way_id * 10
    pts = [(w, s), (e, s), (e, n), (w, n)]
    nodes = "".join(f'<node id="{base + i}" lat="{la}" lon="{lo}"/>' for i, (lo, la) in enumerate(pts))
    refs = [base + i for i in range(4)] + ([base] if closed else [])
    nds = "".join(f'<nd ref="{r}"/>' for r in refs)
    tag_xml = "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items() if v is not None)
    return nodes, f'<way id="{way_id}">{nds}{tag_xml}</way>'
def _pbf(tmp_path, ways):
    """ways: [(id, box, tags, closed)] -> an .osm file path."""
    nodes, bodies = "", ""
    for way_id, box, tags, closed in ways:
        n, b = _ring(way_id, box, tags, closed)
        nodes, bodies = nodes + n, bodies + b
    path = tmp_path / "aoi.osm"
    path.write_text(f'<?xml version="1.0"?><osm version="0.6">{nodes}{bodies}</osm>', encoding="utf-8")
    return path
def _tags(**kw):
    return {"leisure": "nature_reserve", "name": NAME, **kw}
def _entry_way(parts=PARTS, **kw):
    e = _entry(0, boundary_parts=copy.deepcopy(parts), **kw)
    del e["relation_id"]
    e["way_id"] = OWN
    return e
def _run(tmp_path, ways, entry=None):
    """check-boundary-unique end to end against a synthetic AOI; returns stdout via capsys-free print capture."""
    entry = entry or _entry_way()
    reg = _registry(tmp_path, [entry])
    args = argparse.Namespace(registry=reg, area_id=entry["id"], pbf=_pbf(tmp_path, ways))
    return ca.check_boundary_unique_cmd(args)
def _good(**part_tags):
    return [(OWN, OWN_BOX, _tags(operator="Parks Org"), True), (PART, NEAR_BOX, _tags(**part_tags), True)]
def _gates(tmp_path, ways, entry=None, matches=None):
    """Geometry gates only (matches given explicitly so a gate can be isolated from set equality)."""
    entry = entry or _entry_way()
    return bp.check_parts(_pbf(tmp_path, ways), entry, matches if matches is not None else [("way", w[0]) for w in ways])
# ------------------------------------------------------------ valid fixture --
@needs_osmium
def test_valid_fixture_passes_and_prints_the_part_evidence(tmp_path, capsys):
    assert _run(tmp_path, _good(operator="Parks Org")) == 0
    out = capsys.readouterr().out
    assert "plus 1 listed same-name part(s)" in out and '"way_id": 2001' in out and '"distance_m"' in out
def test_valid_fixture_report_numbers(tmp_path):
    report = _gates(tmp_path, _good())
    assert len(report) == 1 and report[0]["way_id"] == PART
    assert 100 < report[0]["distance_m"] < 140 and report[0]["overlap"] == 0 and report[0]["share_of_own"] < 0.01
# ------------------------------------------------ gate 0: opt-in shape, loader --
def test_validate_accepts_the_shape():
    assert bp.validate_boundary_parts(PARTS, OWN) == PARTS
@pytest.mark.parametrize("bad", [
    None, [], "yes", True, {}, {"reason": "x"}, {"way_ids": [1]}, {"way_ids": [1], "reason": ""},
    {"way_ids": [1], "reason": "  "}, {"way_ids": [1], "reason": " padded "}, {"way_ids": [1], "reason": 3},
    {"way_ids": [1], "reason": "x", "extra": 1}, {"way_ids": [], "reason": "x"}, {"way_ids": "1", "reason": "x"},
    {"way_ids": [1, 1], "reason": "x"}, {"way_ids": [0], "reason": "x"}, {"way_ids": [-3], "reason": "x"},
    {"way_ids": [True], "reason": "x"}, {"way_ids": ["1"], "reason": "x"}, {"way_ids": [1.5], "reason": "x"},
    {"way_ids": [1, 2, 3, 4, 5, 6], "reason": "x"}, {"way_ids": [OWN], "reason": "x"},
])
def test_validate_mutation_every_bad_shape_is_refused(bad):
    with pytest.raises(bp.CaPartsError):
        bp.validate_boundary_parts(bad, OWN)
def test_registry_accepts_a_way_backed_entry(tmp_path):
    assert ca.load_registry(_registry(tmp_path, [_entry_way()]))
@pytest.mark.parametrize("bad", [True, {}, {"way_ids": [OWN], "reason": "x"}, {"way_ids": [1], "reason": "x", "extra": 1}])
def test_registry_mutation_bad_value_is_refused(tmp_path, bad):
    with pytest.raises(ca.CaError, match="boundary_parts"):
        ca.load_registry(_registry(tmp_path, [_entry_way(parts=bad)]))
def test_registry_mutation_relation_backed_entry_is_refused(tmp_path):
    with pytest.raises(ca.CaError, match="way-backed"):
        ca.load_registry(_registry(tmp_path, [_entry(0, boundary_parts=copy.deepcopy(PARTS))]))
@pytest.mark.parametrize("other", [{"boundary_by_id": True}, {"dedupe_ring_way": True},
                                   {"keep_park_boundary": True},
                                   {"park_boundary": {"reason": "own park polygon"}}])
def test_registry_mutation_exclusive_with_the_other_boundary_opt_ins(tmp_path, other):
    with pytest.raises(ca.CaError, match="boundary_parts|way-backed|relation-backed|mutually"):
        ca.load_registry(_registry(tmp_path, [_entry_way(**other)]))
def test_registry_mutation_route_container_excludes_boundary_parts():
    assert "boundary_parts" in ca.CONTAINER_EXCLUSIVE
# ------------------------------------------- gate 1: same-name set equality --
@needs_osmium
def test_set_equality_mutation_a_new_same_name_polygon_fails_closed(tmp_path):
    third = (-62.70, 45.00, -62.69, 45.01)
    with pytest.raises(ca.CaError, match="exactly way 2000 plus"):
        _run(tmp_path, _good() + [(2002, third, _tags(), True)])
@needs_osmium
def test_set_equality_mutation_a_listed_part_missing_from_the_aoi_fails_closed(tmp_path):
    with pytest.raises(ca.CaError, match="exactly way 2000 plus"):
        _run(tmp_path, _good()[:1])
@needs_osmium
def test_set_equality_mutation_a_listed_part_that_is_not_a_same_name_boundary_fails_closed(tmp_path):
    with pytest.raises(ca.CaError, match="exactly way 2000 plus"):
        _run(tmp_path, [(OWN, OWN_BOX, _tags(), True), (PART, NEAR_BOX, _tags(name="Other Park"), True)])
@needs_osmium
def test_set_equality_mutation_an_unlisted_part_instead_of_the_listed_one_fails_closed(tmp_path):
    with pytest.raises(ca.CaError, match="exactly way 2000 plus"):
        _run(tmp_path, [(OWN, OWN_BOX, _tags(), True), (2005, NEAR_BOX, _tags(), True)])
@needs_osmium
def test_set_equality_mutation_a_containing_name_boundary_fails_closed(tmp_path):
    # way-backed matching is a contains match (assemble --only-area), so "Area 0 Annex" collides too
    with pytest.raises(ca.CaError, match="exactly way 2000 plus"):
        _run(tmp_path, _good() + [(2003, (-62.70, 45.00, -62.69, 45.01), _tags(name="Area 0 Annex"), True)])
# ------------------------------------------ gate 2: ring, exact name, class --
def test_ring_mutation_an_open_way_is_refused(tmp_path):
    ways = [(OWN, OWN_BOX, _tags(), True), (PART, NEAR_BOX, _tags(), False)]
    with pytest.raises(bp.CaPartsError, match="not a closed ring"):
        _gates(tmp_path, ways)
def test_ring_mutation_an_open_own_way_is_refused(tmp_path):
    ways = [(OWN, OWN_BOX, _tags(), False), (PART, NEAR_BOX, _tags(), True)]
    with pytest.raises(bp.CaPartsError, match="not a closed ring"):
        _gates(tmp_path, ways)
@pytest.mark.parametrize("name", ["AREA 0", "Area 0 ", "Area 00", "Area"])
def test_exact_name_mutation_a_near_miss_name_is_refused(tmp_path, name):
    ways = [(OWN, OWN_BOX, _tags(), True), (PART, NEAR_BOX, _tags(name=name), True)]
    with pytest.raises(bp.CaPartsError, match="not exactly"):
        _gates(tmp_path, ways)
def test_exact_name_control_unicode_normalisation_is_equal(tmp_path):
    entry = _entry_way()
    entry["name"] = "Café Park"
    ways = [(OWN, OWN_BOX, _tags(name="Cafe\u0301 Park"), True), (PART, NEAR_BOX, _tags(name="Caf\u00e9 Park"), True)]
    assert bp.check_parts(_pbf(tmp_path, ways), entry, [("way", OWN), ("way", PART)])
@pytest.mark.parametrize("tags", [{"name": NAME}, {"name": NAME, "landuse": "forest"}, {"name": NAME, "boundary": "administrative"},
                                  {"name": NAME, "leisure": "playground"}])
def test_park_class_mutation_a_part_without_a_park_class_tag_is_refused(tmp_path, tags):
    ways = [(OWN, OWN_BOX, _tags(), True), (PART, NEAR_BOX, tags, True)]
    with pytest.raises(bp.CaPartsError, match="no park-class tag"):
        _gates(tmp_path, ways)
@pytest.mark.parametrize("tags", [{"boundary": "national_park"}, {"boundary": "protected_area"}, {"leisure": "park"},
                                  {"protect_class": "2"}])
def test_park_class_control_every_engine_park_class_is_accepted(tmp_path, tags):
    ways = [(OWN, OWN_BOX, _tags(), True), (PART, NEAR_BOX, {"name": NAME, **tags}, True)]
    assert _gates(tmp_path, ways)
def test_ring_mutation_a_self_intersecting_part_is_refused(tmp_path):
    nodes = "".join(f'<node id="{i}" lat="{la}" lon="{lo}"/>' for i, (lo, la) in
                    enumerate([(-62.7985, 45.02), (-62.7935, 45.03), (-62.7935, 45.02), (-62.7985, 45.03)], start=90))
    own_nodes, own = _ring(OWN, OWN_BOX, _tags(), True)
    bow = ('<way id="2001"><nd ref="90"/><nd ref="91"/><nd ref="92"/><nd ref="93"/><nd ref="90"/>'
           f'<tag k="leisure" v="nature_reserve"/><tag k="name" v="{NAME}"/></way>')
    path = tmp_path / "aoi.osm"
    path.write_text(f'<?xml version="1.0"?><osm version="0.6">{own_nodes}{nodes}{own}{bow}</osm>', encoding="utf-8")
    with pytest.raises(bp.CaPartsError, match="not a valid polygon"):
        bp.check_parts(path, _entry_way(), [("way", OWN), ("way", PART)])
def test_missing_way_mutation_a_listed_way_absent_from_the_extract_is_refused(tmp_path):
    with pytest.raises(bp.CaPartsError, match="not in the AOI extract"):
        _gates(tmp_path, [(OWN, OWN_BOX, _tags(), True)], matches=[("way", OWN), ("way", PART)])
# ---------------------------------------------------------- gate 3: overlap --
def test_overlap_mutation_a_part_overlapping_the_area_is_refused(tmp_path):
    ways = [(OWN, OWN_BOX, _tags(), True), (PART, OVERLAP_BOX, _tags(), True)]
    with pytest.raises(bp.CaPartsError, match="overlaps"):
        _gates(tmp_path, ways)
def test_overlap_control_a_part_inside_the_one_percent_limit_passes(tmp_path):
    # 0.4% of the part (0.00002 of 0.005 degrees wide) lies inside the area
    box = (-62.80002, 45.02, -62.79502, 45.03)
    report = _gates(tmp_path, [(OWN, OWN_BOX, _tags(), True), (PART, box, _tags(), True)])
    assert 0 < report[0]["overlap"] <= 0.01
def test_overlap_boundary_just_over_one_percent_is_refused(tmp_path):
    box = (-62.80006, 45.02, -62.79506, 45.03)           # 1.2% inside
    with pytest.raises(bp.CaPartsError, match="overlaps"):
        _gates(tmp_path, [(OWN, OWN_BOX, _tags(), True), (PART, box, _tags(), True)])
# ------------------------------------------------------- gate 4: part share --
def test_share_mutation_a_part_as_big_as_the_area_is_refused(tmp_path):
    ways = [(OWN, OWN_BOX, _tags(), True), (PART, BIG_BOX, _tags(), True)]
    with pytest.raises(bp.CaPartsError, match="not a detached part"):
        _gates(tmp_path, ways)
def test_share_mutation_just_over_half_is_refused_and_just_under_passes(tmp_path):
    over = (-62.799, 45.00, -62.7435, 45.10)             # 55.5% of the own width, same height
    under = (-62.799, 45.00, -62.7545, 45.10)            # 44.5%
    with pytest.raises(bp.CaPartsError, match="not a detached part"):
        _gates(tmp_path, [(OWN, OWN_BOX, _tags(), True), (PART, over, _tags(), True)])
    assert _gates(tmp_path, [(OWN, OWN_BOX, _tags(), True), (PART, under, _tags(), True)])
# ----------------------------------------------------------- gate 5: distance --
def test_distance_mutation_a_part_beyond_500_m_is_refused(tmp_path):
    ways = [(OWN, OWN_BOX, _tags(), True), (PART, FAR_BOX, _tags(), True)]
    with pytest.raises(bp.CaPartsError, match="m from the area's own polygon"):
        _gates(tmp_path, ways)
def test_distance_boundary_just_inside_500_m_passes(tmp_path):
    box = (-62.79365, 45.02, -62.78865, 45.03)           # about 480 m east of the own polygon
    report = _gates(tmp_path, [(OWN, OWN_BOX, _tags(), True), (PART, box, _tags(), True)])
    assert 450 < report[0]["distance_m"] <= 500
def test_distance_boundary_just_outside_500_m_is_refused(tmp_path):
    box = (-62.79355, 45.02, -62.78855, 45.03)           # about 540 m
    with pytest.raises(bp.CaPartsError, match="m from the area's own polygon"):
        _gates(tmp_path, [(OWN, OWN_BOX, _tags(), True), (PART, box, _tags(), True)])
def test_distance_gate_has_no_waiver_key():
    assert bp.MAX_DISTANCE_M == 500.0 and bp.PARTS_KEYS == {"way_ids", "reason"}
# ----------------------------------------------------------- gate 6: operator --
def test_operator_mutation_different_operators_are_refused(tmp_path):
    ways = [(OWN, OWN_BOX, _tags(operator="Org A"), True), (PART, NEAR_BOX, _tags(operator="Org B"), True)]
    with pytest.raises(bp.CaPartsError, match="operator"):
        _gates(tmp_path, ways)
@pytest.mark.parametrize("own_op,part_op", [("Org A", "Org A"), ("Org A", None), (None, "Org B"), (None, None)])
def test_operator_control_equal_or_one_sided_operators_pass(tmp_path, own_op, part_op):
    ways = [(OWN, OWN_BOX, _tags(operator=own_op), True), (PART, NEAR_BOX, _tags(operator=part_op), True)]
    assert _gates(tmp_path, ways)
# ------------------------------------------------------- several parts / limits --
def test_two_parts_each_gated_and_one_bad_part_fails_the_entry(tmp_path):
    entry = _entry_way(parts={"way_ids": [PART, 2002], "reason": "two detached parts"})
    near2 = (-62.7985, 45.05, -62.7935, 45.06)
    ok = [(OWN, OWN_BOX, _tags(), True), (PART, NEAR_BOX, _tags(), True), (2002, near2, _tags(), True)]
    assert len(_gates(tmp_path, ok, entry)) == 2
    bad = [(OWN, OWN_BOX, _tags(), True), (PART, NEAR_BOX, _tags(), True), (2002, FAR_BOX, _tags(), True)]
    with pytest.raises(bp.CaPartsError, match="2002"):
        _gates(tmp_path, bad, entry)
# ----------------------------------------------------- controls: no key = unchanged --
@needs_osmium
def test_control_without_the_key_two_same_name_ways_still_hold_as_name_collision(tmp_path):
    entry = _entry(0)
    del entry["relation_id"]
    entry["way_id"] = OWN
    with pytest.raises(ca.CaError, match="hold it as name-collision"):
        _run(tmp_path, _good(), entry)
@needs_osmium
def test_control_without_the_key_one_same_name_way_is_unique(tmp_path, capsys):
    entry = _entry(0)
    del entry["relation_id"]
    entry["way_id"] = OWN
    assert _run(tmp_path, _good()[:1], entry) == 0
    assert "unique boundary way 2000" in capsys.readouterr().out
@needs_osmium
def test_control_the_key_does_not_relax_a_relation_name_collision(tmp_path):
    # the key lists a way, but a same-name boundary relation in the AOI is not in the allowed set
    body = _pbf(tmp_path, _good())
    text = body.read_text(encoding="utf-8").replace(
        "</osm>", f'<relation id="900"><member type="way" ref="{PART}" role="outer"/><tag k="type" v="multipolygon"/>'
        f'<tag k="leisure" v="nature_reserve"/><tag k="name" v="{NAME}"/></relation></osm>')
    body.write_text(text, encoding="utf-8")
    entry = _entry_way()
    reg = _registry(tmp_path, [entry])
    with pytest.raises(ca.CaError, match="exactly way 2000 plus"):
        ca.check_boundary_unique_cmd(argparse.Namespace(registry=reg, area_id=entry["id"], pbf=body))
# ------------------------------------------------------- committed registry --
REGISTRY = ROOT / "trailforge/golden/ca-areas.json"
SHIPPED = {"capilano-river-regional-park-ca-bc": 391310861,
           "sntsk-il-nt-n-black-mountain-regional-park-ca-bc": 1552132097,
           "8-peaks-recreation-reserve-w1029506959-ca-bc": 1029506958,
           "seal-bay-regional-nature-park-ca-bc": 1497203137,
           "backus-woods-ca-on": 1387399048}
def test_committed_registry_only_the_five_curated_entries_carry_the_key_and_they_are_live():
    reg = ca.load_registry(REGISTRY)
    keyed = {a["id"]: a for a in reg["areas"] if "boundary_parts" in a}
    assert set(keyed) == set(SHIPPED)
    for aid, part in SHIPPED.items():
        assert keyed[aid]["boundary_parts"]["way_ids"] == [part] and keyed[aid]["hold"] is None
        assert len(keyed[aid]["boundary_parts"]["reason"]) > 80
def test_committed_registry_assiniboine_and_green_timbers_stay_held_without_the_key():
    by_id = ca.load_registry(REGISTRY)["by_id"]
    for aid in ("assiniboine-corridor-wildlife-management-area-ca-mb", "green-timbers-urban-forest-ca-bc"):
        assert by_id[aid]["hold"] == "name-collision" and "boundary_parts" not in by_id[aid]
def test_committed_registry_8_peaks_excludes_the_route_and_the_traverse_with_reasons():
    entry = ca.load_registry(REGISTRY)["by_id"]["8-peaks-recreation-reserve-w1029506959-ca-bc"]
    ex = {e["name"]: e["reason"] for e in entry["exclude_trails"]}
    assert set(ex) == {"Cerulean Lake Route", "Tenquille-Owl Lakes Traverse"}
    assert all(len(r) > 60 for r in ex.values())
