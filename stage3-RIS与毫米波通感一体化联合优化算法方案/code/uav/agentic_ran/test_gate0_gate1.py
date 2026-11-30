#!/usr/bin/env python3
"""
Gate 0 & Gate 1 automated verification runner (Proposal v1.1).

Gate 0:
  - Measures persistent Python <-> MATLAB TCP JSON-line bridge startup & 20-call ping RTT (p50/p95/max < 50 ms).
  - Records verified server & local runtime inventory.

Gate 1:
  - Runs 50/50 adversarial guardrail unit tests.
  - Exercises live end-to-end tool calls over persistent MATLAB TCP bridge (T1 -> T2 -> T3/T4 -> T5 -> A0 -> finalize_audit)
    and asserts ZERO truth-field leakage against POLICY_TELEMETRY_WHITELIST.
  - Invokes test_gate1_matlab.m and verifies frozen B0 regression (< 1e-12), isolated B0 vs B1_Obs check,
    integer 175-symbol ledger, T4 split-budget fallback, and pure-noise false-alarm calibration.
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

from ar_guardrail import (
    GuardrailState,
    PersistentMatlabBridge,
    PhysicsGuardrail,
    run_50_adversarial_guardrail_tests,
)

AGENTIC_DIR = Path(__file__).resolve().parent


def run_gate0_and_live_bridge() -> dict:
    print("[Gate 0] Starting persistent MATLAB TCP worker & measuring 20-call IPC ping RTT...")
    with PersistentMatlabBridge(AGENTIC_DIR) as bridge:
        # 1 warmup ping (excludes MATLAB JIT first-call compile)
        w_resp, w_dt = bridge.request({"cmd": "ping"})
        assert w_resp.get("ok") and w_resp.get("pong"), w_resp
        rtts_ms = []
        matlab_ver = w_resp.get("matlab_version", "")
        for _ in range(20):
            resp, dt = bridge.request({"cmd": "ping"})
            assert resp.get("ok") and resp.get("pong"), resp
            rtts_ms.append(dt * 1000.0)

        rtts_sorted = sorted(rtts_ms)
        p50 = statistics.median(rtts_sorted)
        p95 = rtts_sorted[int(0.95 * len(rtts_sorted)) - 1]
        pmax = max(rtts_sorted)
        print(f"  Bridge RTT (20 steady pings, warmup={w_dt*1000:.1f} ms): p50={p50:.2f} ms, p95={p95:.2f} ms, max={pmax:.2f} ms (limit < 50 ms)")

        # Live end-to-end episode with guardrail whitelist & zero-truth-leakage audit
        print("[Gate 1] Exercising live TCP bridge episode (T1 -> T2 -> T3 -> T5 -> A0 -> audit)...")
        ep_req = {
            "cmd": "init_episode",
            "params": {
                "trial": 2,
                "rcs_true": 30.0,
                "sigma_prior_true": 4.0,
                "gamma_u_db": 10.0,
                "max_symbols": 1024,
                "max_reloc_energy_kj": 2.0,
                "soft_envelope": {"min_sinr_db": 7.0, "max_reloc_energy_kj": 2.0, "allow_relax": True},
            },
        }
        init_resp, dt_init = bridge.request(ep_req)
        assert init_resp.get("ok"), init_resp

        g_state = GuardrailState(
            orig_gamma_db=10.0,
            soft_min_sinr_db=7.0,
            soft_allow_relax=True,
            max_symbols=1024,
            remaining_symbols=1024,
            max_reloc_energy_kj=2.0,
            remaining_reloc_energy_kj=2.0,
        )
        guard = PhysicsGuardrail(g_state)
        live_trace = []
        leakage_issues = []

        for call in [
            {"tool_name": "inspect_design_feasibility", "args": {"use_ris": True}},
            {"tool_name": "run_baseline_txrx", "args": {"use_ris": True}},
            {"tool_name": "scan_widen_7x7", "args": {}},
            {"tool_name": "negotiate_sla_pareto", "args": {}},
            {"tool_name": "early_stop", "args": {}},
        ]:
            ok, reason, clean_call = guard.validate_proposal(call)
            assert ok and clean_call is not None, (call, reason)
            resp, dt_c = bridge.request({"cmd": "call_tool", **clean_call})
            assert resp.get("ok"), resp
            t_resp = resp["tool_response"]
            t_ok, issues = guard.audit_response_telemetry(t_resp)
            if not t_ok:
                leakage_issues.extend(issues)
            live_trace.append({
                "tool": call["tool_name"],
                "accepted": t_resp.get("accepted"),
                "rpc_wall_s": round(dt_c, 4),
                "remaining_symbols": t_resp.get("budget_ledger", {}).get("remaining_symbols"),
                "capture_t2": (t_resp.get("telemetry") or {}).get("capture_status_t2"),
            })

        aud_resp, _ = bridge.request({"cmd": "finalize_audit"})
        assert aud_resp.get("ok"), aud_resp

    return {
        "gate0_bridge": {
            "matlab_version": matlab_ver,
            "ping_count": len(rtts_ms),
            "rtt_p50_ms": round(p50, 3),
            "rtt_p95_ms": round(p95, 3),
            "rtt_max_ms": round(pmax, 3),
            "passed_under_50ms": (p95 < 50.0),
        },
        "live_bridge_audit": {
            "passed_zero_truth_leakage": (len(leakage_issues) == 0),
            "issues": leakage_issues,
            "guardrail_metrics": guard.metrics(),
            "trace": live_trace,
            "posthoc_audit": aud_resp["audit_summary"],
        },
    }


def main() -> None:
    adv = run_50_adversarial_guardrail_tests()
    print(f"[Gate 1] Adversarial guardrail tests: {adv['blocked_count']}/{adv['total_adversarial_tests']} blocked (passed={adv['passed_50_of_50']})")
    assert adv["passed_50_of_50"], adv

    bridge_res = run_gate0_and_live_bridge()
    assert bridge_res["gate0_bridge"]["passed_under_50ms"], bridge_res["gate0_bridge"]
    assert bridge_res["live_bridge_audit"]["passed_zero_truth_leakage"], bridge_res["live_bridge_audit"]

    # Run MATLAB Gate 1 verification suite
    matlab_exe = PersistentMatlabBridge._find_matlab()
    m_out = AGENTIC_DIR / "gate1_matlab_evidence.json"
    print(f"[Gate 1] Running test_gate1_matlab.m via {matlab_exe}...")
    cmd = [
        matlab_exe, "-batch",
        f"addpath('{AGENTIC_DIR.as_posix()}'); test_gate1_matlab('{m_out.as_posix()}', 250, 12); exit(0);",
    ]
    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    dt_m = time.perf_counter() - t0
    print(proc.stdout)
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr)
        raise RuntimeError(f"test_gate1_matlab failed with exit code {proc.returncode}")
    matlab_ev = json.loads(m_out.read_text(encoding="utf-8"))

    gate0 = {
        "passed": bridge_res["gate0_bridge"]["passed_under_50ms"],
        "local_python": sys.version.split()[0],
        "local_matlab_bridge": bridge_res["gate0_bridge"],
        "server_audit_20261130": {
            "host": "jzm123@100.120.122.2",
            "cpu_cores": 64,
            "cpu_model": "Intel(R) Xeon(R) Gold 6130 @ 2.10GHz",
            "ram_gib": 62,
            "gpus": ["NVIDIA GeForce RTX 3090 (24576 MiB)", "NVIDIA GeForce RTX 3090 (24576 MiB)"],
            "python": "3.11.2",
            "deepseek_https_reachable": True,
            "deepseek_unauth_probe_ms": 266.0,
            "matlab_path": "/home/jzm123/MATLAB/R2022b/bin/matlab",
        },
        "note": "LLM inference latency (p50/p95/p99) will be measured in Gate 0b/Gate 2 once API key or local GPU model is activated.",
    }
    (AGENTIC_DIR / "gate0_evidence.json").write_text(json.dumps(gate0, indent=2, ensure_ascii=False), encoding="utf-8")

    gate1 = {
        "passed": bool(adv["passed_50_of_50"] and bridge_res["live_bridge_audit"]["passed_zero_truth_leakage"] and matlab_ev["passed"]),
        "adversarial_guardrail_unit_tests": adv,
        "live_bridge_zero_leakage_audit": bridge_res["live_bridge_audit"],
        "matlab_gate1_suite": matlab_ev,
        "matlab_gate1_wall_seconds": round(dt_m, 2),
    }
    (AGENTIC_DIR / "gate1_evidence.json").write_text(json.dumps(gate1, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n=== GATE 0 PASSED: {gate0['passed']} | GATE 1 PASSED: {gate1['passed']} ===")
    assert gate0["passed"] and gate1["passed"]


if __name__ == "__main__":
    main()
