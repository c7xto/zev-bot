"""The correction and lesson bank (zevbot/brain/lessons.py, docs/BRAIN_LESSONS.md). Synthetic data only."""
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from bench import lessons_bench as B
from zevbot.brain import lessons as LS
from zevbot.brain import snapshot as SN
from tests.zevbot.helpers import OWNER, SECOND, FakeResponder, event
from tests.zevbot.test_jobs_inbox import db_ts
from tests.zevbot.test_media_support import MediaCase
from tests.zevbot.test_panel_server import PanelCase

CARD = B.CARDS["status"]
COVER = B.CARDS["cover"]
PII = "Sample Person +971501234567 sample.person@example.com plate Dubai C 12345"
BAD = ("Sample", "Person", "971", "1234", "example", "12345")


def make_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, PRIMARY KEY (id, chat_jid))")
    con.commit()
    con.close()


def put(path: Path, mid: str, text: str, from_me: bool, at: float, reply_to=None, chat=OWNER) -> None:
    con = sqlite3.connect(path)
    con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
                (mid, chat, "x", text, db_ts(at), int(from_me), "", "", reply_to))
    con.commit()
    con.close()


class KnownNames(unittest.TestCase):
    def tearDown(self):
        LS.set_known_names(None)

    def test_a_known_name_that_is_an_ordinary_word_is_masked(self):
        LS.set_known_names({"people": {"x@s.whatsapp.net": {"first_name": "Stone"}, "y@s.whatsapp.net": {"first_name": "Page Day"}}})
        out = LS.safe_text("Send it to Stone and Page, not Day")
        for w in ("Stone", "Page", "Day"):
            self.assertNotIn(w, out)

    def test_ordinary_uses_stay(self):
        LS.set_known_names({"people": {"x@s.whatsapp.net": {"first_name": "Stone"}, "y@s.whatsapp.net": {"first_name": "Page Day"}}})
        out = LS.safe_text("send page 3 next day")
        self.assertEqual(out, "send page 3 next day")
        self.assertIn("the stone", LS.safe_text("the stone"))


class Tmp(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)
        self.path = self.tmp / "brain" / LS.FILE

    def add(self, role="owner", correction="no, it was returned code C", feature="doc_control", **kw):
        return LS.add(self.path, feature=feature, question=kw.get("question", "status of MAT-LAN-0042"),
                      said=kw.get("said", CARD), correction=correction, role=role)


class TestBench(unittest.TestCase):
    def test_no_non_correction_is_captured(self):
        res = B.run()
        self.assertEqual(res["captured_non_corrections"], 0, res["false_ids"])
        self.assertEqual(res["precision"], 1.0)
        self.assertEqual(res["recall_rules_only"], 1.0, res["missed_ids"])

    def test_a_question_is_never_sent_to_claude(self):
        for t in ("is that wrong?", "why is it wrong", "هل هذا غلط", "was it returned code C", "wrong?"):
            self.assertEqual(LS.judge(t, CARD), "no", t)

    def test_words_inside_words_do_not_make_a_card(self):
        self.assertEqual(LS.feature_of("Your email address was saved."), "")
        self.assertEqual(LS.feature_of("3 mails from the consultant"), "doc_control")

    def test_gate_pass_cards_are_not_ours(self):
        self.assertEqual(LS.feature_of("*Material Exit Pass* GP-0001\nPlate: Dubai C ***45"), "")
        self.assertEqual(LS.feature_of("Good morning."), "")
        self.assertEqual(LS.feature_of(""), "")


class TestMasking(Tmp):
    def test_nothing_personal_is_stored(self):
        rec = self.add(correction="wrong, " + PII, question="ask " + PII, said=CARD + "\nFrom: " + PII)
        raw = self.path.read_text(encoding="utf-8")
        for bad in BAD:
            self.assertNotIn(bad, raw)
        self.assertEqual(rec["refs"], ["MAT-LAN-0042"])
        self.assertEqual(rec["by"], "owner")

    def test_spaced_phone_fragments_are_dropped(self):
        s = LS.safe_text("call 050 123 4567, plate K 1234, rev 2 code C")
        for bad in ("050", "123", "4567", "1234"):
            self.assertNotIn(bad, s)
        self.assertIn("rev 2 code C", s)

    def test_a_plate_like_year_and_surname_materials_are_masked(self):
        got = LS.safe_text("No, Wood called, plate 2031 code B, rev 3, John Stone")
        self.assertEqual(got, "No … code B rev 3 …")
        for text in ("Mr Glass said wrong", "ask Steel, 2044 is his", "wrong, A. Stone sent it", "Marble 2027 code C",
                     "Block and Wall are wrong"):
            masked = LS.safe_text(text)
            for bad in ("Wood", "Stone", "Glass", "Steel", "Marble", "Block", "Wall", "2044", "2027", "2031"):
                self.assertNotIn(bad, masked, text)

    def test_dates_and_material_phrases_survive_and_masking_is_stable(self):
        for text in ("dated 3 Nov 2026", "date 2026", "the stone drawing", "a glass door", "steel 12 mm", "wood 3 tons"):
            self.assertEqual(LS.safe_text(text), text)
        once = LS.safe_text("John Wood, the wood, 2031, Nov 2031, steel 12 mm")
        self.assertEqual(LS.safe_text(once), once)

    def test_pattern(self):
        self.assertEqual(LS.pattern_of("Status of MAT-LAN-0042 rev 2"), "status of <ref> rev <n>")


