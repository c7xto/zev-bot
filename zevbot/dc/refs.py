"""Document references: parse full or short refs into a stable key TYPE-DISC-NUMBER.

A full ref has extra project/party segments around the type and discipline, for example
P1-P2-MAT-ZLA-AA-BB-0042 (optionally with a revision suffix _NN); a short ref is MAT-ZLA-0042.
Both give the key MAT-ZLA-0042. Numbers are kept exactly as written (no padding).
"""
from __future__ import annotations

import re

from zevbot import profile as P

TYPES = P.get_strs("doctypes.codes")                       # the project's document-type codes (profile)
TYPE_ALIASES = dict(P.get_map("doctypes.aliases"))
NCR_TYPES = frozenset(P.get_strs("doctypes.ncr"))
_KNOWN = set(TYPES) | set(TYPE_ALIASES)
_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]+(?:-[A-Za-z0-9]+){2,})(?:_(\d{1,3}))?(?![A-Za-z0-9])")


def ref_key(type_: str, disc: str, num: str) -> str:
    t = TYPE_ALIASES.get(type_.upper(), type_.upper())
    return f"{t}-{disc.upper()}-{num}"


def family(key: str):
    """(type, discipline, integer value) of a key: 66, 066, 0066 and 00066 are one family; None when the number is
    not plain digits."""
    parts = key.split("-")
    if len(parts) == 3 and parts[2].isdigit():
        return (parts[0], parts[1], int(parts[2]))
    return None


def build_families(logged) -> dict:
    """{family: sorted logged keys} for a set of logged keys."""
    out: dict = {}
    for k in logged:
        f = family(k)
        if f is not None:
            out.setdefault(f, []).append(k)
    return {f: sorted(ks) for f, ks in out.items()}


def resolve_logged(key: str, logged, families: dict | None = None) -> tuple[str, list[str]]:
    """THE rule for a typed key against the keys MASTER LOGS holds:
    - the exact key is logged: ("exact", [key]);
    - else exactly one logged key has the same family (same prefix, same integer): ("one", [it]);
    - else two or more: ("ambiguous", [them]); none: ("none", []).
    A key only a mail mentions is never an answer: it is "none"."""
    if key in logged:
        return "exact", [key]
    f = family(key)
    if f is None:
        return "none", []
    same = (families if families is not None else build_families(logged)).get(f, [])
    if len(same) == 1:
        return "one", list(same)
    return ("ambiguous", list(same)) if same else ("none", [])


def mail_belongs(mail_key: str, logged_key: str, logged, families: dict | None = None) -> bool:
    """A mail filed under `mail_key` belongs to the logged item `logged_key` on an exact key match, or when the
    mail's family holds exactly one logged key (and it is this one). With twins and no exact match it belongs
    to none."""
    if mail_key == logged_key:
        return True
    f = family(mail_key)
    if f is None or f != family(logged_key):
        return False
    same = (families if families is not None else build_families(logged)).get(f, [])
    return len(same) == 1 and same[0] == logged_key


def number_spellings(key: str) -> list[str]:
    """The other spellings of the key's number (66 / 066 / 0066 / 00066), for the mail index lookup."""
    parts = key.split("-")
    if len(parts) != 3 or not parts[2].isdigit():
        return []
    m = parts[2].lstrip("0") or "0"
    return [f"{parts[0]}-{parts[1]}-{x}" for x in dict.fromkeys([m, m.zfill(3), m.zfill(4), m.zfill(5)])
            if x != parts[2]]


def collapse_extra_zero(keys) -> dict[str, str]:
    """{5-digit key: its 4-digit key} for every 5-digit key with a typed extra zero whose 4-digit twin is NOT
    in `keys`: one document written two ways collapses, two documents that both exist stay two."""
    have = set(keys)
    out = {}
    for k in have:
        parts = k.split("-")
        if len(parts) == 3 and len(parts[2]) == 5 and parts[2].startswith("0") and parts[2].isdigit():
            four = f"{parts[0]}-{parts[1]}-{parts[2][1:]}"
            if four not in have:
                out[k] = four
    return out


