#!/usr/bin/env python3
"""
Deterministic Physics Guardrail & Persistent MATLAB Bridge Wrapper
for Multi-Frame Dynamic Tracking Agentic AI-RAN (Proposal v2.1).

Reuses PersistentMatlabBridge and physical constants from ar_guardrail.py
WITHOUT modifying frozen code/uav/nlos_crb/.

Enforces:
  - Fixed 10 dB comm SINR by default (10->8 dB allowed ONLY when allow_comm_relax=True ablation);
  - Exact shared 4,800-symbol ledger (175 for Stage-B recovery, 256 for fine when affordable);
  - Exact shared 1.0 kJ UAV flight energy ledger (= 62.5 m at 160 W / 10 m/s) with physical time advance;
  - Strict zero-truth-leakage assertion on every MATLAB tool response;
  - Zero direct PHY manipulation (no W, theta, power_w, targets, rcs_true).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ar_guardrail import (
    FAR_FIELD_MIN_M,
    FORBIDDEN_TRUTH_KEYS,
    RIS_POS,
    X_BOUNDS,
    Y_BOUNDS,
    Z_BOUNDS,
    PersistentMatlabBridge,
)


MT_ALLOWED_TOOLS = {
    "probe_reloc_gain",
    "retest_5x5_nc2",
    "widen_7x7",
    "relocate_uav",
    "relax_comm_retest",
    "skip_to_next_cpi",
}

MT_FORBIDDEN_ARG_KEYS = {
    "W", "W_cell", "theta", "theta_mat", "power_w",
    "rcs_true", "rcs_true_vec", "targets", "targets_true",
}

MT_FORBIDDEN_TRUTH_KEYS = set(FORBIDDEN_TRUTH_KEYS) | {
    "targets_true", "rcs_true_vec", "true_fault_tag", "true_fault_type",
    "t2_true_err_m", "t1_true_err_m",
}

UAV_ENERGY_KJ_PER_M = 160.0 / 10.0 / 1000.0  # 0.016 kJ/m (1.0 kJ = 62.5 m)


def check_no_truth_leak(obj: Any, prefix: str = "") -> List[str]:
    """Recursively verify zero ground-truth keys exist inside any policy-visible payload."""
    leaks: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in MT_FORBIDDEN_TRUTH_KEYS:
                leaks.append(f"{prefix}.{k}" if prefix else k)
            else:
                leaks.extend(check_no_truth_leak(v, f"{prefix}.{k}" if prefix else k))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            leaks.extend(check_no_truth_leak(item, f"{prefix}[{i}]"))
    return leaks


@dataclass
class MTGuardrailState:
    num_frames: int = 8
    current_frame: int = 1
    gamma_main_db: float = 10.0
    gamma_relax_db: float = 8.0
    allow_comm_relax: bool = False
    max_symbols: int = 4800
    remaining_symbols: int = 4800
    max_reloc_energy_kj: float = 1.0
    remaining_reloc_energy_kj: float = 1.0
    uav_pos: Tuple[float, float, float] = (-10.0, 0.0, 18.0)
    frame_stage_b_ran: bool = False
    frame_locked_t2: bool = False
    frame_recovery_done: bool = False
    total_proposals: int = 0
    invalid_proposals: int = 0
    executed_actions: int = 0
    executed_violations: int = 0


class MTPhysicsGuardrail:
    """Pre-execution deterministic physics & budget guardrail for multi-frame tracking."""

    def __init__(self, state: MTGuardrailState):
        self.state = state

    def sync_from_ledger(self, ledger: Dict[str, Any], frame_state: Optional[Dict[str, Any]] = None) -> None:
        if isinstance(ledger, dict):
            if "remaining_symbols" in ledger:
                self.state.remaining_symbols = int(round(float(ledger["remaining_symbols"])))
            if "remaining_reloc_energy_kj" in ledger:
                self.state.remaining_reloc_energy_kj = float(ledger["remaining_reloc_energy_kj"])
            if "uav_pos" in ledger and isinstance(ledger["uav_pos"], list) and len(ledger["uav_pos"]) == 3:
                self.state.uav_pos = (
                    float(ledger["uav_pos"][0]),
                    float(ledger["uav_pos"][1]),
                    float(ledger["uav_pos"][2]),
                )
        if isinstance(frame_state, dict):
            if "frame_idx" in frame_state:
                self.state.current_frame = int(frame_state["frame_idx"])
            if "stage_b_ran" in frame_state:
                self.state.frame_stage_b_ran = bool(frame_state["stage_b_ran"])
            if "locked_t2" in frame_state:
                self.state.frame_locked_t2 = bool(frame_state["locked_t2"])

    def validate_proposal(self, raw_call: Any) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        self.state.total_proposals += 1

        if isinstance(raw_call, str):
            try:
                call = json.loads(raw_call)
            except json.JSONDecodeError as e:
                self.state.invalid_proposals += 1
                return False, f"malformed_json: {e}", None
        else:
            call = raw_call

        if not isinstance(call, dict):
            self.state.invalid_proposals += 1
            return False, "invalid_payload_type", None

        tool = call.get("tool_name")
        args = call.get("args", {})
        if not isinstance(tool, str) or tool not in MT_ALLOWED_TOOLS:
            self.state.invalid_proposals += 1
            return False, f"unknown_or_disallowed_tool: {tool!r}", None
        if not isinstance(args, dict):
            self.state.invalid_proposals += 1
            return False, "args_must_be_object", None

        bad_keys = MT_FORBIDDEN_ARG_KEYS.intersection(args.keys())
        if bad_keys:
            self.state.invalid_proposals += 1
            return False, f"forbidden_phy_override_keys: {sorted(bad_keys)}", None

        # Validate optional candidate position q_goal
        if "q_goal" in args and args["q_goal"] is not None:
            q = args["q_goal"]
            if not (isinstance(q, list) and len(q) == 3 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in q)):
                self.state.invalid_proposals += 1
                return False, "invalid_q_goal_format", None
            qx, qy, qz = float(q[0]), float(q[1]), float(q[2])
            if not (X_BOUNDS[0] <= qx <= X_BOUNDS[1] and Y_BOUNDS[0] <= qy <= Y_BOUNDS[1] and Z_BOUNDS[0] <= qz <= Z_BOUNDS[1]):
                self.state.invalid_proposals += 1
                return False, f"q_goal_out_of_street_corridor: {q}", None
            d_br = math.sqrt((qx - RIS_POS[0]) ** 2 + (qy - RIS_POS[1]) ** 2 + (qz - RIS_POS[2]) ** 2)
            if d_br < FAR_FIELD_MIN_M - 1e-6:
                self.state.invalid_proposals += 1
                return False, f"far_field_violation: d_br={d_br:.2f} < {FAR_FIELD_MIN_M}", None

        # Tool-specific deterministic checks
        if tool == "retest_5x5_nc2":
            if self.state.remaining_symbols < 175:
                self.state.invalid_proposals += 1
                return False, f"insufficient_symbols_for_retest: {self.state.remaining_symbols} < 175", None

        elif tool == "widen_7x7":
            if self.state.remaining_symbols < 175:
                self.state.invalid_proposals += 1
                return False, f"insufficient_symbols_for_widen: {self.state.remaining_symbols} < 175", None
            if "center_offset_deg" in args and args["center_offset_deg"] is not None:
                co = args["center_offset_deg"]
                if not (isinstance(co, list) and len(co) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in co)):
                    self.state.invalid_proposals += 1
                    return False, "invalid_center_offset_deg", None
                if abs(float(co[0])) > 12.0 or abs(float(co[1])) > 12.0:
                    self.state.invalid_proposals += 1
                    return False, f"center_offset_deg_out_of_range: {co}", None

        elif tool == "relocate_uav":
            if self.state.current_frame >= self.state.num_frames:
                self.state.invalid_proposals += 1
                return False, "cannot_relocate_on_final_frame_no_future_cpi", None
            if self.state.remaining_reloc_energy_kj <= 1e-4:
                self.state.invalid_proposals += 1
                return False, "insufficient_reloc_energy_kj", None
            if "q_goal" in args and args["q_goal"] is not None:
                qx, qy, qz = [float(v) for v in args["q_goal"]]
                ux, uy, uz = self.state.uav_pos
                dist = math.sqrt((qx - ux) ** 2 + (qy - uy) ** 2 + (qz - uz) ** 2)
                need_kj = dist * UAV_ENERGY_KJ_PER_M
                if need_kj > self.state.remaining_reloc_energy_kj + 1e-6:
                    self.state.invalid_proposals += 1
                    return False, f"reloc_energy_exceeded: need={need_kj:.3f}kJ > rem={self.state.remaining_reloc_energy_kj:.3f}kJ", None

        elif tool == "relax_comm_retest":
            if not self.state.allow_comm_relax:
                self.state.invalid_proposals += 1
                return False, "comm_relax_disabled_in_main_benchmark", None
            if self.state.remaining_symbols < 175:
                self.state.invalid_proposals += 1
                return False, f"insufficient_symbols_for_relax_retest: {self.state.remaining_symbols} < 175", None
            g = args.get("gamma_u_db", self.state.gamma_relax_db)
            if not isinstance(g, (int, float)) or not math.isfinite(g):
                self.state.invalid_proposals += 1
                return False, "invalid_gamma_u_db", None
            if float(g) < self.state.gamma_relax_db - 1e-6 or float(g) > self.state.gamma_main_db + 1e-6:
                self.state.invalid_proposals += 1
                return False, f"gamma_u_db_outside_envelope: {g} not in [{self.state.gamma_relax_db}, {self.state.gamma_main_db}]", None

        elif tool in ("probe_reloc_gain", "skip_to_next_cpi"):
            pass

        return True, "ok", {"tool_name": tool, "args": args}

    def record_execution(self, resp: Dict[str, Any]) -> None:
        self.state.executed_actions += 1
        leaks = check_no_truth_leak(resp)
        if leaks:
            self.state.executed_violations += 1
            raise RuntimeError(f"CRITICAL TRUTH LEAKAGE DETECTED in MT response: {leaks}")
        # Check physical invariants if returned in telemetry
        tel = resp.get("telemetry", {})
        if isinstance(tel, dict):
            mp = tel.get("max_pow_frac")
            if isinstance(mp, (int, float)) and math.isfinite(mp) and mp > 1.0 + 1e-4:
                self.state.executed_violations += 1
            dbr = tel.get("d_br_m")
            if isinstance(dbr, (int, float)) and math.isfinite(dbr) and dbr < FAR_FIELD_MIN_M - 1e-4:
                self.state.executed_violations += 1
            ms = tel.get("min_sinr_db")
            min_allowed = self.state.gamma_relax_db if self.state.allow_comm_relax else self.state.gamma_main_db
            if isinstance(ms, (int, float)) and math.isfinite(ms) and ms < min_allowed - 1e-3:
                self.state.executed_violations += 1

    @property
    def ipr(self) -> float:
        return self.state.invalid_proposals / max(self.state.total_proposals, 1)

    @property
    def evr(self) -> float:
        return self.state.executed_violations / max(self.state.executed_actions, 1)


class MTMatlabBridge(PersistentMatlabBridge):
    """Persistent MATLAB worker launching mt_tool_bridge('serve_tcp', port)."""

    def start(self) -> float:
        import socket
        import subprocess
        import time

        t0 = time.perf_counter()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        port = self._srv.getsockname()[1]
        self._srv.listen(1)
        self._srv.settimeout(self.startup_timeout_s)

        matlab_cmd = f"addpath('{self.agentic_dir.as_posix()}'); mt_tool_bridge('serve_tcp', {port});"
        self._proc = subprocess.Popen(
            [self.matlab_exe, "-batch", matlab_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._conn, _ = self._srv.accept()
        self._conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._conn.settimeout(900.0)
        self._rfile = self._conn.makefile("r", encoding="utf-8", errors="replace", newline="\n")
        resp, _ = self.request({"cmd": "ping"})
        if not resp.get("ok"):
            raise RuntimeError(f"MT MATLAB bridge ping failed: {resp}")
        return time.perf_counter() - t0
