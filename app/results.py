"""Parse .frd results and give the verdict (spec sections 9, 10)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

from app import config
from app.models import (
    CheckResult,
    DataError,
    Material,
    SimResult,
    Verdict,
)

LOG = logging.getLogger(__name__)

_DISP_COMPONENTS = 3
_STRESS_COMPONENTS = 6


@dataclass(frozen=True)
class FrdData:
    disp_mm: dict[int, tuple[float, float, float]]
    stress_mpa: dict[int, tuple[float, float, float, float, float, float]]

    def max_displacement_mm(self) -> float:
        return max(
            math.sqrt(u[0] ** 2 + u[1] ** 2 + u[2] ** 2) for u in self.disp_mm.values()
        )

    def max_von_mises_mpa(self) -> float:
        return max(von_mises(s) for s in self.stress_mpa.values())


def von_mises(s: tuple[float, ...]) -> float:
    sxx, syy, szz, sxy, syz, szx = s
    return math.sqrt(
        0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
        + 3.0 * (sxy**2 + syz**2 + szx**2)
    )


def _parse_frd(path: Path) -> FrdData:
    disp: dict[int, tuple[float, float, float]] = {}
    stress: dict[int, tuple[float, ...]] = {}
    block: str | None = None
    for raw in path.read_text().splitlines():
        line = raw.rstrip("\n")
        if line.startswith(" -4"):
            name = line[5:13].strip().upper()
            block = name if name in ("DISP", "STRESS") else None
            continue
        if line.startswith(" -3"):
            block = None
            continue
        if block is None or not line.startswith(" -1"):
            continue
        node = int(line[3:13])
        width = _DISP_COMPONENTS if block == "DISP" else _STRESS_COMPONENTS
        values = []
        for i in range(width):
            chunk = line[13 + 12 * i : 25 + 12 * i].strip()
            values.append(float(chunk) if chunk else 0.0)
        if block == "DISP":
            disp[node] = (values[0], values[1], values[2])
        else:
            stress[node] = tuple(values)
    if not disp or not stress:
        raise ValueError(f"no DISP/STRESS tables parsed from {path}")
    return FrdData(disp_mm=disp, stress_mpa=stress)


def read_frd(path: Path) -> FrdData:
    try:
        return _parse_frd(path)
    except (ValueError, IndexError, UnicodeDecodeError) as exc:
        raise DataError(f"unreadable frd file {path}: {exc}") from exc


def _relative_change(previous: float, current: float) -> float:
    scale = max(abs(previous), abs(current), 1e-12)
    return abs(current - previous) / scale


def evaluate(
    frd_paths: list[Path] | dict[str, list[Path]],
    mat: Material,
    checks: list[CheckResult],
) -> SimResult:
    if isinstance(frd_paths, dict):
        cases = {str(key): list(value) for key, value in frd_paths.items()}
    else:
        cases = {"": list(frd_paths)}
    cases = {name: paths for name, paths in cases.items() if paths}
    if not cases:
        raise DataError("no frd files to evaluate")

    reasons: list[str] = []
    converged = True
    finals: dict[str, tuple[FrdData, Path]] = {}
    for name in sorted(cases):
        paths = cases[name]
        results = [read_frd(path) for path in paths]
        disps = [r.max_displacement_mm() for r in results]
        stresses = [r.max_von_mises_mpa() for r in results]
        LOG.info(
            "case %s per-size max disp %s mm, max von Mises %s MPa",
            name or "single",
            [f"{d:.4f}" for d in disps],
            [f"{s:.3f}" for s in stresses],
        )
        label = f"{name}: " if name else ""
        if len(results) < 2:
            converged = False
            reasons.append(f"{label}fewer than two mesh sizes were solved")
        else:
            disp_change = _relative_change(disps[-2], disps[-1])
            stress_change = _relative_change(stresses[-2], stresses[-1])
            case_converged = (
                disp_change < config.CONVERGENCE_TOL
                and stress_change < config.CONVERGENCE_TOL
            )
            converged = converged and case_converged
            if not case_converged:
                reasons.append(
                    f"{label}not converged: disp changed {disp_change:.3f}, "
                    f"stress changed {stress_change:.3f}"
                )
        finals[name] = (results[-1], paths[-1])

    max_disp = max(frd.max_displacement_mm() for frd, _ in finals.values())
    max_vm = max(frd.max_von_mises_mpa() for frd, _ in finals.values())
    worst_name, (_, final_path) = max(
        finals.items(), key=lambda item: item[1][0].max_von_mises_mpa()
    )
    if len(finals) > 1:
        reasons.insert(0, f"worst of {len(finals)} load cases: {worst_name}")

    safety_factor: float | None = None

    if mat.yield_mpa is None or max_vm is None or max_vm <= 0:
        reasons.append("yield strength missing or stress undefined; cannot judge")
    else:
        safety_factor = mat.yield_mpa / max_vm

    failed_checks = [c.name for c in checks if c.status == "fail"]
    if failed_checks:
        reasons.append("failed checks: " + ", ".join(failed_checks))
    if safety_factor is not None and safety_factor < config.SAFETY_FACTOR:
        reasons.append(
            f"safety factor {safety_factor:.2f} below the required "
            f"{config.SAFETY_FACTOR:.1f}"
        )

    if not converged or safety_factor is None:
        verdict: Verdict = "not_verified"
    elif safety_factor < config.SAFETY_FACTOR or failed_checks:
        verdict = "fail"
    else:
        verdict = "pass_preliminary"

    result = SimResult(
        max_vm_mpa=max_vm,
        max_disp_mm=max_disp,
        safety_factor=safety_factor,
        converged=converged,
        frd_path=final_path,
        verdict=verdict,
        reasons=reasons,
    )
    LOG.info("verdict %s (%s)", result.verdict, "; ".join(result.reasons) or "no issues")
    return result
