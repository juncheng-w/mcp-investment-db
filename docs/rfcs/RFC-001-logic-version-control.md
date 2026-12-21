# RFC-001：Git-like 逻辑版本管理系统（面向 Point-in-Time 回测底座）

- **状态**：`Completed`（2026-12-21 已全量完成 Slice 1–5、红队审查修复、门禁升级与线上创世导入，归档 `ADR-026` 并打里程碑 Tag `v2.1.0`；`contracts/` 已重锁）
- **提出日期**：2026-12-19
- **所属里程碑**：`M2.1 — V2.0 逻辑时间维度与回测数据底座`（对应 `ROADMAP.md` Epic B 基础层，并为 `RFC-002` 虚拟时钟/未来不确定性与 Epic A 逻辑分析层预留扩展缝）
- **联动依赖**：与 [RFC-002（虚拟时钟与逻辑未来不确定性生命周期）](RFC-002-virtual-clock-and-uncertainty.md) 共享 `ClockProtocol` 接口、双时间戳语义（`recorded_at` vs `committed_at`/`effective_date`）与 `contracts/logic_vcs_vocab.json` 词表文件；两者可按 `RFC-001 → RFC-002` 顺序平滑交付，无需推翻返工。
- **是否涉及 `locked` 锁区或 `contracts/`**：**是，仅新增契约文件**（`contracts/logic_vcs_tables.sql`、`contracts/logic_vcs_vocab.json`、`contracts/README.md`）。**零改动**既有 `contracts/metrics_tables.sql`、`core_store`、`sec_ingestor`、`market_ingestor`、`metrics_engine`。
- **计划开发分支**：`feat/rfc-001-logic-vcs`

> **设计定位**：本 RFC 只做宽设计，不写业务代码。目标是建立一套不可篡改、带 Point-in-Time 客观市场锚点与跨层因果引用的逻辑版本库，从第一天起按“防未来函数（Zero Lookahead Bias）”标准沉淀回测数据，同时为后续的逻辑评级层、多分支推演与级联标脏留足扩展接缝。

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
1. **现状只有文件备份，没有版本因果图**：现有 `04_owner_notes/_history/` 仅按文件名保存覆盖前文本，无法回答“2026-06-30 当天我同时持有什么宏观、行业与个股逻辑”，也无法追溯个股逻辑依赖哪一版宏观/主题判断。
2. **缺少 Point-in-Time 客观锚点，无法做严格回测**：事后翻看旧笔记时，不知道写下该判断那一刻的真实股价、估值分位、`tracking_tier` 与当时已披露的财报/定性库状态；一旦缺少即时冻结，事后永远无法无偏还原。
3. **回滚破坏历史审计链**：传统覆盖式回退容易混淆“真实历史判断”与“事后修改”，污染未来回测样本。

### 1.2 本次目标（Goals）
- [x] 建立独立 L2 模块 `modules/logic_vcs/` 与不可变 SQLite 版本库 `data/04_owner_notes/_vcs/logic_vcs.sqlite`，保留现有 `04_owner_notes/*.md` 作为人类/Obsidian 可读工作区视图。
- [x] 覆盖三层 Owner 逻辑（`macro` / `theme` / `ticker`），每次逻辑提交自动冻结当时的客观上下文（股价、估值分位、最新财报期、`tracking_tier`、关联宏观/主题当前 `commit_id`、L1 定性库与双链指纹）。
- [x] 采集轻量结构化回测头信息（变更类型、变更驱动归因，以及可选的逻辑立场、置信度、持有期、下次检视日期），兼顾日常低负担与未来量化回测。
- [x] 支持 Git 核心主干能力：`commit`（不可变链）、`log`、`diff`、非破坏性 `revert`、命名 `tag`、任意日期全局 `time-travel` 还原、`status`/`sync` 捕获 Obsidian 手工编辑，以及回测数据集确定性导出（JSONL/CSV）。
- [x] 支持将线上存量 20+ 份笔记与 40 份 `_history/` 快照按防未来函数原则幂等导入为创世基线（显式标注 `is_backfilled=1`）。

