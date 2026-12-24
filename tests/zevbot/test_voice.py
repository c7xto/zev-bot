"""Voice notes (zevbot/voice.py, docs/VOICE.md). Synthetic only: the Ogg/Opus bytes are built here (valid headers, no
audio), the speech model is a fake, the bridge is the loopback stub. Nothing loads faster-whisper or touches a GPU.

Covered: settings, the Ogg duration reader, the model lifecycle (lazy, warm, idle unload, CPU fallback, one at a
time, time budget), the house-style cards, a note routed through the pilot exactly like typed text (model path and
gate pass flow), the low-confidence "I heard ... yes" card, limits, temp-file cleanup, permissions, disabled config.
"""
from __future__ import annotations

import json
import sqlite3
import struct
import threading
import time
import unittest
from datetime import datetime

from zevbot import housestyle as HS
from zevbot import router as RT
from zevbot import voice as VC
from zevbot.media import media_settings
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, SECOND, STRANGER, TZ, FakeResponder, event
from tests.zevbot.test_media_support import MediaCase, make_messages_db
from tests.zevbot.test_release_fixes import T as GPT


# ---------- synthetic audio and fakes ----------
def _page(htype: int, granule: int, seq: int, payload: bytes) -> bytes:
    segs = [255] * (len(payload) // 255) + [len(payload) % 255]
    return (b"OggS" + bytes([0, htype]) + struct.pack("<qIII", granule, 1, seq, 0) + bytes([len(segs)]) + bytes(segs)
            + payload)


def ogg_opus(seconds: float, pre_skip: int = 312, tail: bytes = b"\x00" * 24) -> bytes:
    """A structurally valid Ogg/Opus file of the given length (headers and one empty packet, no real audio)."""
    head = b"OpusHead" + bytes([1, 1]) + struct.pack("<HIhB", pre_skip, 16000, 0, 0)
    tags = b"OpusTags" + struct.pack("<I", 4) + b"test" + struct.pack("<I", 0)
    return (_page(2, 0, 0, head) + _page(0, 0, 1, tags)
            + _page(4, int(seconds * VC.OPUS_RATE) + pre_skip, 2, tail))


def tr(text="what is the status of RFI 12", conf=0.9, lang="en", lang_p=0.99, dur=5.0, speech=True, engine="") -> VC.Transcript:
    return VC.Transcript(text, lang, lang_p, conf, dur, speech, engine)


class FakeTranscriber:
    """Stands in for zevbot.voice.Transcriber at the pilot level."""
    device = "cuda"

    def __init__(self, results=None):
        self.results = list(results or [tr()])
        self.calls: list[dict] = []
        self.unloaded = 0
        self.idle_checks = 0

    def transcribe(self, path):
        import os
        self.calls.append({"existed": os.path.isfile(path), "name": os.path.basename(str(path))})
        r = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(r, Exception):
            raise r
        return r

    def maybe_unload(self):
        self.idle_checks += 1
        return False

    def unload(self):
        self.unloaded += 1


class FakeSeg:
    def __init__(self, text, start=0.0, end=2.0, avg_logprob=-0.2, no_speech_prob=0.01):
        self.text, self.start, self.end = text, start, end
        self.avg_logprob, self.no_speech_prob = avg_logprob, no_speech_prob


class FakeInfo:
    def __init__(self, language="en", language_probability=0.98):
        self.language, self.language_probability = language, language_probability


class FakeModel:
    def __init__(self, segs=None, info=None, boom=None, gate=None, on_segment=None):
        self.segs = segs if segs is not None else [FakeSeg("hello there")]
        self.info = info or FakeInfo()
        self.boom, self.gate, self.on_segment = boom, gate, on_segment
        self.calls = 0

    def transcribe(self, audio, **kw):
        self.calls += 1
        self.kw = kw
        if self.boom:
            raise self.boom
        if self.gate:
            self.gate.wait(5)

        def gen():
            for s in self.segs:
                if self.on_segment:
                    self.on_segment()
                yield s
        return gen(), self.info


def quiet(fn):
    """A thread target that ignores the VoiceError a deliberately stalled transcription ends with."""
    def run():
        try:
            fn()
        except VC.VoiceError:
            pass
    return run


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def enabled_settings(**kw) -> VC.VoiceSettings:
    media = media_settings({"media": {"enabled": True}, "paths": {"work_dir": "../w"}})
    cfg = {"voice": {"enabled": True, **kw}}
    return VC.voice_settings(cfg, media)


def make_transcriber(factory=None, cuda=1, loader=None, clock=None, **kw) -> VC.Transcriber:
    return VC.Transcriber(enabled_settings(**kw), factory=factory, cuda_count=lambda: cuda,
                          loader=loader or (lambda p, n=None: ([0.0], 5.0)), clock=clock or FakeClock(), auto_unload=False)


# ---------- settings ----------
class TestSettings(unittest.TestCase):
    def test_off_by_default_and_needs_media(self):
        media_on = media_settings({"media": {"enabled": True}, "paths": {"work_dir": "../w"}})
        media_off = media_settings({})
        self.assertFalse(VC.voice_settings({}, media_on).enabled)
        self.assertEqual(VC.voice_settings({}, media_on).reason, "voice_disabled")
        self.assertFalse(VC.voice_settings({"voice": {"enabled": "true"}}, media_on).enabled)   # only the boolean true
        s = VC.voice_settings({"voice": {"enabled": True}}, media_off)
        self.assertFalse(s.enabled)
        self.assertEqual(s.reason, "media_disabled")
        self.assertTrue(VC.voice_settings({"voice": {"enabled": True}}, media_on).enabled)

    def test_defaults_and_clamps(self):
        s = enabled_settings()
        self.assertEqual((s.model, s.device, s.max_seconds), ("small", "auto", 180))
        self.assertFalse(s.allow_download)
        s = enabled_settings(model="medium", device="cpu", max_seconds=99999, time_budget_s=-4, min_confidence=7)
        self.assertEqual((s.model, s.device, s.max_seconds, s.time_budget_s, s.min_confidence),
                         ("medium", "cpu", 600, 5, 1))
        s = enabled_settings(model="../../evil model", device="tpu", language="english", max_seconds="x")
        self.assertEqual((s.model, s.device, s.language, s.max_seconds), ("small", "auto", None, 180))
        self.assertEqual(enabled_settings(language="ar").language, "ar")


# ---------- the Ogg reader ----------
class TestOggSeconds(unittest.TestCase):
    def test_duration_from_headers(self):
        self.assertAlmostEqual(VC.ogg_opus_seconds(ogg_opus(5.0)), 5.0, places=3)
        self.assertAlmostEqual(VC.ogg_opus_seconds(ogg_opus(185.5)), 185.5, places=3)
        self.assertEqual(VC.ogg_opus_seconds(ogg_opus(0.0)), 0.0)

    def test_not_opus_or_damaged_is_none(self):
        for bad in (b"", b"RIFF" + b"\0" * 40, b"OggS" + b"\0" * 40, ogg_opus(3)[:30]):
            self.assertIsNone(VC.ogg_opus_seconds(bad))

    def test_payload_that_holds_the_page_marker_is_skipped(self):
        data = ogg_opus(7.0, tail=b"xx" + b"OggS" + b"\x01" * 30)       # fake marker (version byte 1) inside the payload
        self.assertAlmostEqual(VC.ogg_opus_seconds(data), 7.0, places=3)


# ---------- the model lifecycle ----------
class TestTranscriber(unittest.TestCase):
    def test_lazy_load_warm_and_idle_unload(self):
        made, clock = [], FakeClock()
        t = make_transcriber(lambda s, d, c: made.append((d, c)) or FakeModel(), clock=clock, idle_unload_s=60)
        self.assertFalse(t.loaded)
        self.assertEqual(made, [])                                   # nothing loaded at start-up
        t.transcribe("a.ogg")
        clock.t += 30
        t.transcribe("b.ogg")
        self.assertEqual(len(made), 1)                               # kept warm between notes
        self.assertTrue(t.loaded)
        clock.t += 59
        self.assertFalse(t.maybe_unload())                           # 59 s since the last note: still warm
        clock.t += 2
        self.assertTrue(t.maybe_unload())
        self.assertFalse(t.loaded)
        t.transcribe("c.ogg")
        self.assertEqual(len(made), 2)                               # loads again on demand

    def test_unload_never_runs_during_a_transcription(self):
        clock, gate = FakeClock(), threading.Event()
        model = FakeModel(gate=gate)
        t = make_transcriber(lambda s, d, c: model, clock=clock, idle_unload_s=1)
        th = threading.Thread(target=quiet(lambda: t.transcribe("a.ogg")))
        th.start()
        for _ in range(100):
            if t.busy:
                break
            time.sleep(0.01)
        clock.t += 500
        self.assertFalse(t.maybe_unload())
        gate.set()
        th.join(5)
        self.assertTrue(t.loaded)

    def test_cuda_float16_when_present_cpu_int8_when_not(self):
        got = []
        make_transcriber(lambda s, d, c: got.append((d, c)) or FakeModel(), cuda=1).transcribe("a")
        make_transcriber(lambda s, d, c: got.append((d, c)) or FakeModel(), cuda=0).transcribe("a")
        make_transcriber(lambda s, d, c: got.append((d, c)) or FakeModel(), cuda=1, device="cpu").transcribe("a")
        self.assertEqual(got, [("cuda", "float16"), ("cpu", "int8"), ("cpu", "int8")])

    def test_cuda_load_failure_falls_back_to_cpu(self):
        got = []

        def factory(s, d, c):
            got.append((d, c))
            if d == "cuda":
                raise RuntimeError("no cuda")
            return FakeModel()
        t = make_transcriber(factory)
        self.assertEqual(t.transcribe("a").text, "hello there")
        self.assertEqual(got, [("cuda", "float16"), ("cpu", "int8")])
        self.assertEqual(t.device, "cpu")

    def test_cuda_run_failure_retries_on_cpu_and_stays_there(self):
        got = []

        def factory(s, d, c):
            got.append(d)
            return FakeModel(boom=RuntimeError("cublas64_12.dll not found")) if d == "cuda" else FakeModel()
        t = make_transcriber(factory)
        self.assertEqual(t.transcribe("a").text, "hello there")
        t.transcribe("b")
        self.assertEqual(got, ["cuda", "cpu"])                       # one retry, then CPU only (no CUDA retry per note)

    def test_failures_become_voice_errors(self):
        t = make_transcriber(lambda s, d, c: FakeModel(boom=ValueError("x")), cuda=0)
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")
        self.assertEqual(cm.exception.reason, "failed")

        def missing(s, d, c):
            raise type("LocalEntryNotFoundError", (Exception,), {})("not cached")
        with self.assertRaises(VC.VoiceError) as cm:
            make_transcriber(missing, cuda=0).transcribe("a")
        self.assertEqual(cm.exception.reason, "model_missing")

    def test_too_long_audio_is_refused_before_the_model_loads(self):
        made = []
        t = make_transcriber(lambda s, d, c: made.append(1) or FakeModel(), loader=lambda p, n=None: ([0.0], 181.0))
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")
        self.assertEqual(cm.exception.reason, "too_long")
        self.assertEqual(made, [])

    def test_only_one_transcription_at_a_time(self):
        gate, active, peak, lock = threading.Event(), [0], [0], threading.Lock()

        def enter():
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])

        def leave():
            with lock:
                active[0] -= 1
        model = FakeModel(gate=gate, on_segment=lambda: (enter(), time.sleep(0.02), leave()))
        t = VC.Transcriber(enabled_settings(time_budget_s=30), factory=lambda s, d, c: model, cuda_count=lambda: 0,
                           loader=lambda p, n=None: ([0.0], 5.0), auto_unload=False)
        out = []
        ths = [threading.Thread(target=lambda: out.append(t.transcribe("a").text)) for _ in range(3)]
        for th in ths:
            th.start()
        time.sleep(0.1)
        gate.set()
        for th in ths:
            th.join(10)
        self.assertEqual(out, ["hello there"] * 3)
        self.assertEqual(peak[0], 1)

    def test_a_second_note_gets_busy_when_the_first_keeps_the_model_for_the_whole_budget(self):
        gate = threading.Event()
        model = FakeModel(gate=gate)
        t = VC.Transcriber(enabled_settings(time_budget_s=5), factory=lambda s, d, c: model, cuda_count=lambda: 0,
                           loader=lambda p, n=None: ([0.0], 5.0), auto_unload=False)
        t.s = VC.VoiceSettings(**{**t.s.__dict__, "time_budget_s": 0.2})
        first = threading.Thread(target=quiet(lambda: t.transcribe("a")))
        first.start()
        for _ in range(100):
            if t.busy:
                break
            time.sleep(0.01)
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("b")
        self.assertEqual(cm.exception.reason, "busy")
        gate.set()
        first.join(5)

    def test_time_budget_stops_between_segments(self):
        clock = FakeClock()
        model = FakeModel(segs=[FakeSeg("one"), FakeSeg("two"), FakeSeg("three")], on_segment=lambda: setattr(clock, "t", clock.t + 20))
        t = make_transcriber(lambda s, d, c: model, clock=clock, time_budget_s=45)
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")
        self.assertEqual(cm.exception.reason, "timeout")

    def test_confidence_and_silence(self):
        segs = [FakeSeg("Send me the log", 0, 4, avg_logprob=-0.2), FakeSeg("please", 4, 5, avg_logprob=-0.6)]
        r = make_transcriber(lambda s, d, c: FakeModel(segs=segs)).transcribe("a")
        self.assertEqual(r.text, "Send me the log please")
        self.assertAlmostEqual(r.confidence, 0.6065 * 0 + pow(2.718281828, (-0.2 * 4 + -0.6 * 1) / 5), places=3)
        self.assertTrue(r.speech)
        silent = make_transcriber(lambda s, d, c: FakeModel(segs=[FakeSeg("Thanks.", no_speech_prob=0.95)])).transcribe("a")
        self.assertFalse(silent.speech)
        empty = make_transcriber(lambda s, d, c: FakeModel(segs=[])).transcribe("a")
        self.assertEqual((empty.text, empty.speech, empty.confidence), ("", False, 0.0))

    def test_idle_unload_zero_frees_the_model_after_every_note(self):
        t = make_transcriber(lambda s, d, c: FakeModel(), idle_unload_s=0)
        t.transcribe("a")
        self.assertFalse(t.loaded)

    def test_cuda_dll_search_only_returns_folders_that_hold_the_dll(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "cublas64_12.dll").write_bytes(b"x")
            self.assertEqual(VC._cuda_dirs([d, str(Path(d) / "missing")])[:1], [d])
        self.assertNotIn("zzz-not-there", VC._cuda_dirs(["zzz-not-there"]))


