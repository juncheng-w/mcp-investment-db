# 2.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；历史切片、已消债务与已确认决策统一归档于 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦）

- **Last Verified Baseline**：`v2.3.0+`（三态生命周期实体模型、`claim_rules` 确定性 PoT 三通道规则评估引擎、前端实体详情工作台与 Horizon 渐进染色/防叠字已上线验真）
- **Active RFC**：`无`（按 Owner 指示，2.0 结构化与前端交互采用“边讨论边改”敏捷切片推进，不写重型 RFC；涉及锁区时仍须 Owner 拍板）
- **Active Branch**：`main`

---

## 2. Active Slices（当前切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `2A-Pilot` | 三态生命周期实体模型 + `claim_rules` 独立扩展表与 PoT 评估器 + MCP 高信噪比投影 + 前端实体详情工作台 + Horizon 渐进染色对齐（样板 `GOOGL` / `Theme:Hyperscaler_AI_CapEx` 已落库验真） | `DONE` | `modules/logic_vcs/`, `modules/mcp_server/`, `modules/web_console/` | 零触碰锁区；严格 PoT `filing_date <= as_of` 且按 `period_end_date DESC` 排序；守住 ADR-030 双轨隔离与单文件 `<500L` | *(本轮提交)* |
| `2C-Drift` | 上游变更漂移边一键复核与对齐流（清理剩余 38 条 `drifted` 边）+ 继续分批清洗存量笔记 | `TODO` | `modules/logic_vcs/`, `modules/mcp_server/`, `modules/web_console/` | 支持看上游 Diff → 区分“无实质影响一键对齐 (`confirm_review`)”与“有影响顺手修订” | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 在 `ROADMAP.md` 远期愿景补录“情报分析‘上帝系统’预言机（AI 驱动的全自动化军用级情报分析系统）”；
  - 生产库冷备并启用 `logic_claims`、`claim_event_impacts` 与独立扩展表 `claim_rules`；
  - 落地三态生命周期（`standing` 演进 / `guardrail` 哨兵 / `forecast` 赌注）、确定性 PoT 三通道规则评估器（`metric_rule` / `filing_fact` / `event_watch`）、MCP 投影与 2 个新工具（总数 `26 → 28`）；
  - 落地前端实体详情工作台（`#entity/<scope>/<target_id>`，支持人类点击保存直写 `logic_vcs`）并打通 Dashboard/Horizon 入口；
  - 对齐 Horizon 时空图：接入 `rule_verdict` 三色灯、改为以 `NOW` 为界的两段式渐进染色（未来保持冷灰），并实现中英文精准像素测宽与宽条内置/短条外置防叠字；
  - 跑通 `Theme:Hyperscaler_AI_CapEx`（5 claims / 4 rules）与 `GOOGL`（6 claims / 9 rules）双样板并重启 `harness-mcp` 验真（`scripts/verify.py` 13 suites / 208 tests PASS）。
- **下一步入口**：
  1. 对齐清理与新理念不符的治理文档（见对话盘点清单，待 Owner 拍板）；
  2. 推进上游漂移边一键复核对齐流（剩余 38 条 `drifted` 边），并分批把剩余 29 份文档清洗迁入三态生命周期与 `claim_rules`。
- **明确提醒**：
  - `claim_rules` 当前作为 `modules/logic_vcs` 独立扩展表运行（未动锁区 `contracts/`）；待字段经实战稳定后再集中收口进 `contracts/`。
  - 已完结的 `RFC-001`–`RFC-005` 详细状态与决策已统一收口至 [DECISIONS.md](../DECISIONS.md)（`ADR-025`–`ADR-030`）与 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

---

## 4. Open Tech Debt（未清技术债台账）

| Debt ID | 模块 / 路径 | 问题描述 | 风险等级 | 计划清理时机 |
| :--- | :--- | :--- | :--- | :--- |
| `TD-002` | `modules/briefing_engine/briefing.py` (1734L) | 单文件过大，混合数据组装、Prompt 构建、Map-Reduce 与渲染 | Medium | 触及简报 2.0 改造前先拆层（Epic 2B） |
| `TD-005` | `tracking_tier` / `risk_traits` 契约散落 | `ALLOWED_TRACKING_TIERS` 定义在 `delta_monitor/policy.py`，`RISK_TRAIT_GUIDANCE` 定义在 `qualitative_curator/locale.py`，尚未收口到 `contracts/` 单一事实源 | Medium | 2.0 契约升级 RFC 时统一收口到 `contracts/`（Epic 2B） |

---

## 5. In-Flight Decisions Log（待复核黄灯决策）

> 规则见 [INTENT.md](../INTENT.md) 第 3 节；Owner 验收确认后移入 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| *(当前无待复核项)* | — | — | — | — | — |
