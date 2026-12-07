"""安全快照、第三方 logger 與安全失敗輸出的契約測試。"""

import io
import json
import logging
from datetime import date
from pathlib import Path
from uuid import UUID

import pytest

from app.core.enums import AuditRunStatus, Verdict
from app.core.log_context import audit_id_var, batch_id_var, request_id_var
from app.core.logging import encode_event, snapshot_record, take_over_loggers
from tests.core.logging_helpers import Clock, emit, make_runtime, read_lines, record

SECRET = "病患識別資料 sk-sensitive-secret"


def test_domain_scalar_types_are_serialized_without_arbitrary_object_strings() -> None:
    event = snapshot_record(
        record(
            "audit.run",
            patient_key=UUID(int=1),
            business_date=date(2026, 12, 7),
            status=AuditRunStatus.COMPLETED,
            verdict=Verdict.PASS,
        )
    )

    decoded = json.loads(encode_event(event))
    assert decoded["patient_key"] == "00000000-0000-0000-0000-000000000001"
    assert decoded["business_date"] == "2026-12-07"
    assert decoded["status"] == "COMPLETED" and decoded["verdict"] == "PASS"
    with pytest.raises(TypeError):
        snapshot_record(record("audit.run", status=object()))


def _error() -> RuntimeError:
    try:
        try:
            raise ValueError(SECRET)
        except ValueError as cause:
            raise RuntimeError(SECRET) from cause
    except RuntimeError as exc:
        return exc


def test_whitelist_context_and_deeply_immutable_snapshot() -> None:
    tokens = [
        variable.set(value)
        for variable, value in (
            (request_id_var, "request"),
            (batch_id_var, "batch"),
            (audit_id_var, "audit"),
        )
    ]
    fields = {"rule": "R02", "format_errors": ["verdict:type"], "api_key": SECRET}
    item = record("llm.attempt", **fields)
    error = _error()
    item.exc_info = (type(error), error, error.__traceback__)
    try:
        event = snapshot_record(item)
    finally:
        for variable, token in zip(
            (request_id_var, batch_id_var, audit_id_var), tokens, strict=True
        ):
            variable.reset(token)
    fields["format_errors"].append(SECRET)

    text = encode_event(event)
    assert SECRET not in text
    assert event["request_id"] == "request"
    assert event["batch_id"] == "batch"
    assert event["audit_id"] == "audit"
    assert "RuntimeError" in event["error"] and "ValueError" in event["error"]
    assert "test_logging_snapshot.py:" in event["error"]
    assert "raise RuntimeError" not in text
    assert event["format_errors"] == ("verdict:type",)
    assert event["ts"].endswith("+08:00")
    with pytest.raises(TypeError):
        event["rule"] = "R01"


def test_project_fallback_formats_message_but_third_party_never_formats() -> None:
    item = record("unused")
    del item.event
    item.msg, item.args = "patient_key=%s", ("opaque-key",)
    assert snapshot_record(item)["message"] == "patient_key=opaque-key"
    item.name = "asyncio"
    item.msg, item.args = "failed: %s", (SECRET,)
    item.event, item.fields = "llm.io", {"output": SECRET}

    event = snapshot_record(item)

    assert event["event"] == "third_party"
    assert event["message_template"] == "failed: %s"
    assert SECRET not in encode_event(event)


@pytest.mark.parametrize(
    "name",
    [
        "uvicorn.error",
        "uvicorn",
        "LiteLLM",
        "LiteLLM Router",
        "LiteLLM Proxy",
        "asyncio",
    ],
)
def test_third_party_handlers_are_taken_over_without_sensitive_output(
    tmp_path: Path, name: str
) -> None:
    runtime = make_runtime(tmp_path, Clock())
    own_stream = io.StringIO()
    logger = logging.getLogger(name)
    logger.handlers = [logging.StreamHandler(own_stream)]
    logger.propagate, logger.disabled = False, True
    runtime.start()
    take_over_loggers(runtime)
    error = _error()
    try:
        logger.error("upstream failed: %s", SECRET, exc_info=error)
    finally:
        runtime.stop()

    text = runtime.options.stdout.getvalue()
    disk = (tmp_path / "2026-12-07" / "app.jsonl").read_text()
    assert own_stream.getvalue() == ""
    assert SECRET not in text + disk
    assert "ValueError" in text and "test_logging_snapshot.py:" in text
    assert "upstream failed: %s" in text
    assert logger.handlers == [] and logger.propagate and not logger.disabled


def test_uvicorn_access_log_stays_disabled(tmp_path: Path) -> None:
    """uvicorn 的 access log 記完整網址（含 query），由 http.request 取代，接管後仍關閉。"""
    runtime = make_runtime(tmp_path, Clock())
    logger = logging.getLogger("uvicorn.access")
    logger.disabled = False
    runtime.start()
    take_over_loggers(runtime)
    try:
        logger.info(
            '%s - "%s %s HTTP/%s" %d', "127.0.0.1", "GET", "/api/v1/x?token=" + SECRET, "1.1", 200
        )
    finally:
        runtime.stop()

    assert logger.disabled
    assert "uvicorn.access" not in runtime.options.stdout.getvalue()


def test_formatter_failure_is_safe_and_rate_limited(tmp_path: Path) -> None:
    clock = Clock()
    runtime = make_runtime(tmp_path, clock)
    item = record("unused")
    del item.event
    item.msg, item.args = "%d", (SECRET,)
    runtime.handler.handle(item)
    runtime.handler.handle(item)
    clock.ticks = 60
    runtime.handler.handle(item)

    assert runtime.options.stderr.getvalue().splitlines() == [
        "log 寫入失敗：handler=snapshot、error=TypeError",
        "log 寫入失敗：handler=snapshot、error=TypeError",
    ]
    assert runtime.dropped == {"A": 3}
    assert SECRET not in runtime.options.stderr.getvalue()


def test_file_failure_does_not_stop_stdout_or_service(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("這是檔案，無法建立子目錄")
    runtime = make_runtime(blocked, Clock())
    runtime.start()
    try:
        emit(runtime, "error", where="test.one")
        emit(runtime, "error", where="test.two")
        runtime.queues["A"].join()
    finally:
        runtime.stop()

    lines = [json.loads(line) for line in runtime.options.stdout.getvalue().splitlines()]
    assert [event["where"] for event in lines if event["event"] == "error"] == [
        "test.one",
        "test.two",
    ]
    assert "error=FileExistsError" in runtime.options.stderr.getvalue()
    assert "Traceback" not in runtime.options.stderr.getvalue()
    assert runtime.dropped["A"] >= 2


def test_settings_and_messages_have_nested_allowlists(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    try:
        emit(runtime, "app.start", settings={"LOG_QUEUE_SIZE": 1, "DEMO_LOGIN_PASSWORD": SECRET})
        emit(
            runtime,
            "llm.io",
            system_prompt_version="v1",
            system_prompt="安全指示",
            messages=[
                {"role": "system", "content": "不應重複記錄"},
                {"role": "user", "content": "輸入", "api_key": SECRET},
            ],
            output="輸出",
            api_base=SECRET,
        )
        for channel in runtime.queues.values():
            channel.join()
    finally:
        runtime.stop()

    assert SECRET not in "".join(path.read_text() for path in tmp_path.rglob("*.jsonl"))
    [io_event] = [
        item
        for item in read_lines(tmp_path / "2026-12-07" / "llm.jsonl")
        if item["event"] == "llm.io"
    ]
    assert io_event["messages"] == [{"role": "user", "content": "輸入"}]
    assert "system_prompt" not in io_event
