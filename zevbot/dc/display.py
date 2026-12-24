"""WhatsApp text for DC answers, in the one house style (zevbot/housestyle.py): a bold heading with one or two emojis,
labelled icon rows, lists going down one item per line, whole titles, an italic footer. Plain-word statuses.

Never shows raw status codes or email text. Every reply is kept under MAX_CHARS. Only the update
mode ("any update on X") shows a short line when MASTER LOGS and email disagree (owner decision);
the other displays never do. A date taken from the mail instead of MASTER LOGS carries "(from email)" (QA-11).
"""
from __future__ import annotations

import datetime as _dt
import re

from zevbot import housestyle as HS
from zevbot import profile as P
from zevbot.dc.codes import NOT_RECORDED, PENDING, is_decided, is_ncr_type, plain_status, status_code
from zevbot.dc.cutoff import DUBAI, unspecified

MAX_CHARS = HS.MAX_CHARS
# lists leave room for the data-age note the service may add (never cut by it): the longest, both ages stale and
# counted in days, is 128 characters plus its newline (tests/zevbot/test_pro_design.py checks the reserve)
NOTE_RESERVE = 160
LIST_BUDGET = MAX_CHARS - NOTE_RESERVE
MAX_UPDATE = 3
DEFAULT_CONSULTANT = P.get_str("project.consultant_name")  # the profile's name for the consultant; config dc.consultant_name overrides
ICON_LOCK = "\U0001F512"
REFUSED = HS.card(ICON_LOCK, "Admins only", footer="Sorry, Document Control lookups are available to admins only.")
WRITE_REFUSAL = HS.card(ICON_LOCK, "Read-only access",
                        [(HS.ICON_NOTE, "Note", "I can only read the Document Control logs, not change them.")],
                        footer="Please update the workbook in Excel; I check it for changes every 10 minutes.")
UNAVAILABLE = HS.card(HS.ICON_WARN, "Logs unavailable",
                      footer="I can't read the Document Control logs right now. Please try again later.")
AMBIGUOUS = HS.card(HS.ICON_ASK, "Which document do you mean?",
                    footer=f"Please send a title word (for example {P.get_str('examples.topic_word')}) or a reference.")


def fmt_date(v) -> str:
    """'2026-10-12' or a date -> '12 Oct 2026'; '' when empty or unreadable."""
    if not v:
        return ""
    try:
        d = v if isinstance(v, _dt.date) else _dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return ""
    return f"{d.day} {d:%b %Y}"


def fmt_time(dt: _dt.datetime) -> str:
    """Dubai 12-hour time, e.g. '29 Oct, 5:12 PM'."""
    return f"{dt.day} {dt:%b}, " + dt.strftime("%I:%M %p").lstrip("0")


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: max(0, n - 1)].rstrip() + "…"


def _words_cut(s: str, n: int) -> str:
    """At most n characters, cut between words with no mark (a heading or a search label is never cut with '…')."""
    s = " ".join(str(s or "").split())
    if len(s) <= n:
        return s
    cut = s[:n]
    return cut[: cut.rfind(" ")].rstrip(" ,-:;(") if " " in cut and not s[n].isspace() else cut.rstrip()


def _quote(s: str) -> str:
    return _words_cut(str(s or "").replace("'", "").replace("*", "").replace("_", " "), 60) or "that"


def status_words(rec: dict) -> str:
    """The item's status in director words: "Returned, code not logged yet" / "Awaiting decision" for the two
    undecided states, the plain decision words otherwise."""
    from zevbot.dc.codes import DIRECTOR_WORDS
    if rec.get("code_pending"):
        return DIRECTOR_WORDS[PENDING]
    w = plain_status(rec.get("status_raw"), rec.get("ref_type"))
    if w == NOT_RECORDED and rec.get("returned"):
        return DIRECTOR_WORDS[PENDING]               # returned with no code: the headline's words, not "awaiting"
    return DIRECTOR_WORDS.get(w, w)


def status_line(rec: dict, today: _dt.date | None = None, consultant: str = "") -> str:
    """Status words + "(Code B)" for a submittal decision, + days with the consultant while it waits."""
    from zevbot.dc.answers import code_tag
    code = _code(rec)
    out = status_words(rec) + code_tag(code, rec.get("ref_type"))
    days = days_with_consultant(rec, today)
    if days is not None:
        who = consultant or DEFAULT_CONSULTANT
        out += f" ({days} days with {who}, no approval date known)" if code == "UR" or not code else \
            f" ({days} days with {who})"
    return out


def days_with_consultant(rec: dict, today: _dt.date | None) -> int | None:
    """Days since the submission while the item still waits (under review / on hold / no status, not returned)."""
    if today is None or rec.get("returned") or rec.get("code_pending") or rec.get("withdrawn"):
        return None
    code = _code(rec)
    if code not in ("UR", "HOLD", ""):
        return None
    try:
        sent = _dt.date.fromisoformat(str(rec.get("sent") or rec.get("consultant_received") or "")[:10])
    except ValueError:
        return None
    d = (today - sent).days
    return d if d >= 0 else None


def is_upcoming(v, today: _dt.date | None) -> bool:
    """A logged date after today (the log carries next working days): never stated as a fact that happened."""
    if not v or today is None:
        return False
    try:
        return _dt.date.fromisoformat(str(v)[:10]) > today
    except ValueError:
        return False


FROM_EMAIL = "(from email)"
# the mail's direction per card field, for the one Sunday rule (a consultant's return moves to Monday; ours is unruled)
FIELD_DIRECTION = {"sent": "submission", "returned": "return", "withdrawn": "withdrawal"}


def from_email(rec: dict, field: str) -> bool:
    """The date shown for `field` ('sent' / 'returned' / 'withdrawn') is the mail's EFFECTIVE date (the owner's cutoff
    rule already applied: zevbot.dc.cutoff) and MASTER LOGS holds no date for it, or a different one. When the effective
    date agrees with MASTER LOGS the log's date stands and the card says nothing (a 1-2 day gap to the raw mail time is
    the cutoff, not a difference)."""
    if field == "withdrawn":
        # the log holds a withdrawal in its returned column; the date is the mail's only when a withdrawal mail was read
        # and it is not the logged date
        return bool(rec.get("withdrawn")) and rec.get("withdrawn_email") is not None \
            and (rec.get("log") or {}).get("returned", "") != rec.get("withdrawn")
    return bool(rec.get(field)) and bool(rec.get("has_email")) \
        and (rec.get("log") or {}).get(field, "") != rec.get(field)


def _dated(rec: dict, field: str) -> str:
    """The date, then '(from email)' only when the mail's effective date still differs from MASTER LOGS. The raw sent
    time rides in the note when the cutoff moved the date or the owner has not ruled on that time (exact 16:00 / 10:00,
    a Sunday outgoing mail), so the effective date, the raw time and a formal receipt are never conflated."""
    out = fmt_date(rec.get(field))
    if not out or not from_email(rec, field):
        return out
    return f"{out} {email_note(rec, field)}"


