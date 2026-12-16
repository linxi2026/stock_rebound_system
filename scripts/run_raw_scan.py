"""临时最小规则扫描（不是 P2/P3 模型，仅用于确认数据能不能支撑选股）。

规则刻意写得极简，只用到已经通过验收的 stock_daily 字段：
  条件1  最近 5 个交易日内出现过涨停，且涨停日不是最新交易日
  条件2  涨停后回调 1~3 个交易日
  条件3  回调期均量 / 涨停日量 < VOL_RATIO_MAX
  条件4  最新交易日最低价没有明显跌破回调期前段低点
  条件5  最新交易日未涨停、未跌停、未停牌
  排除    ST / 上市初期窗口 / 无涨跌幅限制日 / 停牌股

不带评分、不带胜率、不做形态归类。跑出来的东西只是"待人工看的原始清单"。

用法：
    python scripts/run_raw_scan.py                 # 扫最新交易日
    python scripts/run_raw_scan.py --date 2026-11-28
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb
import pandas as pd

from config.settings import DB_PATH

LOOKBACK_DAYS = 5      # 涨停需发生在最近 N 个交易日内
PULLBACK_MAX = 3       # 回调天数上限
VOL_RATIO_MAX = 0.75   # 回调均量 / 涨停日量
LOW_TOL = 0.01         # 低点容忍跌破幅度


SQL = f"""
WITH cal AS (
    SELECT DISTINCT trade_date FROM stock_daily WHERE trade_date <= DATE '{{asof}}'
),
asofd AS (SELECT max(trade_date) d FROM cal),
base AS (
    SELECT s.*,
           row_number() OVER (PARTITION BY s.stock_code ORDER BY s.trade_date DESC) rn
    FROM stock_daily s
    WHERE s.trade_date <= (SELECT d FROM asofd)
),
win AS (
    SELECT *,
           avg(close) OVER w5  AS ma5,
           avg(close) OVER w10 AS ma10,
           avg(close) OVER w20 AS ma20,
           count(*)   OVER w20 AS n20
    FROM base WHERE rn <= 21
    WINDOW
        w5  AS (PARTITION BY stock_code ORDER BY rn ROWS BETWEEN CURRENT ROW AND 4 FOLLOWING),
        w10 AS (PARTITION BY stock_code ORDER BY rn ROWS BETWEEN CURRENT ROW AND 9 FOLLOWING),
        w20 AS (PARTITION BY stock_code ORDER BY rn ROWS BETWEEN CURRENT ROW AND 19 FOLLOWING)
),
-- 最近一次涨停（不含最新交易日），且落在回调窗口内
lu AS (
    SELECT stock_code, rn AS lu_rn, trade_date AS lu_date,
           close AS lu_close, high AS lu_high, volume AS lu_vol
    FROM win
    WHERE is_limit_up AND rn BETWEEN 2 AND {PULLBACK_MAX + 1}
    QUALIFY row_number() OVER (PARTITION BY stock_code ORDER BY rn) = 1
),
pb AS (   -- 回调期（涨停日之后、最新交易日之前）的统计
    SELECT w.stock_code, lu.lu_rn, lu.lu_date, lu.lu_close, lu.lu_high, lu.lu_vol,
           avg(w.volume)      FILTER (WHERE w.rn < lu.lu_rn)             AS pb_vol,
           avg(w.volume)      FILTER (WHERE w.rn > 1 AND w.rn < lu.lu_rn) AS pb_vol_prev,
           min(w.low)         FILTER (WHERE w.rn > 1 AND w.rn < lu.lu_rn) AS pb_min_low_prev,
           max(w.amplitude)   FILTER (WHERE w.rn > 1 AND w.rn < lu.lu_rn) AS pb_max_amp,
           count(*)           FILTER (WHERE w.rn > 1 AND w.rn < lu.lu_rn) AS pb_days_prev
    FROM win w JOIN lu USING (stock_code)
    GROUP BY 1,2,3,4,5,6
),
today AS (SELECT * FROM win WHERE rn = 1)
SELECT
    t.stock_code                       AS 代码,
    d.name                             AS 名称,
    d.industry_ths                     AS 行业,
    p.lu_date                          AS 涨停日,
    p.lu_rn - 1                        AS 回调天数,
    round((p.lu_close - t.close) / p.lu_close * 100, 2)        AS 回撤pct,
    round(p.pb_vol / nullif(p.lu_vol, 0), 2)                   AS 回调量比,
    round(t.volume / nullif(p.lu_vol, 0), 2)                   AS 今日量比,
    CASE WHEN t.close > p.lu_close THEN '涨停收盘价上方' ELSE '已回落其下' END AS 状态,
    round(t.close_position, 2)                                 AS 收盘位置,
    round(t.amplitude * 100, 2)                                AS 今日振幅pct,
    round(p.pb_max_amp * 100, 2)                               AS 回调最大振幅pct,
    round(t.close, 2)                                          AS 收盘,
    round(t.ma5, 2)  AS ma5,
    round(t.ma10, 2) AS ma10,
    round(t.ma20, 2) AS ma20,
    CASE WHEN t.ma5  IS NOT NULL AND t.low <= t.ma5  * 0.995 THEN 'MA5'
         WHEN t.ma10 IS NOT NULL AND t.low <= t.ma10 * 0.995 THEN 'MA10'
         WHEN t.ma20 IS NOT NULL AND t.low <= t.ma20 * 0.995 THEN 'MA20'
         ELSE '-' END                                          AS 触及均线,
    round(t.low * 0.98, 2)                                     AS 风险位,
    round(p.lu_high, 2)                                        AS 启动需过
FROM today t
JOIN pb p USING (stock_code)
JOIN dim_stock d ON d.code = t.stock_code
WHERE t.trade_date = (SELECT d FROM asofd)
  AND NOT coalesce(t.is_limit_up, FALSE)
  AND NOT coalesce(t.is_limit_down, FALSE)
  AND NOT coalesce(t.is_listing_window, FALSE)
  AND NOT coalesce(t.is_no_limit_day, FALSE)
  AND NOT coalesce(d.is_st_now, FALSE)
  AND t.price_cap >= 0.095                      -- 排除 ST 5% 限制档
  AND p.pb_vol IS NOT NULL
  AND p.pb_vol / nullif(p.lu_vol, 0) < {VOL_RATIO_MAX}
  AND (p.pb_min_low_prev IS NULL OR t.low >= p.pb_min_low_prev * (1 - {LOW_TOL}))
  AND coalesce(t.n20, 0) >= 20
ORDER BY 状态 DESC, 回调天数, 回调量比
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="截止交易日（默认最新）")
    ap.add_argument("--csv", default=None)
    a = ap.parse_args()

    con = duckdb.connect(str(DB_PATH), read_only=True)
    asof = a.date or str(con.execute("SELECT max(trade_date) FROM stock_daily").fetchone()[0])
    df = con.execute(SQL.format(asof=asof)).fetchdf()
    con.close()

    print(f"截止交易日 {asof}  候选 {len(df)} 只\n")
    if len(df):
        print(df.to_string(index=False))
        print("\n回调天数分布:", df["回调天数"].value_counts().sort_index().to_dict())
        print("行业前五:", df["行业"].value_counts().head(5).to_dict())
    if a.csv:
        df.to_csv(a.csv, index=False, encoding="utf-8-sig")
        print("已写出", a.csv)


if __name__ == "__main__":
    main()
