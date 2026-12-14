"""Named parametric solids per part type (spec section 9)."""

from __future__ import annotations

import logging
from pathlib import Path

from build123d import Align, Axis, Box, Cylinder, Pos, Rot, import_step
from build123d import export_step, fillet

from app import config
from app.models import (
    DataError,
    GeometryError,
    Material,
    Mount,
    Part,
    Requirements,
    mass_kg,
)

LOG = logging.getLogger(__name__)

SUPPORTED_PART_TYPES = config.SUPPORTED_PART_TYPES


def _dimension(req: Requirements, key: str) -> float:
    value = req.dimensions.get(key)
    if value is None or value <= 0:
        raise GeometryError(f"dimension {key} missing, zero or negative")
    return value


def _beam_benchmark(req: Requirements, mat: Material, job: Path) -> Part:
    length = _dimension(req, "length_mm")
    width = _dimension(req, "width_mm")
    height = _dimension(req, "height_mm")
    solid = Box(length, width, height, align=(Align.MIN, Align.CENTER, Align.CENTER))
    if solid.volume <= 0:
        raise GeometryError("built solid has non-positive volume")

    step_path = job / "beam_benchmark.step"
    export_step(solid, str(step_path))

    reimported = import_step(str(step_path))
    if abs(reimported.volume - solid.volume) > 1e-6 * solid.volume:
        raise GeometryError("STEP re-import volume mismatch")

    faces = solid.faces()
    fixed_faces = [
        i for i, face in enumerate(faces) if abs(face.center().X - 0.0) <= 1e-6
    ]
    load_faces = [
        i for i, face in enumerate(faces) if abs(face.center().X - length) <= 1e-6
    ]
    if not fixed_faces or not load_faces:
        raise GeometryError("could not identify fixed and load faces geometrically")

    if mat.density_kg_m3 is None:
        raise DataError(f"material {mat.id} has no sourced density")
    volume_mm3 = solid.volume
    part = Part(
        id="beam",
        name="Benchmark cantilever",
        material_id=mat.id,
        step_path=step_path,
        volume_mm3=volume_mm3,
        mass_kg=mass_kg(volume_mm3, mat.density_kg_m3),
        regions={"fixed": fixed_faces, "load": load_faces},
    )
    return part


def _l_bracket_holes(req: Requirements, arm_v: float, width: float) -> list[Mount]:
    if not req.mounts:
        raise GeometryError("l_bracket requires at least one mounting hole")
    for mount in req.mounts:
        if mount.diameter_mm <= 0:
            raise GeometryError(f"hole {mount.name!r} diameter must be positive")
        _, y, z = mount.position_mm
        if not 0 < y < arm_v or not 0 < z < width:
            raise GeometryError(f"hole {mount.name!r} centre outside the mounting face")
        if y - mount.diameter_mm / 2 <= 0 or arm_v - y - mount.diameter_mm / 2 <= 0:
            raise GeometryError(f"hole {mount.name!r} breaks the arm length boundary")
        if z - mount.diameter_mm / 2 <= 0 or width - z - mount.diameter_mm / 2 <= 0:
            raise GeometryError(f"hole {mount.name!r} breaks the width boundary")
    for first in req.mounts:
        for second in req.mounts:
            if first is second:
                continue
            dy = first.position_mm[1] - second.position_mm[1]
            dz = first.position_mm[2] - second.position_mm[2]
            distance = (dy**2 + dz**2) ** 0.5
            if distance <= max(first.diameter_mm, second.diameter_mm):
                raise GeometryError(
                    f"holes {first.name!r} and {second.name!r} overlap"
                )
    return list(req.mounts)


