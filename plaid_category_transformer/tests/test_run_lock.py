"""Sessions and pipeline runs take turns on the store."""
import fcntl
import sys

import pytest

from src import cli, run_lock


@pytest.fixture
def data_root(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "DATA_ROOT", tmp_path)
    yield tmp_path
    while run_lock._held:
        run_lock._held.pop().close()


@pytest.mark.parametrize("mode, session", [
    ("--edit", "edit_run"), ("--review", "review_run"), ("--claude-apply", "claude_apply_run"),
])
def test_session_waits_its_turn_and_then_keeps_the_store(data_root, monkeypatch, mode, session):
    ran = []
    monkeypatch.setattr(cli, session, lambda **_: ran.append(session))
    monkeypatch.setattr(sys, "argv", ["categorize.py", mode, "--no-drive"])

    with (data_root / ".pipeline.lock").open("w") as pipeline:
        fcntl.flock(pipeline, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="using the store"):
            cli.main()
        assert ran == []

    cli.main()
    assert ran == [session]
    with (data_root / ".pipeline.lock").open("w") as pipeline, pytest.raises(BlockingIOError):
        fcntl.flock(pipeline, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_plain_run_leaves_the_lock_to_the_pipeline(data_root, monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(cli, "run", lambda **_: ran.append("run"))
    source = tmp_path / "in.jsonl"
    source.write_text("")
    monkeypatch.setattr(sys, "argv", ["categorize.py", "--input", str(source), "--no-drive"])
    with (data_root / ".pipeline.lock").open("w") as pipeline:
        fcntl.flock(pipeline, fcntl.LOCK_EX)
        cli.main()
    assert ran == ["run"]
