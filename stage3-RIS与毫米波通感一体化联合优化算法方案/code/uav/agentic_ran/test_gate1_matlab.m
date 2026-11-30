function ev = test_gate1_matlab(out_json, n_cal_trials, n_rx_scenes)
% TEST_GATE1_MATLAB  Gate 1 verification suite for Agentic AI-RAN physical bridge (Proposal v1.1).
% Verifies:
%   1) Frozen B0 regression against archived 691743ee case_metrics.csv (< 1e-12);
%   2) Isolated receiver-interface comparison (B0_FrozenLegacy vs B1_Obs) at fixed rcs=30, sigma=2;
%   3) Exact integer symbol ledger (5x5/7x7/3x3 = 175) & Reviewer Note #1 T4 split-budget fallback;
%   4) Pure-noise empirical false-alarm calibration (single 5x5, single 7x7, 2-frame 5x5 merge);
%   5) Live stress sanity checks for T3 (7x7 on sigma=4 m) & T4 (5x5 independent retest on rcs=10).
if nargin < 1 || isempty(out_json), out_json = 'gate1_matlab_evidence.json'; end
if nargin < 2 || isempty(n_cal_trials), n_cal_trials = 250; end
if nargin < 3 || isempty(n_rx_scenes), n_rx_scenes = 12; end

acfg = ar_config('full');
cfg = acfg.base_cfg;
this_dir = fileparts(mfilename('fullpath'));
repo_root = fileparts(fileparts(fileparts(fileparts(this_dir))));
csv_path = fullfile(repo_root, 'server-results', 'uav-nlos_crb', acfg.frozen_release, 'case_metrics.csv');

fprintf('[Gate1] 1/5 Verifying frozen B0 regression against archived release %s...\n', acfg.frozen_release(1:8));
% Trial 1, RCS=30 Proposed_Joint_CRB does not depend on fixed_sites
fs_dummy = struct('q_noris', [-4; -16; 16], 'q_ris', [-4; -16; 16]);
scene1 = nc_geometry('scene', cfg, 1);
opt1 = nc_optimizer('solve_method', 'Proposed_Joint_CRB', scene1, 30, fs_dummy, cfg);
[c1_pos, c1_info] = nc_coarse_capture(opt1.eval.q, scene1, opt1.eval.d_coarse, opt1.eval.d_coarse_ris, 30, scene1.seed + 101, cfg, true);
ev1_fine = opt1.eval;
if c1_info.locked(2) && ~c1_info.los_vis(2)
    ev_tmp = nc_optimizer('eval_point', opt1.eval.q, c1_pos, scene1.users, 30, true, 'proposed', cfg);
    if ev_tmp.feasible
        ev1_fine = ev_tmp;
        cfg_q = cfg; cfg_q.ris_grad_iters = 4;
        ev_tmp_opt = nc_optimizer('solve_method', 'FixedOpt_RIS', ...
            struct('prior', c1_pos, 'users', scene1.users, 'seed', scene1.seed), ...
            30, struct('q_ris', opt1.eval.q), cfg_q);
        if ev_tmp_opt.eval.feasible, ev1_fine = ev_tmp_opt.eval; end
    end
end
[f1_pos, ~] = nc_fine_stage(opt1.eval.q, scene1, c1_pos, c1_info, ev1_fine, 30, scene1.seed + 202, cfg, true);
err1_run = vecnorm(f1_pos - scene1.targets, 2, 2);
rmse1_run = sqrt(mean(err1_run.^2));

% Compare against archived case_metrics.csv (trial=1, rcs_m2=30, Proposed_Joint_CRB)
reg_diff_m = nan;
archived_rmse1 = nan;
if exist(csv_path, 'file')
    T = readtable(csv_path, 'TextType', 'string');
    idx = (T.trial == 1) & (T.rcs_m2 == 30) & (T.method == "Proposed_Joint_CRB");
    archived_rmse1 = T.scene_rmse_m(idx);
    reg_diff_m = abs(rmse1_run - archived_rmse1);
end
fprintf('  Frozen B0 trial=1 rcs=30 RMSE=%.10f m vs archived=%.10f m (diff=%.2e m)\n', ...
    rmse1_run, archived_rmse1, reg_diff_m);

