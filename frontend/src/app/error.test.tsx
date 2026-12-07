// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";

import { reportClientError } from "@/lib/api/clientErrors";

import ErrorPage from "./error";

vi.mock("@/lib/api/clientErrors", () => ({
  reportClientError: vi.fn().mockResolvedValue(undefined),
}));

afterEach(() => vi.clearAllMocks());

it("錯誤邊界掛載後回報，保留既有畫面與 retry", async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const container = document.createElement("div");
  const root = createRoot(container);
  const error = Object.assign(new Error("虛構錯誤"), { digest: "test-digest" });
  const retry = vi.fn();

  await act(async () => root.render(<ErrorPage error={error} retry={retry} />));
  expect(reportClientError).toHaveBeenCalledWith(error, "boundary");
  expect(container.textContent).toContain("資料載入失敗");
  await act(async () => container.querySelector("button")?.click());
  expect(retry).toHaveBeenCalledOnce();
  await act(async () => root.unmount());
});
