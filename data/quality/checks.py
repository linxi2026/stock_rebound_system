"""数据质量验收（规范第十三部分第一阶段的关卡）。

8 项检查，BLOCKER 未通过 → 退出码非 0，禁止进入第二阶段。
每项检查都给出「指标值 / 阈值 / 明细」，可追溯、可复现。
"""
from __future__ import annotations

import duckdb

BLOCKER = "BLOCKER"
WARN = "WARN"


def _scalar(con: duckdb.DuckDBPyConnection, sql: str):
    r = con.execute(sql).fetchone()
    return r[0] if r else None


def run_checks(con: duckdb.DuckDBPyConnection, history_start: str = "2015-01-01") -> list[dict]:
    out: list[dict] = []

    def add(name, severity, value, threshold, passed, detail):
        out.append({
            "check_name": name, "severity": severity,
            "metric_value": None if value is None else float(value),
            "threshold": None if threshold is None else float(threshold),
            "passed": bool(passed), "detail": detail,
        })

    # ---- Q1 涨停价反证：收盘价不得超过规则算出的涨停价（上市窗口除外）----
    # 注意不能用「涨幅 > cap + 0.4pp」当判据：低价股涨停价向上取整到分后，
    # 实际涨幅天然超过 cap（0.86 → 0.95 即 +10.47%）。真正的反证是价格越界。
    tot = _scalar(con, "SELECT count(*) FROM stock_daily WHERE NOT is_listing_window "
                       "AND NOT coalesce(is_no_limit_day, FALSE)")
    over = _scalar(con, f"""
        SELECT count(*) FROM stock_daily
        WHERE NOT is_listing_window AND NOT coalesce(is_no_limit_day, FALSE)
          AND limit_up_price IS NOT NULL
          AND close > limit_up_price + 0.005
          AND trade_date >= DATE '{history_start}'""")
    ratio = (over / tot) if tot else 1.0
    add("Q1_收盘越涨停价占比", BLOCKER, ratio, 0.0001, ratio <= 0.0001,
        f"{over}/{tot} 个股票日收盘价高于规则涨停价（规则漏判/除权未校正会在此暴露）")

    # ---- Q2 涨停日封板一致性：涨停日 close 应等于 high ----
    lu = _scalar(con, "SELECT count(*) FROM stock_daily WHERE is_limit_up AND NOT is_listing_window")
    sealed = _scalar(con, """
        SELECT count(*) FROM stock_daily
        WHERE is_limit_up AND NOT is_listing_window AND close >= high - 0.005""")
    sr = (sealed / lu) if lu else 0.0
    add("Q2_涨停封板一致性", BLOCKER, sr, 0.995, sr >= 0.995,
        f"{sealed}/{lu} 个涨停日收盘等于最高价（应恒为 1.0；低于 1 说明涨停价算错）")

    # ---- Q3 涨停价偏差（99 分位）----
    dev = _scalar(con, """
        SELECT quantile_cont(abs(close - limit_up_price), 0.99) FROM stock_daily
        WHERE is_limit_up AND NOT is_listing_window""")
    dev = dev or 0.0
    add("Q3_理论涨停价偏差p99", BLOCKER, dev, 0.011, dev <= 0.011,
        f"涨停日 |收盘-理论涨停价| 的 99 分位 = {dev:.4f} 元（≤1 个最小变动单位）")

    # ---- Q4 价格逻辑违法 ----
    bad_ohlc = _scalar(con, """
        SELECT count(*) FROM stock_daily
        WHERE high < low OR high < open - 1e-9 OR high < close - 1e-9
           OR low > open + 1e-9 OR low > close + 1e-9 OR open <= 0 OR close <= 0""")
    add("Q4_OHLC逻辑违规", BLOCKER, bad_ohlc, 0, bad_ohlc == 0, f"{bad_ohlc} 行违反 low<=min(o,c)<=max(o,c)<=high")

    # ---- Q5 主键重复 / 负量 ----
    dup = _scalar(con, """
        SELECT count(*) FROM (
            SELECT stock_code, trade_date, count(*) c FROM stock_daily
            GROUP BY 1,2 HAVING count(*) > 1)""")
    neg = _scalar(con, "SELECT count(*) FROM stock_daily WHERE volume < 0 OR amount < 0")
    add("Q5_重复主键与负值", BLOCKER, (dup or 0) + (neg or 0), 0, (dup or 0) + (neg or 0) == 0,
        f"重复主键 {dup} 组，负量/负额 {neg} 行")

    # ---- Q6 交易日历一致性 ----
    n_all = _scalar(con, "SELECT count(*) FROM stock_daily")
    n_bad = _scalar(con, """
        SELECT count(*) FROM stock_daily d
        LEFT JOIN trade_calendar c ON d.trade_date = c.trade_date
        WHERE c.trade_date IS NULL""")
    cons = 1 - (n_bad / n_all) if n_all else 0.0
    add("Q6_日期属于交易日历", BLOCKER, cons, 0.9999, cons >= 0.9999,
        f"{n_bad}/{n_all} 行的交易日不在全市场日历中（数据源口径冲突）")

    # ---- Q7 覆盖度：近 5 年每日有行情的股票数中位数 ----
    med = _scalar(con, """
        SELECT median(n) FROM (
            SELECT trade_date, count(DISTINCT stock_code) n FROM stock_daily
            WHERE trade_date >= (SELECT max(trade_date) FROM stock_daily) - INTERVAL 5 YEAR
            GROUP BY 1)""")
    med = med or 0
    add("Q7_日均覆盖股票数中位数", WARN, med, 4500, med >= 4500,
        f"近 5 年每个交易日有行情的股票数中位数为 {int(med)}（正常应在 4800~5400）")

    # ---- Q8 停牌：近 5 年存在超长停牌（>60 交易日）的股票占比 ----
    # 2015~2018 年重组停牌潮属制度历史，不反映当前可回测性，故只统计研究窗口内。
    longest = _scalar(con, "SELECT coalesce(max(n_days),0) FROM suspension_period")
    n_all_stock = _scalar(con, "SELECT count(DISTINCT stock_code) FROM stock_daily") or 1
    n_long = _scalar(con, """
        SELECT count(DISTINCT stock_code) FROM suspension_period
        WHERE n_days > 60 AND start_date >= (SELECT max(trade_date) FROM stock_daily) - INTERVAL 5 YEAR""") or 0
    ratio_long = n_long / n_all_stock
    add("Q8_近5年超长停牌占比", WARN, ratio_long, 0.05, ratio_long <= 0.05,
        f"全历史最长连续停牌 {int(longest or 0)} 个交易日；近 5 年停牌超 60 天的股票 {n_long} 只"
        f"（占 {ratio_long*100:.1f}%，回测需按停牌剔除）")

    # ---- Q9 無涨跌幅限制日（恢复上市/首日/股转异常）占比 ----
    n_nolim = _scalar(con, "SELECT count(*) FROM stock_daily WHERE coalesce(is_no_limit_day,FALSE)") or 0
    ratio_nolim = n_nolim / n_all if n_all else 0
    add("Q9_无涨跌幅限制日占比", WARN, ratio_nolim, 0.001, ratio_nolim <= 0.001,
        f"{n_nolim} 行被标记为无涨跌幅限制日（恢复上市首日/上市首日/早期股转异常），"
        f"占 {ratio_nolim*100:.4f}%；这些行已排除在涨停与形态统计之外")

    return out


def summarize(results: list[dict]) -> tuple[bool, str]:
    blockers = [r for r in results if r["severity"] == BLOCKER]
    failed_b = [r for r in blockers if not r["passed"]]
    warns = [r for r in results if r["severity"] == WARN and not r["passed"]]
    if failed_b:
        verdict = f"BLOCKED：{len(failed_b)} 项 BLOCKER 未通过，禁止进入第二阶段。"
    elif warns:
        verdict = f"PASS（含 {len(warns)} 项警告）：数据层可用，警告项需在报告中记录。"
    else:
        verdict = "PASS：全部检查通过。"
    return (not failed_b), verdict
