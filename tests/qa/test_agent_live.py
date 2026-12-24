"""QA scenarios for the Claude-first agent ACTING live (agent.actions = live, zevbot/agent_actions.py).

1. An admin asks loosely for a file: ONE PDF with its caption, nothing else, and the same file and caption the fixed rules
   send (the agent is only the reader, the code path is the same).
2. An admin asks for two items: ONE "Send these 2? Reply YES" card and no file; the YES sends them; a second YES sends
   nothing; the agent is not asked again for the YES.
3. The agent is wrong or unavailable: the fixed rules answer, once, as if the agent did not exist.

Synthetic MASTER LOGS rows and generated PDFs, a mocked `claude` child, the dry-run outbox. No WhatsApp send, no network,
no `claude -p`, no real number."""
from __future__ import annotations

import unittest

from zevbot import transmittals as TX
from tests.zevbot import test_agent_actions as AC
from tests.zevbot.helpers import OWNER


class TestAdminAsksTheAgentLive(AC.ActionCase):
    def test_scenario_1_one_pdf_with_a_caption_and_nothing_else(self):
        out = self.ask(AC.FUZZY)
        self.assertEqual(len(out), 1, self.said(out))
        pdf = out[0]["payload"]
        self.assertTrue(pdf.get("media_path"), pdf)
        self.assertTrue(pdf["media_path"].lower().endswith(".pdf"), pdf)
        cap = self.caption(out[0])
        self.assertTrue(cap.startswith("\U0001F58B"), cap)                       # the house caption: a bold heading first
        self.assertIn("*Ref:* HVP-PLAZA-SD-LAN-NGB-KES-0043 Rev 0", cap)
        self.assertIn("Under review", cap)                                       # the log's own status, never the agent's
        self.assertEqual(self.p.style_problems, [])
        self.assertEqual(self.texts(out), [])                                    # no text beside the file, before or after
        self.assertNotIn(AC.REPLY, self.said(out))
        self.assertEqual(self.model.calls, [])
        # the fixed rules, asked the exact words, send the very same caption
        self.remake(actions="off")
        fixed = self.ask("cover page of SD-LAN-0043")
        self.assertEqual(self.caption(out[0]), self.caption(fixed[0]))

    def test_scenario_2_two_items_are_confirmed_then_sent_once(self):
        self.planned(AC.act("send_file", ref="SD-LAN-0043"), AC.act("send_file", ref="MAT-LAN-0016", rev=1))
        ask = self.ask(AC.FUZZY)
        self.assertEqual((len(ask), self.media(ask)), (1, []), self.said(ask))
        card = ask[0]["payload"]["message"]
        self.assertEqual(card.splitlines()[0], "\U0001F4CE *Send these 2?*")
        self.assertEqual(card.splitlines()[-1], "_Reply YES to send them._")
        self.bot_said(card)
        sent = self.ask("YES")
        self.assertEqual(len(self.media(sent)), 2, self.said(sent))
        self.assertEqual(self.texts(sent), [])                                   # files with captions, no extra text
        self.assertEqual(len(self.runner.calls), 1)                              # the YES never went to Claude
        self.assertEqual(self.media(self.ask("YES")), [])                        # used once
        self.assertEqual(self.p.style_problems, [])

    def test_scenario_3_a_wrong_or_missing_agent_changes_nothing_for_the_admin(self):
        self.planned(AC.act("send_file", ref="SD-LAN-0099"), also=["SD-LAN-0099"])       # a reference the log does not hold
        out = self.ask(AC.CHAT)
        self.assertEqual((len(out), self.media(out)), (1, []), self.said(out))
        self.assertEqual(self.model.calls, [AC.CHAT])                            # the chat answered, exactly as without the agent
        self.runner.out = None                                                   # Claude times out
        out = self.ask(AC.CHAT + " please")
        self.assertEqual(len(out), 1, self.said(out))
        self.assertEqual(self.model.calls, [AC.CHAT, AC.CHAT + " please"])

    def test_the_other_listed_role_is_refused_like_the_fixed_rules_do_and_the_admin_is_not(self):
        refused = self.ask(AC.FUZZY, AC.SECOND)
        self.assertEqual(self.texts(refused), [TX.refused_text("en")])
        self.assertEqual(len(self.media(self.ask(AC.FUZZY + " now", OWNER))), 1)


if __name__ == "__main__":
    unittest.main()
