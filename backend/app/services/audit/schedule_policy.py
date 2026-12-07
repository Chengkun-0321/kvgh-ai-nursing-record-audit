"""排程判斷（純函式，不碰 DB 與檔案）：哪些稽核日該跑、第幾次、下次執行時間。

時間一律以台北時間計算稽核日與執行時刻；輸入的 `now` 必須帶時區。

某一天「該跑」：在核對範圍內（前 N 天到昨天）、資料夾存在，且符合下列任一項（依序判斷）：

| 條件 | 第幾次 |
|---|---|
| 還沒有批次紀錄 | 第 1 次 |
| 最新一次批次被中斷 | 沿用上一次（不算次數） |
| 資料夾在最新一次批次開始後又有新檔案 | 沿用上一次（不算次數） |
| 最新一次有失敗、次數未滿上限，且距結束已滿重試間隔 | 上一次＋1 |

排程關閉，或今天還沒到執行時間時，一律不跑。最新一次仍在「執行中」時不跑。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from typing import Final

from app.core.enums import AuditBatchRunStatus
from app.services.hospital_data.times import TAIPEI

_FIRST_ATTEMPT: Final = 1
_RETRYABLE_STATUSES: Final = frozenset(
    {AuditBatchRunStatus.FAILED, AuditBatchRunStatus.PARTIALLY_FAILED}
)


@dataclass(frozen=True)
class SchedulePolicy:
    """排程設定（開關、執行時間來自資料庫；其餘來自 Settings）。"""

    enabled: bool
    run_time: time
    lookback_days: int
    max_attempts: int
    retry_interval: timedelta


@dataclass(frozen=True)
class BatchRunFacts:
    """一次批次紀錄中判斷所需的欄位。"""

    attempt: int
    status: AuditBatchRunStatus
    started_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class DayFacts:
    """某稽核日的現況：資料夾最新修改時間（資料夾不存在時為 `None`）與所有批次紀錄。"""

    business_date: date
    folder_modified_at: datetime | None
    runs: tuple[BatchRunFacts, ...]


class DueReason(StrEnum):
    """該跑的原因。"""

    FIRST_RUN = "first_run"
    INTERRUPTED = "interrupted"
    NEW_FILES = "new_files"
    RETRY = "retry"


@dataclass(frozen=True)
class DueDay:
    """該跑的稽核日與這次是第幾次。"""

    business_date: date
    attempt: int
    reason: DueReason


def candidate_dates(now: datetime, policy: SchedulePolicy) -> list[date]:
    """核對範圍（由舊到新）；排程關閉或今天還沒到執行時間時為空。"""
    local_now = now.astimezone(TAIPEI)
    if not policy.enabled or local_now.time() < policy.run_time:
        return []
    today = local_now.date()
    return [today - timedelta(days=offset) for offset in range(policy.lookback_days, 0, -1)]


def due_days(now: datetime, policy: SchedulePolicy, days: Sequence[DayFacts]) -> list[DueDay]:
    """該跑的稽核日（由舊到新）；不在核對範圍內的日子一律略過。"""
    window = set(candidate_dates(now, policy))
    due = (
        _due_day(day, now, policy)
        for day in sorted(days, key=lambda item: item.business_date)
        if day.business_date in window
    )
    return [day for day in due if day is not None]


def next_run_at(now: datetime, policy: SchedulePolicy) -> datetime | None:
    """下一次到達執行時間的時刻（台北時間）；排程關閉時為 `None`。"""
    if not policy.enabled:
        return None
    local_now = now.astimezone(TAIPEI)
    today_run = datetime.combine(local_now.date(), policy.run_time, tzinfo=TAIPEI)
    return today_run if local_now < today_run else today_run + timedelta(days=1)


def _due_day(day: DayFacts, now: datetime, policy: SchedulePolicy) -> DueDay | None:
    if day.folder_modified_at is None:
        return None
    if not day.runs:
        return DueDay(day.business_date, _FIRST_ATTEMPT, DueReason.FIRST_RUN)
    latest = max(day.runs, key=lambda run: run.started_at)
    reason = _rerun_reason(day, latest, now, policy)
    if reason is None:
        return None
    attempt = latest.attempt + 1 if reason == DueReason.RETRY else latest.attempt
    return DueDay(day.business_date, attempt, reason)


def _rerun_reason(
    day: DayFacts, latest: BatchRunFacts, now: datetime, policy: SchedulePolicy
) -> DueReason | None:
    if latest.status == AuditBatchRunStatus.RUNNING:
        return None
    if latest.status == AuditBatchRunStatus.INTERRUPTED:
        return DueReason.INTERRUPTED
    if day.folder_modified_at is not None and day.folder_modified_at > latest.started_at:
        return DueReason.NEW_FILES
    return DueReason.RETRY if _can_retry(latest, now, policy) else None


def _can_retry(latest: BatchRunFacts, now: datetime, policy: SchedulePolicy) -> bool:
    if latest.status not in _RETRYABLE_STATUSES or latest.attempt >= policy.max_attempts:
        return False
    ended_at = latest.finished_at or latest.started_at
    return now - ended_at >= policy.retry_interval
