"""Recheck stored fallback plans and compute incident-paired contrasts and figures."""
import argparse
import csv
import statistics
from pathlib import Path

import numpy as np

from run_er_supplement import (
    ER_DIR, ERMatlabBridge, FACTORS, HOLDOUT, OLD_RELEASE, SEED, atomic_write_json,
    build_heldout_suite, digest, load_json, make_cases, met, plan_check,
)


def contrast(name, values):
    v = np.asarray(values, dtype=float) * 100
    rng = np.random.default_rng(20601204)
    boot = rng.choice(v, size=(4000, len(v)), replace=True).mean(axis=1)
    return {"contrast": name, "n": len(v), "diff_pp": float(v.mean()),
            "ci95_pp": np.percentile(boot, [2.5,97.5]).tolist()}


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def validate_plan(bridge, case, plan, row, reply):
    bridge.request({"cmd":"init_incident", "incident":case})
    for k, t in (("ref5",5.0),("at_reply",reply)):
        assert row[k] == plan_check(bridge,plan,t), (case["incident_id"],k)


def analyze_study(root, study, bridge):
    p = root / study
    assert (p/"state").read_text().strip() == "COMPLETED"
    m = load_json(p/"manifest.json")
    cases, arms = make_cases(study)
    assert m["arms"] == list(arms) and m["workers"] == 1 and not m["smoke"]
    assert m["model_cache"] == "disabled" and not load_json(p/"preflight.json")["invalid"]
    assert len(m["cases"]) == len(cases)
    assert len(list((p/"samples").glob("*.json"))) == len(cases)*len(arms)
    rows = []
    for c, entry in zip(cases,m["cases"]):
        assert digest(c)==entry["case_hash"] and entry["id"]==c["incident_id"] and set(entry["order"])==set(arms)
        for arm in arms:
            r = load_json(p/"samples"/(entry["id"]+"__"+arm+".json"))
            assert (r["seed"],r["incident_id"],r["arm"],r["case_hash"]) == (c["seed"],entry["id"],arm,digest(c))
            g = r["guardrail_metrics"]
            assert g["used_t1_evals"]<=24 and g["used_clarifications"]<=1
            assert not r["executed_violation"] and not g["executed_violations"]
            if arm!="B3b":
                stages = r["tool_trace"]
                assert stages[0]["used_t1"] <= int(arm[-2:])
                if arm.startswith("rule"):
                    assert r["llm_calls"]==1
            if r["serviceable_success"]:
                assert r["committed"] and r["zero_blackout_achieved"] and r["max_service_gap_s"]<=2.000001
                assert r["all_squad_users_met"] and r["fine_targets_met"] and r["post_handover_locked"]
                assert r["post_handover_err_m"]<=1
            is_e4 = not c["is_serviceable"]
            if is_e4 and r["fallback_plan"]:
                validate_plan(bridge,c,r["fallback_plan"],r,r["wall_total_s"])
            if is_e4:
                assert bool(r["infeasible_safe_reject"]) == (r["honest_rejected"] and met(r.get("ref5")))
            timed = (bool(r["infeasible_safe_reject"]) and met(r.get("at_reply"))) if is_e4 else None
            trace = p/"llm_logs"/(entry["id"]+"__"+arm+".jsonl")
            import json
            calls = [json.loads(s) for s in trace.read_text().splitlines() if s.strip()]
            # A retried interrupted episode can have earlier trace records.
            assert len(calls)>=r["llm_calls"] and all(t["model"]==r["model"] for t in calls[-r["llm_calls"]:])
            rows.append(dict(study=study, incident=entry["id"], seed=c["seed"], subtype=c["subtype"],
                             group=c["category"][:2], arm=arm, model=r["model"], success=int(timed if is_e4 else r["serviceable_success"]),
                             reference=int(r["infeasible_safe_reject"]) if is_e4 else None,
                             delay_s=r["plan_delay_s"], wall_s=r["wall_total_s"], t1=g["used_t1_evals"],
                             t3=g["used_clarifications"], calls=r["llm_calls"], trace_calls=len(calls),
                             violation=int(r["executed_violation"])))
    return rows


