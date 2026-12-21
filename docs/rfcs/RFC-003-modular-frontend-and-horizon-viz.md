# RFC-003：2.0 模块化前端重构与“双态时空逻辑图”可视化 MVP

- **状态**：`In Progress`（Owner 已于 2026-12-21 明确批准冻结并启动施工；承接 [RFC-001](RFC-001-logic-version-control.md) 与 [RFC-002](RFC-002-virtual-clock-and-uncertainty.md)）
- **目标版本（Target Release）**：`v2.3.0`
- **提出日期**：2026-12-19
- **所属里程碑**：`M2.3 — 模块化数据可视化 MVP（消债 TD-004）`
- **是否涉及 `locked` 锁区或 `contracts/`**：**否（零锁区改动）**。完全消费 `RFC-001` 与 `RFC-002` 已定义的纯 JSON 读模型接口，不触碰任何 L0 底座与 `contracts/`。
- **前置依赖**：依赖 `RFC-001`（`build_timeline_projection`）与 `RFC-002`（`build_bitemporal_horizon_view`）交付后开工。
- **计划开发分支**：`feat/rfc-003-modular-horizon-viz`

> **范围红线（Owner 明确指令）**：本 RFC 严格聚焦于 **“模块化数据可视化图表 MVP”**——把现有 1290 行单文件 `web_ui.py` 拆分为干净的模块化前端架构，并交付定制的「双态时空逻辑图（过去版本链 + NOW 指针 + 未来不确定性甘特条）」。**回测收益计算、策略回放引擎、校准度统计报表等属于 5.0+ 远期能力，本 RFC 仅预留极薄扩展钩子，绝不提前过度建设。**

---

## 1. 背景、目标与明确非目标（Why / Goals / Non-Goals）

### 1.1 要解决的核心业务痛点
1. **既有前端已成单文件上帝脚本（`TD-004`）**：当前 [web_ui.py](../../modules/mcp_server/web_ui.py)（1290 行）把 REST API 与 ~830 行内联 HTML/CSS/JS 全揉在 Python 字符串里，难以演进复杂图表，也无法模块化复用。
2. **逻辑的“未来指向性”纯看文字/JSON 极难建立全局直觉**：面对 20+ 家公司、多个 Theme 与宏观主线，单靠读 Markdown 很难一眼看清“未来 3–12 个月哪些关键逻辑即将到期检验、哪条上游 Theme 变了导致下游标脏、哪些假设正被新消息反复冲击”。

### 1.2 本次目标（MVP Goals）
- [ ] **模块化前端拆解（消债 `TD-004`）**：新建独立 L2 模块 `modules/web_console/`，将 API 适配层、静态资源托管与原生 ES Modules 前端彻底从 `modules/mcp_server/web_ui.py` 拆出；既有控制台功能（标的列表、Tracking Policy 编辑、巡检派单、简报查看、费用账本）100% 零回归迁移。
- [ ] **定制数据可视化图表 MVP（「双态时空逻辑图 / Bitemporal Logic Horizon Chart」）**：
  - 独立、纯数据驱动的原生 SVG 图表组件（零外网 CDN、零 Node.js 构建链、零新常驻进程，完全适配低内存云主机与离线环境）；
  - 按 `Macro → Theme → Ticker` 三层泳道排布；
  - 醒目的垂直 **「NOW (`as_of`)」基准线** 分隔“左侧已发生过去”与“右侧指向未来的不确定性”；
  - 左侧渲染版本提交圆点（`RFC-001`）与新消息冲击菱形（`RFC-002`）；
  - 右侧渲染类甘特图的**未来不确定性条带**（短标签 `short_label`、末端形态按 `horizon_precision` 区分硬截止/区间/开放式渐隐长尾、透明度/色阶映射把握度、中途 `milestones_json` 财报旗标、告警高亮 `due_for_review / horizon_expired / upstream_drifted`）；
  - 悬浮/选中节点时高亮跨泳道上游依赖弧线，并在右侧抽屉只读展示 Commit Diff、当时冻结的股价/估值锚点或完整未来预期细节。
