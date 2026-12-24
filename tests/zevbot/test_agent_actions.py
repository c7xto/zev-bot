"""Claude-first agent, step 2 (zevbot/agent_actions.py): the action tools send_file / page_count / watch / gatepass_request
behind their gates, on the transmittal test harness (synthetic MASTER LOGS rows, generated PDFs, a mocked `claude` child,
the dry-run outbox). No WhatsApp send, no network, no model call.

Covers every gate: mode off / shadow / live, role (listed, privileged, admin never denied), per-sender cap, the shared pace
(one turn at a time, back-off, hourly cap), the kill switch, targets that must exist and be backed by a tool result, a
multi-item or multi-file send that must be confirmed with YES (and only YES), one message per event, the gate pass hand-off,
and that the logs carry metadata only."""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from zevbot import agent as AG
from zevbot import agent_actions as AA
from zevbot import agent_tools as AT
from zevbot import housestyle as HS
from zevbot import transmittals as TX
from zevbot.outbox import Outbox
from tests.zevbot import test_transmittals as T0
from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_agent import GOOD_AUTH, FakeRunner, stream

REPLY = "AGENTREPLY-must-never-be-sent"
SEARCH = {"tool": "submittal_search", "status": "found", "items": [
    {"ref": "HVP-PLAZA-MAT-LAN-NGB-KES-0016", "key": "MAT-LAN-0016", "rev": "1", "rev_num": 1},
    {"ref": "HVP-PLAZA-SD-LAN-NGB-KES-0043", "key": "SD-LAN-0043", "rev": "0", "rev_num": 0}]}
FUZZY = "the irrigation one, you know which, send it over"          # no cue word the strict parser reads
CHAT = "tell me something nice about it"                            # nothing the agent acts on: the chat model's


def act(name, **inp):
    return (name, inp, {"tool": name, "status": "would_call"})


def plan_out(*actions, intent="send_file", reply=REPLY, search=True, also=()):
    found = {**SEARCH, "items": SEARCH["items"] + [{"key": k, "rev_num": 0} for k in also]}      # keys a tool result holds
    calls = ([("submittal_search", {"text": "irrigation"}, found)] if search else []) + list(actions)
    return stream(json.dumps({"intent": intent, "targets": [], "reply": reply}), calls)


class ActionCase(T0.TestPilot):
    """TestPilot's cache: MAT-LAN-0016 rev 0 commented, rev 1 commented + fresh clean + fresh signed; SD-LAN-0043 rev 0 fresh
    signed. OWNER is an admin, SECOND a document controller (listed for the agent but without the file privilege)."""

    ACTIONS = "live"
    AGENT = {}

    def setUp(self):
        self.runner = None                                   # TestPilot.setUp calls make() once before we get control
        super().setUp()
        self.runner = FakeRunner((0, plan_out(act("send_file", ref="SD-LAN-0043"))))
        self.remake()

    def make(self, tx=None, **agent):
        self.agent_dir = self.tmp / "agent"
        cfg = self.mcfg(roles={OWNER: "admin", SECOND: "dc"})
        cfg["paths"]["gmail_index"] = str(self.index)
        cfg["transmittals"] = {"dir": str(self.cache_dir), **(tx or {})}
        cfg["agent"] = {"actions": self.ACTIONS, "dir": str(self.agent_dir), "min_gap_s": 0, "max_per_hour": 100,
                        "actions_roles": ["admin", "dc"], **self.AGENT, **agent}
        self.cfg = cfg
        self.p, self.ob = self.pilot(cfg, self.model)
        self.p.od_progress_s = 0

    def attach(self):
        """The mocked claude child for the live agent (and the shadow one, when there is one)."""
        for holder in (self.p.agent_actions, self.p.agent_shadow):
            if holder is not None and self.runner is not None:
                holder.agent = AG.Agent(self.cfg, runner=self.runner, auth_check=lambda c, e: dict(GOOD_AUTH),
                                        claude_path="claude-fake", clock=self.clock)

    def remake(self, **agent):
        self.make(**agent)
        if getattr(self, "msgdb", None) is None:
            self.topic_rows_db()                              # the stored chat is made once; a new pilot reads the same one
        self.p.messages_db = self.msgdb
        self.attach()

    def rows(self):
        path = self.agent_dir / "shadow.jsonl"
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    @staticmethod
    def media(out):
        return [o for o in out if (o["payload"] or {}).get("media_path")]

    @staticmethod
    def texts(out):
        return [o["payload"]["message"] for o in out if not (o["payload"] or {}).get("media_path")]

    @staticmethod
    def caption(o):
        return o["payload"].get("caption") or o["payload"].get("message") or ""

    def said(self, out):
        return json.dumps([o["payload"] for o in out], ensure_ascii=False)

    def planned(self, *actions, **kw):
        self.runner.out = (0, plan_out(*actions, **kw))


for _name in [n for n in dir(T0.TestPilot) if n.startswith("test")]:      # the harness only: not its ~100 inherited tests
    setattr(ActionCase, _name, None)


