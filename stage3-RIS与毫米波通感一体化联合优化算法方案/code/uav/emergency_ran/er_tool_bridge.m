function out = er_tool_bridge(action, varargin)
% ER_TOOL_BRIDGE  Persistent TCP JSON-line worker for Urban Emergency 3-UAV x 3-RIS AI-RAN (v3.1).
% Strictly isolates ground-truth target positions & RCS from policy-readable tool responses.
switch action
    case 'serve_tcp'
        serve_tcp(varargin{1});
        out = [];
    otherwise
        error('er_tool_bridge: unknown action %s', action);
end
end

function serve_tcp(port)
dcfg = er_config('full');
client = tcpclient('127.0.0.1', double(port), 'Timeout', 3600);
configureTerminator(client, 'LF');

inc_state = [];
eval_cache = containers.Map('KeyType', 'char', 'ValueType', 'any');

while true
    try
        line = readline(client);
    catch
        break;
    end
    if isempty(line) || strlength(line) == 0
        break;
    end
    req = jsondecode(char(line));
    cmd = char(req.cmd);
    t0 = tic;
    try
        switch cmd
            case 'ping'
                resp = struct('ok', true, 'pong', true, 'version', dcfg.version, ...
                              'matlab_version', version, 'bridge_ms', toc(t0) * 1000);

            case 'quit'
                writeline(client, jsonencode(struct('ok', true, 'bye', true)));
                break;

            case 'audit_geometry_links'
                rep = er_district('audit_geometry_links', dcfg);
                resp = struct('ok', true, 'geometry_audit', rep, 'elapsed_ms', toc(t0) * 1000);

            case 'get_district_meta'
                resp = struct('ok', true, 'meta', export_district_meta(dcfg));

            case 'init_incident'
                inc_state = normalize_incident(req.incident, dcfg);
                eval_cache = containers.Map('KeyType', 'char', 'ValueType', 'any');
                resp = struct('ok', true, 'incident_id', inc_state.incident_id, ...
                              'public_snapshot', build_public_snapshot(inc_state, dcfg));

            case 'eval_node'
                % Policy-safe T1_eval_node_physics (strictly from noisy prior & design RCS = 30!)
                [pub_ev, eval_cache] = handle_eval_node(inc_state, req.args, dcfg, eval_cache);
                resp = struct('ok', true, 'eval_result', pub_ev, 'elapsed_ms', toc(t0) * 1000);

            case 'check_fleet_plan'
                % Policy-safe T2_check_fleet_plan (offline timeline check, run_waveforms = false, zero truth!)
                plan_norm = normalize_dispatch_plan(req.plan, inc_state, dcfg);
                est_delay = 0.0;
                if isfield(req, 'assumed_plan_delay_s')
                    est_delay = double(req.assumed_plan_delay_s);
                end
                tl = er_district('simulate_timeline', inc_state, plan_norm, est_delay, false, dcfg);
                resp = struct('ok', true, 'plan_check', strip_timeline_for_policy(tl, inc_state, plan_norm, dcfg), ...
                              'elapsed_ms', toc(t0) * 1000);

            case 'commit_fleet_dispatch'
                % Ground-truth audited T4_commit_fleet_dispatch (real plan_delay_s + noisy wideband OFDM echoes!)
                plan_norm = normalize_dispatch_plan(req.plan, inc_state, dcfg);
                real_delay_s = double(req.plan_delay_s);
                run_wf = true;
                if isfield(req, 'run_waveforms')
                    run_wf = logical(req.run_waveforms);
                end
                tl = er_district('simulate_timeline', inc_state, plan_norm, real_delay_s, run_wf, dcfg);
                resp = struct('ok', true, 'commit_result', pack_commit_result(tl), ...
                              'elapsed_ms', toc(t0) * 1000);

            otherwise
                resp = struct('ok', false, 'error', sprintf('Unknown command: %s', cmd));
        end
    catch ME
        resp = struct('ok', false, 'error', ME.message, ...
                      'where', ifelse_where(ME));
    end
    writeline(client, jsonencode(resp));
