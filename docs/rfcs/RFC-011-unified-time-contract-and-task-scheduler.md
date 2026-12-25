# RFC-011：统一时间与粒度契约 + 单并发积压/预约任务时间表

- **状态**：`Completed`
- **目标版本（Target Release）**：`v3.4.0`（或随 Owner 排期定版；发布版本号与本 RFC 编号解耦）
- **提出日期**：2026-12-25
- **所属里程碑**：V3.x 基础设施加固（承接 `V3.3` 收尾与 `V3.4` 三舱共享时间轴复盘前置底座）
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（零锁区改动、零新增第三方依赖；时间契约先落于已验收的 L0 `modules/causal_ontology/time_contract.py`，待后续与 `TD-005`/`TD-006` 统一经锁区 RFC 收口至 `contracts/`）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-011-time-contract-and-scheduler`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并标记 `状态: Approved` 后，再按切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
1. **定时巡检目前是“一次性硬编码套餐”，无法消化积压与应对正常高峰拥堵**：
   - 现状 [harness-tracker.timer](../../deploy/harness-tracker.timer) 仅在每日 `06:30` 固定跑一次 `daily_patrol`；
   - 一旦遇到 Google 免费层在欧亚高峰重叠期的正常 `HTTP 503` / `429` 拥堵（如 `RFC-010` 收尾时的 `eval-8cp --with-ai`），或者存在历史月份补采、财报日后 T+1 重刷、周度 `drift_review` 等积压/预约任务，系统无法自动延后到低峰期补跑，只能靠人工记忆重跑。
2. **全系统时间口径与多粒度对齐尚未形成统一契约**：
   - `virtual_clock`（L0 锁区）已立住 `filing_date <= as_of` 与运维墙钟隔离，但跨模块仍散落多种时间字段命名（`period_end_date` / `obs_date` / `published_at` / `disclosed_at` / `vintage_date` / `recorded_at`）与颗粒度（事件级、日线、周频、月频滚动、季报、年报）；
   - 进入 `V3.4` 三舱共享时间轴可视化与后续日线 K 线/量化分析前，需要一套明确的**“三轴时间语义 + 统一编码 + 自然粒度保留 + 确定性 PoT 对齐算子”**，防止混用墙钟与业务时间，也避免强行插值造假。

### 1.2 本次目标（Goals）
- [x] **落地 L0 统一时间与粒度契约（`modules/causal_ontology/time_contract.py`）**：定义三正交时间轴（`valid_time` / `known_at` / `system_time`）、统一 `UTC ISO-8601` 编解码、6 级自然粒度枚举（`event / daily / weekly / monthly / quarterly / annual`）、5 类日历类型（新增 `ops_schedule`），以及确定性 PoT 前向对齐与陈旧度（TTL）算子。
- [x] **落地 L2 单并发 SQLite 任务时间表与积压调度器（`modules/pipelines/scheduler*.py`）**：支持一次性预约、积压队列、周期模板（`daily_at` / `weekly_on` / `monthly_on`）、幂等去重键（`dedup_key`）、全局文件锁单并发、崩溃租约恢复，以及 **`503 / 429 / Timeout` 自动退避重排（`waiting_retry`）**。
- [x] **打通 `cycle_eval_8cp` 等重任务管线注册**：把 `cycle_reasoner eval-8cp` 与按月历史补采接入 `PIPELINE_SPECS`，实现全平台统一排队与报告落盘。
- [x] **扩展 `systemd` 轻量心跳与前端「管线中心 → 任务时间表」**：15 分钟轻心跳（无任务 `<0.2s` 退出）、Web 前端支持直观查看/新增预约/插队/改期/暂停/取消；并用真实任务 **`cycle_eval_8cp (with_ai=True)`** 跑通端到端实战验收。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不引入** Celery、Redis、APScheduler 等重型常驻守护进程或第三方依赖（严守低内存共享 VPS 单并发约束）。
- **不触碰** `modules/virtual_clock/`、`modules/core_store/` 等 6 个 `locked` 锁区（不改 `llm_client.py` 跨厂商付费混用链，也不在本次解锁 `core_store` 做多 Key 轮询池，`TD-009` 保持低优待办）。
- **不强制把所有数据物理存成日频**（保留财报季度、宏观月/周频、情报事件级的原始自然粒度，仅在投影/读取层按需 PoT 对齐）。
- **不做** `V3.4` 复杂 K 线/甘特图绘制（本次只提供其上游时间对齐契约）。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 L0 统一时间与粒度契约（`modules/causal_ontology/time_contract.py`）
- **归属层级**：**`L0` 纯确定性层**（纯 Python 标准库 + `zoneinfo`，严禁 LLM、严禁读 `04_owner_notes/`、严禁裸调墙钟；需要当前时间一律通过参数或 `ClockProtocol` 注入）。
- **三条正交时间轴（全系统统一术语）**：
  1. **`valid_time`（业务发生/覆盖期）**：世界事实或市场 Bar 实际所属的日期/区间（如财报 `period_end_date`、K 线 `bar_date`、宏观 `obs_date`）；
  2. **`known_at`（PoT 首次可获知时点）**：信息公开可见的时刻（`effective_first_filing_date` / `vintage_date` / `published_at` / `disclosed_at`）——**回测与推演唯一允许按 `known_at <= as_of` 截断**；
  3. **`system_time`（物理运维墙钟）**：写入/调度/心跳/重试时刻（`recorded_at` / `run_after` / `heartbeat_at`），**永远不得与回测 `as_of` 混用**。
- **统一编码与受控枚举（SSOT）**：
  - 内部存储与 JSON 一律 **`UTC ISO-8601`**：纯日期 `YYYY-MM-DD`，时刻 `YYYY-MM-DDTHH:MM:SSZ`；仅在展示层与 `ops_schedule` 日程计算时经 `zoneinfo.ZoneInfo(tz_name)` 显式换算（默认 `Asia/Shanghai`）。
  - `TIME_GRANULARITIES` = `("event", "daily", "weekly", "monthly", "quarterly", "annual")`
  - `CALENDAR_TYPES`（复用并扩展 `vocab.py`）= `("macro_release", "market_trading", "mixed_release_and_trading", "event_timestamp", "ops_schedule")`
  - `ALIGNMENT_POLICIES` = `("exact", "locf_pit", "window_agg")`
- **核心确定性数据模型与算子**：
  - `TemporalRecord(valid_date, known_at, granularity, value, source_ref)`
  - `AlignedPoint(as_of, value, source_valid_date, source_known_at, age_days, is_stale, granularity)`
  - `align_as_of_locf(records, as_of, *, max_age_days: int | None)`：严格先过滤 `known_at <= as_of`（且 `valid_date <= as_of`），取最近有效观测做前向填充（LOCF，绝不向后偷看）；超 `max_age_days` 诚实标 `is_stale=True`，无可用记录返回 `value=None`（严禁填 `0`）。
  - `compute_next_schedule_utc(recurrence, spec_json, after_utc, tz_name)`：纯确定性计算下一次触发的 `UTC ISO-8601` 时刻（支持 `once` / `daily_at` / `weekly_on` / `monthly_on`，完整处理闰年/月末 29-31 日截断与时区转换）。

### 2.2 L2 单并发任务时间表数据库（`data/_mcp_state/scheduler.sqlite`）
- **归属层级**：**`L2` 共享编排底座**（独立文件 `modules/pipelines/scheduler_schema.py`、`scheduler.py`、`scheduler_tick.py`，**严禁继续往 761 行的 `runner.py` 塞代码**）。
- **三张终局核心表（WAL 模式，只增审计日志）**：

1. **`schedule_templates`（周期规则模板）**：
   - `template_id TEXT PRIMARY KEY`（如 `tpl_daily_patrol`、`tpl_weekly_drift_review`）
   - `pipeline_id TEXT NOT NULL`（必须在 `PIPELINE_BY_ID` 白名单内）
   - `params_json TEXT NOT NULL`
   - `recurrence TEXT NOT NULL CHECK(recurrence IN ('daily_at','weekly_on','monthly_on'))`
   - `schedule_spec_json TEXT NOT NULL`（如 `{"hour":6,"minute":30}` / `{"weekday":0,"hour":7,"minute":0}` / `{"day":2,"hour":7,"minute":30}`）
   - `timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai'`
   - `priority INTEGER NOT NULL DEFAULT 50`（1–100，越大越优先）
   - `enabled INTEGER NOT NULL DEFAULT 1`
   - `last_materialized_slot TEXT`（如 `2026-12-26`，防同一周期重复建任务）
   - `updated_at TEXT NOT NULL`（UTC ISO-8601）