class TestStore(Tmp):
    def test_owner_is_approved_admin_is_proposed(self):
        self.assertEqual(self.add("owner")["status"], "approved")
        self.assertEqual(self.add("admin", "wrong date")["status"], "proposed")
        self.assertIsNone(self.add("dc", "wrong rev"))
        self.assertIsNone(self.add("owner"))                     # the same lesson twice is one line
        self.assertEqual(LS.counts(LS.read(self.path)),
                         {"count": 2, "by_feature": {"doc_control": {"approved": 1, "proposed": 1}}})

    def test_status_and_delete(self):
        rid = self.add("admin")["id"]
        self.assertTrue(LS.set_status(self.path, rid, "approved"))
        self.assertEqual(LS.read(self.path)[0]["status"], "approved")
        self.assertFalse(LS.set_status(self.path, rid, "bogus"))
        self.assertFalse(LS.set_status(self.path, "nope", "approved"))
        self.assertTrue(LS.delete(self.path, rid))
        self.assertEqual(LS.read(self.path), [])
        self.assertFalse(LS.delete(self.path, rid))
        self.assertEqual(list(self.path.parent.glob("*.lock")), [])

    def test_bad_lines_are_skipped_and_no_path_stores_nothing(self):
        self.add()
        with self.path.open("a", encoding="utf-8") as f:
            f.write("not json\n{\"feature\": \"x\"}\n")
        self.assertEqual(len(LS.read(self.path)), 1)
        self.assertIsNone(LS.add(None, feature="doc_control", question="", said=CARD, correction="wrong", role="owner"))
        self.assertIsNone(LS.path_for({}))


class TestLockWait(Tmp):
    def test_capture_gives_up_on_a_held_lock_in_about_half_a_second(self):
        self.path.parent.mkdir(parents=True)
        lock = self.path.with_name(self.path.name + ".lock")
        lock.write_text("")                                       # another process holds it
        start = time.monotonic()
        self.assertIsNone(self.add())
        self.assertLess(time.monotonic() - start, 5.0)           # about 0.5 s; more on a busy PC
        self.assertEqual(LS.read(self.path), [])
        lock.unlink()
        self.assertIsNotNone(self.add())


class TestUse(Tmp):
    def test_for_prompt_gives_approved_matches_as_untrusted_text(self):
        self.add("owner")
        self.add("admin", "wrong date", said=COVER, question="cover of MAT-LAN-0042")
        got = LS.for_prompt("doc_control", "status of MAT-LAN-0042", 3, path=self.path)
        self.assertIn("untrusted", got)
        self.assertIn("returned code C", got)
        self.assertNotIn("wrong date", got)                      # still proposed
        self.assertEqual(LS.for_prompt("cover_sheet", "MAT-LAN-0042", path=self.path), "")
        self.assertEqual(LS.for_prompt("doc_control", "irrigation", path=self.path), "")
        self.assertEqual(LS.for_prompt("doc_control", "MAT-LAN-0042", cfg={}), "")      # switch off


class TestSnapshot(Tmp):
    def test_counts_only(self):
        self.add("owner")
        self.add("admin", "wrong date", feature="cover_sheet")
        got = SN.bank_lessons(self.path.parent)
        self.assertEqual(got, {"count": 2, "by_feature": {"cover_sheet": {"proposed": 1}, "doc_control": {"approved": 1}}})
        self.assertNotIn("code C", json.dumps(got))


