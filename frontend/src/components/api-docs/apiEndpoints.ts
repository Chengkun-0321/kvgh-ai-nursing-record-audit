import {
  BED_BOARD_EXAMPLE,
  PATIENT_AUDITS_EXAMPLE,
  WARD_LIST_EXAMPLE,
} from "./apiExamples";

export type ApiParam = {
  name: string;
  location: "路徑" | "查詢";
  required: boolean;
  example: string;
  description: string;
};

export type ApiField = {
  name: string;
  description: string;
};

export type ApiEndpoint = {
  id: string;
  title: string;
  purpose: string;
  whenToCall: string;
  method: "GET";
  path: string;
  params: readonly ApiParam[];
  curl: string;
  responseExample: unknown;
  fields: readonly ApiField[];
};

const BUSINESS_DATE_PARAM: ApiParam = {
  name: "business_date",
  location: "查詢",
  required: false,
  example: "2026-11-05",
  description:
    "稽核日期（YYYY-MM-DD）；不帶時為「已結束的最新資料日」（今天的資料要到隔天才會成為預設）",
};

/** 院方護理系統串接會用到的 API，依畫面使用順序排列。 */
export const API_ENDPOINTS: readonly ApiEndpoint[] = [
  {
    id: "bed-board",
    title: "病床總覽（病房病患清單與七項稽核狀態）",
    purpose:
      "稽核頁的主畫面：一個病房每床的病患、整體狀態與 R01–R07 逐項狀態。",
    whenToCall:
      "打開稽核頁時，用護理師所屬的病房代碼直接呼叫；切換病房後再呼叫一次。",
    method: "GET",
    path: "/api/v1/wards/{ward_code}/bed-board",
    params: [
      {
        name: "ward_code",
        location: "路徑",
        required: true,
        example: "W63",
        description:
          "病房代碼，格式為 1–3 個大寫英文字母加 1–4 位數字；小寫或其他格式回 422",
      },
      BUSINESS_DATE_PARAM,
    ],
    curl: "curl http://<部署主機>:<埠>/api/v1/wards/W63/bed-board",
    responseExample: BED_BOARD_EXAMPLE,
    fields: [
      {
        name: "rules[]",
        description: "表頭：七項稽核的代碼、名稱、簡稱（依此順序排欄）",
      },
      { name: "beds[].bed_code", description: "床號" },
      {
        name: "beds[].patient",
        description: "病患摘要；院方資料沒有的欄位為 null",
      },
      {
        name: "beds[].status_label",
        description:
          "該床整體狀態：各項「最新一次已完成」結果中最嚴重的判定；都還沒完成時為「尚未稽核」。只有部分項目完成時也可能是「紀錄完整」，要搭配稽核進度看",
      },
      {
        name: "beds[].audit_progress_text",
        description:
          "稽核進度，例「已稽核 4／5 項」（audited_rule_count／auditable_rule_count）",
      },
      {
        name: "beds[].rule_cells[]",
        description: "逐項狀態：state 為狀態代碼，label 為顯示文字",
      },
      {
        name: "beds[].pending_findings[]",
        description:
          "需處理的發現（已排除 PASS），依嚴重度排序；空陣列不代表全部通過，此時顯示 empty_findings_text",
      },
      { name: "status_counts[]", description: "各狀態的床數，可做頁首統計" },
    ],
  },
  {
    id: "wards",
    title: "病房清單",
    purpose: "列出有院方資料的病房。",
    whenToCall:
      "只給「切換病房」的下拉選單用；打開頁面時不需要先呼叫。此 API 為選用，可改用院方自己的病房清單；選到本系統沒有資料的病房時，病床總覽回 404。",
    method: "GET",
    path: "/api/v1/wards",
    params: [],
    curl: "curl http://<部署主機>:<埠>/api/v1/wards",
    responseExample: WARD_LIST_EXAMPLE,
    fields: [
      { name: "wards[].ward_code", description: "病房代碼，帶入病床總覽" },
      { name: "wards[].display_name", description: "顯示名稱" },
      {
        name: "wards[].latest_business_date",
        description: "最新一天的資料日期；沒有任何資料時 wards 為空陣列",
      },
      {
        name: "default_ward_code",
        description: "本系統首頁的預設病房，院方可忽略",
      },
    ],
  },
  {
    id: "patient-audits",
    title: "單一病患的稽核結果與判定依據（Evidence）",
    purpose:
      "一位病患某一天七項稽核的結果、發現與判定依據（Evidence，院方紀錄的原文片段）。入院規則（R01、R03）固定顯示入院日的結果。",
    whenToCall:
      "在清單上點選病患時呼叫；patient_key 取自病床總覽的 beds[].patient.patient_key，business_date 帶入病床總覽回傳的 business_date，兩邊日期才會一致。",
    method: "GET",
    path: "/api/v1/patients/{patient_key}/audits",
    params: [
      {
        name: "patient_key",
        location: "路徑",
        required: true,
        example: "00000001",
        description: "病患匿名鍵（1–32 個英數字，與病歷號的對應尚待決定）",
      },
      BUSINESS_DATE_PARAM,
    ],
    curl: "curl http://<部署主機>:<埠>/api/v1/patients/00000001/audits?business_date=2026-11-05",
    responseExample: PATIENT_AUDITS_EXAMPLE,
    fields: [
      {
        name: "rules[].latest_run",
        description: "最新一次執行結果；還沒稽核時為 null（整個回應仍是 200）",
      },
      {
        name: "rules[].latest_run.status_label",
        description:
          "執行狀態（已完成／執行失敗／當日無此事件／院方尚未提供資料），與判定分開；不是「已完成」時，判定與摘要可能為 null",
      },
      {
        name: "rules[].effective_business_date",
        description: "這一項實際稽核的日期：入院規則為入院日，其餘為所選日期",
      },
      {
        name: "rules[].availability.label",
        description:
          "該項當天能否稽核，不能時 reason 說明原因（例如稽核日尚未結束；R05、R07 目前為院方尚未提供資料）",
      },
      {
        name: "rules[].latest_run.verdict_label",
        description: "判定（紀錄完整／需確認／無法判定…）",
      },
      { name: "rules[].latest_run.summary", description: "一句話摘要" },
      {
        name: "rules[].latest_run.findings[].message",
        description: "發現的說明文字",
      },
      {
        name: "rules[].latest_run.findings[].evidence[]",
        description:
          "判定依據：來源、紀錄時間、欄位與原文片段；record_id 是本系統由內容算出的識別碼，不是院方的紀錄編號",
      },
      {
        name: "previous_date／next_date",
        description:
          "前後一個有資料的日期（中間缺日會跳過），可做日期切換；沒有時為 null",
      },
    ],
  },
];
