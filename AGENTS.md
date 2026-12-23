# AI Agent 协作与运维工作流手册（AGENTS.md）

> **适用对象**：在云服务器（`/opt/harness`）或本地工作区接手本项目的任何新对话 AI Agent（如 Antigravity / 其他编程 Agent）。  
> **生效顺序**：动手前**必须先读本文件**，并严格遵守最高工程宪法 [STANDARDS.md](STANDARDS.md)、设计意图与自主裁量边界 [INTENT.md](INTENT.md)、系统架构与影响面地图 [ARCHITECTURE.md](ARCHITECTURE.md)、决策索引 [DECISIONS.md](DECISIONS.md)、业务规格 [SPEC.md](SPEC.md)、演进路线 [ROADMAP.md](ROADMAP.md) 与动态看板 [docs/BOARD.md](docs/BOARD.md)。如本文件与 `STANDARDS.md` 冲突，以 `STANDARDS.md` 为准。

---

## 1. 系统定位与四层隔离架构（先建立全局心智）

本项目是一个**美股价值投资研究数据库 + 远程 MCP 网关**：
- **人类（Owner）**：研究主管 / 最终决策人，负责判断行业、周期与持有期限，审批 RFC 与锁区变更，**系统严禁给出买卖建议或目标价**。
- **四层隔离（遵循 `ADR-011`）**：
  - `L0` 确定性内核（`core_store` / `sec_ingestor` / `market_ingestor` / `metrics_engine`）：纯确定性代码做采集、算账、门禁与 Diff，**严禁调用 LLM**。
  - `L1` 库内盲审 AI（`qualitative_curator` / `delta_monitor`）：只读 `01_raw_vault`、`02_metrics_db` 与 `03_curated_kb`，**严禁读取 `04_owner_notes/`**（防确认偏误）。
  - `L2` 驾驶舱与网关（`04_owner_notes/`、`evidence_links.json`、`briefing_engine`、`mcp_server`）：Owner 笔记强制走 `propose → Owner 确认 → commit` 两段式提交与 `_history/` 快照回滚。
  - `L3` 外部战略 AI（如消费级 Gemini 网页端通过 HTTPS `/mcp` 接入）：面向 Owner 汇报、辩论并派发数据库任务。

---

## 2. 模块锁区与绝对红线（严禁触碰）

### 2.1 模块状态与锁区权限（单一事实源）

模块完整清单、职责与状态**唯一以 [ARCHITECTURE.md](ARCHITECTURE.md) 第 2 节为准**（本手册不重复维护第二份表格）：
- **当前 6 个 `locked` 锁区路径**（严禁擅改；须先提 RFC 并经 Owner 在 RFC 顶部声明 `状态: Approved/In Progress` 及 `允许解锁路径` 后才可动）：`contracts/`、`modules/core_store/`、`modules/sec_ingestor/`、`modules/market_ingestor/`、`modules/metrics_engine/`、`modules/virtual_clock/`。
- **只读宪法**：`STANDARDS.md` 仅可由人类 Owner 修改（`git_guard.py` 默认拦截提交，获 Owner 明确批准后才可传 `--allow-standards-edit`）。
- **`verified` 模块**（`qualitative_curator`、`briefing_engine`、`delta_monitor`、`mcp_server`、`logic_vcs`、`web_console`）：按路径 A 最小化修复或按已批 RFC 切片演进，改后必过 `python3 scripts/verify.py`（触及 `mcp_server`/`web_console` 后重启服务）。

