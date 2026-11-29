"""The 19-24 Nov 2026 mail-sync outage: every autosync fetch returned nothing and was accepted as "no new mail".

Causes pinned here: (1) the connector no longer honours epoch `after:<seconds>` (always {}); (2) the child started before
the claude.ai connector finished connecting and had no ToolSearch, so it wrote the call as plain text (no Gmail call at
all: "fetch failed"); (3) the connector's search_threads now has no date and no page token; (4) an empty answer was taken
as a real one. No mail text, address or name appears in any fixture.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from zevbot import gmailserver as GS

ROOT = Path(__file__).resolve().parents[2]
SEARCH, GET = "mcp__claude_ai_Gmail__search_threads", "mcp__claude_ai_Gmail__get_thread"


def load_fetch():
    spec = importlib.util.spec_from_file_location("dc_gmail_fetch", ROOT / "scripts" / "dc_gmail_fetch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def init_event(*tools: str) -> dict:
    return {"type": "system", "subtype": "init", "tools": list(tools),
            "mcp_servers": [{"name": "claude.ai Gmail", "status": "connected"}]}


def use(i: str, name: str, **inp) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}


def res(i: str, text: str) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i, "is_error": False,
                                                     "content": [{"type": "text", "text": text}]}]}}


def out(*events) -> str:
    return "\n".join(json.dumps(e) for e in events)


def make_index(path: Path, newest: str | None = "2026-11-19T14:11:24+00:00", rows=()) -> None:
    con = sqlite3.connect(path)
    con.execute("create table sync_cursor (name text primary key, value text, updated_at text)")
    con.execute("create table gmail (message_id text primary key, thread_id text, date text)")
    if newest:
        con.execute("insert into sync_cursor values ('gmail_newest_date', ?, ?)", (newest, newest))
    con.executemany("insert into gmail values (?, ?, ?)", rows)
    con.commit()
    con.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.F = load_fetch()
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-mailfix-"))
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        e = mock.patch.dict(os.environ, {"ZEVBOT_GMAIL_SERVER_CACHE": str(self.tmp / "server.json")})
        e.start()
        self.addCleanup(e.stop)
        self.gi = self.tmp / "g.sqlite"
        self.cfg = self.tmp / "c.json"
        self.cfg.write_text(json.dumps({"paths": {"gmail_index": str(self.gi)}, "gmail": {"model": "haiku"}}),
                            encoding="utf-8")

    sync_out = '{"indexed": 0}'
    captured = ""

    def last_json(self):
        """The fetch script's own summary line (counts only) from the last drive()."""
        for line in self.captured.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and ("mode" in d or "error" in d or "files" in d):
                return d
        return {}

    def drive(self, handler, extra=(), server="claude_ai_Gmail"):
        """main() with the claude child replaced by handler(cmd, prompt) -> stdout. -> (exit code, [prompts], [sync cmds])."""
        import contextlib
        import io
        import channel.run_demo as rd
        prompts, syncs = [], []

        def run(cmd, **kw):
            if "-m" in cmd:                                                   # the import step
                syncs.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, self.sync_out, "")
            prompts.append(kw.get("input", ""))
            return subprocess.CompletedProcess(cmd, 0, handler(cmd, kw.get("input", "")), "")
        buf = io.StringIO()
        with mock.patch.object(self.F.shutil, "which", return_value="claude"), \
                mock.patch.object(rd, "child_env", return_value=({}, [])), \
                mock.patch.object(rd, "auth_fields", return_value={"authMethod": "claude.ai",
                                                                   "apiProvider": "firstParty"}), \
                mock.patch.object(self.F.subprocess, "run", side_effect=run), \
                contextlib.redirect_stdout(buf):
            code = self.F.main(["--server", server, "--config", str(self.cfg), *extra])
        self.captured = buf.getvalue()
        return code, prompts, syncs


