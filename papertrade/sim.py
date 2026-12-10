"""sim.py — 模擬帳戶：下單判斷、成交（含手續費 / 證交稅 / 滑價 / 漲跌停）、淨值與報表。

部位規則（widget 只給建議，以下是把建議變成「下單」的約定）：
  * 每檔額度 = 本金 / 檔數，分 3 份（tranche）。
  * 未持有：買進建議「可試單 1/3」→ 買 1 份。
  * 持有中：用 widget 的賣出建議（成本 = 平均成交價）
      先賣 1/3 → 剩 2/3 峰值持股；再賣 1/3 → 剩 1/3；出清 → 全賣。同一級只執行一次。
    續抱、且還沒減碼過、未滿 3 份時，再看買進建議，出現「可試單 1/3」就加 1 份（widget 沒有加碼規則，這是補充）。
  * 同一檔同一天最多成交一次（避免當沖）。
"""
from __future__ import annotations
import json
import math
import os

from engine import analyze, inst_summary

HERE = os.path.dirname(os.path.abspath(__file__))


def load_cfg():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
        return json.load(f)


# ---------- 帳戶 ----------
def new_account(name, desc, cfg, start_d):
    return dict(name=name, desc=desc, start_d=start_d, capital=cfg["capital"], cash=float(cfg["capital"]),
                pos={}, pending=[], trades=[], equity=[], last_day={}, log=[])


def acct_path(name, folder="state"):
    return os.path.join(HERE, folder, f"{name}.json")


def load_account(name, folder="state"):
    p = acct_path(name, folder)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_account(a, folder="state"):
    os.makedirs(os.path.join(HERE, folder), exist_ok=True)
    with open(acct_path(a["name"], folder), "w", encoding="utf-8") as f:
        json.dump(a, f, ensure_ascii=False, indent=1)


# ---------- 持有最高收盤（ATR 吊燈停損用，同 widget holdHigh）----------
def hold_high(pos, done_bars, closed_px=None):
    last = done_bars[-1] if done_bars else None
    if pos.get("hcost") != pos["avg"]:
        pos["high"] = max(pos["avg"], last["c"] if last else pos["avg"])
        pos["since"] = last["d"] if last else 0
        pos["hcost"] = pos["avg"]
    for b in done_bars:
        if b["d"] > pos["since"] and b["c"] > pos["high"]:
            pos["high"] = b["c"]
    if last:
        pos["since"] = max(pos["since"], last["d"])
    return max(pos["high"], closed_px) if closed_px else pos["high"]


def inst_upto(inst, cutoff):
    return {d: v for d, v in inst.items() if d <= cutoff}


# ---------- 判斷 ----------
def decide(acct, code, hist, q, inst, inst_cutoff, mins, closed, cfg):
    """回傳 (order or None, 說明)。order: dict(code, side, stage, reason, sig_d)"""
    I = inst_summary(inst_upto(inst, inst_cutoff), code)
    pos = acct["pos"].get(code)
    N = cfg["tranches"]
    if pos and pos["shares"] > 0:
        done = [b for b in hist if b["d"] < q["d"]]
        high = hold_high(pos, done, q["price"] if closed else None)
        a = analyze(hist, q, cost=pos["avg"], high=high, inst=I, mins=mins)
        s = a["sell"]
        why = f"{s['label']}（{'、'.join(s['reasons']) or '無'}）"
        if s["lvl"] == 3:
            return dict(code=code, side="sell", qty=pos["shares"], stage=3, reason="出清：" + "、".join(s["reasons"]), sig_d=q["d"]), why
        for lvl, keep in ((2, 1 / 3), (1, 2 / 3)):
            if s["lvl"] == lvl and pos["stage"] < lvl:
                qty = pos["shares"] - math.floor(pos["peak"] * keep)
                if qty > 0:
                    return dict(code=code, side="sell", qty=qty, stage=lvl, reason=f"{s['label']}：" + "、".join(s["reasons"]), sig_d=q["d"]), why
                pos["stage"] = lvl
                return None, why
        if s["lvl"] == 0 and pos["stage"] == 0 and pos["tranches"] < N:
            b = analyze(hist, q, inst=I, mins=mins)["buy"]
            if b["lvl"] == 2:
                return dict(code=code, side="buy", stage=0, reason="加碼 1/3：" + "、".join(b["reasons"]), sig_d=q["d"]), why + "；買進訊號 → 加碼"
        return None, why
    b = analyze(hist, q, inst=I, mins=mins)["buy"]
    why = f"{b['label']}（{'、'.join(b['reasons'])}）"
    if b["lvl"] == 2:
        return dict(code=code, side="buy", stage=0, reason="試單 1/3：" + "、".join(b["reasons"]), sig_d=q["d"]), why
    return None, why


