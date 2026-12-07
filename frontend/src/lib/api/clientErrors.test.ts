// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { components } from "@/types/api";

type ClientError = components["schemas"]["ClientErrorCreate"];
let report: typeof import("./clientErrors").reportClientError;
const fetchMock = vi.fn<typeof fetch>();

beforeEach(async () => {
  vi.resetModules();
  vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "https://backend.test");
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockReset().mockResolvedValue(new Response(null, { status: 204 }));
  window.history.replaceState(null, "", "/test?token=private#secret");
  report = (await import("./clientErrors")).reportClientError;
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

function sentBody(): ClientError {
  return JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)) as ClientError;
}

it("經既有 base URL 使用 keepalive，送出前清掉訊息與堆疊的 query 與 hash", async () => {
  const error = new Error(
    "失敗 https://example.test/a?token=private#secret 及 /page?key=hidden#hash",
  );
  error.stack =
    "Error\n    at render (https://example.test/a.js?token=private#hash:12:34)\nfn@https://example.test/b.js#private:56:78";
  Object.assign(error, { digest: "next-digest" });

  await report(error, "boundary");

  expect(fetchMock).toHaveBeenCalledWith(
    "https://backend.test/api/v1/client-errors",
    expect.objectContaining({ method: "POST", keepalive: true }),
  );
  expect(sentBody()).toEqual({
    name: "Error",
    message: "失敗 https://example.test/a 及 /page",
    route: "/test",
    digest: "next-digest",
    source: "boundary",
    frames: [
      { file: "https://example.test/a.js", line: 12 },
      { file: "https://example.test/b.js", line: 56 },
    ],
  });
});

it("同一錯誤跨來源於 10 秒內只送一次，到期後可再次回報", async () => {
  let now = 100_000;
  vi.spyOn(Date, "now").mockImplementation(() => now);
  const error = new Error("相同錯誤");

  await report(error, "window");
  now += 9_999;
  await report(error, "boundary");
  expect(fetchMock).toHaveBeenCalledTimes(1);
  now += 1;
  await report(error, "global");
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("不同名稱、訊息或路由仍各自回報，query 改變不會繞過去重", async () => {
  await report(new Error("a"), "window");
  window.history.replaceState(null, "", "/test?key=other#other");
  await report(new Error("a"), "boundary");
  await report(new TypeError("a"), "window");
  await report(new Error("b"), "window");
  window.history.replaceState(null, "", "/other");
  await report(new Error("a"), "window");

  expect(fetchMock).toHaveBeenCalledTimes(4);
});

it.each(["reject", "throw", "http"])(
  "回報 %s 失敗不拋出、不重試，也不遞迴",
  async (failure) => {
    if (failure === "reject") fetchMock.mockRejectedValue(new Error("離線"));
    if (failure === "throw")
      fetchMock.mockImplementation(() => {
        throw new Error("離線");
      });
    if (failure === "http")
      fetchMock.mockResolvedValue(new Response(null, { status: 500 }));

    await expect(
      report(new Error("畫面錯誤"), "window"),
    ).resolves.toBeUndefined();
    await report(new Error("畫面錯誤"), "boundary");

    expect(fetchMock).toHaveBeenCalledTimes(1);
  },
);

it("同源部署沿用空 base URL，最多送五筆已清理的 frame", async () => {
  vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", "");
  const frames = Array.from({ length: 8 }, (_, line) => ({
    file: "/chunk.js?key=private#hash",
    line,
  }));

  await report("字串錯誤", "window", frames);

  expect(fetchMock.mock.calls[0]?.[0]).toBe("/api/v1/client-errors");
  expect(sentBody().frames).toHaveLength(5);
  expect(sentBody().frames?.[0]).toEqual({ file: "/chunk.js", line: 0 });
});

it("無法讀取錯誤或缺少後端位址時仍安全結束", async () => {
  const error = new Error("失敗");
  Object.defineProperty(error, "message", {
    get() {
      throw new Error("無法讀取");
    },
  });
  await expect(report(error, "window")).resolves.toBeUndefined();
  vi.stubEnv("NEXT_PUBLIC_API_BASE_URL", undefined);

  await expect(
    report(new Error("其他錯誤"), "window"),
  ).resolves.toBeUndefined();

  expect(fetchMock).not.toHaveBeenCalled();
});
