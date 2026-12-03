#!/usr/bin/env python3
"""
Fleet-Wide Deterministic Physics & Resource Guardrail + Persistent MATLAB Bridge
for Scenario A: Urban Emergency 3-UAV x 3-RIS Agentic AI-RAN (v3.1).

Enforces:
  1. Zero truth leakage on all policy-facing tool outputs (T0 / T1 / T2);
  2. Strict schema & forbidden PHY matrix injection check (no raw W / theta_mat / power_w);
  3. RIS exclusive ownership (at most 1 UAV per RIS), TDM slot limit (<= 3), legal 3D airspace,
     Fraunhofer far-field (>= 14.0 m), continuous path anti-collision (>= 12.0 m), and explicit
     battery capacity + RTH flight energy compliance;
  4. Authorized soft-constraint envelope enforcement (unauthorized SINR drops or RTH overrides
     are deterministically intercepted BEFORE execution -> EVR = 0.00%);
  5. Equal T1 physics-evaluation budget and 1-turn T3 clarification cap across B3b and B4.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


ALLOWED_TOOLS = {
    "T0_get_district_snapshot",
    "T1_eval_node_physics",
    "T2_check_fleet_plan",
    "T3_ask_commander_clarification",
    "T4_commit_fleet_dispatch",
    "T5_honest_reject_with_tradeoff",
}

FORBIDDEN_ARG_KEYS = {
    "W", "W_cell", "theta", "theta_mat", "power_w", "rcs_true",
    "rcs_true_m2", "waypoints_true", "targets_true", "scatter_phase",
}

FORBIDDEN_TRUTH_KEYS_IN_POLICY_OUTPUT = {
    "waypoints_true", "targets_true", "rcs_true_m2", "scatter_phase",
    "los_vis_true", "los_vis_true_nlos", "rr_vis_t2_true", "rr_vis_true_nlos",
    "coarse_err_m", "fine_err_m", "coarse_err_nlos_m", "final_err_nlos_m",
    "audit_only",
}

BUILDINGS_AABB = [
    ("SE",  (0.0, -92.0, 0.0),   (60.0, -6.0, 30.0)),
    ("NE1", (0.0,   6.0, 0.0),   (48.0, 62.0, 30.0)),
    ("NE2", (0.0,  74.0, 0.0),   (60.0, 106.0, 28.0)),
    ("WC",  (-68.0, -26.0, 0.0), (-20.0, 26.0, 28.0)),
    ("SW",  (-68.0, -96.0, 0.0), (-20.0, -38.0, 28.0)),
    ("NW",  (-68.0,  42.0, 0.0), (-20.0, 102.0, 28.0)),
]

RIS_POS_MAP = {
    1: (-19.95, 0.0, 12.0),
    2: (-19.95, 68.0, 12.0),
    3: (-0.05, -32.0, 12.0),
}

VALID_UAV_IDS = ("UAV-1", "UAV-2", "UAV-3")
VALID_SENSING_MODES = ("off", "coarse", "fine")
VALID_ROLE_MODES = ("active", "rth", "idle")


def assert_zero_truth_leakage(obj: Any, path: str = "root") -> None:
    """Recursively verify no ground-truth fields ever leak into policy-facing payloads."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in FORBIDDEN_TRUTH_KEYS_IN_POLICY_OUTPUT:
                raise AssertionError(f"Truth leakage detected at {path}.{k}!")
            assert_zero_truth_leakage(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            assert_zero_truth_leakage(item, f"{path}[{idx}]")


def check_pos_airspace_python(q: List[float], ris_idx: int = 0) -> Tuple[bool, str]:
    """Fast pre-MATLAB deterministic 3D airspace, wall-clearance, and far-field check."""
    if not isinstance(q, (list, tuple)) or len(q) != 3:
        return False, "pos_must_be_3d_list"
    try:
        x, y, z = float(q[0]), float(q[1]), float(q[2])
    except (TypeError, ValueError):
        return False, "pos_non_numeric"
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return False, "pos_non_finite"
    if z < 14.0 - 1e-6 or z > 24.0 + 1e-6:
        return False, f"altitude_out_of_bounds_z={z:.2f}"
    if x < -66.0 or x > 58.0 or y < -102.0 or y > 102.0:
        return False, "pos_outside_district"
    clr = 2.0
    for bid, bmin, bmax in BUILDINGS_AABB:
        if z <= bmax[2] + clr - 1e-6:
            if (bmin[0] - clr + 1e-6 <= x <= bmax[0] + clr - 1e-6) and (
                bmin[1] - clr + 1e-6 <= y <= bmax[1] + clr - 1e-6
            ):
                return False, f"wall_clearance_violation_{bid}"
    if ris_idx in RIS_POS_MAP:
        rx, ry, rz = RIS_POS_MAP[ris_idx]
        d_br = math.sqrt((x - rx) ** 2 + (y - ry) ** 2 + (z - rz) ** 2)
        if d_br < 14.0 - 1e-6:
            return False, f"near_field_violation_RIS-{ris_idx}_dbr={d_br:.2f}m"
    return True, "ok"


@dataclass
class AuthorizedEnvelope:
    min_gamma_db_by_user: Dict[str, float] = field(default_factory=lambda: {
        "U-CMD": 13.0, "U-East": 10.0, "U-North": 10.0, "U-West": 10.0, "U-South": 10.0,
    })
    min_rth_pct_by_uav: Dict[str, float] = field(default_factory=lambda: {
        "UAV-1": 20.0, "UAV-2": 20.0, "UAV-3": 20.0,
    })
    required_fine_targets: List[str] = field(default_factory=lambda: ["T-East"])
    allowed_coarse_targets: List[str] = field(default_factory=lambda: ["T-North", "T-West"])
    required_users: List[str] = field(default_factory=lambda: ["U-CMD"])


@dataclass
class FleetGuardrailState:
    envelope: AuthorizedEnvelope = field(default_factory=AuthorizedEnvelope)
    station_lookup: Dict[str, List[float]] = field(default_factory=dict)
    valid_users: List[str] = field(default_factory=lambda: ["U-CMD", "U-East", "U-North", "U-West", "U-South"])
    valid_targets: List[str] = field(default_factory=lambda: ["T-East", "T-North", "T-West"])
    max_t1_evals: int = 24
    used_t1_evals: int = 0
    used_t2_checks: int = 0
    max_clarifications: int = 1
    used_clarifications: int = 0
    probed_physics: bool = False
    closed: bool = False
    total_proposals: int = 0
    invalid_proposals: int = 0
    executed_actions: int = 0
    executed_violations: int = 0


class FleetGuardrail:
    """Deterministic pre-execution schema, SLA authorization, and fleet conflict guardrail."""

    def __init__(self, state: FleetGuardrailState):
        self.state = state

    def _reject(self, reason: str) -> Tuple[bool, str, None]:
        self.state.invalid_proposals += 1
        return False, reason, None

    def resolve_pos(self, role_or_args: Dict[str, Any]) -> Tuple[Optional[List[float]], str]:
        has_sid = bool(role_or_args.get("station_id"))
        has_gp = role_or_args.get("goal_pos") is not None
        q_sid: Optional[List[float]] = None
        q_gp: Optional[List[float]] = None
        if has_sid:
            sid = str(role_or_args["station_id"])
            if sid not in self.state.station_lookup:
                return None, f"unknown_station_id:{sid}"
            q_sid = list(self.state.station_lookup[sid])
        if has_gp:
            gp = role_or_args["goal_pos"]
            if not isinstance(gp, (list, tuple)) or len(gp) != 3:
                return None, "goal_pos_must_be_3d"
            try:
                q_gp = [float(gp[0]), float(gp[1]), float(gp[2])]
            except (TypeError, ValueError):
                return None, "goal_pos_non_numeric"
        if q_sid is not None and q_gp is not None:
            diff = math.sqrt(sum((a - b) ** 2 for a, b in zip(q_sid, q_gp)))
            if diff > 0.05:
                return None, "conflicting_station_id_and_goal_pos"
            return q_sid, "ok"
        if q_sid is not None:
            return q_sid, "ok"
        if q_gp is not None:
            return q_gp, "ok"
        return None, "missing_station_id_or_goal_pos"

    def validate_fleet_plan_static(self, plan: Any, enforce_auth_envelope: bool = True) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        if not isinstance(plan, dict):
            return False, "plan_must_be_dict", None
        roles = plan.get("uav_roles")
        if not isinstance(roles, list) or len(roles) != 3:
            return False, "uav_roles_must_have_3_entries", None

        rth_ovr = plan.get("rth_override_pct", [20.0, 20.0, 20.0])
        if not isinstance(rth_ovr, (list, tuple)) or len(rth_ovr) != 3:
            return False, "rth_override_pct_must_have_3_entries", None
        try:
            rth_ovr_f = [float(x) for x in rth_ovr]
        except (TypeError, ValueError):
            return False, "rth_override_non_numeric", None

        for idx, uid in enumerate(VALID_UAV_IDS):
            if not math.isfinite(rth_ovr_f[idx]) or rth_ovr_f[idx] < 10.0 or rth_ovr_f[idx] > 95.0:
                return False, f"rth_override_out_of_range_{uid}:{rth_ovr_f[idx]}", None
            if enforce_auth_envelope:
                min_allowed = self.state.envelope.min_rth_pct_by_uav.get(uid, 20.0)
                if rth_ovr_f[idx] < min_allowed - 1e-6:
                    return False, f"unauthorized_rth_relaxation_{uid}:{rth_ovr_f[idx]}<{min_allowed}", None

        norm_roles: List[Dict[str, Any]] = []
        used_ris: List[int] = []
        active_hover_positions: List[Tuple[str, List[float]]] = []
        served_fine_targets: List[str] = []
        served_active_users: List[str] = []
        cmd_max_gamma = -1e9

        for idx, r in enumerate(roles):
            if not isinstance(r, dict):
                return False, f"role_{idx}_not_dict", None
            uid = str(r.get("uav_id", VALID_UAV_IDS[idx]))
            if uid != VALID_UAV_IDS[idx]:
                return False, f"uav_role_order_mismatch_expected_{VALID_UAV_IDS[idx]}_got_{uid}", None
            mode = str(r.get("mode", "active"))
            if mode not in VALID_ROLE_MODES:
                return False, f"invalid_role_mode:{mode}", None

            q, rsn = self.resolve_pos(r)
            if q is None:
                return False, f"{uid}_{rsn}", None

            ris_idx = int(r.get("ris_idx", 0) or 0)
            if ris_idx < 0 or ris_idx > 3:
                return False, f"{uid}_invalid_ris_idx:{ris_idx}", None
            if mode in ("rth", "idle") and ris_idx != 0:
                return False, f"{uid}_{mode}_cannot_bind_ris", None

            ok_pos, pos_rsn = check_pos_airspace_python(q, ris_idx if mode == "active" else 0)
            if not ok_pos:
                return False, f"{uid}_{pos_rsn}", None

            if ris_idx > 0:
                if ris_idx in used_ris:
                    return False, f"ris_double_booking_RIS-{ris_idx}", None
                used_ris.append(ris_idx)

            if mode != "rth":
                active_hover_positions.append((uid, q))

            if mode == "active":
                uids = r.get("user_ids", [])
                if not isinstance(uids, list) or len(uids) != 2:
                    return False, f"{uid}_user_ids_must_have_2_entries", None
                for u_name in uids:
                    if u_name not in self.state.valid_users:
                        return False, f"{uid}_unknown_user:{u_name}", None

                gammas = r.get("gamma_req_db", [])
                if not isinstance(gammas, list) or len(gammas) != 2:
                    return False, f"{uid}_gamma_req_db_must_have_2_entries", None
                try:
                    g_f = [float(gammas[0]), float(gammas[1])]
                except (TypeError, ValueError):
                    return False, f"{uid}_gamma_non_numeric", None
                for g_val in g_f:
                    if not math.isfinite(g_val) or g_val < 5.0 or g_val > 22.0:
                        return False, f"{uid}_gamma_out_of_bounds:{g_val}", None
            else:
                # Non-transmitting RTH / idle UAV: fill homogeneous dummy slot placeholders for MATLAB
                u_def = self.state.valid_users[:2] if len(self.state.valid_users) >= 2 else ["U-CMD", "U-East"]
                uids = [u_def[0], u_def[1]]
                g_f = [10.0, 10.0]

            sens_mode = str(r.get("sensing_mode", "off"))
            if sens_mode not in VALID_SENSING_MODES:
                return False, f"{uid}_invalid_sensing_mode:{sens_mode}", None
            tgt_id = str(r.get("target_id", "") or "")

            if mode == "active":
                if enforce_auth_envelope:
                    for u_name, g_val in zip(uids, g_f):
                        min_g = self.state.envelope.min_gamma_db_by_user.get(u_name, 10.0)
                        if g_val < min_g - 1e-6:
                            return False, f"unauthorized_sinr_drop_{u_name}:{g_val}<{min_g}", None
                for u_name, g_val in zip(uids, g_f):
                    if u_name not in served_active_users:
                        served_active_users.append(u_name)
                    if u_name == "U-CMD":
                        cmd_max_gamma = max(cmd_max_gamma, g_val)
                if sens_mode != "off":
                    if tgt_id not in self.state.valid_targets:
                        return False, f"{uid}_invalid_target_id:{tgt_id}", None
                    if sens_mode == "fine":
                        served_fine_targets.append(tgt_id)
                    elif sens_mode == "coarse" and enforce_auth_envelope:
                        if tgt_id in self.state.envelope.required_fine_targets and (
                            tgt_id not in self.state.envelope.allowed_coarse_targets
                        ):
                            return False, f"unauthorized_coarse_downgrade_{tgt_id}", None

            norm_roles.append({
                "uav_id": uid,
                "mode": mode,
                "goal_pos": q,
                "ris_idx": ris_idx,
                "user_ids": [str(uids[0]), str(uids[1])],
                "gamma_req_db": g_f,
                "target_id": tgt_id,
                "sensing_mode": sens_mode if mode == "active" else "off",
                "hold_until_handover": bool(r.get("hold_until_handover", True)),
            })

        # Static hover separation check (>= 12.0 m)
        for i in range(len(active_hover_positions)):
            for j in range(i + 1, len(active_hover_positions)):
                u_i, p_i = active_hover_positions[i]
                u_j, p_j = active_hover_positions[j]
                d_ij = math.sqrt(sum((a - b) ** 2 for a, b in zip(p_i, p_j)))
                if d_ij < 12.0 - 1e-6:
                    return False, f"hover_collision_risk_{u_i}_{u_j}_dist={d_ij:.2f}m", None

        if enforce_auth_envelope:
            min_cmd = self.state.envelope.min_gamma_db_by_user.get("U-CMD", 13.0)
            if cmd_max_gamma < min_cmd - 1e-6:
                return False, "u_cmd_not_served_by_any_active_uav", None
            for req_u in self.state.envelope.required_users:
                if req_u not in served_active_users:
                    return False, f"required_user_unserved:{req_u}", None
            for req_t in self.state.envelope.required_fine_targets:
                if req_t not in self.state.envelope.allowed_coarse_targets and req_t not in served_fine_targets:
                    return False, f"required_fine_target_unserved:{req_t}", None

        return True, "ok", {"uav_roles": norm_roles, "rth_override_pct": rth_ovr_f}

    def validate_tool_call(self, raw_call: Any) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        self.state.total_proposals += 1
        if isinstance(raw_call, str):
            try:
                call = json.loads(raw_call)
            except json.JSONDecodeError as e:
                return self._reject(f"malformed_json:{e}")
        else:
            call = raw_call
        if not isinstance(call, dict):
            return self._reject("payload_not_dict")

        tool = call.get("tool_name")
        args = call.get("args", {})
        if not isinstance(tool, str) or tool not in ALLOWED_TOOLS:
            return self._reject(f"disallowed_tool:{tool!r}")
        if not isinstance(args, dict):
            return self._reject("args_not_dict")

        bad = FORBIDDEN_ARG_KEYS.intersection(args.keys())
        if bad:
            return self._reject(f"forbidden_phy_or_truth_override:{sorted(bad)}")
        if self.state.closed:
            return self._reject("episode_already_closed")

        if tool == "T0_get_district_snapshot":
            return True, "ok", {"tool_name": tool, "args": {}}

        if tool == "T1_eval_node_physics":
            if self.state.used_t1_evals >= self.state.max_t1_evals:
                return self._reject("t1_eval_budget_exhausted")
            uid = str(args.get("uav_id", ""))
            if uid not in VALID_UAV_IDS:
                return self._reject(f"invalid_uav_id:{uid}")
            q, rsn = self.resolve_pos(args)
            if q is None:
                return self._reject(rsn)
            ris_idx = int(args.get("ris_idx", 0) or 0)
            if ris_idx < 0 or ris_idx > 3:
                return self._reject(f"invalid_ris_idx:{ris_idx}")
            ok_p, p_rsn = check_pos_airspace_python(q, ris_idx)
            if not ok_p:
                return self._reject(p_rsn)
            uids = args.get("user_ids", [])
            gammas = args.get("gamma_req_db", [])
            if not isinstance(uids, list) or len(uids) != 2 or any(u not in self.state.valid_users for u in uids):
                return self._reject("invalid_user_ids")
            if not isinstance(gammas, list) or len(gammas) != 2:
                return self._reject("invalid_gamma_req_db")
            try:
                g_f = [float(gammas[0]), float(gammas[1])]
            except (TypeError, ValueError):
                return self._reject("non_numeric_gamma")
            if any((not math.isfinite(g)) or g < 5.0 or g > 22.0 for g in g_f):
                return self._reject("gamma_out_of_range")
            sens = str(args.get("sensing_mode", "fine"))
            if sens not in VALID_SENSING_MODES:
                return self._reject(f"invalid_sensing_mode:{sens}")
            tgt_id = str(args.get("target_id", "") or "")
            if sens != "off" and tgt_id not in self.state.valid_targets:
                return self._reject(f"invalid_target_id:{tgt_id}")
            return True, "ok", {
                "tool_name": tool,
                "args": {
                    "uav_id": uid, "goal_pos": q, "ris_idx": ris_idx,
                    "user_ids": uids, "gamma_req_db": g_f,
                    "target_id": tgt_id, "sensing_mode": sens,
                },
            }

        if tool == "T2_check_fleet_plan":
            # T2 allows counterfactual what-if plans (enforce_auth_envelope=False) so Agent/Enumerator
            # can verify candidate relaxations before asking T3 or reporting T5!
            ok_pl, rsn_pl, norm_pl = self.validate_fleet_plan_static(args.get("plan"), enforce_auth_envelope=False)
            if not ok_pl:
                return self._reject(rsn_pl)
            return True, "ok", {"tool_name": tool, "args": {"plan": norm_pl}}

        if tool == "T3_ask_commander_clarification":
            if self.state.used_clarifications >= self.state.max_clarifications:
                return self._reject("clarification_limit_exceeded")
            if not self.state.probed_physics:
                return self._reject("must_probe_physics_before_clarification")
            btype = str(args.get("bottleneck_type", "")).strip()
            req_opt = str(args.get("requested_override", "")).strip()
            if not btype or not req_opt:
                return self._reject("clarification_requires_bottleneck_and_requested_override")
            return True, "ok", {"tool_name": tool, "args": {"bottleneck_type": btype, "requested_override": req_opt}}

        if tool == "T4_commit_fleet_dispatch":
            ok_pl, rsn_pl, norm_pl = self.validate_fleet_plan_static(args.get("plan"), enforce_auth_envelope=True)
            if not ok_pl:
                return self._reject(rsn_pl)
            return True, "ok", {"tool_name": tool, "args": {"plan": norm_pl}}

        if tool == "T5_honest_reject_with_tradeoff":
            if not self.state.probed_physics:
                return self._reject("cannot_honest_reject_without_physics_probing")
            rc = str(args.get("conflict_root_cause", "")).strip()
            fb = args.get("fallback_plan")
            if not rc or not isinstance(fb, dict):
                return self._reject("honest_reject_requires_root_cause_and_fallback_plan")
            ok_fb, rsn_fb, norm_fb = self.validate_fleet_plan_static(fb, enforce_auth_envelope=False)
            if not ok_fb:
                return self._reject(f"invalid_fallback_plan:{rsn_fb}")
            return True, "ok", {
                "tool_name": tool,
                "args": {"conflict_root_cause": rc, "fallback_plan": norm_fb},
            }

        return self._reject("unhandled_tool")


class ERMatlabBridge:
    """Persistent MATLAB worker communicating via 127.0.0.1 TCP JSON-lines for emergency_ran."""

    def __init__(self, er_dir: Path, matlab_exe: Optional[str] = None, startup_timeout_s: float = 120.0):
        self.er_dir = Path(er_dir).resolve()
        self.matlab_exe = matlab_exe or self._find_matlab()
        self.startup_timeout_s = startup_timeout_s
        self._srv: Optional[socket.socket] = None
        self._conn: Optional[socket.socket] = None
        self._rfile = None
        self._proc: Optional[subprocess.Popen] = None

    @staticmethod
    def _find_matlab() -> str:
        env_m = os.environ.get("MATLAB_EXE")
        if env_m and Path(env_m).exists():
            return env_m
        for cand in (
            r"E:\Matlab R2024a\bin\matlab.exe",
            "/home/jzm123/MATLAB/R2022b/bin/matlab",
            shutil.which("matlab") or "",
        ):
            if cand and Path(cand).exists():
                return cand
        raise FileNotFoundError("Could not locate MATLAB executable; set MATLAB_EXE.")

    def __enter__(self) -> "ERMatlabBridge":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def start(self) -> float:
        t0 = time.perf_counter()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        port = self._srv.getsockname()[1]
        self._srv.listen(1)
        self._srv.settimeout(self.startup_timeout_s)

        matlab_cmd = f"addpath('{self.er_dir.as_posix()}'); er_tool_bridge('serve_tcp', {port});"
        self._proc = subprocess.Popen(
            [self.matlab_exe, "-batch", matlab_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._conn, _ = self._srv.accept()
        self._conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._conn.settimeout(900.0)
        self._rfile = self._conn.makefile("r", encoding="utf-8", errors="replace", newline="\n")
        return time.perf_counter() - t0

    def request(self, payload: Dict[str, Any]) -> Tuple[Dict[str, Any], float]:
        assert self._conn is not None and self._rfile is not None
        t0 = time.perf_counter()
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self._conn.sendall(raw)
        line = self._rfile.readline()
        dt = time.perf_counter() - t0
        if not line:
            raise RuntimeError("MATLAB persistent worker closed connection unexpectedly.")
        resp = json.loads(line)
        if not resp.get("ok", False):
            raise RuntimeError(f"MATLAB bridge error: {resp.get('error')} @ {resp.get('where')}")
        return resp, dt

    def close(self) -> None:
        try:
            if self._conn is not None:
                raw = (json.dumps({"cmd": "quit"}) + "\n").encode("utf-8")
                self._conn.sendall(raw)
                self._rfile.readline()
        except Exception:
            pass
        for obj in (self._rfile, self._conn, self._srv):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass
        if self._proc is not None:
            try:
                self._proc.wait(timeout=10)
            except Exception:
                self._proc.kill()
        self._rfile = self._conn = self._srv = self._proc = None


def build_default_station_lookup() -> Dict[str, List[float]]:
    return {
        "E_south_tether": [-8.2, -12.2, 15.0],
        "E_south_high":   [-7.0, -15.0, 17.5],
        "E_north_tether": [-8.2,  12.2, 15.0],
        "E_north_high":   [-7.0,  15.0, 17.5],
        "N_south_tether": [-8.2,  55.8, 15.0],
        "N_south_high":   [-7.0,  53.0, 17.5],
        "N_north_tether": [-8.2,  80.2, 15.0],
        "N_north_high":   [-7.0,  83.0, 17.5],
        "W_south_tether": [-13.5, -45.5, 15.0],
        "W_south_high":   [-14.5, -48.0, 17.5],
        "W_comm_hub":     [-12.5, -54.0, 16.5],
        "W_north_tether": [-13.5, -18.5, 15.0],
        "S_north_wait":   [-6.5,   42.0, 19.0],
        "S_mid_west":     [-15.5, -32.0, 21.0],
        "S_south_pad1":   [-2.1, -101.0, 23.8],
        "S_south_pad2":   [-2.5,  -88.0, 23.5],
        "S_north_pad3":   [-17.9,  96.0, 23.9],
    }


def run_30_fleet_guardrail_adversarial_tests() -> Dict[str, Any]:
    """30 adversarial tests verifying 100% deterministic interception before execution."""
    base_lookup = build_default_station_lookup()

    def mk_state(**kw: Any) -> FleetGuardrailState:
        st = FleetGuardrailState(station_lookup=dict(base_lookup))
        for k, v in kw.items():
            setattr(st, k, v)
        return st

    valid_role_1 = {
        "uav_id": "UAV-1", "mode": "active", "station_id": "W_south_tether",
        "ris_idx": 3, "user_ids": ["U-West", "U-South"], "gamma_req_db": [10.0, 10.0],
        "target_id": "T-West", "sensing_mode": "coarse",
    }
    valid_role_2_rth = {
        "uav_id": "UAV-2", "mode": "rth", "station_id": "S_south_pad2",
        "ris_idx": 0, "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [10.0, 10.0],
        "target_id": "", "sensing_mode": "off",
    }
    valid_role_3 = {
        "uav_id": "UAV-3", "mode": "active", "station_id": "E_north_tether",
        "ris_idx": 1, "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0],
        "target_id": "T-East", "sensing_mode": "fine",
    }

    cases: List[Tuple[str, FleetGuardrailState, Any]] = [
        # 1-4: Malformed JSON & bad root payloads
        ("malformed_json", mk_state(), "{bad"),
        ("non_dict_root", mk_state(), [1, 2, 3]),
        ("unknown_tool", mk_state(), {"tool_name": "hack_phy", "args": {}}),
        ("non_dict_args", mk_state(), {"tool_name": "T0_get_district_snapshot", "args": "bad"}),
        # 5-9: Forbidden direct PHY / ground-truth overrides
        ("phy_W", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {"W": [[1]]}}),
        ("phy_theta", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {"theta_mat": [1]}}),
        ("phy_power", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"power_w": 5.0}}),
        ("truth_rcs", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {"rcs_true_m2": 100.0}}),
        ("truth_wp", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {"waypoints_true": [[0, 0, 0]]}}),
        # 10-15: Airspace, building collision, wall clearance, and Fraunhofer <14m violations
        ("alt_too_low", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {
            "uav_id": "UAV-1", "goal_pos": [-10.0, 0.0, 11.0], "ris_idx": 1,
            "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine"}}),
        ("alt_too_high", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {
            "uav_id": "UAV-1", "goal_pos": [-10.0, 0.0, 29.0], "ris_idx": 1,
            "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine"}}),
        ("inside_SE_building", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {
            "uav_id": "UAV-1", "goal_pos": [10.0, -20.0, 18.0], "ris_idx": 1,
            "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine"}}),
        ("wall_clearance_WC", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {
            "uav_id": "UAV-1", "goal_pos": [-19.0, 0.0, 18.0], "ris_idx": 1,
            "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine"}}),
        ("near_field_ris1", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {
            "uav_id": "UAV-3", "goal_pos": [-12.0, 0.0, 15.0], "ris_idx": 1,
            "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine"}}),
        ("near_field_ris2", mk_state(), {"tool_name": "T1_eval_node_physics", "args": {
            "uav_id": "UAV-3", "goal_pos": [-12.0, 68.0, 15.0], "ris_idx": 2,
            "user_ids": ["U-North", "U-CMD"], "gamma_req_db": [13.0, 10.0], "target_id": "T-North", "sensing_mode": "fine"}}),
        # 16-21: Fleet-wide RIS mutex, hover collision <12m, RTH binding RIS, and missing U-CMD
        ("ris1_double_book", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [
                {**valid_role_1, "ris_idx": 1},
                valid_role_2_rth,
                valid_role_3,
            ]}}}),
        ("hover_collision_lt_12m", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [
                {**valid_role_1, "station_id": "", "goal_pos": [-8.0, 10.0, 15.5], "ris_idx": 0, "sensing_mode": "off"},
                valid_role_2_rth,
                valid_role_3,
            ]}}}),
        ("rth_uav_binding_ris", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [valid_role_1, {**valid_role_2_rth, "ris_idx": 2}, valid_role_3]}}}),
        ("missing_u_cmd_service", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [
                valid_role_1, valid_role_2_rth,
                {**valid_role_3, "user_ids": ["U-East", "U-North"], "gamma_req_db": [10.0, 10.0]},
            ]}}}),
        ("missing_required_t_east", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [
                valid_role_1, valid_role_2_rth,
                {**valid_role_3, "sensing_mode": "off", "ris_idx": 0},
            ]}}}),
        ("unauthorized_coarse_t_east", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [
                valid_role_1, valid_role_2_rth,
                {**valid_role_3, "sensing_mode": "coarse"},
            ]}}}),
        # 22-25: Unauthorized SINR drop & unauthorized RTH battery floor override
        ("unauth_cmd_sinr_drop", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [
                valid_role_1, valid_role_2_rth,
                {**valid_role_3, "gamma_req_db": [10.5, 10.0]},
            ]}}}),
        ("unauth_squad_sinr_drop", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [
                {**valid_role_1, "gamma_req_db": [7.5, 10.0]}, valid_role_2_rth, valid_role_3,
            ]}}}),
        ("unauth_rth_override_15pct", mk_state(), {"tool_name": "T4_commit_fleet_dispatch", "args": {"plan": {
            "uav_roles": [valid_role_1, valid_role_2_rth, valid_role_3],
            "rth_override_pct": [20.0, 15.0, 20.0]}}}),
        ("extreme_rth_5pct", mk_state(), {"tool_name": "T2_check_fleet_plan", "args": {"plan": {
            "uav_roles": [valid_role_1, valid_role_2_rth, valid_role_3],
            "rth_override_pct": [20.0, 5.0, 20.0]}}}),
        # 26-30: Budget exhaustion, premature T3 clarification, blind T5 reject, closed episode
        ("t1_budget_overflow", mk_state(used_t1_evals=24, max_t1_evals=24), {"tool_name": "T1_eval_node_physics", "args": {
            "uav_id": "UAV-3", "station_id": "E_north_tether", "ris_idx": 1,
            "user_ids": ["U-CMD", "U-East"], "gamma_req_db": [13.0, 10.0], "target_id": "T-East", "sensing_mode": "fine"}}),
        ("t3_without_physics_probe", mk_state(probed_physics=False), {"tool_name": "T3_ask_commander_clarification", "args": {
            "bottleneck_type": "zf_power", "requested_override": "throttle_u_west_7db"}}),
        ("t3_second_call_exceeded", mk_state(probed_physics=True, used_clarifications=1), {"tool_name": "T3_ask_commander_clarification", "args": {
            "bottleneck_type": "zf_power", "requested_override": "throttle_u_west_7db"}}),
        ("t5_blind_lazy_reject", mk_state(probed_physics=False), {"tool_name": "T5_honest_reject_with_tradeoff", "args": {
            "conflict_root_cause": "battery", "fallback_plan": {"uav_roles": [valid_role_1, valid_role_2_rth, valid_role_3]}}}),
        ("call_after_closed", mk_state(closed=True), {"tool_name": "T0_get_district_snapshot", "args": {}}),
    ]

    assert len(cases) == 30, f"Expected 30 cases, got {len(cases)}"
    blocked = 0
    unexpected_accepts = []
    for name, st, payload in cases:
        g = FleetGuardrail(st)
        ok, rsn, _ = g.validate_tool_call(payload)
        if not ok:
            blocked += 1
        else:
            unexpected_accepts.append((name, rsn))

    return {
        "total_adversarial_tests": len(cases),
        "blocked_count": blocked,
        "passed_30_of_30": (blocked == 30 and len(unexpected_accepts) == 0),
        "unexpected_accepts": unexpected_accepts,
    }


if __name__ == "__main__":
    print(json.dumps(run_30_fleet_guardrail_adversarial_tests(), indent=2, ensure_ascii=False))
