> **归档说明**：本文件完整保留 V1.0 基线阶段的 `ADR-001` 至 `ADR-024` 原文（只读历史记录）。  
> 决策总索引请见根目录 [DECISIONS.md](../../DECISIONS.md)；2.0 起新增决策请独立建档于 `docs/adr/ADR-0XX-<slug>.md` 并在根目录索引登记。

---

# 关键决策记录（DECISIONS.md）

> **文档定位**：记录本项目已敲定的关键架构与业务口径决策（ADR）。任何后续开发 Agent 必须遵守已生效（`Accepted`）的决策，不得私自推翻或绕过。

---

## ADR-001：定位为“AI 维护的私有投研数据库”，而非一次性问答 Harness
- **日期**：2026-12-10
- **状态**：Accepted
- **决策内容**：系统以持久化、可跨时间对比的本地数据库为核心状态，AI 负责增量结构化抽取与按需简报生成，而不是每次从零搜索生成一次性报告。
- **原因**：价值投资与产业周期判断依赖跨季度/跨周期的时间序列对比（管理层口径转向、资本开支变化、承诺兑现追踪），数据库形态能实现研究资产的时间复利。

## ADR-002：数据四层分仓与严格写入权限隔离
- **日期**：2026-12-10
- **状态**：Accepted
- **决策内容**：
  1. `Raw Vault`（原始底稿）：仅采集脚本追加，AI 只读；
  2. `Metrics DB`（硬指标表）：仅确定性 Python 代码计算写入，AI 严禁碰数字计算或写表；
  3. `Curated Knowledge`（定性知识库）：AI 按固定 Schema 增量追加，必须带原文出处锚点并通过入库校验门禁；
  4. `Owner Notes`（人类判断区）：仅人类读写，AI 只读。
- **原因**：杜绝 AI 幻觉污染数据库形成“脏数据复利”，同时保护人类独立判断不被 AI 叙事覆盖。

## ADR-003：极简本地技术栈（Python + SQLite + Markdown/CSV）
- **日期**：2026-12-10
- **状态**：Superseded for V2.0 by ADR-024（1.0 最简 MVP 已按本决策完工，2.0 阶段正式放开该约束）
- **决策内容**：V1 全部采用本地 Python 脚本、SQLite 数据库与纯文本 Markdown/CSV，不引入网页前端、微服务、Docker 或复杂 Agent 编排框架。
- **原因**：降低非技术背景 Owner 的管理、审计与维护成本，保证所有中间结果肉眼可读、随时可用 Excel 或文本编辑器核对。

## ADR-004：FMP + SEC EDGAR 双数据源分工策略
- **日期**：2026-12-11
- **状态**：Accepted
- **决策内容**：采用 Financial Modeling Prep (FMP) API 作为标准化历史财务报表、估值行情、内部人交易及 Earnings Call Transcripts（电话会纪要）的主力数据源；同时保留 SEC EDGAR 官方接口采集原始 `10-K`/`10-Q`/`8-K`/`DEF 14A`/`Form 4` 作为法律底稿与交叉审计源。
- **原因**：FMP 显著降低 XBRL 异构科目清洗与电话会文本获取的工程复杂度，而 SEC EDGAR 保障一手法律披露完整与不可篡改审计底稿。

## ADR-005：底层全量指标存储 + 上层 Archetype（公司研究原型）路由
- **日期**：2026-12-11
- **状态**：Accepted
- **决策内容**：
  1. `Metrics DB` 不做风格取舍，并行计算并存储双口径自由现金流（标准 FCF 与扣 SBC 真实 FCF）及全套价值、杠杆与周期指标；
  2. 分析层与定性抽取层按公司 `Archetype`（`compounder` / `cyclical` / `transition_capex` / `deep_value`）路由专属指标权重、分析焦点与红队证伪逻辑。
- **原因**：不同商业模式与周期属性的公司（如黄金样本 `V`、`MU`、`ORCL`）评价标准截然不同，统一打分或单一模板会导致在周期底部误杀周期股、或忽略轻资产公司 SBC 稀释与转型公司杠杆风险。

## ADR-006：LLM API 批处理抽取 + 强制入库门禁（Validation Gate）
- **日期**：2026-12-11
- **状态**：Accepted
- **决策内容**：`qualitative_curator` 通过可配置的 LLM API 自动批量抽取结构化定性记录，但在写入 `Curated Knowledge` 主库前必须经过确定性门禁校验（Schema 合规、必填原文引用锚点非空、时间线只追加不覆写历史）。
- **原因**：兼顾几十家标的批量入库效率与数据库零幻觉污染底线。

## ADR-007：运行时 3 级 LLM 分层路由策略
- **日期**：2026-12-11
- **状态**：Accepted
- **决策内容**：通过 `.env` 支持三级模型路由：`LLM_MODEL_FAST`（Tier 1 大文档裁切/8-K 初筛）、`LLM_MODEL_CURATOR`（Tier 2 财报与电话会结构化抽取入库）、`LLM_MODEL_REASONER`（Tier 3 跨公司横评推演与红队反证）。三项可按需配置为不同模型或同一模型。
- **原因**：在控制长文本批处理成本的同时，确保核心定性入库与决策红队反证具备足够高的指令遵循与推理深度。

## ADR-008：切换为零月费主力数据源（SEC EDGAR 主力 + 免费行情源，FMP 降级为可选扩展）
- **日期**：2026-12-11
- **状态**：Accepted（修订 ADR-004）
- **背景**：实测发现 FMP 免费档仅开放极少数示例股且限 5 期，`MU`、`ORCL` 的财报、行情及全部电话会/内部人交易均返回 HTTP 402。
- **决策内容**：
  1. **历史财报与一手法律披露主力**：改为 `sec_ingestor` 直连 SEC EDGAR 官方接口（免费、覆盖全美股、含 10–15 年 XBRL `companyfacts`、`10-K`/`10-Q`/`8-K`/`DEF 14A` 及 `Form 4` XML）；
  2. **历史股价与市值主力**：由 Stage 2B `market_ingestor` 接入免费行情源（如 `yfinance`）拉取长周期日线价格；
  3. **电话会纪要**：Raw Vault 预留 `manual/` 目录支持手工投入文本统一建索引；`fmp_ingestor` 延后为可选付费扩展模块。
- **原因**：零订阅费即可无死角覆盖全部美股（含冷门周期股），且 SEC 一手数据具备最高法律与审计权威性。

