"""日线清洗：剔除无法解释的脏行，绝不修补（规范：异常数据不得静默产生错误信号）。

实测发现的一类脏数据（新浪源）：
    688089 2024-11-06  open=0 high=0 low=0 close=20.92 volume=0
停牌/无成交被记成一行零价。若保留，会算出 -100% 涨跌幅或把涨停价算成 0。

注意：**不能用 volume==0 当剔除条件**。一字板（尤其 ST）可能出现全天零成交但价格合法的 K 线，
那是真实行情。判据只看价格字段是否为正。
"""
from __future__ import annotations

import pandas as pd

PRICE_FIELDS = ["open", "high", "low", "close"]


def clean_ohlc(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """返回 (清洗后数据, 被剔除的脏行)。"""
    if df is None or len(df) == 0:
        return df, pd.DataFrame(columns=PRICE_FIELDS)

    px = df[PRICE_FIELDS].apply(pd.to_numeric, errors="coerce")
    bad = (px.isna() | (px <= 0)).any(axis=1) | (df["high"] < df["low"])
    if not bad.any():
        return df, df.iloc[0:0]

    return df.loc[~bad].reset_index(drop=True), df.loc[bad].reset_index(drop=True)
