// TW RSI Watch — Scriptable 版（iPhone 桌面小工具 + App 內儀表板）
// 小工具參數（長按小工具 → 編輯 → Parameter）格式：代號:壓力:停損:成本:進場日，多檔用逗號分隔
//   規則採回測版波段策略（與 Scripting 版相同），詳見 GitHub t3dtim/tw-stock-watch 的 README
//   有填成本 → 賣出建議；沒填成本 → 買進建議（例：2330:1200 只填壓力價）
//   例：2330:1200:1050:1100    或   2330:1200:1050:1100,0050    （不需要的欄位留空，如 2330::1050:1100）
//   有填成本才會顯示損益與賣出建議
// 停損採「固定停損」與「ATR 吊燈停損（持有後最高收盤 − 2×ATR）」取較高者，最高價從填入成本那天開始追蹤。
// 法人買賣超（外資、投信）每日收盤後公布，僅支援上市股票；第一次請在 App 內執行以下載近 5 日資料。
// 第一次請先在 Scriptable App 內執行一次（會下載並快取歷史日線，約 10 秒）。
// 僅供技術面參考，不構成投資建議。

const DEFAULT_PARAM = "3037"; // 實際持股請填在小工具的 Parameter（不寫在程式裡）
const CFG = {
  rsiFast: 6, rsiSlow: 12,
  rsiBull: 50,        // RSI12 多空分界
  rsiHot: 80,         // RSI6 曾衝上此值...
  rsiCool: 75,        // ...之後跌回此值以下 → 短線降溫
  rsiCrossMin: 60,    // 死亡交叉需發生在此值以上
  rsiFail: 45,        // RSI12 跌破 + 跌破 MA20 → 轉強失敗
  volRatio: 1.3,      // 帶量倍數
  months: 5,          // 歷史日線抓幾個月（MA60 / 60 日漲幅需要）
  notify: true,       // 新的警示 / 判斷改變時發通知
  liveSec: 15,        // App 內 LIVE 模式盤中更新間隔（秒），勿低於 10
  exitMA: 10,         // 移動停利線：收盤跌破此均線 → 出清（短線可改 5，波段可改 20）
  nearResist: 0.03,   // 距壓力 3% 以內算「接近壓力區」
  atrLen: 14,         // ATR 期數
  atrMult: 2,         // ATR 停損 = 持有後最高收盤 − 倍數 × ATR（短線 2、波段 3）
  instDays: 5,        // 法人買賣超看最近幾個交易日
  // ---- 買進判斷（沒填成本時顯示）----
  nearMA: 0.03,       // 拉回到 MA10/MA20 的 3% 以內算「拉回買點」
  pullLo: 40, pullHi: 55, // 近 5 日 RSI12 回檔到此區間
  extended: 0.08,     // 股價高於 MA10 超過 8% 算「離均線太遠」不追

  // ===== 回測版波段規則（82 檔 0050 成分股，2017–2026 日K）=====
  mktCode: "0050", mktMA: 60, rsLen: 60,        // 大盤濾網、相對強度
  band: 0.03,                                   // 拉回：距 MA10/MA20 ±3%
  r12Lo: 45, r12Hi: 65,                         // RSI12 近 5 日低點區間
  volBuy: 1.2,                                  // 量 > 前 5 日均量 ×1.2
  r6Max: 90, extMA10: 0.08,                     // 排除：RSI6 ≥ 90、高於 MA10 超過 8%
  entryAtr: 1.5,                                // 進場停損 = 進場價 − 1.5 × ATR(進場日)
  takeProfit: 0.25,                             // 停利 +25%
  beTrig: 0.05,                                 // 保本：曾漲 5% 後跌回成本
  timeStop: 40,                                 // 時間停損：持有 40 個交易日仍低於成本
  exitMA60: 60,                                 // 跌破 MA60 出場
  chandAtr: 4,                                  // 吊燈停損 = 持有期間最高收盤 − 4 × ATR
  warnNear: 0.03,                               // 距賣出線 / 停利 3% 內顯示「留意」
};

const UA = { "User-Agent": "Mozilla/5.0 (Scriptable)", "Accept": "application/json" };
const fm = FileManager.local();
const DIR = fm.joinPath(fm.documentsDirectory(), "tw_rsi_watch");
if (!fm.fileExists(DIR)) fm.createDirectory(DIR, true);

// ---------- 工具 ----------
function tpeNow() { // 轉成台北時間（以本機 Date 欄位表示）
  const d = new Date();
  return new Date(d.getTime() + (d.getTimezoneOffset() + 480) * 60000);
}
const ymd = d => d.getFullYear() * 10000 + (d.getMonth() + 1) * 100 + d.getDate();
const num = s => { if (s == null) return null; const x = parseFloat(String(s).replace(/,/g, "")); return isNaN(x) ? null : x; };
const pos = s => { const x = num(s); return x && x > 0 ? x : null; }; // "-"、"0.0000"(市價單) 視為無效
const first = s => { for (const p of String(s || "").split("_")) { const x = pos(p); if (x) return x; } return null; };
const f = (x, d = 2) => x == null ? "-" : x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const sleep = ms => new Promise(r => Timer.schedule(ms, false, r));
const readJSON = (name, dflt) => { const p = fm.joinPath(DIR, name); try { return fm.fileExists(p) ? JSON.parse(fm.readString(p)) : dflt; } catch (e) { return dflt; } };
const writeJSON = (name, obj) => fm.writeString(fm.joinPath(DIR, name), JSON.stringify(obj));
const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function getJSON(url) {
  const r = new Request(url);
  r.headers = UA;
  r.timeoutInterval = 10;
  return await r.loadJSON();
}

// ---------- 資料 ----------
async function quote(code, mkt) {
  const j = await getJSON(`https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=${mkt}_${code}.tw&json=1&delay=0&_=${Date.now()}`);
  const m = (j.msgArray || [])[0];
  if (!m) return null;
  const prev = pos(m.y);
  let price = pos(m.z) || first(m.b) || first(m.a); // 成交價 → 最佳買價 → 最佳賣價
  if (price && prev && Math.abs(price / prev - 1) > 0.105) price = null; // 超出漲跌幅 → 異常
  let stale = false;
  // 當天 09:00 前（含 08:30～09:00 試撮）的價格都不是真正成交 → 一律用昨收
  const nowT = tpeNow(), today = ymd(nowT);
  const mDate = parseInt(m.d || "0");
  if (mDate === today && nowT.getHours() * 60 + nowT.getMinutes() < 9 * 60 && prev) { price = prev; stale = true; }
  if (!price && prev) { price = prev; stale = true; } // 沒有成交與委買賣（開盤前 / 暫停交易）→ 用昨收
  return { name: m.n || code, price, prev, o: pos(m.o), h: pos(m.h), l: pos(m.l),
           v: num(m.v) || 0, t: stale ? "未開盤" : (m.t || ""), d: parseInt(m.d || ymd(tpeNow())), stale };
}

// 用昨收代替時，把它對到歷史資料的最後一根，避免多出一根假的「今天」
function fixStale(q, bars) {
  if (!q || !q.stale) return q;
  const last = bars[bars.length - 1];
  if (last && Math.abs(last.c / q.price - 1) < 0.002) Object.assign(q, { d: last.d, o: last.o, h: last.h, l: last.l, v: last.v });
  return q;
}

async function detectMarket(code) {
  for (const mkt of ["tse", "otc"]) {
    try { if (await quote(code, mkt)) return mkt; } catch (e) {}
  }
  throw new Error(`${code} 查不到報價`);
}

