"""The morning submittal digest (zevbot/dc/digest.py, SubmittalTracker.snapshot / log_quirks, the pilot's scheduler)
on SYNTHETIC fixtures. Days used: Fri 13 Nov 2026 (day 1), Mon 16 Nov (day 2), Tue 17 Nov (day 3), Dubai time."""
from __future__ import annotations

import datetime as _dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from zevbot.dc import digest as DG
from zevbot.dc.cutoff import DUBAI
from zevbot.dc.service import DCService
from zevbot.dc.submittals import SubmittalTracker, log_quirks
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_media_support import MediaCase
from tests.fixtures.dc_synthetic import make_gmail_index, make_workbook

Dt = _dt.date
OWNER_JID = "000000000001@s.whatsapp.net"


def at(y, m, d, hh=7, mm=30) -> float:
    return _dt.datetime(y, m, d, hh, mm, tzinfo=DUBAI).timestamp()


def sync_for(y, m, d) -> str:
    return _dt.datetime(y, m, d, 4, 0, tzinfo=_dt.timezone.utc).isoformat()


def R(num, rev, title, sent, ret, status, disc="ZLA", typ="MAT"):
    ref = f"ZZ-TEST-{typ}-{disc}-AA-BB-{num}" if title is not None else ""
    return (ref, rev, title or "", sent, ret, status)


DAY1_ROWS = [
    R("0701", "0", "Pending twelve days", Dt(2026, 11, 1), "", "UR", typ="SD"),
    R("0702", "0", "Pending long", Dt(2026, 10, 20), "", "UR"),
    R("0703", "0", "Pending eleven days", Dt(2026, 11, 2), "", "UR"),
    R("0704", "0", "Withdrawn item", Dt(2026, 10, 1), Dt(2026, 10, 10), "W"),
    R("0705", "0", "Almost overdue", Dt(2026, 10, 31), "", "UR"),
    R("0706", "0", "Already approved", Dt(2026, 10, 1), Dt(2026, 10, 9), "A"),
]
DAY2_ROWS = [
    R("0701", "0", "Pending twelve days", Dt(2026, 11, 1), Dt(2026, 11, 14), "B", typ="SD"),     # came back
    R("0702", "0", "Pending long", Dt(2026, 10, 20), "", "UR"),
    R("0703", "0", "Pending eleven days", Dt(2026, 11, 2), "", "UR"),
    ("", "1", "", Dt(2026, 11, 14), "", "UR"),                                                  # new revision
    R("0704", "0", "Withdrawn item", Dt(2026, 11, 14), "", "UR"),                                # reissued
    R("0705", "0", "Almost overdue", Dt(2026, 10, 31), "", "UR"),                                # crosses 14 days
    R("0706", "0", "Already approved", Dt(2026, 10, 1), Dt(2026, 10, 9), "A"),
    R("0707", "0", "Brand new submittal", Dt(2026, 11, 14), "", "UR", typ="SD"),                 # new reference
]
DAY2_MAILS = [("m-702", "2026-11-13T09:00:00+04:00", "RE: 0702", ["MAT-ZLA-0702"], "00", None, "return", "x")]


class FakeState:
    def __init__(self):
        self.rows, self.attempts = {}, []

    def outbox_get(self, key):
        r = self.rows.get(key)
        return dict(r) if r else None

    def attempts_since(self, since):
        return sum(1 for a in self.attempts if a >= since)

    def hid(self, v):
        return "h" + str(abs(hash(v)))[:10]


