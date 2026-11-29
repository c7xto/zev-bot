"""Status codes -> plain words. Raw codes are never shown to the user (see docs/DC.md)."""
from __future__ import annotations

import re

from zevbot import profile as P
from zevbot.dc.refs import NCR_TYPES

SUBMITTAL_WORDS = dict(P.get_map("status.submittal_words"))      # consultant decision codes -> plain words (profile)
NCR_WORDS = dict(P.get_map("status.ncr_words"))
# RFIs and CVIs: owner decision, R = the consultant has responded. Other tables unchanged.
RFI_WORDS = {**SUBMITTAL_WORDS, "R": "Responded"}
NOT_RECORDED = "Not recorded yet"
PENDING = "Returned, decision not recorded yet"
UNCLEAR = "Not clear from the log"
_CODE_RE = re.compile(r"^(UR|FI|NR|A|B|C|D|W|O|X|R)(?![A-Za-z])", re.I)
_TEXT = [  # (regex, code, applies to NCR-type refs?)  first match wins
    (r"approved\s+(as\s+noted|with\s+comments?)", "B", False),
    (r"not\s+approved|rejected", "D", False),
    (r"revise|resubmit", "C", False),
    (r"approved", "A", False),
    (r"under\s+review|pending|awaiting", "UR", None),
    (r"withdrawn", "W", False),
    (r"for\s+information", "FI", False),
    (r"not\s+required", "NR", True),
    (r"cancel", "X", True),
    (r"^open\b", "O", True),
    (r"^closed?\b", "C", True),
    (r"^n/?a$", "NA", None),
    (r"\bhold\b", "HOLD", None),
    (r"^responded\b", "R", None),  # only the RFI table holds R
]


def is_ncr_type(ref_type: str) -> bool:
    return str(ref_type or "").upper() in NCR_TYPES


def word_table(ref_type: str = "") -> dict:
    t = str(ref_type or "").upper()
    return NCR_WORDS if t in NCR_TYPES else RFI_WORDS if t in ("RFI", "CVI") else SUBMITTAL_WORDS


def status_code(raw, ref_type: str = "") -> str:
    """Normalised code from a cell or email value, or '' when it cannot be read."""
    s = str(raw or "").strip()
    if not s:
        return ""
    ncr = is_ncr_type(ref_type)
    table = word_table(ref_type)
    m = _CODE_RE.match(s)
    if m and m.group(1).upper() in table:
        return m.group(1).upper()
    for rx, code, ncr_only in _TEXT:
        if ncr_only is not None and ncr_only != ncr:
            continue
        if re.search(rx, s, re.I) and code in table:
            return code
    return ""


def plain_status(raw, ref_type: str = "") -> str:
    """Plain words for a status value; never the raw code."""
    if not str(raw or "").strip():
        return NOT_RECORDED
    return word_table(ref_type).get(status_code(raw, ref_type), UNCLEAR)


def is_decided(raw, ref_type: str = "") -> bool:
    """True when the status says the consultant has responded (anything but under review / unknown)."""
    code = status_code(raw, ref_type)
    return bool(code) and code not in ("UR", "O", "HOLD", "NA")


# director wording shown by zevbot.dc.display (plain text, no "not recorded"): the constants above stay for the
# modules that key on them
AWAITING = "Awaiting decision"
CODE_NOT_LOGGED = "Returned, code not logged yet"
DIRECTOR_WORDS = {NOT_RECORDED: AWAITING, PENDING: CODE_NOT_LOGGED}
ALL_PLAIN = frozenset(RFI_WORDS.values()) | frozenset(NCR_WORDS.values()) | {NOT_RECORDED, UNCLEAR, PENDING, AWAITING,
                                                                               CODE_NOT_LOGGED}
