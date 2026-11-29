"""Gate pass QA harness (owner, 19 Nov: "why did this happen, after all these tests": the submittal QA never touched
gate passes).

Every scenario runs through the REAL Pilot (intake -> jobs -> router -> gate pass flow -> service -> builder ->
approvals hand-off) with the fakes of tests/zevbot/flow_support.py: a stub bridge in live-send mode (every outbox gate
runs, every POST is recorded), a synthetic registry and cards, dummy signatures, a recording model stub that must never
see a gate pass message. The photos are synthetic: Pillow draws a truck scene with the plate text, a registration card
(mulkiya) or a driver ID, and a fake OCR answers for each image with what the engine would read from it (plate lines,
card lines), so a scenario can say "the plate is read at 0.83 with the emirate misread" exactly. No real photo, name,
ID or plate is ever used.

Checked on EVERY scenario, whatever its own expectation:
  * style     every text message passes zevbot.housestyle.problems(strict=True) (bold heading, labelled rows, lists down,
              italic footer) -- the PDF caption belongs to the approvals engine and is not a flow message;
  * one event one message   a step (an album, a text) gets at most one text and at most one file;
  * no side effects   every pass is still awaiting the requester's YES (nothing sent to CM / RE, nothing approved), the
              model never saw a gate pass message, no request text leaked into an approver message.

  python -X utf8 -m tests.qa.gatepass_qa           prints the pass rate and every failed scenario
"""
from __future__ import annotations

import random
import re
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageFont

from zevbot import housestyle as H
from zevbot.approvals import engine as E
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER, event
from zevbot.codes import Hit
from zevbot.codes import Msg as MailMsg
from tests.fixtures.gatepass_synthetic import FakeOCR, truck_photo
from tests.zevbot.helpers import SECOND

# ---------------------------------------------------------------- photo specs
Spec = dict


def truck(number="", emirate="", code="", conf=0.9, style="split", extra=None) -> Spec:
    """A truck photo with a plate. style 'split': the number alone on one line, the emirate (and code) on others, as
    the engine reads a real plate; 'line': the whole plate on one line. emirate_conf: how well the emirate was read."""
    lines = []
    if number:
        if style == "line":
            lines.append((" ".join(x for x in (emirate, code, number) if x), conf))
        else:
            lines.append((number, conf))
            if emirate:
                lines.append((emirate, 0.7))
            if code:
                lines.append((code, 0.7))
    lines += list(extra or [])
    return {"kind": "truck", "lines": lines, "draw": number and " ".join(x for x in (emirate, code, number) if x)}


def rear_truck_noise() -> Spec:
    """A truck photo with nothing readable on it."""
    return {"kind": "truck", "lines": [("MIT", 0.6)], "draw": ""}


def mulkiya(number="", code="", emirate="", expiry="15/06/2030", vtype="PICKUP", conf=0.86) -> Spec:
    plate = (f"{code}{number}" if code else number)
    lines = [("UNITED ARAB EMIRATES", 0.93), ("Vehicle License", 0.9), ("Traffic Plate No.", 0.88)]
    if number:
        lines.append((plate, conf))
    lines += [("Place of Issue", 0.9)]
    if emirate:
        lines.append((emirate, 0.8))
    lines += [("Exp. Date", 0.86), (expiry, 0.86), ("Veh. Type", 0.8), (vtype, 0.8)]
    return {"kind": "mulkiya", "lines": lines, "draw": plate}


def idcard(name="ZuluTester Newcomer", conf=0.9) -> Spec:
    lines = [("UNITED ARAB EMIRATES", 0.9), ("Resident Identity Card", 0.9), ("ID Number", 0.9),
             ("784-1990-1234567-1", 0.9), (f"Name:{name}", conf), ("Nationality", 0.8)]
    return {"kind": "id", "lines": lines, "draw": "ID"}


def licence(name="ZuluTester Newcomer", conf=0.9) -> Spec:
    """A driving licence front: the licence title and the name line (synthetic)."""
    lines = [("UNITED ARAB EMIRATES", 0.9), ("Driving License", 0.9), ("License No.", 0.9), ("1234567", 0.9),
             (f"Name:{name}", conf), ("Licensing Authority", 0.85)]
    return {"kind": "licence", "lines": lines, "draw": "DL"}


def doc(*numbers) -> Spec:
    """A photo of a document that carries a few bare numbers (an invoice total, a year): never a plate."""
    return {"kind": "doc", "lines": [(n, 0.85) for n in numbers], "draw": "DOC"}


def noise_doc() -> Spec:
    """A photo of some other document: a few numbers, no plate."""
    return {"kind": "doc", "lines": [("Delivery", 0.9), ("2025", 0.8), ("1500", 0.86), ("3300", 0.84)], "draw": "DOC"}


class QAOCR(FakeOCR):
    """FakeOCR whose line boxes stay positive for long cards (the shared one shrinks 10 px per line)."""

    def __call__(self, arr):
        self.calls += 1
        out = []
        for i, line in enumerate(self.by_shape.get(arr.shape[:2], [])):
            text, conf = line[0], line[1]
            h = line[2] if len(line) > 2 else max(24, 80 - i * 6)     # an optional third value: the line's height
            top = 10 + i * 100
            out.append([[[10, top], [300, top], [300, top + h], [10, top + h]], text, conf])
        return out, 0.01


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                                    # old Pillow: the bitmap font
        return ImageFont.load_default()


