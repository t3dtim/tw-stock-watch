"""opt.py — 在股票池上找規則：訓練期隨機搜尋 + 鄰近參數穩健度，最後只看一次驗證期。

  python opt.py [--samples 3000]
"""
from __future__ import annotations
import argparse
import glob
import json
import os
import random
import time

import numpy as np

import data as D
import fastbt as F

HERE = os.path.dirname(os.path.abspath(__file__))
IS_START, IS_END = 20220101, 20250630
OOS_START, OOS_END = 20250701, 20261231
BENCH = "0050"

SPACE = dict(
    exitMA=[0, 5, 10, 20, 60],
    atrMult=[0, 2.0, 3.0, 4.0],
    rsiFail=[0, 45],
    lvl1=[True, False], lvl2=[True, False], instSell=[True, False],
    pull=[(40, 55), (30, 50), (35, 60), (45, 65)],
    nearMA=[0.03, 0.05],
    needGX=[True, False],
    rsiHot=[80, 90], extended=[0.08, 0.15],
    instVeto=[True, False], bearVeto=[True, False],
    trendMA=[20, 60],
    tranches=[1, 3],
    size=[(0.10, 10), (0.20, 5)],
)
WIDGET = dict(exitMA=10, atrMult=2.0, rsiFail=45, lvl1=True, lvl2=True, instSell=True, pull=(40, 55), nearMA=0.03,
              needGX=True, rsiHot=80, extended=0.08, instVeto=True, bearVeto=True, trendMA=20, tranches=3, size=(0.10, 10))


def to_params(g):
    p = {k: v for k, v in g.items() if k not in ("pull", "size")}
    p["pullLo"], p["pullHi"] = g["pull"]
    p["posPct"], p["maxPos"] = g["size"]
    p["sizing"] = "equity"
    return p


def load_universe(sub="universe"):
    bars, inst = {}, {}
    for f in sorted(glob.glob(os.path.join(HERE, "data", sub, "chunk_*.json"))):
        r = json.load(open(f, encoding="utf-8"))
        for d, m in r["bars"].items():
            if m:
                bars[int(d)] = m
        for d, m in r["inst"].items():
            inst[int(d)] = m
    cal = sorted(bars)
    codes = sorted({c for m in bars.values() for c in m})
    stocks, bench = [], None
    for c in codes:
        rows = [dict(d=d, o=bars[d][c][0], h=bars[d][c][1], l=bars[d][c][2], c=bars[d][c][3], v=bars[d][c][4]) for d in cal if c in bars[d]]
        rows = D.adjust_splits(rows)
        if len(rows) < 120:
            continue
        s = F.Stock(c, *[[x[k] for x in rows] for k in ("d", "o", "h", "l", "c", "v")], inst)
        if c == BENCH:
            bench = s
        else:
            stocks.append(s)
    return cal, stocks, bench, inst


def evaluate(stocks, cal, g, start, end):
    R = F.run(stocks, cal, to_params(g), start=start, end=end)
    return F.metrics(R), R


def score(m):
    if not m or m["n"] < 40:
        return -9
    return m["calmar"]