class TestQueryForm(Base):
    def test_the_default_query_is_the_day_form_with_one_day_of_overlap(self):
        make_index(self.gi)
        with mock.patch.object(self.F.shutil, "which", return_value="claude"):
            with mock.patch("builtins.print") as pr:
                self.assertEqual(self.F.main(["--server", "claude_ai_Gmail", "--config", str(self.cfg), "--dry-run"]), 0)
        first = json.loads(pr.call_args_list[0].args[0])
        self.assertEqual(first["query"], "after:2026/11/18")
        self.assertNotRegex(first["query"], r"after:\d{8,}")

    def test_the_old_day_flag_still_works_and_epoch_is_opt_in_only(self):
        make_index(self.gi)
        for extra, pattern in (([], r"after:\d{4}/\d\d/\d\d"), (["--day-query"], r"after:\d{4}/\d\d/\d\d"),
                               (["--epoch-query"], r"after:\d{10}")):
            with mock.patch.object(self.F.shutil, "which", return_value="claude"), mock.patch("builtins.print") as pr:
                self.F.main(["--server", "claude_ai_Gmail", "--config", str(self.cfg), "--dry-run", *extra])
            self.assertRegex(json.loads(pr.call_args_list[0].args[0])["query"], pattern, extra)


class TestServerName(Base):
    TOOLS = ["Bash", "mcp__other__send_message", "mcp__Gmail_Renamed__search_threads", "mcp__Gmail_Renamed__get_thread",
             "mcp__Gmail_Renamed__send_message"]

    def test_the_init_event_names_the_gmail_server(self):
        self.assertEqual(GS.servers_from_init(out(init_event(*self.TOOLS))), ["Gmail_Renamed"])
        # a server with only one of the two read tools is not a Gmail server for us
        self.assertEqual(GS.servers_from_init(out(init_event("mcp__x__search_threads"))), [])
        self.assertEqual(GS.servers_from_init("not json\n"), [])

    def test_resolve_keeps_the_configured_name_finds_a_renamed_one_and_never_guesses(self):
        self.assertEqual(GS.resolve("claude_ai_Gmail", ["claude_ai_Gmail"]), ("claude_ai_Gmail", "configured"))
        self.assertEqual(GS.resolve("claude_ai_Gmail", ["Gmail_Renamed"]), ("Gmail_Renamed", "detected"))
        self.assertEqual(GS.resolve("claude_ai_Gmail", ["a", "b"]), ("claude_ai_Gmail", "unknown"))
        self.assertEqual(GS.resolve("claude_ai_Gmail", []), ("claude_ai_Gmail", "unknown"))

    def test_claude_mcp_list_names_become_tool_prefixes(self):
        text = ("Checking MCP server health\n\nclaude.ai Claude Docs: https://x.example/mcp - Connected\n"
                "claude.ai Gmail: https://gmailmcp.example/mcp/v1 - Connected\n"
                "claude.ai Gmail Old: https://y.example - Failed to connect\n")
        self.assertEqual(GS.from_mcp_list(text), ["claude_ai_Gmail"])
        self.assertEqual(GS.normalize("claude.ai Gmail"), "claude_ai_Gmail")

    def test_the_cache_makes_every_fetch_path_follow_a_rename(self):
        p = self.tmp / "cache.json"
        self.assertEqual(GS.effective("claude_ai_Gmail", p), "claude_ai_Gmail")
        GS.remember("claude_ai_Gmail", "Gmail_Renamed", p, now=1000.0)
        self.assertEqual(GS.effective("claude_ai_Gmail", p, now=2000.0), "Gmail_Renamed")
        self.assertEqual(GS.effective("claude_ai_Gmail", p, now=1000.0 + GS.CACHE_TTL_S + 1), "claude_ai_Gmail")
        GS.remember("claude_ai_Gmail", "claude_ai_Gmail", p)                  # the configured name works again
        self.assertEqual(GS.effective("claude_ai_Gmail", p), "claude_ai_Gmail")
        p.write_text(json.dumps({"claude_ai_Gmail": {"server": "bad name; rm", "at": 1e12}}), encoding="utf-8")
        self.assertEqual(GS.effective("claude_ai_Gmail", p), "claude_ai_Gmail")   # never a name that is not plain

    def test_the_other_fetch_paths_use_the_cached_name_and_the_tool_search_args(self):
        GS.remember("claude_ai_Gmail", "Gmail_Renamed")
        from zevbot.codes import ClaudeGmailSource
        cmd = ClaudeGmailSource("claude_ai_Gmail").command("claude", "get_message")
        self.assertEqual(cmd[cmd.index("--allowedTools") + 1], "mcp__Gmail_Renamed__get_message")
        args = GS.tool_args(["mcp__s__get_thread"])
        self.assertEqual(args[:5], ["--tools", "ToolSearch", "--allowedTools", "mcp__s__get_thread", "ToolSearch"])
        self.assertEqual(args[args.index("--permission-mode") + 1], "dontAsk")      # L-2: refuse, never ask
        denied = args[args.index("--disallowedTools") + 1:]
        for w in ("send_message", "forward", "reply", "create_draft", "trash_thread", "label_thread"):
            self.assertIn(f"mcp__s__{w}", denied)
        self.assertNotIn("mcp__s__get_thread", denied)
        # a tool the caller allows is never on the deny list (mail files need the attachment download)
        both = GS.tool_args(["mcp__s__get_thread", "mcp__s__download_gmail_attachment"])
        self.assertNotIn("mcp__s__download_gmail_attachment", both[both.index("--disallowedTools") + 1:])
        self.assertNotIn("--disallowedTools", GS.tool_args(["x"], deny_writes=False))
        self.assertIn("ToolSearch", GS.load_step(["a", "b"]))

    def test_a_renamed_connector_is_found_from_the_childs_own_init_event(self):
        calls = []

        def run(cmd, **kw):
            calls.append(kw["input"])
            if "mcp__claude_ai_Gmail__" in kw["input"]:                       # the old name: no such tool, plain text
                return subprocess.CompletedProcess(cmd, 0, out(init_event(*self.TOOLS)), "")
            return subprocess.CompletedProcess(cmd, 0, out(
                use("a", "mcp__Gmail_Renamed__search_threads"), res("a", json.dumps({"threads": []}))), "")
        tools = {"search": SEARCH, "get": GET}
        with mock.patch.object(self.F.subprocess, "run", side_effect=run):
            p, items, server, how, tries, seen = self.F.run_child(
                ["claude"], f"call {SEARCH} and {GET}", {}, str(self.tmp), 600, "claude_ai_Gmail", tools)
        self.assertEqual((server, how, len(items)), ("Gmail_Renamed", "detected", 1))
        self.assertEqual(len(calls), 2)

    def test_a_child_that_never_calls_gmail_is_retried_then_reported_with_a_reason(self):
        gi = self.gi
        make_index(gi)
        code, prompts, syncs = self.drive(lambda cmd, p: out(init_event(SEARCH, GET), {"type": "result"}))
        self.assertEqual(code, self.F.EXIT_FETCH_FAILED)
        self.assertEqual(len(prompts), 3)                                      # asked three times, then reported
        self.assertEqual(syncs, [])

    def test_a_child_that_writes_the_call_as_text_is_asked_again(self):
        make_index(self.gi)
        n = {"i": 0}

        def handler(cmd, prompt):
            n["i"] += 1
            if n["i"] == 1:                                                    # the plain-text "tool call"
                return out({"type": "assistant", "message": {"content": [{"type": "text", "text": "<invoke>"}]}})
            return out(use("a", SEARCH, query="x"), res("a", json.dumps({"threads": [dated_thread()]})))
        code, prompts, syncs = self.drive(handler)
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 2)
        self.assertIn("--pages", syncs[0])


