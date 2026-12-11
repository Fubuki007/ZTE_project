function plot_fixed_word_length(action,folder,experiment,reference,worker,workers,snr)
% Rebuild the no-RIS estimate on the same raw samples as the completed RIS run.
if strcmp(action,'redraw') || strcmp(action,'summarize')
    % Redraw from the delivered evidence without rerunning the simulations.
    if strcmp(action,'summarize')
        evidence = experiment;
    else
        evidence = load(fullfile(experiment,'bitwidth_evidence.mat'));
    end
    cfg = evidence.cfg;
    assert(isequal(size(evidence.mse),[cfg.trials,numel(cfg.bits),4,2]) && ...
        numel(unique(evidence.seeds)) == cfg.trials && all(isfinite(evidence.mse) & evidence.mse>=0,'all'));
    rmse = reshape(sqrt(mean(evidence.mse,1)),numel(cfg.bits),4,2);
    assert(isequal(rmse,evidence.rmse),'RMSE does not match the saved trial errors.');
    if strcmp(action,'summarize')
        render(folder,evidence.mse,evidence.seeds,cfg,evidence.reference_release,evidence.snr,false);
    else
        render_individual(folder,rmse,cfg,evidence.snr);
    end
    return;
end
run = load(fullfile(experiment,'manifest.mat'),'cfg');
baseline = load(fullfile(reference,'manifest.mat'),'cfg');
cfg = run.cfg;
ref = baseline.cfg;
assert(strcmp(cfg.mode,'formal-full') && strcmp(ref.mode,'formal') && ...
    isequal(cfg.params,ref.params) && isequal(cfg.snr_db,ref.snr_db) && ...
    isequal(cfg.bits,ref.bits) && cfg.trials<=ref.trials && ...
    cfg.sample_seed_base==ref.sample_seed_base && cfg.scene_seed==ref.scene_seed);
if nargin < 7, snr = 10; end
snr_index = find(cfg.snr_db==snr,1);
assert(isscalar(snr_index) && cfg.bits(1)==0);

switch action
    case 'run'
        for trial = worker:workers:cfg.trials
            index = sub2ind([numel(cfg.snr_db),cfg.trials],snr_index,trial);
            file = fullfile(folder,sprintf('trial_%03d.mat',trial));
            if isfile(file), continue; end
            sample = read_sample(experiment,index,trial,snr,cfg);
            original = read_sample(reference,index,trial,snr,ref);
            p = cfg.params;
            p.SNR = snr;
            rng(sample.seed,'twister');
            data = simulate_radar_channel_3d(p);
            coarse_mse = zeros(size(sample.mse));
            ris_mse = sample.mse;
            ris_mse(1,:) = original.mse(1,:);
            for method = 1:numel(cfg.bits)
                if method > 1
                    p.full_fixed = true;
                    p.fixed_bits = cfg.bits(method);
                end
                [estimate,info] = joint_estimator_fast(data,p);
                report = evaluate_estimation(estimate,p);
                coarse_mse(method,:) = report.rmse.^2;
                locked = sample.locked(method);
                if method == 1, locked = original.locked(1); end
                assert(info.locked==locked,'Lock mismatch for sample %d.',index);
                if ~locked
                    assert(isequal(coarse_mse(method,:),ris_mse(method,:)), ...
                        'The two pipelines must agree before RIS activation.');
                end
            end
            assert(all(isfinite(coarse_mse),'all'));
            seed = sample.seed;
            temporary = [file '.tmp.mat'];
            save(temporary,'trial','index','seed','snr','coarse_mse','ris_mse','-v7');
            [ok,message] = movefile(temporary,file,'f');
            assert(ok,'%s',message);
            fprintf('Saved trial %d/%d (original sample %d)\n',trial,cfg.trials,index);
        end
    case 'plot'
        mse = zeros(cfg.trials,numel(cfg.bits),4,2);
        seeds = zeros(cfg.trials,1);
        for trial = 1:cfg.trials
            a = load(fullfile(folder,sprintf('trial_%03d.mat',trial)));
            index = sub2ind([numel(cfg.snr_db),cfg.trials],snr_index,trial);
            assert(a.trial==trial && a.snr==snr && a.index==index && ...
                a.seed==cfg.sample_seed_base+index);
            mse(trial,:,:,1) = a.coarse_mse;
            mse(trial,:,:,2) = a.ris_mse;
            seeds(trial) = a.seed;
        end
        assert(all(isfinite(mse) & mse>=0,'all'));
        render(folder,mse,seeds,cfg,ref.release,snr,true);
    otherwise
        error('Unknown action %s',action);
