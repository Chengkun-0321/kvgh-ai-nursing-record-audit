"""瀏覽器錯誤 API 的串流防護、驗證與事件契約。"""

import json
import logging
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.types import Receive, Scope, Send

from app.core.config import get_settings
from app.main import app
from app.services import client_errors

URL = "/api/v1/client-errors"
PAYLOAD = {"name": "TypeError", "message": "虛構錯誤", "route": "/test", "source": "window"}


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [120.0]
    monkeypatch.setattr(client_errors, "monotonic", lambda: now[0])
    monkeypatch.setattr(client_errors, "_limiter", client_errors.ClientErrorLimiter())
    return now


@pytest.fixture
def access_flags() -> list[bool]:
    return []


@pytest.fixture
async def error_client(clock: list[float], access_flags: list[bool]) -> AsyncIterator[AsyncClient]:
    async def observed_app(scope: Scope, receive: Receive, send: Send) -> None:
        await app(scope, receive, send)
        access_flags.append(scope.get("state", {}).get("skip_access_log", False))

    async with AsyncClient(
        transport=ASGITransport(app=observed_app), base_url="http://test"
    ) as http:
        yield http


async def test_anonymous_report_returns_empty_204_and_contract_event(
    error_client: AsyncClient, caplog: pytest.LogCaptureFixture, access_flags: list[bool]
) -> None:
    response = await error_client.post(URL, json=PAYLOAD)

    assert response.status_code == 204
    assert response.content == b""
    [record] = [record for record in caplog.records if hasattr(record, "event")]
    assert record.event == record.msg == "frontend.error"
    assert record.fields == {**PAYLOAD, "digest": None, "frames": []}
    assert access_flags == [False]


@pytest.mark.parametrize("chunked", [False, True])
async def test_oversized_body_skips_access_log_and_counts_only_on_window_rollover(
    error_client: AsyncClient,
    *,
    chunked: bool,
    caplog: pytest.LogCaptureFixture,
    access_flags: list[bool],
    clock: list[float],
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"x" * 2048
        yield b"x" * 2049

    response = await error_client.post(URL, content=chunks() if chunked else b"x" * 4097)

    assert response.status_code == 413
    if chunked:
        assert "content-length" not in response.request.headers
        assert response.request.headers["transfer-encoding"] == "chunked"
    assert access_flags == [True]
    assert not [record for record in caplog.records if hasattr(record, "event")]
    clock[0] = 180
    with caplog.at_level(logging.WARNING, logger=client_errors.__name__):
        await error_client.post(URL, json=PAYLOAD)
    dropped = [
        record for record in caplog.records if getattr(record, "event", "").endswith("dropped")
    ]
    assert [record.fields for record in dropped] == [{"count": 1, "reason": "too_large"}]


async def test_exactly_4096_bytes_is_accepted(error_client: AsyncClient) -> None:
    body = json.dumps(PAYLOAD).encode()

    response = await error_client.post(
        URL, content=b" " * (4096 - len(body)) + body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 204


async def test_rate_limit_is_global_and_does_not_log_each_rejected_request(
    error_client: AsyncClient,
    *,
    clock: list[float],
    access_flags: list[bool],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(get_settings(), "CLIENT_ERROR_MAX_PER_MINUTE", 1)
    await error_client.post(URL, json=PAYLOAD)
    caplog.clear()

    responses = [
        await error_client.post(URL, json={**PAYLOAD, "route": f"/other/{i}"}) for i in range(3)
    ]

    assert [response.status_code for response in responses] == [429] * 3
    assert access_flags == [False, True, True, True]
    assert not [record for record in caplog.records if hasattr(record, "event")]
    clock[0] = 180
    with caplog.at_level(logging.WARNING, logger=client_errors.__name__):
        response = await error_client.post(URL, json=PAYLOAD)
    assert response.status_code == 204
    assert [
        (record.event, record.fields) for record in caplog.records if hasattr(record, "event")
    ] == [
        ("frontend.error_dropped", {"count": 3, "reason": "rate_limited"}),
        ("frontend.error", {**PAYLOAD, "digest": None, "frames": []}),
    ]


@pytest.mark.parametrize(
    "body",
    [
        b"{",
        b"[]",
        b"null",
        b"{}",
        json.dumps({**PAYLOAD, "name": 3}).encode(),
        json.dumps({**PAYLOAD, "source": "invalid"}).encode(),
        json.dumps({**PAYLOAD, "digest": 3}).encode(),
        json.dumps({**PAYLOAD, "frames": [{"file": "a", "line": 1}] * 6}).encode(),
        json.dumps({**PAYLOAD, "frames": [{"file": "a", "line": "1"}]}).encode(),
        json.dumps({**PAYLOAD, "frames": [{"file": "a", "line": -1}]}).encode(),
        json.dumps({**PAYLOAD, "extra": "private"}).encode(),
    ],
)
async def test_invalid_json_or_fields_returns_422_without_error_event(
    error_client: AsyncClient,
    body: bytes,
    caplog: pytest.LogCaptureFixture,
    access_flags: list[bool],
) -> None:
    response = await error_client.post(
        URL, content=body, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 422
    assert access_flags == [False]
    assert not [record for record in caplog.records if hasattr(record, "event")]


def test_openapi_declares_body_and_responses() -> None:
    operation = app.openapi()["paths"][URL]["post"]

    assert operation["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ClientErrorCreate"
    }
    assert set(operation["responses"]) == {"204", "413", "422", "429"}