### 1.3 明确非目标（Non-Goals，防范围蔓延）
- **暂不实现完整多分支合并（`branch` / `checkout` / `merge` 工作流）**：终局 Schema 预留 `branch` 与 `merge_parent_id` 扩展缝，一期默认全部落于 `main`。
- **暂不实现回测收益计算引擎与策略打分**：本 RFC 专注“把高质量、零未来函数的原始数据稳定攒下来 + 提供标准导出接口”，回测分析引擎另立后续 RFC。
- **暂不实现上游变更自动级联标脏引擎（Dirty Propagation UI/提醒）**：本 RFC 落地 `commit_upstream_refs` 因果指针表，使未来标脏判定成为单条确定性 SQL 查询。
- **不将 `03_curated_kb/` 纳入逻辑版本库大一统存储**：仅在提交时记录 `03_curated_kb` 与 `evidence_links.json` 的 SHA-256 指纹与更新时间，保持 L1/L2 职责清晰。

---

## 2. 终局数据模型与不变量（Target Schema & Invariants）

### 2.1 存储归属与四层隔离
- **归属层级**：`L2`（驾驶舱与意图管理层）。
- **物理路径**：`data/04_owner_notes/_vcs/logic_vcs.sqlite`（WAL 模式 + `PRAGMA foreign_keys = ON` + `busy_timeout = 30000`）。
  - 选址优势：天然位于 `04_owner_notes/` 子目录内，**自动继承 `ADR-011` L1 盲审隔离**，且无需修改已锁定的 `core_store/config.py`。
- **新增契约文件（SSOT）**：
  1. `contracts/logic_vcs_tables.sql`：终局 6 张核心表 DDL；
  2. `contracts/logic_vcs_vocab.json`：受控词表单一事实源（`action_types`、`driver_categories`、`stances`、`confidence_levels`、`holding_horizons`、`source_channels`）。

### 2.2 终局 6 张核心表结构（`contracts/logic_vcs_tables.sql`）

#### (1) `logic_blobs` — 内容寻址不可变正文仓（对应 Git Blob）
| 字段 | 类型 | 约束与语义 |
| :--- | :--- | :--- |
| `blob_hash` | `TEXT PRIMARY KEY` | 规范化 UTF-8 Markdown 正文的 SHA-256（64 位十六进制） |
| `content` | `TEXT NOT NULL` | 完整 Markdown 文本 |
| `byte_size` | `INTEGER NOT NULL` | UTF-8 字节数 |
| `created_at` | `TEXT NOT NULL` | ISO-8601 UTC |

