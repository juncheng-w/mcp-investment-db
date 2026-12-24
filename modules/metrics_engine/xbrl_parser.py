"""SEC EDGAR XBRL companyfacts.json 与多类别股本 10-K 回退解析器（纯确定性，零 AI）。"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from typing import Any

logger = logging.getLogger("metrics_engine")

_VALID_FORMS = frozenset({"10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "20-F/A", "40-F", "40-F/A", "6-K"})
_ANNUAL_FORMS = frozenset({"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"})
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 流量科目（利润表与现金流量表）优先级候选标签
FLOW_TAGS: dict[str, tuple[str, ...]] = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "SalesRevenueGoodsNet",
        "SalesRevenueServicesNet",
        "RevenueFromContractsWithCustomers",
        "Revenue",
    ),
    "gross_profit": ("GrossProfit",),
    "cost_of_revenue": (
        "CostOfGoodsAndServicesSold",
        "CostOfRevenue",
        "CostOfGoodsSold",
        "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
        "CostOfSales",
    ),
    "operating_income": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities"),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "eps_diluted": ("EarningsPerShareDiluted", "DilutedEarningsLossPerShare"),
    "interest_expense": (
        "InterestExpense",
        "InterestExpenseDebt",
        "InterestExpenseNonoperating",
        "InterestAndDebtExpense",
        "FinanceCosts",
    ),
    "tax_expense": ("IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"),
    "pretax_income": (
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        "ProfitLossBeforeTax",
    ),
    "ocf": (
        "NetCashProvidedByUsedInOperatingActivities",
        "CashFlowsFromUsedInOperatingActivities",
    ),
    "capex": (
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
    ),
    "sbc": (
        "ShareBasedCompensation",
        "AllocatedShareBasedCompensationExpense",
        "ExpenseFromSharebasedPaymentTransactionsWithEmployees",
        "AdjustmentsForSharebasedPayments",
    ),
    "da_combined": (
        "DepreciationDepletionAndAmortization",
        "DepreciationAndAmortization",
        "DepreciationAmortizationAndAccretionNet",
        "AdjustmentsForDepreciationAndAmortisationExpense",
        "DepreciationAndAmortisationExpense",
    ),
    "depreciation_only": ("Depreciation", "DepreciationPropertyPlantAndEquipment"),
    "amortization_only": ("AmortizationOfIntangibleAssets",),
    "diluted_shares": (
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "AdjustedWeightedAverageShares",
    ),
    "sga": ("SellingGeneralAndAdministrativeExpense",),
    "rd": ("ResearchAndDevelopmentExpense",),
    "other_nonoperating": ("OtherNonoperatingIncomeExpense", "OtherNonoperatingIncome"),
}

# 时点科目（资产负债表与积压订单）优先级候选标签
INSTANT_TAGS: dict[str, tuple[str, ...]] = {
    "cash_combined": ("CashCashEquivalentsAndShortTermInvestments",),
    "cash_only": ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"),
    "cash_raw": ("Cash",),
    "cash_equiv_only": ("CashEquivalentsAtCarryingValue",),
    "st_inv": (
        "ShortTermInvestments",
        "MarketableSecuritiesCurrent",
        "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
    ),
    "debt_combined": (
        "DebtLongtermAndShorttermCombinedAmount",
        "DebtAndCapitalLeaseObligations",
        "Borrowings",
    ),
    "lt_debt": (
        "LongTermDebtNoncurrent",
        "LongTermNotesPayable",
        "LongTermNotesAndLoans",
        "LongTermDebtAndCapitalLeaseObligations",
        "ConvertibleLongTermNotesPayable",
        "ConvertibleDebtNoncurrent",
        "NoncurrentPortionOfNoncurrentBorrowings",
        "LongtermBorrowings",
    ),
    # 混合/总债务口径标签（如 LongTermDebt / ConvertibleDebt 通常已含当期部分，不可直接与 st_debt 相加防双倍计算）
    "debt_total_fallback": (
        "LongTermDebt",
        "ConvertibleDebt",
        "ConvertibleNotesPayable",
    ),
    "st_debt": (
        "LongTermDebtCurrent",
        "DebtCurrent",
        "NotesPayableCurrent",
        "ShortTermBorrowings",
        "CommercialPaper",
        "ConvertibleDebtCurrent",
        "ConvertibleNotesPayableCurrent",
        "ShorttermBorrowings",
        "CurrentPortionOfNoncurrentBorrowings",
    ),
    "total_assets": ("Assets",),
    "total_liabilities": ("Liabilities", "LiabilitiesCurrent"),
    "shareholders_equity": (
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "Equity",
    ),
    "goodwill": ("Goodwill",),
    "intangibles": (
        "IntangibleAssetsNetExcludingGoodwill",
        "IntangibleAssetsOtherThanGoodwill",
        "FiniteLivedIntangibleAssetsNet",
        "IndefiniteLivedIntangibleAssetsExcludingGoodwill",
    ),
    "inventory": ("InventoryNet", "InventoryFinishedGoods", "Inventories"),
    "accounts_receivable": (
        "AccountsReceivableNetCurrent",
        "ReceivablesNetCurrent",
        "TradeAndOtherCurrentReceivables",
    ),
    "accounts_payable": (
        "AccountsPayableCurrent",
        "AccountsPayableTradeCurrent",
        "TradeAndOtherCurrentPayables",
    ),
    "common_shares_out": (
        "CommonStockSharesOutstanding",
        "EntityCommonStockSharesOutstanding",
        "NumberOfSharesOutstanding",
    ),
    "rpo_backlog": ("RevenueRemainingPerformanceObligation",),
}

_UNIT_PREF: dict[str, tuple[str, ...]] = {
    "eps_diluted": ("USD/shares",),
    "diluted_shares": ("shares",),
    "common_shares_out": ("shares",),
}


def _parse_date(val: str | None) -> date | None:
    if not val or not _DATE_RE.match(val):
        return None
    try:
        return date.fromisoformat(val)
    except ValueError:
        return None


def _classify_duration(days: int) -> str | None:
    """将 SEC 流量期间长度归类为单季 / 半年累计 / 九个月累计 / 全年。"""
    if 70 <= days <= 115:
        return "q"
    if 160 <= days <= 205:
        return "ytd6"
    if 250 <= days <= 295:
        return "ytd9"
    if 330 <= days <= 385:
        return "fy"
    return None


def _get_tag_items(
    facts_root: dict[str, Any], tag: str, field_name: str
) -> list[dict[str, Any]]:
    gaap = facts_root.get("us-gaap") or {}
    ifrs = facts_root.get("ifrs-full") or {}
    dei = facts_root.get("dei") or {}
    preferred = _UNIT_PREF.get(field_name, ("USD",))
    merged: list[dict[str, Any]] = []
    for tax in (gaap, ifrs, dei):
        node = tax.get(tag)
        if not isinstance(node, dict):
            continue
        units = node.get("units") or {}
        for uk in preferred:
            items = units.get(uk)
            if isinstance(items, list) and items:
                merged.extend(items)
                break
    return merged


_NONZERO_PREFERRED_FIELDS = frozenset({"revenue", "cost_of_revenue"})
_NON_NEGATIVE_Q4_FIELDS = frozenset(
    {"revenue", "cost_of_revenue", "da_combined", "depreciation_only", "amortization_only", "capex"}
)


def _filed_gap_days(newer_filed: str, older_filed: str) -> int:
    nd = _parse_date(newer_filed)
    od = _parse_date(older_filed)
    if nd is None or od is None:
        return 0
    return (nd - od).days


def _dedupe_best_by_period(
    facts_root: dict[str, Any], field_name: str, tags: tuple[str, ...], *, is_instant: bool
) -> dict[tuple[str, str], dict[str, Any]]:
    """
    提取单个字段的所有历史记录。
    返回键：
      - is_instant=True:  ('instant', end_date) -> {'val': float, 'filed': str, 'fy': int, 'fp': str, 'tag': str}
      - is_instant=False: (bucket, end_date) where bucket in {'fy', 'q', 'ytd6', 'ytd9'}
    优先按候选标签顺序，同一标签取最新 filed 日期；不同标签若后者报送晚于前者 >30 天（重述或切换标签）
    或核心营收/成本主标签为 0 占位符而次标签非 0 时，更新为更晚/有效记录。
    """
    selected: dict[tuple[str, str], dict[str, Any]] = {}

    for priority, tag in enumerate(tags):
        items = _get_tag_items(facts_root, tag, field_name)
        for item in items:
            form = str(item.get("form") or "")
            if form not in _VALID_FORMS:
                continue
            val = item.get("val")
            if val is None:
                continue
            end_s = item.get("end")
            end_d = _parse_date(end_s)
            if end_d is None:
                continue
            filed = str(item.get("filed") or "")
            fy = item.get("fy")
            fp = str(item.get("fp") or "")

            if is_instant:
                if item.get("start"):
                    continue
                key = ("instant", end_s)
            else:
                start_s = item.get("start")
                start_d = _parse_date(start_s)
                if start_d is None:
                    continue
                bucket = _classify_duration((end_d - start_d).days)
                if bucket is None:
                    continue
                # 防止年报里出现极少数非财年口径的错配标签（同时兼容外企 20-F）
                if bucket == "fy" and form not in _ANNUAL_FORMS:
                    continue
                # 防止年报中把整年数字误标成 3 个月跨度且 fp='FY' 污染 Q4（如 ORCL FY2018-2022）
                if bucket == "q" and form in _ANNUAL_FORMS and fp.upper() == "FY":
                    continue
                key = (bucket, end_s)

            candidate = {
                "val": float(val),
                "filed": filed,
                "fy": int(fy) if isinstance(fy, int) else None,
                "fp": fp,
                "form": form,
                "start": item.get("start"),
                "end": end_s,
                "tag": tag,
                "priority": priority,
            }
            prev = selected.get(key)
            if prev is None:
                selected[key] = candidate
                continue

            if candidate["priority"] == prev["priority"]:
                if candidate["filed"] >= prev["filed"]:
                    selected[key] = candidate
                continue

            # 跨标签竞争（外层按 priority 递增遍历，因此 candidate.priority > prev.priority）
            if field_name in _NONZERO_PREFERRED_FIELDS:
                if prev["val"] == 0.0 and candidate["val"] != 0.0:
                    selected[key] = candidate
                    continue
                if prev["val"] != 0.0 and candidate["val"] == 0.0:
                    continue

            if candidate["filed"] > prev["filed"] and _filed_gap_days(candidate["filed"], prev["filed"]) > 30:
                selected[key] = candidate
    return selected


def _collect_first_filed_dates(
    facts_root: dict[str, Any], anchor_fields: tuple[str, ...]
) -> tuple[dict[str, str], dict[str, str]]:
    """收集每个财年/单季截止日最早的合法披露日（避免比较期副本覆盖原报日期导致滞后 1–2 年）。

    返回 (first_filed_fy, first_filed_q)，仅保留 form 合法且 filed >= period_end_date 的记录；
    同时复用 _dedupe_best_by_period 的年报/fp='FY' 防错标规则。
    """
    first_fy: dict[str, str] = {}
    first_q: dict[str, str] = {}

    for field_name in anchor_fields:
        tags = FLOW_TAGS.get(field_name, ())
        for tag in tags:
            items = _get_tag_items(facts_root, tag, field_name)
            for item in items:
                form = str(item.get("form") or "")
                if form not in _VALID_FORMS:
                    continue
                if item.get("val") is None:
                    continue
                end_s = item.get("end")
                start_s = item.get("start")
                end_d = _parse_date(end_s)
                start_d = _parse_date(start_s)
                if end_d is None or start_d is None:
                    continue
                filed_s = str(item.get("filed") or "").strip()[:10]
                if _parse_date(filed_s) is None or filed_s < end_s:
                    continue
                bucket = _classify_duration((end_d - start_d).days)
                if bucket == "fy":
                    if form not in _ANNUAL_FORMS:
                        continue
                    prev = first_fy.get(end_s)
                    if prev is None or filed_s < prev:
                        first_fy[end_s] = filed_s
                elif bucket == "q":
                    fp = str(item.get("fp") or "")
                    if form in _ANNUAL_FORMS and fp.upper() == "FY":
                        continue
                    prev = first_q.get(end_s)
                    if prev is None or filed_s < prev:
                        first_q[end_s] = filed_s

    return first_fy, first_q


def _lookup_instant_near(
    instant_map: dict[tuple[str, str], dict[str, Any]], end_date_str: str, max_diff_days: int = 7
) -> float | None:
    """按精确截止日查找时点科目，兼容 52/53 周财年可能存在的 ±数日微差。"""
    exact = instant_map.get(("instant", end_date_str))
    if exact is not None:
        return exact["val"]
    target = _parse_date(end_date_str)
    if target is None:
        return None
    best_val: float | None = None
    best_diff = max_diff_days + 1
    for (_, d_str), rec in instant_map.items():
        d_obj = _parse_date(d_str)
        if d_obj is None:
            continue
        diff = abs((d_obj - target).days)
        if diff < best_diff:
            best_diff = diff
            best_val = rec["val"]
    return best_val


def _starts_aligned(rec_a: dict[str, Any], rec_b: dict[str, Any], max_diff_days: int = 7) -> bool:
    sa = _parse_date(rec_a.get("start"))
    sb = _parse_date(rec_b.get("start"))
    if sa is None or sb is None:
        return True
    return abs((sa - sb).days) <= max_diff_days


def _derive_quarterly_flow(
    field_map: dict[tuple[str, str], dict[str, Any]],
    q_end_dates: list[str],
    fy_end_dates: set[str],
    *,
    field_name: str = "",
) -> dict[str, float]:
    """
    为每个季度截止日还原“单季流量”：
      1. 已有明确单季 3 个月披露 ('q', d) -> 直接采用；
      2. 现金流常见情况：只有 6M/9M YTD 与 12M FY -> 通过相邻季度差值精确还原
         Q2 = ytd6(Q2) - q(Q1); Q3 = ytd9(Q3) - ytd6(Q2); Q4 = fy(Q4) - ytd9(Q3)
      3. 利润表 Q4 常见情况：10-K 只报全年 FY -> Q4 = fy(Q4) - (Q1+Q2+Q3) 或 fy(Q4) - ytd9(Q3)
    同时校验财年起止日对齐，拒绝跨重述期的负值错减。
    """
    out: dict[str, float] = {}
    sorted_q = sorted(q_end_dates)

    # 若属于 IFRS 负值流出口径（全部 FY 均 <= 0 且存在 < 0），先按绝对值统一为正流出再做 YTD 差值
    normalize_neg_capex = False
    if field_name == "capex":
        fy_vals = [rec["val"] for (b, _), rec in field_map.items() if b == "fy"]
        if fy_vals and all(v <= 0 for v in fy_vals) and any(v < 0 for v in fy_vals):
            normalize_neg_capex = True

    def _val(rec: dict[str, Any]) -> float:
        v = float(rec["val"])
        return abs(v) if normalize_neg_capex else v

    # 先填入所有已直接披露的单季数据
    for d in sorted_q:
        rec = field_map.get(("q", d))
        if rec is not None:
            out[d] = _val(rec)

    # 构建时间索引，利用紧邻前一个财季（间隔 70–115 天）的累计值做差
    def prev_quarter_date(curr_d: str) -> str | None:
        curr_obj = _parse_date(curr_d)
        if curr_obj is None:
            return None
        candidates = []
        for cand in sorted_q:
            if cand >= curr_d:
                continue
            cand_obj = _parse_date(cand)
            if cand_obj is None:
                continue
            gap = (curr_obj - cand_obj).days
            if 70 <= gap <= 115:
                candidates.append((abs(gap - 91), cand))
        return min(candidates)[1] if candidates else None

    for d in sorted_q:
        if d in out:
            continue
        prev_d = prev_quarter_date(d)
        # 情况 A：本季是 Q2（有 ytd6），前一季是 Q1（有 q）
        if ("ytd6", d) in field_map and prev_d and prev_d in out:
            ytd6_rec = field_map[("ytd6", d)]
            q1_rec = field_map.get(("q", prev_d))
            if q1_rec is None or _starts_aligned(ytd6_rec, q1_rec):
                cand_q2 = _val(ytd6_rec) - out[prev_d]
                if not (field_name in ("revenue", "cost_of_revenue") and cand_q2 < 0):
                    out[d] = cand_q2
                continue
        # 情况 B：本季是 Q3（有 ytd9），前一季是 Q2（有 ytd6）
        if ("ytd9", d) in field_map and prev_d and ("ytd6", prev_d) in field_map:
            ytd9_rec = field_map[("ytd9", d)]
            ytd6_rec = field_map[("ytd6", prev_d)]
            if _starts_aligned(ytd9_rec, ytd6_rec):
                cand_q3 = _val(ytd9_rec) - _val(ytd6_rec)
                if not (field_name in ("revenue", "cost_of_revenue") and cand_q3 < 0):
                    out[d] = cand_q3
                continue
        # 情况 C：本季是 Q4（属于年报截止日），优先用 FY - ytd9(Q3)
        if d in fy_end_dates and ("fy", d) in field_map:
            fy_rec = field_map[("fy", d)]
            fy_val = _val(fy_rec)
            if prev_d and ("ytd9", prev_d) in field_map:
                ytd9_rec = field_map[("ytd9", prev_d)]
                if _starts_aligned(fy_rec, ytd9_rec):
                    q4_val = fy_val - _val(ytd9_rec)
                    # 防止已剥离业务的跨年重述 10-K 减去未重述 10-Q 导致 Q4 出现负营收/负成本/负折旧/负 CapEx
                    if field_name in _NON_NEGATIVE_Q4_FIELDS and q4_val < 0:
                        continue
                    out[d] = q4_val
                    continue
            # 退一步：如果 Q1, Q2, Q3 单季全齐，则 Q4 = FY - (Q1 + Q2 + Q3)
            q3 = prev_d
            q2 = prev_quarter_date(q3) if q3 else None
            q1 = prev_quarter_date(q2) if q2 else None
            if q1 and q2 and q3 and q1 in out and q2 in out and q3 in out:
                q4_val = fy_val - (out[q1] + out[q2] + out[q3])
                if field_name in _NON_NEGATIVE_Q4_FIELDS and q4_val < 0:
                    continue
                out[d] = q4_val

    return out


def _extract_multiclass_shares_from_10k(
    ticker_vault: Path, annual_rows: list[dict[str, Any]]
) -> int:
    """
    针对多类别股本（如 Visa Class A/B/C）在 SEC companyfacts 中省略股数的特殊情况：
    仅当年度记录缺少 diluted_shares 时，从本地已下载的 10-K 文本中解析
    Class A Diluted EPS 与 Diluted Weighted-average Shares Outstanding，
    并用数学恒等式 `abs((net_income / shares) - eps) / abs(eps) <= 0.05` 严格验证量级与准确性，
    验算不通过绝不采纳（保持 None）。
    """
    tenk_dir = ticker_vault / "sec" / "10-K"
    if not tenk_dir.is_dir():
        return 0

    # 按财报截止年份建立查找表（最新 10-K 优先）
    tenk_files = sorted(tenk_dir.glob("*.txt"), reverse=True)
    if not tenk_files:
        return 0

    eps_by_fy: dict[int, float] = {}
    shares_m_by_fy: dict[int, float] = {}

    num_re = re.compile(r"\d[\d,]*(?:\.\d+)?")
    report_year_re = re.compile(r"ReportDate:\s*(\d{4})-\d{2}-\d{2}")

    def _collect_row_numbers(start_idx: int, stop_markers: tuple[str, ...]) -> list[float]:
        """兼容同一行多列与竖排逐单元格换行表格（如 2017–2019 10-K）。"""
        same_line = [float(n.replace(",", "")) for n in num_re.findall(lines[start_idx])]
        if len(same_line) >= 2:
            return same_line
        collected: list[float] = []
        for off in range(1, 20):
            if start_idx + off >= len(lines):
                break
            nxt = lines[start_idx + off].strip()
            if not nxt:
                continue
            nxt_low = nxt.lower()
            if any(m in nxt_low for m in stop_markers):
                break
            # 跳过纯货币符号/脚注标记
            cleaned = re.sub(r"\(\d+\)", "", nxt)
            nums = [float(n.replace(",", "")) for n in num_re.findall(cleaned)]
            if nums:
                collected.extend(nums)
            if len(collected) >= 3:
                break
        return collected

    for path in tenk_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        m_yr = report_year_re.search(text[:800])
        if not m_yr:
            continue
        latest_fy = int(m_yr.group(1))
        lines = text.splitlines()

        # 严格限定在 10-K 主表 Consolidated Statements of Operations 区间内解析，避免 Item 6 或附注季报干扰
        in_ops = False
        ops_start_cutoff = min(int(len(lines) * 0.08), 800)
        for idx, line in enumerate(lines):
            low = line.lower().strip()
            if idx >= ops_start_cutoff and "consolidated statements of operations" in low:
                in_ops = True
                continue
            if in_ops and (
                "consolidated statements of comprehensive" in low
                or "consolidated balance sheets" in low
                or "notes to consolidated financial statements" in low
            ):
                in_ops = False
                continue
            if not in_ops:
                continue

            # 匹配利润表中的 Diluted Earnings Per Share -> Class A common stock
            if "diluted earnings per share" in low and "non-gaap" not in low:
                for offset in range(1, 8):
                    if idx + offset >= len(lines):
                        break
                    sub = lines[idx + offset]
                    if "class a common stock" in sub.lower():
                        nums = _collect_row_numbers(
                            idx + offset, ("class b common stock", "class c common stock")
                        )
                        if len(nums) >= 2:
                            for col_i, val in enumerate(nums[:3]):
                                fy = latest_fy - col_i
                                eps_by_fy.setdefault(fy, val)
                        break

            # 匹配利润表中的 Diluted Weighted-average Shares Outstanding -> Class A common stock
            if (
                "diluted weighted-average shares outstanding" in low
                or "diluted weighted average shares outstanding" in low
            ):
                for offset in range(1, 8):
                    if idx + offset >= len(lines):
                        break
                    sub = lines[idx + offset]
                    if "class a common stock" in sub.lower():
                        nums = _collect_row_numbers(
                            idx + offset, ("class b common stock", "class c common stock")
                        )
                        if len(nums) >= 2:
                            for col_i, val in enumerate(nums[:3]):
                                fy = latest_fy - col_i
                                shares_m_by_fy.setdefault(fy, val)
                        break

    filled = 0
    for row in annual_rows:
        if row["diluted_shares"] is not None:
            continue
        fy = row["fiscal_year"]
        ni = row.get("net_income")
        eps = eps_by_fy.get(fy)
        raw_shares = shares_m_by_fy.get(fy)
        if ni is None or eps is None or raw_shares is None or eps == 0 or raw_shares <= 0:
            continue

        # 自动试探百万（1e6）或千（1e3）单位，必须满足 NetIncome / Shares ≈ EPS（误差 <= 5%）
        matched_shares: float | None = None
        for scale in (1_000_000.0, 1_000.0, 1.0):
            cand_shares = raw_shares * scale
            implied_eps = ni / cand_shares
            if abs(implied_eps - eps) / abs(eps) <= 0.05:
                matched_shares = cand_shares
                break

        if matched_shares is not None:
            row["diluted_shares"] = matched_shares
            if row["eps_diluted"] is None:
                row["eps_diluted"] = eps
            row["source"] = "sec_edgar+10k_fallback"
            filled += 1

    return filled


_SEG_COGS_LABELS = (
    "cloud and software",
    "cloud services and license support",
    "cloud and license",
    "hardware",
    "services",
)
_OPEX_STOP_LABELS = (
    "sales and marketing",
    "research and development",
    "general and administrative",
)


def _extract_segmented_cost_of_revenue_from_filings(
    ticker_vault: Path,
    annual_rows: list[dict[str, Any]],
    quarterly_rows: list[dict[str, Any]],
    *,
    latest_filed_by_key: dict[tuple[str, str], str] | None = None,
) -> int:
    """
    针对软件/云企业（如 Oracle）未在 SEC standard XBRL 报出单行 CostOfRevenue / GrossProfit、
    而是在利润表 Operating expenses 下直接列示 Cloud and software / Hardware / Services 成本的情况：
    严格读取本地 10-K / 10-Q 利润表，执行三重算术核验（营收一致、分项合计==总营业费用、营收-总费用==营业利润）后，
    精确回填 cost_of_revenue 与 gross_profit（以及由 FY - Q1..Q3 推导 Q4 单季值）。
    """
    need_targets = [
        r
        for r in (annual_rows + quarterly_rows)
        if r.get("revenue") and r.get("cost_of_revenue") is None and r.get("gross_profit") is None
    ]
    if not need_targets:
        return 0

    sec_dir = ticker_vault / "sec"
    filing_paths = sorted(
        list((sec_dir / "10-K").glob("*.txt")) + list((sec_dir / "10-Q").glob("*.txt")),
        reverse=True,
    )
    if not filing_paths:
        return 0

    num_re = re.compile(r"\d[\d,]*(?:\.\d+)?")
    filing_tables: list[dict[str, Any]] = []

    for path in filing_paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        is_10k = path.parent.name == "10-K"
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            if "operating expenses:" not in line.lower():
                continue

            # 回溯最多 25 行找到 Total revenues
            rev_idx: int | None = None
            for back in range(1, 26):
                if idx - back < 0:
                    break
                if "total revenues" in lines[idx - back].lower():
                    rev_idx = idx - back
                    break
            if rev_idx is None:
                continue

            # 向下最多 140 行找到 Operating income
            oi_idx: int | None = None
            for fwd in range(1, 140):
                if idx + fwd >= len(lines):
                    break
                if re.match(r"^\s*operating\s+income\b", lines[idx + fwd], re.I):
                    oi_idx = idx + fwd
                    break
            if oi_idx is None:
                continue

            # 解析表格行（兼容单行与竖排单元格格式）
            parsed_rows: list[tuple[str, list[float]]] = []
            cur_label: str | None = None
            cur_vals: list[float] = []
            for k in range(rev_idx, min(len(lines), oi_idx + 10)):
                raw_l = lines[k].strip()
                if not raw_l or raw_l in ("$", "%"):
                    continue
                if raw_l.lower().startswith("operating expenses"):
                    continue
                if raw_l in ("—", "-"):
                    if cur_label is not None:
                        cur_vals.append(0.0)
                    continue
                # 剔除脚注编号 (1) (2)
                cleaned = re.sub(r"\(\d+\)", "", raw_l).strip()
                has_alpha = any(ch.isalpha() for ch in cleaned)
                nums = [float(n.replace(",", "")) for n in num_re.findall(cleaned)]
                if has_alpha:
                    if cur_label == "operating income":
                        parsed_rows.append((cur_label, cur_vals))
                        cur_label = None
                        break
                    if cur_label is not None:
                        parsed_rows.append((cur_label, cur_vals))
                    cur_label = re.sub(r"\s+", " ", cleaned).strip().rstrip(":").lower()
                    cur_vals = list(nums)
                    if cur_label == "operating income" and len(cur_vals) >= 1:
                        for tail_k in range(k + 1, min(len(lines), k + 10)):
                            t_line = lines[tail_k].strip()
                            if not t_line or t_line == "$":
                                continue
                            if any(ch.isalpha() for ch in re.sub(r"\(\d+\)", "", t_line)):
                                break
                            t_nums = [float(n.replace(",", "")) for n in num_re.findall(t_line)]
                            cur_vals.extend(t_nums)
                        parsed_rows.append((cur_label, cur_vals))
                        cur_label = None
                        break
                else:
                    if cur_label is not None and nums:
                        cur_vals.extend(nums)
            if cur_label is not None:
                parsed_rows.append((cur_label, cur_vals))

            rev_vals = next((v for lbl, v in parsed_rows if lbl == "total revenues"), None)
            tot_opex_vals = next((v for lbl, v in parsed_rows if lbl == "total operating expenses"), None)
            oi_vals = next((v for lbl, v in parsed_rows if lbl == "operating income"), None)
            if not rev_vals or not tot_opex_vals or not oi_vals:
                continue

            # 仅累加位于 Total revenues 与 Total operating expenses 之间的营业费用科目
            cogs_rows: list[list[float]] = []
            all_opex_rows: list[list[float]] = []
            past_stop_opex = False
            for lbl, vals in parsed_rows:
                if lbl == "total revenues":
                    continue
                if lbl in ("total operating expenses", "operating income"):
                    break
                all_opex_rows.append(vals)
                if not past_stop_opex:
                    if any(lbl.startswith(stop) for stop in _OPEX_STOP_LABELS):
                        past_stop_opex = True
                    elif any(lbl.startswith(seg) for seg in _SEG_COGS_LABELS):
                        cogs_rows.append(vals)

            if not cogs_rows:
                continue

            # 确定最可能单位（通常百万 1e6）并按列验算算术恒等式
            m_filed = re.search(r"FilingDate:\s*(\d{4}-\d{2}-\d{2})", text[:800])
            filing_d = m_filed.group(1) if m_filed else ""
            ncols = min(len(rev_vals), len(tot_opex_vals), len(oi_vals), *(len(r) for r in cogs_rows))
            if ncols < 1:
                continue

            cols_valid: list[dict[str, float]] = []
            for col_i in range(ncols):
                rv = rev_vals[col_i]
                ov = tot_opex_vals[col_i]
                iv = oi_vals[col_i]
                if abs((rv - ov) - iv) > max(3.0, rv * 0.002):
                    continue
                if all(len(r) > col_i for r in all_opex_rows):
                    opex_sum = sum(r[col_i] for r in all_opex_rows)
                    if abs(opex_sum - ov) > max(5.0, ov * 0.005):
                        continue
                cogs_sum = sum(r[col_i] for r in cogs_rows)
                if 0 < cogs_sum < rv:
                    cols_valid.append(
                        {"col_i": float(col_i), "rev_raw": rv, "cogs_raw": cogs_sum}
                    )
            if cols_valid:
                filing_tables.append(
                    {
                        "is_10k": is_10k,
                        "filing_date": filing_d,
                        "cols": cols_valid,
                    }
                )
                break

    if not filing_tables:
        return 0

    def _match_row_to_tables(
        row: dict[str, Any], *, want_10k: bool
    ) -> float | None:
        xbrl_rev = float(row["revenue"])
        fdate = str(row.get("filing_date") or "")
        match_dates = {fdate} if fdate else set()
        if latest_filed_by_key is not None:
            alt = latest_filed_by_key.get(
                (str(row.get("period_type") or ""), str(row.get("period_end_date") or ""))
            )
            if alt:
                match_dates.add(alt)
        # 优先匹配原报/最新比较期披露日；若未命中精确披露日，按营收相对误差最小优先（防 0.5% 相近季报串表）
        best: tuple[int, float, str, float] | None = None
        for tb in filing_tables:
            if tb["is_10k"] != want_10k:
                continue
            exact_fdate = 1 if (match_dates and tb["filing_date"] in match_dates) else 0
            for col in tb["cols"]:
                for scale in (1_000_000.0, 1_000.0):
                    cand_rev = col["rev_raw"] * scale
                    rel_err = abs(cand_rev - xbrl_rev) / max(xbrl_rev, 1.0)
                    if rel_err <= 0.015:
                        score = (exact_fdate, -rel_err, tb["filing_date"], col["cogs_raw"] * scale)
                        if best is None or score[:3] > best[:3]:
                            best = score
        return best[3] if best is not None else None

    filled = 0
    for row in annual_rows:
        if row.get("cost_of_revenue") is not None or not row.get("revenue"):
            continue
        cogs = _match_row_to_tables(row, want_10k=True)
        if cogs is not None:
            row["cost_of_revenue"] = cogs
            row["gross_profit"] = float(row["revenue"]) - cogs
            filled += 1

    for row in quarterly_rows:
        if row.get("cost_of_revenue") is not None or not row.get("revenue"):
            continue
        if row.get("fiscal_period") == "Q4":
            continue
        cogs = _match_row_to_tables(row, want_10k=False)
        if cogs is not None:
            row["cost_of_revenue"] = cogs
            row["gross_profit"] = float(row["revenue"]) - cogs
            filled += 1

    # 对 Q4 单季：若同年 FY 及 Q1/Q2/Q3 均已有精确 cost_of_revenue 且营收一致，则 Q4 = FY - (Q1+Q2+Q3)
    ann_by_fy = {r["fiscal_year"]: r for r in annual_rows}
    q_by_fy: dict[int, dict[str, dict[str, Any]]] = {}
    for r in quarterly_rows:
        q_by_fy.setdefault(r["fiscal_year"], {})[r["fiscal_period"]] = r

    for fy_y, qmap in q_by_fy.items():
        fy_row = ann_by_fy.get(fy_y)
        q4 = qmap.get("Q4")
        if (
            fy_row is None
            or q4 is None
            or q4.get("cost_of_revenue") is not None
            or fy_row.get("cost_of_revenue") is None
            or not q4.get("revenue")
        ):
            continue
        if all(
            p in qmap and qmap[p].get("cost_of_revenue") is not None and qmap[p].get("revenue")
            for p in ("Q1", "Q2", "Q3")
        ):
            sum_q_rev = sum(float(qmap[p]["revenue"]) for p in ("Q1", "Q2", "Q3", "Q4"))
            fy_rev = float(fy_row["revenue"])
            if abs(sum_q_rev - fy_rev) / max(fy_rev, 1.0) <= 0.015:
                q4_cogs = float(fy_row["cost_of_revenue"]) - sum(
                    float(qmap[p]["cost_of_revenue"]) for p in ("Q1", "Q2", "Q3")
                )
                if 0 < q4_cogs < float(q4["revenue"]):
                    q4["cost_of_revenue"] = q4_cogs
                    q4["gross_profit"] = float(q4["revenue"]) - q4_cogs
                    filled += 1

    return filled


def _derive_operating_income_fallback(
    gp: float | None,
    sga: float | None,
    rd: float | None,
    pretax_income: float | None,
    interest_expense: float | None,
    other_nonoperating: float | None,
) -> float | None:
    """
    仅当 SEC XBRL 未报出 OperatingIncomeLoss/ProfitLossFromOperatingActivities 时启用（如 ETN / KLAC）：
    同时用利润表自上而下（GrossProfit - SG&A - R&D）与自下而上（Pretax + |Interest| - OtherNonop）
    双向交叉验算，仅当两者偏差 <= 10% 时采纳，防止异常非经常性项目污染营业利润。
    """
    if gp is None or sga is None or pretax_income is None or interest_expense is None:
        return None
    oi_top = gp - sga - (rd or 0.0)
    oi_bot = pretax_income + abs(interest_expense) - (other_nonoperating or 0.0)
    if abs(oi_top - oi_bot) / max(abs(oi_bot), 1.0) <= 0.10:
        return oi_bot
    return None


def _merge_6k_xbrl_instances(facts_root: dict[str, Any], ticker_vault: Path) -> None:
    """
    部分外企/加拿大发行人（如 FNV）的 6-K 季报虽随附了原生 *_htm.xml 实例文件，
    但 SEC companyfacts.json 聚合接口可能滞后或遗漏这些季度 XBRL 事实。
    本函数无侵入地将 6-K XBRL 实例中的 USD/shares 事实按同构结构注入 facts_root，
    复用既有 _dedupe_best_by_period 优先级与最新 filed 日期去重规则。
    """
    sec_6k_dir = ticker_vault / "sec" / "6-K"
    if not sec_6k_dir.is_dir():
        return
    xml_files = sorted(sec_6k_dir.glob("*_xbrl.xml"))
    if not xml_files:
        return

    wanted_tags = {tag for tags in FLOW_TAGS.values() for tag in tags} | {
        tag for tags in INSTANT_TAGS.values() for tag in tags
    }

    for xml_path in xml_files:
        m_date = re.match(r"^(\d{4}-\d{2}-\d{2})_", xml_path.name)
        filed_date = m_date.group(1) if m_date else ""
        try:
            root = ET.fromstring(xml_path.read_bytes())
        except Exception as exc:
            logger.warning("跳过异常 6-K XBRL XML (%s): %s", xml_path.name, exc)
            continue

        contexts: dict[str, tuple[dict[str, str], bool]] = {}
        units: dict[str, str] = {}
        fp_focus = ""

        for child in root:
            local = child.tag.split("}")[-1]
            if local == "context":
                cid = child.attrib.get("id")
                if not cid:
                    continue
                period: dict[str, str] = {}
                has_dim = False
                for sub in child.iter():
                    st = sub.tag.split("}")[-1]
                    if st in ("startDate", "endDate", "instant") and sub.text:
                        period[st] = sub.text.strip()
                    elif st in ("explicitMember", "typedMember"):
                        has_dim = True
                contexts[cid] = (period, has_dim)
            elif local == "unit":
                uid = child.attrib.get("id")
                if not uid:
                    continue
                measures = [
                    (m.text or "").strip().split(":")[-1].upper()
                    for m in child.iter()
                    if m.tag.split("}")[-1] == "measure" and (m.text or "").strip()
                ]
                if measures == ["USD"]:
                    units[uid] = "USD"
                elif measures == ["SHARES"]:
                    units[uid] = "shares"
                elif measures == ["USD", "SHARES"]:
                    units[uid] = "USD/shares"
            elif local == "DocumentFiscalPeriodFocus" and child.text:
                fp_focus = child.text.strip()

        for child in root:
            local = child.tag.split("}")[-1]
            if local not in wanted_tags:
                continue
            ns = child.tag.split("}")[0].lstrip("{") if "}" in child.tag else ""
            if "ifrs-full" in ns:
                tax = "ifrs-full"
            elif "us-gaap" in ns:
                tax = "us-gaap"
            elif "dei" in ns:
                tax = "dei"
            else:
                continue

            cref = child.attrib.get("contextRef")
            uref = child.attrib.get("unitRef")
            if not cref or not uref:
                continue
            ctx = contexts.get(cref)
            unit_key = units.get(uref)
            if ctx is None or unit_key is None:
                continue
            period, has_dim = ctx
            if has_dim:
                continue

            raw_txt = (child.text or "").strip()
            if not raw_txt:
                continue
            try:
                val = float(raw_txt)
            except ValueError:
                continue

            if "instant" in period:
                entry: dict[str, Any] = {
                    "end": period["instant"],
                    "val": val,
                    "filed": filed_date,
                    "form": "6-K",
                    "fp": fp_focus,
                }
            elif "startDate" in period and "endDate" in period:
                entry = {
                    "start": period["startDate"],
                    "end": period["endDate"],
                    "val": val,
                    "filed": filed_date,
                    "form": "6-K",
                    "fp": fp_focus,
                }
            else:
                continue

            facts_root.setdefault(tax, {}).setdefault(local, {}).setdefault(
                "units", {}
            ).setdefault(unit_key, []).append(entry)


def parse_company_facts(
    companyfacts_path: Path, ticker_vault: Path | None = None, *, min_year: int = 2014
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    解析 SEC companyfacts.json，返回 (annual_rows, quarterly_rows)。
    每条记录均为标准化原始账目字典，缺失字段一律为 None。
    """
    data = json.loads(companyfacts_path.read_text(encoding="utf-8"))
    facts_root = data.get("facts") or {}
    if ticker_vault is not None:
        _merge_6k_xbrl_instances(facts_root, ticker_vault)

    flow_maps: dict[str, dict[tuple[str, str], dict[str, Any]]] = {
        field: _dedupe_best_by_period(facts_root, field, tags, is_instant=False)
        for field, tags in FLOW_TAGS.items()
    }
    instant_maps: dict[str, dict[tuple[str, str], dict[str, Any]]] = {
        field: _dedupe_best_by_period(facts_root, field, tags, is_instant=True)
        for field, tags in INSTANT_TAGS.items()
    }

    # 收集每个周期的最早合法披露日，供 Point-in-Time 防未来函数过滤使用；
    # 数值（val）仍由 _dedupe_best_by_period 取最新 filed，以保留会计重述修正。
    first_filed_fy, first_filed_q = _collect_first_filed_dates(
        facts_root, ("revenue", "operating_income", "net_income")
    )

    # 收集所有以核心利润表科目（revenue 或 operating_income 或 net_income）锚定的年度与季度截止日
    # 提前多纳入 min_year - 1 以便跨年财年（如 ORCL 5月）推导 min_year Q3 现金流，最终落盘再按 min_year 过滤
    fy_dates_meta: dict[str, dict[str, Any]] = {}
    q_dates_meta: dict[str, dict[str, Any]] = {}

    for anchor_field in ("revenue", "operating_income", "net_income"):
        for (bucket, end_s), rec in flow_maps[anchor_field].items():
            end_d = _parse_date(end_s)
            if end_d is None or end_d.year < (min_year - 1):
                continue
            if bucket == "fy":
                fy_dates_meta.setdefault(end_s, rec)
            elif bucket == "q":
                q_dates_meta.setdefault(end_s, rec)

    # 把年报截止日也纳入季度时间轴（用于推导各财年 Q4 单季流量）
    all_q_dates = sorted(set(q_dates_meta.keys()) | set(fy_dates_meta.keys()))
    fy_date_set = set(fy_dates_meta.keys())

    # 预先推导全部流量科目的单季数值
    # （注意：diluted_shares 与 eps_diluted 均不是可加减流量，严禁做 YTD/跨拆股差值）
    quarterly_flows: dict[str, dict[str, float]] = {}
    for field, fmap in flow_maps.items():
        if field in ("diluted_shares", "eps_diluted"):
            quarterly_flows[field] = {
                d: fmap[("q", d)]["val"] for d in all_q_dates if ("q", d) in fmap
            }
        else:
            quarterly_flows[field] = _derive_quarterly_flow(
                fmap, all_q_dates, fy_date_set, field_name=field
            )

    def assemble_balance_sheet(end_s: str) -> dict[str, float | None]:
        cash_comb = _lookup_instant_near(instant_maps["cash_combined"], end_s)
        if cash_comb is not None:
            cash_and_st = cash_comb
        else:
            c_only = _lookup_instant_near(instant_maps["cash_only"], end_s)
            if c_only is None:
                # 兼容 GEN 等 10-Q 将现金拆分为 Cash + CashEquivalentsAtCarryingValue 单独列报的情形
                c_raw = _lookup_instant_near(instant_maps["cash_raw"], end_s)
                c_eq = _lookup_instant_near(instant_maps["cash_equiv_only"], end_s)
                if c_raw is not None or c_eq is not None:
                    c_only = (c_raw or 0.0) + (c_eq or 0.0)
            st_inv = _lookup_instant_near(instant_maps["st_inv"], end_s)
            if c_only is not None:
                cash_and_st = c_only + (st_inv or 0.0)
            else:
                cash_and_st = None

        equity = _lookup_instant_near(instant_maps["shareholders_equity"], end_s)
        assets = _lookup_instant_near(instant_maps["total_assets"], end_s)
        liabilities = _lookup_instant_near(instant_maps["total_liabilities"], end_s)

        debt_comb = _lookup_instant_near(instant_maps["debt_combined"], end_s)
        if debt_comb is not None:
            total_debt = debt_comb
        else:
            lt_d = _lookup_instant_near(instant_maps["lt_debt"], end_s)
            st_d = _lookup_instant_near(instant_maps["st_debt"], end_s)
            fb_d = _lookup_instant_near(instant_maps["debt_total_fallback"], end_s)
            if lt_d is not None:
                total_debt = lt_d + (st_d or 0.0)
            elif fb_d is not None:
                # LongTermDebt / ConvertibleDebt 通常为含当期部分的总债务口径，避免再加 st_debt 造成双倍计算
                total_debt = max(fb_d, st_d or 0.0)
            elif st_d is not None:
                total_debt = st_d
            elif (
                cash_and_st is not None
                and equity is not None
                and (assets is not None or liabilities is not None)
            ):
                # 仅当同期资产负债表核心锚点（资产/负债 + 净资产 + 现金）完整且全部金融负债标签均为空时，
                # 才安全判定为“无有息金融负债”（如 FFIV），绝不给残缺报表填 0
                total_debt = 0.0
            else:
                total_debt = None

        goodwill = _lookup_instant_near(instant_maps["goodwill"], end_s)
        intangibles = _lookup_instant_near(instant_maps["intangibles"], end_s)
        tbv = (
            equity - (goodwill or 0.0) - (intangibles or 0.0)
            if equity is not None
            else None
        )

        return {
            "cash_and_st_inv": cash_and_st,
            "total_debt": total_debt,
            "shareholders_equity": equity,
            "tangible_book_value": tbv,
            "inventory": _lookup_instant_near(instant_maps["inventory"], end_s),
            "accounts_receivable": _lookup_instant_near(instant_maps["accounts_receivable"], end_s),
            "accounts_payable": _lookup_instant_near(instant_maps["accounts_payable"], end_s),
            "common_shares_out": _lookup_instant_near(instant_maps["common_shares_out"], end_s),
            "rpo_backlog": _lookup_instant_near(instant_maps["rpo_backlog"], end_s),
        }

    def resolve_da(da_c: float | None, dep: float | None, amort: float | None) -> float | None:
        if da_c is not None:
            return da_c
        if dep is not None and amort is not None:
            return dep + amort
        return dep

    # 1. 组装年度记录（按 min_year 过滤最终输出，同时处理 52/53 周跨 1 月初财年）
    def _fiscal_year_for_annual_end(end_d: date) -> int:
        # 52/53 周财年若落在 1 月 1–7 日（典型财年末为 12 月），属于上一日历财年
        if end_d.month == 1 and end_d.day <= 7:
            return end_d.year - 1
        return end_d.year

    def _valid_meta_filed(meta_obj: dict[str, Any], period_end_s: str) -> str | None:
        raw = str(meta_obj.get("filed") or "").strip()[:10]
        if _parse_date(raw) is None or raw < period_end_s:
            return None
        return raw

    annual_rows: list[dict[str, Any]] = []
    for end_s in sorted(fy_dates_meta.keys()):
        meta = fy_dates_meta[end_s]
        end_d = _parse_date(end_s)
        if end_d is None or end_d.year < min_year:
            continue
        fy_year = _fiscal_year_for_annual_end(end_d)

        def g_fy(field: str) -> float | None:
            rec = flow_maps[field].get(("fy", end_s))
            return rec["val"] if rec is not None else None

        rev = g_fy("revenue")
        cor = g_fy("cost_of_revenue")
        gp = g_fy("gross_profit")
        if gp is None and rev is not None and cor is not None:
            gp = rev - cor

        capex_raw = g_fy("capex")
        capex = abs(capex_raw) if capex_raw is not None else None
        da = resolve_da(g_fy("da_combined"), g_fy("depreciation_only"), g_fy("amortization_only"))
        oi = g_fy("operating_income")
        if oi is None:
            oi = _derive_operating_income_fallback(
                gp,
                g_fy("sga"),
                g_fy("rd"),
                g_fy("pretax_income"),
                g_fy("interest_expense"),
                g_fy("other_nonoperating"),
            )
        bs = assemble_balance_sheet(end_s)

        annual_rows.append(
            {
                "period_type": "annual",
                "fiscal_year": fy_year,
                "fiscal_period": "FY",
                "period_end_date": end_s,
                "filing_date": first_filed_fy.get(end_s) or _valid_meta_filed(meta, end_s),
                "source": "sec_edgar",
                "revenue": rev,
                "cost_of_revenue": cor,
                "gross_profit": gp,
                "operating_income": oi,
                "net_income": g_fy("net_income"),
                "eps_diluted": g_fy("eps_diluted"),
                "interest_expense": g_fy("interest_expense"),
                "tax_expense": g_fy("tax_expense"),
                "pretax_income": g_fy("pretax_income"),
                "ocf": g_fy("ocf"),
                "capex": capex,
                "sbc": g_fy("sbc"),
                "depreciation_amortization": da,
                "diluted_shares": g_fy("diluted_shares"),
                **bs,
            }
        )

    # 如遇 Visa 等多类别股本缺失 XBRL 股数，启用带数学交叉验证的 10-K 回退
    if ticker_vault is not None:
        _extract_multiclass_shares_from_10k(ticker_vault, annual_rows)

    # 2. 组装季度记录（兼容 52/53 周财年跨月浮动：如 MU 的 8月底/9月初）
    sorted_fy_dates = sorted(fy_dates_meta.keys())
    fy_date_objs = [_parse_date(d) for d in sorted_fy_dates]
    fy_date_objs = [d for d in fy_date_objs if d is not None]
    fy_month = fy_date_objs[-1].month if fy_date_objs else 12

    def infer_fiscal_year_and_quarter(end_s: str) -> tuple[int, str]:
        d = _parse_date(end_s)
        if d is None:
            return min_year, "Q4"
        # 优先精确匹配已知年报截止日（彻底避免 52/53 周跨月误标为 Q3）
        if end_s in fy_date_set:
            return _fiscal_year_for_annual_end(d), "Q4"
        # 查找该日期之前最近的一个已知财年末，按间隔天数确定 Q1/Q2/Q3
        prev_fys = [fd for fd in fy_date_objs if fd < d]
        if prev_fys:
            prev_fy_y = _fiscal_year_for_annual_end(prev_fys[-1])
            days_since_fy = (d - prev_fys[-1]).days
            if 60 <= days_since_fy <= 115:
                return prev_fy_y + 1, "Q1"
            if 150 <= days_since_fy <= 205:
                return prev_fy_y + 1, "Q2"
            if 240 <= days_since_fy <= 295:
                return prev_fy_y + 1, "Q3"
        # 回退到按典型财年月份估算（适用于最早一个财年末之前的季度）
        months_after_fy = (d.month - fy_month) % 12
        if months_after_fy == 0:
            return _fiscal_year_for_annual_end(d), "Q4"
        fy_y = d.year + 1 if d.month > fy_month else d.year
        if months_after_fy <= 3:
            return fy_y, "Q1"
        if months_after_fy <= 6:
            return fy_y, "Q2"
        return fy_y, "Q3"

    quarterly_rows: list[dict[str, Any]] = []
    for end_s in all_q_dates:
        end_d = _parse_date(end_s)
        if end_d is None or end_d.year < min_year:
            continue
        rev = quarterly_flows["revenue"].get(end_s)
        oi = quarterly_flows["operating_income"].get(end_s)
        ni = quarterly_flows["net_income"].get(end_s)
        if rev is None and oi is None and ni is None:
            continue

        cor = quarterly_flows["cost_of_revenue"].get(end_s)
        gp = quarterly_flows["gross_profit"].get(end_s)
        if gp is None and rev is not None and cor is not None:
            gp = rev - cor

        capex_raw = quarterly_flows["capex"].get(end_s)
        capex = capex_raw if (capex_raw is not None and capex_raw >= 0) else None
        da = resolve_da(
            quarterly_flows["da_combined"].get(end_s),
            quarterly_flows["depreciation_only"].get(end_s),
            quarterly_flows["amortization_only"].get(end_s),
        )
        if oi is None:
            oi = _derive_operating_income_fallback(
                gp,
                quarterly_flows["sga"].get(end_s),
                quarterly_flows["rd"].get(end_s),
                quarterly_flows["pretax_income"].get(end_s),
                quarterly_flows["interest_expense"].get(end_s),
                quarterly_flows["other_nonoperating"].get(end_s),
            )
        bs = assemble_balance_sheet(end_s)
        fy_y, fp_q = infer_fiscal_year_and_quarter(end_s)
        meta = q_dates_meta.get(end_s) or fy_dates_meta.get(end_s) or {}
        q_filing_date = (
            (first_filed_fy.get(end_s) or first_filed_q.get(end_s))
            if fp_q == "Q4"
            else (first_filed_q.get(end_s) or first_filed_fy.get(end_s))
        ) or _valid_meta_filed(meta, end_s)

        # 若为 Q4 且缺乏单季股数，直接沿用该财年年报股数（加权平均股数近似）
        q_shares = quarterly_flows["diluted_shares"].get(end_s)
        if q_shares is None and fp_q == "Q4":
            match_fy = next((r for r in annual_rows if r["period_end_date"] == end_s), None)
            if match_fy is not None:
                q_shares = match_fy["diluted_shares"]

        quarterly_rows.append(
            {
                "period_type": "quarterly",
                "fiscal_year": fy_y,
                "fiscal_period": fp_q,
                "period_end_date": end_s,
                "filing_date": q_filing_date,
                "source": "sec_edgar",
                "revenue": rev,
                "cost_of_revenue": cor,
                "gross_profit": gp,
                "operating_income": oi,
                "net_income": ni,
                "eps_diluted": quarterly_flows["eps_diluted"].get(end_s),
                "interest_expense": quarterly_flows["interest_expense"].get(end_s),
                "tax_expense": quarterly_flows["tax_expense"].get(end_s),
                "pretax_income": quarterly_flows["pretax_income"].get(end_s),
                "ocf": quarterly_flows["ocf"].get(end_s),
                "capex": capex,
                "sbc": quarterly_flows["sbc"].get(end_s),
                "depreciation_amortization": da,
                "diluted_shares": q_shares,
                **bs,
            }
        )

    if ticker_vault is not None:
        latest_filed_by_key: dict[tuple[str, str], str] = {}
        for end_s, rec in fy_dates_meta.items():
            if rec.get("filed"):
                latest_filed_by_key[("annual", end_s)] = str(rec["filed"])
        for end_s in all_q_dates:
            rec = q_dates_meta.get(end_s) or fy_dates_meta.get(end_s) or {}
            if rec.get("filed"):
                latest_filed_by_key[("quarterly", end_s)] = str(rec["filed"])
        _extract_segmented_cost_of_revenue_from_filings(
            ticker_vault,
            annual_rows,
            quarterly_rows,
            latest_filed_by_key=latest_filed_by_key,
        )

    return annual_rows, quarterly_rows