class FakeOutbox:
    """Imitates the outbox surface the digest uses. mode: 'ok' reaches the transport (dry_run), 'blocked' is stopped
    before it (bridge down), 'deferred' waits for pump()."""

    def __init__(self, clock, mode="ok", cap=100):
        self.state, self.clock, self.mode, self.daily_cap, self.max_chars = FakeState(), clock, mode, cap, 1000
        self.killed, self.allowed, self.queue, self.transport_sends = False, {OWNER_JID}, [], []
        self.deferred = []                 # like the real Outbox: held items live in memory only

    def kill(self):
        return self.killed

    def item_state(self, key):
        held = any(it.get("key") == key for it in self.deferred) or any(q[2] == key for q in self.queue)
        return self.state.outbox_get(key), held

    def enqueue(self, recipient, text, key, origin_ts, klass=None, origin=None):
        if self.killed:
            return {"key": key, "status": "refused", "reason": "kill_switch"}
        if recipient not in self.allowed:
            return {"key": key, "status": "refused", "reason": "recipient_not_allowed"}
        if key in self.state.rows:
            return {"key": key, "status": "refused", "reason": "duplicate_key"}
        self.state.rows[key] = {"key": key, "status": "queued", "reason": "", "attempted_at": None}
        self.queue.append((recipient, text, key))
        return {"key": key, "status": "queued", "reason": ""}

    def flush(self):
        out = []
        for recipient, text, key in self.queue:
            if self.mode == "ok":
                self.state.rows[key].update(status="dry_run", attempted_at=self.clock())
                self.state.attempts.append(self.clock())
                self.transport_sends.append((recipient, text, key))
            elif self.mode == "fail":
                self.state.rows[key].update(status="failed", reason="connection_refused", attempted_at=self.clock())
                self.state.attempts.append(self.clock())
            elif self.mode == "blocked":
                self.state.rows[key].update(status="blocked", reason="bridge_not_connected")
            else:
                self.state.rows[key].update(status="deferred", reason="rate_limited")
                self.deferred.append({"key": key})
            out.append({"key": key, "status": self.state.rows[key]["status"]})
        self.queue = []
        return out


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-digest-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "copies").mkdir()
        self.now = at(2026, 11, 13, 12, 0)
        self.wb = make_workbook(self.tmp / "m.xlsx", DAY1_ROWS)
        self.gi = self.mail([], (2026, 11, 13))
        self.svc = DCService({"paths": {"master_logs": str(self.wb), "gmail_index": str(self.gi),
                                        "dc_discrepancies": str(self.tmp / "d.sqlite")}, "dc": {}},
                             clock=lambda: self.now, tmp_dir=str(self.tmp / "copies"), state_dir=self.tmp / "s")
        self.tr = SubmittalTracker(self.svc)

    def mail(self, mails, day):
        p = self.tmp / "g.sqlite"
        if p.exists():
            p.unlink()
        return make_gmail_index(p, sync_for(*day), mails)

    def job(self, outbox=None, **dg):
        cfg = {"owner_jid": OWNER_JID, "digest": {"enabled": True, "time": "07:30", **dg}}
        self.outbox = outbox or FakeOutbox(lambda: self.now)
        return DG.DigestJob(cfg, self.outbox, self.tr, self.tmp / "state", lambda: self.now, lambda m: None)

    def go_to(self, y, m, d, hh=8, mm=0):
        self.now = at(y, m, d, hh, mm)

    def day2(self):
        make_workbook(self.wb, DAY2_ROWS)
        self.mail(DAY2_MAILS, (2026, 11, 16))
        self.go_to(2026, 11, 16, 8)


