"""data.py — 抓證交所 / 櫃買中心資料，並快取在 papertrade/data/（同 widget 的資料來源）。"""
from __future__ import annotations
import datetime as dt
import json
import os
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
TPE = dt.timezone(dt.timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (tw-stock-watch papertrade)", "Accept": "application/json"}
SLEEP = 2.5  # 證交所對頻繁請求會封鎖 IP，每次請求間隔


def now_tpe() -> dt.datetime:
    return dt.datetime.now(TPE)


def ymd(d: dt.date) -> int:
    return d.year * 10000 + d.month * 100 + d.day


def num(s):
    if s is None:
        return None
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


def http_json(url, tries=4):
    err = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(5 * (k + 1))
    raise RuntimeError(f"GET 失敗 {url}: {err}")


def _load(name, default):
    p = os.path.join(DATA, name)
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    return default


def _save(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


# ---------- 日 K ----------
def _month_twse(code, y, m):
    j = http_json(f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={y}{m:02d}01&stockNo={code}&response=json")
    if j.get("stat") != "OK":
        return None
    return [(r, 1000) for r in j.get("data") or []]


def _month_tpex(code, y, m):
    j = http_json(f"https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?code={code}&date={y}/{m:02d}/01&response=json")
    t = (j.get("tables") or [{}])[0]
    return [(r, 1) for r in t.get("data") or []]


def _parse(rows):
    out = {}
    for r, div in rows:
        c = num(r[6])
        if c is None:
            continue
        ry, rm, rd = [int(x) for x in str(r[0]).strip().replace("＊", "").split("/")]
        d = (ry + 1911) * 10000 + rm * 100 + rd
        out[d] = dict(d=d, o=num(r[3]), h=num(r[4]), l=num(r[5]), c=c, v=(num(r[1]) or 0) / div)
    return out


def month_bars(code, mkt, y, m):
    rows = _month_twse(code, y, m) if mkt == "tse" else _month_tpex(code, y, m)
    return _parse(rows or [])


def detect_market(code):
    t = now_tpe()
    for back in range(3):  # 本月可能還沒有交易日，往前找
        y, m = t.year, t.month - back
        while m <= 0:
            m += 12
            y -= 1
        try:
            if _month_twse(code, y, m):
                return "tse"
        except Exception:  # noqa: BLE001
            pass
        time.sleep(SLEEP)
        try:
            if _month_tpex(code, y, m):
                return "otc"
        except Exception:  # noqa: BLE001
            pass
        time.sleep(SLEEP)
    raise RuntimeError(f"{code} 查不到上市或上櫃資料")


def adjust_splits(bars):
    """還原分割 / 減資：台股漲跌幅上限 10%，收盤跳動超過 11% 必是除權類事件（例：0050 2025/6 一拆四）。
    以「前收 / 當日開盤」為比例（接近整數時取整數），調整事件前的價格與量。快取保留原始資料。"""
    out = [dict(b) for b in bars]
    for i in range(len(out) - 1, 0, -1):
        pc, b = out[i - 1]["c"], out[i]
        ref = b["o"] or b["c"]
        if 0.88 <= pc / b["c"] <= 1.13:  # 收盤對收盤在漲跌幅內 → 不是除權事件
            continue
        r = pc / ref
        if abs(r - round(r)) < 0.05 * r and round(r) >= 2:
            r = float(round(r))
        print(f"  還原事件 {b['d']}：比例 {r:.4f}")
        for x in out[:i]:
            for k in ("o", "h", "l", "c"):
                if x[k]:
                    x[k] = round(x[k] / r, 4)
            x["v"] = x["v"] * r
    return out


def load_bars(code):
    """回傳 (mkt, bars)；只讀快取（已還原分割）。"""
    c = _load(f"bars_{code}.json", None)
    return (c["mkt"], adjust_splits(c["bars"])) if c else (None, [])


def update_bars(code, months):
    """下載最近 months 個月日 K，合併進快取。回傳 (mkt, bars)。"""
    c = _load(f"bars_{code}.json", None)
    mkt = c["mkt"] if c else detect_market(code)
    rows = {b["d"]: b for b in (c["bars"] if c else [])}
    t = now_tpe()
    y, m = t.year, t.month
    for i in range(months):
        try:
            rows.update({k: v for k, v in month_bars(code, mkt, y, m).items()})
        except Exception as e:  # noqa: BLE001
            print(f"  {code} {y}-{m:02d} 失敗: {e}")
        m -= 1
        if m == 0:
            m, y = 12, y - 1
        time.sleep(SLEEP)
    bars = [rows[k] for k in sorted(rows)]
    _save(f"bars_{code}.json", dict(mkt=mkt, bars=bars))
    return mkt, adjust_splits(bars)


# ---------- 法人（T86，僅上市）----------
def load_inst():
    return {int(k): v for k, v in _load("inst.json", {}).items()}


def fetch_t86(d: int, codes):
    """回傳 {code: [外資張, 投信張] or None}；尚未公布 / 休市回傳 None。"""
    j = http_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d}&selectType=ALLBUT0999&response=json")
    if not j or j.get("stat") != "OK" or not j.get("data") or not j.get("fields"):
        return None
    fields = j["fields"]
    fi = next((i for i, x in enumerate(fields) if "外陸資買賣超" in x), -1)
    if fi < 0:  # 舊格式（約 2017 年底前）：「外資買賣超股數」
        fi = next((i for i, x in enumerate(fields) if "外資" in x and "買賣超" in x and "自營" not in x), -1)
    ti = next((i for i, x in enumerate(fields) if "投信買賣超" in x), -1)
    if fi < 0 or ti < 0:
        print(f"  T86 {d} 欄位無法辨識：{fields}")
    if fi < 0 or ti < 0:
        return None
    m = {c: None for c in codes}
    for row in j["data"]:
        c = str(row[0]).strip()
        if c in m:
            m[c] = [(num(row[fi]) or 0) / 1000, (num(row[ti]) or 0) / 1000]
    return m


def update_inst(days, codes):
    """補齊 days 中缺的法人資料（快取裡沒有、或缺代號的日子）。"""
    inst = load_inst()
    for d in days:
        if d in inst and all(c in (inst[d] or {}) for c in codes):
            continue
        try:
            m = fetch_t86(d, codes)
            if m is not None:
                inst[d] = {**(inst.get(d) or {}), **m}
        except Exception as e:  # noqa: BLE001
            print(f"  T86 {d} 失敗: {e}")
        time.sleep(SLEEP)
    _save("inst.json", {str(k): inst[k] for k in sorted(inst)})
    return inst


# ---------- 即時報價（mis.twse.com.tw，同 widget）----------
def quote(code, mkt):
    """先用 mis（即時，同 widget）；連續失敗才退回 Yahoo（約延遲 20 分鐘，q['src'] 會標示）。"""
    for k in range(3):
        try:
            q = _quote_mis(code, mkt)
            if q:
                q["src"] = "mis"
                return q
        except Exception as e:  # noqa: BLE001
            print(f"  mis {code} 失敗 {k + 1}/3: {e}")
        time.sleep(5)
    try:
        return _quote_yahoo(code, mkt)
    except Exception as e:  # noqa: BLE001
        print(f"  yahoo {code} 失敗: {e}")
        return None


def _quote_yahoo(code, mkt):
    sfx = "TW" if mkt == "tse" else "TWO"
    j = http_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.{sfx}?interval=1m&range=1d", tries=2)
    m = j["chart"]["result"][0]["meta"]
    t = dt.datetime.fromtimestamp(m["regularMarketTime"], TPE)
    return dict(name=code, price=m.get("regularMarketPrice"), prev=m.get("chartPreviousClose"),
                o=None, h=m.get("regularMarketDayHigh"), l=m.get("regularMarketDayLow"),
                v=(m.get("regularMarketVolume") or 0) / 1000, t=t.strftime("%H:%M:%S"), d=ymd(t.date()), src=f"yahoo（{t:%H:%M} 延遲報價）")


def _quote_mis(code, mkt):
    j = http_json(f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={mkt}_{code}.tw&json=1&delay=0&_={int(time.time() * 1000)}", tries=1)
    arr = j.get("msgArray") or []
    if not arr:
        return None
    m = arr[0]

    def pos(s):
        x = num(s)
        return x if x and x > 0 else None

    def first(s):
        for p in str(s or "").split("_"):
            x = pos(p)
            if x:
                return x
        return None

    prev = pos(m.get("y"))
    price = pos(m.get("z")) or first(m.get("b")) or first(m.get("a"))
    if price and prev and abs(price / prev - 1) > 0.105:
        price = None
    return dict(name=str(m.get("n") or code), price=price, prev=prev, o=pos(m.get("o")), h=pos(m.get("h")), l=pos(m.get("l")),
                v=num(m.get("v")) or 0, t=str(m.get("t") or ""), d=int(m.get("d") or ymd(now_tpe())))
