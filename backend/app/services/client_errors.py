"""不可信瀏覽器錯誤的大小限制、固定時間窗額度與安全事件。"""

import logging
import re
from collections import Counter
from collections.abc import AsyncIterable
from threading import Lock
from time import monotonic
from typing import Literal

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.schemas.client_error import ClientErrorCreate

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 4096
MESSAGE_MAX_BYTES = 1024
STRING_MAX_BYTES = 256
WINDOW_SECONDS = 60
DropReason = Literal["rate_limited", "too_large"]
_SECRET_VALUE = re.compile(
    r"(\b(?:token|key|password|secret)\s*=\s*)(?:\"[^\"]*\"|'[^']*'|[^\s&#,;\"'<>]+)",
    re.IGNORECASE,
)
_BEARER = re.compile(r"\b(Bearer\s+)[^\s,;\"'<>]+", re.IGNORECASE)
_URL_CREDENTIALS = re.compile(r"(//)[^\s/@]+:[^\s/@]*@")
_EMBEDDED_URL_SUFFIX = re.compile(
    r"((?:[a-z][a-z\d+.-]*:)?//[^\s?#]+|/[^\s?#/][^\s?#]*)[?#][^\s]*", re.IGNORECASE
)


class ClientErrorRejectedError(AppError):
    """超出大小或額度時，由 HTTP 層跳過逐筆 access log。"""

    def __init__(self, reason: DropReason) -> None:
        self.status_code = 413 if reason == "too_large" else 429
        super().__init__("錯誤回報本文過大" if reason == "too_large" else "錯誤回報過於頻繁")


class ClientErrorLimiter:
    """單一 worker 共用的固定分鐘窗；拒絕事件只按原因彙總。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._window: int | None = None
        self._accepted = 0
        self._dropped: Counter[DropReason] = Counter()

    def reserve(self) -> None:
        """解析前預占額度，避免無效請求繞過限流。"""
        with self._lock:
            self._advance_window()
            if self._accepted >= get_settings().CLIENT_ERROR_MAX_PER_MINUTE:
                self._dropped["rate_limited"] += 1
                raise ClientErrorRejectedError("rate_limited")
            self._accepted += 1

    def drop(self, reason: DropReason) -> None:
        """累計大小拒絕；不記錄請求內容。"""
        with self._lock:
            self._advance_window()
            self._dropped[reason] += 1

    def _advance_window(self) -> None:
        window = int(monotonic() // WINDOW_SECONDS)
        if self._window == window:
            return
        for reason, count in self._dropped.items():
            logger.warning(
                "frontend.error_dropped",
                extra={
                    "event": "frontend.error_dropped",
                    "fields": {"count": count, "reason": reason},
                },
            )
        self._window = window
        self._accepted = 0
        self._dropped.clear()


_limiter = ClientErrorLimiter()


async def read_report_body(chunks: AsyncIterable[bytes]) -> bytes:
    """逐塊限制位元組，超額立即停止讀取；不信任 Content-Length。"""
    body = bytearray()
    async for chunk in chunks:
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            _limiter.drop("too_large")
            raise ClientErrorRejectedError("too_large")
        body.extend(chunk)
    _limiter.reserve()
    return bytes(body)


def _truncate_utf8(value: str, max_bytes: int) -> str:
    return value.encode("utf-8", errors="replace")[:max_bytes].decode("utf-8", errors="ignore")


def _strip_url_suffix(value: str) -> str:
    return value.split("?", 1)[0].split("#", 1)[0]


def _strip_embedded_url_suffix(value: str) -> str:
    """訊息內嵌的網址去掉 query 與 hash；不信任前端已處理過。"""
    return _EMBEDDED_URL_SUFFIX.sub(r"\1", value)


def _redact(value: str) -> str:
    value = _SECRET_VALUE.sub(r"\1[已遮蔽]", value)
    value = _BEARER.sub(r"\1[已遮蔽]", value)
    return _URL_CREDENTIALS.sub(r"\1[已遮蔽]@", value)


def record_client_error(payload: ClientErrorCreate) -> None:
    """先遮蔽再截斷，避免邊界截掉機密標籤而漏出其值。"""
    fields = {
        "name": _truncate_utf8(_redact(payload.name), STRING_MAX_BYTES),
        "message": _truncate_utf8(
            _redact(_strip_embedded_url_suffix(payload.message)), MESSAGE_MAX_BYTES
        ),
        "route": _truncate_utf8(_redact(_strip_url_suffix(payload.route)), STRING_MAX_BYTES),
        "digest": (
            _truncate_utf8(_redact(payload.digest), STRING_MAX_BYTES)
            if payload.digest is not None
            else None
        ),
        "frames": [
            {
                "file": _truncate_utf8(_redact(_strip_url_suffix(frame.file)), STRING_MAX_BYTES),
                "line": frame.line,
            }
            for frame in payload.frames
        ],
        "source": payload.source,
    }
    logger.error("frontend.error", extra={"event": "frontend.error", "fields": fields})
