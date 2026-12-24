"""Panel HTTP server: stdlib only, bound to 127.0.0.1, one fixed set of routes.

Every request: Host header must be exactly 127.0.0.1:<port> or localhost:<port> (DNS-rebinding
defence), else 421. Every response: strict CSP, no framing, no-store, nosniff, same-origin referrer (a no-referrer policy makes Chrome send Origin: null on form POSTs).
Every POST: same-origin (Origin / Sec-Fetch-Site when sent) and a CSRF token (session token in the
X-CSRF-Token header for the API; a pre-session double-submit token for the login and setup forms).
Static files come from a fixed whitelist inside the package; the browser never supplies a path.
"""
from __future__ import annotations

import html
import json
import secrets
import socket
import threading
import time
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from zevbot import names
from zevbot import roles as R
from zevbot.brain import lessons as LS
from zevbot.panel.auth import IDLE_S, MIN_PASSWORD, Auth, AuthError
from zevbot.panel.configsvc import (CONFIRM_APPROVER, CONFIRM_LIVE, CONFIRM_SEND, LANGUAGES, PERSON_ROLES,
                                   ConfigError, ConfigService)
from zevbot.panel.brainview import BrainView
from zevbot.panel.filesview import BadRef, FilesView, RateLimited
from zevbot.panel.status import Status, read_pids
from zevbot.replymodes import MODES as REPLY_MODES

HOST = "127.0.0.1"
DEFAULT_PORT = 8095
MAX_BODY = 64 * 1024
DRAIN_CAP = 1024 * 1024        # how much of an oversize body is read and discarded before the 413
COOKIE = "zevbotpanel"
PRE_COOKIE = "zevbotpanel_pre"
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC = {"/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/static/app.css": ("app.css", "text/css; charset=utf-8"),
          "/static/graph.js": ("graph.js", "text/javascript; charset=utf-8"),
          "/static/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
          "/static/auth.js": ("auth.js", "text/javascript; charset=utf-8")}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
BRAIN_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'none'; "
             "frame-ancestors 'none'; base-uri 'none'")


class NonLoopbackBind(ValueError):
    pass


