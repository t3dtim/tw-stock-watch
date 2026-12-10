"""fastbt.py — 參數化的快速回測（規則最佳化用）。

指標一次算好（numpy），訊號依參數向量化產生，只有部位相關的部分（ATR 停損、分批、資金）跑迴圈。
預設參數 = widget 規則；tests 會比對與 engine.analyze() / sim.py 的結果一致。
時點固定為 A：收盤後判斷（含當日法人），隔日開盤成交。
"""
from __future__ import annotations
import math
from dataclasses import dataclass, field, asdict

import numpy as np

DEFAULT = dict(
    # ---- 買進（widget 預設）----
    nearMA=0.03, pullLo=40, pullHi=55, needGX=True, rsiHot=80, extended=0.08,
    instVeto=True,          # 外資連 3 賣不買
    bearVeto=True,          # 頂背離 / 長上影 / 爆量收黑不買
    trendMA=20,             # 趨勢濾網：股價不低於 MA(trendMA) 3%、且該均線不下彎
    # ---- 賣出 ----
    exitMA=10,              # 跌破此均線出清（0 = 不用）
    atrMult=2.0,            # ATR 吊燈停損倍數（0 = 不用）
    rsiFail=45,             # RSI12 < rsiFail 且破月線 → 出清（0 = 不用）
    lvl1=True,              # 「先賣 1/3」類規則
    lvl2=True,              # 「再賣 1/3」類規則
    instSell=True,          # 法人相關賣出規則
    # ---- 部位 ----
    tranches=3,             # 分幾次進場（1 = 一次買滿）
    sizing="budget",        # budget：每檔固定額度 capital/檔數；equity：每檔 = 淨值 × posPct
    posPct=0.10, maxPos=10,
)

COST = dict(fee_rate=0.001425, fee_min=20, tax_rate=0.003, slippage=0.001)


# ---------------- 指標 ----------------
def rsi(c, n):
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    d = np.diff(c)
    g, l = np.maximum(d, 0), np.maximum(-d, 0)
    ag, al = g[:n].mean(), l[:n].mean()

    def val(a, b):
        return 50.0 if a == 0 and b == 0 else (100.0 if b == 0 else 100 - 100 / (1 + a / b))
    out[n] = val(ag, al)
    for i in range(n + 1, len(c)):
        ag = (ag * (n - 1) + g[i - 1]) / n
        al = (al * (n - 1) + l[i - 1]) / n
        out[i] = val(ag, al)
    return out


def sma(x, n):
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        cs = np.cumsum(np.insert(x, 0, 0.0))
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def shift(x, k=1):
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = x[:-k]
    return out


def atr_prev(h, l, c, n):
    """atr[t] = engine 的 atr_calc(bars[:t])（只用到 t-1）。"""
    out = np.full(len(c), np.nan)
    tr = np.maximum.reduce([h[1:] - l[1:], np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])])
    if len(tr) < n:
        return out
    a = tr[:n].mean()
    # bars[:t] 有 t 根 → tr 有 t-1 個；需 t-1 >= n → t >= n+1
    out[n + 1] = a
    for t in range(n + 2, len(c)):
        a = (a * (n - 1) + tr[t - 2]) / n
        out[t] = a
    return out


