"""opt2.py — 10 年、擴充股票池（含曾經的 0050 成分股）、加入新條件的規則搜尋。
找出不同勝率門檻下的最佳規則（勝率 vs 風險調整後報酬的取捨），訓練期 2017–2022，驗證期 2023–2026。

  python opt2.py [--samples 6000]
"""
from __future__ import annotations
import argparse
import json
import os
import random
import time

import numpy as np

import fastbt as F
import opt as O

HERE = os.path.dirname(os.path.abspath(__file__))
IS_START, IS_END = 20170101, 20221231
OOS_START, OOS_END = 20230101, 20261231
MIN_N = 80
FLOORS = [0.0, 0.30, 0.40, 0.50, 0.60]

SPACE = dict(O.SPACE)
SPACE.update(
    entry=["pull", "break", "both"],
    mktMA=[0, 60, 120],
    rsN=[0, 60],
    align=[False, True],
    volK=[0.0, 1.2],
    trustBuy=[False, True],
    tp=[(0.0, False), (0.10, True), (0.15, True), (0.25, True), (0.25, False), (0.40, False)],
    beAfter=[0.0, 0.05, 0.10, 0.20],
    timeStop=[0, 10, 20, 40],
    initStop=[0.0, 1.5, 2.5],
)
D_RULES = None


def to_params(g):
    p = O.to_params({k: v for k, v in g.items() if k != "tp"})
    p["tpPct"], p["tpAll"] = g["tp"]
    return p


def ev(stocks, cal, g, a, b):
    R = F.run(stocks, cal, to_params(g), start=a, end=b)
    return F.metrics(R)


def neighbors(g):
    for k, vals in SPACE.items():
        i = vals.index(g[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                yield {**g, k: vals[j]}


def key(g):
    return json.dumps({k: (list(v) if isinstance(v, tuple) else v) for k, v in sorted(g.items())})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=6000)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    t0 = time.time()
    cal, stocks, bench, inst = O.load_universe("universe_ext")
    F.register(stocks, bench)
    print(f"股票 {len(stocks)} 檔，交易日 {len(cal)}（{cal[0]}～{cal[-1]}），載入 {time.time() - t0:.0f}s", flush=True)
    base = {**{k: v[0] for k, v in SPACE.items()}}
    d_rules = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))["D"]["rules"]
    D = {**base, **{k: (tuple(v) if isinstance(v, list) else v) for k, v in d_rules.items()},
         "entry": "pull", "mktMA": 0, "rsN": 0, "align": False, "volK": 0.0, "trustBuy": False, "tp": (0.0, False),
         "beAfter": 0.0, "timeStop": 0, "initStop": 0.0}
    W = {**D, **{k: (tuple(v) if isinstance(v, list) else v) for k, v in O.WIDGET.items()}}

    random.seed(a.seed)
    res = {}

    def test(g):
        k = key(g)
        if k not in res:
            res[k] = (g, ev(stocks, cal, g, IS_START, IS_END))
        return res[k][1]

    def calmar(m, floor=0.0):
        if not m or m["n"] < MIN_N or m["win"] < floor:
            return -9
        return m["calmar"]

    test(W)
    test(D)
    for i in range(a.samples):
        test({k: random.choice(v) for k, v in SPACE.items()})
        if i % 500 == 0:
            print(f"  {i}/{a.samples} {time.time() - t0:.0f}s", flush=True)
    # 每個勝率門檻各做局部搜尋
    for fl in FLOORS:
        for _ in range(2):
            top = sorted(res.values(), key=lambda x: -calmar(x[1], fl))[:8]
            for g, _ in top:
                for nb in neighbors(g):
                    test(nb)
    print(f"共測試 {len(res)} 組，{time.time() - t0:.0f}s", flush=True)

    out = dict(universe=[s.code for s in stocks], cal=[cal[0], cal[-1]], tested=len(res), IS=[IS_START, IS_END], OOS=[OOS_START, OOS_END], rows=[])

    def row(name, g, fl=None, rob=None):
        mi = res[key(g)][1] if key(g) in res else ev(stocks, cal, g, IS_START, IS_END)
        mo = ev(stocks, cal, g, OOS_START, OOS_END)
        mf = ev(stocks, cal, g, IS_START, OOS_END)
        out["rows"].append(dict(name=name, floor=fl, robust=rob, g={k: (list(v) if isinstance(v, tuple) else v) for k, v in g.items()},
                                IS=mi, OOS=mo, FULL=mf))
        print(f"{name:<14} IS calmar {mi['calmar']:.2f} cagr {mi['cagr']:+.1%} mdd {mi['mdd']:.1%} n {mi['n']} win {mi['win']:.0%} pf {mi['pf']:.2f} | "
              f"OOS cagr {mo['cagr']:+.1%} mdd {mo['mdd']:.1%} n {mo['n']} win {mo['win']:.0%} pf {mo['pf']:.2f} | 10y cagr {mf['cagr']:+.1%} mdd {mf['mdd']:.1%}", flush=True)

    row("widget 原規則", W)
    row("D（5 年版）", D)
    for fl in FLOORS:
        top = [x for x in sorted(res.values(), key=lambda x: -calmar(x[1], fl))[:12] if calmar(x[1], fl) > -9]
        best, best_r = None, -99
        for g, m in top:  # 穩健度：鄰居的中位數（鄰居也要符合勝率門檻才算分）
            ns = [calmar(test(nb), fl) for nb in neighbors(g)]
            r = float(np.median(ns))
            if r > best_r:
                best, best_r = g, r
        if best:
            row(f"勝率≥{fl:.0%}", best, fl, best_r)
    out["bench"] = {"0050_IS": O.bh(bench, IS_START, IS_END), "0050_OOS": O.bh(bench, OOS_START, OOS_END), "0050_10y": O.bh(bench, IS_START, OOS_END),
                    "EW_IS": O.ew_bh(stocks, IS_START, IS_END), "EW_OOS": O.ew_bh(stocks, OOS_START, OOS_END)}
    print(out["bench"])
    # 勝率 vs Calmar 散佈（訓練期）供參考
    pts = [(m["win"], m["calmar"]) for g, m in res.values() if m and m["n"] >= MIN_N]
    out["frontier"] = {f"{w:.2f}": max([c for x, c in pts if x >= w], default=None) for w in np.arange(0.2, 0.75, 0.05)}
    os.makedirs(os.path.join(HERE, "opt"), exist_ok=True)
    with open(os.path.join(HERE, "opt", "result10y.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=float)
    print(f"總時間 {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
