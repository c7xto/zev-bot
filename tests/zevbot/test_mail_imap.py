"""The IMAP mail connector (zevbot/connectors/mail_imap.py) on a FAKE server: synthetic messages, example.com addresses,
no network. The fake records every command, so the read-only promise is pinned (EXAMINE only, BODY.PEEK only).
"""
from __future__ import annotations

import base64
import datetime as _dt
import email.message
import email.utils
import imaplib
import io
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from zevbot import mailfiles as MF
from zevbot.connectors import mail_imap as M
from zevbot.dc import autosync as AS
from zevbot.dc.gmail import GmailIndex

PASSWORD = "pw-synthetic-7731"
NOW = _dt.datetime(2026, 11, 20, 12, 0, tzinfo=_dt.timezone.utc)
PDF = b"%PDF-1.4\n" + b"x" * 300
XLSX = b"PK\x03\x04" + b"y" * 200


def _sexp(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class Msg:
    """One stored message: raw bytes, flags, and the BODYSTRUCTURE a real server would give for it."""

    def __init__(self, subject, sender="Ana Lee <ana@example.com>", to="Bo Kim <bo@example.org>", day=10, body="Hello there",
                 attachments=(), msgid=None, references="", flags=(), date=None):
        m = email.message.EmailMessage()
        m["Subject"], m["From"], m["To"] = subject, sender, to
        m["Date"] = date or email.utils.format_datetime(_dt.datetime(2026, 11, day, 9, 0, tzinfo=_dt.timezone.utc))
        m["Message-ID"] = msgid or f"<{abs(hash((subject, day)))}@example.com>"
        if references:
            m["References"] = references
        m.set_content(body)
        self.atts = []
        for name, data in attachments:
            m.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
        self.raw = m.as_bytes()
        self.flags = set(flags)
        self.msg = m
        self.parts = {}
        self.structure = self._structure(m)

    def _structure(self, m) -> str:
        if not m.is_multipart():
            return self._leaf(m, "1")
        kids = [self._leaf(p, str(i)) for i, p in enumerate(m.iter_parts(), 1)]
        return "(" + "".join(kids) + ' "mixed" ("boundary" "b1") NIL NIL NIL)'

    def _leaf(self, p, num: str) -> str:
        enc = p.get("Content-Transfer-Encoding", "7bit")
        payload = p.get_payload()
        self.parts[num] = payload.encode("ascii", "replace")
        name = p.get_filename()
        typ, sub = p.get_content_type().split("/")
        if name:
            return (f'({_sexp(typ)} {_sexp(sub)} ({_sexp("name")} {_sexp(name)}) NIL NIL {_sexp(enc)} {len(payload)} NIL '
                    f'({_sexp("attachment")} ({_sexp("filename")} {_sexp(name)})) NIL NIL)')
        return f'("text" "plain" ("charset" "utf-8") NIL NIL {_sexp(enc)} {len(payload)} 3 NIL NIL NIL NIL)'


class FakeServer:
    def __init__(self, password=PASSWORD):
        self.password = password
        self.boxes: dict[str, dict] = {"INBOX": {"uv": 111, "msgs": {}}}
        self.log: list = []
        self.connections = 0
        self.fail_fetch_for: set = set()

    def add(self, folder, msg, uid=None):
        box = self.boxes.setdefault(folder, {"uv": 111, "msgs": {}})
        uid = uid or (max(box["msgs"], default=0) + 1)
        box["msgs"][uid] = msg
        return uid

    def renumber(self, folder, new_uv):
        """UIDVALIDITY change: the same messages, new UIDs starting high."""
        box = self.boxes[folder]
        old = [box["msgs"][u] for u in sorted(box["msgs"])]
        box["uv"], box["msgs"] = new_uv, {1000 + i: m for i, m in enumerate(old, 1)}

    def factory(self, host, port, timeout=None):
        self.connections += 1
        self.log.append(("connect", host, port))
        return FakeConn(self)


class FakeConn:
    """Only the commands the connector may use exist: anything else (store, copy, expunge, delete, append) is an
    AttributeError, so a write can never pass silently."""

    def __init__(self, server):
        self.s = server
        self.box = None

    def login(self, user, password):
        self.s.log.append(("login", user))
        if password != self.s.password:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] bad credentials")
        return "OK", [b"ok"]

    def logout(self):
        self.s.log.append(("logout",))
        return "BYE", [b""]

    def select(self, mailbox, readonly=False):
        self.s.log.append(("select", mailbox, readonly))
        name = mailbox.strip('"')
        if name not in self.s.boxes:
            return "NO", [b"no such folder"]
        self.box = self.s.boxes[name]
        return "OK", [str(len(self.box["msgs"])).encode()]

    def response(self, name):
        if name == "UIDVALIDITY":
            return name, [str(self.box["uv"]).encode()]
        if name == "UIDNEXT":
            return name, [str(max(self.box["msgs"], default=0) + 1).encode()]
        return name, [None]

    def uid(self, cmd, *args):
        self.s.log.append(("uid", cmd, args))
        msgs = self.box["msgs"]
        if cmd == "SEARCH":
            crit = args[1:]
            if crit[0] == "SINCE":
                since = _dt.datetime.strptime(crit[1], "%d-%b-%Y").replace(tzinfo=_dt.timezone.utc)
                hit = [u for u, m in msgs.items() if email.utils.parsedate_to_datetime(m.msg["Date"]) >= since]
            elif crit[0] == "UID":
                lo = int(crit[1].split(":")[0])
                hit = [u for u in msgs if u >= lo] or ([max(msgs)] if msgs else [])      # the "n:*" quirk
            elif crit[0] == "HEADER":
                hit = [u for u, m in msgs.items() if crit[2].strip('"') in m.msg["Message-ID"]]
            else:
                hit = []
            return "OK", [" ".join(map(str, sorted(hit))).encode()]
        if cmd == "FETCH":
            uid, items = int(args[0]), args[1]
            if uid in self.s.fail_fetch_for:
                return "NO", [b"server busy"]
            m = msgs.get(uid)
            if m is None:
                return "OK", [None]
            assert "BODY[" not in items and "RFC822" not in items, "a fetch must never set Seen"
            if "HEADER.FIELDS" in items:
                head, _, text = m.raw.partition(b"\r\n\r\n")
                if not _:
                    head, _, text = m.raw.partition(b"\n\n")
                text = text[:M.TEXT_BYTES]
                return "OK", [(f"1 (UID {uid} BODYSTRUCTURE {m.structure} FLAGS ({' '.join(sorted(m.flags))}) "
                               f'INTERNALDATE "10-Nov-2026 09:00:00 +0000" '
                               f"BODY[HEADER.FIELDS (DATE FROM)] {{{len(head)}}}".encode(), head + b"\r\n\r\n"),
                              (b" BODY[TEXT]<0> {%d}" % len(text), text), b")"]
            if items.startswith("(BODYSTRUCTURE"):
                return "OK", [f"1 (UID {uid} BODYSTRUCTURE {m.structure})".encode()]
            part = re.search(r"BODY\.PEEK\[([\d.]+)\]", items).group(1)
            data = m.parts[part]
            return "OK", [(f"1 (UID {uid} BODY[{part}] {{{len(data)}}}".encode(), data), b")"]
        raise AssertionError(cmd)


