"""sec_ingestor: SEC EDGAR 官方一手数据采集模块（零第三方依赖）。

负责采集 submissions、companyfacts（10-15 年 XBRL 财报事实）、
10-K / 10-Q / DEF 14A / 8-K 干净文本以及 Form 4 原始 XML 存入 Raw Vault。
严禁在本模块内进行财务指标计算或 AI 总结。
"""

from .client import SecClient, SecHttpError, SecIngestError
from .ingestor import DEFAULT_FORM_LIMITS, ingest_ticker, ingest_tickers
from .parser import extract_clean_text

__all__ = [
    "DEFAULT_FORM_LIMITS",
    "SecClient",
    "SecHttpError",
    "SecIngestError",
    "extract_clean_text",
    "ingest_ticker",
    "ingest_tickers",
]
