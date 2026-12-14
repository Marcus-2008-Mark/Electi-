"""End-to-end pipeline, geometry and checks tests (spec section 9)."""

import json
import math
from dataclasses import replace
from pathlib import Path

import pytest
from build123d import Align, Box, Location
from build123d import export_step

from app import checks, config, geometry
from app.models import (
    ElectiError,
    GeometryError,
    Load,
    Material,
    Mount,
    Part,
    Requirements,
    mass_kg,
)
from app.pipeline import _requirements_from_json, main, run

MAT = Material(
    id="al_6061_t6",
    name="Aluminium 6061-T6",
    density_kg_m3=2700.0,
    youngs_mpa=69000.0,
    poisson=0.33,
    yield_mpa=240.0,
    max_temp_c=150.0,
)

BASE_DIMS = {
    "arm_len_v_mm": 80.0,
    "arm_len_h_mm": 100.0,
    "width_mm": 40.0,
    "thickness_mm": 6.0,
    "thickness_min_mm": 4.0,
    "thickness_max_mm": 10.0,
    "load_x_mm": 90.0,
    "load_z_mm": 20.0,
}

HOLES = [
    Mount(name="hole_a", position_mm=(0.0, 60.0, 10.0), diameter_mm=6.0, restraint="bolt_hole"),
    Mount(name="hole_b", position_mm=(0.0, 60.0, 30.0), diameter_mm=6.0, restraint="bolt_hole"),
]


def lab_req(**dim_overrides: float) -> Requirements:
    dims = dict(BASE_DIMS)
    dims.update(dim_overrides)
    return Requirements(
        part_type="l_bracket",
        purpose="checkpoint 4 tests",
        loads=[Load(name="weight", force_n=(0.0, 0.0, -500.0), at="load")],
        dimensions=dims,
        mounts=list(HOLES),
        max_temp_c=25.0,
        environment="indoor laboratory",
        confirmed=True,
    )


def with_holes(*mounts: Mount) -> Requirements:
    return replace(lab_req(), mounts=list(mounts))


@pytest.fixture
def jobs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    return config.JOBS_DIR


@pytest.fixture(scope="module")
def module_jobs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    jobs = tmp_path_factory.mktemp("cp6_jobs") / "jobs"
    original = config.JOBS_DIR
    config.JOBS_DIR = jobs
    yield jobs
    config.JOBS_DIR = original


def test_build_l_bracket_volume(tmp_path: Path):
    parts = geometry.build(lab_req(), MAT, tmp_path)
    assert len(parts) == 1
    part = parts[0]
    expected = (
        6.0 * (80.0 + 100.0 - 6.0) * 40.0
        + (4.0**2 - math.pi * 4.0**2 / 4.0) * 40.0
        - 2 * math.pi * 3.0**2 * 6.0
    )
    assert abs(part.volume_mm3 - expected) < 1.0
    assert part.mass_kg == pytest.approx(part.volume_mm3 * 2700e-9, rel=1e-9)
    assert part.step_path.exists()
    assert set(part.regions) == {"mount", "load"}
    assert part.regions["mount"] and part.regions["load"]


@pytest.mark.parametrize(
    "kind, payload",
    [
        ("unconfirmed", None),
        ("dims_missing", "width_mm"),
        ("dims", {**BASE_DIMS, "width_mm": -5.0}),
        ("dims", {**BASE_DIMS, "thickness_mm": 12.0}),
        ("dims", {**BASE_DIMS, "thickness_min_mm": 11.0}),
        ("dims", {**BASE_DIMS, "thickness_mm": 1.5, "thickness_min_mm": 1.0}),
        ("dims", {**BASE_DIMS, "load_x_mm": 5.0}),
        ("dims", {**BASE_DIMS, "load_z_mm": 40.5}),
        ("dims", {**BASE_DIMS, "arm_len_v_mm": 7.5, "arm_len_h_mm": 7.5, "load_x_mm": 7.0}),
    ],
)
def test_build_rejects_bad_requirements(kind, payload, tmp_path: Path):
    req = lab_req()
    if kind == "unconfirmed":
        req = replace(req, confirmed=False)
    elif kind == "dims_missing":
        req = replace(req, dimensions={k: v for k, v in req.dimensions.items() if k != payload})
    else:
        req = replace(req, dimensions=dict(payload))
    with pytest.raises(GeometryError):
        geometry.build(req, MAT, tmp_path)