### 2.2 六条硬红线
1. **依赖受控管理（`ADR-024`）**：进入 2.0 后不再强求“零依赖”，**优先善用成熟开源、不重复造轮子**；新增任何第三方依赖或重型组件仍须在 RFC 中说明选型对比、体量与替代方案、经 Owner 明确批准，并在依赖清单锁定版本。
2. **数据真实性红线**：严禁静默 `except: pass`、严禁编造数字、严禁给缺失字段瞎填 `0`（唯一例外：`metrics_engine` 已严格约束“同期锚点齐全且金融负债标签全为空”才判 `total_debt = 0.0`）。
3. **保留中国内地云端 Yahoo 429 兜底**：`market_ingestor` 内置了 `urllib` 遇 429 时自动回退系统 `curl --http2` 的机制，**严禁删改或退回纯 `urllib`**。
4. **绝不泄露密钥与隐私**：严禁把 `.env` 里的 API Key、OAuth 密钥、PIN 码或公网域名打印到对话、日志、代码或 Git 提交中。
5. **严禁干扰同机其他常驻与系统服务**：详见第 3 节（若工作区存在被 `.gitignore` 忽略的 `AGENTS.local.md`，动手前必须一并阅读）。
6. **严守 `04_owner_notes/` 双轨写入纪律（`ADR-030`）**：Owner 亲手在人类前端（`web_console`）点击保存视为隐式确认，直接写入 `logic_vcs` 不可变版本链（保留历史与一键回滚）；外部 AI / Agent 代理修改必须严格走 `propose → Owner 确认 → commit` 两段式护栏与 `_history/` 快照备份。

---

## 3. 云服务器运行环境与资源约束（部署主机必读）

- **低内存共享主机适配**：当前生产主机规格与共存服务边界以 `AGENTS.local.md` 为准（现役为低内存共享 Linux VPS，Python 3.13+），任何 2.0 组件上线至该主机前必须在 RFC 中评估内存占用与进程边界。
- **端口与服务纪律**：
  - 若工作区存在本地私有文件 `AGENTS.local.md`（已加入 `.gitignore`），运维前**必须先阅读其中声明的本机避让端口与共存服务约束**。
  - **本服务默认监听端口**：`127.0.0.1:28080`（由 `systemd` 服务 `harness-mcp.service` 托管，默认设置 `MemoryMax=512M`、`OOMScoreAdjust=300`、`Nice=10`，对外仅经由反向代理或 `cloudflared` 暴露 HTTPS）。
- **并发与内存纪律**：
  - 严禁手动另起第二个 `modules.mcp_server` 进程（改完代码一律用 `systemctl restart harness-mcp`）。
  - 严禁写多进程/多线程并发抓取大量股票；所有重任务保持**单并发串行**。

---

## 4. 2.0 标准作业工作流（SOP：宽设计 → 窄施工 → 异脑审查 → 机器门禁 → 看板交接）

### Step 0：新对话接手体检（分级按需读取，省 Token）
每次新对话接手需求，**先读最小必要上下文**，严禁靠猜或要求 Owner 从头复述背景：
1. **必读基础（路径 A 轻维修 / 日常排障）**：[INTENT.md](INTENT.md)（七大原则与绿/黄/红灯裁量矩阵）与 [docs/BOARD.md](docs/BOARD.md)（极薄活看板：当前聚焦、未清技术债、交接备忘）。
2. **扩展必读（路径 B 写 RFC / 跨模块改造 / 触及锁区）**：在 1 的基础上补读 [ARCHITECTURE.md](ARCHITECTURE.md)（模块状态与 Impact Map）、[ROADMAP.md](ROADMAP.md) 与 [DECISIONS.md](DECISIONS.md) 索引表，以及当前活跃 RFC（若有）。
3. **只读探查库内状态**：优先用只读短命令 `python3 scripts/dev_inspect.py overview | vcs-audit | ticker <T> | claims-due`。
4. **线上排障/部署/数据改动前只读体检**：
```bash
cd /opt/harness
git status -sb
systemctl status harness-mcp --no-pager -l
curl -s http://127.0.0.1:28080/health
tail -n 60 /opt/harness/data/_mcp_state/jobs.json 2>/dev/null || true
```

### Step 1：任务分流与 Pre-flight 对齐
先判断本次任务属于哪条路径：
- **路径 A — 轻维修 / 非锁区敏捷演进（含边讨论边改）**：
  - 条件：不触碰 `locked` 锁区、不做破坏性跨模块契约迁移、不新增重型第三方依赖。
  - 做法：用只读方式拿一手实证对齐需求 → 小步实证实现 → 补齐单测并跑通全量 `scripts/verify.py`（触及 `mcp_server`/`web_console` 后重启服务）。
