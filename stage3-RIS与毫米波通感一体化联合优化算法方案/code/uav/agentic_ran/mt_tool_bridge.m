function out = mt_tool_bridge(action, varargin)
% MT_TOOL_BRIDGE  Persistent TCP JSON-line worker and multi-frame tracking environment
% for Pure-Physics Multi-Frame Agentic AI-RAN (Proposal v2.1).
%
% Physical & Evaluation Invariants:
%   1. Offline Policy Comparison + real physical UAV flight advance (<=4.0 m per 0.4 s CPI;
%      NO instant same-frame teleportation!).
%   2. Single shared 4,800-symbol pool deducted on every real RF emission; if remaining_symbols
%      allows 175-sym coarse recovery but <256 for fine, Kalman filter updates with R_coarse.
%   3. Strict per-frame reset of locked/capture_source/prev_5x5_spec; optimizer cache key
%      includes current predicted prior; pre-generated shared true trajectory & per-target RCS.
%   4. Same-frame, same-station, same-codebook, same-range-grid assertion for T1 NC2 merge.
%   5. Frozen code/uav/nlos_crb/ is NEVER modified.
switch action
    case 'serve_tcp'
        serve_tcp(varargin{1});
        out = [];
    case 'init_episode'
        out = init_episode(varargin{1});
    case 'step_frame'
        [resp, st] = step_frame(varargin{1}, varargin{2});
        out = struct('response', resp, 'state', st);
    case 'call_tool'
        [resp, st] = call_tool(varargin{1}, varargin{2}, varargin{3});
        out = struct('response', resp, 'state', st);
    case 'commit_frame'
        [resp, st] = commit_frame(varargin{1});
        out = struct('response', resp, 'state', st);
    case 'finalize_audit'
        out = finalize_audit(varargin{1});
    otherwise
        error('mt_tool_bridge: unknown action %s', action);
end
end

