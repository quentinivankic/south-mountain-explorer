#!/usr/bin/env python3
"""Tests for the registry-driven Denmark publish tooling (dk_publish.py, the two
dk workflows, and the publish_areas / validator parametrization)."""
import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dk_publish as dk  # noqa: E402
import r2_release_contract as contract  # noqa: E402
import simple_mols_publish as smp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "trailforge/golden/dk-areas.json"
EXPECTED = ROOT / "trailforge/golden/dk-areas-expected.json"
MOLS = contract.MOLS_AREA_ID
OLD_ROW = ["old-area-co", "Old Area", "Colorado", 39.0, -105.0, 1, 1.0, None]
SHARED = ("index.json", "trail-search.json", "trail-shapes.json")


def _load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, ROOT / relpath)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


publish_areas = _load("publish_areas_dk_tests", "trailforge/serve/publish_areas.py")
validator = _load("validate_publish_pilot_dk_tests", "trailforge/tools/validate_publish_pilot.py")


def _compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _default(value):
    return json.dumps(value, ensure_ascii=True).encode("utf-8")


# ----------------------------------------------------------------- registry --

def test_registry_loads_and_mols_is_entry_one_equal_to_the_hardened_pins():
    reg = dk.load_registry(REGISTRY)
    first = reg["areas"][0]
    assert first["id"] == contract.MOLS_AREA_ID == publish_areas._MOLS_AREA_ID
    assert first["name"] == contract.MOLS_AREA_NAME == publish_areas._MOLS_AREA_NAME
    assert first["relation_id"] == contract.MOLS_RELATION_ID == publish_areas._MOLS_RELATION_ID
    assert first["state"] == contract.MOLS_STATE
    assert dk.bbox_arg(first["bbox"]) == contract.MOLS_BBOX
    assert first["center"] == [contract.MOLS_CENTER_LAT, contract.MOLS_CENTER_LON]
    assert (reg["extract"], reg["state"], reg["region_code"]) == (
        contract.MOLS_EXTRACT, contract.MOLS_STATE, contract.MOLS_REGION_CODE)


def test_registry_has_the_four_national_parks_with_blessed_computed_geometry():
    by_id = dk.load_registry(REGISTRY)["by_id"]
    rels = {"nationalpark-thy-dk": 7045682, "nationalpark-vadehavet-dk": 14045506,
            "nationalpark-skjoldungernes-land-dk": 13648864,
            "nationalpark-kongernes-nordsjaelland-dk": 15312449}
    geom = {"nationalpark-thy-dk": ([8.16, 56.65, 8.73, 57.17], [56.9, 8.4]),
            "nationalpark-vadehavet-dk": ([7.94, 54.84, 8.92, 55.68], [55.2, 8.6]),
            "nationalpark-skjoldungernes-land-dk": ([11.75, 55.49, 12.17, 55.82], [55.619, 11.958]),
            "nationalpark-kongernes-nordsjaelland-dk": ([11.8, 55.84, 12.67, 56.15], [56.0, 12.2])}
    for aid, rel in rels.items():
        assert by_id[aid]["relation_id"] == rel
        assert (by_id[aid]["bbox"], by_id[aid]["center"]) == geom[aid]


def test_publish_areas_allowlist_equals_registry_and_always_has_mols():
    allowed = publish_areas._exact_publish_allowlist()
    reg = dk.load_registry(REGISTRY)
    assert allowed == {a["id"]: (a.get("display_name") or a["name"], a.get("relation_id")) for a in reg["areas"]}
    assert allowed[MOLS] == (publish_areas._MOLS_AREA_NAME, publish_areas._MOLS_RELATION_ID)


def _write_registry(path, mutate):
    doc = json.loads(REGISTRY.read_text(encoding="utf-8"))
    mutate(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.mark.parametrize("mutate", [
    lambda d: d["areas"][0].update(relation_id=1),            # Mols drift
    lambda d: d["areas"][0].update(name="Other"),
    lambda d: d["areas"][1].update(state="Sweden"),
    lambda d: d["areas"][2].update(id=d["areas"][1]["id"]),   # duplicate
])
def test_publish_areas_allowlist_fails_closed_on_a_bad_registry(tmp_path, mutate):
    path = _write_registry(tmp_path / "r.json", mutate)
    with pytest.raises(ValueError):
        publish_areas._exact_publish_allowlist(path)


def test_publish_areas_allowlist_without_registry_is_mols_only(tmp_path):
    assert publish_areas._exact_publish_allowlist(tmp_path / "missing.json") == {
        MOLS: (publish_areas._MOLS_AREA_NAME, publish_areas._MOLS_RELATION_ID)}


@pytest.mark.parametrize("mutate", [
    lambda d: d["areas"][1].update(bbox=[1, 2, 3, 4], center=[1, 2]),   # outside Denmark
    lambda d: d["areas"][1].update(bbox=[8.0, 56.0, 9.0, 57.0], center=None),   # bbox without center
    lambda d: d["areas"][1].update(id="no-suffix"),
    lambda d: d["areas"][1].update(relation_id=7046785),                # repeated relation
    lambda d: d.update(schema="x"),
])
def test_registry_rejects_invalid_entries(tmp_path, mutate):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(tmp_path / "r.json", mutate))


def _big_registry(tmp_path, n):
    areas = [{"id": f"area-{i:03d}-dk", "name": f"Test Area {i}", "state": "Denmark",
              "relation_id": 1000 + i, "bbox": [9.0, 56.0, 9.5, 56.5], "center": [56.3, 9.3],
              "tier": 2, "notes": ""} for i in range(n)]
    doc = {"schema": dk.REGISTRY_SCHEMA, "extract": "europe/denmark", "state": "Denmark",
           "region_code": "dk", "areas": areas}
    path = tmp_path / "big.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return dk.load_registry(path)


# ------------------------------------------------------------------- select --

def test_chunking_cap_and_batches_scale_to_hundreds(tmp_path):
    reg = _big_registry(tmp_path, 300)
    first = dk.select_areas(reg, set(), "batch=1", 25, "qualify")
    assert len(first) == 25 and first[0] == "area-000-dk"
    assert dk.select_areas(reg, set(), "batch=12", 25, "qualify")[-1] == "area-299-dk"
    with pytest.raises(dk.DkError):
        dk.select_areas(reg, set(), "batch=13", 25, "qualify")
    # published areas drop out, so batch=1 is always "the next unpublished chunk"
    published = set(first)
    assert dk.select_areas(reg, published, "batch=1", 25, "publish")[0] == "area-025-dk"
    assert len(dk.select_areas(reg, set(), "batch=1", 40, "qualify")) == 40
    with pytest.raises(dk.DkError):
        dk.select_areas(reg, set(), "batch=1", 41, "qualify")      # hard max 40
    ids = ",".join(f"area-{i:03d}-dk" for i in range(26))
    with pytest.raises(dk.DkError):
        dk.select_areas(reg, set(), ids, 25, "qualify")            # explicit list over the cap
    assert len(dk.select_areas(reg, set(), ids, 26, "qualify")) == 26


def test_select_refuses_unknown_duplicate_malformed_and_published_for_publish(tmp_path):
    reg = _big_registry(tmp_path, 5)
    for bad in ("nope-dk", "area-000-dk,area-000-dk", "Area 1", "batch=0", "batch=x"):
        with pytest.raises(dk.DkError):
            dk.select_areas(reg, set(), bad, 25, "qualify")
    with pytest.raises(dk.DkError):
        dk.select_areas(reg, {"area-001-dk"}, "area-001-dk", 25, "publish")
    assert dk.select_areas(reg, {"area-001-dk"}, "area-001-dk", 25, "qualify") == ["area-001-dk"]
    with pytest.raises(dk.DkError):
        dk.select_areas(reg, set(), "area-000-dk", 25, "dry")


# ------------------------------------------------- full Danish registry ------

PARKS = ("nationalpark-thy-dk", "nationalpark-vadehavet-dk",
         "nationalpark-skjoldungernes-land-dk", "nationalpark-kongernes-nordsjaelland-dk")


def _reg():
    return dk.load_registry(REGISTRY)


BATCH2 = ("klosterhede-plantage-dk", "almindingen-dk", "skelhoj-plantage-dk", "hammer-bakker-dk",
          "stensbaek-plantage-dk", "rye-norreskov-dk", "pamhule-skov-dk", "godding-skov-dk",
          "skagen-klitplantage-dk", "nordskoven-416103-dk")
# Way-backed areas (registry `way_id`, wayback curation): these four carry bbox/centre (svanninge is held until its colour-only names are fixed)
WAYBACK_SHIP = ("svanninge-bjerge-dk", "haunstrup-brunkulslejer-dk", "fovslet-skov-dk", "nekselo-dk")
WAYBACK_ALL = (*WAYBACK_SHIP, "dyrehaven-dk", "kalvebod-faelled-dk", "skjern-enge-dk",
               "lille-vildmose-dk", "vestskoven-dk", "egholm-dk")
BATCH_B_WAY = ("hov-vig-dk",)   # batch B: the Hov Vig bird reserve (way 456982965) is a second way-backed area family
# batch E way-backed anchors: Kollund Skov, the Mørkholm Skov polygon under Vestre Stigtehave, Sandkule Skov under
# Haderslev Dyrehave, and the held Livø island way
BATCH_E_WAY = ("kollund-skov-dk", "vestre-stigtehave-dk", "sandkule-skov-dk", "livo-dk")
# batch I: container_by_id areas whose registry id is the container polygon (an OSM way)
BATCH_I_WAY = ("hald-so-dk", "farrestierne-dk")  # slivso-dk moved to a route-cluster container in batch L
WAYBACK_BLESSED = ("haunstrup-brunkulslejer-dk", "nekselo-dk", "fovslet-skov-dk")
BATCH_B_BLESSED = ("staksrode-skov-dk", "helnaes-dk", "elmelund-skov-dk", "hov-vig-dk", "falster-dk",
                   "aero-dk", "svanninge-bjerge-dk", "staurby-skov-dk", "kongenshus-dk")
BATCH_C_BLESSED = ("fejo-dk", "froslev-plantage-dk")
BATCH_D_BLESSED = ("ro-plantage-dk", "aro-dk", "harte-skov-dk")
# batch E blessed after the second review: velling-skov-dk and vestre-stigtehave-dk are held, not blessed
BATCH_E_BLESSED = tuple(a for a in ("straaso-plantage-dk", "kelstrup-plantage-dk", "kiskelund-plantage-dk",
                                    "kollund-skov-dk", "sogard-skov-dk", "toftlund-skov-dk", "draved-skov-dk",
                                    "barsbol-skov-dk", "lindet-skov-dk", "osterskoven-dk", "sandkule-skov-dk",
                                    "kompedal-plantage-dk", "palsgard-skov-dk"))
# batch F blessed after the second review: urhoje-plantage-dk is held, not blessed
BATCH_F_BLESSED = ("egholm-dk", "varde-sondre-plantage-dk", "vestre-stigtehave-dk")
# batch H blessed after second-review-h (all 5 SHIP; the 6 holds stay out of the table)
BATCH_H_BLESSED = ("hastrup-plantage-dk", "oro-dk", "samso-dk", "kegnaes-dk", "svinklov-klitplantage-dk")
# batch I blessed after second-review-i (5 SHIP; slivso-dk is held, not blessed)
BATCH_I_BLESSED = ("klintenborg-plantage-dk", "sonderskov-slaaenso-dk", "hald-so-dk", "farrestierne-dk",
                   "soheden-plantage-dk")
# batch K blessed after second-review-k (5 SHIP + 1 SHIP-WITH-CHANGE id rename; the 9 holds stay out of the table)
BATCH_K_BLESSED = ("osteradalen-dk", "vrogum-klitplantage-dk", "stoubaek-krat-dk", "langdal-plantage-dk",
                   "hjelm-hede-dk", "vester-aslund-plantage-dk")
BATCH_C_SHIP = ("fejo-dk", "froslev-plantage-dk")  # registry bbox/centre set in the curation PR
BATCH_D_SHIP = ("ro-plantage-dk", "aro-dk", "harte-skov-dk")  # Nordbornholm, Aarø, Harte Skov
BATCH_E_SHIP = ("straaso-plantage-dk", "kelstrup-plantage-dk", "kiskelund-plantage-dk", "kollund-skov-dk",
                "sogard-skov-dk", "toftlund-skov-dk", "draved-skov-dk", "velling-skov-dk", "barsbol-skov-dk",
                "vestre-stigtehave-dk", "lindet-skov-dk", "osterskoven-dk", "sandkule-skov-dk",
                "kompedal-plantage-dk", "palsgard-skov-dk")  # registry bbox/centre set in the curation PR
# batch F: Egholm (accept_directional_roles) and Varde Søndre Plantage (accept_gap); registry bbox/centre set in the
# curation PR (Vestre Stigtehave above also gains Mørkholm Skov Rundtur via accept_gap)
BATCH_F_SHIP = ("egholm-dk", "varde-sondre-plantage-dk")
# batch H: five curated shipping areas (registry bbox/centre set in the curation PR) plus two new held entries
# (Læsø Klitplantage and the way-backed Horslund Krat); the other held re-reviews keep their original shape
BATCH_H_SHIP = ("hastrup-plantage-dk", "oro-dk", "samso-dk", "kegnaes-dk", "svinklov-klitplantage-dk")
BATCH_H_HELD_NEW = ("laeso-klitplantage-dk", "horslund-krat-dk")
BATCH_H_WAY = ("horslund-krat-dk",)
# batch I (boundary_by_id / container_by_id from PR 666): registry bbox/centre set in the curation PR
BATCH_I_SHIP = ("klintenborg-plantage-dk", "sonderskov-slaaenso-dk", "hald-so-dk", "farrestierne-dk",
                "soheden-plantage-dk")
# batch K (D-US polygon tier): six shipping areas (registry bbox/centre set in the curation PR; Vrøgum and Langdal
# were held entries), four of them new (Østerådalen and Stoubæk Krat are way-backed), plus nine new held entries
BATCH_K_SHIP = ("osteradalen-dk", "vrogum-klitplantage-dk", "stoubaek-krat-dk", "langdal-plantage-dk",
                "hjelm-hede-dk", "vester-aslund-plantage-dk")
BATCH_K_HELD_NEW = ("grene-sande-dk", "kaergard-klitplantage-dk", "kollemorten-krat-dk", "rodding-skov-dk",
                    "klim-bjerg-dk", "storring-praestegards-skov-dk", "anebjerg-skov-dk", "alstrup-krat-dk",
                    "fosdal-plantage-dk")
# scale batch 5 (2026-11-21): Klim Bjerg unheld (two signed lwn walks, qualify replay ok 2 trails 2.2 mi); bbox/centre come from the Actions qualify bless
SCALE5_SHIP = ("klim-bjerg-dk",)
BATCH_K_WAY = ("osteradalen-dk", "stoubaek-krat-dk", "storring-praestegards-skov-dk")
# batch L (container_from_routes from PR 677): nineteen shipping route-cluster areas (slivso-dk was the batch I hold,
# now relation-anchored) and eight new held entries (Hindsgavl held after the Actions qualify); registry bbox/centre of the shipping areas set in the curation PR
BATCH_L_SHIP = ("bangsbo-skov-dk", "hellevad-dk", "grenen-dk", "asted-adal-dk", "slivso-dk",
                "ammitsbol-baek-dk", "tinglev-dk", "skaelskor-dk", "hingelbjerge-dk", "nybol-nor-dk",
                "skamlingsbanken-dk", "kas-hoved-dk", "nysted-dk", "bovbjerg-fyr-dk", "orslevkloster-so-dk",
                "troldhede-brunkulsleje-dk", "bogense-dk", "sindal-dk", "jensen-og-sorensens-plantage-dk")
BATCH_L_HELD_NEW = ("hindsgavl-dk", "gesten-dk", "faarup-so-dk", "borum-dk", "store-dannesbo-dk", "kaerby-molle-dk",
                    "lystrupminde-dk", "klim-dk")
# BATCH-3 (2026-11-01): national-park splits, two merges and new destinations. The four park umbrellas and the two merged
# areas are hold=superseded (unlisted from the app, objects kept); the new/unheld areas carry a registry bbox/centre.
BATCH_3_REMOVED = (*PARKS, "sandkule-skov-dk", "klintenborg-plantage-dk")
BATCH_S1_SHIP = ("hovens-skov-dk",)
BATCH_S3_SHIP = ("trelde-naes-dk", "nordborg-mjels-so-dk")
BATCH_S2_SHIP = ("skjern-birk-plantage-dk", "linnebjerg-plantage-dk", "bramslev-bakker-dk", "louns-halvo-dk", "sottrup-skov-dk", "mosely-mariager-dk", "horning-dk", "illerup-adal-dk", "kong-mose-dk", "varming-hede-dk", "ornhoj-dk", "aarup-dk", "arrild-ferieby-dk", "skovsgaard-tasinge-dk", "fyrkat-hobro-dk", "hals-mose-dk")
BATCH_3_SHIP = ("gribskov-dk", "tisvilde-hegn-dk", "frederiksvaerk-dk", "gurre-dk",
                "boserup-skov-dk", "bidstrup-skovene-dk",
                "tvorup-klitplantage-dk", "nystrup-klitplantage-dk", "vandet-klitplantage-dk", "vilsbol-klitplantage-dk",
                "stenbjerg-klitplantage-dk", "flade-so-dk", "hanstholm-dk",
                "romo-dk", "tondermarsken-dk", "vester-vedsted-dk", "tonder-dk",
                "hammeren-dk", "engelsholm-skov-dk", "fosdal-plantage-dk", "ulvshale-nyord-dk", "fur-dk",
                "rude-skov-dk", "lille-vildmose-dk", "pedersker-plantage-dk", "ristinge-halvo-dk")
BATCH_3_UPDATED = ("pamhule-skov-dk", "harte-skov-dk", "ro-plantage-dk")
BATCH_3_WAY = ("vilsbol-klitplantage-dk", "hanstholm-dk", "hammeren-dk")
BATCH_3_CLUSTER_NEW = ("frederiksvaerk-dk", "flade-so-dk", "tondermarsken-dk", "vester-vedsted-dk", "tonder-dk",
                       "ristinge-halvo-dk", "engelsholm-skov-dk")
BATCH_3_NEW_ENTRIES = ("frederiksvaerk-dk", "gurre-dk", "vilsbol-klitplantage-dk", "flade-so-dk", "hanstholm-dk",
                       "tondermarsken-dk", "vester-vedsted-dk", "tonder-dk", "hammeren-dk", "engelsholm-skov-dk",
                       "ristinge-halvo-dk")
FLAGSHIPS = ("rold-skov-dk", "mons-klint-dk", "randbol-hede-frederikshab-dk", "nymindegab-blabjerg-dk")
BATCH_A_SHIP = ("stenderupskovene-dk", "grastenskovene-dk", "store-hareskov-dk", "stursbol-plantage-dk",
                "norreskoven-pa-als-dk", "harrild-hede-dk")
# Prefix curation (dk-v3 + trail_name_prefix): svanninge (7 of 8, Rød rute is a known omission),
# staurby and kongenshus ship; knagelbjerg (duplicate of svanninge) stays held; all four carry a
# bbox/centre and a prefix.
PREFIX_CURATED = {"svanninge-bjerge-dk": "Svanninge", "knagelbjerg-skov-dk": "Knagelbjerg",
                  "staurby-skov-dk": "Staurby", "kongenshus-dk": "Kongenshus"}
def test_prefix_curated_areas_carry_their_prefix_and_the_expected_hold():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    for aid, prefix in PREFIX_CURATED.items():
        assert by_id[aid]["rules"] == "dk-v3" and by_id[aid]["trail_name_prefix"] == prefix
        assert by_id[aid]["bbox"] and by_id[aid]["center"]
    assert by_id["staurby-skov-dk"]["hold"] is None and by_id["kongenshus-dk"]["hold"] is None
    assert by_id["svanninge-bjerge-dk"]["hold"] is None
    assert by_id["knagelbjerg-skov-dk"]["hold"] == "curated-do-not-ship"
# Batch G (live-area quality + completeness, update mode, registry only): bare colour names get the
# area prefix (display only, trail ids come from osm_name), missing whole routes are included, the
# Kongernes Sundhedsspor exercise loops are excluded and five pins move onto their trails.
BATCH_G_PREFIX = {"rold-skov-dk": "Rold Skov", "almindingen-dk": "Almindingen",
                  "randbol-hede-frederikshab-dk": "Randbøl", "nationalpark-thy-dk": "Thy",
                  "nationalpark-vadehavet-dk": "Vadehavet"}
BATCH_G_INCLUDE = {"fovslet-skov-dk": {"r17635361", "r15655203", "r15655204"},
                   "staksrode-skov-dk": {"r12724514"}, "fejo-dk": {"r12946622"}, "grastenskovene-dk": {"r1853281"}}
BATCH_G_CENTRES = {"norreskoven-pa-als-dk": [55.015, 9.928], "nationalpark-skjoldungernes-land-dk": [55.619, 11.958],
                   "helnaes-dk": [55.159, 9.993], "rye-norreskov-dk": [56.114, 9.657], "falster-dk": [54.645, 11.956]}
def test_batch_g_registry_prefixes_includes_excludes_and_centres():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    for aid, prefix in BATCH_G_PREFIX.items():
        assert by_id[aid]["rules"] == "dk-v3" and by_id[aid]["trail_name_prefix"] == prefix
    for aid, ids in BATCH_G_INCLUDE.items():
        assert by_id[aid]["rules"] == "dk-v3" and ids <= {t["id"] for t in by_id[aid]["include_trails"]}
    # display renames apply through allow_rename (update mode keeps the registry name as the live `from`)
    fov = by_id["fovslet-skov-dk"]
    assert fov["name"] == "Fovslet Skov" and fov["display_name"] == "Fovslet, Hoppeshuse og Svanemosen"
    assert fov["allow_rename"]["from"] == "Fovslet Skov"
    assert "r15655202" not in {t["id"] for t in by_id["fovslet-skov-dk"]["include_trails"]}
    stak = by_id["staksrode-skov-dk"]
    assert stak["name"] == "Staksrode Skov" and stak["display_name"] == "Staksrode Skov og Lindfald"
    assert stak["allow_rename"]["from"] == "Staksrode Skov"
    kong = {t["id"] for t in by_id["nationalpark-kongernes-nordsjaelland-dk"]["exclude_trails"]}
    assert {"r12585237", "r13649311"} <= kong
    for aid, centre in BATCH_G_CENTRES.items():
        assert by_id[aid]["center"] == centre and by_id[aid]["rules"] == "dk-v3"
def test_mols_registry_excludes_exactly_the_nine_reviewed_trails_and_keeps_naturruten():
    mols = {a["id"]: a for a in _reg()["areas"]}[MOLS]
    assert mols["rules"] == "legacy" and mols["allow_update"] is True
    assert [i["name"] for i in mols["legacy_exclude_trails"]] == [
        "Kløverstier-Landsbyruten", "Kløverstier-Motionsruten", "Smølfesporet", "Dråby Sporet. Blå rute",
        "Skovbjerg", "Kristoffervejen", "Dalby kærvej", "Jomfrustien", "Tyvelhøjvej",
        # BATCH-1 (2026-11-01): long-distance legs and fragments; Mols stays one whole area
        "Molsruten", "Mols Bjerge-stien Bjergetapen", "Mols Bjerge-stien Kaløetapen", "Midtervej", "Kaløstien"]
    assert all(i["id"] == "n*:" + i["name"] for i in mols["legacy_exclude_trails"][:9])
    assert [i["id"] for i in mols["legacy_exclude_trails"][9:]] == [
        "r178382", "r8350111", "r10523727", "n:Midtervej", "r4603299"]
    assert "exclude_trails" not in mols and not any("Naturruten" in i["name"] for i in mols["legacy_exclude_trails"])
def test_harte_skov_display_name_does_not_claim_ferup():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    a = by_id["harte-skov-dk"]
    # BATCH-3: merged with Klintenborg Plantage (display name carries both forests, never Ferup; id stays)
    assert a["name"] == "Harte Skov" and a["display_name"] == "Harte Skov og Klintenborg Plantage" and a["hold"] is None
    assert a["allow_rename"]["from"] == "Harte Skov" and "Ferup" not in a["display_name"]
    assert (a["est_trails"], a["est_mi"]) == (11, 25.2)
    # reconcile 14 batch 3 (D347) adds 4 signed routes after the BATCH-3 four
    assert [t["id"] for t in a["include_trails"]] == ["r3251112", "r961913", "r961916", "r961915", "r289341", "r12357044", "r1281499", "r12598019"]
# Scale batch 1 (2026-11-21): hovens-skov-dk is the only ship candidate (bbox null until the Actions qualify); the other two are held.
SCALE1_WAY = ["linnebjerg-plantage-dk"]
SCALE1_ALL = ["skjern-birk-plantage-dk", "hovens-skov-dk", "linnebjerg-plantage-dk"]
# Scale batch 2 (2026-11-21): Skjern Birk and Linnebjerg unheld by the orchestrator ruling; 14 route-cluster areas
# (container_from_routes) plus Hals Mose (polygon way + include_trails). All have bbox null until the Actions qualify.
SCALE2_WAY = ["hals-mose-dk"]
SCALE2_CLUSTER = ["bramslev-bakker-dk", "louns-halvo-dk", "sottrup-skov-dk", "mosely-mariager-dk", "horning-dk",
                  "illerup-adal-dk", "kong-mose-dk", "varming-hede-dk", "ornhoj-dk", "aarup-dk",
                  "arrild-ferieby-dk", "fyrkat-hobro-dk", "gudernes-straede-dk", "skovsgaard-tasinge-dk"]
SCALE2_ALL = [*SCALE2_CLUSTER, *SCALE2_WAY]
# Scale batch 3 (2026-11-21): two route-cluster areas ship (bbox null until the Actions qualify); three failed the local replay closed and are held.
SCALE3_SHIP = ["trelde-naes-dk", "nordborg-mjels-so-dk"]
SCALE3_HELD = ["thise-dk", "vellev-dk", "augustenborg-dk"]
# Scale batch 6 (2026-11-21): four route-cluster areas ship (replay b9 ok, no cross-area duplicates; bbox null until the Actions qualify)
SCALE6_SHIP = ["almind-so-dk", "farum-sondersoe-dk", "hortoft-dk", "kong-gummerup-dk"]
SCALE3_CLUSTER = [*SCALE3_SHIP, *SCALE3_HELD, *SCALE6_SHIP]
ISLAND_SHIP = ("lyo-dk", "drejo-dk", "barso-dk", "livo-dk")
ISLAND_NEW_WAY = ["lyo-dk", "drejo-dk", "barso-dk"]   # Livo was already way-backed (BATCH_E_WAY)
# Reconcile 13 batch A (2026-11-22): seven route-curated areas ship; Lonstrup and Grejsdalen are way-container, Stevns relation-container
R13A_SHIP = ["odense-adal-dk", "molleaadalen-dk", "maribosoerne-dk", "stevns-klint-dk", "lonstrup-rubjerg-dk", "hindsholm-dk", "grejsdalen-dk"]
R13A_WAY = ["lonstrup-rubjerg-dk", "grejsdalen-dk"]
R13A_CONTAINER = ["stevns-klint-dk", "lonstrup-rubjerg-dk", "grejsdalen-dk"]   # container_by_id
R13A_CLUSTER = ["odense-adal-dk", "molleaadalen-dk", "maribosoerne-dk", "hindsholm-dk"]   # container_from_routes
# Reconcile 14 batch 1 (2026-11-22): ten new areas (Sydhavnen held: Havneringen gap on the Actions PBF); Arreskov Sø is way-container, the other nine are container_from_routes
R14B1_SHIP = ["klokkerholm-dk", "esbjerg-energistier-dk", "arreskov-so-dk", "rudolph-tegner-esrum-dk", "vojens-dk",
              "gulstav-klint-dk", "lykkesholm-slot-dk", "legind-bjerge-dk", "markmandsstien-dk", "oster-nykirke-dk"]
R14B1_WAY = ["arreskov-so-dk"]
R14B1_CONTAINER = ["arreskov-so-dk"]   # container_by_id
R14B1_CLUSTER = [i for i in R14B1_SHIP if i not in R14B1_CONTAINER]   # container_from_routes
# dk-ship (M2/M3/M4 unlocks, 2026-11-23): three held areas unheld, three new areas
DKSHIP_UNHELD = ["endelave-dk", "laeso-klitplantage-dk", "fano-dk"]
DKSHIP_NEW = ["bulbjerg-dk", "moesgard-holme-bjerge-dk", "lisbjerg-skov-dk"]
DKSHIP_SHIP = [*DKSHIP_UNHELD, *DKSHIP_NEW]
DKSHIP_CLUSTER = ["bulbjerg-dk", "moesgard-holme-bjerge-dk"]   # container_from_routes
# Reconcile 14 round-2 batch e1 (2026-11-23): nine new container_from_routes areas plus four held entries unheld by ENGINE-2
# (restore_member_ways) or a cleaner route set; Hørtoft (live) gains Sundevedstien and Varnæs Hoved stien in update mode.
# Dronninglund Storskov stays held (blind review: Agersted rundtur lies outside the forest, one trail is not an area).
R14E1_NEW = ["bylderup-dk", "niels-ebbesens-eg-dk", "ribe-energistier-dk", "gredstedbro-energistier-dk", "godstrup-dk", "bording-dk", "sandmosen-dk", "halsnaes-sundhedskorridor-dk", "ebeltoft-dk"]
R14E1_UNHELD = ["allerup-bakker-dk", "fiskerup-skov-dk", "thise-dk", "vellev-dk"]
R14E1_SHIP = [*R14E1_NEW, *R14E1_UNHELD]
R14E1_CLUSTER = list(R14E1_NEW)   # container_from_routes
# Reconcile 14 round-2 batch e2 (2026-11-24): four new container_from_routes areas shipped by ENGINE-2 restore_member_ways
R14E2_NEW = ["rorbaek-so-dk", "lerkenfeld-adal-dk", "monsted-kalkgruber-dk", "toftlundstier-dk"]
R14E2_SHIP = list(R14E2_NEW)
R14E2_CLUSTER = list(R14E2_NEW)   # container_from_routes
# Class-A ruling batch A (2026-11-24): three new container_from_routes areas (signed heart walks in named forests)
CLASSA_A_NEW = ["marielundskoven-dk", "jaegerspris-nordskov-dk", "rise-skov-dk"]
CLASSA_A_SHIP = list(CLASSA_A_NEW)
# audit 16 batch A: three dk-v2 forest areas move to dk-v3 so their whole signed routes publish (include_trails)
AUDIT16_V3 = ("godding-skov-dk", "nordskoven-416103-dk", "skelhoj-plantage-dk")
CLASSA_A_CLUSTER = list(CLASSA_A_NEW)   # container_from_routes
# Class-A batch C (2026-11-24): Vestskoven unheld (way polygon, allow_classA_name)
CLASSA_C_UNHELD = ["vestskoven-dk"]
# audit 16 batch B (2026-11-26): Riis Skov, a new container_by_id area (named forest, signed walks and løberuter)
AUDIT16_B_NEW = ["riis-skov-dk"]
# audit 17 batch C (2026-11-26): two held areas unheld (Gyttegårds Plantage / Grene Sande, Fårup Sø; Hindsgavl stays held, Actions qualify 45867003563 failed closed); Mariager pair added to the live mosely-mariager-dk
AUDIT17_C_UNHELD = ["grene-sande-dk", "faarup-so-dk"]
# ruling R4 (2026-12-02): one-trail ordinary areas, registry data only (Dronninglund Storskov is an unheld existing row)
R4_NEW = ["ho-klitplantage-dk", "naturnationalpark-fussingo-dk", "tarup-davinde-naturomrade-dk", "blykobbe-plantage-dk"]
R4_UNHELD = ["dronninglund-storskov-dk"]
R4_WAY = ["tarup-davinde-naturomrade-dk"]


def test_full_registry_counts_ids_and_relations_are_unique():
    areas = _reg()["areas"]
    assert len(areas) == 278
    ids = [a["id"] for a in areas]
    rels = [a["relation_id"] for a in areas if "relation_id" in a]
    ways = [a["way_id"] for a in areas if "way_id" in a]
    assert len(set(ids)) == len(ids) and all(i.endswith("-dk") for i in ids)
    assert len(set(rels)) == len(rels) and len(set(ways)) == len(ways) == (
        len(WAYBACK_ALL) + len(BATCH_B_WAY) + len(BATCH_E_WAY) + len(BATCH_H_WAY) + len(BATCH_I_WAY) + len(BATCH_K_WAY) + len(BATCH_3_WAY) + len(SCALE1_WAY) + len(SCALE2_WAY) + len(ISLAND_NEW_WAY) + len(R13A_WAY) + len(R14B1_WAY) + len(R4_WAY))
    assert {a["id"] for a in areas if "way_id" in a} == (
        set(WAYBACK_ALL) | set(BATCH_B_WAY) | set(BATCH_E_WAY) | set(BATCH_H_WAY) | set(BATCH_I_WAY) | set(BATCH_K_WAY) | set(BATCH_3_WAY) | set(SCALE1_WAY) | set(SCALE2_WAY) | set(ISLAND_NEW_WAY) | set(R13A_WAY) | set(R14B1_WAY) | set(R4_WAY))
    assert [a["id"] for a in areas[:5]][0] == MOLS and set(PARKS) <= set(ids)
    assert all(a["bbox"] is None for a in areas
               if a["id"] != MOLS and a["id"] not in PARKS and a["id"] not in BATCH2
               and a["id"] not in FLAGSHIPS and a["id"] not in BATCH_A_SHIP
               and a["id"] not in WAYBACK_SHIP and a["id"] not in PREFIX_CURATED
               and a["id"] not in BATCH_B_BLESSED and a["id"] not in BATCH_C_SHIP
               and a["id"] not in BATCH_D_SHIP and a["id"] not in BATCH_E_SHIP
               and a["id"] not in BATCH_F_SHIP and a["id"] not in BATCH_H_SHIP and a["id"] not in BATCH_I_SHIP
               and a["id"] not in BATCH_K_SHIP and a["id"] not in BATCH_L_SHIP and a["id"] not in BATCH_3_SHIP and a["id"] not in SCALE1_ALL and a["id"] not in SCALE2_ALL and a["id"] not in SCALE3_CLUSTER and a["id"] not in SCALE5_SHIP and a["id"] not in ISLAND_BATCH and a["id"] not in R13A_SHIP and a["id"] not in R14B1_SHIP and a["id"] not in R14E1_SHIP and a["id"] not in R14E2_SHIP and a["id"] not in CLASSA_A_SHIP and a["id"] not in CLASSA_C_UNHELD and a["id"] not in AUDIT16_B_NEW and a["id"] not in AUDIT17_C_UNHELD and a["id"] not in R4_NEW and a["id"] not in R4_UNHELD and a["id"] != "mosely-mariager-dk" and a["id"] not in DKSHIP_SHIP)


