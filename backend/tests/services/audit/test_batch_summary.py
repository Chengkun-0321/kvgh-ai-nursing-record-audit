"""批次狀態的判定：略過（有人正在手動稽核）的項目不算完成，讓排程稍後重試再核對。"""

import pytest

from app.core.enums import AuditBatchRunStatus
from app.services.audit.batch import summarize
from app.services.audit.batch_queue import QueueTally


@pytest.mark.parametrize(
    ("succeeded", "failed", "skipped", "expected"),
    [
        (5, 0, 0, AuditBatchRunStatus.COMPLETED),
        (0, 0, 0, AuditBatchRunStatus.COMPLETED),
        (0, 3, 0, AuditBatchRunStatus.FAILED),
        (4, 1, 0, AuditBatchRunStatus.PARTIALLY_FAILED),
        (5, 0, 1, AuditBatchRunStatus.PARTIALLY_FAILED),
        (0, 0, 2, AuditBatchRunStatus.PARTIALLY_FAILED),
        (0, 2, 1, AuditBatchRunStatus.PARTIALLY_FAILED),
    ],
)
def test_status_from_tally(
    succeeded: int, failed: int, skipped: int, expected: AuditBatchRunStatus
) -> None:
    tally = QueueTally(succeeded=succeeded, failed=failed, skipped=skipped)

    assert summarize(tally, patient_count=1).status == expected


def test_reason_mentions_failed_and_skipped_counts() -> None:
    summary = summarize(QueueTally(succeeded=3, failed=1, skipped=2), patient_count=2)

    assert summary.reason == "1 項執行失敗；2 項正在手動稽核，稍後再核對"
    assert (summary.executed_count, summary.failed_count) == (4, 1)