#### (2) `logic_commits` — 不可变提交有向无环图（对应 Git Commit）
| 字段 | 类型 | 约束与语义 |
| :--- | :--- | :--- |
| `commit_id` | `TEXT PRIMARY KEY` | 规范化提交载荷的确定性 SHA-256（防篡改哈希链，含 `parent_commit_id`、`blob_hash`、`committed_at` 等） |
| `parent_commit_id` | `TEXT` | FK → `logic_commits(commit_id)`；仅创世提交为 `NULL` |
| `merge_parent_id` | `TEXT` | FK → `logic_commits(commit_id)`；**多分支合并预留接缝**（一期恒为 `NULL`） |
| `branch` | `TEXT NOT NULL DEFAULT 'main'` | **分支预留接缝**（一期默认 `'main'`） |
| `scope` | `TEXT NOT NULL` | `CHECK (scope IN ('macro', 'theme', 'ticker'))` |
| `target_id` | `TEXT NOT NULL` | `MARKET` / `Theme:<Slug>` / `<TICKER>` |
| `blob_hash` | `TEXT NOT NULL` | FK → `logic_blobs(blob_hash)` |
| `diff_from_parent` | `TEXT` | 相对父提交的 unified diff（便于快速查阅与导出） |
| `committed_at` | `TEXT NOT NULL` | ISO-8601 UTC 业务/虚拟时钟时间（来自注入的 `ClockProtocol`，Point-in-Time 主时间轴） |
| `recorded_at` | `TEXT NOT NULL` | ISO-8601 UTC 真实物理写入墙钟（仅用于审计，永不随 `RFC-002` 虚拟时钟回拨/前拨伪造） |
| `effective_date` | `TEXT NOT NULL` | `YYYY-MM-DD` 业务生效日期（用于对齐交易日回测与 PoT 过滤） |
| `source_channel` | `TEXT NOT NULL` | `mcp_commit` / `manual_sync` / `revert` / `genesis_import` |
| `proposal_id` | `TEXT` | 若来自 MCP 两段式提案，关联 `prop_*` ID |
| `reverted_commit_id` | `TEXT` | FK → `logic_commits(commit_id)`；仅 `action_type='revert'` 非空 |
| `author` | `TEXT NOT NULL DEFAULT 'owner'` | 提交确认人（永远由 Owner 确认或手工触发） |
| `action_type` | `TEXT NOT NULL` | SSOT：`create` / `add` / `revise` / `overturn` / `confirm_review` / `revert` / `genesis_import` |
| `commit_message` | `TEXT NOT NULL` | 一句话提交说明（为什么做本次逻辑变更） |
| `display_title` | `TEXT` | 可选极短节点标题（<= 40 字，供未来 `RFC-003` 时间轴/甘特图节点直接展示；为空时回落截断 `commit_message`） |
| `driver_category` | `TEXT` | 可选受控归因（SSOT）：`initial_thesis` / `earnings_or_filing` / `macro_shift` / `industry_cycle` / `valuation_change` / `kill_criteria_triggered` / `management_credibility` / `periodic_review` / `other` |
| `stance` | `TEXT` | 可选立场信号（SSOT，为未来逻辑评级留缝）：`high_conviction` / `constructive` / `neutral_watch` / `cautious` / `falsified` / `excluded` |
| `confidence` | `TEXT` | 可选置信度：`high` / `medium` / `low` |
| `holding_horizon` | `TEXT` | 可选持有期：`short` / `medium` / `long` |
| `next_review_date` | `TEXT` | 可选下次检视日 `YYYY-MM-DD`（为未来时间有效期/到期提醒留缝） |
| `archetype` | `TEXT` | `scope='ticker'` 时记录当时生效的主原型 |
| `risk_traits_json` | `TEXT` | JSON 数组：提交时生效的辅助风控标签 |
| `linked_themes_json` | `TEXT` | JSON 数组：提交时挂载的 `Theme:<Slug>` 列表 |
| `is_backfilled` | `INTEGER NOT NULL DEFAULT 0` | `0`=实时捕获（严格 Point-in-Time）；`1`=历史创世回填（回测时可按需过滤） |
| `ext_json` | `TEXT` | JSON 扩展缝：供未来 Epic A 挂接结构化逻辑门结论/评分，免破坏性迁移 |

#### (3) `commit_context_snapshots` — 提交瞬间冻结的客观上下文（1:1，防未来函数核心表）
| 字段 | 类型 | 约束与语义 |
| :--- | :--- | :--- |
| `commit_id` | `TEXT PRIMARY KEY` | FK → `logic_commits(commit_id)` |
| `captured_at` | `TEXT NOT NULL` | 快照捕获 UTC 时间 |
| `price` | `REAL` | 当时已知最新收盘价（严格 `price_date <= effective_date`，缺失存 `NULL`） |
| `price_date` | `TEXT` | 实际行情日期 `YYYY-MM-DD` |
| `market_cap` | `REAL` | 仅当 `snapshot_date <= effective_date` 且未跨未来期间时填入，否则 `NULL` |
| `enterprise_value` | `REAL` | 同上 |
| `pe_ttm` / `pb` / `ev_sales` / `ev_ebitda` / `fcf_yield_ex_sbc` | `REAL` | 同上，缺失严禁填 0 |
| `pb_hist_percentile` / `ev_sales_hist_percentile` / `ev_ebitda_hist_percentile` / `fcf_yield_ex_sbc_hist_percentile` | `REAL` | 提交时刻已知的历史估值分位 |
| `latest_fiscal_period` | `TEXT` | 当时数据库已知最新财报期（如 `FY2026Q2`，按 `filing_date <= effective_date` 过滤） |
| `latest_filing_date` | `TEXT` | 对应财报披露日 |
| `tracking_tier` | `TEXT` | 提交时刻的追踪档位（`core` / `strike_zone` / `watchlist` / `archived` / `excluded`） |
| `strike_zone_val_pctile` | `REAL` | 当时设定的击球区估值分位阈值 |
| `curated_kb_updated_at` | `TEXT` | 当时 `03_curated_kb/<TICKER>/` 最近更新时间 |
| `curated_kb_sha256` | `TEXT` | 当时该标的 `profile/timeline/promises/red_team` 联合内容哈希 |
| `evidence_links_sha256` | `TEXT` | 当时 `evidence_links.json` 哈希 |
| `context_extra_json` | `TEXT` | 扩展缝（未来可挂基准指数如 SPY 价格或宏观指标快照） |

