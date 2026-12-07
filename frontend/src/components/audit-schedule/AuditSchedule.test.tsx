// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/client";

import { makeRun, makeSchedule } from "./auditScheduleFixtures";
import { BatchRunTable } from "./BatchRunTable";
import { ScheduleForm } from "./ScheduleForm";

const { updateAuditSchedule } = vi.hoisted(() => ({
  updateAuditSchedule: vi.fn(),
}));
vi.mock("@/lib/api/auditSchedule", () => ({ updateAuditSchedule }));

let root: Root;
let container: HTMLDivElement;

beforeEach(() => {
  (
    globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
  ).IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  updateAuditSchedule.mockReset();
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

function render(node: React.ReactNode) {
  act(() => root.render(node));
}

function getTimeInput(): HTMLInputElement {
  const input = container.querySelector<HTMLInputElement>("input[type=time]");
  if (!input) throw new Error("找不到時間欄位");
  return input;
}

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLInputElement.prototype,
    "value",
  )?.set;
  act(() => {
    setter?.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function submit() {
  const form = container.querySelector("form");
  await act(async () => {
    form?.dispatchEvent(
      new Event("submit", { bubbles: true, cancelable: true }),
    );
  });
}

it("顯示設定、說明、台北時間的下次執行與使用的模型", () => {
  render(<ScheduleForm initialSchedule={makeSchedule()} />);
  expect(getTimeInput().value).toBe("02:00");
  expect(container.textContent).toContain("自動補稽核最近 3 天");
  expect(container.textContent).toContain("2026/12/08 02:00");
  expect(container.textContent).toContain("排程將使用：院內模型（gpt-test）");
  expect(
    container.querySelector("[role=switch]")?.getAttribute("aria-checked"),
  ).toBe("true");
});

it("排程關閉時顯示「排程未開啟」", () => {
  render(
    <ScheduleForm
      initialSchedule={makeSchedule({ enabled: false, next_run_at: null })}
    />,
  );
  expect(container.textContent).toContain("排程未開啟");
});

it("沒有使用中的模型時顯示警示與連結", () => {
  render(
    <ScheduleForm
      initialSchedule={makeSchedule({
        llm_config_name: null,
        llm_model: null,
      })}
    />,
  );
  expect(container.textContent).toContain("尚未設定使用中的模型，排程無法執行");
  expect(container.querySelector("a[href='/settings/llm']")).not.toBeNull();
});

it("儲存送出表單值，成功後以回傳設定更新畫面", async () => {
  updateAuditSchedule.mockResolvedValue(
    makeSchedule({ run_time: "03:30", next_run_at: "2026-12-07T19:30:00Z" }),
  );
  render(<ScheduleForm initialSchedule={makeSchedule()} />);
  setInputValue(getTimeInput(), "03:30");
  await submit();
  expect(updateAuditSchedule).toHaveBeenCalledWith({
    enabled: true,
    run_time: "03:30",
  });
  expect(container.textContent).toContain("已儲存排程設定");
  expect(container.textContent).toContain("2026/12/08 03:30");
});

it("儲存失敗時顯示繁中錯誤", async () => {
  updateAuditSchedule.mockRejectedValue(
    new ApiError(422, "執行時間格式不正確"),
  );
  render(<ScheduleForm initialSchedule={makeSchedule()} />);
  await submit();
  expect(container.querySelector("[role=alert]")?.textContent).toBe(
    "執行時間格式不正確",
  );
});

it("批次紀錄沒有資料時顯示「尚無批次紀錄」", () => {
  render(<BatchRunTable runs={[]} />);
  expect(container.textContent).toContain("尚無批次紀錄");
  expect(container.querySelector("table")).toBeNull();
});

it("批次紀錄有資料時逐列顯示欄位", () => {
  render(
    <BatchRunTable
      runs={[
        makeRun(),
        makeRun({ id: "run-2", finished_at: null, reason: null }),
      ]}
    />,
  );
  const rows = container.querySelectorAll("tbody tr");
  expect(rows).toHaveLength(2);
  const first = rows[0]?.textContent ?? "";
  expect(first).toContain("2026/12/06");
  expect(first).toContain("部分失敗");
  expect(first).toContain("2026/12/07 02:00");
  expect(first).toContain("2 項呼叫模型失敗");
});
