#!/usr/bin/env python3
"""Tests for the Canada join_unnamed opt-in (scripts/ca_join_unnamed.py, the registry validator in ca_publish.py,
the conditional step in ca-run-area.sh). Every gate has its own test plus mutation tests: one valid fixture, one
change that breaks exactly that gate, and the refusal (with the gate number) asserted."""
import copy
import json
import math
import subprocess
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ca_join_unnamed as ju  # noqa: E402
import ca_publish as ca  # noqa: E402
from test_ca_publish import _entry, _registry  # noqa: E402
shapely_geometry = pytest.importorskip("shapely.geometry")
ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "scripts/ca-run-area.sh").read_text()
SOURCE = "https://parks.canada.ca/pn-np/sk/princealbert/activ/experiences/randonee-hiking/etat-sentiers-trail-conditions"
BOX = shapely_geometry.box(-107.0, 53.0, -106.0, 54.0)
LON, LAT0 = -106.5, 53.5
M_LAT = 1 / 110574.0
M_LON = 1 / (111320.0 * math.cos(math.radians(LAT0)))
def pt(north_m, east_m=0.0):
    return (LON + east_m * M_LON, LAT0 + north_m * M_LAT)
def seg(a, b, east=0.0):
    """A north-south line from a to b metres north of LAT0 (GeoJSON [lon, lat] lists)."""
    return [list(pt(a, east)), list(pt(b, east))]
def way(wid, coords, **tags):
    tags = {"highway": "path", **tags}
    return wid, {"tags": tags, "nodes": list(range(len(coords))), "coords": [tuple(c) for c in coords]}
def trail(name="Test Trail", ways=(1, 2), gap=20.0, extra_parts=None, **props):
    parts = [seg(0, 500), seg(500 + gap, 1000 + gap)] + (extra_parts or [])
    return {"type": "Feature",
            "properties": {"name": name, "kind": "trail", "member_ways": list(ways), "length_mi": 0.62, "ckey": "t", **props},
            "geometry": {"type": "MultiLineString", "coordinates": parts}}
def other(name="Other Trail"):
    return {"type": "Feature", "properties": {"name": name, "kind": "trail", "member_ways": [99], "length_mi": 0.3},
            "geometry": {"type": "MultiLineString", "coordinates": [seg(5000, 5500)]}}
def entry(**over):
    base = {"trail": "Test Trail", "way_ids": [101], "source": SOURCE,
            "reason": "OSM way 101 (unnamed path) joins the two pieces of Test Trail across a 20 m gap."}
    base.update(over)
    return base
def link(wid=101, a=500, b=520, **tags):
    return way(wid, [pt(a), pt(b)], **tags)
def run(entries=None, features=None, ways=None, boundary=BOX, others=(), **kw):
    ways = dict([link()]) if ways is None else ways
    return ju.build(entries or [entry()], features if features is not None else [trail(), other()], ways, boundary,
                    list(others), "Test Park")
def refused(gate, match="", **kw):
    with pytest.raises(ju.JoinError, match=f"gate {gate} .*{match}") as info:
        run(**kw)
    assert info.value.gate == gate
# ------------------------------------------------------------ happy path --
def test_valid_fixture_joins_and_reports():
    features, evidence = run()
    t = features[0]
    assert t["properties"]["member_ways"] == [1, 2, 101] and t["properties"]["join_unnamed_ways"] == [101]
    assert len(t["geometry"]["coordinates"]) == 3 and t["properties"]["ckey"] == "t"
    ev = evidence[0]
    assert (ev["pieces_before"], ev["pieces_after"]) == (2, 1) and ev["added_m"] == pytest.approx(20, abs=1)
    assert ev["gap_m"] == pytest.approx(20, abs=1) and ev["inside_share"] == 1.0
def test_inputs_are_not_mutated_and_other_trails_are_byte_identical():
    before = [trail(), other()]
    snap = copy.deepcopy(before)
    features, _ = run(features=before)
    assert before == snap and features[1] == snap[1] and features[0] != snap[0]
def test_way_named_exactly_like_the_trail_is_allowed():
    run(ways=dict([link(name="Test Trail")]))
def test_two_pieces_joined_by_a_chain_of_two_ways():
    feats = [trail(gap=40.0)]
    ways = dict([link(101, 500, 520), link(102, 520, 540)])
    features, ev = run([entry(way_ids=[101, 102], reason="OSM ways 101 and 102 chain across the 40 m gap.")], feats, ways)
    assert ev[0]["pieces_after"] == 1 and features[0]["properties"]["member_ways"] == [1, 2, 101, 102]
def test_three_pieces_two_bridges():
    feats = [trail(gap=20.0, extra_parts=[seg(1060, 1500)])]
    ways = dict([link(101, 500, 520), link(102, 1020, 1060)])
    _, ev = run([entry(way_ids=[101, 102], reason="OSM ways 101 and 102 close two gaps.")], feats, ways)
    assert (ev[0]["pieces_before"], ev[0]["pieces_after"]) == (3, 1)
