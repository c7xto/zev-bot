"""SYNTHETIC fixture for the agent bench: a MASTER LOGS workbook, a Gmail index and a cover sheet cache, written to a
temp folder at run time (nothing real, nothing committed as data). Today is 25 Nov 2026 (Dubai).

The rows mirror the two real failures of 25 Nov in invented words: two recent code C wall shop drawings (a returned
Rev 01 each), an old code A wall, an old code C wall, a mechanical item with the same number as another discipline's,
an item still with the consultant, and enough other returns to make a 16-item list card.

  build(folder) -> {"config": path, "state_dir": path, "now": epoch, "tmp_dir": path, "cards": {name: text}}
"""
from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path

from tests.fixtures.dc_synthetic import DUBAI, make_gmail_index, make_workbook

NOW = _dt.datetime(2026, 11, 25, 12, 0, tzinfo=DUBAI).timestamp()
SYNC = "2026-11-25T06:00:00+00:00"
D = _dt.date

ROWS = [
    ("ZZ-TEST-SD-STR-AA-BB-0084", "0", "Retaining wall reinforcement shop drawings", D(2026, 10, 14), D(2026, 11, 2), "C"),
    ("", "1", "", D(2026, 11, 12), D(2026, 11, 24), "C"),
    ("ZZ-TEST-SD-LAN-AA-BB-0046", "0", "Feature wall and planter shop drawings", D(2026, 10, 20), D(2026, 11, 4), "C"),
    ("", "1", "", D(2026, 11, 11), D(2026, 11, 23), "C"),
    ("ZZ-TEST-SD-STR-AA-BB-0070", "0", "Boundary wall footing shop drawings", D(2026, 8, 20), D(2026, 9, 10), "A"),
    ("ZZ-TEST-SD-ARC-AA-BB-0012", "0", "Screen wall details shop drawings", D(2026, 8, 25), D(2026, 9, 30), "C"),
    ("ZZ-TEST-SD-MEC-AA-BB-0046", "0", "Pump room pipework shop drawings", D(2026, 11, 12), D(2026, 11, 20), "B"),
    ("ZZ-TEST-SD-MEC-AA-BB-0050", "0", "Chilled water riser shop drawings", D(2026, 11, 18), "", "UR"),
    ("ZZ-TEST-MAT-LAN-AA-BB-0003", "0", "Irrigation valve chamber", D(2026, 11, 1), D(2026, 11, 15), "B"),
    ("ZZ-TEST-MAT-LAN-AA-BB-0013", "0", "Paving sample pedestal", D(2026, 11, 3), D(2026, 11, 16), "A"),
    ("ZZ-TEST-MAT-LAN-AA-BB-0030", "0", "Planting soil mix", D(2026, 10, 28), D(2026, 11, 10), "A"),
]
# ten more returns so a card of 16 items exists (newest return first by number: 0101 is the oldest)
LIST_KEYS = ["SD-STR-0084", "SD-LAN-0046", "SD-MEC-0046", "MAT-LAN-0003", "MAT-LAN-0013", "MAT-LAN-0030",
             "SD-STR-0070", "SD-ARC-0012"]
for i in range(1, 9):
    ROWS.append((f"ZZ-TEST-MAT-ELE-AA-BB-{100 + i:04d}", "0", f"Cable tray type {i}", D(2026, 9, 20) + _dt.timedelta(days=4 * i),
                 D(2026, 10, 1) + _dt.timedelta(days=4 * i), "A" if i % 2 else "B"))
    LIST_KEYS.append(f"MAT-ELE-{100 + i:04d}")

MAILS = [
    ("m-mec50-sub", "2026-11-18T09:00:00+04:00", "ZZ-TEST-SD-MEC-AA-BB-0050_00 submission", ["SD-MEC-0050"], "00",
     None, "submission", "Please find attached."),
    ("m-str84-ret", "2026-11-24T15:00:00+04:00", "RE: ZZ-TEST-SD-STR-AA-BB-0084_01 returned", ["SD-STR-0084"], "01",
     {"SD-STR-0084": {"rev": "1", "status": "C"}}, "return", "Returned, see comments."),
]