def email_note(rec: dict, field: str, moved: bool = True) -> str:
    """'(from email)', or '(from email, 16 Oct, 4:30 PM)' with the raw sent time when the cutoff moved the date (only
    if `moved`; lists keep the plain note for a moved date) or the owner has not ruled on that time."""
    ev = rec.get(field + "_email")
    if ev is not None and ((moved and ev.date().isoformat() != rec.get(field))
                           or unspecified(ev, FIELD_DIRECTION.get(field))):
        return f"(from email, {fmt_time(ev)})"
    return FROM_EMAIL


def returned_text(rec: dict) -> str:
    if rec.get("returned"):
        return _dated(rec, "returned")
    if rec.get("returned_raw"):
        return "Not clear from the log"
    if rec.get("code_pending") or is_decided(rec.get("status_raw"), rec.get("ref_type")):
        return "Date not logged"
    return "Not yet"


def _rev(rec: dict) -> str:
    r = str(rec.get("rev") or "").strip()
    return f"Rev {r}" if r else "Rev not logged"


def relabel_note(rec: dict, today: _dt.date | None = None) -> str:
    """One line when the submission shown was mailed under another rev label than MASTER LOGS gives it."""
    r = rec.get("relabelled")
    if not r:
        return ""
    day = r.get("day") or r["date"]
    when = fmt_date(day)
    if today is not None and str(day)[:4] == str(today.year):
        when = when[:-5]
    if r.get("how") == "logged":
        return f"Email of {when} was labelled Rev {int(r['label']):02d}; MASTER LOGS has it as {_rev(rec)}."
    return f"Email of {when} was labelled Rev {int(r['label']):02d}; the consultant returned it as {_rev(rec)}."


def conflict_note(rec: dict, today: _dt.date | None = None, consultant: str = "") -> str:
    """The single short line naming what the sources disagree on for this revision, which one was trusted and
    why ('' when they agree). One line at most per answer."""
    c = rec.get("note") or ({"kind": "rev_label_slip"} if rec.get("relabelled") else None)
    if not c:
        return ""
    k, rt = c["kind"], rec.get("ref_type")
    if k == "rev_label_slip":
        return relabel_note(rec, today)
    if k == "code_disagree":
        return (f"Return mail of {_short(c.get('day') or c.get('date'), today)} says {plain_status(c['mail'], rt)}; "
                f"MASTER LOGS says {plain_status(c['log'], rt)}, and MASTER LOGS is the record used.")
    if k == "mail_for_other_ref":
        return f"A later mail with a higher revision label belongs to {c['other']} (same title, logged as submitted within two days), not this item."
    if k == "rev_jump":
        return (f"Email of {_short(c.get('day') or c.get('date'), today)} is labelled Rev {int(c['rev']):02d}, but "
                f"MASTER LOGS' latest is Rev {int(c['top'])}; no source has the revisions in between.")
    if k == "log_duplicate_row":
        return (f"MASTER LOGS lists {_rev(rec)} more than once: {plain_status(rec.get('status_raw'), rt)} is shown, "
                f"another row says {plain_status(c['other'], rt)}.")
    if k == "return_before_submission":
        return (f"MASTER LOGS return date {_short(c['log_returned'], today)} is before its submission date "
                f"{_short(c['log_sent'], today)}; one of the two dates may be a typo.")
    if k == "withdrawn_then_reissued":
        if c.get("how") == "reopened":
            return (f"MASTER LOGS shows {_rev(rec)} withdrawn on {_short(c['withdrawn'], today)}; it was sent again on "
                    f"{_short(c['day'], today)} (email).")
        if c.get("reissued") and rec.get("sent") != c["reissued"]:
            return (f"Email of {_short(c['withdrawn'], today)} withdrew {_rev(rec)}; it was sent again on "
                    f"{_short(c['day'], today)}, and MASTER LOGS still shows the first submission.")
        return f"{_rev(rec)} was withdrawn and sent again; the reissue is shown."
    return ""


def _short(v, today) -> str:
    out = fmt_date(v)
    if out and today is not None and str(v)[:4] == str(today.year):
        out = out[:-5]
    return out


def email_line(gmail_info: dict) -> str | None:
    """One line when email data is stale or missing; None when it was used."""
    if gmail_info.get("fresh"):
        return None
    last = gmail_info.get("last_sync")
    if last is not None:
        d = last.astimezone(DUBAI).date()
        return f"Email data last updated {fmt_date(d)}; this answer uses MASTER LOGS only."
    return "Email data is not available; this answer uses MASTER LOGS only."


def mail_line(gmail_info: dict) -> str | None:
    """'Mail checked up to 12 Nov 21:30' (Dubai time of the last mail sync) when email data was used; None
    otherwise. Shown where the freshness of mail matters: update answers, 'not found', and an item that has
    not been returned yet."""
    if not gmail_info.get("fresh") or gmail_info.get("last_sync") is None:
        return None
    d = gmail_info["last_sync"].astimezone(DUBAI)
    return f"Mail checked up to {d.day} {d:%b} {d:%H:%M}"


def freshness(gmail_info: dict, relevant: bool = True) -> str | None:
    """The stale / missing email note only. The routine "Mail checked up to ..." line is no longer shown: like the
    MASTER LOGS note, the mail's age appears only when it is over 24 h old (the service's one data-age note)."""
    return email_line(gmail_info)


def add_note(text: str, note: str, limit: int = MAX_CHARS) -> str:
    """One more note row on a finished card, before its italic footer (the data-age note): never after the footer."""
    note = re.sub(r"^(?:Note|ملاحظة):\s*", "", " ".join(str(note or "").split()))
    if not note:
        return text
    row = HS.row(HS.ICON_NOTE, "Note", note)
    lines = text.split("\n")
    if len(lines) > 2 and lines[-1].startswith("_") and lines[-1].endswith("_") and not lines[-2].strip():
        at = len(lines) - 2                          # right above the blank line that precedes the footer
        lines[at:at] = ["", row] if lines[at - 1].startswith("•") else [row]   # never glued to the last bullet
    else:
        lines.append(row)
    return cap("\n".join(lines), limit)


def cap(text: str, limit: int = MAX_CHARS) -> str:
    """A card that is too long loses its last rows, never its heading or its italic footer, and is never cut with a
    mark: the finished messages are built to fit, this is the last resort."""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    foot = lines.pop() if len(lines) > 2 and lines[-1].startswith("_") and lines[-1].endswith("_") else None
    tail = ["", foot] if foot else []
    while len(lines) > 1 and len("\n".join(lines + tail)) > limit:
        lines.pop()
        while len(lines) > 1 and not lines[-1].strip():
            lines.pop()
    return "\n".join(lines + tail)


def _code(rec: dict) -> str:
    return "" if rec.get("code_pending") else status_code(rec.get("status_raw"), rec.get("ref_type"))


