"""WhatsApp ban safety for the bot number: human-like pacing per chat, no identical bulk notes, and a live
benchmark that can never send over WhatsApp."""
import shutil
import tempfile
import unittest
from pathlib import Path

from bench import live
from zevbot.bridge import BridgeClient
from zevbot.config import DEFAULTS
from zevbot.outbox import FAILURE_TEXT

from tests.zevbot.helpers import OWNER, SECOND
from tests.zevbot.test_outbox import OutboxCase


class TestPacing(OutboxCase):
    def test_default_is_one_to_three_seconds(self):
        self.assertEqual(DEFAULTS["send_pacing_s"], [1.0, 3.0])

    def test_second_send_to_the_same_chat_waits_a_random_gap(self):
        ob = self.outbox(self.live_cfg(send_pacing_s=[1, 3]))
        self.assertEqual(self.send_one(ob, key="a", age=1)["status"], "sent")
        self.assertEqual(self.send_one(ob, key="b", age=1)["reason"], "paced")
        self.assertEqual(self.send_one(ob, key="c", recipient=SECOND, age=1)["status"], "sent")   # other chats free
        self.clock.t += 0.9
        ob.pump()
        self.assertEqual(len(self.stub.sends), 2)            # still inside the minimum 1 s gap
        self.clock.t += 2.2
        ob.pump()
        self.assertEqual(len(self.stub.sends), 3)            # after at most 3 s it goes, in order
        self.assertEqual(self.state.outbox_get("b")["status"], "sent")

    def test_pacing_never_drops_and_keeps_order(self):
        ob = self.outbox(self.live_cfg(send_pacing_s=[1, 1]))
        for i in range(4):
            self.send_one(ob, key=f"p{i}", text=f"p{i}", age=1)
        for _ in range(4):
            self.clock.t += 1.01
            ob.pump()
        self.assertEqual([x["body"]["message"] for x in self.stub.sends], ["p0", "p1", "p2", "p3"])

    def test_dry_run_is_not_paced(self):
        ob = self.outbox(self.cfg(send_pacing_s=[1, 3]))
        self.assertEqual([self.send_one(ob, key=f"d{i}", age=1)["status"] for i in range(2)], ["dry_run", "dry_run"])


class TestNoBulkNotes(OutboxCase):
    def test_failure_notes_are_capped_per_hour(self):
        ob = self.outbox(self.live_cfg(failure_note={"max_per_hour": 1}))
        for i, who in enumerate((OWNER, SECOND)):
            self.stub.send_status = 500
            ob.enqueue(who, "Synthetic reply.", f"f{i}", self.clock() - 5)
            ob.flush()
        self.stub.send_status = 200
        ob.notify_failures()
        notes = [x for x in self.stub.sends if x["body"]["message"] == FAILURE_TEXT["en"]]
        self.assertEqual(len(notes), 1)                       # the same line never goes to many chats at once


class TestLiveBenchNeverSends(unittest.TestCase):
    def test_bridge_sends_raise_during_the_live_run(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        tried = []

        class SneakyResponder:
            def answer(self, jid, text):
                from zevbot.responder import Answer
                try:
                    BridgeClient("127.0.0.1", 9).send_text(jid, "hi")
                except live.BenchSendRefused:
                    tried.append("refused")
                return Answer("ok", "Hello.")
        cases = [{"id": "c0", "text": "hi", "lang": "en", "intent": "CHAT", "attachments": [], "tags": [],
                  "expect": {"behavior": "answer"}}]
        live.run({}, cases, {}, tmp, max_cases=1, workers=1, interval_s=0, responder=SneakyResponder())
        self.assertEqual(tried, ["refused"])
        self.assertNotEqual(BridgeClient.send_text.__name__, "refuse")   # restored afterwards