# ---------------------------------------------------------------- settings, the pure parts
class TestSettings(unittest.TestCase):
    def test_actions_default_off_and_a_bad_word_is_off(self):
        self.assertEqual(AG.settings({})["actions"], "off")
        self.assertEqual(AG.settings({"agent": {"actions": "LIVE "}})["actions"], "live")
        self.assertEqual(AG.settings({"agent": {"actions": "yes"}})["actions"], "off")
        self.assertEqual(AG.settings({"agent": {"actions": True}})["actions"], "off")

    def test_live_is_for_admins_by_default_and_the_numbers_are_bounded(self):
        s = AG.settings({"agent": {"actions": "live"}})
        self.assertEqual(s["actions_roles"], frozenset({"owner", "admin"}))
        self.assertEqual((s["actions_per_sender_hour"], s["actions_confirm_s"], s["actions_exact_first"]), (12, 600.0, True))
        self.assertEqual(s["actions_timeout_s"], 30.0)                      # a live turn is waited for: short
        s = AG.settings({"agent": {"actions_roles": ["dc"], "actions_per_sender_hour": 9999, "actions_timeout_s": 1,
                                   "actions_exact_first": False}})
        self.assertEqual((s["actions_roles"], s["actions_per_sender_hour"], s["actions_timeout_s"], s["actions_exact_first"]),
                         (frozenset({"dc"}), 200, 20.0, False))

    def test_the_config_example_documents_the_new_keys(self):
        from pathlib import Path
        ex = json.loads((Path(__file__).resolve().parents[2] / "config.example.json").read_text(encoding="utf-8"))["agent"]
        self.assertEqual(ex["actions"], "off")
        self.assertEqual(ex["actions_roles"], ["owner", "admin"])


class TestActionMatch(unittest.TestCase):
    @staticmethod
    def dec(intent, *refs, tool=None):
        calls = [{"name": tool or AG.ACTION_TOOLS[0], "input": {"ref": r}, "result": None, "refs": [r]} for r in refs]
        return AG.Decision(intent=intent, tool_calls=calls if intent in AG.ACTION_INTENT.values() else [])

    def test_the_verdicts(self):
        card = "Ref: HVP-PLAZA-SD-LAN-NGB-KES-0043 Rev 0"
        send = self.dec("send_file", "SD-LAN-0043", tool="send_file")
        self.assertEqual(AA.action_match("file_request", send, card), "match")
        self.assertEqual(AA.action_match("file_request", send, "nothing to compare"), "family_match")
        self.assertEqual(AA.action_match("file_request", self.dec("send_file", "SD-LAN-0099", tool="send_file"), card), "refs_differ")
        self.assertEqual(AA.action_match("file_request", self.dec("page_count", "SD-LAN-0043", tool="page_count"), card),
                         "family_differ")
        self.assertEqual(AA.action_match("file_request", AG.Decision(intent="status"), card), "agent_no_action")
        self.assertEqual(AA.action_match("replied", send, card), "agent_extra")
        self.assertEqual(AA.action_match("replied", AG.Decision(intent="chat"), ""), "both_none")
        self.assertEqual(AA.action_match("codes", send, card), "na")
        two = self.dec("send_file", "SD-LAN-0043", "MAT-LAN-0016", tool="send_file")
        self.assertEqual(AA.action_match("file_request", two, card), "refs_differ")


class TestConfirmsAndCard(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-conf-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.now = [1000.0]
        self.c = AA.Confirms(self.tmp / "c.json", 600, lambda: self.now[0])
        self.items = [AA.Item("send_file", ("SD", "LAN", 43), None, ""), AA.Item("page_count", ("MAT", "LAN", 16), 1, "full")]

    def test_a_confirmation_is_used_once_by_the_whole_card_text(self):
        card = AA.confirm_card("en", self.items, 3000)
        self.c.put("h", "en", self.items, card)
        self.assertIsNone(self.c.take("h", "Send these 2? Reply YES to send them.", ""))        # not the whole text
        self.assertIsNone(self.c.take("other", card))                                           # another chat
        lang, got = self.c.take("h", card.replace("*", ""))                                     # the bridge may drop the stars
        self.assertEqual((lang, got), ("en", self.items))
        self.assertIsNone(self.c.take("h", card))                                               # consumed

    def test_one_item_that_is_several_files_counts_the_files_never_these_1(self):
        one = [AA.Item("send_file", ("MAT", "LAN", 16), 1, "fresh", files=2)]
        for lang, word in (("en", "*Send these 2 files?*"),):
            self.assertTrue(AA.confirm_card(lang, one, 3000).splitlines()[0].endswith(word))
        self.assertEqual(HS.problems(AA.confirm_card("ar", one, 3000)), [])
        self.assertNotIn("1", AA.confirm_card("en", one, 3000).splitlines()[0])
        two = [AA.Item("send_file", ("MAT", "LAN", 16), 1, "fresh", files=2), AA.Item("send_file", ("SD", "LAN", 43), None, "", files=1)]
        self.assertTrue(AA.confirm_card("en", two, 3000).splitlines()[0].endswith("*Send these 2?*"))

    def test_it_expires_and_a_damaged_file_is_empty(self):
        card = AA.confirm_card("en", self.items, 3000)
        self.c.put("h", "en", self.items, card)
        self.now[0] += 601
        self.assertIsNone(self.c.take("h", card))
        (self.tmp / "c.json").write_text("{damaged", encoding="utf-8")
        self.assertIsNone(self.c.take("h", card))

    def test_the_card_is_house_style_in_both_languages_and_numbers_the_items(self):
        for lang in ("en", "ar"):
            card = AA.confirm_card(lang, self.items, 3000)
            self.assertEqual(HS.problems(card), [], card)
            self.assertIn("1. *SD-LAN-0043*", card)
            self.assertIn("2. *MAT-LAN-0016*", card)
        self.assertTrue(AA.confirm_card("en", self.items, 3000).splitlines()[0].endswith("*Send these 2?*"))
        self.assertIn("Reply YES", AA.confirm_card("en", self.items, 3000))
        self.assertFalse(TX.is_confirm_card(AA.confirm_card("en", self.items, 3000)))           # not the single "Send this?"


class TestToolsPlanOnly(unittest.TestCase):
    def test_an_action_call_needs_a_reference_and_the_note_says_who_runs_it(self):
        t = AT.AgentTools(lambda: None, {})
        self.assertEqual(t.call("send_file", {"ref": "the wall one"})["status"], "bad_ref")
        self.assertEqual(t.call("watch", {})["status"], "bad_ref")
        self.assertEqual(t.call("gatepass_request", {"text": "x"})["status"], "would_call")
        self.assertIn("nothing was executed", t.call("send_file", {"ref": "SD-STR-0084"})["note"].lower())
        live = AT.AgentTools(lambda: None, {"live": True}).call("send_file", {"ref": "SD-STR-0084"})
        self.assertEqual(live["status"], "would_call")
        self.assertIn("carries this out", live["note"])

    def test_the_prompt_tells_the_truth_about_the_mode(self):
        shadow = AG.AgentContext(message="x", role="admin", today="2026-11-26").render()
        live = AG.AgentContext(message="x", role="admin", today="2026-11-26", live=True).render()
        self.assertIn("Nothing you do is sent", shadow)
        self.assertNotIn("Nothing you do is sent", live)
        self.assertIn("AFTER you finish", live)


# ---------------------------------------------------------------- off and shadow
class TestModeOff(ActionCase):
    ACTIONS = "off"

    def test_off_builds_nothing_and_the_fixed_rules_answer(self):
        self.assertIsNone(self.p.agent_actions)
        out = self.ask(FUZZY)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.model.calls, [FUZZY])
        self.assertFalse(self.agent_dir.exists())


