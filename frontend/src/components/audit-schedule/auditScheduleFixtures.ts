import type { AuditBatchRun, AuditSchedule } from "@/lib/api/auditSchedule";

export function makeSchedule(
  overrides: Partial<AuditSchedule> = {},
): AuditSchedule {
  return {
    enabled: true,
    run_time: "02:00",
    next_run_at: "2026-12-07T18:00:00Z",
    llm_config_name: "院內模型",
    llm_model: "gpt-test",
    behavior_note: "開啟後會自動補稽核最近 3 天內有資料、還沒完成的日子。",
    ...overrides,
  };
}

export function makeRun(overrides: Partial<AuditBatchRun> = {}): AuditBatchRun {
  return {
    id: "run-1",
    business_date: "2026-12-06",
    attempt: 1,
    status: "PARTIALLY_FAILED",
    status_label: "部分失敗",
    started_at: "2026-12-06T18:00:00Z",
    finished_at: "2026-12-06T18:30:00Z",
    patient_count: 12,
    executed_count: 80,
    failed_count: 2,
    reason: "2 項呼叫模型失敗",
    ...overrides,
  };
}
