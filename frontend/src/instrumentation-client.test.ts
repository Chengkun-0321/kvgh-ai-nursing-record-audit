// @vitest-environment jsdom
import { beforeAll, beforeEach, expect, it, vi } from "vitest";

import { reportClientError } from "@/lib/api/clientErrors";

vi.mock("@/lib/api/clientErrors", () => ({
  reportClientError: vi.fn().mockResolvedValue(undefined),
}));

beforeAll(async () => {
  await import("./instrumentation-client");
});

beforeEach(() => vi.clearAllMocks());

it("模組載入後、尚未掛載元件即可回報 window error", () => {
  const error = new TypeError("hydration 失敗");

  window.dispatchEvent(
    new ErrorEvent("error", {
      error,
      filename: "/chunk.js?key=private#hash",
      lineno: 12,
    }),
  );

  expect(reportClientError).toHaveBeenCalledWith(error, "window", [
    { file: "/chunk.js?key=private#hash", line: 12 },
  ]);
});

it("沒有 error 物件時仍回報訊息", () => {
  window.dispatchEvent(new ErrorEvent("error", { message: "載入失敗" }));

  expect(reportClientError).toHaveBeenCalledWith(
    expect.objectContaining({ message: "載入失敗" }),
    "window",
    undefined,
  );
});

it("回報未處理的 Promise rejection", () => {
  const event = new Event("unhandledrejection");
  const reason = new Error("非同步失敗");
  Object.defineProperty(event, "reason", { value: reason });

  window.dispatchEvent(event);

  expect(reportClientError).toHaveBeenCalledWith(reason, "window");
});
