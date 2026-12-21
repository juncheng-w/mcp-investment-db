# RFC-002：虚拟时钟（过去回拨 / 未来前拨）与逻辑未来不确定性生命周期

- **状态**：`Completed`（2026-12-21 已完工验收、合并 `main` 并打 Tag `v2.2.0`；`ADR-028` 归档，`contracts/` 已重锁）
- **目标版本（Target Release）**：`v2.2.0`（排在 `RFC-005` `v2.1.1` 模块拆包之后）
- **提出日期**：2026-12-19
- **所属里程碑**：`M2.2 — V2.0 双时间轴仿真底座与实时逻辑不确定性演化`
- **是否涉及 `locked` 锁区或 `contracts/`**：**是，仅新增契约文件**（`contracts/virtual_clock.schema.json`、`contracts/logic_claims_tables.sql`、`contracts/README.md`）。**零改动**既有 L0 财务采集与算账底座（`core_store`、`sec_ingestor`、`market_ingestor`、`metrics_engine`、`metrics_tables.sql`）。
- **前置/联动依赖**：与 [RFC-001（Git-like 逻辑版本管理）](RFC-001-logic-version-control.md) 共享 `ClockProtocol` 与双时间戳（`recorded_at` vs `effective_at`）契约；推荐顺序：`RFC-001`（或先落 `RFC-002 Slice 1` 时钟底座）→ `RFC-002` 全量闭环。
- **计划开发分支**：`feat/rfc-002-virtual-clock`

> **设计定位**：本 RFC 只做宽设计，不写业务代码。它同时解决 2.0 投研系统的两个根本时间问题：
> 1. **系统级虚拟时钟（过去 ↔ 未来）**：支持安全地回拨过去做防未来函数（Zero Lookahead）回放测试，以及前拨未来做逻辑到期、检视触发与时间衰减演练，且**物理隔离绝不污染生产数据**；
> 2. **认知级实时不确定性（现在 → 不确定的未来）**：面向“现在”的实时投研，将投资逻辑指向未来的不确定预期建模为一等公民（`logic_claims`），打通“新消息到达 → 冲击未决预期 → Owner 修正逻辑落新版本”与“时钟推进 → 到期/沉睡/上游漂移告警 → 不确定性坍缩与校准度回测”闭环。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
1. **代码时间源散落且未分“墙钟 vs 研究时钟”**：全库目前有 24 个源码文件直接调用 `datetime.now()` / `date.today()` / `utc_now_iso()`；无法回拨过去做无偏差历史重放，也无法前拨未来测试到期与衰减逻辑。
2. **回拨测试极易发生“未来函数泄露”与“生产污染”**：
   - 财报若误按 `period_end_date` 而非公开披露日 `filing_date` 过滤，回拨到 `2026-01-15` 会偷看到 `2026-02-15` 才披露的 2025 年报；
   - 回拨模式下若未封死实时网络接口（SEC / Yahoo / RSS），会把“今天”的新闻与股价拉进过去；
   - 前拨到 2027 年或回拨到 2025 年测试时，若直接写真实 `data/`，会彻底污染正在积累的真实回测数据库。
3. **实时投研缺少“未来不确定性”建模**：财务事实指向过去、永不改变；而投资逻辑永远指向不确定的未来。目前逻辑只有文本覆盖，没有“兑现时间窗口、概率/不确定性评级、被哪条新消息冲击、最终是印证/证伪还是到期未决”的结构化演进链，未来很难做认知校准度（Calibration）复盘。

### 1.2 本次目标（Goals）
- [x] 新建纯确定性 L0 基础设施模块 `modules/virtual_clock/`：提供统一 `ResearchClock`（`LIVE` / `VIRTUAL_PAST` / `VIRTUAL_FUTURE`）、实时公网硬闸门、物理隔离的仿真沙箱运行时，以及严格按 `filing_date <= as_of` 的 Point-in-Time（PoT）只读数据视图。
- [x] 严格区分 **基础设施墙钟**（OAuth 过期、HTTP 超时、Job ETA、审计 `recorded_at`，永远用真实系统时间）与 **研究逻辑时钟**（数据切片、逻辑提交、到期扫描、回测截面，统一注入 `ResearchClock`）。
- [x] 在 L2 `modules/logic_vcs/` 扩展 `logic_claims`（指向未来的可检验预期）与 `claim_event_impacts`（新消息冲击桥）表及确定性生命周期引擎：
  - 实时场景：新消息到达时，在 L2 层精准匹配并提示受影响的 `open` 预期，支持 Owner 修正逻辑时一键串联 `resulting_commit_id` 与 `supersedes_claim_id`；
  - 时间推进场景：纯确定性 `clock_tick` 扫描全部 `open` 逻辑与预期，输出 `fresh / due_for_review / stale / horizon_expired / upstream_drifted` 体检面板（0 LLM 消耗）。