def draw_photo(path: Path, spec: Spec, size: tuple[int, int], seed: int):
    """The synthetic image. A truck is the shared noise scene with the plate text on a white plate; a card is a pale
    card with a few printed lines."""
    kind = spec["kind"]
    if kind == "truck":
        truck_photo(path, size, sharp=True, seed=seed)
        if spec.get("draw"):
            with Image.open(path) as im:
                d = ImageDraw.Draw(im)
                w, h = size
                d.rectangle([w // 4, h // 2, 3 * w // 4, h // 2 + h // 8], fill=(250, 250, 250), outline=(0, 0, 0), width=4)
                d.text((w // 4 + 12, h // 2 + 10), spec["draw"], fill=(0, 0, 0), font=_font(max(18, h // 14)))
                im.save(path, "JPEG", quality=90)
        return
    rnd = random.Random(seed)
    im = Image.new("RGB", size, (236, 241, 250) if kind != "doc" else (250, 250, 240))
    d = ImageDraw.Draw(im)
    d.rectangle([8, 8, size[0] - 8, size[1] - 8], outline=(30, 60, 120), width=5)
    d.text((30, 30), {"mulkiya": "VEHICLE LICENCE (SYNTHETIC)", "id": "IDENTITY CARD (SYNTHETIC)",
                      "doc": "NOTE (SYNTHETIC)"}.get(kind, "SYNTHETIC"), fill=(30, 60, 120), font=_font(24))
    for i, (text, _) in enumerate(spec["lines"][:10]):
        d.text((30, 90 + i * 40 + rnd.randrange(3)), text, fill=(0, 0, 0), font=_font(22))
    im.save(path, "JPEG", quality=88)


# ---------------------------------------------------------------- the case
class FakeMail:
    """The Gmail source of the codes desk: the case's `mail` list, no network."""

    def __init__(self, case):
        self.case = case

    def search(self, service, since):
        now = self.case.clock.t
        return [Hit(m["id"], m["subject"], m["sender"], now - m["age_s"]) for m in self.case.mail]

    def fetch(self, mid):
        m = next(x for x in self.case.mail if x["id"] == mid)
        return MailMsg(mid, m["subject"], m["sender"], self.case.clock.t - m["age_s"], m["body"])


class Msg:
    """What one step made the bot say: its texts and the files it sent (name, caption)."""

    def __init__(self, texts, files):
        self.texts, self.files = texts, files

    def __repr__(self):
        return f"Msg(texts={len(self.texts)}, files={len(self.files)})"


PREPARING_HEADS = ("Preparing your gate pass", "جاري تجهيز تصريح البوابة", "Working on it", "جاري العمل عليه")


def head(text: str) -> str:
    m = re.match(r"^\S{1,4} \*([^*\n]+)\*", text or "")
    return m.group(1) if m else ""


class QACase(FlowCase):
    """FlowCase plus: photos from specs, a step recorder, the universal checks."""

    def runTest(self):                                   # unused: scenarios are driven by run_scenario()
        pass

    def setUp(self):
        self.mail: list[dict] = []                          # the fake mailbox: {id, subject, sender, age_s, body}
        self.codes_source = FakeMail(self)
        self.allow_model = False                            # a scenario where the model legitimately answers
        super().setUp()
        self.steps: list[Msg] = []
        self.allow_withdrawn = False                      # an EDIT withdraws the draft it replaces
        self.QOCR = QAOCR()
        self.gp.ocr = self.QOCR
        self.svc._ocr_engine = self.QOCR                  # the service of this case reads through the QA engine

    # ---- input
    def send_photo(self, spec: Spec, caption="", who=OWNER) -> None:
        self.ensure_mode(who)
        self._photo += 1
        mid = f"P{self._photo}"
        path = self.tmp / "src" / f"qa{self._photo}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        size = (1200 - 37 * self._photo, 900 - 29 * self._photo)
        draw_photo(path, spec, size, seed=self._photo)
        if spec["lines"]:
            self.QOCR.register(path, spec["lines"])
        self.mstub.add(mid, who, path.read_bytes(), "image/jpeg", "image", f"image_{self._photo}.jpg")
        self.p.intake(event(chat=who, mid=mid, media="image", content=caption, ts=self.clock.t - 1))
        self.clock.t += 1

    def album(self, specs: list[Spec], caption="", dup=False) -> Msg:
        """Send the photos as one album. A vehicle the register does not hold needs a second agreeing source (a rear photo,
        the mulkiya), so by default the one truck photo that carries a plate gets a second photo of the same plate;
        dup=False sends exactly what is given (the single-photo scenarios)."""
        m = self.mark()
        plated = [x for x in specs if x["kind"] == "truck" and x.get("draw")]
        if dup and len(plated) == 1:
            specs = list(specs) + [dict(plated[0])]
        for i, s in enumerate(specs):
            self.send_photo(s, caption if i == 0 else "")
        self.settle()
        return self._step(m)

    def type(self, text: str) -> Msg:
        m = self.mark()
        self.say(text)
        self.settle()
        return self._step(m)

    def _step(self, m: int) -> Msg:
        tr = self.transcript(OWNER, m)
        msg = Msg([t for f, t in tr if not f], [(f, t) for f, t in tr if f])
        self.steps.append(msg)
        return msg

    # ---- universal checks: [] when fine
    def universal(self) -> list[str]:
        if getattr(self, "skip_universal", False):
            return []                                       # a scenario that goes on into the approvals engine itself
        bad = []
        for i, st in enumerate(self.steps, 1):
            for t in st.texts:
                if self.allow_model and (t == self.model.reply or t.startswith("On it.")):
                    continue                                 # the model's own answer to a message that is not a gate pass
                for pr in H.problems(t, strict=True):
                    bad.append(f"step {i} style: {pr}")
            # one event, one message: the "Preparing" acknowledgement may go first; after it ONE result (an ask, or the
            # draft PDF with its caption), never two asks, never an ask and a draft
            said = [t for t in st.texts if head(t) not in PREPARING_HEADS]
            if self.allow_model:
                said = [t for t in said if t != self.model.reply and not t.startswith("On it.")]
            mine = [t for t in st.texts if not (self.allow_model and (t == self.model.reply or t.startswith("On it.")))]
            if len(said) > 1 or len(st.files) > 1 or (said and st.files) or len(mine) - len(said) > 1:
                bad.append(f"step {i}: {len(st.texts)} texts and {len(st.files)} files for one event")
        for n, rec in (self.p.approvals.engine.store.read().get("passes") or {}).items():
            ok_states = (E.AWAIT_PROCEED, E.CANCELLED) if self.allow_withdrawn else (E.AWAIT_PROCEED,)
            if rec.get("state") not in ok_states:
                bad.append(f"pass {n} is {rec.get('state')}: an approval side effect")
        if self.model.calls and not self.allow_model:
            bad.append("the model saw a gate pass message")
        others = [b for b in self.sends() if b["recipient"] != OWNER]
        if others:
            bad.append("a message went to someone else")
        return bad


# ---------------------------------------------------------------- scenarios
@dataclass
class Scenario:
    id: str
    group: str
    desc: str
    run: Callable[[QACase], str | None]                  # returns None when the scenario's own expectation holds
    tags: list = field(default_factory=list)


SCENARIOS: list[Scenario] = []


def scenario(id, group, desc):
    def deco(fn):
        SCENARIOS.append(Scenario(id, group, desc, fn))
        return fn
    return deco


def expect_head(msg: Msg, want: str, what: str = "") -> str | None:
    got = head(msg.texts[-1]) if msg.texts else ("<file>" if msg.files else "<nothing>")
    return None if got == want else f"{what or 'last message'}: heading {got!r}, wanted {want!r}"


def caption_of(msg: Msg) -> str:
    return msg.files[-1][1] if msg.files else ""


def has_row(text: str, label: str, value_part: str = "") -> bool:
    return bool(re.search(rf"\*{re.escape(label)}:\*\s*.*{re.escape(value_part)}", text or ""))


# ---- A. a plate read clearly is valid when the vehicle is not in the register (the live failure)
NEW_PLATES = [          # emirate, code, number, how the plate is printed in the caption (dashes), shown in the card
    ("DUBAI", "A", "45678"), ("DUBAI", "", "4533"), ("SHARJAH", "3", "55158"), ("AJMAN", "B", "91234"),
    ("ABU DHABI", "50", "12345"), ("RAK", "K", "30011"), ("FUJAIRAH", "", "5432"), ("UAQ", "A", "1234"),
]
for _em, _code, _no in NEW_PLATES:
    def _mk(em=_em, code=_code, no=_no):
        shown = " ".join(x for x in (em, code, no) if x)

        def run(c: QACase):
            m = c.album([truck(no, em, code, 0.9, style="line")], caption="gate pass, generator", dup=True)
            if not m.texts or m.files:
                return f"a new vehicle did not ask for the driver: {m!r}"
            r = expect_head(m, "Driver needed")
            if r:
                return r
            if not has_row(m.texts[-1], "Plate", shown) or "not in the register" in m.texts[-1]:
                return "the driver card does not show the plate, or shows an internal 'new vehicle' note"
            m = c.type("Alpha Tester")
            if not m.files:
                return "no draft after the driver"
            cap = caption_of(m)
            if no not in cap or "not in the register" in cap:
                return "the draft card lacks the plate, or shows an internal 'new vehicle' note"
        return run
    scenario(f"new-{_em.lower().replace(' ', '')}-{_code or 'x'}-{_no}", "new vehicle",
             f"unregistered plate {_em} {_code} {_no} read clearly", )(_mk())

for _em, _code, _no in NEW_PLATES[:4]:
    def _mk2(em=_em, code=_code, no=_no):
        def run(c: QACase):                               # number and emirate on separate lines, as the engine reads it
            m = c.album([truck(no, em, code, 0.83), truck(no, em, code, 0.83)], caption="gate pass generator", dup=True)
            r = expect_head(m, "Driver needed")
            if r:
                return r
            if no not in m.texts[-1]:
                return "plate missing from the driver card"
        return run
    scenario(f"new-split-{_em.lower().replace(' ', '')}-{_no}", "new vehicle",
             f"split plate lines {_em} {_no}")(_mk2())


@scenario("live-job-213", "live regression",
          "the live album: 9 photos (truck rear and front, mulkiya, driver IDs, other documents), then 'generator'")
def _live(c: QACase):
    album = [idcard(), mulkiya("91234", "B", "AJMAN"), truck("91234", "AIMAN", "", 0.83), noise_doc(), idcard("ZuluTester Newcomer"),
             truck("91234", "AIMAN", "", 0.83), rear_truck_noise(), noise_doc(), idcard()]
    m = c.album(album, dup=True)
    r = expect_head(m, "Material needed")
    if r:
        return r
    m = c.type("generator")
    if not m.files:
        return f"the live album ended without a draft: {head(m.texts[-1]) if m.texts else m!r}"
    cap = caption_of(m)
    if "91234" not in cap or "AJMAN" not in cap or "not in the register" in cap:
        return "the draft card lacks AJMAN B 91234, or shows an internal 'new vehicle' note"
    if "Not found" in cap or "Plate not found" in cap:
        return "plate not found text on the card"


@scenario("live-job-213-no-id-name", "live regression", "the live album, driver ID not readable: ask the driver, plate shown")
def _live2(c: QACase):
    album = [mulkiya("91234", "B", "AJMAN"), truck("91234", "AIMAN", "", 0.83), truck("91234", "AIMAN", "", 0.83),
             {"kind": "id", "lines": [("UNITED ARAB EMIRATES", 0.9), ("Resident Identity Card", 0.9)], "draw": "ID"}]
    c.album(album, dup=True)
    m = c.type("generator")
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "AJMAN B 91234"):
        return "the card does not show AJMAN B 91234"
    m = c.type("Zulu Newcomer")
    if not m.files or "91234" not in caption_of(m):
        return "no draft after the driver name"


@scenario("mulkiya-only", "mulkiya", "no plate on any truck photo, the mulkiya carries it")
def _mk_only(c: QACase):
    m = c.album([rear_truck_noise(), mulkiya("67890", "C", "SHARJAH")], caption="gate pass, cable drums 4", dup=True)
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "SHARJAH C 67890"):
        return "the plate from the mulkiya is not shown"


@scenario("mulkiya-expired", "mulkiya", "the mulkiya is expired: never the only source of a plate")
def _mk_exp(c: QACase):
    m = c.album([rear_truck_noise(), mulkiya("67890", "C", "SHARJAH", expiry="15/06/2020")], caption="gate pass, cable drums 4", dup=True)
    return expect_head(m, "Plate not readable") or None


@scenario("mulkiya-agrees", "mulkiya", "truck photo and mulkiya agree on a new plate")
def _mk_agree(c: QACase):
    m = c.album([truck("40404", "", "", 0.62), mulkiya("40404", "D", "DUBAI")], caption="gate pass, cable drums 4", dup=True)
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "DUBAI D 40404"):
        return "the combined plate (emirate and code from the mulkiya) is not shown"


@scenario("conflict-card-truck", "conflict", "the truck shows one plate, the mulkiya another: one clear question")
def _conf(c: QACase):
    m = c.album([truck("11111", "DUBAI", "A", 0.9, style="line"), mulkiya("22222", "A", "DUBAI")],
                caption="gate pass, cable drums 4", dup=True)
    r = expect_head(m, "Plates do not match")
    if r:
        return r
    t = m.texts[-1]
    if "11111" not in t or "22222" not in t:
        return "both plates must be named in the question"
    m = c.type("the mulkiya")
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "22222"):
        return "the card plate was not taken"


@scenario("conflict-answer-typed", "conflict", "conflicting plates, the sender types the right one")
def _conf2(c: QACase):
    c.album([truck("11111", "DUBAI", "A", 0.9, style="line"), mulkiya("22222", "A", "DUBAI")], caption="gate pass, cable 4", dup=True)
    m = c.type("DUBAI A 11111")
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "DUBAI A 11111"):
        return "the typed plate is not shown"


@scenario("conflict-two-photos", "conflict", "two truck photos with different plates, one each")
def _conf3(c: QACase):
    m = c.album([truck("11111", "DUBAI", "A", 0.9, style="line"), truck("33333", "DUBAI", "B", 0.9, style="line")],
                caption="gate pass, cable 4", dup=True)
    return expect_head(m, "Plates do not match")


# ---- B. registered vehicles are unchanged
for _plate_txt, _driver in (("90001", "ALPHA TESTER"), ("90007", "HOTEL ONE"), ("90005", "GOLF PARTIAL")):
    def _mk3(txt=_plate_txt, drv=_driver):
        def run(c: QACase):
            m = c.album([truck(txt, "", "", 0.93)], caption="gate pass, wood 5 logs", dup=True)
            if not m.files:
                return f"a registered plate gave no draft: {head(m.texts[-1]) if m.texts else m!r}"
            if drv not in caption_of(m):
                return "wrong driver on the card"
            if "New vehicle" in caption_of(m):
                return "a registered vehicle was called new"
        return run
    scenario(f"registered-{_plate_txt}", "registered", f"registered plate {_plate_txt}")(_mk3())


@scenario("registered-weak-read", "registered", "a faint read (0.6) that the register confirms is still taken")
def _reg_weak(c: QACase):
    m = c.album([truck("90001", "", "", 0.6)], caption="gate pass, wood 5 logs", dup=True)
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the register did not confirm the faint read"


@scenario("registered-with-mulkiya", "registered", "registered plate on the truck photo and the mulkiya")
def _reg_mulk(c: QACase):
    m = c.album([truck("90001", "DUBAI", "Z", 0.9, style="line"), mulkiya("90001", "Z", "DUBAI")],
                caption="gate pass, wood 5 logs", dup=True)
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "no draft for a registered vehicle with its mulkiya"


# ---- C. a read that is genuinely unclear: suggestions only then, as a list going down
@scenario("unclear-one-digit", "suggestions", "a faint read one digit away from two registered plates")
def _unclear(c: QACase):
    m = c.album([truck("90011", "DUBAI", "", 0.58, style="line")], caption="gate pass, wood 5 logs", dup=True)
    if m.files:
        return "an unclear read built a pass"
    if expect_head(m, "Which plate?"):
        return expect_head(m, "Which plate?")
    t = m.texts[-1]
    if not re.search(r"^1\. \*.+\*$", t, re.M) or not re.search(r"^2\. \*.+\*$", t, re.M):
        return "suggestions are not a numbered list, one per line"
    if "Did you mean" in t or "  2)" in t or "1)" in t:
        return "the old inline list"
    m = c.type("1")
    if not m.files and not m.texts:
        return "the pick got no answer"


@scenario("unclear-then-number-out-of-range", "suggestions", "a number outside the list")
def _unclear2(c: QACase):
    c.album([truck("90011", "DUBAI", "", 0.58, style="line")], caption="gate pass, wood 5 logs", dup=True)
    m = c.type("7")
    return expect_head(m, "Pick from the list")


@scenario("blurred-plate", "unreadable", "blurred plate: nothing readable, plain ask, no suggestions")
def _blur(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.3, style="line")], caption="gate pass, wood 5 logs", dup=False)
    r = expect_head(m, "Plate not readable")
    if r:
        return r
    t = m.texts[-1]
    if re.search(r"^\d\. ", t, re.M):
        return "suggestions for a plate that was never read"
    if not has_row(t, "Checked", "1 photo"):
        return "the card does not say what was checked"


@scenario("blurred-then-typed", "unreadable", "blurred plate, the sender types a new plate, then the driver")
def _blur2(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.3, style="line")], caption="gate pass, wood 5 logs", dup=True)
    m = c.type("DUBAI A 45678")
    r = expect_head(m, "Driver needed")
    if r:
        return r
    m = c.type("Alpha Tester")
    if not m.files:
        return "no draft"


@scenario("typed-registered-plate", "unreadable", "blurred plate, the sender types a registered plate: the draft")
def _blur3(c: QACase):
    c.album([truck("", "", "", 0.3)], caption="gate pass, wood 5 logs", dup=True)
    m = c.type("DUBAI Z 90001")
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the typed registered plate did not build the pass"


# ---- D. follow-ups
@scenario("followup-read-the-plate", "follow-up", "'read the plate number' after a faint read: the bot reads again and accepts it")
def _fu1(c: QACase):
    m = c.album([truck("91234", "AJMAN", "B", 0.6, style="line")], caption="gate pass, generator", dup=True)
    first = m.texts[-1] if m.texts else ""
    m2 = c.type("read the plate number")
    if m2.texts and m2.texts[-1] == first:
        return "the follow-up repeated the same message"
    r = expect_head(m2, "Driver needed")
    if r:
        return r
    if not has_row(m2.texts[-1], "Plate", "91234"):
        return "the re-read plate is not shown"


