# RFC-015：模块化声明式活卡片（Live Cards）、天气站市场脉搏与 MCP 双轨协同闭环

- **状态**：`Completed`
- **目标版本（Target Release）**：`v3.6.0`
- **提出日期**：2026-12-26
- **所属里程碑**：V3.6 — 将系统从「静态历史基建 + 死板数据库表单」拉回**实盘持久运行的活研究哨兵与外部 AI 协同闭环**，落地 [RFC-012](RFC-012-v3-4-cycle-cockpit-and-shared-timeline.md) / [ADR-037](../adr/ADR-037-v3-4-cycle-cockpit-and-research-lenses.md) 预留的四大认知视角之 **`Cards`（模块化卡片）**
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`（严格零锁区触碰、零 `contracts/` 修改、零新增第三方依赖）
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-015-live-cards-and-market-pulse`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。待 Owner 审阅并标记 `状态: Approved` 后，再按垂直切片逐片施工。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
1. **高水准人机思考写完即“死”，无人持久值守**：Owner 与外部 AI 聊出的实战计划（如 2026-12-20《一月做空计划》中的跨资产快照、证伪日历与「信号 A/B/C」反应函数；或 2026-11-20「黎曼猜想被 AI 辅助证明 → AI 形式化验证突破 → 网安骨牌链」）目前只能存成孤立 Markdown，底部的 `观察结果` 长期留空，系统既不知道这些窗口和条件的存在，也无法每天对照真实行情与 `intel_hub` 新事实自动追踪。
2. **数据全在库里，却因跨库断联与缺少市场结构基准而“推不下去”**：2026-12-10 至 12-25 期间，生产库 `intel_hub.sqlite` 已抓到 8 条全顺风 AI 攻防事件、`metrics.sqlite` 已录得网安四强暴涨 `+14%..+36%` 且全库 16/20 标的圣诞周缩量，但缺少「跨资产/板块 ETF 天气站」与「异动价格-叙事归因」联动，导致系统无法提前提醒骨牌倒下、也无法承接中短期市场结构与多空脆弱性观察。
3. **前端被表单切碎、外部 AI 掉线**：将投资逻辑拆散进多张数据库表单并索要伪精度字段（如精确到基点的概率），破坏了一页纸可读与可编辑性；外部 AI 经 MCP 需要手动翻十余个细碎接口拼上下文，难以在聊完后“一键把推演结果挂成活组件”。

### 1.2 本次目标（Goals）
- [ ] **G1 天气站跨资产快照与市场脉搏（零锁区扩展 `macro_ingestor`）**：在 `modules/macro_ingestor/catalog.json` 声明式补齐宽基、等权广度、核心板块 ETF、黄金与加密基准日线序列（复用现有 `yahoo_v8` 与 `curl --http2` 429 兜底），由 L2 共享引擎确定性算出「市场结构脉搏与库内多空脆弱性快照」。
- [ ] **G2 声明式活卡片引擎（`L2 modules/live_cards/`）**：借鉴 SillyTavern“聊完直接挂卡片”的高自由度体验，但采用**声明式卡片 Spec（JSON 积木 + 原生 Markdown）+ 安全 AST 白名单表达式求值器（零任意代码执行）**，内置 5 种通用积木（`metric_strip` / `signal_matrix` / `catalyst_timeline` / `domino_tracker` / `live_markdown`），自动完成每日指标求值、信号灯状态、日历倒计时、`intel_hub` 骨牌撞击与 `observation_log` 追加。
- [ ] **G3 双轨对等交互（`ADR-030`）+ K 线复盘舱叠加**：
  - **轨道 B（外部 AI `mcp_server`）**：新增独立插件 `live_cards_tools.py`（4 个高密度工具），支持外部 AI 1 秒拉取卡片语法与可用指标菜单、读取全部活跃卡片实时状态+市场脉搏、聊完直接 `propose_live_card → Owner 确认 → commit_live_card` 挂载上线；
  - **轨道 A（人类前端 `web_console`）**：填补 RFC-012 预留的 `#cards` 认知视角，提供卡片画廊、单卡作战视图、原地编辑 Markdown/参数（点击保存隐式确认直写 + 快照回滚）、一键复制实时快照与归档复盘；
  - **复盘舱联动（`cycle_cockpit`）**：注册只读 `LiveCardsOverlayProvider`（仅 Live 模式），将活跃卡片的价格参考位/区间与关键时间节点投影至 K 线复盘舱。
