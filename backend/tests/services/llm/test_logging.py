"""模型事件約定：每次嘗試、原始內容、錯誤狀態與串流中斷。"""

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from litellm import exceptions as litellm_errors
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import LLMConnectionError, LLMOutputError
from app.schemas.llm_structured import RuleOutput
from app.schemas.llm_system_prompt import LlmSystemPromptCreate
from app.services.llm import structured, system_prompt_service
from app.services.llm.chat_stream import ChatStream, StreamContext
from tests.core.logging_helpers import Clock, make_runtime, read_lines
from tests.services.llm.gateway_helpers import chunk, create_config, fake_stream
from tests.services.llm.test_structured import REQUEST, VALID_OUTPUT, _response


@pytest.mark.parametrize("outcome", ["ok", "format_invalid", "truncated", "error"])
async def test_attempt_events_and_io_have_only_approved_fields(
    outcome: str,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await create_config(session, api_key="secret-key-for-log-test", api_base="http://private.test")
    await system_prompt_service.save(
        session, LlmSystemPromptCreate(content="共用指示", base_version=None)
    )
    monkeypatch.setattr(structured.prompt_loader, "render_prompt", lambda *_args: "PROMPT")
    caplog.set_level(logging.INFO, logger="app")
    calls: list[dict[str, Any]] = []

    async def complete(**kwargs: Any) -> SimpleNamespace:
        calls.append(kwargs)
        if outcome == "error":
            raise litellm_errors.RateLimitError(
                "secret-key-for-log-test", llm_provider="ollama", model="llama3.2"
            )
        text = "not-json-private-value" if outcome == "format_invalid" else json.dumps(VALID_OUTPUT)
        return _response(text, "length" if outcome == "truncated" else "stop")

    monkeypatch.setattr(structured.litellm, "acompletion", complete)
    if outcome == "ok":
        await structured.complete_structured(session, REQUEST, RuleOutput)
    else:
        with pytest.raises(LLMConnectionError if outcome == "error" else LLMOutputError):
            await structured.complete_structured(session, REQUEST, RuleOutput)

    attempts = [r for r in caplog.records if getattr(r, "event", None) == "llm.attempt"]
    contents = [r for r in caplog.records if getattr(r, "event", None) == "llm.io"]
    assert len(attempts) == len(contents) == len(calls)
    assert [r.fields["attempt"] for r in attempts] == list(range(1, len(calls) + 1))
    assert all(r.fields["outcome"] == outcome for r in attempts)
    for record, call in zip(contents, calls, strict=True):
        _assert_io(record, call)
    _assert_outcome(outcome, attempts, contents)


def _assert_io(record: logging.LogRecord, call: dict[str, Any]) -> None:
    assert record.msg == "llm.io" and record.levelno == logging.INFO
    assert set(record.fields) == {
        "attempt",
        "system_prompt_version",
        "system_prompt",
        "messages",
        "output",
    }
    assert record.fields["system_prompt"] == "共用指示"
    assert record.fields["system_prompt_version"] == 1
    assert record.fields["messages"] == [m for m in call["messages"] if m["role"] != "system"]
    assert "secret-key-for-log-test" not in json.dumps(record.fields)
    assert "private.test" not in json.dumps(record.fields)
    assert "api_key" not in record.fields and "api_base" not in record.fields


def _assert_outcome(
    outcome: str, attempts: list[logging.LogRecord], contents: list[logging.LogRecord]
) -> None:
    if outcome == "error":
        assert contents[0].fields["output"] == ""
        assert attempts[0].fields["error_status"] == 429
        assert attempts[0].fields["error_type"] == "RateLimitError"
        assert attempts[0].exc_info is not None
    else:
        assert attempts[0].fields["prompt_tokens"] == 11
        assert attempts[0].fields["completion_tokens"] == 7
        assert attempts[0].fields["finish_reason"] == (
            "length" if outcome == "truncated" else "stop"
        )
    if outcome == "format_invalid":
        assert attempts[0].fields["format_errors"] == ["根層：json_invalid"]
        assert "not-json-private-value" not in json.dumps(attempts[0].fields)
        assert len(contents[0].fields["messages"]) == 1
        assert len(contents[1].fields["messages"]) == 3
        assert len(contents[2].fields["messages"]) == 5


async def test_retry_logs_original_output_then_success_without_system_message(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await create_config(session)
    monkeypatch.setattr(structured.prompt_loader, "render_prompt", lambda *_args: "PROMPT")
    outputs = iter(['{"verdict":"PRIVATE-INVALID"}', json.dumps(VALID_OUTPUT)])

    async def complete(**_kwargs: Any) -> SimpleNamespace:
        return _response(next(outputs))

    monkeypatch.setattr(structured.litellm, "acompletion", complete)
    caplog.set_level(logging.INFO, logger="app")
    await structured.complete_structured(session, REQUEST, RuleOutput)

    attempts = [r for r in caplog.records if getattr(r, "event", None) == "llm.attempt"]
    contents = [r for r in caplog.records if getattr(r, "event", None) == "llm.io"]
    assert [r.fields["outcome"] for r in attempts] == ["format_invalid", "ok"]
    assert "PRIVATE-INVALID" not in json.dumps(attempts[0].fields)
    assert "verdict：literal_error" in attempts[0].fields["format_errors"]
    assert all("system_prompt" not in r.fields for r in contents)
    assert contents[1].fields["messages"][1]["content"] == contents[0].fields["output"]


@pytest.mark.parametrize("has_status", [True, False])
async def test_stream_error_reports_received_chars_and_safe_error_event(
    has_status: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = RuntimeError("secret-exception-content")
    if has_status:
        error.status_code = 503  # type: ignore[attr-defined]
    context = StreamContext(
        uuid.uuid4(), "test", None, time.perf_counter(), (RuntimeError,), lambda _exc: "串流失敗"
    )
    stream = ChatStream(fake_stream(chunk("你好"), chunk("abc"), error=error), context)
    caplog.set_level(logging.INFO, logger="app")

    events = [event async for event in stream]

    assert [event.type for event in events] == ["delta", "delta", "error"]
    (record,) = [r for r in caplog.records if getattr(r, "event", None) == "llm.stream_error"]
    assert record.fields["received_chars"] == 5
    assert record.fields["config_id"] == str(context.config_id)
    assert record.fields["error_type"] == "RuntimeError"
    assert ("error_status" in record.fields) == has_status
    assert record.exc_info is not None
    assert "secret-exception-content" not in json.dumps(record.fields)
    assert any(getattr(r, "fields", {}).get("where") == "chat_stream.relay" for r in caplog.records)


async def test_unexpected_model_error_omits_unavailable_status(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await create_config(session)
    monkeypatch.setattr(structured.prompt_loader, "render_prompt", lambda *_args: "PROMPT")

    async def complete(**_kwargs: Any) -> None:
        raise RuntimeError("private-error-content")

    monkeypatch.setattr(structured.litellm, "acompletion", complete)
    caplog.set_level(logging.INFO, logger="app")
    with pytest.raises(RuntimeError):
        await structured.complete_structured(session, REQUEST, RuleOutput)

    (attempt,) = [r for r in caplog.records if getattr(r, "event", None) == "llm.attempt"]
    (content,) = [r for r in caplog.records if getattr(r, "event", None) == "llm.io"]
    assert attempt.fields["outcome"] == "error"
    assert attempt.fields["error_type"] == "RuntimeError"
    assert "error_status" not in attempt.fields
    assert "private-error-content" not in json.dumps(attempt.fields)
    assert content.fields["output"] == ""
    assert len(content.fields["messages"]) == 1


async def test_stream_close_failure_is_logged_without_changing_completion(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class BrokenClose:
        def __aiter__(self) -> Any:
            return fake_stream(chunk("你好"))

        async def aclose(self) -> None:
            raise RuntimeError("private-close-error")

    context = StreamContext(
        uuid.uuid4(), "test", None, time.perf_counter(), (RuntimeError,), lambda _exc: "串流失敗"
    )
    caplog.set_level(logging.INFO, logger="app")
    events = [event async for event in ChatStream(BrokenClose(), context)]

    assert [event.type for event in events] == ["delta", "done"]
    (record,) = [r for r in caplog.records if getattr(r, "event", None) == "error"]
    assert record.fields == {"where": "chat_stream.close"}
    assert record.exc_info is not None


@pytest.mark.parametrize("with_system_prompt", [True, False])
async def test_real_model_call_writes_llm_jsonl_end_to_end(
    with_system_prompt: bool,
    tmp_path: Path,
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """埋點與寫檔一起跑：真實的版本號型別（整數）、沒有 system prompt 時都要寫進 llm.jsonl。"""
    await create_config(session, api_key="secret-key-for-log-test", api_base="http://private.test")
    if with_system_prompt:
        await system_prompt_service.save(
            session, LlmSystemPromptCreate(content="共用指示", base_version=None)
        )
    monkeypatch.setattr(structured.prompt_loader, "render_prompt", lambda *_args: "PROMPT")

    async def complete(**_kwargs: Any) -> SimpleNamespace:
        return _response(json.dumps(VALID_OUTPUT), "stop")

    monkeypatch.setattr(structured.litellm, "acompletion", complete)
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    app_logger = logging.getLogger("app")
    monkeypatch.setattr(app_logger, "level", logging.INFO)
    app_logger.addHandler(runtime.handler)
    try:
        await structured.complete_structured(session, REQUEST, RuleOutput)
        await structured.complete_structured(session, REQUEST, RuleOutput)
    finally:
        app_logger.removeHandler(runtime.handler)
        runtime.stop()

    assert dict(runtime.dropped) == {}
    _assert_llm_file(tmp_path / "2026-12-07" / "llm.jsonl", with_system_prompt=with_system_prompt)


def _assert_llm_file(path: Path, *, with_system_prompt: bool) -> None:
    lines = read_lines(path)
    ios = [line for line in lines if line["event"] == "llm.io"]
    prompts = [line for line in lines if line["event"] == "llm.system_prompt"]
    assert len(ios) == 2
    assert all(line["output"] and "system_prompt" not in line for line in ios)
    if with_system_prompt:
        assert [p["content"] for p in prompts] == ["共用指示"]  # 同一版本每檔只記一次
        assert prompts[0]["system_prompt_version"] == ios[0]["system_prompt_version"] == 1
    else:
        assert prompts == []
    assert "secret-key-for-log-test" not in path.read_text()


async def test_attempt_duration_excludes_queue_wait(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """並行上限被占住時，等待時間記在 queue_ms，duration_ms 只算模型呼叫。"""
    await create_config(session)
    monkeypatch.setattr(structured.prompt_loader, "render_prompt", lambda *_args: "PROMPT")
    settings = structured.get_settings().model_copy(update={"LLM_MAX_CONCURRENCY": 1})
    monkeypatch.setattr(structured, "get_settings", lambda: settings)
    queue_seconds, model_seconds = 0.3, 0.05

    async def complete(**_kwargs: Any) -> SimpleNamespace:
        await asyncio.sleep(model_seconds)
        return _response(json.dumps(VALID_OUTPUT))

    monkeypatch.setattr(structured.litellm, "acompletion", complete)
    caplog.set_level(logging.INFO, logger="app")

    gate = structured._GATE.for_running_loop(1)
    await gate.acquire()  # 模擬另一個稽核正占著唯一的名額
    task = asyncio.create_task(structured.complete_structured(session, REQUEST, RuleOutput))
    await asyncio.sleep(queue_seconds)
    gate.release()
    await task

    (attempt,) = [r for r in caplog.records if getattr(r, "event", None) == "llm.attempt"]
    queue_ms, duration_ms = attempt.fields["queue_ms"], attempt.fields["duration_ms"]
    assert queue_ms >= queue_seconds * 1000 * 0.8
    assert model_seconds * 1000 * 0.8 <= duration_ms < queue_seconds * 1000 * 0.8
