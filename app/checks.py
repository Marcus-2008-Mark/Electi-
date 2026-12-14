"""Geometry and manufacturing checks before simulation (spec section 9).

Every limit lives in config.py. Each check returns a CheckResult so the
report can show passing and failing outcomes side by side.
"""

from __future__ import annotations

import logging
import math
from itertools import combinations

from build123d import ShapeList, import_step

from app import config
from app.models import CheckResult, Requirements

LOG = logging.getLogger(__name__)


def _thickness_out_of_range(req: Requirements) -> CheckResult | None:
    thickness = req.dimensions.get("thickness_mm")
    t_min = req.dimensions.get("thickness_min_mm")
    t_max = req.dimensions.get("thickness_max_mm")
    if thickness is None and t_min is None and t_max is None:
        return None  # part type has no plate thickness (e.g. tubular wishbone)
    if thickness is None or t_min is None or t_max is None:
        return CheckResult(
            name="thickness_range",
            status="fail",
            message="thickness or allowed thickness range missing from requirements",
        )
    if t_min > t_max:
        return CheckResult(
            name="thickness_range",
            status="fail",
            message=f"allowed thickness range {t_min}-{t_max} mm has min above max",
            value=t_min,
            limit=t_max,
        )
    if not t_min <= thickness <= t_max:
        return CheckResult(
            name="thickness_range",
            status="fail",
            message=f"thickness {thickness:g} mm outside allowed {t_min:g}-{t_max:g} mm",
            value=thickness,
            limit=t_max,
        )
    return CheckResult(
        name="thickness_range",
        status="pass",
        message=f"thickness {thickness:g} mm within allowed {t_min:g}-{t_max:g} mm",
        value=thickness,
        limit=t_max,
    )


def _mass_check(parts: list, req: Requirements) -> CheckResult:
    total = sum(part.mass_kg for part in parts)
    if req.mass_limit_kg is None:
        return CheckResult(
            name="mass",
            status="pass",
            message=f"total mass {total:.4f} kg; no mass limit set",
            value=total,
        )
    if total > req.mass_limit_kg:
        return CheckResult(
            name="mass",
            status="fail",
            message=f"total mass {total:.4f} kg exceeds limit {req.mass_limit_kg:.4f} kg",
            value=total,
            limit=req.mass_limit_kg,
        )
    return CheckResult(
        name="mass",
        status="pass",
        message=f"total mass {total:.4f} kg within limit {req.mass_limit_kg:.4f} kg",
        value=total,
        limit=req.mass_limit_kg,
    )


def _centre_of_gravity(parts: list) -> CheckResult:
    centres = []
    for part in parts:
        solid = import_step(str(part.step_path))
        centre = solid.center()
        centres.append(f"{part.id}: ({centre.X:.1f}, {centre.Y:.1f}, {centre.Z:.1f}) mm")
    return CheckResult(
        name="centre_of_gravity",
        status="pass",
        message="centre of gravity " + "; ".join(centres),
    )


def _interference(parts: list) -> CheckResult:
    if len(parts) < 2:
        return CheckResult(
            name="interference",
            status="pass",
            message=f"{len(parts)} fused part(s); no separate parts to interfere",
        )
    overlaps: list[str] = []
    for first, second in combinations(parts, 2):
        solid_a = import_step(str(first.step_path))
        solid_b = import_step(str(second.step_path))
        overlap = solid_a.intersect(solid_b)
        shapes = list(overlap) if isinstance(overlap, ShapeList) else [overlap]
        volume = sum(shape.volume for shape in shapes if shape is not None)
        if volume > config.INTERSECTION_TOL_MM3:
            overlaps.append(f"{first.id}/{second.id}: {volume:.3f} mm3")
    if overlaps:
        return CheckResult(
            name="interference",
            status="fail",
            message="parts interfere: " + "; ".join(overlaps),
        )
    return CheckResult(
        name="interference",
        status="pass",
        message="no interference between separate parts",
    )


