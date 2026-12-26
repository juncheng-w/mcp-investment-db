# ADR-039：V3.5 盲测口径诚实化、填装溯源 Schema 2.0.0 与生产实盘通用前向台账

- **状态**：`Accepted`
- **日期**：2026-12-26
- **关联 RFC**：[RFC-014](../rfcs/RFC-014-v3-5-eval-honesty-and-prod-forward-ledger.md)（替代已归档初稿 [RFC-014.claude-draft.md](../rfcs/archive/RFC-014-v3-5-validity-hardening-and-forward-ledger.claude-draft.md)）
- **是否触碰 `locked` 锁区**：`否`（零锁区改动、零 `contracts/` 修改、零新增第三方依赖）

---

## 1. 背景

`RFC-010`（`ADR-035`）产出的 0-LLM 基线报出 `restraint 3/3`、`leak=0`、`Spearman=1.0`。核查代码与实跑产物后确认：
1. 0-LLM 模式下原名轨与盲测轨共享确定性节点分与同一规则函数，`Spearman=1.0` 仅是管道恒等式；且现行 `--with-ai` 直接将 `baseline_tier` / `baseline_posture` / `composite_score` 喂给 LLM，存在严重基线锚定。
2. 现有数据包（31 条业务映射中 20 条 `revenue_share=null`、17 条图谱边全部无当时文献出处）与正则规则仍是 v0.1 原型，在 `2023-04` 与 `2023-06` 正例上未将 `NVDA` 推入 Top-5。
3. 历史回放无法彻底消除事后偏见，唯一不可作弊的验证是面向**当前生产库现有标的/主题**立刻冻结可证伪前向预测，交由未来现实打分。

## 2. 核心决策

1. **盲测口径正名与无锚定 LLM 真盲测（Slice 1）**：
   - `synthesizer.py` 新增 `include_baseline=False` 剥离全部确定性档位与分数；`blind_runner.py` 新增 `--independent-blind`、`--tier`、`eval_mode`、`baseline_anchored`、`avg_tier_agreement` 与 `spearman_interpretation="deterministic_composite_score_identity"`。
   - 增加可逆 `F001..Fnnn` `fact_id` 匿名映射（消除 `macro_world_inflation_YYYY-MM` 年份泄露），并修复 `intel_hub/blind_eval.py` 与 `cycle_reasoner/blind_runner.py` 中小数财务比率误报为年份的问题（同时保留 `Dec.2023`/`12.2023`/`end.2024`/`v2.2023` 真实年份拦截）。
   - **真实实跑结果（`cycle_eval_20261226_024641`，`llm_tier=extractor` / `deepseek-flash`，零泄露）**：
     - `restraint_passed = 1/3`（`2017-Q4` 与 `2018-Q4` 均未克制住）；
     - `avg_tier_agreement = 0.8085`（各检查点 `0.50–1.00`）；`avg_top5_overlap = 4.38`。
     - 该结果明确证实：当前 v0.1 推演引擎**尚不具备可靠独立判断力**，仅完成管道与隔离验证。
2. **填装溯源契约 Schema `2.0.0` 与轻量三组消融（Slice 2）**：
   - `modules/causal_ontology/` 新增 `PROVENANCE_BASES` 与必填 `ProvenanceSpec`（非 `analyst_inference` 必带 `evidence_ref` + `evidence_date` 且 `evidence_date <= disclosed_at`），统一升至 `schema_version="2.0.0"`，彻底删除 pre-`2.0.0` 双轨加载分支。
   - 两份数据包如实迁移（零伪造出处）：`compute_cycle_graph.json` 17/17 边标 `analyst_inference` + `authored_with_hindsight=True`；`ai_cycle_business_units.json` 11/31 条本地 FY24/FY25 SEC 文件可核实者标 `filing_disclosed`（路径精确至 `10-K/` 或 `20-F/`），20/31 条标 `analyst_inference`，全部 31/31 如实标 `authored_with_hindsight=True`。
   - **真实审计结果（`runs/pack_audit_latest/provenance_audit.md`）**：
     - 缺 `revenue_share`：`20/31`（64.5%）；时间覆盖空窗：`AMD` `2019-07-01..2021-12-31`（915d）、`NVDA` `2019-07-01..2020-01-26`（210d）；
     - 三组消融：`full`（8/8 活跃、`3/3` 克制）、`no_hindsight`（0/8 活跃）、`filing_only`（1/8 活跃，仅 `2025-Q1`）。
3. **新增 L2 通用生产实盘前向预测台账 `modules/forward_ledger/`（Slice 3）**：
   - 遵循「必要克制」与宇宙现实，通过 `SnapshotSource` 协议解耦 12 家 AI 试验池，直接面向**现有生产库动态发现的 20 家标的 + 9 Theme + 1 Macro**（不硬编码清单）。
   - 只读快照落盘于 `data/04_owner_notes/_vcs/forward_snapshots/`（目录 `0o750`、快照 `0o440`、索引 `0o640`，继承 `ADR-011` L1 隔离），以合法 `milestones` 项 `fwd:<snapshot_id>@<sha8>` 挂接既有 `logic_claims`（零改 `contracts/`）。
   - 强校验必填 `observable_metric`、`falsification_rule`、Owner 显式 `prob_estimate`（禁默认概率）、EN/ZH 禁止买卖/仓位/目标价正则；全链路注入 `ResearchClock`（`VIRTUAL` 模式禁写生产）。
   - 双轨齐备：MCP `get_forward_ledger_report`（只读）+ `propose_forward_claim`（两段式提案，先校验草案再冻结快照，严禁直写 `logic_claims`）；Web 只读面板 `/api/ui/forward-ledger/report`（`#horizon/ledger`）；按需手动/CLI/MCP 触发。
   - **顺带修复存量隐藏缺陷**：`modules/logic_vcs/claims_validation.py` 在两段式提交二次校验时漏读 `milestones_json`，导致 `milestones` 静默丢失；已修复并由端到端 MCP 测试覆盖。
4. **独立红队审查加固（`2148bf7f`）**：
   - 修复 1 HIGH（11 条 `evidence_ref` 补齐 `10-K/` 或 `20-F/`）、6 MEDIUM（刷新旧报告元字段、`propose_forward_claim` 前置校验防孤儿快照、快照 `snapshot_id`/`sha8`/`(scope, target_id)` 匹配与防 `..`/软链、500 行截断显式告警、最新 50 条事实排序、收窄小数年份豁免）及目录权限加固。

## 3. 后果与约束

- **正面**：彻底消除虚假“已验证”指标，亮明 v0.1 引擎的真实基线缺口，并立即启动无法作弊的生产实盘前向时钟。
- **诚实限制**：当前 `intel_hub.sqlite` 历史尚短（`7` 天窗口），`atomic_facts` 尚无 `epistemic_domain` 列；后续若升级引擎 V2（补真实历史分部营收、去事后正则、闭环 `TD-007`），必须采用**不含 `2024-06` 的全新干净样本外集**重新立项验收。