- [x] 保持 `ADR-011` L1 盲审隔离绝对完整：`modules/virtual_clock/` 绝不读 `04_owner_notes/`；所有与 Owner 逻辑/预期对撞的动作全部留在 L2。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不修改既有 L0 采集与算账引擎的线上实时行为**：`LIVE` 模式下 `sec_ingestor`、`market_ingestor`、`metrics_engine` 行为 100% 保持不变。
- **不把 OAuth 鉴权、HTTP 超时、SMTP 发送时间、异步队列 ETA 接入虚拟时钟**：系统运维层永远使用真实墙钟，防止回拨时钟导致 OAuth Token 异常或服务不可用。
- **暂不实现自动化模拟交易/收益曲线回测计算器**：本 RFC 负责提供“可回拨/可前拨的无污染仿真环境 + 不确定性坍缩与校准度原始数据集”，收益归因引擎留待后续 RFC。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 双轨模块分层与隔离架构（严守 `ADR-011`）

```text
┌────────────────────────────────────────────────────────────────────┐
│  L0 纯确定性时间基础设施：modules/virtual_clock/                    │
│  （严禁调用 LLM，严禁读取 04_owner_notes/，可被 L0/L1/L2 安全导入） │
│  - clock.py        : ResearchClock + ClockProtocol + 模式判定       │
│  - network_gate.py : VIRTUAL 模式公网硬闸门                         │
│  - sandbox.py      : 沙箱目录构建（生产只读 + 写入重定向 runs/）    │
│  - pit_reader.py   : 严格 filing_date <= as_of 的 PoT 只读视图      │
└───────────────────────────────┬────────────────────────────────────┘
                                │ 依赖（只读注入）
       ┌────────────────────────┴────────────────────────┐
       ▼                                                 ▼
[L1 盲审模块: delta_monitor / curator]    [L2 驾驶舱与逻辑库: logic_vcs / briefing / mcp]
仅接收 ResearchClock 与 PoT 视图           - logic_vcs/claims.py : 未来预期生命周期
（仍严禁碰 04_owner_notes/）               - logic_vcs/tick.py   : 到期/沉睡/上游漂移体检
                                           - mcp_server/clock_tools.py : 仿真与体检工具
```

### 2.2 统一时钟契约（`ClockProtocol` & `contracts/virtual_clock.schema.json`）

所有受虚拟时钟管理的业务模块必须通过统一接口取时间：
- `mode`: `"live"` | `"virtual_past"` | `"virtual_future"`
  - 判定规则：给定 `virtual_now_utc` 与真实墙钟 `real_now_utc` 对比，`< real_now_utc` 为 `virtual_past`，`> real_now_utc` 为 `virtual_future`（精确到秒；未设定虚拟时间则为 `live`）。
- `now_utc() -> datetime`：当前业务/仿真 UTC 时间（即 `as_of`）。
- `today() -> date` / `as_of_date() -> str`（`YYYY-MM-DD`）。
- `wall_now_utc() -> datetime`：真实物理墙钟（仅用于审计字段 `recorded_at`）。
- `is_virtual -> bool`：是否为虚拟仿真态。
- `sandbox_id -> str | None`：`VIRTUAL` 模式下**必填**非空沙箱会话 ID；`LIVE` 模式下恒为 `None`。
- `assert_live_network_allowed(action: str) -> None`：`VIRTUAL` 模式下直接抛出 `VirtualClockNetworkBlockedError`。
- `assert_write_target_allowed(target_path: Path, prod_data_dir: Path) -> None`：`VIRTUAL` 模式下若目标路径落在真实生产 `data/` 目录内，直接抛出 `VirtualClockWriteViolationError`！

