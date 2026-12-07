"use client";

import { useEffect } from "react";

import { reportClientError } from "@/lib/api/clientErrors";

type GlobalErrorProps = {
  error: Error & { digest?: string };
  retry: () => void;
};

export default function GlobalError({ error, retry }: GlobalErrorProps) {
  useEffect(() => {
    void reportClientError(error, "global");
  }, [error]);

  return (
    <html lang="zh-Hant">
      <head>
        <title>系統暫時無法顯示</title>
        <style>{`
          body { margin: 0; background: var(--color-canvas, #f6f3ee);
            color: var(--color-ink, #1f2a2c); font-family: system-ui, sans-serif; }
          main { min-height: 100dvh; display: grid; place-items: center; padding: 1rem;
            box-sizing: border-box; }
          section { width: 100%; max-width: 24rem; text-align: center;
            box-sizing: border-box; padding: 2rem; border-radius: 1.75rem;
            background: var(--color-surface, #fff); }
          h1 { font-size: 1.5rem; } p { line-height: 1.5; }
          button { min-height: 44px; width: 100%; border: 0; border-radius: 999px;
            background: var(--color-accent, #0e7490);
            color: var(--color-accent-contrast, #fff); font: inherit; cursor: pointer; }
          button:focus-visible { outline: 3px solid var(--color-accent, #0e7490);
            outline-offset: 4px; }
        `}</style>
      </head>
      <body>
        <main>
          <section>
            <h1>系統暫時無法顯示</h1>
            <p>畫面載入時發生問題，請重新載入或稍後再試。</p>
            <button type="button" onClick={retry}>
              重新載入
            </button>
          </section>
        </main>
      </body>
    </html>
  );
}