async function history(code, mkt, months = CFG.months) {
  const rows = {};
  const now = tpeNow();
  let y = now.getFullYear(), m = now.getMonth() + 1;
  for (let i = 0; i < months; i++) {
    const mm = String(m).padStart(2, "0");
    try {
      let data, div;
      if (mkt === "tse") {
        const j = await getJSON(`https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date=${y}${mm}01&stockNo=${code}&response=json`);
        data = j.data || []; div = 1000; // 股 → 張
      } else { // 上櫃（未完整驗證）
        const j = await getJSON(`https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?code=${code}&date=${y}/${mm}/01&response=json`);
        data = ((j.tables || [{}])[0].data) || []; div = 1;
      }
      for (const r of data) {
        const c = num(r[6]);
        if (c == null) continue;
        const [ry, rm, rd] = r[0].trim().split("/").map(Number);
        const d = (ry + 1911) * 10000 + rm * 100 + rd;
        rows[d] = { d, o: num(r[3]), h: num(r[4]), l: num(r[5]), c, v: (num(r[1]) || 0) / div };
      }
    } catch (e) { console.log(`${code} ${y}-${mm} 歷史資料失敗: ${e}`); }
    m -= 1; if (m === 0) { m = 12; y -= 1; }
    if (i < months - 1) await sleep(2000); // 避免被證交所封鎖
  }
  return Object.keys(rows).map(Number).sort((a, b) => a - b).map(k => rows[k]);
}

async function loadStock(code) {
  const today = ymd(tpeNow());
  const cache = readJSON(`${code}.json`, null);
  if (cache && cache.day === today && cache.bars.length >= 30) return cache;
  const mkt = (cache && cache.mkt) || await detectMarket(code);
  // 已有快取：只補抓最近月份（1~2 次請求），小工具執行時間有限，不能每天重抓 4 個月
  if (cache && cache.bars.length >= 30) {
    try {
      const recent = await history(code, mkt, tpeNow().getDate() <= 7 ? 2 : 1);
      const map = {};
      for (const b of cache.bars.concat(recent)) map[b.d] = b;
      const bars = Object.keys(map).map(Number).sort((a, b) => a - b).map(k => map[k]).slice(-150);
      const c = { day: today, mkt, bars };
      writeJSON(`${code}.json`, c);
      return c;
    } catch (e) { console.log(e); return cache; }
  }
  try {
    const bars = await history(code, mkt);
    if (bars.length >= 20) { const c = { day: today, mkt, bars }; writeJSON(`${code}.json`, c); return c; }
  } catch (e) { console.log(e); }
  if (cache) return cache; // 抓不到就用舊快取
  throw new Error(`${code} 歷史資料不足`);
}

// ---------- 進場日（沒填時，以第一次看到這個成本的那天當作進場日）----------
function entryDateOf(code, cost, explicit, hist, q) {
  if (explicit) return explicit;
  const st = readJSON("hold.json", {});
  let h = st[code];
  if (!h || h.cost !== cost) {
    const done = hist.filter(b => b.d < q.d), last = done[done.length - 1];
    h = { cost, since: last ? last.d : q.d };
    st[code] = h; writeJSON("hold.json", st);
  }
  return h.since;
}

// 大盤（0050）資訊：收盤、MA60、60 日漲幅
function marketInfo(hist, q) {
  const bars = q && q.price ? hist.filter(b => b.d < q.d).concat([{ d: q.d, c: q.price }]) : hist;
  const c = bars.map(b => b.c), L = c.length;
  const close = c[L - 1];
  return { close, ma60: sma(c, CFG.mktMA), ret60: L > CFG.rsLen ? close / c[L - 1 - CFG.rsLen] - 1 : null };
}

// ---------- 法人買賣超（證交所 T86，僅上市）----------
async function loadInst(codes, days, maxFetch) {
  const cache = readJSON("inst.json", {});
  const tried = readJSON("inst_try.json", {});
  let fetched = 0;
  for (const d of days) {
    if (fetched >= maxFetch) break;
    if (cache[d] && codes.every(c => c in cache[d])) continue;
    if (tried[d] && Date.now() - tried[d] < 10 * 60000) continue; // 10 分鐘內試過（多半是還沒公布）
    tried[d] = Date.now();
    fetched++;
    try {
      const j = await getJSON(`https://www.twse.com.tw/rwd/zh/fund/T86?date=${d}&selectType=ALLBUT0999&response=json`);
      if (!j || j.stat !== "OK" || !j.data || !j.fields) continue;
      const fi = j.fields.findIndex(x => x.includes("外陸資買賣超")), ti = j.fields.findIndex(x => x.includes("投信買賣超"));
      if (fi < 0 || ti < 0) continue;
      const m = cache[d] || {};
      for (const row of j.data) {
        const c = String(row[0]).trim();
        if (codes.includes(c)) m[c] = [num(row[fi]) / 1000, num(row[ti]) / 1000]; // 股 → 張
      }
      for (const c of codes) if (!(c in m)) m[c] = null;
      cache[d] = m;
      if (fetched < maxFetch) await sleep(1500);
    } catch (e) { console.log(`法人資料 ${d} 失敗: ${e}`); }
  }
  const out = {};
  for (const k of Object.keys(cache).map(Number).sort((a, b) => b - a).slice(0, 12)) out[k] = cache[k];
  writeJSON("inst.json", out);
  writeJSON("inst_try.json", tried);
  return out;
}

function instSummary(cache, code) {
  const rows = Object.keys(cache).map(Number).sort((a, b) => b - a)
    .map(d => [d, cache[d] && cache[d][code]]).filter(r => r[1]).slice(0, CFG.instDays);
  if (!rows.length) return null;
  const streak = i => { // 正數 = 連買天數，負數 = 連賣天數
    const s0 = Math.sign(rows[0][1][i]); if (!s0) return 0;
    let n = 0; for (const r of rows) { if (Math.sign(r[1][i]) === s0) n++; else break; }
    return s0 * n;
  };
  return { d: rows[0][0], f: rows[0][1][0], t: rows[0][1][1], fS: streak(0), tS: streak(1), rows };
}
const streakTxt = n => n > 0 ? `連${n}買` : n < 0 ? `連${-n}賣` : "";

// ---------- 指標 ----------
function atrCalc(bars, n) { // Wilder ATR
  if (bars.length <= n) return null;
  const tr = [];
  for (let i = 1; i < bars.length; i++) {
    const b = bars[i], pc = bars[i - 1].c, h = b.h || b.c, l = b.l || b.c;
    tr.push(Math.max(h - l, Math.abs(h - pc), Math.abs(l - pc)));
  }
  let a = tr.slice(0, n).reduce((x, y) => x + y, 0) / n;
  for (let i = n; i < tr.length; i++) a = (a * (n - 1) + tr[i]) / n;
  return a;
}
function rsiSeries(c, n) { // Wilder 平滑
  const out = new Array(c.length).fill(null);
  if (c.length <= n) return out;
  const g = [], l = [];
  for (let i = 1; i < c.length; i++) { g.push(Math.max(c[i] - c[i - 1], 0)); l.push(Math.max(c[i - 1] - c[i], 0)); }
  let ag = g.slice(0, n).reduce((a, b) => a + b, 0) / n, al = l.slice(0, n).reduce((a, b) => a + b, 0) / n;
  const val = (a, b) => (a === 0 && b === 0) ? 50 : (b === 0 ? 100 : 100 - 100 / (1 + a / b));
  out[n] = val(ag, al);
  for (let i = n + 1; i < c.length; i++) {
    ag = (ag * (n - 1) + g[i - 1]) / n; al = (al * (n - 1) + l[i - 1]) / n;
    out[i] = val(ag, al);
  }
  return out;
}
const sma = (xs, n, back = 0) => { const e = xs.length - back; return e >= n ? xs.slice(e - n, e).reduce((a, b) => a + b, 0) / n : null; };

