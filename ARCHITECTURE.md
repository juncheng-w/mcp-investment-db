# 系统架构与模块规划（ARCHITECTURE.md）

> **文档定位**：定义本系统的模块划分、数据流向、契约映射、模块边界与当前开发状态。  
> **遵守规则**：所有模块必须遵循 [STANDARDS.md](STANDARDS.md)、[SPEC.md](SPEC.md) 与 [DECISIONS.md](DECISIONS.md)。任何跨模块接口必须严格对齐 `contracts/` 下的契约文件。

---

## 1. 系统总体数据流（四层分仓 + 三条流水线）

```text
外部数据源 (SEC EDGAR 财报/披露/Form4 + 免费行情源 + 手工投入电话会文本)
   │
   ▼  [流水线 1: 采集、算账与结构化入库]
┌─────────────────────────────────────────────────────────────────────────┐
│  1. sec_ingestor & market_ingestor ──► Layer 1: Raw Vault (只读原始底稿)│
│  2. metrics_engine (纯确定性代码) ──► Layer 2: Metrics DB (SQLite + CSV)  │
│  3. qualitative_curator (LLM API + 原文溯源门禁)                        │
│                                 ──► Layer 3: Curated Knowledge (JSON/MD)│
└─────────────────────────────────────────────────────────────────────────┘
   │                                            ▲
   │  [流水线 2 & 3: 按 Archetype 检索简报与增量监控] │ 结合 Layer 4: Owner Notes
   ▼                                            │
┌─────────────────────────────────────────────────────────────────────────┐
│  4. briefing_engine ──► 行业横评矩阵 / 单公司档案 / Archetype 红队反证  │
│  5. delta_monitor   ──► 新财报 / 8-K / Form 4 增量变化与证伪预警        │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 2. 模块清单与状态表

> 状态说明：`planned`（规划中） / `in_progress`（开发中） / `verified`（已验收） / `locked`（已锁定禁改）

| 顺序 | 模块名称 | 路径 | 核心职责（只做什么 / 不做什么） | 依赖上游与契约 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `core_store` | `modules/core_store/` | 初始化 `data/` 四层目录、加载 `.env` 配置、创建 SQLite 表结构（按 `contracts/metrics_tables.sql` 并支持 `companies` CHECK 约束安全无损迁移）、提供 Raw Vault manifest 读写与统一日志工具；**不含任何网络请求或业务逻辑** | 无<br>契约：`metrics_tables.sql`, `raw_vault_manifest.schema.json` | `locked` |
| 2 | `sec_ingestor` | `modules/sec_ingestor/` | 调用 SEC EDGAR 官方接口（遵守 `User-Agent` 与限流规范）拉取指定 Ticker 的 `submissions`、`companyfacts`（10–15 年 XBRL 财报事实）、`10-K`/`20-F`/`40-F`（含 `EX-99.1~99.3`）/ `10-Q`/`8-K`/`6-K`（默认 16 份，含 `EX-99.1~99.3` 附件与内联 XBRL XML）/`DEF 14A` 干净文本与 `Form 4` 原始 XML 存入 Raw Vault 并更新 manifest；**不做指标计算或 AI 总结** | `core_store`<br>契约：`raw_vault_manifest.schema.json` | `locked` |
| 3 | `market_ingestor` | `modules/market_ingestor/` | 调用免费行情源（Yahoo Finance v8 公开接口）拉取指定 Ticker 的 10 年历史日线股价与基础行情快照存入 Raw Vault（并支持手工电话会入库登记）；**不做指标计算或 AI 总结** | `core_store`<br>契约：`raw_vault_manifest.schema.json` | `locked` |
| 4 | `metrics_engine` | `modules/metrics_engine/` | 纯确定性 Python 代码读取 Raw Vault（SEC `companyfacts` 含 US-GAAP 与 IFRS `20-F`/`40-F` 及 `6-K` 内联 XBRL XML 回退 + `Form 4` + 历史股价），计算全量口径指标（含/扣 SBC 的 FCF、ROIC、P/B、EV/Sales、EV/EBITDA、历史周期分位、CapEx/折旧、DIO/DSO、Net Debt/EBITDA 等）写入 `metrics.sqlite` 并导出可读 CSV；**严禁调用 LLM** | `core_store`, `sec_ingestor`, `market_ingestor`<br>契约：`metrics_tables.sql` | `locked` |
| 5 | `qualitative_curator` | `modules/qualitative_curator/` | 读取 Raw Vault（10-K/20-F/40-F/10-Q/DEF 14A/8-K/6-K 及手工投入的电话会原文），按公司 `Archetype` 与 L0 确定的辅助风控标签 `risk_traits` 调用 LLM API 抽取结构化档案、周期口径时间线（Append-Only）、管理层信誉追踪与红队证伪指标；**必须通过 Schema 与原文出处存在性门禁校验**后才可写入 Curated Knowledge | `core_store`, `sec_ingestor`, `market_ingestor`<br>契约：`curated_knowledge.schema.json`, `archetypes.json` | `verified` |
| 6 | `briefing_engine` | `modules/briefing_engine/` | 读取《研究委托单》，联合查询 Metrics DB、Curated Knowledge 与 Owner Notes，输出确定性信源覆盖度体检与横评矩阵（CSV+MD），调用 Tier 3 强推理模型生成久期一致性核查、言行对撞审计、ADR-009 双链证据网（`evidence_links.json`）及三分区单公司档案简报 | `metrics_engine`, `qualitative_curator`<br>契约：`research_mandate.schema.json`, `archetypes.json`, `evidence_links.schema.json` | `verified` |
| 7 | `delta_monitor` | `modules/delta_monitor/` | 确定性对比新入库季报/8-K/Form 4、单季 QoQ 指标、估值分位与既定基线；提供动态实时跟踪四关漏斗（免费 Yahoo RSS + MCP 事件收件箱去重滤噪 → `flash-lite` 批量假设撞针 → 按 `tracking_policy.json` 四级分层含 `excluded` 排除池与 `strike_zone` 严格估值分位门控升级 `auditor` 局部裁决 → 沿 `Theme:` 枢纽跨公司反链传导），并同步 Obsidian 视图 | `metrics_engine`, `qualitative_curator`, `briefing_engine`<br>契约：`curated_knowledge.schema.json`, `evidence_links.schema.json` | `verified` |
| 8 | `mcp_server` | `modules/mcp_server/` | 零依赖远程/本地 MCP 网关（Streamable HTTP `/mcp` + 内置单人 OAuth 2.1 + `stdio`，暴露 18 项带标准 `Tool Annotations` 的工具与 5 项 `prompts` 模板含 `opportunity-scout`）：英文控制面确立“L0–L2 客观底座 vs L3 独立推演与开放市场盲区挖掘”各司其职边界、严格执行 `ADR-011` 四层盲审隔离、0 Token 确定性汇总包 `get_decision_dossier`（兼容 note-only 标的优雅降级并透出 `risk_traits`）、`list_companies` 透出 `tracking_tier` 分级状态、只读直查笔记 `get_owner_notes`、SEC 原文检索 `search_raw_filings`（支持 `40f` 等 `doc_types` 别名归一化）、支持增量 `patch_mode`/`section_edits`/主原型阶段切换 `archetype` 与 `diff_preview` 的两段式确认与快照回滚管理 `04_owner_notes/`、支持 `Theme:` 扇出投喂的事件收件箱与动态跟踪派发、API 开销账本查询 `get_api_cost_summary`，以及全局单并发异步队列与可配置时区/语言的 SMTP 进度/结果/ETA 通知（适配 3.6 GiB 云服务器） | 全部 1–7 模块只读与调度接口<br>契约：`DECISIONS.md` (`ADR-011`, `ADR-015`, `ADR-018`) | `verified` |

---

## 3. 本地数据目录布局（与源码严格隔离）

```text
<project-root>/
├── STANDARDS.md             # 通用工程规范（最高宪法）
├── SPEC.md                  # 本项目需求说明书
├── ARCHITECTURE.md          # 本文件：架构与模块状态
├── DECISIONS.md             # 关键架构决策记录（ADR）
├── contracts/               # 跨模块契约（JSON Schema / SQL DDL / Archetype 配置）
├── modules/                 # 8 个独立功能模块（每个模块独立目录与 tests/）
├── data/                    # 本地数据资产（默认忽略，不提交 Git）
│   ├── 01_raw_vault/        # <TICKER>/sec/、market/ 与 manual/ + manifest.json
│   ├── 02_metrics_db/       # metrics.sqlite + exports/<TICKER>_metrics.csv
│   ├── 03_curated_kb/       # <TICKER>/profile.json, timeline.json, promises.json, red_team.json
│   └── 04_owner_notes/      # <TICKER>.md 及行业研究委托单 mandates/
├── runs/                    # 每次运行简报/监控生成的最终可读输出目录（不提交 Git）
└── tests/
    └── golden_samples/      # V, MU, ORCL 黄金样本核对基准
