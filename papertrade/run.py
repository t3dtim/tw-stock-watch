"""run.py — 紙上交易主程式（GitHub Actions 呼叫）。

  python run.py backtest [--months 26]   歷史回測 A、B（驗證程式，寫到 backtest/）
  python run.py live-a                   每日 17:00：更新資料、A 成交與判斷、算三帳戶淨值、寫報表
  python run.py live-b                   每日 12:45 啟動：13:20 判斷 → 13:35 以收盤價成交
  python run.py live-c                   盤中每小時：判斷後以當下價成交；低點觸及 ATR 停損視為盤中停損
  python run.py report                   只重寫報表

A：收盤後判斷，隔日開盤成交。 B：13:20 判斷，收盤集合競價成交。 C：盤中每小時檢查，即時成交。
"""
from __future__ import annotations
import argparse
import csv
import datetime as dt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import data as D  # noqa: E402
import sim as S  # noqa: E402

HERE = S.HERE
DESC = {
    "A": "收盤後判斷，隔日開盤成交",
    "B": "13:20 判斷，收盤集合競價成交",
    "C": "盤中每小時檢查，即時成交",
    "D": "10 年版新規則（82 檔股票池，收盤判斷、隔日開盤）",
}


def bar_q(b):
    return dict(d=b["d"], o=b["o"], h=b["h"], l=b["l"], price=b["c"], v=b["v"])


def by_date(bars):
    return {b["d"]: b for b in bars}


