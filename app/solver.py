"""CalculiX input deck writer and runner (spec sections 9, 10)."""

from __future__ import annotations

import logging
import math
import subprocess
from pathlib import Path

from app import config
from app.models import DataError, Material, Mesh, Requirements, SolverError

LOG = logging.getLogger(__name__)

_OUTPUT_SUFFIXES = (".frd", ".dat", ".sta", ".cvg", ".12d")

_WISHBONE_SETS = ("pivot_front", "pivot_rear", "spring", "load")
_DEFAULT_SETS = ("fixed", "load")


def _required_sets(req: Requirements) -> tuple[str, ...]:
    if req.part_type == "lower_wishbone":
        return _WISHBONE_SETS
    return _DEFAULT_SETS


def _spring_axis(req: Requirements) -> tuple[float, float, float]:
    components = tuple(
        req.dimensions.get(key)
        for key in ("spring_axis_dx", "spring_axis_dy", "spring_axis_dz")
    )
    if any(value is None for value in components):
        raise SolverError("spring axis direction missing")
    norm = math.sqrt(sum(value**2 for value in components))
    if norm <= 1e-9:
        raise SolverError("spring axis direction must be non-zero")
    return tuple(value / norm for value in components)  # type: ignore[return-value]


def _perpendicular_to(unit: tuple[float, float, float]) -> tuple[float, float, float]:
    ref = (1.0, 0.0, 0.0) if abs(unit[0]) < 0.9 else (0.0, 1.0, 0.0)
    cross = (
        ref[1] * unit[2] - ref[2] * unit[1],
        ref[2] * unit[0] - ref[0] * unit[2],
        ref[0] * unit[1] - ref[1] * unit[0],
    )
    norm = math.sqrt(sum(value**2 for value in cross))
    return (cross[0] / norm, cross[1] / norm, cross[2] / norm)


def _chunked(values: list[int], width: int = 16) -> list[str]:
    return [
        ", ".join(str(n) for n in values[i : i + width])
        for i in range(0, len(values), width)
    ]


def _deck_lines(
    mesh: Mesh,
    mat: Material,
    node_loads: dict[int, tuple[float, float, float]],
    req: Requirements,
) -> list[str]:
    lines = ["*HEADING", "Electi linear static case", "*NODE, NSET=NALL"]
    for tag in sorted(mesh.nodes):
        x, y, z = mesh.nodes[tag]
        lines.append(f"{tag}, {x:.9e}, {y:.9e}, {z:.9e}")
    lines.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for index, element in enumerate(mesh.elements, start=1):
        lines.append(f"{index}, " + ", ".join(str(n) for n in element))
    for name in sorted(mesh.node_sets):
        lines.append(f"*NSET, NSET={name.upper()}")
        lines.extend(_chunked(sorted(mesh.node_sets[name])))

    wishbone = req.part_type == "lower_wishbone"
    if wishbone:
        # Pivots allow rotation about their own axis: a cylindrical transform
        # pins radial (1) and axial (3) and leaves tangential (2) free. The
        # spring tab resists motion along the spring axis only (rectangular
        # transform with local x = spring axis). Spec section 10.
        unit = _spring_axis(req)
        ydir = _perpendicular_to(unit)
        for name, key_x, key_y in (
            ("PIVOT_FRONT", "pivot_front_x_mm", "pivot_front_y_mm"),
            ("PIVOT_REAR", "pivot_rear_x_mm", "pivot_rear_y_mm"),
        ):
            px = req.dimensions.get(key_x)
            py = req.dimensions.get(key_y)
            if px is None or py is None:
                raise SolverError(f"pivot position {key_x}/{key_y} missing")
            lines.append(f"*TRANSFORM, NSET={name}, TYPE=C")
            lines.append(f"{px:.9e}, {py:.9e}, 0.0, {px + 1.0:.9e}, {py:.9e}, 0.0")
        lines.append("*TRANSFORM, NSET=SPRING, TYPE=R")
        lines.append(
            f"{unit[0]:.9e}, {unit[1]:.9e}, {unit[2]:.9e}, "
            f"{ydir[0]:.9e}, {ydir[1]:.9e}, {ydir[2]:.9e}"
        )

    if mat.youngs_mpa is None or mat.poisson is None:
        raise DataError(f"material {mat.id} has no sourced elastic constants")
    lines.append("*MATERIAL, NAME=M1")
    lines.append("*ELASTIC, TYPE=ISO")
    lines.append(f"{mat.youngs_mpa:.9e}, {mat.poisson:.6f}")
    lines.append("*SOLID SECTION, ELSET=EALL, MATERIAL=M1")
    lines.append("*STEP")
    lines.append("*STATIC")
    lines.append("*BOUNDARY")
    if wishbone:
        for name in ("PIVOT_FRONT", "PIVOT_REAR"):
            lines.append(f"{name}, 1, 1, 0.0")  # radial
            lines.append(f"{name}, 3, 3, 0.0")  # axial; tangential stays free
        lines.append("SPRING, 1, 1, 0.0")  # along the spring axis only
    else:
        lines.append("FIXED, 1, 3, 0.0")
    lines.append("*CLOAD")
    for node in sorted(node_loads):
        fx, fy, fz = node_loads[node]
        for component, value in ((1, fx), (2, fy), (3, fz)):
            if value != 0.0:
                lines.append(f"{node}, {component}, {value:.9e}")
    lines.append("*NODE FILE")
    lines.append("U")
    lines.append("*NODE FILE")
    lines.append("S")
    lines.append("*END STEP")
    return lines