```

---

## 4. 分阶段推进路线（每次只派一个 Agent 做一个模块）

1. **Stage 0（已完成规划）**：顶层文档与 `contracts/` 契约确立。
2. **Stage 1**：实现 `core_store` —— 建库、建目录、校验配置。
3. **Stage 2**：实现 `sec_ingestor`（Stage 2A）与 `market_ingestor`（Stage 2B）—— 用 `V`、`MU`、`ORCL` 拉通全量免费一手财报底稿与历史日线股价落盘。
4. **Stage 3（核心审计里程碑）**：实现 `metrics_engine` —— 导出 `V`、`MU`、`ORCL` 硬指标 CSV，由 Owner 亲手与 SEC 财报官网核对无误后，将 `core_store` 至 `metrics_engine` 标记为 `locked`。
5. **Stage 4**：实现 `qualitative_curator` —— 跑通 3 家黄金公司的按原型定性抽取 + 门禁核验。
6. **Stage 5**：实现 `briefing_engine` —— 输出第一份实战可用《研究委托单》对比矩阵与红队简报。
7. **Stage 6**：在日常使用跑顺后，开发 `delta_monitor` 做季报/公告增量追踪。
8. **Stage 7**：封装 `mcp_server`（`modules/mcp_server/`）与云端部署模板（`deploy/`），以 Streamable HTTP + OAuth 2.1 / `stdio` 接入外部战略 AI（Gemini 网页端 / Antigravity）。
