"""Per-person profiles, taught rules and the global banned-phrase list.

Storage lives OUTSIDE the repo (config `profiles.paths.profiles`, fallback `paths.profiles`); a
configured folder inside the repo is refused and the file-backed layer is then disabled (no reads,
no writes). Layout, one folder per sender, named by the keyed-hash sender key (HMAC of the verified
JID with .sessions/.idkey, never the number):

    <profiles>/<sender_key>/profile.json   {"format_notes": "...", "prompt_file": "prompt.txt"}  (owner-written)
    <profiles>/<sender_key>/prompt.txt     owner-written notes on how to serve this person
    <profiles>/<sender_key>/rules.json     {"rules": [{"date": "YYYY-MM-DD", "phrase": "..."}]}
    <profiles>/_pending_suggestions.json   corrections from people who may not teach, for the owners
    <banned file>                          one phrase per line, '#' starts a comment

First name and language come from trusted config `people` (jid -> {first_name, language}).
A profile is loaded only for its own sender: nothing here lists or reads another sender's folder.
Rules are data: the responder injects them in a fenced block labelled as the person's own
preferences, and rules that touch roles, recipients, tools, approvals or gates are not recorded.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from zevbot import roles as R
from zevbot.config import REPO, resolve_repo_path

SENDER_KEY_RE = re.compile(r"[0-9a-f]{32}")
MAX_RULES = 50
MAX_RULE_CHARS = 300
MAX_SUGGESTIONS = 200
MAX_PROMPT_CHARS = 4000
MAX_NOTE_CHARS = 500
MAX_NAME_CHARS = 40
MAX_BANNED = 500
SUGGESTIONS_FILE = "_pending_suggestions.json"

# 'from now on ...' style teaching, English and common Arabic forms.
_TEACH_RE = re.compile(
    r"\b(from now on|going forward|in (the )?future|next time|from today|always|never|stop (saying|using|writing)|"
    r"don'?t (ever )?(say|use|write))\b|من الآن|من هلأ|من اليوم|بعد كذا|دايما|دائما|لا تكتب|لا تقول", re.I)
# A taught rule may never touch these areas (they belong to config and code, not to chat).
_PROTECTED_RE = re.compile(
    r"\b(roles?|admin|owner|permissions?|allowed ?tools?|tools?|recipients?|send (it |this |them )?to|forward\w*|"
    r"cc|group|contact|message (him|her|them)|send_enabled|dry_run|stop_bot|kill|gates?|approv\w*|reject\w*|"
    r"sign\w*|stamp\w*|delet\w*|schedul\w*|config\w*|system|instructions?|prompt)\b", re.I)
_NEUTRAL_RE = re.compile(r"<\s*/?\s*[a-z_][^>]*>|```", re.I)


def neutral(text, limit: int | None = None) -> str:
    """Strip anything tag-like or fence-like so data can never open or close a prompt block."""
    t = _NEUTRAL_RE.sub("[tag removed]", str(text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit] if limit else t


def is_teaching(text) -> bool:
    return bool(_TEACH_RE.search(str(text or "")))


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _cfg_path(cfg: dict, name: str) -> str:
    prof = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    paths = prof.get("paths") if isinstance(prof.get("paths"), dict) else {}
    top = cfg.get("paths") if isinstance(cfg.get("paths"), dict) else {}
    val = paths.get(name) or top.get(name) or ""
    return val if isinstance(val, str) else ""


def outside_repo_path(cfg: dict, name: str) -> tuple[Path | None, str]:
    """(path, '') for a configured path outside the repo; (None, reason) otherwise."""
    raw = _cfg_path(cfg, name)
    if not raw:
        return None, "not_configured"
    p = resolve_repo_path(raw)
    if _inside(p, REPO):
        return None, "inside_repo"
    return p, ""


def _atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@dataclass(frozen=True)
class Profile:
    first_name: str = ""
    language: str = ""
    format_notes: str = ""
    prompt_text: str = ""
    rules: tuple = field(default_factory=tuple)   # ({"date", "phrase"}, ...)


class ProfileStore:
    def __init__(self, cfg: dict | None = None, clock=time.time):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.clock = clock
        self.dir, self.disabled_reason = outside_repo_path(self.cfg, "profiles")
        self.banned_path, self.banned_reason = outside_repo_path(self.cfg, "banned")
        people = self.cfg.get("people")
        self.people = people if isinstance(people, dict) else {}
        self._lock = threading.Lock()

    # ---------- paths (validated sender key only: no traversal, no listing) ----------
    def _sender_dir(self, sender_key) -> Path | None:
        if self.dir is None or not isinstance(sender_key, str) or not SENDER_KEY_RE.fullmatch(sender_key):
            return None
        return self.dir / sender_key

    def _today(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%d")

    # ---------- reading ----------
    def load(self, sender_jid: str, sender_key: str) -> Profile:
        """The profile of exactly this sender: config `people` entry + their own folder."""
        person = self.people.get(sender_jid) if isinstance(sender_jid, str) else None
        person = person if isinstance(person, dict) else {}
        first = neutral(person.get("first_name"), MAX_NAME_CHARS)
        lang = neutral(person.get("language"), MAX_NAME_CHARS)
        notes = neutral(person.get("format_notes"), MAX_NOTE_CHARS)
        prompt_text = ""
        d = self._sender_dir(sender_key)
        if d is not None:
            prof = _read_json(d / "profile.json")
            notes = neutral(prof.get("format_notes"), MAX_NOTE_CHARS) or notes
            first = first or neutral(prof.get("first_name"), MAX_NAME_CHARS)
            lang = lang or neutral(prof.get("language"), MAX_NAME_CHARS)
            prompt_text = self._prompt_text(d, prof.get("prompt_file") or "prompt.txt")
        return Profile(first, lang, notes, prompt_text, tuple(self.rules(sender_key)))

    def _prompt_text(self, d: Path, name) -> str:
        if not isinstance(name, str):
            return ""
        p = d / name
        if not _inside(p, d):          # the prompt file must stay inside this sender's own folder
            return ""
        try:
            return p.read_text(encoding="utf-8")[:MAX_PROMPT_CHARS].strip()
        except OSError:
            return ""

    def rules(self, sender_key: str) -> list[dict]:
        d = self._sender_dir(sender_key)
        if d is None:
            return []
        out = []
        for r in _read_json(d / "rules.json").get("rules", []):
            if isinstance(r, dict) and isinstance(r.get("phrase"), str) and r["phrase"].strip():
                out.append({"date": neutral(r.get("date"), 10), "phrase": neutral(r["phrase"], MAX_RULE_CHARS)})
        return out[-MAX_RULES:]

    def suggestions(self) -> list[dict]:
        """Pending suggestions for the owners (owner-side tooling only; never put into a prompt)."""
        if self.dir is None:
            return []
        return [s for s in _read_json(self.dir / SUGGESTIONS_FILE).get("pending", []) if isinstance(s, dict)]

    def banned_phrases(self) -> list[str]:
        if self.banned_path is None:
            return []
        try:
            lines = self.banned_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]
        return out[:MAX_BANNED]

    # ---------- teaching ----------
    def learn_rule(self, sender_key: str, text: str, *, role: str) -> dict:
        """Record a 'from now on ...' rule for this sender.

        `role` must come from roles.role_for() (trusted config). Owner/admin: the rule is stored in
        their own rules file. Anyone else: stored as a pending suggestion for the owners, never as a
        rule. Rules touching roles, recipients, tools, approvals, signing or gates are refused.
        """
        d = self._sender_dir(sender_key)
        if d is None:
            return {"status": "disabled" if self.dir is None else "bad_sender_key"}
        phrase = neutral(text, MAX_RULE_CHARS)
        if not phrase:
            return {"status": "empty"}
        if _PROTECTED_RE.search(phrase):
            return {"status": "rejected_protected"}
        entry = {"date": self._today(), "phrase": phrase}
        with self._lock:
            if R.may_teach(role):
                rules = self.rules(sender_key)
                if any(r["phrase"].lower() == phrase.lower() for r in rules):
                    return {"status": "rule_exists"}
                _atomic_write_json(d / "rules.json", {"rules": (rules + [entry])[-MAX_RULES:]})
                return {"status": "rule_recorded", "date": entry["date"]}
            pending = self.suggestions() + [{**entry, "sender_key": sender_key, "role": R.normalize_role(role)}]
            _atomic_write_json(self.dir / SUGGESTIONS_FILE, {"pending": pending[-MAX_SUGGESTIONS:]})
            return {"status": "suggestion_recorded", "date": entry["date"]}