def test_build_rejects_bad_holes(tmp_path: Path):
    cases = [
        [],
        [Mount(name="a", position_mm=(0.0, 90.0, 10.0), diameter_mm=6.0, restraint="bolt_hole")],
        [Mount(name="a", position_mm=(0.0, 78.5, 10.0), diameter_mm=6.0, restraint="bolt_hole")],
        [Mount(name="a", position_mm=(0.0, 60.0, -2.0), diameter_mm=6.0, restraint="bolt_hole")],
        [Mount(name="a", position_mm=(0.0, 60.0, 10.0), diameter_mm=0.0, restraint="bolt_hole")],
        [
            Mount(name="a", position_mm=(0.0, 60.0, 10.0), diameter_mm=6.0, restraint="bolt_hole"),
            Mount(name="b", position_mm=(0.0, 60.0, 13.0), diameter_mm=6.0, restraint="bolt_hole"),
        ],
    ]
    for mounts in cases:
        with pytest.raises(GeometryError):
            geometry.build(with_holes(*mounts), MAT, tmp_path)


def test_checks_pass_on_lab_bracket(tmp_path: Path):
    parts = geometry.build(lab_req(), MAT, tmp_path)
    results = checks.run(parts, lab_req())
    by_name = {r.name: r for r in results}
    assert {
        "thickness_range",
        "mass",
        "centre_of_gravity",
        "interference",
        "minimum_wall",
        "drill_size",
        "hole_edge_distance",
        "tool_clearance",
    } <= set(by_name)
    assert all(r.status == "pass" for r in results)
    assert by_name["centre_of_gravity"].message.startswith("centre of gravity")


def test_checks_mass_limit_fail(tmp_path: Path):
    parts = geometry.build(lab_req(), MAT, tmp_path)
    results = checks.run(parts, replace(lab_req(), mass_limit_kg=0.05))
    mass = next(r for r in results if r.name == "mass")
    assert mass.status == "fail"
    assert mass.value > mass.limit


def test_checks_thickness_range_fail(tmp_path: Path):
    parts = geometry.build(lab_req(), MAT, tmp_path)
    bad = replace(lab_req(), dimensions={**BASE_DIMS, "thickness_max_mm": 5.0})
    thickness = next(r for r in checks.run(parts, bad) if r.name == "thickness_range")
    assert thickness.status == "fail"
    assert thickness.value == 6.0 and thickness.limit == 5.0


def test_checks_drill_size_fail(tmp_path: Path):
    parts = geometry.build(
        with_holes(Mount(name="a", position_mm=(0.0, 60.0, 10.0), diameter_mm=7.0, restraint="bolt_hole")),
        MAT,
        tmp_path,
    )
    drill = next(r for r in checks.run(parts, with_holes(Mount(name="a", position_mm=(0.0, 60.0, 10.0), diameter_mm=7.0, restraint="bolt_hole"))) if r.name == "drill_size")
    assert drill.status == "fail"


def test_checks_hole_edge_distance_fail(tmp_path: Path):
    mounts = (
        Mount(name="a", position_mm=(0.0, 60.0, 4.0), diameter_mm=6.0, restraint="bolt_hole"),
        Mount(name="b", position_mm=(0.0, 60.0, 30.0), diameter_mm=6.0, restraint="bolt_hole"),
    )
    parts = geometry.build(with_holes(*mounts), MAT, tmp_path)
    edge = next(r for r in checks.run(parts, with_holes(*mounts)) if r.name == "hole_edge_distance")
    assert edge.status == "fail"
    assert edge.value == pytest.approx(1.0)


def test_checks_tool_clearance_fail(tmp_path: Path):
    mounts = (
        Mount(name="a", position_mm=(0.0, 60.0, 10.0), diameter_mm=6.0, restraint="bolt_hole"),
        Mount(name="b", position_mm=(0.0, 60.0, 17.0), diameter_mm=6.0, restraint="bolt_hole"),
    )
    parts = geometry.build(with_holes(*mounts), MAT, tmp_path)
    clearance = next(r for r in checks.run(parts, with_holes(*mounts)) if r.name == "tool_clearance")
    assert clearance.status == "fail"
    assert clearance.value == pytest.approx(1.0)


