"""Beam benchmark: solver chain accuracy gates (spec section 10).

Cantilever 200 x 20 x 10 mm along X, 100 N in -Z at the free end,
E = 200000 MPa, Poisson 0.3, fixed at x = 0. Expected tip deflection
0.800 mm (within 2 %), bending stress magnitude 30.0 MPa at x = 100 mm
surface fibre (within 3 %). The stress at the clamped end is not tested.
"""

import math
from dataclasses import replace
from pathlib import Path

import pytest

from app import config
from app.geometry import build
from app.mesher import mesh
from app.models import (
    CheckResult,
    Load,
    Material,
    Requirements,
    Source,
)
from app.results import evaluate, read_frd, von_mises
from app.solver import solve

EXPECTED_TIP_MM = 0.800
EXPECTED_MID_MPA = 30.0
DEFLECTION_TOL = 0.02
STRESS_TOL = 0.03
MIDSPAN_MM = 100.0
MIDSPAN_WINDOW_MM = 2.0
TOP_BAND_MM = 0.5


def benchmark_requirements() -> Requirements:
    return Requirements(
        part_type="beam_benchmark",
        purpose="solver chain benchmark",
        loads=[Load(name="tip_load", force_n=(0.0, 0.0, -100.0), at="load")],
        dimensions={
            "length_mm": 200.0,
            "width_mm": 20.0,
            "height_mm": 10.0,
        },
        max_temp_c=25.0,
        mass_limit_kg=1.0,
        budget=0.0,
        currency="USD",
        environment="laboratory",
        confirmed=True,
    )


def benchmark_material() -> Material:
    return Material(
        id="benchmark_steel",
        name="Benchmark steel (test input)",
        density_kg_m3=7850.0,
        youngs_mpa=200000.0,
        poisson=0.3,
        yield_mpa=250.0,
        max_temp_c=400.0,
        price_per_kg=0.0,
        currency="USD",
        availability="test",
        tags=["steel", "test"],
        sources=[
            Source(
                title="Electi build specification v2.0, section 10",
                reference="benchmark test inputs",
                checked_on="2026-12-12",
            )
        ],
    )


def _midspan_surface_stress(data, nodes: dict, frd_path: Path) -> float:
    xs = [xyz[0] for xyz in nodes.values()]
    zs = [xyz[2] for xyz in nodes.values()]
    x_min, x_max = min(xs), max(xs)
    window_lo = x_min + MIDSPAN_MM - MIDSPAN_WINDOW_MM
    window_hi = x_max if x_min + MIDSPAN_MM > x_max else x_min + MIDSPAN_MM + MIDSPAN_WINDOW_MM
    z_band = max(zs) - TOP_BAND_MM
    selected = [
        von_mises(data.stress_mpa[tag])
        for tag, (x, _, z) in nodes.items()
        if tag in data.stress_mpa
        and window_lo <= x <= window_hi
        and z >= z_band
    ]
    assert selected, f"no nodes in midspan window for {frd_path.name}"
    return max(selected)


def test_beam_benchmark(tmp_path: Path):
    req = benchmark_requirements()
    mat = benchmark_material()

    parts = build(req, mat, tmp_path)
    assert len(parts) == 1
    part = parts[0]
    assert part.volume_mm3 == pytest.approx(200 * 20 * 10)
    assert part.mass_kg == pytest.approx(0.314, rel=1e-6)

    frd_paths = []
    per_size: list[tuple[float, float]] = []
    for size in config.MESH_SIZES_MM:
        m = mesh(part, size)
        assert m.elements, f"no elements at size {size}"
        assert m.node_sets["fixed"] and m.node_sets["load"]
        frd = solve(m, mat, req, tmp_path)
        frd_paths.append(frd)
        data = read_frd(frd)
        tip = max(abs(u[2]) for u in data.disp_mm.values())
        mid = _midspan_surface_stress(data, m.nodes, frd)
        per_size.append((tip, mid))
        assert tip == pytest.approx(EXPECTED_TIP_MM, rel=DEFLECTION_TOL), (
            f"tip deflection {tip:.4f} mm at size {size}"
        )
        assert mid == pytest.approx(EXPECTED_MID_MPA, rel=STRESS_TOL), (
            f"midspan stress {mid:.3f} MPa at size {size}"
        )

    result = evaluate(
        frd_paths,
        mat,
        [CheckResult(name="geometry_valid", status="pass", message="benchmark")],
    )
    assert result.converged, result.reasons
    assert result.verdict == "pass_preliminary", result.reasons
    assert result.max_disp_mm == pytest.approx(EXPECTED_TIP_MM, rel=DEFLECTION_TOL)
    assert result.max_vm_mpa > EXPECTED_MID_MPA
    assert result.safety_factor == pytest.approx(
        mat.yield_mpa / result.max_vm_mpa, rel=1e-9
    )


def test_verdict_fail_when_overloaded(tmp_path: Path):
    req = benchmark_requirements()
    mat = benchmark_material()
    weak = replace(
        mat,
        id="weak_plastic",
        name="Weak plastic (test input)",
        yield_mpa=30.0,
    )
    parts = build(req, weak, tmp_path)
    m = mesh(parts[0], config.MESH_SIZES_MM[0])
    frd = solve(m, weak, req, tmp_path)
    result = evaluate([frd, frd], weak, [])
    assert result.verdict == "fail"
    assert result.safety_factor is not None and result.safety_factor < 1.0
    assert math.isfinite(result.max_vm_mpa)
