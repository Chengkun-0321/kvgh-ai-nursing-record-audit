import { apiRequest } from "@/lib/api/client";
import type { components, operations } from "@/types/api";

type ClientError = components["schemas"]["ClientErrorCreate"];
type ClientErrorBody =
  operations["report_client_error_api_v1_client_errors_post"]["requestBody"]["content"]["application/json"];

const DEDUPLICATION_MS = 10_000;
const MAX_FRAMES = 5;
const recentErrors = new Map<string, number>();
const MESSAGE_URL = /(?:[a-z][a-z\d+.-]*:\/\/|\/\/|\/)[^\s<>"'()]+/gi;
const STACK_FRAME =
  /(?:\(|@|\s|^)((?:[a-z][a-z\d+.-]*:\/\/|\/)[^\s]*?):(\d+)(?::\d+)?\)?$/i;

function stripUrlSuffix(value: string): string {
  return value.split(/[?#]/, 1)[0] ?? "";
}

function cleanMessage(value: string): string {
  return value.replace(MESSAGE_URL, stripUrlSuffix);
}

function extractFrames(stack: string | undefined): ClientError["frames"] {
  const frames: NonNullable<ClientError["frames"]> = [];
  for (const line of (stack ?? "").split("\n")) {
    const match = STACK_FRAME.exec(line);
    if (match?.[1])
      frames.push({ file: stripUrlSuffix(match[1]), line: Number(match[2]) });
    if (frames.length === MAX_FRAMES) break;
  }
  return frames;
}

function shouldReport(payload: ClientErrorBody): boolean {
  const now = Date.now();
  for (const [key, timestamp] of recentErrors) {
    if (now - timestamp >= DEDUPLICATION_MS) recentErrors.delete(key);
  }
  const key = JSON.stringify([payload.name, payload.message, payload.route]);
  if (recentErrors.has(key)) return false;
  recentErrors.set(key, now);
  return true;
}

function buildReport(
  error: unknown,
  source: ClientError["source"],
  frames?: ClientError["frames"],
): ClientErrorBody {
  const exception =
    error instanceof Error
      ? error
      : new Error(typeof error === "string" ? error : "未提供錯誤訊息");
  const digest =
    "digest" in exception && typeof exception.digest === "string"
      ? exception.digest
      : undefined;
  return {
    name: cleanMessage(exception.name),
    message: cleanMessage(exception.message),
    route: stripUrlSuffix(window.location.pathname),
    digest,
    frames: (frames ?? extractFrames(exception.stack) ?? [])
      .slice(0, MAX_FRAMES)
      .map((frame) => ({ ...frame, file: stripUrlSuffix(frame.file) })),
    source,
  };
}

/** 回報瀏覽器錯誤；失敗即放棄，避免診斷機制引發遞迴錯誤。 */
export async function reportClientError(
  error: unknown,
  source: ClientError["source"],
  frames?: ClientError["frames"],
): Promise<void> {
  try {
    const payload = buildReport(error, source, frames);
    if (!shouldReport(payload)) return;
    await apiRequest("/api/v1/client-errors", {
      method: "POST",
      keepalive: true,
      redirectOnUnauthorized: false,
      body: JSON.stringify(payload),
    });
  } catch {
    // 回報失敗不能再回報，否則離線時會產生無限遞迴。
  }
}