fprintf('[Gate1] 2/5 Running isolated receiver-interface comparison (B0 vs B1_Obs, fixed rcs=30, sigma=2, %d scenes)...\n', n_rx_scenes);
b0_succ = 0; b1_succ = 0;
b0_sq = []; b1_sq = [];
route_diff_count = 0;
for tr = 1:n_rx_scenes
    sc = nc_geometry('scene', cfg, tr);
    op = nc_optimizer('solve_method', 'Proposed_Joint_CRB', sc, 30, fs_dummy, cfg);
    if ~op.eval.feasible
        e_p = vecnorm(sc.prior - sc.targets, 2, 2);
        b0_sq(end+1) = mean(e_p.^2); b1_sq(end+1) = mean(e_p.^2); %#ok<AGROW>
        continue;
    end
    % B0 Frozen Legacy
    [cp0, ci0] = nc_coarse_capture(op.eval.q, sc, op.eval.d_coarse, op.eval.d_coarse_ris, 30, sc.seed + 101, cfg, true);
    evf0 = op.eval;
    if ci0.locked(2) && ~ci0.los_vis(2)
        et = nc_optimizer('eval_point', op.eval.q, cp0, sc.users, 30, true, 'proposed', cfg);
        if et.feasible
            evf0 = et; cfg_q = cfg; cfg_q.ris_grad_iters = 4;
            eto = nc_optimizer('solve_method', 'FixedOpt_RIS', struct('prior', cp0, 'users', sc.users, 'seed', sc.seed), 30, struct('q_ris', op.eval.q), cfg_q);
            if eto.eval.feasible, evf0 = eto.eval; end
        end
    end
    [fp0, ~] = nc_fine_stage(op.eval.q, sc, cp0, ci0, evf0, 30, sc.seed + 202, cfg, true);
    e0 = vecnorm(fp0 - sc.targets, 2, 2);
    s0 = all(ci0.locked) && all(e0 <= 1.0);
    b0_succ = b0_succ + double(s0);
    b0_sq(end+1) = mean(e0.^2); %#ok<AGROW>

    % B1 Purely-Observable Receiver (IDENTICAL q, design, rcs=30, sigma=2, exact same seeds!)
    co1 = ar_rx_observable('coarse_observable', op.eval.q, sc, op.eval, 30, sc.seed + 101, acfg, ...
        struct('mode', 'full', 'codebook', '5x5', 'use_ris', true, 'enable_nc_merge', false));
    fo1 = ar_rx_observable('fine_observable', op.eval.q, sc, co1, op.eval, 30, 30, sc.seed + 202, acfg, ...
        struct('use_ris', true));
    e1 = fo1.audit_only.fine_err_m;
    s1 = all(co1.locked) && all(e1 <= 1.0);
    b1_succ = b1_succ + double(s1);
    b1_sq(end+1) = mean(e1.^2); %#ok<AGROW>

    if (ci0.locked(2) && ~ci0.los_vis(2)) ~= strcmp(co1.capture_source{2}, 'stage_b_rr')
        route_diff_count = route_diff_count + 1;
    end
end
fprintf('  B0_FrozenLegacy succ=%d/%d (RMSE=%.4f m) vs B1_Obs succ=%d/%d (RMSE=%.4f m), route_diffs=%d\n', ...
    b0_succ, n_rx_scenes, sqrt(mean(b0_sq)), b1_succ, n_rx_scenes, sqrt(mean(b1_sq)), route_diff_count);

fprintf('[Gate1] 3/5 Verifying integer symbol ledgers & Reviewer Note #1 T4 split-budget fallback...\n');
ledger_ok = (sum(acfg.codebooks.grid5x5.L_vec) == 175) && ...
            (sum(acfg.codebooks.grid7x7.L_vec) == 175) && ...
            (sum(acfg.codebooks.grid3x3.L_vec) == 175) && ...
            (acfg.codebooks.grid7x7.n_hi_beams == 28) && (acfg.codebooks.grid7x7.L_hi == 4) && ...
            (acfg.codebooks.grid7x7.n_lo_beams == 21) && (acfg.codebooks.grid7x7.L_lo == 3);