# ---------------------------------------------------- gate 1: trail, pieces --
def test_gate1_no_assembled_trail_of_that_name():
    refused(1, "stale entry", features=[other()])
def test_gate1_two_assembled_trails_with_that_name():
    refused(1, "ambiguous", features=[trail(), trail(ways=(5, 6)), other()])
def test_gate1_name_must_match_exactly():
    refused(1, "stale", entries=[entry(trail="test trail")])
def test_gate1_trail_that_is_one_piece_already():
    one = trail()
    one["geometry"]["coordinates"] = [seg(0, 500), seg(500, 1000)]
    refused(1, "one piece already", features=[one])
def test_gate1_a_spur_touching_one_piece_is_refused():
    spur = dict([way(101, [pt(500), pt(500, 300)])])          # leaves the end of piece A, goes nowhere
    refused(1, "not needed", ways=spur)
def test_gate1_a_way_attached_to_nothing_is_refused():
    refused(1, "not needed", ways=dict([way(101, [pt(600, 200), pt(650, 200)])]))
def test_gate1_a_redundant_second_way_is_refused():
    both = dict([link(101), link(102, 500, 520)])
    refused(1, "not needed", entries=[entry(way_ids=[101, 102], reason="ways 101 and 102 both bridge the gap")], ways=both)
def test_gate1_a_way_with_a_free_end_is_refused():
    long_way = dict([way(101, [pt(500), pt(1100)])])         # runs through piece B and past its end
    refused(1, "free end", ways=long_way)
def test_gate1_a_loop_on_one_piece_next_to_a_real_bridge_is_refused():
    loop = way(102, [pt(100), pt(100, 40), pt(120, 40), pt(120)])
    ways = dict([link(101), loop])
    refused(1, "not needed", entries=[entry(way_ids=[101, 102], reason="OSM ways 101 and 102 across the gap")], ways=ways)
def test_gate1_missing_way_does_not_count_as_a_bridge():
    refused(4, "missing from the extract", ways={})
# ------------------------------------------------------ gate 2: way class --
@pytest.mark.parametrize("highway", ["path", "footway", "steps", "pedestrian"])
def test_gate2_allowed_classes(highway):
    run(ways=dict([link(highway=highway)]))
@pytest.mark.parametrize("highway", ["track", "cycleway", "bridleway", "service", "unclassified", "residential",
                                     "tertiary", "living_street", "road", "via_ferrata", "proposed", "construction", ""])
def test_gate2_mutation_other_classes_are_refused(highway):
    tags = {"highway": highway} if highway else {}
    _, d = link()
    d["tags"] = tags
    refused(2, ways={101: d})
def test_gate2_mutation_a_way_with_another_name_is_refused():
    refused(2, "named 'Other Path'", ways=dict([link(name="Other Path")]))
def test_gate2_mutation_a_localised_name_is_refused():
    refused(2, "name:fr", ways=dict([link(**{"name:fr": "Sentier"})]))
@pytest.mark.parametrize("extra", [{"footway": "sidewalk"}, {"footway": "crossing"}, {"area": "yes"}])
def test_gate2_mutation_sidewalk_crossing_and_area_are_refused(extra):
    refused(2, ways=dict([link(**extra)]))
# ------------------------------------------------- gate 3: tag allow-list --
@pytest.mark.parametrize("tags", [{"access": "yes"}, {"access": "permissive"}, {"access": "designated"},
                                  {"foot": "yes"}, {"foot": "designated"}, {"foot": "permissive"},
                                  {"bicycle": "yes"}, {"bicycle": "no"}, {"motor_vehicle": "no"}, {"vehicle": "no"},
                                  {"informal": "no"}, {"seasonal": "no"}, {"ski": "no"}, {"snowmobile": "no"},
                                  {"surface": "gravel", "sac_scale": "hiking", "trail_visibility": "good"}])
def test_gate3_allowed_values_pass(tags):
    run(ways=dict([link(**tags)]))
