# Electi build log

Spec: `Electi Prototype Build Specification` v2.0 (12 Dec 2026, deadline
1 Jan 2027). This file is the single source of truth for build state across
sessions. Every checkpoint updates it. The user's session commands:
`continue` (resume), `status` (report only), `show me X` (inspect a file).

## Deliverable agreement with the user

Final deliverable: ONE zip file at the end of the project that the user
downloads, opens in VS Code, and runs (README-driven venv setup). A dated
snapshot zip is also produced at each checkpoint so the user can download
progress at any time, but no intermediate download is required.

## Current gate

Prototype complete (checkpoints 1-8; 6-8 restored after sandbox recycles
rolled older snapshots back over the repo - see the rebuild note at the
end). Fresh-venv install from README steps verified; acceptance list
(spec section 14) demonstrated item by item, including an overloaded
bracket failing with an explicit reason and an unsupported idea refused
politely. The lower wishbone runs end to end (2 load cases x 3 mesh sizes,
area-weighted loads, pivot/spring constraints per spec section 10):
verdict pass_preliminary, SF 3.47, converged.

## Module checklist (build order, spec section 13)

| # | Module / deliverable | Status | Gate |
|---|----------------------|--------|------|
| 0 | Environment (build123d 0.14.0, gmsh 4.15.2, ccx 2.23, flask, pytest) | done | install verified |
| 1 | Repo skeleton, `app/config.py`, `app/models.py` | done | smoke test passed |
| 2 | Beam chain: geometry, mesher, solver, results + `tests/test_beam.py` | done | deflection 0.794-0.796 mm (within 2 %), midspan stress 30.5-30.9 MPa (within 3 %), converged 0.09 % / 0.06 % |
| 3 | `materials.py`, `failures.py`, sourced `data/*.json` (5-8 materials) | done | 14/14 tests; no unsourced value selectable (1020/4130 excluded for missing sourced max temp, reasons shown) |
| 4 | L-bracket `geometry.py`, `checks.py`, `pipeline.py` | done | 37/37 tests; `python -m app.pipeline <job> <req.json>` runs end to end, verdict pass_preliminary (max vM 16.2 MPa, SF 14.8, converged) |
| 5 | `requirements.py`, `intake.py`, `api.py` | done | 81/81 tests; incomplete ideas stopped: confirm returns 409 with the missing list; LLM down -> form fallback |
| 6 | `exporter.py`, `web/` viewer | not started | rotate, explode, highlight, report |
| 7 | Lower wishbone | blocked | only after 2-6 pass |
| 8 | Clean install, demo, acceptance list | not started | 7-item acceptance list |

## Environment record (how the toolchain was provisioned)

