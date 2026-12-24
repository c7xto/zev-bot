"""HSE closeout tracker (zevbot/closeouts): due-date maths (Sundays, SOR -> NCR), add / close / list, English and Arabic
commands by role, the reminder run (off by default, no recipients, one message, 3-day cadence), a restart keeps the state, the
pilot hook. Dubai time. Days: Mon 9 Nov 2026 ... Sun 15 Nov ... Mon 16 Nov ... Wed 18 Nov."""
from __future__ import annotations

import datetime as _dt
import json
import tempfile
import time
import unittest
from pathlib import Path

from zevbot import router as RT
from zevbot.closeouts import commands as C
from zevbot.closeouts import reminders as RM
from zevbot.closeouts import rules as R
from zevbot.closeouts import tracker as T
from zevbot.dc.cutoff import DUBAI
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_media_support import MediaCase

RCPT = "000000000001@s.whatsapp.net"
RCPT2 = "000000000005@s.whatsapp.net"


def at(d: int, hh: int = 9, mm: int = 30, month: int = 11) -> float:
    return _dt.datetime(2026, month, d, hh, mm, tzinfo=DUBAI).timestamp()


def dub(d: int, hh: int = 9, mm: int = 30) -> _dt.datetime:
    return _dt.datetime(2026, 11, d, hh, mm, tzinfo=DUBAI)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class TestDueDates(unittest.TestCase):
    def test_ncr_is_48_hours(self):
        self.assertEqual(R.due_at("NCR", dub(16, 10, 0)), dub(18, 10, 0))            # Mon -> Wed

    def test_sunday_does_not_count_for_an_ncr(self):
        # Sat 14 Nov 10:00: 14 h left on Saturday, Sunday skipped, 34 h on Monday -> Tue 17 Nov 10:00
        self.assertEqual(R.due_at("NCR", dub(14, 10, 0)), dub(17, 10, 0))
        self.assertEqual(R.due_at("NCR", dub(13, 20, 0)), dub(16, 20, 0))            # Fri 20:00: 4 h + Sat 24 h + Mon 20 h

    def test_an_item_opened_on_a_sunday_starts_on_monday(self):
        due = R.due_at("NCR", dub(15, 10, 0))
        self.assertEqual(due, _dt.datetime(2026, 11, 18, 0, 0, tzinfo=DUBAI))        # Mon 00:00 + 48 h
        self.assertEqual(R.due_label(due), "Tue 17 Nov 24:00")                       # reads as the end of Tuesday

    def test_sor_is_three_working_days(self):
        self.assertEqual(R.due_at("SOR", dub(11, 9, 30)), dub(14, 9, 30))            # Wed -> Sat, no Sunday between
        self.assertEqual(R.due_at("SOR", dub(12, 9, 30)), dub(16, 9, 30))            # Thu -> Mon: the Sunday is skipped
        self.assertEqual(R.due_at("SOR", dub(13, 9, 30)), dub(17, 9, 30))            # Fri -> Tue
        self.assertEqual(R.due_at("SOR", dub(9, 9, 30)), dub(12, 9, 30))             # Mon -> Thu

    def test_a_deadline_that_ends_exactly_at_midnight(self):
        self.assertEqual(R.due_label(R.due_at("NCR", dub(13, 0, 0))), "Sat 14 Nov 24:00")  # Fri 00:00 + 48 h

    def test_an_sor_not_closed_by_its_due_time_becomes_an_ncr(self):
        item = {"kind": "SOR", "ref": "X-1", "opened_at": dub(11, 9, 30).isoformat(), "due_at": R.due_at("SOR", dub(11, 9, 30)).isoformat(),
                "converted_at": None, "closed_at": None}
        self.assertFalse(R.settle(item, dub(14, 9, 29)))                              # one minute early
        self.assertEqual(item["kind"], "SOR")
        self.assertTrue(R.settle(item, dub(14, 9, 31)))
        self.assertEqual(item["kind"], "NCR")
        self.assertEqual(R.to_dubai(item["converted_at"]), dub(14, 9, 30))
        # the NCR clock starts when the SOR ran out: Sat 09:30 + 48 working hours, Sunday skipped -> Tue 09:30
        self.assertEqual(R.to_dubai(item["due_at"]), dub(17, 9, 30))
        self.assertFalse(R.settle(item, dub(30, 9, 30)))                              # an NCR never converts again

    def test_a_closed_sor_never_converts(self):
        item = {"kind": "SOR", "ref": "X-1", "opened_at": dub(11).isoformat(), "due_at": dub(14).isoformat(),
                "converted_at": None, "closed_at": dub(12).isoformat()}
        self.assertFalse(R.settle(item, dub(30)))
        self.assertEqual(item["kind"], "SOR")

    def test_overdue_by(self):
        item = {"due_at": dub(14).isoformat()}
        self.assertEqual(R.overdue_by(item, dub(13)), _dt.timedelta(0))
        self.assertEqual(R.overdue_by(item, dub(16, 9, 30)), _dt.timedelta(days=2))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="closeouts-test-"))
        self.clock = Clock(at(11))                                                    # Wed 11 Nov 09:30
        self.store = T.Store(self.tmp / "closeouts.json")
        self.tracker = T.Tracker(self.store, self.clock)