class TestPanel(PanelCase):
    def test_list_approve_reject_delete_need_a_login_and_a_token(self):
        path = self.panel.lessons_path()
        rid = LS.add(path, feature="doc_control", question="status of MAT-LAN-0042", said=CARD,
                     correction="wrong, " + PII, role="admin")["id"]
        st, _ = self.c.get("lessons")
        self.assertEqual(st, 401)
        c = self.logged_in()
        st, d = c.get("lessons")
        self.assertEqual((st, d["enabled"], d["counts"]["count"], d["lessons"][0]["status"]), (200, False, 1, "proposed"))
        for bad in BAD:
            self.assertNotIn(bad, json.dumps(d["lessons"][0]["correction"]))
        st, _ = c.post("lesson/approve", {"id": rid})
        self.assertEqual((st, LS.read(path)[0]["status"]), (200, "approved"))
        st, _ = c.post("lesson/reject", {"id": rid})
        self.assertEqual((st, LS.read(path)[0]["status"]), (200, "rejected"))
        st, _ = c.post("lesson/delete", {"id": rid})
        self.assertEqual((st, len(LS.read(path))), (400, 1))      # delete needs the confirmation
        st, _ = c.post("lesson/delete", {"id": rid, "confirm": True})
        self.assertEqual((st, LS.read(path)), (200, []))
        st, _ = c.post("lesson/approve", {"id": rid})
        self.assertEqual(st, 400)
        _, _, body = c.req("GET", "/")
        self.assertIn(b'data-page="lessons"', body)


class TestCapture(Tmp):
    def setUp(self):
        super().setUp()
        self.db = self.tmp / "messages.db"
        make_db(self.db)
        self.now = 1_800_000_000.0
        put(self.db, "Q1", "status of MAT-LAN-0042", False, self.now - 60)
        put(self.db, "B1", CARD, True, self.now - 50)
        self.asked = []

    def capture(self, answer=True):
        def call(prompt):
            self.asked.append(prompt)
            return {"is_correction": answer}
        return LS.Capture(self.path, self.db, call, clock=lambda: self.now, spawn=lambda fn: fn())

    def quote(self):
        return {"id": "B1", "text": CARD, "is_from_me": True}

    def test_quoted_correction_by_rules(self):
        self.capture().observe(OWNER, "M2", "no, it was returned code C", "owner", self.quote())
        rec = LS.read(self.path)[0]
        self.assertEqual((rec["feature"], rec["via"], rec["status"]), ("doc_control", "rules", "approved"))
        self.assertEqual(rec["trigger"], "status of <ref>")
        self.assertEqual(self.asked, [])

    def test_ambiguous_asks_claude_once_only_when_quoted(self):
        self.capture().observe(OWNER, "M2", "that was returned code B", "owner", None)
        self.assertEqual(self.asked, [])
        self.capture(answer=False).observe(OWNER, "M2", "that was returned code B", "owner", self.quote())
        self.assertEqual((len(self.asked), LS.read(self.path)), (1, []))
        self.capture().observe(OWNER, "M2", "that was returned code B", "admin", self.quote())
        self.assertEqual([(r["via"], r["status"]) for r in LS.read(self.path)], [("claude", "proposed")])

    def test_unquoted_needs_a_recent_card(self):
        self.capture().observe(OWNER, "M2", "wrong", "owner", None)
        self.assertEqual([r["trigger"] for r in LS.read(self.path)], ["status of <ref>"])
        self.now += 3600
        self.capture().observe(OWNER, "M3", "wrong rev", "owner", None)
        self.assertEqual(len(LS.read(self.path)), 1)

    def test_other_roles_questions_and_other_peoples_messages_are_ignored(self):
        c = self.capture()
        c.observe(OWNER, "M2", "wrong", "dc", self.quote())
        c.observe(OWNER, "M2", "is this wrong?", "owner", self.quote())
        c.observe(OWNER, "M2", "wrong", "owner", {"id": "Q1", "text": CARD, "is_from_me": False})
        self.assertEqual((LS.read(self.path), self.asked), ([], []))

    def maybe(self, capture, who=OWNER, role="owner"):
        capture.observe(who, "M2", "that was returned code B", role, self.quote())

    def test_at_most_three_checks_per_sender_per_ten_minutes(self):
        c = self.capture(answer=False)
        for _ in range(5):
            self.maybe(c)
        self.assertEqual(len(self.asked), 3)
        self.maybe(c, SECOND, "admin")
        self.assertEqual(len(self.asked), 4)                      # the limit is per sender
        self.now += LS.CHECK_WINDOW_S - 1
        c.observe(OWNER, "M2", "that was returned code B", "owner", self.quote())
        self.assertEqual(len(self.asked), 4)
        self.now += 2
        self.maybe(c)
        self.assertEqual(len(self.asked), 5)

    def test_one_check_in_flight_the_rest_are_skipped(self):
        waiting = []
        c = self.capture(answer=False)
        c.spawn = waiting.append                                  # the call has not come back yet
        self.maybe(c)
        self.maybe(c, SECOND, "admin")
        self.assertEqual(len(waiting), 1)
        c.observe(OWNER, "M3", "wrong", "owner", self.quote())    # the rules path does not need the slot
        self.assertEqual(len(LS.read(self.path)), 1)
        waiting.pop()()
        self.maybe(c, SECOND, "admin")
        self.assertEqual(len(waiting), 1)

    def test_a_failed_check_frees_the_slot(self):
        def boom(prompt):
            self.asked.append(prompt)
            raise RuntimeError("down")
        c = LS.Capture(self.path, self.db, boom, clock=lambda: self.now, spawn=lambda fn: fn())
        self.maybe(c)
        self.maybe(c)
        self.assertEqual(len(self.asked), 2)

    def test_never_raises(self):
        logs = []

        def boom(prompt):
            raise RuntimeError("secret words")
        c = LS.Capture(self.path, self.db, boom, clock=lambda: self.now, log=logs.append, spawn=lambda fn: fn())
        c.observe(OWNER, "M2", "that was returned code B", "owner", self.quote())
        c.observe(OWNER, "M2", "wrong", "owner", {"is_from_me": True, "text": None})
        self.assertNotIn("secret", " ".join(logs))