## ADR-009：信源置信度 A/B/C 分级与轻量双链证据网（Bi-directional Evidence Links）
- **日期**：2026-12-11
- **状态**：Accepted
- **决策内容**：
  1. **信源权威分级（Evidence Grade）**：按客观来源划分为 `Grade A`（经审计/法定硬事实：SEC XBRL 指标、Form 4 实际交易、DEF 14A 实发项）、`Grade B`（正式披露但含管理层主观叙述：10-K/10-Q MD&A、8-K 公告）、`Grade C`（口头/前瞻/短样本推导：电话会 Q&A、`pending` 承诺、不足 6 年历史估值分位）；
  2. **轻量双链索引（不引入图数据库）**：为硬指标、时间线、承诺、红队证伪与 Owner Notes 生成确定性 `Anchor ID`，在 Layer 3 `data/03_curated_kb/evidence_links.json` 维护双向边表（`supports` / `contradicts` / `depends_on` / `falsifies`），所有节点必须通过真实 Anchor 目录校验，杜绝编造节点；
  3. **覆盖度与言行对撞**：`briefing_engine` 必须确定性输出数据覆盖度体检栏，并由 Tier 3 模型对撞“管理层口径（Grade B/C）”与“硬数据/内部人交易（Grade A）”，同时支持跨公司上下游/同行双链印证与反向追踪（天然兼容 Obsidian 与未来轻量 GUI）。
- **原因**：相比黑盒数值打分，双链证据拓扑既能让人类一眼看清“孤立声明 vs 多源交叉印证 vs 矛盾冲突”，又能为 Stage 6 监控提供反向影响传播能力，且无需修改已锁定的 Stage 1–3 底座。

## ADR-010：独立红队审计后的系统性加固（口径对齐、关键词切片、Theme 中继双链与 8-K 附件）
- **日期**：2026-12-11
- **状态**：Accepted（Owner 明确授权 P0 + P1 + P2，并批准 `sec_ingestor` 临时解锁升级至 v1.1）
- **背景**：外部红队 AI 审计首版实战简报，精准暴露 4 类问题：TTM 与 FY 口径混用（ORCL FCF Yield 与 MU DIO）、10-K 固定字数切片遗漏 CHIPS 回购禁令与台湾资产占比、8-K 缺少 Exhibit 99.1 业绩/融资附件、`V` 历史分位仅 4 年，以及点对点跨公司双链在 30–50 家公司规模下的 $O(N^2)$ 扩容瓶颈与缺失近 30 天财报日历。
- **决策内容**：
  1. **严格口径标注**：`briefing_engine` 表头与正文强制拆分并显式标注 `TTM`、`最新财年 (FY)` 与 `最新单季 (Latest Q)`（单季 DIO 与单季 CapEx 斜率），标明各公司财年截止月份差异与多类别全稀释市值口径；
  2. **防机械归因纪律**：禁止仅凭净回购为负或 DIO 上升臆测管理层动机，必须先核查法律禁令/契约限制与会计备货说明，无证据时标为“待核查”；
  3. **全篇关键词定向切片**：`qualitative_curator` 在标准章节切片外，全篇扫描 `Share Repurchase / CHIPS / Liquidity / Geographic & Taiwan / Debt Maturities / RPO` 锚点段落；
  4. **Theme 中继枢纽双链（$O(N)$ 架构）**：跨公司证据链统一经由 `Theme:<slug>` 中继节点（如 `Theme:Hyperscaler_AI_CapEx`）路由，消除 $O(N^2)$ 边爆炸与伪一对一依赖；
  5. **近 30 天财报窗口预警**：基于 SEC 历史披露日期推算未来 30 天内即将到来的财报窗口并在简报顶部提示；
  6. **`sec_ingestor` v1.1**：支持自动识别并抓取 `8-K` 的 `Exhibit 99.1` 业绩/重大融资附件，并为 `V` 拉满 4 份历史 `10-K` 扩充估值分位年限。

## ADR-011：外部战略 AI 接入（MCP Server）、四层盲审隔离与驾驶舱两段式提交（修订 ADR-002）
- **日期**：2026-12-11
- **状态**：Accepted
- **背景**：Owner 希望将整套数据库封装为标准 MCP 服务接入云端/本地外部战略 AI（如 Gemini 网页端 HTTPS MCP 与 Antigravity IDE），在对话中拍板投资意图并直接下发任务、汇总结论，同时解决“外部 AI 随意篡改驾驶舱”、“确认偏误污染底层客观采集”与“中国内地 3.6 GiB + MC 共存云服务器内存防爆与公网鉴权”问题。
- **决策内容**：
  1. **四层视野隔离与职权边界**：
     - `L0` 确定性内核（Python 采集/算账/门禁/Diff）与 `L1` 库内底层/中层 AI（`qualitative_curator`、`delta_monitor`）保持**严格盲审**：严禁读取 `04_owner_notes/` 或外部对话上下文，保证客观底账不受主观偏见污染；
     - `L2` 驾驶舱与双链网关（`04_owner_notes/`、`mandates/`、`evidence_links.json`、MCP Server）充当唯一合法的意图交接边界；
     - `L3` 外部战略 AI（Gemini 网页端 / Antigravity）拥有全局视野（对话 + 互联网 + 数据库三层资产 + 驾驶舱），负责最终汇报与辩论。
  2. **双模式简报与只读原文探查**：MCP 新增 0 额外 Token 的确定性汇总包 `get_decision_dossier` 供外部大脑直接汇总汇报，同时保留库内 `briefing_engine`（`dispatch_briefing`）作为定期离线盲审红队归档；新增只读关键词检索工具 `search_raw_filings` 供外部大脑直接核对 SEC 原文细节。
  3. **驾驶舱两段式确认与快照后悔药（修订 ADR-002）**：允许外部 AI 代理更新 `04_owner_notes/<TICKER>.md`，但强制走 `propose_owner_note_update`（生成待确认提案与 Diff 预览，不改正式文件）→ Owner 明确同意 → `commit_owner_note_update` 正式落盘流程；每次写入前自动备份旧版至 `04_owner_notes/_history/`（支持 `rollback_owner_note` 回退），并在文末追加 `Append-Only` 假设修正/推翻账本。
  4. **零依赖 MCP 实现与云端护栏**：`modules/mcp_server/` 仅使用 Python 标准库同时支持 `--stdio`（本地 Antigravity）与 Streamable HTTP（`/mcp`）；内置单用户 OAuth 2.1（PKCE `S256` + 动态客户端注册 + 静态客户端 ID/密钥 + Owner 密码授权页）及静态 Bearer Token 校验；重任务统一进入全局单并发异步队列，配合 `systemd` 内存上限保底与 Cloudflare Tunnel 公网 HTTPS 接入。

