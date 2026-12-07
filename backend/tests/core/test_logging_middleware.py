"""最外層 ASGI 追蹤、HTTP 狀態及串流完成／中斷測試。"""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from starlette.responses import Response, StreamingResponse
from starlette.types import Message, Scope, Send

from app.core.log_context import request_id_var
from app.core.logging import take_over_loggers
from app.main import LoggedFastAPI, _handle_unexpected_error, _route_template
from tests.core.logging_helpers import Clock, make_runtime, read_lines


async def _patient(request: Request) -> dict[str, str]:
    return {"request_id": request.state.request_id}


async def _fail() -> None:
    raise ValueError("sk-secret 不應出現在紀錄")


async def _skip(request: Request) -> Response:
    request.state.skip_access_log = True
    return Response(status_code=429)


@pytest.mark.parametrize(
    "case",
    [
        ("/api/patients/opaque-key?token=sk-secret", "GET", 200, "/api/patients/{patient_key}"),
        ("/api/missing?password=sk-secret", "GET", 404, "unmatched"),
        ("/api/patients/opaque-key", "DELETE", 405, "/api/patients/{patient_key}"),
        ("/api/fail", "GET", 500, "/api/fail"),
    ],
)
async def test_http_route_status_context_and_no_query(
    tmp_path: Path, case: tuple[str, str, int, str]
) -> None:
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    take_over_loggers(runtime)
    app = LoggedFastAPI()
    path, method, status, route = case
    app.add_api_route("/api/patients/{patient_key}", _patient, methods=["GET"])
    app.add_api_route("/api/fail", _fail)
    observed: list[str] = []

    async def handle_error(request: Request, error: Exception) -> Response:
        assert request.state.request_id == request_id_var.get()
        observed.append(request.state.request_id)
        return await _handle_unexpected_error(request, error)

    app.add_exception_handler(Exception, handle_error)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            response = await client.request(method, path)
        runtime.queues["A"].join()
    finally:
        runtime.stop()
    [event] = [
        item
        for item in read_lines(tmp_path / "2026-12-07" / "app.jsonl")
        if item["event"] == "http.request"
    ]
    assert response.status_code == event["status"] == status
    assert event["route"] == route and event["request_id"]
    assert event["client_aborted"] is False
    assert "sk-secret" not in runtime.options.stdout.getvalue()
    assert request_id_var.get() is None
    if status == 500:
        assert observed == [event["request_id"]]


async def test_skip_access_log_flag_and_non_api_paths(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    take_over_loggers(runtime)
    app = LoggedFastAPI()
    app.add_api_route("/api/client-errors", _skip, methods=["POST"])
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post("/api/client-errors")).status_code == 429
            await client.get("/docs")
        runtime.queues["A"].join()
    finally:
        runtime.stop()

    assert '"event": "http.request"' not in runtime.options.stdout.getvalue()


def _scope() -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "method": "GET",
        "path": "/api/stream",
        "raw_path": b"/api/stream",
        "query_string": b"",
        "headers": [],
        "scheme": "http",
        "server": ("test", 80),
        "client": ("test", 123),
        "root_path": "",
        "http_version": "1.1",
    }


async def _receive() -> Message:
    return {"type": "http.request", "body": b"", "more_body": False}


def _stream_handlers(
    outcome: str, reached: asyncio.Event, release: asyncio.Event
) -> tuple[Callable[[], Awaitable[StreamingResponse]], Send]:
    async def body() -> AsyncIterator[str]:
        yield "data: first\n\n"
        reached.set()
        await release.wait()
        if outcome == "error":
            raise RuntimeError("sk-secret")
        yield "data: last\n\n"

    async def stream() -> StreamingResponse:
        return StreamingResponse(body(), media_type="text/event-stream")

    async def send(message: Message) -> None:
        if outcome == "disconnect" and message["type"] == "http.response.body" and reached.is_set():
            raise OSError("sk-secret")

    return stream, send