end
end

function sample = read_sample(folder,index,trial,snr,cfg)
loaded = load(fullfile(folder,sprintf('sample_%04d.mat',index)),'sample');
sample = loaded.sample;
assert(sample.index==index && sample.trial==trial && sample.snr_db==snr && ...
    sample.seed==cfg.sample_seed_base+index && isequal(size(sample.mse),[numel(cfg.bits),4]) && ...
    all(isfinite(sample.mse) & sample.mse>=0,'all'),'Invalid sample %d.',index);
end

function render(folder,mse,seeds,cfg,reference_release,snr,combined)
rmse = reshape(sqrt(mean(mse,1)),numel(cfg.bits),4,2);
labels = {'Range RMSE (m)','Velocity RMSE (m/s)', ...
    'Elevation RMSE (deg)','Azimuth RMSE (deg)'};
keys = ["range_m","velocity_mps","elevation_deg","azimuth_deg"];
[bits,metric] = ndgrid(cfg.bits,1:numel(keys));

% Resample whole trials across all precisions and both methods.
rng(20261209,'twister');
draws = 10000;
indices = randi(cfg.trials,cfg.trials,draws);
samples = zeros(draws,numel(cfg.bits),4,2);
for i = 1:draws
    samples(i,:,:,:) = sqrt(mean(mse(indices(:,i),:,:,:),1));
end
% Paired ratio below 1 means the RIS pipeline has lower RMSE.
ratio_ci = interval(samples(:,:,:,2)./samples(:,:,:,1));
ris_ratio_ci = interval(samples(:,:,:,2)./samples(:,1,:,2));
ratio = rmse(:,:,2)./rmse(:,:,1);
ris_ratio = rmse(:,:,2)./rmse(1,:,2);
csv = table(reshape(keys(metric),[],1),bits(:),rmse_column(1),rmse_column(2), ...
    ratio(:),ratio_ci(:,1),ratio_ci(:,2),ris_ratio(:),ris_ratio_ci(:,1),ris_ratio_ci(:,2), ...
    'VariableNames',{'metric','word_length','no_ris_rmse','ris_rmse','ris_over_no_ris', ...
    'ratio_ci95_low','ratio_ci95_high','ris_over_ris_double','ris_ratio_ci95_low','ris_ratio_ci95_high'});
writetable(csv,fullfile(folder,'bitwidth_rmse.csv'));
save(fullfile(folder,'bitwidth_evidence.mat'),'mse','seeds','cfg','reference_release','snr','rmse', ...
    'ratio_ci','ris_ratio_ci','-v7');

if ~combined
    render_individual(fullfile(folder,'individual'),rmse,cfg,snr);
    return;
end
fig = figure('Visible','off','Color','w','Position',[100 100 980 695]);
layout = tiledlayout(fig,2,2,'TileSpacing','compact','Padding','compact');
for j = 1:numel(labels)
    ax = nexttile(layout);
    h = draw_metric(ax,rmse(:,j,:),cfg.bits,labels{j});
end
title(layout,{'Sensing RMSE vs. fixed-point word length', ...
    sprintf('Input SNR %+d dB  |  %d paired trials  |  %s subcarriers, %d OFDM symbols', ...
    snr,cfg.trials,string(cfg.params.N),cfg.params.K)},'FontSize',14,'FontWeight','bold');
