function out = ar_rx_observable(action, varargin)
% AR_RX_OBSERVABLE  Shared purely-observable receiver & extended physical tools (Proposal v1.1).
% Strictly isolates environment truth (rcs_true, true targets, los_vis_true, rr_vis_t2_true)
% from policy-readable telemetry and fine-stage routing:
%   - Fine-stage routing & RIS re-centering use ONLY observed capture_source ('stage_a_dd' / 'stage_b_rr').
%   - Optimizer & re-centering use ONLY rcs_design (NEVER rcs_true!).
%   - Supports exact integer 175-symbol 5x5 / 7x7 / 3x3 Stage-B codebooks.
%   - Supports pure-noise Monte Carlo empirical false-alarm calibration (single-frame & 2-frame merge).
switch action
    case 'scene_with_prior_sigma'
        out = make_scene_with_sigma(varargin{:});
    case 'design_metrics'
        out = compute_design_metrics(varargin{:});
    case 'coarse_observable'
        out = run_coarse_observable(varargin{:});
    case 'fine_observable'
        out = run_fine_observable(varargin{:});
    case 'calibrate_noise_thresholds'
        out = calibrate_noise_thresholds(varargin{:});
    otherwise
        error('ar_rx_observable: unknown action %s', action);
end
end

function scene = make_scene_with_sigma(cfg, trial, sigma_prior_true)
% Builds standard 3GPP UMi scene via frozen nc_geometry, then injects controlled prior std
% using a deterministic independent seed so sigma_prior_true can differ from sigma_prior_design.
scene = nc_geometry('scene', cfg, trial);
if abs(sigma_prior_true - cfg.prior_sigma_m) > 1e-12
    rng(scene.seed + 7777, 'twister');
    scene.prior = scene.targets + [sigma_prior_true * randn(cfg.Q, 2), zeros(cfg.Q, 1)];
    scene.prior(2, 1) = max(2.0, min(14.0, scene.prior(2, 1)));
    scene.prior(2, 2) = max(-4.8, min(4.8, scene.prior(2, 2)));
end
scene.sigma_prior_true = sigma_prior_true;
end

function dm = compute_design_metrics(q, prior_pos, users, ev, cfg)
% Computes strictly design-stage (zero-truth!) telemetry fields from prior + building map.
q = q(:); pR = cfg.ris_pos(:);
dm = struct();
dm.comm_feasible = logical(ev.feasible);
dm.min_sinr_db = ev.min_sinr_db;
dm.max_pow_frac = ev.max_pow_frac;
dm.d_br_m = norm(q - pR);
dm.t2_via_ris_design = logical(ev.t2_via_ris);
dm.pred_c2_snr_t1_db = ev.coarse_snr_db(1);
dm.pred_c2_snr_t2_db = ev.coarse_snr_db(2);
dm.pred_peb_m = ev.worst_peb;
dm.ang_cond_t2_design = ev.ang_cond_t2;

