# 2.0 动态执行看板（BOARD.md）

> **定位**：极薄“活状态机”（体积上限 `< 12 KB`）。只保留**当前活跃聚焦、未清技术债与待复核黄灯决策**；历史切片、已消债务与已确认决策统一归档于 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)，已生效架构决策见 [DECISIONS.md](../DECISIONS.md)。

---

## 1. Current Focus（当前聚焦）

- **Last Verified Baseline**：`v2.3.0+`（全库 `31/31` 实体、`133` 条活跃预期、`71` 条上游边 `drifted=0`；`macro_ingestor` `16/16` 全 `[OK]`（含 Win11 推送 `eia_v2` SPR）且 `7` 条生产规则在线；`event_bridge` 已落库 `35` 条真实 `claim_event_impacts` 激活 `8` 条 `event_watch` 规则）
- **Active RFC**：`无`（按 Owner 指示，2.0 结构化与前端交互采用“边讨论边改”敏捷切片推进，不写重型 RFC；涉及锁区时仍须 Owner 拍板）
- **Active Branch**：`main`

---

## 2. Active Slices（当前切片队列）

| Slice | 任务目标 | 状态 | 允许触碰范围 | 反偷懒红线 | 关联 Commit |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `2A-Pilot` | 三态生命周期实体模型 + `claim_rules` 独立扩展表与 PoT 评估器 + MCP 高信噪比投影 + 前端实体详情工作台 + Horizon 渐进染色对齐（样板 `GOOGL` / `Theme:Hyperscaler_AI_CapEx` 已落库验真） | `DONE` | `modules/logic_vcs/`, `modules/mcp_server/`, `modules/web_console/` | 零触碰锁区；严格 PoT `filing_date <= as_of` 且按 `period_end_date DESC` 排序；守住 ADR-030 双轨隔离与单文件 `<500L` | *(本轮提交)* |
| `2C-Drift` | 上游变更漂移边廉价分诊与一键对齐闭环（`logic_distiller drift-check` / `drift-align`；全库 `drifted` 已由 `38` 清零至 `0`） | `DONE` | `modules/logic_distiller/` | 0 Token 过滤纯结构/时间戳/`confirm_review` 变更；仅实质变化边调 `triage`；绝不自动改 `IMPACTED` 正文 | `3f1fb41` |
| `Macro-S1/S2` | 零月费可插拔 `modules/macro_ingestor/`（5 适配器 + 双时态库 `macro_series.sqlite` + `doctor`/`sync` CLI）与 `filing_fact.series_key` 接通（冷备 `.backups/20261223_165752/`） | `DONE` | `modules/macro_ingestor/`, `modules/logic_vcs/`, `scripts/gates/isolation.py`, `ARCHITECTURE.md` | 零锁区零依赖；严格 `vintage_date <= as_of` 与密钥脱敏；向后兼容 `_eval_filing_fact` | `844222b` |

> 状态枚举：`TODO` / `IN_PROGRESS` / `IN_REVIEW` / `DONE` / `BLOCKED`

---

## 3. Session Handoff Notes（新对话接力备忘）