function serve_tcp(port)
acfg = ar_config('full');
client = tcpclient('127.0.0.1', double(port), 'Timeout', 3600);
configureTerminator(client, 'LF');
ep_state = [];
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
    cmd = req.cmd;
    t0 = tic;
    try
        switch cmd
            case 'ping'
                resp = struct('ok', true, 'pong', true, 'bridge', 'mt_tool_bridge', ...
                              'matlab_version', version, 'bridge_ms', toc(t0) * 1000);
            case 'quit'
                writeline(client, jsonencode(struct('ok', true, 'bye', true)));
                break;
            case 'init_episode'
                ep_state = init_episode(req.params, acfg);
                resp = struct('ok', true, 'episode_id', ep_state.episode_id, ...
                              'num_frames', ep_state.num_frames, ...
                              'dt_s', ep_state.dt_s, ...
                              'allow_comm_relax', ep_state.allow_comm_relax, ...
                              'budget_ledger', ep_state.ledger, ...
                              'uav_init_pos', ep_state.uav_pos(:).');
            case 'step_frame'
                fidx = double(req.frame_idx);
                [f_resp, ep_state] = step_frame(ep_state, fidx);
                resp = struct('ok', true, 'frame_response', f_resp);
            case 'call_tool'
                args = struct();
                if isfield(req, 'args') && isstruct(req.args)
                    args = req.args;
                end
                [t_resp, ep_state] = call_tool(ep_state, req.tool_name, args);
                resp = struct('ok', true, 'tool_response', t_resp);
            case 'commit_frame'
                [c_resp, ep_state] = commit_frame(ep_state);
                resp = struct('ok', true, 'commit_response', c_resp);
            case 'finalize_audit'
                resp = struct('ok', true, 'audit_summary', finalize_audit(ep_state));
            otherwise
                resp = struct('ok', false, 'error', sprintf('Unknown cmd: %s', cmd));
        end
    catch ME
        resp = struct('ok', false, 'error', ME.message, 'identifier', ME.identifier);
    end
    writeline(client, jsonencode(resp));
end
clear client;
end

function st = init_episode(params, acfg)
if nargin < 2, acfg = ar_config('full'); end

% Use archived Gate 4 pure-noise calibrated thresholds (P_fa = 0)
acfg.thresh_stage_b_5x5_linear = acfg.archived_cal_5x5_linear;
acfg.thresh_stage_b_7x7_linear = acfg.archived_cal_7x7_linear;
acfg.thresh_stage_b_5x5_nc2_linear = acfg.archived_cal_5x5_nc2_linear;

trial = double(params.trial);
scenario_type = 'S4_compound';
if isfield(params, 'scenario_type'), scenario_type = char(params.scenario_type); end

gamma_main_db = acfg.mt.gamma_main_db;
if isfield(params, 'gamma_main_db'), gamma_main_db = double(params.gamma_main_db); end
allow_comm_relax = acfg.mt.allow_comm_relax_default;
if isfield(params, 'allow_comm_relax'), allow_comm_relax = logical(params.allow_comm_relax); end
gamma_relax_db = acfg.mt.gamma_relax_db;
if isfield(params, 'gamma_relax_db'), gamma_relax_db = double(params.gamma_relax_db); end
max_symbols = acfg.mt.max_symbols_pool;
if isfield(params, 'max_symbols'), max_symbols = double(params.max_symbols); end
max_reloc_kj = acfg.mt.max_reloc_energy_kj;
if isfield(params, 'max_reloc_energy_kj'), max_reloc_kj = double(params.max_reloc_energy_kj); end

cfg = acfg.base_cfg;
cfg.comm_sinr_db = [gamma_main_db, gamma_main_db];
cfg.comm_gamma = 10.^(cfg.comm_sinr_db / 10);
acfg.base_cfg = cfg;

% Pre-generate ONE fixed ground-truth 8-CPI trajectory independent of any policy
traj = mt_trajectory('generate', acfg, trial, scenario_type);

% Initialize UAV at frame-1 nominal hover site using ONLY frame-1 observable prior & rcs_design
sc1 = struct('prior', traj.init_prior, 'users', traj.users, 'seed', traj.seed);
opt1 = solve_init_site_cached(sc1, acfg.rcs_design_nominal, acfg.uav_init_pos, cfg);
q_start = opt1.eval.q(:);
if ~opt1.eval.feasible
    q_start = acfg.uav_init_pos(:);
end

% Initialize independent CV Kalman filters for T1 and T2 (strictly observable!)
kf1 = mt_trajectory('kf_init', traj.init_prior(1, 1:2), traj.init_vel_est(1, :), ...
    acfg.mt.kf_init_pos_std_m, acfg.mt.kf_init_vel_std_mps);
kf2 = mt_trajectory('kf_init', traj.init_prior(2, 1:2), traj.init_vel_est(2, :), ...
    acfg.mt.kf_init_pos_std_m, acfg.mt.kf_init_vel_std_mps);

st = struct();
st.episode_id = sprintf('mt_%s_tr%03d_g%g_rel%d', scenario_type, trial, gamma_main_db, double(allow_comm_relax));
st.acfg = acfg;
st.cfg = cfg;
st.traj = traj;
st.num_frames = traj.num_frames;
st.dt_s = traj.dt_s;
st.rcs_design = acfg.rcs_design_nominal;
st.gamma_main_db = gamma_main_db;
st.gamma_relax_db = gamma_relax_db;
st.allow_comm_relax = allow_comm_relax;

% Cross-frame inherited state (ONLY filter posterior, UAV physical kinematics, remaining budgets)
st.kf = {kf1; kf2};
st.uav_pos = q_start;
st.uav_goal = q_start;
st.uav_in_transit = false;
st.uav_eta_frames = 0;

% Shared resource ledger across all 8 CPIs
st.ledger = struct( ...
    'max_symbols', max_symbols, ...
    'used_symbols', 0, ...
    'remaining_symbols', max_symbols, ...
    'tx_emissions', 0, ...
    'max_reloc_energy_kj', max_reloc_kj, ...
    'used_reloc_energy_kj', 0.0, ...
    'remaining_reloc_energy_kj', max_reloc_kj, ...
    'used_reloc_dist_m', 0.0, ...
    'reloc_commands', 0, ...
    'total_opt_seconds', opt1.opt_seconds, ...
    'total_rx_seconds', 0.0, ...
    'total_air_ms', 0.0, ...
    'uav_pos', q_start(:).', ...
    'uav_goal', q_start(:).', ...
    'uav_in_transit', false, ...
    'uav_eta_frames', 0);

% Strictly per-frame volatile state (reset at start of every step_frame!)
st.current_frame = 0;
st.frame_open = false;
st.frame_scene = [];
st.frame_eval = [];
st.frame_coarse = [];
st.frame_fine = [];
st.frame_locked = [false; false];
st.frame_capture_source = {'none'; 'none'};
st.frame_fine_ran = [false; false];
st.frame_est_pos = traj.init_prior;
st.frame_est_mode = {'pred_only'; 'pred_only'};
st.frame_prev_5x5_spec = [];
st.frame_prev_5x5_meta = [];
st.frame_recovery_action = 'none';
st.frame_active_gamma_db = gamma_main_db;
st.frame_emitted_symbols = 0;
st.frame_min_sinr_db = nan;
st.frame_max_pow_frac = nan;
st.frame_d_br_m = norm(q_start - cfg.ris_pos(:));
st.frame_pred_std_t2_m = sqrt(trace(kf2.P(1:2, 1:2)));
st.frame_design_metrics = struct();
st.frame_tx_idx = 0;

% Policy-safe recent frame history & post-hoc audit rows
st.public_history = {};
st.audit_frames = {};
end

function [resp, st] = step_frame(st, frame_idx)
assert(frame_idx == st.current_frame + 1, ...
    'mt_tool_bridge: frames must advance sequentially (got %d, expected %d)', frame_idx, st.current_frame + 1);
assert(~st.frame_open, 'mt_tool_bridge: previous frame must be committed before step_frame');
assert(frame_idx <= st.num_frames, 'mt_tool_bridge: frame_idx exceeds num_frames');

st.current_frame = frame_idx;
st.frame_open = true;
st.frame_tx_idx = 0;

% ---- 1. Physical UAV flight advance for t > 1 (<= 4.0 m per 0.4 s; NO instant teleport!) ----
step_flight_m = 0.0;
step_energy_kj = 0.0;
if frame_idx > 1 && st.uav_in_transit
    vec = st.uav_goal - st.uav_pos;
    rem_d = norm(vec);
    max_step = st.acfg.mt.uav_step_max_m; % 4.0 m per 0.4 s
    e_per_m = (st.acfg.uav_fly_power_w / st.acfg.uav_speed_mps) / 1000.0; % 0.016 kJ/m
    max_e_step = st.ledger.remaining_reloc_energy_kj / e_per_m;
    step_d = min([rem_d, max_step, max(0.0, max_e_step)]);
    if step_d > 1e-6
        q_next = st.uav_pos + (step_d / max(rem_d, eps)) * vec;
        q_mid = 0.5 * (st.uav_pos + q_next);
        if nc_geometry('feasible_pos', q_next, st.cfg) && nc_geometry('feasible_pos', q_mid, st.cfg)
            st.uav_pos = q_next;
            step_flight_m = step_d;
            step_energy_kj = step_d * e_per_m;
            st.ledger.used_reloc_dist_m = st.ledger.used_reloc_dist_m + step_flight_m;
            st.ledger.used_reloc_energy_kj = st.ledger.used_reloc_energy_kj + step_energy_kj;
            st.ledger.remaining_reloc_energy_kj = max(0.0, st.ledger.max_reloc_energy_kj - st.ledger.used_reloc_energy_kj);
        else
            % Stop transit safely if segment clips far-field boundary
            st.uav_goal = st.uav_pos;
            st.uav_in_transit = false;
        end
    end
    rem_after = norm(st.uav_goal - st.uav_pos);
    if rem_after <= 1e-3 || st.ledger.remaining_reloc_energy_kj <= 1e-5
        st.uav_in_transit = false;
        st.uav_eta_frames = 0;
    else
        st.uav_eta_frames = ceil(rem_after / max_step);
    end
end
st.ledger.uav_pos = st.uav_pos(:).';
st.ledger.uav_goal = st.uav_goal(:).';
st.ledger.uav_in_transit = st.uav_in_transit;
st.ledger.uav_eta_frames = st.uav_eta_frames;

% ---- 2. Kalman predict step (strictly observable!) ----
if frame_idx > 1
    st.kf{1} = mt_trajectory('kf_predict', st.kf{1}, st.dt_s, st.acfg.mt.kf_q_accel * 0.5);
    st.kf{2} = mt_trajectory('kf_predict', st.kf{2}, st.dt_s, st.acfg.mt.kf_q_accel);
end
prior_t = zeros(st.cfg.Q, 3);
prior_t(1, 1:2) = st.kf{1}.x(1:2).';
prior_t(2, 1:2) = st.kf{2}.x(1:2).';
% Clamp predicted prior gently inside physical domain for valid RIS spherical angles
prior_t(1, 1) = max(-18.5, min(-1.5, prior_t(1, 1)));
prior_t(1, 2) = max(-155.0, min(155.0, prior_t(1, 2)));
prior_t(2, 1) = max(1.5, min(20.0, prior_t(2, 1)));
prior_t(2, 2) = max(-5.5, min(5.5, prior_t(2, 2)));

% ---- 3. STRICT PER-FRAME RESET (Zero stale locked/prev_5x5 carryover!) ----
st.frame_locked = [false; false];
st.frame_capture_source = {'none'; 'none'};
st.frame_fine_ran = [false; false];
st.frame_est_pos = prior_t;
st.frame_est_mode = {'pred_only'; 'pred_only'};
st.frame_prev_5x5_spec = [];
st.frame_prev_5x5_meta = [];
st.frame_recovery_action = 'none';
st.frame_active_gamma_db = st.gamma_main_db;
st.frame_emitted_symbols = 0;
st.frame_pred_std_t2_m = sqrt(trace(st.kf{2}.P(1:2, 1:2)));
st.frame_d_br_m = norm(st.uav_pos - st.cfg.ris_pos(:));

% Build frame scene (targets_true used ONLY internally for echo synthesis & audit!)
sc_t = struct();
sc_t.seed = st.traj.seed + 1000 * frame_idx;
sc_t.users = st.traj.users;
sc_t.rel_rcs = st.traj.rel_rcs;
sc_t.scatter_phase = st.traj.scatter_phase;
sc_t.prior = prior_t;
sc_t.targets = squeeze(st.traj.targets_true(frame_idx, :, :));
st.frame_scene = sc_t;
rcs_t_vec = st.traj.rcs_true_vec(frame_idx, :).';

% ---- 4. Local hover design at CURRENT physical UAV position q(t) & current prior_t ----
cfg_t = st.cfg;
cfg_t.comm_sinr_db = [st.gamma_main_db, st.gamma_main_db];
cfg_t.comm_gamma = 10.^(cfg_t.comm_sinr_db / 10);
[ev, dt_opt] = solve_hover_design_cached(st.uav_pos, prior_t, st.traj.users, st.rcs_design, cfg_t);
st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + dt_opt;
st.frame_eval = ev;
dm = ar_rx_observable('design_metrics', st.uav_pos, prior_t, st.traj.users, ev, cfg_t);
st.frame_design_metrics = dm;
st.frame_min_sinr_db = dm.min_sinr_db;
st.frame_max_pow_frac = dm.max_pow_frac;

% ---- 5. Nominal CPI emission (Stage A 81 + conditional Stage B 175 + conditional Fine 256) ----
fp2d = struct();
co_out = [];
fo_out = [];
if ev.feasible && st.ledger.remaining_symbols >= st.acfg.symbols_stage_a
    % Check if enough symbols for Stage B too; if < 256 total but >= 81, Stage A still runs
    can_stage_b = (st.ledger.remaining_symbols >= st.acfg.symbols_stage_a + st.acfg.symbols_stage_b);
    [seed_c, st] = next_tx_seed(st, frame_idx);
    co_out = ar_rx_observable('coarse_observable', st.uav_pos, sc_t, ev, rcs_t_vec, seed_c, st.acfg, ...
        struct('mode', 'full', 'codebook', '5x5', 'use_ris', can_stage_b, 'enable_nc_merge', false));
    st = deduct_symbols(st, co_out.emitted_coarse_symbols, co_out.rx_seconds);

    st.frame_coarse = co_out;
    st.frame_locked = co_out.locked(:);
    st.frame_capture_source = co_out.capture_source;
    for q_i = 1:st.cfg.Q
        if st.frame_locked(q_i)
            st.frame_est_pos(q_i, :) = co_out.coarse_pos(q_i, :);
            st.frame_est_mode{q_i} = 'coarse_only';
        end
    end
    if co_out.stage_b_ran
        st.frame_prev_5x5_spec = co_out.stage_b_snr_map;
        st.frame_prev_5x5_meta = co_out.stage_b_merge_meta;
        fp2d = co_out.stage_b_2d_fingerprint;
    end

    % Run fine immediately ONLY if T2 is locked (or T1 locked & no T2 recovery needed later)
    % Wait: if T2 is LOCKED now and budget >= 256, run fine now (0 LLM wakeup normal frame!).
    % If T2 is UNLOCKED, defer fine until after optional recovery action so we don't waste
    % 256 fine symbols twice in the same frame!
    if st.frame_locked(2) && any(st.frame_locked) && st.ledger.remaining_symbols >= st.acfg.symbols_fine
        [seed_f, st] = next_tx_seed(st, frame_idx);
        fo_out = ar_rx_observable('fine_observable', st.uav_pos, sc_t, co_out, ev, rcs_t_vec, st.rcs_design, seed_f, st.acfg, ...
            struct('use_ris', true, 'run_recenter', true));
        st = deduct_symbols(st, fo_out.emitted_fine_symbols, fo_out.rx_seconds);
        st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + fo_out.recenter_opt_seconds;
        st.frame_fine = fo_out;
        for q_i = 1:st.cfg.Q
            if fo_out.fine_ran(q_i)
                st.frame_fine_ran(q_i) = true;
                st.frame_est_pos(q_i, :) = fo_out.fine_pos(q_i, :);
                st.frame_est_mode{q_i} = 'fine';
            end
        end
    end
end

needs_intervention = (~st.frame_locked(2));
resp = build_public_frame_payload(st, fp2d, needs_intervention, step_flight_m, step_energy_kj);
end

function [resp, st] = call_tool(st, tool_name, args)
assert(st.frame_open, 'mt_tool_bridge: call_tool requires an open frame');
fidx = st.current_frame;
sc_t = st.frame_scene;
rcs_t_vec = st.traj.rcs_true_vec(fidx, :).';
rem_frames = st.num_frames - fidx;

switch tool_name
    case 'probe_reloc_gain'
        % T0: Pure compute (0 symbols, 0 kJ). Evaluates feasible street-corridor candidate sites
        % reachable within remaining_reloc_energy_kj and reports physical ETA in frames!
        t0 = tic;
        cfg_t = st.cfg;
        cfg_t.comm_sinr_db = [st.gamma_main_db, st.gamma_main_db];
        cfg_t.comm_gamma = 10.^(cfg_t.comm_sinr_db / 10);
        e_per_m = (st.acfg.uav_fly_power_w / st.acfg.uav_speed_mps) / 1000.0;
        max_dist_e = st.ledger.remaining_reloc_energy_kj / e_per_m;
        max_dist_t = rem_frames * st.acfg.mt.uav_step_max_m; % Max physically reachable before episode ends
        max_dist = min(max_dist_e, max_dist_t);

        curr_snr = st.frame_design_metrics.pred_c2_snr_t2_db;
        best = struct('found', false, 'q_cand', st.uav_pos(:).', 'dist_m', 0.0, ...
                      'energy_kj', 0.0, 'eta_frames', 0, 'curr_pred_snr_db', curr_snr, ...
                      'cand_pred_snr_db', curr_snr, 'expected_gain_db', 0.0, ...
                      'cand_corner_div', st.frame_design_metrics.corner_div_5pt);

        if max_dist >= 2.0 && rem_frames >= 1
            % Evaluate targeted local + mid-range corridor offsets along y & x & z
            % (compact deterministic grid: <= 10 points -> fast ~0.5 s!)
            q0 = st.uav_pos(:);
            offsets = [ ...
                 0,  4,  0;  0, -4,  0; ...
                 0,  8,  0;  0, -8,  0; ...
                 0, 12,  0;  0, -12, 0; ...
                 4,  0,  0; -4,  0,  0; ...
                 4,  4, -2;  4, -4, -2];
            for k = 1:size(offsets, 1)
                qc = q0 + offsets(k, :).';
                d = norm(qc - q0);
                if d > max_dist + 1e-6 || d < 1.0, continue; end
                if ~nc_geometry('feasible_pos', qc, cfg_t), continue; end
                if ~nc_geometry('feasible_pos', 0.5 * (q0 + qc), cfg_t), continue; end
                ev_c = nc_optimizer('eval_point', qc, sc_t.prior, sc_t.users, st.rcs_design, true, 'proposed', cfg_t);
                if ~ev_c.feasible, continue; end
                dm_c = ar_rx_observable('design_metrics', qc, sc_t.prior, sc_t.users, ev_c, cfg_t);
                gain_db = dm_c.pred_c2_snr_t2_db - curr_snr;
                if ~best.found || gain_db > best.expected_gain_db + 1e-4
                    best.found = true;
                    best.q_cand = qc(:).';
                    best.dist_m = round(d, 2);
                    best.energy_kj = round(d * e_per_m, 4);
                    best.eta_frames = ceil(d / st.acfg.mt.uav_step_max_m);
                    best.cand_pred_snr_db = round(dm_c.pred_c2_snr_t2_db, 2);
                    best.expected_gain_db = round(gain_db, 2);
                    best.cand_corner_div = round(dm_c.corner_div_5pt, 2);
                end
            end
        end
        dt_p = toc(t0);
        st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + dt_p;
        resp = struct('accepted', true, 'tool', 'probe_reloc_gain', ...
                      'probe', best, 'remaining_frames', rem_frames, ...
                      'budget_ledger', st.ledger);

    case 'retest_5x5_nc2'
        % T1: Same tracking frame, same UAV position, same 5x5 codebook & range grid!
        if st.ledger.remaining_symbols < st.acfg.symbols_stage_b
            resp = make_reject('insufficient_symbols', 'Remaining symbols < 175 for T1 retest.', st);
            return;
        end
        if isempty(st.frame_eval) || ~st.frame_eval.feasible
            resp = make_reject('design_infeasible', 'Current frame design infeasible.', st);
            return;
        end
        [seed_r, st] = next_tx_seed(st, fidx);
        los_p = struct('valid', false);
        if ~isempty(st.frame_coarse) && isfield(st.frame_coarse, 'los_est_params')
            los_p = st.frame_coarse.los_est_params;
        end
        can_merge = ~isempty(st.frame_prev_5x5_spec) && isstruct(st.frame_prev_5x5_meta) && isfield(st.frame_prev_5x5_meta, 'q');
        co2 = ar_rx_observable('coarse_observable', st.uav_pos, sc_t, st.frame_eval, rcs_t_vec, seed_r, st.acfg, ...
            struct('mode', 'stage_b_only', 'codebook', '5x5', 'use_ris', true, ...
                   'prior_los_est', los_p, ...
                   'prior_stage_b_spec', st.frame_prev_5x5_spec, ...
                   'prior_stage_b_meta', st.frame_prev_5x5_meta, ...
                   'enable_nc_merge', can_merge, ...
                   'strict_merge_check', true));
        st = deduct_symbols(st, co2.emitted_coarse_symbols, co2.rx_seconds);
        st.frame_recovery_action = 'retest_5x5_nc2';
        st = apply_stage_b_recovery_result(st, co2, st.frame_eval, rcs_t_vec, fidx);
        resp = struct('accepted', true, 'tool', 'retest_5x5_nc2', ...
                      'locked_t2', logical(st.frame_locked(2)), ...
                      'est_mode_t2', st.frame_est_mode{2}, ...
                      'fingerprint_2d', co2.stage_b_2d_fingerprint, ...
                      'telemetry', build_tool_telemetry(st, co2), ...
                      'budget_ledger', st.ledger);

    case 'widen_7x7'
        % T2: Same frame, 7x7 widened coarse scan (optional directional center_offset_deg)
        if st.ledger.remaining_symbols < st.acfg.symbols_stage_b
            resp = make_reject('insufficient_symbols', 'Remaining symbols < 175 for T2 widen_7x7.', st);
            return;
        end
        if isempty(st.frame_eval) || ~st.frame_eval.feasible
            resp = make_reject('design_infeasible', 'Current frame design infeasible.', st);
            return;
        end
        c_off = [0.0, 0.0];
        if isfield(args, 'center_offset_deg') && numel(args.center_offset_deg) == 2
            c_off = double(args.center_offset_deg(:).');
        end
        [seed_w, st] = next_tx_seed(st, fidx);
        los_p = struct('valid', false);
        if ~isempty(st.frame_coarse) && isfield(st.frame_coarse, 'los_est_params')
            los_p = st.frame_coarse.los_est_params;
        end
        co2 = ar_rx_observable('coarse_observable', st.uav_pos, sc_t, st.frame_eval, rcs_t_vec, seed_w, st.acfg, ...
            struct('mode', 'stage_b_only', 'codebook', '7x7', 'use_ris', true, ...
                   'prior_los_est', los_p, 'enable_nc_merge', false, 'center_offset_deg', c_off));
        st = deduct_symbols(st, co2.emitted_coarse_symbols, co2.rx_seconds);
        st.frame_recovery_action = 'widen_7x7';
        st = apply_stage_b_recovery_result(st, co2, st.frame_eval, rcs_t_vec, fidx);
        resp = struct('accepted', true, 'tool', 'widen_7x7', ...
                      'locked_t2', logical(st.frame_locked(2)), ...
                      'est_mode_t2', st.frame_est_mode{2}, ...
                      'fingerprint_2d', co2.stage_b_2d_fingerprint, ...
                      'telemetry', build_tool_telemetry(st, co2), ...
                      'budget_ledger', st.ledger);

    case 'relocate_uav'
        % T3: Commit physical UAV flight goal; takes effect across subsequent 0.4 s steps
        % (<= 4.0 m/frame) — NEVER teleports within current frame!
        if rem_frames < 1
            resp = make_reject('final_frame', 'Cannot relocate on final frame.', st);
            return;
        end
        e_per_m = (st.acfg.uav_fly_power_w / st.acfg.uav_speed_mps) / 1000.0;
        if isfield(args, 'q_goal') && numel(args.q_goal) == 3
            qg = double(args.q_goal(:));
        else
            % Use best feasible candidate from probe_reloc_gain
            [pr, st] = call_tool(st, 'probe_reloc_gain', struct());
            if ~pr.probe.found
                resp = make_reject('no_feasible_reloc_site', 'No feasible candidate relocation site within energy/time.', st);
                return;
            end
            qg = double(pr.probe.q_cand(:));
        end
        if ~nc_geometry('feasible_pos', qg, st.cfg) || ~nc_geometry('feasible_pos', 0.5 * (st.uav_pos + qg), st.cfg)
            resp = make_reject('infeasible_q_goal', 'Target UAV position violates street canyon or far-field (>=14m).', st);
            return;
        end
        dist = norm(qg - st.uav_pos);
        need_kj = dist * e_per_m;
        if need_kj > st.ledger.remaining_reloc_energy_kj + 1e-6
            resp = make_reject('insufficient_energy', 'Relocation exceeds remaining flight energy.', st);
            return;
        end
        st.uav_goal = qg;
        st.uav_in_transit = (dist > 1e-3);
        st.uav_eta_frames = ceil(dist / st.acfg.mt.uav_step_max_m);
        st.ledger.uav_goal = qg(:).';
        st.ledger.uav_in_transit = st.uav_in_transit;
        st.ledger.uav_eta_frames = st.uav_eta_frames;
        st.ledger.reloc_commands = st.ledger.reloc_commands + 1;
        if strcmp(st.frame_recovery_action, 'none')
            st.frame_recovery_action = 'relocate_uav';
        else
            st.frame_recovery_action = [st.frame_recovery_action, '+relocate_uav'];
        end
        resp = struct('accepted', true, 'tool', 'relocate_uav', ...
                      'q_goal', qg(:).', 'dist_m', round(dist, 2), ...
                      'planned_energy_kj', round(need_kj, 4), ...
                      'eta_frames', st.uav_eta_frames, ...
                      'note', 'Physical flight starts on transition to next CPI (no same-frame teleport).', ...
                      'budget_ledger', st.ledger);

    case 'relax_comm_retest'
        % T4: Ablation ONLY (allow_comm_relax must be true!)
        if ~st.allow_comm_relax
            resp = make_reject('comm_relax_disabled', 'Comm relaxation disabled in main benchmark.', st);
            return;
        end
        if st.ledger.remaining_symbols < st.acfg.symbols_stage_b
            resp = make_reject('insufficient_symbols', 'Remaining symbols < 175 for T4 relax_comm_retest.', st);
            return;
        end
        g_req = st.gamma_relax_db;
        if isfield(args, 'gamma_u_db'), g_req = double(args.gamma_u_db); end
        if g_req < st.gamma_relax_db - 1e-6 || g_req > st.gamma_main_db + 1e-6
            resp = make_reject('unauthorized_gamma', 'gamma_u_db outside authorized relaxation envelope.', st);
            return;
        end
        cfg_r = st.cfg;
        cfg_r.comm_sinr_db = [g_req, g_req];
        cfg_r.comm_gamma = 10.^(cfg_r.comm_sinr_db / 10);
        [ev_r, dt_opt] = solve_hover_design_cached(st.uav_pos, sc_t.prior, st.traj.users, st.rcs_design, cfg_r);
        st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + dt_opt;
        if ~ev_r.feasible
            resp = make_reject('relax_design_infeasible', 'Relaxed design still infeasible.', st);
            return;
        end
        st.frame_active_gamma_db = g_req;
        st.frame_min_sinr_db = min(st.frame_min_sinr_db, ev_r.min_sinr_db);
        st.frame_max_pow_frac = max(st.frame_max_pow_frac, ev_r.max_pow_frac);
        [seed_x, st] = next_tx_seed(st, fidx);
        los_p = struct('valid', false);
        if ~isempty(st.frame_coarse) && isfield(st.frame_coarse, 'los_est_params')
            los_p = st.frame_coarse.los_est_params;
        end
        % Independent 5x5 retest (cannot merge with 10 dB spectrum because W_b changed!)
        co2 = ar_rx_observable('coarse_observable', st.uav_pos, sc_t, ev_r, rcs_t_vec, seed_x, st.acfg, ...
            struct('mode', 'stage_b_only', 'codebook', '5x5', 'use_ris', true, ...
                   'prior_los_est', los_p, 'enable_nc_merge', false));
        st = deduct_symbols(st, co2.emitted_coarse_symbols, co2.rx_seconds);
        st.frame_recovery_action = 'relax_comm_retest';
        st = apply_stage_b_recovery_result(st, co2, ev_r, rcs_t_vec, fidx);
        resp = struct('accepted', true, 'tool', 'relax_comm_retest', ...
                      'gamma_used_db', g_req, ...
                      'locked_t2', logical(st.frame_locked(2)), ...
                      'est_mode_t2', st.frame_est_mode{2}, ...
                      'fingerprint_2d', co2.stage_b_2d_fingerprint, ...
                      'telemetry', build_tool_telemetry(st, co2), ...
                      'budget_ledger', st.ledger);

    case 'skip_to_next_cpi'
        st.frame_recovery_action = 'skip_to_next_cpi';
        resp = struct('accepted', true, 'tool', 'skip_to_next_cpi', 'budget_ledger', st.ledger);

    otherwise
        resp = make_reject('unknown_tool', sprintf('Unknown tool: %s', tool_name), st);
end
end

function [resp, st] = commit_frame(st)
assert(st.frame_open, 'mt_tool_bridge: commit_frame called without open frame');
fidx = st.current_frame;
sc_t = st.frame_scene;
rcs_t_vec = st.traj.rcs_true_vec(fidx, :).';

% If T1 was locked during nominal Stage A, T2 remained unlocked after intervention, and fine
% hasn't run yet for T1, run T1 fine ONLY if remaining_symbols >= 256 (fair accounting!)
if st.frame_locked(1) && ~st.frame_fine_ran(1) && ~st.frame_locked(2) ...
        && ~isempty(st.frame_coarse) && ~isempty(st.frame_eval) && st.frame_eval.feasible ...
        && st.ledger.remaining_symbols >= st.acfg.symbols_fine
    [seed_f1, st] = next_tx_seed(st, fidx);
    fo1 = ar_rx_observable('fine_observable', st.uav_pos, sc_t, st.frame_coarse, st.frame_eval, ...
        rcs_t_vec, st.rcs_design, seed_f1, st.acfg, struct('use_ris', true, 'run_recenter', false));
    st = deduct_symbols(st, fo1.emitted_fine_symbols, fo1.rx_seconds);
    if fo1.fine_ran(1)
        st.frame_fine_ran(1) = true;
        st.frame_est_pos(1, :) = fo1.fine_pos(1, :);
        st.frame_est_mode{1} = 'fine';
    end
end

% ---- Kalman measurement update (strictly R_fine vs R_coarse vs prediction-only!) ----
innov = [nan; nan];
for q_i = 1:st.cfg.Q
    if st.frame_locked(q_i)
        if st.frame_fine_ran(q_i)
            r_std = st.acfg.mt.kf_r_fine_m;
        else
            r_std = st.acfg.mt.kf_r_coarse_m;
        end
        st.kf{q_i} = mt_trajectory('kf_update', st.kf{q_i}, st.frame_est_pos(q_i, 1:2), r_std);
        innov(q_i) = st.kf{q_i}.last_innov_m;
    else
        st.kf{q_i}.consec_miss = st.kf{q_i}.consec_miss + 1;
        % Prediction-only: st.frame_est_pos(q_i, :) stays at prior_t(q_i, :)
    end
end

% Record policy-safe summary in recent history (ZERO truth!)
rx_snr2 = nan; rx_m2 = nan; edge2 = false;
if ~isempty(st.frame_coarse)
    rx_snr2 = st.frame_coarse.rx_coarse_snr_db(2);
    rx_m2 = st.frame_coarse.rx_thresh_margin_t2_db;
    edge2 = st.frame_coarse.stage_b_peak_at_fov_edge;
end
hist_item = struct( ...
    'frame_idx', fidx, ...
    'locked_t1', logical(st.frame_locked(1)), ...
    'locked_t2', logical(st.frame_locked(2)), ...
    'est_mode_t2', st.frame_est_mode{2}, ...
    'recovery_action', st.frame_recovery_action, ...
    'rx_snr_t2_db', round_safe(rx_snr2, 2), ...
    'rx_margin_t2_db', round_safe(rx_m2, 2), ...
    'peak_at_edge', logical(edge2), ...
    'innov_t2_m', round_safe(innov(2), 2), ...
    'consec_miss_t2', st.kf{2}.consec_miss, ...
    'vel_est_t2', round(st.kf{2}.x(3:4).', 2), ...
    'pos_est_t2', round(st.kf{2}.x(1:2).', 2), ...
    'uav_pos', round(st.uav_pos(:).', 2), ...
    'emitted_symbols', st.frame_emitted_symbols, ...
    'remaining_symbols', st.ledger.remaining_symbols, ...
    'remaining_reloc_energy_kj', round(st.ledger.remaining_reloc_energy_kj, 4));
st.public_history{end + 1} = hist_item;

% Record post-hoc audit row (includes true errors even on missed frames!)
err_vec = vecnorm(st.frame_est_pos - sc_t.targets, 2, 2);
prior_err_vec = vecnorm(sc_t.prior - sc_t.targets, 2, 2);
arow = struct( ...
    'frame_idx', fidx, ...
    'fault_tag', st.traj.fault_tags{fidx}, ...
    'rcs_t1_true', rcs_t_vec(1), ...
    'rcs_t2_true', rcs_t_vec(2), ...
    'locked_t1', logical(st.frame_locked(1)), ...
    'locked_t2', logical(st.frame_locked(2)), ...
    'est_mode_t1', st.frame_est_mode{1}, ...
    'est_mode_t2', st.frame_est_mode{2}, ...
    'recovery_action', st.frame_recovery_action, ...
    'active_gamma_db', st.frame_active_gamma_db, ...
    't1_err_m', err_vec(1), ...
    't2_err_m', err_vec(2), ...
    't2_prior_err_m', prior_err_vec(2), ...
    't2_consec_miss', st.kf{2}.consec_miss, ...
    'min_sinr_db', st.frame_min_sinr_db, ...
    'max_pow_frac', st.frame_max_pow_frac, ...
    'd_br_m', st.frame_d_br_m, ...
    'emitted_symbols', st.frame_emitted_symbols, ...
    'remaining_symbols', st.ledger.remaining_symbols, ...
    'remaining_reloc_energy_kj', st.ledger.remaining_reloc_energy_kj, ...
    'uav_pos', st.uav_pos(:).');
st.audit_frames{end + 1} = arow;

% STRICTLY CLEAR frame-local spectrum cache so cross-frame merge is IMPOSSIBLE!
st.frame_prev_5x5_spec = [];
st.frame_prev_5x5_meta = [];
st.frame_open = false;

resp = struct('committed', true, 'frame_idx', fidx, 'frame_summary', hist_item, 'budget_ledger', st.ledger);
end

function aud = finalize_audit(st)
n = numel(st.audit_frames);
locked2 = false(n, 1);
err1 = zeros(n, 1);
err2 = zeros(n, 1);
prior_err2 = zeros(n, 1);
min_sinr_all = zeros(n, 1);
max_pow_all = zeros(n, 1);
d_br_all = zeros(n, 1);
for i = 1:n
    r = st.audit_frames{i};
    locked2(i) = r.locked_t2;
    err1(i) = r.t1_err_m;
    err2(i) = r.t2_err_m;
    prior_err2(i) = r.t2_prior_err_m;
    min_sinr_all(i) = r.min_sinr_db;
    max_pow_all(i) = r.max_pow_frac;
    d_br_all(i) = r.d_br_m;
end

% Compute max consecutive T2 misses and primary Gate 2 indicator (consec_miss >= 2)
max_cm = 0; cur_cm = 0;
for i = 1:n
    if ~locked2(i)
        cur_cm = cur_cm + 1;
        if cur_cm > max_cm, max_cm = cur_cm; end
    else
        cur_cm = 0;
    end
end

aud = struct();
aud.episode_id = st.episode_id;
aud.trial = st.traj.trial;
aud.scenario_type = st.traj.scenario_type;
aud.num_frames = n;
aud.t2_locked_frames = sum(locked2);
aud.t2_lock_rate = mean(double(locked2));
aud.t2_max_consec_miss = max_cm;
aud.t2_has_consec_miss2 = logical(max_cm >= 2);
aud.t2_all_frame_rmse_m = sqrt(mean(err2.^2));
aud.t1_all_frame_rmse_m = sqrt(mean(err1.^2));
aud.t2_final_err_m = err2(end);
aud.t2_max_prior_err_m = max(prior_err2);
aud.used_symbols = st.ledger.used_symbols;
aud.remaining_symbols = st.ledger.remaining_symbols;
aud.used_reloc_energy_kj = st.ledger.used_reloc_energy_kj;
aud.used_reloc_dist_m = st.ledger.used_reloc_dist_m;
aud.reloc_commands = st.ledger.reloc_commands;
aud.min_sinr_db_episode = min(min_sinr_all);
aud.max_pow_frac_episode = max(max_pow_all);
aud.min_dbr_m_episode = min(d_br_all);
aud.total_opt_seconds = st.ledger.total_opt_seconds;
aud.total_rx_seconds = st.ledger.total_rx_seconds;
aud.total_air_ms = st.ledger.total_air_ms;
aud.frame_audit_rows = st.audit_frames;
end

function st = apply_stage_b_recovery_result(st, co2, ev_use, rcs_t_vec, fidx)
if co2.locked(2)
    st.frame_locked(2) = true;
    st.frame_capture_source{2} = 'stage_b_rr';
    st.frame_est_pos(2, :) = co2.coarse_pos(2, :);
    st.frame_est_mode{2} = 'coarse_only';
    % Build combined coarse_out preserving T1 lock from Stage A if any
    co_comb = co2;
    if ~isempty(st.frame_coarse)
        co_comb.locked(1) = st.frame_coarse.locked(1);
        co_comb.capture_source{1} = st.frame_coarse.capture_source{1};
        co_comb.coarse_pos(1, :) = st.frame_coarse.coarse_pos(1, :);
        co_comb.los_est_params = st.frame_coarse.los_est_params;
    end
    st.frame_coarse = co_comb;
    % Run Fine ONLY if remaining_symbols >= 256; else keep coarse_only so KF uses R_coarse!
    if st.ledger.remaining_symbols >= st.acfg.symbols_fine
        [seed_f, st] = next_tx_seed(st, fidx);
        fo = ar_rx_observable('fine_observable', st.uav_pos, st.frame_scene, co_comb, ev_use, ...
            rcs_t_vec, st.rcs_design, seed_f, st.acfg, struct('use_ris', true, 'run_recenter', true));
        st = deduct_symbols(st, fo.emitted_fine_symbols, fo.rx_seconds);
        st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + fo.recenter_opt_seconds;
        st.frame_fine = fo;
        for q_i = 1:st.cfg.Q
            if fo.fine_ran(q_i)
                st.frame_fine_ran(q_i) = true;
                st.frame_est_pos(q_i, :) = fo.fine_pos(q_i, :);
                st.frame_est_mode{q_i} = 'fine';
            end
        end
    end
end
end

function [seed_out, st] = next_tx_seed(st, frame_idx)
st.frame_tx_idx = st.frame_tx_idx + 1;
% Deterministic paired seed keyed by (trajectory seed, frame_idx, within-frame emission index)
seed_out = st.traj.seed + 50000 + 1000 * frame_idx + 17 * st.frame_tx_idx;
end

function st = deduct_symbols(st, n_sym, rx_sec)
n_sym = double(n_sym);
st.ledger.used_symbols = st.ledger.used_symbols + n_sym;
st.ledger.remaining_symbols = max(0, st.ledger.max_symbols - st.ledger.used_symbols);
st.ledger.tx_emissions = st.ledger.tx_emissions + double(n_sym > 0);
st.ledger.total_rx_seconds = st.ledger.total_rx_seconds + double(rx_sec);
st.ledger.total_air_ms = st.ledger.total_air_ms + n_sym * st.cfg.Ts * 1000.0;
st.frame_emitted_symbols = st.frame_emitted_symbols + n_sym;
end

function resp = build_public_frame_payload(st, fp2d, needs_intervention, step_flight_m, step_energy_kj)
% Strictly policy-safe observable telemetry (ZERO truth fields!)
k_hist = min(3, numel(st.public_history));
recent = {};
if k_hist > 0
    recent = st.public_history(end - k_hist + 1 : end);
end
dm = st.frame_design_metrics;
tel = struct( ...
    'comm_feasible', logical(dm.comm_feasible), ...
    'min_sinr_db', round_safe(dm.min_sinr_db, 2), ...
    'max_pow_frac', round_safe(dm.max_pow_frac, 4), ...
    'd_br_m', round_safe(dm.d_br_m, 2), ...
    'pred_c2_snr_t2_db', round_safe(dm.pred_c2_snr_t2_db, 2), ...
    'corner_div_5pt', round_safe(dm.corner_div_5pt, 2), ...
    'stage_b_ran', logical(~isempty(st.frame_coarse) && st.frame_coarse.stage_b_ran), ...
    'locked_t1', logical(st.frame_locked(1)), ...
    'locked_t2', logical(st.frame_locked(2)), ...
    'est_mode_t2', st.frame_est_mode{2}, ...
    'step_flight_m', round(step_flight_m, 2), ...
    'step_energy_kj', round(step_energy_kj, 4));
tracker = struct( ...
    't2_pred_pos_xy', round(st.kf{2}.x(1:2).', 2), ...
    't2_pred_vel_xy', round(st.kf{2}.x(3:4).', 2), ...
    't2_pred_pos_std_m', round(st.frame_pred_std_t2_m, 2), ...
    't2_prev_consec_miss', st.kf{2}.consec_miss, ...
    't2_last_innov_m', round(st.kf{2}.last_innov_m, 2));
frame_state = struct( ...
    'frame_idx', st.current_frame, ...
    'num_frames', st.num_frames, ...
    'remaining_frames', st.num_frames - st.current_frame, ...
    'stage_b_ran', tel.stage_b_ran, ...
    'locked_t2', tel.locked_t2, ...
    'needs_intervention', logical(needs_intervention));
resp = struct( ...
    'frame_state', frame_state, ...
    'telemetry', tel, ...
    'fingerprint_2d', fp2d, ...
    'tracker_summary', tracker, ...
    'recent_history', {recent}, ...
    'budget_ledger', st.ledger);
end

function tel = build_tool_telemetry(st, co2)
tel = struct( ...
    'min_sinr_db', round_safe(st.frame_min_sinr_db, 2), ...
    'max_pow_frac', round_safe(st.frame_max_pow_frac, 4), ...
    'd_br_m', round_safe(st.frame_d_br_m, 2), ...
    'rx_coarse_snr_t2_db', round_safe(co2.rx_coarse_snr_db(2), 2), ...
    'rx_thresh_margin_t2_db', round_safe(co2.rx_thresh_margin_t2_db, 2), ...
    'stage_b_peak_at_fov_edge', logical(co2.stage_b_peak_at_fov_edge), ...
    'stage_b_p2s_ratio_db', round_safe(co2.stage_b_p2s_ratio_db, 2));
end

function resp = make_reject(code, msg, st)
resp = struct('accepted', false, 'reject_code', code, 'error', msg, 'budget_ledger', st.ledger);
end

function v = round_safe(x, n)
if isfinite(x), v = round(x, n); else, v = nan; end
end

function opt = solve_init_site_cached(sc1, rcs_design, uav_init_pos, cfg)
persistent init_cache
if isempty(init_cache), init_cache = containers.Map('KeyType', 'char', 'ValueType', 'any'); end
key = sprintf('init_%.3f_%.3f_%.3f_%.3f_%.3f_%.3f_%.2f', ...
    sc1.prior(1,1), sc1.prior(1,2), sc1.prior(2,1), sc1.prior(2,2), ...
    sc1.users(1,2), sc1.users(2,2), cfg.comm_sinr_db(1));
if isKey(init_cache, key)
    opt = init_cache(key);
    opt.opt_seconds = 0.0;
else
    opt = nc_optimizer('solve_method', 'Proposed_Joint_CRB', sc1, rcs_design, ...
        struct('q_ris', uav_init_pos, 'q_noris', uav_init_pos), cfg);
    if init_cache.Count > 128, remove(init_cache, keys(init_cache)); end
    init_cache(key) = opt;
end
end

function [ev, dt_opt] = solve_hover_design_cached(q, prior_t, users, rcs_design, cfg)
% Cache key EXPLICITLY includes q AND current predicted prior_t AND users AND gamma!
% Never lets a new frame prior hit a stale design!
persistent hover_cache
if isempty(hover_cache), hover_cache = containers.Map('KeyType', 'char', 'ValueType', 'any'); end
key = sprintf('hov_%.2f_%.2f_%.2f_p_%.2f_%.2f_%.2f_%.2f_u_%.2f_%.2f_g_%.2f', ...
    q(1), q(2), q(3), prior_t(1,1), prior_t(1,2), prior_t(2,1), prior_t(2,2), ...
    users(1,2), users(2,2), cfg.comm_sinr_db(1));
if isKey(hover_cache, key)
    ev = hover_cache(key);
    dt_opt = 0.0;
    return;
end
t0 = tic;
ev = nc_optimizer('eval_point', q(:), prior_t, users, rcs_design, true, 'proposed', cfg);
if ev.feasible
    cfg_q = cfg;
    cfg_q.ris_grad_iters = 4;
    op = nc_optimizer('solve_method', 'FixedOpt_RIS', ...
        struct('prior', prior_t, 'users', users, 'seed', 1), ...
        rcs_design, struct('q_ris', q(:)), cfg_q);
    if op.eval.feasible
        ev = op.eval;
    end
end
dt_opt = toc(t0);
if hover_cache.Count > 512, remove(hover_cache, keys(hover_cache)); end
hover_cache(key) = ev;
end
