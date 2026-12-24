"""Emoji layer for DC answers (owner request: easier to read).

Applied by the MCP server on the finished text, so the plain display from zevbot.dc.display (and its
tests) stay stable. Pure function: it only puts one icon in front of lines it recognises; every other
line is left exactly as it is. Single-asterisk WhatsApp bold is kept.
"""
from __future__ import annotations

import re

from zevbot.dc.display import cap

DECORATED_MAX = 1000  # plain text stays under 900; icons add a few characters per line

BULLET = "•"
ICON_SUBMITTED = "\U0001F4E4"
ICON_RECEIVED = "\U0001F4E5"
ICON_RETURNED = "\U0001F4EC"
ICON_UNKNOWN = "❔"
ICON_WARN = "⚠️"

STATUS_ICON = {
    "approved": "✅",
    "approved as noted": "\U0001F7E1",
    "revise & resubmit": "\U0001F501",
    "not approved": "❌",
    "under review": "⏳",
    "withdrawn": "\U0001F6AB",
    "for information only": "ℹ️",
    "responded": "\U0001F4AC",
    "closed": "\U0001F512",
    "open": "\U0001F4C2",
    "not required": "➖",
    "cancelled": "\U0001F6AB",
    "on hold": "⏸️",
    "not applicable": "➖",
    "returned, decision not recorded yet": "\U0001F4E8",
    "returned, code not logged yet": "\U0001F4E8",
    "awaiting decision": ICON_UNKNOWN,
    "not recorded yet": ICON_UNKNOWN,
    "not clear from the log": ICON_UNKNOWN,
}

# "• *Label:* value" lines: (label text, icon). The bullet is replaced by the icon.
LABEL_ICON = (
    ("*Ref:*", "\U0001F4C4"),
    ("*Title:*", "\U0001F4DD"),
    ("*Submitted:*", ICON_SUBMITTED),
    ("*Received by consultant:*", ICON_RECEIVED),
    ("*Returned:*", ICON_RETURNED),
    ("*Withdrawn:*", "\U0001F6AB"),
    ("*Earlier:*", "\U0001F558"),
    ("*Source:*", "\U0001F50E"),
    ("MASTER LOGS:", "\U0001F4CA"),
    # the same lines in an Arabic answer (zevbot.dc.arabic_text)
    ("*المرجع:*", "\U0001F4C4"), ("*العنوان:*", "\U0001F4DD"), ("*التقديم:*", ICON_SUBMITTED),
    ("*استلام الاستشاري:*", ICON_RECEIVED), ("*الإرجاع:*", ICON_RETURNED), ("*السحب:*", "\U0001F6AB"),
    ("*سابقاً:*", "\U0001F558"), ("*المصدر:*", "\U0001F50E"),
)

# one-line list items "*MAT-ZZZ-0042* HDPE Geomesh — Rev 02 returned 12 Nov, ...": an icon per document type
TYPE_ICON = {
    "MAT": "\U0001F4E6", "PRQ": "\U0001F4CB", "MS": "\U0001F6E0️", "SD": "\U0001F4D0",
    "TEC": "\U0001F4D1", "SAM": "\U0001F9EA", "RFI": "❓", "CVI": "\U0001F4C4", "NCR": "\U0001F6A9",
    "SOR": "\U0001F6A9", "WFI": "\U0001F9BA", "WIR": "\U0001F50D", "MIR": "\U0001F69A",
}
_ITEM_RE = re.compile(r"^\*([A-Z]{2,3})-[A-Z0-9]+-\d+\*[^\n]* — ")
WARN_STARTS = (
    "MASTER LOGS not updated yet",
    "MASTER LOGS has not logged", "MASTER LOGS does not have", "MASTER LOGS has no decision",
    "MASTER LOGS differs", "MASTER LOGS is used", "MASTER LOGS says", "MASTER LOGS has neither",
)
# a single-item headline already carries its own icon: "*Paver: withdrawn* 🚫"
_HEAD_RE = re.compile(r"^\*[^*\n]+: [^*\n]+\*(?: \S+)?$")
# a timeline event line: "• 22 Oct 2026: Submitted (MASTER LOGS)"
_EVENT_RE = re.compile(r"^• (\d{1,2} [A-Z][a-z]{2} \d{4}|Date not logged): (.+)$")
ICON_TIMELINE = "\U0001F5D3\uFE0F"