- **刚刚完成了什么**：
  - 在 `ROADMAP.md` 远期愿景补录“情报分析‘上帝系统’预言机（AI 驱动的全自动化军用级情报分析系统）”；
  - 生产库冷备并启用 `logic_claims`、`claim_event_impacts` 与独立扩展表 `claim_rules`；
  - 落地三态生命周期（`standing` 演进 / `guardrail` 哨兵 / `forecast` 赌注）、确定性 PoT 三通道规则评估器（`metric_rule` / `filing_fact` / `event_watch`）、MCP 投影与 2 个新工具（总数 `26 → 28`）；
  - 落地前端实体详情工作台（`#entity/<scope>/<target_id>`，支持人类点击保存直写 `logic_vcs`）并打通 Dashboard/Horizon 入口；
  - 对齐 Horizon 时空图：接入 `rule_verdict` 三色灯、改为以 `NOW` 为界的两段式渐进染色（未来保持冷灰），并实现中英文精准像素测宽与宽条内置/短条外置防叠字；
  - 跑通 `Theme:Hyperscaler_AI_CapEx`（5 claims / 4 rules）与 `GOOGL`（6 claims / 9 rules）双样板并重启 `harness-mcp` 验真（`scripts/verify.py` 13 suites / 208 tests PASS）。
  - **评估器与投影修复（`6536205`）**：`metric_rule` 新增 `min_period_end_date` 过滤（未出报返回 `unverified`，防上季已知值误判下季预测红灯）；`event_watch` 零关联事件改为 `unverified`（杜绝静默变绿）；`render_entity_markdown` 去除双 `#` 标题与重复头部元数据（`13 suites, 209 tests PASS`，已重启 `harness-mcp`）；
  - **全仓库模块级 Intent 收口（`c831a1f`、`bb94988`、`8e79b00`）**：按方案 A 在 6 个 `verified` 模块及 5 个 `locked` 模块（经轻量 `RFC-006` 授权并已完结重新锁定）`README.md` 顶部统一补齐「设计意图与反面测试（Intent）」，并同步 `logic_vcs`/`web_console`/`mcp_server` 运行态说明；
  - **GOOGL 样板规则与审计基线收口（冷备 `.backups/20261223_134700/`）**：停用旧假红灯 `rul_160f165878854c` 并重建带 `min_period_end_date: "2026-12-31"` 的 `rul_058a3be3b3544d`（`rules_breached: 1 → 0`）；补建 Cloud（RPO 确收/YoY/OPM）、Search/Services 及表外重大采购承诺（`$924.4B`）共 6 条 `filing_fact` 规则，并在 `rul_dffa57e847564f` 补录完整股债融资与治理明细。
  - **Batch 1–4 结构化迁入（23 份）**：完成 `macro:MARKET`、其余 8 个主题及 `MSFT/ORCL/KLAC/ANT/ETN/FIX/TPL/FNV/LIN/V/CME/MCO/COIN/GEN` 迁入三态生命周期与 `claim_rules`（冷备 `.backups/20261223_batch_migration/`）；
  - **新增 `modules/logic_distiller/`（`a308ecd` + 本轮 `expected_verdict_now` 语义对账）**：独立 L2 低成本逻辑蒸馏器（`owner_note` 锁 `private` 禁免费层、`external_article` 走 `public` 免费链禁写 `04_owner_notes/`），含非 `NULL` 菜单注入、PoT 内存试算、`expected_verdict_now` 确定性对账防 `op` 写反及 1 次修复；
  - **Batch 5 网安股蒸馏并落库（5 份，冷备 `.backups/20261223_cybersec_apply/`）**：`PANW / FTNT / CHKP / FFIV / RBRK` 经 `logic_distiller` 实测蒸馏（总花费 ~¥0.77，平均 ~¥0.10/篇）并通过零额外成本 `apply` 落库（补齐了 `FTNT` 被 40 字限制拦截的 DIO/FCF 利润率红线）；
  - **`MU` 提案融并并完成 `31/31` 全量覆盖（冷备 `.backups/20261223_mu_final/`）**：先提交 `prop_MU_56a1e1d63d`（`c4e254c592`），再用升级 `expected_verdict_now` 门禁的 `logic_distiller` 一次直过蒸馏并落库（`2bf1c0407d`，`6 claims / 13 rules`，花费 `¥0.146`，0 遗漏数字）；
  - **新增 `drift_review.py` 并全库漂移归零（冷备 `.backups/20261223_drift_align/`）**：0 Token 自动识别结构瘦身与 `confirm_review` 纯指针对齐，仅实质变化边调 `triage`（`private` 链）；实盘分批对齐 `Theme:Hyperscaler_AI_CapEx`、`GOOGL` 及级联 8 个下游标的，`aligned=71`、**`drifted=0`**、`pending=0`、`logic_vcs verify` 全绿。
  - **新增可插拔零月费 `modules/macro_ingestor/` 并接通 `claim_rules`（`844222b` / `a2d6fe5`，冷备 `.backups/20261223_165752/`）**：三层解耦（规范 ID ↔ `catalog.json` 降级链 ↔ `SeriesAdapter` 协议），内置 `fred_api`（ALFRED 精确 `vintage_date`）/`fred_csv`/`eia_v2`/`treasury_fiscal`/`yahoo_v8` 及 `import` 子命令与 [win11_push_eia_spr.ps1](../deploy/win11_push_eia_spr.ps1)；Owner Win11 首次推送 `263.108 M bbl` 已入库，全库 **`16/16` 序列 `[OK]`**、7 条生产规则全走 `macro_series` 且 `stale=False`。
  - **打通 `event_inbox.jsonl → claim_event_impacts` L2 闭环（`5ee36b0`/`a2e394f`，冷备 `.backups/20261223_200933/`）**：新增 `event_bridge.py`（零改 L1、`private`、`impact_on_thesis`+`expected_light` 对账、`yahoo_rss` 上限 `challenges`），花费 `¥0.164` 落库 **35 条**激活 **8 条 `event_watch` 规则**；已新建 [PROMPT_ENGINEERING.md](PROMPT_ENGINEERING.md)（`dd28473`）。
  - **新增 `filing_extractor.py` 回填本地 SEC 财报附注（`8dbac2e`，冷备 `.backups/20261223_212242/`）**：遵守 [PROMPT_ENGINEERING.md](PROMPT_ENGINEERING.md)，0-Token 关键词切片（全局按 `filing_date DESC` 排）+ `private` 链抽取 + 磁盘逐字引文/`_value_supported_by_quote` 数值绑定/单位/`expected_light_now` 对账 + `apply-facts` 防未来与防倒灌；实盘花费 `¥0.035` 精确回填 `4/9` 条缺失 `filing_fact`（`CHKP`/`FFIV`/`FTNT`/`MU` 全 `safe` 且 `stale=False`），其余 5 条诚实报 `not_found_in_snippets`。
  - **新增共享 L2 `modules/pipelines/`、挂接每日定时巡检与前端「管线中心」面板**：打包 6 条管线（`daily_patrol` / `macro_sync` / `tracking_cycle` / `event_bridge` / `filing_backfill` / `drift_review`）；`deploy/harness-tracker.service` 切换至 `python3 -m modules.pipelines run daily_patrol`（`06:30` CST，串联 `macro_sync` 跳过外部推送源 `eia_v2` → `tracking_cycle --with-sec` → `event_bridge auto_apply=True`，单步故障隔离且保留 SMTP 日报）；`modules/web_console/` 新增第 4 个标签页「管线中心」（`/api/ui/pipelines*`，单并发 `JobManager` 派单 + 报告预览弹窗 + 0-LLM 勾选应用，`filing_backfill` 保持按需手动）。
