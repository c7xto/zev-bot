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


_SEP = r"[-\u2010-\u2015\u2212\uff0d_/.:\\]+"                    # typed or pasted between the parts of a reference
_TYPE_RX = "(?:" + "|".join(sorted(_KNOWN, key=len, reverse=True)) + ")"
_SPACED_RE = re.compile(rf"(?<![A-Za-z0-9])({_TYPE_RX})((?:\s*{_SEP}\s*|\s+))([A-Za-z]{{2,4}})((?:\s*{_SEP}\s*|\s+))"
                        r"(\d{1,5})(_\d{1,3})?(?![A-Za-z0-9])", re.I)
_PIECE = re.compile(rf"(?<![A-Za-z0-9])({_TYPE_RX}{_SEP}[A-Za-z]{{2,4}}"
                    rf"(?:{_SEP}(?!{_TYPE_RX}{_SEP}[A-Za-z]{{2,4}}(?:{_SEP}|#))[A-Za-z]+)*?)({_SEP}#?|#)(\d{{1,5}})"
                    rf"(?:{_SEP}(R(?:EV)?(?:{_SEP})?)?(\d{{1,2}}|0\d\d))?(?![A-Za-z0-9])", re.I)
_BROKEN_REF = re.compile(rf"(?<![A-Za-z0-9]){_TYPE_RX}{_SEP}([A-Za-z]{{2,4}})(?![A-Za-z])"
                         rf"(?:(?!{_SEP}{_TYPE_RX}{_SEP}[A-Za-z]{{2,4}}(?![A-Za-z]))[^\s,;\u060c\u061b])*", re.I)
# a reference in its plain form, then what may follow it: its revision ("R0", "(rev 0)", "_00", "/00"), or another number
_HEAD = rf"(?<![A-Za-z0-9])({_TYPE_RX}-([A-Za-z]{{2,4}}))((?:-[A-Za-z]+)*-\d{{1,5}})"
_REV_AFTER = re.compile(_HEAD + r"(_|-(?=\d{1,2}(?![\d/]|-\d))|/(?=0\d?(?!\d|[/.\-](?:[1-9]|\d\d?(?!\d))))"
                        r"|(?:\s*[-/\u2010-\u2015\u2212]\s*|[.:])(?=00(?!\d|:|[\s./-]*[1-9]))"           # "- 00", ".00": no date or time
                        r"|[\s,(]+(?:(?:REV(?:ISION)?|VERSION)[\s.\-:#]*|R[.\-]?|(?:ال)?مراجعة\s*(?:رقم\s*)?))"
                        r"(\d{1,3})\)?(?![A-Za-z0-9])", re.I)
_NO_NUMBER = re.compile(rf"(?<![A-Za-z0-9])({_TYPE_RX}-[A-Za-z]{{2,4}})-(?={_TYPE_RX}-[A-Za-z]{{2,4}}-\d)", re.I)
_REV_BEFORE = re.compile(rf"\b(?:R|VERSION\s*)(\d{{1,2}})(?=\s+(?:of|for)\s+(?:[A-Za-z0-9]+-)*{_TYPE_RX}-)", re.I)
_REV_OPT = r"(?:-Rev-\d{1,3}|-\d{1,2}(?!\d))?"
_TO = r"(?:\b(?:up\s*)?(?:to|till|until|through|thru)\b|إلى|الى|لغاية|لحد|حتى)"
_LINK = (rf"\s*(?:[/\\&,;+\u060c]|\b(?:and|or|vs)\b|{_TO}|\u0648)(?:[\s&,]|\b(?:and|or)\b|{_TO}|\u0648)*"
         r"|\s*[-_\u2010-\u2015\u2212]\s*|\s+")
_NUM_AFTER = re.compile(_HEAD + rf"({_REV_OPT})({_LINK})(?:#|no\.?\s*)?"
                        r"(?!\d{1,2}([/.\-])\d{1,2}\6\d{2,4})(\d{2,5})(?![A-Za-z0-9]|\s+[1-9])", re.I)      # no date, no phone
# what may stand after a number that does not start with 0: the end, punctuation, a link, a revision, the question word
_NUM_END = re.compile(rf"\s*(?:$|[?!,;:)\u060c\u061b\u061f]|\.(?!\d)|[/\\&+_-]|\b(?:and|or|vs|approved|status)\b|{_TO}|\u0648"
                      r"|\(?R(?:EV)?[\s.\-:#]*\d|معتمد|موافق|حالة|الحالة)", re.I)
_YEAR = re.compile(r"20(?:2\d|3[0-5])")
_RANGE = re.compile(_HEAD + rf"{_REV_OPT}\s*(?:{_TO}|[-\u2010-\u2015\u2212])\s*(?:[A-Za-z0-9]+-)*{_HEAD}", re.I)
_BETWEEN = re.compile(rf"(?:\bbetween\b|بين)\s+(?:[^\W\d]+\s+){{0,2}}(?:[A-Za-z0-9]+-)*{_HEAD}", re.I)


def _plain_hyphens(m) -> str:
    """One reference as typed -> its plain form: 'SD_ELE_0012' -> 'SD-ELE-0012', 'SD/ELE/0012-R1' -> 'SD-ELE-0012-Rev-1'
    (the revision stays on its own reference). One that parse_refs reads already stays as typed. No discipline check."""
    head, sep, num, r, rev = m.groups()
    if not r and sep == "-" and re.fullmatch(r"[A-Za-z]+(?:-[A-Za-z]+)+", head):
        return m.group(0)
    return f"{re.sub(_SEP, '-', head)}-{num}" + (f"-Rev-{rev}" if rev else "")