@pytest.mark.parametrize("tags", [
    {"access": "no"}, {"access": "private"}, {"access": "customers"}, {"access": "discouraged"}, {"access": "permit"},
    {"foot": "no"}, {"foot": "private"}, {"foot": "discouraged"}, {"foot": "use_sidepath"},
    {"bicycle": "designated"},
    {"mtb:scale": "0"}, {"mtb:scale": "1"}, {"mtb:scale:imba": "0"}, {"mtb:scale:uphill": "2"},
    {"piste:type": "nordic"}, {"piste:type": "downhill"}, {"piste:type": "skitour"}, {"piste:difficulty": "easy"},
    {"piste:grooming": "backcountry"},
    {"ski": "yes"}, {"ski": "designated"}, {"nordic": "yes"}, {"snowmobile": "yes"}, {"snowmobile": "designated"},
    {"motor_vehicle": "yes"}, {"motor_vehicle": "forestry"}, {"motor_vehicle": "permissive"}, {"motorcar": "yes"},
    {"vehicle": "yes"}, {"atv": "yes"}, {"motorcycle": "designated"}, {"motor_vehicle:conditional": "no @ winter"},
    {"informal": "yes"}, {"seasonal": "yes"}, {"seasonal": "winter"}, {"winter_road": "yes"}, {"ice_road": "yes"},
    {"disused": "yes"}, {"abandoned": "yes"}, {"construction": "yes"}, {"proposed": "yes"}, {"planned": "yes"},
    {"disused:highway": "path"}, {"abandoned:highway": "path"}, {"construction:highway": "path"},
    {"proposed:highway": "path"}, {"demolished:highway": "path"}, {"razed:highway": "path"}, {"was:highway": "path"},
    {"removed:highway": "path"},
    {"access:conditional": "no @ (Dec-Mar)"}, {"foot:conditional": "no @ winter"}, {"access:seasonal": "no"},
    {"bicycle:forward": "designated"}, {"foot:backward": "no"},
])
def test_gate3_mutation_every_banned_tag_is_refused(tags):
    refused(3, ways=dict([link(**tags)]))
def test_gate3_one_bad_way_in_a_chain_refuses_the_entry():
    ways = dict([link(101, 500, 520), link(102, 520, 540, access="private")])
    refused(3, "access=private", entries=[entry(way_ids=[101, 102], reason="OSM ways 101 and 102 across the gap")],
            features=[trail(gap=40.0)], ways=ways)
def test_gate3_checks_the_tags_before_the_geometry():
    refused(3, ways=dict([way(101, [pt(600, 200), pt(650, 200)], **{"mtb:scale": "1"})]))
# ------------------------------------ gate 4: listed, inside, not owned --
def test_gate4_way_missing_from_the_extract():
    refused(4, "missing from the extract", ways={999: link()[1]})
def test_gate4_way_already_in_another_assembled_trail():
    refused(4, "already in an assembled trail", features=[trail(), other(), {**other("Third"),
            "properties": {**other()["properties"], "name": "Third", "member_ways": [101]}}])
def test_gate4_way_already_a_member_of_the_trail_itself():
    refused(4, "already in an assembled trail", features=[trail(ways=(1, 2, 101)), other()])
def test_gate4_no_boundary_file_fails_closed():
    refused(4, "no exact-area boundary", boundary=None)
def _shifted_box(south_of_way_m):
    """A boundary whose southern edge sits south_of_way_m north of LAT0, cutting the 20 m way."""
    return shapely_geometry.box(-107.0, LAT0 + south_of_way_m * M_LAT, -106.0, 54.0)
def test_gate4_way_ninety_percent_inside_passes_and_eighty_five_refuses():
    run(boundary=_shifted_box(502.0))            # 18 of 20 m inside
    refused(4, "inside the boundary", boundary=_shifted_box(503.0))   # 17 of 20 m inside
def test_gate4_way_fully_outside_refuses():
    refused(4, "0% inside", boundary=shapely_geometry.box(-108, 53, -107.5, 54))
def test_gate4_each_way_is_checked_not_the_sum():
    feats = [trail(gap=40.0)]
    ways = dict([link(101, 500, 520), link(102, 520, 540)])
    e = entry(way_ids=[101, 102], reason="OSM ways 101 and 102 across the gap")
    refused(4, "way 101", entries=[e], features=feats, ways=ways, boundary=_shifted_box(521.0))
def test_gate4_way_overlapping_another_live_trail_refuses_and_a_small_overlap_passes():
    on_way = [pt(500, 0), pt(520, 0)]
    refused(4, "another live trail", others=[on_way])
    near = [[pt(500, 8), pt(510, 8)]]
    refused(4, "within 10 m", others=near)                    # half of the way is within 10 m of it
    tiny = [[pt(527.2, 5), pt(560, 5)]]                        # about 1.5 m of the 20 m (7%) within 10 m
    run(others=tiny)
def test_gate4_a_live_trail_more_than_ten_metres_away_is_ignored():
    run(others=[[pt(500, 50), pt(520, 50)]])
def test_gate4_another_assembled_trail_of_the_area_counts_as_owner():
    twin = other("Twin")
    twin["geometry"]["coordinates"] = [[list(pt(500, 1)), list(pt(520, 1))]]
    refused(4, "another live trail", features=[trail(), twin])
def test_gate4_the_joined_trails_own_pieces_do_not_count_as_another_trail():
    run(others=[])