class TestSnapshotAndDiff(Case):
    def test_snapshot_matches_pending(self):
        snap = self.tr.snapshot("admin", 14)
        pend = {i["key"] for i in self.tr.pending("admin", 0, limit=None)["items"]}
        self.assertEqual({k for k, v in snap["items"].items() if v["st"] == "pending"}, pend)
        self.assertEqual(snap["items"]["MAT-ZLA-0704"]["st"], "withdrawn")
        self.assertEqual(snap["items"]["MAT-ZLA-0706"]["st"], "returned")
        self.assertEqual(snap["items"]["MAT-ZLA-0706"]["code"], "A")
        self.assertEqual(snap["overdue"], ["MAT-ZLA-0702"])
        self.assertEqual(self.tr.snapshot("viewer")["status"], "refused")

    def test_diff_between_two_days(self):
        d1 = self.tr.snapshot("admin", 14)
        self.day2()
        d2 = self.tr.snapshot("admin", 14)
        d = DG.diff(d1, d2)
        keys = lambda name: [r["key"] for r in d[name]]  # noqa: E731
        self.assertEqual((keys("returned"), keys("new"), keys("reissued"), keys("overdue")),
                         (["SD-ZLA-0701"], ["MAT-ZLA-0703", "SD-ZLA-0707"], ["MAT-ZLA-0704"], ["MAT-ZLA-0705"]))
        self.assertEqual({r["key"]: r["why"] for r in d["new"]}, {"MAT-ZLA-0703": "new_rev", "SD-ZLA-0707": "new_key"})
        self.assertEqual(d["returned"][0]["code"], "B")
        self.assertEqual(d["notes"], ["return_not_logged|MAT-ZLA-0702|0|m-702"])
        self.assertEqual(d["changed"], [])
        self.assertFalse(d["first"])
        self.assertTrue(DG.changed_at_all(d))

    def test_same_snapshot_is_no_change_and_first_has_no_diff(self):
        s = self.tr.snapshot("admin", 14)
        self.assertFalse(DG.changed_at_all(DG.diff(s, s)))
        self.assertTrue(DG.diff(None, s)["first"])

    def test_withdrawn_reissued_as_a_new_revision_is_a_reissue(self):
        s1 = self.tr.snapshot("admin", 14)
        s2 = json.loads(json.dumps(s1))
        s2["items"]["MAT-ZLA-0704"].update(rev=1, st="pending", code="")
        d = DG.diff(s1, s2)
        self.assertEqual([(r["key"], r["rev"]) for r in d["reissued"]], [("MAT-ZLA-0704", 1)])
        self.assertEqual(d["new"], [])

    def test_status_change_and_back_to_pending(self):
        s1 = self.tr.snapshot("admin", 14)
        s2 = json.loads(json.dumps(s1))
        s2["items"]["MAT-ZLA-0706"].update(code="D")                      # returned A -> D
        s2["items"]["MAT-ZLA-0703"].update(st="unknown")                  # pending -> unclear
        d = DG.diff(s1, s2)
        self.assertEqual([r["key"] for r in d["changed"]], ["MAT-ZLA-0703", "MAT-ZLA-0706"])

    def test_quirks(self):
        rows = [R("0801", "0", "Irrigation pump skid", Dt(2026, 10, 1), "", "UR"),
                R("0801", "1", "Sports court lighting poles", Dt(2026, 10, 5), "", "UR"),
                R("0802", "0", "Planter drainage layout", Dt(2026, 10, 1), "", "UR"),
                R("0802", "1", "Planter drainage layout for the east terrace works", Dt(2026, 10, 5), "", "UR"),
                R("0803", "0", "Same revision twice", Dt(2026, 10, 1), "", "W"),
                R("0803", "0", "Same revision twice", Dt(2026, 10, 8), "", "UR")]
        make_workbook(self.wb, rows)
        self.now += 1
        q = {(x["kind"], x["key"]) for x in log_quirks(self.svc.master.rows())}
        self.assertEqual(q, {("two_items", "MAT-ZLA-0801"), ("duplicate_rev", "MAT-ZLA-0803")})   # 0802: one item


class TestCompose(Case):
    def diff_day2(self):
        d1 = self.tr.snapshot("admin", 14)
        self.day2()
        d2 = self.tr.snapshot("admin", 14)
        d2["mail_at"] = "16 Nov 08:00"
        return DG.diff(d1, d2), d2

    def test_sections_and_standing_line(self):
        d, cur = self.diff_day2()
        text = DG.compose(d, cur, "en", 14)
        lines = text.splitlines()
        self.assertEqual(lines[0], "📋 *Submittals · 16 Nov*")
        self.assertIn("*Back from KESTREL (1):* SD-ZLA-0701 Rev 00 approved as noted", text)
        self.assertIn("*New (2):* MAT-ZLA-0703 Rev 01; SD-ZLA-0707", text)
        self.assertIn("*Reissued after withdrawal (1):* MAT-ZLA-0704 Rev 00", text)
        self.assertIn("*Newly over 14 days (1):* MAT-ZLA-0705 Rev 00 16 d", text)
        self.assertIn("*Email ahead of MASTER LOGS (1):* MAT-ZLA-0702 Rev 00: returned, not logged", text)
        self.assertIn("Still with KESTREL:", text)
        self.assertIn("Send LIST for the full detail.", text)
        self.assertIn("Mail checked up to 16 Nov 08:00", lines[-1])
        self.assertLessEqual(len(text), 900)

    def test_empty_sections_are_left_out(self):
        s = self.tr.snapshot("admin", 14)
        s["mail_at"] = ""
        d = DG.diff(s, s)
        d["quirks"] = ["two_items|MAT-ZLA-0801|"]
        text = DG.compose(d, s, "en", 14)
        self.assertNotIn("Back from", text)
        self.assertIn("*Log quirks (1), not guessed:* MAT-ZLA-0801 holds two different items", text)

    def test_first_digest_is_the_standing_line_only(self):
        s = self.tr.snapshot("admin", 14)
        text = DG.compose(DG.diff(None, s), s, "en", 14)
        self.assertIn("First digest: from tomorrow it lists only what changed.", text)
        self.assertIn("Still with KESTREL: 4 (1 over 14 days)", text)
        self.assertNotIn("Send LIST", text)

    def test_long_digest_is_capped_and_full_lists_more(self):
        d, cur = self.diff_day2()
        d["new"] = [dict(d["new"][0], key=f"MAT-ZLA-{900 + i}", why="new_key") for i in range(40)]
        short = DG.compose(d, cur, "en", 14)
        self.assertLessEqual(len(short), 900)
        self.assertIn("+37 more", short)
        full = DG.compose(d, cur, "en", 14, limit=980, full=True)
        self.assertLessEqual(len(full), 980)
        self.assertGreater(full.count("MAT-ZLA-9"), short.count("MAT-ZLA-9"))
        self.assertNotIn("Send LIST", full)

    def test_arabic(self):
        d, cur = self.diff_day2()
        text = DG.compose(d, cur, "ar", 14)
        self.assertIn("*رجعت من KESTREL (1):* SD-ZLA-0701 Rev 00 معتمد مع ملاحظات", text)
        self.assertIn("*جديد (2):*", text)
        self.assertIn("ما زال عند KESTREL:", text)
        self.assertIn("اكتب LIST", text)
        self.assertLessEqual(len(text), 900)


