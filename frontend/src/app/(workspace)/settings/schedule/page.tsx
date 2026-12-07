import type { Metadata } from "next";
import { connection } from "next/server";

import { BatchRunTable } from "@/components/audit-schedule/BatchRunTable";
import { ScheduleForm } from "@/components/audit-schedule/ScheduleForm";
import { WarningCircleIcon } from "@/components/ui/icons";
import { loadAuditSchedule } from "@/lib/api/auditSchedule";

export const metadata: Metadata = {
  title: "批次排程｜護理稽核系統",
};

// 每次開啟都向後端讀取目前的設定與批次紀錄，不使用建置時的快照
export default async function AuditSchedulePage() {
  await connection();
  const result = await loadAuditSchedule();

  const header = (
    <header>
      <p className="text-footnote font-semibold text-ink-secondary">設定</p>
      <h1 className="text-large-title">批次排程</h1>
      <p className="mt-1 text-body text-ink-secondary">
        設定每天自動稽核的時間；系統會依排程替所有病患執行七項稽核。
      </p>
    </header>
  );

  if (result.ok) {
    return (
      <div className="flex max-w-4xl flex-col gap-4">
        {header}
        <ScheduleForm initialSchedule={result.schedule} />
        <BatchRunTable runs={result.runs} />
      </div>
    );
  }
  return (
    <div className="flex max-w-2xl flex-col gap-4">
      {header}
      <p
        role="alert"
        className="flex items-start gap-2 rounded-panel bg-surface p-5 text-body text-ink shadow-card"
      >
        <WarningCircleIcon
          aria-hidden="true"
          className="mt-0.5 size-5 shrink-0 text-danger"
        />
        {result.message}
      </p>
    </div>
  );
}
