# RFC-012：V3.4 周期级三舱同轴复盘舱、离线 K 线底座与四大认知视角路由

- **状态**：`Completed`
- **目标版本（Target Release）**：`v3.4.0`（全部切片验收合入 `main` 后由 Owner 决定打 Tag）
- **提出日期**：2026-12-26
- **所属里程碑**：V3.4 — 周期级可视化复盘舱（共享时间轴三舱联动）+ 前端「四大认知视角」统一深链接路由接缝（见 [ROADMAP.md](../../ROADMAP.md)）
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（零锁区改动；零新增 Python 第三方依赖；新增 **1 个** 本地离线前端开源静态库 `lightweight-charts`，Apache-2.0，经 `ADR-024` 审批）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-012-v3-4-cycle-cockpit`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并标记 `状态: Approved` 后，再按切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点与架构演进
1. **单图时代已过，需要面向未来 4 大研究视角的前端信息架构**：
   - V2.0 的「时空逻辑图（`#horizon`）」曾覆盖当时系统的全部信息；如今系统已长出 **时间演化（K 线 / PoT 基本面 / 周期瓶颈色带 / 逻辑甘特）**、**模块化卡片（实体档案 / 业务版图 / 预期规则）**、**图谱拓扑（物理瓶颈 DAG / `Theme:` 中继 / 证据双链）** 与 **截面量化（分位 / 宏观 / 赛道风向热力）** 四类正交信息。
   - 若继续强塞进单张图会视觉过载，若每增一图就平铺一个顶栏标签又会沦为信息孤岛。必须先立住 **“四大认知视角（Time / Cards / Graph / Quant）+ 统一上下文深链接路由（`#view/subview?ticker=...&mode=...`）”** 的导航底座。
2. **V3.3 试验场与生产实盘数据已齐备，缺直观的“同轴复盘工作台”**：
   - 磁盘上已沉淀完整的 10 年日线 OHLCV（`quote_history_10y.json` 含 `2,512` 根 `daily_bars` + `adj_close`）、16 条双时态宏观/宽基序列（`macro_series.sqlite` 含 `index.ndx` `2,514` 点、`index.vix` `2,517` 点）、12+3 分时点业务版图与 `cycle_reasoner` 8 检查点结果，以及实盘 `logic_vcs` 预期甘特；
   - 目前只能在表格里看数字，无法在同一条时间轴上把 **“价格 K 线 + PoT 基本面阶梯 + 主导物理瓶颈/宏观色带 + 业务版图/预期甘特”** 并排复盘，也尚未为后续**宽基指数 → ETF → 个股日线 K 线分析**铺好专业图表引擎。

### 1.2 本次目标（Goals）
- [x] **升级前端路由为「四大认知视角」深链接协议（`app.js`）**：支持 `#view/subview?k=v` 参数化跳转与 `#horizon` 100% 向后兼容；把原「时空逻辑图」顶栏入口升级为 **「时空与周期（Time）」**，内置干净的双子视图切换：**`周期复盘（三舱 K 线）` | `逻辑时空图（Horizon）`**（旧 `horizon_view.js` 零破坏保留）。
- [x] **新增 L2 共享只读投影模块 `modules/cycle_cockpit/`**：纯确定性 0-LLM，严格按 `OhlcvBar` 与 `time_contract.align_series_to_grid` 产出三舱同轴 JSON（支持 **Lab 2017–2026 试验场** 与 **Live 生产实盘** 双模式、覆盖 **宽基/宏观指数 + 个股**、支持 `daily / weekly / monthly` 周期聚合），并由 `isolation.py` 硬禁止 L0/L1 导入。
- [x] **本地离线内置 TradingView `lightweight-charts`（Apache-2.0）**：固定版本落盘至 `modules/web_console/static/vendor/`（附 `VENDOR_MANIFEST.json` 与 SHA-256 完整性校验单测），**零外网 CDN、零运行时外链请求**。
- [x] **落地「同轴三舱周期复盘工作台（Cycle Cockpit）」**：
  - **顶舱**：`lightweight-charts` 专业 K 线/收盘曲线（日/周/月切换 + 对数/线性坐标 + 滚轮缩放）+ 可选叠加 PoT 基本面阶梯线（营收 YoY / 毛利率 / DIO，严格 `effective_first_filing_date <= as_of`）；
  - **中舱**：原生 SVG **PoT 主/次因子主导色带（Regime Band）**（Lab 投影物理瓶颈与 `world_only` 滚动风向；Live 投影实盘 `intel_hub` + 显式区分 `world`/`market` 的宏观状态），与顶舱 `timeScale` 实时联动；
  - **底舱**：原生 SVG **业务版图演变条 + 关键事件脉冲（Lab） / 预期甘特生命周期与提交点（Live）**，点击任意节点/检查点在右侧抽屉展开证据锚点，并支持一键深链接跳转 `#entity/...`。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不做** 完整双链图谱渲染（Graph 视角）与截面量化筛选器（Quant 视角）——本次仅在 `app.js` 预留统一深链接路由与视角注册接缝，Graph / Quant 留待后续独立 RFC。
