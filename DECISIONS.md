# 关键决策总索引（DECISIONS.md）

> **文档定位**：本项目所有已生效架构与业务口径决策（ADR）的**精简总索引**。任何 Agent 动手前必读本表，不得私自推翻或绕过已生效（`Accepted`）决策。  
> **2.0 存放规范（防膨胀截断）**：
> - **V1.0 基线历史（`ADR-001` ~ `ADR-024`）**完整原文已只读归档至 [docs/adr/V1_ARCHIVE.md](docs/adr/V1_ARCHIVE.md)；
> - **2.0 起新增决策（`ADR-025+`）**一律独立建档于 `docs/adr/ADR-0XX-<slug>.md`，并在下方索引表追加一行（保持本文件体积 `< 25 KB`，确保单次完整读取不被截断）。

---

## 一、不可动摇的核心架构底线速览

1. **数据库定位（`ADR-001`）**：持久化、可跨时间复利的私有投研数据库，严禁退化为一次性问答脚本。
2. **四层隔离与盲审红线（`ADR-002` / `ADR-011`）**：
   - `L0` 确定性内核（采集/算账/门禁/Diff）**严禁调用 LLM**；
   - `L1` 库内 AI（`qualitative_curator` / `delta_monitor`）**严禁读取 `04_owner_notes/`**；
   - `L2` 驾驶舱写入按操作主体分轨（`ADR-030`）：Owner 亲手在前端（`web_console`）点击保存视为隐式确认直写 `logic_vcs` 版本链（自动备份 `_history/` 可回滚）；外部 AI 经 MCP 代理修改强制走 `propose → Owner 确认 → commit` + `_history/` 快照回滚。
3. **底层全量算账 + 上层分型路由（`ADR-005` / `ADR-020` / `ADR-021`）**：底层并行存全量硬指标，上层按 6 大主原型 + 确定性 `risk_traits` 路由分析与红队框架。
4. **信源分级与 $O(N)$ Theme 中继双链（`ADR-009` / `ADR-010` / `ADR-016`）**：证据按 Grade A/B/C 分级，跨公司关联经 `Theme:<Slug>` 枢纽路由；驾驶舱按“全市场宏观 / 行业 Theme 中观 / 单标的微观”三层解耦并自动继承。
5. **2.0 结档与 3.0 演进主线（`ADR-024` / `ADR-031`）**：V1.0 MVP（`v1.0.2`）与 V2.0（`v2.4.0`，时间维度底座 + 结构化三态规则引擎 + 宏观/蒸馏/管线闭环 + 双轨前端）均已完工结档；**V3.0 正式转向“周期级非标情报 + 公司逻辑业务版图 + 产业链瓶颈推演 + 周期级可视化”**，以 **2017–2026 AI 周期历史试验场 + 匿名脱敏盲测** 驱动架构验证（见 [ROADMAP.md](ROADMAP.md) 与 [ADR-031](docs/adr/ADR-031-v2-closeout-and-v3-cycle-lab.md)）。
6. **L2 共享底座 + 前端/MCP 双轨分治（`ADR-030`）**：外部 L3 AI 定位为可替人类完成前端同类读取与操作的助手；`web_console`（人类可视化与点击保存隐式确认）与 `mcp_server`（LLM 紧凑协议与两段式确认）共享同一套数据库与领域服务底座，交互逻辑严格分轨、禁止反向耦合。

---

## 二、V2.0 决策账本（`ADR-025+`）