class TestTracker(Base):
    def test_add_close_list(self):
        st, item = self.tracker.add("SOR", "hse-0012", "oil leak at the gate")
        self.assertEqual((st, item["ref"], item["kind"]), ("added", "HSE-0012", "SOR"))
        self.assertEqual(R.to_dubai(item["due_at"]), dub(14, 9, 30))
        st2, _ = self.tracker.add("NCR", "NCR-5", "")
        self.assertEqual(st2, "added")
        self.assertEqual([i["ref"] for i in self.tracker.open_items()], ["NCR-5", "HSE-0012"])        # the NCR is due first
        self.assertEqual(self.tracker.close("HSE-0012")[0], "closed")
        self.assertEqual(self.tracker.close("hse-0012")[0], "already_closed")
        self.assertEqual(self.tracker.close("nope-1")[0], "unknown")
        self.assertEqual([i["ref"] for i in self.tracker.open_items()], ["NCR-5"])

    def test_a_duplicate_open_ref_is_refused_a_closed_one_reopens(self):
        self.tracker.add("SOR", "A-1", "first")
        self.assertEqual(self.tracker.add("SOR", "a-1", "again")[0], "exists")
        self.tracker.close("A-1")
        st, item = self.tracker.add("NCR", "A-1", "second occurrence")
        self.assertEqual((st, item["kind"], item["closed_at"]), ("added", "NCR", None))

    def test_bad_references(self):
        for ref in ("", "!!", "-x"):
            self.assertEqual(self.tracker.add("SOR", ref, "x")[0], "bad_ref", ref)
        status, item = self.tracker.add("SOR", "A" * 200, "x")                       # a very long reference is cut, not refused
        self.assertEqual((status, len(item["ref"])), ("added", T.MAX_REF))
        self.assertEqual(self.tracker.add("XYZ", "A-1", "x")[0], "bad_ref")

    def test_the_sor_turns_into_an_ncr_when_items_are_read(self):
        self.tracker.add("SOR", "S-1", "x")
        self.clock.t = at(14, 9, 31)
        (item,) = self.tracker.open_items()
        self.assertEqual(item["kind"], "NCR")
        self.assertEqual(R.to_dubai(item["due_at"]), dub(17, 9, 30))
        self.assertEqual(json.loads((self.tmp / "closeouts.json").read_text(encoding="utf-8"))["items"]["S-1"]["kind"], "NCR")

    def test_a_restart_keeps_the_state(self):
        self.tracker.add("SOR", "S-1", "keep me")
        self.tracker.add("NCR", "N-2", "and me")
        self.tracker.close("N-2")
        t2 = T.Tracker(T.Store(self.tmp / "closeouts.json"), self.clock)             # a new process
        self.assertEqual([(i["ref"], i["text"]) for i in t2.open_items()], [("S-1", "keep me")])
        self.assertEqual(t2.get("N-2")["closed_at"] is not None, True)

    def test_a_read_error_is_not_corruption(self):
        from unittest import mock
        self.tracker.add("SOR", "S-1", "keep me")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("locked by another process")):
            with self.assertRaises(PermissionError):
                self.tracker.open_items()
        self.assertEqual(list(self.tmp.glob("closeouts.json.unreadable-*")), [])                  # not shelved
        self.assertEqual([i["ref"] for i in self.tracker.open_items()], ["S-1"])                  # and nothing was lost

    def test_a_message_received_while_the_bot_was_down_starts_its_clock_then(self):
        _, item = self.tracker.add("SOR", "S-9", "x", at=at(9, 8, 0))
        self.assertEqual(R.to_dubai(item["opened_at"]), dub(9, 8, 0))
        self.assertEqual(R.to_dubai(item["due_at"]), dub(12, 8, 0))
        _, item2 = self.tracker.add("SOR", "S-10", "x", at=at(30))                                # a time in the future is ignored
        self.assertEqual(R.to_dubai(item2["opened_at"]), dub(11, 9, 30))

    def test_an_unreadable_file_is_moved_aside_not_overwritten(self):
        (self.tmp / "closeouts.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(self.tracker.open_items(), [])
        self.assertEqual(len(list(self.tmp.glob("closeouts.json.unreadable-*"))), 1)
        self.tracker.add("SOR", "S-1", "x")
        self.assertEqual(len(self.tracker.open_items()), 1)

    def test_the_text_is_cut_and_cleaned(self):
        _, item = self.tracker.add("SOR", "S-1", "  a   long\ntext  " + "x" * 400)
        self.assertLessEqual(len(item["text"]), T.MAX_TEXT)
        self.assertNotIn("\n", item["text"])

    def test_store_path_must_be_outside_the_repo(self):
        from zevbot.config import REPO
        with self.assertRaises(ValueError):
            T.store_path({"closeouts": {"store_path": str(REPO / "x.json")}}, None)
        self.assertEqual(T.store_path({}, self.tmp).name, "closeouts.json")


class TestCommands(Base):
    def test_parse_english(self):
        for text, want in (("add SOR HSE-0012 oil leak at the gate", {"cmd": "add", "kind": "SOR", "ref": "HSE-0012", "text": "oil leak at the gate"}),
                           ("Add NCR ncr-7 scaffold missing toe boards", {"cmd": "add", "kind": "NCR", "ref": "NCR-7", "text": "scaffold missing toe boards"}),
                           ("add sor s-12", {"cmd": "add", "kind": "SOR", "ref": "S-12", "text": ""}),
                           ("add SOR HSE-12, oil on the floor", {"cmd": "add", "kind": "SOR", "ref": "HSE-12", "text": "oil on the floor"}),
                           ("add SOR HSE-12: oil on the floor", {"cmd": "add", "kind": "SOR", "ref": "HSE-12", "text": "oil on the floor"}),
                           ("close HSE-0012 please", {"cmd": "close", "ref": "HSE-0012"}),
                           ("close HSE-0012", {"cmd": "close", "ref": "HSE-0012"}),
                           ("Close NCR-7.", {"cmd": "close", "ref": "NCR-7"}),
                           ("close sor hse-12", {"cmd": "close", "ref": "HSE-12"}),
                           ("list open", {"cmd": "list"}), ("List open items", {"cmd": "list"}), ("show open closeouts", {"cmd": "list"})):
            self.assertEqual(C.parse(text), want, text)

    def test_parse_arabic(self):
        for text, want in (("أضف SOR HSE-12 تسرب زيت عند البوابة", {"cmd": "add", "kind": "SOR", "ref": "HSE-12", "text": "تسرب زيت عند البوابة"}),
                           ("اضف NCR N-7 سقالة", {"cmd": "add", "kind": "NCR", "ref": "N-7", "text": "سقالة"}),
                           ("أضف ملاحظة HSE-١٢ تسرب", {"cmd": "add", "kind": "SOR", "ref": "HSE-12", "text": "تسرب"}),
                           ("أغلق الملاحظة SOR-12", {"cmd": "close", "ref": "SOR-12"}),
                           ("أغلق SOR-12 من فضلك", {"cmd": "close", "ref": "SOR-12"}),
                           ("أغلق SOR-١٢", {"cmd": "close", "ref": "SOR-12"}), ("أغلق ١٢", {"cmd": "close", "ref": "12"}),
                           ("القائمة المفتوحة", {"cmd": "list"}),
                           ("أضف ملاحظة HSE-3 كابل مكشوف", {"cmd": "add", "kind": "SOR", "ref": "HSE-3", "text": "كابل مكشوف"}),
                           ("أضف عدم مطابقة NCR-4 رافعة", {"cmd": "add", "kind": "NCR", "ref": "NCR-4", "text": "رافعة"}),
                           ("أغلق HSE-12", {"cmd": "close", "ref": "HSE-12"}), ("اغلاق NCR-7", {"cmd": "close", "ref": "NCR-7"}),
                           ("قائمة المفتوحة", {"cmd": "list"}), ("اعرض المفتوحة", {"cmd": "list"}), ("قائمة المفتوح؟", {"cmd": "list"})):
            self.assertEqual(C.parse(text), want, text)

    def test_other_messages_are_not_commands(self):
        for text in ("close the gate pass please", "list", "list open gate passes", "add SOR", "add material 12 bags", "add NCR",
                     "close it", "closed yesterday?", "hello", "open NCRs", "list open SORs", "show open NCRs", "open items",
                     # only the spec's verbs; a number alone is not a reference for an ADD
                     "new NCR 5 from consultant received", "log ncr 2026 summary please", "add SOR 3 workers without helmets",
                     "add SOR 1.5m trench without shoring", "add NCR 3/4 of the rebar is rusted", "add sor 2pm meeting", "add SOR 12",
                     "سجل ملاحظة 5 عمال بدون خوذة", "closeout HSE-1", "close out HSE-1", "", "open the door 12", "قائمة", "أغلق الباب"):
            self.assertIsNone(C.parse(text), text)

    def test_only_owner_admin_and_hse_officer(self):
        for role in ("owner", "admin", "hse_officer"):
            self.assertIn("Added SOR", C.handle(self.tracker, role, f"add SOR R-{role}-1 text", "en"), role)
        for role in ("dc", "site", "hse", "director", "approver", "group_readonly", "viewer", "", None, "OWNER"):
            self.assertIsNone(C.handle(self.tracker, role, "add SOR NOPE-1 text", "en"), role)
        self.assertIsNone(self.tracker.get("NOPE-1"))

    def test_replies_english(self):
        r = C.handle(self.tracker, "owner", "add SOR HSE-12 oil leak", "en")
        self.assertEqual(r, "Added SOR *HSE-12*. Due Sat 14 Nov 09:30 (3 working days). It becomes an NCR if it is not closed by then.")
        self.assertIn("already open", C.handle(self.tracker, "owner", "add SOR HSE-12 again", "en"))
        lst = C.handle(self.tracker, "owner", "list open", "en")
        self.assertTrue(lst.startswith("Open items (1):"), lst)
        self.assertIn("1. SOR *HSE-12* · Sat 14 Nov 09:30 · oil leak", lst)
        self.assertEqual(C.handle(self.tracker, "owner", "close HSE-12", "en"), "Closed *HSE-12*.")
        self.assertEqual(C.handle(self.tracker, "owner", "close HSE-12", "en"), "*HSE-12* is already closed.")
        self.assertEqual(C.handle(self.tracker, "owner", "list open", "en"), "No open items.")
        self.assertIn("I have no item *HSE-99*", C.handle(self.tracker, "owner", "close HSE-99", "en"))
        for text in ("close MIR-0045", "close GP-1014", "closed 2pm", "close 12/11", "close 2PM", "close NOPE-1"):   # a DC / gate pass word: not ours
            self.assertIsNone(C.handle(self.tracker, "owner", text, "en"), text)

    def test_replies_arabic(self):
        r = C.handle(self.tracker, "hse_officer", "أضف SOR HSE-12 تسرب", "ar")
        self.assertEqual(self.tracker.get("HSE-12")["ref"], "HSE-12")
        self.assertEqual(C.handle(self.tracker, "owner", "أغلق HSE-١٢", "ar"), "تم إغلاق *HSE-12*.")      # Arabic digits are the same ref
        self.tracker.close("HSE-12")
        r = C.handle(self.tracker, "hse_officer", "أضف SOR HSE-12 تسرب", "ar")
        self.assertTrue(r.startswith("تمت إضافة SOR *HSE-12*"), r)
        self.assertIn("NCR", r)
        self.assertIn("مفتوح بالفعل", C.handle(self.tracker, "owner", "أضف SOR HSE-12", "ar"))
        self.assertTrue(C.handle(self.tracker, "owner", "قائمة المفتوحة", "ar").startswith("البنود المفتوحة (1):"))
        self.assertEqual(C.handle(self.tracker, "owner", "أغلق HSE-12", "ar"), "تم إغلاق *HSE-12*.")
        self.assertEqual(C.handle(self.tracker, "owner", "قائمة المفتوحة", "ar"), "لا توجد بنود مفتوحة.")

    def test_a_bare_number_close_that_is_not_ours_is_left_alone(self):
        self.assertIsNone(C.handle(self.tracker, "owner", "close 1014", "en"))              # may be a gate pass word
        self.tracker.add("SOR", "HSE-1014", "x")
        self.assertEqual(C.handle(self.tracker, "owner", "close hse-1014", "en"), "Closed *HSE-1014*.")
        self.tracker.add("SOR", "1014", "x")                                                # a numeric ref stored some other way
        self.assertEqual(C.handle(self.tracker, "owner", "close 1014", "en"), "Closed *1014*.")

    def test_list_is_compact_and_flags_overdue(self):
        self.tracker.add("SOR", "S-1", "x")
        self.tracker.add("NCR", "N-1", "y")
        for i in range(2, 20):
            self.tracker.add("SOR", f"S-{i}", "z")
        self.clock.t = at(16, 10, 0)                                                         # Mon: S-1 ran out on Sat, now an NCR
        text = C.handle(self.tracker, "owner", "list open", "en")
        self.assertIn("overdue", text)
        self.assertIn("+8 …", text)                                                          # 20 items, 12 shown
        self.assertLessEqual(len(text.splitlines()), 14)


class FakeState:
    def __init__(self):
        self.rows, self.attempts = {}, []

    def attempts_since(self, since):
        return sum(1 for a in self.attempts if a >= since)

    def hid(self, v):
        return "h" + str(abs(hash(v)))[:10]


class FakeOutbox:
    def __init__(self, clock, allowed=(RCPT,), cap=100):
        self.state, self.clock, self.daily_cap, self.max_chars = FakeState(), clock, cap, 1000
        self.allowed, self.killed, self.queue, self.sent = set(allowed), False, [], []
        self.mode = "ok"                       # "blocked": the bridge is down, the send never reaches the transport

    def kill(self):
        return self.killed

    def enqueue(self, recipient, text, key, origin_ts, klass=None, origin=None):
        if recipient not in self.allowed:
            return {"key": key, "status": "refused", "reason": "recipient_not_allowed"}
        if key in self.state.rows:
            return {"key": key, "status": "refused", "reason": "duplicate_key"}
        self.state.rows[key] = "queued"
        self.queue.append((recipient, text, key))
        if getattr(self, "flush_after_enqueue", False):      # another thread's flush lands between our enqueue and our flush
            self.flush()
        return {"key": key, "status": "queued", "reason": ""}

    def item_state(self, key):
        return ({"status": self.state.rows.get(key)} if key in self.state.rows else None), False

    def flush(self):
        out = []
        for r, t, k in self.queue:
            if self.mode == "blocked":
                out.append({"key": k, "status": "blocked"})
                continue
            self.sent.append((r, t, k))
            self.state.attempts.append(self.clock())
            self.state.rows[k] = "dry_run"
            out.append({"key": k, "status": "dry_run"})
        self.queue = []
        return out


class TestReminders(Base):
    def job(self, outbox=None, **co):
        cfg = {"closeouts": {"reminders_enabled": True, "reminder_jids": [RCPT], **co}}
        self.outbox = outbox or FakeOutbox(self.clock)
        return RM.ReminderJob(cfg, self.outbox, self.tracker, self.clock, lambda m: self.logs.append(m))

    def setUp(self):
        super().setUp()
        self.logs = []
        self.tracker.add("SOR", "HSE-1", "oil leak")
        self.tracker.add("NCR", "HSE-2", "scaffold")

    def test_off_by_default_and_with_no_recipients_nothing_is_sent(self):
        ob = FakeOutbox(self.clock)
        self.clock.t = at(14, 9, 5)
        for cfg in ({}, {"closeouts": {}}, {"closeouts": {"reminder_jids": [RCPT]}},               # flag off
                    {"closeouts": {"reminders_enabled": True}},                                     # no recipients
                    {"closeouts": {"reminders_enabled": True, "reminder_jids": []}},
                    {"closeouts": {"reminders_enabled": "true", "reminder_jids": [RCPT]}},          # only the boolean true
                    {"closeouts": {"reminders_enabled": True, "reminder_jids": ["not-a-jid", 5, None]}}):
            job = RM.ReminderJob(cfg, ob, self.tracker, self.clock)
            self.assertFalse(job.enabled, cfg)
            self.assertEqual(job.tick(), [], cfg)
        self.assertEqual(ob.sent, [])
        self.assertFalse(T.settings({})["reminders_enabled"])
        self.assertEqual(T.settings({})["reminder_jids"], [])

    def test_one_compact_message_per_run_to_the_configured_recipient_only(self):
        job = self.job()
        self.clock.t = at(14, 9, 5)
        out = job.tick()
        self.assertEqual(len(out), 1)
        self.assertEqual(len(self.outbox.sent), 1)
        rcpt, text, key = self.outbox.sent[0]
        self.assertEqual(rcpt, RCPT)
        self.assertTrue(text.startswith("Reminder: open closeout items\nOpen items (2):"), text)
        self.assertIn("HSE-1", text)
        self.assertIn("HSE-2", text)
        self.assertTrue(key.startswith("notice:closeout:2026-11-14:"))
        self.assertEqual(job.tick(), [])                                                           # the same day: nothing more
        self.assertEqual(len(self.outbox.sent), 1)

    def test_many_items_are_still_one_message(self):
        for i in range(30):
            self.tracker.add("SOR", f"M-{i}", "text " * 20)
        job = self.job(max_items=10)
        self.clock.t = at(14, 9, 5)
        job.tick()
        self.assertEqual(len(self.outbox.sent), 1)
        self.assertLessEqual(len(self.outbox.sent[0][1]), 1000)
        self.assertIn("+22 …", self.outbox.sent[0][1])

    def test_not_before_nine(self):
        job = self.job()
        self.clock.t = at(14, 8, 59)
        self.assertEqual(job.tick(), [])
        self.clock.t = at(14, 9, 0)
        self.assertEqual(len(job.tick()), 1)

    def test_every_three_days(self):
        job = self.job()
        self.clock.t = at(14, 9, 5)
        job.tick()
        for day, expect in ((15, 1), (16, 1), (17, 2), (18, 2), (19, 2), (20, 3)):
            self.clock.t = at(day, 9, 5)
            job.tick()
            self.assertEqual(len(self.outbox.sent), expect, f"day {day}")

    def test_a_closed_item_is_skipped_and_nothing_open_sends_nothing(self):
        job = self.job()
        self.tracker.close("HSE-1")
        self.clock.t = at(14, 9, 5)
        job.tick()
        text = self.outbox.sent[0][1]
        self.assertNotIn("HSE-1 ", text.replace("HSE-1*", "HSE-1 "))
        self.assertIn("HSE-2", text)
        self.tracker.close("HSE-2")
        self.clock.t = at(17, 9, 5)
        self.assertEqual(job.tick(), [])
        self.assertEqual(len(self.outbox.sent), 1)

    def test_an_item_opened_today_waits_for_the_next_run(self):
        self.clock.t = at(14, 8, 0)
        self.tracker.add("SOR", "NEW-1", "added this morning")
        job = self.job()
        self.clock.t = at(14, 9, 5)
        job.tick()
        self.assertNotIn("NEW-1", self.outbox.sent[0][1])

    def test_a_restart_does_not_repeat_the_run(self):
        job = self.job()
        self.clock.t = at(14, 9, 5)
        job.tick()
        job2 = self.job(self.outbox)                                                              # a new process, same state file
        self.clock.t = at(14, 9, 40)
        job2.tick()
        self.assertEqual(len(self.outbox.sent), 1)
        t2 = T.Tracker(T.Store(self.tmp / "closeouts.json"), self.clock)
        job3 = RM.ReminderJob({"closeouts": {"reminders_enabled": True, "reminder_jids": [RCPT]}}, self.outbox, t2, self.clock)
        self.clock.t = at(15, 9, 40)
        job3.tick()
        self.assertEqual(len(self.outbox.sent), 1)                                                # day 1 of 3: still waiting

    def test_a_refused_recipient_is_retried_later_and_not_counted_as_a_run(self):
        ob = FakeOutbox(self.clock, allowed=())
        job = self.job(ob)
        self.clock.t = at(14, 9, 5)
        job.tick()
        self.assertEqual(ob.sent, [])
        self.assertEqual(job.tick(), [])                                                           # next_try: not again for an hour
        ob.allowed.add(RCPT)
        self.clock.t = at(14, 10, 10)
        job.tick()
        self.assertEqual(len(ob.sent), 1)

    def test_a_blocked_send_is_not_a_run_and_is_retried_under_a_new_key(self):
        job = self.job()
        self.outbox.mode = "blocked"                                                              # the bridge is down at 09:00
        self.clock.t = at(14, 9, 5)
        job.tick()
        self.assertEqual(self.outbox.sent, [])
        self.assertEqual(self.tracker.store.load()["reminder"].get("last_run"), None)             # not recorded as done
        self.outbox.mode = "ok"
        self.clock.t = at(14, 10, 10)
        job.tick()
        self.assertEqual(len(self.outbox.sent), 1)
        self.assertTrue(self.outbox.sent[0][2].endswith(":1"), self.outbox.sent[0][2])            # a new key: the blocked row is no duplicate
        self.assertEqual(self.tracker.store.load()["reminder"]["last_run"], "2026-11-14")

    def test_a_duplicate_key_means_the_run_was_queued_before_a_crash(self):
        job = self.job()
        self.clock.t = at(14, 9, 5)
        self.outbox.state.rows[f"notice:closeout:2026-11-14:{self.outbox.state.hid(RCPT)[:12]}"] = "queued"   # queued, then the process died
        job.tick()
        self.assertEqual(self.outbox.sent, [])
        self.assertEqual(self.tracker.store.load()["reminder"]["last_run"], "2026-11-14")        # done: not an hourly loop
        self.clock.t = at(14, 11, 0)
        self.assertEqual(job.tick(), [])

    def test_a_run_missed_because_the_pc_was_off_is_skipped(self):
        job = self.job()
        self.clock.t = at(14, 23, 0)                                                               # switched on at 23:00
        self.assertEqual(job.tick(), [])
        self.assertEqual(self.outbox.sent, [])
        self.assertEqual(self.tracker.store.load()["reminder"]["outcome"], "missed")
        self.clock.t = at(16, 9, 5)
        self.assertEqual(job.tick(), [])                                                           # still inside the 3 days
        self.clock.t = at(17, 9, 5)
        self.assertEqual(len(job.tick()), 1)
        job2 = self.job(max_late_hours=24)
        self.assertEqual(job2.s["max_late_hours"], 24.0)

    def test_the_text_is_cut_at_a_line_boundary(self):
        for i in range(30):
            self.tracker.add("SOR", f"LONG-{i}", "x" * 150)
        job = self.job(max_items=40)
        self.clock.t = at(14, 9, 5)
        job.tick()
        text = self.outbox.sent[0][1]
        self.assertLessEqual(len(text), 1000)
        self.assertEqual(text.count("*") % 2, 0, text[-80:])                                      # no half item with an open *
        self.assertTrue(text.splitlines()[-1].startswith(tuple(f"{n}." for n in range(1, 41))), text.splitlines()[-1])

    def test_the_tick_never_overwrites_an_add_or_close_on_another_thread(self):
        import threading
        job = self.job()
        self.clock.t = at(14, 9, 5)
        stop = threading.Event()
        errors = []

        def adder():
            for i in range(60):
                try:
                    self.tracker.add("SOR", f"T-{i}", "x")
                except Exception as e:             # pragma: no cover
                    errors.append(e)
            stop.set()

        t = threading.Thread(target=adder)
        t.start()
        while not stop.is_set():
            job._record(probe=time.time())                                                        # the reminder's own state write
            self.tracker.open_items()
        t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len([i for i in self.tracker.open_items() if i["ref"].startswith("T-")]), 60)

    def test_another_threads_flush_does_not_make_the_run_go_out_twice(self):
        job = self.job()
        self.outbox.flush_after_enqueue = True
        self.clock.t = at(14, 9, 5)
        job.tick()
        self.assertEqual(len(self.outbox.sent), 1)
        self.assertEqual(self.tracker.store.load()["reminder"]["last_run"], "2026-11-14")        # recorded as done, from the outbox row
        self.clock.t = at(14, 10, 30)
        job.tick()
        self.assertEqual(len(self.outbox.sent), 1)

    def test_a_day_with_nothing_to_list_is_not_stamped_missed(self):
        job = self.job()
        self.tracker.close("HSE-1")
        self.tracker.close("HSE-2")
        self.clock.t = at(14, 21, 0)
        self.assertEqual(job.tick(), [])
        self.assertIsNone(self.tracker.store.load()["reminder"].get("outcome"))
        self.assertIsNone(self.tracker.store.load()["reminder"].get("last_run"))
        self.tracker.add("SOR", "NEW-9", "x", at=at(13))
        self.clock.t = at(15, 9, 5)
        self.assertEqual(len(job.tick()), 1)                                                      # the first reminder is the next morning

    def test_kill_switch_and_daily_cap(self):
        job = self.job()
        self.outbox.killed = True
        self.clock.t = at(14, 9, 5)
        self.assertEqual(job.tick(), [])
        self.outbox.killed = False
        self.outbox.daily_cap = 6
        self.assertEqual(job.tick(), [])
        n = len(self.logs)
        for _ in range(5):                                                                        # waiting for the cap does not spam the log
            self.clock.t += 5
            job.tick()
        self.assertEqual(len(self.logs), n)
        self.outbox.daily_cap = 100
        self.clock.t += 900
        self.assertEqual(len(job.tick()), 1)

    def test_several_recipients_get_one_message_each(self):
        ob = FakeOutbox(self.clock, allowed=(RCPT, RCPT2))
        job = self.job(ob, reminder_jids=[RCPT, RCPT2])
        self.clock.t = at(14, 9, 5)
        job.tick()
        self.assertEqual(sorted(s[0] for s in ob.sent), sorted([RCPT, RCPT2]))
        self.assertEqual(len({s[2] for s in ob.sent}), 2)

    def test_arabic_reminder_and_logs_carry_no_numbers(self):
        job = self.job(language="ar")
        self.clock.t = at(14, 9, 5)
        job.tick()
        self.assertTrue(self.outbox.sent[0][1].startswith("تذكير: بنود الإغلاق المفتوحة"))
        for line in self.logs:
            self.assertNotIn(RCPT.split("@")[0], line)

    def test_an_overdue_sor_is_listed_as_the_ncr_it_became(self):
        job = self.job()
        self.clock.t = at(16, 9, 5)                                                                # S-1 ran out on Sat 14 09:30
        job.tick()
        self.assertIn("NCR *HSE-1*", self.outbox.sent[0][1])
        self.assertIn("overdue", self.outbox.sent[0][1])