def _total_load_z(req: Requirements) -> float:
    total = sum(load.force_n[2] for load in req.loads if load.at == "load")
    if total == 0:
        raise SolverError("no net -Z load applied at the load face")
    return total


def _delete_old_outputs(case: str, job: Path) -> None:
    for suffix in _OUTPUT_SUFFIXES:
        stale = job / f"{case}{suffix}"
        if stale.exists():
            stale.unlink()


def solve(
    mesh: Mesh,
    mat: Material,
    req: Requirements,
    job: Path,
    node_loads: dict[int, tuple[float, float, float]] | None = None,
    case_label: str | None = None,
) -> Path:
    if not req.confirmed:
        raise SolverError("requirements are not confirmed")
    for name in _required_sets(req):
        if not mesh.node_sets.get(name):
            raise SolverError(f"node set {name!r} is empty")
    if node_loads is None:
        # equal force per node is acceptable only for the deflection benchmark
        total = _total_load_z(req)
        count = len(mesh.node_sets["load"])
        node_loads = {node: (0.0, 0.0, total / count) for node in mesh.node_sets["load"]}
    if not node_loads:
        raise SolverError("no loads to apply")

    job.mkdir(parents=True, exist_ok=True)
    case = case_label or f"{req.part_type}_s{str(mesh.size_mm).replace('.', 'p')}"
    _delete_old_outputs(case, job)

    inp = job / f"{case}.inp"
    inp.write_text("\n".join(_deck_lines(mesh, mat, node_loads, req)) + "\n")
    LOG.info(
        "wrote deck %s (%d nodes, %d elements, %d loaded nodes)",
        inp,
        len(mesh.nodes),
        len(mesh.elements),
        len(node_loads),
    )

    command = [str(config.CCX_PATH), case]
    try:
        proc = subprocess.run(
            command,
            cwd=job,
            capture_output=True,
            text=True,
            timeout=config.SOLVER_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired as exc:
        raise SolverError(f"ccx timed out after {config.SOLVER_TIMEOUT_S}s") from exc

    output = proc.stdout + proc.stderr
    if proc.returncode != 0:
        LOG.error("ccx failed rc=%d: %s", proc.returncode, output[-2000:])
    if "*ERROR" in output:
        raise SolverError(f"ccx reported *ERROR: {output[-2000:]}")

    frd = job / f"{case}.frd"
    if not frd.exists() or frd.stat().st_size == 0:
        raise SolverError("ccx produced no .frd results")
    LOG.info("solver done: %s (%d bytes)", frd, frd.stat().st_size)
    return frd
