"""排程判斷（純函式）：哪些稽核日該跑、第幾次、下次執行時間。

情境以「今天 2026-12-07、執行時間 02:00、往回 3 天、最多 3 次、間隔 30 分鐘」為準。
"""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta

from app.core.enums import AuditBatchRunStatus
from app.services.audit.schedule_policy import (
    BatchRunFacts,
    DayFacts,
    DueDay,
    DueReason,
    SchedulePolicy,
    candidate_dates,
    due_days,
    next_run_at,
)
from app.services.hospital_data.times import TAIPEI

POLICY = SchedulePolicy(
    enabled=True,
    run_time=time(2, 0),
    lookback_days=3,
    max_attempts=3,
    retry_interval=timedelta(minutes=30),
)
DEC_3 = date(2026, 12, 3)
DEC_4 = date(2026, 12, 4)
DEC_5 = date(2026, 12, 5)
DEC_6 = date(2026, 12, 6)
DEC_7 = date(2026, 12, 7)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TAIPEI)


# 院方在 12/7 01:30 放好資料
DATA_ARRIVED = _at(DEC_7, 1, 30)


def _day(
    business_date: date,
    *runs: BatchRunFacts,
    modified_at: datetime | None = DATA_ARRIVED,
) -> DayFacts:
    return DayFacts(business_date=business_date, folder_modified_at=modified_at, runs=runs)


def _run(
    status: AuditBatchRunStatus,
    started_at: datetime,
    attempt: int = 1,
    finished_at: datetime | None = None,
) -> BatchRunFacts:
    return BatchRunFacts(
        attempt=attempt,
        status=status,
        started_at=started_at,
        finished_at=finished_at or started_at + timedelta(minutes=5),
    )


def test_disabled_schedule_does_nothing() -> None:
    policy = replace(POLICY, enabled=False)

    assert due_days(_at(DEC_7, 9), policy, [_day(DEC_6)]) == []
    assert candidate_dates(_at(DEC_7, 9), policy) == []


def test_before_run_time_does_nothing() -> None:
    assert due_days(_at(DEC_7, 1, 59), POLICY, [_day(DEC_6)]) == []


def test_window_is_previous_three_days_oldest_first() -> None:
    assert candidate_dates(_at(DEC_7, 2), POLICY) == [DEC_4, DEC_5, DEC_6]


def test_missing_folder_is_not_due() -> None:
    assert due_days(_at(DEC_7, 2), POLICY, [_day(DEC_6, modified_at=None)]) == []


def test_day_without_runs_is_first_attempt() -> None:
    assert due_days(_at(DEC_7, 2), POLICY, [_day(DEC_6)]) == [DueDay(DEC_6, 1, DueReason.FIRST_RUN)]


def test_completed_day_is_not_due_again() -> None:
    completed = _run(AuditBatchRunStatus.COMPLETED, _at(DEC_7, 2))

    assert due_days(_at(DEC_7, 10), POLICY, [_day(DEC_6, completed)]) == []


def test_interrupted_run_continues_without_counting_attempt() -> None:
    interrupted = _run(AuditBatchRunStatus.INTERRUPTED, _at(DEC_7, 2), attempt=2)

    assert due_days(_at(DEC_7, 9), POLICY, [_day(DEC_6, interrupted)]) == [
        DueDay(DEC_6, 2, DueReason.INTERRUPTED)
    ]


def test_running_batch_is_not_started_twice() -> None:
    running = _run(AuditBatchRunStatus.RUNNING, _at(DEC_7, 2))

    assert due_days(_at(DEC_7, 9), POLICY, [_day(DEC_6, running)]) == []


def test_new_files_after_batch_started_rerun_without_counting_attempt() -> None:
    completed = _run(AuditBatchRunStatus.COMPLETED, _at(DEC_7, 2))
    day = _day(DEC_6, completed, modified_at=_at(DEC_7, 3, 40))

    assert due_days(_at(DEC_7, 3, 41), POLICY, [day]) == [DueDay(DEC_6, 1, DueReason.NEW_FILES)]


