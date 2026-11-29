
# Mori｜目前開發進度

更新日期：2026/11/26（合併 mori 與 mori_project）

## 一、目前整體狀態

Mori 目前已完成多使用者登入與資料隔離、可切換的聊天模型層（Mock／Ollama／Gemini／OpenAI）、Agent 工具呼叫、近期上下文管理及 SQLite 聊天儲存，並已合併 Groq 結構化資訊擷取模組（`backend/extraction.py`）。

資訊擷取目前可獨立執行，也可由登入後的 `POST /api/extract` 呼叫，但尚未接入聊天流程，也未寫入長期記憶。

AI 自動整理日記、跨對話長期記憶、記憶修正同步及「我的」個人紀錄尚未完成整合。

狀態說明：
- ✅ 已完成或已有可用功能
- 🟡 已有部分實作或研究原型
- ⬜ 尚未實作

---

## 二、已完成功能 ✅

### 1. 前端介面
- [x] Mori 原本的網頁介面
- [x] 聊天、筆記、我的三個主要入口
- [x] 聊天訊息顯示
- [x] 本機聊天與示範模式切換
- [x] Gemini 回覆狀態及錯誤提示

### 2. Python 後端
- [x] `app.py` HTTP 伺服器
- [x] 前後端 API 通訊
- [x] 聊天訊息接收與處理
- [x] SQLite 資料庫初始化
- [x] 聊天紀錄讀取與儲存
- [x] 使用 request_id 防止重複提交

### 3. Gemini AI
- [x] 安裝 google-genai SDK
- [x] 設定 GEMINI_API_KEY 環境變數
- [x] 由 Python 後端呼叫 Gemini
- [x] Gemini 自然聊天
- [x] 最近 12 則訊息作為聊天上下文
- [x] Gemini 與固定回覆模式切換
- [x] 基本 API 錯誤處理
- [x] 改善 AI 回應速度（本機測試成功）

### 4. 聊天儲存
- [x] 使用者訊息儲存
- [x] AI 回覆儲存
- [x] 重新整理後讀取聊天紀錄
- [x] 帳號、Session、聊天、記憶與筆記共用 data/mori.db

---

## 三、部分完成的功能 🟡

### 1. 記憶檢索
- [x] BM25 搜尋程式
- [x] 向量相似度搜尋程式(有模擬向量搜尋，尚非完整的正式語意檢索)
- [x] RRF 排名融合
- [x] 記憶有效時間篩選(有日期與版本規則，還需要整合和完善)
- [ ] 將記憶檢索接入真實 Gemini 聊天

### 2. 記憶資料庫
- [x] memories 記憶資料表
- [x] memory_sources 來源資料表
- [x] memory_search 搜尋索引資料表
- [x] revisions 修改歷史資料表
- [x] 記憶版本與時間欄位
- [ ] 從真實聊天自動擷取並新增記憶
- [ ] 讓新聊天使用最新有效記憶

### 3. 記憶修正
- [x] 研究用修正預覽 API
- [x] 研究用確認更新 API
- [x] 基本版本檢查
- [x] 資料庫交易及回滾機制
- [ ] 將真實筆記修正介面接上後端
- [ ] 多輪修正草稿永久保存
- [ ] 自動搜尋並同步受影響筆記

### 4. 筆記與「我的」
- [x] 筆記展示介面
- [x] 日期筆記示範
- [x] 主題筆記示範
- [x] 個人偏好與人物關係示範
- [ ] 連結真實聊天資料
- [ ] 真正自動整理及更新內容

### 5. 研究測試
- [x] 12 組開發案例資料
- [x] 36 組正式比較案例資料
- [x] 10 組探索案例資料
- [x] B／C／D 比較腳本
- [ ] 真實 AI 整理與修正流程驗收
- [ ] 整合後重新執行完整評估

---

## 四、尚未完成功能 ⬜

### 1. AI 資訊擷取（已有基礎，尚未整合）
已完成（見下方「AI 資訊擷取」章節）：
- [x] Groq Structured Output（openai/gpt-oss-20b）
- [x] Pydantic 資料格式與九種資訊分類
- [x] 確定程度、時間性質、原始時間文字
- [x] source_quote 原文存在性驗證
- [x] 離線單元測試與 `/api/extract` 端點

