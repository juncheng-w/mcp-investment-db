# ADR-029：模块化 Web 控制台与原生 SVG 双态时空逻辑图 MVP

- **状态**：`Accepted`
- **日期**：2026-12-21
- **关联 RFC**：[RFC-003](../rfcs/RFC-003-modular-frontend-and-horizon-viz.md)
- **里程碑**：`v2.3.0`
- **是否涉及 `locked` 锁区**：**否（零锁区、零 `contracts/` 改动、零新增第三方依赖）**。

## 1. 背景与决策
为消除 1290 行单文件上帝脚本 `modules/mcp_server/web_ui.py`（`TD-004`），并让跨宏观/主题/个股的时间维度与未来不确定性直观可读，系统按 `RFC-003` 落地：
1. **独立 L2 模块 `modules/web_console/`**：将 API 适配层（`api.py`）、只读 Horizon 接口（`horizon_api.py`）、安全静态文件分发（`static_server.py`）及原生 ES Modules 前端彻底拆出；`modules/mcp_server/web_ui.py` 瘦身为 33 行兼容重导出壳，`>800L` 基线由 `7` 降至 `6`，`server.py` 净减 25 行。
2. **零依赖原生 SVG 定制图表（`horizon_chart.js`）**：无构建链、无外网 CDN、无新常驻进程（满足 VPS 3.6 GiB / `MemoryMax=512M` 限制）；图表严格解耦网络（零 `fetch()`），渲染三层泳道（`macro → theme → ticker`）、垂直 `NOW (as_of)` 基准线、左侧 Commit 圆点与冲击菱形、右侧未来不确定性甘特条（按 `horizon_precision` 区分硬截止/区间/渐隐尾、中途里程碑、告警边框）、跨泳道依赖弧线；预留 `setAsOfCursor`、`registerOverlay` 与 `view_registry` 5.0+ 轻量钩子。
3. **只读边界与鉴权复用**：全部 `/api/ui/logic-*` 路由复用 `oauth.py` 登录态拦截（`401`），仅调用 `modules.logic_vcs` 公开只读接口（零直连 SQL、零读 `04_owner_notes/`、零绕过两段式的写接口）。

## 2. 独立红队审查加固要点
- **H1**：`handle_get_logic_commit` 支持可选 `as_of` 并由 `horizon_view.js` 透传，在历史预览态屏蔽未来提交（`404`）、按 `as_of` 重算 `is_drifted` 并将 `created_claims`/`resolved_claims` 经 `_project_claim_as_of()` 严格截断；`list_claims` 上限提至 `500`。
- **M2**：`static_server.py` 改用单次正则 `_safe_replace()` 防跨占位符注入，并对 `csrf_json` 转义 `<` / `>` / `&` 防 `</script>` 闭合；SVG 静态响应附 `Content-Security-Policy`。
- **M3–M7**：补齐 JS 可空日期与 `NaN` 防护、泳道文字/箭头 `pointer-events: none` 防遮挡点击、异步请求序号/挂载代次防竞态与出错态渲染、切换 Tab 重置控制状态、按实例隔离 `<linearGradient>` ID、`claimToLane` 移至筛选后、`_project_claim_as_of` 对空日期 fail-closed、`dashboard_view.js` 校验 `Number.isFinite` 防误清分位阈值。

## 3. 验证与影响面
- `scripts/verify.py` 已将 `web_console` / `modules.web_console` 纳入 L0/L1 禁止导入列表（文件保持 `<= 800L`）；
- `ARCHITECTURE.md` 已新增 `web_console` 模块状态表与 Impact Map 行；
- 全量 12 套单测与线上 `/ui`、`/ui/assets/*`、`/api/ui/logic-horizon`（`401` 鉴权与只读实盘 31 泳道/72 提交）验证通过，Tag `v2.3.0`。
