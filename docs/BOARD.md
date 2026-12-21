# 2.0 动态执行看板与交接状态（BOARD.md）

> **文档定位**：本项目的“活状态机”与跨对话记忆中枢。  
> **使用规则**：任何新对话接手任务时，**Step 0 必读本文件**；每次完成一个 Slice 或关键阶段，必须更新本文件后再交付，彻底消灭跨对话失忆。

---

## 1. Current Focus（当前聚焦）

- **Active Milestone**：`M2.1 RFC-001（已完成 v2.1.0） → 待 Owner 冻结 RFC-005（目标 v2.1.1 咽喉拆包）后再推进 RFC-002（目标 v2.2.0）`
- **RFC 状态总览（不可变 ID + 目标版本解耦）**：
  - [RFC-004-llm-routing-free-tier-and-decisions.md](rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)（`Completed` / `ADR-025` — Gemini Free Tier 双 Key 隐私隔离、Helium 升级、429 降级链与 Decisions API 概率门控）
  - [RFC-001-logic-version-control.md](rfcs/RFC-001-logic-version-control.md)（`Completed` / **`v2.1.0`** / `ADR-026` — Git-like 不可变逻辑版本库 `modules/logic_vcs/`、PoT 客观锚点、5 个 MCP 工具与线上创世导入）
  - [RFC-005-mcp-tools-and-owner-notes-modularization.md](rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md)（`Draft` / **目标 `v2.1.1`** — `tools.py` 与 `owner_notes.py` 纯结构拆包，消债 `TD-001` & `TD-003`，零锁区零行为改动）
  - [RFC-002-virtual-clock-and-uncertainty.md](rfcs/RFC-002-virtual-clock-and-uncertainty.md)（`Draft` / **目标 `v2.2.0`** — 虚拟时钟过去/未来仿真与逻辑未来不确定性生命周期）
  - [RFC-003-modular-frontend-and-horizon-viz.md](rfcs/RFC-003-modular-frontend-and-horizon-viz.md)（`Draft` / **目标 `v2.3.0`** — 模块化前端重构与「双态时空逻辑图」只读可视化 MVP，回测仅留 5.0+ 钩子）
- **Active Branch**：`main`（合并 `feat/rfc-001-logic-vcs` 后打 Tag `v2.1.0`）
- **Last Verified Baseline**：`v2.1.0`（前序生产基线 `v1.0.2` / `b90d311`）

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
| `RFC-001-S1..S5` | 落地 `modules/logic_vcs/` 6 表不可变版本库、PoT 上下文、创世导入、原子桥接、5 个 MCP 工具、红队修复与门禁升级 | `DONE` | `contracts/logic_vcs_*`, `modules/logic_vcs/`, `modules/mcp_server/{owner_notes,vcs_tools,tools,server}.py`, `scripts/verify.py`, `docs/` | 严禁裸调墙钟；财报 PoT 严禁按 `period_end_date` 过滤；单文件 `<450L`；`owner_notes`/`tools`/`server` 净增 `+4/+11/+7`；独立红队审查全部 H/M 修复并复测全绿 | `7a17b98`..`b9e85aa` |
| `RFC-005-Design` | 完成 `mcp_server` 咽喉拆包宽设计（`tools.py` + `owner_notes.py`，目标 `v2.1.1`） | `DONE` | `docs/rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md`, `docs/rfcs/{TEMPLATE,README}.md`, `ROADMAP.md`, `docs/BOARD.md` | 只设计不写代码；锁死 `mock.patch` 兼容与单文件 `<500L` 红线 | *(本提交)* |
| `RFC-005-S1..S3` | 交由施工 Agent 按 Slice 1→3 拆包 `owner_notes/` 与 `tools/`，清债 `TD-001`/`TD-003`（目标 `v2.1.1`） | `TODO` | `modules/mcp_server/{owner_notes,tools}*`, `docs/` | 零锁区、零行为变动；既有单测一行不改直过；`>800L` 基线从 9 降至 7 | — |
| `RFC-002-S1..S5` | 交由后续施工 Agent 按 Slice 1→5 落地 `modules/virtual_clock/` 与 `logic_claims`（目标 `v2.2.0`） | `TODO` | 见 `RFC-002` 各 Slice 清单 | `VIRTUAL` 模式必须封死实时公网与生产 `data/` 写入；落齐 `short_label`/`horizon_precision`/`milestones_json`/`build_bitemporal_horizon_view`（纯 JSON 零 HTML） | — |
| `RFC-003-S1..S4` | 交由后续施工 Agent 按 Slice 1→4 落地 `modules/web_console/` 与原生 SVG 时空图 MVP（目标 `v2.3.0`） | `TODO` | 见 `RFC-003` 各 Slice 清单 | 严禁把 JS/CSS 塞回 `web_ui.py`；严禁直连 SQL/正则刮 MD；严禁提前造 5.0+ 回测功能；收尾清债 `TD-004` | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话秒级接力备忘）

- **刚刚完成了什么**：
  - 已完成并验收归档 [RFC-001](rfcs/RFC-001-logic-version-control.md)（[ADR-026](adr/ADR-026-logic-version-control.md)，Tag `v2.1.0`）：新增 `contracts/logic_vcs_tables.sql`（6 表 + 8 个 Append-Only 触发器）与 `contracts/logic_vcs_vocab.json`（SSOT 词表）；落地 L2 `modules/logic_vcs/`（15 个模块化源码文件均 `<450` 行，支持 `ClockProtocol` 注入、严格 `filing_date <= effective_date` PoT 快照、无未来函数时间轴投影、全链防篡改 `verify_chain`、幂等 `import-genesis`、手工 `sync` 与 JSONL/CSV 导出）；原子桥接 `owner_notes.py`（净增仅 `+4` 行）并在独立 `vcs_tools.py` 暴露 5 个中性英文 MCP 工具（`tools.py` `+11`、`server.py` `+7`）；经独立只读红队审查并修复全部 H1–H4 / M1–M8 / L1–L5 问题；升级 `scripts/verify.py` 封禁 L0/L1 导入 `logic_vcs` 并对账 7 组词表 CHECK 约束；刷新 `SPEC.md` 清理 `TD-006`；`contracts/` 已重锁。
  - 已完成并验收归档 [RFC-004](rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)（[ADR-025](adr/ADR-025-llm-routing-free-tier-and-decisions.md)）。
- **下一步入口（给接手施工的 Agent）**：
  1. 优先向 Owner 请示冻结 [RFC-005](rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md)（`Draft → Approved`，目标 `v2.1.1`，**无需解锁任何锁区**），开分支 `refactor/rfc-005-mcp-modularization` 按 Slice 1→3 拆包 `owner_notes.py` 与 `tools.py`，清掉 `TD-001`/`TD-003`；
  2. `v2.1.1` 合并收尾后，再请示冻结 [RFC-002](rfcs/RFC-002-virtual-clock-and-uncertainty.md)（目标 `v2.2.0`）并解锁 `contracts/`，直接挂接 `modules/mcp_server/tools/registry.py`（`ToolGroup` 接缝）与 `modules/mcp_server/owner_notes/proposals.py`。
- **当前明确提醒**：
  - `STANDARDS.md` 按其宪法条款仅可由 Owner 修改，本次未动。
  - `SPEC.md` 历史 4 原型与 FMP 滞后表述已在 `RFC-001` 收尾时同步更新（`TD-006` 已消化）。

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
| `TD-006` | `SPEC.md` 局部文案滞后 | ~~仍残留 V1.0 初期的 4 原型与 FMP 表述~~ **已清理（`RFC-001-S5`）** | Low | 已完成（2026-12-21） |
