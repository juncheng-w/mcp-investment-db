# RFC-008：V3.2 非标情报滚动动量引擎、多源补齐、匿名盲测与实盘接入

- **状态**：`Approved/In Progress`
- **目标版本（Target Release）**：`v3.2.0`
- **提出日期**：2026-12-25
- **所属里程碑**：V3.0 阶段 — `3.2` 情报时间序列、信源生态与脱敏盲测底座
- **是否涉及 `locked` 锁区或 `contracts/`**：`否`
- **允许解锁路径**：`无`
- **计划开发分支**：`feat/rfc-008-intel-v3-2`

> **填写铁律**：本阶段**只做宽设计，不写业务代码**。所有新增能力严守 `ADR-011`（L1 盲审隔离）与 [PROMPT_ENGINEERING.md](../PROMPT_ENGINEERING.md) 铁律六（只提炼抽象规则、零具体案例泄露、先冻结后闭卷 OOS 验真）。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
V3.1.3 已在 `main` 落地时代中性 13 底层赛道 + 6 外生雷达 + `emerging_unclassified` 逃生舱，并在 `2020-03` / `2021-11` / `2024-06` 三个严格闭卷月份验证了基础泛化能力。但距离“可稳定跑通 2017–2026 全周期历史回测 + 2026 实盘日更”仍有 5 个明确缺口：
1. **单月截面无趋势记忆（红队 #6）**：每个 30 天窗口相互独立，跨季度的利率紧缩、CapEx 周期或产业扩散一旦在某个月报道减少就会瞬间归零，而单月偶发事件则引发评级剧烈跳变。
2. **信源仍偏科技媒体**：现有 6 路适配器覆盖极客/科技媒体与美国联邦法规，但缺少**一级市场机构大额融资官方备案（`SEC Form D`）**与**商业化前夜的硬科技论文突破（`OpenAlex`）**，对非硅谷赛道（能源/生物医药/工业硬件）覆盖偏薄。
3. **V3.1.3 闭卷暴露的 4 项工程瑕疵**：
   - `macro_bridge.py` 在“低通胀 + 高波恐慌”窗口（如低 Core PCE 叠加高 VIX 与股指大跌）仍输出 `"inflation & volatility"` 文案，且缺少观测数据过期守卫；
   - 保守锚点去重对跨源同金额大额融资/并购仍有少量漏并；
   - LLM 输出边界枚举 `headwind_fade` 未通过“删说明测试”（字面易被误读为“逆风消退”）；
   - `emerging_theme_tag` 自由标签容易碎片化（同一大事件拆出多个同义 `Early` 单源标签），缺少轻量的归并/晋升台账。
4. **缺少可复用的“实体+年份双向匿名脱敏盲测器”**：后续做连续周期复盘和 V3.3 产业链瓶颈推演时，必须证明系统不是靠 LLM 内部记忆猜出历史赢家，而是凭当期客观证据推演。
5. **实盘尚未接入每日管线**：目前 `intel_hub` 仅在隔离实验库手工运行，尚未以只读/隔离方式并入 `modules/pipelines/` 支持 2026 实盘日更。

### 1.2 本次目标（Goals）
- [ ] **清零 V3.1.3 闭卷瑕疵**：修复 `macro_bridge` 动态体制文案与新鲜度守卫；在 LLM 边界替换 `headwind_fade`（过删说明测试）；补强跨源“核心实体 + 同金额量级”精确去重；建立 `emerging_theme_registry` 支持人工别名归并与审阅。
- [ ] **落地连续多月 EWMA 滚动动量引擎（`rolling.py`）**：支持按月连续步进计算指数衰减平滑分、动量变化斜率与连续高评级月数，并在隔离实验库跑通连续 12 个月（如 `2022-07..2023-06`）验真。
- [ ] **补接 2 路免月费非硅谷结构化信源**：`sec_form_d`（仅拉取大额机构融资/基金备案）与 `openalex`（按高被引/高增速前沿论文聚类），保持零第三方依赖与严格 PoT。
- [ ] **构建实体+年份双向匿名脱敏盲测编译器（`blind_eval.py`）**：将公司/产品/Ticker/年份确定性映射为匿名代号并配硬泄露扫描器，支持对任意历史窗口跑“原名 vs 匿名”双轨一致性体检。
- [ ] **接入 `pipelines` 实盘日更（`intel_daily`）**：将公开情报采集、抽取与滚动评级注册为共享管线写入 `data/03_curated_kb/intel_hub.sqlite`，严守 L1 隔离与低内存边界。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **不做**自动宣布“主线”或输出买卖/仓位建议（评级仅作人类 Owner 决策参考）。
- **不做** V3.3 的公司分时点「逻辑业务版图」与无公司名产业链物理瓶颈图谱（仅为其提供脱敏器与滚动情报底座）。
- **不做** V3.4 的 K 线 + 甘特图 + 因子色带前端可视化（V3.2 仅通过现有「管线中心」触发与查看报告投影）。
- **不接入**付费新闻 API（如 Bloomberg/Factiva），**不解锁**任何 `locked` 锁区模块，**不引入**重型第三方依赖。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