尚未完成：
- [ ] 驗證 source_quote 與擷取內容的語意一致性
- [ ] 保存原始訊息來源 message_id
- [ ] 聊天後自動擷取，並使用近期上下文輔助
- [ ] 判斷新增、補充、更正、狀態改變
- [ ] 將結構化資訊寫入長期記憶資料庫
- [ ] 完整擷取測試集與正式準確率評估

### 2. 長期記憶與跨對話
- [ ] 自動建立及辨識事件 ID
- [ ] 相同事件跨日期整合
- [ ] 避免重複建立記憶
- [ ] 目前話題狀態管理
- [ ] 長聊天摘要
- [ ] RAG 長期記憶檢索
- [ ] 依最新有效版本回答
- [ ] 跨對話資訊更正

### 3. AI 自動整理日記
- [ ] 「整理今天」功能
- [ ] 從聊天擷取值得記錄的資訊
- [ ] 保留原意的輕度整理
- [ ] 不自行增加情緒或未提及的事實
- [ ] 保留資訊的不確定性
- [ ] 每句整理內容連結來源
- [ ] 人物、日期、數量與語意一致性檢查
- [ ] 只更新受影響的段落
- [ ] 避免每次重寫整篇日記

### 4. 日記手動編輯
- [ ] 新增空白日記
- [ ] 自行輸入標題與內容
- [ ] 在兩句或兩段之間插入文字
- [ ] 編輯、刪除及儲存內容
- [ ] AI 文字與手寫文字共同排版
- [ ] 保護使用者手寫原文
- [ ] 日記修改版本紀錄

### 5. 日記與記憶同步
- [ ] 比較手動修改前後內容
- [ ] 區分文字潤飾與事實更正
- [ ] 偵測新資訊與現有記憶衝突
- [ ] 顯示是否同步記憶的建議
- [ ] 使用者確認後更新正式記憶
- [ ] 保留舊版本與歷史來源
- [ ] 同步更新搜尋索引

### 6. 筆記內小型修正區域
- [ ] 點選或反白筆記句子
- [ ] 在筆記內展開修正區域
- [ ] 不跳回主要聊天室
- [ ] 支援多輪補充
- [ ] 保存修正草稿
- [ ] 修正前後差異預覽
- [ ] 取消修改
- [ ] 確認修改
- [ ] 手寫內容衝突提醒
- [ ] 跨筆記同步與版本管理

### 7. 「我的」長期個人紀錄
- [ ] 自動累積生活與偏好
- [ ] 重要人物與人際關係
- [ ] 持續進行的事項
- [ ] 人物與事件時間歷程
- [ ] 跨日記與聊天整合
- [ ] 歷史版本回查
- [ ] 與每日紀錄共用事實來源

### 8. 多人使用與安全
- [x] 使用者登入
- [x] 各使用者聊天資料隔離
- [x] 各使用者日記與記憶隔離
- [ ] 修正權限檢查
- [ ] API 使用量限制
- [ ] 資料刪除與隱私設定
- [ ] 正式部署安全檢查

### 9. 其他優化
- [ ] Gemini 串流回覆
- [ ] 上下文 Token 預算管理
- [ ] AI 擷取與日記整理背景工作
- [ ] API 呼叫次數與耗時紀錄
- [ ] 自動化整合測試

---

## 五、接下來建議的開發順序

### 第三階段：AI 資訊擷取
目標：讓 Gemini 從聊天中擷取人物、事件、日期、確定程度及來源，產生結構化 JSON 並保存。

### 第四階段：長期記憶
目標：建立事件關聯與跨對話記憶，讓 Mori 不只記得最近 12 則訊息。

### 第五階段：AI 日記整理
目標：將聊天資訊輕度整理成每日紀錄，保留原意、來源及時間歷程。

### 第六階段：日記編輯
目標：支援使用者自由書寫、在任意位置插入文字，並保護手寫內容。

### 第七階段：記憶修正
目標：支援多輪補充、取消、預覽、確認，以及跨筆記同步。

### 第八階段：「我的」
目標：將人物、偏好與持續事項整合成可隨時間成長的個人紀錄。

### 第九階段：多人使用與驗收
目標：完成資料隔離、安全檢查、B／C／D 正式實驗及期末展示。

---

## 六、目前最重要的結論

Mori 已經完成：

**前端聊天 → Python 後端 → Gemini API → SQLite 聊天儲存**

下一個核心目標是：

