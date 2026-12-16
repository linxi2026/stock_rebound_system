"""行业分类数据源（巨潮资讯）。

为什么用巨潮而不是东财/同花顺：
- 东财 board 接口本机被限流，不稳定；
- 同花顺成分股接口在 akshare 1.20.70 已移除；
- **巨潮返回带「变更日期」的行业历史**，可以还原任意历史日期的板块归属，
  这对「按板块统计历史涨停数」是必需的（东财/同花顺只给当前归属）。

口径：优先申银万国行业分类标准（A 股最通用的板块口径），无则用中证。
"""
from __future__ import annotations

import logging

import pandas as pd

from config.settings import classify_board

log = logging.getLogger(__name__)

STD_SW = "申银万国行业分类标准"
STD_CSI = "中证行业分类标准"
STD_CSRC = "证监会行业分类标准"

INDUSTRY_COLUMNS = ["stock_code", "std", "l1", "l2", "l3", "effective_date", "source"]


def fetch_industry_history(code6: str) -> pd.DataFrame:
    """单只股票的行业变更历史。失败返回空表（北交所部分股票无数据）。"""
    import akshare as ak

    code6 = str(code6).zfill(6)
    try:
        df = ak.stock_industry_change_cninfo(symbol=code6)
    except Exception as e:  # noqa: BLE001
        log.debug("行业获取失败 %s: %s", code6, e)
        return pd.DataFrame(columns=INDUSTRY_COLUMNS)

    if df is None or len(df) == 0 or "变更日期" not in df.columns:
        return pd.DataFrame(columns=INDUSTRY_COLUMNS)

    d = df.copy()
    for c in ("分类标准", "行业门类", "行业次类", "行业大类", "行业中类", "变更日期"):
        if c not in d.columns:
            d[c] = None

    out = pd.DataFrame({
        "stock_code": code6,
        "std": d["分类标准"].astype(str),
        "l1": d["行业门类"],
        "l2": d["行业次类"],
        "l3": d["行业中类"],
        "effective_date": pd.to_datetime(d["变更日期"], errors="coerce"),
    })
    out["source"] = "cninfo"
    out = out.dropna(subset=["effective_date"]).drop_duplicates(
        subset=["stock_code", "std", "effective_date"])
    return out[INDUSTRY_COLUMNS].sort_values("effective_date").reset_index(drop=True)


def pick_primary(hist: pd.DataFrame) -> tuple[str | None, str | None]:
    """从历史中挑出「当前生效」的行业与来源标准。"""
    if hist is None or len(hist) == 0:
        return None, None
    for std, tag in ((STD_SW, "sw"), (STD_CSI, "csi"), (STD_CSRC, "csrc")):
        sub = hist[hist["std"] == std]
        if len(sub):
            last = sub.iloc[-1]
            name = last["l2"] if isinstance(last["l2"], str) and last["l2"] else last["l1"]
            if name:
                return str(name), f"cninfo_{tag}"
    last = hist.iloc[-1]
    return (str(last["l2"] or last["l1"] or "") or None), "cninfo_other"


def symbol_supported(code6: str) -> bool:
    _, board = classify_board(code6)
    return board != "BSE"   # 北交所在巨潮行业接口上普遍无数据
