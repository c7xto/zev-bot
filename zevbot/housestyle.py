"""The bot's house style for a WhatsApp reply (owner, 18 Nov: "the replies don't look like the style I need").

The model is the DC status card the owner likes:

    🔎 *Commented copy not found*            a bold heading line, one emoji
    📄 *Ref:* PRJ-AREA-TEC-GEN-AA-BB-0077 Rev 0     labelled lines, one icon each
    📝 *Title:* Procurement Tracker – CIVIL
    ❔ *Status:* Revise & Resubmit (Code C)
    📬 *Returned:* 10 Sep 2026

    1. *Fresh cover sheets* · Rev 0           a numbered pick: one item per line
    _Reply with the number._                  an italic next-step footer

Every message of the transmittal / file path is built with card() and nothing else, so a plain sentence cannot go
out; problems() checks a finished text against the same rules (used by the tests and, as a log line, by the pilot).

One card system for Document Control (zevbot/dc) and the transmittal cards (owner, 19 Nov: "proper heading, bold heading,
one or two emojis, structured neatly, organized properly, professional and standard, not messy, not a whole paragraph"):

  * line 1 is the bold heading with one or two emojis (nothing before it: a verdict goes INTO the heading or a row);
  * labelled rows, one icon each, taken from the COMPACT set below (the same icon for the same kind of row everywhere:
    every date is 📅, so a card does not stack five or six different decorative emojis);
  * a list goes DOWN, one item per line (bullet() for a reference row, a "•" line for a bare item), never side by side;
  * titles are whole (never cut with "…"), no line over LINE_MAX characters except a title;
  * the next step, or the source, is ONE italic footer line.

COMPACT is the icon set to use for both: the transmittal cards (zevbot/transmittals.py) can adopt it row by row.
"""
from __future__ import annotations

import re

MAX_CHARS = 1000

ICON_REF, ICON_TITLE, ICON_STATUS = "\U0001F4C4", "\U0001F4DD", "❔"
ICON_RETURNED, ICON_SUBMITTED = "\U0001F4EC", "\U0001F4E4"
ICON_CHECKED, ICON_AVAILABLE, ICON_NOTE = "\U0001F5C2️", "\U0001F4C2", "ℹ️"
ICON_LINK, ICON_REV, ICON_PART, ICON_SIZE = "\U0001F517", "\U0001F4CC", "\U0001F4D1", "\U0001F4CF"

# the compact set (owner: modest emoji). Heading icons are per family; row icons are per KIND of row.
ICON_DATE, ICON_STATE, ICON_COUNT, ICON_FIND = "📅", "📌", "📊", "🔎"
ICON_PENDING, ICON_ASK, ICON_WARN, ICON_UPDATE, ICON_TIMELINE = "⏳", "❓", "⚠️", "🔄", "🗓️"
ICON_ANSWER, ICON_GROUP = "💬", "📂"
COMPACT = {                       # row kind -> icon (English and Arabic labels both map through ROW_KIND)
    "ref": ICON_REF, "title": ICON_TITLE, "date": ICON_DATE, "status": ICON_STATE, "note": ICON_NOTE,
    "answer": ICON_ANSWER, "summary": ICON_COUNT, "group": ICON_GROUP,
}
ROW_KIND = {
    "Ref": "ref", "Title": "title", "Submitted": "date", "Returned": "date", "Withdrawn": "date", "Received by consultant":
    "date", "Earlier": "date", "Status": "status", "Note": "note", "Answer": "answer", "Summary": "summary",
    "المرجع": "ref", "العنوان": "title", "التقديم": "date", "الإرجاع": "date", "السحب": "date", "استلام الاستشاري": "date",
    "سابقاً": "date", "الحالة": "status", "ملاحظة": "note", "الجواب": "answer", "الملخص": "summary",
}
MAX_EMOJI = 7                     # per card: the heading (1-2) plus the row icons (a status card is 6; 7 with an Earlier row)
LINE_MAX = 160                    # per line, except a title row or a bullet that carries a whole title


def icon_for(label: str, default: str = ICON_NOTE) -> str:
    """The compact icon of a row label ('Returned' / 'الإرجاع' -> 📅)."""
    return COMPACT.get(ROW_KIND.get(label, ""), default)


_HEAD = re.compile(r"^\S{1,4} \*[^*\n]{1,140}\*$")
_ROW = re.compile(r"^\S{1,4} \*[^*\n]+:\*(?: .+)?$")
_ITEM = re.compile(r"^\d{1,2}\. .+$")
_BULLET = re.compile(r"^• .+$")
_FOOT = re.compile(r"^_[^_\n].*_$")
_TITLE_ROW = re.compile(r"^\S{1,4} \*(?:Title|العنوان):\*")
_EMOJI = re.compile(r"[\U0001F000-\U0001FAFF←-⯿⌀-⏿℀-⅏©®‼-‾]️?|\S️")   # symbols too (ℹ️ and friends): any char + VS16


