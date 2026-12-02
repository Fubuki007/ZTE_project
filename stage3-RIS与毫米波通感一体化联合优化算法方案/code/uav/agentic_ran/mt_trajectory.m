function out = mt_trajectory(action, varargin)
% MT_TRAJECTORY  Pre-generated 8-CPI dynamic target trajectories and pure-observable
% CV Kalman filter for Multi-Frame Agentic AI-RAN (Proposal v2.1).
%
% Guarantees:
%   - Ground-truth trajectory targets_true(t, q, 1:3) and per-target rcs_true_vec(t, 1:2)
%     are generated ONCE per (trial, scenario_type) from a deterministic seed BEFORE any
%     policy runs. All policies replay the exact same physical world.
%   - Dropping T2's RCS never modifies T1's RCS.
%   - Kalman tracker uses ONLY observable coarse/fine estimates (ZERO truth leakage).
switch action
    case 'generate'
        out = generate_episode_trajectory(varargin{:});
    case 'kf_init'
        out = kf_init(varargin{:});
    case 'kf_predict'
        out = kf_predict(varargin{:});
    case 'kf_update'
        out = kf_update(varargin{:});
    otherwise
        error('mt_trajectory: unknown action %s', action);
end
end

function traj = generate_episode_trajectory(acfg, trial, scenario_type)
if nargin < 3, scenario_type = 'S4_compound'; end
cfg = acfg.base_cfg;
T = acfg.mt.num_frames;
dt = acfg.mt.dt_s;

% Fresh independent base scene using frozen nc_geometry (users, scatter phases, initial anchor)
cfg_sc = cfg;
cfg_sc.seed = acfg.mt.seed_base + scenario_offset(scenario_type);
base_scene = nc_geometry('scene', cfg_sc, trial);

% Deterministic trajectory RNG strictly independent of policy actions
rng(base_scene.seed + 31337, 'twister');

targets_true = zeros(T, cfg.Q, 3);
vel_true = zeros(T, cfg.Q, 3);
rcs_true_vec = repmat([30.0, 30.0], T, 1);
fault_tags = repmat({'nominal'}, T, 1);

% Target 1: Steady avenue LoS vehicle (slow smooth cruise along y, constant RCS = 30 m^2)
p1 = base_scene.targets(1, :);
v1 = [0.0, (2 * (rand() > 0.5) - 1) * (2.5 + 1.5 * rand()), 0.0];

% Target 2: Recessed side-alley target (x in [2.5, 16.5], y in [-5.0, 5.0])
% Start near mid-alley with gentle baseline velocity
p2 = [5.5 + 2.5 * rand(), -2.0 + 4.0 * rand(), 0.0];
sign_y = 1.0;
if p2(2) > 0, sign_y = -1.0; end
v2 = [0.6 + 0.6 * rand(), sign_y * (0.6 + 0.5 * rand()), 0.0];

% Pick random anomaly onset frames (reproducible per trial)
f_onset = 2 + randi(2); % frame 3 or 4

for t = 1:T
    if t > 1
        % Advance Target 1 smoothly along main avenue
        p1 = p1 + v1 * dt;
        p1(1) = max(-17.5, min(-2.5, p1(1)));
        p1(2) = max(-145.0, min(145.0, p1(2)));

        % Apply scenario-specific Target 2 kinematics & RCS evolution
        switch scenario_type
            case 'S0_zero_echo_test'
                % Gate 1 mandatory isolation test: smooth motion, Frame 2 has ZERO T2 echo!
                p2 = p2 + [0.4, 0.2, 0.0] * dt;
                if t == 2
                    rcs_true_vec(t, 2) = 0.0;
                    fault_tags{t} = 'zero_echo_test';
                end

            case 'S1_maneuver'
                % Sharp acceleration + lateral turn inside alley during frames f_onset..f_onset+2
                if t == f_onset
                    v2 = [5.5 + 2.0 * rand(), sign_y * (4.5 + 1.5 * rand()), 0.0];
                    fault_tags{t} = 'maneuver_onset';
                elseif t == f_onset + 1
                    v2 = [v2(1) * 0.85, -sign_y * (4.0 + 1.5 * rand()), 0.0];
                    fault_tags{t} = 'maneuver_turn';
                elseif t == f_onset + 2
                    v2 = [2.0, -sign_y * 2.0, 0.0];
                    fault_tags{t} = 'maneuver_settle';
                end
                p2 = p2 + v2 * dt;

            case 'S2_rcs_drop'
                % Smooth motion while ONLY T2's RCS drops to 6..9 m^2 (T1 stays 30 m^2!)
                p2 = p2 + v2 * dt;
                if t >= f_onset && t <= min(T, f_onset + 2)
                    rcs_true_vec(t, 2) = 6.5 + 2.5 * rand();
                    fault_tags{t} = 'rcs_drop';
                end

            case 'S3_corner_occlude'
                % T2 drives deeper into alley and hugs the East building corner (y -> +/-5.0 m)
                corner_y = sign_y * 4.9;
                if t >= 2 && t <= 6
                    v2 = [2.8 + 0.8 * rand(), (corner_y - p2(2)) / max(2 * dt, 0.4), 0.0];
                    v2(2) = max(-4.0, min(4.0, v2(2)));
                    fault_tags{t} = 'corner_approach';
                else
                    v2 = [0.8, 0.0, 0.0];
                end
                p2 = p2 + v2 * dt;
                if t >= f_onset && t <= min(T, f_onset + 2)
                    rcs_true_vec(t, 2) = 14.0 + 4.0 * rand(); % Mild grazing attenuation near corner
                    fault_tags{t} = 'corner_occlude';
                end

            case 'S4_compound'
                % Compound stress: early RCS fade + mid-sequence maneuver near corner!
                if t == 3
                    rcs_true_vec(t, 2) = 7.0 + 2.0 * rand();
                    fault_tags{t} = 'compound_rcs_drop';
                elseif t == 4
                    v2 = [5.0 + 1.8 * rand(), sign_y * (4.2 + 1.3 * rand()), 0.0];
                    rcs_true_vec(t, 2) = 11.0 + 3.0 * rand();
                    fault_tags{t} = 'compound_maneuver_weak';
                elseif t == 5
                    v2 = [3.5, -sign_y * 3.8, 0.0];
                    rcs_true_vec(t, 2) = 12.0 + 4.0 * rand();
                    fault_tags{t} = 'compound_corner_turn';
                elseif t == 6
                    v2 = [1.5, -sign_y * 1.2, 0.0];
                    rcs_true_vec(t, 2) = 8.0 + 2.5 * rand();
                    fault_tags{t} = 'compound_late_fade';
                end
                p2 = p2 + v2 * dt;

            otherwise
                error('mt_trajectory: unknown scenario_type %s', scenario_type);
        end

        % Keep Target 2 strictly inside physical 12 m side alley (x in [2.2, 17.5], y in [-5.1, 5.1])
        p2(1) = max(2.2, min(17.5, p2(1)));
        p2(2) = max(-5.1, min(5.1, p2(2)));
    end

    targets_true(t, 1, :) = p1;
    targets_true(t, 2, :) = p2;
    vel_true(t, 1, :) = v1;
    vel_true(t, 2, :) = v2;