class TestModeShadow(ActionCase):
    ACTIONS = "shadow"
    AGENT = {"shadow": True}

    def test_shadow_plans_and_records_the_gate_but_executes_nothing(self):
        out = self.ask(FUZZY)
        self.p.agent_shadow.wait()
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.model.calls, [FUZZY])                        # the fixed rules answered, as before
        self.assertEqual(self.media(out), [])                              # no file from the agent
        self.assertNotIn(REPLY, self.said(out))
        row, = self.rows()
        self.assertEqual((row["mode"], row["gate"], row["executed"], row["intent"]), ("shadow", "execute", False, "send_file"))
        self.assertEqual(row["plan"], [{"tool": "send_file", "kind": "", "files": 1}])
        self.assertEqual(row["action_match"], "agent_extra")               # the rules did not act; the agent would have
        self.assertEqual(row["refs"], ["SD-LAN-0043"])

    def test_shadow_gates_are_evaluated_like_live_ones(self):
        self.planned(act("send_file", ref="MAT-LAN-0016", rev=1, kind="fresh"))       # 2 files: would need a confirmation
        self.ask(FUZZY)
        self.p.agent_shadow.wait()
        self.assertEqual(self.rows()[-1]["gate"], "confirm")
        self.planned(act("send_file", ref="SD-LAN-0099"), also=["SD-LAN-0099"])        # backed, but not in the log
        self.ask(FUZZY + " again")
        self.p.agent_shadow.wait()
        self.assertEqual((self.rows()[-1]["gate"], self.rows()[-1]["plan_reason"]), ("invalid", "unknown_ref"))
        self.planned(act("gatepass_request", text="a pass"), intent="gatepass")
        self.ask(FUZZY + " third")
        self.p.agent_shadow.wait()
        self.assertEqual(self.rows()[-1]["gate"], "handoff")

    def test_shadow_sees_the_second_owner_role_but_a_role_outside_the_list_is_marked(self):
        self.remake(actions_roles=["owner"])
        self.ask(FUZZY)
        self.p.agent_shadow.wait()
        self.assertEqual(self.rows()[-1]["gate"], "role_not_listed")

    def test_the_planned_refs_match_what_the_rules_sent(self):
        self.planned(act("send_file", ref="MAT-LAN-0016"))
        out = self.ask("cover page of MAT-LAN-0016")                       # the fixed rules send the commented copy
        self.p.agent_shadow.wait()
        self.assertTrue(self.media(out))
        row = self.rows()[-1]
        self.assertEqual((row["handler"], row["agree"]), ("file_request", "agree"))
        self.assertIn(row["action_match"], ("match", "family_match"))       # "match" when the stored chat holds the caption

    def test_shadow_without_agent_shadow_stays_off(self):
        self.AGENT = {}
        self.remake(shadow=False)
        self.assertIsNone(self.p.agent_actions)


# ---------------------------------------------------------------- live: each tool through the same paths
class TestLiveSendFile(ActionCase):
    def test_an_admin_asks_loosely_and_gets_one_pdf_with_its_caption_and_nothing_else(self):
        n = len(self.dry())
        out = self.ask(FUZZY)
        self.assertEqual(len(out), 1, self.said(out))                      # ONE event: the PDF with a caption
        self.assertEqual(len(self.media(out)), 1)
        cap = self.caption(out[0])
        self.assertIn("SD-LAN-NGB-KES-0043", cap)
        self.assertEqual(self.p.style_problems, [])
        self.assertNotIn(REPLY, self.said(out))                            # the agent's reply is never sent beside it
        self.assertEqual(self.model.calls, [])                             # neither the chat model nor the fixed handlers
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(out[0]["class"], "request")                       # the same outbox class as the fixed rules

    def test_it_is_the_fixed_rules_own_file_and_caption(self):
        out = self.ask(FUZZY)
        self.remake(actions="off")
        fixed = self.ask("cover page of SD-LAN-0043")
        self.assertEqual(self.caption(out[0]), self.caption(fixed[0]))
        self.assertEqual(out[0]["payload"]["media_path"].split("\\")[-1].split("/")[-1],
                         fixed[0]["payload"]["media_path"].split("\\")[-1].split("/")[-1])

    def test_it_goes_through_the_outbox_only(self):
        with mock.patch.object(Outbox, "enqueue_file", wraps=self.ob.enqueue_file) as ef, \
                mock.patch.object(Outbox, "enqueue", wraps=self.ob.enqueue) as eq:
            self.ask(FUZZY)
        self.assertEqual((ef.call_count, eq.call_count), (1, 0))
        self.assertEqual(ef.call_args.kwargs["klass"], "request")

    def test_the_default_kind_follows_master_logs(self):
        self.planned(act("send_file", ref="MAT-LAN-0016"))                 # rev 1 is returned: the commented copy
        out = self.ask(FUZZY)
        self.assertEqual(len(out), 1, self.said(out))
        self.assertIn("ommented", self.caption(out[0]).splitlines()[0])

    def test_a_file_that_is_not_cached_is_one_card_never_a_guess(self):
        self.planned(act("send_file", ref="MAT-LAN-0016", rev=1, kind="full"))
        self.p.od_progress_s = 10
        out = self.ask(FUZZY)
        self.assertEqual(self.media(out), [])
        self.assertLessEqual(len(out), 1, self.said(out))
        self.assertNotIn(REPLY, self.said(out))

    def test_an_arabic_message_is_answered_with_the_arabic_card(self):
        self.runner.out = (0, plan_out(act("send_file", ref="SD-LAN-0043")))
        out = self.ask("ارسل لي هذا الملف يا غالي")
        self.assertEqual(len(out), 1, self.said(out))
        self.assertTrue(any("؀" <= ch <= "ۿ" for ch in self.caption(out[0])))


