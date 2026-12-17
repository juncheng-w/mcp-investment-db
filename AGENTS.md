# AI Agent 协作与运维工作流手册（AGENT.md）

> **适用对象**：在云服务器（如 `/opt/harness`）或本地工作区接手本项目的任何新对话 AI Agent（如 Antigravity / 其他编程 Agent）。  
> **生效顺序**：动手前**必须先读本文件**，并严格遵守最高工程宪法 [STANDARDS.md](STANDARDS.md)、系统架构 [ARCHITECTURE.md](ARCHITECTURE.md)、架构决策账本 [DECISIONS.md](DECISIONS.md) 与业务规格 [SPEC.md](SPEC.md)。本文件是操作指南，如与 `STANDARDS.md` 冲突，以 `STANDARDS.md` 为准。

---

## 1. 系统定位与四层隔离架构（先建立全局心智）

本项目是一个**美股价值投资研究数据库 + 远程 MCP 网关**：
- **人类（Owner）**：研究主管 / 最终决策人，负责判断行业、周期与持有期限，审批锁区变更，**系统严禁给出买卖建议或目标价**。
- **四层隔离（遵循 `ADR-011`）**：
  - `L0` 确定性内核（`core_store` / `sec_ingestor` / `market_ingestor` / `metrics_engine`）：纯 Python 标准库做采集、算账、门禁与 Diff，**严禁调用 LLM**。
  - `L1` 库内盲审 AI（`qualitative_curator` / `delta_monitor`）：只读 `01_raw_vault` 与 `02_metrics_db`，**严禁读取 `04_owner_notes/`**（防确认偏误）。
  - `L2` 驾驶舱与网关（`04_owner_notes/`、`evidence_links.json`、`mcp_server`）：Owner 笔记强制走 `propose -> Owner 确认 -> commit` 两段式提交与 `_history/` 快照回滚。
  - `L3` 外部战略 AI（如消费级 Gemini 网页版通过 HTTPS `/mcp` 接入）：面向 Owner 汇报、辩论并派发数据库任务。

---

## 2. 模块锁区与绝对红线（严禁触碰）

### 2.1 模块状态与权限表（以 `ARCHITECTURE.md` 为准）

| 模块路径 | 当前状态 | 修改权限 |
| :--- | :--- | :--- |
| `modules/core_store/`、`contracts/` | **`locked`** | **禁改**；仅在 Owner 书面解锁且批准契约变更后可动 |
| `modules/sec_ingestor/` | **`locked`** | **禁改**；需先提 RFC 经 Owner 明确“解锁”后再改 |
| `modules/market_ingestor/` | **`locked`** | **禁改**；需先提 RFC 经 Owner 明确“解锁”后再改 |
| `modules/metrics_engine/` | **`locked`** | **禁改**；需先提 RFC 经 Owner 明确“解锁”后再改 |
| `modules/qualitative_curator/` | `verified` | 最小化修复，改后必须跑全量测试 |
| `modules/briefing_engine/` | `verified` | 最小化修复，改后必须跑全量测试 |
| `modules/delta_monitor/` | `verified` | 最小化修复，改后必须跑全量测试 |
| `modules/mcp_server/` | `verified` | 最小化修复，改后必须跑全量测试并重启服务 |

### 2.2 六条硬红线
1. **依赖受控管理（V1 基线为纯标准库；2.0 按需审批引入）**：V1（1.0 MVP）既有的 8 个模块基于 Python 标准库实现；进入 2.0 后（见 `DECISIONS.md` `ADR-024`），不再受“强行保持轻量”约束，但新增任何第三方依赖或重型组件仍须经 Owner 明确批准，并在依赖清单中锁定版本。
2. **数据真实性红线**：严禁静默 `except: pass`、严禁编造数字、严禁给缺失字段瞎填 `0`（唯一例外：`metrics_engine` 已严格约束“同期 `Assets/Liabilities + Equity + Cash` 锚点齐全且金融负债标签全为空”才判 `total_debt = 0.0`）。
3. **保留中国内地云端 Yahoo 429 兜底**：`market_ingestor` 内置了 `urllib` 遇 429 时自动回退系统 `curl --http2` 的机制，**严禁删改或退回纯 `urllib`**。
4. **绝不泄露密钥与隐私**：严禁把 `.env` 里的 API Key、OAuth 密钥、PIN 码或公网域名打印到对话、日志、代码或 Git 提交中。
5. **严禁干扰同机其他常驻与系统服务**：详见第 3 节（若工作区存在被 `.gitignore` 忽略的 `AGENTS.local.md`，动手前必须一并阅读）。
6. **绝不绕过 Owner 直接改 `04_owner_notes/`**：除非 Owner 明确要求手动编辑，否则保持 `04_owner_notes/` 的两段式提案与 `_history/` 备份纪律。

