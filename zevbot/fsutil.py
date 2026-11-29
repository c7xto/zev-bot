"""Small file helpers shared by the stores that save by temp file + os.replace."""
from __future__ import annotations

import os
import time

REPLACE_TRIES = 8   # waits 0.05 s, 0.10 s, ... between tries: 1.4 s in all


def replace_retrying(src, dst, tries: int = REPLACE_TRIES, sleep=time.sleep) -> None:
    """os.replace, retried on PermissionError: on Windows a virus scanner, the indexer or a reader can hold the new or
    the old file for a moment (WinError 5 / 32). Any other error, or a lock that outlasts the tries, is raised."""
    for attempt in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt >= tries - 1:
                raise
            sleep(0.05 * (attempt + 1))