def test_checks_interference(tmp_path: Path):
    beam_req = Requirements(
        part_type="beam_benchmark",
        purpose="interference test",
        loads=[Load(name="tip", force_n=(0.0, 0.0, -100.0), at="load")],
        dimensions={"length_mm": 100.0, "width_mm": 8.0, "height_mm": 8.0},
        confirmed=True,
    )
    first = geometry.build(beam_req, MAT, tmp_path / "a")[0]
    second = geometry.build(beam_req, MAT, tmp_path / "b")[0]
    overlapping = checks.run([first, second], beam_req)
    assert next(r for r in overlapping if r.name == "interference").status == "fail"

    offset_step = tmp_path / "offset.step"
    export_step(
        Box(100.0, 8.0, 8.0, align=(Align.MIN, Align.MIN, Align.MIN)).moved(
            Location((0.0, 50.0, 0.0))
        ),
        str(offset_step),
    )
    apart = Part(
        id="beam_offset",
        name="offset beam",
        material_id=MAT.id,
        step_path=offset_step,
        volume_mm3=6400.0,
        mass_kg=mass_kg(6400.0, MAT.density_kg_m3),
    )
    clear = checks.run([first, apart], beam_req)
    assert next(r for r in clear if r.name == "interference").status == "pass"


def test_pipeline_end_to_end(jobs_dir: Path):
    result = run(lab_req(), "cp4_e2e")
    assert result.verdict == "pass_preliminary"
    assert result.converged is True
    assert result.safety_factor >= config.SAFETY_FACTOR
    assert result.frd_path is not None and result.frd_path.exists()

    status_path = jobs_dir / "cp4_e2e" / "status.json"
    status = json.loads(status_path.read_text())
    assert status["stages"][-1]["stage"] == "export"
    assert status["stages"][0]["stage"] == "materials"
    assert status["materials_tried"] == ["al_6061_t6"]
    rejection_ids = {r["material_id"] for r in status["material_rejections"]}
    assert {"fe_1020_cd", "fe_4130"} <= rejection_ids
    mesh_stages = [s for s in status["stages"] if s["stage"] == "mesh"]
    assert len(mesh_stages) == 3

    again = run(lab_req(), "cp4_e2e")
    assert again == result
    status_after = json.loads(status_path.read_text())
    assert status_after == status


def test_pipeline_refuses_unconfirmed(jobs_dir: Path):
    with pytest.raises(ElectiError, match="not confirmed"):
        run(replace(lab_req(), confirmed=False), "cp4_unconfirmed")


def test_pipeline_tries_next_material_on_fail(jobs_dir, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "SAFETY_FACTOR", 1000.0)
    result = run(lab_req(), "cp4_fallback")
    assert result.verdict == "fail"
    status = json.loads((jobs_dir / "cp4_fallback" / "status.json").read_text())
    assert status["materials_tried"] == ["al_6061_t6", "al_7075_t6", "ti_6al_4v"]
    assert status["material"] == "ti_6al_4v"
    assert status["result"]["verdict"] == "fail"


