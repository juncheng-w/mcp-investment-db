# 2.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；历史切片、已消债务与已确认决策统一归档于 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦）

- **Last Verified Baseline**：`v2.3.0`（`ADR-025`–`ADR-030` 已生效；已完成 P0–P2 治理加固、门禁拆包与跨模块离线 E2E 冒烟套件）
- **Active RFC**：`无`（下一步按 [ROADMAP.md](../ROADMAP.md) 与 Owner 立项冻结 **2.0 主线 Epic 2A — `RFC-006` 结构化 SSOT 升级与 TradingView 式前端交互**，目标 `v2.4.0`；“创投分析逻辑引进”已推迟至 3.0）
- **Active Branch**：`main`

---

## 2. Active Slices（当前切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| *(待立项)* | 起草并冻结 `RFC-006`（Epic 2A：结构化 SSOT、TradingView 式二级详情页与历史文本抽提工人 LLM） | `TODO` | `docs/rfcs/RFC-006-*.md` | 只设计不写代码；先对齐终局结构化 Schema、`ADR-030` 双轨能力对等核查与人工直改/AI 两段式分流 | — |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 治理架构 P0–P2 全量加固：`scripts/verify.py` 拆包为 `scripts/gates/`（并移除 `scripts/verify_l2.py`）；修复 `_validate_rfc_approval` 假阳性与解锁路径绑定漏洞；将 `modules/virtual_clock/` 补入 `LOCKED_PREFIXES` 并与 `ARCHITECTURE.md` 自动对账；新增 `STANDARDS.md` Hook 保护、`INTENT.md`/`BOARD.md` 体积与占位符校验、新建 `>800L` `.py`/`.js` 硬拦截、`pre-push` 相对 `main` 累计增量检查；补齐根目录 `tests/` 跨模块离线 E2E 冒烟套件；精简本看板、归档历史至 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md) 并同步 `AGENTS.md` / `ROADMAP.md` / `SPEC.md` / `CONTRIBUTING.md` / `README*.md` / `STANDARDS.md`。
- **下一步入口**：
  1. 与 Owner 对齐并起草 `RFC-006`（Epic 2A：结构化数据 SSOT 升级、TradingView 式二级详情页、历史 Markdown 抽提工人 LLM 及 MCP 对等工具，目标 `v2.4.0`）；
  2. 随后推进 Epic 2B（`TD-005` 契约收口与 `TD-002` 清债）与 Epic 2C（标脏交互工作流）；“创投分析逻辑引进”已定为 3.0 主线，2.0 期间仅留扩展缝。
- **明确提醒**：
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