_CODE_TAIL = re.compile(r"^code[a-dx]$", re.I)                 # "...-0046-CodeC": a status code on the file name
_REV3_OK = re.compile(r"^0(?:[0-2]\d|30)$")                       # a three-digit revision: leading 0, up to 030


def _short_form(parts: list):
    """A bare three-part reference of a type the project does not list (ABC-DEF-0042): no revision, no tails."""
    if len(parts) == 3 and parts[2].isdigit() and len(parts[2]) <= 5 and parts[0].isalpha() and 2 <= len(parts[0]) <= 3 \
            and parts[1].isalpha() and 2 <= len(parts[1]) <= 4:
        key = ref_key(parts[0], parts[1], parts[2])
        return key, key.split("-")[0], parts[1].upper(), False, None
    return None


def _parse_token_v1(parts: list):
    """The first parser (before 24 Nov 2026), kept so a re-parse can tell which stored keys it produced."""
    if not parts[-1].isdigit() or len(parts[-1]) > 5:
        return None
    for i, p in enumerate(parts[:-2]):
        if p.upper() in _KNOWN and parts[i + 1].isalpha() and 2 <= len(parts[i + 1]) <= 4:
            key = ref_key(p, parts[i + 1], parts[-1])
            return key, key.split("-")[0], parts[i + 1].upper(), len(parts) > 3, None
    return _short_form(parts)


def _parse_token_v2(parts: list):
    """The second parser (first fix of the revision after the number): it took the LAST part as the number whenever the
    part before it was not a plausible revision pair ('...-0005-031' -> MAT-ARC-031) and stripped a dash revision from
    any token. Kept for the same reason."""
    dash_rev = None
    if len(parts) >= 4 and _CODE_TAIL.match(parts[-1]):
        parts = parts[:-1]
    if len(parts) >= 4 and parts[-1].isdigit() and parts[-2].isdigit() and 3 <= len(parts[-2]) <= 5 \
            and (len(parts[-1]) <= 2 or (len(parts[-1]) == 3 and _REV3_OK.match(parts[-1]))):
        dash_rev = parts[-1]
        parts = parts[:-1]
    if not parts[-1].isdigit() or len(parts[-1]) > 5:
        return None
    for i, p in enumerate(parts[:-2]):
        if p.upper() in _KNOWN and parts[i + 1].isalpha() and 2 <= len(parts[i + 1]) <= 4:
            key = ref_key(p, parts[i + 1], parts[-1])
            return key, key.split("-")[0], parts[i + 1].upper(), len(parts) > 3 or dash_rev is not None, dash_rev
    return _short_form(parts)


def _parse_token(token: str, legacy: bool = False):
    """(key, ref_type, discipline, is_full, revision typed after a dash or None) or None.

    A reference needs a known type and a discipline ("SD-MEC", "MAT-ARC"); only then are the tails read:
      * a consultant status code may close the name ("...-0046-CodeC", Code A-D or X);
      * "-Rev-01" / "-R-01" after the number is the revision;
      * a group of up to three digits straight after a 3-5 digit number is that reference's revision when it is 1-2
        digits or 3 digits with a leading 0 up to 030 ("...-AA-BB-0046-00" is SD-MEC-0046 rev 00, not "SD-MEC-00");
        any other such group ("...-0005-031", "...-0046-100") is NOT a revision and NEVER the number: the number is the
        3-5 digit part before it, with no revision.
    Tokens without a known type ("BS-EN-206-1", "ISO-IEC-17025-05") read as no reference. `legacy` = the older parsers'
    readings (both of them), for zevbot.dc.indexdb.reparse_refs."""
    parts = token.split("-")
    if legacy:
        return [r for r in (_parse_token_v1(parts), _parse_token_v2(parts)) if r]      # a LIST: both older readings
    known = next((i for i, p in enumerate(parts[:-2])
                  if p.upper() in _KNOWN and parts[i + 1].isalpha() and 2 <= len(parts[i + 1]) <= 4), None)
    if known is None:
        return _short_form(parts)
    rev = None
    while True:
        if len(parts) >= known + 4 and _CODE_TAIL.match(parts[-1]):
            parts = parts[:-1]
        elif len(parts) >= known + 5 and parts[-2].upper() in ("REV", "R") and parts[-1].isdigit() and len(parts[-1]) <= 3:
            rev = rev or parts[-1]
            parts = parts[:-2]
        else:
            break
    last = parts[-1]
    if not last.isdigit():
        return None
    if len(parts) >= known + 4 and parts[-2].isdigit() and 3 <= len(parts[-2]) <= 5 and len(last) <= 3:
        if len(last) <= 2 or _REV3_OK.match(last):
            rev = rev or last
        parts = parts[:-1]
        last = parts[-1]
    if len(last) > 5:
        return None
    key = ref_key(parts[known], parts[known + 1], last)
    return key, key.split("-")[0], parts[known + 1].upper(), len(token.split("-")) > 3 or rev is not None, rev


