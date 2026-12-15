"""确定性财务比率、TTM 汇总与 10 年历史周期估值分位计算器（零 IO，零 AI）。"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any


def _safe_div(num: float | None, den: float | None, *, require_pos_den: bool = True) -> float | None:
    if num is None or den is None:
        return None
    if require_pos_den and den <= 0:
        return None
    if den == 0:
        return None
    return num / den


def _round_opt(val: float | None, digits: int = 6) -> float | None:
    return round(val, digits) if val is not None else None


def _compute_roic(
    operating_income: float | None,
    tax_expense: float | None,
    pretax_income: float | None,
    total_debt: float | None,
    equity: float | None,
    cash: float | None,
    *,
    revenue: float | None = None,
    annualize_factor: float = 1.0,
) -> float | None:
    """
    ROIC = NOPAT / Invested Capital
    - Invested Capital = Total Debt + Shareholders' Equity - Cash & ST Investments
    - Effective Tax Rate 从当期 tax/pretax 计算并钳位在 [0%, 40%]；若无法算出则按美国法定 21% 税率估算。
    - 缺失 total_debt/cash 或投入资本 <= 0 或极微投入资本奇异点时返回 None（绝不静默填 0）。
    """
    if operating_income is None or equity is None or total_debt is None or cash is None:
        return None
    invested_capital = total_debt + equity - cash
    if invested_capital <= 0:
        return None
    # 防止净现金几乎抵消净资产时的微末分母奇异点（如 CHKP FY2024 IC=0.2% 营收得出 13,609% ROIC）
    if equity > 0 and invested_capital < 0.05 * equity and (
        revenue is None or (revenue > 0 and invested_capital < 0.02 * revenue)
    ):
        return None

    if tax_expense is not None and pretax_income is not None and pretax_income > 0:
        raw_rate = tax_expense / pretax_income
        tax_rate = min(max(raw_rate, 0.0), 0.40)
    else:
        tax_rate = 0.21

    nopat = (operating_income * annualize_factor) * (1.0 - tax_rate)
    return nopat / invested_capital


def enrich_financial_period(row: dict[str, Any]) -> dict[str, Any]:
    """为单条年度或季度记录补全全部确定性衍生指标（绝不修改缺失值规则）。"""
    out = dict(row)
    is_quarterly = out["period_type"] == "quarterly"
    days_in_period = 91.25 if is_quarterly else 365.0
    ann_factor = 4.0 if is_quarterly else 1.0

    rev = out.get("revenue")
    gp = out.get("gross_profit")
    cor = out.get("cost_of_revenue")
    oi = out.get("operating_income")
    da = out.get("depreciation_amortization")
    ocf = out.get("ocf")
    capex = out.get("capex")
    sbc = out.get("sbc")
    cash = out.get("cash_and_st_inv")
    debt = out.get("total_debt")
    eq = out.get("shareholders_equity")
    inv = out.get("inventory")
    ar = out.get("accounts_receivable")
    ie = out.get("interest_expense")

    ebitda = (oi + da) if (oi is not None and da is not None) else None
    fcf_standard = (ocf - capex) if (ocf is not None and capex is not None) else None
    fcf_ex_sbc = (
        (ocf - capex - sbc)
        if (ocf is not None and capex is not None and sbc is not None)
        else None
    )
    net_debt = (debt - cash) if (debt is not None and cash is not None) else None

    out["ebitda"] = ebitda
    out["fcf_standard"] = fcf_standard
    out["fcf_ex_sbc"] = fcf_ex_sbc
    out["net_debt"] = net_debt

    out["gross_margin"] = _round_opt(_safe_div(gp, rev))
    out["operating_margin"] = _round_opt(_safe_div(oi, rev))
    out["sbc_to_revenue"] = _round_opt(_safe_div(sbc, rev))
    out["capex_to_dep"] = _round_opt(_safe_div(capex, da))
    out["ocf_to_capex"] = _round_opt(_safe_div(ocf, capex))

    # 利息覆盖倍数：分母取绝对值以兼容部分公司将利息费用记为负数的口径
    abs_ie = abs(ie) if ie is not None else None
    out["interest_coverage"] = _round_opt(_safe_div(oi, abs_ie))

    # 存货周转天数 DIO 与应收周转天数 DSO
    if inv is not None and cor is not None and cor > 0:
        out["dio"] = _round_opt((inv / cor) * days_in_period, 2)
    else:
        out["dio"] = None

    if ar is not None and rev is not None and rev > 0:
        out["dso"] = _round_opt((ar / rev) * days_in_period, 2)
    else:
        out["dso"] = None

    out["roic"] = _round_opt(
        _compute_roic(
            oi,
            out.get("tax_expense"),
            out.get("pretax_income"),
            debt,
            eq,
            cash,
            revenue=rev,
            annualize_factor=ann_factor,
        )
    )

    # 季度 Net Debt / EBITDA 使用当季年化 EBITDA；年度使用全年 EBITDA
    ebitda_ann = (ebitda * ann_factor) if ebitda is not None else None
    out["net_debt_to_ebitda"] = _round_opt(_safe_div(net_debt, ebitda_ann))

    return out


def _find_closest_price(
    bars_by_date: dict[str, float], target_date_str: str, max_days: int = 10
) -> float | None:
    if target_date_str in bars_by_date:
        return bars_by_date[target_date_str]
    target = date.fromisoformat(target_date_str)
    for offset in range(1, max_days + 1):
        for delta in (-offset, offset):
            cand = (target + timedelta(days=delta)).isoformat()
            if cand in bars_by_date:
                return bars_by_date[cand]
    return None


def _percentile_rank(current: float | None, history: list[float], *, min_samples: int = 4) -> float | None:
    """
    计算 current 在历史样本列表中的经验分位（0.0 ~ 1.0）。
    样本不足 min_samples 时返回 None，避免伪统计。
    """
    if current is None or len(history) < min_samples:
        return None
    below_or_equal = sum(1 for v in history if v <= current)
    return round(below_or_equal / len(history), 4)


def _sum_ttm(quarters: list[dict[str, Any]], field: str) -> float | None:
    vals = [q.get(field) for q in quarters]
    if any(v is None for v in vals):
        return None
    return float(sum(vals))  # type: ignore[arg-type]


def _pick_shares(row: dict[str, Any] | None) -> float | None:
    if row is None:
        return None
    return row.get("diluted_shares") or row.get("common_shares_out")


def _adjust_shares_for_splits(
    rows: list[dict[str, Any]],
    splits: list[dict[str, Any]],
) -> dict[str, float | None]:
    """
    将 SEC 历史股数对齐到与 Yahoo 拆股复权收盘价一致的当期股本口径。
    自最新期间向历史回溯：仅当区间之后存在拆股事件且乘以拆股倍数显著修复与后一期间的连续性时，
    才乘以对应拆股因子（避免对已在后续 10-K 重述过的年份二次乘除，也绝不误伤无拆股的增发/并购跳变）。
    """
    sorted_rows = sorted(rows, key=lambda r: r["period_end_date"])
    valid_splits: list[tuple[str, float]] = []
    for sp in splits:
        d = sp.get("date")
        num = sp.get("numerator")
        den = sp.get("denominator")
        if d and num and den and float(den) > 0 and float(num) > 0:
            ratio = float(num) / float(den)
            if abs(ratio - 1.0) > 1e-4:
                valid_splits.append((str(d), ratio))

    if not valid_splits or not sorted_rows:
        return {r["period_end_date"]: _pick_shares(r) for r in sorted_rows}

    adj: dict[str, float | None] = {}
    prev_adj: float | None = None
    for idx in range(len(sorted_rows) - 1, -1, -1):
        r = sorted_rows[idx]
        d = r["period_end_date"]
        fdate = str(r.get("filing_date") or "")
        sh = _pick_shares(r)
        if sh is None or sh <= 0:
            adj[d] = None
            continue

        future_splits = [(sd, ratio) for sd, ratio in valid_splits if sd > d]
        if not future_splits:
            adj[d] = sh
            prev_adj = sh
            continue

        # 最新一期若在财报披露后又发生拆股，直接补乘该期披露日之后的拆股倍数
        if prev_adj is None:
            mult = 1.0
            for sd, ratio in future_splits:
                if not fdate or sd > fdate:
                    mult *= ratio
            adj[d] = sh * mult
            prev_adj = adj[d]
            continue

        cands = [1.0]
        for _, ratio in future_splits:
            cands = cands + [c * ratio for c in cands]

        best_m = 1.0
        best_err = abs(math.log(sh / prev_adj))
        for m in set(cands):
            if abs(m - 1.0) <= 1e-4:
                continue
            # 若财报披露日已晚于全部未来拆股日且当期股数已连续（无需复权），禁止因并购增发巧合导致二次乘除
            if fdate and all(sd <= fdate for sd, _ in future_splits) and abs(math.log(sh / prev_adj)) < math.log(1.35):
                continue
            err = abs(math.log((sh * m) / prev_adj))
            if err < best_err and err < math.log(1.45):
                best_err = err
                best_m = m

        adj[d] = sh * best_m
        prev_adj = adj[d]

    return adj


def compute_valuation_snapshot(
    *,
    ticker: str,
    annual_rows: list[dict[str, Any]],
    quarterly_rows: list[dict[str, Any]],
    market_history: dict[str, Any],
    market_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """
    结合 SEC 历史财报与 Yahoo 10 年日线股价，计算最新估值快照与历史周期分位。
    """
    price = market_snapshot.get("price")
    snapshot_date = market_snapshot.get("snapshot_date") or market_history.get("last_date")

    bars_by_date: dict[str, float] = {
        b["date"]: float(b["close"])
        for b in (market_history.get("daily_bars") or [])
        if b.get("date") and b.get("close") is not None
    }

    sorted_annual = sorted(annual_rows, key=lambda r: r["period_end_date"])
    sorted_quarterly = sorted(quarterly_rows, key=lambda r: r["period_end_date"])

    latest_annual = sorted_annual[-1] if sorted_annual else None
    latest_quarter = sorted_quarterly[-1] if sorted_quarterly else None

    # 选择最新的资产负债表基准（优先最新季报，若年报更新则取年报）
    latest_bs = latest_annual
    if latest_quarter and (
        latest_bs is None or latest_quarter["period_end_date"] >= latest_bs["period_end_date"]
    ):
        latest_bs = latest_quarter

    # 计算 TTM 流量：优先取最新连续 4 个完整单季；若最新年报与最新季报同截止日、或外企仅披露半年度 Q2 导致季度不连续，回退到最新年报
    last_4q = sorted_quarterly[-4:] if len(sorted_quarterly) >= 4 else []

    def _are_consecutive_quarters(quarters: list[dict[str, Any]]) -> bool:
        if len(quarters) != 4:
            return False
        try:
            dates = [date.fromisoformat(q["period_end_date"]) for q in quarters]
        except (TypeError, ValueError):
            return False
        if not (240 <= (dates[-1] - dates[0]).days <= 305):
            return False
        return all(65 <= (dates[i + 1] - dates[i]).days <= 120 for i in range(3))

    use_quarterly_ttm = (
        latest_annual is not None
        and bool(last_4q)
        and sorted_quarterly[-1]["period_end_date"] > latest_annual["period_end_date"]
        and _are_consecutive_quarters(last_4q)
    )

    def ttm_val(field: str) -> float | None:
        if use_quarterly_ttm:
            return _sum_ttm(last_4q, field)
        return latest_annual.get(field) if latest_annual else None

    rev_ttm = ttm_val("revenue")
    ebit_ttm = ttm_val("operating_income")
    ebitda_ttm = ttm_val("ebitda")
    ni_ttm = ttm_val("net_income")
    fcf_std_ttm = ttm_val("fcf_standard")
    fcf_ex_sbc_ttm = ttm_val("fcf_ex_sbc")

    splits = market_history.get("splits") or []
    adj_annual_shares = _adjust_shares_for_splits(sorted_annual, splits)
    adj_quarterly_shares = _adjust_shares_for_splits(sorted_quarterly, splits)

    # 股数优先取最新可用稀释股数（并对齐披露期后的拆股事件），其次普通股流通股数
    if latest_bs is latest_quarter and latest_quarter is not None:
        shares_latest = adj_quarterly_shares.get(latest_quarter["period_end_date"])
    elif latest_bs is not None:
        shares_latest = adj_annual_shares.get(latest_bs["period_end_date"])
    else:
        shares_latest = None
    if shares_latest is None and latest_annual is not None:
        shares_latest = adj_annual_shares.get(latest_annual["period_end_date"])
    if shares_latest is None:
        shares_latest = _pick_shares(latest_bs) or _pick_shares(latest_annual)

    market_cap = (
        price * shares_latest
        if (price is not None and price > 0 and shares_latest is not None and shares_latest > 0)
        else None
    )
    net_debt_latest = latest_bs.get("net_debt") if latest_bs else None
    enterprise_value = (
        market_cap + net_debt_latest
        if (market_cap is not None and net_debt_latest is not None)
        else None
    )
    equity_latest = latest_bs.get("shareholders_equity") if latest_bs else None

    pe_ttm = _round_opt(_safe_div(market_cap, ni_ttm), 4)
    pb = _round_opt(_safe_div(market_cap, equity_latest), 4)
    ev_sales = _round_opt(_safe_div(enterprise_value, rev_ttm), 4)
    ev_ebitda = _round_opt(_safe_div(enterprise_value, ebitda_ttm), 4)
    ev_ebit = _round_opt(_safe_div(enterprise_value, ebit_ttm), 4)
    fcf_yield_std = _round_opt(_safe_div(fcf_std_ttm, market_cap), 6)
    fcf_yield_ex_sbc = _round_opt(_safe_div(fcf_ex_sbc_ttm, market_cap), 6)

    # 过去 12 个月净股本缩减率（正值=净回购缩股，负值=净增发/SBC 稀释）
    # 优先对比最新单季与去年同期单季（真 TTM YoY，且季报不落后于最新年报），无季报时回退最近两份年报
    net_buyback_yield: float | None = None
    if sorted_quarterly and (
        latest_annual is None
        or sorted_quarterly[-1]["period_end_date"] >= latest_annual["period_end_date"]
    ):
        q_curr = sorted_quarterly[-1]
        s_curr_q = adj_quarterly_shares.get(q_curr["period_end_date"])
        if s_curr_q is not None and s_curr_q > 0:
            curr_d = date.fromisoformat(q_curr["period_end_date"])
            q_prev = next(
                (
                    q
                    for q in reversed(sorted_quarterly[:-1])
                    if q.get("fiscal_period") == q_curr.get("fiscal_period")
                    and q.get("fiscal_year") == (q_curr.get("fiscal_year") or 0) - 1
                    and 330 <= (curr_d - date.fromisoformat(q["period_end_date"])).days <= 400
                    and adj_quarterly_shares.get(q["period_end_date"])
                ),
                None,
            )
            if q_prev is None:
                best_gap = 999
                for q in sorted_quarterly[:-1]:
                    if not adj_quarterly_shares.get(q["period_end_date"]):
                        continue
                    gap = (curr_d - date.fromisoformat(q["period_end_date"])).days
                    if 330 <= gap <= 400 and abs(gap - 365) < best_gap:
                        best_gap = abs(gap - 365)
                        q_prev = q
            if q_prev is not None:
                s_prev_q = adj_quarterly_shares.get(q_prev["period_end_date"])
                if s_prev_q is not None and s_prev_q > 0:
                    net_buyback_yield = round((s_prev_q - s_curr_q) / s_prev_q, 6)

    if net_buyback_yield is None and len(sorted_annual) >= 2:
        s_curr = adj_annual_shares.get(sorted_annual[-1]["period_end_date"])
        s_prev = adj_annual_shares.get(sorted_annual[-2]["period_end_date"])
        if s_curr is not None and s_prev is not None and s_prev > 0:
            net_buyback_yield = round((s_prev - s_curr) / s_prev, 6)

    # 过去 365 天真实现金股息率
    dividend_yield: float | None = None
    if price is not None and price > 0 and snapshot_date:
        snap_date_only = str(snapshot_date)[:10]
        snap_d = date.fromisoformat(snap_date_only)
        cutoff = (snap_d - timedelta(days=365)).isoformat()
        div_ttm = sum(
            float(d["amount"])
            for d in (market_history.get("dividends") or [])
            if d.get("date") and d.get("amount") is not None and cutoff < d["date"] <= snap_date_only
        )
        dividend_yield = round(div_ttm / price, 6)

    # 计算 10 年历史周期估值分位（在每个历史年报截止日取对应复权股价 × 对齐股本算当年倍数）
    hist_pb: list[float] = []
    hist_ev_sales: list[float] = []
    hist_ev_ebitda: list[float] = []
    hist_fcf_yield_ex_sbc: list[float] = []
    matched_years: list[int] = []

    for ann in sorted_annual:
        p_hist = _find_closest_price(bars_by_date, ann["period_end_date"])
        sh_hist = adj_annual_shares.get(ann["period_end_date"])
        if p_hist is None or p_hist <= 0 or sh_hist is None or sh_hist <= 0:
            continue
        mcap_h = p_hist * sh_hist
        nd_h = ann.get("net_debt")
        ev_h = (mcap_h + nd_h) if nd_h is not None else None
        matched_years.append(ann["fiscal_year"])

        v_pb = _safe_div(mcap_h, ann.get("shareholders_equity"))
        if v_pb is not None:
            hist_pb.append(v_pb)
        v_evs = _safe_div(ev_h, ann.get("revenue"))
        if v_evs is not None:
            hist_ev_sales.append(v_evs)
        v_eve = _safe_div(ev_h, ann.get("ebitda"))
        if v_eve is not None:
            hist_ev_ebitda.append(v_eve)
        v_fcfy = _safe_div(ann.get("fcf_ex_sbc"), mcap_h)
        if v_fcfy is not None:
            hist_fcf_yield_ex_sbc.append(v_fcfy)

    history_years_used = float(len(matched_years)) if matched_years else None

    return {
        "ticker": ticker,
        "snapshot_date": snapshot_date,
        "price": price,
        "market_cap": _round_opt(market_cap, 2),
        "enterprise_value": _round_opt(enterprise_value, 2),
        "pe_ttm": pe_ttm,
        "pb": pb,
        "ev_sales": ev_sales,
        "ev_ebitda": ev_ebitda,
        "ev_ebit": ev_ebit,
        "fcf_yield_standard": fcf_yield_std,
        "fcf_yield_ex_sbc": fcf_yield_ex_sbc,
        "net_buyback_yield": net_buyback_yield,
        "dividend_yield": dividend_yield,
        "pb_hist_percentile": _percentile_rank(pb, hist_pb),
        "ev_sales_hist_percentile": _percentile_rank(ev_sales, hist_ev_sales),
        "ev_ebitda_hist_percentile": _percentile_rank(ev_ebitda, hist_ev_ebitda),
        "fcf_yield_ex_sbc_hist_percentile": _percentile_rank(
            fcf_yield_ex_sbc, hist_fcf_yield_ex_sbc
        ),
        "history_years_used": history_years_used,
        "source": "sec_edgar+yahoo_finance",
    }