def _drill_sizes(req: Requirements) -> CheckResult | None:
    if not req.mounts:
        return None
    non_standard = [
        mount.name
        for mount in req.mounts
        if mount.diameter_mm not in config.STANDARD_DRILL_DIA_MM
    ]
    if non_standard:
        return CheckResult(
            name="drill_size",
            status="fail",
            message=(
                f"non-standard drill diameters for {', '.join(non_standard)}; "
                f"standard: {config.STANDARD_DRILL_DIA_MM}"
            ),
        )
    return CheckResult(
        name="drill_size",
        status="pass",
        message="all hole diameters are standard drill sizes",
    )


def _hole_face_bounds(req: Requirements) -> tuple[float, float, float, float] | None:
    arm_v = req.dimensions.get("arm_len_v_mm")
    width = req.dimensions.get("width_mm")
    if arm_v is None or width is None:
        return None
    return 0.0, arm_v, 0.0, width


def _hole_edge_distance(req: Requirements) -> CheckResult | None:
    bounds = _hole_face_bounds(req)
    if bounds is None or not req.mounts:
        return None
    y_min, y_max, z_min, z_max = bounds
    for mount in req.mounts:
        _, y, z = mount.position_mm
        edge_gap = min(y - y_min, y_max - y, z - z_min, z_max - z) - mount.diameter_mm / 2
        if edge_gap < config.MIN_HOLE_EDGE_MM:
            return CheckResult(
                name="hole_edge_distance",
                status="fail",
                message=(
                    f"hole {mount.name!r} edge gap {edge_gap:.2f} mm below minimum "
                    f"{config.MIN_HOLE_EDGE_MM} mm"
                ),
                value=round(edge_gap, 3),
                limit=config.MIN_HOLE_EDGE_MM,
            )
    return CheckResult(
        name="hole_edge_distance",
        status="pass",
        message=f"all holes keep at least {config.MIN_HOLE_EDGE_MM} mm edge distance",
    )


def _tool_clearance(req: Requirements) -> CheckResult | None:
    if len(req.mounts) < 2:
        return None
    for first, second in combinations(req.mounts, 2):
        dy = first.position_mm[1] - second.position_mm[1]
        dz = first.position_mm[2] - second.position_mm[2]
        gap = (dy**2 + dz**2) ** 0.5 - (first.diameter_mm + second.diameter_mm) / 2
        if gap <= 0:
            return CheckResult(
                name="tool_clearance",
                status="fail",
                message=f"holes {first.name!r} and {second.name!r} overlap",
                value=round(gap, 3),
                limit=0.0,
            )
        if gap < config.MIN_TOOL_CLEARANCE_MM:
            return CheckResult(
                name="tool_clearance",
                status="fail",
                message=(
                    f"holes {first.name!r} and {second.name!r} leave {gap:.2f} mm "
                    f"clearance, below minimum {config.MIN_TOOL_CLEARANCE_MM} mm"
                ),
                value=round(gap, 3),
                limit=config.MIN_TOOL_CLEARANCE_MM,
            )
    return CheckResult(
        name="tool_clearance",
        status="pass",
        message=f"all hole pairs keep at least {config.MIN_TOOL_CLEARANCE_MM} mm clearance",
    )


def _minimum_wall(parts: list, req: Requirements) -> CheckResult | None:
    thickness = req.dimensions.get("thickness_mm")
    if thickness is None:
        thickness = req.dimensions.get("tube_wall_mm")  # wishbone wall acts as the wall
    if thickness is None:
        return None  # part type has no plate or wall size to check
    label = f"thickness {thickness:g} mm"
    if thickness is None or thickness < config.MIN_WALL_MM:
        return CheckResult(
            name="minimum_wall",
            status="fail",
            message=f"{label} below minimum wall {config.MIN_WALL_MM} mm",
            value=thickness,
            limit=config.MIN_WALL_MM,
        )
    return CheckResult(
        name="minimum_wall",
        status="pass",
        message=f"{label} meets minimum wall {config.MIN_WALL_MM} mm",
        value=thickness,
        limit=config.MIN_WALL_MM,
    )


def run(parts: list, req: Requirements) -> list[CheckResult]:
    LOG.info("running geometry and manufacturing checks on %d part(s)", len(parts))
    results: list[CheckResult] = []
    thickness_range = _thickness_out_of_range(req)
    if thickness_range is not None:
        results.append(thickness_range)
    results.append(_mass_check(parts, req))
    results.append(_centre_of_gravity(parts))
    results.append(_interference(parts))
    minimum_wall = _minimum_wall(parts, req)
    if minimum_wall is not None:
        results.append(minimum_wall)
    for optional in (
        _drill_sizes(req),
        _hole_edge_distance(req),
        _tool_clearance(req),
        _spring_capacity(req),
    ):
        if optional is not None:
            results.append(optional)
    failed = [r.name for r in results if r.status == "fail"]
    if failed:
        LOG.warning("checks failed: %s", ", ".join(failed))
    return results


def _cross(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _spring_capacity(req: Requirements) -> CheckResult | None:
    """Compare the static spring force implied by each wheel load case with
    the stated spring capacity (spec: wishbone inputs include spring force)."""
    if req.part_type != "lower_wishbone" or not req.loads:
        return None
    keys = (
        "pivot_front_x_mm", "pivot_front_y_mm", "pivot_rear_x_mm", "pivot_rear_y_mm",
        "ball_joint_x_mm", "ball_joint_y_mm", "ball_joint_z_mm",
        "spring_mount_x_mm", "spring_mount_y_mm", "spring_mount_z_mm",
        "spring_axis_dx", "spring_axis_dy", "spring_axis_dz", "spring_force_n",
    )
    dims = req.dimensions
    if any(dims.get(key) is None for key in keys):
        return None
    pivot_front = (dims["pivot_front_x_mm"], dims["pivot_front_y_mm"], 0.0)
    pivot_rear = (dims["pivot_rear_x_mm"], dims["pivot_rear_y_mm"], 0.0)
    ball = (dims["ball_joint_x_mm"], dims["ball_joint_y_mm"], dims["ball_joint_z_mm"])
    mount = (dims["spring_mount_x_mm"], dims["spring_mount_y_mm"], dims["spring_mount_z_mm"])
    axis_norm = math.sqrt(
        dims["spring_axis_dx"] ** 2 + dims["spring_axis_dy"] ** 2 + dims["spring_axis_dz"] ** 2
    )
    if axis_norm <= 1e-9:
        return None
    unit = (dims["spring_axis_dx"] / axis_norm, dims["spring_axis_dy"] / axis_norm, dims["spring_axis_dz"] / axis_norm)
    line = tuple(pivot_rear[i] - pivot_front[i] for i in range(3))
    line_len = math.sqrt(_dot(line, line))
    if line_len <= 1e-9:
        return None
    pivot_dir = tuple(value / line_len for value in line)
    r_ball = tuple(ball[i] - pivot_front[i] for i in range(3))
    r_spring = tuple(mount[i] - pivot_front[i] for i in range(3))
    lever = _dot(_cross(r_spring, unit), pivot_dir)
    if abs(lever) < 1e-9:
        return CheckResult(
            name="spring_capacity",
            status="warning",
            message="spring axis cannot react moments about the pivot line; capacity check skipped",
        )
    worst = 0.0
    for load in req.loads:
        moment = _dot(_cross(r_ball, load.force_n), pivot_dir)
        worst = max(worst, abs(moment / lever))
    capacity = dims["spring_force_n"]
    if worst > capacity:
        return CheckResult(
            name="spring_capacity",
            status="warning",
            message=(
                f"static spring force {worst:.0f} N exceeds the stated capacity "
                f"{capacity:g} N under the stated load cases"
            ),
            value=round(worst, 1),
            limit=capacity,
        )
    return CheckResult(
        name="spring_capacity",
        status="pass",
        message=(
            f"worst static spring force {worst:.0f} N within the stated capacity "
            f"{capacity:g} N"
        ),
        value=round(worst, 1),
        limit=capacity,
    )
