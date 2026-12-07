function fixed_algorithm_sweep(folder,action,worker,workers)
% 二期感知/阈值判决与三期 RIS 优化的独立配对对照。
manifest = fullfile(folder,'manifest.mat');
switch action
    case {'formal-stage2','smoke-stage2','formal-ris','smoke-ris'}
        cfg = configure(action);
        if isfile(manifest)
            old = load(manifest,'cfg');
            assert(isequal(cfg,old.cfg),'Incompatible manifest.');
        else
            if ~isfolder(folder), mkdir(folder); end
            checkpoint(manifest,'cfg',cfg);
        end
        fprintf('%s: %d paired samples\n',cfg.mode,cfg.cases*cfg.trials);
    case 'run'
        state = load(manifest,'cfg');
        cfg = state.cfg;
        for index = worker:workers:cfg.cases*cfg.trials
            filename = fullfile(folder,sprintf('sample_%04d.mat',index));
            if isfile(filename), continue; end
            timing = tic;
            rng(cfg.seed+index,'twister');
            [point,trial] = ind2sub([cfg.cases,cfg.trials],index);
            if endsWith(cfg.mode,'stage2')
                values = stage2_sample(cfg,point,trial);
            else
                values = ris_sample(cfg);
            end
            sample = struct('index',index,'point',point,'trial',trial,'seed',cfg.seed+index,'values',values);
            assert(all(isfinite(values),'all'),'Nonfinite metrics for %d.',index);
            checkpoint(filename,'sample',sample);
            fprintf('Saved sample %d/%d | point %d | %.2f s\n',index,cfg.cases*cfg.trials,point,toc(timing));
        end
    case 'plot'
        state = load(manifest,'cfg');
        aggregate(folder,state.cfg);
end
end

function cfg = configure(mode)
cfg = struct('mode',mode,'release',getenv('ZTE_FIXED_RELEASE'),'matlab',version, ...
    'bits',[0 24 16 12 8],'seed',20261208,'trials',60);
if endsWith(mode,'stage2')
    source = fullfile(fileparts(mfilename('fullpath')),'stage2_fixed');
    previous = pwd;
    cleanup = onCleanup(@()cd(previous));
    cd(source);
    p = build_default_params();
    p.precoder_type = 'nullspace';
    p.enable_SI = true;
    p.enable_SIC = false;
    p.beta_SI = 100;
    p.fast_estimator.R_max_gate = 600;
    cfg.warning_range_m = 200.6;
    cfg.target_offset_m = .5;
    cfg.snr = [-35 -25 -10 10];
    cfg.trials = 20;
    if startsWith(mode,'smoke')
        p.N=256; p.K=32;
        p.Mx=4; p.My=4;
        p.B=p.N*120e3;
        p.fast_estimator.n_pad_v=p.K;
        cfg.snr=10;
        cfg.trials=2;
    end
    hsi = struct('model','ura_rician','Nt_total',p.Ntx*p.Nty, ...
        'Nr_total',p.Mx*p.My,'Ntx',p.Ntx,'Nty',p.Nty,'Mx',p.Mx,'My',p.My, ...
        'kappa_SI',10,'d_lambda',.5,'d_sep_wl',10,'seed',20260916);
    p.H_SI = generate_HSI(hsi);
    p.H_SI_matrix = p.H_SI;
    cfg.cases = numel(cfg.snr);
    cfg.params = p;
else
    rng(cfg.seed,'twister');
    cfg.params = build_default_params();
    cfg.bits = [0 -1 24 16 12 8]; % -1 为同一 PDHG 求解器的 double 对照。
    cfg.cases = 1;
    if startsWith(mode,'smoke'), cfg.trials=2; end
end
end

