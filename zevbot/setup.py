"""Setup wizard: python -m zevbot.setup  (writes config.local.json from config.example.json).

    python -m zevbot.setup                     ask a few questions
    python -m zevbot.setup --yes --number 15551234567 [--number 15557654321:director] [--bot-number N]
    python -m zevbot.setup --force             replace an existing config.local.json (a backup is written first)

What it asks: your own number(s) the bot may answer, the chat mode (general chatbot by default), which optional modules
to switch on (each yes/no, default no), and for mail the IMAP host / user name / folders. The bot's own WhatsApp number
is paired later by QR code (docs/QUICKSTART.md); the number is only needed in the config before you go live.

It never writes a password: the IMAP password is read by the bot from the environment variable ZEVBOT_IMAP_PASSWORD
(or the OS keyring); the wizard only prints how. It never overwrites an existing config.local.json without --force, and
with --force it copies the old file to a timestamped backup first. The checks (Python, claude CLI and its login, the
bridge program, the bridge port) only report: nothing is installed, logged in or started.
Exit: 0 written, 2 refused (existing config, bad input), 3 nothing written (example config missing or unreadable).
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DM_SUFFIX = "@s.whatsapp.net"
PATCH_ID = "zevbot-bridge-patch-v2"
MIN_PYTHON = (3, 10)
CHAT_ROLES = ("owner", "director")
PASSWORD_ENV = "ZEVBOT_IMAP_PASSWORD"

# module id -> (question, [(config path, value), ...]). Every module is off in config.example.json.
MODULES: dict[str, tuple[str, list[tuple[str, object]]]] = {
    "doccontrol": ("Document control assistant (answers submittal questions from your logs)",
                   [("dc.corrections.enabled", True)]),
    "gatepass": ("Gate pass drafts from photos and text", [("gatepass.enabled", True), ("media.enabled", True)]),
    "approvals": ("Gate pass approvals (send drafts to approvers, stamp their replies)", [("approvals.enabled", True)]),
    "hse": ("HSE noise reports from meter photos", [("hse.noise.enabled", True), ("media.enabled", True)]),
    "fileindex": ("File index of a folder tree on your file server", [("file_index.enabled", True)]),
    "mail": ("Mail over IMAP (answers and attachments from your mailbox)", [("mail_files.enabled", True)]),
    "voice": ("Voice notes (transcribed on this computer)", [("voice.enabled", True), ("media.enabled", True)]),
}
DOCS = {"doccontrol": "docs/DC.md", "gatepass": "docs/GATEPASS.md", "approvals": "docs/APPROVALS.md",
        "hse": "docs/HSE_NOISE.md", "fileindex": "docs/DC_DATA.md", "mail": "docs/MAIL_IMAP.md", "voice": "docs/VOICE.md"}


class SetupError(Exception):
    """A refusal with a message that is safe to print (never a number or a secret)."""


# ---------------------------------------------------------------- input parsing
def parse_number(text: str) -> str:
    """'+1 555-123-4567', '15551234567' or '15551234567@s.whatsapp.net' -> '15551234567@s.whatsapp.net'."""
    s = str(text or "").strip()
    if s.endswith(DM_SUFFIX):
        s = s[: -len(DM_SUFFIX)]
    s = re.sub(r"[\s().+-]", "", s)
    if not s.isdigit() or not 7 <= len(s) <= 15:
        raise SetupError("a number must be 7 to 15 digits with the country code first (no +, spaces or letters)")
    return s + DM_SUFFIX


def parse_allowed(text: str) -> tuple[str, str]:
    """'NUMBER' or 'NUMBER:ROLE' -> (jid, role). The role is owner or director; the first number is the owner."""
    num, _, role = str(text).partition(":")
    role = role.strip().lower()
    if role and role not in CHAT_ROLES:
        raise SetupError("a role must be one of: " + ", ".join(CHAT_ROLES))
    return parse_number(num), role


def parse_folders(text: str) -> list[str]:
    out = [f.strip() for f in str(text or "").split(",") if f.strip()]
    return out or ["INBOX"]


def _set(cfg: dict, path: str, value) -> None:
    cur = cfg
    parts = path.split(".")
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = cur[p] = {}
        cur = nxt
    cur[parts[-1]] = value


# ---------------------------------------------------------------- building the config
def build_config(example: dict, *, allowed: list[tuple[str, str]], bot_jid: str = "", mode: str = "general",
                 modules: list[str] | None = None, imap: dict | None = None) -> dict:
    """The example config with the answers applied. Pure: no file, no prompt."""
    cfg = copy.deepcopy(example)
    modules = [m for m in (modules or []) if m in MODULES]
    if modules and mode != "project":
        mode = "project"                                    # the optional modules only work in project mode
    cfg.setdefault("chat", {})["mode"] = mode
    first = allowed[0][0] if allowed else ""
    cfg["bot_account_jid"] = bot_jid
    cfg["owner_jid"] = first
    cfg["allowed_senders"] = [j for j, _ in allowed]
    cfg["allowed_recipients"] = [j for j, _ in allowed]
    roles = {"_note": (example.get("roles") or {}).get("_note", "jid -> role")}
    people = {}
    for i, (jid, role) in enumerate(allowed):
        roles[jid] = role or ("owner" if i == 0 else "director")
    cfg["roles"] = roles
    cfg["people"] = people
    for m in modules:
        for path, value in MODULES[m][1]:
            _set(cfg, path, value)
    if "mail" in modules:
        im = {"host": "", "port": 993, "ssl": True, "username": "", "folders": ["INBOX"], "since_days": 90}
        im.update({k: v for k, v in (imap or {}).items() if v not in (None, "")})
        mail = cfg.setdefault("mail", {})
        mail["connector"] = "imap"
        mail["imap"] = {**(mail.get("imap") or {}), **im}
    return cfg


def backup_path(path: Path, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    cand = path.with_name(f"{path.name}.bak-{stamp}")
    n = 1
    while cand.exists():
        n += 1
        cand = path.with_name(f"{path.name}.bak-{stamp}-{n}")
    return cand


def write_config(cfg: dict, target: Path, force: bool = False, now: datetime | None = None) -> Path | None:
    """Write target atomically. Returns the backup path when an old file was replaced. Without force an existing file
    is never touched."""
    target = Path(target)
    backup = None
    if target.exists():
        if not force:
            raise SetupError(f"{target.name} already exists; it was not changed. Run again with --force to replace it "
                             "(the old file is saved to a backup first).")
        backup = backup_path(target, now)
        shutil.copy2(target, backup)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, target)
    except BaseException:
        with_suppress_remove(tmp)
        raise
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return backup


def with_suppress_remove(p: str) -> None:
    try:
        os.remove(p)
    except OSError:
        pass


# ---------------------------------------------------------------- checks (report only)
def _run(argv: list[str], timeout: float = 20.0) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    return p.returncode, (p.stdout or "").strip()


def run_checks(cfg: dict, repo: Path = REPO, *, runner=_run, which=shutil.which, py=None, port_probe=None) -> list[tuple[str, str, str]]:
    """[(name, 'ok'|'warn'|'fail', detail)]. Nothing is installed, logged in or started."""
    out: list[tuple[str, str, str]] = []
    v = py or sys.version_info[:3]
    out.append(("python", "ok" if tuple(v[:2]) >= MIN_PYTHON else "fail",
                f"{v[0]}.{v[1]}.{v[2]}" + ("" if tuple(v[:2]) >= MIN_PYTHON else " (need 3.10 or newer)")))
    claude = which("claude")
    if not claude:
        out.append(("claude CLI", "warn", "not found on PATH; install it (npm install -g @anthropic-ai/claude-code)"))
    else:
        try:
            rc, text = runner([claude, "--version"], 20)
            out.append(("claude CLI", "ok" if rc == 0 else "warn", text.splitlines()[0] if text else f"exit {rc}"))
            rc, text = runner([claude, "auth", "status", "--json"], 30)
            data = json.loads(text) if rc == 0 and text else {}
            if data.get("loggedIn") and data.get("authMethod") == "claude.ai":
                out.append(("claude login", "ok", "signed in with a Claude subscription"))
            elif data.get("loggedIn"):
                out.append(("claude login", "warn", "signed in, but not with a claude.ai subscription; the bot refuses "
                            "an API-key login. Run: claude auth login"))
            else:
                out.append(("claude login", "warn", "not signed in. Run: claude auth login (the wizard never logs in)"))
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            out.append(("claude login", "warn", f"could not check ({type(e).__name__})"))
    names = ("whatsapp-bridge.exe", "whatsapp-bridge")
    exe = next((repo / "bin" / n for n in names if (repo / "bin" / n).is_file()), None)
    if exe is None:
        out.append(("bridge program", "warn", "bin/whatsapp-bridge not built yet (docs/QUICKSTART.md step 4, or Docker)"))
    else:
        try:
            patched = PATCH_ID.encode() in exe.read_bytes()
        except OSError:
            patched = False
        out.append(("bridge program", "ok" if patched else "warn",
                    exe.name + ("" if patched else " has no Zev Bot patch id; rebuild it with scripts/build_bridge_patched.ps1")))
    port = int(((cfg.get("bridge") or {}).get("port")) or 8080)
    free = (port_probe or _port_free)(port)
    out.append(("bridge port", "ok" if free else "warn",
                f"{port} is free" if free else f"{port} is in use; change bridge.port in the config or stop what uses it"))
    return out


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) != 0


# ---------------------------------------------------------------- prompts
class Prompter:
    def __init__(self, input_fn=input, out=print):
        self.input, self.out = input_fn, out
        self.eof = False                                    # input ended: every question takes its default

    def ask(self, question: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        try:
            ans = self.input(f"{question}{suffix}: ")
        except EOFError:
            self.eof = True
            return default
        ans = str(ans).strip()
        return ans or default

    def yes_no(self, question: str, default: bool = False) -> bool:
        ans = self.ask(f"{question} (y/n)", "y" if default else "n").lower()
        return ans.startswith("y")


def interview(p: Prompter, example: dict) -> dict:
    """Ask the questions. Returns the answers for build_config."""
    p.out("Zev Bot setup. Press Enter to accept the answer in [brackets].\n")
    p.out("1. Your own WhatsApp number(s): the only people the bot will answer. Country code first, digits only.")
    allowed: list[tuple[str, str]] = []
    while True:
        label = "Your number" if not allowed else "Another number to allow (Enter to finish)"
        raw = p.ask(label)
        if not raw:
            if allowed or p.eof:
                break
            p.out("   At least one number is needed (or run with --yes and edit config.local.json later).")
            continue
        try:
            allowed.append(parse_allowed(raw))
        except SetupError as e:
            p.out(f"   {e}")
    p.out("\n2. The bot's own WhatsApp number (the account you will link by QR code). Optional now, needed before going live.")
    bot = ""
    while True:
        raw = p.ask("Bot number (Enter to skip)")
        if not raw:
            break
        try:
            bot = parse_number(raw)
            break
        except SetupError as e:
            p.out(f"   {e}")
    p.out("\n3. What should it be?")
    mode = "project" if p.ask("Mode: general chatbot, or project assistant", "general").lower().startswith("p") else "general"
    modules: list[str] = []
    imap: dict = {}
    if mode == "project":
        p.out("\n4. Optional modules (all off by default; each needs its own paths, see the docs named in the summary).")
        for mid, (question, _) in MODULES.items():
            if p.yes_no(question, False):
                modules.append(mid)
        if "mail" in modules:
            p.out("\nMail over IMAP. The password is never asked or stored here.")
            imap["host"] = p.ask("IMAP host", "imap.gmail.com")
            imap["username"] = p.ask("Mailbox user name (your email address)")
            imap["folders"] = parse_folders(p.ask("Folders to read, comma separated", "INBOX"))
    else:
        p.out("   General chatbot: the optional modules stay off. (To add them later run this again with --force.)")
    return {"allowed": allowed, "bot_jid": bot, "mode": mode, "modules": modules, "imap": imap}


def summary_lines(cfg: dict, modules: list[str], target: Path, backup: Path | None, checks) -> list[str]:
    n = len(cfg.get("allowed_senders") or [])
    lines = ["", f"Wrote {target.name}" + (f" (old file saved as {backup.name})" if backup else ""),
             f"  mode: {cfg['chat']['mode']}   allowed numbers: {n}   sending: DRY RUN (nothing leaves this computer yet)"]
    if modules:
        lines.append("  modules on: " + ", ".join(modules))
        for m in modules:
            lines.append(f"    {m}: still needs its paths and data, see {DOCS[m]}")
    if "mail" in modules:
        lines += ["", "Mail password (never stored in the config). Set it once, outside Git:",
                  f'  Windows:      setx {PASSWORD_ENV} "your-app-password"   (then open a new terminal)',
                  f"  Linux/macOS:  export {PASSWORD_ENV}='your-app-password'   (or: python -m keyring set zevbot-imap <user>)",
                  "  Then check the login:  python -m zevbot.connectors.mail_imap check --config config.local.json"]
    if not n:
        lines.append("  WARNING: no allowed numbers yet; the bot answers nobody. Add yours to allowed_senders and allowed_recipients.")
    if not cfg.get("bot_account_jid"):
        lines.append("  Note: set bot_account_jid to the bot's own number before going live (the bot refuses to send "
                     "from any other linked account).")
    if checks:
        lines += ["", "Checks:"]
        mark = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL"}
        lines += [f"  [{mark[s]}] {name}: {detail}" for name, s, detail in checks]
    lines += ["", "Next: pair WhatsApp by QR code, then start it: docs/QUICKSTART.md (steps 4 to 6), or Docker: docs/DOCKER.md.",
              "To send real replies later set SEND_ENABLED true and DRY_RUN false in the config (QUICKSTART step 6)."]
    return lines


# ---------------------------------------------------------------- command line
def main(argv: list[str] | None = None, input_fn=input, out=print, *, check_runner=_run, which=shutil.which,
         port_probe=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m zevbot.setup", description="Create config.local.json from config.example.json.")
    ap.add_argument("--yes", "-y", action="store_true", help="no questions: defaults plus the flags below")
    ap.add_argument("--number", action="append", default=[], metavar="N[:ROLE]",
                    help="a number to allow (repeatable; the first is the owner; ROLE owner or director)")
    ap.add_argument("--bot-number", default="", help="the bot's own number (optional until you go live)")
    ap.add_argument("--mode", choices=("general", "project"), default=None)
    ap.add_argument("--enable", default="", help="comma list of modules to switch on: " + ", ".join(MODULES))
    ap.add_argument("--imap-host", default="")
    ap.add_argument("--imap-user", default="")
    ap.add_argument("--imap-folders", default="")
    ap.add_argument("--force", action="store_true", help="replace an existing config.local.json (backup first)")
    ap.add_argument("--no-checks", action="store_true", help="skip the environment checks")
    ap.add_argument("--config", default=str(REPO / "config.local.json"), help="file to write")
    ap.add_argument("--example", default=str(REPO / "config.example.json"), help="template to start from")
    args = ap.parse_args(argv)
    target, example_path = Path(args.config), Path(args.example)

    if target.exists() and not args.force:        # refuse before asking anything
        out(f"REFUSED: {target.name} already exists and was not changed. Use --force to replace it (a backup is written first).")
        return 2
    try:
        example = json.loads(example_path.read_text(encoding="utf-8"))
        if not isinstance(example, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as e:
        out(f"FAILED: cannot read {example_path.name} ({type(e).__name__}); nothing written.")
        return 3

    try:
        if args.yes:
            allowed = [parse_allowed(n) for n in args.number]
            mods = [m.strip() for m in args.enable.split(",") if m.strip()]
            bad = [m for m in mods if m not in MODULES]
            if bad:
                raise SetupError("unknown module: " + ", ".join(bad) + " (known: " + ", ".join(MODULES) + ")")
            if args.mode == "general" and mods:
                raise SetupError("modules need --mode project (or leave --mode out)")
            ans = {"allowed": allowed, "bot_jid": parse_number(args.bot_number) if args.bot_number else "",
                   "mode": args.mode or ("project" if mods else "general"), "modules": mods,
                   "imap": {"host": args.imap_host or "imap.gmail.com", "username": args.imap_user,
                            "folders": parse_folders(args.imap_folders)}}
        else:
            ans = interview(Prompter(input_fn, out), example)
        cfg = build_config(example, **ans)
        backup = write_config(cfg, target, args.force)
    except SetupError as e:
        out(f"REFUSED: {e}")
        return 2
    checks = [] if args.no_checks else run_checks(cfg, REPO, runner=check_runner, which=which, port_probe=port_probe)
    for line in summary_lines(cfg, ans["modules"], target, backup, checks):
        out(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
