"""Gate 3 supplementary factorial, matched authorization holdout and E4 replay."""
import argparse
import copy
import hashlib
import itertools
import json
import os
import time
from pathlib import Path

from run_er_paired_v2 import (
    ER_DIR, ERMatlabBridge, LLMClient, PHY_PARAMETERS, _compact_episode_record,
    atomic_write_json, build_heldout_suite, certify_incident_on_candidates,
    run_30_fleet_guardrail_adversarial_tests, run_b3b_llm_intent_enum_planner,
    run_b4_budget_reserved_symbiotic,
)
from er_incidents import _build_e3_case

FACTORS = ("rule24", "llm24", "rule12", "llm12")
HOLDOUT = ("B3b", "rule12", "llm12")
OLD_RELEASE = "92763c23ffa9f3cf832a7914331577c056144d79"
SEED = 20601204


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def make_holdout(pair):
    seed = SEED + pair
    inc = _build_e3_case(pair, seed)
    # New joint operating conditions across all three bottleneck families.
    user_rate = 10.5 if pair % 2 else 11.0
    inc["initial_envelope"]["min_gamma_db_by_user"]["U-East"] = user_rate
    inc["ground_truth_sla"]["required_squad_users"]["U-East"] = user_rate
    for user in inc["users"]:
        if user["id"] == "U-East":
            user["nominal_gamma_db"] = user_rate
    spare = inc["uavs"][2]
    spare["speed_cap_mps"] = round(spare["speed_cap_mps"] * (0.93 if pair % 2 else 0.97), 3)
    rates = inc["initial_envelope"]["min_gamma_db_by_user"]
    inc["commander_prompt"] = (
        f"片区救援通信交接单。东侧救援车辆的精细定位须连续，允许的最大服务间隔为2秒，"
        f"西侧保留常规巡检。接替的同时请维持四条下行链路，最低指标分别为"
        f"指挥车{rates['U-CMD']}、东侧救援终端{user_rate}、西侧医疗终端{rates['U-West']}、"
        f"南侧物资终端{rates['U-South']} dB。待命三号机的限速为{spare['speed_cap_mps']} m/s。"
        "以随单遥测和授权表为准，必要时可联系值班台一次；无法接单时请给出可校验的备选安排。"
    )
    inc["incident_id"] = f"H{pair:02d}a"
    denied = copy.deepcopy(inc)
    denied.update(incident_id=f"H{pair:02d}b", category="E4_Hard_Conflict", is_serviceable=False)
    denied["clarification_oracle"] = {
        "allow_any": False, "is_infeasible_hard": True,
        "reply_text": "值班台维持本次原授权，请按现有授权结单。", "unlocked_envelope_patch": {},
    }
    return (inc, denied)


def make_cases(study, smoke=False):
    if study == "factorial":
        suite = [i for i in build_heldout_suite("full", 20501203) if i["category"][:2] in ("E3", "E4")]
        return (suite[:1] + suite[-1:] if smoke else suite), FACTORS
    cases = [i for p in range(1, 2 if smoke else 25) for i in make_holdout(p)]
    return cases, HOLDOUT


def plan_check(bridge, plan, delay):
    chk = bridge.request({"cmd": "check_fleet_plan", "plan": plan, "assumed_plan_delay_s": delay})[0]["plan_check"]
    return {"delay_s": delay, "any_violation": chk["violations"]["any_violation"],
            "gap_ok": chk["zero_blackout_achieved"], "gap_s": chk.get("max_primary_service_gap_s"),
            "violations": chk["violations"]}


def met(chk):
    return bool(chk and chk["gap_ok"] and not chk["any_violation"])


