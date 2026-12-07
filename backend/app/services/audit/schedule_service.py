"""排程設定的讀寫、下次執行時間、批次紀錄列表（交易邊界在此）。

設定從未儲存過時視為預設值（關閉、02:00），讀取不寫入；第一次儲存時才建立那一列。
"""

import logging
from datetime import UTC, datetime, time, timedelta
from typing import Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.enums import SettingChangeAction
from app.core.exceptions import ConflictError
from app.crud import audit_schedule as audit_schedule_crud
from app.crud import llm_config as llm_config_crud
from app.crud import setting_change_log as setting_change_log_crud
from app.models.audit_schedule import AuditSchedule
from app.models.setting_change_log import SettingChangeLog
from app.schemas.audit_schedule import AuditBatchRunRead, AuditScheduleRead, AuditScheduleUpdate
from app.services.audit.batch import to_batch_run_read
from app.services.audit.schedule_policy import SchedulePolicy, next_run_at

logger = logging.getLogger(__name__)

DEFAULT_ENABLED: Final = False
DEFAULT_RUN_TIME: Final = time(2, 0)
_RUN_TIME_FORMAT: Final = "%H:%M"
_TARGET_TYPE: Final = "audit_schedule"
_CONCURRENT_UPDATE_MESSAGE: Final = "排程設定剛被其他操作更新，請重新整理頁面後再試"


async def load_policy(session: AsyncSession) -> SchedulePolicy:
    """排程判斷用的設定：資料庫的開關與執行時間，加上 Settings 的範圍、次數與重試間隔。"""
    schedule = await audit_schedule_crud.get_schedule(session)
    settings = get_settings()
    return SchedulePolicy(
        enabled=schedule.enabled if schedule else DEFAULT_ENABLED,
        run_time=schedule.run_time if schedule else DEFAULT_RUN_TIME,
        lookback_days=settings.AUDIT_SCHEDULE_LOOKBACK_DAYS,
        max_attempts=settings.AUDIT_SCHEDULE_MAX_ATTEMPTS,
        retry_interval=timedelta(minutes=settings.AUDIT_SCHEDULE_RETRY_MINUTES),
    )


async def get_schedule(session: AsyncSession, now: datetime | None = None) -> AuditScheduleRead:
    """目前的排程設定、下次執行時間與排程將使用的模型。"""
    policy = await load_policy(session)
    active = await llm_config_crud.get_active(session)
    upcoming = next_run_at(now or datetime.now(UTC), policy)
    return AuditScheduleRead(
        enabled=policy.enabled,
        run_time=policy.run_time.strftime(_RUN_TIME_FORMAT),
        next_run_at=upcoming.astimezone(UTC) if upcoming else None,
        llm_config_name=active.name if active else None,
        llm_model=active.model if active else None,
        behavior_note=behavior_note(policy),
    )


def behavior_note(policy: SchedulePolicy) -> str:
    """設定頁顯示的運作說明；數字來自目前設定，前端不自行組字。"""
    retry_minutes = int(policy.retry_interval.total_seconds() // 60)
    return (
        f"開啟後，每天到了執行時間會稽核前一天；最近 {policy.lookback_days} 天內有院方資料、"
        f"但還沒稽核完的日子會自動補上。失敗時每 {retry_minutes} 分鐘重試，"
        f"同一天最多 {policy.max_attempts} 次。"
    )


async def update_schedule(
    session: AsyncSession, payload: AuditScheduleUpdate, now: datetime | None = None
) -> AuditScheduleRead:
    """更新排程設定；有變更時寫入設定變更紀錄。

    改時間不會重跑已完成的稽核日，只影響之後的執行時間。

    Raises:
        ConflictError: 第一次儲存時與另一個請求同時建立設定。
    """
    run_time = time.fromisoformat(payload.run_time)
    schedule = await audit_schedule_crud.get_schedule(session)
    try:
        if schedule is None:
            await _create(session, payload.enabled, run_time)
        else:
            await _update(session, schedule, payload.enabled, run_time)
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError(_CONCURRENT_UPDATE_MESSAGE) from exc
    return await get_schedule(session, now)


async def list_batch_runs(session: AsyncSession, limit: int) -> list[AuditBatchRunRead]:
    """最近的批次紀錄（新到舊）。"""
    runs = await audit_schedule_crud.list_recent_batch_runs(session, limit)
    return [to_batch_run_read(run) for run in runs]


async def _create(session: AsyncSession, enabled: bool, run_time: time) -> None:
    schedule = await audit_schedule_crud.add_schedule(
        session, AuditSchedule(enabled=enabled, run_time=run_time)
    )
    await _log_change(session, schedule, SettingChangeAction.CREATE, ["enabled", "run_time"])


async def _update(
    session: AsyncSession, schedule: AuditSchedule, enabled: bool, run_time: time
) -> None:
    changed_fields = [
        name
        for name, is_changed in (
            ("enabled", schedule.enabled != enabled),
            ("run_time", schedule.run_time != run_time),
        )
        if is_changed
    ]
    if not changed_fields:
        return
    schedule.enabled = enabled
    schedule.run_time = run_time
    await _log_change(session, schedule, SettingChangeAction.UPDATE, changed_fields)


async def _log_change(
    session: AsyncSession,
    schedule: AuditSchedule,
    action: SettingChangeAction,
    changed_fields: list[str],
) -> None:
    await setting_change_log_crud.add(
        session,
        SettingChangeLog(
            target_type=_TARGET_TYPE,
            target_id=schedule.id,
            action=action,
            changed_fields=changed_fields,
        ),
    )
    logger.info("已更新排程設定：action=%s fields=%s", action.value, changed_fields)