const VOL_CURVE = [[0, 0], [5, .08], [15, .15], [30, .22], [60, .34], [120, .53], [180, .68], [240, .84], [265, .92], [270, 1]];
function volFraction(mins) {
  for (let i = 1; i < VOL_CURVE.length; i++) {
    const [m0, f0] = VOL_CURVE[i - 1], [m1, f1] = VOL_CURVE[i];
    if (mins <= m1) return f0 + (f1 - f0) * (mins - m0) / (m1 - m0);
  }
  return 1;
}
function sessionMinutes(now) { return Math.max(0, Math.min(270, now.getHours() * 60 + now.getMinutes() - 540)); }
function inSession(now) { const d = now.getDay(), m = now.getHours() * 60 + now.getMinutes(); return d >= 1 && d <= 5 && m >= 540 && m <= 815; }

function analyze(hist, q, resist, stop, cost, extra = {}) {
  const now = tpeNow();
  const bars = hist.filter(b => b.d < q.d).concat([{ d: q.d, o: q.o, h: q.h, l: q.l, c: q.price, v: q.v }]);
  const c = bars.map(b => b.c);
  const r6 = rsiSeries(c, CFG.rsiFast), r12 = rsiSeries(c, CFG.rsiSlow);
  const price = q.price, L = c.length;
  const ma5 = sma(c, 5), ma10 = sma(c, 10), ma20 = sma(c, 20), ma20p = sma(c, 20, 1);
  const vma5 = sma(bars.slice(0, -1).map(b => b.v), 5);
  const mins = q.d === ymd(now) ? sessionMinutes(now) : 270;
  const estVol = mins >= 5 && q.v ? q.v / volFraction(mins) : null;
  const o = q.o || price, h = q.h || price;
  const R6 = r6[L - 1], R12 = r12[L - 1], R6p = r6[L - 2], R12p = r12[L - 2];
  const past6 = r6.slice(L - 6, L - 1).filter(x => x != null);
  const p20c = c.slice(Math.max(0, L - 21), L - 1), p20r = r6.slice(Math.max(0, L - 21), L - 1).filter(x => x != null);
  const ok = x => x != null;

  // 每條規則: [完整說明, 是否成立, 小工具用短名]
  const bull = [
    [`RSI12 ≥ ${CFG.rsiBull} 且上升`, ok(R12) && ok(R12p) && R12 >= CFG.rsiBull && R12 > R12p, `RSI12≥${CFG.rsiBull}↑`],
    ["RSI6 在 RSI12 之上", ok(R6) && ok(R12) && R6 > R12, "RSI6>12"],
    ["站上 MA20 且 MA20 走平/上彎", ok(ma20) && ok(ma20p) && price > ma20 && ma20 >= ma20p, "站上月線"],
    [`預估量 > 5日均量 x${CFG.volRatio}`, ok(estVol) && !!vma5 && estVol > vma5 * CFG.volRatio, "帶量"],
  ];
  if (resist) bull.push([`突破壓力 ${resist}`, price > resist, `破${resist}`]);

  // 每條規則: [等級, 完整說明, 是否成立, 小工具用短名]
  const up = h - Math.max(o, price);
  const bear = [
    ["warn", `RSI6 曾 ≥ ${CFG.rsiHot}，跌回 ${CFG.rsiCool} 以下`, past6.length > 0 && Math.max(...past6) >= CFG.rsiHot && ok(R6) && R6 < CFG.rsiCool, "RSI6降溫"],
    ["warn", "頂背離（價創20日新高，RSI6 沒有）", p20c.length > 0 && p20r.length > 0 && price >= Math.max(...p20c) && ok(R6) && R6 < Math.max(...p20r), "頂背離"],
    ["alert", `RSI6 死亡交叉 RSI12（≥${CFG.rsiCrossMin}）`, [R6, R12, R6p, R12p].every(ok) && R6p >= R12p && R6 < R12 && R6p >= CFG.rsiCrossMin, "RSI死叉"],
    ["alert", "長上影線 / 爆量收黑", (up > price * 0.02 && up > 2 * Math.max(Math.abs(price - o), price * 0.003)) || (price < o && ok(estVol) && !!vma5 && estVol > vma5 * 1.5), "上影/爆量黑"],
    ["danger", `RSI12 < ${CFG.rsiFail} 且跌破 MA20`, ok(R12) && ok(ma20) && R12 < CFG.rsiFail && price < ma20, "破月線轉弱"],
  ];
  if (stop) bear.push(["danger", `跌破停損 ${stop}`, price < stop, `破停損${stop}`]);

  const I = extra.inst;
  const atr = atrCalc(bars.slice(0, -1), CFG.atrLen);
  const ma60 = sma(c, 60)

  // ---- 賣出（有成本）：任一成立 → 隔日開盤全部賣出 ----
  let sell = null
  if (cost) {
    const ed = extra.entryDate || bars[0].d
    let ei = bars.findIndex(b => b.d >= ed); if (ei < 0) ei = L - 1
    const atrEntry = atrCalc(bars.slice(0, ei + 1), CFG.atrLen)
    const maxClose = Math.max(...c.slice(ei))
    const held = L - 1 - ei
    const entryStop = ok(atrEntry) ? cost - CFG.entryAtr * (atrEntry) : null
    const chand = ok(atr) ? maxClose - CFG.chandAtr * (atr) : null
    const beArmed = maxClose >= cost * (1 + CFG.beTrig)
    const target = cost * (1 + CFG.takeProfit)
    const rules = [
      [3, `進場停損 ${f(entryStop, 0)}（進場價 − ${CFG.entryAtr}×ATR）`, ok(entryStop) && price < (entryStop)],
      [3, `RSI12 < ${CFG.rsiFail} 且跌破月線`, ok(R12) && ok(ma20) && R12 < CFG.rsiFail && price < (ma20)],
      [3, `停利 ${f(target, 0)}（+${CFG.takeProfit * 100}%）`, price >= target],
      [3, `保本：曾漲 ${CFG.beTrig * 100}% 後跌回成本${beArmed ? "（已啟動）" : ""}`, beArmed && price < cost],
      [3, `時間停損：持有 ${held}/${CFG.timeStop} 日仍低於成本`, held >= CFG.timeStop && price < cost],
      [3, `跌破季線 MA60 ${f(ma60, 0)}`, ok(ma60) && price < (ma60)],
      [3, `吊燈停損 ${f(chand, 0)}（最高收盤 − ${CFG.chandAtr}×ATR）`, ok(chand) && price < (chand)],
    ]
    if (stop) rules.push([3, `跌破自訂停損 ${stop}`, price < stop])
    const lines = [entryStop, chand, ma60, beArmed ? cost : null, stop].filter(ok)
    const stopUsed = lines.length ? Math.max(...lines) : null
    let lvl = rules.some(r => r[2]) ? 3 : 0
    let reasons = rules.filter(r => r[2]).map(r => r[1])
    if (!lvl && stopUsed && price <= stopUsed * (1 + CFG.warnNear)) { lvl = 1; reasons = [`接近賣出線 ${f(stopUsed, 0)}`] }
    else if (!lvl && price >= target * (1 - CFG.warnNear)) { lvl = 1; reasons = [`接近停利 ${f(target, 0)}`] }
    sell = { lvl, label: ["續抱", "留意", "", "全部賣出"][lvl], reasons, rules,
             pnl: (price / cost - 1) * 100, toStop: stopUsed ? (stopUsed / price - 1) * 100 : null, cost,
             stopUsed, stopIsAtr: false, held, target, maxClose, atrEntry, atr, entryStop, chand, ma60, entryDate: ed, fixedStop: stop }
  }

  // ---- 買進（沒成本）：全部成立 → 隔日開盤買進 ----
  let buy = null
  if (!cost) {
    const M = extra.mkt
    const ret60 = L > CFG.rsLen ? price / c[L - 1 - CFG.rsLen] - 1 : null
    const mktOk = !!M && ok(M.ma60) && M.close > M.ma60
    const rsOk = !!M && ok(ret60) && ok(M.ret60) && (ret60) > M.ret60
    const align = [ma5, ma10, ma20, ma60].every(ok) && (ma5) > (ma10) && (ma10) > (ma20) && (ma20) > (ma60)
    const trend = ok(ma20) && ok(ma20p) && price >= (ma20) * 0.97 && (ma20) >= (ma20p)
    const near = (m) => ok(m) && Math.abs(price / (m) - 1) <= CFG.band
    const pull = near(ma10) || near(ma20)
    const r12recent = r12.slice(Math.max(0, L - 6), L - 1).filter(ok)
    const r12min = r12recent.length ? Math.min(...r12recent) : null
    const rsiOk = ok(r12min) && (r12min) >= CFG.r12Lo && (r12min) <= CFG.r12Hi && ok(R12p) && R12 > R12p
    const gx = ok(R6) && ok(R12) && R6 > R12 && [1, 2, 3].some(k => ok(r6[L - 1 - k]) && ok(r12[L - 1 - k]) && (r6[L - 1 - k]) <= (r12[L - 1 - k]))
    const volOk = ok(estVol) && !!vma5 && (estVol) > vma5 * CFG.volBuy
    const instSell = !!I && I.fS <= -3
    const excl = instSell || (ok(R6) && R6 >= CFG.r6Max) || (ok(ma10) && price > (ma10) * (1 + CFG.extMA10))
    // [說明, 成立, 類別, 短名]
    const rules = [
      [`大盤：0050 在季線 MA60 之上`, mktOk, "need", "大盤弱"],
      [`相對強度：60 日漲幅勝過 0050`, rsOk, "need", "弱於大盤"],
      ["均線多頭排列 MA5 > MA10 > MA20 > MA60", align, "need", "未多頭排列"],
      ["趨勢：收盤 ≥ 月線×0.97 且月線不下彎", trend, "need", "月線轉弱"],
      [`拉回：距 MA10 或 MA20 ±${CFG.band * 100}% 內`, pull, "setup", "未拉回"],
      [`RSI12 近 5 日低點 ${CFG.r12Lo}～${CFG.r12Hi}，且今日轉上`, rsiOk, "setup", "RSI12 未轉上"],
      ["RSI6 黃金交叉 RSI12（近 1～3 日）", gx, "setup", "未黃金交叉"],
      [`量 > 前 5 日均量 ×${CFG.volBuy}`, volOk, "setup", "量不足"],
      [`排除：外資連 3 賣 / RSI6 ≥ ${CFG.r6Max} / 高於 MA10 超過 ${CFG.extMA10 * 100}%`, excl, "bad", "排除條件"],
    ]
    const needAll = mktOk && rsOk && align && trend
    const setupAll = pull && rsiOk && gx && volOk
    const lvl = needAll && setupAll && !excl ? 2 : needAll ? 1 : 0
    const reasons = lvl === 2 ? ["全部成立，隔日開盤買進"]
      : lvl === 1 ? (excl ? ["排除條件成立"] : rules.filter(r => r[2] === "setup" && !r[1]).map(r => r[3]))
      : rules.filter(r => r[2] === "need" && !r[1]).map(r => r[3])
    const stopSug = ok(atr) ? price - CFG.entryAtr * (atr) : null
    buy = { lvl, label: ["觀望", "留意", "可買進"][lvl], reasons, rules, atr, stopSug, stopPct: stopSug ? (stopSug / price - 1) * 100 : null,
            ret60, mktRet60: M ? M.ret60 : null }
  }

  return { name: q.name, price, prev: q.prev, t: q.t, d: q.d, ma5, ma10, ma20, ma20Up: (ma20 || 0) >= (ma20p || 0), buy,
           rsi6: R6, rsi12: R12, estVol, vma5, bull, bear, bullScore: bull.filter(b => b[1]).length, sell, inst: extra.inst || null };
}