class Stock:
    """單一股票的指標與與參數無關的狀態。"""

    def __init__(self, code, d, o, h, l, c, v, inst):
        self.code = code
        self.d, self.o, self.h, self.l, self.c, self.v = [np.asarray(x, float) for x in (d, o, h, l, c, v)]
        self.d = self.d.astype(int)
        h = np.where(np.isnan(self.h) | (self.h == 0), self.c, self.h)
        l = np.where(np.isnan(self.l) | (self.l == 0), self.c, self.l)
        o = np.where(np.isnan(self.o) | (self.o == 0), self.c, self.o)
        c, v = self.c, self.v
        self.oo, self.hh = o, h
        self.r6, self.r12 = rsi(c, 6), rsi(c, 12)
        self.r6p, self.r12p = shift(self.r6), shift(self.r12)
        self.ma = {n: sma(c, n) for n in (5, 10, 20, 60)}
        self.map = {n: shift(self.ma[n]) for n in (20, 60)}
        self.vma5 = shift(sma(v, 5))
        self.atr = atr_prev(h, l, c, 14)
        N = len(c)
        # 近 5 日 RSI6 最高（不含今天）、近 20 日最高價 / RSI6 最高（不含今天）、近 5 日 RSI12 最低（不含今天）
        self.past6max = np.full(N, np.nan)
        self.p20cmax = np.full(N, np.nan)
        self.p20rmax = np.full(N, np.nan)
        self.r12min5 = np.full(N, np.nan)
        for t in range(1, N):
            w6 = self.r6[max(0, t - 5):t]
            w6 = w6[~np.isnan(w6)]
            if len(w6):
                self.past6max[t] = w6.max()
            self.p20cmax[t] = c[max(0, t - 20):t].max()
            w = self.r6[max(0, t - 20):t]
            w = w[~np.isnan(w)]
            if len(w):
                self.p20rmax[t] = w.max()
            w = self.r12[max(0, t - 5):t]
            w = w[~np.isnan(w)]
            if len(w):
                self.r12min5[t] = w.min()
        # gx：今日 RSI6 > RSI12，且前 1~3 日內曾 RSI6 <= RSI12
        le = (self.r6 <= self.r12) & ~np.isnan(self.r6) & ~np.isnan(self.r12)
        prior = shift(le.astype(float), 1) == 1
        prior |= shift(le.astype(float), 2) == 1
        prior |= shift(le.astype(float), 3) == 1
        self.gx = (self.r6 > self.r12) & prior
        # K 線型態
        up = h - np.maximum(o, c)
        self.shadow = (up > c * 0.02) & (up > 2 * np.maximum(np.abs(c - o), c * 0.003))
        self.blackvol = (c < o) & (v > 0) & (self.vma5 > 0) & (v > self.vma5 * 1.5)
        self.diverg = (c >= self.p20cmax) & (self.r6 < self.p20rmax)
        self.dcross = (self.r6p >= self.r12p) & (self.r6 < self.r12) & (self.r6p >= 60)
        self.cool = (self.past6max >= 80) & (self.r6 < 75)
        # 法人（截至當日，含當日；最近 5 筆有資料的日子）
        self.fS = np.zeros(N)
        self.tS = np.zeros(N)
        self.f0 = np.full(N, np.nan)
        self.upOnDay = np.zeros(N, bool)
        self.hasI = np.zeros(N, bool)
        idx_of = {int(x): i for i, x in enumerate(self.d)}
        rows = []  # (date, f, t)
        inst_days = sorted(k for k, m in inst.items() if m and m.get(code))
        j = 0
        for t in range(N):
            while j < len(inst_days) and inst_days[j] <= self.d[t]:
                f_, t_ = inst[inst_days[j]][code]
                rows.append((inst_days[j], f_, t_))
                j += 1
            if not rows:
                continue
            last = rows[-5:][::-1]
            self.hasI[t] = True
            self.f0[t] = last[0][1]
            self.fS[t] = _streak([r[1] for r in last])
            self.tS[t] = _streak([r[2] for r in last])
            k = idx_of.get(last[0][0], -1)
            self.upOnDay[t] = k > 0 and k <= t and c[k] > c[k - 1]


def _streak(xs):
    s0 = (xs[0] > 0) - (xs[0] < 0)
    if not s0:
        return 0
    n = 0
    for x in xs:
        if ((x > 0) - (x < 0)) == s0:
            n += 1
        else:
            break
    return s0 * n


def nz(x):
    return np.nan_to_num(x, nan=0.0)


def signals(s: Stock, p):
    """回傳 (buy2[t], sell_static[t])：buy2 = 買進建議「可試單」，sell_static = 與部位無關的賣出等級。"""
    c = s.c
    T = p["trendMA"]
    maT, maTp = s.ma[T], s.map[T]
    above = ~np.isnan(maT) & (c >= maT * (1 - p["nearMA"]))
    trend = above & ~np.isnan(maTp) & (maT >= maTp)
    near = lambda m: ~np.isnan(m) & (np.abs(c / np.where(np.isnan(m), 1, m) - 1) <= p["nearMA"])
    r12turn = ~np.isnan(s.r12min5) & (s.r12min5 >= p["pullLo"]) & (s.r12min5 <= p["pullHi"]) & ~np.isnan(s.r12p) & (s.r12 > s.r12p)
    gx = s.gx if p["needGX"] else np.ones(len(c), bool)
    pull = trend & (near(s.ma[10]) | near(s.ma[20])) & r12turn & gx
    hot = (s.r6 >= p["rsiHot"]) | (~np.isnan(s.ma[10]) & (c / np.where(np.isnan(s.ma[10]), 1, s.ma[10]) - 1 > p["extended"]))
    neg = np.zeros(len(c), bool)
    if p["instVeto"]:
        neg |= s.hasI & (s.fS <= -3)
    if p["bearVeto"]:
        neg |= s.diverg | s.shadow | s.blackvol
    buy2 = pull & ~hot & ~neg

    lv = np.zeros(len(c), int)
    if p["lvl1"]:
        lv = np.maximum(lv, np.where(s.cool | s.shadow | s.blackvol, 1, 0))
        if p["instSell"]:
            lv = np.maximum(lv, np.where(s.hasI & (nz(s.f0) < 0) & s.upOnDay, 1, 0))
    if p["lvl2"]:
        lv = np.maximum(lv, np.where(s.dcross | s.diverg, 2, 0))
        if p["instSell"]:
            lv = np.maximum(lv, np.where(s.hasI & (s.fS <= -3), 2, 0))
    if p["exitMA"]:
        m = s.ma[p["exitMA"]] if p["exitMA"] in s.ma else sma(c, p["exitMA"])
        lv = np.maximum(lv, np.where(~np.isnan(m) & (c < m), 3, 0))
    if p["rsiFail"]:
        lv = np.maximum(lv, np.where(~np.isnan(s.ma[20]) & (s.r12 < p["rsiFail"]) & (c < s.ma[20]), 3, 0))
    if p["instSell"]:
        lv = np.maximum(lv, np.where(s.hasI & (s.fS <= -2) & (s.tS <= -2) & ~np.isnan(s.ma[10]) & (c < s.ma[10]), 3, 0))
    return buy2, lv