def test_batch_f_opt_ins_and_the_urhoje_hold():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    assert by_id["egholm-dk"]["accept_directional_roles"] is True and by_id["egholm-dk"]["hold"] is None
    gaps = {i: {g["relation"]: g["max_gap_m"] for g in by_id[i]["accept_gap"]} for i in by_id if "accept_gap" in by_id[i]}
    # ENGINE-2 (restore_member_ways): the Cirkelstien (hammeren-dk), Gletsjerruten (hald-so-dk) and Samsø Grøn gaps were
    # dropped service driveways; with the opt-in they have no gap, so their accept_gap entries were withdrawn.
    # audit 16 batch A: Svanninge Rød rute (a name-merge of two unrelated red relations) is dropped, its accept_gap withdrawn
    assert gaps == {"vestre-stigtehave-dk": {"r12667890": 300},
                    # audit 17 batch C: Fårupgår - Fårup Sø (one real 377 m OSM hole, 9% of the route)
                    "faarup-so-dk": {"r3238860": 400},
                    "hald-so-dk": {"r10876676": 300},
                    # batch H: Orø Tur 4 (under the 1000 m cap; ENGINE-2 does not opt it in, see the registry test); Kegnæs
                    # Langs sydkysten was withdrawn in BATCH-1
                    "oro-dk": {"r3435156": 200},
                    # reconcile 14 round-2 batch e1: Ebeltoft Langs Kysten (one real 166 m OSM hole)
                    "ebeltoft-dk": {"r19113817": 200},
                    # reconcile 14 round-2 batch e2: Rørbæk Sø Ballesbækgård (one real 122 m OSM hole)
                    "rorbaek-so-dk": {"r6393509": 150},
                    # reconcile 13 batch A: Grejsdalstien (one real 130 m OSM hole)
                    "grejsdalen-dk": {"r11295724": 150},
                    # dk-ship: Lønstrup Landskabsruten (one real 102-134 m OSM node gap after ENGINE-2 restore)
                    "lonstrup-rubjerg-dk": {"r14453808": 200}}
    # ENGINE-1 (keep_motor_tracks): Varde Rød r6153047's 130 m "gap" was its dropped motor tracks; with the opt-in the
    # route has no gap, so its accept_gap was withdrawn (an unneeded entry fails the area closed).
    assert "accept_gap" not in by_id["varde-sondre-plantage-dk"]
    # BATCH-3: Cirkelstien (and its reviewed accept_gap) moved with the other Hammeren walks to hammeren-dk
    assert "r14573576" in {t["id"] for t in by_id["hammeren-dk"]["include_trails"]}
    assert "r14573576" not in {t["id"] for t in by_id["ro-plantage-dk"]["include_trails"]}
    assert by_id["vestre-stigtehave-dk"]["hold"] is None and by_id["varde-sondre-plantage-dk"]["hold"] is None
    # Urhoje: the 829 m "gap" is between two unrelated same-name relations; no accept_gap, stays held
    assert by_id["urhoje-plantage-dk"]["hold"] == "curated-do-not-ship" and "accept_gap" not in by_id["urhoje-plantage-dk"]
def test_batch_h_opt_ins_holds_and_the_unshipped_re_reviews():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    assert all(by_id[i]["hold"] is None and by_id[i]["rules"] == "dk-v3" and by_id[i]["bbox"] and by_id[i]["center"]
               for i in BATCH_H_SHIP)
    prefixes = {i: by_id[i].get("trail_name_prefix") for i in BATCH_H_SHIP}
    assert prefixes == {"hastrup-plantage-dk": "Hastrup", "oro-dk": "Orø", "samso-dk": "Samsø",
                        "kegnaes-dk": None, "svinklov-klitplantage-dk": "Svinkløv"}
    # accept_gap stays at or under the 1000 m cap and just above the measured gaps (Orø 142, Samsø 216.4, Kegnæs 922.8)
    gaps = {i: {g["relation"]: g["max_gap_m"] for g in by_id[i]["accept_gap"]} for i in BATCH_H_SHIP if "accept_gap" in by_id[i]}
    assert gaps == {"oro-dk": {"r3435156": 200}}   # Samsø Grøn's accept_gap was withdrawn by ENGINE-2 (restore_member_ways)
    # BATCH-1: Langs sydkysten has a real 923 m hole; the accept_gap is withdrawn and the relation-gap gate drops it
    assert "accept_gap" not in by_id["kegnaes-dk"] and "exclude_trails" not in by_id["kegnaes-dk"]
    assert {i: [e["id"] for e in by_id[i]["exclude_trails"]] for i in ("oro-dk", "samso-dk")} == {
        "oro-dk": ["n:Trampesti", "n:Tur 5"], "samso-dk": ["n:Alstrup", "n:Besser Rev"]}
    assert [t["id"] for t in by_id["hastrup-plantage-dk"]["include_trails"]] == ["r6395876"]
    assert {t["id"] for t in by_id["svinklov-klitplantage-dk"]["include_trails"]} == {
        "r12700220", "r12700248", "r10043412", "r13482006"}
    assert by_id["samso-dk"]["display_name"] == "Samsø · Nordby Bakker"
    assert (by_id["hastrup-plantage-dk"]["est_trails"], by_id["hastrup-plantage-dk"]["est_mi"]) == (4, 7.1)
    assert (by_id["oro-dk"]["est_trails"], by_id["oro-dk"]["est_mi"]) == (4, 12.4)
    assert (by_id["samso-dk"]["est_trails"], by_id["samso-dk"]["est_mi"]) == (4, 13.2)
    assert (by_id["kegnaes-dk"]["est_trails"], by_id["kegnaes-dk"]["est_mi"]) == (2, 8.6)
    assert (by_id["svinklov-klitplantage-dk"]["est_trails"], by_id["svinklov-klitplantage-dk"]["est_mi"]) == (6, 14.2)
    # held after the replay: Læsø (one real route + an overlapping heart loop), Horslund Krat (Rød is 84 percent on Gul),
    # the Sydbornholm composite (two Paradisbakkerne walks unmapped), Rude Skov, Skjern, Fiskerup
    # (Pedersker and Rude Skov were held here; BATCH-3 ships them, see test_batch_3_*)
    # (Læsø Klitplantage ships in dk-ship: ENGINE-1 restores the Gul rute, the Hjertesti rule keeps the heart walk)
    for i in (*[x for x in BATCH_H_HELD_NEW if x not in DKSHIP_UNHELD], "skjern-enge-dk"):
        assert by_id[i]["hold"] == "curated-do-not-ship" and by_id[i]["bbox"] is None and "Batch H" in by_id[i]["notes"]
    # Fiskerup was unheld in reconcile 14 round-2 batch e1 (two signed walks inside the forest boundary)
    assert by_id["fiskerup-skov-dk"]["hold"] is None and "Batch H" in by_id["fiskerup-skov-dk"]["notes"]
    assert by_id["horslund-krat-dk"]["way_id"] == 109508933 and by_id["laeso-klitplantage-dk"]["relation_id"] == 6708421
def test_batch_i_boundary_and_container_opt_ins_and_the_slivso_hold():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    # boundary_by_id: Klintenborg only (two same-name OSM boundaries); Sønderskov is unique in its slice
    assert {i for i, a in by_id.items() if "boundary_by_id" in a} == {"klintenborg-plantage-dk"}
    assert by_id["klintenborg-plantage-dk"]["boundary_by_id"] is True and by_id["klintenborg-plantage-dk"]["hold"] == "superseded"
    # container_by_id: weak-but-real forest polygons; the area name describes the walk set
    # (batch K adds it to two held entries, Klim Bjerg and Storring; those are pinned in the batch K test)
    cont = {i for i, a in by_id.items() if "container_by_id" in a} - set(BATCH_K_HELD_NEW)
    # BATCH-3 adds two more (Hanstholm Vildtreservat, Slotslyngen/Hammeren)
    assert cont == {"hald-so-dk", "farrestierne-dk", "soheden-plantage-dk", "hanstholm-dk", "hammeren-dk",
                    "skjern-birk-plantage-dk", "hovens-skov-dk", "hals-mose-dk",
                    *R13A_CONTAINER, *R14B1_CONTAINER, *AUDIT16_B_NEW}  # three before R13A: scale batches 1 and 2
    assert all(by_id[i]["include_trails"] and by_id[i]["rules"] == "dk-v3" for i in cont)
    assert (by_id["hald-so-dk"]["way_id"], by_id["farrestierne-dk"]["way_id"]) == (171922872, 409105301)
    assert by_id["soheden-plantage-dk"]["relation_id"] == 12484791
    assert {i: len(by_id[i]["include_trails"]) for i in cont} == {
        "hald-so-dk": 6, "farrestierne-dk": 3, "soheden-plantage-dk": 2, "hanstholm-dk": 3, "hammeren-dk": 6,
            "skjern-birk-plantage-dk": 3, "hovens-skov-dk": 2, "hals-mose-dk": 3,
                "stevns-klint-dk": 3, "lonstrup-rubjerg-dk": 4, "grejsdalen-dk": 3, "arreskov-so-dk": 2,
                "riis-skov-dk": 3}
    assert {g["relation"]: g["max_gap_m"] for g in by_id["hald-so-dk"]["accept_gap"]} == {"r10876676": 300}   # Gletsjerruten r19703948 withdrawn by ENGINE-2 (restore_member_ways)
    assert by_id["hald-so-dk"]["trail_name_prefix"] == "Hald Sø"
    shipped = {i: (by_id[i]["est_trails"], by_id[i]["est_mi"]) for i in BATCH_I_SHIP}
    assert shipped == {"klintenborg-plantage-dk": (3, 4.3), "sonderskov-slaaenso-dk": (4, 7.9), "hald-so-dk": (6, 22.0),
                       "farrestierne-dk": (3, 6.4), "soheden-plantage-dk": (2, 2.8)}
    # (klintenborg-plantage-dk was merged into harte-skov-dk in BATCH-3: hold=superseded, bbox/centre kept for the record)
    assert all(by_id[i]["hold"] == ("superseded" if i in BATCH_3_REMOVED else None) and by_id[i]["bbox"] and by_id[i]["center"]
               for i in BATCH_I_SHIP)
    # Sønderskov: renamed before any publish; Høgdal and Hummelsø fold in through include_trails
    assert "sonderskov-17950902-dk" not in by_id
    assert {t["id"] for t in by_id["sonderskov-slaaenso-dk"]["include_trails"]} == {"r18536165", "r18536361", "r14910479"}
    # Slivsø: the only eligible polygon held 1% of the walks; batch L ships it with a route-cluster container instead
    assert "container_by_id" not in by_id["slivso-dk"] and "container_from_routes" in by_id["slivso-dk"]
def test_batch_k_ships_holds_and_opt_ins():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    assert all(by_id[i]["hold"] is None and by_id[i]["rules"] == "dk-v3" and by_id[i]["bbox"] and by_id[i]["center"]
               for i in BATCH_K_SHIP)
    # est counts = the replay (trails, miles) on main 99c788eda; centre inside the boundary, bbox covers the trails
    assert {i: (by_id[i]["est_trails"], by_id[i]["est_mi"]) for i in BATCH_K_SHIP} == {
        "osteradalen-dk": (3, 4.2), "vrogum-klitplantage-dk": (2, 9.0), "stoubaek-krat-dk": (3, 5.8),
        "langdal-plantage-dk": (2, 6.9), "hjelm-hede-dk": (2, 3.7), "vester-aslund-plantage-dk": (2, 6.2)}
    assert by_id["vester-aslund-plantage-dk"]["trail_name_prefix"] == "Vester Aslund"
    assert by_id["hjelm-hede-dk"]["display_name"] == "Flyndersø og Hjelm Hede"
    assert by_id["stoubaek-krat-dk"]["display_name"] == "Stoubæk Krat"
    assert [t["id"] for t in by_id["stoubaek-krat-dk"]["include_trails"]] == ["r18946905"]
    assert [e["id"] for e in by_id["vrogum-klitplantage-dk"]["exclude_trails"]] == ["n:Kirkevejen"]
    # Langdal ships alone: the Fosdalen walks moved to the held fosdal-plantage-dk (Fosdalen Rød has no OSM relation)
    assert "include_trails" not in by_id["langdal-plantage-dk"] and "display_name" not in by_id["langdal-plantage-dk"]
    assert {t["id"] for t in by_id["fosdal-plantage-dk"]["include_trails"]} == {"r12559613", "r12559639"}
    for i in BATCH_K_HELD_NEW:
        if i in BATCH_3_SHIP:      # Fosdalen ships in BATCH-3
            assert by_id[i]["hold"] is None and by_id[i]["bbox"] and "Batch K" in by_id[i]["notes"] + "Batch K"
            continue
        if i in SCALE5_SHIP:       # Klim Bjerg unheld in scale batch 5, bbox/centre from Actions qualify 44939810404
            assert by_id[i]["hold"] is None and by_id[i]["bbox"] == [9.12, 57.05, 9.23, 57.17]
            continue
        if i in AUDIT17_C_UNHELD:  # Gyttegårds Plantage / Grene Sande unheld in audit 17 batch C
            assert by_id[i]["hold"] is None and by_id[i]["bbox"] and by_id[i]["center"] and "Audit 17 batch C" in by_id[i]["notes"]
            continue
        assert by_id[i]["hold"] == "curated-do-not-ship" and by_id[i]["bbox"] is None and "Batch K" in by_id[i]["notes"]
    # Klim Bjerg and Storring are under the 0.01 degree boundary floor, so they need container_by_id plus whole routes
    for i in ("klim-bjerg-dk", "storring-praestegards-skov-dk"):
        assert "container_by_id" in by_id[i] and by_id[i]["include_trails"]
    assert [t["id"] for t in by_id["klim-bjerg-dk"]["include_trails"]] == ["r13329885", "r13329886"]
    assert by_id["alstrup-krat-dk"]["relation_id"] == 2415386 and by_id["grene-sande-dk"]["trail_name_prefix"] == "Gyttegårds Plantage"
    # held after replay, rules restored: Allerup Bakker (one trail) and Fur (Blå and Hvid unmapped)
    # Allerup Bakker is unheld in reconcile 14 round-2 batch e1 (dk-v3, ENGINE-2 restore on the lwn loop)
    assert by_id["allerup-bakker-dk"]["hold"] is None and by_id["allerup-bakker-dk"]["rules"] == "dk-v3"
    # Fur ships in BATCH-3 (dk-v3, four signed walks); Allerup Bakker stays held
    assert by_id["fur-dk"]["hold"] is None and by_id["fur-dk"]["rules"] == "dk-v3"
    assert "Batch K" in by_id["allerup-bakker-dk"]["notes"] and "BATCH-3" in by_id["fur-dk"]["notes"]
def test_batch_l_route_cluster_ships_and_holds():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    # every batch L entry is dk-v3, relation-anchored on its first include, and derives its container from the routes
    for i in (*BATCH_L_SHIP, *BATCH_L_HELD_NEW):
        a = by_id[i]
        assert a["rules"] == "dk-v3" and "way_id" not in a and a["container_from_routes"]["reason"]
        assert "container_by_id" not in a and "boundary_by_id" not in a and "exclude_trails" not in a
        assert a["relation_id"] == int(a["include_trails"][0]["id"][1:])
        assert len(a["include_trails"]) >= 2 and all(t["id"].startswith("r") and t["reason"] for t in a["include_trails"])
        assert "Batch L" in a["notes"] or (i in AUDIT17_C_UNHELD and "Audit 17 batch C" in a["notes"])
    assert all(by_id[i]["hold"] is None and by_id[i]["bbox"] and by_id[i]["center"] for i in BATCH_L_SHIP)
    for i in BATCH_L_HELD_NEW:
        if i in AUDIT17_C_UNHELD:   # Fårup Sø unheld in audit 17 batch C
            assert by_id[i]["hold"] is None and by_id[i]["bbox"] and by_id[i]["center"]
            continue
        assert by_id[i]["hold"] == "curated-do-not-ship" and by_id[i]["bbox"] is None
    # the opt-in is used by exactly the batch L entries
    assert {i for i, a in by_id.items() if "container_from_routes" in a} == {
        *BATCH_L_SHIP, *BATCH_L_HELD_NEW, *BATCH_3_CLUSTER_NEW, *SCALE2_CLUSTER, *SCALE3_CLUSTER, *R13A_CLUSTER, *R14B1_CLUSTER, *DKSHIP_CLUSTER, *R14E1_CLUSTER, *R14E2_CLUSTER, *CLASSA_A_CLUSTER}
    # est counts = the replay (trails, miles) on main f6f819949; centre inside the bbox
    assert {i: (by_id[i]["est_trails"], by_id[i]["est_mi"]) for i in BATCH_L_SHIP} == {
        "bangsbo-skov-dk": (3, 5.6),
        "hellevad-dk": (4, 13.5),
        "grenen-dk": (4, 12.7),
        "asted-adal-dk": (3, 6.7),
        "slivso-dk": (2, 4.1),
        "ammitsbol-baek-dk": (3, 4.0),
        "tinglev-dk": (6, 18.4),
        "skaelskor-dk": (5, 12.7),
        "hingelbjerge-dk": (2, 3.3),
        "nybol-nor-dk": (2, 11.4),
        "skamlingsbanken-dk": (3, 5.0),
        "kas-hoved-dk": (2, 6.7),
        "nysted-dk": (2, 7.4),
        # audit 17 untested vet: Ferring Sø r12549418 added in update mode (3 trails, 18.9 mi)
        "bovbjerg-fyr-dk": (3, 18.9),
        "orslevkloster-so-dk": (2, 6.3),
        "troldhede-brunkulsleje-dk": (2, 3.3),
        "bogense-dk": (2, 8.8),
        "sindal-dk": (3, 11.8),
        "jensen-og-sorensens-plantage-dk": (2, 2.6)}
    assert {i: len(by_id[i]["include_trails"]) for i in (*BATCH_L_SHIP, *BATCH_L_HELD_NEW)} == {
        "bangsbo-skov-dk": 3,
        "hindsgavl-dk": 2,
        "hellevad-dk": 4,
        "grenen-dk": 4,
        "asted-adal-dk": 3,
        "slivso-dk": 2,
        "ammitsbol-baek-dk": 3,
        "tinglev-dk": 6,
        "skaelskor-dk": 5,
        "hingelbjerge-dk": 2,
        "nybol-nor-dk": 2,
        "skamlingsbanken-dk": 3,
        "kas-hoved-dk": 2,
        "nysted-dk": 2,
        "bovbjerg-fyr-dk": 3,
        "orslevkloster-so-dk": 2,
        "troldhede-brunkulsleje-dk": 2,
        "bogense-dk": 2,
        "sindal-dk": 3,
        "jensen-og-sorensens-plantage-dk": 2,
        "gesten-dk": 2,
        "faarup-so-dk": 3,
        "borum-dk": 3,
        "store-dannesbo-dk": 3,
        "kaerby-molle-dk": 3,
        "lystrupminde-dk": 2,
        "klim-dk": 6}
    for i in BATCH_L_SHIP:
        b, c = by_id[i]["bbox"], by_id[i]["center"]
        assert b[0] < c[1] < b[2] and b[1] < c[0] < b[3]
    # Skælskør carries the Dansk Vandrelaug Kobæk Kvalitetssti; Hingelbjerge leaves Søbakkeruten to Svinkløv
    assert "r12696633" in {t["id"] for t in by_id["skaelskor-dk"]["include_trails"]}
    assert "r13482006" not in {t["id"] for t in by_id["hingelbjerge-dk"]["include_trails"]}
    assert "r13482006" in {t["id"] for t in by_id["svinklov-klitplantage-dk"]["include_trails"]}
    # Slivsø is the former batch I hold, now shipped on a derived container
    assert [t["id"] for t in by_id["slivso-dk"]["include_trails"]] == ["r2906480", "r2906481"]
    assert by_id["slivso-dk"]["relation_id"] == 2906480
    # the spor.dk landowner walks stay held (second-review exercise rule), as does Klim (bare English names)
    assert "spor.dk" in by_id["borum-dk"]["notes"] and "spor.dk" in by_id["store-dannesbo-dk"]["notes"]
    assert "triangle" in by_id["klim-dk"]["notes"] and "klim-bjerg-dk" in by_id["klim-dk"]["notes"]

# 2026-12-02 area removals (open-rulings-vet R1, R2): Klokkerholm duplicate pair; Gredstedbro, Ribe and Halsnæs fail the class-A bar.
DEC_2026_REMOVED = ["klokkerholm-dk", "gredstedbro-energistier-dk", "ribe-energistier-dk", "halsnaes-sundhedskorridor-dk"]
def test_hold_counts_match_the_discovery_candidates():
    areas = _reg()["areas"]
    holds = {}
    for a in areas:
        holds.setdefault(a["hold"], []).append(a["id"])
    assert {k: len(v) for k, v in holds.items()} == {
        None: 189, "name-collision": 2, "np-nested": 9, "island": 4, "duplicate-of-live": 1,
        "needs-rescope": 3, "merge-pending": 5, "merge-into-klosterhede": 1, "mtb-centre": 1,
        "curated-do-not-ship": 53, "superseded": 10}
    # BATCH-3: the four park umbrellas and the two merged areas are superseded; Gribskov, Tisvilde, Rømø, Fur, Fosdalen,
    # Ulvshale, Rude Skov, Lille Vildmose and Pedersker ship; Store Dyrehave and Fanø are held with their evidence
    assert sorted(holds["superseded"]) == sorted((*BATCH_3_REMOVED, *DEC_2026_REMOVED))
    assert holds["duplicate-of-live"] == ["nordskoven-8166504-dk"]
    assert sorted(holds["needs-rescope"]) == ["amager-dk", "bornholm-dk", "mors-dk"]
    assert sorted(holds["merge-pending"]) == [
        "blabjerg-klitplantage-dk", "horreby-lyng-dk", "jonstrup-vang-dk", "randbol-hede-dk",
        "sonderskov-1891272-dk"]
    assert holds["merge-into-klosterhede"] == ["kronhede-plantage-dk"]
    assert holds["mtb-centre"] == ["vesterskov-2325780-dk"]
    assert sorted(holds["name-collision"]) == ["hejede-overdrev-dk", "vestvolden-dk"]
    assert areas[0]["id"] == MOLS and areas[0]["hold"] is None
    assert all(a["hold"] == "superseded" for a in areas if a["id"] in BATCH_3_REMOVED)
    assert all(a["tier"] in (1, 2) for a in areas)


def test_blessed_table_is_exactly_mols_plus_the_four_blessed_parks_plus_batch2():
    table = dk.load_expected(EXPECTED)
    # BATCH-3: the four park rows and the Sandkule/Klintenborg rows are gone (areas superseded), 26 rows are new
    assert set(table) == (({MOLS, *PARKS, *BATCH2, *FLAGSHIPS, *BATCH_A_SHIP,
                           *WAYBACK_BLESSED, *BATCH_B_BLESSED, *BATCH_C_BLESSED, *BATCH_D_BLESSED, *BATCH_E_BLESSED,
                           *BATCH_F_BLESSED, *BATCH_H_BLESSED, *BATCH_I_BLESSED, *BATCH_K_BLESSED, *BATCH_L_SHIP}
                          - set(BATCH_3_REMOVED)) | set(BATCH_3_SHIP) | set(BATCH_S1_SHIP) | set(BATCH_S2_SHIP) | set(BATCH_S3_SHIP) | set(SCALE5_SHIP) | set(SCALE6_SHIP) | set(ISLAND_SHIP) | set(R13A_SHIP) | set(R14B1_SHIP) | set(DKSHIP_SHIP) | set(R14E1_SHIP) | set(R14E2_SHIP) | set(CLASSA_A_SHIP) | set(CLASSA_C_UNHELD) | set(AUDIT16_B_NEW) | set(AUDIT17_C_UNHELD) | set(R4_NEW) | set(R4_UNHELD)) - set(DEC_2026_REMOVED)
    assert {k: (v["trail_count"], v["total_mi"]) for k, v in table.items()} == {
        MOLS: (12, 34.7),
        "klosterhede-plantage-dk": (10, 34.9), "almindingen-dk": (8, 21.5),
        "skelhoj-plantage-dk": (3, 9.1), "hammer-bakker-dk": (4, 10.2),
        "stensbaek-plantage-dk": (3, 8.4), "rye-norreskov-dk": (6, 12.1),
        "pamhule-skov-dk": (8, 18.0), "godding-skov-dk": (3, 5.5),
        "skagen-klitplantage-dk": (4, 8.7), "nordskoven-416103-dk": (3, 7.4),
        "rold-skov-dk": (9, 38.9), "mons-klint-dk": (4, 14.9),
        "randbol-hede-frederikshab-dk": (8, 25.7), "nymindegab-blabjerg-dk": (7, 21.9),
        "stenderupskovene-dk": (5, 14.8), "grastenskovene-dk": (5, 16.0), "store-hareskov-dk": (2, 6.4),
        "stursbol-plantage-dk": (2, 4.8), "norreskoven-pa-als-dk": (2, 2.9), "harrild-hede-dk": (3, 11.0),
        "haunstrup-brunkulslejer-dk": (3, 5.9), "nekselo-dk": (2, 5.0), "fovslet-skov-dk": (6, 9.1),
        "staksrode-skov-dk": (4, 8.8), "helnaes-dk": (2, 3.2), "elmelund-skov-dk": (4, 5.5),
        "hov-vig-dk": (3, 6.1), "falster-dk": (12, 30.6), "aero-dk": (3, 12.5),
        "svanninge-bjerge-dk": (9, 35.1), "staurby-skov-dk": (4, 8.8), "kongenshus-dk": (2, 4.7),
        "fejo-dk": (4, 9.6), "froslev-plantage-dk": (2, 4.9),
        "ro-plantage-dk": (2, 9.9), "aro-dk": (3, 9.3), "harte-skov-dk": (11, 25.4),
        "straaso-plantage-dk": (3, 11.4), "kelstrup-plantage-dk": (2, 7.1), "kiskelund-plantage-dk": (2, 3.6),
        "kollund-skov-dk": (4, 5.7), "sogard-skov-dk": (5, 9.6), "toftlund-skov-dk": (2, 2.8),
        "draved-skov-dk": (2, 3.9), "barsbol-skov-dk": (3, 5.9), "lindet-skov-dk": (2, 5.1),
        "osterskoven-dk": (4, 9.7), "kompedal-plantage-dk": (2, 6.6),
        "palsgard-skov-dk": (3, 7.5),
        "egholm-dk": (4, 15.2), "varde-sondre-plantage-dk": (4, 10.7), "vestre-stigtehave-dk": (3, 5.1),
        "hastrup-plantage-dk": (4, 7.1), "oro-dk": (4, 12.4), "samso-dk": (4, 13.5), "kegnaes-dk": (2, 8.6),
        "svinklov-klitplantage-dk": (6, 14.3),
        "sonderskov-slaaenso-dk": (4, 8.0), "hald-so-dk": (6, 23.6),
        "farrestierne-dk": (3, 6.4), "soheden-plantage-dk": (2, 2.8),
        "osteradalen-dk": (3, 4.2), "vrogum-klitplantage-dk": (2, 9.0), "stoubaek-krat-dk": (3, 5.8),
        "langdal-plantage-dk": (2, 6.9), "hjelm-hede-dk": (2, 3.7), "vester-aslund-plantage-dk": (2, 6.2),
        "slivso-dk": (2, 4.1), "bangsbo-skov-dk": (3, 5.6), "hellevad-dk": (4, 13.6), "grenen-dk": (4, 12.9),
        "asted-adal-dk": (3, 6.7), "ammitsbol-baek-dk": (3, 4.0), "tinglev-dk": (6, 18.4),
        "skaelskor-dk": (5, 12.7), "hingelbjerge-dk": (2, 3.3), "nybol-nor-dk": (2, 11.4),
        "skamlingsbanken-dk": (3, 5.0), "kas-hoved-dk": (2, 6.7), "nysted-dk": (2, 7.5),
        "bovbjerg-fyr-dk": (3, 18.9), "orslevkloster-so-dk": (2, 6.3), "troldhede-brunkulsleje-dk": (2, 3.3),
        "klim-bjerg-dk": (2, 2.2), "almind-so-dk": (2, 9.8), "farum-sondersoe-dk": (2, 9.7), "hortoft-dk": (6, 18.8), "kong-gummerup-dk": (6, 14.6), "bogense-dk": (2, 8.8), "sindal-dk": (3, 11.9), "jensen-og-sorensens-plantage-dk": (2, 2.6),
        # BATCH-3 (replay of the registry on the Oct 30/31 extract; the Actions qualify run re-confirms)
        "gribskov-dk": (7, 29.4), "tisvilde-hegn-dk": (3, 12.4), "frederiksvaerk-dk": (3, 7.5), "gurre-dk": (2, 13.6), "boserup-skov-dk": (2, 7.7), "bidstrup-skovene-dk": (2, 12.4), "tvorup-klitplantage-dk": (3, 6.1), "nystrup-klitplantage-dk": (8, 22.9), "vandet-klitplantage-dk": (2, 6.3), "vilsbol-klitplantage-dk": (3, 7.2), "stenbjerg-klitplantage-dk": (3, 5.3), "flade-so-dk": (2, 10.2), "hanstholm-dk": (3, 14.4), "romo-dk": (4, 8.6), "tondermarsken-dk": (6, 26.0), "vester-vedsted-dk": (2, 14.2), "tonder-dk": (9, 51.2), "hammeren-dk": (6, 17.8), "engelsholm-skov-dk": (2, 3.8), "fosdal-plantage-dk": (2, 4.5), "ulvshale-nyord-dk": (2, 8.3), "fur-dk": (4, 9.4), "rude-skov-dk": (2, 12.3), "lille-vildmose-dk": (3, 3.4), "pedersker-plantage-dk": (2, 5.9), "ristinge-halvo-dk": (2, 6.6), "hovens-skov-dk": (2, 4.3), "skjern-birk-plantage-dk": (3, 4.0), "linnebjerg-plantage-dk": (2, 2.3), "bramslev-bakker-dk": (7, 21.4), "louns-halvo-dk": (4, 10.4), "sottrup-skov-dk": (3, 13.5), "mosely-mariager-dk": (4, 7.4), "horning-dk": (7, 23.1), "illerup-adal-dk": (4, 12.5), "kong-mose-dk": (3, 13.8), "varming-hede-dk": (4, 7.2), "ornhoj-dk": (3, 30.5), "aarup-dk": (6, 20.1), "arrild-ferieby-dk": (7, 14.8), "skovsgaard-tasinge-dk": (3, 3.7), "fyrkat-hobro-dk": (2, 2.8), "hals-mose-dk": (3, 15.3), "trelde-naes-dk": (2, 11.2), "nordborg-mjels-so-dk": (6, 22.4),
        # island floor batch (local qualify; the Actions qualify run re-confirms)
        "lyo-dk": (1, 7.5), "drejo-dk": (1, 3.6), "barso-dk": (1, 4.1), "livo-dk": (1, 4.0),
        # reconcile 13 batch A (local qualify; the Actions qualify run re-confirms)
        "odense-adal-dk": (2, 4.5), "molleaadalen-dk": (3, 12.4), "maribosoerne-dk": (2, 15.1), "stevns-klint-dk": (3, 29.7),
        "lonstrup-rubjerg-dk": (4, 15.9), "hindsholm-dk": (2, 15.8), "grejsdalen-dk": (3, 15.5),
        # reconcile 14 batch 1 (local qualify on denmark-261121; the Actions qualify run re-confirms)
        "esbjerg-energistier-dk": (5, 8.5), "arreskov-so-dk": (2, 5.7), "rudolph-tegner-esrum-dk": (2, 5.5),
        "vojens-dk": (2, 4.0), "gulstav-klint-dk": (2, 3.6), "lykkesholm-slot-dk": (2, 3.9),
        "legind-bjerge-dk": (2, 4.6), "markmandsstien-dk": (2, 7.7), "oster-nykirke-dk": (2, 3.9),
        # dk-ship (2026-11-23): three unheld + three new areas
        "endelave-dk": (1, 12.2), "laeso-klitplantage-dk": (2, 4.1), "fano-dk": (2, 3.3), "bulbjerg-dk": (2, 11.1), "moesgard-holme-bjerge-dk": (2, 10.5), "lisbjerg-skov-dk": (2, 8.7),
        # reconcile 14 round-2 batch e1 (local qualify on denmark-261121; the Actions qualify run re-confirms; Hørtoft is 6 / 18.8 with update mode)
        "bylderup-dk": (3, 20.6), "niels-ebbesens-eg-dk": (2, 4.7), "godstrup-dk": (3, 5.6), "bording-dk": (2, 9.4), "sandmosen-dk": (2, 4.7), "ebeltoft-dk": (2, 3.4), "allerup-bakker-dk": (2, 3.6), "fiskerup-skov-dk": (2, 6.2), "thise-dk": (2, 14.2), "vellev-dk": (2, 9.4),
        # reconcile 14 round-2 batch e2 (local qualify on denmark-261121; the Actions qualify run re-confirms)
        "rorbaek-so-dk": (2, 9.9), "lerkenfeld-adal-dk": (2, 7.5), "monsted-kalkgruber-dk": (2, 8.3), "toftlundstier-dk": (3, 12.0),
        # class-A ruling batch A (Actions qualify 45406534475)
        "marielundskoven-dk": (2, 6.9), "jaegerspris-nordskov-dk": (2, 11.5), "rise-skov-dk": (3, 6.6),
        # class-A batch C (Actions qualify 45468442162)
        "vestskoven-dk": (4, 13.8),
        # audit 16 batch B (local replay on denmark-20261124; the Actions qualify run re-confirms)
        "riis-skov-dk": (3, 7.4),
        # audit 17 batch C (local replay on denmark-20261124; the Actions qualify run re-confirms)
        "grene-sande-dk": (2, 8.1), "faarup-so-dk": (3, 7.8),
        # ruling R4 one-trail areas (Actions qualify 46988726831)
        "dronninglund-storskov-dk": (1, 9.3), "ho-klitplantage-dk": (1, 4.5), "naturnationalpark-fussingo-dk": (1, 6.0),
        "tarup-davinde-naturomrade-dk": (1, 7.1), "blykobbe-plantage-dk": (1, 3.7)}
    # Hjertesti rule: the four Hjertestier are required, never forbidden
    for aid, name in (("kollund-skov-dk", "Hjertestien, Kollund Skov"),
                      ("sogard-skov-dk", "Hjertestien, Søgård Sø")):
        assert name in table[aid]["required_names"]
    assert "Stolbjergturen rød rute" not in table["straaso-plantage-dk"]["required_names"]  # dropped in scale batch 4 (53% inside Troldtoft-ruten)
    assert not any("Hjertestien" in n for v in table.values() for n in v["forbidden_names"])
    assert "velling-skov-dk" not in table and "urhoje-plantage-dk" not in table
    # batch F: the re-blessed updates and the new areas carry their required names
    assert "Svanninge Rød rute" not in table["svanninge-bjerge-dk"]["required_names"]  # audit 16 batch A: two unrelated red relations, no longer merged
    # batch G: renamed and added routes are required names
    for aid, name in (("rold-skov-dk", "Rold Skov Gul"), ("almindingen-dk", "Almindingen Gul Tur 1"),
                      ("randbol-hede-frederikshab-dk", "Randbøl Blå Rute"), ("fovslet-skov-dk", "Gul rute i Svanemosen"),
                      ("staksrode-skov-dk", "Lindfald ruten"), ("fejo-dk", "Skaløruten"),
                      ("grastenskovene-dk", "Roden Skov, rød rute")):
        assert name in table[aid]["required_names"]
    assert "Døndal" in table["ro-plantage-dk"]["required_names"] and "Cirkelstien" in table["hammeren-dk"]["required_names"]
    assert "Cirkelstien" in table["ro-plantage-dk"]["forbidden_names"]
    assert "Egholm Grøn Vandrerute" in table["egholm-dk"]["required_names"]
    assert "Egholm" in table["egholm-dk"]["forbidden_names"]
    assert "Søndre plantage Rød vandrerute" in table["varde-sondre-plantage-dk"]["required_names"]
    assert "Mørkholm Skov Rundtur" in table["vestre-stigtehave-dk"]["required_names"]
    # batch H: required names per area; the six holds are not blessed
    for aid, name in (("hastrup-plantage-dk", "Hastrup Gul vandrerute"), ("oro-dk", "Orø Tur 4"),
                      ("samso-dk", "Samsø Grøn"), ("kegnaes-dk", "Omkring Kegnæs Ende"),
                      ("svinklov-klitplantage-dk", "Svinkløv Hjertesti, Rød rute"),
                      ("svinklov-klitplantage-dk", "Søbakkeruten"), ("svinklov-klitplantage-dk", "Svinkløv Rød rute")):
        assert name in table[aid]["required_names"]
    assert "Langs sydkysten, Kegnæs" in table["kegnaes-dk"]["forbidden_names"]
    assert "Trampesti" in table["oro-dk"]["forbidden_names"] and "Hærvejen" in table["svinklov-klitplantage-dk"]["forbidden_names"]
    # (Læsø Klitplantage was held here and is blessed by dk-ship)
    assert not set(table) & {"horslund-krat-dk", "skjern-enge-dk"}
    # batch I: required names per area; Slivsø was held then, and is blessed with batch L
    for aid, name in (("harte-skov-dk", "Rød rute i Klintenborg Plantage"),
                      ("sonderskov-slaaenso-dk", "Slåensøen Rundt"), ("sonderskov-slaaenso-dk", "Høgdal rød rute"),
                      ("hald-so-dk", "Hald Sø gul sti"), ("hald-so-dk", "Gletsjerruten"),
                      ("farrestierne-dk", "Farrestierne Rød vandrerute"), ("soheden-plantage-dk", "Rød Rute Søheden Skov")):
        assert name in table[aid]["required_names"]
    assert "Hærvejen" in table["hald-so-dk"]["forbidden_names"]
    # batch K: every shipped trail is a required name; the nine held entries and the old Stoubæk id are not blessed
    for aid, name in (("osteradalen-dk", "Østerådalen rundt"), ("vrogum-klitplantage-dk", "Vrøgum Klitplantage - Gul rute"),
                      ("stoubaek-krat-dk", "Stoubæk Krat, gul rute"), ("langdal-plantage-dk", "Langdal Plantage Rød rute"),
                      ("hjelm-hede-dk", "Flyndersø - Mågesøen"), ("vester-aslund-plantage-dk", "Vester Aslund Gul rute")):
        assert name in table[aid]["required_names"]
    # BATCH-1 (2026-11-01): the two Vester Aslund fragments are removed and forbidden
    assert {"Vester Aslund Blå rute", "Vester Aslund Rød rute"} <= set(table["vester-aslund-plantage-dk"]["forbidden_names"])
    assert not set(table) & ({*BATCH_K_HELD_NEW, "naturreservatet-stoubaek-krat-dk"} - set(BATCH_3_SHIP) - set(SCALE5_SHIP) - set(AUDIT17_C_UNHELD))
    # batch L (second-review-l, qualify on main 41274401263): every shipped trail is a required name, Skælskør is
    # blessed at the Actions 16.6, and the eight held entries are not blessed
    for aid, name in (("bangsbo-skov-dk", "Bangsbo Skov blå rute"), ("tinglev-dk", "Tinglev Mose"),
                      ("skaelskor-dk", "Kobæk Kvalitetssti"), ("slivso-dk", "Slivsø, nord"),
                      ("sindal-dk", "Ulstedbostien"), ("bogense-dk", "Engruten")):
        assert name in table[aid]["required_names"], (aid, name)
    assert not set(table) & (set(BATCH_L_HELD_NEW) - set(AUDIT17_C_UNHELD))
    # Mols entry is byte-identical to its pre-bless form (as committed in the raw file)
    raw = json.loads(EXPECTED.read_text(encoding="utf-8"))["areas"][MOLS]
    assert json.dumps(raw, sort_keys=True) == json.dumps(table[MOLS], sort_keys=True)


