"""Every setting the panel's Control board can change: one declarative table, plain-words labels, per-setting limits.

A setting is a config path (dotted), a type, limits and a group. The browser never sends a path it invented: the key
must be in SETTINGS. The service (ConfigService.set_setting) validates the value here, then the whole config again,
backs up, writes atomically and audits. `guard` names a confirmation word (typed on the page) required to turn the
setting ON or to raise it; `restart` says the bot must be restarted for it to apply (true for everything the bot reads
at start; false for what it re-reads live).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Setting:
    key: str                    # dotted path inside config.local.json
    label: str
    group: str
    kind: str                   # bool | int | float | pair | choice
    help: str = ""
    lo: float = 0
    hi: float = 0
    default: object = None
    guard: str = ""             # confirmation word needed to turn ON (bool) or change (others)
    note: str = ""              # shown next to a guarded setting
    restart: bool = True
    choices: tuple = ()         # for kind "choice": the only allowed values
    guard_when: str = "on"      # a guarded bool asks for its word when turned "on" (default) or "off"


GROUPS = (
    ("sending", "Sending and pacing", "How many messages the bot may send, and how fast."),
    ("lanes", "What the bot may do", "Switch each ability on or off."),
    ("brain", "Local AI", "The small model that reads messages on this PC."),
    ("approvals", "Approval timers", "Reminders and expiry for gate pass approvals."),
    ("voice", "Voice notes", "Listening to voice messages."),
    ("chat", "Chat model", "Which Claude model answers chat messages."),
    ("mail", "Mail files", "Fetching files from the mailbox."),
)

SETTINGS: tuple[Setting, ...] = (
    Setting("daily_cap", "Daily cap (messages per 24 h)", "sending", "int", "The bot stops sending after this many.", 1, 10000, 100),
    Setting("rate_limit.max", "Messages allowed per window", "sending", "int", "", 1, 100, 20),
    Setting("rate_limit.window_s", "Window length (seconds)", "sending", "int", "", 1, 86400, 60),
    Setting("rate_limit.per_recipient_max", "Messages per person per window", "sending", "int", "", 1, 100, 10),
    Setting("rate_limit.per_recipient_window_s", "Per-person window (seconds)", "sending", "int", "", 1, 86400, 60),
    Setting("send_pacing_s", "Pause between replies (seconds, min and max)", "sending", "pair",
            "A random pause in this range keeps the bot human-paced.", 0, 120, [1.0, 3.0]),
    Setting("media.enabled", "Receive photos, documents and voice", "lanes", "bool", "Off: the bot ignores attachments."),
    Setting("approvals.enabled", "Gate pass approvals", "lanes", "bool", "The CM / RE approval flow."),
    Setting("files.enabled", "Send files on request", "lanes", "bool", "Submittal PDFs, cover sheets, transmittals."),
    Setting("transmittals.gmail_fetch", "Fetch transmittals from Gmail", "lanes", "bool"),
    Setting("voice.enabled", "Voice notes", "lanes", "bool", "Transcribe voice messages on this PC."),
    Setting("mail_files.enabled", "Mail files", "lanes", "bool", "Fetch attachments from the mailbox when asked."),
    Setting("local_brain.enabled", "Local AI reads messages", "lanes", "bool", "Off: every message goes to Claude."),
    Setting("brain.vault.enabled", "Knowledge vault notes in the local AI prompt", "lanes", "bool",
            "Gives the local AI reference notes. Needs the vault to be built."),
    Setting("codes.enabled", "Verification codes from the mailbox", "lanes", "bool",
            "Owners only. Reads sign-in codes from the mailbox.", guard="CODES",
            note="This lets the bot read verification codes from the mailbox and send them to an owner. Turn on only if you want that."),
    Setting("local_brain.timeout_s", "Local AI: seconds before giving up", "brain", "float",
            "Slower than this and Claude answers instead.", 0.5, 60, 6),
    Setting("local_brain.cooldown_s", "Local AI: rest after a failure (seconds)", "brain", "float",
            "After a timeout the bot skips the local AI for this long.", 0, 3600, 120),
    Setting("approvals.timers.remind_after_h", "Remind the approver after (hours)", "approvals", "int", "", 1, 168, 2),
    Setting("approvals.timers.owners_after_h", "Tell the owners after (hours)", "approvals", "int", "", 1, 168, 6),
    Setting("approvals.timers.expire_after_h", "Expire a pass after (hours)", "approvals", "int", "", 1, 720, 24),
    Setting("voice.max_seconds", "Longest voice note (seconds)", "voice", "int", "", 10, 900, 180),
    Setting("voice.time_budget_s", "Time allowed to transcribe (seconds)", "voice", "int", "", 5, 600, 45),
    Setting("voice.idle_unload_s", "Free the voice model after idle (seconds)", "voice", "int", "", 30, 7200, 300),
    Setting("voice.engine", "Voice engine", "voice", "choice",
            "faster-whisper is the small default; whisper-turbo is the large accurate one (needs the GPU memory).",
            default="faster-whisper", choices=("faster-whisper", "whisper-turbo")),
    Setting("voice.min_confidence", "Voice: lowest confidence to act on", "voice", "float",
            "Below this the bot asks the person to type it instead.", 0, 1, 0.25),
    Setting("voice.desk_min_confidence", "Voice: lowest confidence for the desks (sign, approve, codes)", "voice", "float",
            "Stricter bar for voice notes that could sign or approve something (never below 0.3 or below the normal bar).", 0.3, 1, 0.45),
    Setting("voice.turbo_min_confidence", "Turbo voice: lowest confidence to act on", "voice", "float",
            "Same as above, for the large engine (its confidence scale differs).", 0, 1, 0.45),
    Setting("voice.turbo_desk_min_confidence", "Turbo voice: lowest confidence for the desks", "voice", "float",
            "Stricter bar for sign / approve / codes with the large engine (never below 0.3 or below its normal bar).", 0.3, 1, 0.60),
    Setting("responder.model", "Chat model", "chat", "choice",
            "Sonnet is the balanced default, Haiku is faster and cheaper, Opus is the most careful.",
            default="sonnet", choices=("sonnet", "haiku", "opus")),
    Setting("brain.vault.mask_freemail", "Vault: hide free-mail addresses in notes", "brain", "bool",
            "Keeps personal-looking mail addresses out of the notes the local AI reads. Applies at the next vault build.",
            default=True, guard="FREEMAIL", guard_when="off",
            note="Turning this off lets free-mail addresses (gmail, outlook ...) appear in vault notes at the next build."),
    Setting("brain.vault.files", "Vault: list indexed files in submittal notes", "brain", "bool",
            "Adds up to 12 indexed files (revision, kind, folder and name, no full paths) to each submittal note. Applies at the next vault build.",
            default=False),
    Setting("mail_files.max_files", "Most files per mail request", "mail", "int", "", 1, 20, 6),
    Setting("mail_files.timeout_s", "Mailbox timeout (seconds)", "mail", "int", "", 10, 600, 90),
)
BY_KEY = {s.key: s for s in SETTINGS}


def get_path(cfg: dict, dotted: str, default=None):
    cur = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def set_path(cfg: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    cur = cfg
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = cur[part] = {}
        cur = nxt
    cur[parts[-1]] = value


def _num(v, label, lo, hi, as_int):
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ValueError(f"{label} must be a number.")
    try:
        x = float(v)
    except ValueError:
        raise ValueError(f"{label} must be a number.") from None
    if x != x or not lo <= x <= hi:
        raise ValueError(f"{label} must be between {lo:g} and {hi:g}.")
    if as_int:
        if x != int(x):
            raise ValueError(f"{label} must be a whole number.")
        return int(x)
    return x


def clean(s: Setting, value):
    """The value to store, or ValueError with a safe message."""
    if s.kind == "choice":
        if not isinstance(value, str) or value not in s.choices:
            raise ValueError(f"{s.label}: pick one of {', '.join(s.choices)}.")
        return value
    if s.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{s.label} must be on or off.")
        return value
    if s.kind == "int":
        return _num(value, s.label, s.lo, s.hi, True)
    if s.kind == "float":
        return _num(value, s.label, s.lo, s.hi, False)
    if s.kind == "pair":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError(f"{s.label} needs two numbers.")
        a, b = (_num(x, s.label, s.lo, s.hi, False) for x in value)
        if a > b:
            raise ValueError(f"{s.label}: the first number must not be bigger than the second.")
        return [a, b]
    raise ValueError("Unknown setting type.")


def current(cfg: dict, s: Setting):
    v = get_path(cfg, s.key, None)
    return s.default if v is None else v


def needs_guard(s: Setting, old, new) -> bool:
    """A guarded bool asks for its confirmation word when it moves to the risky side: ON (default) or, for a setting whose
    safe default is on (guard_when "off"), when it is being turned OFF."""
    if not s.guard or s.kind != "bool":
        return False
    if s.guard_when == "off":
        return new is False and (old is None and s.default is not False or old is True)
    return new is True and old is not True


# (normal bar, desk bar) pairs: a desk that writes state must never be easier to pass than the normal bar
DESK_PAIRS = (("voice.min_confidence", "voice.desk_min_confidence"),
              ("voice.turbo_min_confidence", "voice.turbo_desk_min_confidence"))


def _bar(cfg: dict, key: str) -> float:
    """The current confidence bar; a hand-edited value that is not a number counts as not set (the default)."""
    s = BY_KEY[key]
    try:
        v = float(current(cfg, s))
        if v == v:
            return v
    except (TypeError, ValueError):
        pass
    return float(s.default)


def desk_pair_problem(cfg: dict) -> str | None:
    for lo, desk in DESK_PAIRS:
        if _bar(cfg, desk) < _bar(cfg, lo):
            return f"{BY_KEY[desk].label} must not be lower than {BY_KEY[lo].label}."
    return None