#### (4) `commit_upstream_refs` — 跨层因果依赖锚定（为回测复原 + 未来级联标脏奠基）
| 字段 | 类型 | 约束与语义 |
| :--- | :--- | :--- |
| `commit_id` | `TEXT NOT NULL` | FK → `logic_commits(commit_id)`（下游提交，如 `theme` 或 `ticker`） |
| `upstream_scope` | `TEXT NOT NULL` | `CHECK (upstream_scope IN ('macro', 'theme'))` |
| `upstream_target_id` | `TEXT NOT NULL` | `MARKET` 或 `Theme:<Slug>` |
| `upstream_commit_id` | `TEXT` | FK → `logic_commits(commit_id)`；提交瞬间该上游所处的精确 `HEAD` 提交（上游尚未入库时可为 `NULL`） |
| **主键** | `(commit_id, upstream_scope, upstream_target_id)` | `ticker` 自动锚定 `macro:MARKET` + 全部 `linked_themes`；`theme` 自动锚定 `macro:MARKET` |

#### (5) `logic_refs` — 分支指针表（对应 `.git/refs/heads/*`）
- 主键：`(scope, target_id, branch)` → `head_commit_id` + `updated_at`。

#### (6) `logic_tags` — 命名标签表（对应 `git tag`）
- 主键：`tag_name`；支持单标的标签（`scope` + `target_id` + `commit_id`）与**全库里程碑快照标签**（`scope IS NULL`，`snapshot_heads_json` 冻结全库所有活跃宏观/主题/个股的 `HEAD` 映射）+ `note` + `created_at`。

### 2.3 系统不变量（Invariants，任何 Slice 绝不可打破）
1. **不可变性（Immutability）**：`logic_blobs`、`logic_commits`、`commit_context_snapshots`、`commit_upstream_refs` 严格 Append-Only，**严禁 `UPDATE` / `DELETE` 历史记录**；回退只能通过新增 `action_type='revert'` 提交实现。
2. **零未来函数（Strict Point-in-Time）**：捕获客观上下文时，财报与内部人交易查询**必须严格按 `filing_date <= effective_date` 过滤（严禁用 `period_end_date` 代替公开披露日！）**，行情严格按 `price_date <= effective_date` 过滤；历史创世回填（`is_backfilled=1`）严禁把“今天的估值分位/今天的 `tracking_tier`”错误写入过去的提交，拿不到历史真实值一律存 `NULL`。
3. **时钟注入与双时间戳纪律（与 `RFC-002` 联动）**：`modules/logic_vcs/` 全部业务代码**严禁裸调 `datetime.now()` / `date.today()` / `utc_now_iso()`**，必须通过显式注入的 `clock: ClockProtocol` 获取业务时间（`committed_at` / `effective_date`）与物理审计时间（`recorded_at`）；一期默认提供极薄 `LiveClock`，待 `RFC-002` 落地后无缝接入 `modules.virtual_clock.ResearchClock` 与沙箱隔离。
4. **四层盲审隔离（`ADR-011`）**：`modules/logic_vcs/` 属于 L2；`L0`（`core_store`~`metrics_engine`）与 `L1`（`qualitative_curator`、`delta_monitor`）**严禁导入 `modules.logic_vcs` 或访问 `04_owner_notes/_vcs/`**（同步写入 `scripts/verify.py` 静态门禁）。
5. **向后兼容与单人可用性**：现有 `propose_owner_note_update` / `commit_owner_note_update` / `rollback_owner_note` 原有参数全部向后兼容；新增主观回测字段全部可选，不强迫日常每次写笔记填长表单。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - 数据库表结构唯一定义在 `contracts/logic_vcs_tables.sql`；
  - 所有受控词表（`action_types`、`driver_categories`、`stances`、`confidence_levels`、`holding_horizons`、`source_channels`）唯一定义在 `contracts/logic_vcs_vocab.json`，由 `modules/logic_vcs/vocab.py` 统一加载，严禁在 `owner_notes.py`、`vcs_tools.py` 或测试中手抄枚举列表，并由 `scripts/verify.py` 自动对账。