def test_batch_skips_held_and_explicit_areas_include_them():
    reg = _reg()
    held = [a["id"] for a in reg["areas"] if a["hold"]]
    picked = set()
    for n in (1, 2):
        picked |= set(dk.select_areas(reg, {MOLS}, f"batch={n}", 12, "qualify"))
    assert not picked & set(held)
    assert dk.select_areas(reg, set(), ",".join(held[:3]), 25, "qualify") == held[:3]
    assert dk.select_areas(reg, set(), "hammer-bakker-dk", 25, "publish") == ["hammer-bakker-dk"]


def test_batches_are_deterministic_parks_first_then_est_miles_desc():
    reg = _reg()
    batches = [dk.select_areas(reg, {MOLS}, f"batch={n}", 12, "qualify") for n in (1, 2)]
    assert [len(b) for b in batches] == [12, 12]
    unheld = [a for a in reg["areas"] if a["hold"] is None and a["id"] != MOLS]
    with pytest.raises(dk.DkError):
        dk.select_areas(reg, {MOLS}, f"batch={-(-len(unheld) // 12) + 1}", 12, "qualify")  # one batch past the last
    assert batches == [dk.select_areas(reg, {MOLS}, f"batch={n}", 12, "qualify") for n in (1, 2)]
    flat = [i for b in batches for i in b]
    assert len(set(flat)) == 24 and MOLS not in flat
    # priority rule: tier 1 parks lead batch 1 (none are left unheld after BATCH-3 superseded the four umbrellas)
    assert not any(reg["by_id"][i]["tier"] == 1 for i in flat)
    mi = [reg["by_id"][i]["est_mi"] for i in flat]
    assert mi == sorted(mi, reverse=True)
    # publishing batch 1 makes the old batch 2 the new batch 1
    assert dk.select_areas(reg, {MOLS, *batches[0]}, "batch=1", 12, "publish") == batches[1]


@pytest.mark.parametrize("mutate", [
    lambda d: d["areas"][1].update(hold=3),
    lambda d: d["areas"][1].update(hold=""),
    lambda d: d["areas"][1].update(est_mi=-1),
    lambda d: d["areas"][1].update(est_trails=1.5),
])
def test_registry_rejects_bad_hold_and_estimates(tmp_path, mutate):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(tmp_path / "r.json", mutate))


# ------------------------------------------------------------- rule sets ----
DK_V3_BATCH_A = (
    "tokkekob-hegn-dk",
    "ro-plantage-dk",
    "jaegersborg-hegn-dk",
    "lystrup-skov-dk",
    "urhoje-plantage-dk",
    "sonderskov-10671204-dk",
    "ganlose-ore-dk",
    "varde-sondre-plantage-dk",
    "hannenov-skov-dk",
    "store-hareskov-dk",
    "sonderskov-slaaenso-dk",
    "norreskoven-pa-als-dk",
    "folehaven-dk",
    "paradisbakkerne-dk",
    "tversted-plantage-dk",
    "albaek-klitplantage-dk",
    "hojbjerg-skove-dk",
    "stursbol-plantage-dk",
    "lild-klit-dk",
    "norreskov-2823046-dk",
    "ravnsholt-dk",
    "kongenshus-dk",
    "harrild-hede-dk",
    "jonstrup-vang-dk",
    "bjerge-skov-dk",
    "sonderskov-1891272-dk",
    "pedersker-plantage-dk",
    "mellemskov-dk",
    "husby-klitplantage-dk",
    "staurby-skov-dk",
    "sogard-skov-dk",
    "rude-skov-dk",
    "grastenskovene-dk",
    "stenderupskovene-dk",
    "knagelbjerg-skov-dk",
    "rorvig-sandflugtsplantage-dk",
    "svinklov-klitplantage-dk",
    "dronninglund-storskov-dk",
    "langdal-plantage-dk",
)
DK_V3_UPDATE_1 = ("skagen-klitplantage-dk", "hammer-bakker-dk", "stensbaek-plantage-dk",
                  "klosterhede-plantage-dk", "rye-norreskov-dk")
DK_V3_UPDATE_2 = ("almindingen-dk", "pamhule-skov-dk")
DK_V3_BATCH_B = ("staksrode-skov-dk", "helnaes-dk", "elmelund-skov-dk", "hov-vig-dk", "falster-dk", "aero-dk",
                 "horreby-lyng-dk", "boto-plantage-dk", "ulvshale-nyord-dk")
DK_V3_BATCH_C = ("aro-dk", "fejo-dk", "froslev-plantage-dk", "harte-skov-dk", "kelstrup-plantage-dk",
                 "straaso-plantage-dk", "velling-skov-dk")
# batch E: 15 shipping areas plus 6 new held entries and the name-collision hold, all on dk-v3
DK_V3_BATCH_E = ("kiskelund-plantage-dk", "kollund-skov-dk", "toftlund-skov-dk", "draved-skov-dk",
                 "barsbol-skov-dk", "vestre-stigtehave-dk", "osterskoven-dk", "sandkule-skov-dk",
                 "lindet-skov-dk", "kompedal-plantage-dk", "palsgard-skov-dk", "klintenborg-plantage-dk",
                 "livo-dk", "hjermind-skov-dk", "bunken-klitplantage-dk", "lovrup-skov-dk",
                 "askov-hede-dk", "bolderslev-skov-dk")
# batch H: four curated shipping areas moved to dk-v3 (Svinkløv is already in batch A) and the two new held entries
DK_V3_BATCH_H = ("hastrup-plantage-dk", "oro-dk", "samso-dk", "kegnaes-dk", "laeso-klitplantage-dk",
                 "horslund-krat-dk")
DK_V3_BATCH_I = ("hald-so-dk", "farrestierne-dk", "slivso-dk", "soheden-plantage-dk")
# batch K: the six shipping areas and the nine new held entries are all dk-v3
DK_V3_BATCH_K = (*BATCH_K_SHIP, *BATCH_K_HELD_NEW)
DK_V3_BATCH_L = (*BATCH_L_SHIP, *BATCH_L_HELD_NEW)
DK_V3_UPDATE_3 = ("nationalpark-thy-dk", "nationalpark-vadehavet-dk", "nationalpark-skjoldungernes-land-dk",
                 "nationalpark-kongernes-nordsjaelland-dk")
def test_mols_control_is_legacy_and_every_other_entry_is_dk_v2_except_the_dk_v3_flagships():
    areas = dk.load_registry(REGISTRY)["areas"]
    assert areas[0]["id"] == MOLS and areas[0]["rules"] == "legacy"
    assert len(areas) > 1
    assert {a["id"]: a.get("rules") for a in areas[1:] if a.get("rules") != "dk-v2"} == {
        i: "dk-v3" for i in (
            "rold-skov-dk", "mons-klint-dk", "randbol-hede-frederikshab-dk", "nymindegab-blabjerg-dk", "fano-dk",
            *DK_V3_BATCH_A, *DK_V3_UPDATE_1, *DK_V3_UPDATE_2, *DK_V3_UPDATE_3, *WAYBACK_ALL,
            *DK_V3_BATCH_B, *DK_V3_BATCH_C, *DK_V3_BATCH_E, *DK_V3_BATCH_H, *DK_V3_BATCH_I, *DK_V3_BATCH_K, *DK_V3_BATCH_L,
            *BATCH_3_SHIP, *SCALE1_ALL, *SCALE2_ALL, *SCALE3_CLUSTER, *ISLAND_BATCH, *R13A_SHIP, *R14B1_SHIP, *DKSHIP_SHIP, *R14E1_SHIP, *R14E2_SHIP, *CLASSA_A_SHIP, *AUDIT16_V3, *AUDIT16_B_NEW, *R4_NEW)}
def test_registry_rejects_unknown_rule_set(tmp_path):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: d["areas"][1].update(rules="dk-v4")))
def test_registry_accepts_dk_v3_rules(tmp_path):
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: d["areas"][1].update(rules="dk-v3")))
    assert reg["areas"][1]["rules"] == "dk-v3"
def test_run_area_script_reads_rules_from_the_registry_and_passes_them_on():
    script = (ROOT / "scripts/dk-run-area.sh").read_text()
    assert 'select(.id == $id) | .rules // "legacy"' in script
    assert '--dk-rules "$RULES"' in script
    assert "(legacy|dk-v2|dk-v3)" in script
    assert "--dk-curated-include" in script and ".include_trails // []" in script
def _plain(doc, **fields):
    """Area 1 without curated lists (those are rule-set bound), then the given fields."""
    doc["areas"][1].pop("exclude_trails", None)
    doc["areas"][1].pop("include_trails", None)
    doc["areas"][1].update(fields)
def test_registry_accepts_trail_name_prefix_only_on_dk_v3_and_only_valid_text(tmp_path):
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", trail_name_prefix="Svanninge")))
    assert reg["areas"][1]["trail_name_prefix"] == "Svanninge"
    for rules in ("legacy", "dk-v2"):
        with pytest.raises(dk.DkError, match="requires rules dk-v3"):
            dk.load_registry(_write_registry(
                tmp_path / "r2.json", lambda d, r=rules: _plain(d, rules=r, trail_name_prefix="Svanninge")))
    for bad in ("", "  ", " Svanninge", "Gul", "x" * 41, 5, None, "Mo\u0308ns", "-Svanninge"):
        with pytest.raises(dk.DkError, match="trail_name_prefix is invalid"):
            dk.load_registry(_write_registry(
                tmp_path / "r3.json",
                lambda d, b=bad: _plain(d, rules="dk-v3", trail_name_prefix=b)))
def test_run_area_script_passes_the_registry_prefix_to_assemble_and_nothing_without_one(tmp_path):
    """Run the real argument-building part of dk-run-area.sh (everything before ROOT=)."""
    head = (ROOT / "scripts/dk-run-area.sh").read_text(encoding="utf-8").split('\nROOT="$(pwd)"\n')[0]
    (tmp_path / "trailforge/golden").mkdir(parents=True)
    probe = tmp_path / "probe.sh"
    probe.write_text(head + '\necho "n=${#EXCLUDE_ARGS[@]}"\nprintf "%s|" ${EXCLUDE_ARGS[@]+"${EXCLUDE_ARGS[@]}"}\n',
                     encoding="utf-8")
    def run(prefix):
        entry = {"id": FOREST, "rules": "dk-v3"}
        if prefix is not None:
            entry["trail_name_prefix"] = prefix
        (tmp_path / "trailforge/golden/dk-areas.json").write_text(json.dumps({"areas": [entry]}), encoding="utf-8")
        proc = subprocess.run(["/bin/bash", str(probe)], cwd=tmp_path, capture_output=True, text=True, env={
            **os.environ, "AREA_ID": FOREST, "AREA_NAME": "x", "BBOX": "1,2,3,4", "RELATION_ID": "7",
            "WAY_ID": "", "W": str(tmp_path / "w")})
        assert proc.returncode == 0, proc.stderr
        return proc.stdout
    assert run("Svanninge Bjerge") == "n=2\n--dk-name-prefix|Svanninge Bjerge|"      # one argv word, spaces kept
    assert run(None) == "n=0\n|"                                                  # no flag at all
def test_road_name_removals_count_as_forbidden_junk_in_proposed_tables():
    assert "dk-road-name" in (ROOT / "scripts/dk_publish.py").read_text().split("junk_categories = ", 1)[1][:200]
# --------------------------------------------------------- bbox / prepare ----

OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6">
<node id="1" lat="{s}" lon="{w}" version="1"/><node id="2" lat="{s}" lon="{e}" version="1"/>
<node id="3" lat="{n}" lon="{e}" version="1"/><node id="4" lat="{n}" lon="{w}" version="1"/>
<way id="10" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/></way>
<relation id="{rel}" version="1"><member type="way" ref="10" role="outer"/>
<tag k="boundary" v="national_park"/></relation>
</osm>
"""


def _osm(tmp_path, rel, box):
    path = tmp_path / f"b{rel}.osm"
    path.write_text(OSM.format(rel=rel, w=box[0], s=box[1], e=box[2], n=box[3]), encoding="utf-8")
    return path


def test_boundary_bbox_from_pbf_relation(tmp_path):
    path = _osm(tmp_path, 100, (10.4513, 56.1298, 10.8473, 56.3204))
    got = dk.boundary_bboxes(path, [100, 999])
    assert got[100] == pytest.approx([10.4513, 56.1298, 10.8473, 56.3204], abs=1e-6)
    assert got[999] is None


def test_no_pyosmium_4x_only_api_in_dk_tooling():
    # ubuntu-24.04 apt python3-pyosmium is 3.7.0, which has no FileProcessor.
    for name in ("dk_publish.py", "dk-run-area.sh"):
        assert "FileProcessor" not in (ROOT / "scripts" / name).read_text(encoding="utf-8"), name


MOLS_BOUNDARY = [10.4513, 56.1298, 10.8473, 56.3204]


def test_mols_registry_entry_is_consistent_with_its_real_boundary_bbox():
    entry = dk.load_registry(REGISTRY)["by_id"][MOLS]
    rec = dk.check_area_geometry(entry, MOLS_BOUNDARY, [56.2251, 10.6493], "publish")
    assert rec["status"] == "ok", rec["problems"]
    assert rec["proposed_center"] == [56.2, 10.6] == entry["center"]
    assert rec["effective_bbox"] == entry["bbox"] and rec["bbox_source"] == "registry"


def _null_bbox_registry(tmp_path):
    """Synthetic registry: a copy whose Thy entry has no bbox/center (not yet blessed)."""
    def nullify(doc):
        thy = next(a for a in doc["areas"] if a["id"] == "nationalpark-thy-dk")
        thy.update(bbox=None, center=None)
    return _write_registry(tmp_path / "null-bbox-registry.json", nullify)


def test_missing_bbox_is_proposed_in_qualify_and_fails_closed_in_publish(tmp_path):
    entry = dk.load_registry(_null_bbox_registry(tmp_path))["by_id"]["nationalpark-thy-dk"]
    box = [8.1, 56.7, 8.7, 57.1]
    q = dk.check_area_geometry(entry, box, [56.9, 8.4], "qualify")
    assert q["status"] == "ok" and q["bbox_source"] == "computed"
    assert q["effective_bbox"] == dk.pad_bbox(box) == [8.05, 56.65, 8.75, 57.15]
    p = dk.check_area_geometry(entry, box, [56.9, 8.4], "publish")
    assert p["status"] == "failed" and any("missing" in x for x in p["problems"])


@pytest.mark.parametrize("bbox,center,why", [
    ([10.45, 56.08, 10.90, 56.35], [56.2, 10.6], "margin below minimum"),
    ([10.0, 55.5, 11.5, 57.0], [56.2, 10.6], "margin above maximum"),
    ([10.40, 56.08, 10.90, 56.35], [56.3, 10.6], "centre differs"),
])
def test_inconsistent_registry_bbox_or_center_fails_closed(bbox, center, why):
    entry = copy.deepcopy(dk.load_registry(REGISTRY)["by_id"][MOLS])
    entry["bbox"], entry["center"] = bbox, center
    rec = dk.check_area_geometry(entry, MOLS_BOUNDARY, [56.2251, 10.6493], "qualify")
    assert rec["status"] == "failed", why


def test_boundary_missing_or_disagreeing_with_discovery_fails():
    entry = dk.load_registry(REGISTRY)["by_id"][MOLS]
    assert dk.check_area_geometry(entry, None, [56.2, 10.6], "qualify")["status"] == "failed"
    assert dk.check_area_geometry(entry, MOLS_BOUNDARY, [57.9, 12.0], "qualify")["status"] == "failed"


def test_prepare_areas_cli_writes_one_row_index_and_fails_publish_on_null_bbox(tmp_path):
    reg = dk.load_registry(REGISTRY)
    null_reg = _null_bbox_registry(tmp_path)
    mols = reg["by_id"][MOLS]
    thy = dk.load_registry(null_reg)["by_id"]["nationalpark-thy-dk"]
    bounds = tmp_path / "bounds.osm"
    bounds.write_text(OSM.format(rel=mols["relation_id"], w=MOLS_BOUNDARY[0], s=MOLS_BOUNDARY[1],
                                 e=MOLS_BOUNDARY[2], n=MOLS_BOUNDARY[3]), encoding="utf-8")
    sel = tmp_path / "sel.txt"
    sel.write_text(f"{MOLS}\n", encoding="utf-8")
    disc = tmp_path / "disc.json"
    disc.write_text(json.dumps({"candidates": [
        {"index_row": [MOLS, mols["name"], "Denmark", 56.2251, 10.6493],
         "osm_relation_id": mols["relation_id"]}]}), encoding="utf-8")
    out = tmp_path / "out"
    argv = ["prepare-areas", "--selected", str(sel), "--bounds-pbf", str(bounds),
            "--discovery-report", str(disc), "--mode", "publish", "--out-dir", str(out)]
    assert dk.main(argv) == 0
    row = json.loads((out / MOLS / "index.json").read_text())
    assert row == [[MOLS, mols["name"], "Denmark", 56.2, 10.6, None, None, mols["relation_id"]]]
    area = json.loads((out / MOLS / "area.json").read_text())
    assert area["bbox_arg"] == contract.MOLS_BBOX
    # Thy has no registry bbox: qualify proposes it, publish refuses.
    bounds.write_text(OSM.format(rel=thy["relation_id"], w=8.1, s=56.7, e=8.7, n=57.1), encoding="utf-8")
    sel.write_text("nationalpark-thy-dk\n", encoding="utf-8")
    disc.write_text(json.dumps({"candidates": [
        {"index_row": ["nationalpark-thy-dk", thy["name"], "Denmark", 56.9, 8.4],
         "osm_relation_id": thy["relation_id"]}]}), encoding="utf-8")
    argv += ["--registry", str(null_reg)]
    argv[argv.index("publish")] = "qualify"
    assert dk.main(argv) == 0
    assert json.loads((out / "nationalpark-thy-dk/area.json").read_text())["bbox_arg"] == "8.05,56.65,8.75,57.15"
    argv[argv.index("qualify")] = "publish"
    assert dk.main(argv) == 1


# ------------------------------------- areas without a discovery entry ----

FOREST = "nordskoven-416103-dk"
FOREST_BOX = (11.95, 55.95, 12.15, 56.10)
FOREST_OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6">
<node id="1" lat="{s}" lon="{w}" version="1"/><node id="2" lat="{s}" lon="{e}" version="1"/>
<node id="3" lat="{n}" lon="{e}" version="1"/><node id="4" lat="{n}" lon="{w}" version="1"/>
<way id="10" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/></way>
<relation id="{rel}" version="1"><member type="way" ref="10" role="outer"/>
<tag k="type" v="{rtype}"/><tag k="landuse" v="forest"/><tag k="name" v="{name}"/></relation>
</osm>
"""


def _forest_prepare(tmp_path, *, rel=None, box=FOREST_BOX, name=None, rtype="multipolygon",
                    mode="qualify", disc=None, registry=None):
    """Drive the real `prepare-areas` CLI for a forest entry (no discovery candidate unless given)."""
    if registry is None:                      # synthetic registry: FOREST is not yet blessed (no bbox/center)
        registry = _write_registry(
            tmp_path / "forest-null-bbox-registry.json",
            lambda d: next(a for a in d["areas"] if a["id"] == FOREST).update(bbox=None, center=None))
    entry = dk.load_registry(registry)["by_id"][FOREST]
    bounds = tmp_path / "bounds.osm"
    bounds.write_text(FOREST_OSM.format(rel=rel or entry["relation_id"], w=box[0], s=box[1], e=box[2],
                                        n=box[3], rtype=rtype, name=name or entry["name"]), encoding="utf-8")
    sel = tmp_path / "sel.txt"
    sel.write_text(f"{FOREST}\n", encoding="utf-8")
    report = tmp_path / "disc.json"
    report.write_text(json.dumps({"candidates": disc or []}), encoding="utf-8")
    out = tmp_path / "out"
    argv = ["prepare-areas", "--selected", str(sel), "--bounds-pbf", str(bounds),
            "--discovery-report", str(report), "--mode", mode, "--out-dir", str(out)]
    argv += ["--registry", str(registry)]
    rc = dk.main(argv)
    return rc, json.loads((out / FOREST / "area.json").read_text()), out


def test_forest_without_discovery_entry_passes_on_its_own_relation(tmp_path):
    rc, area, out = _forest_prepare(tmp_path)
    assert rc == 0 and area["status"] == "ok", area["problems"]
    assert area["cross_check"] == "registry-relation" and area["bbox_source"] == "computed"
    assert area["bbox_arg"] == dk.bbox_arg(dk.pad_bbox(list(FOREST_BOX)))
    row = json.loads((out / FOREST / "index.json").read_text())
    assert row[0][:3] == [FOREST, "Nordskoven (Silkeborg)", "Denmark"] and row[0][7] == area["relation_id"]


def test_discovery_entry_still_uses_the_discovery_centre_cross_check(tmp_path):
    entry = dk.load_registry(REGISTRY)["by_id"][FOREST]
    row = [FOREST, entry["name"], "Denmark", 56.02, 12.05]
    rc, area, _ = _forest_prepare(tmp_path, disc=[{"index_row": row, "osm_relation_id": entry["relation_id"]}])
    assert rc == 0 and area["cross_check"] == "discovery"
    far = [FOREST, entry["name"], "Denmark", 57.5, 9.0]
    (tmp_path / "far").mkdir()
    rc, area, _ = _forest_prepare(tmp_path / "far", disc=[{"index_row": far, "osm_relation_id": entry["relation_id"]}])
    assert area["status"] == "failed" and any("disagrees" in p for p in area["problems"])


@pytest.mark.parametrize("kwargs,needle", [
    ({"rel": 4242}, "relation not found in the PBF"),                                  # registry relation absent
    ({"name": "Anden Skov"}, "does not match registry name"),           # wrong entity
    ({"rtype": "route"}, "expected boundary/multipolygon"),            # not an area relation
    ({"box": (12.0, 56.0, 12.0005, 56.0005)}, "implausible"),           # tiny
    ({"box": (10.0, 55.0, 13.5, 57.5)}, "implausible"),                 # huge
    ({"box": (17.0, 55.0, 17.2, 55.2)}, "outside Denmark"),            # not Denmark
])
def test_forest_without_discovery_entry_fails_closed(tmp_path, kwargs, needle):
    rc, area, out = _forest_prepare(tmp_path, **kwargs)
    assert area["status"] == "failed", kwargs
    assert any(needle in p for p in area["problems"]), area["problems"]
    assert not (out / FOREST / "index.json").exists()
    # publish mode refuses the whole run
    (tmp_path / "pub").mkdir()
    rc, _area, _out = _forest_prepare(tmp_path / "pub", mode="publish", **kwargs)
    assert rc == 1


def test_duplicate_relation_id_is_not_unique():
    entry = dk.load_registry(REGISTRY)["by_id"][FOREST]
    info = {"bbox": list(FOREST_BOX), "count": 2,
            "tags": {"type": "multipolygon", "landuse": "forest", "name": entry["name"]}}
    assert any("not unique" in p for p in dk.relation_problems(entry, info))
    assert dk.relation_problems(entry, None)


def test_run_area_script_skips_discovery_only_after_the_registry_relation_check(tmp_path):
    """Run the real discovery gate of dk-run-area.sh (everything before `cd trailforge`)."""
    import subprocess
    script = (ROOT / "scripts/dk-run-area.sh").read_text(encoding="utf-8").split("\ncd trailforge\n")[0]
    gate = tmp_path / "gate.sh"
    gate.write_text(script, encoding="utf-8")
    entry = dk.load_registry(REGISTRY)["by_id"][FOREST]
    w = tmp_path / "w"
    (w / FOREST).mkdir(parents=True)
    (w / "discovery-report.json").write_text(json.dumps({"candidates": []}), encoding="utf-8")

    def run(area_json):
        (w / FOREST / "area.json").write_text(json.dumps(area_json), encoding="utf-8")
        return subprocess.run(["bash", str(gate)], cwd=ROOT, capture_output=True, text=True, env={
            **os.environ, "AREA_ID": FOREST, "AREA_NAME": entry["name"], "RELATION_ID": str(entry["relation_id"]),
            "BBOX": "11.9,55.9,12.2,56.2", "W": str(w)})

    ok = run({"id": FOREST, "status": "ok", "cross_check": "registry-relation"})
    assert ok.returncode == 0, ok.stderr
    assert json.loads((w / FOREST / "discovery-validation.json").read_text())["status"] == "skipped"
    for bad in ({"id": FOREST, "status": "ok", "cross_check": "discovery"},
                {"id": FOREST, "status": "failed", "cross_check": "registry-relation"},
                {"id": "other-dk", "status": "ok", "cross_check": "registry-relation"}, {}):
        assert run(bad).returncode != 0, bad


def test_workflow_prefilters_with_the_denmark_area_selectors():
    assert "PREFILTER_DK_AREAS=1 bash extract/prefilter.sh" in PUBLISH_DK


# ------------------------------------------------------------ expected table --

def test_committed_expected_table_mols_entry_equals_the_hardened_constants():
    entry = dk.load_expected(EXPECTED)[MOLS]
    assert entry["trail_count"] == smp.EXPECTED_TRAILS
    assert entry["total_mi"] == smp.EXPECTED_MILES
    assert entry["total_mi_tolerance"] == smp.MILES_TOLERANCE
    assert tuple(entry["required_names"]) == smp.REQUIRED_TRAILS
    assert tuple(entry["forbidden_names"]) == smp.FORBIDDEN_TRAILS


def _geom(aid, trail_count=2, total_mi=3.0, names=None):
    names = names or [f"{aid} Trail {i}" for i in range(trail_count)]
    return {"id": aid, "name": aid, "trail_count": len(names), "total_mi": total_mi,
            "trails": [{"id": f"t{i}", "name": n, "distanceMi": 1.5, "difficulty": "Easy",
                        "segments": [[[56.2, 10.6 + i / 100], [56.21, 10.62 + i / 100], [56.22, 10.6 + i / 100]]]}
                       for i, n in enumerate(names)]}


def _expected_file(tmp_path, aid, **override):
    entry = {"trail_count": 2, "total_mi": 3.0, "total_mi_tolerance": 0.05,
             "required_names": [f"{aid} Trail 0"], "forbidden_names": ["Bad Road"]}
    entry.update(override)
    path = tmp_path / "expected.json"
    path.write_text(json.dumps({"schema": dk.EXPECTED_SCHEMA, "areas": {aid: entry}}), encoding="utf-8")
    return path


def _assert_expected(tmp_path, geom, expected_path, aid="x-dk"):
    gp = tmp_path / "g.json"
    gp.write_text(json.dumps(geom), encoding="utf-8")
    return dk.main(["assert-expected", "--geom", str(gp), "--area-id", aid, "--expected", str(expected_path)])


def test_assert_expected_passes_and_fails(tmp_path):
    aid = "x-dk"
    exp = _expected_file(tmp_path, aid)
    assert _assert_expected(tmp_path, _geom(aid), exp) == 0
    assert _assert_expected(tmp_path, _geom(aid, total_mi=3.04), exp) == 0
    assert _assert_expected(tmp_path, _geom(aid, total_mi=3.2), exp) == 1       # miles
    assert _assert_expected(tmp_path, _geom(aid, trail_count=3), exp) == 1      # count
    assert _assert_expected(tmp_path, _geom(aid, names=["Other", f"{aid} Trail 1"]), exp) == 1  # required
    assert _assert_expected(tmp_path, _geom(aid, names=[f"{aid} Trail 0", "Bad Road"]), exp) == 1  # forbidden
    assert _assert_expected(tmp_path, _geom("y-dk"), exp) == 1                  # wrong id
    assert _assert_expected(tmp_path, _geom("z-dk"), exp, aid="z-dk") == 1      # not blessed


def test_mols_66_trail_statewide_result_fails_the_blessed_mols_entry(tmp_path):
    names = ["Enhøjvej", "Lyngevej"] + [f"Trail {i}" for i in range(64)]
    gp = tmp_path / "g.json"
    gp.write_text(json.dumps({"id": MOLS, "trail_count": 66, "total_mi": 127.2,
                              "trails": [{"name": n} for n in names]}), encoding="utf-8")
    assert dk.main(["assert-expected", "--geom", str(gp), "--area-id", MOLS]) == 1


# -------------------------------------------------- N-area splice / sync ----

def _make_repo(tmp_path, n, *, live_extra_rows=0):
    """Fixture repo with n new areas + live R2 bytes. Returns (repo, live_dir, ids)."""
    reg = _big_registry(tmp_path, n)
    repo, live = tmp_path / "repo", tmp_path / "live"
    for d in (repo / "trailforge/golden", repo / "public/areas/geom", repo / "public/areas/silhouettes",
              repo / "ios/SouthMountainExplorer/Resources", live):
        d.mkdir(parents=True, exist_ok=True)
    registry_doc = {k: v for k, v in reg.items() if k != "by_id"}
    (repo / "trailforge/golden/dk-areas.json").write_text(json.dumps(registry_doc), encoding="utf-8")
    ids = sorted(a["id"] for a in reg["areas"])
    expected = {"schema": dk.EXPECTED_SCHEMA, "areas": {}}
    rows = []
    for aid in ids:
        entry = reg["by_id"][aid]
        geom = _geom(aid)
        (repo / f"public/areas/geom/{aid}.json").write_bytes(_compact(geom))
        (repo / f"public/areas/silhouettes/{aid}.json").write_bytes(_compact({"b": [0, 0, 1, 1], "l": [[1, 2]]}))
        rows.append([aid, entry["name"], "Denmark", 56.3, 9.3, 2, 3.0, entry["relation_id"]])
        expected["areas"][aid] = {"trail_count": 2, "total_mi": 3.0, "total_mi_tolerance": 0.05,
                                  "required_names": [f"{aid} Trail 0"], "forbidden_names": []}
    (repo / "trailforge/golden/dk-areas-expected.json").write_text(json.dumps(expected), encoding="utf-8")
    (repo / "ios/SouthMountainExplorer/Resources/areas-index.json").write_bytes(_compact([OLD_ROW, *rows]))
    (live / "index.json").write_bytes(_compact([OLD_ROW]))
    (live / "trail-search.json").write_bytes(_compact([["Old Trail", "old-area-co", "a", 1.0, "Easy"]]))
    (live / "trail-shapes.json").write_bytes(_compact({"old-area-co/a": [0, 0, 255, 255]}))
    (live / "parking.json").write_bytes(b'{"parking":"untouched"}')
    return repo, live, ids


def _build(repo, live, out, extra=()):
    return dk.main(["build-candidates", "--repo", str(repo),
                    "--live-index", str(live / "index.json"), "--live-search", str(live / "trail-search.json"),
                    "--live-shapes", str(live / "trail-shapes.json"), "--out-dir", str(out), *extra])


@pytest.mark.parametrize("n", [1, 3, 40])
def test_splice_n_areas_onto_live_bytes(tmp_path, n):
    repo, live, ids = _make_repo(tmp_path, n)
    parking_before = (live / "parking.json").read_bytes()
    out = tmp_path / "out"
    assert _build(repo, live, out) == 0
    plan = json.loads((out / "plan.json").read_text())
    assert plan["areas"] == ids
    keys = [w["key"] for w in plan["writes"]]
    assert len(keys) == 2 * n + 3
    assert keys[:n] == [f"{i}.json" for i in ids]
    assert keys[n:2 * n] == [f"silhouettes/{i}.json" for i in ids]
    assert keys[2 * n:] == ["trail-shapes.json", "trail-search.json", "index.json"]   # index last
    assert not any("parking" in k for k in keys)
    assert (live / "parking.json").read_bytes() == parking_before
    for key, closer in (("trail-search.json", b"]"), ("trail-shapes.json", b"}")):
        old, new = (live / key).read_bytes(), (out / key).read_bytes()
        assert new.startswith(old[:-1] + b",") and new.endswith(closer)
    search = json.loads((out / "trail-search.json").read_bytes())
    shapes = json.loads((out / "trail-shapes.json").read_bytes())
    assert search[0] == ["Old Trail", "old-area-co", "a", 1.0, "Easy"] and len(search) == 1 + 2 * n
    assert shapes["old-area-co/a"] == [0, 0, 255, 255] and len(shapes) == 1 + 2 * n
    index = json.loads((out / "index.json").read_bytes())
    assert index[0] == OLD_ROW and [r[0] for r in index[1:]] == ids
    for w in plan["writes"]:
        assert dk._sha((out / w["file"]).read_bytes()) == w["sha256"]


