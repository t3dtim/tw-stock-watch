"""fetch_universe.py — 下載整個股票池的日 K（MI_INDEX，一天一個請求含全部上市股）與法人（T86）。

  python fetch_universe.py --chunk 0 --chunks 5 --start 20211201 --end 20261210
輸出 data/universe/chunk_{i}.json：{"bars": {yyyymmdd: {code: [o,h,l,c,張]}}, "inst": {yyyymmdd: {code: [外資張, 投信張]}}}
"""
from __future__ import annotations
import argparse
import datetime as dt
import json
import os
import time

import data as D

# 近似現行 0050 成分股（大型上市股，含 2026Q2 換股），加上 0050 本身當對照
UNIVERSE = """
2330 2454 2317 2308 3711 2383 2345 3037 2303 2891 2382 2881 2882 2412 2886 2884 2885 2357 3231 3017
2892 5880 2880 2887 2883 2890 2301 2379 3034 2395 3008 6669 2603 2912 1216 1101 1303 6505 4904 3045
2327 2059 3661 2408 2376 2356 3665 3443 8046 4958 2360 3653 6446 6285 0050
""".split()


# 擴充股票池：現行成分股 + 2016 年後曾在 0050 的公司（降低倖存者偏差）
FORMER = """
1102 1301 1326 1402 1476 1590 2002 2105 2207 2324 2354 2409 2474 2609 2615 2633 2801 2823 2888 3481
4938 5871 5876 6415 8454 9904 9910 6919
""".split()
SETS = {"u50": UNIVERSE, "ext": UNIVERSE + FORMER}
DIRS = {"u50": "universe", "ext": "universe_ext"}


def weekdays(start, end):
    d = dt.date(start // 10000, start // 100 % 100, start % 100)
    e = dt.date(end // 10000, end // 100 % 100, end % 100)
    while d <= e:
        if d.weekday() < 5:
            yield D.ymd(d)
        d += dt.timedelta(days=1)


def fetch_mi(d, codes):
    j = D.http_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d}&type=ALLBUT0999&response=json")
    if j.get("stat") != "OK":
        return None
    tables = j.get("tables") or []
    # 新格式：tables 裡找「每日收盤行情」；舊格式：fieldsN / dataN
    cands = [(t.get("fields") or [], t.get("data") or []) for t in tables if "收盤行情" in str(t.get("title", ""))]
    for k in range(1, 10):
        if f"fields{k}" in j:
            cands.append((j[f"fields{k}"], j.get(f"data{k}") or []))
    for fields, rows in cands:
        if "證券代號" not in fields or "收盤價" not in fields:
            continue
        ix = {f: fields.index(f) for f in ("證券代號", "成交股數", "開盤價", "最高價", "最低價", "收盤價")}
        out = {}
        for r in rows:
            c = str(r[ix["證券代號"]]).strip()
            if c not in codes:
                continue
            cl = D.num(r[ix["收盤價"]])
            if cl is None:
                continue
            out[c] = [D.num(r[ix["開盤價"]]), D.num(r[ix["最高價"]]), D.num(r[ix["最低價"]]), cl,
                      round((D.num(r[ix["成交股數"]]) or 0) / 1000, 3)]
        if out:
            return out
    return None


def update_live(d, set_="u50"):
    """每日收盤後：把當天整個股票池的日 K 與法人寫進 chunk_live.json（live-a 呼叫）。回傳是否為交易日。"""
    path = os.path.join(D.DATA, DIRS[set_], "chunk_live.json")
    res = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {"bars": {}, "inst": {}}
    codes = set(SETS[set_])
    m = fetch_mi(d, codes)
    time.sleep(D.SLEEP)
    if not m:
        return False
    res["bars"][str(d)] = m
    t = D.fetch_t86(d, list(codes))
    if t is not None:
        res["inst"][str(d)] = {c: v for c, v in t.items() if v}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(res, f, separators=(",", ":"))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunk", type=int, required=True)
    ap.add_argument("--chunks", type=int, required=True)
    ap.add_argument("--start", type=int, default=20211201)
    ap.add_argument("--end", type=int, default=D.ymd(D.now_tpe().date()))
    ap.add_argument("--set", default="u50", choices=list(SETS))
    a = ap.parse_args()
    days = list(weekdays(a.start, a.end))
    n = len(days)
    mine = days[n * a.chunk // a.chunks: n * (a.chunk + 1) // a.chunks]
    codes = set(SETS[a.set])
    path = os.path.join(D.DATA, DIRS[a.set], f"chunk_{a.chunk}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    res = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {"bars": {}, "inst": {}}
    t0 = time.time()
    for i, d in enumerate(mine):
        k = str(d)
        if k not in res["bars"]:
            try:
                m = fetch_mi(d, codes)
                time.sleep(D.SLEEP)
                if m is None:  # 休市
                    res["bars"][k] = None
                    continue
                res["bars"][k] = m
            except Exception as e:  # noqa: BLE001
                print(f"{d} MI_INDEX 失敗: {e}", flush=True)
                time.sleep(D.SLEEP)
                continue
        if res["bars"].get(k) and k not in res["inst"]:
            try:
                t = D.fetch_t86(d, list(codes))
                if t is not None:
                    res["inst"][k] = {c: v for c, v in t.items() if v}
            except Exception as e:  # noqa: BLE001
                print(f"{d} T86 失敗: {e}", flush=True)
            time.sleep(D.SLEEP)
        if i % 20 == 0:
            print(f"[{a.chunk}] {i + 1}/{len(mine)} {d} {time.time() - t0:.0f}s", flush=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(res, f, separators=(",", ":"))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(res, f, separators=(",", ":"))
    if a.set == "ext":  # 保持 git 裡的檔案小：休市日不存
        pass
    ok = sum(1 for v in res["bars"].values() if v)
    print(f"完成 chunk {a.chunk}: 交易日 {ok}，法人 {len(res['inst'])}，{time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