- [ ] **为 5.0+ 预留轻量钩子（只留接口与插槽，不写业务）**：`as_of` 只读日期切换参数、图表叠加图层插槽 `overlay_series`、前端视图注册表 `view_registry`。

### 1.3 明确非目标（Non-Goals，严防范围蔓延）
- **不做 5.0+ 回测系统**：不做收益曲线、胜率/Brier Score 报表、自动步进播放动画器或历史策略仿真器（仅保留 `as_of` 参数与 `overlay_series` 空槽位）。
- **不做图表内直接修改/拖拽改写正式逻辑**：MVP 严格保持**只读数据可视化**，绝不绕过 `ADR-011` 的 `propose → Owner 确认 → commit` 两段式驾驶舱纪律。
- **不引入重型前端构建工具或新常驻进程**：不引入独立 Node/SSR 服务、不引入需要外网 CDN 的图表库；保持由既有 `harness-mcp` 单进程挂载静态资源与 API，内存增量可忽略。
- **不做移动端复杂响应式或皮肤主题系统**：优先保证桌面宽屏投研阅读的高信息密度与清晰度。

---

## 2. 终局模块架构与数据契约（Architecture & Contracts）

### 2.1 模块化目录结构（独立 `modules/web_console/`，严守单文件 `< 500` 行）

```text
modules/web_console/
├── __init__.py
├── README.md                  # 模块职责、路由表与本地调试说明
├── api.py                     # 既有 Dashboard/Policy/Briefing API + 新增只读 Horizon API
├── static_server.py           # /ui/assets/* 安全静态文件分发（防路径穿越、MIME、缓存头）
├── static/
│   ├── index.html             # 极简应用壳（顶部视图切换槽：Dashboard | Logic Horizon）
│   ├── styles/
│   │   ├── tokens.css         # 语义色板（正常/加强/挑战/证伪/到期/漂移状态色）
│   │   ├── layout.css         # 壳布局、筛选栏与侧边详情抽屉
│   │   └── horizon_chart.css  # 时空逻辑图专属样式
│   └── js/
│       ├── app.js             # 轻量视图注册表（view_registry）与顶部路由
│       ├── api_client.js      # 统一鉴权 fetch 封装（复用现有 Session/CSRF）
│       ├── views/
│       │   ├── dashboard_view.js   # 从旧 web_ui.py 迁出的控制台视图（零回归）
│       │   └── horizon_view.js     # 时空图页面容器：筛选栏 + as_of 选择钩子 + 详情抽屉
│       └── charts/
│           └── horizon_chart.js    # 纯数据驱动 SVG 定制图表组件（与网络请求完全解耦）
└── tests/
    └── test_web_console.py    # 静态路径安全、API 契约、空数据/极端数据降级单测
```

### 2.2 新增只读 REST API（复用既有 `harness-mcp` 鉴权）

| 路径 | 方法 | 数据来源（SSOT） | 返回内容与边界 |
| :--- | :--- | :--- | :--- |
| `/api/ui/logic-horizon` | `GET` | `modules.logic_vcs.tick.build_bitemporal_horizon_view` | 查询参数：`as_of`（可选 `YYYY-MM-DD`，默认 `LIVE` 今天，仅只读推演，不改全局时钟）、`tickers`（逗号过滤）、`include_resolved`（默认 `true`）。返回标准 JSON：`{as_of, clock_mode, lanes, past_commits, event_impacts, future_bars, dependency_edges, overlays: []}` |
| `/api/ui/logic-commit/<commit_id>` | `GET` | `modules.logic_vcs.queries.get_commit_detail` | 按需懒加载单次提交的完整 `diff_from_parent`、冻结客观快照与关联 `claims`（避免首屏 JSON 过大） |
| `/ui/assets/<relpath>` | `GET` | `modules/web_console/static/` | 仅允许白名单扩展名（`.js`/`.css`/`.svg`/`.html`），严格 `resolve()` 校验防 `..` 路径穿越 |

