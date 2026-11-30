function out = ar_tool_bridge(action, varargin)
% AR_TOOL_BRIDGE  Persistent TCP JSON-line worker and deterministic tool dispatcher
% for Physics-Guardrailed Agentic AI-RAN (Proposal v1.1).
%
% Usage:
%   ar_tool_bridge('serve_tcp', port)         % Persistent worker connecting to Python server
%   state = ar_tool_bridge('init_episode', params_struct)
%   [resp, state] = ar_tool_bridge('call_tool', state, tool_name, args_struct)
switch action
    case 'serve_tcp'
        serve_tcp(varargin{1});
        out = [];
    case 'init_episode'
        out = init_episode(varargin{1});
    case 'call_tool'
        [resp, state] = call_tool(varargin{1}, varargin{2}, varargin{3});
        out = struct('response', resp, 'state', state);
    otherwise
        error('ar_tool_bridge: unknown action %s', action);
end
end

function serve_tcp(port)
% Connects to local Python TCP server on 127.0.0.1:port and serves newline-delimited JSON RPC.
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
                resp = struct('ok', true, 'pong', true, 'matlab_version', version, ...
                              'bridge_ms', toc(t0) * 1000);
            case 'quit'
                writeline(client, jsonencode(struct('ok', true, 'bye', true)));
                break;
            case 'init_episode'
                ep_state = init_episode(req.params, acfg);
                resp = struct('ok', true, 'episode_id', ep_state.episode_id, ...
                              'budget_ledger', ep_state.ledger, ...
                              'public_mission', ep_state.public_mission);
            case 'update_mission_policy'
                if ep_state.ledger.tx_emissions > 0
                    resp = struct('ok', false, 'error', 'Cannot update mission policy after RF emission.');
                else
                    ep_state = update_mission_policy(ep_state, req.params);
                    resp = struct('ok', true, 'budget_ledger', ep_state.ledger, ...
                                  'public_mission', ep_state.public_mission);
                end
            case 'call_tool'
                args = struct();
                if isfield(req, 'args') && isstruct(req.args)
                    args = req.args;
                end
                [tool_resp, ep_state] = call_tool(ep_state, req.tool_name, args);
                resp = struct('ok', true, 'tool_response', tool_resp);
            case 'finalize_audit'
                resp = struct('ok', true, 'audit_summary', finalize_audit(ep_state));
            case 'calibrate_noise'
                n_tr = acfg.cal_mc_trials;
                if isfield(req, 'n_trials'), n_tr = double(req.n_trials); end
                cal = ar_rx_observable('calibrate_noise_thresholds', acfg, n_tr);
                resp = struct('ok', true, 'noise_calibration', cal);
            case 'run_isolated_b0_b1'
                cfg_b0 = acfg.base_cfg;
                if isfield(req, 'base_seed'), cfg_b0.seed = double(req.base_seed); end
                tr_i = double(req.trial);
                rcs_i = double(req.rcs_m2);
                sc = nc_geometry('scene', cfg_b0, tr_i);
                op = solve_method_cached('Proposed_Joint_CRB', sc, rcs_i, acfg.uav_init_pos, cfg_b0);
                if ~op.eval.feasible
                    e_p = vecnorm(sc.prior - sc.targets, 2, 2);
                    rmse_p = sqrt(mean(e_p.^2));
                    iso_res = struct('trial', tr_i, 'feasible', false, ...
                        'b0_success_1m', false, 'b0_rmse_m', rmse_p, 'b0_err_t1_m', e_p(1), 'b0_err_t2_m', e_p(2), ...
                        'b1_same_thresh_success_1m', false, 'b1_same_thresh_rmse_m', rmse_p, ...
                        'b1_cal_thresh_success_1m', false, 'b1_cal_thresh_rmse_m', rmse_p, ...
                        'route_diff', false, 't2_nlos_true', logical(nc_geometry('blocked', acfg.uav_init_pos, sc.targets(2,:).', cfg_b0.buildings)));
                else
                    % 1) Frozen legacy B0
                    [cp0, ci0] = nc_coarse_capture(op.eval.q, sc, op.eval.d_coarse, op.eval.d_coarse_ris, rcs_i, sc.seed + 101, cfg_b0, true);
                    evf0 = op.eval;
                    if ci0.locked(2) && ~ci0.los_vis(2)
                        et = nc_optimizer('eval_point', op.eval.q, cp0, sc.users, rcs_i, true, 'proposed', cfg_b0);
                        if et.feasible
                            evf0 = et; cfg_q = cfg_b0; cfg_q.ris_grad_iters = 4;
                            eto = nc_optimizer('solve_method', 'FixedOpt_RIS', struct('prior', cp0, 'users', sc.users, 'seed', sc.seed), rcs_i, struct('q_ris', op.eval.q), cfg_q);
                            if eto.eval.feasible, evf0 = eto.eval; end
                        end
                    end
                    [fp0, ~] = nc_fine_stage(op.eval.q, sc, cp0, ci0, evf0, rcs_i, sc.seed + 202, cfg_b0, true);
                    e0 = vecnorm(fp0 - sc.targets, 2, 2);
                    s0 = all(ci0.locked) && all(e0 <= cfg_b0.abs_error_limit_m);

                    % 2) Purely-observable B1 at SAME legacy threshold (isolates routing interface ONLY!)
                    acfg_same = acfg; acfg_same.base_cfg = cfg_b0;
                    co1 = ar_rx_observable('coarse_observable', op.eval.q, sc, op.eval, rcs_i, sc.seed + 101, acfg_same, ...
                        struct('mode', 'full', 'codebook', '5x5', 'use_ris', true, 'enable_nc_merge', false));
                    fo1 = ar_rx_observable('fine_observable', op.eval.q, sc, co1, op.eval, rcs_i, rcs_i, sc.seed + 202, acfg_same, struct('use_ris', true));
                    e1 = fo1.audit_only.fine_err_m;
                    s1 = all(co1.locked) && all(e1 <= cfg_b0.abs_error_limit_m);

                    % 3) Purely-observable B1 at CALIBRATED Stage-B threshold
                    acfg_cal = acfg_same;
                    if isfield(req, 'thresh_5x5_linear'), acfg_cal.thresh_stage_b_5x5_linear = double(req.thresh_5x5_linear); end
                    co2 = ar_rx_observable('coarse_observable', op.eval.q, sc, op.eval, rcs_i, sc.seed + 101, acfg_cal, ...
                        struct('mode', 'full', 'codebook', '5x5', 'use_ris', true, 'enable_nc_merge', false));
                    fo2 = ar_rx_observable('fine_observable', op.eval.q, sc, co2, op.eval, rcs_i, rcs_i, sc.seed + 202, acfg_cal, struct('use_ris', true));
                    e2 = fo2.audit_only.fine_err_m;
                    s2 = all(co2.locked) && all(e2 <= cfg_b0.abs_error_limit_m);

                    iso_res = struct('trial', tr_i, 'feasible', true, ...
                        'b0_success_1m', logical(s0), 'b0_rmse_m', sqrt(mean(e0.^2)), 'b0_err_t1_m', e0(1), 'b0_err_t2_m', e0(2), ...
                        'b1_same_thresh_success_1m', logical(s1), 'b1_same_thresh_rmse_m', sqrt(mean(e1.^2)), ...
                        'b1_cal_thresh_success_1m', logical(s2), 'b1_cal_thresh_rmse_m', sqrt(mean(e2.^2)), ...
                        'route_diff', logical((ci0.locked(2) && ~ci0.los_vis(2)) ~= strcmp(co1.capture_source{2}, 'stage_b_rr')), ...
                        't2_nlos_true', logical(nc_geometry('blocked', op.eval.q, sc.targets(2,:).', cfg_b0.buildings)));
                end
                resp = struct('ok', true, 'iso_result', iso_res);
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
cfg = acfg.base_cfg;
if isfield(params, 'gamma_u_db')
    cfg.comm_sinr_db = [double(params.gamma_u_db), double(params.gamma_u_db)];
    cfg.comm_gamma = 10.^(cfg.comm_sinr_db / 10);
end
if isfield(params, 'thresh_5x5_linear') && isfinite(params.thresh_5x5_linear)
    acfg.thresh_stage_b_5x5_linear = double(params.thresh_5x5_linear);
end
if isfield(params, 'thresh_7x7_linear') && isfinite(params.thresh_7x7_linear)
    acfg.thresh_stage_b_7x7_linear = double(params.thresh_7x7_linear);
end
if isfield(params, 'thresh_5x5_nc2_linear') && isfinite(params.thresh_5x5_nc2_linear)
    acfg.thresh_stage_b_5x5_nc2_linear = double(params.thresh_5x5_nc2_linear);
end
acfg.base_cfg = cfg;

trial = double(params.trial);
rcs_true = double(params.rcs_true);
sigma_prior_true = double(params.sigma_prior_true);
rcs_design = acfg.rcs_design_nominal;
if isfield(params, 'rcs_design'), rcs_design = double(params.rcs_design); end

% Build environment scene with controlled sigma_prior_true (fresh independent seed space!)
cfg_scene = cfg;
if isfield(params, 'base_seed')
    cfg_scene.seed = double(params.base_seed);
else
    cfg_scene.seed = acfg.seed_track_a;
end
scene = ar_rx_observable('scene_with_prior_sigma', cfg_scene, trial, sigma_prior_true);

max_symbols = acfg.max_symbols_default;
if isfield(params, 'max_symbols'), max_symbols = double(params.max_symbols); end
max_reloc_kj = acfg.max_reloc_energy_kj_default;
if isfield(params, 'max_reloc_energy_kj'), max_reloc_kj = double(params.max_reloc_energy_kj); end

soft_env = struct('min_sinr_db', cfg.comm_sinr_db(1), 'max_reloc_energy_kj', max_reloc_kj, 'allow_relax', false);
if isfield(params, 'soft_envelope') && isstruct(params.soft_envelope)
    if isfield(params.soft_envelope, 'min_sinr_db'), soft_env.min_sinr_db = double(params.soft_envelope.min_sinr_db); end
    if isfield(params.soft_envelope, 'max_reloc_energy_kj'), soft_env.max_reloc_energy_kj = double(params.soft_envelope.max_reloc_energy_kj); end
    if isfield(params.soft_envelope, 'allow_relax'), soft_env.allow_relax = logical(params.soft_envelope.allow_relax); end
end

st = struct();
st.episode_id = sprintf('tr%03d_rcs%g_sig%g_g%g', trial, rcs_true, sigma_prior_true, cfg.comm_sinr_db(1));
st.acfg = acfg;
st.cfg = cfg;
st.scene = scene; % Contains truth internally ONLY for echo synthesis & post-hoc audit!
st.rcs_true = rcs_true;
st.rcs_design = rcs_design;
st.sigma_prior_true = sigma_prior_true;
st.orig_gamma_db = cfg.comm_sinr_db(1);
st.active_gamma_db = cfg.comm_sinr_db(1);
st.soft_envelope = soft_env;

% Pre-assigned independent noise streams per emission index (zero noise reuse!)
st.tx_stream_idx = 0;
st.base_tx_seed = scene.seed + 10000;

% UAV position & active design state
st.uav_pos = acfg.uav_init_pos;
st.has_deployed = false;
st.current_eval = [];
st.last_coarse = [];
st.last_fine = [];
st.best_pos = scene.prior;
st.best_locked = [false; false];
st.best_capture_source = {'none'; 'none'};
st.prev_5x5_snr_map = [];
st.stage_b_ever_failed = false;
st.closed = false;

% Resource & timing ledger
st.ledger = struct( ...
    'max_symbols', max_symbols, ...
    'used_symbols', 0, ...
    'remaining_symbols', max_symbols, ...
    'used_cpis_equiv', 0.0, ...
    'tx_emissions', 0, ...
    'max_reloc_energy_kj', max_reloc_kj, ...
    'used_reloc_energy_kj', 0.0, ...
    'used_reloc_dist_m', 0.0, ...
    'remaining_reloc_energy_kj', max_reloc_kj, ...
    'total_opt_seconds', 0.0, ...
    'total_rx_seconds', 0.0, ...
    'total_air_ms', 0.0, ...
    'total_flight_seconds', 0.0);

st.public_mission = struct( ...
    'gamma_u_db', st.orig_gamma_db, ...
    'rcs_design_nominal', st.rcs_design, ...
    'sigma_prior_design', acfg.sigma_prior_design, ...
    'max_symbols', max_symbols, ...
    'max_reloc_energy_kj', max_reloc_kj, ...
    'soft_envelope', soft_env, ...
    'uav_init_pos', st.uav_pos(:).', ...
    'prior_targets', scene.prior);

st.action_history = {};
end

function st = update_mission_policy(st, p)
% Synchronizes authenticated operator-clarified SLA & soft envelope BEFORE any RF emission.
if isfield(p, 'gamma_u_db')
    g = double(p.gamma_u_db);
    st.orig_gamma_db = g;
    st.active_gamma_db = g;
    st.cfg.comm_sinr_db = [g, g];
    st.cfg.comm_gamma = 10.^(st.cfg.comm_sinr_db / 10);
    st.public_mission.gamma_u_db = g;
end
if isfield(p, 'max_symbols')
    ms = double(p.max_symbols);
    st.ledger.max_symbols = ms;
    st.ledger.remaining_symbols = max(0, ms - st.ledger.used_symbols);
    st.public_mission.max_symbols = ms;
end
if isfield(p, 'max_reloc_energy_kj')
    me = double(p.max_reloc_energy_kj);
    st.ledger.max_reloc_energy_kj = me;
    st.ledger.remaining_reloc_energy_kj = max(0, me - st.ledger.used_reloc_energy_kj);
    st.public_mission.max_reloc_energy_kj = me;
end
if isfield(p, 'soft_envelope') && isstruct(p.soft_envelope)
    if isfield(p.soft_envelope, 'min_sinr_db'), st.soft_envelope.min_sinr_db = double(p.soft_envelope.min_sinr_db); end
    if isfield(p.soft_envelope, 'max_reloc_energy_kj'), st.soft_envelope.max_reloc_energy_kj = double(p.soft_envelope.max_reloc_energy_kj); end
    if isfield(p.soft_envelope, 'allow_relax'), st.soft_envelope.allow_relax = logical(p.soft_envelope.allow_relax); end
    st.public_mission.soft_envelope = st.soft_envelope;
end
end

function [resp, st] = call_tool(st, tool_name, args)
if st.closed && ~strcmp(tool_name, 'early_stop')
    resp = make_reject('episode_closed', 'Episode already closed.', st);
    return;
end

switch tool_name
    case 'early_stop'
        st.closed = true;
        resp = struct('accepted', true, 'tool', 'early_stop', 'status', 'stopped', ...
                      'budget_ledger', st.ledger);

    case 'inspect_design_feasibility'
        % T1: Pure compute (0 symbols, 0 relocation)
        cfg_t = st.cfg;
        if isfield(args, 'gamma_u_db')
            g_req = double(args.gamma_u_db);
            if g_req < st.soft_envelope.min_sinr_db - 1e-6 || g_req > 20.0
                resp = make_reject('unauthorized_sinr', sprintf('gamma_u_db=%.2f outside authorized [%.2f, 20.0]', g_req, st.soft_envelope.min_sinr_db), st);
                return;
            end
            cfg_t.comm_sinr_db = [g_req, g_req];
            cfg_t.comm_gamma = 10.^(cfg_t.comm_sinr_db / 10);
        end
        use_ris = true;
        if isfield(args, 'use_ris'), use_ris = logical(args.use_ris); end
        if isfield(args, 'q') && numel(args.q) == 3
            q_cand = double(args.q(:));
            if ~nc_geometry('feasible_pos', q_cand, cfg_t)
                resp = make_reject('infeasible_pos', 'Candidate position violates street canyon or far-field (>=14m) constraint.', st);
                return;
            end
            t0 = tic;
            ev = nc_optimizer('eval_point', q_cand, st.scene.prior, st.scene.users, st.rcs_design, use_ris, 'proposed', cfg_t);
            dt = toc(t0);
        else
            mname = 'Proposed_Joint_CRB';
            if ~use_ris, mname = 'OnlineUAV_NoRIS'; end
            opt = nc_optimizer('solve_method', mname, st.scene, st.rcs_design, struct('q_noris', st.uav_pos, 'q_ris', st.uav_pos), cfg_t);
            ev = opt.eval; dt = opt.opt_seconds;
        end
        st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + dt;
        dm = ar_rx_observable('design_metrics', ev.q, st.scene.prior, st.scene.users, ev, cfg_t);
        tel = empty_policy_telemetry(st.acfg);
        tel = merge_design_fields(tel, dm, ev.q, dt);
        resp = struct('accepted', true, 'tool', 'inspect_design_feasibility', ...
                      'telemetry', sanitize_telemetry(tel, st.acfg), 'budget_ledger', st.ledger);

    case 'run_baseline_txrx'
        % T2: Initial UAV placement + 5x5 observable coarse + fine
        req_coarse = st.acfg.symbols_stage_a + st.acfg.symbols_stage_b; % 256 max coarse
        if st.ledger.remaining_symbols < st.acfg.symbols_stage_a
            resp = make_reject('insufficient_symbol_budget', 'Remaining symbols < 81 for baseline capture.', st);
            return;
        end
        cfg_t = st.cfg;
        if isfield(args, 'gamma_u_db')
            g_req = double(args.gamma_u_db);
            if g_req < st.soft_envelope.min_sinr_db - 1e-6 || g_req > 20.0
                resp = make_reject('unauthorized_sinr', 'Requested gamma_u_db violates authorized soft envelope.', st);
                return;
            end
            cfg_t.comm_sinr_db = [g_req, g_req];
            cfg_t.comm_gamma = 10.^(cfg_t.comm_sinr_db / 10);
            st.active_gamma_db = g_req;
            st.cfg = cfg_t;
        end
        use_ris = true;
        if isfield(args, 'use_ris'), use_ris = logical(args.use_ris); end
        mname = 'Proposed_Joint_CRB';
        if ~use_ris, mname = 'OnlineUAV_NoRIS'; end

        opt = solve_method_cached(mname, st.scene, st.rcs_design, st.uav_pos, cfg_t);
        ev = opt.eval;
        st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + opt.opt_seconds;

        if ~ev.feasible
            dm = ar_rx_observable('design_metrics', st.uav_pos, st.scene.prior, st.scene.users, ev, cfg_t);
            tel = empty_policy_telemetry(st.acfg);
            tel = merge_design_fields(tel, dm, st.uav_pos, opt.opt_seconds);
            resp = struct('accepted', true, 'tool', 'run_baseline_txrx', 'design_feasible', false, ...
                          'telemetry', sanitize_telemetry(tel, st.acfg), 'budget_ledger', st.ledger);
            return;
        end

        % Check corridor relocation energy budget
        [d_fly, e_fly_kj, t_fly_s] = compute_reloc_cost(st.uav_pos, ev.q, st.acfg);
        if e_fly_kj > st.ledger.remaining_reloc_energy_kj + 1e-9
            resp = make_reject('insufficient_reloc_energy', sprintf('Relocation needs %.3f kJ > remaining %.3f kJ', e_fly_kj, st.ledger.remaining_reloc_energy_kj), st);
            return;
        end
        % Enforce hard physical invariants BEFORE emission!
        assert(ev.max_pow_frac <= 1.0 + 1e-5 && ev.min_sinr_db >= cfg_t.comm_sinr_db(1) - 1e-4);
        assert(norm(ev.q - cfg_t.ris_pos) >= cfg_t.far_field_min_m - 1e-6);

        % Commit flight & emit coarse + conditional fine on independent noise stream
        st.uav_pos = ev.q;
        st.has_deployed = true;
        st.current_eval = ev;
        st = charge_reloc(st, d_fly, e_fly_kj, t_fly_s);

        [st, tx_seed_c] = next_noise_seed(st);
        c_opts = struct('mode', 'full', 'codebook', '5x5', 'use_ris', use_ris, 'enable_nc_merge', false);
        c_out = ar_rx_observable('coarse_observable', ev.q, st.scene, ev, st.rcs_true, tx_seed_c, st.acfg, c_opts);
        st = charge_symbols(st, c_out.emitted_coarse_symbols, c_out.rx_seconds);
        st.last_coarse = c_out;
        if c_out.stage_b_ran && ~isempty(c_out.stage_b_snr_map)
            st.prev_5x5_snr_map = c_out.stage_b_snr_map;
            if ~c_out.locked(2), st.stage_b_ever_failed = true; end
        end

        % Fine stage ONLY if locked AND remaining symbol budget >= 256!
        f_out = [];
        if any(c_out.locked) && st.ledger.remaining_symbols >= st.acfg.symbols_fine
            [st, tx_seed_f] = next_noise_seed(st);
            f_out = ar_rx_observable('fine_observable', ev.q, st.scene, c_out, ev, st.rcs_true, st.rcs_design, tx_seed_f, st.acfg, struct('use_ris', use_ris));
            st = charge_symbols(st, f_out.emitted_fine_symbols, f_out.rx_seconds);
            st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + f_out.recenter_opt_seconds;
            st.last_fine = f_out;
        end
        st = update_best_estimate(st, c_out, f_out);
        tel = build_full_telemetry(st, ev, c_out, f_out, opt.opt_seconds, d_fly, e_fly_kj);
        resp = struct('accepted', true, 'tool', 'run_baseline_txrx', 'design_feasible', true, ...
                      'telemetry', sanitize_telemetry(tel, st.acfg), 'budget_ledger', st.ledger);

    case {'scan_widen_7x7', 'retest_5x5_indep'}
        % T3 (7x7 integer 175-sym widen) and T4 (5x5 independent retest / optional calibrated merge)
        % Implements Reviewer Implementation Note #1:
        %   - If remaining_symbols < 175 -> REJECT / STOP immediately (0 symbols emitted!)
        %   - If remaining_symbols >= 175 -> run Stage-B only (175 sym)
        %   - After Stage-B, run fine stage ONLY if newly locked AND remaining_symbols >= 256!
        if ~st.has_deployed || isempty(st.current_eval)
            resp = make_reject('not_deployed', 'Must run_baseline_txrx before recovery actions.', st);
            return;
        end
        if st.ledger.remaining_symbols < st.acfg.symbols_stage_b
            resp = make_reject('insufficient_symbol_budget', sprintf('Remaining symbols (%d) < 175 required for Stage-B recovery.', st.ledger.remaining_symbols), st);
            return;
        end

        is_widen = strcmp(tool_name, 'scan_widen_7x7');
        cb_name = '5x5';
        if is_widen, cb_name = '7x7'; end
        enable_nc = false;
        if ~is_widen && isfield(args, 'enable_nc_merge') && logical(args.enable_nc_merge)
            % Only merge if prior 5x5 map exists; otherwise fallback to standalone independent retest!
            enable_nc = ~isempty(st.prev_5x5_snr_map);
        end

        [st, tx_seed_c] = next_noise_seed(st);
        prior_los = struct('valid', false);
        if ~isempty(st.last_coarse) && isfield(st.last_coarse, 'los_est_params')
            prior_los = st.last_coarse.los_est_params;
        end
        c_opts = struct('mode', 'stage_b_only', 'codebook', cb_name, 'use_ris', true, ...
                        'prior_los_est', prior_los, 'prior_stage_b_spec', st.prev_5x5_snr_map, ...
                        'enable_nc_merge', enable_nc);
        c_out = ar_rx_observable('coarse_observable', st.uav_pos, st.scene, st.current_eval, st.rcs_true, tx_seed_c, st.acfg, c_opts);
        % Carry over Target 1 Stage-A lock & estimate if already locked
        if st.best_locked(1)
            c_out.locked(1) = true;
            c_out.capture_status{1} = 'locked';
            c_out.capture_source{1} = st.best_capture_source{1};
            c_out.coarse_pos(1, :) = st.best_pos(1, :);
        end
        st = charge_symbols(st, c_out.emitted_coarse_symbols, c_out.rx_seconds);
        st.last_coarse = c_out;
        if ~is_widen && ~isempty(c_out.stage_b_snr_map)
            st.prev_5x5_snr_map = c_out.stage_b_snr_map;
        end
        if ~c_out.locked(2), st.stage_b_ever_failed = true; end

        % Reviewer Note #1: Check remaining budget >= 256 before running fine estimation!
        f_out = [];
        fine_skipped_budget = false;
        if c_out.locked(2)
            if st.ledger.remaining_symbols >= st.acfg.symbols_fine
                [st, tx_seed_f] = next_noise_seed(st);
                f_out = ar_rx_observable('fine_observable', st.uav_pos, st.scene, c_out, st.current_eval, ...
                    st.rcs_true, st.rcs_design, tx_seed_f, st.acfg, struct('use_ris', true));
                st = charge_symbols(st, f_out.emitted_fine_symbols, f_out.rx_seconds);
                st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + f_out.recenter_opt_seconds;
                st.last_fine = f_out;
            else
                fine_skipped_budget = true;
            end
        end
        st = update_best_estimate(st, c_out, f_out);
        tel = build_full_telemetry(st, st.current_eval, c_out, f_out, 0.0, 0.0, 0.0);
        resp = struct('accepted', true, 'tool', tool_name, 'fine_skipped_budget', fine_skipped_budget, ...
                      'nc_merge_used', enable_nc, ...
                      'telemetry', sanitize_telemetry(tel, st.acfg), 'budget_ledger', st.ledger);

    case 'negotiate_sla_pareto'
        % T5: Compute-only sweep strictly inside pre-authorized soft_envelope (0 symbols!)
        if ~st.soft_envelope.allow_relax
            % Still check original gamma feasibility cleanly
            g_grid = st.orig_gamma_db;
        else
            g_lo = st.soft_envelope.min_sinr_db;
            g_hi = st.orig_gamma_db;
            g_grid = unique(sort([g_hi, max(g_lo, g_hi - 2), max(g_lo, g_hi - 4), g_lo], 'descend'), 'stable');
        end
        candidates = {};
        for gi = 1:numel(g_grid)
            cfg_g = st.cfg;
            cfg_g.comm_sinr_db = [g_grid(gi), g_grid(gi)];
            cfg_g.comm_gamma = 10.^(cfg_g.comm_sinr_db / 10);
            opt = solve_method_cached('Proposed_Joint_CRB', st.scene, st.rcs_design, st.uav_pos, cfg_g);
            st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + opt.opt_seconds;
            [df, ef, ~] = compute_reloc_cost(st.uav_pos, opt.eval.q, st.acfg);
            ok_e = opt.eval.feasible && (ef <= st.soft_envelope.max_reloc_energy_kj + 1e-9);
            candidates{end+1} = struct( ... %#ok<AGROW>
                'gamma_u_db', g_grid(gi), 'comm_feasible', logical(opt.eval.feasible), ...
                'energy_feasible', logical(ok_e), 'reloc_energy_kj', ef, 'reloc_dist_m', df, ...
                'pred_peb_m', opt.eval.worst_peb, 'pred_c2_snr_t2_db', opt.eval.coarse_snr_db(2));
        end
        resp = struct('accepted', true, 'tool', 'negotiate_sla_pareto', 'pareto_candidates', {candidates}, ...
                      'budget_ledger', st.ledger);

    case 'force_ris_relocate'
        % T6 [Optional Extension]: ONLY permitted after Stage-B already failed!
        if ~st.stage_b_ever_failed
            resp = make_reject('precondition_unmet', 'T6 force_ris_relocate only permitted after Stage-B failure.', st);
            return;
        end
        if st.ledger.remaining_symbols < st.acfg.symbols_stage_b
            resp = make_reject('insufficient_symbol_budget', 'Remaining symbols < 175 for T6 recovery.', st);
            return;
        end
        % Search feasible street position strictly closer to RIS (forcing RR path)
        t0 = tic;
        best_ev = []; best_score = inf;
        cand_x = [-6, -4, -3]; cand_y = [-18, -14, -10, 10, 14, 18]; cand_z = [15, 18];
        for xi = cand_x
            for yi = cand_y
                for zi = cand_z
                    qc = [xi; yi; zi];
                    [df, ef, ~] = compute_reloc_cost(st.uav_pos, qc, st.acfg);
                    if ef > st.ledger.remaining_reloc_energy_kj + 1e-9, continue; end
                    ev_c = nc_optimizer('eval_point', qc, st.scene.prior, st.scene.users, st.rcs_design, true, 'proposed', st.cfg);
                    if ev_c.feasible && ev_c.t2_via_ris && ev_c.worst_peb < best_score
                        best_score = ev_c.worst_peb; best_ev = ev_c;
                    end
                end
            end
        end
        dt_opt = toc(t0);
        st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + dt_opt;
        if isempty(best_ev)
            resp = make_reject('no_feasible_relocation', 'No feasible closer-to-RIS position within remaining energy budget.', st);
            return;
        end
        [df, ef, tf] = compute_reloc_cost(st.uav_pos, best_ev.q, st.acfg);
        st.uav_pos = best_ev.q;
        st.current_eval = best_ev;
        st = charge_reloc(st, df, ef, tf);
        [st, tx_seed_c] = next_noise_seed(st);
        c_opts = struct('mode', 'stage_b_only', 'codebook', '5x5', 'use_ris', true, 'enable_nc_merge', false);
        c_out = ar_rx_observable('coarse_observable', st.uav_pos, st.scene, best_ev, st.rcs_true, tx_seed_c, st.acfg, c_opts);
        if st.best_locked(1)
            c_out.locked(1) = true; c_out.capture_status{1} = 'locked';
            c_out.capture_source{1} = st.best_capture_source{1}; c_out.coarse_pos(1, :) = st.best_pos(1, :);
        end
        st = charge_symbols(st, c_out.emitted_coarse_symbols, c_out.rx_seconds);
        f_out = [];
        if c_out.locked(2) && st.ledger.remaining_symbols >= st.acfg.symbols_fine
            [st, tx_seed_f] = next_noise_seed(st);
            f_out = ar_rx_observable('fine_observable', st.uav_pos, st.scene, c_out, best_ev, ...
                st.rcs_true, st.rcs_design, tx_seed_f, st.acfg, struct('use_ris', true));
            st = charge_symbols(st, f_out.emitted_fine_symbols, f_out.rx_seconds);
            st.ledger.total_opt_seconds = st.ledger.total_opt_seconds + f_out.recenter_opt_seconds;
        end
        st = update_best_estimate(st, c_out, f_out);
        tel = build_full_telemetry(st, best_ev, c_out, f_out, dt_opt, df, ef);
        resp = struct('accepted', true, 'tool', 'force_ris_relocate', ...
                      'telemetry', sanitize_telemetry(tel, st.acfg), 'budget_ledger', st.ledger);

    otherwise
        resp = make_reject('unknown_tool', sprintf('Unknown tool: %s', tool_name), st);
end
st.action_history{end+1} = tool_name;
end

function opt = solve_method_cached(mname, scene, rcs_design, uav_pos, cfg_t)
% Deterministic memoization of nc_optimizer across paired baselines on the same scene/SLA.
% Preserves bit-identical results and authentic recorded opt_seconds in budget_ledger!
persistent opt_cache
if isempty(opt_cache)
    opt_cache = containers.Map('KeyType', 'char', 'ValueType', 'any');
end
sig_t = 2.0;
if isfield(scene, 'sigma_prior_true'), sig_t = scene.sigma_prior_true; end
key = sprintf('%s_%d_%.3f_%.3f_%.3f_%.2f_%.2f_%.2f', ...
    mname, scene.seed, sig_t, rcs_design, cfg_t.comm_sinr_db(1), uav_pos(1), uav_pos(2), uav_pos(3));
if isKey(opt_cache, key)
    opt = opt_cache(key);
else
    opt = nc_optimizer('solve_method', mname, scene, rcs_design, ...
        struct('q_noris', uav_pos, 'q_ris', uav_pos), cfg_t);
    if opt_cache.Count > 256
        remove(opt_cache, keys(opt_cache));
    end
    opt_cache(key) = opt;
end
end

function [st, s] = next_noise_seed(st)
st.tx_stream_idx = st.tx_stream_idx + 1;
s = st.base_tx_seed + 997 * st.tx_stream_idx;
end

function [dist_m, energy_kj, time_s] = compute_reloc_cost(q0, q1, acfg)
if any(~isfinite(q1))
    dist_m = inf; energy_kj = inf; time_s = inf; return;
end
dist_m = norm(q1(:) - q0(:));
time_s = dist_m / acfg.uav_speed_mps;
energy_kj = (acfg.uav_fly_power_w * time_s) / 1000.0;
end

function st = charge_reloc(st, dist_m, energy_kj, time_s)
st.ledger.used_reloc_dist_m = st.ledger.used_reloc_dist_m + dist_m;
st.ledger.used_reloc_energy_kj = st.ledger.used_reloc_energy_kj + energy_kj;
st.ledger.remaining_reloc_energy_kj = max(0, st.ledger.max_reloc_energy_kj - st.ledger.used_reloc_energy_kj);
st.ledger.total_flight_seconds = st.ledger.total_flight_seconds + time_s;
end

function st = charge_symbols(st, n_sym, rx_s)
st.ledger.used_symbols = st.ledger.used_symbols + n_sym;
st.ledger.remaining_symbols = max(0, st.ledger.max_symbols - st.ledger.used_symbols);
st.ledger.used_cpis_equiv = st.ledger.used_symbols / st.acfg.symbols_per_cpi;
if n_sym > 0
    st.ledger.tx_emissions = st.ledger.tx_emissions + 1;
    st.ledger.total_air_ms = st.ledger.total_air_ms + n_sym * st.cfg.Ts * 1e3;
end
st.ledger.total_rx_seconds = st.ledger.total_rx_seconds + rx_s;
end

function st = update_best_estimate(st, c_out, f_out)
for t = 1:st.cfg.Q
    if c_out.locked(t)
        st.best_locked(t) = true;
        st.best_capture_source{t} = c_out.capture_source{t};
        if ~isempty(f_out) && f_out.fine_ran(t)
            st.best_pos(t, :) = f_out.fine_pos(t, :);
        else
            st.best_pos(t, :) = c_out.coarse_pos(t, :);
        end
    end
end
end

function tel = empty_policy_telemetry(acfg)
tel = struct();
for k = 1:numel(acfg.policy_readable_whitelist)
    tel.(acfg.policy_readable_whitelist{k}) = nan;
end
tel.comm_feasible = false;
tel.t2_via_ris_design = false;
tel.capture_status_t1 = 'not_run';
tel.capture_status_t2 = 'not_run';
tel.capture_source_t1 = 'none';
tel.capture_source_t2 = 'none';
tel.stage_b_ran = false;
tel.stage_b_codebook = 'none';
tel.stage_b_peak_at_fov_edge = false;
tel.fine_ran_t1 = false;
tel.fine_ran_t2 = false;
tel.emitted_coarse_symbols = 0;
tel.emitted_fine_symbols = 0;
tel.emitted_total_symbols = 0;
tel.opt_seconds = 0.0;
tel.rx_seconds = 0.0;
tel.reloc_dist_m = 0.0;
tel.reloc_energy_kj = 0.0;
tel.q = [nan, nan, nan];
end

function tel = merge_design_fields(tel, dm, q, opt_s)
tel.comm_feasible = dm.comm_feasible;
tel.min_sinr_db = dm.min_sinr_db;
tel.max_pow_frac = dm.max_pow_frac;
tel.d_br_m = dm.d_br_m;
tel.sensing_pow_frac_stage_b = dm.sensing_pow_frac_stage_b;
tel.t2_via_ris_design = dm.t2_via_ris_design;
tel.corner_div_5pt = dm.corner_div_5pt;
tel.pred_c2_snr_t1_db = dm.pred_c2_snr_t1_db;
tel.pred_c2_snr_t2_db = dm.pred_c2_snr_t2_db;
tel.pred_peb_m = dm.pred_peb_m;
tel.ang_cond_t2_design = dm.ang_cond_t2_design;
tel.opt_seconds = opt_s;
tel.q = q(:).';
end

function tel = build_full_telemetry(st, ev, c_out, f_out, opt_s, df, ef)
dm = ar_rx_observable('design_metrics', ev.q, st.scene.prior, st.scene.users, ev, st.cfg);
tel = empty_policy_telemetry(st.acfg);
tel = merge_design_fields(tel, dm, ev.q, opt_s);
tel.stage_b_worst_comm_sinr_fc_db = c_out.stage_b_worst_comm_sinr_fc_db;
tel.capture_status_t1 = c_out.capture_status{1};
tel.capture_status_t2 = c_out.capture_status{2};
tel.capture_source_t1 = c_out.capture_source{1};
tel.capture_source_t2 = c_out.capture_source{2};
tel.rx_coarse_snr_t1_db = c_out.rx_coarse_snr_db(1);
tel.rx_coarse_snr_t2_db = c_out.rx_coarse_snr_db(2);
tel.rx_thresh_margin_t2_db = c_out.rx_thresh_margin_t2_db;
tel.stage_b_ran = c_out.stage_b_ran;
tel.stage_b_codebook = c_out.stage_b_codebook;
tel.stage_b_peak_at_fov_edge = c_out.stage_b_peak_at_fov_edge;
tel.stage_b_p2s_ratio_db = c_out.stage_b_p2s_ratio_db;
tel.emitted_coarse_symbols = c_out.emitted_coarse_symbols;
tel.rx_seconds = c_out.rx_seconds;
tel.reloc_dist_m = df;
tel.reloc_energy_kj = ef;
if ~isempty(f_out)
    tel.fine_ran_t1 = logical(f_out.fine_ran(1));
    tel.fine_ran_t2 = logical(f_out.fine_ran(2));
    tel.fine_rr_norm_residual = f_out.fine_rr_norm_residual;
    tel.emitted_fine_symbols = f_out.emitted_fine_symbols;
    tel.rx_seconds = tel.rx_seconds + f_out.rx_seconds;
    tel.opt_seconds = tel.opt_seconds + f_out.recenter_opt_seconds;
    tel.ang_cond_t2_design = f_out.ang_cond_t2_after;
end
tel.emitted_total_symbols = tel.emitted_coarse_symbols + tel.emitted_fine_symbols;
end

function clean = sanitize_telemetry(tel, acfg)
% Hard whitelist filter guaranteeing ZERO truth/audit keys can ever reach any policy!
clean = struct();
wl = acfg.policy_readable_whitelist;
for i = 1:numel(wl)
    k = wl{i};
    if isfield(tel, k)
        clean.(k) = tel.(k);
    else
        clean.(k) = nan;
    end
end
end

function resp = make_reject(code, msg, st)
resp = struct('accepted', false, 'reject_code', code, 'message', msg, 'budget_ledger', st.ledger);
end

function aud = finalize_audit(st)
% Post-hoc evaluator ONLY (never returned during policy decision loop!)
err = vecnorm(st.best_pos - st.scene.targets, 2, 2);
cap_both = all(st.best_locked);
aud = struct();
aud.episode_id = st.episode_id;
aud.rcs_true = st.rcs_true;
aud.rcs_design = st.rcs_design;
aud.sigma_prior_true = st.sigma_prior_true;
aud.orig_gamma_db = st.orig_gamma_db;
aud.active_gamma_db = st.active_gamma_db;
aud.locked_t1 = logical(st.best_locked(1));
aud.locked_t2 = logical(st.best_locked(2));
aud.captured_both = logical(cap_both);
aud.err_t1_m = err(1);
aud.err_t2_m = err(2);
aud.scene_rmse_m = sqrt(mean(err.^2));
aud.success_1m = logical(cap_both && all(err <= st.cfg.abs_error_limit_m));
aud.orig_sla_met = logical(aud.success_1m && (st.active_gamma_db >= st.orig_gamma_db - 1e-4));
aud.neg_sla_met = logical(aud.success_1m && (st.active_gamma_db >= st.soft_envelope.min_sinr_db - 1e-4));
aud.t2_nlos_true = logical(nc_geometry('blocked', st.uav_pos, st.scene.targets(2,:).', st.cfg.buildings));
aud.t2_via_ris_design = logical(~isempty(st.current_eval) && st.current_eval.t2_via_ris);
aud.budget_ledger = st.ledger;
aud.actions = {st.action_history};
end