- **不做** 卡片拖拽排版引擎或修改现有 `entity_view.js` 写逻辑。
- **不做** 交互式画线工具、实时盘中分钟级推送或技术指标回测交易信号（严禁输出买卖点建议）。
- **不触碰** 6 个 `locked` 锁区模块；**不新增**任何 Python 第三方依赖。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 新模块归属与四层隔离（`modules/cycle_cockpit/`）
- **归属层级**：**`L2` 共享只读投影底座**（纯确定性、0-LLM、零写盘、`?mode=ro`）：
  - **为何归 L2 而非 L1**：Live 模式需要拼接 `logic_vcs` 的预期甘特条与逻辑提交节点（涉及 `04_owner_notes/_vcs/logic_vcs.sqlite`）；将投影服务置于 L2 并在 `scripts/gates/isolation.py` 中把 `cycle_cockpit` 加入 `L0_FORBIDDEN_IMPORTS` 与 `L1_FORBIDDEN_IMPORTS`，可彻底守住 `ADR-011`（L1 `cycle_reasoner` 永不触碰 `04_owner_notes/`）。
  - **Lab 模式硬隔离**：当 `mode == "lab"` 时，代码硬跳过 `logic_vcs` 与任何生产库路径，仅只读 `data/_cycle_lab/`、`modules/cycle_reasoner/packs/`、`runs/cycle_eval_*` 与 `macro_series.sqlite`（只读 `vintage_date <= as_of`）。

### 2.2 统一三舱只读 JSON 契约（`GET /api/ui/cockpit/series`）
请求白名单参数：
- `mode`: `"lab"` | `"live"`（默认 `"lab"`）
- `instrument_type`: `"equity"` | `"macro_series"`（默认 `"equity"`）
- `symbol`: 合法 Ticker（如 `NVDA` / `MU`）或规范宏观/指数 ID（如 `index.ndx` / `index.vix` / `rates.ust_10y`）
- `granularity`: `"daily"` | `"weekly"` | `"monthly"`（复用 `time_contract.TIME_GRANULARITIES`，默认 `"weekly"` 兼顾十年跨度清晰度，支持一键切 `"daily"` 做日线 K 线分析）
- `fundamental_metric`: `"none"` | `"revenue_yoy"` | `"gross_margin"` | `"dio"` | `"roic"`（默认 `"revenue_yoy"`，仅 `equity` 有效）
- `as_of`: 可选截止日期 `YYYY-MM-DD`（用于严格 PoT 历史截断回放；默认展示至数据最新日期）
- `eval_run_id`: 可选指定某次 `runs/cycle_eval_*` 报告 ID（Lab 模式默认取最新已验证评估）