---

## 3. 云服务器运行环境与资源约束（部署主机必读）

- **低内存共享主机适配**：当前生产主机规格与共存服务边界以 `AGENTS.local.md` 为准（现役为低内存共享 Linux VPS，Python 3.13+），任何 2.0 组件上线至该主机前必须评估内存占用与进程边界。
- **端口与服务纪律**：
  - 若工作区存在本地私有文件 `AGENTS.local.md`（已加入 `.gitignore`），运维前**必须先阅读其中声明的本机避让端口与共存服务约束**。
  - **本服务默认监听端口**：`127.0.0.1:28080`（由 `systemd` 服务 `harness-mcp.service` 托管，默认设置 `MemoryMax=512M`、`OOMScoreAdjust=300`、`Nice=10`，对外仅经由反向代理或 `cloudflared` 暴露 HTTPS）。
- **并发与内存纪律**：
  - 严禁手动另起第二个 `modules.mcp_server` 进程（改完代码一律用 `systemctl restart harness-mcp`）。
  - 严禁写多进程/多线程并发抓取大量股票；所有重任务保持**单并发串行**。

---

## 4. 标准作业工作流（SOP — 每次任务按序执行）

### Step 0：接手体检（只读，不改任何文件）
每次新对话接到排障、修复或迭代需求，先用只读命令摸清现状：
```bash
cd /opt/harness
systemctl status harness-mcp --no-pager -l
curl -s http://127.0.0.1:28080/health
tail -n 60 /opt/harness/data/_mcp_state/jobs.json 2>/dev/null || true
journalctl -u harness-mcp -n 40 --no-pager
```
同时对照 [ARCHITECTURE.md](ARCHITECTURE.md) 与 [DECISIONS.md](DECISIONS.md) 末尾的最新 `ADR` 条目，确认是否已有历史设计约束。

### Step 1：只读定位 + 变更前对齐（Pre-flight / RFC）
1. 用只读方式复现问题（查 SQLite、查 `manifest.json`、查 SEC XBRL 原始字段或跑只读单行 Python 诊断），**拿到一手实证后再下结论，严禁靠猜**。
2. **触发解锁门禁**：如果改动涉及任何 **`locked` 模块**（`core_store` / `sec_ingestor` / `market_ingestor` / `metrics_engine`）或 `contracts/`：
   - **必须先暂停**，向 Owner 输出简短 RFC（根因实证 + 计划改动文件清单 + 对既有数据的零破坏说明）；
   - **等 Owner 明确回复“解锁改吧 / 同意”后才能动代码**。
3. 如仅涉及 `verified` 模块（如 `mcp_server`、`briefing_engine`、`qualitative_curator`、`delta_monitor`），先简明说明计划改动的文件与边界，小修可直接实施，架构级变动仍须先问 Owner。

### Step 2：备份后悔药 + 最小化改动 + 补单元测试
1. **改动前保底**：
   - 若服务器已安装 `git` 且 `/opt/harness` 为 Git 仓库：先确认 `git status` 干净；
   - 若未装 `git`：动手前把将要修改的文件备份至 `/opt/harness/.backups/<YYYYMMDD_HHMMSS>/`（严禁覆盖原始 `data/01_raw_vault/`）。
