"""Can the gate pass run? Its settings data (the region pack, the form template) is checked ONCE per process.

When it is damaged the bot keeps running: the pilot builds no gate pass flow, logs one error line and answers a gate
pass request with one short card; the lookup tools answer "unavailable"; stamping a signature is refused.
"""
from __future__ import annotations

import functools

from zevbot import housestyle as H
from zevbot import profile as P
from zevbot import region as R
from zevbot.messages import msg


@functools.lru_cache(maxsize=None)
def problem() -> str | None:
    """What stops the gate pass (names a file or key, never a value), None when its settings are fine."""
    try:
        fault = R.fault()
        if fault:
            return fault
        from zevbot.gatepass import builder  # noqa: F401  (reads and checks the form template)
    except P.ProfileError as e:
        return str(e)
    except Exception as e:
        return f"gate pass settings: unusable ({type(e).__name__})"
    return None


def card(lang: str = "en") -> str:
    return H.card("⚠️", msg("gatepass.off.head", lang), footer=msg("gatepass.off.foot", lang))