# ---------------- 組合回測 ----------------
@dataclass
class Result:
    equity: list = field(default_factory=list)   # [(d, eq)]
    trades: list = field(default_factory=list)   # 每筆成交
    rounds: list = field(default_factory=list)   # 每次完整進出：dict(code, d0, d1, pnl, ret, days)
    expo: list = field(default_factory=list)
    pending: list = field(default_factory=list)  # 最後一天收盤後的待成交單
    pos: dict = field(default_factory=dict)       # 最後持倉


def run(stocks, cal, p=None, capital=1_000_000, start=None, end=None, cost=COST):
    p = {**DEFAULT, **(p or {})}
    fr, fmin, tax, slip = cost["fee_rate"], cost["fee_min"], cost["tax_rate"], cost["slippage"]
    sig = {s.code: signals(s, p) for s in stocks}
    ix = {s.code: {int(d): i for i, d in enumerate(s.d)} for s in stocks}
    cash = float(capital)
    pos = {}   # code -> dict(sh, avg, basis, tr, stage, peak, high, since, hcost, d0, cost0)
    pend = []  # (code, side, qty or None, stage, reason)
    last_trade = {}
    R = Result()
    days = [d for d in cal if (start is None or d >= start) and (end is None or d <= end)]
    per_stock_budget = capital / len(stocks)
    for di, d in enumerate(days):
        # 1) 開盤成交
        for code, side, qty, stage, why in pend:
            s = STOCK_BY[code]
            i = ix[code].get(d)
            if i is None or i == 0:
                continue
            px, pc = s.oo[i], s.c[i - 1]
            if last_trade.get(code) == d:
                continue
            if side == "buy":
                if px >= pc * 1.095:
                    continue
                fp = round(px * (1 + slip), 2)
                if p["sizing"] == "budget":
                    budget = per_stock_budget / p["tranches"]
                else:
                    eq = cash + sum(q["sh"] * q["lastc"] for q in pos.values())
                    budget = eq * p["posPct"] / p["tranches"]
                budget = min(budget, cash)
                n = int(budget // (fp * (1 + fr)))
                if n <= 0:
                    continue
                val = fp * n
                fee = max(fmin, round(val * fr))
                cash -= val + fee
                q = pos.get(code)
                if not q:
                    q = pos[code] = dict(sh=0, avg=0.0, basis=0.0, tr=0, stage=0, peak=0, high=None, since=0, hcost=None, d0=d, cost0=0.0, lastc=px)
                q["avg"] = round((q["avg"] * q["sh"] + val) / (q["sh"] + n), 4)
                q["sh"] += n
                q["basis"] += val + fee
                q["cost0"] += val + fee
                q["tr"] += 1
                q["peak"] = max(q["peak"], q["sh"])
                R.trades.append((d, code, "buy", n, fp, fee, 0, None, why))
            else:
                q = pos.get(code)
                if not q or px <= pc * 0.905:
                    continue
                n = min(qty, q["sh"])
                fp = round(px * (1 - slip), 2)
                val = fp * n
                fee = max(fmin, round(val * fr))
                tx = round(val * tax)
                part = q["basis"] * n / q["sh"]
                cash += val - fee - tx
                q["basis"] -= part
                q["sh"] -= n
                q["stage"] = stage
                q.setdefault("proceeds", 0.0)
                q["proceeds"] += val - fee - tx
                R.trades.append((d, code, "sell", n, fp, fee, tx, round(val - fee - tx - part), why))
                if q["sh"] == 0:
                    pnl = q["proceeds"] - q["cost0"]
                    R.rounds.append(dict(code=code, d0=q["d0"], d1=d, pnl=pnl, ret=pnl / q["cost0"]))
                    del pos[code]
            last_trade[code] = d
        pend = []
        # 2) 收盤判斷
        for s in stocks:
            code = s.code
            i = ix[code].get(d)
            if i is None:
                continue
            buy2, lv = sig[code]
            q = pos.get(code)
            c = s.c[i]
            if q:
                q["lastc"] = c
                # 持有最高收盤（同 widget holdHigh；收盤後含今日）
                if q["hcost"] != q["avg"]:
                    q["high"] = max(q["avg"], s.c[i - 1] if i > 0 else q["avg"])
                    q["since"] = int(s.d[i - 1]) if i > 0 else 0
                    q["hcost"] = q["avg"]
                if i > 0 and s.d[i - 1] > q["since"] and s.c[i - 1] > q["high"]:
                    q["high"] = s.c[i - 1]
                if i > 0:
                    q["since"] = max(q["since"], int(s.d[i - 1]))
                high = max(q["high"], c)
                lvl = int(lv[i])
                atr_hit = bool(p["atrMult"]) and not np.isnan(s.atr[i]) and c < high - p["atrMult"] * s.atr[i]
                if atr_hit:
                    lvl = 3
                if lvl == 3:
                    pend.append((code, "sell", q["sh"], 3, exit_reason(s, i, p, atr_hit)))
                elif lvl >= 1 and q["stage"] < lvl:
                    keep = {2: 1 / 3, 1: 2 / 3}[lvl]
                    n = q["sh"] - math.floor(q["peak"] * keep)
                    if n > 0:
                        pend.append((code, "sell", n, lvl, "先賣 1/3" if lvl == 1 else "再賣 1/3"))
                    else:
                        q["stage"] = lvl
                elif lvl == 0 and q["stage"] == 0 and q["tr"] < p["tranches"] and buy2[i]:
                    pend.append((code, "buy", None, 0, "加碼 1/3：拉回買點"))
            elif buy2[i]:
                pend.append((code, "buy", None, 0, "試單：拉回買點"))
        # 持股檔數上限（equity 模式）：新進場依成交值大到小，超過上限的捨棄
        if p["sizing"] == "equity":
            room = p["maxPos"] - len(pos)
            newb = [x for x in pend if x[1] == "buy" and x[0] not in pos]
            if len(newb) > room:
                newb.sort(key=lambda x: -STOCK_BY[x[0]].c[ix[x[0]][d]] * STOCK_BY[x[0]].v[ix[x[0]][d]])
                drop = set(x[0] for x in newb[max(room, 0):])
                pend = [x for x in pend if not (x[1] == "buy" and x[0] in drop)]
        held = sum(q["sh"] * q["lastc"] for q in pos.values())
        eq = cash + held
        R.equity.append((d, eq))
        R.expo.append(held / eq if eq else 0)
    R.pending, R.pos = pend, pos
    return R


def exit_reason(s, i, p, atr_hit):
    c = s.c[i]
    if atr_hit:
        return f"跌破 ATR×{p['atrMult']:g} 停損"
    m = s.ma.get(p["exitMA"]) if p["exitMA"] else None
    if m is not None and not np.isnan(m[i]) and c < m[i]:
        return f"跌破 MA{p['exitMA']}"
    if p["rsiFail"] and not np.isnan(s.ma[20][i]) and s.r12[i] < p["rsiFail"] and c < s.ma[20][i]:
        return "RSI12 轉弱且跌破月線"
    return "法人同步賣超且跌破 MA10"


STOCK_BY = {}


def register(stocks):
    STOCK_BY.clear()
    STOCK_BY.update({s.code: s for s in stocks})


def metrics(R: Result, capital=1_000_000):
    eq = np.array([e for _, e in R.equity])
    if len(eq) < 2:
        return {}
    yrs = len(eq) / 245
    cagr = (eq[-1] / capital) ** (1 / yrs) - 1
    peak = np.maximum.accumulate(eq)
    mdd = (eq / peak - 1).min()
    rets = np.diff(eq) / eq[:-1]
    sharpe = rets.mean() / rets.std() * math.sqrt(245) if rets.std() > 0 else 0
    rr = [r["pnl"] for r in R.rounds]
    wins = [x for x in rr if x > 0]
    loss = [x for x in rr if x <= 0]
    pf = sum(wins) / -sum(loss) if loss and sum(loss) < 0 else float("inf") if wins else 0
    return dict(ret=eq[-1] / capital - 1, cagr=cagr, mdd=mdd, calmar=cagr / -mdd if mdd < 0 else 0, sharpe=sharpe,
                n=len(rr), win=len(wins) / len(rr) if rr else 0, pf=pf,
                avgwin=np.mean([r["ret"] for r in R.rounds if r["pnl"] > 0]) if wins else 0,
                avgloss=np.mean([r["ret"] for r in R.rounds if r["pnl"] <= 0]) if loss else 0,
                expo=float(np.mean(R.expo)), costs=sum(t[5] + t[6] for t in R.trades))
