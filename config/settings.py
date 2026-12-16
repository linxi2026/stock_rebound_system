"""全局配置：路径、常量、板块与涨跌幅规则。

设计原则：
- 这里只放「口径」（交易所规则、路径、阈值分界），不放「策略参数」。
- 策略可调参数一律进 config/strategy_params.yaml，便于版本化与敏感性测试。
"""
from __future__ import annotations

from pathlib import Path

# ---------------------------------------------------------------- 路径
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "market.duckdb"
LOG_DIR = ROOT / "logs"
OUTPUT_DIR = ROOT / "output"
DOCS_DIR = ROOT / "docs"

for _d in (DATA_DIR, LOG_DIR, OUTPUT_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- 采集口径
# 存储起点：2015-01-01。
# 理由：2015 年股灾与 2016-01 熔断属于制度异常期，且 2014 年新股首日规则已定型；
# 更早的 1990s 无涨跌幅限制（T+0 时代），纳入会污染涨停统计。
HISTORY_START = "2015-01-01"

# 研究/回测默认窗口（规范 9.1：1/3/5 年）
BACKTEST_WINDOWS = {"1y": 1, "3y": 3, "5y": 5}

PRICE_TICK = 0.01          # 全 A 股最小价格变动单位（元）
_HALF_TICK = PRICE_TICK / 2

# 并发：新浪对单 IP 有软限流，8 线程实测稳定（20 只 1.1s）
FETCH_WORKERS = 6   # 实测 10 线程会让本机代理端口耗尽（WinError 10048），6 更稳
FETCH_RETRY = 3
FETCH_RETRY_BACKOFF = 1.5  # 秒，指数退避基数
FETCH_TIMEOUT = 30

# 写库批次：每 N 只股票 flush 一次，控制内存峰值
WRITE_BATCH_STOCKS = 120

# 除权校正：因子变化超过该相对阈值才视为除权除息日
CA_FACTOR_TOL = 0.002

# ---------------------------------------------------------------- 板块与涨跌幅
# board 取值：SH_MAIN / SZ_MAIN / CHINEXT / STAR / BSE / OTHER

CHINEXT_REFORM_DATE = "2020-08-24"   # 创业板注册制改革：10% → 20%，新股前 5 日不设限
BSE_START_DATE = "2021-11-15"        # 北交所开市
MAIN_REG_REFORM_DATE = "2023-02-17"  # 全面注册制：主板新股前 5 个交易日不设涨跌幅限制

CAP_MAIN = 0.10
CAP_ST = 0.05
CAP_CHINEXT = 0.20
CAP_STAR = 0.20
CAP_BSE = 0.30

# 上市初期涨跌幅特殊窗口（交易日数）
LISTING_WINDOW_DAYS = {
    "SH_MAIN": 1,   # 首日 44% 限制
    "SZ_MAIN": 1,
    "CHINEXT": 5,   # 上市前 5 个交易日无涨跌幅限制
    "STAR": 5,
    "BSE": 1,
    "OTHER": 1,
}


def classify_board(code6: str) -> tuple[str, str]:
    """由 6 位代码返回 (交易所, 板块)。"""
    c = str(code6).zfill(6)
    if c.startswith(("600", "601", "603", "605")):
        return "SH", "SH_MAIN"
    if c.startswith("688") or c.startswith("689"):
        return "SH", "STAR"
    if c.startswith(("000", "001", "002", "003")):
        return "SZ", "SZ_MAIN"
    if c.startswith(("300", "301")):
        return "SZ", "CHINEXT"
    if c.startswith(("8", "4", "92")):
        return "BJ", "BSE"
    if c.startswith(("900", "200")):  # B 股
        return ("SH" if c.startswith("900") else "SZ"), "OTHER"
    return "UNKNOWN", "OTHER"


def listing_window_days(board: str, list_date) -> int:
    """上市初期「无/特殊涨跌幅限制」的交易日数。

    制度演变（必须先看上市日再定窗口，不能按当前板块一刀切）：
    - 主板：2023-02-17 全面注册制起，新股前 5 个交易日不设涨跌幅限制；
      之前只有上市首日特殊（44% 涨幅限制）。
    - 创业板：2020-08-24 注册制改革起前 5 日不设限；之前仅首日 44%。
    - 科创板：2019-07-22 开板起即前 5 日不设限。
    - 北交所：仅上市首日不设限，次日起 30%。
    """
    import pandas as pd

    t = pd.Timestamp(list_date)
    if board == "STAR":
        return 5
    if board == "CHINEXT":
        return 5 if t >= pd.Timestamp(CHINEXT_REFORM_DATE) else 1
    if board in ("SH_MAIN", "SZ_MAIN"):
        return 5 if t >= pd.Timestamp(MAIN_REG_REFORM_DATE) else 1
    return 1


def price_cap(code6: str, ts, is_st: bool = False) -> float:
    """当日涨跌幅上限（小数）。ts 为 pandas.Timestamp 或 datetime.date。

    交易所规则：
    - 主板 10%，ST/*ST 5%
    - 创业板 20%（2020-08-24 起），此前 10%；创业板 ST 改革前后均为 20%/5%，
      因 ST 已在事件库口径外，这里只按非 ST 处理
    - 科创板 20%（ST 亦 20%）
    - 北交所 30%（ST 亦 30%）
    """
    import pandas as pd

    c = str(code6).zfill(6)
    _, board = classify_board(c)
    t = pd.Timestamp(ts)

    if board == "STAR":
        return CAP_STAR
    if board == "CHINEXT":
        return CAP_CHINEXT if t >= pd.Timestamp(CHINEXT_REFORM_DATE) else CAP_MAIN
    if board == "BSE":
        return CAP_BSE
    if board in ("SH_MAIN", "SZ_MAIN"):
        return CAP_ST if is_st else CAP_MAIN
    return CAP_MAIN


def is_b_share(code6: str) -> bool:
    return str(code6).zfill(6).startswith(("900", "200"))