- **路径 B — 锁区变更 / 破坏性契约 / 新增重型依赖**：
  - **强制宽设计（先对齐，再解锁）**：复制 [docs/rfcs/TEMPLATE.md](docs/rfcs/TEMPLATE.md) 新建 `docs/rfcs/RFC-00X-<slug>.md`（明确终局数据模型、扩展接缝、Impact Matrix 与垂直切片），等待 Owner 明确拍板并标记 `状态: Approved/In Progress` 与 `允许解锁路径` 后，才允许动锁区代码。

### Step 2：分支隔离 + 窄施工 + 五条反偷懒纪律
1. **分支与后悔药**：
   - 2.0 特性一律在独立分支（如 `feat/rfc-001-<slug>`）开发，每次只领 **1 个 Slice**，验收通过再合并 `main`，保护线上 `v1.0.x` 稳定运行。
   - 改动前确保 `git status` 干净；涉及 SQLite 迁移前必须先冷备 `data/02_metrics_db/metrics.sqlite` 至 `.backups/<YYYYMMDD_HHMMSS>/`。
2. **五条反偷懒纪律（写代码时严守）**：
   - **禁止降级数据结构**：必须按已批准 RFC 的终局 Schema 与扩展接缝实现，严禁为了图省事把配置写死或硬编码 `if/else`。
   - **禁止漏改消费者**：凡改到 `ARCHITECTURE.md` Impact Map 中的核心实体，必须按勾选清单同步处理全部消费者。
   - **禁止继续膨胀上帝文件**：严禁把新业务域逻辑继续堆进已超 `800` 行的历史大文件（如 `tools.py`、`briefing.py`、`owner_notes.py`、`web_ui.py`）；新能力必须落入独立新模块或拆分后的子模块。
   - **禁止遗留未登记的双轨僵尸代码**：新逻辑替代旧路径时，按 RFC 明确节点删除旧代码；确需暂缓清理的债必须登记进 [docs/BOARD.md](docs/BOARD.md) 的《已知技术债台账》。
   - **禁止让 LLM 直填有歧义的内部枚举或符号**（防极性反转铁律）：凡新增/修改面向 LLM 的结构化输出 Schema，必须遵守三点：① **输出层与存储层分离**——用带明确主语的直觉词（如 `impact_on_thesis: favorable|unfavorable`），严禁把无主语内部枚举（`reinforces`/`challenges`）直接贴在负面风险规则旁；② **配齐双字段交叉对账**——影响灯色/极性/状态的分类必须额外输出直觉结果（如 `expected_verdict_now` / `expected_light`），由确定性代码验算并拦截矛盾；③ **过“删说明测试”**——删掉提示词长警告后，光看字段名+枚举值+邻近标题不会答反。
3. **补齐离线单测**：每个 Slice 或 Bug 修复必须在对应 `tests/` 覆盖正常路径 + 至少 2 个异常/边界场景。

### Step 3：一键机器门禁 + 异脑红队审查（双重防线）
1. **强制机器门禁**（通不过一律不准宣称完成）：
```bash
cd /opt/harness
python3 scripts/verify.py
# 若本次经 Owner 批准触碰了 locked 锁区，必须显式携带已批准的 RFC 编号：
# python3 scripts/verify.py --allow-locked-rfc RFC-001
```
   门禁自动校验：**L0/L1 AST 隔离红线 + 契约 SSOT 对账 + 锁区越界拦截 + 大文件膨胀检测 + 治理文档完整度 + 全量模块单元测试**。
2. **异脑独立红队审查（RFC 切片必做）**：
   - 严禁“写代码的同一上下文自夸过关”。每完成一个 RFC Slice，必须派发一个**干净上下文的只读审查子 Agent（`research`）**拿着 `RFC + ARCHITECTURE.md Impact Map + git diff` 逐项挑刺：
     - 有没有违背 RFC 终局设计或偷懒硬编码？
     - Impact Map 里的消费者有没有漏改？
     - 有没有破坏 `ADR-011` 隔离、引入静默 fallback 或留下半吊子旧代码？
     - **面向 LLM 的输出 Schema 是否通过“删说明测试”**：删掉提示词长警告后，光看字段名、枚举值与旁边的业务标题，新人会不会答反？影响灯色/极性的分类字段是否配齐了直觉对账字段（如 `expected_verdict_now` / `expected_light`）并由确定性代码翻译内部枚举？
     - 单测是否真正覆盖边界而非敷衍 Mock？
   - 审查发现的实质问题修复并重跑 `scripts/verify.py` 通过后，方可进入交付。
