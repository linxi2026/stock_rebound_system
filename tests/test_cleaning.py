"""脏数据清洗测试：只剔除价格非正的无效行，零成交但价格合法的 K 线必须保留。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd

from data.cleaning.normalize import clean_ohlc


def test_drop_zero_price_row():
    df = pd.DataFrame({
        "date": ["2024-11-06", "2024-11-12"],
        "open": [0.0, 25.10], "high": [0.0, 25.10], "low": [0.0, 25.10],
        "close": [20.92, 25.10], "volume": [0.0, 899664.0],
    })
    clean, dirty = clean_ohlc(df)
    assert len(clean) == 1 and len(dirty) == 1
    assert clean.iloc[0]["close"] == 25.10


def test_keep_zero_volume_limit_bar():
    """一字板可能全天零成交，但价格合法 —— 不能当脏数据删。"""
    df = pd.DataFrame({
        "date": ["2024-11-06"], "open": [11.0], "high": [11.0], "low": [11.0],
        "close": [11.0], "volume": [0.0],
    })
    clean, dirty = clean_ohlc(df)
    assert len(clean) == 1 and len(dirty) == 0


def test_high_below_low_dropped():
    df = pd.DataFrame({
        "date": ["2024-11-06"], "open": [10.0], "high": [9.0], "low": [11.0],
        "close": [10.0], "volume": [100.0],
    })
    clean, dirty = clean_ohlc(df)
    assert len(clean) == 0 and len(dirty) == 1