- [ ] **G4 两张真家伙实弹验收**：以 **样板 1《一月做空计划》**（含跨资产条、信号 A/B/C 活状态灯、12/21–02 证伪日历与每日观察日志）与 **样板 2《AI 形式化验证 → 网安骨牌链》**（含网安 6 股相对大盘强弱、4 张骨牌对接 `intel_hub` 真实事实与自动归因）完成端到端实跑验收。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不做**允许 AI 直接上传/执行任意 Python 或 JavaScript 脚本的插件机制（坚决走声明式 Spec + 安全 AST 白名单，防安全漏洞、运行时崩溃与跨对话不可读）。
- **不做**类似 SillyTavern World Info 的“按对话关键词自动向外部 AI 隐式注入卡片上下文”（已按 Owner 指示记入 [ROADMAP.md](../../ROADMAP.md) Next/Later，本期由外部 AI 显式调用 `get_live_cards`）。
- **不做**低配 TradingView 画线工具、期权链定价/希腊字母计算或任何券商下单执行功能。
- **不做**新的历史回放/本体论/盲测扩张（V3.0–V3.5 历史试验场保持冻结稳定，仅修不扩），不触碰任何 `locked` 锁区或 `contracts/`。
- **不强制**填报伪精度概率字段；系统自动求值、信号灯标签与外部 Overlay 严禁产出任何买卖指令或目标价建议。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 数据结构 / 存储布局 / 契约变更

#### A. 天气站跨资产与板块 ETF 序列（L0 `modules/macro_ingestor/catalog.json`，非锁区）
复用现有 `macro_ingestor` Schema 与 `yahoo_v8` 适配器（底层复用锁区 `market_ingestor.YahooChartClient`），新增以下 `epistemic_domain="market"`、`derivation_stage="observed"`、`tradable=true` 规范序列（保留既有 16 条零改动）：

| `canonical_id` | Yahoo 标的 | `instrument_kind` | 业务用途（市场结构 / 跨资产背离） |
| :--- | :--- | :--- | :--- |
| `index.spx` / `index.rut` / `index.sox` | `^GSPC` / `^RUT` / `^SOX` | `index` | 标普、罗素 2000、费城半导体基准 |
| `etf.spy` / `etf.rsp` | `SPY` / `RSP` | `etf` | 标普市值加权 vs 等权广度剪刀差 |
| `etf.qqq` / `etf.qqqe` | `QQQ` / `QQQE` | `etf` | 纳指 100 加权 vs 等权集中度剪刀差 |
| `etf.iwm` | `IWM` | `etf` | 小盘风险偏好与破位观察锚 |
| `etf.xlk` / `etf.xlp` / `etf.smh` / `etf.cibr` / `etf.igv` | `XLK` / `XLP` / `SMH` / `CIBR` / `IGV` | `etf` | 科技/防御/半导体/网安/软件轮动接棒 |
| `etf.hyg` / `etf.tlt` / `etf.iei` | `HYG` / `TLT` / `IEI` | `etf` | 高收益债、长债与中期限美债跨资产核对 |
| `commodity.gold_spot` | `GC=F` | `futures` | 黄金（附 `proxy_note` 注明 COMEX 期货代理） |
| `crypto.btc_usd` | `BTC-USD` | `spot_benchmark` | 比特币风险偏好温度计 |

> 注：成交量（`Vol5/20`）直接只读解析 `01_raw_vault/_macro/yahoo_v8/` 与 `01_raw_vault/<TICKER>/market/quote_history_10y.json` 中已落盘的 `daily_bars[].volume`，无需改写 `macro_series.sqlite` 表结构。

#### B. 声明式活卡片存储布局（L2 `data/04_owner_notes/_live_cards/`）
归属 L2 Owner Notes 隐私域（目录权限 `0o750`，文件权限 `0o600`，文件锁 + 原子写）：
```text
data/04_owner_notes/_live_cards/
├── .cards.lock                     # 进程级排他锁
├── cards/<card_id>.json            # 正式挂载的声明式卡片 Spec（唯一真相源）
├── history/<card_id>_<ts>_<src>.json # 每次变更前自动留存的不可变快照（支持一键回滚）
├── _proposals/<proposal_id>.json   # 外部 AI 两段式提交的待审批草案
└── _runtime/<card_id>_state.json   # 机器每日自动求值状态与 observation_log（与定义解耦）
```

#### C. 活卡片终局 Schema（`schema_version: "1.0.0"`，唯一定义于 `modules/live_cards/models.py`）