> **防局部最优条款**：所有新增表与字段均按终局形态一次落定在 `modules/intel_hub/schema.py`，保持与现有 `raw_intel_items` / `atomic_facts` / `wind_snapshots` 向后兼容（`CREATE TABLE IF NOT EXISTS`），无需推倒重建旧表。

### 2.1 数据结构 / 存储布局 / 契约变更
- **存储位置与归属层级**：L1 盲审层
  - 历史实验模式（`--mode lab`）：`data/_cycle_lab/intel_hub_v32.sqlite`（物理隔离，绝不触碰生产库）；
  - 实盘模式（`--mode live`）：`data/03_curated_kb/intel_hub.sqlite`（L1 公开情报区，严禁写入 `04_owner_notes/`）。
- **新增表 1：`rolling_wind_state`（连续多月 EWMA 滚动动量状态表）**

| 字段名 | 类型 | 语义与约束 |
| :--- | :--- | :--- |
| `as_of_month` | `TEXT` (`YYYY-MM`) | 主键之一；按月自然日末端作为 PoT 锚点 |
| `entity_layer` | `TEXT` (`track` / `exogenous`) | 主键之一 |
| `wind_slug` | `TEXT` | 主键之一 |
| `decay_alpha` | `REAL` | 当月权重（默认 `0.65`，前月延续 `0.35`） |
| `raw_tw` / `raw_hw` / `raw_net` | `REAL` | 当月独立截面原始分（缺失覆盖时为 `NULL`，绝不编造 `0`） |
| `ewma_tw` / `ewma_hw` / `ewma_net` | `REAL` | 滚动平滑后得分；遇 `Unrated` 覆盖缺口时按纯衰减 `ewma_t = (1 - alpha_gap) * ewma_{t-1}`（默认 `alpha_gap=0.45`）自然回落并标记 `coverage_gap=1` |
| `ewma_tier` | `TEXT` | 基于 `ewma_*` 与近 3 月累计独立信源计算的滚动评级（确定性阈值） |
| `momentum_delta` | `REAL` | `ewma_net_t - ewma_net_{t-1}`（趋势加速/减速） |
| `streak_months` | `INTEGER` | 连续处于 `B/A/S`（正数）或 `Risk-Alert`（负数）的月数 |
| `window_count` | `INTEGER` | 累计观测月数 |
| `coverage_gap` | `INTEGER` | `1` 表示该月 `unique_dir_events == 0` 覆盖缺口（`raw_* = NULL`，纯衰减），`0` 表示有观测 |
| `is_partial_month` | `INTEGER` | `1` 表示未走完当月（实盘按 `elapsed_ratio` 自适应缩放 `alpha`），`0` 表示完整月 |
| `rolling_sources_3m` | `INTEGER` | 近 3 月（严格 `<= t`）累计去重方向性信源数 |
| `generated_at` | `TEXT` | UTC ISO 时间戳 |

> **公式一致性约束**：强制维持 `ewma_net = round(ewma_tw - 0.70 * ewma_hw, 1)`，与 `rater.py` 截面口径完全一致。三档观测更新策略：① 正常达标月（`unique_dir_events >= 2`）全权重 `alpha=0.65`；② 单事件稀疏月（`== 1`）降权平滑 `alpha_sparse=0.30`；③ 真零覆盖缺口（`== 0`）纯衰减 `gap_decay=0.45` 并置 `raw_* = NULL`、`coverage_gap = 1`。

