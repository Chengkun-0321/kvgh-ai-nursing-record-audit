"""`audit_schedules`（單列設定）與 `audit_batch_runs`（批次紀錄）的查詢與寫入（不 commit）。"""

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Final, cast

from sqlalchemy import CursorResult, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import AuditBatchRunStatus
from app.models.audit_schedule import AuditBatchRun, AuditSchedule

# 設定只有一列：主鍵固定，兩個請求同時建立時由主鍵唯一約束擋下後到者
SCHEDULE_ID: Final = uuid.UUID("00000000-0000-0000-0000-000000000001")


async def get_schedule(session: AsyncSession) -> AuditSchedule | None:
    """取得排程設定；從未儲存過時為 `None`。"""
    return await session.get(AuditSchedule, SCHEDULE_ID)


async def add_schedule(session: AsyncSession, schedule: AuditSchedule) -> AuditSchedule:
    """新增排程設定（主鍵固定為 `SCHEDULE_ID`）並 flush。"""
    schedule.id = SCHEDULE_ID
    session.add(schedule)
    await session.flush()
    return schedule


async def add_batch_run(session: AsyncSession, run: AuditBatchRun) -> AuditBatchRun:
    """新增一筆批次紀錄並 flush 取得預設值。"""
    session.add(run)
    await session.flush()
    return run


async def get_batch_run(session: AsyncSession, run_id: uuid.UUID) -> AuditBatchRun | None:
    """依 ID 取得批次紀錄。"""
    return await session.get(AuditBatchRun, run_id)


async def list_batch_runs_on(
    session: AsyncSession, business_dates: Sequence[date]
) -> list[AuditBatchRun]:
    """多個稽核日的所有批次紀錄（依開始時間由舊到新）。"""
    if not business_dates:
        return []
    stmt = (
        select(AuditBatchRun)
        .where(AuditBatchRun.business_date.in_(business_dates))
        .order_by(AuditBatchRun.started_at, AuditBatchRun.id)
    )
    return list(await session.scalars(stmt))


async def list_recent_batch_runs(session: AsyncSession, limit: int) -> list[AuditBatchRun]:
    """最近開始的批次紀錄（新到舊）。"""
    stmt = (
        select(AuditBatchRun)
        .order_by(AuditBatchRun.started_at.desc(), AuditBatchRun.id.desc())
        .limit(limit)
    )
    return list(await session.scalars(stmt))


async def mark_running_as_interrupted(
    session: AsyncSession, finished_at: datetime, reason: str
) -> int:
    """把所有「執行中」的批次改為「中斷」，回傳更新的筆數。"""
    stmt = (
        update(AuditBatchRun)
        .where(AuditBatchRun.status == AuditBatchRunStatus.RUNNING)
        .values(status=AuditBatchRunStatus.INTERRUPTED, finished_at=finished_at, reason=reason)
    )
    # DML 的結果實際為 CursorResult（才有 rowcount），但 execute 的型別只標 Result
    result = cast(CursorResult[Any], await session.execute(stmt))
    return result.rowcount
