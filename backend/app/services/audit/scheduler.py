"""每日自動稽核的背景工作：每 `AUDIT_SCHEDULER_POLL_SECONDS` 秒檢查一次，逐日執行該跑的批次。

「哪些日子該跑」見 `schedule_policy.py`（純函式）；這裡只負責讀取現況、依序執行。
同一時間只跑一個批次：檢查與執行在同一個迴圈內依序進行，上一輪跑完才會再檢查。
限制：只適用單一後端行程（多行程時改用 DB 鎖，見計畫「不在本次範圍」）。
"""

import asyncio
import logging
from collections.abc import Sequence
from datetime import date

from app.core.config import get_settings
from app.crud import audit_schedule as audit_schedule_crud
from app.models.audit_schedule import AuditBatchRun
from app.schemas.audit_schedule import AuditBatchRunRead
from app.services.audit import schedule_service
from app.services.audit.batch import AuditBatchRunner, SessionFactory
from app.services.audit.clock import NowProvider, utc_now
from app.services.audit.schedule_policy import (
    BatchRunFacts,
    DayFacts,
    candidate_dates,
    due_days,
)
from app.services.hospital_data.source import HospitalDataSource

logger = logging.getLogger(__name__)


class AuditScheduler:
    """排程背景工作；`now` 注入目前時間（測試用固定時間），稽核用的「今天」也由它推得。"""

    def __init__(
        self,
        source: HospitalDataSource,
        session_factory: SessionFactory,
        now: NowProvider = utc_now,
    ) -> None:
        self._source = source
        self._session_factory = session_factory
        self._now = now
        self._runner = AuditBatchRunner(source, session_factory, now)

    async def run_forever(self) -> None:
        """持續檢查直到被取消；單輪出錯只記 log，下一輪照常檢查。"""
        interval_seconds = get_settings().AUDIT_SCHEDULER_POLL_SECONDS
        while True:
            try:
                await self.tick()
            except Exception as error:
                logger.error(
                    "error",
                    extra={"event": "error", "fields": {"where": "scheduler.tick"}},
                    exc_info=error,
                )
            await asyncio.sleep(interval_seconds)

    async def tick(self) -> list[AuditBatchRunRead]:
        """檢查一次：依序執行所有該跑的稽核日（由舊到新），回傳這一輪的批次紀錄。"""
        now = self._now()
        async with self._session_factory() as session:
            policy = await schedule_service.load_policy(session)
            dates = candidate_dates(now, policy)
            if not dates:
                return []
            runs = await audit_schedule_crud.list_batch_runs_on(session, dates)
        facts = await asyncio.to_thread(_day_facts, self._source, dates, runs)
        return [
            await self._runner.run_day(due.business_date, due.attempt)
            for due in due_days(now, policy, facts)
        ]


def start_audit_scheduler(
    source: HospitalDataSource, session_factory: SessionFactory
) -> "asyncio.Task[None]":
    """在目前的 event loop 啟動背景工作；關閉時由呼叫端取消並等待結束。"""
    scheduler = AuditScheduler(source, session_factory)
    return asyncio.create_task(scheduler.run_forever(), name="audit-scheduler")


def _day_facts(
    source: HospitalDataSource, dates: Sequence[date], runs: Sequence[AuditBatchRun]
) -> list[DayFacts]:
    """各稽核日的資料夾修改時間與批次紀錄；讀檔為同步 I/O，供 thread 執行。"""
    return [
        DayFacts(
            business_date=day,
            folder_modified_at=source.latest_modified_at(day),
            runs=tuple(_run_facts(run) for run in runs if run.business_date == day),
        )
        for day in dates
    ]


def _run_facts(run: AuditBatchRun) -> BatchRunFacts:
    return BatchRunFacts(
        attempt=run.attempt,
        status=run.status,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )
