# Electi

AI materials engineer. From an idea to checked requirements, materials, a
parametric 3D model, simulation and a highlighted 3D report.

Prototype build per `Electi Prototype Build Specification` v2.0 (12 December
2026). Results are preliminary engineering estimates; no output claims a part
is certified or safe.

## Status

Prototype complete: all 8 spec checkpoints built and verified (92/92 tests,
beam benchmark gates met, L-bracket and lower-wishbone end-to-end runs,
acceptance walkthrough demonstrated). See `PROGRESS.md` for the current
state and what works.

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

This sandbox has no root access, so CalculiX and two shared libraries
(`libGLU.so.1`, `libspooles.so.2.2`) are provided outside the system: the
libraries live in a vendor directory and `tools/ccx` is a launcher that points
the solver at them. Source the environment before running anything:

```bash
. ./env.sh
```

On a machine with normal root access, `apt install calculix-ccx` and
`apt install libglu1-mesa` replace that step; `env.sh` is then only needed if
the distributions still lack the libraries.

## Layout

```
app/    pipeline stages: intake, requirements, materials, failures,
        geometry, checks, mesher, solver, results, exporter, api
data/   materials.json, failures.json (sourced, dated values only)
web/    Three.js viewer and interface
tests/  pytest suites, including the beam benchmark
jobs/   generated job folders (not committed)
```

## Running

Run the test suite (includes the beam benchmark, the full L-bracket and
lower-wishbone pipeline runs and the API tests):

```bash
. ./env.sh
python -m pytest tests/ -q
```

Run a confirmed job straight from a JSON file (same schema the web form
posts):

```bash
. ./env.sh
python -m app.pipeline <job_id> <requirements.json>
```

Serve the web interface on http://127.0.0.1:5000 :

```bash
. ./env.sh
python -m app.api
```

The LLM intake is optional: without `ELECTI_LLM_BASE_URL`,
`ELECTI_LLM_API_KEY` and `ELECTI_LLM_MODEL` set, the interface falls back
to the structured form (paste JSON answers); with them set, the idea is
sent to the LLM first and the form stays available. `.env.example` lists
all variables. Jobs land in `jobs/<job_id>/` with `status.json`, the STEP
model, solver decks and results, the GLB viewer model, `bom.csv` and
`report.html`.