def dated_thread(tid="t1", mid="m1"):
    return {"id": tid, "messageCount": 1, "messages": [{"id": mid, "date": "2026-11-24T10:00:00Z"}]}


class TestCanary(Base):
    def test_the_verdict_table(self):
        v = self.F.canary_verdict
        self.assertEqual(v(5, None), "not_needed")                  # the real query found mail: no probe
        self.assertEqual(v(None, None), "not_needed")               # no complete page: the other checks refuse it
        self.assertEqual(v(0, 0), "empty_ok")                       # empty, and the probe agrees: a quiet mailbox
        self.assertEqual(v(0, 3), "mail_present")                   # empty but mail exists: the search is broken
        self.assertEqual(v(0, None), "unknown")                     # the probe could not say: never "fresh"

    def probe_handler(self, probe_text):
        def handler(cmd, prompt):
            if "newer_than:2d" in prompt:
                return out(use("p", SEARCH, query="newer_than:2d"), res("p", probe_text)) if probe_text is not None \
                    else out({"type": "result"})
            return out(use("a", SEARCH, query="x"), res("a", "{}"))
        return handler

    def test_empty_search_with_mail_present_fails_the_round_and_moves_no_cursor(self):
        make_index(self.gi)
        probe = json.dumps({"threads": [dated_thread()]})
        code, prompts, syncs = self.drive(self.probe_handler(probe))
        self.assertEqual(code, self.F.EXIT_EMPTY_SUSPECT)
        self.assertEqual(syncs, [])                                 # zevbot.dc.sync never ran: nothing marked fresh

    def test_an_unreadable_probe_also_fails_safe(self):
        make_index(self.gi)
        code, _p, syncs = self.drive(self.probe_handler(None))
        self.assertEqual(code, self.F.EXIT_EMPTY_SUSPECT)
        self.assertEqual(syncs, [])

    def test_empty_search_with_no_mail_is_a_normal_empty_check(self):
        make_index(self.gi)
        code, prompts, syncs = self.drive(self.probe_handler("{}"))
        self.assertEqual(code, 0)
        self.assertEqual(len(syncs), 1)
        self.assertNotIn("--hold-cursor", syncs[0])                 # a complete empty fetch: the sync may stamp the check
        self.assertEqual(len(prompts), 2)                           # the search and the one probe

    def test_a_search_that_found_mail_runs_no_probe(self):
        make_index(self.gi)
        code, prompts, syncs = self.drive(lambda c, p: out(use("a", SEARCH, query="x"),
                                                           res("a", json.dumps({"threads": [dated_thread()]}))))
        self.assertEqual((code, len(prompts)), (0, 1))

    def test_the_probe_can_be_skipped_for_a_manual_run(self):
        make_index(self.gi)
        code, prompts, _s = self.drive(lambda c, p: out(use("a", SEARCH, query="x"), res("a", "{}")), ["--no-canary"])
        self.assertEqual((code, len(prompts)), (0, 1))

    def test_thread_count_reads_pages_only(self):
        its = [{"tool": "search", "cls": "page", "text": "{}"},
               {"tool": "search", "cls": "page", "text": json.dumps({"threads": [{}, {}]})},
               {"tool": "get", "cls": "thread", "text": "{}"}]
        self.assertEqual(self.F.search_thread_count(its), 2)
        self.assertIsNone(self.F.search_thread_count([]))


