# ADR-038：复盘舱升级 KLineCharts v9.8.12 多窗格底座与 L2 只读外部 Overlay 契约

- **状态**：`Accepted`
- **日期**：2026-12-26
- **关联 RFC**：[RFC-013](../rfcs/RFC-013-v3-4-klinecharts-multi-pane-and-overlays.md)（演进自 [ADR-037](ADR-037-v3-4-cycle-cockpit-and-research-lenses.md)）
- **锁区影响**：无（零锁区改动、零新增 Python 第三方依赖、零服务器内存上限调整）

## 背景
V3.4 初版 `lightweight-charts@4.2.3` 无原生多窗格，导致价格 K 线与 `PoT 营收YoY` 阶梯线双轴互撞、左轴宽度引发中/底舱 SVG 约 50px 左偏、`.btn.primary` 类名错误导致按钮无高亮；同时 Owner 需要未来在主图上直接叠加外部系统产出的支撑/阻力/参考位、区间带与自定义均线，并希望与未来 `Quant` 透镜复用同一 K 线库。

## 决策
1. **离线整体替换为 `KLineCharts v9.8.12`**（Apache-2.0，零依赖，UMD `205,462` 字节，SHA-256 `a8c3ba3a681e8a5a09eff69dd7727efdac7e50ccb0e8e025230c5fbadf8c0147`，源码零 `fetch(`/`XMLHttpRequest`/`WebSocket`），同步删除旧 `lightweight-charts.standalone.production.js`（不留双库）。
2. **原生多窗格分层与 0px 像素同步**：主窗格（K 线/宏观面积线 + 可配 `MA`/`EMA` + 锁定参考位/区间带）、可选 `VOL` 副图与最多 `2` 个独立 `POT_FUNDAMENTAL` 副图（百分比乘 100 配单位与 0 轴虚线）；中/底舱 SVG 基于 `getSize('candle_pane', 'main')` 与 `realX` 实现 0px 对齐，并按 `<= 0` 值自动禁用主图对数轴。
3. **定型 L2 只读外部 Overlay 契约（`modules/cycle_cockpit/overlays.py`）**：
   - 建立 `CockpitOverlayProvider` 插件注册表与默认 `LocalJsonOverlayProvider`（仅 Live 模式只读 `data/03_curated_kb/chart_overlays/<SYMBOL>.json`；Lab 模式硬隔离）；
   - 强制 `known_at <= as_of`、`epistemic_domain ∈ {"market", "mixed"}`（禁冒充 `"world"`）、禁用买卖指令词、非 `"price"` 曲线强制归入副图、强制 `locked=True`、损坏/符号链接/重复 ID 显式记入 `data_caveats`。

## 后果
- **收益**：彻底根治双轴叠乱与 SVG 偏移，提供可复用的 `cockpit_kline_plugins.js` 供未来 `Quant` 透镜直接复用，为外部量化参考位与自定义均线预留安全隔离的零改造接缝。
- **代价与约束**：`KLineCharts v9` 最小 `barSpace=1`，10 年日线（~2,500 根）在单屏适配时聚焦近期窗口（已在按钮 tooltip 提示，切周线可看全十年）；图表计算 100% 在浏览器端运行，服务器 `harness-mcp` 内存保持 ~28 MB，无需调高 `MemoryMax=512M`。
