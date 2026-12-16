"""沪深主板反包前筛选，四个模型各自保留触发价、事件日和入选依据。"""
from statistics import mean

from detection.limit_engine import round_half_up

MODELS = {
    "first": "首板缩量",
    "bear": "连板首阴",
    "wick": "炸板企稳",
    "wave": "N 字回踩",
}


def evaluate(bars, cfg):
    """仅依据截至所选交易日的日线计算四类候选及止稳信号。"""
    prev, today = bars[-2:]
    if today.zt or today.h == today.l or today.pc <= 0:
        return None
    span = today.h - today.l
    pos = (today.c - today.l) / span
    lower = (min(today.o, today.c) - today.l) / span
    stable = today.l >= prev.l * (1 - cfg["low_tolerance"])
    narrow = span / today.pc <= (prev.h - prev.l) / prev.pc
    matches = []

    def add(key, anchor, support, start, breakout, detail):
        """按模型基准日计算量比和止稳分，保留本模型的价格及原因。"""
        ref = bars[anchor]
        shrink = today.v / ref.v
        checks = [(shrink <= cfg["shrink"], 20, "成交缩量"), (stable, 20, "低点企稳"),
                  (narrow, 15, "振幅收窄"), (lower >= .30, 15, "下影承接"),
                  (pos >= .50, 15, "收在上半区"), (today.c >= support, 15, "支撑有效")]
        score = sum(weight for ok, weight, _ in checks if ok)
        matches.append(dict(key=key, name=MODELS[key], score=score, detail=detail,
                            anchor=ref.day, days=len(bars)-1-anchor, shrink=round(shrink, 3),
                            signal="B1" if score >= cfg["stable_score"] and today.c >= support else "W",
                            reasons=[name for ok, _, name in checks if ok],
                            support=float(round_half_up(support)), start=float(round_half_up(start)),
                            breakout=float(round_half_up(max(start, breakout)))))

    # 炸板以最近一次摸板未封为基准，后续不可已收复上影高点或再次封板。
    wick = next((i for i in range(len(bars)-2, len(bars)-5, -1) if bars[i].broken), None)
    if wick is not None:
        broken = bars[wick]
        after = bars[wick+1:]
        body = max(broken.o, broken.c)
        width = broken.h - broken.l
        floor = broken.l * (1 - cfg["low_tolerance"])
        if (width > 0 and (broken.h - body) / width >= cfg["upper_shadow"]
                and abs(broken.c - broken.o) <= broken.pc * .06 and broken.c >= broken.pc * .96
                and (broken.c - broken.l) / width >= .25
                and all(not b.zt and floor <= b.l and b.c < broken.h for b in after)
                and today.v <= broken.v * cfg["shrink"] and pos >= .5 and stable):
            add("wick", wick, floor, body, (body + broken.h) / 2,
                f"炸板日上影占振幅 {(broken.h-body)/width:.0%}，今日成交量为炸板日的 {today.v/broken.v:.0%}，收在当日振幅上半区。")

    # 首阴按开收盘实体判断，高开收阴时收盘价允许高于上一日涨停价。
    if prev.zt and today.c < today.o:
        streak = 1
        while streak <= 3 and bars[-2-streak].zt:
            streak += 1
        if (streak in (2, 3) and today.c >= prev.c * .94
                and today.l >= prev.c * .90 and (pos >= .35 or lower >= .30)
                and today.v <= mean(b.v for b in bars[-6:-1]) * 2):
            add("bear", len(bars)-2, today.l * .99, today.c, today.o,
                f"{streak} 连板后首次断板收阴，收盘位置 {pos:.0%}，下影占振幅 {lower:.0%}。")

    # 首板回调和 N 字回踩只保留尚未收复涨停收盘价的形态。
    index = next((i for i in range(len(bars)-2, len(bars)-12, -1) if bars[i].zt), None)
    if index is not None and all(b.c < bars[index].c for b in bars[index+1:]):
        board = bars[index]
        pull = bars[index+1:]
        days = len(pull)
        low = min(b.l for b in pull)
        high = max(b.h for b in pull)
        avg = mean(b.v for b in pull) / board.v
        recent = max(b.h for b in bars[-2:])
        floor = board.o * cfg["open_guard"]
        if (2 <= days <= 5 and board.h > board.l and not any(b.zt for b in bars[index-5:index])
                and all(b.v < a.v for a, b in zip(bars[index:], pull))
                and avg <= cfg["shrink"] and low >= max(board.c * .90, floor) and stable and narrow):
            add("first", index, floor, recent, board.c,
                f"首板后连续 {days} 日缩量，调整期均量为首板的 {avg:.0%}，低点企稳且振幅收窄。")

        # 以前十根 K 线的低点至涨停高点为第一波，回踩深度按该波涨幅计算。
        origin = min(b.l for b in bars[index-9:index+1])
        if (3 <= days <= 8 and board.h >= origin * (1 + cfg["wave_min"])
                and high <= board.h and avg <= cfg["shrink"] and stable
                and mean(b.c for b in bars[-10:]) >= mean(b.c for b in bars[-20:])
                and today.v + prev.v <= bars[-3].v + bars[-4].v):
            retrace = (board.h - low) / (board.h - origin)
            if .25 <= retrace <= .65:
                add("wave", index, low, recent, high,
                    f"第一波上涨 {board.h/origin-1:.1%}，回吐波段涨幅的 {retrace:.0%}，调整期均量为涨停日的 {avg:.0%}。")
    if not matches:
        return None
    matches.sort(key=lambda m: (-m["score"], m["shrink"]))
    return dict(code=today.code, close=today.c, pct=round((today.c / today.pc - 1) * 100, 2),
                matches=matches, bars=[[b.day, b.o, b.h, b.l, b.c, b.v] for b in bars])