- **扩展接缝（Extension Seams）**：
  1. **分支接缝**：`logic_commits.branch`、`merge_parent_id`、`logic_refs` 主键均含 `branch`，未来开放多分支推演零 Schema 变更；
  2. **Epic A 逻辑分析层接缝**：`logic_commits.stance` / `confidence` / `ext_json` 预留位置，未来逻辑门与逻辑评级直接挂接，不推翻历史提交；
  3. **RFC-002 虚拟时钟与沙箱隔离接缝**：
     - 全模块业务入口接受可选参数 `clock: ClockProtocol | None = None`（约定方法：`mode`、`now_utc()`、`today()`、`as_of_date()`、`wall_now_utc()`、`is_virtual`、`assert_write_target_allowed(...)`），一期默认回落内置 `LiveClock`，`RFC-002` 无缝替换为 `ResearchClock`；
     - 版本库初始化支持显式 `db_path` 或沙箱 `AppConfig` 路径重定向，天然兼容 `RFC-002` 物理隔离沙箱；
  4. **RFC-002 未来不确定性 & Epic B 级联标脏接缝**：`logic_commits.commit_id` 与 `next_review_date` 直接作为 `RFC-002` `logic_claims` / `claim_event_impacts` 的外键与检视锚点；`commit_upstream_refs` 一次就位，未来标脏巡检仅需比对 `commit_upstream_refs.upstream_commit_id != logic_refs.head_commit_id`；
  5. **基准/宏观上下文扩展缝**：`commit_context_snapshots.context_extra_json` 可无损挂载未来新增的大盘基准或利率指标；
  6. **RFC-003 前端可视化只读投影接缝（UI-Agnostic Read Model）**：`modules/logic_vcs/queries.py` 预留纯确定性 `build_timeline_projection(scope_filter, start_date, end_date, as_of)` JSON 读模型（按 `macro → theme → ticker` 泳道返回提交节点、短标题、当时价格/估值锚点、跨层 `upstream_refs` 连线及 `is_drifted` 漂移标志），严禁在 `logic_vcs` 混入 HTML/图表渲染代码，也严禁未来前端直接直连 SQLite 或正则解析 Markdown。
- **模块落位原则（防上帝文件继续膨胀）**：
  - 全部核心逻辑独立落于 `modules/logic_vcs/`（拆分：`vocab.py`、`schema.py`、`store.py`、`context_capture.py`、`queries.py`、`genesis.py`、`__main__.py`，单文件严控 `< 450` 行）；
  - MCP 新工具定义与路由独立落于 `modules/mcp_server/vcs_tools.py`，在 `modules/mcp_server/tools.py` 仅做极薄委托注册（净增 `< 25` 行）；
  - `modules/mcp_server/owner_notes.py` 仅加极薄钩子调用 `modules.logic_vcs`（净增尽量控制在 `< 30` 行内，不触发上帝文件膨胀告警）。

---

## 4. 变更影响面核查表（Impact Matrix）

对照 [ARCHITECTURE.md](../../ARCHITECTURE.md) 第 4 节《核心实体影响面映射表》逐项核查：