响应顶层 Schema（纯 JSON、零 HTML、零服务端绝对路径）：
```json
{
  "meta": {
    "mode": "lab",
    "instrument_type": "equity",
    "symbol": "NVDA",
    "label": "NVDA (Lab 2017–2026)",
    "epistemic_domain": "market",
    "granularity": "weekly",
    "adjustment_policy": "split_div_adjusted",
    "as_of": "2026-12-23",
    "date_range": ["2016-12-27", "2026-12-23"],
    "data_caveats": []
  },
  "pane_price": {
    "series_kind": "ohlcv",
    "bars": [
      {"time": "2023-05-29", "open": 38.5, "high": 41.9, "low": 37.8, "close": 39.3, "volume": 123456}
    ],
    "fundamental_overlay": {
      "metric": "revenue_yoy",
      "granularity": "quarterly",
      "alignment_policy": "locf_pit",
      "points": [
        {"time": "2023-05-29", "value": -0.1322, "source_valid_date": "2023-04-30", "source_known_at": "2023-05-26", "is_stale": false}
      ]
    }
  },
  "pane_regime": {
    "epistemic_filter": "world_only",
    "bands": [
      {
        "start": "2023-04-01",
        "end": "2024-06-30",
        "primary_factor": "advanced_25d_interposer_packaging_capacity",
        "primary_label": "2.5D 先进封装与算力瓶颈",
        "secondary_factor": "high_bandwidth_stacked_dram_capacity",
        "verdict_tier": "high_conviction_bottleneck",
        "tone": "positive",
        "epistemic_domain": "world",
        "checkpoint_id": "2024-Q2",
        "summary": "..."
      }
    ],
    "wind_track_series": [
      {"month": "2023-04", "wind_slug": "software_ai_analytics", "rating_tier": "A", "ewma_net": 53.9}
    ]
  },
  "pane_timeline": {
    "business_units": [
      {
        "mapping_id": "nvda_dc_scale_2023",
        "unit_label": "Compute & Networking Accelerated Platform",
        "exposure_role": "beneficiary_bottleneck",
        "start": "2023-02-24",
        "end": "2025-02-25",
        "disclosed_at": "2023-02-24",
        "revenue_share": null,
        "mounted_node_ids": ["frontier_model_training_compute_demand", "..."]
      }
    ],
    "claims": [],
    "event_pulses": [
      {
        "date": "2023-05-25",
        "kind": "checkpoint_fact",
        "title": "...",
        "direction": "tailwind",
        "fact_id": "...",
        "checkpoint_id": "2023-06"
      }
    ]
  }
}
```

### 2.3 OHLCV 聚合与 PoT 复权不变量
1. **复权口径明确且不造假**：`quote_history_10y.json` 含 `open/high/low/close/adj_close/volume`；当 `close > 0` 且 `adj_close > 0` 时，按 `ratio = adj_close / close` 对 `open/high/low/close` 等比复权（标注 `adjustment_policy="split_div_adjusted"`），跳过任何 `NaN/Inf/<=0` 坏点而不填 `0`。
2. **周线 / 月线确定性聚合**：
   - `weekly`：按 ISO 周分组，`time` 取该周最后一个真实交易日（确保绝不落在未来周末！），`open=first.open`, `high=max.high`, `low=min.low`, `close=last.close`, `volume=sum.volume`；
   - `monthly`：按 `YYYY-MM` 分组，`time` 取该月最后一个真实交易日，规则同上；
   - `macro_series`（如 `index.ndx`, `index.vix`, `rates.ust_10y`）：严格按 `vintage_date <= as_of` 取 PoT 观测，以 `series_kind="line"` 输出，保留原 `epistemic_domain`（`world` / `market` / `mixed`）徽章。
3. **PoT 防未来函数铁律**：
   - 基本面阶梯曲线必须通过 `modules/causal_ontology/time_contract.py :: align_series_to_grid` 计算，每条记录 `valid_date = period_end_date`、`known_at = effective_first_filing_date`（Lab）或 `filing_date`（Live），`max_age_days=150`；超期标 `is_stale=True`、无数据标 `value=None`（绝不填 `0`）；
   - 业务版图条按 `disclosed_at <= as_of` 过滤，起始点取 `max(effective_from, disclosed_at)`，绝不把未披露分部提前画在时间轴上；
   - 当用户拖动或设定 `as_of` 回放截断点时，顶/中/底三舱同步截断至 `<= as_of`。