const SELL_COL = ["bull", "warn", "alert", "danger"];
const BUY_COL = ["neutral", "warn", "bull"];
const pct = x => x == null ? "-" : `${x >= 0 ? "+" : ""}${x.toFixed(1)}%`;

function verdict(a) {
  const lv = new Set(a.bear.filter(b => b[2]).map(b => b[0]));
  if (lv.has("danger")) return ["danger", "🔴 轉弱/出場"];
  if (lv.has("alert")) return ["alert", "🟠 動能轉弱"];
  if (lv.has("warn")) return ["warn", "🟡 過熱/背離"];
  if (a.bullScore >= a.bull.length - 1) return ["bull", `🟢 多方 ${a.bullScore}/${a.bull.length}`];
  return ["neutral", `⚪ 中性 ${a.bullScore}/${a.bull.length}`];
}

// ---------- 通知 ----------
// 只在交易日 09:00～16:30 發通知（涵蓋盤中與法人公布時段）；其他時間只更新狀態、不打擾
function notifyWindow(now) {
  const d = now.getDay(), m = now.getHours() * 60 + now.getMinutes();
  return d >= 1 && d <= 5 && m >= 9 * 60 && m <= 16 * 60 + 30;
}
// 資料日期標籤：「盤中」或「12/04 收盤」
function dataTag(a) {
  const now = tpeNow();
  if (a.d === ymd(now) && inSession(now)) return "盤中";
  return `${String(a.d).slice(4, 6)}/${String(a.d).slice(6, 8)} 收盤`;
}

async function maybeNotify(code, a) {
  if (!CFG.notify) return;
  const st = readJSON("fired.json", {});
  const today = ymd(tpeNow());
  const prev = (st[code] && st[code].day === today) ? st[code] : { verdict: null, bear: [] };
  const v = verdict(a);
  const bearNow = a.bear.filter(b => b[2]).map(b => b[1]);
  const newBear = bearNow.filter(t => !prev.bear.includes(t));
  const sellLvl = a.sell ? a.sell.lvl : null;
  const sellUp = a.sell && prev.sell != null && sellLvl > prev.sell; // 賣出建議升級
  const buyLvl = a.buy ? a.buy.lvl : null;
  const buyUp = a.buy && prev.buy != null && buyLvl === 2 && prev.buy < 2; // 出現買點
  if (prev.verdict !== null && notifyWindow(tpeNow()) && (newBear.length || prev.verdict !== v[0] || sellUp || buyUp)) {
    const n = new Notification();
    n.title = `${a.name} ${code}  ${f(a.price)}  ${a.sell ? a.sell.label : a.buy ? a.buy.label : v[1]}（${dataTag(a)}）`;
    const parts = [];
    if (sellUp) parts.push(`賣出建議：${a.sell.label}（${a.sell.reasons.join("、")}）`);
    if (buyUp) parts.push(`買進建議：${a.buy.label}（${a.buy.reasons.join("、")}）建議停損 ${f(a.buy.stopSug, 0)}`);
    if (newBear.length) parts.push("新警示：" + newBear.join("、"));
    if (!parts.length) parts.push(`判斷改變：${v[1]}（RSI6 ${f(a.rsi6, 1)} / RSI12 ${f(a.rsi12, 1)}）`);
    if (a.sell) parts.push(`損益 ${pct(a.sell.pnl)}`);
    n.body = parts.join("\n");
    await n.schedule();
  }
  st[code] = { day: today, verdict: v[0], bear: bearNow, sell: sellLvl, buy: buyLvl };
  writeJSON("fired.json", st);
}

