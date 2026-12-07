"""安全例外摘要：只保留類型與程式位置，避免洩漏訊息或區域變數。"""

from pathlib import Path
from types import TracebackType

MAX_EXCEPTION_CHAIN = 5


def describe_frames(traceback: TracebackType | None) -> str:
    """描述 traceback 位置，不讀取原始碼與區域變數。"""
    frames: list[str] = []
    while traceback is not None:
        code = traceback.tb_frame.f_code
        frames.append(f"{Path(code.co_filename).name}:{traceback.tb_lineno} {code.co_name}")
        traceback = traceback.tb_next
    return " → ".join(frames)


def describe_exception_chain(exc: BaseException) -> str:
    """描述有長度上限的例外鏈，不包含例外訊息。"""
    descriptions: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and len(descriptions) < MAX_EXCEPTION_CHAIN:
        if id(current) in seen:
            break
        seen.add(id(current))
        descriptions.append(f"{type(current).__name__}（{describe_frames(current.__traceback__)}）")
        current = current.__cause__ or current.__context__
    return " ← 起因 ".join(descriptions)