class TestThinConnector(Base):
    """search_threads with no date, no snippet and no nextPageToken (24 Nov): ask day by day, read what is new."""

    def thin(self, tid, mid):
        return {"id": tid, "messageCount": 1, "messages": [{"id": mid, "sender": "x", "subject": "s", "threadId": tid}]}

    def test_windows_cover_every_day_in_two_halves_and_the_last_is_open_ended(self):
        import datetime as dt
        tz = dt.timezone(dt.timedelta(hours=4))
        w = self.F.search_windows(dt.datetime(2026, 11, 19, 14, 0, tzinfo=dt.timezone.utc), dt.date(2026, 11, 21), tz)
        self.assertEqual(w, ["after:2026/11/18 before:2026/11/19 in:sent", "after:2026/11/18 before:2026/11/19 -in:sent",
                             "after:2026/11/19 before:2026/11/20 in:sent", "after:2026/11/19 before:2026/11/20 -in:sent",
                             "after:2026/11/20 before:2026/11/21 in:sent", "after:2026/11/20 before:2026/11/21 -in:sent",
                             "after:2026/11/21 in:sent", "after:2026/11/21 -in:sent"])

    def test_a_page_without_dates_is_thin_and_a_dated_one_is_not(self):
        thin = [{"tool": "search", "cls": "page", "text": json.dumps({"threads": [self.thin("t", "m")]})}]
        dated = [{"tool": "search", "cls": "page", "text": json.dumps({"threads": [dated_thread()]})}]
        self.assertTrue(self.F.is_thin(thin))
        self.assertFalse(self.F.is_thin(dated))
        self.assertFalse(self.F.is_thin([{"tool": "search", "cls": "page", "text": "{}"}]))

    def test_a_small_estimate_gap_is_not_a_short_window(self):
        row = lambda est, n, tok=False, ps=50: {"estimate": est, "threads": {str(i): (1, []) for i in range(n)},
                                                "token": tok, "page_size": ps}
        self.assertFalse(self.F.is_short(row(27, 24)))              # the live 24 Nov shape: estimate over-counts a little
        self.assertFalse(self.F.is_short(row(4, 1)))
        self.assertTrue(self.F.is_short(row(80, 1)))
        self.assertTrue(self.F.is_short(row(31, 24)))               # past the slack (24 + max(5, 24 // 5))
        self.assertTrue(self.F.is_short(row(50, 50)))               # a full page: there may be more
        self.assertTrue(self.F.is_short(row(3, 2, True)))           # a page token, if it ever comes back
        self.assertTrue(self.F.is_short(row(27, 24, ps=None)))      # HIGH-1: the child did not say / ignored the page size
        self.assertTrue(self.F.is_short(row(8, 8, ps=10)))          # it asked for 10 and got 10: not the whole list
        self.assertFalse(self.F.is_short({**row(80, 60), "split": True}))   # complete halves merged

    def test_a_child_that_ignores_the_page_size_makes_every_window_short_and_holds(self):
        self.today_has()
        self.page = 10
        try:
            code, _p, syncs = self.drive(self.handler([self.thin("t_new1", "m_new1")]))
        finally:
            self.page = 50
        self.assertEqual(code, self.F.EXIT_PARTIAL)
        self.assertIn("--hold-cursor", syncs[0])

    def test_only_threads_with_an_unknown_message_or_a_short_count_are_read(self):
        rows = {"q": {"threads": {"t_known": (1, ["m1"]), "t_new": (1, ["m9"]), "t_short": (3, ["m2"]),
                                  "t_noids": (1, [])}, "estimate": 4, "token": False}}
        need = self.F.threads_needed(rows, {"m1", "m2"}, {"t_known": 1, "t_short": 1})
        self.assertEqual(sorted(need), ["t_new", "t_noids", "t_short"])

    page = 50

    def handler(self, new_threads, estimate=None, get_ok=True, split_ok=False):
        """search pages for any query list; get_thread results for the ids asked."""
        def h(cmd, prompt):
            if "Queries:" in prompt:
                qs = re.findall(r"^- (\S.+)$", prompt, re.M)
                ev = [init_event(SEARCH, GET)]
                for i, q in enumerate(qs):
                    th = new_threads if "-in:sent" in q and "after:2026/11/2" in q and "before" not in q else []
                    big = estimate and th and not (split_ok and "has:attachment" in q)
                    page = {"resultCountEstimate": str(estimate if big else len(th)), "threads": th}
                    ev += [use(f"s{i}", SEARCH, query=q, pageSize=self.page), res(f"s{i}", json.dumps(page))]
                return out(*ev)
            if "Call " + GET in prompt:
                ids = re.findall(r"^- (\w+)$", prompt, re.M)
                ev = []
                for i, t in enumerate(ids if get_ok else []):
                    full = {"id": t, "messages": [{"id": "m_" + t, "threadId": t, "date": "2026-11-24T09:00:00Z",
                                                   "sender": "a", "subject": "s", "snippet": ""}]}
                    ev += [use(f"g{i}", GET, threadId=t, messageFormat="MINIMAL"), res(f"g{i}", json.dumps(full))]
                return out(*ev)
            # the paged first run: a thin page
            return out(use("a", SEARCH, query="x"), res("a", json.dumps({"resultCountEstimate": "9",
                                                                         "threads": [self.thin("tx", "mx")]})))
        return h

    def today_has(self):
        import datetime as dt
        d = dt.datetime.now(dt.timezone(dt.timedelta(hours=4)))
        make_index(self.gi, newest=(d - dt.timedelta(days=1)).isoformat(), rows=[("m_old", "t_old", "2026-11-19")])
        return d

    def test_a_thin_connector_switches_to_day_windows_and_reads_only_the_new_threads(self):
        self.today_has()
        threads = [self.thin("t_new1", "m_new1"), self.thin("t_old", "m_old")]
        threads[1]["messages"][0]["id"] = "m_old"
        code, prompts, syncs = self.drive(self.handler(threads))
        self.assertEqual(code, 0, prompts[-1][:200])
        get_prompts = [p for p in prompts if "Call " + GET in p]
        self.assertEqual(len(get_prompts), 1)
        self.assertIn("- t_new1", get_prompts[0])
        self.assertNotIn("t_old", get_prompts[0])                                 # already indexed: not read again
        self.assertEqual(len(syncs), 1)
        self.assertNotIn("--hold-cursor", syncs[0])
        marker = json.loads((self.tmp / "gmail_raw" / "search_mode.json").read_text(encoding="utf-8"))
        self.assertTrue(marker["thin"])
        saved = list((self.tmp / "gmail_raw").glob("auto_*/thread_*.json"))
        self.assertEqual(len(saved), 1)

    def test_the_marker_skips_the_wasted_paged_run_next_time(self):
        self.today_has()
        self.drive(self.handler([self.thin("t_new1", "m_new1")]))
        code, prompts, _s = self.drive(self.handler([self.thin("t_new2", "m_new2")]))
        self.assertEqual(code, 0)
        self.assertTrue(prompts[0].startswith("You list e-mail thread ids"))     # straight to the day windows

    def test_a_window_with_more_matches_than_threads_holds_the_cursor(self):
        self.today_has()
        code, _p, syncs = self.drive(self.handler([self.thin("t_new1", "m_new1")], estimate=80))
        self.assertEqual(code, self.F.EXIT_PARTIAL)
        self.assertIn("--hold-cursor", syncs[0])

    def test_a_busy_window_is_split_once_more_and_then_complete(self):
        self.today_has()
        code, prompts, syncs = self.drive(self.handler([self.thin("t_new1", "m_new1")], estimate=80, split_ok=True))
        self.assertEqual(code, 0)
        self.assertTrue(any("has:attachment" in p for p in prompts))              # the split queries were asked
        self.assertNotIn("--hold-cursor", syncs[0])

    def test_a_thread_that_could_not_be_read_holds_the_cursor(self):
        self.today_has()
        code, _p, syncs = self.drive(self.handler([self.thin("t_new1", "m_new1")], get_ok=False))
        self.assertEqual(code, self.F.EXIT_PARTIAL)
        self.assertIn("--hold-cursor", syncs[0])

    def test_all_known_mail_is_a_complete_check_with_nothing_to_read(self):
        self.today_has()
        known = self.thin("t_old", "m_old")
        code, prompts, syncs = self.drive(self.handler([known]))
        self.assertEqual(code, 0)
        self.assertFalse([p for p in prompts if "Call " + GET in p])
        self.assertNotIn("--hold-cursor", syncs[0])