def test_pipeline_cli(jobs_dir, tmp_path: Path, capsys: pytest.CaptureFixture):
    req_path = tmp_path / "req.json"
    req_path.write_text(
        json.dumps(
            {
                "part_type": "l_bracket",
                "purpose": "cli test",
                "loads": [{"name": "weight", "force_n": [0.0, 0.0, -500.0], "at": "load"}],
                "dimensions": BASE_DIMS,
                "mounts": [
                    {"name": "hole_a", "position_mm": [0.0, 60.0, 10.0], "diameter_mm": 6.0},
                    {"name": "hole_b", "position_mm": [0.0, 60.0, 30.0], "diameter_mm": 6.0},
                ],
                "max_temp_c": 25.0,
                "environment": "indoor laboratory",
                "confirmed": True,
            }
        )
    )
    assert main(["cp4_cli", str(req_path)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["verdict"] == "pass_preliminary"

    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps({"part_type": "l_bracket", "bogus_key": 1}))
    assert main(["cp4_bad", str(bad_path)]) == 1
    assert "BLOCKED" in capsys.readouterr().err

    assert main(["cp4_missing", str(tmp_path / "nope.json")]) == 1


def test_requirements_from_json_rejects_unknown_keys():
    with pytest.raises(ElectiError, match="unknown requirement keys"):
        _requirements_from_json({"part_type": "l_bracket", "mystery": True})


# --------------------------------------- checkpoint 6: exporter and viewer

def _read_glb(path: Path):
    import struct

    data = path.read_bytes()
    magic, version, total = struct.unpack_from("<III", data, 0)
    assert magic == 0x46546C67 and version == 2 and total == len(data)
    json_len, json_type = struct.unpack_from("<II", data, 12)
    assert json_type == 0x4E4F534A
    gltf = json.loads(data[20 : 20 + json_len])
    bin_offset = 20 + json_len
    bin_len, bin_type = struct.unpack_from("<II", data, bin_offset)
    assert bin_type == 0x004E4942
    return gltf, data[bin_offset + 8 : bin_offset + 8 + bin_len]


def test_pipeline_exports_glb_bom_report(jobs_dir: Path):
    run(lab_req(), "cp6_e2e")
    job = jobs_dir / "cp6_e2e"
    files = {path.name for path in job.iterdir()}
    assert "l_bracket.glb" in files and "bom.csv" in files and "report.html" in files

    gltf, bin_data = _read_glb(job / "l_bracket.glb")
    node_names = [node.get("name") for node in gltf["nodes"]]
    assert "l_bracket" in node_names
    legend = gltf["asset"]["extras"]["electi"]["stress_legend"]
    assert legend["min_mpa"] == 0.0 and legend["max_mpa"] > 0
    prim = gltf["meshes"][0]["primitives"][0]
    assert "POSITION" in prim["attributes"] and "COLOR_0" in prim["attributes"]

    report = (job / "report.html").read_text()
    assert "never a statement that a part is safe" in report
    assert "Sources" in report and "wikipedia.org" in report and "http" in report
    assert "certified" not in report.lower()

    bom_text = (job / "bom.csv").read_text()
    assert bom_text.startswith("part_id,part_name,material_id")
    assert "l_bracket" in bom_text


def test_viewer_static_served():
    from app.api import create_app

    client = create_app().test_client()
    page = client.get("/")
    assert page.status_code == 200 and b"Electi" in page.data
    assert client.get("/viewer.js").status_code == 200
    assert client.get("/style.css").status_code == 200
    assert client.get("/no-such-file.js").status_code == 404


# --------------------------------------------- checkpoint 7: lower wishbone

WISHBONE_DIMS = {
    "pivot_front_x_mm": 0.0,
    "pivot_front_y_mm": 160.0,
    "pivot_rear_x_mm": 260.0,
    "pivot_rear_y_mm": 160.0,
    "ball_joint_x_mm": 150.0,
    "ball_joint_y_mm": 260.0,
    "ball_joint_z_mm": 90.0,
    "spring_mount_x_mm": 60.0,
    "spring_mount_y_mm": 200.0,
    "spring_mount_z_mm": 120.0,
    "spring_axis_dx": 0.0,
    "spring_axis_dy": 0.2,
    "spring_axis_dz": 1.0,
    "tube_od_mm": 25.0,
    "tube_wall_mm": 3.0,
    "spring_force_n": 12000.0,
}


def wishbone_req(**dim_overrides: float) -> Requirements:
    dims = dict(WISHBONE_DIMS)
    dims.update(dim_overrides)
    return Requirements(
        part_type="lower_wishbone",
        purpose="checkpoint 7 tests",
        loads=[
            Load(name="vertical_corner", force_n=(0.0, 0.0, -800.0), at="ball_joint"),
            Load(name="braking", force_n=(-600.0, 0.0, -450.0), at="ball_joint"),
        ],
        dimensions=dims,
        mounts=[],
        max_temp_c=25.0,
        mass_limit_kg=5.0,
        budget=8000,
        currency="NGN",
        environment="off-road vehicle",
        confirmed=True,
    )


def test_build_wishbone(tmp_path: Path):
    parts = geometry.build(wishbone_req(), MAT, tmp_path)
    part = parts[0]
    assert part.id == "lower_wishbone"
    assert part.volume_mm3 > 0
    assert part.mass_kg == pytest.approx(part.volume_mm3 * 2700e-9, rel=1e-9)
    assert set(part.regions) == {"pivot_front", "pivot_rear", "spring", "load"}
    assert all(part.regions[name] for name in part.regions)
    assert part.step_path.exists()


@pytest.mark.parametrize(
    "kind, payload",
    [
        ("wall_too_thick", {"tube_wall_mm": 13.0}),
        ("pivots_too_close", {"pivot_rear_x_mm": 20.0}),
        ("mount_on_ball", {"spring_mount_x_mm": 150.0, "spring_mount_y_mm": 260.0, "spring_mount_z_mm": 90.0}),
        ("zero_axis", {"spring_axis_dx": 0.0, "spring_axis_dy": 0.0, "spring_axis_dz": 0.0}),
    ],
)
def test_build_rejects_bad_wishbone(kind, payload, tmp_path: Path):
    with pytest.raises(GeometryError):
        geometry.build(wishbone_req(**payload), MAT, tmp_path)


def test_wishbone_requirements_rows():
    from app import requirements as requirements_mod

    rows = {r.name: r for r in requirements_mod.check(wishbone_req())}
    assert rows["fields_complete"].status == "pass"
    assert rows["tube_wall_thinner_than_radius"].status == "pass"
    assert rows["wishbone_layout"].status == "pass"

    bad_wall = {r.name: r for r in requirements_mod.check(wishbone_req(tube_wall_mm=13.0))}
    assert bad_wall["tube_wall_thinner_than_radius"].status == "fail"

    missing = requirements_mod.missing_fields(
        replace(wishbone_req(), dimensions={k: v for k, v in WISHBONE_DIMS.items() if k != "spring_force_n"})
    )
    assert "spring_force" in missing


def test_wishbone_spring_capacity_check(tmp_path: Path):
    from app import checks as checks_mod

    parts = geometry.build(wishbone_req(), MAT, tmp_path)
    rows = {r.name: r for r in checks_mod.run(parts, wishbone_req())}
    assert rows["spring_capacity"].status == "pass"
    assert rows["minimum_wall"].status == "pass"

    overloaded = {
        r.name: r
        for r in checks_mod.run(parts, wishbone_req(spring_force_n=100.0))
    }
    assert overloaded["spring_capacity"].status == "warning"


@pytest.fixture(scope="module")
def wb_run(module_jobs: Path):
    cached = {}

    def factory():
        if "result" not in cached:
            cached["result"] = run(wishbone_req(), "cp7")
        return cached["result"]

    return factory


def test_wishbone_end_to_end(wb_run):
    result = wb_run()
    assert result.verdict == "pass_preliminary"
    assert result.converged is True
    assert result.max_vm_mpa and result.max_vm_mpa > 0
    assert any("worst of 2 load cases" in reason for reason in result.reasons)

    job = config.JOBS_DIR / "cp7"
    status = json.loads((job / "status.json").read_text())
    assert status["stages"][-1]["stage"] == "export"
    checks_by_name = {c["name"]: c for c in status["checks_summary"]}
    assert checks_by_name["spring_capacity"]["status"] == "pass"

    files = {path.name for path in job.iterdir()}
    assert "lower_wishbone.glb" in files
    assert "bom.csv" in files and "report.html" in files
    assert any(name.startswith("lower_wishbone_s") and name.endswith("c1.frd") for name in files)

    gltf, bin_data = _read_glb(job / "lower_wishbone.glb")
    node_names = [node.get("name") for node in gltf["nodes"]]
    assert "lower_wishbone" in node_names
    legend = gltf["asset"]["extras"]["electi"]["stress_legend"]
    assert legend["max_mpa"] == pytest.approx(result.max_vm_mpa, rel=1e-6)

    report_text = (job / "report.html").read_text()
    assert "Pivot sleeves are pinned radially" in report_text
    assert "worst of 2 load cases" in report_text