// ---------- 小工具 ----------
const COL = { bg: "#0f1418", ink: "#e8edf1", mut: "#8fa1b0", up: "#ff5a5a", dn: "#2fd08a",
              bull: "#2fd08a", neutral: "#8fa1b0", warn: "#f2c230", alert: "#ff9a3c", danger: "#ff5a5a" };

// 單檔詳細版：中/大尺寸左右兩欄，小尺寸只放重點
function addTxt(parent, s, size, color, bold = false, lines = 1) {
  const t = parent.addText(s);
  t.font = bold ? Font.boldSystemFont(size) : Font.systemFont(size);
  t.textColor = new Color(color);
  t.lineLimit = lines;
  t.minimumScaleFactor = 0.7;
  return t;
}

const hhmm = d => `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
const noEmoji = t => String(t).replace(/^\S+\s/, "");   // "🟢 續抱" → "續抱"

function pill(parent, text, color, size = 12) {
  const p = parent.addStack();
  p.setPadding(3, 9, 3, 9);
  p.cornerRadius = 9;
  p.backgroundColor = new Color(color, 0.18);
  addTxt(p, text, size, color, true);
}

function tile(parent, label, value, color, width) {
  const t = parent.addStack();
  t.layoutVertically();
  t.size = new Size(width, 38);
  t.setPadding(5, 8, 5, 8);
  t.cornerRadius = 8;
  t.backgroundColor = new Color("#ffffff", 0.06);
  addTxt(t, label, 9, COL.mut);
  addTxt(t, value, 14, color, true);
}

function detailWidget(w, r, family, fixed = false) {
  const a = r.a, s = a.sell, B = a.buy, chg = a.prev ? (a.price / a.prev - 1) * 100 : 0, [cls, vt] = verdict(a);
  const pc = chg >= 0 ? COL.up : COL.dn;
  const advice = s ? noEmoji(s.label) : B ? noEmoji(B.label) : noEmoji(vt);
  const advCol = s ? COL[SELL_COL[s.lvl]] : B ? COL[BUY_COL[B.lvl]] : COL[cls];
  const chgTxt = `${chg >= 0 ? "▲" : "▼"} ${Math.abs(chg).toFixed(2)}%`;
  w.setPadding(12, 16, 12, 16);

  // 第 1 列：名稱 + 建議標籤
  const r1 = w.addStack(); r1.centerAlignContent();
  addTxt(r1, a.name, 14, COL.ink, true);
  r1.addSpacer(5);
  addTxt(r1, r.code, 11, COL.mut);
  r1.addSpacer();
  pill(r1, advice, advCol, family === "small" ? 11 : 12);

  if (family === "small") {
    w.addSpacer(6);
    addTxt(w, f(a.price), 26, pc, true);
    addTxt(w, chgTxt, 12, pc, true);
    w.addSpacer();
    if (s) {
      addTxt(w, "損益", 9, COL.mut);
      addTxt(w, pct(s.pnl), 16, s.pnl >= 0 ? COL.up : COL.dn, true);
    } else if (B && B.stopSug) {
      addTxt(w, "建議停損", 9, COL.mut);
      addTxt(w, `${f(B.stopSug, 0)}  ${pct(B.stopPct)}`, 14, COL.ink, true);
    } else {
      addTxt(w, `RSI ${f(a.rsi6, 0)} / ${f(a.rsi12, 0)}`, 12, COL.ink, true);
    }
    return;
  }

  // 第 2 列：股價 + 漲跌 ｜ 損益 + 法人
  w.addSpacer(2);
  const r2 = w.addStack(); r2.bottomAlignContent();
  addTxt(r2, f(a.price), 30, pc, true);
  r2.addSpacer(8);
  const chgS = r2.addStack(); chgS.layoutVertically();
  addTxt(chgS, chgTxt, 13, pc, true);
  chgS.addSpacer(5);
  r2.addSpacer();
  if (s || B || a.inst) {
    const pS = r2.addStack(); pS.layoutVertically();
    if (s) {
      addTxt(pS, `損益（成本 ${f(s.cost, 0)}）`, 9, COL.mut).rightAlignText();
      addTxt(pS, pct(s.pnl), 20, s.pnl >= 0 ? COL.up : COL.dn, true).rightAlignText();
    } else if (B && B.stopSug) {
      addTxt(pS, `買進建議停損（${pct(B.stopPct)}）`, 9, COL.mut).rightAlignText();
      addTxt(pS, f(B.stopSug, 0), 20, COL.ink, true).rightAlignText();
    }
    if (a.inst) {
      const I = a.inst;
      addTxt(pS, `外資 ${I.f >= 0 ? "+" : ""}${f(I.f, 0)} ${streakTxt(I.fS)}`, 9, I.f >= 0 ? COL.up : COL.dn).rightAlignText();
    }
  }

  // 第 3 列：指標方塊
  if (fixed) w.addSpacer(10); else w.addSpacer();
  const r3 = w.addStack();
  const tw = 68;
  tile(r3, "RSI 6", f(a.rsi6, 0), a.rsi6 >= CFG.rsiHot ? COL.warn : COL.ink, tw);
  r3.addSpacer();
  tile(r3, "RSI 12", f(a.rsi12, 0), a.rsi12 >= CFG.rsiBull ? COL.bull : COL.dn, tw);
  r3.addSpacer();
  tile(r3, "月線 MA20", `${f(a.ma20, 0)}${a.ma20Up ? "↗" : "↘"}`, a.price > (a.ma20 || 0) ? COL.ink : COL.dn, tw);
  r3.addSpacer();
  if (s && s.stopUsed) tile(r3, `賣出線 ${pct(s.toStop)}`, f(s.stopUsed, 0), COL.mut, tw);
  else if (B) tile(r3, "買進條件", `${buyCount(B)}/8`, advCol, tw);
  else tile(r3, "多方條件", `${a.bullScore}/${a.bull.length}`, COL.ink, tw);

  // 第 4 列：成立條件 / 賣出原因 + 更新時間
  w.addSpacer(8);
  const r4 = w.addStack(); r4.centerAlignContent();
  const bearOn = a.bear.filter(b => b[2]).map(b => b[3]);
  if (s && s.lvl > 0) addTxt(r4, s.reasons.join("・"), 10, advCol, true);
  else if (s) addTxt(r4, `持有 ${s.held} 日・停利 ${f(s.target, 0)}${s.rules[3][1].includes("已啟動") ? "・保本已啟動" : ""}`, 10, COL.mut);
  else if (B) addTxt(r4, B.reasons.join("・"), 10, advCol, true);
  else if (bearOn.length) addTxt(r4, "注意 " + bearOn.join("・"), 10, COL.warn, true);
  else {
    const on = a.bull.filter(b => b[1]).map(b => b[2]);
    addTxt(r4, on.length ? on.join("・") : "無成立條件", 10, on.length ? COL.bull : COL.mut);
  }
  r4.addSpacer();
  if (!fixed) addTxt(r4, hhmm(tpeNow()), 9, COL.mut); // 大尺寸的時間放在最底下
}

// ---------- 版面配置：依「尺寸 × 檔數」自動選擇 ----------
const adviceOf = (a, cls, vt) => a.sell ? [noEmoji(a.sell.label), COL[SELL_COL[a.sell.lvl]]]
  : a.buy ? [noEmoji(a.buy.label), COL[BUY_COL[a.buy.lvl]]] : [noEmoji(vt), COL[cls]];

function footer(w, total, shown) {
  w.addSpacer();
  const ft = w.addStack();
  addTxt(ft, total > shown ? `還有 ${total - shown} 檔未顯示` : "", 9, COL.mut);
  ft.addSpacer();
  addTxt(ft, `更新 ${hhmm(tpeNow())}`, 9, COL.mut);
}

function buildWidget(results, family) {
  const fam = String(family || "large");
  const n = results.length;
  const w = fam.startsWith("accessory") ? accessoryWidget(results, fam) : homeWidget(results, fam, n);
  w.refreshAfterDate = new Date(Date.now() + (inSession(tpeNow()) ? 5 : 60) * 60000);
  return w;
}

function homeWidget(results, fam, n) {
  const w = new ListWidget();
  w.backgroundColor = new Color(COL.bg);
  w.setPadding(12, 14, 10, 14);
  const big = fam === "large" || fam === "extraLarge";

  // 1 檔：單檔卡片（大尺寸再加條件清單與法人）
  if (n === 1 && !results[0].err) {
    if (fam === "small") { detailWidget(w, results[0], "small"); return w; }
    detailWidget(w, results[0], "medium", big);
    if (big) largeExtra(w, results[0].a);
    return w;
  }
  // 小尺寸：迷你列表，最多 3 檔
  if (fam === "small") {
    const shown = results.slice(0, 3);
    shown.forEach((r, i) => { if (i) w.addSpacer(5); miniRow(w, r); });
    footer(w, n, shown.length);
    return w;
  }
  // 中尺寸：2 檔列表；3 檔以上 2×2 方格
  if (fam === "medium") {
    if (n <= 2) { results.forEach((r, i) => { if (i) w.addSpacer(6); listRow(w, r, false); }); footer(w, n, n); }
    else { const shown = results.slice(0, 4); grid(w, shown); footer(w, n, shown.length); }
    return w;
  }
  // 大尺寸：6 檔以內列表（5 檔以上緊湊）；7 檔以上 2 欄方格，最多 10 檔
  if (n <= 6) {
    const tight = n >= 5;
    results.forEach((r, i) => { if (i) w.addSpacer(tight ? 4 : 6); listRow(w, r, tight); });
    footer(w, n, n);
  } else {
    const shown = results.slice(0, 10); grid(w, shown); footer(w, n, shown.length);
  }
  return w;
}

// 列表模式的一列：名稱/指標 ｜ 股價/漲跌 ｜ 建議標籤
function listRow(w, r, tight) {
  const row = w.addStack();
  row.centerAlignContent();
  row.setPadding(tight ? 6 : 8, 10, tight ? 6 : 8, 10);
  row.cornerRadius = 10;
  row.backgroundColor = new Color("#ffffff", 0.05);
  if (r.err) { addTxt(row, `${r.code}　${r.err}`, 11, COL.mut); row.addSpacer(); return; }
  const a = r.a, s = a.sell, chg = a.prev ? (a.price / a.prev - 1) * 100 : 0, [cls, vt] = verdict(a);
  const pc = chg >= 0 ? COL.up : COL.dn;
  const L = row.addStack(); L.layoutVertically();
  const nm = L.addStack(); nm.bottomAlignContent();
  addTxt(nm, a.name, 13, COL.ink, true);
  nm.addSpacer(4);
  addTxt(nm, r.code, 10, COL.mut);
  const sub = s ? `損益 ${pct(s.pnl)} · RSI ${f(a.rsi6, 0)}/${f(a.rsi12, 0)}` : `RSI ${f(a.rsi6, 0)}/${f(a.rsi12, 0)} · 月線 ${f(a.ma20, 0)}${a.ma20Up ? "↗" : "↘"}`;
  addTxt(L, sub, 10, s ? (s.pnl >= 0 ? COL.up : COL.dn) : COL.mut);
  row.addSpacer();
  const M = row.addStack(); M.layoutVertically();
  addTxt(M, f(a.price), tight ? 15 : 16, pc, true).rightAlignText();
  addTxt(M, `${chg >= 0 ? "▲" : "▼"} ${Math.abs(chg).toFixed(2)}%`, 10, pc, true).rightAlignText();
  row.addSpacer(10);
  const R = row.addStack(); R.size = new Size(78, 0); R.centerAlignContent();
  R.addSpacer();
  const [adv, col] = adviceOf(a, cls, vt);
  pill(R, adv, col, 11);
}

// 方格模式：每格 名稱 / 股價+漲跌 / 建議（+損益）
function grid(w, list) {
  for (let i = 0; i < list.length; i += 2) {
    if (i) w.addSpacer(6);
    const row = w.addStack();
    miniCard(row, list[i]);
    row.addSpacer(6);
    if (list[i + 1]) miniCard(row, list[i + 1]); else { const e = row.addStack(); e.size = new Size(146, 0); }
  }
}

function miniCard(parent, r) {
  const c = parent.addStack();
  c.layoutVertically();
  c.size = new Size(146, 0);
  c.setPadding(6, 9, 6, 9);
  c.cornerRadius = 10;
  c.backgroundColor = new Color("#ffffff", 0.05);
  if (r.err) { addTxt(c, `${r.code} ${r.err}`, 10, COL.mut, false, 2); return; }
  const a = r.a, chg = a.prev ? (a.price / a.prev - 1) * 100 : 0, [cls, vt] = verdict(a);
  const pc = chg >= 0 ? COL.up : COL.dn;
  const l1 = c.addStack(); l1.bottomAlignContent();
  addTxt(l1, a.name, 11, COL.ink, true); l1.addSpacer(3); addTxt(l1, r.code, 9, COL.mut); l1.addSpacer();
  const l2 = c.addStack(); l2.bottomAlignContent();
  addTxt(l2, f(a.price), 14, pc, true); l2.addSpacer(); addTxt(l2, `${chg >= 0 ? "▲" : "▼"}${Math.abs(chg).toFixed(1)}%`, 9, pc, true);
  const l3 = c.addStack(); l3.centerAlignContent();
  const [adv, col] = adviceOf(a, cls, vt);
  addTxt(l3, adv, 10, col, true); l3.addSpacer();
  if (a.sell) addTxt(l3, pct(a.sell.pnl), 9, a.sell.pnl >= 0 ? COL.up : COL.dn);
}

// 小尺寸多檔：每檔兩行
function miniRow(w, r) {
  if (r.err) { addTxt(w, `${r.code} ${r.err}`, 9, COL.mut); return; }
  const a = r.a, chg = a.prev ? (a.price / a.prev - 1) * 100 : 0, [cls, vt] = verdict(a);
  const pc = chg >= 0 ? COL.up : COL.dn;
  const l1 = w.addStack(); l1.bottomAlignContent();
  addTxt(l1, a.name, 11, COL.ink, true); l1.addSpacer(); addTxt(l1, f(a.price), 11, pc, true);
  const l2 = w.addStack();
  const [adv, col] = adviceOf(a, cls, vt);
  addTxt(l2, adv, 9, col, true); l2.addSpacer();
  addTxt(l2, a.sell ? `損益 ${pct(a.sell.pnl)}` : `${chg >= 0 ? "▲" : "▼"}${Math.abs(chg).toFixed(2)}%`, 9, a.sell ? (a.sell.pnl >= 0 ? COL.up : COL.dn) : pc);
}

// 大尺寸單檔：下方補上條件清單與法人
function largeExtra(w, a) {
  w.addSpacer(12);
  const box = w.addStack(); box.layoutVertically();
  box.setPadding(8, 10, 8, 10); box.cornerRadius = 10; box.backgroundColor = new Color("#ffffff", 0.05);
  box.spacing = 3;
  const lvIcon = ["", "🟡", "🟠", "🔴"];
  if (a.sell) {
    addTxt(box, `賣出條件（任一成立即全部賣出）・持有 ${a.sell.held} 日`, 10, COL.mut, true);
    const on = a.sell.rules.filter(r => r[2]), off = a.sell.rules.filter(r => !r[2]);
    for (const [l, t] of on) addTxt(box, `${lvIcon[l]} ${t}`, 11, COL[SELL_COL[l]], true);
    for (const [, t] of off.slice(0, Math.max(0, 5 - on.length))) addTxt(box, `・${t}`, 10, COL.mut);
  } else if (a.buy) {
    addTxt(box, `買進條件 ${buyCount(a.buy)}/8（全部成立才買）`, 10, COL.mut, true);
    // 先列排除條件，再列未成立的，最後列已成立的
    const rs = a.buy.rules;
    const lines = rs.filter(r => r[2] === "bad" && r[1]).map(r => [`⛔ ${r[0]}`, COL.warn, true])
      .concat(rs.filter(r => r[2] !== "bad" && !r[1]).map(r => [`・${r[0]}`, COL.mut, false]))
      .concat(rs.filter(r => r[2] !== "bad" && r[1]).map(r => [`✅ ${r[0]}`, COL.ink, true]))
      .slice(0, 6);
    for (const [t, col, b] of lines) addTxt(box, t, 10, col, b);
  }
  if (a.inst) {
    w.addSpacer(8);
    const ib = w.addStack(); ib.layoutVertically();
    ib.setPadding(8, 10, 8, 10); ib.cornerRadius = 10; ib.backgroundColor = new Color("#ffffff", 0.05);
    addTxt(ib, `法人（張）　外資${streakTxt(a.inst.fS) || "－"}・投信${streakTxt(a.inst.tS) || "－"}`, 10, COL.mut, true);
    for (const [d, [fv, tv]] of a.inst.rows.slice(0, 2)) {
      const rr = ib.addStack();
      addTxt(rr, `${String(d).slice(4, 6)}/${String(d).slice(6)}`, 10, COL.mut); rr.addSpacer();
      addTxt(rr, `外資 ${fv >= 0 ? "+" : ""}${f(fv, 0)}`, 10, fv >= 0 ? COL.up : COL.dn); rr.addSpacer(12);
      addTxt(rr, `投信 ${tv >= 0 ? "+" : ""}${f(tv, 0)}`, 10, tv >= 0 ? COL.up : COL.dn);
    }
  }
  footer(w, 1, 1);
}

const buyCount = B => B.rules.filter(r => r[2] !== "bad" && r[1]).length;

// 鎖定畫面小工具（系統會轉成單色）
function accessoryWidget(results, fam) {
  const w = new ListWidget();
  const okR = results.filter(r => !r.err);
  const line = r => {
    const a = r.a, chg = a.prev ? (a.price / a.prev - 1) * 100 : 0, [cls, vt] = verdict(a);
    return `${a.name} ${f(a.price, a.price >= 100 ? 0 : 2)} ${chg >= 0 ? "▲" : "▼"}${Math.abs(chg).toFixed(1)}% ${adviceOf(a, cls, vt)[0]}`;
  };
  if (!okR.length) { w.addText(results.length ? `${results[0].code} ${results[0].err}` : "無資料"); return w; }
  if (fam === "accessoryInline") { w.addText(okR.slice(0, 2).map(line).join("｜")); return w; }
  if (fam === "accessoryCircular") {
    const a = okR[0].a, chg = a.prev ? (a.price / a.prev - 1) * 100 : 0, [cls, vt] = verdict(a);
    const t1 = w.addText(a.name.slice(0, 2)); t1.font = Font.systemFont(10); t1.centerAlignText();
    const t2 = w.addText(a.sell ? pct(a.sell.pnl) : `${chg >= 0 ? "+" : ""}${chg.toFixed(1)}%`); t2.font = Font.boldSystemFont(13); t2.centerAlignText(); t2.minimumScaleFactor = 0.6;
    const t3 = w.addText(adviceOf(a, cls, vt)[0].slice(0, 2)); t3.font = Font.systemFont(10); t3.centerAlignText();
    return w;
  }
  // accessoryRectangular：最多 3 行
  for (const r of okR.slice(0, 3)) {
    const t = w.addText(line(r)); t.font = Font.systemFont(okR.length >= 3 ? 11 : 13); t.lineLimit = 1; t.minimumScaleFactor = 0.7;
  }
  return w;
}

function buyHTML(B) {
  const tag = { need: "必要", setup: "買點", bad: "排除" };
  const items = B.rules.map(([t, k, c]) => `<li class="${(c === "bad" ? !k : k) ? "ok" : "no"}">${c === "bad" ? (k ? "⛔" : "▫️") : (k ? "✅" : "▫️")} ${esc(t)} <span class="mut">${tag[c]}</span></li>`).join("");
  return `<div class="hold"><div class="v ${BUY_COL[B.lvl]}">買進：${esc(B.label)}（${buyCount(B)}/8）</div>
