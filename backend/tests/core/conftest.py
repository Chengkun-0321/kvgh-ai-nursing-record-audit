"""核心測試保留 pytest 擷取器與測試前的 logger 狀態。"""

import logging
from collections.abc import Iterator

import pytest

from app.core.logging import shutdown_logging


@pytest.fixture(autouse=True)
def restore_loggers() -> Iterator[None]:
    root = logging.getLogger()
    root_handlers, root_level = root.handlers[:], root.level
    loggers = {
        item: (item.handlers[:], item.level, item.propagate, item.disabled, item.filters[:])
        for item in logging.root.manager.loggerDict.values()
        if isinstance(item, logging.Logger)
    }
    yield
    shutdown_logging(emit_stop=False)
    root.handlers, root.level = root_handlers, root_level
    for item, (handlers, level, propagate, disabled, filters) in loggers.items():
        item.handlers, item.level, item.propagate, item.disabled = (
            handlers,
            level,
            propagate,
            disabled,
        )
        item.filters = filters