## ADR-012：`metrics_engine` 临时解锁补齐软件分部毛利与 Visa 10 年历史分位（已重新锁定）
- **日期**：2026-12-11
- **状态**：Accepted（Owner 明确授权解锁 `metrics_engine` 实施 RFC-1 与 RFC-2，完成后维持 `locked`）
- **背景**：外部 AI 二次红队复核发现两点底层硬指标缺口：① Oracle 在 SEC XBRL 标准标签下不单独报 `GrossProfit`/`CostOfRevenue`，而是将成本拆分在利润表 `Cloud and software / Hardware / Services` 行导致毛利率长期为 `NULL`；② Visa 2017–2019 年 10-K 采用竖排单元格表格格式，且存在文末季度附注干扰，导致多类别股本回退仅拉通 7 年而非 10 年历史估值分位。
- **决策内容**：
  1. **`metrics_engine` 分部营业成本回退**：仅当 XBRL `cost_of_revenue`/`gross_profit` 均缺失时，确定性解析 10-K/10-Q 利润表 `Operating expenses:` 至 `Sales and marketing` 之间的 `Cloud and software / Cloud services and license support / Hardware / Services` 成本分项（并执行“总营收一致 + 费用分项相加等于总营业费用 + 营收减总费用等于营业利润”三重算术核验），以及 `Q4 = FY - (Q1+Q2+Q3)` 还原；
  2. **多类别股本竖排表格兼容**：将 Visa 10-K 股本解析严格限定在 `Consolidated Statements of Operations` 主表区间（避开 `Item 6` 与文末季度附注），并兼容竖排换行单元格，保持 `NetIncome / Shares ≈ EPS`（5% 误差内）硬验证后将 `V` 补满至 **10.0 年**历史估值分位；
  3. 补齐与复算验证后，`metrics_engine` 立即恢复 `locked` 状态。

## ADR-013：`sec_ingestor` 与 `metrics_engine` 临时解锁支持外企 20-F/6-K、可转债/拆分现金/零负债与过期日历修正（已重新锁定）
- **日期**：2026-12-11
- **状态**：Accepted（Owner 明确授权解锁 `sec_ingestor` 与 `metrics_engine`，验证完成后恢复 `locked`；`core_store` 契约零变更）
- **背景**：外部 AI 扩展扫描网安板块（`CHKP / PANW / RBRK / FFIV / GEN / FTNT`）暴露出 3 类跨行业/外企边界缺口：① 外企（FPI，如以色列 `CHKP`）使用 `20-F / 6-K` 报送导致入库与 XBRL 全军覆没；② 软件/科技公司采用可转债标签（`ConvertibleDebtCurrent`、`ConvertibleLongTermNotesPayable`）、拆分现金标签（`Cash + CashEquivalentsAtCarryingValue`）或零金融负债（`FFIV`）导致 `net_debt` 与 `EV` 级联全空；③ 提前交表公司（`RBRK`）触发过期负天数财报预警（`days_until: -3`），以及负投入资本公司（`FTNT`）需解释 ROIC 为 `null` 的数学原因。
- **决策内容**：
  1. **外企 `20-F / 6-K` 兼容（零破坏 `core_store`）**：`sec_ingestor` 新增 `20-F`（存 `sec/20-F/`，manifest 复用 `sec_10k`）与 `6-K`（存 `sec/6-K/` 并探测 `EX-99.1`，manifest 复用 `sec_8k`）；`qualitative_curator` 切片器兼容 `20-F` 的 `Item 3D / Item 4 / Item 5`；`metrics_engine` 放行 `20-F / 20-F/A / 6-K` 及基础 `ifrs-full` USD 标签；
  2. **资产负债表与净负债全覆盖**：`metrics_engine` 补齐 `ConvertibleDebtCurrent` / `ConvertibleLongTermNotesPayable` 等可转债标签、补齐未报合并现金时的 `Cash + CashEquivalentsAtCarryingValue` 组装规则；仅当同期资产/负债、净资产与现金锚点齐全且所有金融负债标签全为空时，安全判定 `total_debt = 0.0`（杜绝给残缺报表填 0）；
  3. **日历防过期与负投入资本注释**：`briefing_engine` 推算财报日历时检查同表单实际披露日是否已落在推算日 `±25 天` 内（已提前交表则跳过），并在 `投入资本 <= 0` 时于 `ttm_roic_basis` 显式标注“负投入资本（净现金高于净资产 / 预收款驱动负营运资金，ROIC 数学上不适用）”；
  4. 全量 8 模块 54 项单元测试与 6 家网安股实时 SEC 验真通过后，`sec_ingestor` 与 `metrics_engine` 立即恢复 `locked` 状态。

## ADR-014：任务级细粒度模型路由与四项降本改造（修订 ADR-007）
- **日期**：2026-12-11
- **状态**：Accepted（Owner 明确批准临时解锁 `core_store` 纳入统一配置路由，验收后重新锁定）
- **背景**：在实际配置中，当 `CURATOR` 与 `REASONER` 均指向高阶模型（仅 `FAST` 为低成本 `flash-lite`）时，原有 3 级粗粒度路由导致大文档事实摘录、日常红线初筛与门禁修复全落到高阶模型，造成不必要的费用开销。
- **决策内容**：
  1. **任务级可选路由（向下兼容）**：在 `AppConfig.resolve_llm_tier()` 中于原 `fast`/`curator`/`reasoner` 之上新增 4 个任务角色——`triage`（初筛）、`extractor`（事实摘录）、`repair`（局部修复）默认回落 `fast`，`auditor`（红队与预警复核）默认回落 `curator`，并可通过 `LLM_MODEL_TRIAGE/EXTRACTOR/REPAIR/AUDITOR` 覆盖；
  2. **`qualitative_curator` 拆步降本**：`extractor` 消化全量底稿摘录事实，`auditor` 仅读精简事实与确定性风险片段设计 `red_team`，门禁拦截时仅将出错区块交给 `repair` 局部修正；
  3. **`briefing_engine` 局部修边**：正文通过校验而仅 `evidence_links` Anchor ID 不合法时，仅交由 `repair` 修边，不重跑 `reasoner`；
  4. **`delta_monitor` 两阶段早停与用量审计**：先由 `triage` 评估红线，全安全时早停（0 高阶调用），仅预警时按需升级 `auditor`；各流水线统一记录按层聚合的 `llm_usage`。
- **原因**：按“认知动作难度”而非“模块”分配模型算力，将 80%–90% 常规 Token 消耗沉淀至低成本模型。

