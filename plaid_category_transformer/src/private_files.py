"""Owner-only file creation for anything holding financial data."""
from __future__ import annotations

import os
from typing import IO, Any


def open_private(path: str, mode: str = "w") -> IO[Any]:
    """Open ``path`` for writing, readable by its owner only from the moment it exists."""
    f = open(path, mode, encoding=None if "b" in mode else "utf-8",
             opener=lambda p, flags: os.open(p, flags, 0o600))
    os.fchmod(f.fileno(), 0o600)
    return f
