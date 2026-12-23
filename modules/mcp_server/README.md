# `modules/mcp_server` — L2 远程/本地 MCP 网关（外部 AI 轨）

## 设计意图与反面测试（Intent）
- **为什么存在**：把投研数据库、共享领域底座与单并发重任务队列安全暴露给外部战略 AI（如网页端/IDE AI），实现与人类前端 `web_console` 能力对等但交互护栏分轨（`ADR-030`）。
- **核心取舍与不变量**：
  - **外部 AI 写操作必须走两段式护栏**：涉及 `04_owner_notes/` 与 `logic_claims` 正式状态变更一律走 `propose → Owner 确认 → commit`，绝不替 Owner 静默落盘。
  - **薄适配层**：只做鉴权、参数校验、投影组装与异步派单，核心逻辑沉淀在 `logic_vcs` / `briefing_engine` / `delta_monitor`；`web_ui.py` 仅作重导出薄壳。
  - **保护低内存共享主机**：重任务一律入全局单并发队列，绝不并发拉起多进程抓取；严禁在输出或日志泄露 `.env` 密钥。
  - **纯英文中性控制面（`ADR-018`）与双向隔离（`ADR-030`）**：MCP 工具定义、`instructions` 与 Prompt 模板严禁出现中文、具体股票代码或地缘政治词（单测硬拦截）；除 `server.py` / `web_ui.py` 薄壳外严禁导入 `web_console`。
- **反面测试（写成这样就偏了）**：给外部 AI 开放绕过提案确认直改 `04_owner_notes/` 的接口、把共享业务规则复制一份写进 MCP 工具函数、跳过 OAuth/鉴权、在请求线程内同步跑全量采集或长推理、在工具 Schema 中塞入中文或具体标的举例。

## 职责边界与目录结构
- **传输协议**：远程 **Streamable HTTP `/mcp` + 内置单人 OAuth 2.1** 与本地 **`stdio`**（零第三方依赖）。
- **子包拆分**：`owner_notes/`（三层笔记读写、提案、提交与回滚）、`tools/`（`ToolGroup` 插件工具注册与查询/跟踪/笔记/派单分组）、`vcs_tools.py`、`clock_tools.py`、`web_ui.py`（兼容薄壳）。

## 暴露工具与模板清单（28 项工具 + 5 项 `prompts` 模板）
1. **同步只读 / 运维查询（`tools/group_query.py`）**：
   - `list_companies`、`get_decision_dossier`、`search_raw_filings`、`get_evidence_links`、`get_latest_briefing`、`get_job_status`、`get_api_cost_summary`
2. **动态跟踪与策略（`tools/group_tracking.py`）**：
   - `manage_tracking_policy`、`ingest_market_event`
3. **三层驾驶舱两段式提交与投影（`tools/group_notes.py`）**：
   - `get_owner_notes`（支持三态实体投影 `rendered_markdown`）、`propose_owner_note_update`、`commit_owner_note_update`、`rollback_owner_note`
4. **后台异步单并发任务（`tools/group_dispatch.py`）**：
   - `check_deltas`、`dispatch_ingest_and_metrics`、`dispatch_curate`、`dispatch_briefing`、`dispatch_tracking_cycle`
5. **Logic VCS 与时间旅行（`vcs_tools.py`）**：
   - `get_logic_history`、`diff_logic_commits`、`time_travel_logic`、`tag_logic_state`、`sync_manual_logic_notes`
6. **虚拟时钟、未来预期与验证规则（`clock_tools.py`）**：
   - `get_logic_health_tick`、`list_logic_claims`、`link_event_to_claims`、`evaluate_entity_rules`、`manage_claim_rules`
7. **MCP 工作流模板（`prompts.py`）**：
   - `deep-dive-ticker`、`peer-comparison`、`red-team-audit`、`update-research-note`、`opportunity-scout`

## 常用运行命令
```powershell
# 1. 生成随机 MCP 密钥与 OAuth 客户端凭据（粘贴到 .env）
python -m modules.mcp_server init-auth

# 2. 启动远程 Streamable HTTP 服务（默认 127.0.0.1:28080）
python -m modules.mcp_server serve

# 3. 本地 stdio 模式（供 Antigravity IDE / Gemini CLI 挂载）
python -m modules.mcp_server stdio

# 4. 测试 QQ 邮箱 / SMTP 连通性
python -m modules.mcp_server test-email

# 5. 运行单元测试
python -m unittest discover -s modules/mcp_server/tests -p "test_*.py" -v
```
