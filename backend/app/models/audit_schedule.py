"""每日自動稽核排程：設定（`audit_schedules`，單列）與每次批次的紀錄（`audit_batch_runs`）。"""

from datetime import date, datetime, time
from typing import Final

from sqlalchemy import Boolean, Date, Enum, Index, Integer, Text, Time
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import AuditBatchRunStatus
from app.db.base import Base, IdMixin, TimestampMixin, UtcDateTime

_STATUS_MAX_LENGTH: Final = 32


class AuditSchedule(IdMixin, TimestampMixin, Base):
    """排程設定；全系統只有一列（主鍵固定，見 `crud/audit_schedule.py`）。

    `run_time` 為台北時間的時刻（不含日期與時區）。
    """

    __tablename__ = "audit_schedules"

    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    run_time: Mapped[time] = mapped_column(Time)


class AuditBatchRun(IdMixin, Base):
    """一次批次稽核：某稽核日所有病患還沒完成的規則。

    `attempt` 為該稽核日的第幾次；中斷後接著跑、資料補傳後重跑沿用上一次的次數。
    """

    __tablename__ = "audit_batch_runs"
    __table_args__ = (Index("ix_audit_batch_runs_business_date", "business_date"),)

    business_date: Mapped[date] = mapped_column(Date)
    attempt: Mapped[int] = mapped_column(Integer)
    status: Mapped[AuditBatchRunStatus] = mapped_column(
        Enum(
            AuditBatchRunStatus,
            native_enum=False,
            length=_STATUS_MAX_LENGTH,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    patient_count: Mapped[int] = mapped_column(Integer, default=0)
    # 執行的項目數（成功＋失敗，不含因同一項正在稽核中而略過的項目）
    executed_count: Mapped[int] = mapped_column(Integer, default=0)
    # 失敗的項目數（規則執行失敗或輸出未通過驗證，或病患資料無法讀取）
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    # 失敗或中斷的原因（繁中，不含病歷內容）
    reason: Mapped[str | None] = mapped_column(Text)