end

% Initial noisy prior for frame 1 (strictly observable; sigma = 1.2 m so frame 1 normally locks)
init_prior = zeros(cfg.Q, 3);
init_prior(1, 1:2) = squeeze(targets_true(1, 1, 1:2)).' + acfg.mt.kf_init_pos_std_m * randn(1, 2);
init_prior(2, 1:2) = squeeze(targets_true(1, 2, 1:2)).' + acfg.mt.kf_init_pos_std_m * randn(1, 2);
init_prior(2, 1) = max(2.0, min(17.5, init_prior(2, 1)));
init_prior(2, 2) = max(-5.0, min(5.0, init_prior(2, 2)));

traj = struct();
traj.trial = trial;
traj.scenario_type = scenario_type;
traj.seed = base_scene.seed;
traj.num_frames = T;
traj.dt_s = dt;
traj.users = base_scene.users;
traj.rel_rcs = [1.0; 1.0]; % Explicit unit base; true per-target RCS carried in rcs_true_vec!
traj.scatter_phase = base_scene.scatter_phase;
traj.targets_true = targets_true;
traj.vel_true = vel_true;
traj.rcs_true_vec = rcs_true_vec;
traj.fault_tags = fault_tags;
traj.init_prior = init_prior;
traj.init_vel_est = zeros(cfg.Q, 2);
end

function off = scenario_offset(name)
switch name
    case 'S0_zero_echo_test', off = 0;
    case 'S1_maneuver',       off = 10000;
    case 'S2_rcs_drop',       off = 20000;
    case 'S3_corner_occlude', off = 30000;
    case 'S4_compound',       off = 40000;
    otherwise,                off = 50000;
end
end

function kf = kf_init(init_pos_xy, init_vel_xy, pos_std_m, vel_std_mps)
kf = struct();
kf.x = [double(init_pos_xy(1)); double(init_pos_xy(2)); double(init_vel_xy(1)); double(init_vel_xy(2))];
kf.P = diag([pos_std_m^2, pos_std_m^2, vel_std_mps^2, vel_std_mps^2]);
kf.last_innov_m = 0.0;
kf.consec_miss = 0;
end

function kf = kf_predict(kf, dt, q_accel)
F = [1, 0, dt, 0;
     0, 1, 0, dt;
     0, 0, 1,  0;
     0, 0, 0,  1];
q2 = q_accel^2;
Q = q2 * [dt^4/4, 0,      dt^3/2, 0;
          0,      dt^4/4, 0,      dt^3/2;
          dt^3/2, 0,      dt^2,   0;
          0,      dt^3/2, 0,      dt^2];
kf.x = F * kf.x;
kf.P = F * kf.P * F.' + Q;
kf.P = 0.5 * (kf.P + kf.P.');
end

function kf = kf_update(kf, z_xy, r_std_m)
H = [1, 0, 0, 0;
     0, 1, 0, 0];
R = (r_std_m^2) * eye(2);
y = [double(z_xy(1)); double(z_xy(2))] - H * kf.x;
innov_m = norm(y);
S = H * kf.P * H.' + R;
K = (kf.P * H.') / S;
kf.x = kf.x + K * y;
I4 = eye(4);
% Joseph form for numerical stability
kf.P = (I4 - K * H) * kf.P * (I4 - K * H).' + K * R * K.';
kf.P = 0.5 * (kf.P + kf.P.');
kf.last_innov_m = innov_m;
kf.consec_miss = 0;
end
