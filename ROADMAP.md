# V2.0 演进路线图（ROADMAP.md）

> **文档定位**：一页纸管理 2.0 阶段的大方向、里程碑优先级与聚焦纪律。  
> **当前生产基线**：`v1.0.2`（V1.0 MVP 8 大模块 + 轻量 Web 控制台 + 20 家实盘标的稳定运行）。  
> **推进纪律**：同一时间只允许推进 **1 个 `Now`（Active RFC）**；每个 Epic 必须先冻结 RFC 终局设计与扩展接缝，再按垂直切片施工，且最后一个切片固定为 **《收口、删旧与清债》**。

---

## 1. Now（当前唯一聚焦）

- **M2.0 工程治理骨架（已完成）→ M2.1 / M2.2 宽设计草案就绪（待 Owner 冻结后派发施工）**
  - 已完成治理闭环：`ROADMAP.md`、`docs/BOARD.md`、`docs/rfcs/TEMPLATE.md`、`ARCHITECTURE.md` Impact Map、`scripts/verify.py`。
  - 已起草并完成三段式联动的三份基础 RFC（均为 `Draft`，待 Owner 审批后按顺序交由施工 Agent 逐片执行）：
    1. **[RFC-001](docs/rfcs/RFC-001-logic-version-control.md)**：Git-like 逻辑版本管理系统（不可变提交链 + Point-in-Time 客观锚点 + 上游因果引用 + 回测数据积累底座，已内嵌 `ClockProtocol`、`filing_date` 与前端时间轴投影接缝）；
    2. **[RFC-002](docs/rfcs/RFC-002-virtual-clock-and-uncertainty.md)**：虚拟时钟（过去回拨 / 未来前拨 + 物理沙箱隔离 + 公网硬闸门）与逻辑未来不确定性生命周期（`logic_claims` + 实时新消息冲击 + 统一时空图表 JSON 读模型）；
    3. **[RFC-003](docs/rfcs/RFC-003-modular-frontend-and-horizon-viz.md)**：模块化前端拆解（消债 `TD-004`）与「双态时空逻辑图」只读数据可视化 MVP（仅留 5.0+ 回测钩子，不做重型回测引擎）。

---

## 2. Next（2.0 后续主线，待前 3 份 RFC 落地后立项）

> 来源于 `ADR-024` 与 Owner 2.0 演进规划；开工前必须经过“只设计不写代码”的 RFC 阶段对齐终局数据模型与扩展缝。

1. **Epic A — 逻辑分析层与逻辑门建模（候选 `RFC-004`）**
   - 解决痛点：扭转 1.0“重财务审计、轻商业逻辑”的失衡，让跨行业技术范式、商业模式逻辑门成为一等公民；将“逻辑定性结论/评级”与“财务跟踪/调度档位”正交分离（先过逻辑门，再进财务重库），直接挂接 `RFC-001` 的 `stance`/`ext_json` 与 `RFC-002` 的 `logic_claims`。
2. **Epic B-2 — 上游变更级联标脏工作流与双链证据边生命周期失效（候选 `RFC-005`）**
   - 建立在 `RFC-001`（`commit_upstream_refs`）与 `RFC-002`（`clock_tick`）之上，实现上游宏观/主题变更后的下游标脏提醒与证据边生命周期失效。
3. **Epic C — 超大模块拆分与 SSOT 治理清债（穿插于里程碑收尾或独立 `RFC-006`）**
   - 解决痛点：拆解 `mcp_server/tools.py`（2099 行）、`briefing_engine/briefing.py`（1730 行）、`mcp_server/owner_notes.py`（1322 行）；将 `tracking_tier` 与 `risk_traits` 枚举提升至 `contracts/` 单一事实源，消除多处散落定义。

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