| 编号 | 日期 | 状态 | 标题 / 一句话核心结论 | 详文 |
| :--- | :--- | :--- | :--- | :--- |
| `ADR-025` | 2026-12-19 | Accepted | 临时解锁 `core_store` 落地 Gemini Free Tier 双 Key 隐私隔离、有序降级链、Helium 升级与原生 Decisions API 概率门控（已重锁） | [ADR-025](docs/adr/ADR-025-llm-routing-free-tier-and-decisions.md) |
| `ADR-026` | 2026-12-21 | Accepted | 新增契约并落地 Git-like 逻辑版本管理系统 `modules/logic_vcs/`（6 表不可变 DAG + PoT 上下文 + 5 个 MCP 工具；`contracts/` 已重锁） | [ADR-026](docs/adr/ADR-026-logic-version-control.md) |
| `ADR-027` | 2026-12-21 | Accepted | 零行为改动拆包 `mcp_server/owner_notes/`（6 文件）与 `mcp_server/tools/`（9 文件 + `ToolGroup` 注册表），清债 `TD-001`/`TD-003` 并加固 L1 相对子模块导入门禁 | [ADR-027](docs/adr/ADR-027-mcp-tools-and-owner-notes-modularization.md) |
| `ADR-028` | 2026-12-21 | Accepted | 新增 L0 `modules/virtual_clock/` 仿真底座与 L2 `logic_claims`/`claim_event_impacts` 不确定性生命周期、3 个 MCP `clock_tools` 与 `build_bitemporal_horizon_view`（`contracts/` 已重锁） | [ADR-028](docs/adr/ADR-028-virtual-clock-and-uncertainty.md) |
| `ADR-029` | 2026-12-21 | Accepted | 拆包 `web_ui.py` 为独立 L2 `modules/web_console/`（消债 `TD-004`，`>800L` 基线 `7→6`），落地零依赖原生 SVG「双态时空逻辑图」MVP 与只读 Horizon API（零锁区零依赖） | [ADR-029](docs/adr/ADR-029-modular-web-console-and-horizon-viz.md) |
| `ADR-030` | 2026-12-21 | Accepted | 确立 2.0「L2 共享领域底座 + 人类前端（`web_console`）/ 外部 AI（`mcp_server`）双轨分治」架构与能力对等纪律，并新增 AST 双轨隔离门禁 | [ADR-030](docs/adr/ADR-030-dual-track-l2-surfaces.md) |
| `ADR-031` | 2026-12-24 | Accepted | V2.0 正式结档（`v2.4.0`），启动 V3.0「2017–2026 AI 周期历史试验场」与 12+3 对照池、匿名脱敏盲测硬验收标准 | [ADR-031](docs/adr/ADR-031-v2-closeout-and-v3-cycle-lab.md) |
| `ADR-032` | 2026-12-24 | Accepted | 临时解锁 `metrics_engine` 修复比较期覆写 `filing_date`（`948/1065` 行恢复原报日、`0` 数值回归，已重锁） | [ADR-032](docs/adr/ADR-032-metrics-engine-first-filing-date.md) |
| `ADR-033` | 2026-12-25 | Accepted | 落地 V3.2 情报滚动动量引擎、`sec_form_d`/`openalex` 非硅谷信源、双向匿名盲测与 `intel_daily` 每日定时（零锁区零依赖） | [ADR-033](docs/adr/ADR-033-v3-2-rolling-intel-and-blind-eval.md) |
| `ADR-034` | 2026-12-25 | Accepted | 落地三正交轴认识论本体契约（`causal_ontology`）、16 条宏观序列重标注、`macro_bridge` 分轨与 V3.3 物理瓶颈 DAG 骨架（零锁区零依赖） | [ADR-034](docs/adr/ADR-034-epistemic-ontology-and-causal-graph-skeleton.md) |
| `ADR-035` | 2026-12-25 | Accepted | 落地 V3.3 `cycle_reasoner` 四跳因果引擎、12+3 严格 PoT 业务版图包与 8 检查点双轨盲测（0-LLM 基线 `restraint 3/3`, `leak=0`, 零锁区零依赖） | [ADR-035](docs/adr/ADR-035-v3-3-causal-bottleneck-and-blind-reasoning.md) |
| `ADR-036` | 2026-12-25 | Accepted | 落地 L0 三轴时间/粒度契约（`time_contract`）与 L2 单并发 SQLite 任务时间表（15m 心跳、`503/429` 自动退避、全局锁、前端页签，零锁区零依赖） | [ADR-036](docs/adr/ADR-036-unified-time-contract-and-task-scheduler.md) |
| `ADR-037` | 2026-12-26 | Accepted | 落地 V3.4 `cycle_cockpit` 三舱同轴只读投影、离线 `lightweight-charts@4.2.3` 与「四大认知视角」深链接路由（零锁区、零外网 CDN） | [ADR-037](docs/adr/ADR-037-v3-4-cycle-cockpit-and-research-lenses.md) |
| `ADR-038` | 2026-12-26 | Accepted | 复盘舱升级离线 `KLineCharts v9.8.12` 原生多窗格与 0px SVG 同步（删除旧库），并定型 L2 只读外部 Overlay / 自定义均线契约（零锁区、零 CDN） | [ADR-038](docs/adr/ADR-038-klinecharts-multi-pane-and-overlay-contract.md) |
| `ADR-039` | 2026-12-26 | Accepted | 落地 V3.5 盲测正名与无锚定 LLM 真盲测（实测 `restraint 1/3`、`tier_agree 0.8085`）、溯源 Schema `2.0.0` 与三组消融、及 L2 生产前向台账（含 `milestones_json` 丢失修复，零锁区零依赖） | [ADR-039](docs/adr/ADR-039-v3-5-eval-honesty-and-prod-forward-ledger.md) |
| `ADR-040` | 2026-12-26 | Accepted | 落地 V3.6 声明式活卡片引擎（`live_cards`，5 积木 + AST 白名单 + 私有骨牌撞击 + 4 步归因）、18 条天气站序列、MCP 4 工具、前端 `#cards` 与 K 线叠加（零锁区零依赖） | [ADR-040](docs/adr/ADR-040-live-cards-and-market-pulse.md) |

---

## 三、V1.0 基线决策归档索引（`ADR-001` ~ `ADR-024`）

