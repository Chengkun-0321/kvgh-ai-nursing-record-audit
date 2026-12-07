import Link from "next/link";

import { InfoIcon, WarningCircleIcon } from "@/components/ui/icons";
import type { AuditSchedule } from "@/lib/api/auditSchedule";
import { formatUtcDateTime } from "@/lib/format";

type ScheduleStatusProps = {
  schedule: AuditSchedule;
};

/** 已儲存設定的唯讀資訊：說明、下次執行時間、排程將使用的模型。 */
export function ScheduleStatus({ schedule }: ScheduleStatusProps) {
  const hasModel =
    schedule.llm_config_name !== null && schedule.llm_model !== null;
  return (
    <div className="flex flex-col gap-3">
      <p className="flex items-start gap-1.5 text-footnote text-ink-secondary">
        <InfoIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        {schedule.behavior_note}
      </p>
      <dl className="grid gap-3 sm:grid-cols-2">
        <div>
          <dt className="text-footnote font-semibold text-ink-secondary">
            下次執行時間
          </dt>
          <dd className="text-body tabular-nums">
            {schedule.next_run_at
              ? formatUtcDateTime(schedule.next_run_at)
              : "排程未開啟"}
          </dd>
        </div>
        <div>
          <dt className="text-footnote font-semibold text-ink-secondary">
            使用的模型
          </dt>
          <dd className="text-body">
            {hasModel ? (
              `排程將使用：${schedule.llm_config_name}（${schedule.llm_model}）`
            ) : (
              <span
                role="alert"
                className="flex items-start gap-1.5 text-verdict-warning-strong"
              >
                <WarningCircleIcon
                  weight="fill"
                  aria-hidden="true"
                  className="mt-0.5 size-5 shrink-0"
                />
                <span>
                  尚未設定使用中的模型，排程無法執行。
                  <Link
                    href="/settings/llm"
                    className="ml-1 inline-flex min-h-11 items-center font-semibold text-accent-strong underline focus-ring"
                  >
                    前往 LLM 模型設定
                  </Link>
                </span>
              </span>
            )}
          </dd>
        </div>
      </dl>
    </div>
  );
}
