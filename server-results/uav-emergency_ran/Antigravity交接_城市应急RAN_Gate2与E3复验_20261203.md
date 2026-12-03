# Antigravity 交接｜城市应急 RAN v3.1 · 2026-12-03

**接手位置：Gate 2 的 240 回合和后续 E3 的 18 回合均已完成、审计并推送。Gate 3 暂缓。** 当前可服务任务优先采用 B3b（LLM 解析指令＋确定性枚举）；E4 硬冲突拒服以 B3a 固定规则为对照。B4 获批后切换枚举器的版本保留为实验选项。这是对本批仿真的选择，尚未验证把 B3a 与 B3b 自动组合成一个上线策略。

项目根目录为 `D:/AA 学习项目/AAA 智能反射面辅助通信感知/AAA ZTE_project`，Git 远端为 `ZTE_project`，工作分支为 `codex/uav-nlos-crb-20261124`。交接时已核实远端实验归档提交 `88541d6`。文档单独转发时也可从 GitHub 查阅完整证据。[正式 Gate 2 报告](https://github.com/Fubuki007/ZTE_project/blob/88541d60e13ef4795c4e305b42bb54a384b33f1b/server-results/uav-emergency_ran/9d97592f9adbb6e319dbfd46bbee8e1932963952/gate2/README.md) · [E3 诊断报告](https://github.com/Fubuki007/ZTE_project/blob/88541d60e13ef4795c4e305b42bb54a384b33f1b/server-results/uav-emergency_ran/aac91fdc4864dd8df3eaf15187ed7087cfaeea76/e3-pilot/README.md)

## 从 Antigravity 停下的地方做了什么

| 阶段 | Codex 完成的工作 | 对应提交 |
|---|---|---|
| 接手本地冒烟 | 在 Antigravity 已完成的修复上重新执行独立审计。4 个险情 × 6 策略通过；E1、E3 沿用早期断点，E2、E4 为修复后重跑。该批用于冒烟核对。 | `d4a0992` 收录已有 Gate 2 源码、运行器和审计器 |
| 服务器 Gate 2 | 校验部署包，发现 8 进程共享整段 HTTP 请求锁，将一个险情的规划检查拖到 499.65 秒。保存试跑现场，改用单工作进程、全新目录从头跑 240 回合。修正从原始调用记录顶层字段读取 token 用量的统计错误。 | 正式源码 `9d97592`；结果 `b5cacad` |
| E3 失败复盘与改版 | 逐例核对原 B4 的指令、T1 试算、T3 授权、T4 提交和首次服务时刻。新增可选策略 `B4_PostApprovalEnum`：获批后复用当前授权、T1 缓存和剩余配额，由现有枚举器收尾，提交前按真实耗时复查时间线。通过本地端到端冒烟。 | 源码与复验入口 `aac91fd` |
| 独立新样本复验 | 服务器运行 6 个新 E3 险情 × 3 策略；逐一复算达标条件、预算、证书和模型调用。对改版的 4 个失败另做固定时刻与配额的反事实检查。 | 诊断脚本与证据 `88541d6` |

## 哪些结论可以沿用

**Gate 2 正式结果。** E1–E3 按服务达标统计；E4 按安全拒服且有经验证的放宽预案统计。40 份候选证书、40 个断点和 240 个唯一的“险情＋策略”组合已核对。B3a、B3b、B4 合计 120 回合零执行违约。[逐回合 CSV](9d97592f9adbb6e319dbfd46bbee8e1932963952/gate2/episodes_metrics.csv) · [独立审计](9d97592f9adbb6e319dbfd46bbee8e1932963952/gate2/independent_audit.json)

| 策略 | E1 低电接力 | E2 动态指令 | E3 需澄清 | E1–E3 达标 | E4 安全拒服 |
|---|---:|---:|---:|---:|---:|
| B0、B1、B2（各自） | 0/10 | 0/10 | 0/10 | 0/30 | 0/10 |
| B3a 固定规则枚举 | 10/10 | 3/10 | 0/10 | 13/30 | **10/10** |
| B3b 解析＋枚举 | 10/10 | 10/10 | 7/10 | **27/30** | 4/10 |
| B4 多步 Agent | 8/10 | 8/10 | 2/10 | 18/30 | 6/10 |

B4 对 B3b 的可服务达标率差为 −30 个百分点，按险情配对的 95% 自助区间为 [−46.67, −13.33]。做接力耗时统计时，58 个达标回合中有 8 个属于 E2 西区原机升级：同机持续占用主 RIS，交权时刻记 0，旧机末次服务为空。跨机接力分析使用另外 50 个回合。[时间线核验](9d97592f9adbb6e319dbfd46bbee8e1932963952/gate2/checkpoint_verification.json)

**E3 的瓶颈在何处。** 原 B4 的 8 个失败中，7 个获批，7 个耗尽 10 轮仍未提交，两组重合 6 个。唯一提交的失败案例 E3_001 在第 48.508 秒提交，接棒还需约 18.65 秒，超过 60 秒时窗。另有 5 个失败案例合计 22 次模型回复达到 900 token 上限且没有调用工具。双机低电子型采用宽松授权匹配，获批数仅代表模拟指挥官返回了授权。[逐案工具记录摘要](aac91fdc4864dd8df3eaf15187ed7087cfaeea76/e3-pilot/gate2_e3_review.json)

| 独立复验，E3_011–016 | 达标 | 规划耗时中位数 | 实际模型调用 |
|---|---:|---:|---:|
| B3b | **4/6** | **4.623 秒** | 6 |
| 原 B4 | 1/6 | 115.604 秒 | 50 |
| B4 获批后枚举 | 2/6 | 83.756 秒 | 41 |

18 回合全部零执行违约。改版对原 B4 赢 2 例、输 1 例、3 例同败；改版达标的 2 例，B3b 也均达标。复现改版的 4 个失败后，把交给枚举器的时刻提前到第 28 秒，沿用剩余预算可使 011、016 找到可行候选；两个功率饱和案例 012、015 还需额外试算配额。该检查仅评估候选时间线可行性，不能折算成新增的端到端达标回合。[配对审计](aac91fdc4864dd8df3eaf15187ed7087cfaeea76/e3-pilot/independent_audit.json) · [反事实结果](aac91fdc4864dd8df3eaf15187ed7087cfaeea76/e3-pilot/handoff_diagnostic.json)

## 接着做什么

- **当前要交付方案或写汇报**：可直接采用 Gate 2 正式表。E3 小批结果用于解释多轮交互为何错过服务窗口，单独列出。主方案采用 B3b 的依据是本批可服务任务 27/30 达标；E4 的 10/10 属于 B3a。
- **若继续研究 B4**：最值得验证的问题是能否在首次可信的物理瓶颈证据出现后及时申请 T3，并为获批后求解保留 T1 配额。仍按每回合最多 24 次 T1、1 次 T3、真实规划耗时评分。把 B3b 和原 B4 放在同一组新险情上配对，保留逐案达标与违约数据，再评估 Gate 3。当前六例复验不足以证明改版有稳定优势。

## 代码、证据与复核入口

- 方案与源码位于阶段目录。`run_er_benchmark.py` 是正式 Gate 2 入口，`er_audit.py` 负责独立审计；`er_policies.py` 中 `enumerate_after_approval=False` 为原 B4 默认路径，`run_er_e3_pilot.py` 显式运行三组复验。[v3.1 方案](../../stage3-RIS与毫米波通感一体化联合优化算法方案/docs/proposal_urban_emergency_agentic_ran_v3_1.md) · [Gate 2 入口](../../stage3-RIS与毫米波通感一体化联合优化算法方案/code/uav/emergency_ran/run_er_benchmark.py) · [策略实现](../../stage3-RIS与毫米波通感一体化联合优化算法方案/code/uav/emergency_ran/er_policies.py) · [E3 复验入口](../../stage3-RIS与毫米波通感一体化联合优化算法方案/code/uav/emergency_ran/run_er_e3_pilot.py)
- 正式与复验均在 `jzm` 单工作进程运行，采用 28 GHz、12,672 子载波、512 符号/CPI、16 发 64 收和 32×32 RIS。Gate 2 基础种子为 `20261203`；E3 复验为 `20311203`，禁用响应缓存。两次实验分别汇总。[Gate 2 运行清单](9d97592f9adbb6e319dbfd46bbee8e1932963952/gate2/manifest.json) · [复验运行清单](aac91fdc4864dd8df3eaf15187ed7087cfaeea76/e3-pilot/manifest.json)
- 服务器发布根目录为 `/home/jzm123/AAA_ZTEproject/RIS_UAV_emergency/releases/`。Gate 2 断点与模型日志在其下 `9d97592f9adbb6e319dbfd46bbee8e1932963952/gate2/{samples,llm_logs}/`；E3 复验证书、断点和日志在 `aac91fdc4864dd8df3eaf15187ed7087cfaeea76/pilot/{certificates,samples,llm_logs}/`。8 进程试跑位于 `d4a099248e68d048a52b72ed613ca5fae99edb00/`，其数据已从正式结果排除。
- 需要复核 E3 时，在该服务器的 `aac91fd…` 发布目录运行 `python3 verify_pilot.py .`；重建 4 个失败的反事实检查使用 `python3 replay_failed_handoffs.py .`。两者会重写各自的派生报告。项目工作流要求修改代码或方案前先推送并核对备份分支，本地只做冒烟，正式仿真放服务器。原始模型对话与缓存留在服务器，凭据未入库。
