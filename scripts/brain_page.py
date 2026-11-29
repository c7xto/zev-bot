"""Render the brain page: one self-contained HTML file from brain.json + history.jsonl (no external requests, no JS).

    python scripts/brain_page.py            reads/writes <state>/brain/ (outside Git)
    python scripts/brain_page.py --dir DIR

Sections: knowledge, skills (with a growth sparkline), lessons learned, health, growth timeline. Counts and labels only
(see zevbot/brain/snapshot.py). Readable on a phone.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zevbot.brain import paths  # noqa: E402

E = html.escape
CSS = """
:root{--bg:#fbfbfa;--card:#fff;--ink:#16181d;--mute:#6c717b;--line:#e7e8ea;--ok:#1a7f4b;--warn:#a15c00;--bad:#c2312b;--acc:#2f5bea}
@media (prefers-color-scheme:dark){:root{--bg:#0f1012;--card:#151619;--ink:#ececee;--mute:#8d9199;--line:#25272b;--ok:#4cc38a;--warn:#e0a84a;--bad:#ef6b64;--acc:#7c9cff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.55 Inter,"Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;font-feature-settings:"tnum" 1}
main{max-width:860px;margin:0 auto;padding:28px 20px}h1{font-size:22px;font-weight:600;letter-spacing:-.015em;margin:0 0 4px}h2{font-size:14px;font-weight:600;margin:32px 0 8px}
.sub{color:var(--mute);font-size:13px}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:0;border-top:1px solid var(--line)}
.card{background:none;border:0;border-bottom:1px solid var(--line);padding:12px 12px 12px 0}
.card b{display:block;font-size:22px;font-weight:600;letter-spacing:-.02em}.card span{color:var(--mute);font-size:12px}.d{font-size:12px;color:var(--ok)}.d.n{color:var(--bad)}
.list{border-top:1px solid var(--line)}
.row{display:grid;grid-template-columns:1fr auto;gap:4px 12px;padding:12px 0;border-bottom:1px solid var(--line);align-items:center}
.row .nm{font-weight:600}.row .m{color:var(--mute);font-size:12px;grid-column:1/2}
.pill{display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--mute)}
.pill:before{content:"";width:6px;height:6px;border-radius:50%;background:var(--mute)}
.live{color:var(--ink)}.live:before{background:var(--ok)}.building{color:var(--ink)}.building:before{background:var(--warn)}.off:before{background:var(--line)}
.acc{font-weight:600}svg{vertical-align:middle}.tl{border-left:1px solid var(--line);margin-left:4px}
.tl div{padding:2px 0 10px 16px;position:relative}.tl div:before{content:"";position:absolute;left:-4px;top:8px;width:7px;height:7px;border-radius:50%;background:var(--mute)}
.tl small{color:var(--mute)}footer{margin:32px 0;color:var(--mute);font-size:12px}
.nights{display:flex;gap:6px;margin:10px 0 4px;flex-wrap:wrap}.nt{width:12px;height:12px;border-radius:50%;background:var(--line)}
.nt.ok{background:var(--ok)}.nt.reg{background:var(--bad)}.nt.fail{background:var(--warn)}
.banner{border-left:2px solid var(--bad);padding:2px 0 2px 12px;margin:10px 0}
@media (max-width:520px){main{padding:18px 14px}.card b{font-size:19px}}
"""


def _isnum(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def pct(x) -> str:
    return f"{x * 100:.1f}%" if _isnum(x) else "-"


def num(x) -> str:
    return f"{x:,}" if _isnum(x) else "-"


def spark(vals: list, w: int = 110, h: int = 26) -> str:
    """An inline SVG line of the numbers (None skipped); a flat dot when there is only one."""
    pts = [v for v in vals if isinstance(v, (int, float))]
    if len(pts) < 2:
        return f'<svg width="{w}" height="{h}" aria-hidden="true"><circle cx="{w - 4}" cy="{h // 2}" r="2.5" fill="var(--ink)"/></svg>'
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1
    step = (w - 6) / (len(pts) - 1)
    xy = " ".join(f"{3 + i * step:.1f},{h - 3 - (v - lo) / span * (h - 6):.1f}" for i, v in enumerate(pts))
    return (f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" aria-hidden="true"><polyline fill="none" '
            f'stroke="var(--ink)" stroke-width="1.5" points="{xy}"/></svg>')


def _delta(d, pctmode: bool = False) -> str:
    if not _isnum(d) or not d:
        return ""
    cls = "d" if d > 0 else "d n"
    txt = f"{d * 100:+.1f} pts" if pctmode else f"{d:+,.0f}"
    return f'<div class="{cls}">{E(txt)} since last</div>'


def card(label: str, value: str, delta: str = "") -> str:
    return f'<div class="card"><b>{E(value)}</b><span>{E(label)}</span>{delta}</div>'


NIGHT_METRICS = (("recall3", "Recall@3"), ("route_accuracy", "Route accuracy"), ("lessons_precision", "Lessons precision"))


def nightly_section(nights: list[dict], days: int = 14) -> str:
    """The last result and a 14-night trend, counts and rates only."""
    nights = [n for n in nights if isinstance(n, dict)][-days:]
    if not nights:
        return ('<h2>Nightly check</h2><div class="sub">No nightly run recorded yet '
                '(scripts/brain_nightly.py, scheduled task ZevBot-Nightly).</div>')
    last = nights[-1]
    reg = last.get("regression") if isinstance(last.get("regression"), list) else []
    steps = last.get("steps") if isinstance(last.get("steps"), dict) else {}
    bad = sorted(k for k, v in steps.items() if v not in ("ok", "skipped"))
    out = ["<h2>Nightly check</h2>",
           f'<div class="sub">Last run {E(str(last.get("at", ""))[:16].replace("T", " "))} - '
           f'{E(num(last.get("seconds")))} s - offline, no Claude calls</div>']
    if reg:
        names = {k: lbl for k, lbl in NIGHT_METRICS}
        bits = [("made-up claims " + num(r.get("now"))) if r.get("metric") == "hallucinated" else
                f'{names.get(r.get("metric"), "metric")} {pct(r.get("now"))} (usual {pct(r.get("usual"))})'
                for r in reg if isinstance(r, dict)]
        out.append('<div class="banner"><b>Drop found</b><br><span class="sub">' + E("; ".join(bits)) + "</span></div>")
    if bad:
        out.append(f'<div class="sub">Steps not finished: {E(", ".join(bad))}</div>')
    cells = [("Recall@3", pct(last.get("recall3"))), ("Route accuracy", pct(last.get("route_accuracy"))),
             ("Lessons precision", pct(last.get("lessons_precision"))),
             ("Made-up claims", num(last.get("hallucinated"))), ("Vault notes", num(last.get("vault_notes")))]
    out.append('<div class="grid">' + "".join(card(a, b) for a, b in cells) + "</div>")
    dots = "".join(
        f'<span class="nt {"reg" if n.get("regression") else ("ok" if n.get("ok") else "fail")}" '
        f'title="{E(str(n.get("day", "")))}"></span>' for n in nights)
    out.append(f'<div class="nights" aria-label="last {len(nights)} nights">{dots}</div>'
               '<div class="sub">Green: all steps ran. Red: a drop was found. Amber: a step did not finish.</div>')
    out.append('<div class="list" style="margin-top:10px">' + "".join(
        f'<div class="row"><div class="nm">{E(lbl)}</div><div>{spark([n.get(k) for n in nights])}</div></div>'
        for k, lbl in NIGHT_METRICS) + "</div>")
    return "".join(out)


def render_html(snap: dict, history: list[dict], nights: list[dict] | None = None) -> str:
    k, h, g = snap.get("knowledge", {}), snap.get("health", {}), (snap.get("growth") or {}).get("delta") or {}
    parts = [f"<h1>Bot brain</h1><div class=\"sub\">Snapshot {E(str(snap.get('at', '')))} - counts and labels only, "
             "kept on this PC</div>"]
    parts.append(nightly_section(nights or []))
    # knowledge
    ks = [("References", k.get("refs"), "k_refs"), ("Revisions", k.get("revisions"), "k_revisions"),
          ("MASTER LOGS rows", k.get("masterlogs_rows"), "k_masterlogs_rows"),
          ("Mails indexed", k.get("mails_indexed"), "k_mails_indexed"),
          ("Gate passes issued", k.get("gate_passes_issued"), "k_gate_passes_issued"),
          ("Approvals done", k.get("approvals_done"), "k_approvals_done")]
    parts.append("<h2>Knowledge</h2><div class=\"grid\">" + "".join(
        card(lbl, num(v), _delta(g.get(key))) for lbl, v, key in ks) + "</div>")
    parts.append("<div class=\"sub\" style=\"margin-top:8px\">Newest mail: " + E(str(k.get("newest_mail_date") or "-")) +
                 " | last mail sync: " + E(str(k.get("last_mail_sync") or "-")) +
                 " | last MASTER LOGS sync: " + E(str(k.get("last_masterlogs_sync") or "-")) + "</div>")
    # skills
    history = [ln for ln in history if isinstance(ln, dict)]
    hist_sk: dict[str, list] = {}
    for ln in history:
        sk = ln.get("skills") if isinstance(ln.get("skills"), dict) else {}
        for sid, v in sk.items():
            hist_sk.setdefault(str(sid), []).append(v[1] if isinstance(v, list) and len(v) > 1 else None)
    rows = []
    for s in snap.get("skills", []):
        st = s.get("status", "off")
        rows.append(f'<div class="row"><div><span class="nm">{E(s["label"])}</span> '
                    f'<span class="pill {E(st)}">{E(st)}</span></div>'
                    f'<div class="acc">{E(pct(s.get("accuracy")))}</div>'
                    f'<div class="m">{E(s.get("metric") or "no bench yet")}'
                    + (f" - {E(num(s['n']))} cases" if _isnum(s.get("n")) and s.get("n") else "") + f'</div><div>{spark(hist_sk.get(s["id"], []))}</div></div>')
    parts.append("<h2>Skills</h2><div class=\"list\">" + "".join(rows) + "</div>")
    # lessons
    ls = snap.get("lessons", {})
    items = "".join(f'<div class="row"><div><span class="nm">{E(str(x.get("id", "")))}</span> {E(str(x.get("category", "")))}</div></div>'
                    for x in ls.get("newest", []) if isinstance(x, dict))
    parts.append(f"<h2>Lessons learned</h2><div class=\"grid\">{card('Lessons written', num(ls.get('count')), _delta(g.get('lessons')))}"
                 f"{card('Lines in the lessons file', num(ls.get('lines')))}"
                 f"{card('Gate pass corrections learned', num((snap.get('gp_lessons') or {}).get('count')), _delta(g.get('gp_lessons')))}</div>"
                 f"<div class=\"list\" style=\"margin-top:10px\">{items or '<div class=row>none yet</div>'}</div>")
    # health
    hs = [("Hallucination rate", pct(h.get("hallucination_rate")), _delta(g.get("hallucination_rate"), True)),
          ("Intent accuracy", pct(h.get("intent_accuracy")), _delta(g.get("intent_accuracy"), True)),
          ("DC answers correct", pct(h.get("dc_correct")), _delta(g.get("dc_correct"), True)),
          ("Gate pass F1", pct(h.get("gatepass_f1")), _delta(g.get("gatepass_f1"), True)),
          ("Tests (last run)", num(h.get("tests_last_run")), ""), ("Tests defined", num(h.get("tests_defined")),
                                                                 _delta(g.get("tests_defined")))]
    def _n(ln):
        return ln.get("n") if isinstance(ln.get("n"), dict) else {}
    series = [("DC answers correct", [_n(n).get("dc_correct") for n in history]),
              ("Intent accuracy", [_n(n).get("intent_accuracy") for n in history])]
    parts.append("<h2>Health</h2><div class=\"grid\">" + "".join(card(a, b, c) for a, b, c in hs) + "</div>")
    parts.append('<div class="list" style="margin-top:10px">' + "".join(
        f'<div class="row"><div class="nm">{E(n)}</div><div>{spark(v)}</div></div>' for n, v in series) + "</div>")
    parts.append(f'<div class="sub" style="margin-top:8px">Bench run: {E(str(h.get("bench_at") or "-"))} '
                 f'({E(num(h.get("bench_cases")))} cases). Failed tests in the last run: {E(num(h.get("tests_failed")))}.</div>')
    # growth timeline
    tl = []
    prev = None
    for ln in history[-30:]:
        n = _n(ln)
        bits = []
        if prev is not None:
            for key, lbl in (("k_refs", "refs"), ("k_mails_indexed", "mails"), ("lessons", "lessons"),
                             ("tests_defined", "tests"), ("skills_live", "skills live")):
                a, b = n.get(key), prev.get(key)
                if _isnum(a) and _isnum(b) and a != b:
                    bits.append(f"{lbl} {a - b:+,.0f}")
        tl.append((ln.get("at", ""), ", ".join(bits) or "no change" if prev is not None else "first snapshot"))
        prev = n
    parts.append("<h2>Growth timeline</h2><div class=\"tl\">" + "".join(
        f"<div><b>{E(str(a)[:16].replace('T', ' '))}</b><br><small>{E(t)}</small></div>" for a, t in reversed(tl)) + "</div>")
    parts.append(f"<footer>No names, subjects, numbers or message text are shown or stored here. "
                 f"{E(str(snap.get('redacted_strings', 0)))} strings removed by the redaction rule.</footer>")
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Bot brain</title>'
            f"<style>{CSS}</style></head><body><main>{''.join(parts)}</main></body></html>")


def render(bdir: Path | None = None) -> Path:
    bdir = Path(bdir) if bdir else paths.brain_dir()      # never creates anything
    if not (bdir / "brain.json").exists():
        raise FileNotFoundError("no brain.json: run python -m zevbot.brain.snapshot")
    snap = json.loads((bdir / "brain.json").read_text(encoding="utf-8", errors="replace"))
    hist = []
    try:
        for ln in (bdir / "history.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()[-400:]:
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if isinstance(d, dict):
                hist.append(d)
    except (OSError, ValueError):
        pass
    from zevbot.brain import nightly
    out = bdir / "brain.html"
    tmp = bdir / "brain.html.tmp"
    tmp.write_text(render_html(snap, hist, nightly.read(bdir / nightly.HISTORY_NAME)), encoding="utf-8")
    os.replace(tmp, out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts/brain_page.py")
    ap.add_argument("--dir", default=None)
    a = ap.parse_args(argv)
    print(render(Path(a.dir) if a.dir else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
