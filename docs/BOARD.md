# 2.0 动态执行看板与交接状态（BOARD.md）

> **文档定位**：本项目的“活状态机”与跨对话记忆中枢。  
> **使用规则**：任何新对话接手任务时，**Step 0 必读本文件**；每次完成一个 Slice 或关键阶段，必须更新本文件后再交付，彻底消灭跨对话失忆。

---

## 1. Current Focus（当前聚焦）

- **Active Milestone**：`M2.0 治理骨架（已完成） → M2.1/M2.2/M2.3 三份宽设计草案就绪（待 Owner 审批后派发其他 Agent 施工）`
- **Draft RFCs（三段式联动对齐，未写代码）**：
  - [RFC-001-logic-version-control.md](rfcs/RFC-001-logic-version-control.md)（`Draft` — Git-like 逻辑版本管理与 Point-in-Time 数据积累底座）
  - [RFC-002-virtual-clock-and-uncertainty.md](rfcs/RFC-002-virtual-clock-and-uncertainty.md)（`Draft` — 虚拟时钟过去/未来仿真与逻辑未来不确定性生命周期）
  - [RFC-003-modular-frontend-and-horizon-viz.md](rfcs/RFC-003-modular-frontend-and-horizon-viz.md)（`Draft` — 模块化前端重构与「双态时空逻辑图」只读可视化 MVP，回测仅留 5.0+ 钩子）
  - [RFC-004-llm-routing-free-tier-and-decisions.md](rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)（`Completed` — 已落地 Gemini Free Tier 双 Key 隐私隔离、Helium 升级、429 降级链与 Decisions API 概率门控，归档 `ADR-025`）
- **Active Branch**：`main`（业务施工 Agent 收到 Owner 冻结指令后，按对应 RFC 开 `feat/rfc-00x-...` 独立分支）
- **Last Verified Baseline**：`v1.0.2`（commit `b90d311`）

---

## 2. Active Slices（当前切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `M2.0-S1` | 搭建 2.0 文档骨架、影响面映射表与 `scripts/verify.py` 自动门禁 | `DONE` | `DECISIONS.md`, `ROADMAP.md`, `ARCHITECTURE.md`, `AGENTS.md`, `docs/`, `scripts/` | 严禁触碰任何 `locked` 模块与 `STANDARDS.md`；门禁不得靠脆弱 grep 误报注释 | `7db9437` |
| `M2.0-S2` | 落地 Git 提交规范与三道自动 Hook（`git_guard.py` / `auto_commit.py` / `.githooks/`） | `DONE` | `.githooks/`, `.gitmessage`, `scripts/`, `AGENTS.md`, `docs/BOARD.md` | 零新增依赖；严禁放行隐私路径/密钥；锁区 commit 强制绑定 `Approved` RFC | *(本提交)* |
| `RFC-001-Design` | 完成 Git-like 逻辑版本管理宽设计（含 `ClockProtocol` & `filing_date` 接缝） | `DONE` | `docs/rfcs/RFC-001-logic-version-control.md` | 只设计不写代码；终局 6 表与 SSOT 一次对齐 | *(待提交)* |
| `RFC-002-Design` | 完成虚拟时钟（回拨/前拨/沙箱）与未来不确定性（`logic_claims`）宽设计并与 `RFC-001` 联动 | `DONE` | `docs/rfcs/RFC-002-virtual-clock-and-uncertainty.md`, `docs/rfcs/RFC-001-logic-version-control.md` | 只设计不写代码；严守 L0/L1 隔离与 `LIVE/VIRTUAL` 物理隔离 | *(待提交)* |
| `RFC-003-Design` | 完成模块化前端拆解与「双态时空逻辑图」可视化 MVP 宽设计（仅留 5.0+ 回测钩子） | `DONE` | `docs/rfcs/RFC-003-modular-frontend-and-horizon-viz.md` | 只设计不写代码；严禁提前建设 5.0+ 回测引擎 | *(待提交)* |
| `RFC-004-Design` | 完成轻量 LLM 路由降本宽设计（Free Tier 双 Key 隐私隔离 + Helium + Decisions 概率门控） | `DONE` | `docs/rfcs/RFC-004-llm-routing-free-tier-and-decisions.md` | 只设计不写代码；代码级硬阻断 L2 `briefing` 流入免费层；严守 800 行防膨胀线 | `8022bb9` |
| `RFC-004-S1..S4` | 落地 `google_free` 隔离与降级链、Helium/Free 记账、Decisions 门控，实盘清空 132 条积压事件并重锁 `core_store` | `DONE` | `core_store/config.py`, `qualitative_curator/`, `briefing_engine/briefing.py`, `delta_monitor/`, `docs/`, `.env.example` | 严禁 L2 走 `google_free`；严禁 `llm_client.py` 超 800 行；144/144 单测 + 独立红队审查 + 132/132 积压实盘清空（总花费 ¥0.011） | `8022bb9` |
| `RFC-001-S1..S5` | 交由后续施工 Agent 按 Slice 1→5 落地 `modules/logic_vcs/`（待 Owner 冻结） | `TODO` | 见 `RFC-001` 各 Slice 清单 | 严禁裸调 `datetime.now()`；财报 PoT 严禁按 `period_end_date` 过滤；落齐 `display_title` 与时间轴 JSON 投影接缝 | — |
| `RFC-002-S1..S5` | 交由后续施工 Agent 按 Slice 1→5 落地 `modules/virtual_clock/` 与 `logic_claims`（待 Owner 冻结） | `TODO` | 见 `RFC-002` 各 Slice 清单 | `VIRTUAL` 模式必须封死实时公网与生产 `data/` 写入；落齐 `short_label`/`horizon_precision`/`milestones_json`/`build_bitemporal_horizon_view`（纯 JSON 零 HTML） | — |
| `RFC-003-S1..S4` | 交由后续施工 Agent 按 Slice 1→4 落地 `modules/web_console/` 与原生 SVG 时空图 MVP（待前两项完成） | `TODO` | 见 `RFC-003` 各 Slice 清单 | 严禁把 JS/CSS 塞回 `web_ui.py`；严禁直连 SQL/正则刮 MD；严禁提前造 5.0+ 回测功能；收尾清债 `TD-004` | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话秒级接力备忘）

