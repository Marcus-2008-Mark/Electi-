"""STEP to second-order tetrahedra for CalculiX (spec sections 9, 10)."""

from __future__ import annotations

import logging
import math
import signal
import threading
from pathlib import Path

import gmsh

from app import config
from app.models import Mesh, MeshError, Part

LOG = logging.getLogger(__name__)

SET_FIXED = "fixed"
SET_LOAD = "load"

_BEAM_PART_IDS = ("beam",)
_L_BRACKET_PART_IDS = ("l_bracket",)


def _face_center_x(dim_tag: tuple[int, int]) -> float:
    xmin, _, _, xmax, _, _ = gmsh.model.getBoundingBox(dim_tag[0], dim_tag[1])
    return 0.5 * (xmin + xmax)


def _flat_face_center(dim_tag: tuple[int, int], axis: int) -> tuple[float, float] | None:
    box = gmsh.model.getBoundingBox(dim_tag[0], dim_tag[1])
    lo, hi = box[2 * axis], box[2 * axis + 1]
    if hi - lo > 1e-6:
        return None
    return 0.5 * (lo + hi), lo


def _select_sets(part: Part) -> dict[str, list[int]]:
    xmin, ymin, _, xmax, ymax, _ = gmsh.model.getBoundingBox(-1, -1)
    span = max(xmax - xmin, ymax - ymin)
    if span <= 0:
        raise MeshError("imported solid has zero size")
    tol = 1e-6 * span
    faces = gmsh.model.getEntities(2)
    if part.id in _BEAM_PART_IDS:
        fixed = [t for _, t in faces if _face_center_x((2, t)) - xmin < tol]
        load = [t for _, t in faces if xmax - _face_center_x((2, t)) < tol]
    elif part.id in _L_BRACKET_PART_IDS:
        fixed = [t for _, t in faces if _face_center_x((2, t)) - xmin < tol]
        candidates: list[tuple[float, int]] = []
        for _, t in faces:
            flat = _flat_face_center((2, t), 1)
            if flat is not None and flat[0] - ymin > tol:
                candidates.append((flat[0], t))
        if not candidates:
            raise MeshError("no horizontal top face found for load region")
        lowest = min(center for center, _ in candidates)
        load = [t for center, t in candidates if center == lowest]
    else:
        raise MeshError(f"no face selection rule for part {part.id!r}")
    if not fixed or not load:
        raise MeshError("fixed or load face selection came back empty")
    return {SET_FIXED: fixed, SET_LOAD: load}


def _initialize_gmsh() -> None:
    """gmsh.initialize installs a SIGINT handler, which is only legal on the
    main thread; the API worker thread calls us, so silence the signal API."""
    if threading.current_thread() is threading.main_thread():
        gmsh.initialize()
        return
    original = signal.signal

    def _no_signal(signum, handler):  # type: ignore[no-untyped-def]
        return signal.SIG_DFL

    signal.signal = _no_signal  # type: ignore[assignment]
    try:
        gmsh.initialize()
    finally:
        signal.signal = original  # type: ignore[assignment]


def _finalize_gmsh() -> None:
    """gmsh.finalize restores the saved SIGINT handler the same way."""
    if threading.current_thread() is threading.main_thread():
        gmsh.finalize()
        return
    original = signal.signal

    def _no_signal(signum, handler):  # type: ignore[no-untyped-def]
        return signal.SIG_DFL

    signal.signal = _no_signal  # type: ignore[assignment]
    try:
        gmsh.finalize()
    finally:
        signal.signal = original  # type: ignore[assignment]