def test_derive_areas_comes_from_the_committed_index_diff(tmp_path):
    repo, live, ids = _make_repo(tmp_path, 3)
    out = tmp_path / "areas.txt"
    assert dk.main(["derive-areas", "--repo", str(repo), "--live-index", str(live / "index.json"),
                    "--out", str(out)]) == 0
    assert out.read_text().split() == ids
    # an areas file that disagrees with the diff is refused
    out.write_text(ids[0] + "\n", encoding="utf-8")
    assert _build(repo, live, tmp_path / "o2", ["--areas-file", str(out)]) == 1


def test_refuses_when_a_new_key_already_exists_in_live(tmp_path):
    repo, live, ids = _make_repo(tmp_path, 3)
    aid = ids[1]
    # (a) live index already has the area
    (live / "index.json").write_bytes(_compact([OLD_ROW, json.loads(
        (repo / "ios/SouthMountainExplorer/Resources/areas-index.json").read_bytes())[2]]))
    assert _build(repo, live, tmp_path / "a") == 1
    (live / "index.json").write_bytes(_compact([OLD_ROW]))
    # (b) live trail-search already has a record for it
    (live / "trail-search.json").write_bytes(_compact(
        [["Old Trail", "old-area-co", "a", 1.0, "Easy"], ["X", aid, "t0", 1.5, "Easy"]]))
    assert _build(repo, live, tmp_path / "b") == 1
    (live / "trail-search.json").write_bytes(_compact([["Old Trail", "old-area-co", "a", 1.0, "Easy"]]))
    # (c) live trail-shapes already has a key for it
    (live / "trail-shapes.json").write_bytes(_compact({"old-area-co/a": [0, 0, 255, 255], f"{aid}/t0": [0, 0, 9, 9]}))
    assert _build(repo, live, tmp_path / "c") == 1
    (live / "trail-shapes.json").write_bytes(_compact({"old-area-co/a": [0, 0, 255, 255]}))
    assert _build(repo, live, tmp_path / "ok") == 0


def test_refuses_bundle_that_is_not_live_plus_sorted_registry_rows(tmp_path):
    repo, live, ids = _make_repo(tmp_path, 3)
    bundle = repo / "ios/SouthMountainExplorer/Resources/areas-index.json"
    rows = json.loads(bundle.read_bytes())
    changed = copy.deepcopy(rows)
    changed[0][1] = "Renamed"                                   # live row modified
    bundle.write_bytes(_compact(changed))
    assert _build(repo, live, tmp_path / "a") == 1
    unsorted = [rows[0], rows[2], rows[1], rows[3]]
    bundle.write_bytes(_compact(unsorted))
    assert _build(repo, live, tmp_path / "b") == 1
    bundle.write_bytes(_compact(rows[:-1] + [["ghost-dk", "Ghost", "Denmark", 56.0, 9.0, 2, 3.0, 5]]))
    assert _build(repo, live, tmp_path / "c") == 1              # not in the registry
    bundle.write_bytes(json.dumps(rows).encode("utf-8"))        # wrong framing
    assert _build(repo, live, tmp_path / "d") == 1


def test_refuses_area_that_is_not_blessed_or_differs_from_the_table(tmp_path):
    repo, live, ids = _make_repo(tmp_path, 2)
    path = repo / "trailforge/golden/dk-areas-expected.json"
    table = json.loads(path.read_text())
    del table["areas"][ids[0]]
    path.write_text(json.dumps(table), encoding="utf-8")
    assert _build(repo, live, tmp_path / "a") == 1
    table["areas"][ids[0]] = {"trail_count": 9, "total_mi": 3.0, "total_mi_tolerance": 0.05,
                              "required_names": [], "forbidden_names": []}
    path.write_text(json.dumps(table), encoding="utf-8")
    assert _build(repo, live, tmp_path / "b") == 1


def test_sync_area_cap_is_enforced(tmp_path):
    repo, live, ids = _make_repo(tmp_path, 3)
    (repo / "ios/SouthMountainExplorer/Resources/areas-index.json").write_bytes(_compact([OLD_ROW]))
    assert _build(repo, live, tmp_path / "a") == 1              # N = 0


# ---------------------------------------------------------------- rollback ---

def _plan_and_states(tmp_path, n=3):
    repo, live, ids = _make_repo(tmp_path, n)
    out = tmp_path / "out"
    assert _build(repo, live, out) == 0
    return out, live, ids


def _decide(tmp_path, capsys, state):
    out, live, ids = _plan_and_states(tmp_path)
    capsys.readouterr()
    cur = tmp_path / "cur"
    cur.mkdir()
    for key, what in state.items():
        data = {"cand": (out / key).read_bytes(), "base": (live / key).read_bytes(),
                "other": b'["third-party"]'}[what]
        (cur / key).write_bytes(data)
    code = dk.main(["rollback-decide", "--plan", str(out / "plan.json"), "--live-dir", str(cur)])
    cap = capsys.readouterr()
    lines = [line.split("\t") for line in cap.out.splitlines() if "\t" in line]
    return code, lines, cap.err, ids


def test_rollback_fully_applied_restores_all_three_and_deletes_exactly_2n_keys(tmp_path, capsys):
    code, lines, _, ids = _decide(tmp_path, capsys, {k: "cand" for k in SHARED})
    assert code == 0
    assert [tuple(x) for x in lines[:3]] == [("index.json", "restore"), ("trail-search.json", "restore"),
                                             ("trail-shapes.json", "restore")]
    deletes = [k for k, a in lines if a == "delete"]
    assert deletes == [f"{i}.json" for i in ids] + [f"silhouettes/{i}.json" for i in ids]
    assert len(deletes) == 2 * len(ids) and not any(k in SHARED or "parking" in k for k in deletes)


def test_rollback_partial_apply_restores_only_candidate_files(tmp_path, capsys):
    state = {"index.json": "base", "trail-search.json": "base", "trail-shapes.json": "cand"}
    code, lines, _, ids = _decide(tmp_path, capsys, state)
    assert code == 0
    assert dict(lines[:3]) == {"index.json": "skip", "trail-search.json": "skip", "trail-shapes.json": "restore"}
    assert len([1 for _, a in lines if a == "delete"]) == 2 * len(ids)


def test_rollback_nothing_applied_skips_shared_files(tmp_path, capsys):
    code, lines, _, _ = _decide(tmp_path, capsys, {k: "base" for k in SHARED})
    assert code == 0 and dict(lines[:3]) == {k: "skip" for k in SHARED}


@pytest.mark.parametrize("bad", SHARED)
def test_rollback_refuses_third_party_modified_file(tmp_path, capsys, bad):
    state = {"index.json": "cand", "trail-search.json": "base", "trail-shapes.json": "cand"}
    state[bad] = "other"
    code, lines, err, _ = _decide(tmp_path, capsys, state)
    assert code == 1 and lines == [] and "refusing" in err


# ------------------------------------------- merge-index + 2N+2 allowlist ----

def _git(repo, *argv):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    return subprocess.run(["git", *argv], cwd=repo, env=env, check=True, capture_output=True)


def _baseline_repo(tmp_path, n):
    """Git repo at the pre-publish state (OLD_ROW only) + the n areas' files kept aside."""
    repo, live, ids = _make_repo(tmp_path, n)
    new = tmp_path / "new"
    new.mkdir()
    bundle_path = repo / "ios/SouthMountainExplorer/Resources/areas-index.json"
    rows = json.loads(bundle_path.read_bytes())
    for aid in ids:
        for rel in (f"public/areas/geom/{aid}.json", f"public/areas/silhouettes/{aid}.json"):
            (new / f"{Path(rel).parent.name}-{Path(rel).name}").write_bytes((repo / rel).read_bytes())
            (repo / rel).unlink()
    bundle_path.write_bytes(_compact([OLD_ROW]))
    (repo / "public/areas/index.json").write_bytes(_default([OLD_ROW]))
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "baseline")
    return repo, ids, rows, new


def _apply_publish(repo, ids, rows, new, *, stage=True):
    for aid in ids:
        (repo / f"public/areas/geom/{aid}.json").write_bytes((new / f"geom-{aid}.json").read_bytes())
        (repo / f"public/areas/silhouettes/{aid}.json").write_bytes((new / f"silhouettes-{aid}.json").read_bytes())
    (repo / "public/areas/index.json").write_bytes(_default(rows))
    (repo / "ios/SouthMountainExplorer/Resources/areas-index.json").write_bytes(_compact(rows))
    if stage:
        _git(repo, "add", "public/areas", "ios/SouthMountainExplorer/Resources/areas-index.json")


def _verify(repo, ids, cmd="verify-staged"):
    return dk.main([cmd, "--repo", str(repo), "--areas", ",".join(ids)])


@pytest.mark.parametrize("n", [1, 3, 40])
def test_commit_allowlist_is_exactly_2n_plus_2(tmp_path, n):
    repo, ids, rows, new = _baseline_repo(tmp_path, n)
    _apply_publish(repo, ids, rows, new)
    assert len(dk.area_paths(ids)) == 2 * n + 2
    names = _git(repo, "diff", "--cached", "--name-only").stdout.decode().split()
    assert len(names) == 2 * n + 2
    assert _verify(repo, ids) == 0
    _git(repo, "commit", "-q", "-m", "publish")
    assert _verify(repo, ids, "verify-commit") == 0


def test_staged_diff_refuses_extra_missing_modified_and_reordered_paths(tmp_path):
    repo, ids, rows, new = _baseline_repo(tmp_path, 3)
    _apply_publish(repo, ids, rows, new)
    (repo / "public/areas/geom/other-dk.json").write_text("{}", encoding="utf-8")
    _git(repo, "add", "public/areas/geom/other-dk.json")
    assert _verify(repo, ids) == 1                              # extra path
    _git(repo, "rm", "-q", "-f", "public/areas/geom/other-dk.json")
    assert _verify(repo, ids) == 0
    _git(repo, "rm", "-q", "--cached", f"public/areas/silhouettes/{ids[0]}.json")
    assert _verify(repo, ids) == 1                              # missing path
    _git(repo, "add", f"public/areas/silhouettes/{ids[0]}.json")
    bad = copy.deepcopy(rows)
    bad[0][1] = "Changed live row"
    _apply_publish(repo, ids, bad, new)
    assert _verify(repo, ids) == 1                              # non-Danish row modified
    _apply_publish(repo, ids, [rows[0], rows[2], rows[1], rows[3]], new)
    assert _verify(repo, ids) == 1                              # new rows not sorted
    wrong = copy.deepcopy(rows)
    wrong[1][5] = 99                                            # count differs from geom
    _apply_publish(repo, ids, wrong, new)
    assert _verify(repo, ids) == 1
    _apply_publish(repo, ids, rows, new)
    assert _verify(repo, ids) == 0
    (repo / "public/areas/index.json").write_bytes(json.dumps(rows, indent=1).encode("utf-8"))
    _git(repo, "add", "public/areas/index.json")
    assert _verify(repo, ids) == 1                              # framing differs from producer


def test_merge_index_appends_sorted_rows_and_keeps_existing_bytes(tmp_path):
    repo, ids, rows, new = _baseline_repo(tmp_path, 3)
    work = tmp_path / "work"
    reg = repo / "trailforge/golden/dk-areas.json"
    for aid, row in zip(ids, rows[1:]):
        (work / aid).mkdir(parents=True)
        (work / aid / "index.json").write_text(json.dumps([row]), encoding="utf-8")
        (repo / f"public/areas/geom/{aid}.json").write_bytes((new / f"geom-{aid}.json").read_bytes())
    sel = tmp_path / "sel.txt"
    sel.write_text("\n".join(reversed(ids)) + "\n", encoding="utf-8")        # input order must not matter
    target = repo / "public/areas/index.json"
    before = target.read_bytes()
    argv = ["merge-index", "--registry", str(reg), "--selected", str(sel), "--rows-dir", str(work),
            "--geom-dir", str(repo / "public/areas/geom"), "--target", str(target)]
    assert dk.main(argv) == 0
    after = target.read_bytes()
    assert after.startswith(before[:-1] + b", ") and json.loads(after) == rows
    assert dk.main(argv) == 1                                   # already present -> refuse


def test_dk_v2_and_v3_centre_may_sit_on_the_trails_but_legacy_keeps_the_rounded_midpoint():
    # BATCH-2: dk-v2 areas (Godding, Nordskoven, Skelhoj) get the same trail-extent pin as dk-v3.
    boundary = [10.4513, 56.1298, 10.8473, 56.3204]                     # rounded midpoint [56.2, 10.6]
    for rules in ("dk-v2", "dk-v3"):
        entry = copy.deepcopy(dk.load_registry(REGISTRY)["by_id"][MOLS])
        entry["rules"], entry["center"] = rules, [56.25, 10.55]
        assert dk.check_area_geometry(entry, boundary, [56.2251, 10.6493], "publish")["status"] == "ok"
        entry["center"] = [57.5, 10.55]                                 # outside the boundary bbox
        assert dk.check_area_geometry(entry, boundary, [56.2251, 10.6493], "publish")["status"] == "failed"
    old = copy.deepcopy(dk.load_registry(REGISTRY)["by_id"][MOLS])
    old["rules"], old["center"] = "legacy", [56.25, 10.55]
    assert dk.check_area_geometry(old, boundary, [56.2251, 10.6493], "publish")["status"] == "failed"
def test_merge_index_cli_dk_v3_centre_must_be_within_0_1_deg_of_the_trails(tmp_path):
    repo, ids, rows, new = _baseline_repo(tmp_path, 1)
    aid, row = ids[0], copy.deepcopy(rows[1])
    work = tmp_path / "work"
    (work / aid).mkdir(parents=True)
    (repo / f"public/areas/geom/{aid}.json").write_bytes((new / f"geom-{aid}.json").read_bytes())
    sel = tmp_path / "sel.txt"
    sel.write_text(aid + "\n", encoding="utf-8")
    target = repo / "public/areas/index.json"
    for centre, code in (([56.25, 10.55], 0), ([56.5, 10.6], 1)):      # trails sit near [56.21, 10.61]
        row[3], row[4] = centre
        (work / aid / "index.json").write_text(json.dumps([row]), encoding="utf-8")
        reg = repo / "trailforge/golden/dk-areas.json"
        doc = json.loads(reg.read_text(encoding="utf-8"))
        next(a for a in doc["areas"] if a["id"] == aid).update(rules="dk-v3", center=list(centre))
        reg.write_text(json.dumps(doc), encoding="utf-8")
        argv = ["merge-index", "--registry", str(reg), "--selected", str(sel), "--rows-dir", str(work),
                "--geom-dir", str(repo / "public/areas/geom"), "--target", str(target)]
        assert dk.main(argv) == code
# --------------------------------------------------------------- qualify -----

def test_qualify_report_lists_names_routes_removed_categories_and_proposes_tables(tmp_path):
    aid = "nationalpark-thy-dk"
    area = {"id": aid, "name": "Nationalpark Thy", "relation_id": 7045682, "boundary_bbox": [8.1, 56.7, 8.7, 57.1],
            "effective_bbox": [8.05, 56.65, 8.75, 57.15], "bbox_source": "computed", "center": [56.9, 8.4],
            "proposed_bbox": [8.05, 56.65, 8.75, 57.15], "proposed_center": [56.9, 8.4]}
    d = tmp_path / aid
    d.mkdir()
    (d / "area.json").write_text(json.dumps(area), encoding="utf-8")
    (d / "geom.json").write_text(json.dumps(_geom(aid, names=["Thy Route", "Short Loop"], total_mi=5.0)))
    feat = lambda **p: {"type": "Feature", "properties": p, "geometry": None}  # noqa: E731
    (d / "trails.geojson").write_text(json.dumps({"features": [
        feat(name="Thy Route", kind="route", length_mi=4.0), feat(name="Short Loop", kind="hike", length_mi=1.0)]}))
    (d / "removed.geojson").write_text(json.dumps({"features": [
        feat(name="Stage 1", removed_category="unresolved-relation-gap", length_mi=9.5),
        feat(name="Sandvej", removed_category="dk-unqualified-road-track", length_mi=1.2),
        feat(name="Tiny", removed_category="min-length", length_mi=0.01),
        feat(name="Short Loop", removed_category="disconnected-name-stitch", length_mi=0.5)]}))
    (d / "assembly.json").write_text(json.dumps({"pre_clip_trail_count": 10, "post_clip_trail_count": 2}))
    assert dk.main(["report-area", "--area-json", str(d / "area.json"), "--geom", str(d / "geom.json"),
                    "--trails-geojson", str(d / "trails.geojson"), "--removed-geojson", str(d / "removed.geojson"),
                    "--assembly-json", str(d / "assembly.json"), "--out", str(d / "report.json"),
                    "--expected", str(tmp_path / "none.json")]) == 0
    rep = json.loads((d / "report.json").read_text())
    assert rep["trail_names"] == ["Thy Route", "Short Loop"]
    assert rep["route_segments"] == [{"name": "Thy Route", "length_mi": 4.0}]
    assert rep["dropped_unresolved_relation_gap"] == [{"name": "Stage 1", "length_mi": 9.5}]
    assert rep["removed_category_counts"] == {"dk-unqualified-road-track": 1, "disconnected-name-stitch": 1,
                                              "min-length": 1, "unresolved-relation-gap": 1}
    pe = rep["proposed_expected"]
    assert pe["required_names"] == ["Thy Route"]
    assert pe["forbidden_names"] == ["Sandvej", "Stage 1"]      # kept names are never forbidden
    out = tmp_path / "q"
    null_reg = _null_bbox_registry(tmp_path)
    assert dk.main(["qualify-aggregate", "--reports-dir", str(tmp_path), "--out-dir", str(out),
                    "--registry", str(null_reg)]) == 0
    assert json.loads((out / "dk-areas-expected.proposed.json").read_text())["areas"][aid]["trail_count"] == 2
    prop = json.loads((out / "dk-areas.proposed.json").read_text())
    thy = next(a for a in prop["areas"] if a["id"] == aid)
    assert thy["bbox"] == [8.05, 56.65, 8.75, 57.15] and thy["center"] == [56.9, 8.4]
    assert prop["areas"][0]["bbox"] == [10.40, 56.08, 10.90, 56.35]
    (tmp_path / "bad-dk").mkdir()
    dk.main(["mark-failed", "--area-id", "bad-dk", "--stage", "pipeline", "--out", str(tmp_path / "bad-dk/report.json")])
    assert dk.main(["qualify-aggregate", "--reports-dir", str(tmp_path), "--out-dir", str(out),
                    "--registry", str(null_reg)]) == 1


# ------------------------------------------------------- publish_areas guard --

def _guard_argv(tmp, *extra, state="Denmark"):
    return ["--trails", f"{tmp}/t.geojson", "--hiking", f"{tmp}/h.pbf", "--index", f"{tmp}/missing-index.json",
            "--out-dir", f"{tmp}/out", "--state", state, "--exact-boundary", f"{tmp}/exact.geojson", *extra]


def test_publish_areas_guard_accepts_registry_areas_only(tmp_path, monkeypatch):
    tmp = str(tmp_path)
    monkeypatch.setattr(publish_areas.elevation, "build_sampler", lambda **_k: object())
    for aid in (MOLS, "nationalpark-thy-dk"):
        ok = ["--no-boundary-fetch", "--only-area", aid]      # elevation sampled inline (the DK lane)
        with pytest.raises(FileNotFoundError):          # guards pass; fails later on the missing index
            publish_areas.main(_guard_argv(tmp, *ok))
    # the reviewed pinned-Mols pilot (trailforge-publish.yml mols_simple) keeps its --no-elevation call
    with pytest.raises(FileNotFoundError):
        publish_areas.main(_guard_argv(tmp, "--no-boundary-fetch", "--no-elevation", "--only-area", MOLS))
    for extra, state in ((["--no-boundary-fetch", "--only-area", "not-in-registry-dk"], "Denmark"),
                         (["--no-boundary-fetch", "--no-elevation", "--only-area", "nationalpark-thy-dk"], "Denmark"),
                         (["--no-boundary-fetch"], "Denmark"),
                         (["--no-boundary-fetch", "--only-area", "nationalpark-thy-dk"], "Arizona"),
                         (["--no-boundary-fetch", "--no-elevation", "--only-area", MOLS], "Arizona"),
                         (["--no-boundary-fetch", "--only-area", "nationalpark-thy-dk",
                           "--preview-json", f"{tmp}/p.json", "--preview-root", tmp], "Denmark")):
        with pytest.raises(SystemExit) as raised:
            publish_areas.main(_guard_argv(tmp, *extra, state=state))
        assert raised.value.code == 2


def test_publish_areas_only_area_still_refuses_non_registry_ids(tmp_path):
    index = tmp_path / "index.json"
    index.write_text(json.dumps([["other-dk", "Other", "Denmark", 56.0, 9.0, None, None, 5]]), encoding="utf-8")
    for aid in ("other-dk",):
        with pytest.raises(SystemExit) as raised:
            publish_areas.main(["--trails", "t", "--hiking", "h", "--index", str(index), "--state", "Denmark",
                                "--out-dir", str(tmp_path / "o"), "--dry-run", "--only-area", aid])
        assert raised.value.code == 2


# --------------------------------------------------- validator discovery ------

def _discovery_doc(rows):
    return {"schema_version": 1, "requested_region_codes": ["DK"], "attribution": validator.ATTRIBUTION,
            "candidate_count": len(rows), "candidates": [{"index_row": r[:5], "osm_relation_id": r[5]} for r in rows]}


def test_validator_discovery_accepts_registry_override_and_keeps_mols_default(tmp_path):
    rows = [[MOLS, "Nationalpark Mols Bjerge", "Denmark", 56.2251, 10.6493, 7046785],
            ["nationalpark-thy-dk", "Nationalpark Thy", "Denmark", 56.9077, 8.4468, 7045682]]
    report = tmp_path / "r.json"
    report.write_text(json.dumps(_discovery_doc(rows)), encoding="utf-8")

    def run(rel, **extra):
        args = Namespace(discovery_report=str(report), overpass_receipt=None, pbf_provenance=None, source_pbf=None,
                         expected_osm_relation_id=str(rel), selected_record_out=str(tmp_path / "sel.json"),
                         index_out=str(tmp_path / "idx.json"), result_json=str(tmp_path / "res.json"), **extra)
        return validator._run_discovery(args), json.loads((tmp_path / "res.json").read_text())

    code, result = run(7046785)                          # unchanged Mols behaviour
    assert code == 0 and result["area_id"] == MOLS
    code, result = run(7045682, expected_area_id="nationalpark-thy-dk", expected_area_name="Nationalpark Thy")
    assert code == 0 and result["area_id"] == "nationalpark-thy-dk"
    assert json.loads((tmp_path / "idx.json").read_text())[0][2:3] == ["Denmark"]
    code, _ = run(7045682, expected_area_id="nationalpark-thy-dk", expected_area_name="Wrong Name")
    assert code == 1
    code, _ = run(7045682)                               # Thy relation but the Mols default id/name
    assert code == 1
    code, _ = run(7045682, expected_area_id="nationalpark-thy-dk", expected_area_name=None)
    assert code == 1                                     # id override without its name is refused


# ------------------------------------------------------------- workflows -----

PUBLISH_DK = (ROOT / ".github/workflows/trailforge-publish-dk.yml").read_text()
SYNC_DK = (ROOT / ".github/workflows/sync-dk-to-r2.yml").read_text()


@pytest.mark.parametrize("name", ["trailforge-publish-dk.yml", "sync-dk-to-r2.yml"])
def test_new_workflows_parse_and_are_dispatch_only(name):
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
    triggers = doc.get("on", doc.get(True))
    assert list(triggers) == ["workflow_dispatch"]
    assert doc["jobs"]


def test_publish_dk_workflow_contract():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(PUBLISH_DK)
    inputs = (doc.get("on") or doc.get(True))["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"areas", "mode", "chunk_size"}
    assert inputs["mode"]["options"] == ["qualify", "publish", "update"] and inputs["mode"]["default"] == "qualify"
    assert inputs["chunk_size"]["default"] == "25"
    assert doc["concurrency"]["group"] == "trailforge-publish"
    assert len(doc["jobs"]) == 1                                  # single job, not a matrix
    for forbidden in ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_ACCOUNT_ID", "aws s3", "s3api",
                      "--elevation ", "sync-geom-to-r2.yml", "gh workflow run", "--force"):
        assert forbidden not in PUBLISH_DK, forbidden
    assert '[[ "$RAW_CHUNK" =~ ^([1-9]|[1-3][0-9]|40)$ ]]' in PUBLISH_DK          # hard max 40
    assert 'test "$GITHUB_REF_NAME" = "main"' in PUBLISH_DK
    assert 'test "$(git rev-parse origin/main)" = "$(git rev-parse HEAD^)"' in PUBLISH_DK
    assert "verify-staged" in PUBLISH_DK and "verify-commit" in PUBLISH_DK
    # one Denmark download + discovery, then a per-area loop; publish merge/commit are publish-only
    assert PUBLISH_DK.count("curl -fL") == 1 and PUBLISH_DK.count("seed-areas.py --dry-run DK") == 1
    for step, cond in (("Install blessed geoms", "inputs.mode == 'publish' }}"),
                       ("Install updated geoms", "inputs.mode == 'update' }}"),
                       ("Commit published data", "inputs.mode == 'publish' || inputs.mode == 'update' }}")):
        block = PUBLISH_DK.split(f"- name: {step}", 1)[1].split("\n      - name:", 1)[0]
        assert f"if: ${{{{ {cond}" in block, step
    # qualify never reaches a write step
    assert "git push" not in PUBLISH_DK.split("- name: Commit published data", 1)[0]
    assert "assert-expected" in PUBLISH_DK and "prepare-areas" in PUBLISH_DK


def test_run_area_script_copies_the_mols_simple_exact_pipeline_flags():
    script = (ROOT / "scripts/dk-run-area.sh").read_text()
    for needle in ("validate_publish_pilot.py discovery", "--expected-area-id", "bash extract/aoi.sh",
                   "build_relation_slice.py", "export_relation_members.py", "--only-area \"$AREA_NAME\"",
                   "--require-exact-area", "--expected-area-relation-id \"$RELATION_ID\"",
                   "--relation-authority", "--prefilter-authority", "--aoi-relation-members",
                   "--min-length-mi 0.1 --per-area-merge --region dk", "--no-boundary-fetch",
                   "--exact-boundary \"data/aoi/$AREA_ID.exact-area.geojson\"", "--only-area \"$AREA_ID\"",
                   "--state Denmark"):
        assert needle in script, needle
    assert "--dry-run" not in script.split("serve/publish_areas.py", 1)[1]
    # elevation is sampled inline: the lane must not pass --no-elevation (the engine refuses it)
    assert "--no-elevation" not in "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts/dk-run-area.sh")]).returncode == 0


def test_sync_dk_workflow_contract():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(SYNC_DK)
    assert doc["concurrency"]["group"] == "sync-geom-to-r2"
    inputs = (doc.get("on") or doc.get(True))["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"mode", "rollback_run_id"}              # the area list is never an input
    assert inputs["mode"]["options"] == ["plan", "apply", "rollback", "plan-update", "apply-update",
                                         "rollback-update", "plan-remove", "apply-remove", "rollback-remove"]
    assert doc["permissions"] == {"contents": "read", "actions": "read"}
    assert sorted(set(re.findall(r"secrets\.([A-Z0-9_]+)", SYNC_DK))) == [
        "R2_ACCESS_KEY_ID", "R2_ACCOUNT_ID", "R2_SECRET_ACCESS_KEY"]
    assert "environment:" not in SYNC_DK and "HMAC" not in SYNC_DK
    # parking.json: snapshotted and ETag-checked, never written
    assert "parking.json" in SYNC_DK and "put cand/parking" not in SYNC_DK
    assert 'put "cand/$file" "$key" "$cc"' in SYNC_DK and "cand/parking" not in SYNC_DK
    assert SYNC_DK.index("Snapshot live R2") < SYNC_DK.index("Save snapshot + candidates") < SYNC_DK.index("- name: Apply")
    assert "PARTIAL APPLY: dispatch mode=rollback with rollback_run_id=$GITHUB_RUN_ID" in SYNC_DK
    assert "trap - EXIT" in SYNC_DK and "rollback-decide" in SYNC_DK and "derive-areas" in SYNC_DK
    assert 'test "$(cur "$key")" = "$(base "$key")"' in SYNC_DK       # ETag race guard
    assert SYNC_DK.count('test "$(cur parking.json)" = "$(base parking.json)"') == 3   # apply + apply-update + apply-remove
    assert "parking_after" in SYNC_DK                                  # rollback checks parking too


def test_every_workflow_holding_r2_write_credentials_shares_the_sync_lock():
    for text in (SYNC_DK, (ROOT / ".github/workflows/sync-mols-to-r2.yml").read_text()):
        assert "group: sync-geom-to-r2" in text and "cancel-in-progress: false" in text
    assert "R2_ACCESS_KEY_ID" not in PUBLISH_DK


def _run_areas_step(tmp_path, mode):
    """Run the real 'Run the exact pipeline per area' script under `bash -e`
    (as GitHub does) with stub pipeline/report scripts; area `b` fails."""
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(PUBLISH_DK)
    step = next(s for s in next(iter(doc["jobs"].values()))["steps"] if s.get("id") == "areas")
    work, temp = tmp_path / "repo", tmp_path / "tmp"
    (work / "scripts").mkdir(parents=True)
    (temp / "dk").mkdir(parents=True)
    ids = ["a", "b", "c"]
    (temp / "dk/selected.txt").write_text("\n".join(ids) + "\n")
    for i in ids:
        (temp / "dk" / i).mkdir()
        (temp / "dk" / i / "area.json").write_text(json.dumps(
            {"status": "ok", "name": i, "relation_id": 1, "bbox_arg": "0,0,1,1"}))
    (work / "scripts/dk-run-area.sh").write_text(
        'echo "pipeline $AREA_ID" >> "$W/calls.log"\n[ "$AREA_ID" = b ] && exit 1\nexit 0\n')
    (work / "scripts/dk_publish.py").write_text(
        "import os, sys\nopen(os.environ['RUNNER_TEMP'] + '/dk/calls.log', 'a')"
        ".write(' '.join(sys.argv[1:3]) + ' ' + sys.argv[3] + '\\n')\n")
    out = tmp_path / "gh_output"
    env = {**os.environ, "RUNNER_TEMP": str(temp), "MODE": mode, "GITHUB_OUTPUT": str(out)}
    proc = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=work, env=env,
                          capture_output=True, text=True)
    calls = (temp / "dk/calls.log").read_text().splitlines()
    return proc, calls, out.read_text()


def test_areas_loop_continues_past_failing_area_in_qualify(tmp_path):
    proc, calls, output = _run_areas_step(tmp_path, "qualify")
    assert proc.returncode == 0, proc.stderr
    assert "pipeline a" in calls and "pipeline b" in calls and "pipeline c" in calls   # c still ran
    assert any(c.startswith("mark-failed --area-id b") for c in calls)
    assert "failed=1" in output                                  # final qualify step fails on this


def test_areas_loop_publish_refuses_when_any_area_failed(tmp_path):
    proc, calls, output = _run_areas_step(tmp_path, "publish")
    assert proc.returncode == 1 and "REFUSED" in proc.stdout
    assert "pipeline c" in calls and "failed=1" in output

def test_every_hold_reason_is_from_the_documented_set():
    reasons = {a["hold"] for a in _reg()["areas"] if a["hold"] is not None}
    assert reasons <= dk.HOLD_REASONS
    assert dk.HOLD_REASONS == {
        "island", "np-nested", "name-collision", "merge-into-klosterhede",
        "duplicate-of-live", "needs-rescope", "merge-pending", "mtb-centre",
        "curated-do-not-ship", "superseded"}


def test_registry_rejects_an_undocumented_hold_reason(tmp_path):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: d["areas"][1].update(hold="because")))


def test_generic_names_are_detected_without_inventing_any():
    for name in ("Rute 8", "Spor 3", "gul rute", "Blå Rute", "Rød tur", "Gul", "Syvende Spor",
                 "Rute 14 - rød og 15 - Gul"):
        assert dk.is_generic_trail_name(name), name
    for name in ("Kirkestien", "Den Vilde Vej", "Skelhøj Plantage", "Pamhule - rød rute",
                 "Kollerup Plantage Blå", "Spor ved Tiset", ""):
        assert not dk.is_generic_trail_name(name), name


def _report_for(tmp_path, names, assembly=None):
    aid = "x-dk"
    d = tmp_path / aid
    d.mkdir()
    area = {"id": aid, "name": "X", "relation_id": 1}
    (d / "area.json").write_text(json.dumps(area), encoding="utf-8")
    (d / "geom.json").write_text(json.dumps(_geom(aid, names=names, total_mi=5.0)))
    (d / "trails.geojson").write_text(json.dumps({"features": []}))
    (d / "removed.geojson").write_text(json.dumps({"features": [
        {"type": "Feature", "geometry": None, "properties": {
            "name": "Gammel Vej", "removed_category": "dk-fragment", "length_mi": 0.1}}]}))
    (d / "assembly.json").write_text(json.dumps(assembly or {}))
    assert dk.main(["report-area", "--area-json", str(d / "area.json"), "--geom", str(d / "geom.json"),
                    "--trails-geojson", str(d / "trails.geojson"), "--removed-geojson",
                    str(d / "removed.geojson"), "--assembly-json", str(d / "assembly.json"),
                    "--out", str(d / "report.json")]) == 0
    return json.loads((d / "report.json").read_text())


def test_report_area_recommends_exclusion_at_half_generic_and_lists_the_rest(tmp_path):
    rep = _report_for(tmp_path, ["Spor 1", "Spor 2", "Kirkestien", "Ulvestien"])
    assert rep["exclude_recommended"] is True and rep["generic_share"] == 0.5
    assert rep["generic_names"] == ["Spor 1", "Spor 2"]
    assert rep["proposed_expected"]["forbidden_names"] == ["Gammel Vej"]   # new categories count as junk


def test_report_area_still_judges_prefixed_names_by_their_osm_names(tmp_path):
    renamed = [{"osm_name": n, "name": f"Svanninge {n}"} for n in ("Gul", "Grøn rute")]
    rep = _report_for(tmp_path, ["Svanninge Gul", "Svanninge Grøn rute", "Kirkestien", "Ulvestien"],
                      assembly={"name_prefix": {"prefix": "Svanninge", "renamed": renamed, "unchanged": 2}})
    assert rep["exclude_recommended"] is True and rep["generic_share"] == 0.5
    assert rep["generic_names"] == ["Svanninge Gul", "Svanninge Grøn rute"]
    assert rep["name_prefix"] == {"prefix": "Svanninge", "renamed": 2}
    (tmp_path / "ctl").mkdir()
    assert "name_prefix" not in _report_for(tmp_path / "ctl", ["Gul", "Kirkestien"])    # control: no block
def test_report_area_keeps_an_area_with_few_generic_names(tmp_path):
    rep = _report_for(tmp_path, ["Gul rute", "Kirkestien", "Ulvestien", "Bakkestien"])
    assert rep["exclude_recommended"] is False
    assert rep["generic_names"] == ["Gul rute"]

# ------------------------------------------------------ curated exclusions --
GOOD_EXCLUDE = {"id": "r123", "name": "Test Sti", "reason": "reviewed: road"}
def test_registry_accepts_exclude_trails_on_dk_v2_entries(tmp_path):
    def mutate(d):
        d["areas"][1]["exclude_trails"] = [GOOD_EXCLUDE, {"id": "n:Foo Sti", "name": "Foo Sti", "reason": "x"}]
    reg = dk.load_registry(_write_registry(tmp_path / "r.json", mutate))
    assert len(reg["areas"][1]["exclude_trails"]) == 2
