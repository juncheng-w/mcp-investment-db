# `modules/intel_hub/` — L1 盲审可插拔非标情报底座与候选风向五维评级器（V3.1）

## 设计意图与反面测试（Intent）
- **为什么存在**：解决二手个股 RSS 噪音高、无 Ticker/未上市主体缺失与历史/实盘管线割裂问题。用**同一套自动化采集与清洗管线**支持 `2017–2026` 历史日期回溯与 `2026+` 实盘日更，把复杂一手信息降噪为可溯源的一句话双时态原子事实，并输出**透明可拆解的候选创投风向五维评级卡**供人类 Owner 判断。
- **核心取舍与不变量**：
  - **L1 盲审隔离（`ADR-011`）**：严禁读取 `04_owner_notes/`，严禁导入 `mcp_server` / `logic_vcs` / `web_console`；所有 LLM 调用强制走 `LlmClient` 的 `privacy_scope="public"` 公共路由。
  - **只整合与评级、不替人拍板**：评级卡仅作排序参考并附带原始 URL/日期/维度分项，绝不越权宣布“唯一主线”或给出买卖/仓位建议。
  - **可插拔适配器 + 双段式门禁**：新增信源只需实现 `IntelAdapter` 协议并注册一行；抽取层严守 `PROMPT_ENGINEERING.md`（0-Token 初筛 → 双字段极性交叉对账 → ID/枚举白名单 → 系统时间/URL 覆盖 → `--dry-run` 与 0-LLM `apply` 分离）。
- **反面测试（写成这样就偏了）**：人工编造历史新闻充当回测语料、把 LLM 当黑盒主线裁判、轻信 LLM 复述的日期/URL/极性、把 `headwind_fade` 与 `tailwind` 矛盾输出静默入库、在 WordPress 拉取中不做时间切片导致只抓到月末 1–2 天。

## CLI 速查（默认 `--mode lab`，写入 `data/_cycle_lab/intel_hub.sqlite`）
```bash
# 1. 按真实日期窗口并发无锁串行拉取 5 路公开一手源
python3 -m modules.intel_hub fetch --mode lab --start 2023-03-01 --end 2023-03-31

# 2. 两段式清洗：先 dry-run 产出报告与费用明细，再 0 LLM 成本 apply 落库
python3 -m modules.intel_hub extract --mode lab --start 2023-03-01 --end 2023-03-31 --dry-run
python3 -m modules.intel_hub apply --mode lab --report runs/intel_extract_<ts>/report.json

# 3. 确定性五维候选创投风向评级（0 LLM，严格按发布日窗口过滤）
python3 -m modules.intel_hub rate --mode lab --start 2023-03-01 --end 2023-03-31 --save

# 4. 人工/外部 AI 一键投喂文章
python3 -m modules.intel_hub ingest-manual --mode lab --title "..." --published-at 2023-03-14 --body-file article.txt

# 5. 查看当前情报库统计状态
python3 -m modules.intel_hub status --mode lab
```

## 新增数据源（3 步）
1. 在 `modules/intel_hub/adapters/` 新增适配器并实现 `IntelAdapter` 协议（`name` / `source_grade` / `fetch_window`）。
2. 在 `modules/intel_hub/adapters/__init__.py` 的 `build_default_adapters()` 注册 1 行。
3. 直接通过 `--sources <name>` 调用，无需改动清洗、门禁与评级层。
