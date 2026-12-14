"""Job deliverables: GLB viewer model, BOM CSV and HTML report (spec section 9).

The GLB geometry comes from the solver's own .inp deck, so node numbering
matches the .frd stress file exactly; every stress vertex colour therefore
maps to the solved node. Sources are shown next to every material value.
"""

from __future__ import annotations

import csv
import html
import json
import logging
import math
import struct
from pathlib import Path

from app.models import (
    CheckResult,
    Material,
    Requirements,
    SimResult,
    Source,
)

LOG = logging.getLogger(__name__)

_RAMP = [
    (0.0, 0.2, 1.0),
    (0.0, 1.0, 1.0),
    (0.0, 1.0, 0.1),
    (1.0, 1.0, 0.0),
    (1.0, 0.05, 0.0),
]
_RAMP_HEX = ["#0033ff", "#00ffff", "#00ff1a", "#ffff00", "#ff0d00"]

_NOTICE = (
    "Linear static analysis of one solid, one material. Results are "
    "preliminary engineering estimates and never a statement that a part "
    "is safe. A qualified engineer must review before any real use."
)

_METHOD_NOTES = {
    "beam_benchmark": (
        "Simply supported beam. The load is applied equally per node over the "
        "load face - the one exception allowed by the method (deflection "
        "benchmark). Three mesh sizes, converged when deflection and stress "
        "change by less than 5% between the last two."
    ),
    "l_bracket": (
        "Mounting holes are fully clamped. The load is distributed over the "
        "load face with area weighting. Three mesh sizes; convergence at less "
        "than 5% change between the last two."
    ),
    "lower_wishbone": (
        "Pivot sleeves are pinned radially and axially with rotation about "
        "the pivot axis left free (cylindrical constraints); the spring tab "
        "resists motion along the spring axis only. Each stated wheel load "
        "case is solved separately and distributed over the ball joint boss "
        "face with area weighting; the verdict is the worst case."
    ),
}

# tet corner faces, kept as sorted node triples for boundary detection
_TET_FACES = ((0, 1, 2), (0, 3, 1), (1, 3, 2), (2, 3, 0))


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def _ramp_colour(t: float) -> tuple[float, float, float]:
    t = min(max(t, 0.0), 1.0)
    scaled = t * (len(_RAMP) - 1)
    index = min(int(scaled), len(_RAMP) - 2)
    frac = scaled - index
    low, high = _RAMP[index], _RAMP[index + 1]
    return tuple(low[i] + (high[i] - low[i]) * frac for i in range(3))


def _inp_mesh(inp: Path) -> tuple[dict[int, tuple[float, float, float]], list[tuple[int, ...]]]:
    """Read nodes and C3D10 elements back from the solver deck. The deck was
    written from the mesh, so its numbering is the frd numbering."""
    nodes: dict[int, tuple[float, float, float]] = {}
    elements: list[tuple[int, ...]] = []
    mode = ""
    for raw in inp.read_text().splitlines():
        line = raw.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("*NODE"):
            mode = "node"
            continue
        if upper.startswith("*ELEMENT"):
            mode = "elem"
            continue
        if upper.startswith("*"):
            mode = ""
            continue
        parts = [p.strip() for p in line.split(",") if p.strip()]
        if mode == "node" and len(parts) >= 4:
            nodes[int(parts[0])] = (
                float(parts[1]),
                float(parts[2]),
                float(parts[3]),
            )
        elif mode == "elem" and len(parts) >= 11:
            elements.append(tuple(int(p) for p in parts[1:11]))
    if not nodes or not elements:
        raise ValueError(f"no nodes/elements parsed from {inp}")
    return nodes, elements


