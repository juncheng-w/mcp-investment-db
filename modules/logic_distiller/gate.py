"""Deterministic validation, unit safety, and dry-run PoT rule evaluation gate."""

from __future__ import annotations

import json
import math
from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs.claims_validation import validate_claims_ops
from modules.logic_vcs.entity_view import classify_lifecycle_mode
from modules.logic_vcs.rule_evaluator import (
    _eval_event_watch,
    _eval_filing_fact,
    _eval_metric_rule,
)
from modules.logic_vcs.rules import LABEL_MAX_CHARS, validate_rule_spec
from modules.logic_vcs.vocab import LogicVcsError, load_vocab, validate_iso_date, validate_vocab_value

from .context import extract_key_numbers, find_missing_numbers


def _check_pct_unit(raw: Any, field: str, errors: list[str]) -> None:
    if raw is None or isinstance(raw, bool):
        return
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return
    if math.isfinite(val) and abs(val) > 3.0:
        errors.append(
            f"{field}={val} 在 unit='%' 时超过 3.0，疑似未转为小数（如 28% 应写 0.28）"
        )


def _check_op_label_polarity(label: str, op: str, loc: str, errors: list[str]) -> None:
    """Catch classic LLM inversion where 'safe condition' is emitted instead of 'breach op'."""
    negated_low = ("未降至", "未能降至", "未跌破", "未能跌破", "未低于", "未回落至", "不低于", "不小于")
    negated_high = ("未突破", "未能突破", "未超过", "未能超过", "未高于", "不超过", "不高于")
    if any(w in label for w in negated_low) or any(w in label for w in negated_high):
        return
    low_words = ("跌破", "低于", "小于", "萎缩至", "降至", "回落至")
    high_words = ("突破", "超过", "高于", "大于", "升至", "飙升至")
    has_low = any(w in label for w in low_words)
    has_high = any(w in label for w in high_words)
    if has_low and not has_high and op in (">", ">="):
        errors.append(
            f"{loc} 语义方向反转：label={label!r} 表示下行触发，但 op={op!r}（op 须表示违约触发条件，应为 '<' 或 '<='）"
        )
    elif has_high and not has_low and op in ("<", "<="):
        errors.append(
            f"{loc} 语义方向反转：label={label!r} 表示上行触发，但 op={op!r}（op 须表示违约触发条件，应为 '>' 或 '>='）"
        )


def _norm_opt_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _collect_text_blob(normalized: dict[str, Any]) -> str:
    parts: list[str] = [
        str(normalized.get("thesis") or ""),
        str(normalized.get("anchor") or ""),
    ]
    for item in normalized.get("claims") or []:
        c = item["claim"]
        parts.append(str(c.get("short_label") or ""))
        parts.append(str(c.get("claim_text") or ""))
        parts.append(str(c.get("falsification_rule") or ""))
        for r in item.get("rules") or []:
            parts.append(str(r.get("label") or ""))
            parts.append(str(r.get("last_observed_text") or ""))
            if r.get("last_observed_value") is not None:
                parts.append(str(r["last_observed_value"]))
    return "\n".join(parts)


