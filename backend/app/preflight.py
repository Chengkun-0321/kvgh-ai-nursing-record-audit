"""容器啟動檢查：設定、匯入、migration，失敗時只留下安全摘要。"""

import asyncio
import importlib
import logging
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from pydantic_settings import BaseSettings
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.core.config import BACKEND_ROOT, DATA_DIR, Settings, get_settings
from app.core.logging import configure_logging, log_event, shutdown_logging


class _FallbackLocation(BaseSettings):
    """主設定驗證失敗時，僅讀取紀錄位置，其他值使用安全預設。"""

    model_config = Settings.model_config
    LOG_DIR: Path = DATA_DIR / "logs"


def _fallback_settings() -> Settings:
    try:
        location = _FallbackLocation().LOG_DIR
    except Exception:
        location = DATA_DIR / "logs"
    return Settings.model_construct(LOG_DIR=location)


def migration_config() -> Config:
    """使用絕對路徑並禁止 Alembic 重設既有安全 logger。"""
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.attributes["configure_logger"] = False
    return config


def _connection_revision(connection: Connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


async def read_current_revision(settings: Settings) -> str | None:
    """透過 Alembic API 取得目前版本，不自行執行 SQL。"""
    engine = create_async_engine(settings.DATABASE_URL)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(_connection_revision)
    finally:
        await engine.dispose()


def _upgrade(revisions: dict[str, str | None]) -> None:
    config = migration_config()
    revisions["target_revision"] = ScriptDirectory.from_config(config).get_current_head()
    revisions["current_revision"] = asyncio.run(read_current_revision(get_settings()))
    command.upgrade(config, "head")


def main() -> int:
    """依序檢查；任何一步失敗皆排空紀錄並回傳非零狀態。"""
    step = "settings"
    revisions: dict[str, str | None] = {"current_revision": None, "target_revision": None}
    configured = False
    try:
        settings = get_settings()
        configure_logging(settings)
        configured = True
        step = "import"
        importlib.import_module("app.main")
        step = "migration"
        settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _upgrade(revisions)
        return 0
    except Exception as exc:
        if not configured:
            configure_logging(_fallback_settings())
        log_event("app.startup_failed", level=logging.ERROR, exc_info=exc, step=step, **revisions)
        return 1
    finally:
        shutdown_logging(emit_stop=False)


if __name__ == "__main__":
    raise SystemExit(main())