# ------------------------------------------------ live geometry loader --
def _live(tmp_path, files):
    for name, doc in files.items():
        (tmp_path / name).write_text(json.dumps(doc))
    return tmp_path
def _geom(area_id, *trails):
    return {"id": area_id, "trails": [{"id": n.lower(), "name": n, "segments": [[[la, lo] for lo, la in s]]}
                                       for n, s in trails]}
def test_live_loader_reads_the_province_and_skips_only_the_joined_trails_of_the_own_area(tmp_path):
    line = [(LON, LAT0), (LON, LAT0 + 0.001)]
    _live(tmp_path, {"a-ca-sk.json": _geom("a-ca-sk", ("Test Trail", line), ("Sibling", line)),
                     "b-ca-sk.json": _geom("b-ca-sk", ("Test Trail", line)),
                     "c-ca-ab.json": _geom("c-ca-ab", ("Far", line))})
    got = ju.load_live_lines(tmp_path, "a-ca-sk", {"test trail"})
    assert len(got) == 2 and got[0][0] == pytest.approx((LON, LAT0))      # Sibling + the other area's same-name trail
def test_live_loader_fails_closed_without_a_directory_or_province_files(tmp_path):
    with pytest.raises(ju.JoinError, match="gate 4 .*missing"):
        ju.load_live_lines(tmp_path / "nope", "a-ca-sk", set())
    with pytest.raises(ju.JoinError, match="gate 4 .*no live geometry"):
        ju.load_live_lines(_live(tmp_path, {"c-ca-ab.json": _geom("c-ca-ab")}), "a-ca-sk", set())
# ---------------------------------------------- gate 5: length and gap --
def detour(wid, gap, out_m, **tags):
    """A way from the end of piece A to the start of piece B that first walks out_m east and back: length 2*out_m + gap."""
    a, b = 500.0, 500.0 + gap
    return dict([way(wid, [pt(a), pt(a, out_m), pt(b, out_m), pt(b)], **tags)])
def test_gate5_added_length_at_the_limit_passes_and_just_over_refuses():
    # gap 20 m: limit max(3 x 20, 20 + 150) = 170 m; the detour is 2 x out + 20
    run(ways=detour(101, 20, 74.0))                            # 168 m
    refused(5, "over the", ways=detour(101, 20, 80.0))         # 180 m
def test_gate5_three_times_the_gap_governs_a_wide_gap():
    feats = [trail(gap=100.0)]
    run(features=feats, ways=detour(101, 100, 99.0))           # 298 m, just under 3 x 100
    refused(5, "over the", features=feats, ways=detour(101, 100, 110.0))   # 320 m > max(300, 250)
def test_gate5_quarter_mile_cap_beats_the_formula():
    feats = [trail(gap=190.0)]                                  # formula: 570 m, cap 402 m
    run(features=feats, ways=detour(101, 190, 104.0))          # 398 m
    refused(5, "over the", features=feats, ways=detour(101, 190, 115.0))   # 420 m
def test_gate5_cap_is_per_entry_not_per_way():
    feats = [trail(gap=40.0)]
    ways = dict([*detour(101, 20, 100.0).items(), *dict([way(102, [pt(520), pt(520, 100), pt(540, 100), pt(540)])]).items()])
    refused(5, "over the", entries=[entry(way_ids=[101, 102], reason="OSM ways 101 and 102 across the gap")],
            features=feats, ways=ways)
def test_gate5_gap_of_exactly_two_hundred_passes_and_over_refuses():
    run(features=[trail(gap=199.0)], ways=dict([link(101, 500, 699)]))
    refused(5, "bridged gap", features=[trail(gap=205.0)], ways=dict([link(101, 500, 705)]))
# -------------------------------------------------------- gate 6: source --
@pytest.mark.parametrize("source", ["", None, 7, "parks.canada.ca/x", "http://parks.canada.ca/x", "https://parks.canada.ca/a b",
                                    "https://example.com/trail", "https://www.example.org/x", "https://localhost/x",
                                    "https://trail.test/x", "https://x.invalid/y", "https://parks/x", "https://10.0.0.1/x",
                                    "https://parks.canada.ca/placeholder", "https://parks.canada.ca/TODO", "https://foo.tbd/x",
                                    "https://parks.canada.ca/xxx"])
def test_gate6_mutation_bad_sources_are_refused(source):
    with pytest.raises(ju.JoinError, match="gate 6") as info:
        ju.validate_join_unnamed([entry(source=source)])
    assert info.value.gate == 6
    with pytest.raises(ju.JoinError, match="gate 6"):
        run(entries=[entry(source=source)])
def test_gate6_source_key_is_required():
    e = entry()
    del e["source"]
    with pytest.raises(ju.JoinError, match="gate 1"):
        ju.validate_join_unnamed([e])