class TestPilot(MediaCase):
    def setUp(self):
        super().setUp()
        self.clock.t = at(11, 9, 30)
        from tests.zevbot.test_digest import StubModel
        self.model = StubModel()

    def say(self, p, mid, text, chat=OWNER):
        n = len(self.dry_texts())
        self.clock.t += 5
        p.intake(event(chat=chat, mid=mid, content=text, ts=self.clock.t - 1))
        p.run_ready()
        return self.dry_texts()[n:]

    def test_owner_commands_are_answered_without_the_model(self):
        p, _ = self.pilot(self.mcfg(), self.model)
        self.assertFalse(p.closeout_job.enabled)                                                   # off by default
        out = self.say(p, "A1", "add SOR HSE-12 oil leak at the gate")
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("Added SOR *HSE-12*."), out[0])
        self.assertTrue(self.say(p, "A2", "list open")[0].startswith("Open items (1):"))
        self.assertEqual(self.say(p, "A3", "close HSE-12"), ["Closed *HSE-12*."])
        self.assertEqual(self.say(p, "A4", "أضف NCR N-4 سقالة")[0][:14], "تمت إضافة NCR ")
        self.assertEqual(self.model.calls, [])

    def test_a_site_sender_is_not_a_closeout_user(self):
        p, _ = self.pilot(self.mcfg(), self.model)
        self.say(p, "B1", "add SOR HSE-99 sneaky", chat=SECOND)
        self.assertIsNone(p.closeouts.get("HSE-99"))
        self.assertEqual([t for t in self.dry_texts() if t.startswith("Added")], [])

    def test_a_store_error_gets_a_fixed_line_not_the_model(self):
        from unittest import mock
        p, _ = self.pilot(self.mcfg(), self.model)
        with mock.patch.object(T.Store, "load", side_effect=PermissionError("locked")):
            out = self.say(p, "S1", "add SOR HSE-5 oil leak")
        self.assertEqual(out, ["I could not save that just now. Please send it again."])
        self.assertEqual(self.model.calls, [])
        out = self.say(p, "S2", "add SOR HSE-5 oil leak")                                          # the retry works
        self.assertTrue(out[0].startswith("Added SOR *HSE-5*."), out)

    def test_hse_officer_may(self):
        cfg = self.mcfg(roles={OWNER: "owner", SECOND: "hse_officer"})
        p, _ = self.pilot(cfg, self.model)
        out = self.say(p, "C1", "add NCR N-1 missing guard rail", chat=SECOND)
        self.assertTrue(out[0].startswith("Added NCR *N-1*."), out)

    def test_a_restart_keeps_the_items(self):
        cfg = self.mcfg()
        p, _ = self.pilot(cfg, self.model)
        self.say(p, "D1", "add SOR HSE-7 first")
        p2, _ = self.pilot(cfg, self.model)
        self.assertTrue(self.say(p2, "D2", "list open")[0].startswith("Open items (1):"))

    def test_reminders_stay_silent_when_not_configured(self):
        p, _ = self.pilot(self.mcfg(), self.model)
        self.say(p, "E1", "add SOR HSE-7 first")
        n = len(self.dry_texts())
        for day in (14, 17, 20):
            self.clock.t = at(day, 9, 30)
            p.tick()
        self.assertEqual(self.dry_texts()[n:], [])

    def test_reminders_through_the_real_outbox_when_enabled(self):
        cfg = self.mcfg(closeouts={"reminders_enabled": True, "reminder_jids": [OWNER]}, daily_cap=50)
        p, _ = self.pilot(cfg, self.model)
        self.assertTrue(p.closeout_job.enabled)
        self.say(p, "F1", "add SOR HSE-7 first")
        n = len(self.dry_texts())
        self.clock.t = at(14, 9, 30)
        p.tick()
        out = self.dry_texts()[n:]
        self.assertEqual(len(out), 1)
        self.assertIn("Reminder: open closeout items", out[0])
        self.clock.t = at(14, 12, 0)
        p.tick()
        self.assertEqual(len(self.dry_texts()[n:]), 1)