### 2.3 物理隔离的仿真沙箱模型（防生产库污染）
当以 `VIRTUAL_PAST` 或 `VIRTUAL_FUTURE` 启动一次仿真测试会话（`session_id`）时：
- 沙箱工作目录固定落于 `runs/_sim_sandboxes/<YYYYMMDD_HHMMSS>_<session_id>/`（已被 `.gitignore` 忽略，随用随删）：
  - `01_raw_vault/` & `02_metrics_db/metrics.sqlite`：**只读引用**生产底稿与指标库（通过 `pit_reader.py` 施加 `<= as_of` 过滤，绝不修改生产文件）；
  - `03_curated_kb/` & `04_owner_notes/`：在沙箱内创建独立工作副本（按需复制指定标的或截至 `as_of` 通过 `logic_vcs.time_travel(as_of)` 还原的逻辑截面），所有仿真期间的写入、逻辑修正、合成未来事件注入、虚拟提交全部落盘在沙箱内！
  - `clock_state.json`：记录本次沙箱的 `mode`、`initial_as_of`、`current_as_of`、`step_history`（支持单步前拨 `advance_to(new_date)` 连续演练！）。

### 2.4 未来不确定性数据模型（`contracts/logic_claims_tables.sql`，落于 `logic_vcs.sqlite`）

与 `RFC-001` 的 6 张表同库共存，严格外键联动 `logic_commits(commit_id)`：

#### (1) `logic_claims` — 指向未来的可检验预期（不确定性一等公民）
| 字段 | 类型 | 约束与语义 |
| :--- | :--- | :--- |
| `claim_id` | `TEXT PRIMARY KEY` | 确定性/UUID 预期版本主键 |
| `claim_group_id` | `TEXT NOT NULL` | 同一核心押注跨多次修正的逻辑家族 ID（追踪“同一假设如何随新消息演化”） |
| `supersedes_claim_id` | `TEXT` | FK → `logic_claims(claim_id)`；被新消息修正时指向旧版预期 |
| `created_commit_id` | `TEXT NOT NULL` | FK → `logic_commits(commit_id)`；诞生于哪次逻辑提交 |
| `scope` | `TEXT NOT NULL` | `CHECK (scope IN ('macro', 'theme', 'ticker'))` |
| `target_id` | `TEXT NOT NULL` | `MARKET` / `Theme:<Slug>` / `<TICKER>` |
| `branch` | `TEXT NOT NULL DEFAULT 'main'` | 与 `RFC-001` 分支接缝对齐 |
| `short_label` | `TEXT NOT NULL` | 极短甘特条标签（<= 40 字，专供 `RFC-003` 未来时间轴图表直接渲染，避免把长段论证硬塞进条带） |
| `claim_text` | `TEXT NOT NULL` | 指向未来的完整判断陈述 |
| `claim_type` | `TEXT NOT NULL` | SSOT：`fundamental_metric` / `industry_cycle` / `competitive_moat` / `catalyst_event` / `macro_regime` / `kill_condition` |
| `as_of_date` | `TEXT NOT NULL` | 立下该预期时的“现在”日期 `YYYY-MM-DD`（由 `ResearchClock` 注入） |
| `horizon_start_date` | `TEXT` | 预期窗口起点（默认等于 `as_of_date`） |
| `horizon_end_date` | `TEXT` | 预期窗口截止日 `YYYY-MM-DD`（`NULL` 表示开放式长期观察，但须配 `review_date`） |
| `horizon_precision` | `TEXT NOT NULL DEFAULT 'day'` | SSOT：`day` / `month` / `quarter` / `event` / `open_ended`（决定 `RFC-003` 甘特条末端形态：硬截止线 / 区间框 / 渐隐不确定长尾） |
| `review_date` | `TEXT` | 下次强制检视日 `YYYY-MM-DD`（前拨时钟测试到期提醒的核心锚点） |
| `milestones_json` | `TEXT` | 可选 JSON 数组（如 `[{"date": "2027-02-15", "label": "FY26Q4 财报检验"}]`），支持在单条长周期甘特条上挂载多个中途检视旗标 |
| `prob_estimate` | `REAL` | 可选主观概率 `CHECK (prob_estimate IS NULL OR (prob_estimate >= 0.01 AND prob_estimate <= 0.99))`（供未来 Brier Score 校准度回测） |
| `uncertainty_band` | `TEXT` | 可选不确定性分级：`low` / `medium` / `high` / `extreme` |
| `observable_metric` | `TEXT` | 可观测验证指标（如 `gross_margin`, `rpo_yoy`, `capex_to_dep`） |
| `falsification_rule` | `TEXT` | 明确的证伪触发条件 |
| `status` | `TEXT NOT NULL` | 生命周期终态与活态：`open` / `under_review` / `confirmed` / `partially_confirmed` / `falsified` / `expired_unresolved` / `superseded` |
| `resolved_at` | `TEXT` | 不确定性坍缩的业务/虚拟日期（仅终态非空） |
| `resolved_by_commit_id` | `TEXT` | FK → `logic_commits(commit_id)`；哪次提交终结了该预期 |
| `resolution_note` | `TEXT` | 复盘归因说明 |
| `recorded_at` | `TEXT NOT NULL` | 真实物理墙钟审计时间 |

