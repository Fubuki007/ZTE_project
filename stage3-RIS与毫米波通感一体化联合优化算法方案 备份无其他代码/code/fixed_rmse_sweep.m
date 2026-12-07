function fixed_rmse_sweep(folder,action,worker,workers)
% 配对 Monte Carlo。每个样本完成全部位宽后原子写入，续跑复用已完成样本。
folder = char(folder);
manifest = fullfile(folder,'manifest.mat');
switch action
    case {'formal','smoke','formal-full','smoke-full'}
        cfg = configure(action);
        if isfile(manifest)
            previous = load(manifest,'cfg');
            assert(isequal(cfg,previous.cfg),'Run configuration or release changed. Use a new folder.');
        else
            if ~isfolder(folder), mkdir(folder); end
            save_checkpoint(manifest,'cfg',cfg);
        end
        fprintf('%s: %d SNR points x %d samples, word lengths %s (0 = double)\n', ...
            cfg.mode,numel(cfg.snr_db),cfg.trials,mat2str(cfg.bits));
    case 'run'
        state = load(manifest,'cfg');
        run_samples(folder,state.cfg,worker,workers);
    case 'plot'
        state = load(manifest,'cfg');
        aggregate_fixed_rmse(folder,state.cfg);
    otherwise
        error('Unknown fixed-point sweep action: %s',action);
end
end

function cfg = configure(mode)
cfg.mode = mode;
cfg.release = getenv('ZTE_FIXED_RELEASE');
cfg.matlab = version;
cfg.scene_seed = 20261207;
cfg.sample_seed_base = 230000;
cfg.bits = [0 24 16 12 8];
cfg.snr_db = -60:5:10;
cfg.trials = 300;
if endsWith(mode,'-full')
    cfg.full_fixed = true;
    cfg.trials = 60;
end
rng(cfg.scene_seed,'twister');
p = build_default_params();
% 同 main_MC 的 L=256 曲线，复用全量子载波和收发阵列设置。
p.Mx = 4;
p.My = 4;
if startsWith(mode,'smoke')
    cfg.snr_db = [-35 10];
    cfg.trials = 2;
    p.N = 256;
    p.K = 64;
    p.B = p.N*p.delta_f;
    p.fref = p.fc-floor(p.N/2)*p.delta_f;
    p.resolution = p.c/(2*p.B);
    p.coarse_n = 64;
    p.coarse_l = 16;
    p.fine_n = 32;
    p.fine_l = 16;
    p.fine_iterations = 2;
    p.sca_iterations = 2;
    p.outer_iterations = 1;
end
cfg.params = p;
end

function run_samples(folder,cfg,worker,workers)
validateattributes(workers,{'numeric'},{'scalar','integer','positive'});
validateattributes(worker,{'numeric'},{'scalar','integer','>=',1,'<=',workers});
cases = numel(cfg.snr_db);
total = cases*cfg.trials;
full_fixed = isfield(cfg,'full_fixed');
for index = worker:workers:total
    filename = fullfile(folder,sprintf('sample_%04d.mat',index));
    if isfile(filename)
        continue;
    end
    [snr_index,trial] = ind2sub([cases cfg.trials],index);
    sample = struct('index',index,'trial',trial,'snr_db',cfg.snr_db(snr_index), ...
        'seed',cfg.sample_seed_base+index,'mse',zeros(numel(cfg.bits),4), ...
        'locked',false(numel(cfg.bits),1),'seconds',zeros(numel(cfg.bits),1));
    if full_fixed
        sample.sinr_min_db = nan(numel(cfg.bits),1);
        sample.energy = nan(numel(cfg.bits),1);
        sample.feasible = false(numel(cfg.bits),1);
    end
    p = cfg.params;
    p.SNR = sample.snr_db;
    timer = tic;
    rng(sample.seed,'twister');
    [data,noise_power] = simulate_radar_channel_3d(p);
    ris_rng = rng;
    for method = 1:numel(cfg.bits)
        rng(ris_rng); % RIS 阶段的已知符号和噪声与相应浮点样本配对。
        variant = p;
        if cfg.bits(method) > 0
            variant.fixed_bits = cfg.bits(method);
            if full_fixed, variant.full_fixed = true; end
        end
        method_timer = tic;
        result = ris_sensing(variant,data,noise_power);
        compare = evaluate_estimation(result.estimate,variant);
        sample.mse(method,:) = compare.rmse.^2;
        sample.locked(method) = result.locked;
        sample.seconds(method) = toc(method_timer);
        if full_fixed && result.locked
            sample.sinr_min_db(method) = min(10*log10(result.sinr));
            sample.energy(method) = min(cellfun(@(d) d.min_energy,result.design));
            sample.feasible(method) = all(result.sinr>=10.^(p.comm_sinr_db/10)) && ...
                all(cellfun(@(d) d.power<=1+1e-6,result.design));
        end
    end
    assert(all(isfinite(sample.mse),'all'),'Nonfinite error in sample %d',index);
    save_checkpoint(filename,'sample',sample);
    fprintf('Saved sample %d/%d | SNR %+g dB | trial %d | %s locks | %.2f s\n', ...
        index,total,sample.snr_db,trial,sprintf('%d',sample.locked),toc(timer));
end
end

function save_checkpoint(filename,field,value)
temporary = [filename '.tmp.mat'];
payload.(field) = value;
save(temporary,'-struct','payload','-v7');
[ok,message] = movefile(temporary,filename,'f');
assert(ok,'Could not publish %s: %s',filename,message);
end