def _boundary_triangles(elements: list[tuple[int, ...]]) -> list[tuple[int, int, int]]:
    counts: dict[tuple[int, int, int], int] = {}
    for element in elements:
        corners = element[:4]
        for face in _TET_FACES:
            key = tuple(sorted(corners[i] for i in face))
            counts[key] = counts.get(key, 0) + 1
    boundary = [key for key, count in counts.items() if count == 1]
    if not boundary:
        raise ValueError("tet mesh has no boundary faces")
    return boundary


def export_glb(parts: list, result: SimResult, job: Path) -> Path:
    """Write <part_id>.glb: solver mesh with per-node von Mises colours.

    glTF 2.0 with one node per part; node translation is the explode
    direction (centroid-based, zero for a single fused part). The legend
    travels in asset.extras.electi; part facts for the click highlight in
    node.extras.
    """
    from app import results as results_mod

    part = parts[0]
    case = result.frd_path.stem
    inp = job / f"{case}.inp"
    if not inp.exists():
        raise ValueError(f"solver deck missing: {inp}")
    nodes, elements = _inp_mesh(inp)
    frd = results_mod.read_frd(result.frd_path)
    vm_per_node = {
        node: results_mod.von_mises(s) for node, s in frd.stress_mpa.items()
    }
    vmax = result.max_vm_mpa or max(vm_per_node.values())
    if vmax <= 0:
        vmax = 1.0

    triangles = _boundary_triangles(elements)
    node_ids = sorted(nodes)
    local = {tag: index for index, tag in enumerate(node_ids)}
    positions = [coord for tag in node_ids for coord in nodes[tag]]
    colours = []
    for tag in node_ids:
        r, g, b = _ramp_colour(vm_per_node.get(tag, 0.0) / vmax)
        colours.extend((r, g, b))
    indices = []
    for tri in triangles:
        indices.extend((local[tri[0]], local[tri[1]], local[tri[2]]))

    def pack(values: list[float]) -> bytes:
        return struct.pack(f"<{len(values)}f", *values)

    def pack_indices(values: list[int]) -> bytes:
        return struct.pack(f"<{len(values)}I", *values)

    pos_bin = pack(positions)
    col_bin = pack(colours)
    idx_bin = pack_indices(indices)

    xs = [nodes[tag][0] for tag in node_ids]
    ys = [nodes[tag][1] for tag in node_ids]
    zs = [nodes[tag][2] for tag in node_ids]
    pad = lambda data: data + b"\x00" * ((4 - len(data) % 4) % 4)  # noqa: E731

    bin_data = pad(pos_bin) + pad(col_bin) + pad(idx_bin)
    pos_view = {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bin), "target": 34962}
    col_view = {
        "buffer": 0,
        "byteOffset": len(pad(pos_bin)),
        "byteLength": len(col_bin),
        "target": 34962,
    }
    idx_view = {
        "buffer": 0,
        "byteOffset": len(pad(pos_bin)) + len(pad(col_bin)),
        "byteLength": len(idx_bin),
        "target": 34963,
    }

    centroid = (
        sum(xs) / len(xs),
        sum(ys) / len(ys),
        sum(zs) / len(zs),
    )
    explode_scale = max(
        math.dist((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))) / 8.0,
        1.0,
    )
    direction = [
        round(centroid[0] * explode_scale / max(abs(centroid[0]) + 1e-9, 1.0), 6),
        round(centroid[1] * explode_scale / max(abs(centroid[1]) + 1e-9, 1.0), 6),
        round(centroid[2] * explode_scale / max(abs(centroid[2]) + 1e-9, 1.0), 6),
    ] if len(parts) > 1 else [0.0, 0.0, 0.0]

    gltf = {
        "asset": {
            "version": "2.0",
            "extras": {
                "electi": {
                    "stress_legend": {
                        "measure": "von Mises",
                        "unit": "MPa",
                        "min_mpa": 0.0,
                        "max_mpa": float(vmax),
                        "ramp": _RAMP_HEX,
                    },
                    "max_displacement_mm": float(result.max_disp_mm or 0.0),
                    "verdict": result.verdict,
                }
            },
        },
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [
            {
                "name": part.id,
                "mesh": 0,
                "translation": direction,
                "extras": {
                    "part": {
                        "name": part.name,
                        "material_id": part.material_id,
                        "mass_kg": round(part.mass_kg, 6),
                        "volume_mm3": round(part.volume_mm3, 3),
                    }
                },
            }
        ],
        "meshes": [
            {
                "name": part.id,
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "COLOR_0": 1},
                        "indices": 2,
                        "material": 0,
                        "mode": 4,
                    }
                ],
            }
        ],
        "materials": [
            {
                "name": "stress",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
                    "metallicFactor": 0.1,
                    "roughnessFactor": 0.55,
                },
                "doubleSided": True,
            }
        ],
        "buffers": [{"byteLength": len(bin_data)}],
        "bufferViews": [pos_view, col_view, idx_view],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(node_ids),
                "type": "VEC3",
                "min": [min(xs), min(ys), min(zs)],
                "max": [max(xs), max(ys), max(zs)],
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": len(node_ids),
                "type": "VEC3",
            },
            {
                "bufferView": 2,
                "componentType": 5125,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
    }

    json_data = json.dumps(gltf, separators=(",", ":")).encode()
    # GLB spec: the JSON chunk is padded with spaces, the BIN chunk with NULs
    json_bin = json_data + b" " * ((4 - len(json_data) % 4) % 4)
    total = 12 + 8 + len(json_bin) + 8 + len(bin_data)
    out = job / f"{part.id}.glb"
    with out.open("wb") as handle:
        handle.write(struct.pack("<III", 0x46546C67, 2, total))
        handle.write(struct.pack("<II", len(json_bin), 0x4E4F534A))
        handle.write(json_bin)
        handle.write(struct.pack("<II", len(bin_data), 0x004E4942))
        handle.write(bin_data)
    LOG.info("wrote %s (%d nodes, %d triangles)", out, len(node_ids), len(triangles))
    return out