- **新增表 2：`emerging_theme_registry`（新兴主题逃生舱归并与晋升台账）**

| 字段名 | 类型 | 语义与约束 |
| :--- | :--- | :--- |
| `canonical_tag` | `TEXT PRIMARY KEY` | 规范化新兴主题短标签 |
| `display_label` | `TEXT NOT NULL` | 人类可读中文/英文标题 |
| `aliases_json` | `TEXT NOT NULL` | 归并到此标签的自由 `emerging_theme_tag` 列表（JSON 数组） |
| `status` | `TEXT NOT NULL` | `candidate` / `promoted` / `dismissed`（仅允许 Owner 显式操作变更） |
| `promoted_track_slug` | `TEXT` | 若已晋升为正式赛道，记录对应 slug；否则 `NULL` |
| `first_seen_month` / `last_seen_month` | `TEXT` | 首次/最近观测月份 |
| `windows_seen` | `INTEGER` | 跨月出现次数 |
| `updated_at` | `TEXT` | UTC ISO 时间戳 |

- **LLM 边界枚举隔离（过“删说明测试”）**：
  - 数据库 `atomic_facts.signal_dimension` 继续保留稳定内部枚举 `"headwind_fade"`（零表迁移成本）；
  - LLM 输出边界统一改用直觉枚举 **`"adverse_headwind"`**，由 `extractor.py` 确定性映射表翻译入库（单测双向校验）。
- **匿名脱敏工件（`blind_eval.py`）**：
  - 映射字典（如 `Entity_01 <-> <real name>`, `Year_T0 <-> <real year>`）仅临时落盘至 `runs/blind_eval_<ts>/mapping.json`（只读审计），**绝不写回任何 SQLite 库或提交 Git**。

### 2.2 系统不变量（Invariants，任何 Slice 绝不可打破）
1. **隔离不变量（`ADR-011`）**：`modules/intel_hub/` 全目录严禁导入 `owner_notes`、`mcp_server`、`logic_vcs`、`web_console`，严禁引用 `04_owner_notes/`；所有 LLM 调用强制 `privacy_scope="public"`。
2. **零泄露不变量（`PROMPT_ENGINEERING.md` 铁律六）**：所有新增/修改的 Prompt 与预过滤正则**严禁出现任何真实测试案例名称、事件、法案或年份**；必须先冻结代码提交，再在全新闭卷 OOS 窗口验真。
3. **严格 PoT 与数据真实性不变量**：
   - `macro_bridge.py` 保持 `?mode=ro` 只读查询，且新增观测滞后守卫（观测日期落后 `window_end` 超过 `120` 天时显性跳过并记入 `stale_series`，不拿过期宏观数冒充当期）；`_obs_90d_ago` 加 `-150d..-90d` 下界防拿过旧基期算涨跌；
   - `sec_form_d` 严格按 SEC `filed` 日期过滤，`openalex` 严格按 `publication_date` 过滤，绝不引入未来修订或事后引用量泄露（`openalex` 排序/筛选仅允许按出版日期窗口内结构特征与企业/工业研发机构归属，历史回测严禁使用包含未来年份累计的 `cited_by_count` 作为筛选或排序门槛！）；
   - `rolling_wind_state` 严格区分“无报道覆盖缺口（`raw_tw = NULL`, `coverage_gap = 1`）”、“单事件稀疏月（`alpha_sparse = 0.30`）”与“正常达标月（`alpha = 0.65`）”，绝不给缺失月伪造 `0.0` 污染平滑曲线。
4. **单文件防膨胀不变量**：`rater.py`（当前 639L）与 `extractor.py`（当前 582L）严禁继续大幅膨胀突破 800L 红线；滚动状态机、匿名盲测器与新适配器必须落入独立子模块。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）声明**：
  - 赛道/雷达/白名单/LLM 边界映射表统一收口于 `modules/intel_hub/models.py`；
  - 所有新信源统一实现 `modules/intel_hub/adapters/base.py` 的 `IntelAdapter` 协议并在 `adapters/__init__.py` 注册，严禁在 `__main__.py` 写硬编码分支。
