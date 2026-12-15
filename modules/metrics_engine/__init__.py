"""metrics_engine: 纯确定性财务指标、周期指标、10 年历史估值分位与内部人交易计算引擎。

本模块仅使用 Python 3.12+ 标准库，严禁调用任何 LLM/AI。
缺失数据一律保持 None / NULL，绝不静默填 0。
"""

from .engine import MetricsEngineError, compute_ticker_metrics, compute_tickers_metrics

__all__ = [
    "MetricsEngineError",
    "compute_ticker_metrics",
    "compute_tickers_metrics",
]