class TestJob(Case):
    def test_disabled_by_default_and_needs_a_recipient(self):
        self.go_to(2026, 11, 13, 9)
        for cfg in ({"owner_jid": OWNER_JID}, {"owner_jid": OWNER_JID, "digest": {"enabled": "yes"}},
                    {"owner_jid": "", "digest": {"enabled": True}}):
            ob = FakeOutbox(lambda: self.now)
            j = DG.DigestJob(cfg, ob, self.tr, self.tmp / "st", lambda: self.now)
            self.assertEqual(j.tick(), [])
            self.assertEqual(ob.transport_sends, [])

    def test_not_before_the_time_and_one_message_per_day(self):
        j = self.job()
        self.go_to(2026, 11, 13, 7, 29)
        self.assertEqual(j.tick(), [])
        self.go_to(2026, 11, 13, 7, 31)
        self.assertEqual(len(j.tick()), 1)
        self.assertEqual(len(self.outbox.transport_sends), 1)
        self.assertIn("First digest", self.outbox.transport_sends[0][1])
        self.assertEqual(self.outbox.transport_sends[0][0], OWNER_JID)
        for hh in (8, 12, 23):
            self.go_to(2026, 11, 13, hh)
            self.assertEqual(j.tick(), [])
        self.assertEqual(len(self.outbox.transport_sends), 1)
        self.assertEqual(self.outbox.transport_sends[0][2], "notice:digest:2026-11-13")

    def test_no_change_means_no_message(self):
        j = self.job()
        self.go_to(2026, 11, 13, 8)
        j.tick()
        self.go_to(2026, 11, 14, 8)                                       # nothing crossed 14 days overnight
        self.assertEqual(j.tick(), [])
        self.assertEqual(len(self.outbox.transport_sends), 1)             # still only the first digest
        st = j.store.load()
        self.assertEqual((st["done"], st["outcome"]), ("2026-11-14", "no_change"))
        self.go_to(2026, 11, 14, 15)
        self.assertEqual(j.tick(), [])                                    # the day is closed: nothing recomputed

    def test_ageing_past_the_threshold_is_a_change(self):
        j = self.job()
        self.go_to(2026, 11, 13, 8)
        j.tick()
        self.go_to(2026, 11, 16, 8)                                       # 0701 is now 15 days, 0705 16 days
        self.assertEqual(len(j.tick()), 1)
        self.assertIn("*Newly over 14 days (2):* MAT-ZLA-0705 Rev 00 16 d; SD-ZLA-0701 Rev 00 15 d",
                      self.outbox.transport_sends[-1][1])

    def test_changes_make_exactly_one_message(self):
        j = self.job()
        self.go_to(2026, 11, 13, 8)
        j.tick()
        self.day2()
        self.assertEqual(len(j.tick()), 1)
        text = self.outbox.transport_sends[-1][1]
        self.assertIn("*Back from KESTREL (1):*", text)
        self.assertEqual(len(self.outbox.transport_sends), 2)
        self.assertEqual(j.tick(), [])
        self.assertEqual(len(self.outbox.transport_sends), 2)

    def test_pc_off_sends_late_once(self):
        j = self.job()
        self.go_to(2026, 11, 13, 11, 40)                                   # the PC was off at 07:30
        self.assertEqual(len(j.tick()), 1)
        self.go_to(2026, 11, 13, 11, 45)
        self.assertEqual(j.tick(), [])
        self.assertEqual(len(self.outbox.transport_sends), 1)

    def test_too_late_is_missed_and_the_next_digest_covers_both_days(self):
        j = self.job(max_late_hours=6)
        self.go_to(2026, 11, 13, 8)
        j.tick()
        self.day2()
        self.go_to(2026, 11, 16, 20, 0)                                    # PC on at 20:00: 12.5 h late
        self.assertEqual(j.tick(), [])
        self.assertEqual(j.store.load()["outcome"], "missed")
        self.assertEqual(len(self.outbox.transport_sends), 1)
        self.go_to(2026, 11, 17, 8)                                        # the snapshot was not advanced
        self.assertEqual(len(j.tick()), 1)
        self.assertIn("*Back from KESTREL (1):*", self.outbox.transport_sends[-1][1])

    def test_restart_never_sends_twice(self):
        j = self.job()
        self.go_to(2026, 11, 13, 8)
        j.tick()
        j2 = DG.DigestJob({"owner_jid": OWNER_JID, "digest": {"enabled": True}}, self.outbox, self.tr,
                          self.tmp / "state", lambda: self.now)             # a new process, same state file
        self.go_to(2026, 11, 13, 9)
        self.assertEqual(j2.tick(), [])
        self.assertEqual(len(self.outbox.transport_sends), 1)

    def test_crash_after_queueing_before_the_state_was_closed(self):
        j = self.job()
        self.go_to(2026, 11, 13, 8)
        j.tick()
        st = j.store.load()
        claim = {"date": "2026-11-13", "tries": 0, "snapshot": st["snapshot"], "text": "x", "full": "x"}
        j.store.save({"v": 1, "claim": claim})                              # the closing write was lost
        self.assertEqual(len(j.tick()), 1)                                  # recognised from the outbox row
        self.assertEqual(len(self.outbox.transport_sends), 1)
        self.assertEqual(j.store.load()["done"], "2026-11-13")

    def test_crash_after_the_claim_before_queueing(self):
        j = self.job()
        self.go_to(2026, 11, 13, 8)
        j.store.save({"v": 1, "claim": {"date": "2026-11-13", "tries": 0, "snapshot": self.tr.snapshot("admin"),
                                        "text": "📋 test digest", "full": "x"}})
        self.assertEqual(len(j.tick()), 1)
        self.assertEqual([t[1] for t in self.outbox.transport_sends], ["📋 test digest"])

    def test_blocked_before_the_transport_is_retried_under_a_new_key(self):
        ob = FakeOutbox(lambda: self.now, mode="blocked")
        j = self.job(ob, retry_s=600)
        self.go_to(2026, 11, 13, 8)
        self.assertEqual(j.tick(), [])                                      # the bridge is not up yet
        self.assertIsNone(j.store.load().get("done"))
        ob.mode = "ok"
        self.now += 700
        self.assertEqual(len(j.tick()), 1)
        self.assertEqual([t[2] for t in ob.transport_sends], ["notice:digest:2026-11-13:1"])
        self.assertEqual(j.tick(), [])

    def test_gives_up_after_max_tries_without_spamming(self):
        ob = FakeOutbox(lambda: self.now, mode="blocked")
        j = self.job(ob, retry_s=60, max_tries=3)
        self.go_to(2026, 11, 13, 8)
        for _ in range(6):
            j.tick()
            self.now += 120
        self.assertEqual(ob.transport_sends, [])
        self.assertEqual(j.store.load()["outcome"].split(":")[0], "gave_up")
        self.assertEqual(len(ob.state.rows), 3)

    def test_deferred_waits_for_the_pump_then_closes_the_day(self):
        ob = FakeOutbox(lambda: self.now, mode="deferred")
        j = self.job(ob)
        self.go_to(2026, 11, 13, 8)
        self.assertEqual(j.tick(), [])
        self.assertEqual(len(ob.state.rows), 1)                             # queued once, not again each tick
        self.now += 300
        j.tick()
        self.assertEqual(len(ob.state.rows), 1)
        ob.state.rows["notice:digest:2026-11-13"].update(status="sent", attempted_at=self.now)   # the pump delivered it
        ob.deferred = []
        self.assertEqual(len(j.tick()), 1)
        self.assertEqual(j.store.load()["done"], "2026-11-13")

    def test_a_definite_failure_keeps_the_changes_for_the_next_digest(self):
        """Fable review of f69aa81: 'failed' after the transport was tried (connection refused, HTTP error) must not
        advance the snapshot, or those changes are never told."""
        j = self.job()
        self.go_to(2026, 11, 13, 8)
        j.tick()                                                            # the first digest, delivered
        self.day2()
        self.outbox.mode = "fail"
        self.assertEqual(j.tick(), [])
        st = j.store.load()
        self.assertEqual((st["done"], st["outcome"]), ("2026-11-16", "failed:connection_refused"))
        self.assertEqual(st["snapshot"]["date"], "2026-11-13")              # not advanced
        self.go_to(2026, 11, 16, 15)
        self.assertEqual(j.tick(), [])                                      # never resent the same day
        self.outbox.mode = "ok"
        self.go_to(2026, 11, 17, 8)
        self.assertEqual(len(j.tick()), 1)
        self.assertIn("*Back from KESTREL (1):*", self.outbox.transport_sends[-1][1])   # yesterday's changes, told now

    def test_the_owner_is_the_only_recipient(self):
        ob = FakeOutbox(lambda: self.now)
        ob.allowed = {OWNER_JID, "000000000002@s.whatsapp.net"}
        cfg = {"owner_jid": OWNER_JID, "digest": {"enabled": True, "recipient": "000000000002@s.whatsapp.net"}}
        j = DG.DigestJob(cfg, ob, self.tr, self.tmp / "st", lambda: self.now)
        self.go_to(2026, 11, 13, 8)
        j.tick()
        self.assertEqual([t[0] for t in ob.transport_sends], [OWNER_JID])
        self.assertNotIn("recipient", DG.settings(cfg))
        j2 = DG.DigestJob({"owner_jid": "", "digest": {"enabled": True, "recipient": OWNER_JID}}, ob, self.tr,
                          self.tmp / "st2", lambda: self.now)
        self.assertFalse(j2.enabled)                                        # no owner: no digest at all

    def test_a_queued_item_lost_in_a_restart_is_retried(self):
        ob = FakeOutbox(lambda: self.now, mode="deferred")
        j = self.job(ob, retry_s=600)
        self.go_to(2026, 11, 13, 8)
        j.tick()
        ob.deferred = []                                                    # the process stopped: memory is gone
        ob.state.rows["notice:digest:2026-11-13"].update(status="queued")   # a row the restart recovery left queued
        ob.mode = "ok"
        self.now += 60
        self.assertEqual(j.tick(), [])                                      # recorded as lost, retry after retry_s
        self.now += 700
        self.assertEqual(len(j.tick()), 1)
        self.assertEqual([t[2] for t in ob.transport_sends], ["notice:digest:2026-11-13:1"])

    def test_a_stale_mail_morning_does_not_reannounce_notes(self):
        self.mail(DAY2_MAILS, (2026, 11, 14))
        j = self.job()
        self.go_to(2026, 11, 14, 8)
        j.tick()                                                            # first digest; the note is known
        self.assertEqual(len(j.store.load()["snapshot"]["notes"]), 1)
        self.go_to(2026, 11, 17, 8)                                         # mail last synced 3 days ago: stale
        j.tick()
        self.assertEqual(len(j.store.load()["snapshot"]["notes"]), 1)       # carried over, not dropped
        self.mail(DAY2_MAILS, (2026, 11, 18))
        self.go_to(2026, 11, 18, 8)
        j.tick()
        self.assertTrue(all("Email ahead" not in t[1] for t in self.outbox.transport_sends))

    def test_daily_cap_keeps_room_for_replies(self):
        ob = FakeOutbox(lambda: self.now, cap=20)
        ob.state.attempts = [at(2026, 11, 13, 7, 0)] * 16                   # 4 sends left, headroom is 5
        j = self.job(ob, min_cap_headroom=5)
        self.go_to(2026, 11, 13, 8)
        self.assertEqual(j.tick(), [])
        self.assertEqual(ob.state.rows, {})                                 # nothing queued: no blocked row either
        ob.state.attempts = [at(2026, 11, 13, 7, 0)] * 10
        self.now += 600
        self.assertEqual(len(j.tick()), 1)

    def test_kill_switch_and_refused_recipient(self):
        ob = FakeOutbox(lambda: self.now)
        j = self.job(ob)
        ob.killed = True
        self.go_to(2026, 11, 13, 8)
        self.assertEqual(j.tick(), [])
        self.assertIsNone(j.store.load().get("done"))
        ob.killed = False
        ob.allowed = set()                                                  # recipient not in allowed_recipients
        self.assertEqual(j.tick(), [])
        self.assertTrue(j.store.load()["outcome"].startswith("refused:recipient_not_allowed"))
        self.now += 600
        self.assertEqual(j.tick(), [])                                      # no retry loop

    def test_unreadable_master_logs_is_retried_later_and_sends_nothing(self):
        self.wb.unlink()
        j = self.job(retry_s=600)
        self.go_to(2026, 11, 13, 8)
        self.assertEqual(j.tick(), [])
        self.assertIsNone(j.store.load().get("done"))
        self.assertEqual(self.outbox.state.rows, {})
        self.now += 100
        self.assertEqual(j.tick(), [])                                      # inside the retry delay: not recomputed

    def test_state_file_lives_where_configured_and_is_not_in_the_repo(self):
        j = self.job()
        self.assertEqual(j.store.path, self.tmp / "state" / "dc_digest.json")
        cfg = {"paths": {"dc_digest": str(self.tmp / "elsewhere" / "d.json")}}
        self.assertEqual(DG.state_path(cfg), self.tmp / "elsewhere" / "d.json")
        repo = Path(__file__).resolve().parents[2]
        self.assertNotIn(repo, DG.state_path({}, self.tmp).parents)

    def test_list_memory_is_set_for_the_owner_after_the_send(self):
        from zevbot.dc import submittal_ask as SA
        mem = SA.AskMemory(self.tmp / "ask.json", clock=lambda: self.now)
        cfg = {"owner_jid": OWNER_JID, "digest": {"enabled": True}}
        self.outbox = FakeOutbox(lambda: self.now)
        j = DG.DigestJob(cfg, self.outbox, self.tr, self.tmp / "state", lambda: self.now, lambda m: None, mem)
        self.go_to(2026, 11, 13, 8)
        j.tick()
        got = mem.get(self.outbox.state.hid(OWNER_JID))
        self.assertEqual(got["kind"], "digest")
        self.go_to(2026, 11, 14, 6)                                         # still there next morning (24 h)
        self.assertIsNotNone(mem.get(self.outbox.state.hid(OWNER_JID)))


