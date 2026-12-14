"""Data contracts shared by every Electi stage (spec section 6).

Units in engineering code: mm, N, MPa, degC. Mass is reported in kg.
Density is stored in kg/m3 and converted in one place only (mass_kg).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Verdict = Literal["pass_preliminary", "fail", "not_verified"]
CheckStatus = Literal["pass", "fail", "warning", "info"]


class ElectiError(Exception):
    """Base class for every error Electi raises."""


class IntakeError(ElectiError):
    """LLM extraction failed or produced invalid output."""


class DataError(ElectiError):
    """Material or failure data is missing, unsourced or invalid."""


class GeometryError(ElectiError):
    """Solid construction or STEP export failed."""


class MeshError(ElectiError):
    """Meshing failed or produced empty geometry/sets."""


class SolverError(ElectiError):
    """CalculiX failed, timed out or produced unusable results."""


@dataclass(frozen=True)
class Source:
    title: str
    reference: str
    checked_on: str


@dataclass(frozen=True)
class Load:
    name: str
    force_n: tuple[float, float, float]
    at: str


@dataclass(frozen=True)
class Mount:
    name: str
    position_mm: tuple[float, float, float]
    diameter_mm: float
    restraint: str


@dataclass(frozen=True)
class Filters:
    min_service_temp_c: float | None = None
    max_mass_kg: float | None = None
    max_price: float | None = None
    available_in: str | None = None
    durability: list[str] = field(default_factory=list)
    hard: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Requirements:
    part_type: str | None = None
    purpose: str | None = None
    loads: list[Load] = field(default_factory=list)
    dimensions: dict[str, float] = field(default_factory=dict)
    mounts: list[Mount] = field(default_factory=list)
    max_temp_c: float | None = None
    mass_limit_kg: float | None = None
    budget: float | None = None
    currency: str | None = None
    environment: str | None = None
    filters: Filters = field(default_factory=Filters)
    assumptions: list[str] = field(default_factory=list)
    confirmed: bool = False


@dataclass(frozen=True)
class Material:
    id: str
    name: str
    density_kg_m3: float | None = None
    youngs_mpa: float | None = None
    poisson: float | None = None
    yield_mpa: float | None = None
    max_temp_c: float | None = None
    price_per_kg: float | None = None
    currency: str | None = None
    availability: str | None = None
    tags: list[str] = field(default_factory=list)
    sources: list[Source] = field(default_factory=list)


@dataclass(frozen=True)
class Part:
    id: str
    name: str
    material_id: str
    step_path: Path
    volume_mm3: float
    mass_kg: float
    regions: dict[str, list[int]] = field(default_factory=dict)


@dataclass(frozen=True)
class Mesh:
    nodes: dict[int, tuple[float, float, float]]
    elements: list[tuple[int, ...]]
    node_sets: dict[str, list[int]]
    size_mm: float
    load_node_area_mm2: dict[int, float] = field(default_factory=dict)


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: CheckStatus
    message: str
    value: float | None = None
    limit: float | None = None


@dataclass(frozen=True)
class SimResult:
    max_vm_mpa: float | None
    max_disp_mm: float | None
    safety_factor: float | None
    converged: bool
    frd_path: Path | None
    verdict: Verdict
    reasons: list[str] = field(default_factory=list)


def mass_kg(volume_mm3: float, density_kg_m3: float) -> float:
    """The single place where kg/m3 is converted for mm3 volumes."""
    return volume_mm3 * density_kg_m3 * 1e-9
