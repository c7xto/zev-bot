"""Local understanding layer: Ollama (default qwen3.5:4b) reads ONE incoming text and returns structured fields only.

    intent, ref, rev, kind, needs_clarification        (the free-text `question` the model may write is dropped)

It never produces text that reaches a user: replies stay built by existing code. Off unless cfg local_brain.enabled
is true. Any failure (Ollama down, timeout, bad JSON after one retry with another seed, flag off) returns None and
the caller uses today's path (Claude). Never raises, never blocks longer than timeout_s per attempt.
Prompt, schema and validation are the ones from bench/brain/run_trial.py (see bench/brain/RESULTS.md).
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request

from zevbot import profile as P
from zevbot.brain import events

URL = "http://127.0.0.1:11434/api/chat"
WARM_UP_TIMEOUT_S = 60.0
DEFAULTS = {"enabled": False, "model": "qwen3.5:4b", "url": URL, "timeout_s": 6.0, "keep_alive": "10m",
            "num_ctx": 4096, "temperature": 0.2, "seed": 7, "cooldown_s": 120.0}
INTENTS = ("file_request", "dc_status", "gate_pass", "chat", "unclear")
KINDS = ("commented", "fresh", "full", "comment_sheet", "none")

SYSTEM = """You are the intake brain of a document-control WhatsApp bot on a construction site. Messages are short, messy, in English, Arabic or Arabizi (Arabic written in Latin letters, e.g. 3=ayn, 7=ha, 5=kha). Classify the message and return JSON only.

intent:
- file_request: asks to be sent a submittal document AND names which one (a reference).
- dc_status: asks the status / whether a reply came back / what is pending with the consultant.
- gate_pass: asks for a vehicle or truck gate pass / entry permit.
- chat: greeting, thanks, small talk, who-are-you.
- unclear: wants a document or status but gives no reference, or is too vague to act on. Then needs_clarification=true and question is "".
ref: canonical reference the user named. Short form = TYPE-DISCIPLINE-NNNN (number padded to 4 digits, uppercase, hyphens), e.g. "prq mep 9" -> PRQ-MEP-0009. If the user typed a full reference like """ + P.get_str("refs.example_full_ref") + """ keep it in full, normalised. Empty string if none.
rev: revision token only (e.g. "B", "2", "0"), no word "rev". Empty string if none.
kind (what copy is wanted): commented = copy returned with consultant comments; fresh = clean original/as-submitted copy (also the default when a file is requested without saying which copy); full = whole package; comment_sheet = only the comment sheet; none = not a file request.
For non-unclear intents needs_clarification=false and question is "".