for _k, _txt in enumerate(("check the photos", "the plate is in the photo", "read plate from the mulkiya photo", "اقرأ رقم اللوحة",
                           "اللوحة في الصورة")):
    def _mk4(txt=_txt):
        def run(c: QACase):
            c.album([truck("91234", "AJMAN", "B", 0.6, style="line")], caption="gate pass, generator", dup=True)
            m = c.type(txt)
            r = expect_head(m, "Driver needed") if not re.search(r"[؀-ۿ]", txt) else expect_head(m, "السائق مطلوب")
            if r:
                return r
        return run
    scenario(f"followup-{_k}", "follow-up", f"re-read request: {_txt}")(_mk4())


@scenario("followup-unreadable-stays-honest", "follow-up", "re-read of a truly unreadable photo says what was checked")
def _fu2(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.2, style="line"), mulkiya("", "", "")], caption="gate pass, generator", dup=False)
    m = c.type("read the plate number")
    r = expect_head(m, "Plate not readable")
    if r:
        return r
    if not has_row(m.texts[-1], "Checked", "2 photos"):
        return "the card does not say the photos were checked"


@scenario("followup-plate-correction-at-driver", "follow-up", "the plate was read wrong: the sender corrects it while the driver is asked")
def _fu3(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    m = c.type("plate DUBAI A 45679")
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "45679"):
        return "the corrected plate is not shown"
    m = c.type("Alpha Tester")
    if not m.files or "45679" not in caption_of(m):
        return "the draft does not carry the corrected plate"


@scenario("followup-corrected-registered", "follow-up", "the plate was read wrong, the sender types a registered plate")
def _fu4(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    m = c.type("plate DUBAI Z 90001")
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the corrected registered plate did not build the pass"


# ---- E. album and material text
@scenario("album-then-material", "album", "photos first, the material typed after: one ask, then the pass")
def _alb(c: QACase):
    m = c.album([truck("90001", "", "", 0.93), truck("90001", "", "", 0.93)], dup=True)
    r = expect_head(m, "Material needed")
    if r:
        return r
    m = c.type("Wood, 5 logs")
    if not m.files:
        return "no draft after the material"


@scenario("album-with-caption", "album", "an album with the material as caption")
def _alb2(c: QACase):
    m = c.album([truck("90001", "", "", 0.93), truck("90001", "", "", 0.93), mulkiya("90001", "Z", "DUBAI")],
                caption="gate pass, wood 5 logs", dup=True)
    if not m.files:
        return "no draft"
    if len(m.texts) != 1 or head(m.texts[0]) != "Preparing your gate pass":
        return "the album did not get exactly one 'Preparing' line and the draft"


@scenario("text-first", "album", "the request text first, the photos after")
def _alb3(c: QACase):
    m = c.type("gate pass, wood 5 logs")
    r = expect_head(m, "Truck photos needed")
    if r:
        return r
    m = c.album([truck("90001", "", "", 0.93)], dup=True)
    if not m.files:
        return "no draft"


@scenario("photos-while-driver-asked", "album", "more photos while the driver question is open stay silent")
def _alb4(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], dup=True)
    if m.texts or m.files:
        return "extra photos made the bot talk"


@scenario("later-clear-photo", "album", "a blurred plate first, a clear plate photo sent afterwards: the next question, not silence")
def _alb5(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.3, style="line")], caption="gate pass, generator", dup=True)
    r = expect_head(m, "Plate not readable")
    if r:
        return r
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], dup=True)
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if len(m.texts) != 1:
        return "the new photo must get exactly one reply"


@scenario("later-mulkiya-photo", "album", "a blurred plate first, the mulkiya sent afterwards confirms nothing alone but a clear one names the plate")
def _alb6(c: QACase):
    c.album([truck("", "", "", 0.3)], caption="gate pass, generator", dup=True)
    m = c.album([mulkiya("67890", "C", "SHARJAH")], dup=True)
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "SHARJAH C 67890"):
        return "the mulkiya plate is not shown"


# ---- H. the Fable review of 495612c: a wrong plate or a wrong driver never reaches a draft without a question
def _driver_card_plate(c: QACase, m: Msg, plate_shown: str, wrong: str = "") -> str | None:
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", plate_shown):
        return f"the card does not show {plate_shown}"
    if wrong and wrong in m.texts[-1]:
        return f"the card shows the wrong plate ({wrong})"
    return None


