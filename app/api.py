"""Flask endpoints only. No engineering logic (spec section 9).

Job IDs are generated on the server. Input is validated, path traversal is
blocked, file downloads are allow-listed, request rate is limited, and the
simulation runs in a background worker thread. Public deployment still needs
authentication and per-user job ownership (open decision, section 15).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import traceback
import uuid
from collections import deque
from dataclasses import asdict, replace

from flask import Flask, Response, jsonify, request, send_file

from app import config, intake, pipeline, requirements as requirements_mod
from app.models import Filters, IntakeError, Load, Mount, Requirements

LOG = logging.getLogger(__name__)

_JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_FILE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_FILTER_KEYS = {
    "min_service_temp_c",
    "max_mass_kg",
    "max_price",
    "available_in",
    "durability",
    "hard",
}
_FORM_KEYS = {
    "part_type",
    "purpose",
    "loads",
    "dimensions",
    "mounts",
    "max_temp_c",
    "mass_limit_kg",
    "budget",
    "currency",
    "environment",
}


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _number_or_none(value: object, label: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(400, f"{label} must be a number or null")
    return float(value)


def _string_or_none(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError(400, f"{label} must be a string or null")
    return value


def _filters_from(body: dict) -> Filters:
    raw = body.get("filters")
    if raw is None:
        return Filters()
    if not isinstance(raw, dict):
        raise ApiError(400, "filters must be an object")
    unknown = set(raw) - _FILTER_KEYS
    if unknown:
        raise ApiError(400, f"filters has unknown keys: {sorted(unknown)}")
    durability = raw.get("durability")
    if durability is not None and (
        not isinstance(durability, list) or not all(isinstance(item, str) for item in durability)
    ):
        raise ApiError(400, "filters.durability must be a list of strings")
    hard = raw.get("hard")
    if hard is not None and (
        not isinstance(hard, list) or not all(isinstance(item, str) for item in hard)
    ):
        raise ApiError(400, "filters.hard must be a list of strings")
    return Filters(
        min_service_temp_c=_number_or_none(raw.get("min_service_temp_c"), "min_service_temp_c"),
        max_mass_kg=_number_or_none(raw.get("max_mass_kg"), "max_mass_kg"),
        max_price=_number_or_none(raw.get("max_price"), "max_price"),
        available_in=_string_or_none(raw.get("available_in"), "available_in"),
        durability=list(durability or []),
        hard=set(hard or []),
    )


def _load_from_form(raw: object) -> Load:
    if not isinstance(raw, dict):
        raise ApiError(400, "each load must be an object")
    unknown = set(raw) - {"name", "force_n", "at"}
    if unknown:
        raise ApiError(400, f"load has unknown keys: {sorted(unknown)}")
    name = raw.get("name")
    force_n = raw.get("force_n")
    at = raw.get("at")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "load name must be a non-empty string")
    if (
        not isinstance(force_n, list)
        or len(force_n) != 3
        or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in force_n)
    ):
        raise ApiError(400, "load force_n must be three numbers [x, y, z]")
    if not isinstance(at, str) or not at.strip():
        raise ApiError(400, "load at must be a non-empty string")
    return Load(name=name, force_n=tuple(float(v) for v in force_n), at=at)


def _mount_from_form(raw: object) -> Mount:
    if not isinstance(raw, dict):
        raise ApiError(400, "each mount must be an object")
    unknown = set(raw) - {"name", "position_mm", "diameter_mm", "restraint"}
    if unknown:
        raise ApiError(400, f"mount has unknown keys: {sorted(unknown)}")
    name = raw.get("name")
    position_mm = raw.get("position_mm")
    diameter_mm = raw.get("diameter_mm")
    if not isinstance(name, str) or not name.strip():
        raise ApiError(400, "mount name must be a non-empty string")
    if (
        not isinstance(position_mm, list)
        or len(position_mm) != 3
        or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in position_mm)
    ):
        raise ApiError(400, "mount position_mm must be three numbers [x, y, z]")
    if isinstance(diameter_mm, bool) or not isinstance(diameter_mm, (int, float)):
        raise ApiError(400, "mount diameter_mm must be a number")
    return Mount(
        name=name,
        position_mm=tuple(float(v) for v in position_mm),
        diameter_mm=float(diameter_mm),
        restraint=_string_or_none(raw.get("restraint"), "restraint") or "",
    )


def _apply_form(req: Requirements, form: dict) -> Requirements:
    unknown = set(form) - _FORM_KEYS
    if unknown:
        raise ApiError(400, f"form has unknown keys: {sorted(unknown)}")
    dimensions_raw = form.get("dimensions")
    dimensions: dict[str, float] = {}
    if dimensions_raw is not None:
        if not isinstance(dimensions_raw, dict):
            raise ApiError(400, "dimensions must be an object")
        for key, value in dimensions_raw.items():
            if key not in config.KNOWN_DIMENSION_KEYS:
                raise ApiError(400, f"unknown dimension key: {key!r}")
            number = _number_or_none(value, f"dimension {key}")
            # frame coordinates (positions, axis components) may be zero or
            # negative; sizes may not (spec: positions are facts, not sizes)
            if number is None or (number <= 0 and key not in config.WISHBONE_COORDINATE_KEYS):
                raise ApiError(400, f"dimension {key} must be a positive number")
            dimensions[key] = number
    loads_raw = form.get("loads")
    mounts_raw = form.get("mounts")
    return Requirements(
        part_type=_string_or_none(form.get("part_type"), "part_type") or req.part_type,
        purpose=_string_or_none(form.get("purpose"), "purpose") or req.purpose,
        loads=[_load_from_form(item) for item in loads_raw] if loads_raw is not None else list(req.loads),
        dimensions={**req.dimensions, **dimensions},
        mounts=[_mount_from_form(item) for item in mounts_raw] if mounts_raw is not None else list(req.mounts),
        max_temp_c=_number_or_none(form.get("max_temp_c"), "max_temp_c") if form.get("max_temp_c") is not None else req.max_temp_c,
        mass_limit_kg=(
            _number_or_none(form.get("mass_limit_kg"), "mass_limit_kg")
            if form.get("mass_limit_kg") is not None
            else req.mass_limit_kg
        ),
        budget=_number_or_none(form.get("budget"), "budget") if form.get("budget") is not None else req.budget,
        currency=_string_or_none(form.get("currency"), "currency") or req.currency,
        environment=_string_or_none(form.get("environment"), "environment") or req.environment,
        filters=req.filters,
        assumptions=list(req.assumptions),
        confirmed=False,
    )


def _summary(req: Requirements) -> dict:
    data = asdict(req)
    data["filters"]["hard"] = sorted(data["filters"]["hard"])
    return data


def _run_job(app: Flask, job_id: str) -> None:
    with app.app_context():
        job = app.config["JOBS"][job_id]
        try:
            job["result"] = pipeline.run(job["requirements"], job_id)
            job["status"] = "done"
        except Exception as exc:  # worker thread: report, never crash silently
            LOG.error("job %s failed: %s\n%s", job_id, exc, traceback.format_exc())
            job["error"] = str(exc)
            job["status"] = "failed"


def _disk_job(job_id: str) -> dict | None:
    job_dir = config.JOBS_DIR / job_id
    status_path = job_dir / "status.json"
    if not status_path.exists():
        return None
    try:
        data = json.loads(status_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    result = data.get("result")
    return {
        "status": "done" if result else "running",
        "verdict": result.get("verdict") if isinstance(result, dict) else None,
        "files": sorted(path.name for path in job_dir.iterdir() if path.is_file())
        if job_dir.exists()
        else [],
    }


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["JOBS"] = {}
    app.config["RATE"] = {}
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_INPUT_CHARS * 8

    @app.errorhandler(ApiError)
    def on_api_error(error: ApiError) -> tuple[Response, int]:
        return jsonify({"error": error.message}), error.status

    @app.before_request
    def limit_rate() -> tuple[Response, int] | None:
        key = request.remote_addr or "unknown"
        now = time.monotonic()
        window = app.config["RATE"].setdefault(key, deque())
        while window and window[0] <= now - config.RATE_LIMIT_WINDOW_S:
            window.popleft()
        if len(window) >= config.RATE_LIMIT_REQUESTS:
            return jsonify({"error": "rate limit exceeded; retry later"}), 429
        window.append(now)
        return None

    def _job(job_id: str) -> dict:
        if not _JOB_ID_PATTERN.match(job_id):
            raise ApiError(400, "invalid job id")
        job = app.config["JOBS"].get(job_id)
        if job is None:
            raise ApiError(404, f"unknown job {job_id}")
        return job

    @app.post("/api/ideas")
    def post_idea():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            raise ApiError(400, "body must be a JSON object")
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text must be a non-empty string")
        if len(text) > config.MAX_INPUT_CHARS:
            raise ApiError(413, f"text longer than {config.MAX_INPUT_CHARS} characters")
        filters = _filters_from(body)

        llm_error: str | None = None
        try:
            req = intake.extract(text, None)
        except IntakeError as exc:
            LOG.warning("LLM unavailable, falling back to the form: %s", exc)
            llm_error = str(exc)
            req = Requirements()
        req = replace(req, filters=filters)
        job_id = uuid.uuid4().hex[:12]
        app.config["JOBS"][job_id] = {
            "text": text,
            "requirements": req,
            "status": "incomplete",
            "result": None,
            "error": None,
        }
        missing = requirements_mod.missing_fields(req)
        response = {
            "job_id": job_id,
            "missing": missing,
            "questions": intake.questions(missing),
        }
        if llm_error:
            response["llm_error"] = llm_error
        return jsonify(response)

    @app.post("/api/jobs/<job_id>/answers")
    def post_answers(job_id: str):
        job = _job(job_id)
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or "answers" not in body:
            raise ApiError(400, "body must be a JSON object with an answers field")
        answers = body["answers"]
        if isinstance(answers, dict):
            req = _apply_form(job["requirements"], answers)
        elif isinstance(answers, str) and answers.strip():
            if len(answers) > config.MAX_INPUT_CHARS:
                raise ApiError(413, f"answers longer than {config.MAX_INPUT_CHARS} characters")
            transcript = job["text"] + "\n" + answers
            try:
                req = intake.extract(transcript, job["requirements"])
            except IntakeError as exc:
                raise ApiError(
                    503,
                    f"LLM unavailable ({exc}); send answers as a JSON object to use the form",
                )
            job["text"] = transcript
        elif (
            isinstance(answers, list)
            and answers
            and all(isinstance(item, str) and item.strip() for item in answers)
        ):
            combined = " ".join(item.strip() for item in answers)
            if len(combined) > config.MAX_INPUT_CHARS:
                raise ApiError(413, f"answers longer than {config.MAX_INPUT_CHARS} characters")
            transcript = job["text"] + "\n" + combined
            try:
                req = intake.extract(transcript, job["requirements"])
            except IntakeError as exc:
                raise ApiError(
                    503,
                    f"LLM unavailable ({exc}); send answers as a JSON object to use the form",
                )
            job["text"] = transcript
        else:
            raise ApiError(400, "answers must be a non-empty string, list of strings or object")
        job["requirements"] = req
        missing = requirements_mod.missing_fields(req)
        job["status"] = "ready" if not missing else "incomplete"
        return jsonify(
            {"requirements": _summary(req), "questions": intake.questions(missing)}
        )

    @app.post("/api/jobs/<job_id>/confirm")
    def post_confirm(job_id: str):
        job = _job(job_id)
        if job["status"] == "running":
            return jsonify({"status": "running"}), 202
        if job["status"] == "done":
            return jsonify({"status": "done"}), 202
        missing = requirements_mod.missing_fields(job["requirements"])
        if missing:
            raise ApiError(
                409,
                "requirements are incomplete; missing: " + ", ".join(missing),
            )
        req = replace(job["requirements"], confirmed=True)
        job["requirements"] = req
        job["status"] = "running"
        thread = threading.Thread(target=_run_job, args=(app, job_id), daemon=True)
        thread.start()
        return jsonify({"status": "running"}), 202

    @app.get("/api/jobs/<job_id>")
    def get_job(job_id: str):
        if not _JOB_ID_PATTERN.match(job_id):
            raise ApiError(400, "invalid job id")
        job = app.config["JOBS"].get(job_id)
        if job is not None:
            result = job["result"]
            job_dir = config.JOBS_DIR / job_id
            files = (
                sorted(path.name for path in job_dir.iterdir() if path.is_file())
                if job_dir.exists()
                else []
            )
            return jsonify(
                {
                    "status": job["status"],
                    "verdict": result.verdict if result is not None else None,
                    "files": files,
                }
            )
        disk = _disk_job(job_id)
        if disk is None:
            raise ApiError(404, f"unknown job {job_id}")
        return jsonify(disk)

    _WEB_FILES = {"index.html": "text/html", "viewer.js": "application/javascript", "style.css": "text/css"}

    @app.get("/")
    def index():
        return send_file(config.REPO_DIR / "web" / "index.html")

    @app.get("/<name>")
    def web_file(name: str):
        if name not in _WEB_FILES:
            raise ApiError(404, f"unknown path {name!r}")
        return send_file(config.REPO_DIR / "web" / name, mimetype=_WEB_FILES[name])

    @app.get("/api/jobs/<job_id>/files/<name>")
    def get_file(job_id: str, name: str):
        _job(job_id)
        if not _FILE_NAME_PATTERN.match(name) or ".." in name:
            raise ApiError(400, "invalid file name")
        if not name.endswith(config.FILE_SUFFIXES):
            raise ApiError(400, "file type not allow-listed")
        job_dir = (config.JOBS_DIR / job_id).resolve()
        path = (job_dir / name).resolve()
        if path.parent != job_dir:
            raise ApiError(400, "path traversal blocked")
        if not path.is_file():
            raise ApiError(404, f"file {name} not found for job {job_id}")
        return send_file(path, as_attachment=True)

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
