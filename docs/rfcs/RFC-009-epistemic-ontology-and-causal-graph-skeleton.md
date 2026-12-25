# RFC-009：三正交轴认识论本体契约、宏观序列重标注与 V3.3 因果瓶颈图谱骨架

- **状态**：`In Progress`
- **目标版本（Target Release）**：`v3.3.0-alpha`（待切片验收合入 `main` 时由 Owner 拍板打 Tag）
- **提出日期**：2026-12-25
- **所属里程碑**：V3.3 — 周期级因果框架与公司逻辑业务版图（前置本体骨架）
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（本 RFC 先在独立 L0 新模块 `modules/causal_ontology/` 建契约单一事实源，待 V3.3 8 检查点实战稳定后再与 `claim_rules`/`macro_series` 一并经专项 RFC 收口至 `contracts/`；**零锁区触碰**）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-009-epistemic-ontology`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并标记 `状态: Approved` 后，再按切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
1. **“非公司名”筐过于宽泛，三类异质事实混在一起**：在 [catalog.json](../../modules/macro_ingestor/catalog.json) 中，实体世界统计（`macro.us_core_pce_index`、`macro.us_initial_claims_4w`、`energy.us_spr_stocks`）、金融市场局部交易事实（`index.ndx`，以及未来行业 ETF）、数学/隐含指标（`index.vix`、`credit.us_hy_oas`、`rates.ust_10y`、`rates.ust_real_10y`）平铺在同一套分类里；甚至 `commodity.brent_spot` 首选源是期货 `BZ=F`（市场交易价）而非实体库存/现货量。
2. **跨工坊桥接丢失血缘，存在循环论证隐患**：[macro_bridge.py](../../modules/intel_hub/macro_bridge.py) 当前把 `Core PCE YoY`（`world`，月频、滞后 30 天、会修订）与 `VIX` / `NDX`（`market`，日频、不修订、含估值反身性）混拼成同一条 `monetary_banking_macro` 事实注入情报评分；在即将建设的 V3.3 物理瓶颈因果图谱中，若不切开认识论域，就会出现“股价跌 → 当成基本面逆风 → 反推盈利恶化”的循环论证。
3. **数据类型与处理管线是“多对多交叉矩阵”而非单一树**：未来图表与日线 K 线逻辑分析需按 `宽基指数 → ETF → 个股` 复用同一套 K 线底座；新闻/离散事件需走情报系统（`intel_hub`）；数学/序列指标需走量化管线（L0 确定性数学）。把“含义分类”和“处理形态”绑死在同一枚举里会导致后续严重重复造轮子或到处写特判（如 `if class == "world" or basis == "stat_world"`）。

### 1.2 本次目标（Goals）
- [ ] **建立三正交轴本体契约（`epistemic_domain × derivation_stage × data_shape`）**：彻底解耦“因果权限与时间语义”、“工程血缘”与“处理工坊路由”，并实现由 `inputs` 并集**自动推导** `epistemic_domain`（零特判，自然容纳 `stat_world` 与未来 `P/E`、`名义利率 − 通胀` 等跨源 `mixed` 指标）。
- [ ] **完成现有 16 条 `macro_ingestor/catalog.json` 全量重标注与机器校验**：区分可交易价格（`tradable=true`）与外部数学模型指标（`derivation_stage="derived", computation_site="external", tradable=false`），诚实标注 `commodity.brent_spot` 期货代理属性，并在前端「宏观时序」页直观展示本体标签。
- [ ] **拆分 `intel_hub/macro_bridge.py` 的认识论边界**：将“纯 `world` 宏观约束”与“市场定价/风险温度计”拆轨输出并强制透传血缘铭牌（`origin_epistemic_domain` / `origin_series_ids`），支持 `rater`/`rolling` 按 `world_only | all` 过滤，杜绝反身性污染。
- [ ] **搭建 V3.3 独立 L0 骨架模块 `modules/causal_ontology/`**：落地无公司名物理瓶颈图谱（内置 **`world`-only 因果上游门禁** + **无公司名/无 Ticker 静态门禁** + **有向无环 DAG 校验**）、分时点公司逻辑业务版图（`BusinessUnitMapping`）与未来图表/K 线工坊的 `OhlcvBarContract` 扩展缝。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不做**物理拆库（不把 `macro_series.sqlite` 拆成 3 个 SQLite 文件，也不新增常驻后台进程，保护低内存共享 VPS 边界）。
- **不做**新的 ETF / 宽基日线行情采集适配器，也不修改锁区 `modules/market_ingestor/`（仅预留 `OhlcvBarContract` 与 `instrument_kind` 契约缝）。
- **不做**完整量化回测引擎或 V3.4 前端 K 线复盘舱（V3.4 另立 RFC）。
- **不做** V3.3 全部 8 个历史检查点的 AI 四跳推演与匿名盲测实跑（待本框架验收后，在后续 RFC-010 中基于本骨架填充实体数据并跑 8 检查点双轨盲测）。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 三正交轴本体契约（L0 确定性，归属 `modules/causal_ontology/`）

所有跨模块数据资产（序列、事件、K 线、图谱节点、模型产出）均由以下**三根正交轴**描述，各轴职责严格唯一：

#### 轴 1：`epistemic_domain`（认识论域 — 管因果权限与时间语义）
| 枚举值 | 含义 | 是否允许作物理因果上游 | 时间与修订硬约束 |
| :--- | :--- | :---: | :--- |
| **`world`** | 实体世界客观物理/统计/制度事实（原油库存、产量、电力负荷、失业率、PCE、晶圆交期、法规、临床结果、未上市实体真实业务动作，及仅基于 `world` 算出的同比/占比） | **允许（唯一合法）** | `requires_vintage = true`（严格 `vintage_date <= as_of` 与 `release_lag_days`） |
| **`market`** | 金融市场局部交易事实与市场隐含定价指标（`^NDX`、ETF、个股/期货价量、VIX、HY/IG OAS、国债/TIPS 收益率曲线） | **严禁** | `calendar = "market_trading"`，须声明 `adjustment_policy` |
| **`mixed`** | 同时依赖 `world` 与 `market` 的跨源指标（如 `P/E`、`10Y名义 − CPI YoY`、融合宏观与 VIX 的合成情绪分） | **严禁** | **同时继承** `requires_vintage = true` 与 `market_trading` 对齐约束 |

> **自动传播规则（铁律）**：凡 `derivation_stage ∈ {"derived", "system_metric"}` 且 `computation_site == "local"` 的资产，其 `epistemic_domain` **禁止凭感觉手填覆盖**，必须由确定性函数 `infer_epistemic_domain(input_domains)` 从 `lineage.inputs` 的域集合自动推导：
> - `{"world"}` → `"world"`
> - `{"market"}` → `"market"`
> - 含 `"mixed"` 或同时含 `"world"` 与 `"market"` → `"mixed"`
> 若配置中显式声明的 `epistemic_domain` 与推导结果矛盾，启动校验直接报错拦截。

#### 轴 2：`derivation_stage`（加工层级 — 管工程血缘）+ `computation_site` & `tradable`
| `derivation_stage` | `computation_site` | `tradable` | 必填血缘字段 | 典型例子 |
| :--- | :--- | :---: | :--- | :--- |
| **`observed`** | `external` | `true`（交易标的）或 `false`（宏观统计） | `source`、`calendar`（可选 `instrument_kind`、`proxy_note`） | `^NDX`、`NVDA`、`SMH`、`BZ=F`；官方直出 `PCE 指数`、`初请失业金`、`SPR 库存` |
| **`derived`** | `external` | `false` | `methodology_ref`（外部数学口径说明） | `VIX`（CBOE 30日隐含波动率公式）、`HY/IG OAS`、`UST 10Y CMT`、`TIPS 10Y` |
| **`derived`** | `local` | `false` | `inputs: list[str]` + `formula_version: str` | 本地同 vintage 计算的 `Core PCE YoY`、`长期失业占比`、`P/E`、`名义利率 − CPI` |
| **`system_metric`** | `local` | `false` | `inputs: list[str]` + `formula_version: str` + `params_schema`（超参声明） | 实体供给紧张度评分、市场广度、`intel_hub` EWMA 滚动风向分 |

> **为什么同时保留 `computation_site` 与 `tradable`**：避免把外部拉取的数学指数（如 `VIX`、`HY OAS`）按“外部摄取 = `observed`”误归进 `^NDX` 同类，确保 **可交易价格（`market × observed, tradable=true`）** 与 **市场衍生数学指标（`market × derived/external, tradable=false`）** 在 Schema 层一目了然。

#### 轴 3：`data_shape`（数据形态 — 管处理工坊路由与管线复用）
| 枚举值 | 核心载荷形态 | 归属处理工坊 | 复用原则 |
| :--- | :--- | :--- | :--- |
| **`discrete_event`** | `published_at + source_grade + text/claim + origin_epistemic_domain` | 情报工坊（`intel_hub`） | 新闻、公告、政策、量化阈值跳变事件统一入此流 |
| **`scalar_ts`** | `obs_date + vintage_date + value` | 量化工坊（`macro_ingestor` + 未来量化引擎） | 宏观统计、VIX、OAS、利差、自定义分位/Z-score 统一用此算子 |
| **`ohlcv_bar`** | `date + O/H/L/C/V + adjustment_policy + instrument_kind` | 图表与 K 线工坊（未来 V3.4） | **一套引擎通吃 `index → etf → equity → futures`** |
| **`structural_graph`** | `node / edge / mapping + bitemporal validity` | 因果图谱工坊（V3.3 `causal_ontology`） | 物理瓶颈传导图 + 公司分时点逻辑业务版图 |

---

### 2.2 现有 16 条 `modules/macro_ingestor/catalog.json` 重标注全表

> 注：保留现有 `category` 字段 100% 向后兼容，新增嵌套或平级本体字段并由 `registry.py` 调用 `causal_ontology` 校验器强制验证。

| `canonical_id` | `epistemic_domain` | `derivation_stage` (`site`) | `data_shape` | `tradable` | `instrument_kind` / `proxy_note` | `requires_vintage` |
| :--- | :---: | :---: | :---: | :---: | :--- | :---: |
| `macro.us_public_debt_to_gdp` | `world` | `observed (external)` | `scalar_ts` | `false` | `null` | `true` |
| `macro.us_debt_to_penny` | `world` | `observed (external)` | `scalar_ts` | `false` | `null`（财政部日度公告） | `true` |
| `macro.us_core_pce_index` | `world` | `observed (external)` | `scalar_ts` | `false` | `null` | `true` |
| `macro.us_core_pce_yoy` | **`world`（自动推导）** | `derived (local: yoy_pct_v1)` | `scalar_ts` | `false` | `inputs=["macro.us_core_pce_index"]` | `true` |
| `macro.us_initial_claims_4w` | `world` | `observed (external)` | `scalar_ts` | `false` | `null` | `true` |
| `macro.us_unemp_27w_plus` | `world` | `observed (external)` | `scalar_ts` | `false` | `null` | `true` |
| `macro.us_unemp_total` | `world` | `observed (external)` | `scalar_ts` | `false` | `null` | `true` |
| `macro.us_long_term_unemp_share` | **`world`（自动推导）** | `derived (local: ratio_v1)` | `scalar_ts` | `false` | `inputs=["macro.us_unemp_27w_plus","macro.us_unemp_total"]` | `true` |
| `energy.us_spr_stocks` | `world` | `observed (external)` | `scalar_ts` | `false` | `null`（EIA 实物库容） | `true` |
| `index.ndx` | `market` | `observed (external)` | `scalar_ts` | `true` | `instrument_kind="index"`（未来可升级 `ohlcv_bar`） | `false` |
| `index.vix` | `market` | `derived (external)` | `scalar_ts` | `false` | `methodology_ref="cboe_vix_30d_implied_vol"` | `false` |
| `credit.us_hy_oas` | `market` | `derived (external)` | `scalar_ts` | `false` | `methodology_ref="ice_bofa_hy_oas"` | `false` |
| `credit.us_ig_oas` | `market` | `derived (external)` | `scalar_ts` | `false` | `methodology_ref="ice_bofa_ig_oas"` | `false` |
| `rates.ust_10y` | `market` | `derived (external)` | `scalar_ts` | `false` | `methodology_ref="ust_cmt_10y_curve"` | `false` |
| `rates.ust_real_10y` | `market` | `derived (external)` | `scalar_ts` | `false` | `methodology_ref="ust_tips_10y_real_curve"`（市场定价实际利率） | `false` |
| `commodity.brent_spot` | `market` | `observed (external)` | `scalar_ts` | `true` | `instrument_kind="futures"`, `proxy_note="首选 yahoo_v8 BZ=F 期货合约；FRED 回退为欧洲现货基准价，均含市场定价预期，非实物库存量"` | `false` |

---

### 2.3 V3.3 因果瓶颈图谱与公司逻辑业务版图 Schema（`modules/causal_ontology/`）

存储位置：L0 确定性目录与独立只追加/版本化 JSON 注册表（实盘默认 `data/03_curated_kb/causal_ontology/`，Cycle Lab 隔离目录 `data/_cycle_lab/causal_ontology/`；不触碰 `04_owner_notes/` 与 `metrics.sqlite`）。

1. **物理瓶颈节点（`PhysicalNode` — 严禁出现公司名/Ticker）**
   ```json
   {
     "node_id": "advanced_packaging_cowos_capacity",
     "node_kind": "capacity",
     "label": "先进封装（2.5D/CoWoS类）产能",
     "unit": "wafers_per_month",
     "data_shape": "structural_graph",
     "epistemic_domain": "world",
     "bound_series_ids": [],
     "bound_intel_track_slugs": ["memory_storage_foundry", "compute_logic_silicon"],
     "description": "高端计算芯片与高带宽内存互连封装物理产能瓶颈"
   }
   ```
   - `node_kind` 枚举：`resource | capacity | process_step | end_demand | policy_constraint`。
   - **铁律校验**：
     - `epistemic_domain` 恒为 `"world"`；
     - `bound_series_ids` 中的每一条序列在 `macro_ingestor` 目录里**必须**满足 `epistemic_domain == "world"`（挂入 `index.vix` / `index.ndx` / `commodity.brent_spot` 直接报错拒绝）；
     - 静态匿名守卫：节点 `node_id` / `label` / `description` 禁止出现已登记公司名或 Ticker（确保物理图谱天然可用于匿名脱敏盲测）。

2. **物理传导边（`CausalEdge`）**
   ```json
   {
     "edge_id": "e_training_demand_to_cowos",
     "from_node_id": "frontier_model_training_compute_demand",
     "to_node_id": "advanced_packaging_cowos_capacity",
     "relation": "constrains",
     "polarity": 1,
     "typical_lag_quarters": 2,
     "mechanism_note": "大规模算力集群扩产拉动高端封装产能利用率逼近物理上限"
   }
   ```
   - `relation` 枚举：`constrains | amplifies | substitutes | lag_drives`。
   - **铁律校验**：起止节点必须均存在于已校验的 `PhysicalNode` 集合，且全图通过拓扑排序验证**无自环、无有向环（严格 DAG）**。

3. **公司分时点逻辑业务版图（`BusinessUnitMapping` — 独立映射层，严格双时态 PoT）**
   ```json
   {
     "mapping_id": "bu_nvda_dc_compute_2023q1",
     "company_id": "NVDA",
     "unit_id": "datacenter_accelerated_compute",
     "unit_label": "数据中心加速计算平台",
     "effective_from": "2023-01-29",
     "effective_to": null,
     "disclosed_at": "2023-02-24",
     "mounted_node_ids": ["accelerator_logic_wafer_supply", "advanced_packaging_cowos_capacity"],
     "exposure_role": "beneficiary_bottleneck",
     "hard_segment_ref": {"source": "sec_10k_segment", "segment_name": "Compute & Networking", "revenue_share": 0.56},
     "soft_fact_ids": []
   }
   ```
   - `company_id` 统一支持上市 Ticker（`NVDA` / `MU`）与未上市实体（`unlisted:OpenAI` / `unlisted:SK_Hynix`）；
   - `exposure_role` 枚举：`beneficiary_bottleneck | capacity_supplier | input_cost_exposed | downstream_demand`；
   - **PoT 铁律**：按 `as_of` 查询公司业务版图时，必须严格过滤 `disclosed_at <= as_of` 且 `effective_from <= as_of`（且 `effective_to is None or effective_to >= as_of`），绝不允许用 2026 年的业务版图倒推 2020 年。

4. **跨工坊桥接铭牌契约（`CrossWorkshopBridgeEvent`）**
   - 凡将 `scalar_ts`（量化工坊）转换为 `discrete_event`（情报工坊）的桥接产物，必须携带：
     - `origin_epistemic_domain`: `"world" | "market" | "mixed"`（由参与计算的 `origin_series_ids` 自动推导！）
     - `origin_derivation_stage`: `"derived" | "system_metric"`
     - `origin_series_ids`: `list[str]`
   - 据此，[macro_bridge.py](../../modules/intel_hub/macro_bridge.py) 拆为两条独立输出：
     1. **`macro_world_inflation`（纯 `world`）**：仅用 `macro.us_core_pce_yoy`（及后续可扩展的 `world` 就业/实物库存序列），`origin_epistemic_domain = "world"`；
     2. **`macro_market_rates` 与 `macro_market_risk`（纯 `market`）**：分别用 `rates.ust_10y / rates.ust_real_10y` 与 `index.vix / index.ndx / credit.us_hy_oas`，`origin_epistemic_domain = "market"`。
   - 不再出现一条事实里同时揉进 `Core PCE`（`world`）+ `VIX` + `NDX`（`market`）的情况！

5. **未来图表/K 线工坊扩展缝（`OhlcvBarContract`，仅定义 Schema 与校验器）**
   - 统一定义 `OhlcvBar`（`instrument_id`, `instrument_kind: index|etf|equity|futures`, `date`, `open`, `high`, `low`, `close`, `volume`, `adjustment_policy`, `epistemic_domain="market"`, `derivation_stage="observed"`, `data_shape="ohlcv_bar"`, `tradable=True`），让未来 V3.4 图表和日线 K 线逻辑分析从 `^NDX` 平滑扩至 ETF 与个股。

### 2.4 系统不变量（Invariants，任何 Slice 绝不可打破）
1. **四层隔离不变量（`ADR-011`）**：`modules/causal_ontology/` 为纯 **L0 确定性模块**，立即加入 [scripts/gates/isolation.py](../../scripts/gates/isolation.py) 的 `L0_CORE_MODULES` 与 `L0_NO_OWNER_NOTES_MODULES`（禁 LLM、禁 `04_owner_notes/`、禁 `logic_vcs`/`web_console`/`mcp_server`）。
2. **因果防循环不变量**：`PhysicalNode` 禁止挂载任何 `epistemic_domain != "world"` 的序列或事件；任何含 `market` / `mixed` 血缘的信号只能进入市场叠加层或风控提示层。
3. **数据真实性与向后兼容不变量**：
   - `macro_series.sqlite` 原表结构无需破坏性迁移（元数据存储在 `series_catalog.definition_json` 增量同步即可）；
   - `intel_hub` 的 `rate_window` / `compute_rolling_series` 默认 `epistemic_filter="all"` 保持对 V3.2 历史回测的透明对比，同时显式提供 `epistemic_filter="world_only"` 供 V3.3 纯实体推演调用；
   - `web_console` 零直连 SQL，所有展示通过 `console_service.py` 只读投影。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）声明**：
  - 全部三轴受控枚举（`EPISTEMIC_DOMAINS`、`DERIVATION_STAGES`、`COMPUTATION_SITES`、`DATA_SHAPES`、`INSTRUMENT_KINDS`、`NODE_KINDS`、`EDGE_RELATIONS`、`EXPOSURE_ROLES`）与自动域传播函数 `infer_epistemic_domain` 唯一定义在 `modules/causal_ontology/vocab.py`；`macro_ingestor`、`intel_hub`、`web_console` 均从此处导入，严禁在其他模块复制第二份白名单。
- **扩展接缝（Extension Seams）**：
  - **工坊路由接口**：`EpistemicDescriptor` 预留 `data_shape` 路由键，未来新增 `modules/quant_engine/`（吃 `scalar_ts`/`ohlcv_bar`）或 `V3.4` 图表组件时无需改造上游本体模型；
  - **ETF / 宽基 K 线接口**：`OhlcvBarContract` + `instrument_kind` 预留，后续只需写一个非锁区 `ohlcv` 适配器即可从 `^NDX` 扩至 ETF 与个股；
  - **多周期图谱包接口**：物理瓶颈图谱以 JSON Pack 形式加载（`load_causal_graph(path)`），未来除 AI 周期外可无缝接入能源周期、医药周期等其他行业图谱，绝不硬编码 AI 节点在 Python 代码里。
- **模块落位原则**：
  - 全新 L0 模块 `modules/causal_ontology/`（拆分 `vocab.py` / `models.py` / `validators.py` / `graph.py` / `business_units.py` / `ohlcv_contract.py`，每文件严格 ≤ 350 行）；
  - 严禁向已超 800 行的历史大文件追加逻辑。
- **开源选型核查（`ADR-024`）**：
  - 本 RFC 仅涉及确定性 Schema、DAG 拓扑校验、JSON/SQLite 元数据与轻量前端徽章展示，Python 标准库（`dataclasses` / `json` / `collections`）即可在 < 10ms、零额外内存下完成；若引入 `networkx` 或 `pydantic` 对共享低内存主机属过度依赖，故本 RFC **保持零新增第三方依赖**（V3.4 K 线前端图表库留待 V3.4 RFC 单独选型）。
- **双轨能力对等核查（`ADR-030`）**：
  - **共享底座**：本体校验、图谱加载与 PoT 业务版图查询全下沉至 L0 `modules/causal_ontology/`，宏观元数据透出下沉至 `modules/macro_ingestor/console_service.py`；
  - **轨道 A（人类前端 `web_console`）**：在现有「历史与情报库 → 宏观时序」面板展示三轴本体标签（`world`/`market`/`mixed`、`observed`/`derived`、`tradable`、`proxy_note`），不新增复杂图谱编辑器（留待 V3.4）；
  - **轨道 B（外部 AI `mcp_server`）**：本 RFC 暂不新增 MCP 写工具（3.3 骨架尚处于实验验证期，先通过 CLI 与只读 Python API 验收，待 V3.3 8 检查点盲测通过后再决定暴露哪些只读查询工具给 L3 外部 AI）。

---

## 4. 变更影响面核查表（Impact Matrix）

对照 [ARCHITECTURE.md](../../ARCHITECTURE.md) 第 4 节逐项核查：

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`MacroSeries`** | `modules/macro_ingestor/catalog.json` | 写（元数据） | **Slice 2**：为全部 16 条序列补齐三轴字段、`computation_site`、`tradable`、`methodology_ref`/`proxy_note` |
| **`MacroSeries`** | `modules/macro_ingestor/{models,registry,schema}.py` | 读/校验/写 | **Slice 2**：扩展 `SeriesDefinition` 可选本体字段；`registry.py` 强制调用 `causal_ontology` 推导并校验 `epistemic_domain`；`schema.py` 将新字段写入 `definition_json`（零 DDL 破坏） |
| **`MacroSeries`** | `modules/macro_ingestor/console_service.py` | 读 | **Slice 2**：在 `list_macro_series_summary` 与 `get_macro_series_points` 透出本体标签与 `proxy_note` |
| **`MacroSeries`** | `modules/logic_vcs/{rules,rule_evaluator}.py` | 读 | **无需改**：仅按 `canonical_id` 查观测值，与新增元数据完全向后兼容 |
| **`IntelHub` / `MacroBridge`** | `modules/intel_hub/macro_bridge.py` | 写（桥接输出） | **Slice 3**：拆开 `world`（`Core PCE YoY`）与 `market`（`rates` / `VIX+NDX+OAS`）两条桥接流，每条事实强制携带 `origin_epistemic_domain` 与 `origin_series_ids` |
| **`IntelHub` / `RollingWindState`** | `modules/intel_hub/{rater,rolling}.py` | 读/计算 | **Slice 3**：`rate_window` 与 `compute_rolling_series` 增加可选参数 `epistemic_filter: Literal["all","world_only"] = "all"`，默认 `"all"` 保持零回归，同时支持纯 `world` 实体动量计算 |
| **`WebConsole`** | `modules/web_console/static/js/views/history_cycle_macro_tab.js` | UI 展示 | **Slice 2**：宏观序列卡片与详情头新增只读本体徽章（`world`/`market`、`observed`/`derived`、期货代理提示），零新增 API 路由 |
| **隔离门禁** | `scripts/gates/isolation.py` | 校验 | **Slice 1**：将 `causal_ontology` 注册进 `L0_CORE_MODULES` 与 `L0_NO_OWNER_NOTES_MODULES` |
| **6 个 `locked` 锁区** | `contracts/`, `core_store/`, `sec_ingestor/`, `market_ingestor/`, `metrics_engine/`, `virtual_clock/` | 无 | **明确不触碰** |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：L0 三正交轴本体核心 `modules/causal_ontology/`（含 `OhlcvBarContract`）
- **本步只做什么**：
  - 新建 `modules/causal_ontology/{__init__,vocab,models,validators,ohlcv_contract}.py`；
  - 实现 `infer_epistemic_domain(input_domains)`、`EpistemicDescriptor` 校验（强制 `local derived/system_metric` 域自动传播一致、`requires_vintage` 自动开启规则、`external derived` 必填 `methodology_ref`、`tradable` 合法性）；
  - 注册 `causal_ontology` 至 `scripts/gates/isolation.py`（L0 强制隔离）。
- **允许触碰路径**：`modules/causal_ontology/`、`scripts/gates/isolation.py`。
- **反偷懒红线**：严禁写 `if basis == "stat_world"` 类特判；严禁让 `local derived` 绕过 `inputs` 域自动传播。
- **验收标准**：离线单测覆盖纯 `world`、纯 `market`、`world+market→mixed`、`external derived (VIX)`、`OhlcvBar`（index/etf/equity），以及 ≥ 3 个非法配置拦截（错误声明域、缺少 `formula_version`、`derived` 误标 `tradable=True`），`scripts/verify.py` 全绿。

### Slice 2：`macro_ingestor` 16 条序列重标注 + 前端本体徽章展示
- **本步只做什么**：
  - 按第 2.2 节全表为 `modules/macro_ingestor/catalog.json` 补齐三轴元数据；
  - 扩展 `modules/macro_ingestor/{models,registry,schema,console_service}.py`，加载目录时自动跑 `causal_ontology` 校验（含自动验证 `macro.us_core_pce_yoy` 和 `macro.us_long_term_unemp_share` 推导为 `world`）；
  - 在前端 `history_cycle_macro_tab.js` 展示本体域/加工层级/期货代理徽章。
- **允许触碰路径**：`modules/macro_ingestor/`、`modules/web_console/static/js/views/history_cycle_macro_tab.js`。
- **反偷懒红线**：严禁静默跳过未标注序列（16 条必须全覆盖校验）；严禁修改 `series_observations` 表主键或破坏已有数据。
- **验收标准**：`macro_ingestor` 现有全部单测零回归 + 新增单测覆盖 16 条真实目录全过、伪造 `world` 序列依赖 `market` 序列被硬拦截；真实磁盘 `macro_series.sqlite` 只读烟雾校验正常透出全部本体字段。

### Slice 3：`intel_hub/macro_bridge.py` 认识论分轨 + `world_only` 过滤接缝
- **本步只做什么**：
  - 拆分 `macro_bridge.py` 中混杂的 `_build_vol_signal`：独立产出 `macro_world_inflation`（`origin_epistemic_domain="world"`）、`macro_market_rates`（`origin_epistemic_domain="market"`）与 `macro_market_risk`（`origin_epistemic_domain="market"`），每条桥接事实携带 `origin_epistemic_domain`、`origin_derivation_stage`、`origin_series_ids`；
  - 在 `rater.py` / `rolling.py` 新增 `epistemic_filter: str = "all"`（支持 `"all"` 与 `"world_only"`，默认 `"all"`）；
  - 当 `epistemic_filter="world_only"` 时，过滤掉所有 `origin_epistemic_domain != "world"` 的桥接事实，使滚动风向分可作为纯 `world × system_metric` 参与 V3.3 因果分析。
- **允许触碰路径**：`modules/intel_hub/{macro_bridge,rater,rolling}.py`、`modules/intel_hub/tests/`。
- **反偷懒红线**：严禁再把 `Core PCE` 和 `VIX`/`NDX` 揉进同一条事实；严禁破坏 `2020-03`、`2021-11`、`2022-09..2023-04` 历史实验库兼容性。
- **验收标准**：离线单测验证 `world` 与 `market` 事实彻底解耦、`world_only` 零残留市场事实；用真实 `data/_cycle_lab/intel_hub_v32.sqlite` + `macro_series.sqlite` 对比 `all` vs `world_only` 零报错。

### Slice 4：V3.3 物理瓶颈图谱 + 公司分时点逻辑业务版图骨架
- **本步只做什么**：
  - 新增 `modules/causal_ontology/{graph,business_units,__main__}.py`；
  - 实现 `CausalGraph` 加载器与三道硬门禁：① `bound_series_ids` 必须全为 `epistemic_domain == "world"`；② 节点名/描述静态拦截公司名与 Ticker；③ 边集合严格 DAG 无环校验；
  - 实现 `BusinessUnitStore`（支持上市与 `unlisted:*` 实体）与严格双时态查询 `query_company_units_pit(company_id, as_of)`（过滤 `disclosed_at <= as_of` 且 `effective_from <= as_of`）及“按物理节点反查受影响公司业务单元”只读投影；
  - 提供极简 CLI（`validate-graph` / `inspect-catalog` / `pit-units`）及 1 份极小示例拓扑包（仅作骨架自检，完整 AI 周期图谱与 8 检查点盲测在后续 RFC-010 填装）。
- **允许触碰路径**：`modules/causal_ontology/`。
- **反偷懒红线**：严禁在物理图谱 Python 代码里硬编码任何具体公司名或特定行业节点；严禁绕过 `disclosed_at <= as_of` 直接用 `effective_from` 查 PoT。
- **验收标准**：离线单测覆盖 DAG 环路拦截、物理节点挂载 `index.vix` / `commodity.brent_spot` 被硬拦截、节点写入 `NVIDIA`/`NVDA` 被匿名守卫拦截、`as_of` 早于 `disclosed_at` 绝不泄露未来业务版图。

### Slice 5（固定收尾）：收口、文档、ADR 与全量门禁
- **删除退场旧代码**：删除 `macro_bridge.py` 中旧混合信号 `_build_vol_signal` 过渡分支（确认单测全部迁至新分轨接口，零双轨僵尸代码）。
- **文档与账本同步**：更新 [ARCHITECTURE.md](../../ARCHITECTURE.md)（新增模块 `causal_ontology` 与 Impact Map）、[docs/BOARD.md](../BOARD.md)、新增 `docs/adr/ADR-034-epistemic-ontology-and-causal-graph-skeleton.md` 并追加至 [DECISIONS.md](../../DECISIONS.md)。
- **全量门禁**：`python3 scripts/verify.py` 100% 通过 + 独立异脑红队审查过关 + 黄金样本零回归验证 + 重启 `harness-mcp` 验证前端宏观页本体徽章生效。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径退场时间点**：Slice 3 落地 `macro_bridge.py` 分轨后，在 Slice 5 清理所有旧混合逻辑，不留双轨。
- **生产回滚方案**：本 RFC 不改任何生产 SQLite 表结构，不写 `04_owner_notes/` 与 `logic_vcs.sqlite`；如异常只需 `git revert` 对应提交并重启 `harness-mcp` 即可无损回退。
- **主机资源评估**：零新增常驻进程、零新增第三方依赖、零新增 SQLite 数据库，内存开销可忽略，完全符合低内存共享主机边界。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`
- **锁区解锁授权（如适用）**：`不适用（本 RFC 零锁区触碰）`
- **补充意见**：2026-12-25 Owner 确认：① 同意先落 `modules/causal_ontology/vocab.py`（零锁区），并在 `docs/BOARD.md` 登记技术债 `TD-006` 待 V3.3 稳定后统一收口至 `contracts/`；② 同意 `commodity.brent_spot` 归为 `market` 期货代理；③ 批准按 Slice 1–5 开工。
