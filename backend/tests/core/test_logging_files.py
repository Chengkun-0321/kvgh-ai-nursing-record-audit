"""跨日、封存中斷、重啟及模型指示還原測試。"""

import gzip
from datetime import timedelta
from pathlib import Path

import pytest

from app.core.logging import LogMaintenance, snapshot_record
from tests.core.logging_helpers import Clock, make_runtime, read_lines, record, snapshot


def test_midnight_and_late_event_use_write_date_with_original_timestamp(tmp_path: Path) -> None:
    clock = Clock()
    runtime = make_runtime(tmp_path, clock)
    item = record("audit.run", rule="R02")
    item.created = clock.now.timestamp()
    event = snapshot_record(item)
    runtime.writers["A"].write(event)
    old = tmp_path / "2026-12-07" / "app.jsonl"
    # 午夜時舊檔還開著，維護不能封存它。
    clock.now += timedelta(seconds=2)
    LogMaintenance(runtime).run()
    assert old.exists()
    runtime.writers["A"].write(event)
    runtime.writers["A"].close()
    LogMaintenance(runtime).run()

    assert not old.exists()
    archived = old.with_suffix(".jsonl.gz")
    assert (
        gzip.decompress(archived.read_bytes()).decode()
        == (tmp_path / "2026-12-08" / "app.jsonl").read_text()
    )
    [late] = read_lines(tmp_path / "2026-12-08" / "app.jsonl")
    assert late["ts"] == event["ts"] == "2026-12-07T23:59:59.000+08:00"
    assert (tmp_path / "2026-12-08" / "app.jsonl").exists()


def test_restart_appends_and_separates_incomplete_last_line(tmp_path: Path) -> None:
    directory = tmp_path / "2026-12-07"
    directory.mkdir()
    path = directory / "app.jsonl"
    path.write_text('{"event":"previous"}\n{"partial":')
    first = make_runtime(tmp_path, Clock())
    first.writers["A"].write(snapshot("audit.run", rule="R01"))
    first.writers["A"].close()
    second = make_runtime(tmp_path, Clock())
    second.writers["A"].write(snapshot("audit.run", rule="R02"))
    second.writers["A"].close()

    lines = path.read_text().splitlines()
    assert lines[:2] == ['{"event":"previous"}', '{"partial":']
    assert '"rule": "R01"' in lines[2]
    assert '"rule": "R02"' in lines[3]


def test_system_prompt_can_be_restored_from_each_file_after_midnight_and_restart(
    tmp_path: Path,
) -> None:
    clock = Clock()
    event = snapshot(
        "llm.io",
        attempt=1,
        system_prompt_version="v1",
        system_prompt="完整系統指示",
        messages=[],
        output="",
    )
    first = make_runtime(tmp_path, clock)
    first.writers["B"].write(event)
    first.writers["B"].write(event)
    clock.now += timedelta(seconds=2)
    first.writers["B"].write(event)
    first.writers["B"].close()
    second = make_runtime(tmp_path, clock)
    second.writers["B"].write(event)
    second.writers["B"].close()

    for path in sorted(tmp_path.rglob("llm.jsonl")):
        entries = read_lines(path)
        assert sum(item["event"] == "llm.system_prompt" for item in entries) == 1
        versions: dict[str, str] = {}
        for item in entries:
            if item["event"] == "llm.system_prompt":
                versions[item["system_prompt_version"]] = item["content"]
            else:
                assert versions[item["system_prompt_version"]] == "完整系統指示"
                assert "system_prompt" not in item
    assert first.options.stdout.getvalue() == ""


def test_startup_recovers_interrupted_archive_and_keeps_today(tmp_path: Path) -> None:
    yesterday = tmp_path / "2026-12-06"
    today = tmp_path / "2026-12-07"
    yesterday.mkdir()
    today.mkdir()
    (yesterday / "app.jsonl").write_text('{"event":"old"}\n')
    (yesterday / "app.jsonl.gz.tmp").write_bytes(b"partial gzip")
    (today / "app.jsonl").write_text("今天不能封存或刪除")
    runtime = make_runtime(tmp_path, Clock())
    runtime.start()
    runtime.stop(emit_stop=False)

    assert not (yesterday / "app.jsonl.gz.tmp").exists()
    assert not (yesterday / "app.jsonl").exists()
    assert gzip.decompress((yesterday / "app.jsonl.gz").read_bytes()) == b'{"event":"old"}\n'
    assert (today / "app.jsonl").read_text().startswith("今天不能封存或刪除\n")
    assert not (today / "app.jsonl.gz").exists()


def test_failed_archive_keeps_source_and_next_pass_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    yesterday = tmp_path / "2026-12-06"
    yesterday.mkdir()
    source = yesterday / "llm.jsonl"
    source.write_text("完整來源\n")
    runtime = make_runtime(tmp_path, Clock())
    replace = Path.replace

    def fail_replace(self: Path, target: Path) -> Path:
        raise OSError("不可輸出的磁碟錯誤訊息")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_replace)
        runtime.maintain_safely()
    assert source.read_text() == "完整來源\n"
    assert source.with_suffix(".jsonl.gz.tmp").exists()
    assert Path.replace == replace
    runtime.maintain_safely()

    assert not source.exists()
    assert gzip.decompress(source.with_suffix(".jsonl.gz").read_bytes()).decode() == "完整來源\n"
    assert "不可輸出" not in runtime.options.stderr.getvalue()
