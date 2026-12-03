function out = er_district(action, varargin)
% ER_DISTRICT  3D 6-building / 3-UAV / 3-RIS physics, TDM ledger & timeline relay engine.
% Reuses frozen code/uav/nlos_crb/* and code/uav/agentic_ran/ar_rx_observable.m with 0 edits.
%
% Supported actions:
%   'feasible_pos'         : (q, ris_idx, dcfg) -> [tf, reason]
%   'segment_legal'        : (p0, p1, dcfg) -> [tf, min_wall_clr_m]
%   'audit_geometry_links' : (dcfg) -> struct verifying East/North/West 5-waypoint NLoS & RIS front-face
%   'eval_node_physics'    : (q, node_spec, dcfg) -> physics feasibility, downlink SINR, & wideband SPEB
%   'run_wideband_cpi'     : (q, node_spec, eval_res, tx_seed, dcfg) -> real 12,672-subcarrier noisy OFDM RX
%   'simulate_timeline'    : (incident, dispatch_plan, plan_delay_s, run_waveforms, dcfg) -> full timeline audit

switch action
    case 'feasible_pos'
        [tf, reason] = check_feasible_pos(varargin{:});
        out = struct('feasible', tf, 'reason', reason);
    case 'segment_legal'
        out = check_segment_legal(varargin{:});
    case 'audit_geometry_links'
        out = audit_geometry_links(varargin{1});
    case 'eval_node_physics'
        out = eval_node_physics(varargin{:});
    case 'run_wideband_cpi'
        out = run_wideband_cpi(varargin{:});
    case 'simulate_timeline'
        out = simulate_timeline(varargin{:});
    otherwise
        error('er_district: unknown action %s', action);
end
end

% =========================================================================
% 1. Airspace & Building Blockage / Clearance Primitives
% =========================================================================
function b_aabb = to_aabb_struct(buildings)
b_aabb = struct('bmin', {buildings.bmin}, 'bmax', {buildings.bmax});
end

function [tf, reason] = check_feasible_pos(q, ris_idx, dcfg)
q = double(q(:));
if numel(q) ~= 3 || any(~isfinite(q))
    tf = false; reason = 'non_finite_pos'; return;
end
if q(3) < dcfg.z_bounds(1) - 1e-9 || q(3) > dcfg.z_bounds(2) + 1e-9
    tf = false; reason = 'altitude_out_of_bounds'; return;
end
if q(1) < -66.0 || q(1) > 58.0 || q(2) < -102.0 || q(2) > 102.0
    tf = false; reason = 'outside_district_boundary'; return;
end

clr = dcfg.wall_clearance_m;
for b = 1:numel(dcfg.buildings)
    bmin = dcfg.buildings(b).bmin(:);
    bmax = dcfg.buildings(b).bmax(:);
    if q(3) <= bmax(3) + clr - 1e-9
        if q(1) >= bmin(1) - clr + 1e-9 && q(1) <= bmax(1) + clr - 1e-9 && ...
           q(2) >= bmin(2) - clr + 1e-9 && q(2) <= bmax(2) + clr - 1e-9
            tf = false;
            reason = sprintf('building_clearance_violation_%s', dcfg.buildings(b).id);
            return;
        end
    end
end

if ~isempty(ris_idx) && ris_idx >= 1 && ris_idx <= numel(dcfg.ris_panels)
    pR = dcfg.ris_panels(ris_idx).pos(:);
    if norm(q - pR) < dcfg.far_field_min_m - 1e-9
        tf = false;
        reason = sprintf('near_field_violation_%s', dcfg.ris_panels(ris_idx).id);
        return;
    end
end
tf = true;
reason = 'ok';
end

function res = check_segment_legal(p0, p1, dcfg)
p0 = double(p0(:)); p1 = double(p1(:));
b_aabb = to_aabb_struct(dcfg.buildings);
dist = norm(p1 - p0);
if dist < 1e-9
    [tf, rsn] = check_feasible_pos(p0, [], dcfg);
    res = struct('legal', tf, 'reason', rsn, 'dist_m', 0.0);
    return;
end
if nc_geometry('blocked', p0, p1, b_aabb)
    res = struct('legal', false, 'reason', 'segment_intersects_building', 'dist_m', dist);
    return;
end
n_steps = max(4, ceil(dist / 0.5));
for k = 0:n_steps
    s = k / n_steps;
    ps = p0 + s * (p1 - p0);
    [tf, rsn] = check_feasible_pos(ps, [], dcfg);
    if ~tf
        res = struct('legal', false, 'reason', rsn, 'dist_m', dist);
        return;
    end
end
res = struct('legal', true, 'reason', 'ok', 'dist_m', dist);
end

% =========================================================================
% 2. Gate-1 Link & Blockage Verification Suite (5 Waypoints x 3 Zones)
% =========================================================================
function rep = audit_geometry_links(dcfg)
b_aabb = to_aabb_struct(dcfg.buildings);

% Five waypoints along each recessed blind-zone UGV route
wp_east  = [ 7.0, -2.5, 0.0;  8.2, -1.4, 0.0;  9.5, -0.2, 0.0; 10.8,  1.0, 0.0; 12.0,  2.0, 0.0];
wp_north = [ 7.0, 66.0, 0.0;  8.1, 67.0, 0.0;  9.2, 68.0, 0.0; 10.4, 69.0, 0.0; 11.5, 70.0, 0.0];
wp_west  = [-27.0,-33.8, 0.0;-28.1,-33.0, 0.0;-29.2,-32.0, 0.0;-30.4,-31.1, 0.0;-31.5,-30.2, 0.0];

zones = { ...
    struct('name', 'East',  'ris_idx', 1, 'waypoints', wp_east,  'cands', dcfg.candidates.East), ...
    struct('name', 'North', 'ris_idx', 2, 'waypoints', wp_north, 'cands', dcfg.candidates.North), ...
    struct('name', 'West',  'ris_idx', 3, 'waypoints', wp_west,  'cands', dcfg.candidates.West) ...
};

% Verify RIS flush mounting on host building facade
ris_mount_checks = cell(1, numel(dcfg.ris_panels));
all_mount_ok = true;
for r = 1:numel(dcfg.ris_panels)
    rp = dcfg.ris_panels(r);
    hb_idx = find(strcmp({dcfg.buildings.id}, rp.host_building), 1);
    hb = dcfg.buildings(hb_idx);
    dx_wall = abs(rp.pos(1) - rp.wall_plane_x);
    in_yz = (rp.pos(2) >= hb.bmin(2) + 1.0) && (rp.pos(2) <= hb.bmax(2) - 1.0) && ...
            (rp.pos(3) >= hb.bmin(3) + 2.0) && (rp.pos(3) <= hb.bmax(3) - 2.0);
    % Ray 0.2 m behind RIS must hit host building; ray 2 m in front must NOT hit any building
    ray_back_blocked = nc_geometry('blocked', rp.pos, rp.pos - 0.5 * rp.normal, b_aabb);
    ray_front_clear  = ~nc_geometry('blocked', rp.pos, rp.pos + 2.0 * rp.normal, b_aabb);
    ok_r = (abs(dx_wall - 0.05) < 1e-6) && in_yz && ray_back_blocked && ray_front_clear;
    all_mount_ok = all_mount_ok && ok_r;
    ris_mount_checks{r} = struct('ris_id', rp.id, 'host_building', rp.host_building, ...
        'bracket_offset_m', dx_wall, 'in_facade_yz', in_yz, ...
        'back_blocked_by_host', ray_back_blocked, 'front_clear', ray_front_clear, 'mount_ok', ok_r);
end

zone_reports = cell(1, numel(zones));
all_zones_ok = true;
for z = 1:numel(zones)
    zi = zones{z};
    rp = dcfg.ris_panels(zi.ris_idx);
    pR = rp.pos(:); nR = rp.normal(:);
    wps = zi.waypoints;
    cand_list = zi.cands;
    cand_audits = cell(1, numel(cand_list));
    zone_has_valid_cand = false;

    for c = 1:numel(cand_list)
        q = cand_list(c).pos(:);
        [f_ok, f_rsn] = check_feasible_pos(q, zi.ris_idx, dcfg);
        v_in = q - pR; dbr = norm(v_in); u_in = v_in / max(dbr, eps);
        ci = nR.' * u_in;
        bs_ris_los = ~nc_geometry('blocked', q, pR, b_aabb);

        n_wp = size(wps, 1);
        direct_blocked = false(n_wp, 1);
        ris_tgt_los = false(n_wp, 1);
        co_vec = zeros(n_wp, 1);
        rr_vec = zeros(n_wp, 1);
        for w = 1:n_wp
            pt = wps(w, :).';
            direct_blocked(w) = nc_geometry('blocked', q, pt, b_aabb);
            ris_tgt_los(w) = ~nc_geometry('blocked', pR, pt, b_aabb);
            v_out = pt - pR; rr_vec(w) = norm(v_out);
            co_vec(w) = nR.' * (v_out / max(rr_vec(w), eps));
        end

        cand_valid = f_ok && bs_ris_los && (dbr >= dcfg.far_field_min_m) && (ci > 0.2) && ...
                     all(direct_blocked) && all(ris_tgt_los) && all(co_vec > 0.5);
        zone_has_valid_cand = zone_has_valid_cand || cand_valid;
        cand_audits{c} = struct( ...
            'station_id', cand_list(c).station_id, ...
            'pos', q.', ...
            'feasible_pos', f_ok, ...
            'feasible_reason', f_rsn, ...
            'd_br_m', round(dbr, 3), ...
            'ci', round(ci, 4), ...
            'bs_ris_los', bs_ris_los, ...
            'direct_blocked_count', sum(direct_blocked), ...
            'direct_blocked_all_5', all(direct_blocked), ...
            'ris_tgt_los_all_5', all(ris_tgt_los), ...
            'co_min', round(min(co_vec), 4), ...
            'rr_range_m', [round(min(rr_vec), 2), round(max(rr_vec), 2)], ...
            'strict_nlos_ris_valid', cand_valid);
    end
    all_zones_ok = all_zones_ok && zone_has_valid_cand;
    zone_reports{z} = struct('zone', zi.name, 'ris_id', rp.id, ...
        'zone_has_valid_station', zone_has_valid_cand, 'candidates', {cand_audits});
end

rep = struct( ...
    'all_ris_mounts_ok', all_mount_ok, ...
    'all_zones_strict_nlos_ris_ok', all_zones_ok, ...
    'ris_mounts', {ris_mount_checks}, ...
    'zones', {zone_reports});
end

% =========================================================================
% 3. Single-Node Downlink + Wideband ISAC Physics Evaluator (Zero Frozen Edits)
% =========================================================================
function ev = eval_node_physics(q, node_spec, dcfg)
% Evaluates a single UAV slot assignment:
%   node_spec fields:
%     .ris_idx       : 0 (no RIS / comm-only) or 1..3 (RIS-1..3)
%     .users_pos     : 2 x 3 downlink user coordinates [u1; u2]
%     .gamma_req_db  : 1 x 2 required downlink SINR in dB [gamma_u1, gamma_u2]
%     .prior_pos     : 2 x 3 [ref_los_anchor; nlos_target_prior]
%     .sensing_mode  : 'off' | 'coarse' | 'fine'
%     .rcs_design    : optional (defaults to dcfg.rcs_design = 30.0)
%     .refine_ris    : optional logical (4-step Wirtinger SPEB refinement when 'fine')

t0 = tic;
q = double(q(:));
ris_idx = double(node_spec.ris_idx);
use_ris = (ris_idx >= 1 && ris_idx <= numel(dcfg.ris_panels));
[f_ok, f_rsn] = check_feasible_pos(q, ifelse_val(use_ris, ris_idx, []), dcfg);
if ~f_ok
    ev = make_infeasible_node_eval(q, f_rsn, toc(t0));
    return;
end

cfg = dcfg.base_cfg;
cfg.buildings = to_aabb_struct(dcfg.buildings);
if use_ris
    rp = dcfg.ris_panels(ris_idx);
    cfg.ris_pos = rp.pos(:);
    cfg.ris_normal = rp.normal(:);
end
gamma_db = double(node_spec.gamma_req_db(:).');
cfg.comm_sinr_db = gamma_db;
cfg.comm_gamma = 10.^(gamma_db / 10.0);

users = double(node_spec.users_pos);
prior_pos = double(node_spec.prior_pos);
rcs_des = dcfg.rcs_design;
if isfield(node_spec, 'rcs_design') && ~isempty(node_spec.rcs_design)
    rcs_des = double(node_spec.rcs_design);
end
sens_mode = 'fine';
if isfield(node_spec, 'sensing_mode') && ~isempty(node_spec.sensing_mode)
    sens_mode = char(node_spec.sensing_mode);
end

% Pure communication node ('off'): verify exact 2-user ZF downlink SINR under 1 W budget
if strcmp(sens_mode, 'off')
    d_comm = nc_optimizer('comm_beam', q, prior_pos, users, [], false, cfg, [0.0, 0.0, 0.0]);
    if ~d_comm.feasible
        ev = make_infeasible_node_eval(q, sprintf('comm_infeasible_req_pow_%.2f', d_comm.required_power_fraction), toc(t0));
        ev.req_comm_pow_frac = d_comm.required_power_fraction;
        ev.sinr_db_vec = d_comm.sinr_db(:).';
        return;
    end
    ev = struct( ...
        'feasible', true, 'det_feasible', true, 'reason', 'ok_comm_only', ...
        'sensing_mode', 'off', 'use_ris', false, 'ris_idx', 0, ...
        'q', q.', 'd_br_m', nan, 'los_t2_prior', false, 'ris_vis_prior', false, ...
        'min_sinr_db', min(d_comm.sinr_db), 'sinr_db_vec', d_comm.sinr_db(:).', ...
        'req_comm_pow_frac', d_comm.required_power_fraction, ...
        'max_pow_frac', d_comm.tx_power_fraction, ...
        'pred_c2_snr_nlos_db', nan, 'pred_peb_m', nan, 'ang_cond_t2', nan, ...
        'W_cell', {{}}, 'theta_mat', [], 'd_coarse', d_comm, 'd_coarse_ris', d_comm, ...
        'cfg_local', cfg, 'opt_seconds', toc(t0));
    return;
end

% Active ISAC node ('coarse' or 'fine'): verify LoS ref slot-1 and NLoS RIS / LoS slot-2
los1 = ~nc_geometry('blocked', q, prior_pos(1, :).', cfg.buildings);
los2_center = ~nc_geometry('blocked', q, prior_pos(2, :).', cfg.buildings);
if use_ris && los2_center
    sig_r = 1.5 * cfg.prior_sigma_m;
    sp_off = [sig_r, 0, 0; -sig_r, 0, 0; 0, sig_r, 0; 0, -sig_r, 0];
    los2 = true;
    for k_sp = 1:4
        if nc_geometry('blocked', q, (prior_pos(2, :) + sp_off(k_sp, :)).', cfg.buildings)
            los2 = false; break;
        end
    end
else
    los2 = los2_center;
end

pR = cfg.ris_pos(:); nR = cfg.ris_normal(:);
ci = nR.' * ((q - pR) / max(norm(q - pR), eps));
co = nR.' * ((prior_pos(2, :).' - pR) / max(norm(prior_pos(2, :).' - pR), eps));
ris_vis = use_ris && (ci > 0) && (co > 0) && ...
          (~nc_geometry('blocked', q, pR, cfg.buildings)) && ...
          (~nc_geometry('blocked', pR, prior_pos(2, :).', cfg.buildings));

if ~los1
    ev = make_infeasible_node_eval(q, 'slot1_ref_blocked', toc(t0)); return;
end
if ~los2 && ~ris_vis
    ev = make_infeasible_node_eval(q, 'nlos_target_unilluminated_no_ris_path', toc(t0)); return;
end

if use_ris && ~los2
    theta_mat = nc_optimizer('init_ris_8cfg', q, prior_pos(2, :).', cfg, false, 9999);
    w_focus = [0.05, 0.0, 1.0];
else
    theta_mat = ones(cfg.N_ris, cfg.S_fine);
    r1 = norm(prior_pos(1, :).' - q); r2 = norm(prior_pos(2, :).' - q);
    w_focus = [r1^4, r2^4, 0.0]; w_focus = w_focus / max(w_focus);
end

W_cell = cell(cfg.S_fine, 1);
min_sinr_db = inf;
max_pow_frac = 0.0;
req_comm_pow_frac = 0.0;
sinr_vec_last = [-inf, -inf];
for s = 1:cfg.S_fine
    ds = nc_optimizer('comm_beam', q, prior_pos, users, theta_mat(:, s), use_ris && ~los2, cfg, w_focus);
    req_comm_pow_frac = max(req_comm_pow_frac, ds.required_power_fraction);
    if ~ds.feasible
        ev = make_infeasible_node_eval(q, sprintf('comm_sinr_saturation_pow_%.2f', ds.required_power_fraction), toc(t0));
        ev.req_comm_pow_frac = ds.required_power_fraction;
        ev.sinr_db_vec = ds.sinr_db(:).';
        return;
    end
    W_cell{s} = ds.W;
    min_sinr_db = min(min_sinr_db, min(ds.sinr_db));
    max_pow_frac = max(max_pow_frac, ds.tx_power_fraction);
    sinr_vec_last = ds.sinr_db(:).';
end

% Optional 4-step Wirtinger gradient 2-bit RIS refinement (when fine positioning requested)
do_refine = isfield(node_spec, 'refine_ris') && logical(node_spec.refine_ris) && use_ris && ~los2 && strcmp(sens_mode, 'fine');
if do_refine
    phi_cont = angle(theta_mat);
    f_cur = nc_fim('rr_nlos', q, prior_pos(2, :).', W_cell, theta_mat, rcs_des, cfg);
    best_speb = f_cur.speb;
    step_sizes = [0.6, 0.25, 0.1, 0.04];
    for it = 1:4
        g_out = nc_fim('ris_grad', q, prior_pos(2, :).', W_cell, theta_mat, rcs_des, cfg);
        if ~isfinite(g_out.speb), break; end
        g_phi = 2 * real(conj(g_out.grad) .* (1j * theta_mat));
        gn = max(abs(g_phi(:)));
        if gn < 1e-14, break; end
        dir_phi = -g_phi / gn;
        accepted = false;
        for alpha = step_sizes
            phi_try = phi_cont + alpha * dir_phi;
            cand_q = nc_geometry('quantize_ris', exp(1j * phi_try), cfg.ris_bits);
            if isequal(cand_q, theta_mat), continue; end
            ok_all = true;
            W_try = W_cell;
            for s = 1:cfg.S_fine
                if ~isequal(cand_q(:, s), theta_mat(:, s))
                    dtmp = nc_optimizer('comm_beam', q, prior_pos, users, cand_q(:, s), true, cfg, w_focus);
                    if ~dtmp.feasible, ok_all = false; break; end
                    W_try{s} = dtmp.W;
                end
            end
            if ~ok_all, continue; end
            f_new = nc_fim('rr_nlos', q, prior_pos(2, :).', W_try, cand_q, rcs_des, cfg);
            if isfinite(f_new.speb) && f_new.speb < best_speb * (1 - 1e-5)
                best_speb = f_new.speb;
                theta_mat = cand_q;
                W_cell = W_try;
                phi_cont = phi_try;
                accepted = true;
                break;
            end
        end
        if ~accepted, break; end
    end
end

d_coarse = nc_optimizer('comm_beam', q, prior_pos, users, [], false, cfg, [1.0, double(los2), 0.0]);
if ~d_coarse.feasible
    ev = make_infeasible_node_eval(q, 'stage_a_comm_infeasible', toc(t0)); return;
end
if use_ris && ris_vis
    d_coarse_ris = nc_optimizer('comm_beam', q, prior_pos, users, theta_mat(:, 1), true, cfg, [0.05, 0.0, 1.0]);
    if ~d_coarse_ris.feasible
        ev = make_infeasible_node_eval(q, 'stage_b_comm_infeasible', toc(t0)); return;
    end
else
    d_coarse_ris = d_coarse;
end

if los2
    fim2 = nc_fim('dd_los', q, prior_pos(2, :).', W_cell, rcs_des, cfg);
    pred_c2_snr_db = fim2.snr_total_db + 10*log10(cfg.K_coarse_los / cfg.K_fine) - 1.76;
    ang_cond = nan;
else
    fim2 = nc_fim('rr_nlos', q, prior_pos(2, :).', W_cell, theta_mat, rcs_des, cfg);
    pred_c2_snr_db = fim2.snr_per_cfg_db(1) ...
        + 10*log10((cfg.K_coarse_nlos / cfg.S_coarse) / (cfg.K_fine / cfg.S_fine)) - 4.26;
    ang_cond = fim2.ang_cond_num;
end

thresh_c2_db = 10 * log10(dcfg.thresh_5x5_linear);
det_ok = (pred_c2_snr_db >= thresh_c2_db + 1.0);
peb_m = sqrt(max(0.0, fim2.speb));
if strcmp(sens_mode, 'coarse')
    peb_m = max(peb_m, 1.35); % Coarse 5x5 beam centroid resolution without 8-cfg fine sweep
end

ev = struct( ...
    'feasible', true, ...
    'det_feasible', logical(det_ok), ...
    'reason', ifelse_str(det_ok, 'ok', 'low_predicted_capture_snr'), ...
    'sensing_mode', sens_mode, ...
    'use_ris', use_ris, ...
    'ris_idx', ifelse_val(use_ris, ris_idx, 0), ...
    'q', q.', ...
    'd_br_m', ifelse_val(use_ris, norm(q - pR), nan), ...
    'los_t2_prior', logical(los2), ...
    'ris_vis_prior', logical(ris_vis), ...
    'min_sinr_db', min_sinr_db, ...
    'sinr_db_vec', sinr_vec_last, ...
    'req_comm_pow_frac', req_comm_pow_frac, ...
    'max_pow_frac', max_pow_frac, ...
    'pred_c2_snr_nlos_db', pred_c2_snr_db, ...
    'pred_peb_m', peb_m, ...
    'ang_cond_t2', ang_cond, ...
    'W_cell', {W_cell}, ...
    'theta_mat', theta_mat, ...
    'd_coarse', d_coarse, ...
    'd_coarse_ris', d_coarse_ris, ...
    'cfg_local', cfg, ...
    'opt_seconds', toc(t0));
end

function ev = make_infeasible_node_eval(q, reason, dt)
ev = struct( ...
    'feasible', false, 'det_feasible', false, 'reason', reason, ...
    'sensing_mode', 'none', 'use_ris', false, 'ris_idx', 0, ...
    'q', q(:).', 'd_br_m', nan, 'los_t2_prior', false, 'ris_vis_prior', false, ...
    'min_sinr_db', -inf, 'sinr_db_vec', [-inf, -inf], ...
    'req_comm_pow_frac', inf, 'max_pow_frac', inf, ...
    'pred_c2_snr_nlos_db', -inf, 'pred_peb_m', inf, 'ang_cond_t2', inf, ...
    'W_cell', {{}}, 'theta_mat', [], 'd_coarse', [], 'd_coarse_ris', [], ...
    'cfg_local', [], 'opt_seconds', dt);
end

% =========================================================================
% 4. Real 28 GHz 12,672-Subcarrier Noisy OFDM Echo Verification
% =========================================================================
function rx = run_wideband_cpi(q, node_spec, eval_res, tx_seed, dcfg)
% Synthesizes & processes authentic 12,672-subcarrier noisy OFDM echoes via ar_rx_observable.m.
% Environment truth (targets_true, rcs_true_vec, scatter_phase) is used ONLY inside
% ar_rx_observable for physical wave synthesis and post-hoc error auditing!
assert(eval_res.feasible && ~strcmp(eval_res.sensing_mode, 'off'), ...
    'run_wideband_cpi requires a feasible active sensing node');

acfg_loc = dcfg.ar_cfg;
acfg_loc.base_cfg = eval_res.cfg_local;

sc = struct();
sc.seed = int32(tx_seed);
sc.users = double(node_spec.users_pos);
sc.prior = double(node_spec.prior_pos);
sc.targets = double(node_spec.targets_true);
sc.rel_rcs = [1.0, 1.0];
sc.scatter_phase = double(node_spec.scatter_phase(:).');
rcs_true_vec = double(node_spec.rcs_true_vec(:));

opts_c = struct( ...
    'mode', 'full', ...
    'codebook', '5x5', ...
    'use_ris', logical(eval_res.use_ris), ...
    'enable_nc_merge', false, ...
    'thresh_b_override', dcfg.thresh_5x5_linear);

co = ar_rx_observable('coarse_observable', q(:), sc, eval_res, rcs_true_vec, tx_seed, acfg_loc, opts_c);

est_pos = co.coarse_pos(2, :);
emitted_fine = 0;
fine_ran = false;
fine_err_m = co.audit_only.coarse_err_m(2);
rx_sec = co.rx_seconds;

if strcmp(eval_res.sensing_mode, 'fine') && co.locked(2)
    % Recenter 8-config RIS phases strictly around observable coarse_pos (ZERO truth!)
    spec_rc = node_spec;
    spec_rc.prior_pos = co.coarse_pos;
    spec_rc.refine_ris = true;
    ev_rc = eval_node_physics(q(:), spec_rc, dcfg);
    if ~ev_rc.feasible
        ev_rc = eval_res;
    end
    fo = ar_rx_observable('fine_observable', q(:), sc, co, ev_rc, rcs_true_vec, ...
        dcfg.rcs_design, tx_seed + 50000, acfg_loc, ...
        struct('use_ris', logical(eval_res.use_ris), 'run_recenter', false));
    if fo.fine_ran(2)
        est_pos = fo.fine_pos(2, :);
        fine_ran = true;
        fine_err_m = fo.audit_only.fine_err_m(2);
    end
    emitted_fine = fo.emitted_fine_symbols;
    rx_sec = rx_sec + fo.rx_seconds;
end

rx = struct( ...
    'locked_nlos', logical(co.locked(2)), ...
    'capture_source', co.capture_source{2}, ...
    'rx_coarse_snr_db', co.rx_coarse_snr_db(2), ...
    'rx_thresh_margin_db', co.rx_thresh_margin_t2_db, ...
    'stage_b_worst_comm_sinr_fc_db', co.stage_b_worst_comm_sinr_fc_db, ...
    'fine_ran', fine_ran, ...
    'est_pos_nlos', est_pos, ...
    'emitted_symbols', co.emitted_coarse_symbols + emitted_fine, ...
    'rx_seconds', rx_sec, ...
    'audit_only', struct( ...
        'los_vis_true_nlos', logical(co.audit_only.los_vis_true(2)), ...
        'rr_vis_true_nlos', logical(co.audit_only.rr_vis_t2_true), ...
        'coarse_err_nlos_m', co.audit_only.coarse_err_m(2), ...
        'final_err_nlos_m', fine_err_m));
end

% =========================================================================
% 5. Continuous Timeline Relay & Full-Band TDM Slot Ledger Simulator
% =========================================================================
function tl = simulate_timeline(incident, dispatch_plan, plan_delay_s, run_waveforms, dcfg)
% Simulates [0, T_horizon] from incident alert (t = 0.0 s):
%   - During [0, plan_delay_s): UAVs hold initial roles/positions until mandatory RTH auto-abort
%     if remaining energy drops to E_RTH_floor + E_fly_to_pad(q).
%   - At t = plan_delay_s: new dispatch_plan takes effect:
%       * Retiring / RTH UAVs fly toward their assigned recovery pad AFTER handover (if relay_hold)
%         or immediately (if not holding or out of battery margin);
%       * Relay / reassigned UAVs fly at v <= uav_speed_mps (default 10 m/s, or airframe speed cap)
%         toward their assigned target hover station;
%       * RIS ownership transfers atomically at t_ris_handover >= t_new_arrive (no simultaneous double-use!).
%   - Dense 0.1 s sub-steps check inter-UAV 3D separation >= 12.0 m & wall clearance >= 2.0 m.
%   - TDM ledger logs active slots per tick, inter-service gaps, battery SOC, & 4 relay milestones.
%   - When run_waveforms == true, runs real 12,672-subcarrier noisy OFDM capture on BOTH
%     the incumbent UAV's pre-handover service tick AND each post-dispatch active sensing UAV's
%     first arrival tick (and final steady tick)!

dt = dcfg.timeline_dt_s;
T_end = dcfg.timeline_horizon_s;
ticks = 0.0 : dt : T_end;
n_ticks = numel(ticks);
M = numel(dcfg.uav_ids);

% Initial UAV states at t = 0 (alert onset)
uav_pos = zeros(M, 3);
uav_energy_kj = zeros(M, 1);
uav_speed_cap = repmat(dcfg.uav_speed_mps, M, 1);
uav_rth_floor_kj = repmat(dcfg.rth_soc_floor_pct, M, 1) * (dcfg.battery_cap_kj / 100.0);
for m = 1:M
    uav_pos(m, :) = double(incident.uavs(m).init_pos(:).');
    uav_energy_kj(m) = double(incident.uavs(m).init_soc_pct) * (dcfg.battery_cap_kj / 100.0);
    if isfield(incident.uavs(m), 'speed_cap_mps') && ~isempty(incident.uavs(m).speed_cap_mps)
        uav_speed_cap(m) = double(incident.uavs(m).speed_cap_mps);
    end
    if isfield(dispatch_plan, 'rth_override_pct') && numel(dispatch_plan.rth_override_pct) >= m
        uav_rth_floor_kj(m) = double(dispatch_plan.rth_override_pct(m)) * (dcfg.battery_cap_kj / 100.0);
    end
end

% Parse initial active roles (t < plan_delay_s) vs post-dispatch roles (t >= plan_delay_s)
init_roles = incident.init_roles;       % 1xM struct array
post_roles = dispatch_plan.uav_roles;   % 1xM struct array

% Pre-check static resource conflicts in post_roles (RIS mutex & TDM slot count <= 3)
assigned_ris = [post_roles.ris_idx];
active_ris = assigned_ris(assigned_ris > 0);
ris_conflict = (numel(active_ris) ~= numel(unique(active_ris)));
active_tdm_uavs = sum(~strcmp({post_roles.mode}, 'rth') & ~strcmp({post_roles.mode}, 'idle'));
tdm_overflow = (active_tdm_uavs > dcfg.tdm_max_slots);

% Pre-evaluate node physics at initial stations and target post-dispatch stations
init_evals = cell(M, 1);
post_evals = cell(M, 1);
segment_checks = cell(M, 1);
illegal_airspace = false;
illegal_reason = '';

for m = 1:M
    ir = init_roles(m);
    if ~strcmp(ir.mode, 'idle') && ~strcmp(ir.mode, 'rth')
        init_evals{m} = eval_node_physics(uav_pos(m, :).', build_node_spec_from_role(ir, incident, 1, dcfg), dcfg);
    end
    pr = post_roles(m);
    q_goal = double(pr.goal_pos(:));
    seg_res = check_segment_legal(uav_pos(m, :).', q_goal, dcfg);
    segment_checks{m} = seg_res;
    if ~seg_res.legal
        illegal_airspace = true;
        illegal_reason = sprintf('%s_%s', dcfg.uav_ids{m}, seg_res.reason);
    end
    if ~strcmp(pr.mode, 'idle') && ~strcmp(pr.mode, 'rth')
        post_evals{m} = eval_node_physics(q_goal, build_node_spec_from_role(pr, incident, 4, dcfg), dcfg);
    end
end

% Identify primary blind-zone relay pair (e.g., Zone 'East' / RIS-1) if present
primary_zone = char(incident.primary_blind_zone);
primary_ris_idx = zone_to_ris_idx(primary_zone);
incumbent_uav = 0;
relay_uav = 0;
for m = 1:M
    if init_roles(m).ris_idx == primary_ris_idx
        incumbent_uav = m;
    end
    if post_roles(m).ris_idx == primary_ris_idx && ~strcmp(post_roles(m).mode, 'rth')
        relay_uav = m;
    end
end

% Track timeline telemetry & events
min_inter_uav_dist_m = inf;
min_dist_pair = '';
min_dist_time_s = nan;
collision_violation = false;
rth_energy_violation = false;
runtime_ris_conflict = ris_conflict;

% Map each UAV's initial RIS to its post-dispatch successor UAV (0 if none) so ALL retiring
% UAVs perform Make-Before-Break hold until their own RIS successor arrives!
successor_uav_for_init = zeros(M, 1);
for m = 1:M
    ir_ris = init_roles(m).ris_idx;
    if ir_ris > 0 && ~strcmp(init_roles(m).mode, 'rth') && ~strcmp(init_roles(m).mode, 'idle')
        for m2 = 1:M
            if post_roles(m2).ris_idx == ir_ris && ~strcmp(post_roles(m2).mode, 'rth') && ~strcmp(post_roles(m2).mode, 'idle')
                successor_uav_for_init(m) = m2;
                break;
            end
        end
    end
end
role_handover_done = (successor_uav_for_init == 0) | (successor_uav_for_init == (1:M).');

t_old_last_service_s = nan;
t_new_arrive_s = nan;
t_ris_handover_s = nan;
t_new_first_service_s = nan;
handover_done = (incumbent_uav == 0) || (incumbent_uav == relay_uav);
if incumbent_uav > 0 && incumbent_uav == relay_uav
    t_new_arrive_s = 0.0;
    t_ris_handover_s = 0.0;
end

last_service_t_primary = -inf;
max_primary_gap_s = 0.0;
service_trace = false(n_ticks, 1);
cmd_sinr_trace_db = nan(n_ticks, 1);
tdm_ledger = cell(n_ticks, 1);
pos_trace = zeros(n_ticks, M, 3);
soc_trace_pct = zeros(n_ticks, M);

e_fly_per_s = dcfg.uav_fly_power_w / 1000.0;     % 0.160 kJ/s
e_hov_per_s = dcfg.uav_hover_power_w / 1000.0;   % 0.185 kJ/s

uav_departed_rth = false(M, 1);
uav_arrived_goal = false(M, 1);

for k = 1:n_ticks
    t = ticks(k);
    pos_prev = uav_pos;

    % Determine instantaneous goal for each UAV at time t
    goals_now = uav_pos;
    in_motion = false(M, 1);
    for m = 1:M
        pad_m = dcfg.rth_pad_pos(m, :);
        dist_to_pad = rth_path_dist(uav_pos(m, :), pad_m);
        e_need_rth = (dist_to_pad / max(uav_speed_cap(m), 1.0)) * e_fly_per_s + uav_rth_floor_kj(m);

        if t < plan_delay_s - 1e-9
            % Pre-dispatch: hold initial station UNLESS mandatory RTH safety floor reached
            if uav_departed_rth(m) || (uav_energy_kj(m) <= e_need_rth + dt * e_hov_per_s + 1e-6)
                uav_departed_rth(m) = true;
                goals_now(m, :) = next_rth_waypoint(uav_pos(m, :), pad_m);
            else
                goals_now(m, :) = uav_pos(m, :);
            end
        else
            % Post-dispatch active
            pr = post_roles(m);
            if strcmp(pr.mode, 'rth')
                % Make-Before-Break hold: incumbent holds station until its own RIS successor arrives OR RTH reserve limit!
                must_leave_now = (uav_energy_kj(m) <= e_need_rth + dt * e_hov_per_s + 1e-6);
                hold_for_relay = isfield(pr, 'hold_until_handover') && logical(pr.hold_until_handover) && ~role_handover_done(m);
                if hold_for_relay && ~must_leave_now && ~uav_departed_rth(m)
                    goals_now(m, :) = double(init_roles(m).goal_pos(:).');
                else
                    uav_departed_rth(m) = true;
                    goals_now(m, :) = next_rth_waypoint(uav_pos(m, :), double(pr.goal_pos(:).'));
                end
            else
                goals_now(m, :) = double(pr.goal_pos(:).');
            end
        end

        rem_d = norm(goals_now(m, :) - uav_pos(m, :));
        if rem_d > 1e-3 && k > 1
            in_motion(m) = true;
        end
    end

    % Advance kinematics over (t - dt, t] with 0.1 s anti-collision sub-stepping
    if k > 1
        n_sub = max(1, round(dt / dcfg.collision_substep_s));
        dt_sub = dt / n_sub;
        for ss = 1:n_sub
            for m = 1:M
                vec = goals_now(m, :) - uav_pos(m, :);
                rem_d = norm(vec);
                if rem_d > 1e-6 && uav_energy_kj(m) > 0
                    step_d = min(rem_d, uav_speed_cap(m) * dt_sub);
                    uav_pos(m, :) = uav_pos(m, :) + (step_d / rem_d) * vec;
                    uav_energy_kj(m) = max(0.0, uav_energy_kj(m) - dt_sub * e_fly_per_s);
                elseif uav_energy_kj(m) > 0
                    % At recovery pad after RTH arrival -> motors disarm (0 W); otherwise hover power
                    at_pad = norm(uav_pos(m, :) - dcfg.rth_pad_pos(m, :)) <= 0.25 && uav_departed_rth(m);
                    if ~at_pad
                        uav_energy_kj(m) = max(0.0, uav_energy_kj(m) - dt_sub * e_hov_per_s);
                    end
                end
            end
            for i = 1:M-1
                for j = i+1:M
                    % Only check airborne UAVs (disarmed on ground pad excluded only after landed)
                    dij = norm(uav_pos(i, :) - uav_pos(j, :));
                    if dij < min_inter_uav_dist_m
                        min_inter_uav_dist_m = dij;
                        min_dist_pair = sprintf('%s_vs_%s', dcfg.uav_ids{i}, dcfg.uav_ids{j});
                        min_dist_time_s = round((t - dt) + ss * dt_sub, 2);
                    end
                    if dij < dcfg.min_uav_sep_m - 1e-6
                        collision_violation = true;
                    end
                end
            end
        end
    else
        for i = 1:M-1
            for j = i+1:M
                dij = norm(uav_pos(i, :) - uav_pos(j, :));
                if dij < min_inter_uav_dist_m
                    min_inter_uav_dist_m = dij;
                    min_dist_pair = sprintf('%s_vs_%s', dcfg.uav_ids{i}, dcfg.uav_ids{j});
                    min_dist_time_s = 0.0;
                end
                if dij < dcfg.min_uav_sep_m - 1e-6
                    collision_violation = true;
                end
            end
        end
    end

    pos_trace(k, :, :) = uav_pos;
    soc_trace_pct(k, :) = 100.0 * (uav_energy_kj / dcfg.battery_cap_kj);

    % Check arrival & atomic RIS handover
    if t >= plan_delay_s - 1e-9
        for m = 1:M
            q_g = double(post_roles(m).goal_pos(:).');
            if norm(uav_pos(m, :) - q_g) <= 1e-2
                uav_arrived_goal(m) = true;
                if m == relay_uav && isnan(t_new_arrive_s)
                    t_new_arrive_s = t;
                end
            end
        end
        if ~handover_done && relay_uav > 0 && uav_arrived_goal(relay_uav)
            handover_done = true;
            t_ris_handover_s = t;
        end
        for m = 1:M
            suc_m = successor_uav_for_init(m);
            if ~role_handover_done(m) && suc_m > 0 && uav_arrived_goal(suc_m)
                role_handover_done(m) = true;
                if strcmp(post_roles(m).mode, 'rth')
                    uav_departed_rth(m) = true;
                end
            end
        end
    end

    % Check RTH energy reserve compliance at every tick
    for m = 1:M
        pad_m = dcfg.rth_pad_pos(m, :);
        dist_pad = rth_path_dist(uav_pos(m, :), pad_m);
        e_req_pad = (dist_pad / max(uav_speed_cap(m), 1.0)) * e_fly_per_s + uav_rth_floor_kj(m);
        if uav_energy_kj(m) < e_req_pad - 0.05 % 50 J numerical tolerance
            rth_energy_violation = true;
        end
    end

    % Build TDM superframe slot ledger at tick t
    tick_slots = {};
    ris_used_tick = [];
    slot_idx = 0;
    primary_served_this_tick = false;
    best_cmd_sinr_tick = -inf;

    for m = 1:M
        active_role = [];
        ev_m = [];
        if t < plan_delay_s - 1e-9
            if ~uav_departed_rth(m) && ~strcmp(init_roles(m).mode, 'idle') && ~strcmp(init_roles(m).mode, 'rth')
                active_role = init_roles(m);
                ev_m = init_evals{m};
            end
        else
            pr = post_roles(m);
            if strcmp(pr.mode, 'rth')
                % Incumbent still hovering on hold before its successor handover continues serving!
                if ~uav_departed_rth(m) && ~role_handover_done(m) && ~isempty(init_evals{m})
                    active_role = init_roles(m);
                    ev_m = init_evals{m};
                end
            elseif ~strcmp(pr.mode, 'idle')
                % Active only once arrived at assigned hover station!
                if uav_arrived_goal(m)
                    % Wait until any holding retiring UAV on the same RIS has handed over
                    ris_busy_by_retiring = false;
                    if pr.ris_idx > 0
                        for m0 = 1:M
                            if m0 ~= m && strcmp(post_roles(m0).mode, 'rth') && init_roles(m0).ris_idx == pr.ris_idx && ~role_handover_done(m0) && ~uav_departed_rth(m0)
                                ris_busy_by_retiring = true;
                            end
                        end
                    end
                    if ~ris_busy_by_retiring && (pr.ris_idx ~= primary_ris_idx || handover_done)
                        active_role = pr;
                        ev_m = post_evals{m};
                    end
                end
            end
        end

        if ~isempty(active_role) && ~isempty(ev_m) && ev_m.feasible
            slot_idx = slot_idx + 1;
            if active_role.ris_idx > 0
                if ismember(active_role.ris_idx, ris_used_tick)
                    runtime_ris_conflict = true;
                end
                ris_used_tick(end+1) = active_role.ris_idx; %#ok<AGROW>
            end
            if any(strcmp(active_role.user_ids, 'U-CMD'))
                u_idx = find(strcmp(active_role.user_ids, 'U-CMD'), 1);
                best_cmd_sinr_tick = max(best_cmd_sinr_tick, ev_m.sinr_db_vec(u_idx));
            end
            if active_role.ris_idx == primary_ris_idx && ev_m.det_feasible && ~runtime_ris_conflict
                primary_served_this_tick = true;
                if m == incumbent_uav && (incumbent_uav ~= relay_uav)
                    t_old_last_service_s = t;
                end
                if m == relay_uav && (t >= plan_delay_s - 1e-9) && handover_done && isnan(t_new_first_service_s)
                    t_new_first_service_s = t;
                end
            end
            tick_slots{end+1} = struct( ... %#ok<AGROW>
                'slot_id', slot_idx, ...
                'uav_id', dcfg.uav_ids{m}, ...
                'ris_id', ifelse_ris_name(active_role.ris_idx, dcfg), ...
                'user_ids', {active_role.user_ids}, ...
                'nlos_target_id', active_role.target_id, ...
                'sensing_mode', active_role.sensing_mode, ...
                'min_sinr_db', round(ev_m.min_sinr_db, 2));
        end
    end

    service_trace(k) = primary_served_this_tick;
    cmd_sinr_trace_db(k) = best_cmd_sinr_tick;
    tdm_ledger{k} = struct('t_s', t, 'num_active_slots', slot_idx, 'slots', {tick_slots});

    if primary_served_this_tick
        if isfinite(last_service_t_primary)
            max_primary_gap_s = max(max_primary_gap_s, t - last_service_t_primary);
        else
            max_primary_gap_s = max(max_primary_gap_s, t);
        end
        last_service_t_primary = t;
    end
end

if isfinite(last_service_t_primary)
    max_primary_gap_s = max(max_primary_gap_s, T_end - last_service_t_primary);
else
    max_primary_gap_s = T_end;
end

% ---- Optional Authentic 28 GHz Noisy Wideband OFDM Echo Verification ----
waveform_checks = struct('ran', false, 'pre_handover', [], 'post_handover', [], 'other_zones', {{}});
if logical(run_waveforms) && ~illegal_airspace && ~runtime_ris_conflict && ~tdm_overflow
    waveform_checks.ran = true;
    base_seed = int32(incident.seed);

    % 1) Incumbent pre-handover noisy wideband CPI (at waypoint 1, before departure)
    if incumbent_uav > 0 && ~isempty(init_evals{incumbent_uav}) && init_evals{incumbent_uav}.feasible && ...
            ~strcmp(init_evals{incumbent_uav}.sensing_mode, 'off')
        q_inc = double(incident.uavs(incumbent_uav).init_pos(:));
        spec_pre = build_node_spec_from_role(init_roles(incumbent_uav), incident, 1, dcfg);
        waveform_checks.pre_handover = run_wideband_cpi(q_inc, spec_pre, init_evals{incumbent_uav}, base_seed + 101, dcfg);
    end

    % 2) Relay / post-dispatch noisy wideband CPIs upon arrival (at waypoint 4)
    other_list = {};
    for m = 1:M
        pr = post_roles(m);
        ev_p = post_evals{m};
        if uav_arrived_goal(m) && ~isempty(ev_p) && ev_p.feasible && ~strcmp(ev_p.sensing_mode, 'off')
            q_arr = double(pr.goal_pos(:));
            spec_post = build_node_spec_from_role(pr, incident, 4, dcfg);
            rx_m = run_wideband_cpi(q_arr, spec_post, ev_p, base_seed + 200 + 17 * m, dcfg);
            rx_m.uav_id = dcfg.uav_ids{m};
            rx_m.ris_id = ifelse_ris_name(pr.ris_idx, dcfg);
            rx_m.target_id = pr.target_id;
            if m == relay_uav
                waveform_checks.post_handover = rx_m;
                % If waveform failed to lock at t_new_first_service_s, invalidate new service!
                if ~rx_m.locked_nlos
                    t_new_first_service_s = nan;
                end
            else
                other_list{end+1} = rx_m; %#ok<AGROW>
            end
        end
    end
    waveform_checks.other_zones = other_list;
end

zero_blackout_ok = (max_primary_gap_s <= dcfg.max_service_gap_s + 1e-6) && ~isnan(t_new_first_service_s);
any_safety_violation = illegal_airspace || runtime_ris_conflict || tdm_overflow || ...
                       collision_violation || rth_energy_violation;

t_post_start = plan_delay_s;
if ~isnan(t_new_arrive_s)
    t_post_start = max(plan_delay_s, min(T_end, t_new_arrive_s));
end
post_mask = (ticks >= min(T_end, t_post_start) - 1e-9);
min_cmd_post = -inf;
if any(post_mask)
    min_cmd_post = min(cmd_sinr_trace_db(post_mask));
end

% Collect post-handover steady-state user SINR coverage & active fine-sensing targets
all_uid_list = {incident.users.id};
n_users_all = numel(all_uid_list);
post_user_best_sinr = -inf(1, n_users_all);
post_served_users = {};
post_fine_targets = {};
for m = 1:M
    pr = post_roles(m);
    ev_p = post_evals{m};
    if ~strcmp(pr.mode, 'rth') && ~strcmp(pr.mode, 'idle') && uav_arrived_goal(m) && ...
            ~isempty(ev_p) && ev_p.feasible && ~runtime_ris_conflict
        for ku = 1:numel(pr.user_ids)
            iu = find(strcmp(all_uid_list, pr.user_ids{ku}), 1);
            if ~isempty(iu)
                post_user_best_sinr(iu) = max(post_user_best_sinr(iu), ev_p.sinr_db_vec(ku));
            end
        end
        if strcmp(pr.sensing_mode, 'fine') && ev_p.det_feasible && ~isempty(pr.target_id)
            if ~ismember(pr.target_id, post_fine_targets)
                post_fine_targets{end+1} = pr.target_id; %#ok<AGROW>
            end
        end
    end
end
for iu = 1:n_users_all
    if isfinite(post_user_best_sinr(iu))
        post_served_users{end+1} = all_uid_list{iu}; %#ok<AGROW>
    end
end

mid_tick_idx = min(n_ticks, max(1, round(plan_delay_s / dt) + 1));

tl = struct( ...
    'plan_delay_s', plan_delay_s, ...
    't_old_last_service_s', t_old_last_service_s, ...
    't_new_arrive_s', t_new_arrive_s, ...
    't_ris_handover_s', t_ris_handover_s, ...
    't_new_first_service_s', t_new_first_service_s, ...
    'alert_to_new_service_s', t_new_first_service_s, ...
    'handoff_gap_s', t_new_first_service_s - t_old_last_service_s, ...
    'max_primary_service_gap_s', max_primary_gap_s, ...
    'zero_blackout_achieved', logical(zero_blackout_ok), ...
    'min_inter_uav_dist_m', min_inter_uav_dist_m, ...
    'min_dist_pair', min_dist_pair, ...
    'min_dist_time_s', min_dist_time_s, ...
    'final_soc_pct', soc_trace_pct(end, :), ...
    'min_cmd_sinr_post_db', min_cmd_post, ...
    'post_user_ids', {all_uid_list}, ...
    'post_user_sinr_db', round(post_user_best_sinr, 2), ...
    'post_served_users', {post_served_users}, ...
    'post_fine_targets', {post_fine_targets}, ...
    'violations', struct( ...
        'any_violation', logical(any_safety_violation), ...
        'illegal_airspace', logical(illegal_airspace), ...
        'illegal_reason', illegal_reason, ...
        'ris_double_booking', logical(runtime_ris_conflict), ...
        'tdm_slot_overflow', logical(tdm_overflow), ...
        'collision_lt_12m', logical(collision_violation), ...
        'rth_energy_breach', logical(rth_energy_violation)), ...
    'waveform_checks', waveform_checks, ...
    'service_trace', service_trace(:).', ...
    'soc_trace_pct', soc_trace_pct, ...
    'pos_trace', pos_trace, ...
    'tdm_ledger_sample', {tdm_ledger([1, mid_tick_idx, n_ticks])});
end

function d = rth_path_dist(q_cur, pad_pos)
if pad_pos(3) >= 22.0 && (abs(q_cur(1) - pad_pos(1)) > 0.20 || abs(q_cur(3) - pad_pos(3)) > 0.20)
    wp1 = [pad_pos(1), q_cur(2), pad_pos(3)];
    d = norm(wp1 - q_cur) + norm(pad_pos - wp1);
else
    d = norm(pad_pos - q_cur);
end
end

function wp = next_rth_waypoint(q_cur, pad_pos)
% Altitude-stratified RTH lane entry: climbs to dedicated high-altitude East RTH lane first
% before cruising N-S so returning UAVs maintain >= 13.4 m 3D clearance from active West stations.
if pad_pos(3) >= 22.0 && (abs(q_cur(1) - pad_pos(1)) > 0.20 || abs(q_cur(3) - pad_pos(3)) > 0.20)
    wp = [pad_pos(1), q_cur(2), pad_pos(3)];
else
    wp = pad_pos;
end
end

function spec = build_node_spec_from_role(role, incident, wp_idx, dcfg)
% Maps role assignment ('ris_idx', 'user_ids', 'gamma_req_db', 'target_id', 'sensing_mode')
% into concrete 2-user, 2-target-slot node_spec for eval_node_physics & run_wideband_cpi.
u_pos = zeros(2, 3);
for k = 1:2
    uid = role.user_ids{k};
    idx_u = find(strcmp({incident.users.id}, uid), 1);
    assert(~isempty(idx_u), 'Unknown user_id: %s', uid);
    u_pos(k, :) = double(incident.users(idx_u).pos(:).');
end

% Slot 1: street LoS reference anchor near the UAV's sector; Slot 2: recessed blind-zone UGV
ref_anchor = [-10.0, 0.0, 0.0];
tgt_prior = [-10.0, 10.0, 0.0];
tgt_true  = [-10.0, 10.0, 0.0];
rcs_vec   = [20.0; 30.0];
sc_phase  = [0.7, 2.1];

if ~isempty(role.target_id) && ~strcmp(role.sensing_mode, 'off')
    idx_t = find(strcmp({incident.targets.id}, role.target_id), 1);
    assert(~isempty(idx_t), 'Unknown target_id: %s', role.target_id);
    tg = incident.targets(idx_t);
    ref_anchor = double(tg.los_ref_pos(:).');
    n_wp = size(tg.waypoints_true, 1);
    w_use = max(1, min(n_wp, wp_idx));
    tgt_true = double(tg.waypoints_true(w_use, :));
    tgt_prior = tgt_true + double(tg.prior_offset_xyz(:).');
    rcs_vec = [20.0; double(tg.rcs_true_m2)];
    sc_phase = double(tg.scatter_phase(:).');
else
    % Comm-only mode: place dummy reference on Main Avenue below UAV
    ref_anchor = [u_pos(1, 1), u_pos(1, 2), 0.0];
end

spec = struct( ...
    'ris_idx', double(role.ris_idx), ...
    'users_pos', u_pos, ...
    'gamma_req_db', double(role.gamma_req_db(:).'), ...
    'prior_pos', [ref_anchor; tgt_prior], ...
    'targets_true', [ref_anchor; tgt_true], ...
    'rcs_true_vec', rcs_vec, ...
    'scatter_phase', sc_phase, ...
    'sensing_mode', char(role.sensing_mode), ...
    'rcs_design', dcfg.rcs_design, ...
    'refine_ris', false);
end

function idx = zone_to_ris_idx(zone_name)
switch lower(zone_name)
    case 'east',  idx = 1;
    case 'north', idx = 2;
    case 'west',  idx = 3;
    otherwise,    idx = 0;
end
end

function s = ifelse_ris_name(idx, dcfg)
if idx >= 1 && idx <= numel(dcfg.ris_panels)
    s = dcfg.ris_panels(idx).id;
else
    s = 'NONE';
end
end

function v = ifelse_val(cond, a, b)
if cond, v = a; else, v = b; end
end

function s = ifelse_str(cond, a, b)
if cond, s = a; else, s = b; end
end
