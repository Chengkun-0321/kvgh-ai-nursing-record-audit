"""唯讀診斷入口：`python -m app.diagnostics` 將摘要或安全錯誤 JSON 寫至 stdout。"""

import asyncio
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Final

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.crud.diagnostics import read_summary
from app.services.audit.clock import taipei_today

SQLITE_TIMEOUT_SECONDS: Final = 1


def _readonly_url(database_url: str) -> URL:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        return url
    if not url.database or url.database == ":memory:":
        raise ValueError("診斷只支援已存在的 SQLite 檔案")
    path = Path(url.database).resolve()
    return url.set(database=path.as_uri(), query={"mode": "ro", "uri": "true"})


async def collect_summary(database_url: str) -> dict[str, object]:
    """以獨立唯讀連線收集摘要，不建立 DB、不執行 migration。"""
    url = _readonly_url(database_url)
    options = {"timeout": SQLITE_TIMEOUT_SECONDS} if url.get_backend_name() == "sqlite" else {}
    engine = create_async_engine(url, connect_args=options)
    try:
        async with engine.connect() as connection:
            if url.get_backend_name() == "postgresql":
                await connection.execution_options(
                    isolation_level="SERIALIZABLE", postgresql_readonly=True
                )
            async with connection.begin():
                return await read_summary(connection, taipei_today())
    finally:
        await engine.dispose()


def _json_default(value: object) -> str:
    if isinstance(value, date | datetime):
        return value.isoformat()
    return str(value)


def main() -> int:
    """輸出單一 JSON；錯誤只含類型，不輸出路徑、連線字串或例外訊息。"""
    try:
        result = asyncio.run(collect_summary(get_settings().DATABASE_URL))
    except Exception as exc:
        result = {"error": {"type": type(exc).__name__}}
        status = 1
    else:
        status = 0
    sys.stdout.write(json.dumps(result, ensure_ascii=False, default=_json_default) + "\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