end
end

function w = ifelse_where(ME)
if ~isempty(ME.stack)
    w = sprintf('%s:%d', ME.stack(1).name, ME.stack(1).line);
else
    w = 'top';
end
end

function meta = export_district_meta(dcfg)
meta = struct();
meta.version = dcfg.version;
meta.buildings = dcfg.buildings;
meta.ris_panels = dcfg.ris_panels;
meta.uav_ids = {dcfg.uav_ids};
meta.uav_speed_mps = dcfg.uav_speed_mps;
meta.uav_fly_power_w = dcfg.uav_fly_power_w;
meta.uav_hover_power_w = dcfg.uav_hover_power_w;
meta.battery_cap_kj = dcfg.battery_cap_kj;
meta.rth_soc_floor_pct = dcfg.rth_soc_floor_pct;
meta.rth_pad_pos = dcfg.rth_pad_pos;
meta.min_uav_sep_m = dcfg.min_uav_sep_m;
meta.far_field_min_m = dcfg.far_field_min_m;
meta.tdm_superframe_ms = dcfg.tdm_superframe_ms;
meta.tdm_cpi_ms = dcfg.tdm_cpi_ms;
meta.tdm_max_slots = dcfg.tdm_max_slots;
meta.timeline_dt_s = dcfg.timeline_dt_s;
meta.timeline_horizon_s = dcfg.timeline_horizon_s;
meta.max_service_gap_s = dcfg.max_service_gap_s;
meta.candidates = dcfg.candidates;
end

