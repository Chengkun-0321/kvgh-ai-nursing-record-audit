import type { ApiEndpoint } from "./apiEndpoints";
import { CodeBlock } from "./CodeBlock";

type EndpointSectionProps = {
  endpoint: ApiEndpoint;
  index: number;
};

const CELL = "py-1.5 pr-3 align-top";
const HEAD = "py-1 pr-3 font-semibold";

/** 一支 API 的說明：用途、呼叫方式、參數、範例與重點欄位。 */
export function EndpointSection({ endpoint, index }: EndpointSectionProps) {
  const headingId = `api-${endpoint.id}`;
  return (
    <section
      aria-labelledby={headingId}
      className="flex flex-col gap-4 rounded-panel bg-surface p-6 shadow-card"
    >
      <header className="flex flex-col gap-2">
        <h2 id={headingId} className="text-title">
          {index}. {endpoint.title}
        </h2>
        <p className="flex flex-wrap items-center gap-2">
          <span className="rounded-full bg-accent-tint px-2.5 py-0.5 text-footnote font-semibold text-accent-strong">
            {endpoint.method}
          </span>
          <code className="font-mono text-body break-all">{endpoint.path}</code>
        </p>
        <p className="text-body">{endpoint.purpose}</p>
        <p className="text-body text-ink-secondary">
          何時呼叫：{endpoint.whenToCall}
        </p>
      </header>

      <div className="flex flex-col gap-1.5">
        <h3 className="text-footnote font-semibold text-ink-secondary">參數</h3>
        {endpoint.params.length === 0 ? (
          <p className="text-body">無</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-xl text-footnote">
              <thead className="text-left text-ink-secondary">
                <tr>
                  <th scope="col" className={HEAD}>
                    名稱
                  </th>
                  <th scope="col" className={HEAD}>
                    位置
                  </th>
                  <th scope="col" className={HEAD}>
                    必填
                  </th>
                  <th scope="col" className={HEAD}>
                    範例
                  </th>
                  <th scope="col" className={HEAD}>
                    說明
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-separator">
                {endpoint.params.map((param) => (
                  <tr key={param.name}>
                    <th
                      scope="row"
                      className={`${CELL} text-left font-mono font-medium`}
                    >
                      {param.name}
                    </th>
                    <td className={`${CELL} whitespace-nowrap`}>
                      {param.location}
                    </td>
                    <td className={`${CELL} whitespace-nowrap`}>
                      {param.required ? "是" : "否"}
                    </td>
                    <td className={`${CELL} font-mono whitespace-nowrap`}>
                      {param.example}
                    </td>
                    <td className={CELL}>{param.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <CodeBlock label="呼叫範例" code={endpoint.curl} />
      <CodeBlock
        label="回傳範例（假資料，陣列只列 1–2 筆）"
        code={JSON.stringify(endpoint.responseExample, null, 2)}
      />

      <div className="flex flex-col gap-1.5">
        <h3 className="text-footnote font-semibold text-ink-secondary">
          重點欄位
        </h3>
        <dl className="divide-y divide-separator text-footnote">
          {endpoint.fields.map((field) => (
            <div
              key={field.name}
              className="flex flex-col gap-0.5 py-1.5 sm:flex-row sm:gap-3"
            >
              <dt className="font-mono font-medium sm:w-72 sm:shrink-0">
                {field.name}
              </dt>
              <dd>{field.description}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}