def intraday_stop(acct, code, hist, q, cfg):
    """C 用：持有中，若今日低點已觸及 ATR 停損 → 視為盤中停損。回傳 (order, 成交參考價) 或 (None, None)。"""
    from engine import atr_calc, CFG
    pos = acct["pos"].get(code)
    if not pos or pos["shares"] <= 0 or not q.get("l"):
        return None, None
    done = [b for b in hist if b["d"] < q["d"]]
    high = hold_high(pos, done)
    atr = atr_calc(done, CFG["atrLen"])
    if atr is None:
        return None, None
    stop = high - CFG["atrMult"] * atr
    if q["l"] < stop:
        px = min(stop, q.get("o") or stop)
        return dict(code=code, side="sell", qty=pos["shares"], stage=3, reason=f"盤中觸及 ATR 停損 {stop:.1f}（今日低 {q['l']}）", sig_d=q["d"]), px
    return None, None


# ---------- 成交 ----------
def fill(acct, order, px, d, prev_close, cfg, when=""):
    """以參考價 px 成交（買加滑價、賣減滑價）。回傳 trade dict；失敗時 trade['ok']=False。"""
    code, side = order["code"], order["side"]
    t = dict(d=d, when=when, code=code, side=side, ref=px, reason=order["reason"], sig_d=order.get("sig_d"), ok=False)
    if acct["last_day"].get(code) == d:
        t["fail"] = "同日已成交"
        acct["trades"].append(t)
        return t
    if prev_close:
        if side == "buy" and px >= prev_close * 1.095:
            t["fail"] = "漲停買不到"
        if side == "sell" and px <= prev_close * 0.905:
            t["fail"] = "跌停賣不掉"
        if "fail" in t:
            acct["trades"].append(t)
            return t
    slip, fr, fmin = cfg["slippage"], cfg["fee_rate"], cfg["fee_min"]
    pos = acct["pos"].get(code)
    if side == "buy":
        fp = round(px * (1 + slip), 2)
        budget = min(cfg["capital"] / len(cfg["codes"]) / cfg["tranches"], acct["cash"])
        qty = int(budget // (fp * (1 + fr)))
        if qty <= 0:
            t["fail"] = "現金不足"
            acct["trades"].append(t)
            return t
        val = fp * qty
        fee = max(fmin, round(val * fr))
        acct["cash"] -= val + fee
        if not pos:
            pos = acct["pos"][code] = dict(shares=0, avg=0.0, basis=0.0, tranches=0, stage=0, peak=0, entry_d=d)
        pos["avg"] = round((pos["avg"] * pos["shares"] + val) / (pos["shares"] + qty), 4)
        pos["shares"] += qty
        pos["basis"] += val + fee
        pos["tranches"] += 1
        pos["peak"] = max(pos["peak"], pos["shares"])
        t.update(ok=True, qty=qty, fill=fp, fee=fee, tax=0, pnl=None)
    else:
        if not pos or pos["shares"] <= 0:
            t["fail"] = "無持股"
            acct["trades"].append(t)
            return t
        qty = min(order["qty"], pos["shares"])
        fp = round(px * (1 - slip), 2)
        val = fp * qty
        fee = max(fmin, round(val * fr))
        tax = round(val * cfg["tax_rate"])
        cost_part = pos["basis"] * qty / pos["shares"]
        pnl = val - fee - tax - cost_part
        acct["cash"] += val - fee - tax
        pos["basis"] -= cost_part
        pos["shares"] -= qty
        pos["stage"] = order["stage"]
        if pos["shares"] == 0:
            del acct["pos"][code]
        t.update(ok=True, qty=qty, fill=fp, fee=fee, tax=tax, pnl=round(pnl))
    acct["last_day"][code] = d
    acct["trades"].append(t)
    return t


def equity(acct, closes):
    v = acct["cash"]
    for code, p in acct["pos"].items():
        v += p["shares"] * closes.get(code, p["avg"])
    return v


def mark(acct, d, closes):
    eq = round(equity(acct, closes))
    if acct["equity"] and acct["equity"][-1][0] == d:
        acct["equity"][-1][1] = eq
    else:
        acct["equity"].append([d, eq])
    return eq


# ---------- 統計 ----------
def stats(acct):
    eq = [e for _, e in acct["equity"]] or [acct["capital"]]
    peak, mdd = eq[0], 0.0
    for e in eq:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    ok = [t for t in acct["trades"] if t.get("ok")]
    sells = [t for t in ok if t["side"] == "sell"]
    return dict(equity=eq[-1], ret=eq[-1] / acct["capital"] - 1, mdd=mdd, n=len(ok), buys=len(ok) - len(sells), sells=len(sells),
                win=(sum(1 for t in sells if t["pnl"] > 0) / len(sells)) if sells else None,
                realized=sum(t["pnl"] for t in sells), costs=sum(t["fee"] + t["tax"] for t in ok),
                fails=sum(1 for t in acct["trades"] if not t.get("ok")))
