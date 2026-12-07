// widget.tsx — 台股監測小工具（單一檔案版：規則引擎 + 版面）
// 依「尺寸 × 檔數」自動選版面，點小工具任一處即重新整理（小工具設定的「交互時」請選「不做任何操作」）
// 小工具 Parameter：代號:壓力:停損:成本，多檔用逗號分隔。僅供技術面參考，不構成投資建議。
import { VStack, HStack, ZStack, Text, Spacer, Button, Rectangle, RoundedRectangle, Widget, fetch } from "scripting"
import { RefreshIntent } from "./app_intents"

// ==================== 規則引擎 ====================
// 僅供技術面參考，不構成投資建議。

// Storage、Notification 在 Scripting 是全域物件（不能從 "scripting" 匯入）
// 萬一取不到 Storage，就退回記憶體暫存，避免整個程式當掉
const G: any = globalThis as any
const _mem: Record<string, any> = {}
const Storage = {
  get(k: string): any { try { if (G.Storage) return G.Storage.get(k) } catch (e) {} return _mem[k] ?? null },
  set(k: string, v: any) { try { if (G.Storage) { G.Storage.set(k, v); return } } catch (e) {} _mem[k] = v },
}
const Notification = {
  async schedule(o: any) { try { if (G.Notification) return await G.Notification.schedule(o) } catch (e) {} return false },
}
export { Storage }

// 小工具參數格式：代號:壓力:停損:成本，多檔用逗號分隔（例 2330:1200:1050:1100,0050）
// 有填成本 → 賣出建議；沒填成本 → 買進建議
export const DEFAULT_PARAM = "3037" // 實際持股請填在小工具的 Parameter（不寫在程式裡）

export const CFG = {
  rsiFast: 6, rsiSlow: 12,
  rsiBull: 50,        // RSI12 多空分界
  rsiHot: 80,         // RSI6 曾衝上此值...
  rsiCool: 75,        // ...之後跌回此值以下 → 短線降溫
  rsiCrossMin: 60,    // 死亡交叉需發生在此值以上
  rsiFail: 45,        // RSI12 跌破 + 跌破 MA20 → 轉強失敗
  volRatio: 1.3,      // 帶量倍數
  months: 4,          // 第一次抓幾個月歷史日線
  notify: true,       // 新警示 / 建議改變時發通知
  liveSec: 15,        // App 內 LIVE 模式盤中更新間隔（秒）
  exitMA: 10,         // 移動停利線（短線 5、波段 20）
  nearResist: 0.03,   // 距壓力 3% 以內算接近壓力區
  atrLen: 14, atrMult: 2, // ATR 停損 = 持有後最高收盤 − 倍數 × ATR
  instDays: 5,        // 法人看最近幾個交易日
  nearMA: 0.03, pullLo: 40, pullHi: 55, extended: 0.08, // 買進判斷
}

// ---------- 工具 ----------
export function tpeNow(): Date { const d = new Date(); return new Date(d.getTime() + (d.getTimezoneOffset() + 480) * 60000) }
export const ymd = (d: Date) => d.getFullYear() * 10000 + (d.getMonth() + 1) * 100 + d.getDate()
export const num = (s: any): number | null => { if (s == null) return null; const x = parseFloat(String(s).replace(/,/g, "")); return isNaN(x) ? null : x }
const pos = (s: any) => { const x = num(s); return x && x > 0 ? x : null } // "-"、"0.0000"(市價單) 視為無效
const first = (s: any) => { for (const p of String(s || "").split("_")) { const x = pos(p); if (x) return x } return null }
export const f = (x: number | null | undefined, d = 2) => x == null ? "-" : x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })
export const pct = (x: number | null | undefined) => x == null ? "-" : `${x >= 0 ? "+" : ""}${x.toFixed(1)}%`
export const sleep = (ms: number) => new Promise<void>(r => setTimeout(r, ms))
export const hhmm = (d: Date, sec = false) => [d.getHours(), d.getMinutes(), ...(sec ? [d.getSeconds()] : [])].map(x => String(x).padStart(2, "0")).join(":")
const ok = (x: any) => x != null

// 進度回報（App 內顯示用）
let progressFn: ((s: string) => void) | null = null
export function onProgress(fn: ((s: string) => void) | null) { progressFn = fn }
const prog = (s: string) => { try { progressFn && progressFn(s) } catch (e) {} }