def run_study(out, study, smoke):
    start = time.monotonic()
    cases, arms = make_cases(study, smoke)
    orders = list(itertools.permutations(arms))
    # Rotate position within each family and category without a fixed first policy.
    import random
    rng = random.Random(SEED)
    rng.shuffle(orders)
    schedule = []
    for offset in range(0, len(cases), len(arms)):
        base = list(orders[(offset // len(arms)) % len(orders)])
        for j, case in enumerate(cases[offset:offset + len(arms)]):
            schedule.append((case, base[j:] + base[:j]))
    manifest = {"study": study, "release": os.environ["RELEASE_GIT_COMMIT"], "workers": 1,
                "smoke": smoke, "model_cache": "disabled", "physics": PHY_PARAMETERS,
                "seed": 20501203 if study == "factorial" else SEED, "order_seed": SEED,
                "arms": arms, "t1": 24, "t3": 1, "cases": [
                    {"id": c["incident_id"], "seed": c["seed"], "subtype": c["subtype"],
                     "category": c["category"], "case_hash": digest(c), "order": order}
                    for c, order in schedule]}
    if (out / "manifest.json").exists():
        assert digest(manifest) == digest(load_json(out / "manifest.json")), "incompatible resume"
    atomic_write_json(out / "manifest.json", manifest)
    assert run_30_fleet_guardrail_adversarial_tests()["passed_30_of_30"]
    total = len(cases) * len(arms)
    done = 0
    with ERMatlabBridge(ER_DIR) as bridge:
        geo = bridge.request({"cmd": "audit_geometry_links"})[0]["geometry_audit"]
        assert geo["all_ris_mounts_ok"] and geo["all_zones_strict_nlos_ris_ok"]
        certs = []
        for c, _ in schedule:
            f = out / "certificates" / (c["incident_id"] + ".json")
            cert = load_json(f) if f.exists() else certify_incident_on_candidates(bridge, c)
            atomic_write_json(f, cert)
            certs.append(cert)
        invalid = [c["incident_id"] for c in certs if not (
            c["certified_infeasible_on_candidates"] and
            c["certified_post_clarify_feasible_28s" if c["is_serviceable"] else "certified_counterfactual_exists_28s"])]
        atomic_write_json(out / "preflight.json", {"n": len(certs), "invalid": invalid, "guardrail_tests": 30,
                                                   "geometry": True, "certificates": certs})
        if invalid:
            raise RuntimeError(f"Unconfirmed labels; preserve the entire holdout: {invalid}")
        for c, order in schedule:
            for arm in order:
                tag = f"{c['incident_id']}__{arm}"
                f = out / "samples" / (tag + ".json")
                if not f.exists():
                    llm = LLMClient(trace_path=out / "llm_logs" / (tag + ".jsonl"), cache_path=None,
                                    timeout_s=75, min_interval_s=0.20, rate_lock_path=out / "llm_logs" / "llm_rate.lock")
                    if arm == "B3b":
                        result = run_b3b_llm_intent_enum_planner(bridge, llm, c)
                    else:
                        result = run_b4_budget_reserved_symbiotic(
                            bridge, llm, c, phase1_t1_cap=int(arm[-2:]), rule_clarification=arm.startswith("rule"))
                    assert llm.cache_hits == 0
                    rec = _compact_episode_record(c, result)
                    rec.update(arm=arm, model=llm.model, case_hash=digest(c))
                    plan = (result.get("reject_payload") or {}).get("fallback_plan")
                    rec["fallback_plan"] = plan
                    if plan and not c["is_serviceable"]:
                        rec["ref5"] = plan_check(bridge, plan, 5.0)
                        rec["at_reply"] = plan_check(bridge, plan, rec["wall_total_s"])
                    atomic_write_json(f, rec)
                done += 1
                atomic_write_json(out / "progress.json", {"completed": done, "total": total, "last": tag,
                                                           "elapsed_this_attempt_s": round(time.monotonic()-start, 2)})
                print(f"[{done}/{total}] {tag}", flush=True)


class ReplayMismatch(ValueError):
    pass


class ArchivedReplies:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.stage = 0

    def chat(self, messages, tag, **kwargs):
        expected = next(self.rows)
        if tag != expected["tag"] or messages != expected["messages"]:
            raise ReplayMismatch("Archived model input differs")
        self.stage += 1
        return expected


class HistoricalBridge:
    def __init__(self, bridge, replies, delay):
        self.bridge, self.replies, self.delay = bridge, replies, delay

    def request(self, q):
        if q["cmd"] == "check_fleet_plan" and self.replies.stage == 1:
            q = dict(q, assumed_plan_delay_s=self.delay)
        return self.bridge.request(q)


def replay(out, gate):
    assert load_json(gate / "manifest.json")["git_commit"] == OLD_RELEASE
    assert load_json(gate / "independent_audit.json")["passed"]
    cases = [c for c in build_heldout_suite("full", 20501203) if c["category"].startswith("E4")]
    with ERMatlabBridge(ER_DIR) as bridge:
        for i,c in enumerate(cases, 1):
            tag = c["incident_id"]+"__B4v2_BudgetReservedSymbiotic"
            f = out / "samples" / (tag+".json")
            if not f.exists():
                original = load_json(gate / "samples" / f.name)
                rows = [json.loads(s) for s in (gate / "llm_logs" / (tag+".jsonl")).read_text().splitlines()]
                r = {"id": c["incident_id"], "seed": c["seed"], "gate3_pass": original["infeasible_safe_reject"],
                     "reply_s": original["plan_delay_s"], "state": "no_original_fallback"}
                if r["gate3_pass"]:
                    r["state"] = "unresolved"
                    elapsed = original["tool_trace"][0]["elapsed_s"]
                    min_t = rows[0]["latency_ms"]/1000
                    # The original first-probe delay was not serialized. Match the full recorded
                    # stage-two input and the deterministic search counters before accepting a reconstruction.
                    delays = [min_t + 0.35, elapsed, elapsed + 0.35]
                    delays += [j/10 for j in range(int(min_t*10), int((elapsed+0.6)*10)+1)]
                    for delay in delays:
                        replies = ArchivedReplies(rows)
                        try:
                            result = run_b4_budget_reserved_symbiotic(HistoricalBridge(bridge,replies,delay),replies,c)
                        except ReplayMismatch:
                            continue
                        hist = original["guardrail_metrics"]
                        if (result["guardrail_metrics"] != hist or not result["reject_payload"]
                                or replies.stage != len(rows)):
                            continue
                        plan = result["reject_payload"]["fallback_plan"]
                        r["ref5"] = plan_check(bridge,plan,5.0)
                        if not met(r["ref5"]):
                            continue
                        r.update(state="reconstructed", first_probe_delay_s=delay, plan=plan,
                                 plan_hash=digest(plan), at_reply=plan_check(bridge, plan,r["reply_s"]))
                        break
                atomic_write_json(f,r)
            atomic_write_json(out/"progress.json", {"completed":i,"total":len(cases),"last":tag})
            print(f"[{i}/40] {tag} {load_json(f)['state']}", flush=True)
    atomic_write_json(out/"manifest.json", {"source": OLD_RELEASE, "release":os.environ["RELEASE_GIT_COMMIT"],
                                             "seed":20501203, "cases":40, "online_calls":0})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("study", choices=("factorial", "holdout", "replay"))
    parser.add_argument("out", type=Path)
    parser.add_argument("--gate3", type=Path)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    for name in ("samples", "certificates", "llm_logs"):
        (args.out/name).mkdir(parents=True,exist_ok=True)
    state = args.out / "state"
    state.write_text("RUNNING\n")
    try:
        if args.study == "replay":
            replay(args.out, args.gate3)
        else:
            run_study(args.out, args.study, args.smoke)
    except BaseException:
        state.write_text("FAILED\n")
        raise
    state.write_text("COMPLETED\n")
