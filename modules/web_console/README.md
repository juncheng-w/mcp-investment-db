# `modules/web_console/` — L2 模块化 Web 控制台与双态时空逻辑图 MVP（RFC-003）

零构建链、零外网 CDN、零新增第三方依赖的 L2 模块化前端与 API 适配器，由 `harness-mcp` 单进程挂载，彻底消债 `TD-004`（原 `web_ui.py` 1290L 已瘦身为 33L 兼容重导出壳）。

## 目录结构
- `api.py`：既有控制台 REST API（Dashboard / Tracking Policy / Briefing / Jobs）及统一 GET/POST 分发器。
- `horizon_api.py`：只读 Horizon API（**零直连 SQL、零读 `04_owner_notes/`**），全部委派 `modules.logic_vcs` 只读接口并严格支持 `as_of` Point-in-Time 过滤。
- `static_server.py`：安全静态资源分发（严格防 `..` / 编码穿越 / 软链逃逸 / 非白名单后缀，附 `nosniff` 与 SVG CSP），单次正则模板渲染防跨占位符与 `</script>` 注入。
- `static/`：
  - `login.html` / `index.html`：应用壳（顶部 `view_registry` 切换 `Dashboard` | `Horizon`）。
  - `styles/{tokens,layout,horizon_chart}.css`：语义色板与图表样式单一事实源。
  - `js/{api_client,app}.js`：鉴权 fetch 封装与视图注册表。
  - `js/views/{dashboard_view,horizon_view}.js`：控制台与时空逻辑图容器视图。
  - `js/charts/horizon_chart.js`：纯数据驱动原生 SVG 组件（**零 `fetch()`**，预留 `setAsOfCursor` 与 `registerOverlay` 5.0+ 扩展钩子）。

## 路由表（复用 `mcp_server/oauth.py` 鉴权与 CSRF）
| 路径 | 方法 | 说明 |
| :--- | :--- | :--- |
| `/ui` | `GET` | 登录页或控制台应用壳 |
| `/ui/assets/<relpath>` | `GET` | 白名单静态资源（`.js`/`.css`/`.svg`/`.html`） |
| `/api/ui/dashboard`、`/api/ui/jobs`、`/api/ui/briefing` | `GET` | 既有控制台只读接口（需登录，`401` 拦截） |
| `/api/ui/policy/{update,batch,sync}`、`/api/ui/tracking/run` | `POST` | 既有策略与巡检派单接口（需登录 + CSRF） |
| `/api/ui/logic-horizon?as_of=&tickers=&include_resolved=` | `GET` | 双态时空图纯 JSON 读模型（含 `overlays: []`） |
| `/api/ui/logic-commit/<commit_id>?as_of=` | `GET` | 按需懒加载 Commit Diff、冻结上下文、关联预期及 `as_of` 漂移状态 |
| `/api/ui/logic-claim/<claim_id>?as_of=` | `GET` | 按需懒加载完整未来预期陈述、证伪条件与冲击记录（严格 PoT） |

## 隔离红线
`modules/web_console/` 归属 `L2`，`scripts/verify.py` 强制禁止 L0 / L1 模块导入 `web_console`。