function values = stage2_sample(cfg,point,trial)
source = fullfile(fileparts(mfilename('fullpath')),'stage2_fixed');
previous = pwd;
previous_path = path;
cleanup = onCleanup(@()restore_paths(previous,previous_path));
addpath(fileparts(source),'-end');
cd(source);
p = cfg.params;
p.SNR = cfg.snr(point);
p.R_true(1) = cfg.warning_range_m+(-1)^trial*cfg.target_offset_m;
inside = p.R_true(1) <= cfg.warning_range_m;
truth = [p.R_true(:),p.v_true(:),p.theta_true(:),p.phi_true(:)];
tx = generate_mimo_ofdm_waveform(p);
waveform = tx.X;
clear tx;
data = simulate_radar_channel_3d(waveform,p);
values = zeros(numel(cfg.bits),7);
for k=1:numel(cfg.bits)
    variant = p;
    variant.fixed_bits = cfg.bits(k);
    timing = tic;
    [theta,phi,range,velocity] = joint_estimator_fast(data,waveform,variant);
    elapsed = toc(timing);
    estimate = [range(:),velocity(:),theta(:),phi(:)];
    estimate(end+1:p.num_targets,:) = 0;
    squared = pairing_mse(estimate,truth);
    warning = any(range<=cfg.warning_range_m);
    values(k,:) = [squared,inside,warning,elapsed];
end
end

function restore_paths(folder,saved_path)
cd(folder);
path(saved_path);
end

function mse = pairing_mse(estimate,truth)
orders = perms(1:size(truth,1));
squared = zeros(size(orders,1),4);
for k=1:size(orders,1)
    error = estimate(orders(k,:),:)-truth;
    error(:,4) = mod(error(:,4)+180,360)-180;
    squared(k,:) = mean(error.^2,1);
end
[~,best] = min(sum(squared./[5 10 10 20].^2,2));
mse = squared(best,:);
end

function values = ris_sample(cfg)
p = cfg.params;
z = p.truth + randn(size(p.truth)).*[5 2 3 3];
values = zeros(numel(cfg.bits),4);
for k=1:numel(cfg.bits)
    variant = p;
    if cfg.bits(k) > 0
        variant.fixed_bits = cfg.bits(k);
        variant.full_fixed = true;
    elseif cfg.bits(k) == -1
        variant.ris_pdhg = true;
    end
    timing = tic;
    a = optimize_ris_joint(z,variant,0);
    b = optimize_ris_joint(z,variant,pi);
    elapsed = toc(timing);
    snr = min([a.sinr,b.sinr],[],2);
    feasible = all(snr>=10.^(p.comm_sinr_db/10)) && max(a.power,b.power)<=1+1e-6;
    values(k,:) = [min(a.min_energy,b.min_energy),min(10*log10(max(snr,realmin))),feasible,elapsed];
end
end

function aggregate(folder,cfg)
total = cfg.cases*cfg.trials;
methods = numel(cfg.bits);
is_stage2 = endsWith(cfg.mode,'stage2');
count_metrics = 4+3*is_stage2;
v = zeros(methods,count_metrics,cfg.cases,cfg.trials);
for i=1:total
    state=load(fullfile(folder,sprintf('sample_%04d.mat',i)),'sample');
    a=state.sample;
    [point,trial]=ind2sub([cfg.cases,cfg.trials],i);
    assert(a.index==i && a.point==point && a.trial==trial && a.seed==cfg.seed+i);
    assert(isequal(size(a.values),[methods count_metrics]) && all(isfinite(a.values),'all'));
    v(:,:,point,trial)=a.values;
