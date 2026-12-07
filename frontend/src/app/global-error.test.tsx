// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, expect, it, vi } from "vitest";

import { reportClientError } from "@/lib/api/clientErrors";

import GlobalError from "./global-error";

vi.mock("@/lib/api/clientErrors", () => ({
  reportClientError: vi.fn().mockResolvedValue(undefined),
}));

afterEach(() => vi.clearAllMocks());

it("自帶 html、body 與基本樣式，不需 Providers 即可呈現", () => {
  const html = renderToStaticMarkup(
    <GlobalError error={new Error("虛構錯誤")} retry={vi.fn()} />,
  );

  expect(html).toContain('<html lang="zh-Hant">');
  expect(html).toContain("<body>");
  expect(html).toContain("<style>");
  expect(html).toContain("系統暫時無法顯示");
  expect(html).toContain("重新載入");
});

it("根層錯誤會回報並保留 retry", async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const root = createRoot(document);
  const error = new Error("根層虛構錯誤");
  const retry = vi.fn();

  await act(async () =>
    root.render(<GlobalError error={error} retry={retry} />),
  );
  expect(reportClientError).toHaveBeenCalledWith(error, "global");
  await act(async () => document.querySelector("button")?.click());
  expect(retry).toHaveBeenCalledOnce();
  await act(async () => root.unmount());
});
