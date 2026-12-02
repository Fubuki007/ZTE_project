function acfg = ar_config(profile)
% AR_CONFIG  Configuration for Physics-Guardrailed Agentic AI-RAN (Proposal v1.1).
% Wraps frozen nc_config('full') WITHOUT modifying any file under code/uav/nlos_crb/.
if nargin < 1, profile = 'full'; end

% Ensure frozen nlos_crb and stage-3 shared utilities are on MATLAB path
this_dir = fileparts(mfilename('fullpath'));
nlos_dir = fullfile(fileparts(this_dir), 'nlos_crb');
stage3_dir = fileparts(fileparts(this_dir));
if isempty(which('nc_config'))
    addpath(nlos_dir);
end
if isempty(which('coarse_array_angles'))
    addpath(stage3_dir);
end

acfg = struct();
acfg.profile = profile;
acfg.frozen_release = '691743ee8ef239e5aeeefa2adb03b5379b5abb5a';
acfg.base_cfg = nc_config('full');

% Independent fresh benchmark seeds (distinct from 20261124)
acfg.seed_track_a = 20261129;
acfg.seed_track_b = 20261201;
acfg.seed_noise_cal = 20261205;
acfg.bootstrap_seed = 20261209;
acfg.bootstrap_repeats = 4000;

% Decoupled shared design parameters (known to ALL practical policies; NEVER rcs_true!)
acfg.rcs_design_nominal = 30.0;
acfg.sigma_prior_design = 2.0;

% Resource & flight budget defaults
acfg.symbols_stage_a = acfg.base_cfg.K_coarse_los;   % 81
acfg.symbols_stage_b = acfg.base_cfg.K_coarse_nlos;  % 175
acfg.symbols_fine = acfg.base_cfg.K_fine;            % 256
acfg.symbols_per_cpi = acfg.symbols_stage_a + acfg.symbols_stage_b + acfg.symbols_fine; % 512
acfg.max_cpi_default = 2;
acfg.max_symbols_default = acfg.max_cpi_default * acfg.symbols_per_cpi; % 1024

% UAV propulsion model (consistent with audited A5 ablation: 10 m/s, 160 W, hover 185 W)
acfg.uav_speed_mps = 10.0;
acfg.uav_fly_power_w = 160.0;
acfg.uav_hover_power_w = 185.0;
acfg.uav_init_pos = [-10.0; 0.0; 18.0]; % Nominal neutral avenue patrol start point
acfg.max_reloc_energy_kj_default = 2.0;

% Exact deterministic integer symbol allocation tables (strictly summing to 175!)
acfg.codebooks = struct();
acfg.codebooks.grid5x5 = build_codebook_spec(5, acfg.symbols_stage_b, acfg.base_cfg.coarse_beam_step_deg, acfg.base_cfg.pfa_target);
acfg.codebooks.grid7x7 = build_codebook_spec(7, acfg.symbols_stage_b, acfg.base_cfg.coarse_beam_step_deg, acfg.base_cfg.pfa_target);
acfg.codebooks.grid3x3 = build_codebook_spec(3, acfg.symbols_stage_b, acfg.base_cfg.coarse_beam_step_deg, acfg.base_cfg.pfa_target);

% Empirical pure-noise calibrated thresholds (default to analytical; updated by Gate 1 calibration)
acfg.thresh_stage_b_5x5_linear = acfg.codebooks.grid5x5.analytical_thresh_linear; % 17.034 (12.31 dB)
acfg.thresh_stage_b_7x7_linear = acfg.codebooks.grid7x7.analytical_thresh_linear; % 17.707 (12.48 dB)
acfg.thresh_stage_b_3x3_linear = acfg.codebooks.grid3x3.analytical_thresh_linear; % 16.013 (12.04 dB)
% Two-frame non-coherent average Erlang-2 exact analytical reference: (1+2t)exp(-2t) = 1e-6/25 -> t = 10.175 (10.08 dB)
acfg.thresh_stage_b_5x5_nc2_linear = 10.1753;

% Archived Gate 4 2,000-trial pure-noise calibrated thresholds (noise_calibration.json, P_fa = 0)
acfg.archived_cal_5x5_linear = 21.947041268568526;     % 13.4138 dB
acfg.archived_cal_7x7_linear = 22.619985741810954;     % 13.5449 dB
acfg.archived_cal_5x5_nc2_linear = 12.60665425435818;  % 11.0060 dB

