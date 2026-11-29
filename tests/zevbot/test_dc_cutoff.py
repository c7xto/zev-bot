"""The owner's Kestrel logging cutoff in DC cards (QA-11): every rule branch, UTC conversion, and the card note.

Rule (demo-logging skill section 2): Gmail time -> UAE (UTC+4) first. Mon-Fri before 16:00 same day, after 16:00 next
calendar day (Friday after 16:00 -> Saturday). Saturday before 10:00 same day, after 10:00 -> Monday. A Sunday INCOMING
consultant return -> Monday. Exactly 16:00, exactly 10:00 and a Sunday OUTGOING mail are unspecified: left unshifted.
Card: the effective date is compared with MASTER LOGS; agree -> the log's date, no note; differ or no log date -> the
effective date with "(from email)" (the raw sent time rides in the note when the cutoff moved it or the time is unruled).
SYNTHETIC data only (invented refs and mails)."""
from __future__ import annotations

import datetime as dt
import re
import unittest

from zevbot.dc import arabic_text as AT
from zevbot.dc import display as D
from zevbot.dc import guard as G
from zevbot.dc.cutoff import effective_log_date, unspecified
from tests.zevbot.test_dc_lookup import DCCase
from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook

DXB = dt.timezone(dt.timedelta(hours=4))
D_ = dt.date


def ts(d, hh, mm, ss=0):
    return dt.datetime(2026, 10, d, hh, mm, ss, tzinfo=DXB)


# October 2026: Mon 12, Tue 13, Wed 14, Thu 15, Fri 16, Sat 17, Sun 18, Mon 19
class TestCutoffRule(unittest.TestCase):
    def test_weekday_before_1600_is_same_day(self):
        for d in (12, 13, 14, 15, 16):                                   # Mon..Fri
            self.assertEqual(effective_log_date(ts(d, 15, 59)), D_(2026, 10, d))
            self.assertEqual(effective_log_date(ts(d, 0, 0)), D_(2026, 10, d))

    def test_weekday_after_1600_is_the_next_calendar_day(self):
        self.assertEqual(effective_log_date(ts(12, 16, 1)), D_(2026, 10, 13))    # Mon -> Tue
        self.assertEqual(effective_log_date(ts(13, 17, 7)), D_(2026, 10, 14))
        self.assertEqual(effective_log_date(ts(15, 23, 59)), D_(2026, 10, 16))   # Thu -> Fri
        self.assertEqual(effective_log_date(ts(13, 16, 0, 1)), D_(2026, 10, 14))  # one second past 16:00 is after

    def test_friday_after_1600_is_saturday_not_monday(self):
        self.assertEqual(effective_log_date(ts(16, 16, 30)), D_(2026, 10, 17))
        self.assertEqual(effective_log_date(ts(16, 23, 59)), D_(2026, 10, 17))
        self.assertEqual(effective_log_date(ts(16, 15, 59)), D_(2026, 10, 16))

    def test_saturday_before_1000_is_same_day_after_is_monday(self):
        self.assertEqual(effective_log_date(ts(17, 0, 0)), D_(2026, 10, 17))
        self.assertEqual(effective_log_date(ts(17, 9, 59)), D_(2026, 10, 17))
        self.assertEqual(effective_log_date(ts(17, 10, 1)), D_(2026, 10, 19))    # -> Monday
        self.assertEqual(effective_log_date(ts(17, 18, 0)), D_(2026, 10, 19))

    def test_sunday_incoming_consultant_return_is_monday(self):
        for direction in ("return", "incoming"):
            self.assertEqual(effective_log_date(ts(18, 8, 0), direction), D_(2026, 10, 19))
            self.assertEqual(effective_log_date(ts(18, 23, 0), direction), D_(2026, 10, 19))
        self.assertFalse(unspecified(ts(18, 8, 0), "return"))

    def test_the_unspecified_boundaries_are_left_unshifted_and_flagged(self):
        self.assertEqual(effective_log_date(ts(13, 16, 0)), D_(2026, 10, 13))    # exactly 16:00, Tue
        self.assertEqual(effective_log_date(ts(16, 16, 0)), D_(2026, 10, 16))    # exactly 16:00, Fri
        self.assertEqual(effective_log_date(ts(17, 10, 0)), D_(2026, 10, 17))    # exactly 10:00, Sat
        for t in (ts(13, 16, 0), ts(16, 16, 0), ts(17, 10, 0)):
            self.assertTrue(unspecified(t))
        self.assertFalse(unspecified(ts(13, 15, 59)))
        self.assertFalse(unspecified(ts(13, 16, 0, 1)))

    def test_sunday_outgoing_or_unknown_direction_is_unspecified_and_unshifted(self):
        for direction in ("submission", "withdrawal", None, ""):
            self.assertEqual(effective_log_date(ts(18, 11, 0), direction), D_(2026, 10, 18))
            self.assertTrue(unspecified(ts(18, 11, 0), direction))

    def test_utc_is_converted_to_uae_first_across_midnight(self):
        # Tue 13 Oct 21:30 UTC is Wed 14 Oct 01:30 UAE: before 16:00, so Wednesday (not Tuesday)
        self.assertEqual(effective_log_date("2026-10-13T21:30:00Z"), D_(2026, 10, 14))
        # Tue 13 Oct 12:30 UTC is 16:30 UAE: after 16:00 -> Wednesday
        self.assertEqual(effective_log_date("2026-10-13T12:30:00+00:00"), D_(2026, 10, 14))
        # Thu 15 Oct 20:30 UTC is Fri 16 Oct 00:30 UAE: Friday, same day
        self.assertEqual(effective_log_date("2026-10-15T20:30:00Z"), D_(2026, 10, 16))
        # Fri 16 Oct 21:00 UTC is Sat 17 Oct 01:00 UAE: Saturday before 10:00, same day
        self.assertEqual(effective_log_date("2026-10-16T21:00:00Z"), D_(2026, 10, 17))
        # Fri 16 Oct 12:00 UTC is exactly 16:00 UAE: unspecified, unshifted
        self.assertEqual(effective_log_date("2026-10-16T12:00:00Z"), D_(2026, 10, 16))
        self.assertTrue(unspecified("2026-10-16T12:00:00Z"))
        # Sat 17 Oct 22:30 UTC is Sun 18 Oct 02:30 UAE: a consultant return -> Monday
        self.assertEqual(effective_log_date("2026-10-17T22:30:00Z", "return"), D_(2026, 10, 19))

    def test_a_naive_time_is_already_uae(self):
        self.assertEqual(effective_log_date(dt.datetime(2026, 10, 13, 16, 30)), D_(2026, 10, 14))