# ---------------------------------------------------------------- the pilot's scheduler and the real outbox
class StubModel:
    def __init__(self):
        self.calls = []

    def sender_key(self, jid):
        return "k" * 32

    def answer(self, sender_jid, text, attachments=None):
        from zevbot.responder import Answer
        self.calls.append(text)
        return Answer("ok", "Model answer.")


class TestPumpRace(Case):
    """Fable review of 0e30f4b: Outbox._pump takes a held item off `deferred` and delivers it while its row still says
    'deferred'. A digest tick in that window must not see "not held" and queue a second copy under ':1'."""

    def test_a_tick_during_the_pump_never_queues_a_second_copy(self):
        import threading
        import time
        from zevbot.config import merge
        from zevbot.outbox import Outbox
        from zevbot.state import StateStore
        st = StateStore(self.tmp / "state.db", clock=lambda: self.now)
        self.addCleanup(st.close)
        cfg = merge({"owner_jid": OWNER_JID, "bot_account_jid": "000000000000@s.whatsapp.net",
                     "allowed_senders": [OWNER_JID], "allowed_recipients": [OWNER_JID]})
        ob = Outbox(cfg, st, clock=lambda: self.now, dry_run_path=self.tmp / "dry.jsonl")
        j = DG.DigestJob({"owner_jid": OWNER_JID, "digest": {"enabled": True}}, ob, self.tr, self.tmp / "dg",
                         lambda: self.now)
        self.go_to(2026, 11, 13, 8)
        key = "notice:digest:2026-11-13"
        j.store.save({"v": 1, "claim": {"date": "2026-11-13", "tries": 0, "snapshot": self.tr.snapshot("admin"),
                                        "text": "digest", "full": ""}})
        st.outbox_insert(key, "***0001", "queued", "", st.hid(OWNER_JID), "text:")
        st.outbox_update(key, "deferred", "rate_limited")
        ob.deferred.append({"key": key, "recipient": OWNER_JID, "text": "digest", "origin_ts": self.now,
                            "status": "deferred", "reason": "rate_limited"})
        popped = threading.Event()

        def pump_in_progress():                 # what Outbox._pump does, slowly, under the outbox lock
            with ob._lock:
                held, ob.deferred = ob.deferred, []
                popped.set()
                time.sleep(0.4)                 # the transport call
                st.outbox_update(key, "dry_run", "would_be_blocked:send_disabled", attempted=True)

        t = threading.Thread(target=pump_in_progress)
        t.start()
        popped.wait(2)
        j.tick()                                # lands inside the delivery window
        t.join()
        j.tick()
        keys = [r[0] for r in st.con.execute("SELECT key FROM outbox WHERE key LIKE 'notice:digest:%'")]
        self.assertEqual(keys, [key])           # no ':1' copy
        self.assertEqual(j.store.load()["done"], "2026-11-13")


