"""Named parametric solids per part type (spec section 9)."""

from __future__ import annotations

import logging
import math
from pathlib import Path

from build123d import Align, Axis, Box, Cylinder, Plane, Pos, Rot, Vector, import_step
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


def _coordinate(req: Requirements, key: str) -> float:
    """Positions may be zero or negative; only missing/non-finite is invalid."""
    value = req.dimensions.get(key)
    if value is None or not math.isfinite(value):
        raise GeometryError(f"coordinate {key} missing or not finite")
    return value


def _tube_between(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    r_out: float,
    r_in: float | None,
):
    """Annular (or solid when r_in is None) tube between two points.

    The caps are flat discs perpendicular to the a-b axis, which makes the
    spring tab end face normal align exactly with a chosen direction when
    the tab is built along it.
    """
    delta = Vector(b[0] - a[0], b[1] - a[1], b[2] - a[2])
    length = delta.length
    if length <= 1e-9:
        raise GeometryError("tube endpoints coincide")
    mid = Vector((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2)
    align = (Align.CENTER, Align.CENTER, Align.CENTER)
    outer = Plane(origin=mid, z_dir=delta) * Cylinder(r_out, length, align=align)
    if r_in is None:
        return outer
    if r_in <= 0:
        raise GeometryError("tube inner radius must be positive")
    inner = Plane(origin=mid, z_dir=delta) * Cylinder(
        r_in, length * 1.05, align=align
    )
    return outer - inner


def _leg_with_solid_root(
    pivot: tuple[float, float, float],
    boss_bottom: tuple[float, float, float],
    r_out: float,
    r_in: float,
):
    """Leg tube that turns into a solid rod over its last WISHBONE_LEG_SOLID_ROOT_MM.

    A hollow tube wall piercing the sleeve wall makes a shell-through-shell
    junction whose fuse seams mesh into slivers; a solid rod entering the
    sleeve bore crosses the sleeve wall only once and stays meshable.
    """
    delta = tuple(boss_bottom[i] - pivot[i] for i in range(3))
    length = math.sqrt(sum(component**2 for component in delta))
    if length <= config.WISHBONE_LEG_SOLID_ROOT_MM + 1.0:
        raise GeometryError("leg too short for a solid root section")
    split = tuple(
        pivot[i] + delta[i] * (length - config.WISHBONE_LEG_SOLID_ROOT_MM) / length
        for i in range(3)
    )
    return (
        _tube_between(boss_bottom, split, r_out, r_in)
        + _tube_between(split, pivot, r_out, None)
    )


def _fuse_all(shapes):
    fused = shapes[0]
    for shape in shapes[1:]:
        fused = fused + shape
    if len(fused.solids()) != 1:
        raise GeometryError("wishbone parts do not fuse into one solid")
    return fused


def _wishbone(req: Requirements, mat: Material, job: Path) -> Part:
    """Tubes, pivot sleeves, ball joint boss and spring tab fused into one
    solid for analysis (spec section 9).

    Frame (mm, Z-up): pivot axes run along X at (pivot_x, pivot_y, 0); the
    ball joint boss rises to ball_joint_z; the spring tab end disc sits at
    the spring mount with its normal along the spring axis.
    """
    pivot_front = (
        _coordinate(req, "pivot_front_x_mm"),
        _coordinate(req, "pivot_front_y_mm"),
        0.0,
    )
    pivot_rear = (
        _coordinate(req, "pivot_rear_x_mm"),
        _coordinate(req, "pivot_rear_y_mm"),
        0.0,
    )
    ball_joint = (
        _coordinate(req, "ball_joint_x_mm"),
        _coordinate(req, "ball_joint_y_mm"),
        _dimension(req, "ball_joint_z_mm"),
    )
    spring_mount = (
        _coordinate(req, "spring_mount_x_mm"),
        _coordinate(req, "spring_mount_y_mm"),
        _coordinate(req, "spring_mount_z_mm"),
    )
    axis_components = tuple(
        _coordinate(req, key)
        for key in ("spring_axis_dx", "spring_axis_dy", "spring_axis_dz")
    )
    axis_norm = math.sqrt(sum(component**2 for component in axis_components))
    if axis_norm <= 1e-9:
        raise GeometryError("spring axis direction must be non-zero")
    spring_axis = tuple(component / axis_norm for component in axis_components)

    od = _dimension(req, "tube_od_mm")
    wall = _dimension(req, "tube_wall_mm")
    if wall >= od / 2:
        raise GeometryError("tube wall must be thinner than half the outer diameter")
    r_out = od / 2
    r_in = od / 2 - wall
    sleeve_len = config.WISHBONE_SLEEVE_LEN_MM

    if math.dist(pivot_front, pivot_rear) <= od:
        raise GeometryError("pivot positions are too close; sleeves would merge")
    if math.dist(spring_mount, ball_joint) <= od:
        raise GeometryError("spring mount coincides with the ball joint")

    boss_h = od
    boss_bottom = (ball_joint[0], ball_joint[1], ball_joint[2] - boss_h / 2)
    boss = _tube_between(
        (ball_joint[0], ball_joint[1], ball_joint[2] - boss_h),
        (ball_joint[0], ball_joint[1], ball_joint[2]),
        r_out,
        None,
    )
    sleeve_front = _tube_between(
        (pivot_front[0] - sleeve_len / 2, pivot_front[1], 0.0),
        (pivot_front[0] + sleeve_len / 2, pivot_front[1], 0.0),
        r_out,
        r_in,
    )
    sleeve_rear = _tube_between(
        (pivot_rear[0] - sleeve_len / 2, pivot_rear[1], 0.0),
        (pivot_rear[0] + sleeve_len / 2, pivot_rear[1], 0.0),
        r_out,
        r_in,
    )
    leg_front = _leg_with_solid_root(pivot_front, boss_bottom, r_out, r_in)
    leg_rear = _leg_with_solid_root(pivot_rear, boss_bottom, r_out, r_in)
    tab_end = spring_mount
    tab_root = tuple(
        spring_mount[i] - spring_axis[i] * config.WISHBONE_TAB_REACH_MM
        for i in range(3)
    )
    tab = _tube_between(tab_end, tab_root, r_out, None)

    solid = _fuse_all([boss, sleeve_front, sleeve_rear, leg_front, leg_rear, tab])
    solid = solid.clean()
    if solid.volume <= 0:
        raise GeometryError("built solid has non-positive volume")

    step_path = job / "lower_wishbone.step"
    export_step(solid, str(step_path))
    reimported = import_step(str(step_path))
    if abs(reimported.volume - solid.volume) > 1e-6 * solid.volume:
        raise GeometryError("STEP re-import volume mismatch")

    tol = 1e-6 * max(
        od,
        abs(ball_joint[0] - pivot_front[0]) + 1.0,
        abs(ball_joint[1] - pivot_front[1]) + 1.0,
        ball_joint[2] + 1.0,
    )
    faces = solid.faces()
    load_faces = [
        i
        for i, f in enumerate(faces)
        if abs(f.center().X - ball_joint[0]) < tol
        and abs(f.center().Y - ball_joint[1]) < tol
        and abs(f.center().Z - ball_joint[2]) < tol
    ]
    spring_faces = [
        i
        for i, f in enumerate(faces)
        if abs(f.center().X - spring_mount[0]) < tol
        and abs(f.center().Y - spring_mount[1]) < tol
        and abs(f.center().Z - spring_mount[2]) < tol
    ]

    def _pivot_faces(pivot: tuple[float, float, float]) -> list[int]:
        return [
            i
            for i, f in enumerate(faces)
            if abs(f.center().Y - pivot[1]) < tol
            and abs(f.center().Z - 0.0) < tol
            and abs(f.center().X - pivot[0]) < sleeve_len / 2 + tol
        ]

    pivot_front_faces = _pivot_faces(pivot_front)
    pivot_rear_faces = _pivot_faces(pivot_rear)
    if not (load_faces and spring_faces and pivot_front_faces and pivot_rear_faces):
        raise GeometryError(
            "could not identify pivot, ball joint or spring faces geometrically"
        )

    if mat.density_kg_m3 is None:
        raise DataError(f"material {mat.id} has no sourced density")
    volume_mm3 = solid.volume
    part = Part(
        id="lower_wishbone",
        name="Lower wishbone",
        material_id=mat.id,
        step_path=step_path,
        volume_mm3=volume_mm3,
        mass_kg=mass_kg(volume_mm3, mat.density_kg_m3),
        regions={
            "pivot_front": pivot_front_faces,
            "pivot_rear": pivot_rear_faces,
            "spring": spring_faces,
            "load": load_faces,
        },
    )
    LOG.info(
        "built lower_wishbone: volume %.1f mm3, mass %.4f kg, tube od %.1f mm wall %.1f mm",
        volume_mm3,
        part.mass_kg,
        od,
        wall,
    )
    return part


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
    if req.part_type == "lower_wishbone":
        return [_wishbone(req, mat, job)]
    raise GeometryError(f"no builder registered for {req.part_type!r}")