xlabel(layout,'Fixed-point word length (bits)','FontSize',12);
add_legend(ax,h,4);
export_figure(fig,layout,fullfile(folder,'rmse_vs_word_length'));
fprintf('Verified and exported %d paired trials at %+d dB.\n',cfg.trials,snr);

    function values = rmse_column(branch)
        values = rmse(:,:,branch);
        values = values(:);
    end
end

function render_individual(folder,rmse,cfg,snr)
if ~isfolder(folder), mkdir(folder); end
names = {'range','velocity','elevation','azimuth'};
titles = {'Range RMSE','Velocity RMSE','Elevation RMSE','Azimuth RMSE'};
units = {'m','m/s','deg','deg'};
for j = 1:numel(names)
    fig = figure('Visible','off','Color','w','Position',[100 100 720 490]);
    layout = tiledlayout(fig,1,1,'Padding','loose');
    ax = nexttile(layout);
    h = draw_metric(ax,rmse(:,j,:),cfg.bits,sprintf('%s (%s)',titles{j},units{j}));
    title(layout,sprintf('%s vs. fixed-point word length',titles{j}), ...
        'FontSize',16,'FontWeight','bold');
    subtitle(layout,sprintf('Input SNR %g dB | %d paired trials | %d subcarriers | CPI %d symbols', ...
        snr,cfg.trials,cfg.params.N,cfg.params.K),'FontSize',11);
    xlabel(layout,'Fixed-point word length (bits)','FontSize',12);
    add_legend(ax,h,2);
    name = fullfile(folder,[names{j} '_rmse_vs_word_length']);
    % Reserve page margins around the title, y-label, and legend.
    set(fig,'PaperUnits','inches','PaperSize',[7.8 5.4], ...
        'PaperPositionMode','manual','PaperPosition',[.2 .18 7.4 5.04]);
    drawnow;
    print(fig,[name '.png'],'-dpng','-r240');
    print(fig,[name '.pdf'],'-dpdf','-painters');
    savefig(fig,[name '.fig']);
    close(fig);
end
fprintf('Exported four separate figures from %d paired trials at %+d dB.\n',cfg.trials,snr);
end

function h = draw_metric(ax,values,bits,label)
[words,order] = sort(bits(2:end));
palette = [.14 .34 .77; .00 .50 .40];
markers = {'o','s'};
set(ax,'YScale','log','FontSize',11,'YMinorGrid','off','GridAlpha',.17);
hold(ax,'on');
h = gobjects(1,4);
for k = 1:2
    line_color = palette(k,:);
    h(k+2) = yline(ax,values(1,1,k),'--','Color',.67*line_color+.33,'LineWidth',1.3);
    h(k) = plot(ax,words,values(order+1,1,k),['-' markers{k}], ...
        'Color',line_color,'MarkerFaceColor',line_color,'LineWidth',1.9,'MarkerSize',5.5);
end
xticks(ax,words);
xlim(ax,[words(1)-1 words(end)+1]);
ylim(ax,[min(values,[],'all')/1.35, max(values,[],'all')*1.35]);
ylabel(ax,label);
grid(ax,'on');
box(ax,'on');
end

function add_legend(ax,h,columns)
key = legend(ax,h,{'No RIS: coarse estimate','RIS-aided: refined estimate', ...
    'No RIS: double','RIS-aided: double'},'NumColumns',columns);
key.Layout.Tile = 'south';
end

function export_figure(fig,layout,name)
drawnow;
exportgraphics(layout,[name '.png'],'Resolution',240);
exportgraphics(layout,[name '.pdf'],'ContentType','vector');
savefig(fig,[name '.fig']);
close(fig);
end

function ci = interval(replicates)
replicates = sort(reshape(replicates,size(replicates,1),[]),1);
rows = max(1,ceil([.025 .975]*size(replicates,1)));
ci = replicates(rows,:).';
end
