# 架構決策紀錄（ADR）

記錄「為什麼這樣設計」。遇到下列情況須新增 ADR：技術選型、資料格式對照、影響多個模組的設計、推翻既有決策。

- 檔名：`NNNN-英文-kebab-case.md`，編號遞增
- 已採用的 ADR 不修改內容；要推翻時新增一份，並把舊的狀態改為「由 NNNN 取代」

## 模板

```markdown
# ADR NNNN：標題

- 狀態：提議／採用／由 NNNN 取代／廢止
- 日期：YYYY-MM-DD

## 背景
為什麼需要做這個決定。

## 決策
決定了什麼。

## 影響
好處、代價、後續需要做的事。
```

## 索引

| 編號 | 標題 | 狀態 |
|---|---|---|
| [0001](0001-sqlite-to-postgresql.md) | DB 由 SQLite 過渡到 PostgreSQL | 採用 |
| [0002](0002-llm-phi-policy.md) | 病患資料外送 LLM 政策（暫行） | 採用（暫行） |
| [0003](0003-ward-scene-3d.md) | 病房場景改用 Blender 場景模組＋React Three Fiber | 提議（視角與設定檔部分由 0004 取代） |
| [0004](0004-ward-straight-view.md) | 病房地圖預設改為正視角，保留斜視角切換，場景滿版 | 提議 |
| [0005](0005-floating-glass-shell.md) | 桌機工作區外框改為全浮動液態玻璃 | 提議（外框部分由 0008 取代） |
| [0006](0006-llm-config-settings.md) | LLM 模型設定頁（多組設定、服務類型、ChatGPT 訂閱登入、串流測試對話） | 提議 |
| [0007](0007-llm-system-prompt.md) | 共用 System Prompt（版本化、套用所有呼叫、ChatGPT 訂閱不帶 Codex 內建指示） | 提議 |
| [0008](0008-top-nav-minimal-palette.md) | 頂部導覽列與暖亞麻極簡配色（液態玻璃只當點綴） | 提議 |
| [0009](0009-backend-owns-computation.md) | 領域運算與驗證一律在後端，前端只負責渲染 | 提議 |
| [0010](0010-hospital-raw-data-viewer.md) | 院方原始資料檢視（直接讀檔、不入庫）與欄位對應 | 提議（資料歸日部分由 0011 修正） |
| [0011](0011-audit-module.md) | 稽核模組架構（七項一律經 LLM、統一流程、稽核週期與執行狀態） | 採用（決策 3、4、7、8 的部分由 0012 修正；重跑規定見 0013） |
| [0012](0012-audit-day-rules.md) | 稽核日已結束、R06 逐筆追蹤、一次性規則完成後不重跑 | 採用（決策 3 由 0013 取代） |
| [0013](0013-admission-rule-rerun.md) | 入院規則可單項重新稽核，週期改稱「入院時」 | 採用 |
| [0014](0014-home-patient-list.md) | 首頁預設病患清單與逐項稽核狀態，保留 3D 病房切換 | 採用 |
| [0015](0015-demo-login.md) | Demo 固定帳密登入（後端驗證、所有 API 需登入） | 採用（暫行；決策 4 由 0016 修改） |
| [0016](0016-api-without-login.md) | 後端 API 不需登入，網頁畫面仍需登入（院方系統串接） | 採用（暫行） |
| [0017](0017-audit-schedule.md) | 每日自動稽核排程（後端內建、往回 3 天補跑、失敗重試、排隊） | 採用 |
| [0018](0018-offline-logging.md) | 離線環境的執行紀錄（結構化 log 檔、模型全文、複製資料夾帶走） | 採用 |
| [0019](0019-postgresql-deployment.md) | Docker 部署改用 PostgreSQL，部署、更新、退版分成三支腳本 | 採用（待實機驗證） |