@scenario("h1-two-documents-vs-one-plate", "review: numbers", "two document photos reading 2025 never outvote the one plate photo")
def _h1a(c: QACase):
    m = c.album([doc("2025"), doc("2025"), truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    return _driver_card_plate(c, m, "DUBAI A 45678", "2025")


@scenario("h1-camera-stamp", "review: numbers", "a camera stamp 19/11/2026 10:32 is not a plate")
def _h1b(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line", extra=[("19/11/2026 10:32", 0.9)])], caption="gate pass, generator", dup=True)
    return _driver_card_plate(c, m, "DUBAI A 45678", "2026")


@scenario("h1-phone-number", "review: numbers", "TEL 055 123 4567 on the truck is not a plate")
def _h1c(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line", extra=[("TEL 055 123 4567", 0.9)])], caption="gate pass, generator", dup=True)
    return _driver_card_plate(c, m, "DUBAI A 45678", "4567 ")


@scenario("h1-fleet-number", "review: numbers", "a large fleet number T 105 never hides the plate or lends its emirate")
def _h1d(c: QACase):
    sp = {"kind": "truck", "lines": [("T 105", 0.9, 120), ("DUBAI A 45678", 0.9, 60)], "draw": "T 105 DUBAI A 45678"}
    m = c.album([sp], caption="gate pass, generator", dup=True)
    return _driver_card_plate(c, m, "DUBAI A 45678", "T 105")


@scenario("h1-bare-number-needs-the-mulkiya", "review: numbers", "a bare number with no emirate or code is not clear on its own")
def _h1e(c: QACase):
    m = c.album([truck("45678", "", "", 0.95)], caption="gate pass, generator", dup=True)
    if m.files:
        return "a bare number built a pass"
    return expect_head(m, "Plate not readable")


@scenario("h1-photos-never-vote", "review: numbers", "two photos with plate A and one with plate B: a question, not a vote")
def _h1f(c: QACase):
    m = c.album([truck("11111", "DUBAI", "A", 0.9, style="line"), truck("11111", "DUBAI", "A", 0.9, style="line"),
                 truck("22222", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    r = expect_head(m, "Plates do not match")
    if r:
        return r
    if "11111" not in m.texts[-1] or "22222" not in m.texts[-1]:
        return "both plates must be named"


def _answer_conflict(c: QACase, answer: str, want: str, other: str) -> str | None:
    """Answer the conflict question with a word and check which plate the driver card then shows."""
    m = c.type(answer)
    r = expect_head(m, "Driver needed")
    if r:
        return f"after {answer!r}: {r}"
    if not has_row(m.texts[-1], "Plate", want):
        return f"after {answer!r} the card must show {want}, it shows another plate"
    return None


@scenario("n1-truck-answer-emirate", "review 2: answers", "emirate conflict, the sender answers 'truck': the truck's plate is taken")
def _n1a(c: QACase):
    c.album([truck("45678", "DUBAI", "", 0.9, style="line"), mulkiya("45678", "B", "AJMAN")], caption="gate pass, generator", dup=True)
    return _answer_conflict(c, "the truck", "DUBAI 45678", "AJMAN")


@scenario("n1-truck-answer-code", "review 2: answers", "code conflict, the sender answers 'truck': the truck's plate is taken")
def _n1b(c: QACase):
    c.album([truck("45678", "DUBAI", "B", 0.9, style="line"), mulkiya("45678", "C", "DUBAI")], caption="gate pass, generator", dup=True)
    return _answer_conflict(c, "truck", "DUBAI B 45678", "DUBAI C")


@scenario("n1-card-answer-photo-conflict", "review 2: answers", "photo vs mulkiya on the number, answer 'card'")
def _n1c(c: QACase):
    c.album([truck("11111", "DUBAI", "A", 0.9, style="line"), mulkiya("22222", "A", "DUBAI")], caption="gate pass, generator", dup=True)
    return _answer_conflict(c, "card", "DUBAI A 22222", "11111")


@scenario("h2-emirate-truck-vs-card", "review: emirate and code", "DUBAI on the truck, AJMAN B on the mulkiya: a question, never DUBAI B")
def _h2a(c: QACase):
    m = c.album([truck("45678", "DUBAI", "", 0.9, style="line"), mulkiya("45678", "B", "AJMAN")], caption="gate pass, generator", dup=True)
    if m.files:
        return "a draft was built from contradicting sources"
    r = expect_head(m, "Plates do not match")
    if r:
        return r
    t = m.texts[-1]
    if not (has_row(t, "Registration card", "AJMAN B 45678") and has_row(t, "Truck photos", "DUBAI 45678")):
        return "the question must name the card's plate and the truck's plate on their own rows"
    return _answer_conflict(c, "the mulkiya", "AJMAN B 45678", "DUBAI")


@scenario("h2-code-truck-vs-card", "review: emirate and code", "code B on the truck, code C on the mulkiya: a question")
def _h2b(c: QACase):
    m = c.album([truck("45678", "DUBAI", "B", 0.9, style="line"), mulkiya("45678", "C", "DUBAI")], caption="gate pass, generator", dup=True)
    if m.files:
        return "a draft was built from contradicting codes"
    r = expect_head(m, "Plates do not match")
    if r:
        return r
    return _answer_conflict(c, "the mulkiya", "DUBAI C 45678", "DUBAI B")


@scenario("h2-emirate-two-photos", "review: emirate and code", "DUBAI on one truck photo, AJMAN on another, same number: a question")
def _h2c(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), truck("45678", "AJMAN", "A", 0.9, style="line")],
                caption="gate pass, generator", dup=True)
    if m.files:
        return "a draft was built from contradicting emirates"
    return expect_head(m, "Plates do not match")


@scenario("h2-register-same-number-other-emirate", "review: emirate and code",
          "the register has DUBAI Z 90001, the photo reads SHARJAH 90001: a question, not 'new vehicle'")
def _h2d(c: QACase):
    m = c.album([truck("90001", "SHARJAH", "", 0.93, style="line")], caption="gate pass, wood 5 logs", dup=True)
    if m.files:
        return "a draft was built over a register plate with another emirate"
    r = expect_head(m, "Plates do not match")
    if r:
        return r
    if "DUBAI Z 90001" not in m.texts[-1] or "SHARJAH 90001" not in m.texts[-1]:
        return "the question must name the register plate and the plate read"


def _driver_asked(c: QACase) -> Msg:
    return c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)


for _id, _txt in (("wrong-plate", "wrong plate"), ("not-the-plate", "that is not the plate")):
    def _mk5(txt=_txt):
        def run(c: QACase):
            _driver_asked(c)
            m = c.type(txt)
            if m.files:
                return f"{txt!r} built a pass"
            r = expect_head(m, "Plate not readable")
            if r:
                return r
            if "45678" in m.texts[-1].split("\n\n")[0] and has_row(m.texts[-1], "Plate", "45678"):
                return "the plate that was rejected is offered again"
        return run
    scenario(f"h3-{_id}", "review: driver text", f"{_txt!r} at the driver question goes back to the plate")(_mk5())

for _id, _txt in (("same-driver", "same driver as before"), ("ask-foreman", "ask the foreman"), ("unknown", "driver unknown")):
    def _mk6(txt=_txt):
        def run(c: QACase):
            _driver_asked(c)
            m = c.type(txt)
            if m.files:
                return f"{txt!r} became the driver of a pass"
            return expect_head(m, "Driver needed")
        return run
    scenario(f"h3-{_id}", "review: driver text", f"{_txt!r} at the driver question is asked again")(_mk6())


@scenario("h3-new-driver-flagged", "review: driver text", "a new driver, typed, is no problem and is not flagged on the draft card")
def _h3f(c: QACase):
    _driver_asked(c)
    c.type("Yankee Newdriver")
    m = c.type("flatbed")
    if "not in the register" in caption_of(m) or "Missing card faces" in caption_of(m):
        return "an internal new-driver note is shown to the requester"


@scenario("m1-later-mulkiya-conflict", "review: kept as read", "a plate read from the photos stays checked: a mulkiya sent later that disagrees is asked")
def _m1(c: QACase):
    _driver_asked(c)
    c.album([mulkiya("11111", "B", "AJMAN")], dup=True)
    m = c.type("Alpha Tester")
    if m.files:
        return "a plate read by OCR was stored as typed and the later mulkiya was ignored"
    return expect_head(m, "Plates do not match")


@scenario("m2-low-confidence-flag", "review: re-read", "a faint plate accepted on request is flagged on the draft card")
def _m2(c: QACase):
    c.album([truck("91234", "AJMAN", "B", 0.6, style="line")], caption="gate pass, generator", dup=True)
    c.type("read the plate number")
    m = c.type("Alpha Tester")
    if "Please check: plate read with low confidence" not in caption_of(m):
        return "no low confidence flag on the card"


@scenario("m3-emirate-needed", "review: new vehicle", "a code and number with no emirate: the emirate is asked, then the driver")
def _m3(c: QACase):
    m = c.album([truck("45678", "", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    if m.files:
        return "a new vehicle without an emirate built a pass"
    r = expect_head(m, "Emirate needed")
    if r:
        return r
    m = c.type("Abu Dhabi")                               # an emirate alone joins the plate that was read
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if not has_row(m.texts[-1], "Plate", "ABU DHABI A 45678"):
        return "the emirate was not combined with the plate that was read"
    m = c.type("Ajman")                                   # an emirate name is never a driver
    r = expect_head(m, "Driver needed")
    if r:
        return r
    if m.files:
        return "an emirate name became the driver"


@scenario("n4-emirate-never-the-driver", "review 2: answers", "an emirate name at 'Driver needed' is asked again")
def _n4(c: QACase):
    _driver_asked(c)
    m = c.type("Ajman")
    if m.files:
        return "an emirate name became the driver"
    return expect_head(m, "Driver needed")


@scenario("m4-material-keeps-the-word-plate", "review: re-read", "a material 'steel plate on the truck' is not a request to re-read")
def _m4(c: QACase):
    m = c.album([truck("90001", "", "", 0.93)], dup=True)
    r = expect_head(m, "Material needed")
    if r:
        return r
    m = c.type("steel plate on the truck")
    if not m.files or "Steel plate" not in caption_of(m).replace("steel plate", "Steel plate"):
        return "the material was swallowed"


@scenario("n2-reread-phrase-is-not-a-material", "review 2: answers", "'check the photos' / 'read the plate number' while the material is asked")
def _n2(c: QACase):
    m = c.album([truck("90001", "", "", 0.93)], dup=True)
    r = expect_head(m, "Material needed")
    if r:
        return r
    for phrase in ("check the photos", "read the plate number"):
        m = c.type(phrase)
        if m.files:
            return f"{phrase!r} was taken as the material and a draft built"
    m = c.type("Wood, 5 logs")
    if not m.files or "Wood" not in caption_of(m):
        return "the real material did not build the pass"


@scenario("n3-box-number-with-emirate", "review 2: door lettering", "P.O.BOX 1234 DUBAI on a door is no plate")
def _n3a(c: QACase):
    m = c.album([{"kind": "truck", "lines": [("P.O.BOX 1234 DUBAI", 0.9)], "draw": ""}], caption="gate pass, generator", dup=False)
    if m.files:
        return "a box number built a pass"
    r = expect_head(m, "Plate not readable")
    if r:
        return r
    if "1234" in m.texts[-1]:
        return "the box number is offered as a plate"


@scenario("n3-box-over-emirate", "review 2: door lettering", "P.O. BOX 1234 above 'SHARJAH - UAE' is no plate")
def _n3b(c: QACase):
    m = c.album([{"kind": "truck", "lines": [("P.O. BOX 1234", 0.9), ("SHARJAH - UAE", 0.9)], "draw": ""}],
                caption="gate pass, generator", dup=False)
    if m.files:
        return "door lettering built a pass"
    r = expect_head(m, "Plate not readable")
    if r:
        return r
    if "1234" in m.texts[-1]:
        return "the box number is offered as a plate"


@scenario("n3-fleet-number-over-emirate", "review 2: door lettering", "T 1050 above 'DUBAI' on one photo: confirmed, not accepted")
def _n3c(c: QACase):
    m = c.album([{"kind": "truck", "lines": [("T 1050", 0.9), ("DUBAI", 0.9)], "draw": "T 1050 DUBAI"}],
                caption="gate pass, generator", dup=False)
    if m.files:
        return "door lettering built a pass"
    return expect_head(m, "Confirm the plate")


@scenario("n3-one-photo-needs-a-second-source", "review 2: door lettering",
          "a new vehicle read from ONE non-close-up photo is confirmed; a second photo or the typed plate settles it")
def _n3d(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=False)
    r = expect_head(m, "Confirm the plate")
    if r:
        return r
    if not has_row(m.texts[-1], "Read", "DUBAI A 45678") or re.search(r"^\d\. ", m.texts[-1], re.M):
        return "the card must show what was read and no look-alike list"
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], dup=False)
    return expect_head(m, "Driver needed")


@scenario("n3-typed-confirmation", "review 2: door lettering", "the sender confirms the single-photo plate by typing it")
def _n3e(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=False)
    m = c.type("DUBAI A 45678")
    return expect_head(m, "Driver needed")


@scenario("n5-faint-vs-card-emirate", "review 2: flags", "a faint truck read with another emirate than the mulkiya is asked, not dropped")
def _n5a(c: QACase):
    m = c.album([truck("45678", "AJMAN", "B", 0.6, style="line"), mulkiya("45678", "B", "DUBAI")],
                caption="gate pass, generator", dup=False)
    if m.files:
        return "a draft was built over a faint read that disagrees with the mulkiya"
    return expect_head(m, "Plates do not match")


@scenario("n5-faint-register-flag", "review 2: flags", "a faint read that the register settles is flagged on the card")
def _n5b(c: QACase):
    m = c.album([truck("90001", "", "", 0.6)], caption="gate pass, wood 5 logs", dup=False)
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the register did not settle the faint read"
    if "Please check: plate read with low confidence" not in caption_of(m):
        return "no low confidence flag"


@scenario("n5-register-plate-fallback-flag", "review 2: flags", "a named driver whose register plate replaces an unclear photo read is flagged")
def _n5c(c: QACase):
    m = c.album([truck("77777", "DUBAI", "A", 0.6, style="line")], caption="gate pass, wood 5 logs, driver Alpha Tester", dup=False)
    if not m.files:
        return "no draft"
    if "Please check: plate from the register" not in caption_of(m):
        return "the register plate was put on the pass silently"


@scenario("l3-id-driver-flagged", "review: driver text", "a registered driver taken from the ID card is flagged")
def _l3(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), idcard("AlphaTester")], caption="gate pass, generator", dup=True)
    if "Please check: driver taken from the ID card" not in caption_of(m):
        return "no ID flag"


# ---- I. the /gp MODE (owner, 19 Nov): one /gp, one pass; nothing starts a gate pass outside it
def _mode_card(c: QACase, m: Msg) -> str | None:
    r = expect_head(m, "Gate Pass Mode")
    if r:
        return r
    t = m.texts[-1]
    if not (has_row(t, "1. Photos", "mulkiya") and has_row(t, "2. Material", "quantity")):
        return "the mode card lacks its two rows"
    if not t.endswith("_Send the photos and the material to begin._") or "/cancel" in t:
        return "the mode card footer"
    return None


def _flow_silent(m: Msg) -> bool:
    """Nothing of the gate pass flow said (a model answer or nothing)."""
    return not m.files and all(head(t) == "" for t in m.texts)


@scenario("mode-start", "mode", "/gp, 'gate pass', 'gatepass' and 'تصريح خروج' open the mode with ONE styled card")
def _mode1(c: QACase):
    c.auto_mode = False
    for word in ("/gp", "Gate pass", "gatepass"):
        m = c.type(word)
        r = _mode_card(c, m)
        if r:
            return f"{word!r}: {r}"
        c.type("/cancel")
    m = c.type("تصريح خروج")
    r = expect_head(m, "وضع تصريح البوابة")
    if r:
        return r


@scenario("mode-old-command", "mode", "the old /gatepass (renamed /gp, 20 Nov) gets one 'command changed' card, starts nothing")
def _mode_old(c: QACase):
    c.auto_mode = False
    for word in ("/gatepass", "/GATEPASS"):
        m = c.type(word)
        r = expect_head(m, "Gate pass command changed")
        if r:
            return f"{word!r}: {r}"
        if len(m.texts) != 1 or "/gp" not in m.texts[-1] or m.files:
            return f"{word!r}: not one card pointing to /gp"
        if c.p.flow.mode_open(c.model.sender_key(OWNER)):
            return f"{word!r} opened the mode"


@scenario("mode-one-pass", "mode", "one /gp gives ONE pass; a second album does nothing until /gp is sent again")
def _mode2(c: QACase):
    c.auto_mode = False
    c.allow_model = True
    r = _mode_card(c, c.type("/gp"))
    if r:
        return r
    m = c.album([truck("90001", "", "", 0.93)], caption="wood 5 logs")
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the first album gave no draft"
    if c.p.flow.mode_open(c.model.sender_key(OWNER)):
        return "the mode stayed open after the draft"
    m = c.album([truck("90001", "", "", 0.93)], caption="wood 5 logs")
    if not _flow_silent(m) or c.p.flow.open_request(c.model.sender_key(OWNER)) is not None:
        return "a second album started something without /gp"
    c.type("/gp")
    m = c.album([truck("90001", "", "", 0.93)], caption="steel 2 bars")
    if not m.files or "TEST-5.pdf" != m.files[-1][0]:
        return "the second /gp did not give the second pass"


@scenario("mode-approvals-after", "mode", "approvals for the pass work normally after the mode ended")
def _mode3(c: QACase):
    c.auto_mode = False
    c.skip_universal = True
    c.type("/gp")
    c.album([truck("90001", "", "", 0.93)], caption="wood 5 logs")
    c.allow_withdrawn = True
    m = c.type("YES")
    if c.p.approvals.engine.store.get("4")["state"] == E.AWAIT_PROCEED:
        return "the YES did not reach the approvals engine"


@scenario("mode-cancel", "mode", "/cancel ends the mode silently; photos afterwards do nothing")
def _mode4(c: QACase):
    c.auto_mode = False
    c.allow_model = True
    c.type("/gp")
    m = c.type("/cancel")
    r = expect_head(m, "Gate pass cancelled")
    if r:
        return r
    m = c.album([truck("90001", "", "", 0.93)], caption="wood 5 logs")
    if not _flow_silent(m):
        return "photos after /cancel started a gate pass"


@scenario("mode-park-resume", "mode", "a message that is not a gate pass answer is parked; the half-done request resumes")
def _mode5(c: QACase):
    c.auto_mode = False
    c.allow_model = True
    c.type("/gp")
    m = c.album([truck("45678", "DUBAI", "A", 0.3, style="line")], caption="wood 5 logs")
    r = expect_head(m, "Plate not readable")
    if r:
        return r
    c.mail = [{"id": "m1", "subject": "Your Claude verification code", "sender": "no-reply@anthropic.com", "age_s": 120,
               "body": "Your Claude verification code is 482913."}]
    m = c.type("Verification code for claude please")
    if head(m.texts[-1]) != "Verification code" or "482913" not in m.texts[-1]:
        return "the code card did not come while the mode was open"
    m = c.type("who is the project director?")
    if not _flow_silent(m):
        return "a question was taken as a gate pass answer"
    if not c.p.flow.mode_open(c.model.sender_key(OWNER)) or c.p.flow.open_request(c.model.sender_key(OWNER)) is None:
        return "the mode or the half-done request did not stay open"
    m = c.type("DUBAI Z 90001")
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the gate pass did not resume"


@scenario("mode-expiry", "mode", "30 minutes of silence ends the mode: one friendly line only when a draft was half done")
def _mode6(c: QACase):
    c.auto_mode = False
    c.type("/gp")
    c.clock.t += 31 * 60
    if c.p.tick():
        return "an unstarted mode produced a message"
    c.type("/gp")
    c.album([truck("45678", "DUBAI", "A", 0.3, style="line")], caption="wood 5 logs")
    c.clock.t += 31 * 60
    m0 = c.mark()
    c.p.tick()
    texts = c.texts(OWNER, m0)
    if len(texts) != 1 or head(texts[0]) != "Gate pass paused" or "closed (no reply" in texts[0]:
        return "the half-done request did not get its one friendly line"
    if H.problems(texts[0], strict=True):
        return "the expiry line style"
    if c.p.flow.mode_open(c.model.sender_key(OWNER)):
        return "the mode stayed open"


@scenario("sami-design-renders", "sami", "design-render photos outside the mode never start a gate pass")
def _muaz1(c: QACase):
    c.auto_mode = False
    c.allow_model = True
    m = c.album([{"kind": "doc", "lines": [("RENDER", 0.9), ("2025", 0.8)], "draw": "RENDER"},
                 {"kind": "doc", "lines": [("DESIGN", 0.9)], "draw": "DESIGN"}], caption="")
    if not _flow_silent(m):
        return "design renders started the gate pass flow"
    if c.p.flow.open_request(c.model.sender_key(OWNER)) is not None or c.p.flow.mode_open(c.model.sender_key(OWNER)):
        return "a request or a mode exists"


for _id, _text in (("sami-code-request", "Verification code for claude please"),
                   ("sami-email-code", "Go to the email and fetch me the verification code")):
    def _mk7(text=_text):
        def run(c: QACase):
            c.auto_mode = False
            c.mail = [{"id": "m1", "subject": "Your Claude verification code", "sender": "no-reply@anthropic.com", "age_s": 120,
                       "body": "Your Claude verification code is 482913. Anyone who asks for it is not from us."}]
            m = c.type(text)                              # outside the mode
            if head(m.texts[-1]) != "Verification code" or "482913" not in m.texts[-1]:
                return "no code card outside the mode"
            c.type("/gp")
            m = c.type(text)                              # inside the mode: the same card, never a plate question
            if head(m.texts[-1]) != "Verification code":
                return "inside the mode the code request got another answer: " + head(m.texts[-1])
            c.mail = []
            m = c.type(text)
            if head(m.texts[-1]) != "No recent code found":
                return "no mail must give the one 'not found' card"
        return run
    scenario(_id, "sami", f"owner: {_text!r}, in and out of the mode")(_mk7())


@scenario("sami-code-refused-for-site", "sami", "a non-owner gets the refusal card, in and out of the mode")
def _muaz2(c: QACase):
    c.auto_mode = False
    c.skip_universal = True
    c.mail = [{"id": "m1", "subject": "Your Claude verification code", "sender": "no-reply@anthropic.com", "age_s": 60,
               "body": "Your Claude verification code is 482913."}]
    for who in (SECOND,):
        c.clock.t += 2
        m = c.mark()
        c.say("Verification code for claude please", who=who)
        c.settle()
        texts = c.texts(who, m)
        if not texts or head(texts[-1]) != "I can't fetch login codes or passwords, for security.":
            return "the refusal card did not come"
        if any("482913" in t for t in texts):
            return "a code was sent to a non-owner"


# ---- K. the Fable review of 2d10641
@scenario("h2-named-driver-other-drivers-plate", "review 3", "a named driver and a clear photo of ANOTHER driver's registered plate: Plates do not match")
def _h2n(c: QACase):
    m = c.album([truck("90002", "SHARJAH", "7", 0.95, style="line"), truck("90002", "SHARJAH", "7", 0.95, style="line")],
                caption="gate pass, wood 5 logs, driver Alpha Tester")
    if m.files:
        return "the named driver's register plate was put on the pass"
    r = expect_head(m, "Plates do not match")
    if r:
        return r
    t = m.texts[-1]
    if not (has_row(t, "Register", "DUBAI Z 90001") and has_row(t, "Truck photos", "SHARJAH 7 90002")):
        return "the question must name the driver's register plate and the plate read"


@scenario("h2-weak-read-other-drivers-plate-flag", "review 3", "a weaker read of another driver's plate leaves a visible Please check note")
def _h2w(c: QACase):
    m = c.album([truck("90002", "", "", 0.6)], caption="gate pass, wood 5 logs, driver Alpha Tester")
    if not m.files:
        return "no draft"
    if "Please check: a plate on the photos belongs to another driver" not in caption_of(m):
        return "the register plate was used with no visible note"


@scenario("h2-no-on-confirm-then-named-driver", "review 3", "NO on the confirm card, then a registered driver: the register-plate flag")
def _h2no(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, wood 5 logs")
    r = expect_head(m, "Confirm the plate")
    if r:
        return r
    c.type("no")
    m = c.type("Alpha Tester")
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "no draft after naming the driver"
    if "Please check: plate from the register" not in caption_of(m):
        return "the register plate was put on the pass with no flag"


@scenario("m6-vehicle-type-parks-chatter", "review 3", "'call me later' at 'Vehicle type needed' is parked, the pass resumes")
def _m6(c: QACase):
    c.allow_model = True
    _driver_asked(c)
    c.type("Yankee Newdriver")
    m = c.type("call me later")
    if not _flow_silent(m):
        return "chatter was taken as the vehicle type"
    if c.p.flow.open_request(c.model.sender_key(OWNER)) is None:
        return "the request did not stay open"
    m = c.type("flatbed")
    if not m.files:
        return "the pass did not resume"


@scenario("l-question-mark-with-digits-is-an-answer", "review 3", "'3 compressors?' at the material question is a real answer")
def _lq(c: QACase):
    c.allow_model = True
    c.album([truck("90001", "", "", 0.93)], dup=False)
    m = c.type("3 compressors?")
    if not m.files:
        return "a material with a question mark was parked"


@scenario("mode-photo-before-start", "review 3", "a captioned photo sent just BEFORE /gp does not join the pass")
def _mpb(c: QACase):
    c.auto_mode = False
    c.allow_model = True
    c.send_photo(truck("90001", "", "", 0.93), caption="wood 5 logs")
    c.type("/gp")
    m = c.album([truck("90001", "", "", 0.93)], dup=False)
    if m.files:
        return "the earlier captioned photo (and its material) joined the pass"
    if not any(head(t) == "Material needed" for t in m.texts):
        return "the pass did not ask for its material"


# ---- J. the guarded yes to "Confirm the plate", the register plate never replacing a read plate
def _one_photo_card(c: QACase, caption="gate pass, generator") -> Msg:
    return c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption=caption)


@scenario("f1-yes-confirms-the-plate", "confirm", "a typed YES to 'Confirm the plate' confirms it (flagged on the card)")
def _f1a(c: QACase):
    m = _one_photo_card(c)
    r = expect_head(m, "Confirm the plate")
    if r:
        return r
    if not m.texts[-1].endswith("_Reply YES to use it, or send the plate or a second photo._"):
        return "the confirm footer"
    m = c.type("yes")
    r = expect_head(m, "Driver needed")
    if r:
        return r
    c.type("Alpha Tester")
    m = c.type("flatbed") if False else None
    cap = [t for f, t in c.transcript(OWNER) if f.endswith(".pdf")]
    if not cap or "Please check: plate read from one photo, confirmed by sender" not in cap[-1]:
        return "no confirmed-by-sender flag on the draft card"


@scenario("f1-yes-with-a-pass-waiting", "confirm", "an unquoted YES with an older pass waiting asks which one; the pass is untouched")
def _f1b(c: QACase):
    m = c.album([truck("90001", "", "", 0.93)], caption="wood 5 logs")
    if not m.files:
        return "no first pass"
    c.type("/gp")
    _one_photo_card(c)
    m = c.type("yes")
    r = expect_head(m, "Which one do you mean?")
    if r:
        return r
    if c.p.approvals.engine.store.get("4")["state"] != E.AWAIT_PROCEED:
        return "the yes reached the older pass"
    if c.p.flow.confirm_live(c.model.sender_key(OWNER)) is None:
        return "the confirm card is no longer open"


@scenario("f1-no-is-wrong-plate", "confirm", "NO to 'Confirm the plate' rejects that number and asks for the plate; nothing is cancelled")
def _f1c(c: QACase):
    m = c.album([truck("90001", "", "", 0.93)], caption="wood 5 logs")
    c.type("/gp")
    _one_photo_card(c)
    m = c.type("no")
    r = expect_head(m, "Plate not readable")
    if r:
        return r
    if c.p.approvals.engine.store.get("4")["state"] != E.AWAIT_PROCEED:
        return "the NO cancelled the older pass"
    if c.p.flow.open_request(c.model.sender_key(OWNER)) is None:
        return "the NO cancelled the request"
    if "45678" in m.texts[-1].split("\n\n")[0] and has_row(m.texts[-1], "Plate", "45678"):
        return "the rejected plate is offered again"


@scenario("f1-proposal-used-once", "confirm", "a second YES after the proposal was used does not confirm again")
def _f1d(c: QACase):
    _one_photo_card(c)
    c.type("yes")
    m = c.type("yes")
    if m.files:
        return "a second yes built a pass"


@scenario("f2-register-plate-never-replaces", "confirm", "a registered driver and ONE clear photo of another plate: confirm, never the register plate")
def _f2(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, wood 5 logs, driver Alpha Tester")
    if m.files:
        return "a draft with the register plate was built"
    r = expect_head(m, "Confirm the plate")
    if r:
        return r
    m = c.type("yes")
    if not m.files or "45678" not in caption_of(m) or "ALPHA TESTER" not in caption_of(m):
        return "the confirmed plate and the named driver did not make the draft"
    if "DUBAI-Z-90001" in caption_of(m):
        return "the register plate was put on the pass"


@scenario("f3-reread-waiver-flag", "confirm", "a re-read that waives the second source is flagged on the card")
def _f3(c: QACase):
    _one_photo_card(c)
    m = c.type("read the plate number")
    r = expect_head(m, "Driver needed")
    if r:
        return r
    m = c.type("Alpha Tester")
    if "Please check: plate read from one photo" not in caption_of(m):
        return "no one-photo flag"


# ---- F. the driver
@scenario("driver-by-phone", "driver", "a new vehicle, the driver sent by registered phone number")
def _drv(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    m = c.type("000 000 0001")
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the phone did not find the registered driver"


@scenario("driver-unknown-one-word", "driver", "an unknown driver given as one word is asked again, not guessed")
def _drv2(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    m = c.type("Mohamed")
    if m.files:
        return "a one-word unknown driver built a pass"
    return expect_head(m, "Driver needed")


@scenario("driver-new-name", "driver", "an unknown driver with a full name is a new driver")
def _drv3(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    m = c.type("Yankee Newdriver")
    r = expect_head(m, "Vehicle type needed")             # no registry record and no mulkiya: the type is asked
    if r:
        return r
    m = c.type("flatbed")
    if not m.files or "YANKEE NEWDRIVER" not in caption_of(m):
        return "a new driver was not accepted"


@scenario("driver-from-id-card", "driver", "the name on the Emirates ID is used when the driver is not typed")
def _drv4(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), idcard("YankeeNewdriver Second"),
                 mulkiya("45678", "A", "DUBAI")], caption="gate pass, generator", dup=True)
    if not m.files or "YANKEE NEWDRIVER SECOND" not in caption_of(m):
        return "the ID card name was not used"
    if "driver taken from the ID card" not in caption_of(m) or "not in the register" in caption_of(m):
        return "the card does not say the name came from the ID, or shows an internal new-driver note"


@scenario("registered-driver-id-new-plate", "driver", "a registered driver's ID with a plate the register lacks")
def _drv5(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), idcard("AlphaTester")], caption="gate pass, generator", dup=True)
    if not m.files or "ALPHA TESTER" not in caption_of(m):
        return "the registered driver on the ID was not found"
    if "not in the register" in caption_of(m):
        return "an internal new-vehicle note is shown to the requester"


@scenario("driver-id-two-readings", "driver", "the ID front and back give the name in two orders: ONE driver, no question")
def _drv6(c: QACase):
    # live 21 Nov (job 251): the ID back puts the surname first; the bot asked "Driver needed"
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), idcard("YankeeNewdriver Second"),
                 idcard("Second YankeeNewdriver"), mulkiya("45678", "A", "DUBAI")], caption="gate pass, generator", dup=True)
    if not m.files or "YANKEE NEWDRIVER SECOND" not in caption_of(m):
        return "two readings of one name were not taken as one driver"
    if "driver taken from the ID card" not in caption_of(m):
        return "no ID flag"


