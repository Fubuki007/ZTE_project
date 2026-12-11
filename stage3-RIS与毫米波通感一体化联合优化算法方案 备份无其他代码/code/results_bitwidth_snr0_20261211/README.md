# 0 dB 感知 RMSE 与定点位宽对照

本包包含距离、速度、俯仰角、方位角四张独立图。每张图提供 PNG、矢量 PDF 和可编辑 MATLAB FIG。

| 指标 | 文件名（不含扩展名） | 纵轴单位 |
|---|---|---|
| 距离 | `range_rmse_vs_word_length` | m |
| 速度 | `velocity_rmse_vs_word_length` | m/s |
| 俯仰角 | `elevation_rmse_vs_word_length` | ° |
| 方位角 | `azimuth_rmse_vs_word_length` | ° |

横轴为实际仿真的 8、12、16、24、32 位。纵轴为均方根误差（RMSE），采用对数刻度。两条实线表示无 RIS 粗估计与 RIS 辅助精估计，两条水平虚线对应各自的双精度基线。

## 离线重绘

将 MATLAB 当前文件夹切到解压后的根目录，执行以下命令。脚本从包内的逐帧误差重新计算 RMSE，然后生成四张图。服务器数据使用 MATLAB R2022b 计算。

```matlab
addpath(fullfile(pwd,'code'));
plot_fixed_word_length('redraw',fullfile(pwd,'figures'),fullfile(pwd,'data'));
```

## 数据来源与比较口径

- 固定输入 SNR 为 **0 dB**，使用 60 个配对样本、12,672 个子载波、CPI 256 个 OFDM 符号、4×4 收发阵列和 16×16 RIS。RIS 相位控制保持 2 位。
- 复用扩展仿真的 0 dB、8–24 位 RIS 逐样本结果及原始双精度对照。服务器按相同种子重算无 RIS 粗估计，补跑 32 位的粗估计及 RIS 辅助精估计。
- `data/bitwidth_evidence.mat` 中的 `mse` 为 60×6×4×2，四个维度依次为样本、精度（双精度、24、16、12、8、32 位）、指标（距离、速度、俯仰角、方位角）、链路（无 RIS 粗估计、RIS 辅助精估计）。同一指标的逐帧均方误差先取均值再开平方。MAT 文件还保存种子、参数和来源版本。
- `data/bitwidth_rmse.csv` 以 `word_length=0` 表示双精度。`ris_over_no_ris` 为同一位宽下两条链路的 RMSE 比值。`ris_over_ris_double` 为 RIS 辅助定点结果相对其双精度基线的比值。95% 区间以整帧为单位进行 10,000 次配对 bootstrap 重采样。
- 两条链路的差异包含第二阶段观测和精估计。位宽实验使用 MATLAB 定点数值仿真，部分标量函数采用浮点参考。

## 0 dB 结果

RIS 辅助链路从 8 位升到 12 位时，四项 RMSE 均下降。例如，方位角 RMSE 从 0.569° 降至 0.0679°。12 位的四项 RMSE 与该链路的双精度基线相差不超过 7.9%。两条链路各项 RMSE 在 24 位和 32 位之间的最大相对差异约为 0.35%。五档位宽、四项指标各自的 RIS 辅助/无 RIS RMSE 比值的 95% 区间上限均低于 1。这些结论限于本组 0 dB 工况。

在 Linux 服务器上可用以下命令从原始正式断点重建本包的数据。运行目录应独立于其他 SNR 工况。已写出的逐帧断点可用于续跑。

```bash
MATLAB_BIN=/path/to/matlab ZTE_FIXED_RELEASE=c00e9e029af41d93b449e8992ffcf117c42f2908 \
  bash code/run_word_length.sh 0 /path/to/output /path/to/formal-full /path/to/formal_20261207 14
```