**聊天 → AI 資訊擷取 → 長期記憶 → 日記整理 → 記憶修正與同步**

目前最優先開發的是「AI 結構化資訊擷取」，這會成為後續長期記憶、跨對話整理及日記自動生成的基礎。


## LLM Chat：雲端／本地模型切換（新增）

聊天頁右上方的「模型設定」可在執行期間切換模型供應商：

- **本地 Ollama**：預設 `qwen3:4b`。先安裝並啟動 Ollama，再執行 `ollama pull qwen3:4b`。
- **雲端 Gemini**：在啟動 Mori 的同一個終端機設定 `GEMINI_API_KEY`。
- **Mock**：不呼叫模型，供介面與聊天儲存測試。

### Fedora／Linux 本地模型準備

```bash
ollama serve
# 另一個終端機
ollama pull qwen3:4b
```

Mori 預設連線 `http://127.0.0.1:11434` 的 Ollama API。若尚未啟動 Ollama，模型設定面板會顯示無法連線。

### 啟動 Mori

```bash
python3 app.py --port 8000
```

開啟 `http://127.0.0.1:8000`，點選聊天頁右上方「模型設定」，選擇供應商、確認模型名稱後按「套用模型」。設定目前只在 Mori 程序執行期間有效，重新啟動後會回到啟動參數指定的預設值。

也可以用啟動參數指定預設模型：

```bash
python3 app.py --chat-mode ollama --ollama-model qwen3:4b
python3 app.py --chat-mode gemini --gemini-model gemini-3.8-flash
```

Gemini API Key 僅由後端環境變數讀取，不會傳到瀏覽器。Ollama 使用本機 HTTP API；Qwen3 請求會附加 `/no_think`，並設定 `think: false`（依 Ollama 版本而定）。

### Gemini 自動切換本地備援

選擇 Gemini 作為主要聊天模型時，Mori 會先等待 Gemini 最多 20 秒：

- Gemini 正常回覆：直接使用 Gemini 回覆。
- Gemini API 發生錯誤（例如金鑰、配額、網路或模型錯誤）：改用 Ollama 本地模型。
- Gemini 超過 20 秒仍未回覆：改用 Ollama 本地模型。
- 預設備援模型為 `qwen3:4b`；請先啟動 Ollama 並下載該模型。

可透過啟動參數調整等待時間及備援模型：

```bash
python3 app.py --chat-mode gemini --gemini-model gemini-3.8-flash \
  --gemini-timeout 20 --fallback-ollama-model qwen3:4b
```

注意：Gemini SDK 的同步請求在本地等待逾時後無法保證被遠端取消；Mori 會停止等待其結果並啟動本地備援。原 Gemini 請求可能仍在背景完成，其回覆會被忽略。若本地 Ollama 也無法使用，聊天會回傳錯誤而不會假裝已成功。自動切換資訊會附在該次回覆開頭。


## 代理工具（記憶、日期、節日與計算機）

工具定義集中於 `backend/agent_tools.py`，所有工具都可透過登入後的 API 執行：

- `GET /api/tools`：取得工具名稱、說明及 JSON 參數結構。
- `POST /api/tools/execute`：執行工具，JSON 格式為 `{"name":"calculate","arguments":{"expression":"(12+8)*3"}}`。

目前提供：
- `search_memories`：依目前使用者搜尋長期記憶。
- `write_memory`：將記憶寫入目前使用者的資料範圍。
- `get_date_info`：查詢日期、星期、週數及距離今天的天數；預設時區為 `Asia/Taipei`。
- `search_holidays`：查詢台灣（預設）或其他支援國家的節日資料，可指定年份、日期範圍及名稱關鍵字。
- `calculate`：安全計算基本數學算式，不使用 `eval`，不接受變數、函式呼叫或任意程式碼。

安裝節日資料套件：

```bash
python -m pip install -r requirements.txt
```

工具 API 需要先登入。使用者 ID 由後端 Session 決定，不能由請求參數指定，避免跨帳號讀寫記憶。


## 統一模型 Adapter 與 Agent Tool Calling

模型呼叫統一使用 `backend/models/` 中的 Adapter，透過 OpenAI Python SDK 的 Chat Completions 介面呼叫不同供應商：