| 顶层字段 | 类型 | 必填与语义说明 |
| :--- | :--- | :--- |
| `schema_version` | `str` | 固定 `"1.0.0"`（预留升级演进字段） |
| `card_id` | `str` | 小写字母/数字/连字符/下划线（`^[a-z0-9][a-z0-9_-]{1,63}$`），如 `jan_2027_short_playbook` |
| `title` | `str` | 卡片标题（≤ 80 字） |
| `card_kind` | 枚举 | `CARD_KINDS`: `tactical_playbook`（战术剧本）/ `domino_chain`（科技或行业骨牌链）/ `sector_attribution`（价格-叙事归因）/ `thesis_watchlist`（主题观察板） |
| `status` | 枚举 | `CARD_STATUSES`: `active`（每日自动刷新）/ `paused`（暂停刷新）/ `archived`（复盘归档，只读终态） |
| `horizon_window` | `object` | `{"start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD" \| null, "label": "如 2026-12 ~ 2027-02"}` |
| `linked_entities` | `object` | `{"tickers": ["FTNT", ...], "themes": ["Theme:..."], "series": ["index.vix", "etf.iwm", ...]}` |
| `widgets` | `list[Widget]` | 有序声明式积木数组（1..12 个），每种积木 `type` 必须属于 5 种内置类型（见下表） |
| `chart_projection` | `object \| null` | 可选 K 线叠加投影声明：`{"symbols": [...], "price_levels": [...], "price_zones": [...], "project_catalysts": true, "project_dominoes": true}` |
| `markdown_body` | `str` | 原生 Markdown 正文（核心结论、逻辑推导、策略笔记、`见TV` 备注等），人类可随时完整编辑 |
| `revision` | `int` | 单调递增修订号（乐观并发防覆盖） |
| `created_at` / `updated_at` | `str` | ISO-8601 UTC 时间戳（由注入的 `ResearchClock` 生成） |
| `updated_by` | `str` | `"owner_webui"` / `"mcp_commit"` / `"cli"` |

**5 种内置声明式积木（`WIDGET_TYPES`）与安全表达式契约**：

1. **`metric_strip`（实时指标与背离条）**：
   - `items`: `[{"alias": "vix", "ref": "macro:index.vix", "label": "VIX", "windows": ["1d", "5d", "20d"], "format": "number|pct|price", "highlight_expr": "vix < 17"}]`
   - 支持引用前缀：`macro:<canonical_id>`、`ticker:<TICKER>:price`、`ticker:<TICKER>:ret_5d|ret_10d|ret_20d|vol_ratio_5_20|vs_ma20|vs_52h|ev_sales_pctile|ev_ebitda_pctile|fcf_yield_ex_sbc|net_buyback_yield|roic`、`spread:<refA>-<refB>`（如 `spread:macro:etf.qqq:ret_5d-macro:etf.qqqe:ret_5d` 算等权广度剪刀差！）。
2. **`signal_matrix`（条件反应函数 / 状态灯）**：
   - `signals`: `[{"signal_id": "sig_a", "label": "信号 A（继续观望）", "tone": "neutral|watch|alert", "description": "...", "conditions": [{"label": "VIX 处于低波区 (<17)", "expr": "vix < 17"}, ...], "trigger_mode": "all|any|at_least", "min_hits": 2}]`
   - **安全 AST 求值器（`modules/live_cards/expr_eval.py`）**：严格基于 `ast.parse(..., mode="eval")` 白名单节点（仅允许 `Name`、`Constant(int|float|bool)`、`UnaryOp(+/-/not)`、`BinOp(+/-/*/ /)`、`BoolOp(and/or)`、`Compare(<,<=,>,>=,==,!=)`），拒绝任何属性访问、函数调用、下标或字符串拼接；任一引用指标缺失/为 `None` 时返回 `unverified`（灰灯）并列出缺失变量名，**绝不填 `0` 或抛异常静默失败**。
3. **`catalyst_timeline`（证伪与催化日历）**：
   - `events`: `[{"event_id": "...", "start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD" | null, "title": "...", "bull_case": "...", "falsification_trigger": "...", "linked_symbols": [...]}]`
   - 运行时自动计算相对 `as_of` 的状态（`past` / `active_window` / `upcoming`）与倒计时 `T-N 天`。
4. **`domino_tracker`（骨牌 / 科技事件链追踪）**：
   - `origin_event`: `{"date": "YYYY-MM-DD", "title": "...", "mechanism": "..."}`
   - `dominoes`: `[{"domino_id": "d1", "order": 1, "title": "...", "expected_evidence": "...", "match_hints": {"tracks": ["enterprise_cybersecurity"], "tickers": ["FTNT", "PANW", "COIN"], "keywords": ["cyber", "exploit", "agent"]}, "status": "pending|approaching|confirmed|invalidated", "manual_override": false}]`
   - 运行时优先由确定性预筛从 `intel_hub.sqlite`（`atomic_facts`）与 `03_curated_kb/*/event_inbox.jsonl` 拉出新事实候选；启用 `--with-ai` 时调用 L2 语义撞击器（**强制 `privacy_scope="private"`**）评估是否命中，写入 `_runtime` 的 `matched_facts`（仅存真实 `fact_id` + 摘录 + 日期 + 出处），**绝不绕过 Owner 直接改写 `manual_override=true` 的人工终判**。
