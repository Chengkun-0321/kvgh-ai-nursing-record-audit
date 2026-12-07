import asyncio
import logging
import traceback
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request

from app import main
from app.core.enums import AuditBatchRunStatus
from app.core.logging import encode_event, snapshot_record
from app.main import _handle_unexpected_error
from app.models.audit_schedule import AuditBatchRun

# 例外訊息模擬帶有病患資料與金鑰，log 不可出現
_SENSITIVE_MESSAGE = "病患 王小明 A123456789 sk-test-secret"


def _fail_with_sensitive_message() -> None:
    raise ValueError(_SENSITIVE_MESSAGE)


def _fail_from_cause() -> None:
    try:
        _fail_with_sensitive_message()
    except ValueError as exc:
        raise RuntimeError(_SENSITIVE_MESSAGE) from exc


def _raised_error() -> RuntimeError:
    try:
        _fail_from_cause()
    except RuntimeError as exc:
        return exc
    raise AssertionError


async def test_unexpected_error_log_has_locations_but_no_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = _raised_error()
    assert error.__cause__ is not None
    cause_frame = traceback.extract_tb(error.__cause__.__traceback__)[-1]

    with caplog.at_level(logging.ERROR, logger="app.core.logging"):
        response = await _handle_unexpected_error(Request({"type": "http"}), error)

    assert response.status_code == 500
    [record] = caplog.records
    logged = encode_event(snapshot_record(record))
    assert "RuntimeError" in logged
    assert "ValueError" in logged
    assert f"test_main.py:{cause_frame.lineno} _fail_with_sensitive_message" in logged
    assert "_fail_from_cause" in logged
    assert "王小明" not in logged
    assert "sk-test" not in logged
    # 原始碼行文字（raise ValueError(...)）也不可出現
    assert "raise ValueError" not in logged
    assert record.exc_info is not None
    assert record.exc_info[1] is error
    assert record.event == "error"


async def test_lifespan_interrupts_stale_batches_and_stops_scheduler(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async with session_factory() as db:
        db.add(
            AuditBatchRun(
                business_date=date(2026, 12, 6),
                attempt=1,
                status=AuditBatchRunStatus.RUNNING,
                started_at=datetime(2026, 12, 6, 18, 0, tzinfo=UTC),
                patient_count=0,
                executed_count=0,
                failed_count=0,
            )
        )
        await db.commit()
    stopped = asyncio.Event()

    async def fake_scheduler() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    settings = main.get_settings().model_copy(update={"LOG_DIR": tmp_path / "logs"})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "get_session_factory", lambda: session_factory)
    monkeypatch.setattr(
        main, "start_audit_scheduler", lambda *_: asyncio.create_task(fake_scheduler())
    )
    monkeypatch.setattr(main, "dispose_engine", _no_dispose)

    async with main._lifespan(main.app), session_factory() as db:
        statuses = list(await db.scalars(select(AuditBatchRun.status)))

    assert statuses == [AuditBatchRunStatus.INTERRUPTED]
    assert stopped.is_set()


async def _no_dispose() -> None:
    """測試的資料庫由 fixture 關閉。"""