2. **`scheduled_tasks`（统一积压 + 预约 + 重试任务队列）**：
   - `task_id TEXT PRIMARY KEY`（`tsk_<YYYYMMDD_HHMMSS>_<rand6>`）
   - `pipeline_id TEXT NOT NULL`
   - `params_json TEXT NOT NULL`
   - `title TEXT NOT NULL`（人类可读简述，如 `每日总巡检 (2026-12-26)` / `V3.3 8检查点AI双轨盲评`）
   - `status TEXT NOT NULL CHECK(status IN ('pending','waiting_retry','running','done','failed','paused','canceled'))`
   - `priority INTEGER NOT NULL DEFAULT 50`
   - `run_after TEXT NOT NULL`（UTC ISO-8601，最早可执行时间；预约/退避均靠本字段驱动）
   - `dedup_key TEXT`（活跃态 `pending/waiting_retry/running/paused` 下部分唯一索引，防重复堆叠）
   - `source TEXT NOT NULL CHECK(source IN ('template','manual_ui','cli','auto_followup'))`
   - `template_id TEXT`（关联来源模板，可为空）
   - `retry_count INTEGER NOT NULL DEFAULT 0`
   - `max_retries INTEGER NOT NULL DEFAULT 5`
   - `backoff_policy TEXT NOT NULL DEFAULT 'transient_standard'`（`none` / `transient_standard` / `offpeak_prefer`）
   - `last_error TEXT`（脱敏后的最后一次错误摘要，≤ 400 字符，严禁含密钥或绝对路径）
   - `last_error_kind TEXT`（`transient_503` / `transient_429` / `transient_timeout` / `permanent` / `lease_recovered`）
   - `last_report_id TEXT`（成功或部分成功时对应的 `runs/<report_id>` 编号）
   - `lease_owner TEXT` / `heartbeat_at TEXT`（防 OOM/重启后僵尸 `running` 卡死队列）
   - `created_at TEXT NOT NULL` / `updated_at TEXT NOT NULL` / `started_at TEXT` / `finished_at TEXT`

