"""保留期限、總容量、磁碟下限及佇列壓力測試。"""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.core.logging import GB, LogMaintenance
from tests.core.logging_helpers import Clock, emit, make_runtime, read_lines


def _history(root: Path, date: str, size: int) -> Path:
    directory = root / date
    directory.mkdir(parents=True)
    (directory / "app.jsonl.gz").write_bytes(b"x" * size)
    return directory


def test_retention_includes_nginx_but_never_deletes_today(tmp_path: Path) -> None:
    old = _history(tmp_path, "2026-11-07", 10)
    retained = _history(tmp_path, "2026-11-08", 10)
    today = _history(tmp_path, "2026-12-07", 10)
    nginx = tmp_path / "nginx"
    nginx.mkdir()
    (nginx / "access-2026-11-07.log").write_bytes(b"x")
    (nginx / "access-2026-12-07.log").write_bytes(b"x")
    runtime = make_runtime(tmp_path, Clock())

    LogMaintenance(runtime).run()

    assert not old.exists() and retained.exists() and today.exists()
    assert not (nginx / "access-2026-11-07.log").exists()
    assert (nginx / "access-2026-12-07.log").exists()


def test_capacity_deletes_oldest_across_nginx_and_dates_then_pauses(tmp_path: Path) -> None:
    oldest = _history(tmp_path, "2026-12-04", 100)
    newer = _history(tmp_path, "2026-12-06", 100)
    today = _history(tmp_path, "2026-12-07", 40)
    nginx = tmp_path / "nginx"
    nginx.mkdir()
    historical_nginx = nginx / "access-2026-12-05.log"
    historical_nginx.write_bytes(b"x" * 100)
    current_nginx = nginx / "access-2026-12-07.log"
    current_nginx.write_bytes(b"x" * 100)
    (today / "scratch.tmp").write_bytes(b"x" * 100)
    runtime = make_runtime(tmp_path, Clock(), LOG_MAX_TOTAL_GB=150 / GB)

    LogMaintenance(runtime).run()

    assert not oldest.exists() and not historical_nginx.exists() and not newer.exists()
    assert current_nginx.exists() and today.exists()
    assert (today / "scratch.tmp").exists()
    assert runtime.llm_paused
    emit(runtime, "llm.io", system_prompt_version="v1", system_prompt="指示")
    assert runtime.dropped["B"] == 1
    (today / "scratch.tmp").unlink()
    runtime.settings.LOG_MAX_TOTAL_GB = 1000 / GB
    LogMaintenance(runtime).run()
    assert not runtime.llm_paused


def test_capacity_stops_after_enough_oldest_files_removed(tmp_path: Path) -> None:
    old = _history(tmp_path, "2026-12-05", 100)
    newer = _history(tmp_path, "2026-12-06", 100)
    _history(tmp_path, "2026-12-07", 40)
    runtime = make_runtime(tmp_path, Clock(), LOG_MAX_TOTAL_GB=150 / GB)

    LogMaintenance(runtime).run()

    assert not old.exists() and newer.exists()
    assert not runtime.llm_paused


def test_disk_pressure_pauses_llm_while_system_events_continue_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path, Clock(), LOG_MIN_FREE_GB=1)
    disk_usage = Mock(return_value=Mock(free=0))
    monkeypatch.setattr("app.core.logging.maintenance.shutil.disk_usage", disk_usage)
    runtime.start()
    try:
        emit(
            runtime,
            "llm.io",
            system_prompt_version="v1",
            system_prompt="指示",
            messages=[],
            output="",
        )
        emit(runtime, "audit.run", rule="R01")
        runtime.queues["A"].join()
        disk_usage.return_value.free = 2 * GB
        runtime.maintain_safely()
        emit(
            runtime,
            "llm.io",
            system_prompt_version="v1",
            system_prompt="指示",
            messages=[],
            output="",
        )
        runtime.queues["B"].join()
    finally:
        runtime.stop()

    assert runtime.dropped["B"] == 1
    assert any(
        item["event"] == "audit.run" for item in read_lines(tmp_path / "2026-12-07" / "app.jsonl")
    )
    assert any(
        item["event"] == "llm.io" for item in read_lines(tmp_path / "2026-12-07" / "llm.jsonl")
    )


def test_full_llm_queue_does_not_block_system_queue_and_reports_once_per_minute(
    tmp_path: Path,
) -> None:
    clock = Clock()
    runtime = make_runtime(tmp_path, clock, LOG_LLM_QUEUE_SIZE=1)
    emit(
        runtime, "llm.io", system_prompt_version="v1", system_prompt="指示", messages=[], output=""
    )
    emit(
        runtime, "llm.io", system_prompt_version="v1", system_prompt="指示", messages=[], output=""
    )
    emit(runtime, "audit.run", rule="R01")
    assert runtime.queues["A"].qsize() == 1
    clock.ticks = 60
    runtime.report_dropped()
    runtime.report_dropped()
    runtime.start()
    for channel in runtime.queues.values():
        channel.join()
    runtime.stop()

    entries = read_lines(tmp_path / "2026-12-07" / "app.jsonl")
    reports = [item for item in entries if item["event"] == "log.dropped"]
    assert len(reports) == 1 and reports[0]["dropped"] == {"B": 1}
    assert entries[-1]["event"] == "app.stop"
    assert entries[-1]["dropped"] == {"B": 1}
    assert "llm.io" not in runtime.options.stdout.getvalue()
    assert not any(thread.is_alive() for thread in runtime.threads)


def test_shutdown_full_queue_drops_oldest_to_insert_stop_and_drains_both(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, Clock(), LOG_QUEUE_SIZE=1, LOG_LLM_QUEUE_SIZE=1)
    emit(runtime, "audit.run", rule="R01")
    emit(runtime, "audit.run", rule="R02")
    runtime._put_stop("A")

    assert runtime.dropped == {"A": 2}
    assert runtime.queues["A"].qsize() == 1
    runtime.queues["A"].get_nowait()
    runtime.queues["A"].task_done()
    runtime.start()
    emit(runtime, "audit.run", rule="R03")
    emit(
        runtime, "llm.io", system_prompt_version="v1", system_prompt="指示", messages=[], output=""
    )
    for channel in runtime.queues.values():
        channel.join()
    runtime.stop()
    assert all(channel.unfinished_tasks == 0 for channel in runtime.queues.values())


def test_llm_switch_disables_both_io_and_prompt_without_stdout(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path, Clock(), LOG_LLM_CONTENT=False)
    runtime.start()
    emit(runtime, "llm.io", system_prompt_version="v1", system_prompt="敏感全文")
    emit(runtime, "llm.system_prompt", system_prompt_version="v1", content="敏感全文")
    runtime.stop()

    assert list(tmp_path.rglob("llm.jsonl")) == []
    assert "敏感全文" not in runtime.options.stdout.getvalue()
    assert json.loads(runtime.options.stdout.getvalue())["event"] == "app.stop"


def test_archive_failure_still_checks_pressure_and_cleans_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _history(tmp_path, "2026-12-06", 100)
    (old / "app.jsonl").write_bytes(b"x" * 100)
    _history(tmp_path, "2026-12-07", 200)
    runtime = make_runtime(tmp_path, Clock(), LOG_MAX_TOTAL_GB=150 / GB)
    monkeypatch.setattr(LogMaintenance, "_compress", Mock(side_effect=OSError("sk-secret")))

    runtime.maintain_safely()

    assert not old.exists()
    assert runtime.llm_paused
    assert "sk-secret" not in runtime.options.stderr.getvalue()
