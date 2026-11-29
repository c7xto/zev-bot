"""I1 (bot side): a photo / file whose download fails gets ONE line ("I could not open your photo, please send it
again") instead of a second request for photos; nothing re-asks, nothing is sent twice."""
from __future__ import annotations

from zevbot.gatepass import flow as F
from zevbot import housestyle as H
from zevbot.media import MEDIA_FAILED_TEXT, download_failed, media_failed_text
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, FakeResponder, event
from tests.zevbot.test_media_support import JPG, MediaCase

PHOTO_FAILED = MEDIA_FAILED_TEXT["en"]["image"]
FILE_FAILED = MEDIA_FAILED_TEXT["en"]["file"]


class TestHelper(MediaCase):
    def test_exact_line_and_reasons(self):
        self.assertEqual(PHOTO_FAILED, "⚠️ *Photo not opened*" + chr(10) * 2 + "_Please send it again._")        # a house-style card
        self.assertEqual(H.problems(PHOTO_FAILED, strict=True), [])
        for r in ("download_http_500", "download_unreachable:URLError", "no_bridge_client", "write_failed:OSError"):
            self.assertTrue(download_failed(r), r)
        for r in ("too_large", "media_type_not_allowed", "content_mismatch", "media_too_large", "", None):
            self.assertFalse(download_failed(r), r)

    def test_line_only_when_nothing_usable_arrived(self):
        failed = {"kind": "image", "status": "rejected", "reason": "download_http_500"}
        saved = {"kind": "image", "status": "saved", "reason": ""}
        policy = {"kind": "document", "status": "rejected", "reason": "extension_not_allowed"}
        self.assertEqual(media_failed_text([failed]), PHOTO_FAILED)
        self.assertIsNone(media_failed_text([failed, saved]))
        self.assertIsNone(media_failed_text([policy]))
        self.assertEqual(media_failed_text([dict(failed, kind="document")]), FILE_FAILED)
        self.assertEqual(media_failed_text([failed], "ar"), MEDIA_FAILED_TEXT["ar"]["image"])


class TestModelPath(MediaCase):
    def test_failed_photo_alone_gets_the_line_and_no_model_call(self):
        fake = FakeResponder()
        p, _ = self.pilot(self.mcfg(media={"album_window_s": 0}), fake)
        p.handle(event(mid="GONE1", media="image"))           # the bridge cannot download it (stub: 500)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.dry_texts().count(PHOTO_FAILED), 1)
        atts = p.jobs.attachments(1)
        self.assertTrue(download_failed(atts[0]["reason"]))

    def test_failed_photo_with_text_tells_the_model_it_did_not_download(self):
        fake = FakeResponder("Please send the photo again.")
        p, _ = self.pilot(self.mcfg(), fake)
        p.handle(event(mid="GONE2", media="image", ts=self.clock.t - 1))
        p.handle(event(mid="T1", content="is this load ok?", ts=self.clock.t - 1))
        self.clock.t += 61
        p.run_ready()
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("could not be downloaded", fake.calls[0][1])
        self.assertNotIn("type or size not allowed", fake.calls[0][1])
        self.assertNotIn(PHOTO_FAILED, self.dry_texts())     # one message for the job: the model's answer

    def test_one_failed_one_saved_runs_normally(self):
        fake = FakeResponder("Got one photo.")
        p, _ = self.pilot(self.mcfg(), fake)
        self.mstub.add("OK1", OWNER, JPG, "image/jpeg", "image", "image_1.jpg")
        p.handle(event(mid="OK1", media="image", ts=self.clock.t - 1))
        p.handle(event(mid="GONE3", media="image", ts=self.clock.t - 1))
        self.clock.t += 61
        p.run_ready()
        self.assertIn("1 photo(s)", fake.calls[0][1])
        self.assertIn("1 file(s) could not be downloaded", fake.calls[0][1])
        self.assertNotIn(PHOTO_FAILED, self.dry_texts())


class TestGatepassPath(FlowCase):
    def failed_photo(self, caption=""):
        self.ensure_mode(OWNER)
        self._photo += 1
        res = self.p.intake(event(chat=OWNER, mid=f"LOST{self._photo}", media="image", content=caption,
                                  ts=self.clock.t - 1))
        self.clock.t += 1
        self.settle()
        return res

    def test_failed_photo_gets_the_line_instead_of_send_the_photos(self):
        self.failed_photo(caption="gate pass, Wood 5 logs")
        self.assertEqual(self.texts(), [PHOTO_FAILED])
        self.assertNotIn(F.TEXTS["en"]["photos"], self.texts())
        self.photo()                                        # the resent photo continues the same request
        self.assertEqual(self.texts(), [PHOTO_FAILED, F.TEXTS["en"]["preparing"]])

    def test_failed_photo_on_its_own_is_one_line(self):
        self.failed_photo()
        self.assertEqual(self.texts(), [PHOTO_FAILED])