def headline(rec: dict, today: _dt.date | None = None) -> tuple[str, str]:
    """(headline words, icon) that follow the item's real state, e.g. ('withdrawn', '🚫'). A submission dated after
    today is "upcoming submission", never "submitted" (#7e)."""
    from zevbot.dc.emoji import ICON_SUBMITTED, status_icon  # lazy: emoji imports this module
    code = _code(rec)
    if code in ("UR", "") and not rec.get("returned") and not rec.get("code_pending")             and is_upcoming(rec.get("sent"), today):
        return "upcoming submission", ICON_SUBMITTED
    if rec.get("code_pending"):
        return status_words(rec).lower(), status_icon(PENDING)
    if code == "UR":
        return ("submitted, under review" if rec.get("sent") else "under review"), status_icon("under review")
    if code:  # withdrawn, approved, approved as noted, revise & resubmit, not approved, open, closed ...
        words = status_words(rec)
        return words.lower(), status_icon(words)
    if rec.get("returned"):
        words = "returned, status not clear from the log" if rec.get("status_raw") else "returned, code not logged yet"
        return words, status_icon(PENDING)
    if rec.get("sent"):
        return "submitted, not returned yet", ICON_SUBMITTED
    return "no submission date logged", ""


def single(rec: dict, label: str, earlier: list[dict], today: _dt.date, gmail_info: dict, lead: str = "",
           consultant: str = "") -> str:
    words, icon = headline(rec, today)
    # the heading is the first line: the topic and the state, or the verdict itself for a yes / no question
    lead = " ".join(str(lead or "").split())
    verdict_heading = bool(lead) and len(lead) <= 110
    heading = lead.rstrip(".") if verdict_heading else f"{label}: {words}"
    rows = [(HS.ICON_REF, "Ref", f"{rec['ref']} ({_rev(rec)})")]
    if lead and not verdict_heading:
        rows.insert(0, (HS.ICON_ANSWER, "Answer", lead))
    title = clean_title(rec.get("title") or "")
    if rec.get("was"):
        rows.append((HS.ICON_TITLE, "Title", f"{title} (was: {clean_title(rec['was'])})"))
    elif title and (verdict_heading or title.strip().lower() != str(label).strip().lower()):
        rows.append((HS.ICON_TITLE, "Title", title))     # the heading already names it only when it carries the label
    if rec.get("sent") and is_upcoming(rec["sent"], today):
        rows.append((HS.ICON_DATE, "Submitted", f"dated {_dated(rec, 'sent')} (upcoming)"))
    elif rec.get("sent"):
        rows.append((HS.ICON_DATE, "Submitted", _dated(rec, "sent")))
    elif rec.get("consultant_received"):
        rows.append((HS.ICON_DATE, "Received by consultant", fmt_date(rec["consultant_received"])))
    else:
        rows.append((HS.ICON_DATE, "Submitted", "Not logged"))
    if _code(rec) == "W":
        rows.append((HS.ICON_DATE, "Withdrawn", _dated(rec, "withdrawn") or "Date not logged"))
    else:
        rows.append((HS.ICON_DATE, "Returned", returned_text(rec)))
    rows.append((HS.ICON_STATE, "Status", status_line(rec, today, consultant)))
    note = conflict_note(rec, today)
    if note:
        rows.append((HS.ICON_NOTE, "Note", note, True))
    if earlier:
        # one labelled row, then a plain bullet per earlier revision (bullet sub-rows carry no icon)
        rows.append((HS.ICON_DATE, "Earlier", [f"{_rev(r)} {status_words(r).lower()}" for r in earlier[-2:]], True))
    pending = _code(rec) != "W" and not rec.get("returned")
    stale = freshness(gmail_info, pending)
    if stale:
        rows.append((HS.ICON_NOTE, "Note", stale))     # the data-age warning is NEVER dropped (not droppable): Earlier goes first
    return HS.card(icon or HS.ICON_WARN, heading, rows, footer=f"Source: {rec['source']} (checked {fmt_date(today)})")


# list order of document types (owner: group by type); unknown types go last
TYPE_ORDER = P.get_strs("doctypes.display_order")
MAX_LIST = 8
# leading document-type words a title repeats from its reference ("Material Submittal of Supply of ...")
_TITLE_LEAD = re.compile(
    r"^(?:material\s+(?:submittal|submission|approval)|pre[-\s]?qualification|method\s+statement"
    r"(?:\s+and\s+risk\s+assessment)?|shop\s+drawings?|technical\s+submittal|request\s+for\s+information|"
    r"sample\s+submittal)\s*(?:of|for|-|:)?\s*(?:the\s+)?(?:supply\s+(?:of|and\s+installation\s+of)\s+)?",
    re.I)


# a supplier named in a title: "... - M/s Task FZC", "... by M/s.Danube Building Materials FZCO", "... by Ms Prime Tech."
_SUPPLIER = re.compile(r"\s*(?:[-\u2013,]\s*|\bby\s+|\bfrom\s+|\bsupplier\s*[:\-]\s*)M/?s\b\.?\s*(?P<name>.+?)\s*$", re.I)
_GENERIC = {"llc", "l.l.c", "fzco", "fzc", "fze", "est", "est.", "trading", "co", "co.", "ltd", "limited", "contracting",
            "company", "industries", "industry", "group", "international", "general", "building", "materials", "material",
            "landscape", "landscaping", "contractors", "contractor", "engineering", "electromechanical", "factory",
            "enterprises", "establishment", "corporation", "corp", "inc", "pvt", "gmbh", "and", "&", "for", "of"}
_ARTICLES = {"al", "el", "the"}


def split_supplier(title: str) -> tuple[str, str]:
    """(title without the supplier part, short supplier name or ''): 'Steel Doors - M/s Task FZC' -> ('Steel Doors',
    'Task'). The short name is its first one or two meaningful words (three after 'Al'); legal words are dropped."""
    t = " ".join(str(title or "").split())
    m = _SUPPLIER.search(t)
    if not m:
        return t, ""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'&.\-]*", m.group("name"))
    out = []
    for w in words:
        if w.strip(".").lower() in _GENERIC and out:
            break
        out.append(w.strip(".,"))
        if len(out) >= (3 if out[0].lower() in _ARTICLES else 2):
            break
    name = " ".join(x for x in out if x)
    return t[: m.start()].rstrip(" -\u2013,:"), name[:20]


def was_snippet(old: str, words, n: int = 26) -> str:
    """The part of an earlier title that matched the question: from one word before the first matching word
    ("…Basement Telephone System"), so the reader sees why the item was found; the start of the title when no word
    is found."""
    toks = " ".join(str(old or "").split()).split()
    lw = [re.sub(r"[^a-z0-9]", "", str(w).lower()) for w in (words or []) if len(str(w)) > 2]
    start = None
    for i, t in enumerate(toks):
        tl = re.sub(r"[^a-z0-9]", "", t.lower())
        if tl and any(w and (tl.startswith(w) or (len(tl) >= 4 and w.startswith(tl))) for w in lw):
            start = i
            break
    if start is None:
        return short_title(old, n)
    start = max(0, start - 1)
    s = " ".join(w.capitalize() if len(w) > 4 and w.isupper() and w.isalpha() else w for w in toks[start:])
    return ("…" if start else "") + clip_words(s, n - (1 if start else 0))


