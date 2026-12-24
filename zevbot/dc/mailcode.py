"""The consultant's review code from a return mail's subject: OFF by default (MASTER LOGS is the only code source).

Measured on the real index (14 Nov 2026, 1,226 consultant return mails): 0 subjects carry a labelled code ("Code X",
"Status X"); 18 end in a lone letter A-D, and in every one that letter is a part / zone name ("Part B"), not a code.
Two rounds of pattern-guessing still produced codes from text like "(Code B) not accepted" or "HS-Code A" (Fable reviews
of 769c805 / dd2f9e3), so the feature is disabled: `gmail.text_codes` (config) must be true for anything to happen.

Even when switched on, exactly ONE template is accepted, anchored over the whole subject:

    RE: <full reference>_<NN> - Code <A|B|C|D>          ("RE: " optional, once; nothing before or after)

and only when that reference is the mail's one reference key. The snippet is never a source. The code is stored
without a revision, marked `"src": "mail_text"`; zevbot.dc.gmail hands it out as `text_status` (never `status`), and
zevbot.dc.service._text_code_ok uses it only for a revision whose return MASTER LOGS already holds, dated within the
same-event window, with no decision. Everywhere else it is ignored.
"""
from __future__ import annotations

import json
import re
import sqlite3

TEXT_SOURCE = "mail_text"
# The whole subject must be the template (fullmatch: no trailing newline, nothing before or after). The reference is
# pinned to the project's 7-segment shape PROJECT-SITE-TYPE-DISC-FROM-TO-NNNN, so a prefixed token ("X-<ref>")
# cannot match, and its own TYPE-DISC-NNNN must be the mail's key.
_TEMPLATE = re.compile(r"(?:RE: )?(?P<ref>[A-Z0-9]+-[A-Z0-9]+-(?P<type>[A-Z]{2,4})-(?P<disc>[A-Z]{2,4})-[A-Z0-9]+-"
                       r"[A-Z0-9]+-(?P<num>\d{1,5}))_(?P<rev>\d{1,3}) - Code (?P<code>[A-D])")


def enabled(cfg: dict | None) -> bool:
    g = (cfg or {}).get("gmail") if isinstance((cfg or {}).get("gmail"), dict) else {}
    return g.get("text_codes") is True


def extract(subject: str, snippet: str, refs: list[str]) -> dict | None:
    """{ref_key: {"status": code, "src": "mail_text"}} when the subject is exactly the template above and its
    reference is the mail's one key; else None. `snippet` is accepted for the call shape and never read."""
    from zevbot.dc.refs import parse_refs, ref_key
    keys = list(dict.fromkeys(refs or []))
    m = _TEMPLATE.fullmatch(subject or "")
    if len(keys) != 1 or m is None:
        return None
    own = ref_key(m.group("type"), m.group("disc"), m.group("num"))
    parsed = parse_refs(m.group("ref"))
    if own != keys[0] or len(parsed) != 1 or parsed[0]["key"] != keys[0]:
        return None
    return {keys[0]: {"status": m.group("code"), "src": TEXT_SOURCE}}


def backfill(con: sqlite3.Connection, on: bool = False) -> int:
    """With `on` (gmail.text_codes), set the code on consultant return mails that have none yet. A status already
    stored (a --statuses file) is never changed; instruction-like mails are skipped. -> mails given a code (0 when off)."""
    if not on:
        return 0
    from zevbot.dc.gmail import is_injection
    rows = con.execute("select message_id, subject, snippet, refs from gmail where direction='return' "
                       "and (status is null or status = '')").fetchall()
    n = 0
    with con:
        for mid, subj, snip, refs in rows:
            if is_injection(subj or "") or is_injection(snip or ""):
                continue
            try:
                keys = [str(k).upper() for k in json.loads(refs or "[]")]
            except (TypeError, ValueError):
                continue
            st = extract(subj or "", "", keys)
            if st:
                con.execute("update gmail set status=? where message_id=? and (status is null or status='')",
                            (json.dumps(st), mid))
                n += 1
    return n
