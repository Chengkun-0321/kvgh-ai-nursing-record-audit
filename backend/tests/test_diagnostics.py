"""診斷摘要的欄位、日期範圍、唯讀連線及 CLI 失敗行為。"""

import asyncio
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Column, MetaData, String, Table, insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import diagnostics
from app.core.enums import AuditBatchRunStatus, AuditRunStatus
from app.db.base import Base
from app.models.audit import AuditRun
from app.models.audit_schedule import AuditBatchRun
from app.services.audit.clock import taipei_today
from tests.services.llm.gateway_helpers import create_config


@pytest.fixture
async def diagnostic_db(tmp_path: Path) -> Path:
    path = tmp_path / "診斷 # 測試.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    version = Table("alembic_version", MetaData(), Column("version_num", String))
    today = taipei_today()
    now = datetime.now(UTC)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(version.metadata.create_all)
        await connection.execute(insert(version).values(version_num="test_revision"))
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        await create_config(session, api_key="diagnostic-secret", api_base="http://private.test")
        session.add_all(
            [
                AuditRun(
                    rule_code="R03",
                    patient_key="fictional",
                    business_date=day,
                    status=status,
                    findings=[],
                )
                for day, status in [
                    (today, AuditRunStatus.COMPLETED),
                    (today, AuditRunStatus.COMPLETED),
                    (today, AuditRunStatus.FAILED),
                    (today - timedelta(days=29), AuditRunStatus.COMPLETED),
                    (today - timedelta(days=30), AuditRunStatus.COMPLETED),
                    (today + timedelta(days=1), AuditRunStatus.COMPLETED),
                ]
            ]
        )
        session.add_all(
            [
                AuditBatchRun(
                    business_date=today,
                    attempt=index,
                    status=AuditBatchRunStatus.COMPLETED,
                    started_at=now + timedelta(seconds=index),
                    patient_count=1,
                    executed_count=1,
                    failed_count=0,
                )
                for index in range(25)
            ]
        )
        await session.commit()
    await engine.dispose()
    return path


async def _run_cli(path: Path) -> tuple[int, dict[str, Any], bytes]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.diagnostics",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{path}"},
    )
    stdout, stderr = await process.communicate()
    assert process.returncode is not None
    return process.returncode, json.loads(stdout), stderr


async def test_summary_is_readonly_and_excludes_credentials(diagnostic_db: Path) -> None:
    before = await asyncio.to_thread(diagnostic_db.read_bytes)
    status, result, stderr = await _run_cli(diagnostic_db)

    assert status == 0 and stderr == b""
    assert result["migration_revisions"] == ["test_revision"]
    assert result["llm_configs"] == [
        {"name": "測試", "provider": "ollama", "model": "llama3.2", "is_active": True}
    ]
    assert len(result["audit_counts"]) == 3
    assert sum(row["count"] for row in result["audit_counts"]) == 4
    assert len(result["recent_batches"]) == 20
    assert [row["attempt"] for row in result["recent_batches"]] == list(range(24, 4, -1))
    encoded = json.dumps(result)
    assert "diagnostic-secret" not in encoded and "api_key" not in encoded
    assert "private.test" not in encoded and "api_base" not in encoded
    assert before == await asyncio.to_thread(diagnostic_db.read_bytes)
    url = diagnostics._readonly_url(f"sqlite+aiosqlite:///{diagnostic_db}")
    assert url.query == {"mode": "ro", "uri": "true"}
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            with pytest.raises(Exception, match="readonly"):
                await connection.execute(insert(AuditRun).values(rule_code="R02"))
    finally:
        await engine.dispose()


async def test_missing_db_reports_json_and_does_not_create_file(tmp_path: Path) -> None:
    path = tmp_path / "missing.db"
    status, result, stderr = await _run_cli(path)

    assert status != 0
    assert result == {"error": {"type": "OperationalError"}}
    assert stderr == b"" and not path.exists()
    assert "missing.db" not in json.dumps(result)


async def test_locked_db_reports_json_without_traceback(diagnostic_db: Path) -> None:
    lock = sqlite3.connect(diagnostic_db)
    try:
        lock.execute("BEGIN EXCLUSIVE")
        status, result, stderr = await _run_cli(diagnostic_db)
    finally:
        lock.rollback()
        lock.close()

    assert status != 0
    assert result == {"error": {"type": "OperationalError"}}
    assert stderr == b""


async def test_empty_db_reports_error_without_migrating(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    path.touch()
    status, result, stderr = await _run_cli(path)

    assert status != 0 and "error" in result
    assert stderr == b"" and path.stat().st_size == 0
