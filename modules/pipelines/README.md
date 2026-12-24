# `modules/pipelines` — 共享 L2 数据处理管线注册表与编排层

集中注册与编排本系统的 6 条数据处理管线，为 **systemd 每日定时巡检**（`daily_patrol`）与 **Web Console「管线中心」面板**提供单一事实源入口，避免把调度、报告投影与应用逻辑重复散落在 CLI、HTTP 路由和前端代码中。

## 设计意图与反面测试（Intent）

- **单入口复用（ADR-030 共享域服务）**：`mcp_server`、`web_console` 与 `harness-tracker.service` 统一调用本模块的注册表与执行器，不通过 `subprocess` 拼命令，不直接绕过各领域模块读写 SQLite。
- **反面测试 1 — 单步失败不中断下游**：`daily_patrol` 中若 `macro_sync`（外网源波动）抛异常，`tracking_cycle` 与 `event_bridge` 仍必须继续独立执行，并将总状态诚实标为 `partial` 与记录具体错误。
- **反面测试 2 — 外部推送源不伪造成功也不制造 403 噪音**：`eia_v2`-only 原始序列（`energy.us_spr_stocks`）默认在服务器端 `macro_sync` 中跳过 HTTP 拉取，改从 `diagnose_sources()` 读取其真实库存状态并归入 `external_push_series`，既不掩盖过期状态，也不每天刷 Akamai 403 假报警。
- **反面测试 3 — 路径穿越与应用态防呆**：`report_id` 必须匹配白名单正则且解析后位于 `config.runs_dir` 下；执行 `apply` 必须校验 `supports_apply` 与 `report_prefix`，成功后落盘 `applied.json` 清除待审状态。

## 包含管线

1. `daily_patrol` — 每日总巡检（`macro_sync` → `tracking_cycle(refresh_sec=True)` → `event_bridge(auto_apply=True)`）
2. `macro_sync` — 宏观 / 信用 / 指数同步（L0，0 元）
3. `tracking_cycle` — 个股财报 / 行情 / RSS 巡检（L1）
4. `event_bridge` — 事件 → 规则灯号桥接（L2，手动默认 dry-run；每日总巡检内自动应用）
5. `filing_backfill` — 本地 SEC 附注回填（L2，按需手动，dry-run → 审阅 → 0-LLM 应用）
6. `drift_review` — 上游漂移边分诊与对齐（L2，按需手动，dry-run → 审阅 → 0-LLM 对齐）

## 隔离与边界

- 仅属于 **L2 共享编排层**：L0 / L1 模块严禁反向导入 `modules.pipelines`。
- 不触碰任何 `locked` 锁区模块；仅 `modules/pipelines/__main__.py` 在 CLI 层按需导入 `modules.mcp_server.config` 与 `modules.mcp_server.notifier` 以复用代理加载与邮件日报发送。