#### (2) `claim_event_impacts` — 实时新消息与未来预期的对撞记录
| 字段 | 类型 | 约束与语义 |
| :--- | :--- | :--- |
| `impact_id` | `TEXT PRIMARY KEY` | 确定性幂等 ID |
| `claim_id` | `TEXT NOT NULL` | FK → `logic_claims(claim_id)` |
| `event_source` | `TEXT NOT NULL` | `sec_filing` / `delta_event_inbox` / `earnings_call` / `synthetic_sim` / `manual` |
| `event_ref` | `TEXT NOT NULL` | 事件唯一标识（如 `event_id`、SEC accession 号或人工事件 ID） |
| `event_published_at` | `TEXT NOT NULL` | 事件真实发布时间（严格要求 `<= observed_at`） |
| `observed_at` | `TEXT NOT NULL` | 在哪个“现在”观测到该冲击（由 `ResearchClock` 注入） |
| `impact_direction` | `TEXT NOT NULL` | `reinforces` / `challenges` / `invalidates` / `inconclusive` |
| `impact_weight` | `TEXT NOT NULL DEFAULT 'medium'` | SSOT：`low` / `medium` / `high`（供 `RFC-003` 时间轴区分重大冲击菱形与常规消息权重） |
| `summary` | `TEXT NOT NULL` | 新消息如何影响原未来预期的简要说明 |
| `resulting_commit_id` | `TEXT` | FK → `logic_commits(commit_id)`；若 Owner 据此修正了逻辑，绑定对应新提交 |
| `recorded_at` | `TEXT NOT NULL` | 真实物理墙钟审计时间 |

### 2.5 系统不变量（Invariants）
1. **绝对零未来函数（`filing_date` 红线）**：在 `pit_reader.py` 中，`financial_periods` 与 `insider_trades` **强制按 `filing_date <= as_of` 过滤**（若 `filing_date IS NULL` 则在严格 PoT 回拨模式下**排除**并计入诊断计数，绝不拿 `period_end_date` 冒充公开时间！）；行情日线按 `date <= as_of`；事件收件箱按 `published_at <= as_of`。
2. **绝对零生产污染**：`VIRTUAL` 模式（无论回拨过去还是前拨未来）严禁向真实 `data/` 写入任何字节，由 `assert_write_target_allowed` 在存储层强制拦截。
3. **绝对零公网偷渡**：`VIRTUAL` 模式严禁调用 SEC / Yahoo 行情 / Yahoo RSS 实时网络请求，必须由 `assert_live_network_allowed` 拦截；前拨未来演练所需的“未来消息”必须显式以 `event_source='synthetic_sim'` 注入沙箱收件箱。
4. **不确定性只坍缩不改写**：已进入终态（`confirmed` / `falsified` / `superseded` 等）的 `logic_claims` 不允许回退修改原始 `prob_estimate` 或 `as_of_date`，防止事后篡改历史校准度数据。
5. **L1 盲审不破防**：`delta_monitor` 和 `qualitative_curator` 只能使用 `modules/virtual_clock/`（L0 纯时间与 PoT 视图），**严禁读取 `logic_claims` 或 `04_owner_notes/`**。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - 时钟模式与 PoT 过滤规则契约：`contracts/virtual_clock.schema.json`；
  - 预期与冲击词表（`claim_types`、`uncertainty_bands`、`claim_statuses`、`impact_directions`、`event_sources`）：统一并入 `contracts/logic_vcs_vocab.json`（与 `RFC-001` 共享唯一词表加载器 `modules/logic_vcs/vocab.py`，避免出现两份词表文件）；
  - 表结构：`contracts/logic_claims_tables.sql`。