@pytest.mark.parametrize("reason", ["", "   ", None, "short", "OSM way 102 joins the pieces of this trail nicely",
                                    "the ways 1012 and 1010 are the bridge in this trail"])
def test_gate6_mutation_reason_must_name_every_way_id(reason):
    with pytest.raises(ju.JoinError, match="gate 6"):
        ju.validate_join_unnamed([entry(reason=reason)])
def test_gate6_reason_names_ids_as_whole_numbers():
    ju.validate_join_unnamed([entry(reason="OSM way w101 (unnamed path) joins the pieces across the gap")])
    assert ju.validate_join_unnamed([entry()])
# ------------------------------------------------------- gate 7: result --
def test_gate7_pieces_must_drop():
    with pytest.raises(ju.JoinError, match="gate 7"):
        ju._check_result(2, 2, "T")
    with pytest.raises(ju.JoinError, match="gate 7"):
        ju._check_result(2, 3, "T")
    ju._check_result(2, 1, "T")
    ju._check_result(4, 3, "T")
def test_gate7_a_changed_or_missing_other_trail_is_refused():
    before = [trail(), other()]
    after = copy.deepcopy(before)
    ju._assert_others_unchanged(before, after, ["Test Trail"])
    after[1]["properties"]["length_mi"] = 9.9
    with pytest.raises(ju.JoinError, match="gate 7 .*Other Trail"):
        ju._assert_others_unchanged(before, after, ["Test Trail"])
    with pytest.raises(ju.JoinError, match="gate 7"):
        ju._assert_others_unchanged(before, after[:1], ["Test Trail"])
def test_gate7_the_joined_trail_may_differ_and_nothing_else_does():
    features, _ = run()
    assert features[1] == other()
def test_partial_join_is_allowed_when_pieces_drop_but_stay_above_one():
    feats = [trail(gap=20.0, extra_parts=[seg(1300, 1500)])]        # third piece is 280 m away, not bridged
    _, ev = run(features=feats)
    assert (ev[0]["pieces_before"], ev[0]["pieces_after"]) == (3, 2)
# ------------------------------------------------------------- validator --
def _drop(key):
    e = entry()
    del e[key]
    return e
def test_validator_accepts_a_well_formed_list():
    assert ju.validate_join_unnamed([entry()]) == [entry()]
@pytest.mark.parametrize("bad", [
    "not-a-list", [], {}, None,
    [_drop("trail")], [_drop("way_ids")], [_drop("reason")], [_drop("source")],
    [entry(extra=1)],                                                   # unknown key
    [entry(trail="")], [entry(trail=" Test Trail")], [entry(trail=7)], [entry(trail="x" * 300)],
    [entry(way_ids=[])], [entry(way_ids="101")], [entry(way_ids=[0])], [entry(way_ids=[-3])], [entry(way_ids=[True])],
    [entry(way_ids=[101, 101])], [entry(way_ids=[101.5])], [entry(way_ids=list(range(101, 110)))],
    [entry(), entry()],                                                  # one entry per trail
    [entry(), entry(trail="Another", way_ids=[101], reason="OSM way 101 again")],   # way already listed
    "entry", ["entry"], [[]],
])
def test_validator_mutation_every_bad_shape_is_refused(bad):
    with pytest.raises(ju.JoinError):
        ju.validate_join_unnamed(bad)
def test_validator_gate_numbers():
    with pytest.raises(ju.JoinError, match="gate 4"):
        ju.validate_join_unnamed([entry(way_ids=[])])
    with pytest.raises(ju.JoinError, match="gate 1"):
        ju.validate_join_unnamed([entry(extra=1)])
# ----------------------------------------------- registry loader wiring --
def test_registry_loader_accepts_relation_and_way_backed_entries(tmp_path):
    assert ca.load_registry(_registry(tmp_path, [_entry(0, join_unnamed=[entry()])]))
    way_backed = _entry(0, join_unnamed=[entry()])
    del way_backed["relation_id"]
    way_backed["way_id"] = 5
    assert ca.load_registry(_registry(tmp_path, [way_backed]))
def test_registry_loader_refuses_bad_entries(tmp_path):
    for bad in ([entry(extra=1)], [entry(source="https://example.com/x")], [entry(way_ids=[])], "x"):
        with pytest.raises(ca.CaError, match="join_unnamed"):
            ca.load_registry(_registry(tmp_path, [_entry(0, join_unnamed=bad)]))
def test_registry_refuses_way_ids_shared_with_other_way_keys(tmp_path):
    adopt = [{"name": "Adopted", "way_ids": [101], "source": SOURCE, "reason": "x"}]
    with pytest.raises(ca.CaError, match="both list way ids"):
        ca.load_registry(_registry(tmp_path, [_entry(0, join_unnamed=[entry()], adopt_ways=adopt)]))