def _event_icon(rest: str) -> str:
    if rest.startswith(("Submitted", "Resubmitted")):
        return ICON_SUBMITTED
    if rest.startswith("Received by consultant"):
        return ICON_RECEIVED
    if rest.startswith("Withdrawn"):
        return STATUS_ICON["withdrawn"]
    if rest.startswith("Returned, "):
        words = rest[len("Returned, "):].split(" (")[0]
        return STATUS_ICON.get(words.strip().lower(), ICON_RETURNED)
    return ICON_RETURNED


def _ar_status() -> dict:
    from zevbot.dc.answers import STATUS_AR
    return STATUS_AR


_AR_STATUS = _ar_status()


def status_icon(words: str) -> str:
    return STATUS_ICON.get((words or "").strip().lower(), ICON_UNKNOWN)


def _lead_icon(text: str) -> str:
    """Icon for text that starts with a status or verb, e.g. 'Approved on 7 Aug ...'."""
    low = (text or "").strip().lower()
    if low.startswith("submitted"):
        return ICON_SUBMITTED
    for words in sorted(STATUS_ICON, key=len, reverse=True):  # 'approved as noted' before 'approved'
        if low.startswith(words):
            return STATUS_ICON[words]
    if low.startswith("returned"):
        return ICON_RETURNED
    return "\U0001F551"


def _line(ln: str) -> str:
    bullet = BULLET + " "
    ev = _EVENT_RE.match(ln)
    if ev:
        return f"{_event_icon(ev.group(2))} {ln[len(bullet):]}"
    if ln.startswith(bullet + "*Status:*"):
        value = ln[len(bullet + "*Status:*"):]
        return f"{status_icon(value)} *Status:*{value}"
    if ln.startswith(bullet + "*الحالة:*"):
        value = ln[len(bullet + "*الحالة:*"):]
        english = next((k for k, v in _AR_STATUS.items() if v == value.strip()), "")
        return f"{status_icon(english)} *الحالة:*{value}"
    if ln.startswith(bullet + "Latest: "):
        rest = ln[len(bullet + "Latest: "):]
        return f"{_lead_icon(rest)} *Latest:* {rest}"
    for label, icon in LABEL_ICON:
        if ln.startswith(bullet + label):
            return f"{icon} {ln[len(bullet):]}"
    if ln.startswith("Status: "):
        return f"{status_icon(ln[len('Status: '):])} {ln}"
    if ln.startswith("Submitted ") and ("· Returned" in ln or "· Withdrawn" in ln):
        return "\U0001F4C5 " + ln
    if ln.startswith("MASTER LOGS and email agree"):
        return "✅ " + ln
    if ln.startswith(WARN_STARTS):
        return ICON_WARN + " " + ln
    if ln.startswith("Email data"):
        return "\U0001F4E7 " + ln
    if ln.startswith("Mail checked up to"):
        return "\U0001F4EC " + ln
    if ln.startswith("No email found"):
        return "\U0001F4ED " + ln
    if ln.startswith("Send a reference"):
        return "\U0001F4A1 " + ln
    if ln.startswith("Nothing found"):
        return "\U0001F50D " + ln
    item = _ITEM_RE.match(ln)
    if item:
        return f"{TYPE_ICON.get(item.group(1), chr(0x1F4C4))} {ln}"
    if ln.startswith("*") and "items match" in ln:
        return "\U0001F50E " + ln
    if ln.startswith("*") and "latest update*" in ln:
        return "\U0001F504 " + ln
    if ln.startswith("*") and ": timeline*" in ln:
        return ICON_TIMELINE + " " + ln
    if ln.startswith("*") and "no submission date logged*" in ln:
        return ICON_WARN + " " + ln
    if _HEAD_RE.match(ln):
        return ln
    if ln.startswith("*") and " · " in ln and "submitted*" not in ln:
        return "\U0001F4C4 " + ln  # a '*REF* Rev n · title' block head
    return ln


def decorate(text: str) -> str:
    """Add one leading emoji per recognised line; leave everything else untouched."""
    if not text:
        return text
    if re.match(r"^(?!•)\S{1,4} \*[^*\n]+\*$", text.split("\n", 1)[0]):
        return text              # a house-style card (zevbot/housestyle.py) already carries its own icons
    if any(ln.startswith("\U0001F50E *") for ln in text.split("\n")):
        return text              # a designed topic list: its one icon is in the heading, never one per row
    res = "\n".join(_line(ln) for ln in text.split("\n"))
    return res if len(res) <= DECORATED_MAX else cap(res, DECORATED_MAX)
