# `modules/logic_distiller/` — L2 通用逻辑蒸馏器（低成本模型抽取 + 确定性试算门禁）

## 设计意图与反面测试（Intent）
- **为什么存在**：避免用高价LLM逐篇手洗研究笔记、新闻稿或他人观点；把“廉价模型抽取”与“确定性代码质检”解耦，让同一条流水线既能批量迁移存量 `04_owner_notes/`，又能低成本蒸馏外部新闻/研报。
- **核心取舍与不变量**：
  - **独立于 `logic_vcs`**：保持 `modules/logic_vcs/` 100% 纯确定性零 LLM，全部模型调用集中在本模块并复用 `qualitative_curator/llm_client.py` 故障转移与成本账本。
  - **隐私域硬分舱**：`owner_note` 模式锁定 `privacy_scope="private"`（自动禁入 `google_free`，走 `deepseek`）；`external_article` 模式默认 `privacy_scope="public"`（优先免费链），且**硬禁止写入 `04_owner_notes/`**（仅落 `runs/` 候选池）。
  - **先试算再落盘**：前置注入 `metrics.sqlite` 真实非 `NULL` 菜单；抽取结果必过 `validate_claims_ops`、`validate_rule_spec`、百分比小数防呆与 `rule_evaluator` 内存试算（拦截 `insufficient_data` 与 `forecast` 假红灯），失败仅允许 1 次 `repair` 定向修复。
- **反面测试（写成这样就偏了）**：把 `04_owner_notes/` 发到免费模型层、让 `external_article` 自动改写正式 `04_owner_notes/`、绕过试算门禁直接落库、把 LLM 塞进 `modules/logic_vcs/`。

## 目录结构
- `context.py`：只读构建 `metrics.sqlite` 非 `NULL` 指标菜单与原文显著数字锚点提取。
- `prompt.py`：基于 `contracts/logic_vcs_vocab.json` 动态构造抽取与 1 次修复提示词。
- `gate.py`：确定性契约校验 + `rule_evaluator` 内存只读试算 + 遗漏数字体检。
- `runner.py`：单篇/批量蒸馏（默认 `--dry-run` 落 `runs/`）及零 LLM 成本 `apply_distilled_batch` 正式落库管道。
- `drift_review.py`：上游漂移边低成本分诊（0 Token 过滤纯结构/时间戳变更 + `triage` 链路判 `NO_IMPACT`/`IMPACTED`）与一键 `confirm_review` 对齐指针。
- `event_bridge.py`：L2 事件收件箱桥接器（只读 `03_curated_kb/*/event_inbox.jsonl`，严守 ADR-011 L1 盲审隔离）→ `claim_event_impacts` 幂等挂接（默认 dry-run，`private` 链核验，`yahoo_rss` 上限 `challenges`）。
- `filing_extractor.py`：L2 本地 `01_raw_vault/` SEC 财报附注回填器（0-Token 关键词切片 + `private` 链抽取 + 磁盘逐字引文溯源门禁 + 单位/`expected_light_now` 对账 + 0 成本 `apply-facts`）。
- `__main__.py`：CLI 入口。

## 常用 CLI 命令
```bash
# 1. 对存量 Owner 笔记执行 --dry-run 蒸馏预览与账单统计（不改生产库）
python3 -m modules.logic_distiller owner-notes PANW FTNT CHKP FFIV RBRK

# 2. 审阅 runs/distill_<ts>/batch.json 后，零额外 LLM 成本一键原子落库
python3 -m modules.logic_distiller apply runs/distill_<ts>/batch.json

# 3. 蒸馏外部新闻稿/观点文章至 runs/ 候选池（默认 public 免费链，绝不改 04_owner_notes/）
python3 -m modules.logic_distiller article --file path/to/article.txt --ticker GOOGL --title "..." --source "..."

# 4. 上游漂移边廉价分诊（0 Token 过滤 + 仅对有实质变化边调 triage；--no-ai 为纯确定性）
python3 -m modules.logic_distiller drift-check
python3 -m modules.logic_distiller drift-align --from-report runs/drift_check_<ts>/report.json

# 5. 事件收件箱 -> claim_event_impacts 闭环（默认 dry-run 预览，审阅后 0 LLM 成本 apply）
python3 -m modules.logic_distiller link-events
python3 -m modules.logic_distiller apply-events runs/event_bridge_<ts>/report.json

# 6. 本地 SEC Raw Vault -> filing_fact 附注半自动回填（默认只扫缺失/陈旧，加 --all 扫全量）
python3 -m modules.logic_distiller backfill-facts
python3 -m modules.logic_distiller apply-facts runs/filing_backfill_<ts>/report.json
```
