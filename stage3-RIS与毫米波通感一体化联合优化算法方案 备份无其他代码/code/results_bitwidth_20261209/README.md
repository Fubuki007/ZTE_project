# 感知 RMSE 与定点位宽对照

本包包含四张独立图、MATLAB 源码、逐帧误差和汇总数据。每张图均提供 PNG、矢量 PDF 和可编辑 MATLAB FIG。

| 图 | 文件名（不含扩展名） | 纵轴单位 |
|---|---|---|
| 距离 RMSE | `range_rmse_vs_word_length` | m |
| 速度 RMSE | `velocity_rmse_vs_word_length` | m/s |
| 俯仰角 RMSE | `elevation_rmse_vs_word_length` | ° |
| 方位角 RMSE | `azimuth_rmse_vs_word_length` | ° |

解压后，`figures/` 存放四张独立图，`data/` 存放汇总 CSV 和逐帧 MAT 数据，`code/` 存放绘图入口、固定点工具、估计器和仿真脚本。

## 重新绘图

在 MATLAB 中将当前文件夹设为解压后的根目录，运行以下两行。绘图使用随包附带的逐帧仿真误差，会重新核对 RMSE，再生成四张独立图。服务器采用 R2022b 生成数据。绘图仅需 MATLAB，可离线运行。完整仿真的原始浮点 RIS 优化还需要 Optimization Toolbox。

```matlab
addpath(fullfile(pwd,'code'));
plot_fixed_word_length('redraw',fullfile(pwd,'figures'),fullfile(pwd,'data'));
```

## 数据与结论

- 三期仿真采用输入 SNR **+10 dB**、**60 个配对样本**、12,672 个子载波、CPI 256 个 OFDM 符号、4×4 收发阵列及 16×16 RIS。横轴为实际仿真的 8、12、16、24、32 位，纵轴为对应 RMSE，使用对数刻度。水平虚线分别表示两条链路各自的双精度基线。
- `data/bitwidth_evidence.mat` 保存尺寸为 **60×6×4×2** 的逐帧均方误差数组 `mse`，四个维度依次为样本、精度、指标和链路。精度顺序是双精度、24、16、12、8、32 位，指标顺序与上表一致，链路顺序是无 RIS 粗估计、RIS 辅助精估计。矩阵按帧取均值再开平方即为图上 RMSE。文件也保存了随机种子、配置和源版本。
- 32 位按原种子补跑。实部与虚部各使用 32 位有符号定点编码，长点积拆为 16 位块进行加宽累加，PDHG 波束求解的内部状态也使用 32 位。其余位宽使用已验收的逐帧数据。各档仍是 MATLAB 定点数值仿真，部分标量函数使用浮点参考。
- `data/bitwidth_rmse.csv` 中 `word_length=0` 对应双精度。`ris_over_no_ris` 为同一位宽下两条链路的 RMSE 比值。`ris_over_ris_double` 为 RIS 辅助定点结果除以其双精度基线。95% 区间对整帧配对重采样 10,000 次得到。
- 以 +10 dB 下的 8 位方位角为例，RMSE 从 0.879° 降到 0.500°，相对降低约 43%。RIS 辅助链路从 8 位到 12 位的 RMSE 降幅明显。两条链路的差异包含第二阶段观测和精估计的收益。结果适用范围为本仿真工况。
- 补跑的 32 位与 24 位在本工况下很接近。RIS 辅助链路的距离、速度、俯仰角和方位角 RMSE 分别为 0.02751 mm、0.0006335 m/s、0.007242° 和 0.01943°。两条链路的 32 位和 24 位结果在四项 RMSE 上的相对差异均小于 0.03%。

源数据由服务器运行产生。随包的 `fixed_rmse_sweep.m` 和 `run_fixed_rmse.sh` 是原仿真入口，`extend_word_length32.m` 补跑同一批样本的 32 位配置。重做原始逐帧对照需另外使用服务器的正式试验断点，离线重绘所需数据已在包内。