// 每個請求最多等 12 秒，避免卡住
async function getJSON(url: string): Promise<any> {
  const req = fetch(url, { headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" } }).then((r: any) => r.json())
  const timeout = new Promise((_, rej) => setTimeout(() => rej(new Error("連線逾時")), 12000))
  return await Promise.race([req, timeout])
}

// ---------- 報價與歷史資料 ----------
export async function quote(code: string, mkt: string) {
  const j = await getJSON(`https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=${mkt}_${code}.tw&json=1&delay=0&_=${Date.now()}`)
  const m = (j.msgArray || [])[0]
  if (!m) return null
  const prev = pos(m.y)
  let price = pos(m.z) || first(m.b) || first(m.a) // 成交價 → 最佳買價 → 最佳賣價
  if (price && prev && Math.abs(price / prev - 1) > 0.105) price = null // 超出漲跌幅 → 異常
  return { name: String(m.n || code), price, prev, o: pos(m.o), h: pos(m.h), l: pos(m.l),
           v: num(m.v) || 0, t: String(m.t || ""), d: parseInt(m.d || String(ymd(tpeNow()))) }
}

async function detectMarket(code: string) {
  for (const mkt of ["tse", "otc"]) {
    try { if (await quote(code, mkt)) return mkt } catch (e) {}
  }
  throw new Error(`${code} 查不到報價`)
}

async function history(code: string, mkt: string, months = CFG.months) {
  const rows: Record<number, any> = {}
  const now = tpeNow()
  let y = now.getFullYear(), m = now.getMonth() + 1
  for (let i = 0; i < months; i++) {
    const mm = String(m).padStart(2, "0")
    prog(`${code} 下載歷史日線 ${i + 1}/${months}（${y}/${mm}）`)
    try {
      let data: any[], div: number
      if (mkt === "tse") {
        const j = await getJSON(`https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date=${y}${mm}01&stockNo=${code}&response=json`)
        data = j.data || []; div = 1000 // 股 → 張
      } else { // 上櫃（未完整驗證）
        const j = await getJSON(`https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingStock?code=${code}&date=${y}/${mm}/01&response=json`)
        data = ((j.tables || [{}])[0].data) || []; div = 1
      }
      for (const r of data) {
        const c = num(r[6]); if (c == null) continue
        const [ry, rm, rd] = String(r[0]).trim().split("/").map(Number)
        const d = (ry + 1911) * 10000 + rm * 100 + rd
        rows[d] = { d, o: num(r[3]), h: num(r[4]), l: num(r[5]), c, v: (num(r[1]) || 0) / div }
      }
    } catch (e) { console.log(`${code} ${y}-${mm} 歷史資料失敗: ${e}`) }
    m -= 1; if (m === 0) { m = 12; y -= 1 }
    if (i < months - 1) await sleep(2000) // 避免被證交所封鎖
  }
  return Object.keys(rows).map(Number).sort((a, b) => a - b).map(k => rows[k])
}

async function loadStock(code: string) {
  const key = `hist_${code}`, today = ymd(tpeNow())
  const cache: any = Storage.get(key)
  if (cache && cache.day === today && cache.bars.length >= 30) return cache
  const mkt = (cache && cache.mkt) || await detectMarket(code)
  if (cache && cache.bars.length >= 30) { // 已有快取：只補最近月份
    try {
      const recent = await history(code, mkt, tpeNow().getDate() <= 7 ? 2 : 1)
      const map: Record<number, any> = {}
      for (const b of cache.bars.concat(recent)) map[b.d] = b
      const bars = Object.keys(map).map(Number).sort((a, b) => a - b).map(k => map[k]).slice(-150)
      const c = { day: today, mkt, bars }; Storage.set(key, c); return c
    } catch (e) { return cache }
  }
  const bars = await history(code, mkt)
  if (bars.length >= 20) { const c = { day: today, mkt, bars }; Storage.set(key, c); return c }
  if (cache) return cache
  throw new Error(`${code} 歷史資料不足（請先在 App 內執行一次）`)
}

// ---------- 持有最高價（ATR 吊燈停損用）----------
function holdHigh(code: string, cost: number, hist: any[], q: any) {
  const st: any = Storage.get("hold") || {}
  const done = hist.filter(b => b.d < q.d), last = done[done.length - 1]
  let h = st[code]
  if (!h || h.cost !== cost) h = { cost, high: Math.max(cost, last ? last.c : cost), since: last ? last.d : 0 }
  for (const b of done) if (b.d > h.since && b.c > h.high) h.high = b.c
  if (last) h.since = Math.max(h.since, last.d)
  st[code] = h; Storage.set("hold", st)
  const now = tpeNow()
  const closed = q.d === ymd(now) && now.getHours() * 60 + now.getMinutes() >= 13 * 60 + 35
  return closed ? Math.max(h.high, q.price) : h.high
}

// ---------- 法人買賣超（證交所 T86，僅上市）----------
async function loadInst(codes: string[], days: number[], maxFetch: number) {
  const cache: any = Storage.get("inst") || {}
  const tried: any = Storage.get("inst_try") || {}
  let fetched = 0
  for (const d of days) {
    if (fetched >= maxFetch) break
    if (cache[d] && codes.every(c => c in cache[d])) continue
    if (tried[d] && Date.now() - tried[d] < 10 * 60000) continue // 10 分鐘內試過（多半是還沒公布）
    tried[d] = Date.now(); fetched++
    prog(`下載法人資料 ${String(d).slice(4, 6)}/${String(d).slice(6)}`)
    try {
      const j = await getJSON(`https://www.twse.com.tw/rwd/zh/fund/T86?date=${d}&selectType=ALLBUT0999&response=json`)
      if (!j || j.stat !== "OK" || !j.data || !j.fields) continue
      const fi = j.fields.findIndex((x: string) => x.includes("外陸資買賣超"))
      const ti = j.fields.findIndex((x: string) => x.includes("投信買賣超"))
      if (fi < 0 || ti < 0) continue
      const m = cache[d] || {}
      for (const row of j.data) { const c = String(row[0]).trim(); if (codes.includes(c)) m[c] = [(num(row[fi]) || 0) / 1000, (num(row[ti]) || 0) / 1000] }
      for (const c of codes) if (!(c in m)) m[c] = null
      cache[d] = m
      if (fetched < maxFetch) await sleep(1500)
    } catch (e) { console.log(`法人資料 ${d} 失敗: ${e}`) }
  }
  const out: any = {}
  for (const k of Object.keys(cache).map(Number).sort((a, b) => b - a).slice(0, 12)) out[k] = cache[k]
  Storage.set("inst", out); Storage.set("inst_try", tried)
  return out
}

function instSummary(cache: any, code: string) {
  const rows = Object.keys(cache).map(Number).sort((a, b) => b - a)
    .map(d => [d, cache[d] && cache[d][code]] as [number, any]).filter(r => r[1]).slice(0, CFG.instDays)
  if (!rows.length) return null
  const streak = (i: number) => {
    const s0 = Math.sign(rows[0][1][i]); if (!s0) return 0
    let n = 0; for (const r of rows) { if (Math.sign(r[1][i]) === s0) n++; else break }
    return s0 * n
  }
  return { d: rows[0][0], f: rows[0][1][0], t: rows[0][1][1], fS: streak(0), tS: streak(1), rows }
}
export const streakTxt = (n: number) => n > 0 ? `連${n}買` : n < 0 ? `連${-n}賣` : ""

// ---------- 指標 ----------
function rsiSeries(c: number[], n: number) { // Wilder 平滑
  const out: (number | null)[] = new Array(c.length).fill(null)
  if (c.length <= n) return out
  const g: number[] = [], l: number[] = []
  for (let i = 1; i < c.length; i++) { g.push(Math.max(c[i] - c[i - 1], 0)); l.push(Math.max(c[i - 1] - c[i], 0)) }
  let ag = g.slice(0, n).reduce((a, b) => a + b, 0) / n, al = l.slice(0, n).reduce((a, b) => a + b, 0) / n
  const val = (a: number, b: number) => (a === 0 && b === 0) ? 50 : (b === 0 ? 100 : 100 - 100 / (1 + a / b))
  out[n] = val(ag, al)
  for (let i = n + 1; i < c.length; i++) { ag = (ag * (n - 1) + g[i - 1]) / n; al = (al * (n - 1) + l[i - 1]) / n; out[i] = val(ag, al) }
  return out
}
const sma = (xs: number[], n: number, back = 0) => { const e = xs.length - back; return e >= n ? xs.slice(e - n, e).reduce((a, b) => a + b, 0) / n : null }
function atrCalc(bars: any[], n: number) {
  if (bars.length <= n) return null
  const tr: number[] = []
  for (let i = 1; i < bars.length; i++) {
    const b = bars[i], pc = bars[i - 1].c, h = b.h || b.c, l = b.l || b.c
    tr.push(Math.max(h - l, Math.abs(h - pc), Math.abs(l - pc)))
  }
  let a = tr.slice(0, n).reduce((x, y) => x + y, 0) / n
  for (let i = n; i < tr.length; i++) a = (a * (n - 1) + tr[i]) / n
  return a
}
const VOL_CURVE = [[0, 0], [5, .08], [15, .15], [30, .22], [60, .34], [120, .53], [180, .68], [240, .84], [265, .92], [270, 1]]
function volFraction(mins: number) {
  for (let i = 1; i < VOL_CURVE.length; i++) {
    const [m0, f0] = VOL_CURVE[i - 1], [m1, f1] = VOL_CURVE[i]
    if (mins <= m1) return f0 + (f1 - f0) * (mins - m0) / (m1 - m0)
  }
  return 1
}
const sessionMinutes = (now: Date) => Math.max(0, Math.min(270, now.getHours() * 60 + now.getMinutes() - 540))
export function inSession(now: Date) { const d = now.getDay(), m = now.getHours() * 60 + now.getMinutes(); return d >= 1 && d <= 5 && m >= 540 && m <= 815 }

// ---------- 分析 ----------
export function analyze(hist: any[], q: any, resist: number | null, stop: number | null, cost: number | null, extra: any = {}) {
  const now = tpeNow()
  const bars = hist.filter(b => b.d < q.d).concat([{ d: q.d, o: q.o, h: q.h, l: q.l, c: q.price, v: q.v }])
  const c = bars.map(b => b.c)
  const r6 = rsiSeries(c, CFG.rsiFast), r12 = rsiSeries(c, CFG.rsiSlow)
  const price = q.price, L = c.length
  const ma5 = sma(c, 5), ma10 = sma(c, 10), ma20 = sma(c, 20), ma20p = sma(c, 20, 1)
  const vma5 = sma(bars.slice(0, -1).map(b => b.v), 5)
  const mins = q.d === ymd(now) ? sessionMinutes(now) : 270
  const estVol = mins >= 5 && q.v ? q.v / volFraction(mins) : null
  const o = q.o || price, h = q.h || price
  const R6 = r6[L - 1] as number, R12 = r12[L - 1] as number, R6p = r6[L - 2] as number, R12p = r12[L - 2] as number
  const past6 = r6.slice(L - 6, L - 1).filter(ok) as number[]
  const p20c = c.slice(Math.max(0, L - 21), L - 1), p20r = r6.slice(Math.max(0, L - 21), L - 1).filter(ok) as number[]
  const I = extra.inst

  // [說明, 成立, 短名]
  const bull: [string, boolean, string][] = [
    [`RSI12 ≥ ${CFG.rsiBull} 且上升`, ok(R12) && ok(R12p) && R12 >= CFG.rsiBull && R12 > R12p, `RSI12≥${CFG.rsiBull}↑`],
    ["RSI6 在 RSI12 之上", ok(R6) && ok(R12) && R6 > R12, "RSI6>12"],
    ["站上 MA20 且 MA20 走平/上彎", ok(ma20) && ok(ma20p) && price > (ma20 as number) && (ma20 as number) >= (ma20p as number), "站上月線"],
    [`預估量 > 5日均量 x${CFG.volRatio}`, ok(estVol) && !!vma5 && (estVol as number) > vma5 * CFG.volRatio, "帶量"],
  ]
  if (resist) bull.push([`突破壓力 ${resist}`, price > resist, `破${resist}`])

  // [等級, 說明, 成立, 短名]
  const up = h - Math.max(o, price)
  const bear: [string, string, boolean, string][] = [
    ["warn", `RSI6 曾 ≥ ${CFG.rsiHot}，跌回 ${CFG.rsiCool} 以下`, past6.length > 0 && Math.max(...past6) >= CFG.rsiHot && ok(R6) && R6 < CFG.rsiCool, "RSI6降溫"],
    ["warn", "頂背離（價創20日新高，RSI6 沒有）", p20c.length > 0 && p20r.length > 0 && price >= Math.max(...p20c) && ok(R6) && R6 < Math.max(...p20r), "頂背離"],
    ["alert", `RSI6 死亡交叉 RSI12（≥${CFG.rsiCrossMin}）`, [R6, R12, R6p, R12p].every(ok) && R6p >= R12p && R6 < R12 && R6p >= CFG.rsiCrossMin, "RSI死叉"],
    ["alert", "長上影線 / 爆量收黑", (up > price * 0.02 && up > 2 * Math.max(Math.abs(price - o), price * 0.003)) || (price < o && ok(estVol) && !!vma5 && (estVol as number) > vma5 * 1.5), "上影/爆量黑"],
    ["danger", `RSI12 < ${CFG.rsiFail} 且跌破 MA20`, ok(R12) && ok(ma20) && R12 < CFG.rsiFail && price < (ma20 as number), "破月線轉弱"],
  ]
  if (stop) bear.push(["danger", `跌破停損 ${stop}`, price < stop, `破停損${stop}`])
  const atr = atrCalc(bars.slice(0, -1), CFG.atrLen)

  // ---- 賣出建議（有成本）----
  let sell: any = null
  if (cost) {
    const on = (i: number) => bear[i] && bear[i][2]
    const exitMA = sma(c, CFG.exitMA)
    const nearR = resist && price >= resist * (1 - CFG.nearResist)
    const high = extra.high || null
    const atrStop = ok(atr) && high ? high - CFG.atrMult * (atr as number) : null
    const stopUsed = Math.max(stop || 0, atrStop || 0) || null
    let upOnDay = false
    if (I) { const k = bars.findIndex(b => b.d === I.d); upOnDay = k > 0 && bars[k].c > bars[k - 1].c }
    const rules: [number, string, boolean][] = [
      [3, `跌破停損 ${stop}`, !!stop && price < stop],
      [3, `跌破 ATR 停損 ${f(atrStop, 0)}`, ok(atrStop) && price < (atrStop as number)],
      [3, `跌破 MA${CFG.exitMA}（移動停利）`, ok(exitMA) && price < (exitMA as number)],
      [3, "RSI12 轉弱且跌破月線", on(4)],
      [2, "RSI6 死亡交叉", on(2)],
      [2, "頂背離", on(1)],
      [1, "RSI6 高檔回落", on(0)],
      [1, "長上影 / 爆量收黑", on(3)],
      [1, `接近壓力 ${resist} 且 RSI6 ≥ ${CFG.rsiHot}`, !!nearR && ok(R6) && R6 >= CFG.rsiHot],
    ]
    if (I) rules.push(
      [3, "外資、投信同步連賣且跌破 MA10", I.fS <= -2 && I.tS <= -2 && ok(ma10) && price < (ma10 as number)],
      [2, "外資連 3 日以上賣超", I.fS <= -3],
      [1, "股價上漲但外資賣超", I.f < 0 && upOnDay],
    )
    const lvl = Math.max(0, ...rules.filter(r => r[2]).map(r => r[0]))
    sell = { lvl, label: ["續抱", "先賣 1/3", "再賣 1/3", "出清"][lvl], reasons: rules.filter(r => r[2] && r[0] === lvl).map(r => r[1]), rules,
             pnl: (price / cost - 1) * 100, toStop: stopUsed ? (stopUsed / price - 1) * 100 : null, exitMA, cost,
             stopUsed, atrStop, atr, high, fixedStop: stop, stopIsAtr: !!atrStop && atrStop >= (stop || 0) }
  }

  // ---- 買進建議（沒成本）----
  let buy: any = null
  if (!cost) {
    const above20 = ok(ma20) && price >= (ma20 as number) * (1 - CFG.nearMA)
    const trendUp = above20 && ok(ma20p) && (ma20 as number) >= (ma20p as number)
    const near = (m: number | null) => ok(m) && Math.abs(price / (m as number) - 1) <= CFG.nearMA
    const r12recent = r12.slice(Math.max(0, L - 6), L - 1).filter(ok) as number[]
    const r12min = r12recent.length ? Math.min(...r12recent) : null
    const gx = ok(R6) && ok(R12) && R6 > R12 && [1, 2, 3].some(k => ok(r6[L - 1 - k]) && ok(r12[L - 1 - k]) && (r6[L - 1 - k] as number) <= (r12[L - 1 - k] as number))
    const hot = (ok(R6) && R6 >= CFG.rsiHot) || (ok(ma10) && price / (ma10 as number) - 1 > CFG.extended)
    const pullback = trendUp && (near(ma10) || near(ma20)) && ok(r12min) && (r12min as number) >= CFG.pullLo && (r12min as number) <= CFG.pullHi && ok(R12p) && R12 > R12p && gx
    const breakout = above20 && !!resist && price > resist && ok(estVol) && !!vma5 && (estVol as number) > vma5 * CFG.volRatio
    const instSell = !!I && I.fS <= -3, instBuy = !!I && I.fS >= 2
    const neg = instSell || bear[1][2] || bear[3][2]
    const rules: [string, boolean, string][] = [
      [`趨勢向上（月線不下彎，股價不低於月線 ${CFG.nearMA * 100}% 以上）`, trendUp, "need"],
      [`拉回到 MA10/MA20 附近（${CFG.nearMA * 100}% 內）`, near(ma10) || near(ma20), "setup"],
      [`RSI12 回檔到 ${CFG.pullLo}～${CFG.pullHi} 後轉上`, ok(r12min) && (r12min as number) >= CFG.pullLo && (r12min as number) <= CFG.pullHi && ok(R12p) && R12 > R12p, "setup"],
      ["RSI6 黃金交叉 RSI12（近 3 日）", gx, "setup"],
      [resist ? `帶量突破壓力 ${resist}` : "帶量突破壓力（未設定壓力價）", breakout, "setup"],
      [`未過熱（RSI6 < ${CFG.rsiHot}、離 MA10 < ${CFG.extended * 100}%）`, !hot, "need"],
      ["外資連 2 日以上買超", instBuy, "ok"],
      ["外資連 3 日以上賣超", instSell, "bad"],
      ["頂背離 / 長上影 / 爆量收黑", bear[1][2] || bear[3][2], "bad"],
    ]
    let lvl: number, reasons: string[]
    if (!above20) { lvl = 0; reasons = ["股價跌破月線"] }
    else if (!trendUp && !breakout) { lvl = 0; reasons = ["月線仍下彎"] }
    else if ((pullback || breakout) && !hot && !neg) { lvl = 2; reasons = [pullback ? "拉回買點" : "帶量突破"] }
    else { lvl = 1; reasons = hot ? ["過熱，等拉回"] : neg ? rules.filter(r => r[2] === "bad" && r[1]).map(r => r[0]) : ["等拉回或突破"] }
    if (instBuy) reasons.push(`外資${streakTxt(I.fS)}`)
    const stopSug = ok(atr) ? price - CFG.atrMult * (atr as number) : null
    buy = { lvl, label: ["觀望", "留意", "可試單 1/3"][lvl], reasons, rules, atr, stopSug, stopPct: stopSug ? (stopSug / price - 1) * 100 : null }
  }

  return { name: q.name, price, prev: q.prev, t: q.t, d: q.d, ma5, ma10, ma20, ma20Up: (ma20 || 0) >= (ma20p || 0),
           rsi6: R6, rsi12: R12, estVol, vma5, bull, bear, bullScore: bull.filter(b => b[1]).length,
           sell, buy, inst: I || null }
}

// ---------- 顏色與建議 ----------
export const COL: Record<string, string> = { bg: "#0f1418", ink: "#e8edf1", mut: "#8fa1b0", up: "#ff5a5a", dn: "#2fd08a",
  bull: "#2fd08a", neutral: "#8fa1b0", warn: "#f2c230", alert: "#ff9a3c", danger: "#ff5a5a" }
const SELL_COL = ["bull", "warn", "alert", "danger"], BUY_COL = ["neutral", "warn", "bull"]
export function rgba(hex: string, a: number) {
  const h = hex.replace("#", "")
  return `rgba(${parseInt(h.slice(0, 2), 16)},${parseInt(h.slice(2, 4), 16)},${parseInt(h.slice(4, 6), 16)},${a})`
}
export function verdict(a: any): [string, string] {
  const lv = new Set(a.bear.filter((b: any) => b[2]).map((b: any) => b[0]))
  if (lv.has("danger")) return ["danger", "轉弱/出場"]
  if (lv.has("alert")) return ["alert", "動能轉弱"]
  if (lv.has("warn")) return ["warn", "過熱/背離"]
  if (a.bullScore >= a.bull.length - 1) return ["bull", `多方 ${a.bullScore}/${a.bull.length}`]
  return ["neutral", `中性 ${a.bullScore}/${a.bull.length}`]
}
// 回傳 [建議文字, 顏色]
export function advice(a: any): [string, string] {
  if (a.sell) return [a.sell.label, COL[SELL_COL[a.sell.lvl]]]
  if (a.buy) return [a.buy.label, COL[BUY_COL[a.buy.lvl]]]
  const [cls, vt] = verdict(a); return [vt, COL[cls]]
}
export const sellColor = (lvl: number) => COL[SELL_COL[lvl]]

// ---------- 通知 ----------
// 只在交易日 09:00～16:30 發通知（涵蓋盤中與法人公布時段）；其他時間只更新狀態、不打擾
function notifyWindow(now: Date) {
  const d = now.getDay(), m = now.getHours() * 60 + now.getMinutes()
  return d >= 1 && d <= 5 && m >= 9 * 60 && m <= 16 * 60 + 30
}
// 資料日期標籤：「盤中」或「12/04 收盤」
function dataTag(a: any) {
  const now = tpeNow()
  if (a.d === ymd(now) && inSession(now)) return "盤中"
  return `${String(a.d).slice(4, 6)}/${String(a.d).slice(6, 8)} 收盤`
}

async function maybeNotify(code: string, a: any) {
  if (!CFG.notify) return
  const st: any = Storage.get("fired") || {}
  const today = ymd(tpeNow())
  const prev = (st[code] && st[code].day === today) ? st[code] : { verdict: null, bear: [], sell: null, buy: null }
  const v = verdict(a)
  const bearNow = a.bear.filter((b: any) => b[2]).map((b: any) => b[1])
  const newBear = bearNow.filter((t: string) => !prev.bear.includes(t))
  const sellLvl = a.sell ? a.sell.lvl : null, buyLvl = a.buy ? a.buy.lvl : null
  const sellUp = a.sell && prev.sell != null && sellLvl > prev.sell
  const buyUp = a.buy && prev.buy != null && buyLvl === 2 && prev.buy < 2
  if (prev.verdict !== null && notifyWindow(tpeNow()) && (newBear.length || prev.verdict !== v[0] || sellUp || buyUp)) {
    const parts: string[] = []
    if (sellUp) parts.push(`賣出建議：${a.sell.label}（${a.sell.reasons.join("、")}）`)
    if (buyUp) parts.push(`買進建議：${a.buy.label}（${a.buy.reasons.join("、")}）建議停損 ${f(a.buy.stopSug, 0)}`)
    if (newBear.length) parts.push("新警示：" + newBear.join("、"))
    if (!parts.length) parts.push(`判斷改變：${v[1]}（RSI6 ${f(a.rsi6, 1)} / RSI12 ${f(a.rsi12, 1)}）`)
    if (a.sell) parts.push(`損益 ${pct(a.sell.pnl)}`)
    try { await Notification.schedule({ title: `${a.name} ${code}  ${f(a.price)}  ${advice(a)[0]}（${dataTag(a)}）`, body: parts.join("\n") }) } catch (e) {}
  }
  st[code] = { day: today, verdict: v[0], bear: bearNow, sell: sellLvl, buy: buyLvl }
  Storage.set("fired", st)
}

// ---------- 主流程 ----------
export function parseParam(s: any) {
  const norm = String(s || Storage.get("param") || DEFAULT_PARAM)
    .replace(/：/g, ":").replace(/[，、;；]/g, ",").replace(/\s+/g, "")
  return norm.split(",").filter(Boolean).map(x => {
    const [code, r, st, cost] = x.split(":")
    return { code: code.trim(), resist: num(r), stop: num(st), cost: num(cost) }
  })
}

export async function collect(list: any[], inWidget: boolean) {
  const results: any[] = [], loaded: any[] = []
  for (const s of list) {
    prog(`${s.code} 檢查歷史資料`)
    try { loaded.push({ s, cache: await loadStock(s.code) }) }
    catch (e: any) { results.push({ code: s.code, err: String(e?.message || e) }) }
  }
  let inst: any = {}
  const tse = loaded.filter(x => x.cache.mkt === "tse")
  if (tse.length) {
    const now = tpeNow(), td = ymd(now), wd = now.getDay()
    const days: number[] = tse[0].cache.bars.slice(-CFG.instDays).map((b: any) => b.d).reverse()
    if (wd >= 1 && wd <= 5 && now.getHours() >= 15 && !days.includes(td)) days.unshift(td)
    try { inst = await loadInst(tse.map(x => x.s.code), days, inWidget ? 1 : CFG.instDays + 1) } catch (e) {}
  }
  for (const { s, cache } of loaded) {
    try {
      prog(`${s.code} 取得即時報價`)
      const q = await quote(s.code, cache.mkt)
      if (!q || !q.price) { results.push({ code: s.code, err: "暫無報價" }); continue }
      const high = s.cost ? holdHigh(s.code, s.cost, cache.bars, q) : null
      const a = analyze(cache.bars, q, s.resist, s.stop, s.cost, { high, inst: instSummary(inst, s.code) })
      results.push({ code: s.code, a })
      await maybeNotify(s.code, a)
    } catch (e: any) {
      results.push({ code: s.code, err: String(e?.message || e) })
    }
    if (loaded.length > 1) await sleep(800)
  }
  return results
}

// ==================== 小工具版面 ====================

const CARD = "rgba(255,255,255,0.06)"
const chgOf = (a: any) => a.prev ? (a.price / a.prev - 1) * 100 : 0
const arrow = (c: number, d = 2) => `${c >= 0 ? "▲" : "▼"} ${Math.abs(c).toFixed(d)}%`
const pxCol = (c: number) => c >= 0 ? COL.up : COL.dn

function T({ s, size, color, bold, lines }: { s: string, size: number, color: string, bold?: boolean, lines?: number }) {
  return <Text font={size} fontWeight={bold ? "bold" : "regular"} foregroundStyle={color} lineLimit={lines ?? 1}>{s}</Text>
}
function Pill({ s, color, size }: { s: string, color: string, size?: number }) {
  return <Text font={size ?? 12} fontWeight="bold" foregroundStyle={color} lineLimit={1} padding={5}
    background={<RoundedRectangle cornerRadius={9} fill={rgba(color, 0.18)} />}>{s}</Text>
}
function Tile({ label, value, color }: { label: string, value: string, color: string }) {
  return <VStack alignment="leading" spacing={1} padding={6} frame={{ width: 68 }}
    background={<RoundedRectangle cornerRadius={8} fill={CARD} />}>
    <T s={label} size={9} color={COL.mut} />
    <T s={value} size={14} color={color} bold />
  </VStack>
}
function Footer({ left, leftColor }: { left?: string, leftColor?: string }) {
  return <HStack>
    <T s={left || ""} size={10} color={leftColor || COL.mut} bold={!!left} />
    <Spacer />
    <T s={`↻ ${hhmm(tpeNow(), true)}`} size={9} color={COL.mut} />
  </HStack>
}

// ---------- 單檔：卡片 ----------
function Detail({ r, family }: { r: any, family: string }) {
  const a = r.a, s = a.sell, B = a.buy, chg = chgOf(a), pc = pxCol(chg)
  const [adv, advCol] = advice(a)
  const [cls, vt] = verdict(a)
  if (family === "systemSmall") {
    return <VStack alignment="leading" spacing={2}>
      <HStack><T s={a.name} size={13} color={COL.ink} bold /><Spacer /></HStack>
      <Pill s={adv} color={advCol} size={11} />
      <Spacer />
      <T s={f(a.price)} size={24} color={pc} bold />
      <T s={arrow(chg)} size={11} color={pc} bold />
      {s ? <T s={`損益 ${pct(s.pnl)}`} size={11} color={s.pnl >= 0 ? COL.up : COL.dn} bold />
        : B && B.stopSug ? <T s={`建議停損 ${f(B.stopSug, 0)}`} size={10} color={COL.mut} />
        : <T s={`RSI ${f(a.rsi6, 0)}/${f(a.rsi12, 0)}`} size={10} color={COL.mut} />}
      <HStack><Spacer /><T s={`↻ ${hhmm(tpeNow())}`} size={8} color={COL.mut} /></HStack>
    </VStack>
  }
  const bearOn = a.bear.filter((b: any) => b[2]).map((b: any) => b[3])
  const bullOn = a.bull.filter((b: any) => b[1]).map((b: any) => b[2])
  const foot = s && s.lvl > 0 ? [s.reasons.join("・"), advCol]
    : B ? [B.reasons.join("・"), advCol]
    : bearOn.length ? ["注意 " + bearOn.join("・"), COL.warn]
    : [bullOn.length ? bullOn.join("・") : "無成立條件", bullOn.length ? COL.bull : COL.mut]
  return <VStack alignment="leading" spacing={4}>
    <HStack>
      <T s={a.name} size={14} color={COL.ink} bold />
      <T s={r.code} size={11} color={COL.mut} />
      <Spacer />
      <Pill s={adv} color={advCol} />
    </HStack>
    <HStack alignment="bottom">
      <T s={f(a.price)} size={30} color={pc} bold />
      <T s={arrow(chg)} size={13} color={pc} bold />
      <Spacer />
      <VStack alignment="trailing" spacing={0}>
        {s ? <T s={`損益（成本 ${f(s.cost, 0)}）`} size={9} color={COL.mut} /> : null}
        {s ? <T s={pct(s.pnl)} size={20} color={s.pnl >= 0 ? COL.up : COL.dn} bold /> : null}
        {!s && B && B.stopSug ? <T s={`建議停損（${pct(B.stopPct)}）`} size={9} color={COL.mut} /> : null}
        {!s && B && B.stopSug ? <T s={f(B.stopSug, 0)} size={20} color={COL.ink} bold /> : null}
        {a.inst ? <T s={`外資 ${a.inst.f >= 0 ? "+" : ""}${f(a.inst.f, 0)} ${streakTxt(a.inst.fS)}`} size={9} color={a.inst.f >= 0 ? COL.up : COL.dn} /> : null}
      </VStack>
    </HStack>
    <Spacer />
    <HStack>
      <Tile label="RSI 6" value={f(a.rsi6, 0)} color={a.rsi6 >= CFG.rsiHot ? COL.warn : COL.ink} />
      <Spacer />
      <Tile label="RSI 12" value={f(a.rsi12, 0)} color={a.rsi12 >= CFG.rsiBull ? COL.bull : COL.dn} />
      <Spacer />
      <Tile label="月線 MA20" value={`${f(a.ma20, 0)}${a.ma20Up ? "↗" : "↘"}`} color={a.price > (a.ma20 || 0) ? COL.ink : COL.dn} />
      <Spacer />
      {s && s.stopUsed
        ? <Tile label={`${s.stopIsAtr ? "ATR停損" : "停損"} ${pct(s.toStop)}`} value={f(s.stopUsed, 0)} color={COL.mut} />
        : <Tile label="多方條件" value={`${a.bullScore}/${a.bull.length}`} color={COL[cls]} />}
    </HStack>
    {family === "systemLarge" ? <LargeExtra a={a} /> : null}
    <Footer left={foot[0]} leftColor={foot[1]} />
  </VStack>
}

// 大尺寸單檔：條件清單 + 法人
function LargeExtra({ a }: { a: any }) {
  const icon = ["", "🟡", "🟠", "🔴"]
  let lines: [string, string, boolean][] = []
  if (a.sell) {
    const on = a.sell.rules.filter((r: any) => r[2]), off = a.sell.rules.filter((r: any) => !r[2])
    lines = on.map((r: any) => [`${icon[r[0]]} ${r[1]}`, sellColor(r[0]), true])
      .concat(off.slice(0, Math.max(0, 5 - on.length)).map((r: any) => [`・${r[1]}`, COL.mut, false]))
  } else if (a.buy) {
    lines = a.buy.rules.slice(0, 5).map((r: any) => [`${r[1] ? (r[2] === "bad" ? "⛔" : r[2] === "ok" ? "🔵" : "✅") : "・"} ${r[0]}`, r[1] ? (r[2] === "bad" ? COL.warn : COL.ink) : COL.mut, r[1]])
  }
  return <VStack alignment="leading" spacing={6}>
    <VStack alignment="leading" spacing={3} padding={8} background={<RoundedRectangle cornerRadius={10} fill={CARD} />}>
      <HStack><T s={a.sell ? "賣出條件" : "買進條件"} size={10} color={COL.mut} bold /><Spacer /></HStack>
      {lines.map(([s, c, b]) => <T s={s} size={10} color={c} bold={b} />)}
    </VStack>
    {a.inst ? <VStack alignment="leading" spacing={2} padding={8} background={<RoundedRectangle cornerRadius={10} fill={CARD} />}>
      <HStack><T s={`法人（張）　外資${streakTxt(a.inst.fS) || "－"}・投信${streakTxt(a.inst.tS) || "－"}`} size={10} color={COL.mut} bold /><Spacer /></HStack>
      {a.inst.rows.slice(0, 2).map(([d, [fv, tv]]: any) => <HStack>
        <T s={`${String(d).slice(4, 6)}/${String(d).slice(6)}`} size={10} color={COL.mut} />
        <Spacer />
        <T s={`外資 ${fv >= 0 ? "+" : ""}${f(fv, 0)}`} size={10} color={fv >= 0 ? COL.up : COL.dn} />
        <T s={`　投信 ${tv >= 0 ? "+" : ""}${f(tv, 0)}`} size={10} color={tv >= 0 ? COL.up : COL.dn} />
      </HStack>)}
    </VStack> : null}
  </VStack>
}

// ---------- 多檔：列表 / 方格 / 迷你列表 ----------
function Row({ r, tight }: { r: any, tight: boolean }) {
  const box = (child: any) => <HStack padding={tight ? 6 : 8} background={<RoundedRectangle cornerRadius={10} fill={CARD} />}>{child}</HStack>
  if (r.err) return box(<HStack><T s={`${r.code}　${r.err}`} size={11} color={COL.mut} /><Spacer /></HStack>)
  const a = r.a, s = a.sell, chg = chgOf(a), pc = pxCol(chg)
  const [adv, advCol] = advice(a)
  const sub = s ? `損益 ${pct(s.pnl)} · RSI ${f(a.rsi6, 0)}/${f(a.rsi12, 0)}` : `RSI ${f(a.rsi6, 0)}/${f(a.rsi12, 0)} · 月線 ${f(a.ma20, 0)}${a.ma20Up ? "↗" : "↘"}`
  return box(<HStack>
    <VStack alignment="leading" spacing={1}>
      <HStack alignment="bottom" spacing={4}><T s={a.name} size={13} color={COL.ink} bold /><T s={r.code} size={10} color={COL.mut} /></HStack>
      <T s={sub} size={10} color={s ? (s.pnl >= 0 ? COL.up : COL.dn) : COL.mut} />
    </VStack>
    <Spacer />
    <VStack alignment="trailing" spacing={0}>
      <T s={f(a.price)} size={tight ? 15 : 16} color={pc} bold />
      <T s={arrow(chg)} size={10} color={pc} bold />
    </VStack>
    <HStack frame={{ width: 84 }}><Spacer /><Pill s={adv} color={advCol} size={11} /></HStack>
  </HStack>)
}

function Card({ r }: { r: any }) {
  const wrap = (child: any) => <VStack alignment="leading" spacing={1} padding={7} frame={{ width: 146 }}
    background={<RoundedRectangle cornerRadius={10} fill={CARD} />}>{child}</VStack>
  if (!r) return <VStack frame={{ width: 146 }}><Spacer /></VStack>
  if (r.err) return wrap(<T s={`${r.code} ${r.err}`} size={10} color={COL.mut} lines={2} />)
  const a = r.a, chg = chgOf(a), pc = pxCol(chg)
  const [adv, advCol] = advice(a)
  return wrap(<VStack alignment="leading" spacing={1}>
    <HStack alignment="bottom" spacing={3}><T s={a.name} size={11} color={COL.ink} bold /><T s={r.code} size={9} color={COL.mut} /><Spacer /></HStack>
    <HStack alignment="bottom"><T s={f(a.price)} size={14} color={pc} bold /><Spacer /><T s={arrow(chg, 1)} size={9} color={pc} bold /></HStack>
    <HStack><T s={adv} size={10} color={advCol} bold /><Spacer />
      {a.sell ? <T s={pct(a.sell.pnl)} size={9} color={a.sell.pnl >= 0 ? COL.up : COL.dn} /> : null}</HStack>
  </VStack>)
}

function Grid({ list }: { list: any[] }) {
  const rows: any[][] = []
  for (let i = 0; i < list.length; i += 2) rows.push([list[i], list[i + 1]])
  return <VStack alignment="leading" spacing={6}>
    {rows.map(([x, y]) => <HStack spacing={6}><Card r={x} /><Card r={y} /></HStack>)}
  </VStack>
}

function Mini({ r }: { r: any }) {
  if (r.err) return <T s={`${r.code} ${r.err}`} size={9} color={COL.mut} />
  const a = r.a, chg = chgOf(a), pc = pxCol(chg)
  const [adv, advCol] = advice(a)
  return <VStack alignment="leading" spacing={0}>
    <HStack><T s={a.name} size={11} color={COL.ink} bold /><Spacer /><T s={f(a.price)} size={11} color={pc} bold /></HStack>
    <HStack><T s={adv} size={9} color={advCol} bold /><Spacer />
      <T s={a.sell ? `損益 ${pct(a.sell.pnl)}` : arrow(chg)} size={9} color={a.sell ? (a.sell.pnl >= 0 ? COL.up : COL.dn) : pc} /></HStack>
  </VStack>
}

function Multi({ results, family }: { results: any[], family: string }) {
  const n = results.length
  let body: any, shown: number
  if (family === "systemSmall") {
    shown = Math.min(3, n)
    body = <VStack alignment="leading" spacing={5}>{results.slice(0, 3).map(r => <Mini r={r} />)}</VStack>
  } else if (family === "systemMedium") {
    if (n <= 2) { shown = n; body = <VStack spacing={6}>{results.map(r => <Row r={r} tight={false} />)}</VStack> }
    else { shown = Math.min(4, n); body = <Grid list={results.slice(0, 4)} /> }
  } else {
    if (n <= 6) { shown = n; body = <VStack spacing={n >= 5 ? 4 : 6}>{results.map(r => <Row r={r} tight={n >= 5} />)}</VStack> }
    else { shown = Math.min(10, n); body = <Grid list={results.slice(0, 10)} /> }
  }
  return <VStack alignment="leading" spacing={0}>
    {body}
    <Spacer />
    <Footer left={n > shown ? `還有 ${n - shown} 檔未顯示` : ""} leftColor={COL.mut} />
  </VStack>
}

// ---------- 鎖定畫面 ----------
function Accessory({ results, family }: { results: any[], family: string }) {
  const okR = results.filter(r => !r.err)
  if (!okR.length) return <Text font={12}>{results.length ? `${results[0].code} ${results[0].err}` : "無資料"}</Text>
  const line = (r: any) => { const a = r.a, c = chgOf(a); return `${a.name} ${f(a.price, a.price >= 100 ? 0 : 2)} ${c >= 0 ? "▲" : "▼"}${Math.abs(c).toFixed(1)}% ${advice(a)[0]}` }
  if (family === "accessoryInline") return <Text>{okR.slice(0, 2).map(line).join("｜")}</Text>
  if (family === "accessoryCircular") {
    const a = okR[0].a, c = chgOf(a)
    return <VStack spacing={0}>
      <Text font={10}>{a.name.slice(0, 2)}</Text>
      <Text font={13} fontWeight="bold">{a.sell ? pct(a.sell.pnl) : `${c >= 0 ? "+" : ""}${c.toFixed(1)}%`}</Text>
      <Text font={10}>{advice(a)[0].slice(0, 2)}</Text>
    </VStack>
  }
  return <VStack alignment="leading" spacing={1}>
    {okR.slice(0, 3).map(r => <Text font={okR.length >= 3 ? 11 : 13} lineLimit={1}>{line(r)}</Text>)}
  </VStack>
}

// ---------- 主程式 ----------
async function main() {
  const family = String(Widget.family || "systemMedium")
  if (Widget.parameter) Storage.set("param", String(Widget.parameter)) // 給 App 內 LIVE 模式沿用
  let results: any[]
  try { results = await collect(parseParam(Widget.parameter), true) }
  catch (e: any) { results = [{ code: "", err: String(e?.message || e) }] }

  const next = { policy: "after", date: new Date(Date.now() + (inSession(tpeNow()) ? 5 : 60) * 60000) } as any
  if (family.startsWith("accessory")) { Widget.present(<Accessory results={results} family={family} />, next); return }

  const content = results.length === 1 && !results[0].err
    ? <Detail r={results[0]} family={family} />
    : results.length === 1
      ? <VStack alignment="leading"><T s={`${results[0].code} ${results[0].err}`} size={12} color={COL.up} lines={4} /><Spacer /><Footer /></VStack>
      : <Multi results={results} family={family} />

  Widget.present(
    <ZStack alignment="topLeading" widgetBackground={COL.bg}>
      <VStack alignment="leading" spacing={0} padding={12}>{content}</VStack>
      {/* 透明按鈕蓋滿整個小工具：點任何地方都重新整理（小工具設定的「交互時」請選「不做任何操作」） */}
      <Button intent={RefreshIntent(undefined)} buttonStyle="plain">
        <Rectangle fill="rgba(0,0,0,0.001)" />
      </Button>
    </ZStack>,
    next
  )
}

void main()