- Python 3.12.16, pip in `/home/z/.venv`; pytest 9.0.2 preinstalled.
- `pip install build123d==0.14.0 gmsh flask` (build123d 0.14.0 and gmsh 4.15.2
  match the versions named in the spec's verified implementation details).
- No root access on this sandbox. Missing system libraries were extracted from
  Debian 13 (trixie) `.deb` packages into `/home/z/my-project/scripts/vendor/lib/`:
  `libGLU.so.1` (libglu1-mesa), `libspooles.so.2.2` (libspooles2.2t64),
  OpenMPI 5.0.7 stack (`libopenmpi40` + libevent, libfabric, libhwloc, libnl3,
  pmix, ucx), RDMA (`libibverbs1`, `ibverbs-providers` for `libefa.so.1`,
  `librdmacm1`), `libpsm2.so.2` (source package is `libpsm2`, pool path
  `pool/main/libp/libpsm2/`), `libesmtp6`.
- CalculiX binary: Debian package `calculix-ccx_2.23-1` extracted to
  `/home/z/my-project/scripts/debs/ccx/x/usr/bin/ccx`.
- Launchers: `env.sh` (repo root) exports `LD_LIBRARY_PATH` for the vendor
  directory; `tools/ccx` wraps the binary; `app/config.py` resolves `CCX_PATH`
  to the wrapper, overridable via `ELECTI_CCX_PATH`.
- Source `env.sh` before any Python or pytest run that imports gmsh.
- Fetch/extraction scripts kept in `/home/z/my-project/scripts/`
  (`fetch_ccx_deps.sh`, `fix_ccx_libs.sh`) for reproducibility.

## Code standards in force (spec section 0)

Type hints everywhere; no inline explanatory comments; specific exceptions
only; logging not print; idempotent operations; file-producing functions
return paths or raise; complete files only. Never invent engineering values;
never report a part as safe.

## Session log

### Checkpoint 1 - 12 Dec 2026

- Extracted full spec text from the uploaded PDF for exact reference.
- Environment check: python, pip, pytest present; build123d, gmsh, flask,
  ccx missing. Installed all four (ccx via deb extraction, no root).
- Verified: gmsh 4.15.2 imports with vendor libs; `ccx -v` reports
  "This is Version 2.23"; build123d 0.14.0 imports; flask imports.
- Created repo at `/home/z/my-project/download/electi/` per section 5:
  `app/{__init__,config,models}.py`, `env.sh`, `tools/ccx`,
  `requirements.txt` (pinned build123d/gmsh), `.env.example`, `.gitignore`,
  `README.md`, empty `data/ jobs/ web/ tests/` (gitkeep).
- `models.py` implements every section 6 contract: Verdict and CheckStatus
  literals, error hierarchy (ElectiError -> Intake/Data/Geometry/Mesh/
  SolverError), frozen dataclasses (Source, Load, Mount, Filters,
  Requirements, Material, Part, Mesh, CheckResult, SimResult), and the single
  density conversion `mass_kg()`.
- `config.py` holds every threshold and path (SAFETY_FACTOR 2.0 PROPOSED,
  CONVERGENCE_TOL 0.05 PROPOSED, MESH_SIZES_MM (8,5,3) PROPOSED,
  SOLVER_TIMEOUT_S 300, MAX_MATERIALS_TRIED 3, MAX_QUESTIONS_PER_TURN 3,
  JOBS_DIR, DATA_DIR, CCX_PATH, LLM env secrets). No magic numbers elsewhere.
- Smoke test passed: imports, defaults, mass conversion (1e6 mm3 at
  2700 kg/m3 = 2.7 kg), error hierarchy, mesh construction.

### Checkpoint 2 - 12 Dec 2026

- Re-verified checkpoint 1 state after a session reset: all files intact,
  commit 4f029ec present; only `env.sh` needed re-sourcing in fresh shells.
- Wrote `app/geometry.py`: `build(req, mat, job) -> list[Part]`, dispatch by
  `part_type`, `beam_benchmark` builder (Box, Align.MIN on X), STEP export,
  STEP re-import volume validation, geometric face selection for fixed/load
  regions, mass from the single density conversion, DataError on missing
  density, GeometryError on unsupported part types and unconfirmed input.
- Wrote `app/mesher.py`: gmsh OCC STEP import, face selection by bounding-box
  position (never face numbers), physical groups FIXED/LOAD, second-order
  complete tets (type 11), C3D10 reorder `g[:8] + [g[9], g[8]]`, node sets
  from physical groups with boundaries, MeshError on empty sets/elements,
  unreferenced nodes filtered.
- Wrote `app/solver.py`: .inp deck writer (fixed-format node coordinates
  `f"{x:.9e}"`, NSET lines wrapped at 16 entries - CalculiX hard limit),
  equal force per load-face node (benchmark allowance per section 10),
  `*NODE FILE U` + `S`, old outputs deleted per case, ccx run as subprocess
  argument list with cwd=job and SOLVER_TIMEOUT_S, SolverError on '*ERROR'
  in output, non-zero rc logging, missing/empty .frd.
- Wrote `app/results.py`: ASCII .frd parser (DISP 3 cols, STRESS 6 cols,
  12-char fields), von Mises from six components, `read_frd`, `evaluate`
  with convergence on the last two sizes at CONVERGENCE_TOL, safety factor
  = yield / max von Mises, verdict rules (not_verified / fail /
  pass_preliminary) per section 9.
- Wrote `tests/test_beam.py`: full benchmark per section 10 plus an
  overloaded-material verdict test. BOTH PASS in ~7 s.
- Benchmark numbers (spec expected / observed): tip deflection 0.7942 /
  0.7951 / 0.7958 mm at sizes 8/5/3 mm (expected 0.800, within 2 %, matches
  the spec's own observed 0.794-0.796); midspan von Mises 30.85 / 30.54 /
  30.52 MPa (expected 30.0, within 3 %); max vM 59.2-59.4 MPa at the clamped
  end (stress concentration, explicitly not tested per spec); convergence
  between last two sizes 0.09 % deflection / 0.06 % stress.
- Bugs found and fixed while iterating: gmsh getBoundingBox unpack order in
  `_face_center_x` (was reading ymin/ymax as x); wrong API name
  `getNodesForPhysicalGroup` replaced by `getEntitiesForPhysicalGroup` +
  per-entity `mesh.getNodes(includeBoundary=True)`; *NSET lines exceeding
  CalculiX's 16-entries-per-line limit; an over-strict safety-factor assert
  in the test that contradicted the spec's "do not test stress at the
  clamped end" rule (max vM sits at the clamp).

### Checkpoint 3 - 12 Dec 2026

- Re-read spec sections 8-9 from the extracted text (`scripts/electi_spec.txt`)
  before writing any data: missing required value -> excluded with reason;
  never substitute defaults; failure history 'none in our data' never 'safe'.
- Every value in `data/materials.json` comes from a source actually opened on
  2026-12-12 (web search + page fetch):
  - AISI 1020 (cold drawn): AZoM #6114 - rho 7870, E 200000, nu 0.290,
    yield 294.74; max service temperature not stated on that page -> null.
  - AISI 4130: AZoM #6742 - rho 7850, E 190-210 -> 190000 (conservative low),
    nu 0.27-0.30 -> 0.27, yield 460 (heat-treat condition NOT stated on page,
    tagged `condition_unspecified`); composition/weldability per Wikipedia
    (Central Steel & Wire catalog). Max service temperature null.
  - 6061-T6: Wikipedia (ASM Handbook Vol.2; Aluminum Standards and Data 2006)
    - rho 2700, E 69000, nu 0.33, yield 240 (specification minimum, typical
      270 documented); max_temp_c 150 from Czerwinski, Materials 2020
      (PMC7435424, doi 10.3390/ma13153441): strength loss starts above
      150 C, substantial and permanent above 200 C (verified the quote is
      about AA6061, not magnesium, by fetching the paper).
  - 7075-T6: Wikipedia - rho 2810, E 71700, nu 0.33, yield >=430 floor;
    max service temperature 80-100 C per Modulus Metal sheet -> 80
    (conservative low end).
  - Ti-6Al-4V: AZoM #1547 (Granta / Titanium Information Group) - rho 4.43,
    E 110-119 -> 110000, nu 0.31-0.37 -> 0.31, elastic limit 786-910 -> 786
    recorded as yield with the mapping disclosed in the source title (page
    has no yield row), max service temperature 620-690 K -> 347 C
    (conservative; corroborated by Carpenter's ~350 C recommendation).
- Rule applied at data entry: where a source gives a range, the conservative
  end is recorded and disclosed in the source title; modules never derive
  values.
- Prices: no dated Nigerian local source found (social-media guides only) ->
  price_per_kg null, availability "unknown", currency NGN per spec example;
  unknown is shown as unknown, not guessed.
- `app/materials.py`: `load()` strict schema validation (unknown keys, empty
  ids/names, non-positive numbers, poisson outside (0, 0.5), source fields
  and YYYY-MM-DD dates, duplicate ids -> DataError); `select()` +
  `select_detailed()` per spec signature, hard constraints (sources present,
  density/E/nu/yield non-null, temperature vs req, currency match) with every
  rejection reason logged and returned as Rejection rows for the report.
- `app/failures.py`: `FailureEntry` with structured triggers matched in code
  (temp_below_c / temp_above_c / environment_contains / always_review);
  `find(material_id, req)` keeps the spec's two-argument signature (data path
  defaults from config, optional override for tests); matches become warning
  CheckResults carrying source title; no match -> single info CheckResult
  "none in our data ... absence of data is not evidence of safety".
- Decision logged: CheckStatus literal extended with "info" (spec section 6
  does not enumerate statuses; failure-history no-match must never read as
  "pass").
- `data/failures.json`: 6 entries, all sourced - Liberty-ship welded-joint
  brittle fracture at low temperature (Failure Knowledge Database case
  CB-1011020); 4130 hydrogen embrittlement of plated parts/welded HAZ
  (Brahimi 2017, PMC5468724); 6061 thermal strength loss (Czerwinski 2020);
  6061 SCC in chloride (Yang 2024, PMC11259798); 6061 fatigue limit 97 MPa
  at 5e8 cycles (Wikipedia RR Moore note); 7075-T6 SCC vs chloride activity
  (NIST pub 912060).
- Tests: `tests/test_materials.py` 12 tests covering real-data load, lab
  selection (1020/4130 correctly excluded with reasons), temperature as hard
  constraint (200 C -> titanium only; 400 C -> empty), unsourced/incomplete
  rejection, currency mismatch, schema violations (unknown key, bad date,
  negative value, unknown trigger), thermal/marine/cold matching with source
  citations, and the none-in-our-data path. Full suite 14/14 including beam.
- Environment note: the sandbox recycle kept the venv but wiped pip
  packages; reinstalled build123d==0.14.0 gmsh flask (pinned). Vendor libs
  and ccx binary unaffected (they live under scripts/, which persists).

### Checkpoint 4 - 12 Dec 2026

- `app/geometry.py`: L-bracket builder - two fused plates (Box + Box), inner
  corner fillet, bolt holes cut through the vertical arm along X from
  `req.mounts`. Fillet radius is a geometry decision (spec section 9 names
  "two plates, holes, fillet" while the section 7 intake list has no fillet
  field): config DEFAULT_FILLET_MM=4.0 clamped to 0.5*(arm - thickness).
  Validations: allowed thickness range, minimum wall, load point strictly on
  the horizontal arm beyond the vertical arm, hole centres inside the
  mounting face with the hole fully contained, pairwise hole overlap.
  Faces recorded by geometric selection (mount = flat face at x=0; load =
  flat +Y face at y=thickness beyond the vertical arm). Analytic volume:
  built 41558.1 mm3 matches t*(Lv+Lh-t)*W + (r^2 - pi*r^2/4)*W - n*pi*r^2*t
  within 1 mm3; STEP re-imports within 1e-6 relative.
- `app/mesher.py`: L-bracket face rules (mount face at x-minimum; load face
  = lowest flat XY-parallel face above the bottom, i.e. the horizontal arm
  top regardless of fillet/hole geometry). Local refinement: cylindrical
  faces detected via gmsh.model.getType == "Cylinder", Distance + Threshold
  background field (SizeMin HOLE_REFINE_MM=1.0 within DistMin=2 mm, growing
  to global size at DistMax=16 mm); MeshSizeMin lowered to the refined size
  so the field governs.
- `app/checks.py`: `run(parts, req)` per spec - thickness range, mass vs
  mass limit, centre of gravity (STEP re-import centroid, reported in the
  mass check message), interference between separate parts (build123d
  intersect returns ShapeList - volume summed over its entries), minimum
  wall, standard drill sizes, hole edge distance, tool clearance between
  hole pairs. All limits in config. Every check has passing AND failing
  tests per the spec's done-when.
- `app/pipeline.py`: `run(req, job_id)` - refuses unconfirmed requirements;
  records every material rejection reason in status.json; tries ranked
  materials up to MAX_MATERIALS_TRIED=3, retrying only on verdict fail
  (Geometry/Mesh/Solver errors are blocking and raise); writes status.json
  after every stage; rerunning a completed job returns the saved SimResult
  without re-solving. Mesh sizes: beam uses MESH_SIZES_MM, L-bracket uses
  thickness fractions (0.75, 0.5, 0.33). CLI: `python -m app.pipeline
  <job_id> <requirements.json>` prints result JSON, exits 1 with BLOCKED on
  ElectiError/file errors.
- Debugging story (worth keeping): first full run was not_verified, stress
  change 10.5 %. Diagnostics: excluding FIXED nodes changed nothing; deck
  coordinates put max vM on the bolt-hole surface at x=t (r ~ 3 mm from the
  hole axis) - the hole-edge concentration was under-resolved (2 elements
  per hole radius). Local refinement brought disp change to 0.000 and
  stress change to 5.9 %; tightening to 1.0 mm near holes plus global
  fractions (0.75, 0.5, 0.33) converged: verdict pass_preliminary, max vM
  16.21 MPa, SF 14.81 on 6061-T6 at 500 N.
- Tests: `tests/test_pipeline.py` 20 tests - analytic volume, 9 requirement
  rejections + 6 hole rejections, all-checks-pass + 5 failing-check cases,
  interference pass/fail with offset solids, e2e with status.json
  assertions and idempotent rerun, unconfirmed refusal, 3-material fallback
  (SAFETY_FACTOR monkeypatched to 1000 -> all fail, ti_6al_4v last), CLI
  happy path + unknown key + missing file. Full suite 37/37 in ~6.5 min
  (about 20 real ccx runs).
- build123d API notes: `solid.intersect(solid)` returns ShapeList (sum
  .volume over entries); algebra-mode `fillet(edges, radius=...)` works on
  the parent solid; `Pos * Rot * Cylinder` composition for X-axis holes.

### Checkpoint 5 - 12 Dec 2026

- `app/requirements.py`: FIELD_TABLES straight from spec section 7 - common
  fields (purpose, load values and directions, max temperature, environment,
  mass limit, budget and currency) plus one table per part type (L-bracket:
  arm lengths, width, thickness range, hole count, diameters and positions,
  mounting face, load point; wishbone fields defined for checkpoint 7).
  `missing_fields` returns part_type first, then common, then type-specific.
  An unknown stated part type counts as stated (no infinite "which part?"
  loop) but fails part_type_supported. `check` rows: fields_complete,
  part_type_supported, dimensions_positive, thickness_range_ordered,
  loads_nonzero, holes_non_overlapping, holes_within_face (l_bracket only),
  load_point_on_arm, filters_consistent (absolute-zero temperature,
  negative/zero mass limit, negative price, hard names outside
  config.KNOWN_HARD_FILTERS).
- `app/intake.py`: provider behind ONE client function `_llm_client`
  (OpenAI-compatible chat endpoint over urllib; base URL/key/model/timeout
  from config env vars; clear IntakeError when unconfigured). `extract`:
  strict schema validation - exact top-level keys {part_type, purpose,
  fields, quotes}, known field keys only, typed entries (bools rejected as
  numbers), retry once then IntakeError. Every fact needs a supporting quote
  found (normalised) in the transcript, keyed per field
  ("dimensions.arm_len_v_mm", "loads.shelf_load", ...); unquoted values are
  discarded. Unit conversion in Python only: mm/cm/m for dimensions;
  direction words map to vectors; kg converts to N only after
  weight_confirmed=true, recorded as a labelled assumption; unconfirmed kg
  stays pending with an assumption note. Merge fills previous nulls and
  keeps previous loads/mounts when the new text states none; extract never
  sets confirmed. `questions`: deterministic plain-language templates per
  field, capped at MAX_QUESTIONS_PER_TURN=3.
- `app/api.py`: the five spec endpoints. Job IDs generated server-side
  (uuid hex). /api/ideas validates text (empty -> 400, oversize -> 413,
  unknown filter keys -> 400) and falls back to the form when the LLM is
  unavailable (200 + llm_error). /answers accepts a string, a list of
  strings (LLM transcript mode) or a dict (deterministic form mode, no LLM
  needed); LLM down in transcript mode -> 503 with the form hint.
  /confirm: 409 with the missing list when incomplete, 202 + background
  worker thread running pipeline.run, idempotent 202 when running/done;
  worker failures recorded as status "failed" with the error text.
  GET /api/jobs/<id> returns {status, verdict, files} with a status.json
  disk fallback for jobs left by an earlier process. File downloads:
  job-id regex, filename regex, suffix allow-list and resolved-path
  containment -> 400/404 on anything else. Per-IP sliding-window rate
  limit -> 429. In-memory registry is a documented prototype limit; public
  deployment needs auth + per-user ownership (open decision).
- Bugs caught before they shipped: `Requirements(**asdict(req))` in two
  places would have demoted Load/Mount dataclasses to plain dicts (crashing
  missing_fields) - replaced with dataclasses.replace; the quote verifier
  correctly rejected a test quote spliced from non-adjacent sentences,
  which settled the client contract on per-field quotes.
- Tests: `tests/test_requirements.py` 44 tests - 14 requirements (tables,
  realism rows, 5 contradictory-filter parametrizations), 12 intake
  (happy path, spec system prompt received, discard-unquoted,
  retry-then-raise, unknown keys, kg pending vs confirmed with
  50 x 9.80665 N, cm conversion, merge, question cap, hostile user text
  cannot confirm, unconfigured client) and 18 api (validation, form
  fallback, form mode, 409 blocking, background run polled to done, file
  download + traversal/suffix/unknown-name blocks, 429 rate limit). No
  network, no real solves (fake client + fake pipeline.run). Full suite
  81/81 in ~6.6 min.
- Environment: sandbox recycle wiped pip packages again; reinstalled
  build123d==0.14.0 gmsh flask. env.sh (vendored libGLU + MPI libs) still
  required before any gmsh import.

## Next actions (checkpoint 6)

1. `app/exporter.py`: `export_glb` (build123d export_gltf; output is in
   metres, rotated Z-up to Y-up; node names equal part IDs; stress colours
   as vertex colours from the solver mesh with a legend in MPa),
   `export_bom` (per-part mass, material, price where sourced),
   `export_report` (inputs, assumptions, sources, warnings, results,
   preliminary notice; escape all user text).
2. Wire the exporter stage into pipeline.run after results; status.json
   records the artifact paths.
3. `web/`: index.html + viewer.js + style.css - GLB via three.js, rotate,
   explode slider, part highlight, colour legend, report pane; static
   files served by the Flask app.
Done when: outputs open and match the job data; viewer rotates, explodes,
highlights and shows the report.

## Open decisions (spec section 15 - team, not builder)

Business model and pricing; filter-to-property mapping and hard-constraint
set (PROPOSED defaults kept in config); accuracy validation method; required
safety factor per use; LLM provider within free limits; who reviews results
(qualified engineer for vehicle parts).

## Rebuild note (checkpoints 6-8, 13-14 Dec 2026)

Sandbox recycles restored the repo to checkpoint 5 several times and the
checkpoint 6-8 commits were unrecoverable (not in any ref, no dangling
objects). All three checkpoints were rebuilt from the session design and
re-verified; the final build zip is the transport/recovery artifact:

- Checkpoint 6 (rebuild): exporter.py (GLB with solver-mesh stress vertex
  colours + MPa legend, built from the .inp deck so node numbering matches
  the .frd; BOM CSV; escaped HTML report with per-value sources and a
  Method section), web viewer (index.html/viewer.js/style.css: idea ->
  questions -> form fallback -> confirm -> 2 s poll -> Three.js canvas with
  stress colours, legend, explode slider, click highlight, report iframe),
  export stage wired into the pipeline, gmsh thread-safe init shim for the
  API worker, rate limit tuned for the 2 s poll.
- Checkpoint 7 (rebuild): lower wishbone per spec - fused solid (tubes,
  pivot sleeves, ball joint boss, spring tab; solid leg roots so tube
  walls never pierce sleeve walls, HXT + SecondOrderLinear meshing so ccx
  never sees a nonpositive jacobian), rule-based node sets selected from
  coordinates (cylinder_band pivots, disc spring/load faces),
  tributary-area load distribution, cylindrical pivot constraints with
  rotation free + rectangular spring-axis constraint, one solve per wheel
  load case at each mesh size, worst-case verdict, spring capacity check,
  wishbone realism rows. e2e: pass_preliminary, SF 3.47, converged.
- Checkpoint 8: README Running section, acceptance walkthrough (questions
  on the shelf-bracket idea; artifacts for a confirmed bracket; 50 kN
  overload -> fail with "safety factor 0.64 below the required 2.0";
  unsupported ideas refused politely; sources shown; no certification
  claims anywhere - all demonstrated).

## Prototype limits (state of the art, for the team)

- Linear static, one solid, one material, per spec section 10.
- The LLM intake needs ELECTI_LLM_* credentials; without them the
  structured form is the intake.
- Heavy concurrent simulations can exhaust memory (ccx killed mid-run
  leaves a header-only frd; the pipeline reports the material as blocked).
  Run large jobs one at a time or add a worker queue before public
  deployment.
- Public deployment still needs authentication and per-user job ownership
  (spec section 9 notes).