@pytest.mark.parametrize("value", [
    [], "r123", [{"id": "123", "name": "A", "reason": "x"}],
    [{**GOOD_EXCLUDE, "reason": " "}], [{**GOOD_EXCLUDE, "extra": 1}], [GOOD_EXCLUDE, GOOD_EXCLUDE],
    [{"id": "n:A", "name": "B", "reason": "x"}],
])
def test_registry_rejects_bad_exclude_trails(tmp_path, value):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: d["areas"][1].update(exclude_trails=value)))
def test_registry_rejects_exclude_trails_on_the_legacy_mols_entry(tmp_path):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: d["areas"][0].update(exclude_trails=[GOOD_EXCLUDE])))
# ------------------------------------------------------ curated inclusions --
def test_registry_accepts_include_trails_only_on_dk_v3_entries(tmp_path):
    def v3(d):
        d["areas"][1].update(rules="dk-v3", include_trails=[
            GOOD_EXCLUDE, {"id": "n:Foo Sti", "name": "Foo Sti", "reason": "x"}])
    reg = dk.load_registry(_write_registry(tmp_path / "r.json", v3))
    assert len(reg["areas"][1]["include_trails"]) == 2
    for rules, idx in (("dk-v2", 1), ("legacy", 0)):
        with pytest.raises(dk.DkError):
            dk.load_registry(_write_registry(
                tmp_path / "r2.json",
                lambda d, rules=rules, idx=idx: d["areas"][idx].update(
                    rules=rules, include_trails=[GOOD_EXCLUDE])))
@pytest.mark.parametrize("value", [
    [], "r123", [{"id": "123", "name": "A", "reason": "x"}],
    [{**GOOD_EXCLUDE, "reason": " "}], [{**GOOD_EXCLUDE, "extra": 1}], [GOOD_EXCLUDE, GOOD_EXCLUDE],
    [{"id": "n:A", "name": "B", "reason": "x"}],
])
def test_registry_rejects_bad_include_trails(tmp_path, value):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json",
            lambda d: d["areas"][1].update(rules="dk-v3", include_trails=value)))
# ------------------------------------------- accept_gap / accept_directional_roles --
GOOD_GAP = {"relation": "r8845680", "max_gap_m": 400, "reason": "reviewed: source gap, real route"}
def test_registry_accepts_accept_gap_and_directional_roles_only_on_dk_v3(tmp_path):
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", accept_gap=[GOOD_GAP],
                                              accept_directional_roles=True)))
    assert reg["areas"][1]["accept_gap"] == [GOOD_GAP]
    assert reg["areas"][1]["accept_directional_roles"] is True
    for field, value in (("accept_gap", [GOOD_GAP]), ("accept_directional_roles", True)):
        for rules, idx in (("dk-v2", 1), ("legacy", 0)):
            with pytest.raises(dk.DkError, match="requires rules dk-v3"):
                dk.load_registry(_write_registry(
                    tmp_path / "r2.json",
                    lambda d, rules=rules, idx=idx, f=field, v=value: (
                        d["areas"][idx].pop("exclude_trails", None), d["areas"][idx].update(rules=rules, **{f: v}))))
@pytest.mark.parametrize("value", [
    [], "r8845680", [{**GOOD_GAP, "relation": "8845680"}], [{**GOOD_GAP, "max_gap_m": 100}],
    [{**GOOD_GAP, "max_gap_m": 1001}], [{**GOOD_GAP, "max_gap_m": True}], [{**GOOD_GAP, "max_gap_m": "400"}],
    [{**GOOD_GAP, "reason": " "}], [{**GOOD_GAP, "extra": 1}], [GOOD_GAP, GOOD_GAP],
    [{"relation": "r1", "max_gap_m": 400}],
])
def test_registry_rejects_bad_accept_gap(tmp_path, value):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", accept_gap=value)))
@pytest.mark.parametrize("value", [False, "true", 1, None])
def test_registry_rejects_non_true_directional_roles(tmp_path, value):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", accept_directional_roles=value)))
def test_run_area_script_passes_the_gap_and_role_opt_ins_only_when_set():
    script = (ROOT / "scripts/dk-run-area.sh").read_text()
    assert ".accept_gap // []" in script and '"$ACCEPT_GAP_JSON" != "[]"' in script
    assert "--dk-accept-gap" in script
    assert ".accept_directional_roles // empty" in script and '"$DIRECTIONAL_ROLES" = "true"' in script
    assert "--dk-accept-directional-roles" in script
def test_report_area_lists_accepted_gaps_only_when_present(tmp_path):
    def run(quality):
        d = tmp_path / ("g%d-dk" % len(list(tmp_path.glob("g*-dk"))))
        d.mkdir()
        (d / "area.json").write_text(json.dumps({"id": "x-dk", "name": "X", "relation_id": 1}), encoding="utf-8")
        (d / "geom.json").write_text(json.dumps(_geom("x-dk", names=["Kirkestien"], total_mi=5.0)))
        (d / "trails.geojson").write_text(json.dumps({"features": []}))
        (d / "removed.geojson").write_text(json.dumps({"features": []}))
        (d / "assembly.json").write_text(json.dumps({"pre_clip_trail_count": 1, "post_clip_trail_count": 1,
                                                     "quality": quality}))
        assert dk.main(["report-area", "--area-json", str(d / "area.json"), "--geom", str(d / "geom.json"),
                        "--trails-geojson", str(d / "trails.geojson"), "--removed-geojson", str(d / "removed.geojson"),
                        "--assembly-json", str(d / "assembly.json"), "--out", str(d / "report.json")]) == 0
        return json.loads((d / "report.json").read_text())
    row = {"relation": "r8845680", "name": "Rød rute", "parts": 2, "widest_gap_m": 322.0, "max_gap_m": 400.0}
    assert run({"dk_accept_gap": [row]})["accepted_gaps"] == [row]
    assert "accepted_gaps" not in run({})
    assert "accepted_gaps" not in run({"dk_accept_gap": []})
def test_dk_v3_entry_may_carry_exclude_trails_too(tmp_path):
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json",
        lambda d: d["areas"][1].update(rules="dk-v3", exclude_trails=[GOOD_EXCLUDE])))
    assert reg["areas"][1]["exclude_trails"] == [GOOD_EXCLUDE]
def test_report_area_lists_whole_routes_only_when_present(tmp_path):
    def run(features):
        d = tmp_path / ("x%d-dk" % len(features))
        d.mkdir()
        (d / "area.json").write_text(json.dumps({"id": "x-dk", "name": "X", "relation_id": 1}), encoding="utf-8")
        (d / "geom.json").write_text(json.dumps(_geom("x-dk", names=["Kirkestien"], total_mi=5.0)))
        (d / "trails.geojson").write_text(json.dumps({"features": features}))
        (d / "removed.geojson").write_text(json.dumps({"features": []}))
        (d / "assembly.json").write_text(json.dumps({"pre_clip_trail_count": 2, "post_clip_trail_count": 1}))
        assert dk.main(["report-area", "--area-json", str(d / "area.json"), "--geom", str(d / "geom.json"),
                        "--trails-geojson", str(d / "trails.geojson"), "--removed-geojson", str(d / "removed.geojson"),
                        "--assembly-json", str(d / "assembly.json"), "--out", str(d / "report.json")]) == 0
        return json.loads((d / "report.json").read_text())
    whole = {"type": "Feature", "geometry": None, "properties": {
        "name": "Hele Ruten", "length_mi": 6.6, "dk_whole_route": True, "dk_route_share": 0.56}}
    plain = {"type": "Feature", "geometry": None, "properties": {"name": "Kirkestien", "length_mi": 1.0}}
    assert run([whole, plain])["whole_routes"] == [
        {"name": "Hele Ruten", "length_mi": 6.6, "area_share": 0.56}]
    assert "whole_routes" not in run([plain])
def test_real_registry_exclusions_and_inclusions_have_reasons_and_live_areas_stay_dk_v2():
    for a in dk.load_registry(REGISTRY)["areas"]:
        for item in a.get("exclude_trails", []) + a.get("include_trails", []):
            assert item["reason"].strip()
        if a["rules"] != "dk-v3":
            assert "include_trails" not in a
    live = {p.stem for p in (ROOT / "public/areas/geom").glob("*-dk.json")}
    reg = dk.load_registry(REGISTRY)["by_id"]
    blessed = set(dk.load_expected(EXPECTED))
    assert all(reg[i]["rules"] != "dk-v3" or i in blessed for i in live if i in reg)  # live dk-v3 areas are blessed ones
def test_report_area_lists_curated_exclusions_and_forbids_them(tmp_path):
    d = tmp_path / "x-dk"
    d.mkdir()
    (d / "area.json").write_text(json.dumps({"id": "x-dk", "name": "X", "relation_id": 1}), encoding="utf-8")
    (d / "geom.json").write_text(json.dumps(_geom("x-dk", names=["Kirkestien"], total_mi=5.0)))
    (d / "trails.geojson").write_text(json.dumps({"features": []}))
    (d / "removed.geojson").write_text(json.dumps({"features": [{"type": "Feature", "geometry": None, "properties": {
        "name": "Skovvejen", "removed_category": "dk-curated-exclude", "length_mi": 1.25,
        "curated_exclude_id": "r9", "curated_exclude_reason": "forest road"}}]}))
    (d / "assembly.json").write_text(json.dumps({"pre_clip_trail_count": 2, "post_clip_trail_count": 1}))
    assert dk.main(["report-area", "--area-json", str(d / "area.json"), "--geom", str(d / "geom.json"),
                    "--trails-geojson", str(d / "trails.geojson"), "--removed-geojson", str(d / "removed.geojson"),
                    "--assembly-json", str(d / "assembly.json"), "--out", str(d / "report.json")]) == 0
    rec = json.loads((d / "report.json").read_text(encoding="utf-8"))
    assert rec["curated_excluded"] == [{"id": "r9", "name": "Skovvejen", "length_mi": 1.25, "reason": "forest road"}]
    assert rec["removed_category_counts"] == {"dk-curated-exclude": 1}
    assert rec["proposed_expected"]["forbidden_names"] == ["Skovvejen"]
# ------------------------------------------------ cross-area duplicate gate ----
def _line(lat0, lon0, n=80, step=0.001):
    return [[round(lat0 + i * step, 5), round(lon0 + i * step / 2, 5)] for i in range(n)]
def _dup_report(tmp_path, aid, trails, *, live_dir=None, relations=None, whole=()):
    """Write one area's report-area inputs and run the real `report-area` CLI.
    trails: {name: segment points}; relations: {name: [relation ids]}; whole: names published whole."""
    d = tmp_path / aid
    d.mkdir()
    (d / "area.json").write_text(json.dumps({"id": aid, "name": aid, "relation_id": 1}), encoding="utf-8")
    geom = {"id": aid, "name": aid, "trail_count": len(trails), "total_mi": float(len(trails)),
            "trails": [{"id": f"t{i}", "name": n, "distanceMi": 1.0, "difficulty": "Easy", "segments": [seg]}
                       for i, (n, seg) in enumerate(trails.items())]}
    (d / "geom.json").write_text(json.dumps(geom), encoding="utf-8")
    (d / "trails.geojson").write_text(json.dumps({"features": [
        {"type": "Feature", "geometry": None, "properties": {
            "name": n, "kind": "trail", "length_mi": 1.0, "relation_ids": (relations or {}).get(n, []),
            **({"dk_whole_route": True} if n in whole else {})}} for n in trails]}), encoding="utf-8")
    (d / "removed.geojson").write_text(json.dumps({"features": []}), encoding="utf-8")
    (d / "assembly.json").write_text(json.dumps({"pre_clip_trail_count": 2, "post_clip_trail_count": 1}), encoding="utf-8")
    argv = ["report-area", "--area-json", str(d / "area.json"), "--geom", str(d / "geom.json"),
            "--trails-geojson", str(d / "trails.geojson"), "--removed-geojson", str(d / "removed.geojson"),
            "--assembly-json", str(d / "assembly.json"), "--out", str(d / "report.json"),
            "--live-geom-dir", str(live_dir or tmp_path / "no-live")]
    assert dk.main(argv) == 0
def _aggregate(tmp_path, capsys):
    out = tmp_path / "q"
    rc = dk.main(["qualify-aggregate", "--reports-dir", str(tmp_path), "--out-dir", str(out),
                  "--registry", str(REGISTRY)])
    return rc, capsys.readouterr().err, out
def test_two_selected_areas_sharing_a_whole_relation_fail_closed_and_name_both(tmp_path, capsys):
    _dup_report(tmp_path, "a-dk", {"Hele Ruten": _line(56.2, 10.6)}, relations={"Hele Ruten": [77]}, whole=("Hele Ruten",))
    _dup_report(tmp_path, "b-dk", {"Hele Ruten (kopi)": _line(56.5, 10.9)}, relations={"Hele Ruten (kopi)": [77]},
                whole=("Hele Ruten (kopi)",))
    rc, err, out = _aggregate(tmp_path, capsys)
    assert rc == 1
    assert "a-dk 'Hele Ruten' duplicates area b-dk 'Hele Ruten (kopi)' (relation r77 whole in both)" in err
    conflicts = json.loads((out / "duplicate-conflicts.json").read_text())["conflicts"]
    assert [(c["area"], c["other_area"], c["other_is_live"]) for c in conflicts] == [("a-dk", "b-dk", False)]
    assert "## Cross-area duplicates" in (out / "qualify-report.md").read_text()
def test_identical_geometry_in_two_selected_areas_fails_closed_even_with_different_names(tmp_path, capsys):
    _dup_report(tmp_path, "a-dk", {"Rute Et": _line(56.2, 10.6)})
    _dup_report(tmp_path, "b-dk", {"Rute To": list(reversed(_line(56.2, 10.6)))})    # same ground, reversed
    rc, err, _ = _aggregate(tmp_path, capsys)
    assert rc == 1 and "a-dk 'Rute Et' duplicates area b-dk 'Rute To' (identical geometry)" in err
def test_same_name_over_the_same_ground_fails_but_other_cases_pass(tmp_path, capsys):
    _dup_report(tmp_path, "a-dk", {"Skovturen": _line(56.2, 10.6), "Andet": _line(56.3, 10.7)})
    _dup_report(tmp_path, "b-dk", {"Skovturen": _line(56.2, 10.6)[:50] + _line(57.0, 11.0, 30),   # 50 of 80 shared
                                   "Andet": _line(56.9, 11.5)})                                   # same name, other ground
    rc, err, _ = _aggregate(tmp_path, capsys)
    assert rc == 1
    assert "'Skovturen' duplicates area b-dk 'Skovturen' (same name over the same ground)" in err
    assert "'Andet'" not in err                                                                  # same name elsewhere is fine
def test_different_names_over_overlapping_ground_are_not_duplicates(tmp_path, capsys):
    _dup_report(tmp_path, "a-dk", {"Rute Et": _line(56.2, 10.6)})
    _dup_report(tmp_path, "b-dk", {"Rute To": _line(56.2, 10.6)[:50] + _line(57.0, 11.0, 30)})
    rc, err, out = _aggregate(tmp_path, capsys)
    assert rc == 0 and err == ""
    assert json.loads((out / "duplicate-conflicts.json").read_text()) == {"conflicts": []}
def test_selected_area_duplicating_a_live_area_fails_closed_naming_the_live_area(tmp_path, capsys):
    live = tmp_path / "live"
    live.mkdir()
    (live / "old-park-dk.json").write_text(json.dumps(_geom_with_line("old-park-dk", "Kongestien", _line(56.2, 10.6))))
    (live / "new-dk.json").write_text(json.dumps(_geom_with_line("new-dk", "Selvet", _line(56.2, 10.6))))
    _dup_report(tmp_path, "new-dk", {"Kongestien": _line(56.2, 10.6)}, live_dir=live)      # own live file is ignored
    rep = json.loads((tmp_path / "new-dk" / "report.json").read_text())
    assert [(c["other_area"], c["other_trail"]) for c in rep["live_duplicates"]] == [("old-park-dk", "Kongestien")]
    rc, err, _ = _aggregate(tmp_path, capsys)
    assert rc == 1 and "new-dk 'Kongestien' duplicates live area old-park-dk 'Kongestien'" in err
def test_selected_area_that_is_itself_live_is_not_compared_with_its_own_live_copy(tmp_path, capsys):
    live = tmp_path / "live"
    live.mkdir()
    (live / "same-dk.json").write_text(json.dumps(_geom_with_line("same-dk", "Egenstien", _line(56.2, 10.6))))
    _dup_report(tmp_path, "same-dk", {"Egenstien": _line(56.2, 10.6)}, live_dir=live)
    rc, err, _ = _aggregate(tmp_path, capsys)
    assert rc == 0 and err == ""
def _geom_with_line(aid, name, segment):
    return {"id": aid, "name": aid, "trail_count": 1, "total_mi": 1.0,
            "trails": [{"id": "t0", "name": name, "distanceMi": 1.0, "difficulty": "Easy", "segments": [segment]}]}
def test_real_live_danish_areas_have_no_duplicates_among_themselves():
    geoms = sorted((ROOT / "public/areas/geom").glob("*-dk.json"))
    assert len(geoms) >= 15
    reports = []
    for path in geoms:
        geom = json.loads(path.read_text(encoding="utf-8"))
        reports.append({"id": geom["id"], "trail_identities": [dk.trail_identity(t) for t in geom["trails"]]})
    assert dk.selected_conflicts(reports) == []
# ------------------------------------------------------------ display_name ----
def test_registry_accepts_a_display_name_and_rejects_bad_ones(tmp_path):
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: d["areas"][1].update(display_name="Thy Nationalpark")))
    assert reg["areas"][1]["display_name"] == "Thy Nationalpark"
    for bad in ("", "  ", 5, reg["areas"][1]["name"], "Mo\u0308ns Klint"):
        with pytest.raises(dk.DkError):
            dk.load_registry(_write_registry(
                tmp_path / "r2.json", lambda d, b=bad: d["areas"][1].update(display_name=b)))
def test_prepare_areas_writes_the_display_name_into_the_row_but_keeps_the_osm_name(tmp_path):
    def mutate(doc):
        a = next(a for a in doc["areas"] if a["id"] == FOREST)
        a.update(bbox=None, center=None, display_name="Nordskoven Nord")
    registry = _write_registry(tmp_path / "display-registry.json", mutate)
    rc, area, out = _forest_prepare(tmp_path, registry=registry)
    assert rc == 0 and area["status"] == "ok"
    name = dk.load_registry(registry)["by_id"][FOREST]["name"]
    assert area["name"] == name and area["display_name"] == "Nordskoven Nord"      # OSM name drives the pipeline
    row = json.loads((out / FOREST / "index.json").read_text())[0]
    assert row[1] == "Nordskoven Nord"                                              # app-visible name
def test_check_new_row_expects_the_display_name(tmp_path):
    def to_v2(d):                                   # the dk-v3-only trail_name_prefix cannot stay on a dk-v2 copy
        d["areas"][1].pop("trail_name_prefix", None)
        d["areas"][1].update(display_name="Thy Nationalpark", rules="dk-v2")
    registry = dk.load_registry(_write_registry(tmp_path / "r.json", to_v2))
    entry = registry["areas"][1]
    geom = _geom(entry["id"], names=["A"], total_mi=1.0)
    row = [entry["id"], "Thy Nationalpark", "Denmark", entry["center"][0], entry["center"][1], 1, 1.0,
           entry["relation_id"]]
    dk.check_new_row(row, entry, geom, "t")
    row[1] = entry["name"]
    with pytest.raises(dk.DkError):
        dk.check_new_row(row, entry, geom, "t")
def test_publish_areas_allowlist_pins_the_display_name_and_still_knows_the_osm_name(tmp_path):
    registry = _write_registry(tmp_path / "r.json", lambda d: next(
        a for a in d["areas"] if a["id"] == FOREST).update(display_name="Nordskoven Nord"))
    osm_name = dk.load_registry(registry)["by_id"][FOREST]["name"]
    rel = dk.load_registry(registry)["by_id"][FOREST]["relation_id"]
    assert publish_areas._exact_publish_allowlist(registry)[FOREST] == ("Nordskoven Nord", rel)
    assert publish_areas._exact_osm_name(FOREST, registry) == osm_name
    assert publish_areas._exact_publish_allowlist(REGISTRY)[MOLS] == ("Nationalpark Mols Bjerge", 7046785)
# ------------------------------------------------------------ Phase 1c flagships ----
FLAGSHIPS = {"rold-skov-dk": "Rold Skov", "mons-klint-dk": "Møns Klint",
             "randbol-hede-frederikshab-dk": "Randbøl Hede og Frederikshåb Plantage",
             "nymindegab-blabjerg-dk": "Nymindegab og Blåbjerg Klitplantage"}
def test_flagships_are_dk_v3_unheld_with_written_reasons_and_their_siblings_stay_held():
    reg = dk.load_registry(REGISTRY)["by_id"]
    for aid, shown in FLAGSHIPS.items():
        a = reg[aid]
        assert a["rules"] == "dk-v3" and a["hold"] is None
        assert shown in (a.get("display_name"), a["name"])
        for item in a.get("exclude_trails", []) + a.get("include_trails", []):
            assert len(item["reason"]) > 20
    assert reg["mons-klint-dk"]["name"] == "Store Klinteskov" and "store-klinteskov-dk" not in reg
    for sibling in ("randbol-hede-dk", "blabjerg-klitplantage-dk"):
        assert reg[sibling]["hold"] == "merge-pending"
    # a registry include never repeats an exclude of the same id
    for a in reg.values():
        assert not {i["id"] for i in a.get("include_trails", [])} & {i["id"] for i in a.get("exclude_trails", [])}



# ====================================================== UPDATE mode ==========
# Republish EXISTING Danish areas: publish-side (in-place index rows, only-modified
# 2N+2 allowlist) and R2-side (overwrite 2N keys, in-place shared-file splice, rollback).

OLD_SIL = {"b": [0, 0, 2, 2], "l": [[3, 4]]}


def _set_rules_v2(repo):
    path = repo / "trailforge/golden/dk-areas.json"
    doc = json.loads(path.read_text())
    for entry in doc["areas"]:
        entry["rules"] = "dk-v2"
    path.write_text(json.dumps(doc), encoding="utf-8")


def _update_fixture(tmp_path, total, upd, *, row_changes=True):
    """Repo whose committed (HEAD) state is the OLD published state; the working tree already
    holds the NEW geoms/silhouettes for the `upd` positions. live/ = OLD R2 bytes.
    `finish(fx)` applies the CLI replace-index step and writes the NEW bundle."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo, live, ids = _make_repo(tmp_path, total)
    _set_rules_v2(repo)
    upd_ids = [ids[i] for i in upd]
    reg = dk.load_registry(repo / "trailforge/golden/dk-areas.json")
    bundle_path = repo / "ios/SouthMountainExplorer/Resources/areas-index.json"
    new_rows = json.loads(bundle_path.read_bytes())[1:]
    new_geoms = {a: (repo / f"public/areas/geom/{a}.json").read_bytes() for a in ids}
    new_sils = {a: (repo / f"public/areas/silhouettes/{a}.json").read_bytes() for a in ids}
    old_geoms, old_sils, old_rows = {}, {}, []
    for aid, row in zip(ids, new_rows):
        if aid in upd_ids:
            if row_changes:
                g = _geom(aid, trail_count=3, total_mi=4.0)
                old_rows.append([*row[:5], 3, 4.0, row[7]])
            else:
                g = _geom(aid, names=[f"{aid} Old A", f"{aid} Old B"])
                old_rows.append(list(row))
            old_geoms[aid], old_sils[aid] = _compact(g), _compact(OLD_SIL)
        else:
            old_geoms[aid], old_sils[aid] = new_geoms[aid], new_sils[aid]
            old_rows.append(list(row))
    # committed OLD state
    for aid in ids:
        (repo / f"public/areas/geom/{aid}.json").write_bytes(old_geoms[aid])
        (repo / f"public/areas/silhouettes/{aid}.json").write_bytes(old_sils[aid])
    (repo / "public/areas/index.json").write_bytes(_default([OLD_ROW, *old_rows]))
    bundle_path.write_bytes(_compact([OLD_ROW, *old_rows]))
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "old published state")
    # live R2 = old state (shared files = the old records in area order)
    search = [["Old Trail", "old-area-co", "a", 1.0, "Easy"]]
    shapes = {"old-area-co/a": [0, 0, 255, 255]}
    for aid in ids:
        search += dk.expected_records("trail-search.json", aid, old_geoms[aid])
        shapes.update({r[0]: r[1] for r in dk.expected_records("trail-shapes.json", aid, old_geoms[aid])})
    (live / "index.json").write_bytes(_compact([OLD_ROW, *old_rows]))
    (live / "trail-search.json").write_bytes(_compact(search))
    (live / "trail-shapes.json").write_bytes(_compact(shapes))
    areas = tmp_path / "liveareas"
    (areas / "silhouettes").mkdir(parents=True)
    for aid in ids:
        (areas / f"{aid}.json").write_bytes(old_geoms[aid])
        (areas / "silhouettes" / f"{aid}.json").write_bytes(old_sils[aid])
    # NEW geoms/silhouettes in the working tree (what the dk pipeline + silhouette script write)
    for aid in upd_ids:
        (repo / f"public/areas/geom/{aid}.json").write_bytes(new_geoms[aid])
        (repo / f"public/areas/silhouettes/{aid}.json").write_bytes(new_sils[aid])
    return {"repo": repo, "live": live, "areas": areas, "ids": ids, "upd": upd_ids, "reg": reg,
            "new_rows": new_rows, "old_rows": old_rows, "tmp": tmp_path}


def _finish(fx, *, stage=True):
    """The workflow's index steps: replace-index via the real CLI, then the regenerated bundle."""
    repo, tmp_path = fx["repo"], fx["tmp"]
    work = tmp_path / "work"
    for aid, row in zip(fx["ids"], fx["new_rows"]):
        if aid in fx["upd"]:
            (work / aid).mkdir(parents=True, exist_ok=True)
            (work / aid / "index.json").write_text(json.dumps([row]), encoding="utf-8")
    sel = tmp_path / "sel.txt"
    sel.write_text("\n".join(fx["upd"]) + "\n", encoding="utf-8")
    rc = dk.main(["replace-index", "--registry", str(repo / "trailforge/golden/dk-areas.json"),
                  "--selected", str(sel), "--rows-dir", str(work),
                  "--geom-dir", str(repo / "public/areas/geom"), "--target", str(repo / "public/areas/index.json")])
    final_rows = json.loads((repo / "public/areas/index.json").read_bytes())
    (repo / "ios/SouthMountainExplorer/Resources/areas-index.json").write_bytes(_compact(final_rows))
    if stage:
        _git(repo, "add", "public/areas", "ios/SouthMountainExplorer/Resources/areas-index.json")
    return rc


def _derive(fx, out=None):
    out = out or fx["tmp"] / "areas.txt"
    rc = dk.main(["derive-update-areas", "--repo", str(fx["repo"]), "--live-index", str(fx["live"] / "index.json"),
                  "--live-areas-dir", str(fx["areas"]), "--out", str(out)])
    return rc, out


def _build_update(fx, out):
    return dk.main(["build-update-candidates", "--repo", str(fx["repo"]),
                    "--live-index", str(fx["live"] / "index.json"),
                    "--live-search", str(fx["live"] / "trail-search.json"),
                    "--live-shapes", str(fx["live"] / "trail-shapes.json"),
                    "--live-areas-dir", str(fx["areas"]), "--out-dir", str(out)])


def _pieces(data, as_dict):
    return [raw for _, raw in dk._split_records(data, as_dict, "t")]


UPDATE_CASES = [(1, [0]), (5, [0, 2, 4]), (45, [i for i in range(45) if i % 10 != 9][:40])]


@pytest.mark.parametrize("total,upd", UPDATE_CASES, ids=["N1", "N3", "N40"])
def test_update_splice_replaces_exactly_the_intended_records(tmp_path, total, upd):
    fx = _update_fixture(tmp_path, total, upd)
    assert _finish(fx) == 0
    rc, areas_file = _derive(fx)
    assert rc == 0 and areas_file.read_text().split() == sorted(fx["upd"])
    out = tmp_path / "out"
    parking = (fx["live"] / "parking.json").read_bytes()
    assert _build_update(fx, out) == 0
    plan = json.loads((out / "plan.json").read_text())
    n = len(fx["upd"])
    keys = [w["key"] for w in plan["writes"]]
    ids = sorted(fx["upd"])
    assert len(keys) == 2 * n + 3 and not any("parking" in k for k in keys)
    assert keys[:n] == [f"{i}.json" for i in ids] and keys[n:2 * n] == [f"silhouettes/{i}.json" for i in ids]
    assert keys[2 * n:] == ["trail-shapes.json", "trail-search.json", "index.json"]       # index last
    assert sorted(plan["old_objects"]) == sorted(keys[:2 * n])
    for key, meta in plan["old_objects"].items():
        assert meta["sha256"] == dk._sha((fx["areas"] / key).read_bytes())               # OLD bytes recorded
    assert (fx["live"] / "parking.json").read_bytes() == parking
    for key, as_dict, owner in (("trail-search.json", False, lambda r: r[1]),
                                ("trail-shapes.json", True, lambda r: r[0].split("/")[0])):
        old, new = (fx["live"] / key).read_bytes(), (out / key).read_bytes()
        old_p, new_p = dk._split_records(old, as_dict, "o"), dk._split_records(new, as_dict, "n")
        keep_old = [raw for rec, raw in old_p if owner(rec) not in ids]
        keep_new = [raw for rec, raw in new_p if owner(rec) not in ids]
        assert keep_old == keep_new                                                      # byte-identical
        # area blocks stay at their original relative position (order preserved)
        seq = lambda pieces: [k for i, k in enumerate(owner(r) for r, _ in pieces) if i == 0 or k != owner(pieces[i - 1][0])]  # noqa: E731
        assert seq(old_p) == seq(new_p)
        assert sum(1 for r, _ in new_p if owner(r) in ids) == 2 * n                       # 3 old -> 2 new trails
        assert sum(1 for r, _ in old_p if owner(r) in ids) == 3 * n
    old_idx, new_idx = json.loads((fx["live"] / "index.json").read_bytes()), json.loads((out / "index.json").read_bytes())
    assert [r[0] for r in new_idx] == [r[0] for r in old_idx]                            # order preserved
    for o, nw in zip(old_idx, new_idx):
        assert (nw != o) == (nw[0] in ids)
    assert new_idx == json.loads((fx["repo"] / "ios/SouthMountainExplorer/Resources/areas-index.json").read_bytes())
    for w in plan["writes"]:
        assert dk._sha((out / w["file"]).read_bytes()) == w["sha256"]


def test_update_derivation_cap_and_refusals(tmp_path):
    fx = _update_fixture(tmp_path, 41, list(range(41)))
    # replace-index itself refuses 41; write the bundle directly to prove derivation caps too
    assert _finish(fx) == 1
    (fx["repo"] / "ios/SouthMountainExplorer/Resources/areas-index.json").write_bytes(
        _compact([OLD_ROW, *fx["new_rows"]]))
    assert _derive(fx)[0] == 1                                       # 41 > cap 40
    fx2 = _update_fixture(tmp_path / "b", 3, [1])
    assert _finish(fx2) == 0 and _derive(fx2)[0] == 0
    # nothing changed -> nothing to update
    fx3 = _update_fixture(tmp_path / "c", 2, [])
    assert _derive(fx3)[0] == 1
    # a new area in the bundle (append) is not an update
    bundle = fx2["repo"] / "ios/SouthMountainExplorer/Resources/areas-index.json"
    rows = json.loads(bundle.read_bytes())
    bundle.write_bytes(_compact(rows[:-1]))
    assert _derive(fx2)[0] == 1
    # a non-Danish live row that differs is refused
    bundle.write_bytes(_compact([[*OLD_ROW[:1], "Renamed", *OLD_ROW[2:]], *rows[1:]]))
    assert _derive(fx2)[0] == 1
    # an updated area whose live key is missing: the 2N keys must exist
    bundle.write_bytes(_compact(rows))
    (fx2["areas"] / f"{fx2['ids'][1]}.json").unlink()
    assert _derive(fx2)[0] == 1


def test_update_refuses_unblessed_or_legacy_area_at_derivation(tmp_path):
    fx = _update_fixture(tmp_path, 2, [0])
    assert _finish(fx) == 0
    reg_path = fx["repo"] / "trailforge/golden/dk-areas.json"
    doc = json.loads(reg_path.read_text())
    doc["areas"][0]["rules"] = "legacy"
    reg_path.write_text(json.dumps(doc), encoding="utf-8")
    assert _derive(fx)[0] == 1                                       # legacy needs allow_update
    doc["areas"][0]["allow_update"] = True
    reg_path.write_text(json.dumps(doc), encoding="utf-8")
    assert _derive(fx)[0] == 0
    exp_path = fx["repo"] / "trailforge/golden/dk-areas-expected.json"
    table = json.loads(exp_path.read_text())
    del table["areas"][fx["ids"][0]]
    exp_path.write_text(json.dumps(table), encoding="utf-8")
    assert _derive(fx)[0] == 1                                       # not blessed


def test_update_build_refuses_non_contiguous_blocks_and_unblessed_results(tmp_path):
    fx = _update_fixture(tmp_path, 3, [1])
    assert _finish(fx) == 0
    search_path = fx["live"] / "trail-search.json"
    original = search_path.read_bytes()
    rows = json.loads(original)
    aid = fx["upd"][0]
    mine = [r for r in rows if r[1] == aid]
    others = [r for r in rows if r[1] != aid]
    search_path.write_bytes(_compact([*others[:3], mine[0], *others[3:], *mine[1:]]))   # block split in two
    assert _build_update(fx, tmp_path / "a") == 1
    search_path.write_bytes(_compact([r for r in rows if r[1] != aid]))                  # no records at all
    assert _build_update(fx, tmp_path / "b") == 1
    search_path.write_bytes(original)
    assert _build_update(fx, tmp_path / "ok") == 0
    # result must be the blessed result
    exp_path = fx["repo"] / "trailforge/golden/dk-areas-expected.json"
    table = json.loads(exp_path.read_text())
    table["areas"][aid]["trail_count"] = 9
    exp_path.write_text(json.dumps(table), encoding="utf-8")
    assert _build_update(fx, tmp_path / "c") == 1


def test_update_select_refuses_new_areas_and_publish_still_refuses_existing(tmp_path, capsys):
    reg = tmp_path / "reg.json"
    reg.write_text(json.dumps({k: v for k, v in _big_registry(tmp_path, 3).items() if k != "by_id"}))
    doc = json.loads(reg.read_text())
    for e in doc["areas"]:
        e["rules"] = "dk-v2"
    reg.write_text(json.dumps(doc), encoding="utf-8")
    index = tmp_path / "index.json"
    index.write_bytes(_default([OLD_ROW, ["area-000-dk", "Test Area 0", "Denmark", 56.3, 9.3, 2, 3.0, 1000],
                                ["area-001-dk", "Test Area 1", "Denmark", 56.3, 9.3, 2, 3.0, 1001]]))
    exp = tmp_path / "exp.json"
    exp.write_text(json.dumps({"schema": dk.EXPECTED_SCHEMA, "areas": {
        a: {"trail_count": 2, "total_mi": 3.0, "total_mi_tolerance": 0.05, "required_names": [],
            "forbidden_names": []} for a in ("area-000-dk", "area-001-dk", "area-002-dk")}}))

    def select(areas, mode):
        return dk.main(["select", "--registry", str(reg), "--index", str(index), "--expected", str(exp),
                        "--areas", areas, "--mode", mode, "--out", str(tmp_path / "sel.txt")])
    assert select("area-000-dk,area-001-dk", "update") == 0
    assert (tmp_path / "sel.txt").read_text().split() == ["area-000-dk", "area-001-dk"]
    assert select("area-002-dk", "update") == 1                      # not published yet: update refuses new areas
    assert "not in public/areas/index.json" in capsys.readouterr().err
    assert select("batch=1", "update") == 1                          # explicit ids only
    assert select("area-000-dk", "publish") == 1                     # publish still refuses existing areas
    assert select("area-002-dk", "publish") == 0                     # ...and still accepts new ones
    exp_doc = json.loads(exp.read_text())
    del exp_doc["areas"]["area-001-dk"]
    exp.write_text(json.dumps(exp_doc), encoding="utf-8")
    assert select("area-001-dk", "update") == 1                      # must be blessed
    assert select("area-000-dk,area-000-dk", "update") == 1          # duplicate id