def _nodes_from_rules(
    nodes: dict[int, tuple[float, float, float]],
    rules: dict,
) -> dict[str, list[int]]:
    """Geometric node selection for parts whose restraints are not simple
    planar faces (spec section 9: selection by geometry, not face number)."""
    sets: dict[str, list[int]] = {}
    for name, rule in rules.items():
        kind = rule.get("kind")
        selected: list[int] = []
        if kind == "cylinder_band":
            px, py, pz = rule["point"]
            dx, dy, dz = rule["dir"]
            norm = math.sqrt(dx * dx + dy * dy + dz * dz)
            if norm <= 0:
                raise MeshError(f"node set rule {name!r} has a zero axis")
            dx, dy, dz = dx / norm, dy / norm, dz / norm
            radius = rule["radius"]
            half_len = rule["half_len"]
            for tag, (x, y, z) in nodes.items():
                rx, ry, rz = x - px, y - py, z - pz
                along = rx * dx + ry * dy + rz * dz
                if abs(along) > half_len:
                    continue
                radial_sq = rx * rx + ry * ry + rz * rz - along * along
                if radial_sq <= radius * radius + 1e-9:
                    selected.append(tag)
        elif kind == "disc":
            cx, cy, cz = rule["center"]
            nx, ny, nz = rule["normal"]
            norm = math.sqrt(nx * nx + ny * ny + nz * nz)
            if norm <= 0:
                raise MeshError(f"node set rule {name!r} has a zero normal")
            nx, ny, nz = nx / norm, ny / norm, nz / norm
            radius = rule["radius"]
            tol = rule["tol"]
            for tag, (x, y, z) in nodes.items():
                rx, ry, rz = x - cx, y - cy, z - cz
                off = rx * nx + ry * ny + rz * nz
                if abs(off) > tol:
                    continue
                inplane_sq = rx * rx + ry * ry + rz * rz - off * off
                if inplane_sq <= radius * radius + 1e-9:
                    selected.append(tag)
        else:
            raise MeshError(f"unknown node set rule kind {kind!r} for {name!r}")
        sets[name] = sorted(selected)
        if not sets[name]:
            raise MeshError(f"node set rule {name!r} selected no nodes")
    return sets


def _load_node_areas(
    nodes: dict[int, tuple[float, float, float]],
    load_ids: set[int],
) -> dict[int, float]:
    """Tributary area per load-face node (spec section 10: distribute loads
    over the loaded face with area weighting). Each surface triangle shares
    its area equally among its nodes."""
    if not load_ids:
        return {}
    etypes, _, enodes_flat = gmsh.model.mesh.getElements(2)
    areas: dict[int, float] = {}
    for etype, flat in zip(etypes, enodes_flat):
        if etype == 9:
            per, corners = 6, 3
        elif etype == 2:
            per, corners = 3, 3
        else:
            continue
        for start in range(0, len(flat), per):
            g = [int(n) for n in flat[start : start + per]]
            if len(g) != per or not all(n in load_ids for n in g[:corners]):
                continue
            p0, p1, p2 = nodes[g[0]], nodes[g[1]], nodes[g[2]]
            ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            cx, cy, cz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
            area = math.sqrt(cx * cx + cy * cy + cz * cz) / 2
            share = area / per
            for n in g:
                areas[n] = areas.get(n, 0.0) + share
    return areas


