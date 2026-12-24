"""An admin's on-demand DC sync (zevbot/dc/syncdesk.py, the pilot hook, autosync.locked_round / force_mail): who may, the
trigger words (English and Arabic, never a mention inside a sentence), the mail rule and rate limit, the lock, the cards.
Fakes only: no real sync, no claude -p, no WhatsApp."""
from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from zevbot import housestyle as HS
from zevbot.dc import autosync as AS
from zevbot.dc import syncdesk as SD
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_media_support import MediaCase

DUBAI = _dt.timezone(_dt.timedelta(hours=4))
NOW = _dt.datetime(2026, 11, 21, 14, 30, tzinfo=DUBAI)
EN_YES = {"/sync": "auto", "/sync mail": "mail", "/SYNC": "auto", "sync": "auto", "Sync now": "auto", "sync now!": "auto",
          "please sync": "auto", "can you sync now?": "auto", "sync the logs": "logs", "update master logs": "logs",
          "refresh the data": "auto", "sync mail": "mail", "sync email": "mail", "sync the emails": "mail",
          "sync logs and mail": "mail", "refresh the master logs": "logs", "resync everything": "auto"}
AR_YES = {"حدّث البيانات": "auto", "مزامنة": "auto", "زامن": "auto", "مزامنة البيانات": "auto", "حدث السجلات": "logs",
          "زامن البريد": "mail", "حدّث الإيميلات": "mail", "من فضلك زامن الآن": "auto", "تحديث البيانات": "auto",
          "زامن كل شيء": "auto", "حدّث السجل": "logs", "حدث البريد": "mail"}
NO = ["the sync failed yesterday?", "is the log synced", "lip sync", "sync failed", "did you sync the logs?",
      "why did the sync not run", "I will sync with the team", "update", "refresh", "update me on MIR-0045",
      "حدث خطأ", "حدث", "هل تمت المزامنة", "المزامنة فشلت أمس", "ما هو آخر تحديث", "", "   ", "/syncing", "/gp",
      "sync the mail from yesterday for MAT-LAN-0016",
      "حدث شيء؟", "حدث كل شيء", "حدث الكل", "حدث كله", "تحديث كل شيء", "شو حدث", "ماذا حدث للبيانات", "حدث في السجلات خطأ",
      "وش اللي حدث اليوم", "حدث امس", "هل حدث تغيير", "حدثت مشكلة"]


def say_dry(t):
    return t


class TestParse(unittest.TestCase):
    def test_positives(self):
        for t, mode in {**EN_YES, **AR_YES}.items():
            self.assertEqual((SD.parse(t) or {}).get("mode"), mode, t)

    def test_negatives(self):
        for t in NO:
            self.assertIsNone(SD.parse(t), t)
        self.assertIsNone(SD.parse(None))


