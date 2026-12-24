"""Review of fix-mediums, B1 (M17): only the vetted spoken "yes" signs; no other voice note does. Synthetic only."""
from __future__ import annotations

from tests.zevbot import test_admin_sign_review as TR
from tests.zevbot.helpers import OWNER, event
from tests.zevbot.test_admin_sign_review import _varint
from tests.zevbot.test_voice import FakeTranscriber, ogg_opus, tr


def audio_raw(forwarded: bool) -> bytes:
    def ld(field, payload):
        return _varint((field << 3) | 2) + _varint(len(payload)) + payload
    ctx = _varint(22 << 3) + _varint(1)                          # ContextInfo.isForwarded = true
    return ld(8, ld(17, ctx)) if forwarded else bytes([(8 << 3) | 2, 1]) + b"x"


class OnlyTheVettedYesSigns(TR.ConfirmCase):
    def setUp(self):
        super().setUp()
        self.cfg["voice"] = {"enabled": True}
        self.p, self.ob = self.pilot(self.cfg, self.model, messages_db=self.msgs, jobs=self.jobstore("v.db"))

    def note(self, mid, words, conf=0.95, forwarded=False):
        self.mstub.add(mid, OWNER, ogg_opus(5.0), "audio/ogg", "audio", f"{mid}.ogg")
        self.p.voice.tr = FakeTranscriber([tr(words, conf=conf)])
        self.clock.t += 5
        self.row(mid, "", "audio", raw=audio_raw(forwarded))
        n = len(self.dry())
        self.p.handle(event(chat=OWNER, mid=mid, media="audio", content="", ts=self.clock.t - 1))
        return self.dry()[n:]

    def signed_after(self, words, conf=0.95, forwarded=False):
        self.send("PDF1", "Pass 1035, CM signed", media="document")
        self.bot_said(self.note("V1", "Please put RE sign")[0]["payload"]["message"], "BOT-V")
        self.note("V2", words, conf=conf, forwarded=forwarded)
        return len(list(self.out.rglob("*.pdf")))

    def test_b1_a_forwarded_send_it_does_not_sign(self):
        self.assertEqual(self.signed_after("send it", forwarded=True), 0)

    def test_b1_a_forwarded_correct_does_not_sign(self):
        self.assertEqual(self.signed_after("correct", conf=0.3, forwarded=True), 0)

    def test_b1_a_badly_heard_go_ahead_does_not_sign(self):
        self.assertEqual(self.signed_after("go ahead", conf=0.3), 0)

    def test_b1_a_badly_heard_okay_please_does_not_sign(self):
        self.assertEqual(self.signed_after("okay please", conf=0.3), 0)

    def test_b1_the_senders_own_clear_yes_signs(self):
        self.assertEqual(self.signed_after("yes"), 1)
