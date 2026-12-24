"""Shared offline setup for the gate pass flow v2 tests (no tests in this module).

Stub bridge in live-send mode (every outbox gate runs, every POST is recorded), synthetic registry / cards / OCR,
dummy signatures and stamp, the REAL approvals hook (no injected interceptor), a recording model stub that must
never see a gate pass message. Test mode by default: the owner is the requester AND plays CM and RE.
"""
from __future__ import annotations

import re
from pathlib import Path

from zevbot.pilot import Pilot
from zevbot.responder import Answer
from tests.zevbot.helpers import OWNER, SECOND, event
from tests.zevbot.test_media_support import MediaCase
from tests.fixtures.approvals_synthetic import make_image
from tests.fixtures.gatepass_synthetic import TODAY, GatepassEnv, truck_photo

CM = "000000000003@s.whatsapp.net"
RE = "000000000004@s.whatsapp.net"


class ModelStub:
    """Plays the model for non gate pass messages. Records every call."""

    def __init__(self, state, reply="Synthetic answer."):
        self.state, self.reply, self.calls = state, reply, []

    def sender_key(self, jid: str) -> str:
        return self.state.hid("dc-topic:" + jid)

    def answer(self, sender_jid, text, attachments=None):
        self.calls.append((sender_jid, text))
        return Answer("ok", self.reply)


class JsonStub:
    """Plays zevbot.llm.JsonCall: returns canned dicts, records prompts."""

    def __init__(self, answer=None):
        self.answer, self.prompts = answer, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.answer(prompt) if callable(self.answer) else self.answer


_DRAFT_NAME = re.compile(r"^Gate Pass (\S+) - .*Draft\.pdf$")


