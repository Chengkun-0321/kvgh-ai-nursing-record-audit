# ADR 0016：後端 API 不需登入，網頁畫面仍需登入

- 狀態：採用（暫行；正式登入與權限仍待決）
- 日期：2026-12-07
- 修改：[ADR 0015](0015-demo-login.md) 決策 4（「其餘 `/api/v1/*` 未登入一律回 401」）

## 背景

院方會在自己的護理系統刻稽核頁面，由院方系統直接呼叫我們的後端 API。使用情境如下：護理師、護理長先登入院方帳號，再打開稽核頁，預設看到自己病房的病患清單與 R01–R07 稽核狀態，也可以切換到其他病房。稽核結果由排程自動產生（排程尚未實作）。

ADR 0015 規定所有 API 都要帶 demo 登入的 session cookie。院方系統沒有這個 cookie，呼叫任何 API 都會收到 401。

系統部署在院內封閉網路，使用者決定先不做 API key 之類的驗證。

## 決策

1. **業務 API 一律不需登入**。`router.py` 不再在 router 層級套用 `require_session`，`/api/v1/*` 除了 `/auth/*` 之外都可以直接呼叫。`GET /auth/session` 仍需 session，未登入回 401；登入帳密錯誤也仍回 401。
2. **網頁畫面仍需登入**。下列機制不變，由它們擋住未登入的畫面：
   - `/auth/login`、`/auth/logout`、`/auth/session`
   - session cookie 與 `DEMO_LOGIN_*` 設定
   - 前端 `proxy.ts` 與 workspace layout 的 `getCurrentUser()`
3. 院方串接用的 API（病房清單、病床總覽、病患稽核結果）的說明，放在前端「API 說明」分頁。

## 影響

- 院方系統呼叫 API 時，不需要處理 token 或 cookie。
- **網頁登入只擋住畫面，擋不住直接呼叫 API**。能連到後端的人都可以：
  - 讀取病患與稽核資料；
  - 修改模型設定（含 API 位址）與 system prompt；
  - 手動執行稽核。
  其中，若有人把模型設定的 API 位址改成自己的伺服器，系統之後呼叫模型時，會把已存的 API key 和病患資料一起送過去。
- nginx 會把 `/api/` 轉給後端。因此 [deployment-docker.md](../deployment-docker.md) 中的對外 HTTPS demo 站更新到此版本後，上述 API 在網際網路上也會公開。這個站必須另外以網路層限制，或不要部署此版本。
- 模型設定與 system prompt 的修改仍會寫入 `setting_change_logs`（時間、對象、操作、欄位），但 `actor` 為空，查不到是誰改的。

## 切換條件

出現下列任一情況時，須另立 ADR 恢復 API 驗證：

- 系統部署在可以從院外連線的位置；
- 院方要求；
- 接入正式使用者權限。

恢復的方式包括：院方系統呼叫用的 API key、修改類 API 限定管理員，或網路層白名單。