- **刚刚完成了什么**：
  - 已完成并验收归档 [RFC-004](rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)（[ADR-025](adr/ADR-025-llm-routing-free-tier-and-decisions.md)）：`google_free` 双项目隐私隔离与有序降级链、`failover.py` 429/503 进程内冷却、`gemini-helium` 升级与零费率账本、零依赖原生 Decisions API 客户端（`decisions_client.py`）及 `delta_monitor` 概率门控（`decision_gate.py`）；全量 144/144 离线单测 + 独立只读红队审查通过，线上 `.env` 已切换推荐路由并分批清空 8 家标的 132 条积压待审事件（Decisions 快筛 86/132 条，实盘触发并验证 429 秒切付费兜底，总花费 ¥0.011），`core_store` 已重锁并重启 `harness-mcp`。
  - 已搭建 2.0 治理骨架（`DECISIONS.md` 瘦身 + `V1_ARCHIVE.md` 归档、`ROADMAP.md`、`docs/BOARD.md`、`docs/rfcs/TEMPLATE.md`、`ARCHITECTURE.md` Impact Map、`AGENTS.md` 2.0 SOP、`scripts/verify.py` 自动化门禁）。
  - 已完成两份深度联动、可直接交给施工 Agent 的 2.0 宽设计草案：
    - [RFC-001-logic-version-control.md](rfcs/RFC-001-logic-version-control.md)：终局 6 表不可变逻辑版本库 + Point-in-Time 客观锚点 + 上游因果引用 + 回测宽表导出，已预留 `ClockProtocol`、`recorded_at` 双时间戳与 `filing_date <= effective_date` 红线；
    - [RFC-002-virtual-clock-and-uncertainty.md](rfcs/RFC-002-virtual-clock-and-uncertainty.md)：纯确定性 L0 `modules/virtual_clock/`（`LIVE` / `VIRTUAL_PAST` / `VIRTUAL_FUTURE`、公网硬闸门、物理隔离沙箱、`filing_date` PoT 只读视图）+ L2 `logic_claims` / `claim_event_impacts` 未来不确定性生命周期与确定性 `clock_tick` 体检。
- **下一步入口（给接手施工的 Agent）**：
  1. 等待 Owner 确认提交本批治理文档与两份 RFC 草案，并明确拍板冻结状态（`Draft → Approved`）与解锁 `contracts/`；
  2. 推荐施工顺序：先按 `RFC-001` Slice 1→5 落地（或先做 `RFC-002` Slice 1 时钟底座再做 `RFC-001`），每个 Slice 严格执行「独立分支 → 窄施工 → 异脑只读 Reviewer 审查 → `python3 scripts/verify.py --allow-locked-rfc RFC-00X` → 更新 `BOARD.md`」。
- **当前明确提醒**：
  - `STANDARDS.md` 按其宪法条款仅可由 Owner 修改，本次未动；如 Owner 希望把 2.0 门禁与 RFC 纪律一并写入 `STANDARDS.md`，授权后再同步。
  - `SPEC.md` 仍保留部分 V1.0 历史描述（如 4 原型、Layer 1 提及 FMP），待 `RFC-001` 立项定调 2.0 业务规格时一并刷新。

---

## 4. Known Tech Debt Register（已知技术债台账）

> 原则：允许出于节奏控制**有意暂缓**非阻塞债，但必须登记在册并在里程碑收尾 Slice 逐项消化，**严禁悄悄埋债不记账**。

| Debt ID | 模块 / 路径 | 问题描述 | 风险等级 | 计划清理时机 |
| :--- | :--- | :--- | :--- | :--- |
| `TD-001` | `modules/mcp_server/tools.py` (2099 行) | 单文件过大，混合查询/派单/笔记/事件工具，易引发改 A 坏 B 与上下文膨胀 | High | 2.0 拆分子模块（禁止再往此文件堆新域业务） |
| `TD-002` | `modules/briefing_engine/briefing.py` (1730 行) | 单文件过大，混合数据组装、Prompt 构建、Map-Reduce 与渲染 | Medium | 触及简报 2.0 改造前先拆层 |
| `TD-003` | `modules/mcp_server/owner_notes.py` (1322 行) | 承担三层笔记读写、Diff 提案、快照回滚与原型切换，未来接入逻辑层/时间维度前需解耦 | High | 逻辑分析层 / 时间维度 RFC 前置或收尾拆分 |
| `TD-004` | `modules/mcp_server/web_ui.py` (1300+ 行) | Web 控制台目前寄生在 `mcp_server` 单文件内，2.0 交互复杂化后将难以维护 | Medium | Web 控制台 2.0 演进时独立成模块 |
| `TD-005` | `tracking_tier` / `risk_traits` 契约散落 | `ALLOWED_TRACKING_TIERS` 定义在 `delta_monitor/policy.py`，`RISK_TRAIT_GUIDANCE` 定义在 `qualitative_curator/locale.py`，尚未收口到 `contracts/` 单一事实源 | Medium | 2.0 契约升级 RFC 时统一收口到 `contracts/` |
| `TD-006` | `SPEC.md` 局部文案滞后 | 仍残留 V1.0 初期的 4 原型与 FMP 表述 | Low | 首个 2.0 业务 RFC 冻结时同步更新 |
