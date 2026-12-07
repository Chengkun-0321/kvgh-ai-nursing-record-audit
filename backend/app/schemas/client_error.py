"""瀏覽器錯誤回報的輸入結構；內容清理由 service 負責。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ClientErrorFrame(BaseModel):
    """只接受堆疊位置，不接受原始碼與區域變數。"""

    model_config = ConfigDict(strict=True, extra="forbid")

    file: str
    line: int = Field(ge=0)


class ClientErrorCreate(BaseModel):
    """瀏覽器錯誤；字串的位元組上限在清理後套用。"""

    model_config = ConfigDict(strict=True, extra="forbid")

    name: str
    message: str
    route: str
    digest: str | None = None
    frames: list[ClientErrorFrame] = Field(default_factory=list, max_length=5)
    source: Literal["boundary", "global", "window"]
