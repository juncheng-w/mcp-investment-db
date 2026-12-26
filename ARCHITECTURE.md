# 系统架构、模块状态与影响面地图（ARCHITECTURE.md）

> **文档定位**：描述系统**当前运行态**的模块边界、数据流向、契约映射与《核心实体影响面映射表（Impact Map）》。  
> **遵守规则**：所有模块必须遵循 [STANDARDS.md](STANDARDS.md)、[SPEC.md](SPEC.md)、[DECISIONS.md](DECISIONS.md) 与 [AGENTS.md](AGENTS.md)。跨模块推进规划见 [ROADMAP.md](ROADMAP.md) 与 [docs/BOARD.md](docs/BOARD.md)。

---

## 1. 系统总体数据流（四层分仓 + 四层盲审隔离）

```text
外部数据源 (SEC EDGAR 财报/披露/Form4 + Yahoo 免费行情/RSS + 手工电话会文本)
   │
   ▼  [L0 确定性内核：严禁调用 LLM，严禁读 Owner Notes]
┌─────────────────────────────────────────────────────────────────────────┐
│  1. sec_ingestor & market_ingestor ──► Layer 1: 01_raw_vault (只读底稿) │
│  2. metrics_engine (纯确定性算账)  ──► Layer 2: 02_metrics_db (SQLite)  │
└─────────────────────────────────────────────────────────────────────────┘
   │
   ▼  [L1 库内盲审 AI：只读 Layer 1–3，严禁读取 04_owner_notes/ (ADR-011)]
┌─────────────────────────────────────────────────────────────────────────┐
│  3. qualitative_curator ──► Layer 3: 03_curated_kb (JSON/MD + 溯源门禁) │
│  4. delta_monitor       ──► 季报增量 / RSS 四关漏斗 / Theme 跨公司反链  │
└─────────────────────────────────────────────────────────────────────────┘
   │                                            ▲
   ▼  [L2 共享领域底座：唯一业务真相源 SSOT，读写 Layer 4 (04_owner_notes/ + logic_vcs.sqlite)]
┌─────────────────────────────────────────────────────────────────────────┐
│  5. briefing_engine ──► 行业横评矩阵 / 单公司三分区档案 / 双链证据网    │
│  6. logic_vcs       ──► 不可变逻辑版本库 / 未来预期 / 时空图 JSON 投影  │
│     （后续新增共享结构化读写与混合编排服务均下沉于此，不塞入交互轨）    │
└───────────────────┬─────────────────────────────┬───────────────────────┘
                    │ （ADR-030 双轨分治：共享底座、能力对等、严禁跨轨耦合）
     ┌──────────────▼──────────────┐ ┌────────────▼───────────────────────┐
     │ 轨道 A：人类前端轨           │ │ 轨道 B：外部 AI 助手轨             │
     │ modules/web_console/        │ │ modules/mcp_server/                │
     │ · 可视化组合呈现 / 时空图    │ │ · Streamable HTTP /mcp + OAuth 2.1 │
     │ · 人工点保存=隐式确认直写    │ │ · AI 代理强制 propose→确认→commit  │
     └──────────────┬──────────────┘ └────────────┬───────────────────────┘
                    ▼                             ▼
             [人类 Owner 驾驶舱]         [L3 外部战略 AI：前端对等助手]
```

---

## 2. 模块清单与状态表

> 状态说明：`planned`（规划中） / `in_progress`（开发中） / `verified`（已验收） / `locked`（已锁定禁改，须先提 RFC 经 Owner 书面解锁）

