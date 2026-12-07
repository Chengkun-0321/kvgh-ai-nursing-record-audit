"""事件白名單與呼叫端安全快照：放進佇列前就決定要輸出哪些欄位（ADR 0018）。"""

import json
import logging
from collections.abc import Mapping
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from app.core.errors import describe_exception_chain
from app.core.log_context import audit_id_var, batch_id_var, request_id_var

TAIPEI = ZoneInfo("Asia/Taipei")
# Any 僅限 logging／JSON 的外部資料邊界，快照會遞迴檢查型別。
Snapshot = Mapping[str, Any]
EVENT_FIELDS = {
    "app.start": "version migration_revision llm_config_name llm_model settings",
    "app.stop": "dropped",
    "app.startup_failed": "step current_revision target_revision",
    "http.request": "method route status duration_ms patient_key client_aborted stream_outcome",
    "llm.attempt": (
        "rule prompt_version system_prompt_version provider model attempt max_attempts outcome "
        "error_type error_status queue_ms duration_ms prompt_tokens completion_tokens "
        "finish_reason format_errors"
    ),
    "llm.stream_error": "config_id error_type error_status received_chars",
    "llm.io": "attempt system_prompt_version system_prompt messages output",
    "llm.system_prompt": "system_prompt_version content",
    "audit.run": "patient_key rule business_date status verdict duration_ms source",
    "batch.start": (
        "business_date attempt status patient_count executed_count failed_count reason count"
    ),
    "batch.finish": (
        "business_date attempt status patient_count executed_count failed_count reason count"
    ),
    "batch.interrupted": (
        "business_date attempt status patient_count executed_count failed_count reason count"
    ),
    "frontend.error": "name message route digest frames source",
    "frontend.error_dropped": "count reason",
    "log.dropped": "dropped llm_paused",
    "log.maintenance": "action date size_bytes total_bytes free_bytes",
    "error": "where patient_key rule",
}
SAFE_SETTINGS = frozenset(
    {
        "APP_VERSION",
        "LOG_DIR",
        "LOG_RETENTION_DAYS",
        "LOG_MAX_TOTAL_GB",
        "LOG_MIN_FREE_GB",
        "LOG_QUEUE_SIZE",
        "LOG_LLM_QUEUE_SIZE",
        "LOG_LLM_CONTENT",
        "LLM_MAX_CONCURRENCY",
        "LLM_MAX_RETRIES",
        "LLM_DEFAULT_TIMEOUT_SECONDS",
        "AUDIT_SCHEDULER_POLL_SECONDS",
        "AUDIT_SCHEDULE_LOOKBACK_DAYS",
        "AUDIT_SCHEDULE_MAX_ATTEMPTS",
        "AUDIT_SCHEDULE_RETRY_MINUTES",
    }
)


def taipei_now() -> datetime:
    """取得附時區的台北時間。"""
    return datetime.now(TAIPEI)


def _freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return _scalar(value)


def _scalar(value: object) -> object:
    if isinstance(value, Enum):
        return _freeze(value.value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (UUID, Path)):
        return str(value)
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise TypeError("不支援的紀錄欄位型別")


def _json_default(value: object) -> object:
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError("不支援的 JSON 型別")


def encode_event(event: Snapshot) -> str:
    """將已檢查的不可變快照序列化為單行 JSON。"""
    return json.dumps(event, ensure_ascii=False, default=_json_default, allow_nan=False) + "\n"


def snapshot_record(record: logging.LogRecord) -> Snapshot:
    """在呼叫端套白名單並擷取 context，消費端不再接觸原始 LogRecord。"""
    event: dict[str, object] = {
        "ts": datetime.fromtimestamp(record.created, TAIPEI).isoformat(timespec="milliseconds"),
        "level": record.levelname,
        "logger": record.name,
    }
    _record_fields(record, event)
    for name, variable in (
        ("request_id", request_id_var),
        ("batch_id", batch_id_var),
        ("audit_id", audit_id_var),
    ):
        if (value := variable.get()) is not None:
            event[name] = value
    if record.exc_info and record.exc_info[1] is not None:
        event["error"] = describe_exception_chain(record.exc_info[1])
    return MappingProxyType({key: _freeze(value) for key, value in event.items()})


def _record_fields(record: logging.LogRecord, event: dict[str, object]) -> None:
    if not record.name.startswith("app."):
        event.update(
            event="third_party", message_template=record.msg if isinstance(record.msg, str) else ""
        )
        return
    name = getattr(record, "event", None)
    if name is None:
        event.update(event="app.log", message=record.getMessage())
        return
    # 未約定的事件不接受任意欄位。
    event["event"] = name if name in EVENT_FIELDS else "app.log"
    fields = getattr(record, "fields", {})
    if not isinstance(fields, Mapping):
        return
    event.update({key: fields[key] for key in EVENT_FIELDS.get(name, "").split() if key in fields})
    settings = event.get("settings")
    if name == "app.start" and isinstance(settings, Mapping):
        event["settings"] = {key: value for key, value in settings.items() if key in SAFE_SETTINGS}
    if name == "llm.io" and "messages" in event:
        event["messages"] = _message_fields(event["messages"])


def _message_fields(messages: object) -> list[dict[str, object]]:
    if not isinstance(messages, (list, tuple)):
        raise TypeError("模型訊息必須為清單")
    return [
        {key: item[key] for key in ("role", "content") if key in item}
        for item in messages
        if isinstance(item, Mapping) and item.get("role") != "system"
    ]