5. **`live_markdown`（自动观察日志附加区）**：
   - `auto_log_enabled`: `bool`（开启后每次刷新按 `as_of_date` 去重生成一条紧凑客观进展摘要写入 `_runtime/<card_id>_state.json::observation_log`，绝不破坏用户手写的 `markdown_body`；前端与 MCP 均无缝合并展示）。

#### D. 运行时状态文件（`_runtime/<card_id>_state.json`）
- 保存 `card_revision`、`evaluated_at`、`as_of_date`、`metrics_resolved`（含 `obs_date`/`freshness_warning`）、`signals_eval`（每条信号命中数、灯色与逐项布尔结果）、`catalysts_eval`（倒计时与当前活跃窗）、`dominoes_eval`（新命中 `fact_id` 列表与 `price_narrative_attribution` 异动归因摘要）、`observation_log`（按日期倒序，保留最近 90 条）与 `llm_usage`。

### 2.2 系统不变量（Invariants，任何 Slice 绝不可打破）
1. **隔离与时钟不变量（`ADR-011` / `ADR-028`）**：
   - `modules/live_cards/` 归属 **L2**，**严禁被任何 L0/L1 模块导入**（同步写入 `scripts/gates/isolation.py` 的 `L0_FORBIDDEN_IMPORTS` 与 `L1_FORBIDDEN_IMPORTS`）；
   - `modules/live_cards/` 严禁裸调墙钟（纳入 `scripts/gates/isolation.py` 的 `CLOCK-ISO` 检查），全部业务日期与时间戳经 `ResearchClock` 注入；`VIRTUAL` 时钟模式下**硬阻断**写入生产 `04_owner_notes/_live_cards/`；
   - `domino_matcher` 传入了 Owner 私有卡片骨牌文本，**强制锁定 `privacy_scope="private"`**（硬阻断 `google_free` 免费层，遵守 `PROMPT_ENGINEERING.md` 铁律三）。
2. **数据真实性与反幻觉不变量**：
   - 任何缺失行情/指标统一表达为 `null` / `unverified`（附显性原因），严禁默认补 `0`；
   - `domino_matcher` 输出必过 **「删说明测试」+ 双字段交叉对账（`match_verdict` + `expected_light`）+ `fact_id` 候选白名单**；单条二级媒体 RSS 上限截断为 `approaching`（黄灯提醒），不得单凭一条媒体标题标为 `confirmed` 终态；
   - **严禁在 Prompt 或代码预过滤正则中硬编码具体历史案例名**（如“黎曼猜想”“Coinbase”“ANT”仅存在于用户挂载的具体卡片 JSON 数据里，绝不写进 `modules/live_cards/` 源码或 System Prompt，严守 `PROMPT_ENGINEERING.md` 铁律六）。
3. **合规与无买卖指令不变量**：
   - 系统自动生成的信号灯标签、归因摘要、观察日志与外部 Overlay 严禁输出买卖指令、仓位建议或目标价；`chart_projection` 复用 `cycle_cockpit/overlays.py` 的买卖词拦截与 `market`/`mixed` 域限制。
4. **零破坏向后兼容**：
   - 存量 20+ 标的、9 主题、`logic_vcs.sqlite`、`forward_ledger` 与 `_cycle_lab` 100% 零改动、零迁移风险；`_live_cards/` 目录按需自动初始化，无卡片时全部接口返回空列表且前端呈现友好引导空态。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）声明**：
  - 活卡片全部受控枚举（`CARD_KINDS`、`CARD_STATUSES`、`WIDGET_TYPES`、`SIGNAL_TONES`、`DOMINO_STATUSES`、`CARD_SCHEMA_VERSION`）与合法指标引用前缀统一定义在 `modules/live_cards/models.py`，后端校验器、`mcp_server` Schema 导出与前端均通过该 SSOT 或其 API 获取，严禁多处手抄白名单；
  - 天气站序列清单继续以 `modules/macro_ingestor/catalog.json` 为唯一事实源。
- **扩展接缝（Extension Seams）**：
  - **数据源解析器注册表（`MetricSourceResolver`）**：抽象按前缀分发（`macro:` / `ticker:` / `spread:`），未来新增自定义因子或外部数据源只需注册新解析器，严禁在求值主循环写死 `if/elif`；
  - **积木求值器与渲染器注册表**：后端 `WIDGET_EVALUATORS[widget_type]` 与前端 `WIDGET_RENDERERS[widget_type]` 均按字典注册表分发，未来扩展第 6/7 种积木无需改核心引擎；
  - **K 线叠加投影提供者（`LiveCardsOverlayProvider`）**：直接实现 `modules/cycle_cockpit/overlays.py` 的 `CockpitOverlayProvider` 协议并注册至 `default_overlay_registry()`，不侵入 `cycle_cockpit/projection.py` 主逻辑；
  - **World Info 动态注入扩展缝（预留，本期不实现）**：卡片顶层已保留 `linked_entities`（`tickers` / `themes` / `series`）与 `status`，未来做自动上下文注入时可直接按 `linked_entities` 索引，无需改 Schema。