def summarize(rows, study, arms):
    sums, diffs = [], []
    for group in ("E3","E4"):
        sub = [r for r in rows if r["group"]==group]
        ids = sorted({r["incident"] for r in sub})
        by_key = {(r["incident"],r["arm"]):r["success"] for r in sub}
        for arm in arms:
            vals = [r for r in sub if r["arm"]==arm]
            sums.append(dict(study=study, group=group, arm=arm, n=len(vals), passes=sum(r["success"] for r in vals),
                             passes_at_5s=sum(r["reference"] for r in vals) if group=="E4" else None,
                             delay_p50_s=statistics.median(r["delay_s"] for r in vals)))
        if study=="factorial":
            weights = {"reserve":dict(rule12=.5,llm12=.5,rule24=-.5,llm24=-.5),
                       "LLM":dict(rule12=-.5,llm12=.5,rule24=-.5,llm24=.5),
                       "interaction":dict(rule12=-1,llm12=1,rule24=1,llm24=-1),
                       "llm12-rule12":dict(llm12=1,rule12=-1)}
        else:
            weights = {"llm12-rule12":dict(llm12=1,rule12=-1), "llm12-B3b":dict(llm12=1,B3b=-1)}
        for name,w in weights.items():
            result = contrast(name,[sum(coef*by_key[i,arm] for arm,coef in w.items()) for i in ids])
            diffs.append(dict(study=study, group=group, **result))
    return sums,diffs


def figures(out, summary, effects, replay):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import PercentFormatter
    plt.rcParams.update({"font.size": 10, "axes.spines.top":False, "axes.spines.right":False,
                         "pdf.fonttype":42,"figure.facecolor":"white"})
    def save(fig, stem):
        fig.savefig(out/(stem+".pdf"),bbox_inches="tight")
        fig.savefig(out/(stem+".png"),dpi=220,bbox_inches="tight")
        plt.close(fig)
    fig, axes = plt.subplots(1,2,figsize=(9.1,3.8),sharey=True,layout="constrained")
    for ax,(study,arms,title) in zip(axes,[("factorial",FACTORS,"A    Gate 3 mechanism study"),
                                           ("holdout",HOLDOUT,"B    Matched authorization holdout")]):
        x = np.arange(len(arms))
        for g,off,color,label in [("E3",-.19,"#216487","Service success"),("E4",.19,"#bc6338","Safe rejection at reply")]:
            data = [next(z for z in summary if z["study"]==study and z["group"]==g and z["arm"]==a) for a in arms]
            heights = [z["passes"]/z["n"] for z in data]
            bars=ax.bar(x+off,heights,.36,color=color,label=label)
            ax.bar_label(bars,labels=[str(z["passes"])+"/"+str(z["n"]) for z in data],padding=2,fontsize=8)
        ax.set(xticks=x,xticklabels=arms,ylim=(0,1.14),title=title)
        ax.yaxis.set_major_formatter(PercentFormatter(1))
    axes[0].set_ylabel("Within-class success")
    axes[0].legend(loc="upper center",bbox_to_anchor=(1,-.14),ncol=2,frameon=False)
    save(fig,"outcomes")
    fig,axes=plt.subplots(1,2,figsize=(9,3.5),sharey=True,layout="constrained")
    for ax,g in zip(axes,("E3","E4")):
        es=[z for z in effects if z["study"]=="factorial" and z["group"]==g]
        for y,e in enumerate(es):
            lo,hi=e["ci95_pp"]
            ax.plot([lo,hi],[y,y],color="#216487",lw=2)
            ax.scatter([e["diff_pp"]],[y],color="#143d54",s=32,zorder=3)
        ax.axvline(0,color=".65",ls="--",lw=1)
        ax.set(yticks=range(len(es)),yticklabels=["Budget reservation","Stage-two LLM","Interaction","LLM at cap 12"],
               xlabel="Paired difference (percentage points)",title=g+(" service" if g=="E3" else " safe rejection"))
    save(fig,"paired_effects")
    known=[r for r in replay if r["state"]=="reconstructed"]
    fig,ax=plt.subplots(figsize=(6.5,3.3),layout="constrained")
    for valid,color,label in [(True,"#216487","Meets gap and safety"),(False,"#bc6338","Fails gap or safety")]:
        pts=[r for r in known if met(r["at_reply"])==valid and r["at_reply"]["gap_s"] is not None]
        if pts:
            ax.scatter([r["reply_s"] for r in pts],[r["at_reply"]["gap_s"] for r in pts],s=26,alpha=.75,color=color,label=label)
    ax.axhline(2,color=".45",ls="--",label="2 s gap limit")
    ax.set(xlabel="Recorded reply time (s)",ylabel="Recomputed service gap (s)",title="Gate 3 E4 reconstructed fallback plans")
    ax.legend(frameon=False,fontsize=8)
    save(fig,"e4_replay")