@scenario("driver-id-transliteration", "driver", "the licence and the ID spell the name differently (MOHAMMED / MUHAMMAD)")
def _drv7(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), idcard("MohammedYankee Testdriver"),
                 idcard("MuhammadYankee Testdriver"), mulkiya("45678", "A", "DUBAI")], caption="gate pass, generator", dup=True)
    if not m.files or "YANKEE TESTDRIVER" not in caption_of(m):
        return "two spellings of one name were not taken as one driver"


@scenario("driver-id-two-people", "driver", "the cards name two different people: 'Which driver?' lists both, the number picks")
def _drv8(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), idcard("YankeeNewdriver Second"),
                 idcard("ZuluOther Person"), mulkiya("45678", "A", "DUBAI")], caption="gate pass, generator", dup=True)
    r = expect_head(m, "Which driver?")
    if r:
        return r
    t = m.texts[-1]
    if "YANKEE NEWDRIVER SECOND" not in t or "ZULU OTHER PERSON" not in t or m.files:
        return "the two names are not offered as choices"
    if len(m.texts) != 1:
        return "more than one message for the event"
    m = c.type("5")
    r = expect_head(m, "Pick from the list")
    if r:
        return r
    m = c.type("2")
    if not m.files or "ZULU OTHER PERSON" not in caption_of(m):
        return "the picked driver was not used"