- **扩展接缝（Extension Seams）**：
  1. **多步仿真时钟推进（Simulation Stepper）**：`VirtualSession.advance_to(next_date)` 预留步进接口，未来做全自动“按周/按季滚动回测（Walk-Forward Backtest）”时可直接复用；
  2. **校准度统计接缝**：`logic_claims` 原生包含 `prob_estimate` + `horizon_end_date` + `status`，未来回测引擎无需解析文本即可直接计算 Brier Score、胜率曲线与平均证伪提前量；
  3. **上游标脏联动接缝**：`tick.py` 直接读取 `RFC-001` 的 `commit_upstream_refs` 与 `logic_refs`，天然产出 `upstream_drifted` 告警，成为未来 Epic B 级联标脏引擎的确定性数据源；
  4. **L2 实时消息对撞接缝**：`claim_event_impacts` 同时兼容 `delta_monitor` 真实事件与沙箱 `synthetic_sim` 未来事件，同一套逻辑可在真实投研与虚拟前拨演练中 100% 复用；
  5. **RFC-003 双态时空图表统一读模型接缝（Bitemporal Horizon Projection）**：在 `modules/logic_vcs/tick.py` 提供前端框架无关的确定性 JSON 输出接口 `build_bitemporal_horizon_view(clock, tickers=None, include_resolved=True)`，一次交付整张定制图表（泳道甘特图 + 垂直「NOW」拖动线）所需全部字段：
     - `as_of` & `clock_mode`（垂直「NOW」线位置，前拨/回拨时只需换 `clock` 即可重算整图）；
     - `lanes[]`（按 `macro → theme → ticker` 组织的三层泳道）；
     - `past_commits[]`（「NOW」线左侧的版本节点 + 当时价格/估值锚点）；
     - `event_impacts[]`（新消息冲击菱形 + `impact_weight` + 指向修正 commit 的连线）；
     - `future_bars[]`（「NOW」线右侧的不确定性甘特条：`short_label`、起止日期、`horizon_precision`、`milestones_json`、`prob_estimate`/`uncertainty_band`、健康态 `fresh/due_for_review/stale/horizon_expired/upstream_drifted`、坍缩终态及 `supersedes_claim_id` 演化折线）；
     - `dependency_edges[]`（跨泳道 `macro → theme → ticker` 依赖连线与漂移告警状态）。
     未来 `RFC-003` 独立前端模块只需直接消费该 JSON，**零 SQL 拼接、零 Markdown 正则解析、零后端返工**。
- **模块落位原则**：
  - L0 时钟、闸门、沙箱、PoT 只读视图独立落于 **`modules/virtual_clock/`**（单文件 `< 400` 行）；
  - L2 预期生命周期、新消息对撞与时钟健康体检独立落于 **`modules/logic_vcs/claims.py`** 与 **`modules/logic_vcs/tick.py`**；
  - MCP 新工具独立落于 **`modules/mcp_server/clock_tools.py`**（仅在 `tools.py` 做极薄委托注册），绝不膨胀历史大文件。

---

## 4. 变更影响面核查表（Impact Matrix）

对照 [ARCHITECTURE.md](../../ARCHITECTURE.md) 第 4 节及仓库实测的 24 个时间触点逐项核查：