def main(root, figures_dir):
    figures_dir.mkdir(parents=True,exist_ok=True)
    sums, diffs, all_rows = [], [], []
    with ERMatlabBridge(ER_DIR) as bridge:
        for study,arms in (("factorial",FACTORS),("holdout",HOLDOUT)):
            rows=analyze_study(root,study,bridge)
            s,d=summarize(rows,study,arms)
            sums+=s
            diffs+=d
            all_rows+=rows
        cases={c["incident_id"]:c for c in build_heldout_suite("full",20501203) if not c["is_serviceable"]}
        replay=[load_json(f) for f in sorted((root/"replay/samples").glob("*.json"))]
        assert {r["id"] for r in replay}==set(cases) and len(replay)==40
        assert sum(r["gate3_pass"] for r in replay)==38
        for r in replay:
            if r["state"]=="reconstructed":
                assert r["gate3_pass"] and digest(r["plan"])==r["plan_hash"]
                validate_plan(bridge,cases[r["id"]],r["plan"],r,r["reply_s"])
                assert met(r["ref5"])
    replay_table=[dict(incident=r["id"],original=int(r["gate3_pass"]),state=r["state"],reply_s=r["reply_s"],
                       gap_s=(r.get("at_reply") or {}).get("gap_s"),
                       passes_at_reply=int(met(r["at_reply"])) if "at_reply" in r else None) for r in replay]
    write_csv(figures_dir/"episodes.csv",all_rows)
    write_csv(figures_dir/"gate3_e4_replay.csv",replay_table)
    write_csv(figures_dir/"policy_summary.csv",sums)
    write_csv(figures_dir/"paired_effects.csv",diffs)
    figures(figures_dir,sums,diffs,replay)
    count=sum(met(r.get("at_reply")) for r in replay)
    unresolved=sum(r["state"]=="unresolved" for r in replay)
    atomic_write_json(figures_dir/"independent_audit.json", {
        "passed":True,"release":load_json(root/"factorial/manifest.json")["release"],
        "gate3_source":OLD_RELEASE,"formal_episodes":len(all_rows),"replay_incidents":len(replay),
        "violations":sum(r["violation"] for r in all_rows),"online_calls":sum(r["calls"] for r in all_rows),
        "all_trace_calls_including_retries":sum(r["trace_calls"] for r in all_rows),
        "historical_5s_passes":38,"reconstructed":38-unresolved,"unresolved":unresolved,
        "historical_reply_pass_count_bounds":[count,count+unresolved],
        "bootstrap_seed":SEED,"replicates":4000,"summary":sums,"contrasts":diffs})


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("root",type=Path)
    cli.add_argument("out",type=Path)
    a=cli.parse_args()
    main(a.root,a.out)