Examples:
"pls send mat plb 12 rev A with comments" -> {"intent":"file_request","ref":"MAT-PLB-0012","rev":"A","kind":"commented","needs_clarification":false,"question":""}
"hello there" -> {"intent":"chat","ref":"","rev":"","kind":"none","needs_clarification":false,"question":""}
"send the full package" -> {"intent":"unclear","ref":"","rev":"","kind":"full","needs_clarification":true,"question":""}"""

SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "ref": {"type": "string"}, "rev": {"type": "string"},
        "kind": {"type": "string", "enum": list(KINDS)},
        "needs_clarification": {"type": "boolean"}, "question": {"type": "string"}},
    "required": ["intent", "ref", "rev", "kind", "needs_clarification", "question"]}

_REF_RX = re.compile(r"^[A-Z0-9]{2,6}(?:-[A-Z0-9]{2,8}){1,7}$")


def settings(cfg: dict | None) -> dict:
    v = (cfg or {}).get("local_brain")
    out = dict(DEFAULTS)
    if isinstance(v, dict):
        out.update({k: v[k] for k in DEFAULTS if k in v})
    out["enabled"] = out["enabled"] is True
    return out


VAULT_DEFAULTS = {"enabled": False, "k": 3, "max_chars": 1200, "dir": ""}


def vault_settings(cfg: dict | None) -> dict:
    """cfg["brain"]["vault"]: reference notes from the knowledge vault for the local model. OFF unless enabled is true."""
    v = ((cfg or {}).get("brain") or {}).get("vault") if isinstance((cfg or {}).get("brain"), dict) else None
    out = dict(VAULT_DEFAULTS)
    if isinstance(v, dict):
        out.update({k: v[k] for k in VAULT_DEFAULTS if k in v})
    out["enabled"] = out["enabled"] is True
    out["k"] = int(out["k"]) if isinstance(out["k"], int) and not isinstance(out["k"], bool) and 1 <= out["k"] <= 5 else 3
    out["max_chars"] = out["max_chars"] if isinstance(out["max_chars"], int) and 200 <= out["max_chars"] <= 3000 else 1200
    return out


def valid(p) -> bool:
    """Schema check: every field present with the right type and enum."""
    try:
        return (isinstance(p, dict) and p["intent"] in INTENTS and p["kind"] in KINDS
                and isinstance(p["needs_clarification"], bool) and isinstance(p["ref"], str) and isinstance(p["rev"], str)
                and isinstance(p["question"], str) and len(p["ref"]) <= 60 and len(p["rev"]) <= 12)
    except (KeyError, TypeError):
        return False


def confident(p: dict) -> bool:
    """Field agreement: the fields must tell one consistent story, else the existing path decides."""
    if p["intent"] == "unclear" or p["needs_clarification"]:
        return False
    ref = p["ref"].strip().upper()
    if ref and not _REF_RX.match(ref):
        return False
    if p["intent"] == "file_request":
        return bool(ref) and p["kind"] != "none"
    if p["intent"] in ("gate_pass", "chat"):
        return not ref and p["kind"] == "none"
    return p["kind"] == "none"            # dc_status


def _num(v, kind, default, lo):
    try:
        x = kind(v)
    except (TypeError, ValueError):
        return default
    return x if x >= lo and x == x else default


def _post(url: str, body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:      # localhost Ollama only
        return json.loads(r.read())


class LocalBrain:
    """read(text) -> {"intent","ref","rev","kind","needs_clarification","confident"} | None. `post` is injectable."""

    def __init__(self, cfg: dict | None = None, post=None, log=None, clock=time.monotonic, sleep=time.sleep):
        self.s = settings(cfg)
        self.post = post or _post
        self.log = log or (lambda m: None)
        self.clock = clock
        self.sleep = sleep
        self.calls = self.fallbacks = 0          # exact (under _lock)
        self._lock = threading.Lock()
        self._down_until = 0.0                   # cooldown after a timeout / connection error
        s = self.s                               # bad config values fall back to the defaults, never raise
        self.num_ctx = _num(s["num_ctx"], int, DEFAULTS["num_ctx"], 512)
        self.seed = _num(s["seed"], int, DEFAULTS["seed"], 0)
        self.timeout = _num(s["timeout_s"], float, DEFAULTS["timeout_s"], 0.5)
        self.temperature = _num(s["temperature"], float, DEFAULTS["temperature"], 0.0)
        self.cooldown = _num(s["cooldown_s"], float, DEFAULTS["cooldown_s"], 0.0)
        self.vault = vault_settings(cfg)
        self.recall = None                       # injectable for tests: recall(question, k, vault) -> [note dicts]

    def reference(self, text: str) -> str:
        """Top vault notes for this text as a marked, bounded REFERENCE block (data, not instructions); "" when the
        vault is off, empty, or anything fails. Never raises. The notes only inform; replies, sends and approvals
        stay in code."""
        v = self.vault
        if not v["enabled"] or not (text or "").strip():
            return ""
        try:
            from zevbot.brain import recall as R
            fn = self.recall or R.recall
            notes = fn(text[:500], v["k"], v["dir"] or None)
            return R.reference_block(notes, v["max_chars"])
        except Exception:
            self.log("local_brain: vault lookup failed")
            return ""

    events_path = None                           # set by the pilot (<state>/brain/local_calls.jsonl); None = no event log

    def _record(self, site: str, outcome: str, t0: float, fallback: bool) -> None:
        """One metadata-only line in the event log (never any text). Never raises."""
        try:
            events.record(self.events_path, site, outcome, (self.clock() - t0) * 1000.0, fallback)
        except Exception:
            pass

    def _count(self, name: str) -> None:
        with self._lock:
            setattr(self, name, getattr(self, name) + 1)

    @property
    def enabled(self) -> bool:
        return self.s["enabled"]

    def _body(self, text: str, seed: int, num_predict: int) -> dict:
        s = self.s
        return {"model": s["model"], "stream": False, "think": False, "keep_alive": s["keep_alive"], "format": SCHEMA,
                "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
                "options": {"temperature": self.temperature, "top_p": 0.9, "seed": seed,
                            "num_ctx": self.num_ctx, "num_predict": num_predict}}

    def warm_up(self, timeout_s: float = WARM_UP_TIMEOUT_S) -> bool:
        """Load the model before the first message: ONE request with the same model, num_ctx, keep_alive and think flag
        as a real call (another num_ctx would force a reload), num_predict 1, a long timeout. Not counted, never touches
        the cooldown, never raises. Logs one line without message text."""
        if not self.enabled:
            return False
        t0 = self.clock()
        for k in range(self.WARM_UP_TRIES):
            try:
                self.post(self.s["url"], self._body("hi", self.seed, 1), float(timeout_s))
                break
            except Exception:                    # e.g. Ollama bad_alloc while memory is tight at boot: back off, retry
                if k == self.WARM_UP_TRIES - 1:
                    self.log("local_brain: warm-up failed after 3 tries (up to ~4 min)")
                    self._record("warmup", "unreachable", t0, True)
                    return False
                self.log(f"local_brain: warm-up retry {k + 1}")
                try:
                    self.sleep(self.WARM_UP_BACKOFF_S[k])
                except Exception:
                    self._record("warmup", "unreachable", t0, True)
                    return False
        self.log("local_brain: ready")
        self._record("warmup", "ready", t0, False)
        return True

    def _attempt(self, text: str, seed: int):
        """-> (parsed | None, transport_failed). A transport failure (timeout, Ollama down, HTTP error) is not retried."""
        s = self.s
        try:
            d = self.post(s["url"], self._body(text, seed, 200), self.timeout)
        except Exception:                       # timeout, Ollama down, HTTP error
            return None, True
        try:
            p = json.loads(((d or {}).get("message") or {}).get("content") or "")
        except Exception:
            return None, False
        return (p if valid(p) else None), False

    WARM_UP_TRIES = 3                           # 3 tries of up to 60 s each + waits of 20 s and 40 s: up to ~4 min
    WARM_UP_BACKOFF_S = (20.0, 40.0)

    JSON_TIMEOUT_S = 20.0                       # a material list is a longer answer than an intent (num_predict 700)

    def ask_json(self, prompt: str, schema: dict, num_predict: int = 700, timeout_s: float | None = None,
                 query: str | None = None) -> dict | None:
        """One schema-constrained JSON answer for another reader (the gate pass material / edit parser). None when the
        brain is off, cooling down (after an INTENT call failed), times out, or answers no JSON object. The caller
        validates the content and falls back (Claude, then its own rules). Its own timeout (~20 s); a failure here
        never starts the shared cooldown, so intent routing keeps the local brain. Never raises."""
        if not self.enabled or not (prompt or "").strip():
            return None
        t0 = self.clock()
        if t0 < self._down_until:
            self._record("material", "cooldown", t0, True)
            return None
        self._count("calls")
        s = self.s
        ref = self.reference(query) if query else ""         # looked up by the USER text, never the prompt template
        body = {"model": s["model"], "stream": False, "think": False, "keep_alive": s["keep_alive"], "format": schema,
                "messages": [{"role": "user", "content": ref + prompt[:4000]}],
                "options": {"temperature": self.temperature, "top_p": 0.9, "seed": self.seed,
                            "num_ctx": self.num_ctx, "num_predict": int(num_predict)}}
        try:
            d = self.post(s["url"], body, float(timeout_s or self.JSON_TIMEOUT_S))
        except Exception:                       # timeout, Ollama down: the caller asks Claude; no shared cooldown
            self.log("local_brain: json read failed")
            self._record("material", "timed_out", t0, True)
            self._count("fallbacks")
            return None
        try:
            p = json.loads(((d or {}).get("message") or {}).get("content") or "")
        except Exception:
            p = None
        if not isinstance(p, dict):
            self._record("material", "bad_json", t0, True)
            self._count("fallbacks")
            return None
        self._record("material", "answered", t0, False)
        return p

    def read(self, text: str) -> dict | None:
        if not self.enabled or not (text or "").strip():
            return None
        t0 = self.clock()
        if t0 < self._down_until:               # cooling down after a transport failure: Claude at once
            self._record("router", "cooldown", t0, True)
            return None
        self._count("calls")
        t = text.strip()[:500]
        outcome = "bad_json"
        for k in range(2):                      # retry ONLY an invalid answer, with another seed
            p, down = self._attempt(t, self.seed + k)
            if down:
                self._down_until = self.clock() + self.cooldown
                self.log("local_brain: unreachable, cooling down")
                outcome = "timed_out"
                break
            if p is not None:
                out = {f: p[f] for f in ("intent", "ref", "rev", "kind", "needs_clarification")}   # `question` dropped
                out["ref"] = out["ref"].strip().upper()
                out["confident"] = confident(p)
                self._record("router", "answered", t0, not out["confident"])
                return out
            if k == 0:
                self.log("local_brain: first attempt failed")
        self._record("router", outcome, t0, True)
        self._count("fallbacks")
        return None