| 涉及实体 / 模块 | 消费者文件 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **系统墙钟（明确排除虚拟化）** | `mcp_server/{oauth,jobs,server,notifier}.py`, `qualitative_curator/llm_client.py` | 保持真实墙钟 | **无需接入虚拟时钟**（OAuth/HTTP 超时/队列 ETA 必须永远走物理时间） |
| **新增：`ResearchClock` / PoT 视图** | `modules/virtual_clock/{clock,network_gate,sandbox,pit_reader}.py` | 新建 L0 核心 | **Slice 1**：纯确定性实现并配完整边界单测 |
| **`LogicCommit` (`RFC-001`)** | `modules/logic_vcs/{store,context_capture,queries}.py` | 注入 `ResearchClock` | **Slice 2**：将 `RFC-001` 预留的 `ClockProtocol` 默认实现无缝对接 `modules.virtual_clock.ResearchClock`，并复用 `pit_reader.py` |
| **L2 简报与财报日历** | `modules/briefing_engine/confidence.py`（34 处日期与近 30 天财报窗） | 接受可选 `clock` | **Slice 2**：`confidence.py` 关键入口接受可选 `clock: ClockProtocol | None = None`（默认 `LiveClock`），回拨过去时按 `as_of` 推算当时未来 30 天财报窗与覆盖度 |
| **L1 监控与事件过滤** | `modules/delta_monitor/{detector,events,tracker}.py` | 接受可选 `clock` + 网络闸门 | **Slice 2**：事件拉取前调用 `clock.assert_live_network_allowed()`，历史回放只读 `published_at <= as_of` 的收件箱事件；**仍严禁读取 `04_owner_notes/`** |
| **L0 采集器（网络护栏）** | `modules/sec_ingestor/client.py`, `modules/market_ingestor/client.py` | 保持 `locked` | **不直接改锁区**：网络闸门在调度/调用入口（`virtual_clock/sandbox.py`、`delta_monitor/events.py`、`mcp_server` 仿真模式）与运行时守护层统一阻断，保持 L0 采集器零改动 |
| **新增：`LogicClaim` / `ClaimEventImpact`** | `contracts/logic_claims_tables.sql`, `contracts/logic_vcs_vocab.json`, `modules/logic_vcs/{claims,tick}.py` | 新建 L2 实体 | **Slice 3**：实现未来预期 CRUD、新消息冲击关联、确定性 `clock_tick` 体检与校准度导出 |
| **L2 MCP 控制面** | `modules/mcp_server/clock_tools.py`, `modules/mcp_server/tools.py`（薄注册）, `modules/mcp_server/server.py` | 暴露只读体检与仿真工具 | **Slice 4**：新增 `get_logic_health_tick`、`list_open_claims`、`resolve_or_update_claim`（两段式确认或挂靠提案）、`run_virtual_clock_simulation`（沙箱只读/隔离演练） |
| **门禁脚本** | `scripts/verify.py` | 静态架构守卫 | **Slice 5**：校验 `modules/virtual_clock/` 零 LLM、零读 `04_owner_notes/`；校验 `logic_vcs` 与 `virtual_clock` 非测试代码禁用裸 `datetime.now()`/`date.today()`；校验词表 SSOT 同步 |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：虚拟时钟内核、公网硬闸门、沙箱隔离与 PoT 只读视图（`modules/virtual_clock/`）
- **本步只做什么**：
  - 新增契约 `contracts/virtual_clock.schema.json`；
  - 新建 `modules/virtual_clock/`：`clock.py`（`ClockProtocol` + `ResearchClock`）、`network_gate.py`、`sandbox.py`（`VirtualSession` 沙箱创建与 `advance_to` 步进）、`pit_reader.py`（严格 `filing_date <= as_of` 财报/内部人查询、日线 `date <= as_of` 股价查询、`published_at <= as_of` 事件查询）；
  - 补齐离线单测（覆盖：`LIVE` vs `VIRTUAL_PAST` vs `VIRTUAL_FUTURE`、公网拦截异常、生产目录写越界拦截、`period_end_date <= as_of < filing_date` 未来财报严格不可见、缺失 `filing_date` 处理）。
- **允许触碰路径**：`contracts/virtual_clock.schema.json`、`contracts/README.md`、`modules/virtual_clock/`。
- **反偷懒红线**：
  - 严禁在 `pit_reader.py` 用 `period_end_date` 代替 `filing_date` 做可见性过滤；
  - 严禁在 `VIRTUAL` 模式下静默放行网络请求或写入生产 `data/` 目录（必须显式抛异常）；
  - `modules/virtual_clock/` 严禁导入任何 L1/L2 模块或引用 `04_owner_notes`。
- **验收标准**：离线单测 100% 通过 + `python3 scripts/verify.py --allow-locked-rfc RFC-002` 通过 + 独立 Reviewer 审查通过。