def parse_ref(text: str):
    """First ref in text -> dict(key, ref_type, discipline, rev) or None."""
    found = parse_refs(text)
    return found[0] if found else None


def parse_refs(text: str, legacy: bool = False) -> list[dict]:
    out, seen = [], set()
    for m in _TOKEN_RE.finditer(text or ""):
        found = _parse_token(m.group(1), legacy)
        for p in (found if legacy else [found]):          # legacy = a list: both older readings
            if not p:
                continue
            key, rtype, disc, full, dash_rev = p
            rev = (m.group(2) or dash_rev) if full else None
            if (key, rev) in seen:
                continue
            seen.add((key, rev))
            out.append({"key": key, "ref_type": rtype, "discipline": disc, "rev": rev})
    return out


def rev_num(v) -> int:
    """'2', '02', 'R2', 'Rev.02', 'rev 2' -> 2; a letter revision or a blank -> -1 (unknown)."""
    m = re.match(r"^\s*(?:rev(?:ision)?\b|r(?=[\s.\-_:#]*\d))?[\s.\-_:#]*(\d+)", str(v if v is not None else ""), re.I)
    return int(m.group(1)) if m else -1


_SPACED_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(sorted(_KNOWN, key=len, reverse=True)) +
                        r")((?:\s*-\s*|\s+))([A-Za-z]{2,4})((?:\s*-\s*|\s+))(\d{1,5})(_\d{1,3})?(?![A-Za-z0-9])", re.I)


def _close_gaps(text: str) -> str:
    """'PRJ-AREA-MS-ELE- AA-BB-0004' (a reference pasted with the log's stray space) -> one token, only when
    the pieces are not a reference alone and the joined token is one with a known type."""
    words, out, i = text.split(" "), [], 0
    while i < len(words):
        t = words[i]
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if nxt and len(t) > 3 and (t.endswith("-") or nxt.startswith("-")) and not parse_refs(t):
            joined = parse_refs(t + nxt)
            if joined and joined[0]["ref_type"] in _KNOWN | set(TYPES):
                out.append(t + nxt)
                i += 2
                continue
        out.append(t)
        i += 1
    return " ".join(out)


def normalize_query_refs(text: str, disciplines) -> str:
    """Chat spellings of a reference become the hyphenated form: 'ncr hse 0006' -> 'NCR-HSE-0006', 'mat lan 9' ->
    'MAT - LAN - 0009' -> 'MAT-LAN-0009'. Only when the middle word is a discipline that exists
    in the log ('ms word 2010' stays text), and only when the text has a space in it. Also closes the log's stray
    space inside a pasted reference."""
    disc = {str(d).upper() for d in disciplines or ()}

    def fix(m):
        if m.group(3).upper() not in disc:
            return m.group(0)
        if not re.search(r"\s", m.group(0)):
            return m.group(0)  # already hyphenated: parse_refs reads it as typed
        num = m.group(5)  # as typed: "31" may be 031 or 0031 in the log, so the lookup pads and asks when both exist
        return f"{m.group(1).upper()}-{m.group(3).upper()}-{num}{m.group(6) or ''}"
    return _SPACED_RE.sub(fix, _close_gaps(text or ""))