## ADR-015：动态实时跟踪四关漏斗、标的预算门控与低内存云端定时巡检
- **日期**：2026-12-12
- **状态**：Accepted（全部扩展落于 `verified` 模块 `delta_monitor`、`mcp_server` 与 `deploy/`，零触碰 `locked` 底座）
- **背景**：在历史调研闭环完成后，市场持续产生新公告、行情变动与突发行业新闻；直接对所有动态消息调用高阶模型会导致费用失控与噪音轰炸。
- **决策内容**：
  1. **事件收件箱与 0 Token 降噪**：为每家标的维护幂等去重的 `data/03_curated_kb/<TICKER>/event_inbox.jsonl`，支持自动抓取免费 Yahoo 个股 RSS（内置自媒体标题党噪音黑名单过滤器）及人工/外部战略 AI 经由 MCP 工具 `ingest_market_event` 主动投喂；
  2. **轻量 `triage` 批量假设撞针**：仅将新事件与极简“活假设包”（`kill_criteria` + `top_failure_paths` + `pending` 承诺 + 最新硬快照，严禁读 `04_owner_notes/`）批量送交 `triage`（`flash-lite`）判定 `NO_IMPACT / REINFORCES / CHALLENGES`，已审事件立即标记防重复计费；
  3. **标的优先级与预算门控（`tracking_policy.json`）**：全部已建档标的默认归入 `watchlist`（0 高阶自动开销，命中 `CHALLENGES` 仅亮牌预警并沿 `Theme:<slug>` 跨公司传导）；仅当标的被 Owner 升为 `core` / `strike_zone` 或估值分位跌入设定的击球区阈值时，才自动升级 `auditor` 只针对被挑战假设做局部裁决；
  4. **单并发云端定时巡检**：通过 `deploy/harness-tracker.service` + `deploy/harness-tracker.timer` 在北京时间每日 `06:30`（美股盘后低负载时段）执行单并发串行巡检，设置 `MemoryMax=384M`、`OOMScoreAdjust=400`、`Nice=15` 确保与同机其他高内存服务安全共存。
- **原因**：既能在市场突发黑天鹅/假设动摇时第一时间触发跨公司预警，又将日常跟踪成本严控在接近零高阶 Token 消耗的水平。

## ADR-016：驾驶舱三层作用域解耦（全市场宏观 / 行业 Theme 中观 / 单标的微观）与上下文自动继承
- **日期**：2026-12-13
- **状态**：Accepted（全部扩展落于 `verified` 模块 `briefing_engine` 与 `mcp_server`，零触碰 `locked` 底座）
- **背景**：此前 `04_owner_notes/` 仅按单个标的建档（`<TICKER>.md` 均含“周期判断”段落），缺少全市场宏观与行业/主题中观两张独立台账，导致宏观/行业观点在多只股票间重复维护且易分裂；同时 `STANDARD_THEME_HUBS` 仅硬编码 6 个静态标签，无法承载 Owner 的活判断或动态扩充新赛道。
- **决策内容**：
  1. **驾驶舱三层职责分离**：
     - 全市场宏观（唯一 1 份）：`04_owner_notes/_macro/MARKET.md`（利率/流动性、信用利差、名义增长、风险偏好与全局资产定价约束）；
     - 行业 / Theme 中观：`04_owner_notes/_themes/<Slug>.md`（行业供需周期位置、先行指标与行业级证伪红线，支持动态新增自定义 `Theme:<Slug>`）；
     - 单标的微观：`04_owner_notes/<TICKER>.md`（收敛为公司核心投资逻辑、持有期、显式挂载的 `Theme:` 敞口及个股估值锚与证伪红线，不再重复写大段宏观）。
  2. **统一两段式确认与关联影响面反查**：`propose_owner_note_update`、`commit_owner_note_update`、`rollback_owner_note` 扩展 `scope="ticker" | "macro" | "theme"`（默认 `"ticker"` 完全向后兼容），三层共享 Dry-Run 预览、`_history/` 自动快照与 Append-Only 推翻账本；提交 `macro` 或 `theme` 更新时自动反查并提示所有受影响的关联标的（`affected_tickers`）。
  3. **动态 Theme 枢纽目录与上下文向下继承**：`build_theme_hub_catalog(config)` 自动合并 `_themes/*.md` 自定义主题为合法双链节点；`get_decision_dossier` 与 `briefing_engine` 自动把全市场宏观 + 标的关联的行业 Theme 判断与单标的笔记三层拼接（顶层去重注入，不按标的重复抄送），同时保持 `L1`（`qualitative_curator` / `delta_monitor`）严格盲审不读 `04_owner_notes/`。
- **原因**：让“全市场宏观—行业中观—公司微观”回归单一真实来源（Single Source of Truth），改一处宏观或行业判断即可全局联动生效，避免单标的笔记混入重复或相互矛盾的宏观叙事。

## ADR-017：全链路 LLM SSE 流式保活、`briefing_engine` Map-Reduce 断点续跑与 MCP 派单防重
- **日期**：2026-12-13
- **状态**：Accepted（全部落于 `verified` 模块 `qualitative_curator`、`briefing_engine`、`mcp_server`，零触碰 `locked` 底座与第三方依赖）
- **背景**：6 标的网安板块整包简报（`job_b00ed622d795`）曾因 `LlmClient` 采用非流式阻塞请求（`timeout=150s`）与机械重试 3 次，在 `google:gemini-4-neon` 上死等 `4×150s+退避=615s` 后超时失败，迫使外部 AI 手工拆单重派；且 3 标的简报已耗时 149s 逼近超时死线。
- **决策内容**：
  1. **SSE 流式保活与区分超时重试（`LlmClient`）**：默认启用 OpenAI 兼容 SSE 流式传输（`stream=true` + `stream_options={"include_usage": true}`，关闭流式 gzip 缓冲），将 150s 总超时转为“单 chunk 间隔空闲超时 120s + 总墙钟上限 600s”，并支持端点不支持流式参数时自动降级；将 `TimeoutError` 重试上限收紧至 `max_timeout_retries=1`（429/5xx/建连异常仍保留 3 次），同时通过 `observe_llm_stream_progress` 向 `JobManager` 推送实时已生成字数心跳。
  2. **`briefing_engine` 大标的数自动 Map-Reduce + 断点续跑**：标的数 `≤ 3` 走原有单次快路径；`> 3` 自动切入两阶段流水线——Stage A（Map）由 `auditor` 按每 2 家串行完成单公司三分区档案、久期核查、言行对撞与局部双链并逐批落盘数据指纹校验的断点文件（`data/_mcp_state/briefing_checkpoints/`）；Stage B（Reduce）由 `reasoner` 仅基于压缩摘要与 Grade A 横评矩阵完成全局总装、跨公司洞见与 `Theme:` 双链；终稿成功后自动清理断点。
  3. **MCP 运行中同参防重（`JobManager`）**：4 项异步 `dispatch_*` 工具启用 `deduplicate_active=True`（忽略 `tickers` 顺序差异），若队列中已有同参任务在排队或执行，直接复用原 `job_id` 并提示外部 AI 勿重复派发或手工拆单。
- **原因**：从传输层、推理架构层与网关调度层同步根除长报告读超时、大板块 `max_tokens` 截断及外部 AI 误判拆单重复烧钱问题。