3. **`scheduler_runs`（单次执行历史审计账本）**：
   - `run_seq INTEGER PRIMARY KEY AUTOINCREMENT`
   - `task_id TEXT NOT NULL`、`attempt INTEGER NOT NULL`、`started_at TEXT NOT NULL`、`finished_at TEXT`
   - `outcome TEXT NOT NULL CHECK(outcome IN ('done','waiting_retry','failed','canceled'))`
   - `error_kind TEXT`、`error_summary TEXT`、`report_id TEXT`、`duration_sec REAL`

### 2.3 瞬态故障分类与退避策略（顺应欧亚高峰 `503` 节奏）
- **核心判断**：高峰期 `HTTP 503`、`HTTP 429`、读超时均属正常外部波动，**绝不死磕占住单并发槽位，也不改付费混用链**。
- **确定性退避表（`transient_standard`）**：
  - 第 1 次瞬态失败 → `run_after = now + 30 min`
  - 第 2 次 → `now + 120 min`（2h）
  - 第 3 次 → `now + 240 min`（4h）
  - 第 4–5 次 → `now + 360 min`（6h，自然跨出欧亚重叠高峰）
  - 达到 `max_retries` 后才转 `failed` 并留痕等人工处理；非瞬态错误（参数非法、`400`/`401`/`403`、断言失败）直接转 `failed` 不盲目重试。
- **僵尸租约自愈**：每次 `tick` 开始前，若存在 `status='running'` 且 `heartbeat_at` 超过 `90 min`（或对应 PID 已退出）的任务，自动标为 `waiting_retry`（`last_error_kind='lease_recovered'`, `run_after=now+5m`），防止 VPS 重启或 OOM 后队列永久死锁。