class TestPilotScheduler(MediaCase):
    def setUp(self):
        super().setUp()
        self.clock.t = at(2026, 11, 13, 8, 0)
        self.wb = make_workbook(self.tmp / "master.xlsx", DAY1_ROWS)
        self.gi = make_gmail_index(self.tmp / "gmail.sqlite", sync_for(2026, 11, 13), [])
        self.cfg = self.mcfg(paths={"work_dir": str(self.work), "out_dir": str(self.out),
                                    "master_logs": str(self.wb), "gmail_index": str(self.gi),
                                    "dc_discrepancies": str(self.tmp / "disc.sqlite")},
                             digest={"enabled": True, "time": "07:30"}, daily_cap=50)
        self.model = StubModel()
        self.p, self.ob = self.pilot(self.cfg, self.model)

    def test_tick_sends_the_digest_to_the_owner_once_through_the_outbox(self):
        self.assertIsNotNone(self.p.digest)
        self.p.tick()
        texts = self.dry_texts()
        self.assertEqual(len(texts), 1)
        self.assertTrue(texts[0].startswith("📋 *Submittals · 13 Nov*"), texts[0])
        self.assertEqual(self.ob.state.attempts_since(0), 1)                # it counts against the daily cap
        row = self.state.outbox_get("notice:digest:2026-11-13")
        self.assertEqual(row["status"], "dry_run")
        for _ in range(3):
            self.clock.t += 400
            self.p.tick()
        self.assertEqual(len(self.dry_texts()), 1)

    def test_start_after_the_pc_was_off_sends_it_late_once(self):
        self.clock.t = at(2026, 11, 13, 10, 15)
        self.p.start()                                                       # the first tick after a restart
        self.assertEqual(len(self.dry_texts()), 1)
        p2, _ob2 = self.pilot(self.cfg, self.model)                          # restarted again: not sent again
        p2.start()
        self.assertEqual(len(self.dry_texts()), 1)

    def test_next_morning_lists_only_what_changed_and_list_answers_the_owner(self):
        self.p.tick()
        make_workbook(self.wb, DAY2_ROWS)
        make_gmail_index_inplace(self.gi, sync_for(2026, 11, 16), DAY2_MAILS)
        self.clock.t = at(2026, 11, 16, 8, 0)
        self.p.tick()
        texts = self.dry_texts()
        self.assertEqual(len(texts), 2)
        self.assertIn("*Back from KESTREL (1):*", texts[1])
        n = len(texts)
        self.clock.t += 5
        self.p.intake(event(chat=OWNER, mid="L1", content="LIST", ts=self.clock.t - 1))
        self.p.run_ready()
        out = self.dry_texts()[n:]
        self.assertEqual(len(out), 1)
        self.assertIn("*Back from KESTREL (1):*", out[0])
        self.assertEqual(self.model.calls, [])

    def test_off_by_default(self):
        cfg = self.mcfg(paths=self.cfg["paths"])
        p, _ = self.pilot(cfg, self.model)
        self.assertIsNone(p.digest)
        p.tick()
        self.assertEqual(self.dry_texts(), [])


def make_gmail_index_inplace(path, sync, mails):
    path = Path(path)
    if path.exists():
        path.unlink()
    return make_gmail_index(path, sync, mails)


if __name__ == "__main__":
    unittest.main()