### Slice 2：全链路时钟接入（`logic_vcs` + `briefing_engine/confidence` + `delta_monitor` 回放适配）
- **本步只做什么**：
  - 将 `RFC-001` 的 `modules/logic_vcs/` 接入 `modules.virtual_clock.ResearchClock` 与 `pit_reader.py`；
  - 为 `modules/briefing_engine/confidence.py` 与 `modules/delta_monitor/{detector,events,tracker}.py` 的关键入口注入可选参数 `clock: ClockProtocol | None = None`（不传时 100% 保持原 `LIVE` 行为，零回归）；
  - 在虚拟沙箱中跑通两类端到端确定性演练：
    1. **回拨过去演练**：拨回过去某日，验证 `confidence.py` 与 `logic_vcs` 只看到当日已披露信息；
    2. **前拨未来演练**：向沙箱注入 `synthetic_sim` 事件并步进日期，验证无网络调用、零生产污染。
- **允许触碰路径**：`modules/logic_vcs/`、`modules/briefing_engine/confidence.py`、`modules/delta_monitor/{detector,events,tracker}.py` 及对应 `tests/`。
- **反偷懒红线**：
  - 禁止破坏既有调用方签名（`clock` 一律可选、默认 `LiveClock`）；
  - 禁止在 `delta_monitor` 引入任何 `04_owner_notes` 或 `logic_vcs` 读取。
- **验收标准**：全量既有单测零回归 + 新增“回拨过去防未来函数”和“前拨未来沙箱隔离”集成单测通过。

### Slice 3：未来不确定性模型（`logic_claims` + `claim_event_impacts`）与确定性 `clock_tick` 体检引擎
- **本步只做什么**：
  - 新增 `contracts/logic_claims_tables.sql`，并在 `contracts/logic_vcs_vocab.json` 扩展预期与冲击受控词表；
  - 新建 `modules/logic_vcs/claims.py`：支持在逻辑提案/提交时附带创建/修正/终结 `logic_claims`（自动维护 `claim_group_id` 与 `supersedes_claim_id` 演变链）、记录 `claim_event_impacts`（绑定 `resulting_commit_id`）；
  - 新建 `modules/logic_vcs/tick.py`：给定任意 `ResearchClock`，0 LLM 确定性输出全池逻辑与预期健康度报告（`fresh` / `due_for_review` / `stale` / `horizon_expired` / `upstream_drifted`），并提供面向 `RFC-003` 前端定制图表的统一 JSON 投影接口 `build_bitemporal_horizon_view(clock, ...)`；
  - 扩展 `export-backtest` 输出 `claims_calibration.csv / .jsonl`（含 `prob_estimate`、`horizon_end_date`、`horizon_precision`、`status`、`days_to_resolution`、`impact_count`）。
- **允许触碰路径**：`contracts/logic_claims_tables.sql`、`contracts/logic_vcs_vocab.json`、`modules/logic_vcs/`。
- **反偷懒红线**：
  - 必须一次落齐 `short_label`、`horizon_precision`、`milestones_json` 与 `impact_weight` 等图表渲染语义字段，禁止留给 `RFC-003` 做二次表结构迁移；
  - `build_bitemporal_horizon_view` 只输出结构化 JSON 数据，严禁在 `modules/logic_vcs/` 中拼接 HTML/SVG/CSS；
  - 已终结预期禁止被静默改写历史概率或初始日期；
  - `tick.py` 必须纯确定性（0 LLM），且能同时在 `LIVE` 与 `VIRTUAL_FUTURE` 沙箱下给出精确一致的结果。
- **验收标准**：离线单测覆盖：新建预期 → 实时新消息冲击 → Owner 修正逻辑生成新预期且旧预期变 `superseded` → 前拨虚拟时钟触发 `due_for_review` 与 `horizon_expired` → 终结为 `confirmed`/`falsified` 并导出校准表。