% 5-point horizontal blockage divergence ratio on PRIOR & known building map (zero truth!)
sig_r = 1.5 * cfg.prior_sigma_m;
pts = [0, 0, 0; sig_r, 0, 0; -sig_r, 0, 0; 0, sig_r, 0; 0, -sig_r, 0];
blk = false(5, 1);
for k = 1:5
    blk(k) = nc_geometry('blocked', q, (prior_pos(2, :) + pts(k, :)).', cfg.buildings);
end
dm.corner_div_5pt = min(sum(blk), sum(~blk)) / 5.0; % 0 if unanimous, 0.2..0.4 if knife-edge split

% Stage-B sensing power share toward RIS direction
if ev.feasible && isfield(ev, 'd_coarse_ris') && isfield(ev.d_coarse_ris, 'W') && ~isempty(ev.d_coarse_ris.W)
    rot = nc_geometry('world_to_local');
    tx_off = nc_geometry('tx_offsets', cfg);
    u_ris_loc = rot * ((pR - q) / max(norm(pR - q), eps));
    a_tx_ris = nc_geometry('wideband_tx', u_ris_loc, tx_off, cfg.fc, cfg);
    W_b = ev.d_coarse_ris.W;
    pow_tot = real(trace(W_b * W_b'));
    pow_ris = sum(abs(a_tx_ris' * W_b).^2) / max(real(a_tx_ris' * a_tx_ris), eps);
    dm.sensing_pow_frac_stage_b = pow_ris / max(pow_tot, eps);
else
    dm.sensing_pow_frac_stage_b = nan;
end
end

function out = run_coarse_observable(q, scene, design_eval, rcs_true, tx_seed, acfg, opts)
% Purely-observable coarse capture supporting:
%   opts.mode: 'full' (Stage A + conditional Stage B) or 'stage_b_only' (Stage B retest/widen)
%   opts.codebook: '5x5' | '7x7' | '3x3'
%   opts.use_ris: true/false
%   opts.prior_los_est: optional Stage-A cancellation params reused during Stage-B-only retest
%   opts.prior_stage_b_spec: optional previous 5x5 normalized SNR map for 2-frame non-coherent merge
%   opts.enable_nc_merge: false (default standalone independent retest) or true (2-frame merge)
%   opts.thresh_b_override: optional calibrated linear threshold
if nargin < 7, opts = struct(); end
if ~isfield(opts, 'mode'), opts.mode = 'full'; end
if ~isfield(opts, 'codebook'), opts.codebook = '5x5'; end
if ~isfield(opts, 'use_ris'), opts.use_ris = true; end
if ~isfield(opts, 'enable_nc_merge'), opts.enable_nc_merge = false; end
if ~isfield(opts, 'prior_los_est'), opts.prior_los_est = struct('valid', false); end
if ~isfield(opts, 'prior_stage_b_spec'), opts.prior_stage_b_spec = []; end
if ~isfield(opts, 'prior_stage_b_meta'), opts.prior_stage_b_meta = []; end
if ~isfield(opts, 'center_offset_deg'), opts.center_offset_deg = [0.0, 0.0]; end
if ~isfield(opts, 'strict_merge_check'), opts.strict_merge_check = false; end

t_rx0 = tic;
cfg = acfg.base_cfg;
q = q(:); pR = cfg.ris_pos(:);
rot = nc_geometry('world_to_local');
tx_off = nc_geometry('tx_offsets', cfg);
rx_off = nc_geometry('rx_offsets', cfg);
N = cfg.N;
n_vec = (0:N-1).';

K_k = 16;
x_cheb = -cos(pi * (0:K_k-1).' / (K_k - 1));
n_knots = 0.5 * (x_cheb + 1) * (N - 1);
f_knots = cfg.fref + n_knots(:).' * cfg.delta_f;
x_all = 2 * ((0:N-1).' / (N - 1)) - 1;
InterpMat = cos((0:K_k-1) .* acos(x_all)) / cos((0:K_k-1) .* acos(x_cheb));

% Environment ground-truth visibilities (USED ONLY FOR ECHO SYNTHESIS & AUDIT, NEVER ROUTING!)
los_vis_true = false(cfg.Q, 1);
for t = 1:cfg.Q
    los_vis_true(t) = ~nc_geometry('blocked', q, scene.targets(t, :).', cfg.buildings);
end
ris_vis_bs_design = ~nc_geometry('blocked', q, pR, cfg.buildings);
rr_vis_t2_true = ris_vis_bs_design && (~nc_geometry('blocked', pR, scene.targets(2, :).', cfg.buildings));

if numel(rcs_true) == 1
    rcs_true_vec = repmat(double(rcs_true), cfg.Q, 1);
else
    rcs_true_vec = double(rcs_true(:));
    assert(numel(rcs_true_vec) == cfg.Q, 'rcs_true must be scalar or length-Q vector');
end

true_dd_R = zeros(cfg.Q, 1);
true_dd_uloc = zeros(3, cfg.Q);
true_dd_amp = zeros(cfg.Q, 1);
for t = 1:cfg.Q
    dvec = scene.targets(t, :).' - q;
    true_dd_R(t) = norm(dvec);
    true_dd_uloc(:, t) = rot * (dvec / max(true_dd_R(t), eps));
    if los_vis_true(t)
        true_dd_amp(t) = sqrt(cfg.power_w * rcs_true_vec(t) * scene.rel_rcs(t)) * cfg.lambda / ((4*pi)^1.5 * true_dd_R(t)^2) ...
                         * exp(1j * scene.scatter_phase(t));
    end
end

rng(tx_seed, 'twister');
levels = [-3 -1 1 3] / sqrt(10);

coarse_pos = scene.prior;
capture_status = {'not_run'; 'not_run'};
capture_source = {'none'; 'none'};
locked = false(cfg.Q, 1);
rx_coarse_snr_db = [nan; nan];
emitted_coarse_symbols = 0;
los_est_params = opts.prior_los_est;

% ---- STAGE A: Direct LoS Capture (81 symbols) ----
if strcmp(opts.mode, 'full')
    capture_status = {'unlocked'; 'unlocked'};
    emitted_coarse_symbols = emitted_coarse_symbols + cfg.K_coarse_los;
    L_los = cfg.K_coarse_los;
    W_c = design_eval.d_coarse.W;

    S_all = levels(randi(4, cfg.U, N * L_los)) + 1j * levels(randi(4, cfg.U, N * L_los));
    S_u1 = reshape(S_all(1, :), N, L_los);
    S_u2 = reshape(S_all(2, :), N, L_los);

    n_sub = round(linspace(1, N, 512)).';
    f_sub = cfg.fref + (n_sub - 1) * cfg.delta_f;
    r_bins = (0:N-1).' * (cfg.c / (2 * cfg.B));
    win_h = 0.5 * (1 - cos(2 * pi * (0:N-1).' / (N - 1)));
    win_h = win_h / sqrt(mean(win_h.^2));

    for t = 1:cfg.Q
        d_p = scene.prior(t, :).' - q;
        R_p = norm(d_p);
        u_p_loc = rot * (d_p / max(R_p, eps));
        w_rx_t = nc_geometry('wideband_rx', u_p_loc, rx_off, cfg.fc, cfg);
        w_rx_t = w_rx_t / norm(w_rx_t);

        Y_tot = zeros(N, L_los);
        for u_t = 1:cfg.Q
            if ~los_vis_true(u_t), continue; end
            A_tx_k = nc_geometry('wideband_tx', true_dd_uloc(:, u_t), tx_off, f_knots, cfg);
            A_rx_k = nc_geometry('wideband_rx', true_dd_uloc(:, u_t), rx_off, f_knots, cfg);
            H_u = InterpMat * ((A_tx_k' * W_c) .* (w_rx_t' * A_rx_k).');
            del_u = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * true_dd_R(u_t) * n_vec);
            Y_tot = Y_tot + true_dd_amp(u_t) * del_u .* (H_u(:, 1) .* S_u1 + H_u(:, 2) .* S_u2);
        end
        noise_t = sqrt(cfg.noise_w / 2) * (randn(N, L_los) + 1j * randn(N, L_los));
        Y_rx = Y_tot + noise_t;

        a_tx_p0 = nc_geometry('wideband_tx', u_p_loc, tx_off, cfg.fc, cfg);
        g_p = a_tx_p0' * W_c;
        S_comb = reshape(g_p * S_all, N, L_los);
        denom_mf = sqrt(max(sum(abs(S_comb).^2, 2), realmin));
        y_f = sum(Y_rx .* conj(S_comb), 2) ./ denom_mf;

        spec = abs(sqrt(N) * ifft(y_f .* win_h, N, 1)).^2;
        mask = abs(r_bins - R_p) <= max(12.0, 4 * cfg.prior_sigma_m);
        if ~any(mask), mask = true(N, 1); end
        spec_m = spec; spec_m(~mask) = -inf;
        [pk, pk_idx] = max(spec_m);
        nfloor = median(spec) / log(2);
        snr_lin = pk / max(nfloor, realmin);
        rx_coarse_snr_db(t) = 10 * log10(max(snr_lin, realmin));

        if snr_lin > cfg.det_threshold_linear
            b0 = pk_idx - 1;
            Pl = spec(mod(b0 - 1, N) + 1);
            Pr = spec(mod(b0 + 1, N) + 1);
            den_p = Pl - 2 * pk + Pr;
            db = 0.0;
            if abs(den_p) > eps
                db = max(-0.5, min(0.5, 0.5 * (Pl - Pr) / den_p));
            end
            R_hat = (b0 + db) * (cfg.c / (2 * cfg.B));

            snap_rx = zeros(cfg.Mr, 1);
            del_foc = exp(+1j * 4 * pi * cfg.delta_f / cfg.c * R_hat * (n_sub - 1));
            w_sub = conj(S_comb(n_sub, :)) ./ denom_mf(n_sub) .* del_foc;
            for u_t = 1:cfg.Q
                if ~los_vis_true(u_t), continue; end
                A_tx_s = nc_geometry('wideband_tx', true_dd_uloc(:, u_t), tx_off, f_sub, cfg);
                A_rx_s = nc_geometry('wideband_rx', true_dd_uloc(:, u_t), rx_off, f_sub, cfg);
                G_tx = A_tx_s' * W_c;
                ill = G_tx(:, 1) .* S_u1(n_sub, :) + G_tx(:, 2) .* S_u2(n_sub, :);
                del_s = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * true_dd_R(u_t) * (n_sub - 1));
                c_sub = true_dd_amp(u_t) * sum(ill .* del_s .* w_sub, 2);
                snap_rx = snap_rx + (A_rx_s * c_sub) / sqrt(numel(n_sub));
            end
            snap_rx = snap_rx + sqrt(cfg.noise_w / 2) * (randn(cfg.Mr, 1) + 1j * randn(cfg.Mr, 1));
            p_ang = struct('Mx', cfg.Mx, 'My', cfg.My, 'd', cfg.d, 'lambda', cfg.lambda);
            [ang_est, ~] = coarse_array_angles({snap_rx}, p_ang);
            th_hat = ang_est(1, 1); ph_hat = ang_est(1, 2);
            u_loc_hat = [sind(th_hat)*cosd(ph_hat); sind(th_hat)*sind(ph_hat); cosd(th_hat)];
            pos_hat = q + R_hat * (rot.' * u_loc_hat);

            if norm(pos_hat - scene.prior(t, :).') <= max(15.0, 5 * cfg.prior_sigma_m)
                locked(t) = true;
                capture_status{t} = 'locked';
                capture_source{t} = 'stage_a_dd';
                coarse_pos(t, :) = pos_hat.';
                if t == 1
                    A_tx_h = nc_geometry('wideband_tx', u_loc_hat, tx_off, f_knots, cfg);
                    A_rx_h = nc_geometry('wideband_rx', u_loc_hat, rx_off, f_knots, cfg);
                    H_h = InterpMat * ((A_tx_h' * W_c) .* (w_rx_t' * A_rx_h).');
                    del_h = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * R_hat * n_vec);
                    tmpl_f = sum((del_h .* (H_h(:, 1) .* S_u1 + H_h(:, 2) .* S_u2)) .* conj(S_comb), 2) ./ denom_mf;
                    alpha_hat_1 = (tmpl_f' * y_f) / max(real(tmpl_f' * tmpl_f), realmin);
                    los_est_params = struct('valid', true, 'pos', pos_hat, 'R', R_hat, ...
                        'u_loc', u_loc_hat, 'alpha', alpha_hat_1);
                end
            end
        end
    end
end

% ---- STAGE B: NLoS RIS Multi-Beam Codebook Capture (Exact 175 symbols) ----
cb_field = ['grid', opts.codebook];
cb = acfg.codebooks.(cb_field);
stage_b_ran = false;
stage_b_peak_at_fov_edge = false;
stage_b_p2s_ratio_db = nan;
rx_thresh_margin_t2_db = nan;
stage_b_worst_comm_sinr_fc_db = nan;
stage_b_snr_map = [];
stage_b_merge_meta = struct();
stage_b_2d_fingerprint = struct();
audit_beam_misaligned = false;
audit_peak_to_clutter_db = nan;

run_stage_b = (strcmp(opts.mode, 'stage_b_only') || ~locked(2)) && opts.use_ris && ris_vis_bs_design;
if run_stage_b
    stage_b_ran = true;
    if strcmp(opts.mode, 'stage_b_only')
        capture_status{2} = 'unlocked';
    end
    emitted_coarse_symbols = emitted_coarse_symbols + cb.total_symbols; % EXACT 175!
    W_b = design_eval.d_coarse_ris.W;
    Sc_side = cb.side;
    S_c = cb.num_beams;
    L_vec = cb.L_vec;

    sph_p2 = nc_geometry('ris_spherical', scene.prior(2, :).', pR);
    sph_t2 = nc_geometry('ris_spherical', scene.targets(2, :).', pR); % audit-only!
    half_idx = (Sc_side - 1) / 2;
    grid_1d = (-half_idx : 1 : half_idx) * cb.step_deg;
    [g_th, g_ph] = ndgrid(grid_1d, grid_1d);
    c_off = double(opts.center_offset_deg(:).');
    if numel(c_off) < 2, c_off = [0.0, 0.0]; end
    beam_th = sph_p2.th_r + c_off(1) + g_th(:);
    beam_ph = sph_p2.ph_r + c_off(2) + g_ph(:);
    theta_cb = zeros(cfg.N_ris, S_c);
    for s = 1:S_c
        p_b = nc_geometry('from_ris_sph', sph_p2.r_r, max(1, min(179, beam_th(s))), beam_ph(s), pR);
        theta_cb(:, s) = nc_geometry('ris_steer_phase', q, p_b, cfg);
    end

    % Audit-only beam misalignment check
    dth_true = abs(sph_t2.th_r - sph_p2.th_r);
    dph_true = abs(mod(sph_t2.ph_r - sph_p2.ph_r + 180, 360) - 180);
    audit_beam_misaligned = (dth_true > cb.nominal_edge_deg) || (dph_true > cb.nominal_edge_deg);

    % Audit center-frequency fc worst comm SINR across ALL S_c Stage-B RIS scan configs (Review §2.6!)
    stage_b_worst_comm_sinr_fc_db = eval_stage_b_comm_sinr_fc(q, scene.users, W_b, theta_cb, cfg);

    u_ris_loc = rot * ((pR - q) / max(norm(pR - q), eps));
    w_rx_ris = nc_geometry('wideband_rx', u_ris_loc, rx_off, cfg.fc, cfg);
    w_rx_ris = w_rx_ris / norm(w_rx_ris);

    A_tx_ris_k = nc_geometry('wideband_tx', u_ris_loc, tx_off, f_knots, cfg);
    A_rx_ris_k = nc_geometry('wideband_rx', u_ris_loc, rx_off, f_knots, cfg);
    rx_ris_g_k = (w_rx_ris' * A_rx_ris_k).';
    G_tx_ris_k = A_tx_ris_k' * W_b;
    H_ris_all = InterpMat * (G_tx_ris_k .* rx_ris_g_k);

    if rr_vis_t2_true
        wb_t2_k = nc_geometry('wideband_ris', q, scene.targets(2, :).', theta_cb, f_knots, cfg);
        C2_all = InterpMat * (wb_t2_k.c.^2).';
        alpha_rr_true = sqrt(cfg.power_w * rcs_true_vec(2) * scene.rel_rcs(2)) * cfg.lambda / ((4*pi)^1.5) ...
                        * exp(1j * scene.scatter_phase(2));
        dist_rr_true = 2 * (wb_t2_k.dbr + wb_t2_k.rr);
        del_rr_true = exp(-1j * 2 * pi * cfg.delta_f / cfg.c * dist_rr_true * n_vec);
    else
        C2_all = zeros(N, S_c); alpha_rr_true = 0; del_rr_true = ones(N, 1);
    end

    if los_vis_true(1)
        A_tx_1k = nc_geometry('wideband_tx', true_dd_uloc(:, 1), tx_off, f_knots, cfg);
        A_rx_1k = nc_geometry('wideband_rx', true_dd_uloc(:, 1), rx_off, f_knots, cfg);
        rx_1_leak_k = (w_rx_ris' * A_rx_1k).';
        H_1_leak = InterpMat * ((A_tx_1k' * W_b) .* rx_1_leak_k);
        del_1_true = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * true_dd_R(1) * n_vec);
    else
        H_1_leak = zeros(N, cfg.U); del_1_true = ones(N, 1);
    end

    if los_est_params.valid
        A_tx_1hk = nc_geometry('wideband_tx', los_est_params.u_loc, tx_off, f_knots, cfg);
        A_rx_1hk = nc_geometry('wideband_rx', los_est_params.u_loc, rx_off, f_knots, cfg);
        H_1_est = InterpMat * ((A_tx_1hk' * W_b) .* (w_rx_ris' * A_rx_1hk).');
        del_1_est = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * los_est_params.R * n_vec);
    end

    win_h = 0.5 * (1 - cos(2 * pi * (0:N-1).' / (N - 1)));
    win_h = win_h / sqrt(mean(win_h.^2));

    dbr = norm(q - pR);
    dist_prior = 2 * (dbr + sph_p2.r_r);
    dist_bins = (0:N-1).' * (cfg.c / cfg.B);
    mask_d = abs(dist_bins - dist_prior) <= max(20.0, 6 * cfg.prior_sigma_m);
    if ~any(mask_d), mask_d = true(N, 1); end

    a_tx_ris0 = nc_geometry('wideband_tx', u_ris_loc, tx_off, cfg.fc, cfg);
    g_ris = a_tx_ris0' * W_b;

    beam_peak_val = zeros(S_c, 1);
    beam_peak_bin = zeros(S_c, 1);
    beam_peak_delta = zeros(S_c, 1);
    beam_peak_snr = zeros(S_c, 1);
    beam_clutter_max = 0.0;
    % Store normalized range spectra inside mask_d for optional 2-frame non-coherent merge
    idx_mask = find(mask_d);
    spec_mask_all = zeros(numel(idx_mask), S_c);

    for s = 1:S_c
        L_b = L_vec(s);
        S_b = levels(randi(4, cfg.U, N * L_b)) + 1j * levels(randi(4, cfg.U, N * L_b));
        Sb1 = reshape(S_b(1, :), N, L_b);
        Sb2 = reshape(S_b(2, :), N, L_b);

        illum_rr = H_ris_all(:, 1) .* Sb1 + H_ris_all(:, 2) .* Sb2;
        Y_rr = alpha_rr_true * (C2_all(:, s) .* del_rr_true) .* illum_rr;

        Y_clut_true = zeros(N, L_b);
        if los_vis_true(1)
            Y_clut_true = true_dd_amp(1) * del_1_true .* (H_1_leak(:, 1) .* Sb1 + H_1_leak(:, 2) .* Sb2);
        end
        Y_clut_res = Y_clut_true;
        if los_est_params.valid
            Y_clut_hat = los_est_params.alpha * del_1_est .* (H_1_est(:, 1) .* Sb1 + H_1_est(:, 2) .* Sb2);
            Y_clut_res = Y_clut_true - Y_clut_hat;
        end

        noise_b = sqrt(cfg.noise_w / 2) * (randn(N, L_b) + 1j * randn(N, L_b));
        Y_b = Y_rr + Y_clut_res + noise_b;

        S_comb = reshape(g_ris * S_b, N, L_b);
        denom_b = sqrt(max(sum(abs(S_comb).^2, 2), realmin));
        y_f = sum(Y_b .* conj(S_comb), 2) ./ denom_b;

        Y_del = sqrt(N) * ifft(y_f .* win_h, N, 1);
        spec = abs(Y_del).^2;
        nfloor = median(spec) / log(2);
        spec_norm = spec / max(nfloor, realmin);
        spec_mask_all(:, s) = spec_norm(idx_mask);

        if s == 1
            y_clut_f = sum(Y_clut_res .* conj(S_comb), 2) ./ denom_b;
            spec_clut = abs(sqrt(N) * ifft(y_clut_f .* win_h, N, 1)).^2;
            beam_clutter_max = max(spec_clut(mask_d));
        end

        spec_m = spec; spec_m(~mask_d) = -inf;
        [pk, b_idx] = max(spec_m);
        b0_loc = b_idx - 1;
        Pl_b = spec(mod(b0_loc - 1, N) + 1);
        Pr_b = spec(mod(b0_loc + 1, N) + 1);
        den_b = Pl_b - 2 * pk + Pr_b;
        db_sub = 0.0;
        if abs(den_b) > eps
            db_sub = max(-0.5, min(0.5, 0.5 * (Pl_b - Pr_b) / den_b));
        end
        beam_peak_val(s) = pk;
        beam_peak_bin(s) = b_idx;
        beam_peak_delta(s) = db_sub;
        beam_peak_snr(s) = pk / max(nfloor, realmin);
    end

    % Build exact same-frame / same-station / same-codebook / same-range-grid metadata
    stage_b_merge_meta = struct( ...
        'q', q(:).', ...
        'prior_t2', scene.prior(2, :), ...
        'codebook', opts.codebook, ...
        'center_offset_deg', c_off, ...
        'idx_mask_first', idx_mask(1), ...
        'idx_mask_last', idx_mask(end), ...
        'idx_mask_len', numel(idx_mask));

    % Optional 2-frame non-coherent power averaging (ONLY if same frame/station/codebook/range-grid!)
    meta_ok = true;
    if opts.enable_nc_merge && isstruct(opts.prior_stage_b_meta) && isfield(opts.prior_stage_b_meta, 'q')
        pm = opts.prior_stage_b_meta;
        meta_ok = (norm(pm.q(:).' - stage_b_merge_meta.q) < 1e-6) ...
               && (norm(pm.prior_t2(:).' - stage_b_merge_meta.prior_t2) < 1e-6) ...
               && strcmp(pm.codebook, stage_b_merge_meta.codebook) ...
               && (norm(pm.center_offset_deg(:).' - stage_b_merge_meta.center_offset_deg) < 1e-6) ...
               && (pm.idx_mask_first == stage_b_merge_meta.idx_mask_first) ...
               && (pm.idx_mask_last == stage_b_merge_meta.idx_mask_last) ...
               && (pm.idx_mask_len == stage_b_merge_meta.idx_mask_len);
        if opts.strict_merge_check && ~meta_ok
            error('ar_rx_observable:merge_meta_mismatch', ...
                '2-frame NC merge rejected: station/prior/codebook/range-grid mismatch.');
        end
    end
    use_nc_merge = opts.enable_nc_merge && meta_ok && ~isempty(opts.prior_stage_b_spec) ...
                   && isequal(size(opts.prior_stage_b_spec), size(spec_mask_all));
    if use_nc_merge
        merged_spec = 0.5 * (opts.prior_stage_b_spec + spec_mask_all);
        [beam_peak_snr, local_b_idx] = max(merged_spec, [], 1);
        beam_peak_snr = beam_peak_snr(:);
        beam_peak_bin = idx_mask(local_b_idx(:));
        beam_peak_val = beam_peak_snr;
        beam_peak_delta = zeros(S_c, 1);
        det_thresh_b = acfg.thresh_stage_b_5x5_nc2_linear;
    else
        if isfield(opts, 'thresh_b_override') && isfinite(opts.thresh_b_override)
            det_thresh_b = opts.thresh_b_override;
        else
            det_thresh_b = acfg.(['thresh_stage_b_', opts.codebook, '_linear']);
        end
    end
    stage_b_snr_map = spec_mask_all;

    [best_snr, s_best] = max(beam_peak_snr);
    rx_coarse_snr_db(2) = 10 * log10(max(best_snr, realmin));
    rx_thresh_margin_t2_db = rx_coarse_snr_db(2) - 10 * log10(det_thresh_b);
    if beam_clutter_max > 0
        audit_peak_to_clutter_db = 10 * log10(beam_peak_val(s_best) / beam_clutter_max);
    else
        audit_peak_to_clutter_db = inf;
    end

    % Observable FOV-edge, peak-to-second-peak & compact 2D spectrum fingerprint (ZERO truth!)
    P_map = reshape(beam_peak_snr, Sc_side, Sc_side);
    [r_b, c_b] = ind2sub([Sc_side, Sc_side], s_best);
    stage_b_peak_at_fov_edge = (r_b == 1) || (r_b == Sc_side) || (c_b == 1) || (c_b == Sc_side);
    [rr_g, cc_g] = ndgrid(1:Sc_side, 1:Sc_side);
    non_nb = (abs(rr_g - r_b) > 1) | (abs(cc_g - c_b) > 1);
    if any(non_nb(:))
        second_pk = max(P_map(non_nb));
        stage_b_p2s_ratio_db = 10 * log10(max(P_map(r_b, c_b), realmin) / max(second_pk, realmin));
    else
        stage_b_p2s_ratio_db = inf;
    end
    P_db_map = round(10 * log10(max(P_map, 1e-3)), 1);
    edge_mask = (rr_g == 1) | (rr_g == Sc_side) | (cc_g == 1) | (cc_g == Sc_side);
    inner_mask = ~edge_mask;
    edge_max_db = max(P_db_map(edge_mask));
    if any(inner_mask(:))
        center_max_db = max(P_db_map(inner_mask));
    else
        center_max_db = edge_max_db;
    end
    P_excess = max(P_map - median(P_map(:)), 0);
    if sum(P_excess(:)) > eps
        dr_cog = sum(sum(P_excess .* (rr_g - (half_idx + 1)))) / (sum(P_excess(:)) * max(half_idx, 1));
        dc_cog = sum(sum(P_excess .* (cc_g - (half_idx + 1)))) / (sum(P_excess(:)) * max(half_idx, 1));
    else
        dr_cog = 0.0; dc_cog = 0.0;
    end
    stage_b_2d_fingerprint = struct( ...
        'codebook', opts.codebook, ...
        'grid_db', P_db_map, ...
        'peak_rc', [r_b, c_b], ...
        'peak_at_fov_edge', logical(stage_b_peak_at_fov_edge), ...
        'peak_snr_db', round(rx_coarse_snr_db(2), 2), ...
        'thresh_db', round(10 * log10(det_thresh_b), 2), ...
        'margin_db', round(rx_thresh_margin_t2_db, 2), ...
        'p2s_ratio_db', round(stage_b_p2s_ratio_db, 2), ...
        'center_max_db', round(center_max_db, 1), ...
        'edge_max_db', round(edge_max_db, 1), ...
        'edge_minus_center_db', round(edge_max_db - center_max_db, 2), ...
        'cog_dr_dc', [round(dr_cog, 3), round(dc_cog, 3)], ...
        'peak_offset_deg', [round(beam_th(s_best) - sph_p2.th_r, 2), round(beam_ph(s_best) - sph_p2.ph_r, 2)], ...
        'used_nc_merge', logical(use_nc_merge));

    if best_snr > det_thresh_b
        b0 = (beam_peak_bin(s_best) - 1) + beam_peak_delta(s_best);
        rr_hat = max(cfg.far_field_min_m * 0.5, 0.5 * (b0 * (cfg.c / cfg.B)) - dbr);
        r_rng = max(1, r_b - 1) : min(Sc_side, r_b + 1);
        c_rng = max(1, c_b - 1) : min(Sc_side, c_b + 1);
        W_loc = sqrt(max(P_map(r_rng, c_rng), 0));
        W_loc(W_loc < 0.20 * max(W_loc(:))) = 0;
        th_grid = reshape(beam_th, Sc_side, Sc_side);
        ph_grid = reshape(beam_ph, Sc_side, Sc_side);
        th_hat = sum(sum(W_loc .* th_grid(r_rng, c_rng))) / max(sum(W_loc(:)), eps);
        ph_hat = sum(sum(W_loc .* ph_grid(r_rng, c_rng))) / max(sum(W_loc(:)), eps);

        pos2_hat = nc_geometry('from_ris_sph', rr_hat, max(1, min(179, th_hat)), ph_hat, pR);
        % Acceptance cone widens proportionally with codebook nominal FOV!
        max_accept_err = max(15.0, 2.0 * rr_hat * sind(cb.nominal_edge_deg) + 6.0);
        if norm(pos2_hat - scene.prior(2, :).') <= max_accept_err
            locked(2) = true;
            capture_status{2} = 'locked';
            capture_source{2} = 'stage_b_rr';
            coarse_pos(2, :) = pos2_hat.';
        end
    end
end

out = struct();
out.coarse_pos = coarse_pos;
out.locked = locked;
out.capture_status = capture_status;
out.capture_source = capture_source;
out.rx_coarse_snr_db = rx_coarse_snr_db;
out.rx_thresh_margin_t2_db = rx_thresh_margin_t2_db;
out.stage_b_ran = stage_b_ran;
out.stage_b_codebook = opts.codebook;
out.stage_b_peak_at_fov_edge = stage_b_peak_at_fov_edge;
out.stage_b_p2s_ratio_db = stage_b_p2s_ratio_db;
out.stage_b_worst_comm_sinr_fc_db = stage_b_worst_comm_sinr_fc_db;
out.stage_b_snr_map = stage_b_snr_map;
out.stage_b_merge_meta = stage_b_merge_meta;
out.stage_b_2d_fingerprint = stage_b_2d_fingerprint;
out.los_est_params = los_est_params;
out.emitted_coarse_symbols = emitted_coarse_symbols;
out.rx_seconds = toc(t_rx0);

% Strictly separated post-hoc audit fields (NEVER exposed to any policy!)
out.audit_only = struct( ...
    'los_vis_true', los_vis_true, ...
    'rr_vis_t2_true', rr_vis_t2_true, ...
    'beam_misaligned', audit_beam_misaligned, ...
    'peak_to_clutter_db', audit_peak_to_clutter_db, ...
    'coarse_err_m', vecnorm(coarse_pos - scene.targets, 2, 2));
end

function out = run_fine_observable(q, scene, coarse_out, design_eval, rcs_true, rcs_design, tx_seed, acfg, opts)
% Purely-observable fine stage:
%   - Re-centers fine RIS beams ONLY using capture_source{2} == 'stage_b_rr' and rcs_design!
%   - Routes DD vs RR estimation STRICTLY by capture_source (ZERO los_vis_true / rr_vis_t2_true!).
%   - Environment truth is used ONLY to synthesize the physical received echo waveform!
if nargin < 9, opts = struct(); end
if ~isfield(opts, 'use_ris'), opts.use_ris = true; end
if ~isfield(opts, 'run_recenter'), opts.run_recenter = true; end

t_f0 = tic;
cfg = acfg.base_cfg;
q = q(:); pR = cfg.ris_pos(:);
rot = nc_geometry('world_to_local');
tx_off = nc_geometry('tx_offsets', cfg);
rx_off = nc_geometry('rx_offsets', cfg);
N = cfg.N; S = cfg.S_fine; L_s = cfg.K_fine / S;
n_vec = (0:N-1).';

coarse_pos = coarse_out.coarse_pos;
capture_source = coarse_out.capture_source;
fine_pos = coarse_pos;
fine_ran = false(cfg.Q, 1);
fine_rr_norm_residual = nan;
audit_rr_win_ret_db = nan;
emitted_fine_symbols = 0;
recenter_opt_seconds = 0.0;
ang_cond_t2_after = design_eval.ang_cond_t2;

any_locked = any(coarse_out.locked);
if ~any_locked
    out = pack_fine_out(fine_pos, fine_ran, fine_rr_norm_residual, emitted_fine_symbols, ...
        toc(t_f0), recenter_opt_seconds, ang_cond_t2_after, audit_rr_win_ret_db, scene);
    return;
end

% Re-center fine 8-config RIS beams using ONLY observable capture_source & rcs_design!
ev_fine = design_eval;
if opts.use_ris && opts.run_recenter && strcmp(capture_source{2}, 'stage_b_rr')
    t_rc = tic;
    ev_tmp = nc_optimizer('eval_point', q, coarse_pos, scene.users, rcs_design, true, 'proposed', cfg);
    if ev_tmp.feasible
        ev_fine = ev_tmp;
        cfg_q = cfg; cfg_q.ris_grad_iters = 4;
        ev_tmp_opt = nc_optimizer('solve_method', 'FixedOpt_RIS', ...
            struct('prior', coarse_pos, 'users', scene.users, 'seed', scene.seed), ...
            rcs_design, struct('q_ris', q), cfg_q);
        if ev_tmp_opt.eval.feasible
            ev_fine = ev_tmp_opt.eval;
        end
    end
    recenter_opt_seconds = toc(t_rc);
    ang_cond_t2_after = ev_fine.ang_cond_t2;
end

emitted_fine_symbols = cfg.K_fine; % 256 shared fine symbols
K_k = 16;
x_cheb = -cos(pi * (0:K_k-1).' / (K_k - 1));
n_knots = 0.5 * (x_cheb + 1) * (N - 1);
f_knots = cfg.fref + n_knots(:).' * cfg.delta_f;
x_all = 2 * ((0:N-1).' / (N - 1)) - 1;
InterpMat = cos((0:K_k-1) .* acos(x_all)) / cos((0:K_k-1) .* acos(x_cheb));

W_cell = ev_fine.W_cell;
theta_mat = ev_fine.theta_mat;

rng(tx_seed, 'twister');
levels = [-3 -1 1 3] / sqrt(10);
sym_cells = cell(S, 1);
for s = 1:S
    sym_cells{s} = levels(randi(4, cfg.U, N * L_s)) + 1j * levels(randi(4, cfg.U, N * L_s));
end

% Environment ground-truth geometry (ONLY for synthesizing authentic received echoes!)
los_vis_true = coarse_out.audit_only.los_vis_true;
rr_vis_t2_true = coarse_out.audit_only.rr_vis_t2_true;
if numel(rcs_true) == 1
    rcs_true_vec = repmat(double(rcs_true), cfg.Q, 1);
else
    rcs_true_vec = double(rcs_true(:));
    assert(numel(rcs_true_vec) == cfg.Q, 'rcs_true must be scalar or length-Q vector');
end

true_dd_R = zeros(cfg.Q, 1);
true_dd_uloc = zeros(3, cfg.Q);
true_dd_amp = zeros(cfg.Q, 1);
for t = 1:cfg.Q
    dvec = scene.targets(t, :).' - q;
    true_dd_R(t) = norm(dvec);
    true_dd_uloc(:, t) = rot * (dvec / max(true_dd_R(t), eps));
    if los_vis_true(t)
        true_dd_amp(t) = sqrt(cfg.power_w * rcs_true_vec(t) * scene.rel_rcs(t)) * cfg.lambda / ((4*pi)^1.5 * true_dd_R(t)^2) ...
                         * exp(1j * scene.scatter_phase(t));
    end
end

% ---- 1. DD Fine Branch: Routed STRICTLY by capture_source{t} == 'stage_a_dd' ----
for t = 1:cfg.Q
    if ~strcmp(capture_source{t}, 'stage_a_dd')
        continue;
    end
    d_init = coarse_pos(t, :).' - q;
    R_init = norm(d_init);
    u_init_loc = rot * (d_init / max(R_init, eps));
    w_rx_t = nc_geometry('wideband_rx', u_init_loc, rx_off, cfg.fc, cfg);
    w_rx_t = w_rx_t / norm(w_rx_t);

    A_tx_k = nc_geometry('wideband_tx', true_dd_uloc(:, t), tx_off, f_knots, cfg);
    A_rx_k = nc_geometry('wideband_rx', true_dd_uloc(:, t), rx_off, f_knots, cfg);
    rx_g_k = (w_rx_t' * A_rx_k).';
    del_t = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * true_dd_R(t) * n_vec);

    y_acc = zeros(N, 1);
    snap_rx = zeros(cfg.Mr, 1);
    n_sub = round(linspace(1, N, 512)).';
    f_sub = cfg.fref + (n_sub - 1) * cfg.delta_f;
    A_tx_sub = nc_geometry('wideband_tx', true_dd_uloc(:, t), tx_off, f_sub, cfg);
    A_rx_sub = nc_geometry('wideband_rx', true_dd_uloc(:, t), rx_off, f_sub, cfg);
    del_sub = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * true_dd_R(t) * (n_sub - 1));
    del_foc = exp(+1j * 4 * pi * cfg.delta_f / cfg.c * R_init * (n_sub - 1));
    a_tx_p0 = nc_geometry('wideband_tx', u_init_loc, tx_off, cfg.fc, cfg);

    for s = 1:S
        Ws = W_cell{s};
        Ss = sym_cells{s};
        S1 = reshape(Ss(1, :), N, L_s);
        S2 = reshape(Ss(2, :), N, L_s);
        if los_vis_true(t)
            H_t = InterpMat * ((A_tx_k' * Ws) .* rx_g_k);
            Y_clean = true_dd_amp(t) * del_t .* (H_t(:, 1) .* S1 + H_t(:, 2) .* S2);
        else
            Y_clean = zeros(N, L_s);
        end
        Y_s = Y_clean + sqrt(cfg.noise_w / 2) * (randn(N, L_s) + 1j * randn(N, L_s));

        g_p = a_tx_p0' * Ws;
        Sc = reshape(g_p * Ss, N, L_s);
        den = sqrt(max(sum(abs(Sc).^2, 2), realmin));
        y_acc = y_acc + (sum(Y_s .* conj(Sc), 2) ./ den) / sqrt(S);

        if los_vis_true(t)
            G_tx_sub = A_tx_sub' * Ws;
            ill_sub = G_tx_sub(:, 1) .* S1(n_sub, :) + G_tx_sub(:, 2) .* S2(n_sub, :);
            w_sub = conj(Sc(n_sub, :)) ./ den(n_sub) .* del_foc;
            c_sub = true_dd_amp(t) * sum(ill_sub .* del_sub .* w_sub, 2);
            snap_rx = snap_rx + (A_rx_sub * c_sub) / sqrt(numel(n_sub) * S);
        end
    end
    snap_rx = snap_rx + sqrt(cfg.noise_w / 2) * (randn(cfg.Mr, 1) + 1j * randn(cfg.Mr, 1));

    win_h = 0.5 * (1 - cos(2 * pi * (0:N-1).' / (N - 1)));
    win_h = win_h / sqrt(mean(win_h.^2));
    spec = abs(sqrt(N) * ifft(y_acc .* win_h, N, 1)).^2;
    r_bins = (0:N-1).' * (cfg.c / (2 * cfg.B));
    mask = abs(r_bins - R_init) <= 2.0;
    spec_m = spec; spec_m(~mask) = -inf;
    [pk, pk_idx] = max(spec_m);
    b0 = pk_idx - 1;
    Pl = spec(mod(b0 - 1, N) + 1); Pr = spec(mod(b0 + 1, N) + 1);
    den_p = Pl - 2*pk + Pr;
    db = 0; if abs(den_p) > eps, db = max(-0.5, min(0.5, 0.5 * (Pl - Pr) / den_p)); end
    R_fine = (b0 + db) * (cfg.c / (2 * cfg.B));

    p_ang = struct('Mx', cfg.Mx, 'My', cfg.My, 'd', cfg.d, 'lambda', cfg.lambda);
    [ang_fine, ~] = coarse_array_angles({snap_rx}, p_ang);
    th_f = ang_fine(1, 1); ph_f = ang_fine(1, 2);
    u_loc_f = [sind(th_f)*cosd(ph_f); sind(th_f)*sind(ph_f); cosd(th_f)];
    fine_pos(t, :) = (q + R_fine * (rot.' * u_loc_f)).';
    fine_ran(t) = true;
end

% ---- 2. RR Fine Branch: Routed STRICTLY by capture_source{2} == 'stage_b_rr' ----
if opts.use_ris && strcmp(capture_source{2}, 'stage_b_rr')
    u_ris_loc = rot * ((pR - q) / max(norm(pR - q), eps));
    w_rx_ris = nc_geometry('wideband_rx', u_ris_loc, rx_off, cfg.fc, cfg);
    w_rx_ris = w_rx_ris / norm(w_rx_ris);

    A_tx_ris_k = nc_geometry('wideband_tx', u_ris_loc, tx_off, f_knots, cfg);
    A_rx_ris_k = nc_geometry('wideband_rx', u_ris_loc, rx_off, f_knots, cfg);
    rx_ris_g_k = (w_rx_ris' * A_rx_ris_k).';

    if rr_vis_t2_true
        wb_true_k = nc_geometry('wideband_ris', q, scene.targets(2, :).', theta_mat, f_knots, cfg);
        C2_all = InterpMat * (wb_true_k.c.^2).';
        alpha_rr_true = sqrt(cfg.power_w * rcs_true_vec(2) * scene.rel_rcs(2)) * cfg.lambda / ((4*pi)^1.5) ...
                        * exp(1j * scene.scatter_phase(2));
        dist_rr_true = 2 * (wb_true_k.dbr + wb_true_k.rr);
        del_rr_true = exp(-1j * 2 * pi * cfg.delta_f / cfg.c * dist_rr_true * n_vec);
    else
        C2_all = zeros(N, S); alpha_rr_true = 0; del_rr_true = ones(N, 1);
    end

    if los_vis_true(1)
        A_tx_1k = nc_geometry('wideband_tx', true_dd_uloc(:, 1), tx_off, f_knots, cfg);
        A_rx_1k = nc_geometry('wideband_rx', true_dd_uloc(:, 1), rx_off, f_knots, cfg);
        rx_1_leak_k = (w_rx_ris' * A_rx_1k).';
        del_1_true = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * true_dd_R(1) * n_vec);
    end
    los1_ok = coarse_out.los_est_params.valid;
    if los1_ok
        A_tx_1hk = nc_geometry('wideband_tx', coarse_out.los_est_params.u_loc, tx_off, f_knots, cfg);
        A_rx_1hk = nc_geometry('wideband_rx', coarse_out.los_est_params.u_loc, rx_off, f_knots, cfg);
        rx_1h_leak_k = (w_rx_ris' * A_rx_1hk).';
        del_1_est = exp(-1j * 4 * pi * cfg.delta_f / cfg.c * coarse_out.los_est_params.R * n_vec);
    end

    sph_c2 = nc_geometry('ris_spherical', coarse_pos(2, :).', pR);
    dist_c2 = 2 * (norm(q - pR) + sph_c2.r_r);
    b0_c2 = round(dist_c2 * cfg.delta_f / cfg.c * N);
    win_bins = b0_c2 + (-cfg.delay_half_bins : cfg.delay_half_bins);
    idx_w = mod(win_bins(:), N) + 1;

    Y_win = zeros(numel(win_bins), S);
    tx_eff_k = zeros(S, K_k);
    clean_tot_pow = 0; clean_win_pow = 0;
    a_tx_ris0 = nc_geometry('wideband_tx', u_ris_loc, tx_off, cfg.fc, cfg);

    for s = 1:S
        Ws = W_cell{s};
        Ss = sym_cells{s};
        S1 = reshape(Ss(1, :), N, L_s);
        S2 = reshape(Ss(2, :), N, L_s);

        H_ris_s = InterpMat * ((A_tx_ris_k' * Ws) .* rx_ris_g_k);
        Y_rr_s = alpha_rr_true * (C2_all(:, s) .* del_rr_true) .* (H_ris_s(:, 1) .* S1 + H_ris_s(:, 2) .* S2);

        Y_clut_s = zeros(N, L_s);
        if los_vis_true(1)
            H_1l = InterpMat * ((A_tx_1k' * Ws) .* rx_1_leak_k);
            Y_clut_s = true_dd_amp(1) * del_1_true .* (H_1l(:, 1) .* S1 + H_1l(:, 2) .* S2);
            if los1_ok
                H_1e = InterpMat * ((A_tx_1hk' * Ws) .* rx_1h_leak_k);
                Y_clut_s = Y_clut_s - coarse_out.los_est_params.alpha * del_1_est ...
                           .* (H_1e(:, 1) .* S1 + H_1e(:, 2) .* S2);
            end
        end

        noise_s = sqrt(cfg.noise_w / 2) * (randn(N, L_s) + 1j * randn(N, L_s));
        Y_s = Y_rr_s + Y_clut_s + noise_s;

        g_ris = a_tx_ris0' * Ws;
        Sc = reshape(g_ris * Ss, N, L_s);
        den_s = sqrt(max(sum(abs(Sc).^2, 2), realmin));
        y_f = sum(Y_s .* conj(Sc), 2) ./ den_s;

        G_tx_k = (A_tx_ris_k' * Ws) .* rx_ris_g_k;
        emp_scale = mean(den_s) / max(norm(g_ris), eps);
        tx_eff_k(s, :) = (emp_scale * (G_tx_k * (g_ris' / max(norm(g_ris), eps)))).';

        Y_del = sqrt(N) * ifft(y_f, N, 1);
        Y_win(:, s) = Y_del(idx_w);

        y_rr_f = sum(Y_rr_s .* conj(Sc), 2) ./ den_s;
        Y_rr_del = sqrt(N) * ifft(y_rr_f, N, 1);
        clean_tot_pow = clean_tot_pow + sum(abs(Y_rr_del).^2);
        clean_win_pow = clean_win_pow + sum(abs(Y_rr_del(idx_w)).^2);
    end
    if clean_tot_pow > 0
        audit_rr_win_ret_db = 10 * log10(max(clean_win_pow, realmin) / clean_tot_pow);
    end

    [est2, rr_est_info] = nc_rr_fine_estimator(Y_win, win_bins, q, coarse_pos(2, :).', ...
        W_cell, theta_mat, tx_eff_k, cfg);
    fine_pos(2, :) = est2.';
    fine_ran(2) = true;
    fine_rr_norm_residual = rr_est_info.final_cost / max(rr_est_info.norm_y2, eps);
end

out = pack_fine_out(fine_pos, fine_ran, fine_rr_norm_residual, emitted_fine_symbols, ...
    toc(t_f0), recenter_opt_seconds, ang_cond_t2_after, audit_rr_win_ret_db, scene);
end

function out = pack_fine_out(fine_pos, fine_ran, norm_res, emitted_sym, rx_s, rc_s, ang_cond, ret_db, scene)
out = struct();
out.fine_pos = fine_pos;
out.fine_ran = fine_ran;
out.fine_rr_norm_residual = norm_res;
out.emitted_fine_symbols = emitted_sym;
out.rx_seconds = rx_s;
out.recenter_opt_seconds = rc_s;
out.ang_cond_t2_after = ang_cond;
out.audit_only = struct( ...
    'rr_win_retention_db', ret_db, ...
    'fine_err_m', vecnorm(fine_pos - scene.targets, 2, 2));
end

function worst_sinr_db = eval_stage_b_comm_sinr_fc(q, users, W_b, theta_cb, cfg)
% Audits center-frequency fc worst communication SINR across all S_c Stage-B RIS scan beams.
q = q(:); pR = cfg.ris_pos(:);
rot = nc_geometry('world_to_local');
tx_off = nc_geometry('tx_offsets', cfg);
U = cfg.U; S_c = size(theta_cb, 2);
% Direct BS -> User channels at fc
H_dir = zeros(U, cfg.Nt);
for u = 1:U
    du = users(u, :).' - q;
    Ru = norm(du);
    u_loc = rot * (du / max(Ru, eps));
    a_tx = nc_geometry('wideband_tx', u_loc, tx_off, cfg.fc, cfg);
    g_u = cfg.lambda / (4 * pi * Ru) * exp(-1j * 2 * pi * Ru / cfg.lambda);
    H_dir(u, :) = (g_u * a_tx).';
end
% Cascaded BS -> RIS -> User channels at fc across S_c scan beams
ris_vis = ~nc_geometry('blocked', q, pR, cfg.buildings);
u_ris_loc = rot * ((pR - q) / max(norm(pR - q), eps));
a_tx_ris = nc_geometry('wideband_tx', u_ris_loc, tx_off, cfg.fc, cfg);
c_u_all = zeros(U, S_c);
if ris_vis
    for u = 1:U
        if ~nc_geometry('blocked', pR, users(u, :).', cfg.buildings)
            wb_u = nc_geometry('wideband_ris', q, users(u, :).', theta_cb, cfg.fc, cfg);
            c_u_all(u, :) = wb_u.c;
        end
    end
end
worst_sinr_db = inf;
for s = 1:S_c
    H_eff = H_dir;
    for u = 1:U
        if c_u_all(u, s) ~= 0
            H_eff(u, :) = H_eff(u, :) + (c_u_all(u, s) * a_tx_ris).';
        end
    end
    HW = H_eff * W_b;
    for u = 1:U
        sig = cfg.power_w * abs(HW(u, u))^2;
        interf = cfg.power_w * (sum(abs(HW(u, :)).^2) - abs(HW(u, u))^2);
        sinr_lin = sig / max(interf + cfg.noise_w, realmin);
        worst_sinr_db = min(worst_sinr_db, 10 * log10(max(sinr_lin, realmin)));
    end
end
end

function cal = calibrate_noise_thresholds(acfg, n_trials)
% Pure-noise Monte Carlo calibration of Stage-B search-window false-alarm statistics
% for: (1) 5x5 single-frame, (2) 7x7 single-frame, (3) 5x5 conditional 2-frame non-coherent merge.
if nargin < 2, n_trials = acfg.cal_mc_trials; end
cfg = acfg.base_cfg;
N = cfg.N;
% Number of range bins in Stage-B search mask (+/- 20 m -> 40 m / (c/B) ~ 203 bins)
bin_spacing = cfg.c / cfg.B;
n_mask = round(40.0 / bin_spacing) + 1;

rng(acfg.seed_noise_cal, 'twister');
% Under unit-normalized Hann-windowed unitary IFFT of white complex Gaussian noise,
% each range bin power normalized by true noise variance follows Exp(1) with slight Hann correlation
% between adjacent bins (effective independent bins ~ n_mask / 1.5). We simulate EXACT Hann-windowed
% N-point unitary IFFT on random noise vectors for exact empirical statistics!
win_h = 0.5 * (1 - cos(2 * pi * (0:N-1).' / (N - 1)));
win_h = win_h / sqrt(mean(win_h.^2));
idx_m = 1001 : (1000 + n_mask);

max_5x5_f1 = zeros(n_trials, 1);
max_5x5_nc2 = zeros(n_trials, 1);
max_7x7_f1 = zeros(n_trials, 1);

for tr = 1:n_trials
    % 25 beams frame 1 & frame 2
    S1 = zeros(n_mask, 25);
    S2 = zeros(n_mask, 25);
    for b = 1:25
        zf1 = (randn(N, 1) + 1j * randn(N, 1)) / sqrt(2);
        sp1 = abs(sqrt(N) * ifft(zf1 .* win_h, N, 1)).^2;
        nf1 = median(sp1) / log(2);
        S1(:, b) = sp1(idx_m) / max(nf1, realmin);

        zf2 = (randn(N, 1) + 1j * randn(N, 1)) / sqrt(2);
        sp2 = abs(sqrt(N) * ifft(zf2 .* win_h, N, 1)).^2;
        nf2 = median(sp2) / log(2);
        S2(:, b) = sp2(idx_m) / max(nf2, realmin);
    end
    max_5x5_f1(tr) = max(S1(:));
    max_5x5_nc2(tr) = max(0.5 * (S1(:) + S2(:)));

    % 49 beams single frame (note: after matched-filter normalization denom_b, 3-sym and 4-sym
    % noise spectra both have identical white complex Gaussian distribution!)
    pk49 = 0;
    for b = 1:49
        zf = (randn(N, 1) + 1j * randn(N, 1)) / sqrt(2);
        sp = abs(sqrt(N) * ifft(zf .* win_h, N, 1)).^2;
        nf = median(sp) / log(2);
        pk49 = max(pk49, max(sp(idx_m)) / max(nf, realmin));
    end
    max_7x7_f1(tr) = pk49;
end

% Also compute exact analytical union thresholds accounting for BOTH beams AND effective range bins
n_eff_bins = n_mask / 1.5; % Hann ENBW = 1.5 bins
t5_old = acfg.codebooks.grid5x5.analytical_thresh_linear; % 17.034 (12.31 dB)
t7_old = acfg.codebooks.grid7x7.analytical_thresh_linear; % 17.707 (12.48 dB)
t5_full = -log(cfg.pfa_target / (25 * n_eff_bins));        % ~21.95 (13.41 dB)
t7_full = -log(cfg.pfa_target / (49 * n_eff_bins));        % ~22.62 (13.55 dB)
% Solve (1 + 2t)*exp(-2t) = pfa / (25 * n_eff_bins) for 2-frame Erlang-2 full union threshold
target_tail = cfg.pfa_target / (25 * n_eff_bins);
t5_nc2_full = fzero(@(t) (1 + 2*t)*exp(-2*t) - target_tail, [5, 30]);

cal = struct();
cal.n_trials = n_trials;
cal.n_mask_bins = n_mask;
cal.n_eff_bins = n_eff_bins;
cal.old_5x5_thresh_db = 10 * log10(t5_old);
cal.old_7x7_thresh_db = 10 * log10(t7_old);
cal.emp_pfa_5x5_at_old_thresh = mean(max_5x5_f1 > t5_old);
cal.emp_pfa_7x7_at_old_thresh = mean(max_7x7_f1 > t7_old);
cal.emp_p99_5x5_db = 10 * log10(prctile(max_5x5_f1, 99));
cal.emp_p99_7x7_db = 10 * log10(prctile(max_7x7_f1, 99));
cal.emp_p99_5x5_nc2_db = 10 * log10(prctile(max_5x5_nc2, 99));
cal.emp_max_5x5_db = 10 * log10(max(max_5x5_f1));
cal.emp_max_7x7_db = 10 * log10(max(max_7x7_f1));
cal.emp_max_5x5_nc2_db = 10 * log10(max(max_5x5_nc2));
cal.calibrated_5x5_linear = t5_full;
cal.calibrated_5x5_db = 10 * log10(t5_full);
cal.calibrated_7x7_linear = t7_full;
cal.calibrated_7x7_db = 10 * log10(t7_full);
cal.calibrated_5x5_nc2_linear = t5_nc2_full;
cal.calibrated_5x5_nc2_db = 10 * log10(t5_nc2_full);
cal.emp_pfa_5x5_at_cal = mean(max_5x5_f1 > t5_full);
cal.emp_pfa_7x7_at_cal = mean(max_7x7_f1 > t7_full);
cal.emp_pfa_5x5_nc2_at_cal = mean(max_5x5_nc2 > t5_nc2_full);
cal.emp_pfa_2stage_miss_then_nc2_at_cal = mean((max_5x5_f1 <= t5_full) & (max_5x5_nc2 > t5_nc2_full));
cal.emp_pfa_2stage_total_nc2_at_cal = mean((max_5x5_f1 > t5_full) | (max_5x5_nc2 > t5_nc2_full));
cal.emp_pfa_2stage_miss_then_7x7_at_cal = mean((max_5x5_f1 <= t5_full) & (max_7x7_f1 > t7_full));
end
