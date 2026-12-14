"""market_ingestor: 免费长周期日线行情采集与手工电话会底稿登记模块（零第三方依赖）。

负责从 Yahoo Finance v8 公开接口拉取 10 年日线 OHLCV/复权价/股息/拆股事件，
以及将 Owner 手工放入的电话会纪要登记进 Raw Vault manifest。
严禁在本模块内做财务估值倍数计算或 AI 总结。
"""

from .client import MarketHttpError, MarketIngestError, YahooChartClient
from .ingestor import (
    ingest_market_ticker,
    ingest_market_tickers,
    register_manual_transcript,
)

__all__ = [
    "MarketHttpError",
    "MarketIngestError",
    "YahooChartClient",
    "ingest_market_ticker",
    "ingest_market_tickers",
    "register_manual_transcript",
]
