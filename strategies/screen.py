"""按交易日拼接历史库与日线缓存，计算反包前候选。"""
import sqlite3
from functools import lru_cache

import duckdb
import numpy as np
import pandas as pd
import yaml

from config.settings import CAP_MAIN, DB_PATH, ROOT
from data.loaders.screen_daily import CACHE
from detection.limit_engine import round_half_up
from strategies.rebound import evaluate

PARAMS = yaml.safe_load((ROOT / "config/strategy_params.yaml").read_text(encoding="utf-8"))
CFG = PARAMS["screen"]


def available_days():
    """合并实际缓存日期和可选的历史库日历，额外保留 29 天用于计算最早可选日。"""
    base, history = "", []
    if DB_PATH.is_file():
        with duckdb.connect(str(DB_PATH), read_only=True) as db:
            base = str(db.execute("SELECT max(trade_date) FROM stock_daily").fetchone()[0] or "")
            if base:
                history = db.execute("""SELECT trade_date FROM trade_calendar WHERE trade_date <= ?
                                     ORDER BY trade_date DESC LIMIT 155""", [base]).fetchall()
    with sqlite3.connect(CACHE) as extra:
        latest = extra.execute("""SELECT DISTINCT day FROM tencent_daily WHERE day>?
                                ORDER BY day DESC LIMIT 155""", (base,)).fetchall()
    return base, [str(d[0]) for d in (latest + history)[:155]]


def calendar():
    """2026-12-16 只列出至少有 25 个交易日可供计算的日期，首次使用返回空列表。"""
    _, days = available_days()
    return dict(days=days[:-24][:126])


@lru_cache(maxsize=6)
def scan(day):
    """按选定日期截断所有价格序列，仅扫描沪深普通主板的四种形态。"""
    base, days = available_days()
    start = days[min(days.index(day) + 29, len(days) - 1)]
    bars = pd.DataFrame()
    with sqlite3.connect(CACHE) as extra:
        stocks = pd.read_sql_query("SELECT code, name, exchange, board FROM screen_stock", extra)
        if base and (stocks.empty or start <= base):
            with duckdb.connect(str(DB_PATH), read_only=True) as db:
                db.execute("SET threads=4")
                if stocks.empty:
                    stocks = db.execute("""SELECT code, name, lower(exchange) AS exchange, board
                        FROM dim_stock WHERE board IN ('SH_MAIN','SZ_MAIN') AND NOT is_st_now
                        AND NOT regexp_matches(name, 'ST|退')""").df()
                if start <= base:
                    bars = db.execute("""SELECT stock_code AS code, trade_date AS day, open AS o, high AS h,
                        low AS l, close AS c, volume AS v, pre_close AS pc, is_limit_up AS zt,
                        is_broken_limit AS broken, is_no_limit_day OR is_listing_window AS special
                        FROM stock_daily WHERE trade_date BETWEEN ? AND ? AND volume>0 AND price_cap=?
                        AND stock_code IN (SELECT code FROM dim_stock WHERE board IN ('SH_MAIN','SZ_MAIN'))
                        """, [start, day, CAP_MAIN]).df()
        stocks = stocks.set_index("code")
        if day > base:
            recent = pd.read_sql_query("""SELECT code, day, o, h, l, c, v, pc FROM tencent_daily
                WHERE day>? AND day<=? AND day>=?""", extra, params=(base, day, str(start)))
            recent["day"] = pd.to_datetime(recent.day)
            bars = pd.concat([bars, recent], ignore_index=True) if not bars.empty else recent
    bars = bars[bars.code.isin(stocks.index)].sort_values(["code", "day"]).reset_index(drop=True)
    prev = bars.groupby("code").c.shift()
    if day > base:
        # 腾讯未复权日线配合当日参考昨收，按分四舍五入判定触板。
        new = bars.day > base if base else bars.day.notna()
        ceiling = round_half_up(bars.loc[new, "pc"] * (1 + CAP_MAIN))
        bars.loc[new, "zt"] = np.abs(bars.loc[new, "c"] - ceiling) < .005
        bars.loc[new, "broken"] = (bars.loc[new, "h"] >= ceiling - .005) & ~bars.loc[new, "zt"].astype(bool)
        bars.loc[new, "special"] = bars.loc[new, "c"] > ceiling + .005
    # 将除权前的 K 线折算到选择日价格，涨停标志仍沿用当时的未复权口径。
    ratios = (bars.pc / prev).fillna(1)
    adjustment = ratios.groupby(bars.code).transform("prod") / ratios.groupby(bars.code).cumprod()
    for column in ("o", "h", "l", "c", "pc"):
        bars[column] = round_half_up(bars[column] * adjustment)
    present = set(bars.loc[bars.day == day, "code"])
    counts = bars.groupby("code").size()
    eligible = present.intersection(counts[counts >= 25].index)
    recent = bars.loc[bars.code.isin(eligible)].groupby("code").tail(11)
    hit = recent.zt.eq(True) | recent.broken.eq(True)
    codes = set(recent.loc[hit, "code"]) - set(recent.loc[recent.special.eq(True), "code"])
    subset = bars.loc[bars.code.isin(codes), ["code", "day", "o", "h", "l", "c", "v", "pc", "zt", "broken"]].copy()
    subset["day"] = subset.day.dt.strftime("%Y-%m-%d")
    results = []
    for code, frame in subset.groupby("code"):
        item = evaluate(list(frame.itertuples(index=False)), CFG)
        if item:
            meta = stocks.loc[code]
            item.update(name=meta["name"], board=meta.board, exchange=meta.exchange)
            results.append(item)
    results.sort(key=lambda s: (-s["matches"][0]["score"], s["matches"][0]["shrink"], s["code"]))
    return dict(day=day, count=len(present), universe=len(stocks), missing=sorted(set(stocks.index)-present),
                eligible=len(eligible), rows=results, threshold=CFG["stable_score"],
                source="腾讯财经日线" if start > base else
                       ("本地历史库 + 腾讯财经日线" if day > base else "本地历史库"))