def sub_row(n, sent, status="UR", ret=""):
    return (f"ZZ-TEST-TEC-ZCO-AA-BB-{n:04d}", "0", f"Cutoff sample {n}", sent, ret, status)


def mail(mid, n, date, direction, status=None):
    return (mid, date, f"ZZ-TEST-TEC-ZCO-AA-BB-{n:04d}_00 {direction}", [f"TEC-ZCO-{n:04d}"], "00", status, direction,
            "Synthetic mail.")


NOW = dt.datetime(2026, 11, 14, 10, 0, tzinfo=DXB).timestamp()
ROWS = [
    sub_row(101, D_(2026, 10, 14)),                  # Tue 17:07 mail -> Wed 14: agrees with the log
    sub_row(102, D_(2026, 10, 19)),                  # Fri 16:30 mail -> Sat 17: the log says Monday, still differs
    sub_row(103, D_(2026, 10, 19)),                  # Sat 10:30 mail -> Mon 19: agrees
    sub_row(104, D_(2026, 10, 12), "B", D_(2026, 10, 19)),    # Sunday incoming return -> Mon 19: agrees
    sub_row(105, ""),                                # Sunday OUTGOING 11:00: unspecified; the log has no date
    sub_row(106, D_(2026, 10, 20)),                  # exactly 16:00 Tue: unruled, raw 13 Oct; the log matches neither day
    sub_row(107, D_(2026, 10, 22)),                  # exactly 10:00 Sat: unruled, raw 17 Oct; the log matches neither day
    sub_row(108, D_(2026, 10, 14)),                  # 13 Oct 21:30 UTC = Wed 14 01:30 UAE: agrees with the log
    sub_row(109, ""),                                # no date in the log: the effective date, noted
    sub_row(110, D_(2026, 10, 15)),                  # Wed 14 Oct 17:00 mail -> Thu 15: agrees
    sub_row(111, D_(2026, 10, 14)),                  # a plain Tue 13 Oct 11:00 mail, log 14 Oct: differs, same raw day
]
MAILS = [
    mail("m101", 101, "2026-10-13T17:07:00+04:00", "submission"),
    mail("m102", 102, "2026-10-16T16:30:00+04:00", "submission"),
    mail("m103", 103, "2026-10-17T10:30:00+04:00", "submission"),
    mail("m104s", 104, "2026-10-12T09:00:00+04:00", "submission"),
    mail("m104r", 104, "2026-10-18T09:00:00+04:00", "return", "B"),
    mail("m105", 105, "2026-10-18T11:00:00+04:00", "submission"),
    mail("m106", 106, "2026-10-13T16:00:00+04:00", "submission"),
    mail("m107", 107, "2026-10-17T10:00:00+04:00", "submission"),
    mail("m108", 108, "2026-10-13T21:30:00+00:00", "submission"),
    mail("m109", 109, "2026-10-15T09:05:00+04:00", "submission"),
    mail("m110", 110, "2026-10-14T17:00:00+04:00", "submission"),
    mail("m111", 111, "2026-10-13T11:00:00+04:00", "submission"),
]