class TestCards(unittest.TestCase):
    PLAN = {"mode": "auto", "mail_age_min": 12.0, "next_mail_at": None, "mail_asked": False}

    def rec(self, **kw):
        base = {"masterlogs": {"rc": 0, "masterlogs": "reindexed", "docs": 1234}, "mail": {"due": False, "why": "x"}}
        base.update(kw)
        return base

    def cards(self):
        out = []
        asked = {**self.PLAN, "mail_asked": True}
        for lang in ("en", "ar"):
            out += [SD.refusal_card(lang), SD.busy_card(lang), SD.progress_card(lang, True), SD.progress_card(lang, False),
                    SD.failed_card(lang), SD.paused_card(lang),
                    SD.result_card(self.rec(), self.PLAN, lang, NOW),
                    SD.result_card(self.rec(masterlogs={"rc": 0, "masterlogs": "unchanged", "docs": 5}), self.PLAN, lang, NOW),
                    SD.result_card(self.rec(mail={"due": True, "rc": 0, "fetched_messages": 3}), self.PLAN, lang, NOW),
                    SD.result_card(self.rec(mail={"due": True, "rc": 0, "fetched_messages": 0}), self.PLAN, lang, NOW),
                    SD.result_card(self.rec(mail={"due": True, "rc": 1}), asked, lang, NOW),
                    SD.result_card(self.rec(mail={"due": True, "rc": "timeout"}), asked, lang, NOW),
                    SD.result_card(self.rec(masterlogs={"rc": 1, "masterlogs": "unreadable", "error": "OSError"}), self.PLAN,
                                   lang, NOW),
                    SD.result_card(self.rec(masterlogs={"rc": "timeout"}), self.PLAN, lang, NOW),
                    SD.result_card(self.rec(), {**self.PLAN, "mode": "logs"}, lang, NOW),
                    SD.result_card(self.rec(), {**self.PLAN, "mail_age_min": None}, lang, NOW),
                    SD.result_card(self.rec(), {**asked, "next_mail_at": NOW + _dt.timedelta(minutes=9)}, lang, NOW)]
        return out

    def test_house_style(self):
        for c in self.cards():
            self.assertEqual(HS.problems(c), [], c)
            self.assertEqual(HS.problems(c, strict=True), [], c)

    def test_a_mail_given_up_is_said_in_the_log_and_on_the_card(self):
        self.assertEqual(AS._counts({"mode": "imap", "given_up": 2})["given_up"], 2)
        c = SD.result_card(self.rec(mail={"due": True, "rc": 0, "fetched_messages": 0, "given_up": 1}),
                           self.PLAN, "en", NOW)
        self.assertIn("1 message could not be read", c)
        self.assertIn("with a problem", c)
        self.assertIn("رسالة", SD.result_card(self.rec(mail={"due": True, "rc": 0, "given_up": 1}), self.PLAN, "ar", NOW))

    def test_result_card_rows_en(self):
        c = SD.result_card(self.rec(mail={"due": True, "rc": 0, "fetched_messages": 3}), self.PLAN, "en", NOW)
        self.assertIn("*MASTER LOGS:* Updated · 1,234 documents", c)
        self.assertIn("*Mail:* 3 new messages", c)
        self.assertIn("*Last sync:* 21 Nov 14:30 (UAE)", c)
        self.assertTrue(c.splitlines()[-1].startswith("_"))
        c = SD.result_card(self.rec(), self.PLAN, "en", NOW)
        self.assertIn("*Mail:* Skipped, synced 12 min ago", c)
        c = SD.result_card(self.rec(masterlogs={"rc": 0, "masterlogs": "unchanged", "docs": 5}), self.PLAN, "en", NOW)
        self.assertIn("No change · 5 documents", c)
        c = SD.result_card(self.rec(), {**self.PLAN, "mail_asked": True, "next_mail_at": NOW + _dt.timedelta(minutes=9)},
                           "en", NOW)
        self.assertIn("Skipped, next fetch allowed 21 Nov 14:39 (UAE)", c)

    def test_failure_cards_are_friendly_and_clean(self):
        c = SD.result_card(self.rec(masterlogs={"rc": 1, "masterlogs": "unreadable", "error": "PermissionError"}),
                           self.PLAN, "en", NOW)
        self.assertTrue(c.startswith("⚠️ *Sync finished with a problem*"))
        self.assertIn("kept the previous data", c)
        for c in self.cards():
            for bad in ("Traceback", "Error", "\\", "C:", ".xlsx", "@", "000000"):
                self.assertNotIn(bad, c)


class FakeRound:
    """Stands in for autosync.locked_round: records the flags, returns a canned record."""
    def __init__(self, rec=None, boom=None, gate=None):
        self.calls, self.rec, self.boom, self.gate = [], rec, boom, gate

    def __call__(self, force_mail, no_mail, now, extra):
        self.calls.append({"force_mail": force_mail, "no_mail": no_mail})
        if self.gate is not None:
            self.gate.wait(5)
        if self.boom:
            raise self.boom
        rec = self.rec or {"ts": now.isoformat(), "masterlogs": {"rc": 0, "masterlogs": "unchanged", "docs": 40},
                           "mail": {"due": True, "rc": 0, "fetched_messages": 2} if force_mail
                           else {"due": False, "why": "disabled"}}
        return {**rec, **extra}


class DeskCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.t = NOW.timestamp()
        self.sent = []
        self.rnd = FakeRound()
        self.cfg = {"roles": {OWNER: "owner"}, "approvals": {"owners": [OWNER, "000000000003@s.whatsapp.net"]}}
        self.desk = SD.SyncDesk(self.cfg, repo=self.tmp, clock=lambda: self.t, runner=self.rnd)
        self.mail_min = 120.0
        p = mock.patch.object(AS, "last_mail_sync", side_effect=lambda path: (
            NOW - _dt.timedelta(minutes=self.mail_min) if self.mail_min is not None else None))
        p.start()
        self.addCleanup(p.stop)

    def run_ask(self, mode="auto", key="k1", progress_s=60.0):
        self.assertTrue(self.desk.claim())
        return self.desk.run("000000000001@s.whatsapp.net", mode, key, lambda t, s: self.sent.append((s, t)), "en",
                             progress_s)


