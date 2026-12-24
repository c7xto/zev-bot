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
_MID = r"(?:(?:to|been|be|being|yet|fully|formally|officially|currently)\s+)*"
_NOT = r"(?:\b(?:not|cannot|never|no\s+longer|(?:is|was|are|were|ca|has|have|had|wo|do|does|did)nt)|n['\u2019]t)"
_NOT_YET = re.compile(rf"(?:{_NOT}[-\s]+(?=(?:\w+\s+)*yet\b){_MID}|(?<!not )\b(?:to|will)\s+be\s+{_MID})$", re.I)
_REFUSED = re.compile(rf"(?:\bdis-?|\b(?:un|non)[-\s]|{_NOT}[-\s]+{_MID})$", re.I)
_LOOSE_NOT = re.compile(rf"(?:{_NOT}|\bnone\b|\bnothing\b)(?:(?!\bbut\b|\bnow\b|\s-\s)[^.,;:()])*$", re.I)
_CONDITION = re.compile(rf"\b(?:until|till|unless)\b[^.,;:]*$|\b(?:once|if|when|before)\s+(?:(?:it|is|are)\s+)*{_MID}$",
                        re.I)
_NO_AFTER = re.compile(r"\s*\?(?!\s*yes)|[\s:,(\-\u2013]*\b(?:not?(?:\s+yet)?|n|pending)\s*\.?\s*(?:$|[,;)])", re.I)

_PART = r"\b(?:partially|partly|in\s+part)\b"
_PART_BEFORE, _PART_AFTER = re.compile(rf"{_PART}[-\s]+$", re.I), re.compile(rf"[\s,(]*{_PART}(?!\s*\d)", re.I)


def _approval(s: str) -> str | None:
    """What a text says about approval: A / B / D / UR, '' when it says two things or cannot be told, None when it does
    not mention approval. The first mention decides, but approved and refused in one text is unclear ("rejected" is a
    refusal; "approved with comments, item 3 not approved" stays B)."""
    said = []                                        # per mention: A / B / D / "" / UR = to be approved, N = not yet
    s = re.sub(r"\((?!approved)(\w+)\)", r"\1", s, flags=re.I)                              # "Not (yet) approved"
    for m in re.finditer(r"approved|rejected", s, re.I):
        before, after = s[:m.start()], s[m.end():]
        if m.group().lower() == "rejected":
            said.append("D")
        elif _CONDITION.search(before):
            continue                                 # "on hold until approved": says nothing about a decision
        elif _NOT_YET.search(before) or (_REFUSED.search(before) and re.match(r"\s+yet\b", after, re.I)):
            said.append("UR" if re.search(rf"\b(?:to|will)\s+be\s+{_MID}$", before, re.I) else "N")
        elif _REFUSED.search(before):
            said.append("D")
        elif re.search(r"\w$", before):
            continue                                 # "unapproved": no approval, and no clear refusal either
        elif _LOOSE_NOT.search(before) or _NO_AFTER.match(after) or _PART_BEFORE.search(before) or _PART_AFTER.match(after):
            said.append("")
        else:
            said.append("B" if re.match(r"\s+(?:as\s+noted|with\s+comments?)", after, re.I) else "A")
    if not said:
        return None
    if set(said) & {"A": {"D", "N", ""}, "D": {"A", "B"}, "N": {"A", "B", "D"}, "UR": {"A", "B", "D"}}.get(said[0], set()):
        return ""
    if said[0] in ("A", "B") and re.search(r"under\s+review|withdrawn", s, re.I):
        return ""
    if said[0] in ("A", "UR", "N") and re.search(r"revise|resubmit", s, re.I):
        return "C"
    return "UR" if said[0] == "N" else said[0]


_TEXT = [  # (regex, code, applies to NCR-type refs?)  first match wins; "approved" and "rejected" are read by _approval
    (r"revise|resubmit", "C", False),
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
    s = " ".join(str(raw or "").split())
    if not s:
        return ""
    ncr = is_ncr_type(ref_type)
    table = word_table(ref_type)
    m = _CODE_RE.match(s)
    if m and m.group(1).upper() in table:
        return m.group(1).upper()
    said = None if ncr else _approval(s)
    if said is not None:
        return said if said in table else ""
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
