"""全量/增量导入编排。

流程：
  股票列表 → 交易日历 → 并发拉取(日线 + 因子) → 计算事实表 → 分批幂等落库 → 停牌区间 → 批次记录

设计要点：
1. 先算后裁：用**全历史**计算前收盘与涨跌停价，再裁到 HISTORY_START 入库。
   否则存储区间的首行没有前收盘，会凭空多出一个「上市首日」。
2. 因子拉取失败不阻断：降级为 close.shift(1)，并计入 n_factor_fallback 以便质量报告量化。
3. 单只失败不阻断整体：记录失败清单，导入结束后报告。
"""
from __future__ import annotations

import argparse
import logging
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from config.settings import (
    DATA_DIR,
    FETCH_WORKERS,
    HISTORY_START,
    WRITE_BATCH_STOCKS,
    classify_board,
    is_b_share,
)
from data.cleaning.normalize import clean_ohlc
from data.database import store
from data.providers import sina
from detection.limit_engine import compute_stock_daily

log = logging.getLogger("ingest")


def setup_logging(log_dir: Path, tag: str) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.FileHandler(log_dir / f"ingest_{tag}.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers = [fh, sh]


def build_universe(include_bse: bool = True, only: list[str] | None = None) -> pd.DataFrame:
    lst = sina.fetch_stock_list()
    rows = []
    for _, r in lst.iterrows():
        code = r["code"]
        if is_b_share(code):
            continue
        exchange, board = classify_board(code)
        if board == "OTHER" or board == "UNKNOWN":
            continue
        if not include_bse and board == "BSE":
            continue
        rows.append({
            "code": code,
            "name": str(r["name"]).strip(),
            "exchange": exchange,
            "board": board,
            "is_st_now": ("ST" in str(r["name"]).upper()),
        })
    df = pd.DataFrame(rows)
    if only:
        df = df[df["code"].isin(only)]
    return df.reset_index(drop=True)


def find_suspensions(code: str, dates: pd.Series, cal_arr: np.ndarray) -> list[tuple]:
    """由个股交易日与全市场日历的差集推导停牌区间。"""
    if len(dates) < 2:
        return []
    idx = np.searchsorted(cal_arr, dates.values.astype("datetime64[D]"))
    idx = np.clip(idx, 0, len(cal_arr) - 1)
    # 校验落点确实是该交易日（个股日期应严格属于日历）
    hit = cal_arr[idx] == dates.values.astype("datetime64[D]")
    if not hit.all():
        idx = idx[hit]
        if len(idx) < 2:
            return []
    gaps = np.diff(idx)
    out = []
    for i, g in enumerate(gaps):
        if g > 1:
            start = cal_arr[idx[i] + 1]
            end = cal_arr[idx[i + 1] - 1]
            # 注意：datetime64[D].astype(datetime) 得到的是 datetime.date，不能再 .date()
            out.append((code, pd.Timestamp(start).date(), pd.Timestamp(end).date(), int(g - 1)))
    return out


def fetch_one(code: str, cal_arr: np.ndarray, keep_from: pd.Timestamp) -> dict:
    """单只股票：拉数 → 计算 → 截断。返回可直接落库的结果。"""
    t0 = time.time()
    try:
        raw = sina.fetch_daily(code, start="19900101")
        if raw.empty:
            return {"code": code, "ok": False, "err": "空数据", "rows": 0}
        raw, dirty = clean_ohlc(raw)
        if raw.empty:
            return {"code": code, "ok": False, "err": "清洗后为空", "rows": 0}
        fac = sina.fetch_factor(code)
        factor_fallback = fac.empty
        full = compute_stock_daily(raw, code, fac)
        if full.empty:
            return {"code": code, "ok": False, "err": "计算后为空", "rows": 0}

        sub = full[full["trade_date"] >= keep_from].copy()
        susp = find_suspensions(code, sub["trade_date"], cal_arr)
        return {
            "code": code,
            "ok": True,
            "frame": sub,
            "list_date": full["trade_date"].min().date(),
            "susp": susp,
            "factor_fallback": factor_fallback,
            "dirty": len(dirty),
            "secs": time.time() - t0,
        }
    except Exception as e:  # noqa: BLE001
        return {"code": code, "ok": False, "err": f"{type(e).__name__}: {e}",
                "trace": traceback.format_exc(limit=2), "rows": 0}


def run(mode: str = "full", only: list[str] | None = None, workers: int = FETCH_WORKERS,
        history_start: str = HISTORY_START, limit: int | None = None,
        include_bse: bool = True, dry_run: bool = False) -> dict:
    tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_id = f"{mode}_{tag}"
    setup_logging(Path(__file__).resolve().parents[2] / "logs", tag)

    log.info("=== 导入开始 run_id=%s mode=%s history_start=%s ===", run_id, mode, history_start)

    # 1) 交易日历
    cal = sina.fetch_trade_calendar()
    cal_arr = cal["trade_date"].values.astype("datetime64[D]")
    log.info("交易日历: %d 天 (%s ~ %s)", len(cal), cal["trade_date"].min().date(), cal["trade_date"].max().date())

    # 2) 股票池
    uni = build_universe(include_bse=include_bse, only=only)
    if limit:
        uni = uni.head(limit)
    log.info("股票池: %d 只（排除 B 股/未知板块）", len(uni))
    log.info("板块分布: %s", uni["board"].value_counts().to_dict())

    con = store.connect()
    store.init_schema(con)

    if mode == "missing":
        have = {r[0] for r in con.execute("SELECT DISTINCT stock_code FROM stock_daily").fetchall()}
        uni = uni[~uni["code"].isin(have)].reset_index(drop=True)
        log.info("补漏模式：待补 %d 只", len(uni))
    store.write_calendar(con, cal["trade_date"])
    store.start_run(con, run_id, mode, history_start,
                    {"workers": workers, "include_bse": include_bse, "limit": limit}, len(uni))

    keep_from = pd.Timestamp(history_start)

    ok = fail = rows = fallback = dirty_rows = 0
    fails: list[tuple[str, str]] = []
    susp_rows: list[tuple] = []
    dim_rows: list[dict] = []
    buf: list[pd.DataFrame] = []
    t_start = time.time()

    def flush() -> None:
        nonlocal rows, susp_rows, dim_rows
        if buf:
            rows += store.write_stock_daily(con, buf)
            buf.clear()
        if susp_rows:
            store.write_suspension(con, susp_rows)
            susp_rows = []
        if dim_rows:
            store.upsert_dim_stock(con, pd.DataFrame(dim_rows))
            dim_rows = []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(fetch_one, c, cal_arr, keep_from): c for c in uni["code"]}
        for i, fut in enumerate(as_completed(futs), 1):
            res = fut.result()
            if res["ok"]:
                ok += 1
                buf.append(res["frame"])
                susp_rows.extend(res["susp"])
                meta = uni.loc[uni["code"] == res["code"]].iloc[0]
                dim_rows.append({
                    "code": res["code"], "name": meta["name"], "exchange": meta["exchange"],
                    "board": meta["board"], "list_date": res["list_date"],
                    "is_st_now": bool(meta["is_st_now"]),
                    "industry_ths": None, "industry_source": None,
                })
                fallback += int(res["factor_fallback"])
                dirty_rows += int(res.get("dirty", 0))
            else:
                fail += 1
                fails.append((res["code"], res.get("err", "")))
                log.debug("失败 %s: %s", res["code"], res.get("err"))

            if i % WRITE_BATCH_STOCKS == 0:
                flush()
                el = time.time() - t_start
                eta = el / i * (len(uni) - i)
                log.info("进度 %d/%d  成功%d 失败%d 行数%d  已用%.0fs 预计剩余%.0fs",
                         i, len(uni), ok, fail, rows, el, eta)
    flush()

    dur = time.time() - t_start
    log.info("=== 导入完成: 成功 %d / 失败 %d / 行数 %d / 因子降级 %d / 零价脏行剔除 %d / 耗时 %.0fs ===",
             ok, fail, rows, fallback, dirty_rows, dur)
    log.info("（脏行剔除后对应交易日会表现为停牌缺口，属数据源缺失，不做插补）")
    if fails:
        log.warning("失败清单（前 20）: %s", fails[:20])

    if not dry_run:
        store.finish_run(con, run_id, ok, fail, rows, fallback,
                         status="success" if fail == 0 else "partial")
    con.close()
    return {"run_id": run_id, "ok": ok, "fail": fail, "rows": rows,
            "fallback": fallback, "secs": round(dur, 1), "fails": fails}


def main() -> None:
    ap = argparse.ArgumentParser(description="全市场日线导入")
    ap.add_argument("--mode", default="full", choices=["full", "incremental", "missing"])
    ap.add_argument("--workers", type=int, default=FETCH_WORKERS)
    ap.add_argument("--limit", type=int, default=None, help="只导前 N 只（调试用）")
    ap.add_argument("--codes", default=None, help="只导指定代码，逗号分隔")
    ap.add_argument("--history-start", default=HISTORY_START)
    ap.add_argument("--no-bse", action="store_true")
    args = ap.parse_args()

    only = [c.strip().zfill(6) for c in args.codes.split(",")] if args.codes else None
    res = run(mode=args.mode, only=only, workers=args.workers,
              history_start=args.history_start, limit=args.limit,
              include_bse=not args.no_bse)
    print(res)


if __name__ == "__main__":
    main()
