import { reportClientError } from "@/lib/api/clientErrors";

// 必須同步註冊，才能接到 hydration 與元件掛載前的錯誤。
window.addEventListener("error", (event) => {
  const frames = event.filename
    ? [{ file: event.filename, line: event.lineno }]
    : undefined;
  void reportClientError(
    event.error ?? new Error(event.message),
    "window",
    frames,
  );
});

window.addEventListener("unhandledrejection", (event) => {
  void reportClientError(event.reason, "window");
});