@pytest.mark.parametrize("outcome", ["completed", "error", "disconnect", "cancelled"])
async def test_stream_logs_after_body_finished_or_aborted(tmp_path: Path, outcome: str) -> None:
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    take_over_loggers(runtime)
    app = LoggedFastAPI()
    reached = asyncio.Event()
    release = asyncio.Event()

    stream, send = _stream_handlers(outcome, reached, release)

    app.add_api_route("/api/stream", stream)
    app.add_exception_handler(Exception, _handle_unexpected_error)
    task = asyncio.create_task(app(_scope(), _receive, send))
    try:
        await asyncio.wait_for(reached.wait(), timeout=2)
        assert '"event": "http.request"' not in runtime.options.stdout.getvalue()
        if outcome == "cancelled":
            task.cancel()
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        runtime.queues["A"].join()
    finally:
        runtime.stop()
    [event] = [
        item
        for item in read_lines(tmp_path / "2026-12-07" / "app.jsonl")
        if item["event"] == "http.request"
    ]
    assert event["status"] == 200
    assert event["stream_outcome"] == ("completed" if outcome == "completed" else "aborted")
    assert event["client_aborted"] == (outcome in {"disconnect", "cancelled"})
    assert "sk-secret" not in runtime.options.stdout.getvalue()
    assert request_id_var.get() is None


@pytest.mark.parametrize(
    ("route_path", "expected"),
    [
        ("/wards", "/api/v1/wards"),
        ("/patients/{patient_key}/audits", "/api/v1/patients/{patient_key}/audits"),
        ("/api/patients/{patient_key}", "/api/patients/{patient_key}"),
    ],
)
def test_route_template_adds_api_prefix_for_included_routers(
    route_path: str, expected: str
) -> None:
    """FastAPI 子路由的 route.path 只有相對路徑；紀錄補上 /api/v1。"""
    assert _route_template(SimpleNamespace(path=route_path)) == expected
    assert _route_template(None) == "unmatched"


_NGINX_ID = "0123456789abcdef0123456789abcdef"


async def _call_with_raw_headers(
    app: LoggedFastAPI, headers: list[tuple[bytes, bytes]]
) -> dict[str, str]:
    """httpx 不允許含換行的標頭值，改以 ASGI scope 直接帶入原始標頭。"""
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/patients/k",
        "raw_path": b"/api/patients/k",
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    body = b""

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        nonlocal body
        if message["type"] == "http.response.body":
            body += message.get("body", b"")

    await app(scope, receive, send)
    result: dict[str, str] = json.loads(body)
    return result


@pytest.mark.parametrize(
    ("header", "reused"),
    [
        (_NGINX_ID, True),
        ("123e4567-e89b-12d3-a456-426614174000", True),
        (None, False),
        (_NGINX_ID[:-1], False),
        (_NGINX_ID + "0", False),
        ("g" * 32, False),
        (_NGINX_ID.upper(), False),
        ("abc def", False),
        (_NGINX_ID + "\r\nX-Evil: 1", False),
        ("x" * 5000, False),
    ],
)
async def test_incoming_request_id_header_validated(
    tmp_path: Path, header: str | None, reused: bool
) -> None:
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    take_over_loggers(runtime)
    app = LoggedFastAPI()
    app.add_api_route("/api/patients/{patient_key}", _patient, methods=["GET"])
    raw = [(b"x-request-id", header.encode("latin-1"))] if header is not None else []
    try:
        response = await _call_with_raw_headers(app, raw)
        runtime.queues["A"].join()
    finally:
        runtime.stop()
    [event] = [
        item
        for item in read_lines(tmp_path / "2026-12-07" / "app.jsonl")
        if item["event"] == "http.request"
    ]
    assert event["request_id"] == response["request_id"]
    if reused:
        assert event["request_id"] == header
    else:
        assert event["request_id"] != header
        assert len(event["request_id"]) == 36 and event["request_id"].count("-") == 4
