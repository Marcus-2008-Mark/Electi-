"""Unit tests for materials.py and failures.py (spec section 9)."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from app import config
from app.failures import find, load as load_failures
from app.materials import load as load_materials
from app.materials import select, select_detailed
from app.models import DataError, Filters, Load, Material, Requirements

MATERIALS_PATH = config.MATERIALS_PATH
FAILURES_PATH = config.FAILURES_PATH


def lab_requirements(max_temp_c: float = 25.0) -> Requirements:
    return Requirements(
        part_type="beam_benchmark",
        purpose="unit test",
        loads=[Load(name="tip", force_n=(0.0, 0.0, -100.0), at="load")],
        max_temp_c=max_temp_c,
        environment="indoor laboratory",
        confirmed=True,
    )


def test_load_real_materials():
    materials = load_materials(MATERIALS_PATH)
    assert len(materials) == 5
    ids = [m.id for m in materials]
    assert len(set(ids)) == 5
    assert {"fe_1020_cd", "fe_4130", "al_6061_t6", "al_7075_t6", "ti_6al_4v"} == set(ids)
    for m in materials:
        assert m.sources, f"{m.id} has no sources"
        for source in m.sources:
            assert source.checked_on == "2026-12-12"


def test_select_lab_requirements():
    req = lab_requirements()
    selected, rejections = select_detailed(req, load_materials(MATERIALS_PATH))
    selected_ids = {m.id for m in selected}
    assert selected_ids == {"al_6061_t6", "al_7075_t6", "ti_6al_4v"}
    reasons = {r.material_id: r.reason for r in rejections}
    assert "no sourced max service temperature" in reasons["fe_1020_cd"]
    assert "no sourced max service temperature" in reasons["fe_4130"]


def test_select_temperature_is_hard():
    hot = select(lab_requirements(max_temp_c=200.0), load_materials(MATERIALS_PATH))
    assert {m.id for m in hot} == {"ti_6al_4v"}
    hotter = select(lab_requirements(max_temp_c=400.0), load_materials(MATERIALS_PATH))
    assert hotter == []
    rejected = select_detailed(
        lab_requirements(max_temp_c=400.0), load_materials(MATERIALS_PATH)
    )[1]
    reasons = {r.material_id: r.reason for r in rejected}
    assert "below required 400 C" in reasons["ti_6al_4v"]


def test_select_rejects_unsourced_and_incomplete(tmp_path: Path):
    materials = load_materials(MATERIALS_PATH)
    unsourced = replace(materials[0], id="fake_a", sources=[])
    missing_yield = replace(materials[1], id="fake_b", yield_mpa=None)
    selected, rejections = select_detailed(
        lab_requirements(), [unsourced, missing_yield]
    )
    assert selected == []
    reasons = {r.material_id: r.reason for r in rejections}
    assert reasons["fake_a"] == "no source listed"
    assert reasons["fake_b"] == "no sourced yield_mpa"


def test_select_rejects_currency_mismatch():
    materials = load_materials(MATERIALS_PATH)
    priced = replace(materials[2], price_per_kg=10.0, currency="NGN")
    req = replace(lab_requirements(), budget=1000.0, currency="USD")
    selected, rejections = select_detailed(req, [priced])
    assert selected == []
    assert rejections[0].reason.startswith("price currency NGN does not match")


def test_material_load_rejects_bad_entries(tmp_path: Path):
    good = json.loads(MATERIALS_PATH.read_text())[0]
    bad_unknown_key = dict(good, mystery_field=1)
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps([bad_unknown_key]))
    with pytest.raises(DataError, match="unknown keys"):
        load_materials(bad_path)

    bad_date = dict(good, sources=[dict(good["sources"][0], checked_on="12/12/2026")])
    bad_path.write_text(json.dumps([bad_date]))
    with pytest.raises(DataError, match="YYYY-MM-DD"):
        load_materials(bad_path)

    negative = dict(good, yield_mpa=-5)
    bad_path.write_text(json.dumps([negative]))
    with pytest.raises(DataError, match="positive"):
        load_materials(bad_path)


def test_failures_load_and_validation():
    entries = load_failures(FAILURES_PATH)
    assert len(entries) == 6
    for entry in entries:
        assert entry.source.title and entry.source.reference


def test_find_warns_with_source():
    req = lab_requirements(max_temp_c=200.0)
    results = find("al_6061_t6", req)
    assert results, "thermal failure case must match at 200 C"
    assert all(r.status == "warning" for r in results)
    assert any("Czerwinski" in r.message for r in results)
    thermal = next(r for r in results if "thermal" in r.name)
    assert thermal.value == 200.0
    assert thermal.limit == 150.0


def test_find_marine_environment():
    req = replace(lab_requirements(), environment="marine dockside")
    results_6061 = find("al_6061_t6", req)
    assert any("scc_chloride" in r.name for r in results_6061)
    results_7075 = find("al_7075_t6", req)
    assert any("scc_chloride" in r.name for r in results_7075)


def test_find_cold_condition():
    cold_req = replace(
        lab_requirements(), filters=Filters(min_service_temp_c=-20.0)
    )
    results = find("fe_1020_cd", cold_req)
    assert any("liberty_ship" in r.name for r in results)
    assert results[0].status == "warning"
    assert results[0].value == -20.0


def test_find_none_in_data_is_not_safe():
    req = lab_requirements(max_temp_c=25.0)
    results = find("ti_6al_4v", req)
    assert len(results) == 1
    assert results[0].status == "info"
    assert "none in our data" in results[0].message
    assert results[0].status != "pass"


def test_find_rejects_unknown_trigger(tmp_path: Path):
    bad = [
        {
            "id": "x",
            "material_id": "al_6061_t6",
            "condition": "c",
            "what_happened": "w",
            "consequence": "c2",
            "trigger": {"type": "magic"},
            "source": {
                "title": "t",
                "reference": "r",
                "checked_on": "2026-12-12",
            },
        }
    ]
    bad_path = tmp_path / "bad_failures.json"
    bad_path.write_text(json.dumps(bad))
    with pytest.raises(DataError, match="trigger type"):
        find("al_6061_t6", lab_requirements(), bad_path)