<div class="mut">${esc(B.reasons.join("、"))}${B.stopSug ? ` · 若進場，建議停損 <b>${f(B.stopSug, 0)}</b>（${pct(B.stopPct)}，現價 − ${CFG.entryAtr}×ATR ${f(B.atr)}）` : ""}</div>
<div class="mut">60 日漲幅：個股 ${B.ret60 != null ? pct(B.ret60 * 100) : "-"}／0050 ${B.mktRet60 != null ? pct(B.mktRet60 * 100) : "-"}</div>
<h3>買進條件（必要＋買點全部成立、且排除不成立 → 隔日開盤買進）</h3><ul>${items}</ul></div>`;
}

function sellHTML(s) {
  const items = s.rules.map(([l, t, k]) => `<li class="${k ? "ok" : "no"}">${k ? "🔴" : "▫️"} ${esc(t)}</li>`).join("");
  return `<div class="hold"><div class="v ${SELL_COL[s.lvl]}">賣出：${esc(s.label)}</div>
<div class="mut">成本 ${f(s.cost)} · 損益 <b class="${s.pnl >= 0 ? "up" : "dn"}">${pct(s.pnl)}</b> · 進場 ${String(s.entryDate).slice(4, 6)}/${String(s.entryDate).slice(6)}（持有 ${s.held} 日）</div>
<div class="mut">賣出線 <b>${f(s.stopUsed)}</b>（${s.toStop != null ? pct(s.toStop) : "-"}）· 停利 ${f(s.target, 0)} · 持有最高收盤 ${f(s.maxClose)} · ATR ${f(s.atr)}（進場日 ${f(s.atrEntry)}）</div>
<h3>賣出條件（任一成立 → 隔日開盤全部賣出）</h3><ul>${items}</ul></div>`;
}

function instHTML(I) {
  const fmt = x => `<span class="${x >= 0 ? "up" : "dn"}">${x >= 0 ? "+" : ""}${f(x, 0)}</span>`;
  const rows = I.rows.map(([d, [fv, tv]]) => `<tr><td>${String(d).slice(4, 6)}/${String(d).slice(6)}</td><td>${fmt(fv)}</td><td>${fmt(tv)}</td></tr>`).join("");
  return `<h3>法人買賣超（張）　外資${streakTxt(I.fS) || "－"}・投信${streakTxt(I.tS) || "－"}</h3>