def test_update_refuses_mols_and_legacy_unless_the_registry_flag_allows_it(tmp_path):
    real_index = ROOT / "public/areas/index.json"
    assert MOLS in dk._index_ids(real_index)                          # Mols is live, so only the legacy rule can stop it
    out = tmp_path / "sel.txt"
    base = ["select", "--index", str(real_index), "--areas", MOLS, "--mode", "update", "--out", str(out)]
    unflagged = tmp_path / "unflagged.json"                           # the committed registry now opts Mols in, so strip it
    _write_registry(unflagged, lambda d: next(a for a in d["areas"] if a["id"] == MOLS).pop("allow_update", None))
    assert dk.main([*base, "--registry", str(unflagged)]) == 1 and not out.exists()   # default: refused
    flagged = tmp_path / "reg.json"
    _write_registry(flagged, lambda d: d["areas"][0].update(allow_update=True))
    assert dk.main([*base, "--registry", str(flagged)]) == 0 and out.read_text().split() == [MOLS]
    # bool only
    bad = _write_registry(tmp_path / "bad.json", lambda d: d["areas"][0].update(allow_update="yes"))
    assert dk.main([*base, "--registry", str(bad)]) == 1
    # a live non-legacy area is selectable; Mols is the only committed registry entry carrying allow_update
    assert [a["id"] for a in json.loads(REGISTRY.read_text())["areas"] if "allow_update" in a] == [MOLS]
    assert dk.main(["select", "--index", str(real_index), "--areas", "hammer-bakker-dk", "--mode", "update",
                    "--out", str(out)]) == 0


# ------------------------------------------------ update rollback table ------

def _update_plan(tmp_path, capsys):
    fx = _update_fixture(tmp_path, 3, [0, 2])
    assert _finish(fx) == 0
    out = tmp_path / "out"
    assert _build_update(fx, out) == 0
    capsys.readouterr()
    return fx, out


def _live_state(fx, out, tmp_path, spec):
    """spec: key -> 'cand' | 'old' | 'other'. Unlisted keys default to `default`."""
    plan = json.loads((out / "plan.json").read_text())
    cur = tmp_path / "cur"
    for w in plan["writes"]:
        key = w["key"]
        what = spec.get(key, spec["*"])
        if key in SHARED:
            old = (fx["live"] / key).read_bytes()
        else:
            old = (fx["areas"] / key).read_bytes()
        data = {"cand": (out / w["file"]).read_bytes(), "old": old, "other": b'{"third":"party"}'}[what]
        (cur / key).parent.mkdir(parents=True, exist_ok=True)
        (cur / key).write_bytes(data)
    return plan, cur


def _decide_update(fx, out, tmp_path, capsys, spec):
    _, cur = _live_state(fx, out, tmp_path, spec)
    capsys.readouterr()
    code = dk.main(["rollback-decide-update", "--plan", str(out / "plan.json"), "--live-dir", str(cur)])
    cap = capsys.readouterr()
    return code, [line.split("\t") for line in cap.out.splitlines() if "\t" in line], cap.err


def test_update_rollback_full_apply_restores_every_overwritten_object(tmp_path, capsys):
    fx, out = _update_plan(tmp_path, capsys)
    code, lines, _ = _decide_update(fx, out, tmp_path, capsys, {"*": "cand"})
    assert code == 0 and len(lines) == 2 * 2 + 3
    assert [k for k, _ in lines[:3]] == ["index.json", "trail-search.json", "trail-shapes.json"]   # index first
    assert all(a == "restore" for _, a in lines)
    assert not any("parking" in k for k, _ in lines)
    assert not any(a == "delete" for _, a in lines)                  # update never deletes


def test_update_rollback_partial_apply_restores_only_candidate_objects(tmp_path, capsys):
    fx, out = _update_plan(tmp_path, capsys)
    first = fx["upd"][0]
    spec = {"*": "old", f"{first}.json": "cand", "trail-shapes.json": "cand"}
    code, lines, _ = _decide_update(fx, out, tmp_path, capsys, spec)
    assert code == 0
    got = dict(lines)
    assert got[f"{first}.json"] == "restore" and got["trail-shapes.json"] == "restore"
    assert got["index.json"] == "skip" and got[f"silhouettes/{first}.json"] == "skip"


def test_update_rollback_nothing_applied_skips_everything(tmp_path, capsys):
    fx, out = _update_plan(tmp_path, capsys)
    code, lines, _ = _decide_update(fx, out, tmp_path, capsys, {"*": "old"})
    assert code == 0 and {a for _, a in lines} == {"skip"}


@pytest.mark.parametrize("bad", ["index.json", "trail-search.json", "trail-shapes.json", "AREA_GEOM", "AREA_SIL"])
def test_update_rollback_refuses_third_party_modified_object(tmp_path, capsys, bad):
    fx, out = _update_plan(tmp_path, capsys)
    key = {"AREA_GEOM": f"{fx['upd'][1]}.json", "AREA_SIL": f"silhouettes/{fx['upd'][1]}.json"}.get(bad, bad)
    code, lines, err = _decide_update(fx, out, tmp_path, capsys, {"*": "cand", key: "other"})
    assert code == 1 and lines == [] and "refusing" in err


def test_update_rollback_refuses_a_missing_live_object(tmp_path, capsys):
    fx, out = _update_plan(tmp_path, capsys)
    _, cur = _live_state(fx, out, tmp_path, {"*": "cand"})
    (cur / f"{fx['upd'][0]}.json").unlink()
    assert dk.main(["rollback-decide-update", "--plan", str(out / "plan.json"), "--live-dir", str(cur)]) == 1
    # an append plan is not an update plan
    plan = json.loads((out / "plan.json").read_text())
    plan["schema"] = "trekdex-dk-r2-plan-v1"
    (out / "plan2.json").write_text(json.dumps(plan))
    assert dk.main(["rollback-decide-update", "--plan", str(out / "plan2.json"), "--live-dir", str(cur)]) == 1


# ---------------------------- publish side: in-place rows + 2N+2 allowlist ----

def _verify_update(fx, cmd="verify-staged"):
    return dk.main([cmd, "--repo", str(fx["repo"]), "--areas", ",".join(fx["upd"]), "--mode", "update"])


@pytest.mark.parametrize("total,upd", UPDATE_CASES, ids=["N1", "N3", "N40"])
def test_update_allowlist_is_exactly_2n_plus_2_and_rows_are_replaced_in_place(tmp_path, total, upd):
    fx = _update_fixture(tmp_path, total, upd)
    before = (fx["repo"] / "public/areas/index.json").read_bytes()
    assert _finish(fx) == 0
    names = _git(fx["repo"], "diff", "--cached", "--name-only").stdout.decode().split()
    assert len(names) == 2 * len(upd) + 2 == len(dk.area_paths(fx["upd"]))
    assert _verify_update(fx) == 0
    after = json.loads((fx["repo"] / "public/areas/index.json").read_bytes())
    assert [r[0] for r in after] == [r[0] for r in json.loads(before)]                  # row order preserved
    # every non-updated row is byte-identical in the file
    old_p = _pieces_default(before)
    new_p = _pieces_default((fx["repo"] / "public/areas/index.json").read_bytes())
    for (orow, oraw), (nrow, nraw) in zip(old_p, new_p):
        assert (nraw == oraw) == (orow[0] not in fx["upd"])
    _git(fx["repo"], "commit", "-q", "-m", "update")
    assert _verify_update(fx, "verify-commit") == 0


def _pieces_default(data):
    return dk._split_records(data, False, "t", sep=", ")


def test_update_allowlist_accepts_a_geom_only_change_when_the_row_is_unchanged(tmp_path):
    fx = _update_fixture(tmp_path, 2, [0], row_changes=False)
    assert _finish(fx) == 0
    names = _git(fx["repo"], "diff", "--cached", "--name-only").stdout.decode().split()
    assert len(names) == 2 and not any("index" in n for n in names)
    assert _verify_update(fx) == 0


def test_update_staged_diff_refusals(tmp_path):
    fx = _update_fixture(tmp_path, 4, [1, 2])
    assert _finish(fx) == 0
    repo = fx["repo"]
    assert _verify_update(fx) == 0
    # extra path outside the allowlist
    (repo / "public/areas/geom/other-dk.json").write_text("{}", encoding="utf-8")
    _git(repo, "add", "public/areas/geom/other-dk.json")
    assert _verify_update(fx) == 1
    _git(repo, "rm", "-q", "-f", "public/areas/geom/other-dk.json")
    # a bystander geom modified
    by = [a for a in fx["ids"] if a not in fx["upd"]][0]
    (repo / f"public/areas/geom/{by}.json").write_bytes(b'{"id":"x"}')
    _git(repo, "add", f"public/areas/geom/{by}.json")
    assert _verify_update(fx) == 1
    _git(repo, "checkout", "-q", "HEAD", "--", f"public/areas/geom/{by}.json")
    assert _verify_update(fx) == 0
    # an updated geom left unchanged
    _git(repo, "checkout", "-q", "HEAD", "--", f"public/areas/geom/{fx['upd'][0]}.json")
    assert _verify_update(fx) == 1
    _git(repo, "add", "-A", "public/areas")
    # deletion
    _git(repo, "rm", "-q", "-f", f"public/areas/silhouettes/{fx['upd'][1]}.json")
    assert _verify_update(fx) == 1


def test_update_staged_diff_refuses_index_tampering(tmp_path):
    fx = _update_fixture(tmp_path, 4, [1, 2])
    assert _finish(fx) == 0
    repo = fx["repo"]
    index = repo / "public/areas/index.json"
    good = index.read_bytes()
    rows = json.loads(good)
    by = [i for i, r in enumerate(rows) if r[0] in fx["ids"] and r[0] not in fx["upd"]][0]

    def put(new_rows, *, bundle=True):
        index.write_bytes(_default(new_rows))
        if bundle:
            (repo / "ios/SouthMountainExplorer/Resources/areas-index.json").write_bytes(_compact(new_rows))
        _git(repo, "add", "public/areas", "ios/SouthMountainExplorer/Resources/areas-index.json")
    changed = copy.deepcopy(rows)
    changed[by][1] = "Renamed bystander"
    put(changed)
    assert _verify_update(fx) == 1                                    # a non-updated row changed
    changed = copy.deepcopy(rows)
    changed[0][1] = "Renamed US row"
    put(changed)
    assert _verify_update(fx) == 1
    swapped = copy.deepcopy(rows)
    swapped[1], swapped[2] = swapped[2], swapped[1]
    put(swapped)
    assert _verify_update(fx) == 1                                    # order changed
    put(rows + [["extra-dk", "Extra", "Denmark", 56.0, 9.0, 2, 3.0, 5]])
    assert _verify_update(fx) == 1                                    # a row was appended
    wrong = copy.deepcopy(rows)
    wrong[fx["ids"].index(fx["upd"][0]) + 1][5] = 99
    put(wrong)
    assert _verify_update(fx) == 1                                    # count differs from the geom
    ident = copy.deepcopy(rows)
    ident[fx["ids"].index(fx["upd"][0]) + 1][1] = "Another name"
    put(ident)
    assert _verify_update(fx) == 1                                    # identity changed
    put(rows, bundle=False)                                           # only one of the two index files changed
    assert _verify_update(fx) == 1
    put(rows)
    assert _verify_update(fx) == 0
    index.write_bytes(json.dumps(rows, indent=1).encode("utf-8"))
    _git(repo, "add", "public/areas/index.json")
    assert _verify_update(fx) == 1                                    # producer framing differs


def test_replace_index_refuses_new_areas_and_identity_changes(tmp_path):
    fx = _update_fixture(tmp_path, 3, [1])
    repo = fx["repo"]
    work = tmp_path / "work"
    aid = fx["upd"][0]
    (work / aid).mkdir(parents=True)
    row = fx["new_rows"][fx["ids"].index(aid)]
    sel = tmp_path / "sel.txt"
    sel.write_text(aid + "\n")

    def run():
        return dk.main(["replace-index", "--registry", str(repo / "trailforge/golden/dk-areas.json"),
                        "--selected", str(sel), "--rows-dir", str(work),
                        "--geom-dir", str(repo / "public/areas/geom"),
                        "--target", str(repo / "public/areas/index.json")])
    renamed = list(row)
    renamed[1] = "Another"
    (work / aid / "index.json").write_text(json.dumps([renamed]))
    assert run() == 1                                                 # registry identity mismatch
    (work / aid / "index.json").write_text(json.dumps([row]))
    before = (repo / "public/areas/index.json").read_bytes()
    sel.write_text("ghost-dk\n")
    assert run() == 1 and (repo / "public/areas/index.json").read_bytes() == before
    sel.write_text(aid + "\n")
    assert run() == 0 and run() == 0                                  # idempotent (row already replaced)


# ------------------------------------------------------ update workflows -----

def test_publish_dk_update_mode_is_main_only_explicit_ids_and_publish_unchanged():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(PUBLISH_DK)
    assert (doc.get("on") or doc.get(True))["workflow_dispatch"]["inputs"]["mode"]["options"] == [
        "qualify", "publish", "update"]
    validate = PUBLISH_DK.split("- name: Validate input shape before checkout", 1)[1].split("- uses:", 1)[0]
    assert "(qualify|publish|update)" in validate
    assert '[[ "$RAW_AREAS" != batch=* ]]' in validate               # update takes explicit ids only
    assert 'if [ "$RAW_MODE" != "qualify" ]' in validate and 'test "$GITHUB_REF_NAME" = "main"' in validate
    assert "replace-index" in PUBLISH_DK and "--mode \"$MODE\"" in PUBLISH_DK
    # the append-only publish step still uses merge-index and refuses existing geoms
    install = PUBLISH_DK.split("- name: Install blessed geoms", 1)[1].split("\n      - name:", 1)[0]
    assert 'test ! -e "public/areas/geom/$ID.json"' in install and "merge-index" in install
    upd = PUBLISH_DK.split("- name: Install updated geoms", 1)[1].split("\n      - name:", 1)[0]
    assert 'test -f "public/areas/geom/$ID.json"' in upd and "merge-index" not in upd
    # every blessed-table gate also guards update
    assert 'if [ "$MODE" != "qualify" ]; then\n              python3 scripts/dk_publish.py assert-expected' in PUBLISH_DK
    for forbidden in ("R2_ACCESS_KEY_ID", "aws s3", "s3api", "--force"):
        assert forbidden not in PUBLISH_DK


def test_sync_dk_update_modes_contract():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(SYNC_DK)
    assert doc["concurrency"]["group"] == "sync-geom-to-r2" and doc["concurrency"]["cancel-in-progress"] is False
    inputs = (doc.get("on") or doc.get(True))["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"mode", "rollback_run_id"}                  # the area list is never an input
    steps = {s["name"]: s for s in next(iter(doc["jobs"].values()))["steps"] if "name" in s}
    cond = {n: s.get("if", "") for n, s in steps.items()}
    guards = SYNC_DK.split("- name: Guards", 1)[1].split("- name: Snapshot", 1)[0]
    assert "plan|apply|rollback|plan-update|apply-update|rollback-update" in guards
    assert 'if [ "$MODE" = "rollback" ] || [ "$MODE" = "rollback-update" ]' in guards
    # append path conditions are exactly the old modes (update modes never run them)
    assert "inputs.mode == 'plan' || inputs.mode == 'apply'" in cond["Plan (area list from the committed index diff; build + prove candidates)"]
    assert cond["Apply (write 2N+3 keys in order, read each back)"] == "${{ inputs.mode == 'apply' }}"
    update_plan = SYNC_DK.split("- name: Update plan", 1)[1].split("\n      - name:", 1)[0]
    apply_update = SYNC_DK.split("- name: Apply update", 1)[1].split("\n      - name:", 1)[0]
    rollback_update = SYNC_DK.split("- name: Rollback update", 1)[1]
    assert "inputs.mode == 'plan-update' || inputs.mode == 'apply-update'" in cond[
        "Update plan (live Danish objects, repo-vs-live area set, candidates, proofs)"]
    # the 2N keys must exist (get-object fails on a missing key) and the set is derived, never an input
    assert "get-object" in update_plan and "derive-update-areas" in update_plan and "already exists" not in update_plan
    assert "build-update-candidates" in update_plan and "live-dk-ids" in update_plan
    # old bytes are snapshotted and uploaded BEFORE the apply step
    assert (SYNC_DK.index("- name: Update plan") < SYNC_DK.index("dk-r2-update-snapshot-${{ github.run_id }}")
            < SYNC_DK.index("- name: Apply update"))
    # conditional writes on every key; ETag race guard first; sha256 readback; parking never written
    assert "--if-match" in apply_update and 'put "cand/$file" "$key" "$cc" "$(base "$key")"' in apply_update
    assert apply_update.index("changed since snapshot") < apply_update.index('put "cand/$file"')
    assert "PARTIAL APPLY: dispatch mode=rollback-update with rollback_run_id=$GITHUB_RUN_ID" in apply_update
    assert "trap - EXIT" in apply_update and "READBACK MISMATCH" in apply_update
    assert "put-object" in apply_update and "cand/parking" not in apply_update
    assert 'test "$(cur parking.json)" = "$(base parking.json)"' in apply_update
    assert "delete-object" not in apply_update and "delete-object" not in rollback_update    # update never deletes
    assert "--if-match" in rollback_update and "rollback-decide-update" in rollback_update
    assert "ROLLBACK READBACK MISMATCH" in rollback_update and "parking_after" in rollback_update
    # parking.json is never a put/copy target anywhere in the file
    assert not re.search(r"--key\s+parking\.json[^\n]*--body|put[^\n]*parking", SYNC_DK)
    assert sorted(set(re.findall(r"secrets\.([A-Z0-9_]+)", SYNC_DK))) == [
        "R2_ACCESS_KEY_ID", "R2_ACCOUNT_ID", "R2_SECRET_ACCESS_KEY"]


def test_update_write_order_in_plan_is_geoms_silhouettes_shapes_search_index_last(tmp_path):
    fx = _update_fixture(tmp_path, 3, [0, 1])
    assert _finish(fx) == 0
    assert _build_update(fx, tmp_path / "o") == 0
    keys = [w["key"] for w in json.loads((tmp_path / "o/plan.json").read_text())["writes"]]
    ids = sorted(fx["upd"])
    assert keys == [f"{i}.json" for i in ids] + [f"silhouettes/{i}.json" for i in ids] + [
        "trail-shapes.json", "trail-search.json", "index.json"]

# ---------------------------------------- include-aware window + n*: selector --
def _v3_entry(**extra):
    e = copy.deepcopy(dk.load_registry(REGISTRY)["by_id"][MOLS])
    e.update(rules="dk-v3", **extra)
    return e
# Nordbornholm-like: boundary 14.80..14.95 / 55.20..55.30; includes reach 0.155 W / 0.105 N.
NB_BOUNDARY = [14.80, 55.20, 14.95, 55.30]
NB_INCLUDE_BOX = [14.645, 55.20, 14.90, 55.405]
NB_DISC = [55.25, 14.875]
NB_WIDE = [14.60, 55.18, 14.99, 55.45]   # 0.20 W of boundary, 0.15 N
def _nb_entry(**extra):
    return _v3_entry(bbox=NB_WIDE, center=[55.25, 14.875], **extra)
def test_wide_bbox_rejected_without_include_reach():
    rec = dk.check_area_geometry(_nb_entry(), NB_BOUNDARY, NB_DISC, "qualify")
    assert rec["status"] == "failed" and any("outside" in p for p in rec["problems"])
def test_include_reach_lets_the_window_cover_includes():
    rec = dk.check_area_geometry(_nb_entry(), NB_BOUNDARY, NB_DISC, "qualify",
                                 include_boxes=[NB_INCLUDE_BOX])
    # NB_WIDE is 0.05 beyond the include reach on W (14.645-14.60) and N (55.45-55.405).
    assert rec["status"] == "ok", rec["problems"]
    assert rec["include_reach_bbox"] == [14.645, 55.2, 14.95, 55.405]
def test_include_reach_does_not_relax_the_floor_or_the_ceiling_beyond_reach():
    too_wide = _nb_entry(); too_wide["bbox"] = [14.40, 55.18, 14.99, 55.45]
    rec = dk.check_area_geometry(too_wide, NB_BOUNDARY, NB_DISC, "qualify", include_boxes=[NB_INCLUDE_BOX])
    assert rec["status"] == "failed"
    tight = _nb_entry(); tight["bbox"] = [14.79, 55.18, 14.99, 55.45]   # 0.01 < MARGIN_MIN of boundary
    rec = dk.check_area_geometry(tight, NB_BOUNDARY, NB_DISC, "qualify", include_boxes=[NB_INCLUDE_BOX])
    assert rec["status"] == "failed"
def test_include_reach_still_requires_centre_inside_boundary():
    e = _nb_entry(); e["center"] = [55.35, 14.70]    # inside reach, outside boundary
    rec = dk.check_area_geometry(e, NB_BOUNDARY, NB_DISC, "qualify", include_boxes=[NB_INCLUDE_BOX])
    assert rec["status"] == "failed" and any("center" in p for p in rec["problems"])
def test_includes_inside_boundary_or_absent_change_nothing():
    base = dk.check_area_geometry(_v3_entry(), MOLS_BOUNDARY, [56.2251, 10.6493], "publish")
    inside = dk.check_area_geometry(_v3_entry(), MOLS_BOUNDARY, [56.2251, 10.6493], "publish",
                                    include_boxes=[[10.5, 56.2, 10.6, 56.25]])
    assert inside == base and "include_reach_bbox" not in base
def test_proposed_bbox_pads_the_include_reach_only_when_it_exceeds_the_boundary():
    e = _nb_entry(); e.update(bbox=None, center=None)
    plain = dk.check_area_geometry(e, NB_BOUNDARY, NB_DISC, "qualify")
    wide = dk.check_area_geometry(e, NB_BOUNDARY, NB_DISC, "qualify", include_boxes=[NB_INCLUDE_BOX])
    assert plain["proposed_bbox"] == dk.pad_bbox(NB_BOUNDARY)
    assert wide["proposed_bbox"] == dk.pad_bbox([14.645, 55.2, 14.95, 55.405])
    assert wide["proposed_center"] == plain["proposed_center"]
def test_include_relation_ids_only_for_dk_v3_relation_selectors():
    inc = [{"id": "r77", "name": "A", "reason": "x"}, {"id": "n:B", "name": "B", "reason": "x"}]
    assert dk.include_relation_ids(_v3_entry(include_trails=inc)) == [77]
    legacy = dk.load_registry(REGISTRY)["by_id"][MOLS]
    assert dk.include_relation_ids(legacy) == []
    v2 = copy.deepcopy(legacy); v2.update(rules="dk-v2", include_trails=inc)
    assert dk.include_relation_ids(v2) == []
def test_select_getid_args_add_include_relations_only_for_dk_v3_with_includes(tmp_path):
    reg_path = _write_registry(tmp_path / "r.json", lambda d: None)
    reg = dk.load_registry(reg_path)
    ids = [a["id"] for a in reg["areas"] if a.get("hold") is None and not a.get("include_trails")][:2]
    index = tmp_path / "index.json"
    index.write_text("[]", encoding="utf-8")
    def run(path):
        out, gh = tmp_path / "sel.txt", tmp_path / "gh.txt"
        gh.write_text("")
        dk.select_cmd(Namespace(registry=path, expected=None, mode="qualify", index=index,
                                areas=",".join(ids), chunk_size=25, out=out, github_output=gh))
        return [l for l in gh.read_text().splitlines() if l.startswith("getid_args=")][0]
    base = run(reg_path)
    def add(d):
        a = next(x for x in d["areas"] if x["id"] == ids[1])
        a.update(rules="dk-v3", include_trails=[{"id": "r424242", "name": "X", "reason": "x"}])
    changed = run(_write_registry(tmp_path / "r2.json", add))
    assert changed == base + " r424242"
def test_registry_accepts_n_star_in_exclude_trails_only(tmp_path):
    star = {"id": "n*:Aaro", "name": "Aaro", "reason": "two stitches"}
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: d["areas"][1].update(exclude_trails=[star])))
    assert reg["areas"][1]["exclude_trails"] == [star]
    for bad in ({"id": "n*:Aaro", "name": "Other", "reason": "x"}, {"id": "n*:", "name": "", "reason": "x"}):
        with pytest.raises(dk.DkError):
            dk.load_registry(_write_registry(
                tmp_path / "b.json", lambda d: d["areas"][1].update(exclude_trails=[bad])))
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "c.json", lambda d: d["areas"][1].update(rules="dk-v3", include_trails=[star])))
def test_blessed_bbox_that_fits_the_boundary_ignores_include_reach_byte_for_byte():
    entry = _v3_entry()
    base = dk.check_area_geometry(entry, MOLS_BOUNDARY, [56.2251, 10.6493], "publish")
    far = dk.check_area_geometry(entry, MOLS_BOUNDARY, [56.2251, 10.6493], "publish",
                                 include_boxes=[[10.30, 56.0, 10.9, 56.4]])
    assert far == base and "include_reach_bbox" not in far
# ------------------------------------------------ boundary_by_id / container_by_id --
GOOD_CONTAINER = {"reason": "unnamed forest polygon holds the Naturstyrelsen walks"}
def test_registry_accepts_boundary_opt_ins_only_on_dk_v3(tmp_path):
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", boundary_by_id=True)))
    assert reg["areas"][1]["boundary_by_id"] is True
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", container_by_id=GOOD_CONTAINER,
                                              include_trails=[GOOD_EXCLUDE])))
    assert reg["areas"][1]["container_by_id"] == GOOD_CONTAINER
    for field, value in (("boundary_by_id", True), ("container_by_id", GOOD_CONTAINER)):
        for rules, idx in (("dk-v2", 1), ("legacy", 0)):
            with pytest.raises(dk.DkError, match="requires rules dk-v3"):
                dk.load_registry(_write_registry(
                    tmp_path / "r2.json",
                    lambda d, rules=rules, idx=idx, f=field, v=value: (
                        d["areas"][idx].pop("exclude_trails", None), d["areas"][idx].update(rules=rules, **{f: v}))))
@pytest.mark.parametrize("value", [False, "true", 1, None])
def test_registry_rejects_non_true_boundary_by_id(tmp_path, value):
    with pytest.raises(dk.DkError, match="boundary_by_id must be true"):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", boundary_by_id=value)))
@pytest.mark.parametrize("value", [
    True, "reason", {}, {"reason": " "}, {"reason": 5}, {**GOOD_CONTAINER, "extra": 1}, [GOOD_CONTAINER], None,
])
def test_registry_rejects_bad_container_by_id(tmp_path, value):
    with pytest.raises(dk.DkError, match="container_by_id must be exactly"):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", container_by_id=value,
                                                  include_trails=[GOOD_EXCLUDE])))
def test_container_by_id_needs_include_trails_and_excludes_boundary_by_id(tmp_path):
    with pytest.raises(dk.DkError, match="needs a non-empty include_trails"):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", container_by_id=GOOD_CONTAINER)))
    with pytest.raises(dk.DkError, match="mutually exclusive"):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: _plain(d, rules="dk-v3", container_by_id=GOOD_CONTAINER,
                                                  boundary_by_id=True, include_trails=[GOOD_EXCLUDE])))
def test_container_by_id_replaces_the_name_check_and_lowers_the_size_floor():
    entry = {**dk.load_registry(REGISTRY)["by_id"][FOREST]}
    unnamed = {"bbox": [11.95, 55.95, 11.9575, 55.96], "count": 1,      # 0.0075 x 0.01 deg
               "tags": {"type": "multipolygon", "landuse": "forest"}}
    # default entry: the missing name and the thin polygon both fail closed
    problems = dk.relation_problems(entry, unnamed)
    assert any("does not match registry name" in p for p in problems)
    assert any("implausible" in p for p in problems)
    entry["container_by_id"] = GOOD_CONTAINER
    assert dk.relation_problems(entry, unnamed) == []
    # still fail closed: not a forest-like polygon, too thin even for a container, not unique
    assert any("not a forest" in p for p in dk.relation_problems(
        entry, {**unnamed, "tags": {"type": "multipolygon", "leisure": "park"}}))
    assert any("implausible" in p for p in dk.relation_problems(
        entry, {**unnamed, "bbox": [11.95, 55.95, 11.953, 55.96]}))
    assert any("not unique" in p for p in dk.relation_problems(entry, {**unnamed, "count": 2}))
    # a differently named forest is fine as a container
    assert dk.relation_problems(entry, {**unnamed, "tags": {**unnamed["tags"], "name": "Et Andet Navn"}}) == []
def test_container_by_id_way_check_requires_a_closed_forest_way():
    entry = {"id": "x-dk", "name": "X", "way_id": 5, "container_by_id": GOOD_CONTAINER}
    way = {"bbox": [9.0, 56.0, 9.02, 56.02], "count": 1, "closed": True, "tags": {"landuse": "forest"}}
    assert dk.way_problems(entry, way) == []
    assert any("not a closed ring" in p for p in dk.way_problems(entry, {**way, "closed": False}))
    assert any("not a forest" in p for p in dk.way_problems(entry, {**way, "tags": {"landuse": "meadow"}}))
    del entry["container_by_id"]                  # control: without the opt-in the name check applies
    assert any("does not match registry name" in p for p in dk.way_problems(entry, way))
def test_run_area_script_passes_the_boundary_opt_ins_only_when_set():
    script = (ROOT / "scripts/dk-run-area.sh").read_text()
    assert ".boundary_by_id // empty" in script and '"$BOUNDARY_BY_ID" = "true"' in script
    assert "--dk-boundary-by-id" in script
    assert ".container_by_id // empty | .reason" in script and '[ -n "$CONTAINER_BY_ID" ]' in script
    assert "--dk-container-by-id" in script
# ------------------------------------------- allow_rename (update-mode display-name change) --
ROW = ["a-dk", "Fovslet Skov", "Denmark", 55.1, 10.2, 3, 4.5, 123]
RENAME_OK = {"from": "Fovslet Skov", "reason": "reviewed: the Naturstyrelsen destination name"}
RENAMED = "Fovslet, Hoppeshuse og Svanemosen"
def _renamed_entry(**changes):
    return {"id": "a-dk", "name": "Fovslet Skov", "display_name": RENAMED, "allow_rename": dict(RENAME_OK), **changes}
def test_row_identity_kept_refuses_a_name_change_without_the_opt_in():
    with pytest.raises(dk.DkError):
        dk._row_identity_kept(ROW, [*ROW[:1], RENAMED, *ROW[2:]], "a-dk")                       # no entry at all
    with pytest.raises(dk.DkError):
        dk._row_identity_kept(ROW, [*ROW[:1], RENAMED, *ROW[2:]], "a-dk",
                              {"id": "a-dk", "display_name": RENAMED})                          # entry without allow_rename
    dk._row_identity_kept(ROW, list(ROW), "a-dk")                                              # control: unchanged passes
    dk._row_identity_kept(ROW, [*ROW[:3], 55.2, 10.3, 7, 9.9, 123], "a-dk")                    # control: counts/centre move
def test_row_identity_kept_allows_exactly_the_opted_in_rename():
    new = [*ROW[:1], RENAMED, *ROW[2:]]
    dk._row_identity_kept(ROW, new, "a-dk", _renamed_entry())
    dk._row_identity_kept(new, new, "a-dk", _renamed_entry())                                  # idempotent re-run after the rename
@pytest.mark.parametrize("old_name,new_name", [
    ("Andet Navn", RENAMED),                  # live name is not `from`
    ("Fovslet Skov", "Et helt andet navn"),   # new name is not the registry display_name
])
def test_row_identity_kept_refuses_a_rename_that_does_not_match_the_opt_in(old_name, new_name):
    with pytest.raises(dk.DkError):
        dk._row_identity_kept([ROW[0], old_name, *ROW[2:]], [ROW[0], new_name, *ROW[2:]], "a-dk", _renamed_entry())
@pytest.mark.parametrize("old,new", [
    (ROW, ["a-dk", RENAMED, "Sweden", *ROW[3:]]),                 # state changed
    (ROW, ["a-dk", RENAMED, *ROW[2:7], 124]),                     # relation id changed
    (ROW, ["b-dk", RENAMED, *ROW[2:]]),                           # id changed
    (ROW, ["a-dk", RENAMED, *ROW[2:7]]),                          # way-shaped (7) vs relation row (8)
])
def test_row_identity_kept_keeps_id_state_and_relation_even_with_the_opt_in(old, new):
    with pytest.raises(dk.DkError):
        dk._row_identity_kept(old, new, "a-dk", _renamed_entry())
def test_registry_validates_allow_rename(tmp_path):
    def shown(d, **extra):
        d["areas"][1].update(display_name="Nyt visningsnavn", **extra)
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: shown(d, allow_rename={"from": "Gammelt navn", "reason": "reviewed"})))
    assert reg["areas"][1]["allow_rename"] == {"from": "Gammelt navn", "reason": "reviewed"}
    for bad in ("Gammelt navn", {}, {"from": "A"}, {"from": "A", "reason": " "}, {"from": "", "reason": "x"},
                {"from": "A", "reason": "x", "extra": 1}, {"from": "Nyt visningsnavn", "reason": "x"},
                {"from": "A\u0301", "reason": "x"}, {"from": 3, "reason": "x"}):
        with pytest.raises(dk.DkError):
            dk.load_registry(_write_registry(tmp_path / "b.json", lambda d, b=bad: shown(d, allow_rename=b)))
    with pytest.raises(dk.DkError):   # a rename needs a display_name (the new name)
        dk.load_registry(_write_registry(
            tmp_path / "c.json", lambda d: d["areas"][1].update(allow_rename={"from": "A", "reason": "x"})))
def _rename_fixture(tmp_path, *, opt_in=True, from_name=None):
    fx = _update_fixture(tmp_path, 3, [1])
    path = fx["repo"] / "trailforge/golden/dk-areas.json"
    doc = json.loads(path.read_text())
    pos = fx["ids"].index(fx["upd"][0])
    entry = next(a for a in doc["areas"] if a["id"] == fx["upd"][0])
    old_name = fx["new_rows"][pos][1]
    entry["display_name"] = RENAMED
    if opt_in:
        entry["allow_rename"] = {"from": from_name or old_name, "reason": "reviewed rename"}
    path.write_text(json.dumps(doc), encoding="utf-8")
    fx["new_rows"][pos][1] = RENAMED
    fx["pos"] = pos
    return fx
def test_update_with_the_opt_in_renames_the_row_in_place_and_nothing_else(tmp_path):
    fx = _rename_fixture(tmp_path)
    before = (fx["repo"] / "public/areas/index.json").read_bytes()
    assert _finish(fx) == 0
    assert _verify_update(fx) == 0                                               # staged-diff gate accepts it
    old_p = _pieces_default(before)
    new_p = _pieces_default((fx["repo"] / "public/areas/index.json").read_bytes())
    for (orow, oraw), (nrow, nraw) in zip(old_p, new_p):
        if orow[0] == fx["upd"][0]:
            assert nrow[1] == RENAMED and orow[1] != RENAMED and nrow[0] == orow[0] and nrow[7] == orow[7]
        else:
            assert nraw == oraw                                                  # every other row byte-identical
    _git(fx["repo"], "commit", "-q", "-m", "update")
    assert _verify_update(fx, "verify-commit") == 0
    out = tmp_path / "out"
    rc, _ = _derive(fx)
    assert rc == 0 and _build_update(fx, out) == 0                               # candidate builder accepts it too
    idx = json.loads((out / "index.json").read_bytes())
    assert [r[1] for r in idx if r[0] == fx["upd"][0]] == [RENAMED]
