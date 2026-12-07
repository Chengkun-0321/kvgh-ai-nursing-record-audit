"""log 追蹤碼：HTTP 請求、夜間批次、單項稽核；logging handler 在事件放進佇列前讀取。"""

from contextvars import ContextVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
batch_id_var: ContextVar[str | None] = ContextVar("batch_id", default=None)
audit_id_var: ContextVar[str | None] = ContextVar("audit_id", default=None)