def neighbors(g):
    for k, vals in SPACE.items():
        i = vals.index(g[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                yield {**g, k: vals[j]}


def bh(s, start, end, capital=1_000_000):
    m = (s.d >= start) & (s.d <= end)
    c = s.c[m]
    eq = capital * c / c[0]
    peak = np.maximum.accumulate(eq)
    yrs = len(eq) / 245
    return dict(ret=eq[-1] / capital - 1, cagr=(eq[-1] / capital) ** (1 / yrs) - 1, mdd=(eq / peak - 1).min())


def ew_bh(stocks, start, end):
    rs = []
    for s in stocks:
        m = (s.d >= start) & (s.d <= end)
        if m.sum() > 50 and s.d[m][0] <= start + 100:
            rs.append(s.c[m][-1] / s.c[m][0] - 1)
    return float(np.mean(rs)), len(rs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    t0 = time.time()
    cal, stocks, bench, inst = load_universe()
    F.register(stocks)
    print(f"股票 {len(stocks)} 檔，交易日 {len(cal)}（{cal[0]}～{cal[-1]}），載入 {time.time() - t0:.0f}s", flush=True)

    random.seed(a.seed)
    seen, res = set(), []

    def test(g):
        key = json.dumps(g, sort_keys=True)
        if key in seen:
            return None
        seen.add(key)
        m, _ = evaluate(stocks, cal, g, IS_START, IS_END)
        res.append((score(m), g, m))
        return m

    test(WIDGET)
    for i in range(a.samples):
        test({k: random.choice(v) for k, v in SPACE.items()})
        if i % 250 == 0:
            best = max(res, key=lambda x: x[0])
            print(f"  {i}/{a.samples} best calmar {best[0]:.2f} {time.time() - t0:.0f}s", flush=True)
    # 由前 15 名做局部搜尋（逐一改變單一參數）
    for _ in range(3):
        top = sorted(res, key=lambda x: -x[0])[:15]
        for _, g, _ in top:
            for nb in neighbors(g):
                test(nb)
    print(f"共測試 {len(res)} 組，{time.time() - t0:.0f}s", flush=True)

    # 穩健度：前 30 名，計算所有鄰居的中位數分數
    by_key = {json.dumps(g, sort_keys=True): s for s, g, _ in res}
    top = sorted(res, key=lambda x: -x[0])[:30]
    robust = []
    for s, g, m in top:
        ns = []
        for nb in neighbors(g):
            k = json.dumps(nb, sort_keys=True)
            if k not in by_key:
                mm, _ = evaluate(stocks, cal, nb, IS_START, IS_END)
                by_key[k] = score(mm)
            ns.append(by_key[k])
        robust.append((float(np.median(ns)), s, g, m))
    robust.sort(key=lambda x: -x[0])

    out = dict(universe=[s.code for s in stocks], cal=[cal[0], cal[-1]], tested=len(res), IS=[IS_START, IS_END], OOS=[OOS_START, OOS_END])
    rows = []
    cands = [("widget 原規則", WIDGET)] + [(f"穩健第{i + 1}", r[2]) for i, r in enumerate(robust[:5])] + \
            [("訓練期分數最高", sorted(res, key=lambda x: -x[0])[0][1])]
    for name, g in cands:
        mi, _ = evaluate(stocks, cal, g, IS_START, IS_END)
        mo, Ro = evaluate(stocks, cal, g, OOS_START, OOS_END)
        rb = next((r[0] for r in robust if r[2] == g), None)
        rows.append(dict(name=name, g={k: (list(v) if isinstance(v, tuple) else v) for k, v in g.items()}, IS=mi, OOS=mo, robust=rb))
    out["rows"] = rows
    out["bench"] = {"0050_IS": bh(bench, IS_START, IS_END), "0050_OOS": bh(bench, OOS_START, OOS_END),
                    "EW_IS": ew_bh(stocks, IS_START, IS_END), "EW_OOS": ew_bh(stocks, OOS_START, OOS_END)}
    # 參數敏感度：訓練期前 100 名中各參數值出現比例
    top100 = sorted(res, key=lambda x: -x[0])[:100]
    out["freq"] = {k: {str(v): sum(1 for _, g, _ in top100 if g[k] == v) for v in vals} for k, vals in SPACE.items()}
    os.makedirs(os.path.join(HERE, "opt"), exist_ok=True)
    with open(os.path.join(HERE, "opt", "result.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=float)
    for r in rows:
        i, o = r["IS"], r["OOS"]
        print(f"{r['name']:<10} IS calmar {i['calmar']:.2f} cagr {i['cagr']:+.1%} mdd {i['mdd']:.1%} n {i['n']} win {i['win']:.0%} pf {i['pf']:.2f} | "
              f"OOS cagr {o['cagr']:+.1%} ret {o['ret']:+.1%} mdd {o['mdd']:.1%} n {o['n']} win {o['win']:.0%} pf {o['pf']:.2f} expo {o['expo']:.0%}")
    print(out["bench"])
    print(f"總時間 {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
