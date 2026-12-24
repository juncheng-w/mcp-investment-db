# ADR-032：解锁 `metrics_engine` 修复 `filing_date` 比较期滞后 1–2 年问题（已重锁）

- **状态**：`Accepted`
- **日期**：2026-12-24
- **关联规划**：[RFC-007](../rfcs/RFC-007-fix-metrics-engine-first-filing-date.md)、[ADR-031](ADR-031-v2-closeout-and-v3-cycle-lab.md)
- **是否涉及 `locked` 锁区**：**是（仅临时解锁 `modules/metrics_engine/xbrl_parser.py` 与 `tests/test_metrics_engine.py`，commit `b46f915` 后已立即重锁）**。

## 1. 背景与根因
在 V3.0 Slice `3.0-S1` 实测 `2017–2026` 历史回放时捕获重大缺陷：`metrics_engine/xbrl_parser.py` 的 `_dedupe_best_by_period` 为保留重述后的最新数值（`val`）取最新 `filed`，导致 SEC `companyfacts.json` 中次年/后年的**比较期副本**覆写了原报 `filing_date`，全库 **`948 / 1,065` 行（89%）**历史财报披露日滞后 1–2 年（如 `MU`/`ORCL`/`V` 多条滞后 2 年）。

## 2. 决策内容
1. **数值与首报日分离**：保留 `_dedupe_best_by_period` 取最新 `filed` 数值（保留重述修正），新增 `_collect_first_filed_dates` 仅针对利润表流量锚点 `("revenue", "operating_income", "net_income")` 取合法表单且 `filed >= period_end_date` 的最早披露日回填 `filing_date`（Q4 对齐年报首报日，忽略年报 `fp='FY'` 3 个月错标与 `filed < end_s` 脏日期）。
   - *已知权衡*：最早 `filing_date` 与最新重述 `val` 配对仍可能对少数会计准则切换/合并重述期（如 `AVGO` ASC 606、`LIN 2017-12-31`）存在幅度层面的轻量回溯更新，但彻底消除了 1–2 年的时间可用性滞后。
2. **解耦分部成本表匹配（红队审查捕获并修复）**：独立审查发现 `ORCL` 缺失原报 FY25Q2 `10-Q` 时，仅依赖新 `filing_date` 未命中而把 `0.50%` 相近的 Q3 成本错配入 Q2（偏差 `$110M`）。现改为**原报/最新比较期双披露日匹配 + 营收相对误差最小优先**。
3. **验证与回锁**：冷备 `.backups/20261224_113000/metrics.sqlite` 后重算全部 `20` 家生产标的及 `5` 家实验室标的；逐行对账 **`1,065` 行实现 `0` 处数值差异**、**`948` 行 `filing_date` 恢复真实首报日**（`LIN 2017-12-31` 合并壳年报 Q4 对齐至 `2019-03-18` 更安全）；`verify.py --allow-locked-rfc RFC-007` 全绿（`17 suites, 253 tests`），`RFC-007` 已标 `Completed` 并恢复全锁定。
