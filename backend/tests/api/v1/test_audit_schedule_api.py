"""每日自動稽核排程 API：讀寫設定、變更紀錄、批次紀錄列表。"""

from datetime import UTC, date, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.enums import AuditBatchRunStatus
from app.models.audit_schedule import AuditBatchRun
from app.models.setting_change_log import SettingChangeLog
from tests.services.llm.gateway_helpers import create_config

_BASE = "/api/v1/audit-schedule"


async def test_default_schedule_is_off_at_two_without_model(client: AsyncClient) -> None:
    response = await client.get(_BASE)

    assert response.status_code == 200
    body = response.json()
    assert body.pop("behavior_note") == (
        "開啟後，每天到了執行時間會稽核前一天；"
        "最近 3 天內有院方資料、但還沒稽核完的日子會自動補上。"
        "失敗時每 30 分鐘重試，同一天最多 3 次。"
    )
    assert body == {
        "enabled": False,
        "run_time": "02:00",
        "next_run_at": None,
        "llm_config_name": None,
        "llm_model": None,
    }


async def test_saved_schedule_shows_next_run_and_active_model(
    client: AsyncClient, session: AsyncSession
) -> None:
    await create_config(session, name="院內模型", model="llama3.2")

    saved = await client.put(_BASE, json={"enabled": True, "run_time": "03:30"})
    current = await client.get(_BASE)

    assert saved.status_code == 200, saved.text
    body = current.json()
    assert (body["enabled"], body["run_time"]) == (True, "03:30")
    assert (body["llm_config_name"], body["llm_model"]) == ("院內模型", "llama3.2")
    next_run = datetime.fromisoformat(body["next_run_at"])
    # 下次執行為台北 03:30（UTC 19:30），且在 24 小時內
    assert (next_run.astimezone(UTC).hour, next_run.minute) == (19, 30)
    assert timedelta(0) < next_run - datetime.now(UTC) <= timedelta(days=1)


async def test_update_writes_change_log_only_for_changed_fields(
    client: AsyncClient, session: AsyncSession
) -> None:
    await client.put(_BASE, json={"enabled": False, "run_time": "02:00"})
    await client.put(_BASE, json={"enabled": True, "run_time": "02:00"})
    await client.put(_BASE, json={"enabled": True, "run_time": "02:00"})

    logs = list(
        await session.scalars(
            select(SettingChangeLog)
            .where(SettingChangeLog.target_type == "audit_schedule")
            .order_by(SettingChangeLog.created_at)
        )
    )
    assert [(log.action.value, log.changed_fields) for log in logs] == [
        ("create", ["enabled", "run_time"]),
        ("update", ["enabled"]),
    ]


async def test_invalid_run_time_is_rejected(client: AsyncClient) -> None:
    response = await client.put(_BASE, json={"enabled": True, "run_time": "24:00"})

    assert response.status_code == 422


async def test_runs_are_listed_newest_first_with_labels_and_limit(
    client: AsyncClient, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    started = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    async with session_factory() as db:
        db.add_all(
            AuditBatchRun(
                business_date=date(2026, 12, 6),
                attempt=attempt,
                status=status,
                started_at=started + timedelta(minutes=30 * attempt),
                patient_count=40,
                executed_count=120,
                failed_count=failed,
            )
            for attempt, status, failed in [
                (1, AuditBatchRunStatus.FAILED, 120),
                (2, AuditBatchRunStatus.PARTIALLY_FAILED, 3),
                (3, AuditBatchRunStatus.COMPLETED, 0),
            ]
        )
        await db.commit()

    response = await client.get(f"{_BASE}/runs", params={"limit": 2})

    assert response.status_code == 200
    runs = response.json()
    assert [(run["attempt"], run["status_label"]) for run in runs] == [(3, "完成"), (2, "部分失敗")]


async def test_runs_limit_is_bounded(client: AsyncClient) -> None:
    response = await client.get(f"{_BASE}/runs", params={"limit": 0})

    assert response.status_code == 422
