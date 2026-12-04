# 台股監測 tw-stock-watch

依 RSI、均線、ATR 停損與法人籌碼，給出台股的**買進／賣出建議**，以 iPhone 小工具顯示。

> 僅供技術面參考，不構成投資建議。資料來源為證交所公開資料（mis.twse.com.tw、www.twse.com.tw），盤中報價約 5 秒更新、非逐筆。

## 版本

| 資料夾 | 平台 | 特色 |
|---|---|---|
| `scripting/` | iPhone **Scripting** App | 點小工具任一處即重新整理；依尺寸 × 檔數自動排版；支援鎖定畫面 |
| `scriptable/` | iPhone **Scriptable** App | App 內 LIVE 儀表板（盤中每 15 秒更新）、通知 |
| `python/` | 電腦（Python 3.9+） | 終端機監測 + 區網網頁儀表板 |

## 安裝（Scripting，建議）

用 iPhone 的 **Safari** 打開下面的連結，會跳到 Scripting 匯入：

https://www.scripting.fun/import_scripts/?urls=%5B%22https%3A%2F%2Fraw.githubusercontent.com%2Ft3dtim%2Ftw-stock-watch%2Fmain%2Fdist%2FTWStockWatch.scripting%22%5D

或在 Scripting 中選「從 URL 匯入」，貼上：

```
https://raw.githubusercontent.com/t3dtim/tw-stock-watch/main/dist/TWStockWatch.scripting
```

匯入後：

1. 在 App 內執行一次（會預覽小工具並下載歷史資料）。
2. 主畫面加入 Scripting 小工具 → 長按「編輯小工具」：
   - Script：**台股監測**
   - Parameter：見下方格式
   - 交互時：**不做任何操作**（點小工具才會變成重新整理）
3. 若小工具顯示「需要建置」：在 Scripting 打開 `widget.tsx`，點右下角「重新整理小工具」。

`script.json` 已設定 `remoteResource`，Scripting 約每小時會檢查這個 repo 的 `scripting/` 是否有新版並自動更新。

## Parameter 格式

```
代號:壓力:停損:成本
```

多檔用逗號分隔，不需要的欄位留空（冒號保留），全形冒號亦可。

| 情況 | 範例 |
|---|---|
| 持有中（顯示賣出建議與損益） | `2330:1200:1050:1100` |
| 持有中，只用 ATR 停損 | `2330:::1100` |
| 未持有（顯示買進建議） | `2330:1200` |
| 多檔 | `2330:1200:1050:1100,0050` |

**持股成本只填在 Parameter，不要寫進程式**（本 repo 為公開）。

## 判斷規則

**賣出（有填成本）**：取觸發中最嚴重的一級

| 建議 | 條件 |
|---|---|
| 先賣 1/3 | RSI6 曾 ≥ 80 後跌回 75 以下；長上影 / 爆量收黑；接近壓力 3% 內且 RSI6 ≥ 80；股價漲但外資賣超 |
| 再賣 1/3 | RSI6 於 60 以上死亡交叉 RSI12；頂背離；外資連 3 日以上賣超 |
| 出清 | 跌破停損（固定停損與 ATR 停損取高者）；跌破 MA10；RSI12 < 45 且破月線；外資投信同步連賣且破 MA10 |
| 續抱 | 以上皆未成立 |

ATR 停損 = 持有後最高收盤 − 2 × ATR(14)，只上不下。

**買進（未填成本）**

| 建議 | 條件 |
|---|---|
| 觀望 | 股價跌破月線 3% 以上，或月線下彎 |
| 留意 | 過熱（RSI6 ≥ 80 或高於 MA10 逾 8%）、有扣分項目，或尚無買點 |
| 可試單 1/3 | 拉回買點（拉回 MA10/MA20 附近 + RSI12 由 40～55 轉上 + RSI6 黃金交叉）或帶量突破壓力 |

門檻都在 `widget.tsx` 開頭的 `CFG`。

## 更新（開發者）

1. 修改 `scripting/` 內的檔案。
2. 重新打包 `dist/TWStockWatch.scripting`（zip，根目錄即 `script.json` 與 `.tsx` 檔）。
3. 提高 `script.json` 的 `version`，推上 `main`。
