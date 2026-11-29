"""Panel UX upgrade: the shell, design system, search palette, reply-mode controls, friendly errors, designed auth screens.
Markup and source checks plus the new dashboard fields. Synthetic data only."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.zevbot.test_panel_server import PanelCase

STATIC = Path(__file__).resolve().parents[2] / "zevbot" / "panel" / "static"
JS = {n: (STATIC / n).read_text(encoding="utf-8") for n in ("app.js", "graph.js", "theme.js", "auth.js")}
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
NODE = shutil.which("node")


class SourceTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "node not installed")
    def test_every_script_parses(self):
        for name in JS:
            r = subprocess.run([NODE, "--check", str(STATIC / name)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")

    def test_no_external_resources_anywhere(self):
        for name, src in {**JS, "app.css": CSS}.items():
            for url in re.findall(r"https?://[^\s\"'`)]+", src):
                self.assertTrue(url.startswith("http://www.w3.org/2000/svg"), f"{name}: {url}")
        self.assertNotIn("@import", CSS)
        self.assertNotIn("url(", CSS)

    def test_themes_and_reduced_motion_are_in_the_design_system(self):
        self.assertIn('[data-theme="dark"]', CSS)
        self.assertNotIn("prefers-color-scheme", CSS)                    # light is the default; dark only when chosen
        self.assertIn("prefers-reduced-motion:reduce", CSS)
        self.assertIn("@media (max-width:820px)", CSS)                   # phone layout
        self.assertIn("localStorage", JS["theme.js"])
        self.assertIn("try", JS["theme.js"])                              # storage can throw

    def test_phone_numbers_are_never_shown_or_revealed(self):
        self.assertNotIn("person/reveal", JS["app.js"])
        self.assertNotIn("reveal", JS["app.js"].lower())

    def test_no_browser_alerts_a_refusal_says_why_in_words(self):
        self.assertNotIn("alert(", JS["app.js"])
        for status in ("403", "413", "421", "429", "500"):
            self.assertIn(status + ":", JS["app.js"])
        self.assertIn("Cannot reach the panel", JS["app.js"])
        self.assertIn("Nothing was changed", JS["app.js"])

    def test_reply_mode_is_a_segmented_one_tap_control_with_undo(self):
        src = JS["app.js"]
        self.assertIn('cls: "seg"', src)
        self.assertIn("aria-pressed", src)
        for m in ("normal", "commands_only", "silent"):
            self.assertIn(f'"{m}"', src)
        self.assertIn('label: "Undo"', src)
        self.assertIn("Silent also ignores their sign and approve orders", src)     # the owner / admin warning stays

    def test_the_palette_searches_pages_settings_and_people_with_the_keyboard(self):
        src = JS["app.js"]
        for needle in ("ArrowDown", "ArrowUp", "Enter", "Escape", 'e.ctrlKey || e.metaKey', 'api("control"', 'api("people"',
                       "zevbotpanel_focus", "Set \" + "):
            self.assertIn(needle, src, needle)

    def test_control_board_has_live_search_and_empty_state(self):
        src = JS["app.js"]
        self.assertIn("Search every setting", src)
        self.assertIn("No setting matches that", src)

    def test_background_polls_do_not_keep_the_session_alive(self):
        self.assertIn('api("dashboard", undefined, true)', JS["app.js"])        # the header heartbeat
        self.assertIn('api("control", undefined, true)', JS["app.js"])

    def test_graph_follows_the_theme(self):
        self.assertIn("themechange", JS["graph.js"])
        self.assertIn("themechange", JS["app.js"])


EMOJI = re.compile("[\u2190-\u21ff\u2300-\u23ff\u25a0-\u27bf\u2b00-\u2bff\U0001F000-\U0001FAFF]")


def has_emoji_escape(src: str) -> bool:
    return bool(re.search(r"\\u(D83[CDE]|2[0-9A-F]{3}|23[0-9A-F]{2})", src)) or bool(EMOJI.search(src))


class CalmDesignTests(unittest.TestCase):
    def test_none_of_the_loud_effects_are_left(self):
        for bad in ("conic-gradient", "backdrop-filter", "@property", "animation-timeline", "linear(0,", "color-mix(",
                    "linear-gradient(135deg", "text-shadow", "blur(", "--mx", "container-type"):
            self.assertNotIn(bad, CSS, bad)
        self.assertNotIn("shadowBlur", JS["graph.js"])                   # no glow on the graph
        self.assertNotIn("createRadialGradient", JS["graph.js"])
        self.assertNotRegex(CSS, r"box-shadow:[^;]*\d+px\s+\d+px\s+\d+px\s+rgba\(\d+,\s*\d+,\s*\d+,\s*\.(?:[3-9])")   # no heavy drop shadows

    def test_no_emoji_anywhere_icons_are_inline_line_svg(self):
        self.assertFalse(has_emoji_escape(JS["app.js"]))
        self.assertFalse(has_emoji_escape(JS["graph.js"]))
        self.assertFalse(has_emoji_escape(CSS))
        from zevbot.panel import server
        page = server._index("x").decode("utf-8")
        auth = server._auth_form("login", "p").decode("utf-8") + server._auth_form("setup", "p").decode("utf-8")
        for markup in (page, auth):
            self.assertFalse(EMOJI.search(markup))
        self.assertGreaterEqual(page.count("<svg"), 12)
        self.assertIn("stroke-width:1.5", CSS)                            # one consistent 1.5 px stroke
        self.assertNotIn("<img", page)

    def test_one_accent_status_is_a_dot_not_a_coloured_box(self):
        self.assertEqual(len(re.findall(r"--accent:", CSS)), 2)            # light + dark, one accent
        self.assertIn(".pill.ok::before", CSS)                            # status = small dot
        self.assertNotRegex(CSS, r"background:var\(--(?:ok|red|amber)-bg")      # no tinted status boxes
        self.assertIn(".seg button[aria-pressed=\"true\"]{background:var(--accent)", CSS)   # the selected state uses the accent

    def test_type_and_layout_are_plain(self):
        self.assertIn('Inter,"Segoe UI Variable Text"', CSS)               # system stack; Inter only if installed locally
        self.assertIn('"tnum" 1', CSS)                                    # tabular numbers
        self.assertNotIn("@font-face", CSS)
        self.assertIn(".figures", CSS)                                    # four numbers in a row, no boxes
        self.assertIn("grid-template-columns:minmax(150px,1.2fr) auto", CSS)   # people are list rows

    def test_motion_is_subtle_and_the_view_transition_is_a_plain_crossfade(self):
        for bad in ("cubic-bezier(.2,1", "var(--spring)", "@keyframes rise", "@keyframes spin"):
            self.assertNotIn(bad, CSS)
        self.assertIn("::view-transition-old(root),::view-transition-new(root){animation-duration:.15s", CSS)
        self.assertIn('data-motion="off"', CSS)
        src = JS["app.js"]
        self.assertIn("document.startViewTransition &&", src)
        self.assertIn("!still()", src)
        self.assertIn("zevbotpanel_motion", src)
        self.assertNotRegex(src, r"\.innerHTML|innerHTML\s*=|insertAdjacentHTML|document\.write")
        self.assertIn("function skeleton(", src)
        self.assertIn('cls: "bar"', src)
        self.assertIn("It was put back to", src)

    def test_graph_is_minimal_accent_only_on_what_is_active(self):
        g = JS["graph.js"]
        self.assertIn("C.accent", g)
        self.assertIn("thin grey edges", g)
        self.assertIn("data-motion", g)
        self.assertIn("setPaused", g)
        self.assertIn("focusStep", g)
        self.assertIn("zevbotpanel_motion", JS["theme.js"])

    def test_every_graph_node_is_labelled_and_the_legend_is_outside_the_canvas(self):
        g = JS["graph.js"]
        self.assertNotIn('n.kind !== "vault"', g)                         # vault-type nodes are labelled and focusable too
        self.assertIn("ctx.strokeText(n.label", g)                        # one label per node, with a halo
        self.assertIn("const spots = [", g)                               # below, above, right, left: first free spot wins
        self.assertIn("SC - 34", g)                                       # padded safe area at the bottom
        self.assertIn(".bgraphcard .legend{position:static", CSS)         # the legend sits below the drawing, not on it
        self.assertIn("Math.cos(nodes.size * 2.4)", g)                    # new nodes start apart, so they can push apart

    def test_vault_group_labels_are_full_plural_titles_display_only(self):
        g = JS["graph.js"]
        for name in ("Decisions", "Submittals", "People", "Rules"):
            self.assertIn('"%s"' % name, g)
        self.assertIn('add(id, groupName(k), "vault"', g)                 # label only; the id stays "v:" + the data key
        self.assertIn('const id = "v:" + k;', g)

    def test_pages_keep_their_functions(self):
        src = JS["app.js"]
        for needle in ("Find a person", "Filter by reply mode", "Needs you", "Filter the log", "ArrowRight", 'cls: "hint"', 'cls: "status"', 'cls: "figures"'):
            self.assertIn(needle, src, needle)


class FinishedPagesTests(unittest.TestCase):
    def test_no_pill_overload_or_emoji_icon_markup_is_left_in_the_pages(self):
        src = JS["app.js"]
        self.assertNotIn("big-ic", src)
        for gone in ('pill("guarded"', 'pill("needs restart"', 'pill("applies at once"', 'pill("Claude fallback"', 'pill("default"'):
            self.assertNotIn(gone, src, gone)
        self.assertIn("Needs a restart", src)                                # one quiet note per setting instead
        self.assertIn("fell back to Claude", src)

    def test_the_dialog_puts_focus_inside_and_returns_it(self):
        src = JS["app.js"]
        self.assertIn("(danger ? cancel : ok)", src)                        # a risky dialog starts on Cancel
        self.assertIn("function trapTab(", src)
        self.assertIn("modalOpener.focus()", src)
        self.assertIn("palOpener.focus()", src)

    def test_the_bot_brain_page_uses_the_same_calm_language(self):
        from scripts import brain_page
        css = brain_page.CSS
        for bad in ("gradient", "box-shadow", "text-shadow", "blur("):
            self.assertNotIn(bad, css, bad)
        self.assertFalse(has_emoji_escape(css))
        self.assertIn(".pill:before", css)                                  # status as a dot
        self.assertIn('Inter,"Segoe UI Variable Text"', css)
        html_page = brain_page.render_html({"at": "x", "knowledge": {}, "health": {}, "skills": [], "lessons": {}}, [])
        self.assertFalse(EMOJI.search(html_page))


class ShellTests(PanelCase):
    def test_index_has_the_new_shell_and_stays_inside_the_csp(self):
        c = self.logged_in()
        st, hd, body = c.req("GET", "/")
        page = body.decode("utf-8")
        self.assertEqual(st, 200)
        for needle in ('id="palette-btn"', 'id="theme"', 'id="toasts"', 'id="beat"', 'id="botline"', 'id="more"',
                       '/static/theme.js', '/static/app.js', 'class="side"'):
            self.assertIn(needle, page, needle)
        for k in ("dashboard", "brain", "control", "people", "approvals", "rules", "settings", "activity"):
            self.assertIn(f'data-page="{k}"', page)
        self.assertEqual(len(re.findall(r'class="pri"', page)), 4)           # the four phone tabs
        self.assertEqual(len(re.findall(r'class="grp"', page)), 3)           # Now / Control / History groups
        self.assertIn('id="motion"', page)
        self.assertNotRegex(page, r"<script(?![^>]*\bsrc=)")                # no inline script
        self.assertNotIn(" style=", page)                                    # no inline style attribute
        self.assertIn("script-src 'self'", hd["content-security-policy"])
        self.assertNotIn("unsafe-inline", hd["content-security-policy"])
        self.assertEqual(hd["referrer-policy"], "same-origin")                # the hotfix stays
        self.assertNotRegex(page, r"https?://")

    def test_all_static_files_are_served_and_unknown_ones_are_not(self):
        for name in ("app.js", "app.css", "graph.js", "theme.js", "auth.js"):
            st, _, body = self.c.req("GET", "/static/" + name)
            self.assertEqual(st, 200, name)
            self.assertTrue(body, name)
        self.assertEqual(self.c.req("GET", "/static/../server.py")[0], 404)
        self.assertEqual(self.c.req("GET", "/static/other.js")[0], 404)

    def test_login_and_first_run_screens_are_designed_and_still_plain_forms(self):
        st, _, setup = self.c.req("GET", "/setup")
        page = setup.decode("utf-8")
        self.assertEqual(st, 200)
        for needle in ('class="mark"', 'class="meter"', 'id="pwnote"', 'class="eye"', "/static/auth.js", "/static/theme.js",
                       'name="pre"', 'action="/setup"', 'name="password"', 'name="confirm"', "Welcome"):
            self.assertIn(needle, page, needle)
        self.assertNotRegex(page, r"<script(?![^>]*\bsrc=)")
        self.assertNotIn(" style=", page)
        self.c.setup()
        # a logged-in client is sent to the panel; a fresh one sees the login form
        from tests.zevbot.test_panel_server import Client
        fresh = Client(self.panel.port)
        st, _, login = fresh.req("GET", "/login")
        page = login.decode("utf-8")
        self.assertEqual(st, 200)
        for needle in ('class="mark"', 'class="eye"', 'name="pre"', 'action="/login"', "Welcome back"):
            self.assertIn(needle, page, needle)

    def test_a_wrong_password_says_what_happened_in_words(self):
        from tests.zevbot.test_panel_server import Client
        self.c.setup()
        fresh = Client(self.panel.port)
        st, _, body = fresh.login("definitely-not-it-0")
        self.assertEqual(st, 401)
        self.assertIn(b'role="alert"', body)
        self.assertNotIn(b"403", body)


class RestartBannerTests(PanelCase):
    def test_a_reply_mode_change_is_live_and_does_not_ask_for_a_restart(self):
        import time
        c = self.logged_in()
        (self.repo / "state").mkdir(exist_ok=True)
        (self.repo / "state" / "pids.json").write_text(json.dumps({"bridge": None, "pilot": None}))
        time.sleep(0.05)
        pid = [p for p in c.get("people")[1]["people"] if p["role"] == "site"][0]["id"]
        st, out = c.post("person/reply_mode", {"id": pid, "mode": "silent"})
        self.assertEqual(st, 200)
        self.assertFalse(out["restart_needed"])
        self.assertFalse(c.get("meta")[1]["restart_needed"])

    def test_a_setting_that_needs_a_restart_still_does_and_keeps_asking(self):
        import time
        c = self.logged_in()
        (self.repo / "state").mkdir(exist_ok=True)
        (self.repo / "state" / "pids.json").write_text(json.dumps({"bridge": None, "pilot": None}))
        time.sleep(0.05)
        self.assertTrue(c.post("control/set", {"key": "daily_cap", "value": 55})[1]["restart_needed"])
        pid = [p for p in c.get("people")[1]["people"] if p["role"] == "site"][0]["id"]
        self.assertTrue(c.post("person/reply_mode", {"id": pid, "mode": "commands_only"})[1]["restart_needed"])


class ReviewFixTests(PanelCase):
    def site_pid(self, c):
        return [p for p in c.get("people")[1]["people"] if p["role"] == "site"][0]["id"]

    def pids(self):
        import time
        (self.repo / "state").mkdir(exist_ok=True)
        (self.repo / "state" / "pids.json").write_text(json.dumps({"bridge": None, "pilot": None}))
        time.sleep(0.05)

    def test_a_restart_left_pending_by_an_earlier_run_is_not_hidden_by_a_reply_mode_change(self):
        self.pids()
        self.cfg_path.write_text(self.cfg_path.read_text())          # config newer than the bot's start: restart pending, from before
        c = self.logged_in()
        self.assertFalse(self.panel.changed_this_run)
        self.assertTrue(c.get("meta")[1]["restart_needed"])
        out = c.post("person/reply_mode", {"id": self.site_pid(c), "mode": "silent"})[1]
        self.assertTrue(out["restart_needed"])
        self.assertTrue(c.get("meta")[1]["restart_needed"])
        self.assertEqual(self.panel.live_mtime, 0.0)                  # the live write did not advance the mark

    def test_responses_carry_the_id_of_the_latest_change(self):
        c = self.logged_in()
        self.assertIsNone(c.post("person/reply_mode", {"id": "nobody", "mode": "silent"})[1].get("undo_id"))
        out = c.post("person/reply_mode", {"id": self.site_pid(c), "mode": "silent"})[1]
        self.assertTrue(out["undo_id"].startswith("config-"))
        out2 = c.post("control/set", {"key": "daily_cap", "value": 70})[1]
        self.assertNotEqual(out["undo_id"], out2["undo_id"])

    def test_a_toast_undo_never_reverts_a_different_change(self):
        c = self.logged_in()
        mine = c.post("person/reply_mode", {"id": self.site_pid(c), "mode": "silent"})[1]["undo_id"]
        c.post("control/set", {"key": "daily_cap", "value": 70})                 # something else changed after it
        st, out = c.post("control/undo", {"confirm": True, "expect": mine})
        self.assertEqual(st, 400)
        self.assertIn("different change", out["error"])
        self.assertEqual(json.loads(self.cfg_path.read_text())["daily_cap"], 70)  # untouched
        self.assertEqual(json.loads(self.cfg_path.read_text())["reply_modes"][next(iter(json.loads(self.cfg_path.read_text())["reply_modes"]))], "silent")

    def test_an_undo_that_names_the_latest_change_works(self):
        c = self.logged_in()
        mine = c.post("person/reply_mode", {"id": self.site_pid(c), "mode": "silent"})[1]["undo_id"]
        st, out = c.post("control/undo", {"confirm": True, "expect": mine})
        self.assertEqual(st, 200)
        self.assertNotIn("reply_modes", json.loads(self.cfg_path.read_text()))
        self.assertEqual(c.post("control/undo", {"confirm": True})[0], 200)       # no expectation: the Control board button as before

    def test_undoing_a_reply_mode_only_change_is_live_and_does_not_ask_for_a_restart(self):
        self.pids()
        c = self.logged_in()
        self.panel.changed_this_run = False
        mine = c.post("person/reply_mode", {"id": self.site_pid(c), "mode": "silent"})[1]["undo_id"]
        out = c.post("control/undo", {"confirm": True, "expect": mine})[1]
        self.assertFalse(out["restart_needed"])
        self.assertFalse(self.panel.changed_this_run)

    def test_undoing_a_setting_change_still_asks_for_a_restart(self):
        self.pids()
        c = self.logged_in()
        c.post("control/set", {"key": "daily_cap", "value": 70})
        self.assertTrue(c.post("control/undo", {"confirm": True})[1]["restart_needed"])

    def test_client_sources_for_the_review_items(self):
        app, graph = JS["app.js"], JS["graph.js"]
        self.assertNotIn("__setReplyMode", app)                                   # the unused global is gone
        self.assertIn("expect: mine", app)                                        # toast undo names its change
        self.assertIn("p.busy", app)                                              # second click while in flight is ignored
        self.assertIn("b.disabled = on", app)                                     # and the buttons are disabled meanwhile
        self.assertGreaterEqual(app.count("render();                                       // show what the server really has"), 1)
        self.assertIn("removeEventListener(\"themechange\"", graph)               # stop() lets go of its listeners
        self.assertIn("removeEventListener(\"resize\"", graph)
        for needle in ("function trapTab(", "aria-activedescendant", "modalOpener", "palOpener", "setAttribute(\"inert\"", "role\", \"combobox\""):
            self.assertIn(needle, app, needle)


class DashboardFieldTests(PanelCase):
    def test_last_message_queue_and_now_reach_the_dashboard(self):
        from zevbot.state import StateStore
        s = StateStore(self.sessions / "pilot_state.db", clock=self.clock)
        s.mark_seen("971500000004@s.whatsapp.net", "m1")
        s.outbox_insert("q1", "***0004", "queued")
        s.outbox_insert("q2", "***0004", "deferred")
        s.outbox_insert("k1", "***0004", "sent")
        s.close()
        c = self.logged_in().get("dashboard")[1]["counts"]
        self.assertEqual(c["queued"], 2)
        self.assertAlmostEqual(c["last_message_at"], self.clock.t, delta=5)
        self.assertEqual(c["now"], self.clock.t)
        self.assertEqual(set(c), {"messages_today", "replies_today", "dry_run_today", "unknown", "last_message_at", "queued", "now"})

    def test_no_messages_yet_is_none_not_an_error(self):
        from zevbot.state import StateStore
        StateStore(self.sessions / "pilot_state.db", clock=self.clock).close()
        c = self.logged_in().get("dashboard")[1]["counts"]
        self.assertIsNone(c["last_message_at"])
        self.assertEqual(c["queued"], 0)


if __name__ == "__main__":
    unittest.main()
