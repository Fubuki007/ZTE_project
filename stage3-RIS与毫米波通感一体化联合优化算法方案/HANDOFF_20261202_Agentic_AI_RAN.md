# 项目交接文档（2026-12-02）· UAV-RIS 宽带通感一体化 & Agentic AI-RAN

> **用途**：供新开对话直接读取并无缝接手工作。严禁包含任何 API Key 或本地凭据。

---

## 一、仓库、分支与运行环境速查

- **本地工作区**：`d:\AA 学习项目\AAA 智能反射面辅助通信感知\AAA ZTE_project`
- **Git 远端**：`ZTE_project`（`https://github.com/Fubuki007/ZTE_project`）
- **当前活跃分支与已核对远端 HEAD**：
  - 分支：`codex/uav-nlos-crb-20261124`
  - 已推送核对哈希：`45ed902b18fd22ca9587fdac5d2cda5d4e01fbda`
  - 备份分支：`codex/pre-multiframe-v2-20261202`（`14f9185`）、`codex/pre-agentic-ppt-20261130`（`27b3bf9`）
- **本地工具**：Python `D:\Python\python.exe`，MATLAB `E:\Matlab R2024a\bin\matlab.exe`
- **远程计算服务器**：
  - SSH：`ssh -i "$env:USERPROFILE\.ssh\codex_zte_automation_ed25519" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes jzm123@100.120.122.2`
  - 资源：64 核 CPU / 62 GiB RAM，MATLAB `/home/jzm123/MATLAB/R2022b/bin/matlab`
  - 远端发布根目录：`/home/jzm123/AAA_ZTEproject/RIS_UAV_agentic/releases/`
  - LLM 凭据位置：本地与服务器均存在未入库的 `~/.agentic_ran_llm.env`（默认模型 `sensenova-6.8-flash-lite`，`thinking: disabled`；严禁打印或入库）

---

## 二、必须死守的项目规范（`AGENTS.md`）

1. **改代码前先远端备份**：检查 Git 状态，提交并推送至 GitHub 备份分支，用 `git ls-remote` 核对远端提交后再开工；阶段成果及时 commit/push，明确说明备份范围与未包含内容，**不得把仅本地 commit 当成远端备份**。
2. **服务器跑全量、本地仅冒烟**：禁止用缩水结果冒充正式结果；服务器实验必须保存参数、随机种子、逐样本断点、日志和真实进度。
3. **冻结物理底座一字不改**：`stage3-RIS与毫米波通感一体化联合优化算法方案/code/uav/nlos_crb/`（release `691743ee`）**严禁修改**。
4. **科学诚实**：允许新方法持平或为负，绝不为了赢而故意削弱规则基线或隐藏负面数据；任何物理假设、近似和预算都必须显式记录。

---

## 三、已完成且经独立审计的核心资产（直接复用，勿重复造轮子）

### 1. 冻结物理层底座（`code/uav/nlos_crb/`，release `691743ee`）
- **规格**：28 GHz、12,672 全子载波（`B = 1.52064 GHz`）、`16 Tx / 64 Rx`、`32×32` 纯无源 2-bit RIS（`D_F = 11.0 m`，远场 `≥ 14.0 m`）、总发射功率 `≤ 1 W`、300 m 高楼街谷 + 12 m 盲区小巷、`512` 符号/CPI（`4.57 ms`）。
- **核心成果**：900 场全带宽实测纯盲区成功率 `88.9%`、中位误差 `3.84 cm`（8 组半面反相斜扫破除左右模糊 + 全带宽延迟窗保能 99%）。

### 2. 第一版 Agentic AI-RAN 全量审计结果（`code/uav/agentic_ran/`）
- **全量归档**：`server-results/uav-agentic_ran/4d478fb066f713ff8c6f98042324a6d99cb68d93/full/`（6,200 行，`EVR = 0.00%`，独立审计通过）。
- **核心复用组件**：
  - `ar_rx_observable.m`：纯可观测接收机（零真值泄漏），支持双目标独立 `rcs_true_vec`、`5×5 / 7×7` 精确 175 符号码本、同帧同网严格校验的 2 帧非相干平均（归档门限 `5×5 = 13.41 dB`、`7×7 = 13.54 dB`、`Erlang-2 = 11.01 dB`，经验虚警率 `0`）以及 2D 粗扫谱指纹。
  - `ar_llm_client.py`：SenseNova OpenAI 兼容客户端，含 `thinking: disabled`、`fcntl.flock` 跨进程限速（1,675 次并发调用 0 次 429）、断点缓存与 trace。
  - `ar_guardrail.py` & `audit_agentic_ran.py`：确定性护栏 + `PersistentMatlabBridge` + 4,000 次配对 Bootstrap 95% CI 框架。
- **汇报 PPT 交付物**：
  - 34 页完整通俗版：`stage3-RIS与毫米波通感一体化联合优化算法方案/ppt/deliverables/RIS_通感一体化_定位全流程_结果补充_20261130_v6_Agentic_AI_RAN_通俗汇报版.pptx`
  - 仿第 22 页风格独立流程图：`stage3-RIS与毫米波通感一体化联合优化算法方案/ppt/deliverables/Agentic_AI_RAN_端到端全流程图_仿第22页风格.pptx`

