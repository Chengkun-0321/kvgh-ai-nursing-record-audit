"""瀏覽器錯誤清理與限流；所有輸入皆為虛構內容。"""

import logging
from collections.abc import AsyncIterator

import pytest

from app.core.config import get_settings
from app.schemas.client_error import ClientErrorCreate, ClientErrorFrame
from app.services import client_errors


def _payload(**changes: object) -> ClientErrorCreate:
    return ClientErrorCreate.model_validate(
        {"name": "Error", "message": "畫面失敗", "route": "/test", "source": "boundary", **changes}
    )


def test_records_contract_fields_after_redacting_secrets(caplog: pytest.LogCaptureFixture) -> None:
    payload = _payload(
        message=(
            "TOKEN=alpha key=beta password='my password' secret=delta "
            'Bearer epsilon https://user:pass@example.test/a "password=quoted"'
        ),
        route="/test?token=hidden#hash",
        frames=[ClientErrorFrame(file="https://example.test/a.js?key=hidden#hash", line=12)],
    )

    with caplog.at_level(logging.ERROR, logger=client_errors.__name__):
        client_errors.record_client_error(payload)

    [record] = caplog.records
    assert record.msg == record.event == "frontend.error"
    assert record.args == ()
    fields = record.fields
    for secret in ("alpha", "beta", "my password", "delta", "epsilon", "user:pass", "quoted"):
        assert secret not in fields["message"]
    assert fields["route"] == "/test"
    assert fields["frames"] == [{"file": "https://example.test/a.js", "line": 12}]
    assert fields["source"] == "boundary"
    assert set(fields) == {"name", "message", "route", "digest", "frames", "source"}


def test_utf8_limits_apply_to_every_string_without_splitting_characters(
    caplog: pytest.LogCaptureFixture,
) -> None:
    text = "護" * 400
    payload = _payload(
        name=text,
        message=text,
        route="/" + text,
        digest=text,
        frames=[ClientErrorFrame(file=text, line=1)],
    )

    client_errors.record_client_error(payload)

    fields = caplog.records[-1].fields
    assert fields["message"] == "護" * 341
    assert fields["name"] == fields["digest"] == "護" * 85
    assert fields["route"] == "/" + "護" * 85
    assert fields["frames"][0]["file"] == "護" * 85
    for key in ("name", "route", "digest"):
        assert len(fields[key].encode("utf-8")) <= 256
    assert len(fields["message"].encode("utf-8")) <= 1024


def test_secret_crossing_truncation_boundary_is_redacted(caplog: pytest.LogCaptureFixture) -> None:
    client_errors.record_client_error(_payload(message="x" * 1010 + " token=" + "private" * 10))

    assert "private" not in caplog.records[-1].fields["message"]


def test_fixed_windows_aggregate_both_drop_reasons_and_reset(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = [120.0]
    monkeypatch.setattr(client_errors, "monotonic", lambda: now[0])
    monkeypatch.setattr(get_settings(), "CLIENT_ERROR_MAX_PER_MINUTE", 1)
    limiter = client_errors.ClientErrorLimiter()
    limiter.reserve()

    with pytest.raises(client_errors.ClientErrorRejectedError) as exc:
        limiter.reserve()
    assert exc.value.status_code == 429
    limiter.drop("too_large")
    limiter.drop("too_large")
    assert caplog.records == []
    now[0] = 180
    with caplog.at_level(logging.WARNING, logger=client_errors.__name__):
        limiter.reserve()
    limiter.drop("too_large")

    assert [record.event for record in caplog.records] == ["frontend.error_dropped"] * 2
    assert [record.fields for record in caplog.records] == [
        {"count": 1, "reason": "rate_limited"},
        {"count": 2, "reason": "too_large"},
    ]


async def test_size_limit_stops_consuming_chunks_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client_errors, "_limiter", client_errors.ClientErrorLimiter())

    async def chunks() -> AsyncIterator[bytes]:
        yield b"x" * 4096
        yield b"x"
        pytest.fail("超額後不得繼續讀取串流")

    with pytest.raises(client_errors.ClientErrorRejectedError) as exc:
        await client_errors.read_report_body(chunks())

    assert exc.value.status_code == 413


def test_message_urls_lose_query_and_hash_on_server_side() -> None:
    """不信任前端：訊息內嵌的網址在後端再去一次 query 與 hash。"""
    assert (
        client_errors._strip_embedded_url_suffix(
            "boom at https://h/a.js?v=3#x and /patients/p1?tab=2 then //cdn/b.js?y"
        )
        == "boom at https://h/a.js and /patients/p1 then //cdn/b.js"
    )
