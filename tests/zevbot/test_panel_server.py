"""Panel HTTP server end to end on a random 127.0.0.1 port: password setup, login, lockout, CSRF,
Host check, bind refusal, session expiry, people API, STOP_BOT, suggestions, approvals adapter.
Offline: synthetic config in a temp folder, stub bridge factory, no-proxy opener, no real bot."""
from __future__ import annotations

import http.client
import json
import re
import shutil
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from zevbot.bridge import BridgeError
from zevbot.panel import auth as A
from zevbot.panel.server import NonLoopbackBind, Panel, make_server, serve_in_thread
from zevbot.state import hash_id
from tests.zevbot.test_panel_config import FULL_DIGITS, SITE, synthetic_config

PASSWORD = "correct horse battery"


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


class DownBridge:
    def __init__(self, *a):
        pass

    def health(self):
        raise BridgeError("health_unreachable:URLError")


class Client:
    """Minimal cookie-keeping client over http.client (no proxy can be involved)."""

    def __init__(self, port, host_header=None):
        self.port = port
        self.host = f"127.0.0.1:{port}" if host_header is None else host_header
        self.cookies: dict[str, str] = {}
        self.csrf = ""

    def req(self, method, path, body=None, headers=None, form=None):
        hdr = {"Host": self.host}
        if self.cookies:
            hdr["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            hdr["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
            hdr["Content-Type"] = "application/json"
        hdr.update(headers or {})
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            con.request(method, path, body=body, headers=hdr)
            r = con.getresponse()
            data = r.read()
            for k, v in r.getheaders():
                if k.lower() == "set-cookie":
                    name, _, rest = v.partition("=")
                    value = rest.split(";", 1)[0]
                    if "Max-Age=0" in v:
                        self.cookies.pop(name, None)
                    else:
                        self.cookies[name] = value
            return r.status, dict((k.lower(), v) for k, v in r.getheaders()), data
        finally:
            con.close()

    def form_pre(self, path):
        st, _, body = self.req("GET", path)
        m = re.search(rb'name="pre" value="([^"]+)"', body)
        return m.group(1).decode() if m else ""

    def setup(self, pw=PASSWORD, confirm=None):
        pre = self.form_pre("/setup")
        return self.req("POST", "/setup", form={"pre": pre, "password": pw, "confirm": confirm or pw})

    def login(self, pw=PASSWORD):
        pre = self.form_pre("/login")
        return self.req("POST", "/login", form={"pre": pre, "password": pw})

    def load_csrf(self):
        st, _, body = self.req("GET", "/")
        m = re.search(rb'<meta name="csrf" content="([^"]+)"', body)
        self.csrf = m.group(1).decode() if m else ""
        return st

    def get(self, view):
        st, _, body = self.req("GET", "/api/" + view)
        return st, json.loads(body or b"{}")

    def post(self, action, data, csrf=True):
        h = {"X-CSRF-Token": self.csrf} if csrf else {}
        st, _, body = self.req("POST", "/api/" + action, body=data, headers=h)
        return st, json.loads(body or b"{}")


class ExclusiveBindTests(unittest.TestCase):
    def test_a_second_panel_cannot_bind_the_same_port(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp(prefix="excl-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = tmp / "c.json"
        cfg.write_text("{}")
        first = Panel(cfg, tmp / "s1", tmp, tmp, 0)
        srv = make_server(first)
        self.addCleanup(srv.server_close)
        second = Panel(cfg, tmp / "s2", tmp, tmp, first.port)
        with self.assertRaises(OSError):
            make_server(second)

    def test_the_server_class_is_exclusive(self):
        from zevbot.panel.server import _ExclusiveServer
        self.assertFalse(_ExclusiveServer.allow_reuse_address)


class PanelCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panelsrv-"))
        self.repo = self.tmp / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        self.sessions = self.tmp / "sessions"
        self.sessions.mkdir()
        cfg = synthetic_config()
        cfg["profiles"] = {"paths": {"profiles": str(self.tmp / "profiles"), "banned": str(self.tmp / "banned.txt")}}
        self.cfg_path = self.tmp / "config.local.json"
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        self.state = self.tmp / "panel_state"
        self.clock = Clock()
        self.spawned = []
        self.panel = Panel(self.cfg_path, self.state, self.repo, self.sessions, 0, clock=self.clock,
                           iterations=1000, bridge_factory=DownBridge, runner=self.spawned.append)
        self.srv, self.thread = serve_in_thread(self.panel)
        self.c = Client(self.panel.port)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def logged_in(self) -> Client:
        st, _, _ = self.c.setup()
        self.assertEqual(st, 303)
        self.assertEqual(self.c.load_csrf(), 200)
        self.assertTrue(self.c.csrf)
        return self.c

    def cfg(self):
        return json.loads(self.cfg_path.read_text(encoding="utf-8"))


class AuthTests(PanelCase):
    def test_first_run_setup_then_login(self):
        st, h, _ = self.c.req("GET", "/")
        self.assertEqual((st, h["location"]), (303, "/setup"))
        st, _, body = self.c.setup("short", "short")
        self.assertEqual(st, 400)
        self.assertIn(b"at least", body)
        st, h, _ = self.c.setup()
        self.assertEqual(st, 303)
        cookie = h["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        rec = json.loads((self.state / "password.json").read_text())
        self.assertEqual(rec["algo"], "pbkdf2_sha256")
        self.assertNotIn(PASSWORD, json.dumps(rec))
        self.assertEqual(len(bytes.fromhex(rec["salt"])), 16)
        # setup cannot be redone once a password exists
        st, h, _ = self.c.req("GET", "/setup")
        self.assertEqual(h.get("location"), "/login")
        fresh = Client(self.panel.port)
        st, _, _ = fresh.login("wrong password!")
        self.assertEqual(st, 401)
        st, h, _ = fresh.login()
        self.assertEqual((st, h["location"]), (303, "/"))
        self.assertEqual(fresh.load_csrf(), 200)

    def test_setup_form_from_chrome_with_null_origin(self):
        # the exact live failure: Chrome's /setup form POST with Origin null (24 Nov, POST /setup -> 403)
        pre = self.c.form_pre("/setup")
        form = {"pre": pre, "password": PASSWORD, "confirm": PASSWORD}
        st, _, _ = self.c.req("POST", "/setup", form=form, headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st, 403)
        self.assertFalse((self.state / "password.json").exists())
        st, h, _ = self.c.req("POST", "/setup", form=form, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
        self.assertEqual((st, h.get("location")), (303, "/"))
        self.assertTrue((self.state / "password.json").exists())

    def test_login_form_needs_pre_token(self):
        self.c.setup()
        fresh = Client(self.panel.port)
        st, _, _ = fresh.req("POST", "/login", form={"pre": "forged", "password": PASSWORD})
        self.assertEqual(st, 403)
        self.assertNotIn("zevbotpanel", fresh.cookies)

    def test_lockout_after_five_failures(self):
        self.c.setup()
        fresh = Client(self.panel.port)
        for _ in range(5):
            st, _, _ = fresh.login("wrong password!")
            self.assertEqual(st, 401)
        st, _, body = fresh.login()           # right password, still locked
        self.assertEqual(st, 401)
        self.assertIn(b"Too many", body)
        self.clock.t += 14 * 60
        self.assertEqual(fresh.login()[0], 401)
        self.clock.t += 2 * 60
        self.assertEqual(fresh.login()[0], 303)

    def test_session_idle_expiry_and_logout(self):
        c = self.logged_in()
        self.assertEqual(c.get("settings")[0], 200)
        self.clock.t += A.IDLE_S - 5
        self.assertEqual(c.get("settings")[0], 200)     # activity resets the idle timer
        self.clock.t += A.IDLE_S + 1
        self.assertEqual(c.get("settings")[0], 401)
        c.login()
        c.load_csrf()
        st, h, _ = c.req("POST", "/logout", form={"csrf": c.csrf})
        self.assertEqual(st, 303)
        self.assertEqual(c.get("settings")[0], 401)

    def test_unauthenticated_api_refused(self):
        self.c.setup()
        fresh = Client(self.panel.port)
        self.assertEqual(fresh.get("people")[0], 401)
        self.assertEqual(fresh.post("person/add", {"name": "x"}, csrf=False)[0], 401)


class SecurityTests(PanelCase):
    def test_csrf_required(self):
        c = self.logged_in()
        st, _ = c.post("settings/limits", {"rate_max": 6, "rate_window_s": 60, "daily_cap": 100}, csrf=False)
        self.assertEqual(st, 403)
        st, _, _ = c.req("POST", "/api/settings/limits", body={"rate_max": 6}, headers={"X-CSRF-Token": "nope"})
        self.assertEqual(st, 403)
        self.assertEqual(self.cfg()["rate_limit"]["max"], 5)
        st, _ = c.post("settings/limits", {"rate_max": 6, "rate_window_s": 60, "daily_cap": 100})
        self.assertEqual(st, 200)
        self.assertEqual(self.cfg()["rate_limit"]["max"], 6)

    def test_cross_origin_refused(self):
        c = self.logged_in()
        st, _, _ = c.req("POST", "/api/settings/limits", body={}, headers={"X-CSRF-Token": c.csrf,
                                                                          "Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, _, _ = c.req("POST", "/api/settings/limits", body={}, headers={"X-CSRF-Token": c.csrf,
                                                                          "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st, 403)

    def test_browser_form_post_with_null_origin(self):
        # live bug 24 Nov: Chrome sent "Origin: null" on the /setup form POST (Referrer-Policy no-referrer) and the
        # panel answered "Cross-site request refused"; a same-origin fetch mark must let it through
        c = self.logged_in()
        st, _, _ = c.req("POST", "/api/settings/limits", body={"rate_max": 6, "rate_window_s": 60, "daily_cap": 100},
                         headers={"X-CSRF-Token": c.csrf, "Origin": "null", "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(st, 200)
        for site in (None, "cross-site", "same-site", "none"):
            h = {"X-CSRF-Token": c.csrf, "Origin": "null"}
            if site:
                h["Sec-Fetch-Site"] = site
            st, _, _ = c.req("POST", "/api/settings/limits", body={}, headers=h)
            self.assertEqual(st, 403, site)

    def test_referrer_policy_lets_browsers_send_origin(self):
        _, hdrs, _ = Client(self.panel.port).req("GET", "/setup")
        self.assertEqual(dict((k.lower(), v) for k, v in hdrs.items()).get("referrer-policy"), "same-origin")

    def test_refused_post_with_body_is_answered_not_reset(self):
        # live flake 24 Nov (WinError 10053): the 403 went out before the form body was read, so the client was reset
        c = self.logged_in()
        big = {"note": "x" * 500000}   # big enough to outlast the socket buffers: the old code reset the client (10053)
        for _ in range(5):
            st, _, _ = c.req("POST", "/api/settings/limits", body=big, headers={"X-CSRF-Token": c.csrf,
                                                                                  "Origin": "http://evil.example"})
            self.assertEqual(st, 403)
            st, _, _ = Client(self.panel.port, host_header="evil.example").req("POST", "/login", form=big)
            self.assertEqual(st, 421)

    def test_host_header_rejected(self):
        for host in ("evil.example", f"evil.example:{self.panel.port}", "127.0.0.1:1", "192.168.1.5:8095", ""):
            bad = Client(self.panel.port, host_header=host)
            self.assertEqual(bad.req("GET", "/")[0], 421, host)
            self.assertEqual(bad.req("POST", "/login", form={})[0], 421, host)
        ok = Client(self.panel.port, host_header=f"localhost:{self.panel.port}")
        self.assertEqual(ok.req("GET", "/")[0], 303)

    def test_non_loopback_bind_refused(self):
        p = Panel(self.cfg_path, self.state, self.repo, self.sessions, 0, iterations=1000)
        for host in ("0.0.0.0", "", "localhost", "::", "192.168.1.5"):
            with self.assertRaises(NonLoopbackBind):
                make_server(p, host)

    def test_headers_and_static_whitelist(self):
        st, h, _ = self.c.req("GET", "/setup")
        self.assertIn("default-src 'none'", h["content-security-policy"])
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
        self.assertEqual(h["x-frame-options"], "DENY")
        self.assertEqual(h["cache-control"], "no-store")
        self.assertEqual(self.c.req("GET", "/static/app.js")[0], 200)
        for path in ("/static/", "/static/../server.py", "/static/server.py", "/static/%2e%2e/auth.py", "/etc/passwd"):
            self.assertEqual(self.c.req("GET", path)[0], 404, path)

    def test_body_limit(self):
        c = self.logged_in()
        st, _, _ = c.req("POST", "/api/banned/save", body=b"x" * (70 * 1024),
                         headers={"X-CSRF-Token": c.csrf, "Content-Type": "application/json"})
        self.assertEqual(st, 413)

    def test_oversize_body_gets_a_clean_413_every_time_not_a_reset(self):
        """The server drains the oversize body before answering, so the client always reads the 413 (this used to be a
        flaky connection reset on Windows)."""
        c = self.logged_in()
        for size in (70 * 1024, 300 * 1024, 900 * 1024) * 3:
            st, _, body = c.req("POST", "/api/banned/save", body=b"x" * size,
                                headers={"X-CSRF-Token": c.csrf, "Content-Type": "application/json"})
            self.assertEqual(st, 413, size)
            self.assertIn(b"too large", body)
        self.assertEqual(c.get("meta")[0], 200)            # the panel is fine afterwards


class PagesTests(PanelCase):
    def test_people_flow_and_masking(self):
        c = self.logged_in()
        st, d = c.get("people")
        self.assertEqual(st, 200)
        raw = json.dumps(d)
        for digits in FULL_DIGITS:
            self.assertNotIn(digits, raw)
        self.assertIn("owner", d["roles"])
        st, r = c.post("person/add", {"name": "Dina", "number": "+971 50 000 0077", "role": "dc", "language": "English"})
        self.assertEqual(st, 200, r)
        self.assertTrue(r["restart_needed"])
        st, r = c.post("person/add", {"name": "Bad", "number": "123", "role": "dc", "language": "English"})
        self.assertEqual(st, 400)
        self.assertIn("error", r)
        pid = r and next(p["id"] for p in c.get("people")[1]["people"] if p["name"] == "Dina")
        self.assertEqual(c.post("person/disable", {"id": pid, "disabled": True})[0], 200)
        cfg = self.cfg()
        self.assertNotIn("971500000077@s.whatsapp.net", cfg["allowed_senders"])
        self.assertEqual(c.post("person/edit", {"id": pid, "name": "Dina", "number": "", "role": "director",
                                                "language": "Arabic"})[0], 200)
        st, r = c.post("person/reveal", {"id": pid})
        self.assertEqual(r["number"], "+971500000077")
        self.assertEqual(c.post("person/remove", {"id": pid})[0], 200)
        self.assertNotIn("971500000077@s.whatsapp.net", self.cfg()["roles"])
        st, log = c.get("activity")
        raw = json.dumps(log)
        self.assertNotIn("971500000077", raw)
        actions = [e["action"] for e in log["entries"]]
        for a in ("person added", "person disabled", "person changed", "number revealed", "person removed"):
            self.assertIn(a, actions)
        self.assertEqual(len(list((self.state / "backups").glob("*.json"))), 4)
        self.assertNotIn("971500000077", (self.state / "audit.jsonl").read_text(encoding="utf-8"))

    def test_settings_and_approvals_confirmations(self):
        c = self.logged_in()
        st, r = c.post("settings/flags", {"SEND_ENABLED": True, "DRY_RUN": True, "confirm": ""})
        self.assertEqual(st, 400)
        self.assertIs(self.cfg()["SEND_ENABLED"], False)
        self.assertEqual(c.post("settings/flags", {"SEND_ENABLED": True, "DRY_RUN": True, "confirm": "SEND"})[0], 200)
        self.assertIs(self.cfg()["SEND_ENABLED"], True)
        st, d = c.get("approvals")
        self.assertEqual(d["config"]["mode"], "test")
        self.assertEqual(d["config"]["cm"], "***0001")
        # the approvals engine may or may not be installed; with a temp config there are never passes
        self.assertIsInstance(d["store"].get("installed"), bool)
        self.assertEqual(d["store"].get("passes"), [])
        self.assertEqual(c.post("approvals/mode", {"mode": "live", "confirm": "live"})[0], 400)
        self.assertEqual(c.post("approvals/approver", {"which": "cm", "number": "+971500000004"})[0], 400)
        self.assertEqual(c.post("approvals/mode", {"mode": "live", "confirm": "LIVE"})[0], 200)
        self.assertEqual(c.post("approvals/approver", {"which": "cm", "number": "+971500000004",
                                                       "confirm": "CHANGE"})[0], 200)
        cfg = self.cfg()
        self.assertEqual((cfg["approvals"]["mode"], cfg["approvals"]["cm_jid"]), ("live", SITE))

    def test_renumbering_the_cm_and_re_person_needs_the_word(self):
        c = self.logged_in()
        self.assertEqual(c.post("approvals/approver", {"which": "cm", "number": "+971500000004",
                                                       "confirm": "CHANGE"})[0], 200)
        self.assertEqual(c.post("approvals/approver", {"which": "re", "number": "+971500000004",
                                                       "confirm": "CHANGE"})[0], 200)
        st, d = c.get("people")
        self.assertEqual(d["confirm_approver"], "CHANGE")
        p = next(x for x in d["people"] if x["cm_and_re"])
        body = {"id": p["id"], "name": p["name"], "number": "+971500000077", "role": p["role"], "language": ""}
        self.assertEqual(c.post("person/edit", body)[0], 400)
        self.assertEqual(c.post("person/edit", {**body, "confirm": "CHANGE"})[0], 200)
        self.assertEqual(self.cfg()["approvals"]["re_jid"], "971500000077@s.whatsapp.net")
        js = (Path(__file__).resolve().parents[2] / "zevbot" / "panel" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("p.cm_and_re", js)

    def test_approvals_store_present(self):
        store = self.tmp / "approvals"
        store.mkdir()
        now = self.clock()
        (store / "passes.json").write_text(json.dumps({"passes": {
            "GP-1": {"id": "GP-1", "state": "await_cm", "created": now - 7200, "requester": SITE,
                     "sent": {"cm": now - 3600}},
            "GP-2": {"id": "GP-2", "state": "done", "created": now - 7200, "requester": SITE, "sent": {}}}}))
        cfg = self.cfg()
        cfg["approvals"]["store_dir"] = str(store)
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        c = self.logged_in()
        st, d = c.get("approvals")
        self.assertEqual(len(d["store"]["passes"]), 1)
        p = d["store"]["passes"][0]
        self.assertEqual((p["id"], p["waiting_h"], p["expires_in_h"], p["requester"]), ("GP-1", 1.0, 23.0, "***0004"))
        self.assertNotIn("971500000004", json.dumps(d))

    def test_stop_bot_toggle(self):
        c = self.logged_in()
        stop = self.repo / "STOP_BOT"
        self.assertEqual(c.post("bot/stop", {"stop": True})[0], 400)       # needs confirm
        self.assertFalse(stop.exists())
        st, r = c.post("bot/stop", {"stop": True, "confirm": True})
        self.assertEqual((st, r["stopped"]), (200, True))
        self.assertTrue(stop.exists())
        self.assertTrue(c.get("dashboard")[1]["stopped"])
        st, r = c.post("bot/stop", {"stop": False, "confirm": True})
        self.assertFalse(stop.exists())

    def test_dashboard_without_bot(self):
        c = self.logged_in()
        st, d = c.get("dashboard")
        self.assertEqual(st, 200)
        self.assertIsNone(d["processes"])
        self.assertFalse(d["bridge"]["reachable"])
        self.assertIsNone(d["counts"])
        self.assertFalse(d["restart_available"])
        self.assertEqual(c.post("bot/restart", {"confirm": True})[0], 400)
        self.assertEqual(self.spawned, [])

    def test_dashboard_counts_and_restart(self):
        from zevbot.state import StateStore
        s = StateStore(self.sessions / "pilot_state.db", clock=self.clock)
        s.mark_seen("971500000004@s.whatsapp.net", "m1")
        s.outbox_insert("k1", "***0004", "sent")
        s.outbox_insert("k2", "***0004", "unknown")
        s.close()
        (self.repo / "state").mkdir()
        (self.repo / "state" / "pids.json").write_text(json.dumps({"bridge": None, "pilot": None}))
        for n in ("start_all.ps1", "stop_all.ps1"):
            (self.repo / "scripts" / n).write_text("# stub")
        c = self.logged_in()
        d = c.get("dashboard")[1]
        self.assertEqual((d["counts"]["messages_today"], d["counts"]["replies_today"], d["counts"]["unknown"]),
                         (1, 1, 1))
        self.assertEqual(d["processes"], {"bridge": False, "pilot": False})
        self.assertTrue(d["restart_available"])
        self.assertEqual(c.post("bot/restart", {"confirm": True})[0], 200)
        self.assertEqual(len(self.spawned), 1)
        self.assertIn("stop_all.ps1", self.spawned[0][-1])

    def test_suggestions_rules_and_banned(self):
        key = b"k" * 32
        (self.sessions / ".idkey").write_bytes(key)
        site_key = hash_id(key, "dc-topic:" + SITE)
        prof = self.tmp / "profiles"
        prof.mkdir()
        (prof / "_pending_suggestions.json").write_text(json.dumps({"pending": [
            {"date": "2026-11-01", "phrase": "always write the quantity first", "sender_key": site_key, "role": "site"},
            {"date": "2026-11-02", "phrase": "never use emojis", "sender_key": site_key, "role": "site"},
            {"date": "2026-11-03", "phrase": "always send it to the group", "sender_key": site_key, "role": "site"}]}))
        c = self.logged_in()
        st, d = c.get("rules")
        self.assertEqual(st, 200)
        self.assertEqual([s["from"] for s in d["suggestions"]], ["Store"] * 3)
        ids = [s["id"] for s in d["suggestions"]]
        self.assertEqual(c.post("suggestion/approve", {"id": ids[0]})[1]["result"], "rule_recorded")
        self.assertEqual(c.post("suggestion/reject", {"id": ids[1]})[0], 200)
        st, r = c.post("suggestion/approve", {"id": ids[2]})          # protected area: refused, stays pending
        self.assertEqual(st, 400)
        rules = json.loads((prof / site_key / "rules.json").read_text())["rules"]
        self.assertEqual([r["phrase"] for r in rules], ["always write the quantity first"])
        pending = json.loads((prof / "_pending_suggestions.json").read_text())["pending"]
        self.assertEqual([p["phrase"] for p in pending], ["always send it to the group"])
        d = c.get("rules")[1]
        site = next(p for p in d["people"] if p["name"] == "Store")
        self.assertEqual(site["rules"][0]["phrase"], "always write the quantity first")
        self.assertEqual(c.post("rule/remove", {"id": site["id"], "phrase": "always write the quantity first"})[0], 200)
        self.assertEqual(json.loads((prof / site_key / "rules.json").read_text())["rules"], [])
        st, r = c.post("banned/save", {"text": "# comment\nas an AI\n\n  certainly!  \n"})
        self.assertEqual((st, r["count"]), (200, 2))
        self.assertEqual(c.get("rules")[1]["banned"], ["as an AI", "certainly!"])

    def test_rules_page_without_profiles(self):
        cfg = self.cfg()
        del cfg["profiles"]
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        c = self.logged_in()
        st, d = c.get("rules")
        self.assertEqual((st, d["enabled"]), (200, False))
        self.assertEqual(c.post("banned/save", {"text": "x"})[0], 400)


if __name__ == "__main__":
    unittest.main()
