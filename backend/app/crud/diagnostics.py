"""診斷用的唯讀統計；只選取允許輸出的欄位，不載入模型憑證。"""

from datetime import date, timedelta
from typing import Final

from sqlalchemy import String, column, func, select, table
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.audit import AuditRun
from app.models.audit_schedule import AuditBatchRun
from app.models.llm_config import LlmConfig

SUMMARY_DAYS: Final = 30
RECENT_BATCH_LIMIT: Final = 20


async def read_summary(connection: AsyncConnection, today: date) -> dict[str, object]:
    """取得 migration、近三十個業務日的稽核統計、最近批次及公開模型設定。"""
    revision = column("version_num", String)
    revisions = await connection.scalars(select(revision).select_from(table("alembic_version")))
    counts = await connection.execute(
        select(AuditRun.business_date, AuditRun.status, func.count().label("count"))
        .where(AuditRun.business_date.between(today - timedelta(days=SUMMARY_DAYS - 1), today))
        .group_by(AuditRun.business_date, AuditRun.status)
        .order_by(AuditRun.business_date, AuditRun.status)
    )
    batches = await connection.execute(
        select(
            AuditBatchRun.id,
            AuditBatchRun.business_date,
            AuditBatchRun.attempt,
            AuditBatchRun.status,
            AuditBatchRun.started_at,
            AuditBatchRun.finished_at,
            AuditBatchRun.patient_count,
            AuditBatchRun.executed_count,
            AuditBatchRun.failed_count,
            AuditBatchRun.reason,
        )
        .order_by(AuditBatchRun.started_at.desc(), AuditBatchRun.id.desc())
        .limit(RECENT_BATCH_LIMIT)
    )
    configs = await connection.execute(
        select(LlmConfig.name, LlmConfig.provider, LlmConfig.model, LlmConfig.is_active).order_by(
            LlmConfig.name
        )
    )
    return {
        "migration_revisions": list(revisions),
        "audit_counts": [dict(row) for row in counts.mappings()],
        "recent_batches": [dict(row) for row in batches.mappings()],
        "llm_configs": [dict(row) for row in configs.mappings()],
    }