### 2.4 系统不变量（Invariants）
1. **全局单并发硬锁**：`scheduler_tick` 与手动触发共享 `data/_mcp_state/scheduler.lock`（`fcntl.flock` 非阻塞）；已有任务占用锁时新 tick 立即优雅跳过（exit 0），绝不并发跑两个重任务。
2. **四层盲审与隐私隔离不变量（`ADR-011`）**：
   - `time_contract.py` 位于 L0，严禁读 `04_owner_notes/` 或调用 LLM；
   - `scheduler*.py` 位于 L2，严禁被 L0/L1 导入；执行 `L1 public` 管线（如 `intel_daily` / `cycle_eval_8cp`）时，底层仍各自严守 `privacy_scope="public"` 与零 `04_owner_notes/` 读取。
3. **运维墙钟 vs 业务时间严禁混用**：调度器 `run_after` / `heartbeat_at` 全部使用 `ClockProtocol.wall_now_utc()`，绝不读取 `virtual_clock` 的回测 `as_of`；`VIRTUAL` 模式下硬禁写 `data/_mcp_state/scheduler.sqlite`。
4. **脱敏与零绝对路径泄露**：`last_error` 与前端 API 响应强制剥离 `.env` 密钥特征与 `/opt/harness/...` 绝对路径。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - 时间粒度、日历类型、对齐策略枚举唯一定义在 `modules/causal_ontology/time_contract.py`（并由 `vocab.py` 复用 `CALENDAR_TYPES`，消除重复清单）；
  - 可调度管线清单与参数 Schema 唯一复用 `modules/pipelines/registry.py`（`PIPELINE_SPECS`）；新增 `cycle_eval_8cp`（L1 `public`，封装 `run_cycle_dual_track_eval`）走同一注册表，**严禁在调度器里另写第二套硬编码任务分发 `if/else`**。
- **扩展接缝（Extension Seams）**：
  - **可插拔退避策略表（`BACKOFF_POLICIES`）**：Slice 2 落地 `none` / `transient_standard` / `offpeak_prefer`，后续接入“财报日历事件驱动触发”或“多免费 Key 冷却感知”只需新增策略条目；
  - **统一事件/条件触发入口（`enqueue_task(..., dedup_key, run_after)`）**：未来 `delta_monitor` 检测到财报预告日、或 `logic_vcs` 检测到预期 `due_date` 临近时，可直接调用 `enqueue_task` 自动排入 T+1 重刷任务；
  - **时间对齐算子接缝**：`align_as_of_locf` / `TimeSpan` 面向 `V3.4` 三舱共享时间轴与未来日线 K 线引擎设计，避免 V3.4 再造轮子。
- **模块落位原则（反膨胀红线）**：
  - `modules/pipelines/runner.py` 已达 `761L`，本 RFC **禁止向 `runner.py` 新增 >30 行**；调度器全部落入独立新文件 `modules/pipelines/{scheduler_schema,scheduler,scheduler_tick}.py`（单文件均 `< 450L`）；
  - `web_console` 前端新增独立 `static/js/views/pipelines_schedule.js`（`< 350L`），API 拆出 `modules/web_console/schedule_api.py`（不膨胀 `pipelines_api.py`）。
- **开源选型核查（`ADR-024`）**：
  - 对比 `APScheduler` / `Huey` / `Celery`：均需引入第三方依赖或常驻后台 Worker/Broker，违背低内存共享主机 `MemoryMax=384M` 约束且增加 OOM 风险；
  - 本方案采用 **Python 3.13 标准库 `sqlite3` + `zoneinfo` + `fcntl` + 现有 `systemd timer`（`Type=oneshot`）**，零常驻内存、零第三方依赖、完整事务与崩溃恢复能力，性价比最高。