class FlowCase(MediaCase):
    mode = "test"
    number_start = 4
    material_grace = 0       # seconds the 'What material?' after photos only is held (production 30; 0 = asked at once)

    def setUp(self):
        super().setUp()
        self.gp = GatepassEnv(expired_policy="warn", number_prefix="TEST-", number_start=self.number_start)
        self.addCleanup(self.gp.close)
        self.sigs = self.tmp / "secure_sigs"
        make_image(self.sigs / "cm_dummy.png", "DUMMY CM")
        make_image(self.sigs / "re_dummy.png", "DUMMY RE", (160, 20, 40, 255))
        make_image(self.sigs / "stamp_dummy.png", "DUMMY STAMP", (10, 120, 10, 255))
        if self.mode == "test":
            people, roles, cm, re_ = [OWNER, SECOND], {OWNER: "owner", SECOND: "site"}, OWNER, OWNER
        else:
            people = [OWNER, SECOND, CM, RE]
            roles, cm, re_ = {OWNER: "owner", SECOND: "site", CM: "approver", RE: "approver"}, CM, RE
        self.cfg = self.mcfg(
            live=True, media={"gatepass_material_grace_s": self.material_grace}, allowed_senders=people, allowed_recipients=people, roles=roles,
            rate_limit={"max": 200, "window_s": 60, "per_recipient_max": 200}, daily_cap=1000,
            files={"approver": {"recipients": list(people)}},
            gatepass=self.gp.cfg["gatepass"], codes={"enabled": True},
            router={"log_path": str(self.tmp / "router.jsonl")},
            approvals={"enabled": True, "store_dir": str(self.tmp / "approvals"), "signatures_dir": str(self.sigs),
                       "stamp_image": "stamp_dummy.png", "mode": self.mode, "cm_jid": cm, "re_jid": re_,
                       "approvers": {"cm": {"name": "CM Test", "first_name_ar": "سامر", "signature_file": "cm_dummy.png"},
                                     "re": {"name": "RE Test", "first_name_ar": "خالد", "signature_file": "re_dummy.png"}},
                       "owners": [OWNER, SECOND]})
        self.svc = self.make_service()
        self.model = ModelStub(self.state)
        self.llm = JsonStub()
        self.p = self.make_pilot()
        self._photo = 0
        self.auto_mode = True                             # the gate pass is a MODE (/gp): started silently per sender

    def make_service(self):
        from zevbot.gatepass.service import GatepassService
        return GatepassService(self.cfg, ocr_engine=self.gp.ocr, today=lambda: TODAY, clock=self.clock)

    def make_pilot(self, jobs=None) -> Pilot:
        p = Pilot(self.cfg, self.state, self.outbox(self.cfg), self.model, clock=self.clock, stop_file=self.stop_file,
                  log=lambda m: None, jobs=jobs or self.jobstore(), messages_db=self.tmp / "no_messages.db",
                  llm=self.llm, gatepass_service=self.svc, codes_source=getattr(self, "codes_source", None))
        self.addCleanup(p.close)
        return p

    # ---------- the gate pass mode ----------
    def ensure_mode(self, who=OWNER):
        """Open the sender's gate pass mode (/gp) without the card showing in the transcript, when it is not open.
        Tests that exercise the mode itself set auto_mode False and send /gp themselves."""
        if not self.auto_mode or self.p.flow is None or not self.p._gatepass_role((self.cfg.get("roles") or {}).get(who)):
            return
        skey = self.model.sender_key(who)
        if self.p.flow.mode_open(skey):
            return
        before = len(self.mstub.sends)
        self.clock.t += 1
        self.p.intake(event(chat=who, mid=f"M{who[-6:-4]}{self.clock.t:.0f}", content="/gp", ts=self.clock.t - 120))   # sent BEFORE any event of the test
        self.p.run_ready()
        del self.mstub.sends[before:]

    # ---------- input ----------
    def photo(self, who=OWNER, plate_text="90001", size=None, caption="", run=True, plate_conf=0.97):
        self.ensure_mode(who)
        self._photo += 1
        mid = f"P{self._photo}"
        path = self.tmp / "src" / f"truck{self._photo}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        truck_photo(path, size or (1200 - 40 * self._photo, 900 - 30 * self._photo), sharp=True, seed=self._photo)
        if plate_text:
            self.gp.ocr.register(path, [(plate_text, plate_conf)])
        self.mstub.add(mid, who, path.read_bytes(), "image/jpeg", "image", f"image_{self._photo}.jpg")
        res = self.p.intake(event(chat=who, mid=mid, media="image", content=caption, ts=self.clock.t - 1))
        self.clock.t += 1
        if run:
            self.settle()
        return res

    def pdf(self, data, who=OWNER, caption="", run=True):
        self.ensure_mode(who)
        self._photo += 1
        mid = f"D{self._photo}"
        self.mstub.add(mid, who, data, "application/pdf", "document", f"{mid}.pdf")
        res = self.p.intake(event(chat=who, mid=mid, media="document", content=caption, ts=self.clock.t - 1))
        self.clock.t += 1
        if run:
            self.settle()
        return res

    def say(self, text, who=OWNER, mid=None, ts=None, step=2):
        if text.strip().lower() not in ("/gp", "/cancel"):
            self.ensure_mode(who)
        self.clock.t += step
        self._photo += 1
        res = self.p.intake(event(chat=who, mid=mid or f"T{self._photo}", content=text,
                                  ts=self.clock.t - 1 if ts is None else ts))
        self.p.run_ready()
        return res

    def settle(self):
        """The gate pass album batch (3 s, 9 s after a photo without a caption) closes; run what is ready."""
        self.clock.t += 10
        return self.p.run_ready()

    # ---------- output ----------
    def sends(self, start=0):
        return [s["body"] for s in self.mstub.sends[start:]]

    def transcript(self, who=OWNER, start=0, full=False):
        """What the phone shows: ('[file name]' or '') + the text / caption, in order. The requester's draft
        'Gate Pass TEST-4 - <plate> - Draft.pdf' is shortened to 'TEST-4.pdf' unless full=True (the exact names
        are checked in test_e2e_gatepass / test_release_captions)."""
        def name(b):
            n = Path(b["media_path"]).name if b.get("media_path") else ""
            m = None if full else _DRAFT_NAME.match(n)
            return f"{m.group(1)}.pdf" if m else n
        return [(name(b), b["message"]) for b in self.sends(start) if b["recipient"] == who]

    def texts(self, who=OWNER, start=0):
        return [m for f, m in self.transcript(who, start) if not f]

    def mark(self):
        return len(self.mstub.sends)

    def rec(self, n):
        return self.p.approvals.engine.store.get(str(n))

    def router_log(self):
        import json
        p = self.tmp / "router.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []
