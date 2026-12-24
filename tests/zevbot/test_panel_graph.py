"""The living-brain graph: route logic (run with node, skipped when node is missing) and how the page serves it."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.zevbot.test_panel_server import PanelCase

GRAPH = Path(__file__).resolve().parents[2] / "zevbot" / "panel" / "static" / "graph.js"
NODE = shutil.which("node")


def run_node(expr: str):
    code = f"const g=require({json.dumps(str(GRAPH))});console.log(JSON.stringify({expr}))"
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


@unittest.skipUnless(NODE, "node not installed")
class RouteTests(unittest.TestCase):
    def path(self, site, outcome, fallback):
        return run_node(f"g.pathFor({{site:'{site}',outcome:'{outcome}',fallback:{str(fallback).lower()}}})")

    def test_router_answered_goes_message_router_local_reply(self):
        self.assertEqual(self.path("router", "answered", False), ["inbox", "router", "local", "reply"])

    def test_unconfident_or_failed_router_call_goes_through_claude(self):
        for o, fb in (("answered", True), ("timed_out", True), ("bad_json", True)):
            p = self.path("router", o, fb)
            self.assertEqual(p, ["inbox", "router", "local", "claude", "reply"])

    def test_cooldown_skips_the_local_brain(self):
        self.assertEqual(self.path("router", "cooldown", True), ["inbox", "router", "claude", "reply"])

    def test_material_route_runs_through_gate_pass(self):
        ok = self.path("material", "answered", False)
        self.assertEqual(ok[:4], ["inbox", "router", "gatepass", "local"])
        self.assertNotIn("claude", ok)
        self.assertIn("claude", self.path("material", "timed_out", True))

    def test_warmup_has_no_route(self):
        self.assertEqual(self.path("warmup", "ready", False), [])

    def test_every_hop_of_every_route_is_an_edge_between_known_nodes(self):
        res = run_node("""(()=>{const ids=new Set(g.NODES.map(n=>n[0])),E=g.EDGES.map(e=>e.join('|')+'|'+e[1]+'|'+e[0]);
          const bad=[];for(const s of['router','material'])for(const o of['answered','timed_out','bad_json','cooldown'])
          for(const f of[true,false]){const p=g.pathFor({site:s,outcome:o,fallback:f});
            for(let i=0;i+1<p.length;i++){if(!ids.has(p[i])||!ids.has(p[i+1]))bad.push(p);
              else if(!g.EDGES.some(e=>(e[0]===p[i]&&e[1]===p[i+1])||(e[1]===p[i]&&e[0]===p[i+1])))bad.push([p[i],p[i+1]]);}}
          return bad;})()""")
        self.assertEqual(res, [])

    def test_graph_has_the_parts_the_owner_named(self):
        ids = {n[0] for n in run_node("g.NODES")}
        self.assertTrue({"router", "local", "claude", "gatepass", "approvals", "dc", "voice", "codes", "mail", "vault",
                         "admins"} <= ids)


class ServeTests(PanelCase):
    def test_graph_script_is_served_and_loaded_by_the_page(self):
        self.logged_in()
        st, hd, body = self.c.req("GET", "/static/graph.js")
        self.assertEqual(st, 200)
        self.assertIn("javascript", hd["content-type"])
        self.assertIn(b"BrainGraph", body)
        _, _, page = self.c.req("GET", "/")
        self.assertLess(page.index(b"/static/graph.js"), page.index(b"/static/app.js"))

    def test_graph_code_draws_labels_only_never_event_text(self):
        src = GRAPH.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", src)
        self.assertIn("matchMedia", src)                       # reduced motion honoured
        self.assertIn("document.hidden", src)                  # paused when the tab is hidden
        self.assertIn("1000 / 30", src)                        # frame rate capped


if __name__ == "__main__":
    unittest.main()


class TestRemovedModelWording(unittest.TestCase):
    def test_no_panel_text_names_the_local_brain(self):
        from pathlib import Path
        panel = Path(__file__).resolve().parents[2] / "zevbot" / "panel"
        hits = [p.name for p in panel.rglob("*") if p.suffix in (".py", ".js", ".html")
                and "local brain" in p.read_text(encoding="utf-8").lower()]
        self.assertEqual(hits, [])
