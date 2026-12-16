"""盘后增量同步 QuantPilot 使用的腾讯财经日 K，历史库保持只读。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from math import isfinite
import sqlite3
import threading

import duckdb
import requests

from config.settings import DATA_DIR, DB_PATH, FETCH_WORKERS, classify_board

CACHE = DATA_DIR / "screen.sqlite3"
KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
DIRECTORY = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."
local = threading.local()


def init_cache():
    """将腾讯日线单独保存，防止混用不同来源的成交量和复权因子。"""
    with sqlite3.connect(CACHE) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS screen_stock(
                code TEXT PRIMARY KEY, name TEXT, exchange TEXT, board TEXT
            );
            CREATE TABLE IF NOT EXISTS tencent_daily(
                code TEXT, day TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, pc REAL,
                PRIMARY KEY(code, day)
            );
            CREATE INDEX IF NOT EXISTS tencent_day ON tencent_daily(day);
            CREATE TABLE IF NOT EXISTS tencent_sync(
                code TEXT PRIMARY KEY, checked TEXT, error TEXT
            );
        """)


def main_stocks():
    """按代码分页读取新浪 A 股名录，核对完整性后筛出沪深普通主板。"""
    codes = set()
    stocks = []
    with requests.Session() as session:
        count = session.get(DIRECTORY + "getHQNodeStockCount", params={"node": "hs_a"}, timeout=12)
        count.raise_for_status()
        total = int(count.json())
        for offset in range(0, total, 100):
            response = session.get(DIRECTORY + "getHQNodeData", params={
                "page": offset // 100 + 1, "num": 100, "sort": "symbol", "asc": 1,
                "node": "hs_a", "symbol": "", "_s_r_a": "page"
            }, timeout=12)
            response.raise_for_status()
            for row in response.json():
                code, name = row["code"], row["name"].strip()
                codes.add(code)
                exchange, board = classify_board(code)
                if board in ("SH_MAIN", "SZ_MAIN") and "ST" not in name.upper() and "退" not in name:
                    stocks.append((code, name, exchange.lower(), board))
    if len(codes) != total or not stocks:
        raise ValueError(f"新浪股票名录不完整，收到 {len(codes)} / {total} 只，请稍后重新更新")
    return stocks


def daily_data(symbol, size, adjust):
    """按腾讯接口请求指定股票的日线根数。none 为原价，qfq 为前复权。"""
    if not hasattr(local, "session"):
        local.session = requests.Session()
    response = local.session.get(f"{KLINE}?param={symbol},day,,,{size},{adjust}", timeout=(4, 10))
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != 0:
        raise ValueError(payload.get("msg") or "腾讯日线请求失败")
    return payload["data"][symbol]


def fetch(job):
    """用未复权价和除权参考昨收判板，沪深主板成交量从手换算为股。"""
    code, symbol, start, end, size, trading_days = job
    try:
        data = daily_data(symbol, size, "none")
        records = data["day"]
        quote = data.get("qt", {}).get(symbol, [])
        adjusted = None
        bars = []
        for previous, row in zip(records, records[1:]):
            day = row[0]
            # 停牌股按根数返回的日线可能早于本轮交易日窗口。
            if day not in trading_days or not start < day <= end:
                continue
            o, c, h, low, hands = map(float, row[1:6])
            if hands == 0:
                continue
            pc = float(previous[2])
            # 最新交易日直接使用腾讯返回的昨收，历史除权日取前复权的前一日收盘。
            if len(quote) > 30 and quote[30][:8] == day.replace("-", ""):
                pc = float(quote[4])
            elif any(isinstance(item, dict) and item.get("cqr") == day for item in row[6:]):
                if adjusted is None:
                    adjusted = {r[0]: float(r[2]) for r in daily_data(symbol, size, "qfq")["qfqday"]}
                # 后续现金分红会同步下调两日价格，利用当日差额还原事件时点的昨收。
                pc = round(adjusted[previous[0]] + c - adjusted[day], 2)
            if (not all(map(isfinite, (o, c, h, low, hands, pc))) or hands < 0 or pc <= 0
                    or not 0 < low <= min(o, c) <= max(o, c) <= h):
                raise ValueError(f"{day} 日线无效")
            bars.append((code, day, o, h, low, c, hands * 100, pc))
        if not bars or bars[-1][1] != end:
            return code, bars, "无当日行情或停牌"
        return code, bars, ""
    except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        return code, [], str(exc)[:180]


def update(progress):
    """按股票补齐已收盘交易日，事务完成后再发布本次数据。"""
    init_cache()
    now = datetime.now(timezone(timedelta(hours=8)))
    cutoff = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
    # 指数只用于确定已收盘交易日。首次同步最近 60 日，后续按股票补缺。
    index = daily_data("sh000001", 61, "none")["day"]
    days = [row[0] for row in index if row[0] <= cutoff.isoformat()][-60:]
    if len(days) < 30:
        raise ValueError("腾讯返回的交易日不足 30 天，请稍后重新更新")
    end = days[-1]
    trading_days = frozenset(days)
    base = ""
    if DB_PATH.is_file():
        with duckdb.connect(str(DB_PATH), read_only=True) as history:
            base = str(history.execute("SELECT max(trade_date) FROM stock_daily").fetchone()[0] or "")
    stocks = main_stocks()
    with sqlite3.connect(CACHE, timeout=15) as db, ThreadPoolExecutor(FETCH_WORKERS) as pool:
        last = dict(db.execute("SELECT code, max(day) FROM tencent_daily GROUP BY code"))
        jobs = []
        for code, _, exchange, _ in stocks:
            start = max(last.get(code, base), base)
            if start < end:
                # 多读两根日 K，覆盖前收及未收盘时可能返回的当日日线。
                size = sum(d > start for d in days) + 2
                jobs.append((code, exchange + code, start, end, size, trading_days))
        total = len(jobs)
        failed = 0
        first_error = ""
        progress(0, total, failed, end)
        for i, (code, bars, error) in enumerate(pool.map(fetch, jobs), 1):
            db.executemany("INSERT OR REPLACE INTO tencent_daily VALUES(?,?,?,?,?,?,?,?)", bars)
            db.execute("INSERT OR REPLACE INTO tencent_sync VALUES(?,?,?)", (code, end, error))
            failed += bool(error)
            if error and not first_error:
                first_error = error
            if i % 50 == 0:
                progress(i, total, failed, end)
        if total and failed == total and max(last.values(), default=base) < end:
            raise ValueError(f"未获取到 {end} 行情，首条错误为 {first_error}")
        db.execute("DELETE FROM screen_stock")
        db.executemany("INSERT INTO screen_stock VALUES(?,?,?,?)", stocks)
        db.commit()
        progress(total, total, failed, end)


if __name__ == "__main__":
    update(lambda *args: print(*args, flush=True))