class TestLivePagesAndWatch(ActionCase):
    def test_page_count_is_one_card_and_nothing_is_sent(self):
        self.planned(act("page_count", ref="SD-LAN-0043"), intent="page_count")
        out = self.ask("how long is that thing, count it for me")
        self.assertEqual(len(out), 1, self.said(out))
        self.assertEqual(self.media(out), [])
        self.assertIn("Pages total", out[0]["payload"]["message"])
        self.assertEqual(self.model.calls, [])
        self.assertNotIn(REPLY, self.said(out))

    def test_watch_registers_through_the_watcher_and_says_so_once(self):
        self.planned(act("watch", ref="SD-LAN-0043", rev=0, kind="comment_sheet"), intent="watch")
        out = self.ask("let me know when the other sheet shows up for the planting one")
        self.assertEqual(len(out), 1, self.said(out))
        self.assertIn("Watching", out[0]["payload"]["message"].splitlines()[0])
        self.assertEqual(self.model.calls, [])
        hkey = self.p.state.hid(OWNER)
        act_ = self.p.watcher.store.active(hkey)
        self.assertEqual([(w["ref"], w["rev"], w["kind"]) for w in act_], [(["SD", "LAN", 43], 0, "comment_sheet")])

    def test_a_watch_the_watcher_has_off_falls_back_to_the_fixed_rules(self):
        self.p.watcher.s["enabled"] = False
        self.planned(act("watch", ref="SD-LAN-0043", rev=0, kind="comment_sheet"), intent="watch")
        self.ask("let me know when the other sheet shows up for the planting one")
        self.assertEqual(self.rows()[-1]["plan_reason"], "watch_off")
        self.assertEqual(len(self.model.calls), 1)


class TestLiveGatePassHandOff(ActionCase):
    def test_a_gate_pass_request_is_never_run_by_the_agent_it_goes_to_the_existing_flow(self):
        self.planned(act("gatepass_request", text="a pass for the truck"), intent="gatepass", search=False)
        with mock.patch.object(self.p, "_run_flow", wraps=self.p._run_flow) as flow, \
                mock.patch.object(self.p, "_run_model", wraps=self.p._run_model) as model, \
                mock.patch.object(self.p.agent_actions, "prefilter", return_value=""):   # (the pre-turn check has its own tests)
            out = self.ask("I need a pass for the truck tomorrow with cement")
        row = self.rows()[-1]
        self.assertEqual((row["gate"], row["executed"], row["plan_verdict"]), ("handoff", False, "handoff"))
        self.assertTrue(flow.called or model.called)                       # the fixed path took it, as without the agent
        self.assertNotIn(REPLY, self.said(out))
        self.assertEqual(self.media(out), [])

    def test_a_plan_with_a_gate_pass_call_never_also_sends_a_file(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("gatepass_request", text="x"), intent="gatepass")
        with mock.patch.object(self.p.agent_actions, "prefilter", return_value=""):
            out = self.ask("pass please and the cover too")
        self.assertEqual(self.media([o for o in out if o.get("class") == "request"]), [])
        self.assertEqual(self.rows()[-1]["gate"], "handoff")


# ---------------------------------------------------------------- the gates
class TestRoleGate(ActionCase):
    def test_an_admin_is_never_denied(self):
        for who in (OWNER,):
            out = self.ask(FUZZY, who)
            self.assertEqual(len(self.media(out)), 1, self.said(out))
            self.assertNotIn("not allowed", self.said(out).lower())

    def test_a_listed_role_without_the_file_privilege_gets_the_fixed_refusal_once(self):
        out = self.ask(FUZZY, SECOND)
        self.assertEqual(len(out), 1, self.said(out))
        self.assertEqual(out[0]["payload"]["message"], TX.refused_text("en"))
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.rows()[-1]["outcome"], "refused_role")
        again = self.ask(FUZZY + " again", SECOND)                          # told a moment ago: silent for ten minutes
        self.assertEqual(again, [])
        self.assertEqual(self.model.calls, [])

    def test_a_role_that_is_not_listed_never_reaches_the_agent(self):
        self.remake(actions_roles=["owner"])                               # the admin is not in the list now
        out = self.ask(FUZZY)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.model.calls, [FUZZY])
        self.assertEqual(self.media(out), [])

    def test_a_role_without_document_control_rights_is_never_served_even_if_listed(self):
        self.remake(actions_roles=["site", "admin"])
        self.p.cfg["roles"][SECOND] = "site"
        self.ask(FUZZY, SECOND)
        self.assertEqual(self.runner.calls, [])