| 序号 | 模块名称 | 路径 | 核心职责（做什么 / 不做什么） | 上游依赖与契约 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `core_store` | `modules/core_store/` | 初始化四层目录、加载 `.env` 与任务级 LLM 路由配置、创建/安全迁移 SQLite 表结构、提供文件锁/原子写/manifest 读写；**不含网络请求或业务逻辑** | 无；契约：`metrics_tables.sql`, `raw_vault_manifest.schema.json` | `locked` |
| 2 | `sec_ingestor` | `modules/sec_ingestor/` | 直连 SEC EDGAR 拉取 `submissions`、`companyfacts`、`10-K`/`20-F`/`40-F`（含 `EX-99.1~99.3`）/`10-Q`/`8-K`/`6-K`（含内联 XBRL XML）/`DEF 14A` 与 `Form 4` 落盘；**不做计算或 AI 总结** | `core_store`；契约：`raw_vault_manifest.schema.json` | `locked` |
| 3 | `market_ingestor` | `modules/market_ingestor/` | 拉取 Yahoo Finance v8 10 年历史日线股价/拆股事件与快照（含 429 自动 `curl --http2` 回退），支持手工电话会登记；**不做计算或 AI 总结** | `core_store`；契约：`raw_vault_manifest.schema.json` | `locked` |
| 4 | `metrics_engine` | `modules/metrics_engine/` | 纯确定性算账（US-GAAP/IFRS/`6-K` XML、拆股校准、含/扣 SBC 双口径 FCF、ROIC、周期与估值分位、净回购率）写入 `metrics.sqlite` 并导出 CSV；**严禁调用 LLM** | `core_store`, `sec_ingestor`, `market_ingestor`；契约：`metrics_tables.sql` | `locked` |
| 5 | `qualitative_curator` | `modules/qualitative_curator/` | 盲审读取 Raw Vault，按 6 大主原型与 L0 `risk_traits` 分级调用 LLM 抽取档案/时间线/承诺/红队清单并过原文溯源门禁；**严禁读 `04_owner_notes/`** | `core_store`, `sec_ingestor`, `market_ingestor`；契约：`curated_knowledge.schema.json`, `archetypes.json` | `verified` |
| 6 | `briefing_engine` | `modules/briefing_engine/` | 联合查询 Metrics DB、Curated KB 与三层 Owner Notes，输出信源覆盖度体检、横评矩阵、单公司三分区档案及 `evidence_links.json` 双链证据网（支持大标的数 Map-Reduce 断点续跑） | `metrics_engine`, `qualitative_curator`；契约：`research_mandate.schema.json`, `archetypes.json`, `evidence_links.schema.json` | `verified` |
| 7 | `delta_monitor` | `modules/delta_monitor/` | 确定性对比季报/公告/内部人变化；运行动态跟踪四关漏斗（Yahoo RSS + 收件箱去重 → `triage` 批量撞针 → 按 `tracking_policy.json` 分级与击球区门控升级 `auditor` → `Theme:` 反链传导）；**严禁读 `04_owner_notes/`** | `metrics_engine`, `qualitative_curator`, `briefing_engine`；契约：`curated_knowledge.schema.json`, `evidence_links.schema.json` | `verified` |
| 8 | `mcp_server` | `modules/mcp_server/` | 远程/本地 MCP 网关（Streamable HTTP `/mcp` + OAuth 2.1 + `stdio`）、三层 `04_owner_notes/` 两段式提案/提交/回滚子包（`owner_notes/`）、`ToolGroup` 插件工具注册子包（`tools/` + `vcs_tools.py` + `clock_tools.py`）、全局单并发异步任务队列、SMTP 进度通知与 `web_ui.py` 兼容薄壳（控制台已迁出至 `web_console`） | 1–7 及 `logic_vcs` / `web_console` 接口；决策：`ADR-011`, `ADR-015`, `ADR-016`, `ADR-018`, `ADR-026`–`ADR-029` | `verified` |
| 9 | `logic_vcs` | `modules/logic_vcs/` | L2 Git-like 不可变逻辑版本库（`04_owner_notes/_vcs/logic_vcs.sqlite`）：内容寻址正文、不可变提交 DAG、Point-in-Time 客观快照、跨层上游引用、创世导入、手工同步、未来不确定性预期（`logic_claims` / `claim_event_impacts`）、三态生命周期实体视图与人类直写（`entity_view` / `entity_mutations`）、独立扩展表 `claim_rules` 与确定性 PoT 三通道评估器（`rules` / `rule_evaluator`）、`clock_tick` 体检与时空图 JSON 投影（`build_bitemporal_horizon_view`）；**严禁被 L0/L1 导入** | `core_store`, `virtual_clock`, `briefing_engine`, `delta_monitor`, `qualitative_curator`；契约：`logic_vcs_tables.sql`, `logic_claims_tables.sql`, `logic_vcs_vocab.json`；决策：`ADR-026`, `ADR-028` | `verified` |
| 10 | `virtual_clock` | `modules/virtual_clock/` | L0 纯确定性虚拟时钟（`live` / `virtual_past` / `virtual_future`）、公网硬闸门、物理隔离仿真沙箱（`runs/_sim_sandboxes/`）、严格 `filing_date <= as_of` PoT 只读视图与 `simulate` CLI；**严禁调用 LLM 或访问 `04_owner_notes/`** | `core_store`；契约：`virtual_clock.schema.json`；决策：`ADR-028` | `locked` |
| 11 | `web_console` | `modules/web_console/` | L2 模块化 Web 控制台、实体详情工作台、管线中心面板与原生 SVG「双态时空逻辑图」（`api.py` / `horizon_api.py` / `entity_api.py` / `pipelines_api.py` / `static_server.py` / 原生 ES Modules 前端）；通过 `logic_vcs` / `pipelines` 公开接口提供只读视图、管线调度/审阅应用与人类隐式确认直写（`ADR-030`），零直连 SQL、零外网 CDN、零构建链；**严禁被 L0/L1 导入** | `core_store`, `delta_monitor`, `qualitative_curator`, `logic_vcs`, `virtual_clock`, `pipelines`；决策：`ADR-029`, `ADR-030` | `verified` |
| 12 | `logic_distiller` | `modules/logic_distiller/` | L2 通用逻辑蒸馏器（低成本模型抽取 + `metrics.sqlite` 非 `NULL` 菜单注入 + 确定性 PoT 试算门禁 + 1 次定向修复）；支持 `owner_note`（锁定 `private`）与 `external_article`（默认 `public`，禁写 `04_owner_notes/`）双模式，零额外 LLM 成本 `apply` 正式落库 | `core_store`, `qualitative_curator`, `logic_vcs`, `mcp_server`；决策：`ADR-011`, `ADR-030` | `verified` |
| 13 | `macro_ingestor` | `modules/macro_ingestor/` | L0 可插拔零月费宏观/能源/信用/利率/指数序列采集器（`catalog.json` 声明式指标与有序降级链 + `SeriesAdapter` 适配器协议：`fred_api`/`fred_csv`/`eia_v2`/`treasury_fiscal`/`yahoo_v8` + 双时态只追加库 `macro_series.sqlite` + 严格 `vintage_date <= as_of` PoT 查询 + `sync`/`doctor`/`show`/`list` CLI）；**严禁调用 LLM 或访问 `04_owner_notes/`** | `core_store`, `market_ingestor`（复用 `YahooChartClient`）, `virtual_clock` | `verified` |
| 14 | `pipelines` | `modules/pipelines/` | L2 共享数据处理管线注册表、编排层与单并发 SQLite 任务时间表（`registry` / `runner` / `history` / `scheduler_schema` / `scheduler` / `scheduler_tick` / CLI），统一打包 8 条管线（含 `intel_daily` 与 `cycle_eval_8cp`），由 `harness-tracker.timer` 15 分钟轻心跳（`tick --max-tasks 1`）驱动，内置默认 `06:30 daily_patrol` 与每周一 `07:00 drift_review` 模板、全局 `scheduler.lock`、`503/429` 自动退避与僵尸租约自愈 | `core_store`, `causal_ontology`, `macro_ingestor`, `delta_monitor`, `logic_distiller`, `logic_vcs`, `qualitative_curator`, `intel_hub`, `cycle_reasoner`; 决策：`ADR-030`, `ADR-033`, `ADR-036` | `verified` |
| 15 | `cycle_lab` | `modules/cycle_lab/` | L0 物理隔离的 **2017–2026 AI 周期历史试验场**（`config` / `workspace` / `first_filed` / `stepper` / CLI）：仅写 `data/_cycle_lab/`，只读播种 7 家生产标的并调用现有 L0 管线补拉 `NVDA/AMD/TSM/AVGO/INTC`，从 `companyfacts.json` 恢复真实首报 `first_filing_date` 并执行 12×8 单调 PoT 审计；**严禁调用 LLM 或访问生产笔记区 / `logic_vcs`** | `core_store`, `sec_ingestor`, `market_ingestor`, `metrics_engine`, `virtual_clock`；决策：`ADR-031` | `verified` |
| 16 | `intel_hub` | `modules/intel_hub/` | L1 盲审可插拔非标情报底座（V3.2：`models` / `schema` / `schema_v32` / `clustering` / `macro_bridge` / `adapters/*` / `extractor` / `rater` / `rolling` / `blind_eval` / `daily` / `console_service` / `console_ops` / CLI）：8 路免月费信源、`world`/`market` 认识论分轨宏观桥接（支持 `world_only`）、三档因果 EWMA 滚动动量、新兴主题台账、双向匿名盲测与 `intel_daily` 日更；**严禁读 `04_owner_notes/` 或导入 `logic_vcs` / `web_console`** | `core_store`, `causal_ontology`, `macro_ingestor`（仅 `load_catalog`）, `qualitative_curator`（仅 `LlmClient` 公共路由）; 决策：`ADR-033`, `ADR-034` | `verified` |
| 17 | `causal_ontology` | `modules/causal_ontology/` | L0 三正交轴认识论本体契约、统一时间/粒度契约与 V3.3 因果图谱骨架（`vocab` / `models` / `validators` / `ohlcv_contract` / `time_contract` / `graph` / `business_units` / CLI）：`epistemic_domain × derivation_stage × data_shape` 唯一事实源、三轴时间与 PoT LOCF 对齐算子、时区日程计算、无公司名物理瓶颈 DAG 与双时态公司业务版图；**严禁调用 LLM、裸调墙钟或访问 `04_owner_notes/`** | 无（纯 Python 标准库；CLI 只读调 `macro_ingestor.registry`）; 决策：`ADR-034`, `ADR-036` | `verified` |
| 18 | `cycle_reasoner` | `modules/cycle_reasoner/` | L1 盲审四跳因果周期推理引擎与 8 检查点双轨盲测器（`packs` / `models` / `financials` / `engine` / `synthesizer` / `blind_runner` / `console_service` / CLI + `packs/*.json`）：纯 `world_only` 事实激活 → DAG 传导 → 12+3 PoT 业务版图匹配 → PoT 财务克制门控、原名/匿名双轨评估与只读报告投影；**严禁读 `04_owner_notes/` 或导入 `logic_vcs` / `web_console`** | `core_store`, `causal_ontology`, `cycle_lab`, `intel_hub`, `qualitative_curator`（仅 `LlmClient` 公共路由）; 决策：`ADR-035` | `verified` |
| 19 | `cycle_cockpit` | `modules/cycle_cockpit/` | L2 共享只读多窗格周期复盘投影与外部参考位契约层（`ohlcv` / `overlays` / `projection`）：统一日/周/月复权 OHLCV 与 PoT 宏观/指数序列、支持最多 2 条独立基本面副图、`CockpitOverlayProvider` 只读外部参考位/区间带/自定义曲线（强制 `market`/`mixed`、PoT 截断、`locked=True`），Lab 与 Live 双模式硬隔离；**严禁被 L0/L1 导入** | `core_store`, `causal_ontology`, `cycle_lab`, `cycle_reasoner`, `macro_ingestor`, `logic_vcs`（仅 Live）, `virtual_clock`（仅 Live）; 决策：`ADR-037`, `ADR-038` | `verified` |
| 20 | `forward_ledger` | `modules/forward_ledger/` | L2 生产实盘通用前向预测台账（`models` / `sources` / `snapshot` / `propose` / `report` / CLI）：面向生产库动态发现的 20+ 标的 / 主题 / 宏观冻结只读 PoT 快照（`_vcs/forward_snapshots/`，`0o750`/`0o440` + SHA-256），以合法 `fwd:<id>@<sha8>` 里程碑挂接 `logic_claims`（零改 `contracts/`），强校验必填证伪规则/指标/Owner 显式概率并拦截买卖词；**严禁被 L0/L1 导入或裸调墙钟** | `core_store`, `logic_vcs`, `virtual_clock`（只读 `metrics.sqlite` / `macro_series.sqlite` / `intel_hub.sqlite`）; 决策：`ADR-030`, `ADR-039` | `verified` |
| 21 | `live_cards` | `modules/live_cards/` | L2 声明式活卡片与天气站市场脉搏引擎（`models` / `expr_eval` / `store` / `market_pulse` / `evaluator` / `domino_matcher` / `pipeline_task` / `overlay_provider` / CLI）：5 种内置积木、纯 AST 白名单安全求值（缺值报 `unverified`）、`history/` 快照回滚与两段式提案、`privacy_scope="private"` 骨牌撞击与 4 步归因、`LiveCardsOverlayProvider`（仅 Live 模式）；**严禁被 L0/L1 导入或裸调墙钟** | `core_store`, `logic_vcs`, `macro_ingestor`, `qualitative_curator`（仅 `LlmClient` 私有路由）, `cycle_cockpit`; 决策：`ADR-030`, `ADR-040` | `verified` |

