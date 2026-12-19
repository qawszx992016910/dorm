# 宿舍共用物資與冷氣卡管理 Agent（dorm-supplies-agent）

兩個室友在 Discord 用一句話交代：「冷氣卡剩 60 元」「買了洗手乳 89」「這週誰要去儲值？」。
四個 Agent 分工：依天氣預報預估冷氣卡哪天歸零、依出錢紀錄公平指派誰去買／去儲值、被指派的人按「不方便」就自動改派，
由不做決定的 Agent 用程式獨立重算公平；每筆紀錄**只有當事人能按確認**，寫進 Google Sheets 後讀回核對；每週日主動提醒。

![架構](deliverables/arch.png)

## 四個 Agent

| Agent | 權限 | 做什麼 |
|---|---|---|
| 管理 | 不讀原始資料、不寫資料；只看程式算出的公平數字 | 理解這句話要做什麼、交給誰；**決定誰去買／去儲值**；處理「不方便」與「為什麼又是我」；什麼時候停 |
| 庫存與冷氣 | 只讀（物資、冷氣卡、天氣、指派） | 物資還能撐幾天、冷氣卡預估餘額與歸零時間 |
| 帳務 | 讀帳本與指派；**唯一能提出寫入草稿** | 把一句話拆成共用帳、物資、冷氣卡回報／儲值、不方便期間、完成指派；私用的不記 |
| 公平檢查 | 只讀；**不採信管理 Agent 的說法** | 用程式從試算表重算每人出錢、跑腿次數、連續次數、不方便期間，再檢查指派 |

同一個系統，問題不同，被叫到的 Agent 就不同：

![不同問題走不同路徑](deliverables/routes.png)

## 跨系統

| 系統 | 用途 |
|---|---|
| Discord | 多人入口：`/ask`、`/status`、`/weekly`、`/join`；每個任務一個討論串；確認／接受按鈕只有當事人能按 |
| Google Sheets | 資料本體（7 張表），手機也能看能改 |
| Open-Meteo | 宿舍所在地未來 7 天最高溫（免費、不用 key）→ 預估冷氣卡消耗 |
| Gemini | 判斷核心（function calling，4 個模型輪替） |

## Soul、Skill、Policy

- **Soul**（`SOUL.md`）：四個 Agent 共用的 6 條原則：公平但講理由、尊重每個人、有根據才說、不猜就問、冷氣不斷電、不製造衝突。
- **Skill**（`skills/`，Agent 需要時才載入；裡面的數字由程式讀取，改 Skill 就改行為）
  - `supplies-rules`：物資清單與每天用量、口語換算、共用／私用、冷氣卡花費公式與提醒門檻
  - `fairness-rules`：看最近 30 天出錢、差 100 元以內才比跑腿次數、同一人最多連續 2 次、什麼時候可以例外
  - `weekly-report`：每週檢查要看什麼、什麼情況要指派、提醒怎麼寫
- **Policy**（`agent/policy.py`）：不能違反的規則由程式檢查，違反就退回給 Agent 修正。例如私用進共用帳、金額或餘額不是使用者說的數字、
  餘額變多卻沒有儲值紀錄、一份草稿涉及兩個人、指派給按過不方便或登記不方便的人、超過連續上限又沒寫理由、儲值期限晚於預估歸零前 6 小時、改派超過 2 輪。

## 安裝與啟動

需要 Python 3.11 以上（開發時用 3.13）。

```bash
pip install -r requirements.txt
cp .env.example .env        # 填入下面的值
```

| `.env` | 說明 |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio 的 API key（免費版即可） |
| `GEMINI_MODELS` | 模型備援順序，逗號分隔（可省略） |
| `DISCORD_TOKEN` | Discord Bot token |
| `DISCORD_CHANNEL_ID` | 寢室頻道 ID（只在這個頻道可用） |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | 服務帳號 JSON 路徑（預設 `secrets/service_account.json`） |
| `GOOGLE_SHEET_ID` | 試算表 ID（要分享給服務帳號的 email，權限「編輯者」） |
| `DORM_LAT`、`DORM_LON` | 宿舍經緯度（預設屏東內埔 22.61、120.57） |
| `DEMO_FORECAST` | （展示用）用逗號分隔的 7 天最高溫取代真實預報，例：`34,35,35,34,33,35,36`；刪掉就用真實天氣 |

```bash
python -m tests.check_connections   # 檢查 Discord、Gemini、Sheets、Open-Meteo 是否都接通
python -m agent.setup_sheets        # 建立 7 張工作表
python -m agent.discord_bot         # 啟動 Bot → 兩位室友各自在 Discord 打 /join
python -m tests.seed_demo --reset   # （選用）放模擬夏天的範例資料（需要兩位室友已 /join）
```

## 使用

| 指令 | 例子 |
|---|---|
| `/join` | 第一次使用前登記成室友（用 Discord 帳號辨識，不用抄 ID） |
| `/ask` | `冷氣卡還能撐幾天？`、`冷氣卡剩 60 元`、`我儲了 400，現在 460`、`買了洗手乳 89 和我自己的洗面乳 150`、`這週誰要去儲值？`、`我 12/22 到 12/24 不在`、`為什麼又是我？` |
| `/status` | 冷氣卡預估、物資、未完成的指派、誰出了多少（不用 AI） |
| `/weekly` | 立刻執行每週檢查 |

- 每個 `/ask` 開一個討論串，顯示哪個 Agent 在做什麼、載入哪份 Skill、Policy 退回什麼、公平檢查結果。
- 寫入預覽：只有紀錄的當事人能按「確認」，寫完讀回核對。
- 指派卡片：只有被指派的人能按「接受」或「不方便」；按「不方便」要寫原因，系統自動改派（最多 2 輪）。
- 排程：每週日 20:00 每週檢查；每天 22:00 程式先算冷氣卡，預估 1 天內歸零而且沒人被指派才叫 Agent（平常不耗額度）。

終端機也可以測：`python -m agent.cli --as A "冷氣卡還能撐幾天？"`

## 測試

```bash
python -m tests.offline_checks   # 不用 LLM：程式計算、改 Skill 數字、Policy、Writer 寫入讀回（17 項）
```

Discord 實測結果見 `docs/04_測試紀錄.md`。

## 額度

Gemini 免費版每個模型每天約 20 次，台灣時間下午 4 點重置；另有每分鐘上限。實測：問冷氣卡 5 次、指派 6 次、改派 6 次、餘額回報 3 次、記帳 3 次、每週檢查 2 次。
模型回 503／逾時就冷卻 10 分鐘換下一個；每分鐘上限（429）就等幾秒用同一個模型重試；每日額度用完記在 `data/quota.json`。

## 檔案

| 路徑 | 內容 |
|---|---|
| `SOUL.md`、`skills/` | Soul 與 3 份 Skill |
| `agent/agents/` | 四個 Agent（`base.py` 是共用迴圈） |
| `agent/dorm.py` | 所有計算（物資天數、冷氣卡預估與校正、公平、天氣） |
| `agent/policy.py` | Policy |
| `agent/tools/dorm_tools.py` | 讀取工具，以及寫入＋讀回（Writer） |
| `agent/sheets.py` | Google Sheets 讀寫 |
| `agent/discord_bot.py`、`agent/cli.py` | 入口（含排程） |
| `agent/store.py` | SQLite 執行紀錄（`data/agent.db`） |
| `docs/` | 設計、規格、使用者問題對照表、測試紀錄 |
