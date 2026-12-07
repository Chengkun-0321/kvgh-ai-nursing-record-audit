const BASICS: readonly { label: string; value: string }[] = [
  { label: "Base URL", value: "http://<部署主機>:<埠>/api/v1" },
  { label: "認證", value: "不需要，直接呼叫（院內網路）" },
  { label: "格式", value: "回傳 JSON（UTF-8）；只需 GET" },
  { label: "日期", value: "YYYY-MM-DD，以台灣時間（Asia/Taipei）為準" },
  {
    label: "資料更新",
    value:
      "每天依設定時間（預設 02:00）由排程自動稽核前一天；資料晚到或執行失敗時，最近 3 天內會自動補跑",
  },
  {
    label: "錯誤",
    value:
      '{"detail": "說明文字"}；查無病房、病患或該日資料回 404，參數格式錯誤（含日期、小寫病房代碼）回 422，院方資料檔損壞等伺服器錯誤回 500',
  },
];

const FLOW: readonly string[] = [
  "打開稽核頁：用護理師所屬的病房代碼呼叫「病床總覽」，直接顯示清單。",
  "切換病房：下拉選單用「病房清單」取得可選的病房，選定後再呼叫「病床總覽」。",
  "點選病患：呼叫「單一病患的稽核結果」，帶入病床總覽的日期，顯示發現與判定依據（Evidence）。",
];

const NOTES: readonly string[] = [
  "病房代碼需與本系統一致（例如 W63）；院方代碼不同時需另外對應。",
  "patient_key 是匿名鍵，與病歷號的對應方式尚待決定。",
  "同一位病人若在不同日期出現在不同病房，目前只會找病房代碼排序最前面的那個病房，可能查不到另一個病房當天的資料（已知限制）。",
  '若從瀏覽器跨網域呼叫，部署端需設定允許的來源：Docker 部署設根目錄 .env 的 CORS_ALLOWED_ORIGINS，直接啟動後端則設 CORS_ORIGINS；值為 JSON 陣列，每筆含協定、主機與連接埠，例如 ["http://nis.example:8080"]。由院方伺服器呼叫則不需要。',
  "顯示文字（狀態名稱、摘要、訊息）由後端產生，畫面直接顯示即可，不需自行判斷。",
];

/** API 說明頁的共通資訊：呼叫方式、畫面流程與注意事項。 */
export function ApiDocsIntro() {
  return (
    <section
      aria-labelledby="api-docs-basics"
      className="flex flex-col gap-5 rounded-panel bg-surface p-6 shadow-card"
    >
      <h2 id="api-docs-basics" className="text-title">
        基本資訊
      </h2>
      <dl className="divide-y divide-separator text-body">
        {BASICS.map((item) => (
          <div
            key={item.label}
            className="flex flex-col gap-0.5 py-2 sm:flex-row sm:gap-3"
          >
            <dt className="font-semibold sm:w-28 sm:shrink-0">{item.label}</dt>
            <dd className="break-all">{item.value}</dd>
          </div>
        ))}
      </dl>
      <div className="flex flex-col gap-2">
        <h3 className="text-headline">畫面流程</h3>
        <ol className="list-decimal space-y-1 pl-6 text-body">
          {FLOW.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      </div>
      <div className="flex flex-col gap-2">
        <h3 className="text-headline">注意事項</h3>
        <ul className="list-disc space-y-1 pl-6 text-body">
          {NOTES.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      </div>
    </section>
  );
}
