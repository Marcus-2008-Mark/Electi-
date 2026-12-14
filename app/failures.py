"""Find documented failure cases for a material (spec section 9).

Matching is done by code rules over structured trigger fields, never by LLM
opinion. A material with no matching case is reported as 'none in our data',
never as 'safe'.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from app import config
from app.models import (
    CheckResult,
    DataError,
    Requirements,
    Source,
)

LOG = logging.getLogger(__name__)

_TRIGGER_TYPES = ("temp_below_c", "temp_above_c", "environment_contains", "always_review")


@dataclass(frozen=True)
class FailureEntry:
    id: str
    material_id: str
    condition: str
    what_happened: str
    consequence: str
    trigger: dict
    source: Source


def _validate_entry(raw: object) -> FailureEntry:
    if not isinstance(raw, dict):
        raise DataError("failure entry is not an object")
    required = (
        "id",
        "material_id",
        "condition",
        "what_happened",
        "consequence",
        "trigger",
        "source",
    )
    for key in required:
        if key not in raw:
            raise DataError(f"failure entry missing {key}")
    trigger = raw["trigger"]
    if not isinstance(trigger, dict) or trigger.get("type") not in _TRIGGER_TYPES:
        raise DataError(f"failure {raw['id']}: trigger type must be one of {_TRIGGER_TYPES}")
    source = raw["source"]
    for key in ("title", "reference", "checked_on"):
        if not isinstance(source.get(key), str) or not source[key].strip():
            raise DataError(f"failure {raw['id']}: source missing {key}")
    return FailureEntry(
        id=raw["id"],
        material_id=raw["material_id"],
        condition=raw["condition"],
        what_happened=raw["what_happened"],
        consequence=raw["consequence"],
        trigger=dict(trigger),
        source=Source(
            title=source["title"],
            reference=source["reference"],
            checked_on=source["checked_on"],
        ),
    )


def load(path: Path) -> list[FailureEntry]:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise DataError(f"cannot read failures file {path}: {exc}") from exc
    if not isinstance(data, list):
        raise DataError(f"failures file {path} must contain a list")
    entries = [_validate_entry(raw) for raw in data]
    LOG.info("loaded %d failure entries from %s", len(entries), path)
    return entries


def _matches(trigger: dict, req: Requirements) -> bool:
    kind = trigger["type"]
    if kind == "always_review":
        return True
    if kind == "temp_below_c":
        return req.filters.min_service_temp_c is not None and (
            req.filters.min_service_temp_c < float(trigger["value"])
        )
    if kind == "temp_above_c":
        return req.max_temp_c is not None and req.max_temp_c >= float(trigger["value"])
    if kind == "environment_contains":
        environment = (req.environment or "").lower()
        return any(keyword in environment for keyword in trigger.get("keywords", []))
    raise DataError(f"unknown trigger type {kind!r}")


def _to_check_result(entry: FailureEntry, req: Requirements) -> CheckResult:
    value: float | None = None
    limit: float | None = None
    if entry.trigger["type"] == "temp_above_c":
        value = req.max_temp_c
        limit = float(entry.trigger["value"])
    elif entry.trigger["type"] == "temp_below_c":
        value = req.filters.min_service_temp_c
        limit = float(entry.trigger["value"])
    return CheckResult(
        name=f"failure_{entry.id}",
        status="warning",
        message=(
            f"[{entry.condition}] {entry.what_happened} Consequence: {entry.consequence} "
            f"Source: {entry.source.title}"
        ),
        value=value,
        limit=limit,
    )


def find(
    material_id: str,
    req: Requirements,
    entries_path: Path | None = None,
) -> list[CheckResult]:
    path = entries_path if entries_path is not None else config.FAILURES_PATH
    entries = [e for e in load(path) if e.material_id == material_id]
    matched = [e for e in entries if _matches(e.trigger, req)]
    LOG.info(
        "failure search for %s: %d entries, %d matched",
        material_id,
        len(entries),
        len(matched),
    )
    if matched:
        return [_to_check_result(e, req) for e in matched]
    return [
        CheckResult(
            name="failure_history",
            status="info",
            message=(
                f"none in our data for {material_id} under these requirements; "
                "absence of data is not evidence of safety"
            ),
        )
    ]