3. **真实数据验真**：如涉及采集、算账、定性或简报流水线，对受影响标的实跑并对黄金样本 `V`、`MU`、`ORCL` 做零回归抽检。

### Step 4：服务生效与数据重刷（云端必做，防“改了代码没生效”）
1. 合并至 `main` 后重启 MCP 服务并确认存活：
```bash
systemctl restart harness-mcp
systemctl is-active harness-mcp
curl -s http://127.0.0.1:28080/health
```
2. 若改动了采集或算账逻辑，**必须对受影响标的重新落库**：
```bash
python3 -m modules.sec_ingestor fetch <TICKERS...>
python3 -m modules.metrics_engine compute <TICKERS...>
```

### Step 5：看板交接、清债与治理归档
1. **必更看板**：每次交付结束必须更新 [docs/BOARD.md](docs/BOARD.md)（当前切片状态、commit 号、新对话接力备忘、新增或已清理的技术债；如施工期间做了 [INTENT.md](INTENT.md) 规定的**黄灯裁量**，必须同步记入《施工中决策轻账本》供 Owner 验收复核）。
2. **决策与架构同步**：
   - 若临时解锁过 `locked` 模块或落地了关键架构决策：在 `docs/adr/ADR-0XX-<slug>.md` 独立建档，并在根目录 [DECISIONS.md](DECISIONS.md) 索引表追加一行；
   - 若新增了跨模块实体或消费者，同步更新 [ARCHITECTURE.md](ARCHITECTURE.md) 第 4 节《核心实体影响面映射表》，并确认 `locked` 状态恢复锁定。
3. **干净提交与里程碑收尾**：一个 Slice / 小任务 = 一次职责单一的 commit（严禁 `git add data/` 或 `.env`）。每个 Epic 完结打里程碑 Tag（如 `v2.4.0`）时，固定执行两项收尾：① 用 `git branch -d <branch>` 清理已合并的本地特性分支；② 提醒并确认是否将 `main` 与 Tags 推送至 `origin` 异地备份。

### Step 6：面向非技术 Owner 的交付汇报
用简洁中文汇报（少堆技术黑话），必须包含：
1. **完成了什么 & 对应 RFC/Slice 进度**（业务语言 2–4 句）；
2. **改动文件清单**（确认是否涉及依赖/锁区，锁区是否已重锁）；
3. **机器门禁与异脑审查结果**（`scripts/verify.py` 通过数、独立 Reviewer 挑出并已修的问题、真实标的验真对比）；
4. **已知债与下一步建议**（同步写入 `docs/BOARD.md` 的下个切片入口，以及如重启服务后的外部 AI 验证口令）。

---

## 5. Git 提交规范、节奏与自动化（强制机器拦截）

仓库已启用版本化 Git Hooks（`.githooks/` + [scripts/git_guard.py](scripts/git_guard.py)），新环境克隆后运行一次即可激活：
```bash
python3 scripts/install_git_hooks.py
```

### 5.1 提交信息硬格式（Conventional Commits）
- **格式**：`<type>(<scope>): <简洁动词短语>`（≤ 88 字符，**禁止句号结尾**，**禁止 `1.0.2` / `update` / `wip` / `fix` 等无意义标题**）。
- **合法 `type`**：`feat` / `fix` / `docs` / `refactor` / `test` / `chore` / `perf` / `ci` / `build` / `revert`。
- **锁区强制 Trailer**：凡本次提交触碰 `locked` 路径（`contracts/`、`core_store/`、`sec_ingestor/`、`market_ingestor/`、`metrics_engine/`、`virtual_clock/`），正文 Trailer **必须包含** `RFC: RFC-00X`，且对应 `docs/rfcs/RFC-00X*.md` 状态必须为 `Approved` 或 `In Progress` 并显式授权对应 `允许解锁路径`，否则 `commit-msg` 自动拦截。

