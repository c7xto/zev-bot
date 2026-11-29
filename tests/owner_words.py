"""Probe inputs that name the owner's project and consultant, built at run time from the owner profile (never written
in a tracked file). Without the owner profile a fictional stand-in is used, so the demo-side assertions still run."""
from __future__ import annotations

import json
import os

from zevbot import profile as P

_FICTIONAL = {"prefix": "zz-other", "en": "otherco", "ar": "اوثركو", "party": "ZZZ-QQQ"}


def probe_words() -> dict:
    """{"prefix": a lower-case project ref prefix, "en": a consultant word, "ar": the consultant's Arabic word, "party": two party codes as in a letter reference}."""
    folder = P.find_profile_dir(P.owner_profile_id())
    if folder is None:
        return dict(_FICTIONAL)
    try:
        d = json.loads((folder / P.PROFILE_FILE).read_text(encoding="utf-8"))
        return {"prefix": d["refs"]["project_prefix"].lower(), "en": d["project"]["consultant_words_en"][0].lower(),
                "ar": d["project"]["consultant_words_ar"][0],
                "party": "-".join(reversed(d["refs"]["party_codes"][:2]))}
    except (OSError, ValueError, KeyError, IndexError):
        return dict(_FICTIONAL)


def probe_env() -> dict:
    """os.environ plus ZEVBOT_PROBE_WORDS (ASCII-escaped JSON) for a probe subprocess."""
    return {**os.environ, "ZEVBOT_PROBE_WORDS": json.dumps(probe_words())}