class CutoffCardCase(DCCase):
    def setUp(self):
        super().setUp()
        self.wb = make_workbook(self.tmp / "ml_cut.xlsx", rows=ROWS)
        self.gi = make_gmail_index(self.tmp / "gi_cut.sqlite", last_sync="2026-11-14T09:30:00+04:00", mails=MAILS)
        self.clock.t = NOW
        self.svc = self.service()

    def row(self, n, label):
        text = self.ask(f"TEC-ZCO-{n:04d}")["display"]
        m = re.search(rf"^.*\*{label}:\* (.*)$", text, re.M)
        return (m.group(1) if m else None), text

    def rec(self, n):
        ctx = self.svc._start("x", "admin", "dc_lookup")[1]
        return self.svc._resolved(f"TEC-ZCO-{n:04d}", ctx).revs[0]


class TestCardNote(CutoffCardCase):
    def test_effective_date_agrees_with_the_log_shows_the_log_date_and_no_note(self):
        for n, want in ((101, "14 Oct 2026"), (103, "19 Oct 2026"), (108, "14 Oct 2026"), (110, "15 Oct 2026")):
            got, text = self.row(n, "Submitted")
            self.assertEqual(got, want, text)
            self.assertNotIn("(from email", text)
            self.assertNotIn("(email ", text)

    def test_sunday_incoming_return_agrees_with_the_log_no_note(self):
        got, text = self.row(104, "Returned")
        self.assertEqual(got, "19 Oct 2026", text)
        self.assertNotIn("(from email", text)

    def test_friday_after_1600_gives_saturday_and_still_differing_keeps_the_note_with_the_raw_time(self):
        got, text = self.row(102, "Submitted")
        self.assertEqual(got, "17 Oct 2026 (from email, 16 Oct, 4:30 PM)", text)

    def test_unspecified_boundaries_stay_raw_with_the_note_and_the_raw_time(self):
        self.assertEqual(self.row(106, "Submitted")[0], "13 Oct 2026 (from email, 13 Oct, 4:00 PM)")
        self.assertEqual(self.row(107, "Submitted")[0], "17 Oct 2026 (from email, 17 Oct, 10:00 AM)")

    def test_sunday_outgoing_is_unshifted_and_noted_when_the_log_has_no_date(self):
        self.assertEqual(self.row(105, "Submitted")[0], "18 Oct 2026 (from email, 18 Oct, 11:00 AM)")

    def test_log_without_a_date_shows_the_effective_date_from_email(self):
        self.assertEqual(self.row(109, "Submitted")[0], "15 Oct 2026 (from email)")   # Thu 09:05: no cutoff move

    def test_a_plain_difference_is_noted_without_a_time(self):
        self.assertEqual(self.row(111, "Submitted")[0], "13 Oct 2026 (from email)")

    def test_the_resolver_keeps_effective_date_raw_time_and_log_date_apart(self):
        rec = self.rec(102)
        self.assertEqual(rec["sent"], "2026-10-17")                           # effective
        self.assertEqual(rec["sent_email"], ts(16, 16, 30))                   # raw sent time, untouched
        self.assertEqual(rec["log"]["sent"], "2026-10-19")                    # the log's own date, untouched
        self.assertEqual(rec["consultant_received"], "")                      # no formal receipt invented
        agree = self.rec(101)
        self.assertEqual(agree["sent"], "2026-10-14")
        self.assertFalse(D.from_email(agree, "sent"))

    def test_list_lines_carry_the_plain_note_only_where_it_still_differs(self):
        today = dt.date(2026, 11, 14)
        self.assertIn("submitted 17 Oct (from email)", D.list_state(self.rec(102), today))
        self.assertNotIn("(from email)", D.list_state(self.rec(101), today))

    def test_every_card_is_clean(self):
        for n in range(101, 112):
            self.assert_clean(self.ask(f"TEC-ZCO-{n:04d}"))