### 2.3 图表组件契约（`horizon_chart.js` 纯函数/类接口）
为确保图表本身真正模块化、可被未来 5.0+ 或其他页面直接复用，`horizon_chart.js` **严禁自行发起 `fetch`**，只暴露干净的组件接口：
- `new HorizonChart(containerEl, options)`
- `chart.setData(horizonViewJson)`：渲染三层泳道、NOW 竖线、左侧历史节点/冲击菱形、右侧不确定性甘特条/里程碑、跨泳道依赖线；
- `chart.setFilters({ scopes, statuses, search })`：前端即时筛选与泳道折叠；
- **回调事件**：`onSelectCommit(commitId)`、`onSelectClaim(claimId)`、`onSelectImpact(impactId)`；
- **5.0+ 预留钩子（MVP 仅空接缝实现，不写回测逻辑）**：
  - `chart.setAsOfCursor(dateStr)`（允许外部控制 NOW 线位置）；
  - `chart.registerOverlay(name, renderFn)`（允许 5.0+ 注册股价曲线/校准度叠加图层）。

### 2.4 系统不变量（Invariants）
1. **严格只读与鉴权复用**：全部 `/api/ui/logic-*` 接口复用 `mcp_server/oauth.py` 现有会话鉴权（`401` 未登录拦截），且不提供任何绕过两段式确认的写接口。
2. **零直连 SQL / 零正则刮 Markdown**：`modules/web_console/` 严禁直接查询 `logic_vcs.sqlite` 或解析 `04_owner_notes/*.md`，全部数据必须经由 `modules/logic_vcs` 公开只读接口获取。
3. **空态与极端样本韧性**：当库内尚无 `logic_claims`（仅跑完 `RFC-001` 创世导入）、仅有 `open_ended` 无截止日预期、或某标的为 note-only（价格为 `null`）时，图表必须优雅降级渲染而不白屏、不报错。
4. **L1 盲审隔离不破防**：`modules/web_console/` 归属 `L2`，`L0`/`L1` 严禁导入它。

---

## 3. 扩展接缝与单一事实源（Extension Seams & SSOT）

- **单一事实源（SSOT）**：
  - 视觉状态语义（`action_type`、`horizon_precision`、`uncertainty_band`、`impact_direction`、健康状态 `fresh/due_for_review/stale/horizon_expired/upstream_drifted`）全部对齐 `contracts/logic_vcs_vocab.json` 与 `RFC-002` `build_bitemporal_horizon_view` 输出，不另发明一套前端私有状态名；
  - 视觉色彩与尺寸常量统一收口在 `styles/tokens.css`，严禁散落硬编码色值。
- **扩展接缝（为 3.0–5.0+ 留口子，但现在绝不多写）**：
  1. **视图插件槽（`app.js` `view_registry`）**：新增视图只需注册 `{id, label, mount, unmount}`，未来加“逻辑门面板（Epic A）”或“5.0+ 回测分析页”零侵入；
  2. **时间轴叠加层插槽（`registerOverlay`）**：5.0+ 在同一张时间轴上叠画价格曲线、基准收益或事件回放进度条无需重写 SVG 坐标系；
  3. **只读 `as_of` 参数透传**：前端日期选择框直连 `/api/ui/logic-horizon?as_of=...`，今天可用于只读前看“3 个月后哪些预期到期”，5.0+ 可直接接入回测控制器。
- **图表技术选型说明（供 Owner 确认）**：
  - **推荐：零依赖原生 SVG + 原生 ES Modules**。理由：本图是“三层泳道 + 左侧 Git 节点 + 右侧渐隐甘特条 + 跨泳道贝塞尔依赖弧”的强定制形态，通用柱状/折线图库（如 Chart.js）反而难魔改；原生 SVG 几十行坐标映射即可精准控死视觉语义、0 外部依赖、0 CDN 依赖、0 构建步骤、几百行代码完全透明可维护。

---

## 4. 变更影响面核查表（Impact Matrix）

