"""SEC Form 4 原始 XML 解析器：提取内部人交易流水并区分 10b5-1 自动计划交易。"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

logger = logging.getLogger("metrics_engine")

_CODE_LABELS: dict[str, str] = {
    "P": "P-Purchase",
    "S": "S-Sale",
    "M": "M-Exercise",
    "A": "A-Grant",
    "F": "F-TaxWithhold",
    "G": "G-Gift",
    "D": "D-DispositionToIssuer",
    "C": "C-Conversion",
    "J": "J-Other",
    "V": "V-Voluntary",
    "W": "W-Inheritance",
    "I": "I-Discretionary",
}
_DIRECTION_CODES = frozenset({"G", "J", "C", "A", "D", "M", "F", "W"})


def _text(parent: ET.Element | None, path: str) -> str | None:
    if parent is None:
        return None
    el = parent.find(path)
    if el is None or el.text is None:
        return None
    val = el.text.strip()
    return val if val else None


def _to_float(val: str | None) -> float | None:
    if val is None:
        return None
    try:
        return float(val)
    except ValueError:
        return None


def _parse_bool_flag(val: str | None) -> int | None:
    if val is None:
        return None
    low = val.strip().lower()
    if low in ("1", "true", "yes"):
        return 1
    if low in ("0", "false", "no"):
        return 0
    return None


def parse_form4_xml(
    xml_path: Path,
    *,
    ticker: str,
    filing_date: str | None,
    source_doc: str,
) -> list[dict[str, Any]]:
    """解析单份 Form 4 XML 中的全部非衍生品普通股交易。"""
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as exc:
        logger.warning("[%s] Form 4 XML 解析失败 (%s): %s", ticker, xml_path.name, exc)
        return []

    root = tree.getroot()
    owner_name = _text(root, "./reportingOwner/reportingOwnerId/rptOwnerName")
    officer_title = _text(root, "./reportingOwner/reportingOwnerRelationship/officerTitle")
    is_director = _parse_bool_flag(
        _text(root, "./reportingOwner/reportingOwnerRelationship/isDirector")
    )
    is_ten_pct = _parse_bool_flag(
        _text(root, "./reportingOwner/reportingOwnerRelationship/isTenPercentOwner")
    )

    if officer_title:
        insider_title = officer_title
    elif is_director == 1:
        insider_title = "Director"
    elif is_ten_pct == 1:
        insider_title = "10% Owner"
    else:
        insider_title = None

    # SEC X0508/X0609 Form 4 顶部 aff10b5One 明确标识是否属于预设 10b5-1 交易计划
    is_10b5_1 = _parse_bool_flag(_text(root, "./aff10b5One"))

    trades: list[dict[str, Any]] = []
    tx_nodes = root.findall("./nonDerivativeTable/nonDerivativeTransaction")
    for idx, tx in enumerate(tx_nodes, start=1):
        tx_date = _text(tx, "./transactionDate/value")
        code = (_text(tx, "./transactionCoding/transactionCode") or "").upper()
        ad_code = (_text(tx, "./transactionAmounts/transactionAcquiredDisposedCode/value") or "").upper()
        tx_type = _CODE_LABELS.get(code, code or None)
        if tx_type and code in _DIRECTION_CODES and ad_code in ("A", "D"):
            tx_type = f"{tx_type} ({ad_code})"
        shares = _to_float(_text(tx, "./transactionAmounts/transactionShares/value"))
        price = _to_float(_text(tx, "./transactionAmounts/transactionPricePerShare/value"))
        total_value = (
            round(shares * price, 2)
            if shares is not None and price is not None
            else None
        )

        # 确定性幂等唯一键：来源文件 + 序号
        trade_uid = f"{xml_path.stem}_nd_{idx}"
        trades.append(
            {
                "ticker": ticker,
                "trade_uid": trade_uid,
                "filing_date": filing_date,
                "transaction_date": tx_date,
                "insider_name": owner_name,
                "insider_title": insider_title,
                "transaction_type": tx_type,
                "is_10b5_1": is_10b5_1,
                "shares": shares,
                "price": price,
                "total_value": total_value,
                "source": "sec_edgar",
                "source_doc": source_doc,
            }
        )
    return trades