# ==================== 回測 ====================
def backtest(cfg, months, warmup=40):
    codes, bm = cfg["codes"], cfg["benchmark"]
    bars = {}
    for c in codes + [bm]:
        print(f"下載 {c} 日 K {months} 個月…", flush=True)
        _, bars[c] = D.update_bars(c, months)
        print(f"  {c}: {len(bars[c])} 根", flush=True)
    cal = [b["d"] for b in bars[bm]]
    if len(cal) <= warmup + 5:
        raise SystemExit("資料不足")
    start = cal[warmup]
    days = [d for d in cal if d >= cal[warmup - 6]]
    print(f"下載法人 T86 {len(days)} 天…", flush=True)
    inst = D.update_inst(days, codes)
    idx = {c: by_date(bars[c]) for c in codes + [bm]}

    accts = {k: S.new_account(k, DESC[k], cfg, start) for k in ("A", "B")}
    bench = []
    b0 = None
    for i, d in enumerate(cal):
        if d < start:
            continue
        prev_d = cal[i - 1]
        closes = {c: idx[c][d]["c"] for c in codes if d in idx[c]}
        # --- A：先用今天開盤價成交昨天的單，再用今天收盤判斷 ---
        A = accts["A"]
        for o in A["pending"]:
            b = idx[o["code"]].get(d)
            pc = idx[o["code"]].get(prev_d)
            if b and b["o"]:
                S.fill(A, o, b["o"], d, pc["c"] if pc else None, cfg, "開盤")
        A["pending"] = []
        for c in codes:
            if d not in idx[c]:
                continue
            hist = [b for b in bars[c] if b["d"] <= d]
            o, _ = S.decide(A, c, hist, bar_q(idx[c][d]), inst, d, 270, True, cfg)
            if o:
                A["pending"].append(o)
        S.mark(A, d, closes)
        # --- B：用今天的日 K 近似 13:20 狀態（法人只到前一天），收盤價成交 ---
        B = accts["B"]
        for c in codes:
            if d not in idx[c]:
                continue
            hist = [b for b in bars[c] if b["d"] <= d]
            o, _ = S.decide(B, c, hist, bar_q(idx[c][d]), inst, prev_d, 270, False, cfg)
            if o:
                pc = idx[c].get(prev_d)
                S.fill(B, o, idx[c][d]["c"], d, pc["c"] if pc else None, cfg, "收盤")
        S.mark(B, d, closes)
        # --- 0050 買進持有 ---
        if b0 is None:
            px = idx[bm][d]["c"]
            sh = int(cfg["capital"] // (px * (1 + cfg["fee_rate"])))
            b0 = dict(shares=sh, cash=cfg["capital"] - sh * px - max(cfg["fee_min"], round(sh * px * cfg["fee_rate"])))
        bench.append([d, round(b0["cash"] + b0["shares"] * idx[bm][d]["c"])])

    out = os.path.join(HERE, "backtest")
    os.makedirs(out, exist_ok=True)
    for a in accts.values():
        S.save_account(a, "backtest")
        with open(os.path.join(out, f"trades_{a['name']}.csv"), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["日期", "時點", "代號", "買賣", "股數", "參考價", "成交價", "手續費", "證交稅", "損益", "原因", "失敗"])
            for t in a["trades"]:
                w.writerow([t["d"], t.get("when"), t["code"], t["side"], t.get("qty"), t.get("ref"), t.get("fill"), t.get("fee"),
                            t.get("tax"), t.get("pnl"), t["reason"], t.get("fail", "")])
    series = {k: a["equity"] for k, a in accts.items()}
    series[bm] = bench
    md = render_report("回測（驗證用）", cfg, accts, series, note=(
        f"期間 {fmt_d(start)} ～ {fmt_d(cal[-1])}。B 在回測中以當日完整日 K 近似 13:20 的狀態（略為樂觀），"
        "實盤由 live-b 用 13:20 的即時報價判斷。C 沒有歷史盤中資料，不做回測。"))
    with open(os.path.join(out, "REPORT.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(md)


# ==================== 實盤（紙上）====================
def get_acct(name, cfg, today):
    a = S.load_account(name)
    if not a:
        a = S.new_account(name, DESC[name], cfg, today)
    return a


def cached(cfg):
    out = {}
    for c in cfg["codes"]:
        mkt, bars = D.load_bars(c)
        out[c] = (mkt, bars)
    return out, D.load_inst()


def log(a, msg):
    stamp = D.now_tpe().strftime("%Y-%m-%d %H:%M")
    a["log"] = (a.get("log") or [])[-300:] + [f"{stamp} {msg}"]
    print(f"[{a['name']}] {msg}", flush=True)


def live_a(cfg):
    now = D.now_tpe()
    today = D.ymd(now.date())
    codes, bm = cfg["codes"], cfg["benchmark"]
    months = 2 if now.day <= 7 else 1
    bars = {}
    for c in codes + [bm]:
        cache = D.load_bars(c)[1]
        _, bars[c] = D.update_bars(c, months if len(cache) >= 60 else 4)
    if not any(b["d"] == today for b in bars[bm]):
        print(f"{today} 非交易日或尚無資料，結束")
        return
    cal = [b["d"] for b in bars[bm]]
    inst = D.update_inst(cal[-6:], codes)
    idx = {c: by_date(bars[c]) for c in codes + [bm]}
    prev_d = cal[-2]

    A = get_acct("A", cfg, today)
    keep = [o for o in A["pending"] if o.get("sig_d", 0) >= today]  # 同一天重跑：今天的單留到明天
    for o in [o for o in A["pending"] if o.get("sig_d", 0) < today]:
        b, pc = idx[o["code"]].get(today), idx[o["code"]].get(prev_d)
        if b and b["o"]:
            t = S.fill(A, o, b["o"], today, pc["c"] if pc else None, cfg, "開盤")
            log(A, f"{o['code']} {o['side']} {'成交' if t['ok'] else '失敗：' + t['fail']} {t.get('qty', '')}@{t.get('fill', b['o'])}")
    A["pending"] = []
    for c in codes:
        if today not in idx[c] or any(o["code"] == c for o in keep):
            continue
        hist = [b for b in bars[c] if b["d"] <= today]
        o, why = S.decide(A, c, hist, bar_q(idx[c][today]), inst, today, 270, True, cfg)
        log(A, f"{c} {why}" + (f" → 明日開盤{'買' if o['side'] == 'buy' else '賣'}" if o else ""))
        if o:
            A["pending"].append(o)
    A["pending"] += keep
    closes = {c: idx[c][today]["c"] for c in codes if today in idx[c]}
    S.mark(A, today, closes)
    S.save_account(A)
    d_eq = live_d(cfg, today)

    # 三帳戶 + 0050 淨值（只有這個 job 寫 equity.json 和報表）
    eqp = os.path.join(HERE, "state", "equity.json")
    E = json.load(open(eqp, encoding="utf-8")) if os.path.exists(eqp) else {"bench": None, "rows": {}}
    if not E["bench"]:
        px = idx[bm][today]["c"]
        sh = int(cfg["capital"] // (px * (1 + cfg["fee_rate"])))
        E["bench"] = dict(d=today, shares=sh, cash=cfg["capital"] - sh * px - max(cfg["fee_min"], round(sh * px * cfg["fee_rate"])))
    row = {"A": round(S.equity(A, closes))}
    for k in ("B", "C"):
        a = S.load_account(k)
        row[k] = round(S.equity(a, closes)) if a else cfg["capital"]
    if d_eq is not None:
        row["D"] = d_eq
    row[bm] = round(E["bench"]["cash"] + E["bench"]["shares"] * idx[bm][today]["c"])
    E["rows"][str(today)] = row
    with open(eqp, "w", encoding="utf-8") as f:
        json.dump(E, f, ensure_ascii=False, indent=1)
    write_live_report(cfg)


def live_d(cfg, today):
    """D：用新規則在整個股票池上，從 start 日起完整重算（每天結果可重現、無未來資料）。回傳今日淨值。"""
    import fastbt as F
    import fetch_universe as U
    import opt as O
    import opt2 as P
    set_ = cfg["D"].get("universe", "u50")
    try:
        ok = U.update_live(today, set_)
    except Exception as e:  # noqa: BLE001
        print(f"[D] 股票池資料更新失敗：{e}")
        return None
    if not ok:
        print("[D] 今日無股票池資料")
        return None
    cal, stocks, bench, _ = O.load_universe(U.DIRS[set_])
    F.register(stocks, bench)
    g = {k: (tuple(v) if isinstance(v, list) else v) for k, v in cfg["D"]["rules"].items()}
    params = P.to_params(g) if "tp" in g else O.to_params(g)
    R = F.run(stocks, cal, params, start=cfg["D"]["start"], capital=cfg["capital"])
    a = dict(name="D", desc=DESC["D"], start_d=cfg["D"]["start"], capital=cfg["capital"], cash=None,
             pos={c: dict(shares=q["sh"], avg=q["avg"], tranches=q["tr"], stage=q["stage"]) for c, q in R.pos.items()},
             pending=[dict(code=c, side=sd, reason=why) for c, sd, _, _, why in R.pending],
             trades=[dict(d=d, when="開盤", code=c, side=sd, qty=n, fill=fp, fee=fee, tax=tx, pnl=pnl, reason=why, ok=True)
                     for d, c, sd, n, fp, fee, tx, pnl, why in R.trades],
             equity=[[d, round(e)] for d, e in R.equity], last_day={}, log=[])
    a["cash"] = round(R.equity[-1][1] - sum(q["sh"] * q["lastc"] for q in R.pos.values()))
    S.save_account(a)
    for c, sd, _, _, why in R.pending:
        print(f"[D] 明日開盤{'買進' if sd == 'buy' else '賣出'} {c}：{why}")
    return round(R.equity[-1][1])


def wait_until(h, m):
    while True:
        n = D.now_tpe()
        if (n.hour, n.minute) >= (h, m):
            return n
        time.sleep(min(30, max(1, (h * 60 + m - n.hour * 60 - n.minute) * 60 - n.second)))


def live_b(cfg):
    n = D.now_tpe()
    if n.weekday() >= 5:
        return
    today = D.ymd(n.date())
    B = get_acct("B", cfg, today)
    if (n.hour, n.minute) < (12, 30):
        log(B, f"{n:%H:%M} 啟動太早（應在 12:30～13:20 之間），略過，避免空等到逾時")
        S.save_account(B)
        return
    n = wait_until(13, 20)
    if (n.hour, n.minute) > (13, 27):
        log(B, f"排程 {n:%H:%M} 才啟動，來不及收盤集合競價，今日略過")
        S.save_account(B)
        return
    cache, inst = cached(cfg)
    orders, prevs = [], {}
    for c in cfg["codes"]:
        mkt, bars = cache[c]
        if len(bars) < 40:
            log(B, f"{c} 歷史資料不足（等 17:00 的 A 工作建立快取）")
            continue
        q = D.quote(c, mkt or "tse")
        if not q or not q["price"] or q["d"] != today:
            log(B, f"{c} 無今日報價（休市？）")
            continue
        prevs[c] = q["prev"]
        nn = D.now_tpe()
        mins = max(0, min(270, nn.hour * 60 + nn.minute - 540))
        hist = [b for b in bars if b["d"] < today]
        o, why = S.decide(B, c, hist, q, inst, today - 1, mins, False, cfg)
        log(B, f"{c} {q['t'][:5]} 價 {q['price']}（{q.get('src')}） {why}" + (" → 收盤成交" if o else ""))
        if o:
            orders.append((o, mkt))
        time.sleep(1)
    if orders:
        wait_until(13, 36)
        for o, mkt in orders:
            q = D.quote(o["code"], mkt or "tse")
            if not q or q.get("src") != "mis" or q["t"] < "13:30":
                wait_until(13, 50)  # mis 取不到時，等延遲報價也到收盤
                q = D.quote(o["code"], mkt or "tse")
            px = q["price"] if q and q["t"] >= "13:30" else None
            if not px:
                log(B, f"{o['code']} 取不到收盤價，未成交")
                continue
            t = S.fill(B, o, px, today, prevs.get(o["code"]), cfg, "收盤")
            log(B, f"{o['code']} {o['side']} {'成交' if t['ok'] else '失敗：' + t['fail']} {t.get('qty', '')}@{t.get('fill', px)}")
    S.save_account(B)


def live_c(cfg):
    n = D.now_tpe()
    if n.weekday() >= 5:
        return
    today = D.ymd(n.date())
    C = get_acct("C", cfg, today)
    mins = n.hour * 60 + n.minute - 540
    if mins < 5 or mins > 260:
        log(C, f"{n:%H:%M} 不在盤中檢查時段，略過")
        S.save_account(C)
        return
    cache, inst = cached(cfg)
    for c in cfg["codes"]:
        mkt, bars = cache[c]
        if len(bars) < 40:
            log(C, f"{c} 歷史資料不足（等 17:00 的 A 工作建立快取）")
            continue
        q = D.quote(c, mkt or "tse")
        if not q or not q["price"] or q["d"] != today:
            log(C, f"{c} 無今日報價（休市？）")
            continue
        hist = [b for b in bars if b["d"] < today]
        if C["last_day"].get(c) == today:
            continue
        o, px = S.intraday_stop(C, c, hist, q, cfg)
        if o:
            why = o["reason"]
        else:
            o, why = S.decide(C, c, hist, q, inst, today - 1, mins, False, cfg)
            px = q["price"]
        msg = f"{c} {n:%H:%M} 價 {q['price']}（{q.get('src')}） {why}"
        if o:
            t = S.fill(C, o, px, today, q["prev"], cfg, f"{n:%H:%M}")
            msg += f" → {o['side']} {'成交' if t['ok'] else '失敗：' + t['fail']} {t.get('qty', '')}@{t.get('fill', px)}"
        log(C, msg)
        time.sleep(1)
    S.save_account(C)


# ==================== 報表 ====================
def fmt_d(d):
    s = str(d)
    return f"{s[:4]}/{s[4:6]}/{s[6:]}"


def series_stats(s, capital):
    eq = [e for _, e in s] or [capital]
    peak, mdd = eq[0], 0.0
    for e in eq:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    return eq[-1], eq[-1] / capital - 1, mdd


def render_report(title, cfg, accts, series, note=""):
    bm = cfg["benchmark"]
    cap = cfg["capital"]
    L = [f"# 紙上交易{title}", "", f"標的：{'、'.join(cfg['codes'])}　本金：{cap:,.0f}　每檔 1/3 額度分 {cfg['tranches']} 份　"
         f"手續費 {cfg['fee_rate'] * 100:.4f}%（最低 {cfg['fee_min']}）、證交稅 {cfg['tax_rate'] * 100:.1f}%、滑價 {cfg['slippage'] * 100:.1f}%", ""]
    if note:
        L += [f"> {note}", ""]
    L += ["| 帳戶 | 做法 | 淨值 | 報酬 | 最大回撤 | 成交 (買/賣) | 勝率 | 已實現損益 | 成本合計 | 未成交 |",
          "|---|---|---:|---:|---:|---|---:|---:|---:|---:|"]
    for k, a in accts.items():
        eq, ret, mdd = series_stats(series.get(k) or [], cap)
        st = S.stats(a)
        win = f"{st['win'] * 100:.0f}%" if st["win"] is not None else "-"
        L.append(f"| {k} | {a['desc']} | {eq:,.0f} | {ret * 100:+.2f}% | {mdd * 100:.2f}% | {st['buys']}/{st['sells']} | {win} | "
                 f"{st['realized']:,.0f} | {st['costs']:,.0f} | {st['fails']} |")
    if series.get(bm):
        eq, ret, mdd = series_stats(series[bm], cap)
        L.append(f"| {bm} | 買進持有（對照） | {eq:,.0f} | {ret * 100:+.2f}% | {mdd * 100:.2f}% | 1/0 | - | - | - | - |")
    # 淨值曲線（mermaid）
    keys = [k for k in list(accts) + [bm] if series.get(k)]
    dates = sorted({d for k in keys for d, _ in series[k]})
    if len(dates) >= 2:
        step = max(1, len(dates) // 60)
        pick = dates[::step] + ([dates[-1]] if dates[-1] not in dates[::step] else [])
        L += ["", "## 淨值曲線", "", "```mermaid", "xychart-beta", f'  x-axis "{fmt_d(pick[0])} → {fmt_d(pick[-1])}" 1 --> {len(pick)}',
              '  y-axis "淨值（萬）"']
        for k in keys:
            m = dict(series[k])
            last, vals = cap, []
            for d in pick:
                last = m.get(d, last)
                vals.append(f"{last / 1e4:.1f}")
            L.append(f"  line [{', '.join(vals)}]")
        L += ["```", "", "線條順序：" + " / ".join(keys)]
    L += ["", "## 目前持倉", "", "| 帳戶 | 代號 | 股數 | 均價 | 份數 | 減碼階段 |", "|---|---|---:|---:|---:|---|"]
    for k, a in accts.items():
        for c, p in a["pos"].items():
            L.append(f"| {k} | {c} | {p['shares']:,} | {p['avg']:.2f} | {p['tranches']} | {['未減碼', '已賣 1/3', '已賣 2/3'][min(p['stage'], 2)]} |")
        for o in a.get("pending") or []:
            L.append(f"| {k} | {o['code']} | 待明日開盤{'買進' if o['side'] == 'buy' else '賣出'} | | | {o['reason']} |")
    L += ["", "## 最近成交", "", "| 帳戶 | 日期 | 時點 | 代號 | 買賣 | 股數 | 成交價 | 損益 | 原因 |", "|---|---|---|---|---|---:|---:|---:|---|"]
    allt = sorted([(t["d"], k, t) for k, a in accts.items() for t in a["trades"]], key=lambda x: (x[0], x[1]), reverse=True)[:25]
    for d, k, t in allt:
        side = "買" if t["side"] == "buy" else "賣"
        if t.get("ok"):
            L.append(f"| {k} | {fmt_d(d)} | {t.get('when', '')} | {t['code']} | {side} | {t['qty']:,} | {t['fill']} | "
                     f"{'' if t['pnl'] is None else format(t['pnl'], ',')} | {t['reason']} |")
        else:
            L.append(f"| {k} | {fmt_d(d)} | {t.get('when', '')} | {t['code']} | {side} | | | | ❌ {t['fail']}：{t['reason']} |")
    L += ["", "_僅為技術面規則的紙上模擬，不構成投資建議。_", ""]
    return "\n".join(L)


def write_live_report(cfg):
    eqp = os.path.join(HERE, "state", "equity.json")
    E = json.load(open(eqp, encoding="utf-8")) if os.path.exists(eqp) else {"rows": {}}
    accts = {}
    for k in ("A", "B", "C", "D"):
        a = S.load_account(k)
        if a:
            accts[k] = a
    series = {}
    for d, row in sorted(E["rows"].items()):
        for k, v in row.items():
            series.setdefault(k, []).append([int(d), v])
    md = render_report("（實盤模擬）", cfg, accts, series, note=(
        "A 每日 17:00 更新；B 每日 13:20 判斷、13:36 收盤價成交；C 盤中 9:30～12:30 每小時檢查。"
        "淨值以當日收盤價計算。GitHub 排程可能延遲，B 若 13:27 後才啟動會記為略過。"))
    with open(os.path.join(HERE, "REPORT.md"), "w", encoding="utf-8") as f:
        f.write(md)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["backtest", "live-a", "live-b", "live-c", "report", "probe"])
    ap.add_argument("--months", type=int, default=26)
    args = ap.parse_args()
    cfg = S.load_cfg()
    if args.cmd == "backtest":
        backtest(cfg, args.months)
    elif args.cmd == "live-a":
        live_a(cfg)
    elif args.cmd == "live-b":
        live_b(cfg)
    elif args.cmd == "live-c":
        live_c(cfg)
    elif args.cmd == "probe":
        import socket
        for i in range(6):
            t0 = time.time()
            try:
                ip = socket.gethostbyname("mis.twse.com.tw")
                q = D.quote("3037", "tse")
                print(f"MIS try{i} OK {time.time() - t0:.1f}s ip={ip} price={q and q['price']} t={q and q['t']} now={D.now_tpe():%H:%M:%S}")
            except Exception as e:  # noqa: BLE001
                print(f"MIS try{i} FAIL {time.time() - t0:.1f}s {e}")
            time.sleep(10)
    else:
        write_live_report(cfg)


if __name__ == "__main__":
    main()
