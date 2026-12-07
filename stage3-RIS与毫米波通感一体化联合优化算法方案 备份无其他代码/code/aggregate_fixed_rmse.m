function aggregate_fixed_rmse(folder,cfg)
% 只在检查完整样本后导出三张图。
cases = numel(cfg.snr_db);
methods = numel(cfg.bits);
total = cases*cfg.trials;
squared = zeros(cases,methods,4);
locks = zeros(cases,methods);
for index = 1:total
    filename = fullfile(folder,sprintf('sample_%04d.mat',index));
    assert(isfile(filename),'Missing checkpoint %d/%d. Curves require the complete run.',index,total);
    state = load(filename,'sample');
    sample = state.sample;
    [snr_index,trial] = ind2sub([cases cfg.trials],index);
    assert(sample.index == index && sample.trial == trial && ...
        sample.seed == cfg.sample_seed_base+index && sample.snr_db == cfg.snr_db(snr_index) && ...
        isequal(size(sample.mse),[methods 4]) && all(isfinite(sample.mse) & sample.mse >= 0,'all'), ...
        'Invalid sample checkpoint %d',index);
    squared(snr_index,:,:) = squared(snr_index,:,:) + reshape(sample.mse,1,methods,4);
    locks(snr_index,:) = locks(snr_index,:) + sample.locked.';
end
rmse = sqrt(squared/cfg.trials);
lock_rate = locks/cfg.trials;
save(fullfile(folder,'rmse.mat'),'rmse','lock_rate','cfg');
labels = ["Double",compose("%d-bit fixed",cfg.bits(2:end))];
[snr_db,word_length] = ndgrid(cfg.snr_db,cfg.bits);
method = repelem(labels(:),cases);
metric = reshape(rmse,[],4);
writetable(table(snr_db(:),word_length(:),method,metric(:,1),metric(:,2), ...
    metric(:,3),metric(:,4),lock_rate(:), ...
    'VariableNames',{'snr_db','word_length','method','range_rmse_m','velocity_rmse_mps', ...
    'elevation_rmse_deg','azimuth_rmse_deg','lock_rate'}),fullfile(folder,'rmse.csv'));

plot_metrics(1,{'Range RMSE (m)'},'range_rmse');
plot_metrics(2,{'Velocity RMSE (m/s)'},'velocity_rmse');
plot_metrics([3 4],{'Elevation RMSE (deg)','Azimuth RMSE (deg)'},'angle_rmse');
fprintf('Verified and aggregated %d/%d paired samples in %s\n',total,total,folder);

    function plot_metrics(indices,ylabels,name)
        colors = [0.16 0.16 0.16; 0.00 0.38 0.70; 0.00 0.52 0.43; 0.69 0.34 0.00; 0.63 0.18 0.47];
        style = {'--','-','-','-','-'};
        markers = {'none','o','s','^','d'};
        fig = figure('Visible','off','Color','w', ...
            'Position',[100 100 730+350*(numel(indices)-1) 465]);
        layout = tiledlayout(fig,1,numel(indices),'TileSpacing','compact','Padding','compact');
        for panel = 1:numel(indices)
            ax = nexttile(layout);
            hold(ax,'on');
            line = gobjects(1,methods);
            for k = [methods:-1:2 1]
                line(k) = semilogy(ax,cfg.snr_db,rmse(:,k,indices(panel)), ...
                    'Color',colors(k,:),'LineStyle',style{k},'Marker',markers{k}, ...
                    'MarkerSize',7,'LineWidth',1.5);
            end
            ax.YScale = 'log';
            ax.FontSize = 12;
            grid(ax,'on');
            box(ax,'on');
            xlabel(ax,'Input SNR (dB)');
            ylabel(ax,ylabels{panel});
        end
        legend_box = legend(ax,line,labels,'Orientation','horizontal');
        legend_box.Layout.Tile = 'south';
        if startsWith(cfg.mode,'smoke')
            title(layout,'Smoke test');
        end
        exportgraphics(layout,fullfile(folder,[name '.png']),'Resolution',240);
        savefig(fig,fullfile(folder,[name '.fig']));
        close(fig);
    end
end