---

## 3. 仓库目录布局（2.0 治理结构）

```text
/opt/harness/
├── STANDARDS.md             # 最高工程宪法（仅 Owner 可修改）
├── INTENT.md                # 七大核心设计原则、冲突排序与 AI 裁量矩阵
├── SPEC.md                  # 业务需求说明书与非目标
├── ARCHITECTURE.md          # 本文件：当前架构、模块状态与 Impact Map
├── DECISIONS.md             # 架构决策总索引（ADR 精简目录，< 25 KB）
├── ROADMAP.md               # 2.0 里程碑路线图（Now / Next / Later / Out of Scope）
├── AGENTS.md                # AI Agent 协作与 2.0 SOP 手册
├── docs/
│   ├── BOARD.md             # 2.0 动态执行看板、跨对话交接备忘与已知技术债台账
│   ├── adr/                 # V1_ARCHIVE.md（ADR-001~024）及 2.0 单条 ADR-0XX-*.md
│   └── rfcs/                # 2.0 特性宽设计 RFC（TEMPLATE.md 与 RFC-00X-*.md）
├── scripts/
│   ├── verify.py            # 一键机器门禁（隔离/契约/锁区/膨胀/全量单测）
│   └── tests/               # 门禁脚本自测
├── contracts/               # 跨模块契约单一事实源（JSON Schema / SQL DDL / Archetypes）
├── modules/                 # 业务功能模块（每个模块独立目录与 tests/）
├── deploy/                  # systemd 服务与定时巡检部署模板
├── data/                    # 本地数据资产（不提交 Git，四层分仓）
└── runs/                    # 运行产出目录（不提交 Git）
```

