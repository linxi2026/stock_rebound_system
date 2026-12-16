"""存储层测试：幂等写入、schema 一致性、停牌区间写入。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import pytest

from data.database import store
from detection.limit_engine import compute_stock_daily

RAW = pd.DataFrame({
    "date": ["2024-01-02", "2024-01-03", "2024-01-04"],
    "open": [10.0, 10.2, 11.0], "high": [10.2, 11.22, 12.34],
    "low": [10.0, 10.1, 11.2], "close": [10.2, 11.22, 11.5],
    "volume": [1e6] * 3, "amount": [1e7] * 3, "turnover": [0.01] * 3,
})


@pytest.fixture()
def con(tmp_path):
    c = store.connect(tmp_path / "t.duckdb")
    store.init_schema(c)
    yield c
    c.close()


def _frame(code="600000"):
    return compute_stock_daily(RAW, code)


def test_write_is_idempotent(con):
    f = _frame()
    n1 = store.write_stock_daily(con, [f])
    n2 = store.write_stock_daily(con, [f])
    cnt = con.execute("SELECT count(*) FROM stock_daily").fetchone()[0]
    assert n1 == n2 == 3
    assert cnt == 3, "重复写入不得产生重复行"


def test_upsert_dim_and_calendar(con):
    store.upsert_dim_stock(con, pd.DataFrame([{
        "code": "600000", "name": "浦发银行", "exchange": "SH", "board": "SH_MAIN",
        "list_date": "1999-11-10", "is_st_now": False,
    }]))
    store.upsert_dim_stock(con, pd.DataFrame([{
        "code": "600000", "name": "浦发银行", "exchange": "SH", "board": "SH_MAIN",
        "list_date": "1999-11-10", "is_st_now": False, "industry_ths": "银行",
    }]))
    rows = con.execute("SELECT count(*), max(industry_ths) FROM dim_stock").fetchone()
    assert rows[0] == 1 and rows[1] == "银行", "dim 必须按 code upsert，不得重复"

    d1 = pd.Series(pd.to_datetime(["2024-01-02", "2024-01-03"]))
    d2 = pd.Series(pd.to_datetime(["2024-01-02", "2024-01-03", "2024-01-04"]))
    store.write_calendar(con, d1)
    n = store.write_calendar(con, d2)
    assert n == 3, "日历应整体替换，不累加"


def test_suspension_write(con):
    store.write_suspension(con, [("600000", pd.Timestamp("2024-02-01").date(),
                                  pd.Timestamp("2024-02-05").date(), 3)])
    store.write_suspension(con, [("600000", pd.Timestamp("2024-02-01").date(),
                                  pd.Timestamp("2024-02-05").date(), 3)])
    cnt = con.execute("SELECT count(*) FROM suspension_period").fetchone()[0]
    assert cnt == 1


def test_null_preclose_becomes_listing_window(con):
    """存储区间的首行若被当作普通行，会凭空产生「-100%」；引擎应标记为上市窗口。"""
    f = _frame()
    assert bool(f.iloc[0]["is_listing_window"])
    assert pd.isna(f.iloc[0]["pre_close"])