% Test T4 split-budget cases via ar_tool_bridge directly
% Case A: remaining_symbols < 175 -> REJECT (0 emitted)
st_a = ar_tool_bridge('init_episode', struct('trial', 1, 'rcs_true', 30, 'sigma_prior_true', 2, 'max_symbols', 600));
r_a2 = ar_tool_bridge('call_tool', st_a, 'run_baseline_txrx', struct()); st_a = r_a2.state; % uses 512 -> rem 88 (<175!)
r_a4 = ar_tool_bridge('call_tool', st_a, 'retest_5x5_indep', struct());
t4_reject_lt175_ok = (~r_a4.response.accepted) && strcmp(r_a4.response.reject_code, 'insufficient_symbol_budget') ...
                     && (r_a4.state.ledger.used_symbols == st_a.ledger.used_symbols);

% Case B: 175 <= remaining_symbols < 431 -> emits 175 coarse ONLY, skips fine!
st_b = ar_tool_bridge('init_episode', struct('trial', 1, 'rcs_true', 30, 'sigma_prior_true', 2, 'max_symbols', 750));
r_b2 = ar_tool_bridge('call_tool', st_b, 'run_baseline_txrx', struct()); st_b = r_b2.state; % uses 512 -> rem 238!
r_b4 = ar_tool_bridge('call_tool', st_b, 'retest_5x5_indep', struct());
t4_coarse_only_ok = r_b4.response.accepted && (r_b4.response.telemetry.emitted_coarse_symbols == 175) ...
                    && (r_b4.response.telemetry.emitted_fine_symbols == 0) ...
                    && (r_b4.state.ledger.used_symbols <= 750);

% Case C: remaining_symbols >= 431 -> allows coarse (175) + fine (256)
st_c = ar_tool_bridge('init_episode', struct('trial', 1, 'rcs_true', 30, 'sigma_prior_true', 2, 'max_symbols', 1024));
r_c2 = ar_tool_bridge('call_tool', st_c, 'run_baseline_txrx', struct()); st_c = r_c2.state; % uses 512 -> rem 512!
r_c4 = ar_tool_bridge('call_tool', st_c, 'retest_5x5_indep', struct());
t4_full_ok = r_c4.response.accepted && (r_c4.response.telemetry.emitted_coarse_symbols == 175) ...
             && (r_c4.state.ledger.used_symbols <= 1024);

fprintf('  Ledger OK=%d | T4(<175 reject)=%d | T4(175..430 coarse-only)=%d | T4(>=431 full)=%d\n', ...
    ledger_ok, t4_reject_lt175_ok, t4_coarse_only_ok, t4_full_ok);

fprintf('[Gate1] 4/5 Running pure-noise empirical threshold calibration (%d trials)...\n', n_cal_trials);
cal = ar_rx_observable('calibrate_noise_thresholds', acfg, n_cal_trials);
fprintf('  Old 5x5(12.31 dB) emp_pfa=%.4f -> Cal 5x5(%.2f dB) emp_pfa=%.4f\n', ...
    cal.emp_pfa_5x5_at_old_thresh, cal.calibrated_5x5_db, cal.emp_pfa_5x5_at_cal);
fprintf('  Old 7x7(12.48 dB) emp_pfa=%.4f -> Cal 7x7(%.2f dB) emp_pfa=%.4f | Cal 5x5_nc2(%.2f dB) emp_pfa=%.4f\n', ...
    cal.emp_pfa_7x7_at_old_thresh, cal.calibrated_7x7_db, cal.emp_pfa_7x7_at_cal, ...
    cal.calibrated_5x5_nc2_db, cal.emp_pfa_5x5_nc2_at_cal);