def export_bom(parts: list, job: Path) -> Path:
    out = job / "bom.csv"
    with out.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["part_id", "part_name", "material_id", "quantity", "volume_mm3", "mass_kg"]
        )
        for part in parts:
            writer.writerow(
                [
                    part.id,
                    part.name,
                    part.material_id,
                    1,
                    f"{part.volume_mm3:.1f}",
                    f"{part.mass_kg:.6f}",
                ]
            )
    LOG.info("wrote %s (%d rows)", out, len(parts))
    return out


def _sources_rows(sources: list[Source]) -> str:
    if not sources:
        return "<tr><td colspan='3'>no source recorded</td></tr>"
    return "".join(
        "<tr>"
        f"<td>{_esc(s.title)}</td>"
        f"<td><a href='{_esc(s.reference)}'>{_esc(s.reference)}</a></td>"
        f"<td>{_esc(s.checked_on)}</td>"
        "</tr>"
        for s in sources
    )


def export_report(
    req: Requirements,
    mat: Material,
    checks: list[CheckResult],
    result: SimResult,
    job: Path,
) -> Path:
    dims = ", ".join(f"{key}={value:g}" for key, value in sorted(req.dimensions.items()))
    loads = "; ".join(
        f"{load.name}: ({', '.join(f'{c:g}' for c in load.force_n)}) N at {load.at}"
        for load in req.loads
    )
    mounts = (
        "; ".join(
            f"{m.name}: d{m.diameter_mm:g} mm at {tuple(round(v, 2) for v in m.position_mm)} ({m.restraint})"
            for m in req.mounts
        )
        or "none"
    )
    checks_rows = "".join(
        "<tr>"
        f"<td>{_esc(c.name)}</td>"
        f"<td class='{_esc(c.status)}'>{_esc(c.status)}</td>"
        f"<td>{_esc(c.message)}</td>"
        f"<td>{_esc(c.value if c.value is not None else '-')}</td>"
        f"<td>{_esc(c.limit if c.limit is not None else '-')}</td>"
        "</tr>"
        for c in checks
    )
    source_rows = _sources_rows(mat.sources)
    report = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Electi report - {_esc(req.part_type)}</title>