class TestRules(DeskCase):
    def test_admin_vs_non_admin(self):
        self.assertTrue(self.desk.may("owner", OWNER))
        self.assertTrue(self.desk.may("admin", SECOND))
        self.assertTrue(self.desk.may("dc", "000000000003@s.whatsapp.net"))      # listed in approvals.owners
        for role in ("dc", "site", "hse", "director", "approver", "viewer", None):
            self.assertFalse(self.desk.may(role, SECOND), role)

    def test_plain_sync_skips_fresh_mail_and_fetches_old_mail(self):
        self.mail_min = 12.0
        self.assertEqual(self.run_ask("auto"), "done")
        self.assertEqual(self.rnd.calls[-1], {"force_mail": False, "no_mail": True})
        self.assertIn("Skipped, synced 12 min ago", self.sent[-1][1])
        self.mail_min = 31.0
        self.assertEqual(self.run_ask("auto", "k2"), "done")
        self.assertEqual(self.rnd.calls[-1], {"force_mail": True, "no_mail": False})
        self.assertIn("2 new messages", self.sent[-1][1])
        self.mail_min = None                                  # an unknown age counts as old
        self.t += 16 * 60
        self.run_ask("auto", "k3")
        self.assertTrue(self.rnd.calls[-1]["force_mail"])

    def test_sync_mail_always_includes_mail_even_when_fresh(self):
        self.mail_min = 2.0
        self.run_ask("mail")
        self.assertEqual(self.rnd.calls[-1], {"force_mail": True, "no_mail": False})

    def test_logs_only_never_fetches_mail(self):
        self.mail_min = 600.0
        self.run_ask("logs")
        self.assertEqual(self.rnd.calls[-1], {"force_mail": False, "no_mail": True})
        self.assertIn("Not requested, synced 10 h ago", self.sent[-1][1])

    def test_rate_limit_global_and_per_admin_and_next_time_is_shown(self):
        self.run_ask("mail", "adminA")
        self.assertTrue(self.rnd.calls[-1]["force_mail"])
        self.t += 5 * 60
        self.run_ask("mail", "adminA")                       # same admin, 5 min later
        self.assertFalse(self.rnd.calls[-1]["force_mail"])
        self.assertIn("Skipped, next fetch allowed 21 Nov 14:45 (UAE)", self.sent[-1][1])
        self.assertIn("*MASTER LOGS:*", self.sent[-1][1])     # MASTER LOGS still ran
        self.run_ask("mail", "adminB")                       # another admin: the global limit
        self.assertFalse(self.rnd.calls[-1]["force_mail"])
        self.t += 11 * 60                                    # 16 min after the first
        self.run_ask("mail", "adminB")
        self.assertTrue(self.rnd.calls[-1]["force_mail"])

    def test_an_automatic_mail_attempt_counts_for_the_global_limit(self):
        AS._save(self.tmp / "state" / "dc_autosync.json", {"last_attempt": (NOW - _dt.timedelta(minutes=4)).isoformat()})
        self.run_ask("mail")
        self.assertFalse(self.rnd.calls[-1]["force_mail"])
        self.assertIn("next fetch allowed 21 Nov 14:41", self.sent[-1][1])

    def test_a_failed_fetch_still_uses_up_the_limit(self):
        self.rnd.rec = {"masterlogs": {"rc": 0, "masterlogs": "unchanged", "docs": 1}, "mail": {"due": True, "rc": 1}}
        self.run_ask("mail")
        self.assertIn("The fetch failed", self.sent[-1][1])
        self.assertTrue(self.sent[-1][1].startswith("⚠️"))
        self.run_ask("mail", "other")
        self.assertFalse(self.rnd.calls[-1]["force_mail"])

    def test_failure_card_when_the_round_raises(self):
        self.rnd.boom = RuntimeError("C:\\secret\\path boom")
        self.assertEqual(self.run_ask("auto"), "failed")
        self.assertTrue(self.sent[-1][1].startswith("⚠️ *Sync failed*"))
        self.assertNotIn("secret", self.sent[-1][1])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.desk.running)                  # released

    def test_progress_card_only_when_slow_then_one_result(self):
        self.run_ask("auto", progress_s=60.0)
        self.assertEqual([s for s, _ in self.sent], ["done"])                    # fast: no progress card
        self.sent.clear()
        gate = threading.Event()
        self.rnd.gate = gate
        self.assertTrue(self.desk.claim())
        th = threading.Thread(target=self.desk.run, args=("000000000001@s.whatsapp.net", "auto", "kk",
                                                           lambda t, s: self.sent.append((s, t)), "en", 0.05))
        th.start()
        for _ in range(200):
            if self.sent:
                break
            threading.Event().wait(0.02)
        self.assertEqual([s for s, _ in self.sent], ["start"])
        self.assertTrue(self.sent[0][1].startswith("🔄 *Syncing*"))
        gate.set()
        th.join(5)
        self.assertEqual([s for s, _ in self.sent], ["start", "done"])

    def child(self, rec_patch=None):
        """A launcher that runs the REAL autosync.main in this process (run_round faked): the detached-child contract."""
        def launch(args):
            with mock.patch.object(AS, "run_round", side_effect=rec_patch or AssertionError("must not run")):
                AS.main(args)
            return mock.Mock(poll=lambda: 0)
        return launch

    def real_desk(self, **kw):
        d = SD.SyncDesk(self.cfg, repo=self.tmp, clock=lambda: self.t, **kw)
        d.poll_s = 0.01
        (self.tmp / "config.local.json").write_text("{}", encoding="utf-8")
        return d

    def test_lock_busy_says_so_and_runs_nothing(self):
        d = self.real_desk()
        d.launcher = self.child()
        lock = self.tmp / "state" / "dc_autosync.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getpid()), encoding="ascii")                       # a live holder (this process)
        self.assertTrue(d.claim())
        out = d.run(OWNER, "auto", "k", lambda t, s: self.sent.append((s, t)), "en", 60)
        self.assertEqual(out, "busy")
        self.assertTrue(self.sent[-1][1].startswith("⏳ *Sync already running*"))
        self.assertTrue(lock.exists())                                            # not ours: left alone

    def test_a_live_child_lock_is_never_taken_over(self):
        import subprocess
        import sys
        from zevbot.watchdog import Lock
        kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(kid.kill)
        lock = self.tmp / "state" / "dc_autosync.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(kid.pid), encoding="ascii")                           # the detached round's pid, fresh
        with Lock(lock) as lk:
            self.assertFalse(lk.held)
        kid.kill()
        kid.wait()
        with Lock(lock) as lk:                                                    # the owner is gone: now it is stale
            self.assertTrue(lk.held)

    def test_the_round_runs_detached_and_the_result_comes_back_through_state(self):
        d = self.real_desk()
        calls = []

        def fake_round(cfg, repo, now, **kw):
            calls.append(kw)
            return {"ts": now.isoformat(), "masterlogs": {"rc": 0, "masterlogs": "reindexed", "docs": 9},
                    "mail": {"due": True, "rc": 0, "fetched_messages": 4}}
        d.launcher = self.child(fake_round)
        self.assertTrue(d.claim())
        self.assertEqual(d.run(OWNER, "mail", "k", lambda t, s: self.sent.append((s, t)), "en", 60), "done")
        self.assertTrue(calls[0]["force_mail"])
        self.assertIn("4 new messages", self.sent[-1][1])
        log = (self.tmp / "logs" / "dc_sync.log").read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(log), 1)                                             # the child logged, the desk did not
        rec = json.loads(log[0])
        self.assertEqual((rec["trigger"], rec["by"], rec["mode"]), ("on_demand", "***0001", "mail"))
        self.assertEqual(list((self.tmp / "state").glob("dc_sync_result_*")), [])  # result file removed

    def test_a_child_that_dies_without_a_result_is_a_failure_card(self):
        d = self.real_desk()
        d.launcher = lambda args: mock.Mock(poll=lambda: 1)
        self.assertTrue(d.claim())
        self.assertEqual(d.run(OWNER, "auto", "k", lambda t, s: self.sent.append((s, t)), "en", 60), "failed")
        self.assertTrue(self.sent[-1][1].startswith("⚠️ *Sync failed*"))
        self.assertFalse(d.running)

    def test_a_second_claim_while_one_runs_is_refused(self):
        self.assertTrue(self.desk.claim())
        self.assertFalse(self.desk.claim())
        self.desk.release()
        self.assertTrue(self.desk.claim())

    def test_stop_bot_runs_nothing_and_says_paused(self):
        (self.tmp / "STOP_BOT").write_text("x")
        d = self.real_desk(stop_file=self.tmp / "STOP_BOT")
        d.launcher = self.child()
        self.assertTrue(d.claim())
        out = d.run(OWNER, "auto", "k", lambda t, s: self.sent.append((s, t)), "en", 60)
        self.assertEqual(out, "stopped")
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][1].startswith("⏸️ *Paused*"))

    def test_log_line_is_counts_and_a_masked_sender_only(self):
        self.run_ask("mail")
        line = (self.tmp / "logs" / "dc_sync.log").read_text(encoding="utf-8").strip().splitlines()[-1]
        rec = json.loads(line)
        self.assertEqual((rec["trigger"], rec["by"], rec["mode"]), ("on_demand", "***0001", "mail"))
        self.assertNotIn("000000000001", line)
        self.assertNotIn("@", line)