def mesh(part: Part, size_mm: float, node_set_rules: dict | None = None) -> Mesh:
    if not part.step_path.exists():
        raise MeshError(f"STEP file missing: {part.step_path}")
    if size_mm <= 0:
        raise MeshError("mesh size must be positive")
    _initialize_gmsh()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(part.step_path))
        gmsh.model.occ.synchronize()

        if part.id in _BEAM_PART_IDS or part.id in _L_BRACKET_PART_IDS:
            sets = _select_sets(part)
            for name, faces in sets.items():
                tag = gmsh.model.addPhysicalGroup(2, faces)
                gmsh.model.setPhysicalName(2, tag, name.upper())
        elif node_set_rules:
            sets = {}  # node sets are selected from coordinates after meshing
        else:
            raise MeshError(f"no face selection rule for part {part.id!r}")
        for name, faces in sets.items():
            tag = gmsh.model.addPhysicalGroup(2, faces)
            gmsh.model.setPhysicalName(2, tag, name.upper())

        size_min = size_mm
        if part.id in _L_BRACKET_PART_IDS:
            hole_faces = [
                t
                for _, t in gmsh.model.getEntities(2)
                if gmsh.model.getType(2, t) == "Cylinder"
            ]
            if hole_faces:
                LOG.info("refining mesh near %d hole surface(s)", len(hole_faces))
                field = gmsh.model.mesh.field
                distance = field.add("Distance")
                field.setNumbers(distance, "SurfacesList", hole_faces)
                threshold = field.add("Threshold")
                field.setNumber(threshold, "InField", distance)
                size_min = min(size_mm, config.HOLE_REFINE_MM)
                field.setNumber(threshold, "SizeMin", size_min)
                field.setNumber(threshold, "SizeMax", size_mm)
                field.setNumber(threshold, "DistMin", config.HOLE_REFINE_DISTMIN_MM)
                field.setNumber(threshold, "DistMax", config.HOLE_REFINE_DISTMAX_MM)
                field.setAsBackgroundMesh(threshold)

        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        # SecondOrderLinear places midside nodes exactly at edge midpoints:
        # every C3D10 stays straight-sided, so ccx never sees a nonpositive
        # jacobian on fuse-seam slivers. Curved surfaces become slightly
        # faceted (sag ~ size^2 / (8 * radius), e.g. 0.09 mm at 3 mm on a
        # 12.5 mm bore) - accepted for a preliminary estimate.
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
        gmsh.option.setNumber("Mesh.MeshSizeMin", size_min)
        gmsh.option.setNumber("Mesh.MeshSizeMax", size_mm)
        gmsh.option.setNumber("Mesh.Algorithm3D", 10)  # HXT: fewer slivers on fuse seams
        gmsh.option.setNumber("Mesh.Optimize", 1)
        gmsh.option.setNumber("Mesh.OptimizeThreshold", 0.5)
        gmsh.model.mesh.generate(3)

        node_tags, coords_flat, _ = gmsh.model.mesh.getNodes()
        nodes: dict[int, tuple[float, float, float]] = {
            int(tag): (
                coords_flat[3 * i],
                coords_flat[3 * i + 1],
                coords_flat[3 * i + 2],
            )
            for i, tag in enumerate(node_tags)
        }

        etypes, _, enodes_flat = gmsh.model.mesh.getElements(3)
        elements: list[tuple[int, ...]] = []
        for etype, flat in zip(etypes, enodes_flat):
            if etype == 11:
                per = 10
            else:
                raise MeshError(f"unexpected 3D element type {etype}, expected 11")
            for start in range(0, len(flat), per):
                g = [int(n) for n in flat[start : start + per]]
                if len(g) != per:
                    raise MeshError("truncated element in gmsh output")
                ccx_nodes = g[:8] + [g[9], g[8]]
                elements.append(tuple(ccx_nodes))
        if not elements:
            raise MeshError("mesh contains no 10-node tetrahedra")

        node_sets: dict[str, list[int]] = {}
        physical = gmsh.model.getPhysicalGroups(2)
        for name in (SET_FIXED, SET_LOAD):
            if not any(gmsh.model.getPhysicalName(d, t) == name.upper() for d, t in physical):
                continue
            set_tag = next(
                t
                for d, t in physical
                if gmsh.model.getPhysicalName(d, t) == name.upper()
            )
            tags: list[int] = []
            for entity in gmsh.model.getEntitiesForPhysicalGroup(2, set_tag):
                entity_nodes, _, _ = gmsh.model.mesh.getNodes(
                    2, entity, includeBoundary=True
                )
                tags.extend(int(t) for t in entity_nodes)
            node_sets[name] = sorted(set(tags))

        if node_set_rules:
            node_sets.update(_nodes_from_rules(nodes, node_set_rules))

        load_areas = _load_node_areas(nodes, set(node_sets.get(SET_LOAD, ())))

        for name, ids in node_sets.items():
            if not ids:
                raise MeshError(f"node set {name!r} is empty")

        referenced = {n for elem in elements for n in elem}
        nodes = {tag: xyz for tag, xyz in nodes.items() if tag in referenced}
        node_sets = {
            name: [n for n in ids if n in referenced]
            for name, ids in node_sets.items()
        }
        for name, ids in node_sets.items():
            if not ids:
                raise MeshError(f"node set {name!r} lost all nodes after filtering")

        load_areas = {n: a for n, a in load_areas.items() if n in referenced}
        LOG.info(
            "meshed %s at %.1f mm: %d nodes, %d C3D10 elements (load-face area %.1f mm2)",
            part.id,
            size_mm,
            len(nodes),
            len(elements),
            sum(load_areas.values()),
        )
        return Mesh(
            nodes=nodes,
            elements=elements,
            node_sets=node_sets,
            size_mm=size_mm,
            load_node_area_mm2=load_areas,
        )
    finally:
        _finalize_gmsh()