def test_failed_run_waits_for_retry_interval() -> None:
    failed = _run(AuditBatchRunStatus.FAILED, _at(DEC_7, 2), finished_at=_at(DEC_7, 2, 1))

    assert due_days(_at(DEC_7, 2, 30), POLICY, [_day(DEC_6, failed)]) == []


def test_failed_run_retries_after_interval_as_next_attempt() -> None:
    failed = _run(AuditBatchRunStatus.PARTIALLY_FAILED, _at(DEC_7, 2), finished_at=_at(DEC_7, 2, 1))

    assert due_days(_at(DEC_7, 2, 31), POLICY, [_day(DEC_6, failed)]) == [
        DueDay(DEC_6, 2, DueReason.RETRY)
    ]


def test_failed_run_stops_after_max_attempts() -> None:
    runs = (
        _run(AuditBatchRunStatus.FAILED, _at(DEC_7, 2), attempt=1),
        _run(AuditBatchRunStatus.FAILED, _at(DEC_7, 2, 30), attempt=2),
        _run(AuditBatchRunStatus.FAILED, _at(DEC_7, 3), attempt=3),
    )

    assert due_days(_at(DEC_7, 9), POLICY, [_day(DEC_6, *runs)]) == []


def test_latest_run_decides_even_if_listed_out_of_order() -> None:
    runs = (
        _run(AuditBatchRunStatus.COMPLETED, _at(DEC_7, 2, 30), attempt=2),
        _run(AuditBatchRunStatus.FAILED, _at(DEC_7, 2), attempt=1),
    )

    assert due_days(_at(DEC_7, 9), POLICY, [_day(DEC_6, *runs)]) == []


def test_days_older_than_lookback_are_not_backfilled() -> None:
    days = [_day(DEC_3), _day(DEC_5), _day(DEC_6)]

    due = due_days(_at(DEC_7, 9), POLICY, days)

    assert [day.business_date for day in due] == [DEC_5, DEC_6]


def test_due_days_are_returned_oldest_first() -> None:
    days = [_day(DEC_6), _day(DEC_4), _day(DEC_5)]

    due = due_days(_at(DEC_7, 10), POLICY, days)

    assert [day.business_date for day in due] == [DEC_4, DEC_5, DEC_6]


def test_after_midnight_waits_for_run_time_and_then_shifts_window() -> None:
    # 12/6 的第 1 次在 12/7 23:50 失敗；過了午夜（12/8 00:30）還沒到執行時間，不重試
    failed = _run(AuditBatchRunStatus.FAILED, _at(DEC_7, 23, 50), finished_at=_at(DEC_7, 23, 55))
    days = [_day(DEC_6, failed), _day(DEC_7, modified_at=_at(date(2026, 12, 8), 1))]

    assert due_days(_at(date(2026, 12, 8), 0, 30), POLICY, days) == []
    # 12/8 02:00 起核對 12/5–12/7：12/6 重試第 2 次，12/7 第一次
    assert due_days(_at(date(2026, 12, 8), 2), POLICY, days) == [
        DueDay(DEC_6, 2, DueReason.RETRY),
        DueDay(DEC_7, 1, DueReason.FIRST_RUN),
    ]


def test_utc_now_is_judged_in_taipei_time() -> None:
    late = replace(POLICY, run_time=time(23, 30))

    # UTC 12/7 15:45＝台北 12/7 23:45：已到執行時間，核對到 12/6
    assert candidate_dates(datetime(2026, 12, 7, 15, 45, tzinfo=UTC), late) == [DEC_4, DEC_5, DEC_6]
    # UTC 12/7 16:10＝台北 12/8 00:10：新的一天還沒到 23:30
    assert candidate_dates(datetime(2026, 12, 7, 16, 10, tzinfo=UTC), late) == []


def test_next_run_is_today_before_run_time_and_tomorrow_after() -> None:
    assert next_run_at(_at(DEC_7, 1), POLICY) == _at(DEC_7, 2)
    assert next_run_at(_at(DEC_7, 2), POLICY) == _at(date(2026, 12, 8), 2)


def test_next_run_is_none_when_disabled() -> None:
    disabled = replace(POLICY, enabled=False)

    assert next_run_at(_at(DEC_7, 1), disabled) is None