2. **编写代码**：遵循清晰、可维护、关键业务规则写“为什么”注释的原则，不顺手重构无关文件。
3. **补齐测试**：每修一个 Bug 或新增一条边界规则，必须在对应 `modules/<module>/tests/` 新增可离线运行的单元测试（覆盖正常路径 + 异常/防回归边界）。

### Step 3：强制验收门禁（全部通过才算改完）
在 `/opt/harness` 执行全量 8 模块回归测试，**必须 100% 通过**：
```bash
cd /opt/harness
for m in core_store sec_ingestor market_ingestor metrics_engine qualitative_curator briefing_engine delta_monitor mcp_server; do
  echo "=== Testing $m ==="
  python3 -m unittest discover -s "modules/$m/tests" || exit 1
done
```
再做**真实数据验真**：
- 对本次问题涉及的股票实跑受影响流水线（如 `sec_ingestor fetch` / `metrics_engine compute`），核对输出数字与边界表现；
- 对黄金样本 `V`、`MU`、`ORCL` 做零回归抽检（如确认 `V` 保持 10 年历史分位、`ORCL` 保持毛利与 TTM 指标一致）。

### Step 4：服务生效与数据重刷（云端必做，防“改了代码没生效”）
1. 重启 MCP 服务并确认存活：
   ```bash
   systemctl restart harness-mcp
   systemctl is-active harness-mcp
   curl -s http://127.0.0.1:28080/health
   ```
2. 若改动了采集或算账逻辑，**必须对受影响标的重新落库**，否则外部 AI 查到的仍是旧 SQLite 记录：
   ```bash
   # 如涉及新表单/底稿采集（如 20-F / 6-K）
   python3 -m modules.sec_ingestor fetch <TICKERS...>
   # 如涉及财务指标/估值逻辑修复
   python3 -m modules.metrics_engine compute <TICKERS...>
   ```

### Step 5：治理归档与重新锁定
1. 若本次临时解锁了 `locked` 模块：
   - 在 [DECISIONS.md](DECISIONS.md) 追加一条新的 `ADR-0XX` 记录改动原因、规则与验证结果；
   - 如有职责描述变化，同步更新 [ARCHITECTURE.md](ARCHITECTURE.md)，并确认 `locked` 状态保持锁定。
2. 如存在 Git 仓库，做一次干净、职责单一的 commit（严禁 `git add data/` 或 `.env`）。

### Step 6：面向非技术 Owner 的交付汇报
用简洁中文汇报（少堆技术黑话），必须包含：
1. **改了什么 & 为什么**（业务语言 2–4 句）；
2. **改动文件清单**（确认零新增外部依赖、锁区已恢复）；
3. **实测验收数字**（8 模块测试通过数 + 真实标的修复前后对比）；
4. **服务状态与外部 AI 下一步验证口令**（如“已重启 `harness-mcp` 并重算完毕，现在可以让 Gemini 网页端重新拉 `get_decision_dossier` 核对 X/Y/Z”）。

---

## 5. 高频运维命令速查表（Linux `/opt/harness`）

```bash
# 1. 查看 MCP 服务状态与实时日志（Ctrl+C 退出日志）
systemctl status harness-mcp --no-pager
journalctl -u harness-mcp -f

# 2. 查看异步采集/分析任务队列记录
cat /opt/harness/data/_mcp_state/jobs.json

# 3. 手动采集 SEC 底稿 / 10 年行情 / 重算硬指标
python3 -m modules.sec_ingestor fetch <TICKER1> <TICKER2>
python3 -m modules.market_ingestor fetch <TICKER1> <TICKER2>
python3 -m modules.metrics_engine compute <TICKER1> <TICKER2>

# 4. 手动触发 L1 盲审定性抽取 / 增量监控
python3 -m modules.qualitative_curator curate <TICKER>
python3 -m modules.delta_monitor check <TICKER1> <TICKER2>

# 5. 快速核对当前库内所有标的状态与最近更新时间（零外部命令依赖）
python3 -c "import sqlite3; c=sqlite3.connect('/opt/harness/data/02_metrics_db/metrics.sqlite'); print('\n'.join(map(str, c.execute('SELECT ticker, archetype, updated_at FROM companies ORDER BY ticker'))))"
```