- Ollama 相容端點：`http://127.0.0.1:11434/v1`
- Gemini OpenAI-compatible 端點：`https://generativelanguage.googleapis.com/v1beta/openai/`
- OpenAI 端點：`https://api.openai.com/v1`
- Groq 端點：`https://api.groq.com/openai/v1`（需設定 `GROQ_API_KEY`，預設模型 `openai/gpt-oss-20b`，可用 `GROQ_MODEL` 或 `--groq-model` 覆寫）

各供應商仍由自己的服務提供模型；使用 OpenAI SDK 不代表請求會送到 OpenAI。Gemini 失敗時仍可依原設定切換到 Ollama。

### 安裝與環境變數

```bash
python -m pip install -r requirements.txt
# 使用 Gemini 時設定 GEMINI_API_KEY
# 使用 OpenAI 時設定 OPENAI_API_KEY
```

### 啟動方式

```bash
python app.py --chat-mode ollama --ollama-model qwen3:4b-instruct
python app.py --chat-mode gemini --gemini-model gemini-3.8-flash
python app.py --chat-mode openai --openai-model gpt-4.1-mini
python app.py --chat-mode groq --groq-model openai/gpt-oss-20b
```

### Agent 工具流程

聊天時，ModelRouter 會把 `AGENT_TOOL_DEFINITIONS` 轉成 OpenAI Function Calling 格式。模型提出 `tool_calls` 後，由後端 `execute_agent_tool()` 執行，再把工具結果以 `role=tool` 傳回模型，直到模型產生自然語言回答或達到工具呼叫輪數上限（預設 5 輪）。記憶工具的 `db_path` 與 `user_id` 一律由已驗證的登入 Session 注入，不接受模型自行指定。

可用工具：`search_memories`、`write_memory`、`get_date_info`、`search_holidays`、`calculate`。長期記憶寫入另要求使用者訊息明確包含保存/記住意圖。

### 測試

```bash
# Groq Adapter 離線單元測試
python -m unittest -v test_groq_adapter
# 連真實模型，確認會呼叫工具（可加 --provider groq/ollama/gemini/openai）
python test_model_tools.py --provider groq
```

```bash
# 不需 API Key 或 Ollama 的離線單元測試
python -m unittest -v test_agent_tool

# 實際測試 Ollama Function Calling（先啟動 Ollama 並下載支援工具呼叫的模型）
python test_agent_tool.py --live
```

注意：各模型是否能正確產生工具呼叫，仍取決於模型本身與供應商端點的支援程度。離線單元測試驗證工具定義轉換、工具執行及工具結果回傳流程，不等於已完成雲端或本機模型的端到端連線測試。


## AI 資訊擷取（Groq Structured Output）

由原 mori_project 合併而來，位於 `backend/extraction.py`。

- 模型：Groq `openai/gpt-oss-20b`，`reasoning_effort="low"`，以 JSON Schema 限制輸出。
- 輸出：`ExtractionResult.facts`，每筆 `ExtractedFact` 包含 `fact_type`（九種）、`subject`、`event`、`relation`、`value`、`modality`（已確定／不確定／待確認／意向）、`time_expression`、`temporal_scope`、`source_quote`。
- 驗證：Pydantic 驗證格式；`source_quote` 必須逐字出現在輸入訊息，否則丟棄整次結果。
- 錯誤：一律轉成 `ExtractionError`（缺金鑰、缺套件回 503；API 失敗、格式或原文驗證失敗回 502），不洩漏金鑰或 SDK 細節。
- 環境變數：`GROQ_API_KEY`（不可寫入程式碼或上傳 GitHub）。

```bash
python -m pip install -r requirements.txt
# 離線單元測試（不需 API Key）
python -m unittest -v test_extraction
# 實際呼叫 Groq
python test_extraction.py --live
python test_groq.py   # 自然聊天與速度測試
```

API（需登入，不寫入記憶）：

```
POST /api/extract   {"text": "我昨天很累"}
```

已知限制（沿用 mori_project 開發紀錄）：偶爾遺漏人物關係或重要資訊、把他人偏好誤認為使用者偏好、relation／value 欄位不一致、時間性質判斷錯誤。原文存在性驗證無法保證語意正確，尚未做正式準確率評估。

## 合併說明

