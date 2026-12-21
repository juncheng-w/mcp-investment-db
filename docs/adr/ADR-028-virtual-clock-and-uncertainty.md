# ADR-028：虚拟时钟（过去回拨 / 未来前拨）与逻辑未来不确定性生命周期

- **状态**：`Accepted`
- **日期**：2026-12-21
- **关联 RFC**：[RFC-002](../rfcs/RFC-002-virtual-clock-and-uncertainty.md)
- **里程碑**：`v2.2.0`
- **是否涉及 `locked` 锁区**：仅新增/扩展 `contracts/`（`virtual_clock.schema.json`、`logic_claims_tables.sql`、`logic_vcs_vocab.json` 与 `contracts/README.md`），**零改动**既有 L0 采集/算账底座，完成后 `contracts/` 已恢复锁定。

## 1. 背景与决策
为消除散落墙钟调用、防回拨未来函数泄露、并把面向未来的不确定预期建模为一等公民，系统按 `RFC-002` 落地双轨架构：
1. **L0 `modules/virtual_clock/`**：纯确定性 `ResearchClock`（`live` / `virtual_past` / `virtual_future`）、公网硬闸门、物理隔离沙箱（`runs/_sim_sandboxes/`）与严格 `filing_date <= as_of` 的 PoT 只读视图（`?mode=ro`，不启用存在 WAL 并发风险的 `immutable=1`）。
2. **全链路显式依赖注入（禁止全局 Monkey-Patch）**：`logic_vcs`、`briefing_engine/confidence.py` 与 `delta_monitor/{events,detector,tracker}.py` 均接受可选 `clock` 参数；OAuth、HTTP 超时、SMTP 与 Job ETA 严格保留物理墙钟。
3. **L2 `logic_claims` + `claim_event_impacts`（同库共存于 `logic_vcs.sqlite`）**：
   - 新增 2 张表与 5 个不可变触发器（严禁 DELETE；终态不可改；核心字段 `prob_estimate`/`as_of_date`/`claim_text` 永不可改写；`claim_event_impacts` 仅允许 `resulting_commit_id` 从 `NULL` 一次性绑定）；
   - 7 组新词表并入唯一事实源 `contracts/logic_vcs_vocab.json`，并由 `scripts/verify.py` 自动对账 SQL `CHECK` 约束；
   - `modules/logic_vcs/tick.py` 提供 0 LLM 的 `run_logic_health_tick()` 与面向 `RFC-003` 的纯 JSON 读模型 `build_bitemporal_horizon_view()`。
4. **L2 MCP 控制面与两段式纪律**：新增 `modules/mcp_server/clock_tools.py`（`ToolGroup`，暴露 `get_logic_health_tick`、`list_logic_claims`、`link_event_to_claims`）及 `propose_owner_note_update(claims_ops=...)` 透传；所有预期状态变更均严格走两段式 `propose → Owner 确认 → commit`，`link_event_to_claims` 仅记录幂等冲击且绝不直接改写 `logic_claims.status`。

## 2. 独立红队审查加固要点
- **H1–H2**：新增 `preflight_claims_ops`（并在写事务内复验）阻断跨日 `horizon_end_date < as_of`、同批冲突 `claim_id` 与跨 `scope`/`target_id`/`branch` 劫持；
- **H3–H4**：补齐 `confidence.py` 未来财报与 `424B5` 资本运作过滤；补齐 `tracker.py` / `events.py` 虚拟时钟生产写入硬拦截与 bundle PoT 截断；
- **H5–H6**：`create_virtual_session` 在创建目录前强校验 `sandbox_dir` 不得落入 `prod_data_dir`；移除 `link_event_to_claims(mark_under_review)` 对正式状态的单步直改；
- **M7–M11**：修复 `op='resolve'` 丢弃 `impact_ids`、严格校验 `impact_id` 归属、`pit_reader.py` 去掉 `immutable=1`、视图隐藏未来 `resulting_commit_id`、全量解析含空格时间戳。

## 3. 验证与影响面
- 无新增第三方依赖（纯 Python 标准库 + SQLite）；
- 新增 `scripts/verify.py` L0/裸墙钟/`logic_claims_tables.sql` 契约门禁；
- `ARCHITECTURE.md` 已登记 `virtual_clock` 模块及 `LogicClaim` / `ResearchClock` Impact Map；
- 全量门禁与上线验真通过，Tag `v2.2.0`。