| 涉及实体 / 模块 | 消费者文件 | 影响类型 | 本 RFC 处理方案（对应 Slice） |
| :--- | :--- | :--- | :--- |
| **既有 Web 控制台（`TD-004`）** | `modules/mcp_server/web_ui.py` (1290 行) | 拆分迁出 | **Slice 1**：将 API 与静态 UI 迁至 `modules/web_console/`；保留薄兼容层确保既有测试不破，**Slice 4** 清理冗余内联 HTML |
| **HTTP 路由挂载** | `modules/mcp_server/server.py` | 路由委托 | **Slice 1 & Slice 2**：将 `/ui`、`/ui/assets/*`、`/api/ui/*` 委托给 `modules/web_console`，`server.py` 改动极薄（`< 25` 行） |
| **逻辑版本与时空投影** | `modules/logic_vcs/{queries,tick}.py` | 只读消费 | **Slice 2**：`/api/ui/logic-horizon` 与 `/api/ui/logic-commit/<id>` 直接调用其只读 JSON 投影接口，**零改动后端核心逻辑** |
| **登录与鉴权** | `modules/mcp_server/oauth.py` | 只读复用 | **无需改动**（继续沿用现有登录页、Session Cookie 与 CSRF 保护） |
| **门禁脚本** | `scripts/verify.py` | 自动纳入测试 | **Slice 4**：`modules/web_console/tests/` 自动被 `verify.py` 发现执行；检查 `web_ui.py` 瘦身后从 >800 行上帝文件清单移除 |

---

## 5. 垂直切片实施计划（Vertical Slice Plan）

### Slice 1：模块化前端拆壳与既有控制台零回归迁移（消债 `TD-004`）
- **本步只做什么**：
  - 新建 `modules/web_console/`（`api.py`、`static_server.py`、`static/index.html`、`styles/tokens.css`、`styles/layout.css`、`js/app.js`、`js/api_client.js`、`js/views/dashboard_view.js`）；
  - 将 `modules/mcp_server/web_ui.py` 中的既有控制台逻辑迁移至新模块，确保 `/ui`、`/api/ui/dashboard`、`/api/ui/policy/*`、`/api/ui/briefing`、`/api/ui/tracking/run` 100% 行为等价；
  - 编写 `modules/web_console/tests/test_web_console.py`（含路径穿越拦截、`401` 鉴权拦截、既有 API 回归）。
- **允许触碰路径**：`modules/web_console/`、`modules/mcp_server/server.py`（薄路由）、`modules/mcp_server/web_ui.py`（减负为薄兼容壳）、`modules/mcp_server/tests/`。
- **反偷懒红线**：
  - 严禁把 JS/CSS 继续以巨型 Python 字符串形式保留在 `.py` 文件里；
  - `static_server.py` 必须严格校验路径沙箱与文件后缀白名单；
  - 单个 `.py` 或 `.js` 文件严禁超过 `500` 行。
- **验收标准**：既有 `mcp_server` 全部 Web UI 单测 + 新模块单测 100% 通过，浏览器实开 `/ui` 既有功能零回归。

### Slice 2：后端只读 Horizon API 与空态/边界契约打通
- **本步只做什么**：
  - 在 `modules/web_console/api.py` 新增 `/api/ui/logic-horizon`（透传只读 `as_of`、`tickers`、`include_resolved` 参数）与 `/api/ui/logic-commit/<commit_id>`；
  - 直接委托 `modules.logic_vcs.tick.build_bitemporal_horizon_view` 与 `queries.get_commit_detail`，并附加 `overlays: []` 预留字段；
  - 覆盖空库、仅提交无 claims、非法 `as_of` 日期格式（返回清晰 `400`）、不存在的 `commit_id`（返回 `404`）等边界单测。
- **允许触碰路径**：`modules/web_console/`、`modules/mcp_server/server.py`（挂 2 条只读路由）。
- **反偷懒红线**：
  - 严禁在 `web_console/api.py` 写 SQL 查询或解析 `.md` 文件；
  - `as_of` 参数只能触发纯只读投影，严禁修改任何文件或全局进程时钟状态。
- **验收标准**：离线 API 单测 100% 通过，实盘数据返回合法、结构稳定的 JSON。