def test_registry_refuses_a_trail_that_is_excluded_or_replaced(tmp_path):
    gone = [{"id": "n:Test Trail", "name": "Test Trail", "reason": "x"}]
    with pytest.raises(ca.CaError, match="excluded by exclude_trails"):
        ca.load_registry(_registry(tmp_path, [_entry(0, join_unnamed=[entry()], exclude_trails=gone)]))
    legs = [{"name": "Whole", "legs": [{"name": "Test Trail", "way_ids": [1]}, {"name": "Leg B", "way_ids": [2]}],
             "source": SOURCE, "reason": "x", "new_id": "whole", "old_ids": ["a"]}]
    with pytest.raises(ca.CaError, match="leg_merges replaces"):
        ca.load_registry(_registry(tmp_path, [_entry(0, join_unnamed=[entry()], leg_merges=legs)]))
def test_registry_is_exclusive_with_container_from_routes(tmp_path):
    assert "join_unnamed" in ca.CONTAINER_EXCLUSIVE
# ----------------------------------------------------------------- the CLI --
def _cli(tmp_path, entries, features=None, ways=None, with_boundary=True, live=True, monkeypatch=None):
    registry = tmp_path / "reg.json"
    area = {"id": "t-ca-sk", "name": "Test Park", "relation_id": 5}
    if entries is not None:
        area["join_unnamed"] = entries
    registry.write_text(json.dumps({"areas": [area]}))
    trails = tmp_path / "t.trails.geojson"
    trails.write_text(json.dumps({"type": "FeatureCollection", "features": features or [trail(), other()]}))
    if with_boundary:
        (tmp_path / "t.exact-area.geojson").write_text(json.dumps(
            {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {},
                                                         "geometry": shapely_geometry.mapping(BOX)}]}))
    live_dir = tmp_path / "live"
    if live:
        live_dir.mkdir(exist_ok=True)
        (live_dir / "z-ca-sk.json").write_text(json.dumps(_geom("z-ca-sk", ("Far", [(LON, LAT0 + 0.5), (LON, LAT0 + 0.51)]))))
    report = tmp_path / "r.json"
    monkeypatch.setattr(ju.ca_adopt_ways, "read_ways", lambda pbf, wanted: {k: v for k, v in (ways or dict([link()])).items()
                                                                           if k in wanted})
    code = ju.main(["--registry", str(registry), "--area-id", "t-ca-sk", "--pbf", "x.pbf", "--trails", str(trails),
                    "--report", str(report), "--live-dir", str(live_dir)])
    return code, trails, report
def _names(path):
    return [f["properties"]["name"] for f in json.loads(path.read_text())["features"]]
def test_cli_joins_rewrites_the_trails_file_and_reports(tmp_path, monkeypatch):
    code, trails, report = _cli(tmp_path, [entry()], monkeypatch=monkeypatch)
    assert code == 0 and _names(trails) == ["Test Trail", "Other Trail"]
    doc = json.loads(trails.read_text())
    assert doc["features"][0]["properties"]["join_unnamed_ways"] == [101] and doc["features"][1] == other()
    rep = json.loads(report.read_text())
    assert rep["area"] == "t-ca-sk" and rep["joined"][0]["pieces_after"] == 1
def test_cli_global_gate_any_failing_entry_fails_the_whole_area_and_names_the_gate(tmp_path, monkeypatch, capsys):
    second = trail("Second Trail", ways=(7, 8))
    second["geometry"]["coordinates"] = [[[lo + 0.05, la] for lo, la in part] for part in second["geometry"]["coordinates"]]
    feats = [trail(), second, other()]
    e2 = entry(trail="Second Trail", way_ids=[102], reason="OSM way 102 joins the second trail's pieces")
    ways = dict([link(), way(102, [(lo + 0.05, la) for lo, la in (pt(500), pt(520))], access="private")])
    before = json.dumps({"type": "FeatureCollection", "features": feats})
    code, trails, report = _cli(tmp_path, [entry(), e2], features=feats, ways=ways, monkeypatch=monkeypatch)
    err = capsys.readouterr().err
    assert code == 2 and "SAFETY BLOCK: join_unnamed gate 3" in err and "access=private" in err
    assert json.loads(trails.read_text()) == json.loads(before) and not report.exists()     # even the first entry is not applied
def test_cli_without_boundary_file_fails_closed(tmp_path, monkeypatch, capsys):
    code, trails, report = _cli(tmp_path, [entry()], with_boundary=False, monkeypatch=monkeypatch)
    assert code == 2 and "gate 4" in capsys.readouterr().err and not report.exists()
    assert "join_unnamed_ways" not in trails.read_text()
def test_cli_without_live_geometry_fails_closed(tmp_path, monkeypatch, capsys):
    code, trails, report = _cli(tmp_path, [entry()], live=False, monkeypatch=monkeypatch)
    err = capsys.readouterr().err
    assert code == 2 and "gate 4" in err and "live geometry directory" in err
    assert not report.exists()