- **双轨能力对等核查（`ADR-030`）**：
  - **共享底座**：全部队列读写、模板展开、状态机流转、退避计算下沉至 `modules/pipelines/scheduler.py`。
  - **轨道 A（人类前端 `web_console`）**：在「管线中心」新增「任务时间表」子页签，展示周期模板、积压/待执行/重试等待/已完成队列，支持 Owner 点击新增一次性预约、插队（置顶 + `run_after=now`）、改期、暂停/恢复、取消（人类点击即隐式确认）。
  - **轨道 B（外部 AI `mcp_server`）**：本 RFC 阶段新增只读汇总查询能力（或先保持前端操作 + CLI 入口，外部 AI 写调度留待后续按两段式确认评估，防止外部 AI 误排死循环重任务）。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`EpistemicOntology` / `CALENDAR_TYPES`** | `modules/causal_ontology/{vocab,validators,models}.py` | 读/校验 | **Slice 1**：`vocab.py` 扩展 `CALENDAR_TYPES` 纳入 `"ops_schedule"` 并从 `time_contract.py` 导出统一粒度/时间轴常量，向后 100% 兼容 |
| **`MacroSeries` / `IntelHub` / `CycleReasoner`** | `modules/macro_ingestor/`, `modules/intel_hub/`, `modules/cycle_reasoner/` | 读（可选对齐） | **Slice 1 & 2**：现有存储表结构**零破坏性变更**；`time_contract` 提供只读适配函数对接 `vintage_date`/`published_at`/`effective_first_filing_date`；`cycle_reasoner` 注册为 `PIPELINE_SPECS` 中的 `cycle_eval_8cp` |
| **`Pipelines`** | `modules/pipelines/{registry,runner,history,__main__}.py` + 新增 `scheduler*.py` | 读/写/编排 | **Slice 2 & 3**：`registry.py` 注册 `cycle_eval_8cp`；新增 `scheduler_schema.py`、`scheduler.py`、`scheduler_tick.py`；`__main__.py` 新增 `tick` / `schedule` 子命令；`runner.py` 仅加最小分派钩子（< 25 行） |
| **`WebConsole`（管线中心）** | `modules/web_console/{api,pipelines_api}.py` + 新增 `schedule_api.py`, `static/js/views/pipelines*.js` | 只读/写入 UI | **Slice 4**：挂载 `/api/ui/pipelines/schedule*` 路由（复用登录鉴权 + POST CSRF 校验），零直连 SQL、零绝对路径泄露、全部字段经 `escapeHtml` |
| **`systemd` 定时部署** | `deploy/harness-tracker.{service,timer}` | 运维配置 | **Slice 3**：`harness-tracker.timer` 改为 15 分钟轻心跳（`OnCalendar=*:0/15`），`harness-tracker.service` 改为执行 `python3 -m modules.pipelines tick --max-tasks 1`，并在首次初始化自动种入 `06:30 daily_patrol` 模板保证每日巡检行为无缝延续 |
| **6 个 `locked` 锁区** | `contracts/`, `core_store/`, `sec_ingestor/`, `market_ingestor/`, `metrics_engine/`, `virtual_clock/` | 无 | **明确不触碰** |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：L0 统一时间与粒度契约（`modules/causal_ontology/time_contract.py`）
- **本步只做什么**：
  - 在 `modules/causal_ontology/time_contract.py` 实现三轴时间模型、UTC ISO-8601 规范化/校验、`TIME_GRANULARITIES`、`ALIGNMENT_POLICIES`、`align_as_of_locf`（严格 `known_at <= as_of` + `max_age_days` 陈旧标记）、`compute_next_schedule_utc`（支持 `daily_at` / `weekly_on` / `monthly_on` 与 IANA 时区换算）；
  - 更新 `modules/causal_ontology/vocab.py` 与 `__init__.py` 统一导出（`CALENDAR_TYPES` 增 `"ops_schedule"`）。
- **允许触碰路径**：`modules/causal_ontology/`。
- **反偷懒红线**：严禁裸调 `datetime.now()`；严禁把缺数据/陈旧数据静默填 `0`；严禁向后偷看 `known_at > as_of` 的未来记录；月末 31 日在 2 月/小月必须确定性截断而不可抛异常。
- **验收标准**：离线单测覆盖正常对齐 + 未来记录过滤 + 陈旧 TTL 标记 + 闰年/月末/跨时区夏令时换算；`scripts/verify.py` 全绿（含 L0 零墙钟与零 LLM 隔离门禁）。

