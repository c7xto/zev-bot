"""The consultant log cutoff rule, applied to every Gmail timestamp. Pure, no I/O.

A Gmail timestamp (converted to Asia/Dubai, UTC+4, first) -> the date the MASTER LOGS would show for it
(the consultant logging cutoff the owner confirmed, logging skill section 2):
  * Mon-Fri before 16:00 -> same day; after 16:00 -> next calendar day (Friday after 16:00 -> SATURDAY, not Monday)
  * Saturday before 10:00 -> same day; after 10:00 -> Monday
  * a Sunday INCOMING consultant return -> Monday
  * UNSPECIFIED by the owner, so never shifted and never guessed: exactly 16:00 (Mon-Fri), exactly 10:00 (Saturday),
    and a Sunday OUTGOING mail (or one whose direction is not known). Those dates stay the raw Dubai date and
    unspecified() says so, so a card can keep the raw time beside the date.
Applies to every timestamp, whatever its date. Never to the consultant's own receipt stamp column.
"""
from __future__ import annotations

import datetime as _dt

from zevbot import profile as P

# the owner's logging rule, as profile data (cutoff.*): the time zone, the two cutoff times, the mail directions that are incoming
DUBAI = _dt.timezone(_dt.timedelta(hours=P.get_int("cutoff.utc_offset_hours")))
WEEKDAY_CUTOFF = _dt.time.fromisoformat(P.get_str("cutoff.weekday_cutoff"))
SATURDAY_CUTOFF = _dt.time.fromisoformat(P.get_str("cutoff.saturday_cutoff"))


def to_dubai(ts) -> _dt.datetime:
    """Aware datetime, naive datetime (= already Dubai) or ISO string -> aware Dubai datetime."""
    if isinstance(ts, str):
        ts = _dt.datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    if ts.tzinfo is None:
        return ts.replace(tzinfo=DUBAI)
    return ts.astimezone(DUBAI)


# mail directions (gmail index): what the consultant sends us is INCOMING, what we send is OUTGOING
INCOMING = frozenset(P.get_strs("cutoff.incoming_directions"))


def _rule(ts, direction=None) -> tuple[_dt.date, bool]:
    """(effective date, specified): specified is False for the boundaries the owner has not ruled on."""
    d = to_dubai(ts)
    day, t = d.date(), d.time()
    wd = day.weekday()  # Mon=0 .. Sun=6
    if wd == 6:
        if str(direction or "").lower() in INCOMING:
            return day + _dt.timedelta(days=1), True
        return day, False
    if wd == 5:
        if t == SATURDAY_CUTOFF:
            return day, False
        return (day if t < SATURDAY_CUTOFF else day + _dt.timedelta(days=2)), True
    if t == WEEKDAY_CUTOFF:
        return day, False
    return (day if t < WEEKDAY_CUTOFF else day + _dt.timedelta(days=1)), True


def effective_log_date(ts, direction=None) -> _dt.date:
    """The date MASTER LOGS shows for this mail time. direction: 'return' / 'incoming' = the consultant's mail (a
    Sunday one moves to Monday); anything else (our own mail, unknown) is unspecified on a Sunday and stays put."""
    return _rule(ts, direction)[0]


def unspecified(ts, direction=None) -> bool:
    """True when the owner's rule does not cover this time (exact 16:00 / 10:00, Sunday outgoing): the date is the
    raw Dubai date, left unshifted, and the card keeps the raw time next to it."""
    return not _rule(ts, direction)[1]


def candidates(ts, direction=None) -> list[_dt.date]:
    """Every date MASTER LOGS may legitimately show for this mail time. One date when the owner's rule covers the
    time; for an unruled time (exact 16:00 / 10:00, Sunday outgoing, a Sunday withdrawal) BOTH the raw Dubai day and
    the day the rule would move it to, because the log's writer may have done either. A log date equal to either one
    is consistent with the mail: the log stands, no note, no discrepancy."""
    eff, specified = _rule(ts, direction)
    if specified:
        return [eff]
    d = to_dubai(ts)
    day, wd = d.date(), d.weekday()
    shifted = day + _dt.timedelta(days=2 if wd == 5 else 1)   # Sat 10:00 -> Monday; Sunday / 16:00 -> next day
    return [eff, shifted]