def _attach(text: str, disc: set) -> str:
    """What follows a reference goes with it: 'SD-ELE-0012 R0' -> 'SD-ELE-0012-Rev-0', and a number joined to it is a
    reference too: 'SD-ELE-0012/0013' -> 'SD-ELE-0012 SD-ELE-0013'; a range keeps its "to" (is_range)."""
    def rev(m):
        short = len(m[3].rsplit("-", 1)[1]) < 3
        if m[2].upper() not in disc or m[4] == "-" and not short or m[4] in (".", ":") and short:
            return m[0]                              # "-0046-00" is read as typed; "12:00" is a time
        return f"{m[1]}{m[3]}-Rev-{m[5]}"

    def number(m):
        """Strict: written with the same number of digits as the first; anything else is no reference and stays text."""
        first, link, num = m[3].rsplit("-", 1)[1], m[5].strip(), m[7]
        to, dash = bool(re.search(_TO, link, re.I)), bool(re.match(r"[-_\u2010-\u2015\u2212]", link))
        if dash and link == m[5] and len(first) > 2 and len(num) > 3:
            ok = True                                # "0042-00077" in one piece: both are numbers
        elif len(num) != len(first) or len(num) < (2 if to else 3):
            ok = False
        else:
            ok = num[0] == "0" or bool(link) and not _YEAR.fullmatch(num) and bool(_NUM_END.match(m.string, m.end()))
        if not ok or m[2].upper() not in disc:
            return m[0]
        between = " to " if (to or dash) and abs(int(num) - int(first)) > 1 else " "
        return f"{m[1]}{m[3]}{m[4]}{between}{m[1]}-{num}"

    text, before = _REV_BEFORE.sub(r"rev \1", _NO_NUMBER.sub(r"\1 ", text)), None
    while text != before:                            # each round reads the next number of "0012 R0, 0013 and 0014"
        before = text
        text = _NUM_AFTER.sub(number, _REV_AFTER.sub(rev, text))
    # a pasted file name goes on after the revision: "_01-Door details", "_01-05-11-2026"
    return re.sub(r"(-Rev-\d{1,3})-(?=[A-Za-z]|\d{1,2}-\d{1,2}-\d{2,4})", r"\1 ", text)


def is_range(text: str) -> bool:
    """True when a normalised question joins two references by "to" with others between them ('SD-ELE-0001 to 0005'),
    or asks for what is "between" two of them."""
    return any(m[1].upper() != m[4].upper() or abs(int(m[3].rsplit("-", 1)[1]) - int(m[6].rsplit("-", 1)[1])) > 1
               for m in _RANGE.finditer(text or "")) \
        or bool(len(parse_refs(text)) > 1 and _BETWEEN.search(text))


def broken_refs(text: str, disciplines) -> list[str]:
    """Pieces that start like a reference (known type, logged discipline, a digit) but cannot be read as one
    ('SD-ELE-0012X'): they are named as not found, never searched as a title."""
    disc = {str(d).upper() for d in disciplines or ()}
    return [m.group(0).rstrip("?!.:)\u061f") for m in _BROKEN_REF.finditer(text or "")
            if m.group(1).upper() in disc and re.search(r"\d", m.group(0)) and "#" not in m.group(0)
            and not parse_refs(m.group(0))]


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


def has_ref(text: str) -> bool:
    """A reference in any spelling read without the log: 'SD_ELE_0012', 'SD/ELE/0012', 'SD-ELE-0012-R1' (the router).
    One inside a path or a link ('C:/Docs/SD/ELE/0012.pdf') is read only as before."""
    t = text or ""
    return bool(parse_refs(_PIECE.sub(
        lambda m: m.group(0) if t[:m.start()].endswith(("/", "\\")) else _plain_hyphens(m), t)))


def normalize_query_refs(text: str, disciplines) -> str:
    """Chat spellings of a reference become the hyphenated form: 'ncr hse 0006' -> 'NCR-HSE-0006', 'mat lan 9' ->
    'MAT - LAN - 0009' -> 'MAT-LAN-0009'. Only when the middle word is a discipline that exists
    in the log ('ms word 2010' stays text). Long dashes, underscores, slashes, dots, a revision after the reference
    ("-R1", " R1") and more numbers joined to it ("0012/0013") are read too.
    Also closes the log's stray space inside a pasted reference."""
    disc = {str(d).upper() for d in disciplines or ()}

    def fix(m):
        if m.group(3).upper() not in disc:
            return m.group(0)
        if re.fullmatch(r"[A-Za-z0-9]+-[A-Za-z]+-\d+(?:_\d+)?", m.group(0)):
            return m.group(0)  # already hyphenated: parse_refs reads it as typed
        num = m.group(5)  # as typed: "31" may be 031 or 0031 in the log, so the lookup pads and asks when both exist
        return f"{m.group(1).upper()}-{m.group(3).upper()}-{num}{m.group(6) or ''}"
    return _attach(_SPACED_RE.sub(fix, _close_gaps(_PIECE.sub(_plain_hyphens, text or ""))), disc)
