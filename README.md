# LINE 雙向人工聊天系統（作業展示版）

透過 LINE 官方帳號接收一般 LINE 使用者訊息，然後用自製網頁手動回覆。非自動回覆機器人。完全使用 Flask + SQLite + LINE Messaging API。

## GitHub / Render

將 `app.py`, `templates/` 資料夾, `requirements.txt`, `.gitignore` 上傳到 GitHub repository 根目錄（可與舊版檔案共存，但需以此 app.py 取代原程式）。

Render Web Service:
- Build Command: `pip install -r requirements.txt`
- Start Command: `gunicorn --workers 1 app:app`
- Environment Variables:
  - `LINE_CHANNEL_SECRET`：LINE Developers > Basic settings 的 Channel secret
  - `LINE_CHANNEL_ACCESS_TOKEN`：Messaging API 的 Channel access token
  - `ADMIN_PASSWORD`：自己設定的長密碼，切勿放到程式碼內
  - `FLASK_SECRET_KEY`：自己產生的長隨機字串，切勿放到程式碼內
  - 選用 `DB_PATH`：SQLite 路徑，預設 `/tmp/line_chat.sqlite3`

LINE Developers Webhook URL：`https://你的服務.onrender.com/webhook`，Use webhook 開啟。
可將 LINE 後台內的預設自動回覆關閉，以免干擾人工對話。

在你的瀏覽器進入 `https://你的服務.onrender.com/login`，輸入 `ADMIN_PASSWORD`，登入後就能看到已透過 LINE 官方帳號傳訊的使用者。

## 展示流程

1. 手機 A 用私人 LINE 傳送「你好」給官方帳號。
2. 電腦 B 開啟自製網頁 `/chat`，看到剛才的「你好」。
3. 電腦 B 輸入「嗨！我從自製程式回覆」，按傳送。
4. 手機 A 的 LINE 收到回覆。

## 限制

- LINE 平台上訊息是以**官方帳號**身分發送，不能假冒個人帳號，也不能讀取一般帳號既有好友聊天紀錄。
- 目前只記錄 webhook 到達之後的訊息，非文字訊息只有占位標示，未提供媒體內容。
- 僅處理一對一使用者訊息；尚未處理群組。
- 使用 LINE Push Message API，會受帳號每月訊息額度、封鎖狀況及 LINE 規則限制。
- Render 免費方案的磁碟非持久化；服務重啟、重新部署後 SQLite 聊天紀錄**可能消失**。這是課堂測試版，正式上線建議改用 PostgreSQL 等持久化資料庫。不要用這個版本保存重要對話。
- `/chat` 使用簡易密碼登入以及 HTTPS cookie；適合課堂展示，正式上線仍需要更完整的管理者權限、安全監控及隱私政策。
