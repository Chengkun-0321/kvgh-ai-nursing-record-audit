"""歷史檔維護：串流封存、依天數與容量刪除、磁碟不足時暫停模型全文。"""

import gzip
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from app.core.logging.events import TAIPEI

if TYPE_CHECKING:
    from app.core.logging.runtime import LogRuntime

GB = 1024**3
COPY_BYTES = 1024**2


class LogMaintenance:
    """串流封存、依日期刪除歷史檔，並依容量與剩餘空間暫停模型全文。"""

    def __init__(self, runtime: "LogRuntime") -> None:
        self.runtime = runtime
        self.root = runtime.settings.LOG_DIR
        self.today = runtime.options.now().astimezone(TAIPEI).date()

    def run(self) -> None:
        """啟動與週期維護共用相同步驟。"""
        self.root.mkdir(parents=True, exist_ok=True)
        self._check_pressure(self._total_bytes())
        try:
            self._remove_expired()
            for directory in sorted(self.root.iterdir()):
                if self._past_directory(directory):
                    self._archive_directory(directory)
        finally:
            # 封存可能因磁碟不足失敗，仍須清理容量並更新暫停狀態。
            self._enforce_capacity()

    def _past_directory(self, path: Path) -> bool:
        return path.is_dir() and not path.is_symlink() and self._past_date(path.name)

    def _past_date(self, name: str) -> bool:
        try:
            parsed = datetime.strptime(name, "%Y-%m-%d").date()
        except ValueError:
            return False
        return parsed < self.today

    def _archive_directory(self, directory: Path) -> None:
        for temporary in directory.glob("*.tmp"):
            temporary.unlink()
            self.runtime._event("log.maintenance", action="remove_tmp", date=directory.name)
        for source in directory.glob("*.jsonl"):
            with self.runtime.files_lock:
                if source in self.runtime.open_paths:
                    continue
            self._compress(source)

    def _compress(self, source: Path) -> None:
        temporary = source.with_suffix(".jsonl.gz.tmp")
        target = source.with_suffix(".jsonl.gz")
        with source.open("rb") as reader, gzip.open(temporary, "wb") as writer:
            shutil.copyfileobj(reader, writer, length=COPY_BYTES)
        temporary.replace(target)
        source.unlink()
        self.runtime._event(
            "log.maintenance",
            action="archive",
            date=source.parent.name,
            size_bytes=target.stat().st_size,
        )

    def _candidates(self) -> list[tuple[str, Path]]:
        candidates = [
            (path.name, path) for path in self.root.iterdir() if self._past_directory(path)
        ]
        nginx = self.root / "nginx"
        if nginx.is_dir() and not nginx.is_symlink():
            candidates.extend(
                (path.stem.removeprefix("access-"), path)
                for path in nginx.glob("access-*.log")
                if self._past_date(path.stem.removeprefix("access-"))
            )
        return sorted(candidates)

    def _remove_expired(self) -> None:
        cutoff = (
            self.today - timedelta(days=self.runtime.settings.LOG_RETENTION_DAYS - 1)
        ).isoformat()
        for day, path in self._candidates():
            if day < cutoff:
                self._remove(day, path, "retention")

    def _remove(self, date: str, path: Path, action: str) -> None:
        with self.runtime.files_lock:
            if any(path in (opened.parent, opened) for opened in self.runtime.open_paths):
                return
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        self.runtime._event("log.maintenance", action=action, date=date)

    def _total_bytes(self) -> int:
        return sum(
            path.stat().st_size
            for path in self.root.rglob("*")
            if path.is_file() and not path.is_symlink()
        )

    def _enforce_capacity(self) -> None:
        maximum = self.runtime.settings.LOG_MAX_TOTAL_GB * GB
        total = self._total_bytes()
        for day, path in self._candidates():
            if total <= maximum:
                break
            self._remove(day, path, "capacity")
            total = self._total_bytes()
        self._check_pressure(total)

    def _check_pressure(self, total: int) -> None:
        free = shutil.disk_usage(self.root).free
        paused = (
            total > self.runtime.settings.LOG_MAX_TOTAL_GB * GB
            or free < self.runtime.settings.LOG_MIN_FREE_GB * GB
        )
        if paused != self.runtime.llm_paused:
            self.runtime.llm_paused = paused
            self.runtime._event(
                "log.maintenance",
                action="pause_llm" if paused else "resume_llm",
                total_bytes=total,
                free_bytes=free,
            )
