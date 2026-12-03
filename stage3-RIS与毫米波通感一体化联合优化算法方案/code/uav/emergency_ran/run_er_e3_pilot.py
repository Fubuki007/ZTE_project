"""Paired E3 diagnostic, one server worker, six held-out incidents and three policies."""
import argparse
import itertools
import json
import os
from pathlib import Path

from run_er_benchmark import (
    ER_DIR, ERMatlabBridge, LLMClient, _compact_episode_record, atomic_write_json,
    build_incident_suite, certify_incident_on_candidates, get_git_commit,
    run_b3b_llm_intent_enum_planner, run_b4_agentic_emergency_ran,
)

BASE_SEED = 20311203
ARMS = ("B3b_LLMIntent_EnumPlanner", "B4_Agentic_EmergencyRAN", "B4_PostApprovalEnum")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out_dir", type=Path)
    out = parser.parse_args().out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    suite = [i for i in build_incident_suite("full", BASE_SEED)
             if i["incident_id"].startswith("E3_") and 11 <= i["trial"] <= 16]
    # Use each of the six policy orders exactly once.
    orders = list(itertools.permutations(ARMS))
    orders = [orders[j] for j in (0, 3, 4, 5, 1, 2)]
    release = os.environ.get("RELEASE_GIT_COMMIT") or get_git_commit()
    if release == "unknown":
        raise ValueError("Set RELEASE_GIT_COMMIT when running from an archive.")
    manifest = {"release": release, "base_seed": BASE_SEED, "workers": 1,
                "max_t1_evals": 24, "max_clarifications": 1, "max_b4_steps": 10,
                "max_b4_tokens_per_call": 900, "cache": "disabled", "physics": "full",
                "incidents": [{"id": i["incident_id"], "seed": i["seed"], "subtype": i["subtype"],
                               "order": list(order)} for i, order in zip(suite, orders)]}
    assert len(suite) == len(orders) == 6
    path = out / "manifest.json"
    if path.exists() and json.loads(path.read_text(encoding="utf8")) != manifest:
        raise ValueError("Output directory belongs to another pilot.")
    atomic_write_json(path, manifest)
    (out / "state").write_text("RUNNING\n", encoding="utf8")
    with ERMatlabBridge(ER_DIR) as bridge:
        for case, order in zip(suite, orders):
            iid = case["incident_id"]
            cp = out / "certificates" / f"{iid}.json"
            if not cp.exists():
                atomic_write_json(cp, certify_incident_on_candidates(bridge, case))
            cert = json.loads(cp.read_text(encoding="utf8"))
            assert cert["incident_id"] == iid and cert["certified_infeasible_on_candidates"]
            assert cert["certified_post_clarify_feasible_28s"]
            for arm in order:
                record = out / "samples" / f"{iid}_{arm}.json"
                if not record.exists():
                    llm = LLMClient(trace_path=out / "llm_logs" / f"{iid}_{arm}.jsonl",
                                    timeout_s=75, min_interval_s=0.2,
                                    rate_lock_path=out / "llm_logs" / "llm_rate.lock")
                    if arm == ARMS[0]:
                        result = run_b3b_llm_intent_enum_planner(bridge, llm, case)
                    else:
                        result = run_b4_agentic_emergency_ran(
                            bridge, llm, case, enumerate_after_approval=arm == ARMS[2])
                    rec = _compact_episode_record(case, result)
                    rec["model"] = llm.model
                    assert llm.cache_hits == 0 and rec["policy"] == arm
                    atomic_write_json(record, rec)
                rec = json.loads(record.read_text(encoding="utf8"))
                assert (rec["incident_id"], rec["seed"], rec["policy"]) == (iid, case["seed"], arm)
                assert rec["guardrail_metrics"]["used_t1_evals"] <= 24
                assert rec["guardrail_metrics"]["used_clarifications"] <= 1
                print(iid, arm, "success", rec["serviceable_success"], "violations",
                      rec["guardrail_metrics"]["executed_violations"], "planning_s", rec["plan_delay_s"], flush=True)
    (out / "state").write_text("COMPLETED\n", encoding="utf8")


if __name__ == "__main__":
    main()
