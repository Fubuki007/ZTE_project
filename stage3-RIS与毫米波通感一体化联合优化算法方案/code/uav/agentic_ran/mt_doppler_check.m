function report = mt_doppler_check(acfg)
% MT_DOPPLER_CHECK  Quantifies Doppler coherent integration loss across target speeds
% for the 28 GHz wideband OFDM fine stage (8 RIS configs x 32 sym = 256 sym, Ts = 8.933 us)
% and coarse stage (7 sym/beam = 62.5 us). Used in Gate 2 to bound the within-CPI
% quasi-static approximation honestly!
if nargin < 1, acfg = ar_config('full'); end
cfg = acfg.base_cfg;

v_list = [1.0, 2.0, 4.0, 6.0, 8.0]; % m/s radial speed along RIS-target link
Ts = cfg.Ts;                        % ~8.933 us
L_coarse = 7;                       % 7 symbols per 5x5 coarse beam (~62.5 us)
L_fine_cfg = cfg.K_fine / cfg.S_fine; % 32 symbols per fine RIS config (~285.9 us)
K_fine_tot = cfg.K_fine;            % 256 symbols total fine stage (~2.287 ms)

rows = struct('v_radial_mps', {}, 'f_doppler_hz', {}, ...
              'coarse_beam_loss_db', {}, 'fine_per_cfg_loss_db', {}, ...
              'fine_full_cpi_phase_rad', {}, 'range_walk_256sym_cm', {});

for i = 1:numel(v_list)
    v = v_list(i);
    % Two-way Doppler shift on RIS-target-RIS path: f_D = 2 * v / lambda
    fD = 2 * v / cfg.lambda;
    % Coherent integration gain over L symbols: | (1/L) sum_{k=0}^{L-1} exp(j 2 pi fD k Ts) |^2
    g_c = abs(mean(exp(1j * 2 * pi * fD * (0:L_coarse-1) * Ts)))^2;
    g_f = abs(mean(exp(1j * 2 * pi * fD * (0:L_fine_cfg-1) * Ts)))^2;
    dphi_tot = 2 * pi * fD * K_fine_tot * Ts;
    r_walk_cm = v * (K_fine_tot * Ts) * 100.0;

    rows(i).v_radial_mps = v;
    rows(i).f_doppler_hz = round(fD, 1);
    rows(i).coarse_beam_loss_db = round(-10 * log10(max(g_c, eps)), 4);
    rows(i).fine_per_cfg_loss_db = round(-10 * log10(max(g_f, eps)), 4);
    rows(i).fine_full_cpi_phase_rad = round(dphi_tot, 3);
    rows(i).range_walk_256sym_cm = round(r_walk_cm, 3);
end

report = struct( ...
    'fc_ghz', cfg.fc / 1e9, ...
    'Ts_us', round(Ts * 1e6, 4), ...
    'coarse_beam_dur_us', round(L_coarse * Ts * 1e6, 2), ...
    'fine_per_cfg_dur_us', round(L_fine_cfg * Ts * 1e6, 2), ...
    'fine_total_dur_ms', round(K_fine_tot * Ts * 1e3, 3), ...
    'speed_sweep', rows);
end