- **下一步入口**：
  1. 可升级一手事件源（Federal Register / DOJ / 主题 Google News RSS）补齐无 Ticker 主题与宏观事件；
  2. 在「管线中心」按需手动复核/运行 `filing_backfill`（补齐 `include_existing` 或新标的财报后）与 `drift_review`。
- **明确提醒**：
  - `claim_rules` 当前作为 `modules/logic_vcs` 独立扩展表运行（未动锁区 `contracts/`）；待字段经实战稳定后再集中收口进 `contracts/`。
  - 已完结的 `RFC-001`–`RFC-005` 详细状态与决策已统一收口至 [DECISIONS.md](../DECISIONS.md)（`ADR-025`–`ADR-030`）与 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

---

## 4. Open Tech Debt（未清技术债台账）

| Debt ID | 模块 / 路径 | 问题描述 | 风险等级 | 计划清理时机 |
| :--- | :--- | :--- | :--- | :--- |
| `TD-002` | `modules/briefing_engine/briefing.py` (1734L) | 单文件过大，混合数据组装、Prompt 构建、Map-Reduce 与渲染 | Medium | 触及简报 2.0 改造前先拆层（Epic 2B） |
| `TD-005` | `tracking_tier` / `risk_traits` 契约散落 | `ALLOWED_TRACKING_TIERS` 定义在 `delta_monitor/policy.py`，`RISK_TRAIT_GUIDANCE` 定义在 `qualitative_curator/locale.py`，尚未收口到 `contracts/` 单一事实源 | Medium | 2.0 契约升级 RFC 时统一收口到 `contracts/`（Epic 2B） |

---

## 5. In-Flight Decisions Log（待复核黄灯决策）

> 规则见 [INTENT.md](../INTENT.md) 第 3 节；Owner 验收确认后移入 [BOARD_ARCHIVE.md](BOARD_ARCHIVE.md)。

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| *(当前无待复核项)* | — | — | — | — | — |
