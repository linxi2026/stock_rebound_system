"""涨跌停价与封板判定引擎（纯函数，无 IO）。

规范对应：2.1 涨停价口径、2.2 基础指标、4.1 板块规则。

三条不可妥协的口径：
1. 涨停价必须由「交易所口径前收盘价」算出，不能用未校正的 close.shift(1)（除权日会错）。
2. 价格取整用四舍五入（ROUND_HALF_UP），不是 numpy 默认的 banker's rounding。
3. 涨停判定用「价格相等」而非「涨幅接近」，否则低价股 9.8% 的收盘会被误判为涨停。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from config.settings import (
    CA_FACTOR_TOL,
    PRICE_TICK,
    classify_board,
    listing_window_days,
    price_cap,
)

_HALF_TICK = PRICE_TICK / 2
_EPS = 1e-9

OUTPUT_COLUMNS = [
    "stock_code", "trade_date", "open", "high", "low", "close", "pre_close",
    "volume", "amount", "turnover", "adj_factor",
    "limit_up_price", "limit_down_price", "price_cap",
    "pct_chg", "amplitude", "close_position",
    "is_limit_up", "is_limit_down", "is_touch_limit", "is_broken_limit",
    "is_st_limit_suspect", "is_listing_window", "is_no_limit_day",
]


def round_half_up(x: np.ndarray | pd.Series | float, ndigits: int = 2):
    """四舍五入到 ndigits 位（交易所口径）。NaN 原样保留。"""
    f = 10 ** ndigits
    arr = np.asarray(x, dtype="float64")
    out = np.floor(arr * f + 0.5 + _EPS) / f
    return out


def align_factor(raw: pd.DataFrame, factor: pd.DataFrame) -> pd.Series:
    """把阶梯式前复权因子按日期对齐到每个交易日。

    新浪 qfq-factor 返回的是「每次除权除息一个值」的稀疏序列（最新为 1.0），
    需要 asof 前向对齐：某日因子 = 日期 <= 该日的最近一个因子值。
    """
    if factor is None or len(factor) == 0:
        return pd.Series(np.nan, index=raw.index)

    f = factor.copy()
    f["date"] = pd.to_datetime(f["date"]).astype("datetime64[ns]")
    val_col = "qfq_factor" if "qfq_factor" in f.columns else f.columns[-1]
    f["factor"] = pd.to_numeric(f[val_col], errors="coerce")
    f = f.dropna(subset=["factor"]).sort_values("date")[["date", "factor"]]

    left = pd.DataFrame({"date": pd.to_datetime(raw["date"]).astype("datetime64[ns]")}).sort_values("date")
    merged = pd.merge_asof(left, f, on="date", direction="backward")
    merged = merged.set_index(left.index).sort_index()
    return merged["factor"].ffill().bfill()


def compute_stock_daily(raw: pd.DataFrame, code6: str, factor: pd.DataFrame | None = None) -> pd.DataFrame:
    """单只股票日线 → 事实表行（含涨跌停价与封板标记）。

    参数
    ----
    raw    : 含 date/open/high/low/close/volume/amount/turnover 的未复权日线（任意顺序）
    code6  : 6 位代码
    factor : 前复权因子序列（date, qfq_factor），可为 None（则退化为 close.shift(1)）
    """
    code6 = str(code6).zfill(6)
    _, board = classify_board(code6)

    df = raw.copy()
    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[ns]")
    for c in ("open", "high", "low", "close", "volume", "amount", "turnover"):
        if c not in df.columns:
            df[c] = np.nan
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)
    df = df[df["close"] > 0]
    if df.empty:
        return pd.DataFrame(columns=OUTPUT_COLUMNS)

    # ---- 复权因子与交易所口径前收盘 ----
    if factor is not None and len(factor) > 0:
        fac = align_factor(df, factor)
    else:
        fac = pd.Series(1.0, index=df.index)
    df["adj_factor"] = fac.values

    raw_pre = df["close"].shift(1)
    ratio = df["adj_factor"] / df["adj_factor"].shift(1)
    pre_close = raw_pre * ratio
    # 首行无前收；因子缺失/异常时回退原始前收，并保持 ratio 有效
    pre_close = pre_close.where(pre_close.notna() & (pre_close > 0), raw_pre)
    pre_close = pre_close.where(raw_pre.notna(), np.nan)
    # 前收盘价在交易所口径下恒为 2 位小数（除权参考价也按分取整）。
    # 不取整会让 pre*1.1 落在 6.945 这类值上，进而把真实涨停价算低一个价位。
    df["pre_close"] = round_half_up(pre_close.values)

    # ---- 涨跌幅上限（逐日） ----
    caps = np.array([price_cap(code6, t) for t in df["date"]], dtype="float64")
    df["price_cap"] = caps

    df["limit_up_price"] = round_half_up(df["pre_close"].values * (1 + caps))
    df["limit_down_price"] = round_half_up(df["pre_close"].values * (1 - caps))

    # ---- 基础指标 ----
    pc = df["pre_close"].values
    with np.errstate(divide="ignore", invalid="ignore"):
        df["pct_chg"] = df["close"].values / pc - 1
        df["amplitude"] = (df["high"].values - df["low"].values) / pc
        rng = np.maximum(df["high"].values - df["low"].values, PRICE_TICK)
        df["close_position"] = np.clip((df["close"].values - df["low"].values) / rng, 0, 1)

    # ---- 封板判定 ----
    lim_up = df["limit_up_price"].values
    lim_dn = df["limit_down_price"].values
    close = df["close"].values
    high = df["high"].values
    valid = np.isfinite(lim_up) & np.isfinite(lim_dn)

    is_limit_up = valid & (np.abs(close - lim_up) <= _HALF_TICK + _EPS)
    touch = valid & (high >= lim_up - _HALF_TICK - _EPS)
    df["is_limit_up"] = is_limit_up
    df["is_touch_limit"] = touch
    df["is_broken_limit"] = touch & ~is_limit_up
    df["is_limit_down"] = valid & (np.abs(close - lim_dn) <= _HALF_TICK + _EPS)

    # 疑似 ST 期（5% 上限）封板：主板、收盘恰为 pre*1.05 的整分价，且未达 10% 涨停价
    if board in ("SH_MAIN", "SZ_MAIN"):
        lim5 = round_half_up(pc * (1 + 0.05))
        df["is_st_limit_suspect"] = (
            np.isfinite(lim5)
            & (np.abs(close - lim5) <= _HALF_TICK + _EPS)
            & ~is_limit_up
        )
    else:
        df["is_st_limit_suspect"] = False

    # ---- 无涨跌幅限制日（恢复上市首日、重新上市、早期股转报价异常）----
    # 判据：涨幅超过本板块上限 5 个百分点以上，在正常连续竞价下不可能出现。
    # 这类日子既不参与涨停统计，也不参与形态/回撤计算，但保留原始价格可查。
    df["is_no_limit_day"] = (
        np.isfinite(df["pct_chg"].values)
        & (df["pct_chg"].values > caps + 0.05)
    )
    df.loc[df["is_no_limit_day"], ["is_limit_up", "is_touch_limit", "is_broken_limit", "is_st_limit_suspect"]] = False

    # ---- 上市初期窗口（按上市日对应的制度确定）----
    list_date = df["date"].iloc[0]
    n_win = listing_window_days(board, list_date)
    df["is_listing_window"] = np.arange(len(df)) < n_win

    # 首行 pre_close 缺失 → 无涨跌停价，标记为上市窗口（等价处理）
    df.loc[df["pre_close"].isna(), "is_listing_window"] = True

    df["stock_code"] = code6
    df = df.rename(columns={"date": "trade_date"})
    for c in ("is_limit_up", "is_touch_limit", "is_broken_limit", "is_st_limit_suspect",
              "is_listing_window", "is_no_limit_day", "is_limit_down"):
        df[c] = df[c].astype(bool)

    return df[OUTPUT_COLUMNS]
