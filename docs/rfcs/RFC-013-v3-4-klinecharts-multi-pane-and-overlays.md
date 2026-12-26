# RFC-013：V3.4 复盘舱升级 KLineCharts 多窗格底座与外部参考位 / 自定义均线契约

- **状态**：`Completed`
- **目标版本（Target Release）**：`v3.4.1`（全部切片验收合入 `main` 后由 Owner 决定打 Tag）
- **提出日期**：2026-12-26
- **所属里程碑**：V3.4 周期级可视化复盘舱深化（为后续 `Quant` 量化可视化透镜共建统一 K 线引擎，见 [ROADMAP.md](../../ROADMAP.md) 与 [ADR-037](../adr/ADR-037-v3-4-cycle-cockpit-and-research-lenses.md)）
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（零锁区改动；零新增 Python 第三方依赖；离线前端静态库按 `ADR-024` 从 `lightweight-charts@4.2.3` 整体替换为 `KLineCharts`，Apache-2.0 零依赖，严禁外网 CDN，删除旧库不留双库）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-013-klinecharts-multi-pane`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并确认 `状态: Approved` 后，再按切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点（基于 V3.4 线上实测截图与后续演进需求）
1. **主副序列双轴叠压冲突与缩放失控**：
   - 现有 `lightweight-charts@4.2.3` 不支持原生多窗格，导致价格 K 线（右轴）与 `PoT 营收YoY` 阶梯线（左轴）直接堆在同一块 310px 画布里。一旦拖动右轴缩放，蜡烛会飞出顶边或掉出底边，而左轴基本面紫线不动、互相穿透；且 `revenue_yoy` 未格式化为 `%`（`1.0321` 裸显为 `1.03`）、无 0 轴参考线、无十字准星 PoT 元信息读数。
2. **中舱 / 底舱 SVG 坐标系错位与交互瑕疵**：
   - `timeToCoordinate()` 与 `param.point.x` 是相对绘图区（不含左轴宽度约 50px）的坐标，直接绘制到全宽 SVG 后，中舱物理瓶颈色带、底舱业务版图条与虚线十字准星整体向左偏了约 50px。
   - `cockpit_view.js` 误用 `.btn.primary`（`layout.css` 实际为 `.btn-primary`），导致 `Lab / Live`、`日线 / 周线 / 月线` 选中态无高亮；百倍股（如 `NVDA` 10 年 `2.34 → 242.98`）缺少对数视角提示与一键「适配全图」按钮。
3. **未来扩展缺口（外部阻力位 / 目标位 + 自定义均线 + 与 `Quant` 透镜共建底座）**：
   - Owner 后续需要将**其他分析/量化系统得出的目标位、阻力位、支撑区间带**，以及**自定义均线/指标**直接呈现在图表上，并希望未来 `Quant` 可视化量化透镜复用同一套专业 K 线引擎，避免维护两套前端图表库。

### 1.2 本次目标（Goals）
- [ ] **离线替换前端 K 线底座为 `KLineCharts`（Apache-2.0，零依赖）**：经 SHA-256 与零运行时网络 API（无 `fetch`/`XMLHttpRequest`/`WebSocket`）体检后落盘至 `modules/web_console/static/vendor/klinecharts.min.js`，更新 `VENDOR_MANIFEST.json`，并**彻底移除**旧 `lightweight-charts.standalone.production.js`。
- [ ] **原生多窗格（Multi-Pane）分层展示，彻底消除双轴互撞**：
  - **主窗格（`candle_pane`）**：K 线 / 收盘线（支持对数/线性切换 + 一键适配全图复位）+ 可配置主图均线（内置 `MA / EMA` 自定义周期 + 后端 `custom_series`）+ 外部系统只读参考位/阻力带 Overlay；
  - **可选成交量副窗格（`VOL`）**：对 OHLCV 标的提供一键开关；
  - **独立 PoT 基本面副窗格（支持 0–2 条并行）**：将 `PoT 营收YoY`、`PoT 毛利率`、`PoT DIO 库存`、`PoT ROIC` 迁出主图进入独立子窗格，自带 `%` / `天` 单位格式化、0 轴参考虚线与十字准星 PoT 读数（含 `valid_date`、`known_at`、`is_stale`）。
- [ ] **0px 像素级三舱联动与 UI 修复**：
  - 通过 `KLineCharts` 的 `convertToPixel(..., { paneId: 'candle_pane', absolute: true })` 与主图真实绘图区左右边界裁剪，彻底消除中舱色带、底舱甘特与十字虚线的 ~50px 左偏；
  - 修复 `.btn-primary` 按钮高亮，补齐「适配全图」复位按钮、主图均线参数快捷条、以及百倍股（`max/min >= 10`）对数坐标轻量提示。
- [ ] **定型 L2 只读 Overlay 与自定义曲线终局契约（`modules/cycle_cockpit/overlays.py`）**：
  - 定义 `price_levels[]`（水平支撑/阻力/参考位与有效期线段）、`price_zones[]`（支撑/阻力区间带）与 `custom_series[]`（外部自定义均线/副图曲线）的统一 JSON Schema、PoT 截断校验（`known_at <= as_of`）、认识论域门禁与可插拔 `CockpitOverlayProvider` 注册表，为未来外部量化/分析系统零改造接入铺平道路。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不做** 外部阻力位/目标位的策略计算引擎，也**严禁在生产中编造假阻力位数据**（本 RFC 只建标准只读契约、校验门禁、加载器与渲染能力；外部目录无数据时明确返回空数组并提示，测试通过单测 Fixture 验真）。
- **不做** 用户手动画线持久化写库（暂不新增 SQLite 表或写入 `04_owner_notes/`；未来若需持久保存人工标注，再另开 RFC 接入 `logic_vcs` 版本链）。
- **不做** 完整 `Quant` 截面雷达页或 `Graph` 双链图谱页。
- **不触碰** 6 个 `locked` 锁区路径；**不新增** Python 第三方依赖；**不调高** `harness-mcp.service` 的 `MemoryMax=512M`（图表计算全部在浏览器端执行）。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

> **防局部最优条款**：哪怕本期生产数据尚未接满外部量化点位，后端响应 Schema、校验器枚举、PoT 过滤语义与 Provider 注册接口也按**终局形态**一次定清，避免后续接外部系统时推翻重写。

### 2.1 存储与契约归属（L2 只读投影层扩展）
- **归属层级**：继续归属 **L2 `modules/cycle_cockpit/`**（纯确定性、0-LLM、纯只读 `?mode=ro`；继续受 `scripts/gates/isolation.py` 约束，严禁被 L0/L1 导入）。
- **外部参考位只读落盘约定（Live 模式可选扩展目录）**：
  - 默认外部只读投喂目录：`data/03_curated_kb/chart_overlays/<SYMBOL>.json`（由未来外部系统或导出任务按本契约写入；本模块只读不写，目录或文件不存在时返回空集合，绝不报错阻塞主图）。
  - **Lab 模式硬隔离**：当 `mode == "lab"` 时，严禁读取生产目录 `data/03_curated_kb/chart_overlays/`、`logic_vcs` 或 `04_owner_notes/`（仅允许在显式测试或沙箱隔离路径 `data/_cycle_lab/chart_overlays/` 下读取，默认空）。

### 2.2 终局 JSON Schema（`GET /api/ui/cockpit/series` 扩展）

#### A. 请求参数扩展（100% 向后兼容 `RFC-012`）
- 新增 `fundamental_metrics`：逗号分隔白名单，最多 `2` 项（如 `revenue_yoy,gross_margin`）；若未传则自动回退兼容旧单参 `fundamental_metric`（传 `none` 表示 `[]`）。
- 新增 `include_overlays`：`"true"` | `"false"`（默认 `"true"`，控制是否加载外部只读参考位/自定义曲线）。

#### B. 多基本面独立副图（`pane_price.fundamental_overlays[]`）
```json
{
  "pane_price": {
    "series_kind": "ohlcv",
    "bars": [
      {"time": "2026-12-23", "open": 145.02, "high": 145.93, "low": 133.61, "close": 140.81, "volume": 644811700.0}
    ],
    "fundamental_overlay": { "...旧首项兼容镜像，供旧测试过渡读取..." },
    "fundamental_overlays": [
      {
        "metric": "revenue_yoy",
        "label": "PoT 营收YoY",
        "unit": "percent",
        "zero_line": true,
        "granularity": "quarterly",
        "alignment_policy": "locf_pit",
        "points": [
          {"time": "2026-12-23", "value": 1.0321, "source_valid_date": "2026-10-25", "source_known_at": "2026-12-09", "is_stale": false}
        ]
      }
    ]
  }
}
```
- 单位与参考线 SSOT 映射表（唯一定义于 `modules/cycle_cockpit/projection.py`）：
  - `revenue_yoy` → `unit="percent"`, `zero_line=true`
  - `gross_margin` → `unit="percent"`, `zero_line=false`
  - `roic` → `unit="percent"`, `zero_line=true`
  - `dio` → `unit="days"`, `zero_line=false`

#### C. 外部参考位、区间带与自定义曲线（`pane_overlays`）
```json
{
  "pane_overlays": {
    "schema_version": "1.0",
    "providers": ["local_json_overlays"],
    "price_levels": [
      {
        "overlay_id": "ext_q_nvda_res_165",
        "kind": "resistance",
        "label": "外部量化阻力参考",
        "price": 165.0,
        "start_date": "2026-10-01",
        "end_date": null,
        "known_at": "2026-12-20",
        "epistemic_domain": "market",
        "derivation_stage": "system_metric",
        "source_system": "external_quant_v1",
        "note": "200日筹码密集区上沿",
        "line_style": "dashed",
        "color": "#f59e0b",
        "locked": true
      }
    ],
    "price_zones": [
      {
        "overlay_id": "ext_q_nvda_sup_zone",
        "kind": "support_zone",
        "label": "历史成交密集支撑带",
        "price_low": 118.0,
        "price_high": 126.0,
        "start_date": "2026-08-01",
        "end_date": "2026-12-31",
        "known_at": "2026-12-20",
        "epistemic_domain": "market",
        "derivation_stage": "system_metric",
        "source_system": "external_quant_v1",
        "note": "前高回踩参考区",
        "color": "#10b981",
        "locked": true
      }
    ],
    "custom_series": [
      {
        "series_id": "ext_vwma_60",
        "label": "外部 VWMA(60)",
        "pane": "main",
        "unit": "price",
        "line_type": "solid",
        "color": "#38bdf8",
        "epistemic_domain": "market",
        "derivation_stage": "derived",
        "source_system": "external_quant_v1",
        "points": [
          {"time": "2026-12-18", "value": 136.4, "known_at": "2026-12-18"}
        ]
      }
    ]
  }
}
```
- **受控枚举（唯一定义于 `modules/cycle_cockpit/overlays.py`）**：
  - `price_levels[].kind`：`support` | `resistance` | `reference_level` | `pivot`（**明确禁止** `buy_target` / `sell_target` / `stop_loss` 等买卖指令语义，守住系统严禁给买卖建议的底线）。
  - `price_zones[].kind`：`support_zone` | `resistance_zone` | `reference_zone`。
  - `epistemic_domain`：**仅允许 `"market"` 或 `"mixed"`**（遵循 `ADR-034`：价格衍生阻力位与均线含二级市场反身性，严禁冒充 `"world"` 混入物理因果上游）。
  - `derivation_stage`：复用 `causal_ontology.vocab.DERIVATION_STAGES`（`derived` | `system_metric`）。
  - `custom_series[].pane`：`"main"` | `"sub"`；**硬规则**：只有 `unit == "price"` 才允许 `pane == "main"`，其他量纲（`percent` / `days` / `ratio` / `raw`）强制归入独立副图 `pane == "sub"`，从契约层杜绝量纲互撞。

### 2.3 系统不变量（Invariants，任何 Slice 绝不可打破）
1. **PoT 防未来函数不变量**：
   - 每条 `price_level` / `price_zone` **必须**携带合法 `known_at`（`YYYY-MM-DD`），仅当 `known_at <= as_of` 且（若非空）`start_date <= as_of` 时输出；若 `end_date > as_of`，渲染与输出截断至 `as_of`。
   - `custom_series[].points` 每个点按 `known_at <= as_of` 与 `time <= as_of` 双重截断。
2. **数据真实性与显性报错不变量**：
   - `price_low >= price_high`、`price <= 0`、`NaN/Inf`、非法 `kind` 或冒充 `epistemic_domain == "world"` 的外部记录必须被校验器拒绝，并在 `meta.data_caveats` 显式登记“已跳过 N 条不合规外部参考位（含原因摘要）”，**严禁静默 `except: pass` 或瞎填 `0`**。
   - JSON 解析损坏的文件显式写入 `data_caveats` 提示（绝不泄露服务端绝对路径）。
3. **离线安全与体积红线**：
   - `static/vendor/klinecharts.min.js` 必须通过 `VENDOR_MANIFEST.json` 的 SHA-256 与字节数校验，且源码扫描**零** `fetch(` / `XMLHttpRequest` / `WebSocket` 运行时外联；
   - `modules/web_console/*.py` 与 `static/js/**/*.js` 全部自研文件保持 **`< 500L`**（`api.py <= 499L`）。
4. **坐标系像素对齐不变量**：
   - 中舱与底舱 SVG 绝不再假设绘图区起点为 `x = 0`；必须通过 `KLineCharts` 坐标转换 API 获取主图真实 `[plotLeft, plotRight]` 与每个时间戳精确 X 像素，超界矩形严格裁剪至绘图区内。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - 认识论域与加工层级词汇复用 `modules/causal_ontology/vocab.py`；
  - 时间粒度、日期校验与 PoT 对齐复用 `modules/causal_ontology/time_contract.py`；
  - 基本面单位/零轴定义集中于 `modules/cycle_cockpit/projection.py`；
  - 外部 Overlay Schema 与校验器集中于 `modules/cycle_cockpit/overlays.py`；
  - 前端离线库版本与哈希清单唯一落盘于 `modules/web_console/static/vendor/VENDOR_MANIFEST.json`。
- **扩展接缝（Extension Seams）**：
  - **后端 Overlay Provider 注册表（`CockpitOverlayRegistry`）**：Slice 1 定义抽象协议 `CockpitOverlayProvider` 并内置 `LocalJsonOverlayProvider`；未来无论是接独立量化 SQLite、外部策略服务还是计算型支撑阻力脚本，只需注册一个新 Provider 即可自动接入图表与 PoT 过滤，无需改动 `projection.py` 或前端代码。
  - **前端插件注册模块（`cockpit_kline_plugins.js`）**：集中注册 `POT_FUNDAMENTAL`、`CUSTOM_SERIES` 指标模板与 `EXT_PRICE_LEVEL`、`EXT_PRICE_ZONE` Overlay 模板；未来 `Quant` 透镜直接 import 同一份插件注册表复用，零重复代码。
- **模块落位原则**：
  - 后端新逻辑全部落在 `modules/cycle_cockpit/overlays.py`（控制 `< 300L`），不把 Overlay 解析/校验塞进 `cockpit_api.py` 或 `api.py`；
  - 前端拆分：`cockpit_kline_plugins.js`（KLineCharts 自定义指标与 Overlay 模板注册，`< 300L`）+ `cockpit_panes.js`（KLineCharts 实例生命周期与三舱 SVG 同步，`< 420L`）+ `cockpit_view.js`（工具栏、状态与右侧证据抽屉，`< 380L`）。
- **开源选型核查（`ADR-024`，Owner 已在对话中拍板 `KLineCharts`）**：
  - **选型**：**`KLineCharts`**（`github.com/klinecharts/KLineChart`，`Apache-2.0` 协议，零第三方依赖，UMD 压缩包约 `~40 KB gzip` / `~140–220 KB` 未压缩）。
  - **版本锁定与预检规则**：在 Slice 2 拉取离线 UMD 包前，优先核验 **最新稳定生产版（`v9.8.12` vs `v10.x`）** 的三项硬指标：① 单文件 UMD 是否内置无外部依赖且零 `fetch/XMLHttpRequest/WebSocket` 静态调用；② 是否支持纯同步推送历史数组（`applyNewData` 或同步 `setDataLoader`）而无冗余网络假定；③ `convertToPixel` + `subscribeAction`（`onScroll`/`onZoom`/`onVisibleRangeChange`/`onCrosshairChange`）+ `yAxis.type = 'log'` 实测行为稳定。通过体检后将精确版本号、字节数与 SHA-256 写死进 `VENDOR_MANIFEST.json`（优先推荐 API 成熟稳定、零 `setDataLoader` 异步包袱的 **`v9.8.12`**，若实测 `v10.x` 同等干净且同步渲染无副作用则采用 `v10.x`，并在 Slice 2 交付说明中明确锁定版本）。
  - **对比弃选方案**：
    - `lightweight-charts v5`：虽支持多 Pane，但缺少原生 `registerOverlay` 区间带/标注与内置 `MA/EMA/VOL` 指标，未来做 `Quant` 与外部区间带需手搓大量 Canvas 2D 插件；
    - 社区魔改 TradingView fork：存在外链/遥测/版权与长期失修风险，不符合本项目安全与离线门禁。
- **双轨能力对等核查（`ADR-030`）**：
  - **共享底座**：多基本面副图与外部 Overlay 的 PoT 校验、过滤和聚合全部下沉至 `modules/cycle_cockpit/`；
  - **轨道 A（人类前端 `web_console`）**：通过 `GET /api/ui/cockpit/series` 渲染多窗格交互图表，支持点击任意外部参考位/区间带在右侧证据抽屉查看 `source_system` / `known_at` / 说明；
  - **轨道 B（外部 AI `mcp_server`）**：本 RFC 聚焦只读可视化与只读 Overlay 消费，暂不新增 MCP 写工具；未来若需要让外部 AI 推送参考位或读取某标的完整复盘上下文，可直接复用 `modules/cycle_cockpit/overlays.py` 的同一校验器与 Schema（写操作届时按 `ADR-030` 走两段式确认）。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`CycleCockpit`** | `modules/cycle_cockpit/{__init__,projection,ohlcv}.py` + 新增 `overlays.py` | 扩展只读投影 | **Slice 1**：新增 `overlays.py`（契约校验 + Provider 注册表），`projection.py` 支持多基本面副图与 `pane_overlays` 组装；`ohlcv.py` 零改动 |
| **`EpistemicOntology` / `TimeContract`** | `modules/causal_ontology/{vocab,time_contract}.py` | 只读复用 | **Slice 1**：仅只读导入 `DERIVATION_STAGES`、`normalize_iso_date`、`align_series_to_grid`，零修改 |
| **`VendorAssets`** | `modules/web_console/static/vendor/*`, `modules/web_console/static/index.html`, `modules/web_console/static_server.py`, `modules/web_console/tests/test_web_console.py` | 替换离线 JS 库 | **Slice 2**：替换 `lightweight-charts.standalone.production.js` 为 `klinecharts.min.js`，更新 `VENDOR_MANIFEST.json` 与 `index.html` 引用；`static_server.py` 已有 `vendor/` 白名单跳过逻辑，无需改 |
| **`WebConsole` Cockpit API** | `modules/web_console/cockpit_api.py`, `modules/web_console/tests/test_cockpit_api.py` | 参数扩展 | **Slice 1**：透传 `fundamental_metrics`（兼容旧 `fundamental_metric`）与 `include_overlays`，校验参数白名单与脱敏；`api.py` 零改动（维持 `492L`） |
| **`WebConsole` 三舱前端** | `modules/web_console/static/js/charts/cockpit_panes.js`, 新增 `charts/cockpit_kline_plugins.js`, `views/cockpit_view.js`, `styles/cockpit_view.css` | 引擎重写与 UI 修复 | **Slice 2 & 3**：注册自定义指标/Overlay 插件、重写 `cockpit_panes.js` 为 `KLineCharts` 多窗格 + 0px 对齐 SVG、修复 `.btn-primary` 高亮、升级工具栏与证据抽屉 |
| **`TimeStudio` / `Horizon` / `AppRouter`** | `modules/web_console/static/js/{app,views/time_studio_view,views/horizon_view}.js` | 无破坏影响 | 仅确保 `cockpit_view.js` 保持相同 `mount/unmount` 与深链接查询参数兼容，原有 `#horizon` 与 `HorizonChart` 零改动 |
| **隔离与工程门禁** | `scripts/gates/isolation.py` | 已覆盖 | `cycle_cockpit` 已在 L0/L1 禁导名单中，新增 `overlays.py` 自动受同一门禁保护 |
| **6 个 `locked` 锁区** | `contracts/`, `core_store/`, `sec_ingestor/`, `market_ingestor/`, `metrics_engine/`, `virtual_clock/` | 无 | **明确不触碰** |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：L2 外部 Overlay 契约、PoT 校验器与多基本面副图后端
- **本步只做什么**：
  - 新建 `modules/cycle_cockpit/overlays.py`（`< 300L`）：实现受控枚举、严格字段校验器、`CockpitOverlayProvider` 抽象协议、`CockpitOverlayRegistry` 与 `LocalJsonOverlayProvider`（仅 Live 模式读 `data/03_curated_kb/chart_overlays/<SYMBOL>.json`；支持测试注入 `overlay_dir`），严格按 `known_at <= as_of` 过滤并拒绝 `epistemic_domain == "world"` / 非法区间 / 指令性词表；
  - 更新 `modules/cycle_cockpit/projection.py` 与 `modules/web_console/cockpit_api.py`：支持 `fundamental_metrics`（最多 2 项，向后兼容 `fundamental_metric`），为每条基本面叠加补齐 `label`/`unit`/`zero_line`，新增 `pane_overlays` 段落；
  - 扩充 `modules/cycle_cockpit/tests/test_cockpit_projection.py`（新增 `test_cockpit_overlays.py` 若超 350L）与 `modules/web_console/tests/test_cockpit_api.py`。
- **允许触碰路径**：`modules/cycle_cockpit/`、`modules/web_console/cockpit_api.py`、`modules/web_console/tests/test_cockpit_api.py`。
- **反偷懒红线**：严禁写死单一 JSON 路径绕过 Provider 注册表；严禁在 Lab 模式读生产 `03_curated_kb/chart_overlays/`；严禁把非 `price` 单位的 `custom_series` 放进 `pane="main"`；严禁静默吞掉损坏 JSON。
- **验收标准**：单测覆盖正常 `price_levels`/`price_zones`/`custom_series` 渲染数据、未来 `known_at` 零泄露、伪造 `world` 域拒绝、`price_low >= price_high` 拒绝、损坏 JSON 显式进 `data_caveats`、多基本面并存与旧参数兼容；`scripts/verify.py` 全绿。

### Slice 2：离线 `KLineCharts` 落盘验真、删除旧库与自定义插件模块
- **本步只做什么**：
  - 核验并下载稳定版 `klinecharts` 离线 UMD 单文件至 `modules/web_console/static/vendor/klinecharts.min.js`，检验零 `fetch/XMLHttpRequest/WebSocket` 并更新 `VENDOR_MANIFEST.json`（精确版本号、Apache-2.0、字节数、SHA-256）；
  - **删除**旧 `modules/web_console/static/vendor/lightweight-charts.standalone.production.js`；更新 `modules/web_console/static/index.html` 引用；
  - 新建 `modules/web_console/static/js/charts/cockpit_kline_plugins.js`（纯渲染注册模块，零 `fetch()`，`< 300L`）：
    - 注册 `POT_FUNDAMENTAL` 自定义阶梯指标（独立副图，按 `percent`/`days` 格式化 Y 轴与 Tooltip，绘制 0 轴参考虚线，Tooltip 显示 `valid_date` / `known_at` / `stale`）；
    - 注册 `EXT_CUSTOM_SERIES` 自定义曲线指标（支持主图或独立副图）；
    - 注册 `EXT_PRICE_LEVEL`（整条水平线或带 `start_date`/`end_date` 水平线段 + 标签）与 `EXT_PRICE_ZONE`（半透明区间带 + 标签），外部数据默认 `lock: true`；
  - 确认 `modules/web_console/tests/test_web_console.py` 的 SHA-256 / 零外联 / 括号平衡 / `< 500L` 门禁全绿。
- **允许触碰路径**：`modules/web_console/static/vendor/`、`modules/web_console/static/index.html`、`modules/web_console/static/js/charts/cockpit_kline_plugins.js`、`modules/web_console/tests/test_web_console.py`。
- **反偷懒红线**：严禁同时保留两份图表库；严禁在 `cockpit_kline_plugins.js` 中调 `fetch()` 或硬编码特定标的；严禁绕过 SHA-256 或零网络 API 检查。
- **验收标准**：`scripts/verify.py` 全绿；`serve_static_asset("vendor/klinecharts.min.js")` 返回 HTTP 200 且哈希吻合。

### Slice 3：重写 `cockpit_panes.js` 多窗格联动引擎与升级 `cockpit_view.js` 交互
- **本步只做什么**：
  - 重写 `modules/web_console/static/js/charts/cockpit_panes.js`（`< 420L`，零 `fetch()`）：
    - 使用 `window.klinecharts.init(...)` 渲染主图（OHLCV 蜡烛或宏观折线）、内置主图均线（可切 `MA` / `EMA` 及自定义周期数组）、后端 `custom_series`、锁定外部点位/区间带、可选 `VOL` 副图、以及最多 2 个独立 `POT_FUNDAMENTAL` 副图；
    - 支持 `setLogScale(enabled)`、`fitAll()`（一键恢复缩放/自适应）、以及点击外部参考位触发 `onSelectItem` 展开证据抽屉；
    - 通过 `convertToPixel(..., { paneId: 'candle_pane', absolute: true })` 与主图真实绘图区左右边界 `[plotLeft, plotRight]` 裁剪，实现中舱主导色带、底舱业务版图/甘特与十字准星线 **0px 对齐**；
    - `destroy()` 严格调用 `klinecharts.dispose(...)` 与 `ResizeObserver.disconnect()`。
  - 升级 `modules/web_console/static/js/views/cockpit_view.js`（`< 380L`）与 `modules/web_console/static/styles/cockpit_view.css`：
    - 修复 `.btn.primary` → `.btn-primary` 高亮；
    - 控制栏新增：主图均线切换（`无` / `MA 20,60,120` / `EMA 12,26` / 自定义周期输入）、`VOL` 开关、副图基本面多选（最多 2 项，如同时看 `PoT 营收YoY` + `PoT 毛利率`）、外部参考位显示开关、「适配全图」按钮、百倍股对数提示；
    - 右侧证据抽屉新增 `price_level` / `price_zone` 溯源卡片（展示 `source_system`、`epistemic_domain`、`known_at`、`note` 及“外部参考位非买卖建议”标注）。
- **允许触碰路径**：`modules/web_console/static/js/charts/cockpit_panes.js`、`modules/web_console/static/js/views/cockpit_view.js`、`modules/web_console/static/styles/cockpit_view.css`。
- **反偷懒红线**：严禁把基本面阶梯线重新塞回主图与 K 线共用同一窗格；严禁省略 `escapeHtml`；严禁出现任何买卖建议文案；每个自研 JS 文件 `< 500L`。
- **验收标准**：`scripts/verify.py` 全绿；本地真实数据冒烟覆盖 `lab NVDA (weekly + 2 副图)`、`lab index.ndx (daily)`、`live V (weekly)`，并验证 `cockpit_panes.js` 无 `LightweightCharts` 残留引用。

### Slice 4（固定收尾）：异脑红队审查、删旧清债、实机上线与 `ADR-038` 归档
- **异脑独立红队审查**：派发干净上下文 `research` 子 Agent 拿着本 RFC + Impact Matrix + `git diff` 逐项审计：
  - `overlays.py` 的 PoT 过滤、`epistemic_domain` 门禁、Lab 隔离与防路径泄露；
  - `KLineCharts` 离线包零外联与 `dispose()` 生命周期防内存泄漏；
  - 多窗格 Y 轴量纲隔离、中底舱 SVG 像素对齐边界（缩放、拖拽、数据为空、仅 1 根 K 线、未来预期延伸到最右侧）；
  - 单测是否覆盖全部边界而非敷衍 Mock。
- **删除退场旧代码**：确认 `lightweight-charts.standalone.production.js` 已删除、全局无残留 `LightweightCharts` 引用；保留 `fundamental_overlay` 单数兼容字段仅作短期兼容（若所有内部调用方已切至 `fundamental_overlays[]` 则在审查前确认是否同步精简）。
- **文档与账本同步**：将 `RFC-013` 标为 `Completed`，新建 `docs/adr/ADR-038-klinecharts-multi-pane-and-overlay-contract.md` 并追加 `DECISIONS.md`，同步更新 `ARCHITECTURE.md`（模块 #19 描述与 Impact Map）与 `docs/BOARD.md`（`< 12 KB`）。
- **全量门禁与服务生效**：`python3 scripts/verify.py` 100% PASS → 合并 `main` → 删除本地特性分支 → `systemctl restart harness-mcp` → 实测 `/ui/assets/vendor/klinecharts.min.js` HTTP 200 与线上 `/api/ui/cockpit/series` 双模式验证（**不自动 `git push` 或打 Tag**，交由 Owner 确认）。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径退场时间点**：在 **Slice 2** 同步删除 `lightweight-charts.standalone.production.js`，严禁仓库长期保留两套 K 线前端库。
- **风险与应对**：
  1. **`KLineCharts` v9 vs v10 API 差异风险**：在 Slice 2 拉取离线包时先用静态检查 + 实机浏览器冒烟验证所选版本的确切 API 签名（`init`/`applyNewData`/`createIndicator`/`createOverlay`/`convertToPixel`/`subscribeAction`/`dispose`），避免混用 v9 与 v10 写法；
  2. **非交易日或未来日期（Live 预期条）在 `KLineCharts` 索引轴上的映射**：`KLineCharts` 主轴按交易日索引排布，落在 K 线时间范围内但恰逢周末/休市日的日期按前后相邻交易日时间戳线性插值 `convertToPixel`，落在最后一根 K 线之后的未来预期条按末端像素步长线性外推并裁剪到 `[plotLeft, plotRight]`，保证不越界不崩溃；
  3. **主机资源边界**：实测当前 `harness-mcp` 仅占 `27.8 MB`（峰值 `29.5 MB`，`MemoryMax=512M`），`KLineCharts` 完全在浏览器端运行，服务器零新增进程、零常驻内存增长，不影响同机 MC 服务端唤醒时的低内存边界。
- **生产回滚方案**：本 RFC 全程零 SQLite 迁移、零写盘；若上线后发现视觉或交互回归，执行 `git revert <merge-commit>` 并 `systemctl restart harness-mcp` 即可秒级无损回滚至 `v3.4.0`。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`
- **开源前端依赖审批（`ADR-024`）**：`[x] 同意将离线前端 K 线库由 lightweight-charts@4.2.3 替换为 KLineCharts（Apache-2.0，零外网 CDN）`
- **锁区解锁授权（如适用）**：`不适用（本 RFC 零锁区触碰）`
- **补充意见**：2026-12-26 Owner 拍板同意 RFC-013，确认默认外部只读目录 `data/03_curated_kb/chart_overlays/<SYMBOL>.json` 及主图均线默认预设（`无` / `MA(20,60,120)` / `EMA(12,26)` + 自定义周期）。

---

## 8. 结项实测与验收记录（2026-12-26）

- **离线图表引擎锁定**：`klinecharts@9.8.12`（`Apache-2.0`，`unpkg:klinecharts@9.8.12/dist/umd/klinecharts.min.js`，`205,462` 字节，SHA-256 `a8c3ba3a681e8a5a09eff69dd7727efdac7e50ccb0e8e025230c5fbadf8c0147`，零 `fetch(`/`XMLHttpRequest`/`WebSocket`），旧 `lightweight-charts.standalone.production.js` 已删除。
- **分支提交记录**：
  - `0c56c96`（S1）：新增 `modules/cycle_cockpit/overlays.py`、`projection.py` 多基本面副图与 `cockpit_api.py` 参数扩展及单测；
  - `04bf90b`（S2）：离线替换 `klinecharts.min.js`、更新 `VENDOR_MANIFEST.json` 与 `index.html`、新增 `cockpit_kline_plugins.js`；
  - `a566147`（S3）：拆分为 `cockpit_svg_panes.js`（`293L`）与 `cockpit_panes.js`（`418L`）、升级 `cockpit_view.js`（`451L`）与 CSS；
  - 红队修复提交（S4）：修复 `f02730cf` 全部实质问题。
- **独立红队审查（`f02730cf`）已全修**：
  - **HIGH**：日频 `custom_series` 在周/月线改用 PoT LOCF 对齐（`alignPointsToBars`）；显式解析 `dataIndex` 避开 KLineCharts `ft()` 末端贴靠 `n-2` 与同桶区间消失；跨 Provider 命名空间去重与 `duplicate_level_id` 提示；
  - **MED**：捕获 `UnicodeDecodeError` 防损坏非 UTF-8 JSON 崩溃；修正 `onCrosshairChange` 优先 `realX` 且离场隐藏；对齐 `meta.as_of = overlay_cutoff` 并附 `meta.price_as_of`；修复 `time_studio_view.js` 子标签 `.btn-primary` 高亮；`<= 0` 值禁用对数坐标防 `Math.log` NaN；
  - **LOW & 边界单测**：`??` 替代 `||` 与单点圆点绘制、符号链接/路径穿越/非 UTF-8/`end_date < start_date`/`start_date > as_of`/布尔/`0`/`NaN`/相等区间/`locked: false` 强制锁定、独立 `time > as_of` 与 `world`/`observed` 拒收、跨源重复 ID 单测全补齐；模式切换自动兜底过期 `symbol`、空基本面不占副图高度。
- **门禁与真实数据烟雾验证**：
  - `scripts/verify.py`：**5 项静态门禁 + 21 套件 / 325 单测全 PASS**（全 JS `< 500L`、零 `lightweight-charts` 代码残留、零外网 CDN）；
  - `lab NVDA (weekly, 2 sub-panes)`：`bars=522, funds=['revenue_yoy','gross_margin'], bands=8, units=4, abs_leak=False`；
  - `lab index.ndx (daily)`：`bars=2514, funds=[], bands=8, abs_leak=False`；
  - `live V (weekly)`：`bars=522, funds=['revenue_yoy'], bands=1, claims=2, abs_leak=False`。