<table class="inst"><tr><th>日期</th><th>外資</th><th>投信</th></tr>${rows}</table>`;
}

function buildMain(results) {
  const now = tpeNow(), live = inSession(now);
  const hhmmss = [now.getHours(), now.getMinutes(), now.getSeconds()].map(x => String(x).padStart(2, "0")).join(":");
  const status = `<div class="live ${live ? "on" : ""}">${live ? `● LIVE 每 ${CFG.liveSec} 秒更新` : "○ 非交易時間，每 60 秒更新"} · 最後更新 ${hhmmss}</div>`;
  const cards = results.map(r => {
    if (r.err) return `<div class="card">${esc(r.code)}：${esc(r.err)}</div>`;
    const a = r.a, chg = a.prev ? (a.price / a.prev - 1) * 100 : 0, [cls, vt] = verdict(a);
    const icon = { warn: "🟡", alert: "🟠", danger: "🔴" };
    const bull = a.bull.map(([t, k]) => `<li class="${k ? "ok" : "no"}">${k ? "✅" : "▫️"} ${esc(t)}</li>`).join("");
    const bear = a.bear.map(([l, t, k]) => `<li class="${k ? "ok" : "no"}">${k ? icon[l] : "▫️"} ${esc(t)}</li>`).join("");
    return `<div class="card"><div class="mut">${esc(a.name)} ${esc(r.code)}　成交時間 ${esc(a.t)}</div>