| 涉及实体 | 消费者文件 / 模块 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **`OwnerNotes Scope`** | `modules/core_store/config.py` | 读（路径） | **无需改动**（复用现有 `config.owner_notes_dir / "_vcs" / "logic_vcs.sqlite"`，保持 `core_store` 锁定） |
| **`OwnerNotes Scope`** | `modules/mcp_server/owner_notes.py` | 写/回滚 | **Slice 3**：`propose` 透传可选回测头信息；`commit` 落盘后在同一锁内调用 `logic_vcs.record_commit`；`rollback` 改为非破坏性 `revert` 提交 |
| **`OwnerNotes Scope`** | `modules/mcp_server/tools.py` | MCP Schema/路由 | **Slice 3–4**：`propose_owner_note_update` 补充可选元数据参数；通过 `modules/mcp_server/vcs_tools.py` 薄挂载 5 个新 VCS 工具 |
| **`OwnerNotes Scope`** | `modules/mcp_server/server.py` / `prompts.py` | 控制面说明 | **Slice 4**：在 `_SERVER_INSTRUCTIONS` 简明补充逻辑版本查询/回溯工具指引，确保外部 L3 AI 知道何时填写归因/立场与查询历史 |
| **`OwnerNotes Scope`** | `modules/briefing_engine/{briefing,confidence,links}.py` | 只读 `.md` | **无需改动**（工作区 `.md` 格式 100% 保持兼容） |
| **`OwnerNotes Scope`（L1 禁区）** | `modules/qualitative_curator/*`, `modules/delta_monitor/*` | 禁止访问 | **Slice 5**：在 `scripts/verify.py` 将 `logic_vcs` 加入 L0/L1 禁用导入清单，机器强制隔离 |
| **`TrackingTier`** | `modules/delta_monitor/policy.py` | 只读调用 | **Slice 2**：`context_capture.py` 通过 `load_tracking_policy` 只读当前标的 `tier` 与 `strike_zone_val_pctile` 冻结进快照（仅实时提交捕获，历史回填不读取当前值） |
| **`Archetype` & `RiskTraits`** | `modules/mcp_server/owner_notes.py` | 只读透传 | **Slice 2–3**：从笔记文本/提案读取当前 `archetype`、`risk_traits`、`linked_themes` 写入 `logic_commits` |
| **`EvidenceLinks` & `Theme:`** | `data/03_curated_kb/evidence_links.json` | 只读哈希 | **Slice 2**：`context_capture.py` 仅计算只读 SHA-256 指纹写入 `evidence_links_sha256`，不修改双链格式 |
| **新增实体：`LogicCommit` / `LogicVcsVocab`** | `contracts/logic_vcs_tables.sql`, `contracts/logic_vcs_vocab.json`, `modules/logic_vcs/*`, `modules/mcp_server/vcs_tools.py` | 新增 | **Slice 1–5**：全链路新建并在 Slice 5 补入 `ARCHITECTURE.md` Impact Map 与 `scripts/verify.py` SSOT 校验 |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：契约定义与不可变核心版本库（`contracts/` + `modules/logic_vcs` 核心引擎）
- **本步只做什么**：
  - 新增 `contracts/logic_vcs_tables.sql` 与 `contracts/logic_vcs_vocab.json`（更新 `contracts/README.md`）；
  - 新建 `modules/logic_vcs/`：`vocab.py`、`schema.py`、`store.py`、`queries.py`，实现建库、内容寻址 `blobs`、不可变 `commits`（含确定性哈希链校验 `verify_chain()`）、`refs`、`tags`、`log`、`diff`、`revert`、任意日期 `time_travel(as_of)` 及面向前端的纯数据时间轴投影 `build_timeline_projection(...)`；
  - 补齐离线单测（正常链路 + 篡改检测/重复提交/无效词表/跨层级回溯等边界）。
- **允许触碰路径**：`contracts/logic_vcs_tables.sql`、`contracts/logic_vcs_vocab.json`、`contracts/README.md`、`modules/logic_vcs/`。
- **反偷懒红线**：
  - 必须一次落齐终局 6 张表全部字段与外键约束，禁止省略 `branch`、`merge_parent_id`、`recorded_at`、`commit_upstream_refs`、`is_backfilled` 或 `ext_json`；
  - 所有业务时间必须经由注入的 `ClockProtocol` 获取（默认 `LiveClock`），严禁在 `store.py` / `queries.py` 裸调 `datetime.now()` 或 `date.today()`；
  - 所有枚举校验必须读取 `contracts/logic_vcs_vocab.json`，禁止在 `.py` 硬编码第二份列表；
  - 严禁提供任何 `UPDATE`/`DELETE` 历史提交的方法。
- **验收标准**：`python3 scripts/verify.py --allow-locked-rfc RFC-001` 100% 通过 + 独立 Reviewer 审查通过。