<style>
body {{ font-family: system-ui, sans-serif; max-width: 860px; margin: 0 auto; padding: 1rem; color: #e8e8ea; background: #14161c; }}
h1, h2, h3 {{ color: #4da3ff; }}
table {{ border-collapse: collapse; width: 100%; }}
td, th {{ border: 1px solid #3a3f4b; padding: 0.35rem 0.5rem; text-align: left; }}
.notice {{ background: #3a3416; border: 1px solid #8a7d2a; padding: 0.6rem 0.8rem; border-radius: 6px; }}
.pass {{ color: #39c26d; }} .fail {{ color: #ff5d4d; }} .warning {{ color: #ffb020; }}
</style></head><body>
<div class="notice">{_esc(_NOTICE)}</div>
<h1>Electi report - {_esc(req.part_type)}</h1>
<h2>Verdict</h2>
<p><b>{_esc(result.verdict)}</b>
 | safety factor {_esc(round(result.safety_factor, 2)) if result.safety_factor else 'n/a'}
 | max von Mises {_esc(round(result.max_vm_mpa, 1)) if result.max_vm_mpa else 'n/a'} MPa
 | max displacement {_esc(round(result.max_disp_mm, 4)) if result.max_disp_mm else 'n/a'} mm
 | converged: {_esc(result.converged)}</p>
<h3>Reasons and notes</h3><ul>
{''.join('<li>' + _esc(r) + '</li>' for r in result.reasons) or '<li>none</li>'}
</ul>
<h2>Method</h2>
<p>{_esc(_METHOD_NOTES.get(req.part_type, "Linear static analysis at three mesh sizes."))}</p>
<h2>Inputs (as stated by the user)</h2>
<p>Purpose: {_esc(req.purpose or 'not stated')}<br>
Environment: {_esc(req.environment or 'not stated')}<br>
Limits: max temperature {_esc(req.max_temp_c)} &deg;C, mass limit {_esc(req.mass_limit_kg)} kg, budget {_esc(req.budget)} {_esc(req.currency or '')}<br>
Loads: {_esc(loads or 'none')}<br>
Dimensions: {_esc(dims or 'none')}<br>
Mounts: {_esc(mounts)}</p>
<h2>Material: {_esc(mat.name)}</h2>
<table><tr><th>Property</th><th>Value</th></tr>
<tr><td>Density</td><td>{_esc(mat.density_kg_m3)} kg/m3</td></tr>
<tr><td>Young's modulus</td><td>{_esc(mat.youngs_mpa)} MPa</td></tr>
<tr><td>Poisson ratio</td><td>{_esc(mat.poisson)}</td></tr>
<tr><td>Yield strength</td><td>{_esc(mat.yield_mpa)} MPa</td></tr>
<tr><td>Max service temperature</td><td>{_esc(mat.max_temp_c)} &deg;C</td></tr>
<tr><td>Price</td><td>{_esc(mat.price_per_kg)} {_esc(mat.currency)} / kg ({_esc(mat.availability)})</td></tr>
</table>
<h3>Sources</h3>
<table><tr><th>Title</th><th>Reference</th><th>Checked on</th></tr>
{source_rows}
</table>
<h2>Checks</h2>
<table><tr><th>Check</th><th>Status</th><th>Message</th><th>Value</th><th>Limit</th></tr>
{checks_rows}
</table>
<h2>Bill of materials</h2>
<p>See bom.csv next to this report. The STEP model and the 3D viewer model (.glb)
in this job folder carry the same part.</p>
</body></html>
"""
    out = job / "report.html"
    out.write_text(report)
    LOG.info("wrote %s (%d checks, verdict %s)", out, len(checks), result.verdict)
    return out
