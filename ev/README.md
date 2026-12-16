# 充電樁空樁監看

監看台南「台灣國際充電站（民生路停車場，民生路二段 392 號）」4 支 J1772 慢充的即時狀態，
台北時間每天 07:00～12:00、每 3 分鐘讀一次交通部 TDX，空樁數有變化時用 ntfy 推播到手機。

- workflow：`.github/workflows/ev-charger.yml`
- 腳本：`ev/watch.py`（只用 Python 標準函式庫）

## 什麼時候會通知

| 狀況 | 通知 |
|---|---|
| 今天第一次讀到有空樁，或從 0 支變成 1 支以上 | 有空樁了（高優先） |
| 有空樁時支數改變（例如 2 → 1） | 空樁變成 N 支 |
| 從有空樁變成 0 支 | 空樁被用走了（低優先） |
| TDX 連續 3 次讀不到 | 監看讀不到資料（一次） |

## 設定（Settings → Secrets and variables → Actions → New repository secret）

| 名稱 | 內容 |
|---|---|
| `TDX_CLIENT_ID` | TDX 會員中心 → 資料服務 → API 金鑰 的 Client Id |
| `TDX_CLIENT_SECRET` | 同上的 Client Secret |
| `NTFY_TOPIC` | 自己取一個不好猜的名稱，手機 ntfy App 訂閱同一個名稱 |

## 額度

TDX 免費的基礎會員每月 3 點，充電樁 API 1 點 = 1,500 次，約 4,500 次／月，超過 105% 當月停用。
每 3 分鐘 × 5 小時 ≈ 100 次／天、約 3,100 次／月。間隔改到 2 分鐘會超過，請不要再調短。
本 repo 是公開的，GitHub Actions 不計分鐘數。

## 狀態碼（TDX 文件）

`ConnectorStatus`：1 可使用閒置、2 佔用或充電中、3 異常故障。
