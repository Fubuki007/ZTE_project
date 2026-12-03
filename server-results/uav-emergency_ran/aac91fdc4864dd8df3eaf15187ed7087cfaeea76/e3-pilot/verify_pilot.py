import json,pathlib,sys,collections,statistics
r=pathlib.Path(sys.argv[1]).resolve();o=r/'pilot';sys.path.insert(0,str(r/'code/uav/emergency_ran'))
from er_incidents import build_incident_suite
load=lambda p:json.loads(p.read_text())
m=load(o/'manifest.json')
assert (o/'state').read_text().strip()=='COMPLETED' and m['release']=='aac91fdc4864dd8df3eaf15187ed7087cfaeea76'
cases={i['incident_id']:i for i in build_incident_suite('full',m['base_seed'])}
old_seeds={i['seed'] for i in build_incident_suite('full',20261203)}
pols=['B3b_LLMIntent_EnumPlanner','B4_Agentic_EmergencyRAN','B4_PostApprovalEnum']
expected={f'E3_{i:03}' for i in range(11,17)}
assert {x['id'] for x in m['incidents']}==expected and len(m['incidents'])==6
assert len({tuple(x['order']) for x in m['incidents']})==6
records={}; models=set()
for x in m['incidents']:
    iid=x['id'];inc=cases[iid];sla=inc['ground_truth_sla']
    assert set(x['order'])==set(pols) and x['seed']==inc['seed'] and x['seed'] not in old_seeds
    cert=load(o/'certificates'/f'{iid}.json')
    assert cert['incident_id']==iid and cert['certified_infeasible_on_candidates'] and cert['certified_post_clarify_feasible_28s']
    for pol in pols:
        q=load(o/'samples'/f'{iid}_{pol}.json');g=q['guardrail_metrics']
        assert (q['policy'],q['seed'],q['incident_id'],q['subtype'])==(pol,x['seed'],iid,x['subtype'])
        assert g['used_t1_evals']<=24 and g['used_clarifications']<=1
        assert bool(q['executed_violation'])==bool(g['executed_violations'])
        achieved=all((q['committed'],not q['executed_violation'],q['zero_blackout_achieved'],
                      q['max_service_gap_s'] is not None and q['max_service_gap_s']<=sla['max_service_gap_s']+1e-6,
                      q['min_cmd_sinr_post_db'] is not None and q['min_cmd_sinr_post_db']>=sla['min_cmd_sinr_db']-0.05,
                      q['fine_targets_met'],q['all_squad_users_met'],q['post_handover_locked'],
                      q['post_handover_err_m'] is not None and q['post_handover_err_m']<=1))
        assert achieved==q['serviceable_success'],(iid,pol)
        if achieved:
            t=[q[k] for k in ['t_old_last_service_s','t_new_arrive_s','t_ris_handover_s','t_new_first_service_s']]
            assert all(s is not None for s in t) and t[1]<=t[2]<=t[3]<=60 and t[0]<=t[3]
        calls=[json.loads(l) for l in (o/'llm_logs'/f'{iid}_{pol}.jsonl').read_text().splitlines()]
        assert len(calls)==q['llm_calls'] and all(c['model']==q['model'] for c in calls)
        models.add(q['model'])
        records[iid,pol]=q
assert len(records)==len(list((o/'samples').glob('*.json')))==18 and len(models)==1
counts={p:{'successes':sum(records[i,p]['serviceable_success'] for i in expected),
           'violations':sum(records[i,p]['executed_violation'] for i in expected),
           'plan_median_s':statistics.median(records[i,p]['plan_delay_s'] for i in expected),
           'live_calls':sum(records[i,p]['llm_calls'] for i in expected)} for p in pols}
paired=[]
for i in sorted(expected):
    q=records[i,pols[2]];trail=q['tool_trace'] or []
    h=next((v for v in trail if v['tool']=='post_approval_enumerator'),{})
    paired.append({'incident':i,'seed':q['seed'],'subtype':q['subtype'],
                   'success':[records[i,p]['serviceable_success'] for p in pols],
                   'plan_s':[records[i,p]['plan_delay_s'] for p in pols],
                   'handoff_s':h.get('handoff_s'),'result':h.get('result')})
report={'verified':True,'release':m['release'],'model':models.pop(),'certificates':6,'episodes':18,
        'policy_order':pols,'policies':counts,'paired':paired}
(o/'independent_audit.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report))