class Panel:
    """Everything the handler needs: services plus the port (for Host / Origin checks)."""

    def __init__(self, config_path, state_dir, repo, sessions_dir, port, clock=time.time, iterations=None,
                 bridge_factory=None, runner=None, log=None, brain_view=None):
        self.port = port
        self.state_dir = Path(state_dir)
        self.cfg = ConfigService(config_path, state_dir, clock)
        self.auth = Auth(state_dir, clock, iterations)
        self.status = Status(self.cfg.load, repo, sessions_dir, clock, bridge_factory, runner)
        self.repo = Path(repo)
        self.sessions_dir = Path(sessions_dir)
        self.brain = brain_view or BrainView(self.state_dir.parent / "brain", self.cfg.load, clock)   # live Brain tab
        self.files = FilesView(self.cfg.load, clock)        # read-only view of the file index
        self.config_path = Path(config_path)
        self.changed_this_run = False
        self.live_mtime = 0.0        # the config write of a change the bot applies live (reply modes): not a restart reason
        self.log = log or (lambda m: None)
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    def lessons_path(self) -> Path:
        """The lesson bank the bot writes (zevbot/brain/lessons.py): where the config says, else next to the panel state."""
        try:
            cfg = self.cfg.load()
        except ConfigError:
            cfg = {}
        return LS.path_for(cfg) or self.state_dir.parent / "brain" / LS.FILE

    def lessons_view(self) -> dict:
        """The Lessons page: newest first, masked text only (it was masked when it was stored)."""
        rows = LS.read(self.lessons_path())
        try:
            on = LS.enabled(self.cfg.load())
        except ConfigError:
            on = False
        shown = [{**LS.public(r), "id": r["id"], "status": r["status"], "by": "owner" if r.get("by") == "owner" else "admin"}
                 for r in rows[::-1][:300]]
        return {"enabled": on, "lessons": shown, "counts": LS.counts(rows)}

    def mark_live(self) -> None:
        """The config write just made is one the bot applies live: it is not a reason to restart."""
        try:
            self.live_mtime = self.config_path.stat().st_mtime
        except OSError:
            pass

    def held_counts(self) -> dict:
        """{masked contact: messages the bot held back for that contact}, from the file the pilot keeps. Counts only."""
        try:
            d = json.loads((Path(self.sessions_dir) / "reply_held.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(k): int(v.get("count", 0)) for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}

    def restart_needed(self) -> bool:
        pids = self.repo / "state" / "pids.json"
        try:
            cfg_m = self.config_path.stat().st_mtime
        except OSError:
            return False
        if self.live_mtime and cfg_m <= self.live_mtime and not self.changed_this_run:
            return False
        if read_pids(self.repo) is not None:
            try:
                return cfg_m > pids.stat().st_mtime
            except OSError:
                return self.changed_this_run
        return self.changed_this_run


def _page(title: str, body: str, csrf: str = "", scripts: str = "") -> bytes:
    meta = f'<meta name="csrf" content="{html.escape(csrf)}">' if csrf else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="color-scheme" content="light dark">{meta}'
            f'<title>{html.escape(title)}</title><link rel="stylesheet" href="/static/app.css">'
            f'<script src="/static/theme.js"></script></head>'
            f'<body>{body}{scripts}</body></html>').encode("utf-8")


ICONS = {   # a small set of 1.5 px line icons, inline (no files, no emoji)
    "home": '<path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/>',
    "brain": '<circle cx="6" cy="12" r="2.4"/><circle cx="18" cy="6" r="2.4"/><circle cx="18" cy="18" r="2.4"/><path d="M8.2 10.9l7.6-3.8M8.2 13.1l7.6 3.8"/>',
    "control": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    "people": '<circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><path d="M16 5.2a3 3 0 010 5.6M18 14.4c1.8.8 3 2.5 3 5.6"/>',
    "approvals": '<circle cx="12" cy="12" r="9"/><path d="M8 12.5l3 3 5-6"/>',
    "rules": '<path d="M5 4h11a3 3 0 013 3v13H8a3 3 0 01-3-3V4z"/><path d="M5 17a3 3 0 013-3h11"/>',
    "settings": '<rect x="3" y="8" width="18" height="8" rx="4"/><circle cx="16" cy="12" r="2"/>',
    "activity": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "doc": '<path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4"/>',
    "search": '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.2-4.2"/>',
    "theme": '<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 010 16z" fill="currentColor"/>',
    "motion": '<path d="M3 12h4l2-6 4 12 2-6h6"/>',
    "more": '<circle cx="5" cy="12" r="1.3" fill="currentColor"/><circle cx="12" cy="12" r="1.3" fill="currentColor"/><circle cx="19" cy="12" r="1.3" fill="currentColor"/>',
    "eye": '<path d="M2 12s3.6-6 10-6 10 6 10 6-3.6 6-10 6S2 12 2 12z"/><circle cx="12" cy="12" r="2.5"/>',
}


def icon(name: str) -> str:
    return f'<svg class="i" viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>'


def _auth_form(kind: str, pre: str, error: str = "") -> bytes:
    err = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    eye = '<button type="button" class="eye" aria-label="Show password">Show</button>'
    mark = f'<div class="mark">{icon("brain")}<span>{html.escape(names.PRODUCT)}</span></div>'
    if kind == "setup":
        inner = (f'{mark}<h1>Welcome. Set your panel password.</h1>'
                 f'<p class="muted">This is the first time the panel runs on this PC. Choose a password of at least {MIN_PASSWORD} '
                 f'characters. It is stored only as a salted hash on this PC, never anywhere else.</p>{err}'
                 f'<label>New password<span class="pw"><input type="password" name="password" autocomplete="new-password" required>{eye}</span></label>'
                 '<div class="meter" aria-hidden="true"><i></i></div><p class="muted" id="pwnote" aria-live="polite"></p>'
                 '<label>Type it again<input type="password" name="confirm" autocomplete="new-password" required></label>'
                 '<button class="btn primary" type="submit">Save password and continue</button>')
    else:
        inner = (f'{mark}<h1>Control panel</h1>'
                 f'<p class="muted">Welcome back. Enter the panel password to continue.</p>{err}'
                 f'<label>Password<span class="pw"><input type="password" name="password" autocomplete="current-password" '
                 f'required autofocus>{eye}</span></label><button class="btn primary" type="submit">Log in</button>'
                 '<p class="muted">This page only opens on this PC.</p>')
    body = (f'<main class="auth"><form method="post" action="/{kind}" class="card">'
            f'<input type="hidden" name="pre" value="{html.escape(pre)}">{inner}</form></main>')
    return _page(f"{names.PRODUCT} panel", body, scripts='<script src="/static/auth.js"></script>')


NAV = (("Now", None, None, None),
       ("dashboard", "home", "Dashboard", False), ("brain", "brain", "Brain", False),
       ("lessons", "rules", "Lessons", True),
       ("Control", None, None, None),
       ("control", "control", "Control", False), ("people", "people", "People", False),
       ("approvals", "approvals", "Approvals", True),
       ("History", None, None, None),
       ("files", "doc", "Files", True),
       ("rules", "rules", "Rules", True), ("settings", "settings", "Settings", True),
       ("activity", "activity", "Activity log", True))


def _index(csrf: str) -> bytes:
    nav = "".join(f'<span class="grp">{html.escape(k)}</span>' if ic is None else
                  f'<a href="#{k}" data-page="{k}" class="{"sec" if sec else "pri"}">{icon(ic)}'
                  f'<span>{html.escape(v)}</span></a>' for k, ic, v, sec in NAV)
    nav += f'<a href="/brain" target="_blank" rel="noopener" class="sec">{icon("doc")}<span>Bot brain page</span></a>'   # counts-only page, same login
    nav += f'<a href="#more" id="more" class="more">{icon("more")}<span>More</span></a>'
    body = (f'<header class="top"><span class="logo"><i id="beat" class="warn"></i>{html.escape(names.PRODUCT)}</span>'
            '<span class="sub" id="botline">control panel (this PC only)</span>'
            f'<button type="button" class="chip" id="palette-btn" aria-label="Search the panel">{icon("search")}'
            '<span class="lbl">Search</span><kbd>Ctrl K</kbd></button>'
            f'<button type="button" class="iconbtn" id="motion" aria-label="Turn motion off" aria-pressed="false" title="Motion on / off">{icon("motion")}</button>'
            f'<button type="button" class="iconbtn" id="theme" aria-label="Switch light or dark theme" title="Light / dark">{icon("theme")}</button>'
            '<form method="post" action="/logout" id="logout">'
            f'<input type="hidden" name="csrf" value="{html.escape(csrf)}"><button class="btn small" type="submit">Log out</button>'
            '</form></header><div class="wrap"><nav class="side" aria-label="Pages">' + nav + '</nav><main id="main">'
            '<div id="banner"></div><div id="view" aria-live="polite"><div class="skel"></div><div class="skel"></div></div></main></div>'
            '<div id="modal" class="modal hidden" role="dialog" aria-modal="true"></div>'
            '<div id="toasts" aria-live="polite"></div>')
    return _page(f"{names.PRODUCT} panel", body, csrf,
                 '<script src="/static/graph.js"></script><script src="/static/app.js"></script>')


class Handler(BaseHTTPRequestHandler):
    server_version = "zevbotpanel"
    sys_version = ""
    panel: Panel = None  # set by make_server

    # ---------- plumbing ----------
    def log_message(self, fmt, *args):     # never log query strings or bodies
        self.panel.log(f"{self.command} {self.path.split('?', 1)[0]} -> {args[1] if len(args) > 1 else ''}")

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8", headers=None, csp: str = CSP):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", csp)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")   # same-origin, not no-referrer: Chrome then sends a real Origin on form POSTs
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for k, v in (headers or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, data: dict, headers=None):
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                   headers)

    def _redirect(self, where: str, headers=None):
        self._send(303, b"", headers=[("Location", where)] + list(headers or []))

    def _cookie(self, name: str) -> str:
        c = cookies.SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return ""
        return c[name].value if name in c else ""

    @staticmethod
    def _set_cookie(name: str, value: str, max_age: int | None = None) -> tuple[str, str]:
        v = f"{name}={value}; Path=/; HttpOnly; SameSite=Strict"
        if max_age is not None:
            v += f"; Max-Age={max_age}"
        return ("Set-Cookie", v)

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.panel.hosts

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        site = self.headers.get("Sec-Fetch-Site")
        if origin == "null":               # a browser form POST under a strict referrer policy sends Origin: null;
            return site == "same-origin"   # trust it only with the browser-set (unforgeable) same-origin fetch mark
        if origin is not None and origin not in {f"http://{h}" for h in self.panel.hosts}:
            return False
        return site in (None, "same-origin", "none")

    def _body(self) -> bytes | None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n < 0 or n > MAX_BODY:
            if n > 0:                      # drain (up to a cap) before answering 413, so the client reads the reply and
                left = min(n, DRAIN_CAP)   # is not reset while it is still sending; then drop the connection
                while left > 0:
                    chunk = self.rfile.read(min(65536, left))
                    if not chunk:
                        break
                    left -= len(chunk)
            self.close_connection = True
            return None
        return self.rfile.read(n) if n else b""

    def _session(self):
        # a live-view poll (X-Poll: 1) reads the session but does not refresh its 30-minute idle timer
        return self.panel.auth.session(self._cookie(COOKIE), touch=self.headers.get("X-Poll") != "1")

    def _who(self, s) -> str:
        return f"panel session {s['id']}"

    # ---------- GET ----------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._host_ok():
            return self._send(421, b"Wrong host")
        path = urllib.parse.urlsplit(self.path).path
        if path in STATIC:
            name, ctype = STATIC[path]
            return self._send(200, (STATIC_DIR / name).read_bytes(), ctype)
        if path == "/favicon.ico":
            return self._send(404, b"")
        auth = self.panel.auth
        if path in ("/setup", "/login"):
            want = "login" if auth.has_password() else "setup"
            if path != "/" + want:
                return self._redirect("/" + want)
            if want == "login" and self._session():
                return self._redirect("/")
            pre = secrets.token_urlsafe(24)
            return self._send(200, _auth_form(want, pre), headers=[self._set_cookie(PRE_COOKIE, pre, 900)])
        s = self._session()
        if path == "/":
            if not auth.has_password():
                return self._redirect("/setup")
            if not s:
                return self._redirect("/login")
            return self._send(200, _index(s["csrf"]))
        if path == "/brain":   # the brain page (counts only), written by zevbot.brain.snapshot next to the panel state
            if not s:
                return self._redirect("/login")
            try:
                page = (Path(self.panel.state_dir).parent / "brain" / "brain.html").read_bytes()
            except OSError:
                return self._send(404, b"No brain page yet: run python -m zevbot.brain.snapshot")
            return self._send(200, page, csp=BRAIN_CSP)
        if path.startswith("/api/"):
            if not s:
                return self._json(401, {"error": "Logged out. Reload the page to log in again."})
            return self._api_get(path[5:], s, urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query))
        return self._send(404, b"Not found")

    def _api_get(self, view: str, s, qs=None):
        p = self.panel
        try:
            if view == "dashboard":
                data = p.status.dashboard()
            elif view == "people":
                people = p.cfg.people()
                held = p.held_counts()
                for row in people:
                    row["held"] = held.get(row["masked"], 0)
                data = {"people": people, "roles": list(PERSON_ROLES), "languages": list(LANGUAGES),
                        "reply_modes": list(REPLY_MODES), "confirm_approver": CONFIRM_APPROVER}
            elif view == "approvals":
                data = {"config": p.cfg.approvals_view(), "store": p.status.approvals_store(),
                        "confirm_approver": CONFIRM_APPROVER, "confirm_live": CONFIRM_LIVE}
            elif view == "rules":
                cfg = p.cfg.load()
                data = p.status.rules_view(p.cfg.people(cfg), lambda pid: p.cfg.jid_for(cfg, pid))
            elif view == "settings":
                data = {**p.cfg.settings_view(), "confirm_send": CONFIRM_SEND}
            elif view == "activity":
                data = {"entries": p.cfg.audit.read()}
            elif view == "brain":
                data = p.brain.snapshot()
            elif view == "lessons":
                data = p.lessons_view()
            elif view == "control":
                data = {**p.cfg.control_view(), "stopped": p.status.stopped(),
                        "restart_available": p.status.restart_available(), "confirm_send": CONFIRM_SEND,
                        "restart_result": p.status.restart_result()}
            elif view == "files":
                data = p.files.overview()
            elif view == "files/lookup":
                try:
                    p.files.allow(s["id"])
                    data = p.files.lookup((qs or {}).get("ref", [""])[0])
                except RateLimited as e:
                    return self._json(429, {"error": str(e)})
                except BadRef as e:
                    return self._json(400, {"error": str(e)})
            elif view == "meta":
                data = {"idle_minutes": IDLE_S // 60}
            else:
                return self._json(404, {"error": "Unknown page."})
        except ConfigError as e:
            return self._json(400, {"error": str(e)})
        data["restart_needed"] = p.restart_needed()
        return self._json(200, data)

    # ---------- POST ----------
    def _refuse(self, code: int, msg: bytes):
        """Answer a refused POST only after its (bounded) body is read or drained: replying while the client is still
        sending makes Windows abort the connection (WinError 10053) and the client never sees the refusal."""
        self._body()
        self.close_connection = True
        return self._send(code, msg)

    def do_POST(self):
        if not self._host_ok():
            return self._refuse(421, b"Wrong host")
        if not self._same_origin():
            return self._refuse(403, b"Cross-site request refused")
        path = urllib.parse.urlsplit(self.path).path
        body = self._body()
        if body is None:
            return self._send(413, b"Request too large")
        if path in ("/setup", "/login"):
            return self._auth_post(path[1:], body)
        s = self._session()
        if path == "/logout":
            form = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
            if s and secrets.compare_digest((form.get("csrf") or [""])[0] or self.headers.get("X-CSRF-Token", ""),
                                            s["csrf"]):
                self.panel.auth.logout(s["token"])
                self.panel.cfg.audit.write(self._who(s), "logged out")
            return self._redirect("/login", [self._set_cookie(COOKIE, "", 0)])
        if not path.startswith("/api/"):
            return self._send(404, b"Not found")
        if not s:
            return self._json(401, {"error": "Logged out. Reload the page to log in again."})
        if not secrets.compare_digest(self.headers.get("X-CSRF-Token", ""), s["csrf"]):
            return self._json(403, {"error": "Security token missing or wrong. Reload the page."})
        try:
            data = json.loads(body or b"{}")
        except ValueError:
            return self._json(400, {"error": "Bad request."})
        if not isinstance(data, dict):
            return self._json(400, {"error": "Bad request."})
        try:
            out = self._api_post(path[5:], data, s)
        except (ConfigError, ValueError) as e:
            return self._json(400, {"error": str(e)})
        if out is None:
            return self._json(404, {"error": "Unknown action."})
        out["restart_needed"] = self.panel.restart_needed()
        out["undo_id"] = self.panel.cfg.undo_info().get("id")   # what a toast's Undo must name (see ConfigService.undo)
        return self._json(200, out)

    def _auth_post(self, kind: str, body: bytes):
        form = urllib.parse.parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
        get = lambda k: (form.get(k) or [""])[0]  # noqa: E731
        pre_cookie = self._cookie(PRE_COOKIE)
        fresh = secrets.token_urlsafe(24)
        hdr = [self._set_cookie(PRE_COOKIE, fresh, 900)]
        if not pre_cookie or not secrets.compare_digest(get("pre"), pre_cookie):
            return self._send(403, _auth_form(kind, fresh, "The form expired. Please try again."), headers=hdr)
        auth, audit = self.panel.auth, self.panel.cfg.audit
        try:
            if kind == "setup":
                auth.set_password(get("password"), get("confirm"))
                audit.write("panel", "password set")
            elif not auth.has_password():
                return self._redirect("/setup")
            s = auth.login(get("password"))
        except AuthError as e:
            if kind == "login":
                audit.write("panel", "login failed", str(e).split(".")[0])
            code = 400 if kind == "setup" else 401
            return self._send(code, _auth_form(kind, fresh, str(e)), headers=hdr)
        audit.write(self._who(s), "logged in")
        return self._redirect("/", [self._set_cookie(COOKIE, s["token"]), self._set_cookie(PRE_COOKIE, "", 0)])

    def _api_post(self, action: str, d: dict, s) -> dict | None:
        p, who = self.panel, self._who(s)
        cfgsvc, st = p.cfg, p.status
        changed = True
        if action == "person/add":
            res = {"id": cfgsvc.add_person(d.get("name"), d.get("number"), d.get("role"), d.get("language"), who)}
        elif action == "person/edit":
            res = {"id": cfgsvc.edit_person(d.get("id"), d.get("name"), d.get("number"), d.get("role"),
                                            d.get("language"), who, d.get("confirm"))}
        elif action == "person/disable":
            cfgsvc.set_disabled(d.get("id"), d.get("disabled") is True, who)
            res = {}
        elif action == "person/reply_mode":
            pending = p.restart_needed()             # a restart may already be waiting (earlier change, earlier panel run)
            cfgsvc.set_reply_mode(d.get("id"), d.get("mode"), who)
            changed = False              # the pilot re-reads reply modes live: no restart needed for this one
            if not pending:
                p.mark_live()
            res = {}
        elif action == "control/set":
            cfgsvc.set_setting(d.get("key"), d.get("value"), d.get("confirm"), who)
            res = {}
        elif action == "control/undo":
            if not d.get("confirm"):
                raise ValueError("Please confirm.")
            info = cfgsvc.undo_info()
            live_only = info.get("keys") == ["reply_modes"]       # undoing a reply-mode change is live too
            pending = p.restart_needed()
            res = {"undone": cfgsvc.undo(who, d.get("confirm"), d.get("expect"))}
            if live_only:
                changed = False
                if not pending:
                    p.mark_live()
        elif action == "person/remove":
            cfgsvc.remove_person(d.get("id"), who)
            res = {}
        elif action == "person/reveal":
            changed = False
            res = {"number": cfgsvc.reveal(d.get("id"), who)}
        elif action == "approvals/approver":
            cfgsvc.set_approver(d.get("which"), d.get("number"), d.get("confirm"), who)
            res = {}
        elif action == "approvals/mode":
            cfgsvc.set_approvals_mode(d.get("mode"), d.get("confirm"), who)
            res = {}
        elif action == "settings/flags":
            cfgsvc.set_flags(d.get("SEND_ENABLED"), d.get("DRY_RUN"), d.get("confirm"), who)
            res = {}
        elif action == "settings/limits":
            cfgsvc.set_limits(d.get("rate_max"), d.get("rate_window_s"), d.get("daily_cap"), who)
            res = {}
        elif action == "bot/stop":
            changed = False
            stop = d.get("stop") is True
            if d.get("confirm") is not True:
                raise ValueError("Please confirm.")
            st.set_stopped(stop)
            cfgsvc.audit.write(who, "bot stopped (STOP_BOT created)" if stop else "bot started (STOP_BOT removed)")
            res = {"stopped": st.stopped()}
        elif action == "bot/restart":
            changed = False
            if d.get("confirm") is not True:
                raise ValueError("Please confirm.")
            try:
                st.restart()
            except RuntimeError:
                raise ValueError("Restart is not available here. Restart the bot with the boot scripts.") from None
            cfgsvc.audit.write(who, "bot restart requested")
            p.changed_this_run = False
            res = {}
        elif action in ("suggestion/approve", "suggestion/reject"):
            changed = False
            r = st.decide_suggestion(str(d.get("id") or ""), action.endswith("approve"))
            cfgsvc.audit.write(who, f"suggestion {r['result'].replace('_', ' ')}", f"\"{r['phrase']}\"")
            res = {"result": r["result"]}
        elif action == "rule/remove":
            changed = False
            cfg = cfgsvc.load()
            jid = cfgsvc.jid_for(cfg, d.get("id"))
            st.remove_rule(jid, str(d.get("phrase") or ""))
            cfgsvc.audit.write(who, "rule removed", f"\"{str(d.get('phrase'))[:80]}\"")
            res = {}
        elif action in ("lesson/approve", "lesson/reject", "lesson/delete"):
            changed = False
            verb = action.split("/")[1]
            lid = str(d.get("id") or "")
            if verb == "delete" and d.get("confirm") is not True:
                raise ValueError("Please confirm.")
            try:
                done = (LS.delete(p.lessons_path(), lid) if verb == "delete" else
                        LS.set_status(p.lessons_path(), lid, "approved" if verb == "approve" else "rejected"))
            except OSError:
                raise ValueError("The lessons file is busy. Nothing was changed; try again.") from None
            if not done:
                raise ValueError("That lesson is no longer there. Reload the page.")
            cfgsvc.audit.write(who, f"lesson {dict(approve='approved', reject='rejected', delete='deleted')[verb]}")
            res = {}
        elif action == "banned/save":
            changed = False
            n = st.set_banned(d.get("text"))
            cfgsvc.audit.write(who, "banned phrases saved", f"{n} phrases")
            res = {"count": n}
        else:
            return None
        if changed:
            p.changed_this_run = True
        return res


class _ExclusiveServer(ThreadingHTTPServer):
    """A second panel on the same port must FAIL to bind (and exit), never share the port: HTTPServer's default
    SO_REUSEADDR lets a second listener bind on Windows. Windows gets SO_EXCLUSIVEADDRUSE instead."""
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(panel: Panel, host: str = HOST) -> ThreadingHTTPServer:
    if host != HOST:
        raise NonLoopbackBind("The panel only listens on 127.0.0.1.")
    if not isinstance(panel.port, int) or not 0 <= panel.port < 65536:
        raise ValueError("port out of range")
    handler = type("PanelHandler", (Handler,), {"panel": panel})
    srv = _ExclusiveServer((HOST, panel.port), handler)
    srv.daemon_threads = True
    if panel.port == 0:          # tests: random free port, Host check follows the real one
        panel.port = srv.server_address[1]
        panel.hosts = {f"127.0.0.1:{panel.port}", f"localhost:{panel.port}"}
    return srv


def serve_in_thread(panel: Panel) -> tuple[ThreadingHTTPServer, threading.Thread]:
    srv = make_server(panel)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t


assert set(PERSON_ROLES) <= R.ROLES
