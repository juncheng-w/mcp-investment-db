# ADR-040：模块化声明式活卡片（Live Cards）、天气站市场脉搏与 MCP 双轨协同闭环

- **日期**：2026-12-26
- **状态**：Accepted
- **关联 RFC**：[RFC-015](../rfcs/RFC-015-live-cards-and-market-pulse.md)
- **发布基线**：`v3.6.0`
- **锁区影响**：无（零触碰 6 个 `locked` 模块与 `contracts/`，零新增第三方依赖，零新增常驻进程）

## 背景
1. V3.0–V3.5 大量精力投入历史回放与底座治理，而实盘阶段Owner与外部 AI 讨论出的高价值计划（如 2026-12-20《一月做空计划》、2026-11-20「AI 形式化验证 → 网安骨牌链」）仍停留在静态 Markdown，缺少持续追踪的活哨兵与价格-叙事归因机制；
2. 生产库虽已采集 `intel_hub` 与行情数据，但缺少跨资产/等权广度/板块 ETF 天气站基准，且把逻辑拆进数据库表单并索要伪精度字段破坏了一页纸可读性；
3. [RFC-012](ADR-037-v3-4-cycle-cockpit-and-research-lenses.md) 预留的四大认知视角之 **`Cards`（模块化卡片）** 尚未填肉。

## 决策
1. **声明式活卡片（拒绝任意可执行脚本）**：借鉴 SillyTavern“聊完即挂卡片”范式，新建 L2 共享领域模块 `modules/live_cards/`（存放在 `data/04_owner_notes/_live_cards/`，带文件锁、原子写、`history/` 快照回滚与 `_runtime/` 状态解耦），内置 5 种声明式积木（`metric_strip` / `signal_matrix` / `catalyst_timeline` / `domino_tracker` / `live_markdown`）与纯 `ast` 白名单安全表达式求值器（缺值一律 `unverified`，零 `eval`/`exec`，`VIRTUAL` 时钟禁写生产）。
2. **天气站跨资产市场脉搏（`macro_ingestor` 零锁区扩容）**：在 `modules/macro_ingestor/catalog.json` 追加 18 条 `market` 域日线序列（`SPX`/`RUT`/`SOX`、`SPY`/`RSP`/`QQQ`/`QQQE`/`IWM`/`XLK`/`XLP`/`SMH`/`CIBR`/`IGV`/`HYG`/`TLT`/`IEI`、COMEX 黄金期货代理、`BTC-USD`，总计 34 条），由 `market_pulse.py` 确定性算出等权广度剪刀差、板块轮动、`Vol5/20` 薄成交体制与库内多空脆弱性画像。
3. **骨牌自动撞击与四步价格-叙事归因（严守 `PROMPT_ENGINEERING.md`）**：`domino_matcher.py` 执行 0-Token 前置缩圈 + 强制 `privacy_scope="private"` 语义撞击 + 删说明直觉字段与 `expected_light` 双字段交叉对账 + `fact_id` 白名单 + 二手媒体 `approaching` 上限 + `manual_override` 保护 + 零具体案例泄露；实弹干跑《AI 形式化验证 → 网安骨牌链》命中 `17/60` 条真实事实（`0` 幻觉、`0` 极性冲突，骨牌 1–3 `confirmed`、骨牌 4 `pending`）。
4. **双轨对等（`ADR-030`）与 K 线叠加**：
   - 轨道 B（`mcp_server/live_cards_tools.py`）：暴露 `get_live_card_schema` / `get_live_cards` / `propose_live_card` / `commit_live_card`（两段式确认）；
   - 轨道 A（`web_console/cards_api.py` + `#cards` 视图）：人类前端画廊、5 积木作战视图、安全 HTML 转义 Markdown、原地编辑直写与快照回滚、一键复制快照给外部 AI；
   - `LiveCardsOverlayProvider` 注册进 `cycle_cockpit/overlays.py`（仅 `mode="live"` 生效，Lab 硬隔离）。
5. **World Info 风格动态上下文注入延后**：Schema 已预留 `linked_entities` 扩展缝，自动按对话关键词注入上下文记入 `ROADMAP.md` `Next`，本期由显式调用 `get_live_cards` 完成。

## 后果
- **正面**：彻底打通“外部 AI 共创 → 挂载活哨兵 → 每日自动求值/骨牌撞击/归因 → 新对话一键回喂 → K 线叠加”闭环；无锁区变更、无新增依赖与常驻进程。
- **约束**：后续扩充新积木或新指标源必须走 `WIDGET_EVALUATORS` / `WIDGET_RENDERERS` / `METRIC_RESOLVERS` 注册表；`domino_matcher` 严禁将 `privacy_scope` 降级为 `public`。