class TestRateGates(ActionCase):
    def test_the_per_sender_cap_hands_the_message_to_the_fixed_rules(self):
        self.remake(actions_per_sender_hour=1)
        first = self.ask(FUZZY)
        self.assertEqual(len(self.media(first)), 1)
        second = self.ask(CHAT)
        self.assertEqual(len(self.runner.calls), 1)                        # the cap stopped the second turn before Claude
        self.assertEqual(self.model.calls, [CHAT])
        self.assertEqual(self.rows()[-1]["gate"], "sender_cap")
        self.clock.t += 3601
        self.ask(FUZZY + " later")
        self.assertEqual(len(self.runner.calls), 2)                        # an hour later the slot is back

    def test_the_hourly_agent_cap_and_the_backoff_are_the_same_as_shadow(self):
        self.remake(max_per_hour=1)
        self.ask(FUZZY)
        self.ask(CHAT)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.model.calls, [CHAT])

    def test_a_claude_error_pauses_the_agent_and_the_fixed_rules_answer(self):
        self.runner.out = None                                              # timeout
        out = self.ask(CHAT)
        self.assertEqual(self.model.calls, [CHAT])                          # one answer, from the rules, nothing lost
        self.assertEqual(len(out), 1, self.said(out))
        self.assertGreater(self.p.agent_actions.pace.backoff_until, time.monotonic() + 25 * 60)
        self.ask(FUZZY)
        self.assertEqual(len(self.runner.calls), 1)                         # paused: Claude is not asked again
        self.assertEqual(self.rows()[0]["gate"], "agent_timeout")

    def test_one_turn_at_a_time_a_busy_agent_skips(self):
        self.assertTrue(self.p.agent_actions.pace.busy.acquire(blocking=False))
        self.ask(FUZZY)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.model.calls, [FUZZY])

    def test_the_outbox_rate_limit_delays_the_file_never_drops_it(self):
        self.remake()
        self.p.outbox.rate_max = 1
        self.ask("cover page of SD-LAN-0043")                               # uses the window's one slot
        out = self.ask(FUZZY)
        self.assertEqual(len(self.runner.calls), 1)
        held = [it for it in self.p.outbox.deferred]
        self.assertEqual(len(held) + len(self.media(out)), 1)               # sent, or held for pump(): never lost


class TestKillSwitch(ActionCase):
    def test_a_stop_file_halts_before_the_agent_is_asked(self):
        self.stop_file.write_text("stop")
        out = self.ask(FUZZY)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.dry(), [])

    def test_a_stop_set_while_the_agent_thinks_executes_nothing_and_falls_back_quietly(self):
        base = self.runner

        def thinking(cmd, env, timeout, stdin):
            self.stop_file.write_text("stop")
            return base(cmd, env, timeout, stdin)
        for h in (self.p.agent_actions,):
            h.agent.runner = thinking
        out = self.ask(FUZZY)
        self.assertEqual(self.media(out), [])                               # the plan was not executed
        self.assertEqual(self.rows()[-1]["gate"], "killed")


class TestTargetGates(ActionCase):
    def test_a_reference_the_log_does_not_hold_is_never_sent_the_fixed_rules_answer(self):
        self.planned(act("send_file", ref="SD-LAN-0099"), also=["SD-LAN-0099"])
        out = self.ask(CHAT)
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.model.calls, [CHAT])
        self.assertEqual(self.rows()[-1]["plan_reason"], "unknown_ref")

    def test_a_revision_the_log_does_not_hold_is_never_sent(self):
        self.planned(act("send_file", ref="SD-LAN-0043", rev=7))
        out = self.ask(CHAT)
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.rows()[-1]["plan_reason"], "no_rev")

    def test_a_reference_no_tool_result_or_user_word_backs_is_a_guess_and_is_refused(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), search=False)     # no search ran: the agent made it up
        out = self.ask(CHAT)
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.rows()[-1]["plan_reason"], "ref_unbacked")
        self.planned(act("send_file", ref="SD-LAN-0043"), search=False)     # the user's own words name it: that is backing
        out = self.ask("send SD-LAN-0043 over when you can, thanks a lot buddy")
        self.assertEqual(len(self.media(out)), 1, self.said(out))

    def test_a_bad_kind_or_reference_word_is_declined(self):
        self.planned(act("send_file", ref="SD-LAN-0043", kind="everything"))
        self.ask(CHAT)
        self.assertEqual(self.rows()[-1]["plan_reason"], "bad_kind")

    def test_more_than_three_items_is_declined_not_trimmed(self):
        self.planned(*[act("send_file", ref=f"SD-LAN-{n:04d}") for n in (43, 44, 45, 46)],
                     also=[f"SD-LAN-{n:04d}" for n in (44, 45, 46)])
        out = self.ask(CHAT)
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.rows()[-1]["plan_verdict"], "too_many")

    def test_no_action_tool_means_the_fixed_rules_answer_and_nothing_is_sent_by_the_agent(self):
        self.runner.out = (0, plan_out(intent="status", reply=REPLY))
        out = self.ask(CHAT)
        self.assertEqual(self.model.calls, [CHAT])
        self.assertNotIn(REPLY, self.said(out))
        self.assertEqual(self.rows()[-1]["gate"], "none")

    def test_a_cache_that_is_off_hands_everything_back(self):
        self.remake(tx={"enabled": False})
        out = self.ask(FUZZY)
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.model.calls, [FUZZY])


