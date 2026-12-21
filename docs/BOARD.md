# 2.0 动态执行看板与交接状态（BOARD.md）

> **文档定位**：本项目的“活状态机”与跨对话记忆中枢。  
> **使用规则**：任何新对话接手任务时，**Step 0 必读本文件**；每次完成一个 Slice 或关键阶段，必须更新本文件后再交付，彻底消灭跨对话失忆。

---

## 1. Current Focus（当前聚焦）

- **Active Milestone**：`M2.3 RFC-003（已完成 v2.3.0，消债 TD-004） → 下一步立项 Epic A（候选 RFC-006，目标 v2.4.0）`
- **RFC 状态总览（不可变 ID + 目标版本解耦）**：
  - [RFC-004-llm-routing-free-tier-and-decisions.md](rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)（`Completed` / `ADR-025` — Gemini Free Tier 双 Key 隐私隔离、Helium 升级、429 降级链与 Decisions API 概率门控）
  - [RFC-001-logic-version-control.md](rfcs/RFC-001-logic-version-control.md)（`Completed` / **`v2.1.0`** / `ADR-026` — Git-like 不可变逻辑版本库 `modules/logic_vcs/`、PoT 客观锚点、5 个 MCP 工具与线上创世导入）
  - [RFC-005-mcp-tools-and-owner-notes-modularization.md](rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md)（`Completed` / **`v2.1.1`** / `ADR-027` — `owner_notes/` 6 文件与 `tools/` 9 文件 + `ToolGroup` 注册表拆包，消债 `TD-001` & `TD-003`，零锁区零行为改动）
  - [RFC-002-virtual-clock-and-uncertainty.md](rfcs/RFC-002-virtual-clock-and-uncertainty.md)（`Completed` / **`v2.2.0`** / `ADR-028` — 虚拟时钟过去/未来仿真与逻辑未来不确定性生命周期、`clock_tools` 与 `build_bitemporal_horizon_view`）
  - [RFC-003-modular-frontend-and-horizon-viz.md](rfcs/RFC-003-modular-frontend-and-horizon-viz.md)（`Completed` / **`v2.3.0`** / `ADR-029` — 模块化前端 `modules/web_console/` 拆解与零依赖原生 SVG「双态时空逻辑图」只读 MVP，消债 `TD-004`）
- **Active Branch**：`main`（合并 `feat/rfc-003-modular-horizon-viz` 后打 Tag `v2.3.0`）
- **Last Verified Baseline**：`v2.3.0`（前序里程碑 `v2.2.0` / `15aa22b`）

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
| `RFC-005-S1..S3` | 拆包 `owner_notes/`（6 文件 `<400L`）与 `tools/`（9 文件 `<470L` + `ToolGroup` 注册表），加固 L1 相对子模块导入门禁，清债 `TD-001`/`TD-003`（`v2.1.1`） | `DONE` | `modules/mcp_server/{owner_notes/,tools/,vcs_tools.py}`, `scripts/verify.py`, `docs/` | 零锁区、零行为变动；既有单测一行不改直过；`>800L` 基线从 9 降至 7；红队审查 1H/1M 全修 | `328e92d`..`3ad55d4` |
| `RFC-002-S1..S5` | 落地 `modules/virtual_clock/`、`logic_claims`/`claim_event_impacts`、`tick.py`、3 个 MCP `clock_tools`、`claims_ops` 透传、红队加固与门禁升级（`v2.2.0`） | `DONE` | `contracts/{virtual_clock,logic_claims_tables,logic_vcs_vocab}`, `modules/virtual_clock/`, `modules/logic_vcs/`, `modules/briefing_engine/confidence.py`, `modules/delta_monitor/`, `modules/mcp_server/`, `scripts/verify.py`, `docs/` | `VIRTUAL` 封死公网与生产 `data/`；`link_event_to_claims` 禁直改状态；红队 6H/5M 全修并补回归测试；`contracts/` 已重锁 | `bb2ec04`..`26573f3` |
| `RFC-003-S1..S4` | 落地 `modules/web_console/`（零构建 ES Modules + 安全静态服务）、只读 Horizon API、原生 SVG 时空逻辑图 MVP、红队加固与门禁升级，清债 `TD-004`（`v2.3.0`） | `DONE` | `modules/web_console/`, `modules/mcp_server/{web_ui.py,server.py}`, `scripts/verify.py`, `docs/` | 零锁区零外网 CDN 零 `fetch()`（图表）；`>800L` 基线 `7→6`；红队 1H/6M 全修并补回归单测 | `0bc43dc`..`33a1863` |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话秒级接力备忘）

- **刚刚完成了什么**：
  - 已完成并验收归档 [RFC-003](rfcs/RFC-003-modular-frontend-and-horizon-viz.md)（[ADR-029](adr/ADR-029-modular-web-console-and-horizon-viz.md)，Tag `v2.3.0`）：将 `modules/mcp_server/web_ui.py`（1290L）拆出为独立 L2 `modules/web_console/`（`api.py` / `horizon_api.py` / `static_server.py` / 原生 ES Modules + CSS Tokens + `horizon_chart.js` 纯原生 SVG 组件），`web_ui.py` 瘦身为 33L 兼容薄壳、`server.py` 净减 25L、`>800L` 基线从 `7` 降至 `6`，彻底消债 `TD-004`；独立红队审查检出并已修复 1 项 High（`logic-commit?as_of=` 未来态/漂移泄露）与 6 项 Medium（模板 XSS/跨占位符注入、可空日期/`NaN` SVG 防护、泳道文字点击遮挡、异步竞态与 Tab 失步、筛选后冲击与梯度 ID 隔离、空日期 fail-closed 与阈值 `NaN` 误清）；`scripts/verify.py` 已把 `web_console` 纳入 L0/L1 禁止导入门禁。
  - 已完成并验收归档 [RFC-002](rfcs/RFC-002-virtual-clock-and-uncertainty.md)（[ADR-028](adr/ADR-028-virtual-clock-and-uncertainty.md)，Tag `v2.2.0`）、[RFC-005](rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md)（[ADR-027](adr/ADR-027-mcp-tools-and-owner-notes-modularization.md)，Tag `v2.1.1`）、[RFC-001](rfcs/RFC-001-logic-version-control.md)（[ADR-026](adr/ADR-026-logic-version-control.md)，Tag `v2.1.0`）与 [RFC-004](rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)（[ADR-025](adr/ADR-025-llm-routing-free-tier-and-decisions.md)）。
