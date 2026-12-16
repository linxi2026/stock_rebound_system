"""新浪财经数据源：未复权日线 + 前复权因子。

实测口径（akshare 1.20.70，2026-12-02）：
- `stock_zh_a_hist_sina(symbol)` 返回 date/open/high/low/close/volume(股)/amount(元)/outstanding_share/turnover(小数)
- `adjust="qfq-factor"` 返回稀疏阶梯因子：date + qfq_factor(字符串！需转 float)
- 不可复权字段：涨停价/ST 标记/停牌标记，需由规则与日历推导

注意：
1. date 列是 object（datetime.date），因子列是 pandas 的 str dtype，两处都要显式转换。
2. 接口按 symbol 形如 sh600519 / sz000001 / bj920985 调用。
"""
from __future__ import annotations

import logging
import time

import pandas as pd

from config.settings import (
    FETCH_RETRY,
    FETCH_RETRY_BACKOFF,
    HISTORY_START,
    classify_board,
)

log = logging.getLogger(__name__)

RAW_COLUMNS = ["date", "open", "high", "low", "close", "volume", "amount", "outstanding_share", "turnover"]


def to_symbol(code6: str) -> str:
    """6 位代码 → 新浪 symbol。"""
    c = str(code6).zfill(6)
    exchange, _ = classify_board(c)
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(exchange)
    if prefix is None:
        raise ValueError(f"无法识别交易所: {c}")
    return f"{prefix}{c}"


def _retry(fn, desc: str):
    last = None
    for attempt in range(FETCH_RETRY):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - 数据源异常需全部捕获后重试
            last = e
            if attempt < FETCH_RETRY - 1:
                time.sleep(FETCH_RETRY_BACKOFF ** (attempt + 1))
    raise RuntimeError(f"{desc} 失败（{FETCH_RETRY} 次重试）: {last}") from last


def fetch_daily(code6: str, start: str = HISTORY_START, end: str | None = None) -> pd.DataFrame:
    """拉取单只股票未复权日线，返回统一列名的 DataFrame（升序）。"""
    import akshare as ak

    sym = to_symbol(code6)
    kwargs = {"symbol": sym, "period": "daily", "adjust": ""}
    if start:
        kwargs["start_date"] = pd.Timestamp(start).strftime("%Y%m%d")
    if end:
        kwargs["end_date"] = pd.Timestamp(end).strftime("%Y%m%d")

    df = _retry(lambda: ak.stock_zh_a_hist_sina(**kwargs), f"日线 {sym}")
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=RAW_COLUMNS)

    df = df.copy()
    for c in RAW_COLUMNS:
        if c not in df.columns:
            df[c] = float("nan")
    df["date"] = pd.to_datetime(df["date"])
    for c in RAW_COLUMNS[1:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    if start:
        df = df[df["date"] >= pd.Timestamp(start)]
    df = df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    return df[RAW_COLUMNS]


def fetch_factor(code6: str) -> pd.DataFrame:
    """拉取前复权因子阶梯序列（date, qfq_factor）。失败返回空表，由调用方降级。"""
    import akshare as ak

    sym = to_symbol(code6)
    try:
        df = _retry(lambda: ak.stock_zh_a_hist_sina(symbol=sym, period="daily", adjust="qfq-factor"),
                    f"因子 {sym}")
    except Exception as e:  # noqa: BLE001
        log.warning("因子获取失败 %s: %s", sym, e)
        return pd.DataFrame(columns=["date", "qfq_factor"])

    if df is None or len(df) == 0:
        return pd.DataFrame(columns=["date", "qfq_factor"])

    out = pd.DataFrame({
        "date": pd.to_datetime(df["date"]),
        "qfq_factor": pd.to_numeric(df["qfq_factor"], errors="coerce"),
    })
    out = out.dropna(subset=["qfq_factor"])
    # 1900-01-01 是新浪用于「最早之前」的哨兵日期，保留可保证 asof 覆盖
    return out.sort_values("date").reset_index(drop=True)


def fetch_stock_list() -> pd.DataFrame:
    """全市场股票列表（code, name）。约 12 秒。"""
    import akshare as ak

    df = _retry(lambda: ak.stock_info_a_code_name(), "股票列表")
    df = df.rename(columns={"code": "code", "name": "name"})
    df["code"] = df["code"].astype(str).str.zfill(6)
    return df.drop_duplicates(subset=["code"]).reset_index(drop=True)


def fetch_trade_calendar() -> pd.DataFrame:
    """交易日历（1990-12-19 起，含未来已排定日期）。"""
    import akshare as ak

    df = _retry(lambda: ak.calendar_trade_date_hist_sina(), "交易日历")
    out = pd.DataFrame({"trade_date": pd.to_datetime(df["trade_date"])})
    return out.drop_duplicates().sort_values("trade_date").reset_index(drop=True)
