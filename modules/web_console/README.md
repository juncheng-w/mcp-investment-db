# `modules/web_console/` — L2 人类驾驶舱、实体工作台与双态时空逻辑图

## 设计意图与反面测试（Intent）
- **为什么存在**：给人类 Owner 一个低摩擦、直观、可视觉扫读的研究驾驶舱（看清标的/主题的三态判断、规则灯号、时空演进与上游漂移），并与外部 AI 轨道共享 `logic_vcs` 底座（`ADR-030`）。
- **核心取舍与不变量**：
  - **零构建链 / 零外网 CDN / 零直连 SQL**：所有数据读写一律委派 `logic_vcs` 等领域公开接口；图形组件（`horizon_chart.js`）纯数据驱动、零 `fetch()`。
  - **人类直写双轨分治**：人类在实体工作台亲手点保存视为隐式确认，经 CSRF 校验后直写 `logic_vcs` 不可变版本链并保留历史回滚；绝不把外部 AI 的两段式摩擦强加给人类手改，也绝不在前端重写业务规则。
  - **高信噪比视觉呈现**：以 `NOW` 为界渐进染色、精准测宽防叠字、红黄绿灯语义与 `rule_verdict` 严格一致。
  - **双轨边界（`ADR-030`）与克制拆包**：仅允许从 `mcp_server` 导入 `config` / `jobs` / `oauth` 进程底座，严禁导入业务子模块；单 `.py` / `.js` 文件硬上限 `< 500` 行（单测拦截）。
- **反面测试（写成这样就偏了）**：在 `*_api.py` 里直连 SQLite 或直接读 `04_owner_notes/` 文件、导入 `mcp_server.owner_notes`/`tools`、把原始 JSON 直接甩给人看、依赖线/文字压住日期刻度、跳过 CSRF 或鉴权、引入外部 CDN/重型前端打包链、把单个 `.py`/`.js` 堆过 500 行。

零构建链、零外网 CDN、零新增第三方依赖的 L2 模块化前端与 API 适配器，由 `harness-mcp` 单进程挂载。

## 目录结构
- `api.py`：控制台 REST API（Dashboard / Tracking Policy / Briefing / Jobs）及统一 GET/POST 分发器。
- `horizon_api.py`：只读 Horizon API（**零直连 SQL、零读 `04_owner_notes/`**），全部委派 `modules.logic_vcs` 并严格支持 `as_of` Point-in-Time 过滤。
- `entity_api.py`：实体详情工作台 API（列表/单实体视图读取，以及人类点击保存直写笔记/预期/规则/冲击）。
- `pipelines_api.py`：管线中心 API（全量委派 `modules.pipelines` 与单并发 `JobManager`，零 shell-out、零直连 SQL）。
- `static_server.py`：安全静态资源分发（严格防 `..` / 编码穿越 / 软链逃逸 / 非白名单后缀，附 `nosniff` 与 SVG CSP）。
- `static/`：
  - `login.html` / `index.html`：应用壳（顶部切换 `Dashboard` | `Entity` | `Horizon` | `管线中心`，路由支持 `#entity/<scope>/<target_id>` 与 `#pipelines`）。
  - `styles/{tokens,layout,horizon_chart,entity_view,pipelines_view}.css`：语义色板与组件样式单一事实源。
  - `js/{api_client,app}.js`：鉴权 fetch 封装与视图注册表。
  - `js/views/{dashboard_view,horizon_view,entity_view,entity_modals,pipelines_view,pipelines_modal}.js`：控制台、时空图、实体工作台与管线中心视图及弹窗。
  - `js/charts/{horizon_chart,horizon_geometry}.js`：纯数据驱动原生 SVG 图表与几何防叠字布局。

## 路由表（复用 `mcp_server/oauth.py` 鉴权与 CSRF）
| 路径 | 方法 | 说明 |
| :--- | :--- | :--- |
| `/ui` | `GET` | 登录页或控制台应用壳 |
| `/ui/assets/<relpath>` | `GET` | 白名单静态资源（`.js`/`.css`/`.svg`/`.html`） |
| `/api/ui/dashboard`、`/api/ui/jobs`、`/api/ui/briefing` | `GET` | 控制台只读接口（需登录，`401` 拦截） |
| `/api/ui/policy/{update,batch,sync}`、`/api/ui/tracking/run` | `POST` | 策略与巡检派单接口（需登录 + CSRF） |
| `/api/ui/logic-horizon?as_of=&tickers=&include_resolved=` | `GET` | 双态时空图纯 JSON 读模型（含 `rule_verdict` 与 `overlays: []`） |
| `/api/ui/logic-commit/<commit_id>?as_of=` | `GET` | 按需懒加载 Commit Diff、冻结上下文、关联预期及 `as_of` 漂移状态 |
| `/api/ui/logic-claim/<claim_id>?as_of=` | `GET` | 按需懒加载完整未来预期陈述、证伪条件、规则评估与冲击记录 |
| `/api/ui/entities`、`/api/ui/entity/<scope>/<target_id>` | `GET` | 实体索引与三态生命周期实体工作台视图 |
| `/api/ui/entity/{note,claim,rule,impact}` | `POST` | 人类直写笔记、预期、规则与事件冲击（需登录 + CSRF，全量落 `logic_vcs`） |
| `/api/ui/pipelines`、`/api/ui/pipelines/report?id=` | `GET` | 管线中心状态总览与安全报告预览投影（需登录，`401` 拦截） |
| `/api/ui/pipelines/{run,apply}` | `POST` | 提交管线单并发任务或 0-LLM 应用待审报告（需登录 + CSRF） |

## 隔离红线
`modules/web_console/` 归属 `L2`，`scripts/verify.py` 强制禁止 L0 / L1 模块导入 `web_console`。
