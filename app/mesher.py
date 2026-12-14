"""STEP to second-order tetrahedra for CalculiX (spec sections 9, 10)."""

from __future__ import annotations

import logging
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


def mesh(part: Part, size_mm: float) -> Mesh:
    if not part.step_path.exists():
        raise MeshError(f"STEP file missing: {part.step_path}")
    if size_mm <= 0:
        raise MeshError("mesh size must be positive")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(str(part.step_path))
        gmsh.model.occ.synchronize()

        sets = _select_sets(part)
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
        gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 0)
        gmsh.option.setNumber("Mesh.MeshSizeMin", size_min)
        gmsh.option.setNumber("Mesh.MeshSizeMax", size_mm)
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

        LOG.info(
            "meshed %s at %.1f mm: %d nodes, %d C3D10 elements",
            part.id,
            size_mm,
            len(nodes),
            len(elements),
        )
        return Mesh(
            nodes=nodes,
            elements=elements,
            node_sets=node_sets,
            size_mm=size_mm,
        )
    finally:
        gmsh.finalize()