- **模块落位原则**：
  - 全部核心领域逻辑落入独立新模块 `modules/live_cards/`（单文件均控制在 `<= 450` 行），拆分为：`models.py`、`expr_eval.py`、`store.py`、`market_pulse.py`、`evaluator.py`、`domino_matcher.py`、`overlay_provider.py`、`__main__.py`；
  - 前端新增 `modules/web_console/cards_api.py` 与 `static/js/views/{cards_view,card_widgets}.js` + `static/styles/cards_view.css`；
  - MCP 新增 `modules/mcp_server/live_cards_tools.py`；
  - **严禁向历史 `>800L` 大文件**（`briefing.py`、`web_ui.py`、`entity_view.js` 等）新增业务域逻辑。
- **开源选型核查（善用开源，不重复造轮子）**：
  - 安全表达式求值：Python 标准库 `ast`（零依赖、零内存开销、完全离线、100% 可控白名单），优于引入 `simpleeval` / `asteval` 等外部包（避免供应链与锁版本审批负担）；
  - 前端卡片与 Markdown 展示：复用仓库现有零构建原生 ES Modules 架构与已锁定的离线 `klinecharts@9.8.12`；Markdown 渲染采用极简安全纯文本转义子集（支持标题/列表/表格/加粗/代码/内链，彻底隔离原始 HTML 防 XSS），无需引入 `marked`/`DOMPurify` 等前端依赖；
  - 跨资产日线采集：直接复用已验收的 `macro_ingestor` + `YahooChartClient`（自带 `curl --http2` 429 兜底）。
- **双轨能力对等核查（`ADR-030` 必答）**：
  - **共享底座**：`modules/live_cards/` 承载全部 Schema 校验、安全表达式求值、磁盘锁/原子写/快照回滚、提案生命周期、市场结构脉搏计算与骨牌撞击逻辑；
  - **轨道 A（人类前端 `web_console`）**：`#cards` 视角支持浏览画廊、查看 5 积木实时面板、点击编辑 Markdown 与卡片配置（点保存即隐式确认直写并自动留存 `history/` 快照，支持一键回滚与归档）、手动触发单卡刷新与一键复制实时快照；
  - **轨道 B（外部 AI `mcp_server`）**：`live_cards_tools.py` 提供完全对等的 4 个工具——`get_live_card_schema`（查语法与可用指标菜单）、`get_live_cards`（读全部/指定卡片 + 最新求值状态 + 市场脉搏摘要）、`propose_live_card`（提交新增/修改/归档草案，强制全量校验）、`commit_live_card`（须 Owner 明确确认后原子落盘并立即执行首轮求值），写操作严格走两段式确认与快照留痕。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 | 消费者文件 / 模块 | 影响类型（读/写/校验/Prompt/UI） | 本 RFC 处理方案（对应哪个 Slice） |