### Slice 4：MCP 实时体检与虚拟仿真工具（独立 `clock_tools.py`）+ CLI 演练工具
- **本步只做什么**：
  - 新建 `modules/mcp_server/clock_tools.py`（不往 `tools.py` 堆实现），暴露英文控制面工具：
    1. `get_logic_health_tick`（支持默认 `LIVE` 今天，也支持传 `simulate_as_of=YYYY-MM-DD` 做只读“如果时间走到未来某天，哪些逻辑/预期会过期或需复审”的纯推演！）；
    2. `list_logic_claims`（按 `scope`/`target_id`/`status` 查活预期与演变链，只读）；
    3. `link_event_to_claims`（将新消息与受影响的 `open` 预期建立冲击记录，辅助 Owner 决定是否提出逻辑修正）；
    4. `propose_owner_note_update` 扩展可选 `claims_ops`（新增/修正/终结预期，依然严格走 `propose → Owner 确认 → commit` 两段式提交！）。
  - 提供 CLI 沙箱仿真入口：`python3 -m modules.virtual_clock simulate --as-of YYYY-MM-DD --tickers ...`（一键拉起隔离沙箱执行回拨或前拨演练，测试完自动输出报告并可一键清理）。
- **允许触碰路径**：`modules/mcp_server/clock_tools.py`、`modules/mcp_server/tools.py`（薄注册）、`modules/mcp_server/owner_notes.py`（薄透传）、`modules/mcp_server/server.py`、`modules/virtual_clock/__main__.py`、`modules/mcp_server/tests/`。
- **反偷懒红线**：
  - 任何修改 `logic_claims` 正式状态的 MCP 动作必须走 Owner 显式确认（绝不绕过两段式纪律）；
  - MCP 在线服务中的 `simulate_as_of` 只能是**纯只读推演或隔离沙箱运行**，严禁改变全局进程的 `LIVE` 时钟状态！
- **验收标准**：MCP 协议级单测全通过 + CLI 实测回拨与前拨演练确认生产 `data/` 零字节改动。

### Slice 5（固定收尾）：门禁升级、删旧、文档同步与里程碑归档
- **本步只做什么**：
  - 升级 `scripts/verify.py`：
    1. 将 `modules/virtual_clock/` 纳入 L0 纯确定性门禁（严禁 LLM 与 `04_owner_notes`）；
    2. 新增静态扫描：禁止 `modules/logic_vcs/` 与 `modules/virtual_clock/pit_reader.py` 业务代码裸调 `datetime.now()` / `date.today()`（统一走 `clock` 注入）；
    3. 同步校验 `contracts/logic_vcs_vocab.json` 与 `contracts/logic_claims_tables.sql` 一致性。
  - 更新 `ARCHITECTURE.md`（新增 `virtual_clock` 模块条目与 Impact Map）、`SPEC.md`、`docs/BOARD.md`，独立归档 `docs/adr/ADR-026-virtual-clock-and-uncertainty.md` 并更新 `DECISIONS.md` 索引；
  - 将 `contracts/` 恢复 `locked`，合并 `main`，重启 `harness-mcp` 并验真黄金样本 `V` / `MU` / `ORCL` 零回归，打里程碑 Tag `v2.2.0`。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **进程全局时钟风险防护**：设计上采用**显式依赖注入（Explicit `clock` parameter）而非全局变量修改（No Global Monkey-Patching）**，从根源杜绝异步并发或 MCP 请求间时钟串味，也不会误伤 OAuth/HTTP 超时。
- **沙箱磁盘占用控制**：`runs/_sim_sandboxes/` 提供 `--cleanup` 自动回收与保留最近 N 次机制，避免低内存小硬盘 VPS 磁盘膨胀。
- **宿主机资源评估**：纯 Python 标准库 + SQLite，无新常驻服务、无第三方依赖，内存增量极低（满足 `AGENTS.local.md` 与 `MemoryMax=512M` 约束）。
- **一键回滚**：新增表与模块完全向后兼容，回退只需切回 `v2.1.0` Tag 并重启 `harness-mcp`，既有逻辑提交链与业务数据零破坏。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按既定切片顺序开工` / `[ ] 需修订`（2026-12-21 Owner 回复 "没问题。" 批准冻结 `RFC-002`）
- **锁区解锁授权**：`[x] 同意仅临时解锁 contracts/（新增 virtual_clock.schema.json、logic_claims_tables.sql 并扩展 logic_vcs_vocab.json），完成后重锁`
- **执行顺序偏好**：`[x] 先做 RFC-001 再做 RFC-002（已完成 RFC-001 v2.1.0 与前置拆包 RFC-005 v2.1.1）` / `[ ] 先做 RFC-002 Slice 1 时钟底座再做 RFC-001`
- **补充意见**：