def short_title(title: str, n: int = 38) -> str:
    """Title without the document-type words its reference already says; shouted words in title case;
    cut only between words. A supplier named in the title ("M/s ...") is kept as a short bracket when the whole
    thing fits: 'HDPE Paver (Supplier)'."""
    t, supplier = split_supplier(title)
    rest = _TITLE_LEAD.sub("", t, count=1).strip(" -:,")
    t = rest or t
    t = " ".join(w.capitalize() if len(w) > 4 and w.isupper() and w.isalpha() else w for w in t.split())
    t = t[0].upper() + t[1:] if t else t
    bracket = f" ({supplier})" if supplier else ""
    if bracket and t and len(t) + len(bracket) <= n:
        return t + bracket
    return clip_words(t, n)


def clip_words(s: str, n: int) -> str:
    """At most n characters, cut between words ('…' marks the cut); never mid-word."""
    s = " ".join(str(s or "").split())
    if len(s) <= n:
        return s
    cut = s[: max(0, n - 1)]
    if " " in cut and not s[len(cut)].isspace():
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,-:;(") + "…"


def _short_date(v, today: _dt.date) -> str:
    out = fmt_date(v)
    if out and str(v)[:4] == str(today.year):
        out = out[: -5]  # '12 Nov 2026' -> '12 Nov' in the current year
    return out


def _rev_short(rec: dict) -> str:
    r = str(rec.get("rev") or "").strip()
    if r.isdigit():
        return f"Rev {int(r):02d}" if int(r) > 0 else ""
    return f"Rev {r}" if r else ""


def log_behind(rec: dict) -> bool:
    """Email shows this revision ahead of MASTER LOGS (not logged, or its return not logged yet)."""
    if not rec.get("has_email"):
        return False
    if not rec.get("has_log", True):
        return True
    log = rec.get("log") or {}
    return bool(rec.get("returned")) and not log.get("returned")


def list_state(rec: dict, today: _dt.date) -> str:
    """'Rev 02 returned 12 Nov, revise & resubmit' / 'submitted 19 Oct, under review' ..."""
    rev = _rev_short(rec)
    pre = rev + " " if rev else ""
    status = status_words(rec)
    low = status[0].lower() + status[1:] if status else status
    code = _code(rec)
    if code == "W":
        when = _short_date(rec.get("withdrawn"), today)
        return f"{pre}withdrawn {when}".rstrip() if when else f"{pre}withdrawn, date not logged"
    if is_ncr_type(rec.get("ref_type")):
        # the status column says open/closed; a return date alone is a reply, not a closure
        ret, sent = _short_date(rec.get("returned"), today), _short_date(rec.get("sent"), today)
        if ret:
            return f"{status} {ret}" if status.lower() == "closed" else f"{status}, replied {ret}"
        # the NCR/SOR date column is the contractor's corrective-action submission, not the issue date
        return f"{status}, response submitted {sent}" if sent else status
    if rec.get("returned") or rec.get("code_pending") or is_decided(rec.get("status_raw"), rec.get("ref_type")):
        when = _short_date(rec.get("returned"), today)
        if when and from_email(rec, "returned"):
            when += " " + email_note(rec, "returned", moved=False)
        if rec.get("code_pending"):
            return f"{pre}returned {when}, code not logged yet"
        if when and code == "R":
            return f"{pre}responded {when}"
        if when:
            from zevbot.dc.answers import code_tag
            return f"{pre}returned {when}, {low}{code_tag(code, rec.get('ref_type'))}"
        return f"{pre}{low}, return date not logged"
    if rec.get("sent"):
        verb = "resubmitted" if rev else "submitted"
        # "under review" only when the log says UR; an empty status (or a revision known only from mail) is
        # "not returned yet", and status words the legend does not know are quoted, never guessed
        sc, raw = status_code(rec.get("status_raw"), rec.get("ref_type")), str(rec.get("status_raw") or "").strip()
        if sc == "UR":
            tail = ", under review"
        elif sc:
            tail = f", {low}"
        else:
            tail = ", not returned yet" + (f" (log: {raw})" if raw else "")
        src = " " + email_note(rec, "sent", moved=False) if from_email(rec, "sent") else ""
        if is_upcoming(rec["sent"], today):
            return f"{pre}dated {_short_date(rec['sent'], today)} (upcoming){tail}"
        return f"{pre}{verb} {_short_date(rec['sent'], today)}{src}{tail}"
    if rec.get("status_raw"):
        return f"{pre}{low}, no dates logged"
    return f"{pre}nothing logged yet".strip()


def _type_rank(rec: dict) -> int:
    t = str(rec.get("key") or "").split("-")[0].upper()
    return TYPE_ORDER.index(t) if t in TYPE_ORDER else len(TYPE_ORDER)


INSPECTION_TYPES = P.get_strs("doctypes.inspection")
SUMMARY_TYPES = P.get_strs("doctypes.summary")


def list_summary(recs: list[dict]) -> str:
    """One line on top of a topic list: how the submittals stand ("5 submittals: 2 approved (Code A/B), 1 Code C,
    2 under review.")."""
    subs = [r for r in recs if str(r.get("ref_type") or "").upper() in SUMMARY_TYPES[:-1]]
    rfis = [r for r in recs if str(r.get("ref_type") or "").upper() == "RFI"]
    if len(subs) < 2:
        return ""
    rfi_part = ""
    if rfis:
        answered = sum(1 for r in rfis if _code(r) == "R")
        rfi_part = (f" {len(rfis)} RFI{'s' if len(rfis) != 1 else ''}: {answered} responded"
                    + (f", {len(rfis) - answered} open or other" if len(rfis) > answered else "") + ".")
    parts: dict[str, int] = {}
    for r in subs:
        c = _code(r)
        k = ("approved" if c in ("A", "B") else "Code C (revise & resubmit)" if c == "C"
             else "Code D (not approved)" if c == "D" else "under review" if c in ("UR", "HOLD") or not c and not
             r.get("returned") else "responded" if c == "R" else "withdrawn" if c == "W" else "other")
        parts[k] = parts.get(k, 0) + 1
    order = ["approved", "under review", "Code C (revise & resubmit)", "Code D (not approved)",
             "responded", "withdrawn", "other"]
    return f"{len(subs)} submittals: " + ", ".join(f"{parts[k]} {k}" for k in order if k in parts) + "." + rfi_part


# ---------------- topic lists: one block per item (owner: "professional, full description, not messy") ----------------
NO_MORE = HS.card(HS.ICON_FIND, "Nothing more to show",
                  [(HS.ICON_NOTE, "Note", "There is nothing more to show from the last list.")],
                  footer="Send a title word or a reference.")
LIST_ICON = "\U0001F50E"          # the one icon of a topic list: in its heading, never on the rows
SMALL_WORDS = frozenset("a an and as at by for from in into of on onto or the to upon with via per vs etc".split())
# short words a register writes in capitals that are words, not codes (with the register's own vocabulary)
COMMON_WORDS = frozenset("part zone area wall room road gate slab roof pipe duct tank door unit item site side work "
                         "plan edge kerb mesh cell sand soil tile pump line main pile beam grid bolt type view base "
                         "cast fire high load mock wood shop sign seat play pool lift ramp step rail post deck lamp "
                         "foam bulk flow heat cold dry wet mix new old top full half "
                         # short English words: 'TO BE CAST' -> 'to Be Cast', never 'To BE Cast'
                         "be is it are was not no all any off out up its so if do".split())
# units, written as the register writes them: '20 mm', 'kN/m2', '10m3', never '20 Mm'
UNIT_WORDS = frozenset("mm cm km kg kgs mpa kpa gpa kn ml kw kva kv hz sqm lm dia".split())
TYPE_WORDS = {"SD": ("shop drawing", "shop drawings"), "MAT": ("material submittal", "material submittals"),
              "MS": ("method statement", "method statements"), "TEC": ("technical submittal", "technical submittals"),
              "PRQ": ("pre-qualification", "pre-qualifications"), "SAM": ("sample", "samples"),
              "RFI": ("RFI", "RFIs"), "WIR": ("inspection request", "inspection requests"),
              "MIR": ("material inspection request", "material inspection requests"), "NCR": ("NCR", "NCRs"),
              "SOR": ("SOR", "SORs"), "WFI": ("WFI", "WFIs"), "CVI": ("CVI", "CVIs")}
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z']*")


def clean_title(title: str, vocab: frozenset | set | None = None) -> str:
    """The FULL title in clean capitalisation: 'Inspection Request for PERMIT TO SCREED IN ZONE 1 UB PART A' ->
    'Inspection Request for Permit to Screed in Zone 1 UB Part A'. An all-caps word becomes a word when the register
    writes it in normal case somewhere (vocab: those words, lower case) or it has 5+ letters; a short all-caps token
    the register never writes otherwise is a code (UB, HDPE, MEP) and stays. Mixed-case brand names keep their case.
    Small words are lower case except first. Nothing is ever cut or reordered."""
    text = " ".join(str(title or "").split())
    text = re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", text))        # '( Cement Based' -> '(Cement Based'
    if not re.search(r"\b(?:etc|e\.g|i\.e|approx|no|nos)\.$", text, re.I):
        text = text.rstrip(". ").strip()                             # no trailing full stop (an abbreviation keeps it)
    first = [True]
    prev_small = [False]

    def word(m):
        w = m.group(0)
        low = w.lower()
        is_first, first[0] = first[0], False
        after_small, prev_small[0] = prev_small[0], low in SMALL_WORDS and not is_first
        small = low in SMALL_WORDS and not is_first
        before = text[m.start() - 1] if m.start() else ""
        after = text[m.end()] if m.end() < len(text) else ""
        if before.isdigit() or after.isdigit() or (before == " " and m.start() > 1 and text[m.start() - 2].isdigit()
                                                   and low in UNIT_WORDS | {"m", "x", "l", "t", "kg"}):
            return w                                          # a unit or size next to a number: 50mm, 20 mm, 600x600
        if not w.isupper() and low in UNIT_WORDS:
            return w                                          # 'in mm' stays 'mm'
        if len(w) == 1 and (after == "." or before == "."):
            return w                                          # an abbreviation: 'e.g.', 'i.e.'
        if len(w) == 1:
            if low == "a" and after_small and not is_first and re.match(r" [A-Za-z]{2,}", text[m.end():]) \
                    and not re.match(r" [A-Z]{2,4}\b", text[m.end():]):
                return "a"                                    # 'with A Very Long' -> 'with a Very Long' ('Part A' stays)
            return w.upper() if w.isupper() else (w if small else w.upper())
        if not (w.isupper() or w.islower() or (w[0].isupper() and w[1:].islower())):
            return w                                          # mixed case is the writer's: uPVC, pH, kN, acmeFLEX
        if w.isupper():
            if low in SMALL_WORDS or low in COMMON_WORDS or (vocab is not None and low in vocab) or len(w) >= 5:
                return low if small else w[0] + low[1:]
            return w                                          # a code
        return low if small else low[0].upper() + low[1:]

    return _WORD_RE.sub(word, text)


def title_vocab(titles) -> frozenset:
    """Lower-case words the register writes in normal (not all-caps) case: what clean_title may treat as words."""
    out = set()
    for t in titles:
        for w in _WORD_RE.findall(str(t or "")):
            if not w.isupper():
                out.add(w.lower())
    return frozenset(out)


def _type_split(recs: list[dict], hidden_insp: int) -> str:
    """'4 material submittals, 34 inspection requests (counted, not listed)' when more than one type."""
    counts: dict[str, int] = {}
    for r in recs:
        t = str(r.get("ref_type") or str(r.get("key", "")).split("-")[0]).upper()
        counts[t] = counts.get(t, 0) + 1
    if len(counts) < 2:
        return ""
    order = sorted(counts, key=lambda t: (t in INSPECTION_TYPES, TYPE_ORDER.index(t) if t in TYPE_ORDER else 99, t))
    parts = []
    for t in order:
        one, many = TYPE_WORDS.get(t, (t, t + "s"))
        part = f"{counts[t]} {one if counts[t] == 1 else many}"
        if hidden_insp and t in INSPECTION_TYPES:
            part += " (counted, not listed)"
        parts.append(part)
    return ", ".join(parts)


def _status_line(r: dict, today: _dt.date) -> str:
    st = list_state(r, today)
    return st[:1].upper() + st[1:]


def _types_rows(split: list[str]) -> list:
    """The 'by type' split: one row when it fits a line, else a group row with one bullet per type."""
    one = ", ".join(split)
    if len(one) <= 110:
        return [(HS.ICON_COUNT, "Types", one)]
    return [(HS.ICON_GROUP, "Types", "")] + [("•", "", p) for p in split]


def _flat(rows: list) -> list[str]:
    """Rows as lines: a (icon, label, value) row, or ('•', '', text) for a bare bullet under a group row."""
    return [HS.bullet("", r[2]) if r[0] == "•" else HS.row(r[0], r[1], r[2]) for r in rows]


def item_lines(r: dict, today: _dt.date, vocab=None) -> list[str]:
    """One list item as two bullet rows: the reference with its WHOLE cleaned title, then its state."""
    title = clean_title(r.get("title") or "", vocab)
    if r.get("was"):
        title += f" (was: {clean_title(r['was'], vocab)})"
    return [HS.bullet(r["key"], title), HS.bullet("Status", _status_line(r, today))]


def multiple_page(recs: list[dict], total: int, label: str, gmail_info: dict, today: _dt.date | None = None,
                  lead: str = "", offset: int = 0, vocab=None, location_only=()) -> tuple[str, list[dict]]:
    """A topic list as a phone reads it, in the house card: a bold heading (what was searched, how many matched), the
    split by type and the summary as labelled rows, then every item as two bullet rows (the reference with its WHOLE
    title; its one status line with the date and the Code letter), a blank line between items. As many items as fit
    in one message; the italic footer offers MORE (the next items) or a reference. recs: newest / most relevant
    first. Inspection requests are only counted when submittals match too. -> (text, the items shown, in order)."""
    today = today or _dt.date.today()
    note = freshness(gmail_info)
    insp = [r for r in recs if str(r.get("ref_type") or "").upper() in INSPECTION_TYPES]
    hidden = len(insp) if insp and len(insp) < len(recs) else 0
    listed = [r for r in recs if r not in insp] if hidden else list(recs)
    loc_keys = set(location_only or ())
    # submittals first by type, newest first inside a type; items naming the topic only as a place last
    listed = sorted(listed, key=lambda r: (r.get("key") in loc_keys, _type_rank(r)))
    q = _quote(label)
    head = f"{q[:1].upper() + q[1:]} — {total} item{'s' if total != 1 else ''}"
    split = _type_split(recs, hidden)
    summary = list_summary(listed)
    n_loc = sum(1 for r in listed if r.get("key") in loc_keys)
    loc = (f"{n_loc} of them mention it only as a location (work above or on it); they are listed last."
           if n_loc else "")
    page = listed[offset:]
    of = f"{len(listed)}" if len(listed) == total else f"the {len(listed)} listed"   # never '130 items' vs 'of 27'
    text, shown = "", []
    for n in range(min(MAX_LIST, len(page)), 0, -1):
        items = []
        for r in page[:n]:
            items += item_lines(r, today, vocab) + [""]
        left = len(page) - n
        foot = (f"Showing {offset + 1}–{offset + n} of {of}. Reply MORE to see more ({left} left)."
                if left else "Send a reference for full details.")
        rows = []
        if lead and not offset:
            rows.append((HS.ICON_ANSWER, "Answer", lead))
        # the next page (MORE) repeats only the heading: the split and the summary were on the first page
        if not offset:
            rows += _types_rows(split.split(", ")) if split else []
            rows += [(HS.ICON_COUNT, "Summary", summary)] if summary else []
            rows += [(HS.ICON_NOTE, "Note", loc)] if loc else []
        if note:
            rows.append((HS.ICON_NOTE, "Note", note))
        body = [HS.ICON_FIND + " *" + head + "*"] + _flat(rows) + [""] + items[:-1]
        text = "\n".join(body + ["", f"_{foot}_"])
        shown = page[:n]
        if len(text) <= LIST_BUDGET:
            return text, shown
    return cap(text), shown


_BLOCK_KEY = re.compile(r"^• \*([A-Z]{2,4}-[A-Z0-9]+-\d{3,5}):\*(?: (.*))?$")


def list_blocks(text: str) -> dict:
    """{key: (title, status line)} of a topic list's items (the reader for tests and the bench)."""
    lines, out = (text or "").split("\n"), {}
    for i, ln in enumerate(lines):
        m = _BLOCK_KEY.match(ln.strip())
        if not m:
            continue
        status = ""
        if i + 1 < len(lines) and lines[i + 1].startswith("• *Status:*"):
            status = lines[i + 1][len("• *Status:*"):].strip()
        out[m.group(1)] = ((m.group(2) or "").strip(), status)
    return out


def list_item(text: str, key: str) -> str:
    """One item of a topic list as one line, '*KEY* title — status' (status as list_state writes it)."""
    title, status = list_blocks(text).get(key, ("", ""))
    if not status:
        return ""
    if not status.startswith("Rev "):
        status = status[:1].lower() + status[1:]
    return f"*{key}*" + (f" {title}" if title else "") + f" — {status}"


def multiple(recs: list[dict], total: int, label: str, gmail_info: dict, today: _dt.date | None = None,
             lead: str = "", offset: int = 0, vocab=None, location_only=()) -> str:
    return multiple_page(recs, total, label, gmail_info, today, lead, offset, vocab, location_only)[0]


def not_found(label: str, close: list[tuple[str, str]], gmail_info: dict, mailed: bool = False) -> str:
    rows = [(HS.ICON_NOTE, "Searched", _quote(label))]
    if mailed:
        rows.append((HS.ICON_NOTE, "Note", "Email mentions it, but it is not in MASTER LOGS."))
    if close:
        rows.append((HS.ICON_GROUP, "Closest titles", ""))
    note = freshness(gmail_info)
    lines = [HS.ICON_FIND + " *Nothing found*"] + _flat(rows)
    lines += [HS.bullet(k, clean_title(t)) for k, t in close[:3]]
    if note:
        lines += _flat([(HS.ICON_NOTE, "Note", note)])
    foot = "Send the reference of the one you mean." if close else "Please send a reference or another title word."
    return "\n".join(lines + ["", f"_{foot}_"])


# ---------------- update mode ("any update on X") ----------------
def _tag(who: str, iso: str, email_dt, direction: str | None = None) -> str:
    """'(email from X)', plus the email time when the cutoff rule moved the date or has no ruling for that time."""
    if email_dt is not None and (email_dt.date().isoformat() != iso or unspecified(email_dt, direction)):
        return f"({who}, {fmt_time(email_dt)})"
    return f"({who})"


def _latest_line(rec: dict, consultant: str) -> str:
    ev = rec.get("ev") or {}
    ret, sub = ev.get("ret"), ev.get("sub")
    status = status_words(rec)
    if _code(rec) == "W":
        if rec.get("withdrawn"):
            src = _tag(f"email from {consultant}", rec["withdrawn"], rec["withdrawn_email"], "withdrawal") \
                if rec.get("withdrawn_email") is not None else "(MASTER LOGS)"
            return f"Withdrawn on {fmt_date(rec['withdrawn'])} {src}"
        return "Withdrawn, date not logged (MASTER LOGS)"
    if rec.get("returned") or rec.get("code_pending") or is_decided(rec.get("status_raw"), rec.get("ref_type")):
        when = fmt_date(rec.get("returned"))
        src = _tag(f"email from {consultant}", rec["returned"], ret["dt"], "return")             if ret and not rec.get("code_conflict") else "(MASTER LOGS)"
        if rec.get("code_pending"):
            return f"Returned on {when}, code not logged yet {src}"
        from zevbot.dc.answers import code_tag
        status += code_tag(_code(rec), rec.get("ref_type"))
        return f"{status} on {when} {src}" if when else f"{status}, return date not logged {src}"
    if rec.get("sent"):
        src = _tag("email", rec["sent"], sub["dt"], "submission") if sub else "(MASTER LOGS)"
        if is_ncr_type(rec.get("ref_type")):
            return f"{status}, dated {fmt_date(rec['sent'])} {src}"
        if is_upcoming(rec["sent"], _dt.date.today()):
            return f"Dated {fmt_date(rec['sent'])} {src} (upcoming), not returned yet"
        return f"Submitted on {fmt_date(rec['sent'])} {src}, not returned yet"
    return f"{status}, no dates logged" if rec.get("status_raw") else "Nothing logged yet"


def _compare_lines(rec: dict, consultant: str) -> list[str]:
    """MASTER LOGS vs email for one item: [bullet, one line] on a mismatch, else one line."""
    ev = rec.get("ev") or {}
    log = rec.get("log") or {}
    ret, sub = ev.get("ret"), ev.get("sub")
    rt = rec.get("ref_type")
    if ret and sub and not log.get("sent") and not log.get("returned"):
        # MASTER LOGS has neither event (or not the revision at all): one sentence naming both
        st = plain_status(ret["status"], rt) if ret.get("status") else "code not logged yet"
        email = (f"Email: sent {fmt_date(sub['date'])}, returned by {consultant} {fmt_date(ret['date'])}, "
                 f"{st[0].upper() + st[1:]}.")
        if not rec.get("has_log"):
            return ["• *MASTER LOGS:* missing", f"MASTER LOGS does not have this revision. {email}"]
        return ["• *MASTER LOGS:* no submission or return",
                f"MASTER LOGS has neither the submission nor the return. {email}"]
    if ret:
        when = fmt_date(ret["date"])
        st = plain_status(ret["status"], rt) if ret.get("status") else ""
        tail = f": {st}." if st else "; the code is not logged yet."
        said = f"Email shows {consultant} returned it on {when}{tail}"
        if not rec.get("has_log"):
            return ["• *MASTER LOGS:* missing", f"MASTER LOGS does not have this revision. {said}"]
        if not log.get("returned"):
            return ["• *MASTER LOGS:* not returned yet", f"MASTER LOGS has not logged this return. {said}"]
        if st and not log.get("status_raw"):
            return ["• *MASTER LOGS:* no decision recorded", f"MASTER LOGS has no decision for this return. {said}"]
        if st and status_code(ret["status"], rt) != status_code(log["status_raw"], rt):
            if rec.get("code_conflict"):
                return [f"• *MASTER LOGS:* says {plain_status(log['status_raw'], rt)}",
                        f"MASTER LOGS differs and is the record used. {said}"]
            return [f"• *MASTER LOGS:* says {plain_status(log['status_raw'], rt)}", f"MASTER LOGS differs. {said}"]
        if log["returned"] != ret["date"]:
            return [f"• *MASTER LOGS:* says returned {fmt_date(log['returned'])}",
                    f"MASTER LOGS has another return date. {said}"]
    if sub:
        said = f"Email shows it was sent on {fmt_date(sub['date'])}."
        if not rec.get("has_log"):
            return ["• *MASTER LOGS:* missing", f"MASTER LOGS does not have this revision. {said}"]
        if not log.get("sent"):
            return ["• *MASTER LOGS:* no submission date", f"MASTER LOGS has not logged this submission. {said}"]
        if log["sent"] != sub["date"]:
            return [f"• *MASTER LOGS:* says submitted {fmt_date(log['sent'])}",
                    f"MASTER LOGS has another submission date. {said}"]
    if ret or sub:
        return ["MASTER LOGS and email agree."]
    if rec.get("email_other"):
        return ["Emails for this item are over a week from the log dates, so MASTER LOGS is used."]
    if rec.get("mail_ignored") == "early":
        return ["A consultant mail dated before the logged submission is not counted, so MASTER LOGS is used."]
    if rec.get("mail_ignored"):
        return ["A consultant mail about this item carries no decision, so MASTER LOGS is used."]
    return ["No email found for this item."]


def update_block(rec: dict, fresh: bool, consultant: str = DEFAULT_CONSULTANT, title_len: int = 45,
                 vocab=None) -> list[str]:
    """title_len 0: no title; otherwise the FULL title, cleaned (never cut: update() shows fewer items instead).
    A block is bullet rows: the reference with its title, the latest state, then what the sources disagree on."""
    title = clean_title(rec["title"], vocab) if title_len and rec.get("title") else ""
    lines = [HS.bullet(f"{rec['ref']} {_rev(rec)}", title), HS.bullet("Latest", _latest_line(rec, consultant))]
    ev = (rec.get("ev") or {}).get("ret") or {}
    note = conflict_note(rec, ev.get("dt").date() if ev.get("dt") else _dt.date.today())
    if fresh:
        cmp_ = _compare_lines(rec, consultant)
        bullets = [x for x in cmp_ if x.startswith("• ")]
        sentence = [x for x in cmp_ if not x.startswith("• ")]
        # ONE note line: the disagreement note, else the comparison
        lines += bullets + ([HS.bullet("Note", note)] if note else [HS.bullet("Check", x) for x in sentence])
    elif note:
        lines.append(HS.bullet("Note", note))
    return lines


def update(recs: list[dict], total: int, label: str, gmail_info: dict, consultant: str = DEFAULT_CONSULTANT,
           vocab=None) -> str:
    """Latest status of up to 3 items (newest activity first), from MASTER LOGS and email. Titles are shown whole:
    fewer items before a cut title (a title is dropped only when even one item with it does not fit)."""
    note = freshness(gmail_info)
    fresh = bool(gmail_info.get("fresh"))
    text = ""
    for title_len in (1, 0):
        for n_show in range(min(MAX_UPDATE, len(recs)), 0, -1):
            head = f"{_quote(label)}: latest update" + (f" (newest {n_show} of {total})" if total > n_show else "")
            blocks = [update_block(r, fresh, consultant, title_len, vocab) for r in recs[:n_show]]
            body = []
            for b in blocks:
                body += b + [""]
            rows = _flat([(HS.ICON_NOTE, "Note", note)]) if note else []
            text = "\n".join([f"{HS.ICON_UPDATE} *{head}*"] + rows + [""] + body[:-1]
                             + ["", "_Send a reference for the full status._"])
            if len(text) <= LIST_BUDGET:
                return text
    return cap(text)


def rev_question(key: str, have: list[str]) -> str:
    return HS.card(HS.ICON_ASK, "Which revision do you mean?",
                   [(HS.ICON_REF, "Ref", key), (HS.ICON_STATE, "Revisions", ", ".join(have))],
                   footer="Send the reference with the revision you want.")


def choose(options: list[tuple[str, str]], total: int) -> str:
    """One short question listing at most 3 options (several items match a single-item question)."""
    lines = [f"{HS.ICON_ASK} *Which one do you mean?*"]
    lines += [HS.bullet(k, clean_title(str(t or "").replace("?", ""))) for k, t in options[:3]]
    if total > 3:
        lines += ["", HS.row(HS.ICON_NOTE, "Note", f"{total - 3} more match too.")]
    return "\n".join(lines + ["", "_Please send the reference._"])


# ---------------- timeline (dc_timeline) and facts ----------------
KIND_WORDS = {"submitted": "Submitted", "resubmitted": "Resubmitted",
              "received_by_consultant": "Received by consultant", "returned": "Returned", "withdrawn": "Withdrawn"}
KIND_ORDER = ("submitted", "resubmitted", "received_by_consultant", "returned", "withdrawn")
NO_DECISION = "Code not logged yet"


def event_status(ev: dict, ref_type: str) -> str | None:
    """Plain status words of a return event (never a raw code); None for other kinds."""
    if ev["kind"] != "returned":
        return None
    return plain_status(ev["status"], ref_type) if ev.get("status") else NO_DECISION


def _ev_direction(ev: dict) -> str | None:
    return (ev.get("mail") or {}).get("direction") or {"submitted": "submission", "resubmitted": "submission",
                                                        "returned": "return", "withdrawn": "withdrawal"}.get(ev.get("kind"))


def cutoff_moved(ev: dict) -> bool:
    dt = ev.get("dt")
    return dt is not None and bool(ev.get("date")) and dt.date().isoformat() != ev["date"]


def shifted_time(ev: dict) -> str | None:
    """The email time when the cutoff rule moved the date or has no ruling for that time (exact 16:00 / 10:00,
    a Sunday outgoing mail), else None."""
    dt = ev.get("dt")
    if dt is None or not ev.get("date"):
        return None
    return fmt_time(dt) if cutoff_moved(ev) or unspecified(dt, _ev_direction(ev)) else None


def public_event(ev: dict, ref_type: str) -> dict:
    return {"kind": ev["kind"], "date": fmt_date(ev.get("date")) or None, "status_word": event_status(ev, ref_type),
            "source": ev["source"], "email_time_if_cutoff_shifted": shifted_time(ev)}


def _ev_source(ev: dict, consultant: str) -> str:
    who = ev["source"]
    if who == "email" and ev["kind"] in ("returned", "withdrawn"):
        who = f"email from {consultant}"
    t = shifted_time(ev)
    return f"({who}, {t})" if t else f"({who})"


def event_line(ev: dict, ref_type: str, consultant: str = DEFAULT_CONSULTANT) -> str:
    what = KIND_WORDS[ev["kind"]]
    if ev["kind"] == "returned":
        what += f", {event_status(ev, ref_type)}"
    return HS.bullet(fmt_date(ev.get("date")) or "Date not logged", f"{what} {_ev_source(ev, consultant)}")


def timeline(label: str, revs: list[tuple[dict, list[dict]]], gmail_info: dict,
             consultant: str = DEFAULT_CONSULTANT) -> str:
    """Per revision, the dated events from MASTER LOGS and email (latest 3 revisions): bullet rows under the
    revision's reference and whole title."""
    note = email_line(gmail_info)
    text = ""
    for n_show in range(min(MAX_UPDATE, len(revs)), 0, -1):
        for with_title in (True, False):
            head = f"{_quote(label)}: timeline" + (f" (latest {n_show} of {len(revs)} revisions)"
                                                   if len(revs) > n_show else "")
            body = []
            for rec, evs in revs[-n_show:]:
                t = clean_title(rec["title"]) if with_title and rec.get("title") else ""
                body.append(HS.bullet(f"{rec['ref']} {_rev(rec)}", t))
                body += [event_line(e, rec.get("ref_type"), consultant) for e in evs] or [HS.bullet("Events",
                                                                                                    "Nothing logged yet")]
                body.append("")
            rows = _flat([(HS.ICON_NOTE, "Note", note)]) if note else []
            text = "\n".join([f"{HS.ICON_TIMELINE} *{head}*"] + rows + [""] + body[:-1]
                             + ["", "_Send a reference and a revision for another revision._"])
            if len(text) <= MAX_CHARS:
                return text
    return cap(text)


def _event_sentence(rec: dict, ev: dict, consultant: str, fresh: bool) -> str:
    kind = KIND_WORDS[ev["kind"]].lower()
    when = fmt_date(ev.get("date"))
    if not when:
        mail = {"returned": "return", "withdrawn": "withdrawal"}.get(ev["kind"], "submission")
        tail = f" and no {mail} email was found" if fresh else "; email data not used"
        return f"{_rev(rec)} {kind} ({ev['source']}); the date is not logged in MASTER LOGS{tail}."
    by = f" by {consultant}" if ev["source"] == "email" and ev["kind"] in ("returned", "withdrawn") else ""
    st = f": {event_status(ev, rec.get('ref_type'))}" if ev["kind"] == "returned" else ""
    t = shifted_time(ev)
    src = (f"email sent {t}, after the cutoff" if cutoff_moved(ev) else f"email sent {t}, a time the cutoff rule does not cover")         if t else ev["source"]
    return f"{_rev(rec)} {kind} {when}{by}{st} ({src})."


def facts(rec: dict, events: list[dict], earlier: list[dict], gmail_info: dict,
          consultant: str = DEFAULT_CONSULTANT) -> list[str]:
    """Short plain sentences about one item and revision, so a specific question can be answered
    without another call. Every date and status comes from MASTER LOGS or the email index."""
    fresh = bool(gmail_info.get("fresh"))
    lack = (lambda what, mail: f"{what}: not logged in MASTER LOGS; " +  # noqa: E731
            (f"no {mail} email found." if fresh else "email data not used."))
    out = [f"{rec['ref']} {_rev(rec)}: {_clip(rec.get('title'), 80) or 'title not logged'}."]
    status = status_words(rec)
    if status == NOT_RECORDED:
        out.append("Current status: not recorded in MASTER LOGS" + (" or email." if fresh else "."))
    else:
        ret = (rec.get("ev") or {}).get("ret")
        src = "email" if ret and (ret.get("status") or rec.get("code_pending")) else "MASTER LOGS"
        out.append(f"Current status: {status} ({src}).")
    out += [_event_sentence(rec, e, consultant, fresh) for e in events]
    dated = {e["kind"] for e in events if e.get("date")}
    kinds = {e["kind"] for e in events}
    code = _code(rec)
    if not dated & {"submitted", "resubmitted"}:
        out.append(lack(f"{_rev(rec)} submission date", "submission"))
    if code == "W":
        if "withdrawn" not in kinds:
            out.append(lack("Withdrawal date", "withdrawal"))
    elif "returned" not in kinds and "withdrawn" not in kinds:
        if rec.get("code_pending") or is_decided(rec.get("status_raw"), rec.get("ref_type")):
            out.append(lack("Return date", "return"))
        elif not is_ncr_type(rec.get("ref_type")):
            out.append("Not returned yet" + (" (MASTER LOGS and email)." if fresh else " (MASTER LOGS)."))
    for r in earlier[-2:]:
        ret = f", returned {fmt_date(r['returned'])}" if r.get("returned") else ""
        out.append(f"Earlier: {_rev(r)} {status_words(r).lower()}{ret}.")
    note = email_line(gmail_info)
    if note:
        out.append(note)
    return out[:14]


def is_decided_rec(rec: dict) -> bool:
    """MASTER LOGS holds a decision for this revision (returned with a code, or a decided status)."""
    code = _code(rec)
    return bool(code) and code not in ("UR", "O", "HOLD", "NA")