| :--- | :--- | :--- | :--- |
| **`MacroSeries`** | `modules/macro_ingestor/catalog.json` | 配置扩展（只增不改） | **Slice 1**：新增 18 条 `market` 域宽基/等权/板块 ETF/黄金/加密日线序列（总计 34 条），既有 16 条零改动 |
| **`MacroSeries`** | `modules/intel_hub/macro_bridge.py`、`modules/logic_vcs/rule_evaluator.py` | 只读消费 | **无需修改**：`macro_bridge` 按白名单/领域过滤且 `world_only` 自动忽略 `market` 序列；`rule_evaluator` 按显式 `series_key` 查库，新增序列零干扰 |
| **`LiveCard` / `MarketPulse`**（新增核心实体） | `modules/live_cards/*` | 新建 L2 共享底座（读/写/校验/Prompt） | **Slice 1 & Slice 2**：建立终局 Schema、AST 求值器、存储与提案、市场脉搏、骨牌撞击器与异动归因 |
| **`LiveCard`（隔离门禁）** | `scripts/gates/isolation.py` | AST 架构隔离校验 | **Slice 1**：将 `live_cards` / `modules.live_cards` 加入 `L0_FORBIDDEN_IMPORTS`、`L1_FORBIDDEN_IMPORTS` 与 `CLOCK-ISO` 裸墙钟检查集合 |
| **`Pipelines` / `TaskScheduler`** | `modules/pipelines/{registry,runner}.py` | 注册新管线与执行入口 | **Slice 2**：注册 `live_cards_refresh`（支持 `--with-ai` / `--dry-run` / `apply`），并允许挂入定时调度表与 `daily_patrol` 可选尾步 |
| **`MCP ToolRegistry`** | `modules/mcp_server/{live_cards_tools.py,tools/registry.py}` | 轨道 B 工具注册 | **Slice 3**：新增 `live_cards_tools.py`（4 工具）并接入 `_TOOL_GROUPS`，既有工具顺序与签名零变动 |
| **`CycleCockpit` Overlays** | `modules/cycle_cockpit/overlays.py`（及 `projection.py` 轻量透传） | 只读 Overlay Provider 注册 | **Slice 3**：新增 `LiveCardsOverlayProvider` 注册进 `default_overlay_registry()`（仅 `mode="live"` 生效，Lab 硬隔离返回空），支持日期标记透传 |
| **`WebConsole`（4-Lens 路由）** | `modules/web_console/{api.py,cards_api.py}`、`static/js/app.js`、`static/js/views/{cards_view,card_widgets}.js`、`static/styles/cards_view.css` | 轨道 A 路由、只读/直写 API 与 `#cards` 视图 | **Slice 4**：在 `api.py` 增加 `/api/ui/cards*` 分发至独立 `cards_api.py`（复用现有 401 鉴权 + POST CSRF），在 `app.js` 注册 `#cards` 视角 |
| **`WebConsole`（既有视图）** | `dashboard_view.js`、`entity_view.js`、`time_studio_view.js`、`cockpit_view.js`、`forward_ledger_view.js` | 既有视图零回归 | **无需修改业务写逻辑**：仅验证深链接 `#cards` 与 `#horizon/cockpit` 互相跳转无回归 |
| **`Governance Docs`** | `ARCHITECTURE.md`、`ROADMAP.md`、`docs/BOARD.md`、`DECISIONS.md`、`docs/adr/ADR-040-*.md` | 治理文档同步 | **Slice 5**：补充 `live_cards` 模块状态与 Impact Map、更新看板与路线图聚焦、归档 `ADR-040` |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：天气站跨资产扩容 + `live_cards` 核心底座、安全表达式引擎与市场脉搏（纯 0-LLM）
- **本步只做什么**：
  1. 在 `modules/macro_ingestor/catalog.json` 追加 18 条天气站跨资产/ETF 序列（运行一次 `macro_ingestor sync` 验证 Yahoo 429 兜底与实库入库）；
  2. 新建 `modules/live_cards/{__init__,models,expr_eval,store,market_pulse,evaluator,__main__}.py`：
     - 终局 Schema 校验、两段式提案/提交/人类直写/历史回滚；
     - 纯 AST 白名单安全表达式引擎（零 `eval`）；
     - 确定性 `market_pulse`（宽基/等权剪刀差 `SPY-RSP` / `QQQ-QQQE`、板块轮动排序、量比 `Vol5/20`、VIX vs 10Y/HY OAS 背离、库内 20 标的相对 `NDX` 强弱与多空脆弱性画像）；
     - 确定性卡片求值器（完整求值 `metric_strip`、`signal_matrix`、`catalyst_timeline` 与 `live_markdown` 客观日志追加；`domino_tracker` 完成 0-Token 确定性预筛骨架）；
  3. 将 `live_cards` 纳入 `scripts/gates/isolation.py` 的 L0/L1 禁区与裸墙钟禁区。
- **允许触碰路径**：`modules/macro_ingestor/catalog.json`、`modules/live_cards/`、`scripts/gates/isolation.py`
- **反偷懒红线**：
  - 严禁使用 `eval()` / `exec()` / `compile()` 动态执行表达式；
  - 严禁把缺失指标静默当作 `0.0` 求值，必须返回 `unverified` 并记录缺失变量；
  - 严禁在 `live_cards` 中裸调 `datetime.now()` / `date.today()`，必须注入 `ResearchClock` 且 `VIRTUAL` 模式禁写生产；
  - 严禁对 18 条新序列省略 `epistemic_domain` / `instrument_kind` 本体元数据。
- **验收标准**：
  - 离线单测覆盖：合法卡片创建/修改/回滚、AST 表达式正常求值 + 恶意注入拦截（`__import__`/属性访问/除零）+ 缺失变量 `unverified` + `VIRTUAL` 时钟写阻断 + `market_pulse` 正常与缺数据降级；
  - 真实库实跑 `python3 -m modules.live_cards pulse` 能输出真实 2026-12 跨资产快照、广度剪刀差与库内多空脆弱性画像。

