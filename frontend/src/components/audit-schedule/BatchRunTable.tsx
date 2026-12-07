import type { AuditBatchRun } from "@/lib/api/auditSchedule";
import { formatDate, formatUtcDateTime } from "@/lib/format";

type BatchRunTableProps = {
  runs: AuditBatchRun[];
};

const COLUMNS = [
  "稽核日",
  "第幾次",
  "狀態",
  "病患數",
  "執行項目數",
  "失敗項目數",
  "開始時間",
  "結束時間",
  "原因",
] as const;

const CELL = "px-3 py-2 whitespace-nowrap";

/** 最近的批次紀錄；窄螢幕時表格可水平捲動。 */
export function BatchRunTable({ runs }: BatchRunTableProps) {
  return (
    <section
      aria-labelledby="batch-runs-heading"
      className="flex flex-col gap-3 rounded-panel bg-surface p-4 shadow-card lg:p-5"
    >
      <h2 id="batch-runs-heading" className="text-headline">
        最近批次紀錄
      </h2>
      {runs.length === 0 ? (
        <p className="text-body text-ink-secondary">尚無批次紀錄</p>
      ) : (
        <div
          className="overflow-x-auto"
          tabIndex={0}
          role="region"
          aria-label="批次紀錄表格"
        >
          <table className="w-full text-footnote">
            <thead className="text-left text-ink-secondary">
              <tr>
                {COLUMNS.map((column) => (
                  <th
                    key={column}
                    scope="col"
                    className={`${CELL} font-semibold`}
                  >
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-separator">
              {runs.map((run) => (
                <tr key={run.id}>
                  <th scope="row" className={`${CELL} text-left font-medium`}>
                    {formatDate(run.business_date)}
                  </th>
                  <td className={`${CELL} tabular-nums`}>{run.attempt}</td>
                  <td className={CELL}>{run.status_label}</td>
                  <td className={`${CELL} tabular-nums`}>
                    {run.patient_count}
                  </td>
                  <td className={`${CELL} tabular-nums`}>
                    {run.executed_count}
                  </td>
                  <td className={`${CELL} tabular-nums`}>{run.failed_count}</td>
                  <td className={`${CELL} tabular-nums`}>
                    {formatUtcDateTime(run.started_at)}
                  </td>
                  <td className={`${CELL} tabular-nums`}>
                    {run.finished_at ? formatUtcDateTime(run.finished_at) : "—"}
                  </td>
                  <td className="min-w-48 px-3 py-2 text-ink-secondary">
                    {run.reason ?? "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