### 5.2 提交节奏与自动化权限边界
- **粒度（1 逻辑单元 = 1 commit）**：每个已通过门禁与独立审查的 Slice、单点 Bug 修复或已定稿 RFC 单独提交一次；严禁把多个无关改动混在一个大 commit 里，也严禁留着半成品不提交。
- **分支与 Tag**：
  - 2.0 特性在 `feat/rfc-00x-<slug>` 分支逐片推进；验收合入 `main`；
  - 每个 Epic 的收尾 Slice 完成后打语义化里程碑 Tag（如 `v2.1.0`、`v2.2.0`、`v2.3.0`）。
- **自动提交 vs 人工拍板边界**：
  - **可自动 `commit`**：当 Slice / 修复已过 `scripts/verify.py` 且独立审查通过（或 Owner 明确确认验收/定稿）时，**Agent 直接调用 `scripts/auto_commit.py` 完成规范提交**，无需 Owner 手动敲 git 命令；
  - **默认不自动 `push`**：除非 Owner 明确要求推送（传 `--push`），仅在本地产生可审计 commit；**严禁自动 `git push --force`、`git reset --hard` 或跳过 Hooks（`--no-verify`）**。
- **推荐一键规范提交命令**（自动防私密路径、拼装格式与 Trailer 并触发全部 Hook）：
```bash
python3 scripts/auto_commit.py \
  --type feat --scope logic_vcs --rfc RFC-001 --slice S1 --agent Antigravity \
  -m "add immutable blob and commit store" \
  --files contracts/ modules/logic_vcs/
# 预览不落库：加 --dry-run；需同时推送远程：加 --push
```

### 5.3 三道自动 Hook 职责（`.githooks/`）
1. **`pre-commit`**：拦截隐私路径（`.env` / `data/` / `runs/` / `.backups/` / `AGENTS.local.md` / `*.sqlite`）、受保护只读宪法（`STANDARDS.md`，除非显式传 `ALLOW_STANDARDS_EDIT=1` / `--allow-standards-edit`）、扫描新增行密钥特征，并运行静态门禁（L0/L1/L2 隔离、契约同步、防膨胀、治理文档完备）。
2. **`commit-msg`**：强制校验 Conventional Commits 标题格式、第 2 行空行分隔，以及锁区改动的 `Approved` / `In Progress` RFC Trailer。
3. **`pre-push`**：推送远程前自动运行完整 `python3 scripts/verify.py`（含全量单元测试），防止未过测试的代码进入远端。

---

## 6. 高频运维命令速查表（Linux `/opt/harness`）

```bash
# 1. 一键运行 2.0 自动化工程门禁（隔离/契约/锁区/膨胀/全量单测）
python3 /opt/harness/scripts/verify.py
python3 /opt/harness/scripts/verify.py --fast   # 仅秒级静态门禁（不含单测）

# 2. 查看 MCP 服务状态与实时日志（Ctrl+C 退出日志）
systemctl status harness-mcp --no-pager
journalctl -u harness-mcp -f

# 3. 查看异步采集/分析任务队列记录
cat /opt/harness/data/_mcp_state/jobs.json

# 4. 手动采集 SEC 底稿 / 10 年行情 / 重算硬指标
python3 -m modules.sec_ingestor fetch <TICKER1> <TICKER2>
python3 -m modules.market_ingestor fetch <TICKER1> <TICKER2>
python3 -m modules.metrics_engine compute <TICKER1> <TICKER2>

# 5. 手动触发 L1 盲审定性抽取 / 增量监控
python3 -m modules.qualitative_curator curate <TICKER>
python3 -m modules.delta_monitor check <TICKER1> <TICKER2>

# 6. 快速核对当前库内所有标的状态与最近更新时间（零外部命令依赖）
python3 -c "import sqlite3; c=sqlite3.connect('/opt/harness/data/02_metrics_db/metrics.sqlite'); print('\n'.join(map(str, c.execute('SELECT ticker, archetype, updated_at FROM companies ORDER BY ticker'))))"
```