class TestCursorAfterAHeldCatchUp(Base):
    def test_a_complete_check_brings_the_newest_date_up_to_the_indexed_mail(self):
        from scripts import gmail_import as GI
        make_index(self.gi, rows=[("m1", "t1", "2026-11-24T10:49:11+00:00"), ("m0", "t0", "2026-11-19T10:00:00+00:00")])
        GI.mark_checked(str(self.gi))
        con = sqlite3.connect(self.gi)
        newest = con.execute("select value from sync_cursor where name='gmail_newest_date'").fetchone()[0]
        self.assertTrue(newest.startswith("2026-11-24T10:49:11"), newest)
        self.assertIsNotNone(con.execute("select 1 from sync_cursor where name='gmail_last_sync'").fetchone())
        con.close()

    def test_it_never_moves_the_date_back(self):
        from scripts import gmail_import as GI
        make_index(self.gi, newest="2026-11-25T00:00:00+00:00", rows=[("m0", "t0", "2026-11-19T10:00:00+00:00")])
        GI.mark_checked(str(self.gi))
        con = sqlite3.connect(self.gi)
        self.assertTrue(con.execute("select value from sync_cursor where name='gmail_newest_date'").fetchone()[0]
                        .startswith("2026-11-25"))
        con.close()


class TestImportDoesNotFreshenBadPages(unittest.TestCase):
    def test_pages_without_dates_import_nothing_and_the_fetch_never_sends_them(self):
        # the first live run after the ToolSearch fix indexed 0 of 10 messages (bad_date) yet stamped the check:
        # such pages are now routed to the day-window path before any import (see TestThinConnector)
        F = load_fetch()
        self.assertTrue(F.is_thin([{"tool": "search", "cls": "page", "text": json.dumps(
            {"threads": [{"id": "t", "messages": [{"id": "m"}]}]})}]))


if __name__ == "__main__":
    unittest.main()
