"""All thresholds and paths in one place. No other module hardcodes these."""

from __future__ import annotations

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
REPO_DIR = APP_DIR.parent

SAFETY_FACTOR = 2.0        # PROPOSED
CONVERGENCE_TOL = 0.05     # PROPOSED
MESH_SIZES_MM = (8, 5, 3)  # PROPOSED, adapt to thickness
L_BRACKET_MESH_FRACTIONS = (0.75, 0.5, 0.33)  # PROPOSED, fraction of plate thickness
WISHBONE_MESH_FRACTIONS = (2.0, 1.2, 0.8)  # PROPOSED, fraction of tube wall thickness
WISHBONE_SLEEVE_LEN_MM = 20.0  # PROPOSED, pivot sleeve length along its axis
WISHBONE_TAB_LEN_MM = 30.0  # PROPOSED, spring tab protrusion above the spring mount
WISHBONE_TAB_REACH_MM = 90.0  # PROPOSED, total tab length so it fuses with the tubes
WISHBONE_LEG_SOLID_ROOT_MM = 18.0  # PROPOSED, solid leg end so it fuses cleanly with the sleeve
# coordinates may be zero or negative (positions on the frame); sizes may not
WISHBONE_COORDINATE_KEYS = frozenset(
    {
        "pivot_front_x_mm", "pivot_front_y_mm", "pivot_rear_x_mm", "pivot_rear_y_mm",
        "ball_joint_x_mm", "ball_joint_y_mm",
        "spring_mount_x_mm", "spring_mount_y_mm", "spring_mount_z_mm",
        "spring_axis_dx", "spring_axis_dy", "spring_axis_dz",
    }
)
SOLVER_TIMEOUT_S = 300

MAX_MATERIALS_TRIED = 3
MAX_QUESTIONS_PER_TURN = 3

SUPPORTED_PART_TYPES = ("beam_benchmark", "l_bracket", "lower_wishbone")
KNOWN_DIMENSION_KEYS = (
    "arm_len_v_mm", "arm_len_h_mm", "width_mm", "thickness_mm",
    "thickness_min_mm", "thickness_max_mm", "load_x_mm", "load_z_mm",
    "length_mm", "height_mm",
    "pivot_front_x_mm", "pivot_front_y_mm", "pivot_rear_x_mm", "pivot_rear_y_mm",
    "ball_joint_x_mm", "ball_joint_y_mm", "ball_joint_z_mm",
    "spring_mount_x_mm", "spring_mount_y_mm", "spring_mount_z_mm",
    "spring_axis_dx", "spring_axis_dy", "spring_axis_dz",
    "tube_od_mm", "tube_wall_mm", "spring_force_n",
)
GRAVITY_MS2 = 9.80665
KNOWN_HARD_FILTERS = frozenset(
    {"temperature", "mass", "price", "availability", "currency", "durability"}
)
MAX_INPUT_CHARS = 5000        # PROPOSED, idea and answer text size limit
RATE_LIMIT_REQUESTS = 240     # PROPOSED, per window per client IP; tuned for the 2 s UI poll
RATE_LIMIT_WINDOW_S = 60      # PROPOSED
FILE_SUFFIXES = (".json", ".step", ".frd", ".inp", ".dat", ".sta", ".cvg", ".glb", ".md")

MIN_WALL_MM = 2.0             # PROPOSED
MIN_FILLET_MM = 1.0           # PROPOSED
DEFAULT_FILLET_MM = 4.0       # PROPOSED, geometry decision per spec section 9
MIN_HOLE_EDGE_MM = 2.0        # PROPOSED, hole edge to part edge
MIN_TOOL_CLEARANCE_MM = 2.0   # PROPOSED, edge-to-edge between holes
STANDARD_DRILL_DIA_MM = (3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0)  # PROPOSED
INTERSECTION_TOL_MM3 = 1e-6   # PROPOSED
HOLE_OVERSHOOT_MM = 2.0       # PROPOSED, boolean cut overshoot per side
HOLE_REFINE_MM = 1.0          # PROPOSED, element size near hole surfaces
HOLE_REFINE_DISTMIN_MM = 2.0  # PROPOSED, full refinement radius around holes
HOLE_REFINE_DISTMAX_MM = 16.0 # PROPOSED, distance where global size takes over

JOBS_DIR = Path(os.environ.get("ELECTI_JOBS_DIR", str(REPO_DIR / "jobs")))
DATA_DIR = Path(os.environ.get("ELECTI_DATA_DIR", str(REPO_DIR / "data")))
MATERIALS_PATH = DATA_DIR / "materials.json"
FAILURES_PATH = DATA_DIR / "failures.json"

CCX_PATH = Path(
    os.environ.get("ELECTI_CCX_PATH", str(REPO_DIR / "tools" / "ccx"))
)

LLM_API_KEY = os.environ.get("ELECTI_LLM_API_KEY")
LLM_BASE_URL = os.environ.get("ELECTI_LLM_BASE_URL", "")
LLM_MODEL = os.environ.get("ELECTI_LLM_MODEL", "")
LLM_TIMEOUT_S = 30
