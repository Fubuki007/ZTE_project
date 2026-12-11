function extend_word_length32(action,source,folder,worker,workers,snr)
% Extend the exact same paired experiment by one measured word length.
if nargin == 6 && strcmp(action,'run')
    manifest = load(fullfile(source,'manifest.mat'),'cfg');
    cfg = manifest.cfg;
    assert(strcmp(cfg.mode,'formal-full'));
    snr_index = find(cfg.snr_db==snr,1);
    assert(isscalar(snr_index),'Requested SNR is missing from the experiment.');
    indices = sub2ind([numel(cfg.snr_db),cfg.trials],repmat(snr_index,cfg.trials,1),(1:cfg.trials).');
    evidence = struct('snr',snr,'seeds',cfg.sample_seed_base+indices);
else
    evidence = load(fullfile(source,'bitwidth_evidence.mat'));
    cfg = evidence.cfg;
    assert(ismember(evidence.snr,cfg.snr_db) && ...
        isequal(size(evidence.mse),[cfg.trials,numel(cfg.bits),4,2]));
end
assert(isequal(cfg.bits,[0 24 16 12 8]) && numel(unique(evidence.seeds))==cfg.trials);
if ~isfolder(folder), mkdir(folder); end
bits = 32;

switch action
    case 'run'
        p = cfg.params;
        p.SNR = evidence.snr;
        p.fixed_bits = bits;
        p.full_fixed = true;
        for trial = worker:workers:cfg.trials
            file = checkpoint(folder,trial);
            if isfile(file), continue; end
            timer = tic;
            seed = evidence.seeds(trial);
            rng(seed,'twister');
            [data,noise_power] = simulate_radar_channel_3d(p);
            result = ris_sensing(p,data,noise_power);
            no_ris = evaluate_estimation(result.coarse,p);
            ris = evaluate_estimation(result.estimate,p);
            errors = [no_ris.rmse.^2;ris.rmse.^2];
            locked = result.locked;
            assert(all(isfinite(errors),'all') && (locked || isequal(errors(1,:),errors(2,:))));
            temporary = [file '.tmp.mat'];
            save(temporary,'trial','seed','bits','errors','locked');
            [ok,message] = movefile(temporary,file,'f');
            assert(ok,'%s',message);
            fprintf('Saved 32-bit trial %d/%d, seed %d, locked %d, %.2f s\n', ...
                trial,cfg.trials,seed,locked,toc(timer));
        end
    case 'plot'
        cfg.bits = [cfg.bits bits];
        cfg.fixed32_release = getenv('ZTE_FIXED_RELEASE');
        cfg.fixed32_matlab = version;
        slot = numel(cfg.bits);
        for trial = 1:cfg.trials
            a = load(checkpoint(folder,trial));
            assert(a.trial==trial && a.seed==evidence.seeds(trial) && a.bits==bits && ...
                isequal(size(a.errors),[2,4]) && all(isfinite(a.errors) & a.errors>=0,'all'));
            evidence.mse(trial,slot,:,1) = a.errors(1,:);
            evidence.mse(trial,slot,:,2) = a.errors(2,:);
        end
        evidence.cfg = cfg;
        evidence.rmse = reshape(sqrt(mean(evidence.mse,1)),numel(cfg.bits),4,2);
        plot_fixed_word_length('summarize',folder,evidence);
    otherwise
        error('Unknown action %s',action);
end
end

function file = checkpoint(folder,trial)
file = fullfile(folder,sprintf('trial32_%03d.mat',trial));
end