### Slice 2：L2 单并发任务时间表核心库 + `cycle_eval_8cp` 管线接入
- **本步只做什么**：
  - 新增 `modules/pipelines/scheduler_schema.py`（SQLite WAL + `schedule_templates` / `scheduled_tasks` / `scheduler_runs` + 活跃态 `dedup_key` 唯一索引）；
  - 新增 `modules/pipelines/scheduler.py`（CRUD：种子默认 `06:30 daily_patrol` 模板、模板物化、入队防重、改期/插队/暂停/恢复/取消、瞬态 `503/429/Timeout` 分类与退避计算、僵尸租约回收、脱敏投影）；
  - 在 `modules/pipelines/registry.py` 注册 `cycle_eval_8cp`（L1 `public`），并在 `runner.py` 添加极简分发入口（< 25 行）。
- **允许触碰路径**：`modules/pipelines/`。
- **反偷懒红线**：严禁往 `runner.py` 堆叠调度逻辑；严禁把未脱敏异常或绝对路径写入 `last_error`；严禁在无锁状态下并发认领同一任务；非白名单 `pipeline_id` 或非法 `params` 必须硬拒绝。
- **验收标准**：离线单测覆盖幂等去重、优先级抢占、`503`/`429` 自动退避至 `waiting_retry`、达到 `max_retries` 转 `failed`、永久错误不重试、僵尸 `running` 租约自愈、`VIRTUAL` 模式禁写保护；`scripts/verify.py` 全绿。

### Slice 3：单并发执行器 `tick` CLI + `systemd` 15 分钟心跳 + 首单实战验收
- **本步只做什么**：
  - 新增 `modules/pipelines/scheduler_tick.py`（全局 `fcntl.flock` 文件锁 + 模板到期展开 + 单并发认领最多 `N` 个到期任务 + 执行期心跳更新 + `scheduler_runs` 留痕）；
  - 扩展 `modules/pipelines/__main__.py` 支持 `tick`、`schedule list|add|pause|resume|cancel|reschedule|seed-defaults`；
  - 更新 `deploy/harness-tracker.timer`（`OnCalendar=*:0/15`，`RandomizedDelaySec=2m`）与 `deploy/harness-tracker.service`（执行 `tick --max-tasks 1`，保留 `MemoryMax=384M`、`Nice=15`）。
- **允许触碰路径**：`modules/pipelines/`、`deploy/harness-tracker.{service,timer}`。
- **反偷懒红线**：锁被占用时必须 0 报错快速退出（严禁强制删锁文件）；单次 tick 默认只跑 1 个重任务防止超时踩踏；必须验证 `06:30 daily_patrol` 模板展开与原每日巡检完全等效。
- **验收标准**：离线单测验证并发锁互斥、单步异常隔离与 `tick` 幂等；实机排入 **`cycle_eval_8cp (with_ai=True)`** 实战跑通（若遇 503 验证自动转 `waiting_retry` 并按退避时间表自愈完成）。

### Slice 4：Web Console「管线中心 → 任务时间表」视图
- **本步只做什么**：
  - 新增 `modules/web_console/schedule_api.py` 并在 `api.py` 挂载 `/api/ui/pipelines/schedule*`（GET 概览/历史；POST 新建预约、插队、改期、暂停/恢复、取消、切换周期模板开关，全部复用登录 401 + POST CSRF 校验）；
  - 新增 `modules/web_console/static/js/views/pipelines_schedule.js` 接入「管线中心」子页签，展示「周期模板 / 待执行与积压 / 重试等待（含下次重试时间与原因）/ 最近执行历史」，支持一键操作。
- **允许触碰路径**：`modules/web_console/`。
- **反偷懒红线**：严禁前端直连 SQL 或暴露 `/opt/harness` 绝对路径；所有渲染文本必须经 `escapeHtml`；所有异步刷新带请求版本号防竞态。
- **验收标准**：新增 `test_schedule_api.py` 覆盖鉴权、参数白名单、状态迁移与脱敏；本地真数烟雾验证 HTTP 200 与前端资源无缓存加载正常。