def _one(text) -> str:
    return " ".join(str(text or "").replace("*", " ").split())


def row(icon: str, label: str, value="") -> str:
    """'📄 *Ref:* value' (the label alone when there is no value: a sub-heading such as 'Available now')."""
    v = " ".join(str("" if value is None else value).replace("*", " ").split())
    return f"{icon} *{label}:* {v}" if v else f"{icon} *{label}:*"


def bullet(label: str = "", value="") -> str:
    """A list line: '• *MAT-LAN-0016:* title' (a reference row), '• *Status:* ...' or a bare '• item'. A list goes down,
    one line per item; the bullet carries no emoji (the heading and a few rows hold the card's icons)."""
    v = " ".join(str("" if value is None else value).replace("*", " ").split())
    if not label:
        return f"• {v}"
    return f"• *{_one(label)}:* {v}" if v else f"• *{_one(label)}:*"


def item(n: int, label: str, tail: str = "") -> str:
    """'1. *Fresh cover sheets* · Rev 0': one pick per line."""
    return f"{n}. *{_one(label)}*" + (f" · {_one(tail)}" if tail else "")


def card(icon: str, head: str, rows=(), items=(), footer: str = "", max_chars: int = MAX_CHARS) -> str:
    """A finished message. rows: (icon, label, value) or (icon, label, value, droppable); a droppable row is the
    first to go when the message would not fit (never a cut sentence). items: numbered pick lines, after a blank line.
    footer: the italic next step."""
    rows = [r for r in rows if r is not None]
    foot = [f"_{_one(footer)}_"] if footer else []

    def build(rs):
        lines = [f"{icon} *{_one(head)}*"]
        for r in rs:
            if isinstance(r[2], (list, tuple)):      # a labelled row whose values are plain bullets (no icon on them)
                lines.append(row(r[0], r[1], ""))
                lines += [bullet("", x) for x in r[2]]
            else:
                lines.append(row(r[0], r[1], r[2]))
        if items:
            lines += [""] + list(items)
        if foot:
            lines += [""] + foot
        return "\n".join(lines)
    text = build(rows)
    # a droppable row goes first when the card is too long OR over the emoji budget (one icon per row adds up)
    while len(text) > max_chars or len(_EMOJI.findall(text)) > MAX_EMOJI:
        drop = next((i for i in range(len(rows) - 1, -1, -1) if len(rows[i]) > 3 and rows[i][3]), None)
        if drop is None:
            break
        rows = rows[:drop] + rows[drop + 1:]
        text = build(rows)
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


def problems(text: str, max_chars: int = MAX_CHARS, strict: bool = False) -> list[str]:
    """What breaks the house style in a finished message ([] = fine): a bold heading line with one emoji first, then
    only labelled lines, numbered picks, blank lines and an italic footer; within the reply limit.
    strict (the Document Control cards): 1-2 emojis in the heading, bullet lines allowed, no cut title ("…" outside the
    footer), no line over LINE_MAX characters (a title row or a bullet with a title excepted), at most MAX_EMOJI emojis
    in the card."""
    lines = str(text or "").split("\n")
    out = []
    if not _HEAD.match(lines[0]):
        out.append("heading")
    else:
        n = len(_EMOJI.findall(lines[0]))
        if n != 1 and not (strict and n == 2):
            out.append("heading emoji")
    for ln in lines[1:]:
        if ln and not (_ROW.match(ln) or _ITEM.match(ln) or _FOOT.match(ln) or (strict and _BULLET.match(ln))):
            out.append("plain line: " + ln[:40])
    if len(text) > max_chars:
        out.append("too long")
    if strict:
        for ln in lines:
            if len(ln) > LINE_MAX and not (_TITLE_ROW.match(ln) or ln.startswith("• ") or _ITEM.match(ln)):
                out.append(f"line over {LINE_MAX}: " + ln[:40])
            if "…" in ln and not _FOOT.match(ln):
                out.append("cut text: " + ln[:40])
        if len(_EMOJI.findall(text)) > MAX_EMOJI:
            out.append("emoji count")
        for ln in lines:
            if _BULLET.match(ln) and _EMOJI.search(ln):
                out.append("emoji on a bullet: " + ln[:40])   # bullet sub-rows carry no icon
    return out
