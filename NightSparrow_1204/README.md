# 夜雀食堂｜資料結構與測試分析

[測試報告與截圖](測試報告.md) · [顧客訂位頁](https://line-chat-system.onrender.com/reservation)

## 1　Queue 如何決定誰先取得空桌

在 reservation_structures.py 中，Index.queues 以開始日期時間和桌型為鍵，每組 deque 只存訂位 ID。這讓 18:00 的雙人桌與四人桌各自排隊。T05 即使四人桌還有空位，P08 仍排雙人桌。T14 有人取消後，reservation_service.py 的 cancel_reservation 釋出桌位，promote_waitlist 檢查隊首的時段、空桌與待處理事項。P08 先取得保留，P09 從第 2 位升到第 1 位。

deque 尾端加入及隊首移除均為 O(1)，若用串列移除首項則要搬移後面元素。查順位及中途移除最壞為 O(q)，q 為該隊長度。遞補還會排序多個隊列並檢查 90 分鐘內的桌位衝突。若隊首的 LINE 帳號另有待確認事項，該隊需等候後續檢查。

## 2　Min-Heap 如何處理同時到期與取消

create_reminder 用入座時間減 60 分鐘。Index.heap 存 (到期時間, 訂位 ID)，相同時刻用 ID 排序。查看最早一筆 O(1)，插入和彈出各 O(log h)，h 含尚未清除的失效項目。逐筆掃描所有訂位每次需 O(n)，堆頂尚未到期時可以直接停止。

Index.refresh 更新 active，Index.due 只交出仍匹配的項目。取消時先使提醒失效，舊項目留到彈出時略過，可避免在堆中線性搜尋。代價是舊項目暫占記憶體。claim_due_reminders 再查狀態，finish_reminder 記錄發送結果。T16 至 T18 依序收到 1、7、1 筆。#5 取消後沒有提醒，遞補成功的 #10 則出現在 17:00 批次。

## 3　Hash Table 如何支援一支電話多筆訂位

Index.by_id 以數字編號對應完整資料，by_phone 以去除分隔符號的電話對應另一個字典，內層以訂位 ID 對應資料，避免新單覆蓋舊單。lookup_reservations 取鍵平均 O(1)，再按 LINE 身分篩選。電話對應 k 筆時，列出結果平均 O(1) + O(k)，比每次掃描全部 n 筆更適合重複查詢。代價是額外索引空間及更新成本。

find_duplicate_reservations 只檢查同電話、同日、有效的紀錄。兩區間重疊須同時滿足「舊開始早於新結束」及「舊結束晚於新開始」。固定用餐 90 分鐘時，差距恰為 90 分鐘即可銜接。T11、T12 相差 30 分鐘，T13 午餐則無重疊。reservation_intents 保存表單，pending_actions 保存帳號待回覆的動作與期限。重複申請待確認時不占桌，避免未決定的申請擋住其他顧客。

## 4　候補保留與逾時

已獲遞補通知者有實際桌號，與重複申請待確認不同。promote_waitlist 將隊首改為 waitlist_offered，期限存於 waitlist_offer_expires_at，最長 10 分鐘且不超過入座時間。finish_pending_action 處理確認或放棄。expire_waitlist_offers 用 SQLite 找出已到期保留，依期限、ID 排序，首筆即最早到期者。這部分採資料庫查詢，未使用用餐提醒堆。若缺少適合索引，篩選可能掃描全表，排序 m 筆到期資料可需 O(m log m)。

逾時後清除桌位並再查候補隊首。B1 至 B2 的 #11 在 17:30 取得 2-03，期限為 17:40。到 17:41 無人接續，18:00 和 18:30 各少占同一張桌。這次未實測逾時後仍有第三位候補的情境。

## 5　重建與限制

SQLite 是資料來源。index(conn) 首次依 ID 載入資料，之後由觸發器寫入 index_changes，再依序刷新異動 ID。識別碼改變或游標與 nonce 不符時重建。重建至少要讀取 n 筆，逐一插入提醒最壞需 O(n log n) 的記憶體操作。若資料庫檔案本身遺失，重建索引無法取回原始訂位。以上複雜度未計網路及資料庫 I/O。

## 6　AI 使用說明

ChatGPT 協助程式設計、測試規劃、截圖核對與分析初稿。實際 LINE 操作、後台模擬及截圖由測試者完成。測試後另以 ChatGPT 協助修正查詢提示並補充本機回歸測試。

## 7　版本與驗證

[本機測試紀錄](regression.txt) 涵蓋 24 項自動測試。LINE 截圖保留原版行為，修訂後尚未重新部署驗證。測試報告中的 # 編號採簡寫。

## 執行與部署


## Windows 第一次開啟

1. 將 ZIP 全部解壓縮。進入同時看得到 app.py 和 Start_Preview.cmd 的資料夾。不要從 ZIP 裡直接執行。
2. 安裝 Python 3.12，安裝時勾選 Add Python to PATH。已安裝可在命令提示字元輸入 py -V 查看。
3. 雙擊 Start_Preview.cmd。第一次需連網下載套件，會在本資料夾建立 .venv。若沒有自動開啟，瀏覽器輸入 http://127.0.0.1:5050/reservation 。黑色視窗保持開啟。
4. 點上方「查看後台」。若當天已打烊，先在後台設定模擬時間，再重新整理顧客頁。輸入測試資料後用「離線模擬訂位」，頁面下方可輸入「查詢 NS-000001」、「確認」、「候補」、「取消」或「放棄」。預覽只模擬一個 LINE 身分，按「設定並執行排程」才處理到期事件。預覽通知成功僅代表模擬成功。
5. 要關閉時在黑色視窗按 Ctrl+C。預覽資料存於 preview.sqlite3。需要重新練習可在關閉後將此檔改名備份，下次會另建空資料庫。

## 在電腦裡修改

- Visual Studio（紫色）啟動畫面選「開啟本機資料夾」，或在「檔案」→「開啟」→「資料夾」選上述資料夾。
- Visual Studio Code（藍色）選「檔案」→「開啟資料夾」。若詢問 Python 解譯器，選專案內 .venv 下 Scripts 中的 python.exe。
- 可以先在 templates/reservation.html 找到「夜雀食堂」，改一處標題後按 Ctrl+S。關閉再重開 Start_Preview.cmd，瀏覽器按 Ctrl+F5 查看。修改 Python 也要重啟。
- templates/reservations.html 管理後台。templates/chat.html 和 login.html 處理客服和登入。app.py 處理路由、LINE 和排程。reservation_service.py 管理訂位規則。reservation_structures.py 負責記憶體索引。
- 在專案資料夾開啟命令提示字元，執行下列指令可跑離線單元測試。
  
      .venv\Scripts\python.exe -m unittest discover -s tests -v

## 正式 LINE 與 Render

正式入口為 app.py。切勿部署 preview.py，它僅供本機練習，會模擬登入與訊息。此專案沿用原本的 Flask 訂位、LINE 人工客服及 QR Code 流程。

1. 若要本機接 LINE，複製 .env.example 為 .env，填入自己的金鑰、獨立後台密碼及隨機 Flask 密鑰。本機 HTTP 才將 SESSION_COOKIE_SECURE 改為 false。用 .venv 下的 python.exe 執行 app.py，預設埠為 5000。外部 Webhook 需要公開 HTTPS 網址。
2. Render 使用相同名稱的環境變數，HTTPS 保留 SESSION_COOKIE_SECURE=true。專案根目錄選含 app.py 的位置。安裝命令為 pip install -r requirements.txt，啟動命令為 gunicorn --workers 1 --threads 4 --timeout 120 app:app 。採單一 worker、單一服務實例。ENABLE_TIME_SIMULATION=true 才會顯示模擬控制。正常排程每 15 秒檢查，服務休眠時無法準時推播。
3. LINE Developers 的 Webhook 填入服務 HTTPS 網址加 /webhook，開啟 Use webhook。顧客用 /reservation，登入用 /login，後台用 /reservations，客服用 /chat。正式訂位需在 LINE 送出預填訊息。請確認 LINE_BASIC_ID 是自己的官方帳號。
4. 使用新的 DB_PATH，持久化需掛載可寫的持久磁碟。不要混用舊版 60 分鐘資料與新作業。不要上傳 .env、資料庫、快取、虛擬環境或個人資料。只提交原始碼與無密鑰的 .env.example。
5. 模擬時間會持續保存在 SQLite，並可能立即觸發真實推播。只在隔離的測試資料庫使用，結束時按「關閉模擬時間」，再關閉該設定。

## 規則與程式導讀

兩種桌型各六張。1～2 人僅用雙人桌，3～4 人僅用四人桌，5～36 人可併桌，併桌候補放在四人桌隊伍。每次用餐 90 分鐘，最晚 13:00、18:30 入座。雀酒優惠適用可預訂的 18:00 和 18:30。後台卡片計算該時刻正在使用及保留的桌數，排隊中的人不占桌。取消須用「取消 NS-000001」這類完整指令。單獨「取消」只放棄目前待確認的事項。後台可取消，候補保留由顧客在 LINE 確認，避免手動跳過隊伍。

- Index.queues 以完整開始時間及桌型區分 deque，儲存訂位 ID。隊尾加入與隊首取出 O(1)，查順位與中途退出 O(q)。promote_waitlist 還要檢查不同隊伍及實際可用桌位，整體不等於單次出隊成本。保留期限存在 waitlist_offer_expires_at，最長 10 分鐘且不超過入座時間。expire_waitlist_offers 由 SQLite 篩選保留期限，釋出後重新從隊首遞補。每個 LINE 帳號同一時間處理一個待確認事項，忙碌時留在隊首，後續排程再檢查。
- Index.heap 存提醒時間和訂位 ID，Index.active 用來排除取消與失效項目。查看堆頂 O(1)，推入和彈出 O(log n)。claim_due_reminders 只取已到期項目，發送前再次核對狀態。失敗後五分鐘重試，已開始用餐就略過。未遞補成功者沒有提醒。
- Index.by_id 用數字 ID 對應訂位，Index.by_phone 以純數字電話對應多筆 ID 及資料。lookup_reservations 查 key 平均 O(1)，find_duplicate_reservations 只檢查該電話的 k 筆，平均 O(k)。同一天開始時間相差小於 90 分鐘就重疊。待確認的申請存在 reservation_intents 與 pending_actions，10 分鐘內未確認就失效，不占桌。
- SQLite 保存資料。首次連線按 ID 重建，後續用 index_changes 的異動編號同步更新，異常回滾後重新載入。記憶體操作複雜度不含 SQLite I/O、併桌搜尋及網路傳輸。異動紀錄會隨使用量增加，適合課堂展示。