# ---------- the cards ----------
class TestCards(unittest.TestCase):
    def test_every_card_is_in_the_house_style(self):
        for lang in ("en", "ar"):
            for kind in VC.CARDS[lang]:
                text = VC.card(kind, lang, heard="what is the status of RFI 12 * with stars_and_underscores" if kind == "heard" else "")
                self.assertEqual(HS.problems(text), [], (lang, kind, text))
                self.assertEqual(text.split("\n")[0].split(" ")[0], VC.ICON_VOICE)

    def test_heard_card_shape(self):
        lines = VC.card("heard", "en", heard="send me the latest R F I log").split("\n")
        self.assertEqual(lines[0], f"{VC.ICON_VOICE} *Voice note*")
        self.assertEqual(lines[1], f"{VC.ICON_HEARD} *I heard:* send me the latest R F I log")
        self.assertEqual(lines[-1], "_Reply yes to continue, or type it._")

    def test_long_transcript_is_cut_not_the_card(self):
        text = VC.card("heard", "en", heard="word " * 400)
        self.assertLessEqual(len(text), HS.MAX_CHARS)
        self.assertEqual(HS.problems(text), [])

    def test_too_long_card_names_the_limit(self):
        self.assertIn("3 min", VC.card("too_long", "en", max_seconds=180))
        self.assertIn("90 s", VC.card("too_long", "en", max_seconds=90))

    def test_the_card_yes_is_a_yes(self):
        from zevbot.transmittals import is_yes
        self.assertTrue(is_yes("yes"))
        self.assertTrue(is_yes("نعم"))

    def test_proposals_are_matched_whole_used_once_and_expire(self):
        import tempfile
        from pathlib import Path
        from tests.zevbot.helpers import Clock
        clock = Clock()
        with tempfile.TemporaryDirectory() as d:
            p = VC.VoiceProposals(Path(d) / "vp.json", clock=clock)
            card = VC.card("heard", "en", heard="send the log")
            p.put("k", VC.VoiceAsk("send the log", "en"), card)
            self.assertIsNone(p.find("k", "some other bot message"))
            self.assertIsNone(p.find("other", card))
            hit = p.find("k", card.replace("*", ""))                 # the phone shows the text without the markup
            self.assertEqual(hit[1], VC.VoiceAsk("send the log", "en"))
            p.consume("k", hit[0])
            self.assertIsNone(p.find("k", card))
            p.put("k", VC.VoiceAsk("again", "en"), card)
            clock.t += VC.PROPOSAL_TTL_S + 1
            self.assertIsNone(p.find("k", card))
            (Path(d) / "vp.json").write_text("{not json", encoding="utf-8")
            self.assertIsNone(p.find("k", card))                     # a damaged file is empty, not a crash


# ---------- through the pilot ----------
def db_ts(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, TZ).strftime("%Y-%m-%d %H:%M:%S") + ".123456789+04:00"


class VoiceCase(MediaCase):
    def voice_cfg(self, **voice):
        return self.mcfg(media={"album_window_s": 0}, voice={"enabled": True, **voice})

    def note(self, p, mid="V1", who=OWNER, data=None, seconds=5.0):
        self.mstub.add(mid, who, data if data is not None else ogg_opus(seconds), "audio/ogg", "audio", f"{mid}.ogg")
        return p.handle(event(chat=who, mid=mid, media="audio", content="", ts=self.clock.t - 1))

    def leftovers(self):
        return [p for p in self.work.rglob("*") if p.is_file()]


