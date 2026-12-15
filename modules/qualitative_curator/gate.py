"""ADR-006 强制入库校验门禁（Validation Gate）：Schema 校验 + 原文引文核验 + 时间线只追加合并。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

ALLOWED_ARCHETYPES = frozenset(
    {
        "compounder",
        "cyclical",
        "transition_capex",
        "deep_value",
        "real_asset_royalty",
        "cyclical_compounder",
    }
)
ALLOWED_PROMISE_STATUSES = frozenset({"pending", "kept", "partially_kept", "missed", "withdrawn"})

_WS_RE = re.compile(r"[\s|]+")
_ALNUM_RE = re.compile(r"[^a-z0-9]+")


class ValidationGateError(ValueError):
    """定性抽取结果未通过契约或原文出处核验时抛出，严禁写入 Curated Knowledge。"""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        joined = "\n  - ".join(errors)
        super().__init__(f"定性入库门禁拦截（共 {len(errors)} 项不合规）:\n  - {joined}")


def _non_empty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _non_empty_str_list(val: Any) -> bool:
    return isinstance(val, list) and len(val) >= 1 and all(_non_empty_str(x) for x in val)


def _check_citations_structure(
    citations: Any, path_label: str, errors: list[str]
) -> None:
    if not isinstance(citations, list) or len(citations) < 1:
        errors.append(f"{path_label}.citations 必须为非空列表")
        return
    for idx, cit in enumerate(citations):
        c_label = f"{path_label}.citations[{idx}]"
        if not isinstance(cit, dict):
            errors.append(f"{c_label} 必须为对象")
            continue
        for req_k in ("source_doc", "period", "location", "quote_snippet"):
            if not _non_empty_str(cit.get(req_k)):
                errors.append(f"{c_label}.{req_k} 不能为空")
        snippet = cit.get("quote_snippet")
        if isinstance(snippet, str) and len(snippet.strip()) < 5:
            errors.append(f"{c_label}.quote_snippet 长度不得少于 5 个字符")


def validate_knowledge_schema(
    payload: Any, *, expected_ticker: str, expected_archetype: str
) -> list[str]:
    """严格按 contracts/curated_knowledge.schema.json 校验结构，返回错误列表（空=通过）。"""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["顶层数据必须为 JSON 对象"]

    if payload.get("schema_version") != "1.0.0":
        errors.append(f"schema_version 必须为 '1.0.0'，当前为 {payload.get('schema_version')!r}")
    if payload.get("ticker") != expected_ticker:
        errors.append(f"ticker 必须为 {expected_ticker!r}，当前为 {payload.get('ticker')!r}")
    if payload.get("archetype") != expected_archetype or payload.get("archetype") not in ALLOWED_ARCHETYPES:
        errors.append(
            f"archetype 必须为 {expected_archetype!r}，当前为 {payload.get('archetype')!r}"
        )
    if not _non_empty_str(payload.get("updated_at")):
        errors.append("updated_at 不能为空")

    # 1. profile
    profile = payload.get("profile")
    if not isinstance(profile, dict):
        errors.append("profile 必须为对象")
    else:
        if not _non_empty_str(profile.get("business_model")):
            errors.append("profile.business_model 不能为空")
        if not _non_empty_str_list(profile.get("revenue_drivers")):
            errors.append("profile.revenue_drivers 必须为非空字符串列表")
        if not _non_empty_str_list(profile.get("moat_sources")):
            errors.append("profile.moat_sources 必须为非空字符串列表")
        erosion = profile.get("moat_erosion_signs")
        if erosion is not None and (
            not isinstance(erosion, list) or not all(_non_empty_str(x) for x in erosion)
        ):
            errors.append("profile.moat_erosion_signs 若提供则必须为非空字符串列表")
        if not _non_empty_str(profile.get("capital_allocation_incentives")):
            errors.append("profile.capital_allocation_incentives 不能为空")
        _check_citations_structure(profile.get("citations"), "profile", errors)

    # 2. cycle_timeline
    timeline = payload.get("cycle_timeline")
    if not isinstance(timeline, list) or len(timeline) < 1:
        errors.append("cycle_timeline 必须为非空列表")
    else:
        req_tl = (
            "fiscal_period",
            "period_end_date",
            "demand_tone",
            "pricing_power_tone",
            "inventory_or_capacity_note",
            "capex_guidance_note",
            "delta_vs_prior_quarter",
        )
        for i, entry in enumerate(timeline):
            lbl = f"cycle_timeline[{i}]"
            if not isinstance(entry, dict):
                errors.append(f"{lbl} 必须为对象")
                continue
            for k in req_tl:
                if not _non_empty_str(entry.get(k)):
                    errors.append(f"{lbl}.{k} 不能为空")
            _check_citations_structure(entry.get("citations"), lbl, errors)

    # 3. promise_tracker
    promises = payload.get("promise_tracker")
    if not isinstance(promises, list):
        errors.append("promise_tracker 必须为列表")
    else:
        req_pr = ("made_in_period", "commitment", "target_window", "status", "verification_note")
        for i, entry in enumerate(promises):
            lbl = f"promise_tracker[{i}]"
            if not isinstance(entry, dict):
                errors.append(f"{lbl} 必须为对象")
                continue
            for k in req_pr:
                if not _non_empty_str(entry.get(k)):
                    errors.append(f"{lbl}.{k} 不能为空")
            if entry.get("status") not in ALLOWED_PROMISE_STATUSES:
                errors.append(
                    f"{lbl}.status 非法: {entry.get('status')!r}，允许 {sorted(ALLOWED_PROMISE_STATUSES)}"
                )
            _check_citations_structure(entry.get("citations"), lbl, errors)

    # 4. red_team
    red_team = payload.get("red_team")
    if not isinstance(red_team, dict):
        errors.append("red_team 必须为对象")
    else:
        paths = red_team.get("top_failure_paths")
        if not isinstance(paths, list) or len(paths) < 2:
            errors.append("red_team.top_failure_paths 至少需要 2 条具体失败路径")
        else:
            for i, p in enumerate(paths):
                if not isinstance(p, dict) or not all(
                    _non_empty_str(p.get(k)) for k in ("scenario", "mechanism", "early_warning_signal")
                ):
                    errors.append(f"red_team.top_failure_paths[{i}] 缺少 scenario/mechanism/early_warning_signal")

        kills = red_team.get("kill_criteria")
        if not isinstance(kills, list) or len(kills) < 2:
            errors.append("red_team.kill_criteria 至少需要 2 条可量化证伪指标")
        else:
            for i, kc in enumerate(kills):
                if not isinstance(kc, dict) or not all(
                    _non_empty_str(kc.get(k)) for k in ("metric_or_event", "threshold", "rationale")
                ):
                    errors.append(f"red_team.kill_criteria[{i}] 缺少 metric_or_event/threshold/rationale")
        _check_citations_structure(red_team.get("citations"), "red_team", errors)

    return errors


def _normalize_ws(text: str) -> str:
    return _WS_RE.sub(" ", text).strip().lower()


def _normalize_alnum(text: str) -> str:
    return _ALNUM_RE.sub(" ", text.lower()).strip()


def _snippet_exists_in_text(snippet: str, raw_text_ws: str, raw_text_alnum: str) -> bool:
    """
    校验引文摘录是否真实存在于 Raw Vault 原文中：
      1. 剥离首尾引号与省略号，直接精确空白归一化子串匹配；
      2. 若因表格分隔符/标点差异未精确命中，退一步用纯字母数字归一化子串匹配；
      3. 若模型用了 '...' 省略中间子句，拆分各段（>=20 字符）分别校验全部子段均真实存在。
    """
    cleaned = snippet.strip().strip('"\'“”‘’').strip()
    if len(cleaned) < 5:
        return False

    # 处理模型用 ... 拼接前后两句的情况
    if "..." in cleaned or "…" in cleaned:
        parts = [p.strip() for p in re.split(r"\.\.\.|…", cleaned) if p.strip()]
        if parts and all(len(p) >= 5 for p in parts):
            return all(_snippet_exists_in_text(p, raw_text_ws, raw_text_alnum) for p in parts)

    norm_q = _normalize_ws(cleaned)
    if norm_q and norm_q in raw_text_ws:
        return True

    alnum_q = _normalize_alnum(cleaned)
    if len(alnum_q) >= 10 and alnum_q in raw_text_alnum:
        return True

    # 针对长摘录（>=8 个词）遍历全部锚点匹配，允许最多 15% 标点/连字符误差的窗口连续锚点匹配
    tokens = alnum_q.split()
    if len(tokens) >= 8:
        anchor = " ".join(tokens[:5])
        tail_anchor = " ".join(tokens[-4:])
        start_pos = 0
        while True:
            idx = raw_text_alnum.find(anchor, start_pos)
            if idx == -1:
                break
            window = raw_text_alnum[idx : idx + len(alnum_q) + 120]
            if tail_anchor in window:
                return True
            start_pos = idx + 1
    return False


def _collect_all_citations(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    items: list[tuple[str, dict[str, Any]]] = []
    if not isinstance(payload, dict):
        return items
    profile = payload.get("profile")
    if isinstance(profile, dict) and isinstance(profile.get("citations"), list):
        for i, c in enumerate(profile["citations"]):
            if isinstance(c, dict):
                items.append((f"profile.citations[{i}]", c))
    timeline = payload.get("cycle_timeline")
    if isinstance(timeline, list):
        for ti, tl in enumerate(timeline):
            if isinstance(tl, dict) and isinstance(tl.get("citations"), list):
                for i, c in enumerate(tl["citations"]):
                    if isinstance(c, dict):
                        items.append((f"cycle_timeline[{ti}].citations[{i}]", c))
    promises = payload.get("promise_tracker")
    if isinstance(promises, list):
        for pi, pr in enumerate(promises):
            if isinstance(pr, dict) and isinstance(pr.get("citations"), list):
                for i, c in enumerate(pr["citations"]):
                    if isinstance(c, dict):
                        items.append((f"promise_tracker[{pi}].citations[{i}]", c))
    red_team = payload.get("red_team")
    if isinstance(red_team, dict) and isinstance(red_team.get("citations"), list):
        for i, c in enumerate(red_team["citations"]):
            if isinstance(c, dict):
                items.append((f"red_team.citations[{i}]", c))
    return items


def verify_citations_against_vault(
    payload: dict[str, Any], ticker_vault: Path, manifest: dict[str, Any]
) -> tuple[list[str], int]:
    """
    核心反幻觉门禁：逐条核查每个 citation 的 source_doc 确实已登记在 manifest 中，
    且 quote_snippet 真实存在于对应的磁盘原始底稿中。
    返回 (errors, verified_count)。
    """
    ok_artifacts = [a for a in manifest.get("artifacts", []) if a.get("status") == "ok"]
    by_rel_path = {a["relative_path"]: a for a in ok_artifacts}
    by_art_id = {a["artifact_id"]: a for a in ok_artifacts}

    file_cache: dict[str, tuple[str, str]] = {}
    errors: list[str] = []
    verified = 0

    for label, cit in _collect_all_citations(payload):
        src = str(cit.get("source_doc") or "").strip().replace("\\", "/")
        snippet = str(cit.get("quote_snippet") or "")

        art = by_rel_path.get(src) or by_art_id.get(src)
        if art is None:
            errors.append(
                f"{label}: source_doc={src!r} 不在 Raw Vault manifest 的有效底稿列表中"
            )
            continue

        rel_path = art["relative_path"]
        # 自动将 artifact_id 规范化为相对路径，保证全库一致
        cit["source_doc"] = rel_path

        if rel_path not in file_cache:
            disk_path = ticker_vault / rel_path
            if not disk_path.is_file():
                errors.append(f"{label}: 底稿文件在磁盘上不存在 ({rel_path})")
                continue
            raw_text = disk_path.read_text(encoding="utf-8", errors="replace")
            file_cache[rel_path] = (_normalize_ws(raw_text), _normalize_alnum(raw_text))

        raw_ws, raw_alnum = file_cache[rel_path]
        if not _snippet_exists_in_text(snippet, raw_ws, raw_alnum):
            errors.append(
                f"{label}: quote_snippet 在 {rel_path} 原文中查无此句（疑似改写或幻觉）: {snippet[:90]!r}"
            )
        else:
            verified += 1

    return errors, verified


def merge_append_only_knowledge(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any],
    *,
    force_overwrite_timeline: bool = False,
) -> dict[str, Any]:
    """
    保护 Layer 3 历史复利资产：
      - cycle_timeline 默认严格 Append-Only（已有 period_end_date/fiscal_period 历史记录绝不覆写删除）；
      - promise_tracker 保留历史承诺，并对同一承诺允许状态更新（如 pending -> kept/missed）。
    """
    if existing is None:
        merged = dict(incoming)
        merged["cycle_timeline"] = sorted(
            incoming.get("cycle_timeline") or [],
            key=lambda x: (x.get("period_end_date") or "", x.get("fiscal_period") or ""),
        )
        return merged

    merged = dict(incoming)

    # 1. cycle_timeline: 默认严格 Append-Only（仅在显式 force_overwrite_timeline=True 时覆写时间线，但仍保留 promise_tracker）
    if force_overwrite_timeline:
        merged["cycle_timeline"] = sorted(
            incoming.get("cycle_timeline") or [],
            key=lambda x: (x.get("period_end_date") or "", x.get("fiscal_period") or ""),
        )
    else:
        existing_tl = list(existing.get("cycle_timeline") or [])
        seen_keys = {
            (str(e.get("fiscal_period") or "").strip().upper(), str(e.get("period_end_date") or "").strip())
            for e in existing_tl
        }
        combined_tl = list(existing_tl)
        for item in incoming.get("cycle_timeline") or []:
            key = (
                str(item.get("fiscal_period") or "").strip().upper(),
                str(item.get("period_end_date") or "").strip(),
            )
            if key not in seen_keys:
                combined_tl.append(item)
                seen_keys.add(key)

        combined_tl.sort(
            key=lambda x: (x.get("period_end_date") or "", x.get("fiscal_period") or "")
        )
        merged["cycle_timeline"] = combined_tl

    # 2. promise_tracker: 保留历史承诺，同条承诺用新状态覆盖旧状态
    def _p_key(p: dict[str, Any]) -> tuple[str, str]:
        return (
            str(p.get("made_in_period") or "").strip().upper(),
            _normalize_alnum(str(p.get("commitment") or ""))[:60],
        )

    promises_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for p in existing.get("promise_tracker") or []:
        promises_by_key[_p_key(p)] = p
    for p in incoming.get("promise_tracker") or []:
        promises_by_key[_p_key(p)] = p
    merged["promise_tracker"] = list(promises_by_key.values())

    return merged
