"""Due-date maths for SOR / NCR items. Pure functions, Dubai time, Sundays do not count.

  SOR: due in 3 working days (72 working hours from the moment it was opened); not closed by then, it becomes an NCR.
  NCR: due in 48 working hours (from being opened, or from the moment its SOR ran out).

"Working" hours are every hour except those of a Sunday (Dubai midnight to midnight): a clock that skips Sundays. An item
opened on a Sunday starts counting on Monday 00:00. Saturday counts.
"""
from __future__ import annotations

import datetime as _dt

from zevbot import profile as P
from zevbot.dc.cutoff import DUBAI

SOR_HOURS = P.get_int("closeouts.sor_hours")      # 3 working days (profile closeouts.*: the owner's service levels)
NCR_HOURS = P.get_int("closeouts.ncr_hours")
SUNDAY = 6              # datetime.weekday()


def to_dubai(ts) -> _dt.datetime:
    """Epoch seconds, ISO string or datetime -> aware Dubai datetime."""
    if isinstance(ts, (int, float)):
        return _dt.datetime.fromtimestamp(ts, DUBAI)
    if isinstance(ts, str):
        ts = _dt.datetime.fromisoformat(ts.strip())
    return ts.replace(tzinfo=DUBAI) if ts.tzinfo is None else ts.astimezone(DUBAI)


def add_working_hours(start, hours: float) -> _dt.datetime:
    """`start` plus `hours` of working time (Sundays skipped), as an aware Dubai datetime."""
    t = to_dubai(start)
    remaining = _dt.timedelta(hours=hours)
    while True:
        if t.weekday() == SUNDAY:
            t = _dt.datetime.combine(t.date() + _dt.timedelta(days=1), _dt.time(0), DUBAI)
            continue
        end_of_day = _dt.datetime.combine(t.date() + _dt.timedelta(days=1), _dt.time(0), DUBAI)
        room = end_of_day - t
        if remaining < room:
            return t + remaining
        remaining -= room
        t = end_of_day
        if remaining <= _dt.timedelta(0):
            return t


def due_at(kind: str, start) -> _dt.datetime:
    """When an item of this kind, opened at `start`, is due."""
    return add_working_hours(start, SOR_HOURS if kind == "SOR" else NCR_HOURS)


def settle(item: dict, now) -> bool:
    """Turn an open SOR whose due time has passed into an NCR (due 48 working hours after the SOR ran out; the NCR clock starts
    when the SOR ran out, however late this is called). True when the item changed. Closed items and NCRs are left alone."""
    changed = False
    now = to_dubai(now)
    while item.get("closed_at") is None and item["kind"] == "SOR" and now >= to_dubai(item["due_at"]):
        ran_out = to_dubai(item["due_at"])
        item["kind"] = "NCR"
        item["converted_at"] = ran_out.isoformat()
        item["due_at"] = due_at("NCR", ran_out).isoformat()
        changed = True
    return changed


def overdue_by(item: dict, now) -> _dt.timedelta:
    """How long past its due time (calendar time), zero when not overdue yet."""
    return max(_dt.timedelta(0), to_dubai(now) - to_dubai(item["due_at"]))


def due_label(ts, lang: str = "en") -> str:
    """'Tue 18 Nov 09:30'; a due time of exactly midnight reads as the end of the day before ('Sat 14 Nov 24:00')."""
    d = to_dubai(ts)
    if d.hour == 0 and d.minute == 0:
        d -= _dt.timedelta(days=1)
        hhmm = "24:00"
    else:
        hhmm = f"{d:%H:%M}"
    return f"{d:%a} {d.day} {d:%b} {hhmm}"