## ADR-018：控制面英文统一、Prompt 去偏与可配置双语输出层（`OUTPUT_LANG` / `NOTIFY_TIMEZONE`）
- **日期**：2026-12-14
- **状态**：Accepted（全部改动落于 `verified` 模块 `qualitative_curator`、`briefing_engine`、`delta_monitor`、`mcp_server` 及 `.env.example`，零触碰 `locked` 底座与 `contracts/`）
- **背景**：项目开源后，原有 MCP `instructions`、17 项工具描述、L1/L2 内部 Prompt 及 SMTP 通知均以中文硬编码，且夹带个人习惯暗语（如“撞针”“铁律”“秒回”）、个案标的示例（如 `ORCL`、`MU`、`CHIPS`）及个人部署假设（“QQ 邮箱”/东八区），既增加了外部 MCP 客户端的跨语言理解与风格过拟合风险，也不利于非中文开源用户使用。
- **决策内容**：
  1. **MCP 控制面与工具层全英文**：将 `mcp_server` 的 `_SERVER_INSTRUCTIONS`、17 项工具 Schema/描述、任务进度与提示字段统一重构为克制、中性的机构投研/工程英文，移除“QQ 邮箱”与特定标的示例；同时新增标准 MCP `prompts/list` 与 `prompts/get` 能力（`deep-dive-ticker`、`peer-comparison`、`red-team-audit`、`update-research-note`）。
  2. **L1/L2 英文推理骨架 + Prompt 去过拟合**：将 `qualitative_curator`（`PROMPT_VERSION="3.0.0"`）、`briefing_engine`（`BRIEFING_PROMPT_VERSION="2.0.0"`）与 `delta_monitor` 的系统提示词统一为中性英文骨架，清除个股/个案硬编码与戏剧化人设，并保留 `quote_snippet` 严格逐字英文引文门禁。
  3. **可配置展示输出层（默认 `OUTPUT_LANG=en`、`NOTIFY_TIMEZONE=UTC`）**：通过 `modules/qualitative_curator/locale.py` 读取 `.env` / 环境变量中的 `OUTPUT_LANG`（`en` | `zh`）与 `NOTIFY_TIMEZONE`，控制落盘 Markdown 档案/简报、LLM 叙事字段语言及 SMTP 邮件模板与时区格式（`JobManager` 同时保留 `estimated_finish_at_cst` 向下兼容字段）。
- **原因**：保持“英文控制面与思维链 + 可配置展示输出层”，消除跨语言翻译损耗与个人风格过拟合，同时兼顾开源默认英文体验与中文用户可选中文报告的诉求。

## ADR-019：`metrics_engine` 临时解锁修复拆股历史分位错配、TTM 净回购率滞后与营业利润 XBRL 回退（已重新锁定）
- **日期**：2026-12-14
- **状态**：Accepted（Owner 明确授权临时解锁 `metrics_engine` 实施修复，验收并全库重算后立即恢复 `locked`；`core_store` 与 `contracts/` 零变更）
- **背景**：全库审计暴露出 3 类底层硬指标算账偏差：① Yahoo 10 年日线股价为拆股复权价，而 SEC XBRL 拆股前历史年报股本未追溯复权，导致 `KLAC`（10:1）、`FTNT`（5:1）、`TPL`（9:1）、`GOOGL`（20:1）、`PANW`（6:1）拆股前市值被缩小 5–20 倍，10 年历史分位虚高并锁死击球区自动升级阈值；② `net_buyback_yield` 仅对比最近两年年报而非最新单季同比，导致 `GOOGL`（`+1.74%` vs 真实 `-1.35%`）、`PANW`（`-7.76%` vs `-18.19%`）等 7 家标的滞后或正负反转；③ `ETN`、`KLAC` 未在 SEC `us-gaap` 报出 `OperatingIncomeLoss`，导致 `operating_income`、`ebitda`、`roic` 与 `ev_ebitda` 全空。
- **决策内容**：
  1. **拆股后向校准与连续性门禁（`calculator.py`）**：自最新期间向历史回溯读取 Yahoo `splits` 事件，仅当区间之后存在拆股且乘以拆股倍数显著修复与后一期连续性时才校准历史股本，避免对已在后续 10-K 重述过的年份二次乘除，也绝不误伤无拆股公司的增发/IPO/并购股本跳变。
  2. **真 TTM 季报同比 `net_buyback_yield`（`calculator.py`）**：优先对比经拆股校准后的最新单季与去年同期单季稀释股数，无季报时（如外企 20-F `CHKP`）安全回退最近两年年报对比。
  3. **双向验算营业利润 XBRL 回退（`xbrl_parser.py`）**：仅当 `OperatingIncomeLoss` / `ProfitLossFromOperatingActivities` 均缺失时，提取 `SellingGeneralAndAdministrativeExpense`、`ResearchAndDevelopmentExpense` 与 `OtherNonoperatingIncomeExpense` / `OtherNonoperatingIncome`，以 `GrossProfit - SG&A - R&D` 与 `PretaxIncome + |InterestExpense| - OtherNonop` 双向交叉验算（偏差 ≤ 10% 才采纳），不覆盖已有标准标签；同时确认 `ETN` SBC、`COIN` CapEx、`TPL` CapEx 因原始 10-K/标准 XBRL 未单列而保持诚实 `NULL`。
  4. **验收与重锁**：全部 8 模块 78 项单元测试通过，17 家全库重算完毕且黄金样本 `V`/`MU`/`ORCL` 零回归，`metrics_engine` 立即恢复 `locked` 状态。

---

