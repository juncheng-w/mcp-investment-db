# `modules/logic_vcs` — L2 Git-like 逻辑版本管理系统（RFC-001）

## 职责与隔离边界
- **所属层级**：`L2`（驾驶舱与意图管理层）。
- **默认数据库路径**：`data/04_owner_notes/_vcs/logic_vcs.sqlite`（天然继承 `ADR-011` L1 盲审隔离；`L0` 与 `L1` 严禁导入本模块或访问该路径，由 `scripts/verify.py` 静态拦截）。
- **核心契约（SSOT）**：
  - `contracts/logic_vcs_tables.sql`：终局 6 张核心表（`logic_blobs`、`logic_commits`、`commit_context_snapshots`、`commit_upstream_refs`、`logic_refs`、`logic_tags`）及 8 个 Append-Only 防篡改触发器；
  - `contracts/logic_vcs_vocab.json`：受控词表单一事实源（`scopes` / `action_types` / `driver_categories` / `stances` / `confidence_levels` / `holding_horizons` / `source_channels`）。
- **关键不变量**：
  1. 历史提交/正文/快照/上游引用严格 Append-Only，回退仅能通过新增 `action_type='revert'` 提交实现；
  2. 严格 Point-in-Time（财报仅按 `filing_date <= effective_date` 过滤，行情仅按 `date <= effective_date` 过滤；创世回填 `is_backfilled=1` 严禁混入当前估值分位、`tracking_tier` 或知识库哈希）；
  3. 仅 `clock.py` 允许调用墙钟时间，其余文件全部通过 `ClockProtocol` 注入时间（为 `RFC-002` 虚拟时钟预留接缝）。

## 模块结构
- `clock.py`：`ClockProtocol`、`LiveClock`、`FixedClock`
- `vocab.py`：SSOT 词表加载与 scope/date 校验
- `hashing.py`：规范化 Markdown、Blob SHA-256、确定性 `commit_id` 与 unified diff
- `schema.py`：WAL 建库与文件锁
- `store.py`：原子提交（`record_commit` / `record_commits_batch`）
- `refs.py`：单标的/全局快照 `tag` 与非破坏性 `revert_to_commit`
- `integrity.py`：全链完整性校验（触发器、Blob/Commit 哈希、Diff、1:1 快照、无环 DAG、Refs/Upstreams/Tags）
- `queries.py` / `projection.py`：日志、Diff、任意日期 `time_travel` 与纯 JSON 时间轴投影 `build_timeline_projection`（供 `RFC-003` 前端直接消费）
- `context_capture.py`：Point-in-Time 客观上下文冻结器与 Markdown 元数据提取
- `genesis.py`：工作区扫描、`status` / `sync` 手工编辑捕获与幂等 `import-genesis`
- `bridge.py`：对接 `owner_notes.py` 的原子提交与异常补偿回滚桥
- `export.py`：确定性 `JSONL` / `CSV` 回测宽表导出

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