- 以 `mori/` 為主幹：保留多使用者資料庫（`backend/database.py`、`auth.py`）、`model_router.py` 與 `agent_tools.py`。
- 從 `mori_project/` 帶入：`backend/extraction.py`、`test_extraction.py`、`test_groq.py`。
- 未帶入：`backend/gemini_chat.py`（已由 `model_router` 取代）、`mori_project` 的舊版資料庫與 `chat.db`、舊版 `index.html`、`database.py`／`services.py`。
- 三份研究資料集兩邊完全相同，未做變更。
- 下一步：把擷取結果轉成 `memories`／`memory_sources` 資料（長期記憶管理階段），並將 Groq 做成 `model_router` 的另一個 Adapter。

## 降低 Token 用量

- **固定開銷**：每次請求都會送系統提示與工具定義（約 1,100 tokens，原約 1,300）。工具描述已精簡，並移除與 `get_date_info` 重複的 `today` 工具（執行端仍保留相容）。
- **Groq 預設低推理與輸出上限**：`openai/gpt-oss-*` 會自動帶 `reasoning_effort=low`，並設定 `max_completion_tokens=1024`。可用環境變數調整：`GROQ_REASONING_EFFORT`（空字串停用）、`GROQ_MAX_COMPLETION_TOKENS`（0 代表不限制）。其他供應商不受影響。
- **歷史縮短**：每次只帶最近 6 則訊息、每則最多 1,000 字（`ModelRouter.HISTORY_MESSAGES`／`HISTORY_MAX_CHARS`）。
- **簡短回覆**：系統提示要求預設 1～3 段。
- **Prompt caching**：Groq 對 `gpt-oss-20b` 自動快取相同前綴，請保持系統提示與工具定義內容、順序穩定，不要把日期或使用者資訊放進系統提示。
- `python test_model_tools.py --provider groq` 會印出每題與總計的輸入（含快取）、輸出（含推理）用量，可用來比較調整前後。


## 記憶管線：批次擷取 → 長期記憶

實作於 `backend/memory_pipeline.py`。聊天時不寫記憶，改由批次流程處理；原始訊息本來就完整保存，所以擷取漏掉的細節不會永久遺失。

**觸發**：手動 `POST /api/memory/extract`；或啟動時加 `--auto-extract`，累積 8 則未處理訊息或最後一則閒置 10 分鐘就自動批次擷取（會呼叫 Groq，預設關閉）。問候與少於 4 字的訊息以規則略過，不呼叫模型。擷取失敗的訊息保持未處理，下次重試。

**保守合併**（不自動覆蓋任何既有記憶）：

| 情況 | 處理 |
|---|---|
| `不確定`／`待確認` | 不寫入記憶，放進待確認清單，問使用者「這樣正確嗎？」 |
| 與目前有效記憶完全相同 | 不新增，只補一筆來源連結 |
| 同一主體、事件、關係但內容不同 | 不覆蓋，放進待確認清單，問使用者「要更新成新的嗎？」或「我之前理解錯了嗎？」 |
| 其他（含 `意向`） | 新增記憶 |

使用者回覆（`POST /api/memory/reviews/resolve`）：不確定項目可 `accept`（轉為已確定）或 `reject`；疑似更新可選：
- `replace`＝**狀態改變**：舊版轉為 `historical` 並設 `valid_to`，新版從新日期起生效，過去的內容不變。
- `correct`＝**理解錯誤**：舊版標為 `corrected`（檢索排除），新版沿用舊版的 `valid_from`，因為當時就理解錯了。
- `keep_both`（兩者並存）或 `reject`。

**欄位對應**：`fact_type`→`topic_id`、`subject`→`subject_id`（「我」統一為「使用者」）、`event`→`event_id`（空值為 `GENERAL`）、`temporal_scope`→新欄位 `memories.temporal_scope`、`source_quote`→新欄位 `memory_sources.quote`、`time_expression`→`valid_from`（只換算今天／昨天／前天／明天／後天、`YYYY-MM-DD`、`M月D日`，其他說法退回訊息當天）。既有資料庫啟動時會自動補欄位。

### 本地 Embedding

預設不再用寫死的 8 維假向量做真實對話檢索。啟動時指定：

```bash
ollama pull bge-m3
python app.py --chat-mode groq --embedding ollama --auto-extract
```

