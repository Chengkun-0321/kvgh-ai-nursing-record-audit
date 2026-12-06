type CodeBlockProps = {
  label: string;
  code: string;
};

/** 呼叫範例與回傳範例的程式碼區塊；過長時在區塊內捲動。 */
export function CodeBlock({ label, code }: CodeBlockProps) {
  return (
    <figure className="flex min-w-0 flex-col gap-1.5">
      <figcaption className="text-footnote font-semibold text-ink-secondary">
        {label}
      </figcaption>
      <pre className="max-h-[28rem] overflow-auto rounded-card bg-canvas p-4 font-mono text-footnote whitespace-pre">
        {code}
      </pre>
    </figure>
  );
}
