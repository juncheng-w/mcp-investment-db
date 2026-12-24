# RFC-007：修复 `metrics_engine` 比较期覆盖 `filing_date` 导致滞后 1–2 年问题

- **状态**：`Approved`（2026-12-24 经 Owner 明确指令解锁 `metrics_engine` 修复生产库 `filing_date` 滞后 1–2 年问题）
- **提出日期**：2026-12-24
- **是否涉及 `locked` 锁区或 `contracts/`**：**是（仅解锁 `modules/metrics_engine/` 内 XBRL 解析器与其单元测试，零契约/表结构变更）**
- **允许解锁路径**：`modules/metrics_engine/xbrl_parser.py`、`modules/metrics_engine/tests/test_metrics_engine.py`

---

## 1. 问题根因（Slice `3.0-S1` 实测捕获）
- `modules/metrics_engine/xbrl_parser.py` 的 `_dedupe_best_by_period` 在同一标签下执行 `if candidate["filed"] >= prev["filed"]`，以获取重述后的最新财务数值（`val`）。
- 但在 SEC `companyfacts.json` 中，次年/后年的 `10-Q`/`10-K` 会重复列报上年同期**比较期数据**（数值通常完全一致），导致原报 `filing_date` 被覆盖为 1–2 年后的比较期副本日期。
- 实盘影响：在 `2017–2026` 对照池 `12` 家标的中共检出 **`625` 行**历史财报 `filing_date` 滞后 1–2 年（例如 `NVDA` `2023-04-30` 真实首报 `2023-05-26`，却被写成 `2024-05-29`），严重失真 `virtual_clock` Point-in-Time 回放时效性。

## 2. 最小修复方案
1. **保留数值重述语义不变**：`_dedupe_best_by_period` 继续取最新 `filed` 的财务数值（`val`）。
2. **新增确定性首报日期提取 `_collect_first_filed_dates`**：在 `parse_company_facts` 中针对 `("revenue", "operating_income", "net_income")` 收集每个 `(bucket, period_end_date)` 在合法表单（`_VALID_FORMS`）且 `filed >= period_end_date` 条件下的**最早 `filed` 日期**（排除 `filed < end_s` 脏日期及年报中 `fp='FY'` 的 3 个月错标记录）。
3. **回填 `filing_date`**：年度行优先取 `first_filed_fy[end_s]`；Q4 季度行优先取 `first_filed_fy[end_s]`（与年报披露日对齐）；其余季度行优先取 `first_filed_q[end_s]`；若无匹配则回退 `meta.get("filed")`。
4. **生产与实验室重算**：冷备 `data/02_metrics_db/metrics.sqlite` 后重算全部 `20` 家生产标的及 `5` 家实验室标的，验真 `V` / `MU` / `ORCL` / `NVDA` / `GOOGL` 关键时期 `filing_date` 恢复真实首报日且财务数值零回归。

## 3. 验收标准与回锁
- 新增单元测试覆盖比较期滞后 1 年、数值重述与 `filed` 分离、`filed < end_s` 异常过滤、`fp='FY'` 年报误标过滤。
- `python3 scripts/verify.py --allow-locked-rfc RFC-007` 全绿通过；完成后将本 RFC 状态更新为 `Completed`，同步 `ADR-032`，锁区立即恢复全锁定。
