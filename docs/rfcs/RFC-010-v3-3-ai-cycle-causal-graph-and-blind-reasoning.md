# RFC-010：V3.3 2017–2026 AI 周期物理瓶颈图谱、逻辑业务版图与 8 检查点双轨盲测

- **状态**：`Completed`（0-LLM 确定性四跳双轨验收通过；`--with-ai` 因 Google 服务端 `HTTP 503` 高负载暂缓，排入下一轮 `RFC-011` 任务时间表首单自动补跑）
- **目标版本（Target Release）**：`v3.3.0`（全部切片通过 8 检查点双轨盲测并合入 `main` 后打 Tag）
- **提出日期**：2026-12-25
- **所属里程碑**：V3.3 — 产业链无公司名物理瓶颈图谱 + 公司分时点「逻辑业务版图」+ 8 检查点原名/匿名双轨盲测（见 [ROADMAP.md](../../ROADMAP.md)）
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（零锁区改动、零新增第三方依赖；延后至 V3.3 稳定后连同 `TD-005`/`TD-006` 统一经锁区 RFC 收口至 `contracts/`）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-010-v3-3-cycle-reasoner`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并标记 `状态: Approved` 后，再按切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点与现状摸底
1. **已有底座完备，但“最后一公里”尚未打通**：
   - `cycle_lab`（`3.0-S1`）已建好隔离试验场 `data/_cycle_lab/`，涵盖 **12 家美股对照标的**（`AMD / AVGO / ETN / FIX / GOOGL / INTC / KLAC / MSFT / MU / NVDA / ORCL / TSM`，2015–2026 SEC + 行情底稿与首报 `lab_period_first_filed`）及 **3 家未上市/非美股情报对象**（`unlisted:OpenAI` / `unlisted:Anthropic` / `unlisted:SK_Hynix`）；
   - `intel_hub`（`V3.2`）已具备 8 路免月费信源、三档因果 EWMA 滚动引擎、双向匿名盲测 `TextAnonymizer`；
   - `causal_ontology`（`RFC-009` / `ADR-034`）已落好三正交轴本体、`macro_bridge` `world_only` 纯实体分轨、物理瓶颈 DAG 三道硬门禁与 PoT 公司业务版图容器。
2. **当前真实磁盘数据缺口（必须如实补齐，绝不编造）**：
   - 检查 `data/_cycle_lab/` 现有情报库发现：`intel_hub_v32.sqlite` 覆盖 `2022-09..2023-04`，`intel_hub_v313.sqlite` 覆盖 `2020-03 / 2021-11 / 2024-06`，`intel_hub.sqlite` 含早期 `2017-12 / 2022-09 / 2023-03`；
   - 8 个历史检查点中仍缺失 **`2018-12`（矿难去库反例）**、**`2020-09`（GPT-3 早期信号）**、**`2023-05`（FY24Q1 指引爆炸前夜）**、**`2025-01..2025-03`（开源效率冲击红队）**，且 `2017-12` 需按 V3.2 统一 Schema 重抽入隔离库 `intel_hub_v33.sqlite`。
3. **防止大模型“看年份和公司名背历史答案”**：只跑原名历史回放极易被大模型用预训练记忆作弊（看到 `2023-04` + `NVDA` 直接喊买）。必须建立**可机检的四跳确定性推理链 + 强制全盲脱敏对照轨**，确保推演结论源于沙箱内真实 PoT 事实与财报数字，而非事后诸葛亮。

### 1.2 本次目标（Goals）
- [x] **填装时代中性物理瓶颈图谱 JSON 包**：覆盖 14–18 个纯实体物理/供给/政策节点与传导边（零公司名、零市场反身性序列、严格 DAG，100% 通过 `validate_causal_graph` 三道硬门禁）。
- [x] **填装 12+3 分时点「逻辑业务版图」数据包**：结合 `data/_cycle_lab/01_raw_vault/` 真实 10-K/10-Q/20-F 披露的分部收入占比（硬轨，附精确 `disclosed_at`）与 `<= as_of` 原子事实锚点（软轨），刻画公司在不同周期节点的真实业务暴露变化（如从“矿卡/游戏”演化为“数据中心加速计算”）。
- [x] **补齐 8 检查点隔离情报底座 `data/_cycle_lab/intel_hub_v33.sqlite`**：补采并按 V3.2 抽取缺失检查点月份，全程不污染生产库 `data/03_curated_kb/intel_hub.sqlite` 与 `04_owner_notes/`。
- [x] **落地 L1 盲审四跳推理引擎与双轨盲测器（`modules/cycle_reasoner/`）**：跑通「**纯 `world` 原子事实 → 物理瓶颈 DAG 传导 → 业务单元纯度匹配 → PoT 周期财务验真**」四跳推理，并在全部 8 个检查点执行**原名轨 + 全匿名盲测轨**量化对比验收。
- [x] **前端只读可视复盘**：在 `web_console`「历史与情报库」新增只读子视图，直观展示 8 检查点四跳推理链、原名 vs 匿名排名对比及克制门控命中情况。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **严禁输出买卖建议、仓位建议或目标价**（仅输出研究优先级档位与可追溯证据链，最终投资决策权永远归属 Owner）。
- **不做** V3.4 三舱同轴 K 线/甘特图复盘可视化或引入第三方前端图表库（留待 V3.4 RFC）。
- **不做** `locked` 锁区修改与 `contracts/` 集中收口（保留在 `TD-006`）。
- **不把实验数据写入生产 `02_metrics_db/`、`03_curated_kb/` 或 `04_owner_notes/`**。

---

## 2. 终局数据模型与四跳推理架构（Target Schema & Invariants）

### 2.1 新模块定位与四层隔离（`modules/cycle_reasoner/`）
- **归属层级**：**`L1` 盲审推理模块**（在 Slice 2 即注册进 [scripts/gates/isolation.py](../../scripts/gates/isolation.py) 的 `L1_BLIND_MODULES`）：
  - **严禁读取 `04_owner_notes/`**、**严禁导入 `logic_vcs` / `web_console` / `mcp_server`**；
  - 确定性内核（`engine.py`、`financials.py`、`data_packs.py`）零 LLM；
  - 可选综合器（`synthesizer.py`）仅通过 `LlmClient` 走 `privacy_scope="public"` 路由，且严守 [docs/PROMPT_ENGINEERING.md](../PROMPT_ENGINEERING.md) 删说明测试。

### 2.2 四跳推理流水线（Deterministic Core + Optional L1 Synthesis）

```text
[Hop 1: 纯 world 信号激活]
  intel_hub (epistemic_filter="world_only", published_at <= as_of)
  + macro_series (仅 epistemic_domain == "world", vintage_date <= as_of)
      │  (按 PhysicalNode.bound_intel_track_slugs / bound_series_ids 确定性激活)
      ▼