- **下一步入口（给接手施工的 Agent）**：
  1. 可按 [ROADMAP.md](../ROADMAP.md) 进入 `Next` 主线，与 Owner 对齐并起草 **Epic A（`RFC-006`：逻辑分析层与逻辑门建模，目标 `v2.4.0`）**，或按需安排 `TD-002`/`TD-005` 清债。
- **当前明确提醒**：
  - `STANDARDS.md` 按其宪法条款仅可由 Owner 修改，本次未动。
  - `SPEC.md` 历史 4 原型与 FMP 滞后表述已在 `RFC-001` 收尾时同步更新（`TD-006` 已消化）。

---

## 4. Known Tech Debt Register（已知技术债台账）

> 原则：允许出于节奏控制**有意暂缓**非阻塞债，但必须登记在册并在里程碑收尾 Slice 逐项消化，**严禁悄悄埋债不记账**。

| Debt ID | 模块 / 路径 | 问题描述 | 风险等级 | 计划清理时机 |
| :--- | :--- | :--- | :--- | :--- |
| `TD-001` | `modules/mcp_server/tools.py` (2110 行) | ~~单文件过大，混合查询/派单/笔记/事件工具~~ **已清理（`RFC-005` 拆分为 9 文件 `tools/` + `ToolGroup`）** | High | 已完成（2026-12-21 / `v2.1.1`） |
| `TD-002` | `modules/briefing_engine/briefing.py` (1734 行) | 单文件过大，混合数据组装、Prompt 构建、Map-Reduce 与渲染 | Medium | 触及简报 2.0 改造前先拆层 |
| `TD-003` | `modules/mcp_server/owner_notes.py` (1326 行) | ~~承担三层笔记读写、Diff 提案、快照回滚与原型切换~~ **已清理（`RFC-005` 拆分为 6 文件 `owner_notes/`）** | High | 已完成（2026-12-21 / `v2.1.1`） |
| `TD-004` | `modules/mcp_server/web_ui.py` (1300+ 行) | ~~Web 控制台目前寄生在 `mcp_server` 单文件内，2.0 交互复杂化后将难以维护~~ **已清理（`RFC-003` 迁至 `modules/web_console/`，仅留 33L 兼容薄壳）** | Medium | 已完成（2026-12-21 / `v2.3.0`） |
| `TD-005` | `tracking_tier` / `risk_traits` 契约散落 | `ALLOWED_TRACKING_TIERS` 定义在 `delta_monitor/policy.py`，`RISK_TRAIT_GUIDANCE` 定义在 `qualitative_curator/locale.py`，尚未收口到 `contracts/` 单一事实源 | Medium | 2.0 契约升级 RFC 时统一收口到 `contracts/` |
| `TD-006` | `SPEC.md` 局部文案滞后 | ~~仍残留 V1.0 初期的 4 原型与 FMP 表述~~ **已清理（`RFC-001-S5`）** | Low | 已完成（2026-12-21） |

---

## 5. In-Flight Decisions Log（施工中决策轻账本）

> **用法**：施工 AI 遇到 [INTENT.md](../INTENT.md) 规定的**🟡 黄灯取舍**时，无需打断 Owner，按价值排序推进并在此追加 1 行；Owner 验收时集中复核（`已确认` / `需调整` / `升格 ADR`）。

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-12-21 | `v2.3.0` (`db7b72e`) | 时空图依赖连线排版 | 依赖弧线独立使用左侧 gutter 通道避让时间刻度（防叠成“鱼骨”） | 保持锚定在首日期刻度下 | `已确认` |
| 2026-12-21 | `v2.3.0` (`9f35bdb`) | 前端静态资源防缓存 | `static_server.py` 自动追加内容哈希 `?v=<hash>` + `Cache-Control: no-store`（防 ES Module 代理缓存） | 仅靠 `no-cache` 响应头 | `已确认` |
| 2026-12-21 | `v2.3.0` (`9cddab6`) | `genesis_import` 展示语义 | 底层库诚实保留 `genesis_import` + `is_backfilled=1`，前端拆分为 `基线导入` 与 `历史快照` | 修改底层枚举或前端统称创世导入 | `已确认` |
| 2026-12-21 | `Owner 访谈` | 人工直改 vs AI 代理写入 | Owner 前端点击保存 = 隐式确认直写 `logic_vcs` 版本链；AI 代理仍强制走 `propose → 确认 → commit` | 前后端一律强制二段式弹窗确认 | `已确认` |
| 2026-12-21 | `Owner 访谈` | 结构化数据 vs Markdown 分工 | 结构化数据为 SSOT（供量化与程序读取），Markdown 退居长文本叙述载体；前端拼装成 TradingView 式高可读可编辑二级页；后续规划“历史文本抽提工人 LLM”与“一键混合编排” | 继续把关键量化字段写死在 Markdown 中 | `已确认` |
