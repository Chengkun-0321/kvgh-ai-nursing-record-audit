"""每日自動稽核排程 API：設定的讀寫與最近的批次紀錄。"""

from typing import Annotated, Final

from fastapi import APIRouter, Query

from app.api.deps import DbSession
from app.schemas.audit_schedule import AuditBatchRunRead, AuditScheduleRead, AuditScheduleUpdate
from app.services.audit import schedule_service

router = APIRouter(prefix="/audit-schedule", tags=["批次排程"])

_DEFAULT_RUN_LIMIT: Final = 10
_MAX_RUN_LIMIT: Final = 100


@router.get(
    "",
    response_model=AuditScheduleRead,
    summary="取得每日自動稽核的設定、下次執行時間與將使用的模型",
)
async def get_audit_schedule(db: DbSession) -> AuditScheduleRead:
    return await schedule_service.get_schedule(db)


@router.put("", response_model=AuditScheduleRead, summary="更新每日自動稽核的開關與執行時間")
async def update_audit_schedule(payload: AuditScheduleUpdate, db: DbSession) -> AuditScheduleRead:
    return await schedule_service.update_schedule(db, payload)


@router.get(
    "/runs", response_model=list[AuditBatchRunRead], summary="列出最近的批次稽核紀錄（新到舊）"
)
async def list_audit_batch_runs(
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=_MAX_RUN_LIMIT)] = _DEFAULT_RUN_LIMIT,
) -> list[AuditBatchRunRead]:
    return await schedule_service.list_batch_runs(db, limit)
