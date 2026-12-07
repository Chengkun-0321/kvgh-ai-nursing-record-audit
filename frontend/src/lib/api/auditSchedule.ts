import type { components } from "@/types/api";

import { apiJson, toErrorMessage } from "./client";

export type AuditSchedule = components["schemas"]["AuditScheduleRead"];
export type AuditScheduleUpdate = components["schemas"]["AuditScheduleUpdate"];
export type AuditBatchRun = components["schemas"]["AuditBatchRunRead"];

const BASE_PATH = "/api/v1/audit-schedule";

/** 設定頁顯示的最近批次紀錄筆數 */
export const BATCH_RUN_LIMIT = 10;

/** 取得排程設定（含下次執行時間與將使用的模型）。 */
export function getAuditSchedule(): Promise<AuditSchedule> {
  return apiJson<AuditSchedule>(BASE_PATH);
}

/** 更新排程設定（開關與每日執行時間 HH:MM），回傳更新後的設定。 */
export function updateAuditSchedule(
  payload: AuditScheduleUpdate,
): Promise<AuditSchedule> {
  return apiJson<AuditSchedule>(BASE_PATH, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

/** 取得最近的批次紀錄（新到舊）。 */
export function listAuditBatchRuns(
  limit: number = BATCH_RUN_LIMIT,
): Promise<AuditBatchRun[]> {
  return apiJson<AuditBatchRun[]>(`${BASE_PATH}/runs?limit=${limit}`);
}

export type AuditScheduleLoadResult =
  | { ok: true; schedule: AuditSchedule; runs: AuditBatchRun[] }
  | { ok: false; message: string };

/** 讀取設定頁所需的資料；失敗時回傳可顯示的訊息，不讓頁面整個失敗。 */
export async function loadAuditSchedule(): Promise<AuditScheduleLoadResult> {
  try {
    const [schedule, runs] = await Promise.all([
      getAuditSchedule(),
      listAuditBatchRuns(),
    ]);
    return { ok: true, schedule, runs };
  } catch (error) {
    return { ok: false, message: toErrorMessage(error) };
  }
}
