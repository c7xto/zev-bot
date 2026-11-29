"""Phase 5 F3: the HSE noise report (day / night). SYNTHETIC only: invented templates built here with python-docx,
invented meter photos with a burned-in time drawn by PIL. Never a client form or a real photo."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

import docx
from docx.shared import Cm, Pt
from PIL import Image, ImageDraw, ImageFont

from zevbot.hse import noise as N
from zevbot.hse import noise_desk as ND
from zevbot.hse import noise_ocr as NO

MON = dt.date(2026, 11, 16)           # a Monday
SUN = dt.date(2026, 11, 22)


def _font(size, bold=False):
    for name in (("arialbd.ttf" if bold else "arial.ttf"), "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def meter_photo(path: Path, stamp: dt.datetime | None, db=63.4, text=None) -> str:
    """A synthetic meter photo: the phone's time strip on top, a big dB number and the maker's name."""
    im = Image.new("RGB", (900, 1200), (70, 90, 70))
    d = ImageDraw.Draw(im)
    if stamp is not None or text:
        d.rectangle([0, 0, 900, 70], fill=(0, 0, 0))
        t = text or (stamp.strftime("%A, %B %d, %Y at ") + stamp.strftime("%I:%M %p").lstrip("0"))
        d.text((12, 14), t, fill="white", font=_font(34))
    d.rectangle([180, 380, 720, 820], fill=(200, 210, 190))
    d.text((250, 520), f"{db:.1f}", fill="black", font=_font(150, True))
    d.text((300, 860), "CROWN", fill="white", font=_font(34))
    im.save(path)
    return str(path)


def _png(colour, size=(60, 40)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "PNG")
    return b.getvalue()


def _label(h: int) -> str:
    f = lambda x: f"{x % 12 or 12} {'AM' if x < 12 else 'PM'}"   # noqa: E731
    return f"{f(h)} to {f((h + 1) % 24)}"


def make_template(kind: str, path: Path, drop_slot: int | None = None, limits: bool = True,
                  exceeded_line: bool = True) -> Path:
    """A synthetic form shaped like the real one: header table (DATE, NMR #), labelled photo slots holding sample
    pictures, the empty 05:00 / 17:00 cell, a signature table with a 'signature scan' picture and old dates."""
    d = docx.Document()
    head = d.add_table(rows=3, cols=5)
    head.cell(0, 0).text, head.cell(0, 3).text, head.cell(0, 4).text = "PROJECT", "DATE", "30-September-2026"
    head.cell(1, 3).text = "NMR #"
    dr = head.cell(0, 4).paragraphs[0].runs[0]            # the value cells' look: a set font, bold, a size
    dr.font.name, dr.bold, dr.font.size = "Arial", True, Pt(11)
    hours = [h for h in N.KIND[kind]["slots"] if h != drop_slot] + [N.KIND[kind]["extra"]]
    grid = d.add_table(rows=2 * ((len(hours) + 1) // 2), cols=2)
    for i, h in enumerate(hours):
        r, c = 2 * (i // 2), i % 2
        grid.cell(r, c).text = _label(h)
        if h != N.KIND[kind]["extra"]:
            grid.cell(r + 1, c).paragraphs[0].add_run().add_picture(io.BytesIO(_png((255, 0, 0))), width=Cm(9),
                                                                    height=Cm(7))
    lim = d.add_table(rows=2, cols=1)                     # the SOP limits picture: kept
    lim.cell(0, 0).text = "Allowable Noise Level as per SOP" if limits else "Limits"
    lim.cell(1, 0).paragraphs[0].add_run().add_picture(io.BytesIO(_png((0, 200, 0), (70, 50))), width=Cm(8),
                                                       height=Cm(5))
    if exceeded_line:                                     # the form's question, split over runs like the real one
        q = d.add_table(rows=1, cols=1).cell(0, 0).paragraphs[0]
        for t in ("Has the noise level exceeded the ", "permissible limit? ", "No", " (Yes or No)"):
            q.add_run(t).bold = (t == "No")                  # the form's answer token is bold
    sig = d.add_table(rows=3, cols=4)
    for c, t in enumerate(("By", "Name", "Date", "Signature")):
        sig.cell(0, c).text = t
    sig.cell(1, 0).text, sig.cell(1, 1).text, sig.cell(1, 2).text = "Prepared", "Officer A", "29/09/2026"
    sig.cell(2, 0).text, sig.cell(2, 1).text, sig.cell(2, 2).text = "Acknowledged", "Manager B", "29/09/2026"
    sig.cell(1, 3).paragraphs[0].add_run().add_picture(io.BytesIO(_png((0, 0, 255), (80, 20))), width=Cm(4),
                                                       height=Cm(1))
    d.add_paragraph().add_run().add_picture(io.BytesIO(_png((0, 0, 120), (90, 30))), width=Cm(15),
                                            height=Cm(3))  # a scanned signed block floating in the body
    d.save(str(path))
    return path


def at(d: dt.date, h: int, m: int = 10) -> dt.datetime:
    day = d if h >= 6 else d + dt.timedelta(days=1)
    return dt.datetime.combine(day, dt.time(h, m))


class TestStamp(unittest.TestCase):
    def test_formats_and_ocr_misreads(self):
        want = dt.datetime(2026, 10, 7, 21, 4)
        for t in ("Wednesday, October 7, 2026 at 9:04 PM", "Wednesday, 7 October 2026 9:04 PM",
                  "Wednesday,0ctober7,2026at9:04PM", "Wednesday 7 0ctober 2026 9:04 PM", "Wednesday07October2026at9:04pm",
                  "Wednesday, 0ctober 7, 2026 at 9:04 PM"):
            self.assertEqual(N.parse_stamp(t), want, t)
        self.assertEqual(N.parse_stamp("Monday, 16 N0vember 2026 6:15 AM"), dt.datetime(2026, 11, 16, 6, 15))

    def test_the_weekday_must_match_the_date(self):
        self.assertIsNone(N.parse_stamp("Wednesday, October 8, 2026 at 9:04 PM"))      # 8 Oct 2026 is a Thursday
        self.assertIsNotNone(N.parse_stamp("Thursday, October 8, 2026 at 9:04 PM"))

    def test_never_a_partial_or_impossible_time(self):
        for t in ("Wednesday, October 2026 at 9:04 PM", "October 7, 2026", "9:04 PM", "Wednesday, 7 October 2026",
                  "Wednesday 7 October 8 2026 at 9:04 PM", "Wednesday, October 7, 2026 at 13:04 PM",
                  "Wednesday, February 30, 2026 at 9:04 PM", "", "63.4"):
            self.assertIsNone(N.parse_stamp(t), t)


class TestSlots(unittest.TestCase):
    def test_windows_and_hours(self):
        self.assertEqual(N.window(N.DAY, MON), (at(MON, 6, 0), at(MON, 18, 0)))
        self.assertEqual(N.window(N.NIGHT, MON), (at(MON, 18, 0), dt.datetime(2026, 11, 17, 6, 0)))
        self.assertEqual(N.hours_of(N.NIGHT), (18, 19, 20, 21, 22, 23, 0, 2, 3, 4, 5))
        self.assertNotIn(1, N.hours_of(N.NIGHT))
        self.assertNotIn(13, N.hours_of(N.DAY))
        self.assertEqual(len(N.KIND[N.NIGHT]["slots"]), 10)
        self.assertEqual(len(N.KIND[N.DAY]["slots"]), 10)

    def test_night_gap_and_never_moved(self):
        ps = [N.Photo("a", at(MON, 0, 40)), N.Photo("b", at(MON, 1, 30)), N.Photo("c", at(MON, 2, 5))]
        p = N.plan(N.NIGHT, MON, ps)
        self.assertEqual(sorted(p.filled), [0, 2])
        self.assertEqual([x.path for x in p.no_slot], ["b"])          # 01:30 is never put in 00 or 02
        self.assertIn(1, [h for h in range(24) if h not in N.hours_of(N.NIGHT)])
        self.assertIn("01:30 (no slot for that hour)", N.caption(p))

    def test_one_photo_per_hour_the_earliest(self):
        ps = [N.Photo("late", at(MON, 9, 50)), N.Photo("early", at(MON, 9, 5))]
        p = N.plan(N.DAY, MON, ps)
        self.assertEqual(p.filled[9].path, "early")
        self.assertEqual([x.path for x in p.extra], ["late"])

    def test_empty_slots_listed_and_outside_or_unread_counted(self):
        ps = [N.Photo("a", at(MON, 6)), N.Photo("b", None), N.Photo("c", at(MON + dt.timedelta(days=1), 7))]
        p = N.plan(N.DAY, MON, ps)
        self.assertEqual(list(p.filled), [6])
        self.assertEqual(p.unreadable, 1)
        self.assertEqual(p.outside, 1)
        cap = N.caption(p, 7)
        for h in (7, 8, 9, 10, 11, 12, 14, 15, 16, 17):
            self.assertIn(N.slot_label(h), cap)
        self.assertNotIn("06:00-07:00", cap)
        self.assertIn("1 with no readable time on the photo", cap)
        self.assertIn("1 timed outside this report", cap)


class TestNumbering(unittest.TestCase):
    def test_refuses_without_a_starting_number(self):
        for bad in (None, 0, -3, "12", True, 1.5):
            with self.assertRaises(N.NumberError):
                N.report_number(N.DAY, MON, {}, bad)

    def test_first_then_one_per_mon_sat_day(self):
        book = {}
        self.assertEqual(N.report_number(N.DAY, MON, book, 200), 200)
        book = {N.DAY: {MON.isoformat(): 200}}
        self.assertEqual(N.report_number(N.DAY, MON, book, 999), 200)                          # same date, same number
        self.assertEqual(N.report_number(N.DAY, MON + dt.timedelta(days=5), book, None), 205)    # Saturday
        self.assertEqual(N.report_number(N.DAY, MON + dt.timedelta(days=7), book, None), 206)    # next Monday
        with self.assertRaises(N.NumberError):
            N.report_number(N.DAY, MON - dt.timedelta(days=1), book, None)                      # before the last
        with self.assertRaises(N.NumberError):
            N.report_number(N.NIGHT, SUN, {}, 5)                                                # no Sunday number

    def test_file_name_is_safe_and_night_is_filed_under_its_morning(self):
        self.assertEqual(N.file_name(N.NIGHT, MON, 151), "Noise Monitoring Report-Night 151 - 17 November 2026.docx")
        self.assertEqual(N.file_name(N.DAY, MON, 9, "Report ({n}) / {date}.docx"), "Report 9 16 November 2026.docx")


class FillCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zevbot-noise-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def photos(self, kind, d, skip=()):
        out = []
        for i, h in enumerate(N.hours_of(kind)):
            if h in skip:
                continue
            t = at(d, h, 12)
            out.append(N.Photo(meter_photo(self.tmp / f"{kind}{d:%m%d}{h:02d}.jpg", t, 60 + i), t))
        return out


class TestFill(FillCase):
    def _blob(self, doc, pic):
        return doc.part.related_parts[pic[2]].blob

    def test_slots_photos_blanks_signature_and_header(self):
        tpl = make_template(N.NIGHT, self.tmp / "night.docx")
        p = N.plan(N.NIGHT, MON, self.photos(N.NIGHT, MON, skip=(21, 5)))
        out = N.fill(tpl, p, 151, self.tmp / "out" / "r.docx")
        doc = docx.Document(str(out))
        slots = N.slots_of(doc)
        self.assertEqual(sorted(slots), sorted(N.hours_of(N.NIGHT)))
        for h in N.KIND[N.NIGHT]["slots"]:
            blob = self._blob(doc, slots[h]["pics"][0])
            im = Image.open(io.BytesIO(blob))
            if h == 21:
                self.assertEqual(im.getpixel((5, 5)), (255, 255, 255))            # empty: a blank, no sample photo
            else:
                self.assertEqual(blob, N.photo_jpeg(p.filled[h].path))            # the full photo of that hour
        self.assertEqual(slots[5]["pics"], [])                                   # no 05:00 photo: the cell stays empty
        self.assertEqual(" ".join(doc.tables[0].cell(0, 4).text.split()), "16-November-2026")
        self.assertEqual(doc.tables[0].cell(1, 4).text, "151")
        sig = N._signature_table(doc)
        self.assertEqual([N._pictures(c) for r in sig.rows for _, c in N._cells(r) if N._pictures(c)], [])
        self.assertEqual([sig.cell(1, 2).text, sig.cell(2, 2).text], ["16/11/2026", "16/11/2026"])
        self.assertEqual([sig.cell(1, 1).text, sig.cell(2, 1).text], ["Officer A", "Manager B"])   # names untouched
        with zipfile.ZipFile(out) as z:                                         # no hidden copy of samples / scans
            blobs = [z.read(n) for n in z.namelist() if n.startswith("word/media/")]
        self.assertNotIn(_png((255, 0, 0)), blobs)
        self.assertNotIn(_png((0, 0, 255), (80, 20)), blobs)
        self.assertNotIn(_png((0, 0, 120), (90, 30)), blobs)               # the floating scan is gone too
        self.assertIn(_png((0, 200, 0), (70, 50)), blobs)                  # the limits table stays
        self.assertEqual(len(N._body_pictures(doc)), 10 + 1)               # 10 slots + the limits picture

    def test_the_extra_slot_gets_its_photo(self):
        tpl = make_template(N.DAY, self.tmp / "day.docx")
        p = N.plan(N.DAY, MON, self.photos(N.DAY, MON))
        doc = docx.Document(str(N.fill(tpl, p, 3, self.tmp / "d.docx")))
        pics = N.slots_of(doc)[17]["pics"]
        self.assertEqual(len(pics), 1)
        self.assertEqual(self._blob(doc, pics[0]), N.photo_jpeg(p.filled[17].path))

    def test_a_changed_form_is_never_filled(self):
        for i, kw in enumerate(({"drop_slot": 14}, {"limits": False}, {"exceeded_line": False})):
            tpl = make_template(N.DAY, self.tmp / f"bad{i}.docx", **kw)
            with self.assertRaises(N.TemplateError, msg=kw):
                N.fill(tpl, N.plan(N.DAY, MON, self.photos(N.DAY, MON)), 3, self.tmp / "x.docx")
            self.assertFalse((self.tmp / "x.docx").exists())


def _question(doc) -> str:
    for t in doc.tables:
        for row in t.rows:
            for c in row.cells:
                if "exceeded" in c.text:
                    return c.text
    return ""


class TestExceeded(FillCase):
    """'Has the noise level exceeded the permissible limit?' is computed, never fixed text."""

    def _plan(self, readings: dict):
        ps = [N.Photo(f"p{h}", at(MON, h, 15), v) for h, v in readings.items()]
        return N.plan(N.DAY, MON, ps)

    def test_all_read_and_under_is_no(self):
        e = N.exceeded(self._plan({6: 49.0, 9: 69.9, 16: 70.0}), 70, 50)    # 06:00 starts in the SOP night
        self.assertEqual(e.answer, "No")
        self.assertIn("Exceeded: No (3 readings", N.caption(self._plan({6: 49.0}), 1, e))

    def test_any_over_is_yes_and_named(self):
        p = self._plan({6: 51.5, 9: 60.0, 16: 72.3, 10: None})
        e = N.exceeded(p, 70, 50)
        self.assertEqual(e.answer, "Yes")
        self.assertEqual([lb for lb, _, _ in e.over], ["06:00-07:00", "16:00-17:00"])
        cap = N.caption(p, 1, e)
        self.assertIn("06:00-07:00 (51.5 dB, limit 50)", cap)
        self.assertIn("16:00-17:00 (72.3 dB, limit 70)", cap)
        self.assertIn("Reading not read for 10:00-11:00", cap)

    def test_unread_or_no_limits_is_blank(self):
        p = self._plan({7: 60.0, 9: None})
        for e in (N.exceeded(p, 70, 50), N.exceeded(self._plan({7: 60.0}), None, None),
                  N.exceeded(self._plan({7: 60.0}), 70, None), N.exceeded(self._plan({7: 60.0}), True, 0)):
            self.assertIsNone(e.answer)
            self.assertIn("Exceeded? not filled: confirm before signing", N.caption(p, 1, e))
        self.assertTrue(N.exceeded(self._plan({7: 60.0}), None, None).limits_missing)

    def test_night_slots_follow_the_sop_hours(self):
        p = N.plan(N.NIGHT, MON, [N.Photo("a", at(MON, 19, 5), 65.0), N.Photo("b", at(MON, 22, 5), 55.0)])
        e = N.exceeded(p, 70, 50)                       # 19:00 is SOP day (limit 70), 22:00 SOP night (limit 50)
        self.assertEqual(e.over, (("22:00-23:00", 55.0, 50.0),))

    def test_readings_not_in_a_slot_count_too(self):
        ps = [N.Photo("a", at(MON, 9, 5), 60.0), N.Photo("b", at(MON, 9, 40), 80.0),     # a second 09 photo
              N.Photo("c", at(MON, 13, 5), 90.0), N.Photo("d", at(MON, 10, 5), 61.0)]    # 13: no slot
        p = N.plan(N.DAY, MON, ps)
        e = N.exceeded(p, 70, 50)
        self.assertEqual(e.answer, "Yes")
        self.assertEqual([lb for lb, _, _ in e.over], ["09:40 (not in a slot)", "13:05 (not in a slot)"])
        quiet = N.plan(N.DAY, MON, ps[:1] + [N.Photo("b", at(MON, 9, 40), None), ps[3]])
        self.assertIsNone(N.exceeded(quiet, 70, 50).answer)          # an unread unplaced reading: blank, not No

    def test_non_finite_numbers_are_never_trusted(self):
        nan, inf = float("nan"), float("inf")
        self.assertIsNone(N.exceeded(self._plan({7: nan}), 70, 50).answer)
        self.assertIsNone(N.exceeded(self._plan({7: 60.0}), inf, 50).answer)
        self.assertIsNone(N.exceeded(self._plan({7: 60.0}), 70, nan).answer)

    def test_a_no_says_what_it_rests_on(self):
        p = self._plan({7: 60.0, 9: 65.5})
        self.assertIn("Exceeded: No (2 readings, highest 65.5 dB).", N.caption(p, 1, N.exceeded(p, 70, 50)))

    def test_filled_text_keeps_the_forms_look(self):
        tpl = make_template(N.DAY, self.tmp / "f.docx")
        doc = docx.Document(str(N.fill(tpl, N.plan(N.DAY, MON, self.photos(N.DAY, MON)), 123, self.tmp / "f1.docx",
                                       "Yes")))
        date_run = doc.tables[0].cell(0, 4).paragraphs[0].runs[0]
        nmr_run = doc.tables[0].cell(1, 4).paragraphs[0].runs[0]
        self.assertEqual(nmr_run.text, "123")
        for attr in ("name", "size"):                                  # NMR # like the date, never the default font
            self.assertEqual(getattr(nmr_run.font, attr), getattr(date_run.font, attr), attr)
        self.assertTrue(nmr_run.bold)
        q = next(c for t in doc.tables for row in t.rows for c in row.cells if "exceeded" in c.text)
        ans = [r for r in q.paragraphs[0].runs if r.text.strip() == "Yes"]
        self.assertEqual(len(ans), 1)
        self.assertTrue(ans[0].bold)                                   # the answer keeps the token's bold

    def test_the_form_line_is_written_never_left_as_no(self):
        tpl = make_template(N.DAY, self.tmp / "q.docx")
        p = N.plan(N.DAY, MON, self.photos(N.DAY, MON))
        for answer, want in (("Yes", "limit? Yes (Yes or No)"), ("No", "limit? No (Yes or No)"), (None, None)):
            doc = docx.Document(str(N.fill(tpl, p, 3, self.tmp / f"q{answer}.docx", answer)))
            q = " ".join(_question(doc).split())
            if want:
                self.assertIn(want, q)
            else:
                self.assertIn("limit? (Yes or No)", q)               # blank: no Yes, no No
                self.assertNotIn("No (Yes", q)


class FakeReading:
    pass


class TestDesk(FillCase):
    def setUp(self):
        super().setUp()
        (self.tmp / "hse" / "templates").mkdir(parents=True)
        for k in N.KIND:
            make_template(k, self.tmp / "hse" / "templates" / N.KIND[k]["template"])
        self.readings = {}
        self.cfg = {"hse": {"noise": {"enabled": True, "dir": str(self.tmp / "hse"),
                                      "next_number": {"day": 200, "night": 150}}}}
        self.out = self.tmp / "out"

    def desk(self, cfg=None):
        d = ND.NoiseDesk.from_config(cfg or self.cfg, lambda s: "k" + str(abs(hash(s)) % 997), lambda: 0,
                                     out_folder=lambda who: self.out / "who", log=lambda m: None)
        d.reader = lambda path: self.readings[path]
        return d

    def send(self, desk, kind, d, skip=(), meter=True, db=60.0):
        for ph in self.photos(kind, d, skip):
            self.readings[ph.path] = NO.Reading(ph.stamp, meter, db)
            desk.take_photo("971500000001@s.whatsapp.net", ph.path)

    def test_build_reply_and_numbering(self):
        desk = self.desk()
        self.send(desk, N.NIGHT, MON, skip=(22,))
        res = desk.build("971500000001@s.whatsapp.net", N.NIGHT, MON)
        self.assertIsNotNone(res.path)
        self.assertTrue(res.path.is_file())
        self.assertEqual(res.path.parent, self.out / "who" / "hse-noise")
        self.assertIn("No. 150", res.reply)
        self.assertIn("22:00-23:00", res.reply)
        again = desk.build("971500000001@s.whatsapp.net", N.NIGHT, MON)
        self.assertIn("No. 150", again.reply)                                    # the same report keeps its number
        self.send(desk, N.NIGHT, MON + dt.timedelta(days=1))
        self.assertIn("No. 151", desk.build("971500000001@s.whatsapp.net", N.NIGHT, MON + dt.timedelta(days=1)).reply)

    def test_the_report_answers_the_exceeded_question(self):
        desk = self.desk({"hse": {"noise": dict(self.cfg["hse"]["noise"], limit_day_db=70, limit_night_db=50)}})
        self.send(desk, N.DAY, MON, db=60.0)                     # 06:00 is SOP night: 60 > 50
        res = desk.build("971500000001@s.whatsapp.net", N.DAY, MON)
        self.assertIn("Exceeded: Yes, over the limit at 06:00-07:00", res.reply)
        self.assertIn("limit? Yes (Yes or No)", " ".join(_question(docx.Document(str(res.path))).split()))
        nolim = self.desk()                                      # no limits configured: blank, never No
        res2 = nolim.build("971500000001@s.whatsapp.net", N.DAY, MON)
        self.assertIn("Exceeded? not filled: confirm before signing", res2.reply)
        self.assertNotIn("No (Yes", " ".join(_question(docx.Document(str(res2.path))).split()))

    def test_refusals(self):
        desk = self.desk()
        self.assertIn("Sunday night", desk.build("971500000001@s.whatsapp.net", N.NIGHT, SUN).reply)
        self.assertIn("Which date", desk.build("971500000001@s.whatsapp.net", N.DAY, None).reply)
        self.assertIn("no meter photos", desk.build("971500000001@s.whatsapp.net", N.DAY, MON).reply)
        nonum = self.desk({"hse": {"noise": dict(self.cfg["hse"]["noise"], next_number={})}})
        self.send(nonum, N.DAY, MON)
        res = nonum.build("971500000001@s.whatsapp.net", N.DAY, MON)
        self.assertIsNone(res.path)
        self.assertIn("can't number", res.reply)
        self.assertEqual(list((self.out).rglob("*.docx")), [])                   # nothing built without a number

    def test_photos_with_no_readable_time_are_never_placed(self):
        desk = self.desk()
        photos = self.photos(N.DAY, MON)
        for ph in photos:                                                         # OCR found no burned-in time
            self.readings[ph.path] = NO.Reading(None, True, 60.0)
            self.assertTrue(desk.take_photo("971500000001@s.whatsapp.net", ph.path))
        res = desk.build("971500000001@s.whatsapp.net", N.DAY, MON)
        self.assertIsNone(res.path)
        self.assertIn("no meter photos", res.reply)

    def test_not_a_meter_photo_is_left_alone(self):
        desk = self.desk()
        p = meter_photo(self.tmp / "truck.jpg", None)
        self.readings[p] = NO.Reading(at(MON, 9), False, None)
        self.assertFalse(desk.take_photo("971500000001@s.whatsapp.net", p))

    def test_only_the_senders_own_photos(self):
        desk = self.desk()
        self.send(desk, N.DAY, MON)
        self.assertIn("no meter photos", desk.build("971500000002@s.whatsapp.net", N.DAY, MON).reply)

    def test_a_damaged_numbering_book_is_never_read_as_empty(self):
        desk = self.desk()
        self.send(desk, N.DAY, MON)
        book = self.tmp / "hse" / "noise_numbers.json"
        book.write_text('{"day": {"2026-11-14": 4', encoding="utf-8")          # truncated
        res = desk.build("971500000001@s.whatsapp.net", N.DAY, MON)
        self.assertIsNone(res.path)
        self.assertIn("couldn't build", res.reply)
        self.assertEqual(book.read_text(encoding="utf-8"), '{"day": {"2026-11-14": 4')   # left as it was

    def test_a_damaged_photo_index_leaves_photos_to_the_normal_path(self):
        desk = self.desk()
        (self.tmp / "hse" / "noise_photos.json").write_text("[not json", encoding="utf-8")
        ph = self.photos(N.DAY, MON)[0]
        self.readings[ph.path] = NO.Reading(ph.stamp, True, 60.0)
        self.assertFalse(desk.take_photo("971500000001@s.whatsapp.net", ph.path))

    def test_off_without_config_or_templates(self):
        self.assertIsNone(ND.NoiseDesk.from_config({}, str, lambda: 0, lambda w: None))
        cfg = {"hse": {"noise": dict(self.cfg["hse"]["noise"], dir=str(self.tmp / "nothing"))}}
        self.assertIsNone(ND.NoiseDesk.from_config(cfg, str, lambda: 0, lambda w: None, log=lambda m: None))


class TestCommand(unittest.TestCase):
    def test_parse(self):
        today = MON
        self.assertEqual(ND.parse_command("noise day", today, 9), (N.DAY, MON))
        self.assertEqual(ND.parse_command("Noise night", today, 9), (N.NIGHT, MON - dt.timedelta(days=1)))
        self.assertEqual(ND.parse_command("noise night", today, 20), (N.NIGHT, MON))
        self.assertEqual(ND.parse_command("noise night 14/11", today, 9), (N.NIGHT, dt.date(2026, 11, 14)))
        self.assertEqual(ND.parse_command("noise day 2026-11-12", today, 9), (N.DAY, dt.date(2026, 11, 12)))
        self.assertEqual(ND.parse_command("noise day 12 Nov", today, 9), (N.DAY, dt.date(2026, 11, 12)))
        self.assertEqual(ND.parse_command("noise day yesterday", today, 9), (N.DAY, MON - dt.timedelta(days=1)))
        self.assertEqual(ND.parse_command("noise day 31/02", today, 9), (N.DAY, None))   # a date, but impossible
        for t in ("noise", "the noise was loud today", "noise level?", "day noise", "noise day blah",
                  "noise day and night is too loud", "noise night was terrible"):
            self.assertIsNone(ND.parse_command(t, today, 9), t)

    def test_a_date_without_a_year_is_never_in_the_future(self):
        self.assertEqual(ND.parse_command("noise day 28/12", dt.date(2027, 1, 4), 9), (N.DAY, dt.date(2026, 12, 28)))
        self.assertEqual(ND.parse_command("noise day 3 Jan", dt.date(2027, 1, 4), 9), (N.DAY, dt.date(2027, 1, 3)))


class TestOCR(FillCase):
    """The real local OCR on synthetic photos with a burned-in time (slow: a few photos only)."""

    def test_burned_in_time_is_read(self):
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("rapidocr not installed")
        t = dt.datetime(2026, 11, 16, 21, 7)
        r = NO.read(meter_photo(self.tmp / "m.jpg", t, 64.2))
        self.assertEqual(r.stamp, t)
        self.assertTrue(r.is_meter)
        r = NO.read(meter_photo(self.tmp / "n.jpg", None, 64.2))       # no time on the photo: none is invented
        self.assertIsNone(r.stamp)

    def test_lines_are_joined_only_date_then_time(self):
        box = [[0, 0], [9, 0], [9, 9], [0, 9]]
        ok = [(box, "Monday, 16 November 2026"), (box, "2:30 PM"), (box, "71.3"), (box, "CROWN")]
        self.assertEqual(NO.read("x.jpg", ocr=lambda p: ok).stamp, dt.datetime(2026, 11, 16, 14, 30))
        split = [(box, "Monday, 16 November 2026"), (box, "1"), (box, "2:30 PM"), (box, "71.3"), (box, "CROWN")]
        self.assertIsNone(NO.read("x.jpg", ocr=lambda p: split).stamp)       # never 12:30 out of 1 + 2:30

    def test_not_a_meter_photo(self):
        box = [[0, 0], [9, 0], [9, 9], [0, 9]]
        for lines in ([(box, "DELIVERY NOTE"), (box, "Professional services")],        # a maker-ish word, no dB
                      [(box, "45.5"), (box, "AED")],                                     # a price, no maker, no time
                      [(box, "Monday, 16 November 2026 at 2:30 PM"), (box, "TRUCK")]):   # a time, no dB
            self.assertFalse(NO.read("x.jpg", ocr=lambda p, L=lines: L).is_meter, lines)
        timed = [(box, "Monday, 16 November 2026 at 2:30 PM"), (box, "64.1")]
        self.assertTrue(NO.read("x.jpg", ocr=lambda p: timed).is_meter)                  # dB + burned-in time

    def test_injected_ocr_misread(self):
        lines = [([[0, 0], [9, 0], [9, 9], [0, 9]], "Friday,0ctober9,2026at4:20AM"),
                 ([[0, 0], [9, 0], [9, 90], [0, 90]], "71.3"), ([[0, 0], [9, 0], [9, 9], [0, 9]], "CROWN")]
        r = NO.read("x.jpg", ocr=lambda p: lines)
        self.assertEqual(r.stamp, dt.datetime(2026, 10, 9, 4, 20))
        self.assertTrue(r.is_meter)
        self.assertEqual(r.meter, 71.3)
        table = [([[0, 0], [1, 0], [1, 1], [0, 1]], "Allowable Limits for Noise Level"), (None, "55.0")]
        self.assertFalse(NO.read("t.jpg", ocr=lambda p: table).is_meter)


from tests.zevbot.helpers import OWNER, SECOND, FakeResponder, event          # noqa: E402
from tests.zevbot.test_media_support import MediaCase                         # noqa: E402


class TestPilot(MediaCase):
    """Through the bot: meter photos are taken silently, "noise day <date>" answers with ONE message (the file)."""

    def cfg(self):
        hse = self.tmp / "hse"
        (hse / "templates").mkdir(parents=True, exist_ok=True)
        for k in N.KIND:
            make_template(k, hse / "templates" / N.KIND[k]["template"])
        return self.mcfg(hse={"noise": {"enabled": True, "dir": str(hse), "next_number": {"day": 41, "night": 12}}},
                         roles={SECOND: "viewer"})

    def test_photos_then_command_one_reply_with_the_file(self):
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("rapidocr not installed")
        fake = FakeResponder("model should not be asked")
        p, _ = self.pilot(self.cfg(), fake)
        for i, h in enumerate((6, 7, 9)):
            path = Path(meter_photo(self.tmp / f"p{h}.jpg", at(MON, h, 20), 61 + i))
            self.mstub.add(f"IMGN{h}", OWNER, path.read_bytes(), "image/jpeg", "image", f"p{h}.jpg")
            p.handle(event(mid=f"IMGN{h}", media="image", content=""))
        self.clock.t += 61
        p.run_ready()
        self.assertEqual(self.dry(), [])                                  # photos: no reply, no model, no gate pass
        self.assertEqual(fake.calls, [])
        p.handle(event(mid="TXTN", content="noise day 16/11/2026"))
        self.clock.t += 61
        p.run_ready()
        sent = self.dry()
        self.assertEqual(len(sent), 1, sent)                               # one reply: the file and its caption
        payload = sent[0]["payload"]
        self.assertEqual(payload["media_path"], "Noise Monitoring Report 41 - 16 November 2026.docx")
        cap = payload["message"]
        self.assertIn("No. 41", cap)
        self.assertIn("08:00-09:00", cap)                                  # the empty 08 slot is named
        self.assertEqual(fake.calls, [])

    def _need_ocr(self):
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("rapidocr not installed")

    def test_a_meter_photo_in_a_mixed_batch_never_reaches_the_model(self):
        self._need_ocr()
        fake = FakeResponder("hi")
        p, _ = self.pilot(self.cfg(), fake)
        path = Path(meter_photo(self.tmp / "mix.jpg", at(MON, 9, 20), 62))
        self.mstub.add("IMGMIX", OWNER, path.read_bytes(), "image/jpeg", "image", "mix.jpg")
        p.handle(event(mid="IMGMIX", media="image", content=""))
        p.handle(event(mid="TXTMIX", content="hello there"))
        self.clock.t += 61
        p.run_ready()
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][1], "hello there")               # no "[The sender attached ...]" line

    def test_other_roles_and_noise_off_are_unchanged(self):
        self._need_ocr()
        cfg = self.cfg()
        cfg["roles"][OWNER] = "site"                                     # not a noise role
        fake = FakeResponder("ok")
        p, _ = self.pilot(cfg, fake)
        path = Path(meter_photo(self.tmp / "s.jpg", at(MON, 9, 20), 62))
        self.mstub.add("IMGS", OWNER, path.read_bytes(), "image/jpeg", "image", "s.jpg")
        p.handle(event(mid="IMGS", media="image", content=""))
        self.clock.t += 61
        p.run_ready()
        self.assertFalse((self.tmp / "hse" / "noise_photos.json").exists())   # never read for a site user
        off = self.cfg()
        off["hse"]["noise"]["enabled"] = False
        fake2 = FakeResponder("model answer")
        p2, _ = self.pilot(off, fake2)
        self.assertIsNone(p2.noise)
        p2.handle(event(mid="TXTOFF", content="noise day 16/11/2026"))
        self.clock.t += 61
        p2.run_ready()
        self.assertEqual([c[1] for c in fake2.calls], ["noise day 16/11/2026"])   # the model path, as before


if __name__ == "__main__":
    unittest.main()