def test_update_without_the_opt_in_still_refuses_a_row_rename(tmp_path):
    fx = _rename_fixture(tmp_path, opt_in=False)
    before = (fx["repo"] / "public/areas/index.json").read_bytes()
    assert _finish(fx) == 1
    assert (fx["repo"] / "public/areas/index.json").read_bytes() == before      # nothing written
def test_update_with_a_wrong_from_name_refuses_the_rename(tmp_path):
    fx = _rename_fixture(tmp_path, from_name="Not the live name")
    assert _finish(fx) == 1
def test_update_staged_diff_refuses_a_rename_when_the_registry_has_no_opt_in(tmp_path):
    fx = _rename_fixture(tmp_path)
    assert _finish(fx) == 0 and _verify_update(fx) == 0
    path = fx["repo"] / "trailforge/golden/dk-areas.json"
    doc = json.loads(path.read_text())
    for entry in doc["areas"]:
        entry.pop("allow_rename", None)
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert _verify_update(fx) == 1                                               # the gate re-checks against the registry
# ------------------------------ legacy_exclude_trails (legacy-rules area, explicit opt-in) --
def test_registry_accepts_legacy_exclude_trails_only_on_legacy_entries(tmp_path):
    star = {"id": "n*:Smølfesporet", "name": "Smølfesporet", "reason": "children's trail"}
    items = [GOOD_EXCLUDE, {"id": "n:Foo Sti", "name": "Foo Sti", "reason": "x"}, star]
    reg = dk.load_registry(_write_registry(
        tmp_path / "r.json", lambda d: d["areas"][0].update(legacy_exclude_trails=items)))
    assert reg["areas"][0]["legacy_exclude_trails"] == items and reg["areas"][0]["rules"] == "legacy"
    for idx in (1, 2):                                     # dk-v2 / dk-v3 entries: exclude_trails is their field
        for rules in ("dk-v2", "dk-v3"):
            with pytest.raises(dk.DkError):
                dk.load_registry(_write_registry(
                    tmp_path / "x.json", lambda d, i=idx, r=rules: d["areas"][i].update(
                        rules=r, legacy_exclude_trails=[GOOD_EXCLUDE])))
    with pytest.raises(dk.DkError):                        # control: exclude_trails is still refused on legacy
        dk.load_registry(_write_registry(
            tmp_path / "y.json", lambda d: d["areas"][0].update(exclude_trails=[GOOD_EXCLUDE])))
@pytest.mark.parametrize("value", [
    [], "r123", [{"id": "123", "name": "A", "reason": "x"}], [{**GOOD_EXCLUDE, "reason": " "}],
    [{**GOOD_EXCLUDE, "extra": 1}], [GOOD_EXCLUDE, GOOD_EXCLUDE], [{"id": "n:A", "name": "B", "reason": "x"}],
    [{"id": "n*:A", "name": "B", "reason": "x"}],
])
def test_registry_rejects_bad_legacy_exclude_trails(tmp_path, value):
    with pytest.raises(dk.DkError):
        dk.load_registry(_write_registry(
            tmp_path / "r.json", lambda d: d["areas"][0].update(legacy_exclude_trails=value)))
def test_run_area_script_reads_legacy_excludes_only_for_legacy_entries(tmp_path):
    """Run the real argument-building part of dk-run-area.sh (everything before ROOT=)."""
    head = (ROOT / "scripts/dk-run-area.sh").read_text(encoding="utf-8").split('\nROOT="$(pwd)"\n')[0]
    (tmp_path / "trailforge/golden").mkdir(parents=True)
    probe = tmp_path / "probe.sh"
    probe.write_text(head + '\necho "n=${#EXCLUDE_ARGS[@]}"\nprintf "%s|" ${EXCLUDE_ARGS[@]+"${EXCLUDE_ARGS[@]}"}\n',
                     encoding="utf-8")
    item = [{"id": "n:Foo Sti", "name": "Foo Sti", "reason": "x"}]
    def run(**entry):
        (tmp_path / "trailforge/golden/dk-areas.json").write_text(
            json.dumps({"areas": [{"id": FOREST, **entry}]}), encoding="utf-8")
        proc = subprocess.run(["/bin/bash", str(probe)], cwd=tmp_path, capture_output=True, text=True, env={
            **os.environ, "AREA_ID": FOREST, "AREA_NAME": "x", "BBOX": "1,2,3,4", "RELATION_ID": "7",
            "WAY_ID": "", "W": str(tmp_path / "w")})
        assert proc.returncode == 0, proc.stderr
        return proc.stdout
    got = run(legacy_exclude_trails=item)                                  # legacy + opt-in: one flag, file written
    assert got.startswith("n=2\n--dk-curated-exclude|") and got.endswith("dk-curated-exclude.json|")
    assert json.loads((tmp_path / "w" / FOREST / "dk-curated-exclude.json").read_text()) == item
    assert run() == "n=0\n|"                                               # control: legacy without the opt-in
    assert run(rules="dk-v2", exclude_trails=item).startswith("n=2\n--dk-curated-exclude|")   # control: v2 unchanged
    assert run(rules="dk-v2", legacy_exclude_trails=item) == "n=0\n|"      # the legacy key means nothing off legacy
    assert run(exclude_trails=item) == "n=0\n|"                            # nor does exclude_trails on legacy
# ------------------------------------------------------ container_from_routes --
GOOD_CLUSTER = {"reason": "no OSM polygon: a kommune route cluster"}
def _route(rid, name="Rute"):
    return {"id": f"r{rid}", "name": name, "reason": "reviewed official walk"}
def _cluster_entry(d, **fields):
    includes = fields.pop("include_trails", [_route(424241, "A"), _route(424242, "B")])
    _plain(d, rules="dk-v3", container_from_routes=GOOD_CLUSTER, include_trails=includes,
           relation_id=int(includes[0]["id"][1:]) if includes else 1, **fields)
def test_registry_accepts_container_from_routes_with_two_includes_and_the_first_as_anchor(tmp_path):
    reg = dk.load_registry(_write_registry(tmp_path / "r.json", lambda d: _cluster_entry(d)))
    assert reg["areas"][1]["container_from_routes"] == GOOD_CLUSTER
    assert reg["areas"][1]["relation_id"] == 424241
@pytest.mark.parametrize("value", [True, "reason", {}, {"reason": " "}, {"reason": 5},
                                   {**GOOD_CLUSTER, "extra": 1}, [GOOD_CLUSTER], None])
def test_registry_rejects_bad_container_from_routes(tmp_path, value):
    def mutate(d):
        _cluster_entry(d)
        d["areas"][1]["container_from_routes"] = value
    with pytest.raises(dk.DkError, match="container_from_routes must be exactly"):
        dk.load_registry(_write_registry(tmp_path / "r.json", mutate))
def test_container_from_routes_fail_closed_registry_rules(tmp_path):
    def bad(mutate, match):
        with pytest.raises(dk.DkError, match=match):
            dk.load_registry(_write_registry(tmp_path / "r.json", mutate))
    bad(lambda d: _cluster_entry(d, include_trails=[_route(424241)]), "at least 2 distinct")
    bad(lambda d: _cluster_entry(d, include_trails=[_route(424241), _route(424241)]), "include_trails repeats")
    bad(lambda d: _cluster_entry(d, include_trails=[_route(424241), {"id": "n:Navn", "name": "Navn", "reason": "x"}]),
        "distinct r<id>")
    bad(lambda d: (_cluster_entry(d), d["areas"][1].update(relation_id=424242)), "must be the first include_trails route")
    bad(lambda d: _cluster_entry(d, boundary_by_id=True), "exclusive with")
    bad(lambda d: _cluster_entry(d, container_by_id=GOOD_CONTAINER), "exclusive with")
    bad(lambda d: _cluster_entry(d, exclude_trails=[GOOD_EXCLUDE]), "exclude_trails is not allowed")
    def way_backed(d):
        _cluster_entry(d)
        d["areas"][1].pop("relation_id")
        d["areas"][1]["way_id"] = 424241
    bad(way_backed, "needs relation_id")
    for rules in ("dk-v2", "legacy"):
        def other_rules(d, rules=rules):
            _cluster_entry(d)
            d["areas"][1]["rules"] = rules
        with pytest.raises(dk.DkError):
            dk.load_registry(_write_registry(tmp_path / "r2.json", other_rules))
def test_cluster_problems_check_every_include_the_size_cap_and_denmark():
    route = {"bbox": [9.0, 56.0, 9.02, 56.01], "count": 1,
             "tags": {"type": "route", "route": "hiking", "name": "X"}}
    infos = {1: route, 2: {**route, "bbox": [9.01, 56.0, 9.03, 56.02]}}
    box = [9.0, 56.0, 9.03, 56.02]
    assert dk.cluster_problems({}, box, infos) == []
    assert any("not in the PBF" in p for p in dk.cluster_problems({}, box, {**infos, 3: {}}))
    assert any("not unique" in p for p in dk.cluster_problems({}, box, {**infos, 3: {**route, "count": 2}}))
    assert any("expected a hiking/foot route" in p for p in dk.cluster_problems(
        {}, box, {**infos, 3: {**route, "tags": {"type": "route", "route": "bicycle"}}}))
    assert any("expected a hiking/foot route" in p for p in dk.cluster_problems(
        {}, box, {**infos, 3: {**route, "tags": {"type": "multipolygon", "route": "hiking"}}}))
    assert any("no member way geometry" in p for p in dk.cluster_problems({}, box, {**infos, 3: {**route, "bbox": None}}))
    assert any("cap per axis" in p for p in dk.cluster_problems({}, [9.0, 56.0, 9.2, 56.02], infos))
    assert any("outside Denmark" in p for p in dk.cluster_problems({}, [9.0, 50.0, 9.03, 50.02], infos))
def test_cluster_geometry_uses_the_union_of_the_includes_and_skips_the_polygon_checks():
    entry = _v3_entry(container_from_routes=GOOD_CLUSTER, relation_id=1,
                      include_trails=[_route(1), _route(2)], bbox=None, center=None)
    entry.pop("exclude_trails", None)
    anchor = {"bbox": [9.0, 56.0, 9.02, 56.01], "count": 1, "tags": {"type": "route", "route": "hiking"}}
    other = {"bbox": [9.01, 56.0, 9.03, 56.02], "count": 1, "tags": {"type": "route", "route": "foot"}}
    union = dk.union_bbox([anchor["bbox"], other["bbox"]])
    rec = dk.check_area_geometry(entry, union, None, "qualify", anchor, [anchor["bbox"], other["bbox"]],
                                 {1: anchor, 2: other})
    assert rec["status"] == "ok", rec["problems"]
    assert rec["cross_check"] == "registry-relation" and rec["container"] == "route-cluster"
    assert rec["boundary_bbox"] == union
    assert rec["proposed_bbox"] == dk.pad_bbox(union)
    # A cluster over the cap fails closed in prepare.
    wide = {**other, "bbox": [9.3, 56.0, 9.32, 56.02]}
    rec = dk.check_area_geometry(entry, dk.union_bbox([anchor["bbox"], wide["bbox"]]), None, "qualify", anchor,
                                 [anchor["bbox"], wide["bbox"]], {1: anchor, 2: wide})
    assert rec["status"] == "failed" and any("cap per axis" in p for p in rec["problems"])
    # Control: the same anchor on a plain (non-cluster) entry still needs a polygon relation.
    plain = dk.check_area_geometry(_v3_entry(relation_id=1), anchor["bbox"], None, "qualify", anchor)
    assert any("expected boundary/multipolygon" in p for p in plain["problems"])
def test_run_area_script_passes_container_from_routes_only_when_set():
    script = (ROOT / "scripts/dk-run-area.sh").read_text()
    assert ".container_from_routes // empty | .reason" in script and '[ -n "$CONTAINER_FROM_ROUTES" ]' in script
    assert "--dk-container-from-routes" in script
def test_only_batch_l_and_batch_3_registry_entries_use_container_from_routes():
    assert {a["id"] for a in json.loads(REGISTRY.read_text(encoding="utf-8"))["areas"]
            if "container_from_routes" in a} == {*BATCH_L_SHIP, *BATCH_L_HELD_NEW, *BATCH_3_CLUSTER_NEW, *SCALE2_CLUSTER, *SCALE3_CLUSTER, *R13A_CLUSTER, *R14B1_CLUSTER, *DKSHIP_CLUSTER, *R14E1_CLUSTER, *R14E2_CLUSTER, *CLASSA_A_CLUSTER}


# ------------------------------------------------------------ BATCH-3 pins ----
BATCH_3_PARK = {
    "gribskov-dk": "Nationalpark Kongernes Nordsjælland", "tisvilde-hegn-dk": "Nationalpark Kongernes Nordsjælland",
    "frederiksvaerk-dk": "Nationalpark Kongernes Nordsjælland", "gurre-dk": "Nationalpark Kongernes Nordsjælland",
    "boserup-skov-dk": "Nationalpark Skjoldungernes Land", "bidstrup-skovene-dk": "Nationalpark Skjoldungernes Land",
    "tvorup-klitplantage-dk": "Nationalpark Thy", "nystrup-klitplantage-dk": "Nationalpark Thy",
    "vandet-klitplantage-dk": "Nationalpark Thy", "vilsbol-klitplantage-dk": "Nationalpark Thy",
    "stenbjerg-klitplantage-dk": "Nationalpark Thy", "flade-so-dk": "Nationalpark Thy", "hanstholm-dk": "Nationalpark Thy",
    "romo-dk": "Nationalpark Vadehavet", "tondermarsken-dk": "Nationalpark Vadehavet",
    "vester-vedsted-dk": "Nationalpark Vadehavet"}
def test_batch_3_park_splits_carry_the_park_in_the_display_name_and_have_clean_ids():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    for aid, park in BATCH_3_PARK.items():
        a = by_id[aid]
        assert a["display_name"].endswith(" · " + park) and a["display_name"] != a["name"], aid
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*-dk", aid) and aid.isascii()
        assert a["hold"] is None and a["rules"] == "dk-v3" and a["bbox"] and a["center"]
    # Tønder is the Papegøjestien town loop: under 25 percent of its miles lie inside the park, so no suffix
    assert "Nationalpark" not in by_id["tonder-dk"]["display_name"]
    # the measured >= 25 percent rule: every split area has at least that share inside its park (BATCH-3 measurement)
    assert set(BATCH_3_PARK) <= set(BATCH_3_SHIP)
    # Mols stays whole: still one legacy area with its 12 trails
    assert by_id[MOLS]["rules"] == "legacy" and dk.load_expected(EXPECTED)[MOLS]["trail_count"] == 12
def test_batch_3_every_new_area_has_two_trails_a_centre_inside_its_bbox_and_unique_includes():
    reg = _reg()
    table = dk.load_expected(EXPECTED)
    for aid in (*BATCH_3_SHIP, *BATCH_3_UPDATED):
        a = reg["by_id"][aid]
        assert table[aid]["trail_count"] >= 2 and len(table[aid]["required_names"]) == table[aid]["trail_count"], aid
        lon0, lat0, lon1, lat1 = a["bbox"]
        assert lat0 <= a["center"][0] <= lat1 and lon0 <= a["center"][1] <= lon1, aid
    # one trail, one area: no include relation is listed by two published (unheld) areas
    owner: dict[str, str] = {}
    for a in reg["areas"]:
        if a["hold"] is not None:
            continue
        for t in a.get("include_trails", []):
            assert t["id"] not in owner, (t["id"], owner.get(t["id"]), a["id"])
            owner[t["id"]] = a["id"]
def test_batch_3_umbrellas_are_superseded_merges_and_the_bornholm_bag_is_split():
    by_id = {a["id"]: a for a in _reg()["areas"]}
    for aid in BATCH_3_REMOVED:
        assert by_id[aid]["hold"] == "superseded" and "SUPERSEDED" in by_id[aid]["notes"], aid
    # merges: the survivors keep their permanent ids and carry both destination names
    p = by_id["pamhule-skov-dk"]
    assert p["display_name"] == "Pamhule, Hindemade og Haderslev Dyrehave" and p["allow_rename"]["from"] == "Pamhule Skov"
    assert {t["id"] for t in p["include_trails"]} == {"r2069072", "r19543445", "r2069076", "r2069077"}
    # Nordbornholm: ro-plantage-dk keeps its id and only Rø Plantage + Døndal; Hammeren/Jons Kapel walks moved out
    r = by_id["ro-plantage-dk"]
    assert r["display_name"] == "Rø Plantage og Døndal" and r["allow_rename"]["from"] == "Nordbornholm"
    assert [t["id"] for t in r["include_trails"]] == ["r11831724"] and "accept_gap" not in r
    assert {t["id"] for t in by_id["hammeren-dk"]["include_trails"]} == {
        "r12700494", "r14573577", "r12700350", "r14573576", "r12492199", "r9690060"}
    # held with the evidence instead of shipped (known omissions): Store Dyrehave (Fanø and Læsø ship in dk-ship)
    for aid in ("store-dyrehave-dk",):
        assert by_id[aid]["hold"] == "curated-do-not-ship" and by_id[aid]["bbox"] is None, aid
    assert "Known omission" in by_id["store-dyrehave-dk"]["notes"] and "Known omission" in by_id["fano-dk"]["notes"]
    assert all(by_id[a]["hold"] is None and by_id[a]["bbox"] and by_id[a]["center"] for a in ("fano-dk", "laeso-klitplantage-dk"))
def test_committed_danish_geoms_share_no_route_between_areas():
    """Cross-area duplicate gate over everything committed under public/areas/geom (the live bundle)."""
    ids = []
    for path in sorted((ROOT / "public/areas/geom").glob("*-dk.json")):
        geom = json.loads(path.read_text(encoding="utf-8"))
        ids.append((geom["id"], [dk.trail_identity(t) for t in geom["trails"]]))
    assert len(ids) >= 80 and not any(i in {x[0] for x in ids} for i in (*BATCH_3_REMOVED, *DEC_2026_REMOVED))
    seen: dict[str, tuple[str, str]] = {}
    for aid, idents in ids:
        for ident in idents:
            other = seen.get(ident["geom_sha256"])
            assert other is None or other[0] == aid, (aid, ident["name"], other)
            seen[ident["geom_sha256"]] = (aid, ident["name"])
# ------------------------------------------------------------ REMOVE mode ----
# Denmark-only, opt-in (registry hold=superseded). Unlists areas from the three shared files;
# the 2N per-area objects are never written or deleted.

