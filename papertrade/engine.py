"""engine.py — 規則引擎：逐行移植自 scripting/widget.tsx 的 analyze()、指標與法人彙整。

刻意保持與 widget.tsx 一致（含門檻 CFG），驗證見 tests/compare_widget.py。
bars: list of dict {d: yyyymmdd(int), o, h, l, c, v(張)}，依日期遞增。
"""
from __future__ import annotations
import math

CFG = dict(
    rsiFast=6, rsiSlow=12,
    rsiBull=50, rsiHot=80, rsiCool=75, rsiCrossMin=60, rsiFail=45,
    volRatio=1.3,
    exitMA=10, nearResist=0.03,
    atrLen=14, atrMult=2,
    instDays=5,
    nearMA=0.03, pullLo=40, pullHi=55, extended=0.08,
)

SELL_LABEL = ["續抱", "先賣 1/3", "再賣 1/3", "出清"]
BUY_LABEL = ["觀望", "留意", "可試單 1/3"]


def ok(x):
    return x is not None


def rsi_series(c, n):  # Wilder 平滑
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    l = [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(l[:n]) / n

    def val(a, b):
        if a == 0 and b == 0:
            return 50.0
        return 100.0 if b == 0 else 100 - 100 / (1 + a / b)

    out[n] = val(ag, al)
    for i in range(n + 1, len(c)):
        ag = (ag * (n - 1) + g[i - 1]) / n
        al = (al * (n - 1) + l[i - 1]) / n
        out[i] = val(ag, al)
    return out


def sma(xs, n, back=0):
    e = len(xs) - back
    return sum(xs[e - n:e]) / n if e >= n else None


def atr_calc(bars, n):
    if len(bars) <= n:
        return None
    tr = []
    for i in range(1, len(bars)):
        b, pc = bars[i], bars[i - 1]["c"]
        h, l = b.get("h") or b["c"], b.get("l") or b["c"]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(tr[:n]) / n
    for i in range(n, len(tr)):
        a = (a * (n - 1) + tr[i]) / n
    return a


VOL_CURVE = [(0, 0), (5, .08), (15, .15), (30, .22), (60, .34), (120, .53), (180, .68), (240, .84), (265, .92), (270, 1)]


def vol_fraction(mins):
    for i in range(1, len(VOL_CURVE)):
        m0, f0 = VOL_CURVE[i - 1]
        m1, f1 = VOL_CURVE[i]
        if mins <= m1:
            return f0 + (f1 - f0) * (mins - m0) / (m1 - m0)
    return 1


def inst_summary(inst, code, cfg=CFG):
    """inst: {yyyymmdd: {code: [外資張, 投信張] or None}}，只放判斷當下「已公布」的日子。"""
    rows = []
    for d in sorted(inst.keys(), reverse=True):
        v = (inst[d] or {}).get(code)
        if v:
            rows.append((d, v))
    rows = rows[:cfg["instDays"]]
    if not rows:
        return None

    def sign(x):
        return (x > 0) - (x < 0)

    def streak(i):
        s0 = sign(rows[0][1][i])
        if not s0:
            return 0
        n = 0
        for r in rows:
            if sign(r[1][i]) == s0:
                n += 1
            else:
                break
        return s0 * n

    return dict(d=rows[0][0], f=rows[0][1][0], t=rows[0][1][1], fS=streak(0), tS=streak(1))


def analyze(hist, q, resist=None, stop=None, cost=None, high=None, inst=None, mins=270, cfg=CFG):
    """與 widget.tsx analyze() 相同邏輯。
    q: 當下報價 {d, o, h, l, price, v}（盤中為部分日 K）；mins: 開盤後經過分鐘數（收盤後 = 270）。
    回傳 dict(sell=..., buy=..., ...)；有 cost 時給 sell，沒有時給 buy。
    """
    bars = [b for b in hist if b["d"] < q["d"]] + [dict(d=q["d"], o=q.get("o"), h=q.get("h"), l=q.get("l"), c=q["price"], v=q.get("v") or 0)]
    c = [b["c"] for b in bars]
    r6, r12 = rsi_series(c, cfg["rsiFast"]), rsi_series(c, cfg["rsiSlow"])
    price, L = q["price"], len(c)
    ma10, ma20, ma20p = sma(c, 10), sma(c, 20), sma(c, 20, 1)
    vma5 = sma([b["v"] for b in bars[:-1]], 5)
    estVol = q["v"] / vol_fraction(mins) if mins >= 5 and q.get("v") else None
    o, h = q.get("o") or price, q.get("h") or price
    R6, R12, R6p, R12p = r6[L - 1], r12[L - 1], r6[L - 2], r12[L - 2]
    past6 = [x for x in r6[max(0, L - 6):L - 1] if ok(x)]
    p20c = c[max(0, L - 21):L - 1]
    p20r = [x for x in r6[max(0, L - 21):L - 1] if ok(x)]
    I = inst
    hot_th = cfg["rsiHot"]

    up = h - max(o, price)
    bear = [
        ("warn", "RSI6降溫", len(past6) > 0 and max(past6) >= hot_th and ok(R6) and R6 < cfg["rsiCool"]),
        ("warn", "頂背離", len(p20c) > 0 and len(p20r) > 0 and price >= max(p20c) and ok(R6) and R6 < max(p20r)),
        ("alert", "RSI死叉", all(ok(x) for x in (R6, R12, R6p, R12p)) and R6p >= R12p and R6 < R12 and R6p >= cfg["rsiCrossMin"]),
        ("alert", "上影/爆量黑", (up > price * 0.02 and up > 2 * max(abs(price - o), price * 0.003))
         or (price < o and ok(estVol) and bool(vma5) and estVol > vma5 * 1.5)),
        ("danger", "破月線轉弱", ok(R12) and ok(ma20) and R12 < cfg["rsiFail"] and price < ma20),
    ]
    if stop:
        bear.append(("danger", f"破停損{stop:g}", price < stop))
    atr = atr_calc(bars[:-1], cfg["atrLen"])

    sell = None
    if cost:
        on = lambda i: bear[i][2]
        exitMA = sma(c, cfg["exitMA"])
        nearR = bool(resist) and price >= resist * (1 - cfg["nearResist"])
        atrStop = high - cfg["atrMult"] * atr if ok(atr) and high else None
        stopUsed = max(stop or 0, atrStop or 0) or None
        upOnDay = False
        if I:
            k = next((i for i, b in enumerate(bars) if b["d"] == I["d"]), -1)
            upOnDay = k > 0 and bars[k]["c"] > bars[k - 1]["c"]
        rules = [
            (3, f"跌破停損 {stop}", bool(stop) and price < stop),
            (3, "跌破 ATR 停損", ok(atrStop) and price < atrStop),
            (3, f"跌破 MA{cfg['exitMA']}（移動停利）", ok(exitMA) and price < exitMA),
            (3, "RSI12 轉弱且跌破月線", on(4)),
            (2, "RSI6 死亡交叉", on(2)),
            (2, "頂背離", on(1)),
            (1, "RSI6 高檔回落", on(0)),
            (1, "長上影 / 爆量收黑", on(3)),
            (1, "接近壓力且 RSI6 過熱", nearR and ok(R6) and R6 >= hot_th),
        ]
        if I:
            rules += [
                (3, "外資、投信同步連賣且跌破 MA10", I["fS"] <= -2 and I["tS"] <= -2 and ok(ma10) and price < ma10),
                (2, "外資連 3 日以上賣超", I["fS"] <= -3),
                (1, "股價上漲但外資賣超", I["f"] < 0 and upOnDay),
            ]
        lvl = max([0] + [r[0] for r in rules if r[2]])
        sell = dict(lvl=lvl, label=SELL_LABEL[lvl], reasons=[r[1] for r in rules if r[2] and r[0] == lvl],
                    atrStop=atrStop, stopUsed=stopUsed, exitMA=exitMA, atr=atr, high=high)

    buy = None
    if not cost:
        above20 = ok(ma20) and price >= ma20 * (1 - cfg["nearMA"])
        trendUp = above20 and ok(ma20p) and ma20 >= ma20p
        near = lambda m: ok(m) and abs(price / m - 1) <= cfg["nearMA"]
        r12recent = [x for x in r12[max(0, L - 6):L - 1] if ok(x)]
        r12min = min(r12recent) if r12recent else None
        gx = ok(R6) and ok(R12) and R6 > R12 and any(
            ok(r6[L - 1 - k]) and ok(r12[L - 1 - k]) and r6[L - 1 - k] <= r12[L - 1 - k] for k in (1, 2, 3))
        hot = (ok(R6) and R6 >= hot_th) or (ok(ma10) and price / ma10 - 1 > cfg["extended"])
        r12turn = ok(r12min) and cfg["pullLo"] <= r12min <= cfg["pullHi"] and ok(R12p) and ok(R12) and R12 > R12p
        pullback = trendUp and (near(ma10) or near(ma20)) and r12turn and gx
        breakout = above20 and bool(resist) and price > resist and ok(estVol) and bool(vma5) and estVol > vma5 * cfg["volRatio"]
        instSell = bool(I) and I["fS"] <= -3
        instBuy = bool(I) and I["fS"] >= 2
        neg = instSell or bear[1][2] or bear[3][2]
        if not above20:
            lvl, reasons = 0, ["股價跌破月線"]
        elif not trendUp and not breakout:
            lvl, reasons = 0, ["月線仍下彎"]
        elif (pullback or breakout) and not hot and not neg:
            lvl, reasons = 2, ["拉回買點" if pullback else "帶量突破"]
        else:
            lvl = 1
            if hot:
                reasons = ["過熱，等拉回"]
            elif neg:
                reasons = [t for t, on_ in (("外資連 3 日以上賣超", instSell), ("頂背離 / 長上影 / 爆量收黑", bear[1][2] or bear[3][2])) if on_]
            else:
                reasons = ["等拉回或突破"]
        stopSug = price - cfg["atrMult"] * atr if ok(atr) else None
        buy = dict(lvl=lvl, label=BUY_LABEL[lvl], reasons=reasons, atr=atr, stopSug=stopSug)

    return dict(d=q["d"], price=price, ma10=ma10, ma20=ma20, rsi6=R6, rsi12=R12, estVol=estVol, vma5=vma5,
                bear=[b[1] for b in bear if b[2]], sell=sell, buy=buy, inst=I)
