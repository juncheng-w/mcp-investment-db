# ADR-036：统一三轴时间与粒度契约 + 单并发 SQLite 任务时间表

- **状态**：`Accepted`
- **日期**：2026-12-25
- **关联 RFC**：[RFC-011](../rfcs/RFC-011-unified-time-contract-and-task-scheduler.md)
- **是否触碰 `locked` 锁区**：`否`（零锁区改动、零新增第三方依赖）

---

## 1. 背景

1. 原 `harness-tracker.timer` 仅在每日 `06:30` 固定执行一次 `daily_patrol`，无法承接历史积压任务、预约任务或应对欧亚高峰重叠期的正常 Google `HTTP 503`/`429` 瞬态拥堵。
2. 全系统跨模块进入 `V3.4` 三舱共享时间轴与日线 K 线分析前，需先统一时间轴语义、UTC 编码、自然粒度枚举与 PoT 前向对齐算子，而不强行将低频财报物理插值为日频。

## 2. 核心决策

1. **L0 统一时间与粒度契约（`modules/causal_ontology/time_contract.py`）**：
   - 确立三条正交时间轴：`valid_time` / `known_at` / `system_time`，内部统一 `UTC ISO-8601`；
   - `normalize_iso_date` 严格把含时区偏移的时间戳先转 UTC 再取日期（防负偏移跨日偷看未来）并拒绝尾部垃圾；
   - 保留 6 级自然粒度（`event/daily/weekly/monthly/quarterly/annual`），扩展 `CALENDAR_TYPES` 增加 `ops_schedule`；
   - 提供 `align_as_of_locf`（严格 `known_at <= as_of` 且 `valid_date <= as_of`、显式 `is_stale` TTL、绝不填 `0`）与 `compute_next_schedule_utc`（支持 IANA 时区、DST 与月末 28/29/30 截断）。
2. **L2 单并发 SQLite 任务时间表（`modules/pipelines/scheduler*.py`）**：
   - 采用纯 Python 标准库 `sqlite3` (WAL) + `zoneinfo` + `fcntl.flock`，落于 `data/_mcp_state/scheduler.sqlite`（`VIRTUAL` 模式硬禁写）；
   - 默认幂等种入 `tpl_daily_patrol`（每日 `06:30` CST）与 `tpl_weekly_drift_review`（每周一 `07:00` CST，仅扫描）；新模板首次物化仅回看 `18h` 防误补跑往期；
   - 瞬态 `503/429/Timeout` 转 `waiting_retry` 并按 `+30m → +2h → +4h → +6h`（最多 5 次）退避，`backoff_policy='none'` 禁零延迟重试；`recover_stale_leases` 累加 `retry_count` 并写入 `scheduler_runs` 防 OOM 死循环；
   - `daily_patrol` 仅在 `done` 或终态 `failed` 发送邮件，避免 `waiting_retry` 告警刷屏；
   - tick、CLI 手动 `run` 与 Web Console 手动 `run` 统一共享 `scheduler.lock`；将 `cycle_eval_8cp` 注册为第 8 条管线并兼容 `summary.json`。
3. **运维与前端**：
   - `harness-tracker.timer` 切为每 15 分钟轻心跳（`tick --max-tasks 1`，无任务秒退，保留 `MemoryMax=384M`）；
   - Web Console「管线中心」新增「任务时间表」子页签与 `/api/ui/pipelines/schedule*` 接口（复用 401/CSRF、错误与路径脱敏、`max_retries` 0..20 限幅、异步竞态与卸载守卫）。

## 3. 后果与约束

- **正面**：正常高峰 `503` 自然由时间表消化，无需过度改造 `llm_client.py` 混用付费兜底；`TD-009` 收窄为低优的多免费 Key 池待办。
- **实机验证**：定时器启动即自动物化并认领 `daily_patrol`（`133.2M / 384M`），并发 `tick` 正确返回 `skipped_locked`；`tsk_20261225_152356_a0265e`（`cycle_eval_8cp --with-ai`）已排队待接力自动执行。
