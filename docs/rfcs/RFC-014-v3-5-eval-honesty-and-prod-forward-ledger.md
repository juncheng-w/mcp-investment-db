# RFC-014：V3.5 盲测正名、填装溯源轻审计与生产实盘前向预测台账

- **状态**：`In Progress`
- **目标版本（Target Release）**：`v3.5.0`
- **提出日期**：2026-12-26
- **所属里程碑**：V3.x — 在继续扩展前端可视化视角或重做推演引擎 V2 之前，先完成**评价口径诚实化、填装溯源显性化、并立刻开跑生产实盘前向预测台账**（承接 [ROADMAP.md](../../ROADMAP.md) 与 [INTENT.md](../../INTENT.md) 原则 1「保真确定」/ 原则 6「必要克制」；替代已归档初稿 [RFC-014.claude-draft.md](archive/RFC-014-v3-5-validity-hardening-and-forward-ledger.claude-draft.md)）
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（严格零锁区触碰、零 `contracts/` 修改、零新增第三方依赖）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-014-eval-honesty-and-forward-ledger`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并标记 `状态: Approved` 后，再按垂直切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点（均经代码与实库只读核实）

V3.3（`RFC-010` / `ADR-035`）产出的 0-LLM 基线（`cycle_eval_20261225_142303`）报出 `restraint 3/3`、`leak=0`、`Spearman=1.0`。但逐行核查代码与实跑产物后，存在四个必须正面面对的事实：

1. **0-LLM `Spearman=1.0` 是管道恒等式，且现行 `--with-ai` 存在基线锚定**：
   - `blind_runner.py` 在 0-LLM 模式下将原名轨算出的 `shared_nodes` 直接传给盲测轨再走同一确定性函数，排名完全一致是构造使然，只证明管道无泄露，不证明判断力；
   - `synthesizer.py` 在 `--with-ai` 模式下将确定性基线的 `baseline_tier` 与 `baseline_posture` 直接喂入 Prompt，导致即便补跑 LLM 轨也会被基线严重锚定；
   - 实跑产物 `cycle_eval_20261225_142303/summary.json` 显示，在 `2023-04` 与 `2023-06` 两个核心 `positive_test` 检查点上，`NVDA` 甚至未进入 Top-5（Top-5 为 `TSM / AVGO / FIX / MSFT / ORCL`）且 `high_conviction` 为空。
2. **V3.3 数据包与规则仍是 v0.1 原型，事后填装占比未显性量化**：
   - `ai_cycle_business_units.json` 共 `31` 条映射，其中 `20` 条 `revenue_share = null`（回退人工档位），`nvda_graphics_crypto_2017` 仅挂加密节点且 `2019-06-30..2020-01-27` 存在空窗；`engine.py` 正则含明显事后措辞（如 `used \$\d+m of compute`、`reasoning model`），且 `financials.py` 同样硬编码了一批评分与库存过剩阈值。
   - **克制判断**：既然肉眼已知现版只是 v0.1 原型，此时花 5 个切片为其建造 4 族 × 500 次蒙特卡洛安慰剂检验和词源考据表属于过度工程——应当用**轻量溯源 + 简单消融**亮明家底，把重型样本外统计验收留给未来真正改版引擎 V2 的 RFC。
3. **唯一无法作弊的验证是「现在就开跑生产实盘前向台账」**：
   - 历史回放再严谨也绕不开隐式 hindsight，真实时间流逝错过就补不回来；
   - **宇宙对齐现实**：当前生产库 `metrics.sqlite` 含 20 家标的（`V / MU / ORCL / GOOGL / MSFT / KLAC / ETN / FIX / CME / MCO / LIN / FNV / TPL / PANW / FTNT / CHKP / FFIV / GEN / RBRK / COIN`）+ `logic_vcs` 含 9 条 Theme 与 1 条 Macro，而 `NVDA / AMD / TSM / AVGO / INTC` 并不在生产库内。因此**生产前向台账必须与 12 家 AI 试验池解耦**，优先直接服务**现有生产库 20 标的 + 9 主题 + 1 宏观**，并预留未来接入多类推演引擎的扩展缝。
4. **复用 `logic_claims` 的契约边界**：现有 `claims_validation.py::validate_milestones()` 严格限定 `milestones` 为 `[{"date": "YYYY-MM-DD", "label": "<=80 chars"}]` 列表，**不能**把任意 JSON 元数据字典直接塞进 `milestones_json`。台账快照元数据必须独立不可变落盘，再以合法短里程碑锚点挂接 `logic_claims`。

### 1.2 本次目标（Goals）
- [ ] **G1 盲测正名与无锚定 LLM 真盲测**：在报告与前端将 0-LLM `Spearman=1.0` 明确标为「管道一致性检查（Plumbing Check）」；为 `synthesizer`/`blind_runner` 增加 `--independent-blind` 模式（剥离 `baseline_tier`/`baseline_posture`/`composite_score` 防止基线锚定），经 `RFC-011` 调度器实跑 `eval-8cp --with-ai` 与 `--independent-blind` 并如实发布结果。
- [ ] **G2 填装溯源契约（Schema `2.0.0`）与轻量消融审计**：为 `BusinessUnitMapping` 与 `CausalEdge` 增加必填 `provenance` 字段（升级至 `2.0.0` 避免与现网 `1.1.0` 撞号），产出确定性 `provenance_audit.md/json` 与三组轻量消融（`full` / `no_hindsight` / `filing_only`），诚实量化硬数据占比与事后标注依赖。
- [ ] **G3 生产实盘通用前向预测台账（`L2 modules/forward_ledger/`）**：面向**现有生产库（20 标的 + 9 Theme + 1 Macro）**建立不可变状态快照 + 严格校验的可证伪 `logic_claims` 提案/入账 + 只读命中率报表，零改 `contracts/`，遵守 `ADR-030` 双轨写入纪律与“禁买卖/仓位/目标价”红线，并落地首批真实实盘前向记录。
- [ ] **G4 诚实文档校准**：按真实盲测与消融结果，如实校准 `ROADMAP.md`、`docs/BOARD.md` 与 `ADR-035` 补充说明，绝不夸大 v0.1 引擎的“已验证”程度。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不做**针对现版 v0.1 原型的 4 族 × 500 次蒙特卡洛排列检验、`±20%` 全参数灵敏度扫描与 `keyword_eras.json` 人工词源考据（留待未来**引擎 V2 改造 RFC** 时，连同 `engine.py` + `financials.py` 常数外置与真正干净的样本外集一并立项，且明确排除已进入训练集的 `2024-06`）。
- **不改**现版确定性引擎的评分公式与阈值（保持 `cycle_eval_20261225_142303` 0-LLM 逐字段零回归）。
- **不向生产库新增标的**（`NVDA / AMD / TSM / AVGO / INTC` 暂留隔离 `_cycle_lab`，本期前向台账严格针对生产库现有 20 标的 + 9 Theme + 1 Macro）。
- **不做** V5 自动化回测 / Brier Score 校准引擎 / 反事实仿真。
- **不做**新前端重型视角（Graph / Quant / Cards）与 `TD-007`（`emerging` 闭环，另立 `RFC-015`）。
- **严禁**任何买卖建议、仓位建议或目标价字段。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 数据结构 / 存储布局 / 契约变更

#### A. 填装溯源契约（`L0 modules/causal_ontology/`，非锁区）
在 `modules/causal_ontology/models.py` 新增冻结数据类 `ProvenanceSpec`，作为 `BusinessUnitMapping` 与 `CausalEdge` 的**必填**字段；两份 pack 文件统一升级至 `schema_version = "2.0.0"`（一次性迁移，删除旧版无 `provenance` 的兼容加载分支）：

| 字段 | 类型 | 必填与校验语义 |
| :--- | :--- | :--- |
| `knowledge_basis` | 枚举（`PROVENANCE_BASES`） | `filing_disclosed`（SEC 申报原文可核实）/ `contemporaneous_public`（当时公开报道或行业一手资料）/ `analyst_inference`（人工推断，默认视作可能含事后偏差） |
| `evidence_ref` | `str \| None` | `knowledge_basis != "analyst_inference"` 时**必填非空**（SEC accession / 本地底稿锚点 / `fact_id` / URL）；`analyst_inference` 允许为 `None` |
| `evidence_date` | `YYYY-MM-DD \| None` | `knowledge_basis != "analyst_inference"` 时**必填合法 ISO 日期**；挂在 `BusinessUnitMapping` 上时**强制 `evidence_date <= disclosed_at`**（否则拒收，拦截未来函数） |
| `authored_with_hindsight` | `bool` | 作者填装时是否已知后续结果（诚实自评；`analyst_inference` 默认推荐 `true`，绝不允许借默认 `false` 洗白） |

#### B. 盲测模式字段扩展（`L1 modules/cycle_reasoner/`）
在 `cycle_eval_*/summary.json` 顶层新增只读元字段（向后兼容旧报告读取）：
- `eval_mode`: `"plumbing_check_0llm"` | `"llm_refinement"` | `"llm_independent_blind"`
- `baseline_anchored`: `bool`（`0-LLM` 为 `true`，`llm_refinement` 为 `true`，`llm_independent_blind` 为 `false`）
- `spearman_interpretation`: 字符串枚举（`"plumbing_identity_not_validity"` vs `"dual_track_llm_consistency"`）

#### C. 生产实盘通用前向预测台账（`L2 modules/forward_ledger/`，零锁区、零改 `contracts/`）

1. **不可变快照存储（自动继承 `ADR-011` L1 盲审隔离）**：
   - 目录：`data/04_owner_notes/_vcs/forward_snapshots/`
   - 快照文件：`<snapshot_id>.json`（`snapshot_id = fwd_<YYYYMMDD>_<scope>_<target>_<short8>`），原子写入后设只读权限（`0o444`），文件内含完整规范化负载与自校验字段：
     - `schema_version`: `"1.0.0"`
     - `snapshot_id`, `as_of_date`, `recorded_at`, `source_kind`（本期为 `"prod_state_v1"`）
     - `scope`（`macro` | `theme` | `ticker`）, `target_id`（规范化目标，且必须存在于当前生产库）
     - `universe_manifest`: `{"prod_tickers_count": 20, "prod_themes_count": 9, "snapshot_scope_only": true}`
     - `code_git_sha`, `input_sha256`, `payload_sha256`
     - `state_payload`: 严格 PoT 只读截取的当期客观底盘（个股取 `metrics.sqlite` 最新 `filing_date <= as_of` 财务与估值快照 + 关联 `macro_series.sqlite` 最新 PoT 值 + 近 30/90 天生产 `intel_hub.sqlite` `world_only` 匹配事实 ID + `logic_vcs` 当前活跃规则灯号与最新 commit ID；主题/宏观取对应 `logic_vcs` head + 关联标的/宏观 PoT 指标 + `world_only` 事实 ID）
   - 只追加索引：`data/04_owner_notes/_vcs/forward_snapshots/index.jsonl`（每行一条 JSON 记录，串联 `claim_id`、`snapshot_id`、`snapshot_sha256`、`scope`、`target_id`、`as_of_date`、`source_kind`、`linked_commit_id`）。

2. **与既有 `logic_claims` 的 100% 合法挂接（零改 `contracts/logic_claims_tables.sql` 与 `claims_validation.py`）**：
   - 前向台账中的每条预测本身就是一条标准 `logic_claims` 记录（沿用 `open → confirmed / partially_confirmed / falsified / expired_unresolved / superseded` 不可篡改状态机与 SQLite 触发器）；
   - 通过现有 `milestones` 合法格式挂载锚点：`{"date": "<as_of_date>", "label": "fwd:<snapshot_id>@<sha8>"}`（严格满足 `YYYY-MM-DD` 与 `<= 80` 字符校验）；
   - **台账入账硬前置门禁**（在 `forward_ledger/propose.py` 强制校验，缺一不可）：
     - `claim_type ∈ {"industry_cycle", "fundamental_metric", "catalyst_event", "macro_regime", "kill_condition"}`；
     - `observable_metric` 必填非空（明确未来看什么客观指标/事实）；
     - `falsification_rule` 必填非空（明确什么情况下算证伪）；
     - `horizon_end_date` 必填（若 `claim_type == "kill_condition"` 则须填 `review_date`，与现有三态生命周期一致）；
     - `prob_estimate` 必填且在 `[0.01, 0.99]`，**必须由人类 Owner 显式提供**（系统严禁替 Owner 拍概率默认值）；
     - `claim_text` / `short_label` / `observable_metric` / `falsification_rule` 均须通过 EN/ZH **禁止投资建议正则门禁**（拦截买入/卖出/加减仓/目标价/仓位词）。

### 2.2 系统不变量（Invariants，任何 Slice 绝不可打破）
1. **四层与双轨隔离不变量（`ADR-011` / `ADR-030`）**：
   - `modules/causal_ontology/` 保持 `L0`（禁 LLM、禁墙钟、禁读 `04_owner_notes/`）；
   - `modules/cycle_reasoner/` 保持 `L1`（禁读 `04_owner_notes/`、禁导入 `logic_vcs` / `forward_ledger` / `web_console`）；
   - `modules/forward_ledger/` 登记为 `L2`（在 `scripts/gates/isolation.py` 加入 `L0_FORBIDDEN_IMPORTS` 与 `L1_FORBIDDEN_IMPORTS`）；快照落盘在 `04_owner_notes/_vcs/forward_snapshots/`，天然屏蔽 L1；
   - 外部 AI 经 MCP 创建前向 claim **强制走 `propose → Owner 确认 → commit` 两段式流程**，严禁直写 `logic_claims`；Owner 在前端或 CLI 显式确认后走既有 `logic_vcs` 不可变提交链。
2. **数据真实性与时间不变量**：
   - 严禁为通过 `provenance` 门禁编造 `evidence_ref` 或把事后推断标成 `authored_with_hindsight=false`；
   - 严禁为补全指标瞎填 `revenue_share` 或给未入账概率填默认 `0.5`；
   - `forward_ledger` 全部时间读取走注入的 `ResearchClock`（`VIRTUAL` 模式下禁止写生产 `data/`，严格遵守 `assert_write_target_allowed`）；
   - 快照写入后不可修改，`report` 每次必检文件存在性与 `payload_sha256` 完整性，篡改即显式标红报错。
3. **向后兼容与零回归不变量**：
   - `cycle_reasoner` 0-LLM 基线输出与 `cycle_eval_20261225_142303` 逐字段一致；
   - 既有 `logic_claims`（非前向台账创建的存量 claim）完全不受影响，旧 `cycle_eval_*` 报告在前端与 `console_service` 中向后兼容展示。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - `PROVENANCE_BASES` 枚举统一定义于 `modules/causal_ontology/vocab.py`，`models.py` / `graph.py` / `business_units.py` / `cycle_reasoner/audit.py` 共用；
  - 禁止买卖/目标价正则（`FORBIDDEN_ADVICE_RE`）抽离/复用单一定义，供 `synthesizer.py` 与 `forward_ledger/propose.py` 共享校验语义（注意 L2 可用 L0/独立工具，严禁反向让 L1 导入 L2，可在 `causal_ontology` 或各自常量保持单测对账）；
  - 生产标的与 Theme 清单实时从 `metrics.sqlite` 与 `logic_vcs.sqlite` 只读发现，**严禁在 `forward_ledger` 硬编码 20 家 ticker 名单**（未来生产库扩容至 `NVDA` 等标的时自动覆盖）。
- **扩展接缝（Extension Seams）**：
  - **`SnapshotSource` 协议（`modules/forward_ledger/sources.py`）**：定义 `capture(config, scope, target_id, clock) -> SnapshotCaptureResult` 与注册表 `SNAPSHOT_SOURCES`。本期实现 `"prod_state_v1"`（面向生产库现有标的/主题/宏观）；未来引擎 V2 成熟或 AI 标的入生产库后，直接注册 `"cycle_reasoner_v2"` 即可无缝接入，无需改台账核心与报表层。
  - **独立盲测 Prompt 构造开关**：`synthesizer.py::_build_user_prompt(..., include_baseline: bool = True)` 通过显式参数控制是否剥离基线档位，避免复制两套 Prompt 模板。
  - **消融过滤器**：`cycle_reasoner/audit.py` 通过对内存中的 `CausalGraph` / `tuple[BusinessUnitMapping, ...]` 做纯函数过滤并直接调用 `run_checkpoint_reasoning`，严禁复制打分逻辑。
- **模块落位原则**：
  - 新建 `modules/cycle_reasoner/audit.py`（`< 300` 行，负责溯源统计与 3 组轻量消融）；
  - 新建 `modules/forward_ledger/{__init__,models,sources,snapshot,propose,report,__main__}.py`（每文件 `< 300` 行）；
  - **严禁**往 `briefing.py`、`tools.py`、`owner_notes.py`、`web_ui.py` 等历史大文件堆新业务逻辑；MCP 侧新建轻量工具组 `modules/mcp_server/forward_ledger_tools.py` 并注册至 `tools/registry.py`。
- **开源选型核查**：本 RFC 全部能力基于 Python 标准库（`hashlib`、`json`、`sqlite3`、`dataclasses`、`re`），零新增第三方依赖，满足低内存主机（`MemoryMax=512M`）约束。
- **双轨能力对等核查（`ADR-030`）**：
  - **共享底座**：快照生成、校验、提案校验、索引维护与只读打分报表全部下沉 `modules/forward_ledger/`；
  - **轨道 A（人类前端 `web_console`）**：
    1. 在 `history_blind_tab.js` 修正 0-LLM 盲测文案标注（区分「管道一致性」与「AI 真盲测」）；
    2. 新增轻量只读 API `/api/ui/forward-ledger/report` 与简洁只读「前向台账」概览面板/卡片（展示未到期/待复核/已结算命中率与快照校验灯色）；人类录入前向 claim 复用既有实体工作台直写通道或由 CLI 显式确认入账；
  - **轨道 B（外部 AI `mcp_server`）**：
    1. 新增只读工具 `get_forward_ledger_report`（查看前向台账汇总、单条明细与快照完整性）；
    2. 新增两段式工具 `propose_forward_claim`（先生成不可变生产快照，校验必填证伪规则与概率后，委托既有 `propose_owner_note_update(..., claims_ops=...)` 产出 `proposal_id`，**严禁绕过 Owner 确认直写**；Owner 通过现有 `commit_owner_note_update` 确认后自动补写快照-claim 索引）。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`CycleEvalRun`** | `modules/cycle_reasoner/{blind_runner,synthesizer,console_service,__main__}.py`、`modules/pipelines/{registry,runner}.py`、`modules/web_console/static/js/views/history_blind_tab.js` | 读/写/Prompt/UI | **S1**：新增 `eval_mode` / `baseline_anchored` / `--independent-blind`；前端与报告区分「管道一致性」与「AI 盲测」；`cycle_eval_8cp` 管线支持独立盲测选项 |
| **`EpistemicOntology` / `CausalGraph` / `BusinessUnit`** | `modules/causal_ontology/{vocab,models,graph,business_units}.py`、`modules/cycle_reasoner/packs/{compute_cycle_graph,ai_cycle_business_units}.json`、`packs.py`、`audit.py` | 写/校验/读 | **S2**：`PROVENANCE_BASES` + `ProvenanceSpec` 必填校验；两份 pack 一次性升 `2.0.0` 并诚实填装，删旧版加载分支；新增 `audit.py` 溯源与三组轻量消融 |
| **`LogicClaim` / `OwnerNotes Scope`** | `modules/logic_vcs/{claims,claims_validation,entity_mutations}.py`、`modules/mcp_server/owner_notes/{proposals,lifecycle}.py` | 读/写（零改契约） | **S3**：只通过既有合法 `milestones` 列表项与标准两段式/人类直写通道写入，不改 SQL 表与校验器；`lifecycle.py` 提交含 `fwd:` 锚点的 claim 时回调/同步补登 `index.jsonl`（或由 `forward_ledger` 自动按 `milestones` 幂等对账索引，优先纯只读对账+提交后补登，零侵入 `owner_notes`） |
| **`ForwardLedger`（新增实体）** | `modules/forward_ledger/*`、`modules/mcp_server/{forward_ledger_tools.py,tools/registry.py}`、`modules/web_console/{api.py,forward_ledger_api.py,static/js/**}`、`scripts/gates/isolation.py` | 写/读/UI/MCP/校验 | **S3**：完整落地共享底座 + 双轨接入 + `isolation.py` 登记 `L2` 隔离拦截 |
| **`MacroSeries` / `IntelHub` / `Metrics DB`** | `modules/macro_ingestor/`、`modules/intel_hub/`、`data/02_metrics_db/metrics.sqlite` | 只读（`?mode=ro`） | **S3**：仅由 `ProdStateSnapshotSource` 严格 PoT 只读截取，绝不写入任何 L0/L1 表 |
| **治理文档与看板** | `ARCHITECTURE.md`、`ROADMAP.md`、`DECISIONS.md`、`docs/adr/ADR-039-*.md`、`docs/BOARD.md` | 写 | **S4**：补录模块 #20、Impact Map、诚实校准口径、修正 `BOARD.md` 过时分支名 |
| **6 个 `locked` 锁区** | `contracts/`、`core_store/`、`sec_ingestor/`、`market_ingestor/`、`metrics_engine/`、`virtual_clock/` | 无 | **明确零触碰** |

> **对 `index.jsonl` 挂接零侵入说明**：当外部 AI 通过 `propose_forward_claim` 生成快照并返回 `proposal_id` 时，快照文件已落盘且 `claim` 的 `milestones` 携带 `"fwd:<snapshot_id>@<sha8>"`；`forward_ledger/report.py` 扫描 `logic_claims` 中带 `fwd:` 里程碑锚点的记录即可**确定性反查快照文件并校验 SHA-256**，`index.jsonl` 作为只追加快照注册账本在创建快照时写入。这样**完全无需侵入修改 `owner_notes/lifecycle.py` 内部提交事务**，更干净、无状态分裂风险。

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：盲测正名 + 无基线锚定 LLM 真盲测（`cycle_reasoner` + `web_console`）
- **本步只做什么**：
  - `synthesizer.py` 增加 `include_baseline: bool = True` 参数：当 `include_baseline=False` 时，从 LLM 输入的 `CANDIDATES` 中剥离 `baseline_tier`、`baseline_posture`、`composite_score`、`bottleneck_purity_score`、`financial_score`，保留物理节点压力、PoT 事实样本、挂载关系与原始 PoT 财务指标，让 LLM 真正独立判断；
  - `blind_runner.py` 支持 `independent_blind: bool = False`（CLI `--independent-blind`，管线 `cycle_eval_8cp` 同步透出选项），并在 `summary.json` / `report.md` 写入 `eval_mode`、`baseline_anchored` 与 `spearman_interpretation`；
  - `console_service.py` 与 `history_blind_tab.js` 兼容旧报告，并在 UI 清晰区分「0-LLM 管道一致性（非判断力验证）」与「LLM 盲测（含/不含基线锚定）」；
  - 经 `RFC-011` 调度器实跑 1 次 `--with-ai`（基线精炼轨）与 1 次 `--independent-blind`（无锚定真盲测轨），如实留存运行结果。
- **允许触碰路径**：`modules/cycle_reasoner/{synthesizer,blind_runner,console_service,__main__}.py`、`modules/cycle_reasoner/tests/`、`modules/pipelines/{registry,runner}.py`、`modules/web_console/static/js/views/history_blind_tab.js`。
- **反偷懒红线**：
  - 严禁改动确定性引擎打分逻辑（0-LLM 回归与 `cycle_eval_20261225_142303` 逐字段一致）；
  - `--independent-blind` 模式下，`_BlindPromptGuardClient` 仍须对最终渲染 Prompt 做零泄露硬拦截，且单测断言 Prompt 中不出现 `baseline_tier` / `baseline_posture` / `composite_score`；
  - 遇到 `503/429` 按调度器退避重跑，严禁造假或截断检查点凑数。
- **验收标准**：
  - 单测覆盖：独立盲测 Prompt 剥离断言、零泄露拦截、`eval_mode` 枚举校验、旧 `summary.json` 向后兼容（≥ 4 个用例含 2+ 边界异常）；
  - 真实运行：产出 1 份真实 `--independent-blind` 8 检查点报告并完整保留（无论好坏）。

### Slice 2：填装溯源契约（Schema `2.0.0`）+ 轻量消融审计（`causal_ontology` + `cycle_reasoner`）
- **本步只做什么**：
  - `causal_ontology/{vocab,models,graph,business_units}.py` 新增 `PROVENANCE_BASES` 与 `ProvenanceSpec` 必填校验（含 `evidence_date <= disclosed_at` 防未来函数门禁与 `schema_version == "2.0.0"` 强校验）；
  - 一次性迁移 `compute_cycle_graph.json`（17 边）与 `ai_cycle_business_units.json`（31 映射）至 `2.0.0`：本地 `data/_cycle_lab/01_raw_vault/` 可核实者标 `filing_disclosed` 并填真实 `evidence_ref`/`evidence_date`，当时公开里程碑标 `contemporaneous_public`，其余**如实**标 `analyst_inference` + `authored_with_hindsight=true`；
  - 新增 `modules/cycle_reasoner/audit.py`（及 CLI 子命令 `audit-packs`），输出 `provenance_audit.json/md`：统计 `knowledge_basis` 分布、`revenue_share=null` 占比（20/31）、时间覆盖空窗，并运行 3 组确定性轻量消融（`full` / `no_hindsight` / `filing_only`）对比 8 检查点档位变化。
- **允许触碰路径**：`modules/causal_ontology/`、`modules/cycle_reasoner/{packs/,packs.py,audit.py,__main__.py,tests/}`。
- **反偷懒红线**：
  - 严禁为过审编造任何 `evidence_ref` 或 `evidence_date`；
  - 严禁保留 `1.0.0` / `1.1.0` 无 `provenance` 双轨兼容加载分支；
  - `audit.py` 严禁复制引擎打分代码，必须调用 `run_checkpoint_reasoning`。
- **验收标准**：
  - 单测覆盖：缺 `provenance` 拒收、`evidence_date > disclosed_at` 拒收、非 `analyst_inference` 却缺 `evidence_ref` 拒收、旧版本 `schema_version` 拒收、三组消融结果确定性可复现；
  - 真实数据：实跑产出 `provenance_audit.md` 并核实 `0-LLM full` 与历史基线零回归。

### Slice 3：生产实盘通用前向预测台账（`L2 modules/forward_ledger/` + 双轨接入）
- **本步只做什么**：
  - 新建 `L2 modules/forward_ledger/`：
    - `sources.py`：`SnapshotSource` 协议 + `ProdStateSnapshotSource`（面向生产库现有 20 标的 + 9 Theme + 1 Macro，严格 `?mode=ro` 与 `ResearchClock` PoT 截取）；
    - `snapshot.py`：原子写入只读不可变快照至 `data/04_owner_notes/_vcs/forward_snapshots/<id>.json`（`0o444`），追加 `index.jsonl`，提供 `verify_snapshot()` 篡改检测；
    - `propose.py`：强校验 `observable_metric`、`falsification_rule`、`horizon_end_date`（或 `kill_condition` 的 `review_date`）、`prob_estimate`（必须显式传入）与 EN/ZH 禁止买卖/目标价门禁，并自动注入合法 `milestones` 锚点 `{"date": as_of, "label": "fwd:<snapshot_id>@<sha8>"}`；
    - `report.py`：确定性扫描 `logic_claims` 中带 `fwd:` 锚点的记录，交叉核对快照 SHA-256，汇总各状态计数、到期提醒、按 `scope` / `claim_type` / `prob_bucket` 命中率（纯确定性，零 LLM）；
    - `__main__.py`：提供 `snapshot` / `propose` / `report` / `verify` CLI；
  - 在 `scripts/gates/isolation.py` 登记 `forward_ledger` 禁止被 `L0` / `L1` 导入；
  - **轨道 B（MCP）**：新增 `modules/mcp_server/forward_ledger_tools.py`（`get_forward_ledger_report` 只读 + `propose_forward_claim` 两段式提案），注册进 `tools/registry.py`；
  - **轨道 A（Web）**：新增 `modules/web_console/forward_ledger_api.py`（只读 `GET /api/ui/forward-ledger/report`）及极简只读面板展示；
  - **实盘开跑**：基于生产库现有标的/主题冻结首批真实快照，并经 Owner 亲自确认落库 `>= 3` 条真实可证伪前向 claim。
- **允许触碰路径**：`modules/forward_ledger/`、`modules/mcp_server/{forward_ledger_tools.py,tools/registry.py,tests/}`、`modules/web_console/{api.py,forward_ledger_api.py,static/js/**,tests/}`、`scripts/gates/isolation.py`、`scripts/tests/`。
- **反偷懒红线**：
  - 严禁修改 `contracts/` 或新增 SQLite 表；
  - 严禁在 `forward_ledger` 硬编码 20 家标的列表（须从生产库动态发现）；
  - 严禁系统替 Owner 填默认 `prob_estimate`；
  - MCP `propose_forward_claim` 严禁直写 `logic_claims`，必须产出待确认 `proposal_id`；
  - 严禁在 `forward_ledger` 裸调 `datetime.now()` / `date.today()`，必须注入 `ResearchClock`（单测验证 `VIRTUAL` 模式下禁止写生产路径）。
- **验收标准**：
  - 单测覆盖：快照确定性复算、快照内容被篡改后 `verify_snapshot()` 报红、缺失 `falsification_rule` 或 `prob_estimate` 被拒、含买卖/目标价词被拒、`VIRTUAL` 时钟写生产被拦截、MCP 两段式提案不直写数据库、`L0/L1` 导入 `forward_ledger` 被 `scripts/verify.py` 拦截（≥ 7 个核心与边界单测）；
  - 真实运行：在生产库现有标的上成功冻结快照、通过 `commit_owner_note_update` / 人类直写落库 ≥ 3 条真实前向 claim，并输出首份 `forward_ledger report`。

### Slice 4（固定收尾）：删旧、异脑红队审查、文档校准与 `ADR-039` 归档
- **删除退场旧代码**：确认已无 pre-`2.0.0` pack 加载分支与临时验证脚本。
- **异脑独立红队审查**：派发干净上下文 `research` 子 Agent，拿着本 RFC + `ARCHITECTURE.md` Impact Map + `git diff` 逐项挑刺（重点核查：是否伪造 `provenance`、独立盲测 Prompt 是否真无基线泄露、`forward_ledger` 隔离与两段式写入、快照不可篡改性、文档措辞是否诚实无夸大）。
- **文档与账本同步**：
  - 新建 `docs/adr/ADR-039-v3-5-eval-honesty-and-prod-forward-ledger.md` 并在 `DECISIONS.md` 索引登记；
  - 更新 `ARCHITECTURE.md`（新增模块 #20 `forward_ledger` 与 Impact Map 行）；
  - 如实更新 `ROADMAP.md` 与 `ADR-035` 补充说明（明确 V3.3 0-LLM 基线仅证明管道无泄露，引擎 V2 改造时再启用干净样本外集与统计检验）；
  - 更新 `docs/BOARD.md`（顺手修正当前仍指向 `feat/rfc-013-klinecharts-multi-pane` 的过时 `Active Branch` 记录）。
- **全量门禁与上线**：`python3 scripts/verify.py` 100% 通过 + 黄金样本（`V` / `MU` / `ORCL`）零回归 + 重启 `harness-mcp` 验活 + 合并 `main`、打 `v3.5.0` Tag、清理特性分支并询问 Owner 是否推送 `origin`。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径退场时间点**：`causal_ontology` 无 `provenance` 的 pre-`2.0.0` pack 加载分支在 **Slice 2 迁移当次直接删除**，严禁双轨保留。
- **主要风险与应对**：
  1. **无锚定 LLM 真盲测与消融结果偏弱**：这是预期之内的真实体检结果。按 G4 如实降级文档措辞，为后续引擎 V2（补真实历史分部营收、去事后正则、打通 `TD-007`）提供清晰基线，而非掩盖问题。
  2. **生产 `intel_hub.sqlite` 历史尚短（目前仅 `2026-12` 单月）**：`ProdStateSnapshotSource` 对不足 90 天窗口的事实数如实标注 `intel_window_days_covered`，不补零、不伪造；随每日 `intel_daily` 自动累积逐步完整。
  3. **首批前向 claim 样本量少**：先在 Slice 3 落库 ≥ 3 条真实实盘 claim 跑通全链路，后续结合日常研究与月度复盘自然累积。
- **生产回滚方案**：本 RFC 零 SQLite DDL 变更；`forward_ledger` 产生的 claim 均在 `logic_vcs` 不可变版本链中可追溯/可 `supersede`，快照目录独立于现有笔记文件；代码异常时按 Slice `git revert` 即可无损回退。
- **主机资源评估**：零新增常驻进程、零新增第三方依赖；Slice 1 的 LLM 盲测经 `RFC-011` 单并发调度器串行执行并带 `503/429` 自动退避；Slice 2 轻量消融仅跑 3 组 × 8 检查点（数秒级），远低于 `MemoryMax=512M` 边界。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`
- **锁区解锁授权（如适用）**：`不适用（本 RFC 零锁区触碰）`
- **补充意见**：`Q1=加轻量只读面板 (#horizon/ledger)；Q2=先纯手动 / CLI / MCP 按需冻结；Q3=仅针对生产库现有标的/主题，首批真实 claim 待 Owner 审阅确认概率后入账。`

---

## 8. 冻结前只需确认的 3 个轻决策

1. **Q1 Slice 3 前端展示粒度**：在 Web 控制台新增一个轻量只读「前向台账」概览面板（展示进行中/到期/命中率与快照校验灯色），还是本期仅提供 CLI + MCP `get_forward_ledger_report`（更极简）？*（推荐：轻量只读面板 + MCP 双轨齐备，改动极小且一眼能看实盘台账。）*
2. **Q2 快照触发方式**：首批手动冻结后，是否顺手在 `modules/pipelines/` 登记一条月度自动快照管线（只生成只读底盘快照，**不自动**创建 claim），还是先纯手动触发？*（推荐：先纯手动 + CLI/MCP 按需冻结，等积累 1–2 个月再决定是否定时。）*
3. **Q3 首批 ≥ 3 条实盘前向 claim 选哪些标的/主题**：待 Slice 3 落地后由你选定（例如你当前最关注的 2–3 个实盘持仓/观察标的或 Theme），系统出底盘快照，由你填概率与证伪线后确认入账。
