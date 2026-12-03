function dcfg = er_config(profile)
% ER_CONFIG  Configuration for Scenario A: Urban Emergency 3-UAV x 3-RIS Agentic AI-RAN (v3.1).
% Strictly reuses frozen code/uav/nlos_crb/ (0 bytes modified) and ar_rx_observable.m.
%
% Key v3.1 engineering fixes verified in Gate 1:
%   1. All 3 RIS panels are flush-mounted (5 cm bracket offset) on solid 28-30 m building
%      facades with verified front-face cosines (ci > 0, co > 0) and 100% NLoS direct blockage.
%   2. Command vehicle traffic ('U-CMD') is modeled as High-Priority Command Downlink (13 dB)
%      so UAV 1 W multi-user ZF + nullspace ISAC beamforming is 100% physically consistent.
%   3. Full-band 1.52064 GHz (12,672 subcarriers) TDM slot ledger: up to 3 orthogonal 4.57 ms
%      ISAC bursts per 20 ms superframe, tracking slot ownership & inter-service gaps.
%   4. Continuous timeline relay verification (dt = 0.5 s ticks, 0.1 s path collision checks,
%      explicit battery capacity + RTH flight energy joule accounting).

if nargin < 1, profile = 'full'; end

this_dir = fileparts(mfilename('fullpath'));
uav_dir = fileparts(this_dir);
nlos_dir = fullfile(uav_dir, 'nlos_crb');
ar_dir = fullfile(uav_dir, 'agentic_ran');
code_dir = fileparts(uav_dir);

if isempty(which('nc_config')), addpath(nlos_dir); end
if isempty(which('ar_config')), addpath(ar_dir); end
if isempty(which('coarse_array_angles')), addpath(code_dir); end

dcfg = struct();
dcfg.profile = profile;
dcfg.version = 'v3.1-gate1';
dcfg.frozen_nlos_release = '691743ee8ef239e5aeeefa2adb03b5379b5abb5a';

dcfg.base_cfg = nc_config('full');
dcfg.ar_cfg = ar_config( ifelse_str(strcmp(profile, 'smoke'), 'smoke', 'full') );

% ---- 1. Six Solid Urban Emergency District Buildings (meters, z in [0, h]) ----
% Main N-S Avenue: x in [-20, 0], y in [-105, 105] (width = 20 m, 3GPP UMi canyon)
% East Blind Alley A:    x in [0, 48],   y in [-6, +6]     (between SE and NE1)
% North Blind Passage B: x in [0, 48],   y in [62, 74]     (between NE1 and NE2)
% West Blind Corridor C: x in [-68, -20], y in [-38, -26]  (between SW and WC)
b_ids   = {'SE',          'NE1',        'NE2',         'WC',           'SW',            'NW'};
b_names = {'东侧南翼大楼', '东侧中北大楼', '北区商业大楼', '西侧核心大厦', '西侧南翼大楼', '西侧北翼大楼'};
b_mins  = { [ 0, -92, 0], [ 0,   6, 0], [ 0,  74, 0], [-68, -26, 0], [-68, -96, 0], [-68,  42, 0] };
b_maxs  = { [60,  -6, 30],[48,  62, 30],[60, 106, 28],[-20,  26, 28],[-20, -38, 28],[-20, 102, 28] };

dcfg.buildings = struct('id', b_ids, 'name', b_names, 'bmin', b_mins, 'bmax', b_maxs);

% ---- 2. Three Wall-Mounted 32x32 2-bit Passive RIS Panels ----
% Mounted 5 cm (0.05 m) proud of host concrete facade along outward unit normal so
% Kay-Kajiya slab intersection blocks rays into the host building while clearing outward rays.
dcfg.ris_panels = struct( ...
    'id',            {'RIS-1',                 'RIS-2',                  'RIS-3'}, ...
    'zone',          {'East',                  'North',                  'West'}, ...
    'host_building', {'WC',                    'NW',                     'SE'}, ...
    'wall_plane_x',  {-20.0,                   -20.0,                     0.0}, ...
    'pos',           {[-19.95;  0.0; 12.0],    [-19.95; 68.0; 12.0],     [-0.05; -32.0; 12.0]}, ...
    'normal',        {[  1.0;   0.0;  0.0],    [  1.0;   0.0;  0.0],     [ -1.0;   0.0;  0.0]} );

% ---- 3. Airspace, Safety Guardrail & Propulsion / Battery Parameters ----
dcfg.z_bounds = [14.0, 24.0];
dcfg.wall_clearance_m = 2.0;
dcfg.far_field_min_m = dcfg.base_cfg.far_field_min_m; % 14.0 m (> 1.27 * D_F = 11.0 m)
dcfg.min_uav_sep_m = 12.0;                            % Inter-UAV 3D anti-collision floor

