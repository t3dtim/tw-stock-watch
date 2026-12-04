// app_intents.tsx — 小工具上「重新整理」按鈕要執行的動作
import { AppIntentManager, AppIntentProtocol, Widget } from "scripting"

export const RefreshIntent = AppIntentManager.register({
  name: "TWStockRefreshIntent",
  protocol: AppIntentProtocol.AppIntent,
  perform: async (params: undefined) => {
    // 重新執行 widget.tsx，抓最新報價並重繪
    Widget.reloadAll()
  },
})
