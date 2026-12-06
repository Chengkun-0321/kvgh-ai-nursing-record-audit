import type { components } from "@/types/api";

type Schemas = components["schemas"];

// 回傳範例以產生的 API 型別（src/types/api.ts）約束：後端改了欄位並重新產生型別後，typecheck 會指出範例過時；
// 欄位的意義是否正確仍須人工核對。
// 內容為示意用假資料，陣列只留 1–2 筆。

export const WARD_LIST_EXAMPLE = {
  default_ward_code: "W63",
  wards: [
    {
      ward_code: "W63",
      display_name: "W63 病房",
      business_dates: ["2026-11-04", "2026-11-05"],
      latest_business_date: "2026-11-05",
      latest_patient_count: 41,
    },
  ],
} satisfies Schemas["WardListRead"];

export const BED_BOARD_EXAMPLE = {
  ward_code: "W63",
  display_name: "W63 病房",
  business_date: "2026-11-05",
  bed_count: 41,
  status_counts: [
    { status: "WARNING", label: "需確認", count: 10 },
    { status: "NOT_AUDITED", label: "尚未稽核", count: 25 },
  ],
  rules: [
    {
      rule_code: "R04",
      name: "身評異常追蹤",
      short_name: "異常追蹤",
    },
  ],
  beds: [
    {
      bed_code: "W63-001",
      patient: {
        patient_key: "00000001",
        name: null,
        sex: null,
        age_years: null,
        age_group: null,
        admission_date: "2026-11-02",
        length_of_stay_days: 3,
      },
      status: "WARNING",
      status_label: "需確認",
      summary_text: "需確認 1 項",
      is_pending: true,
      pending_findings: [
        {
          rule_code: "R04",
          verdict: "WARNING",
          verdict_label: "需確認",
          message: "身評睡眠異常，當日護理紀錄未見相應描述，請確認。",
          recorded_at: "2026-11-06T02:05:14Z",
        },
      ],
      empty_findings_text: "",
      audited_rule_count: 5,
      auditable_rule_count: 5,
      audit_progress_text: "已稽核 5／5 項",
      rule_cells: [
        {
          rule_code: "R04",
          state: "WARNING",
          label: "需確認",
          verdict: "WARNING",
          finding_count: 1,
        },
      ],
    },
  ],
} satisfies Schemas["WardBedBoardRead"];

export const PATIENT_AUDITS_EXAMPLE = {
  patient_key: "00000001",
  ward_code: "W63",
  bed_code: "W63-001",
  admitted_at: "2026-11-02T11:58:54+08:00",
  admitted_at_text: "2026-11-02 11:58:54",
  business_date: "2026-11-05",
  available_dates: ["2026-11-04", "2026-11-05"],
  previous_date: "2026-11-04",
  next_date: null,
  rules: [
    {
      rule_code: "R04",
      name: "身評異常追蹤",
      description: "身體評估的異常項目，當日護理紀錄是否有相應描述。",
      cycle: "daily",
      cycle_label: "每日",
      effective_business_date: "2026-11-05",
      availability: { state: "available", label: "可稽核", reason: null },
      can_run: true,
      include_in_run_all: true,
      is_running: false,
      latest_run: {
        id: "00000000-0000-0000-0000-000000000001",
        rule_code: "R04",
        rule_name: "身評異常追蹤",
        patient_key: "00000001",
        business_date: "2026-11-05",
        status: "COMPLETED",
        status_label: "已完成",
        status_reason: null,
        verdict: "WARNING",
        verdict_label: "需確認",
        summary: "身評有 1 項異常，當日護理紀錄未見相應描述。",
        findings: [
          {
            position: 0,
            item: "睡眠",
            verdict: "WARNING",
            verdict_label: "需確認",
            message: "身評睡眠異常，當日護理紀錄未見相應描述，請確認。",
            evidence: [
              {
                source: "daily_physical_assessment",
                source_label: "每日身體評估",
                record_id: "0000000000000001",
                field: "睡眠",
                business_date: "2026-11-05",
                time_text: "2026-11-05 09:12:00",
                recorded_at: "2026-11-05T09:12:00+08:00",
                excerpt: "睡眠：入睡困難",
              },
            ],
          },
        ],
        details: null,
        model: "openai_compatible/<院內模型>",
        prompt_version: 1,
        system_prompt_version: 1,
        duration_ms: 9860,
        created_at: "2026-11-06T02:05:14Z",
      },
    },
  ],
} satisfies Schemas["PatientAuditDayRead"];