---

## 4. 核心实体影响面映射表（Impact Map — 防顾此失彼必查表）

> **强制规则**：任何升级涉及下表中的核心实体时，开工前（RFC 与 Slice Pre-flight）**必须逐行核对所有消费者文件**，明确写清“改什么”或“为什么不改”。新增跨模块核心实体时必须同步补充本表。

| 核心实体 | 唯一事实源（SSOT） | 读写 / 校验 / 提示词 / 展示消费者清单 | 已知耦合与防坑提醒 |
| :--- | :--- | :--- | :--- |
| **`Archetype`**（6 大主原型） | `contracts/archetypes.json` | **契约**：`contracts/curated_knowledge.schema.json`, `contracts/metrics_tables.sql`<br>**L0**：`core_store/storage.py`（SQL CHECK 迁移）, `sec_ingestor/ingestor.py`, `metrics_engine/exporter.py`<br>**L1**：`qualitative_curator/curator.py`, `qualitative_curator/gate.py`（`ALLOWED_ARCHETYPES`）, `qualitative_curator/locale.py`（`ARCHETYPE_GUIDANCE_EN`）, `delta_monitor/{detector,evaluator,monitor,tracker,triage}.py`<br>**L2**：`briefing_engine/{briefing,confidence}.py`, `mcp_server/{owner_notes/,tools/,web_ui.py}` | `scripts/verify.py` 自动对账 5 处原型枚举；修改 `metrics_tables.sql` 必须同步确认 `core_store/storage.py` 无损迁移逻辑 |
| **`TrackingTier`**（5 级调度档位：`core` / `strike_zone` / `watchlist` / `archived` / `excluded`） | `modules/delta_monitor/policy.py`（`ALLOWED_TRACKING_TIERS` / `INACTIVE_TRACKING_TIERS`）<br>*注：待 `TD-005` 迁入 `contracts/`* | **L1**：`delta_monitor/{policy,tracker,__main__}.py`<br>**L2**：`mcp_server/{server.py,tools/,web_ui.py}` | 修改层级含义时须同步核查：`patrol_enabled` 默认开关、`strike_zone_val_pctile` 升级门控、`list_companies` 透出与 `web_ui.py` 展示过滤 |
| **`RiskTraits`**（辅助风控标签） | `modules/qualitative_curator/locale.py`（`RISK_TRAIT_GUIDANCE` + `infer_deterministic_risk_traits`）<br>*注：待 `TD-005` 迁入 `contracts/`* | **L1**：`qualitative_curator/{locale,curator}.py`<br>**L2**：`briefing_engine/briefing.py`, `mcp_server/{owner_notes/,tools/}` | L1 推导必须**纯 L0 确定性**，严禁读取 `04_owner_notes/`；L2 侧才合并展示 Owner 自定义标签 |
| **`OwnerNotes Scope`**（宏观 `_macro` / 主题 `_themes` / 个股 `<TICKER>`） | `modules/mcp_server/owner_notes/`（`common,render,reader,proposals,lifecycle`）+ `ADR-016` | **L0（仅路径定义）**：`core_store/config.py`<br>**L2**：`mcp_server/{owner_notes/,tools/,prompts.py,server.py}`, `briefing_engine/{briefing,confidence,links}.py`<br>**L1 禁区**：`qualitative_curator/*`, `delta_monitor/*` 严禁读取（`monitor.py`/`tracker.py` 仅输出 Obsidian `[[04_owner_notes/...]]` 文本链接） | 修改作用域或命名规则必须核查 `_history/` 快照正则回滚防前缀碰撞，以及 `affected_tickers` 反查逻辑；`verify.py` 已拦截绝对与相对子模块导入 |
| **`EvidenceLinks` & `Theme:` 枢纽** | `contracts/evidence_links.schema.json` + `modules/briefing_engine/links.py` | **L1**：`delta_monitor/{detector,monitor,tracker}.py`<br>**L2**：`briefing_engine/{links,briefing,confidence}.py`, `mcp_server/{owner_notes/,prompts.py,server.py,tools/}` | 跨公司边必须经 `Theme:<Slug>` 中继；写入必须走文件锁与原子写防并发竞态 |
| **`LLM Tier Routing`**（任务级模型路由与隐私降级链） | `modules/core_store/config.py`（`resolve_llm_tier_chain` / `PRIVACY_SCOPES`） | **L0（仅配置解析）**：`core_store/config.py`<br>**L1（`public` 允许免费链）**：`qualitative_curator/{failover,llm_client,decisions_client,pricing,curator}.py`, `delta_monitor/{decision_gate,triage,evaluator,tracker,monitor}.py`<br>**L2（`private` 硬阻断 `google_free`）**：`briefing_engine/briefing.py` | 任何新增 LLM/Decisions 调用点必须经由 `resolve_llm_tier_chain(..., privacy_scope)` 与 `llm_usage` 计费落账；含 `04_owner_notes/` 的 L2 调用必须锁定 `privacy_scope="private"`，严禁流入 `google_free` |
| **`LogicCommit` / `LogicVcsVocab`**（不可变逻辑版本与受控词表） | `contracts/logic_vcs_tables.sql` + `contracts/logic_vcs_vocab.json` | **L2**：`modules/logic_vcs/{vocab,hashing,schema,store,refs,integrity,queries,projection,context_capture,genesis,bridge,export,__main__}.py`, `modules/mcp_server/{owner_notes/,tools/,vcs_tools.py,clock_tools.py,server.py}`<br>**L0/L1 禁区**：`scripts/verify.py` 强制禁止 L0/L1 导入 `logic_vcs`（含相对子模块） | 严禁在 `.py` 硬编码第二份词表枚举；`scripts/verify.py` 自动对账受控词表与 SQL CHECK 约束；除 `virtual_clock/clock.py` 外严禁裸调墙钟；财报 PoT 严禁按 `period_end_date` 过滤 |
| **`ResearchClock` / `LogicClaim`**（虚拟时钟与未来不确定性生命周期） | `contracts/virtual_clock.schema.json` + `contracts/logic_claims_tables.sql` + `contracts/logic_vcs_vocab.json` | **L0**：`modules/virtual_clock/{clock,network_gate,pit_reader,sandbox,__main__}.py`<br>**L1（仅允许 L0 时钟与 PoT）**：`delta_monitor/{events,detector,tracker}.py`<br>**L2**：`briefing_engine/confidence.py`, `logic_vcs/{claims,claims_validation,tick,export}.py`, `mcp_server/{clock_tools.py,owner_notes/{proposals,lifecycle}.py,tools/{group_notes,registry}.py,server.py}`, `web_console/horizon_api.py` | `VIRTUAL` 模式禁公网禁写生产 `data/`；终态预期禁改写；`link_event_to_claims` 禁直改正式状态；`build_bitemporal_horizon_view` 纯 JSON 零 HTML；`pit_reader` 严禁用 `period_end_date` 或无保护 `immutable=1` |
| **`BitemporalHorizonView` / `WebConsole`**（双态时空逻辑图与控制台前端） | `modules/logic_vcs/tick.py`（`build_bitemporal_horizon_view`）+ `modules/web_console/static/styles/tokens.css` | **L2**：`modules/web_console/{api,horizon_api,entity_api,static_server}.py`, `modules/web_console/static/{index.html,login.html,styles/*,js/**}`, `modules/mcp_server/{server.py,web_ui.py}`（薄壳）<br>**L0/L1 禁区**：`scripts/verify.py` 强制禁止 L0/L1 导入 `web_console` | `horizon_api.py` / `entity_api.py` 严禁直连 SQL 或读 `04_owner_notes/`；`horizon_chart.js` 严禁 `fetch()` 或外网 CDN；所有 `/api/ui/*` 复用 `401` 鉴权（POST 强制 CSRF） |
| **`ClaimRule` / `EntityView`**（结构化验证规则与三态生命周期实体视图） | `modules/logic_vcs/rules.py`（`CLAIM_RULES_DDL`）+ `modules/logic_vcs/entity_view.py`<br>*注：待实战稳定后收口至 `contracts/`* | **L2**：`modules/logic_vcs/{rules,rule_evaluator,entity_view,entity_mutations,tick}.py`, `modules/mcp_server/{clock_tools.py,owner_notes/{reader,proposals}.py}`, `modules/web_console/{entity_api,horizon_api}.py` | 规则评估只读且严守 PoT（`financial_periods` 须先滤 `filing_date <= as_of` 再按 `period_end_date DESC` 排序），只亮红黄绿灯不擅改 `logic_claims` 状态 |
| **`MacroSeries`**（规范宏观/能源/信用/指数双时态序列与可插拔适配器） | `modules/macro_ingestor/catalog.json` + `modules/macro_ingestor/schema.py`（`macro_series.sqlite`）<br>*注：待稳定后收口至 `contracts/`* | **L0**：`modules/macro_ingestor/{models,http_client,schema,registry,sync,console_service,__main__}.py`, `modules/macro_ingestor/adapters/*`<br>**L1（只读 PoT 桥）**：`modules/intel_hub/macro_bridge.py`（`?mode=ro`，`120d` 新鲜度 + `-150d..-84d` 基期守卫）<br>**L2**：`modules/logic_vcs/{rules,rule_evaluator}.py`（`filing_fact.series_key` 可选绑定，只读 PoT 查库）, `modules/web_console/history_api.py`（经 `console_service.py` 纯 `?mode=ro` 展示） | 严禁在业务规则里硬编码供应商私有序列号；严禁在 URL/日志/DB 泄漏 `FRED_API_KEY`/`EIA_API_KEY`；只追加不覆写历史 `vintage_date` 与 `source_provider` |
| **`IntelHub` / `RollingWindState`**（L1 非标原子事实、滚动动量、新兴主题与盲测） | `modules/intel_hub/models.py` + `modules/intel_hub/schema.py`（`intel_hub.sqlite`） | **L1**：`modules/intel_hub/{models,schema,schema_v32,clustering,macro_bridge,extractor,rater,rolling,blind_eval,daily,console_service,console_ops,__main__}.py`, `modules/intel_hub/adapters/*`<br>**L2 编排/展示**：`modules/pipelines/{registry,runner,history}.py`, `modules/web_console/{pipelines_api,history_api}.py`（参数白名单、`?mode=ro` 读取、`emerging`/手工入库/按月异步补采） | 严禁读取 `04_owner_notes/` 或导入 `logic_vcs`/`web_console`；Prompt 禁泄露历史测试案例且须用 `adverse_headwind`；`openalex` 禁 `cited_by_count`；`rolling_wind_state` 禁把零覆盖月当 `0.0` |
| **`CycleLab`（隔离 2017–2026 历史试验场 PoT 切片）** | `modules/cycle_lab/config.py` + `data/_cycle_lab/02_metrics_db/metrics.sqlite` | **L0**：`modules/cycle_lab/{config,workspace,first_filed,stepper,console_service,__main__}.py`<br>**L2 只读展示**：`modules/web_console/history_api.py`（经 `console_service.py` 纯 `?mode=ro` 浏览） | 严禁污染生产库与笔记区；严格 `effective_first_filing_date <= as_of`、`period_end_date <= as_of` 与 `price_date <= as_of` |
| **`EpistemicOntology` / `CausalGraph` / `BusinessUnit`** | `modules/causal_ontology/vocab.py`<br>*注：待 `TD-006` 收口至 `contracts/`* | **L0**：`modules/causal_ontology/{vocab,models,validators,ohlcv_contract,graph,business_units,__main__}.py`, `modules/macro_ingestor/{models,registry,schema,console_service}.py`<br>**L1**：`modules/intel_hub/{macro_bridge,rater,rolling}.py`（`BridgeProvenance` + `epistemic_filter`）<br>**L2 展示**：`modules/web_console/static/js/views/history_cycle_macro_tab.js`（本体徽章） | `local derived` 强制传 `input_domains` 自动推导域；物理节点禁挂非 `world` 序列且禁含公司名/Ticker；`world_only` 禁 `save=True` 覆盖 `"all"` 快照；**Schema `2.0.0` 强制 `ProvenanceSpec`（含 `evidence_date <= disclosed_at`）并拒收旧包** |
| **`CycleReasoner` / `CycleEvalRun`** | `modules/cycle_reasoner/models.py` + `modules/cycle_reasoner/packs/*.json` | **L1**：`modules/cycle_reasoner/{packs,models,financials,engine,synthesizer,blind_runner,audit,console_service,__main__}.py`<br>**L2 编排/展示**：`modules/pipelines/{registry,runner,history}.py`（`cycle_eval_8cp`），`modules/web_console/history_api.py`, `static/js/views/history_blind_tab.js` | 严禁写死年份/公司/商标；禁预填未披露 `revenue_share`；`blind_runner` 必经最终 Prompt 泄露硬拦（含 `F001..Fnnn` 匿名 `fact_id`）；`--independent-blind` 剥离基线档位/分数；`0-LLM` `Spearman=1.0` 仅作管道校验，`avg_tier_agreement` 为 LLM 真实一致率 |
| **`ForwardLedger`**（生产实盘前向预测快照与台账） | `modules/forward_ledger/models.py` + `04_owner_notes/_vcs/forward_snapshots/` | **L2 底座**：`modules/forward_ledger/{models,sources,snapshot,propose,report,__main__}.py`<br>**轨道 A（Web）**：`modules/web_console/{api,forward_ledger_api}.py`, `static/js/views/{forward_ledger_view,time_studio_view}.js`<br>**轨道 B（MCP）**：`modules/mcp_server/{forward_ledger_tools.py,tools/registry.py}`<br>**L0/L1 禁区**：`scripts/gates/isolation.py` 严禁 L0/L1 导入 `forward_ledger` 与裸调墙钟 | 仅挂接既有 `logic_claims`（`fwd:<id>@<sha8>` 合法里程碑，零改 `contracts/`）；动态发现生产标的；禁默认概率与买卖词；先校验草案再冻结快照；`VIRTUAL` 时钟禁写生产 |
| **`TimeContract` / `TaskScheduler`** | `modules/causal_ontology/time_contract.py` + `modules/pipelines/scheduler_schema.py` | **L0**：`modules/causal_ontology/{time_contract,vocab}.py`<br>**L2**：`modules/pipelines/{scheduler_schema,scheduler,scheduler_tick,__main__}.py`, `modules/web_console/{pipelines_api,schedule_api}.py`, `static/js/views/{pipelines_schedule,pipelines_view}.js`, `deploy/harness-tracker.{service,timer}` | `time_contract` 严禁裸调墙钟；调度器严禁与业务 `as_of` 混用且 `VIRTUAL` 模式禁写；全部手动/定时运行共享 `scheduler.lock` |
| **`CycleCockpit` / `VendorAssets`** | `modules/cycle_cockpit/{projection,overlays}.py` + `modules/web_console/static/vendor/VENDOR_MANIFEST.json` | **L2**：`modules/cycle_cockpit/{ohlcv,overlays,projection}.py`, `modules/live_cards/overlay_provider.py`, `modules/web_console/{cockpit_api,static_server,api}.py`, `static/js/{app.js,charts/{cockpit_kline_plugins,cockpit_svg_panes,cockpit_panes}.js,views/{cockpit_view,time_studio_view}.js}`, `static/styles/cockpit_view.css`<br>**L0/L1 禁区**：`scripts/gates/isolation.py` 强制禁止 L0/L1 导入 `cycle_cockpit` | Lab 模式严禁触碰 `logic_vcs`/`04_owner_notes/`/`03_curated_kb/chart_overlays/`/`_live_cards/`；Live 严格过滤 `scope=='ticker'`；外部 Overlay 仅限 `market`/`mixed` 且禁用买卖指令词；`vendor/` 锁定 `klinecharts@9.8.12` 并过 SHA-256 校验、零外网 CDN |
| **`LiveCard` / `MarketPulse`**（声明式活卡片与跨资产脉搏） | `modules/live_cards/models.py` + `04_owner_notes/_live_cards/` | **L2 底座**：`modules/live_cards/{models,expr_eval,store,market_pulse,evaluator,domino_matcher,pipeline_task,overlay_provider,__main__}.py`<br>**L2 编排**：`modules/pipelines/{registry,runner}.py`（`live_cards_refresh`）<br>**轨道 A（Web）**：`modules/web_console/{api,cards_api}.py`, `static/js/{app.js,views/{cards_view,card_widgets}.js}`, `static/styles/cards_view.css`<br>**轨道 B（MCP）**：`modules/mcp_server/{live_cards_tools.py,tools/registry.py}`<br>**L0/L1 禁区**：`scripts/gates/isolation.py` 禁 L0/L1 导入 `live_cards` 与裸调墙钟 | AST 白名单禁 `eval`/`exec`；缺失值一律 `unverified`；`domino_matcher` 锁死 `privacy_scope="private"`、双字段对账、二手上限 `approaching`、`manual_override` 保护；`VIRTUAL` 时钟禁写生产 |

---

## 5. 演进基线与 V3.0 推进入口

- **V1.0 基线（已归档）**：原 Stage 0–7 规划的 8 大模块已全部交付验收（生产基线 `v1.0.2`，见 [DECISIONS.md](DECISIONS.md) `ADR-024`）。
- **V2.0 基线（已结档）**：完成时间维度底座（`logic_vcs` / `virtual_clock`）、双轨前端（`web_console`）、三态生命周期与 `claim_rules` 规则引擎、低成本蒸馏/漂移对齐/事件桥接/附注回填（`logic_distiller`）、零月费可插拔宏观底座（`macro_ingestor`）与共享管线中心（`pipelines`），于 `v2.4.0` 正式结档（见 [ADR-031](docs/adr/ADR-031-v2-closeout-and-v3-cycle-lab.md)）。
- **V3.0 演进**：围绕 **[ROADMAP.md](ROADMAP.md)（2017–2026 AI 周期历史试验场 + 非标情报原子事实 + 产业链瓶颈传导 + 公司逻辑业务版图 + 周期级可视化） → [docs/BOARD.md](docs/BOARD.md)（垂直切片施工与清债）** 隔离演进，严禁污染生产实盘数据。