def validate_and_dry_eval(
    config: AppConfig,
    payload: Any,
    *,
    source_mode: str,
    scope: str,
    target_id: str,
    source_text: str,
    metrics_menu: dict[str, Any],
    as_of: str,
) -> dict[str, Any]:
    """Validate distilled JSON against SSOT vocab, rule schema, unit safety, and live PoT eval."""
    hard_errors: list[str] = []
    warnings: list[str] = []
    rule_evals: list[dict[str, Any]] = []

    if not isinstance(payload, dict):
        return {
            "ok": False,
            "hard_errors": ["模型输出必须是 JSON 对象"],
            "warnings": [],
            "normalized": {},
            "rule_evaluations": [],
            "missing_numbers": [],
        }

    vocab = load_vocab(config)
    thesis = str(payload.get("thesis") or "").strip()
    anchor = str(payload.get("anchor") or "").strip() if payload.get("anchor") is not None else ""
    display_title = str(payload.get("display_title") or "").strip()[:60] or None

    if source_mode == "owner_note":
        if not thesis:
            hard_errors.append("owner_note 模式 thesis 不能为空")
        if not anchor:
            hard_errors.append("owner_note 模式 anchor 不能为空")
    elif not thesis:
        hard_errors.append("external_article 模式 thesis（摘要）不能为空")

    req_meta = source_mode == "owner_note"
    vcs_meta: dict[str, Any] = {}
    for field, vkey in (
        ("stance", "stance"),
        ("confidence", "confidence"),
        ("holding_horizon", "holding_horizon"),
    ):
        try:
            vcs_meta[field] = validate_vocab_value(
                vkey, payload.get(field), required=req_meta, vocab=vocab
            )
        except LogicVcsError as exc:
            hard_errors.append(str(exc))
    try:
        vcs_meta["next_review_date"] = validate_iso_date(
            payload.get("next_review_date"), "next_review_date"
        )
        if req_meta and not vcs_meta["next_review_date"]:
            hard_errors.append("owner_note 模式缺少 next_review_date")
    except LogicVcsError as exc:
        hard_errors.append(str(exc))

    raw_claims = payload.get("claims")
    normalized_claims: list[dict[str, Any]] = []
    if not isinstance(raw_claims, list) or not raw_claims:
        hard_errors.append("claims 必须为非空数组")
    else:
        q_end = (metrics_menu.get("quarterly") or {}).get("period_end_date")
        a_end = (metrics_menu.get("annual") or {}).get("period_end_date")
        for ci, raw_c in enumerate(raw_claims):
            if not isinstance(raw_c, dict):
                hard_errors.append(f"claims[{ci}] 必须为对象")
                continue
            claim_op_in = {
                "op": "create",
                "short_label": raw_c.get("short_label"),
                "claim_text": raw_c.get("claim_text"),
                "claim_type": raw_c.get("claim_type"),
                "horizon_end_date": raw_c.get("horizon_end_date"),
                "horizon_precision": raw_c.get("horizon_precision"),
                "review_date": raw_c.get("review_date"),
                "observable_metric": raw_c.get("observable_metric"),
                "falsification_rule": raw_c.get("falsification_rule"),
            }
            try:
                validated_c = validate_claims_ops(config, [claim_op_in], vocab=vocab)[0]
            except LogicVcsError as exc:
                hard_errors.append(f"claims[{ci}]: {exc}")
                continue

            lmode = classify_lifecycle_mode(
                validated_c.get("claim_type"), validated_c.get("horizon_precision")
            )
            if lmode == "forecast" and not validated_c.get("horizon_end_date"):
                hard_errors.append(f"claims[{ci}] 为 forecast，必须填写 horizon_end_date")

            raw_rules = raw_c.get("rules") or []
            if not isinstance(raw_rules, list):
                hard_errors.append(f"claims[{ci}].rules 必须为数组")
                raw_rules = []
            norm_rules: list[dict[str, Any]] = []
            for ri, raw_r in enumerate(raw_rules):
                if not isinstance(raw_r, dict):
                    hard_errors.append(f"claims[{ci}].rules[{ri}] 必须为对象")
                    continue
                r_kind = str(raw_r.get("rule_kind") or "").strip().lower()
                r_label = str(raw_r.get("label") or "").strip()
                r_sev = str(raw_r.get("severity") or "warning").strip().lower()
                if not r_label or len(r_label) > LABEL_MAX_CHARS:
                    hard_errors.append(
                        f"claims[{ci}].rules[{ri}].label 长度须为 1..{LABEL_MAX_CHARS}"
                    )
                    continue
                if r_sev not in ("warning", "kill"):
                    hard_errors.append(
                        f"claims[{ci}].rules[{ri}].severity 须为 warning/kill，收到 {r_sev!r}"
                    )
                    continue
                try:
                    spec = validate_rule_spec(r_kind, raw_r.get("rule_spec"))
                except LogicVcsError as exc:
                    hard_errors.append(f"claims[{ci}].rules[{ri}]: {exc}")
                    continue

                obs_val = _norm_opt_float(raw_r.get("last_observed_value"))
                obs_text = str(raw_r.get("last_observed_text") or "").strip() or None
                obs_period = str(raw_r.get("last_observed_period") or "").strip() or None
                obs_source = str(raw_r.get("last_observed_source") or "").strip() or None

                if spec.get("unit") == "%":
                    _check_pct_unit(spec.get("threshold"), f"claims[{ci}].rules[{ri}].threshold", hard_errors)
                    _check_pct_unit(spec.get("warn_threshold"), f"claims[{ci}].rules[{ri}].warn_threshold", hard_errors)
                    _check_pct_unit(obs_val, f"claims[{ci}].rules[{ri}].last_observed_value", hard_errors)

                if lmode == "forecast" and r_kind == "filing_fact" and obs_val is not None:
                    hard_errors.append(
                        f"claims[{ci}].rules[{ri}] 挂在 forecast 上的 filing_fact 的 last_observed_value 应为 null（当前基线放 last_observed_text，避免用旧财报值误判未来预测）"
                    )

                # Dry-run deterministic PoT evaluation
                rule_obj = {
                    "rule_id": f"dry_{ci}_{ri}",
                    "claim_id": f"dry_c_{ci}",
                    "rule_kind": r_kind,
                    "severity": r_sev,
                    "label": r_label,
                    "rule_spec": spec,
                    "last_observed_value": obs_val,
                    "last_observed_text": obs_text,
                    "last_observed_period": obs_period,
                    "last_observed_at": f"{as_of}T00:00:00Z" if obs_val is not None else None,
                    "last_observed_source": obs_source,
                }
                if r_kind == "metric_rule":
                    ev = _eval_metric_rule(
                        config,
                        rule_obj,
                        claim_scope=scope,
                        claim_target_id=target_id,
                        as_of=as_of,
                    )
                    if ev["verdict"] == "insufficient_data":
                        hard_errors.append(
                            f"claims[{ci}].rules[{ri}] 试算为 insufficient_data（该指标在 DB 中缺失或为 NULL，应改用 filing_fact）: {ev.get('detail')}"
                        )
                    if lmode == "forecast" and spec.get("table") == "financial_periods":
                        latest_end = a_end if spec.get("period_type") == "annual" else q_end
                        min_end = spec.get("min_period_end_date")
                        if not min_end:
                            hard_errors.append(
                                f"claims[{ci}].rules[{ri}] 挂在 forecast 上必须填写 min_period_end_date（严格晚于 {latest_end}）"
                            )
                        elif latest_end and min_end <= latest_end and ev["verdict"] == "breached":
                            hard_errors.append(
                                f"claims[{ci}].rules[{ri}] forecast 的 min_period_end_date={min_end} <= 最新已披露 {latest_end}，产生假红灯"
                            )
                elif r_kind == "filing_fact":
                    ev = _eval_filing_fact(rule_obj, as_of=as_of)
                else:
                    ev = _eval_event_watch(rule_obj, [], as_of=as_of)

                # Deterministic semantic cross-check: compare LLM's declared expected_verdict_now
                # against actual engine verdict to catch inverted ops without relying on fragile regexes.
                raw_expected = raw_r.get("expected_verdict_now")
                expected_v = str(raw_expected).strip().lower() if raw_expected is not None else ""
                valid_expected = {"safe", "approaching", "breached", "unverified"}
                if expected_v and expected_v != "null":
                    if expected_v not in valid_expected:
                        hard_errors.append(
                            f"claims[{ci}].rules[{ri}].expected_verdict_now 非法: {raw_expected!r}（仅允许 safe/approaching/breached/unverified）"
                        )
                    elif ev["verdict"] != expected_v and ev["verdict"] != "insufficient_data":
                        hard_errors.append(
                            f"claims[{ci}].rules[{ri}] 语义对账失败：模型预期 expected_verdict_now={expected_v!r}，"
                            f"但引擎实算为 {ev['verdict']!r}（{ev.get('detail')}）。请核查 op/threshold 是否把安全条件与违约条件写反！"
                        )
                elif r_kind in ("metric_rule", "filing_fact"):
                    # Fallback heuristic only when caller/model omitted expected_verdict_now.
                    _check_op_label_polarity(r_label, spec["op"], f"claims[{ci}].rules[{ri}]", hard_errors)

                rule_evals.append(
                    {
                        "claim_short_label": validated_c["short_label"],
                        "lifecycle_mode": lmode,
                        "rule_kind": r_kind,
                        "severity": r_sev,
                        "label": r_label,
                        "verdict": ev["verdict"],
                        "detail": ev.get("detail"),
                    }
                )
                if ev["verdict"] == "breached" and lmode != "forecast":
                    warnings.append(f"REAL_BREACHED? [{lmode}] {r_label} -> {ev.get('detail')}")

                norm_rules.append(
                    {
                        "rule_kind": r_kind,
                        "severity": r_sev,
                        "label": r_label,
                        "rule_spec": spec,
                        "last_observed_value": obs_val,
                        "last_observed_text": obs_text,
                        "last_observed_period": obs_period,
                        "last_observed_source": obs_source,
                    }
                )

            normalized_claims.append(
                {"claim": validated_c, "lifecycle_mode": lmode, "rules": norm_rules}
            )

    normalized: dict[str, Any] = {
        "display_title": display_title,
        "vcs_meta": vcs_meta,
        "thesis": thesis,
        "anchor": anchor or None,
        "claims": normalized_claims,
    }
    src_nums = extract_key_numbers(source_text, limit=40)
    missing_nums = find_missing_numbers(src_nums, _collect_text_blob(normalized))
    if missing_nums:
        warnings.append(
            f"疑似未保留的原文数字 ({len(missing_nums)}): {', '.join(missing_nums[:12])}"
        )

    return {
        "ok": len(hard_errors) == 0,
        "hard_errors": hard_errors,
        "warnings": warnings,
        "normalized": normalized,
        "rule_evaluations": rule_evals,
        "missing_numbers": missing_nums,
    }