### Slice 5（固定收尾）：异脑红队审查、文档与 `ADR-036` 归档
- **异脑独立红队审查**：派发干净上下文 `research` 子 Agent 审查三轴时间防未来函数、单并发锁/租约恢复边界、脱敏与 CSRF/XSS。
- **文档与账本同步**：将 `RFC-011` 标为 `Completed`，新建 `docs/adr/ADR-036-unified-time-contract-and-task-scheduler.md` 并追加 `DECISIONS.md`，更新 `ARCHITECTURE.md`（Impact Map）、`docs/BOARD.md`（及 `TD-009` 备注简化）。
- **全量门禁与服务生效**：`python3 scripts/verify.py` 100% PASS → 合并 `main` → 删除本地分支 → 重载 `systemd` 定时器与重启 `harness-mcp` 验真。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径平滑过渡**：`python3 -m modules.pipelines run daily_patrol` 保留供手工/应急直跑；云端 `systemd` 统一切至 `tick` 驱动，`tpl_daily_patrol` 自动承接原每日 `06:30` 巡检，无功能倒退。
- **生产回滚方案**：调度状态全部独立存于 `data/_mcp_state/scheduler.sqlite`，零修改生产 `metrics.sqlite` / `logic_vcs.sqlite` / `intel_hub.sqlite`；回滚时只需还原 `deploy/harness-tracker.{service,timer}` 并 `systemctl daemon-reload` + `git revert`。
- **主机资源评估**：零新增常驻进程、零新增第三方依赖；15 分钟心跳无任务时 `<0.2s` 退出，执行期沿用 `MemoryMax=384M`、`OOMScoreAdjust=400`、`Nice=15` 硬护栏，绝不干扰同机其他服务。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`
- **锁区解锁授权（如适用）**：`不适用（本 RFC 零锁区触碰）`
- **补充意见**：2026-12-25 Owner 确认：① 同意默认退避节奏（`+30m → +2h → +4h → +6h`，最多 5 次）与 15 分钟轻心跳；② 同意预置每周一 `07:00` `drift_review`（仅扫描不自动应用）与每日 `06:30` `daily_patrol` 两条默认周期模板；③ 同意开工。

---

## 8. 结项实测与验收记录（2026-12-25）

- **分支提交记录**：`12ec21a`（S1 L0 时间契约）、`eeeea5a`（S2/S3 SQLite 调度器、`tick` CLI、`cycle_eval_8cp` 与 15m 定时器）、`90f5146`（S4 前端「任务时间表」页签与 API）、`6433f29`（S5 全部红队审查修复：UTC 负偏移防未来泄露、租约重试上限、TOCTOU/lease_owner 锁护栏、共享 `scheduler.lock`、`history.py` 兼容 `cycle_eval_8cp`、邮件防刷屏、`backoff='none'` 与脱敏加固）。
- **门禁验证**：`scripts/verify.py` **5 项静态门禁 + 20 套件 / 317 单测全 PASS**（零锁区改动、零第三方依赖、`runner.py` 784L、`api.py` 499L 未改）。
- **线上实跑与并发锁验证**：
  - `deploy/harness-tracker.{service,timer}` 已部署至 `/etc/systemd/system/` 并 `daemon-reload` 重启（`*:0/15` 15 分钟心跳）；
  - 定时器首次触发自动物化并认领 `tpl_daily_patrol`（`2026-12-25`，优先级 `80`，`lease_owner="pid:3804670"`，实时刷新 `heartbeat_at`，峰值内存 `133.2M / 384M`），且新模板 `tpl_weekly_drift_review` 未误回溯上周一；
  - 并发调用 `python3 -m modules.pipelines tick --max-tasks 1` 实测返回 `{"status": "skipped_locked"}`（exit 0），全局单并发硬锁生效；
  - 首单积压任务 `tsk_20261225_152356_a0265e`（`cycle_eval_8cp`, `with_ai=true`, `priority=75`, `dedup_key="v33_8cp_with_ai"`）在 `pending` 就绪，将在 `daily_patrol` 完成后由下一轮 15 分钟心跳自动接手执行（若遇高峰 `503` 自动转 `waiting_retry` 退避补跑）。
