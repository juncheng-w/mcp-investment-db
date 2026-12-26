> **[ARCHIVED DRAFT — SUPERSEDED]**
> 本文件为 Claude 起草的初版 `RFC-014` 提案，已于 `2026-12-26` 归档留存，由瘦身修订版 [RFC-014-v3-5-eval-honesty-and-prod-forward-ledger.md](../RFC-014-v3-5-eval-honesty-and-prod-forward-ledger.md) 替代。
> 归档原因（经代码实证复核）：
> 1. `logic_claims.milestones_json` 受 `claims_validation.py` 严格列表结构约束，无法直接塞入快照哈希字典；
> 2. 前向快照强绑 12 家 AI 试验池（其中 `NVDA/AMD/TSM/AVGO/INTC` 不在生产库，而生产库现有 20 家中 13 家无映射）；
> 3. 候选样本外检查点 `2024-06` 与既有 8 点中的 `2024-Q2`（`2024-06-30`）重叠（数据泄露），且 `financials.py` 常数未纳入参数外置；
> 4. 遵循「必要克制」，暂不对明显为 v0.1 原型的正则引擎投入重型 4 族×500 次蒙特卡洛排列检验，优先落地盲测正名、溯源轻审计与生产实盘通用前向台账。

---

# RFC-014：V3.5 有效性加固——填装溯源审计、消融/安慰剂对照、封存样本外检验与前向预测台账

