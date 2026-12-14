"""Deterministic support, completeness and realism check (spec sections 7, 9).

The LLM reads the idea; this module decides in plain Python whether the
requirements are enough and physically possible. One required-field table
per part type, straight from spec section 7.
"""

from __future__ import annotations

import logging
import math

from app import config
from app.models import CheckResult, Filters, Requirements

LOG = logging.getLogger(__name__)

_COMMON_FIELDS = (
    "purpose",
    "load_values_and_directions",
    "max_temp_c",
    "environment",
    "mass_limit_kg",
    "budget_and_currency",
)

FIELD_TABLES: dict[str, tuple[str, ...]] = {
    "beam_benchmark": _COMMON_FIELDS + ("length", "width", "height"),
    "l_bracket": _COMMON_FIELDS
    + (
        "arm_lengths",
        "width",
        "thickness_range",
        "hole_count",
        "hole_diameters_and_positions",
        "mounting_face",
        "load_point",
    ),
    "lower_wishbone": _COMMON_FIELDS
    + (
        "pivot_positions",
        "ball_joint_position",
        "spring_mount_and_axis",
        "tube_size_options",
        "wheel_load_cases",
        "spring_force",
    ),
}

_WISHBONE_PIVOT_KEYS = ("pivot_front_x_mm", "pivot_front_y_mm", "pivot_rear_x_mm", "pivot_rear_y_mm")
_WISHBONE_BALL_KEYS = ("ball_joint_x_mm", "ball_joint_y_mm", "ball_joint_z_mm")
_WISHBONE_SPRING_KEYS = (
    "spring_mount_x_mm",
    "spring_mount_y_mm",
    "spring_mount_z_mm",
    "spring_axis_dx",
    "spring_axis_dy",
    "spring_axis_dz",
)


def _has(req: Requirements, *keys: str) -> bool:
    return all(req.dimensions.get(key) is not None for key in keys)


_FIELD_PREDICATES = {
    "part_type": lambda req: req.part_type is not None,
    "purpose": lambda req: bool(req.purpose and req.purpose.strip()),
    "load_values_and_directions": lambda req: bool(req.loads)
    and all(any(component != 0.0 for component in load.force_n) for load in req.loads),
    "max_temp_c": lambda req: req.max_temp_c is not None,
    "environment": lambda req: bool(req.environment and req.environment.strip()),
    "mass_limit_kg": lambda req: req.mass_limit_kg is not None,
    "budget_and_currency": lambda req: req.budget is not None
    and bool(req.currency and req.currency.strip()),
    "length": lambda req: _has(req, "length_mm"),
    "width": lambda req: _has(req, "width_mm"),
    "height": lambda req: _has(req, "height_mm"),
    "arm_lengths": lambda req: _has(req, "arm_len_v_mm", "arm_len_h_mm"),
    "thickness_range": lambda req: _has(req, "thickness_min_mm", "thickness_max_mm"),
    "hole_count": lambda req: bool(req.mounts),
    "hole_diameters_and_positions": lambda req: bool(req.mounts)
    and all(
        mount.diameter_mm is not None
        and mount.diameter_mm > 0
        and len(mount.position_mm) == 3
        and all(math.isfinite(value) for value in mount.position_mm)
        for mount in req.mounts
    ),
    "mounting_face": lambda req: bool(req.mounts)
    and all(bool(mount.restraint and mount.restraint.strip()) for mount in req.mounts),
    "load_point": lambda req: _has(req, "load_x_mm", "load_z_mm"),
    "pivot_positions": lambda req: _has(req, *_WISHBONE_PIVOT_KEYS),
    "ball_joint_position": lambda req: _has(req, *_WISHBONE_BALL_KEYS),
    "spring_mount_and_axis": lambda req: _has(req, *_WISHBONE_SPRING_KEYS),
    "tube_size_options": lambda req: any(key.startswith("tube_") for key in req.dimensions),
    "wheel_load_cases": lambda req: len(req.loads) >= 2,
    "spring_force": lambda req: _has(req, "spring_force_n"),
}


