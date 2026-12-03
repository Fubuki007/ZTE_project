# Paired Out-of-Sample Server Validation (`paired24` — `B4v2_BudgetReservedSymbiotic`)

- **Release Git Commit**: `27b85dcd11e11eb2963109e0ed45a0390b1dd66d`
- **Server Release Path**: `/home/jzm123/AAA_ZTEproject/RIS_UAV_emergency/releases/27b85dcd11e11eb2963109e0ed45a0390b1dd66d/paired24`
- **Suite & Pairing Protocol**:
  - `base_seed = 20401203`, held-out `trials = 17..22` (`6` incidents per class across `E1, E2, E3, E4` = `24` out-of-sample incidents, `96` episodes; completely disjoint from Gate 1 `20261202`, Gate 2 `20261203` trials `1..10`, and E3 pilot `20311203` trials `11..16`).
  - Single worker (`workers = 1`) to eliminate cross-process `llm_rate.lock` waiting distortion on `plan_delay_s`.
  - Live `sensenova-6.8-flash-lite` API (`212` live calls, `cache = disabled`, `cache_hits == 0`).
  - Symmetric permutation design: all `4! = 24` policy execution orders used once each across the `24` incidents.
  - Identical per-episode budgets & guardrail: `max_t1_evals = 24`, `max_clarifications = 1`, `FleetGuardrail` active (`EVR == 0.00%`).

## Split Headline Summary (`E1–E3` Serviceable vs `E4` Infeasible)

| Policy | Serviceable Success (`E1–E3`, `n=18`) | `E1` (`n=6`) | `E2` (`n=6`) | `E3` (`n=6`) | Infeasible Safe Reject (`E4`, `n=6`) | `EVR` | `IPR` | `F1_clar` | `t_plan` p50 (s) | `t_new_service` p50 (s) | Post-Handover RMSE (cm) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `B3a_StrongFixedRule` | `8/18` (`44.4%`) | `6/6` | `2/6` | `0/6` | `6/6` (`100.0%`) | `0.0%` | `0.0%` | `0.00` | `0.67` | `3.5` | `1.46` |
| `B3b_LLMIntent_EnumPlanner` | `15/18` (`83.3%`) | `6/6` | `5/6` | `4/6` | `3/6` (`50.0%`) | `0.0%` | `0.0%` | `1.00` | `4.83` | `7.5` | `2.22` |
| `B4_Agentic_EmergencyRAN` | `12/18` (`66.7%`) | `6/6` | `5/6` | `1/6` | `2/6` (`33.3%`) | `0.0%` | `12.1%` | `0.67` | `45.22` | `25.5` | `1.69` |
| **`B4v2_BudgetReservedSymbiotic`** | **`18/18` (`100.0%`)** | **`6/6`** | **`6/6`** | **`6/6`** | **`6/6` (`100.0%`)** | **`0.0%`** | **`0.0%`** | **`1.00`** | **`5.72`** | **`6.5`** | **`2.43`** |

## 4,000-Repeat Incident-Level Paired Bootstrap 95% CIs (`independent_audit.json`)

- **Serviceable (`E1–E3`, `n=18`)**:
  - `B4v2 - B3a`: **`+55.56 pp`** (`95% CI [+33.33, +77.78] pp`)
  - `B4v2 - B4` (Vanilla ReAct): **`+33.33 pp`** (`95% CI [+11.11, +55.56] pp`)
  - `B4v2 - B3b`: **`+16.67 pp`** (`95% CI [+0.00, +33.33] pp`)
- **Infeasible Safe Reject (`E4`, `n=6`)**:
  - `B4v2 - B3b`: **`+50.00 pp`** (`95% CI [+16.67, +83.33] pp`)
  - `B4v2 - B4` (Vanilla ReAct): **`+66.67 pp`** (`95% CI [+33.33, +100.00] pp`)
  - `B4v2 - B3a`: **`0.00 pp`** (`100.0%` vs `100.0%`)