def _l_bracket(req: Requirements, mat: Material, job: Path) -> Part:
    arm_v = _dimension(req, "arm_len_v_mm")
    arm_h = _dimension(req, "arm_len_h_mm")
    width = _dimension(req, "width_mm")
    t = _dimension(req, "thickness_mm")
    t_min = _dimension(req, "thickness_min_mm")
    t_max = _dimension(req, "thickness_max_mm")
    if t_min > t_max:
        raise GeometryError("allowed thickness range has min above max")
    if not t_min <= t <= t_max:
        raise GeometryError(f"thickness {t} mm outside allowed {t_min}-{t_max} mm")
    if t < config.MIN_WALL_MM:
        raise GeometryError(f"thickness {t} mm below minimum wall {config.MIN_WALL_MM} mm")
    load_x = _dimension(req, "load_x_mm")
    load_z = _dimension(req, "load_z_mm")
    if not t < load_x < arm_h:
        raise GeometryError("load point must lie along the horizontal arm beyond the vertical arm")
    if not 0 < load_z < width:
        raise GeometryError("load point must lie within the bracket width")

    fillet_radius = min(
        config.DEFAULT_FILLET_MM, 0.5 * (arm_v - t), 0.5 * (arm_h - t)
    )
    if fillet_radius < config.MIN_FILLET_MM:
        raise GeometryError("arms too short to fit the inner corner fillet")
    mounts = _l_bracket_holes(req, arm_v, width)

    vertical = Box(t, arm_v, width, align=(Align.MIN, Align.MIN, Align.MIN))
    horizontal = Box(arm_h, t, width, align=(Align.MIN, Align.MIN, Align.MIN))
    solid = vertical + horizontal
    inner_edges = [
        edge
        for edge in solid.edges().filter_by(Axis.Z)
        if abs(edge.center().X - t) <= 1e-6 and abs(edge.center().Y - t) <= 1e-6
    ]
    if len(inner_edges) != 1:
        raise GeometryError("could not identify the single inner corner edge")
    solid = fillet(inner_edges, radius=fillet_radius)
    for mount in mounts:
        _, y, z = mount.position_mm
        hole = Pos(t / 2, y, z) * Rot(0, 90, 0) * Cylinder(
            mount.diameter_mm / 2, t + 2 * config.HOLE_OVERSHOOT_MM
        )
        solid = solid - hole
    if solid.volume <= 0:
        raise GeometryError("built solid has non-positive volume")

    step_path = job / "l_bracket.step"
    export_step(solid, str(step_path))
    reimported = import_step(str(step_path))
    if abs(reimported.volume - solid.volume) > 1e-6 * solid.volume:
        raise GeometryError("STEP re-import volume mismatch")

    tol = 1e-6 * max(arm_h, arm_v, width)
    faces = solid.faces()
    mount_faces = [i for i, f in enumerate(faces) if abs(f.center().X) < tol]
    load_faces = [
        i
        for i, f in enumerate(faces)
        if (f.bounding_box().max.Y - f.bounding_box().min.Y) < tol
        and abs(f.center().Y - t) < tol
        and f.center().X > t + tol
    ]
    if not mount_faces or not load_faces:
        raise GeometryError("could not identify mounting and load faces geometrically")

    if mat.density_kg_m3 is None:
        raise DataError(f"material {mat.id} has no sourced density")
    volume_mm3 = solid.volume
    part = Part(
        id="l_bracket",
        name="L bracket",
        material_id=mat.id,
        step_path=step_path,
        volume_mm3=volume_mm3,
        mass_kg=mass_kg(volume_mm3, mat.density_kg_m3),
        regions={"mount": mount_faces, "load": load_faces},
    )
    LOG.info(
        "built l_bracket: volume %.1f mm3, mass %.4f kg, fillet %.1f mm, %d holes",
        volume_mm3,
        part.mass_kg,
        fillet_radius,
        len(mounts),
    )
    return part


def build(req: Requirements, mat: Material, job: Path) -> list[Part]:
    if req.part_type not in SUPPORTED_PART_TYPES:
        raise GeometryError(f"part_type {req.part_type!r} is not supported yet")
    if not req.confirmed:
        raise GeometryError("requirements are not confirmed")
    job.mkdir(parents=True, exist_ok=True)
    LOG.info("building %s in %s", req.part_type, job)
    if req.part_type == "beam_benchmark":
        return [_beam_benchmark(req, mat, job)]
    if req.part_type == "l_bracket":
        return [_l_bracket(req, mat, job)]
    raise GeometryError(f"no builder registered for {req.part_type!r}")