class TestOwnedWords(ActionCase):
    def test_an_open_gate_pass_or_approval_owns_the_words_the_agent_is_not_asked(self):
        with mock.patch.object(self.p, "_pass_waiting", return_value=True):
            self.ask(FUZZY)
        self.assertEqual(self.runner.calls, [])

    def test_media_is_never_the_agents(self):
        self.p.intake(__import__("tests.zevbot.helpers", fromlist=["event"]).event(mid="img1", media="image", content="",
                                                                                   ts=self.clock.t))
        self.p.run_ready()
        self.assertEqual(self.runner.calls, [])

    def test_a_strict_complete_command_stays_with_the_fixed_rules_instantly(self):
        out = self.ask("cover page of MAT-LAN-0016")
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(len(self.media(out)), 1)
        self.remake(actions_exact_first=False)
        self.ask("cover page of SD-LAN-0043")
        self.assertEqual(len(self.runner.calls), 1)                         # unless the owner wants the agent on those too

    def test_a_bare_yes_never_runs_the_agent(self):
        self.ask("yes")
        self.assertEqual(self.runner.calls, [])


# ---------------------------------------------------------------- confirmations
class TestMultiItemConfirm(ActionCase):
    def card(self, out):
        self.assertEqual(len(out), 1, self.said(out))
        self.assertEqual(self.media(out), [])
        msg = out[0]["payload"]["message"]
        self.assertTrue(msg.splitlines()[0].endswith("*Send these 2?*"), msg)
        return msg

    def test_two_items_are_asked_first_and_sent_only_on_yes(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        out = self.ask(FUZZY)
        msg = self.card(out)
        self.assertIn("1. *SD-LAN-0043*", msg)
        self.assertIn("2. *MAT-LAN-0016* Rev 0", msg)
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(self.rows()[-1]["outcome"], "confirm_asked")
        self.bot_said(msg)                                                   # the bridge stored the card
        out = self.ask("yes")                                                # the YES sends, and only now
        self.assertEqual(len(self.media(out)), 2, self.said(out))
        self.assertEqual(len(self.runner.calls), 1)                          # a yes never asked Claude again
        self.assertEqual(self.model.calls, [])
        again = self.ask("yes")                                              # used once
        self.assertEqual(self.media(again), [])
        self.assertEqual(self.model.calls, ["yes"])

    def test_a_swipe_reply_yes_to_the_card_works_after_other_messages(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("page_count", ref="MAT-LAN-0016", rev=1))
        msg = self.card(self.ask(FUZZY))
        card_id = self.bot_said(msg)
        self.bot_said("Some later bot message.", ts_back=1)
        out = self.ask_quoting("yes please", card_id)
        self.assertEqual(len(self.media(out)), 1, self.said(out))
        self.assertTrue(any("Pages total" in m for m in self.texts(out)))    # the page count of the second item

    def test_a_yes_after_the_card_is_no_longer_the_last_message_does_nothing(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        msg = self.card(self.ask(FUZZY))
        self.bot_said(msg, ts_back=20)
        self.bot_said("Something else entirely.", ts_back=2)
        out = self.ask("yes")
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.model.calls, ["yes"])                          # the chat reads it; nothing is sent

    def test_the_confirmation_expires(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        msg = self.card(self.ask(FUZZY))
        self.bot_said(msg, ts_back=2)
        self.clock.t += 601
        self.assertEqual(self.media(self.ask("yes")), [])

    def test_a_no_or_another_message_sends_nothing(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        msg = self.card(self.ask(FUZZY))
        self.bot_said(msg)
        out = self.ask("no thanks")
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.p.agent_actions.confirms._load().get(self.p.state.hid(OWNER)) is not None, True)

    def test_one_item_with_several_files_is_confirmed_too(self):
        self.planned(act("send_file", ref="MAT-LAN-0016", rev=1, kind="fresh"))       # clean + signed
        out = self.ask(FUZZY)
        msg = out[0]["payload"]["message"]
        self.assertEqual(self.media(out), [])
        self.assertTrue(msg.splitlines()[0].endswith("*Send these 2 files?*"), msg)     # never "Send these 1?"
        self.assertNotIn("Send these 1?", msg)
        self.assertIn("2 files", msg)
        self.bot_said(msg)
        self.assertEqual(len(self.media(self.ask("yes"))), 2)

    def test_the_yes_checks_the_role_again(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        msg = self.card(self.ask(FUZZY))
        self.bot_said(msg)
        self.p.cfg["roles"][OWNER] = "dc"                                    # demoted since the card
        self.p.role_fn = lambda s, c: "dc"
        out = self.ask("yes")
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.texts(out), [TX.refused_text("en")])

    def test_a_yes_for_a_card_the_agent_did_not_send_is_left_to_the_fixed_rules(self):
        self.p.messages_db and self.bot_said("Send this? (not a confirmation of the agent)")
        self.ask("yes")
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.model.calls, ["yes"])


# ---------------------------------------------------------------- failures never lose the message
class TestFailuresFallBack(ActionCase):
    def test_every_agent_failure_leaves_exactly_the_fixed_rules_answer(self):
        bad = stream("x", subtype="error", is_error=True)
        for n, out in enumerate((None, (1, ""), (0, bad), (0, "garbage"), (0, stream("no json at all")))):
            self.remake()
            self.runner.out = out
            self.model.calls.clear()
            got = self.ask(f"{CHAT} {n}")
            self.assertEqual(len(self.model.calls), 1, n)
            self.assertEqual(len(got), 1, (n, self.said(got)))
            self.assertEqual(self.media(got), [], n)

    def test_an_exception_inside_the_agent_is_swallowed(self):
        def boom(cmd, env, timeout, stdin):
            raise RuntimeError("secret path C:\\private")
        self.p.agent_actions.agent.runner = boom
        out = self.ask(CHAT)
        self.assertEqual(self.model.calls, [CHAT])
        self.assertEqual(len(out), 1)
        self.assertNotIn("secret", self.said(out))

    def test_an_error_while_serving_is_one_failed_card_not_a_second_answer(self):
        with mock.patch.object(self.p, "_serve_transmittal", side_effect=RuntimeError("C:\\x")):
            out = self.ask(FUZZY)
        self.assertEqual(len(out), 1, self.said(out))
        self.assertEqual(out[0]["payload"]["message"], TX.failed_text("en"))
        self.assertEqual(self.model.calls, [])


# ---------------------------------------------------------------- logs
class TestLogsAreMetadataOnly(ActionCase):
    def test_a_live_row_holds_no_text_no_reply_no_number(self):
        self.ask(FUZZY)
        raw = (self.agent_dir / "shadow.jsonl").read_text(encoding="utf-8")
        for secret in (FUZZY, REPLY, OWNER.split("@")[0], "irrigation", "Rev 1"):
            self.assertNotIn(secret, raw)
        row = json.loads(raw.splitlines()[-1])
        for k in ("mode", "gate", "executed", "outcome", "plan", "action_match", "t_agent_s", "t_act_s", "latency_s", "tools"):
            self.assertIn(k, row)
        self.assertEqual((row["mode"], row["gate"], row["executed"], row["outcome"], row["handler"]),
                         ("live", "executed", True, "executed", "agent_act"))
        self.assertEqual(row["plan"], [{"tool": "send_file", "kind": "", "files": 1}])
        self.assertEqual(row["action_match"], "executed")

    def test_a_declined_turn_is_recorded_with_the_comparison_to_the_fixed_rules(self):
        self.runner.out = (0, plan_out(intent="status"))
        self.ask(CHAT)
        row = self.rows()[-1]
        self.assertEqual((row["mode"], row["executed"], row["handler"]), ("live", False, "replied"))
        self.assertIn(row["action_match"], ("both_none", "na"))

    def test_the_private_review_cache_keeps_the_text_outside_the_metadata_log(self):
        self.ask(FUZZY)
        private = (self.agent_dir / "private" / "replies.jsonl").read_text(encoding="utf-8")
        self.assertIn(FUZZY, private)
        self.assertNotIn(OWNER.split("@")[0], private)

    def test_the_report_counts_the_new_fields(self):
        self.ask(FUZZY)
        text = AG.report(AG.read_rows(self.agent_dir / "shadow.jsonl"))
        for word in ("mode live=1", "gate: executed=1", "executed: 1", "action_match", "live agent wait"):
            self.assertIn(word, text)

    def test_one_agent_turn_per_message_even_with_shadow_on(self):
        self.AGENT = {"shadow": True}
        self.remake()
        self.ask(FUZZY)
        self.ask(CHAT)
        self.p.agent_shadow.wait()
        self.assertEqual(len(self.runner.calls), 2)                          # not four: the shadow hook skips live turns
        self.assertEqual(len(self.rows()), 2)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- review round: M1, M2, M3, L4, L5, L8
class TestNoOnDemandFanOut(ActionCase):
    """M1: an agent send never starts the on-demand lookup, so no unconfirmed extra PDFs can follow."""

    def test_an_uncached_kind_is_one_card_and_the_on_demand_thread_never_runs(self):
        calls = []
        pdf = T0.make_form(self.tmp / "m43.pdf", "HVP-PLAZA-SD-LAN-NGB-KES-0043", 0, "signed").read_bytes()

        def fetch(full, key, rev, **kw):
            calls.append(key)
            return {"attachments": [(f"{full}_{rev:02d}.pdf", pdf), (f"{full}_{rev:02d}b.pdf", pdf)], "links": [], "returned": []}
        self.remake(tx={"gmail_fetch": True})
        self.p.tx_fetcher = fetch
        self.planned(act("send_file", ref="SD-LAN-0043", rev=0, kind="full"))        # the full package is not cached
        with mock.patch.object(self.p, "_serve_transmittal", wraps=self.p._serve_transmittal) as serve:
            out = self.ask(FUZZY)
        self.assertFalse(serve.call_args.kwargs["on_demand"])
        for th in list(getattr(self.p, "_od_threads", [])):
            th.join(10)
        self.p.wait_on_demand()
        everything = self.dry()
        self.assertEqual(self.media(everything), [], self.said(everything))          # no PDF at all, now or later
        self.assertEqual(calls, [])                                                  # the mail fetcher was never asked
        self.assertLessEqual(len(self.texts(out)), 1)
        self.assertNotIn(REPLY, self.said(out))

    def test_the_confirmed_items_use_the_same_no_fan_out_path(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        card = self.ask(FUZZY)[0]["payload"]["message"]
        self.bot_said(card)
        with mock.patch.object(self.p, "_serve_transmittal", wraps=self.p._serve_transmittal) as serve:
            self.ask("yes")
        self.assertEqual(serve.call_count, 2)
        self.assertTrue(all(c.kwargs["on_demand"] is False for c in serve.call_args_list))


class TestGatePassWordsAreNotTheAgents(ActionCase):
    """M2: a new gate pass request that names a reference is never swallowed by send_file."""
    GP = "I need a gate pass for the truck carrying SD-LAN-0043 materials tomorrow"

    def test_the_agent_is_not_even_asked(self):
        self.ask(self.GP)
        self.assertEqual(self.runner.calls, [])

    def test_a_plan_for_text_with_gate_pass_words_is_never_executed(self):
        with mock.patch.object(self.p.agent_actions, "prefilter", return_value=""):       # the pre-turn check is bypassed
            out = self.ask(self.GP)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.rows()[-1]["plan_reason"], "gatepass_words")
        self.assertFalse(self.rows()[-1]["executed"])

    def test_the_prefilter_words(self):
        pre = self.p.agent_actions.prefilter
        self.assertEqual(pre("admin", self.GP), "gatepass_words")
        self.assertIn(pre("admin", "approve 1016"), ("gatepass_flow", ""))               # approval attempts: the flow's
        self.assertEqual(pre("admin", FUZZY), "")
        self.assertEqual(pre("admin", "send me the comment sheet of the second one"), "")


class TestPlainChatIsNotAsked(ActionCase):
    """M3: greetings, thanks and meta questions cost no Claude turn."""

    def test_greeting_and_thanks_skip_the_agent(self):
        for text in ("hello", "thanks", "thank you", "good morning"):
            self.ask(text)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(len(self.model.calls), 4)                                       # the fixed rules answered each

    def test_a_file_page_or_watch_ask_still_reaches_the_agent(self):
        for text in (FUZZY, "how many pages is the second one", "recent ones please", "003"):
            self.ask(text)
        self.assertEqual(len(self.runner.calls), 4)

    def test_the_prefilter_classifies_chat(self):
        pre = self.p.agent_actions.prefilter
        for text in ("hello", "thanks", "thank you!"):
            self.assertEqual(pre("admin", text), "plain_chat", text)


class TestYesRules(ActionCase):
    def two(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        return self.ask(FUZZY)[0]["payload"]["message"]

    def test_l4_yes_with_a_digit_is_never_a_send_card_yes(self):
        card = self.two()
        card_id = self.bot_said(card)
        for text in ("YES 3", "yes 1016"):
            out = self.ask_quoting(text, card_id)
            self.assertEqual(self.media(out), [], text)
        out = self.ask("yes 3")
        self.assertEqual(self.media(out), [])
        self.assertEqual(len(self.runner.calls), 1)                                      # the agent was not asked about them
        self.assertEqual(len(self.media(self.ask_quoting("yes", card_id))), 2)           # the card is still there for a real yes

    def test_l5_a_swipe_yes_to_our_card_is_taken_while_a_pass_waits_and_never_forwarded(self):
        card = self.two()
        card_id = self.bot_said(card)
        with mock.patch.object(self.p, "_pass_waiting", return_value=True):
            out = self.ask_quoting("yes", card_id)
        self.assertEqual(len(self.media(out)), 2, self.said(out))
        self.assertEqual(self.model.calls, [])                                           # not forwarded anywhere else
        with mock.patch.object(self.p, "_pass_waiting", return_value=True):
            again = self.ask_quoting("yes", card_id)                                     # used once: now it is the flow's
        self.assertEqual(self.media(again), [])

    def approvals_spy(self):
        """A pass waits on the admin as CM: the approvals engine would approve any yes it is shown. Intake is exercised for real."""
        seen = []

        def intercept(event, role, cfg):
            seen.append(event["text"])
            return {"handled": True, "status": "approved", "replies": []}
        self.p.intercept = intercept
        patcher = mock.patch.object(self.p, "_approval_pending", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        return seen

    def test_a_swipe_yes_to_our_card_never_reaches_the_approvals_engine_at_intake(self):
        card = self.two()
        card_id = self.bot_said(card)
        seen = self.approvals_spy()
        out = self.ask_quoting("yes", card_id)
        self.assertEqual(seen, [])                                                       # the engine never saw it: no pass approved
        self.assertEqual(len(self.media(out)), 2, self.said(out))                        # the Send card was used
        self.assertEqual(self.model.calls, [])
        again = self.ask_quoting("yes", card_id)                                         # the card is used up: now it IS the engine's
        self.assertEqual(self.media(again), [])
        self.assertEqual(seen, ["yes"])

    def test_an_unquoted_yes_with_an_approval_pending_still_approves_and_leaves_the_card_alone(self):
        card = self.two()
        self.bot_said(card)
        seen = self.approvals_spy()
        out = self.ask("yes")
        self.assertEqual(seen, ["yes"])                                                  # as today: the pass is approved
        self.assertEqual(self.media(out), [])
        self.assertTrue(self.p.agent_actions.confirms.peek(self.p.state.hid(OWNER), card))   # the card was not consumed

    def test_a_swipe_yes_with_a_digit_or_to_another_message_still_goes_to_approvals(self):
        card = self.two()
        card_id = self.bot_said(card)
        other = self.bot_said("Some other bot message.")
        seen = self.approvals_spy()
        self.ask_quoting("yes 3", card_id)
        self.ask_quoting("yes", other)
        self.assertEqual(seen, ["yes 3", "yes"])
        self.assertTrue(self.p.agent_actions.confirms.peek(self.p.state.hid(OWNER), card))

    def test_l5_an_unquoted_yes_while_a_pass_waits_is_left_to_the_flow(self):
        card = self.two()
        self.bot_said(card)
        with mock.patch.object(self.p, "_pass_waiting", return_value=True):
            out = self.ask("yes")
        self.assertEqual(self.media(out), [])
        self.assertEqual(len(self.runner.calls), 1)


class TestOnceSentNeverAnsweredTwice(ActionCase):
    """L8: after an attempt the message is the agent's, even when something raises."""

    def test_an_error_while_executing_does_not_let_the_fixed_rules_answer_too(self):
        with mock.patch.object(self.p.agent_actions, "_run_items", side_effect=RuntimeError("C:\\x")):
            out = self.ask(FUZZY)
        self.assertEqual(self.model.calls, [])
        self.assertEqual(self.media(out), [])
        self.assertEqual(self.rows()[-1]["outcome"], "executed")

    def test_an_error_while_asking_for_confirmation_does_not_let_the_fixed_rules_answer_too(self):
        self.planned(act("send_file", ref="SD-LAN-0043"), act("send_file", ref="MAT-LAN-0016", rev=0))
        with mock.patch.object(AA.Confirms, "put", side_effect=OSError("disk")):
            self.ask(FUZZY)
        self.assertEqual(self.model.calls, [])