### Slice 2：骨牌自动撞击器、价格-叙事异动归因与 `pipelines` 定时刷新接入
- **本步只做什么**：
  1. 新增 `modules/live_cards/domino_matcher.py`：
     - 0-Token 确定性前置漏斗（按 `match_hints` 赛道/标的/关键词、时间窗与已判定 `fact_id` 跳过机制，从 `intel_hub.sqlite` 与 `03_curated_kb/*/event_inbox.jsonl` 缩圈候选事实）；
     - L2 语义撞击与价格-叙事归因摘要（经 `LlmClient` 路由，**强制 `privacy_scope="private"`**；采用过「删说明测试」的直觉字段 `match_verdict` + `expected_light` 双字段交叉对账 + 候选 `fact_id` 白名单 + `--dry-run` 落 `runs/` + 0-LLM `apply`；单条二级媒体 RSS 上限截断为 `approaching`）；
     - 结合 L0 财报日历排除法（近 14 天有无新财报）与相对 `NDX` 超额收益，自动合成「价格-叙事归因摘要」写入 `_runtime`；
  2. 在 `modules/pipelines/{registry,runner}.py` 注册 `live_cards_refresh` 管线（默认 0-LLM 快速刷新，可选 `with_ai=True` 启用骨牌撞击），接入现有调度器单并发锁与运行历史。
- **允许触碰路径**：`modules/live_cards/`、`modules/pipelines/{registry,runner}.py`、`modules/pipelines/tests/`
- **反偷懒红线**：
  - 严禁在 System Prompt 或预过滤正则中写入任何具体真实案例词（静态反泄露单测强制拦截）；
  - 严禁以 `privacy_scope="public"` 调用含 Owner 骨牌文本的 LLM；
  - 严禁绕过双字段交叉对账或接受候选集合外的幻觉 `fact_id`；
  - 严禁自动覆写 `manual_override=true` 的人工骨牌终判。
- **验收标准**：
  - 离线单测覆盖（Mock `LlmClient`）：正常骨牌命中、极性/灯色对账冲突拒收、幻觉 `fact_id` 拦截、二级媒体上限截断、`privacy_scope=="private"` 断言、静态反泄露断言与 `pipelines` 执行测试；
  - 用真实 `intel_hub.sqlite`（2026-12-21..25 的 8 条 AI 网安事实）对样板 2 跑 `--dry-run`，验证可准确命中骨牌 1–3 并引用真实 `fact_id`。

### Slice 3：外部 AI MCP 工具组（轨道 B）+ K 线复盘舱 Overlay 投影
- **本步只做什么**：
  1. 新增 `modules/mcp_server/live_cards_tools.py` 并注册至 `modules/mcp_server/tools/registry.py`，暴露 4 个工具：
     - `get_live_card_schema`（返回 5 种积木语法 + 系统动态发现的可用 `macro:`/`ticker:`/`tracks` 菜单）；
     - `get_live_cards`（读取活跃/归档卡片全文、最新求值状态、骨牌命中证据与可选 `include_market_pulse=true` 全局市场结构脉搏）；
     - `propose_live_card`（校验草案并写 `_proposals/`，返回 diff 预览与模拟首轮求值预览，不写正式卡片）；
     - `commit_live_card`（核验 Owner 明确确认后原子挂载/更新/归档，留存 `history/` 快照并立即求值）；
  2. 新增 `modules/live_cards/overlay_provider.py`（实现 `CockpitOverlayProvider`），注册至 `modules/cycle_cockpit/overlays.py::default_overlay_registry()`，仅在 `mode="live"` 下将活跃卡片的参考位/区间带投影至 K 线复盘舱（`mode="lab"` 严格零触碰；`project_catalysts`/`project_dominoes` 预留字段待 Overlay 日期标记契约扩展）。
- **允许触碰路径**：`modules/mcp_server/{live_cards_tools.py,tools/registry.py,tests/}`、`modules/live_cards/overlay_provider.py`、`modules/cycle_cockpit/{overlays.py,tests/}`
- **反偷懒红线**：
  - `propose_live_card` 严禁直接修改正式卡片；`commit_live_card` 严禁跳过确认与快照备份；
  - `LiveCardsOverlayProvider` 严禁在 `mode="lab"` 读取任何生产 `_live_cards/` 文件，且必须通过既有 `validate_and_filter_overlays`（PoT 截断 + 禁用买卖指令词）。
- **验收标准**：
  - 离线单测覆盖：MCP 4 工具完整契约、非法表达式/越权写入/未确认提交拦截、Lab 模式零泄露与 Live 模式正确投影。

