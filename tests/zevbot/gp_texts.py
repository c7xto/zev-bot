"""The gate pass flow's messages for the tests (no tests here): built with the flow's own card builder so a wording
change is made once. head() is the bold heading of a card, for the asks whose rows depend on the request."""
from __future__ import annotations

import re

from zevbot.gatepass.flow import T

PREPARING, MATERIAL, PHOTOS = T("en", "preparing"), T("en", "material"), T("en", "photos")
CANCELLED, EDIT_WHAT, EDIT_NONE, EXPIRED = T("en", "cancelled"), T("en", "edit_what"), T("en", "edit_none"), T("en", "expired")
UNREAD = T("en", "list_unread")
MODE = T("en", "mode")
AR_PREPARING, AR_PHOTOS, AR_CANCELLED = T("ar", "preparing"), T("ar", "photos"), T("ar", "cancelled")
PLATE_RANGE_3, AR_PLATE_RANGE_3 = T("en", "plate_range", n=3), T("ar", "plate_range", n=3)
HEAD_PLATE, HEAD_PLATE_UNREAD, HEAD_PICK, HEAD_DRIVER = "Plate needed", "Plate not readable", "Which plate?", "Driver needed"


def head(text: str) -> str:
    m = re.match(r"^\S{1,4} \*([^*\n]+)\*", text or "")
    return m.group(1) if m else ""
