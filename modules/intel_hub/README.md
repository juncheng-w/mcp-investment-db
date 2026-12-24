# `modules/intel_hub/` — L1 盲审可插拔非标情报底座与两层正交评级器（V3.1.3）

## 设计意图与反面测试（Intent）
- **为什么存在**：用**同一套自动化采集与清洗管线**支持 `2017–2026` 历史日期回溯与 `2026+` 实盘日更，把复杂一手信息降噪为可溯源的一句话双时态原子事实，并将**13 个时代中性底层赛道**、**6 类外生宏观/政策/资本雷达**与**开放式 `emerging_unclassified` 新主题逃生舱**彻底分离，输出正交透明评级供人类 Owner 判断。
- **核心取舍与不变量**：
  - **零测试集泄露（防过拟合硬门禁）**：`_build_system_prompt()` 与 `_HIGH_SIGNAL_KEEP_RE` 严禁包含任何历史测试窗口的具体公司、法案、国家、事件名或年份；单测静态拦截泄露词。
  - **去后视镜分类 + 逃生舱**：不预埋 2026 窄赛道（如单独“生成式 AI”/“数据中心电力”）；装不下的新趋势落入 `entity_layer="emerging"` + `emerging_theme_tag`，由「未映射涌现信号」表交由人类 Owner 审阅是否晋升。
  - **L1 盲审隔离（`ADR-011`）**：严禁读取 `04_owner_notes/`，LLM 强制 `privacy_scope="public"`；`macro_bridge.py` 仅以只读 URI（`?mode=ro`）读取 L0 `macro_series.sqlite`（严格 PoT）。
  - **事件级锚点聚类 + 白名单传导 + 分级门控**：先按 `(direction, event_key)` 与非传递 7 天跨源语义合并折叠（`×N` 封顶 `+10%/+20%`）；`EXOGENOUS_SPILLOVER_RULES` 硬阻断跨界误传导（`0.65/0.30`）；`S/A/B` 须 `unique_dir_events >= 3` 且 `DirSrc >= 2`。
- **反面测试（写成这样就偏了）**：把测试月错题答案塞进 Prompt/正则、按 2026 后视镜硬拆赛道、让未知新风口被白名单丢弃、跨媒体重复报道线性叠加 HW。

## CLI 速查
```bash
python3 -m modules.intel_hub fetch --mode lab --db-path data/_cycle_lab/intel_hub_v313.sqlite --start 2020-03-01 --end 2020-03-31
python3 -m modules.intel_hub extract --mode lab --db-path data/_cycle_lab/intel_hub_v313.sqlite --start 2020-03-01 --end 2020-03-31 --tier extractor --apply
python3 -m modules.intel_hub rate --mode lab --db-path data/_cycle_lab/intel_hub_v313.sqlite --start 2020-03-01 --end 2020-03-31 --save --out-md data/_cycle_lab/intel_reports/oos_2020-03.md
```