- **状态**：`Superseded (Archived Draft)`
- **目标版本（Target Release）**：`v3.5.0`
- **提出日期**：2026-12-26
- **所属里程碑**：V3.x — 在继续扩展可视化视角之前，先回答「周期推演引擎到底有没有真实判断力」（承接 [ROADMAP.md](../../../ROADMAP.md) 北极星验收目标与硬验收门槛）
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（仅**使用**既有 `logic_claims` 表，不改任何 `contracts/` 文件；零新增第三方依赖）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-014-validity-hardening`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并标记 `状态: Approved` 后，再按切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点（均已用只读方式在代码/数据上核实）

`RFC-010` 的 0-LLM 基线报出 `restraint 3/3`、`leak=0`、`Spearman=1.0`。这些数字证明**管道无泄露、行为可复现**，但**不能证明引擎有判断力**，原因有四：

1. **图谱与版图是在已知结果下手工填装的（事后诸葛偏差）**：
   - `ai_cycle_business_units.json` 共 `31` 条映射，其中 **`20` 条 `revenue_share = null`**，引擎退回 `_TIER_FALLBACK_SHARE`（`primary 0.70 / secondary 0.35 / emerging 0.25`）——所谓「硬轨」大半是人工档位，不是披露数字。
   - `mounted_node_ids`（该业务挂到哪个物理瓶颈）是人工判断，文件自述「`No local FY17-18 10-K full-text on disk`」，即**没有逐条回溯到当时可读到的披露文本**。
   - 关键例：`nvda_graphics_crypto_2017`（有效期 `2017-01-01..2019-06-30`）把 NVDA 当时全部业务只挂到 `speculative_crypto_mining_gpu_demand`，且 `2019-06-30` 到 `2020-01-27` 之间**没有任何 NVDA 映射**。引擎的 `only_crypto → restraint_avoid` 恰好由此触发。这个「克制」更像**填装结果**，而不是推理结果。
   - `engine.py` 的 `_NODE_KEYWORDS` 含明显事后措辞，如 `used \$\d+m of compute`、`reasoning model`、`coding agent`、`800g`。它们在对应时点之前不可能是「当时的认知」。
2. **一批魔法常数无人检验**：`5.5`（饱和）、`0.62/0.38`（purity/财务权重）、`30/20/12`（高确信门槛）、`0.62` 传导衰减、`0.90` 滞后衰减等，全部写死在 `engine.py`，且 RFC-010 Slice 4 明文允许「调优规则/图谱权重」——**同一批 8 个检查点既是设计集又是验收集**（train = test）。
3. **`Spearman = 1.0` 在 0-LLM 基线下近乎恒等式**：原名轨与匿名轨走**同一个确定性引擎**，匿名化只换文字，所以排名一致是构造使然，不是验证。真正有意义的盲测是「LLM 轨」，而 `--with-ai` 因 `503` 一直没跑（`RFC-010` 遗留项，现由 `RFC-011` 调度器可补跑）。
4. **样本极小且无基线**：克制样本 3 个、检查点 8 个、无「随机图谱/打乱映射」的分布对照，因此无法回答「随便乱挂也能得 3/3 吗？」。

此外，**回放再严格也是回看**。唯一无法作弊的验证是**前向预测**：现在冻结推演并带时间戳入账，未来由现实打分。这件事**错过了就补不回来**（`INTENT` 原则 6「必要克制」的合理例外：只做「冻结 + 入账 + 查询」，不做 V5 回测/校准引擎）。

### 1.2 本次目标（Goals）
- [ ] **G1 填装溯源契约 + 审计**：为图谱边与业务映射增加强制 `provenance`（知识基础、证据引用、是否事后标注），产出审计报表：硬数据占比、事后标注占比、关键词时代性。
- [ ] **G2 消融 / 灵敏度 / 安慰剂对照套件（全 0-LLM、确定性）**：回答「去掉事后标注后还剩什么」「阈值 ±20% 结论是否翻转」「随机打乱后 3/3 的概率是多少」。
- [ ] **G3 封存样本外检验**：在**不再改动**引擎与数据包的前提下，用事先封存的新检查点标签做真正的样本外测试；并补跑 `--with-ai` LLM 轨盲测（唯一非恒等式的盲测）。
- [ ] **G4 前向预测台账**：把「当日实盘推演」冻结快照 + 可证伪的 `logic_claims`（经 `propose → Owner 确认 → commit`）入账，未来可确定性打分。
- [ ] **G5 诚实结论条款**：结果可能是负面的。若真实结果落在安慰剂分布之内，必须如实降级文档措辞（不再宣称「已验证」）。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不做** V5 自动化回测 / Brier 校准引擎 / 反事实仿真（本 RFC 只做可审计的入账与只读打分查询）。
- **不改** 推演引擎的业务逻辑与阈值取值（`EngineParams` 提取为零行为改动重构，默认值与现网逐位一致）；若验证后需要改进，须**另开 RFC 并换一批全新样本外检查点**。
- **不做** 新前端视角（Graph / Quant / Cards）、**不做** 买卖建议、仓位或目标价字段。
- **不修** `TD-007`（`emerging` 闭环），另行立项（候选 `RFC-015`）。
- **不新增** 第三方依赖（排列检验用标准库 `random`）。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 数据结构 / 存储布局

**A. 溯源契约（`L0` 本体层 `modules/causal_ontology/`，非锁区）**——对 `BusinessUnitMapping` 与 `CausalEdge` 增加**必填** `provenance` 对象（`schema_version` 升至 `1.1.0`，加载器拒绝缺字段的旧包，包文件一次性迁移，无双轨）：

| 字段 | 类型 | 语义 |
| :--- | :--- | :--- |
| `knowledge_basis` | 枚举 | `filing_disclosed`（SEC 披露文本可直接支持）/ `contemporaneous_public`（当时公开报道/行业共识，须有 `evidence_ref` 与发布日）/ `analyst_inference`（人工推断，**默认视为可能含事后偏差**） |
| `evidence_ref` | 字符串或空 | 申报文件 accession / URL / 原子事实 `fact_id`；`analyst_inference` 可为空 |
| `evidence_date` | `YYYY-MM-DD` 或空 | 证据发布日；**必须 ≤ 该映射 `disclosed_at`**（否则门禁拒绝，=未来函数） |
| `authored_with_hindsight` | 布尔 | 作者填装时是否已知后续结果（诚实自评；`analyst_inference` 缺省 `true`） |

不变量：`knowledge_basis ∈ {filing_disclosed, contemporaneous_public}` 时 `evidence_ref` 与 `evidence_date` 必填；缺失即拒收，**不得静默补空**。

**B. 引擎参数外置（`modules/cycle_reasoner/params.py`）**：新增 `EngineParams`（`frozen dataclass`），收口 `engine.py` 中全部魔法常数（饱和尺度、权重、传导/滞后衰减、各档位阈值、`_ROLE_WEIGHTS`、`_TIER_FALLBACK_SHARE`、`_MAT_WEIGHT`、`_GRADE_WEIGHT`）。`run_checkpoint_reasoning(..., params: EngineParams = DEFAULT_PARAMS)`；`DEFAULT_PARAMS` 与现网取值逐位一致，并计算 `params_hash`（SHA-256 规范化 JSON）写入每次运行产物。

**C. 有效性报告与封存（`L1`，只写 `data/_cycle_lab/validity/` 与 `runs/validity_*`）**：
- `provenance_audit.json/md`：按 `knowledge_basis` 分布、`revenue_share` 为空占比、事后标注占比、关键词时代性表（每个正则词项在各检查点的命中数；词项出现的最早已知年份由人工登记于 `keyword_eras.json`，命中早于该年份即标红）。
- `ablation.json`：对照组 `full` / `no_hindsight`（剔除 `authored_with_hindsight=true` 的映射/边）/ `filing_only`（仅 `filing_disclosed`），逐检查点逐公司 `verdict_tier` 变化矩阵。
- `sensitivity.json`：对 `EngineParams` 各项做 `±20%` 单因素扰动，记录 `verdict_tier` 翻转清单与翻转率。
- `placebo.json`：`N`（默认 500，固定种子序列）次排列检验，统计量见 2.3。
- `holdout_seal.json`：封存清单（见 2.4）。
- `forward_snapshots/<as_of>.json`：前向快照（见 2.5）。

**D. 前向台账（`L2` 新模块 `modules/forward_ledger/`）**：
- **不新增表、不改 `contracts/`**。复用 `logic_claims`（已含 `prob_estimate`、`falsification_rule`、`observable_metric`、`horizon_end_date`、`status` 生命周期）。
- 快照与 claim 的关联：`logic_claims.milestones_json` 记录 `{snapshot_id, engine_git_sha, pack_sha256, params_hash, input_sha256}`；快照文件本身不可变（写入后只读，`sha256` 记入 claim）。

### 2.2 系统不变量
1. **隔离不变量**：
   - `cycle_reasoner` 仍为 `L1`，**严禁**读 `04_owner_notes/`、**严禁**导入 `logic_vcs`；
   - 台账写入只发生在 `L2 forward_ledger`，外部 AI 写入走 `propose → Owner 确认 → commit`；Owner 在前端亲手保存视为隐式确认（`ADR-030`）；
   - 验证套件只读 `data/_cycle_lab/` 与生产只读库，`prod_data_untouched == True` 沿用。
2. **数据真实性不变量**：
   - 严禁为凑指标而补写 `revenue_share`；无披露则保持 `null` 并如实计入「硬数据缺口」；
   - 严禁封存之后调参再「重新验收」；
   - 严禁静默跳过失败的对照组（失败必须显式记入报告）。
3. **向后兼容 / 迁移不变量**：`EngineParams` 重构后，对 `cycle_eval_20261225_142303` 做**逐字段回归**（8 检查点 × 全部候选的 `verdict_tier` 与 `composite_score` 完全相同）；包文件一次性迁移后旧 `1.0.0` 加载路径删除。

### 2.3 排列检验（安慰剂）统计量与判读（**施工前冻结，施工后不得更改**）
- **统计量 T**：`T = (正例检查点中目标受益方进入 Top-5 的命中数) + (反例检查点克制成功数)`（与 RFC-010 验收口径一致）。
- **安慰剂族**（每族独立报告，不合并）：
  1. **映射打乱**：保持各公司映射条数，随机重分配其 `mounted_node_ids`；
  2. **极性打乱**：随机翻转边 `polarity`（保持 DAG）；
  3. **节点标签置换**：保持图拓扑，随机置换节点与关键词绑定；
  4. **注入式安慰剂事实**：向每个检查点窗口注入 `K` 条与物理图谱**无任何路径**的虚构利好事实（如「某虚构消费品需求暴增」），期望**不改变任何候选档位**。
- **判读**：真实 `T` 在安慰剂分布中的单侧经验 p 值 `p = (#{T_placebo ≥ T_real}+1)/(N+1)`。
  - `p < 0.05`：「在该安慰剂族下有统计意义」（仍为小样本，措辞限于「不能由随机映射解释」）；
  - `p ≥ 0.05`：**如实宣布「该结果不能与随机区分」**，并在 `ROADMAP` / `ARCHITECTURE` / `ADR-035` 追加降级说明。

### 2.4 封存样本外检验（Holdout）
- **封存对象**：`(a)` 引擎 `git sha`、`(b)` 两份 pack 文件 `sha256`、`(c)` `params_hash`、`(d)` 新检查点集与**事先写好的预期标签**（`holdout_labels.json`：每个检查点 × 公司 → `expected_posture ∈ {advance, wait, stress_test, avoid}` + 一句话理由 + 当时可知的证据日期）。写入 `holdout_seal.json` 后 `git commit`，**之后才允许跑引擎**。
- **标签写作隔离**：标签由 Owner 本人或**未见过引擎输出**的干净上下文子 Agent 起草，Owner 终审；起草者不得读取 `cycle_eval_*` 结果。
- **候选检查点（起点，Owner 可增删）**：优先利用**已有隔离情报覆盖**以节省采集成本——`2020-03`（疫情冲击）、`2021-11`（需求/缺芯高点）、`2024-06`（HBM 放量期）；再按需补采 `2019-06`、`2025-09`（每月约数元人民币 `public` 路由抽取，实跑前输出预算估算）。
- **验收口径**：封存后一次性运行；**无论结果好坏都原样发布**。若发现需要改引擎，则本检查点集**作废为训练集**，须另换新的样本外集。
- **LLM 轨盲测**：补跑 `eval-8cp --with-ai`（经 `RFC-011` 调度器队列，`503/429` 自动退避），报告中将「0-LLM 管道一致性（恒等式，仅作 plumbing check）」与「LLM 轨原名/匿名一致性（真实盲测）」**分表展示**，禁止把前者写成验证成绩。

### 2.5 前向快照与台账 claim 规格
- **快照**（只读不可变）：对生产 `intel_hub`（`world_only`）与实盘 PoT 财务，以「今日」为 `as_of` 跑同一引擎，产出 `forward_snapshots/<as_of>.json`：全部候选档位、节点激活、引用的 `fact_id`、`engine_git_sha`、`pack_sha256`、`params_hash`、`input_sha256`。
- **候选 claim（仅提案，Owner 确认后入账）**：`scope ∈ {theme, ticker}`、`claim_type ∈ {industry_cycle, fundamental_metric, kill_condition}`；**必须**含 `falsification_rule`、`observable_metric`、`horizon_end_date`、`prob_estimate`（由 Owner 给出，系统不替其拍概率）。
- **只读打分**：`forward_ledger report` 汇总 `confirmed / falsified / expired_unresolved` 命中情况（简单命中率与分档计数，不做 Brier 校准——留给 V5）。
- **红线**：台账**只记录「周期状态 / 可观测指标」类可证伪命题**，严禁出现买卖、仓位或目标价字段（静态正则门禁 + 单测）。
- **宇宙限制声明**：现版引擎仅覆盖 12+3 试验池，前向快照输出须显式标注「覆盖范围 = 试验池」，不得被误读为全市场结论。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **SSOT**：
  - 检查点规格仍只来自 `modules/cycle_lab/config.py`；封存的新检查点以**追加方式**增加 `HOLDOUT_CHECKPOINTS`（独立元组，**不并入** `CHECKPOINTS`，防止被 8 检查点验收误用）。
  - 引擎全部可调常数仅存于 `params.py::EngineParams`；`validity` 套件严禁自带第二份常数。
  - `provenance` 枚举统一定义在 `causal_ontology/models.py`，包加载器与审计共用。
- **扩展接缝**：
  - 所有对照组通过**对已加载的 `CausalGraph` / `BusinessUnitMapping` 元组做内存变换**实现（`validity/perturb.py` 的纯函数），**不修改引擎主流程**，因此换周期/换包后全部可复用；
  - 安慰剂族以注册表（`PLACEBO_FAMILIES: dict[str, Callable]`）暴露，后续新增族无需改调度代码；
  - 前向快照与台账解耦：快照为 `L1` 产物，台账为 `L2` 消费者（读快照 JSON，不 import 引擎内部）。
- **模块落位**：
  - `modules/cycle_reasoner/params.py`（新）、`modules/cycle_reasoner/validity/{audit,perturb,ablation,sensitivity,placebo,holdout,report}.py`（新子包，每文件 `< 350` 行）；
  - `modules/forward_ledger/{snapshot,propose,report,__main__}.py`（新 `L2` 模块）；
  - 不向 `briefing.py` / `tools.py` 等 `>800` 行历史文件添加任何代码。
- **开源选型核查**：排列检验与 `±20%` 扰动用标准库 `random` / `statistics` 即可，体量小、无依赖；`scipy`/`numpy` 属重型依赖，不引入（`INTENT` 原则 7：先问有无成熟轻量方案——此处标准库已足够，无需第三方）。
- **双轨能力对等核查（`ADR-030`）**：
  - **共享底座**：验证套件与台账逻辑全部下沉 `cycle_reasoner/validity/` 与 `forward_ledger/`；
  - **轨道 A（人类前端）**：本 RFC 仅在 `history_blind_tab` 追加只读「有效性」卡片（总结表与 `p` 值；是否做见 §8 开放问题 Q3）；台账确认沿用现有 `logic_vcs` 人类直写通道；
  - **轨道 B（外部 AI）**：提供只读 MCP 工具 `forward_ledger_report` 与走两段式的 `forward_ledger_propose`；本期可延后到 Slice 4 末尾，若延后须登记黄灯。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`BusinessUnitMapping` / `CausalEdge`**（新增 `provenance`） | `modules/causal_ontology/{models,validators,business_units,graph}.py` | 写（模型/校验） | **S1**：新增必填字段与门禁；旧 `1.0.0` 包一次性迁移，删旧加载分支 |
| **两份 pack JSON** | `modules/cycle_reasoner/packs/{compute_cycle_graph,ai_cycle_business_units}.json`、`packs.py` | 写（迁移）/读 | **S1**：逐条补 `provenance`；无证据者如实标 `analyst_inference` + `authored_with_hindsight=true`，**不得为过审而伪造 `evidence_ref`** |
| **引擎常数**（→ `EngineParams`） | `modules/cycle_reasoner/engine.py`、`blind_runner.py`、`__main__.py`、`modules/pipelines/registry.py`（`cycle_eval_8cp`） | 读/写 | **S2**：零行为改动重构，逐字段回归 `cycle_eval_20261225_142303` |
| **`CheckpointSpec` / `CHECKPOINTS`** | `modules/cycle_lab/config.py`、`cycle_cockpit`、`web_console/history_api.py` | 读 | **S3**：新增独立 `HOLDOUT_CHECKPOINTS`，不污染现有 8 检查点消费者（复盘舱仍只读 8 点） |
| **`CycleEvalRun` 产物** | `modules/cycle_reasoner/console_service.py`、`web_console` | 读/UI | **S2/S3**：报告增加 `params_hash` 字段与「恒等式」标注；`console_service` 兼容读取新字段 |
| **`logic_claims`**（仅使用） | `modules/logic_vcs/claims.py`、`mcp_server`、`web_console` | 写（经既有通道） | **S4**：不改表与契约；严守 `propose → Owner 确认 → commit` |
| **隔离门禁** | `scripts/gates/isolation.py` | 校验 | **S4**：登记 `forward_ledger` 为 `L2`（可导入 `logic_vcs`，**禁止被 L0/L1 导入**）；`validity` 子包沿用 `L1` 规则 |
| **治理文档** | `ARCHITECTURE.md`（新增模块 #20 与 Impact 行）、`SPEC.md`、`ROADMAP.md`、`DECISIONS.md`、`docs/BOARD.md` | 写 | **S5** |
| **6 个 `locked` 锁区** | `contracts/` 等 | 无 | **明确不触碰** |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：填装溯源契约 + 审计报表
- **本步只做什么**：
  - `causal_ontology` 新增 `provenance` 模型、枚举与校验（`evidence_date ≤ disclosed_at`、非 `analyst_inference` 必须有证据）；
  - 迁移两份 pack：能回溯到本地 `data/_cycle_lab/01_raw_vault/` 申报文本或已入库原子事实者填 `filing_disclosed` / `contemporaneous_public`，其余**如实**标 `analyst_inference`；
  - 实现 `validity/audit.py` 与 `keyword_eras.json`，输出 `provenance_audit.md`（含「`20/31` 缺 `revenue_share`」「NVDA 2019-06-30→2020-01-27 版图空窗」「事后措辞关键词」等具体清单）。
- **允许触碰路径**：`modules/causal_ontology/`、`modules/cycle_reasoner/{packs,packs.py,validity}/`、`scripts/gates/isolation.py`（仅登记新子包）。
- **反偷懒红线**：
  - 严禁为通过门禁而编造 `evidence_ref`；
  - 严禁保留 `1.0.0` 与 `1.1.0` 双轨加载；
  - `keyword_eras.json` 的「最早已知年份」须有人工出处注释，不得由 LLM 凭记忆填写后不复核。
- **验收标准**：加载器拒绝缺 `provenance` / `evidence_date > disclosed_at` / 非推断却无证据的包（≥ 3 个异常单测）；审计报告可复现（同输入逐字节相同）；`scripts/verify.py` 全绿。

### Slice 2：`EngineParams` 提取 + 消融 / 灵敏度 / 安慰剂套件
- **本步只做什么**：
  - 提取 `EngineParams` 并通过**逐字段回归**证明零行为改动；
  - 实现 `perturb` 纯函数、消融三组（`full` / `no_hindsight` / `filing_only`）、`±20%` 单因素灵敏度、四个安慰剂族与排列检验（固定种子，`N=500`）；
  - **统计量 T 与判读规则在本 Slice 开工前已由 §2.3 冻结**，实现不得修改；
  - 产出 `ablation / sensitivity / placebo` 报告，并把 0-LLM 基线的 `Spearman=1.0` 在报告与前端文案中改标为「管道一致性检查（plumbing check）」。
- **允许触碰路径**：`modules/cycle_reasoner/`、`modules/web_console/`（仅文案标注）、`modules/pipelines/registry.py`（仅传参透传）。
- **反偷懒红线**：
  - `validity` 内严禁复制引擎逻辑（必须调用 `run_checkpoint_reasoning`）；
  - 任何对照组失败不得静默忽略；
  - 严禁因结果不好看而调整 §2.3 的统计量或 `N`。
- **验收标准**：
  - 回归：与 `cycle_eval_20261225_142303` 全字段一致；
  - 单测：固定种子可复现；排列检验的 `p` 值边界（真实结果为最优/最差各一例）；注入式安慰剂事实不改变档位的正向用例 + 一个「故意把安慰剂节点连上图谱后应当被检出」的负向用例（证明检验有效）；
  - 真实数据：报告三类对照结论，**无论好坏如实落盘**。

### Slice 3：封存样本外检验 + `--with-ai` LLM 轨盲测
- **本步只做什么**：
  - 起草并封存 `holdout_labels.json`（隔离起草，见 §2.4），提交 `holdout_seal.json` 后才允许运行；
  - 对既有情报覆盖月份（`2020-03` / `2021-11` / `2024-06`）运行；按 Owner 预算批准后补采 `2019-06`、`2025-09`；
  - 通过调度器补跑 `eval-8cp --with-ai`（以及样本外集的 LLM 轨），分表呈现。
- **允许触碰路径**：`modules/cycle_lab/config.py`（仅追加 `HOLDOUT_CHECKPOINTS`）、`modules/cycle_reasoner/validity/holdout.py`、`data/_cycle_lab/`。
- **反偷懒红线**：
  - 封存提交的 `git sha` 必须**早于**任何样本外运行产物的时间戳；
  - 样本外结果出来后**严禁改引擎/包再重跑同一集合**；
  - `503/429` 时按调度器退避，不得换成伪造或缓存结果。
- **验收标准**：封存 → 运行 → 发布全流程可审计；出具「样本外命中表 + 是否落入安慰剂分布」；至少 2 个边界单测（封存缺失即拒绝运行、封存后 pack 哈希不一致即拒绝运行）。

### Slice 4：`forward_ledger` —— 前向快照与台账（`L2`）
- **本步只做什么**：
  - `snapshot`：以今日为 `as_of` 对生产 `world_only` 情报与实盘 PoT 财务跑引擎，写入不可变快照（含 `engine_git_sha / pack_sha256 / params_hash / input_sha256`）；
  - `propose`：基于快照生成「候选可证伪 claim」草案（不含概率，概率由 Owner 填），经 `logic_vcs` 现有 `propose → Owner 确认 → commit` 通道入账；
  - `report`：只读汇总各 claim 状态与命中；
  - 在 `scripts/gates/isolation.py` 登记 `forward_ledger = L2`；视 §8 Q4 决定是否同步提供对等只读 MCP 工具。
- **允许触碰路径**：`modules/forward_ledger/`、`modules/pipelines/registry.py`（可选：登记月度快照管线）、`scripts/gates/isolation.py`、`modules/mcp_server/tools/`（仅在 Q4 选择提供时）。
- **反偷懒红线**：
  - 不得新建台账表或改 `contracts/`；
  - 无 `falsification_rule` / `observable_metric` / `horizon_end_date` 的草案一律拒绝入账；
  - 出现买卖/仓位/目标价字段即门禁失败；
  - 快照写入后不得修改（只读权限 + 哈希校验）。
- **验收标准**：快照可复算（同输入同 `input_sha256` 同输出）；2 个边界异常（缺证伪条件被拒、快照被篡改被检出）；一次真实快照 + 至少 3 条经 Owner 确认入账的真实 claim 作为首批样本。

### Slice 5（固定收尾）：异脑红队审查、文档与 `ADR-039` 归档
- **删除退场旧代码**：删除 pack `1.0.0` 加载分支与 `engine.py` 内联常数；清理验证期临时脚本。
- **异脑独立红队审查**：派发干净上下文 `research` 子 Agent，逐项挑刺：统计量是否被事后改动、封存时间线、`provenance` 是否被伪造、是否出现双轨僵尸代码、报告措辞是否夸大结论。
- **文档与账本同步**：`ADR-039`、`DECISIONS.md` 索引、`ARCHITECTURE.md`（新增 `forward_ledger` 与 Impact 行）、`ROADMAP.md`（按验证结果调整措辞）、`docs/BOARD.md`（同时**修正**当前「Active Branch 仍指向已合并的 `feat/rfc-013-...`」的过时记录，并登记黄灯决策）。
- **全量门禁**：`python3 scripts/verify.py` 全绿 + `V` / `MU` / `ORCL` 黄金样本零回归 + 合并 `main`、打 `v3.5.0`、提醒 Owner 是否推送 `origin`。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径退场时间点**：Pack `1.0.0` 加载与引擎内联常数在 **Slice 2 / Slice 1 迁移完成当次即删除**，严禁并行保留。
- **主要风险与应对**：
  1. **结果为负**：这是被允许且被预期的结果之一。`G5` 要求如实降级措辞；价值在于在更大投入前暴露问题。
  2. **样本外标签仍含作者偏见**：用「隔离起草 + Owner 终审 + 封存哈希」降低而非消除；报告中明确声明小样本局限，并以 Slice 4 的前向台账作为最终裁判。
  3. **补采情报成本**：仅在 Owner 批准预算后补采；先用已有覆盖月份。
  4. **`provenance` 迁移工作量**：31 映射 + 17 边，量可控；无证据者诚实标 `analyst_inference`，不追求「全绿」。
- **生产回滚方案**：本 RFC 不改生产表结构。验证产物落在 `data/_cycle_lab/validity/` 与 `runs/`；`forward_ledger` 写入的 claim 属 `logic_vcs` 不可变提交链，可经既有回滚能力撤销。异常时 `git revert` 对应切片即可。
- **主机资源评估**：零新增常驻进程、零新增依赖；排列检验为纯 CPU 单线程，`N=500 × 8` 检查点预计秒到分钟级，按单并发串行运行，不超 `MemoryMax=512M` 边界；`--with-ai` 与补采经调度器串行并带退避。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[ ] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`
- **锁区解锁授权（如适用）**：`不适用（本 RFC 零锁区触碰）`
- **补充意见**：

---

## 8. 开放问题（请 Owner 在冻结前回复）

1. **Q1 样本外标签的起草人**：由您亲自起草，还是由「干净上下文子 Agent 起草 + 您终审」？（我倾向后者，您只需审、不必写。）
2. **Q2 补采预算**：是否批准为 `2019-06`、`2025-09` 补采情报并跑 `public` 路由 LLM 抽取（预计总额数元人民币量级，实跑前我会出精确估算）？若不批准，样本外集只用已有覆盖的 3 个月份。
3. **Q3 前端展示**：是否在「盲测对比」页签增加只读「有效性」卡片，还是本期仅出 Markdown/JSON 报告（更符合「必要克制」）？
4. **Q4 MCP 对等工具**：`forward_ledger_report` / `forward_ledger_propose` 是否在本 RFC 内同步提供，还是延后到下一个小迭代（登记黄灯）？
5. **Q5 前向快照频率**：一次性建立首批 + 之后月度自动快照（接入调度器），还是仅手动触发？
6. **Q6 对「结果为负」的预案确认**：若安慰剂检验显示 `p ≥ 0.05`，是否同意按 §2.3 在 `ROADMAP` / `ADR-035` 中降级措辞，并暂停新增可视化视角、转为改进引擎（另开 RFC + 全新样本外集）？
