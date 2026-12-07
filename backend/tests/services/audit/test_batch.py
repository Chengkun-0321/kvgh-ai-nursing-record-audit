"""批次稽核一天：全部完成、單項失敗、沒有模型設定、已確定的規則略過、中斷後接著跑。

虛構樣本（W98，一位病患）：「今天」2026-01-03，稽核 2026-01-02。可執行的規則為
R02、R03（入院規則，記在入院日）、R04、R06；R01、R05、R07 院方未提供資料，不納入。
LLM 一律 mock。工作者各自開 session，因此用暫存目錄中的 SQLite 檔（記憶體 DB 只有一條連線）。
"""

from collections.abc import AsyncIterator
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.enums import AuditBatchRunStatus, AuditRunStatus
from app.core.exceptions import LLMConnectionError
from app.crud import audit_schedule as audit_schedule_crud
from app.db.base import Base
from app.models.audit import AuditRun
from app.schemas.llm_structured import LLMRequest, RuleOutput
from app.services.audit.batch import (
    NO_ACTIVE_MODEL_REASON,
    AuditBatchRunner,
    interrupt_running_batches,
)
from app.services.audit.rules.r06_consultation import R06Consultation
from app.services.audit.service import AuditService
from app.services.hospital_data.source import HospitalDataSource
from app.services.hospital_data.times import TAIPEI
from app.services.llm import gateway
from tests.hospital_data_samples import AUDIT_P3_KEY
from tests.services.audit.helpers import make_result, payload_for
from tests.services.llm.gateway_helpers import create_config

TODAY = date(2026, 1, 3)
NOW = datetime(2026, 1, 3, 9, 0, tzinfo=TAIPEI)
AUDIT_DAY = date(2026, 1, 2)
RUNNABLE_RULES = ["R02", "R03", "R04", "R06"]


@pytest.fixture
async def file_session_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'batch.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def runner(
    audit_hospital_data_source: HospitalDataSource,
    file_session_factory: async_sessionmaker[AsyncSession],
) -> AuditBatchRunner:
    return AuditBatchRunner(audit_hospital_data_source, file_session_factory, now=lambda: NOW)


@pytest.fixture(autouse=True)
def lenient_r06(monkeypatch: pytest.MonkeyPatch) -> None:
    """R06 會核對逐筆會診清單；本檔測的是批次流程，假輸出不逐筆對應，略過 R06 的輸出核對。"""
    monkeypatch.setattr(R06Consultation, "validate_output", lambda *_args: None)


def _fake_llm(
    monkeypatch: pytest.MonkeyPatch, failing_rules: frozenset[str] = frozenset()
) -> list[str]:
    """以 PASS 假輸出取代 gateway；`failing_rules` 的規則丟出連線錯誤。回傳被呼叫的規則代碼。"""
    called: list[str] = []

    async def fake(
        _session: AsyncSession, request: LLMRequest, output_schema: type[RuleOutput]
    ) -> Any:
        called.append(request.rule_code)
        if request.rule_code in failing_rules:
            raise LLMConnectionError("模型服務暫時無法連線")
        return make_result(payload_for(output_schema, {"verdict": "PASS", "summary": "紀錄完整"}))

    monkeypatch.setattr(gateway, "complete_structured", fake)
    return called


async def _with_model(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as session:
        await create_config(session)


async def _audit_run_count(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(AuditRun)) or 0)


async def test_all_runnable_rules_complete(
    runner: AuditBatchRunner,
    file_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _with_model(file_session_factory)
    called = _fake_llm(monkeypatch)

    result = await runner.run_day(AUDIT_DAY, attempt=1)

    assert result.status == AuditBatchRunStatus.COMPLETED
    assert result.status_label == "完成"
    assert (result.patient_count, result.executed_count, result.failed_count) == (1, 4, 0)
    assert result.started_at == NOW
    assert result.finished_at == NOW
    assert result.reason is None
    assert sorted(called) == RUNNABLE_RULES
    assert await _audit_run_count(file_session_factory) == 4


async def test_single_rule_failure_is_partial_and_rest_complete(
    runner: AuditBatchRunner,
    file_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _with_model(file_session_factory)
    _fake_llm(monkeypatch, failing_rules=frozenset({"R04"}))

    result = await runner.run_day(AUDIT_DAY, attempt=1)

    assert result.status == AuditBatchRunStatus.PARTIALLY_FAILED
    assert (result.executed_count, result.failed_count) == (4, 1)
    assert result.reason == "1 項執行失敗"


async def test_every_rule_failing_is_failed(
    runner: AuditBatchRunner,
    file_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _with_model(file_session_factory)
    _fake_llm(monkeypatch, failing_rules=frozenset(RUNNABLE_RULES))

    result = await runner.run_day(AUDIT_DAY, attempt=1)

    assert result.status == AuditBatchRunStatus.FAILED
    assert (result.executed_count, result.failed_count) == (4, 4)


async def test_without_active_model_whole_batch_fails_without_calls(
    runner: AuditBatchRunner,
    file_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = _fake_llm(monkeypatch)

    result = await runner.run_day(AUDIT_DAY, attempt=1)

    assert result.status == AuditBatchRunStatus.FAILED
    assert result.reason == NO_ACTIVE_MODEL_REASON
    assert result.executed_count == 0
    assert called == []
    assert await _audit_run_count(file_session_factory) == 0


async def test_settled_rules_are_skipped_and_failed_rules_rerun(
    runner: AuditBatchRunner,
    file_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _with_model(file_session_factory)
    _fake_llm(monkeypatch, failing_rules=frozenset({"R04"}))
    await runner.run_day(AUDIT_DAY, attempt=1)
    called = _fake_llm(monkeypatch)

    retry = await runner.run_day(AUDIT_DAY, attempt=2)
    again = await runner.run_day(AUDIT_DAY, attempt=3)

    assert called == ["R04"]
    assert (retry.status, retry.executed_count) == (AuditBatchRunStatus.COMPLETED, 1)
    assert (again.status, again.executed_count) == (AuditBatchRunStatus.COMPLETED, 0)


async def test_interrupted_batch_continues_with_remaining_rules(
    runner: AuditBatchRunner,
    audit_hospital_data_source: HospitalDataSource,
    file_session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _with_model(file_session_factory)
    called = _fake_llm(monkeypatch)
    # 模擬上一個行程：批次開始、R02 已寫入結果，之後行程停止
    started = await runner._start(AUDIT_DAY, attempt=1)
    async with file_session_factory() as session:
        service = AuditService(audit_hospital_data_source, today=lambda: TODAY)
        first = await service.run_rule(session, AUDIT_P3_KEY, AUDIT_DAY, "R02")
    assert first.status == AuditRunStatus.COMPLETED
    called.clear()

    interrupted_count = await interrupt_running_batches(file_session_factory, lambda: NOW)
    result = await runner.run_day(AUDIT_DAY, attempt=1)

    assert interrupted_count == 1
    async with file_session_factory() as session:
        previous = await audit_schedule_crud.get_batch_run(session, started.id)
    assert previous is not None
    assert previous.status == AuditBatchRunStatus.INTERRUPTED
    assert previous.reason is not None
    assert sorted(called) == ["R03", "R04", "R06"]
    assert (result.status, result.executed_count) == (AuditBatchRunStatus.COMPLETED, 3)
