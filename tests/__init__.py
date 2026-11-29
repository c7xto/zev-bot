"""Unit tests run under the synthetic `demo` profile.

When a test process starts (`python -m unittest ...`, `python -m tests.qa...`, a test file run directly), the "no
profile named" default becomes `demo`. A config that names a profile still wins. It is an environment variable, so
child processes started by tests follow it. The bench imports tests.* helpers too: it is not a test run and keeps the
normal default.
"""
import os
import sys
from pathlib import Path


def _is_test_run() -> bool:
    argv = list(getattr(sys, "orig_argv", ()))
    mod = argv[argv.index("-m") + 1] if "-m" in argv[:-1] else ""
    if mod:
        return mod.split(".")[0] in ("unittest", "pytest", "tests")
    return Path(__file__).resolve().parent in Path(sys.argv[0] or ".").resolve().parents


if _is_test_run():
    os.environ.setdefault("ZEVBOT_DEFAULT_PROFILE", "demo")
    os.environ.setdefault("ZEVBOT_STRICT_MESSAGES", "1")     # a missing message key or field fails the test