4. **安全与离线不变量**：
   - 严禁前端直连 SQL、严禁响应含 `/opt/harness` 绝对路径、严禁泄露 `cycle_eval_*/mapping.json`；
   - `static/vendor/` 仅存经 `VENDOR_MANIFEST.json` 登记且通过 SHA-256 校验的离线 JS，严禁外网 CDN，且 `static_server.py` 对 `vendor/` 跳过 ES import 正则重写防止误改压缩包；
   - `web_console` 全部自研 `.py` 与 `static/js/**/*.js` 继续严格 `< 500L`（`api.py` 维持 `<= 499L`）。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - 时间粒度与 PoT 对齐唯一复用 `modules/causal_ontology/time_contract.py`；
  - 资产形态与复权枚举唯一复用 `modules/causal_ontology/ohlcv_contract.py` & `vocab.py`；
  - Lab 检查点与 12+3 标的池唯一复用 `modules/cycle_lab/config.py`；
  - Live 预期甘特与提交链唯一复用 `modules/logic_vcs/tick.py :: build_bitemporal_horizon_view`。
- **四大认知视角扩展接缝（前端架构演进）**：
  - `app.js` 升级 `parseHashRoute()` 与 `navigateTo(viewId, { subview, query })`，支持统一深链接（如 `#horizon/cockpit?mode=lab&symbol=NVDA&granularity=weekly`、`#horizon/logic`、`#entity/company/NVDA`）；
  - 后续新增 **Graph（双链与因果拓扑）** 与 **Quant（截面量化雷达）** 时，只需各自注册一个 `viewDef` 并读取同一套 URL 上下文参数，零改动现有视图。
- **开源选型核查（`ADR-024`，Owner 已在对话中批准选项 A）**：
  - **选型**：TradingView **`lightweight-charts`**（锁定稳定版 `v4.2.3`，`Apache-2.0` 协议，单文件 standalone bundle 约 `~160 KB` 未压缩 / `~46 KB` gzip）；
  - **对比自研 Canvas/SVG**：K 线蜡烛图、对数坐标、滚轮缩放、触控拖拽、十字准星与 `timeScale().subscribeVisibleLogicalRangeChange` 同步事件均为金融级成熟实现，远优于手写 Canvas，且不依赖 React/Webpack 构建链；
  - **存放与校验**：落盘至 `modules/web_console/static/vendor/lightweight-charts.standalone.production.js` + `VENDOR_MANIFEST.json`（记录版本、协议、SHA-256），不走任何外网 CDN，离线 100% 可用。
- **双轨能力对等核查（`ADR-030`）**：
  - **共享底座**：全部 OHLCV 聚合、PoT 对齐、三舱数据拼装下沉至 `modules/cycle_cockpit/`；
  - **轨道 A（人类前端 `web_console`）**：新增 `cockpit_api.py`（只读 GET `/api/ui/cockpit/catalog` 与 `/api/ui/cockpit/series`）与「时空与周期」双子视图切换（`周期复盘` | `逻辑时空图`）；
  - **轨道 B（外部 AI `mcp_server`）**：本 RFC 为纯只读可视化投影，暂不新增 MCP 工具；未来若外部 AI 需要读取某标的的周期复盘摘要，可直接调用 `modules/cycle_cockpit/` 同一投影函数。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`TimeContract` / `OhlcvBar`** | `modules/causal_ontology/{time_contract,ohlcv_contract,vocab}.py` | 只读复用 | **Slice 1**：直接调用 `align_series_to_grid`、`TIME_GRANULARITIES`、`ADJUSTMENT_POLICIES`，零修改 |