> 全部原文见 [docs/adr/V1_ARCHIVE.md](docs/adr/V1_ARCHIVE.md)。以下仅保留编号、状态与核心结论速查。

| 编号 | 日期 | 状态 | 核心决策摘要 |
| :--- | :--- | :--- | :--- |
| `ADR-001` | 2026-12-10 | Accepted | 定位为“AI 维护的私有投研数据库”，而非一次性问答 Harness |
| `ADR-002` | 2026-12-10 | Accepted（被 `ADR-011` 修订） | 数据四层分仓（Raw Vault / Metrics DB / Curated KB / Owner Notes）与严格写权限隔离 |
| `ADR-003` | 2026-12-10 | Superseded by `ADR-024` | V1 极简本地技术栈（纯 Python + SQLite + MD/CSV）；2.0 已放开该约束 |
| `ADR-004` | 2026-12-11 | Accepted（被 `ADR-008` 修订） | FMP + SEC EDGAR 双数据源分工策略 |
| `ADR-005` | 2026-12-11 | Accepted | 底层全量指标存储（含/扣 SBC 双口径 FCF）+ 上层 Archetype 路由 |
| `ADR-006` | 2026-12-11 | Accepted | LLM API 批处理抽取 + 强制确定性入库校验门禁（Schema + 原文锚点 + 只追加） |
| `ADR-007` | 2026-12-11 | Accepted（被 `ADR-014` 修订） | 运行时 3 级 LLM 分层路由（`FAST` / `CURATOR` / `REASONER`） |
| `ADR-008` | 2026-12-11 | Accepted | 切换零月费主力数据源：SEC EDGAR 官方主力 + Yahoo 免费行情源，FMP 降级为可选扩展 |
| `ADR-009` | 2026-12-11 | Accepted | 信源置信度 Grade A/B/C 分级 + 轻量双链证据网（`evidence_links.json`） |
| `ADR-010` | 2026-12-11 | Accepted | 独立红队审计加固：TTM/FY/单季口径对齐、全篇关键词切片、`Theme:` 中继双链、8-K EX-99.1 |
| `ADR-011` | 2026-12-11 | Accepted | 外部战略 AI 接入（零依赖 MCP Server + OAuth 2.1）、四层盲审隔离、驾驶舱两段式确认与快照回滚 |
| `ADR-012` | 2026-12-11 | Accepted | `metrics_engine` 临时解锁补齐软件分部毛利与 Visa 10 年历史分位（已重锁） |
| `ADR-013` | 2026-12-11 | Accepted | 支持外企 `20-F`/`6-K`、可转债/拆分现金/零负债判定、财报日历防过期与负投入资本注释（已重锁） |
| `ADR-014` | 2026-12-11 | Accepted | 任务级细粒度模型路由（`triage`/`extractor`/`repair`/`auditor`）与四项降本改造 |
| `ADR-015` | 2026-12-12 | Accepted | 动态实时跟踪四关漏斗（RSS + 收件箱 → `triage` → 预算门控升级 → `Theme:` 反链）与云端定时巡检 |
| `ADR-016` | 2026-12-13 | Accepted | 驾驶舱三层作用域解耦（全市场宏观 / 行业 Theme 中观 / 单标的微观）与上下文自动继承 |
| `ADR-017` | 2026-12-13 | Accepted | 全链路 LLM SSE 流式保活、`briefing_engine` Map-Reduce 断点续跑与 MCP 异步派单防重 |
| `ADR-018` | 2026-12-14 | Accepted | 控制面与内部提示词全英文去偏 + 可配置双语展示层（`OUTPUT_LANG` / `NOTIFY_TIMEZONE`） |
| `ADR-019` | 2026-12-14 | Accepted | 修复拆股历史分位错配、真 TTM 季报同比净回购率与双向验算营业利润 XBRL 回退（已重锁） |
| `ADR-020` | 2026-12-15 | Accepted | 支持加拿大 MJDS `40-F`/IFRS、中性提示词与 `risk_traits` 辅助风控标签、`excluded` 分级与击球区估值门禁（已重锁） |
| `ADR-021` | 2026-12-15 | Accepted | 扩至 6 大主原型（新增 `real_asset_royalty`、`cyclical_compounder`）+ 无损 SQLite 约束迁移 + 两段式原型切换（已重锁） |
| `ADR-022` | 2026-12-15 | Accepted | 扩充外企 `6-K` 配额与 `EX-99.1~99.3` 附件、新增 `6-K` 内联 XBRL XML 回退解析与连续 4 季 TTM 门禁（已重锁） |
| `ADR-023` | 2026-12-15 | Accepted | 全仓库系统性历史遗留缺陷排查、跨模块算账/隔离/OAuth 安全加固与全库 20 标的零回归重算（已重锁） |
| `ADR-024` | 2026-12-17 | Accepted | 1.0 最简 MVP 完工归档，取消“保持轻量”全局限制，正式转入 2.0 阶段（逻辑分析层 + 时间维度模型） |