- **扩展接缝（Extension Seams）**：
  - `rolling.py` 将平滑策略抽为可参数化纯函数（`alpha`、`gap_decay`、`lookback_months`），为未来接入不同周期尺度（周度/月度/季度）留口子；
  - `blind_eval.py` 定义通用的 `TextAnonymizer` 接口（实体词典 + 年份平移 + 泄露扫描器），V3.3 的公司财报/瓶颈推演盲测可直接复用同一脱敏内核，严禁重复造轮子；
  - `emerging_theme_registry` 的别名归一查表作为独立函数注入 `rater.py`，不把别名写死在代码里。
- **模块落位原则**：
  - 新建 `modules/intel_hub/clustering.py`（≤ 220L）：抽离去重聚类与跨源同金额（±5%）+ 主语实体合并逻辑；
  - 新建 `modules/intel_hub/rolling.py`（≤ 350L）：连续多月 EWMA 滚动引擎与趋势渲染；
  - 新建 `modules/intel_hub/blind_eval.py`（≤ 300L）：实体+年份脱敏器、反泄露断言、残留专有名词率与双轨对比报告；
  - 新建 `modules/intel_hub/daily.py`（≤ 220L）：实盘 `intel_daily` 编排逻辑（保持 `modules/pipelines/runner.py` 低于 800L）；
  - 新建 `modules/intel_hub/adapters/sec_form_d.py`（≤ 200L）与 `modules/intel_hub/adapters/openalex.py`（≤ 200L）；
  - `modules/pipelines/{registry,runner,history}.py` 与 `modules/web_console/pipelines_api.py` 接入 `intel_daily` 并将其作为 `daily_patrol` 第 4 步隔离执行（每日 06:30 定时）。
- **开源选型核查（`ADR-024`）**：
  - `SEC Form D`（`efts.sec.gov/LATEST/search-index` 返回标准 JSON，可按需读取公开 XML）与 `OpenAlex`（`api.openalex.org/works` 返回标准 JSON）以及 EWMA 数学计算、正则/词典匿名替换均可由 Python 3.13 标准库（`urllib`/`json`/`sqlite3`/`re`/`math`）干净实现，**新增 0 个第三方依赖**，离线单测 100% 零网络、主机额外内存占用 `< 15 MB`。
  - 对比替代方案：`spacy`/NER 实体脱敏模型体量 > 100 MB 且拖慢低内存 512M VPS，故 Slice 4 采用“结构化实体表（`entities_json` + SEC `companies` 列表 + 常见别名词典）+ 年份/日期正则平移 + 硬泄露扫描门禁”的零依赖确定性方案，精准且内存可控。
- **双轨能力对等核查（`ADR-030` 必答）**：
  - **共享底座**：`modules/intel_hub/`（L1 采集/抽取/评级/滚动/盲测）+ `modules/pipelines/`（`intel_daily` 共享管线编排）。
  - **轨道 A（人类前端 `web_console`）**：复用现有「管线中心」（`pipelines_api.py`），接入 `intel_daily` 后前端自动获得手动触发、运行历史与安全报告投影，无需为 V3.2 单独写前端页面（完整周期看板归属 V3.4）。
  - **轨道 B（外部 AI `mcp_server`）**：V3.2 暂不在 `mcp_server` 暴露写工具（保持情报底座只由确定性管线与 CLI 维护、严守 L1 盲审）；只读查询工具（如 `get_intel_rolling_board`）可按需在 V3.3 与产业链瓶颈检索一并暴露，避免过早固化外部工具契约。

---

## 4. 变更影响面核查表（Impact Matrix）

对照 [ARCHITECTURE.md](../../ARCHITECTURE.md) 第 4 节核查全部受影响实体与消费者：