class TestPilotVoice(VoiceCase):
    def test_a_note_is_handled_exactly_like_the_typed_text(self):
        typed_model = FakeResponder("Status answer.")
        pt, _ = self.pilot(self.mcfg(), typed_model)
        pt.handle(event(chat=OWNER, mid="T1", content="what is the status of RFI 12", ts=self.clock.t - 1))

        fake, ft = FakeResponder("Status answer."), FakeTranscriber([tr("what is the status of RFI 12")])
        p, _ = self.pilot(self.voice_cfg(), fake, jobs=self.jobstore("voice.db"))
        p.voice.tr = ft
        self.note(p)
        self.assertEqual(fake.calls, typed_model.calls)              # the model sees the same text as for the typed message
        self.assertEqual(self.dry_texts()[-1], "Status answer.")
        self.assertEqual(len(ft.calls), 1)
        self.assertTrue(ft.calls[0]["existed"])
        self.assertEqual(self.mstub.downloads, [{"message_id": "V1", "chat_jid": OWNER}])   # the bridge's own download API
        self.assertEqual(self.leftovers(), [])                       # the audio file is gone
        self.assertEqual(p.style_problems, [])

    def test_no_transcript_echo_when_confident(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake, )
        p.voice.tr = FakeTranscriber([tr("send me the latest RFI log", conf=0.9)])
        self.note(p)
        self.assertEqual(self.dry_texts(), ["ok"])                   # one message: the answer, no "I heard"

    def test_transcript_goes_through_the_router_like_a_caption_free_text(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber([tr("what is the status of RFI 12")])
        self.note(p)
        route_log = [j for j in p.jobs.jobs()]
        self.assertEqual(route_log[0]["state"], "done")
        self.assertEqual(fake.calls[0][0], OWNER)

    def test_low_confidence_sends_one_card_and_yes_continues(self):
        fake = FakeResponder("Status answer.")
        mdb = self.tmp / "messages.db"
        p, _ = self.pilot(self.voice_cfg(), fake, messages_db=mdb)
        p.voice.tr = FakeTranscriber([tr("send me the latest R F I log", conf=0.1)])
        self.note(p)
        self.assertEqual(fake.calls, [])                             # nothing runs on a doubtful transcript
        texts = self.dry_texts()
        self.assertEqual(len(texts), 1)
        card = texts[0]
        self.assertEqual(card, VC.card("heard", "en", heard="send me the latest R F I log"))
        self.assertEqual(HS.problems(card), [])
        self.assertEqual(p.style_problems, [])
        self.assertEqual(self.leftovers(), [])
        # the phone: the bot's card is its last message; the user answers "yes"
        make_messages_db(mdb, [("B1", OWNER, "000000000000", card.replace("*", ""), db_ts(self.clock.t - 5), 1, "", "")])
        self.clock.t += 3
        p.handle(event(chat=OWNER, mid="Y1", content="yes", ts=self.clock.t - 1))
        self.assertEqual(fake.calls, [(OWNER, "send me the latest R F I log")])
        self.assertEqual(self.dry_texts()[-1], "Status answer.")
        # used once: a second yes does nothing
        p.handle(event(chat=OWNER, mid="Y2", content="yes", ts=self.clock.t - 1))
        self.assertEqual(len(fake.calls), 2)                         # the plain "yes" went to the model as chat, not the note

    def test_yes_without_a_card_is_just_a_yes(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber()
        p.handle(event(chat=OWNER, mid="Y1", content="yes", ts=self.clock.t - 1))
        self.assertEqual([c[1] for c in fake.calls], ["yes"])

    def test_the_voice_note_that_is_itself_unsure_does_not_confirm_by_itself(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber([tr("yes", conf=0.1)])
        self.note(p)
        self.assertEqual(fake.calls, [])
        self.assertEqual(len(self.dry_texts()), 1)                   # a card, nothing else

    def test_arabic_note_gets_an_arabic_card(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber([tr("ارسل لي آخر سجل", conf=0.1, lang="ar")])
        self.note(p)
        card = self.dry_texts()[0]
        self.assertEqual(card, VC.card("heard", "ar", heard="ارسل لي آخر سجل"))
        self.assertEqual(HS.problems(card), [])

    def test_unclear_and_empty_audio_get_one_type_it_card(self):
        for i, result in enumerate((tr("", conf=0.0, speech=False), tr("Thanks.", conf=0.4, speech=False),
                                    tr("...", conf=0.5))):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("ok")
            p, _ = self.pilot(self.voice_cfg(), fake)
            p.voice.tr = FakeTranscriber([result])
            self.note(p, mid=f"U{i}")
            self.assertEqual(fake.calls, [])
            self.assertEqual(self.dry_texts(), [VC.card("unclear", "en")])
            self.assertEqual(p.style_problems, [])
            self.assertEqual(self.leftovers(), [])

    def test_a_note_over_the_limit_is_refused_before_transcribing(self):
        fake, ft = FakeResponder("ok"), FakeTranscriber()
        p, _ = self.pilot(self.voice_cfg(max_seconds=180), fake)
        p.voice.tr = ft
        self.note(p, seconds=181)
        self.assertEqual(ft.calls, [])
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.dry_texts(), [VC.card("too_long", "en", max_seconds=180)])
        self.assertEqual(self.leftovers(), [])

    def test_a_note_just_under_the_limit_is_transcribed(self):
        fake, ft = FakeResponder("ok"), FakeTranscriber([tr("hello")])
        p, _ = self.pilot(self.voice_cfg(max_seconds=180), fake)
        p.voice.tr = ft
        self.note(p, seconds=179)
        self.assertEqual(len(ft.calls), 1)

    def test_oversized_bytes_and_unreadable_files_never_reach_the_model(self):
        fake, ft = FakeResponder("ok"), FakeTranscriber()
        p, _ = self.pilot(self.voice_cfg(max_bytes=20000), fake)
        p.voice.tr = ft
        self.note(p, mid="BIG", data=ogg_opus(5, tail=b"\x00" * 30000))
        self.note(p, mid="BAD", data=b"OggS" + b"\x00" * 60)          # an Ogg that is not Opus: no duration to check
        self.assertEqual(ft.calls, [])
        self.assertEqual(self.dry_texts(), [VC.card("too_long", "en", max_seconds=180), VC.card("unclear", "en")])
        self.assertEqual(self.leftovers(), [])

    def test_model_trouble_is_one_card_and_the_file_is_still_deleted(self):
        for i, err in enumerate((VC.VoiceError("busy"), VC.VoiceError("timeout"), VC.VoiceError("model_missing"),
                                 RuntimeError("boom"))):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("ok")
            p, _ = self.pilot(self.voice_cfg(), fake)
            p.voice.tr = FakeTranscriber([err])
            self.note(p, mid=f"E{i}")
            expect = VC.card("busy" if i == 0 else "failed", "en")
            self.assertEqual(self.dry_texts(), [expect], i)
            self.assertEqual(fake.calls, [])
            self.assertEqual(self.leftovers(), [], i)

    def test_a_failed_download_gets_the_download_card(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber()
        p.handle(event(chat=OWNER, mid="NOPE", media="audio", content="", ts=self.clock.t - 1))   # the stub has no such media
        self.assertEqual(self.dry_texts(), [VC.card("download", "en")])
        self.assertEqual(p.voice.tr.calls, [])

    def test_disabled_config_leaves_voice_notes_as_before(self):
        for voice in (None, {"enabled": False}, {"enabled": "yes"}):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("ok")
            over = {} if voice is None else {"voice": voice}
            p, _ = self.pilot(self.mcfg(media={"album_window_s": 0}, **over), fake)
            self.assertIsNone(p.voice)
            self.note(p, mid=f"D{len(fake.calls)}{id(over)}")
            self.assertEqual(len(fake.calls), 1)
            self.assertIn("1 voice note(s)", fake.calls[0][1])        # the old path: the model is told, nothing transcribed

    def test_voice_needs_media_on(self):
        p, _ = self.pilot(self.mcfg(media={"enabled": False}, voice={"enabled": True}), FakeResponder())
        self.assertIsNone(p.voice)

    def test_other_senders_are_dropped_like_text(self):
        fake, ft = FakeResponder("ok"), FakeTranscriber()
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = ft
        self.mstub.add("S1", STRANGER, ogg_opus(3), "audio/ogg", "audio", "S1.ogg")
        res = p.handle(event(chat=STRANGER, mid="S1", media="audio", ts=self.clock.t - 1))
        self.assertEqual((res["action"], res["reason"]), ("drop", "sender_not_allowed"))
        self.assertEqual(self.mstub.downloads, [])
        self.assertEqual((ft.calls, fake.calls, self.dry_texts()), ([], [], []))

    def test_a_role_without_the_model_gets_no_download_and_no_transcript(self):
        fake, ft = FakeResponder("ok"), FakeTranscriber()
        p, _ = self.pilot(self.mcfg(media={"album_window_s": 0}, voice={"enabled": True},
                                    roles={SECOND: "viewer"}), fake)
        p.voice.tr = ft
        self.mstub.add("W1", SECOND, ogg_opus(3), "audio/ogg", "audio", "W1.ogg")
        p.handle(event(chat=SECOND, mid="W1", media="audio", ts=self.clock.t - 1))
        self.assertEqual((self.mstub.downloads, ft.calls, fake.calls, self.dry_texts()), ([], [], [], []))

    def test_the_site_role_may_send_a_voice_note_like_text(self):
        fake, ft = FakeResponder("ok"), FakeTranscriber([tr("is the gate open")])
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = ft
        self.note(p, who=SECOND)
        self.assertEqual(len(ft.calls), 1)
        self.assertEqual(fake.calls, [(SECOND, "is the gate open")])

    def test_a_voice_note_does_not_wait_for_a_one_minute_album(self):
        p, _ = self.pilot(self.mcfg(voice={"enabled": True}), FakeResponder("ok"))    # album window 60 s
        p.voice.tr = FakeTranscriber()
        self.mstub.add("V9", OWNER, ogg_opus(3), "audio/ogg", "audio", "V9.ogg")
        p.intake(event(chat=OWNER, mid="V9", media="audio", ts=self.clock.t - 1))
        self.clock.t += 4
        self.assertEqual(len(p.run_ready()), 1)                      # ready after the 3 s batch, not 60 s

    def test_transcript_never_reaches_the_log(self):
        logs = []
        fake = FakeResponder("ok")
        ob = self.outbox(self.voice_cfg())
        from zevbot.jobs import JobStore
        from zevbot.pilot import Pilot
        from tests.zevbot.test_media_support import FakeInterceptor
        p = Pilot(self.voice_cfg(), self.state, ob, fake, clock=self.clock, stop_file=self.stop_file, log=logs.append,
                  jobs=self.jobstore(), interceptor=FakeInterceptor(), messages_db=self.tmp / "none.db",
                  voice_transcriber=FakeTranscriber([tr("SECRETWORD in the transcript", conf=0.1)]))
        self.note(p)
        self.assertTrue(any("voice" in line for line in logs))
        self.assertFalse(any("SECRETWORD" in line for line in logs))
        self.assertFalse(any("SECRETWORD" in json.dumps(j) for j in p.jobs.jobs()))

    def test_tick_asks_the_model_to_unload_when_idle_and_close_unloads(self):
        p, _ = self.pilot(self.voice_cfg(), FakeResponder("ok"))
        ft = p.voice.tr = FakeTranscriber()
        p.tick()
        self.assertEqual(ft.idle_checks, 1)
        p.close()
        self.assertEqual(ft.unloaded, 1)


class TestGatepassByVoice(FlowCase):
    def test_a_voice_note_with_the_material_then_an_album_is_one_gate_pass_request(self):
        self.cfg["voice"] = {"enabled": True}
        self.p = self.make_pilot_with_voice()
        self.mstub.add("VN1", OWNER, ogg_opus(3), "audio/ogg", "audio", "VN1.ogg")
        self.p.intake(event(chat=OWNER, mid="VN1", media="audio", ts=self.clock.t - 1))
        for _ in range(3):
            self.photo(run=False)
        self.settle()
        texts = self.texts(OWNER)
        self.assertNotIn(GPT["material"], texts)
        self.assertEqual(texts.count(GPT["preparing"]), 1)
        self.assertEqual(len([f for f, _ in self.transcript(OWNER) if f.endswith(".pdf")]), 1)
        self.assertEqual(self.model.calls, [])                       # the model never sees the gate pass: same as typed
        self.assertEqual(len(self.p.voice.tr.calls), 1)               # the note really was transcribed

    def make_pilot_with_voice(self):
        from zevbot.pilot import Pilot
        p = Pilot(self.cfg, self.state, self.outbox(self.cfg), self.model, clock=self.clock, stop_file=self.stop_file,
                  log=lambda m: None, jobs=self.jobstore(), messages_db=self.tmp / "no_messages.db", llm=self.llm,
                  gatepass_service=self.svc, voice_transcriber=FakeTranscriber([tr("Wood, 5 logs")]))
        self.addCleanup(p.close)
        return p


# ---------- review round: the transcriber is hard to hang, leak or overrun ----------
class Hang:
    """A model whose transcribe() never returns until released (ctranslate2 cannot be interrupted)."""

    def __init__(self):
        self.release = threading.Event()
        self.started = threading.Event()

    def transcribe(self, audio, **kw):
        self.started.set()
        self.release.wait(10)
        return iter([]), FakeInfo()


def wait_until(fn, seconds: float = 5.0) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not fn():
        time.sleep(0.01)


def with_budget(t: VC.Transcriber, seconds: float) -> VC.Transcriber:
    t.s = VC.VoiceSettings(**{**t.s.__dict__, "time_budget_s": seconds})
    return t


# ---------- the whisper-turbo engine (voice.engine): chain, language policy, fallback, GPU headroom ----------
class TurboModel(FakeModel):
    """FakeModel that also detects the language and remembers the audio it was given."""

    def __init__(self, probs=None, detect_boom=None, **kw):
        super().__init__(**kw)
        self.probs, self.detect_boom = probs if probs is not None else [("en", 0.9), ("ar", 0.05)], detect_boom
        self.audio = None
        self.detect_calls = 0

    def detect_language(self, audio, **kw):
        self.detect_calls += 1
        if self.detect_boom:
            raise self.detect_boom
        return self.probs[0][0], self.probs[0][1], self.probs

    def transcribe(self, audio, **kw):
        self.audio = audio
        return super().transcribe(audio, **kw)


def turbo_transcriber(factory, cuda=1, vram=lambda: 4000.0, normalizer=None, logs=None, **kw) -> VC.Transcriber:
    kw.setdefault("engine", "whisper-turbo")
    return VC.Transcriber(enabled_settings(**kw), factory=factory, cuda_count=lambda: cuda,
                          loader=lambda p, n=None: ([0.5, 0.25], 5.0), clock=FakeClock(), auto_unload=False,
                          vram_free=vram, normalizer=normalizer or (lambda a: a),
                          log=(logs.append if logs is not None else None))


class TestTurboSettings(unittest.TestCase):
    def test_the_old_engine_is_the_default(self):
        s = enabled_settings()
        self.assertEqual(s.engine, "faster-whisper")
        self.assertTrue(s.normalize and s.restrict_language)
        self.assertEqual(s.turbo_beam, 5)

    def test_engine_values_are_validated(self):
        self.assertEqual(enabled_settings(engine="whisper-turbo").engine, "whisper-turbo")
        self.assertEqual(enabled_settings(engine="WHISPER-TURBO").engine, "whisper-turbo")
        self.assertEqual(enabled_settings(engine="something-else").engine, "faster-whisper")
        self.assertEqual(enabled_settings(engine=None).engine, "faster-whisper")

    def test_turbo_model_path_and_options(self):
        s = enabled_settings(engine="whisper-turbo", turbo_model="D:/models/turbo", turbo_beam=99, normalize=False,
                             restrict_language=False, hint="")
        self.assertEqual((s.turbo_model, s.turbo_beam, s.normalize, s.restrict_language, s.hint),
                         ("D:/models/turbo", 8, False, False, ""))
        self.assertTrue(VC.DEFAULT_TURBO_MODEL.endswith(VC.TURBO_DIR_NAME))

    def test_default_turbo_path_comes_from_the_configured_state_directory(self):
        import os
        media = media_settings({"media": {"enabled": True}, "paths": {"work_dir": "../zevbot-state/work"}})
        s = VC.voice_settings({"voice": {"enabled": True, "engine": "whisper-turbo"}}, media)
        want = os.path.join(os.path.dirname(str(media.work_dir)), "bench", "voice", "models", VC.TURBO_DIR_NAME)
        self.assertEqual(os.path.normpath(s.turbo_model), os.path.normpath(want))

    def test_a_folder_with_spaces_is_accepted_and_a_bad_value_is_refused_and_logged_by_name(self):
        self.assertEqual(enabled_settings(turbo_model="D:/My Models/turbo").turbo_model, "D:/My Models/turbo")
        bad = enabled_settings(engine="whisper-turbo", turbo_model="bad;rm -rf", model="x;y", **{})
        self.assertNotEqual(bad.turbo_model, "bad;rm -rf")
        self.assertEqual(sorted(bad.rejected), ["voice.model", "voice.turbo_model"])
        logs = []
        VC.Transcriber(bad, factory=lambda s, d, c: FakeModel(), cuda_count=lambda: 0, auto_unload=False, log=logs.append)
        self.assertTrue(any("voice.turbo_model" in m for m in logs) and not any("rm -rf" in m for m in logs))
        self.assertEqual(enabled_settings().rejected, ())
        self.assertEqual(enabled_settings(engine="nope").rejected, ("voice.engine",))

    def test_the_default_hint_is_english_only(self):
        self.assertFalse(any("\u0600" <= ch <= "\u06ff" for ch in VC.DEFAULT_HINT))


class TestTurboEngine(unittest.TestCase):
    def test_default_engine_never_touches_the_turbo_path(self):
        got, model = [], FakeModel()
        t = make_transcriber(lambda s, d, c: got.append((s.model, d, c)) or model)
        t.transcribe("a")
        self.assertEqual(got, [("small", "cuda", "float16")])
        self.assertEqual(model.kw["beam_size"], 1)
        self.assertNotIn("initial_prompt", model.kw)

    def test_turbo_loads_the_local_folder_on_cuda_int8_float16_and_never_downloads(self):
        got = []
        t = turbo_transcriber(lambda s, d, c: got.append((s.model, d, c, s.allow_download)) or TurboModel(),
                              turbo_model="D:/models/turbo", allow_download=True)
        self.assertEqual(t.transcribe("a").text, "hello there")
        self.assertEqual(got, [("D:/models/turbo", "cuda", "int8_float16", False)])
        self.assertTrue(t.turbo_active)

    def test_turbo_uses_beam_5_and_vad(self):
        m = TurboModel()
        turbo_transcriber(lambda s, d, c: m).transcribe("a")
        self.assertEqual(m.kw["beam_size"], 5)
        self.assertTrue(m.kw["vad_filter"])

    def test_load_failure_falls_back_to_small_on_the_cpu(self):
        got, logs = [], []

        def factory(s, d, c):
            got.append((s.model, d, c))
            if s.model != "small":
                raise OSError("no such folder")
            return FakeModel()
        t = turbo_transcriber(factory, logs=logs)
        self.assertEqual(t.transcribe("a").text, "hello there")
        t.transcribe("b")
        self.assertEqual(got, [(t.s.turbo_model, "cuda", "int8_float16"), ("small", "cpu", "int8")])
        self.assertEqual(t.device, "cpu")
        self.assertFalse(t.turbo_active)
        self.assertTrue(any("using the small model on the CPU" in m for m in logs))

    def test_cuda_out_of_memory_at_load_falls_back(self):
        def factory(s, d, c):
            if d == "cuda":
                raise RuntimeError("CUDA failed with error out of memory")
            return FakeModel()
        t = turbo_transcriber(factory)
        self.assertEqual(t.transcribe("a").text, "hello there")
        self.assertEqual(t.device, "cpu")

    def test_run_error_on_cuda_retries_on_small_cpu_and_stays(self):
        got = []

        def factory(s, d, c):
            got.append((s.model, d))
            return TurboModel(boom=RuntimeError("cuBLAS failed")) if d == "cuda" else FakeModel()
        t = turbo_transcriber(factory)
        self.assertEqual(t.transcribe("a").text, "hello there")
        t.transcribe("b")
        self.assertEqual(got, [(t.s.turbo_model, "cuda"), ("small", "cpu")])

    def test_no_cuda_means_the_fallback_not_a_slow_cpu_turbo(self):
        got = []
        t = turbo_transcriber(lambda s, d, c: got.append((s.model, d, c)) or FakeModel(), cuda=0)
        t.transcribe("a")
        self.assertEqual(got, [("small", "cpu", "int8")])

    def test_low_free_vram_uses_the_fallback_for_that_note_and_retries_after_unload(self):
        free = {"mb": 900.0}
        got = []
        t = turbo_transcriber(lambda s, d, c: got.append((s.model, d)) or TurboModel(), vram=lambda: free["mb"])
        t.transcribe("a")
        self.assertEqual(got, [("small", "cpu")])                   # Qwen keeps its GPU memory
        self.assertTrue(t._low_vram)
        free["mb"] = 4000.0
        t.unload()                                                  # idle unload: the GPU is looked at again
        t.transcribe("b")
        self.assertEqual(got[-1], (t.s.turbo_model, "cuda"))
        self.assertTrue(t.turbo_active)

    def test_unknown_free_vram_still_tries_the_gpu(self):
        got = []
        t = turbo_transcriber(lambda s, d, c: got.append(d) or TurboModel(), vram=lambda: None)
        t.transcribe("a")
        self.assertEqual(got, ["cuda"])

    def test_min_free_vram_is_configurable(self):
        got = []
        t = turbo_transcriber(lambda s, d, c: got.append(d) or TurboModel(), vram=lambda: 1000.0, min_free_vram_mb=800)
        t.transcribe("a")
        self.assertEqual(got, ["cuda"])


class TestTurboChain(unittest.TestCase):
    def test_language_restricted_to_english_or_arabic_by_detection(self):
        for probs, want in ((TurboModel().probs, "en"), ([("fr", 0.6), ("ar", 0.3), ("en", 0.1)], "ar"),
                            ([("de", 0.8), ("en", 0.15), ("ar", 0.05)], "en"),
                            ([("ur", 0.9), ("ar", 0.05), ("hi", 0.03)], "ar")):          # one of them in the top two
            m = TurboModel(probs=probs)
            turbo_transcriber(lambda s, d, c: m).transcribe("a")
            self.assertEqual(m.kw["language"], want, probs)

    def test_another_language_is_not_forced_into_english_or_arabic(self):
        # Urdu / Hindi / Malayalam on a UAE site: forcing "en" would translate them. p(en)+p(ar) < 0.2 and neither in the top two.
        for probs in ([("ur", 0.7), ("hi", 0.2), ("ml", 0.05), ("en", 0.03), ("ar", 0.02)],
                      [("ml", 0.9), ("ta", 0.05), ("hi", 0.03), ("en", 0.01), ("ar", 0.01)]):
            m = TurboModel(probs=probs)
            turbo_transcriber(lambda s, d, c: m).transcribe("a")
            self.assertIsNone(m.kw["language"], probs)
            self.assertNotIn("initial_prompt", m.kw)                                     # and no English hint either

    def test_the_plausibility_edge(self):
        m = TurboModel(probs=[("ur", 0.6), ("hi", 0.2), ("en", 0.12), ("ar", 0.08)])     # sum 0.20: plausible
        turbo_transcriber(lambda s, d, c: m).transcribe("a")
        self.assertEqual(m.kw["language"], "en")
        m = TurboModel(probs=[("ur", 0.6), ("hi", 0.22), ("en", 0.1), ("ar", 0.08)])    # 0.18 and not in the top two
        m = TurboModel(probs=[("ur", 0.6), ("hi", 0.22), ("ml", 0.1), ("en", 0.05), ("ar", 0.03)])
        turbo_transcriber(lambda s, d, c: m).transcribe("a")
        self.assertIsNone(m.kw["language"])

    def test_detection_failure_leaves_the_language_open(self):
        m = TurboModel(detect_boom=RuntimeError("x"))
        turbo_transcriber(lambda s, d, c: m).transcribe("a")
        self.assertIsNone(m.kw["language"])

    def test_configured_language_wins_and_skips_detection(self):
        m = TurboModel()
        turbo_transcriber(lambda s, d, c: m, language="ar").transcribe("a")
        self.assertEqual(m.kw["language"], "ar")
        self.assertEqual(m.detect_calls, 0)

    def test_restriction_can_be_switched_off(self):
        m = TurboModel()
        turbo_transcriber(lambda s, d, c: m, restrict_language=False).transcribe("a")
        self.assertIsNone(m.kw["language"])
        self.assertEqual(m.detect_calls, 0)

    def test_hint_only_when_the_language_is_english(self):
        en, ar = TurboModel(), TurboModel(probs=[("ar", 0.9), ("en", 0.05)])
        turbo_transcriber(lambda s, d, c: en).transcribe("a")
        turbo_transcriber(lambda s, d, c: ar).transcribe("a")
        self.assertEqual(en.kw["initial_prompt"], VC.DEFAULT_HINT)
        self.assertNotIn("initial_prompt", ar.kw)

    def test_no_hint_when_the_language_is_unknown_or_the_hint_is_empty(self):
        unk = TurboModel(detect_boom=RuntimeError("x"))
        none = TurboModel()
        turbo_transcriber(lambda s, d, c: unk).transcribe("a")
        turbo_transcriber(lambda s, d, c: none, hint="").transcribe("a")
        self.assertNotIn("initial_prompt", unk.kw)
        self.assertNotIn("initial_prompt", none.kw)

    def test_a_custom_hint_is_used_for_english(self):
        m = TurboModel()
        turbo_transcriber(lambda s, d, c: m, hint="Quillcell, Kestrel").transcribe("a")
        self.assertEqual(m.kw["initial_prompt"], "Quillcell, Kestrel")

    def test_normaliser_runs_before_detection_and_its_output_reaches_the_model(self):
        m, seen = TurboModel(), []

        def norm(a):
            seen.append(list(a))
            return [9.0, 9.0]
        turbo_transcriber(lambda s, d, c: m, normalizer=norm).transcribe("a")
        self.assertEqual(seen, [[0.5, 0.25]])
        self.assertEqual(m.audio, [9.0, 9.0])

    def test_normalisation_can_be_switched_off(self):
        m, seen = TurboModel(), []
        turbo_transcriber(lambda s, d, c: m, normalizer=lambda a: seen.append(1) or a, normalize=False).transcribe("a")
        self.assertEqual(seen, [])
        self.assertEqual(m.audio, [0.5, 0.25])

    def test_the_chain_is_not_applied_on_the_fallback_model(self):
        m = FakeModel()
        seen = []
        t = turbo_transcriber(lambda s, d, c: m, cuda=0, normalizer=lambda a: seen.append(1) or a)
        t.transcribe("a")
        self.assertEqual(seen, [])
        self.assertEqual(m.kw["beam_size"], 1)
        self.assertNotIn("initial_prompt", m.kw)


class TestNormalizeAudio(unittest.TestCase):
    def test_no_ffmpeg_returns_the_audio_unchanged(self):
        from unittest import mock
        a = [0.1, 0.2]
        with mock.patch.object(VC.shutil, "which", return_value=None):
            self.assertIs(VC.normalize_audio(a), a)

    def test_a_failing_filter_returns_the_audio_unchanged(self):
        from unittest import mock
        a = [0.1, 0.2]
        bad = mock.Mock(returncode=1, stdout=b"")
        with mock.patch.object(VC.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(VC.subprocess, "run", return_value=bad):
            self.assertIs(VC.normalize_audio(a), a)
        with mock.patch.object(VC.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(VC.subprocess, "run", side_effect=subprocess_timeout()):
            self.assertIs(VC.normalize_audio(a), a)

    def test_good_output_replaces_the_audio(self):
        import numpy as np
        from unittest import mock
        out = np.array([0.3, 0.4, 0.5], dtype=np.float32)
        ok = mock.Mock(returncode=0, stdout=out.tobytes())
        with mock.patch.object(VC.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(VC.subprocess, "run", return_value=ok):
            got = VC.normalize_audio(np.zeros(3, dtype=np.float32))
        self.assertEqual(list(got), list(out))

    def test_non_finite_output_is_refused(self):
        import numpy as np
        from unittest import mock
        a = np.zeros(2, dtype=np.float32)
        ok = mock.Mock(returncode=0, stdout=np.array([np.nan, 1.0], dtype=np.float32).tobytes())
        with mock.patch.object(VC.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(VC.subprocess, "run", return_value=ok):
            self.assertIs(VC.normalize_audio(a), a)


def subprocess_timeout():
    import subprocess
    return subprocess.TimeoutExpired("ffmpeg", 15)



class TestTranscriberHardening(unittest.TestCase):
    def test_a_hung_model_is_abandoned_and_the_next_note_gets_a_fresh_one(self):
        made, hang = [], Hang()

        def factory(s, d, c):
            made.append(1)
            return hang if len(made) == 1 else FakeModel()
        t = with_budget(make_transcriber(factory, clock=time.monotonic, cuda=0), 0.3)
        old_lock = t._lock
        t0 = time.monotonic()
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")
        self.assertEqual(cm.exception.reason, "timeout")
        self.assertLess(time.monotonic() - t0, 3)                  # the call came back at the budget, not when the model did
        self.assertFalse(t.loaded)                                 # the stuck model is forgotten
        self.assertFalse(t.busy)
        self.assertIsNot(t._lock, old_lock)                        # a new lock: the old one is not held for ever
        with self.assertRaises(VC.VoiceError) as cm:                # the hung thread is still alive: no second run next to it
            with_budget(t, 5).transcribe("b")
        self.assertEqual(cm.exception.reason, "stuck")
        self.assertEqual(len(made), 1)
        hang.release.set()
        wait_until(lambda: t.stuck == 0)                           # finished threads are forgotten
        self.assertEqual(with_budget(t, 5).transcribe("b").text, "hello there")
        self.assertEqual(len(made), 2)

    def test_a_slow_transcription_that_finishes_late_never_disables_voice(self):
        """A note over its budget that returns later is only slow: even long after the stuck limit, once it has finished
        the next note runs on a fresh model and voice stays on."""
        made, hang = [], Hang()

        def factory(s, d, c):
            made.append(1)
            return hang if len(made) == 1 else FakeModel()
        t = with_budget(make_transcriber(factory, clock=time.monotonic, cuda=0), 0.2)
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")                                      # abandoned at its budget
        self.assertEqual(cm.exception.reason, "timeout")
        time.sleep(0.2 * VC.STUCK_DISABLE_BUDGETS + 0.2)           # well past the stuck limit
        hang.release.set()                                         # ... but it returns after all
        wait_until(lambda: t.stuck == 0)
        self.assertEqual(with_budget(t, 5).transcribe("b").text, "hello there")
        self.assertFalse(t.disabled)

    def test_a_transcription_stuck_past_the_limit_disables_voice_until_restart(self):
        """Real calls only: a note that never returns blocks the next ones ("stuck"); once it is still running
        STUCK_DISABLE_BUDGETS budgets after it was abandoned, the next note finds voice DISABLED, and it stays so."""
        logs, made, hang = [], [], Hang()
        t = with_budget(VC.Transcriber(enabled_settings(), factory=lambda s, d, c: made.append(1) or hang,
                                       cuda_count=lambda: 0, loader=lambda p, n=None: ([0.0], 5.0), auto_unload=False,
                                       log=logs.append, clock=time.monotonic), 0.2)
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")                                      # abandoned, never returns
        self.assertEqual(cm.exception.reason, "timeout")
        with self.assertRaises(VC.VoiceError) as cm:               # soon after: still just stuck, voice not disabled
            t.transcribe("b")
        self.assertEqual(cm.exception.reason, "stuck")
        self.assertFalse(t.disabled)
        time.sleep(0.2 * VC.STUCK_DISABLE_BUDGETS + 0.2)
        with self.assertRaises(VC.VoiceError) as cm:               # past the limit: it will never return
            t.transcribe("c")
        self.assertEqual(cm.exception.reason, "disabled")
        self.assertTrue(t.disabled)
        self.assertTrue(any("DISABLED" in line for line in logs))
        hang.release.set()
        wait_until(lambda: t.stuck == 0)
        for _ in range(2):                                         # even a healthy model is not tried any more
            with self.assertRaises(VC.VoiceError) as cm:
                t.transcribe("d")
            self.assertEqual(cm.exception.reason, "disabled")
        self.assertEqual(made, [1])

    def test_a_waiter_on_a_replaced_lock_retries_on_the_current_one(self):
        gate, seen = threading.Event(), []

        class Probe(FakeModel):
            def transcribe(inner, audio, **kw):
                seen.append(t._lock.locked())                      # the waiter must hold the CURRENT lock while it runs
                return super().transcribe(audio, **kw)
        t = make_transcriber(lambda s, d, c: Probe(), clock=time.monotonic)
        old = t._lock
        old.acquire()                                              # a transcription that is about to be abandoned
        out = []
        th = threading.Thread(target=lambda: out.append(t.transcribe("a").text))
        th.start()
        time.sleep(0.2)                                            # the waiter is blocked on the old lock
        t._lock = threading.Lock()                                 # abandonment replaces the lock ...
        old.release()                                              # ... and the old holder finally lets go
        th.join(10)
        self.assertEqual(out, ["hello there"])
        self.assertEqual(seen, [True])
        gate.set()

    def test_unload_gives_up_when_a_transcription_holds_the_lock(self):
        gate = threading.Event()
        t = make_transcriber(lambda s, d, c: FakeModel(gate=gate), clock=time.monotonic)
        th = threading.Thread(target=quiet(lambda: t.transcribe("a")))
        th.start()
        for _ in range(100):
            if t.busy:
                break
            time.sleep(0.01)
        t0 = time.monotonic()
        t.unload(timeout=0.1)                                      # returns, does not wait for the transcription
        self.assertLess(time.monotonic() - t0, 2)
        gate.set()
        th.join(5)

    def test_the_deadline_is_checked_after_the_lock_is_taken(self):
        class Jumpy:
            t = 0.0

            def __call__(self):
                self.t += 100.0                                    # every reading is 100 s later
                return self.t
        made = []
        t = make_transcriber(lambda s, d, c: made.append(1) or FakeModel(), clock=Jumpy(), time_budget_s=45)
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")
        self.assertEqual(cm.exception.reason, "busy")
        self.assertEqual(made, [])                                 # nothing was loaded or run

    def test_the_budget_grows_with_the_audio_on_the_cpu_only(self):
        def slow(s, d, c):
            return FakeModel(on_segment=lambda: time.sleep(1.0))

        def long_note(p, n=None):
            return [0.0], 20.0
        cpu = with_budget(make_transcriber(slow, cuda=0, loader=long_note, clock=time.monotonic), 0.5)
        self.assertEqual(cpu.transcribe("a").text, "hello there")                         # 0.5 + 0.5 * 20 s: enough
        gpu = with_budget(make_transcriber(slow, cuda=1, loader=long_note, clock=time.monotonic), 0.5)
        with self.assertRaises(VC.VoiceError) as cm:
            gpu.transcribe("a")
        self.assertEqual(cm.exception.reason, "timeout")

    def test_the_gpu_copy_is_released_before_the_cpu_retry(self):
        import gc
        import weakref
        refs, alive_at_cpu_load = [], []

        def factory(s, d, c):
            if d == "cpu":
                gc.collect()
                alive_at_cpu_load.append(refs[0]() is not None)
                return FakeModel()
            m = FakeModel(boom=RuntimeError("cublas64_12.dll not found"))
            refs.append(weakref.ref(m))
            return m
        t = make_transcriber(factory, clock=time.monotonic)
        self.assertEqual(t.transcribe("a").text, "hello there")
        self.assertEqual(alive_at_cpu_load, [False])

    def test_only_absolute_config_folders_and_a_fixed_order(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            cfg_dir, site, local = Path(d) / "cfg", Path(d) / "site", Path(d) / "local"
            ollama_dir = local / "Programs" / "Ollama" / "lib" / "ollama" / "cuda_v12"
            for folder in (cfg_dir, site / "nvidia" / "cublas" / "bin", ollama_dir):
                folder.mkdir(parents=True)
                (folder / "cublas64_12.dll").write_bytes(b"x")
            pip = str(site / "nvidia" / "cublas" / "bin")
            self.assertEqual(VC._cuda_dirs([str(cfg_dir)], [str(site)], str(local)), [str(cfg_dir)])    # config first
            self.assertEqual(VC._cuda_dirs([], [str(site)], str(local)), [pip])                          # then site-packages
            self.assertEqual(VC._cuda_dirs([], [], str(local)), [str(ollama_dir)])                       # then Ollama
            self.assertEqual(VC._cuda_dirs(["relative/cfg", "cfg"], [], str(local)), [str(ollama_dir)])  # relative ignored

    def test_the_chosen_folder_is_logged_and_registered(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "cublas64_12.dll").write_bytes(b"x")
            logs, added = [], []
            with mock.patch.dict(os.environ, {"PATH": "C:\\somewhere"}), \
                    mock.patch.object(os, "add_dll_directory", lambda p: added.append(p), create=True):
                got = VC._prepare_cuda(enabled_settings(cuda_dll_dirs=[d]), logs.append)
                self.assertEqual(got, d)
                self.assertEqual(added, [d])                       # add_dll_directory first
                self.assertTrue(os.environ["PATH"].startswith(d))  # and PATH, which ctranslate2's late LoadLibrary reads
            self.assertTrue(any(d in line for line in logs))

    def test_the_decoder_stops_at_the_cap_so_a_forged_header_cannot_cost_a_full_decode(self):
        import tempfile
        import wave
        from pathlib import Path
        try:
            import av  # noqa: F401
        except ImportError:
            self.skipTest("PyAV not installed")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "long.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(b"\x00\x01" * 16000 * 6)             # 6 s of near silence
            audio, seconds = VC._default_loader(path, 10 * 16000)
            self.assertAlmostEqual(seconds, 6.0, places=1)
            with self.assertRaises(VC.VoiceError) as cm:
                VC._default_loader(path, 4 * 16000)                # cap 4 s: stops, never returns the 6 s
            self.assertEqual(cm.exception.reason, "too_long")
            (Path(d) / "junk.ogg").write_bytes(b"OggS" + b"\x00" * 80)
            with self.assertRaises(VC.VoiceError) as cm:
                VC._default_loader(Path(d) / "junk.ogg", 10 * 16000)
            self.assertEqual(cm.exception.reason, "unreadable")

    def test_the_transcriber_hands_the_hard_cap_to_the_loader(self):
        def too_long(p, cap):
            raise VC.VoiceError("too_long")
        t = make_transcriber(lambda s, d, c: FakeModel(), loader=too_long)
        with self.assertRaises(VC.VoiceError) as cm:
            t.transcribe("a")
        self.assertEqual(cm.exception.reason, "too_long")
        got = []
        t = make_transcriber(lambda s, d, c: FakeModel(), loader=lambda p, cap: got.append(cap) or ([0.0], 5.0),
                             max_seconds=90)
        t.transcribe("a")
        self.assertEqual(got, [90 * 16000])                        # the loader is told the hard cap


# ---------- review round: pilot level ----------
class TestPilotVoiceReview(VoiceCase):
    def two_notes(self, p, first, second):
        self.mstub.add("N1", OWNER, ogg_opus(3), "audio/ogg", "audio", "N1.ogg")
        self.mstub.add("N2", OWNER, ogg_opus(3), "audio/ogg", "audio", "N2.ogg")
        p.voice.tr = FakeTranscriber([first, second])
        p.intake(event(chat=OWNER, mid="N1", media="audio", ts=self.clock.t - 2))
        p.intake(event(chat=OWNER, mid="N2", media="audio", ts=self.clock.t - 1))
        self.clock.t += 4
        p.run_ready()

    def test_at_most_one_voice_card_per_job(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.mcfg(voice={"enabled": True}), fake)
        self.two_notes(p, tr("", conf=0.0, speech=False), tr("", conf=0.0, speech=False))
        self.assertEqual(len(p.jobs.jobs()), 1)                    # both notes are one job
        self.assertEqual(self.dry_texts(), [VC.card("unclear", "en")])
        self.assertEqual(len(p.voice.tr.calls), 2)                 # an unclear note does not stop the next one

    def test_a_good_second_note_is_still_used_after_a_card(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.mcfg(voice={"enabled": True}), fake)
        self.two_notes(p, tr("", conf=0.0, speech=False), tr("is the gate open"))
        self.assertEqual([c[1] for c in fake.calls], ["is the gate open"])
        self.assertEqual(self.dry_texts()[0], VC.card("unclear", "en"))
        self.assertEqual(len(self.dry_texts()), 2)                 # the card and the answer

    def test_after_a_busy_or_failed_model_no_further_note_is_transcribed(self):
        for i, err in enumerate((VC.VoiceError("busy"), VC.VoiceError("timeout"), VC.VoiceError("model_missing"),
                                 RuntimeError("boom"))):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("ok")
            p, _ = self.pilot(self.mcfg(voice={"enabled": True}), fake, jobs=self.jobstore(f"s{i}.db"))
            self.mstub.add(f"A{i}", OWNER, ogg_opus(3), "audio/ogg", "audio", "a.ogg")
            self.mstub.add(f"B{i}", OWNER, ogg_opus(3), "audio/ogg", "audio", "b.ogg")
            p.voice.tr = FakeTranscriber([err, tr("hello")])
            p.intake(event(chat=OWNER, mid=f"A{i}", media="audio", ts=self.clock.t - 2))
            p.intake(event(chat=OWNER, mid=f"B{i}", media="audio", ts=self.clock.t - 1))
            self.clock.t += 4
            p.run_ready()
            self.assertEqual(len(p.voice.tr.calls), 1, i)          # the second note was not even tried
            self.assertEqual(len(self.dry_texts()), 1, i)          # one card
            self.assertEqual(fake.calls, [], i)
            self.assertEqual(self.leftovers(), [], i)

    def test_the_transcript_is_cut_at_max_inbound_chars_like_typed_text(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.mcfg(media={"album_window_s": 0}, voice={"enabled": True}, max_inbound_chars=60), fake)
        p.voice.tr = FakeTranscriber([tr("word " * 80)])
        self.note(p)
        self.assertEqual(len(fake.calls), 1)
        self.assertLessEqual(len(fake.calls[0][1]), 60)

    def test_a_transcript_the_card_cannot_show_whole_is_never_confirmable(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake)
        long_text = "send me the report about the east gate " * 12            # over the 300 characters a card shows
        p.voice.tr = FakeTranscriber([tr(long_text, conf=0.1)])
        self.note(p)
        self.assertEqual(self.dry_texts(), [VC.card("typeit", "en")])
        self.assertIsNone(p.voice.proposals.find(self.state.hid(OWNER), VC.card("heard", "en", heard=long_text)))
        self.assertEqual(p.style_problems, [])

    def test_voice_never_approves(self):
        for i, word in enumerate(("ok", "yes", "no 1015", "override 1015")):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("ok")
            p, _ = self.pilot(self.voice_cfg(), fake, jobs=self.jobstore(f"ap{i}.db"))
            p.voice.tr = FakeTranscriber([tr(word, conf=0.95)])
            self.note(p, mid=f"AP{i}")
            self.assertEqual(self.dry_texts(), [VC.card("approval", "en")], word)
            self.assertEqual(fake.calls, [], word)
            self.assertEqual(self.leftovers(), [], word)

    def test_a_spoken_closeout_command_is_answered_by_the_desk_like_a_typed_one(self):
        fake = FakeResponder("model")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber([tr("add SOR HSE-0012 oil leak at the gate", conf=0.9)])
        self.note(p)
        p.handle(event(chat=OWNER, mid="TY1", content="add SOR HSE-0013 oil leak at the gate", ts=self.clock.t - 1))
        spoken, typed = self.dry_texts()
        self.assertEqual(spoken.replace("0012", "0013"), typed)
        self.assertEqual(fake.calls, [])                           # the model never saw either
        self.assertEqual(p.style_problems, [])

    def test_a_spoken_dc_correction_is_the_owners_correction_like_typed(self):
        calls = []

        class Fix:
            owners = [OWNER]

            def handle(self, sender, text, lang):
                calls.append(text)
                return "Noted the correction." if text.startswith("wrong") else None
        fake = FakeResponder("model")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.corrections = Fix()
        p.voice.tr = FakeTranscriber([tr("wrong, the status is approved", conf=0.9)])
        self.note(p)
        self.assertEqual(calls, ["wrong, the status is approved"])
        self.assertEqual(self.dry_texts(), ["Noted the correction."])
        self.assertEqual(fake.calls, [])

    def test_a_stuck_or_disabled_transcriber_is_one_failed_card(self):
        for i, reason in enumerate(("stuck", "disabled")):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("ok")
            p, _ = self.pilot(self.voice_cfg(), fake, jobs=self.jobstore(f"st{i}.db"))
            p.voice.tr = FakeTranscriber([VC.VoiceError(reason)])
            self.note(p, mid=f"ST{i}")
            self.assertEqual(self.dry_texts(), [VC.card("failed", "en")], reason)
            self.assertEqual(fake.calls, [])
            self.assertEqual(self.leftovers(), [])

    def test_a_spoken_status_gets_its_own_wording(self):
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber([tr("status", conf=0.95)])
        self.note(p)
        self.assertEqual(self.dry_texts(), [VC.card("status", "en")])
        self.assertNotIn("Approvals cannot", self.dry_texts()[0])
        self.assertEqual(fake.calls, [])


class TestVoiceWithPasses(FlowCase):
    """The approvals engine and the gate pass flow are live: a voice note must never approve, and a yes to the
    "I heard" card must run the transcript, not approve the waiting pass."""

    def setUp(self):
        super().setUp()
        self.cfg["voice"] = {"enabled": True}
        self.mdb = self.tmp / "voice_messages.db"
        self.ft = FakeTranscriber()
        from zevbot.pilot import Pilot
        self.p = Pilot(self.cfg, self.state, self.outbox(self.cfg), self.model, clock=self.clock, stop_file=self.stop_file,
                       log=lambda m: None, jobs=self.jobstore("voice_flow.db"), messages_db=self.mdb, llm=self.llm,
                       gatepass_service=self.svc, voice_transcriber=self.ft)
        self.addCleanup(self.p.close)
        self._v = 0

    def speak(self, text, conf=0.95, who=OWNER):
        self._v += 1
        self.ft.results = [tr(text, conf=conf)]
        self.mstub.add(f"VV{self._v}", who, ogg_opus(3), "audio/ogg", "audio", "v.ogg")
        self.p.intake(event(chat=who, mid=f"VV{self._v}", media="audio", ts=self.clock.t - 1))
        self.clock.t += 5
        return self.p.run_ready()

    def make_draft(self):
        self.p.intake(event(chat=OWNER, mid="TMAT", content="Wood, 5 logs", ts=self.clock.t - 1))
        for _ in range(3):
            self.photo(run=False)
        self.settle()
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")

    def test_yes_to_the_card_runs_the_transcript_and_does_not_approve_the_waiting_pass(self):
        self.speak("what is the status of RFI 12", conf=0.1)             # low confidence, no pass waiting yet: a card
        card = self.texts(OWNER)[-1]
        self.assertEqual(card, VC.card("heard", "en", heard="what is the status of RFI 12"))
        self.make_draft()                                                # now a pass waits for the owner's yes
        make_messages_db(self.mdb, [("BOT1", OWNER, "000000000000", card.replace("*", ""),
                                     db_ts(self.clock.t - 5), 1, "", "")])
        self.say("yes")
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")          # NOT approved by the yes meant for the card
        self.assertEqual(self.model.calls, [])                           # two things wait, nothing quoted: which one?
        self.assertIn("Which one?", self.texts(OWNER)[-1])

    def test_a_yes_that_answers_no_card_still_approves_as_before(self):
        self.make_draft()
        self.say("yes")
        self.assertNotEqual(self.rec(4)["state"], "AWAIT_PROCEED")       # the typed yes is the approvals engine's, as before

    def test_a_doubtful_note_with_a_pass_waiting_gets_the_type_it_card_not_a_confirmable_one(self):
        self.make_draft()
        self.speak("what is the status of RFI 12", conf=0.1)
        self.assertEqual(self.texts(OWNER)[-1], VC.card("typeit", "en"))
        self.assertIsNone(self.p.voice.proposals.find(self.state.hid(OWNER),
                                                      VC.card("heard", "en", heard="what is the status of RFI 12")))
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")

    def test_a_spoken_no_or_cancel_with_a_pass_waiting_gets_the_approval_card(self):
        self.make_draft()
        for word in ("no", "cancel"):
            before = len(self.texts(OWNER))
            self.speak(word, conf=0.99)
            self.assertEqual(self.texts(OWNER)[before:], [VC.card("approval", "en")], word)
            self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED", word)
        self.assertEqual(self.model.calls, [])

    def test_a_yes_to_the_card_does_not_approve_a_pass_waiting_for_the_cm_or_re(self):
        self.speak("what is the status of RFI 12", conf=0.1)             # card stored, nothing waiting yet
        card = self.texts(OWNER)[-1]
        self.make_draft()
        # the pass moves on to the CM (the owner plays CM and RE in test mode): it now waits for THEIR approval
        eng = self.p.approvals.engine
        self.clock.t += 5
        eng.handle(OWNER, "yes", "ENGY", self.clock.t, now=self.clock.t)
        self.assertEqual(eng.pending_for(OWNER), [])
        self.assertEqual(eng.waiting_on(OWNER), ["4"])
        self.assertEqual(self.rec(4)["state"], "AWAIT_CM")
        make_messages_db(self.mdb, [("BOT2", OWNER, "000000000000", card.replace("*", ""),
                                     db_ts(self.clock.t - 5), 1, "", "")])
        self.clock.t += 5
        self.say("yes")
        self.assertEqual(self.rec(4)["state"], "AWAIT_CM")               # NOT approved by the yes meant for the card
        self.assertEqual(self.model.calls, [])                           # two things wait, nothing quoted: which one?
        self.assertIn("Which one?", self.texts(OWNER)[-1])

    def test_a_doubtful_note_with_a_pass_waiting_for_the_cm_gets_the_type_it_card(self):
        self.make_draft()
        self.clock.t += 200
        self.p.approvals.engine.handle(OWNER, "yes", "ENGY", self.clock.t, now=self.clock.t)
        self.assertEqual(self.rec(4)["state"], "AWAIT_CM")
        self.speak("what is the status of RFI 12", conf=0.1)
        self.assertEqual(self.texts(OWNER)[-1], VC.card("typeit", "en"))
        self.assertEqual(self.rec(4)["state"], "AWAIT_CM")

    def test_a_spoken_cancel_of_an_open_request_at_030_asks_first(self):
        self.photo()                                                     # an open request (asks the material)
        before = len(self.texts(OWNER))
        self.speak("cancel", conf=0.3)
        # an open request counts as a pass waiting, so the card is the type-it card, never a confirmable one
        self.assertEqual(self.texts(OWNER)[before:], [VC.card("typeit", "en")])
        self.assertIsNotNone(self.p.flow.open_request(self.p._sender_key(OWNER)))   # NOT cancelled
        self.speak("cancel", conf=0.6)
        self.assertIsNone(self.p.flow.open_request(self.p._sender_key(OWNER)))      # above the desk bar: cancelled

    def test_a_spoken_edit_at_030_with_a_pass_waiting_gets_the_type_it_card(self):
        self.make_draft()
        before = len(self.texts(OWNER))
        self.speak("edit 4", conf=0.3)
        # a pass waits for this sender: a confirmable card would make the next typed yes an approval of it
        self.assertEqual(self.texts(OWNER)[before:], [VC.card("typeit", "en")])
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")
        self.assertEqual(self.p.approvals.engine.pending_for(OWNER), ["4"])

    def test_the_quote_override_is_pruned_when_the_job_finishes(self):
        self.speak("what is the status of RFI 12", conf=0.1)
        card = self.texts(OWNER)[-1]
        make_messages_db(self.mdb, [("BOTP", OWNER, "000000000000", card.replace("*", ""),
                                     db_ts(self.clock.t - 5), 1, "", "")])
        self.say("yes")
        self.assertEqual(self.model.calls, [(OWNER, "what is the status of RFI 12")])
        self.assertEqual(self.p._quote_override, {})

    def test_a_spoken_ok_does_not_approve_the_waiting_pass(self):
        self.make_draft()
        self.speak("ok", conf=0.99)
        self.speak("yes", conf=0.99)
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")
        self.assertIn(VC.card("approval", "en"), self.texts(OWNER))
        self.assertEqual(self.model.calls, [])

    def test_a_spoken_cancel_cancels_the_open_request_like_a_typed_one(self):
        self.photo()                                                     # a photo alone opens a request (asks the material)
        before = len(self.texts(OWNER))
        self.speak("cancel", conf=0.99)
        spoken = self.texts(OWNER)[before:]
        self.assertEqual(len(spoken), 1)
        self.photo()
        before = len(self.texts(OWNER))
        self.say("cancel")
        typed = self.texts(OWNER)[before:]
        self.assertEqual(spoken, typed)
        self.assertEqual(self.model.calls, [])


# ---------- the quote of a voice note, and the 0.25 default ----------
def _varint(n: int) -> bytes:
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _ld(field: int, payload: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(payload)) + payload


def audio_proto(quote_id: str | None, participant: str = "000000000000@s.whatsapp.net") -> bytes:
    """The waE2E.Message the bridge stores in messages.raw_proto for a voice note: audioMessage (8) with url (1),
    PTT (6), seconds (5) and, for a swipe-reply, contextInfo (17) holding stanzaID (1) and participant (2)."""
    ctx = _ld(1, quote_id.encode()) + _ld(2, participant.encode()) if quote_id else b""
    audio = _ld(1, b"https://mmg.example/x") + _varint(5 << 3) + _varint(7) + _varint(6 << 3) + _varint(1)
    if ctx:
        audio += _ld(17, ctx)
    return _ld(8, audio) + _ld(35, b"\x0a\x02ab")


class TestQuoteOfAVoiceNote(unittest.TestCase):
    def test_the_quoted_id_is_read_from_the_raw_protobuf(self):
        from zevbot import quotes as Q
        self.assertEqual(Q.audio_reply_id(audio_proto("3EB0QUOTED")), "3EB0QUOTED")
        self.assertEqual(Q.audio_reply_id(audio_proto(None)), "")                  # a note that quotes nothing
        for bad in (None, b"", b"\xff\xff\xff", audio_proto("X")[:9], "text", 5):
            self.assertEqual(Q.audio_reply_id(bad), "", bad)                     # a damaged blob: nothing, never a crash

    def test_quoted_message_finds_the_quote_of_an_audio_row_without_reply_to_message_id(self):
        import tempfile
        from pathlib import Path
        from zevbot import quotes as Q
        from tests.zevbot.test_jobs_inbox import db_ts
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "m.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                        "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, raw_proto BLOB, "
                        "PRIMARY KEY (id, chat_jid))")
            now = 1_800_000_000.0
            con.execute("INSERT INTO messages VALUES ('B1', ?, 's', 'the status card', ?, 1, '', '', NULL, NULL)",
                        (OWNER, db_ts(now - 30)))
            con.execute("INSERT INTO messages VALUES ('V1', ?, 's', '', ?, 0, 'audio', 'a.ogg', NULL, ?)",
                        (OWNER, db_ts(now - 5), audio_proto("B1")))
            con.execute("INSERT INTO messages VALUES ('V2', ?, 's', '', ?, 0, 'audio', 'b.ogg', NULL, ?)",
                        (OWNER, db_ts(now - 4), audio_proto(None)))
            con.execute("INSERT INTO messages VALUES ('V3', ?, 's', '', ?, 0, 'audio', 'c.ogg', NULL, ?)",
                        (OWNER, db_ts(now - 3), audio_proto("NOPE")))
            con.execute("INSERT INTO messages VALUES ('V4', ?, 's', 'typed', ?, 0, '', '', 'B1', NULL)",
                        (OWNER, db_ts(now - 2)))
            con.commit()
            con.close()
            q = Q.quoted_message(db, OWNER, "V1", now)
            self.assertEqual((q["id"], q["is_from_me"], q["text"]), ("B1", True, "the status card"))
            self.assertIsNone(Q.quoted_message(db, OWNER, "V2", now))               # quotes nothing
            self.assertIsNone(Q.quoted_message(db, OWNER, "V3", now))               # quotes a message that is not here
            self.assertEqual(Q.quoted_message(db, OWNER, "V4", now)["id"], "B1")    # the typed column still works
            self.assertIsNone(Q.quoted_message(db, SECOND, "V1", now))              # another chat never reads it

    def test_malformed_protobuf_gives_no_quote_and_never_raises(self):
        from zevbot import quotes as Q
        good = audio_proto("3EB0QUOTED")
        overlong_varint = _varint(8 << 3 | 2)[:1] + b"\x80" * 11 + b"\x01"           # a key varint of 12 bytes
        overlong_length = _varint(8 << 3 | 2) + b"\x80" * 11 + b"\x01"                # a length varint of 12 bytes
        huge_length = _varint(8 << 3 | 2) + _varint(1 << 40) + b"abc"                  # longer than the whole blob
        start_group = _varint(3 << 3 | 3) + good                                       # wire type 3 (start group)
        end_group = _varint(4 << 3 | 4) + good                                         # wire type 4 (end group)
        bad_wire = _varint(9 << 3 | 6) + good                                          # wire types 6 / 7 do not exist
        truncated_fixed = _varint(1 << 3 | 1) + b"\x00\x01"                            # fixed64 with 2 bytes
        truncated_fixed32 = _varint(1 << 3 | 5) + b"\x00"
        inner_huge = _ld(8, _varint(17 << 3 | 2) + _varint(1 << 40) + b"x")            # audio holding an impossible context
        for name, blob in (("overlong key", overlong_varint), ("overlong length", overlong_length),
                           ("huge length", huge_length), ("start group", start_group), ("end group", end_group),
                           ("wire 6", bad_wire), ("short fixed64", truncated_fixed), ("short fixed32", truncated_fixed32),
                           ("impossible inner length", inner_huge)):
            self.assertEqual(Q.audio_reply_id(blob), "", name)
        # fields before a valid audio message are skipped, not fatal
        self.assertEqual(Q.audio_reply_id(_ld(1, b"x") + _varint(2 << 3) + _varint(300) + good), "3EB0QUOTED")
        # the id is cut at 200 characters and bad UTF-8 never raises
        self.assertEqual(len(Q.audio_reply_id(audio_proto("A" * 500))), 200)
        self.assertIsInstance(Q.audio_reply_id(_ld(8, _ld(17, _ld(1, b"\xff\xfe\xfd")))), str)

    def test_one_wrapper_level_is_unwrapped_and_no_more(self):
        from zevbot import quotes as Q
        inner = audio_proto("3EB0QUOTED")
        for field in (37, 40, 55, 59):                                          # view-once, ephemeral, v2, v2 extension
            self.assertEqual(Q.audio_reply_id(_ld(field, _ld(1, inner))), "3EB0QUOTED", field)
        self.assertEqual(Q.audio_reply_id(_ld(40, _ld(1, _ld(40, _ld(1, inner))))), "")   # two levels: not followed
        self.assertEqual(Q.audio_reply_id(_ld(53, _ld(1, inner))), "")                      # a wrapper that is not listed

    def test_a_messages_table_without_media_type_or_raw_proto_still_reads_typed_quotes(self):
        import tempfile
        from pathlib import Path
        from zevbot import quotes as Q
        from tests.zevbot.test_jobs_inbox import db_ts
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "m.db"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                        "is_from_me BOOLEAN, reply_to_message_id TEXT, PRIMARY KEY (id, chat_jid))")
            now = 1_800_000_000.0
            con.execute("INSERT INTO messages VALUES ('B1', ?, 's', 'card', ?, 1, NULL)", (OWNER, db_ts(now - 30)))
            con.execute("INSERT INTO messages VALUES ('T1', ?, 's', 'typed', ?, 0, 'B1')", (OWNER, db_ts(now - 5)))
            con.execute("INSERT INTO messages VALUES ('T2', ?, 's', 'plain', ?, 0, NULL)", (OWNER, db_ts(now - 4)))
            con.commit()
            con.close()
            self.assertEqual(Q.quoted_message(db, OWNER, "T1", now)["id"], "B1")
            self.assertIsNone(Q.quoted_message(db, OWNER, "T2", now))

    def test_the_proposal_keeps_the_original_notes_quote(self):
        import tempfile
        from pathlib import Path
        from tests.zevbot.helpers import Clock
        with tempfile.TemporaryDirectory() as d:
            p = VC.VoiceProposals(Path(d) / "vp.json", clock=Clock())
            card = VC.card("heard", "en", heard="commented copy")
            quote = {"id": "B1", "text": "status card text", "is_from_me": True, "junk": "dropped"}
            p.put("k", VC.VoiceAsk("commented copy", "en", quote), card)
            p.put("k2", VC.VoiceAsk("commented copy", "en"), card)
            self.assertEqual(p.find("k", card)[1].quote, {"id": "B1", "text": "status card text", "is_from_me": True})
            self.assertIsNone(p.find("k2", card)[1].quote)


class TestDefaultThreshold(unittest.TestCase):
    def test_the_default_is_025_everywhere(self):
        import json as _json
        from pathlib import Path
        self.assertEqual(VC.DEFAULTS["min_confidence"], 0.25)
        self.assertEqual(enabled_settings().min_confidence, 0.25)
        example = _json.loads((Path(__file__).resolve().parents[2] / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["voice"]["min_confidence"], 0.25)
        self.assertFalse(example["voice"]["enabled"])

    def test_the_desk_bar_defaults_to_045_and_is_configurable(self):
        import json as _json
        from pathlib import Path
        self.assertEqual(enabled_settings().desk_min_confidence, 0.45)
        self.assertEqual(enabled_settings(desk_min_confidence=0.6).desk_min_confidence, 0.6)
        self.assertEqual(enabled_settings(desk_min_confidence=9).desk_min_confidence, 1.0)
        example = _json.loads((Path(__file__).resolve().parents[2] / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["voice"]["desk_min_confidence"], 0.45)

    def test_only_the_confidence_asks_for_a_yes(self):
        desk = VC.VoiceDesk(enabled_settings(), None, None)
        for conf, lang_p, speech, kind in ((0.30, 0.99, True, "text"), (0.47, 0.99, True, "text"),
                                           (0.60, 0.30, True, "text"),        # a mixed-language note: still no card
                                           (0.24, 0.99, True, "confirm"), (0.00, 0.99, True, "confirm")):
            class T:
                device = "cuda"

                def transcribe(self, path):
                    return tr("commented copy", conf=conf, lang_p=lang_p, speech=speech)
            desk.tr = T()
            import tempfile
            from pathlib import Path
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / "a.ogg"
                f.write_bytes(ogg_opus(3))
                self.assertEqual(desk._transcribe(f, f.stat().st_size, "en").kind, kind, (conf, lang_p))


class TestPilotDirectAboveThreshold(VoiceCase):
    def test_a_note_at_the_real_life_scores_runs_directly_and_never_asks_yes(self):
        for i, conf in enumerate((0.47, 0.49, 0.26)):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("answer")
            p, _ = self.pilot(self.voice_cfg(), fake, jobs=self.jobstore(f"dir{i}.db"))
            p.voice.tr = FakeTranscriber([tr("is the gate open", conf=conf, lang_p=0.4)])
            self.note(p, mid=f"DIR{i}")
            self.assertEqual(self.dry_texts(), ["answer"], conf)           # one message: the answer, no card
            self.assertEqual(fake.calls, [(OWNER, "is the gate open")])


class TestDeskBar(VoiceCase):
    """EDIT, an owner's DC correction, a closeout and a gate pass cancel WRITE state: they need desk_min_confidence
    (0.45), not min_confidence (0.25). Below it they get the I-heard card first."""

    CLOSEOUT = "add SOR HSE-0012 oil leak at the gate"

    def test_turbo_has_its_own_bars_so_a_confident_but_wrong_turbo_note_still_asks(self):
        # same 0.5 confidence: the old engine runs a model-routed note (0.5 >= 0.25), turbo (bar 0.6) asks first
        for i, (engine, asks) in enumerate((("", False), ("turbo", True))):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("answer")
            p, _ = self.pilot(self.voice_cfg(turbo_min_confidence=0.6), fake, jobs=self.jobstore(f"tb{i}.db"))
            p.voice.tr = FakeTranscriber([tr("is the gate open", conf=0.5, engine=engine)])
            self.note(p, mid=f"TB{i}")
            self.assertEqual(any("I heard" in t for t in self.dry_texts()), asks, engine)

    def test_turbo_desk_bar_applies_to_writing_desks(self):
        # a closeout at 0.5: the old desk bar 0.45 lets it run, the turbo desk bar 0.7 asks first
        for i, (engine, asks) in enumerate((("", False), ("turbo", True))):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("ok")
            p, _ = self.pilot(self.voice_cfg(turbo_desk_min_confidence=0.7), fake, jobs=self.jobstore(f"td{i}.db"))
            p.voice.tr = FakeTranscriber([tr(self.CLOSEOUT, conf=0.5, engine=engine)])
            self.note(p, mid=f"TD{i}")
            self.assertEqual(any("I heard" in t for t in self.dry_texts()), asks, engine)

    def test_the_engine_survives_the_desk_low_confidence_rebuild(self):
        seen = []
        fake = FakeResponder("ok")
        p, _ = self.pilot(self.voice_cfg(turbo_desk_min_confidence=0.7), fake, jobs=self.jobstore("eng.db"))
        orig = p._voice_file_yes
        p._voice_file_yes = lambda jid, sender, role, e, r, ts: seen.append((r.reason, r.engine)) or orig(jid, sender, role, e, r, ts)
        p.voice.tr = FakeTranscriber([tr(self.CLOSEOUT, conf=0.5, engine="turbo")])
        self.note(p, mid="ENG1")
        self.assertIn(("desk_low_confidence", "turbo"), seen)

    def test_a_closeout_command_at_030_asks_first_and_runs_on_yes(self):
        fake = FakeResponder("model")
        mdb = self.tmp / "messages.db"
        p, _ = self.pilot(self.voice_cfg(), fake, messages_db=mdb)
        p.voice.tr = FakeTranscriber([tr(self.CLOSEOUT, conf=0.3)])
        self.note(p)
        self.assertEqual(self.dry_texts(), [VC.card("heard", "en", heard=self.CLOSEOUT)])    # asked, nothing written
        make_messages_db(mdb, [("B1", OWNER, "000000000000", self.dry_texts()[0].replace("*", ""),
                                db_ts(self.clock.t - 5), 1, "", "")])
        self.clock.t += 3
        p.handle(event(chat=OWNER, mid="Y1", content="yes", ts=self.clock.t - 1))
        self.assertTrue(self.dry_texts()[-1].startswith("Added SOR"), self.dry_texts())      # the yes runs the desk
        self.assertEqual(fake.calls, [])

    def test_the_same_command_at_050_runs_directly(self):
        fake = FakeResponder("model")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.voice.tr = FakeTranscriber([tr(self.CLOSEOUT, conf=0.5)])
        self.note(p)
        self.assertTrue(self.dry_texts()[0].startswith("Added SOR"), self.dry_texts())
        self.assertEqual(len(self.dry_texts()), 1)

    def test_the_bar_is_configurable(self):
        fake = FakeResponder("model")
        p, _ = self.pilot(self.voice_cfg(desk_min_confidence=0.2), fake)
        p.voice.tr = FakeTranscriber([tr(self.CLOSEOUT, conf=0.3)])
        self.note(p)
        self.assertTrue(self.dry_texts()[0].startswith("Added SOR"), self.dry_texts())

    def test_routing_to_the_model_and_a_closeout_list_keep_the_025_bar(self):
        for i, text in enumerate(("is the gate open", "list open items")):
            self.dry_path.unlink(missing_ok=True)
            fake = FakeResponder("answer")
            p, _ = self.pilot(self.voice_cfg(), fake, jobs=self.jobstore(f"bar{i}.db"))
            p.voice.tr = FakeTranscriber([tr(text, conf=0.3)])
            self.note(p, mid=f"BAR{i}")
            self.assertFalse(any("I heard" in t for t in self.dry_texts()), text)    # no card: a read-only / model path

    def test_a_dc_correction_at_030_asks_first(self):
        class Fix:
            owners = [OWNER]
            max_age_s = 600

            class store:
                @staticmethod
                def recall_answer(key, age):
                    return {"ref_key": "MAT-LAN-0016"}
            sender_key = staticmethod(lambda j: j)
            handled = []

            def handle(self, sender, text, lang):
                self.handled.append(text)
                return "Noted the correction."
        fake = FakeResponder("model")
        p, _ = self.pilot(self.voice_cfg(), fake)
        p.corrections = fix = Fix()
        p.voice.tr = FakeTranscriber([tr("wrong, it is rev 2", conf=0.3)])
        self.note(p)
        self.assertEqual(self.dry_texts(), [VC.card("heard", "en", heard="wrong, it is rev 2")])
        self.assertEqual(fix.handled, [])                                          # nothing was written



class TestGatepassDirectAboveThreshold(FlowCase):
    def test_a_gate_pass_note_at_a_middling_score_runs_directly(self):
        self.cfg["voice"] = {"enabled": True}
        from zevbot.pilot import Pilot
        p = Pilot(self.cfg, self.state, self.outbox(self.cfg), self.model, clock=self.clock, stop_file=self.stop_file,
                  log=lambda m: None, jobs=self.jobstore("gpd.db"), messages_db=self.tmp / "none.db", llm=self.llm,
                  gatepass_service=self.svc, voice_transcriber=FakeTranscriber([tr("Wood, 5 logs", conf=0.3, lang_p=0.45)]))
        self.addCleanup(p.close)
        self.p = p
        self.mstub.add("VG1", OWNER, ogg_opus(3), "audio/ogg", "audio", "g.ogg")
        p.intake(event(chat=OWNER, mid="VG1", media="audio", ts=self.clock.t - 1))
        for _ in range(3):
            self.photo(run=False)
        self.settle()
        texts = self.texts(OWNER)
        self.assertEqual(texts.count(GPT["preparing"]), 1)
        self.assertEqual(len([f for f, _ in self.transcript(OWNER) if f.endswith(".pdf")]), 1)
        self.assertFalse(any("I heard" in t for t in texts))              # no confirm card on the way


class TestSwipeReplyVoiceNote(MediaCase):
    """The owner's live case: a voice note "commented copy" swipe-replying to the bot's status card must resolve the
    reference from the quote exactly as the typed words do (the bridge keeps an audio note's quote only in raw_proto)."""

    def setUp(self):
        super().setUp()
        from tests.zevbot import test_transmittals as TT
        self.TT = TT
        self.cache_dir = self.tmp / "tx"
        self.index = TT.make_index(self.tmp / "index.sqlite", TT.ROWS)
        self.cache = TT.TX.Cache(self.cache_dir)
        k = "HVP-PLAZA-MAT-LAN-NGB-KES-0016"
        for rev, kind, src in ((0, TT.CS.COMMENTED, "commented"), (1, TT.CS.COMMENTED, "commented"),
                               (1, TT.CS.FRESH_CLEAN, "clean"), (1, TT.CS.FRESH_SIGNED, "signed")):
            f = TT.make_form(self.tmp / f"s{rev}{kind}.pdf", k, rev, src)
            self.cache.put(("MAT", "LAN", 16), rev, kind, f.read_bytes(), 1, TT.TX.RANK_LOCAL, str(f), f.stat().st_mtime)
        self.model = TT._Model()
        cfg = self.mcfg(roles={OWNER: "owner", SECOND: "dc"}, voice={"enabled": True})
        cfg["paths"]["gmail_index"] = str(self.index)
        cfg["transmittals"] = {"dir": str(self.cache_dir)}
        self.msgdb = self.tmp / "messages.db"
        con = sqlite3.connect(self.msgdb)
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                    "is_from_me BOOLEAN, media_type TEXT, filename TEXT, reply_to_message_id TEXT, "
                    "reply_to_sender_jid TEXT, raw_proto BLOB, PRIMARY KEY (id, chat_jid))")
        con.commit()
        con.close()
        self.p, _ = self.pilot(cfg, self.model, messages_db=self.msgdb)
        self.p.od_progress_s = 0
        self.ft = self.p.voice.tr = FakeTranscriber()
        self.n = 0

    def row(self, mid, text, from_me, media="", reply_to=None, raw=None, ts_back=1):
        from tests.zevbot.test_jobs_inbox import db_ts
        con = sqlite3.connect(self.msgdb)
        con.execute("INSERT OR REPLACE INTO messages (id, chat_jid, sender, content, timestamp, is_from_me, media_type, "
                    "filename, reply_to_message_id, raw_proto) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (mid, OWNER, "000000000001", text, db_ts(self.clock.t - ts_back), int(from_me), media,
                     "a.ogg" if media else "", reply_to, raw))
        con.commit()
        con.close()

    def typed(self, text, reply_to=None):
        self.clock.t += 5
        n = len(self.dry())
        mid = f"T{self.clock.t}"
        self.row(mid, text, False, reply_to=reply_to, raw=b"\x0a\x02ok", ts_back=-4)   # a typed row: not forwarded
        self.p.intake(event(chat=OWNER, mid=mid, content=text, ts=self.clock.t - 1))
        self.p.run_ready()
        return self.dry()[n:]

    def card(self):
        """The bot's status/cover card for MAT-LAN-0016, as the bridge stored it; -> (its id, its text)."""
        out = self.typed("fresh cover page of MAT-LAN-0016")
        text = out[0]["payload"]["message"]
        self.n += 1
        self.row(f"BOT{self.n}", text, True, ts_back=2)
        return f"BOT{self.n}", text

    def voice(self, text, conf, quote_id):
        self.clock.t += 5
        n = len(self.dry())
        self.n += 1
        mid = f"VQ{self.n}"
        self.row(mid, "", False, media="audio", raw=audio_proto(quote_id), ts_back=-4)      # reply_to_message_id stays NULL
        self.mstub.add(mid, OWNER, ogg_opus(3), "audio/ogg", "audio", "v.ogg")
        self.ft.results = [tr(text, conf=conf)]
        self.p.intake(event(chat=OWNER, mid=mid, media="audio", ts=self.clock.t - 1))
        self.clock.t += 4
        self.p.run_ready()
        return self.dry()[n:]

    @staticmethod
    def texts_of(out):
        return [o["payload"]["message"] for o in out]

    def test_the_typed_baseline_resolves_the_ref_from_the_quote(self):
        bot_id, _ = self.card()
        out = self.typed("commented copy", reply_to=bot_id)
        self.assertEqual([o["class"] for o in out], ["request"], out)
        self.assertIn("MAT-LAN-NGB-KES-0016", out[0]["payload"]["message"])
        self.assertEqual(self.model.calls, [])

    def test_a_swipe_reply_voice_note_serves_the_quoted_ref_like_typed_text(self):
        bot_id, _ = self.card()
        typed = self.typed("commented copy", reply_to=bot_id)
        spoken = self.voice("commented copy", 0.9, bot_id)
        self.assertEqual([o["class"] for o in spoken], ["request"], spoken)
        self.assertEqual(self.texts_of(spoken), self.texts_of(typed))            # the same file and caption
        self.assertEqual(self.model.calls, [])                                   # never "Which submittal?" nor the model
        self.assertEqual(self.p.style_problems, [])

    def test_a_note_just_above_the_threshold_still_runs_directly_with_its_quote(self):
        bot_id, _ = self.card()
        spoken = self.voice("commented copy", 0.3, bot_id)
        self.assertEqual([o["class"] for o in spoken], ["request"], spoken)      # a file send runs directly, no card
        self.assertFalse(any("I heard" in t for t in self.texts_of(spoken)))

    def test_a_note_below_the_threshold_keeps_its_quote_through_the_confirm_card(self):
        bot_id, _ = self.card()
        typed = self.typed("commented copy", reply_to=bot_id)
        out = self.voice("commented copy", 0.1, bot_id)
        self.assertEqual(self.texts_of(out), [VC.card("heard", "en", heard="commented copy")])    # the card, nothing sent
        card_text = out[0]["payload"]["message"]
        self.n += 1
        card_id = f"BOT{self.n}"
        self.row(card_id, card_text, True, ts_back=3)                            # the card as the bridge stored it
        yes = self.typed("yes", reply_to=card_id)                                # the yes quotes the CARD, not the status card
        self.assertEqual([o["class"] for o in yes], ["request"], yes)
        self.assertEqual(self.texts_of(yes), self.texts_of(typed))
        self.assertEqual(self.model.calls, [])
        # used once, and the override does not leak to other messages that reuse nothing: a later plain request is plain
        self.assertEqual(self.p._quote_override.get((OWNER, "nothing")), None)

    def test_the_override_is_pruned_once_the_job_is_done(self):
        bot_id, _ = self.card()
        out = self.voice("commented copy", 0.1, bot_id)
        self.n += 1
        card_id = f"BOT{self.n}"
        self.row(card_id, out[0]["payload"]["message"], True, ts_back=3)
        self.typed("yes", reply_to=card_id)
        self.assertEqual(self.p._quote_override, {})

    def test_a_quoted_spoken_yes_still_gets_the_approval_card(self):
        bot_id, _ = self.card()
        for i, word in enumerate(("yes", "ok")):
            out = self.voice(word, 0.9, bot_id)                         # a swipe-reply voice note saying yes
            self.assertEqual(self.texts_of(out), [VC.card("approval", "en")], word)
            self.assertEqual([o.get("class") for o in out if o.get("class") == "request"], [])
        self.assertEqual(self.model.calls, [])

    def test_a_confirmed_note_that_quoted_nothing_does_not_pick_up_the_cards_quote(self):
        out = self.voice("commented copy", 0.1, None)
        card_text = out[0]["payload"]["message"]
        self.n += 1
        card_id = f"BOT{self.n}"
        self.row(card_id, card_text, True, ts_back=3)
        yes = self.typed("yes", reply_to=card_id)
        self.assertEqual([o.get("class") for o in yes if o.get("class") == "request"], [])    # no ref: no file from the card
        self.assertTrue(any("Which submittal" in o["payload"]["message"] or "submittal" in o["payload"]["message"].lower()
                            for o in yes), yes)


if __name__ == "__main__":
    unittest.main()


# ---------- turbo-specific confidence bars, and the one re-check after an idle unload ----------
class TestTurboConfidence(unittest.TestCase):
    def test_transcript_and_outcome_carry_the_engine(self):
        m = TurboModel()
        t = turbo_transcriber(lambda s, d, c: m)
        self.assertEqual(t.transcribe("a").engine, "turbo")
        self.assertEqual(make_transcriber(lambda s, d, c: FakeModel()).transcribe("a").engine, "")
        fb = turbo_transcriber(lambda s, d, c: FakeModel(), cuda=0)
        self.assertEqual(fb.transcribe("a").engine, "")                      # the fallback keeps the old bars

    def test_turbo_default_bars_are_the_measured_ones_and_in_the_example_config(self):
        self.assertEqual((VC.DEFAULTS["turbo_min_confidence"], VC.DEFAULTS["turbo_desk_min_confidence"]), (0.45, 0.60))
        example = json.loads((__import__("pathlib").Path(__file__).resolve().parents[2] / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual((example["voice"]["turbo_min_confidence"], example["voice"]["turbo_desk_min_confidence"]), (0.45, 0.6))
        self.assertEqual(example["voice"]["engine"], "faster-whisper")                # the switch stays explicit

    def test_the_engine_survives_the_confirm_outcome_of_the_desk(self):
        s = enabled_settings(turbo_min_confidence=0.6)
        for engine, conf, kind in (("turbo", 0.5, "confirm"), ("turbo", 0.9, "text")):
            desk = VC.VoiceDesk(s, FakeTranscriber([tr("is the gate open", conf=conf, engine=engine)]), None)
            with __import__("tempfile").TemporaryDirectory() as d:
                f = __import__("pathlib").Path(d) / "n.ogg"
                f.write_bytes(ogg_opus(4.0))
                o = desk._transcribe(f, f.stat().st_size, "en")
            self.assertEqual((o.kind, o.engine), (kind, engine))

    def test_turbo_bars_are_separate_settings_used_only_for_turbo(self):
        s = enabled_settings(min_confidence=0.3, desk_min_confidence=0.5, turbo_min_confidence=0.6,
                             turbo_desk_min_confidence=0.8)
        self.assertEqual((s.min_conf(""), s.desk_min_conf("")), (0.3, 0.5))
        self.assertEqual((s.min_conf("turbo"), s.desk_min_conf("turbo")), (0.6, 0.8))
        d = enabled_settings()
        self.assertEqual((d.turbo_min_confidence, d.turbo_desk_min_confidence), (VC.DEFAULTS["turbo_min_confidence"],
                                                                                 VC.DEFAULTS["turbo_desk_min_confidence"]))
        self.assertEqual(enabled_settings(turbo_min_confidence=9).turbo_min_confidence, 1.0)


class TestTurboIdleRecheck(unittest.TestCase):
    def test_one_recheck_after_an_idle_unload_then_the_fallback_for_good(self):
        got = []

        def factory(s, d, c):
            got.append((s.model, d))
            return TurboModel(boom=RuntimeError("cuBLAS")) if d == "cuda" else FakeModel()
        clock = FakeClock()
        t = VC.Transcriber(enabled_settings(engine="whisper-turbo", idle_unload_s=10), factory=factory, cuda_count=lambda: 1,
                           loader=lambda p, n=None: ([0.1], 5.0), clock=clock, auto_unload=False,
                           vram_free=lambda: 4000.0, normalizer=lambda a: a)
        t.transcribe("a")                                         # turbo fails, small runs on the CPU
        self.assertFalse(t.turbo_active)
        clock.t += 60
        self.assertTrue(t.maybe_unload())                         # idle unload: one more try of turbo
        t.transcribe("b")
        self.assertEqual([g[1] for g in got], ["cuda", "cpu", "cuda", "cpu"])
        clock.t += 60
        self.assertTrue(t.maybe_unload())
        t.transcribe("c")                                         # no third try
        self.assertEqual([g[1] for g in got], ["cuda", "cpu", "cuda", "cpu", "cpu"])

    def test_a_good_recheck_gets_turbo_back(self):
        state = {"boom": True}

        def factory(s, d, c):
            if d == "cuda":
                return TurboModel(boom=RuntimeError("x")) if state["boom"] else TurboModel()
            return FakeModel()
        clock = FakeClock()
        t = VC.Transcriber(enabled_settings(engine="whisper-turbo", idle_unload_s=10), factory=factory, cuda_count=lambda: 1,
                           loader=lambda p, n=None: ([0.1], 5.0), clock=clock, auto_unload=False,
                           vram_free=lambda: 4000.0, normalizer=lambda a: a)
        t.transcribe("a")
        state["boom"] = False
        clock.t += 60
        t.maybe_unload()
        self.assertEqual(t.transcribe("b").engine, "turbo")
        self.assertTrue(t.turbo_active)
