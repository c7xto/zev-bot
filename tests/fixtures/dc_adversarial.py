"""SYNTHETIC adversarial DC fixtures: one invented reference per confusion pattern the self-audit finds in real data
(zevbot/dc/audit.py) plus the ones the owner listed. Invented refs ("ADV"), titles and mails only.

Each entry of PATTERNS: key -> (pattern, what the answer must say / must not say). The bench cases in
bench/cases/dc_adversarial.jsonl and tests/zevbot/test_dc_brain.py read the same fixture.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook

D = _dt.date
P = "ZZ-TEST-"
ADV_SYNC = "2026-11-14T05:00:00+00:00"                     # 09:00 Dubai
ADV_NOW = _dt.datetime(2026, 11, 14, 12, 0, tzinfo=_dt.timezone(_dt.timedelta(hours=4))).timestamp()


def ref(t, d, n):
    return f"{P}{t}-{d}-AA-BB-{n:04d}"


# (ref, rev, title, sent, returned, status[, consultant received])
ROWS = [
    # A1 rev label slip, answered by a later return (the owner-reported rev-slip class)
    (ref("SD", "ADV", 1), "0", "Adversarial slip returned", "", D(2026, 8, 31), "C", D(2026, 7, 28)),
    ("", "1", "", "", D(2026, 9, 29), "C", D(2026, 9, 9)),
    ("", "2", "", "", D(2026, 11, 11), "C", D(2026, 10, 20)),
    # A2 rev label slip, MASTER LOGS logged the same submission (still open)
    (ref("SD", "ADV", 2), "0", "Adversarial slip logged", D(2026, 9, 1), D(2026, 9, 20), "C"),
    ("", "1", "", D(2026, 10, 25), "", "UR"),
    # A3 a genuinely open resubmission after the last return
    (ref("SD", "ADV", 3), "0", "Adversarial genuinely open", D(2026, 9, 10), D(2026, 10, 1), "C"),
    # A4 an email rev that skips revisions
    (ref("SD", "ADV", 4), "0", "Adversarial rev jump", D(2026, 9, 1), D(2026, 9, 15), "C"),
    # A5 the same submission mailed twice
    (ref("MAT", "ADV", 5), "0", "Adversarial duplicate mails", D(2026, 10, 5), D(2026, 10, 20), "B"),
    # A6 a RE: / FW: chain of one return
    (ref("MAT", "ADV", 6), "0", "Adversarial forwarded chain", D(2026, 10, 1), D(2026, 10, 15), "A"),
    # A7 withdrawn by mail, then sent again under the same rev
    (ref("SD", "ADV", 7), "0", "Adversarial withdrawn reissued", D(2026, 10, 1), "", "UR"),
    # A8 withdrawn (log W), then the next rev
    (ref("SD", "ADV", 8), "0", "Adversarial withdrawn next", D(2026, 10, 1), D(2026, 10, 3), "W"),
    ("", "1", "", D(2026, 10, 10), "", "UR"),
    # A9 a W row kept beside the real row of the same rev
    (ref("TEC", "ADV", 9), "0", "Adversarial cancelled row beside", "", "", "W"),
    ("", "0", "", "", D(2026, 8, 31), "C"),
    ("", "1", "", "", D(2026, 9, 29), "C"),
    # A10 a status with no return date
    (ref("MAT", "ADV", 10), "0", "Adversarial status no date", D(2026, 9, 1), "", "A"),
    # A11 a return date with no status
    (ref("MAT", "ADV", 11), "0", "Adversarial date no status", D(2026, 9, 1), D(2026, 9, 15), ""),
    # A12 a status written another way
    (ref("MAT", "ADV", 12), "0", "Adversarial status variant", D(2026, 9, 1), D(2026, 9, 12), "B - Approved as Noted"),
    # A13 a return date before the submission (a typo)
    (ref("SD", "ADV", 13), "0", "Adversarial date order", D(2026, 10, 20), D(2026, 10, 2), "C"),
    # A14 the same rev logged twice (one returned)
    (ref("SD", "ADV", 14), "0", "Adversarial duplicate rows", D(2026, 9, 1), "", ""),
    ("", "0", "", D(2026, 9, 1), D(2026, 9, 20), "B"),
    # A15 revision cells written R1 / Rev.02
    (ref("MAT", "ADV", 15), "0", "Adversarial rev formats", D(2026, 8, 1), D(2026, 9, 1), "C"),
    ("", "R1", "", D(2026, 9, 10), D(2026, 10, 1), "C"),
    ("", "Rev.02", "", D(2026, 10, 20), "", "UR"),
    # A16 the return mail's code disagrees with MASTER LOGS
    (ref("SD", "ADV", 16), "0", "Adversarial code disagree", D(2026, 10, 1), D(2026, 10, 20), "B"),
    # A17 time zones: a 'Rev 03' mail at 01:30 Dubai on the day rev 2 was returned is not answered by that return
    (ref("SD", "ADV", 17), "0", "Adversarial time zone", D(2026, 9, 1), D(2026, 9, 20), "C"),
    ("", "1", "", D(2026, 9, 25), D(2026, 10, 10), "C"),
    ("", "2", "", D(2026, 10, 20), D(2026, 11, 11), "C"),
    # A18 one mail naming two references (a mail-level rev: unknown for each)
    (ref("MAT", "ADV", 18), "0", "Adversarial shared mail one", D(2026, 9, 1), D(2026, 9, 20), "C"),
    ("", "1", "", D(2026, 10, 5), "", "UR"),
    (ref("MAT", "ADV", 19), "0", "Adversarial shared mail two", D(2026, 10, 6), "", "UR"),
    # A19 the mail spells the number another way (020 for 0020)
    (ref("SD", "ADV", 20), "0", "Adversarial number spelling", D(2026, 10, 1), "", "UR"),
    # A20 a return mail with no revision (truncated subject)
    (ref("MAT", "ADV", 21), "0", "Adversarial truncated subject", D(2026, 9, 1), D(2026, 9, 10), "C"),
    ("", "1", "", D(2026, 10, 15), "", "UR"),
    # A21 the same rev sent again weeks later
    (ref("MAT", "ADV", 22), "0", "Adversarial resend", D(2026, 10, 1), "", "UR"),
    # A22 a revision missing from MASTER LOGS
    (ref("SD", "ADV", 23), "0", "Adversarial skipped rev", D(2026, 8, 1), D(2026, 8, 20), "C"),
    ("", "2", "", D(2026, 10, 1), "", "UR"),
    # A23 a mail with the wrong type prefix (TEC for an SD item): never merged
    (ref("SD", "ADV", 24), "0", "Adversarial wrong prefix", D(2026, 10, 1), "", "UR"),
    # A24 (probe B) a slip answered by Rev 2's return, then a REAL Rev 3 mailed under the same label after it
    (ref("SD", "ADV", 25), "0", "Adversarial label reused", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 9, 8), D(2026, 9, 29), "C"),
    ("", "2", "", D(2026, 10, 19), D(2026, 11, 11), "C", D(2026, 10, 20)),
    # A25 (probe D) MASTER LOGS lags: no Rev 2 row; a slip and the consultant's Rev 2 return mail
    (ref("SD", "ADV", 26), "0", "Adversarial log lags", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 9, 8), D(2026, 9, 29), "C"),
    # A26 (probe H2) the latest logged rev withdrawn AFTER a mail labelled one rev higher
    (ref("SD", "ADV", 27), "0", "Adversarial withdrawn after mail", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 9, 8), D(2026, 9, 29), "C"),
    ("", "2", "", D(2026, 10, 12), D(2026, 11, 11), "W"),
    # A27 (probe J) an older rev returned late in the log, while the latest logged rev is open
    (ref("SD", "ADV", 28), "0", "Adversarial late old return", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 9, 8), D(2026, 10, 25), "C"),
    ("", "2", "", D(2026, 10, 12), "", "UR"),
    # A28 (Fable N1) a quick turnaround: Rev 1 sent 12 Oct, returned 18 Oct; a real Rev 2 mailed 19 Oct is open
    (ref("SD", "ADV", 29), "0", "Adversarial quick turnaround", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 10, 12), D(2026, 10, 18), "C"),
    # A29 (Fable N13) a mail rev with its own return: a real parallel revision, never folded
    (ref("SD", "ADV", 30), "0", "Adversarial own return", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 10, 12), D(2026, 11, 11), "C"),
    # A30 (Fable N5c) MASTER LOGS shows the rev withdrawn; reissued under the same rev and returned by mail
    (ref("SD", "ADV", 31), "0", "Adversarial reopened rev", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 10, 12), D(2026, 10, 15), "W"),
    # A31 (Fable I2) a several-reference return whose table names only another ref: never attached here
    (ref("SD", "ADV", 32), "0", "Adversarial unnamed shared return", D(2026, 8, 1), D(2026, 8, 31), "C"),
    ("", "1", "", D(2026, 10, 12), D(2026, 10, 18), "C"),
]


def m(mid, date, refs, rev, direction, status=None, subj=None):
    st = {r: {"rev": rev, "status": status} for r in refs} if status and rev is not None else (
        {r: status for r in refs} if status else None)
    s = subj or (f"{'RE: ' if direction == 'return' else ''}{refs[0]}_{rev or ''} {direction}")
    return (mid, date, s, list(refs), rev, st, direction, "Synthetic mail.")


MAILS = [
    m("a1s2", "2026-10-12T10:30:00+04:00", ["SD-ADV-0001"], "02", "submission"),
    m("a1s3", "2026-10-20T13:50:00+04:00", ["SD-ADV-0001"], "03", "submission"),
    m("a1r2", "2026-11-11T12:10:00+04:00", ["SD-ADV-0001"], "02", "return"),
    m("a2s2", "2026-10-25T11:00:00+04:00", ["SD-ADV-0002"], "02", "submission"),
    m("a3s1", "2026-10-20T11:00:00+04:00", ["SD-ADV-0003"], "01", "submission"),
    m("a4s2", "2026-10-12T11:00:00+04:00", ["SD-ADV-0004"], "02", "submission"),
    m("a5s0", "2026-10-05T09:00:00+04:00", ["MAT-ADV-0005"], "00", "submission"),
    m("a5s0b", "2026-10-05T09:05:00+04:00", ["MAT-ADV-0005"], "00", "submission"),
    m("a5r0", "2026-10-20T10:00:00+04:00", ["MAT-ADV-0005"], "0", "return", "B"),
    m("a6r0", "2026-10-15T10:00:00+04:00", ["MAT-ADV-0006"], "0", "return", "A"),
    m("a6r0f", "2026-10-16T09:00:00+04:00", ["MAT-ADV-0006"], "0", "return", "A",
      subj="FW: RE: ZZ-TEST-MAT-ADV-AA-BB-0006 return"),
    m("a7s0", "2026-10-01T10:00:00+04:00", ["SD-ADV-0007"], "00", "submission"),
    m("a7w0", "2026-10-03T10:00:00+04:00", ["SD-ADV-0007"], "00", "withdrawal",
      subj="Withdrawal of Submission ZZ-TEST-SD-ADV-AA-BB-0007"),
    m("a7s0b", "2026-10-10T10:00:00+04:00", ["SD-ADV-0007"], "00", "submission"),
    m("a8w0", "2026-10-03T10:00:00+04:00", ["SD-ADV-0008"], "00", "withdrawal"),
    m("a8s1", "2026-10-10T10:00:00+04:00", ["SD-ADV-0008"], "01", "submission"),
    m("a16r0", "2026-10-20T10:00:00+04:00", ["SD-ADV-0016"], "0", "return", "C"),
    m("a17s3", "2026-11-10T21:30:00+00:00", ["SD-ADV-0017"], "03", "submission"),   # 01:30 Dubai on 11 Nov
    m("a18r", "2026-10-20T10:00:00+04:00", ["MAT-ADV-0018", "MAT-ADV-0019"], "01", "return"),
    m("a20s", "2026-10-01T10:00:00+04:00", ["SD-ADV-020"], "00", "submission"),
    m("a21r", "2026-10-30T10:00:00+04:00", ["MAT-ADV-0021"], None, "return",
      subj="RE: ZZ-TEST-MAT-ADV-AA-BB-0021"),
    m("a22s0", "2026-10-01T10:00:00+04:00", ["MAT-ADV-0022"], "00", "submission"),
    m("a22s0b", "2026-10-15T10:00:00+04:00", ["MAT-ADV-0022"], "00", "submission"),
    m("a24r", "2026-10-20T10:00:00+04:00", ["TEC-ADV-0024"], "00", "return", "A"),
    m("a25s2", "2026-10-12T10:30:00+04:00", ["SD-ADV-0025"], "02", "submission"),
    m("a25s3", "2026-10-20T13:50:00+04:00", ["SD-ADV-0025"], "03", "submission"),
    m("a25r2", "2026-11-11T12:10:00+04:00", ["SD-ADV-0025"], "02", "return"),
    m("a25s3b", "2026-11-13T09:00:00+04:00", ["SD-ADV-0025"], "03", "submission"),
    m("a26s2", "2026-10-12T10:30:00+04:00", ["SD-ADV-0026"], "02", "submission"),
    m("a26s3", "2026-10-20T13:50:00+04:00", ["SD-ADV-0026"], "03", "submission"),
    m("a26r2", "2026-11-11T12:10:00+04:00", ["SD-ADV-0026"], "2", "return", "C"),
    m("a27s2", "2026-10-12T10:30:00+04:00", ["SD-ADV-0027"], "02", "submission"),
    m("a27s3", "2026-10-20T13:50:00+04:00", ["SD-ADV-0027"], "03", "submission"),
    m("a28s2", "2026-10-12T10:30:00+04:00", ["SD-ADV-0028"], "02", "submission"),
    m("a28s3", "2026-10-20T13:50:00+04:00", ["SD-ADV-0028"], "03", "submission"),
    m("a29s1", "2026-10-12T10:00:00+04:00", ["SD-ADV-0029"], "01", "submission"),
    m("a29s2", "2026-10-19T10:00:00+04:00", ["SD-ADV-0029"], "02", "submission"),
    m("a30s1", "2026-10-12T10:00:00+04:00", ["SD-ADV-0030"], "01", "submission"),
    m("a30s2", "2026-10-20T10:00:00+04:00", ["SD-ADV-0030"], "02", "submission"),
    m("a30r2", "2026-11-12T12:10:00+04:00", ["SD-ADV-0030"], "02", "return"),
    m("a31w1", "2026-10-15T10:00:00+04:00", ["SD-ADV-0031"], "01", "withdrawal"),
    m("a31s1", "2026-10-28T10:00:00+04:00", ["SD-ADV-0031"], "01", "submission"),
    m("a31r1", "2026-11-11T12:10:00+04:00", ["SD-ADV-0031"], "1", "return", "C"),
    m("a32s2", "2026-10-20T10:00:00+04:00", ["SD-ADV-0032"], "02", "submission"),
    ("a32rx", "2026-11-11T12:10:00+04:00", "RE: x_00 return", ["SD-ADV-0005", "SD-ADV-0032"], "00",
     {"SD-ADV-0005": {"rev": "0", "status": "C"}}, "return", "Synthetic mail."),
]


def build(folder: Path) -> dict:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    wb = make_workbook(folder / "adv_master_logs.xlsx", rows=ROWS)
    gi = folder / "adv_gmail_index.sqlite"
    if gi.exists():
        gi.unlink()
    make_gmail_index(gi, ADV_SYNC, mails=MAILS)
    return {"master_logs": str(wb), "gmail_index": str(gi), "dc_discrepancies": str(folder / "adv_disc.sqlite")}