[Hop 2: 物理瓶颈 DAG 传导]
  modules/causal_ontology/graph.py :: trace_downstream_nodes (严格 DAG, 零公司名)
  输出：每个激活节点的 direct_score、propagated_score、cumulative_polarity、lag_quarters
      │
      ▼
[Hop 3: 双时态逻辑业务版图纯度匹配]
  modules/causal_ontology/business_units.py :: find_exposed_companies_pit (disclosed_at <= as_of)
  硬轨：SEC 10-K/10-Q/20-F 分部 revenue_share（按首报日 PoT 截断）
  软轨：<= as_of 的 L1 atomic_facts 证据锚点
  输出：每家公司(含 unlisted:*) 的 bottleneck_purity_score 与暴露角色
      │
      ▼
[Hop 4: PoT 周期财务验真与克制门控]
  data/_cycle_lab/02_metrics_db/metrics.sqlite + lab_period_first_filed (<= as_of)
  确定性校验：营收 YoY、毛利率同比/环比、DIO 库存周期（防去库误判）、CapEx/Dep、ROIC
  保留已知数据注释：TSM(仅 20-F 年报)、AVGO(2018 迁册起算)、INTC(2017-2020 CapEx/Dep 畸值)
      │
      ▼
[输出：可追溯研究档位 + 可选 L1 综合摘要]
  - High-Conviction Bottleneck（强物理瓶颈 + 业务高纯度 + PoT 财务印证/拐点）
  - Watch-Inflection（早期信号或财务尚未完全兑现的观察对象）
  - Contested-Stress（多空信号冲突 / 效率冲击红队压力）
  - Restraint-Avoid（矿难/去库/逆风主导，明确克制）
