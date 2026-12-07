"""追蹤碼在真正批次並行、單項失敗及取消時的傳播與清除。"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.enums import AuditRunStatus
from app.core.exceptions import LLMNotConfiguredError
from app.core.log_context import audit_id_var, batch_id_var
from app.db.base import Base
from app.models.audit import AuditRun
from app.services.audit.batch import AuditBatchRunner
from app.services.audit.service import AuditService
from app.services.hospital_data.source import HospitalDataSource
from app.services.llm import structured
from tests.hospital_data_samples import AUDIT_P3_KEY
from tests.services.llm.gateway_helpers import create_config
from tests.services.llm.test_structured import VALID_OUTPUT, _response

DAY = date(2026, 1, 2)
TODAY = date(2026, 1, 3)
NOW = datetime.fromisoformat("2026-01-03T09:00:00+08:00")


class ContextCollector(logging.Handler):
    """在 handler 收到事件時讀取 contextvars，避免事後讀到主工作者的值。"""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[str, dict[str, Any], str | None, str | None]] = []

    def emit(self, record: logging.LogRecord) -> None:
        if hasattr(record, "event"):
            self.events.append(
                (record.event, record.fields, audit_id_var.get(), batch_id_var.get())
            )


@pytest.fixture
async def file_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'logging.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def collector() -> Iterator[ContextCollector]:
    logger = logging.getLogger("app")
    handler = ContextCollector()
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)
    logger.setLevel(previous_level)


async def test_parallel_batch_attempts_match_saved_run_ids(
    file_factory: async_sessionmaker[AsyncSession],
    audit_hospital_data_source: HospitalDataSource,
    collector: ContextCollector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with file_factory() as session:
        await create_config(session)
    active: set[str | None] = set()
    peak = 0

    async def complete(**_kwargs: Any) -> SimpleNamespace:
        nonlocal peak
        current = audit_id_var.get()
        active.add(current)
        peak = max(peak, len(active))
        await asyncio.sleep(0.01)
        active.remove(current)
        return _response(json.dumps(VALID_OUTPUT))

    monkeypatch.setattr(structured.litellm, "acompletion", complete)
    runner = AuditBatchRunner(audit_hospital_data_source, file_factory, now=lambda: NOW)
    result = await runner.run_day(DAY, 1)

    async with file_factory() as session:
        runs = list(await session.scalars(select(AuditRun)))
    ids = {str(run.id): run for run in runs}
    assert len(ids) == 4 and peak > 1
    events = [e for e in collector.events if e[0] in {"llm.attempt", "llm.io"}]
    assert {e[2] for e in events} == set(ids)
    for name, fields, audit_id, batch_id in events:
        assert audit_id is not None
        assert batch_id == str(result.id)
        if name == "llm.attempt":
            assert fields["rule"] == ids[audit_id].rule_code
    audit_events = [e for e in collector.events if e[0] == "audit.run"]
    assert {e[2] for e in audit_events} == set(ids)
    assert all(e[1]["source"] == "batch" for e in audit_events)
    assert [e[0] for e in collector.events if e[0].startswith("batch.")] == [
        "batch.start",
        "batch.finish",
    ]
    assert audit_id_var.get() is None and batch_id_var.get() is None


async def test_api_skipped_run_uses_uuid_and_resets_context(
    session: AsyncSession,
    audit_hospital_data_source: HospitalDataSource,
    collector: ContextCollector,
) -> None:
    service = AuditService(audit_hospital_data_source, today=lambda: TODAY)
    result = await service.run_rule(session, AUDIT_P3_KEY, DAY, "R05")

    (event,) = [e for e in collector.events if e[0] == "audit.run"]
    assert event[2] == str(result.id)
    assert event[1]["source"] == "api"
    assert event[1]["status"] == AuditRunStatus.DATA_UNAVAILABLE.value
    assert audit_id_var.get() is None


async def test_missing_model_restores_outer_context(
    session: AsyncSession,
    audit_hospital_data_source: HospitalDataSource,
) -> None:
    service = AuditService(audit_hospital_data_source, today=lambda: TODAY)
    token = audit_id_var.set("outer")
    try:
        with pytest.raises(LLMNotConfiguredError):
            await service.run_rule(session, AUDIT_P3_KEY, DAY, "R03")
        assert audit_id_var.get() == "outer"
    finally:
        audit_id_var.reset(token)


async def test_commit_failure_emits_failed_and_clears_context(
    session: AsyncSession,
    audit_hospital_data_source: HospitalDataSource,
    collector: ContextCollector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(session, "commit", AsyncMock(side_effect=RuntimeError("secret")))
    service = AuditService(audit_hospital_data_source, today=lambda: TODAY)
    with pytest.raises(RuntimeError):
        await service.run_rule(session, AUDIT_P3_KEY, DAY, "R05")

    (event,) = [e for e in collector.events if e[0] == "audit.run"]
    assert event[1]["status"] == AuditRunStatus.FAILED.value
    assert audit_id_var.get() is None


async def test_batch_cancel_emits_interrupted_and_restores_context(
    file_factory: async_sessionmaker[AsyncSession],
    audit_hospital_data_source: HospitalDataSource,
    collector: ContextCollector,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = AuditBatchRunner(audit_hospital_data_source, file_factory, now=lambda: NOW)

    async def cancel(_day: date) -> None:
        assert batch_id_var.get() is not None
        raise asyncio.CancelledError

    monkeypatch.setattr(runner, "_audit_day", cancel)
    with pytest.raises(asyncio.CancelledError):
        await runner.run_day(DAY, 1)

    assert [e[0] for e in collector.events] == ["batch.start", "batch.interrupted"]
    assert batch_id_var.get() is None
