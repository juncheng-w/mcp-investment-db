# 模块说明：delta_monitor

## 设计意图与反面测试（Intent）
- **为什么存在**：低成本、零噪音地持续盯住库内标的的财报增量、公告/Form 4 变化与突发新闻，仅在真正碰到红线/主题枢纽时唤醒高阶审查。
- **核心取舍与不变量**：归属 **L1 盲审层**，严禁读取 `04_owner_notes/` 或导入 `logic_vcs`/`web_console`（防确认偏误）；坚持“无变化 0 Token → 轻量 `triage` 早停 → 仅 `core`/击球区升级 `auditor`”四关漏斗；跨公司传导必须经 `Theme:<slug>` 中继。
- **反面测试（写成这样就偏了）**：读取 `04_owner_notes/` 判断是否预警、把每条 RSS 噪音都丢给高阶模型烧钱、悄悄跳过 `event_inbox.jsonl` 去重、直接修改 `04_owner_notes/` 或 `logic_claims` 状态。

## 1. 模块职责与边界
- **负责**：
  1. 为每家跟踪/持仓公司维护确定性基线快照（`data/03_curated_kb/<TICKER>/monitor_baseline.json`）；
  2. 纯代码检测实质增量变化：新增 `10-K/10-Q/8-K/DEF 14A/电话会`、新增 Form 4 自主买卖（与 10b5-1 计划分离）、单季毛利率/DIO/CapEx折旧环比异动、RPO 跳变、估值分位迁移及近 30 天财报窗口；
  3. **ADR-010 Theme 中继反链传导**：当某家标的触发 `WARNING/CRITICAL` 异动时，沿 `evidence_links.json` 中的 `Theme:<slug>` 枢纽自动反推所有暴露于同一主题的关联公司预警；
  4. **零噪音分级节能机制（ADR-014）**：无实质变动时跳过 LLM（0 Token 成本）；出现实质异动且指定 `--with-ai` 时，先调用轻量 `triage` 模型（默认回落 `fast`）对照 `kill_criteria` 判定 `SAFE / APPROACHING / TRIGGERED / INSUFFICIENT_DATA`——全部 `SAFE` 或 `INSUFFICIENT_DATA` 时直接早停（0 高阶调用），仅检出 `APPROACHING/TRIGGERED` 且未传 `--no-escalate` 时才升级 `auditor`（默认回落 `curator`）复核；
  5. **动态实时跟踪四关漏斗（ADR-015）**：串行增量刷新行情/可选 SEC/免费 Yahoo 个股 RSS（0 Token 标题噪音过滤 + SHA-256 幂等去重写入 `event_inbox.jsonl`），由 `triage`（`flash-lite`）对照精简活假设包批量撞针（`NO_IMPACT / REINFORCES / CHALLENGES`），严格按 `tracking_policy.json`（`core` / `strike_zone` / `watchlist`）决定是否升级 `auditor` 局部裁决，并同步沿 `Theme:` 传导；
  6. 同步生成隔离归档 `runs/<时间戳>_delta_monitor/`、`runs/<时间戳>_dynamic_tracker/` 与 Obsidian 视图 `data/05_briefings/delta_monitor_latest.md`、`data/05_briefings/dynamic_tracker_latest.md`。
- **不负责**：给出买卖指令或修改 Layer 4 `04_owner_notes/`。
- **外部依赖**：无（100% Python 标准库）。

## 2. 一键运行命令（在项目根目录执行）

```bash
# === A. 动态实时跟踪（推荐日常与定时使用） ===
# 同步库内所有公司至跟踪优先级表（默认全为 watchlist，零高阶模型自动开销）
python3 -m modules.delta_monitor policy sync

# 将重仓股升为 core（允许 CHALLENGES 自动升级高阶 Auditor 复核）或为观察股设击球区分位
python3 -m modules.delta_monitor policy set ORCL --tier core --notes "核心关注杠杆与CDS"
python3 -m modules.delta_monitor policy set MU --tier watchlist --strike-zone-pctile 0.25

# 执行一轮完整单并发串行动态跟踪（含行情 + Yahoo RSS + 滤噪 + flash-lite 撞针）
python3 -m modules.delta_monitor track
# 每日盘后完整巡检（同时增量刷新 SEC 公告/Form 4）
python3 -m modules.delta_monitor track --with-sec

# 手工投喂一条突发新闻并立即轻量撞针
python3 -m modules.delta_monitor ingest-event ORCL --title "..." --summary "..." --triage-now

# === B. 基线财务/公告 Diff 核查 ===
python3 -m modules.delta_monitor check V MU ORCL --with-ai
python3 -m modules.delta_monitor check V MU ORCL --with-ai --no-escalate
python3 -m modules.delta_monitor check V MU ORCL --commit-baseline

# 运行本模块全部单元测试
python3 -m unittest discover -s modules/delta_monitor/tests -v
```
