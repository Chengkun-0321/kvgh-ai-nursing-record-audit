"use client";

import { useId, useState } from "react";

import { BUTTON_PRIMARY, INPUT_CLASS } from "@/components/ui/controlStyles";
import { useAsyncAction } from "@/hooks/useAsyncAction";
import {
  type AuditSchedule,
  updateAuditSchedule,
} from "@/lib/api/auditSchedule";
import { cn } from "@/lib/utils";

import { ScheduleStatus } from "./ScheduleStatus";

type ScheduleFormProps = {
  initialSchedule: AuditSchedule;
};

/** 排程設定表單：開關與執行時間；儲存成功後以後端回傳的設定更新畫面。 */
export function ScheduleForm({ initialSchedule }: ScheduleFormProps) {
  const [saved, setSaved] = useState(initialSchedule);
  const [enabled, setEnabled] = useState(initialSchedule.enabled);
  const [runTime, setRunTime] = useState(initialSchedule.run_time);
  const [justSaved, setJustSaved] = useState(false);
  const action = useAsyncAction();
  const headingId = useId();
  const timeId = useId();

  async function save() {
    setJustSaved(false);
    const result = await action.run(() =>
      updateAuditSchedule({ enabled, run_time: runTime }),
    );
    if (result.ok) {
      setSaved(result.value);
      setEnabled(result.value.enabled);
      setRunTime(result.value.run_time);
      setJustSaved(true);
    }
  }

  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-4 rounded-panel bg-surface p-4 shadow-card lg:p-5"
    >
      <h2 id={headingId} className="text-headline">
        每日自動稽核
      </h2>
      <form
        className="flex flex-wrap items-end gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          void save();
        }}
      >
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          onClick={() => setEnabled(!enabled)}
          className="inline-flex min-h-11 items-center gap-3 rounded-full text-body font-semibold focus-ring"
        >
          <span
            aria-hidden="true"
            className={cn(
              "flex h-7 w-12 items-center rounded-full p-0.5",
              enabled
                ? "justify-end bg-accent"
                : "justify-start bg-fill-strong",
            )}
          >
            <span className="size-6 rounded-full bg-surface shadow-card" />
          </span>
          每日自動稽核：{enabled ? "開啟" : "關閉"}
        </button>
        <div className="flex flex-col gap-1">
          <label
            htmlFor={timeId}
            className="text-footnote font-semibold text-ink-secondary"
          >
            執行時間（台北時間）
          </label>
          <input
            id={timeId}
            type="time"
            required
            value={runTime}
            onChange={(event) => setRunTime(event.target.value)}
            className={cn(INPUT_CLASS, "w-40 tabular-nums")}
          />
        </div>
        <button
          type="submit"
          disabled={action.isPending}
          className={BUTTON_PRIMARY}
        >
          {action.isPending ? "儲存中…" : "儲存"}
        </button>
      </form>
      <p
        role="status"
        className="text-footnote text-positive-strong empty:hidden"
      >
        {justSaved ? "已儲存排程設定" : null}
      </p>
      {action.errorMessage && (
        <p role="alert" className="text-body text-danger">
          {action.errorMessage}
        </p>
      )}
      <ScheduleStatus schedule={saved} />
    </section>
  );
}