## ADR-020：临时解锁 `sec_ingestor` 与 `metrics_engine` 支持加拿大 MJDS `40-F` / IFRS，落地中性英文提示词与 `risk_traits` 辅助风控标签，并补齐 `excluded` 追踪分级与击球区严格估值门禁（已重新锁定）
- **日期**：2026-12-15
- **状态**：Accepted（Owner 明确授权解锁 `sec_ingestor` 与 `metrics_engine`，验收完毕后立即恢复 `locked`；`core_store` 与 `contracts/` 零变更）
- **背景**：外部 AI 独立盲区扫描推荐 `FNV`（加拿大 MJDS 发行人，提交 `40-F` 及 IFRS 报表）时暴露三类结构性缺口：① 采集与解析链仅覆盖 `10-K`/`20-F`/`10-Q`/`8-K`/`6-K`，`40-F` 主文档仅封面页、核心 AIF/财报/MD&A 位于 `EX-99.1/99.2/99.3`，且加拿大 IFRS `ifrs-full` 标签缺失 `FinanceCosts`、`DepreciationAndAmortisationExpense`、`LongtermBorrowings`、`NumberOfSharesOutstanding` 等映射；② 英文提示词 `ARCHETYPE_GUIDANCE_EN` 中残存行业示例词（`"payment rails"`、`"interchange"`、`"wafer/"`），且单标的仅靠 4 选 1 互斥原型无法表达跨主题复合风险（如高周期杠杆、高资本开支陡升、预收款驱动 FCF、资源特许权等）；③ `delta_monitor` 缺省 `excluded` 排除池导致全池巡检仍扫描已排除标的，且 `strike_zone` 默认 `auto_escalate=True` 且 `should_escalate_ticker` 未强制校验估值分位上限 `strike_zone_val_pctile`，`list_companies` 亦未暴露 `tracking_tier`。
- **决策内容**：
  1. **加拿大 MJDS `40-F` 与 IFRS 适配（`sec_ingestor` + `metrics_engine` + `qualitative_curator` + `briefing_engine` + `mcp_server`）**：
     - `sec_ingestor`：新增 `40-F` 默认抓取配额（2 份）、`find_40f_exhibits` 提取大体积 `EX-99.1/99.2/99.3`（过滤 `<20 KB` 同意书/合规证明），并在 `manifest.json` 归类为 `sec_10k`。
     - `metrics_engine/xbrl_parser.py`：将 `40-F`、`40-F/A` 纳入 `_VALID_FORMS` 与 `_ANNUAL_FORMS`，补充 `RevenueFromContractsWithCustomers`、`FinanceCosts`、`DepreciationAndAmortisationExpense`、`DepreciationPropertyPlantAndEquipment`、`AdjustmentsForSharebasedPayments`、`LongtermBorrowings`、`NumberOfSharesOutstanding` 等 IFRS 标签映射。
     - `qualitative_curator/slicer.py` 与 `briefing_engine/confidence.py`、`mcp_server/tools.py`：补充 `40-F` AIF/MD&A/Risk Factors 分节正则、催化剂估算表单与 `"40f"` 检索别名。
  2. **中性英文原型引导与 `risk_traits` 辅助风控标签（`core_store`/`contracts/` 零改动）**：
     - `qualitative_curator/locale.py`：清理 `ARCHETYPE_GUIDANCE_EN` 行业锚定词；新增 5 类 `RISK_TRAIT_GUIDANCE`（`cyclical_demand`、`capex_surge`、`commodity_royalty`、`prepayment_fcf`、`leveraged_ma`）及纯 L0 硬指标确定性推导 `infer_deterministic_risk_traits`（严格遵守 `ADR-011`，绝不读取 `04_owner_notes/`）。
     - `mcp_server/owner_notes.py`、`briefing_engine/briefing.py`、`mcp_server/tools.py`：在 `04_owner_notes/`、`propose_owner_note_update`（支持 `append` 并集增量更新）、`read_owner_notes` 与 `get_decision_dossier` 暴露合并后的 `risk_traits`。
  3. **`excluded` 分级与 `strike_zone` 严格估值门禁（`delta_monitor` + `mcp_server`）**：
     - `delta_monitor/policy.py` & `tracker.py`：新增 `excluded` 追踪层级（`rss_enabled=False`、`auto_escalate=False`），全池自动巡检跳过 `excluded` 并汇报 `excluded_tickers_skipped`；`strike_zone` 默认 `auto_escalate=False` 且 `should_escalate_ticker` 强制要求存在有效 `strike_zone_val_pctile` 且满足当前最低估值分位 `<= strike_zone_val_pctile`；`list_companies` 工具输出每家标的 `tracking_tier`、`strike_zone_val_pctile`、`auto_escalate` 及 `tracking_tier_counts`。
  4. **验收与重锁**：全量 8 模块 87 项单元测试 100% 通过，独立临时沙箱实测 `FNV`（`40-F` + `6-K` + IFRS 10 年报/15 季报）采集算账完整通过，黄金样本 `V`/`MU`/`ORCL` 零回归；`sec_ingestor` 与 `metrics_engine` 立即恢复 `locked`。

---

## ADR-021：临时解锁 `contracts/` 与 `core_store` 落地公司原型方案 B（扩至 6 大主原型 + 安全 SQLite 约束迁移 + 两段式原型切换）（已重新锁定）
- **日期**：2026-12-15
- **状态**：Accepted（Owner 明确授权解锁 `core_store` 与 `contracts/`，迁移与验收完毕后立即恢复 `locked`）
- **背景**：在 `ADR-020` 落地 `risk_traits` 辅助风控标签的基础上，股票池扩容暴露出既有 4 主原型（`compounder` / `cyclical` / `transition_capex` / `deep_value`）将轻资产实物特许权收租（如 `FNV`、`TPL`）与高 ROIC 周期性设备/工程复利（如 `KLAC`、`FIX`）全部挤在 `compounder` 中；同时 `contracts/metrics_tables.sql` 的 `companies.archetype CHECK` 约束与上游硬编码白名单阻断了新原型落地，且 `propose_owner_note_update` 缺乏结构化 `archetype` 参数以承载企业跨阶段原型迁移。
- **决策内容**：
  1. **契约扩充至 6 大主原型（`contracts/`）**：
     - 在 `contracts/archetypes.json`、`contracts/curated_knowledge.schema.json`、`contracts/metrics_tables.sql` 与 `contracts/README.md` 新增两类主原型：`real_asset_royalty`（轻资产实物特许权 / 资源收租）与 `cyclical_compounder`（高 ROIC 周期性复利 / 瓶颈设备与工程），既有 4 类原型配置与历史 17 家标的原样保留。
  2. **无损 SQLite 表约束迁移（`modules/core_store/storage.py`）**：
     - 在 `init_workspace` 新增幂等 `_ensure_companies_archetype_check`：检测存量库 `companies` 表 `CHECK` 约束是否包含全部 `archetypes.json` 原型，若缺失则提前提交并在关闭级联外键（`PRAGMA foreign_keys = OFF`）的事务内原子重建 `companies` 并全量拷贝重命名，完成后恢复 `PRAGMA foreign_keys = ON` 与 `PRAGMA foreign_key_check`，避免触发子表 `ON DELETE CASCADE` 误删财报/估值/内部人流水。
  3. **上游契约对齐与两段式阶段切换（`qualitative_curator` + `mcp_server`）**：
     - `qualitative_curator/gate.py` 与 `locale.py` 扩展 `ALLOWED_ARCHETYPES` 及纯净中性英文 `ARCHETYPE_GUIDANCE_EN`。
     - `mcp_server/owner_notes.py` 与 `tools.py` 改为动态读取 `load_archetypes`，并在 `propose_owner_note_update` 新增可选 `archetype` 参数（仅 `scope='ticker'`），使公司随经营阶段切换主原型（如 `compounder ↔ transition_capex`）走严格两段式预览、`_history/` 快照与 `companies.archetype` 同步确认。
  4. **验收与重锁**：生产库 `metrics.sqlite` 事先冷备至 `.backups/20261215_082432/` 后安全迁移通过（`companies=17`、`financial_periods=915`、`valuation_snapshots=37`、`insider_trades=767`、`pipeline_runs=320` 零行丢失），全量 8 模块 88 项单元测试 100% 通过，`core_store` 与 `contracts/` 立即恢复 `locked` 状态。

