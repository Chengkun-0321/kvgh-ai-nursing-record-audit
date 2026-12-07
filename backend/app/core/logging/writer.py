"""依台北日期分資料夾寫檔；每個消費者執行緒各自持有一個檔案。"""

import json
import os
from pathlib import Path
from typing import IO, TYPE_CHECKING

from app.core.logging.events import TAIPEI, Snapshot, encode_event

if TYPE_CHECKING:
    from app.core.logging.runtime import LogRuntime


class DailyWriter:
    """單一消費者持有檔案；維護執行緒只處理不再開啟的歷史檔。"""

    def __init__(self, runtime: "LogRuntime", name: str) -> None:
        self.runtime = runtime
        self.name = name
        self.path: Path | None = None
        self.stream: IO[str] | None = None
        self.prompt_versions: set[str] = set()

    def _open_today(self) -> None:
        date = self.runtime.options.now().astimezone(TAIPEI).date().isoformat()
        path = self.runtime.settings.LOG_DIR / date / f"{self.name}.jsonl"
        if self.path == path and self.stream is not None:
            return
        self.close()
        with self.runtime.files_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a+b") as tail:
                if tail.tell():
                    tail.seek(-1, os.SEEK_END)
                    if tail.read(1) != b"\n":
                        tail.write(b"\n")
            self.stream = path.open("a", encoding="utf-8")
            self.path = path
            self.runtime.open_paths.add(path)
        self.prompt_versions = self._existing_prompt_versions(path)
        self.runtime.maintenance_wakeup.set()

    def _existing_prompt_versions(self, path: Path) -> set[str]:
        if self.name != "llm":
            return set()
        versions: set[str] = set()
        with path.open(encoding="utf-8", errors="replace") as reader:
            for line in reader:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # 上次斷電留下的殘缺列無法用來還原 prompt。
                if isinstance(entry, dict) and entry.get("event") == "llm.system_prompt":
                    version = _version_key(entry.get("system_prompt_version"))
                    if version is not None and isinstance(entry.get("content"), str):
                        versions.add(version)
        return versions

    def write(self, event: Snapshot) -> None:
        """以寫入當下日期存檔；模型全文在同檔先記 system prompt。"""
        self._open_today()
        if self.name == "llm" and event["event"] == "llm.io":
            event = self._with_prompt(event)
        self._append(encode_event(event))

    def _with_prompt(self, event: Snapshot) -> Snapshot:
        version = event.get("system_prompt_version")
        key = _version_key(version)
        content = event.get("system_prompt")
        # 沒有設定 system prompt（或該版本已清空）時沒有全文可記，照樣寫入 llm.io
        if key is not None and isinstance(content, str) and key not in self.prompt_versions:
            prompt = {name: event[name] for name in ("ts", "level", "logger")}
            prompt.update(event="llm.system_prompt", system_prompt_version=version, content=content)
            self._append(encode_event(prompt))
            self.prompt_versions.add(key)
        return {name: value for name, value in event.items() if name != "system_prompt"}

    def _append(self, line: str) -> None:
        if self.stream is None:
            raise OSError("紀錄檔尚未開啟")
        self.stream.write(line)
        self.stream.flush()

    def close(self) -> None:
        """關閉檔案並通知維護執行緒；鎖避免封存碰到尚未關閉的檔案。"""
        with self.runtime.files_lock:
            if self.stream is not None:
                self.stream.close()
                self.stream = None
            if self.path is not None:
                self.runtime.open_paths.discard(self.path)
                self.path = None
        self.runtime.maintenance_wakeup.set()


def _version_key(version: object) -> str | None:
    """system prompt 版本號（DB 為整數）統一成字串比對；沒有版本時為 None。"""
    if isinstance(version, bool) or not isinstance(version, (int, str)):
        return None
    return str(version)
