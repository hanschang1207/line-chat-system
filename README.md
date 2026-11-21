# 夜雀食堂 LINE 官方帳號機器人

這是一個用 LINE Messaging API 在 LINE 聊天室裡提供菜單、FAQ、購物車與自取預訂紀錄的實驗版。根據使用者提供的「夜雀食堂｜點餐實驗室」HTML 整理；原版附於 `reference_original.html`。

## GitHub + Render 部署

1. 將 `app.py`、`knowledge.py`、`requirements.txt`、`.gitignore` 上傳到同一個 GitHub Repository 根目錄。
2. Render Web Service 的 Build Command：`pip install -r requirements.txt`；Start Command：`gunicorn app:app`。
3. Render → Environment 設定 `LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`（不要加入 GitHub）。
4. 若原有服務已連接 GitHub，推送新 Commit 後執行 Deploy latest commit。
5. LINE Developers → Messaging API → Webhook URL：`https://你的-render-網址/webhook`，啟用 Webhook，按 Verify。
6. LINE Official Account Manager 關閉自動回覆或其他會造成重複訊息的功能，使用私人 LINE 加好友測試。
7. 傳「開始」、「菜單」、「點餐」、「購物車」、「送出預訂」或直接問「營業時間」。

## 重要限制

- 原生 LINE 聊天，不必另外開網站；下一版可製作 Rich Menu 或 LIFF 較複雜的點餐表單。
- 目前 **僅支援一對一聊天中的文字與按鈕**，沒有外送距離驗證、線上付款、店員後台或真實訂單成立確認。
- 訂單寫入 SQLite；**Render 免費服務的本機磁碟是暫存的**，重部署或休眠後資料可能消失，不能用於正式接單。正式營運請改用持久化 PostgreSQL 並建置店家通知/接單流程。
- 原網頁標示的團子為純素、優惠等內容是**參考檔的情境設定**，實際供餐與價格請由店家再確認。
- 文字 FAQ 是規則式查詢，**不是 AI，也不是完整保留原 HTML 的 n-gram TF-IDF RAG**。
- 僅適合測試/展示。為了防止 LINE 重新送來相同事件導致重複下單，程式有事件去重；正式產品需進一步做好資料庫交易與 webhook 重試處理。
- LINE 訊息傳送涉及 Messaging API 額度與 LINE 官方帳號方案限制。
