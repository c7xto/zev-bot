"""DC owner decisions on SYNTHETIC fixtures: RFI code R, update mode ("any update on X"), mismatch line,
persisted per-sender topic memory, on-disk parsed-index cache. Fake ids and invented data only."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import unittest

from zevbot.config import REPO, SESSIONS
from zevbot.dc import display as D
from zevbot.dc.codes import ALL_PLAIN, plain_status
from zevbot.dc.masterlogs import MasterLogs
from zevbot.dc.service import DCService, is_update_request, strip_update
from zevbot.dc.topic import FileTopicMemory
from zevbot.lookup_server import DC_REFUSED, SENDER_ENV, LookupCore
from zevbot.responder import History, Responder
from tests.zevbot.helpers import OWNER, SECOND, ZevbotTestCase
from tests.zevbot.test_dc_lookup import RAW_CODE_RE, DCCase
from tests.zevbot.test_dc_server import call, payload
from tests.zevbot.test_responder_pilot import GOOD_AUTH, FakeRunner, stream_out
from tests.fixtures.dc_synthetic import MAILS, ROWS, STALE_SYNC, make_gmail_index, make_workbook

KEY_A, KEY_B = "a" * 32, "b" * 32   # stand-ins for the responder's keyed hashes


def mail(mid, date, ref, rev, status, direction="return"):
    st = {ref: {"rev": rev, "status": status}} if status else None
    return (mid, date, f"RE: ZZ-TEST {ref} {direction}", [ref], rev, st, direction, "Synthetic mail.")


class UpdateCase(DCCase):
    def setUp(self):
        super().setUp()
        self.svc = self.service(dc={"consultant_name": "QQ"})

    def with_mails(self, mails):
        self.gi = make_gmail_index(self.tmp / f"gi{len(list(self.tmp.glob('gi*')))}.sqlite", mails=mails)
        self.svc = self.service(dc={"consultant_name": "QQ"})

    def assert_no_codes(self, text):
        self.assertLessEqual(len(text), D.MAX_CHARS, text)
        for line in text.splitlines():
            body = re.sub(r"\*?[A-Z]{2,4}-[A-Z]{2,4}-\d+\S*", "", line).replace("Rev ", "")
            self.assertIsNone(RAW_CODE_RE.search(body), f"raw code in: {line!r}")
            self.assertIsNone(re.search(r"(?<![A-Za-z])(UR|NCR|R)(?![A-Za-z])", body.replace("NCRs", "")), line)
        self.assertNotIn("**", text)


class TestRfiResponded(DCCase):
    def test_r_means_responded_for_rfis_only(self):
        self.assertEqual(plain_status("R", "RFI"), "Responded")
        self.assertEqual(plain_status("responded", "RFI"), "Responded")
        for t in ("SD", "MAT", "NCR", "SOR", "WFI"):
            self.assertEqual(plain_status("R", t), "Not clear from the log", t)
        self.assertEqual(plain_status("Revise & Resubmit", "RFI"), "Revise & resubmit")
        self.assertEqual(plain_status("C", "NCR"), "Closed")
        self.assertIn("Responded", ALL_PLAIN)

    def test_rfi_row_with_r_shows_responded(self):
        make_workbook(self.wb, rows=ROWS + [("ZZ-TEST-RFI-ZAR-AA-BB-0009", "0", "Kerb height query",
                                             ROWS[0][3], ROWS[0][4], "R")])
        res = self.service().lookup("RFI-ZAR-0009", "admin", "s1")
        self.assertIn("📌 *Status:* Responded", res["display"])
        self.assertEqual(res["matches"][0]["status"], "Responded")
        self.assertEqual(self.service().lookup("responded RFIs", "admin", "s2")["status"], "found")


class TestUpdateIntent(unittest.TestCase):
    def test_detection(self):
        for q in ("any update on quillcell", "Any updates for quillcell?", "latest status of SD-GEO-0001",
                  "what is the status of quillcell", "what's the status of quillcell?", "what’s the status?",
                  "any news on artificial grass", "any update?", "update on quillcell please", "anything new?"):
            self.assertTrue(is_update_request(q), q)
        for q in ("is quillcell submitted?", "quillcell status", "status of SD-GEO-0001", "SD-GEO-0001",
                  "open NCRs", "mark SD-GEO-0001 as approved"):
            self.assertFalse(is_update_request(q), q)
        self.assertEqual(strip_update("any news on artificial grass?"), "artificial grass")
        self.assertEqual(strip_update("latest status of SD-GEO-0001"), "SD-GEO-0001")


class TestUpdateDisplay(UpdateCase):
    def test_email_return_missing_from_log(self):
        res = self.ask("any update on artificial grass")
        self.assertEqual((res["status"], res["mode"]), ("found", "update"))
        self.assertEqual(res["display"], "\n".join([
            "🔄 *Artificial grass: latest update*",
            "",
            "• *ZZ-TEST-MAT-ZLA-AA-BB-0007 Rev 0:* Artificial Grass for Play Area",
            "• *Latest:* Not approved (Code D) on 24 Oct 2026 (email from QQ, 23 Oct, 4:30 PM)",
            "• *MASTER LOGS:* not returned yet",
            "• *Check:* MASTER LOGS has not logged this return. Email shows QQ returned it on 24 Oct 2026: Not approved.",
            "",
            "_Send a reference for the full status._"]))
        # a fresh mail index adds no line (the mail's age shows only when it is over 24 h old)
        self.assertNotIn("Approved on", res["display"])           # the instruction-like mail is ignored
        self.assert_no_codes(res["display"])

    def test_sources_agree(self):
        res = self.ask("any news on quillcell")
        self.assertEqual(res["display"].splitlines(), [
            "🔄 *Quillcell: latest update*",
            "",
            "• *ZZ-TEST-SD-GEO-AA-BB-0001 Rev 1:* Quillcell Slope Protection System",
            "• *Latest:* Approved as noted (Code B) on 20 Oct 2026 (email from QQ)",
            "• *Check:* MASTER LOGS and email agree.",
            "",
            "_Send a reference for the full status._"])

    def test_log_says_another_decision(self):
        self.with_mails([mail("m1", "2026-10-20T11:00:00+04:00", "SD-GEO-0001", "1", "C")])
        text = self.ask("what is the status of quillcell?")["display"]
        # brain core: MASTER LOGS > the consultant's return mail when both carry a decided code
        self.assertIn("• *Latest:* Approved as noted (Code B) on 20 Oct 2026 (MASTER LOGS)", text)
        self.assertIn("• *MASTER LOGS:* says Approved as noted", text)
        # one note line: the disagreement note takes the comparison sentence's place
        self.assertIn("Return mail of 20 Oct says Revise & resubmit; MASTER LOGS says Approved as noted, and MASTER "
                      "LOGS is the record used.", text)
        self.assert_no_codes(text)

    def test_revision_missing_from_log(self):
        self.with_mails(MAILS + [mail("m2", "2026-11-02T10:00:00+04:00", "SD-GEO-0001", "2", "A")])
        lines = self.ask("latest status of SD-GEO-0001")["display"].splitlines()
        self.assertEqual(lines[2], "• *ZZ-TEST-SD-GEO-AA-BB-0001 Rev 2:* Quillcell Slope Protection System")
        self.assertEqual(lines[3:6], ["• *Latest:* Approved (Code A) on 2 Nov 2026 (email from QQ)",
                                      "• *MASTER LOGS:* missing",
                                      "• *Check:* MASTER LOGS does not have this revision. Email shows QQ returned it on "
                                      "2 Nov 2026: Approved."])

    def test_return_without_indexed_status(self):
        self.with_mails([mail("m3", "2026-10-28T09:00:00+04:00", "MAT-IRR-0101", None, None)])
        res = self.ask("any update on irrigation valve")
        self.assertEqual(res["status"], "multiple")
        text = res["display"]
        self.assertTrue(text.startswith("🔄 *Irrigation valve: latest update (newest 3 of 7)*\n\n"
                                        "• *ZZ-TEST-MAT-IRR-AA-BB-0101 Rev 0:*"), text)   # newest activity first
        self.assertIn("• *Latest:* Returned on 28 Oct 2026, code not logged yet (email from QQ)", text)
        self.assertIn("Email shows QQ returned it on 28 Oct 2026; the code is not logged yet.", text)
        self.assertEqual(len(re.findall(r"^• \*ZZ-TEST-", text, re.M)), 3)
        self.assertEqual(len(res["matches"]), 3)
        self.assertEqual(res["count"], 7)
        self.assert_no_codes(text)

    def test_submission_date_mismatch_and_different_event(self):
        text = self.ask("any update on MS-STR-0004")["display"]
        self.assertIn("• *Latest:* Submitted on 13 Oct 2026 (email), not returned yet", text)
        self.assertIn("• *MASTER LOGS:* says submitted 15 Oct 2026", text)
        text = self.ask("any update on SD-ZLA-0010")["display"]
        self.assertIn("• *Latest:* Revise & resubmit (Code C) on 10 Sep 2026 (MASTER LOGS)", text)
        self.assertNotIn("Approved", text)                             # > 7 days apart: never merged

    def test_discrepancies_still_logged_silently(self):
        res = self.ask("any update on artificial grass")
        self.assertNotIn("discrep", json.dumps(res).lower())
        con = sqlite3.connect(self.disc)
        try:
            rows = con.execute("select ref, field, gmail_value, log_value from discrepancies").fetchall()
        finally:
            con.close()
        self.assertIn(("MAT-ZLA-0007", "status", "D", "UR"), rows)

    def test_followup_and_revision(self):
        self.ask("is quillcell submitted?", sender="A")
        res = self.ask("any update?", sender="A")
        self.assertEqual(res.get("mode"), "update")
        self.assertIn("*ZZ-TEST-SD-GEO-AA-BB-0001 Rev 1:*", res["display"])
        self.assertIn("*ZZ-TEST-SD-GEO-AA-BB-0001 Rev 0:*", self.ask("any update on SD-GEO-0001 rev 0")["display"])
        self.assertEqual(self.ask("any update on SD-GEO-0001 rev 7")["status"], "ambiguous")

    def test_plain_queries_unchanged(self):
        res = self.ask("is quillcell submitted?")
        self.assertNotIn("mode", res)
        self.assertEqual(res["display"].splitlines()[:2], ["\U0001F7E1 *Yes, submitted 12 Oct, returned 20 Oct: approved as noted*", "\U0001F4C4 *Ref:* ZZ-TEST-SD-GEO-AA-BB-0001 (Rev 1)"])
        self.assertNotIn("MASTER LOGS:", self.ask("SD-GEO-0001")["display"])

    def test_default_consultant_name(self):
        text = self.service().lookup("any update on artificial grass", "admin", "s9")["display"]
        self.assertIn(f"(email from {D.DEFAULT_CONSULTANT}, 23 Oct, 4:30 PM)", text)

    def test_length_cap_with_long_titles(self):
        recs = [{"key": f"SD-ZZZ-{i:04d}", "ref": f"ZZ-TEST-SD-ZZZ-AA-BB-{i:04d}", "rev": "12",
                 "title": "Very long synthetic title " * 8, "sent": "2026-10-01", "returned": "2026-10-09",
                 "status_raw": "C", "ref_type": "SD", "has_log": True, "code_pending": False,
                 "log": {"sent": "2026-10-01", "returned": "", "status_raw": ""},
                 "ev": {"sub": None, "ret": {"date": "2026-10-09", "dt": None, "status": "C"}}} for i in range(5)]
        text = D.update(recs, 5, "a fairly long label for a query", {"fresh": True}, "QQ")
        self.assertLessEqual(len(text), D.MAX_CHARS)


class TestUpdateStale(UpdateCase):
    sync = STALE_SYNC

    def test_stale_index_uses_master_logs_and_says_so(self):
        res = self.ask("any update on artificial grass")
        lines = res["display"].splitlines()
        self.assertIn("• *Latest:* Submitted on 5 Oct 2026 (MASTER LOGS), not returned yet", lines)
        self.assertIn("ℹ️ *Note:* Email data last updated 4 Nov 2026; this answer uses MASTER LOGS only.", lines)
        self.assertEqual(lines[-1], "_Send a reference for the full status._")
        self.assertNotIn("email from", res["display"])
        self.assertNotIn("agree", res["display"])
        self.assertFalse(self.disc.exists())


class TestUpdateRoleGate(UpdateCase):
    def test_viewer_gets_only_the_fixed_refusal(self):
        for role in ("viewer", "", "Admin"):
            res = self.svc.lookup("any update on artificial grass", role, "s1")
            self.assertEqual((res["status"], res["display"]), ("refused", D.REFUSED))
            res = payload(call(LookupCore(self.tmp / "out", role=role, dc_service=self.svc, sender_key=KEY_A),
                               "dc_lookup", {"query": "any update on artificial grass"}))
            self.assertEqual(res, {"tool": "dc_lookup", "status": "refused", "display": DC_REFUSED})


class TestPersistedTopic(UpdateCase):
    def fresh(self):
        """A new service = what a new lookup-server process sees (same state dir, empty in-process state)."""
        return self.service(dc={"consultant_name": "QQ"})

    def test_survives_a_fresh_process_and_is_isolated(self):
        self.assertEqual(self.fresh().lookup("is quillcell submitted?", "admin", KEY_A)["status"], "found")
        self.assertEqual(self.fresh().lookup("artificial grass", "admin", KEY_B)["status"], "found")
        a = self.fresh().lookup("any update?", "admin", KEY_A)
        b = self.fresh().lookup("any update?", "admin", KEY_B)
        self.assertIn("SD-GEO-AA-BB-0001", a["display"])
        self.assertNotIn("MAT-ZLA", a["display"])
        self.assertIn("MAT-ZLA-AA-BB-0007", b["display"])
        self.assertNotIn("SD-GEO", b["display"])
        self.assertEqual(self.fresh().lookup("any update?", "admin", "c" * 32)["status"], "ambiguous")
        self.assertEqual(self.fresh().lookup("any update?", "admin", "")["status"], "ambiguous")

    def test_expires_after_30_minutes(self):
        self.fresh().lookup("quillcell", "admin", KEY_A)
        self.clock.t += 29 * 60
        self.assertEqual(self.fresh().lookup("any update?", "admin", KEY_A)["status"], "found")
        self.clock.t += 31 * 60
        self.assertEqual(self.fresh().lookup("any update?", "admin", KEY_A)["status"], "ambiguous")

    def test_file_keeps_last_topic_only_and_drops_expired(self):
        path = self.tmp / "state" / "t.json"
        mem = FileTopicMemory(path, 1800, clock=self.clock)
        mem.remember(KEY_A, "quillcell")
        mem.remember(KEY_A, "artificial grass")
        self.clock.t += 1000
        mem.remember(KEY_B, "irrigation")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))[KEY_A][0], "artificial grass")
        self.clock.t += 1000
        mem.remember(KEY_B, "irrigation valve")
        self.assertEqual(sorted(json.loads(path.read_text(encoding="utf-8"))), [KEY_B])
        path.write_text("not json", encoding="utf-8")
        self.assertIsNone(mem.recall(KEY_B))

    def test_server_takes_the_key_from_the_environment_only(self):
        old = os.environ.pop(SENDER_ENV, None)
        try:
            os.environ[SENDER_ENV] = KEY_A
            core = LookupCore(self.tmp / "out", role="admin", dc_service=self.svc)
            self.assertEqual(core.sender_key, KEY_A)
            call(core, "dc_lookup", {"query": "quillcell"})
            res = payload(call(LookupCore(self.tmp / "out", role="admin", dc_service=self.fresh()), "dc_lookup",
                               {"query": "any update?", "sender": KEY_B}))
            self.assertIn("SD-GEO-AA-BB-0001", res["display"])           # an argument cannot pick a sender
            for bad in ("000000000001@s.whatsapp.net", "A" * 32, "a" * 31, "../x"):
                os.environ[SENDER_ENV] = bad
                self.assertEqual(LookupCore(self.tmp / "out", role="admin", dc_service=self.svc).sender_key, "")
        finally:
            os.environ.pop(SENDER_ENV, None)
            if old is not None:
                os.environ[SENDER_ENV] = old


class TestResponderSenderKey(ZevbotTestCase):
    def run_one(self, sender):
        runner = FakeRunner((0, stream_out("ok")))
        r = Responder(self.cfg(roles={OWNER: "admin", SECOND: "dc"}, default_role="viewer"),
                      history=History(self.tmp / "sessions"), runner=runner,
                      auth_check=lambda c, e: dict(GOOD_AUTH), claude_path="claude-fake", clock=self.clock,
                      mcp_config=self.tmp / "mcp.json")
        self.assertEqual(r.answer(sender, "any update?").status, "ok")
        mcp = json.loads((self.tmp / "mcp.json").read_text(encoding="utf-8"))
        return runner.calls[0]["env"][SENDER_ENV], mcp["mcpServers"]["zevbot"]["env"][SENDER_ENV]

    def test_keyed_hash_per_sender(self):
        a_env, a_mcp = self.run_one(OWNER)
        b_env, _ = self.run_one(SECOND)
        self.assertEqual(a_env, a_mcp)
        self.assertRegex(a_env, r"^[0-9a-f]{32}$")
        self.assertNotEqual(a_env, b_env)
        self.assertEqual(self.run_one(OWNER)[0], a_env)                  # stable for the same sender
        for jid in (OWNER, SECOND):
            self.assertNotIn(jid.split("@")[0], a_env + b_env)


class TestIndexCache(DCCase):
    def ml(self, path=None, cache=None):
        return MasterLogs(path or self.wb, 600, clock=self.clock, tmp_dir=str(self.copies),
                          cache_path=cache or self.tmp / "state" / "sessions" / "dc_index.json")

    def test_second_process_uses_cache_until_the_workbook_changes(self):
        first = self.ml()
        rows = first.rows()
        self.assertEqual((first.reads, first.cache_hits), (1, 0))
        second = self.ml()
        self.assertEqual(second.rows(), rows)
        self.assertEqual((second.reads, second.cache_hits), (0, 1))
        st = os.stat(self.wb)
        os.utime(self.wb, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))      # mtime changed
        third = self.ml()
        third.rows()
        self.assertEqual((third.reads, third.cache_hits), (1, 0))
        make_workbook(self.wb, rows=[("ZZ-TEST-SD-NEW-AA-BB-0001", "0", "New synthetic item", "", "", "")])
        os.utime(self.wb, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))      # same mtime, new size
        fourth = self.ml()
        self.assertEqual([r["ref_key"] for r in fourth.rows()], ["SD-NEW-0001"])
        self.assertEqual(fourth.reads, 1)
        self.assertEqual(list(self.copies.iterdir()), [])                   # temp copies still removed

    def test_other_workbook_or_bad_cache_is_a_miss(self):
        self.ml().rows()
        other = make_workbook(self.tmp / "other.xlsx")
        os.utime(other, ns=(os.stat(self.wb).st_atime_ns, os.stat(self.wb).st_mtime_ns))
        ml = self.ml(path=other)
        ml.rows()
        self.assertEqual(ml.reads, 1)
        (self.tmp / "state" / "sessions" / "dc_index.json").write_text("{broken", encoding="utf-8")
        ml = self.ml()
        self.assertTrue(ml.rows())
        self.assertEqual(ml.reads, 1)

    def test_service_answers_from_cache(self):
        self.assertEqual(self.ask("quillcell")["status"], "found")
        svc = self.service()
        self.assertEqual(svc.lookup("quillcell", "admin", "s2")["status"], "found")
        self.assertEqual((svc.master.reads, svc.master.cache_hits), (0, 1))

    def test_cache_and_topics_live_only_in_the_gitignored_folder(self):
        svc = DCService({})
        self.assertEqual(svc.master.cache_path.parent, SESSIONS)
        self.assertEqual(svc.memory.path.parent, SESSIONS)
        ignored = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".sessions/", ignored)
        self.assertEqual(SESSIONS.name, ".sessions")


if __name__ == "__main__":
    unittest.main()
