"""離線結構化紀錄（ADR 0018）：呼叫端安全快照、獨立佇列、依日期寫檔與歷史檔維護。

- `events`：事件白名單與安全快照
- `runtime`：佇列、消費者執行緒、寫入失敗處理、關閉順序
- `writer`：依台北日期分資料夾寫檔
- `maintenance`：封存、刪除、容量與磁碟檢查
"""

import logging

from app.core.config import Settings, get_settings
from app.core.logging.events import (
    EVENT_FIELDS,
    SAFE_SETTINGS,
    TAIPEI,
    Snapshot,
    encode_event,
    snapshot_record,
    taipei_now,
)
from app.core.logging.maintenance import GB, LogMaintenance
from app.core.logging.runtime import LogOptions, LogRuntime
from app.core.logging.writer import DailyWriter

__all__ = [
    "EVENT_FIELDS",
    "GB",
    "SAFE_SETTINGS",
    "TAIPEI",
    "DailyWriter",
    "LogMaintenance",
    "LogOptions",
    "LogRuntime",
    "Snapshot",
    "configure_logging",
    "encode_event",
    "log_event",
    "shutdown_logging",
    "snapshot_record",
    "taipei_now",
    "take_over_loggers",
]

_runtimes: dict[str, LogRuntime] = {}


def configure_logging(settings: Settings | None = None) -> LogRuntime:
    """建立一次核心；匯入 app 時不啟動執行緒，lifespan／preflight 才呼叫。"""
    runtime = _runtimes.get("active")
    if runtime is None or not runtime.accepting:
        runtime = LogRuntime(settings or get_settings())
        runtime.start()
        _runtimes["active"] = runtime
    take_over_loggers(runtime)
    return runtime


def take_over_loggers(runtime: LogRuntime) -> None:
    """清除已存在 logger 的自帶 handler，所有輸出統一經安全核心。"""
    root = logging.getLogger()
    # pytest 的擷取 handler 需保留，否則既有 caplog 測試將失效。
    retained = [
        handler for handler in root.handlers if type(handler).__module__ == "_pytest.logging"
    ]
    root.handlers = [*retained, runtime.handler]
    root.setLevel(logging.INFO)
    for item in list(logging.root.manager.loggerDict.values()):
        if isinstance(item, logging.Logger):
            item.handlers.clear()
            # LiteLLM 的 logger filter 會先格式化參數；移除才能保留原始範本。
            item.filters.clear()
            item.propagate = True
            item.disabled = False
    for name in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
        logging.getLogger(name).setLevel(logging.WARNING)
    # 請求改由本專案的 http.request 記錄；uvicorn 的 access log 記完整網址（含 query），一律關閉
    logging.getLogger("uvicorn.access").disabled = True


def shutdown_logging(*, emit_stop: bool = True) -> None:
    """正常停止時排空佇列並移除核心 handler。"""
    runtime = _runtimes.get("active")
    if runtime is not None and runtime.accepting:
        runtime.stop(emit_stop=emit_stop)
        logging.getLogger().removeHandler(runtime.handler)


def log_event(
    event: str,
    *,
    level: int = logging.INFO,
    exc_info: BaseException | None = None,
    **fields: object,
) -> None:  # 共用介面約定固定採關鍵字欄位
    """以共用介面發出具白名單欄位的事件。"""
    logging.getLogger("app.core.logging").log(
        level, event, extra={"event": event, "fields": fields}, exc_info=exc_info
    )
