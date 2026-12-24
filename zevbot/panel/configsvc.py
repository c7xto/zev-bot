"""The one validated layer that reads and writes config.local.json for the panel.

Every write: load fresh -> apply one change -> validate the whole document -> timestamped backup of
the current file (last KEEP_BACKUPS kept, outside Git) -> atomic replace (temp + os.replace) ->
append one audit line. Audit lines never hold a full phone number (mask_id, last 4 digits), and any
digit run long enough to be a number is masked again before it is written.

`roles`, `people`, `allowed_senders` and `allowed_recipients` are kept consistent:
  enabled person  -> roles[jid], people[jid], in allowed_senders and allowed_recipients
  disabled person -> roles[jid] and people[jid] (disabled: true) kept, removed from both allowlists
  removed person  -> gone from all four
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from zevbot import roles as R
from zevbot.config import DEFAULTS, DM_SUFFIX, mask_id
from zevbot.panel import settingsdef as SD
from zevbot.replymodes import COMMANDS_ONLY, MODES as REPLY_MODES, NORMAL, SILENT

KEEP_BACKUPS = 20
MAX_NAME = 40
LANGUAGES = ("English", "Arabic", "Hindi", "Urdu", "Malayalam", "Tamil", "Bengali", "Tagalog")
DM_RE = re.compile(r"^(\d{8,15})@s\.whatsapp\.net$")
LONG_DIGITS = re.compile(r"\d{5,}")
CONFIRM_APPROVER = "CHANGE"
CONFIRM_LIVE = "LIVE"
CONFIRM_SEND = "SEND"
# roles a person added from the panel may get (group_readonly is for group ids, not people)
PERSON_ROLES = tuple(sorted(R.ROLES - {R.GROUP_READONLY}))


class ConfigError(ValueError):
    """A refused change. The message is safe to show: it never contains a number from the file."""


def scrub(text) -> str:
    """Mask every digit run of 5+ to its last 4 digits (defence in depth for audit/log text)."""
    return LONG_DIGITS.sub(lambda m: "***" + m.group(0)[-4:], str(text))


def normalize_phone(raw) -> str:
    """Typed number -> WhatsApp DM id '<digits>@s.whatsapp.net'. Raises ConfigError.

    UAE: '+971 50 123 4567', '00971501234567', '971501234567', '050 123 4567', '50 123 4567'
    all become 971501234567 (mobile numbers only: 9715 + 8 digits). Other countries must start with
    '+' or '00' and have 8-15 digits. A full id '<digits>@s.whatsapp.net' is accepted as is.
    """
    s = str(raw or "").strip()
    m = DM_RE.match(s)
    if m:
        s = "+" + m.group(1)
    if not s:
        raise ConfigError("Enter a phone number.")
    if re.search(r"[^\d+\s\-().]", s) or s.count("+") > 1 or ("+" in s and not s.startswith("+")):
        raise ConfigError("The phone number may only contain digits, spaces, dashes and a leading +.")
    intl = s.startswith("+")
    d = re.sub(r"\D", "", s)
    if d.startswith("00"):
        d, intl = d[2:], True
    if not intl:
        if re.fullmatch(r"05\d{8}", d):
            d = "971" + d[1:]
        elif re.fullmatch(r"5\d{8}", d):
            d = "971" + d
        elif not d.startswith("971"):
            raise ConfigError("Numbers outside the UAE must start with + and the country code.")
    if d.startswith("971"):
        if not re.fullmatch(r"9715\d{8}", d):
            raise ConfigError("A UAE WhatsApp number must be a mobile number: +971 5X XXX XXXX.")
    elif not re.fullmatch(r"[1-9]\d{7,14}", d):
        raise ConfigError("The phone number must have 8 to 15 digits after the country code.")
    return d + DM_SUFFIX


def initials(name) -> str:
    parts = re.findall(r"[^\W\d_]", "".join(w[:1] for w in str(name or "").split()), re.UNICODE)
    return ("".join(parts[:2]) or "?").upper()


def card_label(name, jid: str) -> str:
    """How the panel shows a contact: initials plus the last 3 digits ('MK ...567'). Never the number."""
    digits = re.sub(r"\D", "", jid.split("@", 1)[0])
    return f"{initials(name)} •••{digits[-3:]}"


def _clean_name(name) -> str:
    n = re.sub(r"[\x00-\x1f<>\"`]", "", str(name or "")).strip()
    n = re.sub(r"\s+", " ", n)
    if not n:
        raise ConfigError("Enter a first name.")
    if len(n) > MAX_NAME:
        raise ConfigError(f"The name is longer than {MAX_NAME} characters.")
    return n


def _clean_language(lang) -> str:
    lang = str(lang or "English").strip()
    if lang not in LANGUAGES:
        raise ConfigError("Pick a language from the list.")
    return lang


def _clean_role(role) -> str:
    if not isinstance(role, str) or role not in PERSON_ROLES:
        raise ConfigError("Pick a role from the list.")
    return role


def _int_in(value, lo, hi, label) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{label} must be a whole number.") from None
    if isinstance(value, bool) or not lo <= v <= hi or str(value).strip() not in (str(v), f"{v}.0"):
        raise ConfigError(f"{label} must be between {lo} and {hi}.")
    return v


def approver_jids(cfg: dict) -> set:
    """Contacts whose answers ARE the approvals: the configured CM and RE, and anyone with the approver role."""
    ap = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
    out = {j for j in (ap.get("cm_jid"), ap.get("re_jid")) if isinstance(j, str) and j}
    roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
    return out | {j for j, r in roles.items() if r == R.APPROVER and isinstance(j, str)}


APPROVER_LISTS = ("approvals.owners", "approvals.approvers.cm.jids", "approvals.approvers.re.jids")
RIGHTS_LISTS = (*APPROVER_LISTS, "files.approver.recipients")      # besides senders, recipients and roles


def _rights_lists(cfg: dict) -> list[list]:
    return [v for v in (SD.get_path(cfg, p) for p in RIGHTS_LISTS) if isinstance(v, list)]


def _drop_rights(cfg: dict, jid: str, paths=RIGHTS_LISTS) -> None:
    for path in paths:
        lst = SD.get_path(cfg, path)
        if isinstance(lst, list) and jid in lst:
            lst[:] = [j for j in lst if j != jid]
            if not lst and path.endswith(".jids"):
                SD.get_path(cfg, path[:-len(".jids")]).clear()     # the name and signature were that person's


def _is_active_approver(cfg: dict, jid: str) -> bool:
    ap = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
    return jid in (ap.get("cm_jid"), ap.get("re_jid"))


def _clear_reply_mode(cfg: dict, jid) -> None:
    rm = cfg.get("reply_modes")
    if isinstance(rm, dict) and jid in rm:
        rm.pop(jid, None)
        if not rm:
            cfg.pop("reply_modes", None)


def undo_confirm_words(cur: dict, new: dict) -> list[str]:
    """Confirmation words an undo needs because it would turn something guarded ON (the same words the page asks for)."""
    words = []
    g = lambda c, p: SD.get_path(c, p)  # noqa: E731
    if g(new, "codes.enabled") is True and g(cur, "codes.enabled") is not True:
        words.append("CODES")
    if (new.get("SEND_ENABLED") is True and cur.get("SEND_ENABLED") is not True) or \
            (new.get("DRY_RUN") is False and cur.get("DRY_RUN") is not False):
        words.append(CONFIRM_SEND)
    if g(new, "approvals.mode") == "live" and g(cur, "approvals.mode") != "live":
        words.append(CONFIRM_LIVE)
    if g(new, "brain.vault.mask_freemail") is False and g(cur, "brain.vault.mask_freemail") is not False:
        words.append("FREEMAIL")
    if any(g(new, f"approvals.{k}") != g(cur, f"approvals.{k}") for k in ("cm_jid", "re_jid")):
        words.append(CONFIRM_APPROVER)
    return words


def validate(cfg: dict) -> None:
    """Schema check of the keys the panel manages (and the ones the bot relies on). Raises ConfigError."""
    if not isinstance(cfg, dict):
        raise ConfigError("The config is not a JSON object.")
    for key in ("allowed_senders", "allowed_recipients"):
        v = cfg.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and DM_RE.match(x) for x in v):
            raise ConfigError(f"{key} must be a list of WhatsApp ids.")
        if len(set(v)) != len(v):
            raise ConfigError(f"{key} has a duplicate entry.")
    roles = cfg.get("roles", {})
    if not isinstance(roles, dict):
        raise ConfigError("roles must be an object.")
    for jid, role in roles.items():
        if jid.startswith("_"):
            continue
        if not isinstance(role, str) or role not in R.ROLES:
            raise ConfigError(f"Unknown role for {mask_id(jid)}.")
    people = cfg.get("people", {})
    if not isinstance(people, dict) or not all(isinstance(p, dict) for k, p in people.items()
                                               if not k.startswith("_")):
        raise ConfigError("people must be an object of objects.")
    rm = cfg.get("reply_modes", {})
    if not isinstance(rm, dict):
        raise ConfigError("reply_modes must be an object.")
    approvers = approver_jids(cfg)
    for jid, mode in rm.items():
        if jid.startswith("_"):
            continue
        if not DM_RE.match(jid) or mode not in REPLY_MODES:
            raise ConfigError("reply_modes must map WhatsApp ids to normal, silent or commands_only.")
        if mode != NORMAL and jid in approvers:
            raise ConfigError("A CM or RE (approver) must keep getting replies: their reply mode must be normal.")
    if R.normalize_role(cfg.get("default_role", "viewer")) in R.PRIVILEGED:
        raise ConfigError("The default role can never be owner or admin.")
    for key in ("SEND_ENABLED", "DRY_RUN"):
        if key in cfg and not isinstance(cfg[key], bool):
            raise ConfigError(f"{key} must be true or false.")
    rl = cfg.get("rate_limit", {"max": 5, "window_s": 60})
    if not isinstance(rl, dict):
        raise ConfigError("rate_limit must be an object.")
    _int_in(rl.get("max", 5), 1, 100, "Rate limit (messages)")
    _int_in(rl.get("window_s", 60), 1, 86400, "Rate limit window (seconds)")
    if "per_recipient_max" in rl:
        _int_in(rl["per_recipient_max"], 1, 100, "Rate limit per person (messages)")
    if "per_recipient_window_s" in rl:
        _int_in(rl["per_recipient_window_s"], 1, 86400, "Rate limit per person window (seconds)")
    _int_in(cfg.get("daily_cap", 100), 1, 10000, "Daily cap")
    ap = cfg.get("approvals")
    if ap is not None:
        if not isinstance(ap, dict):
            raise ConfigError("approvals must be an object.")
        if ap.get("mode", "test") not in ("test", "live"):
            raise ConfigError("Approvals mode must be test or live.")
        for k in ("cm_jid", "re_jid"):
            if ap.get(k) and not DM_RE.match(str(ap[k])):
                raise ConfigError(f"approvals {k} must be a WhatsApp id.")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=path.suffix or ".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class AuditLog:
    """Append-only JSON lines, numbers masked. Lives in the panel state folder (outside Git)."""

    def __init__(self, path: Path, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.Lock()

    def write(self, who: str, action: str, detail: str = "") -> None:
        rec = {"ts": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="seconds"),
               "who": scrub(who), "action": scrub(action), "detail": scrub(detail)}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def read(self, limit: int = 500) -> list[dict]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for ln in reversed(lines[-limit:]):
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append({k: scrub(rec.get(k, "")) for k in ("ts", "who", "action", "detail")})
        return out


class ConfigService:
    def __init__(self, config_path: Path | str, state_dir: Path | str, clock=time.time):
        self.path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.backups = self.state_dir / "backups"
        self.audit = AuditLog(self.state_dir / "audit.jsonl", clock)
        self.clock = clock
        self._lock = threading.RLock()
        self._idkey = secrets.token_bytes(32)   # opaque person ids for the browser (per process)

    # ---------- read ----------
    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ConfigError(f"Config file {self.path.name} not found.") from None
        except (OSError, ValueError):
            raise ConfigError(f"Config file {self.path.name} could not be read as JSON.") from None
        if not isinstance(data, dict):
            raise ConfigError("The config is not a JSON object.")
        return data

    def pid(self, jid: str) -> str:
        """Opaque id for a person: the browser never needs or sends a number to name someone."""
        return hmac.new(self._idkey, jid.encode(), hashlib.sha256).hexdigest()[:16]

    def jid_for(self, cfg: dict, pid) -> str:
        for jid in self._person_jids(cfg):
            if hmac.compare_digest(self.pid(jid), str(pid or "")):
                return jid
        raise ConfigError("That person is no longer in the config. Reload the page.")

    @staticmethod
    def _person_jids(cfg: dict) -> list[str]:
        roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
        people = cfg.get("people") if isinstance(cfg.get("people"), dict) else {}
        seen = []
        for jid in list(roles) + list(people) + list(cfg.get("allowed_senders") or []):
            if isinstance(jid, str) and DM_RE.match(jid) and jid not in seen:
                seen.append(jid)
        return seen

    def people(self, cfg: dict | None = None) -> list[dict]:
        cfg = cfg if cfg is not None else self.load()
        roles = cfg.get("roles") if isinstance(cfg.get("roles"), dict) else {}
        people = cfg.get("people") if isinstance(cfg.get("people"), dict) else {}
        senders = set(cfg.get("allowed_senders") or [])
        recips = set(cfg.get("allowed_recipients") or [])
        out = []
        for jid in self._person_jids(cfg):
            p = people.get(jid) if isinstance(people.get(jid), dict) else {}
            out.append({"id": self.pid(jid), "name": str(p.get("first_name") or ""),
                        "language": str(p.get("language") or ""), "role": R.role_for(jid, cfg),
                        "masked": mask_id(jid), "card": card_label(p.get("first_name"), jid),
                        "reply_mode": (cfg.get("reply_modes") or {}).get(jid, NORMAL)
                        if isinstance(cfg.get("reply_modes"), dict) and (cfg.get("reply_modes") or {}).get(jid) in REPLY_MODES
                        else NORMAL,
                        "disabled": bool(p.get("disabled")),
                        "can_message": jid in senders, "receives": jid in recips,
                        "cm_and_re": (cfg.get("approvals") or {}).get("cm_jid") == jid
                        == (cfg.get("approvals") or {}).get("re_jid")})
        return out

    def reveal(self, pid, who: str) -> str:
        cfg = self.load()
        jid = self.jid_for(cfg, pid)
        self.audit.write(who, "number revealed", mask_id(jid))
        return "+" + jid.split("@", 1)[0]

    # ---------- write ----------
    def _commit(self, new: dict, who: str, action: str, detail: str) -> None:
        validate(new)
        text = json.dumps(new, ensure_ascii=False, indent=2) + "\n"
        try:
            before = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            before = {}
        name = self._backup()
        _atomic_write_text(self.path, text)
        self.audit.write(who, action, detail)
        if name:                                   # one-click undo: the file as it was just before this change
            keys = sorted(k for k in set(before) | set(new) if before.get(k) != new.get(k))
            self._remember_undo(name, action, detail, keys)

    def _backup(self) -> str | None:
        if not self.path.exists():
            return None
        self.backups.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y%m%d-%H%M%S")
        name = f"config-{stamp}-{time.time_ns() % 1_000_000_000:09d}.json"
        _atomic_write_text(self.backups / name, self.path.read_text(encoding="utf-8"))
        old = sorted(self.backups.glob("config-*.json"))
        for p in old[:-KEEP_BACKUPS]:
            try:
                p.unlink()
            except OSError:
                pass
        return name

    @staticmethod
    def _lists(cfg: dict) -> tuple[list, list, dict, dict]:
        for k in ("allowed_senders", "allowed_recipients"):
            if not isinstance(cfg.get(k), list):
                cfg[k] = []
        for k in ("roles", "people"):
            if not isinstance(cfg.get(k), dict):
                cfg[k] = {}
        return cfg["allowed_senders"], cfg["allowed_recipients"], cfg["roles"], cfg["people"]

    @staticmethod
    def _enabled_owners(cfg: dict) -> list[str]:
        people = cfg.get("people") if isinstance(cfg.get("people"), dict) else {}
        return [j for j, r in (cfg.get("roles") or {}).items()
                if r in R.PRIVILEGED and not (isinstance(people.get(j), dict) and people[j].get("disabled"))]

    def _guard_last_owner(self, cfg: dict, jid: str) -> None:
        if self._enabled_owners(cfg) == [jid]:
            raise ConfigError("This is the last active owner. Add another owner first.")

    @staticmethod
    def _guard_in_use(cfg: dict, jid: str) -> None:
        if _is_active_approver(cfg, jid):
            raise ConfigError("This number is set as an approver (CM or RE). Change the approver first.")
        if jid == cfg.get("bot_account_jid"):
            raise ConfigError("This is the bot's own WhatsApp number.")

    def add_person(self, name, number, role, language, who: str) -> str:
        name, role, language = _clean_name(name), _clean_role(role), _clean_language(language)
        jid = normalize_phone(number)
        with self._lock:
            cfg = self.load()
            if jid == cfg.get("bot_account_jid"):
                raise ConfigError("This is the bot's own WhatsApp number.")
            senders, recips, roles, people = self._lists(cfg)
            if jid in self._person_jids(cfg):
                raise ConfigError("This number is already in the list.")
            if not _is_active_approver(cfg, jid):
                _drop_rights(cfg, jid)             # a new person never inherits what an old number was given
            roles[jid] = role
            people[jid] = {"first_name": name, "language": language}
            senders.append(jid)
            recips.append(jid)
            self._commit(cfg, who, "person added", f"{name} {mask_id(jid)} role={role} language={language}")
        return self.pid(jid)

    def edit_person(self, pid, name, number, role, language, who: str, confirm=None) -> str:
        name, role = _clean_name(name), _clean_role(role)
        language = _clean_language(language) if language else ""      # not chosen: the stored one stays as it is
        with self._lock:
            cfg = self.load()
            old = self.jid_for(cfg, pid)
            new = normalize_phone(number) if str(number or "").strip() else old
            senders, recips, roles, people = self._lists(cfg)
            prev_role = roles.get(old)
            if role not in R.PRIVILEGED and prev_role in R.PRIVILEGED:
                self._guard_last_owner(cfg, old)
            approving = (*R.PRIVILEGED, R.APPROVER)
            demoted = prev_role in approving and role not in approving
            if demoted:
                self._guard_in_use(cfg, old)
            changes = []
            if new != old:
                if new in self._person_jids(cfg):
                    raise ConfigError("The new number is already in the list.")
                ap = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
                both = ap.get("cm_jid") == old == ap.get("re_jid")     # one person is CM and RE: both roles move
                if new == cfg.get("bot_account_jid"):
                    raise ConfigError("This is the bot's own WhatsApp number.")
                if both and confirm != CONFIRM_APPROVER:
                    raise ConfigError(f"Type {CONFIRM_APPROVER} to confirm the approver change.")
                if not both:
                    self._guard_in_use(cfg, old)
                if not _is_active_approver(cfg, new):
                    _drop_rights(cfg, new)
                for lst in (senders, recips):
                    if old in lst:
                        lst[lst.index(old)] = new
                for lst in _rights_lists(cfg):
                    lst[:] = list(dict.fromkeys(new if j == old else j for j in lst))
                if both:                     # name and signature stay; the lists moved above
                    ap["cm_jid"] = ap["re_jid"] = new
                    changes.append("CM and RE moved")
                roles.pop(old, None)
                people[new] = people.pop(old, {}) if isinstance(people.get(old), dict) else {}
                if cfg.get("owner_jid") == old:
                    cfg["owner_jid"] = new
                changes.append(f"number {mask_id(old)} -> {mask_id(new)}")
            roles[new] = role
            if demoted:
                _drop_rights(cfg, new, APPROVER_LISTS)          # file cards may go to people who are not admins
            if prev_role in R.PRIVILEGED and role not in R.PRIVILEGED:
                _drop_rights(cfg, new, ("approvals.owners",))
                if cfg.get("owner_jid") == new:
                    cfg["owner_jid"] = next(iter(self._enabled_owners(cfg)), "")
            p = people.setdefault(new, {})
            if p.get("first_name") != name:
                changes.append(f"name {p.get('first_name') or '-'} -> {name}")
            if language and p.get("language") != language:
                changes.append(f"language -> {language}")
            if prev_role != role:
                changes.append(f"role {prev_role or '-'} -> {role}")
            p["first_name"] = name
            if language:
                p["language"] = language
            if new != old:                          # the mode follows the person to the new number (move, then tidy)
                rm = cfg.get("reply_modes") if isinstance(cfg.get("reply_modes"), dict) else {}
                if old in rm:
                    rm[new] = rm.pop(old)
                if not rm:
                    cfg.pop("reply_modes", None)
            if new in approver_jids(cfg):
                _clear_reply_mode(cfg, new)
            self._commit(cfg, who, "person changed", f"{name} {mask_id(new)}: " + ("; ".join(changes) or "no change"))
        return self.pid(new)

    def set_disabled(self, pid, disabled: bool, who: str) -> None:
        with self._lock:
            cfg = self.load()
            jid = self.jid_for(cfg, pid)
            senders, recips, roles, people = self._lists(cfg)
            if disabled:
                if roles.get(jid) in R.PRIVILEGED:
                    self._guard_last_owner(cfg, jid)
                self._guard_in_use(cfg, jid)
            p = people.setdefault(jid, {})
            if disabled:
                p["disabled"] = True
                for lst in (senders, recips):
                    while jid in lst:
                        lst.remove(jid)
            else:
                p.pop("disabled", None)
                if jid not in senders:
                    senders.append(jid)
                if jid not in recips:
                    recips.append(jid)
            self._commit(cfg, who, "person disabled" if disabled else "person enabled",
                         f"{p.get('first_name') or '-'} {mask_id(jid)}")

    def remove_person(self, pid, who: str) -> None:
        with self._lock:
            cfg = self.load()
            jid = self.jid_for(cfg, pid)
            senders, recips, roles, people = self._lists(cfg)
            if roles.get(jid) in R.PRIVILEGED:
                self._guard_last_owner(cfg, jid)
            self._guard_in_use(cfg, jid)
            name = (people.get(jid) or {}).get("first_name") if isinstance(people.get(jid), dict) else ""
            roles.pop(jid, None)
            people.pop(jid, None)
            _clear_reply_mode(cfg, jid)
            _drop_rights(cfg, jid)
            for lst in (senders, recips):
                while jid in lst:
                    lst.remove(jid)
            if cfg.get("owner_jid") == jid:
                cfg["owner_jid"] = next(iter(self._enabled_owners(cfg)), "")
            self._commit(cfg, who, "person removed", f"{name or '-'} {mask_id(jid)}")

    def set_reply_mode(self, pid, mode, who: str) -> None:
        """normal | silent | commands_only for one contact. A contact set as CM or RE keeps replying (their answers are
        how approvals work), so they cannot be silenced from here."""
        if mode not in REPLY_MODES:
            raise ConfigError("Pick normal, silent or commands only.")
        with self._lock:
            cfg = self.load()
            jid = self.jid_for(cfg, pid)
            if mode != NORMAL:
                if jid in approver_jids(cfg) or R.role_for(jid, cfg) == R.APPROVER:
                    raise ConfigError("This contact is an approver (CM or RE). They must keep getting replies.")
            rm = cfg.get("reply_modes") if isinstance(cfg.get("reply_modes"), dict) else {}
            old = rm.get(jid, NORMAL)
            if mode == NORMAL:
                rm.pop(jid, None)
            else:
                rm[jid] = mode
            if rm:
                cfg["reply_modes"] = rm
            else:
                cfg.pop("reply_modes", None)
            p = (cfg.get("people") or {}).get(jid) if isinstance(cfg.get("people"), dict) else None
            self._commit(cfg, who, "reply mode changed",
                         f"{card_label((p or {}).get('first_name'), jid)}: {old} -> {mode}")

    # ---------- control board: every setting, undo ----------
    def _undo_path(self) -> Path:
        return self.state_dir / "undo.json"

    def _remember_undo(self, backup: str, action: str, detail: str, keys=()) -> None:
        rec = {"backup": backup, "keys": list(keys), "action": scrub(action), "detail": scrub(detail)[:200],
               "ts": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="seconds")}
        try:
            _atomic_write_text(self._undo_path(), json.dumps(rec))
        except OSError:
            pass

    def undo_info(self) -> dict:
        try:
            rec = json.loads(self._undo_path().read_text(encoding="utf-8"))
            ok = isinstance(rec, dict) and (self.backups / str(rec.get("backup", ""))).is_file() \
                and re.fullmatch(r"config-[\w\-]+\.json", str(rec.get("backup")))
        except (OSError, ValueError):
            return {"available": False}
        if not ok:
            return {"available": False}
        need = []
        try:
            _r, new, cur = self._undo_target()
            need = undo_confirm_words(cur, new)
        except (ConfigError, OSError, ValueError):
            pass
        return {"available": True, "id": str(rec.get("backup")), "keys": list(rec.get("keys") or []),
                "action": str(rec.get("action", "")), "detail": str(rec.get("detail", "")),
                "ts": str(rec.get("ts", "")), "needs": need}

    def _undo_target(self) -> tuple[dict, dict, dict]:
        """(record, the config an undo would write, the current config). Only the top-level keys the last change touched
        go back; anything edited by hand since (other keys) is kept."""
        rec = json.loads(self._undo_path().read_text(encoding="utf-8"))
        try:
            old = json.loads((self.backups / rec["backup"]).read_text(encoding="utf-8"))
        except (OSError, ValueError, KeyError):
            raise ConfigError("The backup could not be read.") from None
        cur = self.load()
        keys = rec.get("keys")
        if not isinstance(keys, list):
            return rec, old, cur
        new = copy.deepcopy(cur)
        for k in keys:
            if k in old:
                new[k] = old[k]
            else:
                new.pop(k, None)
        return rec, new, cur

    def undo(self, who: str, confirm=None, expect=None) -> str:
        """Put back what the last change touched. The current file is backed up first, so pressing undo again redoes it.
        If the undo would turn on something guarded (codes, real sending, live approvals, a different approver) the
        same confirmation word as turning it on is needed. `expect` (the id a change returned) makes the undo refuse when
        a different change has happened since, so a toast can never revert someone else's change. Returns what was undone."""
        with self._lock:
            info = self.undo_info()
            if not info["available"]:
                raise ConfigError("There is nothing to undo.")
            if expect is not None and str(expect) != info["id"]:
                raise ConfigError("Something else was changed after that, so Undo would revert a different change. "
                                  "Nothing was changed. Reload the page; the Control board has the Undo for the latest change.")
            _rec, new, cur = self._undo_target()
            need = undo_confirm_words(cur, new)
            typed = set(str(confirm or "").split()) if not isinstance(confirm, bool) else set()
            missing = [w for w in need if w not in typed]
            if missing:
                raise ConfigError("This undo turns something guarded back on. Type " + " and ".join(missing) + " to confirm.")
            self._commit(new, who, "undo", f"undid: {info['action']}")
            return info["action"]

    def control_view(self) -> dict:
        cfg = self.load()
        groups = []
        for gid, title, blurb in SD.GROUPS:
            rows = []
            for s in SD.SETTINGS:
                if s.group != gid:
                    continue
                rows.append({"key": s.key, "label": s.label, "kind": s.kind, "help": s.help, "lo": s.lo, "hi": s.hi,
                             "value": SD.current(cfg, s), "set": SD.get_path(cfg, s.key) is not None,
                             "guard": s.guard, "note": s.note, "restart": s.restart, "choices": list(s.choices),
                             "guard_when": s.guard_when})
            groups.append({"id": gid, "title": title, "blurb": blurb, "rows": rows})
        return {"groups": groups, "undo": self.undo_info()}

    def set_setting(self, key, value, confirm, who: str) -> None:
        s = SD.BY_KEY.get(key) if isinstance(key, str) else None
        if s is None:
            raise ConfigError("Unknown setting.")
        try:
            new_value = SD.clean(s, value)
        except ValueError as e:
            raise ConfigError(str(e)) from None
        with self._lock:
            cfg = self.load()
            old = SD.get_path(cfg, s.key)
            if SD.needs_guard(s, old, new_value) and confirm != s.guard:
                raise ConfigError(f"Type {s.guard} to confirm turning this on.")
            SD.set_path(cfg, s.key, new_value)
            problem = SD.desk_pair_problem(cfg)
            if problem:
                raise ConfigError(problem)
            self._commit(cfg, who, "setting changed", f"{s.label}: {'not set' if old is None else old} -> {new_value}")

    # ---------- approvals ----------
    def approvals_view(self) -> dict:
        cfg = self.load()
        ap = cfg.get("approvals")
        if not isinstance(ap, dict):
            return {"configured": False}
        t = ap.get("timers") if isinstance(ap.get("timers"), dict) else {}
        unsigned = [w.upper() for w in ("cm", "re") if not SD.get_path(ap, f"approvers.{w}.signature_file")]
        return {"configured": True, "unsigned": unsigned, "enabled": ap.get("enabled") is True, "mode": ap.get("mode", "test"),
                "cm": mask_id(ap.get("cm_jid")) if ap.get("cm_jid") else "not set",
                "re": mask_id(ap.get("re_jid")) if ap.get("re_jid") else "not set",
                "timers": {k: t.get(k) for k in ("remind_after_h", "owners_after_h", "expire_after_h")}}

    def set_approver(self, which: str, number, confirm, who: str) -> None:
        if which not in ("cm", "re"):
            raise ConfigError("Pick CM or RE.")
        if confirm != CONFIRM_APPROVER:
            raise ConfigError(f"Type {CONFIRM_APPROVER} to confirm the approver change.")
        jid = normalize_phone(number)
        with self._lock:
            cfg = self.load()
            ap = cfg.get("approvals")
            if not isinstance(ap, dict):
                raise ConfigError("There is no approvals section in the config yet.")
            old = ap.get(f"{which}_jid")
            ap[f"{which}_jid"] = jid
            people = ap.get("approvers")
            if not isinstance(people, dict):
                people = ap["approvers"] = {}
            person = people.get(which) if isinstance(people.get(which), dict) else {}
            jids = [j for j in person.get("jids") or [] if j]
            if not person or not (jids == [jid] or (not jids and jid == old)):    # someone else's entry
                name = ((cfg.get("people") or {}).get(jid) or {}).get("first_name") or which.upper()
                person = {"name": name, "first_name_ar": "", "signature_file": ""}
            people[which] = {**person, "jids": [jid]}
            _clear_reply_mode(cfg, jid)            # a new approver always gets replies
            self._commit(cfg, who, f"approver {which.upper()} changed",
                         f"{mask_id(old) if old else 'not set'} -> {mask_id(jid)} (mode {ap.get('mode', 'test')})")

    def set_approvals_mode(self, mode: str, confirm, who: str) -> None:
        if mode not in ("test", "live"):
            raise ConfigError("Mode must be test or live.")
        if mode == "live" and confirm != CONFIRM_LIVE:
            raise ConfigError(f"Type {CONFIRM_LIVE} to switch approvals to live.")
        with self._lock:
            cfg = self.load()
            ap = cfg.get("approvals")
            if not isinstance(ap, dict):
                raise ConfigError("There is no approvals section in the config yet.")
            old = ap.get("mode", "test")
            ap["mode"] = mode
            self._commit(cfg, who, "approvals mode changed", f"{old} -> {mode}")

    # ---------- sending settings ----------
    def settings_view(self) -> dict:
        cfg = self.load()
        rl = cfg.get("rate_limit") if isinstance(cfg.get("rate_limit"), dict) else {}
        return {"SEND_ENABLED": cfg.get("SEND_ENABLED") is True, "DRY_RUN": cfg.get("DRY_RUN") is not False,
                "rate_max": rl.get("max", DEFAULTS["rate_limit"]["max"]),
                "rate_window_s": rl.get("window_s", DEFAULTS["rate_limit"]["window_s"]),
                "daily_cap": cfg.get("daily_cap", DEFAULTS["daily_cap"])}

    def set_flags(self, send_enabled, dry_run, confirm, who: str) -> None:
        if not isinstance(send_enabled, bool) or not isinstance(dry_run, bool):
            raise ConfigError("Switch values must be on or off.")
        with self._lock:
            cfg = self.load()
            was_send, was_dry = cfg.get("SEND_ENABLED") is True, cfg.get("DRY_RUN") is not False
            opening = (send_enabled and not was_send) or (not dry_run and was_dry)
            if opening and confirm != CONFIRM_SEND:
                raise ConfigError(f"Type {CONFIRM_SEND} to allow real sending.")
            cfg["SEND_ENABLED"], cfg["DRY_RUN"] = send_enabled, dry_run
            self._commit(cfg, who, "sending switches changed",
                         f"SEND_ENABLED {was_send} -> {send_enabled}; DRY_RUN {was_dry} -> {dry_run}")

    def set_limits(self, rate_max, rate_window_s, daily_cap, who: str) -> None:
        m = _int_in(rate_max, 1, 100, "Rate limit (messages)")
        w = _int_in(rate_window_s, 1, 86400, "Rate limit window (seconds)")
        c = _int_in(daily_cap, 1, 10000, "Daily cap")
        with self._lock:
            cfg = self.load()
            old = copy.deepcopy(cfg.get("rate_limit")), cfg.get("daily_cap")
            rl = cfg["rate_limit"] if isinstance(cfg.get("rate_limit"), dict) else {}
            rl.update(max=m, window_s=w)
            cfg["rate_limit"], cfg["daily_cap"] = rl, c
            self._commit(cfg, who, "limits changed", f"rate {old[0]} -> {m}/{w}s; daily cap {old[1]} -> {c}")
