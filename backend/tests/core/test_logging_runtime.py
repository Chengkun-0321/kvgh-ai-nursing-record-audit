"""核心執行緒、停止順序、週期維護與失敗復原測試。"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import main
from app.core import logging as log_core
from app.core.log_context import request_id_var
from app.core.logging import (
    LogRuntime,
    Snapshot,
    configure_logging,
    shutdown_logging,
    take_over_loggers,
)
from tests.core.logging_helpers import Clock, emit, make_runtime, read_lines


def test_repeated_configuration_does_not_duplicate_threads_or_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path, Clock())
    monkeypatch.setattr(log_core, "LogRuntime", lambda _: runtime)
    try:
        first = configure_logging(runtime.settings)
        second = configure_logging(runtime.settings)
        assert first is second
        assert len(runtime.threads) == 2
        assert logging.getLogger().handlers.count(runtime.handler) == 1
        logging.getLogger("app.test").info("patient_key=%s", "opaque")
    finally:
        shutdown_logging()
    [event] = [
        item
        for item in read_lines(tmp_path / "2026-12-07" / "app.jsonl")
        if item["event"] == "app.log"
    ]
    assert event["message"] == "patient_key=opaque"


def test_maintenance_interval_is_injectable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path, Clock())
    runtime.options = replace(runtime.options, monotonic=time.monotonic, maintenance_seconds=0.01)
    maintained = threading.Event()
    original = runtime.maintain_safely
    calls: list[bool] = []

    def maintain() -> None:
        original()
        calls.append(True)
        if len(calls) > 1:
            maintained.set()

    monkeypatch.setattr(runtime, "maintain_safely", maintain)
    runtime.start()
    try:
        assert maintained.wait(2)
    finally:
        runtime.stop()


def test_stop_drops_oldest_when_both_queues_full_and_writes_stop_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path, Clock(), LOG_QUEUE_SIZE=1, LOG_LLM_QUEUE_SIZE=1)
    release = threading.Event()
    entered = {name: threading.Event() for name in runtime.queues}
    _block_writers(runtime, entered, release, monkeypatch)
    original_stop = runtime._put_stop

    def insert_stop(name: str) -> None:
        original_stop(name)
        if name == "B":
            release.set()

    monkeypatch.setattr(runtime, "_put_stop", insert_stop)
    runtime.start()
    emit(runtime, "audit.run", rule="R01")
    emit(
        runtime,
        "llm.io",
        system_prompt_version="v1",
        system_prompt="指示",
        messages=[],
        output="first",
    )
    try:
        assert all(event.wait(2) for event in entered.values())
        emit(runtime, "audit.run", rule="R02")
        emit(
            runtime,
            "llm.io",
            system_prompt_version="v1",
            system_prompt="指示",
            messages=[],
            output="discard",
        )
    finally:
        runtime.stop()
        release.set()
    events = read_lines(tmp_path / "2026-12-07" / "app.jsonl")
    assert events[-1]["event"] == "app.stop"
    assert events[-1]["dropped"] == {"A": 1, "B": 1}
    assert [event["rule"] for event in events if event["event"] == "audit.run"] == ["R01"]
    assert all(channel.unfinished_tasks == 0 for channel in runtime.queues.values())


def _block_writers(
    runtime: LogRuntime,
    entered: dict[str, threading.Event],
    release: threading.Event,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, writer in runtime.writers.items():
        original = writer.write

        def blocked(
            event: Snapshot, *, channel: str = name, write: Callable[[Snapshot], None] = original
        ) -> None:
            entered[channel].set()
            if not release.wait(2):
                raise TimeoutError("測試未釋放寫入")
            write(event)

        monkeypatch.setattr(writer, "write", blocked)


def test_json_encoding_failure_never_escapes_thread_and_next_event_is_written(
    tmp_path: Path,
) -> None:
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    try:
        emit(runtime, "audit.run", duration_ms=float("nan"))
        emit(runtime, "audit.run", rule="R02")
        runtime.queues["A"].join()
    finally:
        runtime.stop()

    assert "Traceback" not in runtime.options.stderr.getvalue()
    assert "error=ValueError" in runtime.options.stderr.getvalue()
    events = read_lines(tmp_path / "2026-12-07" / "app.jsonl")
    assert any(event.get("rule") == "R02" for event in events)
    assert events[-1]["dropped"] == {"A": 1}


def test_full_queue_preserves_unreported_drop_counts(tmp_path: Path) -> None:
    clock = Clock()
    runtime = make_runtime(tmp_path, clock, LOG_QUEUE_SIZE=1)
    emit(runtime, "audit.run", rule="R01")
    emit(runtime, "audit.run", rule="R02")
    clock.ticks = 60
    runtime.report_dropped()
    assert runtime.pending_dropped["A"] == 2
    runtime.queues["A"].get_nowait()
    runtime.queues["A"].task_done()
    clock.ticks = 120
    runtime.report_dropped()
    [report] = [runtime.queues["A"].get_nowait()]
    runtime.queues["A"].task_done()
    assert report["event"] == "log.dropped"
    assert report["dropped"] == {"A": 2}


async def test_app_start_contains_only_safe_settings_and_active_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    runtime = make_runtime(tmp_path, Clock())
    monkeypatch.setattr(main, "get_settings", lambda: runtime.settings)
    monkeypatch.setattr(main, "read_current_revision", AsyncMock(return_value="migration-head"))
    monkeypatch.setattr(
        main.llm_config_crud,
        "get_active",
        AsyncMock(
            return_value=SimpleNamespace(name="測試設定", model="test-model", api_key="sk-secret")
        ),
    )
    runtime.start()
    take_over_loggers(runtime)
    token = request_id_var.set("test-request")
    try:
        await main._log_start(session_factory)
        runtime.queues["A"].join()
    finally:
        request_id_var.reset(token)
        runtime.stop()
    [event] = [
        item
        for item in read_lines(tmp_path / "2026-12-07" / "app.jsonl")
        if item["event"] == "app.start"
    ]
    assert event["migration_revision"] == "migration-head"
    assert event["llm_config_name"] == "測試設定" and event["llm_model"] == "test-model"
    assert "LLM_KEY_ENCRYPTION_KEY" not in event["settings"]
    assert "DEMO_LOGIN_PASSWORD" not in event["settings"]
    assert "sk-secret" not in str(event)


def test_close_failure_does_not_escape_writer_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path, Clock())

    def fail_close() -> None:
        raise OSError("sk-secret")

    monkeypatch.setattr(runtime.writers["A"], "close", fail_close)
    runtime.start()
    emit(runtime, "audit.run", rule="R01")
    runtime.queues["A"].join()
    runtime.stop()

    assert "error=OSError" in runtime.options.stderr.getvalue()
    assert "sk-secret" not in runtime.options.stderr.getvalue()
    assert not any(thread.is_alive() for thread in runtime.threads)