### Slice 4：人类前端 `#cards` 认知视角（轨道 A）+ 两张真家伙实弹挂载验真
- **本步只做什么**：
  1. 新增 `modules/web_console/cards_api.py` 并在 `modules/web_console/api.py` 挂接 `/api/ui/cards*`（GET 画廊/单卡/脉搏/Schema，POST 直写保存/回滚/归档/刷新/审批外部提案，全部复用既有 401 鉴权与 POST CSRF）；
  2. 新增 `modules/web_console/static/js/views/{cards_view,card_widgets}.js` 与 `static/styles/cards_view.css`，在 `app.js` 注册 `#cards` 视图：
     - 顶部「今日市场结构脉搏条」+ 卡片画廊（按信号灯状态与最近骨牌异动置顶）；
     - 单卡全屏作战视图（5 种积木清晰排版 + 右侧/底部原文 Markdown 与阈值原地编辑，点击保存直写并刷新 + 一键「复制实时快照给外部 AI」+ 历史快照一键回滚 + 一键跳转 `#horizon/cockpit` K 线叠加视图）；
  3. 通过正式 CLI/提案通道实弹挂载 2 张验收样板卡片（经 Owner 确认后落盘）：
     - 样板 1：`jan_2027_short_playbook`（《一月做空计划》）；
     - 样板 2：`ai_formal_verification_cybersec_chain`（《AI 形式化验证 → 网安骨牌链》）；
     重启 `harness-mcp` 服务并实测 `/api/ui/cards`、MCP 工具调用与 K 线叠加端到端跑通。
- **允许触碰路径**：`modules/web_console/{api.py,cards_api.py,tests/}`、`modules/web_console/static/{js/app.js,js/views/cards_view.js,js/views/card_widgets.js,styles/cards_view.css}`
- **反偷懒红线**：
  - 严禁在 `cards_api.py` 直连 SQLite 或复制 `modules/live_cards/` 业务逻辑（必须全部走共享底座接口）；
  - 前端渲染 Markdown 必须严格 HTML 转义防 XSS，严禁引入外网 CDN 或裸 `innerHTML` 渲染未转义用户输入；
  - 严禁膨胀任何 `>800L` 旧文件。
- **验收标准**：
  - API 与前端结构单测全绿（含 CSRF、401、XSS 转义与直写快照回滚测试）；
  - 真实浏览器访问 `#cards` 清晰展示两张真家伙卡片的实时指标、信号 A/B/C 状态灯、倒计时日历、骨牌命中证据与自动观察日志，且可顺滑原地编辑并即时重算。

### Slice 5（固定收尾）：异脑红队审查、收口、文档同步与里程碑归档
- **异脑红队审查**：派发干净上下文的只读 `research` 子 Agent 对照本 RFC + `ARCHITECTURE.md` Impact Map + `PROMPT_ENGINEERING.md` + 全量 `git diff` 逐项审查，修复全部 HIGH/MED 问题。
- **删除退场旧代码**：检查各切片无过渡胶水与未用死代码。
- **文档与账本同步**：
  - 更新 `ARCHITECTURE.md`（模块状态表新增 `live_cards`，Impact Map 新增 `LiveCard / MarketPulse` 行并更新 `MacroSeries`/`CycleCockpit`/`WebConsole` 消费者）；
  - 更新 `ROADMAP.md`（明确 V3.6 实盘活系统主线与暂缓的历史试验场边界）与 `docs/BOARD.md`；
  - 新建 `docs/adr/ADR-040-live-cards-and-market-pulse.md` 并在 `DECISIONS.md` 追加索引。
- **全量门禁与上线**：运行 `python3 scripts/verify.py` 100% 通过 + 黄金样本 `V`/`MU`/`ORCL` 零回归核验 + 重启 `harness-mcp` 验活 + 合入 `main` 并打 `v3.6.0` Tag。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径退场时间点**：本特性为增量新域（补齐 RFC-012 预留的 `#cards` 视角），不替代既有 `logic_vcs` / `forward_ledger` / `04_owner_notes/*.md`，无双轨僵尸代码遗留；若未来验证活卡片体验全面优于旧 `forward_ledger` 表单，再另行评估迁移。
- **生产回滚方案**：
  - 所有活卡片数据完全隔离在独立子目录 `data/04_owner_notes/_live_cards/`，不修改 `metrics.sqlite` 或 `logic_vcs.sqlite` 表结构；
  - `macro_series.sqlite` 为只追加（append-only）观测库，新增 18 条序列与既有 16 条主键隔离；
  - 若需回滚，直接 `git revert` 对应提交并重启 `harness-mcp` 即可 100% 无损恢复至 `v3.5.0`。
- **主机资源评估**：
  - **零新增常驻进程**（复用 `harness-mcp.service` 与既有 `harness-tracker.timer` 15m 单并发调度器）；
  - **零新增第三方依赖**，内存增量极小（单次刷新串行读取 JSON/SQLite，远低于 `MemoryMax=512M` 红线）；
  - 18 条新 Yahoo 日线序列由既有单并发 `macro_ingestor` 串行拉取并带 `curl --http2` 429 兜底，不触发并发抓取风险。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`（`2026-12-26`）
- **锁区解锁授权（如适用）**：`不适用（本 RFC 严格零锁区触碰）`
- **补充意见**：