class TestForceMail(unittest.TestCase):
    def test_run_round_force_mail_bypasses_the_interval_but_no_mail_wins(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        cmds = []

        def runner(cmd, **kw):
            cmds.append(cmd)
            return mock.Mock(returncode=0, stdout=json.dumps({"fetched_messages": 1}) + "\n")

        def fetched():
            return any("dc_gmail_fetch.py" in " ".join(map(str, c)) for c in cmds)
        with mock.patch.object(AS, "last_mail_sync", return_value=NOW - _dt.timedelta(minutes=1)):
            rec = AS.run_round({}, tmp, NOW, runner=runner, force_mail=True, python="py")   # 1 min old: fetched anyway
            self.assertTrue(rec["mail"]["due"])
            self.assertEqual(rec["mail"]["why"], "forced")
            self.assertTrue(fetched())
            cmds.clear()
            rec = AS.run_round({}, tmp, NOW, runner=runner, force_mail=True, no_mail=True, python="py")
            self.assertFalse(rec["mail"]["due"])
            self.assertFalse(fetched())
            rec = AS.run_round({}, tmp, NOW, runner=runner, python="py")                    # unforced: still fresh
            self.assertFalse(rec["mail"]["due"])
            self.assertFalse(fetched())


class TestPilot(MediaCase):
    def setUp(self):
        super().setUp()
        from tests.zevbot.test_digest import StubModel
        self.model = StubModel()
        self.tmp_repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_repo, True)
        p = mock.patch.object(AS, "last_mail_sync", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def make(self, **kw):
        p, _ = self.pilot(self.mcfg(**kw), self.model)
        self.rnd = FakeRound()
        p.sync_desk.repo, p.sync_desk.runner = self.tmp_repo, self.rnd
        p.od_progress_s = 60.0
        return p

    def join(self, p):
        for th in list(p.sync_desk.threads):
            th.join(5)

    def say(self, p, mid, text, chat=OWNER):
        n = len(self.dry_texts())
        self.clock.t += 5
        p.intake(event(chat=chat, mid=mid, content=text, ts=self.clock.t - 1))
        p.run_ready()
        self.join(p)
        return self.dry_texts()[n:]

    def test_owner_gets_one_result_card_and_no_model_call(self):
        p = self.make()
        out = self.say(p, "S1", "/sync")
        self.assertEqual(len(out), 1, out)
        self.assertTrue(out[0].startswith("✅ *Sync complete*"), out[0])
        self.assertEqual(HS.problems(out[0]), [])
        self.assertEqual(self.model.calls, [])
        self.assertEqual(p.style_problems, [])
        self.assertEqual(len(self.rnd.calls), 1)

    def test_arabic_ask_gets_an_arabic_card(self):
        p = self.make()
        out = self.say(p, "S2", "حدّث البيانات")
        self.assertEqual(len(out), 1)
        self.assertIn("*آخر مزامنة:*", out[0])

    def test_non_admin_gets_a_refusal_and_nothing_runs(self):
        p = self.make(roles={SECOND: "dc"})
        out = self.say(p, "S3", "sync now", chat=SECOND)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("🔒 *Admins only*"), out[0])
        self.assertEqual(self.rnd.calls, [])
        self.assertEqual(self.model.calls, [])

    def test_a_mention_inside_a_sentence_goes_on_as_before(self):
        p = self.make()
        self.say(p, "S4", "the sync failed yesterday?")
        self.assertEqual(self.rnd.calls, [])

    def test_a_second_ask_while_running_gets_the_busy_card(self):
        p = self.make()
        gate = threading.Event()
        self.rnd.gate = gate
        self.clock.t += 5
        res = p.intake(event(chat=OWNER, mid="S5", content="sync", ts=self.clock.t - 1))
        self.assertEqual(res["action"], "sync_started")             # intake returned at once: the bot stays free
        n = len(self.dry_texts())
        self.clock.t += 5
        p.intake(event(chat=OWNER, mid="S6", content="sync", ts=self.clock.t - 1))
        out = self.dry_texts()[n:]
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("⏳ *Sync already running*"))
        gate.set()
        self.join(p)
        self.assertEqual(len(self.rnd.calls), 1)

    def test_off_by_config_routes_normally(self):
        p = self.make()
        p.sync_desk.enabled = False
        self.say(p, "S8", "/sync")
        self.assertEqual(self.rnd.calls, [])


if __name__ == "__main__":
    unittest.main()