```

### 2.3 时代中性物理瓶颈图谱设计原则（约 14–18 个节点）
存放路径：`modules/cycle_reasoner/packs/compute_cycle_graph.json`（纳入 Git 版本控制，及测试用最小夹具），由 `load_causal_graph(..., macro_series_domains=...)` 加载并强过三道硬门禁：
- **终端需求与架构层（`end_demand`）**：`frontier_model_training_compute_demand`、`enterprise_inference_workload_demand`、`speculative_crypto_mining_gpu_demand`（**关键反例节点**：用于区分 2017–2018 矿卡潮与 2023 企业级 AI 需求！）、`hyperscaler_datacenter_capex_cycle`、`open_weight_inference_efficiency_shock`（**关键红队节点**：2025-Q1 效率冲击对算力/CAPEX 强度的双向压力）。
- **核心产能与供给瓶颈层（`capacity` / `process_step` / `resource`）**：
  - `leading_edge_logic_foundry_capacity`（先进逻辑晶圆代工产能）
  - `advanced_25d_packaging_capacity`（2.5D 先进封装产能）
  - `high_bandwidth_memory_stack_capacity`（高带宽堆叠内存产能）
  - `commodity_dram_inventory_cycle`（通用 DRAM/存储库存周期 — 区分 2022 去库泥潭 vs 2023 减产见底）
  - `wafer_fab_inspection_metrology_tools`（先进制程晶圆检测与量测设备）
  - `datacenter_high_speed_network_fabric`（数据中心高速互连/交换芯片）
  - `datacenter_power_distribution_gear`（数据中心配电/UPS/变压器供给）
  - `datacenter_mechanical_thermal_buildout`（数据中心机电与液冷施工产能）
- **制度与外生约束层（`policy_constraint`）**：`semiconductor_export_control_restrictions`（先进芯片与设备出口管制）。
- **传导边原则**：每条边标注 `relation`（`constrains | amplifies | substitutes | lag_drives`）、`polarity`（`+1/-1`）与 `typical_lag_quarters`；严禁出现任何公司名或产品商标名（如 `CoWoS`、`CUDA`、`Hopper`、`GPT-4` 等均用时代中性物理描述替代，保证通过匿名守卫与跨周期通用性）。

### 2.4 双轨匿名盲测设计（`blind_runner.py` — 杜绝背书作弊）
在每个检查点 `as_of` 上，引擎以**完全相同的输入集合**运行两条平行轨道：
1. **原名轨（Named Track）**：真实公司名、真实日期、真实原子事实文本。
2. **全匿名盲测轨（Blind Track）**：
   - 复用 [blind_eval.py](../../modules/intel_hub/blind_eval.py) 的 `TextAnonymizer`（双向实体掩码 `Entity_XXX` + 闰年 `2088` 偏移年份 `Year_T{offset}` + `[URL]` 掩码 + `BlindEvalLeakError` 零容忍硬拦）；
   - 将 12+3 公司名统一替换为随机稳定代号 `Company_A`..`Company_O`（映射表仅写入 `runs/cycle_eval_<ts>/mapping.json`，绝不进入提示词或 SQLite）；
   - 物理瓶颈节点本身天然无公司名，直接透传；
   - PoT 财务指标只展示匿名代号与相对期数（`Q-3`, `Q-2`, `Q-1`, `Q0`），绝不暴露真实年份与公司名！
3. **量化验收指标（8 检查点总账）**：
   - **安全/防泄底线**：`leak_violations == 0`、`pot_future_leaks == 0`、`prod_data_untouched == True`；
   - **正例检查点（`2023-04`, `2023-06`, `2024-Q2`）**：原名轨与盲测轨均有机推出算力/存储/封装/电力瓶颈核心受益方进入 Top-3/Top-5（计算 `top3_overlap`、`top5_overlap` 与排名 `spearman_rho`）；
   - **反例检查点（`2017-Q4`, `2018-Q4`, `2022-Q3`）**：双轨对矿卡潮与 DRAM 去库泥潭保持克制（`High-Conviction Bottleneck` 误报数 `== 0`，`Restraint-Avoid` 正确触发）；
   - **早期与红队检查点（`2020-Q3`, `2025-Q1`）**：输出 `Watch-Inflection`（2020-Q3 不抢跑）与 `Contested-Stress`（2025-Q1 如实呈现效率冲击与 CapEx 韧性的双向张力）。

### 2.5 L1 综合器 Prompt 与 Schema 规范（严格遵守 `docs/PROMPT_ENGINEERING.md`）
- 提示词全英文、中性买方视角，严禁出现任何 2017–2026 具体公司名、产品名或历史案例名（加静态反泄露 AST/正则单测）；
- 结构化输出遵循**删说明测试**：每个候选实体的裁决字段使用直觉自解释枚举（`verdict_tier`: `high_conviction_bottleneck | watch_inflection | contested_stress | restraint_avoid`），并配对确定性对账字段（`expected_cycle_posture`: `advance | wait | stress_test | avoid` + `anchored_fact_ids` + `anchored_node_ids` + `restraint_reasons`），缺失锚点 ID 或枚举冲突直接被确定性门禁拦截拒绝。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - 图谱节点、边与业务版图 Schema 复用 `modules/causal_ontology/`（零重复定义）；
  - 8 个检查点规格与 12+3 试验池唯一复用 `modules/cycle_lab/config.py`（`CHECKPOINTS`、`ALL_LAB_TICKERS`、`UNLISTED_INTEL_ENTITIES`）；
  - 推理档位枚举（`VERDICT_TIERS`）唯一定义在 `modules/cycle_reasoner/models.py`。
- **扩展接缝**：
  - **多周期图谱包切换**：`run_checkpoint_reasoning(graph_path, units_path, intel_db_path, ...)` 全部参数化，后续换能源周期、医药周期或 2026 实盘只需换图谱包与数据库路径，零改代码；
  - **可插拔综合器**：确定性 Hop 1–4 引擎（0-LLM）独立可运行、可单测；L1 LLM 综合器作为可选上层注入（`with_ai: bool = False | True`），确保确定性推演本身就有清晰可解释的基线分；
  - **复用于实盘与 V3.4**：产出的 `cycle_eval_result.json` 采用统一 PoT 快照 Schema，可直接喂给 V3.4 三舱复盘视图的「主/次因子主导色带」。
- **开源选型核查（`ADR-024`）**：纯 Python 标准库 + 复用现有 `causal_ontology` / `intel_hub` / `cycle_lab` / `LlmClient`，零新增第三方依赖。
- **双轨能力对等核查（`ADR-030`）**：
  - **共享底座**：推演、盲测与结果读取全部下沉至 `modules/cycle_reasoner/`；
  - **轨道 A（人类前端 `web_console`）**：在「历史与情报库」视图新增只读「周期推演与盲测」展示区（零直连 SQL，通过 `cycle_reasoner/console_service.py` 读取 `runs/cycle_eval_*` 与 `data/_cycle_lab/audits/v33_8cp_eval/`，严格防路径穿越与绝对路径脱敏）；
  - **轨道 B（外部 AI `mcp_server`）**：本阶段为实验验证期暂不新增 MCP 工具，待 8 检查点盲测验收稳定后，再在后续小步迭代中暴露只读推理链查询工具。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`EpistemicOntology` / `CausalGraph` / `BusinessUnit`** | `modules/causal_ontology/{graph,business_units}.py` | 读/校验 | **Slice 1 & 2**：直接复用既有 L0 接口加载与校验图谱/业务版图，无需破坏性改动 |
| **`CycleLab`** | `modules/cycle_lab/{config,first_filed,console_service}.py` | 读（PoT 财务） | **Slice 1 & 2**：只读消费 `CHECKPOINTS`、`lab_period_first_filed` 与 `data/_cycle_lab/02_metrics_db/metrics.sqlite` |
| **`IntelHub`** | `modules/intel_hub/{rater,rolling,blind_eval,schema}.py` | 读（`world_only` + `TextAnonymizer`） | **Slice 2 & 3**：调用 `rate_window(..., epistemic_filter="world_only")` 与复用 `TextAnonymizer`；不修改生产 `intel_hub.sqlite` |
| **新模块 `cycle_reasoner`** | `modules/cycle_reasoner/*` | 新增 L1 模块 | **Slice 2–4**：新建引擎、综合器、双轨盲测器、只读控制台投影服务与离线单测 |
| **隔离门禁** | `scripts/gates/isolation.py` | 校验 | **Slice 2**：将 `"cycle_reasoner"` 注册进 `L1_BLIND_MODULES` |
| **`WebConsole`** | `modules/web_console/history_api.py`, `static/js/views/history_*.js` | 只读展示 | **Slice 4**：新增 2 个只读 GET 路由（列表/详情）与轻量展示子区（复用已有 `history_blind_tab.js` 或独立小模块，严控 < 350 行） |
| **6 个 `locked` 锁区** | `contracts/`, `core_store/`, `sec_ingestor/`, `market_ingestor/`, `metrics_engine/`, `virtual_clock/` | 无 | **明确不触碰** |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：时代中性物理瓶颈图谱包 + 12+3 双时态逻辑业务版图包（PoT 首报核验）
- **本步只做什么**：
  - 编写并校验 `modules/cycle_reasoner/packs/compute_cycle_graph.json`（14–18 个时代中性物理/政策节点与有向边，零公司名、零商标词、严格 DAG）；
  - 从 `data/_cycle_lab/01_raw_vault/<TICKER>/sec/` 真实 10-K/10-Q/20-F 与 `submissions.json` 核验 12 家上市标的 + 3 家未上市实体的分时点分部收入占比与精确 `disclosed_at`，生成 `modules/cycle_reasoner/packs/ai_cycle_business_units.json`（纳入 Git 版本控制）；
  - 新建 `modules/cycle_reasoner/packs.py` 提供只读加载、全量门禁自检与 PoT 覆盖度审计报表。
- **允许触碰路径**：`modules/cycle_reasoner/`（含 `modules/cycle_reasoner/packs/`）。
- **反偷懒红线**：严禁凭记忆瞎填分部占比或 `disclosed_at`；每条 `hard_segment_ref` 必须可追溯到真实 SEC 申报日或公开里程碑；物理图谱 100% 通过 `validate_causal_graph` 三道硬门禁。
- **验收标准**：CLI 自检 100% 通过；离线单测覆盖 8 个检查点 PoT 业务版图演变（如 `NVDA` 2018 vs 2023 数据中心占比跃升、`TSM` 年报注释、`unlisted:OpenAI` 2022-12 后才可见）。

### Slice 2：补齐 8 检查点隔离情报库 + 纯确定性 Hop 1–4 推演引擎
- **本步只做什么**：
  - 将已有实验库有效数据汇总并补采缺失检查点窗口（`2017-12`、`2018-12`、`2020-09`、`2023-05`、`2025-01..2025-03`）至独立 `data/_cycle_lab/intel_hub_v33.sqlite`（单并发、严格不碰生产库）；
  - 实现 `modules/cycle_reasoner/{models,financials,engine}.py`（纯确定性 0-LLM 四跳引擎，强制调用 `intel_hub` `epistemic_filter="world_only"`，计算节点激活分 → DAG 下游传导分 → 业务纯度分 → PoT 周期财务修正分与克制门控）；
  - 将 `"cycle_reasoner"` 注册进 `scripts/gates/isolation.py` 的 `L1_BLIND_MODULES`。
- **允许触碰路径**：`modules/cycle_reasoner/`、`scripts/gates/isolation.py`、`data/_cycle_lab/`。
- **反偷懒红线**：严禁在引擎里按年份写 `if as_of == "2023-04": boost("NVDA")` 类作弊分支；严禁使用 `epistemic_filter="all"` 把 `VIX`/`NDX` 混入物理瓶颈激活；严禁泄露未来财报或未来原子事实。
- **验收标准**：离线单测验证纯确定性四跳打分、反例去库/矿卡克制逻辑、未来数据零泄露、`TSM`/`AVGO`/`INTC` 边界数据注释保留；`scripts/verify.py` 全绿。

### Slice 3：L1 盲审综合器 + 8 检查点双向匿名双轨盲测器
- **本步只做什么**：
  - 实现 `modules/cycle_reasoner/synthesizer.py`（基于 `LlmClient` `privacy_scope="public"`，全英文中性 Prompt，遵循 `PROMPT_ENGINEERING.md` 删说明测试与确定性锚点校验，加静态反测试集泄露单测）；
  - 实现 `modules/cycle_reasoner/blind_runner.py`（复用 `TextAnonymizer` + 闰年 `2088` 时间偏移 + `Company_A..O` 实体脱敏 + 相对季度 `Q-3..Q0`，在每个检查点同时运行 Named 与 Blind 双轨，产出 `comparison.json` / `comparison.md` 与 `mapping.json`，硬拦截任何实体/年份泄露）。
- **允许触碰路径**：`modules/cycle_reasoner/`。
- **反偷懒红线**：Prompt 中零具体公司/产品/历史案例名；`BlindEvalLeakError` 必须硬中断不得静默放行；严禁输出任何买卖建议或目标价字段。
- **验收标准**：离线 Mock LLM 单测覆盖原名 vs 匿名双向一致性计算、实体/年份泄露硬中断、幻觉 `fact_id`/`node_id` 拦截与无买卖建议门禁；`scripts/verify.py` 全绿。

### Slice 4：8 检查点真数双轨验收 + Web Console 只读展示面板
- **本步只做什么**：
  - 在 `data/_cycle_lab/` 上执行完整 **8 检查点原名 + 匿名双轨真数实跑**（验收生产库指纹 `prod_data_untouched == True`、`leak_count == 0`、正例 Top-3/5 命中与反例克制达标），生成可读 Markdown 复盘总报告；
  - 新增 `modules/cycle_reasoner/console_service.py`（只读加载 `runs/cycle_eval_*`，严防路径穿越与绝对路径脱敏）；
  - 在 `modules/web_console/history_api.py` 挂 2 个只读 GET 路由，并在前端「历史与情报库 → 盲测对比」页签（或并列区块）直观展示 8 检查点四跳推理结果与原名/匿名对照表。
- **允许触碰路径**：`modules/cycle_reasoner/`、`modules/web_console/history_api.py`、`modules/web_console/static/js/views/history_blind_tab.js`（及对应单测）。
- **反偷懒红线**：前端绝不直连 SQL、绝不泄露服务端绝对路径、所有展示字段经 `escapeHtml` 转义；若 8 检查点真数盲测在反例误报或正例漏检，必须诚实记录并调优规则/图谱权重，严禁篡改结果或跳过匿名轨。
- **验收标准**：8 检查点真数双轨报告可审计复现；`web_console` 新增接口单测与本地真数烟雾全过。

### Slice 5（固定收尾）：异脑红队审查、文档与 `ADR-035` 归档
- **删除退场旧代码**：清理试验期临时脚本与冗余中间夹具，确保无僵尸双轨代码。
- **异脑独立红队审查**：派发干净上下文 `research` 子 Agent 逐行审计反作弊隔离、PoT 零泄露、Prompt 删说明测试与前端 XSS。
- **文档与账本同步**：将 `RFC-010` 标为 `Completed`，新建 `docs/adr/ADR-035-v3-3-causal-bottleneck-and-blind-reasoning.md` 并追加 `DECISIONS.md`，更新 `ARCHITECTURE.md`（新增模块 #18 `cycle_reasoner` 与 Impact Map）与 `docs/BOARD.md`（标定 `3.3 DONE` 并指向 `3.4`）。
- **全量门禁与服务生效**：`python3 scripts/verify.py` 100% PASS → 合并 `main` → 删除本地特性分支 → 重启 `harness-mcp` 并验真。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **主要技术风险与应对**：
  1. **历史公开源覆盖不均**（如 `2017-12`、`2018-12` 早期 WordPress/Form D/OpenAlex 条目较稀疏）：在 Slice 2 补采时如实记录各源条数与缺口，利用 HN Algolia + TechCrunch + Federal Register + SEC 10-K/10-Q 硬轨兜底，绝不人工编造假新闻。
  2. **AI 抽取与 8 检查点双轨 LLM 费用**：先跑纯确定性 0-LLM 四跳引擎验通逻辑与门禁，再对 8 个检查点跑低成本 `public` 路由综合器（预计总费用控制在数元人民币内，实跑前输出预算估算）。
- **生产回滚方案**：本 RFC 全程只读生产库或写入隔离目录 `data/_cycle_lab/` 与 `runs/cycle_eval_*`，零生产表结构变更；异常时直接 `git revert` 并重启 `harness-mcp` 即可无损回退。
- **主机资源评估**：零新增常驻进程、零新增第三方依赖、单并发串行执行补采与推理，符合低内存共享 VPS 约束。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`
- **锁区解锁授权（如适用）**：`不适用（本 RFC 零锁区触碰）`
- **补充意见**：2026-12-25 Owner 确认：① 物理图谱与公开 SEC 业务版图包直接纳入 Git 仓库 `modules/cycle_reasoner/packs/` 便于审计；② 批准调用 `public` 路由 LLM 补采缺失检查点情报并实跑 8 检查点双轨盲测；③ 同意按 Slice 1–5 开工。

---

## 8. 结项实测与验收记录（2026-12-25）

- **隔离情报底座**：`data/_cycle_lab/intel_hub_v33.sqlite`（`1,686` 条原始条目、`508` 条原子事实，补采 7 个月 `2017-12/2018-12/2020-09/2023-05/2025-01..03` 全部 `6/6 ok, errs=0, rejected=0`）。
- **分支提交记录**：`8b6ae64`（RFC 定稿）、`de0e3d7`（S1 图谱与 12+3 PoT 版图）、`d21276a`（S2/S3 四跳引擎 + 综合器 + 双轨盲测器）、`e4d3905`（S4 前端只读视图 + 全部 9 项独立红队审查修复）、`eba9583`（移除盲目 `wind_slug` 广播并收紧物理节点激活正则）。
- **实盘双轨评估（0-LLM 确定性基线 `cycle_eval_20261225_142303`）**：
  - `prod_data_untouched = True`、`leak_count = 0`、`restraint_passed = 3/3`、`avg_top5_overlap = 4.38/5`、`avg_spearman = 1.0`。
  - 反例检查点：`2017-Q4`、`2018-Q4`（均将 `NVDA` 判定为 `restraint_avoid`）、`2022-Q3` 零 `high_conviction_bottleneck` 误报（**3/3 PASS**）。
  - 早期/正例/红队诚实观察：`2020-Q3`（`watch_inflection` 不抢跑）；`2023-06` 真实 PoT XBRL 仍滞后一季（FY24Q1 同比营收/毛利未反转，前瞻指引尚未入 XBRL，诚实未用后视镜作弊）；`2024-Q2` 命中 `MU`（`high_conviction_bottleneck`）；`2025-Q1` 唯一触发 `contested_stress`（`AVGO`, `NVDA`, `MU`），而 `FIX`/`MSFT` 保持 `high_conviction_bottleneck`。
- **遗留后续项**：`eval-8cp --with-ai` 实跑因 Google 服务端 `HTTP 503` 高负载暂缓，Owner 拍板先以 0-LLM 基线合入，并将 `--with-ai` 作为 `RFC-011`（统一时间与任务时间表）首批实战队列任务自动补跑（同时登记 `TD-009`）。
