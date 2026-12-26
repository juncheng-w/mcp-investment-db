# ADR-037：V3.4 周期级三舱同轴复盘舱、离线 `lightweight-charts` 与四大认知视角路由

- **状态**：`Accepted`
- **日期**：2026-12-26
- **关联 RFC**：[RFC-012](../rfcs/RFC-012-v3-4-cycle-cockpit-and-shared-timeline.md)
- **是否触碰 `locked` 锁区**：`否`（零锁区改动、零 Python 新依赖；新增 1 个本地离线前端静态库 `lightweight-charts@4.2.3`，Apache-2.0，经 Owner 批准）

---

## 1. 背景

1. 随着研究数据库演化出时间轴、模块化卡片、因果/双链图谱与截面量化四类正交信息，单一 `Horizon` 时空图已无法承载全部研究视角。
2. 已有 10 年日线 OHLCV（`quote_history_10y.json`）、16 条双时态宏观/宽基序列、`cycle_reasoner` 8 检查点结果及实盘 `logic_vcs` 预期，缺少共享时间轴的三舱复盘工作台。

## 2. 核心决策

1. **四大认知视角 + 统一深链接路由（`app.js`）**：
   - 将 `app.js` 升级为 `#view[/subview][?k=v]` 参数化路由总线（100% 兼容 `#horizon` / `#entity/<scope>/<id>`），预留后续 `Graph`（双链图谱）与 `Quant`（截面量化）视角接缝；
   - 将原「时空逻辑图」顶栏入口升级为 **「时空与周期」**，内含 **`周期复盘 (三舱 K 线)` | `逻辑时空图 (Horizon)`** 双子视图切换（`horizon_view.js` 零破坏保留）。
2. **新增 L2 共享只读投影模块 `modules/cycle_cockpit/`**：
   - 注册进 `isolation.py` 的 `L0_FORBIDDEN_IMPORTS` 与 `L1_FORBIDDEN_IMPORTS`（`ADR-011`）；
   - 全部 SQLite `?mode=ro`、零写盘；Lab 模式硬隔离不碰 `logic_vcs`/`04_owner_notes/`，Live 模式通过 `ResearchClock.virtual(cutoff, sandbox_id="cockpit-ro")` 调用 `build_bitemporal_horizon_view` 并严格限定 `scope == "ticker"`；
   - 基本面阶梯叠加统一经 `time_contract.align_series_to_grid` 对齐（日历年同比 335..395d 匹配、零未来泄露、缺失不填 `0`）；`rolling_wind_state` 按 `entity_layer='track'` 与 `generated_at <= cutoff` 严格截断。
3. **本地离线内置 TradingView `lightweight-charts@4.2.3`**：
   - 落盘至 `modules/web_console/static/vendor/`（`163,684` 字节，`Apache-2.0`，`FETCH/XHR/WS=False`），附 `VENDOR_MANIFEST.json` SHA-256 单测校验；`static_server.py` 对 `vendor/` 跳过 ES import 重写。
   - 中/底两舱原生 SVG 使用 `logicalToCoordinate` 与顶舱 `timeScale`、十字准星及 `ResizeObserver` 实时同轴联动。

## 3. 后果与约束

- **正面**：零外网 CDN、零构建链、零新增常驻进程；直接承接未来宽基/ETF/个股日线 K 线分析，同时为 V3.5+ 的卡片模块化、双链图谱与截面量化提供统一深链接底座。
- **诚实限制**：Live `metrics.sqlite` 的 `filing_date` 在重述行上可能滞后于原报日（已在 `meta.data_caveats` 中显式提示）；Lab Q4 缺失 `lab_period_first_filed` 行亦诚实回退并在需要时标注。
