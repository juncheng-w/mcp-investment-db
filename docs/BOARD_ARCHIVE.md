# 2.0 看板历史归档（BOARD_ARCHIVE.md）

> 本文件保存已完结里程碑的历史切片记录、已清理技术债与已确认的施工中黄灯决策，供审计与回溯使用；日常接手只需阅读极薄活看板 [BOARD.md](BOARD.md)。

---

## 1. 已完结切片历史（`v2.0.x` – `v2.3.0`）

| Slice | 任务目标 | 状态 | 关联 Commit |
| :--- | :--- | :--- | :--- |
| `M2.0-S1` | 搭建 2.0 文档骨架、影响面映射表与 `scripts/verify.py` 自动门禁 | `DONE` | `7db9437` |
| `M2.0-S2` | 落地 Git 提交规范与三道自动 Hook（`git_guard.py` / `auto_commit.py` / `.githooks/`） | `DONE` | `ad61be0` |
| `RFC-001-Design` | 完成 Git-like 逻辑版本管理宽设计（含 `ClockProtocol` & `filing_date` 接缝） | `DONE` | `7db9437` |
| `RFC-002-Design` | 完成虚拟时钟（回拨/前拨/沙箱）与未来不确定性（`logic_claims`）宽设计 | `DONE` | `7db9437` |
| `RFC-003-Design` | 完成模块化前端拆解与「双态时空逻辑图」可视化 MVP 宽设计 | `DONE` | `7db9437` |
| `RFC-004-Design` | 完成轻量 LLM 路由降本宽设计（Free Tier 双 Key 隔离 + Helium + Decisions 概率门控） | `DONE` | `8022bb9` |
| `RFC-004-S1..S4` | 落地 `google_free` 隔离与降级链、Helium/Free 记账、Decisions 门控，实盘清空 132 条积压并重锁 `core_store`（`ADR-025`） | `DONE` | `8022bb9`..`2c6354d` |
| `RFC-001-S1..S5` | 落地 `modules/logic_vcs/` 6 表不可变版本库、PoT 上下文、创世导入、原子桥接、5 个 MCP 工具、红队修复与门禁升级（`v2.1.0` / `ADR-026`） | `DONE` | `7a17b98`..`5a60647` |
| `RFC-005-Design` | 完成 `mcp_server` 咽喉拆包宽设计（`tools.py` + `owner_notes.py`，目标 `v2.1.1`） | `DONE` | `13656c3` |
| `RFC-005-S1..S3` | 拆包 `owner_notes/`（6 文件）与 `tools/`（9 文件 + `ToolGroup` 注册表），加固 L1 相对导入门禁，清债 `TD-001`/`TD-003`（`v2.1.1` / `ADR-027`） | `DONE` | `328e92d`..`72ec2c9` |
| `RFC-002-S1..S5` | 落地 `modules/virtual_clock/`、`logic_claims`/`claim_event_impacts`、`tick.py`、3 个 `clock_tools`、红队加固与门禁升级（`v2.2.0` / `ADR-028`） | `DONE` | `bb2ec04`..`253dcb8` |
| `RFC-003-S1..S4` | 落地 `modules/web_console/`、只读 Horizon API、原生 SVG 时空逻辑图 MVP、红队加固与门禁升级，清债 `TD-004`（`v2.3.0` / `ADR-029`） | `DONE` | `0bc43dc`..`2310af1` |
| `GOV-ADR-030` | 确立 L2 共享底座 + 双轨分治架构（`ADR-030`）、精简 `INTENT.md` 六大原则、新增 `dev_inspect.py` 与 L2 AST 门禁 | `DONE` | `7fa161d`..`a6016d9` |

---

## 2. 已清理技术债

| Debt ID | 模块 / 路径 | 清理摘要 | 完工日期 / 版本 |
| :--- | :--- | :--- | :--- |
| `TD-001` | `modules/mcp_server/tools.py` (2110L) | `RFC-005` 拆分为 9 文件 `tools/` + `ToolGroup` 注册表 | 2026-12-21 / `v2.1.1` |
| `TD-003` | `modules/mcp_server/owner_notes.py` (1326L) | `RFC-005` 拆分为 6 文件 `owner_notes/` | 2026-12-21 / `v2.1.1` |
| `TD-004` | `modules/mcp_server/web_ui.py` (1300+L) | `RFC-003` 迁至 `modules/web_console/`，仅留 33L 兼容薄壳 | 2026-12-21 / `v2.3.0` |
| `TD-006` | `SPEC.md` 局部文案滞后 | `RFC-001-S5` 同步 6 大主原型与零月费 SEC + Yahoo 口径 | 2026-12-21 / `v2.1.0` |

---

## 3. 已确认施工中决策记录

| 日期 | 来源 | 决策点 | 选了什么（及理由） | 放弃的备选 | 状态 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-12-21 | `v2.3.0` (`db7b72e`) | 时空图依赖连线排版 | 依赖弧线独立使用左侧 gutter 通道避让时间刻度（防叠成“鱼骨”） | 保持锚定在首日期刻度下 | `已确认` |
| 2026-12-21 | `v2.3.0` (`9f35bdb`) | 前端静态资源防缓存 | `static_server.py` 自动追加内容哈希 `?v=<hash>` + `Cache-Control: no-store`（防 ES Module 代理缓存） | 仅靠 `no-cache` 响应头 | `已确认` |
| 2026-12-21 | `v2.3.0` (`9cddab6`) | `genesis_import` 展示语义 | 底层库诚实保留 `genesis_import` + `is_backfilled=1`，前端拆分为 `基线导入` 与 `历史快照` | 修改底层枚举或前端统称创世导入 | `已确认` |
| 2026-12-21 | `Owner 访谈` | 人工直改 vs AI 代理写入 | Owner 前端点击保存 = 隐式确认直写 `logic_vcs` 版本链；AI 代理仍强制走 `propose → 确认 → commit` | 前后端一律强制二段式弹窗确认 | `已确认` |
| 2026-12-21 | `Owner 访谈` | 结构化数据 vs Markdown 分工 | 结构化数据为 SSOT（供量化与程序读取），Markdown 退居长文本叙述载体；前端拼装高可读可编辑二级页 | 继续把关键量化字段写死在 Markdown 中 | `已确认` |
