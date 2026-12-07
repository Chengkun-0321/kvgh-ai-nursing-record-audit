"""兩條佇列與消費者執行緒、寫入失敗處理、關閉順序；入列一律不等待容量。"""

import logging
import queue
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import IO

from app.core.config import Settings
from app.core.logging.events import Snapshot, encode_event, snapshot_record, taipei_now
from app.core.logging.maintenance import LogMaintenance
from app.core.logging.writer import DailyWriter

MAINTENANCE_SECONDS = 600.0
REPORT_SECONDS = 60.0
SHUTDOWN_SECONDS = 10.0
_STOP = object()


@dataclass(frozen=True)
class LogOptions:
    """可注入時間與輸出的核心執行選項，測試不需等待維護週期。"""

    now: Callable[[], datetime] = taipei_now
    monotonic: Callable[[], float] = time.monotonic
    stdout: IO[str] = field(default_factory=lambda: sys.stdout)
    stderr: IO[str] = field(default_factory=lambda: sys.stderr)
    maintenance_seconds: float = MAINTENANCE_SECONDS


class SnapshotHandler(logging.Handler):
    """不使用 QueueHandler.prepare 或標準 handleError，避免洩漏參數。"""

    def __init__(self, runtime: "LogRuntime") -> None:
        super().__init__()
        self.runtime = runtime

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.runtime.submit(snapshot_record(record))
        except Exception as exc:
            self.runtime.failed("snapshot", exc)
            self.runtime.drop("A")