- `EMBEDDING_PROVIDER`：`ollama`（本地，預設模型 `bge-m3`，可用 `OLLAMA_EMBEDDING_MODEL` 更換、`OLLAMA_HOST` 指定位址）、`openai` 或 `mock`。未設定時維持舊行為（`MOCK_MODE=false` 才啟用真實向量）。
- 寫入記憶時會記錄實際使用的模型名稱；檢索時只比較同一模型產生的向量，不同模型的資料不會混用。
- Ollama 沒啟動或模型沒下載時不會中斷：寫入的記憶標為 `none`，檢索退化為純 BM25 關鍵字；服務恢復後呼叫 `POST /api/memory/reindex` 補算。切換 embedding 模型後也請執行一次。

### 已知限制

- 「同一主體、事件、關係、不同內容」的判斷很保守，像「喜歡咖啡」與「喜歡茶」這類可以並存的偏好也會被問一次（可選 `keep_both`）。
- `write_memory` 工具（使用者明確要求「記住」）仍未記錄來源訊息，也尚未套用 `temporal_scope`。
- 擷取準確率尚未量化；`source_quote` 只驗證原文存在，不保證語意正確。
- 待確認清單目前只有 API，前端尚未提供介面。


## 日記

日記與一般筆記共用 `notes`／`note_claims`。句子來源統一存於 `claim_sources`，以 `memory_id` 或 `message_id` 表示記憶／聊天來源；日記的來源指紋、統計、版本與生成資訊直接存於 `notes`，不再另設 `diary_entries`。

> 此版資料表結構有破壞性變更，未提供舊資料庫遷移；發佈包不附帶舊的 `data/mori.db`。使用既有環境時，請先自行備份，再移除舊資料庫讓程式重新初始化。

```
GET /api/diary?date=2026-11-26   # 省略 date 為今天（台北時區）；不可讀未來日期
GET /api/diary/dates?month=2026-11
```

**延後生成、需要改才改**：沒有排程，讀取時才處理。流程：

1. **先擷取記憶**：對尚未處理的訊息跑一次批次擷取。擷取失敗時不生成也不重新生成；已有日記就照常回傳並附 `warning`，沒有日記則回 503。
2. 計算當天「來源指紋」：該日記憶的 id、內容與是否被更正。沒有日記就生成；指紋改變才重新生成；否則直接回傳已存的日記（`state`：`generated`／`regenerated`／`cached`／`empty`）。
3. 重新生成的條件：
   - 該日出現**新記憶**；
   - 該日記憶被「**理解錯誤**」更正（`correct`，舊版標為 `corrected`）。
   - 「狀態改變」（`replace`，舊版轉為 `historical`）不改變過去的內容，**不會**重新生成。
   - 只有新聊天但沒有新記憶，也不會重新生成。
4. 「當天」以台北時區的日期計算：記憶看 `valid_from`（沒有則 `recorded_at`），聊天看使用者訊息的送出時間；問候與過短訊息、更正流程自動寫入的訊息不算。

**每一句都有來源**：模型必須替每一句標註 refs（`M`＝今天的記憶、`B`＝預取的背景記憶、`C`＝今天的聊天，提示詞使用短代號而不是內部 id）。程式逐句驗證，代號不存在或沒有來源的句子直接丟棄，全部被丟棄則視為失敗、保留舊日記；資料庫寫入層也會拒絕沒有來源的句子。回傳時每句會展開來源記憶與聊天原文。

**其他**：
- 提示詞要求第一人稱、挑 3～5 個重點、依主題而非時間、只寫有依據的內容，輸出 JSON；格式錯誤重試一次。輸出上限 2,500 tokens。
- 寫日記的模型使用目前選定的聊天供應商（`ModelRouter.complete`，不帶工具、不做 Gemini→Ollama 自動備援）；`mock` 模式使用不呼叫模型的模板。
- 生成前會用混合檢索預取少量相關的舊記憶當背景，檢索失敗不影響日記。
- 同一使用者同一天的並發讀取只會生成一次。
- 生成失敗不影響既有日記（單一交易寫入）。

### 已知限制

- 日記只在「讀取」時更新；今天稍晚出現的聊天，要等有新記憶才會反映。
- 背景記憶變動不會觸發重新生成。
- 日記句子可用 `POST /api/diary/edit` 手動修改（見下方）；既有的 `/corrections/*` 流程也能改寫句子。
- 手動修改過的日記不會被自動重寫：當天之後出現新記憶時，讀取只會回傳 `stale: true` 與警告，不會覆蓋使用者親手寫的內容。
- 前端尚未提供日記介面。


### 測試用：列出所有記憶