### Slice 2：Point-in-Time 客观上下文冻结器 + 手工同步 + 存量创世导入
- **本步只做什么**：
  - 实现 `modules/logic_vcs/context_capture.py`：
    - 实时提交（`is_backfilled=0`）：只读采集 `metrics.sqlite`（严格按 `snapshot_date <= effective_date` / `filing_date <= effective_date`）+ `01_raw_vault/<TICKER>/market/` 日线收盘价 + `tracking_policy.json` + `03_curated_kb` 与 `evidence_links.json` 指纹 + 自动查询 `macro:MARKET` 与全部 `linked_themes` 的当前 `head_commit_id` 写入 `commit_upstream_refs`；
    - 历史回填（`is_backfilled=1`）：仅从 Raw Vault 历史日线与 `filing_date <= effective_date` 的已披露财报还原当时客观事实，**绝不拿今天的估值分位或今天的 `tracking_tier` 污染历史**，缺项诚实存 `NULL`。
  - 实现 `modules/logic_vcs/genesis.py` 与 CLI（`python3 -m modules.logic_vcs status | sync | log | diff | time-travel | tag | verify | import-genesis`）：
    - `status` / `sync`：检测 Obsidian 等手工修改并提交 `source_channel='manual_sync'`；
    - `import-genesis`：幂等解析 `04_owner_notes/_history/`（按时间排序）+ 现行 `.md`，重建历史提交链。
- **允许触碰路径**：`modules/logic_vcs/`。
- **反偷懒红线**：
  - 财报与内部人上下文捕获**严禁按 `period_end_date` 过滤**，必须严格按 `filing_date <= effective_date`（并编写单测实证 `period_end_date <= effective_date < filing_date` 的未披露财报绝不会泄露进快照）；
  - Raw Vault 缺失或 note-only 标的必须优雅填 `NULL` 而不崩溃、不瞎填 `0`；
  - `import-genesis` 重复运行必须 100% 幂等（零重复提交）。
- **验收标准**：离线单测覆盖未来函数拦截、note-only 标的、手工改动检测、幂等创世导入；临时沙箱复制线上真实 `data/04_owner_notes/` 试跑 `import-genesis` + `verify` 全通过。

### Slice 3：接入 `owner_notes` 两段式提交流与非破坏性回滚
- **本步只做什么**：
  - `propose_owner_note_update` 新增可选参数：`driver_category`、`stance`、`confidence`、`holding_horizon`、`next_review_date`（完全向后兼容，不传则为 `None`）；
  - `commit_owner_note_update` 在现有文件锁内落盘 `.md` 后，自动调用 `logic_vcs.record_commit(...)` 写入不可变提交 + 冻结上下文 + 上游指针，并在返回值新增 `logic_commit_id` 与 `upstream_refs`；
  - `rollback_owner_note` 支持按 `commit_id` 或旧 `snapshot_filename` 回退，回退时保留历史链并写入一条新的 `action_type='revert'` 提交（工作区 `.md` 与 `companies.archetype` 同步恢复）。
- **允许触碰路径**：`modules/mcp_server/owner_notes.py`（严格克制净增行数）、`modules/mcp_server/tests/`、`modules/logic_vcs/`。
- **反偷懒红线**：
  - 严禁把 VCS SQL 或快照逻辑直接写进 `owner_notes.py`（必须封装在 `modules/logic_vcs/`，保持 `owner_notes.py` 改动极薄）；
  - 写入 VCS 失败时不得静默吞错（Fail Loudly），且保证文件锁内状态一致；
  - 若用户在 MCP 提案之外手工改过 `.md` 且尚未 `sync`，`commit_owner_note_update` 触发前自动先将手工基线落一条 `manual_sync` 提交（若工作区内容与 `HEAD` 不一致），避免历史链断档。
- **验收标准**：`mcp_server` 既有全部单测零回归 + 新增提案/提交/手工断档自动衔接/非破坏性回滚端到端单测通过。