@scenario("driver-licence-over-helper-id", "driver", "a licence and a helper's ID: the licence name is the driver, no question")
def _drv10(c: QACase):
    # owner, 21 Nov: "the one whose name is in the licence is the driver"
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), idcard("YankeeHelper Person"),
                 licence("ZuluLicence Holder"), mulkiya("45678", "A", "DUBAI")], caption="gate pass, generator", dup=True)
    if not m.files or "ZULU LICENCE HOLDER" not in caption_of(m):
        return "the licence name was not the driver"
    if "YANKEE HELPER" in caption_of(m):
        return "the helper's ID name is on the card"
    if "Please check: driver taken from the licence" not in caption_of(m):
        return "no licence note"


@scenario("driver-licence-only", "driver", "a licence alone names the driver, with the licence note")
def _drv11(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), licence("ZuluLicence Holder"),
                 mulkiya("45678", "A", "DUBAI")], caption="gate pass, generator", dup=True)
    if not m.files or "ZULU LICENCE HOLDER" not in caption_of(m):
        return "the licence name was not used"
    if "Please check: driver taken from the licence" not in caption_of(m) or "taken from the ID card" in caption_of(m):
        return "the note does not say the licence"


@scenario("driver-two-licences", "driver", "two licences of different people: 'Which driver?' with both names")
def _drv12(c: QACase):
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line"), licence("ZuluLicence Holder"),
                 licence("XrayOther Licence"), idcard("YankeeHelper Person"), mulkiya("45678", "A", "DUBAI")],
                caption="gate pass, generator", dup=True)
    r = expect_head(m, "Which driver?")
    if r:
        return r
    t = m.texts[-1]
    if "ZULU LICENCE HOLDER" not in t or "XRAY OTHER LICENCE" not in t or "YANKEE HELPER" in t or m.files:
        return "the choices are not the two licence names"
    m = c.type("1")
    if not m.files or "ZULU LICENCE HOLDER" not in caption_of(m):
        return "the picked driver was not used"


@scenario("driver-licence-unregistered-shared-plate", "driver", "an unregistered licence on a shared plate is a new driver, never the register's pick")
def _drv13(c: QACase):
    m = c.album([truck("90002", "SHARJAH", "7", 0.9, style="line"), licence("ZuluUnregistered Newcomer")],
                caption="gate pass, generator", dup=True)
    cap = caption_of(m)
    if not m.files or "ZULU UNREGISTERED NEWCOMER" not in cap:
        return "the licence holder is not the driver"
    if "CHARLIE DEMO" in cap or "BRAVO SAMPLE" in cap:
        return "a registered driver of the shared plate was put on the pass"
    if "Please check: driver taken from the licence" not in cap:
        return "no licence note"


@scenario("driver-licence-two-registered-trucks", "driver", "two registered trucks in the photos and a licence: the plate is asked, no pick")
def _drv14(c: QACase):
    m = c.album([truck("90001", "DUBAI", "Z", 0.9, style="line"), truck("90002", "SHARJAH", "7", 0.9, style="line"),
                 licence("AlphaTester")], caption="gate pass, generator", dup=True)
    if m.files:
        return "a truck and a driver were picked silently"
    return expect_head(m, "Which plate?")                 # the plate question, never "Driver needed"


@scenario("driver-licence-ambiguous-number", "driver", "one number on two registered plates and a licence: the plate is asked first")
def _drv18(c: QACase):
    # Opus re-review: the licence path printed "Plate: 90003" with no emirate and asked nothing
    m = c.album([truck("90003", "", "", 0.9, style="line"), licence("ZuluUnregistered Newcomer")],
                caption="gate pass, generator", dup=True)
    if m.files:
        return "a pass was built for a plate the register cannot settle"
    r = expect_head(m, "Which plate?")
    if r:
        return r
    m = c.type("1")
    cap = caption_of(m)
    if not m.files or "DUBAI-90003" not in cap or "ZULU UNREGISTERED NEWCOMER" not in cap:
        return "the picked plate and the licence holder are not on the pass"


@scenario("driver-licence-overlap-is-new", "driver", "a longer licence name that only overlaps a registered name is a new driver")
def _drv19(c: QACase):
    m = c.album([truck("90005", "DUBAI", "Q", 0.9, style="line"), licence("AlphaTester Raza Khan")],
                caption="gate pass, generator", dup=True)
    cap = caption_of(m)
    if not m.files or "ALPHA TESTER RAZA KHAN" not in cap:
        return "the licence name is not on the pass as read"
    if "Driver: *ALPHA TESTER*" in cap:
        return "the register's shorter name was printed"


@scenario("driver-licence-over-register", "driver", "a registered plate and a licence of another REGISTERED driver: the licence holder, with a note")
def _drv15(c: QACase):
    m = c.album([truck("90001", "DUBAI", "Z", 0.9, style="line"), licence("BravoSample")],
                caption="gate pass, generator", dup=True)
    cap = caption_of(m)
    if not m.files or "BRAVO SAMPLE" not in cap or "ALPHA TESTER" in cap:
        return "the licence holder is not the driver"
    if "Please check: the licence shows a different driver from the register" not in cap:
        return "no register note"
    if "DUBAI" not in cap or "90001" not in cap:
        return "the truck's plate is not on the pass"


@scenario("driver-licence-new-on-registered-plate", "driver", "a registered plate and an unregistered licence: a new driver on that plate")
def _drv16(c: QACase):
    m = c.album([truck("90001", "DUBAI", "Z", 0.9, style="line"), licence("ZuluUnregistered Newcomer")],
                caption="gate pass, generator", dup=True)
    cap = caption_of(m)
    if not m.files or "ZULU UNREGISTERED NEWCOMER" not in cap or "ALPHA TESTER" in cap:
        return "the licence holder is not the driver"
    if "Please check: driver taken from the licence" not in cap or "not in the register" in cap:
        return "the licence note is missing, or an internal new-driver note is shown"


@scenario("driver-id-never-overrides-register", "driver", "a registered plate and an ID card of someone else: the register's driver stays")
def _drv17(c: QACase):
    m = c.album([truck("90001", "DUBAI", "Z", 0.9, style="line"), idcard("BravoSample")],
                caption="gate pass, generator", dup=True)
    cap = caption_of(m)
    if not m.files or "ALPHA TESTER" not in cap or "BRAVO SAMPLE" in cap:
        return "an ID card overrode the register"


@scenario("driver-id-shared-plate", "driver", "a registered plate shared by two drivers: the ID says which one")
def _drv9(c: QACase):
    for who in ("BravoSample", "CharlieDemo"):                # either driver of the shared plate, as the ID says
        m = c.album([truck("90002", "SHARJAH", "7", 0.9, style="line"), idcard(who)],
                    caption="gate pass, generator", dup=True)
        want = "BRAVO SAMPLE" if who.startswith("Bravo") else "CHARLIE DEMO"
        if not m.files or want not in caption_of(m):
            return f"the ID did not settle the shared plate ({who})"
    if "Please check: driver taken from the ID card" not in caption_of(m):
        return "no ID flag"


# ---- G. Arabic
@scenario("ar-new-vehicle", "arabic", "Arabic request, new vehicle, driver typed in Arabic")
def _ar1(c: QACase):
    m = c.album([truck("91234", "AJMAN", "B", 0.9, style="line")], caption="تصريح خروج مولد", dup=True)
    r = expect_head(m, "السائق مطلوب")
    if r:
        return r
    if "91234" not in m.texts[-1] or "مركبة جديدة" in m.texts[-1]:
        return "the Arabic card lacks the plate, or shows an internal new vehicle note"
    m = c.type("محمد علي")
    r = expect_head(m, "نوع المركبة مطلوب")
    if r:
        return r
    m = c.type("سطحة")
    if not m.files or "91234" not in caption_of(m):
        return "no draft after the Arabic driver name"


@scenario("ar-typed-plate", "arabic", "Arabic request, blurred plate, plate typed with an Arabic emirate")
def _ar2(c: QACase):
    m = c.album([truck("91234", "AJMAN", "B", 0.3, style="line")], caption="تصريح خروج مولد", dup=True)
    r = expect_head(m, "تعذرت قراءة اللوحة")
    if r:
        return r
    m = c.type("عجمان B 91234")
    r = expect_head(m, "السائق مطلوب")
    if r:
        return r


@scenario("ar-followup-material", "arabic", "Arabic: the material typed in Arabic builds the pass")
def _ar4(c: QACase):
    m = c.album([truck("90001", "", "", 0.93)], caption="تصريح بوابة", dup=True)
    r = expect_head(m, "المواد مطلوبة")
    if r:
        return r
    m = c.type("خشب 5 قطع")
    if not m.files:
        return "no draft after the Arabic material"