dcfg.uav_ids = {'UAV-1', 'UAV-2', 'UAV-3'};
dcfg.uav_speed_mps = 10.0;                            % Physical cruise speed (m/s)
dcfg.uav_fly_power_w = 160.0;                         % Cruise propulsion + avionics (W)
dcfg.uav_hover_power_w = 185.0;                       % Hover propulsion + ISAC payload (W)
dcfg.battery_cap_kj = 100.0;                          % Mission-allocated usable pack (100 kJ = 100% SOC)
dcfg.rth_soc_floor_pct = 20.0;                        % Default mandatory RTH reserve at pad (20% = 20.0 kJ)
dcfg.rth_pad_pos = [ ...
     -2.1, -101.0, 23.8; ... % Pad-1 (South-East far high-lane recovery pad, >=12.7 m 3D clearance from West stations)
     -2.5,  -88.0, 23.5; ... % Pad-2 (South-East near high-lane recovery pad, >=13.4 m 3D clearance from West stations)
    -17.9,   96.0, 23.9  ... % Pad-3 (North-West high-lane recovery pad, >=12.6 m 3D clearance from East/North stations)
];

% ---- 4. Full-Band TDM Resource & Timeline Ledger Parameters ----
% Each 20 ms superframe provides 3 orthogonal 4.57 ms full-band (1.52064 GHz, 12,672 subcarriers)
% ISAC burst slots -> zero inter-UAV co-channel radar interference without splitting bandwidth.
dcfg.tdm_superframe_ms = 20.0;
dcfg.tdm_cpi_ms = 1e3 * 512 * dcfg.base_cfg.Ts;      % ~4.57 ms per 512-symbol full-band CPI
dcfg.tdm_max_slots = 3;
dcfg.timeline_dt_s = 0.5;                             % Service & state evaluation tick (s)
dcfg.collision_substep_s = 0.1;                       % Dense trajectory collision check step (s)
dcfg.timeline_horizon_s = 60.0;                       % 60 s verification window (> 46.6 s 30%->20% warning buffer)
dcfg.max_service_gap_s = 2.0;                         % Max allowable blind-zone tracking gap (s)

% ---- 5. Candidate Zone Stations (All satisfy wall clearance >=2m, FF >=14m, NLoS target blockage) ----
dcfg.candidates = build_zone_candidates();

% ---- 6. Nominal High-Priority Downlink & Squad Downlink SLA ----
dcfg.gamma_cmd_nominal_db = 13.0;                     % High-priority command downlink (U-CMD)
dcfg.gamma_std_nominal_db = 10.0;                     % Standard rescue squad downlink
dcfg.rcs_design = 30.0;                               % Shared design RCS (m^2), never rcs_true
dcfg.thresh_5x5_linear = dcfg.ar_cfg.archived_cal_5x5_linear; % 13.41 dB calibrated threshold
end

function out = ifelse_str(cond, a, b)
if cond, out = a; else, out = b; end
end

function cands = build_zone_candidates()
% Structured candidate hover anchors per zone.
% Every East/North/West RIS station is positioned along the N-S Main Avenue x in [-18, -2]
% so that:
%   - Direct path to recessed blind-zone UGV is 100% blocked by concrete building corners;
%   - BS -> RIS and RIS -> UGV are 100% LoS with ci > 0, co > 0 and d_BR >= 14.0 m;
%   - Main-avenue downlink users have clean LoS with well-conditioned 3D elevation/azimuth separation.
cands = struct();

cands.East = struct( ...
    'station_id', {'E_south_tether',         'E_south_high',          'E_north_tether',        'E_north_high'}, ...
    'pos',        {[-8.2; -12.2; 15.0],      [-7.0; -15.0; 17.5],     [-8.2;  12.2; 15.0],     [-7.0;  15.0; 17.5]} );

cands.North = struct( ...
    'station_id', {'N_south_tether',         'N_south_high',          'N_north_tether',        'N_north_high'}, ...
    'pos',        {[-8.2;  55.8; 15.0],      [-7.0;  53.0; 17.5],     [-8.2;  80.2; 15.0],     [-7.0;  83.0; 17.5]} );

cands.West = struct( ...
    'station_id', {'W_south_tether',         'W_south_high',          'W_comm_hub',            'W_north_tether'}, ...
    'pos',        {[-13.5; -45.5; 15.0],     [-14.5; -48.0; 17.5],    [-12.5; -54.0; 16.5],    [-13.5; -18.5; 15.0]} );

cands.Standby = struct( ...
    'station_id', {'S_north_wait',           'S_mid_west',            'S_south_pad1',          'S_south_pad2',          'S_north_pad3'}, ...
    'pos',        {[-6.5;   42.0; 19.0],     [-15.5; -32.0; 21.0],    [-2.1; -101.0; 23.8],    [-2.5;  -88.0; 23.5],    [-17.9;  96.0; 23.9]} );
end