end
save(fullfile(folder,'metrics.mat'),'v','cfg');
if is_stage2
    rmse=sqrt(mean(v(:,1:4,:,:),4));
    miss=sum(v(:,5,:,:).*~v(:,6,:,:),4)./sum(v(:,5,:,:),4);
    false_alarm=sum(~v(:,5,:,:).*v(:,6,:,:),4)./sum(~v(:,5,:,:),4);
    runtime=mean(v(:,7,:,:),4);
    [bits,snr]=ndgrid(cfg.bits,cfg.snr);
    scores=reshape(permute(rmse,[1 3 2]),[],4);
    data=table(snr(:),bits(:),scores(:,1),scores(:,2),scores(:,3),scores(:,4), ...
        miss(:),false_alarm(:),runtime(:),'VariableNames',{'snr_db','word_length', ...
        'range_rmse_m','velocity_rmse_mps','elevation_rmse_deg','azimuth_rmse_deg', ...
        'miss_rate','false_alarm_rate','matlab_seconds'});
    writetable(data,fullfile(folder,'metrics.csv'));
    draw(folder,cfg,cfg.snr,{reshape(rmse(:,1,:),methods,[]).'}, ...
        {'Range RMSE (m)'},'stage2_range_rmse');
    draw(folder,cfg,cfg.snr,{reshape(rmse(:,2,:),methods,[]).'}, ...
        {'Velocity RMSE (m/s)'},'stage2_velocity_rmse');
    draw(folder,cfg,cfg.snr,{reshape(rmse(:,3,:),methods,[]).', ...
        reshape(rmse(:,4,:),methods,[]).'}, ...
        {'Elevation RMSE (deg)','Azimuth RMSE (deg)'},'stage2_angle_rmse');
    draw(folder,cfg,cfg.snr,{squeeze(miss(:,1,:)).',squeeze(false_alarm(:,1,:)).'}, ...
        {'Miss rate','False-alarm rate'},'warning_threshold');
else
    scores=reshape(mean(v,4),methods,[]);
    data=table(cfg.bits(:),scores(:,1),scores(:,2),scores(:,3),scores(:,4), ...
        'VariableNames',{'word_length','mean_min_energy','mean_min_sinr_db','feasible_rate','matlab_seconds'});
    writetable(data,fullfile(folder,'metrics.csv'));
    draw(folder,cfg,1:methods,{scores(:,1),scores(:,2),scores(:,3)}, ...
        {'Mean minimum illumination energy','Mean minimum SINR (dB)','Feasible fraction'},'ris_optimization');
end
fprintf('Verified and aggregated %d/%d paired samples in %s\n',total,total,folder);
end

function draw(folder,cfg,x,scores,labels,name)
fig=figure('Visible','off','Color','w','Position',[100 100 1100 425]);
layout=tiledlayout(fig,1,numel(scores),'TileSpacing','compact','Padding','compact');
precision=["Double",compose("%d bit",cfg.bits(2:end))];
is_stage2=endsWith(cfg.mode,'stage2');
if ~is_stage2, precision(2)="PDHG double"; end
for k=1:numel(scores)
    ax=nexttile(layout);
    if is_stage2
        hold(ax,'on');
        for method=1:numel(precision)
            plot(ax,x,scores{k}(:,method),'-o','LineWidth',1.4);
        end
        xlabel(ax,'Input SNR (dB)');
    else
        bar(ax,x,scores{k});
        xticks(ax,x);
        xticklabels(ax,precision);
        xtickangle(ax,35);
        if k==2, yline(ax,min(cfg.params.comm_sinr_db),'--'); end
    end
    ylabel(ax,labels{k});
    if contains(labels{k},'RMSE'), ax.YScale='log'; end
    ax.FontSize=11;
    grid(ax,'on');
end
if is_stage2
    key=legend(ax,precision,'Orientation','horizontal');
    key.Layout.Tile='south';
end
if startsWith(cfg.mode,'smoke'), title(layout,'Smoke test'); end
exportgraphics(layout,fullfile(folder,[name '.png']),'Resolution',200);
savefig(fig,fullfile(folder,[name '.fig']));
close(fig);
end

function checkpoint(filename,key,value)
temporary = [filename '.tmp.mat'];
payload.(key) = value;
save(temporary,'-struct','payload','-v7');
[ok,message] = movefile(temporary,filename,'f');
assert(ok,'Could not publish %s: %s',filename,message);
end
