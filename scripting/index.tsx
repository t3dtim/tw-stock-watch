// index.tsx — 在 App 內執行：預覽小工具（若程式有錯，錯誤會直接顯示在這裡）
import { Widget, Script } from "scripting"

async function run() {
  const G: any = globalThis as any
  let param = "3037"
  try { param = (G.Storage && G.Storage.get("param")) || param } catch (e) {}
  try {
    await Widget.preview({
      family: "systemMedium",
      parameters: { options: { "我的設定": param }, default: "我的設定" },
    } as any)
  } catch (e) {
    console.log(`預覽失敗：${e}`)
    console.present()
  }
  Script.exit()
}
run()