### 3. 多帧动态跟踪（8-CPI）Gate 1 & Gate 2 诊断成果（`code/uav/agentic_ran/mt_*`）
- **归档结果**：`server-results/uav-agentic_ran/mt_gate2_f269a929/`（32 条独立 8-CPI 轨迹 × 5 策略 = 160 条 + `doppler_check.json`）。
- **已验证的关键物理与工程事实**：
  - 严格按 `10 m/s` 物理飞行推进（每 `0.4 s` 最多 `4.0 m`，零当帧瞬移）+ 4,800 符号池按次实扣 + 逐帧状态清零 + 独立双目标 RCS + 粗/精卡尔曼更新。
  - **多普勒边界**（`doppler_check.json`）：粗扫（`62.5 µs`）在 `8 m/s` 下仅亏 `0.12 dB`；精估单配置（`285.9 µs`）在 `4 / 6 / 8 m/s` 分别亏 `0.66 / 1.52 / 2.78 dB`（需速度辅助去斜）。
  - **重要负面/边界发现（不可忽视）**：
    - `B0_OpenLoop_Static` 连续丢 ≥2 帧高达 `78.12%`，`B2_SingleFrame_Rule`（原地 `5×5 NC2`）压到 `25.0%`，`B3_StrongMultiFrame_Rule` 在拐角遮挡 `S3` 靠真实物理换位进一步压到 `12.5%`（RMSE `0.393 m`）；
    - `widen_7x7` 在 175 符号等预算下因亏 5–6 dB 实测 `0/15` 全败；
    - 无护栏纯 LLM（`B1`）违约率 `EVR = 84.38%`；
    - 帧级 `B4_Agentic_Tracking_LLM` 实测延迟 `p50 = 6.67 s`（远超 `0.4 s` CPI），且因 `flash-lite` 偷懒跳过 `69/108` 异常帧导致连续丢帧率 `56.25%` 显著输给规则——**证实低维纯数值快环不应交给 LLM**。

---

## 四、已明确排除的死胡同（新对话切勿再推荐！）

1. **同孔径局部流体天线（FAS）**：2026-11-04 已跑过 3,900 样本全量实验（`code/fas/localization/FINAL_RESULTS.md`），仅 `2.6%–3.6%` 定位收益（2.4 mm），撑不起核心创新。
2. **单机 3 参数模糊工单（旧 Track B）**：只有 1 架无人机 3 个参数时像“给简单表单套聊天壳子”，用户已明确不走该路线。
3. **伪文本包装（如把标准 UTM 电子围栏、OAM 告警码、V2X 坐标强行改成散文喂给 LLM）**：真实工程全为结构化协议，严禁硬造伪需求。
4. **火车进隧道等高速/长隧道场景**：与 `10 m/s` UAV 航速、28 GHz 多普勒及无源 RIS 几十米双跳有效距离严重冲突。

---

## 五、当前已定下来的新方向与待办起点

- **用户已确认主线**：**剧本 A — 城市应急抢险「多无人机 × 多 RIS」协同通感编排（Symbiotic Agentic AI-RAN v3.0）**
  - 对应国际 6G `Agentic AI-based RAN` 标准范式：O-RAN Non-RT RIC 慢环（10–30 s 级，天然匹配 LLM `3–6 s` 延迟）负责把动态多变的应急指挥高层意图拆解、调用多专业工具做 what-if 试算与冲突仲裁/必要澄清，经全网确定性物理护栏（`EVR = 0.00%`）后下发，底层每架无人机毫秒级复用冻结 `nlos_crb` + `ar_rx_observable` 宽带底座。
- **已完成的直观 3D 系统模型（已修完视角、对比度、RIS 贴墙与阶段时序，统一为剧本 A）**：
  - `stage3-RIS与毫米波通感一体化联合优化算法方案/ppt/deliverables/城市片区多机多RIS_Agentic_AI_RAN_3D系统模型.html`
- **已起草待用户最终拍板的 v3.0 方案**：
  - `C:\Users\Fubuki\.gemini\antigravity\brain\b411ef3c-9795-4bf9-8710-5533460d7833\proposal_urban_emergency_agentic_ran_v3.md`
  - 核心组成：6 栋 26–30 m 大楼 / 3 面贴墙 `32×32` 2-bit RIS（严格排他互斥）/ 3 架应急 UAV（防撞 `≥ 12 m`、远场 `≥ 14 m`、`P ≤ 1 W`、返航电 `≥ 20%`、物理航速 `10 m/s`）/ 应急指挥车高清回传（`≥ 13 dB`）+ 救援队员终端（`≥ 10 dB`）+ 东巷/北区盲区救援无人车。
  - 待新对话首要确认与推进：
    1. 审视并打磨 `proposal_urban_emergency_agentic_ran_v3.md`（重点核查：E1–E4 险情里 LLM 相对强多机规则 `B3a` 和单步 LLM `B3b` 的决定性作用是否足够硬、不流于形式，以及是否需要更换比 `sensenova-6.8-flash-lite` 更强的推理模型）；
    2. 确认后先按 `AGENTS.md` 推送 Git 备份分支，再在 `code/uav/emergency_ran/` 下按 **Gate 1（本地冒烟 + 30 项全网护栏对抗）→ Gate 2（服务器 40 险情诊断）→ Gate 3（服务器全量）** 稳步推进。