| 涉及实体 | 消费者文件 / 模块 | 影响类型（读/写/校验/Prompt/UI） | 本 RFC 处理方案（对应哪个 Slice） |
| :--- | :--- | :--- | :--- |
| **`IntelHub` 词表与 Schema** | `modules/intel_hub/{models,schema,extractor,rater,__init__,__main__}.py` | 读/写/校验/Prompt | Slice 1 补边界枚举映射、精确金额去重与 `emerging_theme_registry`；Slice 2 新增 `rolling_wind_state` 与 `rate-series` CLI |
| **`MacroSeries`（只读桥）** | `modules/intel_hub/macro_bridge.py` | 只读 PoT | Slice 1 修复低通胀恐慌文案 + 120 天新鲜度守卫；**不改** `modules/macro_ingestor/` 或 `macro_series.sqlite` |
| **`IntelAdapters`** | `modules/intel_hub/adapters/{__init__,sec_form_d,openalex}.py` | 读（公网采集） | Slice 3 注册 2 路新适配器（均默认可选参数开关，不破坏已有 6 路） |
| **`BlindEval` 脱敏器** | `modules/intel_hub/blind_eval.py` | 读/校验 | Slice 4 新增独立子模块，只写 `runs/blind_eval_<ts>/`，零侵入业务表 |
| **`Pipelines` 注册表** | `modules/pipelines/{registry,runner}.py`、`modules/web_console/pipelines_api.py` | 编排/只读展示 | Slice 5 注册 `intel_daily`（默认读取公开源写入 `03_curated_kb/intel_hub.sqlite`）；`pipelines_api.py` 自动投影，无需大改 |
| **隔离与治理门禁** | `scripts/gates/isolation.py`、`ARCHITECTURE.md`、`SPEC.md`、`docs/BOARD.md` | 静态门禁/文档 | `intel_hub` 已在 `L1_BLIND_MODULES` 中，新增子模块自动受 AST 门禁保护；Slice 5 同步更新文档与 `ADR-033` |
| **6 个 `locked` 锁区 & `04_owner_notes/`** | `contracts/`, `core_store/`, `sec_ingestor/`, `market_ingestor/`, `metrics_engine/`, `virtual_clock/`, `logic_vcs/` | 无影响 | **全部零触碰** |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：V3.1.3 闭卷瑕疵清零、边界枚举过审与新兴主题归并台账
- **本步只做什么**：
  1. `macro_bridge.py`：把 `is_stress` 拆分为 `inflation_vol_stress`（高通胀+高波）、`market_panic_stress`（低通胀高波抛售）与并发组合文案 `inflation_panic_stress`；新增 120 天数据新鲜度守卫（过旧序列跳过并记入 `stale_series`）与 `-150d..-90d` 历史基期下界。
  2. `models.py` + `extractor.py`：LLM 边界用 `adverse_headwind` 替代 `headwind_fade`，由确定性代码映射为内部枚举；在 `EXOGENOUS_SPILLOVER_RULES["antitrust_platform_regulation"]` 补齐 `compute_logic_silicon: 0.30`；补充纯抽象临床/工业研发 breakthrough materiality 说明；更新反泄露单测确保零原题泄露。
  3. `clustering.py`（自 `rater.py` 拆出）：在跨源 7 天锚点去重中新增确定性“主语实体重合 + 同规范化百万美元金额（±5%）+ 交易动作词”合并规则（防两家不同公司同拿同一 VC 的同金额误并，仍严格禁止同源误并与传递滚雪球）。
  4. `schema.py` + `rater.py` + `__main__.py`：新增 `emerging_theme_registry` 表与 `emerging-alias` / `emerging-status` / `emerging-list` CLI；`rate --save` 自动将未登记新兴标签写入 `candidate`（不覆写 Owner 已设状态）。
- **允许触碰路径**：`modules/intel_hub/{models,macro_bridge,clustering,schema,extractor,rater,__init__,__main__,tests/test_intel_hub}.py`。
- **反偷懒红线**：严禁往 Prompt 或代码里写具体历史测试案例；严禁把 `rater.py` 写超 `720` 行。
- **验收标准**：离线单测覆盖低通胀高波、高通胀+暴跌并发、过期宏观跳过、`adverse_headwind` 映射、同金额跨源合并（正/负例）、反垄断→逻辑芯片溢出与别名归并；重评已有 `intel_hub_v313.sqlite`（0 LLM 成本）确认 4 项瑕疵全部消除，且 `scripts/verify.py` 全绿。

### Slice 2：连续多月 EWMA 滚动动量引擎（`modules/intel_hub/rolling.py`）
- **本步只做什么**：
  1. 新建 `modules/intel_hub/rolling.py`，实现三档更新 `step_ewma_state`（正常 `alpha=0.65` / 单事件稀疏 `alpha_sparse=0.30` / 零覆盖缺口纯衰减 `gap_decay=0.45`）与 `compute_rolling_series(...)`（支持未完月 `elapsed_ratio` 自适应缩放）及滚动趋势 Markdown 渲染。
  2. 持久化至 `rolling_wind_state`（含 `coverage_gap` / `is_partial_month` / `rolling_sources_3m`，严格维持 `ewma_net = round(ewma_tw - 0.70 * ewma_hw, 1)`），CLI 新增 `rate-series`。
  3. 冻结代码后，在隔离实验库 `data/_cycle_lab/intel_hub_v32.sqlite` 连续抓取/抽取/滚动评级 `2022-09..2023-06` 连续 10 个月，验证单月脉冲被平滑且跨季度主线持续抬升。