# (ref, rev, kind, pages): the cached copies that file_availability and the page-count cases can see
CACHE = [
    ((("SD", "STR", 84)), 1, "commented", 6), ((("SD", "STR", 84)), 1, "comment_sheet", 3),
    ((("SD", "STR", 84)), 1, "fresh_signed", 5), ((("SD", "LAN", 46)), 1, "commented", 5),
    ((("SD", "LAN", 46)), 1, "comment_sheet", 2), ((("SD", "MEC", 46)), 0, "commented", 4),
    ((("SD", "MEC", 46)), 0, "comment_sheet", 2), ((("MAT", "LAN", 3)), 0, "commented", 3),
    ((("SD", "MEC", 50)), 0, "fresh_signed", 4),
]


def _cache(root: Path) -> None:
    from zevbot import transmittals as TX
    c = TX.Cache(root)
    for ref, rev, kind, pages in CACHE:
        data = b"%PDF-1.4 synthetic " + f"{ref}{rev}{kind}".encode()
        if kind == "comment_sheet":
            c.put_comment(ref, rev, data, pages, TX.RANK_LOCAL, f"synthetic/{kind}", 1.0)
        else:
            c.put(ref, rev, kind, data, pages, TX.RANK_LOCAL, f"synthetic/{kind}", 1.0)


def _cards(svc, ctx) -> dict:
    from zevbot.dc import display as D_
    recs = []
    for k in LIST_KEYS:
        r = svc._latest_named(k, ctx)
        if r is not None:
            recs.append(r)
    text, _shown = D_.multiple_page(recs, len(recs), "Recent returns", ctx["gmail"], ctx["today"])
    one = svc.lookup("SD-LAN-0046", "admin", "bench")["display"]
    pending = svc.lookup("SD-MEC-0050", "admin", "bench")["display"]
    three = [svc._latest_named(k, ctx) for k in ("SD-MEC-0046", "SD-STR-0084", "MAT-LAN-0003")]
    three_text, _ = D_.multiple_page(three, 3, "Returned this month", ctx["gmail"], ctx["today"])
    # the numbered list card of the bot ("1. *KEY* title"), in key order, not in date order: "recent ones" must reorder
    lines = ["🔎 *Returns — 16 items*", ""]
    for n, k in enumerate(sorted(LIST_KEYS), 1):
        r = svc._latest_named(k, ctx)
        lines.append(f"{n}. *{k}* {D_.clean_title(r['title'])}")
    lines += ["", "_Reply with a number._"]
    return {"list16": text, "numbered16": chr(10).join(lines), "three_items": three_text, "status_lan46": one,
            "status_mec50": pending}


def build(folder: Path) -> dict:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    wb = make_workbook(folder / "master_logs.xlsx", ROWS)
    gi = make_gmail_index(folder / "gmail_index.sqlite", SYNC, MAILS)
    tx = folder / "transmittals"
    _cache(tx)
    cfg = {"paths": {"master_logs": str(wb), "gmail_index": str(gi), "dc_discrepancies": str(folder / "disc.sqlite")},
           "dc": {}, "transmittals": {"dir": str(tx), "enabled": True}}
    cfg_path = folder / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    state = folder / "state"
    state.mkdir(exist_ok=True)
    out = {"config": str(cfg_path), "state_dir": str(state), "now": NOW, "tmp_dir": str(folder / "copies"), "cards": {}}
    (folder / "copies").mkdir(exist_ok=True)
    from zevbot.agent_tools import make_service
    svc = make_service(out)
    _q, ctx = svc._start("", "admin", "bench")
    svc.prime_mail(LIST_KEYS + ["SD-LAN-0046", "SD-MEC-0050"], ctx)
    out["cards"] = _cards(svc, ctx)
    return out