| **`CycleLab` / `MacroSeries` / `IntelHub` / `CycleReasoner`** | `data/_cycle_lab/`, `macro_series.sqlite`, `intel_hub*.sqlite`, `runs/cycle_eval_*`, `modules/cycle_reasoner/packs/` | 只读消费（`?mode=ro`） | **Slice 1**：新增独立 L2 `modules/cycle_cockpit/` 封装全部只读查询，零写盘、零改原表 |
| **`BitemporalHorizonView`** | `modules/logic_vcs/tick.py` | 只读复用（仅 Live 模式） | **Slice 1**：Live 模式下只读调用 `build_bitemporal_horizon_view` 提取 `claims` 甘特与提交点；Lab 模式严格不调用 |
| **隔离门禁** | `scripts/gates/isolation.py` | 校验加固 | **Slice 1**：将 `"cycle_cockpit"` / `"modules.cycle_cockpit"` 加入 `L0_FORBIDDEN_IMPORTS` 与 `L1_FORBIDDEN_IMPORTS` |
| **`WebConsole` 后端与静态服务** | `modules/web_console/{api,horizon_api,static_server}.py` + 新增 `cockpit_api.py` | 新增只读 API + vendor 支持 | **Slice 2**：`api.py` 维持 `<= 499L`（通过轻量转发至 `cockpit_api.py`）；`static_server.py` 对 `vendor/` 跳过 ES import 重写；新增 `static/vendor/lightweight-charts.standalone.production.js` 与 `VENDOR_MANIFEST.json` |
| **`WebConsole` 前端与路由** | `modules/web_console/static/{index.html,styles/*,js/app.js,js/views/horizon_view.js}` + 新增 `js/views/cockpit_view.js`, `js/charts/cockpit_panes.js` | 路由升级 + 三舱 UI | **Slice 2 & 3**：`app.js` 升级带 `?k=v` 参数的深链接路由（100% 兼容 `#horizon` / `#entity/...`）；`horizon_view.js` 顶部增加轻量子视图切换（`周期复盘` \| `逻辑时空图`）；新文件均 `< 450L` |
| **6 个 `locked` 锁区** | `contracts/`, `core_store/`, `sec_ingestor/`, `market_ingestor/`, `metrics_engine/`, `virtual_clock/` | 无 | **明确不触碰** |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：L2 共享只读投影引擎 `modules/cycle_cockpit/`（OHLCV 聚合 + PoT 三舱数据）
- **本步只做什么**：
  - 新建 `modules/cycle_cockpit/{__init__,ohlcv,projection}.py`（纯确定性、0-LLM、全部 `?mode=ro`）：
    - `ohlcv.py`：读取 `quote_history_10y.json`（复权校验、过滤坏点）与 `macro_series.sqlite`（`vintage_date <= as_of`），确定性聚合为 `daily / weekly / monthly` 序列（周/月时间戳锁定为组内最后真实交易日）；
    - `projection.py`：`build_cockpit_catalog(config, mode)`（列出可选宽基/宏观与标的列表）与 `build_cockpit_series(config, ...)`（组装 `pane_price` + `pane_regime` + `pane_timeline` 三舱纯 JSON，经 `align_series_to_grid` 严格 PoT 对齐基本面并保留 `TSM/AVGO/INTC` 数据注释，严禁泄露绝对路径或 `mapping.json`）；
  - 在 `scripts/gates/isolation.py` 禁止 L0/L1 导入 `cycle_cockpit`；
  - 新建 `modules/cycle_cockpit/tests/test_cockpit_projection.py`。
- **允许触碰路径**：`modules/cycle_cockpit/`、`scripts/gates/isolation.py`。
- **反偷懒红线**：严禁在 Lab 模式访问 `04_owner_notes/` 或 `logic_vcs`；严禁把未来财报或未披露业务版图画到 `as_of` 之前；严禁给缺失基本面填 `0`；单文件 `< 450L`。
- **验收标准**：离线单测覆盖日/周/月 OHLCV 聚合精度、拆股复权、未来财报与未来 `vintage_date` 零泄露、Lab 零 `owner_notes` 触碰、Live 甘特拼接、非法 symbol/mode 拒绝与零绝对路径泄露；`scripts/verify.py` 全绿。

