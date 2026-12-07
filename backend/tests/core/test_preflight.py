"""preflight 各失敗步驟的安全事件及 Alembic logger 約定。"""

import contextlib
import logging.config
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from alembic import context
from app import preflight
from app.core.config import BACKEND_ROOT, Settings, get_settings
from app.core.logging import shutdown_logging
from tests.core.logging_helpers import read_lines


@pytest.mark.parametrize("step", ["settings", "import", "migration"])
def test_preflight_failures_are_durable_safe_and_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    settings = get_settings().model_copy(
        update={"LOG_DIR": tmp_path, "DATA_DIR": tmp_path, "LOG_MIN_FREE_GB": 0}
    )
    monkeypatch.setattr(preflight, "get_settings", lambda: settings)
    monkeypatch.setattr(preflight, "_fallback_settings", lambda: settings)
    monkeypatch.setattr(preflight.importlib, "import_module", Mock())
    monkeypatch.setattr(preflight, "_upgrade", Mock())
    error = RuntimeError("sk-secret 病患識別資料")
    if step == "settings":
        monkeypatch.setattr(preflight, "get_settings", Mock(side_effect=error))
    elif step == "import":
        monkeypatch.setattr(preflight.importlib, "import_module", Mock(side_effect=error))
    else:

        def fail_migration(revisions: dict[str, str | None]) -> None:
            revisions.update(current_revision="old", target_revision="head")
            raise error

        monkeypatch.setattr(preflight, "_upgrade", fail_migration)

    result = preflight.main()

    entries = [item for path in tmp_path.rglob("app.jsonl") for item in read_lines(path)]
    [event] = [item for item in entries if item["event"] == "app.startup_failed"]
    assert result == 1 and event["step"] == step
    assert "RuntimeError" in event["error"]
    assert "sk-secret" not in str(entries) and "病患識別資料" not in str(entries)
    assert not any(item["event"] == "app.stop" for item in entries)
    if step == "migration":
        assert event["current_revision"] == "old" and event["target_revision"] == "head"


def test_invalid_real_settings_still_logs_in_env_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    monkeypatch.setenv("LOG_QUEUE_SIZE", "這不是數字 sk-secret")
    try:
        assert preflight.main() == 1
    finally:
        shutdown_logging(emit_stop=False)
        get_settings.cache_clear()

    [event] = [
        item
        for path in tmp_path.rglob("app.jsonl")
        for item in read_lines(path)
        if item["event"] == "app.startup_failed"
    ]
    assert event["step"] == "settings"
    assert "ValidationError" in event["error"]
    assert "sk-secret" not in str(event)


def test_preflight_success_order_and_logger_survives_alembic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings().model_copy(update={"LOG_DIR": tmp_path, "DATA_DIR": tmp_path})
    calls: list[str] = []
    monkeypatch.setattr(preflight, "get_settings", lambda: settings)
    monkeypatch.setattr(preflight.importlib, "import_module", lambda _: calls.append("import"))
    monkeypatch.setattr(preflight, "_upgrade", lambda _: calls.append("migration"))

    assert preflight.main() == 0
    assert calls == ["import", "migration"]
    config = preflight.migration_config()
    assert config.attributes["configure_logger"] is False
    assert config.config_file_name == str(BACKEND_ROOT / "alembic.ini")


@pytest.mark.parametrize("enabled", [False, True, None])
def test_alembic_env_only_configures_logger_when_enabled(
    monkeypatch: pytest.MonkeyPatch, enabled: bool | None
) -> None:
    attributes = {} if enabled is None else {"configure_logger": enabled}
    config = Mock(config_file_name="alembic.ini", attributes=attributes)
    configure_logger = Mock()
    monkeypatch.setattr(context, "config", config, raising=False)
    monkeypatch.setattr(context, "is_offline_mode", lambda: True)
    monkeypatch.setattr(context, "configure", Mock())
    monkeypatch.setattr(context, "begin_transaction", contextlib.nullcontext)
    monkeypatch.setattr(context, "run_migrations", Mock())
    monkeypatch.setattr(logging.config, "fileConfig", configure_logger)

    runpy.run_path(str(BACKEND_ROOT / "alembic/env.py"))

    assert configure_logger.call_count == (0 if enabled is False else 1)


@pytest.mark.parametrize(
    "field,value",
    [
        ("LOG_QUEUE_SIZE", 0),
        ("LOG_RETENTION_DAYS", 0),
        ("LOG_MAX_TOTAL_GB", 0),
        ("LOG_MIN_FREE_GB", -1),
    ],
)
def test_log_settings_reject_invalid_limits(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(**{field: value})