class TestRouter(unittest.TestCase):
    def setUp(self):
        self.r = RT.Router({}, classify=None, learned={"version": 0})

    def test_commands_are_a_rule_of_their_own(self):
        for t in ("add SOR HSE-12 oil leak", "close HSE-12", "list open", "أضف SOR HSE-12 تسرب", "أغلق NCR-7", "قائمة المفتوحة"):
            r = self.r.route(t, "", "owner")
            self.assertEqual((r.intent, r.rule), (RT.CHAT, "closeout_command"), t)

    def test_roles_that_cannot_use_the_desk_keep_their_old_routes(self):
        for t in ("close MIR-0045", "close NCR-045", "add NCR NCR-012 received from consultant", "add SOR HSE-12 oil leak", "list open",
                  "close HSE-12"):
            for role in ("dc", "site", "hse", "director", "viewer", "approver", None):
                self.assertNotEqual(self.r.rule(t, "", role).rule if self.r.rule(t, "", role) else "", "closeout_command", (t, role))
        self.assertEqual(self.r.rule("close MIR-0045", "", "dc").rule, "dc_pattern")                # a DC user's question stays a DC question

    def test_the_router_claims_only_what_the_desk_answers(self):
        tracker = T.Tracker(T.Store(Path(tempfile.mkdtemp()) / "c.json"), Clock(at(11)))
        for t in ("close MIR-0045", "close RFI-0102.", "close MAT-LAN-0009", "أغلق MIR-0045", "close GP-1014", "close TEST-44", "close 2pm",
                  "close DWG-A-101", "close 1014", "close HSE-12", "close NCR-0012", "add SOR HSE-12 x", "add NCR N-7 y", "list open",
                  "أغلق SOR-12", "قائمة المفتوحة"):
            r = self.r.rule(t, "", "owner")
            claimed = bool(r and r.rule == "closeout_command")
            answered = C.handle(tracker, "owner", t, "en") is not None
            if claimed:
                self.assertTrue(answered, f"the router claims {t!r} but the desk declines it")
        self.assertEqual(self.r.rule("close MIR-0045", "", "owner").rule, "dc_pattern")             # still a DC question for the owner
        for t in ("close GP-1014", "close TEST-44", "close 2pm"):                                   # not claimed: the old route (the classifier)
            r = self.r.rule(t, "", "owner")
            self.assertNotEqual(r.rule if r else "", "closeout_command", t)

    def test_a_bare_number_close_and_other_words_keep_their_route(self):
        self.assertNotEqual(self.r.route("close 1014", "", "owner").rule, "closeout_command")
        for t in ("add material 12 bags", "close the gate pass", "list open gate passes"):
            self.assertNotEqual(self.r.route(t, "", "owner").rule, "closeout_command", t)


if __name__ == "__main__":
    unittest.main()
