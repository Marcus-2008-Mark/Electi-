"""Load, validate, filter and rank materials (spec section 9).

Where a source states a range, the value recorded in data/materials.json is
already the conservative end chosen at data-entry time; this module never
derives or substitutes property values.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.models import DataError, Material, Requirements, Source

LOG = logging.getLogger(__name__)

_MATERIAL_FIELDS = (
    "id",
    "name",
    "density_kg_m3",
    "youngs_mpa",
    "poisson",
    "yield_mpa",
    "max_temp_c",
    "price_per_kg",
    "currency",
    "availability",
    "tags",
    "sources",
)
_POSITIVE_FIELDS = ("density_kg_m3", "youngs_mpa", "yield_mpa", "max_temp_c", "price_per_kg")
_REQUIRED_FOR_SELECT = ("density_kg_m3", "youngs_mpa", "poisson", "yield_mpa")
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class Rejection:
    material_id: str
    reason: str


def _validate_source(raw: object, material_id: str, index: int) -> None:
    if not isinstance(raw, dict):
        raise DataError(f"material {material_id}: source {index} is not an object")
    for key in ("title", "reference", "checked_on"):
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise DataError(f"material {material_id}: source {index} missing {key}")
    if not _DATE_PATTERN.match(raw["checked_on"]):
        raise DataError(f"material {material_id}: source {index} checked_on must be YYYY-MM-DD")
    try:
        date.fromisoformat(raw["checked_on"])
    except ValueError as exc:
        raise DataError(f"material {material_id}: source {index} checked_on invalid: {exc}") from exc


def _validate_entry(raw: object) -> Material:
    if not isinstance(raw, dict):
        raise DataError("material entry is not an object")
    unknown = set(raw) - set(_MATERIAL_FIELDS)
    if unknown:
        raise DataError(f"material entry has unknown keys: {sorted(unknown)}")
    material_id = raw.get("id")
    if not isinstance(material_id, str) or not material_id.strip():
        raise DataError("material entry missing non-empty id")
    if not isinstance(raw.get("name"), str) or not raw["name"].strip():
        raise DataError(f"material {material_id}: missing non-empty name")
    for key in _POSITIVE_FIELDS:
        value = raw.get(key)
        if value is not None and (not isinstance(value, (int, float)) or value <= 0):
            raise DataError(f"material {material_id}: {key} must be null or positive")
    poisson = raw.get("poisson")
    if poisson is not None and (not isinstance(poisson, (int, float)) or not 0.0 < poisson < 0.5):
        raise DataError(f"material {material_id}: poisson must be null or in (0, 0.5)")
    tags = raw.get("tags")
    if tags is not None and not isinstance(tags, list):
        raise DataError(f"material {material_id}: tags must be a list")
    sources = raw.get("sources")
    if sources is not None:
        if not isinstance(sources, list):
            raise DataError(f"material {material_id}: sources must be a list")
        for index, raw_source in enumerate(sources):
            _validate_source(raw_source, material_id, index)
    currency = raw.get("currency")
    if currency is not None and not isinstance(currency, str):
        raise DataError(f"material {material_id}: currency must be null or a string")
    sources_out: list[Source] = []
    for raw_source in sources or []:
        sources_out.append(
            Source(
                title=raw_source["title"],
                reference=raw_source["reference"],
                checked_on=raw_source["checked_on"],
            )
        )
    return Material(
        id=material_id,
        name=raw.get("name"),
        density_kg_m3=raw.get("density_kg_m3"),
        youngs_mpa=raw.get("youngs_mpa"),
        poisson=raw.get("poisson"),
        yield_mpa=raw.get("yield_mpa"),
        max_temp_c=raw.get("max_temp_c"),
        price_per_kg=raw.get("price_per_kg"),
        currency=currency,
        availability=raw.get("availability"),
        tags=list(tags) if tags else [],
        sources=sources_out,
    )


def load(path: Path) -> list[Material]:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise DataError(f"cannot read materials file {path}: {exc}") from exc
    if not isinstance(data, list):
        raise DataError(f"materials file {path} must contain a list")
    materials = [_validate_entry(raw) for raw in data]
    ids = [m.id for m in materials]
    duplicates = {mid for mid in ids if ids.count(mid) > 1}
    if duplicates:
        raise DataError(f"duplicate material ids: {sorted(duplicates)}")
    LOG.info("loaded %d materials from %s", len(materials), path)
    return materials


def _reject_reason(req: Requirements, material: Material) -> str | None:
    if not material.sources:
        return "no source listed"
    for key in _REQUIRED_FOR_SELECT:
        if getattr(material, key) is None:
            return f"no sourced {key}"
    if req.max_temp_c is not None:
        if material.max_temp_c is None:
            return "no sourced max service temperature to verify the hard temperature constraint"
        if material.max_temp_c < req.max_temp_c:
            return (
                f"max service temperature {material.max_temp_c:g} C is below required "
                f"{req.max_temp_c:g} C"
            )
    if (
        req.currency is not None
        and material.price_per_kg is not None
        and material.currency != req.currency
    ):
        return (
            f"price currency {material.currency} does not match required {req.currency}"
        )
    return None


def select_detailed(
    req: Requirements, items: list[Material]
) -> tuple[list[Material], list[Rejection]]:
    selected: list[Material] = []
    rejections: list[Rejection] = []
    for material in items:
        reason = _reject_reason(req, material)
        if reason is None:
            selected.append(material)
        else:
            rejections.append(Rejection(material_id=material.id, reason=reason))
            LOG.info("material %s rejected: %s", material.id, reason)
    return selected, rejections


def select(req: Requirements, items: list[Material]) -> list[Material]:
    selected, _ = select_detailed(req, items)
    return selected
