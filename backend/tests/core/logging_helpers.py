"""紀錄測試工具：虛構時間、獨立輸出及暫存目錄。"""

import io
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.core.logging import TAIPEI, LogOptions, LogRuntime, snapshot_record


@dataclass
class Clock:
    """可直接推進日期與單調時間，不等待真實時間。"""

    now: datetime = field(default_factory=lambda: datetime(2026, 12, 7, 23, 59, 59, tzinfo=TAIPEI))
    ticks: float = 0


def make_runtime(root: Path, clock: Clock, **settings: object) -> LogRuntime:
    """建立尚未啟動的核心，所有輸出僅寫入測試暫存目錄。"""
    config = get_settings().model_copy(update={"LOG_DIR": root, "LOG_MIN_FREE_GB": 0, **settings})
    options = LogOptions(
        now=lambda: clock.now,
        monotonic=lambda: clock.ticks,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )
    return LogRuntime(config, options)


def record(event: str, **fields: object) -> logging.LogRecord:
    """產生與跨子任務介面相同的 LogRecord。"""
    item = logging.LogRecord("app.test", logging.INFO, __file__, 0, event, (), None)
    item.event, item.fields = event, fields
    return item


def emit(runtime: LogRuntime, event: str, **fields: object) -> None:
    """直接經正式 handler 送入事件。"""
    runtime.handler.handle(record(event, **fields))


def read_lines(path: Path) -> list[dict[str, Any]]:
    """測試 JSON 邊界，驗證每行都是可解析的獨立物件。"""
    return [json.loads(line) for line in path.read_text().splitlines()]


def snapshot(event: str, **fields: object) -> dict[str, Any]:
    """建立安全快照供直接寫檔測試。"""
    return dict(snapshot_record(record(event, **fields)))