<div class="px ${chg >= 0 ? "up" : "dn"}">${f(a.price)} <small>${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%</small></div>
<div class="v ${cls}">${esc(vt)}</div>
<div class="grid"><div>RSI6<b>${f(a.rsi6)}</b></div><div>RSI12<b>${f(a.rsi12)}</b></div><div>MA20 ${a.ma20Up ? "↗" : "↘"}<b>${f(a.ma20)}</b></div>
<div>MA5<b>${f(a.ma5)}</b></div><div>MA10<b>${f(a.ma10)}</b></div><div>預估量/5日均<b>${f(a.estVol, 0)} / ${f(a.vma5, 0)}</b></div></div>
${a.sell ? sellHTML(a.sell) : ""}${a.buy ? buyHTML(a.buy) : ""}
${a.inst ? instHTML(a.inst) : ""}
<h3>多方確認</h3><ul>${bull}</ul><h3>空方警示</h3><ul>${bear}</ul></div>`;
  }).join("");
  return status + cards + `<p class="mut">盤中 RSI 以即時價暫代收盤價，以收盤值判斷較準。關閉此畫面即停止更新。僅供參考，非投資建議。</p>`;
}

function buildHTML(results) {
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{margin:0;background:${COL.bg};color:${COL.ink};font:16px/1.5 -apple-system,sans-serif}main{padding:16px}
.card{background:#182129;border-radius:12px;padding:16px;margin-bottom:14px}.mut{color:${COL.mut};font-size:13px}
.px{font-size:34px;font-weight:700}.px small{font-size:18px}.up{color:${COL.up}}.dn{color:${COL.dn}}
.v{display:inline-block;padding:4px 10px;border-radius:8px;font-weight:600;margin:8px 0;background:#2a3540}
.v.bull{background:#123d2a}.v.warn{background:#4a3d10}.v.alert{background:#5a3110}.v.danger{background:#5a1616}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;margin:8px 0}.grid div{background:${COL.bg};border-radius:8px;padding:6px 8px;font-size:13px}
.grid b{display:block;font-size:17px}ul{list-style:none;padding:0;margin:6px 0}li{padding:3px 0}.no{color:#5d6d7a}h3{font-size:14px;margin:10px 0 0;color:${COL.mut}}
.hold{border-top:1px solid #2a3540;margin-top:10px;padding-top:6px}.hold b{font-size:15px}
.inst{width:100%;border-collapse:collapse;font-size:14px;margin:4px 0}.inst th{color:${COL.mut};font-weight:500;text-align:right}.inst td{text-align:right;padding:2px 0}.inst th:first-child,.inst td:first-child{text-align:left}
.live{font-size:13px;color:${COL.mut};margin:0 0 10px}.live.on{color:${COL.dn}}</style>
</head><body><main>${buildMain(results)}</main></body></html>`;
}

// ---------- 主程式 ----------
// 進場日：20261203 或 1203（省略年份時取今天以前最近的那天）
function parseDate(s) {
  const t = String(s || "").replace(/\D/g, "");
  if (t.length === 8) return parseInt(t);
  if (t.length === 4) {
    const now = tpeNow(); let d = now.getFullYear() * 10000 + parseInt(t);
    if (d > ymd(now)) d -= 10000;
    return d;
  }
  return null;
}

function parseParam(s) {
  // 容許中文鍵盤的全形冒號、逗號與空白
  const norm = String(s || DEFAULT_PARAM).replace(/[：]/g, ":").replace(/[，、;；]/g, ",").replace(/\s+/g, "");
  return norm.split(",").filter(Boolean).map(x => {
    const [code, r, st, cost, dt] = x.split(":");
    return { code: code.trim(), resist: num(r), stop: num(st), cost: num(cost), date: parseDate(dt) };
  });
}

async function collect(list) {
  const results = [], loaded = [];
  for (const s of list) {
    try { loaded.push({ s, cache: await loadStock(s.code) }); }
    catch (e) { results.push({ code: s.code, err: String(e.message || e) }); }
  }
  // 法人買賣超（上市股票，每日收盤後約 15:00~16:00 公布）
  let inst = {};
  const tse = loaded.filter(x => x.cache.mkt === "tse");
  if (tse.length) {
    const now = tpeNow(), td = ymd(now), wd = now.getDay();
    const days = tse[0].cache.bars.slice(-CFG.instDays).map(b => b.d).reverse();
    if (wd >= 1 && wd <= 5 && now.getHours() >= 15 && !days.includes(td)) days.unshift(td);
    try { inst = await loadInst(tse.map(x => x.s.code), days, config.runsInWidget ? 1 : CFG.instDays + 1); }
    catch (e) { console.log(e); }
  }
  // 大盤（0050）：買進判斷用
  let mkt = null;
  if (list.some(s => !s.cost)) {
    try {
      const mc = await loadStock(CFG.mktCode);
      let mq = null;
      try { mq = fixStale(await quote(CFG.mktCode, mc.mkt), mc.bars); } catch (e) {}
      mkt = marketInfo(mc.bars, mq);
    } catch (e) { console.log(`大盤資料失敗: ${e}`); }
  }
  for (const { s, cache } of loaded) {
    try {
      const q = fixStale(await quote(s.code, cache.mkt), cache.bars);
      if (!q || !q.price) { results.push({ code: s.code, err: "暫無報價" }); continue; }
      const entryDate = s.cost ? entryDateOf(s.code, s.cost, s.date, cache.bars, q) : null;
      const a = analyze(cache.bars, q, s.resist, s.stop, s.cost, { entryDate, mkt, inst: instSummary(inst, s.code) });
      results.push({ code: s.code, a });
      await maybeNotify(s.code, a);
    } catch (e) {
      results.push({ code: s.code, err: String(e.message || e) });
    }
    if (loaded.length > 1) await sleep(800);
  }
  return results;
}

async function run() {
  const list = parseParam(args.widgetParameter || args.queryParameters.p);
  if (config.runsInWidget) {
    Script.setWidget(buildWidget(await collect(list), config.widgetFamily));
    Script.complete();
    return;
  }
  if (!config.runsInApp) { // 由「捷徑」自動化執行：只檢查 + 發通知
    const res = await collect(list);
    Script.setShortcutOutput(res.map(r => r.err ? `${r.code} ${r.err}` :
      `${r.a.name} ${f(r.a.price)} ${verdict(r.a)[1]} RSI ${f(r.a.rsi6, 1)}/${f(r.a.rsi12, 1)}`).join("\n"));
    Script.complete();
    return;
  }
  // App 內：LIVE 模式，畫面開著就持續更新，關閉即停止
  const wv = new WebView();
  await wv.loadHTML(buildHTML(await collect(list)));
  let open = true;
  wv.present(true).then(() => { open = false; }, () => { open = false; });
  while (open) {
    await sleep((inSession(tpeNow()) ? CFG.liveSec : 60) * 1000);
    if (!open) break;
    const main = buildMain(await collect(list));
    if (!open) break;
    try { await wv.evaluateJavaScript(`document.querySelector("main").innerHTML=${JSON.stringify(main)};`); }
    catch (e) { console.log(e); }
  }
  Script.complete();
}

await run();
