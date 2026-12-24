"""Only one running bot (M30): an OS lock on a file, taken before anything touches the databases. The OS drops it when
the process ends, however it ends, so it needs no process query and is never stale."""
from __future__ import annotations

import os
from pathlib import Path


def take(path: Path | str):
    """The open locked file (keep it for the life of the process), or None when another process holds it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f