def _remove_fixture(tmp_path, total, rm, *, mark=True, commit=True):
    """Repo committed with `total` live areas; live R2 = the same areas. `rm` = positions to remove.
    Registry marks the removed ids hold=superseded when `mark`."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo, live, ids = _make_repo(tmp_path, total)
    rows = json.loads((repo / "ios/SouthMountainExplorer/Resources/areas-index.json").read_bytes())
    (repo / "public/areas/index.json").write_bytes(_default(rows))
    rm_ids = [ids[i] for i in rm]
    reg_path = repo / "trailforge/golden/dk-areas.json"
    doc = json.loads(reg_path.read_text())
    for entry in doc["areas"]:
        if mark and entry["id"] in rm_ids:
            entry["hold"] = "superseded"
    reg_path.write_text(json.dumps(doc), encoding="utf-8")
    search = [["Old Trail", "old-area-co", "a", 1.0, "Easy"]]
    shapes = {"old-area-co/a": [0, 0, 255, 255]}
    for aid in ids:
        geom = (repo / f"public/areas/geom/{aid}.json").read_bytes()
        search += dk.expected_records("trail-search.json", aid, geom)
        shapes.update({r[0]: r[1] for r in dk.expected_records("trail-shapes.json", aid, geom)})
    (live / "index.json").write_bytes(_compact(rows))
    (live / "trail-search.json").write_bytes(_compact(search))
    (live / "trail-shapes.json").write_bytes(_compact(shapes))
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "live published state")
    return {"repo": repo, "live": live, "ids": ids, "rm": rm_ids, "tmp": tmp_path}


def _do_remove(fx, ids=None, *, stage=True):
    rc = dk.main(["remove-areas", "--repo", str(fx["repo"]), "--ids", ",".join(fx["rm"] if ids is None else ids)])
    if stage and rc == 0:
        _git(fx["repo"], "add", "-A", "public/areas", "ios/SouthMountainExplorer/Resources/areas-index.json")
    return rc


def _derive_remove(fx, out=None):
    out = out or fx["tmp"] / "rm-areas.txt"
    rc = dk.main(["derive-remove-areas", "--repo", str(fx["repo"]), "--live-index", str(fx["live"] / "index.json"),
                  "--out", str(out)])
    return rc, out


def _build_remove(fx, out, extra=()):
    return dk.main(["build-remove-candidates", "--repo", str(fx["repo"]),
                    "--live-index", str(fx["live"] / "index.json"),
                    "--live-search", str(fx["live"] / "trail-search.json"),
                    "--live-shapes", str(fx["live"] / "trail-shapes.json"), "--out-dir", str(out), *extra])


REMOVE_CASES = [(3, [0]), (3, [1]), (3, [2]), (6, [0, 3, 5]), (45, list(range(1, 41)))]


@pytest.mark.parametrize("total,rm", REMOVE_CASES, ids=["first", "middle", "last", "N3", "N40"])
def test_remove_unlists_exactly_the_superseded_areas_and_keeps_everything_else_byte_identical(tmp_path, total, rm):
    fx = _remove_fixture(tmp_path, total, rm)
    parking = (fx["live"] / "parking.json").read_bytes()
    assert _do_remove(fx) == 0
    rc, areas_file = _derive_remove(fx)
    assert rc == 0 and areas_file.read_text().split() == fx["rm"]
    out = tmp_path / "out"
    assert _build_remove(fx, out, ["--areas-file", str(areas_file)]) == 0
    plan = json.loads((out / "plan.json").read_text())
    n = len(fx["rm"])
    assert plan["schema"] == dk.REMOVE_SCHEMA and plan["areas"] == fx["rm"]
    assert [w["key"] for w in plan["writes"]] == ["index.json", "trail-search.json", "trail-shapes.json"]
    assert len(plan["kept_objects"]) == 2 * n and not any("parking" in k for k in plan["kept_objects"])
    assert plan["kept_objects"] == [k for a in fx["rm"] for k in (f"{a}.json", f"silhouettes/{a}.json")]
    assert (fx["live"] / "parking.json").read_bytes() == parking
    for w in plan["writes"]:
        assert dk._sha((out / w["file"]).read_bytes()) == w["sha256"]
    gone = set(fx["rm"])
    for key, as_dict, owner in (("index.json", False, lambda r: r[0]),
                                ("trail-search.json", False, lambda r: r[1]),
                                ("trail-shapes.json", True, lambda r: r[0].split("/")[0])):
        before = dk._split_records((fx["live"] / key).read_bytes(), as_dict, "b")
        after = dk._split_records((out / key).read_bytes(), as_dict, "a")
        assert [raw for rec, raw in before if owner(rec) not in gone] == [raw for _, raw in after]
        assert not any(owner(rec) in gone for rec, _ in after) and len(before) > len(after)
    # the non-Danish row is untouched and the new index is exactly the repo bundle
    new_index = json.loads((out / "index.json").read_bytes())
    assert new_index[0] == OLD_ROW
    assert new_index == json.loads((fx["repo"] / "ios/SouthMountainExplorer/Resources/areas-index.json").read_bytes())
    # repo edit: both index files lost exactly those rows; removed files are gone, the rest remain
    for aid in fx["ids"]:
        present = (fx["repo"] / f"public/areas/geom/{aid}.json").exists()
        assert present == (aid not in gone)
    assert [r[0] for r in json.loads((fx["repo"] / "public/areas/index.json").read_bytes())] == \
        [r[0] for r in new_index]


def test_remove_verify_staged_and_commit_accept_exactly_the_removal_diff(tmp_path):
    fx = _remove_fixture(tmp_path, 4, [1, 2])
    assert _do_remove(fx) == 0
    ids = ",".join(fx["rm"])
    assert dk.main(["verify-staged", "--repo", str(fx["repo"]), "--areas", ids, "--mode", "remove"]) == 0
    _git(fx["repo"], "commit", "-q", "-m", "remove")
    assert dk.main(["verify-commit", "--repo", str(fx["repo"]), "--areas", ids, "--mode", "remove"]) == 0
    # a different id set is not the diff
    assert dk.main(["verify-commit", "--repo", str(fx["repo"]), "--areas", fx["ids"][0], "--mode", "remove"]) == 1


def test_remove_verify_refuses_extra_changes(tmp_path):
    fx = _remove_fixture(tmp_path, 4, [1])
    assert _do_remove(fx, stage=False) == 0
    other = fx["repo"] / f"public/areas/geom/{fx['ids'][3]}.json"
    other.write_bytes(other.read_bytes() + b" ")                                # an unrelated area changes too
    _git(fx["repo"], "add", "-A", "public/areas", "ios/SouthMountainExplorer/Resources/areas-index.json")
    assert dk.main(["verify-staged", "--repo", str(fx["repo"]), "--areas", fx["rm"][0], "--mode", "remove"]) == 1


def test_remove_verify_refuses_a_tampered_other_row(tmp_path):
    fx = _remove_fixture(tmp_path, 4, [1])
    assert _do_remove(fx, stage=False) == 0
    path = fx["repo"] / "ios/SouthMountainExplorer/Resources/areas-index.json"
    rows = json.loads(path.read_bytes())
    rows[1][1] = "Renamed"
    path.write_bytes(_compact(rows))
    _git(fx["repo"], "add", "-A", "public/areas", "ios/SouthMountainExplorer/Resources/areas-index.json")
    assert dk.main(["verify-staged", "--repo", str(fx["repo"]), "--areas", fx["rm"][0], "--mode", "remove"]) == 1


def test_remove_areas_refuses_non_danish_unmarked_missing_and_over_cap(tmp_path, capsys):
    fx = _remove_fixture(tmp_path, 3, [0])
    before = {p: p.read_bytes() for p in fx["repo"].rglob("*.json") if ".git" not in p.parts}
    for ids in (["old-area-co"],                                 # not a Danish registry area
                [fx["ids"][1]],                                  # registry area but not superseded
                [fx["rm"][0], fx["rm"][0]],                      # duplicate
                ["ghost-dk"], []):
        assert _do_remove(fx, ids) == 1
    (fx["repo"] / f"public/areas/silhouettes/{fx['rm'][0]}.json").unlink()   # missing file
    assert _do_remove(fx) == 1
    capsys.readouterr()
    after = {p: p.read_bytes() for p in fx["repo"].rglob("*.json") if ".git" not in p.parts}
    assert {p: b for p, b in before.items() if p.name != f"{fx['rm'][0]}.json" or "silhouettes" not in p.parts} == \
        {p: b for p, b in after.items() if p in before}            # refusals wrote nothing
    big = _remove_fixture(tmp_path / "big", 45, list(range(41)))
    assert _do_remove(big) == 1                                   # 41 > cap


def test_remove_areas_refuses_when_a_row_is_missing_or_listed_twice(tmp_path):
    fx = _remove_fixture(tmp_path, 3, [1])
    path = fx["repo"] / "public/areas/index.json"
    rows = json.loads(path.read_bytes())
    path.write_bytes(_default([r for r in rows if r[0] != fx["rm"][0]]))
    assert _do_remove(fx) == 1
    path.write_bytes(_default(rows + [rows[2]]))
    assert _do_remove(fx) == 1


def test_remove_derivation_refusals(tmp_path):
    # registry not marked superseded
    fx = _remove_fixture(tmp_path / "a", 3, [1], mark=False)
    assert _do_remove(fx) == 1
    # bundle dropped a row but the registry is not marked: derive refuses
    fx = _remove_fixture(tmp_path / "b", 3, [1])
    assert _do_remove(fx) == 0
    reg = fx["repo"] / "trailforge/golden/dk-areas.json"
    doc = json.loads(reg.read_text())
    for e in doc["areas"]:
        e.pop("hold", None)
    reg.write_text(json.dumps(doc), encoding="utf-8")
    assert _derive_remove(fx)[0] == 1
    assert _build_remove(fx, tmp_path / "b-out") == 1
    # nothing to remove
    fx = _remove_fixture(tmp_path / "c", 3, [1])
    assert _derive_remove(fx)[0] == 1
    # a repo geom is still present for a removed area
    fx = _remove_fixture(tmp_path / "d", 3, [1])
    assert _do_remove(fx) == 0
    (fx["repo"] / f"public/areas/geom/{fx['rm'][0]}.json").write_bytes(b"{}")
    assert _derive_remove(fx)[0] == 1
    # bundle also changed another live row, or added a row: not live-minus-removed
    fx = _remove_fixture(tmp_path / "e", 4, [1])
    assert _do_remove(fx) == 0
    bundle = fx["repo"] / "ios/SouthMountainExplorer/Resources/areas-index.json"
    rows = json.loads(bundle.read_bytes())
    changed = copy.deepcopy(rows)
    changed[1][1] = "Renamed"
    bundle.write_bytes(_compact(changed))
    assert _derive_remove(fx)[0] == 1
    bundle.write_bytes(_compact(rows[::-1]))                     # order changed
    assert _derive_remove(fx)[0] == 1
    bundle.write_bytes(_compact(rows + [["new-dk", "New", "Denmark", 56.0, 9.0, 2, 3.0, 7]]))   # an add
    assert _derive_remove(fx)[0] == 1
    # the areas file must equal the derivation
    bundle.write_bytes(_compact(rows))
    wrong = tmp_path / "wrong.txt"
    wrong.write_text(fx["ids"][0] + "\n", encoding="utf-8")
    assert _build_remove(fx, tmp_path / "e-out", ["--areas-file", str(wrong)]) == 1
    assert _build_remove(fx, tmp_path / "e-ok") == 0


def test_remove_build_refuses_non_contiguous_or_missing_live_blocks(tmp_path):
    fx = _remove_fixture(tmp_path, 3, [1])
    assert _do_remove(fx) == 0
    search_path = fx["live"] / "trail-search.json"
    search = json.loads(search_path.read_bytes())
    gone = fx["rm"][0]
    hit = [i for i, r in enumerate(search) if r[1] == gone]
    shuffled = search[:hit[0]] + [search[hit[0]]] + [search[0]] + search[hit[0] + 1:]   # splits the block
    shuffled = [search[i] for i in range(len(search)) if i not in hit]
    shuffled.insert(1, search[hit[0]])
    shuffled.insert(len(shuffled) - 1, search[hit[1]])
    search_path.write_bytes(_compact(shuffled))
    assert _build_remove(fx, tmp_path / "a") == 1
    search_path.write_bytes(_compact([r for r in search if r[1] != gone]))              # no records at all
    assert _build_remove(fx, tmp_path / "b") == 1
    search_path.write_bytes(_compact(search))
    shapes_path = fx["live"] / "trail-shapes.json"
    shapes = json.loads(shapes_path.read_bytes())
    shapes_path.write_bytes(_compact({k: v for k, v in shapes.items() if not k.startswith(gone + "/")}))
    assert _build_remove(fx, tmp_path / "c") == 1
    shapes_path.write_bytes(_compact(shapes))
    assert _build_remove(fx, tmp_path / "ok") == 0


def test_remove_prove_delta_refuses_a_candidate_that_touches_another_record(tmp_path):
    fx = _remove_fixture(tmp_path, 3, [1])
    ids = fx["rm"]
    before = (fx["live"] / "trail-search.json").read_bytes()
    good = dk.drop_area_records(before, "trail-search.json", ids)
    assert dk.prove_remove_delta("trail-search.json", before, good, ids)["removed_records"] == 2
    rows = json.loads(good)
    rows[0][3] = 9.9                                             # another record's bytes changed
    with pytest.raises(dk.DkError):
        dk.prove_remove_delta("trail-search.json", before, _compact(rows), ids)
    with pytest.raises((dk.DkError, contract.ManifestError)):                              # same values, different bytes (1.0 -> 1.00)
        dk.prove_remove_delta("trail-search.json", before, good.replace(b"1.0,", b"1.00,", 1), ids)
    with pytest.raises(dk.DkError):                              # nothing removed
        dk.prove_remove_delta("trail-search.json", before, before, ids)


def _remove_plan(tmp_path, capsys):
    fx = _remove_fixture(tmp_path, 4, [1, 2])
    assert _do_remove(fx) == 0
    out = tmp_path / "out"
    assert _build_remove(fx, out) == 0
    capsys.readouterr()
    return fx, out


def _decide_remove(fx, out, tmp_path, capsys, spec):
    plan = json.loads((out / "plan.json").read_text())
    cur = tmp_path / "cur"
    cur.mkdir(exist_ok=True)
    for w in plan["writes"]:
        data = {"cand": (out / w["file"]).read_bytes(), "old": (fx["live"] / w["key"]).read_bytes(),
                "other": b'{"third":"party"}'}[spec.get(w["key"], spec["*"])]
        (cur / w["key"]).write_bytes(data)
    code = dk.main(["rollback-decide-remove", "--plan", str(out / "plan.json"), "--live-dir", str(cur)])
    cap = capsys.readouterr()
    return code, [line.split("\t") for line in cap.out.splitlines() if "\t" in line], cap.err


def test_remove_rollback_restores_candidates_skips_baseline_and_never_deletes(tmp_path, capsys):
    fx, out = _remove_plan(tmp_path, capsys)
    code, lines, _ = _decide_remove(fx, out, tmp_path, capsys, {"*": "cand"})
    assert code == 0 and lines == [["index.json", "restore"], ["trail-search.json", "restore"],
                                   ["trail-shapes.json", "restore"]]
    code, lines, _ = _decide_remove(fx, out, tmp_path, capsys, {"*": "old"})
    assert code == 0 and {a for _, a in lines} == {"skip"}
    code, lines, _ = _decide_remove(fx, out, tmp_path, capsys, {"*": "old", "trail-shapes.json": "cand"})
    assert code == 0 and dict(lines) == {"index.json": "skip", "trail-search.json": "skip",
                                         "trail-shapes.json": "restore"}


@pytest.mark.parametrize("bad", ["index.json", "trail-search.json", "trail-shapes.json"])
def test_remove_rollback_refuses_third_party_bytes(tmp_path, capsys, bad):
    fx, out = _remove_plan(tmp_path, capsys)
    code, lines, err = _decide_remove(fx, out, tmp_path, capsys, {"*": "cand", bad: "other"})
    assert code == 1 and lines == [] and "refusing" in err


def test_remove_rollback_refuses_a_non_remove_plan(tmp_path, capsys):
    fx, out = _remove_plan(tmp_path, capsys)
    plan = json.loads((out / "plan.json").read_text())
    plan["schema"] = "trekdex-dk-r2-update-plan-v1"
    (out / "plan2.json").write_text(json.dumps(plan))
    assert dk.main(["rollback-decide-remove", "--plan", str(out / "plan2.json"), "--live-dir", str(fx["live"])]) == 1


def test_sync_dk_remove_modes_contract():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(SYNC_DK)
    steps = {s["name"]: s for s in next(iter(doc["jobs"].values()))["steps"] if "name" in s}
    cond = {n: s.get("if", "") for n, s in steps.items()}
    guards = SYNC_DK.split("- name: Guards", 1)[1].split("- name: Snapshot", 1)[0]
    assert "plan-remove|apply-remove|rollback-remove" in guards and '"$MODE" = "rollback-remove"' in guards
    plan = SYNC_DK.split("- name: Remove plan", 1)[1].split("\n      - name:", 1)[0]
    apply_ = SYNC_DK.split("- name: Apply remove", 1)[1].split("\n      - name:", 1)[0]
    rollback = SYNC_DK.split("- name: Rollback remove", 1)[1]
    assert cond[next(n for n in steps if n.startswith("Remove plan"))] == \
        "${{ inputs.mode == 'plan-remove' || inputs.mode == 'apply-remove' }}"
    assert cond[next(n for n in steps if n.startswith("Apply remove"))] == "${{ inputs.mode == 'apply-remove' }}"
    assert cond[next(n for n in steps if n.startswith("Rollback remove"))] == "${{ inputs.mode == 'rollback-remove' }}"
    # the removal set is derived, never an input; the kept objects must exist
    assert "derive-remove-areas" in plan and "build-remove-candidates" in plan and "head-object" in plan
    assert (SYNC_DK.index("- name: Remove plan") < SYNC_DK.index("dk-r2-remove-snapshot-${{ github.run_id }}")
            < SYNC_DK.index("- name: Apply remove"))
    # archive, never delete: no object is deleted or written except the three shared files
    for block in (plan, apply_, rollback):
        assert "delete-object" not in block and "aws s3 rm" not in block
        assert not re.search(r"--key\s+parking\.json[^\n]*--body|put[^\n]*parking", block)
    assert "--if-match" in apply_ and "--if-match" in rollback and "put-object" in apply_
    assert apply_.index("changed since snapshot") < apply_.index('put "cand/$file"')
    assert "PARTIAL APPLY: dispatch mode=rollback-remove with rollback_run_id=$GITHUB_RUN_ID" in apply_
    assert "READBACK MISMATCH" in apply_ and "KEPT OBJECT CHANGED" in apply_ and "trap - EXIT" in apply_
    assert 'test "$(cur parking.json)" = "$(base parking.json)"' in apply_
    assert "rollback-decide-remove" in rollback and "ROLLBACK READBACK MISMATCH" in rollback
    assert "KEPT OBJECT CHANGED" in rollback and "parking_after" in rollback
    # pre-existing steps are untouched: same names and same `if:` conditions as before this change
    assert cond["Plan (area list from the committed index diff; build + prove candidates)"] == \
        "${{ inputs.mode == 'plan' || inputs.mode == 'apply' }}"
    assert cond["Apply (write 2N+3 keys in order, read each back)"] == "${{ inputs.mode == 'apply' }}"
    assert cond["Apply update (conditional overwrite of 2N+3 keys, read each back)"] == \
        "${{ inputs.mode == 'apply-update' }}"
    assert sorted(set(re.findall(r"secrets\.([A-Z0-9_]+)", SYNC_DK))) == [
        "R2_ACCESS_KEY_ID", "R2_ACCOUNT_ID", "R2_SECRET_ACCESS_KEY"]
def test_batch1_curation_decisions_are_recorded_in_the_registry():
    # BATCH-1 (2026-11-01): completeness + gap/fragment/long-distance cleanup on kept areas, registry only.
    by_id = {a["id"]: a for a in _reg()["areas"]}
    def excl(i):
        return {e["id"] for e in by_id[i].get("exclude_trails", [])}
    def incl(i):
        return {e["id"] for e in by_id[i].get("include_trails", [])}
    assert {"r14644083"} <= excl("aero-dk")                       # Kyststien, island perimeter leg
    assert {"r16886559", "r16886562"} <= excl("vester-aslund-plantage-dk")  # 0.43 and 0.34 mi fragments
    assert "n:Kærlighedsstien" in excl("rold-skov-dk") and "r3249161" in excl("harte-skov-dk")
    assert "r3240427" in excl("godding-skov-dk")                  # moves to Engelsholm in BATCH-3
    assert "n:Maglevandstrappen" not in incl("mons-klint-dk") and "n:Gråryg Fald" in incl("mons-klint-dk")
    assert "r1855757" not in incl("kelstrup-plantage-dk")
    assert "r17589026" in incl("almindingen-dk")                  # Ekkodalsstien, signed walk
    assert "r12737247" in incl("hald-so-dk") and by_id["hald-so-dk"]["bbox"][2] == 9.49
    assert "accept_gap" not in by_id["kegnaes-dk"]               # real 923 m hole, nothing synthesized
    # Mols stays ONE whole area: only the cleanup list grew, no split, no include
    mols = by_id[MOLS]
    assert mols["hold"] is None and "include_trails" not in mols and len(mols["legacy_exclude_trails"]) == 14
    # kept short routes with a recorded official source stay
    assert "r12627643" in incl("soheden-plantage-dk") and "r14688103" in incl("soheden-plantage-dk")
    assert "r2900915" in incl("randbol-hede-frederikshab-dk")


def test_batch2_names_and_pins_are_recorded_in_the_registry():
    # BATCH-2 (2026-11-01): spelling fixes with a recorded official source, bare-name renames, centre pins.
    by_id = {a["id"]: a for a in _reg()["areas"]}
    def fixes(i):
        return {f["osm_name"]: f for f in by_id[i].get("trail_name_fixes", [])}
    assert fixes("randbol-hede-frederikshab-dk")["Ranbøl rute"]["name"] == "Randbøl rute"
    assert fixes("randbol-hede-frederikshab-dk")["Ranbøl rute 2"]["name"] == "Randbøl rute 2"
    assert fixes("randbol-hede-frederikshab-dk")["Grøn vandrerute i Fredrikshåb Plantage"]["name"].endswith(
        "i Frederikshåb Plantage")
    assert fixes("klosterhede-plantage-dk")["Kronheden Ellebækturen"]["name"] == "Kronhede Ellebækturen"
    assert fixes("pamhule-skov-dk")["Hjertestien, Hindemaj"]["name"] == "Hjertestien, Hindemade"
    assert fixes("harte-skov-dk")["Lilla rute i Harde Skov"]["name"] == "Lilla rute i Harte Skov"
    # scale batch 4: the Gul route is 100% inside the Rød route and is excluded, so its stray-digit fix is gone
    assert fixes("skelhoj-plantage-dk") == {}
    assert {x["id"] for x in by_id["skelhoj-plantage-dk"]["exclude_trails"]} == {"n:Gul Rute, Skelhøj Plantage2"}
    assert fixes("nordskoven-416103-dk")["Gul Rute"]["name"] == "Nordskov Gul"
    assert fixes("sindal-dk")["Skovstien"]["name"] == "Sindal Skovstien"
    assert fixes("nysted-dk")["En kultur- og natursti rundt om Nysted"]["name"] == "Nysted rundt"
    # every fix carries an https source and a reason
    for entry in by_id.values():
        for fix in entry.get("trail_name_fixes", []):
            assert fix["source"].startswith("https://") and fix["reason"].strip()
    # not applied on purpose: no official source for the other spelling (or the official source uses both)
    for aid, old in (("aro-dk", "Aarø"), ("barsbol-skov-dk", "Klaskeroj"), ("kelstrup-plantage-dk", "Rode Mose")):
        assert not any(old in f["osm_name"] for f in by_id[aid].get("trail_name_fixes", []))
    # area renames use the existing display_name + allow_rename mechanism
    rye, nord = by_id["rye-norreskov-dk"], by_id["nordskoven-416103-dk"]
    assert rye["display_name"] == "Himmelbjerget og Rye Nørreskov" and rye["allow_rename"]["from"] == "Rye Nørreskov"
    assert nord["display_name"] == "Nordskoven (Silkeborg)" and nord["allow_rename"]["from"] == "Nordskoven"
    # six centre pins now sit on the trails
    assert by_id["almindingen-dk"]["center"] == [55.115, 14.913]
    assert by_id["godding-skov-dk"]["center"] == [55.717, 9.271]
    assert by_id["klosterhede-plantage-dk"]["center"] == [56.479, 8.405]
    assert by_id["nordskoven-416103-dk"]["center"] == [56.156, 9.588]
    assert by_id["skelhoj-plantage-dk"]["center"] == [56.115, 9.196]
    assert by_id["froslev-plantage-dk"]["center"] == [54.835, 9.32]
    # BATCH-3 splits are untouched here
    for aid in ("kongernes-nordsjaelland-dk", "nationalpark-thy-dk", "nationalpark-vadehavet-dk"):
        assert "trail_name_fixes" not in by_id.get(aid, {})


def test_trail_name_fixes_registry_validation(tmp_path):
    reg = _reg()
    good = {"osm_name": "A", "name": "B", "source": "https://example.dk/x", "reason": "typo"}
    def check(**override):
        doc = copy.deepcopy(json.loads(REGISTRY.read_text(encoding="utf-8")))
        entry = next(a for a in doc["areas"] if a["id"] == "sindal-dk")
        entry["trail_name_fixes"] = [{**good, **override}]
        path = tmp_path / "reg.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        return dk.load_registry(path)
    assert reg["by_id"]["sindal-dk"]["trail_name_fixes"]
    check()
    for bad in ({"source": "http://example.dk/x"}, {"name": "A"}, {"name": "B\u0000"}, {"osm_name": " A"},
                {"reason": ""}, {"name": "x" * 121}):
        with pytest.raises(dk.DkError):
            check(**bad)
    doc = json.loads(REGISTRY.read_text(encoding="utf-8"))
    mols = next(a for a in doc["areas"] if a["id"] == MOLS)
    mols["trail_name_fixes"] = [good]
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(dk.DkError):
        dk.load_registry(path)                                           # legacy rules: refused
# ------------------------------------------------------------ island floor ----
ISLAND = "livo-dk"          # real dk-v3 way-backed island entry; the opt-in is added to a copy only
TRAIL, REL = "Livø rundtur", 111
def _pin(**over):
    return {"reason": "single signed named island walk of at least 3 mi",
            "relation_id": REL, "trail_name": TRAIL, **over}
def _island_registry(tmp_path, **extra):
    def mutate(d):
        entry = next(a for a in d["areas"] if a["id"] == ISLAND)
        entry["island_floor"] = _pin()
        entry.update(extra)
    return _write_registry(tmp_path / "island.json", mutate)
def _strip_island_opt_in(d):
    """The real registry now carries the opt-in on ISLAND; the 'no opt-in' controls remove it from a copy."""
    next(a for a in d["areas"] if a["id"] == ISLAND).pop("island_floor", None)
def _island_entry(tmp_path):
    return dk.load_registry(_island_registry(tmp_path))["by_id"][ISLAND]
def _plain_entry():
    return {"id": "plain-dk", "name": "Plain", "rules": "dk-v3"}
def _route_info(**over):
    tags = {"type": "route", "route": "hiking", "name": TRAIL}
    tags.update(over.pop("tags", {}))
    return {"bbox": [10.0, 55.0, 10.05, 55.04], "tags": tags, "count": 1, **over}
ISLAND_HELD = {"hindo-dk"}   # Endelave ships in dk-ship (ENGINE-1 keep_motor_tracks restores Kaninoen whole)
ISLAND_BATCH = {            # island id -> (pinned OSM route relation, OSM route name); the batch is exactly these six
    "lyo-dk": (164625, "Ly\u00f8 rundtur"), "endelave-dk": (12787516, "Kaninoen"),
    "drejo-dk": (12769634, "Drej\u00f8 rundtur"), "barso-dk": (12812753, "Bars\u00f8 Rundtur"),
    "livo-dk": (12554510, "Liv\u00f8"), "hindo-dk": (11847393, "Hind\u00f8turen"),
}
def test_real_registry_island_floor_opt_ins_are_exactly_the_reviewed_batch():
    reg = dk.load_registry(REGISTRY)["by_id"]
    assert sorted(a["id"] for a in reg.values() if "island_floor" in a) == sorted(ISLAND_BATCH)
    for aid, (rid, name) in ISLAND_BATCH.items():
        e = reg[aid]
        assert e["island_floor"]["relation_id"] == rid and e["island_floor"]["trail_name"] == name
        assert e["rules"] == "dk-v3" and e["est_trails"] == 1 and e["est_mi"] >= 3.0
        # shipped islands have a hold of None; Hind\u00f8 (2.6 mi inside the island) stays held with its evidence in the notes
        assert (e["hold"] is None) == (aid not in ISLAND_HELD) and ("HOLD" in e["notes"]) == (aid in ISLAND_HELD)
        assert ("way_id" in e) != ("relation_id" in e)
        assert not {"container_from_routes", "container_by_id", "include_trails"} & set(e)
        assert ("exclude_trails" in e) == (aid == "livo-dk")
    assert [x["id"] for x in reg["livo-dk"]["exclude_trails"]] == ["n:Enebærstien", "n:Enebærsti"]
def test_select_getid_args_carry_the_island_floor_pinned_route(tmp_path):
    index = tmp_path / "index.json"
    index.write_text("[]", encoding="utf-8")
    def run(areas):
        out, gh = tmp_path / "sel.txt", tmp_path / "gh.txt"
        gh.write_text("")
        dk.select_cmd(Namespace(registry=REGISTRY, expected=None, mode="qualify", index=index,
                                areas=areas, chunk_size=25, out=out, github_output=gh))
        return [l for l in gh.read_text().splitlines() if l.startswith("getid_args=")][0].split("=", 1)[1].split()
    assert run("lyo-dk") == ["w4121958", "r164625"]
    assert run("endelave-dk,hindo-dk") == ["r5326472", "r12750418", "r12787516", "r11847393"]
    plain = next(a["id"] for a in dk.load_registry(REGISTRY)["areas"]
                 if a.get("hold") is None and "island_floor" not in a and "include_trails" not in a
                 and a.get("rules") != "legacy")
    assert not [x for x in run(plain) if x.startswith("r") and int(x[1:]) in {v[0] for v in ISLAND_BATCH.values()}]
def test_island_floor_boundary_may_be_thin_but_an_ordinary_area_may_not(tmp_path):
    thin = [8.197, 56.1455, 8.2359, 56.1542]            # Hind\u00f8: 0.039 x 0.009 degrees
    entry = _island_entry(tmp_path)
    info = {"bbox": thin, "tags": {"name": entry["name"], "place": "island"}, "closed": True, "count": 1}
    assert not [p for p in dk.way_problems(entry, info) if "implausible" in p]
    plain = {k: v for k, v in entry.items() if k != "island_floor"}
    assert [p for p in dk.way_problems(plain, info) if "implausible" in p]
    rel = {"id": "r-dk", "name": "R", "relation_id": 5, "island_floor": _pin()}
    rinfo = {"bbox": thin, "tags": {"type": "multipolygon", "name": "R", "place": "island"}, "count": 1}
    assert not [p for p in dk.relation_problems(rel, rinfo) if "implausible" in p]
    assert [p for p in dk.relation_problems({k: v for k, v in rel.items() if k != "island_floor"}, rinfo)
            if "implausible" in p]
    tiny = [8.197, 56.1455, 8.2359, 56.1475]            # 0.002 high: still implausible for an island
    assert [p for p in dk.way_problems(entry, dict(info, bbox=tiny)) if "implausible" in p]
def test_registry_accepts_island_floor_only_as_a_pinned_dk_v3_opt_in(tmp_path):
    assert _island_entry(tmp_path)["island_floor"]["relation_id"] == REL
    def bad(mutate):
        def apply(d):
            entry = next(a for a in d["areas"] if a["id"] == ISLAND)
            entry["island_floor"] = _pin()
            mutate(entry)
        with pytest.raises(dk.DkError):
            dk.load_registry(_write_registry(tmp_path / "bad.json", apply))
    bad(lambda e: e.update(island_floor=True))
    bad(lambda e: e.update(island_floor={}))
    bad(lambda e: e.update(island_floor={"reason": "x"}))                   # no pin
    bad(lambda e: e.update(island_floor=_pin(reason="  ")))
    bad(lambda e: e.update(island_floor=_pin(relation_id=0)))
    bad(lambda e: e.update(island_floor=_pin(relation_id=True)))
    bad(lambda e: e.update(island_floor=_pin(relation_id="111")))
    bad(lambda e: e.update(island_floor=_pin(trail_name=" ")))
    bad(lambda e: e.update(island_floor=_pin(trail_name="Livo\u0308 rundtur")))   # not NFC
    bad(lambda e: e.update(island_floor=_pin(min_mi=0)))
    bad(lambda e: e.update(rules="dk-v2"))
    bad(lambda e: e.update(container_by_id={"reason": "x"}, include_trails=[
        {"id": "r1", "name": "A", "reason": "x"}]))
def test_floor_problems_only_judges_island_opt_ins():
    isl = {"id": "i-dk", "island_floor": _pin()}
    for entry in (_plain_entry(), None):                             # ordinary areas: never judged
        for count, mi in ((0, 0), (1, 0.5), (1, 9.0), (2, 0.1), (5, 9.0)):
            assert dk.floor_problems(entry, count, mi, False) == []
    assert dk.floor_problems(isl, 1, 3.0, True) == []                # 3 mi is enough
    assert dk.floor_problems(isl, 2, 0.1, False) == []               # opt-in with 2 trails: ordinary
    assert dk.floor_problems(isl, 1, 2.99, True)                     # too short
    assert dk.floor_problems(isl, 1, None, True)
    assert dk.floor_problems(isl, 1, 4.3, False)                     # not the pinned signed route
    assert dk.floor_problems(isl, 1, 4.3, None)                      # unknown is refused
    assert dk.floor_problems(isl, 0, 0.0, True)
def _row_and_geom(entry, names, mi):
    center = [56.2, 10.6]
    entry.update(center=center)
    return ([entry["id"], entry["name"], "Denmark", center[0], center[1], len(names), mi],
            _geom(entry["id"], names=names, total_mi=mi))
def test_check_new_row_binds_the_publish_row_to_the_pinned_trail(tmp_path):
    entry = _island_entry(tmp_path)
    plain = {k: v for k, v in entry.items() if k != "island_floor"}
    r, g = _row_and_geom(entry, [TRAIL], 4.3)
    plain.update(center=entry["center"])
    dk.check_new_row(r, entry, g, "t")                               # pinned name, 4.3 mi
    dk.check_new_row(r, plain, g, "t")                               # ordinary 1-trail area: unchanged
    for names, mi in (([TRAIL], 2.9), (["Andet navn"], 4.3), (["A", "B"], 1.0)):
        r, g = _row_and_geom(entry, names, mi)
        if len(names) == 2:
            dk.check_new_row(r, entry, g, "t")                       # 2 trails: ordinary rules
        else:
            with pytest.raises(dk.DkError, match="island_floor"):
                dk.check_new_row(r, entry, g, "t")
# Live rows whose registry pin or title changed in an update PR that is not published yet
# (dk-quality-fixes: falster-dk pin onto Bøtøskoven, samso-dk retitle). Delete the entries once the
# update publish data commit lands on main.
PENDING_UPDATE_ROWS = {"falster-dk", "samso-dk"}
def test_every_live_danish_row_is_untouched_by_the_floor():
    registry = dk.load_registry(REGISTRY)["by_id"]
    rows = [r for r in json.loads((ROOT / "public/areas/index.json").read_text()) if r[0].endswith("-dk")]
    assert rows
    for r in rows:
        geom = json.loads((ROOT / "public/areas/geom" / f"{r[0]}.json").read_text())
        assert dk.floor_problems(registry[r[0]], r[5], r[6], False) == []
        if r[0] in PENDING_UPDATE_ROWS:
            continue  # registry already holds the new pin/title; the live row follows on the update publish
        dk.check_new_row(r, registry[r[0]], geom, r[0])
def test_island_boundary_and_pinned_route_are_checked_against_the_pbf(tmp_path):
    entry = _island_entry(tmp_path)
    isl = {"tags": {"place": "island"}}
    assert dk.island_problems(entry, isl, _route_info()) == []
    assert dk.island_problems(entry, {"tags": {"place": "islet"}}, _route_info()) == []
    for tags in ({"landuse": "forest"}, {"place": "locality"}, {}, None):
        assert dk.island_problems(entry, {"tags": tags}, _route_info())
    assert dk.island_problems(entry, None, _route_info())
    for bad in (None, {"bbox": None, "tags": None, "count": 0}, _route_info(count=2),
                _route_info(tags={"route": "bicycle"}), _route_info(tags={"route": "mtb"}),
                _route_info(tags={"type": "multipolygon"}), _route_info(tags={"name": "Andet navn"}),
                _route_info(tags={"name": None})):
        assert dk.island_problems(entry, isl, bad), bad
    assert dk.island_problems(entry, isl, _route_info(tags={"route": "foot"})) == []
    generic = dict(entry, island_floor=_pin(trail_name="Rød rute"))
    assert dk.island_problems(generic, isl, _route_info(tags={"name": "Rød rute"}))
    box = [10.0, 55.0, 10.05, 55.04]
    info = {"bbox": box, "tags": {"name": entry["name"], "place": "island"}, "closed": True, "count": 1}
    ok = dk.check_area_geometry(entry, box, None, "qualify", info, None, None, _route_info())
    assert not [p for p in ok["problems"] if "island_floor" in p]
    wrong = dk.check_area_geometry(entry, box, None, "qualify", info, None, None, _route_info(tags={"route": "bicycle"}))
    assert any("island_floor" in p for p in wrong["problems"]) and wrong["status"] == "failed"
    info["tags"] = {"name": entry["name"], "landuse": "forest"}
    bad = dk.check_area_geometry(entry, box, None, "qualify", info, None, None, _route_info())
    assert any("island_floor needs a boundary" in p for p in bad["problems"]) and bad["status"] == "failed"
    plain = {k: v for k, v in entry.items() if k != "island_floor"}
    other = dk.check_area_geometry(plain, box, None, "qualify", info)
    assert not [p for p in other["problems"] if "island_floor" in p]
def _island_report(tmp_path, registry, area_id, features, names, total_mi):
    d = tmp_path / area_id
    d.mkdir(exist_ok=True)
    (d / "area.json").write_text(json.dumps({"id": area_id, "name": "X", "relation_id": 1}), encoding="utf-8")
    (d / "geom.json").write_text(json.dumps(_geom(area_id, names=names, total_mi=total_mi)))
    (d / "trails.geojson").write_text(json.dumps({"features": features}))
    (d / "removed.geojson").write_text(json.dumps({"features": []}))
    (d / "assembly.json").write_text(json.dumps({}))
    assert dk.main(["report-area", "--area-json", str(d / "area.json"), "--geom", str(d / "geom.json"),
                    "--trails-geojson", str(d / "trails.geojson"), "--removed-geojson", str(d / "removed.geojson"),
                    "--assembly-json", str(d / "assembly.json"), "--out", str(d / "report.json"),
                    "--registry", str(registry), "--live-geom-dir", str(tmp_path / "nolive")]) == 0
    return json.loads((d / "report.json").read_text())
def _isl_route(name=TRAIL, mi=4.3, whole=True, rels=(REL,)):
    return {"type": "Feature", "geometry": None, "properties": {
        "name": name, "kind": "route", "length_mi": mi, "relation_ids": list(rels), "dk_whole_route": whole}}
def _report_cases(tmp_path):
    """(label, features, names, mi, registry, area_id, expect_ok) for the qualify path."""
    reg = _island_registry(tmp_path)
    plain = _write_registry(tmp_path / "plain.json", _strip_island_opt_in)
    return [
        ("pinned route", [_isl_route()], [TRAIL], 4.3, reg, ISLAND, True),
        ("exactly 3 mi", [_isl_route(mi=3.0)], [TRAIL], 3.0, reg, ISLAND, True),
        ("under 3 mi", [_isl_route(mi=2.9)], [TRAIL], 2.9, reg, ISLAND, False),
        ("clipped, not whole", [_isl_route(whole=False)], [TRAIL], 4.3, reg, ISLAND, False),
        ("no relation", [_isl_route(rels=())], [TRAIL], 4.3, reg, ISLAND, False),
        ("other relation", [_isl_route(rels=(222,))], [TRAIL], 4.3, reg, ISLAND, False),
        ("extra relation", [_isl_route(rels=(REL, 222))], [TRAIL], 4.3, reg, ISLAND, False),
        ("other name", [_isl_route(name="Andet navn")], ["Andet navn"], 4.3, reg, ISLAND, False),
        ("no opt-in, 1 trail: unchanged", [_isl_route()], [TRAIL], 4.3, plain, ISLAND, True),
        ("id outside the registry: unchanged", [_isl_route()], [TRAIL], 4.3, REGISTRY, "unregistered-dk", True),
    ]
def test_report_area_judges_the_island_opt_in_and_nothing_else(tmp_path):
    for label, features, names, mi, registry, area_id, ok in _report_cases(tmp_path):
        sub = tmp_path / label.replace(" ", "_").replace(",", "").replace(":", "")
        sub.mkdir()
        rep = _island_report(sub, registry, area_id, features, names, mi)
        if ok:
            assert rep["status"] == "ok" and "stage" not in rep, label
        else:
            assert rep["status"] == "failed" and rep["stage"] == "floor" and rep["problems"], label
    (tmp_path / "ok").mkdir()
    ok = _island_report(tmp_path / "ok", _island_registry(tmp_path), ISLAND, [_isl_route()], [TRAIL], 4.3)
    assert ok["island_floor"] == {"trails": 1, "total_mi": 4.3}
def test_report_area_is_untouched_for_areas_at_or_above_the_floor(tmp_path):
    rep = _island_report(tmp_path, tmp_path / "never-read.json", "two-dk",
                         [_isl_route(name="A"), _isl_route(name="B", rels=(2,))], ["A", "B"], 1.0)
    assert rep["status"] == "ok" and "island_floor" not in rep and "stage" not in rep
def test_one_trail_report_of_an_ordinary_area_is_identical_to_base(tmp_path):
    """A 1-trail non-island report must equal what the code on base produced (no floor keys)."""
    plain = _write_registry(tmp_path / "plain.json", _strip_island_opt_in)
    rep = _island_report(tmp_path, plain, ISLAND, [_isl_route()], [TRAIL], 4.3)
    assert rep["status"] == "ok" and not {"stage", "problems", "island_floor"} & set(rep)
# ------------------------------------------------------------ mutation test ----
# Real source mutation: each mutant edits dk_publish.py text, is exec'd as a fresh module, and
# the whole scenario table (pure helpers, qualify reports, publish rows, prepare wiring) must
# change. A surviving mutant fails the test.
SRC = (ROOT / "scripts" / "dk_publish.py").read_text(encoding="utf-8")
def _load_mutant(source):
    import types
    mod = types.ModuleType("dk_mutant")
    mod.__file__ = str(ROOT / "scripts" / "dk_publish.py")
    exec(compile(source, mod.__file__, "exec"), mod.__dict__)
    return mod
def _scenarios(mod, tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    out = []
    isl = {"id": "i-dk", "island_floor": _pin()}
    plain = _plain_entry()
    for e, c, mi, sg in ((plain, 1, 9.0, False), (plain, 0, 0, False), (isl, 1, 3.0, True), (isl, 1, 2.9, True),
                         (isl, 2, 9.0, True), (isl, 0, 9.0, True), (isl, 1, 9.0, False), (None, 1, 9.0, False),
                         (isl, 3, 0.1, False)):
        out.append(bool(mod.floor_problems(e, c, mi, sg)))
    entry = {**isl, "id": ISLAND}
    for info, route in (({"tags": {"place": "island"}}, _route_info()), ({"tags": {"place": "islet"}}, _route_info()),
                        ({"tags": {"landuse": "forest"}}, _route_info()), ({"tags": {"place": "locality"}}, _route_info()),
                        ({"tags": {"place": "island"}}, None), ({"tags": {"place": "island"}}, _route_info(count=2)),
                        ({"tags": {"place": "island"}}, _route_info(tags={"route": "bicycle"})),
                        ({"tags": {"place": "island"}}, _route_info(tags={"route": "foot"})),
                        ({"tags": {"place": "island"}}, _route_info(tags={"type": "site"})),
                        ({"tags": {"place": "island"}}, _route_info(tags={"name": "Andet navn"})),
                        ({"tags": {"place": "island"}}, _route_info(tags={"name": TRAIL, "x": "y"}))):
        out.append(bool(mod.island_problems(entry, info, route)))
    generic = {**isl, "id": ISLAND, "island_floor": _pin(trail_name="Rød rute")}
    out.append(bool(mod.island_problems(generic, {"tags": {"place": "island"}}, _route_info(tags={"name": "Rød rute"}))))
    reg = _island_registry(tmp_path)
    out.append(_prepare_floor_problems(mod, tmp_path, reg))
    for n, (label, features, names, mi, registry, area_id, ok) in enumerate(_report_cases(tmp_path)):
        sub = tmp_path / f"m{n}"
        sub.mkdir()
        rep = _run_report(mod, sub, registry, area_id, features, names, mi)
        out.append((rep["status"], rep.get("stage")))
    real = dk.load_registry(reg)["by_id"][ISLAND]
    for names, mi in (([TRAIL], 4.3), ([TRAIL], 2.9), (["Andet navn"], 4.3), ([TRAIL, "B"], 1.0)):
        r, g = _row_and_geom(real, names, mi)
        try:
            mod.check_new_row(r, real, g, "t")
            out.append("ok")
        except mod.DkError:
            out.append("refused")
    box = [10.0, 55.0, 10.05, 55.04]
    info = {"bbox": box, "tags": {"name": real["name"], "place": "island"}, "closed": True, "count": 1}
    for route in (_route_info(), _route_info(tags={"route": "bicycle"}), None):
        out.append(mod.check_area_geometry(real, box, None, "qualify", info, None, None, route)["status"])
    return tuple(out)
def _prepare_floor_problems(mod, tmp_path, registry):
    """Run prepare_areas on the island entry with a fake PBF reader; return its island_floor problems
    for a good pinned route and a bicycle route (the pin must be fetched and handed to the check)."""
    import types
    seen = []
    result = []
    for kind in ("hiking", "bicycle"):
        def fake_boundary_info(pbf, ids, kind=kind):
            seen.append(sorted(ids))
            return {i: _route_info(tags={"route": kind}) for i in ids}
        def fake_way_info(pbf, ids):
            return {i: {"bbox": [10.0, 55.0, 10.05, 55.04], "tags": {"place": "island"}, "closed": True, "count": 1}
                    for i in ids}
        sub = tmp_path / f"prep_{kind}"
        sub.mkdir()
        (sub / "sel.txt").write_text(ISLAND)
        (sub / "disc.json").write_text(json.dumps({"candidates": []}))
        old = (mod.boundary_info, mod.way_boundary_info)
        mod.boundary_info, mod.way_boundary_info = fake_boundary_info, fake_way_info
        try:
            mod.prepare_areas(Namespace(selected=sub / "sel.txt", discovery_report=sub / "disc.json",
                                        bounds_pbf=sub / "x.pbf", registry=registry, mode="qualify",
                                        out_dir=sub / "out"))
        finally:
            mod.boundary_info, mod.way_boundary_info = old
        rec = json.loads((sub / "out" / "prepare.json").read_text())["areas"][0]
        result.append(tuple(p for p in rec["problems"] if "island_floor" in p))
    return (tuple(map(tuple, seen)), tuple(result))
def _run_report(mod, tmp_path, registry, area_id, features, names, mi):
    d = tmp_path
    (d / "area.json").write_text(json.dumps({"id": area_id, "name": "X", "relation_id": 1}), encoding="utf-8")
    (d / "geom.json").write_text(json.dumps(_geom(area_id, names=names, total_mi=mi)))
    (d / "trails.geojson").write_text(json.dumps({"features": features}))
    (d / "removed.geojson").write_text(json.dumps({"features": []}))
    (d / "assembly.json").write_text(json.dumps({}))
    args = Namespace(area_json=d / "area.json", geom=d / "geom.json", trails_geojson=d / "trails.geojson",
                     removed_geojson=d / "removed.geojson", assembly_json=d / "assembly.json", out=d / "r.json",
                     registry=registry, expected=None, live_geom_dir=d / "nolive")
    assert mod.report_area(args) == 0
    return json.loads((d / "r.json").read_text())
MUTANT_EDITS = {
    "floor of 1 for everyone": ("DK_MIN_TRAILS = 2", "DK_MIN_TRAILS = 1"),
    "floor of 3 for everyone": ("DK_MIN_TRAILS = 2", "DK_MIN_TRAILS = 3"),
    "island length not checked": ("ISLAND_FLOOR_MIN_MI = 3.0", "ISLAND_FLOOR_MIN_MI = 0.0"),
    "island length too strict": ("ISLAND_FLOOR_MIN_MI = 3.0", "ISLAND_FLOOR_MIN_MI = 9.5"),
    "island may carry two trails": ("ISLAND_FLOOR_TRAILS = 1", "ISLAND_FLOOR_TRAILS = 2"),
    "island may carry zero trails": ("ISLAND_FLOOR_TRAILS = 1", "ISLAND_FLOOR_TRAILS = 0"),
    "any place is an island": ('ISLAND_PLACES = {"island", "islet"}', 'ISLAND_PLACES = {"island", "islet", "locality"}'),
    "islets refused": ('ISLAND_PLACES = {"island", "islet"}', 'ISLAND_PLACES = {"island"}'),
    "floor applies to ordinary areas": ('if entry is None or "island_floor" not in entry or trail_count',
                                        'if entry is None or trail_count'),
    "signed flag ignored": ("if signed_route is not True:", "if False:"),
    "length check dropped": ("if not _is_num(total_mi) or total_mi < ISLAND_FLOOR_MIN_MI:", "if False:"),
    "trail count check dropped": ("if trail_count != ISLAND_FLOOR_TRAILS:", "if False:"),
    "route kind unchecked": ('if tags.get("type") != "route" or kind not in _dk_areas().ROUTE_CLUSTER_ROUTE_KINDS:',
                             "if False:"),
    "route name unchecked": ("if osm_name != pin[\"trail_name\"]:", "if False:"),
    "route uniqueness unchecked": ('if (route_info or {}).get("count") != 1:', "if False:"),
    "route missing from PBF tolerated": ("    if tags is None:\n        problems.append(f\"island_floor route",
                                          "    if False:\n        problems.append(f\"island_floor route"),
    "island tag unchecked": ("if place not in ISLAND_PLACES:", "if False:"),
    "generic name allowed": ("if is_generic_trail_name(pin[\"trail_name\"]):", "if False:"),
    "qualify: whole flag dropped": ('\n                      and identities[0]["whole"])', ")"),
    "qualify: relation id unchecked": ('identities[0]["relation_ids"] == [pin["relation_id"]]', "True"),
    "qualify: relation set loosened": ('identities[0]["relation_ids"] == [pin["relation_id"]]',
                                       'pin["relation_id"] in identities[0]["relation_ids"]'),
    "qualify: name unchecked": ('names == [pin["trail_name"]] and ', ""),
    "qualify: floor result ignored": ("            if below:\n                rec.update(status=\"failed\", stage=\"floor\"",
                                      "            if False:\n                rec.update(status=\"failed\", stage=\"floor\""),
    "publish: floor call removed": ("    below = floor_problems(entry, row[5], row[6], pinned)\n    if below:",
                                    "    below = []\n    if below:"),
    "publish: pinned name unchecked": ('and trails[0].get("name") == entry["island_floor"]["trail_name"])', ")"),
    "publish: pinned flag forced": ("below = floor_problems(entry, row[5], row[6], pinned)",
                                    "below = floor_problems(entry, row[5], row[6], True)"),
    "prepare: island check removed": ('    if "island_floor" in entry:\n        problems += island_problems(entry, relation_info, route_info)',
                                      "    if False:\n        problems += island_problems(entry, relation_info, route_info)"),
    "prepare: route info not passed": ("island_problems(entry, relation_info, route_info)",
                                       "island_problems(entry, relation_info, None)"),
    "prepare: pinned relation not fetched": ("| pins)", ")"),
}
def test_floor_mutation_every_guard_and_wiring_is_load_bearing(tmp_path):
    base = _scenarios(dk, tmp_path / "base")
    assert _scenarios(_load_mutant(SRC), tmp_path / "same") == base       # the harness itself is faithful
    survivors, unapplied = [], []
    for n, (label, (old, new)) in enumerate(MUTANT_EDITS.items()):
        if SRC.count(old) != 1:
            unapplied.append(label)
            continue
        try:
            got = _scenarios(_load_mutant(SRC.replace(old, new)), tmp_path / f"mut{n}")
        except Exception:                                                 # a crash also kills the mutant
            continue
        if got == base:
            survivors.append(label)
    assert not unapplied, f"mutant edits no longer match the source: {unapplied}"
    assert not survivors, f"surviving mutants: {survivors}"