### Slice 2：离线 `lightweight-charts` 托管 + Cockpit 只读 API + 深链接路由升级
- **本步只做什么**：
  - 下载并锁定 `lightweight-charts@4.2.3` 离线单文件至 `modules/web_console/static/vendor/lightweight-charts.standalone.production.js`，生成 `VENDOR_MANIFEST.json`（含 SHA-256 与 Apache-2.0 声明），并在 `index.html` 本地加载；
  - 修改 `modules/web_console/static_server.py` 对 `vendor/` 跳过 `_ES_REL_IMPORT_RE` 改写；
  - 新增 `modules/web_console/cockpit_api.py`（`GET /api/ui/cockpit/catalog`、`GET /api/ui/cockpit/series`，严格参数白名单与脱敏报错）并接入路由（保持 `api.py <= 499L`）；
  - 升级 `modules/web_console/static/js/app.js` 支持 `#view/subview?k=v` 通用深链接上下文与 `navigateTo(...)`（100% 兼容 `#horizon` / `#entity/scope/id`）；
  - 扩展 `modules/web_console/tests/test_web_console.py` 校验 `VENDOR_MANIFEST.json` SHA-256 与离线无外联，新增 `modules/web_console/tests/test_cockpit_api.py`。
- **允许触碰路径**：`modules/web_console/`。
- **反偷懒红线**：严禁引用任何外网 CDN；`api.py` 绝不超 499 行；严禁把第三方大文件放进 `static/js/` 破坏自研 `< 500L` 约束。
- **验收标准**：`scripts/verify.py` 100% PASS；`serve_static_asset("vendor/lightweight-charts.standalone.production.js")` 返回 HTTP 200 且字节 SHA-256 与清单一致。

### Slice 3：三舱同轴联动前端（`cockpit_view.js` + `cockpit_panes.js`）+ 「时空与周期」双子视图
- **本步只做什么**：
  - 新增 `modules/web_console/static/js/charts/cockpit_panes.js`（纯渲染层，零 `fetch()`）：
    - 封装顶舱 `lightweight-charts`（K 线 / 收盘线 + 对数/线性坐标 + 可选右侧副轴 PoT 基本面阶梯线）；
    - 用原生 SVG 渲染中舱「主导因子色带（带 `world`/`market` 标记）」与底舱「业务版图条 / 预期甘特 + 事件脉冲」；
    - 订阅顶舱 `timeScale().subscribeVisibleTimeRangeChange` 与 `subscribeCrosshairMove`，实现三舱 X 轴缩放/拖拽/十字准星毫秒级同轴联动！
  - 新增 `modules/web_console/static/js/views/cockpit_view.js`（控制栏：Lab/Live 模式切换、标的/宽基选择器、日/周/月切换、基本面叠加切换、PoT `as_of` 回放日期输入框、右侧证据抽屉 + 一键深链接跳转 `#entity/...`，带 `loadSeq` 防竞态与 `unmount` 销毁图表防内存泄漏）；
  - 轻改 `modules/web_console/static/js/views/horizon_view.js`（顶栏标签升级为「时空与周期」，顶部 2 按钮切换 `周期复盘 (三舱)` | `逻辑时空图 (Horizon)`，原 Horizon 逻辑零改动）。
- **允许触碰路径**：`modules/web_console/static/`。
- **反偷懒红线**：`cockpit_panes.js` 与 `cockpit_view.js` 均 `< 450L`；零 `innerHTML` 未转义插值（强制 `escapeHtml`）；`unmount()` 必须调用 `chart.remove()` 与 `ResizeObserver.disconnect()` 防泄漏；严禁任何买卖建议文案。
- **验收标准**：`scripts/verify.py`（含 JS 词法括号平衡、零 CDN、`< 500L` 检查）全绿；本地实跑验证 `NVDA (Lab)`、`MU (Lab)`、`index.ndx (Macro)` 与 Live 实盘标的（如 `V` / `MU`）接口响应完整且无报错。

### Slice 4（固定收尾）：异脑红队审查、实机双模式验真与 `ADR-037` 归档
- **异脑独立红队审查**：派发干净上下文 `research` 子 Agent 逐行审计：
  - `cycle_cockpit` 是否存在 PoT 未来函数泄露、Lab 越界读生产/笔记、拆股复权/周月聚合边界错漏；
  - `vendor/` 静态安全（SHA-256、离线无外链、目录穿越）；
  - 前端 XSS、`unmount()` 内存泄漏、三舱时间轴同步竞态与 URL 路由兼容性。
