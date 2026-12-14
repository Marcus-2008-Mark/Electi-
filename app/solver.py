"""CalculiX input deck writer and runner (spec section 9)."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from app import config
from app.models import DataError, Material, Mesh, Requirements, SolverError

LOG = logging.getLogger(__name__)

_OUTPUT_SUFFIXES = (".frd", ".dat", ".sta", ".cvg", ".12d")


def _chunked(values: list[int], width: int = 16) -> list[str]:
    return [
        ", ".join(str(n) for n in values[i : i + width])
        for i in range(0, len(values), width)
    ]


def _deck_lines(mesh: Mesh, mat: Material, force_per_node: float) -> list[str]:
    lines = ["*HEADING", "Electi linear static case", "*NODE, NSET=NALL"]
    for tag in sorted(mesh.nodes):
        x, y, z = mesh.nodes[tag]
        lines.append(f"{tag}, {x:.9e}, {y:.9e}, {z:.9e}")
    lines.append("*ELEMENT, TYPE=C3D10, ELSET=EALL")
    for index, element in enumerate(mesh.elements, start=1):
        lines.append(f"{index}, " + ", ".join(str(n) for n in element))
    lines.append("*NSET, NSET=FIXED")
    lines.extend(_chunked(sorted(mesh.node_sets["fixed"])))
    lines.append("*NSET, NSET=LOAD")
    lines.extend(_chunked(sorted(mesh.node_sets["load"])))
    if mat.youngs_mpa is None or mat.poisson is None:
        raise DataError(f"material {mat.id} has no sourced elastic constants")
    lines.append("*MATERIAL, NAME=M1")
    lines.append("*ELASTIC, TYPE=ISO")
    lines.append(f"{mat.youngs_mpa:.9e}, {mat.poisson:.6f}")
    lines.append("*SOLID SECTION, ELSET=EALL, MATERIAL=M1")
    lines.append("*STEP")
    lines.append("*STATIC")
    lines.append("*BOUNDARY")
    lines.append("FIXED, 1, 3, 0.0")
    lines.append("*CLOAD")
    for node in mesh.node_sets["load"]:
        lines.append(f"{node}, 3, {force_per_node:.9e}")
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


def solve(mesh: Mesh, mat: Material, req: Requirements, job: Path) -> Path:
    if not req.confirmed:
        raise SolverError("requirements are not confirmed")
    for name in ("fixed", "load"):
        if not mesh.node_sets.get(name):
            raise SolverError(f"node set {name!r} is empty")
    total = _total_load_z(req)
    force_per_node = total / len(mesh.node_sets["load"])

    job.mkdir(parents=True, exist_ok=True)
    case = f"{req.part_type}_s{str(mesh.size_mm).replace('.', 'p')}"
    _delete_old_outputs(case, job)

    inp = job / f"{case}.inp"
    inp.write_text("\n".join(_deck_lines(mesh, mat, force_per_node)) + "\n")
    LOG.info("wrote deck %s (%d nodes, %d elements)", inp, len(mesh.nodes), len(mesh.elements))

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