---

## ADR-022：临时解锁 `sec_ingestor` 与 `metrics_engine` 补齐外企 `6-K` 季报全附件配额与内联 XBRL XML 回退解析（已重新锁定）
- **日期**：2026-12-15
- **状态**：Accepted（Owner 明确授权解锁 `sec_ingestor` 与 `metrics_engine`，验收与重算完毕后立即恢复 `locked`；`core_store` 与 `contracts/` 零变更）
- **背景**：实盘排查 `FNV` 数据时发现：① 财年截止 12 月 31 日故年报至 `FY2025` 属正常，但外企高频将分红/并购新闻稿均作 `6-K` 提交（2026 年逾 20 份），旧 `DEFAULT_FORM_LIMITS["6-K"]=6` 把 `2026-08-12`（Q2）与 `2026-05-12`（Q1）季报挤出配额，且未抓取 `6-K` 中存放 MD&A（`EX-99.2`）与中期财报（`EX-99.3`）的大体积附件；② SEC `companyfacts.json` 未聚合 `FNV` `2026-08-12`（Q2 半年报）随附的 `fnv-20260630x6k_htm.xml` 原生 XBRL 实例文件，导致 `FNV` 季度表停滞在 `2025 Q2`。
- **决策内容**：
  1. **`sec_ingestor` `6-K` 全附件与 XBRL 实例采集（`client.py`、`ingestor.py`）**：
     - 将 `DEFAULT_FORM_LIMITS["6-K"]` 由 `6` 扩至 `16`（本土美股 0 额外请求）。
     - 新增 `find_6k_supplements`（单次请求 `index.json`），对 `6-K` 同时抓取 `EX-99.1`、`>=20 KB` 的 `EX-99.2` / `EX-99.3`（过滤同意书等小文件），以及 `>=50 KB` 的 `*_htm.xml` XBRL 实例文件（登记为 `sec_company_facts`，不混入文本切片与关键词检索）。
  2. **`metrics_engine` `6-K` XBRL XML 回退与连续四季度 TTM 门禁（`engine.py`、`xbrl_parser.py`、`calculator.py`）**：
     - `engine.py` 定位主 `companyfacts.json` 时跳过 `6-K` `_xbrl.xml` 补充文件。
     - `xbrl_parser.py` 新增 `_merge_6k_xbrl_instances`：读取 `sec/6-K/*_xbrl.xml` 中无维度、`USD`/`shares`/`USD/shares` 事实注入 `facts_root`，复用既定标签优先级与最新 `filed` 日期去重。
     - `calculator.py` 为季度 TTM 求和增加 `_are_consecutive_quarters` 校验（4 季跨度 `240–305` 天且相邻间隔 `65–120` 天），防止仅披露半年度 Q2 的外企将跨年非连续季报误相加成假 TTM；同时最新资产负债表与 `net_buyback_yield` 正常采用 `2026 Q2` 最新基准。
  3. **验收与重锁**：全量 8 模块单元测试 100% 通过，`FNV` 实盘补齐下载 30 份新底稿（含 Q1/Q2/Q3 完整 `EX-99.1~99.3` 与 Q2 XBRL XML）并重算入库（`2026 Q2` 营收 `$580.9M`、营业利润 `$445.7M`、净利 `$354.0M`、OCF `$482.5M`、净现金 `$1,014.2M`），黄金样本 `V`/`MU`/`ORCL` 零回归；`sec_ingestor` 与 `metrics_engine` 立即恢复 `locked`。

---

## ADR-023：全仓库系统性历史遗留与潜在缺陷排查、跨模块修复、安全加固及 L0 重新锁定（已重新锁定）
- **日期**：2026-12-15
- **状态**：Accepted（Owner 明确回复“解锁。把这些问题全部解决”临时解锁 L0 锁区与 `contracts/`，连同 `verified` 模块、测试用例与文档一并完成修复与验收后，`core_store`、`contracts/`、`sec_ingestor`、`market_ingestor`、`metrics_engine` 立即恢复 `locked`）
- **背景**：对全部 8 个 Python 模块、`contracts/`、`deploy/` 与线上 20 家公司 `metrics.sqlite` 执行端到端审计时，定位出四类历史遗留与潜在问题：① **L0 确定性算账与解析**：`PANW`（`2023-04-30` 长期债务与可转债标签同池相加导致 `total_debt` 翻倍至 `7.36B`）、`ETN`（FY2014/FY2015 `Revenues=0` 与 `SalesRevenueNet` 同填报日被误留 0）、`ORCL`（10-K 中 3 个月 `fp='FY'` 混入年度且导致 FY2022 Q4 营收被替换成 `42.44B`）、`KLAC`（非可加每股指标 `eps_diluted` 跨年做减法算出 `-22.6`）、`GEN`（财报重述致 Q4 反推营收为 `-1.065B`）、`CHKP`（FY2024 投入资本仅 `$5.6M` 接近 0 奇点算出失真 `roic=136.09`）、`CME`（`ttm_val` 在 `use_quarterly_ttm=True` 时混用陈旧年报 `ebitda` 致 `ev_ebitda > ev_ebit`）、以及 `summary_comparison.csv` 单只重算仅保留 1 行；② **文件并发与数据采集边界**：`core_store` 等模块缺少 `file_lock` 与 `mkstemp + fsync + os.replace` 原子写、密钥 `repr` 脱敏、`deflate`/截断流重试、`market_ingestor` 合法 `range` 白名单与 `NaN/Inf` 校验、`40-F` 仅抓封面页未优先切片 `EX-99.1~99.3`；③ **L1/L2 隔离、上下文截断与门禁健壮性**：`qualitative_curator`（`auditor` 默认 `8192 -> 16384`、已计费 `length` 用量丢失与 SSE 提前断流未重试、盲审 SQL 未覆盖 `risk_traits` 所需列、`_extract_compact_risk_snippets` 参数错配）、`briefing_engine`（`gather_ticker_dossier_inputs` 缺 `include_owner_notes=False`、`4Q` TTM 缺连续性及 `total_debt`/`cash` 判空、`window_days > 45` 催化剂上限锁死、`evidence_links` 并发写竞态）、`delta_monitor`（RSS 时区伪 UTC、2MB 读取上限、`Stage B auditor` 失败吞掉 `Stage A`、`save_baseline` 早于 AI 评估落盘）；④ **MCP 网关安全与状态一致性**：`oauth.py`（开放式 `redirect_uri` 校验、无 CSRF 令牌/暴力密码限流、无 DCR 数量上限、`refresh_token` 未轮换、`0o644` 存储权限）、`server.py`（chunked 负长度、无 socket 超时、未认证大包排空、`X-Forwarded-*` 未消毒）、`jobs.py`（`overall_status='failed'` 任务误标为 `succeeded`、ETA 未优先最新样本）、`owner_notes.py`（`THEME_AI_` 与 `THEME_AI_CapEx_` 回滚前缀碰撞、未确认数据库原型误翻confirmed标志）。
- **决策内容**：
  1. **契约与 L0 存储/采集底座（`contracts/` + `core_store` + `sec_ingestor` + `market_ingestor`）**：收紧 `TICKER_RE` 与路径穿越校验，提供可复用 `file_lock`、`atomic_write_text/bytes`、WAL+`busy_timeout=30s` 及原子 `INSERT ... ON CONFLICT`；补全 `.env` 报错与 `LlmEndpoint` 密钥脱敏；保留中国内地云端 Yahoo `curl --http2` 429 回退并增加 `deflate`/`zlib` 重试、`ALLOWED_RANGES`、损坏缓存自愈与 `40-F/6-K` 附件去重分级。
  2. **L0 算账引擎（`metrics_engine`）**：拆分 `debt_total_fallback` 取最大值防可转债重复计入；优先非零营收与 `filed > +30d` 规则并过滤 3 个月 `fp='FY'`；禁止非可加 `eps_diluted` 做季度减法、统一对齐 `start` 日期并拦截重述负 Q4；为 `roic` 增加非空债现前提与 `max(1e6, 0.05*|OI|)` 奇点保护；禁止 `ttm_val` 混用陈旧年报；全库 `summary_comparison.csv` 导出全部 DB 标的并在 `engine.py` 清理重算后的孤儿期间/交易行。
  3. **L1/L2 定性、简报、监控与 MCP 网关**：补齐 `40-F EX-99.1~99.3` 切片优先、计费先于抛错落账、盲审隔离 `include_owner_notes=False`、`briefing_engine` 4Q 连续性/单锁合并写与 `max_tokens=32768` 修复、`delta_monitor` 延迟提交基线与阶段隔离；完成 `mcp_server` OAuth 2.1（PKCE/DCR 上限/CSRF/防爆破/Token 轮换/`0o600`）、HTTP chunked 与超时防护、`jobs.py` `overall_status=='failed'` 与日志异步隔离、`owner_notes.py` 正则锚定快照回滚及 `_search_raw_filings` 路径沙箱化。
