#!/usr/bin/env python3
"""
tw_rsi_watch.py — 台股 RSI / 均線規則監測（證交所公開資料，只需 Python 3.9+ 標準函式庫）

用法:
  python3 tw_rsi_watch.py 3037                          # 監測欣興
  python3 tw_rsi_watch.py 3037 0050 --resist 3037=850 --stop 3037=700
  python3 tw_rsi_watch.py 3037 --port 8000              # 另開網頁儀表板 (手機連 http://電腦IP:8000)
  python3 tw_rsi_watch.py 3037 --once                   # 只跑一次就結束

資料來源:
  即時報價: mis.twse.com.tw (證交所基本市況報導，約 5 秒更新，非逐筆)
  歷史日線: www.twse.com.tw STOCK_DAY (上市) / www.tpex.org.tw (上櫃，best-effort)
注意: 僅供技術面參考，不構成投資建議。證交所 API 若請求太頻繁 (約 5 秒 3 次以上) 會暫時封鎖 IP。
"""
import argparse, html, json, ssl, threading, time, urllib.error, urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Taipei")

# ===== 規則門檻（可自行調整）=====
CFG = dict(
    rsi_fast=6, rsi_slow=12,
    rsi_bull=50,        # RSI12 多空分界
    rsi_hot=80,         # RSI6 曾衝上此值...
    rsi_cool=75,        # ...之後跌回此值以下 → 短線降溫
    rsi_cross_min=60,   # RSI6 死亡交叉需發生在此值以上才算數
    rsi_fail=45,        # RSI12 跌破此值 + 跌破 MA20 → 轉強失敗
    vol_ratio=1.3,      # 帶量: 預估量 > 5 日均量 x 此倍數
    poll_sec=20,        # 盤中更新間隔 (秒)，勿低於 10
)

UA = {"User-Agent": "Mozilla/5.0 (tw_rsi_watch)", "Accept": "application/json"}
_warned_ssl = False


def http_get(url, timeout=10):
    """抓 JSON。證交所憑證在部分 Python 版本驗證會失敗，失敗時改用不驗證的連線 (公開資料)。"""
    global _warned_ssl
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.URLError as e:
        if not isinstance(getattr(e, "reason", None), ssl.SSLError):
            raise
        if not _warned_ssl:
            print("[提醒] SSL 憑證驗證失敗，改用不驗證連線抓取公開資料")
            _warned_ssl = True
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return json.loads(r.read().decode("utf-8"))


