"""批次稽核一天：所有病房、所有病患，只跑該日還沒確定結果的規則（排程使用）。

篩選＝一鍵稽核的納入範圍（`include_in_run_all`），再略過最新結果已確定的項目（見
`service.is_settled_run`），因此中斷後、資料補傳後、失敗重試時都只補缺的部分。
每項規則各自一個 DB session，經既有的 `AuditService.run_rule` 寫入結果；模型呼叫仍經
gateway 的全域併發閘門。排隊方式見 `batch_queue.py`。
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from functools import partial
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.enums import AuditBatchRunStatus
from app.core.exceptions import AuditAlreadyRunningError
from app.core.log_context import batch_id_var
from app.crud import audit_schedule as audit_schedule_crud
from app.crud import llm_config as llm_config_crud
from app.models.audit_schedule import AuditBatchRun
from app.schemas.audit_schedule import AuditBatchRunRead
from app.services.audit.batch_queue import (
    PutTicket,
    QueueTally,
    TicketOutcome,
    TicketQueue,
    run_ticket_queue,
)
from app.services.audit.clock import NowProvider, taipei_date_of, utc_now
from app.services.audit.labels import AUDIT_BATCH_RUN_STATUS_LABELS
from app.services.audit.service import AuditService, is_settled_run
from app.services.hospital_data.source import HospitalDataSource

logger = logging.getLogger(__name__)

NO_ACTIVE_MODEL_REASON: Final = "尚未設定使用中的模型，批次稽核無法執行"
UNEXPECTED_ERROR_REASON: Final = "批次稽核發生未預期錯誤"
INTERRUPTED_REASON: Final = "後端停止，批次稽核中斷；下次檢查時會接著執行"

type SessionFactory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class AuditTicket:
    """一張號碼牌：只有病患代號與規則代碼，不帶病歷內容。"""

    patient_key: str
    rule_code: str


@dataclass(frozen=True)
class BatchSummary:
    """一次批次的結果統計。"""

    status: AuditBatchRunStatus
    patient_count: int = 0
    executed_count: int = 0
    failed_count: int = 0
    reason: str | None = None


class AuditBatchRunner:
    """批次稽核一天；`now` 注入目前時間（測試用固定時間），稽核用的「今天」由它推得。"""

    def __init__(
        self,
        source: HospitalDataSource,
        session_factory: SessionFactory,
        now: NowProvider = utc_now,
    ) -> None:
        self._source = source
        self._session_factory = session_factory
        self._now = now
        self._service = AuditService(source, today=lambda: taipei_date_of(now()))

    async def run_day(self, business_date: date, attempt: int) -> AuditBatchRunRead:
        """執行一個稽核日的批次並寫入批次紀錄（開始時「執行中」，結束時寫入統計與狀態）。

        Args:
            business_date: 稽核日（必須已結束）。
            attempt: 該稽核日的第幾次（由排程決定）。

        Returns:
            結束後的批次紀錄。
        """
        started = await self._start(business_date, attempt)
        token = batch_id_var.set(str(started.id))
        try:
            _log_batch("batch.start", started)
            return await self._run_started(started)
        finally:
            batch_id_var.reset(token)

    async def _run_started(self, started: AuditBatchRun) -> AuditBatchRunRead:
        try:
            summary = await self._audit_day(started.business_date)
        except asyncio.CancelledError:
            result = await self._finish(started, BatchSummary(AuditBatchRunStatus.INTERRUPTED))
            _log_batch("batch.interrupted", result)
            raise
        except Exception as error:
            logger.error(
                "error", extra={"event": "error", "fields": {"where": "batch.run"}}, exc_info=error
            )
            summary = BatchSummary(AuditBatchRunStatus.FAILED, reason=UNEXPECTED_ERROR_REASON)
        result = await self._finish(started, summary)
        _log_batch("batch.finish", result)
        return result

    async def _audit_day(self, business_date: date) -> BatchSummary:
        if not await self._has_active_model():
            return BatchSummary(AuditBatchRunStatus.FAILED, reason=NO_ACTIVE_MODEL_REASON)
        tally = QueueTally()
        patient_keys = await asyncio.to_thread(_list_patient_keys, self._source, business_date)
        job = TicketQueue[AuditTicket](
            produce=partial(self._produce, business_date, patient_keys, tally),
            handle=partial(self._handle, business_date),
            worker_count=get_settings().LLM_MAX_CONCURRENCY,
        )
        await run_ticket_queue(job, tally)
        return summarize(tally, len(patient_keys))

    async def _has_active_model(self) -> bool:
        async with self._session_factory() as session:
            return await llm_config_crud.get_active(session) is not None

    async def _produce(
        self,
        business_date: date,
        patient_keys: list[str],
        tally: QueueTally,
        put: PutTicket[AuditTicket],
    ) -> None:
        for patient_key in patient_keys:
            try:
                tickets = await self._pending_tickets(business_date, patient_key)
            except Exception as error:
                logger.warning(
                    "error",
                    extra={
                        "event": "error",
                        "fields": {"where": "batch.produce", "patient_key": patient_key},
                    },
                    exc_info=error,
                )
                tally.record(TicketOutcome.FAILED)
                continue
            for ticket in tickets:
                await put(ticket)

    async def _pending_tickets(self, business_date: date, patient_key: str) -> list[AuditTicket]:
        """該病患該日還沒確定結果、且一鍵稽核會納入的規則。"""
        async with self._session_factory() as session:
            overview = await self._service.get_day_overview(session, patient_key, business_date)
        return [
            AuditTicket(patient_key, rule.rule_code)
            for rule in overview.rules
            if rule.include_in_run_all
            and not (rule.latest_run is not None and is_settled_run(rule.latest_run))
        ]

    async def _handle(self, business_date: date, ticket: AuditTicket) -> TicketOutcome:
        async with self._session_factory() as session:
            try:
                run = await self._service.run_rule(
                    session, ticket.patient_key, business_date, ticket.rule_code
                )
            except AuditAlreadyRunningError as error:
                logger.warning(
                    "error",
                    extra={"event": "error", "fields": _ticket_fields(ticket)},
                    exc_info=error,
                )
                # 有人正在手動稽核同一項，交給那次執行
                return TicketOutcome.SKIPPED
            except Exception as error:
                logger.warning(
                    "error",
                    extra={"event": "error", "fields": _ticket_fields(ticket)},
                    exc_info=error,
                )
                return TicketOutcome.FAILED
        if is_settled_run(run):
            return TicketOutcome.SUCCEEDED
        return TicketOutcome.FAILED

    async def _start(self, business_date: date, attempt: int) -> AuditBatchRun:
        run = AuditBatchRun(
            business_date=business_date,
            attempt=attempt,
            status=AuditBatchRunStatus.RUNNING,
            started_at=self._now(),
            patient_count=0,
            executed_count=0,
            failed_count=0,
        )
        async with self._session_factory() as session:
            await audit_schedule_crud.add_batch_run(session, run)
            await session.commit()
        return run

    async def _finish(self, started: AuditBatchRun, summary: BatchSummary) -> AuditBatchRunRead:
        async with self._session_factory() as session:
            run = await audit_schedule_crud.get_batch_run(session, started.id)
            if run is None:  # 紀錄在執行中被刪除；不重建，只回報當下的統計
                run = started
            run.status = summary.status
            run.finished_at = self._now()
            run.patient_count = summary.patient_count
            run.executed_count = summary.executed_count
            run.failed_count = summary.failed_count
            run.reason = summary.reason or (
                INTERRUPTED_REASON if summary.status == AuditBatchRunStatus.INTERRUPTED else None
            )
            await session.commit()
        return to_batch_run_read(run)


def summarize(tally: QueueTally, patient_count: int) -> BatchSummary:
    """由累計結果決定批次狀態。

    沒有失敗也沒有略過為完成；有失敗且沒有成功為失敗；其餘為部分失敗。
    因有人正在手動稽核而略過的項目不算完成：手動那次可能失敗，批次記為部分失敗，
    讓排程稍後重試時再核對一次（已確定的結果屆時會被略過，不會重複呼叫模型）。
    """
    executed = tally.succeeded + tally.failed
    if tally.failed == 0 and tally.skipped == 0:
        status = AuditBatchRunStatus.COMPLETED
    elif tally.failed > 0 and tally.succeeded == 0 and tally.skipped == 0:
        status = AuditBatchRunStatus.FAILED
    else:
        status = AuditBatchRunStatus.PARTIALLY_FAILED
    return BatchSummary(
        status=status,
        patient_count=patient_count,
        executed_count=executed,
        failed_count=tally.failed,
        reason=_summary_reason(tally),
    )


def _summary_reason(tally: QueueTally) -> str | None:
    parts = []
    if tally.failed:
        parts.append(f"{tally.failed} 項執行失敗")
    if tally.skipped:
        parts.append(f"{tally.skipped} 項正在手動稽核，稍後再核對")
    return "；".join(parts) or None


async def interrupt_running_batches(
    session_factory: SessionFactory, now: NowProvider = utc_now
) -> int:
    """把殘留的「執行中」批次改為「中斷」（後端啟動時呼叫），回傳筆數。

    同一時間只有這個行程在跑批次；啟動時仍為執行中，代表上一個行程在途中停止。
    """
    async with session_factory() as session:
        count = await audit_schedule_crud.mark_running_as_interrupted(
            session, now(), INTERRUPTED_REASON
        )
        await session.commit()
    if count:
        logger.info(
            "batch.interrupted",
            extra={
                "event": "batch.interrupted",
                "fields": {
                    "count": count,
                    "status": AuditBatchRunStatus.INTERRUPTED.value,
                    "reason": INTERRUPTED_REASON,
                },
            },
        )
    return count


def to_batch_run_read(run: AuditBatchRun) -> AuditBatchRunRead:
    """批次紀錄 → 回應結構（狀態文字在此對照）。"""
    return AuditBatchRunRead(
        id=run.id,
        business_date=run.business_date,
        attempt=run.attempt,
        status=run.status,
        status_label=AUDIT_BATCH_RUN_STATUS_LABELS[run.status],
        started_at=run.started_at,
        finished_at=run.finished_at,
        patient_count=run.patient_count,
        executed_count=run.executed_count,
        failed_count=run.failed_count,
        reason=run.reason,
    )


def _list_patient_keys(source: HospitalDataSource, business_date: date) -> list[str]:
    """該日所有病房病人清單中的病患代號（依病房、清單順序，去重）；同步 I/O，供 thread 執行。"""
    keys = (
        entry.patient_key
        for ward_code in source.list_ward_codes(business_date)
        for entry in source.read_patient_list(business_date, ward_code).patients
    )
    return list(dict.fromkeys(keys))


def _log_batch(event: str, run: AuditBatchRun | AuditBatchRunRead) -> None:
    summary = run if isinstance(run, AuditBatchRunRead) else to_batch_run_read(run)
    fields = summary.model_dump(
        mode="json", exclude={"id", "status_label", "started_at", "finished_at"}
    )
    logger.info(event, extra={"event": event, "fields": fields})


def _ticket_fields(ticket: AuditTicket) -> dict[str, object]:
    """批次單項錯誤的定位欄位：哪位病患、哪條規則（`patient_key` 為匿名鍵，可記錄）。"""
    return {"where": "batch.handle", "patient_key": ticket.patient_key, "rule": ticket.rule_code}