def missing_fields(req: Requirements) -> list[str]:
    missing: list[str] = []
    if req.part_type is None:
        missing.append("part_type")
    table = FIELD_TABLES.get(req.part_type) if req.part_type else None
    if table is None:
        table = _COMMON_FIELDS
    for field_name in table:
        if not _FIELD_PREDICATES[field_name](req):
            missing.append(field_name)
    return missing


def _force_magnitude(load) -> float:
    return math.sqrt(sum(component**2 for component in load.force_n))


def check(req: Requirements) -> list[CheckResult]:
    results: list[CheckResult] = []
    missing = missing_fields(req)
    if missing:
        results.append(
            CheckResult(
                name="fields_complete",
                status="fail",
                message="missing required fields: " + ", ".join(missing),
            )
        )
    else:
        results.append(
            CheckResult(name="fields_complete", status="pass", message="all required fields present")
        )

    if req.part_type in config.SUPPORTED_PART_TYPES:
        results.append(
            CheckResult(
                name="part_type_supported",
                status="pass",
                message=f"part type {req.part_type} is supported by the prototype",
            )
        )
    else:
        results.append(
            CheckResult(
                name="part_type_supported",
                status="fail",
                message=(
                    f"part type {req.part_type!r} is not supported yet; "
                    f"supported: {config.SUPPORTED_PART_TYPES}"
                ),
            )
        )

    bad_dims = sorted(
        key
        for key, value in req.dimensions.items()
        if value <= 0 and key not in config.WISHBONE_COORDINATE_KEYS
    )
    results.append(
        CheckResult(
            name="dimensions_positive",
            status="fail" if bad_dims else "pass",
            message=(
                f"zero or negative sizes: {', '.join(bad_dims)}"
                if bad_dims
                else "all stated dimensions are positive"
            ),
        )
    )

    t_min = req.dimensions.get("thickness_min_mm")
    t_max = req.dimensions.get("thickness_max_mm")
    if t_min is not None and t_max is not None and t_min >= t_max:
        results.append(
            CheckResult(
                name="thickness_range_ordered",
                status="fail",
                message=f"allowed thickness range min {t_min:g} mm is not below max {t_max:g} mm",
                value=t_min,
                limit=t_max,
            )
        )
    else:
        results.append(
            CheckResult(
                name="thickness_range_ordered",
                status="pass",
                message="allowed thickness range ordered or not stated",
            )
        )

    zero_loads = [load.name for load in req.loads if _force_magnitude(load) == 0.0]
    results.append(
        CheckResult(
            name="loads_nonzero",
            status="fail" if zero_loads else "pass",
            message=(
                f"zero loads: {', '.join(zero_loads)}"
                if zero_loads
                else "all stated loads have non-zero magnitude"
            ),
        )
    )

    positioned = [
        mount
        for mount in req.mounts
        if len(mount.position_mm) == 3 and all(math.isfinite(v) for v in mount.position_mm)
    ]
    overlaps: list[str] = []
    for index, first in enumerate(positioned):
        for second in positioned[index + 1 :]:
            distance = math.dist(first.position_mm, second.position_mm)
            if distance <= max(first.diameter_mm, second.diameter_mm):
                overlaps.append(f"{first.name}/{second.name}")
    results.append(
        CheckResult(
            name="holes_non_overlapping",
            status="fail" if overlaps else "pass",
            message=(
                f"overlapping holes: {', '.join(overlaps)}"
                if overlaps
                else "no overlapping holes"
            ),
        )
    )

    arm_v = req.dimensions.get("arm_len_v_mm")
    width = req.dimensions.get("width_mm")
    if req.part_type == "l_bracket" and arm_v and width and positioned:
        outside = []
        for mount in positioned:
            _, y, z = mount.position_mm
            radius = mount.diameter_mm / 2
            if not radius < y < arm_v - radius or not radius < z < width - radius:
                outside.append(mount.name)
        results.append(
            CheckResult(
                name="holes_within_face",
                status="fail" if outside else "pass",
                message=(
                    f"holes outside the mounting face: {', '.join(sorted(outside))}"
                    if outside
                    else "all holes fit inside the mounting face"
                ),
            )
        )

    arm_h = req.dimensions.get("arm_len_h_mm")
    load_x = req.dimensions.get("load_x_mm")
    load_z = req.dimensions.get("load_z_mm")
    if req.part_type == "l_bracket" and load_x is not None and load_z is not None:
        on_arm = (
            load_x is not None
            and load_z is not None
            and ((arm_h is not None and 0 < load_x < arm_h) or arm_h is None)
            and ((width is not None and 0 < load_z < width) or width is None)
            and load_x > 0
            and load_z > 0
        )
        results.append(
            CheckResult(
                name="load_point_on_arm",
                status="pass" if on_arm else "fail",
                message=(
                    "load point lies within the horizontal arm bounds"
                    if on_arm
                    else f"load point ({load_x:g}, {load_z:g}) outside the horizontal arm bounds"
                ),
            )
        )

    if req.part_type == "lower_wishbone":
        results.extend(_wishbone_layout_checks(req))
    results.append(_filters_check(req.filters))
    failed = [r.name for r in results if r.status == "fail"]
    if failed:
        LOG.warning("requirements check failed: %s", ", ".join(failed))
    return results