class LogRuntime:
    """管理兩個消費者與維護執行緒；所有入列操作皆不等待容量。"""

    def __init__(self, settings: Settings, options: LogOptions | None = None) -> None:
        self.settings = settings
        self.options = options or LogOptions()
        self.queues: dict[str, queue.Queue[object]] = {
            "A": queue.Queue(settings.LOG_QUEUE_SIZE),
            "B": queue.Queue(settings.LOG_LLM_QUEUE_SIZE),
        }
        self.files_lock = threading.RLock()
        self.open_paths: set[Path] = set()
        self.maintenance_wakeup = threading.Event()
        self.stopping = threading.Event()
        self.state_lock = threading.Lock()
        self.maintenance_lock = threading.Lock()
        self.accepting = True
        self.llm_paused = False
        self.dropped: Counter[str] = Counter()
        self.pending_dropped: Counter[str] = Counter()
        self.failures: dict[tuple[str, type[BaseException]], float] = {}
        self.last_report = self.options.monotonic()
        self.writers = {"A": DailyWriter(self, "app"), "B": DailyWriter(self, "llm")}
        self.threads: list[threading.Thread] = []
        self.handler = SnapshotHandler(self)

    def start(self) -> None:
        """先完成啟動維護，再啟動背景消費者，避免舊檔與寫入競爭。"""
        self.maintain_safely()
        for name in self.queues:
            thread = threading.Thread(target=self._consume, args=(name,), daemon=True)
            thread.start()
            self.threads.append(thread)
        self.maintenance_thread = threading.Thread(target=self._maintenance_loop, daemon=True)
        self.maintenance_thread.start()

    def submit(self, event: Snapshot) -> bool:
        """安全快照入列；B 滿或暫停時不影響 A。"""
        name = "B" if event["event"] in {"llm.io", "llm.system_prompt"} else "A"
        with self.state_lock:
            if not self.accepting or (name == "B" and not self.settings.LOG_LLM_CONTENT):
                return False
            if name == "B" and self.llm_paused:
                self._drop_locked(name)
                return False
            try:
                self.queues[name].put_nowait(event)
            except queue.Full:
                self._drop_locked(name)
                return False
            return True

    def drop(self, name: str) -> None:
        """累計總丟棄量與尚未回報的數量。"""
        with self.state_lock:
            self._drop_locked(name)

    def _drop_locked(self, name: str) -> None:
        self.dropped[name] += 1
        self.pending_dropped[name] += 1

    def failed(self, handler: str, exc: BaseException) -> None:
        """stderr 只寫 handler 與例外類型，同種錯誤每分鐘最多一次。"""
        key = (handler, type(exc))
        now = self.options.monotonic()
        with self.state_lock:
            if now - self.failures.get(key, float("-inf")) < REPORT_SECONDS:
                return
            self.failures[key] = now
        try:
            self.options.stderr.write(
                f"log 寫入失敗：handler={handler}、error={type(exc).__name__}\n"
            )
            self.options.stderr.flush()
        except Exception:
            # stderr 自身故障時不能再遞迴回報，服務仍繼續。
            return

    def _consume(self, name: str) -> None:
        while True:
            event = self.queues[name].get()
            try:
                if event is _STOP:
                    break
                if isinstance(event, Mapping):
                    self._write(name, event)
            finally:
                self.queues[name].task_done()
        self._close_safely(name)

    def _close_safely(self, name: str) -> None:
        try:
            self.writers[name].close()
        except Exception as exc:
            self.drop(name)
            self.failed(name, exc)

    def _write(self, name: str, event: Snapshot) -> None:
        if name == "B" and self.llm_paused:
            self.drop(name)
            return
        succeeded = self._stdout(event) if name == "A" else True
        try:
            self.writers[name].write(event)
        except Exception as exc:
            succeeded = False
            self.failed(name, exc)
            self._close_safely(name)
        if not succeeded:
            self.drop(name)

    def _stdout(self, event: Snapshot) -> bool:
        try:
            self.options.stdout.write(encode_event(event))
            self.options.stdout.flush()
            return True
        except Exception as exc:
            self.failed("stdout", exc)
            return False

    def _event(self, event: str, **fields: object) -> bool:
        record = logging.LogRecord("app.core.logging", logging.INFO, "", 0, event, (), None)
        record.event = event
        record.fields = fields
        return self.submit(snapshot_record(record))

    def _maintenance_loop(self) -> None:
        next_maintenance = self.options.monotonic() + self.options.maintenance_seconds
        while not self.stopping.is_set():
            self.maintenance_wakeup.wait(min(REPORT_SECONDS, self.options.maintenance_seconds))
            wakeup = self.maintenance_wakeup.is_set()
            self.maintenance_wakeup.clear()
            if self.stopping.is_set():
                break
            if wakeup or self.options.monotonic() >= next_maintenance:
                self.maintain_safely()
                next_maintenance = self.options.monotonic() + self.options.maintenance_seconds
            self.report_dropped()

    def report_dropped(self) -> None:
        """每分鐘最多一筆丟棄摘要；摘要入列失敗時保留計數待下次回報。"""
        with self.state_lock:
            if self.options.monotonic() - self.last_report < REPORT_SECONDS:
                return
            counts = dict(self.pending_dropped)
            self.pending_dropped.clear()
            self.last_report = self.options.monotonic()
        if counts and not self._event("log.dropped", dropped=counts, llm_paused=self.llm_paused):
            with self.state_lock:
                self.pending_dropped.update(counts)

    def maintain_safely(self) -> None:
        """維護失敗不能中斷服務，也不能使用 logging 的預設錯誤輸出。"""
        try:
            with self.maintenance_lock:
                LogMaintenance(self).run()
        except Exception as exc:
            self.drop("A")
            self.failed("maintenance", exc)

    def stop(self, *, emit_stop: bool = True) -> None:
        """停止接收、排空兩佇列，最後直接寫 app.stop。"""
        with self.state_lock:
            self.accepting = False
        self.stopping.set()
        self.maintenance_wakeup.set()
        for name in self.queues:
            self._put_stop(name)
        for thread in self.threads:
            thread.join(SHUTDOWN_SECONDS)
        self.maintenance_thread.join(0)
        if not emit_stop:
            return
        # 消費者逾時時不可同時操作其檔案；由獨立 daemon 等待結束後補寫。
        finalizer = threading.Thread(target=self._finish_stop, daemon=True)
        finalizer.start()
        finalizer.join(SHUTDOWN_SECONDS if not any(t.is_alive() for t in self.threads) else 0)

    def _put_stop(self, name: str) -> None:
        try:
            self.queues[name].put_nowait(_STOP)
        except queue.Full:
            try:
                self.queues[name].get_nowait()
                self.queues[name].task_done()
                self.drop(name)
            except queue.Empty:
                pass  # 消費者可能剛好取走最後一筆，仍需送入停止記號。
            self.queues[name].put_nowait(_STOP)

    def _finish_stop(self) -> None:
        for thread in self.threads:
            thread.join()
        record = logging.LogRecord("app.core.logging", logging.INFO, "", 0, "app.stop", (), None)
        record.event, record.fields = "app.stop", {"dropped": dict(self.dropped)}
        self._write("A", snapshot_record(record))
        self._close_safely("A")