### Slice 3：定制「双态时空逻辑图」SVG 组件与交互视图 MVP
- **本步只做什么**：
  - 实现 `static/js/charts/horizon_chart.js`（纯数据驱动原生 SVG 组件）：
    - 三层泳道（`Macro → Theme → Ticker`）与可折叠分组；
    - 垂直 `NOW (as_of)` 基准线 + 时间轴缩放/区间适配；
    - 左侧：版本提交圆点 + 新消息冲击菱形（含指向后续修正 commit 的短连线）；
    - 右侧：未来不确定性甘特条（`short_label`、按 `horizon_precision` 区分硬终点/区间/开放式渐隐尾、`prob_estimate`/`uncertainty_band` 色阶透明度、`milestones_json` 旗标、`due_for_review`/`horizon_expired`/`upstream_drifted` 状态徽章）；
    - 悬浮/选中高亮跨泳道 `dependency_edges` 依赖弧线；
    - 暴露 `setAsOfCursor` 与 `registerOverlay` 5.0+ 空钩子。
  - 实现 `static/js/views/horizon_view.js`：顶部轻量筛选（标的/Theme/仅看预警/只读 `as_of` 预览日期）+ 右侧只读详情抽屉（点节点懒加载 Commit Diff + 当时股价/估值锚点；点未来条带看完整陈述、证伪条件与冲击记录）。
- **允许触碰路径**：`modules/web_console/static/`。
- **反偷懒红线**：
  - `horizon_chart.js` 必须保持纯视图组件，严禁在图表组件内部写 `fetch`；
  - 严禁引入未获批的外部 CDN 或重型构建工具；
  - 严禁提前塞入 5.0+ 回测收益计算、策略打分或直接写库编辑功能。
- **验收标准**：使用真实数据与模拟空态/未来态在浏览器实测渲染，确认无溢出、无报错、文字可读、抽屉交互顺畅、筛选与只读 `as_of` 预览正常。

### Slice 4（固定收尾）：删旧瘦身、文档同步与清债 `TD-004`
- **本步只做什么**：
  - 清理 `modules/mcp_server/web_ui.py` 中已废弃的内联 HTML/CSS/JS 旧代码（仅留必要重导出或彻底由 `modules/web_console` 接管），将 `TD-004` 从 `docs/BOARD.md` 标为已清理；
  - 更新 `ARCHITECTURE.md`（新增 `web_console` 模块状态表与 Impact Map）、`docs/BOARD.md`，独立归档 `docs/adr/ADR-027-modular-web-console-and-horizon-viz.md` 并更新 `DECISIONS.md` 索引；
  - 运行 `python3 scripts/verify.py` 100% 通过（验证 `web_ui.py` 已退出 >800 行监控基线）、重启 `harness-mcp` 服务并核查 `/health` 与 `/ui`，打里程碑 Tag `v2.3.0`。

---

## 6. 退场、风险与回滚策略（Deprecation & Rollback）

- **低内存主机友好性**：纯 Python 静态文件托管 + 浏览器端原生 SVG 渲染，服务器端内存增量接近 `0 MB`（严格满足 `harness-mcp` `MemoryMax=512M` 限制），零新增常驻进程与第三方依赖。
- **回滚方案**：若新控制台发现交互缺陷，随时切回 `v2.2.0` Tag 并重启 `harness-mcp`，不影响任何数据层与 MCP 工具。
- **未来 5.0+ 平滑演进保障**：当未来进入 5.0+ 回测与分析阶段时，只需通过 `registerOverlay` 叠加回测曲线、通过 `view_registry` 挂接回测页并接入 `as_of` 控制器，本 MVP 图表核心组件零重写。

---

## 7. Owner 审批记录

- **Owner 拍板结论**：`[x] 同意冻结（待 RFC-001 & RFC-002 完成后按 Slice 1 开工）` / `[ ] 需修订`（2026-12-21 Owner 回复 "没问题。进行RFC003吧。"）
- **技术选型确认**：`[x] 同意采用零依赖原生 SVG + 原生 ES Modules（推荐，零构建链、零外网 CDN）` / `[ ] 其他偏好`
- **补充意见**：
