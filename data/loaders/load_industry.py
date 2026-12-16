"""行业归属加载：巨潮行业变更历史 → stock_industry + dim_stock 当前行业快照。

用法：python scripts/run_industry.py [--limit N]
注意：DuckDB 单写入者，必须在行情导入结束后运行。
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from config.settings import DB_PATH  # noqa: E402
from data.database import store  # noqa: E402
from data.providers import industry as ind  # noqa: E402

BATCH = 200


def write_industry(con, frames: list[pd.DataFrame]) -> int:
    frames = [f for f in frames if f is not None and len(f)]
    if not frames:
        return 0
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates(subset=["stock_code", "std", "effective_date"])
    codes = sorted(df["stock_code"].unique().tolist())
    cur = con.cursor()
    try:
        cur.register("_stg_ind", df)
        cur.execute("BEGIN TRANSACTION")
        try:
            cur.executemany("DELETE FROM stock_industry WHERE stock_code = ?", [[c] for c in codes])
            cur.execute("INSERT INTO stock_industry SELECT stock_code, std, l1, l2, l3, effective_date, source FROM _stg_ind")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        finally:
            cur.unregister("_stg_ind")
    finally:
        cur.close()
    return len(df)


def refresh_dim(con) -> int:
    """把每只股票「最新生效」的行业写回 dim_stock。"""
    cur = con.cursor()
    try:
        cur.execute("""
        CREATE OR REPLACE TEMP TABLE _latest_ind AS
        SELECT stock_code,
               arg_max(coalesce(l2, l1), effective_date) AS industry
        FROM stock_industry
        GROUP BY stock_code
        """)
        cur.execute("""
        UPDATE dim_stock SET industry_ths = (
            SELECT industry FROM _latest_ind i WHERE i.stock_code = dim_stock.code
        ), industry_source = 'cninfo_sw' WHERE code IN (SELECT stock_code FROM _latest_ind)
        """)
        n = cur.execute("SELECT count(*) FROM dim_stock WHERE industry_ths IS NOT NULL").fetchall()[0][0]
    finally:
        cur.close()
    return int(n)


def run(limit: int | None = None, workers: int = 8) -> dict:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    con = store.connect()
    codes = [r[0] for r in con.execute("SELECT code FROM dim_stock ORDER BY code").fetchall()]
    if limit:
        codes = codes[:limit]
    logging.info("行业加载: %d 只", len(codes))

    ok = fail = skip = 0
    buf: list[pd.DataFrame] = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(ind.fetch_industry_history, c): c for c in codes}
        for i, fut in enumerate(as_completed(futs), 1):
            c = futs[fut]
            try:
                h = fut.result()
            except Exception:  # noqa: BLE001
                h = None
            if h is None or len(h) == 0:
                skip += 1
            else:
                ok += 1
                buf.append(h)
            if i % BATCH == 0:
                write_industry(con, buf)
                buf.clear()
                logging.info("进度 %d/%d 有数据%d 无数据%d 已用%.0fs", i, len(codes), ok, skip, time.time() - t0)
    write_industry(con, buf)
    n = refresh_dim(con)
    dur = time.time() - t0
    con.close()
    logging.info("行业加载完成: 有数据 %d / 无数据 %d，dim 已填充 %d 只，耗时 %.0fs", ok, skip, n, dur)
    return {"ok": ok, "skip": skip, "dim_filled": n, "secs": round(dur, 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    print(run(limit=a.limit, workers=a.workers))


if __name__ == "__main__":
    main()