def test_cli_without_registry_entry_and_with_invalid_entries_fails(tmp_path, monkeypatch, capsys):
    assert _cli(tmp_path, None, monkeypatch=monkeypatch)[0] == 2 and "no join_unnamed" in capsys.readouterr().err
    code, trails, _ = _cli(tmp_path, [entry(source="https://example.com/x")], monkeypatch=monkeypatch)
    assert code == 2 and "gate 6" in capsys.readouterr().err and "join_unnamed_ways" not in trails.read_text()
def test_cli_way_backed_area_uses_the_same_name_polygon_of_areas_geojson(tmp_path, monkeypatch):
    registry = tmp_path / "reg.json"
    registry.write_text(json.dumps({"areas": [{"id": "t-ca-sk", "name": "Test Park", "way_id": 5, "join_unnamed": [entry()]}]}))
    trails = tmp_path / "t.trails.geojson"
    trails.write_text(json.dumps({"type": "FeatureCollection", "features": [trail(), other()]}))
    def areas(name):
        return {"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {"name": name}, "geometry": shapely_geometry.mapping(BOX)},
            {"type": "Feature", "properties": {"name": "Elsewhere"}, "geometry": shapely_geometry.mapping(BOX)}]}
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    (live_dir / "z-ca-sk.json").write_text(json.dumps(_geom("z-ca-sk", ("Far", [(LON, LAT0 + 0.5), (LON, LAT0 + 0.51)]))))
    monkeypatch.setattr(ju.ca_adopt_ways, "read_ways", lambda pbf, wanted: dict([link()]))
    argv = ["--registry", str(registry), "--area-id", "t-ca-sk", "--pbf", "x", "--trails", str(trails),
            "--report", str(tmp_path / "r.json"), "--live-dir", str(live_dir)]
    (tmp_path / "t.areas.geojson").write_text(json.dumps(areas("Some Other Park")))
    assert ju.main(argv) == 2                                           # no polygon with the area's name
    (tmp_path / "t.areas.geojson").write_text(json.dumps(areas("Test Park")))
    assert ju.main(argv) == 0
# ------------------------------------------------------- shell + isolation --
def test_run_area_step_is_conditional_and_ordered():
    block = SCRIPT[SCRIPT.index("# Optional join_unnamed"):SCRIPT.index("# Canadian vocabulary")]
    assert 'has("join_unnamed")' in block and 'if [ -n "$JU_COUNT" ]; then' in block
    assert block.count("python3 ../scripts/ca_join_unnamed.py") == 1
    assert '[ "$JU_COUNT" = "0" ]' in block and "exit 2" in block
    assert '--live-dir "$ROOT/public/areas/geom"' in block
    assert (SCRIPT.index("assemble.py") < SCRIPT.index("# Optional adopt_ways") < SCRIPT.index("# Optional leg_merges")
            < SCRIPT.index("# Optional join_unnamed") < SCRIPT.index("ca_trail_filter.py --registry"))
def test_absent_key_means_no_step_and_no_flag_leaks_elsewhere():
    assert SCRIPT.count("ca_join_unnamed.py") == 1
    before_step = SCRIPT[:SCRIPT.index("# Optional join_unnamed")]
    after_step = SCRIPT[SCRIPT.index("# Canadian vocabulary"):]
    assert "join_unnamed" not in before_step and "join_unnamed" not in after_step
def test_canada_only_no_shared_engine_file_mentions_it():
    for rel in ("trailforge/assemble", "trailforge/extract", "trailforge/serve", ".github/workflows"):
        for path in (ROOT / rel).rglob("*"):
            if path.is_file() and path.suffix in {".py", ".sh", ".yml", ".yaml"}:
                text = path.read_text(encoding="utf-8", errors="ignore")
                assert "join_unnamed" not in text and "ca_join_unnamed" not in text, path
    importers = {p.name for p in (ROOT / "scripts").glob("*.py") if "ca_join_unnamed" in p.read_text(encoding="utf-8")}
    assert importers <= {"ca_publish.py", "ca_join_unnamed.py", "test_ca_join_unnamed.py"}
def test_no_us_or_denmark_code_reads_the_key():
    for name in ("dk_publish.py", "publish_areas.py", "dk-run-area.sh", "us-run-area.sh"):
        for path in ROOT.rglob(name):
            if ".git" not in path.parts:
                assert "join_unnamed" not in path.read_text(encoding="utf-8")
def test_us_and_denmark_registries_do_not_carry_the_key():
    for name in ("dk-areas.json", "golden.json"):
        text = (ROOT / "trailforge/golden" / name).read_text(encoding="utf-8")
        assert "join_unnamed" not in text