# ---- unruled times: the log's day stands when it equals EITHER the raw day or the moved day (Fable review of 86df1cd)
def row2(n, sent="", status="UR", ret=""):
    return (f"ZZ-TEST-TEC-ZUN-AA-BB-{n:04d}", "0", f"Unruled sample {n}", sent, ret, status)


def mail2(mid, n, date, direction, status=None):
    return (mid, date, f"ZZ-TEST-TEC-ZUN-AA-BB-{n:04d}_00 {direction}", [f"TEC-ZUN-{n:04d}"], "00", status, direction,
            "Synthetic mail.")


SUN_OUT = "2026-10-18T11:00:00+04:00"     # Sunday 11:00, our own mail: unruled
EXACT_16 = "2026-10-13T16:00:00+04:00"    # Tuesday exactly 16:00: unruled
SAT_10 = "2026-10-17T10:00:00+04:00"      # Saturday exactly 10:00: unruled
ROWS2 = [
    row2(301, D_(2026, 10, 19)), row2(302, D_(2026, 10, 18)), row2(303, ""), row2(304, D_(2026, 10, 22)),   # Sunday out
    row2(311, D_(2026, 10, 14)), row2(312, D_(2026, 10, 13)), row2(313, D_(2026, 10, 20)),                  # exact 16:00
    row2(321, D_(2026, 10, 19)), row2(322, D_(2026, 10, 17)), row2(323, D_(2026, 10, 21)),                  # Sat 10:00
    row2(331, D_(2026, 10, 1), "W", D_(2026, 10, 19)), row2(332, D_(2026, 10, 1), "W", D_(2026, 10, 18)),  # Sunday W
    row2(333, D_(2026, 10, 1), "W", ""), row2(334, D_(2026, 10, 1), "W", D_(2026, 10, 22)),
]
MAILS2 = [
    *(mail2(f"u{n}", n, SUN_OUT, "submission") for n in (301, 302, 303, 304)),
    *(mail2(f"u{n}", n, EXACT_16, "submission") for n in (311, 312, 313)),
    *(mail2(f"u{n}", n, SAT_10, "submission") for n in (321, 322, 323)),
    *(mail2(f"u{n}s", n, "2026-10-12T09:00:00+04:00", "submission") for n in (331, 332, 333, 334)),
    *(mail2(f"u{n}", n, SUN_OUT, "withdrawal") for n in (331, 332, 333, 334)),
]


class TestUnruledTimesKeepAConsistentLogDate(DCCase):
    def setUp(self):
        super().setUp()
        self.wb = make_workbook(self.tmp / "ml_un.xlsx", rows=ROWS2)
        self.gi = make_gmail_index(self.tmp / "gi_un.sqlite", last_sync="2026-11-14T09:30:00+04:00", mails=MAILS2)
        self.clock.t = NOW
        self.svc = self.service()

    def row(self, n, label):
        text = self.ask(f"TEC-ZUN-{n:04d}")["display"]
        m = re.search(rf"^.*\*{label}:\* (.*)$", text, re.M)
        return (m.group(1) if m else None), text

    def disc_rows(self):
        import sqlite3
        if not self.disc.exists():
            return []
        con = sqlite3.connect(self.disc)
        try:
            return con.execute("select ref from discrepancies").fetchall()
        finally:
            con.close()

    def test_sunday_outgoing_log_matching_either_day_stands_with_no_note(self):
        self.assertEqual(self.row(301, "Submitted")[0], "19 Oct 2026")        # the moved day (Monday)
        self.assertEqual(self.row(302, "Submitted")[0], "18 Oct 2026")        # the raw day (Sunday)

    def test_exactly_1600_log_matching_either_day_stands_with_no_note(self):
        self.assertEqual(self.row(311, "Submitted")[0], "14 Oct 2026")        # next day
        self.assertEqual(self.row(312, "Submitted")[0], "13 Oct 2026")        # same day

    def test_saturday_exactly_1000_log_matching_either_day_stands_with_no_note(self):
        self.assertEqual(self.row(321, "Submitted")[0], "19 Oct 2026")        # Monday
        self.assertEqual(self.row(322, "Submitted")[0], "17 Oct 2026")        # Saturday

    def test_sunday_withdrawal_log_matching_either_day_stands_with_no_note(self):
        self.assertEqual(self.row(331, "Withdrawn")[0], "19 Oct 2026")
        self.assertEqual(self.row(332, "Withdrawn")[0], "18 Oct 2026")

    def test_no_note_and_no_discrepancy_row_when_the_log_is_consistent(self):
        for n in (301, 302, 311, 312, 321, 322, 331, 332):
            text = self.ask(f"TEC-ZUN-{n:04d}")["display"]
            self.assertNotIn("(from email", text, n)
        self.assertEqual(self.disc_rows(), [])

    def test_no_log_date_or_a_log_date_matching_neither_shows_the_raw_date_with_the_raw_time(self):
        self.assertEqual(self.row(303, "Submitted")[0], "18 Oct 2026 (from email, 18 Oct, 11:00 AM)")
        self.assertEqual(self.row(304, "Submitted")[0], "18 Oct 2026 (from email, 18 Oct, 11:00 AM)")
        self.assertEqual(self.row(313, "Submitted")[0], "13 Oct 2026 (from email, 13 Oct, 4:00 PM)")
        self.assertEqual(self.row(323, "Submitted")[0], "17 Oct 2026 (from email, 17 Oct, 10:00 AM)")
        self.assertEqual(self.row(333, "Withdrawn")[0], "18 Oct 2026 (from email, 18 Oct, 11:00 AM)")
        self.assertEqual(self.row(334, "Withdrawn")[0], "18 Oct 2026 (from email, 18 Oct, 11:00 AM)")

    def test_a_remaining_unruled_note_carries_the_raw_time_in_lists_and_update_mode(self):
        rec = None
        ctx = self.svc._start("x", "admin", "dc_lookup")[1]
        rec = self.svc._resolved("TEC-ZUN-0304", ctx).revs[0]
        self.assertIn("submitted 18 Oct (from email, 18 Oct, 11:00 AM)", D.list_state(rec, dt.date(2026, 11, 14)))
        ev = {"sub": {"date": "2026-10-18", "dt": rec["sent_email"], "status": None}}
        self.assertIn("(email, 18 Oct, 11:00 AM)", D._latest_line({**rec, "ev": ev}, "QQ"))
        sunday_ev = {"kind": "submitted", "date": "2026-10-18", "dt": rec["sent_email"], "source": "email", "mail": None}
        self.assertEqual(D.shifted_time(sunday_ev), "18 Oct, 11:00 AM")
        self.assertIn("a time the cutoff rule does not cover", D._event_sentence(rec, sunday_ev, "QQ", True))