# ---- H. other flow messages in house style
@scenario("cancel", "messages", "cancel while a request is open")
def _can(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    m = c.type("cancel")
    return expect_head(m, "Gate pass cancelled")


@scenario("idle-expiry", "messages", "the request closes after 30 minutes")
def _exp(c: QACase):
    c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, generator", dup=True)
    c.clock.t += 31 * 60
    out = c.p.flow.expire_due()
    if not out:
        return "no expiry line"
    if H.problems(out[0]["text"], strict=True):
        return "expiry line style: " + ",".join(H.problems(out[0]["text"], strict=True))


@scenario("edit-flow", "messages", "EDIT after a draft asks what to change, in style")
def _edit(c: QACase):
    c.allow_withdrawn = True
    m = c.album([truck("90001", "", "", 0.93)], caption="gate pass, wood 5 logs", dup=True)
    if not m.files:
        return "no draft"
    m = c.type("EDIT")
    r = expect_head(m, "Edit gate pass")
    if r:
        return r
    m = c.type("material: wood 9 logs")
    if not m.files:
        return "no rebuilt draft"


@scenario("no-ocr-engine", "messages", "the OCR engine is down: the plate is asked, never a crash or a guess")
def _noocr(c: QACase):
    from tests.fixtures.gatepass_synthetic import UnavailableOCR
    c.svc._ocr_engine = UnavailableOCR()
    m = c.album([truck("45678", "DUBAI", "A", 0.9, style="line")], caption="gate pass, wood 5 logs", dup=True)
    if m.files:
        return "built a pass without reading anything"
    if not m.texts:
        return "silence"


# ---------------------------------------------------------------- H. material understood, edits as operations (live 20 Nov)
def material_lines(cap: str) -> list[str]:
    """The material lines of a draft card: the one value, or every numbered line under 'Material:'."""
    out, on = [], False
    for ln in cap.splitlines():
        if ln.startswith(("📦 Material:", "📦 المواد:")):
            v = ln.split(":", 1)[1].strip().strip("*")
            if v:
                return [v]
            on = True
            continue
        if on:
            if not re.match(r"^\d{1,2}\) ", ln):
                break
            out.append(re.sub(r"^\d{1,2}\) ", "", ln))
    return out


def _mat(caption: str, want: list[str]):
    def run(c: QACase):
        m = c.album([truck("90001", "", "", 0.93)], caption=caption, dup=True)
        if not m.files:
            return f"no draft: {head(m.texts[-1]) if m.texts else m!r}"
        got = material_lines(caption_of(m))
        if got != want:
            return f"material {got!r} != {want!r}"
    return run


_MAT_CASES = [
    ("mat-instruction-first", "an instruction line first is never an item",
     "Make new one\nCement 20 bags\nSand 3 tons", ["Cement: 20 bags", "Sand: 3 tons"]),
    ("mat-instruction-middle", "an instruction line in the middle is never an item",
     "Cement 20 bags\nsame as before\nSand 3 tons", ["Cement: 20 bags", "Sand: 3 tons"]),
    ("mat-instruction-last", "a thank-you last is never an item",
     "Cement 20 bags\nSand 3 tons\nthanks", ["Cement: 20 bags", "Sand: 3 tons"]),
    ("mat-instruction-many", "please / for tomorrow / new pass round the list",
     "Please\nnew pass\nCement 20 bags\nfor tomorrow\nSand 3 tons\nThank you", ["Cement: 20 bags", "Sand: 3 tons"]),
    ("mat-qty-next-line", "a name line + a quantity line = one item (the live caption)",
     "Make new one\nWaler beam 3.00\n47\nWaler beam 2.00\n90\nWaler beam 1.20\n106\nLedger 2.50\n33\nLedger 1.80\n44\n"
     "Ledger 1.20\n52\nStandard 3.00\n61\nStandard 2.00\n75\nBase jack\n106",
     ["Waler Beam (3.00m): 47", "Waler Beam (2.00m): 90", "Waler Beam (1.20m): 106", "Ledger (2.50m): 33",
      "Ledger (1.80m): 44", "Ledger (1.20m): 52", "Standard (3.00m): 61", "Standard (2.00m): 75", "Base Jack: 106"]),
    ("mat-qty-same-line", "the quantity on the same line", "Waler beam 3.00 47\nWaler beam 2.00 90",
     ["Waler Beam (3.00m): 47", "Waler Beam (2.00m): 90"]),
    ("mat-units", "units: m, mm, nos, pcs, bags, tons",
     "Rebar 12 mm\n2 tons\nPlywood 30 pcs\nBolts 200 nos\nCement 20 bags\nHose 15 m",
     ["Rebar 12 mm: 2 tons", "Plywood: 30", "Bolts: 200", "Cement: 20 bags", "Hose: 15 m"]),
    ("mat-arabic", "an Arabic caption: the greeting and thanks are no items",
     "من فضلك\nحديد 3 طن\nإسمنت\n٢٠ كيس\nشكرا", ["حديد: 3 طن", "إسمنت: 20 كيس"]),
]
for _id, _desc, _cap, _want in _MAT_CASES:
    scenario(_id, "material", _desc)(_mat(_cap, _want))


def _edit_case(edit: str, check):
    def run(c: QACase):
        m = c.album([truck("90001", "", "", 0.93)], caption="Waler beam 3.00\n47\nWaler beam 2.00\n90\nCement 20 bags",
                    dup=True)
        if not m.files:
            return "no draft"
        n = c.p.approvals.engine.store
        m = c.type("EDIT")
        r = expect_head(m, "Edit gate pass")
        if r:
            return r
        m = c.type(edit)
        return check(c, m)
    return run


def _same_pass(c, m, want=None, plate=None):
    if not m.files:
        return f"no revised draft: {head(m.texts[-1]) if m.texts else m!r}"
    if "TEST-4" not in caption_of(m):
        return "the edit burned a new pass number"
    if c.p.approvals.engine.store.get("5") is not None:
        return "a second pass was registered"
    if want is not None and material_lines(caption_of(m)) != want:
        return f"material {material_lines(caption_of(m))!r} != {want!r}"
    if plate and plate not in caption_of(m):
        return "the plate was not changed"


def _asked(head_want):
    def check(c, m):
        if m.files:
            return "an edit that was not understood rebuilt the pass"
        r = expect_head(m, head_want)
        if r:
            return r
        if c.p.approvals.engine.store.get("4")["state"] != "AWAIT_PROCEED":
            return "the draft did not stay as it was"
    return check


for _id, _desc, _edit, _check in [
    ("edit-remove", "EDIT remove a line: the same pass, that line gone", "remove Waler beam 2.00",
     lambda c, m: _same_pass(c, m, ["Waler Beam (3.00m): 47", "Cement: 20 bags"])),
    ("edit-change-qty", "EDIT change a quantity: only that line changes", "Waler beam 3.00 to 50",
     lambda c, m: _same_pass(c, m, ["Waler Beam (3.00m): 50", "Waler Beam (2.00m): 90", "Cement: 20 bags"])),
    ("edit-add", "EDIT add a line: appended", "add Sand 3 tons",
     lambda c, m: _same_pass(c, m, ["Waler Beam (3.00m): 47", "Waler Beam (2.00m): 90", "Cement: 20 bags", "Sand: 3 tons"])),
    ("edit-change-plate", "EDIT the plate: the material stays", "plate SHARJAH 7 90002",
     lambda c, m: _same_pass(c, m, ["Waler Beam (3.00m): 47", "Waler Beam (2.00m): 90", "Cement: 20 bags"],
                             plate="SHARJAH-7-90002")),
    ("edit-not-understood", "an edit that is not understood: one card, nothing overwritten", "make it look better please",
     _asked("What should I change?")),
    ("edit-remove-not-on-list", "remove a line that is not there (the live 'Remove \"Make new one\"')",
     'Remove "Make new one"', _asked("Not on the material list")),
]:
    scenario(_id, "edit", _desc)(_edit_case(_edit, _check))



# ---------------------------------------------------------------- smart read (draft first): gatepass.smart_read.enabled
# One read of every photo + the text gives ONE Draft; the pass is built from it, the registry is a hint, and the requester
# gets ONE draft card with the PDF (never a question first). Run with `python -X utf8 -m tests.qa.gatepass_qa smart`; the
# default run above stays the smart-read-OFF flow (the fallback config).
import copy as _copy
import time as _time

from zevbot.gatepass import ocr as _ocr
from zevbot.gatepass import smartread as SR

SMART_SCENARIOS: list[Scenario] = []


def smart_scenario(id, desc):
    def deco(fn):
        SMART_SCENARIOS.append(Scenario(id, "smart read", desc, fn))
        return fn
    return deco


def blank(kind="truck") -> Spec:
    """A synthetic photo with NO text on it (the smart read looks at the picture, the OCR has nothing)."""
    return {"kind": kind, "lines": [], "draw": ""}


def set_photos(kinds_faces=None):
    kinds_faces = kinds_faces or [("truck", []), ("truck", []), ("plate_closeup", []), ("mulkiya", ["vl_front"]),
                                  ("mulkiya", ["vl_back"]), ("driving_licence", ["dl_front"]), ("emirates_id", ["eid_front"])]
    return [{"index": i, "kind": k, "faces": f} for i, (k, f) in enumerate(kinds_faces, 1)]


def raw_answer(plate=("DUBAI", "C", "54321"), vehicle=("Excavator", "Hyundai", "R220LC-7", True, False),
               driver=("Yankee Reader", "licence"),
               material=(), basis="none", photos=None, uncertain=(), expiry=None) -> dict:
    """What the model answers (the schema of smartread.PROMPT); validate() + finalize() make it the Draft."""
    return {"photos": photos if photos is not None else set_photos(),
            "plate": {"emirate": plate[0], "code": plate[1], "number": plate[2], "source": "truck_photo",
                      "emirate_basis": "plate_design"},
            "vehicle": {"type": vehicle[0], "make": vehicle[1], "model": vehicle[2], "is_plant": vehicle[3],
                        "on_lowbed": vehicle[4]},
            "driver": {"name": driver[0], "source": driver[1]},
            "material": [{"item": i, "qty": q, "unit": u} for i, q, u in material], "material_basis": basis,
            "uncertain": list(uncertain), "expiry": expiry or {"mulkiya": "", "licence": "", "eid": ""}}


class FakeSmart:
    """Plays smartread.SmartReader: a canned model answer, validated and finalized at read time against the REAL request
    text (so a typed material is `supported` exactly as in production). No model, no network."""

    def __init__(self, raw=None, delay: float = 0.0, none: bool = False):
        self.raw, self.delay, self.none, self.calls = raw, delay, none, []

    def read(self, paths, text: str = ""):
        self.calls.append((len(list(paths)), text))
        if self.delay:
            _time.sleep(self.delay)
        if self.none:
            return None
        d = SR.validate(_copy.deepcopy(self.raw), text)
        d["engine"] = "fake"
        return SR.finalize(d)


class _NoAnswer:
    """An engine whose read gives nothing (the model is down)."""
    name = "claude"

    def read(self, paths, text="", today=None):
        return None


def smart_on(c: QACase, reader) -> None:
    c.svc.smart_reader = reader


def one_card(c: QACase, m: Msg, number="4", updated: str = "") -> str | None:
    """The smart read's contract for one event: no text, exactly one PDF whose caption is the ONE draft card. updated: a
    correction of that draft, whose card reads 'Updated: <what changed>' (the pass number is on its first row)."""
    if m.texts or len(m.files) != 1:
        return f"not one card with the PDF: {len(m.texts)} texts, {len(m.files)} files"
    cap = caption_of(m)
    if head(cap) != (f"Updated: {updated}" if updated else f"Pass TEST-{number} ready"):
        return f"heading {head(cap)!r}"
    if updated and f"TEST-{number}" not in cap:
        return "the updated card does not name the pass"
    bad = H.problems(cap, strict=True)
    if bad:
        return f"the card breaks the house style: {bad[:2]}"
    if c.p.approvals.engine.store.get(number)["state"] != "AWAIT_PROCEED":
        return "the pass is not waiting for the requester's YES"
    return None


def card_has(cap: str, *parts: str) -> str | None:
    miss = [x for x in parts if x not in cap]
    return f"the card lacks {miss!r}" if miss else None


VEHICLE_CHECK = "Item: the vehicle itself — correct it if something else is leaving"
PHOTO_CHECK = "Material read from the photos — please check"
SEVEN = ["truck", "truck", "truck", "mulkiya", "mulkiya", "id", "id"]


@smart_scenario("plant_mulkiya_no_text", "7 photos, no text: an excavator on its mulkiya -> ONE draft card, no question")
def _s_plant(c: QACase):
    smart_on(c, FakeSmart(raw_answer()))
    m = c.album([blank(k) for k in SEVEN])
    r = one_card(c, m) or card_has(caption_of(m), "DUBAI-C-54321", "Excavator (Hyundai R220LC-7): 1", VEHICLE_CHECK,
                                   "Reply YES 4 to send it to the CM")
    return r or ("a question came with it" if "Question" in caption_of(m) else None)


@smart_scenario("plant_mulkiya_no_text_one_pass", "the same: one number, one record")
def _s_plant_once(c: QACase):
    smart_on(c, FakeSmart(raw_answer()))
    c.album([blank(k) for k in SEVEN])
    passes = c.p.approvals.engine.store.read().get("passes") or {}
    return None if list(passes) == ["4"] else f"passes {sorted(passes)!r}"


@smart_scenario("read_fails_offline_draft", "the model gives nothing: the local read still drafts, 'Read offline' on the card")
def _s_offline(c: QACase):
    local = SR.LocalEngine(lines_fn=lambda p: _ocr.read_lines(p, c.QOCR))
    smart_on(c, SR.SmartReader([_NoAnswer(), local]))
    m = c.album([truck("54321", "DUBAI", "C", 0.9, style="line"), mulkiya("54321", "C", "DUBAI", vtype="PICKUP")], dup=False)
    r = one_card(c, m) or card_has(caption_of(m), "Read offline, check it carefully", "54321")
    return r or ("a question although the plate was read" if "Question" in caption_of(m) else None)


@smart_scenario("nothing_read_asks_once_in_the_card", "nothing readable at all: the card is still built, ONE question line")
def _s_blank(c: QACase):
    smart_on(c, FakeSmart(none=True))
    m = c.album([blank("truck")])
    r = one_card(c, m) or card_has(caption_of(m), "Read offline, check it carefully", "Question")
    if r:
        return r
    return None if caption_of(m).count("Question") == 1 else "more than one question"


@smart_scenario("no_plate_number_asks_once", "no plate number anywhere: the card carries ONE plate question; the answer rebuilds N")
def _s_no_plate(c: QACase):
    smart_on(c, FakeSmart(raw_answer(plate=("", "", ""))))
    m = c.album([blank("truck"), blank("mulkiya")])
    r = one_card(c, m) or card_has(caption_of(m), "What is the plate number?")
    if r or caption_of(m).count("Question") != 1:
        return r or "more than one question"
    c.auto_mode = False
    m = c.type("plate is Dubai C 54321")
    r = one_card(c, m, updated="plate") or card_has(caption_of(m), "DUBAI-C-54321")
    return r or ("the question is still there" if "Question" in caption_of(m) else None)


@smart_scenario("correct_plate_same_number", "'plate is Dubai C <n>' after the draft: the SAME number is rebuilt, nothing new")
def _s_fix_plate(c: QACase):
    smart_on(c, FakeSmart(raw_answer(plate=("DUBAI", "C", "54321"))))
    c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    c.auto_mode = False
    m = c.type("plate is Dubai C 12345")
    r = one_card(c, m, updated="plate") or card_has(caption_of(m), "DUBAI-C-12345")
    if r:
        return r
    passes = c.p.approvals.engine.store.read().get("passes") or {}
    if list(passes) != ["4"]:
        return f"a new number was used: {sorted(passes)!r}"
    if "54321" in caption_of(m):
        return "the old plate is still on the card"
    return None if c.p.approvals.engine.store.get("4")["meta"]["plate"].endswith("12345") else "the record keeps the old plate"


@smart_scenario("correct_material_and_driver", "'material is 2 compressors' / 'driver is ...': same number, the vehicle-item check goes")
def _s_fix_material(c: QACase):
    smart_on(c, FakeSmart(raw_answer()))
    c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    c.auto_mode = False
    m = c.type("material is 2 compressors")
    r = one_card(c, m, updated="material") or card_has(caption_of(m), "Compressors: 2")
    if r or VEHICLE_CHECK in caption_of(m):
        return r or "the vehicle-item check line is still there after the person gave the material"
    m = c.type("driver is Zulu Tester")
    return one_card(c, m, updated="driver") or card_has(caption_of(m), "ZULU TESTER", "Compressors: 2")


@smart_scenario("loaded_truck_material_flagged", "a visible load, no text: the material from the photos + a check line")
def _s_load(c: QACase):
    smart_on(c, FakeSmart(raw_answer(vehicle=("Tipper truck", "", "", False, False),
                                     material=[("Steel bars", "40", "")], basis="load_photo",
                                     photos=set_photos([("truck", []), ("load", []), ("mulkiya", ["vl_front"])]))))
    m = c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    return one_card(c, m) or card_has(caption_of(m), "Steel Bars: 40", PHOTO_CHECK)


@smart_scenario("typed_material_no_check_line", "a typed caption material: it is the person's word, no check line")
def _s_typed(c: QACase):
    smart_on(c, FakeSmart(raw_answer(vehicle=("Pickup", "", "", False, False), material=[("Compressors", "3", "")],
                                     basis="text")))
    m = c.album([blank("truck"), blank("truck"), blank("mulkiya")], caption="gate pass, 3 compressors")
    r = one_card(c, m) or card_has(caption_of(m), "Compressors: 3")
    return r or ("a check line on a typed material" if "Please check" in caption_of(m) else None)


@smart_scenario("working_on_it_once", "a slow read: ONE 'Working on it' before the card, never a second")
def _s_working(c: QACase):
    from zevbot.gatepass import flow as _flow
    old = _flow.WORKING_AFTER_S
    _flow.WORKING_AFTER_S = 0.05
    try:
        smart_on(c, FakeSmart(raw_answer(), delay=0.4))
        m = c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    finally:
        _flow.WORKING_AFTER_S = old
    if [head(t) for t in m.texts] != ["Working on it"] or len(m.files) != 1:
        return f"expected one 'Working on it' then one card: {m!r} {[head(t) for t in m.texts]}"
    return None


@smart_scenario("fast_read_no_working_message", "a quick read: no 'Working on it' at all")
def _s_fast(c: QACase):
    smart_on(c, FakeSmart(raw_answer()))
    m = c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    return one_card(c, m)


@smart_scenario("registered_plate_is_a_hint_not_a_gate", "a registered plate fills the driver; a plate the register lacks still passes")
def _s_registry_hint(c: QACase):
    smart_on(c, FakeSmart(raw_answer(plate=("DUBAI", "Z", "90001"), vehicle=("Test truck", "", "", False, False),
                                     driver=("", "none"))))
    m = c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    r = one_card(c, m) or card_has(caption_of(m), "ALPHA TESTER")
    if r:
        return r
    smart_on(c, FakeSmart(raw_answer(plate=("DUBAI", "C", "54321"))))
    m = c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    return one_card(c, m, "5") or card_has(caption_of(m), "DUBAI-C-54321")


@smart_scenario("lowbed_plant_driver_from_licence", "plant on a low-bed: the low-bed truck's plate and the licence's driver are on the pass")
def _s_lowbed(c: QACase):
    smart_on(c, FakeSmart(raw_answer(plate=("DUBAI", "C", "54321"), vehicle=("Excavator", "Hyundai", "R220LC-7", True, True),
                                     driver=("Zulu Lowbed", "licence"))))
    m = c.album([blank("truck"), blank("truck"), blank("mulkiya"), blank("id")])
    return one_card(c, m) or card_has(caption_of(m), "DUBAI-C-54321", "ZULU LOWBED", "Excavator (Hyundai R220LC-7): 1")


# ---------------------------------------------------------------- the runner
@smart_scenario("correct_material_2_compressors_same_number", "'material is 2 compressors': the SAME number, 'Updated: material', one PDF, one lesson")
def _s_fix_two_compressors(c: QACase):
    import tempfile
    from zevbot.gatepass import correct as _C
    smart_on(c, FakeSmart(raw_answer()))
    c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    c.auto_mode = False
    td = tempfile.TemporaryDirectory()
    try:
        c.p.flow.lessons = _C.LessonLog(Path(td.name) / "gatepass_lessons.jsonl", clock=c.clock)
        m = c.type("material is 2 compressors")
        r = one_card(c, m, updated="material") or card_has(caption_of(m), "Compressors: 2")
        if r:
            return r
        passes = c.p.approvals.engine.store.read().get("passes") or {}
        if list(passes) != ["4"]:
            return f"a new number was used: {sorted(passes)!r}"
        rows = c.p.flow.lessons.read()
        if [x["field"] for x in rows] != ["material"] or "Compressors" not in rows[0]["corrected"]:
            return f"lessons {rows!r}"
        return None
    finally:
        td.cleanup()


@smart_scenario("photo_added_after_the_draft", "a photo sent after the draft joins it: the SAME number, 'Updated: photo added', one event")
def _s_add_photo(c: QACase):
    smart_on(c, FakeSmart(raw_answer()))
    c.album([blank("truck"), blank("mulkiya")])
    c.auto_mode = False
    before = c.p.approvals.engine.store.get("4")["sha"]["draft"]
    mk = c.mark()
    c.send_photo(truck("54321", "DUBAI", "C"))       # a photo of the vehicle, soon after the draft
    c.settle()
    m = c._step(mk)
    r = one_card(c, m, updated="photo added")
    if r:
        return r
    passes = c.p.approvals.engine.store.read().get("passes") or {}
    if list(passes) != ["4"]:
        return f"a new number was used: {sorted(passes)!r}"
    if c.p.approvals.engine.store.get("4")["sha"]["draft"] == before:
        return "the engine still holds the old PDF sha"
    return None if len(c.p.flow.store.get(c.model.sender_key(OWNER))["data"]["photos"]) == 3 else "the photo was not attached"


@smart_scenario("correct_vehicle_then_swap_photos", "'vehicle is a flatbed', then 'swap the photos': the same number, one card each")
def _s_vehicle_swap(c: QACase):
    smart_on(c, FakeSmart(raw_answer()))
    c.album([blank("truck"), blank("truck"), blank("mulkiya")])
    c.auto_mode = False
    m = c.type("vehicle is a flatbed")
    r = one_card(c, m, updated="vehicle") or card_has(caption_of(m), "flatbed")
    if r:
        return r
    m = c.type("swap the photos")
    r = one_card(c, m, updated="photos swapped")
    if r:
        return r
    passes = c.p.approvals.engine.store.read().get("passes") or {}
    return None if list(passes) == ["4"] else f"passes {sorted(passes)!r}"


def run_scenario(sc: Scenario) -> tuple[bool, str]:
    case = QACase()
    case.setUp()
    try:
        own = sc.run(case)
        bad = case.universal()
        if own:
            return False, own
        if bad:
            return False, "; ".join(bad[:3])
        return True, ""
    except Exception as e:                               # a crash is a failed scenario, never the end of the run
        import traceback
        return False, f"{type(e).__name__}: {e} @ " + traceback.format_exc(limit=3).splitlines()[-3].strip()
    finally:
        case.doCleanups()
        try:
            case.tearDown()
        except Exception:
            pass


def run_all(only: str = "", smart: bool = False) -> list[tuple[Scenario, bool, str]]:
    """The default run is the smart-read-OFF flow (the fallback config); smart=True runs the draft-first scenarios."""
    out = []
    for sc in (SMART_SCENARIOS if smart else SCENARIOS):
        if only and only not in sc.id and only != sc.group:
            continue
        ok, why = run_scenario(sc)
        out.append((sc, ok, why))
    return out


def main(argv=None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    smart = "smart" in args
    only = next((a for a in args if a != "smart"), "")
    res = run_all(only, smart)
    ok = sum(1 for _, g, _ in res if g)
    groups: dict[str, list[bool]] = {}
    for sc, g, _ in res:
        groups.setdefault(sc.group, []).append(g)
    for sc, g, why in res:
        if not g:
            print(f"FAIL {sc.id}: {why}")
    for gname, vals in groups.items():
        print(f"  {gname:<18} {sum(vals)}/{len(vals)}")
    print(f"gate pass QA{' (smart read ON)' if smart else ''}: {ok}/{len(res)} scenarios passed ({100.0 * ok / max(1, len(res)):.1f}%)")
    return 0 if ok == len(res) else 1


if __name__ == "__main__":
    raise SystemExit(main())