# ------------------------------------------------ review remediation --
@pytest.mark.parametrize("source", ["https://example.com.au/x", "https://example.co.uk/x", "https://www.example.com./x",
                                    "https://yourwebsite.com/x", "https://domain.com/x", "https://www.mydomain.org/x",
                                    "https://trail.example.ca/x"])
def test_gate6_wider_placeholder_hosts_are_refused(source):
    with pytest.raises(ju.JoinError, match="gate 6"):
        ju.validate_join_unnamed([entry(source=source)])
@pytest.mark.parametrize("extra", [{"alt_name": "Other Path"}, {"official_name": "Other Path"}, {"loc_name": "Other Path"},
                                   {"old_name": "Other Path"}, {"short_name": "Other Path"}, {"name_1": "x", "int_name": "Other"}])
def test_gate2_mutation_other_name_tags_are_refused(extra):
    if "name_1" in extra:
        extra = {"int_name": "Other"}
    refused(2, ways=dict([link(**extra)]))
def test_gate2_other_name_tag_equal_to_the_trail_name_passes():
    run(ways=dict([link(alt_name="test trail", loc_name="Test Trail")]))
@pytest.mark.parametrize("tags", [{"access:foot": "no"}, {"foot:winter": "no"}, {"access:winter": "private"},
                                  {"foot:bridge": "no"}, {"access:foot": "discouraged"}])
def test_gate3_mutation_access_and_foot_variants_are_refused(tags):
    refused(3, ways=dict([link(**tags)]))
def test_gate3_access_and_foot_variants_with_allowed_values_pass():
    run(ways=dict([link(**{"access:foot": "yes", "foot:level": "designated"})]))
def _overlap_run(start_north):
    """Another live trail starting start_north m north of LAT0, 5 m east of the 20 m way (500..520)."""
    _, ev = run(others=[[pt(start_north, 5), pt(start_north + 60, 5)]])
    return ev[0]["overlap_share"][101]
def test_gate4_overlap_threshold_is_ten_percent_exactly():
    assert _overlap_run(526.68) == pytest.approx(0.098, abs=0.002)        # just under 10% passes
    refused(4, "another live trail", others=[[pt(526.62, 5), pt(586.62, 5)]])   # just over 10% (about 10.2%) refuses
    refused(4, "another live trail", others=[[pt(526.3, 5), pt(586.3, 5)]])
    assert _overlap_run(526.95) < 0.09
def _inside_case(cut):
    return _shifted_box(500.0 + cut)
def test_gate4_inside_share_at_eighty_seven_percent_refuses_and_ninety_two_passes():
    refused(4, "inside the boundary", boundary=_inside_case(2.6))        # 17.4 of 20 m = 87%
    run(boundary=_inside_case(1.6))                                      # 18.4 of 20 m = 92%
def test_gate1_link_rule_is_five_metres():
    run(features=[trail(gap=6.0)], ways=dict([link(101, 500, 506)]))       # 6 m apart = two pieces, joined
    refused(1, "one piece already", features=[trail(gap=4.0)], ways=dict([link(101, 500, 504)]))
    refused(1, "not needed", ways=dict([way(101, [pt(500), pt(520, 6.0)])]))      # far end 6 m off piece B
    run(ways=dict([way(101, [pt(500), pt(520, 4.0)])]))                         # far end 4 m off piece B
def test_gate5_length_limit_is_exact_not_two_percent_loose():
    run(ways=detour(101, 20, 74.5))                                       # 169 m against 170 m
    refused(5, "over the", ways=detour(101, 20, 75.8))                    # 171.6 m
def test_gate5_gap_limit_is_exact_not_two_percent_loose():
    run(features=[trail(gap=199.0)], ways=dict([link(101, 500, 699)]))
    refused(5, "bridged gap", features=[trail(gap=201.5)], ways=dict([link(101, 500, 701.5)]))
def test_gate6_reason_length_minimum_is_twenty_characters():
    base = "way 101 "
    ju.validate_join_unnamed([entry(reason=(base + "x" * 12))])            # 20 characters
    with pytest.raises(ju.JoinError, match="gate 6"):
        ju.validate_join_unnamed([entry(reason=(base + "x" * 11))])        # 19 characters
    with pytest.raises(ju.JoinError, match="gate 6"):
        run(entries=[entry(reason=(base + "x" * 11))])
def test_build_runs_the_gate7_other_trails_unchanged_check(monkeypatch):
    real_copy, real_check, made = ju.copy.deepcopy, ju._check_result, []
    monkeypatch.setattr(ju.copy, "deepcopy", lambda x: (made.append(real_copy(x)), made[-1])[1])
    def tamper(*a, **k):
        made[0][1]["properties"]["length_mi"] = 9.9
        return real_check(*a, **k)
    monkeypatch.setattr(ju, "_check_result", tamper)
    refused(7, "Other Trail")
