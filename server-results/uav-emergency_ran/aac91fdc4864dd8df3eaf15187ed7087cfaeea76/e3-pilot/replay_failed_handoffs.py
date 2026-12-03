"""Replay failed post-approval candidate searches on the simulation server."""
import argparse
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_dir", type=Path)
    root = parser.parse_args().release_dir.resolve()
    out = root / "pilot"
    er = root / "code/uav/emergency_ran"
    sys.path.insert(0, str(er))
    from run_er_benchmark import ERMatlabBridge, atomic_write_json, build_incident_suite
    from er_policies import ZONE_META, _make_guardrail, _apply_envelope_patch, _enumerate_best_plan
    from er_incidents import query_commander_oracle

    manifest = json.loads((out / "manifest.json").read_text())
    suite = {i["incident_id"]: i for i in build_incident_suite("full", manifest["base_seed"])}
    rows = []
    with ERMatlabBridge(er) as bridge:
        for sample in sorted((out / "samples").glob("*_B4_PostApprovalEnum.json")):
            record = json.loads(sample.read_text())
            trace = record["tool_trace"]
            handoff = trace[-1]
            if handoff.get("result") != "no_feasible_candidate":
                continue
            incident = suite[record["incident_id"]]
            raw_calls = [json.loads(l)["tool_calls"] for l in
                         (out / "llm_logs" / (sample.stem + ".jsonl")).read_text().splitlines()]
            # Match the tools actually executed: approval can stop a batch midway.
            init, _ = bridge.request({"cmd": "init_incident", "incident": incident})
            snap = init["public_snapshot"]
            guard = _make_guardrail(incident)
            memo = {}
            offsets = {}
            patch = None
            for event in trace[:-1]:
                step = event["step"]
                index = offsets.get(step, 0)
                offsets[step] = index + 1
                fn = raw_calls[step][index]["function"]
                assert fn["name"] == event["tool"]
                if event["blocked"]:
                    continue
                args = json.loads(fn["arguments"])
                if event["tool"] == "T1_eval_node_physics":
                    ok, reason, call = guard.validate_tool_call({"tool_name": event["tool"], "args": args})
                    assert ok, reason
                    guard.state.used_t1_evals += 1
                    guard.state.probed_physics = True
                    q = call["args"]
                    res, _ = bridge.request({"cmd": "eval_node", "args": q})
                    if args.get("station_id"):
                        key = (q["uav_id"], args["station_id"], q["ris_idx"], tuple(q["user_ids"]),
                               tuple(q["gamma_req_db"]), q["target_id"], q["sensing_mode"])
                        memo[key] = res["eval_result"]
                elif event["tool"] == "T3_ask_commander_clarification":
                    answer = query_commander_oracle(incident, args["bottleneck_type"], args["requested_override"])
                    assert answer["approved"]
                    patch = answer["envelope_patch"]
            assert patch is not None
            spent = guard.state.used_t1_evals
            for timing, delay in [("observed", handoff["handoff_s"]), ("certificate_28s", 28.0)]:
                for budget, prior_spend in [("remaining", spent), ("fresh_24", 0)]:
                    g = _make_guardrail(incident)
                    _apply_envelope_patch(g.state.envelope, patch)
                    env = g.state.envelope
                    g.state.used_t1_evals = prior_spend
                    pzone, szone = snap["telemetry_primary_zone"], snap["telemetry_secondary_zone"]
                    spec = {"primary_zone": pzone, "secondary_zone": szone,
                            "primary_sensing_mode": "fine" if ZONE_META[pzone]["target_id"] in env.required_fine_targets else "coarse",
                            "secondary_sensing_mode": "fine" if ZONE_META[szone]["target_id"] in env.required_fine_targets else "coarse",
                            "gamma_by_user": env.min_gamma_db_by_user, "rth_pct_by_uav": env.min_rth_pct_by_uav}
                    plan, _ = _enumerate_best_plan(bridge, g, snap, spec, delay, t1_memo=dict(memo))
                    viable = False
                    if plan:
                        response, _ = bridge.request({"cmd": "check_fleet_plan", "plan": plan, "assumed_plan_delay_s": delay})
                        chk = response["plan_check"]
                        viable = bool(chk["zero_blackout_achieved"] and not chk["violations"]["any_violation"]
                                      and chk["t_new_first_service_s"] is not None)
                    if timing == "observed" and budget == "remaining":
                        assert plan is None, "Recorded failure did not reproduce."
                    rows.append({"incident": record["incident_id"], "timing": timing, "delay_s": delay,
                                 "budget": budget, "pre_approval_t1_used": spent, "timeline_viable": viable})
    report = {"release": manifest["release"], "method": "Fixed-delay candidate checks only. No waveform commit. Fresh quota is counterfactual.", "rows": rows}
    atomic_write_json(out / "handoff_diagnostic.json", report)
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