def _wishbone_layout_checks(req: Requirements) -> list[CheckResult]:
    """Realism rows for the wishbone layout (spec sections 9, 10)."""
    dims = req.dimensions
    rows: list[CheckResult] = []
    od = dims.get("tube_od_mm")
    wall = dims.get("tube_wall_mm")
    if od is not None and wall is not None:
        ok = 0 < wall < od / 2
        rows.append(
            CheckResult(
                name="tube_wall_thinner_than_radius",
                status="pass" if ok else "fail",
                message=(
                    f"tube wall {wall:g} mm thinner than half the outer diameter {od:g} mm"
                    if ok
                    else f"tube wall {wall:g} mm is not thinner than half the outer diameter {od:g} mm"
                ),
                value=wall,
                limit=od / 2,
            )
        )
    pivot_front = (dims.get("pivot_front_x_mm"), dims.get("pivot_front_y_mm"))
    pivot_rear = (dims.get("pivot_rear_x_mm"), dims.get("pivot_rear_y_mm"))
    ball = (dims.get("ball_joint_x_mm"), dims.get("ball_joint_y_mm"), dims.get("ball_joint_z_mm"))
    mount = (dims.get("spring_mount_x_mm"), dims.get("spring_mount_y_mm"), dims.get("spring_mount_z_mm"))
    axis = (dims.get("spring_axis_dx"), dims.get("spring_axis_dy"), dims.get("spring_axis_dz"))
    if all(v is not None for v in (*pivot_front, *pivot_rear, *ball, *mount, *axis)) and od is not None:
        problems = []
        pivot_gap = math.dist(pivot_front, pivot_rear)
        if pivot_gap <= od:
            problems.append(f"pivots are {pivot_gap:.1f} mm apart, no more than one tube diameter")
        mount_gap = math.dist(mount, ball)
        if mount_gap <= od:
            problems.append(f"spring mount is {mount_gap:.1f} mm from the ball joint, no more than one tube diameter")
        if math.sqrt(sum(v * v for v in axis)) <= 1e-9:
            problems.append("spring axis direction is zero")
        rows.append(
            CheckResult(
                name="wishbone_layout",
                status="fail" if problems else "pass",
                message="; ".join(problems) if problems else "pivot, ball joint and spring mount layout is sane",
            )
        )
    return rows


def _filters_check(filters: Filters) -> CheckResult:
    problems: list[str] = []
    if filters.min_service_temp_c is not None and filters.min_service_temp_c <= -273.15:
        problems.append("min_service_temp_c below absolute zero")
    if filters.max_mass_kg is not None and filters.max_mass_kg < 0:
        problems.append("max_mass_kg is negative")
    if filters.max_mass_kg is not None and filters.max_mass_kg == 0:
        problems.append("max_mass_kg is zero, so no material can pass")
    if filters.max_price is not None and filters.max_price < 0:
        problems.append("max_price is negative")
    unknown = sorted(filters.hard - config.KNOWN_HARD_FILTERS)
    if unknown:
        problems.append(f"unknown hard filters: {', '.join(unknown)}")
    if problems:
        return CheckResult(
            name="filters_consistent",
            status="fail",
            message="contradictory filters: " + "; ".join(problems),
        )
    return CheckResult(
        name="filters_consistent",
        status="pass",
        message="filters are internally consistent",
    )