- **允许触碰路径**：`modules/intel_hub/{rolling.py,schema.py,__init__.py,__main__.py,tests/test_rolling.py}`、`data/_cycle_lab/`。
- **反偷懒红线**：严禁把 `Unrated`/零覆盖月当成 `0.0` 塞进 EWMA 造成虚假暴跌；严禁把单事件重磅月丢弃为缺口；严禁把滚动逻辑塞进 `rater.py`；严禁使用未来月份数据做双向平滑（必须严格单向因果 PoT：`t` 只依赖 `<= t`）。
- **验收标准**：单测覆盖单向因果 PoT、三档更新与缺口衰减、未完月 `elapsed_ratio` 防断崖、公式一致性、连续涨跌与逆风恢复；连续 10 个月实跑产出平滑趋势总表并经独立红队审查过关。

### Slice 3：非硅谷免月费结构化信源扩展（`sec_form_d` + `openalex`）
- **本步只做什么**：
  1. 新建 `modules/intel_hub/adapters/sec_form_d.py`：两段式漏斗（SEC EFTS 按非金融科技/生物医药/能源/工业关键词定向检索 → 小批量拉取 `primary_doc.xml` 精确解析实缴/总募资额与行业分类），过滤常规地产与小额套壳基金（运营公司 `>= $50M`、集合基金 `>= $250M`），按 `filed` 日期严格 PoT（`source_grade="A"`），并由 `build_default_adapters(sec_user_agent=...)` 透传 `.env` 中的 `SEC_USER_AGENT`（缺失则显性报错，不用 `.local` 假 UA）。
  2. 新建 `modules/intel_hub/adapters/openalex.py`：调用 `api.openalex.org/works` 拉取窗口内**企业/工业研发机构参与（`authorships.institutions.type:company`）**且有摘要的论文/预印本（AI/半导体/生物医药/能源材料），**严格禁止在历史窗口查询中使用包含未来累计数的 `cited_by_count` 排序或过滤**（`source_grade="B"`）。
  3. 在 `adapters/__init__.py` 注册，默认支持 `--sources` 显式开关。
- **允许触碰路径**：`modules/intel_hub/adapters/{__init__,sec_form_d,openalex}.py`、`modules/intel_hub/__main__.py`、`modules/intel_hub/tests/test_adapters_v32.py`。
- **反偷懒红线**：**历史回测严禁按 `cited_by_count` 倒排偷看未来引用量**（这是学术源最隐蔽的未来函数！）；严禁硬编码公司名；严禁在无网单测发真实 HTTP。
- **验收标准**：离线单测 Mock 验证 Form D XML 解析、金额/地产/基金过滤、缺失 UA 显性报错、PoT 日期边界、OpenAlex 企业归属过滤与零 `cited_by_count` 请求断言；在线实测 2 个历史窗口（`2021-11` 与全新闭卷月 `2024-09`）验证非硅谷赛道覆盖度提升且噪音可控。

### Slice 4：实体+年份双向匿名脱敏盲测编译器（`modules/intel_hub/blind_eval.py`）
- **本步只做什么**：
  1. 新建 `modules/intel_hub/blind_eval.py`，实现 `TextAnonymizer`（综合窗口 `entities_json`、`metrics.sqlite` `companies` 只读名录、通用大市值别名及句中大写专有名词收集，最长优先替换；LLM 可见文本/Prompt 元数据替换为 `Year_T0-MM-DD`，而隔离沙箱 `runs/blind_eval_<ts>/blind.sqlite` 使用平移后的合法 ISO 日期 `2090-MM-DD` 以保留 `rater.py` 7 天聚类窗口；盲测期间禁用 `macro_bridge` 防泄露真实年份）及确定性**反泄露硬扫描器**与诚实的 `residual_proper_noun_rate` 指标。
  2. 新增 CLI `blind-eval --mode lab --start ... --end ...`：对同一批已抓原始语料分别用“原名”与“完全匿名脱敏”跑两遍抽取+评级，输出 `runs/blind_eval_<ts>/comparison.md`，量化对比 Spearman 排序相关、Top-3/Top-5 重合度、极性一致率、`impact_scope` 一致率与 `residual_proper_noun_rate`。
