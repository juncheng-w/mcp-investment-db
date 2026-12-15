# modules/mcp_server (Stage 7)

## 职责边界
- **只负责**：用零第三方依赖的 Python 标准库把全套私有投研数据库暴露为标准 **MCP Server**（同时支持远程 **Streamable HTTP `/mcp` + 内置单人 OAuth 2.1** 与本地 **`stdio`**），遵循 `ADR-011` 四层视野隔离与驾驶舱两段式确认规范。
- **严禁做**：不修改 `locked` / `verified` 业务模块；绝不在 `04_owner_notes/` 未获 Owner 确认前静默写入；重任务统一入全局单并发队列，避免 3.6 GiB 云服务器 OOM。

## 暴露工具与模板清单（18 项工具 + 5 项 `prompts` 模板，全量标注标准 MCP `annotations`）
1. **同步只读 / 秒回（0 LLM Token，声明 `readOnlyHint: true`）**：
   - `list_companies`、`get_decision_dossier`（混入 note-only 标的时优雅降级返回笔记摘要而不连坐整批报错）、`get_owner_notes`（支持 `macro`/`theme`/`ticker`/`all` 直接读笔记原文，兼容 note-only 标的）、`search_raw_filings`（`doc_types` 兼容 `10-K`/`10-Q`/`8-K`/`DEF 14A`/`transcript` 别名）、`get_evidence_links`、`get_latest_briefing`
   - 运维专用只读工具（仅在显式询问后台任务/开销时调用）：`get_job_status`、`get_api_cost_summary`
2. **增量监控与动态实时跟踪（ADR-015）**：
   - `check_deltas`（默认纯确定性 `with_ai=false`，可按需开 AI 与提交基线）
   - `manage_tracking_policy`（查看/同步/调整各标的 `core` / `strike_zone` / `watchlist` 优先级与击球区预算门控）
   - `ingest_market_event`（向事件收件箱投喂突发新闻或行业动态，支持单标的、`tickers` 数组及按 `theme_id` 跨公司扇出，可选立即由 `flash-lite` 撞针）
3. **三层驾驶舱两段式提交与后悔药（ADR-011/016）**：
   - `propose_owner_note_update`（支持 `scope="ticker" | "macro" | "theme"`、`patch_mode="replace" | "append"`、`section_edits` 局部精准替换与确定性 `diff_preview`）→ Owner 口头确认 → `commit_owner_note_update(confirmed=true)`（更新 `macro`/`theme` 时自动返回关联受影响标的及 Theme 摘要）、`rollback_owner_note`
4. **后台异步单并发任务（防超时 / 防内存峰值叠加）**：
   - `dispatch_ingest_and_metrics`、`dispatch_curate`、`dispatch_briefing`、`dispatch_tracking_cycle`
5. **MCP 工作流模板（`prompts`）**：
   - `deep-dive-ticker`、`peer-comparison`、`red-team-audit`、`update-research-note`、`opportunity-scout`（开放市场盲区挖掘与新标的立项）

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