def num(s):
    try:
        return float(str(s).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def roc_date(s):
    y, m, d = s.strip().split("/")
    return date(int(y) + 1911, int(m), int(d))


# ===== 資料抓取 =====
def quote(code, mkt):
    url = (f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={mkt}_{code}.tw"
           f"&json=1&delay=0&_={int(time.time() * 1000)}")
    arr = http_get(url).get("msgArray") or []
    if not arr:
        return None
    m = arr[0]
    pos = lambda s: (lambda x: x if x and x > 0 else None)(num(s))  # "-"、"0.0000"(市價單) 都視為無效
    first = lambda s: next((x for x in map(pos, (s or "").split("_")) if x), None)
    prev = pos(m.get("y"))
    # 優先順序: 最新成交價 → 最佳買價 → 最佳賣價 (漲跌停時五檔會出現 0 = 市價單，需略過)
    price = pos(m.get("z")) or first(m.get("b")) or first(m.get("a"))
    if price and prev and abs(price / prev - 1) > 0.105:  # 超出 ±10% 漲跌幅 → 異常資料
        price = None
    d = m.get("d") or datetime.now(TZ).strftime("%Y%m%d")
    return dict(name=m.get("n", code), price=price, prev=prev, o=pos(m.get("o")),
                h=pos(m.get("h")), l=pos(m.get("l")), v=num(m.get("v")), t=m.get("t", ""),
                d=date(int(d[:4]), int(d[4:6]), int(d[6:])))


def detect_market(code):
    for mkt in ("tse", "otc"):
        try:
            if quote(code, mkt):
                return mkt
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError(f"{code}: 查不到即時報價 (代號錯誤或網路被擋?)")


def history(code, mkt, months=5):
    rows = {}
    d = datetime.now(TZ).date().replace(day=1)
    for _ in range(months):
        try:
            if mkt == "tse":
                j = http_get(f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
                             f"?date={d:%Y%m%d}&stockNo={code}&response=json")
                data, vol_div = j.get("data") or [], 1000  # 成交股數 → 張
            else:  # 上櫃 (未經完整驗證)
                j = http_get(f"https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock"
                             f"?code={code}&date={d:%Y/%m/%d}&response=json")
                data, vol_div = ((j.get("tables") or [{}])[0].get("data") or []), 1  # 已是張
            for r in data:
                c = num(r[6])
                if c is None:  # 當日無成交
                    continue
                rows[roc_date(r[0])] = dict(o=num(r[3]), h=num(r[4]), l=num(r[5]), c=c,
                                            v=(num(r[1]) or 0) / vol_div)
        except Exception as e:
            print(f"[警告] {code} {d:%Y-%m} 歷史資料抓取失敗: {e}")
        d = (d - timedelta(days=1)).replace(day=1)
        time.sleep(2.5)  # 避免被證交所封鎖
    return [dict(d=k, **rows[k]) for k in sorted(rows)]


# ===== 指標 =====
def rsi_series(closes, n):
    """Wilder 平滑 RSI (多數券商 App 的算法)。"""
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    g = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    l = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(l[:n]) / n
    val = lambda a, b: 50.0 if a == b == 0 else (100.0 if b == 0 else 100 - 100 / (1 + a / b))
    out[n] = val(ag, al)
    for i in range(n + 1, len(closes)):
        ag = (ag * (n - 1) + g[i - 1]) / n
        al = (al * (n - 1) + l[i - 1]) / n
        out[i] = val(ag, al)
    return out


def sma(xs, n, back=0):
    end = len(xs) - back
    return sum(xs[end - n:end]) / n if end >= n else None


def session_minutes(now):
    """09:00 起算已交易分鐘數 (0~270)。"""
    m = (now.hour * 60 + now.minute) - 9 * 60
    return max(0, min(270, m))


# 台股日內累積量能大致比例 (開盤量集中、13:25~13:30 收盤集合競價約占 7~8%)，粗估用
_VOL_CURVE = [(0, 0.0), (5, 0.08), (15, 0.15), (30, 0.22), (60, 0.34), (120, 0.53),
              (180, 0.68), (240, 0.84), (265, 0.92), (270, 1.0)]


def vol_fraction(mins):
    for (m0, f0), (m1, f1) in zip(_VOL_CURVE, _VOL_CURVE[1:]):
        if mins <= m1:
            return f0 + (f1 - f0) * (mins - m0) / (m1 - m0)
    return 1.0


def in_session(now):
    return now.weekday() < 5 and 9 * 60 <= now.hour * 60 + now.minute <= 13 * 60 + 35


def analyze(bars, q, cfg=CFG, resist=None, stop=None, now=None):
    """bars: 已合併今日即時價的日線。回傳指標與每條規則的成立狀態。"""
    now = now or datetime.now(TZ)
    c = [b["c"] for b in bars]
    r6, r12 = rsi_series(c, cfg["rsi_fast"]), rsi_series(c, cfg["rsi_slow"])
    price, today = c[-1], bars[-1]
    ma5, ma10, ma20, ma20p = sma(c, 5), sma(c, 10), sma(c, 20), sma(c, 20, 1)
    vma5 = sma([b["v"] for b in bars[:-1]], 5)
    mins = session_minutes(now) if q["d"] == now.date() else 270
    est_vol = today["v"] / vol_fraction(mins) if mins >= 5 and today["v"] else None
    o, h = today["o"] or price, today["h"] or price
    R6, R12, R6p, R12p = r6[-1], r12[-1], r6[-2], r12[-2]
    past6 = [x for x in r6[-6:-1] if x is not None]
    past20_c, past20_r = c[-21:-1], [x for x in r6[-21:-1] if x is not None]

    bull = [
        ("RSI12 ≥ %d 且上升" % cfg["rsi_bull"], R12 is not None and R12p is not None and R12 >= cfg["rsi_bull"] and R12 > R12p),
        ("RSI6 在 RSI12 之上", R6 is not None and R12 is not None and R6 > R12),
        ("價格站上 MA20 且 MA20 走平/上彎", ma20 is not None and ma20p is not None and price > ma20 and ma20 >= ma20p),
        ("預估量 > 5日均量 x%.1f" % cfg["vol_ratio"], est_vol is not None and vma5 and est_vol > vma5 * cfg["vol_ratio"]),
    ]
    if resist:
        bull.append(("突破壓力 %g" % resist, price > resist))

    up_shadow = h - max(o, price)
    bear = [
        ("warn", "RSI6 曾 ≥ %d，跌回 %d 以下" % (cfg["rsi_hot"], cfg["rsi_cool"]),
         bool(past6) and max(past6) >= cfg["rsi_hot"] and R6 is not None and R6 < cfg["rsi_cool"]),
        ("warn", "頂背離 (價創20日新高，RSI6 沒有)",
         bool(past20_c) and bool(past20_r) and price >= max(past20_c) and R6 is not None and R6 < max(past20_r)),
        ("alert", "RSI6 死亡交叉 RSI12 (≥%d)" % cfg["rsi_cross_min"],
         None not in (R6, R12, R6p, R12p) and R6p >= R12p and R6 < R12 and R6p >= cfg["rsi_cross_min"]),
        ("alert", "長上影線 / 爆量收黑",
         (up_shadow > price * 0.02 and up_shadow > 2 * max(abs(price - o), price * 0.003))
         or (price < o and est_vol is not None and vma5 and est_vol > vma5 * 1.5)),
        ("danger", "RSI12 < %d 且跌破 MA20" % cfg["rsi_fail"],
         R12 is not None and ma20 is not None and R12 < cfg["rsi_fail"] and price < ma20),
    ]
    if stop:
        bear.append(("danger", "跌破停損 %g" % stop, price < stop))

    return dict(price=price, prev=q["prev"], t=q["t"], name=q["name"],
                ma5=ma5, ma10=ma10, ma20=ma20, ma20_up=(ma20 or 0) >= (ma20p or 0),
                rsi6=R6, rsi12=R12, vol=today["v"], est_vol=est_vol, vma5=vma5,
                bull=bull, bear=bear, bull_score=sum(1 for _, ok in bull if ok))


def merge_live(hist, q):
    bars = [dict(b) for b in hist if b["d"] < q["d"]]
    bars.append(dict(d=q["d"], o=q["o"], h=q["h"], l=q["l"], c=q["price"], v=q["v"] or 0))
    return bars


# ===== 輸出 =====
def f(x, d=2):
    return "-" if x is None else f"{x:,.{d}f}"


def verdict(a):
    lv = {lvl for lvl, _, ok in a["bear"] if ok}
    if "danger" in lv:
        return "danger", "🔴 轉弱/出場訊號"
    if "alert" in lv:
        return "alert", "🟠 動能轉弱，留意減碼"
    if "warn" in lv:
        return "warn", "🟡 短線過熱/背離警示"
    n = len(a["bull"])
    if a["bull_score"] >= n - 1:
        return "bull", "🟢 多方條件成立 %d/%d" % (a["bull_score"], n)
    return "neutral", "⚪ 中性 (多方 %d/%d)" % (a["bull_score"], n)


def print_line(code, a, fired):
    chg = (a["price"] - a["prev"]) / a["prev"] * 100 if a["prev"] else 0
    print(f"[{datetime.now(TZ):%H:%M:%S}] {code} {a['name']} {f(a['price'])} ({chg:+.2f}%) "
          f"RSI6 {f(a['rsi6'])} RSI12 {f(a['rsi12'])} MA20 {f(a['ma20'])}  {verdict(a)[1]}")
    for t in fired:
        print(f"    \a>>> 新觸發: {t}")


STATE = {}  # code -> dict(a=..., updated=...)
CSS = """body{margin:0;background:#0f1418;color:#e8edf1;font:16px/1.5 system-ui,-apple-system,"Noto Sans TC",sans-serif}
main{max-width:720px;margin:auto;padding:16px}h1{font-size:20px;margin:4px 0 12px}
.card{background:#182129;border-radius:12px;padding:16px;margin-bottom:14px}
.top{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px}
.px{font-size:34px;font-weight:700}.up{color:#ff5a5a}.dn{color:#2fd08a}.mut{color:#8fa1b0;font-size:13px}
.v{display:inline-block;padding:4px 10px;border-radius:8px;font-weight:600;margin:8px 0}
.v.bull{background:#123d2a}.v.neutral{background:#2a3540}.v.warn{background:#4a3d10}.v.alert{background:#5a3110}.v.danger{background:#5a1616}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;margin:8px 0}
.grid div{background:#0f1418;border-radius:8px;padding:6px 8px}.grid b{display:block;font-size:17px}
ul{list-style:none;padding:0;margin:6px 0}li{padding:3px 0}.ok{color:#e8edf1}.no{color:#5d6d7a}
h3{font-size:14px;margin:10px 0 0;color:#8fa1b0}"""


def render_html():
    cards = []
    for code, s in STATE.items():
        a = s["a"]
        chg = (a["price"] - a["prev"]) / a["prev"] * 100 if a["prev"] else 0
        cls, txt = verdict(a)
        e = html.escape
        bull = "".join(f'<li class="{"ok" if ok else "no"}">{"✅" if ok else "▫️"} {e(t)}</li>' for t, ok in a["bull"])
        icon = {"warn": "🟡", "alert": "🟠", "danger": "🔴"}
        bear = "".join(f'<li class="{"ok" if ok else "no"}">{icon[l] if ok else "▫️"} {e(t)}</li>' for l, t, ok in a["bear"])
        cards.append(f"""<div class="card"><div class="top"><div>{e(a['name'])} <span class="mut">{e(code)}</span></div>
<div class="mut">更新 {e(s['updated'])}（成交時間 {e(a['t'])}）</div></div>
<div class="px {'up' if chg >= 0 else 'dn'}">{f(a['price'])} <span style="font-size:18px">{chg:+.2f}%</span></div>
<div class="v {cls}">{e(txt)}</div>
<div class="grid"><div>RSI6<b>{f(a['rsi6'])}</b></div><div>RSI12<b>{f(a['rsi12'])}</b></div><div>MA20 {'↗' if a['ma20_up'] else '↘'}<b>{f(a['ma20'])}</b></div>
<div>MA5<b>{f(a['ma5'])}</b></div><div>MA10<b>{f(a['ma10'])}</b></div><div>預估量/5日均<b>{f(a['est_vol'],0)} / {f(a['vma5'],0)}</b></div></div>
<h3>多方確認</h3><ul>{bull}</ul><h3>空方警示</h3><ul>{bear}</ul></div>""")
    body = "".join(cards) or "<p>資料載入中…</p>"
    return f"""<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="15">
<title>RSI 監測</title><style>{CSS}</style></head><body><main><h1>RSI / 均線規則監測</h1>{body}
<p class="mut">盤中 RSI 以即時價暫代收盤價計算，以收盤值判斷較準。預估量依一般日內量能分布粗估，開盤前 30 分鐘誤差較大。僅供參考，非投資建議。</p></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        b = render_html().encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def parse_kv(items):
    out = {}
    for it in items or []:
        k, v = it.split("=")
        out[k.strip()] = float(v)
    return out


def main():
    ap = argparse.ArgumentParser(description="台股 RSI / 均線規則監測")
    ap.add_argument("codes", nargs="+", help="股票代號，例如 3037 0050")
    ap.add_argument("--resist", nargs="*", help="壓力價，例如 3037=850")
    ap.add_argument("--stop", nargs="*", help="停損價，例如 3037=700")
    ap.add_argument("--port", type=int, help="開啟網頁儀表板的 port，例如 8000")
    ap.add_argument("--once", action="store_true", help="只跑一次")
    args = ap.parse_args()
    resist, stop = parse_kv(args.resist), parse_kv(args.stop)

    if args.port:
        srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print(f"網頁儀表板: http://localhost:{args.port}  (手機請用 http://<這台電腦的區網IP>:{args.port})")

    stocks = {}
    for code in args.codes:
        mkt = detect_market(code)
        print(f"載入 {code} ({'上市' if mkt == 'tse' else '上櫃'}) 歷史日線…")
        stocks[code] = dict(mkt=mkt, hist=history(code, mkt), fired=set(), hist_day=datetime.now(TZ).date())
        if len(stocks[code]["hist"]) < 30:
            print(f"[警告] {code} 歷史資料只有 {len(stocks[code]['hist'])} 筆，RSI 可能不準")

    while True:
        now = datetime.now(TZ)
        for code, s in stocks.items():
            try:
                if s["hist_day"] != now.date() and now.hour >= 9:  # 跨日重抓歷史
                    s["hist"], s["hist_day"], s["fired"] = history(code, s["mkt"]), now.date(), set()
                q = quote(code, s["mkt"])
                if not q or q["price"] is None:
                    print(f"[{now:%H:%M:%S}] {code} 暫無報價")
                    continue
                a = analyze(merge_live(s["hist"], q), q, resist=resist.get(code), stop=stop.get(code), now=now)
                active = {t for _, t, ok in a["bear"] if ok} | {t for t, ok in a["bull"] if ok}
                fired = sorted(active - s["fired"])
                s["fired"] = active
                STATE[code] = dict(a=a, updated=f"{now:%H:%M:%S}")
                print_line(code, a, fired)
            except Exception as e:
                print(f"[{now:%H:%M:%S}] {code} 錯誤: {e}")
            time.sleep(1.5)
        if args.once:
            break
        time.sleep(CFG["poll_sec"] if in_session(now) else 300)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n結束監測")
