# V2.0 演进路线图（ROADMAP.md）

> **文档定位**：一页纸管理 2.0 阶段的大方向、里程碑优先级与聚焦纪律。  
> **当前生产基线**：`v2.3.0`（V1.0 8 大模块 + `RFC-004` LLM 降本路由 + `RFC-001` Git-like 逻辑版本库 + `RFC-005` `mcp_server` 咽喉拆包 + `RFC-002` 虚拟时钟与未来不确定性生命周期 + `RFC-003` 模块化前端与双态时空逻辑图 MVP 稳定运行）。  
> **推进纪律**：同一时间只允许推进 **1 个 `Now`（Active RFC）**；每个 Epic 必须先冻结 RFC 终局设计与扩展接缝，再按垂直切片施工，且最后一个切片固定为 **《收口、删旧与清债》**。

---

## 1. Now（当前唯一聚焦）

- **M2.3（`RFC-003` 已完工 `v2.3.0`）→ 下一步聚焦 Epic A（候选 `RFC-006`，目标 `v2.4.0`，待立项冻结）**
  - 已完成治理闭环：`ROADMAP.md`、`docs/BOARD.md`、`docs/rfcs/TEMPLATE.md`、`ARCHITECTURE.md` Impact Map、`scripts/verify.py`、Git 自动 Hook。
  - 已交付落地：
    - **[RFC-004](docs/rfcs/RFC-004-llm-routing-free-tier-and-decisions.md)**（`Completed` / `ADR-025`）：Gemini Free Tier 双 Key 隐私隔离、有序降级链、Helium 升级与 Decisions API 概率门控。
    - **[RFC-001](docs/rfcs/RFC-001-logic-version-control.md)**（`Completed` / `v2.1.0` / `ADR-026`）：Git-like 逻辑版本管理系统（6 表不可变提交链 + Point-in-Time 客观锚点 + 上游因果引用 + 5 个 MCP 工具 + 回测宽表导出，内嵌 `ClockProtocol`、`filing_date` 与前端时间轴投影接缝）。
    - **[RFC-005](docs/rfcs/RFC-005-mcp-tools-and-owner-notes-modularization.md)**（`Completed` / `v2.1.1` / `ADR-027`）：`mcp_server` 高频咽喉纯结构拆包（拆解 `tools.py` 与 `owner_notes.py`，消债 `TD-001` & `TD-003`，建立统一 `ToolGroup` 插件注册表）。
    - **[RFC-002](docs/rfcs/RFC-002-virtual-clock-and-uncertainty.md)**（`Completed` / `v2.2.0` / `ADR-028`）：虚拟时钟（过去回拨 / 未来前拨 + 物理沙箱隔离 + 公网硬闸门）与逻辑未来不确定性生命周期（`logic_claims` + 实时新消息冲击 + 统一时空图表 JSON 读模型）。
    - **[RFC-003](docs/rfcs/RFC-003-modular-frontend-and-horizon-viz.md)**（`Completed` / `v2.3.0` / `ADR-029`）：模块化前端拆解（消债 `TD-004`，`>800L` 基线 `7→6`）与零依赖原生 SVG「双态时空逻辑图」只读数据可视化 MVP（仅留 5.0+ 回测钩子）。
  - 当前无未冻结阻塞 RFC，下一阶段进入 `Next` 候选 `RFC-006`（逻辑分析层与逻辑门建模）。

---

## 2. Next（2.0 后续主线，待上述 RFC 落地后立项）

> 来源于 `ADR-024` 与 Owner 2.0 演进规划；开工前必须经过“只设计不写代码”的 RFC 阶段对齐终局数据模型与扩展缝。

1. **Epic A — 逻辑分析层与逻辑门建模（候选 `RFC-006`，目标 `v2.4.0`）**
   - 解决痛点：扭转 1.0“重财务审计、轻商业逻辑”的失衡，让跨行业技术范式、商业模式逻辑门成为一等公民；将“逻辑定性结论/评级”与“财务跟踪/调度档位”正交分离（先过逻辑门，再进财务重库），直接挂接 `RFC-001` 的 `stance`/`ext_json` 与 `RFC-002` 的 `logic_claims`。
2. **Epic B-2 — 上游变更级联标脏工作流与双链证据边生命周期失效（候选 `RFC-007`，目标 `v2.5.0`）**
   - 建立在 `RFC-001`（`commit_upstream_refs`）与 `RFC-002`（`clock_tick`）之上，实现上游宏观/主题变更后的下游标脏提醒与证据边生命周期失效。
3. **Epic C — 剩余大模块拆分与 SSOT 治理清债（候选 `RFC-008`）**
   - 解决痛点：按需拆解 `briefing_engine/briefing.py`（1734 行）、`qualitative_curator/curator.py`（1139 行），并将 `tracking_tier` 与 `risk_traits` 枚举提升至 `contracts/` 单一事实源（`TD-005`）。
4. **Epic D — 结构化 SSOT 升级、TradingView 式二级详情页与历史文本抽提工人 LLM**
   - 解决痛点：落地 [INTENT.md](INTENT.md) 与 `ADR-030`（共享领域底座 + 前端/MCP 双轨分治）：先将结构化读写与混合编排下沉为共享领域服务（含可审计的历史 Markdown 抽提工人 LLM）；前端轨构建高可读、允许人类直改（点击保存隐式确认直写 `logic_vcs`）的标的/主题二级详情页与一键混合编排入口；外部 AI 轨提供对等 MCP 工具使外部 AI 可替人类完成同类读取与代理操作。

---

## 3. Later（3.0–5.0+ 远期规划池，当前仅留钩子，暂不开工）

- **5.0+ 自动化回测与认知校准分析引擎**：基于 `RFC-001`/`RFC-002` 长期积累的 Point-in-Time 数据与 `RFC-003` 预留的 `as_of` / `overlay_series` / `view_registry` 钩子，构建滚动回测、收益归因与 Brier Score 认知校准度报表。
- **可选数据源扩展**：按需接入电话会纪要自动源或付费数据插件（保持零破坏现有 SEC + Yahoo 免费底座）。

---

## 4. Out of Scope（2.0 依然明确不做）

沿用 [SPEC.md](SPEC.md) 核心商业红线：
1. **不做买卖推荐、目标价或仓位指令**（人类 Owner 永远是最终决策人）。
2. **不做券商自动下单交易**。
3. **不做短线 K 线/量价技术面择时**。
4. **不做社交媒体/股吧二手情绪噪音抓取**。