- **允许触碰路径**：`modules/intel_hub/{blind_eval.py,__init__.py,__main__.py,tests/test_blind_eval.py}`。
- **反偷懒红线**：脱敏映射表绝不写入 Prompt 或源 SQLite；反泄露扫描器检出任何原名或 4 位年份残留必须直接报错中断，禁止放行“半脱敏”伪盲测。
- **验收标准**：离线单测验证实体大小写/变体替换、年份相对平移、ISO 沙箱聚类兼容、泄露残留拦截；对 1–2 个真实历史窗口跑“原名 vs 匿名”实测并向 Owner 如实汇报一致率与 `residual_proper_noun_rate`。

### Slice 5（固定收尾）：`intel_daily` 实盘管线接入、加入每日定时、删旧与清债
- **本步只做什么**：
  1. 新建 `modules/intel_hub/daily.py` 封装近 7 天增量 `fetch` → 0-Token 预过滤 → 抽取 → 近 30 天滚动评级 + 自适应当月 `rolling_wind_state` 更新 → 落 `data/03_curated_kb/intel_hub.sqlite` 与 `runs/intel_daily_<ts>/`。
  2. 在 `modules/pipelines/registry.py` 注册 `intel_daily`，并在 `runner.py` 以薄包装接入（确保 `< 800L`）同时作为 **`daily_patrol` 第 4 步隔离执行**（`include_intel=True`，随 `harness-tracker.timer` 每日 06:30 自动运行，单步异常不中断前三步）；同步补齐 `modules/pipelines/history.py` 报告投影、`modules/web_console/pipelines_api.py` 参数白名单与 `deploy/harness-tracker.service` 注释。
  3. 同步更新 `ARCHITECTURE.md`（行 #14/#16 + Impact Map）、`docs/BOARD.md`、`modules/intel_hub/README.md`，新增 `docs/adr/ADR-033-v3-2-rolling-intel-and-blind-eval.md` 并更新 `DECISIONS.md`。
  4. 跑通全量 `python3 scripts/verify.py`、独立红队审查、合并 `main`、重启 `harness-mcp` 服务、清理本地特性分支并征求确认是否打 `v3.2.0` Tag 与推送远端。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **旧路径退场时间点**：Slice 1 落地后立即废弃 Prompt 里的 `headwind_fade` 字符串暴露（内部存储枚举保持不变，无双轨僵尸代码）；实验阶段 `intel_hub_v313.sqlite` 与 `intel_hub_v32.sqlite` 物理隔离，验收后可按需清理旧实验库。
- **生产回滚方案**：`intel_daily` 仅写入独立文件 `data/03_curated_kb/intel_hub.sqlite` 与 `runs/`，不修改 `metrics.sqlite`、`macro_series.sqlite`、`logic_vcs.sqlite` 或 `04_owner_notes/`；如需回滚只需从 `pipelines/registry.py` 停用 `intel_daily` 并删除该独立 SQLite 文件，对线上 V2.0 生产零影响。
- **主机资源评估**：延续低内存共享 VPS 纪律（512M 上限），0 新增常驻进程、0 新增第三方依赖，所有采集与抽取保持单并发串行；`intel_daily` 仅抓近 7 天增量（预计每日 < 40 条原始、~5 次低成本 `deepseek-flash` 调用），峰值内存 < 40 MB。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`（2026-12-25）
- **锁区解锁授权（如适用）**：`无需解锁（零锁区改动）`
- **补充意见**：采纳全部 5 项工程修订（Form D 两段式 XML + OpenAlex 企业归属过滤、三档 EWMA 与未完月自适应衰减、盲测 ISO 沙箱日期平移 + `residual_proper_noun_rate`、`daily.py` 解耦与 `history.py`/`pipelines_api.py` 联动、反垄断→逻辑芯片溢出补齐 + `clustering.py` 抽离）；`intel_daily` 直接加入每日 06:30 定时（作为 `daily_patrol` 第 4 步隔离执行）。
