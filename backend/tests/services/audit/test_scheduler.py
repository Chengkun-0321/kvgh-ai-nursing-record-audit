"""排程背景工作：關閉時不做事、到時間依序跑該跑的日子、資料補傳後重跑、單輪出錯迴圈不中斷。

虛構樣本有 2026-01-01、2026-01-02 兩天資料；「現在」固定為台北 2026-01-03，LLM 一律 mock。
"""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.enums import AuditBatchRunStatus
from app.db.base import Base
from app.schemas.audit_schedule import AuditScheduleUpdate
from app.schemas.llm_structured import LLMRequest, RuleOutput
from app.services.audit import schedule_service
from app.services.audit.rules.r06_consultation import R06Consultation
from app.services.audit.scheduler import AuditScheduler
from app.services.hospital_data.source import HospitalDataSource
from app.services.hospital_data.times import TAIPEI
from app.services.llm import gateway
from tests.services.audit.helpers import make_result, payload_for
from tests.services.llm.gateway_helpers import create_config

RUN_TIME_PASSED = datetime(2026, 1, 3, 2, 0, tzinfo=TAIPEI)
# 院方在執行時間之前放好資料
DATA_ARRIVED = datetime(2026, 1, 3, 1, 30, tzinfo=TAIPEI)


def _touch(path: Path, when: datetime) -> None:
    os.utime(path, (when.timestamp(), when.timestamp()))


@pytest.fixture
def source(audit_hospital_data_source: HospitalDataSource, tmp_path: Path) -> HospitalDataSource:
    """樣本檔的修改時間是寫檔當下；改成執行時間之前，與「現在」的假時間一致。"""
    root = tmp_path / "audit_hospital_data"
    for path in [root, *root.rglob("*")]:
        _touch(path, DATA_ARRIVED)
    return audit_hospital_data_source


@pytest.fixture
async def factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scheduler.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture(autouse=True)
def fake_llm(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    called: list[str] = []

    async def fake(
        _session: AsyncSession, request: LLMRequest, output_schema: type[RuleOutput]
    ) -> Any:
        called.append(request.rule_code)
        return make_result(payload_for(output_schema, {"verdict": "PASS", "summary": "紀錄完整"}))

    monkeypatch.setattr(gateway, "complete_structured", fake)
    # 本檔測排程流程，假輸出不逐筆對應會診，略過 R06 的輸出核對
    monkeypatch.setattr(R06Consultation, "validate_output", lambda *_args: None)
    return called


async def _configure(factory: async_sessionmaker[AsyncSession], enabled: bool) -> None:
    async with factory() as session:
        await create_config(session)
        await schedule_service.update_schedule(
            session, AuditScheduleUpdate(enabled=enabled, run_time="02:00")
        )


def _scheduler(
    source: HospitalDataSource, factory: async_sessionmaker[AsyncSession], now: datetime
) -> AuditScheduler:
    return AuditScheduler(source, factory, now=lambda: now)


async def test_disabled_schedule_runs_nothing(
    source: HospitalDataSource,
    factory: async_sessionmaker[AsyncSession],
    fake_llm: list[str],
) -> None:
    await _configure(factory, enabled=False)

    results = await _scheduler(source, factory, RUN_TIME_PASSED).tick()

    assert results == []
    assert fake_llm == []


async def test_never_saved_schedule_is_off_by_default(
    source: HospitalDataSource,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    results = await _scheduler(source, factory, RUN_TIME_PASSED).tick()

    assert results == []


async def test_due_days_run_oldest_first_then_nothing_left(
    source: HospitalDataSource,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _configure(factory, enabled=True)
    scheduler = _scheduler(source, factory, RUN_TIME_PASSED)

    first = await scheduler.tick()
    second = await scheduler.tick()

    assert [(run.business_date.isoformat(), run.attempt) for run in first] == [
        ("2026-01-01", 1),
        ("2026-01-02", 1),
    ]
    assert all(run.status == AuditBatchRunStatus.COMPLETED for run in first)
    assert second == []


async def test_new_file_after_batch_reruns_same_attempt(
    source: HospitalDataSource,
    factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _configure(factory, enabled=True)
    await _scheduler(source, factory, RUN_TIME_PASSED).tick()
    later = RUN_TIME_PASSED + timedelta(hours=1)
    patient_list = tmp_path / "audit_hospital_data" / "20260102" / "W98" / "patientlist.json"
    _touch(patient_list, later - timedelta(minutes=1))

    rerun = await _scheduler(source, factory, later).tick()

    assert [(run.business_date.isoformat(), run.attempt) for run in rerun] == [("2026-01-02", 1)]
    assert rerun[0].executed_count == 0  # 結果都已確定，不再送模型


async def test_loop_keeps_running_after_tick_error(
    source: HospitalDataSource,
    factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "AUDIT_SCHEDULER_POLL_SECONDS", 0)
    scheduler = _scheduler(source, factory, RUN_TIME_PASSED)
    ticks: list[int] = []
    two_ticks = asyncio.Event()

    async def flaky_tick() -> list[Any]:
        ticks.append(1)
        if len(ticks) >= 2:
            two_ticks.set()
        raise RuntimeError("模擬檢查失敗")

    monkeypatch.setattr(scheduler, "tick", flaky_tick)

    task = asyncio.create_task(scheduler.run_forever())
    await asyncio.wait_for(two_ticks.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(ticks) >= 2