def cfg_for(tmp: Path, **imap) -> dict:
    return {"paths": {"gmail_index": str(tmp / "state" / "gmail_index.sqlite")},
            "mail": {"connector": "imap", "imap": {"host": "imap.example.com", "username": "bo@example.org",
                                                   "gap_s": 0, **imap}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="imap-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.srv = FakeServer()
        self.env = {"ZEVBOT_IMAP_PASSWORD": PASSWORD}
        self.cfg_path = self.tmp / "config.json"

    def run_sync(self, cfg=None, **kw):
        cfg = cfg or cfg_for(self.tmp)
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        calls = []

        def runner(cmd, **k):
            calls.append(cmd)
            return subprocess.run(cmd, **k)
        code, lines = M.sync_round(cfg, str(self.cfg_path), factory=self.srv.factory, runner=runner,
                                   clock=lambda: NOW.timestamp(), sleep=lambda s: None, env=self.env, **kw)
        self.calls = calls
        return code, lines

    def index(self):
        return GmailIndex(self.tmp / "state" / "gmail_index.sqlite")

    def rows(self):
        con = sqlite3.connect(self.tmp / "state" / "gmail_index.sqlite")
        try:
            return con.execute("select message_id, subject, from_domain, thread_id from gmail order by date").fetchall()
        finally:
            con.close()


class TestSync(Base):
    def test_first_sync_indexes_messages_into_the_gmail_index(self):
        self.srv.add("INBOX", Msg("WIR-ARC-0001 Rev 00 submission", day=10))
        self.srv.add("INBOX", Msg("Re: WIR-ARC-0001 Rev 00 submission", sender="Bo Kim <bo@example.org>", day=11,
                                  references="<root@example.com>"))
        self.srv.add("INBOX", Msg("Draft in progress", flags=("\\Draft",)))
        self.srv.add("INBOX", Msg("A statement", day=12, attachments=[("boq.xlsx", XLSX)]))
        code, lines = self.run_sync()
        self.assertEqual(code, 0, lines)
        rows = self.rows()
        self.assertEqual(len(rows), 3)                                         # the draft is not indexed
        self.assertEqual({r[2] for r in rows}, {"example.com", "example.org"})
        self.assertTrue(all(re.fullmatch(r"[A-Za-z0-9_-]{6,64}", r[0]) and re.fullmatch(r"[A-Za-z0-9_-]{6,64}", r[3])
                            for r in rows))
        self.assertEqual(self.index().count(), 3)
        stats = lines[0]
        self.assertEqual((stats["fetched_messages"], stats["skipped_drafts"], stats["partial"]), (3, 1, False))
        self.assertFalse(list((self.tmp / "state" / "imap_raw").glob("*")))   # pages are not kept

    def test_snippet_comes_from_the_body_and_subject_is_decoded(self):
        self.srv.add("INBOX", Msg("Plain subject", body="The pump room slab is ready for inspection."))
        self.assertEqual(self.run_sync()[0], 0)
        con = sqlite3.connect(self.tmp / "state" / "gmail_index.sqlite")
        try:
            snip = con.execute("select snippet from gmail").fetchone()[0]
        finally:
            con.close()
        self.assertTrue(snip.startswith("The pump room slab"))

    def test_second_round_resumes_from_the_last_uid(self):
        for d in (10, 11, 12):
            self.srv.add("INBOX", Msg(f"first batch {d}", day=d))
        self.assertEqual(self.run_sync()[0], 0)
        self.srv.log.clear()
        self.srv.add("INBOX", Msg("second batch a", day=13))
        self.srv.add("INBOX", Msg("second batch b", day=14))
        code, lines = self.run_sync()
        self.assertEqual(code, 0)
        fetched = [a[0] for c, k, a in (x for x in self.srv.log if x[0] == "uid" and x[1] == "FETCH") if True]
        self.assertEqual(sorted(fetched), ["4", "5"])                          # never the first three again
        search = [a for c, k, a in (x for x in self.srv.log if x[0] == "uid" and x[1] == "SEARCH")]
        self.assertEqual(search[0][1:], ("UID", "4:*"))
        self.assertEqual(lines[0]["fetched_messages"], 2)
        self.assertEqual(self.index().count(), 5)

    def test_nothing_new_fetches_nothing_and_marks_the_check(self):
        self.srv.add("INBOX", Msg("only one"))
        self.assertEqual(self.run_sync()[0], 0)
        self.srv.log.clear()
        code, lines = self.run_sync()
        self.assertEqual(code, 0)
        self.assertFalse([x for x in self.srv.log if x[0] == "uid" and x[1] == "FETCH"])   # the "n:*" quirk returns uid 1
        self.assertEqual(self.index().count(), 1)

    def test_uidvalidity_change_rereads_without_duplicates(self):
        for d in (10, 11):
            self.srv.add("INBOX", Msg(f"kept message {d}", day=d))
        self.assertEqual(self.run_sync()[0], 0)
        self.srv.renumber("INBOX", 222)
        self.srv.log.clear()
        code, lines = self.run_sync()
        self.assertEqual(code, 0)
        self.assertEqual(lines[0]["uidvalidity_resets"], 1)
        self.assertEqual(lines[0]["fetched_messages"], 2)                      # re-read from the since window
        self.assertEqual(self.index().count(), 2)                              # same Message-ID = same index row
        st = M.State(self.tmp / "state" / "imap_state.sqlite")
        self.assertEqual(st.folder("INBOX"), ("222", 1002))
        self.srv.add("INBOX", Msg("after the reset", day=15))
        self.srv.log.clear()
        self.assertEqual(self.run_sync()[0], 0)
        self.assertEqual([a[0] for c, k, a in (x for x in self.srv.log if x[0] == "uid" and x[1] == "FETCH")], ["1003"])

    def test_messages_older_than_since_days_are_not_read_first_time(self):
        self.srv.add("INBOX", Msg("ancient", date=email.utils.format_datetime(NOW - _dt.timedelta(days=400))))
        self.srv.add("INBOX", Msg("recent", date=email.utils.format_datetime(NOW - _dt.timedelta(days=3))))
        code, lines = self.run_sync(cfg_for(self.tmp, since_days=30))
        self.assertEqual((code, lines[0]["fetched_messages"]), (0, 1))

    def test_cap_makes_a_partial_round_that_holds_the_cursor_and_goes_on(self):
        for d in range(1, 6):
            self.srv.add("INBOX", Msg(f"burst {d}", day=d + 5))
        cfg = cfg_for(self.tmp, max_per_run=2)
        code, lines = self.run_sync(cfg)
        self.assertEqual(code, M.EXIT_PARTIAL)
        self.assertIn("--hold-cursor", self.calls[0])
        self.assertEqual(self.index().count(), 2)
        self.assertEqual(M.State(self.tmp / "state" / "imap_state.sqlite").folder("INBOX")[1], 2)
        self.assertEqual(self.run_sync(cfg)[0], M.EXIT_PARTIAL)
        code, _ = self.run_sync(cfg)
        self.assertEqual(code, 0)
        self.assertNotIn("--hold-cursor", self.calls[0])
        self.assertEqual(self.index().count(), 5)

    def test_gap_between_fetches_is_slept(self):
        for d in (1, 2, 3):
            self.srv.add("INBOX", Msg(f"paced {d}", day=d + 5))
        slept = []
        s = M.settings(cfg_for(self.tmp, gap_s=0.5))
        got = M.collect(s, PASSWORD, M.State(self.tmp / "st.sqlite"), self.srv.factory, lambda: NOW.timestamp(),
                        slept.append)
        self.assertEqual(slept, [0.5, 0.5, 0.5])
        self.assertEqual(len(got["records"]), 3)

    def test_failed_import_does_not_move_the_state(self):
        self.srv.add("INBOX", Msg("one"))
        cfg = cfg_for(self.tmp)
        code, _ = M.sync_round(cfg, None, factory=self.srv.factory, env=self.env, clock=lambda: NOW.timestamp(),
                               sleep=lambda s: None,
                               runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", ""))
        self.assertEqual(code, 1)
        self.assertIsNone(M.State(self.tmp / "state" / "imap_state.sqlite").folder("INBOX"))
        self.assertEqual(self.run_sync()[0], 0)                                # the next round still sees the message
        self.assertEqual(self.index().count(), 1)

    def test_several_folders_and_a_missing_folder(self):
        self.srv.add("INBOX", Msg("inbox mail", day=10))
        self.srv.add("Sent", Msg("sent mail", sender="Bo Kim <bo@example.org>", to="ana@example.com", day=11))
        code, lines = self.run_sync(cfg_for(self.tmp, folders=["INBOX", "Sent", "Nope"]))
        self.assertEqual(code, 0)
        self.assertEqual((lines[0]["folders"], lines[0]["folders_failed"], lines[0]["fetched_messages"]), (2, 1, 2))

    def test_a_fetch_that_fails_holds_here_and_retries(self):
        for d in (1, 2, 3):
            self.srv.add("INBOX", Msg(f"m {d}", day=d + 5))
        self.srv.fail_fetch_for = {2}
        code, lines = self.run_sync()
        self.assertEqual(code, M.EXIT_PARTIAL)
        self.assertEqual(self.index().count(), 1)
        self.srv.fail_fetch_for = set()
        self.assertEqual(self.run_sync()[0], 0)
        self.assertEqual(self.index().count(), 3)

    def test_a_mail_that_never_fetches_is_skipped_and_counted_after_three_rounds(self):
        for d in (1, 2, 3):
            self.srv.add("INBOX", Msg(f"m {d}", day=d + 5))
        self.srv.fail_fetch_for = {2}
        for _ in range(2):
            code, lines = self.run_sync()
            self.assertEqual((code, lines[0]["given_up"]), (M.EXIT_PARTIAL, 0))
        code, lines = self.run_sync()
        self.assertEqual((code, lines[0]["given_up"]), (0, 1))
        self.assertEqual(self.index().count(), 2)                       # the mails after it are read
        self.assertEqual(self.run_sync()[1][0]["given_up"], 0)          # and it is not tried again


    def test_a_server_fault_never_loses_a_good_mail(self):
        self.srv.add("INBOX", Msg("m 1", day=5))
        self.run_sync()
        for d in range(2, 8):
            self.srv.add("INBOX", Msg(f"m {d}", day=d + 5))
        self.srv.fail_fetch_for = set(range(1, 8))                     # NO to every fetch
        for _ in range(7):
            code, lines = self.run_sync()
            self.assertEqual((code, lines[0]["given_up"]), (M.EXIT_PARTIAL, 0))
        self.srv.fail_fetch_for = set()
        self.run_sync()
        self.assertEqual(self.index().count(), 7)

    def test_a_lone_bad_last_mail_is_given_up_after_an_earlier_one_still_reads(self):
        self.srv.add("INBOX", Msg("m 1", day=5))
        self.run_sync()
        self.srv.add("INBOX", Msg("m 2", day=6))
        self.srv.fail_fetch_for = {2}
        self.assertEqual([self.run_sync()[1][0]["given_up"] for _ in range(3)], [0, 0, 1])


class TestReadOnly(Base):
    def test_only_read_commands_are_used_and_every_fetch_peeks(self):
        self.srv.add("INBOX", Msg("with file", attachments=[("a.pdf", PDF)]))
        self.assertEqual(self.run_sync()[0], 0)
        cmds = {x[0] for x in self.srv.log}
        self.assertLessEqual(cmds, {"connect", "login", "select", "uid", "logout"})
        self.assertTrue(all(x[2] is True for x in self.srv.log if x[0] == "select"))     # EXAMINE: read-only
        self.assertTrue(all(x[1] in ("SEARCH", "FETCH") for x in self.srv.log if x[0] == "uid"))
        self.assertTrue(all("BODY[" not in x[2][1] for x in self.srv.log if x[0] == "uid" and x[1] == "FETCH"))


class TestPassword(Base):
    def test_missing_password_is_a_clear_error_and_no_connection(self):
        self.env = {}
        code, lines = self.run_sync(keyring_mod=types.SimpleNamespace(get_password=lambda s, u: None))
        self.assertEqual((code, lines), (M.EXIT_NOT_SET_UP, [{"error": "imap_password_missing"}]))
        self.assertEqual(self.srv.connections, 0)

    def test_cli_prints_the_error_and_exits_12_without_a_traceback(self):
        self.cfg_path.write_text(json.dumps(cfg_for(self.tmp)), encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = M.main(["sync", "--config", str(self.cfg_path)], factory=self.srv.factory, env={},
                          keyring_mod=types.SimpleNamespace(get_password=lambda s, u: None))
        self.assertEqual(code, 12)
        self.assertEqual(json.loads(buf.getvalue()), {"error": "imap_password_missing"})

    def test_wrong_password_fails_by_code_and_never_echoes_it(self):
        self.env = {"ZEVBOT_IMAP_PASSWORD": "not-the-password-123"}
        self.srv.add("INBOX", Msg("x"))
        code, lines = self.run_sync()
        self.assertEqual((code, lines), (M.EXIT_FAILED, [{"error": "imap_login_failed"}]))
        self.assertNotIn("not-the-password-123", json.dumps(lines))

    def test_connection_error_is_a_code(self):
        def boom(host, port, timeout=None):
            raise OSError("Name or service not known")
        code, lines = M.sync_round(cfg_for(self.tmp), None, factory=boom, env=self.env)
        self.assertEqual((code, lines), (M.EXIT_FAILED, [{"error": "imap_connect_failed"}]))

    def test_password_sources_env_then_keyring_never_config(self):
        s = M.settings(cfg_for(self.tmp))
        kr = types.SimpleNamespace(get_password=lambda svc, user: "from-keyring" if (svc, user) == (
            "zevbot-imap", "bo@example.org") else None)
        self.assertEqual(M.get_password(s, {"ZEVBOT_IMAP_PASSWORD": "from-env"}, kr), "from-env")
        self.assertEqual(M.get_password(s, {}, kr), "from-keyring")
        cfg = cfg_for(self.tmp, password="in-config", password_env="MY_OWN_VAR")
        s2 = M.settings(cfg)
        self.assertNotIn("password", s2)                                        # a password key in config is ignored
        self.assertEqual(M.get_password(s2, {"MY_OWN_VAR": "custom"}, kr), "custom")
        self.assertIsNone(M.get_password(s2, {}, types.SimpleNamespace(get_password=lambda a, b: None)))

    def test_readiness_codes(self):
        base = cfg_for(self.tmp)
        kr = types.SimpleNamespace(get_password=lambda a, b: None)
        self.assertEqual(M.readiness({}, {}, kr), (False, "not_imap"))
        self.assertEqual(M.readiness(base, {}, kr), (False, "password_missing"))
        self.assertEqual(M.readiness(base, self.env, kr), (True, "ok"))
        self.assertEqual(M.readiness(cfg_for(self.tmp, host=""), self.env, kr), (False, "host_missing"))
        self.assertEqual(M.readiness(cfg_for(self.tmp, username=""), self.env, kr), (False, "username_missing"))

    def test_check_command_masks_the_user(self):
        self.srv.add("INBOX", Msg("x"))
        code, lines = M.check(cfg_for(self.tmp), factory=self.srv.factory, env=self.env)
        self.assertEqual(code, 0)
        self.assertEqual(lines[0]["user"], "b***@example.org")
        self.assertEqual(lines[0]["folders"], [{"folder": "INBOX", "ok": True, "messages": 1}])
        self.assertNotIn("bo@example.org", json.dumps(lines))

    def test_nothing_the_connector_prints_holds_an_address_or_subject(self):
        self.srv.add("INBOX", Msg("TOPSECRET subject", attachments=[("a.pdf", PDF)]))
        code, lines = self.run_sync()
        out = json.dumps(lines)
        for word in ("TOPSECRET", "ana@example.com", "bo@example.org", PASSWORD, "a.pdf"):
            self.assertNotIn(word, out)


class TestAttachments(Base):
    def setUp(self):
        super().setUp()
        self.cfg = cfg_for(self.tmp)
        self.srv.add("INBOX", Msg("Documents", day=10, attachments=[
            ("scope.pdf", PDF), ("boq.xlsx", XLSX), ("tool.exe", b"MZ" + b"z" * 50), ("fake.pdf", b"not a pdf at all"),
            ("huge.pdf", b"%PDF" + b"h" * 5000)]))
        self.srv.add("INBOX", Msg("No files", day=11))
        self.assertEqual(self.run_sync(self.cfg)[0], 0)

    def ids(self):
        con = sqlite3.connect(self.tmp / "state" / "gmail_index.sqlite")
        try:
            return {s: m for m, s in con.execute("select message_id, subject from gmail")}
        finally:
            con.close()

    def fetcher(self):
        return M.attachment_fetcher(self.cfg, factory=self.srv.factory, env=self.env)

    def test_page_records_list_the_attachments(self):
        recs = M.collect(M.settings(self.cfg), PASSWORD, M.State(self.tmp / "s2.sqlite"), self.srv.factory,
                         lambda: NOW.timestamp(), lambda s: None)["records"]
        names = [a["name"] for a in next(r for r in recs if r["subject"] == "Documents")["attachments"]]
        self.assertEqual(names, ["scope.pdf", "boq.xlsx", "tool.exe", "fake.pdf", "huge.pdf"])
        self.assertEqual(next(r for r in recs if r["subject"] == "No files")["attachments"], [])

    def test_fetch_downloads_allowed_files_and_says_why_others_are_skipped(self):
        mid = self.ids()["Documents"]
        got = self.fetcher()(mid, "tTHREAD1", 2000)
        self.assertFalse(got["failed"])
        self.assertEqual(dict(got["files"]), {"scope.pdf": PDF, "boq.xlsx": XLSX})
        self.assertEqual(dict(got["skipped"]), {"tool.exe": "type", "fake.pdf": "content", "huge.pdf": "size"})
        self.assertEqual(got["listed"], ["scope.pdf", "boq.xlsx", "tool.exe", "fake.pdf", "huge.pdf"])
        files, skipped, complete = MF.reconcile(got, 2000)                      # the pilot's own check agrees
        self.assertTrue(complete)
        self.assertEqual(len(files), 2)
        self.assertTrue(all(x[0] != "store" for x in self.srv.log))

    def test_a_message_without_files_is_an_empty_complete_answer(self):
        got = self.fetcher()(self.ids()["No files"], "tTHREAD1", 2000)
        self.assertEqual((got["files"], got["listed"], got["failed"], got["complete"]), ([], [], False, True))

    def test_fetch_after_uidvalidity_change_finds_the_message_by_message_id(self):
        mid = self.ids()["Documents"]
        self.srv.renumber("INBOX", 999)
        got = self.fetcher()(mid, "tTHREAD1", 2000)
        self.assertFalse(got["failed"])
        self.assertEqual(sorted(dict(got["files"])), ["boq.xlsx", "scope.pdf"])

    def test_unknown_id_missing_password_or_login_failure_is_failed_not_a_crash(self):
        mid = self.ids()["Documents"]
        self.assertTrue(self.fetcher()("zzzzzzzzzz", "tTHREAD1", 2000)["failed"])
        self.assertTrue(self.fetcher()("../../etc", "tTHREAD1", 2000)["failed"])
        nopw = M.attachment_fetcher(self.cfg, factory=self.srv.factory, env={},
                                    keyring_mod=types.SimpleNamespace(get_password=lambda a, b: None))
        self.assertTrue(nopw(mid, "tTHREAD1", 2000)["failed"])
        bad = M.attachment_fetcher(self.cfg, factory=self.srv.factory, env={"ZEVBOT_IMAP_PASSWORD": "wrong"})
        self.assertTrue(bad(mid, "tTHREAD1", 2000)["failed"])

    def test_cap_of_files_per_message(self):
        many = [(f"f{i}.pdf", PDF) for i in range(MF.FETCH_CAP + 2)]
        self.srv.add("INBOX", Msg("Many", day=12, attachments=many))
        self.assertEqual(self.run_sync(self.cfg)[0], 0)
        got = self.fetcher()(self.ids()["Many"], "tTHREAD1", 100000)
        self.assertEqual(len(got["files"]), MF.FETCH_CAP)
        self.assertEqual(sum(1 for _n, w in got["skipped"] if w == "limit"), 2)


class TestBodyStructure(unittest.TestCase):
    def test_parses_a_real_server_shape(self):
        bs = ('(("text" "plain" ("charset" "utf-8") NIL NIL "7bit" 120 4 NIL NIL NIL NIL)'
              '("application" "pdf" ("name" "Letter 01.pdf") NIL NIL "base64" 9000 NIL ("attachment" '
              '("filename" "Letter 01.pdf")) NIL NIL)'
              '(("text" "html" ("charset" "utf-8") NIL NIL "quoted-printable" 50 2 NIL NIL NIL NIL)'
              '("image" "png" ("name" "logo.png") "<c1>" NIL "base64" 400 NIL ("inline" ("filename" "logo.png")) NIL NIL) '
              '"related" ("boundary" "r1") NIL NIL NIL) "mixed" ("boundary" "b1") NIL NIL NIL)')
        parts = M.parse_parts(M._tokens(bs, 0)[0])
        self.assertEqual([(p["part"], p["name"], p["enc"]) for p in parts],
                         [("2", "Letter 01.pdf", "base64"), ("3.2", "logo.png", "base64")])
        self.assertEqual(M.decoded_size(parts[0]), 6750)

    def test_single_part_attachment_and_rfc2231_and_encoded_names(self):
        one = '("application" "pdf" NIL NIL NIL "base64" 100 NIL ("attachment" ("filename*" "UTF-8\'\'a%20b.pdf")) NIL NIL)'
        self.assertEqual([(p["part"], p["name"]) for p in M.parse_parts(M._tokens(one, 0)[0])], [("1", "a b.pdf")])
        enc = '("application" "pdf" ("name" "=?utf-8?B?cmVwb3J0LnBkZg==?=") NIL NIL "base64" 10 NIL NIL NIL NIL)'
        self.assertEqual(M.parse_parts(M._tokens(enc, 0)[0])[0]["name"], "report.pdf")
        plain = '("text" "plain" ("charset" "utf-8") NIL NIL "7bit" 10 1 NIL NIL NIL NIL)'
        self.assertEqual(M.parse_parts(M._tokens(plain, 0)[0]), [])

    def test_a_path_in_a_file_name_is_cut_to_the_name(self):
        one = '("application" "pdf" ("name" "..\\\\..\\\\evil.pdf") NIL NIL "base64" 10 NIL NIL NIL NIL)'
        self.assertEqual(M.parse_parts(M._tokens(one, 0)[0])[0]["name"], "evil.pdf")


class TestSelection(unittest.TestCase):
    """The owner's Gmail path stays exactly as it was unless mail.connector is "imap"."""

    def test_only_imap_selects_the_connector(self):
        for cfg in ({}, {"mail": {}}, {"mail": {"connector": "gmail"}}, {"mail": {"connector": ""}}, {"mail": "imap"},
                    {"mail": {"imap": {"host": "h"}}}):
            self.assertFalse(M.is_imap(cfg), cfg)
        self.assertTrue(M.is_imap({"mail": {"connector": "IMAP"}}))

    def test_autosync_runs_the_gmail_fetch_script_by_default_and_the_connector_for_imap(self):
        from tests.zevbot.test_dc_autosync import DUBAI, FakeRunner
        from tests.fixtures.dc_synthetic import make_gmail_index
        for mail_cfg, expect_gmail in (({}, True), ({"mail": {"connector": "gmail"}}, True),
                                       ({"mail": {"connector": "imap"}}, False)):
            tmp = Path(tempfile.mkdtemp(prefix="imap-round-"))
            self.addCleanup(shutil.rmtree, tmp, True)
            gi = make_gmail_index(tmp / "g.sqlite", "2026-11-13T18:00:00+04:00", [])
            cfg = {"paths": {"gmail_index": str(gi)}, "file_index": {"mail_attachments": True}, **mail_cfg}
            r = FakeRunner(gi)
            AS.run_round(cfg, tmp, _dt.datetime(2026, 11, 14, 10, 0, tzinfo=DUBAI), runner=r, python="python")
            fetch = r.calls[1]
            if expect_gmail:
                self.assertTrue(fetch[1].endswith("dc_gmail_fetch.py"), fetch)
                self.assertIn("--server", fetch)
                self.assertTrue(AS._attachments_wanted(cfg))
            else:
                self.assertEqual(fetch[1:4], ["-m", "zevbot.connectors.mail_imap", "sync"])
                self.assertNotIn("--server", fetch)
                self.assertFalse(AS._attachments_wanted(cfg))                  # the Gmail-only backfill is skipped
                self.assertFalse(any("dc_gmail_backfill" in " ".join(c) for c in r.calls))

    def test_mail_files_gate_and_fetcher(self):
        base = {"mail_files": {"enabled": True}, "paths": {"gmail_index": "x/gmail_index.sqlite"}}
        self.assertFalse(MF.settings(base)["gmail_fetch"])                       # today: needs transmittals.gmail_fetch
        self.assertTrue(MF.settings({**base, "transmittals": {"gmail_fetch": True}})["gmail_fetch"])
        imap = {**base, "mail": {"connector": "imap"}}
        self.assertTrue(MF.settings(imap)["gmail_fetch"])
        self.assertFalse(MF.settings({**imap, "mail_files": {"enabled": True, "gmail_fetch": False}})["gmail_fetch"])
        from zevbot.pilot import Pilot
        ms = {"timeout_s": 30, "model": "haiku", "max_files": 3}
        fake = types.SimpleNamespace(cfg=imap)
        self.assertEqual(Pilot._mail_fetcher(fake, ms).__qualname__, "attachment_fetcher.<locals>.fetch")
        fake2 = types.SimpleNamespace(cfg=base)
        self.assertEqual(Pilot._mail_fetcher(fake2, ms).__qualname__, "claude_attachment_fetcher.<locals>.fetch")

    def test_sync_card_says_the_mail_connection_is_not_set_up(self):
        from zevbot.dc import syncdesk as SD
        rec = {"masterlogs": {"rc": 0, "docs": 5}, "mail": {"due": True, "rc": 12, "error": "imap_password_missing"}}
        card = SD.result_card(rec, {"mail_asked": True}, "en", _dt.datetime(2026, 11, 20, 10, 0))
        self.assertIn("not set up", card)
        self.assertNotIn("retry by itself", card)


if __name__ == "__main__":
    unittest.main()
