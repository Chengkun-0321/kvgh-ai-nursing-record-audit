"""每日自動稽核排程的輸入與輸出結構。

執行時間以台北時間「HH:MM」字串往返，與網頁的時間欄位格式相同；顯示文字由後端提供（ADR 0009）。
"""

from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from app.core.enums import AuditBatchRunStatus

# 24 小時制「HH:MM」
RUN_TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"
RunTimeText = Annotated[str, StringConstraints(pattern=RUN_TIME_PATTERN)]


class AuditScheduleRead(BaseModel):
    """排程設定與目前狀態。"""

    enabled: bool
    # 台北時間「HH:MM」
    run_time: RunTimeText
    # 下次到達執行時間的時刻（UTC）；排程關閉時為 null
    next_run_at: datetime | None
    # 排程將使用的模型（「設定 → LLM 模型」中使用中的那組）；沒有使用中的模型時皆為 null
    llm_config_name: str | None
    llm_model: str | None
    # 排程運作方式的說明文字（含往回核對天數、重試次數與間隔，依目前設定產生）
    behavior_note: str


class AuditScheduleUpdate(BaseModel):
    """更新排程設定（兩個欄位都要提供）。"""

    enabled: bool
    run_time: RunTimeText


class AuditBatchRunRead(BaseModel):
    """一次批次稽核的紀錄。"""

    id: UUID
    business_date: date
    attempt: int
    status: AuditBatchRunStatus
    status_label: str
    started_at: datetime
    finished_at: datetime | None
    patient_count: int
    # 執行的項目數（成功＋失敗）與其中失敗的項目數
    executed_count: int
    failed_count: int
    reason: str | None
