"""确定性信源覆盖度体检、TTM/FY/单季口径对齐、30天财报日历推算与 Theme/Anchor 目录（零 AI）。"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any

from modules.core_store import AppConfig, get_db_connection, load_manifest, validate_ticker
from modules.virtual_clock.clock import ClockProtocol

# ADR-010/016: 标准行业与主题中继枢纽节点（消除跨公司 O(N^2) 边爆炸；全市场宏观独立存于 04_owner_notes/_macro/MARKET.md）
STANDARD_THEME_HUBS: dict[str, str] = {
    "Theme:Hyperscaler_AI_CapEx": "超大规模云厂与 AI 算力基础设施资本开支周期",
    "Theme:AI_Open_Weight_And_Harness": "AI 技术范式转移：开源权重平权与 Agent/Harness 系统工程（排斥闭源堆算力）",
    "Theme:Memory_Supply_Discipline": "存储芯片行业供给纪律、晶圆厂扩产与价格周期",
    "Theme:Geopolitical_Taiwan_Fab_Risk": "台湾半导体晶圆制造地缘集中度与供应链风险",
    "Theme:Credit_Refinancing_Cycle": "高杠杆企业债券再融资窗口与信用利差传导周期",
    "Theme:US_Payment_Regulation": "美国支付网络费率监管（CCCA/Reg II）与替代支付轨道",
    "Theme:Enterprise_IT_Spend": "全球企业 IT 预算与软件/安全采购支出周期",
}

_THEME_SLUG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,63}$")
_THEME_MENTION_RE = re.compile(r"\bTheme:([A-Za-z][A-Za-z0-9_]{1,63})\b")
_THEME_DEF_RE = re.compile(r"(?m)^-\s*\*\*主题定义\*\*：(.+)$")


def normalize_theme_id(raw: str) -> tuple[str, str]:
    """校验并标准化主题 ID，返回 (canonical_theme_id, slug)，例如 ('Theme:Memory_Supply_Discipline', 'Memory_Supply_Discipline')。"""
    text = str(raw or "").strip()
    if text.lower().startswith("theme:"):
        slug = text.split(":", 1)[1].strip()
    else:
        slug = text
    if not _THEME_SLUG_RE.fullmatch(slug):
        raise ValueError(
            f"非法 theme_id: {raw!r}（slug 须以字母开头，仅含字母/数字/下划线，长度 2–64）"
        )
    return f"Theme:{slug}", slug


def extract_theme_mentions(text: str | None) -> list[str]:
    """从任意 Markdown/文本中确定性提取去重排序后的 Theme:<Slug> 列表。"""
    if not text:
        return []
    found = {f"Theme:{m.group(1)}" for m in _THEME_MENTION_RE.finditer(text)}
    return sorted(found)


def _extract_theme_label_from_md(md: str, default_label: str) -> str:
    m = _THEME_DEF_RE.search(md)
    if m:
        val = m.group(1).strip()
        if val and val != "（待补充）":
            return val
    return default_label


def build_theme_hub_catalog(config: AppConfig | None = None) -> dict[str, dict[str, str]]:
    """返回所有合法 Theme 中继枢纽节点（ticker='THEME', grade='B'），并自动合并 04_owner_notes/_themes/*.md 自定义主题。"""
    catalog: dict[str, dict[str, str]] = {
        tid: {
            "anchor_id": tid,
            "ticker": "THEME",
            "grade": "B",
            "label": label,
        }
        for tid, label in STANDARD_THEME_HUBS.items()
    }
    if config is not None:
        themes_dir = config.owner_notes_dir / "_themes"
        if themes_dir.is_dir():
            for md_path in sorted(themes_dir.glob("*.md")):
                slug = md_path.stem
                if not _THEME_SLUG_RE.fullmatch(slug):
                    continue
                tid = f"Theme:{slug}"
                default_lbl = STANDARD_THEME_HUBS.get(tid, slug.replace("_", " "))
                try:
                    md_text = md_path.read_text(encoding="utf-8")
                except OSError:
                    continue
                label = _extract_theme_label_from_md(md_text, default_lbl)
                catalog[tid] = {
                    "anchor_id": tid,
                    "ticker": "THEME",
                    "grade": "B",
                    "label": label,
                }
    return catalog


def load_layered_owner_notes(
    config: AppConfig,
    *,
    tickers: list[str] | None = None,
    evidence_links_doc: dict[str, Any] | None = None,
    extra_text: str | None = None,
) -> dict[str, Any]:
    """
    读取三层 Owner 驾驶舱上下文（ADR-016）：
      1. 全市场宏观：04_owner_notes/_macro/MARKET.md
      2. 行业/主题中观：04_owner_notes/_themes/<Slug>.md
      3. 单标的挂载关系：结合 evidence_links.json 与 <TICKER>.md 内的 Theme:<Slug> 声明
    仅供 L2/L3（mcp_server / briefing_engine）只读使用，严禁 L1 盲审模块调用。
    """
    macro_path = config.owner_notes_dir / "_macro" / "MARKET.md"
    market_macro = macro_path.read_text(encoding="utf-8") if macro_path.is_file() else None

    all_theme_notes: dict[str, str] = {}
    themes_dir = config.owner_notes_dir / "_themes"
    if themes_dir.is_dir():
        for md_path in sorted(themes_dir.glob("*.md")):
            slug = md_path.stem
            if not _THEME_SLUG_RE.fullmatch(slug):
                continue
            try:
                all_theme_notes[f"Theme:{slug}"] = md_path.read_text(encoding="utf-8")
            except OSError:
                continue

    links = (evidence_links_doc or {}).get("links") or []
    linked_themes_by_ticker: dict[str, list[str]] = {}
    relevant_theme_ids: set[str] = set(extract_theme_mentions(extra_text))

    for raw_t in tickers or []:
        t = validate_ticker(raw_t)
        t_themes: set[str] = set()
        # 来源 A：双链证据网中与该标的直接相连的 Theme 枢纽
        for lnk in links:
            if not isinstance(lnk, dict):
                continue
            src_t = str(lnk.get("source_ticker") or "")
            tgt_t = str(lnk.get("target_ticker") or "")
            src_id = str(lnk.get("source_id") or "")
            tgt_id = str(lnk.get("target_id") or "")
            if src_t == t and tgt_id.startswith("Theme:"):
                t_themes.add(tgt_id)
            elif tgt_t == t and src_id.startswith("Theme:"):
                t_themes.add(src_id)
        # 来源 B：该标的个人笔记中显式声明的 Theme:<Slug> 挂载
        note_path = config.owner_notes_dir / f"{t}.md"
        if note_path.is_file():
            t_themes.update(extract_theme_mentions(note_path.read_text(encoding="utf-8")))
        sorted_t = sorted(t_themes)
        linked_themes_by_ticker[t] = sorted_t
        relevant_theme_ids.update(sorted_t)

    relevant_theme_notes = {
        tid: all_theme_notes[tid]
        for tid in sorted(relevant_theme_ids)
        if tid in all_theme_notes
    }
    return {
        "market_macro": market_macro,
        "has_market_macro": market_macro is not None,
        "all_theme_ids_with_notes": sorted(all_theme_notes.keys()),
        "linked_themes_by_ticker": linked_themes_by_ticker,
        "relevant_theme_notes": relevant_theme_notes,
        "all_theme_notes": all_theme_notes,
    }


def gather_ticker_dossier_inputs(
    config: AppConfig,
    ticker: str,
    *,
    include_owner_notes: bool = True,
) -> dict[str, Any]:
    """只读聚合 Layer 1–4 既有事实资产，绝不修改任何上游数据；L1 盲审可设 include_owner_notes=False。"""
    norm_ticker = validate_ticker(ticker)
    manifest = load_manifest(config, norm_ticker)

    conn = get_db_connection(config)
    try:
        comp_row = conn.execute(
            "SELECT * FROM companies WHERE ticker = ?", (norm_ticker,)
        ).fetchone()
        if comp_row is None:
            raise ValueError(f"companies 表中找不到 {norm_ticker}，请先运行 Stage 1–3")

        snap_row = conn.execute(
            "SELECT * FROM valuation_snapshots WHERE ticker = ? ORDER BY snapshot_date DESC LIMIT 1",
            (norm_ticker,),
        ).fetchone()

        annual_rows = conn.execute(
            """
            SELECT * FROM financial_periods
            WHERE ticker = ? AND period_type = 'annual'
            ORDER BY period_end_date DESC LIMIT 5
            """,
            (norm_ticker,),
        ).fetchall()

        quarterly_rows = conn.execute(
            """
            SELECT * FROM financial_periods
            WHERE ticker = ? AND period_type = 'quarterly'
            ORDER BY period_end_date DESC LIMIT 6
            """,
            (norm_ticker,),
        ).fetchall()

        rpo_row = conn.execute(
            """
            SELECT rpo_backlog, period_end_date, fiscal_year, fiscal_period
            FROM financial_periods
            WHERE ticker = ? AND rpo_backlog IS NOT NULL
            ORDER BY period_end_date DESC LIMIT 1
            """,
            (norm_ticker,),
        ).fetchone()

        insider_rows = conn.execute(
            """
            SELECT * FROM insider_trades
            WHERE ticker = ?
            ORDER BY COALESCE(transaction_date, filing_date) DESC
            """,
            (norm_ticker,),
        ).fetchall()
    finally:
        conn.close()

    kb_path = config.curated_kb_dir / norm_ticker / "knowledge.json"
    knowledge = (
        json.loads(kb_path.read_text(encoding="utf-8")) if kb_path.is_file() else None
    )

    owner_note: str | None = None
    if include_owner_notes:
        note_path = config.owner_notes_dir / f"{norm_ticker}.md"
        owner_note = note_path.read_text(encoding="utf-8") if note_path.is_file() else None

    sub_path = config.raw_vault_dir / norm_ticker / "sec" / "submissions.json"
    submissions = (
        json.loads(sub_path.read_text(encoding="utf-8")) if sub_path.is_file() else None
    )

    bundle = {
        "ticker": norm_ticker,
        "manifest": manifest,
        "submissions": submissions,
        "company": dict(comp_row),
        "valuation_snapshot": dict(snap_row) if snap_row else None,
        "annuals": [dict(r) for r in annual_rows],
        "quarterlies": [dict(r) for r in quarterly_rows],
        "latest_rpo": dict(rpo_row) if rpo_row else None,
        "insider_trades": [dict(r) for r in insider_rows],
        "knowledge": knowledge,
        "owner_note": owner_note,
    }
    bundle["period_alignment"] = compute_period_alignment(bundle)
    return bundle


def compute_period_alignment(bundle: dict[str, Any]) -> dict[str, Any]:
    """
    ADR-010 确定性口径对齐器：
    明确拆分并标注 TTM 分子、最新财年 (FY) 与最新单季 (Latest Q)，
    消除 TTM Yield 与 FY 金额混用打架及年报 DIO 失真问题。
    """
    annuals = bundle.get("annuals") or []
    quarterlies = bundle.get("quarterlies") or []
    latest_ann = annuals[0] if annuals else None
    latest_q = quarterlies[0] if quarterlies else None

    last_4q = quarterlies[:4] if len(quarterlies) >= 4 else []
    contiguous_4q = False
    if len(last_4q) == 4:
        try:
            q_dates = [date.fromisoformat(str(q["period_end_date"])) for q in last_4q]
            span_days = (q_dates[0] - q_dates[-1]).days
            gaps_ok = all(65 <= (q_dates[i] - q_dates[i + 1]).days <= 120 for i in range(3))
            contiguous_4q = gaps_ok and (240 <= span_days <= 305)
        except (ValueError, KeyError, TypeError):
            contiguous_4q = False

    use_q_ttm = (
        contiguous_4q
        and latest_ann is not None
        and latest_q is not None
        and latest_q["period_end_date"] > latest_ann["period_end_date"]
    )

    def _ttm(field: str) -> float | None:
        if use_q_ttm:
            vals = [q.get(field) for q in last_4q]
            if all(v is not None for v in vals):
                return float(sum(vals))  # type: ignore[arg-type]
            return None
        return latest_ann.get(field) if latest_ann else None

    fy_end_month = (
        f"{int(latest_ann['period_end_date'].split('-')[1])}月"
        if latest_ann and latest_ann.get("period_end_date")
        else None
    )
    ttm_label = (
        f"TTM (截至 {latest_q['fiscal_year']}{latest_q['fiscal_period']} {latest_q['period_end_date']})"
        if use_q_ttm and latest_q
        else (f"FY{latest_ann['fiscal_year']} ({latest_ann['period_end_date']})" if latest_ann else "N/A")
    )

    uses_10k_share_fallback = bool(
        latest_ann and "10k_fallback" in str(latest_ann.get("source") or "")
    )
    mcap_basis = (
        "全稀释等效 A 类股本（含 B/C 类转股，来自 10-K 利润表）"
        if uses_10k_share_fallback
        else "稀释加权/流通股本（来自 SEC XBRL）"
    )

    ttm_ebitda = _ttm("ebitda")
    ttm_oi = _ttm("operating_income")
    ttm_ie = _ttm("interest_expense")
    bs_row = latest_q if (use_q_ttm and latest_q is not None) else latest_ann
    ttm_net_debt = bs_row.get("net_debt") if bs_row else None

    ttm_nd_to_ebitda: float | None = None
    if ttm_net_debt is not None and ttm_ebitda is not None and ttm_ebitda > 0:
        ttm_nd_to_ebitda = round(float(ttm_net_debt) / float(ttm_ebitda), 4)

    ttm_int_cov: float | None = None
    if ttm_oi is not None and ttm_ie is not None and abs(float(ttm_ie)) > 0:
        ttm_int_cov = round(float(ttm_oi) / abs(float(ttm_ie)), 4)

    # TTM ROIC：未跨新财季时与最新年报严格一致；跨入新财季后使用 TTM Operating Income * (1-21%) / 最新投入资本
    ttm_roic: float | None = None
    neg_inv_cap = False
    tiny_inv_cap = False
    if (
        bs_row is not None
        and bs_row.get("shareholders_equity") is not None
        and bs_row.get("total_debt") is not None
        and bs_row.get("cash_and_st_inv") is not None
    ):
        inv_cap_val = (
            float(bs_row["total_debt"])
            + float(bs_row["shareholders_equity"])
            - float(bs_row["cash_and_st_inv"])
        )
        if inv_cap_val <= 0:
            neg_inv_cap = True
        elif ttm_oi is not None and inv_cap_val <= max(1e6, abs(float(ttm_oi)) * 0.05):
            tiny_inv_cap = True

    if not use_q_ttm and latest_ann is not None:
        ttm_roic = latest_ann.get("roic")
    elif (
        ttm_oi is not None
        and bs_row is not None
        and bs_row.get("shareholders_equity") is not None
        and bs_row.get("total_debt") is not None
        and bs_row.get("cash_and_st_inv") is not None
        and not neg_inv_cap
        and not tiny_inv_cap
    ):
        inv_cap = (
            float(bs_row["total_debt"])
            + float(bs_row["shareholders_equity"])
            - float(bs_row["cash_and_st_inv"])
        )
        if inv_cap > 0:
            ttm_roic = round((float(ttm_oi) * 0.79) / inv_cap, 4)

    if ttm_roic is None and neg_inv_cap:
        ttm_roic_basis = "负投入资本（净现金高于净资产 / 预收款驱动负营运资金，ROIC 数学上不适用）"
    elif ttm_roic is None and tiny_inv_cap:
        ttm_roic_basis = "投入资本过小（近似零奇点，ROIC 不具参考意义）"
    elif use_q_ttm:
        ttm_roic_basis = "TTM NOPAT / 最新期末投入资本（含期后增发权益，保守口径）"
    else:
        ttm_roic_basis = "沿用最新财年年报 ROIC 口径"

    return {
        "fy_end_month": fy_end_month,
        "latest_fy_label": f"FY{latest_ann['fiscal_year']} ({latest_ann['period_end_date']})" if latest_ann else None,
        "latest_q_label": f"FY{latest_q['fiscal_year']}{latest_q['fiscal_period']} ({latest_q['period_end_date']})" if latest_q else None,
        "ttm_uses_newer_quarters": use_q_ttm,
        "ttm_basis_label": ttm_label,
        "uses_10k_share_fallback": uses_10k_share_fallback,
        "market_cap_basis": mcap_basis,
        "ttm_revenue": _ttm("revenue"),
        "ttm_operating_income": ttm_oi,
        "ttm_ebitda": ttm_ebitda,
        "ttm_roic": ttm_roic,
        "ttm_roic_basis": ttm_roic_basis,
        "ttm_ocf": _ttm("ocf"),
        "ttm_capex": _ttm("capex"),
        "ttm_sbc": _ttm("sbc"),
        "ttm_fcf_standard": _ttm("fcf_standard"),
        "ttm_fcf_ex_sbc": _ttm("fcf_ex_sbc"),
        "ttm_net_debt": ttm_net_debt,
        "ttm_net_debt_to_ebitda": ttm_nd_to_ebitda,
        "ttm_interest_coverage": ttm_int_cov,
        "latest_q_revenue": latest_q.get("revenue") if latest_q else None,
        "latest_q_capex": latest_q.get("capex") if latest_q else None,
        "latest_q_fcf_ex_sbc": latest_q.get("fcf_ex_sbc") if latest_q else None,
        "latest_q_capex_to_dep": latest_q.get("capex_to_dep") if latest_q else None,
        "latest_q_gross_margin": latest_q.get("gross_margin") if latest_q else None,
        "latest_q_dio": latest_q.get("dio") if latest_q else None,
    }


def estimate_upcoming_catalysts(
    bundle: dict[str, Any],
    *,
    as_of_date: date | None = None,
    window_days: int = 30,
    clock: ClockProtocol | None = None,
) -> list[dict[str, Any]]:
    """
    ADR-010: 基于 SEC submissions 历史同季度 10-Q / 10-K 披露节奏，
    确定性推算未来 window_days（默认 30 天）内即将到来的财报窗口。
    """
    today = as_of_date or (clock.today() if clock is not None else date.today())
    subs = bundle.get("submissions")
    if not isinstance(subs, dict):
        return []

    recent = (subs.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    fdates = recent.get("filingDate") or []
    n = min(len(forms), len(fdates))

    # 先收集全部实际已披露日期，用于排除“本期已提前交表”的过期提醒（如 RBRK 提前 6 天交 10-Q）
    actual_dates_by_form: dict[str, list[date]] = {}
    parsed_rows: list[tuple[str, str, date]] = []
    for i in range(n):
        form = str(forms[i] or "").strip()
        if form not in ("10-Q", "10-K", "20-F", "40-F"):
            continue
        fdate_s = str(fdates[i] or "").strip()
        try:
            fdate = date.fromisoformat(fdate_s)
        except ValueError:
            continue
        if fdate > today:
            continue
        actual_dates_by_form.setdefault(form, []).append(fdate)
        parsed_rows.append((form, fdate_s, fdate))

    events: list[dict[str, Any]] = []
    seen: set[str] = set()
    for form, fdate_s, fdate in parsed_rows:
        # 基于去年同期披露日 +365 天做季度节奏推算（依赖 days_until 窗口过滤，兼容任意 window_days）
        est_date = fdate + timedelta(days=365)
        days_until = (est_date - today).days
        if not (-10 <= days_until <= window_days):
            continue
        # 若同表单本期实际披露日已落在推算日期的 ±25 天内，说明本期已披露，不再报过期催化
        already_filed = any(
            abs((act_d - est_date).days) <= 25
            for act_d in actual_dates_by_form.get(form, [])
            if act_d != fdate
        )
        if already_filed:
            continue
        key = f"{form}_{est_date.isoformat()}"
        if key in seen:
            continue
        seen.add(key)
        if days_until < 0:
            urgency = "AWAITING_FILING"
            event_type = f"预期 {form} 窗口已过（待新披露入库，延迟 {abs(days_until)} 天）"
        else:
            urgency = "IMMINENT" if days_until <= 10 else "UPCOMING"
            event_type = f"预计下期 {form} / 财报窗口（±3~5 交易日）"
        events.append(
            {
                "ticker": bundle["ticker"],
                "event_type": event_type,
                "estimated_date": est_date.isoformat(),
                "days_until": days_until,
                "urgency": urgency,
                "basis": f"按去年同期 {form} 披露日 ({fdate_s}) +365 天节奏推算（非官方公告日，跨年存在 ±3~5 交易日漂移）",
            }
        )
    events.sort(key=lambda e: e["days_until"])
    return events


def _summarize_insider_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """区分自主交易（is_10b5_1 == 0）与预设自动计划交易（is_10b5_1 == 1）。"""
    auto_buys = 0
    auto_buy_val = 0.0
    auto_sells = 0
    auto_sell_val = 0.0
    planned_sells = 0
    planned_sell_val = 0.0
    other_tx = 0

    for t in trades:
        ttype = str(t.get("transaction_type") or "")
        val = float(t["total_value"]) if t.get("total_value") is not None else 0.0
        is_plan = t.get("is_10b5_1")

        if ttype.startswith("P"):
            auto_buys += 1
            auto_buy_val += val
        elif ttype.startswith("S"):
            if is_plan == 1:
                planned_sells += 1
                planned_sell_val += val
            else:
                auto_sells += 1
                auto_sell_val += val
        else:
            other_tx += 1

    return {
        "total_records": len(trades),
        "autonomous_buys_count": auto_buys,
        "autonomous_buys_usd": round(auto_buy_val, 2),
        "autonomous_sells_count": auto_sells,
        "autonomous_sells_usd": round(auto_sell_val, 2),
        "planned_10b5_1_sells_count": planned_sells,
        "planned_10b5_1_sells_usd": round(planned_sell_val, 2),
        "other_non_market_count": other_tx,
    }


def evaluate_hard_exclusions(
    bundle: dict[str, Any], hard_exclusions: dict[str, Any]
) -> dict[str, Any]:
    """确定性执行《研究委托单》硬性排雷条件；绝不静默剔除，而是明确标注原因。"""
    flags: list[str] = []
    snap = bundle.get("valuation_snapshot") or {}
    ann = (bundle.get("annuals") or [{}])[0]
    pa = bundle.get("period_alignment") or {}

    min_mcap = hard_exclusions.get("min_market_cap_usd")
    if min_mcap is not None:
        mcap = snap.get("market_cap")
        if mcap is None:
            flags.append("市值缺失（无法校验 min_market_cap_usd）")
        elif mcap < min_mcap:
            flags.append(f"市值 ${mcap/1e9:.2f}B < 门槛 ${min_mcap/1e9:.2f}B")

    max_nd_ebitda = hard_exclusions.get("max_net_debt_to_ebitda")
    if max_nd_ebitda is not None:
        nd_e = (
            pa.get("ttm_net_debt_to_ebitda")
            if pa.get("ttm_net_debt_to_ebitda") is not None
            else ann.get("net_debt_to_ebitda")
        )
        if nd_e is None:
            flags.append("Net Debt/EBITDA 缺失（无法校验 max_net_debt_to_ebitda）")
        elif nd_e > max_nd_ebitda:
            flags.append(f"Net Debt/EBITDA {nd_e:.2f}x > 上限 {max_nd_ebitda:.2f}x")

    max_sbc = hard_exclusions.get("max_sbc_to_revenue")
    if max_sbc is not None:
        sbc_r: float | None = None
        if (
            pa.get("ttm_uses_newer_quarters")
            and pa.get("ttm_sbc") is not None
            and (pa.get("ttm_revenue") or 0) > 0
        ):
            sbc_r = float(pa["ttm_sbc"]) / float(pa["ttm_revenue"])
        elif ann.get("sbc_to_revenue") is not None:
            sbc_r = float(ann["sbc_to_revenue"])
        if sbc_r is None:
            flags.append("SBC/营收 缺失（无法校验 max_sbc_to_revenue）")
        elif sbc_r > max_sbc:
            flags.append(f"SBC/营收 {sbc_r*100:.2f}% > 上限 {max_sbc*100:.2f}%")

    if hard_exclusions.get("require_positive_fcf_ex_sbc"):
        fcf_ex = pa.get("ttm_fcf_ex_sbc") if pa.get("ttm_fcf_ex_sbc") is not None else ann.get("fcf_ex_sbc")
        if fcf_ex is None:
            flags.append("扣 SBC 自由现金流缺失")
        elif fcf_ex <= 0:
            flags.append(f"TTM 扣 SBC FCF 为负 (${fcf_ex/1e6:.1f}M)")

    return {
        "passed": len(flags) == 0,
        "status": "PASS" if len(flags) == 0 else "FLAGGED",
        "flags": flags,
    }


def build_confidence_audit(
    bundle: dict[str, Any],
    *,
    as_of_date: date | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """生成透明、客观的信源覆盖度与时效体检报告（ADR-009/010）。"""
    today = as_of_date or (clock.today() if clock is not None else date.today())
    manifest = bundle.get("manifest") or {}
    ok_arts = [a for a in manifest.get("artifacts", []) if a.get("status") == "ok"]
    doc_types = [a.get("doc_type") for a in ok_arts]

    snap = bundle.get("valuation_snapshot") or {}
    ann = (bundle.get("annuals") or [{}])[0]
    comp = bundle.get("company") or {}
    kb = bundle.get("knowledge")
    hist_years = snap.get("history_years_used")
    has_transcript = "manual_transcript" in doc_types
    has_10k = "sec_10k" in doc_types
    has_def14a = "sec_def14a" in doc_types
    ex99_count = sum(1 for a in ok_arts if "_ex99_1" in str(a.get("relative_path") or ""))

    today_iso = today.isoformat()
    filing_dates = [
        a["filing_date"]
        for a in ok_arts
        if a.get("source") == "sec_edgar" and a.get("filing_date") and a["filing_date"] <= today_iso
    ]
    latest_filing_date = max(filing_dates) if filing_dates else None
    latest_snapshot_date = snap.get("snapshot_date")

    def _age_days(d_str: str | None) -> int | None:
        if not d_str:
            return None
        try:
            return (today - date.fromisoformat(d_str)).days
        except ValueError:
            return None

    gaps: list[str] = []
    if not has_10k:
        gaps.append("缺少 SEC 10-K 年报文本")
    if not has_def14a:
        gaps.append("缺少 DEF 14A 高管激励披露")
    if not has_transcript:
        gaps.append("缺少电话会 Q&A 原文（前瞻与会计口头细节覆盖度中）")
    if hist_years is None:
        gaps.append("缺少历史估值分位数据")
    elif hist_years < 6:
        gaps.append(f"历史估值分位样本仅 {int(hist_years)} 年（建议 >= 8 年）")
    if kb is None:
        gaps.append("尚未运行 Stage 4 qualitative_curator 抽取定性档案")

    # 高杠杆或转型扩产公司显式标注外部信用债/CDS信号边界
    pa = bundle.get("period_alignment") or {}
    nd_ebitda = (
        pa.get("ttm_net_debt_to_ebitda")
        if pa.get("ttm_net_debt_to_ebitda") is not None
        else ann.get("net_debt_to_ebitda")
    )
    if comp.get("archetype") == "transition_capex" or (nd_ebitda is not None and nd_ebitda >= 2.0):
        gaps.append("外部债市/5Y CDS 利差未自动接入（高杠杆标的建议人工补充至 Owner Notes）")

    # 期后证券发行 / 招股书稀释滞后检查（如 424B2/424B5/S-3 或 8-K Item 3.02 晚于最新资产负债表截止日）
    qtrs = bundle.get("quarterlies") or []
    latest_bs_end = (
        (qtrs[0].get("period_end_date") if qtrs else None)
        or ann.get("period_end_date")
    )
    post_period_capital_events: list[dict[str, Any]] = []
    subs = bundle.get("submissions")
    if latest_bs_end and isinstance(subs, dict):
        recent = (subs.get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        fdates = recent.get("filingDate") or []
        items_list = recent.get("items") or []
        pdocs = recent.get("primaryDocument") or []
        seen_cap: set[tuple[str, str]] = set()
        for i in range(min(len(forms), len(fdates))):
            fm = str(forms[i] or "").strip()
            fd = str(fdates[i] or "").strip()
            it = str(items_list[i] or "") if i < len(items_list) else ""
            if not fd or fd <= latest_bs_end or fd > today_iso:
                continue
            is_cap_event = fm in (
                "424B2", "424B3", "424B5", "S-3", "S-3ASR", "F-3", "F-3ASR", "F-10"
            ) or (
                fm == "8-K" and ("3.02" in it or "2.03" in it)
            )
            if is_cap_event and (fd, fm) not in seen_cap:
                seen_cap.add((fd, fm))
                post_period_capital_events.append(
                    {
                        "filing_date": fd,
                        "form": fm,
                        "items": it or None,
                        "primary_document": pdocs[i] if i < len(pdocs) else None,
                    }
                )
        if post_period_capital_events:
            tags = ", ".join(
                f"{e['filing_date']} {e['form']}" for e in post_period_capital_events[:4]
            )
            gaps.append(
                f"季后（晚于 {latest_bs_end}）存在资本运作/招股书披露 ({tags})：当前市值与债务取自上期 XBRL 资产负债表，可能存在股本稀释或发债滞后，建议用 search_raw_filings 核查最新 8-K"
            )

    verified_cits = (
        int((kb.get("curation_meta") or {}).get("verified_citations_count") or 0)
        if kb
        else 0
    )

    if kb is None or not has_10k or hist_years is None:
        coverage_level = "LOW"
    elif has_transcript and hist_years >= 7 and verified_cits >= 8:
        coverage_level = "HIGH"
    else:
        coverage_level = "MEDIUM"

    return {
        "ticker": bundle["ticker"],
        "overall_coverage": coverage_level,
        "history_years_used": hist_years,
        "has_10k": has_10k,
        "has_def14a": has_def14a,
        "ex99_1_count": ex99_count,
        "has_manual_transcripts": has_transcript,
        "verified_citations_count": verified_cits,
        "latest_sec_filing_date": latest_filing_date,
        "latest_sec_filing_age_days": _age_days(latest_filing_date),
        "latest_snapshot_date": latest_snapshot_date,
        "latest_snapshot_age_days": _age_days(latest_snapshot_date),
        "insider_summary": _summarize_insider_trades(bundle.get("insider_trades") or []),
        "upcoming_catalysts": estimate_upcoming_catalysts(bundle, as_of_date=today),
        "post_period_capital_events": post_period_capital_events,
        "gaps": gaps,
    }


def build_anchor_catalog(bundle: dict[str, Any]) -> dict[str, dict[str, str]]:
    """
    为单家公司的所有真实数据点生成确定性 Anchor ID 目录与权威等级 (Grade A/B/C)。
    """
    ticker = bundle["ticker"]
    catalog: dict[str, dict[str, str]] = {}

    def add(anchor_id: str, grade: str, label: str) -> None:
        catalog[anchor_id] = {
            "anchor_id": anchor_id,
            "ticker": ticker,
            "grade": grade,
            "label": label,
        }

    ann = (bundle.get("annuals") or [None])[0]
    pa = bundle.get("period_alignment") or {}
    if ann is not None:
        fy = ann["fiscal_year"]
        metric_labels = {
            "revenue": f"FY{fy} 营收 (${(ann['revenue'] or 0)/1e6:.0f}M)" if ann.get("revenue") is not None else None,
            "gross_margin": f"FY{fy} 毛利率 ({ann['gross_margin']*100:.2f}%)" if ann.get("gross_margin") is not None else None,
            "operating_margin": f"FY{fy} 营业利润率 ({ann['operating_margin']*100:.2f}%)" if ann.get("operating_margin") is not None else None,
            "roic": f"FY{fy} ROIC ({ann['roic']*100:.2f}%)" if ann.get("roic") is not None else None,
            "fcf_standard": f"FY{fy} 标准 FCF (${ann['fcf_standard']/1e6:.0f}M)" if ann.get("fcf_standard") is not None else None,
            "fcf_ex_sbc": f"FY{fy} 扣 SBC 真实 FCF (${ann['fcf_ex_sbc']/1e6:.0f}M)" if ann.get("fcf_ex_sbc") is not None else None,
            "capex_to_dep": f"FY{fy} CapEx/折旧 ({ann['capex_to_dep']:.2f}x)" if ann.get("capex_to_dep") is not None else None,
            "net_debt_to_ebitda": f"FY{fy} Net Debt/EBITDA ({ann['net_debt_to_ebitda']:.2f}x)" if ann.get("net_debt_to_ebitda") is not None else None,
            "interest_coverage": f"FY{fy} 利息覆盖 ({ann['interest_coverage']:.2f}x)" if ann.get("interest_coverage") is not None else None,
        }
        for key, lbl in metric_labels.items():
            if lbl is not None:
                add(f"{ticker}:metric:FY{fy}:{key}", "A", lbl)

    # TTM 与最新单季确定性锚点（消除 TTM/FY 混用）
    if pa.get("ttm_fcf_ex_sbc") is not None:
        add(
            f"{ticker}:metric:TTM:fcf_ex_sbc",
            "A",
            f"{pa['ttm_basis_label']} 扣 SBC FCF (${pa['ttm_fcf_ex_sbc']/1e6:.0f}M)",
        )
    if pa.get("ttm_ebitda") is not None:
        add(
            f"{ticker}:metric:TTM:ebitda",
            "A",
            f"{pa['ttm_basis_label']} EBITDA (${pa['ttm_ebitda']/1e6:.0f}M)",
        )
    if pa.get("ttm_roic") is not None:
        add(
            f"{ticker}:metric:TTM:roic",
            "A",
            f"{pa['ttm_basis_label']} ROIC ({pa['ttm_roic']*100:.2f}%)",
        )
    if pa.get("ttm_net_debt_to_ebitda") is not None:
        add(
            f"{ticker}:metric:TTM:net_debt_to_ebitda",
            "A",
            f"{pa['ttm_basis_label']} Net Debt/EBITDA ({pa['ttm_net_debt_to_ebitda']:.2f}x)",
        )
    if pa.get("ttm_interest_coverage") is not None:
        add(
            f"{ticker}:metric:TTM:interest_coverage",
            "A",
            f"{pa['ttm_basis_label']} 利息覆盖 ({pa['ttm_interest_coverage']:.2f}x)",
        )
    if pa.get("latest_q_capex") is not None:
        add(
            f"{ticker}:metric:latest_q:capex",
            "A",
            f"最新单季 {pa['latest_q_label']} CapEx (${pa['latest_q_capex']/1e6:.0f}M)",
        )
    if pa.get("latest_q_dio") is not None:
        add(
            f"{ticker}:metric:latest_q:dio",
            "A",
            f"最新单季 {pa['latest_q_label']} 存货周转天数 DIO ({pa['latest_q_dio']:.1f}天)",
        )

    rpo = bundle.get("latest_rpo")
    if rpo and rpo.get("rpo_backlog") is not None:
        add(
            f"{ticker}:metric:latest:rpo_backlog",
            "A",
            f"最新 RPO 积压订单 (${rpo['rpo_backlog']/1e6:.0f}M, 截止 {rpo['period_end_date']})",
        )

    snap = bundle.get("valuation_snapshot")
    if snap:
        hist_yrs = snap.get("history_years_used") or 0
        pct_grade = "A" if hist_yrs >= 6 else "C"
        if snap.get("pb") is not None:
            pct_s = f"{snap['pb_hist_percentile']*100:.0f}%分位" if snap.get("pb_hist_percentile") is not None else "无分位"
            add(f"{ticker}:valuation:pb", pct_grade, f"P/B {snap['pb']:.2f}x ({pct_s}, {int(hist_yrs)}年样本)")
        if snap.get("ev_sales") is not None:
            pct_s = f"{snap['ev_sales_hist_percentile']*100:.0f}%分位" if snap.get("ev_sales_hist_percentile") is not None else "无分位"
            add(f"{ticker}:valuation:ev_sales", pct_grade, f"EV/Sales {snap['ev_sales']:.2f}x ({pct_s})")
        if snap.get("ev_ebitda") is not None:
            pct_s = f"{snap['ev_ebitda_hist_percentile']*100:.0f}%分位" if snap.get("ev_ebitda_hist_percentile") is not None else "无分位"
            add(f"{ticker}:valuation:ev_ebitda", pct_grade, f"EV/EBITDA {snap['ev_ebitda']:.2f}x ({pct_s})")
        if snap.get("fcf_yield_ex_sbc") is not None:
            add(f"{ticker}:valuation:fcf_yield_ex_sbc", "A", f"TTM 扣 SBC FCF Yield {snap['fcf_yield_ex_sbc']*100:.2f}%")
        if snap.get("net_buyback_yield") is not None:
            add(f"{ticker}:valuation:net_buyback_yield", "A", f"净回购率 {snap['net_buyback_yield']*100:.2f}%")

    insider_sum = _summarize_insider_trades(bundle.get("insider_trades") or [])
    if insider_sum["total_records"] > 0:
        add(
            f"{ticker}:insider:form4_summary",
            "A",
            (
                f"Form 4 汇总: 自主买入 {insider_sum['autonomous_buys_count']} 笔 / "
                f"自主卖出 {insider_sum['autonomous_sells_count']} 笔 / "
                f"10b5-1 计划卖出 {insider_sum['planned_10b5_1_sells_count']} 笔"
            ),
        )

    kb = bundle.get("knowledge")
    if kb:
        add(f"{ticker}:profile:moat", "B", "商业模式与护城河卡片 (10-K/DEF 14A)")
        for tl in kb.get("cycle_timeline") or []:
            fp = str(tl.get("fiscal_period") or "").strip()
            if fp:
                cits = tl.get("citations") or []
                is_manual = any("manual/" in str(c.get("source_doc") or "") for c in cits)
                add(
                    f"{ticker}:timeline:{fp}",
                    "C" if is_manual else "B",
                    f"{fp} 周期口径: {str(tl.get('delta_vs_prior_quarter') or '')[:60]}",
                )
        for idx, pr in enumerate(kb.get("promise_tracker") or [], start=1):
            st = str(pr.get("status") or "pending")
            grade = "C" if st == "pending" else "B"
            add(
                f"{ticker}:promise:{idx}",
                grade,
                f"承诺[{st.upper()}]: {str(pr.get('commitment') or '')[:60]}",
            )
        for idx, kc in enumerate((kb.get("red_team") or {}).get("kill_criteria") or [], start=1):
            add(
                f"{ticker}:kill:{idx}",
                "B",
                f"证伪红线: {kc.get('metric_or_event')} ({kc.get('threshold')})",
            )

    if bundle.get("owner_note"):
        add(f"{ticker}:owner_note", "C", f"Owner Notes ({ticker}.md)")

    return catalog
