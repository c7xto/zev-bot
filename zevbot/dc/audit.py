"""DC self-audit: every reference through the one resolver (timeline.py), counting where MASTER LOGS and the mail
disagree. Read-only against the real files; writes audit.json to the brain folder (../zevbot-state/brain, outside
Git), which the brain snapshot (zevbot/brain/snapshot.py) reads.

    python -m zevbot.dc.audit            # writes audit.json, prints the counts only (no refs, no subjects)

audit.json: {"version", "generated_at", "refs_checked", "mail_fresh", "counts": {pattern: refs},
             "occurrences": {pattern: times}, "refs": {pattern: [ref keys]}, "guard": {"violations": n, ...}}
Ref keys are company data: the file stays local. Nothing is sent; the discrepancy store is not written.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from zevbot.dc import guard as G
from zevbot.dc import timeline as T
from zevbot.dc.brainstore import brain_dir

VERSION = 1
# every pattern the resolver reports, in a stable order for the report (zero counts are listed too)
PATTERNS = ("rev_label_slip", "rev_jump", "email_rev_ahead_open", "return_not_in_log", "log_return_no_mail", "code_disagree",
            "return_date_differs", "sent_date_differs", "duplicate_mail", "resend_same_rev", "withdrawn_then_reissued",
            "log_w_beside_row", "log_duplicate_row", "return_before_submission", "log_status_no_return_date",
            "log_return_no_status", "rev_skipped", "rev_format_variant", "multi_ref_mail", "mail_rev_unknown",
            "mail_ref_variant", "mail_for_other_ref", "mail_not_a_return")


def audit(svc, ctx: dict) -> dict:
    keys = sorted({r["ref_key"] for r in ctx["rows"]})
    counts = {p: 0 for p in PATTERNS}
    occ = {p: 0 for p in PATTERNS}
    refs: dict[str, list[str]] = {p: [] for p in PATTERNS}
    guard_hits, guard_refs = 0, []
    for k in keys:
        rows = [r for r in ctx["rows"] if r["ref_key"] == k]
        events = svc._email_events(k, ctx)
        res = svc._resolved(k, ctx, quiet=True)          # the answer's own resolver (#7d too); writes nothing
        kinds = [c["kind"] for c in res.conflicts]
        if any(e.get("key_spelling") and e["key_spelling"] != k for e in events):
            kinds.append("mail_ref_variant")
        for kind in kinds:
            occ.setdefault(kind, 0)
            occ[kind] += 1
        for kind in set(kinds):
            counts[kind] = counts.get(kind, 0) + 1
            refs.setdefault(kind, []).append(k)
        # the guard on what the single, update and list answers would show for this key
        rec = res.latest
        if rec is not None:
            from zevbot.dc import display as D
            m = svc._public(rec)
            shown = [{"status": "found", "matches": [m], "display": D.single(rec, k, [], ctx["today"], ctx["gmail"])},
                     {"status": "found", "matches": [m], "mode": "update",
                      "display": D.update([rec], 1, k, ctx["gmail"], svc.consultant)},
                     {"status": "multiple", "matches": [m, m],
                      "display": D.multiple([rec], 2, k, ctx["gmail"], ctx["today"])}]
            if any(G.check(x, {k: res}, {m["ref"]: k}) for x in shown):
                guard_hits += 1
                guard_refs.append(k)
    return {"version": VERSION, "generated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "refs_checked": len(keys), "mail_fresh": bool(ctx["gmail"].get("fresh")),
            "counts": counts, "occurrences": occ, "refs": refs,
            "guard": {"violations": guard_hits, "refs": guard_refs}}


def list_words(rows: list[dict], cap: int = 150) -> list[str]:
    """Title words that give short lists (2 to 30 items): the list path of the sweep."""
    import re
    keys_by: dict[str, set] = {}
    for r in rows:
        for w in set(re.findall(r"[A-Za-z]{5,}", str(r.get("title") or "").lower())):
            keys_by.setdefault(w, set()).add(r["ref_key"])
    words = [w for w, ks in keys_by.items() if 2 <= len(ks) <= 30]
    return sorted(words, key=lambda w: (len(keys_by[w]), w))[:cap]


def sweep(svc, keys: list[str], rows: list[dict] | None = None) -> dict:
    """Every key through the real answer paths (single and "any update", plus list questions on title words) with
    the guard: how often it had to rebuild an answer or cut an item to the safe minimum. Uses the audit's own brain
    folder (a temp one in main())."""
    before = len(svc.brain.guard_cases())
    asked = 0
    for q in [k for k in keys] + [f"any update on {k}" for k in keys] + list_words(rows or []):
        try:
            svc.lookup(q, "admin", "audit")
            asked += 1
        except Exception:
            pass
    cases = svc.brain.guard_cases()[before:]
    return {"answers_checked": asked, "rebuilt": sum(1 for c in cases if c["outcome"] == "rebuilt"),
            "safe_minimum": sum(1 for c in cases if c["outcome"] == "safe_minimum"),
            "guard_errors": sum(1 for c in cases if c["outcome"] == "passed")}


def D_single(rec: dict, ctx: dict) -> str:
    from zevbot.dc import display as D
    return D.single(rec, rec["key"], [], ctx["today"], ctx["gmail"])


def write(report: dict, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "audit.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_counts(cfg: dict | None = None, folder: Path | None = None) -> dict | None:
    """For the brain snapshot: {"generated_at", "refs_checked", "counts", "guard_violations"} or None."""
    base = folder or brain_dir(cfg)
    if base is None:
        return None
    p = Path(base) / "audit.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    return {"generated_at": d.get("generated_at"), "refs_checked": d.get("refs_checked"),
            "counts": d.get("counts") or {}, "guard_violations": (d.get("guard") or {}).get("violations"),
            "guard": d.get("guard") or {}}


def main(argv=None) -> int:
    from zevbot.config import SESSIONS, load_config
    from zevbot.dc.service import DCService
    from zevbot.dc.topic import TopicMemory
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    cfg = load_config(None)
    out_dir = brain_dir(cfg, SESSIONS / "brain")
    with tempfile.TemporaryDirectory(prefix="dc-audit-") as tmp:
        c2 = json.loads(json.dumps(cfg))
        c2.setdefault("paths", {})["dc_discrepancies"] = str(Path(tmp) / "disc.sqlite")
        c2["paths"]["brain_dir"] = str(Path(tmp) / "brain")   # the audit's own service writes nothing live
        svc = DCService(c2, memory=TopicMemory(), tmp_dir=tmp, state_dir=Path(tmp) / "state")
        t0 = time.perf_counter()
        q, ctx = svc._start("audit", "admin", "dc_lookup")
        if not q:
            print("MASTER LOGS not readable")
            return 1
        report = audit(svc, ctx)
        if "--no-sweep" not in (argv or sys.argv[1:]):
            report["guard"].update(sweep(svc, sorted({r["ref_key"] for r in ctx["rows"]}), ctx["rows"]))
    path = write(report, out_dir)
    print(f"refs checked: {report['refs_checked']} (mail {'used' if report['mail_fresh'] else 'stale: MASTER LOGS only'},"
          f" {time.perf_counter() - t0:.0f} s)")
    for p in PATTERNS:
        print(f"  {p}: {report['counts'].get(p, 0)} refs ({report['occurrences'].get(p, 0)} times)")
    g = report["guard"]
    print(f"guard violations on the single / update / list answers built per ref: {g['violations']}")
    if "answers_checked" in g:
        print(f"real answers checked: {g['answers_checked']} -> rebuilt {g['rebuilt']}, safe minimum "
              f"{g['safe_minimum']}, guard errors {g['guard_errors']}")
    print(f"written: {path.name} in the brain folder")
    return 0


if __name__ == "__main__":
    sys.exit(main())
