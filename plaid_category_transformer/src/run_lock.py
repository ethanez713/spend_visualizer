"""The lock ``finance_pipeline`` holds while it rewrites the store."""
from __future__ import annotations

import fcntl
import sys
from pathlib import Path
from typing import TextIO

_held: list[TextIO] = []


def hold_run_lock(data_root: Path) -> None:
    """Take ``<data_root>/.pipeline.lock`` until this process exits, or exit if it is taken.

    A session loads the store, waits on a person or a file, then writes the whole store back,
    so a pipeline run in between would lose its rows.
    """
    data_root.mkdir(parents=True, exist_ok=True)
    fd = (data_root / ".pipeline.lock").open("w")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        sys.exit("ERROR: a pipeline run or another session is using the store. "
                 "Try again when it finishes.")
    _held.append(fd)