登入後呼叫 `GET /api/memories`，會回傳目前帳號的全部記憶版本（包含 current、historical、corrected），並在每筆記憶的 `sources` 附上來源聊天訊息 ID、原文引用、訊息內容與時間。此端點只讀取登入者自己的資料，不接受 user_id 參數。

回應格式：`{ "status": "ok", "count": 1, "memories": [...] }`。


## 修改日記並同步記憶

使用者手動改寫日記的某一段時呼叫（`backend/diary_edit.py`）。

```
POST /api/diary/edit
{"date": "2026-11-26", "paragraph": 1, "text": "修改後的整段文字", "preview": false, "base_revision": 3}
```

- `date`／`paragraph`／`text` 必填；`paragraph` 可以是「現有段數 + 1」＝新增一段。
- `preview: true`：只回報會發生什麼，不寫入任何東西。
- `base_revision`：前端手上的日記版本，不符就回 409（避免蓋掉別處的修改）。

**流程**

1. 以段落編號取出原本的句子，並經由 `claim_sources` 找出這段引用的記憶（**只看記憶，不看聊天**；聊天原文不會進提示詞）。
2. 不用模型，先逐句比對（`difflib`）：
   - 完全沒變 → 什麼都不做；
   - 只差標點、或只是刪句 → 直接更新文字，不呼叫模型、不動記憶；
   - 有改寫或新增的句子 → 才把「原段落、新段落、相關記憶」交給模型判斷。
3. 模型只有三種結論：**只是用字修改**（`changes` 為空，不動記憶）／**理解錯誤**（`correct`）／**新增新事實**（`add`）。
4. 程式逐項驗證，不過就丟棄（寧可不動記憶）：記憶必須在相關記憶內且仍是目前有效的；`evidence` 必須逐字出現在「有變動的新句子」中（不能從沒改的句子推出變更）；`add` 的欄位必須合法；一次最多 6 項。格式錯誤重試一次，仍失敗則整次修改放棄、什麼都不存。
5. 套用在**同一個交易**內：記憶、待確認項目、句子與來源、歷史版本全部成功或全部回復。

**記憶怎麼變**

| 結論 | 行為 |
|---|---|
| 用字修改 | 句子沿用原本的記憶與聊天來源，記憶不動 |
| `correct`（理解錯誤） | 舊記憶標為 `corrected`，新版本沿用原本的 `valid_from`；該句改指向新記憶 |
| `add`（新事實） | 沿用保守合併：新增記憶（`valid_from` 為日記當天，`time_expression` 以日記日期換算）；與現有記憶相同則只補來源；衝突或不確定則產生待確認項目（`/api/memory/reviews`），不直接寫入 |

- 修改帶來的記憶需要「來源訊息」，所以會寫入一則系統訊息（id 以 `U_DIARY_` 開頭，內容是修改後的段落）；它不會被重新擷取，也不算日記的聊天材料。沒有任何新記憶、也沒有句子需要它時不會建立。
- 每個句子仍至少有一個來源：沒有任何記憶或聊天可關聯的新句子，以這則系統訊息當來源。
- 記憶被更正後，仍引用舊記憶的其他句子（同段未改動的句子、其他段落）會列在回應的 `needs_review_claims`，提醒前端或使用者檢查，**不會**自動改寫。
- 修改前後的段落（含來源）存入 `revisions`（`reason` 為 `diary_edit:日期:p段落`）；`notes.revision` 加 1，並記錄 `user_edited_at`。
- 修改後會重新計算當天的來源指紋，下一次讀取日記不會因此重新生成。

**回應**：`changed`、`applied`、`memory_sync`（`applied`／`preview`／`skipped`＝Mock 供應商只更新文字／`none`）、`diff`、`memory_changes`（`corrected`、`added`、`linked_existing`、`reviews`、`rejected`）、`needs_review_claims`，套用時另有更新後的整篇日記 `diary`。

**錯誤**：404 該天沒有日記、400 參數錯誤、409 版本衝突、502 模型輸出無法使用（不會存入任何內容）。

### 限制

- 一次只處理一個段落；整篇「離開畫面時儲存」需要前端逐段呼叫。
- 判斷依賴模型：它不會看到聊天，只憑相關記憶與你改的句子；驗證只能確保變更「有根據、合法」，不能保證判斷一定正確，所以先用 `preview` 看結果是安全的做法。
- 更正記憶不會自動改寫其他引用舊記憶的句子（只標記）。