- **验收与重锁**：
  - 全量 8 模块离线单元测试 **104/104**（`core_store` 13、`sec_ingestor` 11、`market_ingestor` 7、`metrics_engine` 15、`qualitative_curator` 14、`briefing_engine` 13、`delta_monitor` 12、`mcp_server` 19）100% 通过。
  - 线上全库 **20 家公司** 0 LLM Token 重算全部成功（`issues=[]`），`PRAGMA integrity_check == ok`、`foreign_key_check == []`、`summary_comparison.csv` 完整覆盖 20 行，`PANW`/`ETN`/`ORCL`/`KLAC`/`CME`/`GEN`/`CHKP` 异常指标全部修复，黄金样本 `V`/`MU`/`ORCL` 零回归，`FNV` `40-F EX-99.1~99.3` 正常入包。
  - `core_store`、`contracts/`、`sec_ingestor`、`market_ingestor`、`metrics_engine` 恢复 `locked` 锁定状态。

---

## ADR-024：1.0 最简 MVP 完工归档，取消“保持轻量”全局限制并正式转入 2.0 阶段（修订 ADR-003）
- **日期**：2026-12-17
- **状态**：Accepted（Owner 明确指令：删除“保持轻量”工作原则，标记 1.0 最简 MVP 完工并转入 2.0 阶段）
- **背景**：
  1. **1.0 最简 MVP 交付完成**：项目已完整交付 8 大模块（`core_store`、`sec_ingestor`、`market_ingestor`、`metrics_engine`、`qualitative_curator`、`briefing_engine`、`delta_monitor`、`mcp_server`），实现纯标准库部署、20 家实盘标的采集算账与 L1 盲审、`evidence_links` 双链证据网、动态巡检漏斗与远程 Streamable HTTP + OAuth 2.1 MCP 网关闭环；
  2. **1.0 架构天花板暴露**：在真实投研与压力测试中暴露出两类核心问题——① **财务分析 vs. 逻辑分析失衡**（系统高度偏重确定性财务审计，而对跨行业技术范式、商业模式逻辑门及“逻辑评级 vs. 调度档位”正交分离缺少一等公民级建模）；② **逻辑的时间维度缺失**（财务是不可篡改、Append-Only 的历史时间序列，而逻辑随现实不断演化、推翻与失效；仅靠纯文本覆盖 + 静态双链合并无法优雅支撑逻辑版本号、上游变更级联标脏、到期检视点、演变复盘与证据边失效）。
- **决策内容**：
  1. **标记 1.0 最简 MVP 正式完工（V1.0 Baseline Complete）**：现有 8 模块及既有契约作为稳定可运行的 1.0 基线归档，锁区模块（`core_store`、`contracts/`、`sec_ingestor`、`market_ingestor`、`metrics_engine`）在未发起 2.0 契约升级 RFC 前维持锁定，确保在役研究流水线零中断。
  2. **废除“保持轻量 / 极简优先”全局约束（修订 `ADR-003` 与 `STANDARDS.md`）**：
     - 从 `STANDARDS.md` 删除“极简优先（KISS & Plain-Text First）”及“严禁引入 Web 前端、微服务、消息队列、Docker、外部数据库或复杂编排框架”等 V1 限制条款；
     - 2.0 阶段不再以“零第三方依赖”或“纯手工文本凑合”为教条：在遵守“确定性与 AI 边界严格隔离”“数据可溯源可审计”“第三方依赖需说明理由并锁定版本”“尊重当前宿主服务器物理资源上限（`AGENTS.local.md`）”的前提下，允许按需引入合适的存储引擎、状态机模型、可视化界面或外部依赖。
  3. **2.0 阶段核心演进主线（待分步立项）**：
     - 独立建模**逻辑分析层**（先过逻辑门再进财务重库，正交分离逻辑定性结论与财务调度状态）；
     - 为全部研究逻辑建立**时间维度模型**（逻辑有效期/检视时间点、上游宏观/主题变更对下游的级联标脏、逻辑演变与证伪复盘账本、以及双链证据网的生命周期失效机制）。
- **原因**：1.0 的使命是“低成本验证四层隔离与确定性财务底座是否跑通”，该使命已达成；进入 2.0 后，工程约束应服从于解决真实的投研认知痛点（逻辑建模与时间维度），而非被过时的“轻量教条”绑住手脚。
