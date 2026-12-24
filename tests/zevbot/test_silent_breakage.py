"""The owner is told when something important is silently broken (audit 23 Dec: C1, C2, M32). Fakes only."""
import datetime as _dt
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import transmittals as TX
from zevbot import watchdog as wd
from zevbot.dc import masterlogs as M
from zevbot.dc import sync, syncdesk
from zevbot.panel.status import Status

from tests.zevbot.test_watchdog import Harness, probe

H = 3600.0


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-silent-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.h = Harness(self.tmp)
        self.claude, self.free, self.asked = "ok", 50 << 30, 0
        real = wd.run_round

        def claude():
            self.asked += 1
            return self.claude

        def run(*a, **k):
            return real(*a, claude_fn=claude, disk_free_fn=lambda: self.free, mail_index=self.tmp / "idx.sqlite", **k)
        p = mock.patch.object(wd, "run_round", run)
        p.start()
        self.addCleanup(p.stop)

    def rounds(self, n, advance=300.0):
        for _ in range(n):
            self.h.round(probe(), advance=advance)


class ClaudeSignIn(Base):
    def test_signed_out_is_told_once_a_day_then_working_again(self):
        self.claude = "out"
        self.rounds(12)
        self.assertEqual(len(self.h.alerts("claude_out")), 1)
        self.assertIn("claude auth login", self.h.alerts("claude_out")[0])
        self.assertEqual(self.asked, 2)                                  # cached: 12 rounds in an hour, 2 checks
        self.rounds(24, advance=H)
        self.assertEqual(len(self.h.alerts("claude_out")), 2)
        self.claude = "ok"
        self.rounds(3, advance=H)
        self.assertEqual(len(self.h.alerts("claude_ok")), 1)

    def test_a_failed_check_is_unknown_never_signed_out(self):
        for boom in (subprocess.TimeoutExpired("claude", 60), ValueError("not json")):
            with mock.patch("channel.run_demo.auth_fields", side_effect=boom), \
                    mock.patch.object(wd.shutil, "which", return_value="claude"):
                self.assertEqual(wd.claude_login(), "unknown")
        with mock.patch("channel.run_demo.auth_fields", return_value={"loggedIn": False}), \
                mock.patch.object(wd.shutil, "which", return_value="claude"):
            self.assertEqual(wd.claude_login(), "out")
        self.claude = "unknown"
        self.rounds(3, advance=H)
        self.assertEqual(self.h.alerts("claude_out") + self.h.alerts("claude_ok"), [])

    def test_the_check_strips_paid_api_switches(self):
        seen = {}
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "x"}), \
                mock.patch("channel.run_demo.auth_fields", side_effect=lambda c, env: seen.update(env) or {}), \
                mock.patch.object(wd.shutil, "which", return_value="claude"):
            wd.claude_login()
        self.assertNotIn("ANTHROPIC_API_KEY", seen)

    def test_panel_shows_the_last_check(self):
        wd.save_state(self.tmp / "state" / "watchdog.json", {"claude": {"state": "out", "checked": 5.0}})
        self.assertEqual(Status(dict, self.tmp, self.tmp).claude_login(), {"state": "out", "checked": 5.0})

    def test_sync_card_says_it_needs_the_login(self):
        card = syncdesk.result_card({"mail": {"due": True, "rc": 3}}, {"mail_asked": True}, "en",
                                    _dt.datetime(2026, 12, 23, 12, tzinfo=_dt.timezone.utc))
        self.assertIn("claude auth login", card)
        self.assertNotIn("retry by itself", card)
        self.assertNotIn("wait for the automatic round", card)


class Disk(Base):
    def test_low_disk_once_a_day(self):
        self.free = 2 << 30
        self.rounds(20, advance=H)
        self.assertEqual(len(self.h.alerts("disk_low")), 1)
        self.rounds(5, advance=H)
        self.assertEqual(len(self.h.alerts("disk_low")), 2)


def rows(sheet, n, sent=True, ret=True, **flags):
    return [{"sheet": sheet, "sent": "2026-12-01" if sent else "", "returned": "2026-12-05" if ret else "", **flags}
            for _ in range(n)]


class MasterLogDates(Base):
    def test_one_lost_column_is_noticed_new_and_tiny_sheets_are_not(self):
        hdr = [("ref", r"^ref$"), ("sent", r"^submitted$"), ("return", r"^reply$"), ("rev", r"^rev$")]

        def sheet(name, head, n):
            body = [["SD-ELE-%04d" % i, "0", "01/12/2026"] for i in range(n)]
            return name, [(i, dict(enumerate(r))) for i, r in enumerate([head, *body], 1)]
        with mock.patch.object(M, "_HDR", hdr):
            got = M.parse_masterlogs([sheet("NoReply", ["Ref", "Rev", "Submitted"], 6),
                                      sheet("NoSent", ["Ref", "Rev", "Reply"], 6),
                                      sheet("Tiny", ["Ref", "Rev", "Other"], 2)])
        self.assertEqual(M.missing_columns(got), (["NoSent"], ["NoReply"]))

    def test_a_sharp_drop_against_the_previous_sync_is_held_then_accepted(self):
        lost, base = M.date_drops({}, M.dated_counts(rows("SD", 40)), 0.0)
        self.assertEqual(lost, [])
        cur = M.dated_counts(rows("SD", 40, ret=False))
        for now in (H, 2 * H):                                           # still told on the next sync
            lost, base = M.date_drops(base, cur, now)
            self.assertEqual(lost, ["SD"])
        self.assertEqual(M.date_drops(base, cur, H + M.DROP_HOLD_S)[0], [])
        self.assertEqual(M.date_drops({"New": [0, 0, None]}, {"New": [1, 0]}, H)[0], [])

    def test_health_file_reaches_the_owner_with_sheet_names(self):
        con = mock.Mock()
        con.execute.return_value = [("SD", 40, 40)]
        sync.write_health(con, Path("x.xlsx"), rows("SD", 40, ret=False, has_return=False),
                          self.tmp / "masterlogs_health.json", 0.0)
        self.rounds(3)
        (card,) = self.h.alerts("masterlogs")
        self.assertIn("No return column", card)
        self.assertIn("Far fewer dates", card)
        self.assertIn("SD", card)


class SignedOutFetches(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-silent-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = {"paths": {}}
        self.cache = TX.Cache(self.tmp / "cache")

    def run_queue(self, got, **item):
        TX.FR.write_state(self.cache.root / "fetch_queue.jsonl",
                          TX.json.dumps({"ref": "SD-LAN-0043", "rev": 0, **item}) + "\n")
        c = TX.process_mail_queue(self.cache, self.cfg, lambda *a, **k: dict(got), now=lambda: 10.0 ** 7)
        return c, TX.read_queue(self.cache.root)

    def test_a_refusal_counts_nothing(self):
        c, q = self.run_queue({"failed": True, "auth_refused": True}, fails=29)
        self.assertEqual((c["errors"], c["auth_refused"], q), (1, 1, [{"ref": "SD-LAN-0043", "rev": 0, "fails": 29}]))

    def test_old_counts_from_the_sign_out_do_not_drop_the_row(self):
        c, q = self.run_queue({"failed": True}, fails=29)
        self.assertEqual((c["dropped"], q[0]["fails"]), (0, 1))
        c, q = self.run_queue({"failed": True}, fails=29, fails_v=2)    # counted since: the 30 limit stands
        self.assertEqual((c["dropped"], q), (1, []))


if __name__ == "__main__":
    unittest.main()
