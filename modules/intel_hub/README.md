# `modules/intel_hub/` — L1 盲审可插拔非标情报底座与两层正交评级器（V3.1.1）

## 设计意图与反面测试（Intent）
- **为什么存在**：用**同一套自动化采集与清洗管线**支持 `2017–2026` 历史日期回溯与 `2026+` 实盘日更，把复杂一手信息降噪为可溯源的一句话双时态原子事实，并将**可投资产业赛道**与**外生宏观/政策/资本雷达**彻底分离，输出**正交三栏透明评级（`Tailwind` / `Headwind Alert` / `Net Index`）**供人类 Owner 判断。
- **核心取舍与不变量**：
  - **L1 盲审隔离（`ADR-011`）**：严禁读取 `04_owner_notes/`，严禁导入 `mcp_server` / `logic_vcs` / `web_console`；LLM 强制走 `privacy_scope="public"`（默认 `extractor` 档）。
  - **量级门禁 + 三字段极性对账（`PROMPT_ENGINEERING.md`）**：硬剔除 `micro_noise`（`<$20M` 种子轮、桌游库、家用 NAS 等）；`event_outcome ↔ direction_for_wind ↔ signal_dimension` 三字段交叉对账，防止缩水 IPO/被迫撤回涨价被误判成利好。
  - **正交评分 + 账实相符**：主维深度高斜率主导、取消弱多标签高截距奖励；明确区分 `Unrated`（覆盖不足 `<2` 条定向事实）与 `Risk-Alert`（逆风警报）；外生因子独立列表并经 `affected_tracks` 传导至产业赛道 `supply_policy` / `vc_capital` 维度。
- **反面测试（写成这样就偏了）**：人工编造历史新闻、把外生政策/资金与产业赛道混排、用 `0.0` 混淆“强利空”与“无覆盖”、把 `neutral` 事实混进计分证据造成表文不符、使用 `search_by_date` 截断漏掉超级大周核心事件。

## 6 路 built-in 免月费适配器
`hn_algolia`（Algolia `search` 热度排序 + 周度切片）、`techcrunch_wp`（聚焦 venture/AI/enterprise/crypto/fintech/policy/climate/robotics 分类）、`siliconangle_wp`（企业云/AI/大厂新闻）、`semiengineering_wp`（半导体/封装/HBM）、`servethehome_wp`（数据中心硬件）、`federal_register`（Rule=`A` / Notice=`C`）+ `manual_drop`（人工/外部 AI 投喂）。

## CLI 速查
```bash
python3 -m modules.intel_hub fetch --mode lab --start 2023-03-01 --end 2023-03-31 --reset-lab-db
python3 -m modules.intel_hub extract --mode lab --start 2023-03-01 --end 2023-03-31 --tier extractor
python3 -m modules.intel_hub apply --mode lab --report runs/intel_extract_<ts>/report.json
python3 -m modules.intel_hub rate --mode lab --start 2023-03-01 --end 2023-03-31 --save --out-md data/_cycle_lab/intel_reports/2023-03.md
```
