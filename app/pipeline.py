"""Runs the stages and records progress (spec section 9).

Only pipeline.py connects stages. Stages import models.py and config.py,
never each other. A rerun of a completed job returns the saved result.
"""

from __future__ import annotations

import json
import logging
import math
import sys
from dataclasses import asdict
from pathlib import Path

from app import checks, config, exporter, geometry, materials as materials_mod, mesher, results as results_mod, solver
from app.models import (
    DataError,
    ElectiError,
    GeometryError,
    IntakeError,
    Load,
    Material,
    Mesh,
    Mount,
    Part,
    Requirements,
    SimResult,
)

LOG = logging.getLogger(__name__)

_KNOWN_KEYS = {
    "part_type",
    "purpose",
    "loads",
    "dimensions",
    "mounts",
    "max_temp_c",
    "mass_limit_kg",
    "budget",
    "currency",
    "environment",
    "confirmed",
}


def _load_saved_result(job: Path) -> SimResult | None:
    status_path = job / "status.json"
    if not status_path.exists():
        return None
    try:
        data = json.loads(status_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise DataError(f"unreadable status file {status_path}: {exc}") from exc
    saved = data.get("result")
    if not saved:
        return None
    frd_path = saved.get("frd_path")
    return SimResult(
        max_vm_mpa=saved.get("max_vm_mpa"),
        max_disp_mm=saved.get("max_disp_mm"),
        safety_factor=saved.get("safety_factor"),
        converged=bool(saved.get("converged")),
        frd_path=Path(frd_path) if frd_path else None,
        verdict=saved["verdict"],
        reasons=list(saved.get("reasons", [])),
    )


def _serialize_result(result: SimResult) -> dict:
    data = asdict(result)
    data["frd_path"] = str(data["frd_path"]) if data["frd_path"] else None
    return data


def _write_status(job: Path, status: dict) -> None:
    (job / "status.json").write_text(json.dumps(status, indent=2) + "\n")
    LOG.info("status: %s", " -> ".join(stage["stage"] for stage in status["stages"]))


def _record(job: Path, status: dict, stage: str, **detail) -> None:
    status["stages"].append({"stage": stage, **detail})
    _write_status(job, status)


def _mesh_sizes(req: Requirements) -> list[float]:
    if req.part_type == "beam_benchmark":
        return list(config.MESH_SIZES_MM)
    if req.part_type == "lower_wishbone":
        wall = req.dimensions.get("tube_wall_mm")
        if wall is None or wall <= 0:
            raise GeometryError("tube_wall_mm missing; cannot size the mesh")
        sizes = sorted({round(f * wall, 3) for f in config.WISHBONE_MESH_FRACTIONS})
        LOG.info("mesh sizes from tube wall %.1f mm: %s", wall, sizes)
        return sizes
    thickness = req.dimensions.get("thickness_mm")
    if thickness is None or thickness <= 0:
        raise GeometryError("thickness missing; cannot size the mesh")
    sizes = sorted({round(fraction * thickness, 3) for fraction in config.L_BRACKET_MESH_FRACTIONS})
    LOG.info("mesh sizes from thickness %.1f mm: %s", thickness, sizes)
    return sizes


def _wishbone_node_rules(req: Requirements) -> dict:
    """Geometric node-set selection for the wishbone restraints and load."""
    od = req.dimensions["tube_od_mm"]
    tol = 1e-3
    radius = od / 2 + tol
    plane_tol = max(0.5, 0.02 * od)
    components = (
        req.dimensions["spring_axis_dx"],
        req.dimensions["spring_axis_dy"],
        req.dimensions["spring_axis_dz"],
    )
    norm = math.sqrt(sum(value**2 for value in components))
    axis = tuple(value / norm for value in components)
    return {
        "pivot_front": {
            "kind": "cylinder_band",
            "point": (req.dimensions["pivot_front_x_mm"], req.dimensions["pivot_front_y_mm"], 0.0),
            "dir": (1.0, 0.0, 0.0),
            "radius": radius,
            "half_len": config.WISHBONE_SLEEVE_LEN_MM / 2 + tol,
        },
        "pivot_rear": {
            "kind": "cylinder_band",
            "point": (req.dimensions["pivot_rear_x_mm"], req.dimensions["pivot_rear_y_mm"], 0.0),
            "dir": (1.0, 0.0, 0.0),
            "radius": radius,
            "half_len": config.WISHBONE_SLEEVE_LEN_MM / 2 + tol,
        },
        "spring": {
            "kind": "disc",
            "center": (
                req.dimensions["spring_mount_x_mm"],
                req.dimensions["spring_mount_y_mm"],
                req.dimensions["spring_mount_z_mm"],
            ),
            "normal": axis,
            "radius": radius,
            "tol": plane_tol,
        },
        "load": {
            "kind": "disc",
            "center": (
                req.dimensions["ball_joint_x_mm"],
                req.dimensions["ball_joint_y_mm"],
                req.dimensions["ball_joint_z_mm"],
            ),
            "normal": (0.0, 0.0, 1.0),
            "radius": radius,
            "tol": plane_tol,
        },
    }


def _case_node_loads(
    mesh_obj: Mesh, load: Load
) -> dict[int, tuple[float, float, float]]:
    """Distribute one load case over the loaded face with area weighting
    (spec section 10)."""
    nodes = mesh_obj.node_sets["load"]
    areas = mesh_obj.load_node_area_mm2
    if areas:
        total_area = sum(areas.get(node, 0.0) for node in nodes)
        if total_area <= 0:
            raise DataError("load face has zero area")
        weights = {node: areas.get(node, 0.0) / total_area for node in nodes}
    else:
        share = 1.0 / len(nodes)
        weights = {node: share for node in nodes}
    return {
        node: (load.force_n[0] * w, load.force_n[1] * w, load.force_n[2] * w)
        for node, w in weights.items()
    }


def _solve_all_cases(
    req: Requirements,
    parts: list[Part],
    mat: Material,
    job: Path,
    status: dict,
) -> dict[str, list[Path]]:
    """Mesh once per size, then solve every load case at every size.

    The wishbone solves each stated wheel load case separately; other part
    types keep their merged single case. The deflection benchmark keeps
    equal-per-node loads (spec section 10 allows it only there)."""
    rules = _wishbone_node_rules(req) if req.part_type == "lower_wishbone" else None
    sizes = _mesh_sizes(req)
    meshes = []
    for size in sizes:
        mesh_obj = mesher.mesh(parts[0], size, node_set_rules=rules)
        meshes.append(mesh_obj)
        _record(
            job,
            status,
            "mesh",
            size_mm=size,
            nodes=len(mesh_obj.nodes),
            elements=len(mesh_obj.elements),
        )

    if req.part_type == "lower_wishbone":
        cases = [(f"case_{index + 1}", load) for index, load in enumerate(req.loads)]
    elif req.part_type == "beam_benchmark":
        cases = [("case_1", None)]  # equal per node, benchmark exception
    else:
        total_z = sum(load.force_n[2] for load in req.loads if load.at == "load")
        merged = Load(name="merged", force_n=(0.0, 0.0, total_z), at="load")
        cases = [("case_1", merged)]

    frd_groups: dict[str, list[Path]] = {}
    multi = len(cases) > 1
    for label, load in cases:
        frds: list[Path] = []
        for mesh_obj in meshes:
            node_loads = None if load is None else _case_node_loads(mesh_obj, load)
            case_label = None
            if multi:
                case_label = (
                    f"{req.part_type}_s{str(mesh_obj.size_mm).replace('.', 'p')}"
                    f"c{label.split('_')[1]}"
                )
            frd = solver.solve(mesh_obj, mat, req, job, node_loads=node_loads, case_label=case_label)
            frds.append(frd)
            _record(job, status, "solve", size_mm=mesh_obj.size_mm, frd=frd.name, case=label)
        frd_groups[label] = frds
    return frd_groups


def run(req: Requirements, job_id: str) -> SimResult:
    if not req.confirmed:
        raise ElectiError("requirements are not confirmed; refusing to run")
    job = config.JOBS_DIR / job_id
    saved = _load_saved_result(job)
    if saved is not None:
        LOG.info("job %s already completed; returning saved result", job_id)
        return saved
    job.mkdir(parents=True, exist_ok=True)
    status: dict = {
        "job_id": job_id,
        "part_type": req.part_type,
        "stages": [],
        "materials_tried": [],
        "material_rejections": [],
    }

    catalogue = materials_mod.load(config.MATERIALS_PATH)
    selected, rejections = materials_mod.select_detailed(req, catalogue)
    status["material_rejections"] = [
        {"material_id": rejection.material_id, "reason": rejection.reason}
        for rejection in rejections
    ]
    _record(job, status, "materials", selected=[m.id for m in selected])
    if not selected:
        raise DataError(
            "no selectable material; reasons: "
            + "; ".join(f"{r.material_id}: {r.reason}" for r in rejections)
        )

    result: SimResult | None = None
    for mat in selected[: config.MAX_MATERIALS_TRIED]:
        LOG.info("trying material %s", mat.id)
        status["materials_tried"].append(mat.id)
        parts: list[Part] = geometry.build(req, mat, job)
        _record(job, status, "geometry", part=parts[0].id, mass_kg=round(parts[0].mass_kg, 6))
        check_results = checks.run(parts, req)
        _record(
            job,
            status,
            "checks",
            failed=[c.name for c in check_results if c.status == "fail"],
        )
        frd_groups = _solve_all_cases(req, parts, mat, job, status)
        result = results_mod.evaluate(frd_groups, mat, check_results)
        status["material"] = mat.id
        _record(job, status, "results", verdict=result.verdict, reasons=result.reasons)
        if result.verdict != "fail":
            break
        LOG.warning("material %s verdict fail; trying next ranked material", mat.id)

    if result is None:
        raise DataError("pipeline produced no result")
    glb = exporter.export_glb(parts, result, job)
    bom = exporter.export_bom(parts, job)
    report = exporter.export_report(req, mat, check_results, result, job)
    _record(job, status, "export", glb=glb.name, bom=bom.name, report=report.name)
    status["checks_summary"] = [
        {
            "name": check.name,
            "status": check.status,
            "message": check.message,
            "value": check.value,
            "limit": check.limit,
        }
        for check in check_results
    ]
    status["result"] = _serialize_result(result)
    _write_status(job, status)
    return result


def _requirements_from_json(data: dict) -> Requirements:
    unknown = set(data) - _KNOWN_KEYS
    if unknown:
        raise IntakeError(f"unknown requirement keys: {sorted(unknown)}")
    loads = [
        Load(name=item["name"], force_n=tuple(item["force_n"]), at=item["at"])
        for item in data.get("loads", [])
    ]
    mounts = [
        Mount(
            name=item["name"],
            position_mm=tuple(item["position_mm"]),
            diameter_mm=item["diameter_mm"],
            restraint=item.get("restraint", "bolt_hole"),
        )
        for item in data.get("mounts", [])
    ]
    return Requirements(
        part_type=data["part_type"],
        purpose=data.get("purpose"),
        loads=loads,
        dimensions={k: float(v) for k, v in data.get("dimensions", {}).items()},
        mounts=mounts,
        max_temp_c=data.get("max_temp_c"),
        mass_limit_kg=data.get("mass_limit_kg"),
        budget=data.get("budget"),
        currency=data.get("currency"),
        environment=data.get("environment"),
        confirmed=bool(data.get("confirmed", False)),
    )


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python -m app.pipeline <job_id> <requirements.json>", file=sys.stderr)
        return 2
    job_id, req_path = argv
    try:
        data = json.loads(Path(req_path).read_text())
        req = _requirements_from_json(data)
        result = run(req, job_id)
    except (ElectiError, OSError, json.JSONDecodeError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(_serialize_result(result), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
