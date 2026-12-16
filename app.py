"""本机反包前选股工作台。运行 python app.py 后访问 http://127.0.0.1:8765。"""
from pathlib import Path
from threading import Lock, Thread, Timer
from contextlib import asynccontextmanager
import logging
import webbrowser
import sys
import socket

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

from data.loaders.screen_daily import init_cache, update
from strategies.screen import calendar, scan

URL = "http://127.0.0.1:8765"


@asynccontextmanager
async def lifespan(application):
    """启动时准备本地缓存，启动器打开工作台。"""
    init_cache()
    if "--open" in sys.argv:
        Timer(1, webbrowser.open, args=(URL,)).start()
    yield


app = FastAPI(title="拾势 · 反包前选股", lifespan=lifespan)
lock = Lock()
state = dict(running=False, error="", done=0, total=0, failed=0)


@app.get("/api/calendar")
def dates():
    """2026-12-16 列出可筛选的盘后交易日，首次安装返回空列表。"""
    return calendar()


@app.get("/api/screen")
def screen(day: str):
    """2026-12-16 按选股日 day（YYYY-MM-DD）返回四种主板盘后候选。"""
    if day not in calendar()["days"]:
        raise HTTPException(400, "该交易日暂无可用数据")
    return scan(day)


def sync_daily():
    """后台补齐缺失日线，完成后重新计算选股缓存。"""
    def progress(done, total, failed, day):
        """报告当前交易日的已处理数量、任务总数与未更新数量。"""
        state.update(done=done, total=total, failed=failed, day=day)
    try:
        update(progress)
    except Exception as exc:
        logging.exception("更新行情失败")
        state["error"] = str(exc)
    finally:
        scan.cache_clear()
        state["running"] = False


@app.post("/api/update")
def start_update():
    """2026-12-16 同步主板名录和最近 60 日内缺少的日线，重复点击复用当前进度。"""
    with lock:
        if not state["running"]:
            state.update(running=True, done=0, total=0, failed=0, error="")
            Thread(target=sync_daily, daemon=True).start()
    return state.copy()


@app.get("/api/update")
def update_status():
    """查询日线更新进度。"""
    return state.copy()


app.mount("/", StaticFiles(directory=Path(__file__).with_name("web"), html=True), name="screen")

if __name__ == "__main__":
    if "--open" in sys.argv:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", 8765)) == 0:
                webbrowser.open(URL)
                sys.exit(0)
    uvicorn.run(app, host="127.0.0.1", port=8765, access_log=False)