% Multi-frame dynamic tracking v2.1 defaults (offline policy comparison, physical flight advance)
acfg.mt = struct();
acfg.mt.seed_base = 20261215;
acfg.mt.num_frames = 8;                % T = 8 CPIs (t = 0.0..2.8 s, 8 slots = 3.2 s)
acfg.mt.dt_s = 0.4;                    % 0.4 s inter-CPI interval
acfg.mt.max_symbols_pool = 4800;       % Shared exact-deduction symbol pool across all 8 CPIs
acfg.mt.max_reloc_energy_kj = 1.0;     % Shared UAV flight energy (= 62.5 m at 160 W / 10 m/s)
acfg.mt.uav_step_max_m = acfg.uav_speed_mps * acfg.mt.dt_s; % 4.0 m max physical travel per 0.4 s
acfg.mt.gamma_main_db = 10.0;          % Main benchmark fixed 10 dB
acfg.mt.gamma_relax_db = 8.0;          % Optional ablation only (allow_comm_relax = false by default)
acfg.mt.allow_comm_relax_default = false;
acfg.mt.kf_q_accel = 2.2;              % Process acceleration std (m/s^2) for CV Kalman filter
acfg.mt.kf_r_fine_m = 0.20;            % Fine measurement std (m) when 256-sym fine runs
acfg.mt.kf_r_coarse_m = 1.60;          % Coarse measurement std (m) when fine is skipped due to budget
acfg.mt.kf_init_pos_std_m = 1.2;
acfg.mt.kf_init_vel_std_mps = 1.5;

% Strictly whitelisted policy-readable telemetry keys (Gate 1 zero-truth-leakage assertion)
acfg.policy_readable_whitelist = { ...
    'comm_feasible', 'min_sinr_db', 'max_pow_frac', 'd_br_m', 'sensing_pow_frac_stage_b', ...
    't2_via_ris_design', 'corner_div_5pt', 'pred_c2_snr_t1_db', 'pred_c2_snr_t2_db', ...
    'pred_peb_m', 'ang_cond_t2_design', 'stage_b_worst_comm_sinr_fc_db', ...
    'capture_status_t1', 'capture_status_t2', 'capture_source_t1', 'capture_source_t2', ...
    'rx_coarse_snr_t1_db', 'rx_coarse_snr_t2_db', 'rx_thresh_margin_t2_db', ...
    'stage_b_ran', 'stage_b_codebook', 'stage_b_peak_at_fov_edge', 'stage_b_p2s_ratio_db', ...
    'fine_ran_t1', 'fine_ran_t2', 'fine_rr_norm_residual', ...
    'emitted_coarse_symbols', 'emitted_fine_symbols', 'emitted_total_symbols', ...
    'opt_seconds', 'rx_seconds', 'reloc_dist_m', 'reloc_energy_kj', 'q'};

if strcmp(profile, 'smoke')
    acfg.cal_mc_trials = 200;
else
    acfg.cal_mc_trials = 1000;
end
end

function spec = build_codebook_spec(side, total_sym, step_deg, pfa_target)
S = side * side;
half_idx = (side - 1) / 2;
grid_1d = (-half_idx : 1 : half_idx) * step_deg;
[g_r, g_c] = ndgrid(-half_idx : 1 : half_idx, -half_idx : 1 : half_idx);
% Deterministic center-priority ring ranking: lower L-inf ring, then L2 radius, then row/col
ring = max(abs(g_r(:)), abs(g_c(:)));
rad2 = g_r(:).^2 + g_c(:).^2;
rank_key = [ring, rad2, abs(g_r(:)), abs(g_c(:)), g_r(:), g_c(:)];
[~, ord] = sortrows(rank_key);

base_L = floor(total_sym / S);
rem_sym = total_sym - base_L * S;
L_vec = repmat(base_L, S, 1);
if rem_sym > 0
    L_vec(ord(1:rem_sym)) = base_L + 1;
end
assert(sum(L_vec) == total_sym, 'Integer symbol ledger mismatch for %dx%d', side, side);

spec = struct();
spec.name = sprintf('%dx%d', side, side);
spec.side = side;
spec.num_beams = S;
spec.step_deg = step_deg;
spec.outer_center_deg = half_idx * step_deg;
spec.nominal_edge_deg = (half_idx + 0.5) * step_deg;
spec.L_vec = L_vec;
spec.total_symbols = total_sym;
spec.n_hi_beams = sum(L_vec == base_L + 1);
spec.n_lo_beams = sum(L_vec == base_L);
spec.L_hi = base_L + double(rem_sym > 0);
spec.L_lo = base_L;
spec.analytical_thresh_linear = -log(pfa_target / S);
spec.analytical_thresh_db = 10 * log10(spec.analytical_thresh_linear);
end