class TestGuardChecksTheNote(CutoffCardCase):
    def _flags(self, n, change):
        res = self.ask(f"TEC-ZCO-{n:04d}")
        ctx = self.svc._start("x", "admin", "dc_lookup")[1]
        key = f"TEC-ZCO-{n:04d}"
        resolved = {key: self.svc._resolved(key, ctx)}
        refs = self.svc._ref_keys(ctx)
        self.assertEqual(G.check(res, resolved, refs), [])                # the real card passes
        return [v["rule"] for v in G.check({**res, "display": change(res["display"])}, resolved, refs)]

    def test_a_note_on_a_date_that_agrees_with_the_log_is_flagged(self):
        self.assertEqual(self._flags(101, lambda t: t.replace("14 Oct 2026", "14 Oct 2026 (from email)")),
                         ["from_email_unbacked"])

    def test_a_wrong_raw_time_in_the_note_is_flagged(self):
        self.assertEqual(self._flags(102, lambda t: t.replace("4:30 PM", "5:30 PM")), ["from_email_unbacked"])

    def test_a_note_on_the_wrong_field_is_flagged(self):
        got = self._flags(102, lambda t: t.replace("📅 *Submitted:* 17 Oct 2026 (from email, 16 Oct, 4:30 PM)",
                                                   "📅 *Submitted:* 17 Oct 2026\n📅 *Returned:* 19 Oct 2026 (from email)"))
        self.assertIn("from_email_unbacked", got)

    def test_a_backed_note_passes(self):
        self.assertEqual(self._flags(111, lambda t: t), [])


class TestArabicNote(unittest.TestCase):
    def test_the_note_with_a_raw_time_is_translated_and_the_time_kept(self):
        en = ("*X: submitted* \U0001F7E1\n• *Ref:* ZZ-TEST-SD-GEO-AA-BB-0001 (Rev 1)\n"
              "• *Submitted:* 17 Oct 2026 (from email, 16 Oct, 4:30 PM)\n• *Returned:* Not yet")
        out = AT.translate(en)
        line = [ln for ln in out.split("\n") if "4:30 PM" in ln][0]
        self.assertIn("(من البريد، 16 Oct, 4:30 PM)", line)
        self.assertNotIn("from email", out)

    def test_the_plain_note_is_translated(self):
        en = "*X: submitted* \U0001F7E1\n• *Submitted:* 17 Oct 2026 (from email)"
        self.assertIn("(من البريد)", AT.translate(en))


if __name__ == "__main__":
    unittest.main()
