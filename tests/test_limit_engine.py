"""涨停价引擎单元测试：规则、取整、除权校正、上市窗口、封板判定。

运行：pytest tests -q
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import pytest

from config.settings import classify_board, price_cap
from detection.limit_engine import compute_stock_daily, round_half_up


# ---------------------------------------------------------------- 板块识别
@pytest.mark.parametrize("code,board", [
    ("600519", "SH_MAIN"), ("601318", "SH_MAIN"), ("603030", "SH_MAIN"), ("605118", "SH_MAIN"),
    ("000001", "SZ_MAIN"), ("001979", "SZ_MAIN"), ("002197", "SZ_MAIN"), ("003816", "SZ_MAIN"),
    ("300750", "CHINEXT"), ("301029", "CHINEXT"),
    ("688111", "STAR"), ("689009", "STAR"),
    ("920985", "BSE"), ("830799", "BSE"), ("430047", "BSE"),
    ("900901", "OTHER"), ("200011", "OTHER"),
])
def test_classify_board(code, board):
    assert classify_board(code)[1] == board


# ---------------------------------------------------------------- 涨跌幅上限
def test_cap_by_board():
    assert price_cap("600519", "2024-01-02") == pytest.approx(0.10)
    assert price_cap("300750", "2024-01-02") == pytest.approx(0.20)
    assert price_cap("688111", "2024-01-02") == pytest.approx(0.20)
    assert price_cap("920985", "2024-01-02") == pytest.approx(0.30)
    assert price_cap("600519", "2024-01-02", is_st=True) == pytest.approx(0.05)


def test_chinext_reform_boundary():
    """创业板 2020-08-24 改革：之前 10%，当日及之后 20%。"""
    assert price_cap("300001", "2020-08-21") == pytest.approx(0.10)
    assert price_cap("300001", "2020-08-24") == pytest.approx(0.20)
    assert price_cap("300001", "2020-08-25") == pytest.approx(0.20)


# ---------------------------------------------------------------- 取整
def test_round_half_up_is_not_bankers():
    # numpy 默认 round 会把 5.555 → 5.55（银行家舍入），交易所口径应为 5.56
    assert round_half_up(5.555) == pytest.approx(5.56)
    assert round_half_up(2.675) == pytest.approx(2.68)
    assert round_half_up(10.967) == pytest.approx(10.97)


# ---------------------------------------------------------------- 合成样本
def _mk(dates, pre, hi=None, lo=None, cl=None, **kw):
    """用相对前收的价格序列构造日线：cl 为相对前收的涨跌幅。"""
    rows = []
    prev = pre
    for i, d in enumerate(dates):
        c = kw.get("closes", [None] * len(dates))[i]
        if c is None:
            c = prev * (1 + cl[i])
        h = kw.get("highs", [None] * len(dates))[i] or max(c, prev) * 1.0
        l = kw.get("lows", [None] * len(dates))[i] or min(c, prev) * 1.0
        rows.append({"date": d, "open": prev, "high": h, "low": l, "close": c,
                     "volume": 1e6, "amount": 1e7, "turnover": 0.01})
        prev = c
    return pd.DataFrame(rows)


def test_limit_up_detected_and_broken_limit():
    """两天：第二天 10% 封板，第三天冲板未封（炸板）。"""
    df = pd.DataFrame({
        "date": ["2024-01-02", "2024-01-03", "2024-01-04"],
        "open": [10.00, 10.20, 11.00],
        "high": [10.20, 11.22, 12.34],   # 11.22 = 10.20*1.1 涨停价；12.34 摸到 11.22*1.1 但未封
        "low":  [10.00, 10.10, 11.20],
        "close": [10.20, 11.22, 11.50],
        "volume": [1e6] * 3, "amount": [1e7] * 3, "turnover": [0.01] * 3,
    })
    out = compute_stock_daily(df, "600000")
    assert out.loc[1, "is_limit_up"] and out.loc[1, "is_touch_limit"]
    assert out.loc[1, "limit_up_price"] == pytest.approx(11.22)
    assert not out.loc[2, "is_limit_up"]
    assert out.loc[2, "is_touch_limit"] and out.loc[2, "is_broken_limit"]
    assert out.loc[0, "is_listing_window"]  # 首行无前收


def test_low_price_stock_not_false_positive():
    """低价股 9.8% 收盘不得判为涨停（价格相等判定的意义）。"""
    df = pd.DataFrame({
        "date": ["2024-01-02", "2024-01-03"],
        "open": [3.00, 3.00], "high": [3.00, 3.30], "low": [3.00, 3.00],
        "close": [3.00, 3.294],           # +9.8%，未达 3.30 涨停价
        "volume": [1e6] * 2, "amount": [1e7] * 2, "turnover": [0.01] * 2,
    })
    out = compute_stock_daily(df, "600000")
    assert out.loc[1, "limit_up_price"] == pytest.approx(3.30)
    assert not bool(out.loc[1, "is_limit_up"])       # 收 3.294 < 3.30，不是涨停
    assert bool(out.loc[1, "is_broken_limit"])       # 盘中摸过 3.30 → 炸板


def test_ex_dividend_adjustment_prevents_fake_crash():
    """10 送 10：未校正前收会让 -50% 变假跌停；因子校正后应接近 0%。"""
    df = pd.DataFrame({
        "date": ["2024-01-02", "2024-01-03"],
        "open": [20.00, 10.00], "high": [20.00, 10.20], "low": [20.00, 9.90],
        "close": [20.00, 10.05],
        "volume": [1e6] * 2, "amount": [1e7] * 2, "turnover": [0.01] * 2,
    })
    factor = pd.DataFrame({"date": ["1900-01-01", "2024-01-03"], "qfq_factor": [2.0, 1.0]})
    out = compute_stock_daily(df, "600000", factor)
    assert out.loc[1, "pre_close"] == pytest.approx(10.0, abs=1e-6)
    assert out.loc[1, "pct_chg"] == pytest.approx(0.005, abs=1e-4)
    assert not out.loc[1, "is_limit_down"]

    # 不做校正时：pre_close = 20 → pct = -49.75%，会被误判为跌停
    out_raw = compute_stock_daily(df, "600000", None)
    assert out_raw.loc[1, "pct_chg"] < -0.4


def test_bse_cap_30pct():
    df = pd.DataFrame({
        "date": ["2024-01-02", "2024-01-03"],
        "open": [10.0, 10.0], "high": [10.0, 13.0], "low": [10.0, 10.0],
        "close": [10.0, 13.0],
        "volume": [1e6] * 2, "amount": [1e7] * 2, "turnover": [0.01] * 2,
    })
    out = compute_stock_daily(df, "920985")
    assert out.loc[1, "limit_up_price"] == pytest.approx(13.0)
    assert bool(out.loc[1, "is_limit_up"])


def test_star_cap_20pct_and_listing_window():
    dates = pd.bdate_range("2024-01-02", periods=7)
    closes = [10.0, 12.0, 14.4, 17.28, 20.74, 22.81, 25.09]  # 前 4 日 +20%
    df = pd.DataFrame({
        "date": dates, "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": [1e6] * 7, "amount": [1e7] * 7, "turnover": [0.01] * 7,
    })
    out = compute_stock_daily(df, "688111")
    assert out["is_listing_window"].tolist()[:6] == [True] * 5 + [False]
    # 第 6 个交易日（index 5）已出窗口，涨幅 10% 不是涨停
    assert not bool(out.loc[5, "is_limit_up"])


def test_st_suspect_flag():
    """主板收盘恰为 +5% 整分价 → 标记疑似 ST 期封板，但不算 10% 涨停。"""
    df = pd.DataFrame({
        "date": ["2024-01-02", "2024-01-03"],
        "open": [10.0, 10.4], "high": [10.0, 10.50], "low": [10.0, 10.3],
        "close": [10.0, 10.50],
        "volume": [1e6] * 2, "amount": [1e7] * 2, "turnover": [0.01] * 2,
    })
    out = compute_stock_daily(df, "600000")
    assert bool(out.loc[1, "is_st_limit_suspect"])
    assert not bool(out.loc[1, "is_limit_up"])


def test_output_schema_stable():
    df = pd.DataFrame({
        "date": ["2024-01-02"], "open": [10.0], "high": [10.0], "low": [10.0],
        "close": [10.0], "volume": [1e6], "amount": [1e7], "turnover": [0.01],
    })
    out = compute_stock_daily(df, "600000")
    assert list(out.columns) == [
        "stock_code", "trade_date", "open", "high", "low", "close", "pre_close",
        "volume", "amount", "turnover", "adj_factor",
        "limit_up_price", "limit_down_price", "price_cap",
        "pct_chg", "amplitude", "close_position",
        "is_limit_up", "is_limit_down", "is_touch_limit", "is_broken_limit",
        "is_st_limit_suspect", "is_listing_window", "is_no_limit_day",
    ]


# ---------------------------------------------------------------- 上市初期制度
def test_listing_window_by_regime():
    from config.settings import listing_window_days
    # 主板：2023-02-17 全面注册制起前 5 日不设涨跌幅限制，之前仅首日
    assert listing_window_days("SH_MAIN", "2023-03-01") == 5
    assert listing_window_days("SZ_MAIN", "2026-08-04") == 5
    assert listing_window_days("SH_MAIN", "2020-05-01") == 1
    # 创业板：2020-08-24 改革起 5 日，之前 1 日
    assert listing_window_days("CHINEXT", "2020-08-24") == 5
    assert listing_window_days("CHINEXT", "2020-08-21") == 1
    # 科创板恒为 5 日；北交所仅首日
    assert listing_window_days("STAR", "2019-08-01") == 5
    assert listing_window_days("BSE", "2022-01-04") == 1


def test_main_board_new_listing_no_limit_5_days():
    """主板新股前 5 日：+12% 不应被当成越界，且不计入涨停事件。"""
    dates = pd.bdate_range("2026-08-04", periods=8)
    closes = [208.01, 199.91, 176.81, 198.29, 180.10, 169.09, 170.70, 172.00]
    df = pd.DataFrame({
        "date": dates, "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": [1e6] * 8, "amount": [1e7] * 8, "turnover": [0.01] * 8,
    })
    out = compute_stock_daily(df, "001232")   # 深主板，2026 上市
    assert out["is_listing_window"].tolist()[:6] == [True] * 5 + [False]
    win = out[out["is_listing_window"] & out["limit_up_price"].notna()]
    assert len(win) and bool(win["is_limit_up"].sum() == 0)


def test_preclose_rounded_to_cent():
    """前收盘必须按分取整：19.559 → 19.56，涨停价 21.52（而非 21.51）。"""
    df = pd.DataFrame({
        "date": ["2026-06-01", "2026-06-02"],
        "open": [19.30, 21.00], "high": [19.40, 21.52], "low": [19.20, 21.00],
        "close": [19.30, 21.52],
        "volume": [1e6] * 2, "amount": [1e7] * 2, "turnover": [0.01] * 2,
    })
    factor = pd.DataFrame({"date": ["1900-01-01", "2026-06-02"], "qfq_factor": [1.0, 1.0134]})
    out = compute_stock_daily(df, "601137", factor)
    assert out.loc[1, "pre_close"] == pytest.approx(19.56)
    assert out.loc[1, "limit_up_price"] == pytest.approx(21.52)


def test_no_limit_day_flagged():
    """恢复上市首日无涨跌幅限制（盐湖股份 2021-08-10 +306%），必须显式标记且不计涨停。"""
    df = pd.DataFrame({
        "date": ["2021-08-09", "2021-08-10"],
        "open": [8.84, 30.00], "high": [8.84, 35.90], "low": [8.84, 29.50],
        "close": [8.84, 35.90],
        "volume": [1e6, 5e7], "amount": [1e7, 1e9], "turnover": [0.01, 0.3],
    })
    out = compute_stock_daily(df, "000792")
    assert bool(out.loc[1, "is_no_limit_day"])
    assert not bool(out.loc[1, "is_limit_up"]) and not bool(out.loc[1, "is_broken_limit"])
