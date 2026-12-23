"""Prompt builder and deterministic verification gate for filing_extractor (L2)."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from modules.logic_vcs.rule_evaluator import _compare
from modules.qualitative_curator.gate import (
    _normalize_alnum,
    _normalize_ws,
    _snippet_exists_in_text,
)

_VERDICT_TO_LIGHT = {
    "safe": "green",
    "approaching": "yellow",
    "breached": "red",
    "unverified": "gray",
}
_VALID_LIGHTS = frozenset({"green", "yellow", "red", "gray"})
_VALID_STATUSES = frozenset({"found", "not_found_in_snippets"})
_NUM_TOKEN_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def _build_extraction_prompts(
    ticker: str,
    rules: list[dict[str, Any]],
    snippets_by_rule: dict[str, list[dict[str, Any]]],
    *,
    as_of_date: str,
) -> tuple[str, str]:
    sys_p = (
        "你是严谨的 SEC 财报附注数值抽取助手。只从下方给出的 SEC 原文片段中抽取每条监控规则对应的最新一期客观数值。\n"
        "严格纪律：\n"
        "1. 原文片段中找不到明确数字或无法确定口径时，必须填 `extraction_status=\"not_found_in_snippets\"`、"
        "`extracted_value=null`、`expected_light_now=\"gray\"`，严禁编造或猜数！\n"
        "2. `quote_snippet` 必须**原样逐字复制**自对应 `source_doc` 的原文片段（15-180 字符，严禁改写或翻译！），"
        "系统会用磁盘原文做精确校验，且 `extracted_value` 必须能对应到引文中的数字。\n"
        "3. **单位必须严格对齐规则的 unit**：\n"
        "   - 若规则 `unit=\"%\"`，`extracted_value` 必须写**小数**（例如 85.6% 写 `0.856`，-1.1% 写 `-0.011`，绝不写 `85.6`！）；\n"
        "   - 若规则 `unit=\"M\"`（百万美元），$245 million 写 `245.0`；若 `unit=\"B\"`（十亿美元），$8.8 billion 写 `8.8`；\n"
        "   - 若规则 `unit=\"x\"`（倍数）或 `unit=\"季\"`，按对应数值填。\n"
        "4. `expected_light_now`（对账字段）：把你抽出的数值和规则的红线条件（`op` / `threshold` / `warn_threshold`）做一次直觉比对：\n"
        '   - `"red"` = 已触碰红线（满足 `value op threshold`）\n'
        '   - `"yellow"` = 未触红线但已进入预警区（满足 `warn_threshold`）\n'
        '   - `"green"` = 安全区间\n'
        '   - `"gray"` = 未找到（`not_found_in_snippets`）\n'
        "严格输出单个 JSON 对象（不要代码块）：\n"
        '{"results": [{"rule_id": "...", "extraction_status": "found|not_found_in_snippets", '
        '"extracted_value": number_or_null, "extracted_unit": "%_decimal|M|B|x|days|quarters|count", '
        '"period_label": "如 FY2026Q3 / FY2026", '
        '"source_doc": "必须与片段头部的 source_doc 完全一致", '
        '"quote_snippet": "原文逐字摘录（not_found 可空）", '
        '"observed_summary": "1句简洁中文（含原始口径数字与比较基准）", '
        '"expected_light_now": "green|yellow|red|gray"}]}'
    )

    blocks: list[str] = []
    for rule in rules:
        spec = rule["rule_spec"]
        rid = rule["rule_id"]
        snips = snippets_by_rule.get(rid) or []
        snip_txt = "\n---\n".join(
            f"[source_doc={s['source_doc']} | filed={s['filing_date']}]\n{s['text']}"
            for s in snips
        )
        obs_at = str(rule.get("last_observed_at") or "")
        if obs_at and obs_at[:10] <= as_of_date[:10] and rule.get("last_observed_value") is not None:
            hist_line = (
                f"历史参考观测(仅作口径参考，须以最新原文为准): "
                f"val={rule.get('last_observed_value')} @ {rule.get('last_observed_period')}\n"
            )
        else:
            hist_line = ""
        blocks.append(
            f"=== RULE {rid} ===\n"
            f"标签: {rule['label']}\n"
            f"父预期: {rule.get('short_label') or ''}\n"
            f"红线触发条件(BREACHED): value {spec.get('op')} {spec.get('threshold')} "
            f"(warn_threshold={spec.get('warn_threshold')}, unit={spec.get('unit')!r}, fact_name={spec.get('fact_name')!r})\n"
            f"{hist_line}"
            f"SEC 原文片段:\n{snip_txt}"
        )

    user_p = f"标的: {ticker} | 业务日期 as_of={as_of_date}\n\n" + "\n\n".join(blocks)
    return sys_p, user_p


def _numbers_in_text(text: str) -> list[float]:
    nums: list[float] = []
    for tok in _NUM_TOKEN_RE.findall(text or ""):
        try:
            f = float(tok.replace(",", ""))
            if math.isfinite(f):
                nums.append(f)
        except ValueError:
            continue
    return nums


def _matches_any(
    target: float, candidates: list[float], *, rel_tol: float = 0.02, abs_tol: float = 0.05
) -> bool:
    for c in candidates:
        tol = max(abs_tol, abs(target) * rel_tol)
        if abs(c - target) <= tol:
            return True
    return False


def _value_supported_by_quote(val: float, unit: str, quote: str) -> tuple[bool, str]:
    """Verify extracted_value numerically corresponds to a figure inside quote_snippet."""
    if not quote:
        return False, "empty_quote_for_number_check"
    nums = _numbers_in_text(quote)
    if not nums:
        return False, "no_numeric_token_in_quote"
    q_low = quote.lower()
    if unit == "%":
        pct_tokens = [
            float(m.group(1).replace(",", ""))
            for m in re.finditer(r"([-+]?\d[\d,]*(?:\.\d+)?)\s*%", quote)
        ]
        if abs(val) > 1.0 and any(abs(abs(p) - abs(val)) <= 0.05 for p in pct_tokens):
            return False, f"percent_scale_mismatch: val={val} matches literal '{val}%' in quote (use decimal)"
        if abs(val) > 2.5:
            return False, f"percent_scale_mismatch: val={val} looks like percentage points instead of decimal"
        if _matches_any(val * 100.0, nums, rel_tol=0.015, abs_tol=0.15) or _matches_any(
            abs(val) * 100.0, [abs(n) for n in nums], rel_tol=0.015, abs_tol=0.15
        ):
            return True, ""
        if _matches_any(val, nums, rel_tol=0.01, abs_tol=0.002):
            return True, ""
        return False, f"value_not_found_in_quote: val={val} ({val*100:.2f}%) vs quote_nums={nums[:6]}"
    if unit == "B":
        if abs(val) >= 1e6:
            return False, f"billion_scale_mismatch: val={val} looks like raw USD instead of $B"
        if _matches_any(val, nums):
            return True, ""
        if "million" in q_low and _matches_any(val * 1000.0, nums):
            return True, ""
        return False, f"value_not_found_in_quote: val={val}B vs quote_nums={nums[:6]}"
    if unit == "M":
        if abs(val) >= 1e7:
            return False, f"million_scale_mismatch: val={val} looks like raw USD instead of $M"
        if _matches_any(val, nums):
            return True, ""
        if "billion" in q_low and _matches_any(val / 1000.0, nums, abs_tol=0.02):
            return True, ""
        return False, f"value_not_found_in_quote: val={val}M vs quote_nums={nums[:6]}"
    if _matches_any(val, nums) or _matches_any(abs(val), [abs(n) for n in nums]):
        return True, ""
    return False, f"value_not_found_in_quote: val={val} vs quote_nums={nums[:6]}"


def _validate_extracted_item(
    raw_item: dict[str, Any],
    rule_by_id: dict[str, dict[str, Any]],
    art_index: dict[str, dict[str, Any]],
    ticker_vault: Path,
    file_cache: dict[str, tuple[str, str]],
) -> dict[str, Any] | None:
    rid = str(raw_item.get("rule_id") or "").strip()
    rule = rule_by_id.get(rid)
    if rule is None:
        return None
    spec = rule["rule_spec"]
    status = str(raw_item.get("extraction_status") or "").strip().lower()
    if status not in _VALID_STATUSES:
        return {
            "rule_id": rid,
            "ticker": rule["target_id"],
            "label": rule["label"],
            "extraction_status": status or "invalid",
            "gate_ok": False,
            "reject_reasons": [f"invalid_extraction_status:{status!r}"],
        }
    if status == "not_found_in_snippets":
        return {
            "rule_id": rid,
            "ticker": rule["target_id"],
            "label": rule["label"],
            "extraction_status": "not_found_in_snippets",
            "gate_ok": False,
            "reject_reasons": ["not_found_in_snippets"],
            "observed_summary": str(raw_item.get("observed_summary") or "").strip(),
        }

    reasons: list[str] = []
    raw_val = raw_item.get("extracted_value")
    val: float | None = None
    if raw_val is None or isinstance(raw_val, bool):
        reasons.append("extracted_value_missing")
    else:
        try:
            f = float(raw_val)
            if math.isfinite(f):
                val = f
            else:
                reasons.append("extracted_value_not_finite")
        except (TypeError, ValueError):
            reasons.append(f"extracted_value_not_number:{raw_val!r}")

    unit = str(spec.get("unit") or "").strip()
    threshold = float(spec["threshold"])
    warn_threshold = float(spec["warn_threshold"]) if spec.get("warn_threshold") is not None else None
    op = str(spec["op"])

    src_doc = str(raw_item.get("source_doc") or "").strip().replace("\\", "/")
    quote = str(raw_item.get("quote_snippet") or "").strip()
    art = art_index.get(src_doc)
    filing_date: str | None = None
    if art is None:
        reasons.append(f"source_doc_not_in_pot_manifest:{src_doc!r}")
    else:
        filing_date = str(art.get("filing_date") or "")[:10]
        if len(quote) < 8:
            reasons.append("quote_snippet_too_short")
        else:
            if src_doc not in file_cache:
                disk_path = ticker_vault / src_doc
                if not disk_path.is_file():
                    reasons.append(f"source_doc_missing_on_disk:{src_doc}")
                else:
                    raw_text = disk_path.read_text(encoding="utf-8", errors="replace")
                    file_cache[src_doc] = (_normalize_ws(raw_text), _normalize_alnum(raw_text))
            if src_doc in file_cache:
                raw_ws, raw_alnum = file_cache[src_doc]
                if not _snippet_exists_in_text(quote, raw_ws, raw_alnum):
                    reasons.append(f"quote_not_found_on_disk:{quote[:80]!r}")

    if val is not None:
        ok_num, num_err = _value_supported_by_quote(val, unit, quote)
        if not ok_num:
            reasons.append(num_err)

    expected_light = str(raw_item.get("expected_light_now") or "").strip().lower()
    engine_verdict: str | None = None
    engine_light: str | None = None
    if val is not None:
        if _compare(val, op, threshold):
            engine_verdict = "breached"
        elif warn_threshold is not None and _compare(val, op, warn_threshold):
            engine_verdict = "approaching"
        else:
            engine_verdict = "safe"
        engine_light = _VERDICT_TO_LIGHT[engine_verdict]
        if expected_light not in _VALID_LIGHTS:
            reasons.append(f"invalid_expected_light:{expected_light!r}")
        elif expected_light != engine_light:
            reasons.append(
                f"light_mismatch: expected_light={expected_light!r} vs engine={engine_light!r} "
                f"(val={val} vs {op} {threshold}, warn={warn_threshold})"
            )

    period_label = str(raw_item.get("period_label") or "").strip()
    summary = str(raw_item.get("observed_summary") or "").strip()
    if not period_label:
        reasons.append("period_label_missing")
    if not summary:
        reasons.append("observed_summary_missing")

    return {
        "rule_id": rid,
        "claim_id": rule["claim_id"],
        "ticker": rule["target_id"],
        "label": rule["label"],
        "unit": unit or None,
        "op": op,
        "threshold": threshold,
        "warn_threshold": warn_threshold,
        "previous_value": rule.get("last_observed_value"),
        "previous_period": rule.get("last_observed_period"),
        "extraction_status": "found",
        "extracted_value": val,
        "period_label": period_label,
        "source_doc": src_doc,
        "filing_date": filing_date,
        "quote_snippet": quote[:220],
        "observed_summary": summary[:220],
        "expected_light_now": expected_light,
        "engine_verdict": engine_verdict,
        "engine_light": engine_light,
        "gate_ok": len(reasons) == 0,
        "reject_reasons": reasons,
    }
