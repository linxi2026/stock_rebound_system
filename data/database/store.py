"""DuckDB 存储层：建表、幂等写入、批次记录、质量日志。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd

from config.settings import DB_PATH

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

DAILY_COLUMNS = [
    "stock_code", "trade_date", "open", "high", "low", "close", "pre_close",
    "volume", "amount", "turnover", "adj_factor",
    "limit_up_price", "limit_down_price", "price_cap",
    "pct_chg", "amplitude", "close_position",
    "is_limit_up", "is_limit_down", "is_touch_limit", "is_broken_limit",
    "is_st_limit_suspect", "is_listing_window", "is_no_limit_day",
]


def connect(db_path: Path | str = DB_PATH, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(db_path), read_only=read_only)
    con.execute("SET threads=4")
    # DuckDB 默认 memory_limit 为物理内存的 80%，1500 万行场景留出余量给 pandas
    con.execute("SET memory_limit='4GB'")
    return con


def init_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(SCHEMA_PATH.read_text(encoding="utf-8"))


def write_stock_daily(con: duckdb.DuckDBPyConnection, frames: list[pd.DataFrame]) -> int:
    """批量写入日线：先按股票删除旧行，再插入，保证幂等可重跑。"""
    frames = [f for f in frames if f is not None and len(f)]
    if not frames:
        return 0
    df = pd.concat(frames, ignore_index=True)
    df = df[DAILY_COLUMNS].copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date
    codes = sorted(df["stock_code"].unique().tolist())

    cur = con.cursor()
    try:
        cur.register("_staging_daily", df)
        cur.execute("BEGIN TRANSACTION")
        try:
            cur.executemany("DELETE FROM stock_daily WHERE stock_code = ?", [[c] for c in codes])
            cur.execute(f"INSERT INTO stock_daily ({','.join(DAILY_COLUMNS)}, source) "
                        f"SELECT {','.join(DAILY_COLUMNS)}, 'sina' FROM _staging_daily")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        finally:
            cur.unregister("_staging_daily")
    finally:
        cur.close()
    return len(df)


def write_suspension(con: duckdb.DuckDBPyConnection, rows: list[tuple]) -> int:
    if not rows:
        return 0
    df = pd.DataFrame(rows, columns=["stock_code", "start_date", "end_date", "n_days"])
    df["start_date"] = pd.to_datetime(df["start_date"]).dt.date
    df["end_date"] = pd.to_datetime(df["end_date"]).dt.date
    codes = sorted(df["stock_code"].unique().tolist())
    cur = con.cursor()
    try:
        cur.register("_staging_susp", df)
        cur.execute("BEGIN TRANSACTION")
        try:
            cur.executemany("DELETE FROM suspension_period WHERE stock_code = ?", [[c] for c in codes])
            cur.execute("INSERT INTO suspension_period SELECT stock_code, start_date, end_date, n_days FROM _staging_susp")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
        finally:
            cur.unregister("_staging_susp")
    finally:
        cur.close()
    return len(df)


def upsert_dim_stock(con: duckdb.DuckDBPyConnection, df: pd.DataFrame) -> int:
    if df is None or len(df) == 0:
        return 0
    d = df.copy()
    d["updated_at"] = datetime.now()
    for c in ("list_date", "delist_date"):
        if c in d.columns:
            d[c] = pd.to_datetime(d[c], errors="coerce").dt.date
    cols = ["code", "name", "exchange", "board", "list_date", "delist_date",
            "is_st_now", "industry_ths", "industry_source", "updated_at"]
    for c in cols:
        if c not in d.columns:
            d[c] = None
    d = d[cols]
    cur = con.cursor()
    try:
        cur.register("_staging_dim", d)
        cur.execute("INSERT OR REPLACE INTO dim_stock SELECT * FROM _staging_dim")
        cur.unregister("_staging_dim")
    finally:
        cur.close()
    return len(d)


def write_calendar(con: duckdb.DuckDBPyConnection, dates: pd.Series) -> int:
    df = pd.DataFrame({"trade_date": pd.to_datetime(dates).dt.date})
    cur = con.cursor()
    try:
        cur.register("_staging_cal", df)
        cur.execute("BEGIN TRANSACTION")
        cur.execute("DELETE FROM trade_calendar")
        cur.execute("INSERT INTO trade_calendar SELECT trade_date FROM _staging_cal")
        cur.execute("COMMIT")
        n = cur.execute("SELECT count(*) FROM trade_calendar").fetchall()[0][0]
        cur.unregister("_staging_cal")
    finally:
        cur.close()
    return int(n)


def start_run(con: duckdb.DuckDBPyConnection, run_id: str, mode: str,
              history_start: str, params: dict, total: int) -> None:
    con.execute(
        "INSERT OR REPLACE INTO ingest_run (run_id, started_at, mode, history_start, "
        "n_stocks_total, status, params_json) VALUES (?,?,?,?,?,?,?)",
        [run_id, datetime.now(), mode, pd.Timestamp(history_start).date(), total, "running",
         json.dumps(params, ensure_ascii=False)],
    )


def finish_run(con: duckdb.DuckDBPyConnection, run_id: str, ok: int, fail: int,
               rows: int, factor_fallback: int, status: str = "success") -> None:
    con.execute(
        "UPDATE ingest_run SET finished_at=?, n_stocks_ok=?, n_stocks_fail=?, n_rows=?, "
        "n_factor_fallback=?, status=? WHERE run_id=?",
        [datetime.now(), ok, fail, rows, factor_fallback, status, run_id],
    )


def write_quality(con: duckdb.DuckDBPyConnection, run_id: str, rows: list[dict]) -> None:
    if not rows:
        return
    df = pd.DataFrame(rows)
    df["run_id"] = run_id
    df["checked_at"] = datetime.now()
    cols = ["run_id", "check_name", "severity", "metric_value", "threshold", "passed", "detail", "checked_at"]
    cur = con.cursor()
    try:
        cur.register("_staging_q", df[cols])
        cur.execute("INSERT INTO data_quality SELECT * FROM _staging_q")
        cur.unregister("_staging_q")
    finally:
        cur.close()
