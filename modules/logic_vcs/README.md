# `modules/logic_vcs` — L2 不可变逻辑版本库、三态生命周期与规则评估引擎

## 设计意图与反面测试（Intent）
- **为什么存在**：把投资逻辑的“慢变量底盘、长期红线、限时赌注、验证规则与历史演变”拆成不可篡改、可按时间点回放的结构化单一事实源（SSOT），让 Markdown 回归简洁叙述而非易过期的流水账。
- **核心取舍与不变量**：
  - 历史提交、`logic_claims` 终态与正文严格 Append-Only；回退只能新增 `revert` 提交。
  - **严格 Point-in-Time**：财报先按 `filing_date <= as_of` 过滤再按 `period_end_date DESC` 排序；挂在未来窗口的 `metric_rule` 应配 `min_period_end_date`，未出报前返回 `unverified`。
  - **诚实三色灯**：规则评估只读亮灯、绝不擅改 `logic_claims` 正式状态；`event_watch` 零关联事件时返回 `unverified`，仅在有 ≥1 条事件且无挑战/证伪时判 `safe`。
  - **高信噪比投影**：`render_entity_markdown` 统一输出单 `#` 标题与状态栏，剥离已渲染的重复头部元数据与末尾 Append-Only 日志（同时保留非重复备注与缺失字段，绝不丢信息）。
- **反面测试（写成这样就偏了）**：把 `filing_fact` 阈值/日期埋回散文不建规则、拿上季已知负值判下季预测红灯、把“0 条事件”标成绿灯 `safe`、在投影里重复堆双标题与两份元数据、在 L0/L1 导入本模块、或在本底座反向导入 `mcp_server` / `web_console`。

## 职责与隔离边界
- **所属层级**：`L2`（共享领域底座与意图管理层）。
- **默认数据库路径**：`data/04_owner_notes/_vcs/logic_vcs.sqlite`（天然继承 `ADR-011` L1 盲审隔离；`L0` 与 `L1` 严禁导入本模块或访问该路径，由 `scripts/verify.py` 静态拦截）。
- **核心契约（SSOT）**：
  - `contracts/logic_vcs_tables.sql`：终局 6 张核心表（`logic_blobs`、`logic_commits`、`commit_context_snapshots`、`commit_upstream_refs`、`logic_refs`、`logic_tags`）及防篡改触发器；
  - `contracts/logic_claims_tables.sql`：`logic_claims` 与 `claim_event_impacts`（未来预期与事件冲击）；
  - `contracts/logic_vcs_vocab.json`：受控词表单一事实源（含 `scopes`、`action_types`、`stances`、`claim_types`、`impact_directions` 等）；
  - 独立扩展表 `claim_rules`（当前定义在 `rules.py`，待字段稳定后收口至 `contracts/`）。
- **额外不变量**：仅 `clock.py` 允许调用墙钟时间，其余文件全部通过 `ClockProtocol` 注入时间。

## 模块结构
- `clock.py` / `vocab.py` / `hashing.py` / `schema.py`：时钟、SSOT 词表校验、内容寻址哈希与 WAL 建库锁
- `store.py` / `refs.py` / `integrity.py`：原子提交、`tag`/`revert` 与全链完整性校验
- `queries.py` / `projection.py` / `context_capture.py`：日志/Diff/时间旅行、PoT 客观快照冻结与时间轴投影
- `claims.py` / `claims_validation.py`：未来预期（`logic_claims`）与事件冲击记录（`claim_event_impacts`）
- `rules.py` / `rule_evaluator.py`：三通道验证规则（`metric_rule` / `filing_fact` / `event_watch`）校验、CRUD 与只读 PoT 评估（支持 `min_period_end_date`）
- `entity_view.py` / `entity_mutations.py`：三态生命周期（`standing` / `guardrail` / `forecast`）实体视图、高信噪比 Markdown 投影与人类直写接口（`ADR-030`）
- `tick.py`：`clock_tick` 健康体检与双态时空图纯 JSON 投影（`build_bitemporal_horizon_view`）
- `genesis.py` / `bridge.py` / `export.py`：创世导入、手工同步、MCP 提交桥与回测宽表导出

## 常用 CLI 命令
```bash
python3 -m modules.logic_vcs status
python3 -m modules.logic_vcs sync             # 预览 Obsidian 等手工编辑
python3 -m modules.logic_vcs sync --apply     # 提交手工编辑为 manual_sync
python3 -m modules.logic_vcs log --scope ticker --target-id V --limit 10
python3 -m modules.logic_vcs diff <commit_a> <commit_b>
python3 -m modules.logic_vcs time-travel --as-of 2026-12-21
python3 -m modules.logic_vcs tag v2.1.0-baseline --note "Initial baseline"
python3 -m modules.logic_vcs verify
python3 -m modules.logic_vcs import-genesis
python3 -m modules.logic_vcs export-backtest --format jsonl --out runs/backtest_wide.jsonl
```