### Slice 4：MCP 工具暴露（独立 `vcs_tools.py`）与回测数据集导出
- **本步只做什么**：
  - 新建 `modules/mcp_server/vcs_tools.py`（与 `tools.py` 解耦），暴露 5 项带标准 `Tool Annotations` 的英文控制面工具：
    1. `get_logic_history`（按 `scope`/`target_id`/`limit` 查提交历史与冻结上下文摘要，只读）
    2. `diff_logic_commits`（对比任意两个 `commit_id` 的文本 diff + 元数据/客观锚点变化，只读）
    3. `time_travel_logic`（按 `as_of=YYYY-MM-DD` 还原该日期全市场宏观 + 行业 + 个股逻辑全局截面，只读）
    4. `tag_logic_state`（打单标的或全库里程碑快照标签）
    5. `sync_manual_logic_notes`（默认 `dry_run=True` 展示 Obsidian 手工改动 `status`，`dry_run=False` 提交同步）
  - 在 `modules/mcp_server/tools.py` 做极薄委托注册，并在 `propose_owner_note_update` Schema 暴露可选回测元数据参数；更新 `server.py` 控制面简短指引；
  - 在 `modules/logic_vcs/export.py` 实现 `export-backtest`（导出确定性 `JSONL` / `CSV` 回测宽表，每行含 `commit_id`、`effective_date`、`scope`、`target_id`、`action_type`、`driver_category`、`stance`、`price`、`估值分位`、`tracking_tier`、`upstream_refs`、`is_backfilled`）。
- **允许触碰路径**：`modules/mcp_server/vcs_tools.py`、`modules/mcp_server/tools.py`（薄注册）、`modules/mcp_server/server.py`、`modules/logic_vcs/`、`modules/mcp_server/tests/`。
- **反偷懒红线**：
  - 严禁把新工具实现体堆进 `tools.py`；
  - 所有工具描述遵循 `ADR-018` 克制中性英文，且正确标注 `readOnlyHint` / `destructiveHint`。
- **验收标准**：MCP 协议级单测覆盖全部 5 项新工具与边界错误；实测导出回测 CSV/JSONL 格式干净可读。

### Slice 5（固定收尾）：线上创世导入、门禁升级、删旧与治理归档
- **本步只做什么**：
  - 冷备线上 `data/04_owner_notes/` 至 `.backups/<timestamp>/`；执行 `python3 -m modules.logic_vcs import-genesis` 导入现役 20+ 份笔记与 40 份 `_history/` 快照，运行 `verify` 校验全库哈希链与 `PRAGMA integrity_check`；
  - 升级 `scripts/verify.py`：新增 `logic_vcs_vocab.json` SSOT 校验，并将 `modules.logic_vcs` 加入 L0/L1 禁用导入表；
  - 更新 `ARCHITECTURE.md`（新增 `logic_vcs` 模块状态表项与 Impact Map）、`SPEC.md`、`docs/BOARD.md`；独立归档 `docs/adr/ADR-025-logic-version-control.md` 并在 `DECISIONS.md` 索引登记；
  - 将 `contracts/` 恢复 `locked`，合并 `main`，重启 `harness-mcp` 服务并核查 `/health` 与 3 家黄金样本零回归，打里程碑 Tag `v2.1.0`。
- **旧路径退场说明**：`_history/` 历史目录保留为只读归档兼容（不删除历史文件），后续新回滚默认优先走 `logic_vcs` `commit_id`，待稳定运行一个周期后再按需清理旧快照写入。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **生产数据保护**：`logic_vcs.sqlite` 为完全新增的独立库，**不触碰 `metrics.sqlite`、不修改 `01_raw_vault/`、不修改 `03_curated_kb/`**。
- **一键回滚方案**：若需回退，只需 `git revert` / 切回 `v1.0.2` 并重启 `harness-mcp`；既有 `04_owner_notes/*.md` 与 `_history/` 原封不动，业务零中断。
- **宿主机资源评估**：纯 Python 标准库 + 单文件 SQLite，无新常驻进程、无第三方依赖，内存增量可忽略不计（完全满足 `AGENTS.local.md` 与 `harness-mcp` `MemoryMax=512M` 限制）。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结并按 Slice 1 开工` / `[ ] 需修订`（2026-12-21 Owner 指令："你来把RFC-001完成"）
- **锁区解锁授权**：`[x] 同意仅临时解锁 contracts/（新增 logic_vcs_tables.sql 与 logic_vcs_vocab.json，不改动既有 L0 契约），完成后重锁`
- **补充意见**：因 `ADR-025` 已被 `RFC-004` 占用，本 RFC 归档决策编号顺延为 `ADR-026-logic-version-control.md`。