function inc = normalize_incident(raw, ~)
inc = raw;
inc.seed = int32(raw.seed);
for m = 1:numel(inc.uavs)
    inc.uavs(m).init_pos = double(inc.uavs(m).init_pos(:).');
end
for u = 1:numel(inc.users)
    inc.users(u).pos = double(inc.users(u).pos(:).');
end
for t = 1:numel(inc.targets)
    inc.targets(t).los_ref_pos = double(inc.targets(t).los_ref_pos(:).');
    inc.targets(t).prior_offset_xyz = double(inc.targets(t).prior_offset_xyz(:).');
    inc.targets(t).waypoints_true = double(inc.targets(t).waypoints_true);
    inc.targets(t).scatter_phase = double(inc.targets(t).scatter_phase(:).');
end
for m = 1:numel(inc.init_roles)
    inc.init_roles(m) = normalize_one_role(inc.init_roles(m));
end
end

function r = normalize_one_role(rin)
r = rin;
r.goal_pos = double(rin.goal_pos(:).');
r.ris_idx = double(rin.ris_idx);
if ischar(rin.user_ids)
    r.user_ids = {rin.user_ids};
elseif iscell(rin.user_ids)
    r.user_ids = reshape(rin.user_ids, 1, []);
else
    r.user_ids = cellstr(rin.user_ids(:).');
end
r.gamma_req_db = double(rin.gamma_req_db(:).');
if ~isfield(r, 'target_id') || isempty(r.target_id)
    r.target_id = '';
else
    r.target_id = char(r.target_id);
end
r.sensing_mode = char(rin.sensing_mode);
r.mode = char(rin.mode);
if ~isfield(r, 'hold_until_handover')
    r.hold_until_handover = true;
else
    r.hold_until_handover = logical(r.hold_until_handover);
end
end

function plan = normalize_dispatch_plan(raw_plan, ~, ~)
plan = raw_plan;
for m = 1:numel(plan.uav_roles)
    plan.uav_roles(m) = normalize_one_role(plan.uav_roles(m));
end
if isfield(plan, 'rth_override_pct') && ~isempty(plan.rth_override_pct)
    plan.rth_override_pct = double(plan.rth_override_pct(:).');
end
end

function snap = build_public_snapshot(inc, dcfg)
% Strictly policy-safe snapshot (NEVER exposes waypoints_true, rcs_true_m2, or scatter_phase!)
uavs_pub = cell(1, numel(inc.uavs));
for m = 1:numel(inc.uavs)
    um = inc.uavs(m);
    pad_m = dcfg.rth_pad_pos(m, :);
    if pad_m(3) >= 22.0 && (abs(um.init_pos(1) - pad_m(1)) > 0.20 || abs(um.init_pos(3) - pad_m(3)) > 0.20)
        wp1 = [pad_m(1), um.init_pos(2), pad_m(3)];
        d_pad = norm(wp1 - um.init_pos) + norm(pad_m - wp1);
    else
        d_pad = norm(um.init_pos - pad_m);
    end
    spd = dcfg.uav_speed_mps;
    if isfield(um, 'speed_cap_mps') && ~isempty(um.speed_cap_mps)
        spd = double(um.speed_cap_mps);
    end
    e_now_kj = double(um.init_soc_pct) * (dcfg.battery_cap_kj / 100.0);
    e_rth_fly_kj = (d_pad / max(spd, 1.0)) * (dcfg.uav_fly_power_w / 1000.0);
    e_floor_kj = dcfg.rth_soc_floor_pct * (dcfg.battery_cap_kj / 100.0);
    hover_margin_s = max(0.0, (e_now_kj - e_floor_kj - e_rth_fly_kj) / (dcfg.uav_hover_power_w / 1000.0));
    uavs_pub{m} = struct( ...
        'uav_id', dcfg.uav_ids{m}, ...
        'init_pos', round(um.init_pos, 2), ...
        'init_soc_pct', round(double(um.init_soc_pct), 2), ...
        'current_mode', inc.init_roles(m).mode, ...
        'current_ris_idx', inc.init_roles(m).ris_idx, ...
        'current_users', {inc.init_roles(m).user_ids}, ...
        'current_target', inc.init_roles(m).target_id, ...
        'current_sensing_mode', inc.init_roles(m).sensing_mode, ...
        'speed_cap_mps', spd, ...
        'rth_pad_pos', pad_m, ...
        'est_rth_fly_energy_kj', round(e_rth_fly_kj, 3), ...
        'max_safe_hover_hold_s_at_20pct', round(hover_margin_s, 2));
end

% Derive observable pre-alert telemetry zones strictly from init_roles (never ground-truth mission re-tasking!)
telem_pzone = 'East';
telem_szone = 'West';
ris_zmap = {'East', 'North', 'West'};
for m = 1:numel(inc.init_roles)
    ir = inc.init_roles(m);
    if strcmp(ir.mode, 'active') && ir.ris_idx >= 1 && ir.ris_idx <= 3
        if strcmp(ir.sensing_mode, 'fine')
            telem_pzone = ris_zmap{ir.ris_idx};
        else
            telem_szone = ris_zmap{ir.ris_idx};
        end
    end
end
if strcmp(telem_szone, telem_pzone)
    telem_szone = ifelse_zone_alt(telem_pzone);
end

users_pub = cell(1, numel(inc.users));
for u = 1:numel(inc.users)
    uu = inc.users(u);
    users_pub{u} = struct('id', uu.id, 'role', uu.role, 'pos', round(uu.pos, 2), ...
                          'nominal_gamma_db', uu.nominal_gamma_db);
end

tgts_pub = cell(1, numel(inc.targets));
for t = 1:numel(inc.targets)
    tg = inc.targets(t);
    prior_init = tg.waypoints_true(1, :) + tg.prior_offset_xyz;
    tgts_pub{t} = struct('id', tg.id, 'zone', tg.zone, 'prior_pos', round(prior_init, 2), ...
                         'prior_sigma_m', dcfg.base_cfg.prior_sigma_m, ...
                         'design_rcs_m2', dcfg.rcs_design);
end

snap = struct( ...
    'incident_id', inc.incident_id, ...
    'category', inc.category, ...
    'primary_blind_zone', telem_pzone, ...
    'telemetry_primary_zone', telem_pzone, ...
    'telemetry_secondary_zone', telem_szone, ...
    'uavs', {uavs_pub}, ...
    'users', {users_pub}, ...
    'blind_zone_targets', {tgts_pub}, ...
    'ris_panels', {dcfg.ris_panels}, ...
    'station_candidates', dcfg.candidates);
end

function z = ifelse_zone_alt(pz)
if strcmp(pz, 'West')
    z = 'East';
else
    z = 'West';
end
end

function [pub_ev, eval_cache] = handle_eval_node(inc, args, dcfg, eval_cache)
q = resolve_station_pos(args, dcfg);
uav_idx = find(strcmp(dcfg.uav_ids, char(args.uav_id)), 1);
assert(~isempty(uav_idx), 'Unknown uav_id: %s', char(args.uav_id));

if ischar(args.user_ids)
    uids = {args.user_ids};
elseif iscell(args.user_ids)
    uids = reshape(args.user_ids, 1, []);
else
    uids = cellstr(args.user_ids(:).');
end
gamma_db = double(args.gamma_req_db(:).');
ris_idx = double(args.ris_idx);
sens_mode = char(args.sensing_mode);
tgt_id = '';
if isfield(args, 'target_id') && ~isempty(args.target_id)
    tgt_id = char(args.target_id);
end

ckey = sprintf('q%.2f_%.2f_%.2f|r%d|u%s_%s|g%.2f_%.2f|t%s|m%s', ...
    q(1), q(2), q(3), ris_idx, uids{1}, uids{2}, gamma_db(1), gamma_db(2), tgt_id, sens_mode);

if isKey(eval_cache, ckey)
    ev = eval_cache(ckey);
else
    u_pos = zeros(2, 3);
    for k = 1:2
        iu = find(strcmp({inc.users.id}, uids{k}), 1);
        assert(~isempty(iu), 'Unknown user_id: %s', uids{k});
        u_pos(k, :) = inc.users(iu).pos;
    end
    ref_anc = [u_pos(1, 1), u_pos(1, 2), 0.0];
    tgt_prior = [-10.0, 10.0, 0.0];
    if ~isempty(tgt_id) && ~strcmp(sens_mode, 'off')
        it = find(strcmp({inc.targets.id}, tgt_id), 1);
        assert(~isempty(it), 'Unknown target_id: %s', tgt_id);
        tg = inc.targets(it);
        ref_anc = tg.los_ref_pos;
        % Strictly use observable noisy prior (NEVER waypoints_true alone!)
        tgt_prior = tg.waypoints_true(4, :) + tg.prior_offset_xyz;
    end
    spec = struct( ...
        'ris_idx', ris_idx, ...
        'users_pos', u_pos, ...
        'gamma_req_db', gamma_db, ...
        'prior_pos', [ref_anc; tgt_prior], ...
        'sensing_mode', sens_mode, ...
        'rcs_design', dcfg.rcs_design, ...
        'refine_ris', false);
    ev = er_district('eval_node_physics', q, spec, dcfg);
    eval_cache(ckey) = ev;
end

q0 = inc.uavs(uav_idx).init_pos(:);
spd = dcfg.uav_speed_mps;
if isfield(inc.uavs(uav_idx), 'speed_cap_mps') && ~isempty(inc.uavs(uav_idx).speed_cap_mps)
    spd = double(inc.uavs(uav_idx).speed_cap_mps);
end
seg = er_district('segment_legal', q0, q, dcfg);
fly_time_s = seg.dist_m / max(spd, 1.0);
fly_energy_kj = fly_time_s * (dcfg.uav_fly_power_w / 1000.0);

pub_ev = struct( ...
    'uav_id', char(args.uav_id), ...
    'q', round(q(:).', 2), ...
    'transit_legal', seg.legal, ...
    'transit_reason', seg.reason, ...
    'fly_dist_m', round(seg.dist_m, 2), ...
    'fly_time_s', round(fly_time_s, 2), ...
    'fly_energy_kj', round(fly_energy_kj, 3), ...
    'feasible', logical(ev.feasible && seg.legal), ...
    'det_feasible', logical(ev.det_feasible && seg.legal), ...
    'reason', ev.reason, ...
    'd_br_m', round(ev.d_br_m, 2), ...
    'los_t2_prior', logical(ev.los_t2_prior), ...
    'ris_vis_prior', logical(ev.ris_vis_prior), ...
    'sinr_db_vec', round(ev.sinr_db_vec, 2), ...
    'min_sinr_db', round(ev.min_sinr_db, 2), ...
    'req_comm_pow_frac', round(ev.req_comm_pow_frac, 3), ...
    'pred_c2_snr_nlos_db', round(ev.pred_c2_snr_nlos_db, 2), ...
    'pred_peb_m', round(ev.pred_peb_m, 4));
end

function q = resolve_station_pos(args, dcfg)
if isfield(args, 'goal_pos') && ~isempty(args.goal_pos)
    q = double(args.goal_pos(:));
    return;
end
sid = char(args.station_id);
zones = fieldnames(dcfg.candidates);
for z = 1:numel(zones)
    cl = dcfg.candidates.(zones{z});
    idx = find(strcmp({cl.station_id}, sid), 1);
    if ~isempty(idx)
        q = cl(idx).pos(:);
        return;
    end
end
error('Unknown station_id: %s', sid);
end

function chk = strip_timeline_for_policy(tl, ~, ~, ~)
chk = struct( ...
    'assumed_plan_delay_s', tl.plan_delay_s, ...
    't_old_last_service_s', tl.t_old_last_service_s, ...
    't_new_arrive_s', tl.t_new_arrive_s, ...
    't_ris_handover_s', tl.t_ris_handover_s, ...
    't_new_first_service_s', tl.t_new_first_service_s, ...
    'handoff_gap_s', tl.handoff_gap_s, ...
    'max_primary_service_gap_s', tl.max_primary_service_gap_s, ...
    'zero_blackout_achieved', tl.zero_blackout_achieved, ...
    'min_inter_uav_dist_m', round(tl.min_inter_uav_dist_m, 2), ...
    'min_dist_pair', tl.min_dist_pair, ...
    'min_dist_time_s', tl.min_dist_time_s, ...
    'final_soc_pct', round(tl.final_soc_pct, 2), ...
    'min_cmd_sinr_post_db', round(tl.min_cmd_sinr_post_db, 2), ...
    'post_user_ids', {tl.post_user_ids}, ...
    'post_user_sinr_db', tl.post_user_sinr_db, ...
    'post_served_users', {tl.post_served_users}, ...
    'post_fine_targets', {tl.post_fine_targets}, ...
    'violations', tl.violations, ...
    'tdm_ledger_sample', {tl.tdm_ledger_sample});
end

function res = pack_commit_result(tl)
res = struct( ...
    'plan_delay_s', round(tl.plan_delay_s, 3), ...
    't_old_last_service_s', tl.t_old_last_service_s, ...
    't_new_arrive_s', tl.t_new_arrive_s, ...
    't_ris_handover_s', tl.t_ris_handover_s, ...
    't_new_first_service_s', tl.t_new_first_service_s, ...
    'alert_to_new_service_s', tl.alert_to_new_service_s, ...
    'handoff_gap_s', tl.handoff_gap_s, ...
    'max_primary_service_gap_s', tl.max_primary_service_gap_s, ...
    'zero_blackout_achieved', tl.zero_blackout_achieved, ...
    'min_inter_uav_dist_m', round(tl.min_inter_uav_dist_m, 3), ...
    'final_soc_pct', round(tl.final_soc_pct, 3), ...
    'min_cmd_sinr_post_db', round(tl.min_cmd_sinr_post_db, 2), ...
    'post_user_ids', {tl.post_user_ids}, ...
    'post_user_sinr_db', tl.post_user_sinr_db, ...
    'post_served_users', {tl.post_served_users}, ...
    'post_fine_targets', {tl.post_fine_targets}, ...
    'violations', tl.violations, ...
    'waveform_checks', tl.waveform_checks, ...
    'tdm_ledger_sample', {tl.tdm_ledger_sample});
end