fprintf('[Gate1] 5/5 Running targeted physical recovery sanity checks (T3 on sigma=4m, T4 on rcs=10m^2)...\n');
t3_tested = 0; t3_baseline_miss = 0; t3_recovered = 0;
for tr = 1:10
    st = ar_tool_bridge('init_episode', struct('trial', tr, 'rcs_true', 30, 'sigma_prior_true', 4.0, 'max_symbols', 1024));
    r2 = ar_tool_bridge('call_tool', st, 'run_baseline_txrx', struct()); st = r2.state;
    if r2.response.accepted && r2.response.design_feasible
        t3_tested = t3_tested + 1;
        if ~strcmp(r2.response.telemetry.capture_status_t2, 'locked')
            t3_baseline_miss = t3_baseline_miss + 1;
            r3 = ar_tool_bridge('call_tool', st, 'scan_widen_7x7', struct());
            if r3.response.accepted && strcmp(r3.response.telemetry.capture_status_t2, 'locked')
                t3_recovered = t3_recovered + 1;
            end
        end
    end
end
t4_tested = 0; t4_baseline_miss = 0; t4_recovered_indep = 0;
for tr = 1:10
    st = ar_tool_bridge('init_episode', struct('trial', tr, 'rcs_true', 10, 'sigma_prior_true', 2.0, 'max_symbols', 1024));
    r2 = ar_tool_bridge('call_tool', st, 'run_baseline_txrx', struct()); st = r2.state;
    if r2.response.accepted && r2.response.design_feasible
        t4_tested = t4_tested + 1;
        if ~strcmp(r2.response.telemetry.capture_status_t2, 'locked')
            t4_baseline_miss = t4_baseline_miss + 1;
            r4 = ar_tool_bridge('call_tool', st, 'retest_5x5_indep', struct('enable_nc_merge', false));
            if r4.response.accepted && strcmp(r4.response.telemetry.capture_status_t2, 'locked')
                t4_recovered_indep = t4_recovered_indep + 1;
            end
        end
    end
end
fprintf('  T3 (7x7, sigma=4m): tested=%d, base_miss=%d, recovered=%d\n', t3_tested, t3_baseline_miss, t3_recovered);
fprintf('  T4 (5x5 indep, rcs=10): tested=%d, base_miss=%d, recovered=%d\n', t4_tested, t4_baseline_miss, t4_recovered_indep);

ev = struct();
ev.frozen_regression = struct('rmse_run_m', rmse1_run, 'rmse_archived_m', archived_rmse1, ...
    'abs_diff_m', reg_diff_m, 'passed', isfinite(reg_diff_m) && reg_diff_m < 1e-12);
ev.receiver_isolation_rcs30_sig2 = struct('n_scenes', n_rx_scenes, ...
    'b0_legacy_succ', b0_succ, 'b0_legacy_rmse_m', sqrt(mean(b0_sq)), ...
    'b1_obs_succ', b1_succ, 'b1_obs_rmse_m', sqrt(mean(b1_sq)), ...
    'route_diff_count', route_diff_count);
ev.symbol_ledger = struct('all_175_ok', ledger_ok, ...
    'grid7x7_hi_beams', acfg.codebooks.grid7x7.n_hi_beams, 'grid7x7_hi_sym', acfg.codebooks.grid7x7.L_hi, ...
    'grid7x7_lo_beams', acfg.codebooks.grid7x7.n_lo_beams, 'grid7x7_lo_sym', acfg.codebooks.grid7x7.L_lo, ...
    't4_reject_lt175_ok', t4_reject_lt175_ok, 't4_coarse_only_ok', t4_coarse_only_ok, 't4_full_ok', t4_full_ok);
ev.noise_calibration = cal;
ev.recovery_sanity = struct( ...
    't3_sigma4_tested', t3_tested, 't3_sigma4_base_miss', t3_baseline_miss, 't3_sigma4_recovered', t3_recovered, ...
    't4_rcs10_tested', t4_tested, 't4_rcs10_base_miss', t4_baseline_miss, 't4_rcs10_recovered_indep', t4_recovered_indep);
ev.passed = ev.frozen_regression.passed && ledger_ok && t4_reject_lt175_ok && t4_coarse_only_ok && t4_full_ok;

fid = fopen(out_json, 'w');
fwrite(fid, jsonencode(ev), 'char');
fclose(fid);
fprintf('[Gate1] MATLAB suite PASSED=%d -> %s\n', ev.passed, out_json);
end