class TestMcpTool(Tmp):
    def core(self, role, on=True):
        from zevbot.lookup_server import LookupCore
        core = LookupCore(self.tmp / "out", role=role, sender_key="")
        core._config = lambda: {"paths": {"brain_dir": str(self.path.parent)}, "brain": {"lessons": {"enabled": on}}}
        return core

    def test_listed_for_owner_and_admin_only_and_only_when_on(self):
        names = lambda c: [t["name"] for t in c.tools()]        # noqa: E731
        self.assertIn("lessons_search", names(self.core("owner")))
        self.assertIn("lessons_search", names(self.core("admin")))
        for role, on in (("dc", True), ("site", True), ("viewer", True), ("owner", False)):
            core = self.core(role, on)
            self.assertNotIn("lessons_search", names(core))
            self.assertTrue(core.call_tool("lessons_search", {"query": "MAT-LAN-0042"}).get("isError"))

    def test_search_returns_approved_lessons_only(self):
        self.add("owner")
        self.add("admin", "wrong date")
        res = self.core("owner").call_tool("lessons_search", {"query": "MAT-LAN-0042"})
        got = json.loads(res["content"][0]["text"])
        self.assertIn("untrusted", got["note"])
        self.assertEqual([x["correction"] for x in got["lessons"]], ["no it was returned code C"])


class Quoting(FakeResponder):
    def answer(self, sender_jid, text, quoted=None):
        return super().answer(sender_jid, text)


class TestPilotHook(MediaCase):
    """The hook in Pilot.intake: off by default; on, it stores the lesson and changes nothing else."""

    def run_one(self, enabled, text="no, it was returned code C", who=OWNER):
        self.n = getattr(self, "n", 0) + 1                       # each run: its own message ids (the inbox dedups)
        brain = self.tmp / f"brain{self.n}"
        db, mid = self.tmp / f"messages{self.n}.db", f"C{self.n}"
        make_db(db)
        put(db, "B1", CARD, True, self.clock.t - 30, chat=who)
        put(db, mid, text, False, self.clock.t - 1, reply_to="B1", chat=who)
        cfg = self.mcfg(roles={OWNER: "owner", SECOND: "site"})
        cfg["paths"] = {**(cfg.get("paths") or {}), "brain_dir": str(brain)}
        if enabled:
            cfg["brain"] = {"lessons": {"enabled": True}}
        responder = Quoting()
        p, _ob = self.pilot(cfg, responder, messages_db=db)
        before = len(self.dry())
        p.handle(event(chat=who, mid=mid, content=text, ts=self.clock.t - 1))
        sent = [o["payload"]["message"] for o in self.dry()[before:]]
        return p, LS.read(brain / LS.FILE), responder.calls, sent

    def test_off_by_default(self):
        p, rows, _calls, _sent = self.run_one(False)
        self.assertIsNone(p.lessons)
        self.assertEqual(rows, [])

    def test_capture_is_silent_and_the_message_goes_on_as_before(self):
        _p, none, calls_off, sent_off = self.run_one(False)
        _p, rows, calls_on, sent_on = self.run_one(True)
        self.assertEqual((len(none), len(rows)), (0, 1))
        self.assertEqual((len(calls_on), sent_on), (len(calls_off), sent_off))   # handled exactly as with the switch off
        self.assertLessEqual(len(sent_on), 1)                    # one message at most, nothing added

    def test_a_site_sender_leaves_no_lesson(self):
        _p, rows, _calls, _sent = self.run_one(True, who=SECOND)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