- **文档与账本同步**：将 `RFC-012` 标为 `Completed`，新建 `docs/adr/ADR-037-v3-4-cycle-cockpit-and-research-lenses.md` 并追加 `DECISIONS.md`，更新 `ARCHITECTURE.md`（新增模块 #19 `cycle_cockpit` 与 Impact Map）、`docs/BOARD.md`（标定 `3.4 DONE`，保持 `< 12 KB`）。
- **全量门禁与服务生效**：`python3 scripts/verify.py` 100% PASS → 合并 `main` → 删除本地特性分支 → 重启 `harness-mcp` → 实测 `/ui/assets/vendor/lightweight-charts.standalone.production.js` HTTP 200 与 `/api/ui/cockpit/series` 双模式烟雾验证。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **向后兼容**：原有 `#horizon` 链接自动打开「时空与周期」并默认兼容；原 `horizon_view.js` / `horizon_chart.js` 零破坏保留，随时可一键切回纯逻辑时空图。
- **风险与应对**：
  1. **中底 SVG 与 `lightweight-charts` 横坐标像素对齐漂移**：在 Slice 3 中统一使用 `chart.timeScale().timeToCoordinate(dateStr)`（外加可视区首尾时间线性回退）计算中底 SVG 像素 X 坐标，并在 `subscribeVisibleTimeRangeChange` 与 `ResizeObserver` 时重绘，确保缩放/拖拽零错位；
  2. **VPS 内存边界**：新增模块纯只读轻量投影（单次请求 `< 5 MB` 瞬时内存），前端图表计算完全在浏览器端完成，服务端零新增常驻进程，完全满足低内存 VPS 护栏。
- **生产回滚方案**：本 RFC 全程零写盘、零 SQLite 表变更；异常时直接 `git revert` 并 `systemctl restart harness-mcp` 即可秒级无损回滚。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`
- **开源前端依赖审批（`ADR-024`）**：`[x] 同意本地离线内置 lightweight-charts（Apache-2.0，零外网 CDN）`
- **锁区解锁授权（如适用）**：`不适用（本 RFC 零锁区触碰）`
- **补充意见**：2026-12-26 Owner 拍板同意 RFC-012 全量开工，并先修复 `entity:Foundation` 误报、重排 `cycle_eval_8cp --with-ai`。

---

## 8. 结项实测与验收记录（2026-12-26）

- **前置修复**：`45d6135`（`main`）修复 `entity:Foundation` 误报并重排 `tsk_20261226_004817_24e5e0`（`cycle_eval_8cp --with-ai`）。
- **分支提交记录**：`6a4f84f`（S1 `cycle_cockpit` 投影引擎 + `isolation.py` 门禁）、`d7009f9`（S2 离线 `lightweight-charts@4.2.3` + `cockpit_api.py` + 4 视角深链接路由）、`e9cb264`（S3 三舱联动前端与「时空与周期」双子视图）及 Slice 4 红队修复提交。
- **独立红队审查（`41dac159`）已全修**：修复 `build_bitemporal_horizon_view(clock=...)` 与真实字段映射/单股 scope 过滤、修复 `cockpit_panes.js` 逗号运算符运行时 `TypeError`、修复 `rolling_wind_state` 真实列名与 PoT `generated_at` 过滤、修复 `#entity/ticker/` 链接、改进可见区 `logicalToCoordinate` 同步、改用日历年同比匹配与真实月末日期、同步 `time_studio_view` 路由状态并补齐 Live/`rolling_wind_state`/`vintage_date` 单测。
- **门禁与真实数据烟雾验证**：
  - `scripts/verify.py`：**5 项静态门禁 + 21 套件 / 322 单测全 PASS**（`VENDOR_MANIFEST.json` SHA-256 校验通过，零外网 CDN，`FETCH/XHR/WS=False`）；
  - `lab NVDA (weekly)`：`bars=522, bands=8, units=4, pulses=8, abs_leak=False`；
  - `lab index.ndx (daily)`：`bars=2514, bands=8, pulses=8, abs_leak=False`；
  - `live V (weekly)`：`bars=522, bands=1, wind=17, claims=2, pulses=2, abs_leak=False`。
